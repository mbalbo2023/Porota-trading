"""Risk facts, exits and currencies without re-running financial guards."""
from .components import e, fields
from .projection import Page, age, utc_clock
from .view_common import (render_table, BALANCES, BALANCE_DETAIL, DAILY_RISK,
                          POSITIONS, POSITION_DETAIL, PERFORMANCE, PERFORMANCE_DETAIL)


def event_risk_page(p):
    cut = p.shadow
    market = p.runtime.get("session_state")
    phase = cut.get("report", {}).get("phase")
    from co_market_sessions_hf6 import byma_paper_spot_open
    calendar_open = byma_paper_spot_open(p.now)
    live = p.shadow_fresh and calendar_open == (phase == "OPEN") and (market, phase) in {
        ("MARKET_OPEN", "OPEN"), ("MARKET_CLOSED", "CLOSED"), ("PREOPEN", "PREOPEN")}
    if not live:
        cut = p.shadow_history
    report = cut.get("report", {})
    stamp = report.get("as_of")
    source = "CURRENT.json · Event Risk " + ("vigente" if live else "histórico")
    if not report:
        return Page(source, reason="Sin generación SHADOW íntegra para Event Risk. " + str(cut.get("reason") or ""))
    if age(stamp, p.now) is None:
        return Page(source, reason="El reloj de la generación es futuro o carece de zona horaria.")
    section = report.get("event_risk")
    if isinstance(section, list):
        section = {"rows": section}
    if not isinstance(section, dict) or not isinstance(section.get("rows"), list):
        return Page(source, as_of=stamp, reason="El corte no publicó un productor autorizado de Event Risk. GDELT está retirado.")
    entries = section["rows"]
    if not all(isinstance(row, dict) for row in entries):
        return Page(source, as_of=stamp, reason="El productor publicó una lista de eventos con formato inválido.")
    evidence_source = section.get("source") or "Sección event_risk de CURRENT.json"
    rows = []
    for item in entries:
        event_at = item.get("as_of") or item.get("known_at") or item.get("published_at")
        if event_at and (not utc_clock(event_at) or not utc_clock(stamp) or utc_clock(event_at) > utc_clock(stamp)):
            return Page(source, as_of=stamp, reason="Un evento tiene un reloj inválido o posterior al corte que lo contiene.")
        rows.append({**item, "as_of": event_at, "source": item.get("source") or evidence_source,
                     "mode": "SHADOW", "decision_effect": "Observación sin autoridad de admisión",
                     "cut_at": stamp, "entry_authority": False})
    measured = section.get("total", len(rows))
    if type(measured) is not int or measured < len(rows):
        return Page(source, as_of=stamp, reason="El denominador publicado no concuerda con los eventos del corte.")
    if not rows and (measured or section.get("state") in {"SOURCE_UNAVAILABLE", "NOT_PUBLISHED", "NO_VERIFICADO"}):
        return Page(source, as_of=stamp, reason="La sección no publicó registros verificables en este corte.")
    scope = f"{len(rows)} eventos disponibles sobre {measured} en el corte de {evidence_source}"
    if not live:
        scope += " · última generación histórica validada"
    return Page(source, rows[p.offset:p.offset + 10], len(rows), "AVAILABLE", p.offset, stamp,
                scope if rows else "", empty_message="0 eventos observados en la sección publicada · " + str(evidence_source))


def render(p, destination, tab):
    if tab == "resumen":
        return render_table(p, destination, tab, p.balances(), "Patrimonio y exposición por moneda", BALANCES, BALANCE_DETAIL,
                            note="La valuación conserva por separado ARS, USD, USD_MEP y USD_CCL.")
    if tab == "limites":
        def detail(row):
            columns = fields("baseline_equity|Patrimonio base diario|money;last_equity|Patrimonio evaluado|money;daily_loss|Pérdida neta diaria medida|money;latch_state|Activación del límite;detail|Motivo de DailyRisk;evaluated_at|Evaluado|datetime;source|Fuente")
            if row.get("latched_at") or row.get("state") == "LATCHED":
                columns += fields("latched_at|Corte activado desde|datetime")
            return columns
        return render_table(p, destination, tab, p.risk(), "Límites diarios PAPER por moneda", DAILY_RISK, detail,
                            identity=False, evidence=False,
                            note="DailyRisk evalúa la pérdida diaria de valuación y el resultado realizado por moneda. Los topes de estrategia y familia figuran en los recibos de admisión de cada operación (trade_gate_evaluations).")
    if tab == "exposicion":
        currency = p.filters.get("currency")
        scope = (f"Moneda de la exposición <strong>{e(currency)}</strong> · "
                 "<a class='button' href='/riesgo/exposicion'>Ver todas las monedas</a>"
                 if currency else "Exposición de todas las monedas")
        return f"<p class='source-line'>{scope}</p>" + render_table(p, destination, tab, p.exposure(), "Exposición de posiciones PAPER abiertas",
                            fields("symbol|Posición;currency|Moneda;remaining_quantity|Cantidad remanente|number;exposure|Exposición a la marca|money;equity_share|Proporción del patrimonio en su moneda|percent"),
                            fields("family|Familia;market|Mercado;settlement|Plazo;mark|Marca por unidad|money;mark_as_of|Reloj del libro|datetime;equity_as_of|Reloj del patrimonio|datetime;cash_multiplier|Factor monetario"),
                            identity=False, evidence=False,
                            note="La valuación usa la cantidad residual y la marca vigente. La proporción exige patrimonio de la misma moneda y del mismo corte.")
    if tab in {"posiciones", "liquidez"}:
        return render_table(p, destination, tab, p.positions(), dict(destination.tabs)[tab], POSITIONS, POSITION_DETAIL,
                            note="La liquidez de salida exige un libro vigente de la variante.")
    if tab == "pnl":
        return render_table(p, destination, tab, p.performance(), "PnL y drawdown por moneda · cierres", PERFORMANCE, PERFORMANCE_DETAIL,
                            note="El ledger atribuye el resultado realizado y los costos por estrategia, familia y moneda.")
    return render_table(p, destination, tab, event_risk_page(p), "Event Risk · observación SHADOW",
                        fields("symbol|Identidad;mode|Canal|status;state|Evento|status;as_of|Reloj del evento|datetime;reason|Motivo"),
                        fields("decision_effect|Efecto;source|Fuente;cut_at|Reloj del corte|datetime"),
                        identity=False, evidence=False,
                        note="El corte identificado por la fuente conserva su autoridad observacional.")
