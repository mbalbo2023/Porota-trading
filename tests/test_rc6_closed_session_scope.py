import sqlite3
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch

from scripts import rc6_supervision_readonly as census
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


class PagedDecisionScopeTests(unittest.TestCase):
    start = datetime(2026, 12, 4, 3, tzinfo=timezone.utc)
    old_clock = "2026-12-03T13:30:00Z"
    day_clock = "2026-12-04T00:00:00-03:00"

    def ledger(self, path=":memory:", count=2050):
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY, source TEXT, decided_at TEXT, decision_key TEXT UNIQUE);
            CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT);
            CREATE INDEX idx_decision_evidence_captured ON decision_evidence_snapshots(captured_at,decision_key);
        """)
        db.executemany("INSERT INTO paper_decisions VALUES(?, 'PRODUCTION_PAPER', ?, ?)",
                       ((i, self.old_clock, str(i)) for i in range(1, count+1)))
        db.commit()
        return db

    def seed(self, db, row_id):
        db.execute("INSERT INTO paper_decisions VALUES(?, 'PRODUCTION_PAPER', ?, ?)",
                   (row_id, self.day_clock, str(row_id)))
        db.execute("INSERT INTO decision_evidence_snapshots VALUES(?, ?)", (str(row_id), self.day_clock))
        db.commit()

    def scan(self, db):
        return physical_paper_decision_scope(db, self.start, self.start + timedelta(days=1))

    def test_interrupted_page_reports_exact_uncredited_prefix_and_preserves_checked_outlier(self):
        db = self.ledger()
        self.seed(db, 900_000)
        db.execute("UPDATE paper_decisions SET decided_at=? WHERE id IN (1, 2049)", (self.day_clock,))
        db.commit()
        pages, now = [], [0.0]

        def trace(sql):
            if "SELECT d.id, CASE WHEN" in sql:
                pages.append(sql)
                if len(pages) == 2:
                    now[0] = 11.0

        db.set_trace_callback(trace)
        with patch.object(census, "monotonic", side_effect=lambda: now[0]):
            result = self.scan(db)
        db.set_trace_callback(None)
        proof = result["id_coverage"]
        self.assertEqual(proof["unverified_id_ranges"], [{"scope": "before_seed", "first": 1, "last": 1026}])
        self.assertEqual((proof["pages"], proof["rows_examined"], proof["elapsed_ms"]), (1, 1024, 11000))
        self.assertEqual((result["first"], result["last"], result["rows_within_span"]), (2049, 900_000, 2))
        self.assertEqual(result["errors"]["before_seed"], "SQLITE_INTERRUPT")
        self.assertIsNone(result["global_sql_count"])
        self.assertFalse(result["globally_complete"])
        plan = db.execute("EXPLAIN QUERY PLAN " + pages[0]).fetchall()
        self.assertTrue(any("USING INTEGER PRIMARY KEY" in step[3] for step in plan))
        complete = self.scan(db)
        self.assertEqual((complete["global_sql_count"], complete["without_any_pit_inside"]), (3, 2))
        self.assertEqual(complete["id_coverage"]["unverified_id_ranges"], [])

    def test_no_decisions_needs_all_pages_before_zero(self):
        db = self.ledger()
        with patch.object(census, "DECISION_SCOPE_MAX_PAGES", 1):
            partial = self.scan(db)
        self.assertIsNone(partial["global_sql_count"])
        self.assertEqual(partial["errors"]["full_scan"], "TOTAL_PAGE_LIMIT")
        self.assertEqual(partial["id_coverage"]["unverified_id_ranges"],
                         [{"scope": "full_scan", "first": 1025, "last": 2050}])
        complete = self.scan(db)
        self.assertTrue(complete["globally_complete"])
        self.assertEqual(complete["global_sql_count"], 0)
        self.assertIsNone(complete["first"])
        self.assertIsNone(complete["last"])

    def test_backdated_row_committed_during_scan_is_visible_only_in_next_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "decisions.db"
            db = self.ledger(path)
            db.execute("PRAGMA journal_mode=WAL")
            self.seed(db, 900_000)
            writer = sqlite3.connect(path)
            self.addCleanup(writer.close)
            changed = []

            def trace(sql):
                if "SELECT d.id, CASE WHEN" in sql and not changed:
                    writer.execute("INSERT INTO paper_decisions VALUES(3000,'PRODUCTION_PAPER',?,'new')",
                                   (self.day_clock,))
                    writer.commit()
                    changed.append(True)

            db.set_trace_callback(trace)
            before = self.scan(db)
            self.assertEqual(changed, [True])
            self.assertEqual(before["global_sql_count"], 1)
            db.set_trace_callback(None)
            after = self.scan(db)
            self.assertEqual((after["global_sql_count"], after["first"]), (2, 3000))


class ClosedSessionProjectionTests(unittest.TestCase):
    def test_full_and_gap_reports_share_the_measured_decision_scope(self):
        session = "2026-12-04"
        day = datetime(2026,12,5,tzinfo=timezone.utc)
        database = Path("test.db")
        for detail in (census.RECONSTRUCTION_DETAIL, census.SESSION_GAPS_DETAIL, census.SESSION_DETAIL):
            with self.subTest(detail=detail):
                scope = {"first":115190,"last":117534,"globally_complete":False}
                request = {"session":session,"detail":detail}
                with (patch.object(census,"closed_session_audit",return_value={"decision_scope":scope}) as day_audit,
                      patch.object(census,"session_spot_execution_evidence") as spot,
                      patch.object(census,"host_session_audit") as host,
                      patch.object(census,"specialized_session_audit") as specialized,
                      patch.object(census,"native_campaign_receipt") as campaign):
                    results = census.closed_session_projections(database,day,day,request,identity="id",
                                                                 current={},product="sha",installed=day)
                day_audit.assert_called_once_with(database,day,day,request)
                self.assertIs(results["closed_session_audit"]["decision_scope"],scope)
                if detail in {census.RECONSTRUCTION_DETAIL,census.SESSION_GAPS_DETAIL}:
                    spot.assert_called_once_with(database,session,day,
                        decisions_only=detail == census.SESSION_GAPS_DETAIL,decision_scope=scope)
                    self.assertIs(spot.call_args.kwargs["decision_scope"],scope)
                    host.assert_called_once_with("id",census.ROOT,session)
                else:
                    spot.assert_not_called()
                    host.assert_not_called()
                self.assertEqual(specialized.call_count,int(detail == census.RECONSTRUCTION_DETAIL))
                self.assertEqual(campaign.call_count,int(detail != census.SESSION_GAPS_DETAIL))


if __name__=='__main__':
    unittest.main()
