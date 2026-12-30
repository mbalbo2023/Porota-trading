"""Exact metadata coverage is observational, bounded and separate from provider writes."""
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bl_candle_engine import Bar, CandleArchive, Series
from rc6_receipt_primitives import canonical, stamp
from scripts import rc6_exact_candle_coverage as coverage

START = "2026-12-23T13:30:00.000000+00:00"
END = "2026-12-23T13:40:00.000000+00:00"
CUT = "2026-12-23T13:35:30.000000+00:00"

def at(minutes=0, seconds=0):
    return stamp(datetime.fromisoformat(START)+timedelta(minutes=minutes, seconds=seconds))


class ExactCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"HOT.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        # This is the exact native HOT schema subset under audit, including
        # the original primary keys and native explicit as-of index.
        self.db.executescript("""
          CREATE TABLE candle_series(series_id TEXT PRIMARY KEY, identity_json TEXT NOT NULL);
          CREATE TABLE candle_versions(id INTEGER PRIMARY KEY AUTOINCREMENT,
            series_id TEXT NOT NULL REFERENCES candle_series(series_id),
            bar_start TEXT NOT NULL, bar_end TEXT NOT NULL, known_at TEXT NOT NULL,
            body_json TEXT NOT NULL, body_hash TEXT NOT NULL, UNIQUE(series_id,bar_start,known_at));
          CREATE INDEX idx_candle_asof ON candle_versions(series_id,bar_start,known_at);
          CREATE TABLE candle_samples(series_id TEXT NOT NULL,event_at TEXT NOT NULL,
            price TEXT NOT NULL,received_at TEXT NOT NULL,snapshot_id INTEGER NOT NULL,
            PRIMARY KEY(series_id,event_at,price));
          CREATE TABLE candle_dirty(series_id TEXT NOT NULL,bar_start TEXT NOT NULL,
            bar_end TEXT NOT NULL,PRIMARY KEY(series_id,bar_start));
        """)
        self.series = Series("GGAL","ACCIONES","BYMA","ARS","24HS","1m",
                             "IOL_REST_TRADE_SAMPLE","RAW","OBSERVED_NOMINAL_PRICE",
                             "TRADE_SAMPLES","UNKNOWN","1")
        CandleArchive.register(self.db,self.series)
        self.db.commit()

    def sample(self, minute, *, received=None, series=None, price="1"):
        s=series or self.series
        self.db.execute("INSERT INTO candle_samples VALUES(?,?,?,?,?)",
                        (s.key,at(minute,5),price,received or at(minute,10),1))

    def version(self, minute, known, *, series=None, price="1"):
        s=series or self.series
        # Real native writer and its digest/known-at guard, not mocked bars.
        v=Decimal(price)
        CandleArchive(None).put(s,Bar(at(minute),v,v,v,v,samples=1,quality="SAMPLED"),
                                known_at=known,connection=self.db)

    def run_audit(self, *, scope=None, cut=CUT, commit=True):
        if commit:
            self.db.commit()
        result=coverage.audit_exact_candle_coverage(self.path,[scope or coverage.Scope(self.series,START,END)],as_of=cut)
        self.assertFalse(result["coverage_authority"])
        self.assertFalse(result["paper_authority"])
        self.assertEqual(result["filesystem_side_effects"], "NO_VERIFICADO")
        self.assertNotIn("read_only", result)
        return result

    def test_known_at_cutoff_distinct_versions_and_matured_dirty(self):
        for m in (0,1,2,3,5): self.sample(m)
        self.sample(0,received=at(2),price="2")
        self.sample(4,received=at(7)) # not known at cut
        self.version(0,at(1))
        self.version(0,at(4),price="2") # known correction supersedes earlier
        self.version(2,at(7)) # future version visible in DB, not at cut
        self.version(3,at(4))
        self.db.execute("INSERT INTO candle_dirty VALUES(?,?,?)",(self.series.key,at(1),at(2)))
        result=self.run_audit()
        row=result["series"][0]
        self.assertEqual(result["dirty_clock"],"CURRENT_SNAPSHOT_NOT_AS_OF")
        self.assertEqual(row["sample_rows_known_at_cut"],6)
        self.assertEqual(row["open_sample_rows_at_cut"],1)
        self.assertEqual(row["matured_sample_buckets_at_cut"],4)
        self.assertEqual(row["version_rows_known_at_cut"],3)
        self.assertEqual(row["distinct_version_buckets_at_cut"],2)
        self.assertEqual(row["sample_buckets_no_version_at_cut_current_dirty"],1)
        self.assertEqual(row["sample_buckets_no_version_at_cut_no_current_dirty"],1)
        self.assertEqual(row["candidate_buckets"],[[at(1),"NO_VERSION_AT_CUT_CURRENT_DIRTY"],
            [at(2),"MATERIALIZATION_GAP_CANDIDATE_AT_CUT"]])
        self.assertEqual(row["market_gap_without_sample"],"GAP_NOT_PROVEN")
        self.assertFalse(result["body_digest_verified"])

    def test_revisions_after_cut_do_not_hide_late_sample_candidate(self):
        self.sample(0)
        self.version(0,at(1))
        self.sample(0,received=at(2),price="2")
        self.version(0,at(6),price="2")
        row=self.run_audit()["series"][0]
        self.assertEqual(row["version_rows_known_at_cut"],1)
        self.assertEqual(row["sample_buckets_version_precedes_latest_receipt"],1)
        self.assertEqual(row["candidate_buckets"],[[at(0),"VERSION_PRECEDES_RECEIPT_CANDIDATE"]])

    def test_absence_without_observed_sample_never_missing_market_data(self):
        fresh=self.run_audit()
        self.assertEqual(fresh["state"],"GAP_NOT_PROVEN")
        self.assertEqual(fresh["series"][0]["candidate_buckets"],[])
        self.version(1,at(2))
        v=self.run_audit()["series"][0]
        self.assertEqual(v["version_buckets_without_observed_sample_at_cut"],1)
        self.assertEqual(v["candidate_buckets"],[])
        self.assertEqual(v["market_gap_without_sample"],"GAP_NOT_PROVEN")

    def test_exact_identity_no_settlement_or_provider_substitution_and_tamper_hold(self):
        other=replace(self.series,settlement="INMEDIATA")
        CandleArchive.register(self.db,other)
        self.sample(1,series=other)
        self.sample(2,series=self.series)
        known=self.run_audit()["series"][0]
        self.assertEqual(known["candidate_buckets"],[[at(2),"MATERIALIZATION_GAP_CANDIDATE_AT_CUT"]])
        absent=replace(self.series,source="OTHER")
        self.assertEqual(self.run_audit(scope=coverage.Scope(absent,START,END))["series"][0]["reason"],
                         "SERIES_NOT_OBSERVED")
        self.db.execute("UPDATE candle_series SET identity_json=? WHERE series_id=?",
                        (canonical(asdict(other)),self.series.key))
        hold=self.run_audit()["series"][0]
        self.assertEqual(hold["reason"],"SERIES_IDENTITY_MISMATCH")
        self.assertNotIn("candidate_buckets",hold)

    def test_noncanonical_selected_clock_and_invalid_digest_fail_closed(self):
        self.db.execute("INSERT INTO candle_samples VALUES(?,?,?,?,?)",
                        (self.series.key,"2026-12-23T13:31:00Z","1",at(2),1))
        self.assertEqual(self.run_audit()["series"][0]["state"],"NO_VERIFICADO")
        self.db.execute("DELETE FROM candle_samples")
        self.version(1,at(2))
        self.db.execute("UPDATE candle_versions SET body_hash='private-invalid-value'")
        result=self.run_audit()["series"][0]
        self.assertEqual(result["reason"],"VERSION_METADATA_UNVERIFIED")
        self.assertNotIn("private-invalid-value",str(result))

    def test_explicit_index_plan_no_scan_or_temp_sort(self):
        queries=(
            (coverage.IDENTITY,(coverage.MAX_IDENTITY_BYTES,self.series.key),"sqlite_autoindex_candle_series_1"),
            (coverage.SAMPLES,(self.series.key,START,END,CUT,4097),"sqlite_autoindex_candle_samples_1"),
            (coverage.VERSIONS,(self.series.key,START,END,CUT,4097),"idx_candle_asof"),
            (coverage.DIRTY,(self.series.key,START,END,4097),"sqlite_autoindex_candle_dirty_1"))
        for sql,args,index in queries:
            plan=" ".join(row[3] for row in self.db.execute("EXPLAIN QUERY PLAN "+sql,args))
            self.assertIn("SEARCH",plan)
            self.assertIn(index,plan)
            self.assertNotIn("SCAN",plan)
            self.assertNotIn("TEMP B-TREE",plan)
        self.db.execute("DROP INDEX idx_candle_asof")
        hold=self.run_audit()["series"][0]
        self.assertEqual(hold["reason"],"QUERY_UNAVAILABLE")

    def test_readonly_connection_cannot_write_or_see_uncommitted_caller_state(self):
        self.sample(1)
        original=sqlite3.connect
        opened=[]
        class Spy(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                if sql == "BEGIN":
                    self_owner=self.execute("PRAGMA query_only").fetchone()
                    if self_owner != (1,):
                        raise AssertionError("query-only not established")
                    try:
                        super().execute("DELETE FROM candle_samples")
                    except sqlite3.OperationalError:
                        pass
                    else:
                        raise AssertionError("read connection permitted mutation")
                return super().execute(sql,*args,**kwargs)
        def connect(filename,**kwargs):
            self.assertTrue(filename.endswith("?mode=ro"))
            self.assertTrue(kwargs["uri"])
            c=original(filename,factory=Spy,**kwargs)
            opened.append(c)
            return c
        with patch.object(coverage.sqlite3,"connect",side_effect=connect):
            row=self.run_audit(commit=False)["series"][0]
        self.assertEqual(row["sample_rows_known_at_cut"],0)
        self.assertEqual(len(opened),1)
        with self.assertRaises(sqlite3.ProgrammingError): opened[0].execute("SELECT 1")
        self.db.commit()
        before=hashlib.sha256(self.path.read_bytes()).hexdigest()
        row=self.run_audit()["series"][0]
        self.assertEqual(row["sample_rows_known_at_cut"],1)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),before)

    def test_wal_transaction_is_sql_readonly_not_filesystem_side_effect_proof(self):
        self.assertEqual(self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.sample(1)
        result=self.run_audit()
        self.assertTrue(result["sql_query_only_verified"])
        self.assertEqual(result["sql_access_scope"], "MODE_RO_QUERY_ONLY")
        self.assertEqual(result["filesystem_side_effects"], "NO_VERIFICADO")
        self.assertEqual(result["series"][0]["sample_rows_known_at_cut"], 1)
        # Input rejection must not pretend a SQL connection was checked.
        reject=coverage.audit_exact_candle_coverage(self.path, [], as_of=CUT)
        self.assertFalse(reject["sql_query_only_verified"])
        self.assertEqual(reject["filesystem_side_effects"], "NO_VERIFICADO")

    def test_row_detail_and_time_caps_do_not_return_false_completeness(self):
        self.sample(0)
        self.sample(1)
        with patch.object(coverage,"MAX_ROWS",1):
            result=self.run_audit()["series"][0]
            self.assertEqual(result["reason"],"ROW_LIMIT_UNKNOWN")
            self.assertNotIn("sample_rows_known_at_cut",result)
        with patch.object(coverage,"MAX_CANDIDATE_DETAIL",1):
            row=self.run_audit()["series"][0]
            self.assertEqual(row["candidate_detail_reason"],"DETAIL_LIMIT")
            self.assertNotIn("candidate_buckets",row)
            self.assertEqual(row["sample_buckets_no_version_at_cut_no_current_dirty"],2)
        with patch.object(coverage,"MAX_SECONDS",0):
            self.assertEqual(self.run_audit()["reason"],"QUERY_BUDGET")

    def test_inputs_not_implicitly_widened_or_assumed(self):
        s=coverage.Scope(self.series,START,END)
        self.assertEqual(coverage.audit_exact_candle_coverage(self.path,[s]*9,as_of=CUT)["reason"],"SCOPE_LIMIT")
        self.assertEqual(coverage.audit_exact_candle_coverage(self.path,[s,s],as_of=CUT)["reason"],"DUPLICATE_SCOPE")
        self.assertEqual(self.run_audit(scope=coverage.Scope(self.series,at(0,1),END))["reason"],
                         "SCOPE_WINDOW_UNVERIFIED")
        self.assertEqual(self.run_audit(scope=coverage.Scope(replace(self.series,settlement="UNKNOWN"),START,END))["reason"],
                         "SCOPE_IDENTITY_UNVERIFIED")
        self.assertEqual(self.run_audit(cut="2099-01-01T00:00:00Z")["reason"],"FUTURE_CUTOFF")


if __name__ == "__main__":
    unittest.main()
