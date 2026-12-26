"""Home is state and attention, with five-item previews instead of inventories."""
from datetime import datetime
import os

from .components import PAGE_REASONS, Field, badge, clock, clock_text, e, metric, notice, number, fields, definition_list, operator_text, unverified, value_html
from .projection import UNKNOWN, freshness
from .view_common import selection_context


ADMISSION_REASONS = {
    "PREOPEN_GREEN_RELEASE_PAPER_ZERO": "Preapertura vigente para el release instalado",
    "PAPER_INTRADAY_PREOPEN_RECOVERED": "Revalidación de rueda vigente para el release instalado",
    "PAPER_RELEASE_REVALIDATION": "Revalidación vigente para el release instalado",
    "NO_GO_PAPER_SCALPING": "El recibo de preapertura indica NO GO",
    "PAPER_RELEASE_REVALIDATION_OUTSIDE_SESSION": "Fuera de la ventana de admisión PAPER",
    "PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID": "Falta una revalidación de rueda válida",
    "PAPER_PREOPEN_RELEASE_MISMATCH": "El permiso PAPER corresponde a otro release",
    "PAPER_PREOPEN_RECEIPT_INVALID": "El recibo de preapertura es inválido",
    "PAPER_PREOPEN_BUILD_IDENTITY_MISSING": "El proceso carece de identidad de release",
}
ADMISSION_SOURCES = {"T_MINUS_10": "T−10", "POST_DEPLOY_REVALIDATION": "Revalidación",
                      "INTRADAY_T10_RECOVERY": "Revalidación en rueda"}
T10_HOLDS = {
    "T10_ABSENT": "Falta el recibo T−10 de hoy",
    "T10_PRIOR_SESSION": "El T−10 disponible corresponde a otra rueda",
    "T10_LATE": "El recibo se emitió fuera de la ventana T−10",
    "T10_OTHER_RELEASE": "El T−10 disponible corresponde a otro release",
    "T10_TECHNICAL_HOLD": "El T−10 registró un bloqueo técnico",
}


def admission_card(now):
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from rc6_paper_admission_gate import SHA, paper_admission_check

    check = paper_admission_check(now=now)
    phase = byma_paper_spot_phase(now)
    if check.allowed:
        status = "GO"
    elif check.reason == "PAPER_RELEASE_REVALIDATION_OUTSIDE_SESSION":
        status = "Preapertura" if phase == "PREOPEN" else "Fuera de rueda"
    else:
        status = "HOLD"
    reason = ADMISSION_REASONS.get(check.reason, check.reason)
    if not check.allowed and reason != check.reason:
        reason += f" ({check.reason})"
    if check.receipt_at:
        origin = ADMISSION_SOURCES[check.source]
        when = f"Recibo {origin} · {clock_text(check.receipt_at)}"
    else:
        when = f"Evaluado {clock_text(now)}"
        if check.t10_state:
            reason = f"{T10_HOLDS[check.t10_state]} · {reason}"
    release = os.getenv("POROTA_BUILD_SHA", "")
    reference = f" · Release {release[:12]}" if SHA.fullmatch(release) else ""
    return metric("Admisión PAPER de rueda", status, f"Sesión {phase}{reference} · {when} · {reason}", kind="status")


def paper_close_card(now):
    from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
    from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ

    title = "Cierre de rueda spot BYMA (PAPER)"
    local = now.astimezone(TZ)
    day = local.date()
    if day.year not in ANIOS_AUDITADOS:
        return metric(title, None, reason="El calendario spot BYMA no acredita el año de esta rueda.")
    if not es_dia_habil_operativo(day):
        return metric(title, "Sin rueda", "Día inhábil para spot BYMA; otras familias tienen sus propias ventanas.")
    closing = datetime.combine(day, BYMA_PAPER_SPOT.regular_close, TZ)
    stamp = f"{clock_text(closing)} · Horario regular spot BYMA; otras familias tienen sus propias ventanas."
    if local >= closing:
        return metric(title, "Rueda spot PAPER cerrada", stamp)
    opening = datetime.combine(day, BYMA_PAPER_SPOT.regular_open, TZ)
    if local < opening:
        return metric(title, "Rueda spot PAPER pendiente", stamp)
    minutes = int((closing - local).total_seconds()) // 60
    return metric(title, f"{minutes // 60} h {minutes % 60:02d} min", stamp)


def preview(page, title, path, *, key="symbol", clocks=()):
    def short_reason(row):
        reason = row.get("reason_display") or row.get("reason_summary") or row.get("reason") or row.get("exit_reason") or row.get("close_reason")
        if not reason or reason == UNKNOWN:
            return unverified("El registro no publica el motivo de esta observación.")
        value = operator_text(str(reason))
        return e(value if len(value) <= 130 else value[:127] + "… (ver detalle)")
    def item(row):
        identity = value_html(row, Field(key, "Identidad de la vista previa"))
        state = badge(row.get("state") or row.get("status") or row.get("final"), reason=row.get("reason"))
        currency = value_html(row, Field("currency", "Moneda")) if key == "symbol" else ""
        timing = " · ".join(f"{e(field.label)} {value_html(row, field)}" for field in clocks)
        when = f"<small>{timing}</small>" if timing else ""
        return f"<li><b>{identity}</b>{state}<span>{currency}</span>{when}<small>{short_reason(row)}</small></li>"
    rows = "".join(item(row) for row in page.rows[:5])
    empty = ("<li>Sin registros en este scope (0).</li>" if page.state == "AVAILABLE" else
             "<li>" + unverified(PAGE_REASONS.get(page.reason, page.reason or "La fuente no publicó registros para este alcance.")) + "</li>")
    return f"<section class='panel'><h2>{title}</h2><ul class='preview-list'>{rows or empty}</ul><a class='text-link' href='{path}'>Ver {title.lower()}</a></section>"


def attention(p, positions, daily_risk=None):
    alerts = []
    # Put safety and primary-source uncertainty before per-position detail so
    # the five-item preview cannot hide a current operational incident.
    from rc6_operational_market_profile import current_source_scope
    native_scope = current_source_scope(p.now)
    provider = getattr(p, "market_provider", UNKNOWN if native_scope else "PPI")
    iol_profile = provider == "IOL_REST"
    legacy_replay = not native_scope and provider == "PPI"
    if iol_profile and getattr(p, "selection_due", False) and p.paper_selection.get("state") != "PAPER_OPERATIONAL_SELECTION":
        alerts.append(("Selección operativa PAPER sin corte vigente", "Ver corte", "/en-vivo/capacidad"))
    market = (p.store.query("SELECT state,checked_at FROM api_health WHERE component=? LIMIT 1",
                            ("IOL_REST_MARKETDATA" if iol_profile else "PPI_PRODUCTION_MARKETDATA",))
              if iol_profile or legacy_replay else [])
    health = market[0] if market else {}
    check_current = freshness(health.get("checked_at"), p.now, 180) == "FRESH"
    if iol_profile:
        sample = p.iol_scanner_sample
        sample_current = sample.get("data_freshness") == "FRESH"
        state = health.get("state")
        if not check_current or state not in {"VERDE", "AMARILLO", "ROJO"}:
            health_label = "chequeo de mercado sin vigencia acreditada"
        else:
            health_label = f"control de mercado {state}"
        if not sample_current or not check_current or state != "VERDE":
            data_label = (f"último negocio fresco · {clock_text(sample.get('provider_clock'))}"
                          if sample_current else "último negocio sin vigencia acreditada")
            alerts.append((f"IOL REST · {health_label} · {data_label}", "IOL REST", "/en-vivo/fuentes"))
    elif legacy_replay:
        if not check_current or health.get("state") != "VERDE":
            alerts.append(("PPI market data sin verificación fresca", "PPI", "/sistema/integraciones"))
    else:
        alerts.append(("Fuente operativa sin configuración acreditada", "Integraciones", "/sistema/integraciones"))
    if iol_profile and p.iol_authentication.get("state") != "VERDE":
        alerts.append((p.iol_authentication.get("reason") or "Autenticación IOL REST sin vigencia acreditada",
                       "IOL REST", "/sistema/integraciones"))
    if legacy_replay and p.runtime.get("ppi_auth") != "OK":
        alerts.append(("Autenticación PPI sin estado OK", "PPI", "/sistema/integraciones"))
    if p.runtime["heartbeat_freshness"] != "FRESH":
        alerts.append(("Heartbeat runtime sin verificación fresca", "Workers", "/sistema/workers"))
    # Attention must always see the first currency page. A user-controlled
    # table offset must never hide ARS admission failures from the home view.
    daily_risk = daily_risk if daily_risk is not None else p.risk(offset=0)
    if not daily_risk.rows:
        alerts.append(("Riesgo diario sin corte verificable", "Riesgo", "/riesgo/limites"))
    for row in daily_risk.rows:
        currency = row.get("currency") or "Moneda sin identificar"
        state = row.get("state") or UNKNOWN
        if state != "READY":
            detail = "falta una evaluación publicada" if state == UNKNOWN else str(state)
            alerts.append((f"Riesgo diario {currency}: {detail}", currency, "/riesgo/limites"))
        elif row.get("freshness") != "FRESH":
            alerts.append(("Riesgo diario sin corte fresco", currency, "/riesgo/limites"))
    def item(title, scope, path):
        scope = "Identidad de posición" if scope == UNKNOWN else scope
        return f"<li><b>{e(title)}</b><span>{e(scope)}</span><a href='{path}'>Revisar {e(scope)}</a></li>"

    by_position = {}
    for index, row in enumerate(positions.rows):
        _, issues = by_position.setdefault(row.get("paper_id") or index, (row, {}))
        if row.get("freshness") != "FRESH":
            book = clock_text(row.get("mark_as_of"), missing="libro sin hora acreditada")
            issues["/riesgo/liquidez"] = ("Revisar liquidez", f"Book de salida sin frescura verificada · {book}")
        if row.get("exit_state") in {None, "BLOCKED", "STALE"}:
            checked = clock_text(row.get("supervised_at"), missing="supervisión sin hora acreditada")
            reason = operator_text(row.get("exit_reason") or "Revisar supervisión de salida")
            issues["/en-vivo/workers"] = ("Revisar lector de salida", f"{reason} · {checked}")

    shown = [item(*alert) for alert in alerts]
    for row, issues in by_position.values():
        if not issues:
            continue
        opened = clock_text(row.get("opened_at"), missing="apertura sin hora acreditada")
        title = e(row.get("symbol") or "Posición PAPER")
        details = "".join(f"<small>{e(reason)} · <a href='{path}'>{e(label)}</a></small>"
                          for path, (label, reason) in issues.items())
        shown.append(f"<li><b>{title}</b><span>{e(opened)}</span>{details}</li>")
    items = "".join(shown[:5])
    return f"<section class='panel'><h2>Atención ahora</h2><ul class='preview-list'>{items or '<li>Sin alertas en la evidencia disponible. Falta un recibo de cobertura completa.</li>'}</ul></section>", len(shown)


def render(p, destination, tab):
    from .datasets import selection_rows
    counts = p.counts()
    positions = p.positions(limit=5, detailed=False)
    daily_risk = p.risk(offset=0)
    alerts, count = attention(p, positions, daily_risk)
    balances = p.balances()
    cards = [admission_card(p.now)]
    for row in balances.rows:
        currency = row["currency"]
        measured_at = clock(row.get("measured_at"))
        reserved = number(row.get("reserved"))
        measurement = "Medición " + measured_at if measured_at != UNKNOWN else "Hora de medición sin acreditar"
        reconciliation = row["reconciliation_state"]
        if reconciliation == UNKNOWN:
            reconciliation = "Conciliación sin acreditar"
        cards.extend((metric("Patrimonio PAPER · " + currency, row.get("equity"), f"{measurement} · {reconciliation}", kind="money", currency=currency),
                      metric("Caja disponible · " + currency, row.get("cash"), "Reservada en cauciones · " + reserved if reserved != UNKNOWN else "El corte carece del capital en cauciones.", kind="money", currency=currency),
                      metric("Exposición · " + currency, row.get("exposure"), "Consultá el corte de límites en Riesgo.", kind="money", currency=currency)))
    if not balances.rows:
        cards.append(metric("Patrimonio / caja por moneda", None, balances.reason or "Ledger por moneda no publicado"))
    cards.extend((metric("Operaciones abiertas", counts.get("open_positions"), "paper_positions · OPEN", kind="number"),
                  metric("HOT observados", counts.get("HOT"), "Alta prioridad de observación · selector PAPER", kind="count",
                         reason="La selección PAPER de este release no publicó una cohorte vigente."),
                  metric("Señales candidatas", counts.get("SIGNAL"), "Evaluación de señal nativa", kind="count",
                         reason="Falta un resultado de señal vinculado al corte vigente de selección."),
                  metric("Alertas para revisar", count, "Hasta cinco alertas priorizadas", kind="number"),
                  paper_close_card(p.now)))
    performance = p.performance(today=True)
    result_cards = "".join(metric("PnL de cierres PAPER hoy · " + r["currency"] + " · " + r["strategy"], r.get("net_pnl"),
                                f"Cerradas: {r.get('sample_size')} · Costos: {r.get('costs')}", kind="money", currency=r["currency"], result=True) for r in performance.rows)
    risk = "".join(definition_list(r, fields("currency|Moneda;state|Estado|status;daily_pnl|PnL diario|money;loss_budget|Presupuesto|money;evaluated_at|Evaluado|time")) for r in daily_risk.rows)
    return ("<div class='metric-grid'>" + "".join(cards) + "</div>" + selection_context(p) + alerts +
            "<div class='split-panels'>" + preview(positions, "Posiciones abiertas", "/en-vivo/posiciones") +
            preview(selection_rows(p, "opportunities"), "Oportunidades HOT / WARM", "/en-vivo/oportunidades") + "</div>" +
            "<div class='metric-grid'>" + (result_cards or metric("PnL de cierres PAPER hoy por moneda/estrategia", None, performance.reason or "Sin cierres medidos; las posiciones abiertas se muestran por separado")) + "</div>" +
            "<section class='panel'><h2>Riesgo resumido</h2>" + notice("PnL diario de riesgo = cambio del patrimonio PAPER desde la base del día; incluye valuación no realizada cuando hay libros vigentes. PnL de cierres muestra solo posiciones cerradas.") +
            (risk or "<div class='notice' role='note'>" + unverified("DailyRisk no publicó un corte de hoy.") + "</div>") +
            "<a class='text-link' href='/riesgo'>Abrir riesgo</a></section>")
