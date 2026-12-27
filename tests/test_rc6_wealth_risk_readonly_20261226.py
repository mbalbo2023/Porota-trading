"""Synthetic proof of native wealth math, no FX fabrication or exit authority."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from unittest.mock import patch

from rc6_trader_dashboard.wealth_risk import currency_risk, portfolio_cut_status

NOW = datetime(2026, 12, 26, 16, tzinfo=timezone.utc)
STAMP = NOW.isoformat()


def balance(currency="ARS", **override):
    # NAV 100: never add the gross future notional (100) to the five units of
    # posted margin, the cash, or another currency's native wealth.
    return dict(currency=currency, measured_at=STAMP, qualification_as_of=STAMP,
                freshness="FRESH", valuation_state="CURRENT", stale_positions=0,
                reconciliation_state="Conciliado", reconciliation_delta="0",
                cash="60", exposure="30", pending_proceeds="10",
                caucion_principal="0", caucion_accrued="0",
                futures_unrealized_pnl="0", equity="100") | override


def parts(**override):
    return dict(spot_residual="20", fund_pending="5", fund_assets="0",
                fund_redeeming="0", future_margin="5", future_notional="100",
                future_margin_deficit="0", future_unrealized="0",
                future_stale=False, future_carry=False,
                fund_stale=False, fund_unpriced=False) | override


def test_stress_affects_notional_once_and_never_unlocks_reserved_assets():
    result = currency_risk(balance(), parts(), NOW)
    assert result["scenario_state"] == "Sensibilidad del corte vigente"
    assert Decimal(result["scenario_spot_loss"]) == 2
    assert Decimal(result["scenario_future_loss"]) == 10
    assert Decimal(result["scenario_loss"]) == 12
    assert Decimal(result["scenario_nav"]) == 88
    assert Decimal(result["future_variation_beyond_collateral"]) == 5
    assert Decimal(result["liquid_cash"]) == 60
    assert Decimal(result["nonspendable_receivables"]) == 10
    assert Decimal(result["fund_subscriptions_not_cash"]) == 5


def test_variation_already_booked_and_fund_held_do_not_double_count():
    # Existing unrealized variation -3 already reflected in NAV. Additional
    # scenario variation -10 must be incremental, not -13 again.
    row = balance(futures_unrealized_pnl="-3", equity="97")
    result = currency_risk(row, parts(future_unrealized="-3", fund_pending="0", fund_assets="3",
                                     fund_redeeming="2"), NOW)
    assert Decimal(result["scenario_fund_loss"]) == Decimal("0.25")
    assert Decimal(result["scenario_nav"]) == Decimal("84.75")
    assert Decimal(result["liquid_cash"]) == 60


UNKNOWN_CASES = [
    (dict(valuation_state="STALE_MARKS"), {}),
    (dict(stale_positions=1), {}),
    (dict(qualification_as_of=(NOW-timedelta(seconds=1)).isoformat()), {}),
    (dict(measured_at=(NOW+timedelta(seconds=1)).isoformat()), {}),
    (dict(reconciliation_state="Con diferencia"), {}),
    (dict(reconciliation_delta="1"), {}),
    (dict(equity="200"), {}),
    ({}, dict(future_unrealized="1")),
    ({}, dict(fund_unpriced=True)),
    ({}, dict(future_stale=True)),
    ({}, dict(future_carry=True)),
    ({}, dict(future_notional=None)),
    ({}, dict(future_notional="NaN")),
    ({}, dict(fund_assets="1")),
]
def test_missing_inconsistent_stale_or_future_evidence_no_computed_zero():
    for row, breakdown in UNKNOWN_CASES:
        result = currency_risk(balance(**row), parts(**breakdown), NOW)
        assert result["scenario_state"] == "NO_VERIFICADO", (row, breakdown)
        assert "scenario_nav" not in result
        assert "scenario_loss" not in result


def test_historical_cut_distinguished_from_current():
    cut = (NOW-timedelta(days=1)).isoformat()
    result = currency_risk(balance(measured_at=cut, qualification_as_of=cut, freshness="STALE"), parts(), NOW)
    assert "histórico" in result["scenario_state"]
    assert "no exposición actual" in result["scenario_state"]
    assert Decimal(result["scenario_nav"]) == 88


def test_only_four_distinct_native_currency_receipts_make_common_cut():
    rows = [balance(unit) for unit in ("ARS", "USD", "USD_MEP", "USD_CCL")]
    result = portfolio_cut_status(rows, NOW)
    assert result["aligned"] and result["valid"] and result["fresh"]
    assert result["fx_consolidation"] == "NO_VERIFICADO"
    assert not any(key in result for key in ("equity", "total_nav"))
    missing = portfolio_cut_status(rows[:-1], NOW)
    assert not missing["aligned"] and missing["missing_currencies"] == "USD_CCL"
    old = (NOW-timedelta(seconds=1)).isoformat()
    rows[-1] = balance("USD_CCL", measured_at=old, qualification_as_of=old)
    assert not portfolio_cut_status(rows, NOW)["aligned"]
    assert not portfolio_cut_status([*rows, rows[0]], NOW)["aligned"]


def test_common_cut_not_equal_to_current_price_or_complete_valuation():
    rows = [balance(unit, freshness="STALE") for unit in ("ARS", "USD", "USD_MEP", "USD_CCL")]
    result = portfolio_cut_status(rows, NOW)
    assert result["aligned"] and result["valid"] and not result["fresh"]
    rows[2] = balance("USD_MEP", valuation_state="STALE_MARKS")
    result = portfolio_cut_status(rows, NOW)
    assert result["aligned"] and not result["valid"] and not result["fresh"]


def test_short_holding_deadline_vs_carry_and_missing_receipt():
    # Existing exit-policy projection preserves the captured policy. A
    # strategic/carry holding must not acquire the intraday/scalping deadline.
    from rc6_trader_dashboard.paper_evidence import deadlines

    start = NOW - timedelta(minutes=5)
    eod = NOW + timedelta(hours=2)
    short = {"opened_at": start.isoformat()}
    deadlines(short, {"execution_style": "SCALPING_PAPER", "scalping_max_hold_minutes": "10",
                      "exit_policy": {"max_hold_minutes": 90, "end_of_day": True,
                                      "eod_at": eod.isoformat()}}, NOW)
    assert short["maxhold_at"] == (start + timedelta(minutes=10)).isoformat()
    assert short["maxhold_remaining"] == 300
    assert short["eod_at"] == eod.isoformat()
    carry = {"opened_at": start.isoformat()}
    deadlines(carry, {"exit_policy": {"end_of_day": False, "eod_disposition": "CARRY_ELIGIBLE"}}, NOW)
    assert carry.get("eod_at") is None and carry.get("maxhold_at") is None
    assert "permite mantener" in carry["eod_at_reason"]
    unknown = {"opened_at": start.isoformat()}
    deadlines(unknown, {}, NOW)
    assert unknown.get("maxhold_at") is None and unknown.get("eod_at") is None
    assert "no conservó" in unknown["eod_at_reason"]
    # Native FI may have its own signed planned market-sale clock.
    native_fi = {"opened_at": start.isoformat()}
    contractual = NOW + timedelta(days=30)
    deadlines(native_fi, {"fixed_income_exit_plan": {"market_sale": True,
                                                     "exit_at": contractual.isoformat()}}, NOW)
    assert native_fi["maxhold_at"] == contractual.isoformat()


def test_long_vs_short_price_provenance_no_invented_side():
    # A LONG position's executable exit is the bid, a SHORT position's is the
    # ask. This checks existing read-only excursion semantics, not permission
    # to open shorts or modify the broker.
    from fc_mfe_mae_provenance_rc6 import Identity, PriceObservation, TradeWindow, measure
    contract = Identity("TEST", "FUTUROS", "A3", "24HS", "ARS")
    book = [PriceObservation(contract, STAMP, 98, "BID", "IOL_REST"),
            PriceObservation(contract, STAMP, 102, "ASK", "IOL_REST")]
    opened = (NOW - timedelta(minutes=5)).isoformat()
    for side, expected_price in (("LONG", Decimal("98")), ("SHORT", Decimal("102"))):
        observed = measure(TradeWindow("SYNTH", contract, side, 100, opened, STAMP), book)
        assert observed["status"] == "MEDIDO"
        assert observed["observations_used"] == 1
        assert observed["mae_price"] == expected_price
        assert observed["mae_exec_return"] == Decimal("-0.02")
    short = TradeWindow("SYNTH", contract, "SHORT", 100, opened, STAMP)
    assert measure(short, book[:1])["status"] == "NO_MEDIDO"


def test_existing_portfolio_bridge_displays_nav_and_scenario_scope():
    from rc6_trader_dashboard import views_risk

    rows = [balance(unit) for unit in ("ARS", "USD", "USD_MEP", "USD_CCL")]
    projection = SimpleNamespace(now=NOW, filters={"currency":"ARS"},
                                 balances=lambda: SimpleNamespace(rows=rows))
    with patch.object(views_risk, "exposure_breakdown", lambda p, row: parts()):
        html = views_risk.portfolio_bridge(projection)
    assert "Capital invertido o reservado" in html
    assert "Nocional bruto de futuros al corte (fuera del patrimonio)" in html
    assert "Patrimonio tras sensibilidad" in html
    assert "Corte común: conciliado y vigente" in html
    assert "No se suman ARS, USD, USD_MEP y USD_CCL" in html
    assert "Escalera consolidada" in html and "NO_VERIFICADO" in html
    assert "USD_MEP · cartera completa" not in html  # display filter, common-clock proof still uses all
    # Partial/missing evidence stays unverified: no fabricated scenario.
    projection.balances = lambda: SimpleNamespace(rows=[balance(valuation_state="STALE_MARKS")])
    with patch.object(views_risk, "exposure_breakdown", lambda p, row: {}):
        html = views_risk.portfolio_bridge(projection)
    assert "no acredita la composición" in html
    assert "Patrimonio tras sensibilidad" in html and "evidencia incompleta" in html
    assert "escenarios correlacionados no acreditados: faltan recibos homogéneos" in html
    assert "escenarios correlacionados: NO_VERIFICADO" not in html


def test_partial_future_schema_fails_closed_in_existing_portfolio_bridge():
    import sqlite3
    from rc6_trader_dashboard import views_risk
    from rc6_paper_family_lifecycle import future_risk_snapshot
    import rc6_paper_family_lifecycle as lifecycle

    # Legacy/migrating storage may expose lifecycle events but not the native
    # futures parent schema. Its native reader raises RuntimeError. Do not
    # serve a 500, claim no futures, or offer a sensitivity using guessed zero.
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE paper_family_lifecycle_events(event_id TEXT)")
        store = SimpleNamespace(connection=db,
                                columns=lambda table: {"event_id"} if table=="paper_family_lifecycle_events" else set())
        p = SimpleNamespace(store=store, now=NOW, filters={}, balances=lambda: SimpleNamespace(rows=[balance()]))
        try:
            future_risk_snapshot(store, "ARS", STAMP, connection=db)
        except RuntimeError as error:
            assert str(error) == "FUTURES_PARENT_SCHEMA_REQUIRED"
        else:
            raise AssertionError("missing futures table did not exercise native guard")
        funds = {k: Decimal(0) for k in ("committed","exposure","redeeming")}
        funds.update(stale=False, unpriced=False)
        with patch.object(lifecycle, "fund_risk_snapshot", return_value=funds):
            assert views_risk.exposure_breakdown(p, balance()) == {}
            html = views_risk.portfolio_bridge(p)
        assert "no acredita la composición" in html and "evidencia incompleta" in html
