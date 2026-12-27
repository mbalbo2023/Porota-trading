import pytest
from scripts.rc6_counterfactual_authority_guard import check
@pytest.mark.parametrize("path,source",[
    ("be_paper_engine.py","import rc6_counterfactual_profiles as alt"),
    ("rc6_trader_dashboard/views.py","from rc6_counterfactual_profiles import evaluate_profiles"),
    ("common/__init__.py","if True:\n from rc6_counterfactual_profiles import policy_parameters"),
    ("rc6_counterfactual_results.py","from rc6_counterfactual_profiles import materialize_deferred")
])
def test_denies_active_evaluator_import(path,source):
    assert check(path,source)

def test_owner_and_captures_allowed():
    assert not check("rc6_counterfactual_close.py","from rc6_counterfactual_profiles import materialize_deferred")
    assert not check("rc6_counterfactual_results.py","from rc6_counterfactual_profiles import policy_parameters")
    assert not check("paper.py","from rc6_deferred_profile_capture_contract import defer_at_decision")


def test_neutral_bridge_cannot_hide_transitive_postclose_authority():
    from scripts.rc6_counterfactual_authority_guard import transitive_violations
    owners = {"paper.py": "PAPER_ENGINE", "shared.py": "STORAGE",
              "rc6_counterfactual_close.py": "ANALYTICS", "capture.py": "DOMAIN_CONTRACT"}
    assert not transitive_violations(owners, {("paper.py", "capture.py")}, {})
    assert transitive_violations(owners, {("paper.py", "shared.py"),
                   ("shared.py", "rc6_counterfactual_close.py")}, {}) == [
        ("paper.py", "PAPER_REACHES_POSTCLOSE_AUTHORITY",
         ("paper.py", "shared.py", "rc6_counterfactual_close.py"))]


def test_unresolved_dynamic_import_from_paper_bridge_fails_closed():
    from scripts.rc6_counterfactual_authority_guard import transitive_violations
    owners = {"paper.py": "PAPER_ENGINE", "shared.py": "STORAGE"}
    edges = {("paper.py", "shared.py")}
    assert transitive_violations(owners, edges, {("shared.py", "__import__"): 1})


def test_product_paper_has_no_possible_postclose_authority_import():
    from pathlib import Path
    from scripts.rc6_counterfactual_authority_guard import audit_graph
    findings = audit_graph(Path(__file__).resolve().parents[1])
    assert not findings, findings
