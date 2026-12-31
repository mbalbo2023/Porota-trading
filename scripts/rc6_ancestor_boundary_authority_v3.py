"""Sealed, fresh one-shot V3 admission for metadata only.

No standalone entrypoint. Protected main/source, current lease, immutable
V2/V1/ancestor/original custody and repeat observation are mandatory before
the separate runner-local host step. No proof grants PAUSE, zero or repair.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import time

from scripts import rc6_ancestor_boundary_admission_v3 as admission

SCHEMA = "rc6.ancestor-boundary-metadata-admission.v3"
WORKFLOW = admission.NEW_WORKFLOW
NAME = "RC6 #323 exact ancestor metadata boundary diagnostic V3"
ROLE = "EXACT_ANCESTOR_BOUNDARY_METADATA_ONLY_V3"
FALSE_FIELDS = frozenset(admission.FALSE_FIELDS) | {
    "archive_authority", "server_enforced_read_only", "refresh_authority",
}
UNVERIFIED_FIELDS = {
    "physical_runtime": "NO_VERIFICADO", "current_binding": "NO_VERIFICADO",
    "real_orders_sent": None, "paper_mode": None,
}
LEASE_FIELDS = frozenset((
    "workflow_id", "run_id", "run_attempt", "run_number", "source_sha",
    "source_tree", "created_at", "run_started_at", "attempt_created_at",
    "attempt_run_started_at",
))
LINEAGE_FIELDS = frozenset((
    "v2_custody_sha256", "v1_record_sha256", "v1_archive_sha256",
    "ancestor_record_sha256", "ancestor_archive_sha256",
    "original_binding_sha256", "original_archive_sha256",
))
# Exact existing source blob, never synthesized from arbitrary local files.
IDENTITY_PATH = "scripts/rc6_droplet_identity_guard.py"
IDENTITY_PIN = "b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc"


class Hold(ValueError):
    """Fixed categorical reason; never include secret, path, raw REST/wire."""


def need(ok, code):
    if not ok:
        raise Hold("V3_BOUNDARY_AUTHORITY_" + code)


def digest(value):
    return hashlib.sha256(admission.canonical(value)).hexdigest()


def hex_digest(value):
    return type(value) is str and bool(admission.HEX.fullmatch(value)) and value != "0"*64


def exact_fields(row, expected):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k] == v
                                     for k, v in expected.items())


def _dependencies():
    # Immutable predecessor validators and managed REST/checkout machinery.
    # Never execute any old actor's workflow, admitted lease, host or SSH.
    from scripts import rc6_ancestor_pre_repair_authority_v2 as v2
    v1, ancestor, source_contract, managed = v2._dependencies()
    return v2, v1, ancestor, source_contract, managed


def context(repo, phase):
    env = os.environ
    expected_job = "admit" if phase == "admit" else "observe"
    need(phase in ("admit","refresh","observe") and
         all(env.get(k) == v for k, v in admission.ENV.items()) and
         env.get("GITHUB_JOB") == expected_job and
         env.get("GITHUB_WORKFLOW") == NAME, "CONTEXT")
    if phase != "observe":
        admission.require_runner_context(env, phase=phase)
    v2, _, _, source_contract, managed = _dependencies()
    source = env.get("GITHUB_SHA")
    need(managed._sha(source) and source != admission.spent.SOURCE
         and env.get("GITHUB_WORKFLOW_SHA") == source, "SOURCE")
    run = source_contract._ids(env.get("GITHUB_RUN_ID"))
    need(run not in v2.spent_ids()[0] | {admission.spent.RUN, 52871788852, 52863396957},
         "SPENT")
    repository, tree = managed._checkout(repo, source)
    base = admission.spent.SOURCE
    need(managed._git(repository, "rev-parse", base+"^{tree}").decode().strip() == admission.spent.TREE
         and managed._git(repository, "merge-base", base, source).decode().strip() == base,
         "ANCESTRY")
    return repository, source, tree, run


def require_guard_pins(guard):
    need(hex_digest(guard.ANCESTOR_BOUNDARY_V3_REVISION_SHA256)
         and hex_digest(guard.ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION_SHA256)
         and hex_digest(guard.ANCESTOR_BOUNDARY_V3_WORKFLOW_SHA256), "GUARD_PINS")


def single_listing(record):
    need(exact_fields(record, {"total_count": 1}) and
         type(record.get("workflow_runs")) is list and len(record["workflow_runs"]) == 1,
         "LEASE_SET")
    return record["workflow_runs"][0]


def sealed_row(repo):
    """Authenticate independent hard-coded guard before any credential read."""
    from scripts import rc6_workflow_authority_guard as guard
    from scripts import rc6_ancestor_boundary_contract_v3 as contract
    require_guard_pins(guard)
    verdict = guard.verify(repo)
    need(type(verdict) is dict and verdict.get("ancestor_boundary_v3_source_custody") is True
         and verdict.get("ancestor_boundary_v3_selector_admitted") is True, "SELECTOR_ADMISSION_HOLD")
    manifest = json.loads((Path(repo)/"ops/policy/retired-workflows.json").read_bytes(),
                          object_pairs_hook=guard._json_map)
    projected = guard.ancestor_boundary_v3_actor_manifest(manifest)
    row = contract.validate_row(projected,
        expected_revision_sha256=guard.ANCESTOR_BOUNDARY_V3_REVISION_SHA256,
        expected_workflow_semantic_sha256=guard.ANCESTOR_BOUNDARY_V3_WORKFLOW_SHA256,
        managed_stage=True)
    need(contract.WORKFLOW == WORKFLOW and contract.NAME == NAME and contract.ROLE == ROLE and
         contract.HISTORICAL_SOURCE_PINS == {IDENTITY_PATH: IDENTITY_PIN} and
         row["historical_source_sha256"] == contract.HISTORICAL_SOURCE_PINS and
         IDENTITY_PATH not in row["new_files_sha256"], "CONTRACT")
    # Independent exact source read under the historic source checker.
    _, _, _, source_contract, _ = _dependencies()
    source_contract.verify_source(repo, {"files_sha256": {
        **row["new_files_sha256"], IDENTITY_PATH: IDENTITY_PIN}})
    need(digest(guard._yaml(Path(repo)/WORKFLOW)) == guard.ANCESTOR_BOUNDARY_V3_WORKFLOW_SHA256,
         "WORKFLOW")
    return row


def observe_lease(client, repo, source, tree, run_id):
    v2, _, ancestor, _, managed = _dependencies()
    cap = ancestor._LeaseCapture(client)
    managed._main(cap, repo, source, tree)
    wid = managed._workflow(cap, repo, source, WORKFLOW, NAME)
    runs, workflows = v2.spent_ids()
    need(wid not in workflows | {admission.spent.WORKFLOW}
         and run_id not in runs | {admission.spent.RUN, 52871788852, 52863396957}, "SPENT")
    prefix = f"/actions/runs/{run_id}"
    listing = managed.PREFIX + f"/actions/workflows/{wid}/runs?per_page=100"

    def identity(row):
        return ancestor._run_identity(row, source=source, workflow_id=wid, run_id=run_id,
            name=NAME, workflow=WORKFLOW, status="in_progress", conclusion=None)

    def listed():
        return identity(single_listing(client.get_json(listing)))

    ri = identity(cap.get(prefix, volatile=True))
    ai = identity(cap.get(prefix+"/attempts/1", volatile=True))
    need(listed() == ri, "LEASE_IDENTITY")
    ancestor._lease_window(ri, ai)
    for path, value in ((prefix, ri), (prefix+"/attempts/1", ai)):
        need(identity(client.get_json(managed.PREFIX+path)) == value, "LEASE_DRIFT")
    need(listed() == ri, "LEASE_DRIFT")
    cap.reobserve()
    return {"workflow_id": wid, "run_id": run_id, "run_attempt": 1, "run_number": 1,
            "source_sha": source, "source_tree": tree, **ri,
            "attempt_created_at": ai["created_at"], "attempt_run_started_at": ai["run_started_at"]}


def _legacy_custody(client, repo):
    v2, v1, _, _, _ = _dependencies()
    v1_record, v1_archive = v2.authenticate_failed(client, repo)
    ancestor_record, ancestor_archive = v1.authenticate_predecessor(client, repo)
    original_binding, original_archive = v1.authenticate_original(client, repo)
    need(digest(original_binding) == v2.ORIGINAL_BINDING_SHA, "ORIGINAL_BINDING")
    return {
        "v1_record_sha256": digest(v1_record),
        "v1_archive_sha256": hashlib.sha256(v1_archive).hexdigest(),
        "ancestor_record_sha256": digest(ancestor_record),
        "ancestor_archive_sha256": hashlib.sha256(ancestor_archive).hexdigest(),
        "original_binding_sha256": digest(original_binding),
        "original_archive_sha256": hashlib.sha256(original_archive).hexdigest(),
    }


def _proof(row, lease, lineage):
    need(type(lease) is dict and set(lease) == LEASE_FIELDS and
         type(lineage) is dict and set(lineage) == LINEAGE_FIELDS and
         all(hex_digest(v) for v in lineage.values()), "PROOF_SCOPE")
    return {"schema": SCHEMA, "role": ROLE, "lease": lease, "lineage": lineage,
            "authority_revision_sha256": digest(row),
            **UNVERIFIED_FIELDS, **{k: False for k in FALSE_FIELDS}}


def _authenticate_official(*, repository, source, tree, run, row, client):
    """Private composition seam; only the protected official adapter calls it."""
    lease = observe_lease(client, repository, source, tree, run)
    current = admission.authenticate_exact_predecessor(client)
    need(current["full_listing_sha256"] and current["state"] == "V2_CUSTODY_MATCH_ONLY",
         "V2_LITERAL")
    lineage = _legacy_custody(client, repository)
    # Reobserve V1/ancestor/original independently; V2 bridge itself captures
    # all exact official routes and archive twice. No terminal replay.
    need(_legacy_custody(client, repository) == lineage and
         observe_lease(client, repository, source, tree, run) == lease, "LEASE_DRIFT")
    return _proof(row, lease, {**lineage,
                              "v2_custody_sha256": admission.receipt_digest(current)})


def authenticate_official(*, control_repository, phase, expected_admit_digest=None):
    """Guard and context precede reading the token; refresh independently repeats."""
    need((phase == "admit" and expected_admit_digest is None) or
         (phase == "refresh" and hex_digest(expected_admit_digest)), "ADMIT_DIGEST")
    repository, source, tree, run = context(control_repository, phase)
    row = sealed_row(repository)
    need(not any(os.environ.get(k) for k in admission.HOST_ALIASES), "EARLY_HOST")
    from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
    token = os.environ.get("GITHUB_TOKEN")
    need(type(token) is str and bool(token) and "\r" not in token and "\n" not in token, "TOKEN")
    proof = _authenticate_official(repository=repository, source=source, tree=tree, run=run,
                                    row=row, client=GitHubReadOnlyREST(token))
    # Source/guard again after the externally observed lease/lineage, before
    # publishing a digest or refreshing a private handoff.
    need(context(control_repository, phase) == (repository, source, tree, run) and
         digest(sealed_row(repository)) == digest(row), "SOURCE_DRIFT")
    if phase == "refresh":
        need(digest(proof) == expected_admit_digest, "ADMIT_DRIFT")
    return proof


def verify_host_context(repo, row, proof, *, expected_admit_digest):
    """Rebind the consumed runner-private proof to the current source and run."""
    need(not os.environ.get("GITHUB_TOKEN") and hex_digest(expected_admit_digest)
         and os.environ.get("RC6_ANCESTOR_BOUNDARY_V3_ADMIT_PROOF") == expected_admit_digest
         and type(proof) is dict and digest(proof) == expected_admit_digest, "HOST_PROOF")
    repository, source, tree, run = context(repo, "observe")
    need(digest(sealed_row(repository)) == digest(row), "HOST_SOURCE")
    v2, _, ancestor, _, managed = _dependencies()
    lease, lineage = proof.get("lease"), proof.get("lineage")
    expected = _proof(row, lease, lineage)
    need(digest(expected) == digest(proof) and
         exact_fields(lease, {"source_sha": source, "source_tree": tree,
                              "run_id": run, "run_attempt": 1, "run_number": 1}) and
         managed._id(lease["workflow_id"]) and
         lease["workflow_id"] not in v2.spent_ids()[1] | {admission.spent.WORKFLOW} and
         lineage["original_binding_sha256"] == v2.ORIGINAL_BINDING_SHA and
         lineage["original_archive_sha256"] == v2.PRIOR["original_zip_sha256"] and
         lineage["v1_archive_sha256"] == v2.PRIOR["artifact_sha256"] and
         lineage["ancestor_archive_sha256"] == v2.PRIOR["ancestor_artifact_sha256"],
         "HOST_SCOPE")
    ancestor._lease_window(lease, {"created_at": lease["attempt_created_at"],
                                    "run_started_at": lease["attempt_run_started_at"]})
    return repository


def _bounded_exchange(argv, payload):
    """Fixed SSH observation with bounded local endpoints and child cleanup."""
    from scripts import rc6_fci_namespace_transport as ssh
    from scripts import rc6_ancestor_boundary_transport_v3 as transport
    flags = ssh.SSH_FLAGS
    need(type(argv) is tuple and argv[:1+len(flags)] == ("/usr/bin/ssh", *flags) and
         len(argv) == 1+len(flags)+7 and argv[-2].startswith("porotaadmin@") and
         argv[-3] == "--" and argv[-4].startswith("UserKnownHostsFile=/tmp/rc6-audit-ssh-") and
         argv[-5] == "-o" and argv[-6].startswith("/tmp/rc6-audit-ssh-") and argv[-7] == "-i" and
         argv[-1] == shlex.join(ssh.REMOTE_COMMAND), "SSH_COMMAND")
    need(type(payload) is bytes and 0 < len(payload) <= min(transport.MAX_STDIN, ssh.MAX_STDIN),
         "SSH_INPUT")
    deadline = time.monotonic() + ssh.LOCAL_TIMEOUT
    p = None
    waited = False
    cleanup_failed = False
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True,
            env={"PATH":"/usr/bin:/bin","LC_ALL":"C"}, cwd="/")
        with selectors.DefaultSelector() as sel:
            os.set_blocking(p.stdin.fileno(), False)
            os.set_blocking(p.stdout.fileno(), False)
            sel.register(p.stdin, selectors.EVENT_WRITE, "in")
            sel.register(p.stdout, selectors.EVENT_READ, "out")
            pos, out = 0, bytearray()
            while sel.get_map():
                wait = deadline-time.monotonic()
                need(wait > 0, "SSH_DEADLINE")
                for event, _ in sel.select(wait):
                    if event.data == "in":
                        try:
                            n = os.write(p.stdin.fileno(), payload[pos:pos+8192])
                        except BlockingIOError:
                            continue
                        need(n > 0, "SSH_IO")
                        pos += n
                        if pos == len(payload):
                            sel.unregister(p.stdin)
                            p.stdin.close()
                    else:
                        try:
                            raw = os.read(p.stdout.fileno(), 8192)
                        except BlockingIOError:
                            continue
                        if not raw:
                            sel.unregister(p.stdout)
                            p.stdout.close()
                        else:
                            out.extend(raw)
                            need(len(out) <= transport.MAX_WIRE, "SSH_OUTPUT")
        remaining = deadline-time.monotonic()
        need(pos == len(payload) and remaining > 0, "SSH_DEADLINE")
        rc = p.wait(timeout=remaining)
        waited = True
        need(type(rc) is int and rc in (0,2) and bool(out), "SSH_RESULT")
        return rc, bytes(out)
    except (subprocess.SubprocessError, OSError):
        raise Hold("V3_BOUNDARY_AUTHORITY_SSH_IO") from None
    finally:
        if p is not None:
            if not waited:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except OSError:
                    cleanup_failed = True
            for pipe in (p.stdin,p.stdout):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        cleanup_failed = True
            if not waited:
                try:
                    p.wait(timeout=2)
                except (OSError,subprocess.SubprocessError):
                    cleanup_failed = True
            need(not cleanup_failed, "SSH_CLEANUP")


def acquire(*, control_repository, row, proof, expected_admit_digest):
    """No arbitrary command/paths or caller-provided env; source verified first."""
    repository = verify_host_context(control_repository, row, proof,
                                     expected_admit_digest=expected_admit_digest)
    from scripts import rc6_fci_namespace_transport as ssh
    from scripts import rc6_ancestor_boundary_transport_v3 as transport
    # Source pins flow only from the independently verified actor row and one
    # independently pinned historical identity component. No old actor permit.
    need(not any(os.environ.get(k) for k in (admission.HOST_ALIASES - ssh.HOST_ALIASES)),
         "HOST_ALIAS_SCOPE")
    metadata = (os.environ["RC6_EXPECTED_DO_ID"], os.environ["RC6_EXPECTED_DO_REGION"])
    all_pins = {**row["new_files_sha256"], IDENTITY_PATH: IDENTITY_PIN}
    pins = {p: all_pins[p] for p in transport.SOURCE_PATHS}
    payload = transport.build_payload(repository, pins, metadata)
    tcp, user, key, known, checked = ssh._transport_env(
        {k: os.environ[k] for k in ssh.HOST_ALIASES})
    need(checked == metadata, "HOST_METADATA")
    with ssh._ssh_command(tcp, user, key, known) as argv:
        rc, raw = _bounded_exchange(argv, payload)
    return transport.decode_wire(raw, rc, allow_transport=False)
