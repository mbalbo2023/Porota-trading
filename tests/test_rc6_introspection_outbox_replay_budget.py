"""Exact report-stamp retries do not grow the PAPER notification WAL."""
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ops_introspection_rc6 as ops
from bn_telegram_bus import init_schema

STAMP = "20261221_120000_000001"
AT = "2026-12-21T12:00:00-03:00"
RESULT = {"verdict": "CRITICAL", "anomalies": ["ppi_current_book_stale"], "timestamp": AT}


class IntrospectionReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "paper.sqlite"
        self.wal = Path(str(self.path) + "-wal")
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.db.execute("CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_type TEXT,"
                        "detail TEXT,paper_id TEXT,event_at TEXT,source TEXT)")
        init_schema(SimpleNamespace(connect=lambda: self.db))
        db_path = patch.object(ops, "DB", str(self.path))
        db_path.start()
        self.addCleanup(db_path.stop)

    def rows(self):
        return [tuple(row) for row in self.db.execute(
            "SELECT * FROM paper_notification_outbox ORDER BY id")]

    def seq(self):
        row = self.db.execute("SELECT seq FROM sqlite_sequence "
                              "WHERE name='paper_notification_outbox'").fetchone()
        return row[0] if row else None

    def wal_bytes(self):
        return self.wal.stat().st_size if self.wal.exists() else 0

    def test_same_stamped_report_replay_does_not_emit_wal(self):
        self.assertTrue(ops.enqueue_critical(RESULT, STAMP))
        first, seq = self.rows(), self.seq()
        self.assertEqual(seq, 1)
        self.assertEqual(self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        initial_wal = self.wal_bytes()
        changed = dict(RESULT, anomalies=["new diagnostic"], timestamp="2026-12-21T12:01:00-03:00")
        for _ in range(64):
            self.assertFalse(ops.enqueue_critical(changed, STAMP))
        self.assertEqual(self.rows(), first)
        self.assertEqual((self.seq(), self.wal_bytes()), (seq, initial_wal))

    def test_distinct_reports_keep_introspection_body_and_priority(self):
        self.assertTrue(ops.enqueue_critical(RESULT, STAMP))
        other = dict(RESULT, anomalies=["🙂" * 4000, "excluded because of truncation"])
        self.assertTrue(ops.enqueue_critical(other, STAMP + "different"))
        rows = self.db.execute("SELECT * FROM paper_notification_outbox ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["body"], "🔴 POROTA — INTROSPECCIÓN CRÍTICA\n"
                         "Falta un par Current/Book fresco de PPI durante la rueda.")
        self.assertEqual(rows[1]["body"], ("🔴 POROTA — INTROSPECCIÓN CRÍTICA\n"
                         + "\n".join(other["anomalies"]))[:3000])
        for row, stamp in zip(rows, (STAMP, STAMP + "different")):
            self.assertEqual((row["event_key"], row["kind"], row["priority"],
                              row["created_at"], row["next_attempt_at"]),
                             (f"introspection-{ops.FILE_TAG}:{stamp}", "INTROSPECTION", 0, AT, AT))
        self.assertEqual(self.seq(), 2)

    def test_terminal_ack_and_live_lease_preserved(self):
        self.assertTrue(ops.enqueue_critical(RESULT, STAMP))
        with self.db:
            self.db.execute("UPDATE paper_notification_outbox SET state='SENDING',"
                            "attempts=1,lease_token='fixture-lease',lease_until=?",(AT,))
        before = self.rows()
        self.assertFalse(ops.enqueue_critical(RESULT, STAMP))
        self.assertEqual(self.rows(), before)
        first_seq = self.seq()
        with self.db:
            self.db.execute("UPDATE paper_notification_outbox SET state='SENT',"
                            "lease_token=NULL,lease_until=NULL,sent_at=?,message_id='123'",(AT,))
        ack = self.rows()
        self.assertFalse(ops.enqueue_critical(RESULT, STAMP))
        self.assertEqual(self.rows(), ack)
        self.assertEqual((first_seq, self.seq()), (1, 1))

    def test_concurrent_same_stamp_keeps_one_sequence_value(self):
        barrier = threading.Barrier(8)
        def producer(_):
            barrier.wait(timeout=10)
            return ops.enqueue_critical(RESULT, STAMP)
        with ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(producer, range(8)))
        self.assertEqual(result.count(True), 1)
        self.assertEqual(result.count(False), 7)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.seq(), 1)

    def test_noncritical_missing_table_constraints_and_errors_match(self):
        self.assertFalse(ops.enqueue_critical({"verdict": "WARN"}, STAMP))
        self.assertIsNone(self.seq())
        with patch.object(ops, "DB", str(self.path.parent / "empty.sqlite")):
            self.assertFalse(ops.enqueue_critical(RESULT, STAMP))
        self.assertFalse(ops.enqueue_critical(dict(RESULT, timestamp=None), STAMP))
        self.assertEqual(self.rows(), [])
        with self.db:
            self.db.execute("CREATE TRIGGER introspection_fixture_abort BEFORE INSERT "
                            "ON paper_notification_outbox BEGIN SELECT RAISE(ABORT,'EXPECTED'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "EXPECTED"):
            ops.enqueue_critical(RESULT, STAMP)
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
