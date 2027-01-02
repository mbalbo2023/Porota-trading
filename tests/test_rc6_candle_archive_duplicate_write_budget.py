"""Exact raw archive replay is not another physical SQLite mutation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from bl_candle_engine import archive_raw, init_schema, record_iol_trade_sample
from rc6_iol_intraday import freeze_stream_window
from rc6_iol_market_data import IOLObservation, MarketCapture
from rc6_market_quote_contract import D, Quote

AT = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)
KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")


class Store:
    """Synthetic SQLite fixture; initialize with the actual candle schema."""
    def __init__(self, path):
        self.path = path

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=3)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA wal_autocheckpoint=0")
        return connection


def observation(at, *, digest="a" * 64, nominal="10", trade_at=AT):
    captured = MarketCapture(trade_at.isoformat(), at.isoformat(), digest)
    quote = Quote(KEY[0], KEY[1], KEY[4], D(100), D(99), D(101), D(10), D(10),
                  at.isoformat(), currency=KEY[3], market=KEY[2],
                  metadata_source="IOL_REST", book_at=at.isoformat(),
                  trade_at=trade_at.isoformat(), last_kind="TRADE",
                  iol_trade_evidence={"identity": list(KEY), "trade_at": trade_at.isoformat(),
                                      "gateway_generation": "b" * 64,
                                      "stream_session": "c" * 64, "day_nominals": nominal})
    return IOLObservation(quote, captured, captured)


class TestRawArchiveReplayWriteBudget(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Store(str(Path(work.name) / "observer.db"))
        # Hold one connection so the WAL remains present across independent
        # commits. Disable autocheckpoint only in this synthetic fixture.
        self.db = self.store.connect()
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.db.execute("CREATE TABLE observer_state (id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INTEGER)")
        self.db.execute("INSERT INTO observer_state VALUES (1, 'PRODUCTION_PAPER', 0)")
        self.db.commit()
        init_schema(self.store)

    def sequence(self):
        row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='historical_raw_archive'").fetchone()
        return row[0] if row else 0

    def wal_bytes(self):
        return Path(self.store.path + "-wal").stat().st_size

    def archive_rows(self):
        return [tuple(row) for row in self.db.execute("SELECT * FROM historical_raw_archive ORDER BY id")]

    def test_active_iol_trade_replay_no_sequence_or_wal_amplification(self):
        first = observation(AT)
        self.assertTrue(record_iol_trade_sample(self.store, first, as_of=AT))
        before, sequence, wal = self.archive_rows(), self.sequence(), self.wal_bytes()
        self.assertEqual(len(before), 1)
        # A new capture receipt clock does not alter the already known body
        # hash/key. The existing source contract must retain the first row.
        for seconds in range(1, 65):
            at = AT + timedelta(seconds=seconds)
            self.assertFalse(record_iol_trade_sample(self.store, observation(at), as_of=at))
        self.assertEqual(self.archive_rows(), before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM candle_samples").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM candle_dirty").fetchone()[0], 2)
        self.assertEqual(self.sequence(), sequence)
        self.assertEqual(self.wal_bytes(), wal)

    def test_frozen_iol_window_replay_preserves_first_proof_without_write(self):
        window = {"proof": {"identity": list(KEY), "generation": "b" * 64,
                            "trades": [], "end_at": AT.isoformat()}}
        with self.db:
            key = freeze_stream_window(self.db, window, AT)
        before, sequence, wal = self.archive_rows(), self.sequence(), self.wal_bytes()
        for i in range(1, 17):
            with self.db:
                self.assertEqual(freeze_stream_window(self.db, window, AT+timedelta(seconds=i)), key)
        self.assertEqual(self.archive_rows(), before)
        self.assertEqual(self.sequence(), sequence)
        self.assertEqual(self.wal_bytes(), wal)

    def test_distinct_digest_counter_revision_and_full_identity_are_not_suppressed(self):
        self.assertTrue(record_iol_trade_sample(self.store, observation(AT), as_of=AT))
        later = AT + timedelta(seconds=1)
        # Same sampled price/event but a changed native cumulative counter
        # remains independent raw evidence; two canonical sample series only.
        self.assertTrue(record_iol_trade_sample(self.store, observation(later, nominal="11"), as_of=later))
        self.assertTrue(record_iol_trade_sample(self.store, observation(later, nominal="11", digest="d"*64), as_of=later))
        self.assertEqual(len(self.archive_rows()), 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM candle_samples").fetchone()[0], 2)
        with self.db:
            self.assertTrue(archive_raw(self.db, origin="OTHER_PROVIDER", row_key="same",
                                        payload={"key": list(KEY)}, recorded_at=later, quality="SAMPLED"))
            self.assertTrue(archive_raw(self.db, origin="OTHER_PROVIDER", row_key="different",
                                        payload={"key": list(KEY)}, recorded_at=later, quality="SAMPLED"))
            self.assertTrue(archive_raw(self.db, origin="ANOTHER_ORIGIN", row_key="same",
                                        payload={"key": list(KEY)}, recorded_at=later, quality="SAMPLED"))
        self.assertEqual(len(self.archive_rows()), 6)

    def test_concurrent_exact_retries_keep_unique_archive_and_sequence(self):
        def attempt(_):
            return record_iol_trade_sample(self.store, observation(AT), as_of=AT)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 1)
        self.assertEqual(len(self.archive_rows()), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM candle_samples").fetchone()[0], 2)
        self.assertEqual(self.sequence(), 1)

    def test_actual_paper_snapshot_writer_preserves_fresh_capture_rows(self):
        from be_paper_engine import PaperStore
        with TemporaryDirectory() as directory:
            store = PaperStore(str(Path(directory)/"paper.db"))
            for seconds in range(9):
                at=AT+timedelta(seconds=seconds)
                sample=observation(at)
                # Production scanner persists the receipt and candle sample
                # in one transaction; new receipt clocks still get a snapshot.
                store.add_quote(sample.quote, iol_candle_observation=sample,
                                iol_sample_as_of=at)
            with closing(store.connect()) as c:
                self.assertEqual(c.execute("SELECT count(*) FROM market_snapshots").fetchone()[0], 9)
                self.assertEqual(c.execute("SELECT count(*) FROM historical_raw_archive").fetchone()[0], 1)
                self.assertEqual(c.execute("SELECT count(*) FROM candle_samples").fetchone()[0], 2)
                self.assertEqual(c.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()[:],
                                 ("PRODUCTION_PAPER", 0))
                self.assertEqual(c.execute("SELECT seq FROM sqlite_sequence WHERE name='historical_raw_archive'").fetchone()[0],
                                 1)

    def test_invalid_replayed_timestamp_still_rejected_and_paper_guard_unchanged(self):
        self.assertTrue(record_iol_trade_sample(self.store, observation(AT), as_of=AT))
        before=self.archive_rows()
        with self.db:
            self.assertTrue(archive_raw(self.db, origin="OTHER_PROVIDER", row_key="x",
                                        payload={"price":"100"}, recorded_at=AT))
            with self.assertRaises(ValueError):
                archive_raw(self.db, origin="OTHER_PROVIDER", row_key="x",
                            payload={"price":"100"}, recorded_at="not-a-clock")
            self.db.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
        self.assertFalse(record_iol_trade_sample(self.store, observation(AT, digest="d"*64), as_of=AT))
        self.assertEqual(self.archive_rows()[:-1], before)
        self.assertEqual(len(self.archive_rows()), 2)


if __name__ == "__main__":
    unittest.main()
