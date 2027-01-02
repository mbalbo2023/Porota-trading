"""The COLD fallback must never authorize an unverified archive cursor."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bl_candle_engine import Bar, CandleArchive, Series, init_schema, stamp
from cv_history_store_adapter_hf6 import HistoricalStore
from rc6_local_eod_history import RESERVE, consolidate

EOD = datetime(2026, 10, 16, 20, 20, tzinfo=timezone.utc)
SERIES = Series("SYNTHETIC", "ACCIONES", "BYMA", "ARS", "A-24HS", "1m",
                "PRODUCTION_PAPER_SNAPSHOTS", "RAW", "OBSERVED_NOMINAL_PRICE",
                "TRADE_SAMPLES", "UNKNOWN")
TABLES = ("local_eod_cursor_v1", "local_eod_receipts_v1", "local_eod_provenance_v1",
          "candle_series", "candle_versions", "history_local_daily_v1")


class LocalEodCursorIntegrity(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.hot = HistoricalStore(str(root / "hot.db"))
        self.cold = root / "cold.db"
        init_schema(self.hot)
        with self.hot.connect() as db:
            db.executescript("""
                CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,
                    real_orders_sent INTEGER,session_state TEXT,heartbeat_at TEXT);
                CREATE TABLE paper_positions(status TEXT);
            """)
            db.execute("INSERT INTO observer_state VALUES(1,?,?,?,?)",
                       ("PRODUCTION_PAPER", 0, "MARKET_CLOSED", stamp(EOD)))
        self.bar(0)

    def bar(self, minute):
        at = datetime(2026, 10, 16, 14, minute, tzinfo=timezone.utc)
        value = Decimal(100 + minute)
        CandleArchive(self.hot).put(SERIES, Bar(stamp(at), value, value, value, value,
            samples=1, quality="SAMPLED"), known_at=at + timedelta(minutes=1))

    def run_archive(self, seconds=0, *, batch_size=500):
        return consolidate(self.hot.path, self.cold, as_of=EOD+timedelta(seconds=seconds),
                           free_bytes=RESERVE, batch_size=batch_size)

    def cold_change(self, sql):
        # Intentional fixture corruption, not a production repair.
        with closing(sqlite3.connect(str(self.cold))) as db, db:
            db.execute(sql)

    def cold_state(self):
        with closing(sqlite3.connect(str(self.cold))) as db:
            return {name: [tuple(row) for row in db.execute(
                    "SELECT * FROM "+name+" ORDER BY rowid")] for name in TABLES}

    def assert_blocked_without_progress(self, expected):
        before = self.cold_state()
        for seconds in (1, 2):
            result = self.run_archive(seconds)
            self.assertEqual((result["state"], result.get("reason")), ("BLOCKED", expected))
            self.assertEqual(self.cold_state(), before)

    def test_ready_pointer_missing_own_receipt_does_not_republish_ready(self):
        self.assertEqual(self.run_archive()["state"], "LOCAL_EOD_READY")
        self.cold_change("DELETE FROM local_eod_receipts_v1")
        self.assert_blocked_without_progress("LOCAL_EOD_COLD_CURSOR_RECEIPT_MISSING")

    def test_backlog_pointer_missing_receipt_cannot_skip_a_gap_and_copy_successor(self):
        self.bar(1)
        self.assertEqual(self.run_archive(batch_size=1)["state"], "BACKLOG")
        self.cold_change("DELETE FROM local_eod_receipts_v1")
        self.assert_blocked_without_progress("LOCAL_EOD_COLD_CURSOR_RECEIPT_MISSING")

    def test_fallback_hot_high_water_regression_blocks_without_cursor_rewrite(self):
        self.bar(1)
        self.assertEqual(self.run_archive(batch_size=1)["state"], "BACKLOG")
        with self.hot.connect() as db:
            # Model a drifted HOT DB with the same inode and a missing prefix.
            db.execute("DELETE FROM candle_versions")
        self.assert_blocked_without_progress("LOCAL_EOD_HOT_CURSOR_REGRESSION")

    def test_malformed_cold_cursor_cannot_become_ready(self):
        self.assertEqual(self.run_archive()["state"], "LOCAL_EOD_READY")
        self.cold_change("UPDATE local_eod_cursor_v1 SET cursor='not-an-integer'")
        self.assert_blocked_without_progress("LOCAL_EOD_COLD_CURSOR_INVALID")

    def test_valid_backlog_drains_and_idle_does_not_rewrite_unique_receipts(self):
        self.bar(1)
        first = self.run_archive(batch_size=1)
        self.assertEqual((first["state"], first["imported"]), ("BACKLOG", 1))
        second = self.run_archive(1, batch_size=1)
        self.assertEqual((second["state"], second["imported"]), ("LOCAL_EOD_READY", 1))
        clean = self.cold_state()
        self.assertEqual(len(clean["local_eod_receipts_v1"]), 2)
        self.assertEqual(len(clean["candle_versions"]), 2)
        idle = self.run_archive(2)
        self.assertTrue(idle["idle_fast_path"])
        self.assertEqual(idle["imported"], 0)
        self.assertEqual(self.cold_state(), clean)

    def test_ready_pointer_with_new_hot_revision_copies_only_new_content(self):
        first = self.run_archive()
        self.assertEqual((first["state"], first["imported"]), ("LOCAL_EOD_READY", 1))
        prior = self.cold_state()["local_eod_receipts_v1"]
        self.bar(1)
        second = self.run_archive(1)
        self.assertEqual((second["state"], second["imported"]), ("LOCAL_EOD_READY", 1))
        receipts = self.cold_state()["local_eod_receipts_v1"]
        self.assertEqual(receipts[:1], prior)
        self.assertEqual(len(receipts), 2)


if __name__ == "__main__":
    unittest.main()
