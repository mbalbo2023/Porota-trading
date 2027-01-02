"""Supplemental immutable provisioner observation, no current route or GO.

Producer: exact old checkout, actual native phase/subtest capture, isolated
source job only. Consumer: exact future reviewed official archive seal and
independently reobserved REST provenance. The observer remains non-authorizing;
only the separately authenticated exact sealed member can route one exact
product test, never authorize a release or runtime.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET
import zipfile

from scripts import rc6_a14_phase_capture_plugin as phase

HISTORY = "22937d5d15ad3b5c02784cc2e286f34785234cf1"
TREE = "6b988a4ec59850754cb53e2b0df0d9aa0f50de2c"
MODULE = "tests/test_rc6_provisioner_private_dir.py"
MODULE_BLOB = "2574018cb51467c4fca6a2cd764cd2d2c0e55d2c"
PHASE_PIN = "2ac11af9c30b1fc269d9fe874193647e64fff02bdad1f2bfa178fc1680ffbbf2"
HISTORIC_FILES = {
    MODULE: "e6f32dbf1b8fca6e7c33a452918edc5b900b3d6cd7ba5f478acfc8d722ff6071",
    "tests/test_porota_rootless_host.py": "b1d02c812226f88312bd3d4db4859568f4349e6f5ce4b56971d80ab0c4ce3bc8",
    "tests/test_porota_rootless_setup.py": "c44eda3e47892550a377684c8ae5a0306be6885ed8e2d29f597472af5f6a4d98",
    "scripts/rc6_provisioner_source_custody.py": "efc6e8defba1da3943b2791155e923181ba7ea9afd5fee2146b678d1872d01f5",
}
OLD_NODE = MODULE + "::ProvisionerSourceCustodyTests::test_exact_source_pins_and_predecessors"
OLD_NODE_SHA256 = "13336dbc70fbebe475c7f35f1e2cee2b157a145669d8f5763bd633d2b973e389"
SUBTEST_NODE = MODULE + "::ProvisionerSourceCustodyTests::test_invalid_successor_even_if_rehashed"
NEW_NODE = ("tests/test_rc6_p1_provisioner_current_successor.py::"
            "test_current_exact_p1_provisioner_fixture_and_host_projection")
CENSUS_SHA256 = "426bb4b73800b22839b92bd2b6fee37cd6a7ca68df1712a68d2aafd27c325720"
NODE_NAMES = {
    "ProvisionerPrivateDirectoryTests": (
        "test_ancestor_inode_swap_after_open_detected_before_descendant_create",
        "test_arbitrary_sticky_world_writable_ancestor_is_not_trusted",
        "test_concurrent_creation_after_missing_lookup_is_not_blessed",
        "test_existing_group_writable_parent_fails_before_mutation",
        "test_existing_nonprivate_target_rejected_without_repair",
        "test_existing_readable_outer_ancestor_and_private_target_preserved",
        "test_foreign_owner_is_rejected_without_filesystem_mutation",
        "test_group_writable_umask_all_missing_levels_private_and_reentry_unchanged",
        "test_real_alias_swap_after_old_precheck_never_creates_in_alias",
        "test_symlink_ancestor_is_never_followed",
        "test_symlink_substitution_after_no_alias_before_open_holds"),
    "ProvisionerSourceCustodyTests": (
        "test_exact_source_pins_and_predecessors",
        "test_invalid_successor_even_if_rehashed",
        "test_missing_row_and_stage_fail_closed"),
}
NODES = tuple(sorted(MODULE + "::" + cls + "::" + name
                     for cls, names in NODE_NAMES.items() for name in names))
# Exact native unittest subTest contexts in old source, ordered by invocation.
CONTEXTS = (
    "3e535bb274a9fefdd417f363440eff920bb8fcbc05d990268f27a5948cca5e0a",
    "65714e962e5003844a132dfac1de50280554231c07b8a9bcf9bd0a49b142150d",
    "a691b2358a68d32e6e55efaf0ed27558423a89d8a302261c10eec8f75d38993b",
    "19e818c6dd2f937e1199ce83214ece8c0279db95d567163d334f72fd0cad2adc",
    "5208a88e9a08fbaf7a56838bd8aa9e4fa6f2c0e0cb7863b45eca2ebbf09f993b",
    "575054c9ddf79306907d8f5ee846ff7ecc8590150fc8a4aa59ff0197ec59a772",
)
SCHEMA = "rc6.a14.provisioner-supplemental-observation.v1"
REPO_ID = 1338680554
REPO = "mbalbo2023/Porota-trading"
PR = 1499
HEAD_REF = "rc6/323-integracion-unica-fix-forward-20261231"
JOB = "a14-provisioner-history"
JOB_NAME = "Observe supplemental provisioner history only (HOLD)"
CAPTURE_STEP = "Execute exact immutable provisioner phase observation"
ARTIFACT_STEP = "Preserve supplemental provisioner observation (HOLD)"
MEMBER = "rc6-a14-provisioner-supplement.json"
WORKFLOW = ".github/workflows/ci.yml"
WORKFLOW_ID = 339026861
MAX_MEMBER = 128 * 1024
MAX_ARCHIVE = 256 * 1024
# This literal may be sealed ONLY after an independently reviewed official
# acquisition run exists. No command argument, env, arbitrary JSON or candidate
# supplied pin chooses it. The bootstrap deliberately never routes a test.
OFFICIAL = {'context': {'candidate_sha': '897f0ca063ce0384973bc192510256cbe8e65ada',
             'candidate_tree': '9cba0d0cd4d3a8e8897fb867ab87d19f6064c2eb',
             'workflow_sha': '59afb3b213485c8663cf302a89852eb35e9e4644',
             'event': 'pull_request',
             'producer_job': 'a14-provisioner-history',
             'run_id': 53240979217,
             'run_attempt': 1,
             'pr': 1499},
 'job_id': 164876026386,
 'artifact_id': 18441744004,
 'archive_size': 2316,
 'archive_sha256': '34f49fd2c68828273e12f7d1dd82e4b5a3123ed740d68f4ceab19fcfee4ec617',
 'member_sha256': '9c541fd378fbb1eae1ff42ad701ec46bf870373563e91deef18ce785aa5f24e7',
 'run_conclusion': 'failure',
 'workflow_blob': '9e84e05d4498673bbeb1217e8604119b297d4c7d',
 'producer_blob': 'e7a4fea2fd0eb44e1aa2eadac72737615ed25dbd'}


class Hold(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Hold("A14_PROVISIONER_SUPPLEMENT_" + reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def exact_fields(row, fields):
    return type(row) is dict and set(row) == set(fields)


def matches(row, expected):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k] == v
                                     for k, v in expected.items())


def hex40(value):
    return (type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value) is not None
            and value != "0" * 40)


def positive(value):
    return type(value) is int and value > 0


def _canonical_record(raw):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_MEMBER and raw.endswith(b"\n"),
         "MEMBER_BYTES")
    # Same strict duplicate/nonfinite/canonical parser as phase capture.
    try:
        return phase.read_capture(raw[:-1])
    except phase.Hold:
        raise Hold("A14_PROVISIONER_SUPPLEMENT_MEMBER_CANONICAL") from None


def expected_proof():
    """Expected roster and success geometry, never an execution receipt."""
    need(len(NODES) == 14 and len(set(NODES)) == 14 and len(CONTEXTS) == 6
         and phase.digest(OLD_NODE) == OLD_NODE_SHA256, "ROSTER")
    nodes, census, phases, subs = [], [], [], []
    ok = {"outcome": "passed", "xfail": False}
    for node in sorted(NODES, key=phase.digest):
        h = phase.digest(node)
        subtests = []
        if node == SUBTEST_NODE:
            for ordinal, context in enumerate(CONTEXTS, 1):
                subtests.append({"subtest_sha256": phase.digest({
                    "schema": "rc6.a14.native-subtest-identity.v1",
                    "node_sha256": h, "phase": "call", "ordinal": ordinal,
                    "context_sha256": context}), **ok})
        row = {"base": node, "node_sha256": h,
               "phases": {p: dict(ok) for p in phase.PHASES}, "subtests": subtests}
        nodes.append(row)
        census.append({"base": node, "node_sha256": h})
        phases.extend({"node_sha256": h, "phase": p, **ok} for p in phase.PHASES)
        subs.extend({"node_sha256": h, **s} for s in subtests)
    need(phase.digest(census) == CENSUS_SHA256 and len(phases) == 42 and len(subs) == 6,
         "CENSUS")
    return {"nodes": nodes, "node_census_sha256": CENSUS_SHA256,
            "phase_sha256": phase.digest(phases), "subtests_sha256": phase.digest(subs),
            "process_exit_code": 0, "state": "OBSERVED_ALL_PHASES_PASS",
            "failed_or_skipped": [], "capture_protocol": phase.PROTOCOL,
            "additional_log_failures": []}


def validate_reduction(proof):
    # Compare canonical bytes, not Python permissive bool/int equality.
    try:
        need(type(proof) is dict and phase.canonical(proof) == phase.canonical(expected_proof()),
             "EXACT_PARENT_AND_SUBTEST_PROOF")
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise Hold("A14_PROVISIONER_SUPPLEMENT_EXACT_PARENT_AND_SUBTEST_PROOF") from None


def _junit_identities(raw):
    try:
        phase.verify_junit_counts(raw, parent_count=14, subtest_count=6)
        root = ET.fromstring(raw)
        suite = root if root.tag == "testsuite" else root[0]
        expected = {(MODULE[:-3].replace("/", ".") + "." + cls, name)
                    for cls, names in NODE_NAMES.items() for name in names}
        found = [(case.get("classname"), case.get("name")) for case in suite
                 if case.tag == "testcase"]
        need(len(found) == len(set(found)) == 14 and set(found) == expected,
             "JUNIT_IDENTITY")
    except (phase.Hold, ET.ParseError, TypeError, ValueError):
        raise Hold("A14_PROVISIONER_SUPPLEMENT_JUNIT_IDENTITY") from None


def reduce_observation(capture, junit, process_exit):
    """Pure reducer; successful shape NEVER implies official provenance."""
    try:
        proof = phase.reduce_capture(capture, junit_raw=junit, expected_nodes=list(NODES),
                                     subprocess_exit=process_exit, historical=True)
        validate_reduction(proof)
        _junit_identities(junit)
        return proof
    except phase.Hold:
        raise Hold("A14_PROVISIONER_SUPPLEMENT_NATIVE_CAPTURE") from None


def checked_context(candidate_sha, candidate_tree, workflow_sha, event, job, run_id, attempt):
    need(all(hex40(v) for v in (candidate_sha, candidate_tree, workflow_sha))
         and event == "pull_request" and job == JOB and positive(run_id)
         and type(attempt) is int and attempt == 1, "CONTEXT")
    return {"candidate_sha": candidate_sha, "candidate_tree": candidate_tree,
            "workflow_sha": workflow_sha, "event": event, "producer_job": job,
            "run_id": run_id, "run_attempt": attempt, "pr": PR}


def make_observation(context, proof):
    """Pure observation envelope, no admission or historic/current selector."""
    need(exact_fields(context, ("candidate_sha", "candidate_tree", "workflow_sha",
                               "event", "producer_job", "run_id", "run_attempt", "pr"))
         and type(context["pr"]) is int and context["pr"] == PR, "CONTEXT")
    checked_context(context["candidate_sha"], context["candidate_tree"],
                    context["workflow_sha"], context["event"], context["producer_job"],
                    context["run_id"], context["run_attempt"])
    validate_reduction(proof)
    return {"schema": SCHEMA, "role": "product", **context, "immutable_sha": HISTORY,
            "immutable_tree": TREE, "old_node_sha256": OLD_NODE_SHA256,
            "module_blob": MODULE_BLOB, "phase_plugin_sha256": PHASE_PIN,
            "parent_count": 14, "subtest_count": 6, "proof": proof,
            "automatic_go": False, "release_authority": False, "route_admission": False,
            "runtime": "NO_VERIFICADO"}


def validate_observation(raw, context):
    """Compare exact envelope and observed geometry, not source authorization."""
    row = _canonical_record(raw)
    need(type(row) is dict and "proof" in row, "OBSERVATION")
    wanted = make_observation(context, row["proof"])
    need(phase.canonical(row) == phase.canonical(wanted), "OBSERVATION")
    return row


def _checked_private(path, maximum):
    path = Path(path)
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    info = path.lstat()
    need(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
         and info.st_nlink == 1 and info.st_uid == os.getuid()
         and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= maximum,
         "PRIVATE_REPORT")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        need(identity(os.fstat(stream.fileno())) == identity(info), "PRIVATE_REPORT_DRIFT")
        raw = stream.read(maximum + 1)
        need(identity(os.fstat(stream.fileno())) == identity(info), "PRIVATE_REPORT_DRIFT")
    need(len(raw) == info.st_size and identity(path.lstat()) == identity(info), "PRIVATE_REPORT_DRIFT")
    return raw


def _verify_historical(root, scratch):
    from scripts import rc6_a14_canonical_route as route
    root = Path(root)
    need(root == scratch / "legacy" and root.resolve(strict=True) == root, "HISTORICAL_ROOT")
    for path in (root, root / ".git"):
        info = path.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 1000
             and stat.S_IMODE(info.st_mode) == 0o700, "HISTORICAL_COPY")
    for name in ("alternates", "http-alternates"):
        path = root / ".git/objects/info" / name
        need(not path.exists() and not path.is_symlink(), "HISTORICAL_COPY")
    route._historical_identity(root)
    need(not route._git(root, "remote").strip(), "HISTORICAL_REMOTE")
    keys = route._git(root, "config", "--local", "--name-only", "--list").decode("ascii")
    need(not any(re.match(r"^(http\.|credential\.|url\.|core\.sshcommand$)", k, re.I)
                 for k in keys.splitlines()), "HISTORICAL_CONFIG")
    for name, digest in HISTORIC_FILES.items():
        file = root / name
        need(file.resolve(strict=True) == file and file.is_file() and file.stat().st_nlink == 1
             and sha(file.read_bytes()) == digest, "HISTORICAL_SOURCE_PIN")
    need(route._git(root, "rev-parse", "HEAD:" + MODULE).decode().strip() == MODULE_BLOB,
         "HISTORICAL_BLOB")


def observe(context):
    """Actual hosted producer. No raw capture is exported and no REST here."""
    from scripts import rc6_ci_source_product as source
    repo = Path(__file__).resolve().parents[1]
    # Exact existing isolator checks identity, environment, nonroot/capability,
    # network, scratch, dependency and native runtime; no weaker local harness.
    scratch = source.preflight(repo, context["candidate_sha"], context["candidate_tree"])
    history = scratch / "legacy"
    _verify_historical(history, scratch)
    plugin = Path(phase.__file__).resolve(strict=True)
    need(plugin == repo / "scripts/rc6_a14_phase_capture_plugin.py"
         and sha(plugin.read_bytes()) == PHASE_PIN, "PLUGIN_PIN")
    with tempfile.TemporaryDirectory(prefix="a14p-", dir=scratch) as directory:
        temp = Path(directory)
        capture, junit = temp / "capture.json", temp / "junit.xml"
        cmd = [sys.executable, "-I", "-B", "-c",
               "import importlib.util,sys;from pathlib import Path;"
               "p=Path(sys.argv.pop(1));o=Path(sys.argv.pop(1));root=sys.argv.pop(1);"
               "s=importlib.util.spec_from_file_location('a14_capture',p);m=importlib.util.module_from_spec(s);"
               "sys.modules[s.name]=m;s.loader.exec_module(m);sys.path.insert(0,root);"
               "import pytest;raise SystemExit(pytest.main(sys.argv[1:],plugins=[m.CapturePlugin(o)]))",
               str(plugin), str(capture), str(history), "-q", "-p", "no:cacheprovider",
               "--rootdir=" + str(history), "-c", str(history / "pytest.ini"),
               "--junitxml=" + str(junit), "--basetemp=" + str(temp / "tmp"), MODULE]
        allow = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "RUNNER_TEMP",
                 "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "XDG_CACHE_HOME",
                 "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "MPLCONFIGDIR", "POROTA_MODE",
                 "POROTA_EXECUTION_MODE", "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "GITHUB_REPOSITORY")
        clean = {k: os.environ[k] for k in allow if k in os.environ}
        clean.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1",
                     PYTHONNOUSERSITE="1", PYTHONHASHSEED="0")
        try:
            result = subprocess.run(cmd, cwd=history, env=clean, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=600, check=False)
            need(result.returncode == 0, "HISTORICAL_PROCESS")
            proof = reduce_observation(_checked_private(capture, phase.MAX_JSON),
                                       _checked_private(junit, phase.MAX_JUNIT), result.returncode)
            _verify_historical(history, scratch)
            source.parallel._verify_checkout(repo, context["candidate_sha"], context["candidate_tree"])
            need(sha(plugin.read_bytes()) == PHASE_PIN, "PLUGIN_DRIFT")
            return make_observation(context, proof)
        except (OSError, subprocess.SubprocessError):
            raise Hold("A14_PROVISIONER_SUPPLEMENT_HISTORICAL_PROCESS") from None


def _official_seal():
    seal = OFFICIAL
    need(exact_fields(seal, ("context", "job_id", "artifact_id", "archive_size",
                             "archive_sha256", "member_sha256", "run_conclusion", "workflow_blob", "producer_blob"))
         and positive(seal["job_id"]) and positive(seal["artifact_id"])
         and positive(seal["archive_size"]) and seal["archive_size"] <= MAX_ARCHIVE
         and phase.hex64(seal["archive_sha256"]) and phase.hex64(seal["member_sha256"])
         and hex40(seal["workflow_blob"]) and hex40(seal["producer_blob"]) and seal["run_conclusion"] in ("success", "failure"),
         "OFFICIAL_SEAL_MISSING")
    # Validate the context structurally independent of the member.
    ctx = seal["context"]
    need(exact_fields(ctx, ("candidate_sha", "candidate_tree", "workflow_sha", "event",
                            "producer_job", "run_id", "run_attempt", "pr"))
         and type(ctx["pr"]) is int and ctx["pr"] == PR, "OFFICIAL_CONTEXT")
    checked_context(ctx["candidate_sha"], ctx["candidate_tree"], ctx["workflow_sha"],
                    ctx["event"], ctx["producer_job"], ctx["run_id"], ctx["run_attempt"])
    return seal


def _parse_archive(raw, seal):
    """Pure byte/shape check, not a standalone authority (caller owns seal)."""
    need(type(raw) is bytes and len(raw) == seal["archive_size"]
         and sha(raw) == seal["archive_sha256"], "ARCHIVE_PIN")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            need(len(infos) == 1 and infos[0].filename == MEMBER and not infos[0].is_dir()
                 and not infos[0].flag_bits & 1
                 and stat.S_IFMT(infos[0].external_attr >> 16) in (0, stat.S_IFREG)
                 and 0 < infos[0].file_size <= MAX_MEMBER, "ARCHIVE_MEMBER")
            payload = archive.read(infos[0])
        need(sha(payload) == seal["member_sha256"], "MEMBER_PIN")
        return validate_observation(payload, seal["context"])
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile):
        raise Hold("A14_PROVISIONER_SUPPLEMENT_ARCHIVE_INVALID") from None


def verify_sealed_archive(raw):
    """Requires reviewed static pin. Does not by itself authenticate REST."""
    return _parse_archive(raw, _official_seal())


# The existing producer remains observation-only. This separate consumer can
# route one old exact node only after the reviewed static official seal.
ACQUIRED_MEMBER_NAME = "a14-provisioner-supplement.json"

def acquired_receipt_fields():
    seal = _official_seal()
    expected = expected_proof()
    return {"schema":"rc6.a14.provisioner-supplement-route.v1",
            "historic_run_id":seal["context"]["run_id"],"historic_job_id":seal["job_id"],
            "historic_artifact_id":seal["artifact_id"],"archive_sha256":seal["archive_sha256"],
            "member_sha256":seal["member_sha256"],"old_node_sha256":OLD_NODE_SHA256,
            "current_node_sha256":phase.digest(NEW_NODE),"parent_count":14,
            "subtest_count":6,"phase_sha256":expected["phase_sha256"],
            "subtests_sha256":expected["subtests_sha256"],
            "release_authority":False,"automatic_go":False}

def verify_acquired_member(path):
    # Only the already authenticated, isolated-workflow copied private member
    # is consumed, not candidate fixtures or arbitrary reported digests.
    seal = _official_seal()
    raw = _checked_private(Path(path), MAX_MEMBER)
    need(sha(raw) == seal["member_sha256"], "ACQUIRED_MEMBER_PIN")
    validate_observation(raw, seal["context"])
    return acquired_receipt_fields()

def _project_one(nodes):
    # Pure geometry is not authorization, and never base-level retirement.
    need(type(nodes) is list and len(nodes)==len(set(nodes)) and
         nodes.count(OLD_NODE)==nodes.count(NEW_NODE)==1, "CURRENT_COVERAGE")
    remaining = [node for node in nodes if node != OLD_NODE]
    need(len(remaining)==len(nodes)-1 and NEW_NODE in remaining and
         set(remaining)|{OLD_NODE}==set(nodes), "CURRENT_PROJECTION")
    return remaining

def project_one(nodes, member):
    proof=verify_acquired_member(member)
    return _project_one(nodes),proof

def _timestamp(value):
    need(type(value) is str and value.endswith("Z"), "REST_TIME")
    try:
        return datetime.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Hold("A14_PROVISIONER_SUPPLEMENT_REST_TIME") from None


def _content(row, path, blob=None, digest=None):
    need(type(row) is dict and matches(row, {"type": "file", "path": path, "encoding": "base64"})
         and positive(row.get("size")) and row["size"] <= 2*1024*1024
         and type(row.get("content")) is str, "REST_CONTENT")
    try:
        raw = base64.b64decode(row["content"].replace("\n", ""), validate=True)
    except (ValueError, TypeError):
        raise Hold("A14_PROVISIONER_SUPPLEMENT_REST_CONTENT") from None
    actual_blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    need(len(raw) == row["size"] and row.get("sha") == actual_blob
         and (blob is None or actual_blob == blob) and (digest is None or sha(raw) == digest),
         "REST_CONTENT_PIN")
    return raw


def _rest_archive(client, seal):
    """Inner provenance checker; hosted wrapper must own real read-only client.

    Pure mocks may exercise this private function, never create authority.
    The public entry obtains pins only from the immutable reviewed seal.
    """
    c = seal["context"]
    rid = c["run_id"]
    base = "/repos/" + REPO
    root = base + "/actions/"
    run_path = root + f"runs/{rid}/attempts/1"
    jobs_path = run_path + "/jobs?per_page=100"
    listed_path = root + f"runs/{rid}/artifacts?per_page=100"
    detail_path = root + f'artifacts/{seal["artifact_id"]}'
    candidate_path = base + "/git/commits/" + c["candidate_sha"]
    historical_path = base + "/git/commits/" + HISTORY
    workflow_path = base + "/contents/" + WORKFLOW + "?ref=" + c["workflow_sha"]
    candidate_workflow = base + "/contents/" + WORKFLOW + "?ref=" + c["candidate_sha"]
    producer = "scripts/rc6_a14_provisioner_supplement.py"
    producer_path = base + "/contents/" + producer + "?ref=" + c["candidate_sha"]
    plugin = "scripts/rc6_a14_phase_capture_plugin.py"
    plugin_path = base + "/contents/" + plugin + "?ref=" + c["candidate_sha"]
    module_path = base + "/contents/" + MODULE + "?ref=" + HISTORY
    paths = tuple(dict.fromkeys((run_path, jobs_path, listed_path, detail_path, candidate_path,
        historical_path, workflow_path, candidate_workflow, producer_path, plugin_path, module_path)))
    records = {path: client.get(path) for path in paths}
    run, jobs, listing, artifact = (records[p] for p in (run_path,jobs_path,listed_path,detail_path))
    need(matches(run, {"id": rid, "run_attempt": 1, "head_sha": c["candidate_sha"],
                      "workflow_id": WORKFLOW_ID, "path": WORKFLOW, "head_branch": HEAD_REF,
                      "event": "pull_request", "status": "completed", "conclusion": seal["run_conclusion"]})
         and matches(run.get("repository"), {"id": REPO_ID, "full_name": REPO})
         and matches(run.get("head_repository"), {"id": REPO_ID, "full_name": REPO}), "REST_RUN")
    # GitHub returns the current mutable PR branch pointers even on an old
    # completed run. Authenticate PR identity and ref shape, not their value
    # as historical identity. The immutable run/job/artifact heads and exact
    # commit/tree/workflow/member pins below remain mandatory, and the second
    # complete REST read must still match (including both live PR pointers).
    prs = run.get("pull_requests")
    need(type(prs) is list and len(prs) == 1 and matches(prs[0], {"number": PR})
         and matches(prs[0].get("head"), {"ref": HEAD_REF})
         and matches(prs[0].get("base"), {"ref": "main"})
         and hex40(prs[0]["head"].get("sha")) and hex40(prs[0]["base"].get("sha"))
         and matches(prs[0]["head"].get("repo"), {"id": REPO_ID})
         and matches(prs[0]["base"].get("repo"), {"id": REPO_ID}), "REST_PR")

    def get_list(container, name):
        need(type(container) is dict and type(container.get(name)) is list, "REST_LIST")
        rows = container[name]
        need(1 <= len(rows) <= 100 and matches(container, {"total_count":len(rows)})
             and all(type(r) is dict and positive(r.get("id")) for r in rows)
             and len({r["id"] for r in rows}) == len(rows), "REST_LIST")
        return rows
    job_rows = get_list(jobs, "jobs")
    selected_jobs = [j for j in job_rows if j["id"] == seal["job_id"] or j.get("name") == JOB_NAME]
    need(len(selected_jobs) == 1, "REST_JOB")
    job = selected_jobs[0]
    need(matches(job, {"id": seal["job_id"], "run_id": rid, "run_attempt":1,
                        "head_sha":c["candidate_sha"], "status":"completed",
                        "conclusion":"success", "name":JOB_NAME}), "REST_JOB")
    steps = job.get("steps")
    need(type(steps) is list and all(type(step) is dict for step in steps), "REST_STEPS")
    for label in (CAPTURE_STEP, ARTIFACT_STEP):
        found = [s for s in steps if s.get("name") == label]
        need(len(found) == 1 and matches(found[0], {"status":"completed","conclusion":"success"})
             and positive(found[0].get("number")), "REST_STEPS")
    capture_step = next(s for s in steps if s.get("name") == CAPTURE_STEP)
    upload_step = next(s for s in steps if s.get("name") == ARTIFACT_STEP)
    need(capture_step["number"] < upload_step["number"], "REST_STEPS")

    rows = get_list(listing, "artifacts")
    name = f"rc6-a14-provisioner-supplement-{rid}-1"
    matches_art = [r for r in rows if r["id"] == seal["artifact_id"] or r.get("name") == name]
    need(len(matches_art) == 1, "REST_ARTIFACT")
    fields = {"id":seal["artifact_id"], "name":name, "expired":False,
              "size_in_bytes":seal["archive_size"], "digest":"sha256:"+seal["archive_sha256"]}
    listed = matches_art[0]
    need(matches(listed, fields) and matches(artifact, fields)
         and matches(artifact.get("workflow_run"), {"id":rid, "head_sha":c["candidate_sha"],
                       "repository_id":REPO_ID, "head_repository_id":REPO_ID})
         and all(listed.get(k) == artifact.get(k) for k in ("created_at","updated_at")), "REST_ARTIFACT")
    need(_timestamp(run.get("run_started_at")) <= _timestamp(job.get("started_at"))
         < _timestamp(artifact.get("created_at")) <= _timestamp(artifact.get("updated_at"))
         <= _timestamp(job.get("completed_at")) <= _timestamp(run.get("updated_at")), "REST_WINDOW")

    for path, identity, tree in ((candidate_path,c["candidate_sha"],c["candidate_tree"]),
                                 (historical_path,HISTORY,TREE)):
        obj = records[path]
        need(matches(obj, {"sha":identity}) and matches(obj.get("tree"), {"sha":tree}), "REST_TREE")
    actual_workflow = _content(records[workflow_path],WORKFLOW,blob=seal["workflow_blob"])
    need(_content(records[candidate_workflow],WORKFLOW,blob=seal["workflow_blob"]) == actual_workflow,
         "REST_WORKFLOW")
    _content(records[producer_path],producer,blob=seal["producer_blob"])
    _content(records[plugin_path],plugin,digest=PHASE_PIN)
    _content(records[module_path],MODULE,blob=MODULE_BLOB,digest=HISTORIC_FILES[MODULE])
    raw = client.archive(detail_path + "/zip", seal["archive_size"])
    row = _parse_archive(raw, seal)
    need(all(client.get(path) == value for path,value in records.items()), "REST_DRIFT")
    return row


def acquire_official(client):
    """Read-only future producer provenance. Block before any transport if unsealed."""
    try:
        seal = _official_seal()
        return _rest_archive(client, seal)
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        raise Hold("A14_PROVISIONER_SUPPLEMENT_OFFICIAL_ACQUISITION_HOLD") from None


def main():
    parser = argparse.ArgumentParser(description="Hosted supplemental source-only observation")
    parser.add_argument("--source", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--workflow-sha", required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--attempt", required=True, type=int)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        context = checked_context(args.source, args.tree, args.workflow_sha, args.event,
                                  args.job, args.run_id, args.attempt)
        result = observe(context)
        sys.stdout.buffer.write(phase.canonical(result) + b"\n")
        return 0
    except Exception:
        # No traceback, token, paths, raw pytest output or fake result.
        print("A14_PROVISIONER_SUPPLEMENT=HOLD|runtime=NO_VERIFICADO", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
