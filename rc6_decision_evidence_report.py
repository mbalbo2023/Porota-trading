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
from rc6_shadow_profiles import ENTRY_STRATEGIES, evaluate_profiles, frozen_profiles, profile_scope_error, deferred_status
from rc6_postclose_source_contract import (ART, PENDING as EOD_PENDING,
                                          observe_close_source, postclose_eod_receipt, same_close_source,
                                          verified_current_source)
from rc6_postclose_review import paper_safety_findings, verified_snapshot_paper_safety

DEFAULT_ROOT = Path(os.getenv("RC6_DECISION_EVIDENCE_ROOT", "data/paper_v17/reports"))
OUTPUT_NAME = "decision_evidence_latest.json"
COUNTERFACTUAL_NAME = "decision_evidence_counterfactual_latest.json"
MAX_ROWS = 500
COUNTERFACTUAL_MAX_BYTES = 1024 * 1024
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


def _profile_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    detail = payload.get("inputs_used") if isinstance(payload.get("inputs_used"), dict) else {}
    decision = payload.get("decision") if isinstance(payload.get("decision"), dict) else {}
    candidate = detail.get("candidate") if isinstance(detail.get("candidate"), dict) else {}
    hard_safety = detail.get("hard_safety") if isinstance(detail.get("hard_safety"), dict) else {}
    return {
        "decision_key": payload.get("decision_key"),
        "factual": {
            "decision_key": payload.get("decision_key"),
            "action": decision.get("final_result"),
            "score": detail.get("score"),
            "reason": decision.get("reason"),
        },
        "candidate": candidate,
        "hard_safety": hard_safety,
    }


def _profile_rows(payload: dict[str, Any], *, include_conservative: bool = False) -> list[dict[str, Any]]:
    if profile_scope_error(payload):
        return []
    receipt = frozen_profiles(payload)
    if receipt is not None:
        if not receipt:
            return []
        return [dict(row, outcome="PENDING") for row in receipt["profiles"].values()]
    if deferred_status(payload) is not None:
        return []  # current report must never execute deferred learning
    result = evaluate_profiles(_profile_snapshot(payload), include_conservative=include_conservative)
    rows = []
    for name, profile in result.get("profiles", {}).items():
        state = "VERIFIED" if name == "BASELINE_CONSERVATIVE_V1" and profile.get("state") == "FACTUAL_REFERENCE" else (
            "VERIFIED" if profile.get("state") in {"EVALUATED", "HARD_SAFETY_BLOCKED"} else "INSUFFICIENT_EVIDENCE")
        rows.append({
            "name": name, "action": profile.get("action"),
            "state": state, "reason": ", ".join(profile.get("reason_codes") or []),
            "outcome": "PENDING",
            **({"effective_thresholds": profile.get("effective_thresholds")} if include_conservative else {}),
        })
    return rows


def build(*, db_path: Path | str | None = None, limit: int = MAX_ROWS) -> dict[str, Any]:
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
            valid = bool(payload) and _canonical_hash(payload) == str(row["payload_sha256"] or "")
            decision = payload.get("decision") if isinstance(payload.get("decision"), dict) else {}
            quote = payload.get("quote_used") if isinstance(payload.get("quote_used"), dict) else {}
            live = None
            runtime = payload.get("runtime")
            if valid and (frozen_profiles(payload) is not None or
                          isinstance(runtime, dict) and runtime.get("clock_mode") == "NATIVE"
                          and str(runtime.get("strategy_id")) in ENTRY_STRATEGIES):
                from rc6_counterfactual_close import inspect_live_decision, factual_followup
                cutoff = datetime.now(timezone.utc)
                live, error = inspect_live_decision(row, cutoff)
                # Historical snapshots may support a retrospective comparison,
                # but cannot skip the same hash, identity and clock checks.
                valid = bool(live) or error in ("NATIVE_PROFILE_NOT_RECORDED", "DEFERRED_UNTIL_POSTCLOSE")
            identity = {key: quote.get(key) for key in ("asset_class", "market", "currency", "settlement")
                        if valid and quote.get("symbol") and quote.get("symbol") == decision.get("symbol")}
            outcome = ("PENDING" if not row["paper_status"] else
                       ("CLOSED:" + str(row["net_pnl"]) if row["paper_status"] == "CLOSED" else str(row["paper_status"])))
            context = {}
            if live:
                followup = factual_followup(conn, payload, cutoff)
                context = {"native_profile": live["native_profile"], "source_hash": live["source_hash"],
                           "paper_followup": followup}
                outcome = ("CLOSED:" + str(followup["net_pnl"]) if followup["state"] == "PAPER_CLOSED"
                           else followup["state"])
            elif not valid or profile_scope_error(payload):
                outcome = "NO_VERIFICADO" if not valid else "NOT_APPLICABLE"
            rows.append({
                "decision_key": row["decision_key"], "symbol": decision.get("symbol"), **identity, **context,
                "evidence_at": row["captured_at"],
                "state": "VERIFIED" if valid else "INSUFFICIENT_EVIDENCE",
                "factual_decision": decision.get("final_result"),
                "reason": decision.get("reason"),
                "sources": _sources(payload),
                "profiles": _profile_rows(payload) if valid else [],
                "outcome": outcome,
            })
    counts = {key: sum(item["state"] == key for item in rows)
              for key in ("VERIFIED", "PENDING", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE")}
    return {
        "schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "decision_evidence_snapshots/read-only",
        "decisions": rows, "counts": counts,
        "aggregate": {"decisions_total": len(rows), "source_sample_limit": limit,
                      "profiles_mode": "SHADOW_DUAL_EVALUATION"},
        "projection_status": "VERIFIED_PRIVATE_SOURCE", "source_read_method": "INDEXED_READ_ONLY",
        "read_only": True, "real_orders_authorized": False,
    }


def write(payload: dict[str, Any], *, root: Path | str | None = None) -> Path:
    target = output_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=target.parent, prefix=".decision-evidence-", suffix=".tmp", delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        handle.write("\n"); handle.flush(); os.fsync(handle.fileno())
        temporary = Path(handle.name)
    os.replace(temporary, target)
    return target


def write_counterfactual(payload: dict[str, Any], *, root: Path | str | None = None) -> Path:
    """Publish a bounded, observational subset of already verified decisions."""
    decisions = []
    for row in payload.get("decisions", [])[:100]:
        if not isinstance(row, dict) or row.get("state") != "VERIFIED":
            continue
        decisions.append({
            "decision_key": row.get("decision_key"), "symbol": row.get("symbol"),
            **{key: row.get(key) for key in ("asset_class", "market", "currency", "settlement",
                                             "native_profile", "source_hash", "paper_followup") if key in row},
            "state": "VERIFIED", "factual_decision": row.get("factual_decision"),
            "evidence_at": row.get("evidence_at"),
            "profiles": [{key: profile.get(key) for key in ("name", "state", "action", "reason")}
                         for profile in row.get("profiles", [])[:3] if isinstance(profile, dict)],
        })
    measured = payload.get("projection_status") == "VERIFIED_PRIVATE_SOURCE"
    source_rows = payload.get("decisions", [])
    compact = {"schema_version": 2, "compact_projection": True,
               "generated_at": payload.get("generated_at"),
               "source": "decision_evidence_snapshots/read-only",
               "projection_status": payload.get("projection_status"),
               "projection_reason": payload.get("projection_reason"),
               "source_error_code": payload.get("source_error_code"),
               "inspected_decisions": len(source_rows) if measured else None,
               "sample_truncated": len(source_rows) > 100,
               "source_sample_limit": (payload.get("aggregate") or {}).get("source_sample_limit"),
               "verified_in_sample": sum(isinstance(row, dict) and row.get("state") == "VERIFIED"
                                         for row in source_rows) if measured else None,
               "postclose_report_status": payload.get("postclose_report_status", "NOT_APPLICABLE"),
               "postclose_report_reason": payload.get("postclose_report_reason", "NOT_APPLICABLE"),
               "postclose_paper_safety_findings": payload.get("postclose_paper_safety_findings", []),
               "postclose_eod_source": payload.get("postclose_eod_source", {"state": "NOT_APPLICABLE"}),
               "decisions": decisions, "read_only": True, "real_orders_authorized": False}
    raw = json.dumps(compact, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    while len(raw) > COUNTERFACTUAL_MAX_BYTES and decisions:
        decisions.pop()
        compact["sample_truncated"] = True
        raw = json.dumps(compact, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(raw) > COUNTERFACTUAL_MAX_BYTES:
        raise ValueError("COUNTERFACTUAL_PUBLICATION_BYTE_BUDGET")
    reports = Path(root) if root is not None else artifact_root(database_path()) / "reports"
    target = reports / COUNTERFACTUAL_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("wb", dir=target.parent, prefix=".decision-counterfactual-", suffix=".tmp", delete=False) as handle:
        handle.write(raw); handle.flush(); os.fsync(handle.fileno())
        temporary = Path(handle.name)
    os.replace(temporary, target)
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
    try:
        payload = build(**kwargs)
    except (OSError, ValueError, sqlite3.Error) as exc:
        if not postclose:
            raise
        # External/source unavailable is a reporting AMBER, never an excuse
        # to call the report VERIFIED or stop healthy PAPER runtime.
        payload = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "decision_evidence_snapshots/read-only",
            "decisions": [], "counts": {},
            "aggregate": {"decisions_total": 0,
                          "profiles_mode": "SHADOW_DUAL_EVALUATION"},
            "projection_status": "NO_VERIFICADO",
            "projection_reason": "PAPER_PRIVATE_SOURCE_UNAVAILABLE",
            "source_error_code": (str(exc) if isinstance(exc, SnapshotError)
                                  and re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", str(exc)) else
                                  getattr(exc, "sqlite_errorname", None) or type(exc).__name__.upper()),
            "read_only": True, "real_orders_authorized": False,
        }
    if postclose:
        at = source_at or datetime.now(timezone.utc)
        at, source = observe_close_source(
            at, lambda cut: postclose_eod_receipt(cut, db_path=kwargs.get("db_path")),
            None if source_at is not None else lambda: datetime.now(timezone.utc))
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
            options = {"scheduled": True} if scheduled else {}
            closure = materialize(at=at, db_path=kwargs.get("db_path"), root=root, snapshot_red=snapshot_paper_red, **options)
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
    write_counterfactual(payload, root=root)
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
