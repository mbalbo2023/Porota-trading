"""Operator view of the daily campaign and its published PAPER evidence."""
from em_validation_campaign_rc6 import MILESTONES
import ez_iol_shadow_validation_view_rc6 as iol
import rc6_validation_projection as projection
from scripts.rc6_source_cycle_dispatch import next_postclose_window

from .components import badge, clock_text, detail, e, fields, metric, notice, table, unknown_value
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
    "objective|Objetivo;expected_evidence|Criterios de salida;criteria_status|Chequeos por criterio;"
    "observed_evidence|Evidencia observada;deviation|Brecha;blocker|Bloqueante;next_action|Próxima acción;"
    "implementation_status|Implementación;work_status|Trabajo;evidence_status|Estado de evidencia;"
    "evidence_ref|Referencia;evidence_at|Fecha de la evidencia|time;evaluated_at|Evaluado|time;owner|Responsable;"
    "campaign_session|Rueda de este recibo;campaign_release|Release del recibo;campaign_scope|Vigencia del recibo;"
    "next_window|Siguiente ventana programada"
)


def _milestone_cards(rows, context=None):
    cards = []
    for index, milestone in enumerate(MILESTONES, start=1):
        row = rows.get(milestone.code, {})
        title = f"{milestone.code} · {milestone.name}"
        criteria = row.get("criteria_status")
        criteria = criteria if isinstance(criteria, dict) else {}
        shown_criteria = " · ".join(
            f"{name} · {criteria[name]}" if criteria.get(name) not in (None, "") and not unknown_value(criteria[name])
            else f"{name} · El ledger de validación no publicó el resultado de este criterio"
            for name in milestone.exit_criteria)
        facts = {**row, **(context or {}), "objective": row.get("objective") or milestone.goal,
                 "expected_evidence": ", ".join(milestone.exit_criteria), "criteria_status": shown_criteria,
                 "_dataset": f"validation_milestones_rc6.json · {milestone.code}",
                 "blocker": row.get("blocker") or ("Política PAPER/SHADOW prohíbe órdenes reales." if milestone.code == "M11"
                                                else "El ledger no publicó un bloqueante para este hito.")}
        default = "Bloqueado por política" if milestone.code == "M11" else "Pendiente"
        label = CLAIMS.get(row.get("claim_status"), default)
        pct = row.get("compliance_pct")
        score = f" · {pct} %" if type(pct) is int and 0 <= pct <= 100 else ""
        light = STATUS.get(row.get("state"))
        light_html = " " + badge(light) if light else ""
        cards.append(
            f"<article class='panel'><h3>{e(title)}</h3><p>{badge(label)}{light_html}{score}</p>"
            + detail(facts, DETAIL, f"validation-{milestone.code}", index, label=f"Detalle {title}")
            + "</article>"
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
    if snapshot is None:
        title = notice("Proyección de validación pendiente de publicación.")
        snapshot = {}
    else:
        release = snapshot.get("release")
        release = release if isinstance(release, dict) else {}
        summary = snapshot["summary"]
        grade = snapshot.get("snapshot_status") == "CURRENT"
        title = notice(f"Proyección {snapshot.get('session_date') or 'sin rueda informada'} · "
                       f"{clock_text(snapshot.get('generated_at'))} · "
                       f"{'vigente al corte' if grade else 'evidencia histórica o no vinculada'} · "
                       f"deploy {release.get('deployment_sha') or 'sin SHA acreditado en este corte'} · "
                       f"{snapshot.get('source') or 'sin fuente publicada en el recibo'}")
        title += ("<div class='metric-grid'>"
                  + metric("Hitos completos al corte", f"{summary['milestones_green']}/{len(MILESTONES)}")
                  + "</div>")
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
    if snapshot.get("installed_deployment_sha"):
        title += notice("Release instalado vinculado al lector · " + snapshot["installed_deployment_sha"])
    title += "<p><a href='/sistema/salud'>Consultar salud intrarrueda y reloj del observer</a></p>"
    rule = "<div class='metric-grid'>" + metric("Hito M11", "BLOCKED", "Dinero real bloqueado por política RC6", kind="status") + "</div>"
    current = " aria-current='page'"
    nav = ("<nav class='header-actions' aria-label='Informes por rueda'>"
           f"<a class='button' href='{activity_url}'{'' if campaign else current}>Estado por hito</a>"
           f"<a class='button' href='{campaign_url}'{current if campaign else ''}>Avance por rueda</a>"
           "</nav>")
    cards = _milestone_cards(snapshot.get("milestones", {}), context)
    journeys = _journeys(snapshot, campaign=campaign)
    return title + rule + nav + (journeys + cards if campaign else cards + journeys)


def render(p):
    return (render_receipts(p, activity_url="/sistema/validacion",
                            campaign_url="/sistema/validacion?channel=campaign",
                            campaign=p.filters.get("channel") == "campaign")
            + _action4_card(p) + iol.render(terminal=True))
