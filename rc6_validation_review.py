"""Point-in-time assessment alongside, never in place of, the closing ledger.

The dashboard reads a bound deployment, the technical observations made at
this cut and each session producer independently. Nothing here writes to the
campaign, claims an operator sign-off or changes the trading guard.
"""
from __future__ import annotations

from em_validation_campaign_rc6 import MILESTONES
from rc6_scheduler_snapshot import instant
from rc6_validation_runtime import criterion
import rc6_validation_dynamic as dynamic

# Implementation describes the installed mechanism. It is deliberately
# independent of acceptance of its outputs, the business day and the ledger.
_IMPLEMENTATION = {
    "M0": ("IMPLEMENTED", "Se leen el postflight, la capacidad y los timers. Restaurar un respaldo requiere su propio ensayo."),
    "M1": ("IMPLEMENTED", "Se contrastan el modo de instalación, el guard, el contador y el pulso del observer."),
    "M2": ("IN_PROGRESS", "IOL REST es la fuente operativa. El inventario histórico preserva su origen. La lectura, la identidad y los términos se acreditan por separado."),
    "M3": ("IMPLEMENTED", "La preapertura y la publicación de cierre tienen relojes independientes. Las muestras locales no certifican la fuente."),
    "M4": ("IN_PROGRESS", "SQLite registra aperturas, cierres y ejecuciones. La estabilidad exige conciliar más de una rueda."),
    "M5": ("IN_PROGRESS", "Hay conciliación retrospectiva de posiciones y costos. La trayectoria y el libro de cada ejecución requieren sus propios recibos."),
    "M6": ("IN_PROGRESS", "Forward Lab v2 incluye partición temporal, exclusión por símbolo y remuestreo por rueda. Son métodos implementados, sin inferencia de rentabilidad."),
    "M7": ("IN_PROGRESS", "Hay control del programador del host. Una prueba del navegador no acredita uso de la tablet, Voice Access ni recepción de alertas."),
    "M8": ("IMPLEMENTED", "El informe de cierre publica resultados y propuestas de lecciones. La firma humana se comprueba aparte."),
    "M9": ("UNKNOWN", "El cierre de hallazgos y el consenso requieren una revisión independiente del mismo candidato."),
}


def _current_check(check, marker, now, origin, fallback):
    if not isinstance(check, dict) or not isinstance(check.get("status"), str):
        return {**fallback, "review_source": "UNAVAILABLE"}
    status = check["status"]
    measured = status in {"VERIFICADO", "DEGRADADO", "INCUMPLIDO", "OBSERVADO", "PUBLISHED"}
    # A bound preopen diagnostic identifies the source of a missing
    # measurement. It keeps NO_VERIFICADO and grants no criterion credit.
    diagnostic = (origin == "LIVE_SESSION" and status == "NO_VERIFICADO" and check.get("scope") == "PREOPEN"
                  and check.get("reason") == "TARGET_CURRENCY_AMBIGUOUS_OR_MISSING")
    if measured or diagnostic:
        clock, installed = instant(check.get("observed_at")), instant(marker.get("recorded_at"))
        if (not clock or not installed or not installed <= clock <= now
                or not isinstance(check.get("source"), str) or not check["source"].strip()
                or check.get("source_sha") != marker.get("candidate_sha")
                or check.get("deployment_sha") != marker.get("deployment_sha")):
            return {**fallback, "review_source": "UNAVAILABLE",
                    "detail": "La fuente, el reloj o la versión del recibo no concilian con la instalación."}
    if status == "NO_VERIFICADO" and not diagnostic:
        return {**check, "review_source": "UNAVAILABLE", "detail": check.get("detail") or fallback["detail"]}
    return {**check, "review_source": origin}


def _catalog_observation(db, now, marker):
    """Use only the published bounded summary. Its scope never proves all exits."""
    from rc6_iol_reference_inventory import SUMMARY, family_catalog_assessments

    installed = instant(marker.get("recorded_at"))
    if not installed or marker.get("market_provider") != "IOL_REST":
        return {}
    groups = family_catalog_assessments(db, now)
    if not groups:
        return {}
    checked = sum(row["checked"] for row in groups.values())
    confirmed = sum(row["corroborated"] for row in groups.values())
    contracts = sum(row["contract_verified"] for row in groups.values())
    stamp = instant(next(iter(groups.values()))["assessment_at"])
    if not checked or not stamp or stamp > now:
        return {}
    latest = max((when for group in groups.values()
                  if (when := instant(group.get("source_as_of"))) is not None), default=None)
    source_time = (f"Última ficha de origen {latest.isoformat()}." if latest
                   else "Sin reloj confirmado de la ficha de origen.")
    # The file has its own assessment clock and hash but no deployment
    # binding. Preserve that distinction. It cannot supply a grade.
    source = "market/" + SUMMARY
    if stamp < installed:
        # The deployment collector can finish before the installation marker
        # exists. Preserve its real clock without attributing it to the release.
        return {"catalog_before_install": criterion(
            "HISTORICAL", source=source, observed_at=stamp, scope="CATALOG_REVIEW",
            detail=f"Evaluación anterior a la instalación. Identidad corroborada en {confirmed} de {checked} "
                   f"variantes y contrato estático en {contracts}. {source_time} Sin crédito para M2.")}
    return {name: criterion("OBSERVADO", source=source, observed_at=stamp,
                            release={"candidate_sha": marker.get("candidate_sha")},
                            detail=f"{count} de {checked} variantes revisadas con {text}. "
                                   f"{source_time} Evaluación estática sin recibo del despliegue.", scope="CATALOG_REVIEW")
            for name, count, text in (("instrument identity", confirmed, "identidad corroborada"),
                                      ("Contract Evidence", contracts, "contrato estático verificado"))}


def _iol_cut(live, campaign, daily):
    # Keep the publication and its own M1 proof together. A morning
    # compact, an intraday collector and a close may all run the same day.
    origin, selected = "DAILY", daily
    for name, source in (("CAMPAIGN", campaign), ("LIVE_SESSION", live.get("live_iol") or {})):
        current = instant(selected.get("M2", {}).get("evaluated_at"))
        offered = instant(source.get("M2", {}).get("evaluated_at"))
        # A later computation of an old cache can mask the live receipt of
        # its replacement. Compare publication clocks when both exist. Never
        # carry safety from a previous publication or prefer a passing grade.
        if name == "LIVE_SESSION" and current and offered:
            prior = (selected.get("M2", {}).get("context_evidence") or {}).get("iol_coverage") or {}
            latest = (source.get("M2", {}).get("context_evidence") or {}).get("iol_coverage") or {}
            if isinstance(prior, dict) and isinstance(latest, dict):
                left, right = instant(prior.get("observed_at")), instant(latest.get("observed_at"))
                if left and right and left <= current and right <= offered and left != right:
                    current, offered = left, right
        if offered and (not current or offered > current):
            origin, selected = name, source
    return origin, selected


def _review_checks(code, technical, live, campaign):
    # Do not union green cells from different cuts. Runtime safety and the
    # host timer must be checked again even when today's compact was green.
    if code in {"M0", "M1", "M7"}:
        return "RUNTIME", technical.get(code, {})
    if code == "M3":
        pre = live.get("live_preopen") or {}
        post = live.get("live_postclose")
        checks = {"freshness": pre}
        if pre.get("available") and pre.get("depth_counts"):
            checks["depth/density"] = {**pre, "status": "OBSERVADO",
                                       "detail": "Distribución de barras de preapertura por clave."}
        if post:
            checks["market publication provenance"] = post
        return "LIVE_SESSION", checks
    return "CAMPAIGN", campaign.get(code, {}).get("criteria_evidence", {})


def current_review(live, campaign, marker, now, db):
    """Read-only verdict at one instant. No replay, trading, ledger or approval."""
    technical = live["technical_evidence"]
    audit = live.get("daily_evidence") or {}
    daily = audit.get("milestones", {}) if audit.get("status") == "OBSERVADO" else {}
    rows = {}
    for definition in MILESTONES:
        code = definition.code
        row = {"milestone": code, "objective": definition.goal, "owner": "POROTA",
               "evaluated_at": now.isoformat(), "context_evidence": {}}
        if code in dynamic.FUTURE_MILESTONES:
            rows[code] = dynamic.policy_block({**row, "verified_count": 0, "required_count": 0,
                                             "implementation_status": "UNKNOWN",
                                             "implementation_detail": "Fuera del alcance PAPER/SHADOW."})
            continue
        implementation, detail = _IMPLEMENTATION[code]
        row.update(implementation_status=implementation if marker else "UNKNOWN",
                   implementation_detail=detail if marker else "Falta vincular la instalación con esta versión.")
        if code == "M2":
            origin, source = _iol_cut(live, campaign, daily)
            offered = source.get(code, {}).get("criteria_evidence", {})
        else:
            origin, offered = _review_checks(code, technical, live, campaign)
        missing = dynamic.pending_criteria(definition)
        checks = {name: _current_check(offered.get(name), marker, now, origin, fallback)
                  for name, fallback in missing.items()}
        if code == "M2":
            # A live M1 cannot repair an unverified guard at publication,
            # and an earlier safety receipt cannot replace the current one.
            context = source.get(code, {}).get("context_evidence") or {}
            coverage = context.get("iol_coverage") or {}
            at_cut = source.get("M1", {}).get("criteria_evidence") or {}
            evaluated = instant(source.get(code, {}).get("evaluated_at"))
            check = dynamic.iol_read_check(coverage, at_cut, marker, min(now, evaluated or now))
            if check["status"] == "VERIFICADO":
                check = dynamic.iol_read_check(coverage, technical.get("M1"), marker, now)
            checks["IOL REST read-only"] = _current_check(check, marker, now, origin, missing["IOL REST read-only"])
            if coverage:
                row["context_evidence"]["iol_coverage"] = coverage
            for name, context in _catalog_observation(db, now, marker).items():
                if name == "catalog_before_install":
                    row["context_evidence"][name] = context
                elif checks[name]["status"] == "NO_VERIFICADO":
                    checks[name] = {**context, "review_source": "CATALOG"}
        if code == "M4":
            activity = (daily.get("M4", {}).get("context_evidence") or {}).get("paper_activity")
            if isinstance(activity, dict):
                row["context_evidence"]["paper_activity"] = dict(activity)
        dynamic.grade(row, checks)
        verified = row["verified_count"]
        if row["evidence_status"] != "CURRENT":
            row["compliance_pct"] = None
            row["work_status"] = "PENDING"
        missing_details = [check.get("detail") or missing[name]["detail"] for name, check in checks.items()
                           if check["status"] != "VERIFICADO"]
        row["observed_evidence"] = (f"{verified} de {len(checks)} criterios acreditados al corte."
                                    if verified else "Ningún criterio acreditado al corte.")
        row["deviation"] = " ".join(dict.fromkeys(missing_details)) or "Sin brechas en los criterios revisados."
        row["next_action"] = (missing_details[0] if missing_details else
                              "Mantener la verificación de los controles en cada lectura.")
        rows[code] = row
    return {"evaluated_at": now.isoformat(), "summary": dynamic.summary(rows), "milestones": rows,
            "deployment_sha": marker.get("deployment_sha"), "source_sha": marker.get("candidate_sha"),
            "campaign_modified": False, "entry_authority": False}
