"""Factual fund quote authority, NAV capture clocks and local cash unit accounting."""
from datetime import datetime, timedelta
from decimal import Decimal
import json
import pytest
from iol_rest_readonly_rc6 import IOLRestError
from rc6_cafci_fci_reference import dated_iol_fund_comparison
from rc6_fund_nav_history import market_capture, merge_history, observed_history, latest_eligible_nav
from rc6_fund_paper_runtime import _native_allocation, _native_value
import rc6_fund_paper_reconciler as reconciler
from tests.test_rc6_iol_migration_offhost import iol_gateway, _scheduled_reference_clients

def noon(day):
    return datetime.fromisoformat(day + "T12:00:00-03:00")


def bar(day, price):
    native = noon(day)
    return {"timestamp": int(native.timestamp()), "datetime": native.isoformat(), "close": price}


def native_history(symbol, day, prices, prior=None):
    item = dated_iol_fund_comparison()["funds"][symbol]
    at = noon(day)
    end = at.date() - timedelta(days=1)
    asset = dict(symbol=symbol, market="BCBA", currency=item["currency"], type="FCI", description=item["broker_description"])
    bars = [bar(d, price) for d, price in prices]
    raw = {"symbol": symbol, "market": "BCBA", "bars": bars, "total_bars": len(bars)}
    return merge_history(prior, market_capture(asset, raw, end - timedelta(days=9), end, received_at=at))


@pytest.mark.parametrize(("amount", "entry", "exit_price"), [
    ("1000.00", "12.769453", "12.815083"), ("2307.19", "12.815083", "12.769453"),
    ("1509.56", "137.192837", "137.192837"), ("1000.00", "174000", "175000")])
def test_variable_amount_quantities_cash_and_fee_conservation(amount, entry, exit_price):
    # Use the actual native ledger's fixed fee, unit grid, exact residual
    # and valuation; the removed independent percentage convention never
    # owned an FCI account or checked a dated class policy.
    from decimal import ROUND_HALF_UP
    paid, fee = Decimal(amount), Decimal("2.50")
    policy = {"subscription_fee_ars": str(fee), "unit_increment": "0.0000001"}
    allocation = _native_allocation(paid, {"nav": entry}, policy)
    units = Decimal(allocation["units"])
    residual = Decimal(allocation["residual_cash_ars"])
    assert units.as_tuple().exponent == -7
    assert units * Decimal(entry) + residual + fee == paid
    assert 0 <= residual < Decimal(entry) * Decimal(policy["unit_increment"])
    assert _native_value(allocation, {"nav": entry}) == paid - fee
    value = _native_value(allocation, {"nav": exit_price})
    assert value == units * Decimal(exit_price) + residual
    redemption_fee = Decimal("1.00")
    cash = (value - redemption_fee).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    rounding = cash - (value - redemption_fee)
    assert abs(rounding) <= Decimal(".005")
    assert cash - paid == units * (Decimal(exit_price) - Decimal(entry)) - fee - redemption_fee + rounding
    with pytest.raises(ValueError, match="FCI_PAPER_AMOUNT_BELOW_UNIT"):
        _native_allocation(fee, {"nav": entry}, policy)


def test_retired_fund_cash_model_is_not_an_active_reconciler_api():
    assert not hasattr(reconciler, "reconcile_shadow_fund_cash")


def test_scheduled_fund_daily_history_requires_same_gateway_asset_and_own_calendar(iol_gateway):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = noon("2026-12-09")
    args = {"symbol": "IOLCAMA", "market": "BCBA"}
    with pytest.raises(IOLRestError, match="ASSET_RECEIPT_REQUIRED"):
        collector.call("get_fci_daily_closes", args)
    assert transport.calls == []
    transport.responses["IOLCAMA"] = {**args, "currency": "ARS", "asset_type": "Fondo Común de Inversión",
        "name": "IOL Cash Management", "default_settlement_term": "T0"}
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar("2026-12-04", "12.815083")]}
    collector.call("get_fci_asset_info", args)
    capture = collector.call("get_fci_daily_closes", args)
    mark = capture["marks"]["2026-12-04"]
    assert capture["cafci_class_id"] == 3697 and mark["nav"] == "12.815083"
    assert mark["known_at"] == transport.now.isoformat() and mark["provider_bar_at"] != mark["known_at"]
    assert [q for path, q in transport.queries if path == "bars"] == [{"market": ["BCBA"],
        "from": ["2026-11-29 00:00:00"], "to": ["2026-12-08 23:59:59"]}]
    with pytest.raises(IOLRestError, match="ASSET_RECEIPT_REQUIRED"):
        collector.call("get_fci_daily_closes", args)
    collector.call("get_fci_asset_info", args)
    with pytest.raises(IOLRestError, match="ASSET_IDENTITY_MISMATCH"):
        collector.call("get_fci_daily_closes", {**args, "symbol": "PRCPPEB"})
    transport.now = noon("2026-12-12")
    assert collector.call("get_fci_asset_info", args)["type"] == "FCI"
    before_unknown = list(transport.calls)
    transport.now = noon("2027-01-02")
    with pytest.raises(IOLRestError, match="VALUATION_CALENDAR_UNVERIFIED"):
        collector.call("get_fci_asset_info", args)
    assert transport.calls == before_unknown
    assert transport.calls.count("bars") == 1


def test_collector_caches_actual_nav_receipt_and_does_not_reissue_it_between_ticks(iol_gateway, tmp_path):
    from rc6_iol_family_reference import collect
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    at = noon("2026-12-09")
    transport.now = at
    args = {"symbol": "PRCPPEB", "market": "BCBA"}
    transport.responses["PRCPPEB"] = {**args, "currency": "ARS", "asset_type": "Fondo Común de Inversión",
        "name": "Premier Renta Corto Plazo En Pesos", "default_settlement_term": "T0"}
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar("2026-12-04", "173.709006")]}
    transport.responses["terms"] = []
    path = tmp_path / "iol_family_reference_latest.json"
    path.write_text(json.dumps({"fci": [{"asset": args["symbol"], "currency": "ARS", "market": "BCBA"}]}))
    cache = collect(collector, root=tmp_path, db_path=str(tmp_path/"absent.db"), now=at)
    observed = cache["fci_nav_histories"][args["symbol"]]
    assert observed["marks"]["2026-12-04"]["known_at"] == at.isoformat()
    later = at + timedelta(minutes=1)
    transport.now = later
    updated = collect(collector, root=tmp_path, db_path=str(tmp_path/"absent.db"), now=later)
    assert updated["fci_nav_histories"][args["symbol"]] == observed
    assert updated["refreshed_at"] == later.isoformat() and transport.calls.count("bars") == 1
    marks = observed_history(updated["fci_nav_histories"][args["symbol"]], args["symbol"], "ARS", later)
    assert latest_eligible_nav(marks, later)["known_at"] == at.isoformat()
    updated["fci_nav_histories"][args["symbol"]]["last_read_at"] = "invalid"
    path.write_text(json.dumps(updated))
    partial = collect(collector, root=tmp_path, db_path=str(tmp_path/"absent.db"), now=later)
    assert partial["section_states"]["fci:PRCPPEB"] == "REST_ASSET_REFERENCE_ONLY"
    assert any(error.startswith("fci_nav:PRCPPEB:") for error in partial["errors"])


def test_daily_nav_capture_conflicts_and_wrong_source_remain_factual_fail_closed():
    symbol = "ADRDOLA"
    at = noon("2026-12-09")
    old = native_history(symbol, "2026-12-09", [("2026-12-03", "19.845463")])
    assert latest_eligible_nav(observed_history(old, symbol, old["currency"], at), at) is None
    good = native_history(symbol, "2026-12-09", [("2026-12-04", "19.856572")])
    # The asset's native currency is part of the exact receipt, not a label.
    currency = good["currency"]
    with pytest.raises(ValueError):
        observed_history(dict(good, source="PPI_AUTHENTICATED"), symbol, currency, at)
    with pytest.raises(ValueError):
        observed_history(good, symbol, currency, at - timedelta(seconds=1))
    repeat = native_history(symbol, "2026-12-10", [("2026-12-04", "19.856572")], good)
    assert repeat["marks"] == good["marks"] and len(repeat["marks"]) == 1
    changed = native_history(symbol, "2026-12-09", [("2026-12-04", "19.86")], good)
    marks = observed_history(changed, symbol, currency, at)
    assert latest_eligible_nav(marks, at) is None
    equivalent = native_history(symbol, "2026-12-09", [("2026-12-04", "19.85"), ("2026-12-04", "19.85")])
    assert equivalent["marks"]["2026-12-04"]["equivalent_source_rows"] == 2
    assert equivalent["last_read_bar_count"] == 1
    with pytest.raises(ValueError, match="CONFLICTING_SAME_DATE"):
        native_history(symbol, "2026-12-09", [("2026-12-04", "19.85"), ("2026-12-04", "19.86")])
