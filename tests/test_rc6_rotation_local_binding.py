"""Offline adversarial tests; no actual GH token, DO material, API or guest."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
import subprocess
import sys
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from scripts import rc6_rotation_local_binding as local
from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]
SHA, TREE, WORKFLOW_DIGEST = "a" * 40, "b" * 40, "c" * 64
OWNER = {"id": local.metadata.OWNER_ID, "login": local.metadata.OWNER}
REPO = {"id": local.metadata.REPO_ID, "full_name": local.REPO}
LEASE_BODY = "synthetic owner lease only"
LEASE_UPDATED = "2026-01-01T00:00:00Z"
LEASE_ID = 555
BRANCH_POLICY = {"id": 19, "type": "branch", "name": "main"}
PROTECTION_RULES = [{"id": 20, "node_id": "synthetic-branch-policy", "type": "branch_policy"}]
BRANCH_MODE = {"protected_branches": False, "custom_branch_policies": True}
POLICY_SNAPSHOT = {"schema": "rc6.rotation.production-environment-policy.v1", "environment_id": 18,
    "deployment_branch_policy": BRANCH_MODE, "branch_policies": [BRANCH_POLICY],
    "protection_rules": PROTECTION_RULES, "custom_deployment_protection_rules": [],
    "can_admins_bypass": False}
POLICY_DIGEST = local.rotation.canonical_digest(POLICY_SNAPSHOT)


def approved_request(now=None):
    now = datetime.now(timezone.utc) if now is None else now
    stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"schema": local.APPROVAL_SCHEMA, "repository": local.REPO,
        "operation": "LOCAL_PROVIDER_BINDING_ONLY", "owner_issue": 980,
        "owner_id": local.metadata.OWNER_ID, "owner_lease_comment": LEASE_ID,
        "owner_lease_body_sha256": hashlib.sha256(LEASE_BODY.encode()).hexdigest(),
        "owner_lease_updated_at_utc": LEASE_UPDATED, "main_sha": SHA, "main_tree_sha": TREE,
        "workflow_id": 17, "workflow_sha256": WORKFLOW_DIGEST, "provider_pin_sha256": local.PROVIDER_PIN_SHA256,
        "run_number": 7, "run_attempt": 1, "environment_id": 18, "branch_policy_id": 19,
        "environment_policy_sha256": POLICY_DIGEST,
        "issued_at_utc": stamp(now - timedelta(seconds=10)), "expires_at_utc": stamp(now + timedelta(seconds=300)),
        "mutex_group": "rc6-unified-paper-deploy", "cancel_in_progress": False,
        "namespace_tool_sha256": {name: hashlib.sha256(name.encode()).hexdigest() for name in ("unshare","bwrap","setpriv")},
        "python_sha256": "d" * 64, "ssh_keygen_sha256": "e" * 64,
        "ubuntu_keyring_sha256": local.toolchain.measurement.ANCHOR_KEY_SHA256,
        "toolchain_packages": {
            "bubblewrap": {"version":"1.2.3","architecture":"amd64","deb_sha256":"a"*64,"deb_size":123,
                "binaries":{"bwrap":{"archive_sha256":hashlib.sha256(b"bwrap").hexdigest(),"installed_sha256":None}}},
            "openssh-client": {"version":"1.2.3","architecture":"amd64","deb_sha256":"b"*64,"deb_size":124,
                "binaries":{"ssh-keygen":{"archive_sha256":"e"*64,"installed_sha256":"e"*64}}}},
        "external_evidence": {k: hashlib.sha256(k.encode()).hexdigest() for k in local.EXTERNAL_EVIDENCE}}


def with_approval(env, req):
    return {**env, local.APPROVAL_JSON: local.canonical(req), local.APPROVAL_PIN: local.rotation.canonical_digest(req)}


@pytest.fixture
def env():
    return with_approval({"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": local.REPO,
            "GITHUB_REPOSITORY_ID": str(local.metadata.REPO_ID), "GITHUB_ACTOR": local.metadata.OWNER,
            "GITHUB_ACTOR_ID": str(local.metadata.OWNER_ID), "GITHUB_TRIGGERING_ACTOR": local.metadata.OWNER,
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
            "GITHUB_REF_PROTECTED": "true", "RUNNER_ENVIRONMENT": "github-hosted",
            "GITHUB_WORKFLOW_REF": local.WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_WORKFLOW_SHA": SHA, "GITHUB_SHA": SHA, "GITHUB_RUN_ID": "12", "GITHUB_RUN_NUMBER": "7"},
            approved_request())


class FixtureREST:
    def __init__(self):
        now = datetime.now(timezone.utc)
        stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.rows = {
            "": {**REPO, "owner": OWNER, "default_branch": "main"},
            "/branches/main": {"name": "main", "commit": {"sha": SHA}, "protected": True},
            "/actions/runs/12/attempts/1": {
                "id": 12, "run_attempt": 1, "run_number": 7, "name": local.WORKFLOW_NAME, "workflow_id": 17,
                "head_sha": SHA, "head_branch": "main", "status": "in_progress", "conclusion": None,
                "event": "workflow_dispatch", "path": local.WORKFLOW_PATH, "repository": REPO,
                "created_at": stamp(now - timedelta(seconds=3)), "run_started_at": stamp(now - timedelta(seconds=2)),
                "head_repository": REPO, "actor": OWNER, "triggering_actor": OWNER},
            "/actions/workflows/17": {"id":17,"name":local.WORKFLOW_NAME,"path":local.WORKFLOW_PATH,"state":"active"},
            f"/issues/comments/{LEASE_ID}": {"id": LEASE_ID, "issue_url":"https://api.github.com/repos/"+local.REPO+"/issues/980",
                "user": OWNER, "body": LEASE_BODY, "updated_at": LEASE_UPDATED},
            local.ENV_PATH: {"id": 18, "name": "production", "can_admins_bypass": False,
                "protection_rules": deepcopy(PROTECTION_RULES), "deployment_branch_policy": deepcopy(BRANCH_MODE)},
            local.POLICY_PATH: {"total_count": 1, "branch_policies": [deepcopy(BRANCH_POLICY)]},
            local.CUSTOM_PROTECTION_PATH: {"total_count": 0, "custom_deployment_protection_rules": []},
        }
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        return deepcopy(self.rows[path])


@pytest.fixture(autouse=True)
def exact_checkout(monkeypatch):
    monkeypatch.setattr(local, "checkout", lambda sha: (TREE, WORKFLOW_DIGEST))


def test_actual_workflow_exact_static_contract_and_pinned_provider():
    doc = guard._yaml(ROOT / local.WORKFLOW_PATH)
    local.validate_workflow_contract(doc)
    pin = local.provider_pin()
    assert local.rotation.canonical_digest(pin) == local.PROVIDER_PIN_SHA256
    jobs = doc["jobs"]
    assert set(jobs) == {"metadata", "local-provider-binding", "report"}
    assert set(jobs["local-provider-binding"]["steps"][2]["env"]) == (local.LEGACY_NAMES | {
        local.APPROVAL_JSON, local.APPROVAL_PIN, "RC6_LOCAL_METADATA_JSON", "RC6_LOCAL_ISOLATION_SHA256"})
    for job_name in ("metadata", "report"):
        assert "environment" not in jobs[job_name]
        assert all(not set(step.get("env", {})) & local.LEGACY_NAMES for step in jobs[job_name]["steps"])
    assert not set(jobs["local-provider-binding"]["steps"][1]["env"]) & local.LEGACY_NAMES
    assert jobs["local-provider-binding"]["permissions"] == {"contents":"read"}
    assert jobs["report"]["steps"][-1]["run"] == "exit 79"


@pytest.mark.parametrize("mutation", [
    "push", "input", "gate", "environment", "runner", "write", "checkout", "swap",
    "legacy-early", "token-binding", "continue", "artifact", "command", "secret-name",
    "matrix", "caller-argument", "mutex", "type",
])
def test_exact_workflow_rejects_mutants(mutation):
    doc = guard._yaml(ROOT / local.WORKFLOW_PATH)
    job = doc["jobs"]["local-provider-binding"]
    steps = job["steps"]
    if mutation == "push":
        doc["on"]["push"] = None
    elif mutation == "input":
        doc["on"]["workflow_dispatch"] = {"inputs": {"sha": {"required": True}}}
    elif mutation == "gate":
        job["if"] = True
    elif mutation == "environment":
        job["environment"] = "other"
    elif mutation == "runner":
        job["runs-on"] = "self-hosted"
    elif mutation == "write":
        doc["permissions"]["actions"] = "write"
    elif mutation == "checkout":
        steps[0]["with"]["persist-credentials"] = True
    elif mutation == "swap":
        steps[1], steps[2] = steps[2], steps[1]
    elif mutation == "legacy-early":
        steps[1]["env"]["DO_SSH_KEY"] = "${{ secrets.DO_SSH_KEY }}"
    elif mutation == "token-binding":
        steps[2]["env"]["GH_TOKEN"] = "${{ github.token }}"
    elif mutation == "continue":
        steps[1]["continue-on-error"] = True
    elif mutation == "artifact":
        steps.append({"uses": "actions/upload-artifact@v4"})
    elif mutation == "command":
        steps[2]["run"] += " ; /usr/bin/ssh example"
    elif mutation == "secret-name":
        steps[2]["env"]["DO_USER"] = "${{ secrets.OTHER }}"
    elif mutation == "matrix":
        job["strategy"] = {"matrix": {"anything": [1, 2]}}
    elif mutation == "caller-argument":
        steps[2]["run"] += " ${{ inputs.pin }}"
    elif mutation == "mutex":
        doc["concurrency"]["cancel-in-progress"] = True
    else:
        steps[0]["with"]["fetch-depth"] = True
    with pytest.raises(local.BindingHold):
        local.validate_workflow_contract(doc)


@pytest.mark.parametrize("key,value", [
    ("GITHUB_REF", "refs/tags/main"), ("GITHUB_REF_PROTECTED", "false"),
    ("GITHUB_TRIGGERING_ACTOR", "not-owner"), ("GITHUB_ACTOR_ID", "1"),
    ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_REPOSITORY_ID", "1"),
    ("GITHUB_WORKFLOW_SHA", "d" * 40), ("GITHUB_WORKFLOW_REF", "another-workflow@refs/heads/main"),
    ("RUNNER_ENVIRONMENT", "self-hosted"), ("GITHUB_EVENT_NAME", "push"),
])
def test_context_rejects_foreign_dispatch(env, key, value):
    with pytest.raises(local.BindingHold):
        local.context({**env, key: value})


def test_metadata_matches_and_no_secret_or_prior_route_endpoint(env):
    client = FixtureREST()
    proof = local.metadata_digest(env, client)
    assert local.rotation.hex_digest(proof)
    assert set(client.calls) == set(client.rows)
    assert not any("secret" in p or "variables" in p for p in client.calls)
    rest = local.BindingREST("synthetic-token-no-network", 12, LEASE_ID, 17)
    assert rest._paths == set(client.rows)
    with pytest.raises(local.metadata.MetadataHold, match="API_PATH_DENIED"):
        rest.get("/actions/secrets")


@pytest.mark.parametrize("mutation", [
    "main-sha", "unprotected", "foreign-run", "foreign-actor", "rerun", "wrong-path",
    "unrestricted", "protected-only", "tag", "wildcard", "missing-type", "additional", "boolean-count",
])
def test_metadata_denies_environment_or_run_drift(env, mutation):
    client = FixtureREST()
    branch = client.rows["/branches/main"]
    run = client.rows["/actions/runs/12/attempts/1"]
    policy = client.rows[local.POLICY_PATH]
    env_row = client.rows[local.ENV_PATH]
    if mutation == "main-sha":
        branch["commit"] = {"sha": "e" * 40}
    elif mutation == "unprotected":
        branch["protected"] = False
    elif mutation == "foreign-run":
        run["id"] = 90
    elif mutation == "foreign-actor":
        run["triggering_actor"] = {"id": 1, "login": "not-owner"}
    elif mutation == "rerun":
        run["run_attempt"] = 2
    elif mutation == "wrong-path":
        run["path"] = ".github/workflows/legacy.yml"
    elif mutation == "unrestricted":
        env_row["deployment_branch_policy"] = None
    elif mutation == "protected-only":
        env_row["deployment_branch_policy"] = {"protected_branches": True, "custom_branch_policies": False}
    elif mutation == "tag":
        policy["branch_policies"][0]["type"] = "tag"
    elif mutation == "wildcard":
        policy["branch_policies"][0]["name"] = "*"
    elif mutation == "missing-type":
        del policy["branch_policies"][0]["type"]
    elif mutation == "additional":
        policy["total_count"] = 2
        policy["branch_policies"].append({"id": 23, "type": "branch", "name": "other"})
    else:
        policy["total_count"] = True
    with pytest.raises((local.BindingHold, local.metadata.MetadataHold)):
        local.metadata_digest(env, client)


def test_provider_pin_tampering_rejected(tmp_path):
    pin = local.provider_pin()
    path = tmp_path / local.PROVIDER_PIN_PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({**pin, "provider_key_fingerprint_sha256": "f" * 64}))
    with pytest.raises(local.BindingHold):
        local.provider_pin(tmp_path)


def synthetic_binding():
    return {"schema": "rc6.rotation.local-provider-binding.v1", "state": "LOCAL_BINDING_MATCHED_HOLD",
            "provider_pin_sha256": local.PROVIDER_PIN_SHA256,
            "key_fingerprint_sha256": local.provider_pin()["provider_key_fingerprint_sha256"],
            "host_identity_sha256": hashlib.sha256(b"synthetic-target").hexdigest(),
            **local.NO_AUTHORITY}


def prepared_binding(env, client, *, values=True):
    meta = local.metadata_envelope(env, client)
    req = local.approval(env)
    result = {**env, "RC6_LOCAL_METADATA_JSON": local.canonical(meta),
              "RC6_LOCAL_ISOLATION_SHA256": local.isolation_digest(req, meta)}
    if values:
        result.update({key: "synthetic-value-" + key for key in local.LEGACY_NAMES})
    return result


def mock_exchange(monkeypatch):
    monkeypatch.setattr(local, "prepare_binding_toolchain", Mock())
    proc = Mock(side_effect=lambda req, mode, values=None: local.PROBE_RESULT if mode == "probe" else synthetic_binding())
    monkeypatch.setattr(local, "isolated_exchange", proc)
    direct = Mock(side_effect=AssertionError("outer process must never call private-key helper"))
    monkeypatch.setattr(local.precheck, "observe_legacy_provider_binding", direct)
    return proc, direct


def test_binding_invokes_namespace_only_with_six_values_and_reports_hold(env, monkeypatch, capsys):
    client = FixtureREST()
    temp = prepared_binding(env, client)
    values = {key: temp[key] for key in local.LEGACY_NAMES}
    exchange, direct = mock_exchange(monkeypatch)
    output = local.binding(temp)
    req = local.approval(env)
    assert exchange.call_args_list == [call(req, "probe"), call(req, "binding", values)]
    direct.assert_not_called()
    assert all(value not in json.dumps(output) for value in values.values())
    report_env = {**env, "RC6_LOCAL_METADATA_JSON": temp["RC6_LOCAL_METADATA_JSON"],
                  "RC6_LOCAL_BINDING_JSON": json.dumps(output), "GH_TOKEN": "synthetic-token-never-logged"}
    monkeypatch.setattr(local, "BindingREST", lambda *args: client)
    assert local.main(["report"], report_env) == 79
    text = capsys.readouterr().out
    observed = json.loads(text)
    assert observed["state"] == "LOCAL_BINDING_MATCHED_HOLD"
    assert observed["security_precheck_receipt"] is observed["mutation_authority"] is False
    assert observed["rotation_authority"] is observed["release_authority"] is observed["automatic_go"] is False
    assert observed["guest_authorization"] == observed["effective_host_identity"] == "NO_VERIFICADO"
    assert observed["runner_token_free_certified"] is observed["physical_custody_certified"] is False
    assert observed["environment_policy_sha256"] == POLICY_DIGEST
    assert observed["environment_administrator_bypass_rest_observation"] == "EXPLICIT_FALSE_ONLY"
    assert observed["administrator_bypass"] == "NO_VERIFICADO"
    assert "synthetic-token" not in text
    assert all(value not in text for value in values.values())


@pytest.mark.parametrize("mutate", [
    {"RC6_LOCAL_METADATA_JSON": "not-json"}, {"GH_TOKEN": "must-not-comingle"},
    {"GITHUB_TOKEN": "must-not-comingle"}, {"GITHUB_RUN_ATTEMPT": "2"},
    {"RC6_LOCAL_ISOLATION_SHA256": "f" * 64},
])
def test_binding_never_invokes_namespace_when_context_or_prior_gate_bad(env, monkeypatch, mutate):
    temp = prepared_binding(env, FixtureREST())
    exchange, helper = mock_exchange(monkeypatch)
    with pytest.raises((local.BindingHold, ValueError)):
        local.binding({**temp, **mutate})
    exchange.assert_not_called()
    helper.assert_not_called()


def test_report_rejects_post_binding_metadata_drift(env, monkeypatch, capsys):
    client = FixtureREST()
    temp = prepared_binding(env, client)
    mock_exchange(monkeypatch)
    envelope = local.binding(temp)
    client.rows[local.POLICY_PATH]["branch_policies"][0]["id"] = 123
    monkeypatch.setattr(local, "BindingREST", lambda *args: client)
    assert local.main(["report"], {**env, "GH_TOKEN": "never-print",
        "RC6_LOCAL_METADATA_JSON": temp["RC6_LOCAL_METADATA_JSON"], "RC6_LOCAL_BINDING_JSON": json.dumps(envelope)}) == 79
    assert json.loads(capsys.readouterr().out)["state"] == "LOCAL_PROVIDER_BINDING_UNVERIFIED_HOLD"


def test_intermediate_cli_never_logs_digest_or_values_and_metadata_rejects_legacy_secret(
        env, tmp_path, monkeypatch, capsys):
    client = FixtureREST()
    output_path = tmp_path / "runner-output"
    token, sentinel = "synthetic-not-logged-token", "synthetic-not-logged-value"
    common = {**env, "GITHUB_OUTPUT": str(output_path)}
    monkeypatch.setattr(local, "BindingREST", lambda *args: client)
    assert local.main(["metadata"], {**common, "GH_TOKEN": token, "DO_HOST": sentinel}) == 79
    assert sentinel not in capsys.readouterr().out and not output_path.exists()
    assert local.main(["metadata"], {**common, "GH_TOKEN": token}) == 0
    assert capsys.readouterr().out == ""
    line = output_path.read_text().splitlines()[0]
    proof = line.split("=", 1)[1]
    assert line == "metadata_json=" + local.canonical(local.metadata_envelope(env, client))
    mock_exchange(monkeypatch)
    iso_env = {**common, "RC6_LOCAL_METADATA_JSON": proof}
    assert local.main(["isolation"], iso_env) == 0
    assert capsys.readouterr().out == ""
    isolation = output_path.read_text().splitlines()[1].split("=",1)[1]
    values = {name: sentinel + name for name in local.LEGACY_NAMES}
    assert local.main(["binding"], {**iso_env, **values, "RC6_LOCAL_ISOLATION_SHA256": isolation}) == 0
    assert capsys.readouterr().out == ""
    raw = output_path.read_text()
    assert token not in raw and sentinel not in raw
    assert json.loads(raw.splitlines()[2].split("=", 1)[1])["local_binding"]["state"] == "LOCAL_BINDING_MATCHED_HOLD"


def test_split_admin_pin_absent_holds_before_metadata_rest(env):
    env.pop(local.APPROVAL_PIN)
    client = FixtureREST()
    with pytest.raises(local.BindingHold):
        local.metadata_digest(env, client)
    assert client.calls == []


def test_split_missing_independent_pin_and_isolation_never_reaches_helper(env, monkeypatch):
    temp = prepared_binding(env, FixtureREST())
    temp.pop(local.APPROVAL_PIN)
    exchange, helper = mock_exchange(monkeypatch)
    with pytest.raises(local.BindingHold):
        local.binding(temp)
    exchange.assert_not_called()
    helper.assert_not_called()


@pytest.mark.parametrize("change", [
    {"main_sha":"d"*40}, {"main_tree_sha":"d"*40}, {"workflow_sha256":"d"*64},
    {"provider_pin_sha256":"d"*64}, {"run_number":8}, {"run_attempt":2},
    {"owner_issue":981}, {"cancel_in_progress":True}, {"environment_id":99},
    {"owner_lease_body_sha256":"d"*64}, {"owner_lease_updated_at_utc":"2099-01-01T00:00:00Z"},
    {"expires_at_utc":"2099-01-01T00:00:00Z"}, {"issued_at_utc":"2000-01-01T00:00:00Z"},
])
def test_split_even_resealed_foreign_approval_fails(env, change):
    # Synthetic reseal models only a shape witness, not an external pin.
    req = json.loads(env[local.APPROVAL_JSON]); req.update(change)
    with pytest.raises((local.BindingHold, local.rotation.RotationHold)):
        local.metadata_envelope(with_approval(env, req), FixtureREST())


def test_split_self_asserted_approval_without_admin_pin_rejected(env):
    req = json.loads(env[local.APPROVAL_JSON]); req["namespace_tool_sha256"]["bwrap"] = "f" * 64
    tampered = {**env, local.APPROVAL_JSON: local.canonical(req)}
    with pytest.raises(local.BindingHold): local.approval(tampered)


@pytest.mark.parametrize("field,value", [("run_number",8),("workflow_id",99)])
def test_split_run_api_number_id_bound(env, field, value):
    client = FixtureREST(); client.rows["/actions/runs/12/attempts/1"][field] = value
    with pytest.raises(local.BindingHold): local.metadata_envelope(env, client)


def test_split_comment_drift_denied_and_no_network_when_preflight_red(env, monkeypatch):
    client = FixtureREST(); client.rows[f"/issues/comments/{LEASE_ID}"]["body"] = "changed"
    with pytest.raises(local.BindingHold): local.metadata_envelope(env, client)
    temp = prepared_binding(env, FixtureREST())
    proc = Mock(side_effect=local.BindingHold("synthetic failed namespace"))
    monkeypatch.setattr(local, "isolated_exchange", proc)
    with pytest.raises(local.BindingHold): local.binding(temp)
    proc.assert_called_once_with(local.approval(env), "probe")


def test_split_isolation_rejects_credential_and_token_before_probe(env, monkeypatch):
    temp = prepared_binding(env, FixtureREST(), values=False)
    exchange, helper = mock_exchange(monkeypatch)
    for name in (*local.LEGACY_NAMES, "GH_TOKEN", "GITHUB_TOKEN"):
        with pytest.raises(local.BindingHold): local.isolation({**temp, name: "synthetic"})
    exchange.assert_not_called()
    helper.assert_not_called()


def test_split_credential_bytes_pass_only_pipe_not_argv_env(env, monkeypatch):
    req = local.approval(env)
    values = {name: "synthetic-confidential-" + name for name in local.LEGACY_NAMES}
    monkeypatch.setattr(local, "verify_toolchain", Mock())
    planner = Mock(return_value=["/usr/bin/unshare", "trusted-bootstrap"])
    monkeypatch.setattr(local.namespace, "command", planner)
    process = Mock(returncode=0)
    process.communicate.return_value = (local.canonical(synthetic_binding()).encode(), None)
    popen = Mock(return_value=process)
    monkeypatch.setattr(local.subprocess, "Popen", popen)
    assert local.isolated_exchange(req, "binding", values) == synthetic_binding()
    assert planner.call_args.kwargs["writable"] == []
    assert planner.call_args.kwargs["env"] == local.SANDBOX_ENV
    assert popen.call_args.kwargs["stdin"] == popen.call_args.kwargs["stdout"] == subprocess.PIPE
    assert popen.call_args.kwargs["stderr"] == subprocess.DEVNULL
    assert popen.call_args.kwargs["close_fds"] is True and popen.call_args.kwargs["start_new_session"] is True
    assert all(value not in str(planner.call_args) and value not in str(popen.call_args) for value in values.values())
    data = json.loads(process.communicate.call_args.args[0]); assert data["values"] == values


def test_split_actual_local_kernel_probe_or_explicit_hold(env):
    req = local.approval(env)
    try:
        req["namespace_tool_sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in local.namespace.TOOLS}
        req["python_sha256"] = hashlib.sha256(Path(sys.executable).resolve().read_bytes()).hexdigest()
        req["ssh_keygen_sha256"] = hashlib.sha256(Path("/usr/bin/ssh-keygen").read_bytes()).hexdigest()
        result = local.isolated_exchange(req, "probe")
    except (OSError, local.BindingHold, local.namespace.NamespaceHold, subprocess.SubprocessError):
        if os.environ.get("RC6_REQUIRE_NAMESPACE_CANARY") == "1": raise
        # Unsupported hosted image may prove only HOLD; never claim isolation.
        req["namespace_tool_sha256"] = {name: "0"*64 for name in ("unshare","bwrap","setpriv")}
        with pytest.raises((local.BindingHold, local.namespace.NamespaceHold, OSError)):
            local.isolated_exchange(req, "probe")
        return
    assert result == local.PROBE_RESULT and result["credential_received"] is False
    # Invalid synthetic values only; no private key generated, provider or guest contacted.
    with pytest.raises(local.BindingHold):
        local.isolated_exchange(req, "binding", {name:"synthetic-invalid" for name in local.LEGACY_NAMES})


@pytest.mark.parametrize("bad_rule", [
    None,
    [{"id": 20, "node_id": "synthetic", "type": "required_reviewers", "reviewers": []}],
    [{"id": 20, "node_id": "synthetic", "type": "branch_policy", "unexpected": True}],
])
def test_policy_followup_red_unknown_projection(env, bad_rule):
    client = FixtureREST()
    client.rows[local.ENV_PATH].update(can_admins_bypass=False, protection_rules=bad_rule)
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


def test_policy_followup_red_bypass_unknown(env):
    client = FixtureREST()
    client.rows[local.ENV_PATH]["protection_rules"] = deepcopy(PROTECTION_RULES)
    client.rows[local.ENV_PATH].pop("can_admins_bypass", None)
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


def test_policy_followup_red_preapproval_run(env):
    client = FixtureREST()
    client.rows["/actions/runs/12/attempts/1"].update(created_at="2000-01-01T00:00:00Z",
        run_started_at="2000-01-01T00:00:01Z")
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


@pytest.mark.parametrize("bad", [True, 0, 1, None, "false", [], {}])
def test_policy_followup_bypass_exact_bool_false(env, bad):
    client = FixtureREST()
    client.rows[local.ENV_PATH]["can_admins_bypass"] = bad
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


@pytest.mark.parametrize("bad_rules", [
    [], [{"id": True, "node_id": "synthetic", "type": "branch_policy"}],
    [{"id": 20, "type": "branch_policy"}],
    [{"id": 20, "node_id": "synthetic", "type": "branch_policy"}], # changed opaque node ID
    [{"id": 99, "node_id": "synthetic-branch-policy", "type": "branch_policy"}], # changed rule ID
    [*PROTECTION_RULES, {"id": 21, "node_id": "synthetic", "type": "wait_timer", "wait_timer": 0}],
    [*PROTECTION_RULES, {"id": 21, "node_id": "synthetic", "type": "required_reviewers", "reviewers": []}],
])
def test_policy_followup_exact_allowlist_and_pin(env, bad_rules):
    client = FixtureREST()
    client.rows[local.ENV_PATH]["protection_rules"] = deepcopy(bad_rules)
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


@pytest.mark.parametrize("custom", [
    {"total_count": 1, "custom_deployment_protection_rules": [{"id": 9, "enabled": True}]},
    {"total_count": 0, "custom_deployment_protection_rules": [{"id": 9, "enabled": False}]},
    {"total_count": False, "custom_deployment_protection_rules": []},
    {"total_count": 0},
    {"total_count": 0, "custom_deployment_protection_rules": [], "unexpected": True},
])
def test_policy_followup_no_custom_rules_exact_shape(env, custom):
    client = FixtureREST()
    client.rows[local.CUSTOM_PROTECTION_PATH] = custom
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


def test_policy_followup_approval_pin_old_or_mismatch_hold(env):
    req = json.loads(env[local.APPROVAL_JSON])
    req.pop("environment_policy_sha256")
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(with_approval(env, req), FixtureREST())
    req["environment_policy_sha256"] = "f" * 64
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(with_approval(env, req), FixtureREST())


@pytest.mark.parametrize("bad_times", [
    {"created_at": None}, {"run_started_at": None},
    {"created_at": "2099-01-01T00:00:00Z"}, {"run_started_at": "2099-01-01T00:00:00Z"},
    {"run_started_at": "2000-01-01T00:00:00Z"}, {"created_at": "not-a-timestamp"},
])
def test_policy_followup_run_times_missing_invalid_or_future(env, bad_times):
    client = FixtureREST()
    client.rows["/actions/runs/12/attempts/1"].update(bad_times)
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


def test_policy_followup_second_observation_and_envelope_bind_window(env, monkeypatch):
    client = FixtureREST()
    meta = local.metadata_envelope(env, client)
    assert meta["environment_policy_sha256"] == POLICY_DIGEST
    assert meta["run_created_at_utc"] == client.rows["/actions/runs/12/attempts/1"]["created_at"]
    assert meta["run_started_at_utc"] == client.rows["/actions/runs/12/attempts/1"]["run_started_at"]
    temp = prepared_binding(env, client)
    # Binding rejects tampered or pre-approval metadata before namespace.
    bad_meta = deepcopy(meta); bad_meta["run_created_at_utc"] = "2000-01-01T00:00:00Z"
    exchange, helper = mock_exchange(monkeypatch)
    with pytest.raises(local.BindingHold):
        local.binding({**temp, "RC6_LOCAL_METADATA_JSON": local.canonical(bad_meta)})
    exchange.assert_not_called(); helper.assert_not_called()
    original_get = client.get
    def get(path):
        row = original_get(path)
        if path == "/actions/runs/12/attempts/1" and client.calls.count(path) % 2 == 0:
            row["run_started_at"] = row["created_at"]
        return row
    client.get = get
    with pytest.raises(local.BindingHold):
        local.metadata_envelope(env, client)


def test_policy_followup_metadata_cli_missing_bypass_no_production_output(env, tmp_path, monkeypatch, capsys):
    client = FixtureREST()
    client.rows[local.ENV_PATH].pop("can_admins_bypass")
    monkeypatch.setattr(local, "BindingREST", lambda *args: client)
    output = tmp_path / "metadata-output"
    assert local.main(["metadata"], {**env, "GH_TOKEN": "synthetic-token", "GITHUB_OUTPUT": str(output)}) == 79
    assert not output.exists()
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "LOCAL_PROVIDER_BINDING_UNVERIFIED_HOLD"
    assert result["automatic_go"] is False


# Pre-credential signed package setup; synthetic transport only.
def test_setup_must_precede_probe_and_never_receive_secret_or_token(env,monkeypatch):
    temp=prepared_binding(env,FixtureREST(),values=False)
    order=[]
    monkeypatch.setattr(local,"prepare_binding_toolchain",lambda req:order.append("setup"),raising=False)
    monkeypatch.setattr(local,"isolated_exchange",lambda req,mode:order.append(mode) or local.PROBE_RESULT)
    assert local.isolation(temp)==temp["RC6_LOCAL_ISOLATION_SHA256"]
    assert order==["setup","probe"]


def test_rejected_setup_never_probes(env,monkeypatch):
    temp=prepared_binding(env,FixtureREST(),values=False)
    def reject(req):
        raise local.BindingHold("synthetic setup rejected")
    monkeypatch.setattr(local,"prepare_binding_toolchain",reject,raising=False)
    probe=Mock(return_value=local.PROBE_RESULT)
    monkeypatch.setattr(local,"isolated_exchange",probe)
    with pytest.raises(local.BindingHold):
        local.isolation(temp)
    probe.assert_not_called()


def package_request(env):
    return local.approval(env)


@pytest.mark.parametrize("mutation", ["keyring", "size", "version", "arch", "new-key", "archive-pin", "installed-pin"])
def test_v4_approval_package_projection_exact(env,mutation):
    req=json.loads(env[local.APPROVAL_JSON])
    row=req["toolchain_packages"]["bubblewrap"]
    if mutation=="keyring":req["ubuntu_keyring_sha256"]="a"*64
    elif mutation=="size":row["deb_size"]=True
    elif mutation=="version":row["version"]="bad;command"
    elif mutation=="arch":row["architecture"]="arm64"
    elif mutation=="new-key":row["unexpected"]="self-asserted"
    elif mutation=="archive-pin":row["binaries"]["bwrap"]["archive_sha256"]="a"*64
    elif mutation=="installed-pin":row["binaries"]["bwrap"]["installed_sha256"]="a"*64
    with pytest.raises(local.BindingHold):
        local.approval(with_approval(env,req))


class AptFixture:
    def __init__(self, *, mutation=None):
        import hashlib
        self.archive=b"synthetic exact .deb bytes"
        self.binary=b"synthetic bwrap binary bytes"
        self.sha=hashlib.sha256(self.archive).hexdigest()
        self.row={"version":"1.2.3","architecture":"amd64","deb_sha256":self.sha,"deb_size":len(self.archive),
                  "binaries":{"bwrap":{"archive_sha256":hashlib.sha256(self.binary).hexdigest(),"installed_sha256":None}}}
        self.mutation=mutation
        self.calls=[]

    def __call__(self,argv,*,timeout=30,cwd=None):
        self.calls.append(argv)
        if argv[0]=="/usr/bin/apt-cache":
            sha="f"*64 if self.mutation=="metadata" else self.sha
            return f"Package: bubblewrap\nVersion: 1.2.3\nArchitecture: amd64\nFilename: pool/b/bubblewrap.deb\nSize: {len(self.archive)}\nSHA256: {sha}"
        elif argv[:2]==["/usr/bin/apt-get","download"]:
            (cwd/"bubblewrap.deb").write_bytes(self.archive+b"x" if self.mutation=="archive" else self.archive)
            return ""
        elif argv[:2]==["/usr/bin/dpkg-deb","-f"]:
            arch="arm64" if self.mutation=="architecture" else "amd64"
            return f"Package: bubblewrap\nVersion: 1.2.3\nArchitecture: {arch}"
        elif argv[:2]==["/usr/bin/dpkg-deb","-x"]:
            dst=Path(argv[-1])/"usr"/"bin"
            dst.mkdir(parents=True)
            target=dst/"bwrap"
            if self.mutation=="symlink":
                target.symlink_to("/bin/false")
            else:
                target.write_bytes(self.binary+b"x" if self.mutation=="binary" else self.binary)
            return ""
        raise AssertionError("unapproved command")


@pytest.mark.parametrize("mutation",[None,"metadata","archive","architecture","symlink","binary"])
def test_exact_signed_metadata_archive_and_binary_without_install(tmp_path,mutation):
    tc=local.toolchain
    cmd=AptFixture(mutation=mutation)
    if mutation is None:
        path=tc.approved_binary(tmp_path,"bubblewrap","bwrap",cmd.row,cmd)
        assert path.read_bytes()==cmd.binary
    else:
        with pytest.raises(ValueError):
            tc.approved_binary(tmp_path,"bubblewrap","bwrap",cmd.row,cmd)
    assert not any("sudo" in " ".join(argv) or "install" in argv for argv in cmd.calls)


def test_install_only_absent_file_fixed_command_and_mode(tmp_path,monkeypatch):
    import stat
    from types import SimpleNamespace
    tc=local.toolchain
    mode=SimpleNamespace(st_mode=stat.S_IFDIR|0o755,st_uid=0,st_gid=0)
    class Target:
        def __init__(self,absent):self.absent=absent
        def lstat(self):
            if self.absent:raise FileNotFoundError
            return mode
        def __str__(self):return "/usr/bin/bwrap"
    monkeypatch.setattr(tc,"ROOT_BIN",SimpleNamespace(lstat=lambda:mode))
    monkeypatch.setattr(tc,"Path",lambda _:SimpleNamespace(lstat=lambda:mode))
    source=tmp_path/"exact";source.write_bytes(b"test binary")
    pin=tc.measurement.digest_file(source)[0]
    cmd=Mock(return_value="")
    root=Mock();monkeypatch.setattr(tc,"root_tool",root)
    target=Target(True);monkeypatch.setattr(tc,"BWRAP",target)
    tc.install_bwrap_if_absent(source,pin,cmd)
    cmd.assert_called_once_with(["/usr/bin/sudo","-n","/usr/bin/install","-T","-o","root","-g","root",
        "-m","0755","--",str(source),"/usr/bin/bwrap"],timeout=20)
    root.assert_called_once_with(target,pin,expected_mode=0o755)
    target.absent=False;cmd.reset_mock();root.side_effect=tc.ToolchainHold("mismatched existing")
    with pytest.raises(tc.ToolchainHold):tc.install_bwrap_if_absent(source,pin,cmd)
    cmd.assert_not_called()


@pytest.mark.parametrize("mode,uid,gid", [(0o4755,0,0),(0o775,0,0),(0o755,1,0),(0o755,0,1),(0o700,0,0)])
def test_root_tool_rejects_setuid_writable_wrong_owner_or_mode(monkeypatch,mode,uid,gid):
    import stat
    from types import SimpleNamespace
    tc=local.toolchain
    path=SimpleNamespace(lstat=lambda:SimpleNamespace(st_mode=stat.S_IFREG|mode,st_uid=uid,st_gid=gid))
    verify=Mock(return_value=("a"*64,10));monkeypatch.setattr(tc.measurement,"digest_file",verify)
    with pytest.raises(tc.ToolchainHold):tc.root_tool(path,"a"*64,expected_mode=0o755)
    verify.assert_not_called()


def expected_anchor(m):
    return {"package":{"name":"ubuntu-keyring","version":m.ANCHOR_VERSION,"architecture":"all",
        "url":m.ANCHOR_URL,"published_digest_url":m.ANCHOR_DIGEST_URL,"size":m.ANCHOR_DEB_SIZE,
        "sha256":m.ANCHOR_DEB_SHA256},
        "member":{"name":m.ANCHOR_MEMBER,"type":"REGULAR","uid":0,"gid":0,"mode_octal":"0644",
        "size":m.ANCHOR_KEY_SIZE,"sha256":m.ANCHOR_KEY_SHA256},"runner_keyring_used":False}


@pytest.mark.parametrize("mutation",[None,"runner-keyring","bad-receipt","wrong-pin","drift"])
def test_pinned_anchor_no_host_keyring_fallback(env,tmp_path,monkeypatch,mutation):
    tc=local.toolchain;m=tc.measurement;req=package_request(env)
    path=tmp_path/"ubuntu-pinned-archive-keyring.gpg"
    receipt=expected_anchor(m)
    if mutation=="runner-keyring":path=m.KEYRING
    elif mutation=="bad-receipt":receipt["runner_keyring_used"]=True
    elif mutation=="wrong-pin":req["ubuntu_keyring_sha256"]="f"*64
    monkeypatch.setattr(m,"prepare_pinned_anchor",Mock(return_value=(path,receipt)))
    observed=m.ANCHOR_KEY_SHA256 if mutation!="drift" else "f"*64
    checker=Mock(return_value=(observed,m.ANCHOR_KEY_SIZE));monkeypatch.setattr(m,"digest_file",checker)
    if mutation is None:
        assert tc.pinned_anchor(tmp_path,req)==path
        checker.assert_called_once_with(path,maximum=4*1024*1024)
    else:
        with pytest.raises(tc.ToolchainHold):tc.pinned_anchor(tmp_path,req)
        if mutation in {"runner-keyring","bad-receipt","wrong-pin"}:checker.assert_not_called()


@pytest.mark.parametrize("mutation",[None,"ssh-version","ssh-archive","keyring-drift"])
def test_prepare_order_no_ambient_token_no_alternate_install(env,tmp_path,monkeypatch,mutation):
    tc=local.toolchain;m=tc.measurement;req=package_request(env)
    anchor=tmp_path/"ubuntu-pinned-archive-keyring.gpg"
    monkeypatch.setattr(m,"gate_host",Mock())
    monkeypatch.setattr(tc,"pinned_anchor",Mock(return_value=anchor))
    apt=Mock();monkeypatch.setattr(m,"isolated_apt",apt)
    order=[]
    def run(argv,**kwargs):
        order.append(tuple(argv))
        assert kwargs["env"]==m.clean_env(tmp_path)
        assert not any(name in kwargs["env"] for name in (*local.LEGACY_NAMES,"GH_TOKEN","GITHUB_TOKEN"))
        if argv[0]=="/usr/bin/dpkg-query":
            ver="9.9" if mutation=="ssh-version" else req["toolchain_packages"]["openssh-client"]["version"]
            return f"install ok installed\tamd64\t{ver}"
        return ""
    monkeypatch.setattr(m,"_run",run)
    def extract(work,name,binary,row,cmd):
        order.append(("extract",name,binary))
        if mutation=="ssh-archive" and name=="openssh-client":raise tc.ToolchainHold("wrong signed bytes")
        return work/binary
    monkeypatch.setattr(tc,"approved_binary",extract)
    root=Mock(side_effect=lambda path,pin:order.append(("root_tool",str(path))))
    monkeypatch.setattr(tc,"root_tool",root)
    install=Mock(side_effect=lambda src,pin,cmd:order.append(("fixed-install",str(src))))
    monkeypatch.setattr(tc,"install_bwrap_if_absent",install)
    keysha=m.ANCHOR_KEY_SHA256 if mutation!="keyring-drift" else "f"*64
    monkeypatch.setattr(m,"digest_file",Mock(return_value=(keysha,m.ANCHOR_KEY_SIZE)))
    if mutation is None:
        tc.prepare(req,tmp_path)
        apt.assert_called_once_with(tmp_path,anchor)
        assert order[0]==("/usr/bin/apt-get","update")
        assert ("extract","openssh-client","ssh-keygen") in order
        assert ("extract","bubblewrap","bwrap") in order
        assert order.index(("extract","openssh-client","ssh-keygen")) < order.index(("extract","bubblewrap","bwrap")) < order.index(("fixed-install",str(tmp_path/"bwrap")))
        install.assert_called_once()
    else:
        with pytest.raises(tc.ToolchainHold):tc.prepare(req,tmp_path)
        install.assert_not_called()
