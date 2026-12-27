"""Turn bounded CI receipts into read-only RCA observations without log mining.

Identity and SHA-256 must originate from the independently retrieved Actions
artifact/run metadata. This binds local bytes; it does not authenticate GitHub.
Do not pass unsanitized log lines. Unrecognized symptoms remain UNKNOWN.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import rc6_rca_learning as rca
from scripts.porota_rootless_jobs import learning_failure_receipt_valid

MAX_RECEIPT_BYTES = 2 * 1024 * 1024
DEPLOY = "porota.rootless.deploy.v1"
CODE_TESTS = "porota.code-tests.v1"
LEARNING = "rc6.learning-release-failure.v1"
META_FIELDS = frozenset({"run_id", "run_attempt", "job_id", "source_sha", "source_tree",
                         "image_id", "timestamp_utc", "evidence_sha256"})
# Only these explicit historical symptom tuples qualify for a known signature.
# A null phase is UNSPECIFIED, never a guessed SQL statement or failure stage.
DEPLOY_SIGNATURES = {
    ("DEFERRED_LEARNING_CONTINUITY_PREFLIGHT", "DEFERRED_LEARNING_CONTINUITY_BLOCKED"):
        "deferred_learning",
    ("PREFLIGHT", "OWNER_BUSY"): "deploy_owner",
    ("COLD2_ROOTLESS_PREFLIGHT", "COLD2_ROOTLESS_OPERATOR_PAUSE_UNVERIFIED"):
        "operator_pause",
}
LEARNING_SIGNATURES = {
    ("scalping", "BLOCKED", "SQLITE_INTERRUPT", None),
    ("paper_retrospective", "NO_VERIFICADO", "RETROSPECTIVE_QUERY_TIME_BUDGET", "OPERATION_RECONCILIATION"),
    ("scalping", "BLOCKED", "SCALPING_RETROSPECTIVE_TIME_BUDGET", "REPORT_BUILD"),
    ("counterfactual", "BLOCKED", "SQLITE_INTERRUPT", None),
}
RUNNER_PHASES = frozenset({"SOURCE_PRECHECK_PENDING", "PYTEST_PRECHECK_PENDING",
                           "PYTEST_FINAL_RECEIPT_ABSENT", "PYTEST_IN_PROGRESS",
                           "GOVERNED_SHARD_QUORUM_REJECTED", "GOVERNED_SHARD_IN_PROGRESS"})
KNOWN_DEPLOY_PHASES = frozenset({key[0] for key in DEPLOY_SIGNATURES} | {"COMPLETE"})


def _object(pairs):
    value = {}
    for k, v in pairs:
        if k in value:
            rca._reject()
        value[k] = v
    return value


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        rca._reject()
    return number


def normalize(receipt_bytes: bytes, metadata: object) -> dict:
    """Purely parse one exact receipt. Reject malformed or mismatched evidence."""
    if not isinstance(metadata, dict) or set(metadata) != META_FIELDS:
        rca._reject()
    if not isinstance(receipt_bytes, bytes) or not 0 < len(receipt_bytes) <= MAX_RECEIPT_BYTES:
        rca._reject()
    digest = hashlib.sha256(receipt_bytes).hexdigest()
    if digest != rca._hex(metadata["evidence_sha256"], 64):
        rca._reject()
    try:
        receipt = json.loads(receipt_bytes, object_pairs_hook=_object,
                             parse_constant=lambda _: rca._reject(), parse_float=_finite)
    except (ValueError, UnicodeError, RecursionError):
        rca._reject()
    if not isinstance(receipt, dict) or receipt.get("schema") not in (DEPLOY, CODE_TESTS):
        rca._reject()
    schema = receipt["schema"]
    provenance = rca._receipt_provenance({"schema": schema, **{
        key: metadata[key] for key in ("run_attempt", "job_id", "source_tree", "image_id")}})
    run_id = rca._positive(metadata["run_id"])
    sha = rca._hex(metadata["source_sha"], 40)
    when, _ = rca._utc(metadata["timestamp_utc"])
    if any(receipt.get(key) != metadata[key] for key in ("source_sha", "source_tree", "image_id")):
        rca._reject()

    def event(component, phase, state, code="UNKNOWN", contract=None):
        result = {"component": component, "error_code": code,
                  "contract_version": contract or schema, "failure_phase": phase,
                  "process_state": state, "family": "UNSPECIFIED", "schema_identity": schema,
                  "run_id": run_id, "source_sha": sha, "timestamp_utc": when,
                  "evidence_sha256": digest, "receipt_provenance": provenance}
        rca._event(result)
        return result

    events = []
    if schema == CODE_TESTS:
        status = receipt.get("status")
        if status not in ("PASS", "FAIL"):
            rca._reject()
        if status == "FAIL":
            phase = receipt.get("runner_phase")
            # Test names/exception classes/locations alone aren't typed causes.
            # Never emit raw names, paths, assertions or exception text.
            events.append(event("predeploy_code_tests",
                                phase if isinstance(phase, str) and phase in RUNNER_PHASES else "PYTEST_FAILURE",
                                "FAIL"))
    else:
        if receipt.get("attempt") != f"{run_id}-{provenance['run_attempt']}":
            rca._reject()
        state = receipt.get("state")
        if state not in ("BLOQUEADO", "NO_VERIFICADO", "VALIDADO_RUNTIME", "DESPLEGADO"):
            rca._reject()
        if state in ("BLOQUEADO", "NO_VERIFICADO"):
            phase = receipt.get("phase")
            phase = phase if isinstance(phase, str) and phase in KNOWN_DEPLOY_PHASES else "DEPLOY_FAILURE"
            code = receipt.get("failure_signature")
            code = code if isinstance(code, str) else None
            component = DEPLOY_SIGNATURES.get((phase, code))
            if (state == "BLOQUEADO" and component
                    and receipt.get("transport_failure") == "HOST_COMMAND_FAILED"):
                # Deferred custody's exact substate matters; a generic policy
                # failure may be entirely legitimate and is kept UNKNOWN.
                if component == "deferred_learning":
                    continuity = receipt.get("deferred_deploy_continuity")
                    if not isinstance(continuity, dict) or continuity.get("schema") != "rc6.deferred-deploy-continuity.v1" or continuity.get("state") != "UNBRIDGED_EVIDENCE":
                        component = None
                if component:
                    events.append(event(component, phase, state, code))
            relay = receipt.get("release_evidence")
            if isinstance(relay, dict) and "learning_failure" in relay:
                details = relay["learning_failure"]
                if not learning_failure_receipt_valid(details, receipt):
                    rca._reject()
                if (state == "BLOQUEADO" and phase == "COMPLETE"
                        and receipt.get("transport_failure") == "RELEASE_EVIDENCE_REFRESH_INCOMPLETE"
                        and details["decode_state"] == "DECODED"
                        and details["receipt_source_sha"] == sha
                        and type(details["receipt_real_orders_sent"]) is int
                        and details["receipt_real_orders_sent"] == 0
                        and details["receipt_state"] == "PARTIAL"
                        and details["receipt_result"] == "REFRESH_PARTIAL"
                        and type(details["child_exit_code"]) is int and details["child_exit_code"] != 0
                        and type(details["receipt_exit_code"]) is int and details["receipt_exit_code"] != 0
                        and all(details["checks"].get(k) is False for k in ("child_exit", "exit_code", "result", "state"))
                        and all(details["checks"].get(k) is True for k in
                                ("receipt_decode", "object", "schema", "source", "release_sha", "known_at", "real_orders_sent"))):
                    for name, row in sorted(details["components"].items()):
                        if details["checks"].get(name) is not False:
                            continue
                        key = (name, row["state"], row["reason"], row["failure_phase"])
                        typed = key in LEARNING_SIGNATURES and row["state_recognized"] is True
                        events.append(event("learning_" + name,
                                            (row["failure_phase"] or "UNSPECIFIED") if typed else "LEARNING_RELEASE_FAILURE",
                                            row["state"] if typed else "NO_VERIFICADO",
                                            row["reason"] if typed else "UNKNOWN", LEARNING))
            if not events:
                events.append(event("deploy", phase, state))
    return {"schema_version": 1, "events": events}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--registry", type=Path, default=rca.REGISTRY_ROOT / "ops/policy/rc6-rca-signatures-v1.json")
    args = parser.parse_args(argv)
    try:
        if not args.receipt.is_file() or args.receipt.is_symlink() or args.receipt.stat().st_size > MAX_RECEIPT_BYTES:
            rca._reject()
        metadata = rca._json_file(args.metadata, 4096)
        events = normalize(args.receipt.read_bytes(), metadata)
        result = rca.analyze(events, rca._json_file(args.registry, rca.MAX_REGISTRY_BYTES))
    except (rca.UnsafeRCAInput, OSError, ValueError, TypeError, RecursionError):
        print("RC6_RCA_TYPED_RECEIPT=REJECTED", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
