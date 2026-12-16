"""Explicit same-day repair for a witnessed postclose timeout. No timers or orders."""
from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile

from cg_paper_workspace import artifact_root, checked_path, database_path, identity_from_connection
from rc6_postclose_source_contract import ART, same_close_source, verified_current_source
from rc6_postclose_review import verified_snapshot_paper_safety
from rc6_scheduler_snapshot import instant
from scripts.rc6_source_cycle_dispatch import phase_status, postclose_window


def require(ok):
    if not ok:
        raise ValueError("CAMPAIGN_RECOVERY_UNVERIFIED")


def inputs(db):
    import rc6_snapshot as snapshot
    import rc6_decision_evidence_report as decisions
    import rc6_postclose_review as review
    return {"snapshot": snapshot.OUTPUT, "review": review.OUTPUT, "decision": decisions.output_path(),
            "alternatives": artifact_root(db) / "reports" / decisions.COUNTERFACTUAL_NAME}


def read_files(files, db):
    result = {}
    for name, path in files.items():
        path = checked_path(path)
        require(path.resolve().is_relative_to(db.parent.resolve()))
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            before = os.fstat(handle.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 < before.st_size <= 32*1024**2)
            raw = handle.read(before.st_size + 1)
            after = path.lstat()
            require(len(raw) == before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
                    and os.path.samestat(before, after))
            result[name] = raw
    return result


def fingerprint(files):
    return sha256(json.dumps({k: sha256(v).hexdigest() for k, v in files.items()},
                             separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def paper_identity(db):
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        row = conn.execute("SELECT mode,real_orders_sent,session_state FROM observer_state WHERE id=1").fetchone()
        require(row == ("PRODUCTION_PAPER", 0, "MARKET_CLOSED") and type(row[1]) is int)
        return identity_from_connection(conn)["dataset_id"]


def validate(files, now, dataset, *, release=None, failed=None):
    """Bind the original joint digest, the actual cut and the distinct replay."""
    docs = {k: json.loads(v) for k, v in files.items()}
    require(all(type(x) is dict for x in docs.values()))
    snap, review, decision, alt = (docs[k] for k in ("snapshot","review","decision","alternatives"))
    clocks = [instant(x.get("generated_at")) for x in (snap, review, decision)]
    day = now.astimezone(ART).date()
    start, end = postclose_window(day)
    require(all(clocks) and start <= clocks[0] <= clocks[2] <= now
            and clocks[0].replace(microsecond=0) <= clocks[1] <= clocks[2]
            and review.get("source_snapshot_generated_at") == snap.get("generated_at")
            and now >= end and phase_status(start, "postclose_snapshot")[0])
    require(snap.get("phase") == "postclose" and verified_snapshot_paper_safety(snap)
            and snap.get("status") == review.get("status") == "VERIFIED"
            and review.get("real_orders_authorized") is False and review.get("read_only") is True and decision.get("read_only") is True
            and decision.get("real_orders_authorized") is False and alt.get("real_orders_authorized") is False
            and decision.get("generated_at") == alt.get("generated_at")
            and decision.get("postclose_eod_source") == alt.get("postclose_eod_source")
            and decision.get("postclose_report_status") == alt.get("postclose_report_status")
            and decision.get("postclose_paper_safety_findings", []) == [])
    native = snap.get("postclose_eod_source")
    require(isinstance(native, dict) and native.get("source") == "IOL_REST"
            and native.get("paper_dataset_id") == dataset and native == review.get("postclose_eod_source")
            and verified_current_source(native, clocks[0]))
    if failed is not None:
        require(fingerprint(files) == failed and clocks[2] < end
                and decision.get("learning_production_state") == "BLOCKED"
                and decision.get("scalping") == {"state":"BLOCKED","reason":"SCALPING_RETROSPECTIVE_TIME_BUDGET"})
    else:
        current = decision.get("postclose_eod_source")
        require(release and end <= clocks[0] and instant(release["recorded_at"]) <= clocks[0]
                and native.get("source_sha") == release["candidate_sha"]
                and native.get("required_native_sha256") and isinstance(current, dict)
                and same_close_source(native, current) and verified_current_source(current, now)
                and decision.get("postclose_report_status") == "VERIFIED"
                and decision.get("learning_production_state") == "COMPLETE"
                and (decision.get("scalping") or {}).get("state") == "OBSERVED"
                and (decision["scalping"].get("coverage") or {}).get("all_retained_rows_scanned") is True)
    return clocks[2].isoformat()


def attest(db, now, failed, *, release=None):
    require(isinstance(failed, str) and re.fullmatch("[a-f0-9]{64}", failed))
    files = inputs(db)
    dataset = paper_identity(db)
    directory = checked_path(artifact_root(db) / "reports" / "postclose-recovery" / failed / "decision.json").parent
    originals = {key: directory / (key + ".json") for key in files}
    if release is None and not directory.exists():
        raw = read_files(files, db)
        validate(raw, now, dataset, failed=failed)
        directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory.parent) as stage:
            for key, target in originals.items():
                (Path(stage) / target.name).write_bytes(raw[key])
            os.rename(stage, directory)
    archived = read_files(originals, db)
    first = validate(archived, now, dataset, failed=failed)
    info = {"kind": "POSTCLOSE_RECOVERY", "scheduled_at": first, "failed_sha256": failed,
            "on_time": False, "failure": "SCALPING_RETROSPECTIVE_TIME_BUDGET"}
    if release is not None:
        replay = read_files(files, db)
        info["recovered_at"] = validate(replay, now, dataset, release=release)
        info["recovered_sha256"] = fingerprint(replay)
    return info


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--archive-failed", required=True)
    print(json.dumps(attest(database_path(), datetime.now(timezone.utc), parser.parse_args().archive_failed)))
