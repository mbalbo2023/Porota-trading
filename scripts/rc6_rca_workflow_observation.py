"""Non-authoritative, receipt-scoped Actions bridge for the typed RCA analyzer.

This step executes before workflow conclusion. Final run outcome is deliberately
not inferred from receipt status, job status, or number of matched signatures.
"""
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
WORKFLOW_NAMES = {"predeploy": "Porota Predeploy V2", "deploy": "Porota Deploy V2 Promote"}
SCHEMAS = {"predeploy": typed.CODE_TESTS, "deploy": typed.DEPLOY}
RUN_SCOPES = {"predeploy": "PREDEPLOY_V2", "deploy": "DEPLOY_V2_PROMOTE"}
OBSERVATION_SCHEMA = "rc6.rca.workflow-observation.v2"


def metadata(*, kind, jobs, run, attempt, source, tree, image, receipt, observed_at, job_head_sha):
    if kind not in JOB_NAMES or not isinstance(jobs, dict):
        rca._reject()
    run = rca._positive(run)
    attempt = rca._positive(attempt, 10**6)
    source = rca._hex(source, 40)
    head = rca._hex(job_head_sha, 40)
    # Pull-request job head is the candidate, not the synthetic merge SHA.
    # Promote runs on the exact checked-out product revision; this SHA may
    # differ from the candidate source of the downloaded immutable artifact.
    if kind == "predeploy" and head != source:
        rca._reject()
    rows = jobs.get("jobs")
    if not isinstance(rows, list):
        rca._reject()
    found = [j for j in rows if isinstance(j, dict) and j.get("name") == JOB_NAMES[kind]]
    if len(found) != 1:
        rca._reject()
    job = found[0]
    if (rca._positive(job.get("run_id")) != run
            or rca._positive(job.get("run_attempt"), 10**6) != attempt
            or job.get("workflow_name") != WORKFLOW_NAMES[kind]
            or job.get("head_sha") != head):
        rca._reject()
    return {"run_id": run, "run_attempt": attempt,
            "job_id": rca._positive(job.get("id")), "source_sha": source,
            "source_tree": rca._hex(tree, 40),
            "image_id": rca._checked(image, r"sha256:[0-9a-f]{64}", limit=71),
            "timestamp_utc": rca._utc(observed_at)[0],
            "evidence_sha256": hashlib.sha256(receipt).hexdigest()}


def scope(kind, *, identity=None, receipt=None):
    """A receipt observation is never a conclusion about the whole run."""
    primary = "CODE_TESTS" if kind == "predeploy" else "ROOTLESS_DEPLOY"
    coverage = [{"receipt_scope": primary, "receipt_state": "NOT_OBSERVED"}]
    if receipt is not None:
        state = receipt["status"] if kind == "predeploy" else receipt["state"]
        coverage[0]["receipt_state"] = state
        if kind == "predeploy":
            coverage[0]["diagnostic_scan"] = typed.predeploy_diagnostic(receipt)[1]
    if kind == "deploy":
        audit_state = typed.integral_audit(receipt)[0] if receipt is not None else "NOT_OBSERVED"
        coverage.append({"receipt_scope": "INTEGRAL_AUDIT", "receipt_state": audit_state})
    return {"schema": OBSERVATION_SCHEMA, "run_scope": RUN_SCOPES[kind],
            "run_conclusion": "NOT_OBSERVED", "analysis_scope": "RECEIPTS_ONLY",
            "identity": identity,
            "receipt_identity_status": "LOCAL_RECEIPT_BOUND" if identity else "NO_VERIFICADO",
            "artifact_authentication": "NOT_ATTESTED_BY_BRIDGE",
            "coverage": coverage}


def observe(*, kind, jobs, run, attempt, source, tree, image, receipt, observed_at, job_head_sha, registry):
    meta = metadata(kind=kind, jobs=jobs, run=run, attempt=attempt, source=source, tree=tree,
                    image=image, receipt=receipt, observed_at=observed_at, job_head_sha=job_head_sha)
    data = typed.normalize(receipt, meta, expected_schema=SCHEMAS[kind])
    result = rca.analyze(data, registry)
    # Preserve custody even for an empty incident list (e.g. a PASS code
    # receipt, which says nothing about other predeploy steps).
    identity = {**meta, "job_head_sha": job_head_sha, "workflow_name": WORKFLOW_NAMES[kind],
                "receipt_schema": SCHEMAS[kind]}
    result["workflow_observation"] = scope(kind, identity=identity, receipt=typed.decode_receipt(receipt))
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kind", choices=JOB_NAMES, required=True)
    p.add_argument("--run", type=int, required=True)
    p.add_argument("--attempt", type=int, required=True)
    p.add_argument("--jobs", type=Path, required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--tree", required=True)
    p.add_argument("--job-head", required=True)
    p.add_argument("--image", default="")
    p.add_argument("--download", type=Path)
    args = p.parse_args(argv)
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
        result = observe(kind=args.kind, jobs=rca._json_file(args.jobs, 2*1024*1024),
                         run=args.run, attempt=args.attempt, source=args.source,
                         tree=args.tree, image=image, receipt=args.receipt.read_bytes(),
                         observed_at=datetime.now(timezone.utc).isoformat(), job_head_sha=args.job_head,
                         registry=rca._json_file(rca.REGISTRY_ROOT / "ops/policy/rc6-rca-signatures-v1.json",
                                                 rca.MAX_REGISTRY_BYTES))
    except (rca.UnsafeRCAInput, OSError, ValueError, TypeError, AttributeError, RecursionError):
        print(json.dumps({"schema_version": 1, "status": "NO_VERIFICADO",
                          "reason": "TYPED_CUSTODY_UNAVAILABLE_OR_REJECTED",
                          "go_decision": "NO_AUTOMATIC_GO", "automatic_go": False,
                          "auto_merge": False, "auto_deploy": False, "auto_trade": False,
                          "workflow_observation": scope(args.kind)}))
        return 0
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
