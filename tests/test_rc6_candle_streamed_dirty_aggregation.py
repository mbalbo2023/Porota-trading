"""Bound dirty-bar aggregation rows without changing sampled candle authority."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import ConversionSyntax, InvalidOperation
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bl_candle_engine import (
    CandleArchive, CandleSampleClockError, SampleMaterializer, Series,
    _insert_sampled_trade, init_schema, stamp,
)

CUT = datetime(2026, 12, 23, 19, 50, tzinfo=timezone.utc)
EVENT = CUT - timedelta(seconds=30)
KEY = ("SYNTHETIC", "ACCIONES", "BYMA", "ARS", "A-24HS")


class _TrackedRow:
    def __init__(self, row, tracker):
        self.row = row
        self.tracker = tracker
        tracker.live += 1
        tracker.peak = max(tracker.peak, tracker.live)
        tracker.seen += 1

    def __getitem__(self, key):
        return self.row[key]

    def __del__(self):
        self.tracker.live -= 1


class _Store:
    """Actual SQLite plus row-lifetime instrumentation, no broker/provider."""
    def __init__(self, path):
        self.path = path
        self.live = self.peak = self.seen = 0

    def row_factory(self, cursor, values):
        row = sqlite3.Row(cursor, values)
        if {"event_at", "received_at", "price"} <= set(row.keys()):
            return _TrackedRow(row, self)
        return row

    def connect(self):
        c = sqlite3.connect(self.path)
        c.row_factory = self.row_factory
        return c


def _series(resolution="1m"):
    return Series(*KEY, resolution, "IOL_REST_TRADE_SAMPLE", "RAW",
                  "OBSERVED_NOMINAL_PRICE", "TRADE_SAMPLES", "UNKNOWN", "1")


class StreamedDirtyAggregationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = _Store(str(Path(self.tmp.name) / "candle.db"))
        init_schema(self.store)
        with closing(self.store.connect()) as c, c:
            # Narrow fixture: unrelated snapshot producer absent, native
            # writer retains its real PAPER state check and real schema.
            c.execute("CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY)")
            c.execute("CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INTEGER)")
            c.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0)")
        self.worker = SampleMaterializer(self.store)

    def _trade(self, n, event, received, price):
        digest = f"{n:064x}"
        with closing(self.store.connect()) as c, c:
            self.assertTrue(_insert_sampled_trade(
                c, KEY, source="IOL_REST_TRADE_SAMPLE", event=stamp(event),
                received=stamp(received), price=price, receipt_id=digest,
                wire_sha256=digest, cash_multiplier="1"))

    def _state(self):
        with closing(self.store.connect()) as c:
            return {
                name: [tuple(row) for row in c.execute("SELECT * FROM " + name)]
                for name in ("candle_versions", "candle_dirty", "candle_worker_state",
                             "observer_state")
            }

    def _bar(self, resolution, at=CUT):
        bars = CandleArchive(self.store).read(_series(resolution), as_of=at, qualities=None)
        self.assertEqual(len(bars), 1)
        return bars[0]

    def test_unbounded_bar_rows_are_not_retained(self):
        self._trade(1, EVENT, EVENT, "100")
        # Synthetic dense persisted rows (not a claim of wire throughput).
        # Both actual 1m/5m native queue entries already exist.
        with closing(self.store.connect()) as c, c:
            for resolution in ("1m", "5m"):
                key = _series(resolution).key
                rows = [(key, stamp(EVENT + timedelta(microseconds=i)),
                         str(100 + (i % 31)), stamp(EVENT + timedelta(microseconds=i)), i + 1)
                        for i in range(1, 1024)]
                c.executemany("INSERT INTO candle_samples VALUES(?,?,?,?,?)", rows)
        self._trade(1025, EVENT + timedelta(microseconds=1023),
                    EVENT + timedelta(microseconds=1024), "77")
        self.assertEqual(self.worker.tick(CUT, batch_size=2)["versions"], 2)
        self.assertEqual(self.store.seen, 2050)
        self.assertEqual(self.store.live, 0)
        for resolution in ("1m", "5m"):
            bar = self._bar(resolution)
            self.assertEqual((bar["open"], bar["high"], bar["low"], bar["close"]),
                             ("100", "130", "77", "77"))
            self.assertEqual((bar["samples"], bar["quality"]), (1025, "CONFLICT"))
            self.assertEqual((bar["trades"], bar["volume"], bar["vwap"]), (None, None, None))
        self.assertLessEqual(self.store.peak, 3, "sample rows retained with cardinality")
        self.assertEqual(self._state()["observer_state"], [(1, "PRODUCTION_PAPER", 0)])

    def test_price_error_does_not_obscure_later_clock_failure(self):
        self._trade(1, EVENT, EVENT, "100")
        self._trade(2, EVENT + timedelta(seconds=1), CUT + timedelta(seconds=2), "101")
        with closing(self.store.connect()) as c, c:
            c.execute("UPDATE candle_samples SET price='invalid' WHERE event_at=?", (stamp(EVENT),))
        before = self._state()
        with self.assertRaisesRegex(CandleSampleClockError, "CANDLE_SAMPLE_RECEIPT_AFTER_CUT"):
            self.worker.tick(CUT)
        self.assertEqual(self._state(), before)
        with self.assertRaises(InvalidOperation):
            self.worker.tick(CUT + timedelta(seconds=3))
        self.assertEqual(self._state(), before)

    def test_mixed_corrupt_prices_preserve_conversion_before_extrema(self):
        for offset, price in enumerate(("100", "101", "102", "103")):
            event = EVENT + timedelta(seconds=offset)
            self._trade(offset + 1, event, event, price)
        with closing(self.store.connect()) as c, c:
            c.execute("UPDATE candle_samples SET price='NaN' WHERE event_at=?",
                      (stamp(EVENT + timedelta(seconds=1)),))
        # NaN conversion succeeds but comparisons fail. A later invalid SQL
        # TEXT or BLOB conversion must retain original higher priority.
        for invalid, expected, args in (
            ("invalid", InvalidOperation, ([ConversionSyntax],)),
            (b"invalid", TypeError, ("conversion from bytes to Decimal is not supported",)),
        ):
            with self.subTest(invalid=invalid):
                with closing(self.store.connect()) as c, c:
                    c.execute("UPDATE candle_samples SET price=? WHERE event_at=?",
                              (invalid, stamp(EVENT + timedelta(seconds=2))))
                    kind = c.execute("SELECT typeof(price) FROM candle_samples WHERE event_at=?",
                                     (stamp(EVENT + timedelta(seconds=2)),)).fetchone()[0]
                self.assertEqual(kind, "blob" if isinstance(invalid, bytes) else "text")
                before = self._state()
                with self.assertRaises(expected) as failure:
                    self.worker.tick(CUT)
                self.assertEqual(failure.exception.args, args)
                self.assertEqual(self._state(), before)
        with closing(self.store.connect()) as c, c:
            c.execute("UPDATE candle_samples SET price='102' WHERE event_at=?",
                      (stamp(EVENT + timedelta(seconds=2)),))
        before = self._state()
        with self.assertRaises(InvalidOperation) as failure:
            self.worker.tick(CUT)
        self.assertEqual(failure.exception.args, ([InvalidOperation],))
        self.assertEqual(self._state(), before)

    def test_distinct_clock_order_and_late_revision(self):
        self._trade(1, EVENT, EVENT + timedelta(seconds=2), "101")
        self._trade(2, EVENT + timedelta(seconds=1), EVENT + timedelta(seconds=1), "100")
        self.assertEqual(self.worker.tick(CUT)["versions"], 2)
        for resolution in ("1m", "5m"):
            before = self._bar(resolution)
            self.assertEqual((before["open"], before["close"], before["samples"], before["quality"]),
                             ("101", "100", 2, "SAMPLED"))
        later = CUT + timedelta(seconds=3)
        self._trade(3, EVENT + timedelta(seconds=1), later, "105")
        self.assertEqual(self.worker.tick(later)["versions"], 2)
        for resolution in ("1m", "5m"):
            self.assertEqual(self._bar(resolution)["samples"], 2)
            after = self._bar(resolution, at=later)
            self.assertEqual((after["open"], after["high"], after["low"], after["close"], after["quality"]),
                             ("101", "105", "100", "105", "CONFLICT"))
        self.assertEqual(self.worker.tick(later + timedelta(seconds=1))["versions"], 0)


if __name__ == "__main__":
    unittest.main()
