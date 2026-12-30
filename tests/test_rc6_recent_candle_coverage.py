from __future__ import annotations
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
import unittest
from unittest.mock import patch
from scripts import rc6_recent_candle_coverage as coverage


class CoverageTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE candle_series(series_id TEXT PRIMARY KEY,identity_json TEXT);
          CREATE TABLE candle_samples(series_id TEXT,event_at TEXT,price TEXT,received_at TEXT,snapshot_id INT,
               PRIMARY KEY(series_id,event_at,price));
          CREATE TABLE candle_versions(id INTEGER PRIMARY KEY,series_id TEXT,bar_start TEXT,bar_end TEXT,known_at TEXT,
               body_json TEXT,body_hash TEXT,UNIQUE(series_id,bar_start,known_at));
        """)
        ids = {"a":{"source":"IOL_REST_TRADE_SAMPLE","resolution":"1m","asset_class":"ACCIONES"},
               "b":{"source":"PRODUCTION_PAPER_SNAPSHOTS","resolution":"5m","asset_class":"FCI"},
               "s":{"source":"sensitive-not-exported","resolution":"1h","asset_class":"private-family"}}
        for key,value in ids.items():
            self.db.execute("INSERT INTO candle_series VALUES (?,?)",(key,json.dumps(value)))
        for i,(a,t) in enumerate([("a","2026-12-23T02:59:00Z"),("a","2026-12-23T03:00:00+00:00"),
             ("a","2026-12-30T23:15:00-03:00"),("b","2026-12-31T02:59:00Z"),("b","invalid"),
             ("s","2026-12-24T01:00:00+00:00")]):
            self.db.execute("INSERT INTO candle_samples VALUES (?,?,?,?,?)",(a,t,"1",t,i))
        self.db.executemany("INSERT INTO candle_versions VALUES (?,?,?,?,?,?,?)",
          [(i,"a",clock,clock,known,"secret body","hash") for i,clock,known in [
              (1,"2026-12-23T03:00:00Z","2026-12-23T03:01:00Z"),
              (2,"2026-12-23T03:00:00+00:00","2026-12-23T03:02:00Z"),
              (3,"2026-12-23T03:01:00Z","2026-12-23T03:02:00Z")]])
        self.db.execute("PRAGMA query_only=ON")
        self.present={"candle_series","candle_samples","candle_versions"}
        self.cut="2026-12-31T00:00:00+00:00"
    def run_query(self,conn,deadline,query,parameters,*,seconds):
        self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0],1)
        self.assertLessEqual(seconds,0.45)
        if time.monotonic()>=deadline:
            return None,"INVENTORY_DB_QUERY_BUDGET"
        return conn.execute(query,parameters).fetchall(),None
    def once(self,fn=None,deadline=None,cut=None,present=None):
        return coverage.observe_recent_coverage(self.db,deadline if deadline is not None else time.monotonic()+1,
            fn or self.run_query,snapshot_started_at=cut or self.cut,present=present if present is not None else self.present)
    def test_art_offset_and_duplicate_versions_exact(self):
        r=self.once()
        self.assertEqual(r["state"],"OBSERVED")
        self.assertEqual((r["dates_art"][0],r["dates_art"][-1]),("2026-12-23","2026-12-30"))
        self.assertEqual(r["candle_samples"]["groups"],
            [["2026-12-23","IOL_REST_TRADE_SAMPLE","1m","ACCIONES",1,1],
             ["2026-12-23","OTHER","OTHER","OTHER",1,1],
             ["2026-12-30","IOL_REST_TRADE_SAMPLE","1m","ACCIONES",1,1],
             ["2026-12-30","PRODUCTION_PAPER_SNAPSHOTS","5m","FCI",1,1]])
        self.assertEqual(r["candle_versions"]["groups"],
            [["2026-12-23","IOL_REST_TRADE_SAMPLE","1m","ACCIONES",3,1,2]])
        self.assertFalse(r["coverage_authority"])
        self.assertNotIn("secret body",json.dumps(r))
        self.assertNotIn("sensitive-not-exported",json.dumps(r))
    def test_budget_typed_not_fake_zero(self):
        r=self.once(deadline=time.monotonic()-1)
        self.assertEqual(r["state"],"PARTIAL")
        self.assertEqual(r["candle_samples"],{"state":"NO_VERIFICADO","reason":"INVENTORY_DB_QUERY_BUDGET"})
    def test_missing_clock_and_group_cap(self):
        r=self.once(cut="2026-12-31T00:00:00")
        self.assertEqual(r["reason"],"COVERAGE_CLOCK_UNVERIFIED")
        r=self.once(present={"candle_series","candle_versions"})
        self.assertEqual(r["candle_samples"]["reason"],"COVERAGE_TABLE_MISSING")
        with patch.object(coverage,"MAX_GROUPS",1):
            self.assertEqual(self.once()["candle_samples"]["reason"],"COVERAGE_GROUP_LIMIT")
        with patch.object(coverage,"MAX_BYTES",128):
            self.assertEqual(self.once()["candle_samples"]["reason"],"COVERAGE_OUTPUT_LIMIT")
    def test_false_aggregate_fails_closed(self):
        def invalid(*args,**kw):return [("2026-12-23","IOL_REST","1m","ACCIONES",1,2)],None
        self.assertEqual(self.once(fn=invalid)["candle_samples"]["reason"],"COVERAGE_AGGREGATE_INVALID")
    def test_source_hook_advisory_after_required_queries(self):
        p=Path(__file__).resolve().parents[1]/"scripts/rc6_iol_installed_inventory.py"
        source=p.read_text()
        self.assertIn('result["recent_candle_coverage"] = observe_recent_coverage(',source)
        self.assertLess(source.index('result["query_failures"] = failures'),source.index('result["recent_candle_coverage"]'))
        self.assertIn('connection, deadline, _bounded_query,',source)


if __name__=="__main__":
    unittest.main()
