"""IOL 16:50 ART. A clean successor cannot rewrite an overdue observation."""
from datetime import datetime, timedelta, timezone

import pytest

from be_paper_engine import PaperStore
from bl_candle_engine import SampleMaterializer, _insert_sampled_trade, _live_candle_wait, stamp
from scripts.rc6_candle_inmarket_evidence import (
    IOL_SAMPLE_SOURCE, build_summary, collect_inputs, confirm_boundary, journal_evidence,
)


CLOSE = datetime(2026, 12, 15, 19, 50, tzinfo=timezone.utc)
OBSERVED = CLOSE + timedelta(seconds=6, microseconds=165168)


def _read(store, at):
    data = collect_inputs(db_path=store.path, observed_at=at.isoformat(), sample_source=IOL_SAMPLE_SOURCE)
    return build_summary(baseline_cursor=None, observed_at=at.isoformat(), **data)


def _trade(db, number, event, received):
    digest = f"{number:064x}"
    assert _insert_sampled_trade(
        db, (f"TEST{number}", "ACCIONES", "BYMA", "ARS", "A-24HS"),
        source=IOL_SAMPLE_SOURCE, event=stamp(event), received=stamp(received),
        price="100", receipt_id=digest, wire_sha256=digest, cash_multiplier="1")


@pytest.mark.parametrize("late", [False, True], ids=["known-close", "late-receipt"])
def test_four_due_bars_at_165006_must_really_drain_before_green(tmp_path, late):
    store = PaperStore(str(tmp_path / "close.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    worker = SampleMaterializer(store)
    early = CLOSE - timedelta(milliseconds=350)
    event = CLOSE - timedelta(seconds=5)
    with store.connect() as db:
        # A previous completed pair supplies independent 1m and 5m proof.
        seed = CLOSE - timedelta(seconds=320)
        _trade(db, 1, seed, seed)
        if not late:
            for n in (2, 3):
                _trade(db, n, event, event)
    preview = worker.tick(early, clock_fn=lambda: early)
    assert preview["versions"] == 2
    if not late:
        assert _live_candle_wait(preview, early, False) == pytest.approx(.35)
        assert _live_candle_wait(preview, CLOSE, False) == 0
        # The live writer may get the lock after the close. It must take
        # its timestamp under that lock without changing a replay's cut.
        tick = worker.tick(early, clock_fn=lambda: CLOSE)
        assert tick["versions"] == 4
    else:
        # A later receipt is one possible source of dirty bars while the
        # worker still says RUNNING. The historical receipt cannot prove it.
        assert worker.tick(CLOSE)["state"] == "RUNNING"
        with store.connect() as db:
            for n in (2, 3):
                _trade(db, n, event, CLOSE + timedelta(seconds=5))
    cut = _read(store, OBSERVED)
    assert cut["worker_state"] == "RUNNING"
    assert cut["dirty_open_bars"] == cut["invalid_dirty_timestamp_count"] == 0
    if late:
        assert cut["dirty_due_bars"] == 4 and cut["status"] == "RED"
        assert {k for k, v in cut["checks"].items() if not v} == {"dirty_due_bars_zero"}
        assert confirm_boundary(cut, pytest.fail, sleep=pytest.fail) is cut
        assert journal_evidence(cut, IOL_SAMPLE_SOURCE)["oldest_due_ms"] == 6165
        later = OBSERVED + timedelta(seconds=2)
        assert worker.tick(later)["versions"] == 4
        result = _read(store, later)
        assert cut["status"] == "RED"
    else:
        result = cut
    assert result["dirty_due_bars"] == 0 and result["status"] == "GREEN"
    assert all(result["checks"].values())
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM candle_versions WHERE known_at<bar_end").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
