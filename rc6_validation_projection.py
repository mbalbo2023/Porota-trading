"""Compact read-only RC6 validation projection."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import rc6_validation_dynamic as dynamic
from em_validation_campaign_rc6 import MILESTONE_BY_CODE, load_records
from rc6_scheduler_snapshot import instant
from rc6_validation_runtime import IDENTITY, bind_deploy, criterion, read_object, technical_observations
from rc6_preopen_freshness_audit import previous_expected_byma_session
from rc6_postclose_source_contract import postclose_eod_receipt, verified_current_source
from co_market_sessions_hf6 import BYMA_PAPER_SPOT_OPEN
from scripts.rc6_source_cycle_dispatch import phase_status
from rc6_validation_operational_daily import collect as collect_operational_daily

SNAPSHOT_NAME = "validation_milestones_rc6.json"
SCHEMA_VERSION = 4
PREOPEN_REF = "rc6-preopen-freshness-audit/read-only · preopen_freshness_rc6.json"
TZ_AR = ZoneInfo("America/Argentina/Buenos_Aires")


def snapshot_path(root=None):
    return (Path(root) if root is not None else Path(os.getenv("POROTA_VALIDATION_ROOT", "/app/data/validation"))) / SNAPSHOT_NAME


def _write_atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                prefix=".validation-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _read_raw(root):
    value = read_object(snapshot_path(root))
    return value if isinstance(value.get("milestones"), dict) else None

def _latched_rows(previous):
    if not previous or previous.get("ledger_status") != "FULLY_VERIFIED":
        return []
    return [{"milestone": code, **row} for code, row in previous["milestones"].items() if isinstance(row, dict)]


def _freshness_pulse(root=None, *, now=None, release=None):
    """Interpret the preopen publication using the producer's own session."""
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(TZ_AR).date()
    audit = read_object(snapshot_path(root).parent / "preopen_freshness_rc6.json", max_bytes=4 * 1024**2)
    observed = instant(audit.get("generated_at"))
    metrics = audit.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    try:
        expected = previous_expected_byma_session(day).isoformat()
    except (RuntimeError, ValueError):
        expected = None

    def result(status, detail, observed_at=None, bound=None):
        return dict(criterion(status, source=PREOPEN_REF, observed_at=observed_at,
                              release=bound, detail=detail, scope="PREOPEN"),
                    expected_session_date=expected, date_ar=day.isoformat(), available=False)

    if not phase_status(now, "business_day")[0]:
        return result("NOT_DUE", "Sin rueda PAPER normal en la fecha ART.")
    if (expected is None or not observed or observed > now
            or observed.astimezone(TZ_AR).time() >= BYMA_PAPER_SPOT_OPEN
            or audit.get("source") != "rc6-preopen-freshness-audit/read-only"
            or audit.get("state") not in {"READY", "DEGRADED", "UNAVAILABLE"}):
        return result("NO_VERIFICADO", "Falta un pulso de freshness preapertura con reloj acreditado.")
    # Validate the expected date against the original preopen receipt. A
    # later cutoff on the same day never replaces its previous-session target.
    observed_day = observed.astimezone(TZ_AR).date()
    try:
        target_day = previous_expected_byma_session(observed_day).isoformat()
    except (RuntimeError, ValueError):
        target_day = None
    if (not target_day or audit.get("session_date_ar") != observed_day.isoformat()
            or audit.get("expected_session_date") != target_day or metrics.get("expected_session_date") != target_day):
        return result("NO_VERIFICADO", "La sesión esperada difiere del calendario de la preapertura.")
    matching = bool(release and all(audit.get(key) == release.get(key) for key in IDENTITY)
                    and observed >= (instant(release.get("recorded_at")) or now))
    if observed_day != day or not matching:
        return {**result("STALE", "Pulso de otra rueda o de otro release.", observed),
                "expected_session_date": target_day, "date_ar": observed_day.isoformat(),
                "source_sha": audit.get("candidate_sha"), "deployment_sha": audit.get("deployment_sha")}
    target, fresh, stale = (metrics.get(key) for key in ("target_total", "fresh_total", "stale_ge90_count"))
    if (metrics.get("available") is not True or not all(type(n) is int for n in (target, fresh, stale))
            or target <= 0 or not 0 <= fresh <= target or not 0 <= stale <= target
            or audit["state"] != ("READY" if fresh == target else "DEGRADED")):
        return result("NO_VERIFICADO", "El recibo preapertura no acredita métricas válidas.", observed, release)
    depth = metrics.get("depth_counts")
    return {
        **result("VERIFICADO" if fresh == target else "DEGRADADO",
                 f"{fresh}/{target} instrumentos frescos. {stale} desactualizados con al menos 90 barras.",
                 observed, release),
        "available": True, "fresh_total": fresh, "target_total": target,
        "depth_counts": depth if isinstance(depth, dict) else {},
        "identity_key": metrics.get("identity_key"), "calendar_source": metrics.get("calendar_source"),
        "series_basis": metrics.get("series_basis"), "store_latest_date": metrics.get("store_latest_date"),
    }


def _postclose_pulse(now, db, release):
    due, reason = phase_status(now, "postclose_snapshot")
    day = now.astimezone(TZ_AR).date().isoformat()
    raw = postclose_eod_receipt(now, db_path=db) if due else {"reason": reason}
    verified = due and verified_current_source(raw, now)
    result = criterion(
        "VERIFICADO" if verified else ("PENDIENTE" if due else "NOT_DUE"),
        source=raw.get("source"), observed_at=instant(raw.get("source_success_at")) if verified else None,
        release=release, detail=raw.get("reason"), scope=raw.get("scope"),
    )
    return {**result, "expected_session_date": day, "evaluated_at": now.isoformat(),
            "observed": raw.get("verified_exact_keys") if verified else None,
            "target": raw.get("required_exact_keys") if verified else None}


def _activity_check(operational, now):
    days = operational.get("days")
    if not isinstance(days, list):
        days = []
    today = now.astimezone(TZ_AR).date()
    valid = {}
    for row in days:
        try:
            day = date.fromisoformat(row["date_ar"])
        except (KeyError, TypeError, ValueError):
            continue
        if day <= today:
            valid[day] = row
    if not valid:
        return criterion("NO_VERIFICADO", source="observer_v17.db/read-only/operational-daily",
                         detail="Falta actividad PAPER con una fecha ART válida.")
    day = max(valid)
    latest = valid[day]
    return {**criterion("OBSERVADO" if day == today else "HISTORICAL",
                        source="observer_v17.db/read-only/operational-daily", observed_at=now,
                        detail=f"{latest.get('decisions', 0)} decisiones, {latest.get('fills', 0)} fills y {latest.get('closed', 0)} cierres."),
            "session_date": day.isoformat(), "sessions_observed": len(valid)}


def _apply_daily_operational_audit(rows, *, now, root, db, release, operational, postclose=False):
    data = db.parent.parent
    m2 = rows["M2"]
    coverage = dynamic._iol_coverage(data, now=now, release=release)
    m2["context_evidence"]["iol_coverage"] = coverage
    profile = release.get("market_provider")
    ppi_catalog = coverage.get("universe_source") in {
        "PPI_EXACT_BYMA_T1_LATE_SESSION", "PPI_EXACT_BYMA_T1_WITHOUT_SETTLEMENT",
    }
    m2["context_evidence"]["market_profile"] = criterion(
        "CONFIGURADO" if release else "NO_VERIFICADO", source="deploy/CURRENT_STATE_V2.json",
        observed_at=instant(release.get("recorded_at")), release=release,
        detail=("IOL REST operativo. La procedencia de la identidad se acredita por variante."
                if profile == "IOL_REST" else
                "Perfil operativo distinto de IOL REST o sin perfil explícito publicado."),
        scope="INSTALLATION",
    )
    availability = {
        "PPI read-only": criterion("FUERA_DE_PERFIL" if profile == "IOL_REST" else "NO_VERIFICADO",
                                   source="deploy/CURRENT_STATE_V2.json" if release else None,
                                   observed_at=instant(release.get("recorded_at")), release=release,
                                   scope="INSTALLATION",
                                   detail="IOL REST es la fuente de mercado configurada." if profile == "IOL_REST" else None),
        "Contract Evidence": criterion("NO_VERIFICADO", detail="Falta el recibo contractual por variante."),
        "calendario": criterion("NO_VERIFICADO", detail="Falta la autoridad de horario por mercado, familia y plazo."),
        "instrument identity": criterion("NO_VERIFICADO",
                                         detail=("La rotación declara catálogo de PPI como procedencia. Falta el vínculo de identidad por variante."
                                                 if ppi_catalog else "Falta la procedencia de identidad por variante.")),
        "settlement": criterion("NO_VERIFICADO", detail="El plazo solicitado a IOL requiere evidencia contractual independiente."),
    }
    m2.update(criteria_evidence=availability, criteria_status={key: item["status"] for key, item in availability.items()})

    m3 = rows["M3"]
    preopen = _freshness_pulse(root, now=now, release=release)
    m3["context_evidence"]["preopen"] = preopen
    criteria = {label: criterion("NO_VERIFICADO") for label in MILESTONE_BY_CODE["M3"].exit_criteria}
    if preopen["available"]:
        criteria["freshness"] = {**preopen, "detail": f"ACCIONES y CEDEARS. {preopen['detail']}"}
        if preopen["depth_counts"]:
            criteria["depth/density"] = {**preopen, "status": "OBSERVADO",
                                         "detail": "Barras por clave exacta, por rango de profundidad."}
    if postclose:
        m3["context_evidence"]["postclose"] = _postclose_pulse(now, db, release)
    dynamic.grade(m3, criteria)
    rows["M4"]["context_evidence"]["paper_activity"] = _activity_check(operational, now)
    return rows


def refresh(root=None, *, full_verify=None, daily_audit=False):
    if full_verify is None:
        full_verify = os.getenv("POROTA_VALIDATION_FULL_VERIFY", "").strip() == "1"
    previous, error = _read_raw(root), None
    if full_verify:
        try:
            records, ledger_status = load_records(root, verify=True), "FULLY_VERIFIED"
        except (OSError, ValueError, TypeError) as exc:
            records, ledger_status, error = _latched_rows(previous), "VERIFY_ERROR", type(exc).__name__
    else:
        records, ledger_status = _latched_rows(previous), "DAILY_COMPACT"
    now = datetime.now(timezone.utc)
    rows = dynamic.evaluate(records, deep_db_check=bool(full_verify))
    if full_verify or daily_audit:
        db = Path(dynamic._db_path()).absolute()
        try:
            activity = collect_operational_daily(db_path=str(db), limit_days=30)
        except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
            activity = {"reason": type(exc).__name__}
        marker = bind_deploy(db.parent.parent, build=os.getenv("POROTA_BUILD_SHA"),
                             tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), now=now)
        _apply_daily_operational_audit(rows, now=now, root=root, db=db, release=marker, operational=activity)
    payload = {
        "schema_version": SCHEMA_VERSION, "generated_at": now.isoformat(), "source": "rc6-validation-projection-worker",
        "audit_kind": "DEEP_READ_ONLY" if full_verify else "DAILY_READ_ONLY" if daily_audit else "LIMITED_PROJECTION",
        "ledger_status": ledger_status, "ledger_error": error, "milestones": rows, "summary": dynamic.summary(rows),
        "real_money_state": "BLOCKED",
    }
    # An auxiliary probe must never replace the latest postclose campaign.
    _write_atomic(snapshot_path(root).with_name("validation_milestones_compact_rc6.json"), payload)
    return payload


def _grade_at_cut(row, *, now, published, current, release, schema):
    row = dict(row)
    status = row.get("claim_status")
    evidence = row.get("evidence_status")
    checks = row.get("criteria_evidence")
    checks = checks if isinstance(checks, dict) else {}
    evaluated = instant(row.get("evaluated_at"))
    valid_evaluation = bool(published and evaluated and evaluated <= published <= now)
    evidence_cut = min(now, evaluated or now, published or now)
    if schema < SCHEMA_VERSION:
        # Legacy grades had a row-wide timestamp which could be inherited or
        # synthesized at publication. Preserve them only as reported history.
        legacy_checks = row.get("criteria_status")
        checks = {label: criterion("NO_VERIFICADO", detail="El recibo anterior carece de reloj por criterio.")
                  for label in legacy_checks} if isinstance(legacy_checks, dict) else {}
        if row.get("milestone") in {"M2", "M3", "M4"}:
            row["observed_evidence"] = "La medición histórica carece de desglose acreditado por criterio."
    filtered = {}
    for name, check in checks.items():
        if not isinstance(check, dict):
            continue
        clock = instant(check.get("observed_at"))
        if (clock is None or clock > evidence_cut
                or check.get("source_sha") != release.get("candidate_sha")
                or check.get("deployment_sha") != release.get("deployment_sha")):
            if check.get("status") in {"VERIFICADO", "OBSERVADO", "DEGRADADO", "INCUMPLIDO"}:
                check = {**check, "status": "NO_VERIFICADO",
                         "detail": "El reloj o release acreditado difiere del recibo de campaña."}
        elif not current and check.get("status") in {"VERIFICADO", "OBSERVADO", "DEGRADADO", "INCUMPLIDO"}:
            check = {**check, "status": "STALE"}
        filtered[name] = check

    eligible = current and schema == SCHEMA_VERSION and valid_evaluation
    if not eligible:
        historical = dynamic.last_check(row) if schema == 3 or valid_evaluation else row.get("last_check")
        row.update(last_check=historical, compliance_pct=None, evidence_at=None)
        if status == "VERIFIED_CURRENT" or evidence == "CURRENT":
            row.update(claim_status="STALE", evidence_status="STALE")
            if row.get("state") in {"GREEN", "RED"}:
                row["state"] = "YELLOW"
    elif row.get("evidence_status") == "CURRENT" and filtered != checks:
        row = dynamic.grade(row, filtered, evidence_ref=row.get("evidence_ref"))
    if row.get("evidence_status") != "CURRENT":
        row.update(compliance_pct=None, evidence_at=None)
    row["criteria_evidence"] = filtered
    row["criteria_status"] = {name: check.get("status") for name, check in filtered.items()}
    context = row.get("context_evidence")
    if isinstance(context, dict):
        row["context_evidence"] = {
            name: {**item, "status": "NO_VERIFICADO" if (instant(item.get("observed_at")) or evidence_cut)
                   > evidence_cut else "STALE"}
            if item.get("status") in {"VERIFICADO", "OBSERVADO", "DEGRADADO", "PUBLISHED"}
            and (not eligible or (instant(item.get("observed_at")) or evidence_cut) > evidence_cut) else item
            for name, item in context.items() if isinstance(item, dict)
        }
    return row


def read(root=None, *, data=None, now=None):
    """Keep the last campaign and separately read bounded technical evidence."""
    now = now or datetime.now(timezone.utc)
    db = Path(dynamic._db_path()).absolute()
    data = Path(data) if data is not None else db.parent.parent
    marker = bind_deploy(data, build=os.getenv("POROTA_BUILD_SHA"),
                         tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), now=now)
    technical = technical_observations(data, dynamic._observer_evidence(db) if marker else {}, marker, now)
    value = _read_raw(root)
    day = now.astimezone(TZ_AR).date()
    business, reason = phase_status(now, "business_day")
    live = {
        "technical_evidence": technical,
        "live_preopen": _freshness_pulse(root, now=now, release=marker),
        "installed_deployment_sha": marker.get("deployment_sha"),
        "calendar_state": "SESSION" if business else reason,
        "real_money_state": "BLOCKED",
    }
    if value is None or value.get("schema_version") not in {3, SCHEMA_VERSION}:
        pending = {"M11": dynamic.policy_block({})}
        return {**live, "milestones": pending, "snapshot_status": "UNAVAILABLE", "summary": dynamic.summary(pending)}

    release = value.get("release")
    release = release if isinstance(release, dict) else {}
    published = instant(value.get("generated_at"))
    installed = instant(marker.get("recorded_at"))
    gaps = []
    if published is None or published > now or (installed and published < installed):
        gaps.append("Reloj de publicación inválido para este corte y release")
    elif published.astimezone(TZ_AR).date() != day:
        gaps.append("La publicación pertenece a otro día ART")
    if value.get("session_date") != day.isoformat():
        gaps.append("La campaña pertenece a otra rueda")
    if not business:
        gaps.append("Sin rueda PAPER normal en la fecha ART" if reason == "NON_TRADING_DAY" else "Calendario operativo sin verificar")
    if value.get("audit_kind") != "POSTCLOSE_READ_ONLY" or value.get("ledger_status") != "FULLY_VERIFIED":
        gaps.append("Falta el recibo encadenado de campaña")
    if not marker:
        gaps.append("Falta un recibo instalado vinculado a esta fuente y árbol")
    elif not release:
        gaps.append("La publicación no identifica su release")
    else:
        labels = {"candidate_sha": "fuente", "candidate_tree_sha": "árbol", "deployment_sha": "deploy",
                  "image_id": "imagen", "download_receipt_sha256": "digest del recibo"}
        mismatch = [labels[key] for key in IDENTITY if release.get(key) != marker[key]]
        if mismatch:
            gaps.append("Difieren del release instalado " + ", ".join(mismatch))
    current = not gaps
    rows = {code: _grade_at_cut({**row, "milestone": code}, now=now, published=published, current=current, release=release,
                               schema=value["schema_version"])
            for code, row in value["milestones"].items() if isinstance(row, dict)}
    rows["M11"] = dynamic.policy_block(rows.get("M11", {}))
    return {**value, **live, "milestones": rows, "summary": dynamic.summary(rows),
            "snapshot_status": "CURRENT" if current else "STALE", "freshness_reasons": gaps}
