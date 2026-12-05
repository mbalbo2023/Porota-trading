from copy import deepcopy
from datetime import datetime, timedelta
from io import BytesIO
import json
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

import rc6_cafci_fci_reference as cafci
from rc6_fund_nav_history import (ARCHIVE_KNOWN_AT, LEGACY_SCHEMA, SCHEMA, daily_read_due, frozen_histories,
                                  frozen_native_assets, market_capture, merge_history, observed_history)
from rc6_iol_family_reference import collect
from tests.test_rc6_iol_migration_offhost import iol_gateway, _scheduled_reference_clients


AT = datetime.fromisoformat("2026-12-09T12:00:00-03:00")
EARLIER = datetime.fromisoformat("2026-12-04T12:00:00-03:00")
UNMATCHED = {"BAVBALDA": "USD", "BAVPESA": "ARS", "GESESTRA": "ARS"}


def bar(at=EARLIER, price="10.754211"):
    return {"timestamp": int(at.timestamp()), "datetime": at.isoformat(), "close": price}


def capture(symbol, currency, bars, at=AT, *, description=None, market="BCBA"):
    asset = {"symbol": symbol, "market": "BCBA", "currency": currency, "type": "FCI", "description": description}
    raw = {"symbol": symbol, "market": market, "currency": currency, "bars": bars, "total_bars": len(bars)}
    end = at.date() - timedelta(days=1)
    return market_capture(asset, raw, end - timedelta(days=9), end, received_at=at)


def setup_collector(iol_gateway, tmp_path, symbol="BAVPESA"):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = AT
    args = {"symbol": symbol, "market": "BCBA"}
    currency = frozen_native_assets()[symbol]["currency"]
    # Native fund identity is complete even if the share's settlement or CAFCI class is unknown.
    transport.responses[symbol] = {**args, "currency": currency, "asset_type": "Fondo Común de Inversión",
                                   "name": "Native Fund " + symbol}
    transport.responses["bars"] = {**args, "total_bars": 0, "bars": []}
    transport.responses["terms"] = []
    path = tmp_path / "iol_family_reference_latest.json"
    path.write_text(json.dumps({"fci": [{"asset": symbol, "currency": currency}]}))
    def tick(at):
        transport.now = at
        return collect(collector, root=tmp_path, db_path=str(tmp_path / "absent.db"), now=at)
    return transport, args, tick


@pytest.mark.parametrize("symbol", UNMATCHED)
def test_native_fund_without_class_yields_dated_series_and_does_not_refresh_marks(iol_gateway, tmp_path, symbol):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, symbol)
    currency = UNMATCHED[symbol]
    assert frozen_histories()[symbol] == {}
    empty = tick(AT)
    assert empty["fci_nav_reads"][symbol]["state"] == "NO_BARS_RETURNED"
    history = empty["fci_nav_histories"][symbol]
    assert history["asset_type"] == "FCI" and history["currency"] == currency and history["market"] == "BCBA"
    assert history["cafci_class_id"] is history["class_match_sha256"] is None
    assert history["symbol"] == symbol and history["last_read_bar_count"] == 0
    assert observed_history(history, symbol, currency, AT) == {}
    assert len(history["last_response_sha256"]) == 64
    assert tick(AT + timedelta(minutes=1))["fci_nav_histories"][symbol] == history
    assert transport.calls.count("bars") == transport.calls.count(symbol) == 1
    later = AT + timedelta(hours=1)
    transport.responses["bars"] = {**args, "currency": currency, "bars": [bar()], "total_bars": 1}
    full = tick(later)
    fresh = full["fci_nav_histories"][symbol]
    mark = observed_history(fresh, symbol, currency, later)["2026-12-04"]
    assert full["fci_nav_reads"][symbol]["state"] == "BARS_OBSERVED"
    assert mark["known_at"] == later.isoformat() and mark["nav"] == "10.754211"
    assert datetime.fromisoformat(mark["provider_bar_at"]) == EARLIER
    assert not daily_read_due(fresh, later + timedelta(hours=1))
    assert tick(later + timedelta(minutes=1))["fci_nav_histories"][symbol]["marks"] == fresh["marks"]
    assert transport.calls.count("bars") == transport.calls.count(symbol) == 2
    tomorrow = AT + timedelta(days=1)
    transport.responses["bars"] = {**args, "total_bars": 0, "bars": []}
    reread = tick(tomorrow)["fci_nav_histories"][symbol]
    assert reread["last_read_state"] == "NO_BARS_RETURNED" and reread["last_read_at"] == tomorrow.isoformat()
    assert observed_history(reread, symbol, currency, tomorrow) == {"2026-12-04": mark}


@pytest.mark.parametrize(("path", "state", "stage"), [
    ("BAVPESA", "SYMBOL_NOT_FOUND", "ASSET_INFO"), ("bars", "HISTORY_NOT_FOUND", "DAILY_BARS"),
])
def test_native_404_is_distinct_from_empty_200_and_does_not_repeat(iol_gateway, tmp_path, monkeypatch,
                                                                  path, state, stage):
    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    original = transport.open
    attempts = []
    def missing(request, timeout):
        if urlsplit(request.full_url).path.split("/")[-1] == path:
            attempts.append(transport.now)
            raise HTTPError(request.full_url, 404, "fixture missing", {}, BytesIO())
        return original(request, timeout)
    monkeypatch.setattr(transport, "open", missing)
    symbol = args["symbol"]
    first = tick(AT)
    record = first["fci_nav_reads"][symbol]
    assert (record["state"], record["stage"]) == (state, stage)
    if stage == "ASSET_INFO":
        assert "currency" not in record and record["requested_currency"] == "ARS"
    else:
        assert record["currency"] == "ARS"
    assert symbol not in first["fci_nav_histories"]
    assert tick(AT + timedelta(minutes=1))["fci_nav_reads"][symbol] == record
    assert attempts == [AT]
    monkeypatch.setattr(transport, "open", original)
    recovered = tick(AT + timedelta(days=1))
    assert recovered["fci_nav_reads"][symbol]["state"] == "NO_BARS_RETURNED"
    assert symbol in recovered["fci_nav_histories"] and not recovered["fci_nav_histories"][symbol]["marks"]


def test_missing_cafci_file_keeps_archived_native_data_and_collects_new_marks(iol_gateway, tmp_path, monkeypatch):
    # Use a normally verified class so its loss actually exercises the optional dependency.
    symbol = "IOLCAMA"
    transport, args, tick = setup_collector(iol_gateway, tmp_path, symbol)
    transport.responses[symbol]["name"] = frozen_native_assets()[symbol]["description"]
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(price="12.815083")]}
    assert capture(symbol, "ARS", [], description="IOL Cash Management")["cafci_class_id"] == 3697
    with monkeypatch.context() as patch:
        patch.setattr(cafci, "FCI_COMPARISON_FILE", tmp_path / "missing-comparison.json")
        cafci.dated_iol_fund_comparison.cache_clear()
        frozen_histories.cache_clear()
        assert frozen_histories()[symbol]["2026-12-04"]["known_at"] == ARCHIVE_KNOWN_AT
        current = tick(AT)
        assert "observed_class_candidate" not in current["fci_asset_references"][symbol]
        history = current["fci_nav_histories"][symbol]
        assert history["cafci_class_id"] is history["class_match_sha256"] is None
        assert observed_history(history, symbol, "ARS", AT)["2026-12-04"]["nav"] == "12.815083"
    frozen_histories.cache_clear()


@pytest.mark.parametrize("bars", [[], [bar(price="1.23")]], ids=["empty", "new-price"])
def test_changed_fund_master_keeps_the_old_series_and_holds_the_symbol(iol_gateway, tmp_path, bars):
    from rc6_shadow_runtime import fund_execution

    symbol = "PRCPPEB"
    transport, args, tick = setup_collector(iol_gateway, tmp_path, symbol)
    old = capture(symbol, "ARS", [bar(price="173.709006")], EARLIER + timedelta(days=1),
                  description=frozen_native_assets()[symbol]["description"])
    assert old["cafci_class_id"] is not None
    path = tmp_path / "iol_family_reference_latest.json"
    prior = json.loads(path.read_text())
    prior["fci_nav_histories"] = {symbol: old}
    path.write_text(json.dumps(prior))
    transport.responses[symbol]["name"] = "Changed fund identity"
    transport.responses["bars"] = {**args, "bars": bars, "total_bars": len(bars)}
    current = tick(AT)
    assert current["fci_nav_histories"][symbol] == old
    read = current["fci_nav_reads"][symbol]
    assert (read["state"], read["stage"], read["reason"]) == (
        "READ_FAILED", "DAILY_BARS", "FCI_DAILY_HISTORY_IDENTITY_CHANGED")
    decisions = [row for row in fund_execution.evaluate({"IOL_FAMILY_REFERENCE": current}, AT)
                 if row["instrument"] == symbol and row["basis"] != fund_execution.REPLAY]
    assert decisions and all(row["state"] == "HOLD" and "entry_cash" not in row for row in decisions)


def test_a_new_native_listing_does_not_dispute_its_price_against_the_former_fund():
    symbol = "PRCPPEB"
    current = capture(symbol, "ARS", [bar(price="1.23")], description="Different fund")
    new_series = merge_history({}, current)
    assert observed_history(new_series, symbol, "ARS", AT)["2026-12-04"]["nav"] == "1.23"


def test_empty_cache_rotates_all_21_native_funds_one_per_tick(iol_gateway, tmp_path, monkeypatch):
    server, client, transport, advance = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    archive, assets = frozen_histories(), frozen_native_assets()
    transport.responses["terms"] = []
    for symbol, asset in assets.items():
        transport.responses[symbol] = {**asset, "symbol": symbol, "market": "BCBA", "asset_type": "FCI"}
    original = transport.open
    symbols_read = []
    def bars_for_requested_symbol(request, timeout):
        path = urlsplit(request.full_url).path.split("/")
        if path[-1] == "bars":
            symbol = path[-2]
            symbols_read.append(symbol)
            dated = archive[symbol].get("2026-12-04")
            bars = [bar(price=dated["nav"])] if dated else []
            transport.responses["bars"] = {"symbol": symbol, "market": "BCBA", "total_bars": len(bars), "bars": bars}
        return original(request, timeout)
    monkeypatch.setattr(transport, "open", bars_for_requested_symbol)
    for index in range(len(assets)):
        transport.now = AT + timedelta(minutes=index)
        advance(60)
        result = collect(collector, root=tmp_path, db_path=str(tmp_path / "absent.db"), now=transport.now)
        assert len(symbols_read) == index + 1
    assert len(symbols_read) == len(set(symbols_read)) == len(assets) == 21
    assert set(result["fci_nav_histories"]) == set(assets)
    assert {s for s, r in result["fci_nav_reads"].items() if r["state"] == "NO_BARS_RETURNED"} == set(UNMATCHED)


@pytest.mark.parametrize(("change", "reason"), [
    ({"symbol": "GESESTRA"}, "IOL_FUND_DAILY_BARS_IDENTITY_MISMATCH"),
    ({"currency": "USD"}, "IOL_FUND_DAILY_BARS_IDENTITY_MISMATCH"),
    ({"bars": [{**bar(), "symbol": "GESESTRA"}]}, "IOL_FUND_DAILY_BARS_IDENTITY_MISMATCH"),
    ({"bars": [bar(), bar()], "total_bars": 2}, "IOL_FUND_DAILY_BARS_UNVERIFIED"),
    ({"total_bars": 20}, "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED"),
])
def test_bad_wire_history_retains_date_and_distinguishes_identity_from_invalid_bars(iol_gateway, tmp_path, change, reason):
    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    symbol = args["symbol"]
    raw = {**args, "bars": [bar()], "total_bars": 1}
    transport.responses["bars"] = raw
    previous = tick(AT)["fci_nav_histories"][symbol]
    later = AT + timedelta(days=1)
    transport.responses["bars"] = {**raw, **change}
    current = tick(later)
    assert current["fci_nav_histories"][symbol] == previous
    read = current["fci_nav_reads"][symbol]
    assert (read["state"], read["stage"], read["reason"], read["currency"]) == ("READ_FAILED", "DAILY_BARS", reason, "ARS")
    assert tick(later + timedelta(minutes=1))["fci_nav_reads"][symbol] == read
    assert transport.calls.count("bars") == transport.calls.count(symbol) == 2


def test_closed_window_does_not_delay_the_first_eligible_native_read(iol_gateway, tmp_path):
    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    symbol = args["symbol"]
    closed, opened = AT.replace(hour=10, minute=29), AT.replace(hour=10, minute=30)
    assert tick(closed)["fci_nav_reads"][symbol]["reason"] == "IOL_GATEWAY_MARKET_WINDOW_CLOSED"
    assert transport.calls == []
    assert tick(opened)["fci_nav_reads"][symbol]["state"] == "NO_BARS_RETURNED"
    assert transport.calls.count("bars") == 1


def test_legacy_exact_series_migrates_without_changing_first_knowledge_and_native_identity(monkeypatch):
    symbol, currency = "IOLCAMA", "ARS"
    first = capture(symbol, currency, [bar(price="12.815083")], description="IOL Cash Management")
    old = deepcopy(first)
    old["schema"] = LEGACY_SCHEMA
    for key in ("asset_type", "last_read_state", "last_read_bar_count", "last_response_sha256",
                "requested_from", "requested_to"):
        old.pop(key)
    assert old["cafci_class_id"] == 3697
    later = AT + timedelta(days=1)
    monkeypatch.setattr("rc6_fund_nav_history.fund_class_observation", lambda *args, **kwargs: None)
    new = capture(symbol, currency, [bar(price="12.815083"), bar(AT, "12.87")], later,
                  description="  IOL cash   MANAGEMENT ")
    current = merge_history(old, new)
    assert current["schema"] == SCHEMA and current["cafci_class_id"] is None
    assert observed_history(current, symbol, currency, later)["2026-12-04"] == old["marks"]["2026-12-04"]
    assert current["marks"]["2026-12-09"]["known_at"] == later.isoformat()
    with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
        merge_history(old, {**new, "currency": "USD"})
    with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
        merge_history(old, {**new, "cafci_class_id": 1, "class_match_sha256": old["class_match_sha256"]})
    with pytest.raises(ValueError, match="CLASS_IDENTITY"):
        observed_history({**old, "cafci_class_id": None}, symbol, currency, later)


@pytest.mark.parametrize("edition", [{"symbol": "OTHER"}, {"currency": "USD"}, {"market": "NYSE"}])
def test_per_bar_echo_cannot_cross_a_native_symbol(edition):
    with pytest.raises(ValueError, match="BAR_IDENTITY_MISMATCH"):
        capture("BAVPESA", "ARS", [{**bar(), **edition}])


def test_unclosed_future_or_duplicate_bar_never_enters_native_cache():
    for bars in ([bar(AT)], [bar(AT + timedelta(days=1))], [bar(), bar()]):
        with pytest.raises(ValueError, match="CLOCK_UNVERIFIED|DATE_DUPLICATE_OR_INVALID"):
            capture("BAVPESA", "ARS", bars)
    with pytest.raises(ValueError, match="HISTORY_IDENTITY"):
        capture("BAVPESA", "ARS", [bar()], market="NYSE")
    history = capture("BAVPESA", "ARS", [bar()])
    with pytest.raises(ValueError, match="CAPTURE_INVALID"):
        observed_history(history, "BAVPESA", "ARS", AT - timedelta(seconds=1))
