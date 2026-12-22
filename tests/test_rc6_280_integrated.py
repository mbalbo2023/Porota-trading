"""Regressions for the completed IOL session and PAPER-only evidence."""
from datetime import date, datetime, timedelta

import pytest

from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
import rc6_iol_daily_eod as daily
from rc6_iol_daily_bar import valid_normalization_diagnostic
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors

SESSION = date(2026, 12, 11)
NOW = datetime.fromisoformat("2026-12-13T07:50:00-03:00")
SYMBOLS = [("BMA", 681), ("AL30", 1544), ("AL35", 510), ("AO29", 644)]


def bar(day=SESSION, offset=0):
    at = datetime.fromisoformat(f"{day}T11:00:00-03:00") + timedelta(seconds=offset)
    return dict(date=str(day), time=int(at.timestamp()), open=99, high=103, low=97, close=100, volume=200)


def envelope(symbol, bars):
    return dict(market="BCBA", symbol=symbol, currency="ARS", total_bars=len(bars), bars=bars)


def asset(symbol):
    return dict(market="BCBA", symbol=symbol, type="ACCIONES" if symbol == "BMA" else "BONOS",
                currency="ARS", observed_at=NOW.isoformat())


@pytest.mark.parametrize("symbol,count", SYMBOLS)
def test_intraday_only_wire_cannot_supply_close_or_raise_native_budget(symbol, count):
    client = object.__new__(IOLRestReadOnly)
    calls = []
    def get(path, params):
        calls.append((path, params))
        return envelope(symbol, [bar(offset=i) for i in range(count)])
    client._get = get
    with pytest.raises(IOLRestError, match=daily.INTRADAY) as caught:
        daily.read_session_envelope(client, symbol, "BCBA", SESSION)
    diag = caught.value.normalization_diagnostic
    assert valid_normalization_diagnostic(diag) and diag["row_count"] == count
    assert diag["bar_layout"]["truncated"] and diag["bar_layout"]["scanned_rows"] == 366
    assert len(calls) == 1 and calls[0][1] == {
        "market": "BCBA", "from": "2026-12-11 00:00:00", "to": "2026-12-11 23:59:59"}


@pytest.mark.parametrize("symbol,count", SYMBOLS)
def test_native_target_only_and_no_substitution_for_missing_session(symbol, count):
    prior = dict(bar(SESSION - timedelta(days=1)), close=101, volume=500)
    raw = envelope(symbol, [dict(bar(), interval="daily"), prior])
    result = daily.market_capture(asset(symbol), raw, SESSION, received_at=NOW)
    assert result["bar"]["volume"] == "200" and result["bar"]["close"] == "100"
    assert not result["density_authority"] and result["readiness"] == "NONE"
    assert result["response_selection"]["outside_window_rows"] == 1
    absent = daily.market_capture(asset(symbol), envelope(symbol, [prior]), SESSION, received_at=NOW)
    assert absent["bar"] is None and absent["state"] == "NO_BARS_RETURNED"
    with pytest.raises(ValueError, match="SESSION_NOT_COMPLETE"):
        daily.market_capture(asset(symbol), raw, SESSION, received_at=NOW.replace(day=11, hour=15))


@pytest.mark.parametrize("root", [True, False])
def test_one_minute_bar_never_credited_as_daily_even_when_alone(root):
    raw = envelope("BMA", [bar()])
    (raw if root else raw["bars"][0])["interval"] = "1m"
    with pytest.raises(ValueError, match="GRANULARITY_UNVERIFIED"):
        daily.market_capture(asset("BMA"), raw, SESSION, received_at=NOW)


def test_full_lot_path_through_real_supervisor_and_read_only_view(tmp_path, monkeypatch, reviewed_spot_sectors):
    from decimal import Decimal
    from datetime import datetime
    from be_paper_engine import PaperBroker, PaperStore
    from bm_exit_supervisor import PositionExitSupervisor
    from bq_exit_policy import PaperSessionPolicy
    from rc6_trader_dashboard.projection import Projection, Store
    from rc6_trader_dashboard.paper_evidence import _close_analysis
    from rc6_trader_dashboard.components import value_html
    from rc6_trader_dashboard.view_common import CLOSE_DETAIL
    from tests.test_rc6_spot_horizon import at, book, position

    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES", "360")
    monkeypatch.setenv("PAPER_EOD_POLICY", "FORCE_CLOSE")
    broker = PaperBroker(PaperStore(str(tmp_path / "paper.db")), session_policy=PaperSessionPolicy())
    p = position(broker)
    sup = PositionExitSupervisor(broker, clock_fn=lambda: at("11:06"))
    for time, price in [("11:02", "102"), ("11:03", "101.8"), ("11:04", "100"), ("11:05", "95")]:
        q = book(time, price)
        broker.store.add_quote(q)
        sup.supervise(p, q, q.observed_at)
    from tests.test_rc6_spot_horizon import shadow_replay
    shadow_replay(broker,p["paper_id"])
    with Store(broker.store.path, now=datetime.fromisoformat(at("18:01"))) as store:
        row, = Projection(store).positions(closed=True).rows
    assert row["close_reason"] == "STOP_PAPER" and Decimal(row["net_pnl"]) < 0
    analysis = row["close_analysis"]
    assert Decimal(analysis["margen al mejor bid antes del costo de venta"]) > 0
    assert Decimal(analysis["neto SHADOW al retroceso"]) > 0
    assert Decimal(analysis["diferencia del retroceso frente al neto realizado"]) == (
        Decimal(analysis["neto SHADOW al retroceso"]) - Decimal(row["net_pnl"]))
    assert Decimal(analysis["neto SHADOW al primer libro posterior"]) < 0
    assert Decimal(analysis["diferencia del primer libro posterior frente al neto realizado"]) == (
        Decimal(analysis["neto SHADOW al primer libro posterior"]) - Decimal(row["net_pnl"]))
    field, = [f for f in CLOSE_DETAIL(row) if f.key == "close_analysis"]
    html = value_html(row, field)
    assert "ARS" in html and "lote" in html and "SHADOW" in html
    with broker.store.connect() as db:
        fills = [dict(f) for f in db.execute("SELECT * FROM paper_fills")]
    assert len(fills) == 2
    path = row["shadow_exit_replay"]["path"]
    path["protect_on_first_net_decline"]["evaluated_at"] = at("11:07")
    _close_analysis(row, fills)
    assert "neto SHADOW al retroceso" not in row["close_analysis"]
    path["best_net_before_intent"]["net_mark"] = "100000000"
    _close_analysis(row, fills)
    assert "mejor neto SHADOW del lote hasta la intención" not in row["close_analysis"]


def test_fee_drag_and_missing_path_are_distinct():
    from rc6_trader_dashboard.paper_evidence import _close_analysis
    row = dict(asset_class="ACCIONES", side="LONG", source="PRODUCTION_PAPER", currency="ARS", features={},
               quantity=10, entry_price=100, entry_cost="4", exit_cost="3", gross_pnl="2", net_pnl="-5",
               remaining_quantity="0", observed_best_bid="100.25")
    fills = [dict(side="BUY_SIMULATED", costs=4)]
    _close_analysis(row, fills)
    assert "costos superaron" in row["close_analysis"]["resultado"]
    assert row["close_analysis"]["margen al mejor bid antes del costo de venta"] == "-1.50"
    del row["observed_best_bid"]
    _close_analysis(row, fills)
    assert "mejor bid observado" not in row["close_analysis"]
    assert "Sin mejor bid" in row["close_analysis"]["trayectoria"]
    row["net_pnl"] = "1"
    _close_analysis(row, fills)
    assert "conciliar" in row["close_analysis"]["resultado"] and "costos totales" not in row["close_analysis"]


@pytest.mark.parametrize("advantage,explain", [("1", True), ("4", False)])
def test_continuation_distinguishes_improvement_from_absolute_profit(advantage, explain):
    import json
    from rc6_spot_carry import POLICY
    from rc6_trader_dashboard.paper_evidence import carry_terms, _exit_mandate
    ident = dict(paper_id="id", symbol="BMA", asset_class="ACCIONES", market="BYMA",
                 currency="ARS", settlement="A-24HS", opened_at="2026-12-11T13:00:00-03:00", entry_price="100")
    row = dict(ident, status="CLOSED", closed_at="2026-12-11T16:50:02-03:00", close_reason="EOD_PAPER",
               features={"exit_policy": {"eod_disposition": "REASSESS_AT_EOD"}})
    receipt = dict(decision="EXIT", evaluated_at="2026-12-11T16:50:01-03:00")
    data = dict(receipt, schema="rc6.paper-spot-carry.v1", policy=POLICY, identity=ident,
                reason="CARRY_NET_AFTER_GAP_INSUFFICIENT", modeled_gap_net_mean="-1",
                immediate_exit_net="-3", gap_downside="1", net_advantage_after_stress=advantage)
    report = {}
    _exit_mandate(row, report)
    assert "Sin recibo" in report["continuidad"]
    carry_terms(row, dict(receipt, receipt_json=json.dumps(data)), NOW)
    _exit_mandate(row, report)
    assert ("lectura SHADOW" in report) is explain
    assert ("ventaja de continuar tras estrés" in report) is explain
