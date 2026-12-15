"""Runtime ticks follow actual candle boundaries without changing evidence clocks."""
from datetime import datetime, timedelta, timezone

import pytest

from be_paper_engine import PaperStore
from bl_candle_engine import SampleMaterializer, _insert_sampled_trade, stamp
from scripts.rc6_candle_inmarket_evidence import (
    DELEGATED_CHECK, IOL_SAMPLE_SOURCE, REQUIRED_CANDLE_TABLES,
    build_summary, confirm_boundary, journal_evidence,
)

CUT = datetime(2026, 12, 15, 17, 50, tzinfo=timezone.utc)


def test_close_is_not_delayed_by_an_extra_poll_or_materialized_early(tmp_path):
    from bl_candle_engine import _live_candle_wait
    store = PaperStore(str(tmp_path / "live.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    worker = SampleMaterializer(store)
    with store.connect() as db:
        for n in range(74):
            at, receipt = stamp(CUT - timedelta(seconds=10)), f"{n:064x}"
            assert _insert_sampled_trade(
                db, (f"LAB{n}", "ACCIONES", "BYMA", "ARS", "A-24HS"),
                source=IOL_SAMPLE_SOURCE, price="100", event=at, received=at, receipt_id=receipt,
                wire_sha256=receipt, cash_multiplier="1")
    early = CUT - timedelta(milliseconds=350)
    explicit = worker.tick(early)
    assert "next_bar_end" not in explicit and explicit["versions"] == 0
    preview = worker.tick(early, clock_fn=lambda: early)
    assert preview["versions"] == 0 and preview["state"] == "RUNNING"
    assert _live_candle_wait(preview, CUT - timedelta(milliseconds=150), False) == pytest.approx(.15)
    assert _live_candle_wait(preview, CUT, False) == 0
    assert _live_candle_wait(preview, CUT, True) == 2
    first = worker.tick(CUT, clock_fn=lambda: CUT)
    assert first["state"] == "BACKLOG" and first["versions"] == 100
    assert _live_candle_wait(first, CUT, False) == 0
    second = worker.tick(CUT, clock_fn=lambda: CUT)
    assert second["state"] == "RUNNING" and second["versions"] == 48
    assert _live_candle_wait(second, CUT, True) == 2
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM candle_dirty").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM candle_versions WHERE known_at < bar_end").fetchone()[0] == 0


def test_multiple_deadlines_are_bounded_and_closed_market_poll_is_preserved():
    from bl_candle_engine import _live_candle_wait
    assert _live_candle_wait({"next_bar_end": stamp(CUT + timedelta(minutes=4))}, CUT, False) == 2
    assert _live_candle_wait({"next_poll_seconds": 11}, CUT, False) == 11
    assert _live_candle_wait({}, CUT, False) == 2
    assert _live_candle_wait({"next_bar_end": stamp(CUT - timedelta(minutes=1))}, CUT, True) == 2


@pytest.mark.parametrize("late,count", [(4.776, 49), (3.634, 47)])
def test_red_journal_retains_diagnostic_without_authorizing_overdue_bars(late, count):
    at = (CUT + timedelta(seconds=late)).isoformat()
    data = build_summary(baseline_cursor=None, current_cursor=2, worker_state="RUNNING",
                         heartbeat_at=at, quick_check=DELEGATED_CHECK,
                         dirty_due_bars=count, dirty_open_bars=0, invalid_dirty_timestamp_count=0,
                         observed_at=at, oldest_due_age_s=late, sample_source=IOL_SAMPLE_SOURCE,
                         table_quick_checks=dict.fromkeys(REQUIRED_CANDLE_TABLES, "ok"),
                         iol_sampled_progress={"identity": ["LAB"]})
    record = journal_evidence(data, IOL_SAMPLE_SOURCE)
    assert record["status"] == "RED" and not record["checks"]["dirty_due_bars_zero"]
    assert record["oldest_due_ms"] == round(late * 1000)
    assert journal_evidence(record, IOL_SAMPLE_SOURCE) == record
    if late > 4:
        assert confirm_boundary(data, pytest.fail, sleep=pytest.fail) is data
    for invalid in (True, -1, "1", float("nan")):
        assert "oldest_due_ms" not in journal_evidence({**record, "oldest_due_ms": invalid}, IOL_SAMPLE_SOURCE)
