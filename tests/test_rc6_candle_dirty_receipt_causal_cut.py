"""A dirty candle must never know a source receipt later than its locked cut."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from be_paper_engine import PaperStore
from bl_candle_engine import CandleArchive, SampleMaterializer, Series, _insert_sampled_trade, stamp


CLOSE = datetime(2026, 12, 23, 19, 50, tzinfo=timezone.utc)
EVENT = CLOSE - timedelta(seconds=5)
RECEIPT = CLOSE + timedelta(seconds=15)
KEY = ("SYNTHETIC", "ACCIONES", "BYMA", "ARS", "A-24HS")


@pytest.fixture
def store(tmp_path):
    store = PaperStore(str(tmp_path / "synthetic.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    return store


def trade(store, n, *, event, received, price, key=KEY):
    digest = f"{n:064x}"
    with closing(store.connect()) as db, db:
        assert _insert_sampled_trade(db, key, source="IOL_REST_TRADE_SAMPLE",
            event=stamp(event), received=stamp(received), price=price,
            receipt_id=digest, wire_sha256=digest, cash_multiplier="1")


def series(resolution):
    return Series(*KEY, resolution, "IOL_REST_TRADE_SAMPLE", "RAW",
        "OBSERVED_NOMINAL_PRICE", "TRADE_SAMPLES", "UNKNOWN", "1")


def all_rows(store, names):
    with closing(store.connect()) as db:
        return {name: [tuple(row) for row in db.execute("SELECT * FROM " + name)]
                for name in names}


def state(store):
    return all_rows(store, ("candle_series", "candle_samples", "historical_raw_archive",
        "candle_dirty", "candle_versions", "candle_worker_state", "market_snapshots",
        "candle_rejections", "observer_state"))


def unchanged_sources(store, original):
    now = state(store)
    for table in ("candle_series", "candle_samples", "historical_raw_archive",
                  "market_snapshots", "candle_rejections", "observer_state"):
        assert now[table] == original[table]
    with closing(store.connect()) as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


def check_sampled(archive, resolution, as_of, *, expected_count, quality="SAMPLED"):
    s = series(resolution)
    assert archive.read(s, as_of=stamp(as_of)) == []
    bars = archive.read(s, as_of=stamp(as_of), qualities=None)
    assert len(bars) == 1
    bar = bars[0]
    assert bar["known_at"] == stamp(as_of)
    assert bar["quality"] == quality and bar["synthetic"] is False
    assert bar["samples"] == expected_count
    assert all(bar[key] is None for key in ("volume", "trades", "vwap"))
    return bar


def test_late_native_receipt_never_published_at_earlier_dirty_cut(store):
    worker = SampleMaterializer(store)
    archive = CandleArchive(store)
    worker.tick(CLOSE - timedelta(seconds=10))
    trade(store, 1, event=EVENT, received=RECEIPT, price="100")
    prior = state(store)
    assert len(prior["candle_dirty"]) == 2 and not prior["candle_versions"]
    with pytest.raises(ValueError, match="CANDLE_SAMPLE_RECEIPT_AFTER_CUT"):
        worker.tick(CLOSE)
    assert state(store) == prior
    for resolution in ("1m", "5m"):
        assert archive.read(series(resolution), as_of=stamp(CLOSE), qualities=None) == []
    # First genuinely eligible tick publishes at real supplied cut, not the
    # bar end nor the future receipt's arrival timestamp.
    actual = RECEIPT + timedelta(seconds=1)
    assert worker.tick(actual)["versions"] == 2
    for resolution in ("1m", "5m"):
        assert archive.read(series(resolution), as_of=stamp(CLOSE), qualities=None) == []
        check_sampled(archive, resolution, actual, expected_count=1)
    assert not state(store)["candle_dirty"]
    assert worker.tick(actual + timedelta(seconds=1))["versions"] == 0
    assert len(state(store)["candle_versions"]) == 2
    unchanged_sources(store, prior)


def test_mixed_receipts_do_not_backdate_a_revision(store):
    worker = SampleMaterializer(store)
    archive = CandleArchive(store)
    trade(store, 1, event=EVENT - timedelta(seconds=1), received=EVENT, price="100")
    assert worker.tick(CLOSE)["versions"] == 2
    trade(store, 2, event=EVENT, received=RECEIPT, price="102")
    prior = state(store)
    with pytest.raises(ValueError, match="CANDLE_SAMPLE_RECEIPT_AFTER_CUT"):
        worker.tick(CLOSE + timedelta(seconds=1))
    assert state(store) == prior
    actual = RECEIPT + timedelta(seconds=1)
    assert worker.tick(actual)["versions"] == 2
    for resolution in ("1m", "5m"):
        earlier = check_sampled(archive, resolution, CLOSE, expected_count=1)
        later = check_sampled(archive, resolution, actual, expected_count=2)
        assert earlier["close"] == "100" and later["open"] == "100" and later["close"] == "102"
    assert worker.tick(actual + timedelta(seconds=1))["versions"] == 0
    assert len(state(store)["candle_versions"]) == 4 and not state(store)["candle_dirty"]
    unchanged_sources(store, prior)


def test_other_due_bucket_and_cursor_rollback_if_later_bucket_fails(store):
    worker = SampleMaterializer(store)
    earlier_event = EVENT - timedelta(minutes=6)
    trade(store, 1, event=earlier_event, received=earlier_event, price="99",
          key=("EARLIER", *KEY[1:]))
    trade(store, 2, event=EVENT, received=RECEIPT, price="100")
    prior = state(store)
    # Earliest valid bucket would have been published before the defective
    # bucket; that partial write must roll back with the rest of this tick.
    with pytest.raises(ValueError, match="CANDLE_SAMPLE_RECEIPT_AFTER_CUT"):
        worker.tick(CLOSE)
    assert state(store) == prior
    assert worker.tick(RECEIPT + timedelta(seconds=1))["versions"] == 4
    assert not state(store)["candle_dirty"]
    unchanged_sources(store, prior)


def test_live_cut_advances_under_real_sqlite_writer_lock(store):
    worker = SampleMaterializer(store)
    archive = CandleArchive(store)
    worker.tick(CLOSE - timedelta(seconds=10))
    trade(store, 1, event=EVENT, received=RECEIPT, price="100")
    prior = state(store)
    actual = RECEIPT + timedelta(seconds=1)
    lock_observations = []

    def clock():
        # No mocked lock; a second SQLite connection observes whether the
        # worker has actually acquired the transaction's writer lock.
        with closing(sqlite3.connect(store.path, timeout=0.01)) as probe:
            try:
                probe.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                assert exc.sqlite_errorcode & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                lock_observations.append(True)
                return actual
            else:
                probe.rollback()
                lock_observations.append(False)
                return CLOSE

    outcome = worker.tick(CLOSE, clock_fn=clock)
    assert lock_observations and lock_observations[-1] is True
    assert outcome["versions"] == 2
    for resolution in ("1m", "5m"):
        assert archive.read(series(resolution), as_of=stamp(CLOSE), qualities=None) == []
        check_sampled(archive, resolution, actual, expected_count=1)
    assert worker.tick(actual + timedelta(seconds=1))["versions"] == 0
    unchanged_sources(store, prior)


@pytest.mark.parametrize("bad_receipt", ["2026-12-23T19:49:54.000000+00:00", "MALFORMED"])
def test_stored_receipt_clock_invalid_fails_closed_without_repair(store, bad_receipt):
    worker = SampleMaterializer(store)
    trade(store, 1, event=EVENT, received=EVENT, price="100")
    # Synthetic corruption only; never a proposed repair of actual source.
    with closing(store.connect()) as db, db:
        db.execute("UPDATE candle_samples SET received_at=?", (bad_receipt,))
    prior = state(store)
    with pytest.raises(ValueError, match="CANDLE_SAMPLE_CLOCK_UNVERIFIED"):
        worker.tick(CLOSE)
    assert state(store) == prior


def test_live_worker_reports_typed_error_and_bounded_wait_on_clock_regression(store):
    from bl_candle_engine import run_worker

    worker = SampleMaterializer(store)
    worker.tick(CLOSE - timedelta(seconds=10))
    trade(store, 1, event=EVENT, received=RECEIPT, price="100")
    prior = state(store)

    class SinglePollStop:
        stopped = False
        waits = []

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            self.waits.append(seconds)
            with closing(store.connect()) as db:
                row = db.execute("SELECT cursor,state,detail FROM candle_worker_state WHERE id=1").fetchone()
                assert tuple(row) == (0, "ERROR", "CandleSampleClockError")
            self.stopped = True

    stop = SinglePollStop()
    run_worker(store, stop, clock_fn=lambda: CLOSE)
    assert stop.waits == [2]
    current = state(store)
    assert current["candle_dirty"] == prior["candle_dirty"]
    assert current["candle_versions"] == prior["candle_versions"]
    unchanged_sources(store, prior)
