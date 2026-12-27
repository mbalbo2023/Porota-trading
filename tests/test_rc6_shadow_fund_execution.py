"""Real dated class/price evidence and deterministic later ticks, entirely offline."""
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_cafci_fci_reference import dated_iol_fund_comparison
from rc6_fund_nav_history import ARCHIVE_KNOWN_AT, frozen_histories, market_capture, merge_history
from rc6_fund_paper_reconciler import reconcile_shadow_fund_cash
from rc6_shadow_runtime import fund_execution as fund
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


def view(symbol, at, histories=None, pending=(), realized="0.00"):
    rows = fund.evaluate({"IOL_FAMILY_REFERENCE": {"fci_nav_histories": histories or {}},
                          "OPEN_FAMILY_CASES": pending, "FCI_FORWARD_REALIZED_ARS": realized}, at)
    return next(row for row in rows if row["instrument"] == symbol and row["basis"] == fund.FORWARD)


def test_named_five_day_archive_and_all_exact_classes_use_original_currency_and_receipt_clocks():
    cutoff = datetime.fromisoformat("2026-12-05T14:04:48.082753+00:00")
    rows = fund.evaluate({}, cutoff)
    cycles = {row["instrument"]: row for row in rows if row["basis"] == fund.REPLAY and row["valuation_basis"] == fund.ENRICHED}
    assert len(cycles) == 18
    assert {s for s, row in cycles.items() if row["currency"] == "USD"} == {"ADCUSAD", "ADCGLOA", "IOLDOLD"}
    native_at = datetime.fromisoformat(ARCHIVE_KNOWN_AT)
    assert not any(r["state"] in {"OPEN", "CLOSED"} for r in fund.evaluate({}, native_at - timedelta(microseconds=1)))
    for earlier in (native_at, cutoff - timedelta(microseconds=1)):
        native = [r for r in fund.evaluate({}, earlier) if r["basis"] == fund.REPLAY]
        assert len(native) == 18 and all(r["valuation_basis"] == fund.NATIVE and r["cafci_class_id"] is None for r in native)
        assert all(r["source_at"] == ARCHIVE_KNOWN_AT for r in native)
    for row in cycles.values():
        assert row["state"] == "CLOSED" and row["capital_scope"] == "ISOLATED_PER_CLASS_SCENARIO"
        assert row["entry_cash"] == ("100.00" if row["currency"] == "USD" else "1000.00")
        assert Decimal(row["net_pnl"]) == Decimal(row["exit_cash"]) - Decimal(row["entry_cash"])
        assert sum(Decimal(e["cash_delta"]) for e in row["events"]) == Decimal(row["net_pnl"])
        assert all(e["currency"] == row["currency"] for e in row["events"])
        assert row["entry_nav_known_at"] != row["source_at"] == cutoff.isoformat()
        assert row["provenance"]["account_receipt"] is row["entry_authority"] is False
        assert row["point_in_time_strategy_performance"] is False
    cycle = cycles["IOLCAMA"]
    assert (cycle["cafci_class_id"], cycle["entry_nav"], cycle["exit_nav"], cycle["units"], cycle["cash_available_date"],
            cycle["net_pnl"]) == (3697, "12.759588", "12.759713", "78.3724364", "2026-12-03", "0.01")
    assert cycles["PRTAVAB"]["net_pnl"] == "-20.80" and cycles["ADCGLOA"]["net_pnl"] == "-0.06"
    assert {s for s, r in cycles.items() if r["cash_strategy_eligible"]} == {"PRCPPEB", "ADRDOLA"}
    empty = [r for r in rows if r["reason"] == "FCI_IOL_DAILY_SERIES_EMPTY"]
    assert {r["instrument"] for r in empty} == {"BAVBALDA", "BAVPESA", "GESESTRA"}
    assert all(r["daily_bars_observed"] == 0 and r["cafci_class_id"] is None for r in empty)


def test_dated_iol_redemption_applies_to_next_decision_in_the_symbol_currency():
    comparison = dated_iol_fund_comparison()
    after = noon("2026-12-09")
    panel = fund._iol_redemption_panel()
    assert set(panel["funds"]) == {k for k, v in comparison["funds"].items() if v.get("status") == "UNIQUE_NAV_MATCH"}
    for symbol, days in (("PRCPPEB", 0), ("IOLCAMA", 1), ("ADCGLOA", 2)):
        terms = fund._public_terms(symbol, comparison["funds"][symbol], comparison, after)
        row = fund._channel_terms(terms, after)
        assert row["settlement_days"] == row["channel_settlement_days"] == days
        assert row["class_settlement_days"] == terms["settlement_days"]
        assert row["provenance"]["redemption_terms_known_at"] == panel["known_at"]
        assert fund._channel_terms(terms, noon("2026-12-05")) == terms
        other = dict(terms, currency="USD" if terms["currency"] == "ARS" else "ARS")
        assert fund._channel_terms(other, after) == other
    decisions = fund.evaluate({"FCI_FORWARD_REALIZED_ARS": "0.00"}, after)
    by_basis = {r["basis"]: r for r in decisions if r["instrument"] == "IOLCAMA"}
    assert by_basis[fund.FORWARD]["channel_settlement_days"] == 1
    assert by_basis[fund.REPLAY]["settlement_days"] == 2
    assert "channel_settlement_days" not in by_basis[fund.REPLAY]


def test_unmatured_replay_and_no_invented_freshness(monkeypatch):
    symbol = "IOLCAMA"
    history = frozen_histories()[symbol]
    monkeypatch.setattr(fund, "frozen_histories", lambda: {symbol: {d: history[d] for d in ("2026-12-03", "2026-12-04")}})
    comparison = dated_iol_fund_comparison()
    at = noon("2026-12-05")
    terms = fund._public_terms(symbol, comparison["funds"][symbol], comparison, at)
    result = fund._retrospective(terms, comparison, at)
    assert result["state"] == "OPEN" and result["cash_available_date"] == "2026-12-10"
    assert "net_pnl" not in result and "exit_cash" not in result and result["redemption_cash"] == "1003.57"
    assert result["events"][-1]["cash_delta"] == "0.00"


@pytest.mark.parametrize(("amount", "entry", "exit_price"), [
    ("1000.00", "12.769453", "12.815083"), ("2307.19", "12.815083", "12.769453"),
    ("1509.56", "137.192837", "137.192837"), ("1000.00", "174000", "175000")])
def test_variable_amount_quantities_cash_and_fee_conservation(amount, entry, exit_price):
    result = reconcile_shadow_fund_cash(amount, entry, exit_price, subscription_fee_pct="0.25", redemption_fee_pct="0.1")
    units = Decimal(result["units"])
    assert units.as_tuple().exponent == -7
    assert Decimal(result["allocated_cash"]) + Decimal(result["unallocated_cash"]) + Decimal(result["subscription_fee"]) == Decimal(amount)
    assert Decimal(result["exit_cash"]) - Decimal(amount) == Decimal(result["net_pnl"])
    assert abs(Decimal(result["allocation_rounding_cash"])) <= Decimal(".005")
    assert Decimal(result["unallocated_cash"]) >= 0
    with pytest.raises(ValueError, match="WHOLE_CENTS"):
        reconcile_shadow_fund_cash("999.991", entry)


def test_forward_one_sleeve_reserves_cash_and_only_uses_later_session_valuations():
    first = noon("2026-12-09")
    history = {s: native_history(s, "2026-12-09", [("2026-12-04", frozen_histories()[s]["2026-12-04"]["nav"])])
               for s in ("ADRDOLA", "PRCPPEB")}
    opened = view("PRCPPEB", first, history)
    assert opened["state"] == "OPEN" and opened["reason"] == "FCI_SHADOW_SUBSCRIPTION_NAV_PENDING"
    assert "units" not in opened and "entry_nav" not in opened and opened["entry_cash"] == "1000.00"
    assert view("ADRDOLA", first, history)["reason"] == "FCI_SHADOW_CASH_ALREADY_RESERVED"
    assert view("PRCPPEB", first, history, [opened]) == opened
    assert view("PRCPPEB", first + timedelta(minutes=5), {}, [opened])["state"] == "OPEN"
    history["PRCPPEB"] = native_history("PRCPPEB", "2026-12-10", [("2026-12-09", "173.70")], history["PRCPPEB"])
    waiting = view("PRCPPEB", noon("2026-12-10"), history, [opened])
    assert waiting["reference"] == opened["reference"] and waiting["entry_at"] == opened["entry_at"]
    assert waiting["entry_nav"] == "173.70" and waiting["exit_valuation_date"] == "2026-12-10"
    assert waiting["state"] == "OPEN" and waiting["reason"] == "FCI_SHADOW_REDEMPTION_NAV_PENDING"
    assert "exit_cash" not in waiting and [e["cash_delta"] for e in waiting["events"]] == ["-1000.00", "0.00", "0.00"]
    history["PRCPPEB"] = native_history("PRCPPEB", "2026-12-11", [("2026-12-10", "172.22")], history["PRCPPEB"])
    closed = view("PRCPPEB", noon("2026-12-11"), history, [waiting])
    assert closed["state"] == "CLOSED" and closed["cash_available_date"] == "2026-12-10"
    assert closed["net_pnl"] == "-8.52" and closed["exit_at"] == noon("2026-12-11").isoformat()
    assert closed["exit_nav_known_at"] == closed["exit_at"]
    after_loss = view("PRCPPEB", noon("2026-12-11"), history, realized=closed["net_pnl"])
    assert after_loss["entry_cash"] == "991.48" and after_loss["cash_available_before"] == "1991.48"
    assert after_loss["cash_available_after_entry"] == "1000.00"
    assert view("PRCPPEB", noon("2026-12-11"), history, realized=None)["reason"] == "FCI_SHADOW_CASH_BALANCE_UNVERIFIED"
    assert view("PRCPPEB", noon("2026-12-11"), history, realized="-1000.00")["reason"] == "FCI_SHADOW_CASH_BUFFER_LIMIT"


def test_unknown_stale_future_duplicate_revision_and_wrong_source_block_new_cash():
    symbol = "ADRDOLA"
    at = noon("2026-12-09")
    assert view(symbol, noon("2026-12-10"))["reason"] == "FCI_SHADOW_FRESH_NAV_REQUIRED"
    assert view(symbol, noon("2026-12-05"))["reason"] == "FCI_SHADOW_SUBSCRIPTION_WINDOW_CLOSED"
    old = native_history(symbol, "2026-12-09", [("2026-12-03", "19.845463")])
    assert view(symbol, noon("2026-12-10"), {symbol: old})["reason"] == "FCI_SHADOW_FRESH_NAV_REQUIRED"
    good = native_history(symbol, "2026-12-09", [("2026-12-04", "19.856572")])
    assert view(symbol, at, {symbol: dict(good, source="PPI_AUTHENTICATED")})["state"] == "HOLD"
    assert view(symbol, at - timedelta(seconds=1), {symbol: good})["state"] == "HOLD"
    repeat = native_history(symbol, "2026-12-10", [("2026-12-04", "19.856572")], good)
    assert repeat["marks"] == good["marks"] and len(repeat["marks"]) == 1
    changed = native_history(symbol, "2026-12-09", [("2026-12-04", "19.86")], good)
    held = view(symbol, at, {symbol: changed})
    assert held["reason"] == "FCI_SHADOW_NAV_REVISION_REVIEW" and held["nav_conflict_dates"] == ["2026-12-04"]
    assert held["valuation_date"] == "2026-12-03"
    equivalent = native_history(symbol, "2026-12-09", [("2026-12-04", "19.85"), ("2026-12-04", "19.85")])
    assert equivalent["marks"]["2026-12-04"]["equivalent_source_rows"] == 2
    assert equivalent["last_read_bar_count"] == 1
    with pytest.raises(ValueError, match="CONFLICTING_SAME_DATE"):
        native_history(symbol, "2026-12-09", [("2026-12-04", "19.85"), ("2026-12-04", "19.86")])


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
    fresh = view(args["symbol"], later, updated["fci_nav_histories"])
    assert fresh["state"] == "OPEN" and fresh["source_at"] == at.isoformat()
    updated["fci_nav_histories"][args["symbol"]]["last_read_at"] = "invalid"
    path.write_text(json.dumps(updated))
    partial = collect(collector, root=tmp_path, db_path=str(tmp_path/"absent.db"), now=later)
    assert partial["section_states"]["fci:PRCPPEB"] == "REST_ASSET_REFERENCE_ONLY"
    assert any(error.startswith("fci_nav:PRCPPEB:") for error in partial["errors"])
    assert view(args["symbol"], later, partial["fci_nav_histories"])["state"] == "HOLD"


def test_worker_journal_restarts_and_preserves_fci_cash_across_losing_cycles(tmp_path):
    from rc6_shadow_runtime.family_execution import run
    from rc6_shadow_runtime.persistence import EvidenceFiles
    symbol = "PRCPPEB"
    def tick(at, history):
        with EvidenceFiles(tmp_path) as files:
            report = run(files, {"IOL_FAMILY_REFERENCE": {"fci_nav_histories": {symbol: history}}},
                         at, dataset="fund", evaluators=[(("FCI",), fund.evaluate)])
        return next(row for row in report["rows"] if row["instrument"] == symbol and row["basis"] == fund.FORWARD)

    first = native_history(symbol, "2026-12-09", [("2026-12-04", "173.709006")])
    opened = tick(noon("2026-12-09"), first)
    assert opened["state"] == "OPEN" and opened["entry_cash"] == "1000.00"
    assert tick(noon("2026-12-09"), first) == opened
    second = native_history(symbol, "2026-12-10", [("2026-12-09", "173.70")], first)
    redeem = tick(noon("2026-12-10"), second)
    assert redeem["reference"] == opened["reference"] and redeem["reason"] == "FCI_SHADOW_REDEMPTION_NAV_PENDING"
    final = native_history(symbol, "2026-12-11", [("2026-12-10", "172.22")], second)
    closed = tick(noon("2026-12-11"), final)
    assert closed["state"] == "CLOSED" and closed["net_pnl"] == "-8.52"
    next_open = tick(noon("2026-12-11") + timedelta(minutes=1), final)
    assert next_open["reference"] != closed["reference"] and next_open["entry_cash"] == "991.48"
    assert next_open["cash_available_after_entry"] == "1000.00"


def test_conditional_class_scenarios_keep_separate_ids_and_settle_after_holidays():
    def cases(at):
        return {r["instrument"]: r for r in fund.evaluate({}, at) if r.get("valuation_basis") == fund.CONDITIONAL}
    sat = cases(noon("2026-12-05"))
    assert len(sat) == 12
    assert {key for key, r in sat.items() if r["state"] == "HOLD"} == {"CAFCI5783", "CAFCI5785"}
    valid = [v for v in sat.values() if v["state"] == "OPEN"]
    assert len(valid) == 10 and all(v["cash_available_date"] == "2026-12-09" for v in valid)
    assert all(v["broker_symbol_binding"] == "NO_VERIFICADO" and "broker_symbol" not in v for v in valid)
    assert all("exit_cash" not in v and sum(Decimal(e["cash_delta"]) for e in v["events"]) == -Decimal(v["entry_cash"]) for v in valid)
    assert {v["instrument"] for v in valid if v["outstanding_units_reported"] == "0"} == {"CAFCI5779","CAFCI5781","CAFCI5784"}
    assert sat["CAFCI5780"]["broker_symbol_context"] == "BAVBALDA"
    assert sat["CAFCI5780"]["entry_nav"] == "1.083822" and sat["CAFCI5780"]["exit_nav"] == "1.083855"
    before = cases(datetime.fromisoformat("2026-12-09T16:59:59-03:00"))
    closing = cases(datetime.fromisoformat("2026-12-09T17:00:00-03:00"))
    assert before["CAFCI5777"]["state"] == "OPEN" and closing["CAFCI5777"]["state"] == "CLOSED"
    assert Decimal(closing["CAFCI5777"]["net_pnl"]) == Decimal(closing["CAFCI5777"]["exit_cash"]) - 1000


def test_published_daily_nav_crosses_weekend_and_two_holidays_without_same_day_request():
    wed = noon("2026-12-09")
    src = {"FCI_FORWARD_REALIZED_ARS": "0.00"}
    def selected(at):
        return next(r for r in fund.evaluate(src, at) if r["instrument"] == "PRCPPEB" and r["basis"] == fund.FORWARD)
    for closed_day in ("2026-12-05", "2026-12-07", "2026-12-08"):
        assert selected(noon(closed_day))["reason"] == "FCI_SHADOW_SUBSCRIPTION_WINDOW_CLOSED"
    available = selected(wed)
    assert available["state"] == "OPEN" and available["expected_valuation_date"] == available["valuation_date"] == "2026-12-04"
    assert datetime.fromisoformat(available["last_iol_read_at"]).date().isoformat() == "2026-12-05"
    assert selected(noon("2026-12-10"))["reason"] == "FCI_SHADOW_FRESH_NAV_REQUIRED"
    assert selected(datetime.fromisoformat("2026-12-09T15:00:00-03:00"))["state"] == "HOLD"


def test_native_symbol_daily_scenario_survives_optional_class_outage_and_restarts(tmp_path, monkeypatch):
    from rc6_shadow_runtime.family_execution import run
    from rc6_shadow_runtime.persistence import EvidenceFiles
    symbol = "BAVBALDA"
    history = native_history(symbol, "2026-12-05", [("2026-12-03","1.08"),("2026-12-04","1.09")])
    assert history["cafci_class_id"] is None
    def missing():
        raise OSError("optional class document absent")
    monkeypatch.setattr(fund, "dated_iol_fund_comparison", missing)
    monkeypatch.setattr(fund, "_candidate_document", missing)
    def tick(at, data):
        with EvidenceFiles(tmp_path) as files:
            cut = run(files, {"IOL_FAMILY_REFERENCE": {"fci_nav_histories": {symbol: data} if data else {}}},
                      at, dataset="native-fci", evaluators=[(("FCI",), fund.evaluate)])
        return [r for r in cut["rows"] if r["instrument"] == symbol]
    wed = noon("2026-12-09")
    initial = tick(wed, history)
    replay = next(r for r in initial if r["basis"] == fund.REPLAY)
    assert replay["valuation_basis"] == fund.NATIVE and replay["currency"] == "USD"
    assert replay["entry_nav"] == "1.08" and replay["exit_nav"] == "1.09"
    opened = next(r for r in initial if r["basis"] == fund.NATIVE_FORWARD)
    assert opened["state"] == "OPEN" and opened["entry_cash"] == "100.00" and opened["cafci_class_id"] is None
    assert opened["expected_valuation_date"] == "2026-12-04" and opened["broker_symbol_binding"] == "NO_VERIFICADO"
    history = native_history(symbol, "2026-12-10", [("2026-12-09","1.10")], history)
    waiting = next(r for r in tick(noon("2026-12-10"), history) if r["basis"] == fund.NATIVE_FORWARD)
    assert waiting["reference"] == opened["reference"] and waiting["entry_nav"] == "1.10"
    history = native_history(symbol, "2026-12-11", [("2026-12-10","1.07")], history)
    marked = next(r for r in tick(noon("2026-12-11"), history) if r["basis"] == fund.NATIVE_FORWARD)
    assert marked["state"] == "OPEN" and "exit_cash" not in marked
    closed = next(r for r in tick(datetime.fromisoformat("2026-12-11T17:00:00-03:00"), None) if r["basis"] == fund.NATIVE_FORWARD)
    assert closed["state"] == "CLOSED" and closed["net_pnl"] == "-2.73"
    assert all(e["currency"] == "USD" for e in closed["events"]) and closed["account_terms"] == "NO_VERIFICADO"


def test_intraday_quote_or_failed_read_cannot_substitute_for_daily_nav_or_disappear_other_classes():
    symbol = "BAVPESA"
    at = noon("2026-12-09")
    read = {"symbol": symbol, "market": "BCBA", "attempted_at": at.isoformat(), "stage": "DAILY_BARS",
            "state": "HISTORY_NOT_FOUND", "reason": "IOL_FUND_HISTORY_ENDPOINT_NOT_FOUND"}
    quote = {"symbol": symbol, "market": "BCBA", "currency": "ARS", "price": "123.45", "observed_at": at.isoformat()}
    def run(receipt):
        return fund.evaluate({"IOL_MCP": {"quotes": [quote]}, "IOL_FAMILY_REFERENCE": {
            "fci_nav_reads": {symbol: receipt}}}, at)
    rows = run(read)
    held = next(r for r in rows if r["instrument"] == symbol)
    assert held["state"] == "HOLD" and held["reason"] == "FCI_IOL_DAILY_ENDPOINT_NOT_FOUND"
    assert held["daily_bars_observed"] == 0 and "observed_nav" not in held and "entry_cash" not in held
    assert [r for r in rows if r["instrument"] == "CAFCI5777"][0]["state"] == "OPEN"
    assert len([r for r in rows if r.get("valuation_basis") == fund.ENRICHED and r["state"] == "CLOSED"]) == 18
    for malformed in [dict(read, attempted_at=(at+timedelta(seconds=1)).isoformat()), dict(read, symbol="GESESTRA"),
                      dict(read, attempted_at="bad")]:
        current = next(r for r in run(malformed) if r["instrument"] == symbol)
        assert current["reason"] == "FCI_IOL_DAILY_SERIES_EMPTY" and "last_iol_attempt_at" not in current


def test_changed_native_description_or_currency_cannot_inherit_frozen_class_fee_and_allocation():
    at = noon("2026-12-09")
    symbol = "PRCPPEB"
    asset = {"asset": symbol, "market": "BCBA", "transport": "IOL_REST", "currency": "ARS",
             "observed_at": at.isoformat(), "description": "Changed fund identity"}
    rows = fund.evaluate({"IOL_FAMILY_REFERENCE": {"fci_asset_references": {symbol: asset}},
                          "FCI_FORWARD_REALIZED_ARS": "0.00"}, at)
    current = next(r for r in rows if r["instrument"] == symbol and r["basis"] == fund.NATIVE_FORWARD)
    assert current["state"] == "HOLD" and current["cafci_class_id"] is None and current["daily_bars_observed"] == 0
    assert not any(r["instrument"] == symbol and r["basis"] == fund.FORWARD and r["state"] == "OPEN" for r in rows)
    assert any(r["instrument"] == "ADRDOLA" and r["basis"] == fund.FORWARD and r["state"] == "OPEN" for r in rows)


def test_unlisted_but_exact_native_fund_does_not_require_a_guess_about_its_class_or_name():
    at = noon("2026-12-05")
    symbol = "TESTFCI"
    asset = {"symbol": symbol, "market": "BCBA", "type": "FCI", "currency": "USD_CCL", "description": ""}
    end = at.date() - timedelta(days=1)
    bars = [bar("2026-12-03", "1.01"), bar("2026-12-04", "1.02")]
    history = market_capture(asset, {"symbol": symbol, "market": "BCBA", "bars": bars, "total_bars": 2},
                             end-timedelta(days=6), end, received_at=at)
    rows = fund.evaluate({"IOL_FAMILY_REFERENCE": {"fci_nav_histories": {symbol: history}}}, noon("2026-12-09"))
    forward = next(r for r in rows if r["instrument"] == symbol and r["basis"] == fund.NATIVE_FORWARD)
    assert forward["state"] == "OPEN" and forward["entry_cash"] == "100.00" and forward["currency"] == "USD_CCL"
    assert forward["valuation_basis"] == fund.NATIVE and forward["broker_symbol_binding"] == "NO_VERIFICADO"
    assert forward["expected_valuation_date"] == forward["valuation_date"] == "2026-12-04"


def test_negative_master_for_unlisted_symbol_is_visible_without_inventing_native_identity():
    symbol, at = "TEST404", noon("2026-12-09")
    receipt = {"symbol": symbol, "market": "BCBA", "attempted_at": at.isoformat(), "stage": "ASSET_INFO",
               "state": "SYMBOL_NOT_FOUND", "reason": "IOL_FUND_SYMBOL_NOT_FOUND", "requested_currency": "USD"}
    def rows(stamp):
        return [r for r in fund.evaluate({"IOL_FAMILY_REFERENCE": {"fci_nav_reads": {symbol: receipt}}}, stamp)
                if r["instrument"] == symbol]
    held, = rows(at)
    assert not rows(at - timedelta(microseconds=1))
    assert held["state"] == "HOLD" and held["reason"] == "FCI_IOL_SYMBOL_NOT_FOUND"
    assert held["currency"] == "USD" and held["currency_basis"] == "LOOKUP_REQUEST_ONLY"
    assert held["last_iol_attempt_at"] == at.isoformat() and held["daily_bars_observed"] == 0
    assert held["requested_symbol"] == symbol and "broker_symbol" not in held and "entry_cash" not in held


@pytest.mark.parametrize(("symbol", "basis", "price"), [("PRCPPEB",fund.FORWARD,"173.709006"),
                                                      ("BAVBALDA",fund.NATIVE_FORWARD,"1.09")])
def test_later_identity_conflict_preserves_daily_mark_and_stops_new_reservation(symbol, basis, price):
    at = noon("2026-12-09")
    prior = native_history(symbol, "2026-12-05", [("2026-12-04", price)])
    receipt = {"symbol": symbol, "market": "BCBA", "attempted_at": at.isoformat(), "stage": "DAILY_BARS",
               "state": "READ_FAILED", "reason": "IOL_FUND_DAILY_ASSET_IDENTITY_MISMATCH"}
    def assessment(data, read=receipt):
        rows = fund.evaluate({"FCI_FORWARD_REALIZED_ARS": "0.00", "IOL_FAMILY_REFERENCE": {
            "fci_nav_reads": {symbol: read}, "fci_nav_histories": {symbol: data}}}, at)
        return next(r for r in rows if r["instrument"] == symbol and r["basis"] == basis)
    held = assessment(prior)
    assert held["reason"] == "FCI_IOL_DAILY_IDENTITY_CONFLICT" and held["state"] == "HOLD"
    assert held["observed_nav"] == price and held["valuation_date"] == "2026-12-04" and "entry_cash" not in held
    assert assessment(prior, dict(receipt, reason="BACKEND_UNAVAILABLE"))["state"] == "OPEN"
    refreshed = native_history(symbol, "2026-12-09", [("2026-12-04", price)], prior)
    assert assessment(refreshed, dict(receipt, attempted_at=(at - timedelta(seconds=1)).isoformat()))["state"] == "OPEN"


def test_iol_only_archive_remains_usable_when_class_file_is_unavailable(monkeypatch):
    def missing():
        raise OSError("optional class document absent")
    monkeypatch.setattr(fund, "dated_iol_fund_comparison", missing)
    at = noon("2026-12-09")
    rows = fund.evaluate({}, at)
    decisions = {r["instrument"]:r for r in rows if r["basis"] == fund.NATIVE_FORWARD}
    assert len(decisions) == 21
    assert {s for s, r in decisions.items() if r["reason"] == "FCI_IOL_DAILY_SERIES_EMPTY"} == {"BAVBALDA","BAVPESA","GESESTRA"}
    assert sum(row["state"] == "OPEN" for row in decisions.values()) == 18
    assert all(r["cafci_class_id"] is None for r in decisions.values())
    assert not any(r["basis"] == fund.FORWARD and r["state"] == "OPEN" for r in rows)
    observed = decisions["PRCPPEB"]
    assert observed["daily_bars_observed"] == 5 and observed["valuation_date"] == observed["expected_valuation_date"] == "2026-12-04"
    assert observed["last_iol_read_at"] == observed["observed_nav_known_at"] == ARCHIVE_KNOWN_AT
