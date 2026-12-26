"""Risk facts, exits and currencies without re-running financial guards."""
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from bs_instrument_contracts import CASH_CURRENCIES
from cr_pending_settlement_diagnostics_hf6 import TZ, receipt_page

from .components import definition_list, e, fields, notice
from .paper_evidence import clock
from .projection import Page, age, decimal_amount, utc_clock
from .wealth_risk import currency_risk, portfolio_cut_status
from .view_common import (render_table, BALANCES, BALANCE_DETAIL, DAILY_RISK,
                          POSITIONS, POSITION_DETAIL, PERFORMANCE, PERFORMANCE_DETAIL)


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


def exposure_breakdown(p, balance):
    """Reproduce the broker's capital decomposition at the valuation clock in the same RO transaction."""
    import sqlite3
    from rc6_paper_family_lifecycle import fund_risk_snapshot, future_risk_snapshot

    store = p.store
    value = decimal_amount(balance.get("exposure"))
    at, currency = balance.get("measured_at"), balance["currency"]
    if value is None or age(at, p.now) is None or not store.columns("paper_family_lifecycle_events"):
        return {}
    try:
        funds = fund_risk_snapshot(store, currency, at, connection=store.connection)
        futures = future_risk_snapshot(store, currency, at, connection=store.connection)
        residual = value - funds["committed"] - funds["exposure"] - funds["redeeming"] - futures["collateral"]
        if residual < 0 or not residual.is_finite():
            return {}
        result = {"fund_pending": str(funds["committed"]), "fund_assets": str(funds["exposure"]),
                  "fund_redeeming": str(funds["redeeming"]), "future_margin": str(futures["collateral"]),
                  "spot_residual": str(residual),
                  # Separate economic risk from the capital included in NAV.
                  "future_notional": str(futures["exposure"]),
                  "future_margin_deficit": str(futures["margin_deficit"]),
                  "future_unrealized": str(futures["unrealized"]),
                  "future_stale": futures["stale"], "future_carry": futures["carry"],
                  "fund_stale": funds["stale"], "fund_unpriced": funds["unpriced"],
                  "future_quality": ("Marca vencida o exposición de otra rueda" if futures["stale"] or futures["carry"]
                                     else "Sin alerta en el corte de futuros"),
                  "fund_quality": ("Importe histórico sin NAV acreditado" if funds["unpriced"] else
                                   "Marca vencida" if funds["stale"] else "Sin alerta de valuación FCI")}
        # Replay status at the same cut. A later redemption cannot remove a holding.
        active = store.connection.execute("""
            WITH events AS (
                SELECT e.lifecycle_id,e.to_state,
                       row_number() OVER (PARTITION BY e.lifecycle_id
                           ORDER BY utc_clock(e.occurred_at) DESC,e.rowid DESC) AS rn,
                       CASE WHEN e.to_state='SUBSCRIBE_REQUESTED' AND json_valid(e.detail_json)
                       THEN json_extract(e.detail_json,'$.fci_entry_v1.redemption_terms.business_days') END AS days
                FROM paper_family_lifecycle_events e JOIN paper_family_lifecycle l USING(lifecycle_id)
                WHERE e.family='FCI' AND l.family='FCI' AND l.currency=? AND utc_clock(e.occurred_at)<=utc_clock(?)
            ), states AS (
                SELECT lifecycle_id, MAX(CASE WHEN rn=1 THEN to_state END) AS state, MAX(days) AS days
                FROM events GROUP BY lifecycle_id
            ) SELECT state,days,COUNT(*) AS n FROM states WHERE state<>'REDEEMED' GROUP BY state,days ORDER BY state,days
        """, (currency, at))
        groups = []
        for state, days, count in active:
            term = f"rescate en {days} días hábiles" if type(days) is int and days >= 0 else "plazo sin acreditar"
            groups.append(f"{count} {state} · {term}")
        result["fund_states"] = " / ".join(groups) or "Sin ciclos activos"
        return result
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError, sqlite3.Error):
        return {}
    except RuntimeError as exc:
        if str(exc) != "FUTURES_PARENT_SCHEMA_REQUIRED":
            raise
        return {}


def portfolio_bridge(p):
    """Whole-currency amounts stay separate from the paginated spot inventory."""
    sections = []
    balances = p.balances()
    cut = portfolio_cut_status(balances.rows, p.now)
    cut_fields = fields("cut_state|Integridad del corte patrimonial;common_cut|Reloj común|datetime;"
                        "observed_currencies|Monedas observadas;missing_currencies|Monedas sin asiento;"
                        "fx_consolidation|Patrimonio consolidado con FX")
    for row in balances.rows:
        if p.filters.get("currency") and row["currency"] != p.filters["currency"]:
            continue
        parts = exposure_breakdown(p, row)
        stress = currency_risk(row, parts, p.now)
        summary = fields("measured_at|Corte del patrimonio|datetime;cash|Caja disponible|exact_cash;"
                         "pending_proceeds|Cobros pendientes|exact_cash;exposure|Capital invertido o reservado|exact_cash;"
                         "caucion_principal|Principal en cauciones|exact_cash;caucion_accrued|Devengado de cauciones|exact_cash;"
                         "futures_unrealized_pnl|PnL no realizado de futuros|exact_cash;"
                         "equity|Patrimonio PAPER|exact_cash;reconciliation_state|Conciliación;"
                         "reconciliation_delta|Diferencia del asiento|exact_cash;"
                         "valuation_state|Calidad de valuación del corte;freshness|Vigencia del corte")
        breakdown = fields("spot_residual|Posiciones spot por diferencia|exact_cash;"
                           "future_margin|Garantía de futuros|exact_cash;fund_pending|FCI comprometido|exact_cash;"
                           "fund_assets|FCI en tenencia|exact_cash;fund_redeeming|FCI en rescate|exact_cash;"
                           "fund_states|Estados FCI y plazo de rescate;fund_quality|Calidad de la marca FCI;"
                           "future_notional|Nocional bruto de futuros al corte (fuera del patrimonio)|exact_cash;"
                           "future_margin_deficit|Déficit de garantía de futuros al corte|exact_cash;"
                           "future_quality|Calidad del nocional de futuros")
        scenario = fields("scenario_state|Estado de la sensibilidad;scenario_spot_loss|Merma del valor spot (10%)|exact_cash;"
                          "scenario_fund_loss|Merma FCI en tenencia o rescate (5%)|exact_cash;"
                          "scenario_future_loss|Movimiento adverso por posición futura (10%)|exact_cash;"
                          "scenario_loss|Merma hipotética del patrimonio|exact_cash;"
                          "scenario_loss_percent|Merma sobre patrimonio positivo|percent;"
                          "scenario_nav|Patrimonio tras sensibilidad|exact_cash;"
                          "future_variation_beyond_collateral|Variación adversa que excedería garantía registrada|exact_cash")
        sections.append(f"<h3>{e(row['currency'])} · cartera completa</h3>" + definition_list(row, summary)
                        + (definition_list({**row, **parts}, breakdown) if parts else
                           notice("El ledger no acredita la composición de la exposición en este corte."))
                        + definition_list({**row, **stress}, scenario))
    if not sections:
        sections.append(notice("Sin un asiento de patrimonio verificable para desglosar la exposición."))
    return ("<section class='panel'><h2>Riesgo patrimonial integral PAPER · observación</h2>"
            + definition_list(cut, cut_fields)
            + "<p>No se suman ARS, USD, USD_MEP y USD_CCL: falta una conversión FX aprobada para este corte. "
            "Un corte común no acredita por sí mismo precios actuales ni liquidación efectiva.</p>"
            "<h3>Composición de la exposición y conciliación PAPER</h3>"
            "<p>El capital invertido o reservado incluye posiciones spot, garantías de futuros y FCI. No mide exposición económica nocional, bruta o neta de derivados. No es un límite de pérdida. La caja, los cobros pendientes, "
            "las cauciones y el PnL de futuros se computan por separado una sola vez.</p>"
            "<p>La sensibilidad es una prueba aritmética sobre importes del corte: -10% al valor spot, "
            "-5% al FCI en tenencia/rescate y 10% adverso por posición futura sobre nocional bruto (largo o corto). "
            "No es una caída de subyacentes, un pronóstico ni un límite de pérdida. No supone el rescate ni la cobranza "
            "inmediatos, no modela costos de liquidación, insolvencias, correlaciones, opciones no lineales o el riesgo "
            "de FCI comprometido. La variación que excede garantía no equivale al cálculo contractual de margen.</p>"
            + "".join(sections) +
            "<h3>Liquidez, obligaciones y horizonte</h3>"
            "<p>Corto plazo: sólo la caja disponible es caja; cobros pendientes, cauciones, garantías, suscripciones "
            "y rescates FCI no se liberan por una proyección. Consultá sus recibos, términos y vencimientos; "
            "la liquidez de salida exige el libro de la variante (BID largo / ASK corto).</p>"
            "<p>1, 3 y 12 meses o más: los historiales por instrumento no acreditan un mandato patrimonial, "
            "una obligación futura, ni el porcentaje de cartera asignado a un objetivo. Escalera consolidada "
            "de caja y pasivos por vencimiento, concentración por emisor/subyacente, duración/DV01 de deuda, "
            "descomposición de fondos, factores, volatilidad, crédito y escenarios correlacionados no acreditados: faltan recibos homogéneos para medirlos. No se infieren valores cero ni se modifica una política de cierre.</p>"
            "<p><a href='/riesgo'>Caja y recibos por moneda</a> · "
            "<a href='/riesgo/liquidez'>Liquidez y supervisión de salidas</a> · "
            "<a href='/trading/tesoreria'>Tenencias y rescates FCI</a> · "
            "<a href='/trading/cauciones'>Vencimientos de cauciones</a> · "
            "<a href='/trading?inversion=cartera&amp;horizonte=12'>Historial por instrumento a 12 meses</a>"
            "</p></section>")


def _reserved_funds(p):
    """Match portfolio_capacity's unpaid subscriptions, never the latest parent state alone."""
    from decimal import Decimal
    from bs_instrument_contracts import decimal_value
    from rc6_fund_paper_runtime import NATIVE_SCHEMA, validate_native_lifecycle
    from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
    from rc6_paper_runtime_safety import MAX_OPEN_PER_FAMILY

    cut = utc_clock(p.now)
    errors = len(p.store.errors)
    # Resolve only the open automatic ARS cycles. A future payment must not
    # erase yesterday's reserve. Skip closed histories before reading any NAV.
    rows = p.store.query("""
        SELECT l.lifecycle_id, l.state, l.updated_at, l.ledger_total, s.amount,
               utc_clock(s.occurred_at) AS opened, json_valid(s.detail_json) AS valid,
               CASE WHEN json_valid(s.detail_json)
                    THEN json_extract(s.detail_json,'$.fci_entry_v1.schema') END AS model,
               (SELECT v.to_state FROM paper_family_lifecycle_events v
                WHERE v.family='FCI' AND v.lifecycle_id=l.lifecycle_id AND utc_clock(v.occurred_at)<=?
                ORDER BY v.rowid DESC LIMIT 1) AS phase
        FROM paper_family_lifecycle l LEFT JOIN paper_family_lifecycle_events s
            ON s.lifecycle_id=l.lifecycle_id AND s.family='FCI' AND s.to_state='SUBSCRIBE_REQUESTED'
        WHERE l.family='FCI' AND l.currency='ARS' AND l.lifecycle_id GLOB ?
          AND COALESCE(utc_clock(s.occurred_at),'')<=?
          AND (l.state!='REDEEMED' OR COALESCE(utc_clock(l.updated_at),'Z')>? OR NOT EXISTS (
              SELECT 1 FROM paper_family_lifecycle_events r
              WHERE r.family='FCI' AND r.lifecycle_id=l.lifecycle_id AND r.to_state='REDEEMED'
                AND utc_clock(r.occurred_at)=utc_clock(l.updated_at) AND decimal_sign(r.amount)=1))
        LIMIT ?""", (cut, FCI_PARKING_PREFIX + "*", cut, cut, MAX_OPEN_PER_FAMILY + 1))
    if (len(p.store.errors) != errors or len(rows) > MAX_OPEN_PER_FAMILY
            or len({r["lifecycle_id"] for r in rows}) != len(rows)):
        raise ValueError("FCI_RESERVE_UNVERIFIED")
    result = dict.fromkeys(("pending", "held", "redeeming", "principal", "marked"), Decimal(0))
    phases = {"SUBSCRIBE_REQUESTED": "pending", "PENDING": "pending", "NAV_APPLIED": "pending",
              "SETTLED": "held", "NAV_MARKED": "held", "REDEEM_REQUESTED": "redeeming"}
    dates = set()
    for row in rows:
        group = phases[row["phase"]]
        principal = -decimal_value(row["amount"], "FCI debit")
        if not row["opened"] or not row["valid"] or principal <= 0 or (utc_clock(row["updated_at"]) <= cut and
                (row["phase"] != row["state"] or decimal_amount(row["ledger_total"]) != -principal)):
            raise ValueError("FCI_PRINCIPAL_MISMATCH")
        result[group] += principal
        result["principal"] += principal
        if row["model"] == NATIVE_SCHEMA:
            fact = validate_native_lifecycle(p.store.connection, row["lifecycle_id"], p.now)
            if fact["state"] != row["phase"] or fact["paid"] != principal:
                raise ValueError("FCI_RECEIPT_MISMATCH")
            if group != "pending" and result["marked"] is not None:
                result["marked"] += fact["value"]
                dates.add(fact["mark"]["valuation_date"])
        elif group != "pending":
            result["marked"] = None
    if dates and result["marked"] is not None:
        result["dates"] = " · ".join(sorted(dates))
    return dict(result, currency="ARS", count=len(rows), cut=p.now.isoformat())


def _fund_budget(p, principal):
    """What today's admission settings would imply on the dated ARS base."""
    import os
    from rc6_fund_treasury import enabled, share as budget_share

    if p.market_provider != "IOL_REST" or not p.store.columns("paper_daily_risk"):
        return {}
    rows = p.store.query("""SELECT day,baseline_equity,limit_pct,loss_budget,evaluated_at,state
        FROM paper_daily_risk WHERE currency='ARS' AND day<=? ORDER BY day DESC LIMIT 2""",
        (p.now.astimezone(TZ).date().isoformat(),))
    if not rows or (len(rows) > 1 and rows[0]["day"] == rows[1]["day"]):
        return {}
    row = rows[0]
    at = clock(row["evaluated_at"])
    base, hard, loss = (decimal_amount(row[k]) for k in ("baseline_equity", "limit_pct", "loss_budget"))
    soft = decimal_amount(os.getenv("PAPER_DAILY_SOFT_STOP_PCT"))
    current_hard = decimal_amount(os.getenv("MAX_DAILY_LOSS_PCT"))
    share = budget_share() if enabled() else None
    if (not at or at > p.now or at.astimezone(TZ).date().isoformat() != row["day"]
            or row["state"] not in {"READY", "LATCHED", "STALE_MARKS"}
            or None in (base, hard, soft, share, current_hard)
            or not (0 < soft <= current_hard <= 100 and 0 < share <= 1)
            or not (base > 0 and 0 < hard <= 100 and loss == base * hard / 100)):
        return {}
    budget = base * soft / 100
    return dict(baseline=base, evaluated=row["evaluated_at"], soft=soft, budget=budget,
                fraction=100 * principal / budget, maximum=100 * share, ceiling=budget * share)


def fund_risk_panel(p):
    import sqlite3

    if p.filters.get("currency") not in (None, "", "ARS"):
        return ""
    heading = "<section class='panel' data-fci-risk><h2>Riesgo de FCI automáticos · ARS</h2>"
    try:
        if not all(p.store.columns(table) for table in ("paper_family_lifecycle", "paper_family_lifecycle_events")):
            raise ValueError("FCI_LEDGER_MISSING")
        data = _reserved_funds(p)
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        return heading + notice("Falta conciliar las suscripciones y los pagos de fondos en ARS.") + "</section>"
    columns = fields("cut|Corte de fondos|datetime;count|Suscripciones sin pago de rescate|count;"
                     "principal|Principal reservado hasta el pago|exact_cash;pending|Pendiente de liquidar|exact_cash;"
                     "held|Principal de tenencias liquidadas|exact_cash;redeeming|Principal en rescate|exact_cash")
    if data.get("dates"):
        columns += fields("marked|Valor de tenencias y rescates a las últimas cuotapartes|money;dates|Fechas de valuación")
    try:
        budget = _fund_budget(p, data["principal"])
    except (ArithmeticError, ValueError, TypeError):
        budget = {}
    if budget:
        columns += fields("evaluated|Evaluación de referencia|datetime;baseline|Capital base diario|money;"
                          "soft|Freno de aperturas vigente|percent;budget|Presupuesto proyectado de riesgo|money;"
                          "fraction|Porción ocupada por FCI|percent;maximum|Tope de FCI para nuevas suscripciones|percent;"
                          "ceiling|Tope proyectado de principal FCI|money")
        note = ("La simulación aplica la política vigente al último capital base indicado. "
                "Para conocer el límite histórico y el margen de otras operaciones hace falta verificar "
                "las reglas de esa rueda y el resto de la cartera.")
        if data["principal"] >= budget["ceiling"]:
            note += " El principal ya alcanza o supera el tope para nuevas suscripciones."
    else:
        note = "Falta una base diaria de ARS conciliada con fecha y límites verificables para calcular la proporción."
    if data["marked"] is None:
        note += " Falta una cuotaparte verificada para calcular el valor conjunto de las tenencias y rescates."
    return (heading + definition_list({**data, **budget}, columns) +
            "<p>Porota reserva el importe suscripto hasta acreditar el rescate, aunque cambie el valor de las "
            "cuotapartes. Un rescate solicitado aún no devuelve efectivo a la caja.</p>"
            f"<p>{note}</p><a href='/trading/tesoreria#fondos'>Ver suscripciones y rescates</a></section>")



# A book with positive depth is not a guarantee that an entire residual lot
# can exit, nor is the most recent valuation necessarily an executable quote.
# Preserve the exact quote-reader and ledger terms rather than inferring a fill.
EXIT_LIQUIDITY = fields(
    "symbol|Instrumento;executable_mark|Liquidez de salida observada|status;"
    "remaining_quantity|Cantidad remanente verificada|exact_number;"
    "bid_depth|Profundidad del lado de salida|exact_number;"
    "exit_quote_price|Precio de salida observado|exact_cash;"
    "exit_quote_at|Reloj del libro de salida|datetime;exit_state|Supervisor de salida|status")


def exit_liquidity_detail(row):
    # Keep the observed book clock separate from the valuation and supervision
    # clocks. The existing receipt also distinguishes BID from ASK by side.
    core = fields("side|Lado de la posición;unit|Unidad contractual;"
                  "exit_quote_received_at|Recepción del libro de salida|datetime;"
                  "mark|Marca indicativa|exact_cash;mark_as_of|Reloj de la marca|datetime;"
                  "freshness|Frescura de la marca (no del libro de salida)|status;"
                  "supervised_at|Última supervisión|datetime;exit_due_at|Intención de salida desde|datetime;"
                  "exit_reason|Motivo de salida o bloqueo;"
                  "sale_summary|Ventas parciales;estimated_exit_cost|Costo estimado de salida con tarifa PAPER de entrada, sin rebaja|exact_cash;"
                  "trajectory_coverage|Cobertura y lado de los libros;trajectory_reason|Alcance de la medición")
    retained = {"maxhold_at", "maxhold_remaining", "eod_at", "eod_remaining", "trigger", "workers",
                "exit_original_cause", "exit_original_assessment", "exit_latest_assessment",
                "exit_remaining_before", "exit_first_fill_latency_ms", "exit_final_fill_latency_ms",
                "features.fixed_income_runtime_evidence.depth_size_unit", "entry_economic_scope",
                "entry_economic_scope_reason", "observed_liquidation_net"}
    return core + tuple(field for field in POSITION_DETAIL(row)
                        if field.key in retained or field.key.startswith("carry."))


def render_exit_liquidity(p, destination, tab):
    page = p.positions()
    # Missing receipts never become a zero depth or a claim of no blocked exits.
    for row in page.rows:
        row.setdefault("remaining_quantity_reason", "El ledger no acredita la cantidad remanente de esta posición.")
        row.setdefault("exit_state_reason", "Falta un estado de intención de salida acreditado para esta posición.")
        row.setdefault("exit_due_at_reason", "El ledger no publica una intención de salida acreditada en este corte.")
        row.setdefault("supervised_at_reason", "El ledger no publica un reloj de supervisión para esta posición.")
    page.empty_message = "Sin posiciones spot PAPER abiertas en el ledger consultado."
    return ("<p class='source-line'><a class='button' href='/riesgo/posiciones'>Ver posiciones y exposición individual</a> "
            "<a class='button' href='/en-vivo/capacidad'>Consultar reserva y prioridad de lecturas de salida</a> "
            "<a href='/trading/tesoreria'>Rescates FCI</a> · <a href='/trading/cauciones'>Vencimientos de cauciones</a></p>"
            + render_table(p, destination, tab, page, "Liquidez de salida de posiciones PAPER · libro spot", EXIT_LIQUIDITY,
                           exit_liquidity_detail, note=("Cantidad remanente: ledger PAPER y ventas conciliadas. Intención y supervisión: recibos EXIT. Precio, profundidad y reloj: "
                           "market_snapshots, libro exacto de mercado validado al corte. Profundidad del lado de salida (BID para largo, ASK para corto); su unidad puede diferir de la del lote. "
                           "Un libro fresco con profundidad positiva no acredita capacidad de cerrar todo el remanente ni continuidad de ejecución. "
                           "La reserva de lecturas del selector es una medición aparte, no una garantía individual de salida.")))


def render(p, destination, tab):
    if tab == "resumen":
        balances = p.balances()
        if p.filters.get("caja") == "cobros":
            return cash_receipts(p, destination, tab, balances)
        def balance_detail(row):
            difference = ("component_gap|Diferencia antes de cotejar futuros|exact_cash"
                          if row.get("component_gap") is not None
                          else "reconciliation_delta|Diferencia de conciliación|exact_cash")
            return BALANCE_DETAIL + fields(difference)

        links = " ".join(f"<a class='button' href='/riesgo?{e(urlencode({'caja': 'cobros', 'currency': row['currency']}))}'>"
                         f"Ver recibos {e(row['currency'])}</a>" for row in balances.rows)
        return render_table(p, destination, tab, balances, "Patrimonio y caja PAPER por moneda", BALANCES, balance_detail,
                            identity=False, evidence=False,
                            note="Cada patrimonio se coteja con caja disponible, cobros a liquidar, exposición, capital y "
                                 "devengamiento de cauciones y PnL no realizado de futuros del mismo asiento.") + links + (
                                "<p><a class='button' href='/riesgo/exposicion'>Evaluar riesgo patrimonial, liquidez y horizonte</a></p>"
                            ) + fund_risk_panel(p)
    if tab == "limites":
        def detail(row):
            columns = fields("baseline_equity|Patrimonio base diario|money;last_equity|Patrimonio evaluado|money;daily_loss|Pérdida neta diaria medida|money;latch_state|Activación del límite;detail|Motivo de DailyRisk;evaluated_at|Evaluado|datetime;source|Fuente")
            if row.get("latched_at") or row.get("state") == "LATCHED":
                columns += fields("latched_at|Corte activado desde|datetime")
            return columns
        return render_table(p, destination, tab, p.risk(), "Límites diarios PAPER por moneda", DAILY_RISK, detail,
                            identity=False, evidence=False,
                            note="DailyRisk publica la pérdida diaria por moneda. El estado del productor no certifica por sí solo la base de cálculo ni el riesgo patrimonial agregado. El límite duro activa protección; no garantiza una pérdida máxima. Los topes de estrategia y familia figuran en los recibos de admisión (trade_gate_evaluations).") + fund_risk_panel(p)
    if tab == "exposicion":
        currency = p.filters.get("currency")
        scope = (f"Moneda de la exposición <strong>{e(currency)}</strong> · "
                 "<a class='button' href='/riesgo/exposicion'>Ver todas las monedas</a>"
                 if currency else "Exposición de todas las monedas")
        return f"<p class='source-line'>{scope}</p>" + portfolio_bridge(p) + render_table(
                            p, destination, tab, p.exposure(), "Exposición de posiciones PAPER abiertas · libro spot",
                            fields("symbol|Posición;currency|Moneda;remaining_quantity|Cantidad remanente|number;exposure|Exposición a la marca|money;equity_share|Proporción del patrimonio en su moneda|percent"),
                            fields("family|Familia;market|Mercado;settlement|Plazo;mark|Marca por unidad|money;mark_as_of|Reloj del libro|datetime;equity_as_of|Reloj del patrimonio|datetime;cash_multiplier|Factor monetario"),
                            identity=False, evidence=False,
                            note="La valuación usa la cantidad residual y la marca vigente. La proporción exige patrimonio de la misma moneda y del mismo corte.")
    if tab == "posiciones":
        return (portfolio_bridge(p) + render_table(
                            p, destination, tab, p.positions(), dict(destination.tabs)[tab] + " · libro spot", POSITIONS, POSITION_DETAIL,
                            note="La liquidez de salida exige un libro vigente de la variante.")
                + "<p><a class='button' href='/riesgo/liquidez'>Ver liquidez de salida de las posiciones</a></p>")
    if tab == "liquidez":
        return render_exit_liquidity(p, destination, tab)
    if tab == "pnl":
        detail = tuple(field for field in PERFORMANCE_DETAIL if field.key not in {"drawdown", "holding_time"})
        return render_table(p, destination, tab, p.performance(), "PnL por moneda · cierres PAPER · ledger de posiciones", PERFORMANCE, detail,
                            identity=False, evidence=False,
                            note="El ledger paper_positions atribuye el resultado realizado y los costos por estrategia, familia y moneda. "
                                 "No suma las cauciones liquidadas de su ledger nativo ni mide el patrimonio completo. "
                                 "El promedio neto por cierre es histórico, no un pronóstico. El resultado de cierres no es drawdown patrimonial.") + (
                            "<p><a class='button' href='/analitica/contrafactuales?channel=rendimiento'>Consultar drawdown de cartera PAPER ARS · Rendimiento real</a></p>")
    return render_table(p, destination, tab, event_risk_page(p), "Event Risk · observación SHADOW",
                        fields("symbol|Identidad;mode|Canal|status;state|Evento|status;as_of|Reloj del evento|datetime;reason|Motivo"),
                        fields("decision_effect|Efecto;source|Fuente;cut_at|Reloj del corte|datetime"),
                        identity=False, evidence=False,
                        note="El corte identificado por la fuente conserva su autoridad observacional.")

