"""Family-specific fields never fall back to an equity signal."""
from .components import PAGE_REASONS, Field, clock_text, definition_list, e, fields, lookup, metric, notice, unverified, unknown_value
from .projection import UNKNOWN, freshness, json_object
from .datasets import PAPER_FAMILY_REASONS, shadow_rows, family_summary, paper_family_activity, family_catalog_counts
from .navigation import view_path
from .catalog_controls import CATALOG_CLOCK_NOTE, PRIVATE_CIRCUITS, reference_family
from .view_common import render_table, CATALOG, catalog_detail, OPPORTUNITIES, OPPORTUNITY_DETAIL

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
STRATEGY_DETAIL = fields("ledger_rows|Variantes evaluadas por el registro de aptitud|count;paused|Variantes con pausa explícita|count;catalog_as_of|Inventario de origen|datetime;readiness_as_of|Registro original de candidatos|datetime;inventory_labels|Etiquetas del inventario original;identity_controls|Control de identidad por familia;evaluated|Variantes distintas en el planificador|count;exit_priority|Variantes priorizadas por posición|count;signal_evaluated|Señales nativas evaluadas en selección|count;lifecycle_owner|Lifecycle owner;eligible|Eligible|number;tradeable|Tradeable|number;hot|HOT|number;cadence|Cadencia;as_of|Última evaluación|time;open_positions|Posiciones abiertas|number;trades_today|Operaciones hoy|number;net_pnl|PnL neto|money;blocker|Principal bloqueo;source_authority|Autoridad de fuente")
FAMILY_CATALOG = fields("family|Familia;candidates|Variantes en catálogo|count;ready|Aptas según el registro original|count;"
                        "catalog_check|Control de identidad")
FAMILY_CATALOG_DETAIL = fields("ledger_rows|Variantes en el registro de aptitud|count;paused|En pausa explícita|count;"
                               "catalog_as_of|Último inventario de origen|datetime;"
                               "readiness_as_of|Evaluación original de candidatos|datetime;"
                               "inventory_labels|Etiquetas del inventario original;"
                               "identity_controls|Control de identidad por familia")
TRADING_CATALOG = (*CATALOG[:2], Field("contract_readiness", "Aptitud de catálogo"), *CATALOG[3:])
TRADING_CATALOG_DETAIL = fields("capability|Capacidad contractual publicada por la regla · sujeta a identidad y plazo;"
                                "candidate_evaluation|Estado del registro de candidatos;"
                                "catalog_reason|Motivo en el registro de candidatos;"
                                "readiness_as_of|Fecha del registro de candidatos|datetime")
CANDIDATE_EVALUATION = {
    "CATALOG_ELIGIBLE": "Candidato disponible para simulación",
    "CATALOG_BLOCKED": "Candidato con impedimento registrado",
    "CATALOG_PENDING": "Evaluación pendiente de publicación",
    "CATALOG_AMBIGUOUS": "Identidad ambigua en el registro",
}
PAPER_FAMILY = fields("family|Familia;state|Estado PAPER;eligible|Variantes elegibles IOL|count;fresh_pairs|Pares frescos|count;"
                      "reason|Motivo observado del corte;catalog_check|Control de identidad")
PAPER_FAMILY_DETAIL = (*fields("selected|Seleccionadas en el ciclo|count;catalog_variants|Variantes en catálogo|count;ready|Aptas en el registro de catálogo|count;as_of|Corte del escáner|time"),
                       *FAMILY_CATALOG_DETAIL)

SCALPING_REASONS = {
    "IOL_SCALPING_WINDOW_WARMING": "Las ventanas aún están reuniendo muestras.",
    "IOL_INTERVAL_VOLUME_UNVERIFIED": "Falta acreditar volumen en las ventanas observadas.",
    "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE": "El catálogo no confirmó la identidad apta de las variantes despachadas en este ciclo.",
    "IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES": "Hubo distintos bloqueos previos a la evaluación. Consultá el resultado de cada variante.",
    "IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE": "Las variantes priorizadas carecen de negocios recientes acreditados en este ciclo.",
    "IOL_SCALPING_REST_CONFIRMATION_PENDING": "Hay ventanas WebSocket completas que esperan confirmación REST de Current y libro.",
    "IOL_SCALPING_EVALUATING": "El worker verificó ventanas intradía.",
}


def routing_options(page):
    # The compact receipt has a producer inventory, not a local eligibility ledger.
    optional = fields("catalog_count|Inventario del corte SHADOW|count;dispatch_count|Derivadas al motor|count;"
                      "engine|Motor;cadence_class|Cadencia de observación;cadence_seconds|Cadencia (s)|number;"
                      "deep_analysis_eligibility|Aptitud para análisis;reason_codes|Motivos;reason|Alcance;"
                      "reference_evidence|Referencia;source|Fuente;schema|Versión del recibo")
    columns = tuple(field for field in (*STRATEGIES, optional[0])
                    if any(row.get(field.key) is not None for row in page.rows))

    def published(row):
        return tuple(field for field in (*STRATEGY_DETAIL, *optional[1:]) if row.get(field.key) is not None)

    return dict(columns=columns, detail=published, aggregate=True, evidence=False,
                note=(page.reason if page.state == "PARTIAL" else
                      "Canal SHADOW experimental de observación. Las decisiones y posiciones del observer PAPER están en En Vivo."))


def family_catalog_note(shadow):
    if shadow.state == "AVAILABLE":
        return "El corte SHADOW publicó el enrutamiento sin filas. Se muestra la aptitud del catálogo."
    reason = PAGE_REASONS.get(shadow.reason, shadow.reason or "El corte SHADOW no acredita el enrutamiento por familia.")
    return reason + " Se muestra la aptitud del catálogo."


def prepare_catalog(page):
    """Use the same contract clock and candidate ledger across instrument views."""
    for row in page.rows:
        row["contract_readiness"] = contract_readiness(row)
        row["candidate_evaluation"] = CANDIDATE_EVALUATION.get(row.get("readiness"))
        row["capability_reason"] = "La ficha de catálogo carece de una capacidad contractual publicada."
        reference = reference_family(row.get("family"))
        if reference:
            row["catalog_scope_reason"] = PRIVATE_CIRCUITS[reference]
            if row["candidate_evaluation"]:
                row["candidate_evaluation"] += " · registro original, no permiso PAPER"
    return page


def contract_readiness(row):
    status = row.get("status")
    if row.get("readiness") == "CATALOG_AMBIGUOUS":
        return "Identidad de catálogo ambigua"
    if reference_family(row.get("family")):
        # Scope never obscures a separately verified conflict/clock.
        identity_check = row.get("identity_check")
        return ("Referencia SHADOW · sin admisión PAPER" +
                (f" · {identity_check}" if identity_check and identity_check != "Observación SHADOW · sin admisión PAPER" else ""))
    if row.get("identity_check"):
        return row["identity_check"]
    if row.get("iol_catalog_freshness") == "FRESH":
        return "Ficha corroborada por IOL"
    if row.get("iol_catalog_freshness") == "STALE":
        return "Confirmación de ficha IOL vencida"
    if row.get("iol_catalog_freshness") == "BLOCKED":
        return "Identidad de ficha observada con conflicto"
    if status == "OBSERVED_SHADOW":
        return "Ficha de observación SHADOW"
    if status == "STALE" or row.get("freshness") == "STALE":
        return "Ficha de catálogo vencida"
    if status != "AVAILABLE" or row.get("freshness") != "FRESH":
        return "Vigencia de la ficha pendiente"
    capability = row.get("capability")
    if not isinstance(capability, str) or not capability:
        return "Capacidad contractual pendiente"
    if capability.startswith("READY_PAPER_"):
        return "Ficha disponible para evaluación PAPER"
    return "Requisito contractual pendiente"


def reference_catalog_panel(p):
    """Keep exploratory inventory visible, with its own exact denominator."""
    from urllib.parse import urlencode

    inventory = family_catalog_counts(p, reference_only=True)
    items = []
    for family, row in inventory.items():
        count = row.get("catalog_variants")
        count_text = str(count) + " variantes del inventario" if type(count) is int else "Inventario sin lectura acreditada"
        labels = row.get("reference_inventory_labels") or [family]
        links = " · ".join(f"<a href='/instrumentos?{e(urlencode({'family': label}))}'>{e(label)}</a>"
                           for label in labels)
        items.append(f"<li>{links} · {e(count_text)}. {e(PRIVATE_CIRCUITS[family])}</li>")
    return ("<section class='panel'><h2>Referencias SHADOW fuera de las 10 familias PAPER</h2>"
            "<p>Estos inventarios no otorgan admisión ni se suman a las variantes de ejecución PAPER.</p>"
            "<ul>" + "".join(items) + "</ul></section>")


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
        PAPER_FAMILY_DETAIL, aggregate=True, identity=False, evidence=False,
        note=" ".join((page.reason or "", CATALOG_CLOCK_NOTE,
                       "El motivo del escáner es la última decisión nativa no Scalping en una muestra de hasta 256 registros "
                       "del ciclo, o el estado general del ciclo; no es la causa de toda la familia. "
                       "En los circuitos especializados identifica el circuito o su último estado publicado."))) + reference_catalog_panel(p)


def family_view_link(destination, tab, *, shadow):
    href = view_path(destination, tab)
    if shadow:
        href += "?family_view=shadow"
    label = "Ver observación SHADOW" if shadow else "Volver a seguimiento PAPER"
    return f"<p class='source-line'><a class='button' href='{e(href)}'>{label}</a></p>"


def scalping_evaluations(detail):
    from rc6_iol_trade_stream import MAX_TRADES

    evaluated = detail.get("evaluated")
    if (not isinstance(evaluated, list) or len(evaluated) > MAX_TRADES or
            not all(isinstance(key, list) and len(key) == 5 and
                    all(isinstance(part, str) and 0 < len(part) <= 64 and part.isprintable() and part not in {"UNKNOWN", UNKNOWN}
                        for part in key) for key in evaluated)):
        evaluated = None
    return evaluated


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
    evaluated = scalping_evaluations(detail)
    idle = row.get("state") == "WAITING_MARKET"
    cycle_reason = "El worker espera la rueda. Este latido no contiene una evaluación de mercado."
    cards = "".join((
        metric("Worker SCALPING", row.get("state"), kind="status"),
        metric("Ventanas recientes del ciclo", row.get("fresh_count"), kind="count",
               reason=cycle_reason if idle else "El recibo del ciclo no registra cuántas ventanas estaban vigentes."),
        metric("Variantes evaluadas", len(evaluated) if evaluated is not None else None, kind="count",
               reason=cycle_reason if idle else "El recibo no publicó la lista de variantes evaluadas."),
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
    for key, label in (("ranking_limit", "Techo técnico del ranking"), ("prioritized_count", "Prioridades elegibles"),
                       ("measured_safe_limit", "Capacidad segura medida"), ("dispatched_count", "Enviadas a observación"),
                       ("deferred_count", "Postergadas en este ciclo")):
        if type(detail.get(key)) is int and detail[key] >= 0:
            cards += metric(label, detail[key], kind="count")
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


CONTRACT_FIELDS = {
    "metadata.nominal_unit": "Falta el recibo de convención nominal de esta variante.",
    "metadata.cedear_ratio": "La ficha carece de un ratio CEDEAR acreditado.",
    "metadata.expiry": "La ficha carece de un vencimiento contractual acreditado.",
    "metadata.multiplier": "La ficha carece de un multiplicador contractual acreditado.",
    "metadata.right": "La ficha carece del tipo de opción acreditado.",
    "metadata.strike": "La ficha carece de un precio de ejercicio acreditado.",
}


def published_family_detail(row, tab=None):
    published = []
    for field in family_detail_fields(row.get("family"), tab):
        value = lookup(row, field.key)
        if value not in (None, "", [], {}) and not unknown_value(value):
            published.append(field)
        elif field.key in CONTRACT_FIELDS:
            row[field.key + "_reason"] = CONTRACT_FIELDS[field.key]
            published.append(field)
    return tuple(published)


FCI_TICK_SQL = """SELECT event_at,source,
    CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END AS detail
    FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
    WHERE event_type='FCI_PAPER_TICK' ORDER BY julianday(event_at) DESC,id DESC LIMIT 1"""


def _explain_withheld_caucion(page):
    # Projection already rejected all-or-none economic proof. Do not recover
    # masked legacy amounts or treat deliberately withheld fields as absent.
    if page.reason == "CAUCION_COST_PROVENANCE_NOT_VERIFIED":
        for row in page.rows:
            for key in ("principal", "tna_percent", "interest_days", "day_count_basis",
                        "gross_interest", "total_fees", "original_total_fees", "fee_description",
                        "net_interest", "fee_payment", "terms", "source"):
                row[key + "_reason"] = "Dato retenido: procedencia económica y de costos sin acreditar."
    return page


def caucion_detail(row):
    detail = fields("paper_id|ID PAPER;request_id|Solicitud;instrument_id|Instrumento;source|Fuente de oferta;interest_days|Días de interés|number;day_count_basis|Base días|number;gross_interest|Interés bruto|money;total_fees|Costos aplicados al neto PAPER|money;original_total_fees|Costos registrados al abrir|money;fee_description|Base de costos;net_interest|Interés neto de la colocación|money;fee_payment|Pago de gastos;terms|Términos conservados")
    if row.get("settled_at") or row.get("status") == "SETTLED":
        detail += fields("settled_at|Liquidación registrada|datetime")
        row["settled_at_reason"] = "El ledger marcó la colocación como liquidada sin publicar la fecha."
    if row.get("fee_evidence_scope") == "CAUCION_COST_PROVENANCE_NOT_VERIFIED":
        detail += fields("fee_evidence_scope|Código del control de procedencia económica")
    terms = row.get("terms") or {}
    model = terms.get("paper_model_evidence") if isinstance(terms, dict) else None
    if not isinstance(model, dict):
        return detail
    row["caucion_model"] = {**model, "provider_book_at_reason":
        "IOL no publicó la hora nativa del libro. El modelo PAPER mide frescura desde la recepción HTTP local."}
    return detail + fields(
        "caucion_model.schema|Modelo PAPER de la caución;"
        "caucion_model.freshness_basis|Base de frescura del modelo;"
        "caucion_model.provider_book_at|Hora nativa del libro IOL|time;"
        "caucion_model.provider_book_clock_verified|Reloj nativo acreditado;"
        "caucion_model.maturity_clock|Reloj de vencimiento del modelo;"
        "caucion_model.day_count_basis|Base de interés PAPER;"
        "caucion_model.account_tariff_verified|Tarifa de cuenta acreditada;"
        "caucion_model.fee_provenance.cost_model|Modelo de costos PAPER;"
        "caucion_model.fee_provenance.cost_source_url|Fuente del modelo de costos;"
        "caucion_model.fee_provenance.cost_observed_at|Costos observados desde|time;"
        "caucion_model.fee_provenance.commission_basis|Base de comisión;"
        "caucion_model.fee_provenance.market_rights_basis|Base de derechos de mercado")


def fund_paper_receipt(p):
    """Return a release-bound worker receipt, separating unreadable JSON from absent evidence."""
    import os
    import re
    from .projection import age

    rows = p.store.query(FCI_TICK_SQL)
    if not rows:
        return None
    row = rows[0]
    tick = json_object(row["detail"])
    if not tick:
        return {}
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
            or state not in ("HOLD", "SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "NAV_MARKED", "SETTLED",
                             "REDEEM_REQUESTED", "REDEEMED")):
        return None
    native, ars, mandates = (tick.get(k) for k in ("native_symbols", "native_ars", "mandated_classes"))
    unevaluated, truncated = (tick.get(k) for k in ("unevaluated_instruments", "truncated_instruments"))
    if (any(v is not None and (type(v) is not int or v < 0) for v in (native, ars, mandates))
            or any(v is not None and (type(v) is not int or v < 0) for v in (unevaluated, truncated))
            or (ars is not None and (native is None or ars > native)) or mandates not in (None, 0, 1)):
        return None
    return tick


def fund_paper_status(p):
    import re
    from rc6_fund_paper_strategy import NATIVE_PAPER_POLICY

    heading = "<h2>FCI · última evaluación PAPER</h2>"
    missing = ("<section class='panel' data-fci-paper='NO_VERIFICADO'>" + heading +
               notice("Falta un recibo de tesorería verificable para esta versión.") + "</section>")
    tick = fund_paper_receipt(p)
    if tick is None:
        return missing
    if not tick:
        return ("<section class='panel' data-fci-paper='NO_VERIFICADO'>" + heading
                + notice("El último recibo de evaluación FCI quedó incompleto o inválido. "
                         "Los asientos de suscripción y rescate se consultan en el ledger PAPER.")
                + "</section>")
    at, release, code, state = (tick[k] for k in ("evaluated_at", "release", "code", "state"))
    native, ars, mandates = (tick.get(k) for k in ("native_symbols", "native_ars", "mandated_classes"))
    unevaluated, truncated = (tick.get(k) for k in ("unevaluated_instruments", "truncated_instruments"))
    fresh = freshness(at, p.now, 360)
    reasons = {
        "FCI_NATIVE_REFERENCE_MISSING": "El colector no publicó la referencia nativa de FCI de IOL.",
        "FCI_NATIVE_REFERENCE_UNVERIFIED": "La referencia nativa no acredita su fuente, modo de observación y contrato de lectura.",
        "FCI_NATIVE_INVENTORY_INVALID": "El inventario nativo contiene una ficha cuya identidad, fuente o fecha no se pudo acreditar. Los conteos no fueron medidos.",
        "FCI_NATIVE_IDENTITY_OR_HISTORY_MISSING": "Falta la ficha, el histórico de cuotaparte o el recibo de consulta del símbolo seleccionado.",
        "FCI_NATIVE_CLASS_OR_READ_MISMATCH": "La ficha, clase, moneda o recibo de consulta del fondo seleccionado no coinciden.",
        "FCI_NATIVE_IDENTITY_OR_READ_AMBIGUOUS": "La identidad nativa, la descripción o el reloj del histórico no coinciden con su ficha y consulta IOL.",
        "FCI_NATIVE_REDEMPTION_TERM_UNPUBLISHED": "IOL no publicó un plazo de rescate acreditado para este símbolo y moneda.",
        "FCI_NATIVE_CALENDAR_CLOSED_OR_UNKNOWN": "El calendario PAPER indica rueda cerrada o no acredita esta fecha.",
        "FCI_NATIVE_RELEASE_UNVERIFIED": "La evaluación no pudo vincular la identidad del release PAPER.",
        "FCI_NATIVE_INVENTORY_EMPTY": "El inventario leído no contiene símbolos FCI para evaluar en ARS.",
        "FCI_ENTRY_AUTHORITY_UNTRUSTED": "El recibo de clase y canal no pasó su verificación de procedencia.",
        "FCI_CHANNEL_OR_RELEASE_SCOPE_UNVERIFIED": "El recibo de clase y canal no acredita el release, su vigencia o los términos de rescate.",
        "FCI_AUTHENTICATED_CHANNEL_AND_CLASS_MISSING": "Falta el mandato con clase y corte del canal acreditados.",
        "FCI_RUNTIME_MARKET_CLOSED_OR_CALENDAR_UNKNOWN": "Rueda cerrada o calendario sin verificar.",
        "FCI_RUNTIME_OUTSIDE_CONSERVATIVE_MARKET_WINDOW": "Fuera de la ventana de suscripción PAPER.",
        "FCI_RUNTIME_SETTLEMENT_SOURCE_PIN_MISSING": "Falta acreditar la autoridad de liquidación.",
        "FCI_RUNTIME_ATTESTED_SETTLEMENT_RECEIPT_REQUIRED": "Se espera el siguiente comprobante firmado.",
        "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING": "Falta una cuotaparte con la fecha y la vigencia exigidas por este paso PAPER.",
        "FCI_DAILY_NAV_CONFLICTING_SAME_DATE": "IOL registró cuotapartes incompatibles para la fecha de valuación solicitada.",
        "FCI_DAILY_NAV_PROVENANCE_INVALID": "Falta confirmar el valor diario y la hora de origen de la cuotaparte para la fecha solicitada.",
        "FCI_PAPER_SUBSCRIPTION_RECORDED": "El ledger registró la solicitud de suscripción simulada.",
        "FCI_NATIVE_PAPER_SUBSCRIPTION_WAITING_NAV": "Porota verifica la cuotaparte después del cierre. Si IOL la fechó antes del inicio de consultas de cierre, Porota coteja dos lecturas posteriores al día de valuación.",
        "FCI_ATTESTED_SETTLEMENT": "El ledger incorporó un comprobante firmado.",
        "FCI_RUNTIME_INPUT_OR_LEDGER_INVALID": "El worker no pudo acreditar la lectura de fuente o el ledger de FCI en este ciclo.",
        "FCI_SESSION_ALREADY_COMPLETED": "La suscripción y el rescate PAPER de la sesión ya finalizaron.",
        "FCI_NATIVE_SUBSCRIPTION_NOT_OPEN": (
            f"La ventana de suscripción PAPER abre a las {NATIVE_PAPER_POLICY['open_hhmm']} ART."),
        "FCI_NATIVE_SUBSCRIPTION_CLOSED": (
            f"La ventana de suscripción PAPER cerró a las {NATIVE_PAPER_POLICY['cutoff_hhmm']} ART."),
        "FCI_CLASS_CUTOFF_PASSED": "Pasó el corte de suscripción de la clase o venció su recibo.",
        "FCI_OUTSTANDING_LIFECYCLE": "Hay una suscripción o rescate PAPER anterior todavía pendiente.",
        "FCI_NATIVE_PAPER_PENDING": "La solicitud simulada espera su cuotaparte de suscripción.",
        "FCI_NATIVE_PAPER_NAV_APPLIED": "La cuotaparte observada se aplicó a la solicitud simulada.",
        "FCI_NATIVE_PAPER_NAV_MARKED": "La tenencia simulada conserva su marca diaria de cuotaparte observada.",
        "FCI_NATIVE_PAPER_SETTLED": "La suscripción quedó liquidada dentro del modelo PAPER.",
        "FCI_NATIVE_PAPER_REDEEM_REQUESTED": "El modelo PAPER registró la solicitud de rescate y su plazo.",
        "FCI_NATIVE_PAPER_REDEMPTION_WAITING_WINDOW": "El rescate PAPER espera la ventana de acreditación del modelo.",
        "FCI_NATIVE_PAPER_REDEMPTION_WAITING_NAV": "La ventana PAPER ya permite acreditar el rescate. El efectivo espera la cuotaparte de su fecha de valuación.",
        "FCI_NATIVE_PAPER_REDEEMED": "El rescate quedó acreditado dentro del modelo PAPER.",
        "FCI_NATIVE_OPENING_REQUIRED": "Falta una apertura PAPER nativa verificable para continuar el ciclo del fondo.",
        "FCI_NATIVE_CLOCK_REWIND": "El reloj de avance precede al último evento del fondo.",
        "FCI_NATIVE_OPENING_SCOPE_INVALID": "La apertura no concilia identidad, release, política o cuenta PAPER.",
        "FCI_NATIVE_EVENT_INVALID": "Un evento del fondo no concilia su cadena y alcance PAPER.",
        "FCI_NATIVE_MARK_INVALID": "La marca de cuotaparte no concilia el valor, fecha o primera recepción.",
        "FCI_NATIVE_ALLOCATION_INVALID": "El importe y las cuotapartes no concilian con la política PAPER.",
        "FCI_NATIVE_REDEMPTION_UNITS_INVALID": "Las cuotapartes solicitadas para rescate no concilian con la tenencia PAPER.",
        "FCI_NATIVE_REDEMPTION_SEQUENCE_INVALID": "La secuencia de suscripción y rescate no concilia con el ledger PAPER.",
        "FCI_NATIVE_REDEMPTION_CASH_INVALID": "El efectivo, el costo o la fecha de acreditación del rescate no concilian.",
        "FCI_TREASURY_NAV_DECLINING": "La última cuotaparte diaria verificada es menor que la anterior.",
        "FCI_TREASURY_POLICY_INVALID": "Porota no pudo validar la política de tesorería PAPER de esta versión.",
        "FCI_TREASURY_SHARE_INVALID": "La proporción del presupuesto de riesgo asignada a fondos es inválida.",
        "FCI_TREASURY_CLASS_UNVERIFIED": "La ficha disponible aún no acredita la clase del fondo para tesorería.",
        "FCI_TREASURY_CLASS_INELIGIBLE": "La clase queda fuera de la política de tesorería, que sólo admite fondos de dinero clásicos en ARS con rescate T+0.",
        "FCI_TREASURY_AWAIT_SPOT": "Porota espera la apertura de la rueda spot antes de suscribir.",
        "FCI_TREASURY_KEEP_LIQUID": "La tenencia cumple el objetivo de liquidez. Se conserva el fondo hasta la próxima revisión.",
        "FCI_TREASURY_REVIEW_NAV_REQUIRED": "Para revisar la tenencia hace falta una cuotaparte con fecha verificada.",
        "FCI_TREASURY_EXIT_MANDATE": "La tenencia queda fuera del mandato de tesorería. El rescate se solicita en su ventana operativa.",
        "FCI_TREASURY_EXIT_BUDGET": "Se solicita el rescate para cubrir la reserva de caja o respetar el tope de riesgo de tesorería.",
        "FCI_TREASURY_EXIT_NAV_EROSION": "El valor neto de la tenencia cayó por debajo del principal suscripto y motiva el rescate.",
        "FCI_SHARED_RISK_RESERVE": "Se posterga la nueva suscripción para reservar capacidad de riesgo a otras familias.",
        "FCI_FULL_PRINCIPAL_RISK_LIMIT": "El capital completo a suscribir supera el riesgo PAPER permitido.",
        "FCI_POSITION_CAP": "Este recibo registró el tope anterior de posiciones PAPER.",
        "FCI_EMERGENCY_POSITION_CAP": "La cartera alcanzó el límite técnico de emergencia PAPER.",
        "FCI_POSITION_LEDGER_UNVERIFIED": "El ledger FCI no acredita el evento de apertura de un compromiso; no se libera el cupo.",
        "FCI_EMERGENCY_POSITION_CAP_CONFIG_INVALID": "Falta una configuración válida del límite técnico de emergencia PAPER.",
        "FCI_CONTINUITY_POSITION_CAP": "La cartera alcanzó el límite de compromisos FCI que admite la verificación de continuidad.",
        "FCI_TOTAL_EXPOSURE_CAP": "La suscripción superaría el límite de exposición PAPER.",
    }
    fallback = "El recibo dejó la admisión de FCI en espera; falta acreditar un requisito de fuente, cuenta o ledger."
    state_labels = {"HOLD": "En espera", "SUBSCRIBE_REQUESTED": "Suscripción solicitada", "PENDING": "Pendiente",
                    "NAV_APPLIED": "Cuotaparte aplicada", "NAV_MARKED": "Tenencia valuada", "SETTLED": "Suscripción liquidada",
                    "REDEEM_REQUESTED": "Rescate solicitado", "REDEEMED": "Rescate acreditado"}

    def symbol_details(item):
        from datetime import date
        from rc6_scheduler_snapshot import instant
        from rc6_fund_nav_history import nav_text, valid_nav_attempt_kind, valid_nav_clock
        from .projection import TZ

        observed = instant(at)
        first, read = instant(item.get("nav_known_at")), instant(item.get("last_read_at"))
        provider = instant(item.get("nav_provider_at"))
        try:
            day = date.fromisoformat(item.get("nav_valuation_date"))
        except (TypeError, ValueError):
            day = None
        nav_valid = (item.get("source") == "IOL_REST_NATIVE_DAILY_NAV" and first and read and day
                     and first <= read <= observed
                     and (valid_nav_clock(day, provider, first) if provider else day < first.astimezone(TZ).date()))
        redemption = instant(item.get("redemption_known_at"))
        days = item.get("redemption_business_days")
        redemption_valid = type(days) is int and days in (0, 1, 2) and redemption and redemption <= observed
        values = {
            "source": "IOL REST · histórico diario nativo" if nav_valid else None,
            "source_reason": "Falta un histórico diario nativo con fuente y relojes conciliados.",
            "nav_valuation_date": day.isoformat() if nav_valid else None,
            "nav_valuation_date_reason": "Falta la fecha de valuación acreditada por el histórico nativo.",
            "nav_known_at": item.get("nav_known_at") if nav_valid else None,
            "nav_known_at_reason": "Falta la primera recepción válida de esta cuotaparte.",
            "last_read_at": item.get("last_read_at") if nav_valid else None,
            "last_read_at_reason": "Falta la última consulta conciliada con la primera recepción.",
            "redemption_business_days": days if redemption_valid else None,
            "redemption_business_days_reason": "IOL no publicó un plazo de rescate acreditado para este símbolo y moneda.",
            "redemption_known_at": item.get("redemption_known_at") if redemption_valid else None,
            "redemption_known_at_reason": "Falta la fecha de observación del plazo de rescate IOL.",
        }
        if item.get("nav_provider_at") is not None or item.get("nav_value") is not None:
            try:
                value = nav_text(item.get("nav_value")) if nav_valid and provider else None
            except ValueError:
                value = None
            values.update(nav_value=value, nav_provider_at=item["nav_provider_at"] if nav_valid and provider else None,
                          nav_value_reason="El recibo no acredita el valor exacto de la cuotaparte.",
                          nav_provider_at_reason="El recibo no acredita la hora nativa del valor.")
        attrs = "".join(f" data-fci-{key.replace('_', '-')}='{e(item.get('source') if key == 'source' else value)}'" for key, value in values.items()
                        if not key.endswith("_reason") and value is not None)
        attempt = instant(item.get("nav_attempt_at"))
        stage, result = item.get("nav_attempt_stage"), item.get("nav_attempt_state")
        rejection = item.get("nav_attempt_reason")
        attempt_details = ""
        if (attempt and attempt <= observed and (read is None or read <= attempt)
                and valid_nav_attempt_kind(stage, result, rejection)):
            labels = {"BARS_OBSERVED": "Histórico recibido con barras.", "NO_BARS_RETURNED": "Respuesta sin barras.",
                      "HISTORY_NOT_FOUND": "Histórico no encontrado.", "SYMBOL_NOT_FOUND": "Símbolo no encontrado.",
                      "READ_FAILED": "Lectura fallida.", "DEFERRED": "Lectura diferida por la fuente compartida."}
            attrs += (f" data-fci-nav-attempt-at='{e(attempt.isoformat())}' data-fci-nav-attempt-stage='{e(stage)}'"
                      f" data-fci-nav-attempt-state='{e(result)}'")
            if rejection:
                attrs += f" data-fci-nav-attempt-reason='{e(rejection)}'"
            attempt_details = definition_list(
                {"attempt": attempt.isoformat(), "stage": "Histórico diario" if stage == "DAILY_BARS" else "Identidad del fondo",
                 "outcome": reasons[rejection] if rejection else labels[result]},
                fields("attempt|Último intento de lectura IOL|time;stage|Etapa de consulta;outcome|Resultado del intento"))

        def day_field(key):
            try:
                return date.fromisoformat(item.get(key))
            except (TypeError, ValueError):
                return None

        expected = day_field("expected_valuation_date")
        due = day_field("redemption_due_date")
        earliest = day_field("redemption_earliest_settlement_date")
        lifecycle = state_labels.get(item.get("lifecycle_state"))
        waiting = ""
        if expected and due and expected <= due:
            schedule = {"expected": expected.isoformat(), "due": due.isoformat(),
                        "earliest": earliest.isoformat() if earliest and earliest >= due else None,
                        "earliest_reason": "Falta la primera ventana acreditada por el calendario PAPER."}
            waiting = definition_list(schedule, fields(
                "expected|Fecha de valuación del rescate;due|Fecha prevista por el plazo observado;"
                "earliest|Primera fecha posible de acreditación PAPER"))
        elif lifecycle and expected and item.get("code") in {
                "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING", "FCI_NATIVE_PAPER_SUBSCRIPTION_WAITING_NAV",
                "FCI_DAILY_NAV_CONFLICTING_SAME_DATE"}:
            waiting = definition_list({"expected": expected.isoformat(), "lifecycle": lifecycle},
                                      fields("expected|Fecha de valuación pendiente;lifecycle|Estado en el ledger PAPER"))
        if waiting:
            phase = {"SETTLEMENT_WINDOW": "Ventana de acreditación abierta",
                     "WAIT_SETTLEMENT_WINDOW": "A la espera de la ventana de acreditación",
                     "BEFORE_PUBLICATION": "A la espera del cierre de valuación",
                     "VALUATION_COMPLETE": "Cierre de valuación cumplido"}.get(item.get("obligation_clock"))
            mark = {"NOT_DUE": "Aún no exigible", "UNVERIFIED": "Sin acreditar para esa fecha",
                    "CONFLICT": "Valores en conflicto", "MISSING": "Falta el valor de esa fecha",
                    "DATED_MARK_OBSERVED": "Valor de la fecha observado"}.get(item.get("obligation_nav"))
            if phase and mark:
                waiting += definition_list({"phase":phase, "mark":mark}, fields(
                    "phase|Ventana del modelo PAPER;mark|Cuotaparte de la fecha exigida"))
        native_fields = ("nav_value|Valor cuotaparte (ARS);nav_provider_at|Hora nativa de la cuotaparte|time;"
                         if "nav_value" in values else "")
        return (f"<div{attrs}>" + waiting + attempt_details + definition_list(values, fields(
            "source|Fuente de la cuotaparte;nav_valuation_date|Fecha de valuación;" + native_fields +
            "nav_known_at|Primera recepción del valor|time;"
            "last_read_at|Última consulta del histórico aceptada|time;redemption_business_days|Plazo de rescate IOL (días hábiles)|count;"
            "redemption_known_at|Plazo de rescate conocido desde|time")) + "</div>")

    results = tick.get("instrument_results")
    instruments = ""
    if results is not None:
        if (not isinstance(results, list) or len(results) > 64
                or any(not isinstance(item, dict)
                       or not re.fullmatch(r"[A-Z0-9._-]{1,40}", str(item.get("symbol", "")))
                       or item.get("real_routes_used") != []
                       or item.get("state") not in ("HOLD", "SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "NAV_MARKED",
                                                    "SETTLED", "REDEEM_REQUESTED", "REDEEMED")
                       or (item.get("lifecycle_state") is not None and item["lifecycle_state"] not in tuple(state_labels))
                       or not re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", str(item.get("code", ""))) for item in results)
                or len({item["symbol"] for item in results}) != len(results)):
            return missing
        instruments = ("<details><summary class='button'>Ver resultado PAPER por símbolo</summary>"
                       f"<p>{len(results)} resultados de símbolos en este ciclo. "
                       f"Inventario publicado: {native if native is not None else 'sin medición'} símbolos; "
                       f"{ars if ars is not None else 'sin medición de'} en ARS. "
                       "Los resultados pueden incluir tenencias anteriores o fichas pendientes de identidad.</p>"
                       "<ul class='preview-list'>" + "".join(
                           f"<li data-fci-symbol='{e(item['symbol'])}' data-fci-reason='{e(item['code'])}'>"
                           f"<strong>{e(item['symbol'])}</strong> · "
                           f"{e(state_labels.get(item.get('lifecycle_state'), state_labels[item['state']]))} · "
                           f"{e(reasons.get(item['code'], PAGE_REASONS.get(item['code'], fallback)))}"
                           + symbol_details(item) + "</li>" for item in results) +
                       "</ul></details>")
    policy = ""
    if tick.get("paper_policy"):
        import os
        from rc6_fund_treasury import POLICY
        if tick["paper_policy"] == NATIVE_PAPER_POLICY["schema"]:
            strategy = os.getenv("PAPER_FCI_TREASURY_POLICY")
            days = NATIVE_PAPER_POLICY["holding_horizon_business_days"]
            horizon = f"{days} día hábil" if days == 1 else f"{days} días hábiles"
            if strategy == POLICY:
                review = ("<p>La tesorería admite fondos de dinero clásicos en ARS con rescate T+0. "
                          f"La primera revisión ocurre al cabo de {e(horizon)}. "
                          "Porota vuelve a evaluar la tenencia con cada nueva valuación. "
                          "Puede solicitar el rescate en su ventana si el fondo queda fuera del mandato, falta caja "
                          "para las obligaciones previstas, se excede el presupuesto de riesgo o el valor neto cae "
                          "por debajo del principal. La revisión vigente "
                          "incluye las tenencias anteriores y conserva sus recibos de ingreso.</p>")
            elif strategy is None:
                review = f"<p>Permanencia de {e(horizon)} más el plazo de rescate observado.</p>"
            else:
                review = notice("Falta verificar la política de revisión de tesorería de esta versión.")
            policy = ("<details data-fci-policy='" + e(tick["paper_policy"]) + "'><summary class='button'>"
                      "Ver supuestos del modelo PAPER</summary><p>Política de simulación del release · "
                      "presupuesto por suscripción = capital PAPER verificado × fracción de riesgo por operación del motor" +
                      " · reserva mínima ARS " + e(NATIVE_PAPER_POLICY["minimum_cash_buffer_ars"]) +
                      " · costo de suscripción ARS " + e(NATIVE_PAPER_POLICY["subscription_fee_ars"]) +
                      " · costo de rescate ARS " + e(NATIVE_PAPER_POLICY["redemption_fee_ars"]) +
                      " · ventana " + e(NATIVE_PAPER_POLICY["open_hhmm"]) + "–" +
                      e(NATIVE_PAPER_POLICY["cutoff_hhmm"]) +
                      " ART. Son supuestos PAPER, no términos comerciales del bróker.</p>"
                      + review +
                      "<p>La solicitud mantiene el principal reservado. El efectivo se acredita sólo con la cuotaparte "
                      "verificada de la fecha de rescate y al cumplirse el plazo. La identidad, la cuotaparte y el "
                      "plazo de rescate conservan su fuente y fecha IOL.</p></details>")
        else:
            policy = notice("El recibo declara una política PAPER que esta versión no puede interpretar.")
    attrs = {"paper": fresh, "code": code, "state": state, "at": at,
             "native": native, "ars": ars, "mandates": mandates, "unevaluated": unevaluated, "truncated": truncated}
    data = " ".join(f"data-fci-{k}='{e(v)}'" for k, v in attrs.items() if v is not None)
    counts = "<div class='metric-grid'>" + "".join((
        metric("Símbolos IOL medidos", native, kind="count",
               reason="El recibo no acredita una lectura válida del inventario nativo."),
        metric("Símbolos medidos en ARS", ars, kind="count",
               reason="Falta el inventario nativo con la moneda observada por IOL."),
        metric("Mandatos externos de clase recibidos", mandates, kind="count",
               reason="El ciclo no alcanzó o no acreditó la lectura del mandato de clase y canal."),
    )) + "</div>"
    clock = ("Corte vencido" if fresh == "STALE" else "Corte") + " · " + clock_text(at)
    omitted = (f"<p>Fuera del lote de este ciclo: {unevaluated}."
               + (" Se conservan pendientes de evaluación." if unevaluated else "") + "</p>"
               if unevaluated is not None else "")
    distribution = ""
    if results:
        from collections import Counter
        states = Counter(item.get("lifecycle_state") or item["state"] for item in results)
        distribution = ("<p>Estado por símbolo en el detalle publicado · " +
                        " · ".join(f"{e(state_labels[k])} ({n})" for k, n in sorted(states.items())) + "</p>")
    if truncated is not None:
        omitted += f"<p>Resultados omitidos del recibo por límite de tamaño: {truncated}.</p>"
    return (f"<section class='panel' {data}>" + heading +
            distribution + f"<p>{e(clock)} · Resultado destacado del ciclo · {e(state_labels[state])} · {e(reasons.get(code, PAGE_REASONS.get(code, fallback)))}</p>" +
            counts +
            "<p>Los conteos corresponden al recibo del worker. Cero es una medición publicada; un campo ausente conserva su causa. "
            "Cada símbolo conserva sus requisitos de identidad, cuotaparte, rescate y disponibilidad de caja.</p>" + omitted + instruments + policy +
            f"<p class='source-line'>Tesorería PAPER · FCI_PAPER_TICK · {e(release[0][:12])}</p></section>")


def render(p, destination, tab):
    if tab == "resumen":
        if p.filters.get("inversion") == "cartera":
            from .investment import investment_desk
            return investment_desk(p)
        portfolio = "<p><a class='button' href='/trading?inversion=cartera'>Cartera e inversión</a></p>"
        iol = getattr(p, "market_provider", None) == "IOL_REST"
        if iol and p.filters.get("family_view") != "shadow":
            return portfolio + render_paper_family_status(p, destination, tab)
        switch = portfolio + (family_view_link(destination, tab, shadow=False) if iol else "")
        page = shadow_rows(p, "strategies")
        if page.state not in {"AVAILABLE", "PARTIAL"} or page.total == 0:
            return switch + notice(CATALOG_CLOCK_NOTE) + render_table(p, destination, tab, family_summary(p), "Aptitud del catálogo por familia",
                                FAMILY_CATALOG, FAMILY_CATALOG_DETAIL, aggregate=True, note=family_catalog_note(page))
        return switch + render_table(p, destination, tab, page, "Routing de familias · evaluación SHADOW", **routing_options(page))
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
                  ("IOL REST aporta tasa, monto y plazo. El modelo PAPER mide la vigencia con el reloj de recepción local del libro."
                   if getattr(p, "market_provider", None) == "IOL_REST" else
                   "Fuente operativa no acreditada; el registro de origen no autoriza entradas PAPER.") + "</p>")
        if decisions:
            decision_page = p.cauciones(decisions=True)
            for row in decision_page.rows:
                row["observation"] = {
                    "NO_ELIGIBLE_OFFER": "Ninguna oferta elegible",
                    "CANDIDATE_SELECTED": "Oferta seleccionada",
                }.get(row["reason"], PAPER_FAMILY_REASONS.get(row["reason"], row["reason"]))
                if row["status"] == "HOLD" and not row.get("paper_id") and not row.get("selected"):
                    row["principal_reason"] = "Sin oferta elegida en este intento."
                    row["paper_id_reason"] = "Sin colocación por decisión HOLD."

            def attempt_fields(row):
                columns = fields("request_id|Solicitud;reason|Código del motivo;currency|Moneda;"
                                 "selected|Oferta seleccionada;candidates|Ofertas evaluadas;"
                                 "offer_rejections|Motivos de descarte;entry_authority|Autoridad;source|Fuente")
                return tuple(field for field in columns
                             if row.get(field.key) not in (None, "", {}) and
                             (field.key != "reason" or row["reason"] != row["observation"]))

            return lead + render_table(
                p, destination, tab, decision_page, "Decisiones de asignación · incluso HOLD",
                fields("evaluated_at|Evaluado|time;status|Resultado PAPER|status;observation|Motivo;principal|Principal seleccionado|money;paper_id|Colocación PAPER"),
                attempt_fields, identity=False, evidence=False,
                note="HOLD es una decisión durable; no equivale a una colocación ni a una falla de proveedor.")
        return lead + render_table(
            p, destination, tab, _explain_withheld_caucion(p.cauciones()), "Colocaciones caución · ledger PAPER",
            fields("opened_at|Apertura|time;status|Estado|status;currency|Moneda;principal|Principal|money;tna_percent|TNA (%)|percent;maturity_at|Vencimiento|time"),
            caucion_detail,
            identity=False, evidence=False,
            note="TNA registrada en la colocación (fracción × 100); no representa cotización actual. Interés neto = bruto menos costos registrados.")
    note = {"equity-spot": "ACCIONES / CEDEARS / ETF: signal, economics y risk conservan autoridades independientes.",
            "scalping": "Inventario de referencia. El diagnóstico del ciclo de Scalping muestra las variantes que el worker priorizó y evaluó.",
            "renta-fija": "Renta fija usa convención nominal/precio y settlement propios. No hay fallback a momentum equity.",
            "derivados": "Opciones y futuros requieren el contrato exacto y un lifecycle especializado. Los datos derivados requieren un recibo propio vigente.",
            "tesoreria": "FCI usa NAV y plazos de suscripción/rescate; no se enruta por momentum scanner. Cauciones tiene su vista propia."}[tab]
    page = p.catalog(families=FAMILY_GROUPS[tab])
    prepare_catalog(page)
    note += " " + CATALOG_CLOCK_NOTE
    title = dict(destination.tabs)[tab]
    lead, columns = "", TRADING_CATALOG
    if tab == "scalping":
        title = "Catálogo de referencia para SCALPING"
        if p.market_provider == "IOL_REST":
            lead = scalping_status(p)
    elif tab == "renta-fija":
        columns = (Field("symbol", "Símbolo del catálogo"), *TRADING_CATALOG[1:])
    if p.market_provider == "IOL_REST":
        if tab == "tesoreria":
            from .fund_movements import render_movements
            lead += render_movements(p, fund_paper_receipt(p))
            lead += fund_paper_status(p)
        if tab in {"tesoreria", "renta-fija"}:
            from .family_execution import execution_link
            families = ("FCI",) if tab == "tesoreria" else ("BONOS", "LETRAS", "OBLIGACIONES")
            lead += ("<nav class='pager' aria-label='Motores SHADOW'>" +
                     "".join(execution_link("/trading", family) for family in families) + "</nav>")
        from .variant_evidence import add_variant_evidence
        add_variant_evidence(p, page, tab)
    receipts = (fields("routing_evidence|Estrategia y alcance de selección;"
                       "market_evidence|Evidencia de mercado de la variante;admission_evidence|Recibo PAPER de la variante")
                if p.market_provider == "IOL_REST" else ())
    def trading_catalog_detail(row):
        catalog = tuple(field for field in catalog_detail(row) if field.key not in {"catalog_reason", "readiness_as_of"})
        return (*TRADING_CATALOG_DETAIL, *catalog, *published_family_detail(row, tab), *receipts)

    return lead + render_table(p, destination, tab, page, title, columns, trading_catalog_detail,
                               evidence=False, note=note)
