"""Operator view of the daily campaign and its published PAPER evidence."""
from em_validation_campaign_rc6 import MILESTONES
import ez_iol_shadow_validation_view_rc6 as iol
import rc6_validation_projection as projection
from scripts.rc6_source_cycle_dispatch import next_postclose_window

from .components import badge, clock_text, definition_list, e, fields, metric, notice, operator_text, sanitized, table
from .projection import Page
from .views_analytics import _action4_card


CLAIMS = {
    "VERIFIED_CURRENT": "Verificado al corte",
    "VERIFIED_HISTORICAL": "Verificado histórico",
    "STALE": "Evidencia vencida",
    "PENDING": "Pendiente",
    "BLOCKED_BY_POLICY": "Bloqueado por política",
}
STATUS = {"GREEN": "VERDE", "YELLOW": "AMARILLO", "RED": "ROJO", "GRAY": "GRIS"}
DETAIL = fields(
    "objective|Objetivo;"
    "observed_evidence|Evidencia observada;deviation|Brecha;blocker|Bloqueante;next_action|Próxima acción;"
    "implementation_status|Implementación;work_status|Trabajo;evidence_status|Estado de evidencia;"
    "evidence_ref|Referencia;evaluated_at|Evaluación de campaña|time;owner|Responsable;"
    "campaign_session|Rueda de este recibo;campaign_release|Release del recibo;campaign_scope|Vigencia del recibo;"
    "next_window|Siguiente ventana programada"
)
RECEIPT_DETAIL_FIELDS = {"evidence_ref", "evaluated_at", "campaign_session", "campaign_release", "next_window"}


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
    "NOT_DUE": "Sin rueda normal",
    "HISTORICAL": "Histórico",
    "PARCIAL": "Parcial",
    "FUERA_DE_PERFIL": "Fuera del perfil operativo",
}
CONTEXT_LABELS = {
    "iol_coverage": "Cobertura de la rotación IOL SHADOW",
    "market_profile": "Perfil de mercado instalado",
    "preopen": "Preapertura de históricos",
    "postclose": "Publicación de la fuente al cierre",
    "paper_activity": "Actividad atribuida a ruedas PAPER",
    "action4_report": "Informe Action 4",
    "daily_review": "Revisión de la rueda",
}
SCOPES = {"LOCAL_RUNTIME": "Lectura local de runtime", "INSTALLATION": "Al instalar el release",
          "POLICY": "Política", "IOL_SHADOW": "IOL SHADOW", "PREOPEN": "Preapertura",
          "IOL_CERTIFIED_DAILY_PUBLICATION": "Publicación diaria certificada de IOL",
          "NATIVE_IOL_SYMBOL_MARKET_DAILY": "Series diarias nativas IOL por símbolo y mercado; liquidación sin publicar",
          "BOUNDED_PPI_FULL_KEY_HISTORY_BATCH_ONLY": "Lote acotado de históricos PPI por clave exacta"}


def _evidence_item(name, check, kind, *, key=None):
    check = check if isinstance(check, dict) else {}
    status = check.get("status") or "NO_VERIFICADO"
    source, clock = check.get("source"), check.get("observed_at")
    sha, deploy = check.get("source_sha"), check.get("deployment_sha")
    note = check.get("detail")
    if status == "NO_VERIFICADO":
        if not note:
            note = ("Falta el recibo técnico para acreditar este criterio."
                    if kind == "technical-criterion" else "Falta un recibo de campaña para este criterio.")
        fields_html = [note]
    else:
        fields_html = [EVIDENCE_LABELS.get(status, status), note]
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
    if kind.endswith("context") and key == "iol_coverage" and type(check.get("target")) is int:
        fields_html.extend((f"{check.get('missing_keys', 0)} claves programadas sin observación válida en esta generación",
                            f"{check.get('extra_keys', 0)} claves fuera de alcance",
                            f"{check.get('previous_keys', 0)} anteriores de la lista programada",
                            f"{check.get('ambiguous_keys', 0)} claves programadas ambiguas",
                            f"{check.get('unresolved_keys', 0)} claves sin familia o moneda acreditada",
                            f"Generación {check.get('generation', '')} desde {clock_text(check.get('generation_started_at'))}",
                            check.get("universe_source")))
    scope = check.get("scope")
    fields_html.extend((SCOPES.get(scope, scope), f"Fuente {source}" if source else "Fuente sin publicar",
                        clock_text(clock, missing="Reloj sin acreditar"),
                        f"SHA de fuente {sha}" if sha else None,
                        f"SHA de deploy {deploy}" if deploy else None))
    fields_text = " · ".join(operator_text(sanitized(value)) for value in fields_html if value)
    measurement_attrs = "".join(
        f" data-{name.replace('_', '-')}='{e(check[name])}'"
        for name in ("observed", "target", "missing_keys", "extra_keys", "previous_keys", "ambiguous_keys",
                     "unresolved_keys", "generation", "generation_started_at", "evaluated_at",
                     "session_date", "date_ar", "expected_session_date", "reference_verified_native_series", "reference_required_native_series")
        if check.get(name) is not None and isinstance(check[name], (str, int)))
    return (f"<div data-evidence-kind='{e(kind)}' data-criterion='{e(key or name)}'"
            f" data-status='{e(status)}' data-observed-at='{e(clock or '')}' data-source='{e(source or '')}'"
            f" data-source-sha='{e(sha or '')}' data-deployment-sha='{e(deploy or '')}'{measurement_attrs}>"
            f"<dt>{e(name)}</dt><dd>{e(fields_text)}</dd></div>")


def _evidence_section(title, checks, kind):
    if not checks:
        return ""
    return f"<h4>{e(title)}</h4><dl class='facts'>" + "".join(
        _evidence_item(CONTEXT_LABELS.get(key, key) if kind.endswith("context") else key,
                       check, kind, key=key) for key, check in checks.items()) + "</dl>"


def _last_check_html(checked):
    if not isinstance(checked, dict):
        return ""
    pct = checked.get("compliance_pct")
    return ("<h4>Último cumplimiento registrado</h4>" + definition_list(checked, fields(
        "compliance_pct|Porcentaje histórico;session_date|Rueda del chequeo;"
        "evidence_at|Reloj del chequeo|time;evaluated_at|Evaluación histórica|time;"
        "source|Referencia histórica;source_sha|SHA de fuente;deployment_sha|SHA de deploy;"
        "observation|Observación histórica"
    )) + _evidence_section("Criterios de ese chequeo", checked.get("criteria") or {}, "historical-criterion")
            if type(pct) is int else "")


def _milestone_cards(rows, context, technical, live_preopen, daily=None, live_postclose=None):
    cards = []
    for milestone in MILESTONES:
        code = milestone.code
        row = rows.get(code, {})
        title = f"{code} · {milestone.name}"
        criteria = row.get("criteria_evidence") or projection.dynamic.pending_criteria(milestone)
        exits = {name: criteria.get(name) for name in milestone.exit_criteria}
        checks = _evidence_section("Criterios de campaña", exits, "campaign-criterion")
        technical_milestone = technical.get(code)
        if technical_milestone:
            checks += _evidence_section("Evidencia técnica de instalación y runtime", technical_milestone,
                                        "technical-criterion")
        context_checks = row.get("context_evidence") or {}
        checks += _evidence_section("Recibos de la rueda registrada", context_checks, "campaign-context")
        if code == "M3" and live_preopen and live_preopen != context_checks.get("preopen"):
            checks += _evidence_section("Evidencia de la fecha consultada", {"preopen": live_preopen}, "live-context")
        if code == "M3" and live_postclose and live_postclose != context_checks.get("postclose"):
            checks += _evidence_section("Publicación de la fuente consultada", {"postclose": live_postclose}, "live-context")
        daily_row = (daily or {}).get("milestones", {}).get(code)
        daily_progress = ""
        if isinstance(daily_row, dict) and (daily or {}).get("status") == "OBSERVADO" and code not in {"M10", "M11"}:
            daily_checks = daily_row.get("criteria_evidence") or {}
            checks += _evidence_section("Criterios revisados por el productor diario", daily_checks,
                                        "daily-criterion")
            checks += _evidence_section("Recibos del productor diario", daily_row.get("context_evidence"), "daily-context")
            daily_verified = sum((daily_checks.get(name) or {}).get("status") == "VERIFICADO"
                                 for name in milestone.exit_criteria)
            daily_state = STATUS.get(daily_row.get("state"))
            daily_status = f" {badge(daily_state)}" if daily_state else ""
            daily_progress = (f"<p data-daily-progress='{code}'>Lectura diaria: "
                              f"{daily_verified}/{len(exits)} criterios acreditados{daily_status}</p>")
        checks += _last_check_html(row.get("last_check"))
        facts = {**row, **context, "objective": row.get("objective") or milestone.goal,
                 "blocker": row.get("blocker") or ("Política PAPER/SHADOW prohíbe órdenes reales." if code == "M11"
                                                else "Falta una observación que acredite los criterios de la rueda.")}
        details = tuple(field for field in DETAIL if field.key not in RECEIPT_DETAIL_FIELDS or facts.get(field.key))
        default = "Bloqueado por política" if code in {"M10", "M11"} else "Pendiente"
        label = CLAIMS.get(row.get("claim_status"), default)
        pct = row.get("compliance_pct")
        score = ""
        if code not in {"M10", "M11"} and row.get("evidence_status") == "CURRENT" and type(pct) is int:
            verified = sum((check or {}).get("status") == "VERIFICADO" for check in exits.values())
            score = f" · <span data-current-compliance='{pct}'>{verified}/{len(exits)} criterios acreditados en campaña</span>"
        elif code in {"M10", "M11"}:
            score = " · Fuera del avance PAPER"
        last = row.get("last_check") or {}
        if type(last.get("compliance_pct")) is int and row.get("evidence_status") != "CURRENT":
            value = last['compliance_pct']
            score += f" · <span data-historical-compliance='{value}'>Última lectura de campaña: {value} %</span>"
        light = STATUS.get(row.get("state"))
        light_html = " " + badge(light) if light else ""
        dialog_id = f"validation-{code}-dialog"
        dialog_title = f"Detalle {title}"
        cards.append(
            f"<article class='panel'><h3>{e(title)}</h3><p>Campaña: {badge(label)}{light_html}{score}</p>{daily_progress}"
            f"<button class='button detail-trigger' type='button' data-detail-dialog='{dialog_id}' "
            f"aria-haspopup='dialog' aria-controls='{dialog_id}'>{e(dialog_title)}</button>"
            f"<dialog id='{dialog_id}' class='row-dialog' aria-labelledby='{dialog_id}-title'>"
            f"<div class='dialog-heading'><h3 id='{dialog_id}-title'>{e(dialog_title)}</h3>"
            "<form method='dialog'><button class='button' type='submit'>Cerrar detalle</button></form></div>"
            f"<div class='dialog-body'>{definition_list(facts, details)}{checks}</div></dialog></article>"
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
    snapshot = projection.read(now=p.now)
    if not snapshot or snapshot.get("snapshot_status") == "UNAVAILABLE":
        title = notice("Proyección de validación pendiente de publicación.")
        snapshot = snapshot or {}
    else:
        release = snapshot.get("release")
        release = release if isinstance(release, dict) else {}
        grade = snapshot.get("snapshot_status") == "CURRENT"
        title = notice(f"Proyección {snapshot.get('session_date') or 'sin rueda informada'} · "
                       f"{clock_text(snapshot.get('generated_at'))} · "
                       f"{'vigente al corte' if grade else 'evidencia histórica o no vinculada'} · "
                       f"deploy {release.get('deployment_sha') or 'sin SHA acreditado en este corte'} · "
                       f"{snapshot.get('source') or 'sin fuente publicada en el recibo'}")
    summary = snapshot.get("summary") or {}
    title += ("<div class='metric-grid'>"
              + metric("Hitos PAPER completos al corte",
                       f"{summary.get('milestones_green', 0)}/{summary.get('paper_milestones_total', 10)}",
                       "M0 a M9. M10 y M11 quedan fuera del avance PAPER.")
              + "</div>")
    if snapshot.get("calendar_state") == "NON_TRADING_DAY":
        title += notice("Sin rueda PAPER normal en la fecha ART.")
    grade = snapshot.get("snapshot_status") == "CURRENT"
    day = snapshot.get("session_date")
    interval = next_postclose_window(p.now, completed_day=day if grade else None)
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
    daily = snapshot.get("daily_evidence") or {}
    if daily.get("status") == "OBSERVADO":
        title += notice("Lectura diaria de hechos · " + clock_text(daily.get("observed_at")) +
                        " · Criterios y recibos actuales disponibles en cada detalle. La campaña conserva su propia rueda y revisión.")
    else:
        title += notice(daily.get("detail") or "Falta una lectura diaria del release y fecha ART consultados.")
    if snapshot.get("installed_deployment_sha"):
        title += notice("Release instalado vinculado al lector · " + snapshot["installed_deployment_sha"])
    title += "<p><a href='/sistema/salud'>Consultar salud intrarrueda y reloj del observer</a></p>"
    rule = "<div class='metric-grid'>" + metric("Hito M11", "BLOCKED", "Dinero real bloqueado por política RC6", kind="status") + "</div>"
    current = " aria-current='page'"
    nav = ("<nav class='header-actions' aria-label='Informes por rueda'>"
           f"<a class='button' href='{activity_url}'{'' if campaign else current}>Estado por hito</a>"
           f"<a class='button' href='{campaign_url}'{current if campaign else ''}>Avance por rueda</a>"
           "</nav>")
    cards = _milestone_cards(snapshot.get("milestones", {}), context,
                             snapshot.get("technical_evidence") or {}, snapshot.get("live_preopen"), daily,
                             snapshot.get("live_postclose"))
    journeys = _journeys(snapshot, campaign=campaign)
    return title + rule + nav + (journeys + cards if campaign else cards + journeys)


def render(p):
    return (render_receipts(p, activity_url="/sistema/validacion",
                            campaign_url="/sistema/validacion?channel=campaign",
                            campaign=p.filters.get("channel") == "campaign")
            + _action4_card(p) + iol.render(terminal=True))
