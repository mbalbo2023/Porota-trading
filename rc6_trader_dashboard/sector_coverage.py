"""Read-only inventory and EOD scopes. Neither is an admission decision."""
from collections import defaultdict
from concurrent.futures import Future, TimeoutError
from datetime import timedelta
from os import getenv
import sqlite3
from threading import Lock, Thread
from time import monotonic

from bs_instrument_contracts import aware_datetime
from cg_paper_workspace import checked_path
from .components import clock, e, fields, metric, notice, number, sanitized, table
from .projection import Page

PATH = "/universo/coverage"
VIEWS = {"": "Resumen y capacidad", "sectores": "Sectores por familia",
         "claves": "Claves de mercado", "diarias": "Series diarias por familia"}
ROUTES = {"SCANNER_AND_DAILY": "Escáner y serie diaria", "SCANNER_ONLY": "Solo escáner",
          "DAILY_ONLY": "Solo serie diaria", "AMBIGUOUS": "Serie diaria ambigua",
          "FUND_NAV": "Valor de cuotaparte", "CAUCION_RATE_AND_TERM": "Tasa y plazo de caución",
          "A3_CONTRACT_CLOSE": "Cierre de contrato A3", "ALIAS_REFERENCE": "Alias de referencia",
          "UNVERIFIED_IDENTITY": "Identidad sin acreditar", "OUTSIDE_REFERENCE_STATUS": "Fuera de referencia",
          "NATIVE_OHLCV": "Serie nativa"}
ENTRY = {"HOLD": "Bloqueada", "OUT_OF_SCOPE": "Fuera de alcance",
         "REQUIRES_LIVE_GATES": "Requiere controles en rueda"}
LABELS = {
    "SECTOR_UNMAPPED_BINDING": "Sector sin acreditar",
    "SECTOR_EVIDENCE_MISSING": "Fuente sectorial revisada",
    "SECTOR_PRIMARY_ID_OR_REVIEWED_PRODUCT": "ISIN, código de Caja o identidad acreditada del emisor o producto",
    "SECTOR_IDENTITY_INCOMPLETE": "Identidad completa del contrato",
    "SECTOR_IDENTITY_CONFLICT": "Resolución del conflicto sectorial",
    "SECTOR_UNDERLYING_MISSING": "Identidad del subyacente",
    "SECTOR_UNDERLYING_UNVERIFIED": "Sector acreditado del subyacente",
    "PENDING_LIVE_EVALUATION": "Evaluación en rueda pendiente",
    "CURRENT_IOL_IDENTITY_AND_BOOK": "Identidad y libro IOL vigentes",
    "OPTION_TRADE_AND_UNDERLYING_BOOK": "Negocio de la opción y libro del subyacente",
    "OPTION_UNDERLYING_T1_NO_ENTRY_AUTHORITY": "Subyacente a 24 horas sin admisión PAPER",
    "OPTION_PARENT_UNVERIFIED": "Subyacente sin identificar de forma unívoca",
    "IMMEDIATE_UNDERLYING_CONTRACT": "Contrato del subyacente en contado inmediato",
    "FI_MODEL_NATIVE_QUOTE_ONLY": "Solo cotización de deuda en dólares",
    "FLOWS_AND_COSTS_IN_CONTRACT_CURRENCY": "Flujos y costos en la moneda del contrato",
    "ISSUER_TERMS": "Cronograma y términos conciliados con el emisor",
    "NOMINAL_CONTRACT": "Contrato nominal acreditado",
    "CANONICAL_REFERENCE_ALIAS": "Misma referencia con nombre normalizado",
    "SEE_PRIMARY_KEY": "Ver la clave principal",
    "ISSUER_TERMS_AND_CURRENT_BOOK": "Términos del emisor y libro vigente",
    "DAILY_REFERENCE_ONLY": "Solo referencia diaria",
    "SCANNER_ELIGIBILITY": "Aptitud para el escáner",
    "EOD_AMBIGUOUS_IDENTITY": "Serie diaria ambigua",
    "UNIQUE_FAMILY_AND_CURRENCY": "Familia y moneda inequívocas",
    "IOL_STREAM_AMBIGUOUS_IDENTITY": "Suscripción intradiaria ambigua",
    "IOL_MARKET_IDENTITY_UNSUPPORTED": "Identidad intradiaria incompatible",
    "UNIQUE_STREAM_IDENTITY": "Identidad única por símbolo, mercado y plazo",
    "NAV_AND_FUND_RULES": "Valor de cuotaparte y reglas del fondo",
    "A3_BOOK_AND_CLOCK": "Libro A3 con hora acreditada",
    "REPO_BOOK_AND_TERM": "Libro y plazo de caución",
    "EXACT_PRIMARY_IDENTITY": "Identidad primaria exacta",
}
DAILY_COUNTS = ("series", "observed", "unqueried", "held", "deferred")
_READ_ERRORS = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
                AttributeError, OverflowError, RuntimeError)
_TTL = 120
_RESPONSE_BUDGET = 2
_LOCK = Lock()
_job = None


def _fingerprint(path):
    # WAL heartbeats change mtime continuously. Use file identity, release and
    # bounded snapshot age. A different database must never reuse this index.
    info = path.stat()
    return path, info.st_dev, info.st_ino, getenv("POROTA_BUILD_SHA"), getenv("POROTA_CANDIDATE_TREE_SHA")


def _build_index(key, now):
    from rc6_sector_coverage import COUNTS, snapshot
    report = snapshot(key[0], now)
    rows = report["rows"]
    if (not isinstance(rows, list) or len(rows) > 100_000 or report.get("paper_entry_authority") is not False or
            not timedelta(0) <= now - aware_datetime(report["observed_at"]) < timedelta(seconds=_TTL)):
        raise ValueError("INVENTORY_SCOPE_UNVERIFIED")
    for counts in [report["totals"], *report["by_family"].values()]:
        if (any(type(counts[k]) is not int or counts[k] < 0 for k in COUNTS)
                or counts["mapped"] + counts["unmapped"] != counts["scanner"]):
            raise ValueError("SECTOR_COUNTS_UNVERIFIED")
    if any(sum(f[k] for f in report["by_family"].values()) != report["totals"][k] for k in COUNTS):
        raise ValueError("FAMILY_TOTALS_UNVERIFIED")
    # Each key is stored once. Filtering and paging reuse lists of references.
    symbols, families = defaultdict(list), defaultdict(list)
    for row in rows:
        symbols[(row.get("symbol") or "").upper()].append(row)
        families[row["family"]].append(row)
    if key != _fingerprint(key[0]):
        raise ValueError("INVENTORY_DATABASE_CHANGED")
    return report, dict(symbols), dict(families)


def _load(result, key, now):
    try:
        result.set_result(_build_index(key, now))
    except Exception as exc:
        result.set_exception(exc)


def _inventory(p):
    """A single bounded in-flight read or cached index, never a request queue."""
    global _job
    key = _fingerprint(checked_path(p.store.path))
    with _LOCK:
        if _job:
            previous, started, instant, future = _job
            expired = (monotonic() - started >= _TTL or
                       not timedelta(0) <= p.now - instant < timedelta(seconds=_TTL))
            if previous != key or expired:
                if not future.done():
                    raise TimeoutError
                _job = None
        if not _job:
            result = Future()
            Thread(target=_load, args=(result, key, p.now), name="coverage-read", daemon=True).start()
            _job = key, monotonic(), p.now, result
        result = _job[-1]
    # A large, cold catalog can take several seconds. Keep the authenticated
    # dashboard responsive while the worker finishes its own read transaction.
    return result.result(timeout=_RESPONSE_BUDGET)


def _breakdown(counts):
    return " · ".join(f"{sanitized(code)} {number(n, 0)}" for code, n in sorted(counts.items())
                      if type(n) is int and n > 0)


def _group(title, counts):
    text = _breakdown(counts)
    if not text:
        return ""
    return f"<details><summary>{e(title)}</summary><p class='source-line'>{e(text)}</p></details>"


def _paging(p, channel, title, rows, columns, extras, source, at, filters=None):
    page = Page(source, rows[p.offset:p.offset+10], len(rows), "AVAILABLE", p.offset, at)
    return table(page, title, fields(columns), fields(extras), path=PATH,
                 filters={"channel": channel, **(filters or {})}, identity=False, evidence=False)


def _keys(p, report, symbols, families):
    ticker = p.filters.pop("q", "").strip().upper()
    family = p.filters.pop("family", "").strip().upper()
    choices = {f for f in report["by_family"] if f}
    if family:
        choices.add(family)
    options = "".join(f"<option value='{e(f)}'{' selected' if f == family else ''}>{e(f or 'Todas')}</option>"
                      for f in ("", *sorted(choices)))
    controls = (f"<form class='filters' method='get' action='{PATH}' aria-label='Buscar claves de mercado'>"
                "<input type='hidden' name='channel' value='claves'>"
                f"<label>Ticker exacto<input name='q' maxlength='80' value='{e(ticker)}'></label>"
                f"<label>Familia<select name='family'>{options}</select></label>"
                f"<button class='button primary' type='submit'>Buscar claves</button>"
                f"<a class='button' href='{PATH}?channel=claves'>Limpiar búsqueda</a></form>")
    if ticker:
        selected = symbols.get(ticker, [])
        if family:
            selected = [r for r in selected if r["family"] == family]
    else:
        selected = families.get(family, []) if family else report["rows"]
    rows = []
    for item in selected[p.offset:p.offset+10]:
        access = ROUTES.get(item["data_route"], "Ruta sin acreditar")
        if item["data_route"] == "AMBIGUOUS" and item["scanner"]:
            access = "Escáner · serie diaria ambigua"
        key = " · ".join(str(item.get(k) or "Sin dato") for k in ("symbol", "market", "currency", "settlement"))
        rows.append({**item, "access": access, "key_label": key,
                     "admission": ENTRY.get(item["entry"], "Admisión sin acreditar"),
                     "why": LABELS.get(item["reason"], ROUTES.get(item["reason"], item["reason"])),
                     "needed": LABELS.get(item["missing"], item["missing"]),
                     "sector_name": item.get("sector") or "Sin sector acreditado"})
    page = Page("Catálogo estructural IOL", rows, len(selected), "AVAILABLE", p.offset, report["observed_at"],
                empty_message="No hay claves para esta búsqueda.")
    return controls + table(
        page, "Acceso y admisión por clave de mercado",
        fields("key_label|Ticker, mercado, moneda y plazo;access|Ruta de datos;admission|Entrada PAPER;family|Familia;"
               "why|Primer motivo excluyente;needed|Evidencia faltante"),
        fields("symbol|Ticker;market|Mercado;currency|Moneda;settlement|Plazo;sector_name|Sector;resolution|Origen del sector;"
               "data_route|Código de acceso;entry|Estado estructural;reason|Código del motivo;missing|Código de evidencia"),
        path=PATH, filters={"channel": "claves", "q": ticker, "family": family}, identity=False, evidence=False)


def _structural(p, view):
    try:
        report, symbols, families = _inventory(p)
    except TimeoutError:
        return notice("El inventario se está calculando en segundo plano. Usá Actualizar datos en unos segundos.")
    except _READ_ERRORS:
        return notice("No se pudo verificar el inventario de claves ni la cobertura sectorial de este corte.")
    counts = report["totals"]
    content = (f"<section class='panel' id='sector-coverage'><h2>Universo de claves de mercado</h2>"
               f"<p class='source-line'>Catálogo del {e(clock(report['observed_at'], include_year=True))}. "
               "Cada clave distingue ticker, familia, mercado, moneda y plazo. Las rutas describen acceso potencial. "
               "Las series diarias ambiguas quedan bloqueadas. El escáner verifica por separado la suscripción "
               "intradiaria por símbolo, mercado y plazo. "
               "La cotización y la admisión PAPER exigen evidencia en rueda.</p><div class='metric-grid'>"
               + metric("Claves de mercado", len(report["rows"]),
                        f"{number(counts['physical'], 0)} filas en el catálogo físico", kind="count")
               + metric("Sector acreditado", f"{number(counts['mapped'], 0)} / {number(counts['scanner'], 0)}",
                        f"{number(counts['unmapped'], 0)} sin sector en el escáner")
               + metric("Solo diarias", counts["daily_only"], "Sin acceso por escáner", kind="count")
               + metric("Bloqueo estructural", counts["scanner_hold"],
                        f"{number(counts['requires_live'], 0)} requieren evaluación en rueda", kind="count")
               + metric("Otras rutas", counts["other"], "Incluye identidades pendientes", kind="count")
               + metric("Ambigüedad diaria", counts["ambiguous"],
                        f"Incluye {number(counts['scanner_ambiguous'], 0)} claves del escáner", kind="count")
               + "</div>" + _group("Rutas de las filas físicas del catálogo", report.get("routes", {}))
               + _group("Motivos de identidad", report.get("identity_counts", {}))
               + _group("Evidencia sectorial faltante", report.get("sector_gaps", {}))
               + _group("Primer impedimento estructural del escáner", report.get("structural_holds", {}))
               + "</section>")
    if view == "sectores":
        rows = [dict(counts, family=f) for f, counts in sorted(report["by_family"].items(), key=lambda pair: pair[0] or "")]
        content += _paging(p, view, "Cobertura sectorial por familia", rows,
                           "family|Familia;scanner|Escáner|count;mapped|Con sector|count;unmapped|Sin sector|count;"
                           "daily_only|Solo diarias|count;ambiguous|Ambigüedad diaria|count",
                           "physical|Filas físicas|count;other|Otras rutas|count;"
                           "scanner_ambiguous|Claves del escáner con serie diaria ambigua|count;scanner_hold|Bloqueo estructural|count;"
                           "requires_live|Requieren evaluación en rueda|count",
                           "Catálogo estructural IOL", report["observed_at"])
    elif view == "claves":
        content += _keys(p, report, symbols, families)
    return content


def _daily_families(extension):
    if extension.get("state") != "OBSERVED":
        return None
    rows = []
    for name, counts in sorted(extension["by_family"].items()):
        market, family = name.split("|", 1)
        if (any(type(counts[k]) is not int or counts[k] < 0 for k in DAILY_COUNTS)
                or sum(counts[k] for k in DAILY_COUNTS[1:]) != counts["series"]):
            return None
        rows.append({**counts, "market": market, "family": family, "session": extension["sessions"][market],
                     "pending": counts["series"] - counts["observed"],
                     "causes": _breakdown(counts.get("reason_counts", {})) or "Sin causas registradas"})
    if any(sum(row[k] for row in rows) != extension[k] for k in DAILY_COUNTS):
        return None
    return rows


def _ratio(title, ok, total, scope):
    if type(ok) is not int or type(total) is not int or not 0 <= ok <= total:
        raise ValueError("DAILY_COUNTS_UNVERIFIED")
    label = f"{number(ok, 0)} / {number(total, 0)}" if total else "Sin series"
    return metric(title, label, f"{scope} · {number(total - ok, 0)} pendientes")


def _daily(p, view):
    from rc6_iol_daily_eod import read_receipt
    try:
        receipt = read_receipt(p.store.path, p.now)
        extension = receipt.get("catalog_extension", {})
        cards = (_ratio("Obligatorias", receipt["verified_native_series"], receipt["required_native_series"],
                        "Operadas o gestionadas en BYMA") +
                 _ratio("Referencias del lote", receipt["reference_verified_native_series"],
                        receipt["reference_required_native_series"], "Fijas y rotación actual"))
        try:
            rows = _daily_families(extension)
        except _READ_ERRORS:
            rows = None
        if rows is not None:
            cards += _ratio("Universo diario adicional", extension["observed"], extension["series"],
                            "Series de la rotación acumulada")
        content = (f"<section id='daily-coverage' class='panel'><h2>Velas diarias IOL · rueda {e(receipt['session'])}</h2>"
                   f"<p class='source-line'>Recibo al {e(clock(receipt['known_at'], include_year=True))}. "
                   "Cada serie agrupa un símbolo y un mercado de origen. La rotación del lote también figura "
                   "en el universo adicional. Los tres denominadores se leen por separado.</p>"
                   f"<div class='metric-grid'>{cards}</div>"
                   + _group("Causas en las obligatorias", receipt.get("reason_counts", {}))
                   + _group("Causas en las referencias del lote", receipt.get("reference_reason_counts", {})))
        if rows is None:
            return content + notice("El recibo no acredita la extensión del catálogo por familia.") + "</section>"
        content += ("<p>" + e(f"Sin consultar {number(extension['unqueried'], 0)} · "
                              f"Diferidas {number(extension['deferred'], 0)} · "
                              f"En espera {number(extension['held'], 0)} · "
                              f"Series ambiguas excluidas {number(extension.get('ambiguous_series'), 0)}") + "</p>"
                    + _group("Causas de espera en el universo diario", extension.get("reason_counts", {}))
                    + _group("Causas de ambigüedad", extension.get("ambiguity_counts", {}))
                    + _group("Límites de lectura", extension.get("rate_cause_counts", {})))
        stop = receipt.get("batch_diagnostic") or {}
        if stop.get("stop_reason"):
            content += notice(f"Último lote · {sanitized(stop['stop_reason'])} · "
                              f"Próximo turno {sanitized(stop.get('next_turn') or 'sin informar')}")
        prior = receipt.get("catalog_rollover")
        if prior:
            content += notice(f"Quedaron {number(prior['pending'], 0)} series pendientes en el cambio de rueda anterior.")
        content += "</section>"
        if view == "diarias":
            content += _paging(p, view, "Faltantes diarios por mercado y familia", rows,
                               "family|Familia;market|Mercado;pending|Pendientes|count;observed|Observadas|count;"
                               "series|Series|count;unqueried|Sin consultar|count",
                               "session|Rueda del mercado;held|En espera|count;deferred|Diferidas|count;"
                               "causes|Causas;http_status_counts|Estados HTTP;rate_cause_counts|Límites de lectura;"
                               "retry_due|Reintentos habilitados|count;retry_wait|En espera de reintento|count;"
                               "next_retry_at|Próximo reintento|time", "Recibo diario IOL", receipt["known_at"])
        return content
    except _READ_ERRORS:
        return notice("Falta un recibo diario IOL verificable para acreditar obligatorias, referencias y universo.")


def coverage_panel(p):
    view = p.filters.get("channel")
    if view in VIEWS:
        p.filters.pop("channel")
    else:
        view = ""
    links = "".join(f"<a class='button' href='{PATH}{'?channel=' + key if key else ''}'"
                    + (" aria-current='page'" if view == key else "") + f">{label}</a>"
                    for key, label in VIEWS.items())
    content = f"<nav class='header-actions' aria-label='Alcance de cobertura'>{links}</nav>"
    if view != "diarias":
        content += _structural(p, view)
    if view in ("", "diarias"):
        content += _daily(p, view)
    return content, bool(view)
