"""The live wheel: observation, factual decisions, exits and coverage."""
from .components import metric, funnel, timeline, notice, fields, definition_list, e
from .datasets import selection_rows
from .capacity import capacity_panel
from .views_home import preview
from .view_common import (render_table, OPPORTUNITIES, OPPORTUNITY_DETAIL, POSITIONS, POSITION_DETAIL,
                          CLOSES, CLOSE_DETAIL, DECISIONS, decision_detail, capacity_columns, CAPACITY_DETAIL,
                          WORKERS, worker_detail, SOURCES, source_detail, committed_funnel, selection_scope)


def render(p, destination, tab):
    if tab == "resumen":
        events = selection_rows(p, "events")
        counts = p.counts()
        scope = selection_scope(p)
        signal_denominator = counts.get("SIGNAL_EVALUATED")
        signal_scope = ((scope + (f" · {signal_denominator} variantes con señal observada" if type(signal_denominator) is int
                                  else " · faltan los conteos del evaluador de señales")) if scope else
                        "Cohorte PAPER de señales observadas no acreditada")
        cards = "".join(metric(label, counts.get(key), source, kind="count", reason=reason)
                        for key, label, source, reason in (
            ("open_positions", "Operaciones abiertas", "paper_positions · OPEN", None),
            ("closed_today", "Cerradas hoy", "Cierres factuales en ART", None),
            ("HOT", "HOT prospectivos", scope or "Cohorte operativa PAPER sin corte vigente", "No hay un corte vigente con la cohorte de Universo."),
            ("EXIT_PRIORITY", "Prioridad de salida por posición", scope or "Selección operativa PAPER de la rueda", "El formato del corte no publicó este conteo."),
            ("SIGNAL", "Señales observadas (sin admisión)", signal_scope, "Falta una evaluación observacional vinculada al corte.")))
        summary = p.performance(today=True)
        cards += "".join(metric("PnL de cierres PAPER hoy · " + r["currency"], r.get("net_pnl"), r["strategy"], kind="money", currency=r["currency"], result=True) for r in summary.rows)
        workers = p.workers()
        # DailyRisk is a risk state, not a heartbeat-bearing worker.
        watched = [r for r in workers.rows if r.get("source") != "paper_daily_risk"
                   and r.get("worker") != "Selector operativo PAPER"]
        verified = sum(r.get("freshness") == "FRESH" and r.get("state") in {"RUNNING", "OK"} for r in watched)
        fresh = [r for r in watched if r.get("freshness") == "FRESH"]
        waiting = sum(str(r.get("state", "")).startswith("WAIT") for r in fresh)
        cards += metric("Workers con latido vigente", len(fresh),
                        f"De {len(watched)} con latido exigido · {waiting} en espera con latido vigente", kind="count")
        cards += metric("Workers críticos en RUNNING u OK", verified,
                        f"De {len(watched)} con heartbeat exigido · incluye sólo heartbeats vigentes", kind="count")
        content = "<div class='metric-grid'>" + cards + "</div>" + committed_funnel(p)
        content += "<div class='split-panels'>" + preview(selection_rows(p, "opportunities"), "Oportunidades", "/en-vivo/oportunidades") + timeline(events.rows, verified_empty=events.state == "AVAILABLE") + "</div>"
        content += "<div class='split-panels'>" + preview(
            p.positions(limit=5, detailed=False), "Operaciones abiertas", "/en-vivo/posiciones",
            clocks=fields("opened_at|Apertura|datetime")) + preview(
            p.positions(closed=True, today=True, limit=5, detailed=False), "Operaciones cerradas hoy", "/en-vivo/cierres",
            clocks=fields("opened_at|Apertura|datetime;closed_at|Cierre|datetime")) + "</div>"
        content += preview(p.decisions(), "Decisiones en vivo", "/en-vivo/decisiones",
                           clocks=fields("decided_at|Decisión|datetime"))
        content += preview(selection_rows(p, "capacity"), "Capacidad & Coverage · selección PAPER", "/en-vivo/capacidad", key="engine")
        content += "<a class='text-link' href='/trading/scalping'>Abrir Scalping en Trading</a>"
        return content
    if tab == "oportunidades":
        events = selection_rows(p, "events")
        page = selection_rows(p, "opportunities")
        note = "HOT prioriza observación. Una posición abierta conserva prioridad para supervisar su salida."
        if page.reason.startswith("Detalle retenido"):
            note += " " + page.reason
            page.reason = ""
        return (render_table(p, destination, tab, page, "Mesa de oportunidades", OPPORTUNITIES, OPPORTUNITY_DETAIL,
                             note=note) + timeline(events.rows, verified_empty=events.state == "AVAILABLE"))
    if tab == "decisiones":
        return render_table(p, destination, tab, p.decisions(), "Decisiones y señales observadas PAPER", DECISIONS, decision_detail,
                            note="Las observaciones registran la señal y el cupo del scanner. La economía de entrada PAPER requiere llegar a la evaluación de compra. "
                                 "El origen del registro identifica el productor declarado al conservar la decisión; "
                                 "la fuente de identidad y cotización identifica los recibos que acreditan esos datos o sólo el registro si faltan.",
                            evidence=False)
    if tab == "posiciones":
        return render_table(p, destination, tab, p.positions(), "Posiciones y seguridad de salida", POSITIONS, POSITION_DETAIL,
                            note="La ganancia o pérdida PAPER no realizada usa el bid fresco, la entrada, la cantidad remanente, el multiplicador y el costo histórico. Un fill ejecutable requiere evidencia vigente y coherente. MFE y MAE requieren una trayectoria validada.")
    if tab == "cierres":
        stats = p.close_win_rate_today()
        detail = (f"{stats['wins']}/{stats['sample']} cierres con PnL neto positivo · empates en la muestra"
                  if stats["state"] == "AVAILABLE" else
                  "Sin cierres medidos en el alcance y filtros actuales" if stats["state"] == "EMPTY" else
                  "Revisá el PnL neto o la lectura del ledger para medir los resultados.")
        summary = ("<div class='metric-grid'>" +
                   metric("Win rate de cierres hoy", stats["win_rate"], detail, kind="percent",
                          reason=("Porcentaje indefinido con cero cierres." if stats["state"] == "EMPTY" else detail)) +
                   metric("Muestra de cierres hoy", stats["sample"],
                          "Posiciones cerradas PAPER · rueda ART", kind="number", reason=detail) + "</div>")
        return summary + render_table(p, destination, tab, p.positions(closed=True, today=True),
                                      "Cierres de la rueda · ART", CLOSES, CLOSE_DETAIL)
    if tab == "capacidad":
        coverage = ("<p class='source-line'><a class='button' href='/universo/familias'>"
                    "Cobertura PAPER por familia</a></p>")
        return coverage + capacity_panel(p) + render_table(
            p, destination, tab, selection_rows(p, "capacity"), "Capacidad & Coverage · selección PAPER", capacity_columns(p), CAPACITY_DETAIL,
            identity=False, evidence=False,
            note="Mediciones OPEN por motor de selección PAPER. El cupo de observación no equivale a las variantes efectivamente seleccionadas ni al saldo global de posiciones PAPER. Las decisiones y ejecuciones por instrumento se consultan en Decisiones y Posiciones.")
    if tab == "workers":
        return render_table(p, destination, tab, p.workers(), "Workers críticos de la rueda", WORKERS, worker_detail,
                            identity=False, evidence=False)
    cohort=p.market_freshness_cohort()
    panel="<section class='panel'><h2>Relojes por identidad · muestra local</h2>"+notice(
        'Hasta diez variantes con prioridad para posiciones abiertas. El libro y el último negocio '
        'pueden provenir de lecturas distintas de la misma variante. La vista clasifica la antigüedad de cada hora con un margen de 120 s. '
        + cohort.reason)
    for row in cohort.rows:
        identity = " / ".join(str(row[k]) if row.get(k) and row[k] != "NO_VERIFICADO" else label
                              for k, label in (("symbol", "Sin ticker"), ("family", "Sin familia"),
                                               ("market", "Sin mercado"), ("currency", "Sin moneda"),
                                               ("settlement", "Sin plazo de liquidación")))
        detail = fields("book_freshness|Vigencia del libro|status;trade_freshness|Vigencia del negocio|status;"
                        "receipt_freshness|Vigencia de la recepción|status;book_at|Hora de la muestra de libro|time;"
                        "trade_at|Hora del negocio|time;received_at|Recepción del libro|time;source|Fuente del libro")
        if row.get("book_clock_basis"):
            detail += fields("book_clock_basis|Origen de la hora del libro")
        if row.get("trade_source"):
            detail += fields("trade_source|Fuente del negocio;trade_receipt_at|Recepción del negocio|time")
        panel += "<details><summary>" + e(identity) + "</summary>" + definition_list(row, detail) + "</details>"
    panel+="</section>"
    return panel+render_table(p, destination, tab, p.sources(), "Fuentes relevantes a la rueda", SOURCES, source_detail,
                        note=("IOL REST aporta los datos operativos de mercado local. Los DLR habilitados usan el Visor A3. "
                              if getattr(p, "market_provider", "PPI") == "IOL_REST" else "PPI es autoridad primaria. IOL complementa y BYMA público observa. ") +
                            "PAPER_ECONOMIC_GATE_SHADOW muestra la salud del chequeo. La entrada PAPER exige su propio recibo de admisión.",
                        identity=False, evidence=False)
