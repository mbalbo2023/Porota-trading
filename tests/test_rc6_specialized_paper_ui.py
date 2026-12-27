from copy import deepcopy

from rc6_trader_dashboard.components import definition_list
from rc6_trader_dashboard.view_common import CLOSE_DETAIL, POSITION_DETAIL
from rc6_trader_dashboard.views_trading import caucion_detail


def test_caucion_model_explains_missing_native_clock_without_rewriting_source_terms():
    row = {"terms": {"paper_model_evidence": {
        "schema": "rc6.caucion-iol-reference-paper-model.v1", "provider_book_at": None,
        "provider_book_clock_verified": False, "account_tariff_verified": False,
        "freshness_basis": "LOCAL_HTTP_RECEIPT_PAPER_MODEL"}}}
    original = deepcopy(row["terms"])
    html = definition_list(row, caucion_detail(row))
    assert "IOL no publicó la hora nativa del libro" in html
    assert "recepción HTTP local" in html
    assert row["terms"] == original


def test_fixed_income_assumptions_appear_only_with_their_model_receipt():
    equity = {"features": {}}
    native = {"features": {"fixed_income_runtime_evidence": {
        "model": "rc6.fi-native-iol-intraday-paper-model.v1",
        "nominal_source_known_at": "2026-12-04T20:00:00+00:00",
        "issuer_terms_verified": False, "projected_payments_booked": False}}}
    for displayed in (POSITION_DETAIL, CLOSE_DETAIL):
        baseline = {field.key for field in displayed(equity)}
        extra = {field.key for field in displayed(native)} - baseline
        assert "features.fixed_income_runtime_evidence.nominal_source_known_at" in extra
        assert "features.fixed_income_runtime_evidence.issuer_terms_verified" in extra
        assert "features.fixed_income_runtime_evidence.projected_payments_booked" in extra
        assert "features.fixed_income_runtime_evidence.account_tariff_verified" not in extra
