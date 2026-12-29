"""Protected-main, one-shot #322 access metadata inspection via existing SSH.

No release, staging, SCP, claim, or write-host operation is exposed. The
existing production identity is a general login, not a server-enforced
read-only account; exact workflow and reviewed source are the authority
boundary. Do not call this as an interactive/admin SSH command.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import zipfile

from scripts import porota_actions_host as transport
from scripts.rc6_retired_history_preclaim_probe import (ACCESS_SCHEMA, ACCESS_FAMILIES, ACCESS_OPERATIONS,
    ACCESS_LOCATIONS, ACCESS_FAILURE_REASONS, BLOCK_REASONS, FAMILIES, FAILURE_RUN_ID, MAX_CENSUS_ENTRIES,
    FAILURE_SOURCE_TREE, PREDECESSOR, SCHEMA)
from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST

REPO = Path(__file__).resolve().parents[1]
FILES = (
    "rc6_operator_intent_read_contract",
    "rc6_retired_runtime_custody",
    "rc6_retired_history_preclaim_probe",
)
ENV_REQUIRED = {
    "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
    "GITHUB_REPOSITORY": "mbalbo2023/Porota-trading", "GITHUB_REPOSITORY_ID": "1338680554",
    "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "mbalbo2023",
    "GITHUB_TRIGGERING_ACTOR": "mbalbo2023", "GITHUB_ACTOR_ID": "151845499",
    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_NUMBER": "1", "GITHUB_JOB": "inspect",
}
WORKFLOW = "mbalbo2023/Porota-trading/.github/workflows/rc6-retired-history-access-inspection.yml@refs/heads/main"
INVENTORY_REASONS = frozenset({
    "RETIRED_HISTORY_BUDGET", "RETIRED_HISTORY_DIRECTORY_INVALID", "RETIRED_HISTORY_PARENT_MISSING",
    "RETIRED_HISTORY_DEPTH", "RETIRED_HISTORY_CHANGED", "RETIRED_HISTORY_PATH_INVALID",
    "RETIRED_HISTORY_ACCESS_DENIED", "RETIRED_HISTORY_ENTRY_MISSING", "RETIRED_HISTORY_STALE_FILE_HANDLE",
    "RETIRED_HISTORY_IO_ERROR", "RETIRED_HISTORY_VALUE_ERROR",
})
DIMENSIONS = frozenset({"DIRECTORY_ENTRIES", "TOTAL_ENTRIES", "TOTAL_BYTES", "DEADLINE_SECONDS"})
FAILURE_SOURCE_SHA = "403a1dda0710ef0dda09158b44a934b1e632d255"
FAILURE_ARTIFACT_ID = 18177421085
FAILURE_ARTIFACT_NAME = "porota-runtime-52596782086-1"
FAILURE_ZIP_BYTES = 4608
FAILURE_ZIP_SHA256 = "ca095eb69d9ec6158c8ea5cc8257934c35cbb093333d43f5d1a0b3738fb9d188"
FAILURE_RECEIPT_SHA256 = "c4af84c955a6f1f1d186f3e45521a2c11b4769181f6fb29a1839661c982233a9"
FAILURE_RECEIPT_BYTES = 13371
FAILURE_PROOF_NAME = "rc6-retired-history-failed-promote-proof.json"  # historical proof contract, never active CLI
PRIOR_DIAGNOSTIC_RUN_ID = "52614869777"
PRIOR_DIAGNOSTIC_WORKFLOW_ID = 473516353
PRIOR_DIAGNOSTIC_WORKFLOW_PATH = ".github/workflows/rc6-retired-history-preclaim-readonly.yml"
PRIOR_DIAGNOSTIC_SOURCE_SHA = "4e6d11e113e7cfbae241603c977e4e887c5c6efb"
PRIOR_DIAGNOSTIC_ARTIFACT_ID = 18184077117
PRIOR_DIAGNOSTIC_ARTIFACT_NAME = "rc6-retired-history-preclaim-52614869777-1"
PRIOR_DIAGNOSTIC_ZIP_BYTES = 608
PRIOR_DIAGNOSTIC_ZIP_SHA256 = "e6f2b420e4e7ed0ca6f02d7ff394e15518bb45b2acb08dd57929ba804fb63b17"
PRIOR_DIAGNOSTIC_RECEIPT_NAME = "rc6-retired-history-preclaim.json"
PRIOR_DIAGNOSTIC_RECEIPT_BYTES = 851
PRIOR_DIAGNOSTIC_RECEIPT_SHA256 = "ae33512407634bdeae950b2ac58a96bac8f6df5869f573616e00d6bbbef01154"
ACCESS_PROOF_NAME = "rc6-retired-history-access-predecessors-proof.json"
ACCESS_RECEIPT_NAME = "rc6-retired-history-access-inspection.json"



def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def checked_context(env):
    sha, run_id = env.get("GITHUB_SHA", ""), env.get("GITHUB_RUN_ID", "")
    require(all(env.get(key) == value for key, value in ENV_REQUIRED.items())
        and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW and env.get("GITHUB_WORKFLOW_SHA") == sha
        and re.fullmatch("[a-f0-9]{40}", sha) is not None and re.fullmatch("[1-9][0-9]{0,19}", run_id) is not None
        and run_id not in (FAILURE_RUN_ID, PRIOR_DIAGNOSTIC_RUN_ID)
        and sha not in (FAILURE_SOURCE_SHA, PRIOR_DIAGNOSTIC_SOURCE_SHA)
        and env.get("GITHUB_WORKSPACE") == str(REPO), "CONTEXT_DENIED")
    # Exact reviewed checkout only; no mutable staging source or untracked code.
    git = ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-C", str(REPO)]
    def command(*args):
        proc = subprocess.run([*git, *args], capture_output=True, timeout=10,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0"})
        require(proc.returncode == 0, "CHECKOUT_UNVERIFIED")
        return proc.stdout
    require(command("rev-parse", "HEAD").strip() == sha.encode() and
        not command("status", "--porcelain", "--untracked-files=all"), "CHECKOUT_UNVERIFIED")
    return sha, run_id



def failure_proof(sha, run_id):
    return {"schema": "rc6.retired-history-failed-promote-proof.v1", "source_sha": sha,
        "run_id": run_id, "failed_promote_run_id": FAILURE_RUN_ID,
        "failed_promote_run_attempt": 1, "failed_promote_source_sha": FAILURE_SOURCE_SHA,
        "failed_promote_source_tree": FAILURE_SOURCE_TREE, "artifact_id": FAILURE_ARTIFACT_ID,
        "artifact_zip_sha256": FAILURE_ZIP_SHA256, "runtime_receipt_sha256": FAILURE_RECEIPT_SHA256}


def verify_failure_zip(raw):
    require(type(raw) is bytes and len(raw) == FAILURE_ZIP_BYTES
            and hashlib.sha256(raw).hexdigest() == FAILURE_ZIP_SHA256, "FAILURE_ARTIFACT_BYTES_UNVERIFIED")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        require(archive.namelist() == ["download.json", "runtime.json"]
                and archive.getinfo("runtime.json").file_size == FAILURE_RECEIPT_BYTES,
                "FAILURE_ARCHIVE_UNVERIFIED")
        content = archive.read("runtime.json")
    require(hashlib.sha256(content).hexdigest() == FAILURE_RECEIPT_SHA256, "FAILURE_RECEIPT_BYTES_UNVERIFIED")
    row = json.loads(content)
    expected = {"schema": "porota.rootless.deploy.v1", "attempt": FAILURE_RUN_ID + "-1",
        "source_sha": FAILURE_SOURCE_SHA, "source_tree": FAILURE_SOURCE_TREE,
        "phase": "RETIRED_HISTORY_PREFLIGHT", "state": "BLOQUEADO",
        "failure_signature": "RETIRED_HISTORY_INVENTORY_UNVERIFIED",
        "transport_failure": "HOST_COMMAND_FAILED", "real_orders_sent": None}
    require(type(row) is dict and all(k in row and type(row[k]) is type(v) and row[k] == v
                for k,v in expected.items()) and "managed_promotion_claim" not in row,
                "FAILURE_RECEIPT_UNVERIFIED")


def verify_failed_promote(env, *, client=None):
    """Runner-only read of the exact historical failure; separate from host secrets."""
    sha, run_id = checked_context(env)
    require(not any(env.get(key) for key in ("DO_HOST", "DO_USER", "DO_SSH_KEY", "DO_KNOWN_HOSTS",
        "RC6_EXPECTED_DO_ID", "RC6_EXPECTED_DO_REGION")), "FAILURE_PROOF_SCOPE_DENIED")
    if client is None:
        client = GitHubReadOnlyREST(env.get("GITHUB_TOKEN", ""))
    prefix = "/repos/mbalbo2023/Porota-trading/actions"
    attempt = client.get_json(f"{prefix}/runs/{FAILURE_RUN_ID}/attempts/1")
    require(type(attempt) is dict and all(type(attempt.get(k)) is type(v) and attempt[k] == v
        for k,v in {"id": int(FAILURE_RUN_ID), "run_attempt": 1, "head_sha": FAILURE_SOURCE_SHA,
                    "status": "completed", "conclusion": "failure", "event": "workflow_dispatch"}.items()),
        "FAILURE_RUN_UNVERIFIED")
    artifact = client.get_json(f"{prefix}/artifacts/{FAILURE_ARTIFACT_ID}")
    require(type(artifact) is dict and all(type(artifact.get(k)) is type(v) and artifact[k] == v
        for k,v in {"id": FAILURE_ARTIFACT_ID, "size_in_bytes": FAILURE_ZIP_BYTES,
                    "name": FAILURE_ARTIFACT_NAME, "expired": False,
                    "digest": "sha256:" + FAILURE_ZIP_SHA256}.items())
        and type(artifact.get("workflow_run")) is dict
        and artifact["workflow_run"].get("id") == int(FAILURE_RUN_ID)
        and artifact["workflow_run"].get("head_sha") == FAILURE_SOURCE_SHA,
        "FAILURE_ARTIFACT_UNVERIFIED")
    raw = io.BytesIO()
    client.download_zip_into(FAILURE_ARTIFACT_ID, raw, expected_size=FAILURE_ZIP_BYTES,
                             max_bytes=FAILURE_ZIP_BYTES, max_seconds=20)
    verify_failure_zip(raw.getvalue())
    return failure_proof(sha, run_id)


def require_failed_promote_proof(env, sha, run_id):
    require(not env.get("GITHUB_TOKEN"), "HOST_PROBE_SCOPE_DENIED")
    path = Path(env["RUNNER_TEMP"]) / FAILURE_PROOF_NAME
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4096,
            "FAILURE_PROOF_UNVERIFIED")
    raw = path.read_bytes()
    require(raw == (json.dumps(failure_proof(sha, run_id), sort_keys=True) + "\n").encode(),
            "FAILURE_PROOF_UNVERIFIED")


def _bundle(repository):
    # Fixed reviewed source list only; execute in-memory with no target files or
    # remote imports from mutable checkout. -I/-B/-S restrict ambient Python.
    payload = ["import sys, types\npackage=types.ModuleType('scripts'); package.__path__=[]; sys.modules['scripts']=package\n"]
    for name in FILES:
        path = repository / "scripts" / (name + ".py")
        require(path.is_file() and not path.is_symlink(), "SOURCE_BUNDLE_UNVERIFIED")
        raw = path.read_bytes()
        require(0 < len(raw) <= 256*1024, "SOURCE_BUNDLE_UNVERIFIED")
        module = "scripts." + name
        payload.extend((f"m=types.ModuleType({module!r}); m.__package__='scripts'; sys.modules[{module!r}]=m\n",
                        f"exec(compile({raw!r}, {module!r}, 'exec'), m.__dict__)\n"))
    payload.append("raise SystemExit(m.main())\n")
    return "".join(payload).encode()


def uint(value):
    return type(value) is int and 0 <= value < 2**63


def count_record(row, byte_key):
    return (type(row) is dict and set(row) == {"files", "entries", byte_key}
            and all(uint(value) for value in row.values()) and row["files"] <= row["entries"])


def valid_failure(row):
    if (type(row) is not dict or row.get("schema") != "rc6.retired-history-inventory-failure.v1"
            or row.get("reason") not in INVENTORY_REASONS):
        return False
    if set(row) == {"schema", "reason"}:
        return True
    return (set(row) == {"schema", "reason", "dimension", "observed", "limit"}
        and row["reason"] == "RETIRED_HISTORY_BUDGET" and row["dimension"] in DIMENSIONS
        and uint(row["limit"]) and (row["observed"] is None if row["dimension"] == "DEADLINE_SECONDS"
        else uint(row["observed"]) and row["observed"] > row["limit"]))


def strict_receipt_json(raw):
    def pairs(items):
        result = {}
        for k, v in items:
            require(k not in result, "RECEIPT_INVALID")
            result[k] = v
        return result
    return json.loads(raw, object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("RECEIPT_INVALID")))


def validate_receipt(raw, sha, run_id):
    require(type(raw) is bytes and 0 < len(raw) <= 16384, "RECEIPT_INVALID")
    result = strict_receipt_json(raw)
    fixed = {"schema": SCHEMA, "source_sha": sha, "run_id": run_id, "run_attempt": 1,
        "failed_promote_run_id": FAILURE_RUN_ID, "predecessor_attempt": PREDECESSOR["attempt"],
        "read_only": True, "inventory_hash_bytes": False, "runtime_validation": "NO_VERIFICADO",
        "deletion_authority": False, "live_database_safety": "NO_VERIFICADO",
        "live_roles": "NO_VERIFICADO", "effective_pause_gate": "NO_VERIFICADO"}
    keys = set(fixed) | {"state", "predecessor_receipt_verified", "persistent_pause_verified", "claim_absence_verified"}
    require(type(result) is dict and all(type(result.get(k)) is type(v) and result[k] == v for k,v in fixed.items())
        and type(result.get("predecessor_receipt_verified")) is bool
        and result.get("persistent_pause_verified") is result["predecessor_receipt_verified"]
        and result.get("claim_absence_verified") is result["predecessor_receipt_verified"], "RECEIPT_INVALID")
    admitted = result["predecessor_receipt_verified"]
    if admitted:
        keys.add("family_census")
        census = result.get("family_census")
        require(type(census) is dict and (census == {"state": "NO_VERIFICADO"} or
            set(census) == {"state","families"} and census["state"] == "OBSERVED_METADATA_ONLY"
            and type(census["families"]) is dict and set(census["families"]) == set(FAMILIES)
            and all(count_record(row, "logical_bytes") for row in census["families"].values())), "RECEIPT_INVALID")
    if result.get("state") == "OBSERVED_METADATA_ONLY":
        keys.add("inventory")
        observed = result.get("inventory")
        require(admitted and type(observed) is dict and observed.get("schema") == "rc6.retired-history.v1"
                and count_record({k:v for k,v in observed.items() if k != "schema"}, "bytes"), "RECEIPT_INVALID")
    else:
        keys.add("reason")
        require(result.get("state") == "BLOCKED" and result.get("reason") in BLOCK_REASONS, "RECEIPT_INVALID")
        if admitted:
            keys.add("inventory_failure")
            require(result["reason"] == "RETIRED_HISTORY_INVENTORY_UNVERIFIED"
                    and valid_failure(result.get("inventory_failure")), "RECEIPT_INVALID")
    require(set(result) == keys, "RECEIPT_INVALID")
    return result


def prior_diagnostic_proof():
    return {"run_id": PRIOR_DIAGNOSTIC_RUN_ID, "run_attempt": 1,
            "workflow_id": PRIOR_DIAGNOSTIC_WORKFLOW_ID,
            "source_sha": PRIOR_DIAGNOSTIC_SOURCE_SHA,
            "artifact_id": PRIOR_DIAGNOSTIC_ARTIFACT_ID,
            "artifact_zip_sha256": PRIOR_DIAGNOSTIC_ZIP_SHA256,
            "receipt_sha256": PRIOR_DIAGNOSTIC_RECEIPT_SHA256,
            "inventory_reason": "RETIRED_HISTORY_ACCESS_DENIED"}


def verify_prior_diagnostic_zip(raw):
    """Authenticate the exact original diagnostic bytes, not a mutable summary."""
    require(type(raw) is bytes and len(raw) == PRIOR_DIAGNOSTIC_ZIP_BYTES
            and hashlib.sha256(raw).hexdigest() == PRIOR_DIAGNOSTIC_ZIP_SHA256,
            "PRIOR_DIAGNOSTIC_ARTIFACT_BYTES_UNVERIFIED")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        require(len(members) == 1 and members[0].filename == PRIOR_DIAGNOSTIC_RECEIPT_NAME
                and not members[0].is_dir() and members[0].file_size == PRIOR_DIAGNOSTIC_RECEIPT_BYTES
                and (members[0].external_attr >> 16 & 0o170000) in (0, stat.S_IFREG)
                and not members[0].flag_bits & 1, "PRIOR_DIAGNOSTIC_ARCHIVE_UNVERIFIED")
        content = archive.read(members[0])
    require(hashlib.sha256(content).hexdigest() == PRIOR_DIAGNOSTIC_RECEIPT_SHA256,
            "PRIOR_DIAGNOSTIC_RECEIPT_BYTES_UNVERIFIED")
    receipt = strict_receipt_json(content)
    require(type(receipt) is dict and receipt.pop("failed_promote_receipt_verified", None) is True,
            "PRIOR_DIAGNOSTIC_RECEIPT_UNVERIFIED")
    checked = validate_receipt(json.dumps(receipt, allow_nan=False).encode(),
                               PRIOR_DIAGNOSTIC_SOURCE_SHA, PRIOR_DIAGNOSTIC_RUN_ID)
    require(checked["state"] == "BLOCKED" and checked["predecessor_receipt_verified"] is True
            and checked["persistent_pause_verified"] is True and checked["claim_absence_verified"] is True
            and checked["family_census"] == {"state": "NO_VERIFICADO"}
            and checked["reason"] == "RETIRED_HISTORY_INVENTORY_UNVERIFIED"
            and checked["inventory_failure"] == {"schema": "rc6.retired-history-inventory-failure.v1",
                                                  "reason": "RETIRED_HISTORY_ACCESS_DENIED"},
            "PRIOR_DIAGNOSTIC_RECEIPT_UNVERIFIED")


def verify_prior_diagnostic(env, *, client=None):
    """Runner-only, before any host credential is made available."""
    checked_context(env)
    require(not any(env.get(key) for key in ("DO_HOST", "DO_USER", "DO_SSH_KEY", "DO_KNOWN_HOSTS",
        "RC6_EXPECTED_DO_ID", "RC6_EXPECTED_DO_REGION")), "PRIOR_DIAGNOSTIC_SCOPE_DENIED")
    if client is None:
        client = GitHubReadOnlyREST(env.get("GITHUB_TOKEN", ""))
    prefix = "/repos/mbalbo2023/Porota-trading/actions"
    attempt = client.get_json(f"{prefix}/runs/{PRIOR_DIAGNOSTIC_RUN_ID}/attempts/1")
    expected = {"id": int(PRIOR_DIAGNOSTIC_RUN_ID), "run_attempt": 1, "run_number": 1,
                "workflow_id": PRIOR_DIAGNOSTIC_WORKFLOW_ID, "path": PRIOR_DIAGNOSTIC_WORKFLOW_PATH,
                "head_sha": PRIOR_DIAGNOSTIC_SOURCE_SHA, "head_branch": "main",
                "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}
    require(type(attempt) is dict and all(type(attempt.get(k)) is type(v) and attempt[k] == v
                for k, v in expected.items()) and all(type(attempt.get(key)) is dict
                    and attempt[key].get("login") == "mbalbo2023"
                    and type(attempt[key].get("id")) is int and attempt[key]["id"] == 151845499
                    for key in ("actor", "triggering_actor")), "PRIOR_DIAGNOSTIC_RUN_UNVERIFIED")
    artifact = client.get_json(f"{prefix}/artifacts/{PRIOR_DIAGNOSTIC_ARTIFACT_ID}")
    expected = {"id": PRIOR_DIAGNOSTIC_ARTIFACT_ID, "size_in_bytes": PRIOR_DIAGNOSTIC_ZIP_BYTES,
                "name": PRIOR_DIAGNOSTIC_ARTIFACT_NAME, "expired": False,
                "digest": "sha256:" + PRIOR_DIAGNOSTIC_ZIP_SHA256}
    run_expected = {"id": int(PRIOR_DIAGNOSTIC_RUN_ID), "head_sha": PRIOR_DIAGNOSTIC_SOURCE_SHA,
                    "head_branch": "main", "repository_id": 1338680554, "head_repository_id": 1338680554}
    require(type(artifact) is dict and all(type(artifact.get(k)) is type(v) and artifact[k] == v
                    for k, v in expected.items()) and type(artifact.get("workflow_run")) is dict
            and all(type(artifact["workflow_run"].get(k)) is type(v) and artifact["workflow_run"][k] == v
                    for k, v in run_expected.items()), "PRIOR_DIAGNOSTIC_ARTIFACT_UNVERIFIED")
    raw = io.BytesIO()
    client.download_zip_into(PRIOR_DIAGNOSTIC_ARTIFACT_ID, raw, expected_size=PRIOR_DIAGNOSTIC_ZIP_BYTES,
                             max_bytes=PRIOR_DIAGNOSTIC_ZIP_BYTES, max_seconds=20)
    verify_prior_diagnostic_zip(raw.getvalue())
    return prior_diagnostic_proof()


def access_predecessors_proof(sha, run_id):
    return {"schema": "rc6.retired-history-access-predecessors-proof.v1",
            "source_sha": sha, "run_id": run_id, "run_attempt": 1,
            "failed_promote": failure_proof(sha, run_id), "prior_diagnostic": prior_diagnostic_proof()}


def verify_access_predecessors(env, *, client=None):
    sha, run_id = checked_context(env)
    require(not any(env.get(key) for key in ("DO_HOST", "DO_USER", "DO_SSH_KEY", "DO_KNOWN_HOSTS",
        "RC6_EXPECTED_DO_ID", "RC6_EXPECTED_DO_REGION")), "ACCESS_PROOF_SCOPE_DENIED")
    if client is None:
        client = GitHubReadOnlyREST(env.get("GITHUB_TOKEN", ""))
    expected = access_predecessors_proof(sha, run_id)
    require(verify_failed_promote(env, client=client) == expected["failed_promote"]
            and verify_prior_diagnostic(env, client=client) == expected["prior_diagnostic"],
            "ACCESS_PREDECESSORS_UNVERIFIED")
    return expected


def require_access_predecessors_proof(env, sha, run_id):
    require(not env.get("GITHUB_TOKEN"), "HOST_PROBE_SCOPE_DENIED")
    path = Path(env["RUNNER_TEMP"]) / ACCESS_PROOF_NAME
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 4096,
            "ACCESS_PROOF_UNVERIFIED")
    require(path.read_bytes() == (json.dumps(access_predecessors_proof(sha, run_id), sort_keys=True) + "\n").encode(),
            "ACCESS_PROOF_UNVERIFIED")


def valid_access_failure(row):
    if (type(row) is not dict or set(row) != {"reason", "family", "operation", "location", "depth",
                                             "metadata_relation", "metadata", "errno", "ancestor_metadata_drift"}
            or row["reason"] not in ACCESS_FAILURE_REASONS or row["family"] not in ACCESS_FAMILIES
            or row["operation"] not in ACCESS_OPERATIONS or row["location"] not in ACCESS_LOCATIONS
            or type(row["depth"]) is not int or not 0 <= row["depth"] <= 17
            or type(row["ancestor_metadata_drift"]) is not bool):
        return False
    allowed_errno = {"ACCESS_DENIED": ("EACCES", "EPERM"), "IO_ERROR": ("OTHER",),
                     "SHAPE_INVALID": ("ENOTDIR", "ELOOP", None), "CHANGED": ("ESTALE", None),
                     "BUDGET": (None,), "ENTRY_MISSING": ("ENOENT",)}
    if row["errno"] not in allowed_errno[row["reason"]]:
        return False
    relation, metadata = row["metadata_relation"], row["metadata"]
    if relation == "NONE":
        return metadata is None
    return (relation in ("TARGET", "PARENT") and type(metadata) is dict
            and set(metadata) == {"uid", "gid", "mode", "owner_matches", "group_matches"}
            and uint(metadata["uid"]) and metadata["uid"] < 2**32
            and uint(metadata["gid"]) and metadata["gid"] < 2**32
            and type(metadata["mode"]) is int and 0 <= metadata["mode"] <= 0o7777
            and type(metadata["owner_matches"]) is bool and type(metadata["group_matches"]) is bool)


def validate_access_receipt(raw, sha, run_id):
    require(type(raw) is bytes and 0 < len(raw) <= 16384, "ACCESS_RECEIPT_INVALID")
    result = strict_receipt_json(raw)
    require(type(result) is dict and result.get("state") in ("BLOCKED", "OBSERVED_METADATA_ONLY"),
            "ACCESS_RECEIPT_INVALID")
    fixed = {"schema": ACCESS_SCHEMA, "source_sha": sha, "run_id": run_id, "run_attempt": 1,
             "failed_promote_run_id": FAILURE_RUN_ID, "prior_diagnostic_run_id": PRIOR_DIAGNOSTIC_RUN_ID,
             "predecessor_attempt": PREDECESSOR["attempt"], "read_only": True, "inventory_hash_bytes": False,
             "runtime_validation": "NO_VERIFICADO", "deletion_authority": False,
             "live_database_safety": "NO_VERIFICADO", "live_roles": "NO_VERIFICADO",
             "effective_pause_gate": "NO_VERIFICADO"}
    keys = set(fixed) | {"state", "predecessor_receipt_verified", "persistent_pause_verified", "claim_absence_verified"}
    require(type(result) is dict and all(type(result.get(k)) is type(v) and result[k] == v for k,v in fixed.items())
            and type(result.get("predecessor_receipt_verified")) is bool
            and result.get("persistent_pause_verified") is result["predecessor_receipt_verified"]
            and result.get("claim_absence_verified") is result["predecessor_receipt_verified"], "ACCESS_RECEIPT_INVALID")
    admitted = result["predecessor_receipt_verified"]
    if admitted:
        keys.add("access_inspection")
        inspection = result.get("access_inspection")
        require(type(inspection) is dict and inspection.get("state") == result.get("state"), "ACCESS_RECEIPT_INVALID")
        if result["state"] == "OBSERVED_METADATA_ONLY":
            require(set(inspection) == {"state", "families"} and type(inspection["families"]) is dict
                    and set(inspection["families"]) == set(FAMILIES)
                    and all(count_record(row, "logical_bytes") for row in inspection["families"].values())
                    and sum(row["entries"] for row in inspection["families"].values()) <= MAX_CENSUS_ENTRIES,
                    "ACCESS_RECEIPT_INVALID")
        else:
            require(set(inspection) == {"state", "failure"} and valid_access_failure(inspection["failure"]),
                    "ACCESS_RECEIPT_INVALID")
    if result.get("state") != "OBSERVED_METADATA_ONLY":
        keys.add("reason")
        require(result.get("state") == "BLOCKED" and result.get("reason") in BLOCK_REASONS
                and admitted is (result["reason"] == "RETIRED_HISTORY_INVENTORY_UNVERIFIED"),
                "ACCESS_RECEIPT_INVALID")
    else:
        require(admitted, "ACCESS_RECEIPT_INVALID")
    require(set(result) == keys, "ACCESS_RECEIPT_INVALID")
    return result


def execute(env):
    sha, run_id = checked_context(env)
    require_access_predecessors_proof(env, sha, run_id)
    bundle = _bundle(REPO)
    with transport.connection(env) as (ssh, _unused_scp, _unused_target):
        proc = transport.ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-S", "-", "--access-inspection", sha, run_id],
                                 data=bundle, timeout=120)
    require(proc.returncode == 0, "PROBE_UNVERIFIED")
    result = validate_access_receipt(proc.stdout, sha, run_id)
    result["failed_promote_receipt_verified"] = True
    result["prior_diagnostic_receipt_verified"] = True
    return result


def main():
    # Old CLI is retired. Two fixed new modes only; there are no host inputs.
    if sys.argv[1:] == ["--verify-access-predecessors"]:
        try:
            proof = verify_access_predecessors(os.environ)
            destination = Path(os.environ["RUNNER_TEMP"]) / ACCESS_PROOF_NAME
            with destination.open("x", encoding="utf-8") as output:
                json.dump(proof, output, sort_keys=True)
                output.write("\n")
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile):
            print("RC6_ACCESS_PREDECESSORS_PROOF=NO_VERIFICADO")
            raise SystemExit(1) from None
        print("RC6_ACCESS_PREDECESSORS_PROOF=VERIFIED")
        return
    if sys.argv[1:] != ["--access-inspection"]:
        raise SystemExit(2)
    destination = Path(os.environ["RUNNER_TEMP"]) / ACCESS_RECEIPT_NAME
    try:
        result = execute(os.environ)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        # No arbitrary exception text or stdout/stderr. No raw credential or path.
        result = {"schema": ACCESS_SCHEMA, "state": "NO_VERIFICADO", "reason": "TRANSPORT_OR_PROBE_UNVERIFIED",
                  "runtime_validation": "NO_VERIFICADO", "deletion_authority": False,
                  "claim_absence_verified": False, "failed_promote_receipt_verified": False,
                  "prior_diagnostic_receipt_verified": False, "live_database_safety": "NO_VERIFICADO",
                  "live_roles": "NO_VERIFICADO", "effective_pause_gate": "NO_VERIFICADO"}
    with destination.open("x", encoding="utf-8") as output:
        json.dump(result, output, sort_keys=True, allow_nan=False)
        output.write("\n")
    print("RC6_ACCESS_INSPECTION_RESULT=" + result["state"])
    # Typed HOLD or metadata success is a diagnostic result, not release admission.
    raise SystemExit(0 if result["state"] in ("OBSERVED_METADATA_ONLY", "BLOCKED") else 1)


if __name__ == "__main__":
    main()
