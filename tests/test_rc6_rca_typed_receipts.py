"""Release failure learning must never turn a phase or traceback into a cause."""
import hashlib
import json
from types import SimpleNamespace

import pytest

from scripts import rc6_rca_learning as rca
from scripts import rc6_rca_typed_receipts as typed
from scripts import porota_rootless_jobs as jobs
from tests.test_porota_rootless_jobs import release_details


REGISTRY = json.loads((rca.REGISTRY_ROOT / "ops/policy/rc6-rca-signatures-v1.json").read_text())
SECRET = "DO_NOT_EMIT_PRIVATE_TEST_PARAMETER"


def deployment(**values):
    receipt = {"schema": typed.DEPLOY, "source_sha": "a" * 40, "source_tree": "b" * 40,
               "image_id": "sha256:" + "c" * 64, "attempt": "90001-2", "state": "BLOQUEADO",
               "phase": "PREFLIGHT", "failure_signature": "OWNER_BUSY",
               "transport_failure": "HOST_COMMAND_FAILED"}
    receipt.update(values)
    return receipt


def normalize(receipt, **metadata_changes):
    raw = json.dumps(receipt).encode()
    metadata = {"run_id": 90001, "run_attempt": 2, "job_id": 100001,
                "source_sha": "a" * 40, "source_tree": "b" * 40,
                "image_id": "sha256:" + "c" * 64, "timestamp_utc": "2026-12-26T15:00:00Z",
                "evidence_sha256": hashlib.sha256(raw).hexdigest()}
    metadata.update(metadata_changes)
    return typed.normalize(raw, metadata)


def analyze(receipt, **metadata):
    return rca.analyze(normalize(receipt, **metadata), REGISTRY)


def learning(name, state, code, phase):
    raw = deployment(phase="COMPLETE", failure_signature=None,
                     transport_failure="RELEASE_EVIDENCE_REFRESH_INCOMPLETE")
    details = release_details(raw["source_sha"])
    details.update(state="PARTIAL", result="REFRESH_PARTIAL", exit_code=2)
    details["counterfactual"] = {"state": "DEFERRED_ACTIVE_SESSION", "reason": "RUNTIME_SESSION_NOT_CLOSED"}
    details[name] = {"state": state, "reason": code, "failure_phase": phase}
    diag = jobs.learning_failure_diagnostic(raw, SimpleNamespace(returncode=2),
                                           details, "DECODED", json.dumps(details).encode())
    # Historical release contract (before #323) allowed CF active-session
    # deferral even when another component failed. Its stored predicate was
    # true. Recreate the historical wire semantics, not #323's CF admission.
    if name != "counterfactual":
        diag["checks"]["counterfactual"] = True
        diag["failed_checks"].remove("counterfactual")
    assert jobs.learning_failure_receipt_valid(diag, raw)
    raw["release_evidence"] = {"learning_failure": diag}
    return raw


@pytest.mark.parametrize("receipt,expected", [
    (deployment(), "RC6-DEPLOY-318-OWNER-BUSY"),
    (deployment(phase="DEFERRED_LEARNING_CONTINUITY_PREFLIGHT",
                failure_signature="DEFERRED_LEARNING_CONTINUITY_BLOCKED",
                deferred_deploy_continuity={"schema": "rc6.deferred-deploy-continuity.v1",
                                           "state": "UNBRIDGED_EVIDENCE"}), "RC6-DEPLOY-315-CUSTODY"),
    (deployment(phase="COLD2_ROOTLESS_PREFLIGHT",
                failure_signature="COLD2_ROOTLESS_OPERATOR_PAUSE_UNVERIFIED"), "RC6-DEPLOY-321-COLD2-PAUSE"),
    (learning("scalping", "BLOCKED", "SQLITE_INTERRUPT", None), "RC6-DEPLOY-310-SCALPING-INTERRUPT"),
    (learning("paper_retrospective", "NO_VERIFICADO", "RETROSPECTIVE_QUERY_TIME_BUDGET",
              "OPERATION_RECONCILIATION"), "RC6-DEPLOY-319-TIME-BUDGET-PAPER"),
    (learning("scalping", "BLOCKED", "SCALPING_RETROSPECTIVE_TIME_BUDGET",
              "REPORT_BUILD"), "RC6-DEPLOY-319-TIME-BUDGET-SCALPING"),
    (learning("counterfactual", "BLOCKED", "SQLITE_INTERRUPT", None), "RC6-DEPLOY-320-CF-INTERRUPT"),
])
def test_all_historical_reviewed_signatures_are_reachable_but_not_confirmed(receipt, expected):
    observed = analyze(receipt)
    assert observed["input_failures"] == 1
    group, = observed["groups"]
    assert group["classification"] == "REGISTRY_MATCH_REVIEW_REQUIRED"
    assert group["registry_rca"]["rca_id"] == expected
    assert group["observations"][0]["receipt_provenance"]["run_attempt"] == 2
    assert observed["confirmed_rca_count"] == 0
    assert observed["go_decision"] == "NO_AUTOMATIC_GO"
    assert not (observed["auto_merge"] or observed["auto_deploy"] or observed["auto_trade"])


def test_same_sqlite_symptom_in_two_components_never_coalesces():
    one = normalize(learning("scalping", "BLOCKED", "SQLITE_INTERRUPT", None))
    two = normalize(learning("counterfactual", "BLOCKED", "SQLITE_INTERRUPT", None))
    result = rca.analyze({"schema_version": 1, "events": one["events"] + two["events"]}, REGISTRY)
    assert result["distinct_signatures"] == 2


@pytest.mark.parametrize("receipt", [
    deployment(phase="COMPLETE"), deployment(transport_failure="OTHER"),
    deployment(state="NO_VERIFICADO"), deployment(failure_signature="UNCLASSIFIED"),
    deployment(phase="DEFERRED_LEARNING_CONTINUITY_PREFLIGHT",
               failure_signature="DEFERRED_LEARNING_CONTINUITY_BLOCKED"),
    learning("monthly", "BLOCKED", "SQLITE_INTERRUPT", None),
    learning("scalping", "BLOCKED", "SCALPING_RETROSPECTIVE_TIME_BUDGET", None),
    learning("scalping", "NO_VERIFICADO", "SQLITE_INTERRUPT", None),
])
def test_incomplete_or_wrong_context_never_matches(receipt):
    result = analyze(receipt)
    assert result["input_failures"] >= 1
    assert {group["classification"] for group in result["groups"]} == {"UNKNOWN"}


@pytest.mark.parametrize("phase", ["GOVERNED_SHARD_QUORUM_REJECTED",
                                   "DUAL_SUITE_RELEASE_CONTROL_RECEIPT_REQUIRED"])
def test_phase_only_predeploy_assertion_and_oserror_are_not_causal_codes(phase):
    value = deployment(schema=typed.CODE_TESTS, status="FAIL",
                       runner_phase=phase,
                       diagnostic_scan={"failure_locations": [{"exception": "OSError", "private": SECRET}]},
                       failed_test_base=SECRET, error_code="OWNER_BUSY", message=SECRET)
    result = analyze(value)
    group, = result["groups"]
    assert group["dimensions"]["failure_phase"] == phase
    assert group["dimensions"]["error_code"] == "UNKNOWN"
    assert group["classification"] == "UNKNOWN"
    assert SECRET not in json.dumps(result)


@pytest.mark.parametrize("metadata", [{"run_id": 90002}, {"run_attempt": 3}, {"job_id": True},
                                     {"evidence_sha256": "f" * 64}, {"source_sha": "f" * 40},
                                     {"source_tree": "f" * 40}, {"image_id": "sha256:" + "f" * 64}])
def test_artifact_identity_and_digest_mismatch_rejected(metadata):
    with pytest.raises(rca.UnsafeRCAInput):
        normalize(deployment(), **metadata)


def test_relay_other_attempt_and_failed_check_tampering_rejected():
    value = learning("scalping", "BLOCKED", "SQLITE_INTERRUPT", None)
    diag = value["release_evidence"]["learning_failure"]
    diag["attempt"] = "90001-1"
    with pytest.raises(rca.UnsafeRCAInput):
        normalize(value)
    diag["attempt"] = "90001-2"
    diag["checks"]["scalping"] = True
    with pytest.raises(rca.UnsafeRCAInput):
        normalize(value)
    diag["failed_checks"].remove("scalping")
    result = analyze(value)
    assert {group["classification"] for group in result["groups"]} == {"UNKNOWN"}


def test_manual_event_without_typed_receipt_cannot_match_historical_registry():
    report = normalize(deployment())
    report["events"][0].pop("receipt_provenance")
    assert rca.analyze(report, REGISTRY)["groups"][0]["classification"] == "UNKNOWN"


def test_typed_report_recurrence_retains_distinct_attempts_and_dedups():
    one = normalize(deployment())["events"][0]
    other = normalize(deployment(attempt="90001-3"), run_attempt=3)["events"][0]
    result = rca.analyze({"schema_version": 1, "events": [one, other, one]}, REGISTRY)
    group, = result["groups"]
    assert group["unique_reports"] == 2 and group["different_runs"] == 1
    assert [x["receipt_provenance"]["run_attempt"] for x in group["observations"]] == [2, 3]


def test_registry_fingerprint_and_provenance_are_bound():
    import copy
    registry = copy.deepcopy(REGISTRY)
    registry["signatures"][0]["dimensions"]["family"] = "CAUCIONES"
    with pytest.raises(rca.UnsafeRCAInput):
        rca.analyze(normalize(deployment()), registry)
    registry = copy.deepcopy(REGISTRY)
    registry["signatures"][0]["provenance"]["image_id"] = SECRET
    with pytest.raises(rca.UnsafeRCAInput):
        rca.analyze(normalize(deployment()), registry)


@pytest.mark.parametrize("state", ["VALIDADO_RUNTIME", "DESPLEGADO"])
def test_successful_receipt_not_an_incident(state):
    assert analyze(deployment(state=state))["input_failures"] == 0


def test_duplicate_receipt_keys_and_nonfinite_values_are_rejected():
    for suffix in (', "state":"BLOQUEADO"}', ', "x":1e999}', ', "x":NaN}'):
        raw = (json.dumps(deployment())[:-1] + suffix).encode()
        meta = {"run_id": 90001, "run_attempt": 2, "job_id": 100001,
                "source_sha": "a" * 40, "source_tree": "b" * 40,
                "image_id": "sha256:" + "c" * 64, "timestamp_utc": "2026-12-26T15:00:00Z",
                "evidence_sha256": hashlib.sha256(raw).hexdigest()}
        with pytest.raises(rca.UnsafeRCAInput):
            typed.normalize(raw, meta)
