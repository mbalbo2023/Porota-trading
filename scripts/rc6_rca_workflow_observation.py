"""Non-authoritative Actions bridge for the typed RCA receipt analyzer."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from scripts import rc6_rca_learning as rca
from scripts import rc6_rca_typed_receipts as typed

JOB_NAMES = {"predeploy": "Exact artifact predeploy gate",
             "deploy": "Promote the tested artifact and verify runtime"}


def metadata(*, kind, jobs, run, attempt, source, tree, image, receipt, observed_at):
    if kind not in JOB_NAMES or not isinstance(jobs, dict):
        rca._reject()
    rows = jobs.get("jobs")
    if not isinstance(rows, list):
        rca._reject()
    found = [j for j in rows if isinstance(j, dict) and j.get("name") == JOB_NAMES[kind]]
    if len(found) != 1:
        rca._reject()
    job = found[0]
    if job.get("run_id") != run or job.get("run_attempt") != attempt:
        rca._reject()
    return {"run_id": rca._positive(run), "run_attempt": rca._positive(attempt),
            "job_id": rca._positive(job.get("id")), "source_sha": rca._hex(source, 40),
            "source_tree": rca._hex(tree, 40), "image_id": image,
            "timestamp_utc": rca._utc(observed_at)[0],
            "evidence_sha256": hashlib.sha256(receipt).hexdigest()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kind", choices=JOB_NAMES, required=True)
    p.add_argument("--run", type=int, required=True)
    p.add_argument("--attempt", type=int, required=True)
    p.add_argument("--jobs", type=Path, required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--tree", required=True)
    p.add_argument("--image", default="")
    p.add_argument("--download", type=Path)
    args = p.parse_args()
    try:
        if args.download is not None:
            if args.kind != "deploy":
                rca._reject()
            download = rca._json_file(args.download, 16384)
            if (download.get("schema") != "porota.release.download.v1"
                    or download.get("source_sha") != args.source
                    or download.get("source_tree") != args.tree):
                rca._reject()
            image = download.get("image_id")
        else:
            if args.kind != "predeploy":
                rca._reject()
            image = args.image
        if (not args.receipt.is_file() or args.receipt.is_symlink()
                or args.receipt.stat().st_size > typed.MAX_RECEIPT_BYTES):
            rca._reject()
        receipt = args.receipt.read_bytes()
        meta = metadata(kind=args.kind, jobs=rca._json_file(args.jobs, 2*1024*1024),
                        run=args.run, attempt=args.attempt, source=args.source,
                        tree=args.tree, image=image, receipt=receipt,
                        observed_at=datetime.now(timezone.utc).isoformat())
        result = rca.analyze(typed.normalize(receipt, meta),
                             rca._json_file(rca.REGISTRY_ROOT / "ops/policy/rc6-rca-signatures-v1.json",
                                            rca.MAX_REGISTRY_BYTES))
    except (rca.UnsafeRCAInput, OSError, ValueError, TypeError, AttributeError, RecursionError):
        print(json.dumps({"schema_version": 1, "status": "NO_VERIFICADO",
                          "reason": "TYPED_CUSTODY_UNAVAILABLE_OR_REJECTED",
                          "automatic_go": False, "auto_deploy": False, "auto_trade": False}))
        return 0
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
