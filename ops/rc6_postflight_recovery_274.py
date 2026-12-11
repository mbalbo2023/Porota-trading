"""Complete the pending evidence for the already running Promote #274."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import porota_actions_host as host


ATTEMPT = "48899304803-1"
PRODUCT = "0970f730262751472c49a2da8620d72934d42dae"
IMAGE = "sha256:ef11a95f57031df8119b26f87d9b081d9324e03ec38614d8eb21e9e8c462832d"
SOURCE = "a48ee2a2bf0577dd3e5d2cabd61739660917df74"
TREE = "3cd0ab0df012f5f72184fb08ded773e46e5a4ad2"
PROCESSOR = "707b023f865c62b53d9b630a78f5beefe381000ad3aab068632e17c1cbc0f4ee"
FAILED_ARTIFACT = 16583051982
FAILED_ZIP_SHA256 = "745f059675dd5f90b503aa3a16a9bdc942ab2b1c3d993ba9dd6ed4e3ac974f34"
TESTED_ARTIFACT = 16581517914
TESTED_ZIP_DIGEST = "sha256:e245889e39b928f2ac4f96f008ce929143f86cdc4c40e1eb7d9427c949408191"
TIME_BUDGET = "SCALPING_RETROSPECTIVE_TIME_BUDGET"
COORDINATES = ("source_sha", "source_tree", "image_id", "attempt", "deployment_sha", "roles", "database")


PROBE = '''
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

expected, start_floor, start_ceiling, processor = json.loads(sys.argv[1])
sha = expected["source_sha"]
assert re.fullmatch(r"[0-9a-f]{40}", sha) and os.getuid() == os.geteuid() > 0
source = Path.home() / ".local/state/porota-rc6/releases" / sha / "source"
assert source.is_dir() and not any(path.is_symlink() for path in (source, *source.parents))
sys.path.insert(0, str(source))
from cg_paper_workspace import artifact_root
from rc6_counterfactual_close import DB_NAME
from rc6_scalping_retrospective import ALGORITHM, PROCESSING_SHA256
from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, no_alias
from scripts.porota_rootless_jobs import scheduler_lock, verified_host

root = Path("/opt/porota-trading")
identity = Identity.current()
with scheduler_lock(identity):
    manager, current, _ = verified_host(root, identity)
    assert all(current[key] == value for key, value in expected.items())
    assert current["health"]["orders_guard"] == "BLOCKED"
    assert PROCESSING_SHA256 == processor
    for role in current["roles"]:
        observed = manager.check_role(current, role)["State"]
        started = datetime.fromisoformat(observed["StartedAt"].replace("Z", "+00:00"))
        assert observed["Running"] is True
        assert datetime.fromisoformat(start_floor) <= started <= datetime.fromisoformat(start_ceiling)
    assert database_snapshot(root / DB_RELATIVE) == expected["database"]
    journal = no_alias(artifact_root(root / DB_RELATIVE) / "reports" / DB_NAME)
    wal, shm = Path(str(journal) + "-wal"), Path(str(journal) + "-shm")
    assert not (wal.exists() and wal.stat().st_size and not shm.exists())
    with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        pending = db.execute("""SELECT r.id,r.cutoff,r.candidate_expected,r.candidate_scanned,r.cycle_expected,
            r.cycle_scanned,r.stage,p.prepared_sha256,p.published_sha256
            FROM scalping_audit_runs r LEFT JOIN scalping_audit_publications p ON p.run_id=r.id
            WHERE r.release_sha=? AND r.algorithm=? AND r.processing_sha256=? ORDER BY r.id DESC LIMIT 1""",
            (sha, ALGORITHM, processor)).fetchone()
        assert pending is not None and pending["stage"] in ("CYCLES", "CANDIDATES", "DONE")
        assert pending["candidate_scanned"] <= pending["candidate_expected"]
        assert pending["cycle_scanned"] <= pending["cycle_expected"]
    assert database_snapshot(root / DB_RELATIVE) == expected["database"]
    print(json.dumps({"runtime": {key: current[key] for key in expected}, "checkpoint": dict(pending),
                      "orders_guard": "BLOCKED", "real_orders_sent": 0}))
'''


def probe(ssh, original):
    expected = {key: original[key] for key in COORDINATES}
    start_floor = original["paper_exit_continuity"]["checked_at"]
    start_ceiling = original["deployment_phases"]["physical_installation"]["containers_started_at"]
    proc = host.ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-c", PROBE,
                              json.dumps([expected, start_floor, start_ceiling, PROCESSOR])], timeout=40)
    host.require(proc.returncode == 0, "RECOVERY_INSTALLED_CHECKPOINT_UNVERIFIED")
    proof = host.decode_receipt(proc.stdout)
    host.require(proof.get("runtime") == expected and proof.get("orders_guard") == "BLOCKED"
                 and type(proof.get("real_orders_sent")) is int and proof["real_orders_sent"] == 0,
                 "RECOVERY_INSTALLED_RELEASE_MISMATCH")
    return proof["checkpoint"]


def original_receipt(folder):
    original = host.decode_receipt((folder / "original-runtime.json").read_bytes())
    raw = (folder / "download.json").read_bytes()
    download = host.decode_receipt(raw)
    phases = original["deployment_phases"]
    failure = original["release_evidence"]["learning_failure"]
    host.require(original["state"] == "BLOQUEADO" and original["attempt"] == ATTEMPT
                 and original["deployment_sha"] == PRODUCT and original["source_sha"] == SOURCE
                 and original["source_tree"] == TREE and original["image_id"] == IMAGE
                 and original["transport_failure"] == "RELEASE_EVIDENCE_REFRESH_INCOMPLETE"
                 and original["release_evidence"]["reason"] == "LEARNING_RELEASE_REFRESH_INCOMPLETE"
                 and failure["components"]["scalping"]["reason"] == TIME_BUDGET
                 and phases["physical_installation"]["state"] == "DESPLEGADO"
                 and phases["initial_health"]["state"] == "VALIDADO_RUNTIME"
                 and original["paper_opening"]["result"] == "NO_GO_PAPER_SCALPING"
                 and original["paper_opening"]["reason"] == "PAPER_RELEASE_REVALIDATION_OUTSIDE_SESSION"
                 and original["health"]["market_session"] == "MARKET_CLOSED"
                 and download["artifact_id"] == TESTED_ARTIFACT and download["artifact_digest"] == TESTED_ZIP_DIGEST
                 and sha256(raw).hexdigest() == original["download_receipt_sha256"]
                 and all(download[key] == original[key] for key in ("source_sha", "source_tree", "image_id", "deployment_sha")),
                 "RECOVERY_ORIGINAL_RECEIPT_INVALID")
    return original


def save(path, record):
    path.write_text(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")


def verify(folder):
    original = original_receipt(folder)
    with host.connection(os.environ) as (ssh, _, __):
        checkpoint = probe(ssh, original)
    original["postflight_recovery"] = {"operation": "RESUME_POSTFLIGHT_ONLY", "original_state": original["state"],
        "original_failure": original.pop("transport_failure"), "original_artifact_id": FAILED_ARTIFACT,
        "original_zip_sha256": FAILED_ZIP_SHA256, "physical_deployment_repeated": False,
        "observed_at": datetime.now(timezone.utc).isoformat(), "checkpoint_before": checkpoint}
    original["state"] = "VALIDADO_RUNTIME"
    host.validate_runtime_receipt(original, original, 0)
    save(folder / "runtime.json", original)
    print(json.dumps({"checkpoint_before": checkpoint}, sort_keys=True))


def progress(checkpoint):
    return (checkpoint["id"], checkpoint["cycle_scanned"] + checkpoint["candidate_scanned"],
            checkpoint["stage"] == "DONE", bool(checkpoint["prepared_sha256"]), bool(checkpoint["published_sha256"]))


def refresh(folder):
    path = folder / "runtime.json"
    current = host.decode_receipt(path.read_bytes())
    recovery = current["postflight_recovery"]
    attempts = recovery["refresh_attempts"] = []
    before = recovery["checkpoint_before"]
    with host.connection(os.environ) as (ssh, _, __):
        for _ in range(2):
            evidence = host.release_evidence_postflight(ssh, current)
            after = probe(ssh, current)
            current["release_evidence"] = evidence
            cause = evidence.get("learning_failure", {}).get("components", {}).get("scalping", {}).get("reason")
            attempts.append({"result": evidence.get("result"), "state": evidence.get("state"),
                             "reason": evidence.get("reason"), "scalping_reason": cause, "checkpoint_after": after})
            save(path, current)
            print(json.dumps(attempts[-1], sort_keys=True), flush=True)
            if (evidence.get("state"), evidence.get("result")) == ("OBSERVED", "REFRESHED"):
                host.require(after["stage"] == "DONE" and after["prepared_sha256"]
                             and after["prepared_sha256"] == after["published_sha256"], "RECOVERY_CENSUS_NOT_PUBLISHED")
                current["iol_rest"]["health"] = host.scheduler_postflight(ssh, current, "health", "IOL_REST")
                save(path, current)
                return
            if cause != TIME_BUDGET or after["id"] != before["id"] or progress(after) <= progress(before):
                break
            before = after
    raise ValueError("RECOVERY_RELEASE_EVIDENCE_INCOMPLETE")


if __name__ == "__main__":
    folder = Path(os.environ["RC6_RECOVERY_DIR"])
    {"verify": verify, "refresh": refresh}[sys.argv[1]](folder)
