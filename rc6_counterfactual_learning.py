"""Read-only counterfactual learning projection for RC6.

This module only reads an atomically-published evidence snapshot. It never
rewrites paper decisions, learning samples, parameters, or order routes.
A claim is evaluable only when the original decision and contemporaneous,
comparable evidence are both present.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SNAPSHOT_NAME = "counterfactual_learning_rc6.json"
VALID_OUTCOMES = {"WOULD_CONFIRM", "WOULD_WARN", "WOULD_REJECT"}


def snapshot_path(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else Path(
        os.getenv("POROTA_VALIDATION_ROOT", "/app/data/validation")
    )
    return base / SNAPSHOT_NAME


def _insufficient(row: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "candidate_id": str(row.get("candidate_id") or "—"),
        "symbol": str(row.get("symbol") or "—").upper(),
        "original_decision": str(row.get("original_decision") or "UNKNOWN").upper(),
        "outcome": "INSUFFICIENT_EVIDENCE",
        "reason": reason,
        "evidence_at": row.get("evidence_at"),
        "compared_at": row.get("compared_at"),
    }


def _normalise(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        return _insufficient({}, "Registro inválido")
    required = ("candidate_id", "original_decision", "evidence_at", "compared_at")
    absent = [name for name in required if not row.get(name)]
    if absent:
        return _insufficient(row, "Faltan " + ", ".join(absent))
    if str(row["original_decision"]).strip().upper() in {"", "UNKNOWN", "NO_VERIFICADO"}:
        return _insufficient(row, "Falta la decisión factual verificable")
    if row.get("comparable") is not True:
        return _insufficient(row, "No hay snapshot contemporáneo comparable")
    outcome = str(row.get("outcome") or "").upper()
    if outcome == "INSUFFICIENT_EVIDENCE":
        return _insufficient(row, str(row.get("reason") or "Falta evidencia contemporánea comparable"))
    if outcome not in VALID_OUTCOMES:
        return _insufficient(row, "Resultado contrafáctico no verificado")
    return {
        "candidate_id": str(row["candidate_id"]),
        "symbol": str(row.get("symbol") or "—").upper(),
        "original_decision": str(row["original_decision"]).upper(),
        "outcome": outcome,
        "reason": str(row.get("reason") or "Evidencia comparable publicada"),
        "evidence_at": row.get("evidence_at"),
        "compared_at": row.get("compared_at"),
    }


def _evidence_fallback(root: Path | str | None = None, *, loader=None) -> dict[str, Any]:
    """Project verified SHADOW profile evaluations when no standalone feed exists.

    The source is the signed decision-evidence publication. This remains a
    read-only comparison of frozen entry criteria; it is not a fill or a
    realised PnL outcome.
    """
    candidates = []
    if root is not None:
        base = Path(root)
        candidates.extend((base / "decision_evidence_counterfactual_latest.json",
                           base / "decision_evidence_latest.json",
                           base.parent / "reports" / "decision_evidence_latest.json"))
    else:
        from cg_paper_workspace import artifact_root
        try:
            candidates.append(artifact_root() / "reports" / "decision_evidence_counterfactual_latest.json")
        except (OSError, ValueError):
            pass
    evidence_root = os.getenv("RC6_DECISION_EVIDENCE_ROOT", "").strip()
    if evidence_root:
        candidates.extend((Path(evidence_root) / "decision_evidence_counterfactual_latest.json",
                           Path(evidence_root) / "decision_evidence_latest.json"))
    candidates.append(Path("/app/data/paper_v17/reports/decision_evidence_counterfactual_latest.json"))
    candidates.append(Path("/app/data/paper_v17/reports/decision_evidence_latest.json"))
    payload: dict[str, Any] = {}
    for path in candidates:
        try:
            loaded = loader(path) if loader else json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("decisions"), list):
                payload = loaded
                break
            if loader and loaded is not None:
                raise ValueError("PUBLICATION_SHAPE")
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            if loader:
                raise
            continue
    if not payload:
        return {}
    decisions = payload["decisions"]
    compact = payload.get("compact_projection") is True
    if compact and (payload.get("read_only") is not True or payload.get("real_orders_authorized") is not False):
        if loader:
            raise ValueError("PUBLICATION_SAFETY_INVALID")
        return {}
    if loader and compact and not decisions and not payload.get("projection_status"):
        # Older compact files omit source status. Only consult the full receipt
        # for this publication, subject to the same bounded reader.
        for full in dict.fromkeys([path.with_name("decision_evidence_latest.json"),
                                   *(p for p in candidates if p.name == "decision_evidence_latest.json")]):
            try:
                peer = loader(full)
            except (OSError, ValueError):
                continue
            if (not peer or peer.get("generated_at") != payload.get("generated_at")
                    or peer.get("source") != payload.get("source") or peer.get("read_only") is not True
                    or peer.get("real_orders_authorized") is not False or not isinstance(peer.get("decisions"), list)):
                continue
            payload = {**payload, "projection_status": peer.get("projection_status"),
                       "projection_reason": peer.get("projection_reason"),
                       "source_error_code": peer.get("source_error_code"),
                       "inspected_decisions": len(peer["decisions"])}
            break
    measured = payload.get("projection_status") == "VERIFIED_PRIVATE_SOURCE"
    inspected = payload.get("inspected_decisions") if compact else len(decisions) if measured else None
    rows: list[dict[str, Any]] = []
    for decision in decisions[:100] if loader else decisions:
        if not isinstance(decision, dict) or decision.get("state") != "VERIFIED":
            continue
        decision_key = str(decision.get("decision_key") or "").strip()
        if not decision_key:
            continue
        factual = str(decision.get("factual_decision") or "UNKNOWN").upper()
        evidence_at = decision.get("evidence_at")
        profiles = decision.get("profiles") if isinstance(decision.get("profiles"), list) else []
        for profile in profiles:
            if not isinstance(profile, dict) or profile.get("name") == "BASELINE_CONSERVATIVE_V1":
                continue
            state = str(profile.get("state") or "").upper()
            action = str(profile.get("action") or "").upper()
            if state == "INSUFFICIENT_EVIDENCE":
                outcome = "INSUFFICIENT_EVIDENCE"
                reason = "SHADOW: " + str(profile.get("reason") or "Falta evidencia contemporánea")
            elif state in {"EVALUATED", "VERIFIED", "HARD_SAFETY_BLOCKED"} and action == "HOLD":
                outcome = "WOULD_WARN" if factual in {"BUY", "OPEN", "OPENED_SIMULATED", "ENTER"} else "WOULD_REJECT"
                reason = "SHADOW: " + str(profile.get("reason") or "Perfil habría mantenido HOLD")
            elif state in {"EVALUATED", "VERIFIED"} and action in {"CANDIDATE_OPEN", "BUY", "OPEN"}:
                outcome = "WOULD_CONFIRM"
                reason = "SHADOW: perfil habría habilitado el criterio de entrada"
            else:
                outcome = "INSUFFICIENT_EVIDENCE"
                reason = "SHADOW: resultado de perfil no verificable"
            rows.append({
                "candidate_id": f"{decision_key}:{profile.get('name') or 'PROFILE'}",
                "symbol": decision.get("symbol"),
                "original_decision": factual,
                "outcome": outcome,
                "comparable": True,
                "reason": reason,
                "evidence_at": evidence_at,
                "compared_at": payload.get("generated_at") or evidence_at,
                "profile": profile.get('name'),
                "currency": decision.get('currency'), "family": decision.get('asset_class'),
                "market": decision.get("market"), "settlement": decision.get("settlement"),
            })
    empty_reason = "PUBLISHED_SAMPLE_SCOPE_UNVERIFIED"
    if payload.get("sample_truncated") is True:
        empty_reason = "PUBLICATION_SAMPLE_TRUNCATED"
    elif measured and type(inspected) is int:
        empty_reason = "PUBLISHED_EMPTY_SAMPLE" if inspected == 0 else "NO_COMPARABLE_PROFILES_IN_SAMPLE"
    elif payload.get("projection_reason") == "PAPER_PRIVATE_SOURCE_UNAVAILABLE":
        empty_reason = "PAPER_PRIVATE_SOURCE_UNAVAILABLE"
    return {
        "generated_at": payload.get("generated_at"),
        "source": str(payload.get("source") or "decision_evidence_snapshots/read-only") + " · SHADOW_DUAL_EVALUATION",
        "entries": rows,
        "empty_reason": empty_reason, "inspected_decisions": inspected,
        "source_error_code": payload.get("source_error_code"),
        "sample_truncated": payload.get("sample_truncated") is True,
        "compact_projection": compact,
    }


def read_bounded(root=None, *, as_of, offset=0, limit=10, db_path=None, session=None,
                 rules=None, revision=None, filters=None):
    """Web adapter to historical publications, independent of LIVE SHADOW.

    The committed store pages up to ten decisions with their profiles. Legacy
    fixed files are bounded to one MiB and the first 100 sampled comparisons.
    """
    from datetime import datetime
    import stat
    def clock(value):
        try:
            at=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            return at if at.tzinfo else None
        except (TypeError,ValueError): return None
    def load(path):
        try:
            with os.fdopen(os.open(path,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW),'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode): raise ValueError('PUBLICATION_NOT_REGULAR')
                raw=stream.read(1024**2+1)
            if len(raw)>1024**2: raise ValueError('PUBLICATION_BYTE_BUDGET')
            value=json.loads(raw)
            if not isinstance(value,dict): raise ValueError('PUBLICATION_SHAPE')
            return value
        except FileNotFoundError: return None
    empty={'rows':[],'counts':{},'total':None,'source':'counterfactual published evidence',
           'state':'NO_VERIFICADO','reason':'SIN_PUBLICACION','scope':'Muestra de hasta 100 comparaciones publicadas'}
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=10:
        raise ValueError('COUNTERFACTUAL_PAGE_BUDGET')
    from rc6_counterfactual_close import read_page
    closed = read_page(as_of=as_of, offset=offset, limit=limit, db_path=db_path, root=root, session=session,
                       rules=rules, revision=revision, filters=filters)
    if closed is not None:
        return closed
    try:
        raw=load(snapshot_path(root))
        source=SNAPSHOT_NAME
        if raw is None:
            raw=_evidence_fallback(root,loader=load)
            source=('decision_evidence_counterfactual_latest.json' if raw.get('compact_projection') else
                    'decision_evidence_latest.json')+' · published profile comparisons'
        elif not isinstance(raw.get("entries"), list):
            return empty | {"reason": "PUBLICATION_SHAPE"}
        generated=clock(raw.get('generated_at'))
        if not generated or generated>as_of:
            return empty|{'reason':'PUBLICATION_CLOCK_UNVERIFIED' if raw else 'SIN_PUBLICACION'}
        entries=raw.get('entries')
        if not isinstance(entries,list): return empty|{'reason':'PUBLICATION_SHAPE'}
        if not entries:
            if source == SNAPSHOT_NAME:
                measured = (raw.get("sample_complete") is True and type(raw.get("inspected_decisions")) is int
                            and raw["inspected_decisions"] == 0)
                reason = "PUBLISHED_EMPTY_SAMPLE" if measured else "PUBLISHED_SAMPLE_SCOPE_UNVERIFIED"
            else:
                reason = raw["empty_reason"]
            result = empty | {"reason": reason, "source": source, "as_of": generated.isoformat(),
                              "inspected_decisions": raw.get("inspected_decisions"),
                              "source_error_code": raw.get("source_error_code")}
            if reason == "PUBLISHED_EMPTY_SAMPLE":
                return result | {"state":"HISTORICAL_OBSERVABLE", "counts":dict.fromkeys((*VALID_OUTCOMES, "INSUFFICIENT_EVIDENCE"), 0), "total":0}
            return result
        rows=[]
        for item in entries[:100]:
            row=_normalise(item)
            evidenced,compared=clock(row.get('evidence_at')),clock(row.get('compared_at'))
            if not evidenced or not compared or not evidenced<=compared<=generated:
                row=_insufficient(item if isinstance(item,dict) else {},'Clocks no contemporáneos verificables')
            original=item if isinstance(item,dict) else {}
            row.update(currency=original.get('currency') or 'NO_VERIFICADO',
                       family=original.get('family') or 'NO_VERIFICADO',profile=original.get('profile'),
                       market=original.get("market"), settlement=original.get("settlement"),
                       as_of=row.get('compared_at'),entry_authority=False)
            rows.append(row)
        counts={key:sum(r['outcome']==key for r in rows) for key in (*VALID_OUTCOMES,'INSUFFICIENT_EVIDENCE')}
        return empty|{'state':'HISTORICAL_OBSERVABLE','reason':'HISTORICAL_PUBLICATION_NOT_LIVE',
            'rows':rows[offset:offset+limit],'total':len(rows),'counts':counts,
            'source':source,'as_of':generated.isoformat(),'sample_truncated':len(entries)>100 or raw.get("sample_truncated") is True}
    except (OSError,ValueError,TypeError):
        return empty|{'reason':'PUBLICATION_REJECTED'}


def read(root: Path | str | None = None) -> dict[str, Any]:
    """Load the standalone feed, falling back to the active evidence publication."""
    raw: Any = {}
    try:
        raw = json.loads(snapshot_path(root).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        raw = {}
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list) or not raw.get("entries"):
        raw = _evidence_fallback(root)
    entries = raw.get("entries") if isinstance(raw, dict) else []
    rows = [_normalise(item) for item in entries] if isinstance(entries, list) else []
    counts = {key: 0 for key in (*VALID_OUTCOMES, "INSUFFICIENT_EVIDENCE")}
    for row in rows:
        counts[row["outcome"]] += 1
    return {
        "generated_at": raw.get("generated_at") if isinstance(raw, dict) else None,
        "source": str(raw.get("source") or "SIN_PUBLICACION") if isinstance(raw, dict) else "SIN_PUBLICACION",
        "rows": rows[:100],
        "counts": counts,
        "available": bool(rows),
        "policy": "READ_ONLY_NO_DECISION_OR_PARAMETER_CHANGE",
    }
