"""Read-only RC6 evaluator with explicit evidence truth labels."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import math
import os
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

from em_validation_campaign_rc6 import MILESTONES, latest_by_milestone
from rc6_scheduler_snapshot import instant
from rc6_dynamic_universe.sources import _canonical_identity
from rc6_validation_runtime import IDENTITY, criterion, read_object
from rc6_validation_truth import historical_claim, implementation_status
from iol_rest_readonly_rc6 import SOURCE as IOL_REST
from cg_paper_workspace import database_path


def _db_path():
    return os.getenv("POROTA_PAPER_DB") or str(database_path())


def _db_ok(*, deep=False):
    path = Path(_db_path())
    if not path.exists():
        return False, "Base PAPER no encontrada"
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3) as conn:
            if deep:
                value = conn.execute("PRAGMA quick_check").fetchone()
                return bool(value and value[0] == "ok"), str(value[0] if value else "sin resultado")
            value = conn.execute("SELECT 1 FROM observer_state WHERE id=1").fetchone()
        return bool(value and value[0] == 1), "OBSERVER_ROW_READ_ONLY"
    except Exception as exc:
        return False, type(exc).__name__


def _observer_evidence(db_path=None):
    path = Path(db_path or _db_path())
    if not path.exists():
        return {}
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT mode,process_state,session_state,ppi_auth,heartbeat_at,"
                "last_market_data_at,real_orders_sent FROM observer_state WHERE id=1"
            ).fetchone()
        return dict(row) if row else {}
    except Exception:
        return {}


FUTURE_MILESTONES = frozenset({"M10", "M11"})
IOL_CACHE = "market/iol_shadow_latest.json"
_SIZE_LIMIT = 48 * 1024**2
_ART = ZoneInfo("America/Argentina/Buenos_Aires")


def _iol_coverage(data, *, now, release):
    path = Path(os.getenv("POROTA_IOL_SHADOW_CACHE_PATH") or data / IOL_CACHE)
    payload = read_object(path, max_bytes=_SIZE_LIMIT)
    progress = payload.get("progress")
    rows = payload.get("symbols")
    progress = progress if isinstance(progress, dict) else {}
    scheduled = progress.get("scheduled_symbols")
    published = instant(payload.get("refreshed_at"))
    started = instant(progress.get("generation_started_at"))
    market, term = payload.get("market"), payload.get("term")
    count = progress.get("scheduled")
    if (payload.get("source") != IOL_REST or payload.get("mode") != "SHADOW"
            or payload.get("decision_effect") != "OBSERVE_ONLY" or (market, term) != ("BCBA", "t1")
            or not isinstance(rows, list) or not isinstance(scheduled, list)
            or type(count) is not int or not 0 < count == len(scheduled)
            or any(not isinstance(s, str) or not s or s != s.strip().upper() or "," in s for s in scheduled)
            or len(set(scheduled)) != count
            or sha256(",".join(scheduled).encode()).hexdigest()[:16] != progress.get("universe_fingerprint")
            or type(progress.get("cycle_id")) is not int or progress["cycle_id"] < 1
            or not (started and published and started <= published <= now)):
        return criterion("NO_VERIFICADO", source=f"{IOL_REST} · {IOL_CACHE}",
                         detail="El caché no acredita el universo programado y su generación.")

    recorded_release = progress.get("release")
    recorded_release = recorded_release if isinstance(recorded_release, dict) else {}
    installed = instant(release.get("recorded_at"))
    active = bool(installed and started >= installed
                  and published.astimezone(_ART).date() == now.astimezone(_ART).date()
                  and all(recorded_release.get(key) and recorded_release[key] == release.get(key) for key in IDENTITY))
    scope = {(symbol, market, term) for symbol in scheduled}
    keys = Counter((row.get("symbol"), row.get("market"), row.get("term"))
                   for row in rows if isinstance(row, dict)
                   and all(isinstance(row.get(k), str) and row[k] for k in ("symbol", "market", "term")))
    valid, aged, unresolved = set(), set(), set()
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("symbol", "market", "term")):
            continue
        key = (row["symbol"], row["market"], row["term"])
        if key not in scope or keys[key] != 1 or row.get("source") != IOL_REST:
            continue
        captured = instant(row.get("captured_at"))
        if captured and captured < started:
            aged.add(key)
        quote = row.get("quote")
        native = instant(quote.get("provider_observed_at")) if isinstance(quote, dict) else None
        last = quote.get("last") if isinstance(quote, dict) else None
        if (captured and native and started <= captured <= published and native <= captured
                and row.get("state") == "READY" and type(last) in (int, float)
                and math.isfinite(last) and last > 0):
            try:
                _canonical_identity(row)
            except ValueError:
                unresolved.add(key)
                continue
            valid.add(key)
    evidence = criterion("OBSERVADO" if active else "STALE", source=f"{IOL_REST} · {IOL_CACHE}",
                         observed_at=published, release=recorded_release,
                         detail="Solicitudes IOL por símbolo, mercado y plazo con familia y moneda observadas. La autoridad de identidad, calendario y settlement se acreditan por variante.",
                         scope="IOL_SHADOW")
    evidence.update(observed=len(valid), target=count,
                    extra_keys=len(set(keys) - scope), previous_keys=len(aged),
                    ambiguous_keys=sum(keys[key] > 1 for key in scope),
                    unresolved_keys=len(unresolved),
                    generation_started_at=started.isoformat(), generation=progress["cycle_id"],
                    universe_source=progress.get("universe_source"))
    return evidence


def last_check(row):
    score = row.get("compliance_pct")
    if "criteria_evidence" not in row and row.get("milestone") in {"M2", "M3", "M4"}:
        # These legacy percentages used unrelated cache or activity counts.
        # They cannot represent compliance with the milestone exits.
        return None
    if type(score) is int and 0 <= score <= 100 and (score or row.get("evidence_status") == "CURRENT"):
        return {"compliance_pct": score, "evidence_at": row.get("evidence_at") or None,
                "evaluated_at": row.get("evaluated_at") or None,
                "source": row.get("evidence_ref") or None,
                "session_date": row.get("date_ar") or None,
                "source_sha": row.get("commit_release") or None,
                "deployment_sha": row.get("deployment_sha") or None,
                "criteria": row.get("criteria_evidence") or {},
                "observation": row.get("observed_evidence") or row.get("observed") or None}
    return row.get("last_check") or None


def grade(row, criteria, *, evidence_ref=None):
    """Score only the exits actually credited by this cut."""
    verified = sum(check["status"] == "VERIFICADO" for check in criteria.values())
    examined = [check for check in criteria.values()
                if check["status"] in {"VERIFICADO", "DEGRADADO", "INCUMPLIDO"}]
    complete = verified == len(criteria) and bool(criteria)
    failed = any(check["status"] == "INCUMPLIDO" for check in examined)
    stamps = {check["observed_at"] for check in examined if check.get("observed_at")}
    row.update(
        criteria_evidence=criteria,
        criteria_status={label: check["status"] for label, check in criteria.items()},
        state="RED" if failed else ("GREEN" if complete else "YELLOW" if examined else "GRAY"),
        claim_status="VERIFIED_CURRENT" if complete else "PENDING",
        compliance_pct=round(100 * verified / len(criteria)) if examined else 0,
        evidence_status="CURRENT" if examined else "UNAVAILABLE",
        evidence_at=next(iter(stamps)) if len(stamps) == 1 else None,
        evidence_ref=evidence_ref,
        work_status="COMPLETED" if complete else "IN_PROGRESS",
        blocker="Ninguno" if complete else ", ".join(
            label for label, check in criteria.items() if check["status"] != "VERIFICADO"),
        next_action=("Revalidar en la próxima rueda." if complete else
                     "Acreditar los criterios faltantes con su recibo."),
    )
    return row


def policy_block(row):
    return {**row, "state": "GRAY", "compliance_pct": None, "claim_status": "BLOCKED_BY_POLICY",
            "evidence_status": "POLICY_BLOCKED", "work_status": "BLOCKED", "evidence_at": None,
            "evidence_ref": None, "criteria_status": {}, "criteria_evidence": {}, "last_check": None,
            "context_evidence": {}, "observed_evidence": "Dinero real bloqueado por política RC6.",
            "blocker": "Alcance PAPER/SHADOW.", "next_action": "Conservar el bloqueo."}


def _row(milestone, prior, *, db_probe, observer, runtime, now):
    code, prior = milestone.code, prior or {}
    impl = implementation_status(prior)
    if code in {"M0", "M1", "M2", "M3", "M7"} and impl == "UNKNOWN":
        impl = "IMPLEMENTED"
    row = {
        "milestone": code,
        "state": "GRAY", "compliance_pct": 0, "claim_status": "PENDING",
        "implementation_status": impl, "work_status": "PENDING", "evidence_status": "UNAVAILABLE",
        "owner": str(prior.get("owner") or "POROTA"), "evidence_at": None, "evidence_ref": None,
        "objective": milestone.goal, "expected_evidence": ", ".join(milestone.exit_criteria),
        "observed_evidence": "Sin evidencia verificable actual", "deviation": "",
        "blocker": "Requiere evidencia verificable", "next_action": "Publicar evidencia verificable",
        "evaluated_at": now.isoformat(), "dynamic": True,
        "criteria_status": {}, "criteria_evidence": {}, "context_evidence": {},
        "last_check": last_check(prior),
    }
    if code == "M11":
        # The persisted ledger field remains numeric. read() always applies the
        # policy before returning a view, irrespective of the stored data.
        return {**policy_block(row), "compliance_pct": 0}
    supplied = runtime.get(code)
    if supplied:
        observed = {label: supplied.get(label) or criterion("NO_VERIFICADO") for label in milestone.exit_criteria}
        row["observed_evidence"] = "Chequeo de infraestructura de cierre." if code == "M0" else "Chequeo de seguridad PAPER de cierre."
        return grade(row, observed)
    if code == "M0" and db_probe[0]:
        row["observed_evidence"] = f"Lectura SQLite disponible ({db_probe[1]})."
    elif code == "M1" and observer.get("mode") == "PRODUCTION_PAPER":
        row["blocker"] = "Requiere un recibo con modo, guard, contador y heartbeat acreditados."
    elif prior and row["last_check"]:
        row.update(claim_status=historical_claim(prior), evidence_status="HISTORICAL",
                   state="YELLOW" if historical_claim(prior) == "VERIFIED_HISTORICAL" else "GRAY",
                   observed_evidence=prior.get("observed_evidence") or prior.get("observed") or row["observed_evidence"])
    return row


def evaluate(records=(), *, deep_db_check=False, runtime=None, observer=None, now=None):
    prior = latest_by_milestone(records or [])
    db_probe = _db_ok(deep=deep_db_check)
    observer = _observer_evidence() if observer is None else observer
    now = now or datetime.now(timezone.utc)
    return {m.code: _row(m, prior.get(m.code), db_probe=db_probe, observer=observer,
                         runtime=runtime or {}, now=now) for m in MILESTONES}


def summary(rows):
    paper = [m for m in MILESTONES if m.code not in FUTURE_MILESTONES]
    green = []
    critical_red = []
    for milestone in paper:
        row = rows.get(milestone.code, {})
        if row.get("claim_status") == "VERIFIED_CURRENT" and row.get("state") == "GREEN":
            green.append(milestone.code)
        if milestone.critical and row.get("state") == "RED":
            critical_red.append(milestone.code)
    return {"milestones_green": len(green), "milestones_total": len(MILESTONES),
            "paper_milestones_total": len(paper), "excluded_from_paper": sorted(FUTURE_MILESTONES),
            "critical_red": critical_red, "dynamic": True}
