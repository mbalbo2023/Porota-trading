import json
import pytest
from scripts import rc6_rca_learning as rca
from scripts import rc6_rca_typed_receipts as typed
from scripts.rc6_rca_workflow_observation import metadata, JOB_NAMES, WORKFLOW_NAMES, observe, main

def args(kind="predeploy"):
    head = ("a" if kind == "predeploy" else "d") * 40
    return dict(kind=kind, jobs={"jobs": [{"name": JOB_NAMES[kind], "id": 33,
                "run_id": 10, "run_attempt": 2, "workflow_name": WORKFLOW_NAMES[kind],
                "head_sha": head}]}, run=10, attempt=2,
                source="a"*40, tree="b"*40, image="sha256:"+"c"*64,
                receipt=b"{}", observed_at="2026-12-26T23:00:00Z", job_head_sha=head)

@pytest.mark.parametrize("kind", list(JOB_NAMES))
def test_exact_actions_job_and_receipt_digest(kind):
    result=metadata(**args(kind))
    assert result["job_id"] == 33 and result["run_attempt"] == 2
    assert result["evidence_sha256"] == "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"

@pytest.mark.parametrize("field,value", [("run_id",11),("run_attempt",1),
                                        ("name","wrong"),("id",True),
                                        ("workflow_name","OTHER"),("head_sha","e"*40),
                                        ("run_id",10.0),("run_attempt",2.0)])
def test_unverified_job_rejected(field,value):
    data=args()
    data["jobs"]["jobs"][0][field]=value
    with pytest.raises(rca.UnsafeRCAInput):
        metadata(**data)

def test_ambiguous_job_rejected():
    data=args()
    data["jobs"]["jobs"] *= 2
    with pytest.raises(rca.UnsafeRCAInput):
        metadata(**data)

@pytest.mark.parametrize("filename,job,step,artifact", [
    ("porota-predeploy-v2.yml", "artifact-gate",
     "Observe typed RCA evidence (diagnostic only)",
     "Preserve sanitized RCA diagnostic (not a release artifact)"),
    ("porota-deploy-v2-promote-production.yml", "promote",
     "Observe typed runtime RCA evidence (diagnostic only)",
     "Preserve sanitized runtime RCA diagnostic (not a release artifact)")])
def test_workflow_observation_has_no_gate_authority(filename,job,step,artifact):
    from pathlib import Path
    import yaml
    p=Path(__file__).resolve().parents[1]/".github/workflows"/filename
    workflow=yaml.safe_load(p.read_text())
    steps=workflow["jobs"][job]["steps"]
    a=next(s for s in steps if s["name"]==step)
    b=next(s for s in steps if s["name"]==artifact)
    assert "always()" in a["if"] and "always()" in b["if"]
    assert a["continue-on-error"] is True and b["continue-on-error"] is True
    assert "rc6_rca_workflow_observation" in a["run"]
    assert "attempts/$GITHUB_RUN_ATTEMPT/jobs" in a["run"]
    assert "--job-head" in a["run"]
    if job == "artifact-gate":
        assert '--job-head "$CANDIDATE_SHA"' in a["run"]
    else:
        assert '--job-head "$product_head"' in a["run"]
        assert '"$GITHUB_SHA"' in a["run"]
    assert "rca.json" in b["with"]["path"] and "rca-" in b["with"]["name"]
    assert "id" not in a and "id" not in b
    permissions = workflow["jobs"][job].get("permissions", workflow["permissions"])
    assert permissions["actions"] == "read"
    assert all(level == "read" for level in permissions.values())


REGISTRY = json.loads((rca.REGISTRY_ROOT / "ops/policy/rc6-rca-signatures-v1.json").read_text())


def raw_receipt(data, schema, **values):
    row = {"schema": schema, "source_sha": data["source"], "source_tree": data["tree"],
           "image_id": data["image"]}
    if schema == typed.DEPLOY:
        row.update(attempt="10-2", state="BLOQUEADO", phase="PREFLIGHT",
                   failure_signature="OWNER_BUSY", transport_failure="HOST_COMMAND_FAILED")
    else:
        row.update(status="PASS")
    row.update(values)
    return json.dumps(row).encode()


def test_predeploy_head_must_equal_candidate_even_if_jobs_row_agrees():
    data = args()
    data["job_head_sha"] = "d" * 40
    data["jobs"]["jobs"][0]["head_sha"] = "d" * 40
    with pytest.raises(rca.UnsafeRCAInput):
        metadata(**data)


@pytest.mark.parametrize("kind,wrong_schema", [("predeploy", typed.DEPLOY), ("deploy", typed.CODE_TESTS)])
def test_wrong_kind_schema_rejected_before_any_possible_registry_match(kind, wrong_schema):
    data = args(kind)
    data["receipt"] = raw_receipt(data, wrong_schema)
    with pytest.raises(rca.UnsafeRCAInput):
        observe(**data, registry=REGISTRY)


def test_deploy_product_head_distinct_from_source_and_known_match_stays_advisory():
    data = args("deploy")
    assert data["job_head_sha"] != data["source"]
    data["receipt"] = raw_receipt(data, typed.DEPLOY)
    result = observe(**data, registry=REGISTRY)
    known, = result["groups"]
    assert known["classification"] == "REGISTRY_MATCH_REVIEW_REQUIRED"
    assert known["registry_rca"]["rca_id"] == "RC6-DEPLOY-318-OWNER-BUSY"
    assert result["confirmed_rca_count"] == 0 and result["go_decision"] == "NO_AUTOMATIC_GO"
    observation = result["workflow_observation"]
    assert observation["identity"]["job_head_sha"] == data["job_head_sha"]
    assert observation["identity"]["source_sha"] == data["source"]
    assert observation["run_conclusion"] == "NOT_OBSERVED"


@pytest.mark.parametrize("overrides,expected_code,expected_phase", [
    ({}, "RETIRED_RUNTIME_CLOSED_TRANSITION_REQUIRED", "RETIRED_HISTORY_PREFLIGHT"),
    ({"phase": "COMPLETE"}, "UNKNOWN", "COMPLETE"),
    ({"failure_signature": "OTHER"}, "UNKNOWN", "RETIRED_HISTORY_PREFLIGHT"),
    ({"transport_failure": "OTHER"}, "UNKNOWN", "RETIRED_HISTORY_PREFLIGHT"),
    ({"state": "NO_VERIFICADO"}, "UNKNOWN", "RETIRED_HISTORY_PREFLIGHT"),
])
def test_retired_runtime_market_window_hold_is_typed_but_not_a_confirmed_rca(
        overrides, expected_code, expected_phase):
    data = args("deploy")
    row = {"phase": "RETIRED_HISTORY_PREFLIGHT",
           "failure_signature": "RETIRED_RUNTIME_CLOSED_TRANSITION_REQUIRED",
           "deployment_phases": {"physical_installation": {"state": "NO_VERIFICADO"},
                                 "initial_health": {"state": "NO_VERIFICADO"},
                                 "integral_audit": {"state": "BLOQUEADO",
                                                    "reason": "HOST_PROCEDURE_INCOMPLETE",
                                                    "checks": {}}}}
    row.update(overrides)
    data["receipt"] = raw_receipt(data, typed.DEPLOY, **row)
    result = observe(**data, registry=REGISTRY)
    group, = result["groups"]
    assert group["dimensions"]["error_code"] == expected_code
    assert group["dimensions"]["failure_phase"] == expected_phase
    assert group["dimensions"]["component"] == (
        "retired_runtime_transition" if expected_code != "UNKNOWN" else "deploy")
    assert group["classification"] == "UNKNOWN"
    assert group["registry_rca"] is None and not group["root_cause_confirmed_by_analyzer"]
    assert result["confirmed_rca_count"] == 0 and result["go_decision"] == "NO_AUTOMATIC_GO"
    assert result["workflow_observation"]["run_conclusion"] == "NOT_OBSERVED"


def test_green_code_receipt_keeps_identity_and_never_reports_global_success():
    data = args()
    data["receipt"] = raw_receipt(data, typed.CODE_TESTS)
    result = observe(**data, registry=REGISTRY)
    assert result["input_failures"] == 0
    obs = result["workflow_observation"]
    assert obs["analysis_scope"] == "RECEIPTS_ONLY" and obs["run_conclusion"] == "NOT_OBSERVED"
    assert obs["coverage"] == [{"receipt_scope": "CODE_TESTS", "receipt_state": "PASS", "diagnostic_scan": {"state": "ABSENT"}}]
    assert obs["identity"]["job_id"] == 33 and obs["identity"]["evidence_sha256"]
    assert result["evidence_state"] == "NO_VERIFICADO" and result["go_decision"] == "NO_AUTOMATIC_GO"


@pytest.mark.parametrize("state", ["VALIDADO_RUNTIME", "DESPLEGADO"])
def test_physical_success_integral_red_is_explicit_unknown_not_disappearing(state):
    data = args("deploy")
    data["receipt"] = raw_receipt(data, typed.DEPLOY, state=state,
                                 deployment_phases={"integral_audit": {
                                     "state": "BLOQUEADO",
                                     "checks": {"isolated_replay": False, "dashboard_playwright": False,
                                                "release_evidence": True,
                                                "DO_NOT_EMIT_PRIVATE": False}}})
    result = observe(**data, registry=REGISTRY)
    assert result["input_failures"] == 2
    assert {g["classification"] for g in result["groups"]} == {"UNKNOWN"}
    assert {g["dimensions"]["component"] for g in result["groups"]} == {
        "integral_isolated_replay", "integral_dashboard_playwright"}
    obs = result["workflow_observation"]
    assert obs["coverage"] == [{"receipt_scope": "ROOTLESS_DEPLOY", "receipt_state": state},
                               {"receipt_scope": "INTEGRAL_AUDIT", "receipt_state": "BLOQUEADO"}]
    assert obs["run_conclusion"] == "NOT_OBSERVED"
    assert "DO_NOT_EMIT_PRIVATE" not in json.dumps(result)


def test_blocked_audit_no_check_details_still_unknown():
    data = args("deploy")
    data["receipt"] = raw_receipt(data, typed.DEPLOY, state="VALIDADO_RUNTIME",
                                 deployment_phases={"integral_audit": {"state": "BLOQUEADO"}})
    result = observe(**data, registry=REGISTRY)
    group, = result["groups"]
    assert group["classification"] == "UNKNOWN"
    assert group["dimensions"]["component"] == "deploy_integral_audit"


def test_host_red_propagated_to_integral_not_counted_twice_without_independent_check():
    data = args("deploy")
    data["receipt"] = raw_receipt(data, typed.DEPLOY, deployment_phases={
        "integral_audit": {"state": "BLOQUEADO", "reason": "HOST_PROCEDURE_INCOMPLETE", "checks": {}}})
    result = observe(**data, registry=REGISTRY)
    assert result["input_failures"] == 1
    assert result["groups"][0]["classification"] == "REGISTRY_MATCH_REVIEW_REQUIRED"
    assert result["workflow_observation"]["coverage"][1]["receipt_state"] == "BLOQUEADO"


@pytest.mark.parametrize("audit", [{"state": "VALIDADO_RUNTIME", "checks": {"isolated_replay": False}},
                                  {"state": "BLOQUEADO", "checks": {"isolated_replay": 0}},
                                  {"state": "BLOQUEADO", "checks": []}])
def test_contradictory_audit_rejected(audit):
    data = args("deploy")
    data["receipt"] = raw_receipt(data, typed.DEPLOY, state="VALIDADO_RUNTIME",
                                 deployment_phases={"integral_audit": audit})
    with pytest.raises(rca.UnsafeRCAInput):
        observe(**data, registry=REGISTRY)


def test_cli_missing_receipt_returns_explicit_scope_without_go(tmp_path, capsys):
    data = args()
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps(data["jobs"]))
    assert main(["--kind", "predeploy", "--run", "10", "--attempt", "2", "--jobs", str(jobs),
                 "--receipt", str(tmp_path / "missing.json"), "--source", data["source"],
                 "--tree", data["tree"], "--job-head", data["job_head_sha"],
                 "--image", data["image"]]) == 0
    result = json.loads(capsys.readouterr().out)
    obs = result["workflow_observation"]
    assert result["status"] == "NO_VERIFICADO" and obs["run_conclusion"] == "NOT_OBSERVED"
    assert obs["coverage"] == [{"receipt_scope": "CODE_TESTS", "receipt_state": "NOT_OBSERVED"}]
    assert obs["identity"] is None and not (result["auto_merge"] or result["auto_deploy"] or result["auto_trade"])


@pytest.mark.parametrize("audit,expected", [(None, "NOT_OBSERVED"),
    ({"state": "NO_VERIFICADO"}, "NO_VERIFICADO"),
    ({"state": "VALIDADO_RUNTIME", "checks": dict.fromkeys(sorted(typed.INTEGRAL_CHECKS), True)},
     "VALIDADO_RUNTIME")])
def test_deploy_empty_incidents_still_has_distinct_receipt_scope(audit, expected):
    data = args("deploy")
    phases = {"integral_audit": audit} if audit is not None else {}
    data["receipt"] = raw_receipt(data, typed.DEPLOY, state="VALIDADO_RUNTIME", deployment_phases=phases)
    result = observe(**data, registry=REGISTRY)
    assert result["input_failures"] == 0
    obs = result["workflow_observation"]
    assert obs["coverage"][1]["receipt_state"] == expected
    assert obs["run_conclusion"] == "NOT_OBSERVED"
    assert obs["receipt_identity_status"] == "LOCAL_RECEIPT_BOUND"
    assert obs["artifact_authentication"] == "NOT_ATTESTED_BY_BRIDGE"



@pytest.mark.parametrize("checks", [
    None, {}, {"isolated_replay": True},
    {**dict.fromkeys(sorted(typed.INTEGRAL_CHECKS), True), "isolated_replay": False},
    {**dict.fromkeys(sorted(typed.INTEGRAL_CHECKS), True), "isolated_replay": 1},
    {**dict.fromkeys(sorted(typed.INTEGRAL_CHECKS), True), "unrecognized": True},
])
def test_integral_validated_requires_exact_six_boolean_true_checks(checks):
    data = args("deploy")
    row = {"state": "VALIDADO_RUNTIME"}
    if checks is not None:
        row["checks"] = checks
    data["receipt"] = raw_receipt(data, typed.DEPLOY, state="VALIDADO_RUNTIME",
                                  deployment_phases={"integral_audit": row})
    with pytest.raises(rca.UnsafeRCAInput):
        observe(**data, registry=REGISTRY)


@pytest.mark.parametrize("physical_state", ["BLOQUEADO", "NO_VERIFICADO", "DESPLEGADO"])
def test_integral_validated_requires_root_receipt_also_validated(physical_state):
    data = args("deploy")
    data["receipt"] = raw_receipt(data, typed.DEPLOY, state=physical_state,
                                  deployment_phases={"integral_audit": {
                                      "state": "VALIDADO_RUNTIME",
                                      "checks": dict.fromkeys(sorted(typed.INTEGRAL_CHECKS), True)}})
    with pytest.raises(rca.UnsafeRCAInput):
        observe(**data, registry=REGISTRY)


@pytest.mark.parametrize("audit_state", ["BLOQUEADO", "NO_VERIFICADO"])
def test_integral_six_true_checks_contradict_non_success_state(audit_state):
    data = args("deploy")
    data["receipt"] = raw_receipt(data, typed.DEPLOY, state="VALIDADO_RUNTIME",
                                  deployment_phases={"integral_audit": {
                                      "state": audit_state,
                                      "checks": dict.fromkeys(sorted(typed.INTEGRAL_CHECKS), True)}})
    with pytest.raises(rca.UnsafeRCAInput):
        observe(**data, registry=REGISTRY)


def test_partial_non_success_scope_never_claims_integral_validated_or_cause():
    data = args("deploy")
    for audit_state in ("BLOQUEADO", "NO_VERIFICADO"):
        data["receipt"] = raw_receipt(data, typed.DEPLOY, state="VALIDADO_RUNTIME",
                                      deployment_phases={"integral_audit": {
                                          "state": audit_state, "checks": {"isolated_replay": True}}})
        result = observe(**data, registry=REGISTRY)
        assert result["workflow_observation"]["coverage"][1]["receipt_state"] == audit_state
        assert result["confirmed_rca_count"] == 0 and result["go_decision"] == "NO_AUTOMATIC_GO"
        assert not result["auto_deploy"]
        if audit_state == "BLOQUEADO":
            group, = result["groups"]
            assert group["classification"] == "UNKNOWN"
        else:
            assert result["input_failures"] == 0
