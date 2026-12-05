import json
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

import rc6_iol_family_reference as reference
from rc6_shadow_runtime import debt_execution as debt
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients


AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)


def quote(symbol, at, bid, ask, *, size=200):
    family = "OBLIGACIONES" if symbol == "YMCJO" else "BONOS"
    return {"symbol": symbol, "asset_type": family, "source": "IOL_REST",
            "market": "BCBA", "term": "T1", "currency": "ARS", "units_per_lot": 100,
            "captured_at": at.isoformat(), "capture_started_at": (at - timedelta(seconds=1)).isoformat(),
            "capture_kind": "DIRECT_IOL_GATEWAY_QUOTE_AND_DEPTH",
            "quote": {"bid": bid, "ask": ask, "bid_size": size, "ask_size": size, "last": ask,
                      "provider_book_at": at.isoformat(), "provider_observed_at": at.isoformat()}}


def live(row, *, at=AT, opened=(), records=()):
    source = {"IOL_FAMILY_REFERENCE": {"fixed_income_shadow_books": {row["symbol"]: row},
                                       "records": list(records)}, "OPEN_FAMILY_CASES": list(opened)}
    return next(item for item in debt.evaluate(source, at) if item["basis"] == debt.OBSERVED
                and item["instrument"] == row["symbol"])


def test_dated_market_cases_have_real_prints_separate_modeled_depth_and_pit():
    before = datetime(2026, 12, 4, 18, 3, tzinfo=timezone.utc)
    assert all(case["basis"] != debt.REPLAY for case in debt.evaluate({}, before))
    weekend = datetime(2026, 12, 5, 18, tzinfo=timezone.utc)
    results = debt.evaluate({}, weekend)
    assert len(json.dumps(results, allow_nan=False)) < 30_000
    history = [case for case in results if case["basis"] == debt.REPLAY]
    assert {case["instrument"] for case in history} == {"AL30", "YMCJO"}
    for case in history:
        assert case["state"] == "CLOSED" and case["evidence"]["entry_authority"] is False
        assert case["source_at"] == case["detail"]["fee_known_at"]
        assert case["detail"]["signal_fee_basis"] == "HISTORICAL_PAPER_SCHEDULE_KNOWN_AT_ENTRY"
        assert datetime.fromisoformat(case["detail"]["schedule_known_at"]) <= datetime.fromisoformat(case["entry_at"])
        assert datetime.fromisoformat(case["entry_at"]) < datetime.fromisoformat(case["exit_at"]) < weekend
        assert case["detail"]["provider_book_at"] is None and "HYPOTHETICAL_NO_DEPTH" in case["detail"]["book_basis"]
        assert case["detail"]["captured_at"] == case["evidence"]["tape_received_at"]
        assert case["detail"]["projected_payment"]["currency"] == "USD" and case["currency"] == "ARS"
        assert [event["kind"] for event in case["events"]] == ["SHADOW_BUY", "SHADOW_SELL"]
        assert Decimal(case["net_pnl"]) == Decimal(case["exit_cash"]) - Decimal(case["entry_cash"]) < 0
        moves = [Decimal(item["hypothetical_net_pnl"]) for item in case["detail"]["scenarios"]]
        assert moves[0] > 0 > moves[1] > moves[2]
    ordinary = [case for case in results if case["basis"] == debt.OBSERVED]
    assert {case["instrument"] for case in ordinary} == {"AL30", "AL35", "AO29", "YMCJO"}
    assert all(case["reason"] == "FI_SHADOW_SESSION_CLOSED" and case["detail"]["projected_payment"]
               and "entry_cash" not in case for case in ordinary)


def test_all_archived_lots_match_one_nominal_simulations_and_reconciled_flows():
    market = debt._market()
    assert set(market["instruments"]) == {"AL30", "AL35", "AO29", "YMCJO"}
    for row in market["instruments"].values():
        one = row["one_nominal_simulation"]
        assert one["nominals"] == 1 and one["payment_currency"] == "USD"
        assert Decimal(row["unit_ars"]) == Decimal(one["amount_invested_ars"])
        assert Decimal(row["unit_ars"]) * row["lot_vn"] == Decimal(row["last_lot_ars"])
        assert Decimal(row["cash_multiplier"]) * row["lot_vn"] == 1
        flows = row["flows_per_nominal"]
        assert len(flows) == row["flow_count"] and flows[-1]["payment_date"] == row["maturity"]
        raw = json.dumps(flows, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
        assert sha256(raw).hexdigest() == row["flow_digest"]
        assert all(len(digest) == 64 for digest in row["source_hashes"].values())


@pytest.mark.parametrize("symbol,price", [("AL30", 84000), ("AL35", 105000), ("AO29", 123000), ("YMCJO", 163000)])
def test_market_entry_exact_vn_and_later_bid_after_costs(symbol, price):
    opening = live(quote(symbol, AT, price - 10, price))
    assert opening["state"] == "OPEN" and opening["basis"] == "OBSERVED_INPUT_MODEL"
    assert opening["detail"]["entry_gross"] == f"{price / 10:.2f}"
    assert opening["detail"]["commission_rate"] == "0.005" and opening["detail"]["rights_rate"] == "0.0001"
    assert Decimal(opening["detail"]["entry_fee"]) == (Decimal(opening["detail"]["entry_gross"]) * Decimal(".0051")).quantize(Decimal(".01"))
    assert Decimal(opening["entry_cash"]) == Decimal(opening["detail"]["entry_gross"]) + Decimal(opening["detail"]["entry_fee"])
    earlier = quote(symbol, AT, price - 10, price)
    pending = live(earlier, at=AT + timedelta(seconds=1), opened=[opening])
    assert pending["state"] == "OPEN" and pending["detail"]["last_hold_reason"] == "FI_SHADOW_WAIT_LATER_BOOK"
    for delta, reason, sign in [(1.04, "FI_SHADOW_TARGET_EXIT", 1), (.97, "FI_SHADOW_STOP_EXIT", -1),
                                (1, "FI_SHADOW_HORIZON_EXIT", -1)]:
        later = AT + timedelta(minutes=35)
        exit_book = quote(symbol, later, int(price * delta) - 5, int(price * delta))
        closed = live(exit_book, at=later, opened=[opening])
        assert closed["state"] == "CLOSED" and closed["reason"] == reason
        assert closed["reference"] == opening["reference"] and closed["entry_at"] == opening["entry_at"]
        assert Decimal(closed["exit_cash"]) - Decimal(closed["entry_cash"]) == Decimal(closed["net_pnl"])
        assert closed["detail"]["exit_commission_rebated_intraday"]
        assert Decimal(closed["detail"]["exit_fee"]) == (Decimal(closed["detail"]["exit_gross"]) * Decimal(".0001")).quantize(Decimal(".01"))
        assert Decimal(closed["net_pnl"]) * sign > 0 and closed["detail"]["coupon_cash_booked"] is False


@pytest.mark.parametrize("mutation,reason", [
    ({"ask": 90000}, "FI_SHADOW_SPREAD_LIMIT"),
    ({"bid": 90000}, "FI_SHADOW_BOOK_CROSSED"),
    ({"bid_size": 3}, "FI_SHADOW_DEPTH_INSUFFICIENT"),
    ({"ask": 845, "bid": 844, "last": 844}, "FI_SHADOW_QUOTE_BASIS_UNVERIFIED"),
    ({"bid": None}, "FI_SHADOW_BOOK_MISSING"),
    ({"provider_book_at": (AT - timedelta(seconds=121)).isoformat()}, "FI_SHADOW_BOOK_STALE"),
    ({"provider_book_at": (AT + timedelta(seconds=1)).isoformat()}, "FI_SHADOW_BOOK_CLOCK_INVALID"),
    ({"provider_observed_at": (AT + timedelta(seconds=1)).isoformat()}, "FI_SHADOW_QUOTE_CLOCK_INVALID"),
])
def test_no_fictitious_open_on_gaps_or_clock_unit_conflict(mutation, reason):
    row = quote("AL30", AT, 84400, 84410)
    row["quote"].update(mutation)
    result = live(row)
    assert result["state"] == "HOLD" and result["reason"] == reason and "net_pnl" not in result


def test_exact_identity_and_natively_unstamped_depth_requires_own_recent_get():
    row = quote("AL30", AT, 84400, 84410)
    row["term"] = "T0"
    assert live(row)["reason"] == "FI_SHADOW_BOOK_MISSING"
    row["term"] = "T1"
    row["quote"]["provider_book_at"] = None
    opened = live(row)
    assert opened["state"] == "OPEN"
    assert opened["detail"]["book_clock_basis"] == "DIRECT_GET_RECEIPT_NATIVE_DEPTH_TIME_UNKNOWN"
    assert opened["detail"]["provider_book_at"] is None
    assert live(row, at=AT + timedelta(minutes=5))["reason"] == "FI_SHADOW_BOOK_STALE"
    row.pop("capture_kind")
    assert live(row)["reason"] == "FI_SHADOW_BOOK_CLOCK_INVALID"
    row["units_per_lot"] = 1
    row["quote"]["provider_book_at"] = AT.isoformat()
    assert live(row)["reason"] == "FI_SHADOW_LOT_MISMATCH"


def test_equal_capture_conflicting_sources_remain_ambiguous():
    row = quote("AL30", AT, 84400, 84410)
    sources = {"IOL_FAMILY_REFERENCE": {"fixed_income_shadow_books": {"AL30": row}},
               "IOL_MCP": {"symbols": [quote("AL30", AT, 84500, 84510)]}}
    result = next(x for x in debt.evaluate(sources, AT) if x["basis"] == debt.OBSERVED and x["instrument"] == "AL30")
    assert result["reason"] == "FI_SHADOW_BOOK_AMBIGUOUS" and "entry_cash" not in result


def test_forward_coupon_at_settlement_and_revised_future_schedule():
    row = quote("AL30", AT, 84400, 84410)
    def schedule(received):
        flow = {"source": "IOL_FIXED_INCOME_ANALYTICS+ONE_NOMINAL_SIMULATION", "entry_authority": False,
                "unit": "CASH_PER_NOMINAL", "payment_currency": "USD",
                **{k: received.isoformat() for k in ("source_at", "analytics_calculated_at",
                                                     "simulation_calculated_at", "received_at")},
                "value": [{"payment_date": "2026-12-10", "currency": "USD", "amount": ".01"},
                          {"payment_date": "2030-07-09", "currency": "USD", "amount": ".08"}]}
        return {"ticker": "AL30", "instrument_type": "BONOS", "market": "BYMA", "currency": "ARS",
                "source": "IOL_COMPLEMENTARY", "transport": "IOL_MCP",
                "settlement": "A-24HS", "fixed_income_analytics": {
                    "provider_flow_status": "RECONCILED_PROVIDER_CALCULATION", "flows": flow}}
    assert live(row, records=[schedule(AT + timedelta(hours=1))])["state"] == "OPEN"
    due = live(row, records=[schedule(AT - timedelta(hours=1))])
    assert due["state"] == "HOLD" and due["reason"] == "FI_SHADOW_DISTRIBUTION_RECEIPT_REQUIRED"


def test_collector_round_trip_via_real_reference_gateway_and_unstamped_depth(tmp_path, tmp_path_factory, monkeypatch):
    key = ("AL30", "BONOS", "BYMA", "ARS", "A-24HS")
    catalog = [dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), key))]
    monkeypatch.setattr(reference, "_catalog", lambda _: catalog)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key, rate=150, collector_slots=20) as (server, client, http, _):
        http.now, http.price = AT, 84490
        http.responses.update(options=[], terms=[])
        http.overrides["depth"] = {"last_updated": None}
        server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[key])
        collector, _ = _scheduled_reference_clients(server, client)
        result = reference.collect(collector, root=tmp_path, db_path="fixture", now=AT)
        assert http.calls.count("quote") == http.calls.count("depth") == 1
        captured = result["fixed_income_shadow_books"]["AL30"]
        assert captured["source"] == "IOL_REST" and captured["quote"]["provider_book_at"] is None
        assert captured["quote"]["bid"] < captured["quote"]["ask"]
        opened = live(captured)
        assert opened["state"] == "OPEN"
        assert opened["detail"]["book_clock_basis"] == "DIRECT_GET_RECEIPT_NATIVE_DEPTH_TIME_UNKNOWN"
        assert result["decision_effect"] == "OBSERVE_ONLY" and result["real_money_authorized"] is False


def new_note_record():
    """Build the normal fixed-income collector contract for a fictional, unlisted-in-release issuer."""
    known = (AT - timedelta(minutes=15)).isoformat()
    issued = "2030-07-09"
    symbol = "QANOTE"
    asset = {"type": "OBLIGACIONES", "symbol": symbol, "term": "T1", "market": "BCBA",
             "currency": "ARS", "units_per_lot": 1000}
    def flow(opening, interest):
        return {"period_number": 1, "date": issued, "opening_balance": opening, "amortization": opening,
                "interest": interest, "cash_flow": opening + interest, "residual_balance": 0}
    analytics = {"calculation_inputs": {"maturity_date": issued}, "calculation_date": known,
                 "cashflow": [flow(1000, 30)]}
    simulation = {"maturity_date": issued, "calculation_date": known, "settlement_date": "2026-12-10",
                  "nominals": 1, "dirty_price_per100": 107, "amount_invested_ars": 1100, "amount_invested": 1.07,
                  "payment_currency": "USD", "total_to_collect": 1.03, "cash_flows": [flow(1, .03)]}
    contract = reference._fixed_contract(symbol, asset, analytics, simulation,
        {"unit_price": 1100, "trade": {"lot_price": {"currency": "ARS", "value": 1100000}}})
    receipt = reference._fixed_flow_reference(analytics, simulation, 1000, received_at=known)
    assert contract and receipt["status"] == "RECONCILED_PROVIDER_CALCULATION"
    return {"ticker": symbol, "instrument_type": "OBLIGACIONES", "market": "BYMA", "currency": "ARS",
            "settlement": "A-24HS", "source": "IOL_COMPLEMENTARY", "transport": "IOL_MCP",
            "observed_at": known, "units_per_lot": 1000, "financial_contract_v17": contract,
            "fixed_income_analytics": {"provider_flow_status": receipt["status"], "maturity_date": issued,
                "simulation_payment_currency": "USD", "flows": {"source": "IOL_FIXED_INCOME_ANALYTICS+ONE_NOMINAL_SIMULATION",
                "source_at": known, "received_at": known, "analytics_calculated_at": known, "simulation_calculated_at": known,
                "payment_currency": "USD", "unit": "CASH_PER_NOMINAL", "value": receipt["flows"], "entry_authority": False}}}


def test_other_issuer_enters_collector_and_settles_only_with_exact_units_and_identity(tmp_path, tmp_path_factory):
    record = new_note_record()
    key = ("QANOTE", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key, rate=150, collector_slots=20) as (server, client, http, _):
        http.now, http.price = AT, 1100000
        server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[key])
        collector, _ = _scheduled_reference_clients(server, client)
        ambiguous = [record, {**record, "currency": "USD"}]
        assert debt.collect_debt_book(collector, ambiguous, {"records": [record]}, {}, AT) == {}
        captured = debt.collect_debt_book(collector, [record], {"records": [record]}, {}, AT)
        assert http.calls.count("quote") == http.calls.count("depth") == 1
        book = captured[key[0]]
        case = live(book, records=[record])
        assert case["state"] == "OPEN" and case["detail"]["lot_vn"] == "1000"
        assert Decimal(case["detail"]["entry_gross"]) == Decimal("11000")
        later = AT + timedelta(minutes=35)
        second = quote(key[0], later, 1120000, 1120200)
        second.update(asset_type="OBLIGACIONES", units_per_lot=1000)
        closed = live(second, at=later, records=[record], opened=[case])
        assert closed["state"] == "CLOSED" and Decimal(closed["net_pnl"]) > 0
        assert closed["reference"] == case["reference"]
    record["financial_contract_v17"].update(minimum_quantity=4, quantity_step=3)
    assert live(book, records=[record])["detail"]["quantity_vn"] == "9"
    assert live(book, records=[record, record])["reason"] == "FI_SHADOW_SCHEDULE_AMBIGUOUS"
    mixed = debt.evaluate({"IOL_FAMILY_REFERENCE": {"records": [record, {**record, "currency": "USD"}]}}, AT)
    assert all(row["state"] == "HOLD" for row in mixed if row["instrument"] == key[0])
    wrong = {**record, "fixed_income_analytics": {**record["fixed_income_analytics"], "simulation_payment_currency": "ARS"}}
    assert live(book, records=[wrong])["reason"] == "FI_SHADOW_FLOW_CURRENCY_UNVERIFIED"
    assert live(book, records=[{**record, "fixed_income_analytics": {}}])["reason"] == "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED"
    record["financial_contract_v17"]["fixed_income_evidence"].pop("iol_unit_price")
    assert live(book, records=[record])["reason"] == "FI_SHADOW_QUOTE_BASIS_UNVERIFIED"
