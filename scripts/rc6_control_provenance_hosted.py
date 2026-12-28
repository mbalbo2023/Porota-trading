"""Manual post-merge synthetic hosted canary driver; never release authority.

The current fixture executes the existing strict namespace runner. Historical
bytes are intentionally fictional fixture witnesses, NOT historical execution.
Only bounded synthetic bytes cross the job output channel; never use it for
private production evidence. The independent job calls the existing issuer and
publishes only the disjoint synthetic transport envelope. REST consumer stays
HOLD regardless of observation.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET

from scripts import rc6_control_provenance_canary as canary
from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_control_partition_namespace as namespace
from scripts import rc6_hosted_binding_toolchain as binding_toolchain
from scripts import rc6_hosted_toolchain_measurement as measurement
from scripts import rc6_dual_suite_plan as dual
from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_ci_pytest_identity as identity
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

ROOT = Path(__file__).resolve().parents[1]
MAX_FIXTURE = 48 * 1024
MAX_MEMBER = 8 * 1024
SCHEMA = "rc6.synthetic-hosted-collector-fixture.v1"
REPO_ID = 1338680554
OWNER_ID = 151845499
OWNER = "mbalbo2023"
FILES = {"collected.json", "executed.json", "junit.xml"}
# The issuer independently limits input to this exact synthetic scope.
SYNTHETIC_SCOPE = {
    "current_modules": ["tests/test_first.py", "tests/test_second.py"],
    "historical_modules": ["tests/test_history.py"],
    "historical_exact_nodes": ["tests/test_first.py::TestPhase::test_moved"],
    "historical_whole_module_nodes": ["tests/test_history.py::test_whole"],
}
SYNTHETIC_CURRENT = ["tests/test_first.py::TestPhase::test_pass",
                     "tests/test_second.py::test_values[uno]", "tests/test_second.py::test_values[dos]"]
SYNTHETIC_PLAN = {"schema": "rc6.dual-suite-plan.v4", "state": "SOURCE_BRIDGE_HOLD_PROPOSAL",
                  "historical_commit": dual.HISTORY, "historical_tree": dual.HISTORY_TREE,
                  "release_receipt_trust": "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER",
                  "application_partition_activated": False, "automatic_go": False,
                  "future_control": SYNTHETIC_SCOPE}



class HostedHold(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise HostedHold("HOSTED_SYNTHETIC_CANARY_" + code)


def exact(value, keys):
    return type(value) is dict and set(value) == set(keys)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def hex_pin(value, length):
    require(type(value) is str and bool(re.fullmatch(f"[0-9a-f]{{{length}}}", value))
            and value != "0" * length, "PIN")
    return value


def positive(raw):
    require(type(raw) is str and re.fullmatch(r"[1-9][0-9]{0,18}", raw) is not None
            and int(raw) < 2**63, "ID")
    return int(raw)


def trusted_context(env=os.environ):
    sha = hex_pin(env.get("RC6_EXPECTED_SHA"), 40)
    expected = {"main_sha": sha, "run_id": positive(env.get("GITHUB_RUN_ID")),
                "run_attempt": 1, "workflow_id": positive(env.get("RC6_WORKFLOW_ID"))}
    values = {
        "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "GITHUB_REPOSITORY": canary.REPO,
        "GITHUB_REPOSITORY_ID": str(REPO_ID), "GITHUB_REF": "refs/heads/main",
        "GITHUB_REF_PROTECTED": "true", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_ACTOR": OWNER, "GITHUB_TRIGGERING_ACTOR": OWNER, "GITHUB_ACTOR_ID": str(OWNER_ID),
        "GITHUB_SHA": sha, "GITHUB_WORKFLOW_SHA": sha, "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": f"{canary.REPO}/{canary.WORKFLOW_PATH}@refs/heads/main",
    }
    require(all(env.get(k) == v for k, v in values.items()), "DISPATCH_CONTEXT")
    require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid() != 0
            and 0 not in os.getgroups(), "NONROOT_REQUIRED")
    require(subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                    text=True, timeout=10).strip() == sha, "CHECKOUT_SHA")
    require(digest((ROOT / canary.WORKFLOW_PATH).read_bytes()) ==
            hex_pin(env.get("RC6_WORKFLOW_SHA256"), 64), "WORKFLOW_BYTES")
    require(sys.version_info[:2] == (3, 12) and
            digest(Path(sys.executable).resolve(strict=True).read_bytes()) ==
            hex_pin(env.get("RC6_PYTHON_SHA256"), 64), "PYTHON_PIN")
    return expected


def tool_pins(env=os.environ):
    return {name: hex_pin(env.get(f"RC6_{name.upper()}_SHA256"), 64)
            for name in ("unshare", "bwrap", "setpriv")}


def package_version(raw):
    require(type(raw) is str and re.fullmatch(r"[0-9][A-Za-z0-9.+:~_-]{0,80}", raw),
            "PACKAGE_VERSION")
    return raw


def prepare(env=os.environ):
    context = trusted_context(env)
    pins = tool_pins(env)
    versions = {"bubblewrap": package_version(env.get("RC6_BWRAP_VERSION")),
                "util-linux": package_version(env.get("RC6_UTIL_LINUX_VERSION"))}
    # This synthetic canary has independently reviewed dispatch binary/version
    # pins, not a production-binding approval. Authenticate the exact bwrap
    # archive with the independently pinned Ubuntu keyring and *current* signed
    # APT index. Never use a runner keyring, sudo APT, maintainer scripts, or
    # replace the installed util-linux/system Python to satisfy the pins.
    with tempfile.TemporaryDirectory(prefix="rc6-synthetic-toolchain-") as directory:
        work = Path(directory)
        measurement.gate_host(work, {"source_sha": context["main_sha"]})
        keyring = binding_toolchain.pinned_anchor(
            work, {"ubuntu_keyring_sha256": measurement.ANCHOR_KEY_SHA256})
        expected_keyring = (measurement.ANCHOR_KEY_SHA256, measurement.ANCHOR_KEY_SIZE)
        measurement.isolated_apt(work, keyring)
        clean = measurement.clean_env(work)

        def cmd(argv, *, timeout=30, cwd=work):
            return measurement._run(argv, cwd=cwd, env=clean, timeout=timeout)

        fields = cmd(["/usr/bin/dpkg-query", "-W", "-f=${Status}\\t${Architecture}\\t${Version}",
                      "util-linux"]).strip().split("\t")
        require(fields == ["install ok installed", "amd64", versions["util-linux"]], "PACKAGE_PIN")
        cmd(["/usr/bin/apt-get", "update"], timeout=180)
        version = versions["bubblewrap"]
        deb_sha, deb_size = measurement.package_metadata(
            cmd(["/usr/bin/apt-cache", "show", f"bubblewrap:amd64={version}"]), "bubblewrap", version)
        # approved_binary independently rechecks the exact metadata row, DEB
        # bytes/identity and the extracted executable against the dispatch pin.
        row = {"version": version, "architecture": "amd64",
               "deb_sha256": deb_sha, "deb_size": deb_size,
               "binaries": {"bwrap": {"archive_sha256": pins["bwrap"], "installed_sha256": None}}}
        bwrap = binding_toolchain.approved_binary(work, "bubblewrap", "bwrap", row, cmd)
        require(measurement.digest_file(keyring, maximum=4*1024*1024) == expected_keyring, "ANCHOR_DRIFT")
        # Only an absent executable may be installed via the helper's fixed
        # sudo install command (root:root 0755); mismatched existing bytes HOLD.
        binding_toolchain.install_bwrap_if_absent(bwrap, pins["bwrap"], cmd)
        require(measurement.digest_file(keyring, maximum=4*1024*1024) == expected_keyring, "ANCHOR_DRIFT")
    namespace.verify_tools(pins)
    venv = Path(env["RUNNER_TEMP"]) / "rc6-hosted-control-venv"
    require(not venv.exists() and not venv.is_symlink(), "VENV_EXISTS")
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, timeout=60)
    python = venv / "bin/python"
    subprocess.run([str(python), "-m", "pip", "install", "--require-hashes", "--only-binary=:all:",
                    "--no-deps", "--no-cache-dir", "-r", str(ROOT / ".github/requirements-control-canary.txt")],
                   check=True, timeout=240)
    subprocess.run([str(python), "-m", "pip", "check"], check=True, timeout=30)
    print("SYNTHETIC_HOSTED_PREPARE_MATCH_ONLY")


def _fixture_class():
    # Reuse reviewed miniature checkout and tests. NEVER load product tests
    # or caller-supplied modules into the independent issuer domain.
    path = ROOT / "tests/test_rc6_control_partition_runner.py"
    spec = importlib.util.spec_from_file_location("rc6_reviewed_synthetic_runner_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.RunnerCanary


def _historical_fixture(plan):
    # Explicit synthetic historical witness; no historical suite ran here.
    scope = plan["future_control"]
    nodes = sorted(scope["historical_exact_nodes"] + scope["historical_whole_module_nodes"])
    manifest = shards.manifest(dual.HISTORY, dual.HISTORY_TREE, nodes)
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", tests=str(len(nodes)), errors="0", failures="0", skipped="0")
    for node in nodes:
        case = ET.SubElement(suite, "testcase", name="synthetic-historical-witness")
        props = ET.SubElement(case, "properties")
        ET.SubElement(props, "property", name=identity.PROPERTY, value=identity.nodeid_digest(node))
    raw = canonical(manifest)
    return manifest, {"collected.json": raw, "executed.json": raw,
                      "junit.xml": ET.tostring(root, encoding="utf-8")}


def collect_fixture(context, pins):
    fixture = _fixture_class()()
    try:
        fixture.setUp()
        fixture.expected.update(run_id=context["run_id"], run_attempt=context["run_attempt"])
        result = fixture.run_phase(namespace_tool_pins=pins)
        require(result.get("namespace_drain_observed") is True and result.get("isolated_output_sealed") is True
                and result.get("automatic_go") is False and result.get("release_authority") is False
                and result.get("physical_custody_certified") is False, "STRICT_FIXTURE_REQUIRED")
        path = Path(result["local_evidence_dir"])
        require(path.parent == fixture.evidence and stat.S_IMODE(path.stat().st_mode) == 0o500,
                "FIXTURE_OUTPUT")
        current = {name: (path / name).read_bytes() for name in FILES}
        require(all(0 < len(raw) <= MAX_MEMBER and digest(raw) == result["file_sha256"][name]
                    for name, raw in current.items()), "FIXTURE_MEMBERS")
        historical_anchor, historical = _historical_fixture(fixture.plan)
        # Independent approved synthetic collection, defined by fixture source
        # rather than trusting the manifest emitted by the subprocess.
        require(fixture.plan == SYNTHETIC_PLAN, "FIXTURE_SCOPE")
        current_anchor = shards.manifest(fixture.expected["candidate_sha"],
                                         fixture.expected["candidate_tree_sha"], SYNTHETIC_CURRENT)
        files = {"HISTORICAL": historical, "CURRENT": current}
        plan_sha = dual.canonical_digest(fixture.plan)
        anchors = {}
        for phase, anchor in (("HISTORICAL", historical_anchor), ("CURRENT", current_anchor)):
            anchors[phase] = {"identity": fixture.expected, "phase": phase,
                              "scope_sha256": dual._scope_digest(fixture.plan, phase),
                              "plan_sha256": plan_sha, "collected_manifest": anchor,
                              "pytest_exit_code": 0, "file_sha256": {n: digest(b) for n,b in files[phase].items()}}
        data = {"schema": SCHEMA, "context": context, "historical_is_fixture": True,
                "automatic_go": False, "plan": fixture.plan, "expected": fixture.expected,
                "anchors": anchors, "files": {phase: {name: base64.b64encode(raw).decode("ascii")
                  for name, raw in row.items()} for phase,row in files.items()}}
        encoded = base64.b64encode(canonical(data)).decode("ascii")
        require(0 < len(encoded) <= MAX_FIXTURE, "FIXTURE_BOUND")
        return encoded
    finally:
        fixture.doCleanups()


def fixture_bytes(encoded):
    require(type(encoded) is str and 0 < len(encoded) <= MAX_FIXTURE, "FIXTURE_BOUND")
    return base64.b64decode(encoded, validate=True)


def issue_fixture(context, encoded, expected_fixture_sha256):
    raw = fixture_bytes(encoded)
    require(digest(raw) == hex_pin(expected_fixture_sha256, 64), "COLLECTOR_FIXTURE_COMMITMENT")
    data = rest.load_unique_json(raw)
    require(canonical(data) == raw, "FIXTURE_CANONICAL_BYTES")
    require(exact(data, ("schema", "context", "historical_is_fixture", "automatic_go", "plan", "expected", "anchors", "files"))
            and data["schema"] == SCHEMA and canonical(data["context"]) == canonical(context)
            and data["historical_is_fixture"] is True and data["automatic_go"] is False,
            "FIXTURE_IDENTITY")
    expected = data["expected"]
    require(data["plan"] == SYNTHETIC_PLAN and data["plan"]["automatic_go"] is False
            and expected.get("candidate_sha") != context["main_sha"]
            and expected.get("run_id") == context["run_id"] and expected.get("run_attempt") == 1,
            "FIXTURE_SCOPE_OR_ATTEMPT")
    historical, _ = _historical_fixture(SYNTHETIC_PLAN)
    current = shards.manifest(expected["candidate_sha"], expected["candidate_tree_sha"], SYNTHETIC_CURRENT)
    require(data["anchors"]["HISTORICAL"]["collected_manifest"] == historical
            and data["anchors"]["CURRENT"]["collected_manifest"] == current, "FIXTURE_COLLECTION")
    require(exact(data["files"], issuer.PHASES), "FIXTURE_PHASES")
    files = {}
    for phase, row in data["files"].items():
        require(exact(row, FILES), "FIXTURE_MEMBERS")
        files[phase] = {name: base64.b64decode(raw, validate=True) for name, raw in row.items()}
        require(all(0 < len(raw) <= MAX_MEMBER for raw in files[phase].values()), "FIXTURE_BOUND")
    result = issuer.propose_sealed_control_receipt(
        plan=data["plan"], expected=expected,
        trusted_plan_sha256=dual.canonical_digest(data["plan"]), anchors=data["anchors"], phase_files=files)
    require(result.get("status") == "PROPOSED_SEALED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY"
            and result.get("trusted_provenance") == "NO_VERIFICADO"
            and all(result.get(flag) is False for flag in ("automatic_go", "release_authority",
                    "artifact_admission", "runtime_authority", "physical_custody_certified"))
            and [row["collected"] for row in result["receipt"]["partitions"]] == [2, 3], "FIXTURE_ISSUER")
    # Do NOT return, log or upload the internally compared release-shaped
    # fixture receipt. Only the existing disjoint synthetic wire format.
    return canonical({"schema": canary.PAYLOAD_SCHEMA, "purpose": "SYNTHETIC_TRANSPORT_ONLY",
                       "run_id": context["run_id"], "run_attempt": 1,
                       "fixture_sha256": expected_fixture_sha256,
                       "issuer_receipt_sha256": digest(canonical(result["receipt"])),
                       "automatic_go": False})


def _projection(row, keys):
    require(type(row) is dict and all(key in row for key in keys), "REST_FIELDS")
    return {key: row[key] for key in keys}


def observe(client, context, workflow_sha256, commitments):
    prefix = "/repos/" + canary.REPO
    run_path = f"{prefix}/actions/runs/{context['run_id']}"
    attempt_path = run_path + "/attempts/1"
    main = client.get_json(prefix + "/git/ref/heads/main")
    require(main.get("ref") == "refs/heads/main" and main.get("object", {}).get("type") == "commit"
            and main["object"]["sha"] == context["main_sha"], "REST_MAIN_DRIFT")
    raw = dual._contents_bytes(client.get_json(prefix + "/contents/" + canary.WORKFLOW_PATH
                              + "?ref=" + context["main_sha"]), canary.WORKFLOW_PATH)
    require(digest(raw) == workflow_sha256, "REST_WORKFLOW_PIN")
    workflow = _projection(client.get_json(f"{prefix}/actions/workflows/{context['workflow_id']}"),
                           ("id", "path", "name", "state"))
    rows = {}
    for name, path in (("run", run_path), ("attempt", attempt_path)):
        row = client.get_json(path)
        require(all(row.get(key, {}).get("login") == OWNER and row[key].get("id") == OWNER_ID
                    for key in ("actor", "triggering_actor")) and all(row.get(key, {}).get("id") == REPO_ID
                    for key in ("repository", "head_repository")), "REST_DISPATCH_ACTOR")
        rows[name] = _projection(row, ("id", "run_attempt", "workflow_id", "head_sha", "head_branch",
                    "path", "name", "event", "status", "conclusion", "run_started_at"))
        rows[name].update({k: _projection(row[k], ("full_name",)) for k in ("repository", "head_repository")})
    jobs = client.get_json(attempt_path + "/jobs?per_page=100")
    projected_jobs = []
    for row in jobs["jobs"]:
        projected = _projection(row, ("id", "name", "run_id", "run_attempt", "head_sha", "status",
                                     "conclusion", "started_at", "completed_at"))
        projected["steps"] = [_projection(s, ("number", "name", "status", "conclusion")) for s in row["steps"]]
        projected_jobs.append(projected)
    matches = [row for row in projected_jobs if row["name"] == canary.JOB_NAMES[3]]
    require(len(matches) == 1 and matches[0]["status"] == "in_progress", "REST_CONSUMER")
    require(exact(commitments, canary.COMMITMENT_FIELDS), "JOB_OUTPUT_COMMITMENTS")
    expected = {**context, "consumer_job_id": matches[0]["id"],
                **{key: hex_pin(value, 64) for key, value in commitments.items()}}
    listing = client.get_json(run_path + "/artifacts?per_page=100")
    require(type(listing.get("total_count")) is int and listing["total_count"] == 1, "REST_ARTIFACT_SET")
    chosen = rest._select_attempt_artifact(listing, canary.artifact_name(expected))
    keys = ("id", "name", "expired", "digest", "size_in_bytes", "created_at", "updated_at")
    artifact = client.get_json(f"{prefix}/actions/artifacts/{chosen['id']}")
    artifact_row = _projection(artifact, keys)
    artifact_row["workflow_run"] = _projection(artifact["workflow_run"], ("id", "head_sha"))
    return expected, {**rows, "workflow": workflow, "jobs": {"total_count": jobs["total_count"],
        "jobs": projected_jobs}, "artifact": artifact_row, "listing": {"total_count": 1,
        "artifacts": [_projection(chosen, keys)]}}


def consume(context, env=os.environ):
    client = rest.GitHubReadOnlyREST(env["GH_TOKEN"])
    pin = hex_pin(env.get("RC6_WORKFLOW_SHA256"), 64)
    commitments = {key: hex_pin(env.get("RC6_SYNTHETIC_" + key.upper()), 64)
                   for key in canary.COMMITMENT_FIELDS}
    expected, first = observe(client, context, pin, commitments)
    raw = client.get_zip(first["artifact"]["id"])
    again, last = observe(client, context, pin, commitments)
    require(expected == again, "REST_CONSUMER_DRIFT")
    result = canary.verify_injected_transport(expected=expected, observed=first, reobserved=last, raw_zip=raw)
    # Actual network acquisition, disjoint synthetic evidence only. The
    # underlying pure verifier's flags are not reinterpreted as trust/GO.
    print(json.dumps({**result, "status": "HOSTED_SYNTHETIC_TRANSPORT_MATCH_ONLY",
                      "real_github_observed": True, "release_authority": False}, sort_keys=True))


def main(argv=None):
    try:
        args = sys.argv[1:] if argv is None else argv
        require(len(args) == 1 and args[0] in ("prepare", "produce", "issue", "consume"), "COMMAND")
        if args[0] == "prepare":
            prepare()
            return 0
        context = trusted_context()
        if args[0] == "produce":
            encoded = collect_fixture(context, tool_pins())
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as stream:
                stream.write("fixture=" + encoded + "\n")
                stream.write("fixture_sha256=" + digest(fixture_bytes(encoded)) + "\n")
            print("SYNTHETIC_NAMESPACE_FIXTURE_SEALED_ONLY")
        elif args[0] == "issue":
            payload = issue_fixture(context, os.environ["RC6_SYNTHETIC_FIXTURE"],
                                    os.environ["RC6_SYNTHETIC_FIXTURE_SHA256"])
            body = rest.load_unique_json(payload)
            path = Path(os.environ["RUNNER_TEMP"]) / canary.FILENAME
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as stream:
                stream.write("issuer_receipt_sha256=" + hex_pin(body["issuer_receipt_sha256"], 64) + "\n")
                stream.write("wire_sha256=" + digest(payload) + "\n")
            print("SYNTHETIC_FIXTURE_ISSUER_MATCH_ONLY")
        else:
            consume(context)
        return 0
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        print("HOSTED_SYNTHETIC_CANARY_HOLD", file=sys.stderr)
        return 79


if __name__ == "__main__":
    raise SystemExit(main())
