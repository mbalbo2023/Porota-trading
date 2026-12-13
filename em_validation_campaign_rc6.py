"""RC6 validation campaign ledger and path-to-production model.

This module is deliberately independent from the trading engine.  It never
changes trading parameters, never enables order routing and never turns a
percentage into authorization for real money.

The ledger is append-only JSONL with a SHA-256 hash chain.  Dashboard reads are
read-only; operational jobs may append evidence records through append_record().
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Iterable
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
DEFAULT_ROOT = Path(os.getenv("POROTA_VALIDATION_ROOT", "/app/data/validation"))
LEDGER_NAME = "validation_campaign_rc6.jsonl"
VALID_STATES = {"GREEN", "YELLOW", "RED", "GRAY"}
IMPLEMENTATION_STATES = {"IMPLEMENTED", "IN_PROGRESS", "NOT_IMPLEMENTED", "UNKNOWN"}
WORK_STATES = {"COMPLETED", "IN_PROGRESS", "PENDING", "BLOCKED", "UNKNOWN"}
EVIDENCE_STATES = {"CURRENT", "HISTORICAL", "STALE", "PENDING", "UNAVAILABLE", "POLICY_BLOCKED", "UNKNOWN"}


@dataclass(frozen=True)
class Milestone:
    code: str
    name: str
    critical: bool
    goal: str
    exit_criteria: tuple[str, ...]


MILESTONES: tuple[Milestone, ...] = (
    Milestone("M0", "Infraestructura y capacidad", True,
              "Infraestructura estable, recuperable y con capacidad suficiente.",
              ("disco", "Docker", "backups/restore", "timers", "restart behavior")),
    Milestone("M1", "Safety invariants", True,
              "PAPER seguro y fail-closed, sin capacidad monetaria real.",
              ("PRODUCTION_PAPER", "SIMULATED", "real_orders_sent=0", "order routing blocked")),
    Milestone("M2", "Fuentes y contratos", True,
              "Lectura IOL, identidad, contrato, plazo de liquidación y calendario por variante.",
              ("IOL REST read-only", "Contract Evidence", "calendario", "instrument identity", "settlement")),
    Milestone("M3", "Calidad de mercado e históricos", True,
              "Históricos/candles interpretables, frescos y sin lookahead.",
              ("freshness", "depth/density", "sampled semantics", "no lookahead", "market publication provenance")),
    Milestone("M4", "Estabilidad PAPER", True,
              "Varias ruedas interpretables, sin pérdida de estado ni incidentes críticos.",
              ("multiple sessions", "no anomalous restarts", "daily reconciliation", "useful alerts")),
    Milestone("M5", "Realismo de ejecución", True,
              "Simulación con bid/ask, costos, settlement, exits y trazabilidad ejecutable.",
              ("bid/ask", "fees/slippage", "settlement", "exits", "MFE/MAE measured")),
    Milestone("M6", "Evidencia estadística", True,
              "Forward Lab v2 y validación robusta antes de inferir edge.",
              ("HAC/panel", "block bootstrap by trading day", "cohorts", "leave-outs", "multiple testing/DSR")),
    Milestone("M7", "Operabilidad y accesibilidad", True,
              "Operación segura por tablet/Voice Access y observabilidad clara.",
              ("tablet", "Voice Access", "Telegram", "dashboard", "scheduler host truth")),
    Milestone("M8", "Campaña PAPER sostenida", True,
              "Campaña diaria con objetivos, evidencia, lecciones y sign-off por rueda.",
              ("daily objectives", "results", "lessons", "daily sign-off")),
    Milestone("M9", "Auditoría independiente y consenso", True,
              "Auditor, programación, trading, seguridad y DevOps convergen sobre evidencia.",
              ("audit findings closed", "consensus", "evidence links", "no unresolved P0")),
    Milestone("M10", "Governance candidate real-money", True,
              "Proyecto futuro explícito de permisos, límites, kill switch, canary y autorización humana.",
              ("new governance project", "permissions", "limits", "kill switch", "human authorization", "canary")),
    Milestone("M11", "Real-money", True,
              "Hito conceptual final; actualmente bloqueado por diseño.",
              ("explicit future authorization", "all prior gates GREEN", "separate real-money architecture")),
)

MILESTONE_BY_CODE = {m.code: m for m in MILESTONES}


def _canonical(data: dict[str, Any]) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str).encode("utf-8")


def _record_hash(record_without_hash: dict[str, Any]) -> str:
    return sha256(_canonical(record_without_hash)).hexdigest()


def ledger_path(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else DEFAULT_ROOT
    return base / LEDGER_NAME


def load_records(root: Path | str | None = None, *, verify: bool = True) -> list[dict[str, Any]]:
    path = ledger_path(root)
    if not path.exists():
        return []
    result: list[dict[str, Any]] = []
    previous = "GENESIS"
    with path.open(encoding="utf-8") as handle:
        for number, raw in enumerate(handle, 1):
            if not raw.strip():
                continue
            item = json.loads(raw)
            if verify:
                body = dict(item)
                expected = body.pop("record_hash", None)
                if item.get("previous_hash") != previous:
                    raise ValueError(f"VALIDATION_LEDGER_CHAIN_BREAK:{number}")
                if expected != _record_hash(body):
                    raise ValueError(f"VALIDATION_LEDGER_HASH_MISMATCH:{number}")
                previous = str(expected)
            result.append(item)
    return result


def _locked_key(payload):
    return tuple(payload.get(key) for key in
                 ("source", "date_ar", "commit_release", "deployment_sha", "milestone"))


def append_records(payloads, root=None, *, idempotent=False, now=None):
    """Commit a batch atomically under the same lock as a single observation."""
    path = ledger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(TZ)).astimezone(TZ)
    with path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        records = load_records(root, verify=True)
        seen = {_locked_key(record): record for record in records} if idempotent else {}
        committed = []
        initial_count = len(records)
        for payload in payloads:
            key = _locked_key(payload)
            if idempotent and (not all(isinstance(part, str) and part for part in key)):
                raise ValueError("VALIDATION_DAILY_KEY_INCOMPLETE")
            if idempotent and key in seen:
                committed.append(seen[key])
                continue
            prior = records[-1] if records else {}
            row = _new_record(payload, seq=int(prior.get("seq", 0)) + 1,
                              previous=prior.get("record_hash", "GENESIS"), stamp=stamp)
            if idempotent:
                seen[key] = row
            records.append(row)
            committed.append(row)
        if len(records) != initial_count:
            temporary = None
            try:
                with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                        prefix=".validation-ledger-", delete=False) as handle:
                    temporary = Path(handle.name)
                    for row in records:
                        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                temporary.replace(path)
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)
        return committed, records


def append_record(payload: dict[str, Any], root: Path | str | None = None) -> dict[str, Any]:
    """Append one immutable validation evidence record."""
    committed, _ = append_records([payload], root)
    return committed[0]


def _new_record(payload, *, seq, previous, stamp):
    milestone = str(payload.get("milestone") or "").upper().strip()
    if milestone not in MILESTONE_BY_CODE:
        raise ValueError("VALIDATION_MILESTONE_INVALID")
    state = str(payload.get("state") or "GRAY").upper().strip()
    if state not in VALID_STATES:
        raise ValueError("VALIDATION_STATE_INVALID")
    pct = int(payload.get("compliance_pct", 0))
    if not 0 <= pct <= 100:
        raise ValueError("VALIDATION_PERCENT_INVALID")
    implementation = str(payload.get("implementation_status") or "UNKNOWN").upper().strip()
    work_status = str(payload.get("work_status") or "UNKNOWN").upper().strip()
    evidence_status = str(payload.get("evidence_status") or "UNKNOWN").upper().strip()
    if implementation not in IMPLEMENTATION_STATES:
        raise ValueError("VALIDATION_IMPLEMENTATION_STATUS_INVALID")
    if work_status not in WORK_STATES:
        raise ValueError("VALIDATION_WORK_STATUS_INVALID")
    if evidence_status not in EVIDENCE_STATES:
        raise ValueError("VALIDATION_EVIDENCE_STATUS_INVALID")

    body = {
        "schema_version": 2,
        "seq": seq,
        "recorded_at": stamp.isoformat(timespec="seconds"),
        "date_ar": str(payload.get("date_ar") or stamp.date().isoformat()),
        "milestone": milestone,
        "objective": str(payload.get("objective") or MILESTONE_BY_CODE[milestone].goal),
        "expected_evidence": str(payload.get("expected_evidence") or ""),
        "observed_evidence": str(payload.get("observed_evidence") or ""),
        "compliance_pct": pct,
        "state": state,
        "implementation_status": implementation,
        "work_status": work_status,
        "evidence_status": evidence_status,
        "evidence_at": str(payload.get("evidence_at") or stamp.isoformat(timespec="seconds")),
        "expected": str(payload.get("expected") or ""),
        "observed": str(payload.get("observed") or ""),
        "deviation": str(payload.get("deviation") or ""),
        "root_cause": str(payload.get("root_cause") or ""),
        "lesson": str(payload.get("lesson") or ""),
        "decision": str(payload.get("decision") or ""),
        "blocker": str(payload.get("blocker") or ""),
        "next_action": str(payload.get("next_action") or ""),
        "owner": str(payload.get("owner") or "POROTA"),
        "evidence_ref": str(payload.get("evidence_ref") or ""),
        "commit_release": str(payload.get("commit_release") or ""),
        "critical_path": bool(payload.get("critical_path", MILESTONE_BY_CODE[milestone].critical)),
        "source": str(payload.get("source") or "MANUAL_OR_AUTOMATION_EVIDENCE"),
        "previous_hash": previous,
    }
    if payload.get("deployment_sha"):
        body["deployment_sha"] = str(payload["deployment_sha"])
        body["session_evidence_ref"] = str(payload.get("session_evidence_ref") or "")
        body["claim_status"] = str(payload.get("claim_status") or "PENDING")
        body["criteria_status"] = dict(payload.get("criteria_status") or {})
        body["evaluated_at"] = str(payload.get("evaluated_at") or stamp.isoformat())
        if "criteria_evidence" in payload:
            # In an attributed receipt, a missing evidence clock is meaningful.
            # The ledger creation clock records publication only.
            body["evidence_at"] = payload.get("evidence_at")
            body["criteria_evidence"] = dict(payload["criteria_evidence"])
            body["context_evidence"] = dict(payload.get("context_evidence") or {})
            body["last_check"] = payload.get("last_check")
    return {**body, "record_hash": _record_hash(body)}


def latest_by_milestone(records: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for row in records:
        code = str(row.get("milestone") or "")
        if code in MILESTONE_BY_CODE:
            latest[code] = row
    return latest


def project_summary(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(records)
    latest = latest_by_milestone(rows)
    green = sum(1 for m in MILESTONES if latest.get(m.code, {}).get("state") == "GREEN")
    red_critical = [m.code for m in MILESTONES
                    if m.critical and latest.get(m.code, {}).get("state") == "RED"]
    # This count is descriptive only.  Weighted readiness remains disabled
    # until the operator explicitly approves milestone weights.
    completed_ratio = green / len(MILESTONES) if MILESTONES else 0.0
    return {
        "milestones_total": len(MILESTONES),
        "milestones_green": green,
        "descriptive_completion_pct": round(completed_ratio * 100, 1),
        "weighted_readiness_pct": None,
        "weighted_readiness_reason": "MILESTONE_WEIGHTS_NOT_OPERATOR_APPROVED",
        "critical_red": red_critical,
        "real_money_authorized": False,
        "real_money_state": "BLOCKED",
        "records": len(rows),
    }


def milestone_definitions() -> list[dict[str, Any]]:
    return [asdict(m) for m in MILESTONES]
