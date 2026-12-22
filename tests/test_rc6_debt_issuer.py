"""A reconciled pair of provider responses is not proof of an issuer's terms."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

import pytest

from rc6_fixed_income_paper_model import decide, nominal_terms, strategy_inputs
import rc6_fixed_income_paper_issuer as native_issuer
from rc6_shadow_runtime import debt_execution as debt, debt_issuer as issuer
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway
from tests.test_rc6_native_fixed_income_paper_model import AT, contract, current_quote, model_env


CHECK = datetime(2026, 12, 12, 18, tzinfo=timezone.utc)


def _identity(symbol):
    return next(k for k in debt._coverage(debt.SUPPLEMENT_FILE, debt.SUPPLEMENT_SHA256) if k[0] == symbol)


def _native(symbol, at=CHECK):
    key = _identity(symbol)
    return nominal_terms(key, contract(*key[:2]), at, snapshot={})


def _cases(at):
    keys = debt._coverage(debt.SUPPLEMENT_FILE, debt.SUPPLEMENT_SHA256)
    return {case["instrument"]: case for case in debt.evaluate({}, at) if
            case["basis"] == debt.OBSERVED and tuple(case["detail"]["identity"]) in keys}


def test_releases_are_separate_immutable_and_time_bounded():
    for path, digest in ((debt.ADAPTIVE_FILE, debt.ADAPTIVE_SHA256), (issuer.ISSUER_FILE, issuer.ISSUER_SHA256)):
        assert sha256(path.read_bytes()).hexdigest() == digest
    adaptive = debt._coverage(debt.ADAPTIVE_FILE, debt.ADAPTIVE_SHA256)
    assert len(adaptive) == 12 and sum("record" in row for row in adaptive.values()) == 11
    for key, row in adaptive.items():
        observed = debt._source_date(row["known_at"])
        assert debt._coverage_at(observed - timedelta(microseconds=1))[key]["reason"].endswith(
            "SIMULATION_UNAVAILABLE")
        assert debt._coverage_at(observed)[key] == row
        assert key in issuer._registry()
    # The 11 December session must not receive the weekend's contract results.
    assert not _cases(datetime(2026, 12, 11, 17, tzinfo=timezone.utc))


def test_each_reviewed_identity_and_the_aggregate_reconcile_without_cash():
    rows = _cases(CHECK)
    assert len(rows) == 57
    assert Counter(row["detail"]["investment_review"]["status"] for row in rows.values()) == {
        "PROVIDER_ONLY": 19, "PARTIAL_CHECK": 7, "CONTRADICTION": 11,
        "TREASURY_PAYMENT_ONLY": 1, "MISSING": 19}
    for row in rows.values():
        assert row["state"] == "HOLD" and not row["events"]
        review = row["detail"]["investment_review"]
        assert not review["entry_authority"] and not review["coupon_cash_booked"]
        assert review["quote_currency"] == row["currency"] == "ARS"
        assert debt._source_date(review["known_at"]) <= CHECK
        assert review["hold_reason"] == row["reason"] and review["risk"]
        if review["status"] == "CONTRADICTION":
            assert not row["detail"]["projected_payment"] and not row["detail"]["model_tir_at_reference"]
            assert review["sources"] and review["comparison"]["expected"] != review["comparison"]["observed"]


@pytest.mark.parametrize("symbol,reason", [
    ("MGCTO", "MATURITY_CONFLICT"), ("YM42O", "MATURITY_CONFLICT"), ("TLCTO", "MATURITY_CONFLICT"),
    ("TLCOO", "FREQUENCY_CONFLICT"), ("PN43O", "FREQUENCY_CONFLICT"),
    ("YM39O", "AMOUNT_CONFLICT"), ("YMCXO", "AMOUNT_CONFLICT"),
    ("PLC2O", "DAY_COUNT_UNVERIFIED"), ("RUCDO", "DAY_COUNT_UNVERIFIED"),
    ("TTCAO", "DAY_COUNT_UNVERIFIED"), ("DNC7O", "DAY_COUNT_UNVERIFIED"),
])
def test_two_matching_provider_receipts_cannot_override_a_contradiction(symbol, reason):
    key = _identity(symbol)
    known = debt._source_date(issuer._registry()[key]["known_at"])
    assert native_issuer.IssuerConflict is not issuer.IssuerConflict
    assert _native(symbol, known - timedelta(microseconds=1))["flows"]
    with pytest.raises(native_issuer.IssuerConflict, match="FI_SHADOW_ISSUER_" + reason):
        _native(symbol, known)
    assert _cases(CHECK)[symbol]["reason"] == "FI_SHADOW_ISSUER_" + reason


def test_day_counts_bullet_stub_and_declining_balance_use_decimal():
    def payments(symbol):
        return dict(issuer._expected(issuer._registry()[_identity(symbol)]))

    # 184 days, not an assumed equal half of a year.
    assert payments("YM39O")["2027-01-22"] == Decimal(".0875") * 184 / 365
    assert payments("YMCXO")["2029-09-11"] == Decimal(".24375")
    assert payments("YMCXO")["2030-03-11"] == Decimal(".035")
    assert payments("YMCXO")["2031-09-11"] == Decimal(".62625")
    assert payments("YM42O")["2029-03-02"] == 1 + Decimal(".07") * 90 / 365
    # The unconfirmed monthly scenario must not be exposed as an issuer amount.
    assert payments("PLC2O")["2030-01-27"] == Decimal("1.01875")
    assert _cases(CHECK)["PLC2O"]["detail"]["investment_review"]["next_payment_per_vn"] is None


def test_payment_isolated_from_quote_and_execution():
    key = _identity("S26F7")
    assert issuer.single_payment(key, "2026-12-12T15:56:48Z") is None
    assert issuer.single_payment((*key[:3], "USD_MEP", key[-1]), CHECK) is None
    result = issuer.single_payment(key, CHECK)
    assert result["days_30_360"] == 116 and not result["entry_authority"]
    assert abs(result["final_per_vn"] - Decimal("1.08367620173136")) < Decimal("1e-14")
    with pytest.raises(ValueError, match="FI_SHADOW_PROVIDER_QUOTE_UNIT_UNAVAILABLE"):
        _native("S26F7")
    review = _cases(CHECK)["S26F7"]["detail"]["investment_review"]
    assert review["status"] == "TREASURY_PAYMENT_ONLY" and review["next_payment_date"] == "2027-02-26"
    assert review["payment_currency"] == "ARS" and not review["coupon_cash_booked"]


@pytest.mark.parametrize("symbol", ["T15E7", "T30J7", "T30A7", "BACGO", "BACHO", "BDC36", "PLC4O"])
def test_larger_calculation_never_increases_trade_size_or_cash_budget(symbol):
    terms = _native(symbol)
    assert terms["minimum_quantity"] == terms["quantity_step"] == 1
    assert not terms["issuer_check"]["entry_authority"]
    assert terms["reference"] == debt.ADAPTIVE_SHA256 + ":" + symbol
    assert debt.MAX_QUANTITY == 10 and debt.MAX_CASH_ARS == 25000


def test_a_corrected_receipt_can_pass_but_wrong_isin_unit_currency_or_first_date_cannot():
    key = _identity("YMCXO")
    receipt = debt._coverage_at(CHECK)[key]
    terms = deepcopy(debt._archived_schedule(receipt, key, CHECK))
    for row, (day, value) in zip(terms["flows"], issuer._expected(issuer._registry()[key])):
        assert row["payment_date"] == day
        row.update(amount=str(value))
    assert issuer.check_terms(key, terms, CHECK)["issuer_check"]["status"] == "PARTIAL_CHECK"
    for change, why in [({"lot": Decimal(1)}, "IDENTITY"), ({"analytics_symbol": "BACHO"}, "IDENTITY"),
                        ({"flows": [{"currency": "ARS"}]}, "CURRENCY"),
                        ({"flows": [{"payment_date": "2027-03-12", "currency": "USD"}] + terms["flows"][1:]},
                         "DATE")]:
        with pytest.raises(issuer.IssuerConflict, match=why):
            issuer.check_terms(key, {**terms, **change}, CHECK)
    with pytest.raises(issuer.IssuerConflict, match="IDENTITY"):
        issuer.check_terms(_identity("BACGO"), {**_native("BACGO"), "isin": "WRONG"}, CHECK)


@pytest.mark.parametrize("symbol,currency", [("AL30D", "USD_MEP"), ("AL30C", "USD_CCL")])
def test_dollar_spread_requires_authenticated_series_and_never_imports_ars(
        tmp_path, tmp_path_factory, model_env, symbol, currency):
    spec = replace(contract(symbol, "BONOS"), currency=currency)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price, http.currency = 50, "USD"
        http.overrides[symbol] = {"related_symbols": {"ars": "AL30", "dollar": "AL30D", "cable": "AL30C"},
                                  "units_per_lot": 100}
        http.overrides["depth"] = {"currency": "USD"}
        quote = current_quote(server, client, http, spec, AT)
    inputs = strategy_inputs(None, quote, AT)
    side, score, reason, facts = decide(quote, None, AT, inputs)
    assert side == "HOLD" and score == 0 and reason == "FI_SHADOW_NATIVE_QUOTE_ONLY"
    review = facts["investment_review"]
    assert review["quote_currency"] == currency and review["payment_currency"] is None
    assert Decimal(review["spread_bps"]) >= 0 and not review["entry_authority"]
    assert review["next_payment_date"] is None and not facts["real_routes_used"]
    assert "fixed_income_exit_plan" not in facts and "max_allocation_ars" not in review
    with pytest.raises(ValueError):
        strategy_inputs(None, quote, AT + timedelta(hours=1))


def test_new_complete_correction_replaces_wrong_maturity_only_after_receipt():
    key = _identity("YM42O")
    source = debt._coverage_at(CHECK)[key]
    row = deepcopy(source["record"])
    analytics = row["fixed_income_analytics"]
    proof = row["financial_contract_v17"]["fixed_income_evidence"]
    proof["maturity_date"] = analytics["maturity_date"] = "2029-03-02"
    stamp = CHECK.isoformat()
    row["observed_at"] = stamp
    analytics["flows"].update(
        received_at=stamp, source_at=stamp, analytics_calculated_at=stamp, simulation_calculated_at=stamp,
        value=[{"payment_date": day, "amount": str(amount), "currency": "USD"}
               for day, amount in issuer._expected(issuer._registry()[key])])
    snapshot = {"records": [row]}
    spec = contract(*key[:2])
    with pytest.raises(native_issuer.IssuerConflict, match="MATURITY_CONFLICT"):
        nominal_terms(key, spec, CHECK - timedelta(microseconds=1), snapshot=snapshot)
    resolved = nominal_terms(key, spec, CHECK, snapshot=snapshot)
    assert resolved["maturity"] == "2029-03-02" and resolved["issuer_check"]["status"] == "PARTIAL_CHECK"
    row.pop("financial_contract_v17")
    with pytest.raises(ValueError, match="QUOTE_BASIS_UNVERIFIED"):
        nominal_terms(key, spec, CHECK, snapshot=snapshot)
