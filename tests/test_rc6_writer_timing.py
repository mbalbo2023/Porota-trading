from pathlib import Path
import sqlite3
import tempfile
import unittest

from rc6_performance import writer_timing as m


class TestTiming(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.path = Path(self.root.name) / "fixture.db"
        self.c = sqlite3.connect(self.path, timeout=0)
        self.c.execute("CREATE TABLE t(a TEXT)")
        self.c.commit()
        self.other = sqlite3.connect(self.path, timeout=0)
        self.rows = []
        self.old = (m.THRESHOLD_NS, m._emit, m._utc)
        m.THRESHOLD_NS = 0

        def emitted(receipt):
            # Must already be outside the actual writer lock.
            self.other.execute("BEGIN IMMEDIATE")
            self.other.rollback()
            self.rows.append(receipt)

        m._emit = emitted

    def tearDown(self):
        m.THRESHOLD_NS, m._emit, m._utc = self.old
        self.c.close()
        self.other.close()
        self.root.cleanup()

    def test_commit(self):
        def persist():
            with m.WriterTiming("EQUITY_MARK") as timing, self.c as c:
                timing.before_begin()
                c.execute("BEGIN IMMEDIATE")
                timing.acquired()
                c.execute("INSERT INTO t VALUES(?)", ("sensitive-payload",))
                return 42
        self.assertEqual(persist(), 42)
        self.assertEqual(self.other.execute("SELECT count(*) FROM t").fetchone()[0], 1)
        self.assertEqual(len(self.rows), 1)
        receipt = self.rows[0]
        self.assertNotIn("sensitive-payload", str(receipt))
        self.assertEqual(receipt["stage"], "EQUITY_MARK")
        self.assertTrue(receipt["scope_returned"])
        self.assertGreaterEqual(receipt["post_acquire_scope_us"], 0)

    def test_rollback_error(self):
        with self.assertRaisesRegex(ValueError, "private-business-error"):
            with m.WriterTiming("SPOT_BUY_LOCKED") as timing, self.c as c:
                timing.before_begin()
                c.execute("BEGIN IMMEDIATE")
                timing.acquired()
                c.execute("INSERT INTO t VALUES('hidden')")
                raise ValueError("private-business-error")
        self.assertEqual(self.other.execute("SELECT count(*) FROM t").fetchone()[0], 0)
        self.assertEqual(len(self.rows), 1)
        self.assertFalse(self.rows[0]["scope_returned"])
        self.assertNotIn("private-business-error", str(self.rows))

    def test_begin_busy(self):
        m._emit = self.rows.append
        self.other.execute("BEGIN IMMEDIATE")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                with m.WriterTiming("DAILY_RISK") as timing, self.c as c:
                    timing.before_begin()
                    c.execute("BEGIN IMMEDIATE")
                    timing.acquired()
            self.assertEqual(len(self.rows), 1)
            self.assertIsNone(self.rows[0]["post_acquire_scope_us"])
            self.assertIsNone(self.rows[0]["acquired_utc"])
        finally:
            self.other.rollback()

    def test_logging_error_cannot_change_commit(self):
        def emit(_):
            raise OSError("journal error")
        m._emit = emit
        with m.WriterTiming("PORTFOLIO_CAPACITY_PREVIEW") as timing, self.c as c:
            timing.before_begin()
            c.execute("BEGIN IMMEDIATE")
            timing.acquired()
            c.execute("INSERT INTO t VALUES('ok')")
        self.assertEqual(self.other.execute("SELECT count(*) FROM t").fetchone()[0], 1)

    def test_clock_error_cannot_change_commit(self):
        def utc():
            raise OSError("clock error")
        m._utc = utc
        with m.WriterTiming("PORTFOLIO_CAPACITY_PREVIEW") as timing, self.c as c:
            timing.before_begin()
            c.execute("BEGIN IMMEDIATE")
            timing.acquired()
            c.execute("INSERT INTO t VALUES('ok')")
        self.assertEqual(self.other.execute("SELECT count(*) FROM t").fetchone()[0], 1)
        self.assertEqual(self.rows, [])

    def test_filter_fast_and_unknown(self):
        m.THRESHOLD_NS = 10**15
        with m.WriterTiming("EQUITY_MARK") as timing, self.c as c:
            timing.before_begin()
            c.execute("BEGIN IMMEDIATE")
            timing.acquired()
        self.assertEqual(self.rows, [])
        with self.assertRaises(ValueError):
            m.WriterTiming("arbitrary string")

if __name__ == "__main__":
    unittest.main()
