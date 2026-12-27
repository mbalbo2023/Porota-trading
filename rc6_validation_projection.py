"""Compact read-only RC6 validation projection."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import rc6_validation_dynamic as dynamic
from em_validation_campaign_rc6 import MILESTONE_BY_CODE, load_records
from rc6_dynamic_universe.common import digest
from rc6_scheduler_snapshot import instant
from rc6_validation_runtime import IDENTITY, bind_deploy, criterion, read_object, technical_observations
from rc6_validation_review import current_review
from rc6_preopen_freshness_audit import PREOPEN_SCOPE, previous_expected_byma_session
from rc6_postclose_source_contract import observed_current_source, postclose_eod_receipt, verified_current_source
from co_market_sessions_hf6 import BYMA_PAPER_SPOT_OPEN, byma_eod_publication_floor
from scripts.rc6_source_cycle_dispatch import phase_status
from rc6_validation_operational_daily import collect as collect_operational_daily

SNAPSHOT_NAME = "validation_milestones_rc6.json"
COMPACT_NAME = "validation_milestones_compact_rc6.json"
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


def _blocked_currency_counts(audit, metrics):
    """Report the blocked join only. The producer never read OHLC for the remainder."""
    target, unresolved = metrics.get("target_total"), metrics.get("unresolved_target_total")
    if (audit["state"] != "UNAVAILABLE" or metrics.get("available") is not False
            or metrics.get("reason") != "TARGET_CURRENCY_AMBIGUOUS_OR_MISSING"
            or audit.get("scope") != list(PREOPEN_SCOPE) or audit.get("history_writes") is not False
            or any(row.get(key) != "NONE" for row in (audit, metrics)
                   for key in ("readiness_implication", "execution_price_implication"))
            or type(target) is not int or type(audit.get("target_total")) is not int
            or target != audit["target_total"] or type(unresolved) is not int or not 0 < unresolved <= target
            or any(row.get(key) is not None for row in (audit, metrics) for key in ("fresh_total", "stale_ge90_count"))
            or any(metrics.get(key) is not None for key in ("fresh_ge30", "fresh_ge90", "fresh_ge180"))
            or any(metrics.get(key) for key in ("depth_counts", "freshness_counts", "instrument_rows", "stale_ge90"))):
        return None
    return target, unresolved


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

    business, reason = phase_status(now, "business_day")
    if not business and reason != "NON_TRADING_DAY":
        return result("NO_VERIFICADO", "Calendario de mercado sin verificar.")
    if not business:
        return result("NOT_DUE", "Sin rueda PAPER normal en la fecha ART.")
    if (expected is None or not observed or observed > now
            or observed.astimezone(TZ_AR).time() >= BYMA_PAPER_SPOT_OPEN
            or audit.get("source") != "rc6-preopen-freshness-audit/read-only"
            or audit.get("state") not in ("READY", "DEGRADED", "UNAVAILABLE")):
        return result("NO_VERIFICADO", "Falta un pulso de freshness preapertura con reloj acreditado.")
    # Validate the expected date against the original preopen receipt. A
    # later cutoff on the same day never replaces its previous-session target.
    observed_day = observed.astimezone(TZ_AR).date()
    try:
        target_day = previous_expected_byma_session(observed_day).isoformat()
    except (RuntimeError, ValueError):
        target_day = None
    if not audit.get("session_date_ar") or not audit.get("expected_session_date") or not metrics.get("expected_session_date"):
        return result("NO_VERIFICADO", "Falta una fecha de sesión en el recibo de preapertura o sus métricas.")
    if (not target_day or audit.get("session_date_ar") != observed_day.isoformat()
            or audit.get("expected_session_date") != target_day or metrics.get("expected_session_date") != target_day):
        return result("NO_VERIFICADO", "La sesión esperada difiere del calendario de la preapertura.")
    matching = bool(release and all(audit.get(key) == release.get(key) for key in IDENTITY)
                    and observed >= (instant(release.get("recorded_at")) or now))
    if observed_day != day or not matching:
        return {**result("STALE", "Pulso de otra rueda o de otro release.", observed),
                "expected_session_date": target_day, "date_ar": observed_day.isoformat(),
                "source_sha": audit.get("candidate_sha"), "deployment_sha": audit.get("deployment_sha")}
    if counts := _blocked_currency_counts(audit, metrics):
        target, unresolved = counts
        remaining = target - unresolved
        detail = f"Moneda ambigua o ausente en {unresolved} de {target} claves de acciones y CEDEAR."
        if remaining:
            rest = "la clave restante" if remaining == 1 else f"las {remaining} restantes"
            detail += f" Queda sin verificar la vigencia histórica de {rest}."
        else:
            detail += " La vigencia histórica queda sin verificar."
        return {**result("NO_VERIFICADO", detail, observed, release), "reason": metrics["reason"], "fresh_total": None,
                "target_total": target, "unresolved_target_total": unresolved, "remaining_target_total": remaining}
    fields = ("target_total", "fresh_total", "stale_ge90_count")
    target, fresh, stale = (metrics.get(key) for key in fields)
    if (metrics.get("available") is not True or metrics.get("reason", "OK") != "OK"
            or "unresolved_target_total" in metrics or not all(type(n) is int for n in (target, fresh, stale))
            or any(key in audit and (type(audit[key]) is not int or audit[key] != metrics[key]) for key in fields)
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
    campaign_window, reason = phase_status(now, "postclose_snapshot")
    business, calendar_reason = phase_status(now, "business_day")
    # The source's publication clock remains valid after the campaign window.
    # Reading its receipt cannot mint a later campaign or change its cut.
    floor = byma_eod_publication_floor(now)
    due = business and (campaign_window or now >= floor)
    if not business:
        reason = calendar_reason
    elif not due:
        reason = "BYMA_EOD_PUBLICATION_FLOOR_NOT_REACHED"
    day = now.astimezone(TZ_AR).date().isoformat()
    raw = postclose_eod_receipt(now, db_path=db) if due else {"reason": reason}
    verified = due and verified_current_source(raw, now)
    native = raw.get("scope") == "NATIVE_IOL_SYMBOL_MARKET_DAILY"
    observed = due and native and observed_current_source(raw, now)
    descriptions = {
        "IOL_EOD_SOURCE_NOT_ATTESTED": "IOL no publicó un recibo de barras diarias certificadas para esta sesión. El archivo local SAMPLED tiene otro alcance.",
        "NON_TRADING_DAY": "Sin rueda PAPER normal en la fecha ART.",
        "BYMA_EOD_PUBLICATION_FLOOR_NOT_REACHED": f"La consulta diaria de cierre se habilita desde las {floor:%H:%M} ART. La publicación requiere un recibo de la fuente.",
        "NO_VERIFIED_SOURCE_RECEIPT": "Falta el recibo de publicación diaria de la fuente.",
        "IOL_NATIVE_DAILY_COHORT_OBSERVED": "IOL publicó barras diarias de la cohorte nativa por símbolo y mercado. Liquidación y densidad intradía conservan su evidencia independiente.",
        "IOL_NATIVE_DAILY_COHORT_PARTIAL": "IOL publicó una parte de la cohorte diaria nativa. Las series faltantes conservan sus motivos; esta cobertura no acredita todas las variantes de liquidación.",
        "IOL_EOD_NO_NATIVE_BAR_OBSERVED": "El productor consultó la cohorte nativa y todavía no acreditó una barra de esta sesión.",
        "IOL_EOD_SOURCE_SESSION_PENDING": "El último recibo de la fuente nativa pertenece a otra sesión.",
        "IOL_EOD_REQUIRED_COHORT_CHANGED": "Cambió la cohorte de instrumentos operados o gestionados después del recibo. Se espera la próxima publicación de esa cohorte.",
    }
    reason = raw.get("reason")
    unknown_calendar = not business and reason != "NON_TRADING_DAY"
    status = "NO_VERIFICADO" if unknown_calendar else "NOT_DUE"
    if due:
        status = "VERIFICADO" if verified else "OBSERVADO" if observed else "PENDIENTE"
    result = criterion(
        status,
        source=raw.get("source"), observed_at=instant(raw.get("source_success_at")) if verified or observed else None,
        release=({**release, "candidate_sha": raw.get("source_sha")} if native else release),
        detail="Calendario de mercado sin verificar." if unknown_calendar else descriptions.get(
            reason, "La fuente no acredita una publicación diaria vigente para este corte."),
        scope=raw.get("scope"),
    )
    count, target = ((raw.get("verified_native_series"), raw.get("required_native_series")) if native
                     else (raw.get("verified_exact_keys"), raw.get("required_exact_keys")))
    measured = (type(count) is int and type(target) is int and 0 <= count <= target and target > 0
                and raw.get("session") == day)
    return {**result, "expected_session_date": day, "evaluated_at": now.isoformat(),
            "reason": reason,
            "coverage_state": raw.get("coverage_state"), "measurement_basis": "NATIVE_SERIES" if native else "EXACT_KEYS",
            "observed": count if measured else None, "target": target if measured else None,
            **{key: raw[key] for key in ("obligatory_scope", "reference_verified_native_series", "reference_required_native_series",
                                        "reference_catalog_truncated") if key in raw}}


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
                        source="observer_v17.db/read-only/operational-daily",
                        detail=f"{latest.get('decisions', 0)} decisiones, {latest.get('fills', 0)} fills y {latest.get('closed', 0)} cierres."),
            "session_date": day.isoformat(), "sessions_observed": len(valid),
            "evaluated_at": now.isoformat()}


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
        detail=("IOL REST configurado. La procedencia de la identidad se acredita por variante."
                if profile == "IOL_REST" else
                "Perfil operativo distinto de IOL REST o sin perfil explícito publicado."),
        scope="INSTALLATION",
    )
    availability = {
        "IOL REST read-only": dynamic.iol_read_check(coverage, rows["M1"]["criteria_evidence"], release, now),
        "Contract Evidence": criterion("NO_VERIFICADO", detail="Falta el recibo contractual por variante."),
        "calendario": criterion("NO_VERIFICADO", detail="Falta la autoridad de horario por mercado, familia y plazo."),
        "instrument identity": criterion("NO_VERIFICADO",
                                         detail=("La rotación usa un catálogo histórico. Falta corroborar la identidad de cada variante con evidencia propia."
                                                 if ppi_catalog else "Falta la procedencia de identidad por variante.")),
        "settlement": criterion("NO_VERIFICADO", detail="El plazo solicitado a IOL requiere evidencia contractual independiente."),
    }
    dynamic.grade(m2, availability)

    m3 = rows["M3"]
    preopen = _freshness_pulse(root, now=now, release=release)
    m3["context_evidence"]["preopen"] = preopen
    criteria = dynamic.pending_criteria(MILESTONE_BY_CODE["M3"])
    if preopen["available"]:
        criteria["freshness"] = {**preopen, "detail": f"ACCIONES y CEDEARS. {preopen['detail']}"}
        if preopen["depth_counts"]:
            criteria["depth/density"] = {**preopen, "status": "OBSERVADO",
                                         "detail": "Barras por clave exacta, por rango de profundidad."}
    elif preopen.get("reason"):
        criteria["freshness"] = preopen
    if postclose:
        closing = _postclose_pulse(now, db, release)
        m3["context_evidence"]["postclose"] = closing
        # This exit is credited only by the external source contract, never by
        # local samples, the requested session or the time at which we read it.
        criteria["market publication provenance"] = closing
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
    marker, observer, runtime, activity = {}, None, None, None
    if full_verify or daily_audit:
        db = Path(dynamic._db_path()).absolute()
        try:
            activity = collect_operational_daily(db_path=str(db), limit_days=30)
        except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
            activity = {"reason": type(exc).__name__}
        # Read the heartbeat before choosing its evaluation cut. The daily
        # producer credits the existing measured facts; a new publication is
        # neither a new campaign nor permission to invent a current heartbeat.
        observer = dynamic._observer_evidence(db)
    now = datetime.now(timezone.utc)
    if full_verify or daily_audit:
        marker = bind_deploy(db.parent.parent, build=os.getenv("POROTA_BUILD_SHA"),
                             tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), now=now)
        runtime = technical_observations(db.parent.parent, observer, marker, now)
    rows = dynamic.evaluate(records, deep_db_check=bool(full_verify), runtime=runtime,
                            observer=observer, now=now)
    if full_verify or daily_audit:
        _apply_daily_operational_audit(rows, now=now, root=root, db=db, release=marker,
                                     operational=activity, postclose=True)
    payload = {
        "schema_version": SCHEMA_VERSION, "generated_at": datetime.now(timezone.utc).isoformat(), "source": "rc6-validation-projection-worker",
        "audit_kind": "DEEP_READ_ONLY" if full_verify else "DAILY_READ_ONLY" if daily_audit else "LIMITED_PROJECTION",
        "ledger_status": ledger_status, "ledger_error": error, "milestones": rows, "summary": dynamic.summary(rows),
        "real_money_state": "BLOCKED", "release": {key: marker.get(key) for key in IDENTITY},
    }
    # An auxiliary probe must never replace the latest postclose campaign.
    _write_atomic(snapshot_path(root).with_name(COMPACT_NAME), payload)
    return payload


def _daily_evidence(root, *, now, marker):
    """Read the existing daily producer separately from the immutable campaign.

    A maintenance run on a holiday may update measured facts and missing
    criteria, but never creates a campaign, a sign-off or a future session.
    """
    value = read_object(snapshot_path(root).with_name(COMPACT_NAME))
    stamp = instant(value.get("generated_at"))
    installed = instant(marker.get("recorded_at"))
    bound = value.get("release")
    if (not marker or not isinstance(bound, dict) or not installed or not stamp
            or not installed <= stamp <= now or stamp.astimezone(TZ_AR).date() != now.astimezone(TZ_AR).date()
            or value.get("schema_version") != SCHEMA_VERSION
            or value.get("source") != "rc6-validation-projection-worker"
            or value.get("audit_kind") not in {"DAILY_READ_ONLY", "DEEP_READ_ONLY"}
            or value.get("ledger_status") == "VERIFY_ERROR"
            or any(bound.get(key) != marker[key] for key in IDENTITY)):
        return {"status": "NO_VERIFICADO", "detail": "Falta una lectura diaria de este release y fecha ART."}
    rows = value.get("milestones")
    if not isinstance(rows, dict):
        return {"status": "NO_VERIFICADO", "detail": "La lectura diaria no publicó el contrato por hito."}
    return {"status": "OBSERVADO", "observed_at": stamp.isoformat(), "release": bound,
            "source": COMPACT_NAME,
            "milestones": {code: _grade_at_cut({**row, "milestone": code}, now=now, published=stamp,
                                               current=True, release=bound, schema=SCHEMA_VERSION,
                                               installed=installed)
                           for code, row in rows.items()
                           if code in MILESTONE_BY_CODE and code not in dynamic.FUTURE_MILESTONES
                           and isinstance(row, dict)}}


def _live_iol_evidence(data, *, now, marker):
    """Read only the collector's small receipt and stat the exact cache it covers."""
    installed = instant(marker.get("recorded_at"))
    if not installed or marker.get("market_provider") != "IOL_REST":
        return {}
    try:
        path = dynamic.iol_cache_path(data)
        receipt = read_object(path.with_name(dynamic.IOL_REVIEW), max_bytes=16 * 1024)
        expected = receipt.pop("sha256", None)
        if receipt.get("schema") != dynamic.IOL_REVIEW_SCHEMA or expected != digest(receipt):
            return {}
        cut = instant(receipt.get("evaluated_at"))
        coverage, safety = receipt["coverage"], receipt["safety"]
        published = instant(coverage.get("observed_at")) if isinstance(coverage, dict) else None
        if (receipt.get("entry_authority") is not False or not isinstance(safety, dict)
                or receipt.get("release") != {k: marker[k] for k in IDENTITY}
                or not published or not cut or not installed <= published <= cut <= now
                or published.astimezone(TZ_AR).date() != now.astimezone(TZ_AR).date()
                or receipt.get("publication") != dynamic.iol_cache_identity(path)):
            return {}
    except (KeyError, OSError, TypeError, ValueError, OverflowError, RecursionError):
        return {}
    return {"M1": {"criteria_evidence": safety},
            "M2": {"evaluated_at": cut.isoformat(), "context_evidence": {"iol_coverage": coverage}}}


def _grade_at_cut(row, *, now, published, current, release, schema, installed=None):
    row = dict(row)
    status = row.get("claim_status")
    evidence = row.get("evidence_status")
    checks = row.get("criteria_evidence")
    checks = checks if isinstance(checks, dict) else {}
    evaluated = instant(row.get("evaluated_at"))
    valid_evaluation = bool(published and evaluated and evaluated <= published <= now
                            and (not current or not installed or installed <= evaluated)
                            and (not current or evaluated.astimezone(TZ_AR).date() == now.astimezone(TZ_AR).date()))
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
        if (not valid_evaluation or clock is None or clock > evidence_cut or (current and installed and clock < installed)
                or not isinstance(check.get("source"), str) or not check["source"].strip()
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
    elif evidence == "CURRENT" or status == "VERIFIED_CURRENT" or row.get("state") == "GREEN":
        # A cached percentage, even on a correctly bound snapshot, is not
        # authority. Recompute against the complete required set on every read.
        row = dynamic.grade(row, filtered, evidence_ref=row.get("evidence_ref"))
        filtered = row["criteria_evidence"]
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
    db = Path(dynamic._db_path()).absolute()
    data = Path(data) if data is not None else db.parent.parent
    marker = bind_deploy(data, build=os.getenv("POROTA_BUILD_SHA"),
                         tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), now=now or datetime.now(timezone.utc))
    observer = dynamic._observer_evidence(db) if marker else {}
    # A live heartbeat may advance during SQLite reads. Explicit replay cuts stay pinned.
    now = now or datetime.now(timezone.utc)
    technical = technical_observations(data, observer, marker, now)
    value = _read_raw(root)
    day = now.astimezone(TZ_AR).date()
    business, reason = phase_status(now, "business_day")
    live = {
        "technical_evidence": technical,
        "live_iol": _live_iol_evidence(data, now=now, marker=marker),
        "live_preopen": _freshness_pulse(root, now=now, release=marker),
        "live_postclose": _postclose_pulse(now, db, marker) if marker.get("market_provider") == "IOL_REST" else None,
        "daily_evidence": _daily_evidence(root, now=now, marker=marker),
        "installed_deployment_sha": marker.get("deployment_sha"),
        "calendar_state": "SESSION" if business else reason,
        "real_money_state": "BLOCKED",
    }
    if value is None or value.get("schema_version") not in {3, SCHEMA_VERSION}:
        pending = {code: dynamic.policy_block({"milestone": code}) for code in dynamic.FUTURE_MILESTONES}
        return {**live, "milestones": pending, "snapshot_status": "UNAVAILABLE", "summary": dynamic.summary(pending),
                "current_review": current_review(live, {}, marker, now, db)}

    release = value.get("release")
    release = release if isinstance(release, dict) else {}
    published = instant(value.get("generated_at"))
    installed = instant(marker.get("recorded_at"))
    gaps = []
    if published is None:
        gaps.append("Falta un reloj válido de publicación de la campaña")
    elif published > now:
        gaps.append("La publicación de la campaña es posterior al corte")
    elif installed and published < installed:
        gaps.append("Campaña de release anterior" if release.get("deployment_sha") and
                    release["deployment_sha"] != marker.get("deployment_sha") else
                    "La campaña se publicó antes de instalar este release")
    if published is not None and published.astimezone(TZ_AR).date() != day:
        gaps.append("La publicación pertenece a otro día ART")
    if value.get("session_date") != day.isoformat():
        gaps.append("La campaña pertenece a otra rueda")
    if not business:
        gaps.append("Sin rueda PAPER normal en la fecha ART" if reason == "NON_TRADING_DAY" else "Calendario operativo sin verificar")
    if (value.get("audit_kind") != "POSTCLOSE_READ_ONLY" or value.get("ledger_status") != "FULLY_VERIFIED"
            or value.get("source") != "rc6-validation-projection-worker"
            or not re.fullmatch(r"[0-9a-f]{64}", str(value.get("ledger_head_sha256") or ""))
            or any(not isinstance(value["milestones"].get(code), dict) for code in MILESTONE_BY_CODE)):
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
                               schema=value["schema_version"], installed=installed)
            for code, row in value["milestones"].items() if isinstance(row, dict)}
    for code in dynamic.FUTURE_MILESTONES:
        rows[code] = dynamic.policy_block({**rows.get(code, {}), "milestone": code})
    return {**value, **live, "milestones": rows, "summary": dynamic.summary(rows),
            "current_review": current_review(live, rows if current else {}, marker, now, db),
            "snapshot_status": "CURRENT" if current else "STALE", "freshness_reasons": gaps}
