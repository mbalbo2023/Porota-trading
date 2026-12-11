"""Replay the candidate census on the 11 December receipts in READ_ONLY."""

import base64
import csv
from datetime import datetime
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import pwd
import re
import sys
from zoneinfo import ZoneInfo


ROOT = Path("/opt/porota-trading")
PRODUCT = "df974cbc8640eb1574acde0cfa4269c434d8687d"
SOURCE = "aee6e949aeff30151e02043f06147495fa910711"
TREE = "eff4d7c78203ae17e968b92c016dc587441192cd"
IMAGE = "sha256:9a53b4e87a46f665df775a7f1230dbb6bdc0ea8a04f6396021d1890182391da9"
CANDIDATE = "a48ee2a2bf0577dd3e5d2cabd61739660917df74"
PROJECTION_SHA256 = "707b023f865c62b53d9b630a78f5beefe381000ad3aab068632e17c1cbc0f4ee"
START = "2026-12-11T13:30:00.000000+00:00"
END = "2026-12-11T20:00:00.000000+00:00"
MAX_WIRE_BYTES = 512 * 1024
MAX_REPORT_BYTES = 5 * 1024 * 1024


OBSERVER = '''
import base64
from contextlib import closing
from datetime import datetime, timezone
import gzip
import json
import sqlite3
from time import monotonic

import rc6_scalping_retrospective as installed


def census():
    candidate = {"__file__": installed.__file__, "__name__": "rc6_census_candidate"}
    exec(compile(candidate_source, "rc6_scalping_retrospective_candidate.py", "exec"), candidate)
    with installed.source_reader() as read, closing(sqlite3.connect(":memory:")) as checkpoint:
        if read.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise ValueError("PAPER_SOURCE_READ_ONLY_REQUIRED")
        read.execute("BEGIN")
        dataset = installed._guard(read)
        checkpoint.row_factory = sqlite3.Row
        checkpoint.executescript(candidate["_SCHEMA"])
        aggregate = candidate["_aggregate"]()
        run = {"id": 1, "cutoff": end, "stage": "DONE"}
        deadline = monotonic() + 5
        read.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
        rows = read.execute("""SELECT rowid AS source_id,attempted_at,completed_at,evaluated_count,
            length(CAST(detail AS BLOB)) AS payload_bytes,
            CASE WHEN length(CAST(detail AS BLOB))<=? THEN detail END AS payload
            FROM intraday_scalping_iol_cycles WHERE attempted_at>=? AND attempted_at<?
            ORDER BY attempted_at LIMIT 2049""", (candidate["MAX_CELL"], start, end))
        seen = 0
        for row in rows:
            seen += 1
            if seen > 2048 or monotonic() >= deadline:
                raise ValueError("SCALPING_RECEIPT_READ_BUDGET")
            candidate["_cycle"](checkpoint, run, row, aggregate)
        if aggregate["counts"]["cycle_rows"] != seen:
            raise ValueError("SCALPING_RECEIPT_CLOCK_SCOPE")
        read.set_progress_handler(None, 0)
        records, _ = candidate["_records"](checkpoint, run, "scalping_audit_cycles", "source_id DESC")
        summary = candidate["_census_report"](aggregate, records, True)
    with installed.source_reader() as check:
        if installed._guard(check) != dataset:
            raise ValueError("PAPER_SOURCE_DATASET_CHANGED")
    return {"observed_at_utc": datetime.now(timezone.utc).isoformat(), "from_utc": start,
            "through_exclusive_utc": end, "algorithm": candidate["ALGORITHM"], "cycles_read": seen,
            "pre_evaluation_census": summary, "cycle_records": records,
            "paper_safety_before": {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0},
            "paper_safety_after": {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0}}


raw = json.dumps(census(), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
if len(raw) > expanded_limit:
    raise ValueError("SCALPING_RECEIPT_EXPANDED_BUDGET")
print(base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii"))
'''


def on_host(candidate_source):
    account = pwd.getpwuid(os.getuid())
    if account.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(account.pw_dir) / ".local/state/porota-rc6/releases" / SOURCE / "source"
    if not source.is_dir() or any(path.is_symlink() for path in (source, *source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host

    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, _ = verified_host(ROOT, identity)
        observed = (current["deployment_sha"], current["source_sha"], current["source_tree"], current["image_id"],
                    current["health"]["orders_guard"], current["operating_mode"], current["execution_mode"])
        if observed != (PRODUCT, SOURCE, TREE, IMAGE, "BLOCKED", "PRODUCTION_PAPER", "SIMULATION"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        database = ROOT / DB_RELATIVE
        before = database_snapshot(database)
        # The candidate only runs its parser and queries a read-only connection.
        # The audit checkpoint lives in process memory and disappears on exit.
        program = (f"candidate_source={candidate_source!r}\nstart={START!r}\nend={END!r}\n"
                   f"expanded_limit={MAX_REPORT_BYTES}\n" + OBSERVER)
        result = manager.docker.command_result("container", "exec", current["roles"]["observer"],
                                               "python", "-B", "-c", program, timeout=20)
        if result.returncode:
            lines = result.stderr.strip().splitlines()
            reason = lines[-1].partition(": ")[2] if lines else ""
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", reason):
                reason = "SCALPING_OBSERVER_READ_FAILED"
            raise ValueError(reason)
        if len(result.stdout) > MAX_WIRE_BYTES:
            raise ValueError("SCALPING_RECEIPT_TRANSPORT_BUDGET")
        latest, _ = read_release_state(identity)
        if latest != current or database_snapshot(database) != before:
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_DATASET_CHANGED")
    return {"state": "OBSERVED", "read_only": True, "deployment_sha": PRODUCT, "source_sha": SOURCE,
            "source_tree": TREE, "image_id": IMAGE, "candidate_sha": CANDIDATE,
            "projection_sha256": PROJECTION_SHA256, "orders_guard": "BLOCKED", "real_orders_sent": 0,
            "provider_requests_generated": 0, "ppi_watch_queried": False, "data": result.stdout.strip()}


def main():
    from scripts.porota_actions_host import connection, ssh_run

    candidate_path, output_path = map(Path, sys.argv[1:])
    try:
        candidate = candidate_path.read_bytes()
        if sha256(candidate).hexdigest() != PROJECTION_SHA256:
            raise ValueError("SCALPING_CANDIDATE_DIGEST_UNVERIFIED")
        probe = Path(__file__).read_text().split("\ndef main():", 1)[0]
        probe += f"\nremote_candidate = {candidate.decode()!r}\n"
        probe += '''
try:
    print(json.dumps(on_host(remote_candidate), allow_nan=False))
except Exception as error:
    message = str(error)
    reason = message if re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", message) else "SCALPING_READ_ONLY_FAILED"
    print(json.dumps({"state": "NO_VERIFICADO", "reason": reason}))
'''
        with connection(os.environ) as (ssh, _, _target):
            result = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-"], data=probe.encode(), timeout=35)
        if result.returncode or len(result.stdout) > MAX_WIRE_BYTES + 4096:
            raise ValueError("SCALPING_RECEIPT_TRANSPORT_UNAVAILABLE")
        receipt = json.loads(result.stdout)
        if receipt.get("state") == "OBSERVED":
            packed = base64.b64decode(receipt.pop("data"), validate=True)
            with gzip.GzipFile(fileobj=BytesIO(packed)) as archive:
                raw = archive.read(MAX_REPORT_BYTES + 1)
            if len(raw) > MAX_REPORT_BYTES:
                raise ValueError("SCALPING_RECEIPT_EXPANDED_BUDGET")
            receipt.update(json.loads(raw), projection_payload_sha256=sha256(raw).hexdigest())
    except (OSError, ValueError) as error:
        message = str(error)
        reason = message if re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", message) else "SCALPING_READ_ONLY_FAILED"
        receipt = {"state": "NO_VERIFICADO", "reason": reason}
    output_path.write_text(json.dumps(receipt, sort_keys=True, allow_nan=False) + "\n")
    if receipt.get("state") == "OBSERVED" and receipt.get("read_only") is True:
        argentina = ZoneInfo("America/Argentina/Buenos_Aires")
        with output_path.with_suffix(".csv").open("w", newline="", encoding="utf-8") as out:
            rows = csv.writer(out)
            rows.writerow(("motor", "symbol", "family", "market", "currency", "settlement", "stage",
                           "at_utc", "at_art", "reason", "data_source", "local_trade_utc",
                           "source_rowid", "source_sha256"))
            for cycle in receipt["cycle_records"]:
                for row in cycle.get("pre_evaluation_exclusions", ()):
                    at_art = datetime.fromisoformat(row["at"]).astimezone(argentina).isoformat()
                    rows.writerow(("SCALPING", *row["identity"], row["stage"], row["at"], at_art,
                                   row["reason"], row["data_source"], row["local_trade_at"],
                                   cycle["source_rowid"], cycle["source_sha256"]))
    print(json.dumps({key: receipt.get(key) for key in ("state", "candidate_sha", "cycles_read", "reason")}))
    return 0 if receipt.get("state") == "OBSERVED" and receipt.get("read_only") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
