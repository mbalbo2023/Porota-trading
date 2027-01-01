"""Retired provider evidence remains historical, never current IOL radar."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from rc6_dynamic_universe.runtime import read_runtime


UTC = timezone.utc
CUT = datetime(2026, 12, 26, 3, tzinfo=UTC)  # midnight in Argentina, not UTC
KEY = ("T0", "ACCIONES", "BYMA", "ARS", "A-24HS")
ARCHIVED = "PPI_CATALOG:2026-12-24T14:00:00+00:00"


class RuntimeSourceCutover(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "paper.sqlite"
        with sqlite3.connect(self.db) as db:
            db.executescript("""
            CREATE TABLE observer_state(id INTEGER, mode TEXT, real_orders_sent INTEGER);
            INSERT INTO observer_state VALUES (1,'PRODUCTION_PAPER',0);
            CREATE TABLE financial_instrument_catalog(ticker TEXT,instrument_type TEXT,
              market TEXT,currency TEXT,settlement TEXT,status TEXT,capability TEXT);
            CREATE TABLE paper_positions(paper_id INTEGER,symbol TEXT,asset_class TEXT,
              market TEXT,currency TEXT,settlement TEXT,status TEXT);
            CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,symbol TEXT,asset_class TEXT,
              market TEXT,currency TEXT,settlement TEXT,last TEXT,trade_at TEXT,
              book_at TEXT,observed_at TEXT,bid TEXT,ask TEXT,bid_size TEXT,ask_size TEXT,
              last_kind TEXT,metadata_source TEXT);
            CREATE TABLE ppi_intraday_points(symbol TEXT,asset_class TEXT,market TEXT,
              currency TEXT,settlement TEXT,event_at TEXT,first_received_at TEXT,
              last_verified_at TEXT,price TEXT,volume TEXT,source TEXT);
            """)
            db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,'AVAILABLE','READY_PAPER_SPOT')", KEY)
            db.execute("INSERT INTO paper_positions VALUES(1,?,?,?,?,?,'OPEN')", KEY)

    def snapshot(self, trade, received, source):
        with sqlite3.connect(self.db) as db:
            db.execute("""INSERT INTO market_snapshots(symbol,asset_class,market,currency,
              settlement,last,trade_at,book_at,observed_at,bid,ask,bid_size,ask_size,
              last_kind,metadata_source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (*KEY, "102", trade.isoformat(), trade.isoformat(), received.isoformat(),
               "100", "101", "10", "10", "TRADE", source))

    def intraday(self, event, received):
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO ppi_intraday_points VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (*KEY, event.isoformat(), received.isoformat(), received.isoformat(),
                        "100", "1", "PPI_MARKETDATA_INTRADAY"))

    def read(self, at, **kwargs):
        before = sha256(self.db.read_bytes()).hexdigest()
        result = read_runtime(self.db, as_of=at, **kwargs)
        self.assertEqual(sha256(self.db.read_bytes()).hexdigest(), before)
        self.assertEqual(result["opened"], [KEY])
        self.assertEqual(result["safety"]["real_orders_sent"], 0)
        self.assertEqual(result["source_database_effect"], "READ_ONLY")
        return result["observations"]

    def test_current_iol_live_projection_excludes_retired_and_delayed_book(self):
        self.snapshot(CUT - timedelta(seconds=20), CUT - timedelta(seconds=10), ARCHIVED)
        self.snapshot(CUT - timedelta(seconds=5), CUT + timedelta(seconds=4), ARCHIVED)
        self.snapshot(CUT + timedelta(seconds=9), CUT + timedelta(seconds=12), "IOL_REST")
        observed = self.read(CUT + timedelta(seconds=20), market_provider="IOL_REST",
                             live_selection=True)
        self.assertEqual([row["source"] for row in observed], ["IOL_REST"])
        self.assertIs(observed[0]["useful"], True)
        self.assertIs(observed[0]["book_useful"], True)

    def test_retired_rows_cannot_starve_native_within_observation_limit(self):
        self.snapshot(CUT + timedelta(seconds=1), CUT + timedelta(seconds=2), "IOL_REST")
        for second in (3, 5, 7):
            self.snapshot(CUT + timedelta(seconds=second), CUT + timedelta(seconds=second+1), ARCHIVED)
        observed = self.read(CUT + timedelta(seconds=20), market_provider="IOL_REST",
                             live_selection=True, row_limit=2)
        self.assertEqual([row["source"] for row in observed], ["IOL_REST"])

    def test_legacy_invocation_cannot_restore_retired_current_intraday(self):
        self.snapshot(CUT + timedelta(seconds=1), CUT + timedelta(seconds=2), ARCHIVED)
        self.intraday(CUT + timedelta(seconds=3), CUT + timedelta(seconds=4))
        self.snapshot(CUT + timedelta(seconds=5), CUT + timedelta(seconds=6), "IOL_REST")
        observed = self.read(CUT + timedelta(seconds=20), market_provider="PPI")
        self.assertEqual([row["source"] for row in observed], ["IOL_REST"])

    def test_pre_cutover_art_replay_preserves_historical_source_and_clocks(self):
        at = CUT - timedelta(seconds=1)
        observed_at = at - timedelta(seconds=20)
        received = at - timedelta(seconds=10)
        self.snapshot(observed_at, received, ARCHIVED)
        self.intraday(observed_at, received)
        replay = self.read(at, market_provider="PPI")
        self.assertEqual([row["source"] for row in replay],
                         ["PPI_MARKETDATA_INTRADAY", "PPI_MARKETDATA_CURRENT"])
        self.assertEqual(replay[-1]["source_at"], observed_at.isoformat())
        self.assertEqual(replay[-1]["received_at"], received.isoformat())
        self.assertIs(replay[-1]["useful"], True)
        self.assertIs(replay[-1]["book_useful"], True)

    def test_unknown_snapshot_is_not_relabelled_as_iol(self):
        self.snapshot(CUT + timedelta(seconds=1), CUT + timedelta(seconds=2), "PRODUCTION_PAPER")
        observed = self.read(CUT + timedelta(seconds=20), market_provider="IOL_REST",
                             live_selection=True)
        self.assertEqual([row["source"] for row in observed], ["NO_VERIFICADO"])
        self.assertIs(observed[0]["useful"], False)
        self.assertIs(observed[0]["book_useful"], False)


if __name__ == "__main__":
    unittest.main()
