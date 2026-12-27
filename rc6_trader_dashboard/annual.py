"""Present exact annual series and distinguish provider references from comparable prices."""
import json
from urllib.parse import urlencode

from bs_instrument_contracts import CASH_CURRENCIES
from cp_history_ingest_policy_hf6 import LEGACY_HISTORY_FAMILIES, OPERATIONAL_HISTORY_FAMILIES
from cu_history_store_v2_hf6 import IDENTITY, SOURCE_REPORTED
from .components import e, fields, notice, sanitized
from .history import BASES, HistoryReadError, INPUT_LIMITS, SERIES_KEY, bars, source
from .projection import TZ, age
from .view_common import render_table


def _unknown(value):
    value = value.strip().upper() if isinstance(value, str) else ""
    return (value in {"", "N/A", "N/D", "NULL", "NONE", "UNVERIFIED", "SIN_DATO", "UNREPORTED", "DESCONOCIDO"}
            or value.startswith(("UNKNOWN", "NO_VERIFICADO")))


def series_label(field, value):
    """Render the meaning without changing the primary key or cursor."""
    if _unknown(value):
        label = {"symbol": "ticker", "instrument_type": "familia", "market": "mercado",
                 "currency": "moneda", "settlement": "plazo", "price_basis": "base de precio",
                 "adjustment_basis": "ajuste"}[field]
        return label + " sin acreditar"
    return value


def series_labels(key):
    return tuple(series_label(field, value) for field, value in zip(SERIES_KEY, key))


def _limits(key):
    labels = ("ticker", "familia", "mercado", "moneda", "plazo")
    missing = [label for label, value in zip(labels, key) if _unknown(value)]
    if key[1] not in OPERATIONAL_HISTORY_FAMILIES | LEGACY_HISTORY_FAMILIES and "familia" not in missing:
        missing.append("familia admitida por el contrato histórico")
    if key[3] not in CASH_CURRENCIES and "moneda" not in missing:
        missing.append("moneda contractual")
    basis, adjustment = key[-2:]
    if basis == SOURCE_REPORTED:
        missing.append("base de precio publicada sólo como referencia del proveedor")
    elif basis not in {"RAW", "SPLIT", "DIVIDEND", "TOTAL_RETURN"}:
        missing.append("base de precio comparable")
    if _unknown(adjustment) or (basis == "RAW" and adjustment != "RAW_NO_ADJUSTMENT"):
        missing.append("ajuste acreditado")
    return missing


def series_reference(row):
    """Use the observed series key for the link, including its monetary basis."""
    key = tuple(row.get(name) for name in SERIES_KEY)
    if not all(isinstance(value, str) and value.strip() for value in key):
        return None
    identity = json.dumps(key[:len(IDENTITY)], ensure_ascii=False, separators=(",", ":"))
    params = {"identity": identity, **dict(zip(BASES, key[-2:]))}
    return "/analitica/anual?" + urlencode(params), key, _limits(key)


def _selector(p, destination, tab):
    page = p.history()
    links = []
    for row in page.rows:
        reference = series_reference(row)
        if reference is None:
            row.update(series_kind="Referencia sin clave completa",
                       series_limit="La fuente conserva el registro con elementos de identidad o bases pendientes.")
            continue
        href, key, limits = reference
        kind = "Referencia del proveedor" if limits else "Serie con identidad y bases acreditadas"
        row["series_kind"] = kind
        row["series_limit"] = ", ".join(limits) if limits else "Identidad y bases presentes en la fuente."
        label = " / ".join(series_labels(key)) + " · " + kind
        links.append(f"<a class='button' href='{e(href)}'>{e(label)}</a>")
    selector_status = ""
    if not links:
        if page.reason:
            selector_status = notice("Lectura del selector · " + page.reason)
        elif not page.rows:
            selector_status = notice("ANNUAL_NO_CANONICAL_SERIES · La fuente " + page.source + " no publicó series.")
        else:
            selector_status = notice("ANNUAL_NO_SELECTABLE_CANONICAL_SERIES · " + page.source
                                     + " · faltan la identidad completa o las bases en los registros.")
    return selector_status + "".join(links) + render_table(
        p, destination, tab, page, "Seleccionar serie anual",
        fields("symbol|Ticker;currency|Moneda;family|Familia;series_kind|Alcance;series_last_session|Última rueda;freshness|Frescura|status"),
        fields("market|Mercado;settlement|Liquidación;price_basis|Base;adjustment_basis|Ajuste;series_limit|Condición de la serie;last_ingest_at|Ingestión|time"),
        identity=False, evidence=False,
        note="Cada enlace conserva la identidad, la moneda, el plazo y las dos bases publicadas.")


def render(p, destination, tab):
    heading = "<h2>Análisis anual por instrumento</h2>"
    scope = notice("Histórico canónico de sólo lectura. Hasta 520 barras por clave exacta, sin autoridad de entrada.")
    if not p.filters.get("identity"):
        return heading + scope + _selector(p, destination, tab)
    try:
        for name in ("identity", *BASES):
            if len(p.filters.get(name, "")) > INPUT_LIMITS[name]:
                raise ValueError
        ident = json.loads(p.filters["identity"])
        if not isinstance(ident, list) or len(ident) != len(IDENTITY):
            raise ValueError
        key = (*ident, *(p.filters.get(name) for name in BASES))
        if not all(isinstance(value, str) and value.strip() for value in key):
            raise ValueError
    except (ValueError, TypeError, RecursionError):
        return heading + scope + notice("ANNUAL_FULL_IDENTITY_AND_BASES_REQUIRED")
    local = p.now.astimezone(TZ)
    try:
        with source(p) as store:
            if store is None:
                return heading + scope + notice("ANNUAL_SOURCE_UNAVAILABLE · Falta la tabla history_canonical_v2.")
            rows = bars(store, key, local.date().isoformat())
    except HistoryReadError as exc:
        return heading + scope + notice("Lectura de barras · " + str(exc))
    if not rows:
        return heading + scope + notice("ANNUAL_NO_CANONICAL_BARS · La clave exacta no contiene barras hasta la fecha consultada.")

    limits = _limits(key)
    if any(_unknown(row["source"]) for row in rows):
        limits.append("procedencia de las barras")
    if key[-2] == "RAW" and any(row["adjusted"] != 0 for row in rows):
        limits.append("consistencia entre la base RAW y el ajuste guardado")
    clocks_valid = all(age(row[k], p.now) is not None for row in rows for k in ("observed_at", "version_known_at"))
    if not clocks_valid:
        limits.append("ANNUAL_PUBLICATION_CLOCK_UNVERIFIED · reloj de observación o de publicación inválido")
    if limits:
        sources = ", ".join(sorted({str(sanitized(row["source"])) for row in rows if row["source"]}))
        coverage = "1 barra consultada" if len(rows) == 1 else f"{len(rows)} barras consultadas"
        labels = series_labels(key)
        return (heading + scope + "<section class='panel'><h2>Serie histórica de referencia</h2>"
                + notice("ANNUAL_REFERENCE_ONLY · Falta acreditar " + ", ".join(limits) + ".")
                + "<p>" + e(" / ".join(labels[:5])) + "</p><p>" + e(" · ".join(labels[-2:]))
                + "</p><details><summary>Clave original de la fuente</summary><p>"
                + e(" / ".join(str(sanitized(v)) for v in key)) + "</p></details><p>"
                + "Esta referencia no permite comparar retornos en una misma moneda y base."
                + "</p><p>" + e(f"{coverage} · desde {rows[-1]['date']} hasta {rows[0]['date']}")
                + "</p><p>" + e("Fuente " + (sources or "sin identificar")) + "</p></section>")

    from rc6_annual_instrument_analysis import _render_report
    for row in rows:
        row["source"] = sanitized(row["source"])
    report = _render_report((key[1], key[0], key[2], key[4]), list(reversed(rows)), local.year)
    return heading + scope + notice("Moneda " + key[3] + " · " + key[-2] + " / " + key[-1]
                                   + " · Última rueda " + rows[0]["date"]) + report
