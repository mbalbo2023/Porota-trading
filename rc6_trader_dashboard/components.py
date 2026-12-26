"""Small pure renderers. All untrusted strings are escaped."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from datetime import datetime
import hashlib
from html import escape
import json
from urllib.parse import urlencode
import re

from .projection import UNKNOWN, TZ


def e(value):
    return escape(str(value), quote=True)


def lookup(row, key):
    value = row
    for part in key.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def sanitized(value, depth=0):
    if depth > 8:
        return "DETAIL_DEPTH_LIMIT"
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if re.search(r"(?i)(token|secret|password|passwd|cookie|authorization|api.?key|account.?id|account.?number|cbu|cuit)", str(k)) else sanitized(v, depth + 1) for k, v in list(value.items())[:128]}
    if isinstance(value, (list, tuple)):
        return [sanitized(v, depth + 1) for v in value[:100]]
    if isinstance(value, str) and re.search(r"(?i)(?:^|[\W_])(authorization|bearer|token|api[_-]?key|secret|password|passwd|cookie|account[_-]?(?:id|number)|cbu|cuit)(?=$|[\W_])", value):
        return "[REDACTED] sensitive detail"
    return value


def number(value, decimals=2):
    if value is None or isinstance(value, bool):
        return UNKNOWN
    try:
        result = Decimal(str(value))
        if not result.is_finite():
            return UNKNOWN
        return f"{result:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    except (InvalidOperation, ValueError):
        return UNKNOWN


def clock(value, *, include_year=False):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return UNKNOWN
        date_format = "%d/%m/%Y" if include_year else "%d/%m"
        return stamp.astimezone(TZ).strftime(date_format + " %H:%M:%S ART")
    except (TypeError, ValueError, OverflowError):
        # Provider boundary clocks (observed year1) may parse successfully but
        # underflow when historical ART offsets are applied. Display unknown;
        # never wrap, fabricate a date, or crash the complete source page.
        return UNKNOWN


def clock_text(value, *, missing="Falta el reloj con zona horaria del recibo"):
    formatted = clock(value)
    return missing if formatted == UNKNOWN else formatted


def unverified(reason, *, value=UNKNOWN, status=False, inline=False):
    """Display the evidence gap. Keep machine status in data attributes."""
    message = operator_text(str(sanitized(reason)))[:320]
    if message == "[REDACTED] sensitive detail":
        message = "El recibo contiene un motivo sensible. Consultá la evidencia sanitizada."
    css = "unverified-value" + (" badge badge-unknown" if status else "")
    if inline:
        css += " inline-reason"
    return (f"<span class='{css}' data-status='{e(value) if unknown_value(value) else UNKNOWN}'>"
            f"<span class='unverified-reason'>{e(message)}</span></span>")


def unknown_value(value):
    return isinstance(value, str) and (value.strip().upper().replace(" ", "_") in {UNKNOWN, "NO_VERIFICADA"}
                                       or value.startswith(UNKNOWN + "_"))


def badge(value, *, reason=None):
    text = UNKNOWN if value is None or value == "" else str(value)
    if unknown_value(text):
        if reason is None and text == "NO_VERIFICADO_AWAITING_RECONCILIATION":
            reason = "La generación SHADOW espera una reconciliación comprometida."
        return unverified(reason or "El productor del estado no publicó un resultado para este corte.",
                          value=text, status=True)
    key = text.upper()
    labels = {"CATALOG_ELIGIBLE": "Apta en catálogo", "CATALOG_BLOCKED": "Sin aptitud de catálogo",
              "CATALOG_PENDING": "Evaluación pendiente", "CATALOG_AMBIGUOUS": "Identidad ambigua",
              "SHADOW_RECOMMENDATION": "Medición SHADOW", "PAPER_OPERATIONAL_CAPACITY": "Capacidad de observación PAPER",
              "PAPER_OPERATIONAL_SELECTION": "Selección operativa PAPER", "BUY_CANDIDATE": "Señal BUY · sin resultado final",
              "OBSERVATION_ONLY": "Observación de señal", "OBSERVATION_PAIR_UNVERIFIED": "Observación sin par confirmado",
              "ECONOMICS_UNAVAILABLE": "Cálculo no disponible",
              "FI_LIQUIDITY_EXPERIMENT_ONLY": "Prueba de liquidez PAPER",
              "OPENED_SIMULATED": "Apertura PAPER", "OBSERVING_IOL": "Observando IOL",
              "WAITING_WINDOW": "En espera de ventana", "WAITING_MARKET": "En espera de rueda",
              "PAPER_SELECTION_DATASET_UNVERIFIED": "Base PAPER sin acreditar",
              "SHADOW_PARKED_NOT_DUE": "SHADOW en espera · trabajo no debido", "PARKED_NOT_DUE": "En espera · no corresponde"}
    if key == "HOT":
        tone, icon = "hot", "◆"
    elif key in {"WARM", "AMARILLO"}:
        tone, icon = "warm", "◇"
    elif key == "DISCOVERY":
        tone, icon = "discovery", "⌕"
    elif key in {"PASS", "PASS · BINDING", "HEALTHY", "FRESH", "RUNNING", "OK", "VERDE", "CATALOG_ELIGIBLE", "GO"}:
        tone, icon = "pass", "✓"
    elif key in {"FAIL", "FAIL · BINDING", "BLOCKED", "STALE", "ERROR", "HARD_STOP", "SOFT_STOP", "SERVICE_FAILED", "ROJO",
                 "CATALOG_BLOCKED", "CATALOG_AMBIGUOUS"}:
        tone, icon = "blocked", "!"
    else:
        tone, icon = "unknown", "·"
    return f"<span class='badge badge-{tone}' data-status='{e(key)}'><span aria-hidden='true'>{icon}</span> {e(labels.get(key, operator_text(text)))}</span>"


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"


def fields(spec):
    return tuple(Field(*item.split("|")) for item in spec.split(";") if item)


RESULT_KEYS = {"net_pnl", "gross_pnl", "unrealized_pnl", "realized_pnl", "daily_pnl",
               "expectancy", "avg_win", "avg_loss"}
PAGE_REASONS = {
                "NO_TRADING_SESSION": "No hay rueda operativa auditada hoy. El worker SHADOW está en espera; no se renovaron datos ni aprendizaje.",
                "POSTCLOSE_NOT_DUE": "Aún no corresponde el trabajo postcierre de SHADOW. Sin renovación de datos ni aprendizaje.",
                "DAILY_BATCH_COMPLETE": "El lote diario se cerró; el worker espera sin renovar datos históricos ni iniciar otra corrida.",
                "SHADOW_PARKED_RECEIPT_UNVERIFIED": "No se acredita un recibo de espera SHADOW reciente del release instalado.",
                "PAPER_SELECTION_NOT_PUBLISHED": "El selector operativo PAPER todavía no publicó un recibo.",
                "PAPER_SELECTION_RELEASE_MISMATCH": "El recibo PAPER corresponde a otro SHA o árbol.",
                "PAPER_SELECTION_DATASET_MISMATCH": "El recibo PAPER corresponde a otra base de datos.",
                "PAPER_SELECTION_DATASET_UNVERIFIED": "No se acredita la identidad de la base PAPER consultada.",
                "PAPER_SELECTION_ATTEMPT_FAILED": "Falló el intento actual del selector PAPER.",
                "PAPER_SELECTION_STALE": "El recibo PAPER venció; no se lo usa como selección vigente.",
                "PAPER_SELECTION_PHASE_NOT_OPEN": "La rueda PAPER no está abierta para prioridad operativa.",
                "PAPER_SELECTION_NOT_APPLICABLE": "No aplica este selector PAPER al proveedor.",
                "PAPER_SELECTION_PLAN_UNAVAILABLE": "El recibo PAPER no acredita un plan operativo.",
                "PAPER_SELECTION_SAFETY_UNVERIFIED": "El recibo no acredita las restricciones PAPER/0 y sólo observación.",
                "PAPER_SELECTION_UNVERIFIED": "No se acredita el recibo del selector operativo PAPER.",
                "PAPER_POSITION_SOURCE_UNVERIFIED": "El ledger no acredita el origen PRODUCTION_PAPER de sus posiciones.",
                "SHADOW_CUT_NOT_FRESH": "El corte SHADOW está vencido. Revisá el worker y su hora de publicación.",
                "LIVE_SELECTION_NOT_PUBLISHED": "El selector de rueda aún no publicó una selección.",
                "LIVE_SELECTION_RELEASE_MISMATCH": "El SHA o el árbol de la selección difiere del release instalado.",
                "LIVE_SELECTION_STALE": "La selección de rueda superó su vigencia de 120 s.",
                "LIVE_SELECTION_ATTEMPT_FAILED": "Falló el último intento del selector. Workers conserva el motivo y su reloj.",
                "LIVE_SELECTION_DIGEST_MISMATCH": "La huella de la selección no coincide con su contenido.",
                "LIVE_SELECTION_SAFETY_UNVERIFIED": "La selección carece de evidencia de solo lectura y PAPER/0.",
                "LIVE_SELECTION_FUTURE_CLOCK": "La selección contiene un reloj posterior al corte.",
                "LIVE_SELECTION_PLAN_UNAVAILABLE": "El selector no dispone de un plan de observación válido.",
                "LIVE_SELECTION_PHASE_NOT_OPEN": "La selección pertenece a otro tramo de la rueda.",
                "LIVE_FAMILY_ROUTING_NOT_PUBLISHED": "El formato del corte no publicó la evaluación de familias.",
                "COMMITTED_GENERATION_NOT_PUBLISHED": "El worker SHADOW aún no publicó una generación comprometida.",
                "COMMITTED_GENERATION_REJECTED": "La lectura rechazó la generación SHADOW por integridad o publicación incompleta.",
                "DATASET_NOT_PUBLISHED": "La fuente no publicó el conjunto de datos requerido.",
                "DATASET_SCHEMA_OR_READ_ERROR": "El esquema o la lectura de la fuente impidieron consultar los registros.",
                "CATALOG_READ_ERROR": "Falló la lectura del catálogo para resolver la identidad exacta.",
                "DATABASE_READ_UNAVAILABLE": "No se pudo abrir SQLite en modo de solo lectura.",
                "EVIDENCE_NOT_PUBLISHED": "El publicador no dejó un recibo en la ruta esperada.",
                "EVIDENCE_INVALID": "El recibo contiene JSON o un esquema inválido.",
                "EVIDENCE_READ_FAILED": "La lectura del archivo de recibo falló.",
                "CONTRACT_EVIDENCE_UNAVAILABLE": "SQLite no expone las tablas o columnas de evidencia contractual.",
                "CONTRACT_EVIDENCE_READ_ERROR": "Falló la lectura del snapshot contractual de esta variante.",
                "CONTRACT_EVIDENCE_DIGEST_MISMATCH": "El hash del snapshot no coincide con el contrato de esta variante.",
                "EXACT_CONTRACT_NOT_PUBLISHED": "No hay un snapshot contractual publicado para esta combinación de ticker, familia, mercado, moneda y plazo.",
                "EXACT_QUOTE_NOT_PUBLISHED": "market_snapshots no registra un libro para esta combinación de ticker, familia, mercado, moneda y plazo.",
                "EXACT_QUOTE_IDENTITY_UNAVAILABLE": "market_snapshots no expone las columnas requeridas para consultar la identidad exacta.",
                "EVIDENCE_SIZE_LIMIT": "El recibo supera el límite de lectura.",
                "EVIDENCE_NOT_REGULAR": "La ruta de evidencia no apunta a un archivo regular."}
EMBEDDED_UNKNOWN = re.compile(r"(?<![^\W_])NO[_\s-]+VERIFICAD[OA](?![^\W_])", re.IGNORECASE)
DISPLAY_REASONS = {
    "ENTRY_PROFILE_NOT_EVALUATED:": "Perfil sin evaluar · ",
    "NOT_EVALUATED": "Sin evaluar",
    "PENDING_QUANTITY": "Pendiente de verificar la cantidad",
    "EXIT_READER_UNAVAILABLE": "Lector de salidas no disponible",
    "SIGNAL_EVENT_SPAN_INSUFFICIENT": "La ventana de negocios fue insuficiente",
    "DEPTH_NO_VERIFICADO": "El libro no acredita profundidad utilizable",
    "MONEDA_NO_VERIFICADA": "El registro del importe no acredita moneda",
    "NO_VERIFICADO_AWAITING_RECONCILIATION": "El worker SHADOW aún no comprometió la reconciliación",
    "NO_VERIFICADO_OOS": "Falta publicar la evaluación fuera de muestra",
}


def operator_text(text):
    """Translate evidence codes at the display boundary, keeping their qualifiers."""
    text = str(text)
    for code, description in DISPLAY_REASONS.items():
        text = text.replace(code, description)
    return EMBEDDED_UNKNOWN.sub("SIN_RECIBO_PUBLICADO", text)


def result_html(value, rendered):
    """Color only a verified signed financial result, retaining its visible sign."""
    try:
        amount = Decimal(str(value))
        if not amount.is_finite():
            return rendered
    except (InvalidOperation, ValueError, TypeError):
        return rendered
    tone = "positive" if amount > 0 else "negative" if amount < 0 else "neutral"
    label = {"positive": "Resultado positivo", "negative": "Resultado negativo",
             "neutral": "Resultado neutro"}[tone]
    return (f"<span class='result-{tone}'><span class='sr-only'>{label}: </span>"
            f"{rendered}</span>")


def field_reason(row, field, value):
    reason_key = field.key + "_reason"
    reason = row.get(reason_key) or lookup(row, reason_key)
    if not reason and field.key in {"state", "status", "freshness", "reason", "readiness"}:
        reason = row.get("reason") or row.get("blocked_reason")
    if isinstance(reason, str) and reason.strip() and not unknown_value(reason):
        return PAGE_REASONS.get(reason, reason)
    if field.kind == "status" and isinstance(value, str) and value in DISPLAY_REASONS:
        return DISPLAY_REASONS[value]
    source = row.get("_dataset") or row.get("source")
    scope = f" ({source})" if isinstance(source, str) and not unknown_value(source) else ""
    missing = value is None or value == "" or unknown_value(value)
    if row.get("_read_reason") in {"DATASET_NOT_PUBLISHED", "DATASET_SCHEMA_OR_READ_ERROR", "DATABASE_READ_UNAVAILABLE"}:
        return f"{field.label} · {PAGE_REASONS[row['_read_reason']]}{scope}"
    if field.kind in {"time", "datetime"}:
        return (f"Falta el reloj de {field.label}{scope}." if missing else
                f"El reloj de {field.label}{scope} aporta una fecha con zona horaria inválida o ausente.")
    if field.kind in {"money", "exact_cash", "exact_number", "count", "number", "percent", "score"}:
        return (f"Falta el valor numérico de {field.label}{scope}." if missing else
                f"El valor de {field.label}{scope} no es un número finito válido.")
    if field.key == "entry_authority":
        return f"Falta el recibo de admisión PAPER de esta variante{scope}."
    if field.key == "reason":
        return f"El productor no publicó el motivo para esta fila{scope}."
    return f"El productor de esta fila{scope} no publicó {field.label}."


def _complete_detail(text):
    # Preserve complete clocks and receipts. Beyond the response budget
    # never display a fragment that could be mistaken for an intact field.
    if len(text) > 32768:
        return unverified(f"Detalle de {len(text)} caracteres. Excede el límite de lectura de 32.768.")
    if len(text) <= 4096:
        return e(text)
    return ("<details><summary>Ver evidencia extensa completa</summary>"
            "<pre style='white-space:pre-wrap;overflow-wrap:anywhere'>" + e(text) + "</pre></details>")


def value_html(row, field):
    value = lookup(row, field.key)
    if field.key == "close_analysis" and isinstance(value, dict):
        amounts = {"costos totales", "mejor bid observado", "margen al mejor bid antes del costo de venta",
                   "mejor neto SHADOW del lote hasta la intención", "neto SHADOW al retroceso",
                   "diferencia del retroceso frente al neto realizado", "neto SHADOW al primer libro posterior",
                   "diferencia del primer libro posterior frente al neto realizado", "neto de salida inmediata",
                   "neto medio modelado al continuar", "riesgo de salto descontado", "ventaja de continuar tras estrés",
                   "neto modelado al continuar", "neto bajo estrés"}
        items = []
        for key, raw in sanitized(value).items():
            if key in amounts:
                shown = e(number(raw, 4)) + " " + e(row.get("currency") or "moneda sin acreditar")
            elif key.startswith("libro del "):
                shown = e(clock_text(raw))
            else:
                shown = e(raw)
            items.append(f"<li>{e(key)} · {shown}</li>")
        return "<ul>" + "".join(items) + "</ul>"
    if field.key in {"trigger", "expected_economics", "trajectory_coverage"} and isinstance(value, dict) and value:
        specs = {"trigger": ("cause|Motivo;evaluated_at|Evaluación|datetime;book_at|Libro|datetime;"
                             "received_at|Recepción|datetime;threshold_price|Umbral|exact_cash;"
                             "bid|Precio comprador|exact_cash;bid_size|Cantidad compradora|exact_number;market_source|Fuente del libro disparador"),
                 "expected_economics": ("passed|Superó el filtro económico;reason_code|Motivo;"
                                        "net_reward_risk|Relación ganancia y pérdida netas|exact_number;"
                                        "net_reward_per_unit|Ganancia neta objetivo por unidad|exact_cash;"
                                        "net_loss_per_unit|Pérdida neta al stop por unidad|exact_cash;"
                                        "entry_cost|Gasto de entrada modelado|exact_cash;"
                                        "stop_exit_cost|Gasto de salida al stop|exact_cash;"
                                        "target_exit_cost|Gasto de salida al objetivo|exact_cash")}
        if field.key in specs:
            cols = [col for col in fields(specs[field.key]) if col.key in value]
            if cols:
                return definition_list({**value, "currency":row.get("currency")}, cols)
        else:
            # Coverage is an internal projection. Keep elapsed seconds and
            # received timestamps distinct, including zero observations.
            parts = []
            for name, raw in sanitized(value).items():
                if isinstance(raw, dict):
                    body = " · ".join(f"{e(k)} {e(v)}" for k,v in raw.items()) or "Ninguno"
                elif isinstance(raw, list):
                    body = " · ".join(e(v) for v in raw) or "Sin fuentes válidas"
                elif name in {"primer libro", "último libro"}:
                    body = e(clock_text(raw))
                else:
                    body = e(raw) if raw is not None else "No aplica con menos de dos libros"
                parts.append(f"<li>{e(name)} · {body}</li>")
            return "<ul>" + "".join(parts) + "</ul>"
    if field.kind == "daily_risk_evaluations":
        if not value:
            return unverified(row["reason"])
        columns = fields("currency|Moneda;state|Estado al evaluar|status;as_of|Evaluación|datetime;"
                         "age_seconds|Edad de la evaluación (s)|number;freshness|Vigencia de la evaluación|status")
        return "<ul>" + "".join(f"<li>{definition_list(evaluation, columns)}</li>" for evaluation in value) + "</ul>"
    if field.kind in {"exact_cash", "exact_number"}:
        from .projection import decimal_amount
        amount = decimal_amount(value)
        if amount is None or abs(amount.adjusted()) > 80 or len(amount.as_tuple().digits) > 80:
            return unverified(field_reason(row, field, value))
        raw = format(amount, "f")
        digits = -amount.as_tuple().exponent
        if field.kind == "exact_number":
            return f"<data value='{e(raw)}'>{number(amount, max(0, digits))}</data>"
        from bs_instrument_contracts import CASH_CURRENCIES
        if row.get("currency") not in CASH_CURRENCIES:
            return unverified("El recibo no identifica la moneda de este importe.")
        rendered = (f"<data value='{e(raw)}'>{number(amount, max(2, digits))}</data> "
                    f"<span class='currency'>{e(row['currency'])}</span>")
        return result_html(amount, rendered) if field.key == "net_pnl" else rendered
    if field.kind == "paper_exit_fills":
        if not isinstance(value, list) or not value:
            return unverified(field_reason(row, field, value))
        fill_fields = fields("tipo|Aplicación de la venta;asiento|Asiento del ledger;hora|Hora de ejecución|datetime;"
                             "cantidad|Cantidad ejecutada|exact_number;precio|Precio de ejecución|exact_cash;"
                             "costo|Costo de la venta|exact_cash;reloj del libro|Hora del libro|datetime;"
                             "bid de ejecución|Bid del libro|exact_cash")
        return "<ol>" + "".join(
            f"<li>{definition_list({**fill, 'currency': row.get('currency')}, fill_fields)}</li>" for fill in value
        ) + "</ol>"
    if field.kind == "lines" and isinstance(value, list):
        return "<ul>" + "".join(f"<li>{e(operator_text(sanitized(item)))}</li>" for item in value) + "</ul>"
    if field.kind == "variant_results" and isinstance(value, list):
        descriptions = {"NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY": "Sin recibo local de la variante en la ventana",
                        "LOCAL_TRADE_OUTSIDE_120S": "Negocio fuera de 120 segundos",
                        "LOCAL_TRADE_ARCHIVE_MISSING": "No se publicó el archivo local de negocios",
                        "LOCAL_RECEIPT_HASH_MISMATCH": "El hash local no identifica el negocio",
                        "LOCAL_TRADE_IDENTITY_UNSUPPORTED": "Familia, mercado o clave no válidos para el carril",
                        "LOCAL_TRADE_CLOCK_ORDER": "El reloj del negocio no concilia con el de captura",
                        "LOCAL_TRADE_ARRIVED_AFTER_120S": "El negocio ya estaba vencido al recibirse",
                        "LOCAL_TRADE_OUTSIDE_SESSION": "Negocio fuera de la sesión BYMA",
                        "LOCAL_TRADE_FACT_INVALID": "Identidad, precio o reloj ausente o inválido",
                        "IOL_INTERVAL_VOLUME_UNVERIFIED": "Falta un intervalo con volumen acreditado",
                        "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE": "Identidad fuera del catálogo elegible",
                        "EVALUATED": "Evaluada"}
        if not value:
            return "Ninguna identidad en el alcance de este intento."
        results = []
        from rc6_iol_trade_stream import MAX_TRADES
        descriptions.update(IOL_SCALPING_CAPACITY_DEFERRED="Postergada por capacidad medida del ciclo",
                            IOL_SCALPING_BASELINE_DEFERRED="Postergada por cupo base del ciclo")
        for item in value[:MAX_TRADES]:
            if not isinstance(item, dict) or not isinstance(item.get("identity"), (list, tuple)):
                continue
            identity = " · ".join(e(part) for part in item["identity"])
            code = item.get("result")
            trade_clock = clock_text(item.get("local_trade_at"), missing="sin negocio local acreditado")
            labels = (("raw_intervals", "intervalos de negocio"), ("closed_minutes", "minutos cerrados con dato"),
                      ("span_s", "tramo observado (s)"), ("max_gap_s", "mayor separación (s)"),
                      ("volume_in_minutes", "nominales en intervalos internos"),
                      ("crossing_minutes", "minutos con cruce de límite"), ("rest_book_age_s", "edad del libro REST (s)"))
            info = "".join(f" · {label} {e(item[k])}" for k, label in labels if item.get(k) is not None)
            results.append(f"<li>{identity} · {e(descriptions.get(code, code))} · {e(trade_clock)}{info}</li>")
        return "<ul>" + "".join(results) + "</ul>"
    if field.kind == "iol_sections" and isinstance(value, dict):
        if not value:
            return "El archivo no publicó secciones de referencia."
        parts = []
        def reported_clock(raw, missing):
            shown = clock(raw, include_year=True)
            return e(missing) if shown == UNKNOWN else f"<time datetime='{e(raw)}'>{e(shown)}</time>"
        for key, section in value.items():
            observed = reported_clock(section.get("as_of"), "sin observación válida publicada")
            attempted = reported_clock(section.get("last_attempt_at"), "sin reloj de intento")
            state = section.get("state") or "Sin clasificación"
            raw = section.get("raw_source_state")
            source = f" · origen {e(raw)}" if raw and raw != state else ""
            parts.append(f"<li><b>{e(key)}</b> · {e(state)}{source}"
                         f" · {e(section.get('transport') or 'transporte no publicado')} · sólo referencia"
                         f" · intento {attempted} · última observación {observed}"
                         " · la sección no publica un reloj nativo de libro</li>")
        return "<ul>" + "".join(parts) + "</ul>"
    if field.kind == "status":
        return badge(value, reason=field_reason(row, field, value))
    if field.kind == "exit_admission" and isinstance(value, dict):
        if value.get("reader_state") == "VERIFYING":
            value = {**value, "reader_state": "Verificando posiciones abiertas"}
        return definition_list(value, fields("evaluated_at|Hora de evaluación|time;reader_state|Estado del lector;reader_heartbeat_at|Último latido|time;max_silence_seconds|Máximo sin latido (s)|count;reason|Motivo"))
    if field.kind == "exit_assessment" and isinstance(value, dict):
        columns = fields("evaluated_at|Hora de evaluación|datetime;time_rules|Reglas de tiempo vencidas;"
                         "price_state|Cruce observado;detail|Motivo de la evaluación")
        if value.get("book_at"):
            columns += fields("book_at|Reloj del libro|datetime;received_at|Recepción del libro|datetime;"
                              "bid|Bid observado|money;bid_size|Profundidad observada|number;"
                              "market_source|Fuente del libro;book_to_receipt_ms|Libro a recepción (ms)|number;"
                              "receipt_to_exit_ms|Recepción a evaluación (ms)|number")
            if value.get("threshold_price") is not None:
                columns += fields("threshold_price|Umbral de precio observado|money")
        shadow = fields("exit_clock.first_clock|Primer reloj de salida;exit_clock.first_deadline|Primer vencimiento|datetime;"
                        "exit_clock.intent_at|Primera detección|datetime;exit_clock.intent_minus_deadline_s|Diferencia al vencimiento (s)|number;"
                        "shadow_path.marks|Marcas SHADOW|count;shadow_path.mfe|Mejor bid observado SHADOW;"
                        "shadow_path.mae|Peor bid observado SHADOW;shadow_path.first_full_lot_cross|Primer cruce con tamaño suficiente")
        columns += tuple(field for field in shadow if lookup(value, field.key) is not None)
        return definition_list(value, columns)
    if "series_limit" in row and field.key in {"currency", "settlement", "market", "price_basis", "adjustment_basis"}:
        from .annual import series_label
        label = series_label(field.key, value)
        if label != value:
            return e(label)
    if field.key == "currency" and value == "UNKNOWN":
        return unverified("Moneda sin acreditar para esta variante.")
    if field.kind == "report_download":
        if isinstance(value, str) and re.fullmatch(r"/api/reports/[1-9][0-9]{0,18}/pdf", value):
            return f"<a class='button' href='{e(value)}'>Descargar PDF</a>"
        return unverified("El registro no acredita una descarga PDF.")
    if value is None or value == "" or unknown_value(value):
        return unverified(field_reason(row, field, value))
    if field.key == "settlement" and row.get("settlement_source") == "REQUEST_CANDIDATE":
        return e(value) + " " + unverified("Plazo solicitado, pendiente de acreditar.", inline=True)
    if field.kind in {"time", "datetime"}:
        formatted = clock(value, include_year=field.kind == "datetime")
        if formatted == UNKNOWN:
            return unverified(field_reason(row, field, value))
        return f"<time datetime='{e(value)}'>{e(formatted)}</time>" if field.kind == "datetime" else e(formatted)
    if field.kind in {"money", "count", "number", "percent", "score"}:
        formatted = number(value, 0 if field.kind == "count" else 2)
        if formatted == UNKNOWN:
            return unverified(field_reason(row, field, value))
        rendered = e(formatted)
        if field.kind == "money":
            currency = row.get("currency")
            rendered += (f" <span class='currency'>{e(currency)}</span>" if currency and not unknown_value(currency) else
                         " " + unverified(field_reason(row, Field("currency", "Moneda de este importe"), currency)))
            return result_html(value, rendered) if field.key in RESULT_KEYS else rendered
        if field.kind == "percent":
            return rendered + " %"
        if field.kind == "score":
            return rendered + " <small class='muted'>NO PROBABILIDAD</small>"
        return rendered
    if isinstance(value, bool):
        return "Sí" if value else "No"
    if isinstance(value, (list, dict)):
        # Keep keys and positional nulls in technical evidence legible without
        # changing factual zero, false, the string "null" or the source payload.
        def readable(item):
            if isinstance(item, dict):
                return {k: readable(v) for k, v in item.items()}
            if isinstance(item, list):
                return [readable(v) for v in item]
            return "Sin dato publicado" if item is None else item
        text = json.dumps(readable(sanitized(value)), ensure_ascii=False, sort_keys=True, default=str)
        if EMBEDDED_UNKNOWN.search(text):
            reason = ("Los lectores o supervisores marcados no aportan un estado o reloj acreditado al corte."
                      if field.key == "workers" else f"Falta un recibo para los campos indicados en {field.label}.")
            return _complete_detail(operator_text(text)) + " " + unverified(reason)
        return _complete_detail(text)
    text = str(sanitized(value))
    if field.key == "detail" and row.get("source") == "paper_exit_reader_state":
        reasons = []
        if "baseline_cadence=NO_VERIFICADO" in text:
            reasons.append("Falta certificar la cadencia del lector de salidas.")
        if "budget_round=NO_VERIFICADO" in text:
            reasons.append("El presupuesto compartido aún no acredita este recorrido de salidas.")
        if reasons:
            return _complete_detail(operator_text(text)) + " " + unverified(" ".join(reasons))
    return _complete_detail(operator_text(text))


IDENTITY = fields("symbol|Ticker;family|Familia;market|Mercado;currency|Moneda;settlement|Settlement")
EVIDENCE = fields("source|Fuente;as_of|Reloj de la fuente|time;freshness|Freshness|status;reason|Motivo;entry_authority|Autoridad de entrada")
AGGREGATE_EVIDENCE = fields("source|Fuente;as_of|Reloj del agregado|time;scope|Granularidad;reason|Alcance")


def definition_list(row, columns):
    parts = []
    for field in columns:
        wide = " class='exit-fills-fact'" if field.kind == "paper_exit_fills" and lookup(row, field.key) else ""
        parts.append(f"<div{wide}><dt>{e(field.label)}</dt><dd>{value_html(row, field)}</dd></div>")
    return "<dl class='facts'>" + "".join(parts) + "</dl>"


def detail(row, columns, row_id, index, *, label=None):
    if label is None:
        keys = ("symbol", "worker", "component", "unit", "store", "setting", "engine",
                "strategy", "family", "currency", "label", "date_ar", "session_date", "id")
        name = next((row[key] for key in keys if row.get(key) not in (None, "", UNKNOWN)), None)
        label = f"Detalle fila {index}" + (f" · {sanitized(name)}" if name is not None else "")
    dialog_id = f"{row_id}-dialog"
    return (f"<button class='button detail-trigger' type='button' data-detail-dialog='{dialog_id}' "
            f"aria-haspopup='dialog' aria-controls='{dialog_id}'>{e(label)}</button>"
            f"<dialog id='{dialog_id}' class='row-dialog' aria-labelledby='{dialog_id}-title'>"
            f"<div class='dialog-heading'><h3 id='{dialog_id}-title'>{e(label)}</h3>"
            "<form method='dialog'><button class='button' type='submit'>Cerrar detalle</button></form></div>"
            f"<div class='dialog-body'>{definition_list(row, columns)}"
            + (f"<a class='text-link' href='/instrumentos/ficha?{e(urlencode({'identity': row['identity']}))}'>Abrir ficha de {e(row.get('symbol'))}</a>" if row.get("identity") else "")
            + "</div></dialog>")


def pager(page, path, filters, table_id):
    params = {k: v for k, v in filters.items() if v and k not in {"token", "offset", "limit", "history_cursor"}}

    def link(offset, text, cursor=""):
        query = {**params, "offset": offset}
        if cursor:
            query["history_cursor"] = cursor
        return f"<a class='button' aria-controls='{table_id}' href='{e(path)}?{e(urlencode(query))}'>{text}</a>"

    # Some indexed feeds page the source first and subsequently validate
    # the receipts. Pagination must advance by the same unit as the total.
    visible = getattr(page, "source_page_size", len(page.rows))
    range_text = f"{page.offset + 1}–{page.offset + visible}" if visible else "0"
    if page.total is not None:
        summary = f"{range_text} de {number(page.total, 0)}"
    elif hasattr(page, "next_cursor"):
        summary = f"Series {range_text} · total global sin contar"
    else:
        summary = (f"{visible} {'fila visible' if visible == 1 else 'filas visibles'} · " if visible else "")
        summary += "Total de filas sin acreditar"
    if hasattr(page, "next_cursor"):
        more = link(page.offset + visible, "Mostrar 10 más", page.next_cursor) if page.next_cursor else ""
        less = link(max(0, page.offset - 10), "Mostrar menos", page.previous_cursor) if page.previous_cursor else ""
    else:
        more = link(page.offset + 10, "Mostrar 10 más") if page.total is not None and page.offset + visible < page.total else ""
        less = link(max(0, page.offset - 10), "Mostrar menos") if page.offset else ""
    return f"<nav class='pager' aria-label='Paginación de {e(table_id)}'><span>{e(summary)}</span>{less}{more}</nav>"


CHOOSE_INSTRUMENT = "<a class='button' href='/instrumentos'>Elegir instrumento</a>"


def table(page, title, columns, extra=(), *, path="", filters=None, table_id="main-table", aggregate=False,
          identity=True, evidence=True, keep_columns=False, detail_label=None):
    column_keys = {field.key for field in columns}
    identity_fields = tuple(field for field in IDENTITY if field.key not in column_keys) if identity and not aggregate else ()
    column_classes = [
        " ".join(name for name, enabled in (
            ("secondary", not keep_columns and i > 2 and f.kind != "datetime"),
            ("readiness-column", f.key == "readiness" and f.kind == "status"),
        ) if enabled)
        for i, f in enumerate(columns)
    ]
    body = []
    for index, raw in enumerate(page.rows[:10]):
        row = {**raw, "_dataset": page.source, "_read_reason": page.reason}
        key = row.get("paper_id") or row.get("request_id") or row.get("decision_key") or row.get("identity") or json.dumps(
            {name: row[name] for name in ("symbol", "family", "market", "currency", "settlement", "strategy", "worker", "component", "setting", "id", "lifecycle_id", "unit", "store") if name in row},
            sort_keys=True, default=str)
        if key == "{}":
            key = str(index)
        # Multiple observations can share one instrument identity. A dialog
        # target must still identify this particular row within the page.
        row_id = table_id + "-" + hashlib.sha256(
            f"{key}:{page.offset + index}".encode()).hexdigest()[:12]
        cells = "".join(f"<td data-label='{e(f.label)}' class='{column_classes[i]}'>{value_html(row, f)}</td>" for i, f in enumerate(columns))
        # Family aggregates and service health rows have no instrument identity.
        # Keep their factual check/source fields without adding inapplicable keys.
        evidence_fields = (AGGREGATE_EVIDENCE if aggregate else EVIDENCE) if evidence else ()
        row_extra = extra(row) if callable(extra) else extra
        drawer_fields = tuple(dict.fromkeys((*identity_fields, *columns, *row_extra, *evidence_fields)))
        if not identity and row.get("grain") == "REFERENCE_CACHE":
            drawer_fields = tuple(f for f in drawer_fields if f.key not in {"entry_authority", "provider_clock", "conflicts", "next_check", "last_success_at"})
            drawer_fields = tuple(dict.fromkeys((*drawer_fields, *fields(
                "publication_interval|Intervalo entre publicaciones del colector (s)|number;"
                "reference_sections|Referencia por sección|iol_sections"))))
        if not identity and row.get("grain") == "IOL_MARKETDATA":
            drawer_fields = tuple(f for f in drawer_fields
                                  if f.key not in {"entry_authority", "conflicts", "next_check", "last_success_at"})
            drawer_fields += fields("book_clock|Reloj del libro del mismo recibo|datetime")
        if not identity and row.get("grain") == "SERVICE_CHECK":
            # The internal PAPER checker publishes a check and a receipt, not
            # provider/event clocks or market-data quality for an instrument.
            inapplicable = {"data_freshness", "data_quality", "provider_clock",
                            "entry_authority", "reason", "conflicts"}
            drawer_fields = tuple(f for f in drawer_fields if f.key not in inapplicable)
        label = detail_label(row, page.offset + index + 1) if detail_label is not None else None
        drawer = detail(row, drawer_fields, row_id, index + 1, label=label)
        body.append(f"<tr id='{row_id}' data-row='true'>{cells}<td data-label='Detalle'>{drawer}</td></tr>")
    selection_required = page.reason in {"SELECT_EXACT_IDENTITY_FOR_MARKET", "SELECT_EXACT_IDENTITY_FOR_CONTRACT"}
    if not body:
        if selection_required:
            message = "REQUIERE_IDENTIDAD · Elegí ticker, familia, mercado, moneda y plazo. " + CHOOSE_INSTRUMENT
        elif page.state == "AVAILABLE" and not page.reason:
            message = e(getattr(page, "empty_message", "") or "Sin registros en este scope.")
        else:
            message = unverified(PAGE_REASONS.get(page.reason,
                page.reason or "La fuente no aporta registros verificables para este alcance."), inline=True)
        body.append(f"<tr><td colspan='{len(columns) + 1}' class='empty'>{message}</td></tr>")
    heads = "".join(f"<th scope='col' class='{column_classes[i]}'>{e(f.label)}</th>" for i, f in enumerate(columns))
    source_state = badge("REQUIERE_IDENTIDAD" if selection_required else page.state,
                         reason=PAGE_REASONS.get(page.reason, page.reason or "La lectura no acredita el estado de la fuente."))
    source_label = value_html({"source": page.source}, Field("source", "Fuente de la tabla"))
    provenance = f"<div class='source-line'>Fuente: {source_label} · {source_state}"
    if page.as_of:
        provenance += " · " + value_html({"as_of": page.as_of}, Field("as_of", "Hora del corte", "time"))
    if selection_required and page.rows:
        provenance += " · " + CHOOSE_INSTRUMENT
    provenance += "</div>"
    audit = detail({"reason": page.reason or "Consulta read-only; paginación en servidor."},
                   fields("reason|Estado de lectura"), f"{table_id}-reading", 1,
                   label="Estado de lectura")
    return (f"<section class='panel data-panel' id='{table_id}-panel'><div class='panel-heading'><h2>{e(title)}</h2></div>"
            f"<table class='terminal-table' id='{table_id}'><caption class='sr-only'>{e(title)}</caption><thead><tr>{heads}<th scope='col'>Detalle</th></tr></thead><tbody>{''.join(body)}</tbody></table>"
            + (pager(page, path, filters or {}, table_id) if path else "") + provenance + audit + "</section>")


def metric(label, value, subtitle="", *, kind="text", currency=None, result=False, reason=None):
    shown = value_html({"v": value, "v_reason": reason, "currency": currency}, Field("v", label, kind))
    if result and kind == "money" and value is not None:
        shown = result_html(value, shown)
    return f"<article class='metric-card'><h2>{e(label)}</h2><div class='metric-value'>{shown}</div><p>{e(operator_text(subtitle))}</p></article>"


def instrument_search(query):
    return ("<form class='instrument-search header-actions' role='search' method='get' action='/instrumentos'>"
            "<label for='instrument-query'>Ticker o nombre del instrumento</label>"
            f"<input id='instrument-query' type='search' name='q' value='{e(query)}' maxlength='80'>"
            "<button class='button primary' type='submit'>Buscar en el catálogo</button>"
            "<a class='button' href='/instrumentos'>Ver catálogo completo</a></form>")


def notice(text, critical=False):
    return f"<div class='notice {'critical' if critical else ''}' role='note'>{e(operator_text(text))}</div>"


def funnel(counts, scope="Falta un corte comprometido para este embudo"):
    stages = ("READY", "ELIGIBLE", "TRADEABLE", "DISCOVERY", "WARM", "HOT", "SIGNAL", "ECONOMICS", "RISK", "PAPER")
    return ("<section class='panel'><h2>Embudo operativo</h2><ol class='funnel'>" +
            "".join(f"<li>{badge(stage)}<b>{value_html({'value': counts.get(stage)}, Field('value', stage, 'count'))}</b></li>" for stage in stages) +
            f"</ol><p class='muted'>{e(scope)} · Etapas independientes · HOT ≠ BUY · DISCOVERY/WARM = observación.</p></section>")


def timeline(events, title="Promociones / demociones / descartes en vivo", *, verified_empty=False):
    def event(row):
        row = {**row, "reason": row.get("reason_display") or row.get("reason")}
        when, symbol, state, reason = (value_html(row, field) for field in
            fields("as_of|Hora del evento|datetime;symbol|Ticker;state|Estado del evento|status;reason|Motivo del evento"))
        return f"<li>{when}<b>{symbol}</b>{state}<p>{reason}</p></li>"
    items = "".join(event(row) for row in events[:5])
    empty = ("<li class='muted'>Sin eventos en este scope (0).</li>" if verified_empty else
             "<li class='muted'>Falta una generación SHADOW comprometida con la secuencia de eventos.</li>")
    return f"<section class='panel'><h2>{e(title)}</h2><ol class='timeline'>{items or empty}</ol></section>"
