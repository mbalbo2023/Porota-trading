"""Offline boundary tests; simulated runner receipts confer no authority."""
from pathlib import Path
import hashlib, json, shutil, subprocess, sys
from unittest.mock import patch
import pytest
from scripts import porota_ci as image, porota_release as release
from scripts import rc6_a14_canonical_route as route
from scripts import rc6_a14_prior_acquisition as acquisition
from scripts import rc6_a14_prior_archive as prior
from scripts import rc6_a14_provisioner_supplement as supplement

ROOT = Path(__file__).resolve().parents[1]
ROUTE_COUNT = route.COUNTS["product"] + 1
IDENTITY = {"source_sha": "a"*40, "source_tree": "b"*40, "image_id": "sha256:"+"c"*64}
MANAGED = {"schema": release.MANAGED_CI_SCHEMA, "repository": release.MANAGED_CI_REPOSITORY,
           "source_sha": IDENTITY["source_sha"], "source_tree": IDENTITY["source_tree"],
           "ci_run_id": 1, "ci_run_attempt": 1, "control_job_id": 2, "product_job_id": 3,
           "predeploy_run_id": 4, "predeploy_run_attempt": 1}


def _route_proof():
    raw = (ROOT / acquisition.CERT).read_bytes()
    mapping = route.parse_plan((ROOT / route.PLAN).read_bytes())["product"]
    history = prior.verify_projection("product", raw, mapping, route.CENSUSES["product"])
    count = ROUTE_COUNT
    return route.complete_current({
        "schema": "rc6.a14.source-ci-route-observation.v1", "role": "product",
        "history_sha": route.HISTORY, "history_tree": route.TREE,
        "historical_count": route.CENSUSES["product"][0], **history,
        "supplemental_provisioner": supplement.acquired_receipt_fields(),
        "routed": count, "full_current": 20+count, "current_selected": 20,
        "route_plan_sha256": route.PLAN_SHA256, "current_execution_verified": False,
        "release_authority": False, "automatic_go": False}, role="product", executed=20)


def _verify(proof, **overrides):
    args = {"plan_sha": route.PLAN_SHA256, "certificate_sha": acquisition.CERT_SHA,
            "executed": 20, "retired": 3, "globally_discovered": 23+ROUTE_COUNT}
    return release.a14_product_receipt(proof, **{**args, **overrides})


def test_exact_primary_and_supplemental_projection_bound_no_authority():
    proof = _route_proof()
    assert _verify(proof) == proof
    assert proof["automatic_go"] is proof["release_authority"] is False
    assert proof["routed"] == 354
    assert proof["supplemental_provisioner"] == supplement.acquired_receipt_fields()


@pytest.mark.parametrize("field,bad", [
    ("role", "control"), ("historic_run_id", 1), ("historic_artifact_sha256", "a"*64),
    ("phase_sha256", "b"*64), ("subtests_sha256", "c"*64), ("node_census_sha256", "d"*64),
    ("full_current", 20), ("current_selected", 19), ("current_executed", 19),
    ("prior_historical_executed", False), ("routed", 0), ("historical_count", 658),
    ("current_execution_verified", False), ("automatic_go", True), ("release_authority", True),
    ("unreviewed_supplemental", True), ("supplemental_provisioner", {}), ("routed", 353)])
def test_malformed_current_route_cannot_become_release_receipt(field, bad):
    with pytest.raises(ValueError, match="A14_IMAGE"):
        _verify({**_route_proof(), field: bad})


@pytest.mark.parametrize("changes", [
    {"plan_sha": None}, {"certificate_sha": None}, {"plan_sha": "a"*64},
    {"certificate_sha": "b"*64}, {"globally_discovered": 23}, {"retired": 4},
    {"executed": 21}])
def test_exact_bundle_identity_and_route_algebra_required(changes):
    with pytest.raises(ValueError, match="A14_IMAGE"):
        _verify(_route_proof(), **changes)


def test_legacy_no_route_and_no_injected_archive():
    assert _verify(None, plan_sha=None, certificate_sha=None, globally_discovered=23) is None
    with pytest.raises(ValueError, match="A14_IMAGE"):
        _verify(None, plan_sha=None, globally_discovered=23)
    with pytest.raises(ValueError, match="A14_IMAGE"):
        _verify(_route_proof(), plan_sha=None, certificate_sha=None, globally_discovered=23)


@pytest.mark.parametrize("field,bad", [("historic_run_id", 1), ("historic_job_id", 1),
    ("historic_artifact_id", 1), ("archive_sha256", "0"*64), ("member_sha256", "0"*64),
    ("old_node_sha256", "0"*64), ("current_node_sha256", "0"*64),
    ("parent_count", 13), ("subtest_count", 0), ("phase_sha256", "0"*64),
    ("subtests_sha256", "0"*64), ("automatic_go", True), ("release_authority", True)])
def test_supplemental_exact_receipt_is_mandatory(field,bad):
    proof=_route_proof(); proof["supplemental_provisioner"]={**proof["supplemental_provisioner"],field:bad}
    with pytest.raises(ValueError,match="A14_IMAGE"):
        _verify(proof)
    old=_route_proof();old.pop("supplemental_provisioner");old["routed"]=353;old["full_current"]=373
    with pytest.raises(ValueError,match="A14_IMAGE"):
        _verify(old,globally_discovered=376)


def _private_archive(tmp_path):
    archive=tmp_path/"a14-prior-product.json"
    archive.write_bytes((ROOT/acquisition.CERT).read_bytes());archive.chmod(0o600)
    member=archive.with_name(supplement.ACQUIRED_MEMBER_NAME)
    raw=(ROOT/"tests/fixtures/rc6_a14_provisioner_official_member_18441744004.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest()==supplement.OFFICIAL["member_sha256"]
    member.write_bytes(raw);member.chmod(0o600)
    return archive


def _runner():
    return {"status": "GREEN_QUORUM_OFFLINE_ONLY", "source_sha": IDENTITY["source_sha"],
            "source_tree_sha": IDENTITY["source_tree"], "shards": 16, "execution_workers": 2,
            "ci_activated": False, "automatic_go": False, "runtime_authority": False,
            "discovered": 20, "executed": 20, "globally_discovered": 20+ROUTE_COUNT,
            "retired": [], "retired_testcases": 0, "collection_sha256": "e"*64,
            "phase_elapsed_ms": {"collect": 1, "parallel_test": 2, "quorum": 1},
            "worker_isolation": "PRIVATE_CHECKOUT_PER_WORKER",
            "sdk_partition": {"schema": "rc6.ci.sdk-partition.v1", "discovery_scope_verified": "ARCHIVE_DISCOVERY_ONLY",
             "active_scope_verified": "SDK_ABSENT", "archive_scope_verified": "PINNED_OFFHOST_OVERLAY_ONLY",
             "active_collected_executed": 15, "archive_collected_executed": 5,
             "focused_archive_collected_executed": 2, "policy_sha256": "1"*64,
             "active_collection_sha256": "2"*64, "archive_collection_sha256": "3"*64,
             "focused_archive_sha256": "4"*64},
            "a14_route": _route_proof()}


def test_image_requires_and_forwards_exact_archive_then_checks_real_runner_contract(tmp_path):
    output = tmp_path / "receipt.json"
    archive = _private_archive(tmp_path)
    with patch.object(image, "_image_worker_count", return_value=2), \
         patch.object(image, "_cgroup_oom_kills", return_value=0), \
         patch("scripts.rc6_ci_parallel_runner.run", return_value=_runner()) as runner:
        receipt = image._governed_serial_shard_tests(ROOT, output, IDENTITY, {}, managed_ci=MANAGED,
                                                     a14_archive=archive)
    assert receipt["status"] == "PASS"  # predicate only; mocked runner
    assert receipt["a14_route"] == _route_proof()
    assert receipt["automatic_deploy"] is False
    assert runner.call_args.kwargs["a14_archive"] == archive
    assert runner.call_args.kwargs["governed_concurrent"] is True
    assert receipt == json.loads(output.read_text())


@pytest.mark.parametrize("condition", ["missing", "serial", "tampered", "no_management", "missing_proof", "sdk_bad", "oom",
                                                   "supplement_missing", "supplement_changed", "supplement_mode", "supplement_symlink", "supplement_wrong_owner", "supplement_proof"])
def test_image_fails_closed_before_or_after_runner(tmp_path, condition):
    archive = _private_archive(tmp_path)
    proof = _runner()
    workers = 2
    managed = MANAGED
    counters = [0, 0]
    if condition == "missing":
        archive = None
    if condition == "serial":
        workers = 1
    if condition == "tampered":
        archive = tmp_path / "tampered.json"
        archive.write_bytes((ROOT / acquisition.CERT).read_bytes() + b" ")
    if condition.startswith("supplement_") and condition!="supplement_proof":
        member=archive.with_name(supplement.ACQUIRED_MEMBER_NAME)
        if condition=="supplement_missing":member.unlink()
        elif condition=="supplement_changed":member.write_bytes(member.read_bytes()+b" ")
        elif condition=="supplement_mode":member.chmod(0o644)
        elif condition=="supplement_symlink":
            target=tmp_path/"alias_target";member.rename(target);member.symlink_to(target)
    elif condition == "supplement_proof":
        proof["a14_route"]["supplemental_provisioner"]["parent_count"]=13
    if condition == "no_management":
        managed = None
    if condition == "missing_proof":
        proof.pop("a14_route")
    if condition == "sdk_bad":
        proof["sdk_partition"]["archive_scope_verified"] = "NO_VERIFICADO"
    if condition == "oom":
        counters = [0, 1]
    import os
    wrong_uid=(os.getuid()+1 if condition=="supplement_wrong_owner" else os.getuid())
    with patch.object(supplement.os, "getuid", return_value=wrong_uid), \
         patch.object(image, "_image_worker_count", return_value=workers), \
         patch.object(image, "_cgroup_oom_kills", side_effect=counters), \
         patch("scripts.rc6_ci_parallel_runner.run", return_value=proof) as runner:
        receipt = image._governed_serial_shard_tests(ROOT, tmp_path / "receipt.json", IDENTITY, {},
                                                     managed_ci=managed, a14_archive=archive)
    assert receipt["status"] == "FAIL"
    assert "a14_route" not in receipt
    assert "managed_ci" not in receipt
    if condition in ("missing", "serial", "tampered", "no_management", "supplement_missing",
                      "supplement_changed", "supplement_mode", "supplement_symlink", "supplement_wrong_owner"):
        runner.assert_not_called()


def test_release_gate_matches_image_quorum_and_rejects_forged_route(tmp_path):
    code = {"schema": "porota.code-tests.v1", "status": "PASS", **IDENTITY,
            "collected": 20, "executed": 20, "failed": 0, "errors": 0, "skipped": 0,
            "execution_workers": 2, "runner_mode": "GOVERNED_EXACT_PRIVATE_SHARDS",
            "worker_isolation": "PRIVATE_CHECKOUT_PER_WORKER", "cgroup_oom_kill_delta": 0,
            "cgroup_oom_status": "NO_OOM_KILL_EVENT_OBSERVED", "phase_elapsed_ms": _runner()["phase_elapsed_ms"],
            "shards": 16, "automatic_deploy": False, "collection_sha256": "e"*64,
            "globally_discovered": 20+ROUTE_COUNT, "retired": [], "retired_testcases": 0,
            "managed_ci": MANAGED, "sdk_partition": _runner()["sdk_partition"], "a14_route": _route_proof()}
    functional = {"schema": "porota.functional.v1", "status": "PASS", **IDENTITY,
                  "paper_mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "order_routes_blocked": True,
                  "sqlite_integrity": "ok", "http": {"/health": 200, "/api/dashboard/truth": 200}}
    (tmp_path/"functional.json").write_text(json.dumps(functional))
    options = {"sdk_policy_sha": code["sdk_partition"]["policy_sha256"], "managed_selected": True,
               "a14_plan_sha": route.PLAN_SHA256, "a14_certificate_sha": acquisition.CERT_SHA}
    identity = {**IDENTITY, "build_run_id": 4, "build_run_attempt": 1}
    for altered in (None, {**code["a14_route"], "phase_sha256": "0"*64}):
        if altered is None:
            (tmp_path/"code-tests.json").write_text(json.dumps(code))
            release._verify_receipts(tmp_path, identity, **options)
        else:
            (tmp_path/"code-tests.json").write_text(json.dumps({**code, "a14_route": altered}))
            with pytest.raises(ValueError, match="A14_IMAGE"):
                release._verify_receipts(tmp_path, identity, **options)


def test_host_verifier_stdlib_closure_and_exact_source_members(tmp_path):
    # Real source members, extracted/staged with no .git, third-party packages,
    # image/Docker or production access. This does not authenticate a release.
    from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths
    closure=release.A14_SOURCE_CLOSURE|{release.A14_PLAN_PATH,release.A14_CERT_PATH}
    assert set(select_bundle_paths(closure))==closure
    stage=tmp_path/"source";rows={}
    for name in closure:
        original=ROOT/name;target=stage/name;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(original,target);raw=target.read_bytes()
        rows[name]={"path":name,"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}
    # Test-only receipt geometry uses exact sealed source metadata (no authority).
    payload=tmp_path/"geometry.json";payload.write_text(json.dumps({"members":rows,"proof":_route_proof()}))
    script="""import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from scripts import porota_release as r
x=json.loads(Path(sys.argv[2]).read_bytes())
r._verify_a14_bundle_closure(x['members'])
assert r.a14_product_receipt(x['proof'],plan_sha=x['members'][r.A14_PLAN_PATH]['sha256'],certificate_sha=x['members'][r.A14_CERT_PATH]['sha256'],executed=20,retired=3,globally_discovered=377)==x['proof']
"""
    cmd=[sys.executable,"-I","-S","-B","-c",script,str(stage),str(payload)]
    good=subprocess.run(cmd,capture_output=True,text=True,check=False)
    assert good.returncode==0,good.stderr
    module=stage/"scripts/rc6_a14_provisioner_supplement.py"
    raw=module.read_bytes();module.write_bytes(raw+b"\n")
    bad=subprocess.run(cmd,capture_output=True,text=True,check=False)
    assert bad.returncode!=0 and "A14_IMAGE_BUNDLE_SOURCE_DRIFT" in bad.stderr
    module.write_bytes(raw)
    x=json.loads(payload.read_bytes());x["members"].pop("scripts/rc6_a14_provisioner_supplement.py");payload.write_text(json.dumps(x))
    bad=subprocess.run(cmd,capture_output=True,text=True,check=False)
    assert bad.returncode!=0 and "A14_IMAGE_BUNDLE_CLOSURE" in bad.stderr


def test_exact_predeploy_inverse_keeps_old_role_and_rejects_mutations():
    from copy import deepcopy
    from scripts import rc6_a14_predeploy_workflow_transition as transition
    from scripts import rc6_workflow_authority_guard as guard
    import yaml
    raw=(ROOT/transition.WORKFLOW).read_bytes()
    current=guard._ancestor_boundary_v3_yaml_bytes(raw)
    old=guard._ancestor_boundary_v3_yaml_bytes(transition.project_raw(raw))
    assert transition.project_semantic(current)==old
    assert transition.digest(transition.project_raw(raw))==transition.PREVIOUS_RAW
    assert transition.semantic(old)==transition.PREVIOUS_SEM
    guard._managed_role("EXACT_PREDEPLOY",current)
    guard._managed_role("EXACT_PREDEPLOY",old)
    for changed in (raw+b"\n",raw.replace(b"1000:1000:600:1",b"1000:1000:644:1",1),
                    raw.replace(b'readonly")',b'readwrite")',1),
                    raw.replace(b".a14_route.routed == 354",b".a14_route.routed == 353",1)):
        assert changed!=raw
        with pytest.raises(ValueError):transition.project_raw(changed)
    for change in ("permissions","skip","token","mount"):
        doc=deepcopy(current);gate=doc["jobs"]["artifact-gate"];steps=gate["steps"]
        if change=="permissions":gate["permissions"]["actions"]="write"
        elif change=="skip":steps[transition.ADDITIONS[1][0]]["continue-on-error"]=True
        elif change=="token":steps[transition.ADDITIONS[1][0]]["env"]["RC6_A14_SUPPLEMENT_TOKEN"]="${{ secrets.REPLACED }}"
        else:
            step=next(s for s in steps if s['name']=="Test code and actual PAPER HTTP behavior on the same image")
            step['run']=step['run'].replace("dst=/run/a14-provisioner-supplement.json,readonly","dst=/run/a14-provisioner-supplement.json")
        with pytest.raises(ValueError):transition.project_semantic(doc)
        with pytest.raises(guard.WorkflowAuthorityRed):guard._managed_role("EXACT_PREDEPLOY",doc)
