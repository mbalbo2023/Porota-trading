"""A held name may update after admission, while another PAPER buy is sized."""
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

import dh_paper_dynamic_risk_gate_hf6 as risk
from be_paper_engine import D, PaperBroker, PaperStore
from test_production_paper_v1634 import quote
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors


@pytest.mark.parametrize("stage,withdraw", [
    pytest.param(1, False, id="new-book-before-size"),
    pytest.param(2, False, id="new-book-before-preview"),
    pytest.param(1, True, id="withdrawal-after-preview"),
])
def test_held_book_changes_during_buy(tmp_path, monkeypatch, reviewed_spot_sectors, stage, withdraw):
    now = datetime.fromisoformat("2026-08-28T11:00:00-03:00")
    store = PaperStore(str(tmp_path / "risk.db"))
    broker = PaperBroker(store, initial_cash="1000000", daily_loss_pct="2.5",
                         clock_fn=lambda: now.isoformat())
    held = quote(at=now.isoformat())
    store.add_quote(held)
    assert broker._open(held, D(".85"), {})[0]
    now += timedelta(seconds=5)
    candidate = quote(symbol="ALUA", at=now.isoformat())
    store.add_quote(candidate)

    # Commit from a separate connection at deterministic boundaries. No mock
    # valuations, admission checks, quote lookups, portfolio math or fills.
    original = risk.portfolio_capacity
    cuts = []

    def interleave(*args, **kwargs):
        nonlocal now
        if kwargs.get("connection") is not None:
            return original(*args, **kwargs)
        cuts.append(args[2])
        if len(cuts) == stage:
            now += timedelta(milliseconds=5)
            store.add_quote(quote(price="101", at=now.isoformat()))
        result = original(*args, **kwargs)
        if withdraw and len(cuts) == 2:
            now += timedelta(milliseconds=5)
            store.add_quote(replace(quote(at=now.isoformat()), bid=D(0), bid_size=D(0)))
        return result

    monkeypatch.setattr(risk, "portfolio_capacity", interleave)
    features = {}
    opened, reason, _ = broker._open(candidate, D(".85"), features)
    assert len(cuts) == 2, reason
    assert features["concurrent_risk_preview"]["admitted"]
    with store.connect() as connection:
        assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        fills = connection.execute("""
            SELECT p.opened_at, f.filled_at FROM paper_positions p
            JOIN paper_fills f USING (paper_id) WHERE p.symbol=?
        """, (candidate.symbol,)).fetchall()
    if withdraw:
        assert not opened and reason == "DAILY_RISK_STALE_MARKS"
        assert not fills and not store.open_position(candidate.symbol)
    else:
        assert opened, reason
        assert features["concurrent_risk_locked"]["admitted"]
        assert [tuple(row) for row in fills] == [(now.isoformat(), now.isoformat())]
