"""Read-only dashboard projection for RC6 decision-evidence learning.

The decision writer owns the evidence artifact. This module only validates and
normalises that atomically-published JSON for the standard dashboard. It does
not query brokers, mutate SQLite, change the PAPER decision, or touch private
sites/cockpits.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SNAPSHOT_NAME = "decision_evidence_latest.json"
EVIDENCE_STATES = frozenset({
    "VERIFIED", "PENDING", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE",
})
MAX_DASHBOARD_DECISIONS = 30
MAX_NATIVE_DECISIONS = 500
MAX_VIEW_BYTES = 8 * 1024 * 1024


def snapshot_path(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else Path(
        os.getenv("RC6_DECISION_EVIDENCE_ROOT", "data/paper_v17/reports")
    )
    return base / SNAPSHOT_NAME


def _state(value: Any) -> str:
    value = str(value or "").upper()
    return value if value in EVIDENCE_STATES else "INSUFFICIENT_EVIDENCE"


def _text(value: Any, fallback: str = "—") -> str:
    value = str(value or "").strip()
    return value or fallback


def _sources(raw: Any) -> str:
    if isinstance(raw, list):
        return ", ".join(_text(item) for item in raw[:6]) or "No publicado"
    if isinstance(raw, dict):
        rendered = []
        for name, detail in list(raw.items())[:6]:
            if isinstance(detail, dict):
                rendered.append(f"{name}: {_text(detail.get('state') or detail.get('freshness'), 'UNKNOWN')}")
            else:
                rendered.append(f"{name}: {_text(detail, 'UNKNOWN')}")
        return ", ".join(rendered) or "No publicado"
    return _text(raw, "No publicado")


def _decision(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "decision_key": _text(raw.get("decision_key")),
        "symbol": _text(raw.get("symbol")).upper(),
        "at": raw.get("evidence_at"),
        "state": _state(raw.get("state")),
        "factual_decision": _text(raw.get("factual_decision"), "UNKNOWN"),
        "reason": _text(raw.get("reason"), "Sin detalle publicado"),
        "sources": _sources(raw.get("sources")),
        "outcome": _text(raw.get("outcome"), "NO_VERIFICADO"),
    }


def _counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Derive counts from normalised decisions, never trust publisher totals."""
    result = {state: 0 for state in EVIDENCE_STATES}
    for row in rows:
        result[row["state"]] += 1
    return result


def _native_rows(raw):
    """Evidence is factual only; missing or archival variants cannot supply profiles."""
    if (not isinstance(raw, dict) or type(raw.get("schema_version")) is not int or raw["schema_version"] != 1
            or raw.get("source") != "decision_evidence_snapshots/read-only"
            or raw.get("projection_status") != "VERIFIED_PRIVATE_SOURCE"
            or raw.get("source_read_method") != "INDEXED_READ_ONLY"
            or raw.get("read_only") is not True or raw.get("real_orders_authorized") is not False
            or not isinstance(raw.get("aggregate"), dict)
            or raw["aggregate"].get("profiles_mode") != "POSTCLOSE_COUNTERFACTUAL_ONLY"):
        return None
    rows = raw.get("decisions")
    if (not isinstance(rows, list) or len(rows) > MAX_NATIVE_DECISIONS
            or any(not isinstance(row, dict) or "profiles" in row for row in rows)):
        return None
    return rows


def read(root: Path | str | None = None) -> dict[str, Any]:
    """Bound factual display to the current receipt contract, never infer profiles."""
    try:
        with snapshot_path(root).open("rb") as stream:
            content = stream.read(MAX_VIEW_BYTES + 1)
        raw = json.loads(content) if len(content) <= MAX_VIEW_BYTES else {}
    except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
        raw = {}
    original = _native_rows(raw)
    if original is None:
        raw, original = {}, []
    rows = [_decision(entry) for entry in original]
    return {
        "available": bool(rows),
        "generated_at": raw.get("generated_at"),
        "source": _text(raw.get("source"), "SIN_PUBLICACION"),
        "rows": rows[:MAX_DASHBOARD_DECISIONS],
        "total_decisions": len(rows),
        "counts": _counts(rows),
        "aggregate": raw.get("aggregate") if isinstance(raw.get("aggregate"), dict) else {},
        "policy": "READ_ONLY_DASHBOARD_NO_DECISION_OR_ORDER_CHANGE",
    }
