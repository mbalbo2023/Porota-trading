"""Actual-source and adversarial static workflow inventory regression tests."""
import json
import hashlib
from pathlib import Path
import shutil

import pytest
import yaml

from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]
PROMOTE = "porota-deploy-v2-promote.yml"
PREDEPLOY = "porota-predeploy-v2.yml"
ROOTLESS = "porota-rootless-host.yml"
REARM = "rc6-paper-rearm.yml"


@pytest.fixture
def repo(tmp_path):
    work = tmp_path / guard.WORKFLOWS
    shutil.copytree(ROOT / guard.WORKFLOWS, work)
    shutil.copyfile(ROOT / ".github/dependabot.yml", tmp_path / ".github/dependabot.yml")
    policy = tmp_path / "ops/policy"
    policy.mkdir(parents=True)
    for name in ("retired-workflows.json", "porota-policy.yaml"):
        shutil.copyfile(ROOT / "ops/policy" / name, policy / name)
    # Exact reviewed compact source HOLD, not simulated active authority.
    return tmp_path


def edit(repo, name, update):
    path = repo / guard.WORKFLOWS / name
    doc = guard._yaml(path)
    update(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


def policy_stage(repo, stage, ref):
    path = repo / "ops/policy/porota-policy.yaml"
    doc = guard._yaml(path)
    doc["deployment"].update(release_authority_state=stage, canonical_release_ref=ref)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))


def check_red(repo, code):
    with pytest.raises(guard.WorkflowAuthorityRed, match=code):
        guard.verify(repo)


def test_exact_real_source_catalog():
    evidence = guard.verify(ROOT)
    assert evidence["catalog_size"] == 7
    assert evidence["compacted"] == 29
    assert evidence["physical_monitor"] == "NO_VERIFICADO"
    assert evidence["retired_count"] >= 164
    assert evidence["remote_exclusivity"] == "NO_VERIFICADO"
    assert evidence["runtime"] == "NO_VERIFICADO"
    assert evidence["automatic_go"] is False


def test_retired_workflow_cannot_reenter_actions_but_history_is_inert(repo):
    manifest = json.loads((repo / "ops/policy/retired-workflows.json").read_text())
    filename = Path(manifest["retired"][0]["path"]).name
    history = repo / "docs/history" / filename
    history.parent.mkdir(parents=True)
    history.write_text("name: inert records\non: workflow_dispatch\n")
    guard.verify(repo)
    shutil.copyfile(history, repo / guard.WORKFLOWS / filename)
    check_red(repo, "RETIRED_REINTRODUCED")


def test_unclassified_mutating_workflow_denied(repo):
    (repo / guard.WORKFLOWS / "unexpected.yaml").write_text(
        "on: workflow_dispatch\npermissions: write-all\njobs: {}\n")
    check_red(repo, "CATALOG_EXACT_MISMATCH")


def test_catalogue_cannot_self_classify_second_promote(repo):
    path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(path.read_text())
    manifest["workflow_catalog"]["unexpected.yml"] = "PROMOTE"
    path.write_text(json.dumps(manifest))
    shutil.copyfile(repo / guard.WORKFLOWS / PROMOTE,
                    repo / guard.WORKFLOWS / "unexpected.yml")
    check_red(repo, "CATALOG_INVALID")


def test_required_workflow_cannot_disappear(repo):
    (repo / guard.WORKFLOWS / REARM).unlink()
    check_red(repo, "CATALOG_EXACT_MISMATCH")


@pytest.mark.parametrize("filename,job", [(PROMOTE,"promote"),(REARM,"intent"),(ROOTLESS,"host")])
def test_owner_ref_gate_cannot_be_weakened(repo, filename, job):
    edit(repo, filename, lambda d: d["jobs"][job].update({"if": "github.actor == 'mbalbo2023'"}))
    check_red(repo, "SOURCE_HOLD_WRITER_DENIED")


@pytest.mark.parametrize("delta", [{"cancel-in-progress": True}, {"group": "per-branch"}, {"cancel-in-progress": 0}])
def test_promote_requires_single_mutex_and_literal_false(repo, delta):
    edit(repo, PROMOTE, lambda d: d["concurrency"].update(delta))
    check_red(repo, "WRITER_MUTEX_INVALID")


def test_promote_not_triggerable_by_push(repo):
    edit(repo, PROMOTE, lambda d: d["on"].update({"push": {"branches": ["main"]}}))
    check_red(repo, "EVENT_SET_INVALID")


@pytest.mark.parametrize("value", [
    "${{ secrets.DO_SSH_KEY }}", "${{ secrets['DO_SSH_KEY'] }}",
    "${{ toJSON(secrets) }}", "${{ secrets[inputs.foo] }}", "${{ secrets.PPI_HISTORY_READONLY_API_KEY }}",
])
def test_host_or_retired_provider_secret_denied_offhost(repo, value):
    edit(repo, "ci.yml", lambda d: d["jobs"]["infrastructure"]["steps"][0].update(env={"SECRET": value}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_host_environment_cannot_be_injected_from_vars(repo):
    edit(repo, PREDEPLOY, lambda d: d["jobs"]["artifact-gate"].update(env={"DO_HOST": "${{ vars.HOST }}"}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_host_secret_denied_before_provenance_step(repo):
    edit(repo, PROMOTE, lambda d: d["jobs"]["promote"]["steps"][0].update(env={"KEY": "${{ secrets.DO_SSH_KEY }}"}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_credentials_are_not_global_to_host_writer_job(repo):
    edit(repo, PROMOTE, lambda d: d["jobs"]["promote"].update(env={"DO_HOST": "${{ secrets.DO_HOST }}"}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_writable_permissions_and_reusable_job_rejected(repo):
    edit(repo, "ci.yml", lambda d: d["permissions"].update(issues="write"))
    check_red(repo, "PERMISSION_DENIED")
    edit(repo, "ci.yml", lambda d: d["permissions"].pop("issues"))
    edit(repo, "ci.yml", lambda d: d["jobs"]["application"].update(uses="./.github/workflows/other.yml"))
    check_red(repo, "REUSABLE_JOB_DENIED")


def test_duplicate_yaml_key_fail_closed(repo):
    path = repo / guard.WORKFLOWS / PROMOTE
    path.write_text(path.read_text() + "\npermissions: write-all\n")
    check_red(repo, "DUPLICATE_OR_INVALID_KEY")


def test_main_configured_requires_all_release_routes_coherent(repo):
    # A mere policy flip cannot activate compact HOLD, even with coherent
    # main name. A separate external authority design must change this guard.
    policy_stage(repo, "CONFIGURED_MAIN", "main")
    check_red(repo, "COMPACT_ACTIVATION_NOT_ADMITTED")


@pytest.mark.parametrize("stage,ref", [
    ("PENDING_CUTOVER", "main"), ("CONFIGURED_MAIN", guard.PRODUCT),
    ("SOURCE_BRIDGE_HOLD", "main"), ("NO_VERIFICADO", None),
])
def test_stage_ref_mismatch_rejects(repo, stage, ref):
    policy_stage(repo, stage, ref)
    check_red(repo, "STAGE_REF_INVALID")


def test_source_bridge_hold_never_admits_host_or_release(repo):
    assert guard.verify(repo)["stage"] == "SOURCE_BRIDGE_HOLD"
    assert guard.verify(repo)["configured_ref"] is None
    edit(repo, PREDEPLOY, lambda d: d["jobs"]["artifact-gate"].update({"if": True}))
    check_red(repo, "SOURCE_HOLD_RELEASE_DENIED")


def test_hold_never_starts_predeploy_on_main_pr(repo):
    assert guard.verify(repo)["configured_ref"] is None
    edit(repo, PREDEPLOY, lambda d: d["on"]["pull_request"].update(branches=["main"]))
    check_red(repo, "SOURCE_HOLD_RELEASE_DENIED")


def test_canonical_ci_does_not_accept_competing_base_refs(repo):
    edit(repo, "ci.yml", lambda d: d["on"]["pull_request"].update(branches=["main", "develop"]))
    check_red(repo, "EVENT_SET_INVALID")


def test_version_updates_cannot_fan_out_during_source_hold(repo):
    path = repo / ".github/dependabot.yml"
    doc = guard._yaml(path)
    doc["updates"][0]["open-pull-requests-limit"] = 3
    path.write_text(yaml.safe_dump(doc))
    check_red(repo, "SOURCE_HOLD_VERSION_UPDATE_FANOUT_DENIED")


def test_hold_cannot_use_expression_that_evaluates_true(repo):
    edit(repo, PROMOTE, lambda d: d["jobs"]["promote"].update({"if": "false || true"}))
    check_red(repo, "SOURCE_HOLD_WRITER_DENIED")


def test_retain_checkpoint_base_and_ci_contexts(repo):
    edit(repo, "checkpoint-attestation.yml", lambda d: d["jobs"]["checkpoint-attestation"]["steps"][0]["with"].update(ref="head"))
    check_red(repo, "CHECKPOINT_TRUST_BOUNDARY")


def test_canary_does_not_reintroduce_pr_fanout(repo):
    edit(repo, "rc6-a386-schedule-canary-readonly.yml", lambda d:d["on"].update(pull_request={"branches":["main"]}))
    check_red(repo, "CANARY_EVENT_INVALID")


def test_no_offhost_environment_admission(repo):
    edit(repo, "ci.yml", lambda d:d["jobs"]["application"].update(environment="production"))
    check_red(repo, "SOURCE_HOLD_ENVIRONMENT_OR_RUNNER_DENIED")


def test_history_custody_cannot_be_erased_or_relabeled(repo):
    p=repo/"ops/policy/retired-workflows.json"
    data=json.loads(p.read_text());data["retired"].pop()
    p.write_text(json.dumps(data))
    check_red(repo, "RETIREMENT_EVIDENCE_CHANGED")


def test_retained_bytes_drift_does_not_self_approve(repo):
    p=repo/guard.WORKFLOWS/"ci.yml"
    p.write_text(p.read_text()+"\n# unreviewed source bytes\n")
    check_red(repo, "RETAINED_BYTES_DRIFT")


def test_reintroducing_compacted_path_is_denied(repo):
    filename=Path(next(iter(guard.COMPACT_PATHS))).name
    (repo/guard.WORKFLOWS/filename).write_text("name: old\n")
    check_red(repo, "RETIRED_REINTRODUCED")

def test_changing_source_and_manifest_pin_cannot_self_authorize(repo):
    file = repo / guard.WORKFLOWS / "ci.yml"
    file.write_text(file.read_text() + "\n# source changed\n")
    manifest = repo / "ops/policy/retired-workflows.json"
    data = json.loads(manifest.read_text())
    data["post_bridge_compaction"]["retained_sha256"]["ci.yml"] = hashlib.sha256(file.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    check_red(repo, "RETAINED_PIN_SET_INVALID")


@pytest.mark.parametrize("mutate", [
    lambda rows: rows[1]["with"].update(ref="main"),
    lambda rows: rows[1]["with"].update({"persist-credentials": True}),
    lambda rows: rows[1]["with"].update(path="trusted-base"),
    lambda rows: rows[1]["with"].update({"fetch-depth": 0}),
    lambda rows: rows.pop(2),
    lambda rows: rows[2].update(env={}),
    lambda rows: rows[3]["with"].update({"python-version": "3.14"}),
    lambda rows: rows[3]["with"].update({"cache-dependency-path": ".github/requirements-control-ci.txt"}),
    lambda rows: rows[4].update({"working-directory": "trusted-control-history"}),
    lambda rows: rows[5].update({"working-directory": "trusted-control-history"}),
    lambda rows: rows[5].update(env={}),
])
def test_checkpoint_history_custody_cannot_be_unpinned_or_bypassed(repo, mutate):
    edit(repo, "checkpoint-attestation.yml",
         lambda d: mutate(d["jobs"]["checkpoint-attestation"]["steps"]))
    check_red(repo, "CHECKPOINT_HISTORY_CUSTODY")


@pytest.mark.parametrize("mutate,code", [
    (lambda jobs: jobs["product-source"].update({"if": "false"}), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["product-source"]["steps"][0]["with"].update(ref="main"), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["product-source"]["steps"][2]["with"].update({"python-version": "3.11"}), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["product-source"]["steps"][3].update({"continue-on-error": True}), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["control-source"].update(needs="product-source"), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["control-source"].update({"if": "false"}), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["control-source"]["steps"][2]["with"].update(ref="main"), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["control-source"]["steps"][8].update({"continue-on-error": True}), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["application"].update(needs=["infrastructure", "product-source"]), "REQUIRED_CI_CONTEXT_INVALID"),
    (lambda jobs: jobs["application"].update(needs="infrastructure"), "REQUIRED_CI_CONTEXT_INVALID"),
    (lambda jobs: jobs["application"].pop("if"), "REQUIRED_CI_CONTEXT_INVALID"),
    (lambda jobs: jobs["application"]["steps"][0].update({"if": "false"}), "CI_SOURCE_AGGREGATE_REQUIRED"),
    (lambda jobs: jobs["infrastructure"]["steps"][-1].update({"if": "false"}), "CI_SOURCE_SCANNER_REQUIRED"),
])
def test_source_product_required_context_cannot_skip_or_retarget(repo, mutate, code):
    edit(repo, "ci.yml", lambda d: mutate(d["jobs"]))
    check_red(repo, code)


def test_actual_aggregate_shell_rejects_red_cancelled_skipped_and_mismatched_scope(tmp_path):
    import os
    import subprocess
    doc = guard._yaml(ROOT / ".github/workflows/ci.yml")
    command = doc["jobs"]["application"]["steps"][0]["run"]
    good = {
        "INFRA_RESULT": "success", "PRODUCT_RESULT": "success", "CONTROL_RESULT": "success",
        "PRODUCT_SCOPE": "APPLICATION", "CONTROL_SCOPE": "APPLICATION",
        "EXPECTED_SHA": "a" * 40, "PRODUCT_SHA": "a" * 40, "CONTROL_SHA": "a" * 40,
        "PRODUCT_TREE": "b" * 40, "CONTROL_TREE": "b" * 40,
    }
    cases = [({}, True), ({"PRODUCT_SCOPE": "CONTROL_PLANE_ONLY",
                           "CONTROL_SCOPE": "CONTROL_PLANE_ONLY"}, True)]
    cases += [({name: result}, False)
              for name in ("INFRA_RESULT", "PRODUCT_RESULT", "CONTROL_RESULT")
              for result in ("failure", "cancelled", "skipped", "")]
    cases += [({name: value}, False) for name, value in (
        ("PRODUCT_SCOPE", ""), ("CONTROL_SCOPE", "CONTROL_PLANE_ONLY"),
        ("PRODUCT_SHA", "c" * 40), ("CONTROL_SHA", "c" * 40),
        ("EXPECTED_SHA", ""), ("PRODUCT_TREE", ""), ("CONTROL_TREE", "c" * 40),
    )]
    for changes, expected in cases:
        result = subprocess.run(["bash", "-c", command], env={
            **os.environ, **good, **changes, "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")},
            capture_output=True, text=True)
        assert (result.returncode == 0) == expected


def test_source_product_cannot_drop_explicit_locale_policy(repo):
    def mutate(doc):
        step = doc["jobs"]["product-source"]["steps"][3]
        step["run"] = step["run"].replace("LC_ALL=C.UTF-8 LANG=C.UTF-8", "")
    edit(repo, "ci.yml", mutate)
    check_red(repo, "CI_SOURCE_PRODUCT_REQUIRED")
