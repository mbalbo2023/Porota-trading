"""OFFHOST #323 regression: DOM row enumeration is not universal SQL evidence."""
import pytest

from scripts import porota_actions_host as host
from scripts import rc6_dashboard_playwright_postdeploy as visual
from tests import test_porota_actions_host as fixtures


@pytest.mark.parametrize("failure", ["missing_trigger", "double_trigger_same_total", "row_without_marker",
                                   "missing_table_coverage", "more_than_ten_rows", "unscoped_row",
                                   "duplicate_targets"])
def test_browser_requires_independent_table_cardinality_even_when_all_existing_buttons_pass(failure):
    receipt = fixtures.full_browser_receipt()
    proof = receipt["routes"][0]["first_page_details"]
    coverage = proof["table_coverage"]
    table = coverage["tables"][0]
    if failure == "missing_trigger":
        table.update(rows=4, invalid_rows=1)
    elif failure == "double_trigger_same_total":
        table["invalid_rows"] = 2
    elif failure == "row_without_marker":
        table["invalid_rows"] = 1
    elif failure == "missing_table_coverage":
        proof.pop("table_coverage")
    elif failure == "more_than_ten_rows":
        table.update(rows=11, triggers=11)
        proof.update(dict.fromkeys(("available", *visual.DETAIL_CHECKS), 11))
    elif failure == "unscoped_row":
        coverage["unscoped_rows"] = 1
    elif failure == "duplicate_targets":
        coverage["unique_targets"] = False
    with pytest.raises(ValueError, match="DASHBOARD_DETAIL_COVERAGE_INCOMPLETE"):
        visual.require_full_coverage(receipt)


def test_dom_full_coverage_is_not_universal_sql_reconciliation():
    receipt = fixtures.full_browser_receipt()
    visual.require_full_coverage(receipt)
    assert receipt["coverage_scope"] == "EXPLAINED_DOM_POSTFLIGHT"
    assert receipt["trader_detail_comparison"] == "DOM_ROW_DIALOG_PARITY_ONLY"
    assert receipt["trader_sql_reconciliation_state"] == "NO_VERIFICADO"


def test_promotion_blocks_smoke_receipt_even_with_verified_state_and_matching_installed_coordinates():
    case = fixtures.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    dashboard.pop("coverage_scope", None)
    assert not host.audit_promotion(runtime, dashboard, operation="deploy",
                                    host_succeeded=True, dashboard_succeeded=True)
    phases = runtime["deployment_phases"]
    assert phases["physical_installation"]["state"] == "DESPLEGADO"
    assert phases["integral_audit"]["checks"]["dashboard_playwright"] is False


def test_postflight_technical_pass_never_certifies_trader_sql():
    case = fixtures.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    dashboard.update(fixtures.full_browser_receipt())
    visual.require_full_coverage(dashboard)
    assert not host.audit_promotion(runtime, dashboard, operation="deploy",
                                    host_succeeded=True, dashboard_succeeded=True)
    integral = runtime["deployment_phases"]["integral_audit"]
    assert integral["state"] == "NO_VERIFICADO"
    assert integral["bounded_postflight_state"] == "VALIDADO_RUNTIME"
    assert all(integral["checks"].values())
    assert integral["scope"] == "DEPLOY_V2_POSTFLIGHT"
    assert integral["trader_sql_reconciliation_state"] == "NO_VERIFICADO"


@pytest.mark.parametrize("failure", ["omitted_table", "wrong_total", "omitted_route", "fake_sql_certification",
                                     "omitted_selected_route", "missing_scope"])
def test_promotion_rechecks_explained_dom_coverage_even_when_label_is_verified(failure):
    case = fixtures.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    if failure == "omitted_table":
        dashboard["routes"][0]["tablet_first_page_details"]["table_coverage"]["tables"] = []
    elif failure == "wrong_total":
        dashboard["first_page_details"]["available"] += 1
    elif failure == "omitted_route":
        dashboard["routes"].pop()
    elif failure == "fake_sql_certification":
        dashboard["trader_sql_reconciliation_state"] = "VALIDADO_RUNTIME"
    elif failure == "omitted_selected_route":
        dashboard["selected_identity"]["routes"].pop()
    elif failure == "missing_scope":
        dashboard.pop("coverage_scope")
    assert not host.audit_promotion(runtime, dashboard, operation="deploy",
                                    host_succeeded=True, dashboard_succeeded=True)
    assert runtime["deployment_phases"]["integral_audit"]["checks"]["dashboard_playwright"] is False
    assert runtime["deployment_phases"]["integral_audit"]["trader_sql_reconciliation_state"] == "NO_VERIFICADO"


def test_observed_empty_generic_table_is_not_an_unexplained_blank_body():
    proof = fixtures.detail_counts(0)
    assert host.dashboard_table_details_complete(proof)
    proof["table_coverage"]["tables"][0]["invalid_rows"] = 1
    assert not host.dashboard_table_details_complete(proof)
