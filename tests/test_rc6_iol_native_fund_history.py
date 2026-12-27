from copy import deepcopy
from datetime import datetime, timedelta
from io import BytesIO
import json
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

import rc6_cafci_fci_reference as cafci
from rc6_fund_nav_history import (ARCHIVE_KNOWN_AT, LEGACY_SCHEMA, SCHEMA, daily_read_due, frozen_histories,
                                  frozen_native_assets, market_capture, merge_history, observed_history,
                                  observed_iol_redemption_terms, business_date, required_valuation_date)
from ak_byma_calendar import es_dia_habil_operativo
from rc6_iol_family_reference import cash_reference_priority, collect, fund_daily_read_due, funds_reference_due
from iol_market_collector_rc6 import CollectionPolicy
from tests.test_rc6_iol_migration_offhost import iol_gateway, _scheduled_reference_clients


AT = datetime.fromisoformat("2026-12-09T12:00:00-03:00")
EARLIER = datetime.fromisoformat("2026-12-04T12:00:00-03:00")
UNMATCHED = {"BAVBALDA": "USD", "BAVPESA": "ARS", "GESESTRA": "ARS"}


def bar(at=EARLIER, price="10.754211"):
    return {"timestamp": int(at.timestamp()), "datetime": at.isoformat(), "close": price}


def test_native_channel_redemption_keeps_exact_symbol_currency_and_first_knowledge():
    receipt = observed_iol_redemption_terms("IOLCAMA", "ARS", AT)
    assert receipt["business_days"] == 1
    assert receipt["source"] == "IOL_PUBLIC_CHANNEL_DATED"
    assert receipt["known_at"] == "2026-12-05T17:22:28+00:00"
    assert receipt["source_reference"].startswith("https://iol.invertironline.com/")
    assert len(receipt["source_sha256"]) == 64
    assert observed_iol_redemption_terms("IOLCAMA", "USD", AT) is None
    assert observed_iol_redemption_terms("IOLCAMA", "ARS", EARLIER) is None
    # Unknown native symbols do not inherit either another fund's term or a CAFCI class term.
    assert observed_iol_redemption_terms("BAVPESA", "ARS", AT) is None
    assert observed_iol_redemption_terms("PRCPPEB", "ARS", AT)["business_days"] == 0


def capture(symbol, currency, bars, at=AT, *, description=None, market="BCBA"):
    asset = {"symbol": symbol, "market": "BCBA", "currency": currency, "type": "FCI", "description": description}
    raw = {"symbol": symbol, "market": market, "currency": currency, "bars": bars, "total_bars": len(bars)}
    end = at.date() - timedelta(days=1)
    return market_capture(asset, raw, end - timedelta(days=9), end, received_at=at)


def setup_collector(iol_gateway, tmp_path, symbol="BAVPESA", db_path=None):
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
    def tick(at, *, funds_only=False, pending_only=False):
        transport.now = at
        return collect(collector, root=tmp_path, db_path=str(db_path or tmp_path / "absent.db"), now=at,
                       funds_only=funds_only, pending_only=pending_only)
    return transport, args, tick


def test_native_nav_on_dec7_is_preserved_independently_of_the_settlement_model(iol_gateway, tmp_path):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, "IOLCAMA")
    received = datetime.fromisoformat("2026-12-08T14:00:00-03:00")
    native = datetime.fromisoformat("2026-12-07T12:00:00-03:00")
    transport.responses["IOLCAMA"]["name"] = "IOL Cash Management"
    transport.responses["bars"] = {**args, "total_bars": 2, "bars": [
        bar(EARLIER, "12.815083"), bar(native, "12.825083")]}
    current = tick(received, funds_only=True)
    assert current["fci_nav_reads"]["IOLCAMA"]["state"] == "BARS_OBSERVED"
    history = current["fci_nav_histories"]["IOLCAMA"]
    marks = observed_history(history, "IOLCAMA", "ARS", received)
    assert set(marks) == {"2026-12-04", "2026-12-07"}
    mark = marks["2026-12-07"]
    assert mark["valuation_date"] == "2026-12-07" and mark["nav"] == "12.825083"
    assert datetime.fromisoformat(mark["provider_bar_at"]) == native
    assert mark["known_at"] == received.isoformat()
    # Source observation and the conservative PAPER/settlement requirement are distinct facts.
    assert max(marks) == "2026-12-07" and required_valuation_date(received).isoformat() == "2026-12-04"
    assert not es_dia_habil_operativo(native.date())
    terms = observed_iol_redemption_terms("IOLCAMA", "ARS", received)
    assert business_date(native.date(), terms["business_days"]).isoformat() == "2026-12-09"
    assert not daily_read_due(history, received)


@pytest.mark.parametrize("current_day", [False, True])
def test_collector_prioritizes_the_exact_nav_of_a_pending_native_subscription(iol_gateway, tmp_path, current_day):
    from be_paper_engine import PaperStore
    from rc6_fund_paper_runtime import NATIVE_SCHEMA
    from rc6_paper_family_lifecycle import init_schema

    symbol, path = "IOLCAMA", tmp_path / "paper.sqlite"
    transport, args, tick = setup_collector(iol_gateway, tmp_path, symbol, path)
    store = PaperStore(path)
    init_schema(store)
    as_of = AT if current_day else datetime.fromisoformat("2026-12-14T12:00:00-03:00")
    existing_bar = (EARLIER + timedelta(days=4) if current_day
                    else datetime.fromisoformat("2026-12-11T12:00:00-03:00"))
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(existing_bar)]}
    cached = tick(as_of, funds_only=True)["fci_nav_histories"][symbol]
    assert not daily_read_due(cached, as_of)

    with store.connect() as db:
        db.execute("""INSERT INTO paper_family_lifecycle(lifecycle_id,family,instrument,currency,state,updated_at)
            VALUES('native','FCI',?,'ARS','SUBSCRIBE_REQUESTED',?)""", (symbol, AT.isoformat()))
        db.execute("""INSERT INTO paper_family_lifecycle_events(event_id,lifecycle_id,family,to_state,amount,occurred_at,detail_json)
            VALUES('entry','native','FCI','SUBSCRIBE_REQUESTED','-100',?,?)""",
            (AT.isoformat(), json.dumps({"fci_entry_v1": {"schema": NATIVE_SCHEMA, "symbol": symbol,
                                                        "currency": "ARS", "market": "BCBA"}})))

    day = AT.date().isoformat()
    early = fund_daily_read_due(root=tmp_path, db_path=str(path), now=as_of, pending_only=True)
    assert early["due"] is not current_day
    current = as_of.replace(hour=18, minute=20) if current_day else as_of + timedelta(minutes=1)
    due = fund_daily_read_due(root=tmp_path, db_path=str(path), now=current, pending_only=True)
    assert (due["reason"], due["symbol"], due["required_valuation_date"]) == ("FCI_PAPER_EXACT_VALUATION_DUE", symbol, day)
    assert cash_reference_priority(root=tmp_path, db_path=str(path), now=current)
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(existing_bar)]}
    empty = tick(current, funds_only=True, pending_only=True)
    assert empty["fci_nav_reads"][symbol]["state"] == "NO_BARS_RETURNED"
    assert empty["fci_nav_histories"][symbol]["marks"] == cached["marks"]
    current += timedelta(hours=1)
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(AT, "10.75")]}
    provisional = tick(current, funds_only=True, pending_only=True)
    assert provisional["fci_nav_reads"][symbol]["state"] == "READ_FAILED"
    assert provisional["fci_nav_histories"][symbol]["marks"] == cached["marks"]
    current += timedelta(hours=1)
    provider_at = AT.replace(hour=19, minute=6)
    bars = [bar(AT, "10.75"), bar(provider_at, "10.80"), bar(existing_bar)]
    transport.responses["bars"] = {**args, "total_bars": len(bars), "bars": bars}
    collected = tick(current, funds_only=True, pending_only=True)
    assert collected["fci_collection"]["required_valuation_date"] == day
    history = collected["fci_nav_histories"][symbol]
    assert history["requested_from"] == history["requested_to"] == day
    marks = observed_history(history, symbol, "ARS", current)
    assert marks[day]["known_at"] == current.isoformat()
    assert datetime.fromisoformat(marks[day]["provider_bar_at"]) == provider_at
    assert marks[existing_bar.date().isoformat()] == cached["marks"][existing_bar.date().isoformat()]
    assert not fund_daily_read_due(root=tmp_path, db_path=str(path), now=current, pending_only=True)["due"]
    with store.connect() as db:
        assert db.execute("SELECT state FROM paper_family_lifecycle").fetchone()[0] == "SUBSCRIBE_REQUESTED"
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("conflict_on_required_date", [False, True])
def test_native_conflicting_history_retries_only_the_required_valuation_date(
    iol_gateway, tmp_path, monkeypatch, conflict_on_required_date,
):
    from types import SimpleNamespace

    from rc6_fund_paper_runtime import _native_mark, _native_source
    from scripts.rc6_learning_release_refresh import _fci_metadata

    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    symbol = args["symbol"]
    old_conflict = [bar(EARLIER), bar(EARLIER + timedelta(minutes=1), "10.80")]
    transport.responses["bars"] = {**args, "total_bars": len(old_conflict), "bars": old_conflict}
    rejected = tick(AT, funds_only=True)
    assert rejected["fci_nav_reads"][symbol]["state"] == "READ_FAILED"
    assert symbol not in rejected["fci_nav_histories"]
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    store = SimpleNamespace(path=str(tmp_path / "absent.db"))
    summary = _fci_metadata(store, AT)
    assert summary["nav_histories"] == 0
    assert summary["symbols"][0]["reason"] == "FCI_DAILY_NAV_CONFLICTING_SAME_DATE"
    with pytest.raises(ValueError, match="FCI_DAILY_NAV_CONFLICTING_SAME_DATE"):
        _native_source(rejected, symbol, AT)

    # The normal retry interval still applies after the wide-range failure.
    assert tick(AT + timedelta(minutes=1), funds_only=True)["fci_nav_reads"][symbol] == rejected["fci_nav_reads"][symbol]
    tomorrow, day = AT + timedelta(days=1), AT.date().isoformat()
    provider_bars = [*old_conflict, bar(AT, "10.90")]
    if conflict_on_required_date:
        provider_bars.append(bar(AT + timedelta(minutes=1), "11.20"))
    transport.responses["bars"] = {**args, "total_bars": len(provider_bars), "bars": provider_bars}
    retry = tick(tomorrow, funds_only=True)
    read = retry["fci_nav_reads"][symbol]
    assert read["requested_valuation_date"] == day
    assert transport.calls.count("bars") == 2
    if conflict_on_required_date:
        assert read["state"] == "READ_FAILED" and symbol not in retry["fci_nav_histories"]
        entry = {"symbol": symbol, "description": retry["fci_asset_references"][symbol]["description"]}
        retained = capture(symbol, "ARS", [bar(AT, "10.90")], tomorrow - timedelta(seconds=1),
                           description=entry["description"])
        retry["fci_nav_histories"][symbol] = retained
        with pytest.raises(ValueError, match="FCI_DAILY_NAV_CONFLICTING_SAME_DATE"):
            _native_mark(retry, entry, AT.date(), tomorrow)
        read["requested_valuation_date"] = EARLIER.date().isoformat()
        assert _native_mark(retry, entry, AT.date(), tomorrow)["nav"] == "10.90"
    else:
        assert read["state"] == "BARS_OBSERVED"
        history = retry["fci_nav_histories"][symbol]
        assert history["requested_from"] == history["requested_to"] == day
        marks = observed_history(history, symbol, "ARS", tomorrow)
        assert set(marks) == {day}
        assert marks[day]["known_at"] == tomorrow.isoformat()
        assert marks[day]["nav"] == "10.90"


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
def test_changed_fund_master_keeps_the_old_series_and_holds_the_symbol(iol_gateway, tmp_path, bars, monkeypatch):
    from be_paper_engine import PaperStore
    import rc6_fund_paper_runtime as runtime
    import rc6_paper_family_lifecycle as lifecycle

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
    # The native receipt owner—not the retired hypothetical evaluator—rejects
    # the changed master against the preserved old NAV. Test the real local
    # lifecycle dispatcher after isolating the unrelated operator gate; no
    # broker route or financial commit is permitted on this input.
    with pytest.raises(ValueError, match="FCI_NATIVE_IDENTITY_OR_READ_AMBIGUOUS"):
        runtime._native_source(current, symbol, AT)
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    monkeypatch.setattr(runtime, "_native_gate", lambda at: None)
    monkeypatch.setattr(lifecycle, "_now", lambda: AT.isoformat())
    store = PaperStore(str(tmp_path / "native-identity-rejected.db"))
    lifecycle.FamilyPaperExecutor(store)
    report = {}
    runtime._native_tick(store, AT, current, report)
    decision, = [row for row in report["instrument_results"] if row["symbol"] == symbol]
    assert decision["state"] == "HOLD" and decision["code"] == "FCI_NATIVE_IDENTITY_OR_READ_AMBIGUOUS"
    assert decision["real_routes_used"] == [] and "entry_cash" not in decision
    assert decision["nav_value"] == old["marks"]["2026-12-04"]["nav"]
    assert decision["nav_known_at"] == old["marks"]["2026-12-04"]["known_at"]
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM paper_family_lifecycle_events WHERE family='FCI'").fetchone()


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
    ({"bars": [bar(), bar(price="12")], "total_bars": 2}, "IOL_FUND_DAILY_BARS_UNVERIFIED"),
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


def test_fund_native_read_before_spot_open_does_not_require_a_spot_book(iol_gateway, tmp_path):
    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    symbol = args["symbol"]
    closed, opened = AT.replace(hour=10, minute=29), AT.replace(hour=10, minute=30)
    assert tick(closed, funds_only=True)["fci_nav_reads"][symbol]["state"] == "NO_BARS_RETURNED"
    assert tick(opened, funds_only=True)["fci_nav_reads"][symbol]["state"] == "NO_BARS_RETURNED"
    assert transport.calls == ["token", symbol, "bars"]
    assert transport.calls.count("bars") == 1


def test_funds_only_initializes_the_actual_cache_on_a_holiday_and_retains_nav_clocks(iol_gateway, tmp_path):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, "PRCPPEB")
    symbol = args["symbol"]
    path = tmp_path / "iol_family_reference_latest.json"
    prior = json.loads(path.read_text())
    # The installed Dec-04 cache has no native maps even though its envelope schema is valid.
    prior.update(schema="rc6-iol-family-reference-v1", refreshed_at=EARLIER.isoformat(),
                 source="IOL_MCP", rotation={"fixed_index": 7, "option_underlying_index": 3},
                 fixed_income_shadow_books={"untouched": {"observed_at": EARLIER.isoformat()}},
                 cauciones={"ARS": [{"tna": 24, "observed_at": EARLIER.isoformat()}]})
    path.write_text(json.dumps(prior))
    holiday = datetime.fromisoformat("2026-12-08T14:00:00-03:00")
    due = fund_daily_read_due(root=tmp_path, db_path=str(tmp_path / "absent.db"), now=holiday)
    assert due["due"] and due["required_valuation_date"] == "2026-12-04"
    assert transport.calls == []  # Planning needs neither a gateway session nor OAuth.
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(price="173.709006")]}
    current = tick(holiday, funds_only=True)
    assert current["collection_scope"] == "FCI_ONLY"
    assert current["rotation"]["fixed_index"] == 7 and current["rotation"]["option_underlying_index"] == 3
    # The old hypothetical-book artifact cannot be republished or become
    # part of the fund-only factual cache. Retained independent facts survive.
    assert "fixed_income_shadow_books" not in current
    assert "fixed_income_shadow_books" not in json.loads(path.read_text())
    assert current["cauciones"]["ARS"][0]["observed_at"] == EARLIER.isoformat()
    assert transport.calls == ["token", symbol, "bars"]
    history = current["fci_nav_histories"][symbol]
    assert history["last_read_at"] == holiday.isoformat()
    mark = observed_history(history, symbol, "ARS", holiday)["2026-12-04"]
    assert mark["known_at"] == holiday.isoformat() and datetime.fromisoformat(mark["provider_bar_at"]) == EARLIER
    preopen = AT.replace(hour=10, minute=29)
    assert not funds_reference_due(root=tmp_path, db_path=str(tmp_path / "absent.db"), now=preopen)
    assert not daily_read_due(history, preopen)
    assert tick(preopen, funds_only=True)["fci_nav_histories"][symbol] == history
    assert transport.calls == ["token", symbol, "bars"]


def test_fund_shared_wire_budget_defers_without_an_hour_of_instrument_negative_cache(iol_gateway, tmp_path):
    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    server, _, _, advance = iol_gateway
    symbol = args["symbol"]
    original_policy = server._rest.governor.policy
    server._rest.governor.policy = CollectionPolicy(max_calls_per_minute=1)
    first = tick(AT, funds_only=True)
    read = first["fci_nav_reads"][symbol]
    assert (read["state"], read["reason"], read["scope"], read["retry_policy"]) == (
        "DEFERRED", "IOL_GATEWAY_RATE_HOLD", "SHARED_SOURCE", "NEXT_NORMAL_COLLECTOR_TICK")
    assert first["fci_collection"]["state"] == "DEFERRED"
    assert transport.calls == ["token"]
    later = AT + timedelta(minutes=1)
    assert funds_reference_due(root=tmp_path, db_path=str(tmp_path / "absent.db"), now=later)
    assert transport.calls == ["token"]
    advance(60)
    server._rest.governor.policy = original_policy
    recovered = tick(later, funds_only=True)
    assert recovered["fci_collection"]["state"] == "OBSERVED"
    assert recovered["fci_nav_reads"][symbol]["state"] == "NO_BARS_RETURNED"
    assert transport.calls == ["token", symbol, "bars"]


def test_bad_native_history_row_does_not_hide_a_healthy_fund_or_crash_the_collector(iol_gateway, tmp_path):
    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    healthy = tick(AT, funds_only=True)
    path = tmp_path / "iol_family_reference_latest.json"
    healthy["fci"].append({"asset": "GESESTRA", "currency": "ARS"})
    healthy["fci_asset_references"]["GESESTRA"] = None
    healthy["fci_nav_histories"]["GESESTRA"] = "legacy invalid row"
    path.write_text(json.dumps(healthy))
    transport.responses["GESESTRA"] = {"symbol": "GESESTRA", "market": "BCBA", "currency": "ARS",
                                       "asset_type": "FCI", "name": "Native Fund GESESTRA"}
    transport.responses["bars"] = {"symbol": "GESESTRA", "market": "BCBA", "total_bars": 0, "bars": []}
    later = AT + timedelta(minutes=1)
    assert funds_reference_due(root=tmp_path, db_path=str(tmp_path / "absent.db"), now=later)
    current = tick(later, funds_only=True)
    assert current["fci_collection"]["state"] == "INSTRUMENT_HOLD"
    assert current["fci_nav_reads"]["GESESTRA"]["state"] == "READ_FAILED"
    assert current["fci_nav_histories"][args["symbol"]] == healthy["fci_nav_histories"][args["symbol"]]


@pytest.mark.parametrize("broken_read", [None, "failed"], ids=["missing-receipt", "failed-then-recovered"])
def test_due_fund_repairs_its_read_receipt_without_redating_retained_nav(iol_gateway, tmp_path, broken_read):
    transport, args, tick = setup_collector(iol_gateway, tmp_path)
    _, _, _, advance = iol_gateway
    symbol = args["symbol"]
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar()]}
    first = tick(AT, funds_only=True)
    prior_mark = first["fci_nav_histories"][symbol]["marks"]["2026-12-04"]
    if broken_read is None:
        first["fci_nav_reads"].pop(symbol)
    else:
        first["fci_nav_reads"][symbol] = {"symbol": symbol, "market": "BCBA", "currency": "ARS",
            "state": "READ_FAILED", "stage": "DAILY_BARS", "attempted_at": AT.isoformat(),
            "reason": "IOL_FUND_DAILY_BARS_UNVERIFIED"}
    (tmp_path / "iol_family_reference_latest.json").write_text(json.dumps(first))
    later = AT + timedelta(minutes=61)
    assert funds_reference_due(root=tmp_path, db_path=str(tmp_path / "absent.db"), now=later)
    advance(61 * 60)
    recovered = tick(later, funds_only=True)
    assert recovered["fci_nav_reads"][symbol]["state"] == "BARS_OBSERVED"
    assert recovered["fci_nav_histories"][symbol]["marks"]["2026-12-04"] == prior_mark
    assert recovered["fci_nav_histories"][symbol]["last_read_at"] == later.isoformat()
    assert transport.calls.count("bars") == 2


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


def test_unclosed_future_or_conflicting_bar_never_enters_native_cache():
    same_day = capture("BAVPESA", "ARS", [bar(AT)])
    assert same_day["marks"] == {} and same_day["response_selection"]["outside_window_rows"] == 1
    with pytest.raises(ValueError, match="FUTURE_SOURCE_CLOCK"):
        capture("BAVPESA", "ARS", [bar(AT + timedelta(days=1))])
    with pytest.raises(ValueError, match="CONFLICTING_SAME_DATE"):
        capture("BAVPESA", "ARS", [bar(), bar(price="12")])
    with pytest.raises(ValueError, match="HISTORY_IDENTITY"):
        capture("BAVPESA", "ARS", [bar()], market="NYSE")
    history = capture("BAVPESA", "ARS", [bar()])
    with pytest.raises(ValueError, match="CAPTURE_INVALID"):
        observed_history(history, "BAVPESA", "ARS", AT - timedelta(seconds=1))


def test_exact_same_day_nav_needs_a_postclose_provider_clock():
    asset = {"symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS", "type": "FCI",
             "description": "IOL Cash Management"}
    day = AT.date()
    response = {"symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS",
                "bars": [bar(AT)], "total_bars": 1}
    with pytest.raises(ValueError, match="WINDOW_OR_COUNT_INVALID"):
        market_capture(asset, response, day, day, received_at=AT)
    with pytest.raises(ValueError, match="NAV_PROVENANCE_INVALID"):
        market_capture(asset, response, day, day, received_at=AT.replace(hour=20))


@pytest.mark.parametrize("receipt_day", [0, 1])
def test_exact_fund_receipt_uses_closing_nav_and_keeps_provisional_clock(receipt_day):
    asset = {"symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS", "type": "FCI",
             "description": "IOL Cash Management"}
    day = AT.date()
    close = AT.replace(hour=19, minute=6)
    received = AT.replace(hour=20) + timedelta(days=receipt_day)
    response = {"symbol": "IOLCAMA", "market": "BCBA", "total_bars": 2,
                "bars": [bar(AT, "12.817517"), bar(close, "12.830271")]}
    history = market_capture(asset, response, day, day, received_at=received)
    mark = observed_history(history, "IOLCAMA", "ARS", received)[day.isoformat()]
    assert mark["nav"] == "12.830271"
    assert datetime.fromisoformat(mark["provider_bar_at"]) == close
    assert mark["known_at"] == received.isoformat()
    assert len(history["provisional_provider_clocks"]) == 1
    assert datetime.fromisoformat(history["provisional_provider_clocks"][0]) == AT
    assert history["response_selection"]["raw_rows"] == 2
    assert history["response_selection"]["equivalent_rows_coalesced"] == 0
    assert history["response_selection"]["in_window_rows"] == 1
    response["bars"][0] = bar(close - timedelta(minutes=1), "12.81")
    with pytest.raises(ValueError, match="FCI_DAILY_NAV_CONFLICTING_SAME_DATE"):
        market_capture(asset, response, day, day, received_at=received)


def test_exact_close_guard_retries_previous_parser_rejection_once():
    from rc6_fund_nav_history import EXACT_NAV_WINDOW_POLICY
    from rc6_iol_daily_bar import DAILY_BAR_POLICY_VERSION
    from rc6_iol_family_reference import _fund_retry_pending

    read = {"state": "READ_FAILED", "stage": "DAILY_BARS", "reason": "IOL_FUND_DAILY_BARS_UNVERIFIED",
            "requested_valuation_date": AT.date().isoformat(), "attempted_at": AT.isoformat(),
            "normalization_policy": DAILY_BAR_POLICY_VERSION,
            "normalization_diagnostic": {"specific_validation_reason": "FCI_DAILY_NAV_PROVENANCE_INVALID"}}
    sooner = AT + timedelta(minutes=5)
    assert not _fund_retry_pending(read, sooner)
    assert _fund_retry_pending({**read, "nav_window_policy": EXACT_NAV_WINDOW_POLICY}, sooner)
