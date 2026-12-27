"""Read-only view of the family simulations included in verified worker cuts."""
import os
import re
from urllib.parse import urlencode

from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_shadow_runtime.family_execution import DISPLAY_PER_FAMILY, FAMILIES, SCHEMA

from .components import Field, clock, e, fields, notice, number, table
from .family_sources import FAMILIES as FAMILY_NAMES
from .projection import Page, TZ, age, utc_clock


TITLE = "Resultados SHADOW por familia"
STATES = {"CLOSED": "Simulación cerrada", "OPEN": "Simulación abierta",
          "EVALUATED": "Evaluado", "HOLD": "En espera (HOLD)"}
PHASES = {"OPEN": "abierta", "PREOPEN": "en preapertura", "CLOSED": "cerrada"}
CUTS = {"FAMILY_MODEL_CUT": "Publicación de los motores de familia",
        "FAMILY_MODEL_ARCHIVE": "Recibo archivado de los motores de familia",
        "COMMITTED": "Publicación integral del worker SHADOW",
        "HISTORICAL": "Última publicación integral archivada"}
BASIS = {"IOL_NAV_HOLD_MONTHS": "Tenencia mensual por VCP IOL · capital independiente y costos supuestos",
         "HISTORICAL_REPLAY": "Reproducción histórica", "FORWARD_SHADOW": "Simulación en seguimiento",
         "OBSERVED_INPUT_MODEL": "Modelo con datos observados",
         "IOL_SYMBOL_FORWARD_SCENARIO": "Escenario en seguimiento del símbolo nativo de IOL"}
FUND_VALUATION = {
    "IOL_NATIVE_SYMBOL_DAILY": "Histórico diario del símbolo en IOL.",
    "IOL_DAILY_WITH_CAFCI_CLASS": "Valor diario de IOL y clase contrastada con CAFCI.",
    "CAFCI_CLASS_CONDITIONAL_NO_IOL_BINDING": "Escenario de una clase publicada por CAFCI. Su correspondencia con el símbolo de IOL queda abierta.",
}
REASONS = {
    "SHADOW_FAMILY_JOURNAL_UNAVAILABLE": "El worker no pudo acceder al registro de las simulaciones.",
    "SHADOW_MODEL_INPUT_INVALID": "El motor rechazó los datos de entrada.",
    "SHADOW_MODEL_INPUT_UNAVAILABLE": "El motor no devolvió una evaluación para la familia.",
    "FCI_SHADOW_REDEMPTION_SETTLED": "Se acreditó el rescate en la caja simulada.",
    "FCI_IOL_SYMBOL_NOT_FOUND": "IOL no encontró la ficha del símbolo en esta consulta.",
    "FCI_IOL_DAILY_ENDPOINT_NOT_FOUND": "IOL no encontró el histórico diario solicitado para este símbolo.",
    "FCI_IOL_DAILY_READ_FAILED": "La consulta del histórico a IOL falló. La fecha del último valor conserva su origen.",
    "FCI_SHADOW_SUBSCRIPTION_NAV_PENDING": "La suscripción espera su valor de cuotaparte.",
    "FCI_SHADOW_REDEMPTION_NAV_PENDING": "El rescate espera su valor de cuotaparte.",
    "FCI_SHADOW_REDEMPTION_CASH_PENDING": "El importe del rescate está pendiente de acreditación.",
    "FCI_SHADOW_FRESH_NAV_REQUIRED": "Falta una valuación vigente de la clase.",
    "FCI_SHADOW_SUBSCRIPTION_WINDOW_CLOSED": "La ventana de suscripción está cerrada.",
    "FCI_SHADOW_REDEMPTION_WINDOW_PENDING": "Las cuotapartes esperan la ventana de rescate.",
    "FCI_EXACT_NAV_CLASS_UNVERIFIED": "Falta conciliar la clase exacta a partir de sus valuaciones.",
    "FCI_IOL_DAILY_SERIES_EMPTY": "IOL identificó el fondo y devolvió el histórico sin valores diarios.",
    "FCI_IOL_DAILY_NAV_REQUIRED": "La serie del símbolo todavía no tiene los valores diarios necesarios para este escenario.",
    "FCI_IOL_NATIVE_IDENTITY_UNVERIFIED": "La ficha nativa no permitió conciliar símbolo, tipo, mercado y moneda.",
    "FCI_CAFCI_CANDIDATE_NAV_STALE": "La última valuación de esta clase precede a la fecha de la planilla.",
    "FCI_CAFCI_CANDIDATE_SOURCE_UNVERIFIED": "La planilla de clases alternativas no pasó la verificación de origen.",
    "FCI_OUTSIDE_CASH_PARKING_MANDATE": "La clase está fuera del mandato de inversión de la caja simulada.",
    "FCI_CASH_STRATEGY_ARS_ONLY": "La estrategia de tesorería asigna caja en pesos.",
    "FCI_CASH_STRATEGY_REQUIRES_CLASSIC_MONEY_MARKET_T0": "La estrategia exige un fondo monetario clásico con rescate en el día.",
    "FCI_SHADOW_CASH_ALREADY_RESERVED": "La caja quedó reservada para otra clase.",
    "FCI_SHADOW_NAV_REVISION_REVIEW": "Una revisión de la cuotaparte requiere conciliar la valuación anterior.",
    "REPO_SHADOW_PLACED": "El modelo registró una colocación.",
    "REPO_SHADOW_MATURED": "La colocación venció y el modelo acreditó capital e interés.",
    "REPO_REFERENCE_UNAVAILABLE": "Falta un libro de cauciones de IOL para esta moneda.",
    "IOL_REPO_NO_VERIFIED_TERMS": "La consulta no acreditó plazos de caución con vencimiento hábil para esta rueda.",
    "CAUCION_REPO_BOOK_COUNTERPARTY_FILL_UNVERIFIED": "Hay una referencia de tasa del colocador; falta verificar liquidez de la contraparte y el modelo de ejecución PAPER.",
    "IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS": "IOL confirmó los plazos, pero la consulta no devolvió una punta de libro utilizable.",
    "REPO_BID_RATE_MISSING": "El libro no acredita la tasa para colocar.",
    "REPO_BID_AMOUNT_MISSING": "El libro no acredita el monto disponible para colocar.",
    "REPO_COLOCADORA_BID_MISSING": "Falta la referencia bid del colocador; la tasa no acredita una contraparte ejecutable.",
    "REPO_FREE_CASH_ASSIGNED_TO_BEST_NET": "El modelo asignó la caja de esta moneda al plazo con mejor interés neto.",
    "FI_SHADOW_LIQUIDITY_ENTRY": "El libro observado permitió modelar la compra.",
    "FI_SHADOW_HORIZON_EXIT": "Se cumplió el plazo de tenencia de la simulación.",
    "FI_SHADOW_TARGET_EXIT": "La valuación alcanzó el objetivo de salida.",
    "FI_SHADOW_STOP_EXIT": "Se alcanzó el límite de pérdida del modelo.",
    "FI_SHADOW_BOOK_MISSING": "Faltan puntas de compra y venta para esta variante.",
    "FI_SHADOW_PROVIDER_ANALYTICS_UNAVAILABLE": "Faltan las métricas financieras del proveedor para esta especie.",
    "FI_SHADOW_PROVIDER_SIMULATION_UNAVAILABLE": "El proveedor no acreditó la simulación de pagos.",
    "FI_SHADOW_PROVIDER_FLOW_BALANCE_CONSERVATION_INVALID": "El saldo inicial menos las amortizaciones difiere del saldo final.",
    "FI_SHADOW_PROVIDER_FLOW_DATE_OR_PERIOD_MISMATCH": "La fecha o el período de pago no concilia entre recibos o con el plazo contractual.",
    "FI_SHADOW_PROVIDER_QUOTE_UNIT_UNAVAILABLE": "Falta acreditar la base de cotización por valor nominal.",
    "FI_SHADOW_IOL_FLOW_DATE_OUTSIDE_CONTRACT": "Un pago de IOL queda fuera del plazo contractual.",
    "FI_SHADOW_IOL_FLOW_SETTLEMENT_MISMATCH": "El comienzo del flujo no concilia con la liquidación.",
    "FI_SHADOW_IOL_FLOW_SINGLE_PAYMENT_UNVERIFIED": "El único pago informado requiere respaldo contractual.",
    "FI_SHADOW_NATIVE_QUOTE_ONLY": "Sólo hay cotización de la especie. Falta el flujo en su moneda de pago.",
    "FI_SHADOW_ISSUER_MATURITY_CONFLICT": "El vencimiento difiere del documento de emisión.",
    "FI_SHADOW_ISSUER_FREQUENCY_CONFLICT": "La frecuencia de pago difiere de la emisión.",
    "FI_SHADOW_ISSUER_AMOUNT_CONFLICT": "El importe por nominal contradice las condiciones de emisión.",
    "FI_SHADOW_ISSUER_DAY_COUNT_UNVERIFIED": "El importe difiere del prorrateo mensual. Falta contrastar la convención de días.",
    "FI_SHADOW_ISSUER_CURRENCY_CONFLICT": "La moneda de pago no coincide con la del contrato.",
    "FI_SHADOW_ISSUER_IDENTITY_CONFLICT": "La especie no coincide con la identidad de la emisión.",
    "FI_SHADOW_ISSUER_PRINCIPAL_CONFLICT": "El capital informado difiere del contractual.",
    "FI_SHADOW_ISSUER_DATE_CONFLICT": "La fecha de pago difiere de la emisión.",
    "FI_SHADOW_PROVIDER_FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED": "Faltan flujos de pago o las filas de los recibos difieren.",
    "FI_SHADOW_PROVIDER_TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH": "El capital al vencimiento difiere del residual acreditado.",
    "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED": "Falta un cronograma de pagos por valor nominal para esta especie.",
    "FI_SHADOW_PROVIDER_CER_PAYMENT_UNVERIFIED": "Falta conciliar el capital ajustado por CER. El valor técnico actual es una estimación del pago.",
    "FI_SHADOW_IOL_PROJECTION_NOT_FOUND": "IOL devolvió sin proyección de flujos para esta especie.",
    "FI_SHADOW_IOL_ONE_NOMINAL_UNAVAILABLE": "IOL no aportó la simulación de un nominal para conciliar los pagos.",
    "FI_SHADOW_IOL_PRINCIPAL_RESIDUAL_MISMATCH": "La suma de las amortizaciones difiere del capital residual informado.",
    "FI_SHADOW_IOL_FINAL_PAYMENT_MATURITY_MISMATCH": "El último pago proyectado por IOL tiene una fecha distinta al vencimiento publicado.",
    "FI_SHADOW_IOL_ANALYTICS_UNAVAILABLE": "IOL no devolvió la analítica necesaria para contrastar los flujos.",
    "FI_SHADOW_BOOK_STALE": "El libro de esta variante está vencido.",
    "FI_SHADOW_SESSION_CLOSED": "La sesión del instrumento está cerrada.",
    "FI_SHADOW_SPREAD_LIMIT": "La diferencia entre las puntas excede el límite del modelo.",
}
EVENTS = {"SHADOW_SUBSCRIPTION_RESERVED": "Reserva para suscripción", "SHADOW_UNITS_ALLOCATED": "Asignación de cuotapartes",
          "SHADOW_REDEMPTION_REQUESTED": "Solicitud de rescate", "SHADOW_REDEMPTION_MARKED": "Valuación del rescate",
          "SHADOW_CASH_SETTLED": "Acreditación de caja", "PLACEMENT": "Colocación", "MATURITY": "Cobro al vencimiento",
          "SHADOW_BUY": "Compra simulada", "SHADOW_SELL": "Venta simulada"}
CLOCK_BASIS = {"WORKER_EVALUATION_ONLY": "Reloj de evaluación del motor. Falta una captura de la fuente.",
               "SOURCE_CAPTURE": "Captura de la fuente", "FIRST_JOINT_IOL_CAFCI_CAPTURE": "Primera conciliación entre IOL y CAFCI",
               "ARCHIVE_REVALIDATED_AT": "Revalidación del archivo", "LOCAL_HTTP_RECEIPT": "Recepción local de la consulta IOL",
               "PUBLIC_HTTP_CAPTURE": "Captura del panel público de IOL",
               "IOL_NATIVE_BOOK_UPDATE": "Actualización del libro informada por IOL",
               "DIRECT_GET_RECEIPT_NATIVE_DEPTH_TIME_UNKNOWN": "Recepción local de las puntas. IOL no fechó la profundidad.",
               "HISTORICAL_TRADE_HYPOTHETICAL_SPREAD": "Negocio histórico usado para modelar las puntas"}

COLUMNS = fields("symbol|Instrumento;family_label|Familia;state_label|Estado SHADOW;"
                 "entry_cash|Desembolso simulado|exact_cash;exit_cash|Cobro simulado|exact_cash;"
                 "net_pnl|Resultado neto simulado|exact_cash")
DETAIL = fields("state|Código de estado;reason|Código de decisión;reference|Referencia del caso;"
                "currency|Moneda;basis_label|Base de la simulación;basis|Código de la base;"
                "source_at|Reloj de la evidencia|datetime;source_clock_label|Qué mide este reloj;"
                "source_age_seconds|Antigüedad de la evidencia (s)|number;"
                "entry_at|Registro de la entrada|datetime;exit_at|Registro de la salida|datetime;"
                "entry_valuation_date|Fecha de valuación de entrada;exit_valuation_date|Fecha de valuación de salida;"
                "valuation_source_label|Fuente y alcance de la valuación;broker_symbol|Símbolo consultado en IOL;"
                "broker_symbol_context|Símbolo IOL en estudio;last_iol_read_at|Última consulta del histórico a IOL|datetime;"
                "daily_bars_observed|Valores diarios observados;outstanding_units_reported|Cuotapartes emitidas informadas;"
                "class_name|Clase del fondo;cafci_class_id|Clase CAFCI;category|Categoría CAFCI;"
                "cash_strategy_eligible|Admitida por la estrategia de tesorería;observed_nav|Último valor por cuotaparte observado;"
                "valuation_date|Última fecha de valuación;expected_valuation_date|Fecha de valuación exigida por la estrategia;"
                "observed_nav_known_at|Valuación conocida el|datetime;"
                "settlement_days|Liquidación modelada (días hábiles);channel_settlement_days|Rescate publicado por IOL (días hábiles);"
                "class_settlement_days|Rescate informado por CAFCI (días hábiles);"
                "provenance.redemption_terms_known_at|Plazo de rescate de IOL consultado el|datetime;entry_nav|Valor por cuotaparte de entrada;"
                "exit_nav|Valor por cuotaparte de salida;units|Cuotapartes;cash_available_date|Fecha de acreditación;"
                "entry_nav_known_at|Valuación de entrada conocida el|datetime;exit_nav_known_at|Valuación de salida conocida el|datetime;"
                "maturity_at|Vencimiento|datetime;term_days|Plazo (días);tna_percent|TNA (%);"
                "principal|Capital simulado|exact_cash;gross_interest|Interés bruto simulado|exact_cash;"
                "rate_basis|Origen de la tasa;provenance.panel_at|Hora del panel IOL|datetime;"
                "provenance.captured_at|Captura del panel|datetime;"
                "fees|Gastos simulados|exact_cash;detail.quantity_vn|Cantidad nominal;"
                "detail.entry_fee|Gastos de entrada|exact_cash;detail.exit_fee|Gastos de salida|exact_cash;"
                "price_assumption|Supuesto de precio o profundidad;fee_assumption|Base de gastos;"
                "detail.entry_book_at|Dato de mercado de entrada|datetime;detail.exit_book_at|Dato de mercado de salida|datetime;"
                "book_clock_label|Reloj usado para las puntas;detail.exit_commission_rebated_intraday|Comisión de venta intradiaria bonificada;"
                "redemption_cash_pending|Crédito de rescate pendiente|exact_cash;"
                "projected_flow|Flujo indicativo por nominal;scenario_basis_label|Base del escenario de precio;"
                "detail.scenario_trade_at|Negocio usado para el escenario|datetime;scenarios_display|Escenarios de salida|lines;"
                "investment_lines|Análisis para tenencia|lines;investment_sources|Fuentes del contrato|lines;"
                "events_display|Movimientos de la simulación|lines")


def execution_url(path, family=None):
    params = {"family_view": "motores"}
    if family:
        params["family"] = family
    return path + "?" + urlencode(params)


def execution_link(path, family=None):
    label = "Resultados SHADOW de " + FAMILY_NAMES[family] if family else TITLE
    return f"<a class='button' href='{e(execution_url(path, family))}'>{e(label)}</a>"


def _receipt(p, phase):
    from rc6_shadow_runtime.family_execution import read_cut
    from rc6_shadow_runtime.timing import SOURCE_MAX_AGE_SECONDS

    candidates = []
    # Only SHADOW owns these experimental family receipts. A PAPER
    # operational selection is neither a source nor a historical fallback.
    separate = read_cut(p.shadow_root, as_of=p.now)
    if separate["state"] == "FAMILY_MODEL_CUT":
        seconds = age(separate["report"]["as_of"], p.now)
        scope = "FAMILY_MODEL_CUT" if seconds is not None and seconds <= SOURCE_MAX_AGE_SECONDS else "FAMILY_MODEL_ARCHIVE"
        candidates.append((separate, scope))
    if p.shadow.get("report"):
        candidates.append((p.shadow, "COMMITTED" if p.shadow_fresh else "HISTORICAL"))
    else:
        candidates.append((p.shadow_history, "HISTORICAL"))
    available = [(cut, scope) for cut, scope in candidates if "family_execution" in cut.get("report", {})]
    if not available:
        return {}, {}, "UNAVAILABLE", "El worker todavía no publicó un recibo de estos motores en el corte consultado."
    coordinates = {"source_sha": os.getenv("POROTA_BUILD_SHA"), "source_tree": os.getenv("POROTA_CANDIDATE_TREE_SHA")}
    pinned = all(isinstance(v, str) and re.fullmatch("[a-f0-9]{40}", v) for v in coordinates.values())
    release = []
    if pinned:
        for cut, scope in available:
            data = cut["report"]["family_execution"]
            if isinstance(data, dict) and all(data.get(key) == value for key, value in coordinates.items()):
                release.append((cut, scope))
    cut, scope = max(release or available, key=lambda item: utc_clock(item[0]["report"].get("as_of")) or "")
    if pinned and not release:
        scope = "HISTORICAL"
    report = cut["report"]
    payload = report["family_execution"]
    stamp = utc_clock(report.get("as_of"))
    if not (isinstance(payload, dict) and payload.get("schema") == SCHEMA and payload.get("mode") == "SHADOW"
            and payload.get("entry_authority") is False and payload.get("real_routes_used") == []
            and stamp and utc_clock(payload.get("as_of")) == stamp and age(stamp, p.now) is not None
            and isinstance(payload.get("rows"), list) and len(payload["rows"]) <= DISPLAY_PER_FAMILY * len(FAMILIES)
            and all(isinstance(r, dict) and r.get("family") in FAMILIES and isinstance(r.get("state"), str)
                    and r["state"] in STATES for r in payload["rows"])):
        return {}, {}, "INVALID", "El recibo de motores no acredita su esquema, reloj o alcance SHADOW."
    return payload, cut.get("pointer", {}), scope, ""


def _events(events):
    entries = []
    for event in events[:16]:
        if not isinstance(event, dict):
            continue
        kind = event.get("event") or event.get("kind")
        if not isinstance(kind, str):
            continue
        stamp = clock(event.get("at"), include_year=True)
        parts = [EVENTS.get(kind, kind[:80])]
        if stamp != "NO_VERIFICADO":
            parts.append(stamp)
        amount = event.get("cash_delta", event.get("cash"))
        if amount is not None:
            parts.append(f"{str(amount)[:80]} {str(event.get('currency') or '')[:12]}".strip())
        entries.append(" · ".join(parts))
    if len(events) > 16:
        entries.append(f"Se muestran los primeros 16 de {len(events)} movimientos.")
    return entries


def _row(original, now):
    row = dict(original)
    row.update(symbol=original.get("instrument"), family_label=FAMILY_NAMES[row["family"]],
               state_label=STATES[row["state"]], source_age_seconds=age(row.get("source_at"), now))
    row["basis"] = row.get("basis") or row.get("execution_basis")
    row["basis_label"] = BASIS.get(row["basis"]) if isinstance(row["basis"], str) else None
    if row["basis"] == "IOL_NAV_HOLD_MONTHS":
        row["basis_label"] += f" · {row.get('tenure_months')} mes(es) · rescate desde {row.get('review_from')} en ventana hábil"
    if row["family"] == "FCI" and isinstance(row.get("valuation_basis"), str):
        row["valuation_source_label"] = FUND_VALUATION.get(row["valuation_basis"])
    if isinstance(row.get("reason"), str):
        row["reason_label"] = REASONS.get(row["reason"])
    if isinstance(row.get("events"), list):
        row["events_display"] = _events(row["events"])
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    provenance = row.get("provenance") if isinstance(row.get("provenance"), dict) else {}
    clock_basis = row.get("source_clock_basis") or provenance.get("clock_basis")
    if isinstance(clock_basis, str):
        row["source_clock_label"] = CLOCK_BASIS.get(clock_basis, clock_basis)
    elif row["family"] in {"BONOS", "LETRAS", "OBLIGACIONES"} and row["state"] == "HOLD" and not detail.get("captured_at"):
        row["source_clock_label"] = "Evaluación del motor sin libro observado."
    assumption = detail.get("book_basis") or provenance.get("fill_assumption")
    book_clock = detail.get("book_clock_basis")
    if isinstance(book_clock, str):
        row["book_clock_label"] = CLOCK_BASIS.get(book_clock, book_clock)
    if isinstance(assumption, str):
        row["price_assumption"] = {
            "IOL_TRADE_PLUS_MINUS_10_BPS_HYPOTHETICAL_NO_DEPTH": "Puntas modeladas a ±10 puntos básicos del negocio histórico. Profundidad sin observar.",
            "IOL_REST_TOP_ASSUMED_PER_VERIFIED_QUOTED_LOT": "Mejores puntas de IOL asignadas al lote nominal del modelo.",
            "PUBLISHED_MINIMUM_ONCE_WITH_UNOBSERVED_DEPTH": "Se simuló una colocación por el mínimo publicado. Profundidad sin observar.",
            "MODELED_NOTIONAL_WITHOUT_BOOK_DEPTH": "Capital fijado por el modelo. El panel publicó montos agregados sin profundidad.",
            "TEN_PERCENT_OF_OBSERVED_BID": "Hipótesis histórica: 10 % del monto bid del colocador (mismo lado); no acredita liquidez de contraparte ni ejecución.",
        }.get(assumption, assumption)
    if provenance.get("account_costs_verified") is False or detail.get("fee_basis") in {
            "PAPER_PUBLIC_ESTIMATE_NO_REBATE_ACCOUNT_UNVERIFIED", "IOL_PUBLIC_GOLD_ESTIMATE_ACCOUNT_UNVERIFIED"}:
        row["fee_assumption"] = "Gastos modelados con tarifas públicas."
    if provenance.get("rate_basis") == "100*(MONTO_FUTURO/MONTO_CONTADO-1)*365/DIAS":
        row["rate_basis"] = "Tasa anual implícita en el cociente entre monto futuro y monto contado del panel."
    review = detail.get("investment_review")
    if isinstance(review, dict):
        state = review.get("status")
        opinion = {"PROVIDER_ONLY": "Flujo del proveedor sin segunda fuente",
                   "CONTRADICTION": "Conflicto contractual. Flujo excluido",
                   "PARTIAL_CHECK": "Contraste parcial de las condiciones",
                   "TREASURY_PAYMENT_ONLY": "Pago del Tesoro contrastado",
                   "NATIVE_QUOTE_ONLY": "Sólo cotización de la variante",
                   "MISSING": "Faltan condiciones de emisión"}.get(str(state), "Sin dictamen")
        lines = [opinion + " · sin autorización de entrada"]
        for key, title in (("quote_currency", "Moneda de cotización"), ("payment_currency", "Moneda de pago"),
                           ("maturity", "Vencimiento"), ("known_at", "Información disponible desde"),
                           ("risk", "Riesgo"), ("hold_reason", "Código de espera")):
            if review.get(key):
                lines.append(f"{title} · {review[key]}")
        if state in ("PARTIAL_CHECK", "PROVIDER_ONLY", "TREASURY_PAYMENT_ONLY") and all(
                review.get(k) for k in ("next_payment_date", "next_payment_per_vn", "payment_currency")):
            lines.append(f"Pago indicativo por VN · {review['next_payment_per_vn']} "
                         f"{review['payment_currency']} el {review['next_payment_date']}")
        row["investment_lines"] = lines
        if isinstance(review.get("sources"), (tuple, list)):
            row["investment_sources"] = [url for url in review["sources"]
                                         if isinstance(url, str) and url.startswith("https://")]
    flow = detail.get("projected_payment")
    if isinstance(review, dict) and review.get("status") in ("CONTRADICTION", "NATIVE_QUOTE_ONLY", "MISSING"):
        flow = None
    if isinstance(flow, dict) and all(flow.get(k) is not None for k in ("amount", "currency", "payment_date")):
        row["projected_flow"] = f"{flow['amount']} {flow['currency']} por valor nominal el {flow['payment_date']}"
    scenarios = detail.get("scenarios")
    if detail.get("scenario_basis") == "DATED_LAST_TRADE_PLUS_MINUS_3_PERCENT_NO_DEPTH_OR_COUPONS":
        row["scenario_basis_label"] = "Un valor nominal al último negocio fechado. Sensibilidad de ±3 % con gastos estimados. Sin profundidad ni cobro de cupones."
    if isinstance(scenarios, list):
        labels = {"UP_3_PERCENT": "Suba del 3 %", "UNCHANGED": "Precio constante", "DOWN_3_PERCENT": "Baja del 3 %"}
        row["scenarios_display"] = [
            f"{labels[s['scenario']]} · cobro {s['hypothetical_exit_cash']} {row['currency']} "
            f"· neto {s['hypothetical_net_pnl']} {row['currency']}" for s in scenarios[:3]
            if isinstance(s, dict) and isinstance(s.get("scenario"), str) and s["scenario"] in labels
            and s.get("hypothetical_exit_cash") is not None and s.get("hypothetical_net_pnl") is not None]
    if row["state"] in {"HOLD", "EVALUATED"}:
        for key in ("entry_at", "exit_at", "entry_cash", "exit_cash", "net_pnl"):
            row.pop(key, None)
        row["entry_cash_reason"] = "Sin desembolso registrado."
        row["exit_cash_reason"] = "Sin cobro registrado."
        row["net_pnl_reason"] = "Sin resultado realizado."
    elif row["state"] == "OPEN":
        row.pop("exit_at", None)
        row.pop("exit_cash", None)
        row.pop("net_pnl", None)
        row["redemption_cash_pending"] = row.get("redemption_cash")
        row["exit_cash_reason"] = "El cobro está pendiente."
        row["net_pnl_reason"] = "Pendiente de cierre."
    return row


def _details(row):
    from .components import lookup
    return ((Field("reason_label", "Motivo"),) if row.get("reason_label") else ()) + tuple(
        f for f in DETAIL if f.key in {"reason", "source_at", "reference"}
        or lookup(row, f.key) not in (None, "", [], {}))


def render_execution(p, path):
    phase = byma_paper_spot_phase(p.now)
    payload, pointer, scope, problem = _receipt(p, phase)
    now = p.now.isoformat()
    family, query, state = (p.filters.get(key, "") for key in ("family", "q", "state"))
    from rc6_shadow_runtime.family_execution import additional_rows
    from rc6_dynamic_universe.common import digest

    # The producer only retains its latest independent CUT and INDEX. A
    # valid index can disappear during publication; its digest is validated
    # by additional_rows, so availability must be included in the cursor.
    indexed = additional_rows(p.shadow_root, payload) if payload else []
    retained = [r for r in payload["rows"] + indexed if not family or r["family"] == family] if payload else []
    rows = [r for r in retained if (not state or r["state"] == state)
            and query.strip().casefold() in str(r.get("instrument") or "").casefold()]
    rows.sort(key=lambda r: tuple(STATES).index(r["state"]))
    generation = pointer.get("generation_id")
    snapshot = (digest({"generation": generation or digest(payload),
                        "index": payload.get("index_digest") if indexed else None,
                        "family": family, "q": query, "state": state})
                if payload else "")
    requested = p.filters.get("family_snapshot", "")
    reset = (p.offset > 0 or bool(requested)) and (not snapshot or requested != snapshot)
    offset = 0 if reset else p.offset
    attrs = {"scope": scope, "phase": phase, "date-art": p.now.astimezone(TZ).date().isoformat(),
             "viewed-at": now, "as-of": payload.get("as_of", ""),
             "offset": offset, "pagination-reset": "true" if reset else "false",
             "family-snapshot": snapshot, "visible-total": len(rows)}
    for name, value, size in (("generation", pointer.get("generation_id"), 64),
                              ("source-sha", payload.get("source_sha"), 40),
                              ("source-tree", payload.get("source_tree"), 40)):
        if isinstance(value, str) and re.fullmatch(f"[a-f0-9]{{{size}}}", value):
            attrs[name] = value
    data = " ".join(f"data-{key}='{e(value)}'" for key, value in attrs.items())
    header = (f"<section class='panel' id='family-execution' {data}><h2>{TITLE}</h2>"
              f"<p>Rueda spot PAPER {PHASES[phase]} al consultar el "
              f"<time datetime='{e(now)}'>{e(clock(now, include_year=True))}</time>.</p>")
    if payload:
        as_of = payload["as_of"]
        header += (f"<p>{CUTS[scope]} · <time datetime='{e(as_of)}'>{e(clock(as_of, include_year=True))}</time>. "
                   "Los importes corresponden a la caja simulada de cada caso SHADOW. "
                   "<a href='/en-vivo/cierres'>Ver operaciones cerradas del ledger PAPER</a>.</p>")
        if payload.get("prospective_intraday_replay")=="NO_VERIFICADO_NO_DURABLE_OPEN_INPUT":
            header += notice("Observación SHADOW al cierre con fuentes disponibles al reloj del corte. "
                             "Oportunidades intradía no capturadas: no verificadas; no se reconstruye la rueda.")
        legacy = payload.get("legacy_existing_case_open_replay")
        if isinstance(legacy, dict):
            counters = [legacy.get(k) for k in ("applied", "backlog", "gaps")]
            if all(type(n) is int and n >= 0 for n in counters):
                header += notice(f"Continuación de casos SHADOW existentes · registro acumulado: "
                                 f"{counters[0]} observaciones de rueda reproducidas al cierre, "
                                 f"{counters[1]} pendientes, {counters[2]} brechas. "
                                 "No acredita nuevas oportunidades intradía ni operaciones PAPER.")
            else:
                header += notice("Continuación de casos SHADOW existentes: cobertura no verificada.")
        if attrs.get("generation"):
            header += (f"<details class='source-line'><summary>Identificar el recibo</summary>"
                       f"<p>Identificador del corte · <code>{attrs['generation']}</code></p>"
                       + (f"<p>Versión del worker · <code>{attrs['source-sha']}</code></p>" if attrs.get("source-sha") else "")
                       + "</details>")
    if problem:
        header += notice(problem)

    if reset:
        header += notice("Cambió el corte, la cobertura o la selección, o falta identificar el corte anterior. "
                         "Se volvió a la primera página para no mezclar resultados. "
                         "La publicación anterior no está fijada a esta consulta.")
    choices = (("", "Todas las familias"), *((key, FAMILY_NAMES[key]) for key in FAMILIES))
    links = "".join(f"<a class='button' href='{e(execution_url(path, key))}'"
                    + (" aria-current='page'" if family == key else "") + f">{e(label)}</a>" for key, label in choices)
    header += f"<nav class='pager' aria-label='Resultados por familia'>{links}</nav>"
    if family in FAMILIES:
        ref = path + "?" + urlencode(dict(family_view="fuentes", family=family))
        header += f"<p><a href='{e(ref)}'>Consultar fuentes de {e(FAMILY_NAMES[family])}</a></p>"
    if family == "FCI":
        header += ("<p>El valor de cuotaparte corresponde a una fecha de valuación. "
                   "En el detalle podés consultar esa fecha, la fuente y cuándo Porota conoció el valor.</p>")
    options = "".join(f"<option value='{key}'" + (" selected" if key == state else "") + f">{label}</option>"
                      for key, label in (("", "Todos los estados"), *STATES.items()))
    header += (f"<form method='get' action='{e(path)}'><input type='hidden' name='family_view' value='motores'>"
               f"<input type='hidden' name='family' value='{e(family)}'><label for='family-query'>Buscar instrumento</label> "
               f"<input id='family-query' type='search' name='q' value='{e(query)}' maxlength='80'> "
               f"<label for='family-state'>Estado de la simulación</label> <select id='family-state' name='state'>{options}</select> "
               "<button class='button' type='submit'>Filtrar resultados</button></form></section>")
    if not payload:
        return header
    page = Page(CUTS[scope], [_row(r, p.now) for r in rows[offset:offset + 10]],
                len(rows), "AVAILABLE", offset, payload["as_of"],
                empty_message="Sin casos publicados para esta selección.")
    counts = payload.get("counts") or {}
    totals = [counts.get(key) for key in FAMILIES if not family or key == family] if isinstance(counts, dict) else []
    if totals and all(isinstance(item, dict) and item.keys() <= STATES.keys()
                      and all(type(v) is int and v >= 0 for v in item.values()) for item in totals):
        count = sum(sum(item.values()) for item in totals)
        names = {"CLOSED": "cerradas", "OPEN": "abiertas", "HOLD": "en espera", "EVALUATED": "evaluadas sin movimiento"}
        summary = " · ".join(f"{number(sum(item.get(key, 0) for item in totals), 0)} {label}" for key, label in names.items())
        header += f"<p class='source-line'>Estados de todos los casos al corte · {summary}.</p>"
        if count > len(retained):
            header += notice(f"El worker evaluó {number(count, 0)} casos en estas familias "
                             f"y publicó el detalle de {number(len(retained), 0)}. "
                             "Cobertura parcial. Un filtro vacío no descarta casos fuera del corte legible.")
    return header + table(page, "Casos de los motores SHADOW", COLUMNS, _details, path=path,
                          filters={**p.filters, "family_snapshot": snapshot},
                          table_id="family-cases", identity=False, evidence=False)
