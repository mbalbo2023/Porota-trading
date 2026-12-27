"""IOL debt replay and size-independent SHADOW proofs. No network or account."""
import copy
import hashlib
import json
from datetime import datetime
from decimal import Decimal

import pytest

import rc6_iol_family_reference as family
from iol_mcp_readonly_adapter_rc6 import IOLMCPError, _json_from_mcp_body
from rc6_iol_debt_nominals import read_simulation, valid_nominal_provenance
from rc6_iol_debt_receipts import dated_reference, supplement
from rc6_shadow_runtime import debt_execution as debt

CLOCK = "2026-12-12T17:19:08.681279+00:00"
KEY = ("QATEST", "BONOS", "BYMA", "ARS", "A-24HS")


def _receipt(n=1000):
    due = "2027-02-26"
    settlement = "2026-12-14"
    asset = {"symbol": KEY[0], "market": "BCBA", "currency": "ARS", "term": "T1",
             "type": "TIT. PUBLICOS", "units_per_lot": 100}
    def payment(size):
        return {"period_number": 1, "date": due, "opening_balance": size, "amortization": size,
                "cash_flow": str(Decimal("1.05") * size), "interest": str(Decimal(".05") * size),
                "residual_balance": 0}
    base = {"ticker": KEY[0], "instrument_type": "BOND", "calculation_date": CLOCK}
    analytics = {**base, "calculation_inputs": {"maturity_date": due, "settlement_date": settlement},
                 "cashflow": [payment(100)]}
    simulation = {**base, "payment_currency": "USD", "maturity_date": due, "nominals": n,
                  "amount_invested_ars": 1600 * n, "amount_invested": n,
                  "settlement_date": settlement, "dirty_price_per100": 100, "tir": .054,
                  "cash_flows": [payment(n)], "total_to_collect": payment(n)["cash_flow"],
                  "total_interest": payment(n)["interest"], "total_amortization": n}
    quote = {"unit_price": 1600, "trade": {"lot_price": {"currency": "ARS", "value": 160000}}}
    return asset, analytics, simulation, quote


def _identity(key=KEY):
    return dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), key))


@pytest.mark.parametrize(("request_count", "returned"), [(101, 100), (1001, 1000), (10001, 10001), (None, 8300)])
def test_quantity_uses_actual_not_requested_or_budget(request_count, returned):
    asset, analytics, simulation, quote = _receipt(returned)
    if request_count is not None:
        simulation["requested_nominals"] = request_count
    prior = copy.deepcopy(simulation)
    row = family.fixed_reference_row(_identity(), asset, analytics, simulation, quote,
                                     observed_at=CLOCK, received_at=CLOCK)
    assert simulation == prior
    contract, info = row["financial_contract_v17"], row["fixed_income_analytics"]
    proof = contract["fixed_income_evidence"]
    assert proof["simulated_nominals"] == info["flows"]["simulated_nominals"] == returned
    assert proof.get("requested_nominals") == request_count
    assert proof["source_amount_invested_ars"] == 1600 * returned
    assert Decimal(proof["amount_invested_ars"]) == 1600
    assert proof["dirty_price_per100"] == 100 and info["model_tir"] == .054
    assert Decimal(info["flows"]["value"][0]["amount"]) == Decimal("1.05")
    assert info["flows"]["payment_currency"] == "USD" and info["flows"]["entry_authority"] is False
    assert contract["minimum_quantity"] == contract["quantity_step"] == "1"
    assert contract["broker_minimum_quantity"] == contract["broker_quantity_step"] == "NO_VERIFICADO"
    assert valid_nominal_provenance(info, contract)
    assert not valid_nominal_provenance(info, None)
    for field, value in (("source_amount_invested_ars", 1600), ("simulated_nominals", 1),
                         ("amount_invested_ars", "999"), ("amount_invested", "NaN")):
        altered = copy.deepcopy(contract)
        altered["fixed_income_evidence"][field] = value
        assert not valid_nominal_provenance(info, altered)
    for field in ("simulated_nominals", "source_total_to_collect", "source"):
        altered = copy.deepcopy(info)
        altered["flows"].pop(field)
        assert not valid_nominal_provenance(altered, contract)


@pytest.mark.parametrize("bad", [None, 0, -1, "1.1", True, "NaN", "Infinity", "not-a-size"])
def test_invalid_returned_count_never_admits_contract_or_flows(bad):
    asset, analytics, simulation, quote = _receipt()
    simulation["nominals"] = bad
    assert family._fixed_contract(KEY[0], asset, analytics, simulation, quote) is None
    result = family._fixed_flow_reference(analytics, simulation, 100, received_at=CLOCK)
    assert result["reason"] == "SIMULATED_NOMINALS_UNVERIFIED"
    assert result["entry_authority"] is False and "flows" not in result


def test_real_collector_adapts_only_read_sizes_and_stops_at_first_valid_response(monkeypatch, tmp_path):
    asset, analytics, simulation, quote = _receipt()
    monkeypatch.setattr(family, "_catalog", lambda _: [_identity()])
    probes = []
    class Client:
        def call(self, name, arguments):
            if name == "get_asset_info":
                return asset
            if name == "get_fixed_income_analytics":
                return analytics
            if name == "get_asset_quote":
                return quote
            if name == "simulate_fixed_income_by_nominals":
                probes.append(arguments["nominals"])
                if len(probes) == 1:
                    return {"error_code": "INVALID_ARGUMENT"}
                if len(probes) == 2:
                    return _json_from_mcp_body(json.dumps({"result": {"isError": True,
                        "structuredContent": {"error_code": "INVALID_ARGUMENT", "message": "redact"}}}))
                return simulation
            if name == "get_fci_funds" or name == "get_caucion_rates":
                return {"result": []}
            raise AssertionError(name)
    data = family.collect(Client(), root=tmp_path, db_path="fixture", now=datetime.fromisoformat(CLOCK))
    assert probes == [1, 100, 1000] and "redact" not in json.dumps(data)
    record = next(item for item in data["records"] if item["ticker"] == KEY[0])
    assert valid_nominal_provenance(record["fixed_income_analytics"], record["financial_contract_v17"])
    assert data["decision_effect"] == "OBSERVE_ONLY" and data["real_money_authorized"] is False


@pytest.mark.parametrize("error", [
    IOLMCPError("IOL_MCP_OAUTH_REFRESH_FAILED", status_code=400),
    IOLMCPError("IOL_MCP_HTTP_400", status_code=400),
    IOLMCPError("IOL_MCP_HTTP_403", status_code=403),
    IOLMCPError("IOL_MCP_HTTP_429", status_code=429),
    IOLMCPError("IOL_MCP_TRANSPORT_UNAVAILABLE"),
    {"error_code": "NOT_FOUND"}, {"error": "not_found"}, {"ticker": "DIFFERENT", "nominals": 100},
])
def test_no_size_retry_on_unrelated_failure(error):
    probes = []
    def read(method, args):
        probes.append(args["nominals"])
        if isinstance(error, Exception):
            raise error
        return error
    with pytest.raises((ValueError, IOLMCPError)):
        read_simulation(read, KEY[0], "ARS")
    assert probes == [1]


def test_explicit_invalid_argument_exhausts_bounded_read_probes_without_leaking_payload():
    probes = []
    def read(method, args):
        probes.append(args["nominals"])
        return {"error_code": "INVALID_ARGUMENT", "message": "do not propagate"}
    with pytest.raises(ValueError, match="^SIMULATION_NOMINAL_PROBES_REJECTED$"):
        read_simulation(read, KEY[0], "ARS")
    assert probes == [1, 100, 1000, 10000]


def test_wrong_contract_calendar_is_distinct_from_disagreement_or_settlement_mismatch():
    _, analytics, simulation, _ = _receipt()
    def reason():
        return family._fixed_flow_reference(analytics, simulation, 100, received_at=CLOCK)["reason"]
    analytics["cashflow"][0]["date"] = "2029-10-23"
    assert reason() == "FLOW_DATE_OR_PERIOD_MISMATCH"
    simulation["cash_flows"][0]["date"] = "2029-10-23"
    assert reason() == "FLOW_DATE_OUTSIDE_CONTRACT"
    simulation["settlement_date"] = "2026-12-15"
    assert reason() == "FLOW_SETTLEMENT_MISMATCH"


def test_single_payment_requires_dated_identity_issuer_rate_and_exact_terminal_redemption():
    key = ("S26F7", "LETRAS", "BYMA", "ARS", "A-24HS")
    asset, analytics, simulation, _ = _receipt(10000)
    asset.update(symbol=key[0], type="Letras")
    analytics.update(ticker=key[0], instrument_type="BILL", cashflow=None,
                     prices={"final_amount": "108.367620173136", "nominal_value": 100}, yields={"rate": .021})
    analytics["calculation_inputs"].update(issue_date="2026-10-30", nominal_value=100)
    simulation.update(ticker=key[0], instrument_type="BILL", payment_currency="ARS",
                      total_to_collect="10836.7620173136", total_interest="836.7620173136",
                      dirty_price_per100="102.975", amount_invested="10297.5", amount_invested_ars="10297.5")
    simulation["cash_flows"][0].update(cash_flow=simulation["total_to_collect"], interest=simulation["total_interest"])
    def reconcile(identity=key):
        return family._fixed_flow_reference(analytics, simulation, 100, received_at=CLOCK, identity_key=identity)
    payment = reconcile()
    assert payment["status"] == "RECONCILED_PROVIDER_CALCULATION"
    assert payment["flows"] == [{"amount": "1.08367620173136", "currency": "ARS", "payment_date": "2027-02-26"}]
    assert payment["entry_authority"] is False
    raw = json.dumps([asset, analytics, simulation, {"error_code": "INVALID_ARGUMENT"}]).encode()
    item = dated_reference(key, raw, CLOCK)
    assert "record" not in item and item["reason"] == "FI_SHADOW_PROVIDER_QUOTE_UNIT_UNAVAILABLE"
    assert item["payment_reference"] == payment
    assert reconcile(key[:-1] + ("INMEDIATA",))["reason"] == "FLOW_SINGLE_PAYMENT_UNVERIFIED"
    analytics["yields"]["rate"] = .022
    assert reconcile()["reason"] == "FLOW_SINGLE_PAYMENT_UNVERIFIED"
    analytics["yields"]["rate"] = .021
    simulation["cash_flows"][0]["residual_balance"] = "0.0001"
    assert reconcile()["reason"] == "TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH"


def test_dated_supplement_requires_exact_identity_and_explicit_clock(tmp_path):
    gap = {"identity": list(KEY), "reason": "FI_SHADOW_PROVIDER_SIMULATION_UNAVAILABLE"}
    raw = json.dumps(_receipt()).encode()
    (tmp_path / "QATEST.json").write_bytes(raw)
    (tmp_path / "QATEST.utc").write_text(CLOCK)
    with pytest.raises(ValueError, match="SCOPE_UNVERIFIED"):
        supplement({"instruments": [gap, gap]}, tmp_path)
    item = supplement({"instruments": [gap]}, tmp_path)["instruments"][0]
    assert item["public_receipt_sha256"] == hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="IDENTITY_UNVERIFIED"):
        dated_reference(("OTHER", *KEY[1:]), raw, CLOCK)
    with pytest.raises(ValueError, match="CLOCK_UNVERIFIED"):
        dated_reference(KEY, raw, "2026-12-12T17:20:00")


def test_twelfth_receipt_is_only_a_payment_reference_and_prior_decisions_are_untouched():
    rows = debt._coverage(debt.ADAPTIVE_FILE, debt.ADAPTIVE_SHA256)
    assert len(rows) == 12
    before = debt._coverage_at(datetime.fromisoformat("2026-12-12T17:18:39+00:00"))
    after = debt._coverage_at(datetime.fromisoformat("2026-12-12T17:19:09+00:00"))
    for key, receipt in rows.items():
        assert before[key]["reason"] == "FI_SHADOW_PROVIDER_SIMULATION_UNAVAILABLE"
        assert after[key] == receipt
        if key[0] == "S26F7":
            assert "record" not in receipt and receipt["payment_reference"]["entry_authority"] is False
        else:
            record = receipt["record"]
            assert valid_nominal_provenance(record["fixed_income_analytics"], record["financial_contract_v17"])


@pytest.mark.parametrize("field", ["total_to_collect", "total_amortization", "total_interest"])
def test_division_cannot_hide_a_missing_cent_from_an_original_total(field):
    _, analytics, simulation, _ = _receipt(10000)
    simulation[field] = str(Decimal(simulation[field]) - Decimal(".01"))
    result = family._fixed_flow_reference(analytics, simulation, 100, received_at=CLOCK)
    assert result["reason"] == "FLOW_TOTAL_MISMATCH"


@pytest.mark.parametrize(("currency", "field", "payment"), [
    ("USD_MEP", "dollar", "MEP"), ("USD_CCL", "cable", "CCL"),
])
def test_generic_dollar_transport_needs_venue_identity_before_using_native_payment(currency, field, payment):
    asset, analytics, simulation, quote = _receipt()
    identity = {**_identity(), "currency": currency}
    asset.update(currency="USD", related_symbols={field: KEY[0]})
    quote.update(unit_price=1, trade={"lot_price": {"currency": "USD", "value": 100}})
    simulation["payment_currency"] = payment
    def reference():
        return family.fixed_reference_row(identity, asset, analytics, simulation, quote,
                                          observed_at=CLOCK, received_at=CLOCK)
    record = reference()
    assert record["currency"] == record["fixed_income_analytics"]["flows"]["payment_currency"] == currency
    assert record["financial_contract_v17"]["fixed_income_evidence"]["iol_unit_price"] == 1
    simulation["payment_currency"] = "ARS"
    with pytest.raises(ValueError, match="FIXED_CONTRACT_INCOMPLETE"):
        reference()
    simulation["payment_currency"] = payment
    asset["related_symbols"] = {"dollar": KEY[0], "cable": KEY[0]}
    with pytest.raises(ValueError, match="FIXED_CONTRACT_INCOMPLETE"):
        reference()


def test_unverified_or_conflicting_quote_lot_and_dirty_price_block_before_publication():
    asset, analytics, simulation, quote = _receipt()
    quote["units_per_lot"] = 10
    with pytest.raises(ValueError, match="FIXED_QUOTE_LOT_MISMATCH"):
        family.fixed_reference_row(_identity(), asset, analytics, simulation, quote, observed_at=CLOCK, received_at=CLOCK)
    quote.pop("units_per_lot")
    simulation["dirty_price_per100"] = 125
    assert family._fixed_contract(KEY[0], asset, analytics, simulation, quote) is None


@pytest.mark.parametrize(("symbol", "ask", "gross"), [("T15E7", 157.73, "15.77"), ("BDC36", 166000, "16600.00")])
def test_synthetic_following_session_book_never_sizes_a_case_from_the_calculator(symbol, ask, gross):
    from tests.test_rc6_shadow_debt_execution import live, quote
    at = datetime.fromisoformat("2026-12-14T15:00:00+00:00")
    case = live(quote(symbol, at, ask * .9999, ask), at=at)
    assert case["state"] == "OPEN" and case["detail"]["quantity_vn"] == "10"
    assert case["detail"]["entry_gross"] == gross
    assert case["evidence"]["entry_authority"] is False
    assert case["evidence"]["broker_quantity_rule"] == "NO_VERIFICADO"


@pytest.mark.parametrize(("text", "kind"), [
    ('{"error_code":"INVALID_ARGUMENT","message":"redact"}', "INVALID_ARGUMENT"),
    ('{"error_code":"NOT_FOUND","message":"redact"}', None),
    ("redact INVALID_ARGUMENT", None),
])
def test_adapter_allows_exact_typed_code_without_propagating_free_text(text, kind):
    with pytest.raises(IOLMCPError, match="^IOL_MCP_TOOL_ERROR$") as failed:
        _json_from_mcp_body(json.dumps({"result": {"isError": True, "content": [{"text": text}]}}))
    assert failed.value.failure_class == kind and "redact" not in repr(failed.value)
