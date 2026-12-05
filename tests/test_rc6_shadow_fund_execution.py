"""Real dated class/price evidence and deterministic later ticks, entirely offline."""
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_cafci_fci_reference import dated_iol_fund_comparison
from rc6_fund_nav_history import frozen_histories, market_capture, merge_history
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
    cycles = {row["instrument"]: row for row in rows if row["basis"] == fund.REPLAY}
    assert len(cycles) == 18
    assert {s for s, row in cycles.items() if row["currency"] == "USD"} == {"ADCUSAD", "ADCGLOA", "IOLDOLD"}
    assert not any(r["state"] in {"OPEN", "CLOSED"} for r in fund.evaluate({}, cutoff - timedelta(microseconds=1)))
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
    assert len([r for r in rows if r["reason"] == "FCI_EXACT_NAV_CLASS_UNVERIFIED"]) == 3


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
    assert view(symbol, at)["reason"] == "FCI_SHADOW_FRESH_NAV_REQUIRED"
    assert view(symbol, noon("2026-12-05"))["reason"] == "FCI_SHADOW_SUBSCRIPTION_WINDOW_CLOSED"
    old = native_history(symbol, "2026-12-09", [("2026-12-03", "19.845463")])
    assert view(symbol, at, {symbol: old})["reason"] == "FCI_SHADOW_FRESH_NAV_REQUIRED"
    good = native_history(symbol, "2026-12-09", [("2026-12-04", "19.856572")])
    assert view(symbol, at, {symbol: dict(good, source="PPI_AUTHENTICATED")})["state"] == "HOLD"
    assert view(symbol, at - timedelta(seconds=1), {symbol: good})["state"] == "HOLD"
    repeat = native_history(symbol, "2026-12-10", [("2026-12-04", "19.856572")], good)
    assert repeat["marks"] == good["marks"] and len(repeat["marks"]) == 1
    changed = native_history(symbol, "2026-12-09", [("2026-12-04", "19.86")], good)
    held = view(symbol, at, {symbol: changed})
    assert held["reason"] == "FCI_SHADOW_NAV_REVISION_REVIEW" and held["nav_conflict_dates"] == ["2026-12-04"]
    assert held["valuation_date"] == "2026-12-03"
    with pytest.raises(ValueError, match="DUPLICATE_OR_INVALID"):
        native_history(symbol, "2026-12-09", [("2026-12-04", "19.85"), ("2026-12-04", "19.85")])


def test_scheduled_fund_daily_history_requires_same_gateway_asset_and_window(iol_gateway):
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
    with pytest.raises(IOLRestError, match="CLASS_UNVERIFIED"):
        collector.call("get_fci_daily_closes", {**args, "symbol": "PRCPPEB"})
    transport.now = noon("2026-12-12")
    with pytest.raises(IOLRestError, match="WINDOW_CLOSED"):
        collector.call("get_fci_asset_info", args)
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
