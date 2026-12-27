"""Operator view of the daily campaign and its published PAPER evidence."""
from em_validation_campaign_rc6 import MILESTONES
import ez_iol_shadow_validation_view_rc6 as iol
import rc6_validation_projection as projection
from scripts.rc6_source_cycle_dispatch import next_postclose_window

from .components import clock_text, definition_list, e, fields, metric, notice, operator_text, sanitized, table
from .projection import Page
from .views_analytics import _action4_card


CLAIMS = {
    "VERIFIED_CURRENT": "Verificado al corte",
    "VERIFIED_HISTORICAL": "Verificado histórico",
    "STALE": "Evidencia vencida",
    "PENDING": "Pendiente",
    "BLOCKED_BY_POLICY": "Bloqueado por política",
}
PAPER = tuple(m for m in MILESTONES if m.code not in projection.dynamic.FUTURE_MILESTONES)
IMPLEMENTATION = {"IMPLEMENTED": "Implementado", "IN_PROGRESS": "En desarrollo",
                  "NOT_IMPLEMENTED": "Sin implementar", "UNKNOWN": "Sin constancia de implementación"}
WORK = {"COMPLETED": "Completado en ese corte", "IN_PROGRESS": "En curso", "PENDING": "Pendiente",
        "BLOCKED": "Bloqueado por política", "UNKNOWN": "Sin constancia de trabajo"}
REVIEW_SOURCES = {"RUNTIME": "Instalación o estado operativo", "DAILY": "Lectura diaria",
                  "CAMPAIGN": "Campaña de poscierre", "LIVE_SESSION": "Fuente de la rueda consultada",
                  "CATALOG": "Evaluación de catálogo sin certificación de versión",
                  "UNAVAILABLE": "Sin recibo vigente"}
REVIEW_LABELS = {
    "VERIFIED_CURRENT": ("pass", "✓", "Cumplido al corte"),
    "PARTIAL": ("warm", "◇", "Acreditación parcial"),
    "FAILED": ("blocked", "!", "Incumplimiento detectado"),
    "PENDING": ("unknown", "·", "Sin criterios acreditados al corte"),
    "UNAVAILABLE": ("unknown", "·", "Revisión actual sin acreditar"),
    "BLOCKED_BY_POLICY": ("blocked", "!", "Bloqueado por política"),
}
CRITERIA = {
    "backups/restore": "Copias y restauración", "timers": "Programación del servidor",
    "restart behavior": "Arranque y continuidad", "order routing blocked": "Bloqueo de órdenes reales",
    "Contract Evidence": "Evidencia contractual", "IOL REST read-only": "IOL REST · lectura de mercado sin órdenes",
    "PPI read-only": "Fuente histórica anterior · sin crédito para la lectura IOL",
    "instrument identity": "Identidad del instrumento", "settlement": "Liquidación",
    "freshness": "Vigencia", "depth/density": "Profundidad y densidad de barras",
    "sampled semantics": "Muestras y barras certificadas", "no lookahead": "Datos disponibles al decidir",
    "market publication provenance": "Procedencia de la publicación diaria de mercado",
    "A3/PPI provenance": "Procedencia histórica de la publicación anterior", "multiple sessions": "Estabilidad entre ruedas",
    "no anomalous restarts": "Continuidad sin reinicios anómalos", "daily reconciliation": "Conciliación diaria",
    "useful alerts": "Alertas resueltas", "bid/ask": "Puntas de compra y venta", "exits": "Salidas",
    "fees/slippage": "Costos y deslizamiento", "MFE/MAE measured": "Recorrido favorable y adverso",
    "block bootstrap by trading day": "Remuestreo por rueda", "cohorts": "Cohortes",
    "leave-outs": "Pruebas de exclusión", "multiple testing/DSR": "Control de pruebas múltiples y DSR",
    "scheduler host truth": "Programación verificada en el servidor", "daily objectives": "Objetivos de la rueda",
    "results": "Resultados", "lessons": "Lecciones", "daily sign-off": "Firma de revisión diaria",
    "audit findings closed": "Cierre de hallazgos", "consensus": "Consenso independiente",
    "evidence links": "Vínculos de evidencia", "no unresolved P0": "Sin incidentes críticos abiertos",
    "new governance project": "Proyecto de gobernanza", "permissions": "Permisos", "limits": "Límites",
    "kill switch": "Interrupción de emergencia", "human authorization": "Autorización humana",
    "explicit future authorization": "Autorización futura explícita", "all prior gates GREEN": "Controles previos aprobados",
    "separate real-money architecture": "Arquitectura independiente para dinero real",
}
DETAIL = fields(
    "observed_evidence|Observación de campaña;deviation|Brecha de esa campaña;blocker|Bloqueante de la campaña;"
    "next_action|Acción indicada en la campaña;implementation_status|Implementación declarada en campaña;"
    "work_status|Trabajo registrado en campaña;evidence_status|Estado del recibo de campaña;"
    "evidence_ref|Referencia;evaluated_at|Evaluación de campaña|time;owner|Responsable;"
    "campaign_session|Rueda de este recibo;campaign_release|Release del recibo;campaign_scope|Vigencia del recibo;"
    "next_window|Siguiente ventana programada"
)


EVIDENCE_LABELS = {
    "VERIFICADO": "Verificado",
    "OBSERVADO": "Observado",
    "STALE": "Evidencia vencida",
    "DEGRADADO": "Degradado",
    "INCUMPLIDO": "Incumplido",
    "PENDIENTE": "Pendiente",
    "CONFIGURADO": "Configurado",
    "PUBLISHED": "Informe emitido",
    "SUSPENDIDO_POR_OPERADOR": "Suspendido por el operador",
    "NOT_DUE": "Aún no exigible",
    "HISTORICAL": "Histórico",
    "PARCIAL": "Parcial",
    "FUERA_DE_PERFIL": "Fuera del perfil operativo",
}
CONTEXT_LABELS = {
    "iol_coverage": "Cobertura de la rotación IOL SHADOW",
    "catalog_before_install": "Evaluación de catálogo anterior a la instalación",
    "market_profile": "Perfil de mercado instalado",
    "preopen": "Preapertura de históricos",
    "postclose": "Publicación de la fuente al cierre",
    "paper_activity": "Actividad atribuida a ruedas PAPER",
    "action4_report": "Informe Action 4",
    "daily_review": "Revisión de la rueda",
}
SCOPES = {"LOCAL_RUNTIME": "Lectura local de runtime", "INSTALLATION": "Al instalar el release",
          "CATALOG_REVIEW": "Revisión de fichas del catálogo",
          "POLICY": "Política", "IOL_SHADOW": "IOL SHADOW", "PREOPEN": "Preapertura",
          "IOL_CERTIFIED_DAILY_PUBLICATION": "Publicación diaria certificada de IOL",
          "NATIVE_IOL_SYMBOL_MARKET_DAILY": "Series diarias nativas IOL por símbolo y mercado; liquidación sin publicar",
          "BOUNDED_PPI_FULL_KEY_HISTORY_BATCH_ONLY": "Lote acotado de históricos PPI por clave exacta"}


def _iol_gaps(check):
    """Use the producer's disjoint counts. Older receipts only explain part of the total."""
    labels = {"PREVIOUS": "anteriores a la generación o fecha de publicación", "ABSENT": "sin fila",
              "DUPLICATE": "con clave duplicada", "SOURCE": "con otro origen",
              "CAPTURE_CLOCK": "sin reloj de captura válido", "UNAVAILABLE": "sin respuesta disponible",
              "SOURCE_CLOCK": "sin reloj de origen válido", "PRICE": "sin precio válido",
              "IDENTITY": "sin identidad acreditada"}
    total = check.get("missing_keys")
    if type(total) is not int or total < 0:
        return "Falta el total de solicitudes sin observación válida."
    groups = check.get("missing_by_reason")
    if "missing_by_reason" not in check:
        groups = {"PREVIOUS": check.get("previous_keys", 0), "DUPLICATE": check.get("ambiguous_keys", 0),
                  "IDENTITY": check.get("unresolved_keys", 0)}
    if (not projection.dynamic.iol_exclusions_reconcile(check)
            or not isinstance(groups, dict) or not groups.keys() <= labels.keys()
            or any(type(n) is not int or n < 0 for n in groups.values()) or sum(groups.values()) > total):
        return "El desglose de causas no concilia con el total de solicitudes pendientes."
    summary = [f"{total} sin observación válida"]
    summary.extend(f"{groups[key]} {label}" for key, label in labels.items() if groups.get(key))
    failed = check.get("previous_refresh_failed_keys")
    if failed is not None and groups.get("PREVIOUS") and check.get("status") == "OBSERVADO":
        summary.append(f"De las anteriores, {failed} con actualización fallida registrada "
                       "en la misma generación y fecha ART de publicación")
    remaining = total - sum(groups.values())
    if remaining:
        summary.append(f"{remaining} sin desglose en este recibo")
    return " · ".join(summary)


def _evidence_item(name, check, kind, *, key=None):
    check = check if isinstance(check, dict) else {}
    status = check.get("status") or "NO_VERIFICADO"
    source, clock = check.get("source"), check.get("observed_at")
    sha, deploy = check.get("source_sha"), check.get("deployment_sha")
    note = check.get("detail")
    if status == "NO_VERIFICADO":
        if not note:
            note = ("Falta el recibo técnico para acreditar este criterio."
                    if kind == "technical-criterion" else "Falta un recibo para acreditar este criterio.")
        fields_html = [note]
    else:
        fields_html = [EVIDENCE_LABELS.get(status, status), note]
    if kind == "review-criterion":
        fields_html.append(REVIEW_SOURCES.get(check.get("review_source"), "Sin origen acreditado"))
    expected = check.get("expected_session_date")
    if expected:
        fields_html.append(f"Sesión esperada {expected}")
    if check.get("date_ar"):
        fields_html.append(f"Pulso de rueda {check['date_ar']}")
    if check.get("session_date"):
        fields_html.append(f"Última rueda observada {check['session_date']}")
    if type(check.get("sessions_observed")) is int:
        fields_html.append(f"{check['sessions_observed']} sesiones observadas")
    if type(check.get("observed")) is int and type(check.get("target")) is int:
        units = ("solicitudes con observación válida" if key == "iol_coverage" else
                 "series diarias nativas observadas" if check.get("measurement_basis") == "NATIVE_SERIES" else "claves acreditadas")
        fields_html.append(f"{check['observed']}/{check['target']} {units}")
    if check.get("obligatory_scope") == "OPERATED_OR_MANAGED_COMPLETED_SESSION":
        fields_html.append("Cohorte requerida: instrumentos operados o gestionados en la rueda indicada")
    reference, reference_target = check.get("reference_verified_native_series"), check.get("reference_required_native_series")
    if type(reference) is int and type(reference_target) is int:
        fields_html.append(f"Extensión de catálogo independiente: {reference}/{reference_target} series observadas")
    if check.get("reference_catalog_truncated") is True:
        fields_html.append("La extensión del catálogo excede el límite de esta consulta")
    if isinstance(check.get("depth_counts"), dict):
        fields_html.append(", ".join(f"{key} {value}" for key, value in check["depth_counts"].items()))
    if check.get("evaluated_at"):
        fields_html.append(f"Evaluación {clock_text(check['evaluated_at'])}")
    if check.get("previous_observed_at"):
        fields_html.append(f"Cierre anterior {clock_text(check['previous_observed_at'])}")
        if check.get("previous_report"):
            fields_html.append(f"Informe anterior {check['previous_report']}")
    if kind.endswith("context") and key == "iol_coverage" and type(check.get("target")) is int:
        fields_html.extend((_iol_gaps(check),
                            f"{check['extra_keys']} claves fuera de alcance" if type(check.get('extra_keys')) is int else None,
                            f"Generación {check.get('generation', '')} desde {clock_text(check.get('generation_started_at'))}",
                            check.get("universe_source")))
    scope = check.get("scope")
    fields_html.extend((SCOPES.get(scope, scope), f"Fuente {source}" if source else None,
                        clock_text(clock) if clock else (
                            "Falta el reloj de la observación" if status in {"VERIFICADO", "INCUMPLIDO", "STALE"} else None),
                        f"SHA de fuente {sha}" if sha else None,
                        f"SHA de deploy {deploy}" if deploy else None))
    fields_text = " · ".join(operator_text(sanitized(value)) for value in fields_html if value)
    measurement_attrs = "".join(
        f" data-{name.replace('_', '-')}='{e(check[name])}'"
        for name in ("observed", "target", "missing_keys", "extra_keys", "previous_keys", "ambiguous_keys",
                     "target_total", "unresolved_target_total", "remaining_target_total",
                     "unresolved_keys", "generation", "generation_started_at", "evaluated_at",
                     "session_date", "date_ar", "expected_session_date", "reference_verified_native_series",
                     "reference_required_native_series", "review_source", "previous_observed_at")
        if check.get(name) is not None and isinstance(check[name], (str, int)))
    return (f"<div data-evidence-kind='{e(kind)}' data-criterion='{e(key or name)}'"
            f" data-status='{e(status)}' data-observed-at='{e(clock or '')}' data-source='{e(source or '')}'"
            f" data-source-sha='{e(sha or '')}' data-deployment-sha='{e(deploy or '')}'{measurement_attrs}>"
            f"<dt>{e(name)}</dt><dd>{e(fields_text)}</dd></div>")


def _evidence_section(title, checks, kind):
    if not checks:
        return ""
    return f"<h4>{e(title)}</h4><dl class='facts'>" + "".join(
        _evidence_item(CONTEXT_LABELS.get(key, key) if kind.endswith("context") else CRITERIA.get(key, key),
                       check, kind, key=key) for key, check in checks.items()) + "</dl>"


def _last_check_html(checked):
    if not isinstance(checked, dict):
        return ""
    pct = checked.get("compliance_pct")
    columns = fields(
        "compliance_pct|Porcentaje histórico;session_date|Rueda del chequeo;"
        "evidence_at|Reloj del chequeo|time;evaluated_at|Evaluación histórica|time;"
        "source|Referencia histórica;source_sha|SHA de fuente;deployment_sha|SHA de deploy;"
        "observation|Observación histórica"
    )
    return ("<h4>Última medición histórica</h4>" + definition_list(checked, tuple(
        col for col in columns if checked.get(col.key) not in (None, "")))
            + _evidence_section("Fuentes y criterios de ese chequeo", checked.get("criteria") or {}, "historical-criterion")
            if type(pct) is int else "")


def _review_at_cut(snapshot, now):
    """Show only producer-attested exits. A legacy grade cannot fill a missing live criterion."""
    review = snapshot.get("current_review") or {}
    stamp = projection.instant(review.get("evaluated_at"))
    deployment = snapshot.get("installed_deployment_sha")
    rows = review.get("milestones") if (stamp and stamp <= now and review.get("entry_authority") is False
                                        and review.get("campaign_modified") is False) else {}
    result = {}
    for milestone in MILESTONES:
        code = milestone.code
        if code in projection.dynamic.FUTURE_MILESTONES:
            result[code] = {"status": "BLOCKED_BY_POLICY", "verified": 0,
                            "reason": projection.dynamic.policy_block({"milestone": code})["observed_evidence"]}
            continue
        row = rows.get(code) if isinstance(rows, dict) else None
        if not isinstance(row, dict) or not isinstance(row.get("criteria_evidence"), dict):
            result[code] = {"status": "UNAVAILABLE", "verified": 0,
                            "reason": "Falta la revisión actual por criterio del release instalado."}
            continue
        pending = projection.dynamic.pending_criteria(milestone)
        checks = {name: row["criteria_evidence"].get(name) or pending[name] for name in milestone.exit_criteria}
        gaps = {}
        for name, check in checks.items():
            observed = projection.instant(check.get("observed_at"))
            status = check.get("status")
            if status == "VERIFICADO":
                if (check.get("review_source") in {"DAILY", "RUNTIME", "CAMPAIGN", "LIVE_SESSION"}
                        and (code != "M1" or check["review_source"] == "RUNTIME")
                        and check.get("source") and check.get("source_sha") == review.get("source_sha")
                        and check.get("source_sha") and deployment
                        and check.get("deployment_sha") == deployment == review.get("deployment_sha")
                        and observed and observed <= stamp):
                    continue
                gaps[name] = "Falta vincular la fuente, el reloj o el despliegue al corte actual."
                checks[name] = {**check, "status": "NO_VERIFICADO", "detail": gaps[name],
                                "review_source": "UNAVAILABLE"}
            else:
                explanation = check.get("detail") or pending[name]["detail"]
                label = EVIDENCE_LABELS.get(status)
                gaps[name] = f"{label} · {explanation}" if label else explanation
        n = len(checks) - len(gaps)
        if any(c.get("status") == "INCUMPLIDO" for c in checks.values()):
            status = "FAILED"
        elif gaps:
            status = "PARTIAL" if n else "PENDING"
        elif (row.get("claim_status") == "VERIFIED_CURRENT" and row.get("state") == "GREEN"
              and row.get("evidence_status") == "CURRENT" and row.get("work_status") == "COMPLETED"
              and row.get("verified_count") == row.get("required_count") == n):
            status = "VERIFIED_CURRENT"
        else:
            status = "UNAVAILABLE"
        if gaps:
            priority = ("INCUMPLIDO", "DEGRADADO", "STALE")
            first = next((k for state in priority for k in gaps if checks[k].get("status") == state), next(iter(gaps)))
            reason = CRITERIA.get(first, first) + " · " + gaps[first]
        else:
            reason = ("Todos los criterios tienen evidencia atribuida en este corte."
                      if status == "VERIFIED_CURRENT" else "El productor no acredita el cierre de este hito en el corte actual.")
        result[code] = {"status": status, "verified": n, "reason": reason, "checks": checks,
                        "review_at": review.get("evaluated_at"),
                        "implementation": IMPLEMENTATION.get(row.get("implementation_status"), IMPLEMENTATION["UNKNOWN"]),
                        "implementation_detail": row.get("implementation_detail"),
                        "context": row.get("context_evidence") or {},
                        "gaps": ", ".join(CRITERIA.get(k, k) for k in gaps) or reason}
    return result


def _progress(code, review, required):
    status = review["status"]
    tone, icon, text = REVIEW_LABELS[status]
    badge = (f"<span class='badge badge-{tone}' data-review-state='{status}'>"
             f"<span aria-hidden='true'>{icon}</span> {e(text)}</span>")
    if status == "BLOCKED_BY_POLICY":
        count = " · Fuera del avance PAPER"
    elif not review.get("checks"):
        count = ""
    else:
        count = (f" · {review['verified']}/{required} criterios acreditados"
                 + (f" · revisión {e(clock_text(review['review_at']))}" if review.get("review_at") else ""))
    return (f"<p data-review-progress='{code}'>{badge}{count}</p>"
            f"<p data-review-reason='{code}'>{e(operator_text(sanitized(review['reason'])))}</p>")


def _campaign_facts(row, context, milestone):
    if milestone.code in projection.dynamic.FUTURE_MILESTONES:
        return ""
    facts = {**row, **context}
    # Old snapshots also serialized criterion identifiers in the blocker.
    # Translate only labels on this display copy. Keep the signed row intact.
    prior = {"M2": "PPI read-only", "M3": "A3/PPI provenance"}.get(milestone.code)
    if prior and prior in (row.get("criteria_evidence") or {}):
        for field in ("blocker", "deviation", "observed_evidence", "next_action"):
            if isinstance(facts.get(field), str):
                facts[field] = facts[field].replace(prior, CRITERIA[prior])
    facts["implementation_status"] = IMPLEMENTATION.get(row.get("implementation_status"))
    facts["work_status"] = WORK.get(row.get("work_status"))
    facts["evidence_status"] = CLAIMS.get(row.get("claim_status"), "Sin recibo de campaña")
    if row.get("claim_status") == "STALE":
        facts["evidence_status"] += " para la rueda o versión consultada"
    details = tuple(field for field in DETAIL if facts.get(field.key) not in (None, ""))
    return "<h4>Registro de campaña</h4>" + definition_list(facts, details)


def _milestone_cards(rows, context, technical, live_preopen, reviews, daily=None, live_postclose=None):
    cards = []
    for milestone in MILESTONES:
        code = milestone.code
        row = rows.get(code, {})
        review = reviews[code]
        policy = review["status"] == "BLOCKED_BY_POLICY"
        title = f"{code} · {milestone.name}"
        criteria = row.get("criteria_evidence") or projection.dynamic.pending_criteria(milestone)
        exits = {name: criteria.get(name) for name in milestone.exit_criteria}
        facts = {"objective": milestone.goal,
                 "implementation": review.get("implementation"), "implementation_detail": review.get("implementation_detail"),
                 "deviation": review.get("gaps") or review["reason"]}
        columns = fields("objective|Objetivo;implementation|Implementación declarada;implementation_detail|Alcance implementado;"
                         "deviation|Brecha al corte")
        checks = definition_list(facts, tuple(c for c in columns if facts.get(c.key)))
        checks += _evidence_section("Criterios al corte actual", review.get("checks"), "review-criterion")
        checks += _evidence_section("Observaciones complementarias del corte", review.get("context"), "review-context")
        technical_milestone = technical.get(code)
        if technical_milestone:
            checks += _evidence_section("Evidencia técnica de instalación y runtime", technical_milestone,
                                        "technical-criterion")
        context_checks = row.get("context_evidence") or {}
        if code == "M3" and live_preopen and live_preopen != context_checks.get("preopen"):
            checks += _evidence_section("Evidencia de la fecha consultada", {"preopen": live_preopen}, "live-context")
        if code == "M3" and live_postclose and live_postclose != context_checks.get("postclose"):
            checks += _evidence_section("Publicación de la fuente consultada", {"postclose": live_postclose}, "live-context")
        daily_row = (daily or {}).get("milestones", {}).get(code)
        daily_progress = ""
        if isinstance(daily_row, dict) and (daily or {}).get("status") == "OBSERVADO" and not policy:
            daily_checks = daily_row.get("criteria_evidence") or {}
            checks += _evidence_section("Criterios revisados por el productor diario", daily_checks, "daily-criterion")
            checks += _evidence_section("Recibos del productor diario", daily_row.get("context_evidence"), "daily-context")
            daily_verified = sum((daily_checks.get(name) or {}).get("status") == "VERIFICADO" for name in exits)
            daily_progress = (f"<span data-daily-progress='{code}'>Lectura diaria · "
                              f"{daily_verified}/{len(exits)} criterios acreditados · {e(clock_text(daily.get('observed_at')))}</span>")
        checks += _campaign_facts(row, context, milestone)
        if code in ("M2", "M3") and any(k in criteria for k in ("PPI read-only", "A3/PPI provenance")):
            checks += "<p>El recibo histórico usa el contrato de fuentes anterior. Conserva su fecha y queda fuera del avance actual.</p>"
        checks += _evidence_section("Criterios fuera del alcance PAPER" if policy else "Criterios de campaña",
                                    exits, "campaign-criterion")
        checks += _evidence_section("Recibos de la rueda registrada", context_checks, "campaign-context")
        checks += _last_check_html(row.get("last_check"))
        campaign = ""
        pct = row.get("compliance_pct")
        last = row.get("last_check") or {}
        if not policy and row.get("evidence_status") == "CURRENT" and type(pct) is int:
            verified = sum((check or {}).get("status") == "VERIFICADO" for check in exits.values())
            campaign = f"<span data-current-compliance='{pct}'>Campaña · {verified}/{len(exits)} criterios acreditados</span>"
        elif not policy and type(last.get("compliance_pct")) is int:
            value = last["compliance_pct"]
            date = last.get("session_date") or context.get("campaign_session")
            campaign = (f"<span data-historical-compliance='{value}'>Campaña histórica "
                        f"{e(date or '')} · {value} %</span>")
        comparisons = " &nbsp;·&nbsp; ".join(x for x in (daily_progress, campaign) if x)
        caption = f"<p class='muted'>{comparisons}</p>" if comparisons else ""
        implementation = ("<p>Implementación declarada · " + e(review["implementation"]) + "</p>"
                          if review.get("implementation") else "")
        dialog_id = f"validation-{code}-dialog"
        dialog_title = f"Detalle {title}"
        cards.append(
            f"<article class='panel' data-milestone='{code}'><h3>{e(title)}</h3>"
            f"{_progress(code, review, len(exits))}{implementation}{caption}"
            f"<button class='button detail-trigger' type='button' data-detail-dialog='{dialog_id}' "
            f"aria-haspopup='dialog' aria-controls='{dialog_id}'>{e(dialog_title)}</button>"
            f"<dialog id='{dialog_id}' class='row-dialog' aria-labelledby='{dialog_id}-title'>"
            f"<div class='dialog-heading'><h3 id='{dialog_id}-title'>{e(dialog_title)}</h3>"
            "<form method='dialog'><button class='button' type='submit'>Cerrar detalle</button></form></div>"
            f"<div class='dialog-body'>{checks}</div></dialog></article>"
        )
    return "<section aria-label='Hitos de validación'><h2>Recibos M0 a M11</h2>" + "".join(cards) + "</section>"


def _published_table(snapshot, key, source, title, columns, extra=()):
    values = snapshot.get(key, [])
    rows = [row for row in values if isinstance(row, dict)][:10] if isinstance(values, list) else []
    published = key in snapshot and isinstance(values, list)
    return table(Page(source, rows, len(rows) if published else None,
                      "AVAILABLE" if published else "NO_VERIFICADO",
                      reason="" if published else "DATASET_NOT_PUBLISHED"),
                 title, columns, extra, table_id=f"validacion-{key}", identity=False, evidence=False)


def _journeys(snapshot, *, campaign):
    if campaign:
        return _published_table(
            snapshot, "campaign_days", "Ledger encadenado · campaña RC6",
            "Historial de avances por rueda y versión",
            fields("session_date|Fecha de rueda;records|Hitos registrados|count;milestones_current|Hitos acreditados al corte|count;recorded_at|Registrado|time"),
            fields("candidate_sha|SHA candidato;deployment_sha|SHA deploy;evidence_ref|Referencia"))
    return _published_table(
        snapshot, "activity", "Actividad PAPER · informe por rueda",
        "Actividad PAPER por jornada",
        fields("date_ar|Fecha de rueda;decisions|Decisiones|count;fills|Fills|count;opened|Aperturas|count;closed|Cierres|count"),
        fields("realized_by_currency|PnL por moneda;event_types|Eventos;cancelled_admin|Cancelaciones administrativas|count"))


def render_receipts(p, *, activity_url, campaign_url, campaign):
    """Use the same release-bound publication for both dashboard entry points."""
    cut = None if getattr(getattr(p, "store", None), "live_clock", False) else p.now
    snapshot = projection.read(now=cut) or {}
    cut = cut or projection.datetime.now(projection.timezone.utc)
    reviews = _review_at_cut(snapshot, cut)
    complete = [m.code for m in PAPER if reviews[m.code]["status"] == "VERIFIED_CURRENT"]
    measured = [reviews[m.code] for m in PAPER if reviews[m.code].get("checks")]
    criteria = sum(v["verified"] for v in measured)
    total = sum(len(m.exit_criteria) for m in PAPER)
    title = ("<div class='metric-grid' data-review-summary='paper'>"
             + metric("Hitos PAPER cumplidos al corte", f"{len(complete)}/{len(PAPER)}" if measured else "Sin revisión",
                      " · ".join(complete) if complete else "Falta acreditar el conjunto de criterios de cada hito.")
             + metric("Criterios acreditados al corte", f"{criteria}/{total}" if measured else "Sin revisión",
                      "M0 a M9. M10 y M11 quedan fuera del avance PAPER.")
             + metric("Órdenes reales", "BLOCKED", "M10 y M11 bloqueados por política RC6", kind="status") + "</div>")
    title += ("<p>El avance exige un recibo vigente por criterio. Gris indica que el corte no lo acredita. "
              "Los datos históricos y las pruebas de código se presentan por separado. "
              "Una observación de rueda no certifica por sí sola un día de campaña.</p>")
    if measured:
        title += notice(f"Revisión actual · {clock_text(snapshot['current_review']['evaluated_at'])}. "
                        "Cada hito indica qué está implementado y qué se pudo comprobar con el release instalado. "
                        "La lectura diaria y la campaña histórica conservan sus propios resultados.")
    if not snapshot or snapshot.get("snapshot_status") == "UNAVAILABLE":
        title += notice("Falta la publicación de la campaña de poscierre.")
    else:
        release = snapshot.get("release")
        release = release if isinstance(release, dict) else {}
        grade = snapshot.get("snapshot_status") == "CURRENT"
        title += notice(f"Campaña {'vigente' if grade else 'histórica'} · {snapshot.get('session_date') or 'sin rueda informada'} · "
                        f"{clock_text(snapshot.get('generated_at'))} · "
                        f"deploy {release.get('deployment_sha') or 'sin SHA acreditado en este corte'} · "
                        f"{snapshot.get('source') or 'sin fuente publicada en el recibo'}")
    if snapshot.get("calendar_state") == "NON_TRADING_DAY" and "Sin rueda PAPER normal en la fecha ART" not in (
            snapshot.get("freshness_reasons") or []):
        title += notice("Sin rueda PAPER normal en la fecha ART.")
    grade = snapshot.get("snapshot_status") == "CURRENT"
    day = snapshot.get("session_date")
    interval = next_postclose_window(cut, completed_day=day if grade else None)
    window = (f"{interval[0]:%d/%m/%Y %H:%M}–{interval[1]:%H:%M} ART" if interval
              else "El calendario disponible no acredita la próxima sesión.")
    receipt_release = snapshot.get("release")
    receipt_release = receipt_release if isinstance(receipt_release, dict) else {}
    gaps = snapshot.get("freshness_reasons") or []
    scope = "Vigente para esta rueda y release" if grade else (
        ". ".join(gaps) or "Falta una publicación válida de la campaña de poscierre.")
    context = {"campaign_session": day or "Sin rueda publicada",
               "campaign_release": receipt_release.get("deployment_sha") or "Sin release publicado",
               "campaign_scope": scope, "next_window": window}
    title += notice(f"Campaña de poscierre · {scope} · Siguiente ventana programada {window}")
    if (snapshot.get("live_postclose") or {}).get("reason") == "BYMA_EOD_PUBLICATION_FLOOR_NOT_REACHED":
        title += notice("M3 revisa por separado la preapertura y la publicación de cierre. "
                        "M4 necesita varias ruedas. Los resultados y las lecciones de M8 se revisan al cierre.")
    daily = snapshot.get("daily_evidence") or {}
    if daily.get("status") == "OBSERVADO":
        title += notice("Lectura diaria de hechos · " + clock_text(daily.get("observed_at")) +
                        " · Criterios y recibos actuales disponibles en cada detalle. La campaña conserva su propia rueda y revisión.")
    else:
        title += notice(daily.get("detail") or "Falta una lectura diaria del release y fecha ART consultados.")
    if snapshot.get("installed_deployment_sha"):
        title += notice("Release instalado vinculado al lector · " + snapshot["installed_deployment_sha"])
    title += "<p><a href='/sistema/salud'>Consultar salud intrarrueda y reloj del observer</a></p>"
    current = " aria-current='page'"
    nav = ("<nav class='header-actions' aria-label='Informes por rueda'>"
           f"<a class='button' href='{activity_url}'{'' if campaign else current}>Estado por hito</a>"
           f"<a class='button' href='{campaign_url}'{current if campaign else ''}>Avance por rueda</a>"
           "</nav>")
    cards = _milestone_cards(snapshot.get("milestones", {}), context,
                             snapshot.get("technical_evidence") or {}, snapshot.get("live_preopen"), reviews, daily,
                             snapshot.get("live_postclose"))
    journeys = _journeys(snapshot, campaign=campaign)
    return title + nav + (journeys + cards if campaign else cards + journeys)


def render(p):
    return (render_receipts(p, activity_url="/sistema/validacion",
                            campaign_url="/sistema/validacion?channel=campaign",
                            campaign=p.filters.get("channel") == "campaign")
            + _action4_card(p) + iol.render(terminal=True, market_provider=getattr(p, "market_provider", None)))
