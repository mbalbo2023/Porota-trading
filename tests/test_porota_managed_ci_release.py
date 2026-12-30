"""Managed control-coordinate binding: synthetic CI proofs, no network or Docker."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from scripts import porota_ci as ci
from scripts import porota_release as release
from scripts import rc6_dual_suite_plan as dual
from scripts import rc6_ci_parallel_runner as shard_runner
from scripts.porota_build_deploy_bundle_v2 import build_bundle
from tests.test_porota_release import _tar


MANAGED = b"deployment:\n  release_authority_state: CONFIGURED_MAIN\n  release_provenance_mode: GITHUB_MANAGED_V1\n"
HOLD = b"deployment:\n  release_authority_state: SOURCE_BRIDGE_HOLD\n"
POLICY = "ops/policy/porota-policy.yaml"
SDK_POLICY = "ops/policy/sdk-archive-tests.json"
IDENTITY = {"source_sha": "a"*40, "source_tree": "b"*40, "image_id": "sha256:"+"c"*64}


def managed(identity=IDENTITY):
    return {"schema": "rc6.managed-ci.v1", "repository": "mbalbo2023/Porota-trading",
            "source_sha": identity["source_sha"], "source_tree": identity["source_tree"],
            "ci_run_id": 70, "ci_run_attempt": 1, "control_job_id": 101,
            "product_job_id": 102, "predeploy_run_id": 71, "predeploy_run_attempt": 1}


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True)+"\n")


@pytest.fixture
def governed(tmp_path, monkeypatch):
    root = tmp_path/"source"
    policy = root/POLICY
    policy.parent.mkdir(parents=True)
    policy.write_bytes(MANAGED)
    managed_path = tmp_path/"managed.json"
    write_json(managed_path, managed())
    output = tmp_path/"code-tests.json"
    # Exact image branch, with synthetic roots and shard proof; no Docker.
    monkeypatch.setattr(ci, "__file__", str(root/"scripts/porota_ci.py"))
    monkeypatch.setenv("POROTA_BUILD_SHA", IDENTITY["source_sha"])
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", IDENTITY["source_tree"])
    monkeypatch.setattr(ci, "_policy", lambda _: ([], {}))
    monkeypatch.setattr(dual, "release_receipt_blocked", lambda _: True)
    monkeypatch.setattr(ci, "_cgroup_oom_kills", lambda: 0)
    proof = {"status": "GREEN_QUORUM_OFFLINE_ONLY", "source_sha": IDENTITY["source_sha"],
             "source_tree_sha": IDENTITY["source_tree"], "shards": 16, "execution_workers": 1,
             "ci_activated": False, "automatic_go": False, "runtime_authority": False,
             "discovered": 16, "executed": 16, "globally_discovered": 16,
             "retired": [], "retired_testcases": 0, "collection_sha256": "a"*64,
             "sdk_partition": {"schema": "rc6.ci.sdk-partition.v1", "policy_sha256": "b"*64,
                  "active_collection_sha256": "c"*64, "archive_collection_sha256": "d"*64,
                  "focused_archive_sha256": "e"*64, "active_collected_executed": 12,
                  "archive_collected_executed": 4, "focused_archive_collected_executed": 3,
                  "discovery_scope_verified": "ARCHIVE_DISCOVERY_ONLY",
                  "active_scope_verified": "SDK_ABSENT",
                  "archive_scope_verified": "PINNED_OFFHOST_OVERLAY_ONLY"}}
    return root, policy, managed_path, output, proof


def test_managed_pass_attaches_exact_receipt_only_after_governed_quorum(governed, monkeypatch):
    root, _, path, output, proof = governed
    seen = []
    def run(*args, **kwargs):
        assert json.loads(output.read_text())["status"] == "FAIL"
        seen.append(args)
        return proof
    monkeypatch.setattr(shard_runner, "run", run)
    result = ci.run_code_tests(root, output, IDENTITY, managed_ci_receipt=path)
    assert result["status"] == "PASS" and result["managed_ci"] == managed()
    assert result["runner_mode"] == "GOVERNED_EXACT_SERIAL_SHARDS"
    assert seen == [(IDENTITY["source_sha"], IDENTITY["source_tree"])]
    assert json.loads(output.read_text()) == result
    assert result["automatic_deploy"] is False


@pytest.mark.parametrize("defect", ["missing", "malformed", "duplicate", "symlink", "extra",
     "wrong_repo", "wrong_sha", "wrong_tree", "bool_id", "repeat_attempt", "same_role",
     "same_run", "predeploy_repeat", "legacy_hold", "outside_image", "oversize", "malformed_policy"])
def test_managed_input_fail_closed_before_product_runner(governed, monkeypatch, defect):
    root, policy, path, output, _ = governed
    row = managed()
    if defect == "missing":
        path = None
    elif defect == "malformed":
        path.write_text("PRIVATE_RAW bad json")
    elif defect == "oversize":
        path.write_bytes(b" "*4097)
    elif defect == "malformed_policy":
        policy.write_bytes(MANAGED+b"other: [PRIVATE_RAW\n")
    elif defect == "duplicate":
        path.write_text(json.dumps(row)[:-1]+', "repository": "mbalbo2023/Porota-trading"}')
    elif defect == "symlink":
        target = path.with_suffix(".target")
        path.rename(target)
        path.symlink_to(target)
    elif defect == "legacy_hold":
        policy.write_bytes(HOLD)
    elif defect == "outside_image":
        monkeypatch.delenv("POROTA_BUILD_SHA")
    else:
        key, value = {"extra": ("unexpected", "PRIVATE_RAW"),
                      "wrong_repo": ("repository", "other/repo"),
                      "wrong_sha": ("source_sha", "f"*40), "wrong_tree": ("source_tree", "f"*40),
                      "bool_id": ("control_job_id", True), "repeat_attempt": ("ci_run_attempt", 2),
                      "same_role": ("product_job_id", row["control_job_id"]),
                      "same_run": ("predeploy_run_id", row["ci_run_id"]),
                      "predeploy_repeat": ("predeploy_run_attempt", 2)}[defect]
        row[key] = value
        write_json(path, row)
    def must_not_run(*_, **__):
        pytest.fail("unverified managed admission reached product runner")
    monkeypatch.setattr(shard_runner, "run", must_not_run)
    result = ci.run_code_tests(root, output, IDENTITY, managed_ci_receipt=path)
    assert result["status"] == "FAIL"
    assert "managed_ci" not in result
    assert "PRIVATE_RAW" not in output.read_text()


def test_governed_product_red_does_not_carry_managed_coordinates(governed, monkeypatch):
    root, _, path, output, proof = governed
    proof["executed"] -= 1
    monkeypatch.setattr(shard_runner, "run", lambda *_, **__: proof)
    result = ci.run_code_tests(root, output, IDENTITY, managed_ci_receipt=path)
    assert result["status"] == "FAIL" and "managed_ci" not in result


def test_governed_missing_collection_digest_cannot_attach_managed_coordinates(governed, monkeypatch):
    root, _, path, output, proof = governed
    proof["collection_sha256"] = "0"*64
    monkeypatch.setattr(shard_runner, "run", lambda *_, **__: proof)
    result = ci.run_code_tests(root, output, IDENTITY, managed_ci_receipt=path)
    assert result["status"] == "FAIL" and "managed_ci" not in result


def test_legacy_hold_is_unchanged(governed, monkeypatch):
    root, policy, _, output, _ = governed
    policy.write_bytes(HOLD)
    result = ci.run_code_tests(root, output, IDENTITY)
    assert result["status"] == "FAIL"
    assert result["runner_phase"] == "DUAL_SUITE_RELEASE_CONTROL_RECEIPT_REQUIRED"
    assert "managed_ci" not in result


@pytest.mark.parametrize("policy", [
    MANAGED.replace(b"CONFIGURED_MAIN", b"SOURCE_BRIDGE_HOLD"),
    MANAGED.replace(b"GITHUB_MANAGED_V1", b"GITHUB_MANAGED_V2"),
    MANAGED+b"  release_provenance_mode: GITHUB_MANAGED_V1\n",
    MANAGED+b"deployment:\n  release_authority_state: CONFIGURED_MAIN\n",
    MANAGED.replace(b"  release_provenance_mode", b'  "release_provenance_mode"'),
    MANAGED.replace(b"deployment:", b"archive:"),
    MANAGED.replace(b"  release_provenance_mode", b"    release_provenance_mode"),
    b"deployment:\n    release_authority_state: CONFIGURED_MAIN\n    release_provenance_mode: GITHUB_MANAGED_V1\n",
])
def test_mode_selection_is_canonical_and_fail_closed(policy):
    with pytest.raises(ValueError):
        release.managed_ci_policy(policy)


def test_mode_selection_distinguishes_managed_and_historical():
    assert release.managed_ci_policy(MANAGED) is True
    assert release.managed_ci_policy(HOLD) is False
    assert release.managed_ci_policy(None) is False


def write_release_fixture(tmp_path, policy=MANAGED, *, defect=None):
    repo, output = tmp_path/"repo", tmp_path/"release"
    repo.mkdir()
    output.mkdir()
    (repo/"app.py").write_text("answer = 42\n")
    (repo/POLICY).parent.mkdir(parents=True)
    (repo/POLICY).write_bytes(policy)
    sdk_bytes = b"{}\n"
    (repo/SDK_POLICY).write_bytes(sdk_bytes)
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=CI", "-c", "user.email=ci@example.invalid", "commit", "-qm", "fixture")
    identity = {"source_sha": git("rev-parse","HEAD"), "source_tree": git("rev-parse","HEAD^{tree}")}
    config = json.dumps({"config": {"Env": ["POROTA_BUILD_SHA="+identity["source_sha"],
                         "POROTA_CANDIDATE_TREE_SHA="+identity["source_tree"]]}}).encode()
    digest = hashlib.sha256(config).hexdigest()
    identity["image_id"] = "sha256:"+digest
    _tar(output/"porota-predeploy-image.tar.gz",
         {"manifest.json": json.dumps([{"Config":digest+".json","Layers":[]}]).encode(),
          digest+".json": config})
    build_bundle(repo, output/"porota-deploy-bundle-v2.tgz",
                 output/"porota-deploy-bundle-v2-manifest.json")
    row = managed(identity)
    code = {**identity, "schema":"porota.code-tests.v1", "status":"PASS",
         "runner_mode":"GOVERNED_EXACT_SERIAL_SHARDS", "collection_sha256":"f"*64,
         "shards":16, "execution_workers":1, "globally_discovered":16, "retired_testcases":0,
         "automatic_deploy":False, "retired":[], "collected":16, "executed":16,
         "failed":0, "errors":0, "skipped":0,
         "sdk_partition":{"schema":"rc6.ci.sdk-partition.v1",
              "policy_sha256":hashlib.sha256(sdk_bytes).hexdigest(),
              "active_collection_sha256":"c"*64,"archive_collection_sha256":"d"*64,
              "focused_archive_sha256":"e"*64,"active_collected_executed":12,
              "archive_collected_executed":4,"focused_archive_collected_executed":3,
              "discovery_scope_verified":"ARCHIVE_DISCOVERY_ONLY",
              "active_scope_verified":"SDK_ABSENT","archive_scope_verified":"PINNED_OFFHOST_OVERLAY_ONLY"},
         "managed_ci":row}
    if defect == "missing":
        code.pop("managed_ci")
    elif defect == "wrong_run":
        row["predeploy_run_id"] = 72
    elif defect == "wrong_attempt":
        row["predeploy_run_attempt"] = 2
    elif defect == "wrong_sha":
        row["source_sha"] = "f"*40
    elif defect == "wrong_tree":
        row["source_tree"] = "f"*40
    elif defect == "extra":
        row["authenticated"] = True
    elif defect == "ungoverned":
        code["runner_mode"] = "UNMANAGED"
    elif defect == "retirement_mismatch":
        code["globally_discovered"] = 17
    write_json(output/"code-tests.json", code)
    write_json(output/"functional.json", {**identity, "schema":"porota.functional.v1", "status":"PASS",
        "paper_mode":"PRODUCTION_PAPER", "real_orders_sent":0, "order_routes_blocked":True,
        "sqlite_integrity":"ok", "http":{"/health":200,"/api/dashboard/truth":200}})
    return repo, output, identity


def create(repo, output, identity):
    return release.create_release(output, repo, image_id=identity["image_id"],
                                  image_size_bytes=123, run_id=71, run_attempt=1)


def test_managed_release_same_six_members_and_guest_checks_bundle_selection(tmp_path):
    repo, output, identity = write_release_fixture(tmp_path)
    doc = create(repo, output, identity)
    assert len(list(output.iterdir())) == 6
    assert set(doc["members"]) == release.MEMBERS
    assert release.verify_release(output, expected_sha=identity["source_sha"],
                 expected_tree=identity["source_tree"], expected_image_id=identity["image_id"]) == doc
    # Recompute the outer member digest with altered code evidence. Host
    # still rejects: the verified bundle selects managed provenance.
    code_path = output/"code-tests.json"
    code = json.loads(code_path.read_text())
    del code["managed_ci"]
    write_json(code_path, code)
    raw = code_path.read_bytes()
    doc["members"]["code-tests.json"] = {"sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw)}
    write_json(output/"release.json", doc)
    with pytest.raises(ValueError, match="MANAGED"):
        release.verify_release(output, expected_sha=identity["source_sha"],
                     expected_tree=identity["source_tree"])


@pytest.mark.parametrize("defect", ["missing","wrong_run","wrong_attempt","wrong_sha",
                                  "wrong_tree","extra","ungoverned","retirement_mismatch"])
def test_managed_release_rejects_missing_or_unbound_coordinates(tmp_path, defect):
    repo, output, identity = write_release_fixture(tmp_path, defect=defect)
    with pytest.raises(ValueError, match="MANAGED"):
        create(repo, output, identity)
    assert not (output/"release.json").exists()


def test_managed_receipt_cannot_make_legacy_release_authoritative(tmp_path):
    repo, output, identity = write_release_fixture(tmp_path, policy=HOLD)
    with pytest.raises(ValueError, match="MANAGED"):
        create(repo, output, identity)


def private_parallel_proof(proof):
    proof.update(execution_workers=2, worker_isolation="PRIVATE_CHECKOUT_PER_WORKER",
                 phase_elapsed_ms={"collect": 12, "parallel_test": 34, "quorum": 5})
    return proof


def test_managed_two_worker_exact_quorum_attaches_private_evidence(governed, monkeypatch):
    root, _, path, output, proof = governed
    monkeypatch.setattr(ci, "_image_worker_count", lambda *_: 2)
    def run(*args, **kwargs):
        assert kwargs["max_workers"] == 2 and kwargs["governed_concurrent"] is True
        assert kwargs["shard_count"] == 16 and kwargs["sdk_profiles"] is True
        kwargs["progress"]("SHARD_RUNNING", 0, 0)
        assert json.loads(output.read_text())["status"] == "FAIL"
        return private_parallel_proof(proof)
    monkeypatch.setattr(shard_runner, "run", run)
    result = ci.run_code_tests(root, output, IDENTITY, managed_ci_receipt=path)
    assert result["status"] == "PASS"
    assert result["runner_mode"] == "GOVERNED_EXACT_PRIVATE_SHARDS"
    assert result["execution_workers"] == 2 and result["cgroup_oom_kill_delta"] == 0
    assert result["managed_ci"] == managed()
    assert release._exact_governed_worker_receipt(result) is True


@pytest.mark.parametrize("defect", ["oom", "oom_missing", "shared", "workers", "phase", "incomplete"])
def test_parallel_managed_image_gate_rejects_incomplete_evidence(governed, monkeypatch, defect):
    root, _, path, output, proof = governed
    monkeypatch.setattr(ci, "_image_worker_count", lambda *_: 2)
    private_parallel_proof(proof)
    if defect == "oom":
        values = iter([0, 1])
        monkeypatch.setattr(ci, "_cgroup_oom_kills", lambda: next(values))
    elif defect == "oom_missing":
        values = iter([0, None])
        monkeypatch.setattr(ci, "_cgroup_oom_kills", lambda: next(values))
    elif defect == "shared":
        proof["worker_isolation"] = "SHARED"
    elif defect == "workers":
        proof["execution_workers"] = 1
    elif defect == "phase":
        proof["phase_elapsed_ms"]["parallel_test"] = -1
    else:
        proof["executed"] = 15
    monkeypatch.setattr(shard_runner, "run", lambda *args, **kwargs: proof)
    result = ci.run_code_tests(root, output, IDENTITY, managed_ci_receipt=path)
    assert result["status"] == "FAIL"
    assert "managed_ci" not in result


def test_private_parallel_release_receipt_is_verified_end_to_end(tmp_path):
    repo, output, identity = write_release_fixture(tmp_path)
    code_path = output/"code-tests.json"
    code = json.loads(code_path.read_text())
    code.update(runner_mode="GOVERNED_EXACT_PRIVATE_SHARDS", execution_workers=2,
                worker_isolation="PRIVATE_CHECKOUT_PER_WORKER", cgroup_oom_kill_delta=0,
                cgroup_oom_status="NO_OOM_KILL_EVENT_OBSERVED",
                phase_elapsed_ms={"collect": 12, "parallel_test": 34, "quorum": 5})
    write_json(code_path, code)
    doc = create(repo, output, identity)
    assert release.verify_release(output, expected_sha=identity["source_sha"],
                 expected_tree=identity["source_tree"], expected_image_id=identity["image_id"]) == doc
    code["cgroup_oom_kill_delta"] = 1
    write_json(code_path, code)
    raw = code_path.read_bytes()
    doc["members"]["code-tests.json"] = {"sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw)}
    write_json(output/"release.json", doc)
    with pytest.raises(ValueError, match="MANAGED_CI_PRODUCT_QUORUM"):
        release.verify_release(output, expected_sha=identity["source_sha"],
                 expected_tree=identity["source_tree"], expected_image_id=identity["image_id"])


@pytest.mark.parametrize("field,wrong", [
    ("execution_workers", 4), ("execution_workers", True), ("runner_mode", "GOVERNED_EXACT_SERIAL_SHARDS"),
    ("worker_isolation", "SHARED"), ("cgroup_oom_kill_delta", False),
    ("cgroup_oom_status", "NO_VERIFICADO"), ("phase_elapsed_ms", {}),
])
def test_private_parallel_release_validator_denies_mismatched_mode_or_proof(field, wrong):
    proof = {"runner_mode":"GOVERNED_EXACT_PRIVATE_SHARDS","execution_workers":2,
             "worker_isolation":"PRIVATE_CHECKOUT_PER_WORKER","cgroup_oom_kill_delta":0,
             "cgroup_oom_status":"NO_OOM_KILL_EVENT_OBSERVED",
             "phase_elapsed_ms":{"collect":12,"parallel_test":34,"quorum":5}}
    assert release._exact_governed_worker_receipt(proof)
    proof[field] = wrong
    assert not release._exact_governed_worker_receipt(proof)


def test_image_worker_count_requires_real_image_capacity(monkeypatch, tmp_path):
    from scripts import rc6_ci_source_product as source
    original = Path.read_text
    def read(path, *args, **kwargs):
        if str(path) == "/sys/fs/cgroup/memory.max":
            return str(6*1024**3)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(source, "observed_source_capacity", lambda: (4, 5*1024**3))
    assert ci._image_worker_count(tmp_path, 0) == 1
    assert ci._image_worker_count(Path("/app"), None) == 1
    assert ci._image_worker_count(Path("/app"), 0) == 2
    monkeypatch.setattr(source, "observed_source_capacity", lambda: (4, 5*1024**3 - 1))
    assert ci._image_worker_count(Path("/app"), 0) == 1
    monkeypatch.setattr(source, "observed_source_capacity", lambda: (1, 6*1024**3))
    assert ci._image_worker_count(Path("/app"), 0) == 1
