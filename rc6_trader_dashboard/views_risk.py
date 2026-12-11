"""Risk facts, exits and currencies without re-running financial guards."""
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from bs_instrument_contracts import CASH_CURRENCIES
from cr_pending_settlement_diagnostics_hf6 import TZ, receipt_page

from .components import e, fields
from .paper_evidence import clock, number
from .projection import Page, age, utc_clock
from .view_common import (render_table, BALANCES, BALANCE_DETAIL, DAILY_RISK,
                          POSITIONS, POSITION_DETAIL, PERFORMANCE, PERFORMANCE_DETAIL)


BALANCE_COMPONENTS = ("cash", "pending_proceeds", "exposure", "caucion_principal", "caucion_accrued")
RECEIPTS = fields("ticker|Instrumento;closed_at|Venta|datetime;sale_kind|Tipo de venta;net_proceeds|Neto a cobrar|exact_cash;"
                  "expected_business_date|Fecha hábil esperada;modeled_available_at|Disponibilidad modelada PAPER|datetime;"
                  "settlement_status|Estado al corte")
RECEIPT_DETAIL = fields("currency|Moneda;settlement|Plazo;reference|Asiento del ledger;origin|Fuente del recibo;"
                        "basis|Base registrada;available_at|Hora registrada en el recibo|time;cut_at|Corte de caja|time")
SETTLEMENT_STATUS = {"PENDING_EXPECTED": "Pendiente hasta la frontera PAPER",
                     "PENDING_CONFIRMATION": "Pendiente de confirmación",
                     "AVAILABLE_NOW": "Disponible según el modelo PAPER",
                     "AVAILABLE_AFTER_FULL_SETTLEMENT_DATE": "Disponible tras completar la fecha de liquidación",
                     "INVALID_SETTLEMENT_RECEIPT": "Recibo sin liquidación verificable"}


def cash_receipts(p, destination, tab, balances):
    currencies = {row["currency"]: row for row in balances.rows if row["currency"] in CASH_CURRENCIES}
    currency = p.filters.get("currency") or ("ARS" if "ARS" in currencies else next(iter(currencies), "ARS"))
    cut_raw = currencies.get(currency, {}).get("measured_at")
    cut = clock(cut_raw)
    sale_day = p.filters.get("sale_day", "")
    source = "paper_sale_receivables + paper_spot_sales + paper_fi_native_sales"
    page = Page(source, as_of=cut_raw, reason="Falta un corte verificable para esta moneda.")
    if cut and cut <= p.now:
        cut_day = cut.astimezone(TZ).date()
        try:
            first = date.fromisoformat(sale_day) if sale_day else cut_day - timedelta(days=9)
            if first > cut_day or (sale_day and first.isoformat() != sale_day):
                raise ValueError
            end = (first if sale_day else cut_day) + timedelta(days=1)
        except (ValueError, OverflowError):
            page.reason = "Elegí una fecha ART de venta hasta la fecha del corte."
        else:
            scope = receipt_page(p.store, currency=currency, start=datetime.combine(first, time.min, TZ),
                                 end=datetime.combine(end, time.min, TZ), cut=cut, offset=p.offset)
            if scope is None:
                page.reason = "No se pudo leer el detalle de los recibos de venta."
            else:
                rows, total = scope
                for row in rows:
                    state = SETTLEMENT_STATUS.get(row["state"])
                    boundary = clock(row.get("modeled_available_at"))
                    if row["state"] == "PENDING_CONFIRMATION" and boundary:
                        state = ("Frontera cumplida · liberación de caja sin verificar" if boundary <= cut
                                 else "Pendiente hasta la frontera PAPER")
                    row.update(cut_at=cut_raw, settlement_status=state,
                               modeled_available_at_reason="El contrato no acredita una frontera PAPER.",
                               available_at_reason="El recibo PAPER no registra una hora de acreditación.")
                page = Page(source, rows, total, "AVAILABLE", p.offset, cut_raw,
                            empty_message="Sin ventas registradas para la moneda y las fechas elegidas.")
    options = "".join(f"<option value='{e(unit)}'{' selected' if unit == currency else ''}>{e(unit)}</option>"
                      for unit in sorted(currencies))
    nav = ("<form action='/riesgo' method='get'><input type='hidden' name='caja' value='cobros'>"
           "<label for='cash-currency'>Moneda</label> "
           f"<select id='cash-currency' name='currency'>{options}</select> "
           "<label for='cash-sale-day'>Fecha de venta ART</label> "
           f"<input id='cash-sale-day' type='date' name='sale_day' value='{e(sale_day)}'> "
           "<button type='submit'>Ver recibos</button> "
           "<a class='button' href='/riesgo'>Volver a patrimonio</a></form>")
    return nav + render_table(p, destination, tab, page, "Cobros de ventas PAPER", RECEIPTS, RECEIPT_DETAIL,
                              identity=False, evidence=False,
                              note="Sin seleccionar fecha se muestran los últimos diez días calendario hasta el corte. "
                                   "La fecha hábil esperada y la disponibilidad modelada se calculan por contrato. "
                                   "La tabla muestra ventas del período elegido. El total de cobros a liquidar viene del ledger.")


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
        balances = p.balances()
        if p.filters.get("caja") == "cobros":
            return cash_receipts(p, destination, tab, balances)
        for row in balances.rows:
            components = [number(row.get(key)) for key in BALANCE_COMPONENTS]
            equity = number(row.get("equity"))
            if equity is not None and all(value is not None for value in components):
                row["equity_adjustment"] = str(equity - sum(components))
        links = " ".join(f"<a class='button' href='/riesgo?{e(urlencode({'caja': 'cobros', 'currency': row['currency']}))}'>"
                         f"Ver recibos {e(row['currency'])}</a>" for row in balances.rows)
        return render_table(p, destination, tab, balances, "Patrimonio y caja PAPER por moneda", BALANCES, BALANCE_DETAIL,
                            identity=False, evidence=False,
                            note="Patrimonio = caja disponible + cobros a liquidar + exposición + capital en cauciones + "
                                 "caución devengada + ajuste implícito del corte. El motor incorpora en ese ajuste el PnL no "
                                 "realizado de futuros. El PnL realizado acumulado se informa aparte.") + links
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
        detail = tuple(field for field in PERFORMANCE_DETAIL if field.key not in {"drawdown", "holding_time"})
        return render_table(p, destination, tab, p.performance(), "PnL por moneda · cierres", PERFORMANCE, detail,
                            identity=False, evidence=False,
                            note="El ledger atribuye el resultado realizado y los costos por estrategia, familia y moneda.")
    return render_table(p, destination, tab, event_risk_page(p), "Event Risk · observación SHADOW",
                        fields("symbol|Identidad;mode|Canal|status;state|Evento|status;as_of|Reloj del evento|datetime;reason|Motivo"),
                        fields("decision_effect|Efecto;source|Fuente;cut_at|Reloj del corte|datetime"),
                        identity=False, evidence=False,
                        note="El corte identificado por la fuente conserva su autoridad observacional.")
