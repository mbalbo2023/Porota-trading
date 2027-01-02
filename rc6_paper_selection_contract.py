"""PAPER-owned observation selection publication, not admission or execution.

This adapter receives the current in-memory calculation from the operational
worker. It never promotes a historical publication or a persisted plan
and never calls a provider or broker.
"""
import re
import sqlite3
from contextlib import closing

from rc6_workspace_identity_contract import artifact_root_for_path
from rc6_dynamic_universe.common import digest, stamp

DIRECTORY = "paper-operational-selection"
FILE = "operational-selection.json.gz"
SCHEMA = "rc6.paper-operational-selection.v1"
REPORT_SCHEMA = "rc6.paper-operational-selection.report.v1"
PUBLISHER = "PAPER_OPERATIONAL_SELECTOR"
READY = "PAPER_SELECTION_OBSERVED"
CAPACITY_READY = "PAPER_OPERATIONAL_CAPACITY"
AUTHORITY = "OBSERVATION_PRIORITY_ONLY"
PAYLOAD_LIMIT = 4 * 1024**2


def root(database):
    path = artifact_root_for_path(database) / DIRECTORY
    if any(member.is_symlink() for member in (path, *path.parents)):
        raise ValueError("PAPER_SELECTION_ROOT_ALIAS")
    return path


def ledger_source_identity(database):
    """Canonical current PAPER identity, read-only with bounded lock wait."""
    from rc6_workspace_identity_contract import checked_path, identity_from_connection, exact_paper_ledger_zero
    path = checked_path(database)
    before = path.stat()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.005)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if not exact_paper_ledger_zero(db):
            raise ValueError("PAPER_SELECTION_LEDGER_SAFETY_INVALID")
        dataset = identity_from_connection(db)["dataset_id"]
    after = checked_path(path).stat()
    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        raise ValueError("PAPER_SELECTION_LEDGER_REPLACED")
    return digest({"dataset": dataset, "path": str(path), "inode": after.st_ino, "device": after.st_dev})


def _hex(value, size=64):
    return isinstance(value, str) and re.fullmatch(f"[a-f0-9]{{{size}}}", value) is not None


def _safe(report):
    return (report.get("source_database_effect") == "READ_ONLY"
            and report.get("factual_execution") == "NOT_CALLED"
            and report.get("production_limits_modified") is False
            and report.get("real_routes") == "NOT_CALLED"
            and type(report.get("real_orders_sent")) is int and report["real_orders_sent"] == 0
            and type(report.get("provider_requests")) is int and report["provider_requests"] == 0)


def publication_safety(report):
    """Shared publisher/reader authority for observation only, never entry."""
    return (_safe(report) and report.get("schema") == REPORT_SCHEMA
            and report.get("mode") == "PRODUCTION_PAPER"
            and report.get("selection_authority") == AUTHORITY
            and report.get("entry_authority") is False)


def _keys(values):
    if not isinstance(values, list):
        raise ValueError("PAPER_SELECTION_KEYS_INVALID")
    keys = []
    for row in values:
        if not (isinstance(row, (tuple, list)) and len(row) == 5
                and all(isinstance(part, str) and bool(part) for part in row)):
            raise ValueError("PAPER_SELECTION_KEYS_INVALID")
        keys.append(tuple(row))
    if len(keys) != len(set(keys)):
        raise ValueError("PAPER_SELECTION_KEYS_INVALID")
    return set(keys)


def operational_report(computed):
    """Bind the transient mathematical plan to its actual PAPER producer."""
    if (not isinstance(computed, dict) or computed.get("mode") != "OBSERVE_ONLY"
            or not _safe(computed) or computed.get("entry_authority", False) is not False
            or not _hex(computed.get("source_identity")) or not _hex(computed.get("runtime_configuration"))
            or computed.get("phase") not in {"OPEN", "PREOPEN", "CLOSED"}):
        raise ValueError("PAPER_SELECTION_CORE_SAFETY_INVALID")
    stamp(computed["as_of"])
    status = computed.get("status")
    if status not in {"OBSERVATION_PLAN_READY", "PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION"}:
        raise ValueError("PAPER_SELECTION_CORE_STATE_INVALID")
    out = {**computed, "schema": REPORT_SCHEMA, "mode": "PRODUCTION_PAPER",
           "status": READY if status == "OBSERVATION_PLAN_READY" else status,
           "selection_authority": AUTHORITY, "entry_authority": False}
    plans = computed.get("engines")
    if not isinstance(plans, dict) or (status == "OBSERVATION_PLAN_READY"
            and set(plans) != {"EQUITY_SPOT", "SCALPING"}):
        raise ValueError("PAPER_SELECTION_ENGINE_SET_INVALID")
    if status != "OBSERVATION_PLAN_READY" and plans:
        raise ValueError("PAPER_SELECTION_UNAVAILABLE_HAS_PLAN")
    out["engines"] = {}
    for name, plan in plans.items():
        selected = _keys(plan["selected"])
        opened = _keys(plan.get("opened_priority", []))
        rows = plan["telemetry"]
        if not isinstance(rows, list) or any(not isinstance(row, dict)
                or row.get("entry_authority") is not False for row in rows):
            raise ValueError("PAPER_SELECTION_TELEMETRY_AUTHORITY_INVALID")
        if _keys([row.get("identity") for row in rows]) != selected | opened:
            raise ValueError("PAPER_SELECTION_TELEMETRY_INVALID")
        cap = dict(plan["capacity"])
        if (cap.get("status") not in {CAPACITY_READY, "NO_VERIFICADO"}
                or cap.get("mode") != "PRODUCTION_PAPER"):
            raise ValueError("PAPER_SELECTION_CAPACITY_NATIVE_REQUIRED")
        out["engines"][name] = {**plan, "capacity": cap}
    if "capacity_open_status" in out and out["capacity_open_status"] not in {CAPACITY_READY, "NO_VERIFICADO"}:
        raise ValueError("PAPER_SELECTION_CAPACITY_NATIVE_REQUIRED")

    return out


def envelope(report, receipt, *, source_sha, source_tree):
    if (not _hex(source_sha, 40) or not _hex(source_tree, 40)
            or not publication_safety(report)):
        raise ValueError("PAPER_SELECTION_PUBLICATION_INVALID")
    return {"schema": SCHEMA, "publisher": PUBLISHER, "report": report,
            "sha256": digest(report), "source_sha": source_sha, "source_tree": source_tree,
            "retained_receipt": receipt}


def failure(as_of, *, source_sha, source_tree, last_success_at=None):
    if not _hex(source_sha, 40) or not _hex(source_tree, 40):
        raise ValueError("PAPER_SELECTION_RELEASE_INVALID")
    at = stamp(as_of)
    if last_success_at is not None and stamp(last_success_at) > at:
        raise ValueError("PAPER_SELECTION_FUTURE_CLOCK")
    result = {"schema": SCHEMA, "publisher": PUBLISHER, "source_sha": source_sha,
              "source_tree": source_tree, "status": "FAIL_CLOSED", "as_of": at.isoformat(),
              "last_success_at": last_success_at, "factual_execution": "NOT_CALLED",
              "source_database_effect": "READ_ONLY", "entry_authority": False,
              "selection_authority": AUTHORITY, "real_orders_sent": 0,
              "provider_requests": 0, "real_routes": "NOT_CALLED"}
    return {**result, "failure_digest": digest(result)}
