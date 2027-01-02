"""Actual SQLite history reader and calendar freshness regression fixtures."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import cu_history_store_v2_hf6 as history
import ek_history_freshness_metrics_rc5 as freshness

CUT = "2026-11-27T19:00:00.000000+00:00"
KEY = {"symbol": "SYN", "instrument_type": "ACCIONES", "market": "BYMA",
       "currency": "ARS", "settlement": "A-24HS"}
BASE_DAY = date(2026, 11, 20)


def seed_versions(connection, *, days=3, revisions=8):
    """Seed immutable version rows directly into the real history schema."""
    connection.executescript(history.DDL)
    def rows():
        number = 0
        for day_n in range(days):
            day = BASE_DAY - timedelta(days=day_n)
            for source in ("PPI_PRODUCTION_HISTORY", "DATA912"):
                # Multiple revisions with clocks equal to test PIT id tie-break.
                for rev in range(revisions):
                    number += 1
                    at = datetime(2026, 11, 26, 15, tzinfo=timezone.utc) + timedelta(seconds=rev//2)
                    stamp = at.isoformat(timespec="microseconds")
                    # Latest primary revision for one day CLOSE_ONLY;
                    # FULL_OHLC must use qualified secondary, not old primary.
                    missing = day_n == 0 and source.startswith("PPI") and rev == revisions-1
                    value = float(number + 100)
                    yield ("SYN","ACCIONES","BYMA","ARS","A-24HS",day.isoformat(),"RAW","RAW_NO_ADJUSTMENT",
                           None if missing else value, None if missing else value+1, None if missing else value-1,
                           value, None if missing else 10.0,"QUANTITY" if not missing else "UNKNOWN",source,
                           0,stamp,None,stamp,stamp,f"synthetic-{number}",0,"{}")
        # A future revision and different monetary identity must never be seen.
        for currency, clock in (("ARS","2026-11-28T15:00:00.000000+00:00"),("USD",CUT)):
            number += 1
            yield ("SYN","ACCIONES","BYMA",currency,"A-24HS",BASE_DAY.isoformat(),"RAW","RAW_NO_ADJUSTMENT",
                   1,2,1,999,10,"QUANTITY","PPI_PRODUCTION_HISTORY",0,clock,None,clock,clock,
                   f"synthetic-{number}",0,"{}")
    connection.executemany("""INSERT INTO history_versions_v2(
       symbol,instrument_type,market,currency,settlement,date,price_basis,adjustment_basis,
       open,high,low,close,volume,volume_kind,source,adjusted,event_at,provider_at,observed_at,
       version_known_at,payload_hash,previous_version_id,metadata_json)
       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",rows())
    connection.commit()


class CursorProbe:
    def __init__(self, cursor, stats):
        self.cursor = cursor
        self.stats = stats
    def __iter__(self):
        for row in self.cursor:
            self.stats["rows"] += 1
            yield row
    def fetchall(self):
        self.stats["fetchall"] += 1
        raise AssertionError("history revision reader must not materialize full cursor")
    def close(self):
        self.stats["closed"] += 1
        self.cursor.close()


class StreamProbe:
    def __init__(self, connection):
        self.connection = connection
        self.stats = {"rows": 0, "fetchall": 0, "closed": 0}
    def execute(self, *args):
        return CursorProbe(self.connection.execute(*args), self.stats)


class HistoryReadBoundsTests(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)
        seed_versions(self.c)

    def test_actual_cursor_is_streamed_once_and_quality_remains_latest_revision(self):
        probe = StreamProbe(self.c)
        reports = history.read_as_of(probe, **KEY, as_of=CUT, minimum_quality="FULL_OHLC")
        self.assertEqual(len(reports), 3)
        self.assertEqual(reports[-1]["source"], "DATA912")
        self.assertEqual(reports[-1]["close"], 116.0)
        self.assertEqual(reports[0]["source"], "PPI_PRODUCTION_HISTORY")
        self.assertEqual(probe.stats, {"rows": 48, "fetchall": 0, "closed": 1})
        close = history.read_as_of(self.c, **KEY, as_of=CUT)
        self.assertEqual(close[-1]["source"], "PPI_PRODUCTION_HISTORY")
        self.assertEqual(close[-1]["close"], 108.0)

    def test_invalid_version_clock_stays_error_and_latest_eligible_prior_tie_is_unchanged(self):
        older = history.read_as_of(self.c, **KEY, as_of="2026-11-26T15:00:01.000000+00:00")
        self.assertEqual(older[-1]["close"], 104.0)
        self.c.execute("UPDATE history_versions_v2 SET version_known_at='2026-01-01T00:00:00' WHERE id=1")
        with self.assertRaisesRegex(ValueError, "HISTORY_CLOCK_AWARE_REQUIRED"):
            history.read_as_of(self.c, **KEY, as_of=CUT)


def budget_db(count):
    """Actual SQLite cursor with minimal reader-compatible schema and N rows.

    No writes outside in-memory fixture; only reader columns needed for budget
    and clock ordering, since the base contract rejects before quality lookup.
    """
    c=sqlite3.connect(":memory:")
    c.row_factory=sqlite3.Row
    c.executescript("""CREATE TABLE history_versions_v2(
       id INTEGER PRIMARY KEY,symbol TEXT,instrument_type TEXT,market TEXT,currency TEXT,
       settlement TEXT,date TEXT,price_basis TEXT,adjustment_basis TEXT,source TEXT,
       version_known_at TEXT,open REAL,high REAL,low REAL,close REAL,volume REAL,volume_kind TEXT);
       CREATE INDEX exact_budget ON history_versions_v2(symbol,instrument_type,market,currency,settlement,
            price_basis,adjustment_basis,date,source,version_known_at,id);""")
    c.execute("""WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<?)
      INSERT INTO history_versions_v2
      SELECT n,'SYN','ACCIONES','BYMA','ARS','A-24HS','2026-11-20','RAW','RAW_NO_ADJUSTMENT',
             'PPI_PRODUCTION_HISTORY',CASE WHEN n=1 THEN '2026-01-01T00:00:00'
               ELSE '2026-11-26T15:00:00.000000+00:00' END,1,2,1,1.5,10,'QUANTITY'
      FROM seq""",(count,))
    return c


class HistoryBudgetPriorityTests(unittest.TestCase):
    def test_real_200001_rows_preserve_budget_before_bad_clock(self):
        c=budget_db(200001)
        try:
            with self.assertRaisesRegex(ValueError,"HISTORY_READER_ROW_BUDGET_EXHAUSTED"):
                history.read_as_of(c, **KEY, as_of=CUT)
        finally:
            c.close()


def freshness_fixture(directory, count_per=10, *, stale_day=date(2026,11,5)):
    """Actual SQLite observer universe plus historical store; four contexts."""
    observer = sqlite3.connect(":memory:")
    observer.executescript("""CREATE TABLE candidate_universe(
       ticker TEXT,instrument_type TEXT,market TEXT,settlement TEXT,status TEXT);
       CREATE TABLE financial_instrument_catalog(
       ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT);""")
    path = Path(directory) / "fresh.db"
    connection = sqlite3.connect(path)
    connection.execute("""CREATE TABLE history_canonical_v2(
       symbol TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,
       date TEXT,price_basis TEXT,adjustment_basis TEXT,open REAL,high REAL,low REAL,close REAL)""")
    contexts = (("ACCIONES","A-24HS",stale_day),("ACCIONES","INMEDIATA",stale_day),
                ("ACCIONES","INMEDIATA",date(2026,11,25)),("CEDEARS","INMEDIATA",date(2026,11,25)))
    for group,(family,settlement,day) in enumerate(contexts):
        for idx in range(count_per):
            symbol=f"SYN{group}_{idx:06d}"
            observer.execute("INSERT INTO candidate_universe VALUES(?,?,?,?,?)",(symbol,family,"BYMA",settlement,"AVAILABLE"))
            observer.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?)",(symbol,family,"BYMA","ARS",settlement))
            connection.execute("INSERT INTO history_canonical_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol,family,"BYMA","ARS",settlement,day.isoformat(),"RAW","RAW_NO_ADJUSTMENT",1,2,1,1.5))
    connection.commit(); connection.close()
    return observer,path


class FreshnessCalendarMemoTests(unittest.TestCase):
    def test_calendar_context_reused_per_invocation_not_across_t1_or_cedear(self):
        with tempfile.TemporaryDirectory() as d:
            observer,path=freshness_fixture(d)
            try:
                calls=[]
                real=freshness._freshness
                def observed(*args,**kwargs):
                    calls.append((args,kwargs))
                    return real(*args,**kwargs)
                with patch.object(freshness,"_freshness",observed):
                    first=freshness.freshness_qualified_metrics(observer,path,expected_session_date=date(2026,11,27))
                    self.assertEqual(len(calls),4)
                    self.assertEqual(len(first["instrument_rows"]),40)
                    group={row["symbol"].split("_")[0]:row["business_gap"] for row in first["instrument_rows"]}
                    self.assertEqual(int(group["SYN0"]),int(group["SYN1"])+1)
                    self.assertEqual(group["SYN2"],"2")
                    self.assertEqual(group["SYN3"],"1")
                    second=freshness.freshness_qualified_metrics(observer,path,expected_session_date=date(2026,11,30))
                    self.assertEqual(len(calls),8)
                    self.assertNotEqual(first["instrument_rows"],second["instrument_rows"])
                    unsupported=freshness.freshness_qualified_metrics(observer,path,expected_session_date=date(2027,1,4))
                    self.assertEqual(unsupported["reason"],"FRESHNESS_CALENDAR_YEAR_NOT_AUDITED")
                    self.assertFalse(unsupported["available"])
                    self.assertEqual(len(calls),8)
                    self.assertEqual(unsupported["readiness_implication"],"NONE")
            finally:
                observer.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
