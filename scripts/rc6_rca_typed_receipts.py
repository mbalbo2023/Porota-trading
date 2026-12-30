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
from scripts.rc6_fund_release_failure import KNOWN_SIGNATURES as FCI_RELEASE_FAILURE_SIGNATURES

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
    ("POSTFLIGHT", "RUNTIME_STARTUP_TIMEOUT"): "runtime_startup",
    ("RETIRED_HISTORY_PREFLIGHT", "RETIRED_RUNTIME_CLOSED_TRANSITION_REQUIRED"):
        "retired_runtime_transition",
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
                           "GOVERNED_SHARD_QUORUM_REJECTED", "GOVERNED_SHARD_IN_PROGRESS",
                           "DUAL_SUITE_RELEASE_CONTROL_RECEIPT_REQUIRED"})
KNOWN_DEPLOY_PHASES = frozenset({key[0] for key in DEPLOY_SIGNATURES} | {"COMPLETE"})
INTEGRAL_CHECKS = frozenset({"physical_and_initial_health", "installed_inventory",
                             "critical_scheduler_bindings", "isolated_replay",
                             "dashboard_playwright", "release_evidence"})
# Keep the original six-key receipt format readable; the current host adds
# an independent observation-timer predicate, not an alias for scheduler health.
CURRENT_INTEGRAL_CHECKS = INTEGRAL_CHECKS | {"unique_observation_timer"}
UNIVERSAL_SQL_GAP = "UNIVERSAL_TRADER_SQL_RECONCILIATION_UNVERIFIED"
BOUNDED_TRADER_RED = "BOUNDED_TRADER_POSTFLIGHT_BLOCKED"
BOUNDED_TRADER_REASONS = frozenset({"BOUNDED_TRADER_POSTFLIGHT_TRANSPORT_INVALID",
    "BOUNDED_TRADER_POSTFLIGHT_VALIDATOR_UNAVAILABLE", "BOUNDED_TRADER_POSTFLIGHT_AGGREGATE_INVALID",
    "BOUNDED_TRADER_POSTFLIGHT_CASE_BLOCKED"})


def _universal_gap(receipt, row, checks):
    return (set(checks) in (INTEGRAL_CHECKS, CURRENT_INTEGRAL_CHECKS)
            and all(checks[key] is True for key in checks)
            and receipt.get("state") == "VALIDADO_RUNTIME"
            and row.get("scope") == "DEPLOY_V2_POSTFLIGHT"
            and row.get("bounded_postflight_state") == "VALIDADO_RUNTIME"
            and row.get("trader_sql_reconciliation_state") == "NO_VERIFICADO"
            and ((row.get("state") == "NO_VERIFICADO" and row.get("reason") == UNIVERSAL_SQL_GAP)
                 or (row.get("state") == "BLOQUEADO" and row.get("reason") == BOUNDED_TRADER_RED)))


def _bounded_red_reason(receipt, row):
    """Validate only the host's public bounded RED summary, never raw cases."""
    if row.get("reason") != BOUNDED_TRADER_RED:
        return None
    # Reuse the same pure structural validator and fixed case set as the host
    # consumer; old receipts do not even need this optional import.
    from scripts import porota_actions_host as host
    bounded = row.get("trader_bounded_postflight")
    fields = {"schema", "scope", "state", "reason", "transport_state", "verified_sessions",
              "case_count", "aggregate", "global_snapshot", "source_scope_complete", "admission_authority",
              *host._BOUNDED_UNKNOWN_FIELDS}
    if (row.get("state") != "BLOQUEADO" or row.get("scope") != "DEPLOY_V2_POSTFLIGHT"
            or row.get("trader_sql_reconciliation_state") != "NO_VERIFICADO"
            or type(bounded) is not dict or set(bounded) != fields
            or bounded["schema"] != "rc6.trader-bounded-postflight-host-audit.v1"
            or bounded["scope"] != host._BOUNDED_CASE_SCOPE or bounded["state"] != "BLOQUEADO"
            or type(bounded["reason"]) is not str or bounded["reason"] not in BOUNDED_TRADER_REASONS
            or any(bounded[key] is not False for key in ("global_snapshot", "source_scope_complete", "admission_authority"))
            or any(bounded[key] != "NO_VERIFICADO" for key in host._BOUNDED_UNKNOWN_FIELDS)):
        rca._reject()
    reason, sessions, count = bounded["reason"], bounded["verified_sessions"], bounded["case_count"]
    if reason in ("BOUNDED_TRADER_POSTFLIGHT_TRANSPORT_INVALID", "BOUNDED_TRADER_POSTFLIGHT_VALIDATOR_UNAVAILABLE"):
        if (sessions is not None or count is not None or bounded["aggregate"] is not None
                or bounded["transport_state"] != "NO_VERIFICADO"):
            rca._reject()
    else:
        if (type(sessions) is not int or not 0 <= sessions < len(host._BOUNDED_CASE_COUNTS)
                or type(count) is not int or count != host._BOUNDED_CASE_COUNTS[sessions]
                or bounded["transport_state"] != ("OBSERVED" if count == host._BOUNDED_CASE_COUNTS[-1] else "NO_VERIFICADO")):
            rca._reject()
        aggregate = bounded["aggregate"]
        if reason == "BOUNDED_TRADER_POSTFLIGHT_AGGREGATE_INVALID":
            if aggregate is not None:
                rca._reject()
        else:
            try:
                ids, _ = host._bounded_case_contract()
                valid = host._bounded_aggregate_valid(aggregate, ids, receipt, count)
            except (ValueError, TypeError, KeyError, ImportError, RecursionError):
                rca._reject()
            if (not valid or aggregate["state"] != "BLOQUEADO"
                    or type(receipt.get("real_orders_sent")) is not int or receipt["real_orders_sent"] != 0):
                rca._reject()
    return reason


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


def decode_receipt(receipt_bytes: bytes) -> dict:
    """Bounded strict decoder, shared by the adapter and workflow scope view."""
    if not isinstance(receipt_bytes, bytes) or not 0 < len(receipt_bytes) <= MAX_RECEIPT_BYTES:
        rca._reject()
    try:
        receipt = json.loads(receipt_bytes, object_pairs_hook=_object,
                             parse_constant=lambda _: rca._reject(), parse_float=_finite)
    except (ValueError, UnicodeError, RecursionError):
        rca._reject()
    if not isinstance(receipt, dict) or receipt.get("schema") not in (DEPLOY, CODE_TESTS):
        rca._reject()
    return receipt


def integral_audit(receipt: dict) -> tuple[str, tuple[str, ...]]:
    """Only a bounded scope/state and allowlisted false predicates, never causes."""
    phases = receipt.get("deployment_phases", {})
    if not isinstance(phases, dict):
        rca._reject()
    if "integral_audit" not in phases:
        return "NOT_OBSERVED", ()
    row = phases["integral_audit"]
    if not isinstance(row, dict):
        rca._reject()
    state = row.get("state")
    if state not in ("BLOQUEADO", "VALIDADO_RUNTIME", "NO_VERIFICADO"):
        rca._reject()
    checks = row.get("checks", {})
    if not isinstance(checks, dict) or any(
            type(checks[k]) is not bool for k in checks if k in CURRENT_INTEGRAL_CHECKS):
        rca._reject()
    failed = tuple(sorted(k for k in CURRENT_INTEGRAL_CHECKS if checks.get(k) is False))
    # The older six-predicate success is historical evidence only. Current
    # full technical checks are not universal SQL reconciliation, and a valid
    # independent bounded RED may coexist with every technical check True.
    full = set(checks) in (INTEGRAL_CHECKS, CURRENT_INTEGRAL_CHECKS) and all(checks.values())
    _bounded_red_reason(receipt, row)
    if state == "VALIDADO_RUNTIME":
        if (not full or set(checks) != INTEGRAL_CHECKS or receipt.get("state") != "VALIDADO_RUNTIME"
                or "trader_bounded_postflight" in row):
            rca._reject()
    elif full and not _universal_gap(receipt, row, checks):
        rca._reject()
    if row.get("reason") == UNIVERSAL_SQL_GAP and not _universal_gap(receipt, row, checks):
        rca._reject()
    return state, failed


DIAGNOSTIC_SCAN_SCHEMA = "rc6.ci.red-diagnostic-scan.v1"
FAILED_BASE_LIMIT = 32
SCAN_FIELDS = frozenset({"schema", "status", "complete", "shard_count", "attempted_shards", "subsets"})
SUBSET_FIELDS = frozenset({"index", "scope", "status"})
RED_FIELDS = frozenset({"reason", "completed_failed_subset", "failed_test_bases",
                        "failed_test_bases_truncated", "test_failure_details"})


def _diagnostic_scan(scan: object) -> tuple[list[dict], dict]:
    if (not isinstance(scan, dict) or set(scan) != SCAN_FIELDS
            or scan["schema"] != DIAGNOSTIC_SCAN_SCHEMA or scan["status"] != "RED"
            or type(scan["complete"]) is not bool):
        rca._reject()
    complete = scan["complete"]
    shard_count, attempted = scan["shard_count"], scan["attempted_shards"]
    subsets = scan["subsets"]
    if (type(shard_count) is not int or not 1 <= shard_count <= 64
            or type(attempted) is not int or not 1 <= attempted <= shard_count
            or not isinstance(subsets, list) or not 1 <= len(subsets) <= 2 * shard_count):
        rca._reject()
    seen = set()
    events = []
    red_subsets = truncated = bases_reported = missing_detail = 0
    for row in subsets:
        if not isinstance(row, dict) or not SUBSET_FIELDS <= row.keys():
            rca._reject()
        index, scope = row["index"], row["scope"]
        if (type(index) is not int or not 0 <= index < shard_count
                or scope not in rca.PYTEST_SUBSET_SCOPES or (index, scope) in seen):
            rca._reject()
        seen.add((index, scope))
        if row["status"] == "PASS":
            if set(row) != SUBSET_FIELDS:
                rca._reject()
            continue
        if row["status"] != "RED" or set(row) != SUBSET_FIELDS | RED_FIELDS:
            rca._reject()
        red_subsets += 1
        done, was_truncated = row["completed_failed_subset"], row["failed_test_bases_truncated"]
        if type(done) is not bool or type(was_truncated) is not bool:
            rca._reject()
        if (complete and not done) or (done and row["reason"] != "SHARD_PYTEST_NONZERO"):
            rca._reject()
        info = {"scan_complete": complete, "subset_index": index, "subset_scope": scope,
                "completed_failed_subset": done, "failed_test_bases_truncated": was_truncated}
        bases, details = row["failed_test_bases"], row["test_failure_details"]
        if (not isinstance(bases, list) or len(bases) > FAILED_BASE_LIMIT
                or not isinstance(details, list) or len(details) > FAILED_BASE_LIMIT):
            rca._reject()
        checked_bases = [rca._pytest_base(base) for base in bases]
        if len(set(checked_bases)) != len(checked_bases):
            rca._reject()
        by_base = {}
        for detail in details:
            if (not isinstance(detail, dict) or not {"test_base", "phase", "exception_type"} <= detail.keys()
                    or set(detail) - rca.PYTEST_DETAIL_FIELDS):
                rca._reject()
            base = rca._pytest_base(detail["test_base"])
            if base not in checked_bases or base in by_base:
                rca._reject()
            # Validate the boundary even for an incomplete subset; do not
            # retain its test evidence unless the producer completed custody.
            by_base[base] = rca._pytest_failure({**info, "completed_failed_subset": True, **detail})
        if not done:
            events.append(rca._pytest_failure(info))
            continue
        if was_truncated:
            truncated += 1
        for base in checked_bases:
            bases_reported += 1
            if base in by_base:
                events.append(by_base[base])
            else:
                missing_detail += 1
                events.append(rca._pytest_failure({**info, "test_base": base}))
        if not checked_bases or was_truncated:
            # A subset may be fully executed but its public diagnostic list
            # bounded/truncated or unavailable. Preserve this explicit gap.
            events.append(rca._pytest_failure(info))
    indices = {index for index, _ in seen}
    scopes = {scope for _, scope in seen}
    if (len(indices) != attempted or (complete and attempted != shard_count)
            or ("ALL" in scopes and len(scopes) != 1) or red_subsets == 0):
        rca._reject()
    return events, {"state": "COMPLETE" if complete else "PARTIAL", "attempted_shards": attempted,
                    "shard_count": shard_count, "observed_subsets": len(subsets),
                    "failed_subsets": red_subsets, "reported_test_bases": bases_reported,
                    "test_bases_without_details": missing_detail, "truncated_subsets": truncated}


def predeploy_diagnostic(receipt: dict) -> tuple[list[dict], dict]:
    """An invalid/absent scan leaves the enclosing FAIL/UNKNOWN intact."""
    if "diagnostic_scan" not in receipt:
        return [], {"state": "ABSENT"}
    if receipt.get("status") != "FAIL":
        return [], {"state": "REJECTED"}
    try:
        return _diagnostic_scan(receipt["diagnostic_scan"])
    except (rca.UnsafeRCAInput, TypeError, ValueError, RecursionError):
        return [], {"state": "REJECTED"}


def _startup_timeout_component(receipt):
    """Distinguish the exact observed signer wait from an unspecified timeout.

    The controller's last classification is a symptom, not proof of market
    phase, channel failure, or causal precedence over other pending checks.
    Never copy PIDs, digests, raw reasons or other controller data to RCA.
    """
    controller = receipt.get("controller")
    if (receipt.get("market_provider") != "IOL_REST"
            or receipt.get("fixed_income_sale_requested") is not True
            or receipt.get("transition_started") is not True
            or type(controller) is not dict
            or set(controller) != {"status", "reason", "fixed_income_sale"}
            or controller["status"] != "PENDING"
            or controller["reason"] != "FI_PAPER_SALE_ACTIVATION_PENDING"):
        return "runtime_startup"
    sale = controller["fixed_income_sale"]
    if (type(sale) is not dict
            or set(sale) != {"state", "model", "variants", "release_sha256", "policy_sha256",
                             "signer_key_sha256", "signer_pid"}
            or sale["state"] != "SIGNER_PENDING"
            or sale["model"] not in ("VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS", "RELEASE_REVIEWED_IOL_REST_VN")
            or sale["signer_pid"] is not None or sale["signer_key_sha256"] is not None):
        return "runtime_startup"
    variants = sale["variants"]
    if variants is not None and (type(variants) is not int or variants < 0):
        return "runtime_startup"
    for key in ("release_sha256", "policy_sha256"):
        digest = sale[key]
        if (type(digest) is not str or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)):
            return "runtime_startup"
    return "fixed_income_sale_signer_pending"


def normalize(receipt_bytes: bytes, metadata: object, *, expected_schema: str | None = None) -> dict:
    """Purely parse one exact receipt. Reject malformed or mismatched evidence."""
    if not isinstance(metadata, dict) or set(metadata) != META_FIELDS:
        rca._reject()
    receipt = decode_receipt(receipt_bytes)
    if expected_schema is not None and receipt["schema"] != expected_schema:
        rca._reject()
    digest = hashlib.sha256(receipt_bytes).hexdigest()
    if digest != rca._hex(metadata["evidence_sha256"], 64):
        rca._reject()
    schema = receipt["schema"]
    provenance = rca._receipt_provenance({"schema": schema, **{
        key: metadata[key] for key in ("run_attempt", "job_id", "source_tree", "image_id")}})
    run_id = rca._positive(metadata["run_id"])
    sha = rca._hex(metadata["source_sha"], 40)
    when, _ = rca._utc(metadata["timestamp_utc"])
    if any(receipt.get(key) != metadata[key] for key in ("source_sha", "source_tree", "image_id")):
        rca._reject()

    def event(component, phase, state, code="UNKNOWN", contract=None, pytest_failure=None):
        result = {"component": component, "error_code": code,
                  "contract_version": contract or schema, "failure_phase": phase,
                  "process_state": state, "family": "UNSPECIFIED", "schema_identity": schema,
                  "run_id": run_id, "source_sha": sha, "timestamp_utc": when,
                  "evidence_sha256": digest, "receipt_provenance": provenance}
        if pytest_failure is not None:
            result["pytest_failure"] = pytest_failure
            if "test_base" in pytest_failure:
                result["test_nodeid"] = pytest_failure["test_base"]
        rca._event(result)
        return result

    events = []
    if schema == CODE_TESTS:
        status = receipt.get("status")
        if status not in ("PASS", "FAIL") or (status == "PASS" and "diagnostic_scan" in receipt):
            rca._reject()
        if status == "FAIL":
            phase = receipt.get("runner_phase")
            # Test names/exception classes/locations alone aren't typed causes.
            # Never emit raw names, paths, assertions or exception text.
            runner_phase = phase if isinstance(phase, str) and phase in RUNNER_PHASES else "PYTEST_FAILURE"
            failures, _ = predeploy_diagnostic(receipt)
            if failures:
                events.extend(event("predeploy_code_tests", runner_phase, "FAIL", pytest_failure=failure)
                              for failure in failures)
            else:
                events.append(event("predeploy_code_tests", runner_phase, "FAIL"))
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
                if component == "runtime_startup":
                    component = _startup_timeout_component(receipt)
                if component:
                    events.append(event(component, phase, state, code))
            relay = receipt.get("release_evidence")
            deploy_phases = receipt.get("deployment_phases")
            if (state == "BLOQUEADO" and phase == "COMPLETE"
                    and receipt.get("transport_failure") == "RELEASE_EVIDENCE_REFRESH_INCOMPLETE"
                    and type(receipt.get("real_orders_sent")) is int and receipt["real_orders_sent"] == 0
                    and type(deploy_phases) is dict
                    and isinstance(deploy_phases.get("physical_installation"), dict)
                    and deploy_phases["physical_installation"].get("state") == "DESPLEGADO"
                    and isinstance(deploy_phases.get("initial_health"), dict)
                    and deploy_phases["initial_health"].get("state") == "VALIDADO_RUNTIME"
                    and type(relay) is dict and set(relay) == {"state", "source", "role", "exit_code", "reason"}
                    and relay["state"] == "NO_VERIFICADO" and relay["source"] == "RC6_RELEASE_EVIDENCE"
                    and relay["role"] == "release_evidence" and type(relay["exit_code"]) is int
                    and relay["exit_code"] == 1 and type(relay["reason"]) is str
                    and relay["reason"] in FCI_RELEASE_FAILURE_SIGNATURES):
                # Known boundary symptom, not an independently confirmed RCA.
                events.append(event("fci_release_source", "FCI_RELEASE_SOURCE_REFRESH", state, relay["reason"]))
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
        integral_state, failed = integral_audit(receipt)
        # Physical success and integral success are independent. A blocked
        # audit of a physically installed release must never disappear into
        # an empty RCA report. A host failure propagated into the final audit
        # without independent failed checks is already represented above.
        audit = receipt.get("deployment_phases", {}).get("integral_audit", {})
        bounded_red = _bounded_red_reason(receipt, audit)
        if integral_state == "BLOQUEADO":
            for check in failed:
                events.append(event("integral_" + check, "INTEGRAL_POSTFLIGHT", "BLOQUEADO"))
            if bounded_red:
                events.append(event("integral_trader_bounded_postflight", "INTEGRAL_POSTFLIGHT", "BLOQUEADO", bounded_red))
            elif not failed and state in ("VALIDADO_RUNTIME", "DESPLEGADO"):
                events.append(event("deploy_integral_audit", "INTEGRAL_POSTFLIGHT", "BLOQUEADO"))
        if _universal_gap(receipt, audit, audit.get("checks", {})):
            events.append(event("integral_trader_sql_reconciliation", "INTEGRAL_POSTFLIGHT", "NO_VERIFICADO", UNIVERSAL_SQL_GAP))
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
