"""No historical validation is skipped; no cross-call proof survives mutation."""
from contextlib import closing
from decimal import Decimal
import json

import pytest
import rc6_fixed_income_portfolio_bridge as bridge
import rc6_fixed_income_native_exit as terminal
import cd_spot_ledger as spot
import bt_caucion_paper as caucion
from bs_instrument_contracts import aware_datetime
from test_rc6_fixed_income_event_ledger import BOOKED, KNOWN, apply, lot, receipt
import test_rc6_fixed_income_native_redemption as redemption


def test_full_cut_one_fold_and_historical_cut_two_folds(tmp_path, monkeypatch):
    store, settled = lot(tmp_path)
    apply(store, receipt(settled, kind="AMORTIZATION", event_id="partial",
                         redeemed="30", cash="30", unit="1", currency="ARS"))
    calls = []
    old = bridge.reduce_events
    def trace(seed, events, *, as_of, **kwargs):
        calls.append((len(events), aware_datetime(as_of)))
        return old(seed, events, as_of=as_of, **kwargs)
    monkeypatch.setattr(bridge, "reduce_events", trace)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = bridge.position_at(db, "PAPER-AL30", BOOKED)
        assert now.residual_nominal == Decimal(70)
        assert calls == [(1, aware_datetime(BOOKED))]
        calls.clear()
        early = bridge.position_at(db, "PAPER-AL30", KNOWN)
        assert early.residual_nominal == Decimal(100) and early.cash_by_currency == ()
        assert calls == [(1, aware_datetime(BOOKED)), (0, aware_datetime(KNOWN))]
        db.execute("UPDATE paper_fi_cash_entries SET amount='999'")
        with pytest.raises(ValueError, match="FI_PORTFOLIO_EVENT_CASH_CONFLICT"):
            bridge.position_at(db, "PAPER-AL30", KNOWN)
        with pytest.raises(ValueError, match="FI_PORTFOLIO_EVENT_CASH_CONFLICT"):
            bridge.position_at(db, "PAPER-AL30", BOOKED)


@pytest.fixture
def reviewed_letra():
    fixture = redemption.NativeRedemptionReviewTest()
    fixture.setUp()
    try:
        fixture._set_family("LETRAS")
        review = fixture._review()
        schedule = review["issuer_schedule"]
        with closing(fixture.store.connect()) as db, db:
            features = json.loads(db.execute("SELECT features_json FROM paper_positions").fetchone()[0])
            features["fixed_income_exit_plan"] = {
                "mode": "FI_NATIVE_MATURITY_EVENT_LEDGER_V1", "verified": True,
                "strategy_id": "FI_LETRA_PAPER_V1", "max_hold_minutes": None,
                "nominal_rebase_required": True, "exit_at": schedule["maturity_at"],
                "quantity_vn": "100", "issuer_source_sha256": schedule["source_sha256"],
                "issuer_source_reference": schedule["source_reference"],
            }
            db.execute("UPDATE paper_positions SET features_json=?", (json.dumps(features),))
        fixture._book()
        fixture._apply(review)
        pin = redemption._hash(redemption._raw(review))
        result = terminal.apply_reviewed_maturity(fixture.store, paper_id="PAPER-AL30",
            request_id="test-terminal-only", approved_review_receipt_sha256=pin,
            applied_at=BOOKED)
        yield fixture.store, result
    finally:
        fixture.doCleanups()


def test_terminal_same_cut_view_and_unpinned_fallback(reviewed_letra, monkeypatch):
    store, result = reviewed_letra
    calls = []
    old = terminal.valuation_at
    def trace(*args, **kwargs):
        calls.append("independent")
        return old(*args, **kwargs)
    monkeypatch.setattr(terminal, "valuation_at", trace)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        assert terminal.terminal_at(db, "PAPER-AL30") == result
        assert terminal.terminal_at(db, "PAPER-AL30", KNOWN) is None
        assert calls == []
        assert db.execute("SELECT count(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    with closing(store.connect()) as db:
        assert not db.in_transaction
        assert terminal.terminal_at(db, "PAPER-AL30") == result
        assert calls == ["independent"]
    with closing(store.connect()) as db, db:
        db.execute("UPDATE paper_fi_cash_entries SET amount='999'")
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="FI_PORTFOLIO_EVENT_CASH_CONFLICT"):
            terminal.terminal_at(db, "PAPER-AL30")


def test_pending_checks_terminal_once_under_pinned_cut(reviewed_letra, monkeypatch):
    store, _ = reviewed_letra
    calls = []
    old = spot.partition
    def trace(*args, **kwargs):
        calls.append(args[1]["paper_id"])
        return old(*args, **kwargs)
    monkeypatch.setattr(spot, "partition", trace)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        assert caucion._pending_from_sales(db, aware_datetime(BOOKED), "ARS", Decimal(0)) == 0
        assert calls == ["PAPER-AL30"]
    calls.clear()
    with closing(store.connect()) as db:
        assert caucion._pending_from_sales(db, aware_datetime(BOOKED), "ARS", Decimal(0)) == 0
        assert calls == ["PAPER-AL30", "PAPER-AL30"]
