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
    catalog_labels = {"CATALOG_ELIGIBLE": "Apta en catálogo", "CATALOG_BLOCKED": "Sin aptitud de catálogo",
                      "CATALOG_PENDING": "Evaluación pendiente", "CATALOG_AMBIGUOUS": "Identidad ambigua"}
    if key == "HOT":
        tone, icon = "hot", "◆"
    elif key in {"WARM", "AMARILLO"}:
        tone, icon = "warm", "◇"
    elif key == "DISCOVERY":
        tone, icon = "discovery", "⌕"
    elif key in {"PASS", "HEALTHY", "FRESH", "RUNNING", "OK", "VERDE", "CATALOG_ELIGIBLE"}:
        tone, icon = "pass", "✓"
    elif key in {"FAIL", "BLOCKED", "STALE", "ERROR", "HARD_STOP", "SOFT_STOP", "SERVICE_FAILED", "ROJO",
                 "CATALOG_BLOCKED", "CATALOG_AMBIGUOUS"}:
        tone, icon = "blocked", "!"
    else:
        tone, icon = "unknown", "·"
    return f"<span class='badge badge-{tone}' data-status='{e(key)}'><span aria-hidden='true'>{icon}</span> {e(catalog_labels.get(key, operator_text(text)))}</span>"


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"


def fields(spec):
    return tuple(Field(*item.split("|")) for item in spec.split(";") if item)


RESULT_KEYS = {"net_pnl", "gross_pnl", "unrealized_pnl", "realized_pnl", "daily_pnl",
               "expectancy", "avg_win", "avg_loss"}
PAGE_REASONS = {"SHADOW_CUT_NOT_FRESH": "El corte SHADOW está vencido. Revisá el worker y su hora de publicación.",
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
    reason = lookup(row, field.key + "_reason")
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
    if field.kind in {"money", "count", "number", "percent", "score"}:
        return (f"Falta el valor numérico de {field.label}{scope}." if missing else
                f"El valor de {field.label}{scope} no es un número finito válido.")
    if field.key == "entry_authority":
        return f"Falta el recibo de admisión PAPER de esta variante{scope}."
    if field.key == "reason":
        return f"El productor no publicó el motivo para esta fila{scope}."
    return f"El productor de esta fila{scope} no publicó {field.label}."


def value_html(row, field):
    value = lookup(row, field.key)
    if field.kind == "status":
        return badge(value, reason=field_reason(row, field, value))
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
        text = json.dumps(sanitized(value), ensure_ascii=False, sort_keys=True, default=str)
        if EMBEDDED_UNKNOWN.search(text):
            reason = ("Los lectores o supervisores marcados no aportan un estado o reloj acreditado al corte."
                      if field.key == "workers" else f"Falta un recibo para los campos indicados en {field.label}.")
            return e(operator_text(text)[:4096]) + " " + unverified(reason)
        return e(text[:4096])
    text = str(sanitized(value))
    if field.key == "detail" and row.get("source") == "paper_exit_reader_state":
        reasons = []
        if "baseline_cadence=NO_VERIFICADO" in text:
            reasons.append("Falta certificar la cadencia del lector de salidas.")
        if "budget_round=NO_VERIFICADO" in text:
            reasons.append("El presupuesto compartido aún no acredita este recorrido de salidas.")
        if reasons:
            return e(operator_text(text)[:4096]) + " " + unverified(" ".join(reasons))
    return e(operator_text(text)[:4096])


IDENTITY = fields("symbol|Ticker;family|Familia;market|Mercado;currency|Moneda;settlement|Settlement")
EVIDENCE = fields("source|Fuente;as_of|Reloj de la fuente|time;freshness|Freshness|status;reason|Motivo;entry_authority|Autoridad de entrada")
AGGREGATE_EVIDENCE = fields("source|Fuente;as_of|Reloj del agregado|time;scope|Granularidad;reason|Alcance")


def definition_list(row, columns):
    return "<dl class='facts'>" + "".join(f"<div><dt>{e(f.label)}</dt><dd>{value_html(row, f)}</dd></div>" for f in columns) + "</dl>"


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
    params = {k: v for k, v in filters.items() if v and k not in {"token", "offset", "limit"}}
    def link(offset, text):
        return f"<a class='button' aria-controls='{table_id}' href='{e(path)}?{e(urlencode({**params, 'offset': offset}))}'>{text}</a>"
    visible = len(page.rows)
    if page.total is None:
        summary = (f"{visible} {'fila visible' if visible == 1 else 'filas visibles'} · " if visible else "")
        summary += "Total de filas sin acreditar"
    else:
        range_text = f"{page.offset + 1}–{page.offset + visible}" if visible else "0"
        summary = f"{range_text} de {number(page.total, 0)}"
    more = link(page.offset + 10, "Mostrar 10 más") if page.total is not None and page.offset + visible < page.total else ""
    less = link(max(0, page.offset - 10), "Mostrar menos") if page.offset else ""
    return f"<nav class='pager' aria-label='Paginación de {e(table_id)}'><span>{e(summary)}</span>{less}{more}</nav>"


def table(page, title, columns, extra=(), *, path="", filters=None, table_id="main-table", aggregate=False, identity=True, evidence=True):
    column_classes = [
        " ".join(name for name, enabled in (
            ("secondary", i > 2 and f.kind != "datetime"),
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
        drawer_fields = tuple(dict.fromkeys((*(() if aggregate or not identity else IDENTITY), *columns, *row_extra, *evidence_fields)))
        if not identity and row.get("grain") == "SERVICE_CHECK":
            # The internal PAPER checker publishes a check and a receipt, not
            # provider/event clocks or market-data quality for an instrument.
            inapplicable = {"data_freshness", "data_quality", "provider_clock",
                            "entry_authority", "reason", "conflicts"}
            drawer_fields = tuple(f for f in drawer_fields if f.key not in inapplicable)
        body.append(f"<tr id='{row_id}' data-row='true'>{cells}<td data-label='Detalle'>{detail(row, drawer_fields, row_id, index + 1)}</td></tr>")
    if not body:
        if page.reason in {"SELECT_EXACT_IDENTITY_FOR_MARKET", "SELECT_EXACT_IDENTITY_FOR_CONTRACT"}:
            message = "REQUIERE_IDENTIDAD · Seleccione ticker, familia, mercado, moneda y settlement en el buscador."
        elif page.state == "AVAILABLE" and not page.reason:
            message = "Sin registros en este scope."
        else:
            message = unverified(PAGE_REASONS.get(page.reason,
                page.reason or "La fuente no aporta registros verificables para este alcance."), inline=True)
        body.append(f"<tr><td colspan='{len(columns) + 1}' class='empty'>{message}</td></tr>")
    heads = "".join(f"<th scope='col' class='{column_classes[i]}'>{e(f.label)}</th>" for i, f in enumerate(columns))
    selection_required = page.reason in {"SELECT_EXACT_IDENTITY_FOR_MARKET", "SELECT_EXACT_IDENTITY_FOR_CONTRACT"}
    source_state = badge("REQUIERE_IDENTIDAD" if selection_required else page.state,
                         reason=PAGE_REASONS.get(page.reason, page.reason or "La lectura no acredita el estado de la fuente."))
    source_label = value_html({"source": page.source}, Field("source", "Fuente de la tabla"))
    provenance = f"<div class='source-line'>Fuente: {source_label} · {source_state}"
    if page.as_of:
        provenance += " · " + value_html({"as_of": page.as_of}, Field("as_of", "Hora del corte", "time"))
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


def filters_form(path, values, *, catalog=False, positions=False):
    entries = (("q", "Buscar ticker"), ("family", "Familia"), ("currency", "Moneda"), ("market", "Mercado"),
               ("settlement", "Settlement"), ("strategy", "Estrategia"))
    html = f"<form class='filters' method='get' action='{e(path)}' aria-label='Filtros de la mesa'>"
    for name, label in entries:
        if catalog and name == "strategy":
            continue
        html += f"<label for='filter-{name}'>{label}<input id='filter-{name}' name='{name}' value='{e(values.get(name, ''))}' maxlength='80' autocomplete='off'></label>"
    if not positions:
        states = (("", "Todas"), ("CATALOG_ELIGIBLE", "Aptas en catálogo"),
                  ("CATALOG_BLOCKED", "Sin aptitud de catálogo")) if catalog else tuple(
                      (state, state or "Todos") for state in ("", "HOT", "WARM", "DISCOVERY", "BLOCKED"))
        selected = values.get("state", "")
        if catalog:
            selected = {"RUNTIME_READY": "CATALOG_ELIGIBLE", "NO_READY": "CATALOG_BLOCKED"}.get(selected, selected)
        html += f"<label for='filter-state'>{'Aptitud de catálogo' if catalog else 'Estado'}<select id='filter-state' name='state'>"
        for state, label in states:
            html += f"<option value='{state}' {'selected' if selected == state else ''}>{label}</option>"
        html += "</select></label>"
    html += f"<button class='button primary' type='submit'>Aplicar filtros</button><a class='button' href='{e(path)}'>Limpiar filtros</a></form>"
    return html


def notice(text, critical=False):
    return f"<div class='notice {'critical' if critical else ''}' role='note'>{e(operator_text(text))}</div>"


def funnel(counts, scope="Falta un corte comprometido para este embudo"):
    stages = ("READY", "ELIGIBLE", "TRADEABLE", "DISCOVERY", "WARM", "HOT", "SIGNAL", "ECONOMICS", "RISK", "PAPER")
    return ("<section class='panel'><h2>Embudo operativo</h2><ol class='funnel'>" +
            "".join(f"<li>{badge(stage)}<b>{value_html({'value': counts.get(stage)}, Field('value', stage, 'count'))}</b></li>" for stage in stages) +
            f"</ol><p class='muted'>{e(scope)} · Etapas independientes · HOT ≠ BUY · DISCOVERY/WARM = observación.</p></section>")


def timeline(events, title="Promociones / demociones / descartes en vivo", *, verified_empty=False):
    def event(row):
        when, symbol, state, reason = (value_html(row, field) for field in
            fields("as_of|Hora del evento|time;symbol|Ticker;state|Estado del evento|status;reason|Motivo del evento"))
        return f"<li><time>{when}</time><b>{symbol}</b>{state}<p>{reason}</p></li>"
    items = "".join(event(row) for row in events[:5])
    empty = ("<li class='muted'>Sin eventos en este scope (0).</li>" if verified_empty else
             "<li class='muted'>Falta una generación SHADOW comprometida con la secuencia de eventos.</li>")
    return f"<section class='panel'><h2>{e(title)}</h2><ol class='timeline'>{items or empty}</ol></section>"
