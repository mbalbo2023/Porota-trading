"""Family-specific fields never fall back to an equity signal."""
from .components import fields, metric, notice
from .projection import UNKNOWN, freshness
from .datasets import shadow_rows, family_summary
from .view_common import render_table, CATALOG, CATALOG_DETAIL, OPPORTUNITIES, OPPORTUNITY_DETAIL

FAMILY_GROUPS = {
    "equity-spot": ("ACCIONES", "CEDEARS", "CEDEAR", "ETF", "ETFS"),
    "scalping": ("ACCIONES", "CEDEARS", "CEDEAR", "ETF", "ETFS"),
    "renta-fija": ("BONOS", "LETRAS", "OBLIGACIONES", "ON", "OBLIGACIONES_NEGOCIABLES"),
    "derivados": ("OPCIONES", "FUTUROS"),
    "cauciones": ("CAUCIONES", "CAUCION"),
    "tesoreria": ("FCI",),
}
FAMILY_DETAILS = {
    "equity-spot": fields("metadata.spread|Spread;metadata.depth|Profundidad;metadata.samples|Muestras|number;metadata.momentum|Momentum;metadata.rvol|RVOL;metadata.microstructure|Microestructura;metadata.signal|Señal|status;metadata.economics|Economics|status;metadata.risk|Risk|status;metadata.exits|Salidas;metadata.cedear_ratio|Ratio CEDEAR;metadata.underlying|Underlying CEDEAR;metadata.underlying_clock|Reloj underlying|time"),
    "scalping": fields("metadata.intraday_contract|Contrato intradía|status;metadata.warmup_progress|Warmup;metadata.achieved_cadence|Cadencia lograda;metadata.spread|Spread;metadata.depth|Profundidad;metadata.economics|Economics|status;metadata.maxhold_at|MaxHold|time;metadata.eod_at|EOD|time;metadata.paper_positions|Posiciones PAPER"),
    "renta-fija": fields("metadata.nominal_unit|Convención nominal;metadata.price_convention|Convención de precio;metadata.maturity|Vencimiento|time;metadata.coupon|Cupón;metadata.cashflows|Cashflows verificados;metadata.yield|TIR validada;metadata.duration|Duration validada;metadata.parity|Paridad;metadata.accrued|Devengado|money;metadata.liquidity|Liquidez;metadata.spread|Spread;metadata.depth|Profundidad;metadata.carry|Carry;metadata.strategy_status|Estado de estrategia|status"),
    "derivados": fields("metadata.contract|Contrato exacto;metadata.underlying|Underlying;metadata.right|Call / put;metadata.strike|Strike|money;metadata.expiry|Expiry|time;metadata.multiplier|Multiplicador;metadata.tick|Tick;metadata.iv|IV fresca/validada;metadata.greeks|Greeks frescos/validados;metadata.open_interest|OI fresco/validado;metadata.margin|Semántica de margen/reserva;metadata.variation|Variación de futuros;metadata.lifecycle|Expiry/EOD lifecycle;metadata.entry_authority|Autoridad especializada"),
    "cauciones": fields("metadata.settled_free_cash|Caja libre liquidada|money;metadata.rate|Tasa;metadata.tenor|Plazo;metadata.minimum|Mínimo verificado;metadata.step|Incremento verificado;metadata.costs|Costos|money;metadata.maturity|Vencimiento|time;metadata.opportunity_cost|Costo de oportunidad|money;metadata.sweep_state|Estado allocation/sweep|status;metadata.strategy_status|Estado de estrategia|status"),
    "tesoreria": fields("metadata.nav_clock|NAV clock|time;metadata.subscription_state|Suscripción|status;metadata.redemption_state|Rescate|status;metadata.liquidity_horizon|Horizonte de liquidez;metadata.strategy_status|Estado de estrategia|status"),
}
STRATEGIES = fields("family|Familia;strategy|Estrategia;status|Estado de estrategia|status;entry_authority|Autoridad de entrada;ready|Aptas en catálogo|number")
STRATEGY_DETAIL = fields("lifecycle_owner|Lifecycle owner;eligible|Eligible|number;tradeable|Tradeable|number;hot|HOT|number;cadence|Cadencia;as_of|Última evaluación|time;open_positions|Posiciones abiertas|number;trades_today|Operaciones hoy|number;net_pnl|PnL neto|money;blocker|Principal bloqueo;source_authority|Autoridad de fuente")


def family_detail_fields(family, tab=None):
    group = tab or next((name for name, members in FAMILY_GROUPS.items() if family in members), None)
    excluded = set()
    if group == "equity-spot" and family not in {"CEDEAR", "CEDEARS"}:
        excluded = {"metadata.cedear_ratio", "metadata.underlying", "metadata.underlying_clock"}
    if family == "FUTUROS":
        excluded = {"metadata.right", "metadata.strike", "metadata.iv", "metadata.greeks"}
    if family == "OPCIONES":
        excluded = {"metadata.variation"}
    return tuple(field for field in FAMILY_DETAILS.get(group, ()) if field.key not in excluded)


def render(p, destination, tab):
    if tab == "resumen":
        page = shadow_rows(p, "strategies")
        if not page.rows:
            page = family_summary(p)
        return render_table(p, destination, tab, page, "Routing de familias · evaluación SHADOW", STRATEGIES, STRATEGY_DETAIL,
                            aggregate=True,
                            note="Estas filas provienen del puente de observación sin writer. OBSERVE_ONLY aquí no describe al observer PAPER: sus posiciones y decisiones factuales están en En Vivo. HOT prioriza observación, no es BUY. Readiness no concede entry_authority.")
    if tab == "cauciones":
        decisions = p.filters.get("caucion_view") == "decisiones"
        selected = "decisiones" if decisions else "colocaciones"
        sweep = p.store.one("paper_caucion_cash_sweep_state")
        sweep_fresh = freshness(sweep.get("heartbeat_at"), p.now, 30)
        sweep_state = sweep.get("state") if sweep_fresh == "FRESH" else UNKNOWN
        sweep_reason = ("El último heartbeat de cauciones venció." if sweep_fresh == "STALE" else
                        "La observación no aporta un heartbeat y un estado vigentes de cauciones.")
        previous = sweep.get("state")
        last_state = f"Último estado registrado · {previous}" if previous and previous != UNKNOWN else "Falta un estado previo publicado."
        cards = "<div class='metric-grid'>" + "".join((
            metric("Cash sweep cauciones", sweep_state, last_state, kind="status", reason=sweep_reason),
            metric("Órdenes reales · sweep", sweep.get("real_orders_sent") if sweep_fresh == "FRESH" else None,
                   "Contador factual con heartbeat vigente", kind="number", reason=sweep_reason))) + "</div>"
        links = "".join(
            f"<a class='button' href='/trading/cauciones?caucion_view={key}' "
            f"{'aria-current=page' if selected == key else ''}>{label}</a>"
            for key, label in (("colocaciones", "Colocaciones PAPER"), ("decisiones", "Decisiones / HOLD")))
        lead = ("<p class='source-line'>Trading — Cauciones · Historial PAPER y readiness actual se muestran separados.</p>"
                + cards + notice("Cauciones simuladas: caja liquidada, tasa/plazo, reserva y riesgo se evalúan antes de colocar. "
                       "Un registro PAPER no acredita una orden ni una tasa ejecutable actual.")
                + f"<nav class='pager' aria-label='Vistas de cauciones'>{links}</nav>"
                + "<p class='source-line'>Catálogo y contrato · <a href='/instrumentos/buscador?family=CAUCIONES'>CAUCIONES</a> "
                  "· <a href='/instrumentos/buscador?family=CAUCION'>CAUCION</a>. " +
                  ("IOL REST es la fuente operativa. La decisión exige una tasa y un reloj de libro acreditados."
                   if getattr(p, "market_provider", "PPI") == "IOL_REST" else
                   "PPI es identidad primaria. IOL aporta referencia complementaria.") + "</p>")
        if decisions:
            return lead + render_table(
                p, destination, tab, p.cauciones(decisions=True), "Decisiones de asignación · incluso HOLD",
                fields("evaluated_at|Evaluado|time;status|Resultado PAPER|status;reason|Motivo;principal|Principal seleccionado|money;paper_id|Colocación PAPER"),
                fields("request_id|Solicitud;selected|Oferta seleccionada;candidates|Ofertas evaluadas;entry_authority|Autoridad"),
                note="HOLD es una decisión durable; no equivale a una colocación ni a una falla de proveedor.")
        return lead + render_table(
            p, destination, tab, p.cauciones(), "Colocaciones caución · ledger PAPER",
            fields("opened_at|Apertura|time;status|Estado|status;currency|Moneda;principal|Principal|money;tna_percent|TNA (%)|percent;maturity_at|Vencimiento|time"),
            fields("paper_id|ID PAPER;request_id|Solicitud;instrument_id|Instrumento;source|Fuente de oferta;interest_days|Días de interés|number;day_count_basis|Base días|number;gross_interest|Interés bruto|money;total_fees|Costos|money;net_interest|Interés neto estimado|money;fee_payment|Pago de gastos;settled_at|Liquidación|time;terms|Términos conservados;freshness|Frescura de tasa actual|status"),
            note="TNA registrada en la colocación (fracción × 100); no representa cotización actual. Interés neto = bruto menos costos registrados.")
    note = {"equity-spot": "ACCIONES / CEDEARS / ETF: signal, economics y risk conservan autoridades independientes.",
            "scalping": "Scalping: HOT/WARM/DISCOVERY observan; warmup no reemplaza economics/risk ni MaxHold/EOD.",
            "renta-fija": "Renta fija usa convención nominal/precio y settlement propios. No hay fallback a momentum equity.",
            "derivados": "Opciones y futuros requieren el contrato exacto y un lifecycle especializado. Los datos derivados requieren un recibo propio vigente.",
            "tesoreria": "FCI usa NAV y plazos de suscripción/rescate; no se enruta por momentum scanner. Cauciones tiene su vista propia."}[tab]
    page = p.catalog(families=FAMILY_GROUPS[tab])
    return render_table(p, destination, tab, page, dict(destination.tabs)[tab], CATALOG,
                        lambda row: (*family_detail_fields(row.get("family"), tab), *CATALOG_DETAIL),
                        filters=True, catalog=True, note=note)
