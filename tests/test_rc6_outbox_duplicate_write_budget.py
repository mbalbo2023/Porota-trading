"""Duplicate producer retries must not advance the outbox write sequence."""
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from bn_telegram_bus import OutboxWorker, enqueue, init_schema


NOW = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
AT = NOW.isoformat()
LATER = "2026-12-21T15:10:00+00:00"
KEY = "session-phase:OPEN:2026-12-21"


class Store:
    def __init__(self, path):
        self.path = path

    def connect(self):
        c = sqlite3.connect(self.path, timeout=5)
        c.row_factory = sqlite3.Row
        return c


class OutboxReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "paper.sqlite"
        self.wal = Path(str(self.path) + "-wal")
        self.store = Store(self.path)
        self.keeper = self.store.connect()
        self.addCleanup(self.keeper.close)
        self.assertEqual(self.keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.keeper.execute(
            "CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_type TEXT,"
            "detail TEXT,paper_id TEXT,event_at TEXT,source TEXT)"
        )
        init_schema(SimpleNamespace(connect=lambda: self.keeper))

    def put(self, key=KEY, body="Original", at=AT, kind="SESSION_PHASE", priority=0):
        with closing(self.store.connect()) as c, c:
            return enqueue(c, key, kind, body, at, priority=priority)

    def rows(self):
        return [
            tuple(r) for r in self.keeper.execute(
                "SELECT * FROM paper_notification_outbox ORDER BY id"
            )
        ]

    def seq(self):
        row = self.keeper.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='paper_notification_outbox'"
        ).fetchone()
        return row[0] if row else None

    def wal_bytes(self):
        return self.wal.stat().st_size if self.wal.exists() else 0

    def test_pending_replays_leave_row_sequence_and_wal_unchanged(self):
        self.assertTrue(self.put())
        original, seq = self.rows(), self.seq()
        self.assertEqual(len(original), 1)
        self.assertEqual(seq, 1)
        self.assertEqual(self.keeper.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        initial_wal = self.wal_bytes()
        for i in range(64):
            self.assertFalse(self.put(body=f"Changed {i}", at=LATER, kind="INFO", priority=30))
        self.assertEqual(self.rows(), original)
        self.assertEqual((self.seq(), self.wal_bytes()), (seq, initial_wal))

    def test_live_lease_is_not_replaced_or_advanced(self):
        self.assertTrue(self.put())
        worker = OutboxWorker(self.store, clock_fn=lambda: NOW, send=lambda _: "42")
        lease = worker.claim()
        self.assertEqual(lease["state"], "SENDING")
        self.assertTrue(lease["lease_token"])
        before, seq = self.rows(), self.seq()
        self.assertFalse(self.put(body="Changed", at=LATER))
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.seq(), seq)

    def test_ack_history_is_not_rewritten_or_requeued(self):
        self.assertTrue(self.put())
        sends = []

        def send(body):
            sends.append(body)
            return "42"

        worker = OutboxWorker(self.store, clock_fn=lambda: NOW, send=send)
        self.assertTrue(worker.tick())
        row = self.keeper.execute("SELECT * FROM paper_notification_outbox").fetchone()
        self.assertEqual((row["state"], row["message_id"], row["sent_at"]), ("SENT", "42", AT))
        self.assertEqual(sends, ["Original\nID: " + KEY])
        before, seq = self.rows(), self.seq()
        self.assertFalse(self.put(body="Changed", at=LATER))
        self.assertFalse(worker.tick())
        self.assertEqual(sends, ["Original\nID: " + KEY])
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.seq(), seq)

    def test_concurrent_same_key_has_one_insert_and_one_sequence_value(self):
        barrier = threading.Barrier(8)

        def producer(_):
            barrier.wait(timeout=10)
            return self.put()

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(producer, range(8)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 7)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.seq(), 1)

    def test_distinct_keys_and_caller_rollback_remain_intact(self):
        self.assertTrue(self.put())
        self.assertTrue(self.put(key="unique-other-key"))
        original = self.rows()
        self.assertEqual(len(original), 2)
        self.assertEqual(self.seq(), 2)
        with closing(self.store.connect()) as c:
            c.execute("BEGIN IMMEDIATE")
            self.assertTrue(enqueue(c, "rollback-key", "INFO", "Not committed", AT))
            self.assertFalse(enqueue(c, "rollback-key", "INFO", "Another body", AT))
            self.assertTrue(c.in_transaction)
            c.rollback()
        self.assertEqual(self.rows(), original)
        self.assertEqual(self.seq(), 2)

    def test_validation_constraints_and_unexpected_sql_errors_preserved(self):
        self.assertTrue(self.put())
        original = self.rows()
        for key, body in (("", "body"), (KEY, ""), (KEY, "😀" * 1751)):
            with self.subTest(key=key, length=len(body)), self.assertRaises(ValueError):
                self.put(key=key, body=body)
        self.assertFalse(self.put(key="null-kind", kind=None))
        with self.assertRaises(sqlite3.ProgrammingError):
            self.put(kind=object())
        with closing(sqlite3.connect(":memory:")) as c:
            with self.assertRaises(sqlite3.OperationalError):
                enqueue(c, "missing", "INFO", "body", AT)
        with self.keeper:
            self.keeper.execute(
                "CREATE TRIGGER unexpected_abort BEFORE INSERT ON paper_notification_outbox "
                "WHEN NEW.event_key='trigger-error' BEGIN SELECT RAISE(ABORT, 'EXPECTED'); END"
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "EXPECTED"):
            self.put(key="trigger-error")
        self.assertEqual(self.rows(), original)


if __name__ == "__main__":
    unittest.main()
