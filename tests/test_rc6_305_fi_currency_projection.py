"""Currency projections must reuse validated sales only inside one financial calculation."""
from datetime import datetime, timedelta
from decimal import Decimal
from contextlib import closing

import pytest

import be_paper_engine as engine
import rc6_fixed_income_paper_market_sale as sale
from bt_caucion_paper import pending_proceeds
from bs_instrument_contracts import CASH_CURRENCIES
import test_rc6_fi_market_sale_authority as native


def sold(tmp_path, monkeypatch, depth):
    store, paper_id, key, decision, book, _, _ = native.setup(
        tmp_path, monkeypatch, ticker="AL30", family="BONOS", settlement="A-24HS", bid_qty=depth)
    book(30, 100)
    witness = native.authority.attest_market_sale_book2(
        store.path, decision_key=decision, signing_key_path=key, release=native.RELEASE)
    at = (native.AT + 50 * native.MILLISECOND).isoformat()
    broker = engine.PaperBroker(store, initial_cash="1000", initial_cash_usd="500")
    result = native.apply_paper_market_sale(store, broker, paper_id=paper_id, applied_at=at, witness=witness)
    return broker, paper_id, at, Decimal(result["net_proceeds"])


@pytest.mark.parametrize("depth", [320, 1000])
@pytest.mark.parametrize("multi", [False, True])
def test_verify_native_sales_once_per_cash_projection(tmp_path, monkeypatch, multi, depth):
    broker, lot, at, credit = sold(tmp_path, monkeypatch, depth)
    checked = sale.sale_rows_checked
    calls = []

    def trace(db, paper_id):
        assert db.in_transaction and paper_id == lot
        calls.append(db)
        return checked(db, paper_id)

    expected = {unit: (broker._cash(at, unit), pending_proceeds(broker.store, at, unit))
                for unit in CASH_CURRENCIES}
    assert expected["ARS"] == (Decimal("899.39"), credit)
    assert expected["USD"] == (Decimal(500), 0)
    with monkeypatch.context() as m:
        m.setattr(sale, "sale_rows_checked", trace)
        if multi:
            marked = broker.mark_equity({}, as_of=at)
            assert {unit: (v["cash"], v["pending_proceeds"]) for unit, v in marked.items()} == expected
        else:
            assert broker._cash(at, "ARS", for_execution=True) == expected["ARS"][0]
    # Includes independent position, accrual, valuation, spot and terminal checks.
    assert len(calls) <= (9 if multi else 8), len(calls)
    assert len(set(calls)) == 1


def test_corrupt_ars_sale_still_blocks_another_currency_and_a_second_mark(tmp_path, monkeypatch):
    broker, lot, at, credit = sold(tmp_path, monkeypatch, 1000)
    assert broker.mark_equity({}, as_of=at)["ARS"]["pending_proceeds"] == credit
    with closing(broker.store.connect()) as db, db:
        assert db.execute("UPDATE paper_fills SET costs='999' WHERE paper_id=? AND side='SELL_SIMULATED'",
                          (lot,)).rowcount == 1
    for unit in sorted(CASH_CURRENCIES):
        with pytest.raises(ValueError):
            broker._cash(at, unit, for_execution=True)
    with pytest.raises(ValueError):
        broker.mark_equity({}, as_of=at)
    with closing(broker.store.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM paper_equity_by_currency").fetchone()[0]==len(CASH_CURRENCIES)
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0

@pytest.mark.parametrize("depth", [320, 1000])
def test_no_credit_until_exact_settlement_and_no_cross_currency_cash(tmp_path, monkeypatch, depth):
    broker, _, at, credit = sold(tmp_path, monkeypatch, depth)
    with closing(broker.store.connect()) as db:
        db.execute("BEGIN")
        assert db.execute("SELECT available_at FROM paper_fi_native_sales").fetchone()[0] is None
        release = datetime.fromisoformat("2026-10-31T00:00:00-03:00")
        monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "false")
        assert sale.sale_cash_effect(db, "ARS", release, pending=True) == credit
        assert sale.sale_cash_effect(db, "ARS", release) == 0
        monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
        assert release > datetime.fromisoformat(at)
        for cut, waiting in [(datetime.fromisoformat(at) - timedelta(microseconds=1), None),
                             (release - timedelta(microseconds=1), True), (release, False)]:
            totals = sale.sale_cash_by_currency(db, ["ARS", "USD"], cut)
            assert totals["USD"] == {None: 0, True: 0, False: 0}
            assert totals["ARS"] == {None: credit if waiting is not None else 0,
                                     True: credit if waiting is True else 0,
                                     False: credit if waiting is False else 0}
            for pending, amount in totals["ARS"].items():
                assert sale.sale_cash_effect(db, "ARS", cut, pending=pending) == amount
            assert pending_proceeds(None, cut, "ARS", connection=db) == totals["ARS"][True]


def test_one_payout_projection_keeps_coupon_distinct_from_principal(monkeypatch):
    import rc6_fixed_income_portfolio_bridge as bridge
    from types import SimpleNamespace

    calls = []
    def project(db, at):
        calls.append((db, at))
        yield SimpleNamespace(cash_by_currency=(("USD", Decimal("21.25")), ("ARS", Decimal("129.5"))),
                              coupon_by_currency=(("USD", Decimal("1.25")),))
        yield SimpleNamespace(cash_by_currency=(("USD", Decimal("0.3")),),
                              coupon_by_currency=(("USD", Decimal("0.3")),))

    monkeypatch.setattr(bridge, "positions_at", project)
    db = object()
    assert bridge.cash_effects_checked(db, ["USD", "ARS", "USD"], native.AT) == {
        "USD": Decimal("21.55"), "ARS": Decimal("129.5")}
    assert calls == [(db, native.AT)]
    assert bridge.cash_effects_checked(db, ["USD", "ARS"], native.AT, income_only=True) == {
        "USD": Decimal("1.55"), "ARS": 0}
    assert len(calls) == 2
