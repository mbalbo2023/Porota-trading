"""Contract checks for the isolated Performance reader and its publication cadence."""
import sqlite3
import unittest
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rc6_performance import capture


class Polls:
    def __init__(self, n):
        self.remaining = n

    def is_set(self):
        return not self.remaining

    def wait(self, _seconds):
        self.remaining -= 1


class TestCaptureContinuity(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "source.db"
        with closing(sqlite3.connect(self.source)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.executescript("""
                CREATE TABLE observer_state(id INTEGER, mode TEXT, real_orders_sent INTEGER);
                INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0);
                CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, detail TEXT);
            """)
        self.evidence = capture.EvidenceStore(Path(directory.name) / "shadow.db")
        self.reader = capture.BoundedCapture(self.source, self.evidence, report_only=True)
        self.reader.read_batch()
        with closing(sqlite3.connect(self.source)) as source, source:
            source.execute("INSERT INTO universe_cycle_metrics VALUES(1,'test')")

    def test_no_false_empty_success_when_read_clock_expires(self):
        # A small schema may not hit SQLite's progress hook before the Python guard.
        with patch.object(capture.time, "monotonic", side_effect=[0.0] + [1.0] * 100):
            with self.assertRaises((TimeoutError, sqlite3.OperationalError)) as failure:
                self.reader.read_batch()
        self.assertEqual(capture._capture_failure(self.reader, failure.exception)[-1], "SOURCE_DEADLINE")
        self.assertEqual(self.reader.read_batch()["rows"], 1)
        self.assertEqual(self.reader.read_batch()["rows"], 0)

    def test_busy_evidence_writer_preserves_cursor_and_names_the_stage(self):
        with closing(self.evidence.connect()) as lock:
            lock.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError) as failure:
                self.reader.read_batch()
            _kind, stage, code, reason = capture._capture_failure(self.reader, failure.exception)
            self.assertEqual((stage, code & 255, reason), ("EVIDENCE_COMMIT", sqlite3.SQLITE_BUSY, "SQLITE_BUSY"))
            self.assertEqual(lock.execute("SELECT last_rowid FROM cursors").fetchone()[0], 0)
        self.assertEqual(self.reader.read_batch()["rows"], 1)
        self.assertEqual(self.reader.read_batch()["rows"], 0)

    def test_sqlite_interruption_is_attributed_to_the_actual_progress_callback(self):
        # Enough catalog entries for SQLite to run the VM progress callback.
        with closing(sqlite3.connect(self.source)) as source, source:
            for n in range(128):
                source.execute(f"CREATE TABLE synthetic_{n}(sample TEXT)")
        class SlowPragma(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql == "PRAGMA journal_mode":
                    clock.return_value = 1.0
                return super().execute(sql, *args)

        with patch.object(capture.time, "monotonic", return_value=0.) as clock, \
             patch.object(capture.sqlite3, "connect", partial(sqlite3.connect, factory=SlowPragma)):
            with self.assertRaises(sqlite3.OperationalError) as failure:
                self.reader.read_batch()
        _kind, stage, code, reason = capture._capture_failure(self.reader, failure.exception)
        self.assertEqual(stage, "SOURCE_OPEN")
        self.assertEqual((code, reason), (sqlite3.SQLITE_INTERRUPT, "SOURCE_DEADLINE"))
        self.assertEqual(self.reader.read_batch()["rows"], 1)
        self.assertEqual(self.reader.read_batch()["rows"], 0)

    def test_only_a_transient_publish_lock_gets_one_extra_attempt_on_a_normal_poll(self):
        for code, expected in ((sqlite3.SQLITE_BUSY, 2), (sqlite3.SQLITE_LOCKED, 2),
                               (sqlite3.SQLITE_INTERRUPT, 1), (sqlite3.SQLITE_FULL, 1)):
            with self.subTest(code=code):
                error = sqlite3.OperationalError("sensitive query text")
                error.sqlite_errorcode = code
                with patch.object(capture.os, "nice"), patch.object(capture, "publish_report",
                        side_effect=error) as publish, self.assertLogs(capture.LOG, "WARNING") as logged:
                    capture.run_worker(self.source, Polls(4))
                self.assertEqual(publish.call_count, expected)
                self.assertEqual(len(logged.output), 1)
                self.assertIn(f"PERFORMANCE_CAPTURE_UNVERIFIED:OperationalError stage=REPORT sqlite_code={code} ",
                              logged.output[0])
                self.assertNotIn("sensitive", logged.output[0])
                self.assertNotIn("SOURCE_DEADLINE", logged.output[0])
