"""Post-close read-only publication of immutable RC6 decision evidence.

This module reads the PAPER database, verifies stored snapshot hashes and
publishes dashboard evidence with bounded postclose learning reports. It never
calls IOL/PPI, writes decisions, changes profiles or sends orders.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from typing import Any

from cg_paper_workspace import artifact_root, database_path, identity_from_connection
from rc6_counterfactual_close import materialize, scheduled_due, source_reader, _error as learning_error
from rc6_audit_evidence.sqlite_scratch import SnapshotError
from rc6_postclose_source_contract import (ART, PENDING as EOD_PENDING,
                                          observe_close_source, postclose_eod_receipt, same_close_source,
                                          verified_current_source)
from rc6_postclose_review import paper_safety_findings, verified_snapshot_paper_safety
from rc6_performance.common import number, stamp

DEFAULT_ROOT = Path(os.getenv("RC6_DECISION_EVIDENCE_ROOT", "data/paper_v17/reports"))
OUTPUT_NAME = "decision_evidence_latest.json"
MAX_ROWS = 500
LEARNING_RECEIPT_MAX_BYTES = 16 * 1024
LEARNING_PRODUCERS = ("counterfactual_closure", "monthly_performance", "paper_retrospective", "scalping")
POSTCLOSE_SNAPSHOT = Path(os.getenv(
    "RC6_SNAPSHOT_OUTPUT", "data/paper_v17/snapshots/latest.json"))


def output_path(root: Path | str | None = None) -> Path:
    return (Path(root) if root is not None else DEFAULT_ROOT) / OUTPUT_NAME


def _canonical_hash(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


def _safe_json(value: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _sources(payload: dict[str, Any]) -> dict[str, Any]:
    detail = payload.get("inputs_used") if isinstance(payload.get("inputs_used"), dict) else {}
    sources = detail.get("sources") if isinstance(detail.get("sources"), dict) else {}
    iol = detail.get("iol") if isinstance(detail.get("iol"), dict) else {}
    if iol:
        sources = {**sources, "IOL": iol}
    return sources


def build(*, db_path: Path | str | None = None, limit: int = MAX_ROWS, as_of: datetime | None = None) -> dict[str, Any]:
    cutoff = as_of or datetime.now(timezone.utc)
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise SnapshotError("DECISION_TIMEZONE_MISSING")
    limit = max(1, min(int(limit), MAX_ROWS))
    rows = []
    database = database_path()
    if db_path is not None and Path(db_path).absolute() != database:
        raise SnapshotError("PAPER_SOURCE_DATABASE_UNVERIFIED")
    with source_reader(database) as conn:
        conn.execute("BEGIN")
        identity_from_connection(conn)
        sql = """SELECT e.decision_key,e.captured_at,e.payload_sha256,e.payload_json,
                         p.status AS paper_status,p.net_pnl,p.closed_at
                  FROM decision_evidence_snapshots e
                  LEFT JOIN paper_positions p
                    ON p.paper_id=CASE WHEN json_valid(e.payload_json)
                       THEN json_extract(e.payload_json,'$.decision.paper_id') END
                  ORDER BY e.captured_at DESC LIMIT ?"""
        for row in conn.execute(sql, (limit,)):
            payload = _safe_json(row["payload_json"])
            from rc6_counterfactual_close import _classify, _validate_decision
            kind, issue = _classify(payload, row)
            if kind == "DECISION" and not issue:
                if stamp(row["captured_at"]) > cutoff:
                    issue = "DECISION_CLOCK_AFTER_REPORT_CUT"
                else:
                    _, issue = _validate_decision(payload, row, cutoff)
            valid = kind == "DECISION" and not issue
            decision = payload.get("decision") if isinstance(payload.get("decision"), dict) else {}
            quote = payload.get("quote_used") if isinstance(payload.get("quote_used"), dict) else {}
            identity = {key: quote.get(key) for key in ("asset_class", "market", "currency", "settlement")
                        if valid and quote.get("symbol") and quote.get("symbol") == decision.get("symbol")}
            outcome = "NO_VERIFICADO"
            if valid:
                outcome = row["paper_status"] or "PENDING"
                if outcome == "CLOSED":
                    # The current ledger may already include a later closure.
                    # Never claim its result was known at this report cutoff.
                    try:
                        closed_at = stamp(row["closed_at"])
                        if closed_at < stamp(row["captured_at"]):
                            outcome = "NO_VERIFICADO"
                        elif closed_at > cutoff:
                            outcome = "PENDING"
                        else:
                            number(row["net_pnl"])
                            outcome = "CLOSED:" + str(row["net_pnl"])
                    except (TypeError, ValueError, OverflowError):
                        outcome = "NO_VERIFICADO"
            rows.append({
                "decision_key": row["decision_key"], "symbol": decision.get("symbol"), **identity,
                "evidence_at": row["captured_at"],
                "state": "VERIFIED" if valid else "INSUFFICIENT_EVIDENCE",
                "factual_decision": decision.get("final_result") if valid else None,
                "reason": decision.get("reason") if valid else issue,
                "sources": _sources(payload) if valid else {},
                "outcome": outcome,
            })
    counts = {key: sum(item["state"] == key for item in rows)
              for key in ("VERIFIED", "PENDING", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE")}
    return {
        "schema_version": 1, "generated_at": cutoff.isoformat(),
        "source": "decision_evidence_snapshots/read-only",
        "decisions": rows, "counts": counts,
        "aggregate": {"decisions_total": len(rows), "source_sample_limit": limit,
                      "profiles_mode": "POSTCLOSE_COUNTERFACTUAL_ONLY"},
        "projection_status": "VERIFIED_PRIVATE_SOURCE", "source_read_method": "INDEXED_READ_ONLY",
        "read_only": True, "real_orders_authorized": False,
    }


def write(payload: dict[str, Any], *, root: Path | str | None = None) -> Path:
    target = output_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=target.parent, prefix=".decision-evidence-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException as exc:
        # Only remove this invocation's private staging file. Never sweep
        # another publisher's files or touch the last complete report.
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                exc.add_note("DECISION_EVIDENCE_TEMP_CLEANUP_FAILED")
        raise
    return target


def _close_scalping(*, materialize, reserve, **source):
    """Bound postclose publication separately and resume a durable cursor once."""
    try:
        return materialize(**source, budget_seconds=45, publication_reserve_seconds=reserve)
    except ValueError as exc:
        if str(exc) != "SCALPING_RETROSPECTIVE_TIME_BUDGET":
            raise
    # A completed census may still need the report or atomic compaction.
    # Keep the original cutoff. The writer rechecks the dataset, roster and
    # PAPER guard. A second failure is reported and still stops the job.
    receipt = materialize(**source, budget_seconds=20, publication_reserve_seconds=reserve)
    return {**receipt, "resumed_after_timeout": True}


def publish(**kwargs) -> dict[str, Any]:
    root = kwargs.pop("root", None)
    postclose = bool(kwargs.pop("postclose", False))
    source_at = kwargs.pop("source_at", None)
    scheduled = bool(kwargs.pop("scheduled", False))
    snapshot_path = Path(kwargs.pop("snapshot_path", POSTCLOSE_SNAPSHOT))
    if postclose:
        # Resolve the actual native observation cut first. Every factual
        # report and retrospective below must use that same knowledge clock;
        # an explicit historical cut must never be upgraded to wall time.
        requested_cut = kwargs.get("as_of")
        if source_at is not None and requested_cut is not None and source_at != requested_cut:
            raise SnapshotError("POSTCLOSE_REPORT_CUTOFF_MISMATCH")
        explicit_cut = source_at if source_at is not None else requested_cut
        at = explicit_cut if explicit_cut is not None else datetime.now(timezone.utc)
        if at.tzinfo is None or at.utcoffset() is None:
            raise SnapshotError("DECISION_TIMEZONE_MISSING")
        at, source = observe_close_source(
            at, lambda cut: postclose_eod_receipt(cut, db_path=kwargs.get("db_path")),
            None if explicit_cut is not None else lambda: datetime.now(timezone.utc))
        kwargs["as_of"] = at
    try:
        payload = build(**kwargs)
    except (OSError, ValueError, sqlite3.Error) as exc:
        if not postclose:
            raise
        # External/source unavailable is a reporting AMBER, never an excuse
        # to call the report VERIFIED or stop healthy PAPER runtime.
        payload = {
            "schema_version": 1,
            "generated_at": at.isoformat(),
            "source": "decision_evidence_snapshots/read-only",
            "decisions": [], "counts": {},
            "aggregate": {"decisions_total": 0,
                          "profiles_mode": "POSTCLOSE_COUNTERFACTUAL_ONLY"},
            "projection_status": "NO_VERIFICADO",
            "projection_reason": "PAPER_PRIVATE_SOURCE_UNAVAILABLE",
            "source_error_code": (str(exc) if isinstance(exc, SnapshotError)
                                  and re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", str(exc)) else
                                  getattr(exc, "sqlite_errorname", None) or type(exc).__name__.upper()),
            "read_only": True, "real_orders_authorized": False,
        }
    if postclose:
        # A newly arrived receipt cannot retroactively certify an earlier
        # provisional snapshot: all three reports must agree on the session.
        snapshot_ready = False
        snapshot_paper_red = False
        unsafe_findings = []
        try:
            if snapshot_path.is_symlink() or not snapshot_path.is_file():
                raise ValueError("POSTCLOSE_SNAPSHOT_UNVERIFIED")
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            if isinstance(snapshot, dict) and snapshot.get("phase") == "postclose":
                unsafe_findings = paper_safety_findings(snapshot)
                snapshot_paper_red = not verified_snapshot_paper_safety(snapshot)
            seen = datetime.fromisoformat(str(snapshot.get("generated_at")).replace("Z", "+00:00"))
            snapshot_ready = (
                snapshot.get("phase") == "postclose" and
                snapshot.get("status") == "VERIFIED" and
                verified_snapshot_paper_safety(snapshot) and
                isinstance(snapshot.get("postclose_eod_source"), dict) and
                same_close_source(snapshot["postclose_eod_source"], source) and
                seen.tzinfo is not None and seen.utcoffset() is not None and
                seen.astimezone(ART).date() == at.astimezone(ART).date() and
                seen <= at and
                verified_current_source(snapshot["postclose_eod_source"], seen))
        except (OSError, ValueError, TypeError, AttributeError):
            snapshot_ready = False
        payload["postclose_eod_source"] = source
        if snapshot_paper_red:
            payload["postclose_report_status"] = "INSUFFICIENT_EVIDENCE"
            payload["postclose_report_reason"] = "PAPER_SAFETY_CONTRADICTION"
            payload["postclose_paper_safety_findings"] = unsafe_findings
        elif (snapshot_ready and payload["projection_status"] == "VERIFIED_PRIVATE_SOURCE"
              and verified_current_source(source, at)):
            payload["postclose_report_status"] = "VERIFIED"
            payload["postclose_report_reason"] = "POSTCLOSE_PRIVATE_SNAPSHOT_AND_EOD_VERIFIED"
        else:
            payload["postclose_report_status"] = EOD_PENDING
            payload["postclose_report_reason"] = "POSTCLOSE_EOD_OR_SNAPSHOT_PENDING"
        try:
            closure = materialize(at=at, db_path=kwargs.get("db_path"), root=root,
                                  snapshot_red=snapshot_paper_red, scheduled=scheduled)
            payload["counterfactual_closure"] = {
                key: closure[key] for key in ("session", "revision", "inspected", "decisions", "auxiliary",
                                               "completed_at", "manifest", "rules", "release_sha")}
            payload["counterfactual_closure"].update(state="COMPLETE", previous_session=closure.get("previous_session"),
                                                    reconciliation_error=closure.get("reconciliation_error"))
            if scheduled:
                payload["counterfactual_closure"]["daily_admission"] = closure["daily_admission"]
                if closure["daily_admission"] == "PARTIAL_RETRY_DUE":
                    payload["counterfactual_closure"]["state"] = "BLOCKED"
        except (OSError, ValueError, sqlite3.Error) as exc:
            payload["counterfactual_closure"] = {"state": "BLOCKED", "reason": learning_error(exc)}
        try:
            from rc6_monthly_learning import materialize as materialize_monthly
            payload["monthly_performance"] = materialize_monthly(
                at=at, db_path=kwargs.get("db_path"), root=root, snapshot_red=snapshot_paper_red)
        except (OSError, ValueError, sqlite3.Error) as exc:
            payload["monthly_performance"] = {"state": "BLOCKED", "reason": learning_error(exc)}
        # Reuse the normal postclose producer and its exact cutoff. Installation
        # refresh is not a substitute for publishing each subsequent rueda.
        # The producers own native PAPER guards, bounded reads and atomic files.
        if snapshot_paper_red:
            for key in ("paper_retrospective", "scalping"):
                payload[key] = {"state": "BLOCKED", "reason": "POSTCLOSE_SNAPSHOT_PAPER_RED"}
        else:
            from rc6_paper_retrospective import materialize as paper_retrospective
            from rc6_scalping_retrospective import MAX_PUBLICATION_RESERVE, materialize_until_complete
            for key, producer, options in (
                    ("paper_retrospective", paper_retrospective, {}),
                    ("scalping", _close_scalping, {"materialize": materialize_until_complete,
                                                    "reserve": MAX_PUBLICATION_RESERVE})):
                try:
                    published = producer(at=at, db_path=kwargs.get("db_path"), root=root, **options)
                    summary = {name: published[name] for name in
                               ("state", "path", "sha256", "bytes", "reason", "counts", "coverage", "issues",
                                "resumed_after_timeout")
                               if name in published}
                    if len(json.dumps(summary, allow_nan=False).encode()) > LEARNING_RECEIPT_MAX_BYTES:
                        raise ValueError("POSTCLOSE_LEARNING_RECEIPT_BYTE_BUDGET")
                    payload[key] = summary
                except (OSError, ValueError, sqlite3.Error) as exc:
                    payload[key] = {"state": "BLOCKED", "reason": learning_error(exc)}
        states = [(payload.get(key) or {}).get("state") for key in LEARNING_PRODUCERS]
        payload["learning_production_state"] = ("BLOCKED" if "BLOCKED" in states else
            "COMPLETE" if all(state in {"COMPLETE", "OBSERVED", "NOT_APPLICABLE"} for state in states) else "PARTIAL")
    write(payload, root=root)
    return payload


def main() -> int:
    # Check before reading evidence/building reports. Do not let an ad hoc
    # restart, late dispatch or no-wheel day produce a second learning owner.
    if not scheduled_due(datetime.now(timezone.utc)):
        print(json.dumps({"status": "POSTCLOSE_SCHEDULE_NOT_DUE", "read_only": True}, sort_keys=True))
        return 2
    result = publish(postclose=True, scheduled=True)
    status = result.get("postclose_report_status", "OK")
    print(json.dumps({"status": status,
                      "decisions": len(result["decisions"]), "counterfactual_closure": result.get("counterfactual_closure"),
                      "monthly_performance": result.get("monthly_performance"),
                      "paper_retrospective": result.get("paper_retrospective"), "scalping": result.get("scalping"),
                      "learning_state": result.get("learning_production_state"),
                      "read_only": True}, sort_keys=True))
    return 2 if (status == "INSUFFICIENT_EVIDENCE" or
                 any((result.get(key) or {}).get("state") == "BLOCKED" for key in LEARNING_PRODUCERS)) else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"status": "ERROR", "error": type(exc).__name__, "read_only": True}, sort_keys=True))
        raise
