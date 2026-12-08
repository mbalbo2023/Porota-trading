from datetime import datetime

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from tests.test_rc6_iol_migration_offhost import (
    GGAL, _scheduled_reference_clients, iol_gateway,
)


AT = datetime.fromisoformat("2026-12-08T14:00:00-03:00")
ARGS = {"symbol": "GGAL", "market": "BCBA", "session": "2026-12-04"}


def native_daily_bar():
    native = datetime.fromisoformat("2026-12-04T18:00:00-03:00")
    return {"timestamp": int(native.timestamp()), "datetime": native.isoformat(),
            "open": 100, "high": 102, "low": 99, "close": 101, "volume": 200}


def test_eod_gateway_reads_one_native_asset_and_exact_completed_session(iol_gateway, monkeypatch):
    import rc6_iol_daily_eod as daily

    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = AT
    transport.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "currency": "ARS",
                                   "total_bars": 1, "bars": [native_daily_bar()]}
    original_capture = daily.market_capture
    observed = []
    def capture(asset, raw, session, *, received_at):
        observed.append((asset, raw, session, received_at))
        return original_capture(asset, raw, session, received_at=received_at)
    monkeypatch.setattr(daily, "market_capture", capture)
    result = collector.call("get_daily_eod_reference", ARGS)
    assert result["scope"] == "NATIVE_IOL_SYMBOL_MARKET_DAILY"
    assert result["settlement"] == "UNREPORTED" and result["source"] == "IOL_REST"
    assert result["asset_observed_at"] == result["known_at"] == AT.isoformat()
    assert result["readiness"] == "NONE" and result["density_authority"] is False
    assert transport.calls == ["token", "GGAL", "bars"]
    queries = [query for path, query in transport.queries if path == "bars"]
    assert queries == [{"market": ["BCBA"], "from": ["2026-12-04 00:00:00"],
                        "to": ["2026-12-04 23:59:59"]}]
    asset, _, session, received = observed[0]
    assert (asset["symbol"], asset["market"], asset["currency"], asset["type"]) == (
        "GGAL", "BCBA", "ARS", "ACCIONES")
    assert asset["observed_at"] == AT.isoformat()
    assert session.isoformat() == ARGS["session"] and received == AT


@pytest.mark.parametrize(("changes", "reason"), [
    ({"symbol": "UNSCOPED"}, "IOL_GATEWAY_IDENTITY_SCOPE_DENIED"),
    ({"session": "2026-12-07"}, "IOL_DAILY_SESSION_NOT_COMPLETE"),
    ({"session": "20261204"}, "IOL_GATEWAY_REFERENCE_ARGUMENTS_DENIED"),
    ({"settlement": "T1"}, "IOL_GATEWAY_REFERENCE_ARGUMENTS_DENIED"),
])
def test_eod_gateway_denies_wrong_scope_or_incomplete_session_before_oauth(iol_gateway, changes, reason):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = AT
    with pytest.raises(IOLRestError, match=reason):
        collector.call("get_daily_eod_reference", {**ARGS, **changes})
    assert transport.calls == []


def test_eod_gateway_rejects_ambiguous_catalog_currency_before_any_wire(iol_gateway):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = AT
    other = (*GGAL[:3], "USD", GGAL[4])
    server.refresh_scope({"scanner": [GGAL], "exit_reader": []}, reference_allowed=[GGAL, other])
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
        collector.call("get_daily_eod_reference", ARGS)
    assert transport.calls == []


def test_eod_gateway_rejects_changed_native_asset_currency_before_daily_bars(iol_gateway):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = AT
    transport.responses["GGAL"] = {"symbol": "GGAL", "market": "BCBA", "currency": "USD",
                                    "asset_type": "ACCIONES"}
    with pytest.raises(IOLRestError, match="IOL_ASSET_CURRENCY_UNVERIFIED"):
        collector.call("get_daily_eod_reference", ARGS)
    assert transport.calls == ["token", "GGAL"]
