"""Three independently scoped jobs: metadata, local binding, report (HOLD).

Administrative approval pin absent by default. No production job without a
matching, expiring, exact first-run approval and metadata. The production job
must prove actual local Linux namespace isolation before a credential-bearing
step; its trusted outer process sends only six legacy values via stdin to a
no-network child. A checkout read-token remains outside that child's domain;
this is not proof of token-free GitHub runner or physical credential custody.
No guest contact, SECURITY_PRECHECK receipt, mutation or release authority.
"""
from __future__ import annotations

from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import json
import os
import signal
import stat
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import rc6_rotation_metadata_observer as metadata
from scripts import rc6_rotation_security_precheck as precheck
from scripts import rc6_host_credential_rotation as rotation
from scripts import rc6_control_partition_namespace as namespace
from scripts import rc6_hosted_binding_toolchain as toolchain

REPO = metadata.REPO
WORKFLOW_PATH = ".github/workflows/rc6-security-local-provider-binding-readonly.yml"
WORKFLOW_NAME = "RC6 security local provider binding only (HOLD)"
WORKFLOW_REF = REPO + "/" + WORKFLOW_PATH + "@refs/heads/main"
SCRIPT = "scripts/rc6_rotation_local_binding.py"
PROVIDER_PIN_PATH = "ops/policy/rc6-rotation-provider-pin-v1.json"
# Externally observed provider coordinates; independent of candidate dispatch,
# and not supplied by the credential values or the provider-pin document.
PROVIDER_PIN_SHA256 = "947d7e1c05c706458713f7cd15164c778b946bae7aa87c28c03011abb223705c"
LEGACY_NAMES = rotation.LEGACY_REPOSITORY_NAMES
ENV_PATH = "/environments/production"
POLICY_PATH = ENV_PATH + "/deployment-branch-policies?per_page=100&page=1"
CUSTOM_PROTECTION_PATH = ENV_PATH + "/deployment_protection_rules"
HOLD = 79
MAX_RESULT = 8192
GATE = ("${{ github.repository == 'mbalbo2023/Porota-trading' && github.ref == 'refs/heads/main' "
        "&& github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' "
        "&& github.event_name == 'workflow_dispatch' && github.ref_protected == true "
        "&& github.repository_id == '1338680554' && github.actor_id == '151845499' "
        "&& github.run_attempt == 1 }}")
DIGEST_KEYS = {"provider_pin_sha256", "host_identity_sha256", "key_fingerprint_sha256"}
NO_AUTHORITY = {"effective_host_identity": "NO_VERIFICADO", "guest_authorization": "NO_VERIFICADO",
                "external_authority_authenticated": False, "rotation_authority": False,
                "release_authority": False, "automatic_go": False}


class BindingHold(ValueError):
    """Fixed code only, never untrusted API/credential values."""


def require(ok):
    if not ok:
        raise BindingHold("LOCAL_PROVIDER_BINDING_UNVERIFIED")


def _expected_workflow():
    # Reviewed exact topology, expressions, permissions and credential-step boundary.
    cmd = "/usr/bin/python3 -I -B " + SCRIPT + " "
    token = "${{ github.token }}"
    plan = {"RC6_LOCAL_APPROVAL_JSON": "${{ inputs.approval_json }}",
            "RC6_LOCAL_APPROVAL_SHA256": "${{ vars.RC6_LOCAL_BINDING_APPROVAL_SHA256 }}"}
    prior_meta = {"RC6_LOCAL_METADATA_JSON": "${{ needs.metadata.outputs.metadata_json }}"}
    prior_binding = {"RC6_LOCAL_BINDING_JSON": "${{ needs.local-provider-binding.outputs.binding_json }}"}
    prior_isolation = {"RC6_LOCAL_ISOLATION_SHA256": "${{ steps.isolation.outputs.isolation_sha256 }}"}
    readonly = {"actions": "read", "contents": "read", "issues": "read"}
    job = {"runs-on": "ubuntu-24.04", "timeout-minutes": 5}
    checkout_step = {"name": "Checkout protected main exact run SHA",
        "uses": "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
        "with": {"ref": "${{ github.sha }}", "persist-credentials": False, "fetch-depth": 1}}
    gate = GATE.removeprefix("${{ ").removesuffix(" }}")
    binding_gate = "${{ " + gate + " && needs.metadata.result == 'success' && needs.metadata.outputs.metadata_json != '' }}"
    bad_report = ("${{ !(" + gate + " && needs.metadata.result == 'success' "
                  "&& needs.local-provider-binding.result == 'success' "
                  "&& needs.local-provider-binding.outputs.binding_json != '') }}")
    return {"name": WORKFLOW_NAME,
            "on": {"workflow_dispatch": {"inputs": {"approval_json": {
                "description": "Independently approved exact one-run local-binding plan (non-secret)",
                "type": "string", "required": True}}}},
            "permissions": {},
            "concurrency": {"group": "rc6-unified-paper-deploy", "cancel-in-progress": False},
            "jobs": {
                "metadata": {**job, "if": GATE, "permissions": readonly,
                    "outputs": {"metadata_json": "${{ steps.metadata.outputs.metadata_json }}"},
                    "steps": [checkout_step, {
                        "name": "Verify administrative approval and read-only metadata before production job",
                        "id": "metadata", "env": {"GH_TOKEN": token, **plan}, "run": cmd + "metadata"}]},
                "local-provider-binding": {**job, "needs": "metadata", "if": binding_gate,
                    "environment": "production", "permissions": {"contents": "read"},
                    "outputs": {"binding_json": "${{ steps.binding.outputs.binding_json }}"},
                    "steps": [checkout_step, {
                        "name": "Verify actual local network namespace before injecting legacy values",
                        "id": "isolation", "env": {**plan, **prior_meta}, "run": cmd + "isolation"}, {
                        "name": "Derive digest only inside verified local namespace", "id": "binding",
                        "if": "${{ success() && steps.isolation.outputs.isolation_sha256 != '' }}",
                        "env": {**plan, **prior_meta, **prior_isolation,
                                **{name: "${{ secrets." + name + " }}" for name in LEGACY_NAMES}},
                        "run": cmd + "binding"}]},
                "report": {**job, "needs": ["metadata", "local-provider-binding"], "if": "${{ always() }}",
                    "permissions": readonly, "steps": [
                        {"name": "Reject wrong context or incomplete predecessors", "if": bad_report,
                         "run": "exit 79"}, checkout_step,
                        {"name": "Reobserve metadata and report digest only, remain HOLD",
                         "env": {"GH_TOKEN": token, **plan, **prior_meta, **prior_binding}, "run": cmd + "report"},
                        {"name": "Terminal HOLD, never release authority", "if": "${{ always() }}",
                         "run": "exit 79"}]}}}


def validate_workflow_contract(doc):
    """Exact structure/type check, for the next independent catalogue extension."""
    require(rotation.canonical_digest(doc) == rotation.canonical_digest(_expected_workflow()))


APPROVAL_SCHEMA = "rc6.rotation.local-binding-approval.v4"
APPROVAL_JSON = "RC6_LOCAL_APPROVAL_JSON"
APPROVAL_PIN = "RC6_LOCAL_APPROVAL_SHA256"
APPROVAL_FIELDS = frozenset({"schema", "repository", "operation", "owner_issue", "owner_id",
    "owner_lease_comment", "owner_lease_body_sha256", "owner_lease_updated_at_utc",
    "main_sha", "main_tree_sha", "workflow_id", "workflow_sha256", "provider_pin_sha256",
    "run_number", "run_attempt", "environment_id", "branch_policy_id", "environment_policy_sha256", "issued_at_utc",
    "expires_at_utc", "mutex_group", "cancel_in_progress", "namespace_tool_sha256",
    "python_sha256", "ssh_keygen_sha256", "ubuntu_keyring_sha256", "toolchain_packages", "external_evidence"})
EXTERNAL_EVIDENCE = {"owner_exclusive_lease", "provider_pin_review", "protected_environment_review",
                     "namespace_toolchain_review"}
MAX_APPROVAL = 16 * 1024
MAX_SECRET_INPUT = 192 * 1024
SECRET_INPUT_SCHEMA = "rc6.rotation.local-binding-stdin.v1"
META_SCHEMA = "rc6.rotation.local-binding-metadata.v4"
BINDING_SCHEMA = "rc6.rotation.local-binding-run.v4"
ENV_POLICY_SCHEMA = "rc6.rotation.production-environment-policy.v1"
PROBE_RESULT = {"state": "LOCAL_BINDING_NETWORK_NAMESPACE_MATCH_ONLY", "credential_received": False,
                "automatic_go": False}
SANDBOX_ENV = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp", "LC_ALL": "C.UTF-8"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


def exact(row, keys):
    require(type(row) is dict and set(row) == set(keys))


def parse_object(raw, maximum):
    require(type(raw) in (str, bytes) and 0 < len(raw) <= maximum)
    val = json.loads(raw, object_pairs_hook=metadata.object_pairs,
                     parse_constant=lambda _: require(False))
    require(type(val) is dict)
    return val


class BindingREST(metadata.ReadOnlyREST):
    """Strict GET allowlist; never secret/variable values or mutation routes."""
    def __init__(self, token, run_id, lease_id, workflow_id):
        super().__init__(token, run_id)
        require(metadata.positive(lease_id) and metadata.positive(workflow_id))
        self._paths = {"", "/branches/main", f"/actions/runs/{run_id}/attempts/1",
                       ENV_PATH, POLICY_PATH, CUSTOM_PROTECTION_PATH, f"/issues/comments/{lease_id}",
                       f"/actions/workflows/{workflow_id}"}


def context(env):
    expected = {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPO,
        "GITHUB_REPOSITORY_ID": str(metadata.REPO_ID), "GITHUB_ACTOR": metadata.OWNER,
        "GITHUB_ACTOR_ID": str(metadata.OWNER_ID), "GITHUB_TRIGGERING_ACTOR": metadata.OWNER,
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
        "GITHUB_REF_PROTECTED": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_WORKFLOW_REF": WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1",
    }
    require(all(env.get(key) == value for key, value in expected.items()))
    sha, run_id, number = env.get("GITHUB_SHA"), env.get("GITHUB_RUN_ID"), env.get("GITHUB_RUN_NUMBER")
    require(metadata.sha_valid(sha) and env.get("GITHUB_WORKFLOW_SHA") == sha
            and all(type(v) is str and metadata.DECIMAL.fullmatch(v) for v in (run_id, number)))
    return sha, int(run_id), int(number)


def checkout(sha, root=ROOT):
    def git(*args):
        proc = subprocess.run(["/usr/bin/git", *args], cwd=root, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=10,
                              env={"PATH": "/usr/bin:/bin", "LC_ALL": "C",
                                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        require(proc.returncode == 0 and len(proc.stdout) <= metadata.MAX_JSON)
        return proc.stdout
    require(git("rev-parse", "HEAD") == (sha + "\n").encode("ascii")
            and git("status", "--porcelain", "--untracked-files=all", "--ignored=matching") == b"")
    tree = git("rev-parse", "HEAD^{tree}").decode("ascii").strip()
    require(metadata.sha_valid(tree))
    raw = git("show", "HEAD:" + WORKFLOW_PATH)
    workflow = root / WORKFLOW_PATH
    require(workflow.is_file() and not workflow.is_symlink() and workflow.read_bytes() == raw)
    # Check names only. The checkout token is read-only/non-persisted but
    # the runner orchestrator is NOT certified token-free. Do not mount a
    # checkout with persisted HTTP credential or config redirect names.
    names = git("config", "--local", "--no-includes", "--name-only", "--list").decode("utf-8").lower().splitlines()
    require(not any(k.startswith(("http.", "credential.", "url.", "include.", "includeif.", "core.sshcommand"))
                    for k in names))
    return tree, hashlib.sha256(raw).hexdigest()


def provider_pin(root=ROOT):
    path = root / PROVIDER_PIN_PATH
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 4096)
    value = parse_object(path.read_bytes(), 4096)
    require(rotation.canonical_digest(value) == PROVIDER_PIN_SHA256)
    return value


def approval(env, *, now=None):
    # Approval JSON is untrusted dispatch input. The independent non-secret
    # administrative pin is a repository config variable, NEVER an input or
    # source value. Absent by default => HOLD before any metadata/production.
    pin = env.get(APPROVAL_PIN)
    require(rotation.hex_digest(pin))
    req = parse_object(env.get(APPROVAL_JSON), MAX_APPROVAL)
    exact(req, APPROVAL_FIELDS)
    require(req["schema"] == APPROVAL_SCHEMA and req["repository"] == REPO
            and req["operation"] == "LOCAL_PROVIDER_BINDING_ONLY"
            and type(req["owner_issue"]) is int and req["owner_issue"] == 980
            and type(req["owner_id"]) is int and req["owner_id"] == metadata.OWNER_ID
            and all(metadata.positive(req[key]) for key in ("owner_lease_comment", "workflow_id",
                    "run_number", "environment_id", "branch_policy_id"))
            and type(req["run_attempt"]) is int and req["run_attempt"] == 1
            and req["mutex_group"] == "rc6-unified-paper-deploy" and req["cancel_in_progress"] is False
            and all(metadata.sha_valid(req[k]) for k in ("main_sha", "main_tree_sha"))
            and all(rotation.hex_digest(req[k]) for k in ("owner_lease_body_sha256", "workflow_sha256",
                     "provider_pin_sha256", "python_sha256", "ssh_keygen_sha256", "environment_policy_sha256"))
            and req["provider_pin_sha256"] == PROVIDER_PIN_SHA256)
    exact(req["external_evidence"], EXTERNAL_EVIDENCE)
    exact(req["namespace_tool_sha256"], ("unshare", "bwrap", "setpriv"))
    require(all(rotation.hex_digest(v) for v in (*req["external_evidence"].values(),
                                                *req["namespace_tool_sha256"].values()))
            and len(set(req["external_evidence"].values())) == len(EXTERNAL_EVIDENCE)
            and rotation.canonical_digest(req) == pin)
    try:
        toolchain.validate_package_pins(req)
    except (ValueError, TypeError, AttributeError, KeyError):
        raise BindingHold("LOCAL_PROVIDER_BINDING_TOOLCHAIN_APPROVAL_UNVERIFIED") from None
    clock = datetime.now(timezone.utc) if now is None else now
    issued, expires = rotation.timestamp(req["issued_at_utc"]), rotation.timestamp(req["expires_at_utc"])
    require(rotation.timestamp(req["owner_lease_updated_at_utc"]) <= issued <= clock < expires
            and 0 < (expires-issued).total_seconds() <= 600)
    sha, run_id, number = context(env)
    tree, workflow_sha = checkout(sha)
    require((sha, tree, workflow_sha, number) == (req["main_sha"], req["main_tree_sha"],
             req["workflow_sha256"], req["run_number"]))
    provider_pin()
    return req


def verify_run_window(created, started, req):
    # A pre-existing queued dispatch can match a predicted run_number.
    # The API must observe creation and the first start within the approval,
    # never infer them from the local job or the current time.
    try:
        creation, start = rotation.timestamp(created), rotation.timestamp(started)
        issued, expires = rotation.timestamp(req["issued_at_utc"]), rotation.timestamp(req["expires_at_utc"])
    except rotation.RotationHold:
        require(False)
    require(issued <= creation <= start <= datetime.now(timezone.utc) < expires)
    return created, started


def verify_run(run, sha, run_id, req):
    require(type(run.get("id")) is int and run["id"] == run_id
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("name") == WORKFLOW_NAME and metadata.positive(run.get("workflow_id"))
            and run["workflow_id"] == req["workflow_id"]
            and type(run.get("run_number")) is int and run["run_number"] == req["run_number"]
            and run.get("head_sha") == sha and run.get("head_branch") == "main"
            and run.get("event") == "workflow_dispatch"
            and run.get("status") == "in_progress" and run.get("conclusion") is None
            and run.get("path") in {WORKFLOW_PATH, WORKFLOW_PATH + "@refs/heads/main",
                                    WORKFLOW_PATH + "@main", WORKFLOW_PATH + "@" + sha}
            and metadata.repo_matches(run.get("repository"))
            and metadata.repo_matches(run.get("head_repository"))
            and metadata.actor_matches(run.get("actor"))
            and metadata.actor_matches(run.get("triggering_actor")))
    return verify_run_window(run.get("created_at"), run.get("run_started_at"), req)


def environment_policy(client):
    env = client.get(ENV_PATH)
    require(env.get("name") == "production" and metadata.positive(env.get("id"))
            and rotation.canonical_digest(env.get("deployment_branch_policy")) ==
                rotation.canonical_digest({"protected_branches": False, "custom_branch_policies": True}))
    # GET environment documents protection_rules, but not a guaranteed
    # can_admins_bypass member. Accept strictly explicit boolean false if
    # observed, never infer from absence, UI, branch rules, or external input.
    # No fallback currently: an undocumented/missing field means HOLD before
    # successful metadata can admit the production credential job.
    require(env.get("can_admins_bypass") is False)
    rules = env.get("protection_rules")
    require(type(rules) is list and len(rules) == 1)
    rule = rules[0]
    exact(rule, ("id", "node_id", "type"))
    require(metadata.positive(rule["id"]) and rule["type"] == "branch_policy"
            and type(rule["node_id"]) is str and 0 < len(rule["node_id"]) <= 256
            and rule["node_id"].isascii() and rule["node_id"].isprintable()
            and not any(ch.isspace() for ch in rule["node_id"]))
    policies = client.get(POLICY_PATH)
    rows = policies.get("branch_policies")
    require(type(policies.get("total_count")) is int and policies["total_count"] == 1
            and type(rows) is list and len(rows) == 1)
    row = rows[0]
    require(type(row) is dict and metadata.positive(row.get("id"))
            and row.get("type") == "branch" and row.get("name") == "main")
    # Custom deployment rules have a separate documented GET route and
    # are not necessarily described by the environment protection_rules.
    custom = client.get(CUSTOM_PROTECTION_PATH)
    exact(custom, ("total_count", "custom_deployment_protection_rules"))
    require(type(custom["total_count"]) is int and custom["total_count"] == 0
            and type(custom["custom_deployment_protection_rules"]) is list
            and not custom["custom_deployment_protection_rules"])
    snapshot = {"schema": ENV_POLICY_SCHEMA, "environment_id": env["id"],
                "deployment_branch_policy": env["deployment_branch_policy"],
                "branch_policies": [{key: row[key] for key in ("id", "type", "name")}],
                "protection_rules": rules,
                "custom_deployment_protection_rules": custom["custom_deployment_protection_rules"],
                "can_admins_bypass": env["can_admins_bypass"]}
    return env["id"], row["id"], rotation.canonical_digest(snapshot)


def verify_lease(client, req):
    row = client.get(f"/issues/comments/{req['owner_lease_comment']}")
    body = row.get("body")
    require(type(row.get("id")) is int and row["id"] == req["owner_lease_comment"]
            and row.get("issue_url") == "https://api.github.com/repos/" + REPO + "/issues/980"
            and metadata.actor_matches(row.get("user"))
            and type(body) is str and 0 < len(body) <= metadata.MAX_JSON
            and hashlib.sha256(body.encode("utf-8")).hexdigest() == req["owner_lease_body_sha256"]
            and row.get("updated_at") == req["owner_lease_updated_at_utc"])
    # This binds an observed lease comment, not proof that no later lease
    # superseded it. The administrative approval must independently verify
    # active exclusivity; the same metadata is reobserved after binding.


def _expected_metadata(env, req, created, started):
    sha, run_id, number = context(env)
    verify_run_window(created, started, req)
    return {"schema": META_SCHEMA, "run_id": run_id, "run_number": number, "run_attempt": 1,
            "main_sha": sha, "main_tree_sha": req["main_tree_sha"],
            "workflow_sha256": req["workflow_sha256"], "workflow_id": req["workflow_id"],
            "environment_id": req["environment_id"], "main_branch_policy_id": req["branch_policy_id"],
            "environment_policy_sha256": req["environment_policy_sha256"],
            "run_created_at_utc": created, "run_started_at_utc": started,
            "owner_lease_comment": req["owner_lease_comment"],
            "owner_lease_body_sha256": req["owner_lease_body_sha256"],
            "approval_sha256": rotation.canonical_digest(req), "provider_pin_sha256": PROVIDER_PIN_SHA256}


def metadata_envelope(env, client):
    require(not any(env.get(key) for key in LEGACY_NAMES))
    req = approval(env)
    sha, run_id, _ = context(env)
    uri = f"/actions/runs/{run_id}/attempts/1"
    times = None
    for _ in range(2):
        repo = client.get("")
        require(metadata.repo_matches(repo) and metadata.actor_matches(repo.get("owner"))
                and repo.get("default_branch") == "main")
        observed_times = verify_run(client.get(uri), sha, run_id, req)
        require(times is None or times == observed_times)
        times = observed_times
        workflow = client.get(f"/actions/workflows/{req['workflow_id']}")
        require(type(workflow.get("id")) is int and workflow["id"] == req["workflow_id"]
                and workflow.get("name") == WORKFLOW_NAME and workflow.get("path") == WORKFLOW_PATH
                and workflow.get("state") == "active")
        require(metadata.branch_sha(client.get("/branches/main"), "main", True) == sha)
        require(environment_policy(client) == (req["environment_id"], req["branch_policy_id"],
                req["environment_policy_sha256"]))
        verify_lease(client, req)
    require(rotation.canonical_digest(approval(env)) == rotation.canonical_digest(req))
    return _expected_metadata(env, req, *times)


def metadata_digest(env, client):
    return rotation.canonical_digest(metadata_envelope(env, client))


def verified_metadata(env, req):
    value = parse_object(env.get("RC6_LOCAL_METADATA_JSON"), MAX_RESULT)
    require(rotation.canonical_digest(value) == rotation.canonical_digest(_expected_metadata(
        env, req, value.get("run_created_at_utc"), value.get("run_started_at_utc"))))
    return value


def validate_binding(result, pin):
    require(type(result) is dict and set(result) == {"schema", "state", *DIGEST_KEYS, *NO_AUTHORITY}
            and result["schema"] == "rc6.rotation.local-provider-binding.v1"
            and result["state"] == "LOCAL_BINDING_MATCHED_HOLD"
            and all(rotation.hex_digest(result[k]) for k in DIGEST_KEYS)
            and result["provider_pin_sha256"] == PROVIDER_PIN_SHA256
            and result["key_fingerprint_sha256"] == pin["provider_key_fingerprint_sha256"]
            and rotation.canonical_digest({key: result[key] for key in NO_AUTHORITY}) ==
                rotation.canonical_digest(NO_AUTHORITY))
    return result


def prepare_binding_toolchain(req):
    # Called only by the approved pre-secret isolation stage. The signed
    # public-package setup is gone before the real network namespace probe.
    try:
        with tempfile.TemporaryDirectory(prefix="rc6-binding-toolchain-") as directory:
            toolchain.prepare(req, Path(directory))
        verify_toolchain(req)
    except (ValueError, TypeError, OSError, subprocess.SubprocessError):
        raise BindingHold("LOCAL_PROVIDER_BINDING_TOOLCHAIN_UNVERIFIED") from None


def verify_toolchain(req):
    require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid() != 0
            and 0 not in os.getgroups())
    namespace.verify_tools(req["namespace_tool_sha256"])
    for path, pin in ((Path(sys.executable).resolve(strict=True), req["python_sha256"]),
                      (Path("/usr/bin/ssh-keygen"), req["ssh_keygen_sha256"])):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid != os.getuid()
                and not info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022)
                and 0 < info.st_size <= 128 * 1024 * 1024)
        raw = path.read_bytes()
        require(len(raw) == info.st_size and hashlib.sha256(raw).hexdigest() == pin)


_CHILD = r"""
# namespace.CHECK already validated PID1, caps/NNP and five fresh namespaces.
import os, sys
from pathlib import Path
if (any(os.environ.get(k) for k in ('GH_TOKEN','GITHUB_TOKEN','DO_HOST','DO_USER','DO_SSH_KEY','DO_KNOWN_HOSTS','RC6_EXPECTED_DO_ID','RC6_EXPECTED_DO_REGION'))
        or Path('/run').exists()
        or [line.strip().split(':')[0] for line in Path('/proc/net/dev').read_text().splitlines()[2:]] != ['lo']
        or len(Path('/proc/net/route').read_text().splitlines()) > 1):
    raise SystemExit(79)
sys.path.insert(0, sys.argv[1])
from scripts.rc6_rotation_local_binding import sandbox_worker
raise SystemExit(sandbox_worker(sys.argv[2]))
"""


def sandbox_worker(mode):
    """Only entered after the pinned namespace bootstrap, not a public CLI."""
    try:
        require(os.getpid() == 1 and mode in ("probe", "binding"))
        data = parse_object(sys.stdin.buffer.read(MAX_SECRET_INPUT + 1), MAX_SECRET_INPUT)
        if mode == "probe":
            require(data == {"schema": SECRET_INPUT_SCHEMA, "mode": "probe"})
            result = PROBE_RESULT
        else:
            exact(data, ("schema", "values"))
            require(data["schema"] == SECRET_INPUT_SCHEMA)
            values = data["values"]
            exact(values, LEGACY_NAMES)
            require(all(type(v) is str and v.isascii() and 0 < len(v) < 32768 for v in values.values()))
            pin = provider_pin()
            result = validate_binding(precheck.observe_legacy_provider_binding(pin, PROVIDER_PIN_SHA256, values), pin)
        sys.stdout.write(canonical(result))
        return 0
    except Exception:
        return HOLD  # no parser/credential details, no stderr payload


def isolated_exchange(req, mode, values=None):
    # Explicit same-run trusted namespace boundary. Secret material is NEVER
    # an argv/env argument, mounted file, GitHub output or log. The trusted
    # outer runner step already receives the six values, so this does not
    # certify physical custody or exclude a malicious runner orchestrator.
    verify_toolchain(req)
    require(mode in ("probe", "binding"))
    payload = {"schema": SECRET_INPUT_SCHEMA, "mode": "probe"} if mode == "probe" else {
        "schema": SECRET_INPUT_SCHEMA, "values": values}
    raw = canonical(payload).encode("ascii")
    require(0 < len(raw) <= MAX_SECRET_INPUT)
    argv = namespace.command(pins=req["namespace_tool_sha256"], root=ROOT, plugin_files=[],
                             writable=[], python_code=_CHILD, args=[str(ROOT), mode], env=SANDBOX_ENV)
    proc = subprocess.Popen(argv, cwd="/", env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            close_fds=True, start_new_session=True)
    try:
        stdout, _ = proc.communicate(raw, timeout=30)
    except BaseException:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
        raise
    require(proc.returncode == 0 and type(stdout) is bytes and 0 < len(stdout) <= MAX_RESULT)
    return parse_object(stdout, MAX_RESULT)


def isolation_digest(req, meta):
    return rotation.canonical_digest({"schema": "rc6.rotation.local-binding-isolation.v1",
                "metadata_sha256": rotation.canonical_digest(meta), "approval_sha256": rotation.canonical_digest(req),
                "namespace_probe": PROBE_RESULT})


def isolation(env):
    require(not any(env.get(key) for key in (*LEGACY_NAMES, "GH_TOKEN", "GITHUB_TOKEN")))
    req = approval(env)
    meta = verified_metadata(env, req)
    prepare_binding_toolchain(req)
    require(rotation.canonical_digest(approval(env)) == rotation.canonical_digest(req))
    require(rotation.canonical_digest(isolated_exchange(req, "probe")) == rotation.canonical_digest(PROBE_RESULT))
    require(rotation.canonical_digest(approval(env)) == rotation.canonical_digest(req))
    return isolation_digest(req, meta)


def binding(env):
    require(not env.get("GH_TOKEN") and not env.get("GITHUB_TOKEN"))
    req = approval(env)
    meta = verified_metadata(env, req)
    proof = isolation_digest(req, meta)
    require(env.get("RC6_LOCAL_ISOLATION_SHA256") == proof)
    # Reprove kernel isolation in the same runner before reading values from
    # the step environment or constructing the credential-bearing stdin.
    require(rotation.canonical_digest(isolated_exchange(req, "probe")) == rotation.canonical_digest(PROBE_RESULT))
    require(rotation.canonical_digest(approval(env)) == rotation.canonical_digest(req))
    values = {name: env.get(name) for name in LEGACY_NAMES}
    require(all(type(v) is str and v.isascii() and 0 < len(v) < 32768 for v in values.values()))
    result = validate_binding(isolated_exchange(req, "binding", values), provider_pin())
    require(rotation.canonical_digest(approval(env)) == rotation.canonical_digest(req))
    return {"schema": BINDING_SCHEMA, "metadata_sha256": rotation.canonical_digest(meta),
            "approval_sha256": rotation.canonical_digest(req), "isolation_sha256": proof,
            "local_binding": result}


def report(env, client):
    require(not any(env.get(key) for key in LEGACY_NAMES))
    req = approval(env)
    previous = verified_metadata(env, req)
    require(rotation.canonical_digest(metadata_envelope(env, client)) == rotation.canonical_digest(previous))
    envelope = parse_object(env.get("RC6_LOCAL_BINDING_JSON"), MAX_RESULT)
    exact(envelope, ("schema", "metadata_sha256", "approval_sha256", "isolation_sha256", "local_binding"))
    require(rotation.canonical_digest({k: v for k, v in envelope.items() if k != "local_binding"}) ==
            rotation.canonical_digest({"schema": BINDING_SCHEMA,
                "metadata_sha256": rotation.canonical_digest(previous), "approval_sha256": rotation.canonical_digest(req),
                "isolation_sha256": isolation_digest(req, previous)}))
    result = validate_binding(envelope["local_binding"], provider_pin())
    return {**result, "run_id": previous["run_id"], "run_number": previous["run_number"], "run_attempt": 1,
            "main_sha": previous["main_sha"], "main_tree_sha": previous["main_tree_sha"],
            "workflow_sha256": previous["workflow_sha256"], "metadata_sha256": rotation.canonical_digest(previous),
            "environment_policy_sha256": previous["environment_policy_sha256"],
            "run_created_at_utc": previous["run_created_at_utc"], "run_started_at_utc": previous["run_started_at_utc"],
            "environment_administrator_bypass_rest_observation": "EXPLICIT_FALSE_ONLY",
            "approval_sha256": rotation.canonical_digest(req), "isolation_sha256": envelope["isolation_sha256"],
            "binding_observation_sha256": rotation.canonical_digest(envelope),
            "security_precheck_receipt": False, "mutation_authority": False,
            "main_protection_details": "NO_VERIFICADO", "administrator_bypass": "NO_VERIFICADO",
            "owner_exclusivity": "NO_VERIFICADO", "runner_token_free_certified": False,
            "physical_custody_certified": False, "legacy_repository_secret_scope": "NO_VERIFICADO",
            "environment_secret_shadowing": "NO_VERIFICADO"}


def _output(env, name, value):
    require(name in {"metadata_json", "isolation_sha256", "binding_json"} and type(value) is str
            and 0 < len(value) <= MAX_RESULT and "\n" not in value and "\r" not in value)
    with open(env["GITHUB_OUTPUT"], "a", encoding="ascii") as out:
        out.write(name + "=" + value + "\n")


def main(argv=None, env=None):
    try:
        argv = sys.argv[1:] if argv is None else argv
        env = os.environ if env is None else env
        require(argv in (["metadata"], ["isolation"], ["binding"], ["report"]))
        stage = argv[0]
        if stage == "isolation":
            _output(env, "isolation_sha256", isolation(env))
            return 0
        if stage == "binding":
            _output(env, "binding_json", canonical(binding(env)))
            return 0
        require(not any(env.get(key) for key in LEGACY_NAMES))
        req = approval(env)
        _, run_id, _ = context(env)
        client = BindingREST(env.get("GH_TOKEN"), run_id, req["owner_lease_comment"], req["workflow_id"])
        if stage == "metadata":
            _output(env, "metadata_json", canonical(metadata_envelope(env, client)))
            return 0
        print(canonical(report(env, client)))
    except Exception:
        print('{"state":"LOCAL_PROVIDER_BINDING_UNVERIFIED_HOLD","rotation_authority":false,"release_authority":false,"automatic_go":false}')
    return HOLD  # even successful digest observation cannot release/rotate


if __name__ == "__main__":
    raise SystemExit(main())
