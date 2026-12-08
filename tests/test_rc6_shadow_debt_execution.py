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
    letters = [case for case in results if case["family"] == "LETRAS"]
    assert {case["instrument"] for case in letters} == {"D15E7", "D29E7"}
    assert all(case["reason"] == "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED" for case in letters)
    ordinary = [case for case in results if case["basis"] == debt.OBSERVED and case["family"] != "LETRAS"]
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


def test_249_receipts_prove_twenty_schedules_and_explain_every_other_case_after_capture():
    evidence = debt._coverage()
    assert len(evidence) == 31
    fields = ("ticker", "instrument_type", "market", "currency", "settlement")
    catalogue = [dict(zip(fields, key)) for key in evidence]
    sources = {"IOL_FAMILY_REFERENCE": {"records": catalogue, "source": "IOL_REST"}}
    def results(at):
        return {case["instrument"]: case for case in debt.evaluate(sources, at)
                if case["basis"] == debt.OBSERVED}
    saturday = results(datetime(2026, 12, 5, 23, tzinfo=timezone.utc))
    friday = results(datetime(2026, 12, 4, 19, tzinfo=timezone.utc))
    venues = {"USD": set(), "USD_MEP": set(), "USD_CCL": set()}
    scenarios = set()
    for key, receipt in evidence.items():
        symbol = key[0]
        assert friday[symbol]["reason"] == "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED"
        assert friday[symbol]["detail"]["projected_payment"] is None
        assert all(r["received_by"] <= receipt["known_at"] and len(r["sha256"]) == 64 for r in receipt["requests"])
        case = saturday[symbol]
        assert case["state"] == "HOLD" and "entry_cash" not in case and not case["events"]
        if "record" in receipt:
            assert case["reason"] == "FI_SHADOW_SESSION_CLOSED"
            flows = receipt["record"]["fixed_income_analytics"]["flows"]
            assert flows["value"][-1]["payment_date"] == receipt["record"]["fixed_income_analytics"]["maturity_date"][:10]
            assert case["detail"]["projected_payment"]["currency"] == flows["payment_currency"]
            venues[flows["payment_currency"]].add(symbol)
        else:
            assert case["reason"] == receipt["reason"] and case["detail"]["projected_payment"] is None
            assert case["evidence"]["schedule_checked_at"] == receipt["known_at"]
            if case["detail"].get("scenarios"):
                scenarios.add(symbol)
                assert case["detail"]["scenario_trade_at"].startswith("2026-12-04")
                assert case["detail"]["scenario_quantity_vn"] == "1"
                assert "net_pnl" not in case and case["detail"]["coupon_cash_booked"] is False
    assert {venue: len(symbols) for venue, symbols in venues.items()} == {"USD": 6, "USD_MEP": 12, "USD_CCL": 2}
    assert venues["USD_CCL"] == {"CAC5O", "CLI1O"}
    assert scenarios == {"BDC36", "DICP", "CACDO", "CP36O", "CP37O"}
    assert saturday["CP36O"]["reason"] == "FI_SHADOW_IOL_FINAL_PAYMENT_MATURITY_MISMATCH"
    assert saturday["DICP"]["reason"] == "FI_SHADOW_IOL_PRINCIPAL_RESIDUAL_MISMATCH"
    assert saturday["CS51O"]["detail"]["model_tir_at_reference"] is None
    assert saturday["CS51O"]["detail"]["tir_currency"] is None
    assert saturday["DEC2O"]["detail"]["analytics_symbol"] == "DEC2D"
    assert saturday["DEC2O"]["detail"]["simulation_symbol"] == "DEC2O"


@pytest.mark.parametrize(("symbol","currency"), [("CAC5O","USD_CCL"), ("CS51O","USD_MEP"), ("BPOA7","USD")])
def test_dated_terms_use_exact_fresh_books_for_new_shadow_entry_and_exit(symbol, currency):
    key, receipt = next((k, r) for k, r in debt._coverage().items() if k[0] == symbol)
    record = receipt["record"]
    anchor = int(record["financial_contract_v17"]["fixed_income_evidence"]["iol_lot_price"])
    entry_book = {**quote(symbol, AT, anchor - 5, anchor), "asset_type": key[1]}
    entry = live(entry_book)
    assert entry["state"] == "OPEN"
    assert entry["detail"]["projected_payment"]["currency"] == currency
    assert entry["currency"] == entry["events"][0]["currency"] == "ARS"
    later = AT + timedelta(minutes=35)
    assert live(entry_book, at=later)["reason"] == "FI_SHADOW_BOOK_STALE"
    sale = {**quote(symbol, later, anchor + 3000, anchor + 3005), "asset_type": key[1]}
    closed = live(sale, at=later, opened=[entry])
    assert closed["state"] == "CLOSED" and Decimal(closed["net_pnl"]) > 0
    assert closed["detail"]["coupon_cash_booked"] is False and closed["events"][1]["currency"] == "ARS"
    assert closed["evidence"]["entry_authority"] is False


def test_new_schedules_are_visible_to_rest_only_for_an_unambiguous_catalogue(tmp_path, tmp_path_factory):
    key = ("CAC5O", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
    record = dict(zip(("ticker","instrument_type","market","currency","settlement"), key))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key, rate=150, collector_slots=20) as (server, client, http, _):
        http.now, http.price = AT, 88590
        server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[key])
        collector, _ = _scheduled_reference_clients(server, client)
        assert debt.collect_debt_book(collector, [record, {**record, "currency":"USD"}], {}, {}, AT) == {}
        captured = debt.collect_debt_book(collector, [record], {}, {}, AT)
        assert http.calls.count("quote") == http.calls.count("depth") == 1
        assert live(captured["CAC5O"])["state"] == "OPEN"


def test_inconsistent_dollar_series_or_payment_venue_cannot_supply_a_schedule():
    key = ("CS51O", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
    witness = debt._coverage()[key]
    r = witness["record"]
    identity = dict(zip(("ticker","instrument_type","market","currency","settlement"), key))
    linked = witness["related_identity"]
    asset = {**linked, "symbol": key[0], "currency": "ARS"}
    mismatch = {**linked, "related_symbols": {**linked["related_symbols"], "ars": "OTHER"}}
    with pytest.raises(ValueError, match="FIXED_RELATED_SERIES_UNVERIFIED"):
        reference.fixed_reference_row(identity, asset, {"ticker":"CS51D"}, {"ticker":"CS51D"}, {},
            observed_at=witness["known_at"], received_at=witness["known_at"], related_asset=mismatch)
    with pytest.raises(ValueError, match="FIXED_QUOTE_CURRENCY_MISMATCH"):
        reference.fixed_reference_row(identity, asset, {"ticker":"CS51D"}, {"ticker":"CS51D"},
            {"trade":{"lot_price":{"currency":"USD"}}}, observed_at=witness["known_at"],
            received_at=witness["known_at"], related_asset=linked)
    financial = r["fixed_income_analytics"]
    assert financial["dirty_price"] is None and financial["technical_value"] is None
    wrong = {**r, "fixed_income_analytics": {**financial, "provider_payment_currency":"CCL"}}
    with pytest.raises(ValueError, match="FI_SHADOW_FLOW_CURRENCY_UNVERIFIED"):
        debt._schedule([wrong], "IOL_MCP", key, None, AT)
    wrong = {**r, "fixed_income_analytics": {**financial, "model_tir":0.23}}
    assert debt._schedule([wrong], "IOL_MCP", key, None, AT)["tir"] is None


def test_future_sweep_cannot_hide_the_book_known_at_the_cut():
    current = quote("AL30", AT, 84400, 84410)
    later = quote("AL30", AT + timedelta(minutes=1), 90000, 91000)
    sources = {"IOL_FAMILY_REFERENCE": {"fixed_income_shadow_books": {"AL30": current}},
               "IOL_MCP": {"symbols": [later]}}
    result = next(x for x in debt.evaluate(sources, AT)
                  if x["basis"] == debt.OBSERVED and x["instrument"] == "AL30")
    assert result == live(current)
    assert live(later)["reason"] == "FI_SHADOW_BOOK_CLOCK_INVALID"


@pytest.mark.parametrize("field,value", [("units_per_lot", 1), ("source_state", "SOURCE_UNAVAILABLE")])
def test_same_clock_different_nominal_or_source_health_cannot_depend_on_list_order(field, value):
    row = quote("AL30", AT, 84400, 84410)
    other = {**row, field: value}
    for first, second in ((row, other), (other, row)):
        sources = {"IOL_FAMILY_REFERENCE": {"fixed_income_shadow_books": {"AL30": first}},
                   "IOL_MCP": {"symbols": [second]}}
        result = next(x for x in debt.evaluate(sources, AT)
                      if x["basis"] == debt.OBSERVED and x["instrument"] == "AL30")
        assert result["state"] == "HOLD" and result["reason"] == "FI_SHADOW_BOOK_AMBIGUOUS"
        assert "entry_cash" not in result


def test_bad_note_flow_is_local_and_does_not_hide_a_fresh_bond():
    record = new_note_record()
    record["fixed_income_analytics"]["flows"]["value"] = [None]
    bond = quote("AL30", AT, 84400, 84410)
    result = debt.evaluate({"IOL_FAMILY_REFERENCE": {
        "fixed_income_shadow_books": {"AL30": bond}, "records": [record]}}, AT)
    rows = {x["instrument"]: x for x in result if x["basis"] == debt.OBSERVED}
    assert rows["AL30"] == live(bond)
    assert rows["QANOTE"]["reason"] == "FI_SHADOW_FLOW_CONFLICT"
    assert rows["QANOTE"]["state"] == "HOLD" and not rows["QANOTE"]["events"]


def test_later_residual_conflict_cannot_be_hidden_by_an_older_archived_schedule():
    bond = quote("AL30", AT, 84400, 84410)
    receipt = {"ticker": "AL30", "instrument_type": "BONOS", "market": "BYMA", "currency": "ARS",
               "settlement": "A-24HS", "source": "IOL_COMPLEMENTARY", "transport": "IOL_MCP",
               "observed_at": (AT - timedelta(seconds=10)).isoformat(), "fixed_income_analytics": {
                   "provider_flow_status": "NO_VERIFICADO",
                   "provider_flow_reason": "TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH",
                   "provider_flow_received_at": (AT + timedelta(seconds=1)).isoformat()}}
    assert live(bond, records=[receipt]) == live(bond)
    receipt["fixed_income_analytics"]["provider_flow_received_at"] = AT.isoformat()
    blocked = live(bond, records=[receipt])
    assert blocked["reason"] == "FI_SHADOW_IOL_PRINCIPAL_RESIDUAL_MISMATCH"
    assert blocked["state"] == "HOLD" and not blocked["events"]
    assert blocked["detail"]["projected_payment"] is None
    assert blocked["evidence"]["flow_review_received_at"] == AT.isoformat()
    assert live(quote("AO29", AT, 123000, 123010), records=[receipt])["state"] == "OPEN"
