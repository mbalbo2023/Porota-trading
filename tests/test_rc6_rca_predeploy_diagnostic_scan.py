"""Static, verified diagnostic scan symptoms; never infer a cause from assertion."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from scripts import rc6_rca_learning as rca
from scripts import rc6_rca_typed_receipts as typed
from scripts import rc6_rca_workflow_observation as bridge


# 1718 code-tests.json reconstructed from the sanitized Actions log and
# byte-for-byte SHA256 verified against the authenticated RCA artifact:
# https://github.com/mbalbo2023/Porota-trading/actions/runs/52034757322/job/160889411955
# Parent receipt list code+functional SHA256:
# 15e1b69e9be18de848ebe0ed65e5ddbcc82ca6fce0c6039cdb0b26e8ae283182.
# Historical RCA review: #1093 comment 8108677367, not a typed causal code.
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "rc6_predeploy_1718_code_tests.json"
RAW = FIXTURE.read_bytes()
FIXTURE_SHA = "7877896385ca192d8f2d811354be07f3ec95c48602258562c3ee06c3d24d4ae9"
REGISTRY = json.loads((rca.REGISTRY_ROOT / "ops/policy/rc6-rca-signatures-v1.json").read_text())
FIRST = "tests/test_dashboard_v17_rc3.py::test_release_version_and_image_are_consistent"
SECOND = "tests/test_rc4_acceptance.py::test_deploy_contract_is_split_and_preflight_green"


def observe(raw):
    receipt = json.loads(raw)
    return bridge.observe(
        kind="predeploy", jobs={"jobs": [{"name": bridge.JOB_NAMES["predeploy"],
            "workflow_name": bridge.WORKFLOW_NAMES["predeploy"], "id": 160889411955,
            "run_id": 52034757322, "run_attempt": 1, "head_sha": receipt["source_sha"]}]},
        run=52034757322, attempt=1, source=receipt["source_sha"], tree=receipt["source_tree"],
        image=receipt["image_id"], receipt=raw, observed_at="2026-12-27T01:27:28.620849Z",
        job_head_sha=receipt["source_sha"], registry=REGISTRY)


def red_rows(receipt):
    return [row for row in receipt["diagnostic_scan"]["subsets"] if row["status"] == "RED"]


def observations(report):
    return [row["pytest_failure"] for group in report["groups"] for row in group["observations"]
            if "pytest_failure" in row]


def test_1718_exact_code_receipt_preserves_both_static_assertion_symptoms():
    assert hashlib.sha256(RAW).hexdigest() == FIXTURE_SHA
    receipt = json.loads(RAW)
    # Legacy top-level metadata only captured the first subset.
    assert receipt["failed_test_bases"] == [FIRST]
    result = observe(RAW)
    assert result["input_failures"] == result["unique_reports"] == 2
    assert {g["classification"] for g in result["groups"]} == {"UNKNOWN"}
    assert result["confirmed_rca_count"] == 0 and result["go_decision"] == "NO_AUTOMATIC_GO"
    assert not (result["auto_merge"] or result["auto_deploy"] or result["auto_trade"])
    rows = {row["test_base"]: row for row in observations(result)}
    assert set(rows) == {FIRST, SECOND}
    for base, line, index in ((FIRST, 105, 0), (SECOND, 409, 2)):
        row = rows[base]
        assert row["source_file"] == base.split("::")[0] and row["source_line"] == line
        assert row["exception_type"] == "AssertionError" and row["phase"] == "call"
        assert row["subset_index"] == index and row["subset_scope"] == "ACTIVE"
        assert row["scan_complete"] is True and row["completed_failed_subset"] is True
    scope = result["workflow_observation"]
    assert scope["run_conclusion"] == "NOT_OBSERVED"
    assert scope["coverage"][0]["diagnostic_scan"] == {
        "state": "COMPLETE", "attempted_shards": 16, "shard_count": 16,
        "observed_subsets": 24, "failed_subsets": 2, "reported_test_bases": 2,
        "test_bases_without_details": 0, "truncated_subsets": 0}


def test_partial_scan_only_accepts_completed_failure_details_and_admits_gap():
    body = json.loads(RAW)
    scan = body["diagnostic_scan"]
    scan["complete"] = False
    finished, unfinished = red_rows(body)
    unfinished["completed_failed_subset"] = False
    unfinished["reason"] = "SHARD_PROCESS_SIGNAL"
    # Incomplete subset may contain tentative metadata; don't attest it.
    result = observe(json.dumps(body).encode())
    rows = observations(result)
    assert len(rows) == 2
    assert {row.get("test_base") for row in rows} == {FIRST, None}
    assert all(row["scan_complete"] is False for row in rows)
    assert result["workflow_observation"]["coverage"][0]["diagnostic_scan"]["state"] == "PARTIAL"


def test_truncated_subset_and_missing_detail_never_claim_complete_test_list():
    body = json.loads(RAW)
    first, second = red_rows(body)
    first["failed_test_bases_truncated"] = True
    second["test_failure_details"] = []
    result = observe(json.dumps(body).encode())
    rows = observations(result)
    assert len(rows) == 3
    assert any(row.get("test_base") == FIRST and row["failed_test_bases_truncated"] for row in rows)
    assert any("test_base" not in row and row["failed_test_bases_truncated"] for row in rows)
    row = next(row for row in rows if row.get("test_base") == SECOND)
    assert "exception_type" not in row and "phase" not in row
    summary = result["workflow_observation"]["coverage"][0]["diagnostic_scan"]
    assert summary["state"] == "COMPLETE"  # traversal, not completeness of public bases
    assert summary["truncated_subsets"] == 1 and summary["test_bases_without_details"] == 1


@pytest.mark.parametrize("damage", ["duplicate-subset", "incomplete-count", "wrong-base",
    "parameter-leak", "wrong-phase", "private-path", "foreign-field", "incomplete-red"])
def test_invalid_scan_keeps_phase_unknown_no_false_static_detail_or_private_text(damage):
    body = json.loads(RAW)
    scan = body["diagnostic_scan"]
    first, _ = red_rows(body)
    detail = first["test_failure_details"][0]
    if damage == "duplicate-subset":
        scan["subsets"].append(deepcopy(scan["subsets"][0]))
    elif damage == "incomplete-count":
        scan["attempted_shards"] = 15
    elif damage == "wrong-base":
        detail["test_base"] = SECOND
    elif damage == "parameter-leak":
        first["failed_test_bases"][0] += "[PRIVATE_PARAMETER]"
    elif damage == "wrong-phase":
        detail["phase"] = "PRIVATE_PHASE"
    elif damage == "private-path":
        detail["source_file"] = "/private/PRIVATE_SOURCE.py"
    elif damage == "foreign-field":
        detail["message"] = "PRIVATE_MESSAGE"
    else:
        first["completed_failed_subset"] = False
    result = observe(json.dumps(body).encode())
    assert result["input_failures"] == 1
    assert result["groups"][0]["classification"] == "UNKNOWN"
    assert observations(result) == []
    assert result["workflow_observation"]["coverage"][0]["diagnostic_scan"] == {"state": "REJECTED"}
    assert "PRIVATE_" not in json.dumps(result)


def test_scan_cannot_be_promoted_to_successful_code_receipt():
    body = json.loads(RAW)
    body["status"] = "PASS"
    with pytest.raises(rca.UnsafeRCAInput):
        observe(json.dumps(body).encode())


def test_analyzer_cannot_use_generic_exception_as_reviewed_error_code():
    receipt = json.loads(RAW)
    meta = bridge.metadata(kind="predeploy", jobs={"jobs": [{"name": bridge.JOB_NAMES["predeploy"],
        "workflow_name": bridge.WORKFLOW_NAMES["predeploy"], "id": 160889411955,
        "run_id": 52034757322, "run_attempt": 1, "head_sha": receipt["source_sha"]}]},
        run=52034757322, attempt=1, source=receipt["source_sha"], tree=receipt["source_tree"],
        image=receipt["image_id"], receipt=RAW, observed_at="2026-12-27T01:27:28.620849Z",
        job_head_sha=receipt["source_sha"])
    report = typed.normalize(RAW, meta)
    report["events"][0]["error_code"] = "ASSERTION_ERROR"
    with pytest.raises(rca.UnsafeRCAInput):
        rca.analyze(report, REGISTRY)
