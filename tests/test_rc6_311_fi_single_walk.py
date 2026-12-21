"""No new FI authority: one fully validated valuation per same-cut FI lot."""
from contextlib import closing
from decimal import Decimal
from pathlib import Path
import sqlite3

import pytest
import rc6_fixed_income_portfolio_bridge as bridge
from be_paper_engine import PaperBroker
from bs_instrument_contracts import aware_datetime
from test_rc6_fixed_income_event_ledger import BOOKED, apply, lot, receipt
from test_rc6_a200_fixed_income_engine_integration import _quote, _seed_same_day_baseline


def test_equity_reconciles_fi_lot_once_for_mark_and_once_for_cash(tmp_path, monkeypatch):
    store, settled = lot(tmp_path)
    apply(store, receipt(settled, kind="AMORTIZATION", event_id="a1",
                         redeemed="30", cash="30", unit="1", currency="ARS"))
    broker = PaperBroker(store, initial_cash="1000")
    calls = []
    original = bridge.position_at
    def traced(c, paper_id, at):
        assert c.in_transaction
        calls.append((c, paper_id, aware_datetime(at)))
        return original(c, paper_id, at)
    monkeypatch.setattr(bridge, "position_at", traced)
    values = broker.mark_equity({}, as_of=BOOKED)["ARS"]
    assert values["equity"] == Decimal("999.39")
    assert values["realized_pnl"] == Decimal("-0.183")
    assert values["unrealized_pnl"] == Decimal("-0.427")
    # Independent cash aggregation and mark valuation still validate once each.
    assert len(calls) == 2
    assert len({id(c) for c, _, _ in calls}) == 1
    assert all(paper_id == "PAPER-AL30" and at == aware_datetime(BOOKED)
               for _, paper_id, at in calls)
    # Corruption on a later call must never reuse prior proof.
    with closing(store.connect()) as c, c:
        c.execute("UPDATE paper_fi_cash_entries SET amount='999'")
    with pytest.raises(ValueError, match="FI_PORTFOLIO_EVENT_CASH_CONFLICT"):
        broker.mark_equity({}, as_of=BOOKED)


def test_daily_risk_validates_current_cut_once_and_previous_day_cut_separately(tmp_path, monkeypatch):
    store, settled = lot(tmp_path)
    apply(store, receipt(settled, kind="AMORTIZATION", event_id="a1",
                         redeemed="30", cash="30", unit="1", currency="ARS"))
    broker = PaperBroker(store, initial_cash="1000", daily_loss_pct="2.5")
    _seed_same_day_baseline(store)
    calls = []
    original = bridge.position_at
    def traced(c, paper_id, at):
        assert c.in_transaction
        calls.append((c, paper_id, aware_datetime(at)))
        return original(c, paper_id, at)
    monkeypatch.setattr(bridge, "position_at", traced)
    with closing(store.connect()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        result = broker.daily_risk.evaluate(BOOKED, connection=c, quotes={"AL30": _quote()})
        assert result["ARS"]["state"] == "READY"
        assert sum(at == aware_datetime(BOOKED) for _, _, at in calls) == 1
        assert sum(at < aware_datetime(BOOKED) for _, _, at in calls) == 1
        assert all(cn is c for cn, _, _ in calls)
    with closing(store.connect()) as c, c:
        c.execute("UPDATE paper_fi_cash_entries SET amount='999'")
    result = broker.daily_risk.evaluate(BOOKED, quotes={"AL30": _quote()})
    assert result["ARS"]["state"] == "INVALID_LEDGER"
