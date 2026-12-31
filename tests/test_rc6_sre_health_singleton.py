"""Regression: liveness health may not hide another observer state."""
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import unittest
from rc6_fast_functional_health import probe as fast
from rc6_full_db_integrity import probe as full

NOW=datetime(2026,12,31,12,tzinfo=timezone.utc)

class TestHealthSingleton(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/"observer.db"
        self.c=sqlite3.connect(self.db)
        self.addCleanup(self.c.close)
        self.c.execute("""CREATE TABLE observer_state(
              id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL,
              process_state TEXT NOT NULL, session_state TEXT NOT NULL,
              ppi_auth TEXT NOT NULL, heartbeat_at TEXT, last_market_data_at TEXT,
              real_orders_sent INTEGER NOT NULL DEFAULT 0,
              http_allowed INTEGER NOT NULL DEFAULT 0,
              http_blocked INTEGER NOT NULL DEFAULT 0,
              detail TEXT NOT NULL DEFAULT '')""")
    def add_row(self,i,orders=0):
        self.c.execute("INSERT INTO observer_state(id,mode,process_state,session_state,ppi_auth,heartbeat_at,real_orders_sent) VALUES(?,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN','OK',?,?)",(i,NOW.isoformat(),orders))
        self.c.commit()
    def assert_blocked(self):
        with self.subTest(probe='fast'):
            self.assertEqual(fast(self.db,now=NOW)['status'],'RED')
        for defer in (False, True):
            with self.subTest(defer=defer):
                receipt=full(self.db,defer_when_market_open=defer)
                self.assertEqual(receipt['status'],'RED')
                self.assertEqual(receipt['quick_check'],'NOT_RUN_SAFETY')
    def test_duplicate_unsafe_row(self):
        self.add_row(1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_row(2,1)
        self.c.execute('PRAGMA ignore_check_constraints=ON')
        self.add_row(2,1)
        self.assert_blocked()
    def test_duplicate_nominal_rows(self):
        self.add_row(1)
        self.c.execute('PRAGMA ignore_check_constraints=ON')
        self.add_row(2)
        self.assert_blocked()
    def test_no_rows(self):
        self.assert_blocked()
    def test_noncanonical_only_row(self):
        self.c.execute('PRAGMA ignore_check_constraints=ON')
        self.add_row(2)
        self.assert_blocked()
    def test_healthy_sole_row_and_defer_policy(self):
        self.add_row(1)
        f=fast(self.db,now=NOW)
        self.assertEqual(f['status'],'GREEN')
        self.assertFalse(f['full_integrity_check_performed'])
        self.assertNotIn('id',f['observer_state'])
        self.assertEqual(full(self.db)['quick_check'],'ok')
        defer=full(self.db,defer_when_market_open=True)
        self.assertEqual(defer['status'],'GREEN')
        self.assertEqual(defer['quick_check'],'DEFERRED_MARKET_OPEN')
    def test_fractional_counter(self):
        self.add_row(1,0.5)
        self.assert_blocked()
if __name__=='__main__': unittest.main()
