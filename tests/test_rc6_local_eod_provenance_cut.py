"""Cold provenance must describe the immutable source revision's own cut."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bl_candle_engine import SampleMaterializer, _insert_sampled_trade, init_schema, stamp
from cv_history_store_adapter_hf6 import HistoricalStore
import rc6_local_eod_history as local

KEY = ("SYNTHETIC", "ACCIONES", "BYMA", "ARS", "A-24HS")
FIRST = datetime(2026, 10, 16, 14, 0, 5, tzinfo=timezone.utc)
FIRST_RECEIVED = FIRST + timedelta(seconds=5)
REVISION = datetime(2026, 10, 16, 14, 5, 0, tzinfo=timezone.utc)
LATE = FIRST + timedelta(seconds=15)
LATE_RECEIVED = REVISION + timedelta(seconds=30)
EOD = datetime(2026, 10, 16, 20, 20, 0, tzinfo=timezone.utc)


def record(store, n, event, received, price):
    receipt = f"{n:064x}"
    with store.connect() as db:
        assert _insert_sampled_trade(db, KEY, source="IOL_REST_TRADE_SAMPLE",
            event=stamp(event), received=stamp(received), price=price,
            receipt_id=receipt, wire_sha256=receipt, cash_multiplier="1")


def hot_state(store):
    with store.connect() as db:
        return {name: [tuple(row) for row in db.execute("SELECT * FROM " + name)]
                for name in ("candle_samples", "candle_dirty", "candle_versions", "observer_state",
                             "historical_raw_archive", "candle_worker_state")}


def cold_provenance(path):
    with sqlite3.connect(path) as db:
        return db.execute("""SELECT version_id,event_at_first,event_at_last,
            received_at_first,received_at_last,source_known_at,published_at
            FROM local_eod_provenance_v1 ORDER BY version_id""").fetchall()


class ColdProvenanceTests(unittest.TestCase):
    def test_dirty_late_native_receipt_not_attributed_to_old_cold_revision(self):
        with tempfile.TemporaryDirectory(prefix="rc6-eod-cut-") as temp:
            store = HistoricalStore(str(Path(temp) / "hot.db"))
            cold = Path(temp) / "cold.db"
            init_schema(store)
            with store.connect() as db:
                db.executescript("""CREATE TABLE observer_state(id INTEGER PRIMARY KEY,
                    mode TEXT,real_orders_sent INTEGER,session_state TEXT,heartbeat_at TEXT);
                    CREATE TABLE paper_positions(status TEXT);
                    CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY);""")
                db.execute("INSERT INTO observer_state VALUES(1,?,?,?,?)",
                           ("PRODUCTION_PAPER", 0, "MARKET_CLOSED", stamp(EOD)))

            worker = SampleMaterializer(store)
            record(store, 1, FIRST, FIRST_RECEIVED, "100")
            self.assertEqual(worker.tick(REVISION)["versions"], 2)
            # The second fact belongs to the same 1m/5m buckets but arrives
            # only after publication of both first HOT versions.
            record(store, 2, LATE, LATE_RECEIVED, "101")
            earlier = hot_state(store)
            self.assertEqual(len(earlier["candle_dirty"]), 2)
            self.assertEqual(len(earlier["candle_versions"]), 2)

            first = local.consolidate(store.path, cold, as_of=EOD, free_bytes=local.RESERVE)
            self.assertEqual((first["state"], first["imported"], first["real_orders_sent"]),
                             ("LOCAL_EOD_READY", 2, 0))
            self.assertEqual(hot_state(store), earlier)
            captured = cold_provenance(cold)
            self.assertEqual(len(captured), 2)
            expected_old = (stamp(FIRST), stamp(FIRST), stamp(FIRST_RECEIVED),
                            stamp(FIRST_RECEIVED), stamp(REVISION), stamp(EOD))
            for version in captured:
                self.assertEqual(version[1:], expected_old)

            # Publish the proper successor at its actual later knowledge cut;
            # the next EOD batch now includes its two genuine sample clocks.
            successor_known = LATE_RECEIVED + timedelta(seconds=1)
            self.assertEqual(worker.tick(successor_known)["versions"], 2)
            updated_hot = hot_state(store)
            second_cut = EOD + timedelta(seconds=1)
            second = local.consolidate(store.path, cold, as_of=second_cut, free_bytes=local.RESERVE)
            self.assertEqual((second["state"], second["imported"], second["real_orders_sent"]),
                             ("LOCAL_EOD_READY", 2, 0))
            self.assertEqual(hot_state(store), updated_hot)
            after = cold_provenance(cold)
            self.assertEqual(after[:2], captured)
            self.assertEqual(len(after), 4)
            expected_new = (stamp(FIRST), stamp(LATE), stamp(FIRST_RECEIVED),
                            stamp(LATE_RECEIVED), stamp(successor_known), stamp(second_cut))
            for version in after[2:]:
                self.assertEqual(version[1:], expected_new)
