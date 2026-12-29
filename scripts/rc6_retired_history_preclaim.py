"""Protected-main, one-shot #322 preclaim metadata observation via existing SSH.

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
import subprocess
import sys
import zipfile

from scripts import porota_actions_host as transport
from scripts.rc6_retired_history_preclaim_probe import (BLOCK_REASONS, FAMILIES, FAILURE_RUN_ID,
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
    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "observe",
}
WORKFLOW = "mbalbo2023/Porota-trading/.github/workflows/rc6-retired-history-preclaim-readonly.yml@refs/heads/main"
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
FAILURE_PROOF_NAME = "rc6-retired-history-failed-promote-proof.json"



def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def checked_context(env):
    sha, run_id = env.get("GITHUB_SHA", ""), env.get("GITHUB_RUN_ID", "")
    require(all(env.get(key) == value for key, value in ENV_REQUIRED.items())
        and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW and env.get("GITHUB_WORKFLOW_SHA") == sha
        and re.fullmatch("[a-f0-9]{40}", sha) is not None and re.fullmatch("[1-9][0-9]{0,19}", run_id) is not None
        and run_id != FAILURE_RUN_ID and env.get("GITHUB_WORKSPACE") == str(REPO), "CONTEXT_DENIED")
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


def validate_receipt(raw, sha, run_id):
    require(type(raw) is bytes and 0 < len(raw) <= 16384, "RECEIPT_INVALID")
    def pairs(items):
        result = {}
        for k, v in items:
            require(k not in result, "RECEIPT_INVALID")
            result[k] = v
        return result
    result = json.loads(raw, object_pairs_hook=pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("RECEIPT_INVALID")))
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


def execute(env):
    sha, run_id = checked_context(env)
    require_failed_promote_proof(env, sha, run_id)
    bundle = _bundle(REPO)
    with transport.connection(env) as (ssh, _unused_scp, _unused_target):
        proc = transport.ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-S", "-", sha, run_id],
                                 data=bundle, timeout=120)
    require(proc.returncode == 0, "PROBE_UNVERIFIED")
    result = validate_receipt(proc.stdout, sha, run_id)
    result["failed_promote_receipt_verified"] = True
    return result


def main():
    # Exactly one fixed runner verification mode, no user input or host action.
    if sys.argv[1:] == ["--verify-failure"]:
        try:
            proof = verify_failed_promote(os.environ)
            destination = Path(os.environ["RUNNER_TEMP"]) / FAILURE_PROOF_NAME
            with destination.open("x", encoding="utf-8") as output:
                json.dump(proof, output, sort_keys=True)
                output.write("\n")
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile):
            print("RC6_FAILED_PROMOTE_PROOF=NO_VERIFICADO")
            raise SystemExit(1) from None
        print("RC6_FAILED_PROMOTE_PROOF=VERIFIED")
        return
    if len(sys.argv) != 1:
        raise SystemExit(2)
    destination = Path(os.environ["RUNNER_TEMP"]) / "rc6-retired-history-preclaim.json"
    try:
        result = execute(os.environ)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        # No arbitrary exception text or stdout/stderr. No raw credential or path.
        result = {"schema": SCHEMA, "state": "NO_VERIFICADO", "reason": "TRANSPORT_OR_PROBE_UNVERIFIED",
                  "runtime_validation": "NO_VERIFICADO", "deletion_authority": False,
                  "claim_absence_verified": False, "failed_promote_receipt_verified": False,
                  "live_database_safety": "NO_VERIFICADO", "live_roles": "NO_VERIFICADO",
                  "effective_pause_gate": "NO_VERIFICADO"}
    with destination.open("x", encoding="utf-8") as output:
        json.dump(result, output, sort_keys=True, allow_nan=False)
        output.write("\n")
    print("RC6_PRECLAIM_RESULT=" + result["state"])
    # A typed inventory HOLD is a successful read-only diagnostic, not a GO.
    raise SystemExit(0 if result["state"] in ("OBSERVED_METADATA_ONLY", "BLOCKED") else 1)


if __name__ == "__main__":
    main()
