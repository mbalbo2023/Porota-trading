import sqlite3
import unittest
from datetime import datetime,timedelta,timezone

from scripts.rc6_supervision_readonly import physical_paper_decision_scope


class DecisionScopeTest(unittest.TestCase):
    def test_missing_snapshot_between_ids_and_exterior_out_of_order_decisions_are_included(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY, source TEXT, decided_at TEXT, decision_key TEXT UNIQUE);
            CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT);
            CREATE INDEX idx_decision_evidence_captured ON decision_evidence_snapshots(captured_at,decision_key);
        """)
        day='2026-12-04T13:05:00Z'
        for n,stamp,source in [(1,day,'PRODUCTION_PAPER'),(2,'2026-12-03T15:00:00Z','PRODUCTION_PAPER'),
                               (3,day,'PRODUCTION_PAPER'),(4,day,'PRODUCTION_PAPER'),(5,day,'PRODUCTION_PAPER'),
                               (6,day,'SHADOW'),(7,day,'PRODUCTION_PAPER'),(8,'2026-12-05T03:00:00Z','PRODUCTION_PAPER')]:
            db.execute('INSERT INTO paper_decisions VALUES(?,?,?,?)',(n,source,stamp,str(n)))
        for n in [3,5,6]:
            db.execute('INSERT INTO decision_evidence_snapshots VALUES(?,?)',(str(n),day))
        start=datetime(2026,12,4,3,tzinfo=timezone.utc)
        result=physical_paper_decision_scope(db,start,start+timedelta(days=1))
        self.assertEqual((result['indexed_linked'],result['first'],result['last']),(2,1,7))
        self.assertEqual((result['global_sql_count'],result['rows_within_span'],result['without_any_pit_inside']),(5,5,3))
        self.assertTrue(result['globally_complete'])

    def test_missing_seed_is_not_zero_without_independent_count(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        start=datetime(2026,12,4,3,tzinfo=timezone.utc)
        result=physical_paper_decision_scope(db,start,start+timedelta(days=1))
        self.assertIsNone(result['global_sql_count'])
        self.assertFalse(result['globally_complete'])


if __name__=='__main__':
    unittest.main()
