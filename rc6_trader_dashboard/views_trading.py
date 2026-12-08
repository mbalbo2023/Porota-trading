"""Family-specific fields never fall back to an equity signal."""
from .components import PAGE_REASONS, Field, clock_text, definition_list, e, fields, metric, notice, unverified
from .projection import UNKNOWN, freshness, json_object
from .datasets import shadow_rows, family_summary, paper_family_activity
from .navigation import view_path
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
STRATEGIES = fields("family|Familia;strategy|Estrategia;status|Estado de estrategia|status;entry_authority|Autoridad de entrada;ready|Aptas en catálogo|count;catalog_variants|Variantes en catálogo|count")
STRATEGY_DETAIL = fields("ledger_rows|Variantes evaluadas por el registro de aptitud|count;paused|Variantes con pausa explícita|count;catalog_as_of|Inventario de catálogo|time;readiness_as_of|Registro de aptitud|time;evaluated|Variantes distintas en el planificador|count;exit_priority|Variantes priorizadas por posición|count;signal_evaluated|Señales nativas evaluadas en selección|count;lifecycle_owner|Lifecycle owner;eligible|Eligible|number;tradeable|Tradeable|number;hot|HOT|number;cadence|Cadencia;as_of|Última evaluación|time;open_positions|Posiciones abiertas|number;trades_today|Operaciones hoy|number;net_pnl|PnL neto|money;blocker|Principal bloqueo;source_authority|Autoridad de fuente")
FAMILY_CATALOG = fields("family|Familia;candidates|Variantes en catálogo|count;ready|Aptas en catálogo|count")
FAMILY_CATALOG_DETAIL = fields("ledger_rows|Variantes en el registro de aptitud|count;paused|En pausa explícita|count;catalog_as_of|Último inventario de catálogo|time;readiness_as_of|Último chequeo de aptitud|time")
PAPER_FAMILY = fields("family|Familia;state|Estado PAPER;eligible|Variantes IOL|count;fresh_pairs|Pares frescos|count;reason|Motivo")
PAPER_FAMILY_DETAIL = (*fields("selected|Seleccionadas en el ciclo|count;catalog_variants|Variantes en catálogo|count;ready|Aptas en el registro de catálogo|count;as_of|Corte del escáner|time"),
                       *FAMILY_CATALOG_DETAIL)

SCALPING_REASONS = {
    "IOL_SCALPING_WINDOW_WARMING": "Las ventanas aún están reuniendo muestras.",
    "IOL_INTERVAL_VOLUME_UNVERIFIED": "Falta acreditar volumen en las ventanas observadas.",
    "IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE": "Las variantes priorizadas carecen de negocios recientes acreditados en este ciclo.",
    "IOL_SCALPING_REST_CONFIRMATION_PENDING": "Hay ventanas WebSocket completas que esperan confirmación REST de Current y libro.",
    "IOL_SCALPING_EVALUATING": "El worker verificó ventanas intradía.",
}


def family_catalog_note(shadow):
    if shadow.state == "AVAILABLE":
        return "El corte SHADOW publicó el enrutamiento sin filas. Se muestra la aptitud del catálogo."
    reason = PAGE_REASONS.get(shadow.reason, "El corte SHADOW no acredita el enrutamiento por familia.")
    return reason + " Se muestra la aptitud del catálogo."


def render_paper_family_status(p, destination, tab):
    path = view_path(destination, tab)
    from .family_execution import execution_link, render_execution
    if p.filters.get("family_view") == "motores":
        return family_view_link(destination, tab, shadow=False) + render_execution(p, path)
    if p.filters.get("family_view") == "fuentes":
        from .family_sources import render_references
        return family_view_link(destination, tab, shadow=False) + render_references(p, path)
    page = paper_family_activity(p)
    sources = (f"<nav class='pager' aria-label='Detalle por familia'>{execution_link(path)}"
               f"<a class='button' href='{e(path)}?family_view=fuentes'>Fuentes por familia</a></nav>")
    return family_view_link(destination, tab, shadow=True) + sources + render_table(
        p, destination, tab, page, "Seguimiento PAPER por familia", PAPER_FAMILY,
        PAPER_FAMILY_DETAIL, aggregate=True, identity=False, evidence=False, note=page.reason)


def family_view_link(destination, tab, *, shadow):
    href = view_path(destination, tab)
    if shadow:
        href += "?family_view=shadow"
    label = "Ver observación SHADOW" if shadow else "Volver a seguimiento PAPER"
    return f"<p class='source-line'><a class='button' href='{e(href)}'>{label}</a></p>"


def scalping_status(p):
    from datetime import timezone
    from .projection import TZ

    row = p.scalping_worker
    current = row["freshness"] == "FRESH"
    if not current:
        reason = ("Venció el último corte del worker SCALPING." if row["freshness"] == "STALE" else
                  "El worker SCALPING no publicó un corte con hora válida.")
        return notice(reason)

    cut = "Corte del worker · " + clock_text(row["as_of"])
    detail = json_object(row.get("detail"))
    reason = SCALPING_REASONS.get(detail.get("reason")) if isinstance(detail.get("reason"), str) else None
    priority = detail.get("priority_source")
    if priority == "BASELINE":
        cause = detail.get("priority_reason")
        cut += " · Selección base"
        if isinstance(cause, str) and cause in PAGE_REASONS:
            cut += ". " + PAGE_REASONS[cause]
    elif priority == "SHADOW_SCALPING":
        cut += " · Prioridad SHADOW"
    elif priority == "IOL_WEBSOCKET":
        cut += " · Prioridad WebSocket IOL"
    if detail.get("cycle_trigger") == "REST_CONFIRMATION":
        cut += " · Nueva confirmación REST"
    evaluated = detail.get("evaluated")
    if (not isinstance(evaluated, list) or len(evaluated) > 40 or
            not all(isinstance(key, list) and len(key) == 5 and
                    all(isinstance(part, str) and 0 < len(part) <= 64 and part.isprintable() and part not in {"UNKNOWN", UNKNOWN}
                        for part in key) for key in evaluated)):
        evaluated = None
    cards = "".join((
        metric("Worker SCALPING", row.get("state"), kind="status"),
        metric("Ventanas recientes del ciclo", row.get("fresh_count"), kind="count"),
        metric("Variantes evaluadas", len(evaluated) if evaluated is not None else None, kind="count",
               reason="El worker no publicó la lista de variantes evaluadas."),
        metric("Ventanas confirmadas", row.get("confirmed_identities"), kind="count"),
        metric("Candidatos de entrada", row.get("candidates"), kind="count"),
    ))
    if (getattr(p, "market_provider", None) == "IOL_REST" and
            "attempted_at" in p.store.columns("intraday_scalping_iol_cycles")):
        start = p.now.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        bounds = [stamp.astimezone(timezone.utc).isoformat(timespec="microseconds") for stamp in (start, p.now)]
        counts = p.store.query("SELECT COUNT(*) AS n FROM intraday_scalping_iol_cycles "
                               "WHERE attempted_at BETWEEN ? AND ?", bounds)
        cards += metric("Ciclos registrados en la rueda", counts[0]["n"] if counts else None,
                        kind="count", reason="El historial de ciclos no pudo leerse.")
        if type(detail.get("batch_limit")) is int:
            cards += metric("Cupo por selección completa", detail["batch_limit"], kind="count")
    exact = ""
    if isinstance(row.get("variant_results"), list):
        exact = ("<details><summary class='button'>Ver diagnóstico por variante</summary>" +
                 definition_list(row, fields("last_attempt_at|Hora del intento|time;prioritized_count|Priorizadas|count;with_window_count|Con ventana|count;native_window_count|Con ventana WebSocket|count;variant_results|Motivo por variante|variant_results")) + "</details>")
    elif evaluated:
        exact = ("<details><summary class='button'>Ver variantes evaluadas</summary><ul class='preview-list'>" +
                 "".join(f"<li>{e(' · '.join(key))}</li>" for key in evaluated) + "</ul></details>")
    return ("<section class='panel' aria-label='Corte del worker SCALPING'>" +
            f"<p class='source-line'>{e(cut)}</p>" + (f"<p>{e(reason)}</p>" if reason else "") +
            f"<div class='metric-grid'>{cards}</div>{exact}</section>")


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


FCI_TICK_SQL = """SELECT event_at,source,
    CASE WHEN length(CAST(detail AS BLOB))<=1000 THEN detail END AS detail
    FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
    WHERE event_type='FCI_PAPER_TICK' ORDER BY julianday(event_at) DESC,id DESC LIMIT 1"""


def fund_paper_status(p):
    """One indexed, release-bound liquidity worker receipt. Never merge with SHADOW."""
    import os
    import re
    from .projection import age

    heading = "<h2>FCI · última evaluación PAPER</h2>"
    missing = ("<section class='panel' data-fci-paper='NO_VERIFICADO'>" + heading +
               notice("Falta un recibo de tesorería verificable para esta versión.") + "</section>")
    rows = p.store.query(FCI_TICK_SQL)
    if not rows:
        return missing
    row = rows[0]
    tick = json_object(row["detail"])
    at = tick.get("evaluated_at")
    release = [os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")]
    code, state = tick.get("code"), tick.get("state")
    seen = age(row["event_at"], p.now)
    elapsed = age(at, p.now)
    if (not all(re.fullmatch("[a-f0-9]{40}", sha) for sha in release)
            or tick.get("release") != release or row["source"] != "PRODUCTION_PAPER"
            or tick.get("worker") != "caucion_cash_sweep" or tick.get("real_routes_used") != []
            or seen is None or elapsed is None or elapsed < seen
            or not isinstance(code, str) or not re.fullmatch("[A-Z][A-Z0-9_]{2,100}", code)
            or state not in ("HOLD", "SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED",
                             "REDEEM_REQUESTED", "REDEEMED")):
        return missing
    native, ars, mandates = (tick.get(k) for k in ("native_symbols", "native_ars", "mandated_classes"))
    if (any(v is not None and (type(v) is not int or v < 0) for v in (native, ars, mandates))
            or (ars is not None and (native is None or ars > native)) or mandates not in (None, 0, 1)):
        return missing
    fresh = freshness(at, p.now, 360)
    reasons = {
        "FCI_AUTHENTICATED_CHANNEL_AND_CLASS_MISSING": "Falta el mandato con clase y corte del canal acreditados.",
        "FCI_RUNTIME_MARKET_CLOSED_OR_CALENDAR_UNKNOWN": "Rueda cerrada o calendario sin verificar.",
        "FCI_RUNTIME_OUTSIDE_CONSERVATIVE_MARKET_WINDOW": "Fuera de la ventana de suscripción PAPER.",
        "FCI_RUNTIME_SETTLEMENT_SOURCE_PIN_MISSING": "Falta acreditar la autoridad de liquidación.",
        "FCI_RUNTIME_ATTESTED_SETTLEMENT_RECEIPT_REQUIRED": "Se espera el siguiente comprobante firmado.",
        "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING": "Falta la cuotaparte de la sesión de valuación exigida.",
        "FCI_PAPER_SUBSCRIPTION_RECORDED": "El ledger registró la solicitud de suscripción simulada.",
        "FCI_ATTESTED_SETTLEMENT": "El ledger incorporó un comprobante firmado.",
    }
    attrs = {"paper": fresh, "code": code, "state": state, "at": at,
             "native": native, "ars": ars, "mandates": mandates}
    data = " ".join(f"data-fci-{k}='{e(v)}'" for k, v in attrs.items() if v is not None)
    counts = [f"{label} · {value}" for label, value in (
        ("Símbolos IOL", native), ("En ARS", ars), ("Mandatos recibidos", mandates)) if value is not None]
    clock = ("Corte vencido" if fresh == "STALE" else "Corte") + " · " + clock_text(at)
    return (f"<section class='panel' {data}>" + heading +
            f"<p>{e(clock)} · {e(state)} · {e(reasons.get(code, code))}</p>" +
            (f"<p>{e(' · '.join(counts))}</p>" if counts else "") +
            f"<p class='source-line'>Tesorería PAPER · FCI_PAPER_TICK · {e(release[0][:12])}</p></section>")


def render(p, destination, tab):
    if tab == "resumen":
        iol = getattr(p, "market_provider", None) == "IOL_REST"
        if iol and p.filters.get("family_view") != "shadow":
            return render_paper_family_status(p, destination, tab)
        switch = family_view_link(destination, tab, shadow=False) if iol else ""
        page = shadow_rows(p, "strategies")
        if page.state != "AVAILABLE" or page.total == 0:
            return switch + render_table(p, destination, tab, family_summary(p), "Aptitud del catálogo por familia",
                                FAMILY_CATALOG, FAMILY_CATALOG_DETAIL, aggregate=True, note=family_catalog_note(page))
        return switch + render_table(p, destination, tab, page, "Routing de familias · evaluación SHADOW", STRATEGIES, STRATEGY_DETAIL,
                            aggregate=True,
                            note="Estas filas provienen del puente de observación sin writer. OBSERVE_ONLY aquí no describe al observer PAPER: sus posiciones y decisiones factuales están en En Vivo. HOT prioriza observación, no es BUY. Readiness no concede entry_authority.")
    if tab == "cauciones":
        from .family_execution import execution_link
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
                + (execution_link("/trading", "CAUCIONES") if getattr(p, "market_provider", None) == "IOL_REST" else "")
                + "<p class='source-line'>Catálogo y contrato · <a href='/instrumentos?family=CAUCIONES'>CAUCIONES</a> "
                  "· <a href='/instrumentos?family=CAUCION'>CAUCION</a>. " +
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
            "scalping": "Inventario de referencia. El diagnóstico del ciclo de Scalping muestra las variantes que el worker priorizó y evaluó.",
            "renta-fija": "Renta fija usa convención nominal/precio y settlement propios. No hay fallback a momentum equity.",
            "derivados": "Opciones y futuros requieren el contrato exacto y un lifecycle especializado. Los datos derivados requieren un recibo propio vigente.",
            "tesoreria": "FCI usa NAV y plazos de suscripción/rescate; no se enruta por momentum scanner. Cauciones tiene su vista propia."}[tab]
    page = p.catalog(families=FAMILY_GROUPS[tab])
    title = dict(destination.tabs)[tab]
    lead, columns = "", CATALOG
    if tab == "scalping":
        title = "Catálogo de referencia para SCALPING"
        if p.market_provider == "IOL_REST":
            lead = scalping_status(p)
    elif tab == "renta-fija":
        columns = (Field("symbol", "Símbolo del catálogo"), *CATALOG[1:])
    if p.market_provider == "IOL_REST":
        if tab == "tesoreria":
            lead += fund_paper_status(p)
        if tab in {"tesoreria", "renta-fija"}:
            from .family_execution import execution_link
            families = ("FCI",) if tab == "tesoreria" else ("BONOS", "OBLIGACIONES")
            lead += ("<nav class='pager' aria-label='Motores SHADOW'>" +
                     "".join(execution_link("/trading", family) for family in families) + "</nav>")
        from .variant_evidence import add_variant_evidence
        add_variant_evidence(p, page, tab)
    receipts = (fields("routing_evidence|Estrategia y alcance de selección;market_evidence|Lectura de mercado observada;admission_evidence|Admisión PAPER observada")
                if p.market_provider == "IOL_REST" else ())
    return lead + render_table(p, destination, tab, page, title, columns,
                        lambda row: (*family_detail_fields(row.get("family"), tab), *CATALOG_DETAIL, *receipts),
                        note=note)
