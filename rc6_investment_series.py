"""Observed investment horizons. Read-only, no extrapolation or order authority.

The end date is the last comparable close, never the request timestamp. Each
window starts at the previous eligible source session on or before the same
calendar day N months earlier. A data break stops the trailing series there.
"""
from calendar import monthrange
from datetime import date, timedelta
from functools import lru_cache
import json
import math

from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
from ak_byma_t1_source_clock import estado_negociacion_fuente_byma, estado_negociacion_historica_byma
from co_market_sessions_hf6 import TZ, byma_eod_publication_floor
from cu_history_store_v2_hf6 import IDENTITY, instant
from rc6_trader_dashboard import history
from rc6_trader_dashboard.annual import _limits, _unknown
from rc6_trader_dashboard.history import BASES, SERIES_KEY, TABLE, HistoryReadError
from rc6_trader_dashboard.projection import ROW_LIMIT

MONTHS = (1, 3, 12)
NAV_BASES = ("NAV", "CUOTAPARTE_IOL")
FIELDS = ("date", "close", "source", "adjusted", "observed_at", "version_known_at", "provider_at")
REQUIRED = set(SERIES_KEY) | set(FIELDS) | {"metadata_json"}
FILTERS = dict(zip(("q", "family", "market", "currency", "settlement"), IDENTITY))
DAY = timedelta(days=1)


def _empty(key, state="SIN_DATOS", reason="Faltan cierres para esa identidad y base."):
    return {**dict(zip(SERIES_KEY, key)), "ticker": key[0], "state": state, "reason": reason,
            "source": None, "observed_at": None, "as_of": None, "from_date": None,
            "observations": 0, "expected_sessions": None, "coverage_pct": None,
            **{f"{metric}_{m}m_pct": None for m in MONTHS for metric in ("return", "drawdown")},
            "drawdown_pct": None, "return_observed_pct": None,
            "entry_authority": False}


def _months_ago(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def _session(day, terms):
    market, family, settlement = terms
    if family == "FCI" and market == "BCBA":
        return es_dia_habil_operativo(day) if day.year in ANIOS_AUDITADOS else None
    if market != "BYMA":
        return None
    state = estado_negociacion_historica_byma(day, market=market, family=family, settlement=settlement)
    if state == "UNVERIFIED" and day.year in ANIOS_AUDITADOS:
        state = estado_negociacion_fuente_byma(day, market=market, family=family, settlement=settlement)
    if state in {"REGULAR", "LIMITED_T1_SOURCE_ONLY"}:
        return True
    return False if state == "CLOSED" else None


@lru_cache(maxsize=128)
def _calendar(terms, day, months):
    """Newest first. An unaudited day ends coverage instead of counting as a holiday."""
    target = _months_ago(day, months)
    days = []
    while True:
        status = _session(day, terms)
        if status is None:
            return tuple(days), False
        if status:
            days.append(day)
            if day <= target:
                return tuple(days), True
        day -= DAY


def _check_bar(row, key, day, now):
    observed = instant(row["observed_at"])
    known = instant(row["version_known_at"])
    if (max(observed, known) > now or min(observed, known) < byma_eod_publication_floor(day)
            or (row.get("provider_at") and instant(row["provider_at"]) > observed)):
        return "reloj de publicación inválido"
    if _unknown(row["source"]):
        return "fuente sin identificar"
    if row["adjusted"] != int(key[-2] not in {"RAW", "NAV"}):
        return "ajuste inconsistente con la base"
    metadata = json.loads(row["metadata_json"])
    if not isinstance(metadata, dict) or metadata.get("currency", key[3]) != key[3]:
        return "moneda o metadatos inconsistentes"
    if key[-2] in {"RAW", "DIVIDEND"} and (
            any(metadata.get(k) for k in ("split", "reverse_split", "stock_split", "split_date",
                                           "corporate_action", "corporate_actions", "cedear_ratio_change"))
            or any(metadata.get(k) not in (None, 1, "1", "1.0") for k in ("split_factor", "split_ratio"))):
        return "posible split o cambio de unidad sin ajustar"
    return ""


def _drawdown(prices, first):
    """Largest peak-to-subsequent-trough fall, limited to the given window."""
    peak = 0
    drawdown = 0
    for day, value in reversed(prices.items()):
        if day >= first:
            peak = max(peak, value)
            drawdown = min(drawdown, value / peak - 1)
    return round(100 * drawdown, 8)


def _cutoff(now):
    local = now.astimezone(TZ)
    return local.date() - DAY if local < byma_eod_publication_floor(local) else local.date()


def _measure(key, bars, now):
    row = _empty(key)
    if bars is None:
        return {**row, "state": "NO_VERIFICADO", "source": "IOL_REST",
                "reason": "Conflicto o procedencia inválida en la serie de cuotapartes IOL."}
    if not bars:
        return row
    last = bars[0]
    row.update(as_of=last["date"], observed_at=last["observed_at"], source=last["source"])
    native = key[-2:] == NAV_BASES and key[1:3] == ("FCI", "BCBA") and last.get("reference")
    limits = [] if native else _limits(key)
    if any(str(value).upper() in {"UNREPORTED", "DESCONOCIDO"} for value in key):
        limits.append("identidad y bases verificadas")
    if key[-2] != "RAW" and key[-1] == "RAW_NO_ADJUSTMENT":
        limits.append("ajuste compatible con la base")
    if native:
        row["reference"] = last["reference"]
    if limits:
        return {**row, "state": "SOLO_REFERENCIA", "reason": "Falta acreditar " + ", ".join(limits) + "."}
    terms = (key[2], key[1], key[4])
    try:
        end = date.fromisoformat(last["date"])
        sessions, audited = _calendar(terms, end, 12)
    except (ValueError, OverflowError, TypeError):
        return {**row, "state": "NO_VERIFICADO", "reason": "Fecha de cierre inválida."}
    if not sessions or sessions[0] != end:
        return {**row, "state": "NO_VERIFICADO", "reason": "Rueda o calendario sin acreditar para esta identidad."}
    prices, issues = {}, []
    for day, bar in zip(sessions, bars):
        if day.isoformat() != bar["date"]:
            issues.append(f"Hueco o fecha fuera del calendario en {day.isoformat()}.")
            break
        try:
            problem = _check_bar(bar, key, day, now)
        except (ValueError, TypeError, OverflowError, RecursionError):
            problem = "reloj o metadatos inválidos"
        if not problem and bar["source"] != last["source"]:
            problem = "cambio de fuente"
        try:
            price = float(bar["close"])
            if not math.isfinite(price) or price <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            problem, price = "precio inválido", None
        if not problem and prices:
            newer = next(reversed(prices.values()))
            # Symmetric 3:2 or larger discontinuity is a review flag, never proof
            # of a corporate action. Do not manufacture an adjustment factor.
            if max(price, newer) / min(price, newer) >= 1.5:
                problem = "discontinuidad de precio, revisar split o cambio de unidad"
        if problem:
            issues.append(f"{day.isoformat()} · {problem}.")
            break
        prices[day] = price

    if not prices:
        return {**row, "state": "NO_VERIFICADO", "reason": " ".join(issues)}
    row.update(observations=len(prices), from_date=min(prices).isoformat())
    if audited:
        row.update(expected_sessions=len(sessions), coverage_pct=round(100 * len(prices) / len(sessions), 2))
    else:
        issues.append("Calendario sin verificar para parte del año móvil.")
    if len(prices) > 1:
        row["drawdown_pct"] = _drawdown(prices, min(prices))
        row["return_observed_pct"] = round(100 * (prices[end] / prices[min(prices)] - 1), 8)
    missing = []
    for months in MONTHS:
        target = _months_ago(end, months)
        first = next((d for d in sessions if d <= target), None)
        if first not in prices:
            missing.append(str(months))
            continue
        result = (prices[end] / prices[first] - 1) * 100
        row[f"return_{months}m_pct"] = round(result, 8)
        row[f"drawdown_{months}m_pct"] = _drawdown(prices, first)
        row[f"from_{months}m"] = first.isoformat()
    if missing:
        issues.append("Falta serie continua para " + ", ".join(missing) + (" mes." if missing == ["1"] else " meses."))
    row["state"] = "COBERTURA_PARCIAL" if issues else "HISTORICO_OBSERVADO"
    latest, _ = _calendar(terms, _cutoff(now), 0)
    if not latest or latest[0] != end:
        row["state"] = "HISTORICO_DESACTUALIZADO"
        issues.insert(0, "Última rueda esperada " + (latest[0].isoformat() if latest else "sin verificar") + ".")
    if key[-2] == "RAW":
        issues.append("Precio bruto sin ajuste por dividendos o splits.")
    elif key[-2:] == NAV_BASES:
        issues.append("Cuotaparte IOL. El plazo corresponde al rescate.")
    row["reason"] = " ".join(issues) or "Variación observada de la serie en su moneda y base."
    return row


def _bars(store, key, day):
    # First five columns and date are the leading canonical primary key.
    # Even 12 leap-year calendar months have fewer than 370 weekday sessions.
    rows = history._select(store, f"SELECT {','.join(FIELDS)}, substr(metadata_json,1,8193) metadata_json "
                           f"FROM {TABLE} WHERE {history._equal(SERIES_KEY)} "
                           "AND date<=? ORDER BY date DESC LIMIT 370", (*key, day.isoformat()))
    return [dict(row) for row in rows]


def _filter_keys(store, filters, anchor, reverse, deadline):
    if not filters:
        return history._window(store, anchor, reverse, 0, deadline)
    # Exact indexed prefix on either installed index. No wildcard, OFFSET,
    # or aggregate over the full history. Bases remain part of the cursor.
    columns = IDENTITY if "symbol" in filters or "instrument_type" not in filters else (*IDENTITY[1:], "symbol")
    op = "<" if reverse else ">"
    prefix, basis = anchor[:5], anchor[5:]
    keys = []
    while len(keys) <= ROW_LIMIT:
        history._check_time(deadline)
        if not basis:
            where, params = history._equal(filters), tuple(filters.values())
            if prefix:
                where += " AND " + history._seek(columns, op)
                params += tuple(prefix[IDENTITY.index(k)] for k in columns)
            match = history._select(store, f"SELECT {','.join(IDENTITY)} FROM {TABLE} "
                                    f"WHERE {where} ORDER BY {history._ordered(columns, reverse)} LIMIT 1", params)
            if not match:
                break
            prefix = tuple(match[0])
        where = history._equal(IDENTITY) + (" AND " + history._seek(BASES, op) if basis else "")
        pairs = history._select(store, f"SELECT DISTINCT {','.join(BASES)} FROM {TABLE} WHERE {where} "
                                f"ORDER BY {history._ordered(BASES, reverse)} LIMIT ?",
                                (*prefix, *basis, ROW_LIMIT + 1 - len(keys)))
        for pair in pairs:
            key = (*prefix, *pair)
            if not history._parts(key, len(SERIES_KEY)):
                raise HistoryReadError("HISTORY_SERIES_KEY_INVALID · Identidad o bases incompletas.")
            keys.append(key)
        basis = ()
    return keys


def _funds(p, filters):
    """Read exact IOL channel terms and signed-off archive plus causal daily NAVs."""
    from rc6_fund_nav_history import (ARCHIVE_KNOWN_AT, exact_nav_conflict_receipt, frozen_histories, frozen_native_assets,
                                     observed_history, observed_iol_redemption_terms, same_day_nav_conflict,
                                     same_fund_description)
    from rc6_fund_paper_runtime import _reference

    try:
        reference = _reference(p.store)[0]
        current = reference.get("fci_nav_histories", {})
        reads = reference.get("fci_nav_reads", {})
        if not isinstance(current, dict) or not isinstance(reads, dict):
            raise ValueError
    except ValueError as exc:
        if str(exc) != "FCI_NATIVE_REFERENCE_MISSING":
            raise HistoryReadError("FCI_HISTORY_UNVERIFIED · No se pudo verificar el archivo IOL.") from None
        current, reads = {}, {}
    archived, assets = {}, {}
    if instant(ARCHIVE_KNOWN_AT) <= p.now:
        archived, assets = frozen_histories(), frozen_native_assets()
    output = {}
    for symbol in set(archived) | set(current):
        if "symbol" in filters and filters["symbol"] != symbol:
            continue
        live, asset = current.get(symbol, {}), assets.get(symbol, {})
        currency = live.get("currency") if symbol in current and isinstance(live, dict) else asset.get("currency")
        if currency not in {"ARS", "USD"}:
            continue
        term = observed_iol_redemption_terms(symbol, currency, p.now)
        if not term:
            continue
        key = (symbol, "FCI", "BCBA", currency, f"RESCATE T+{term['business_days']}", *NAV_BASES)
        if not _matches(key, filters):
            continue
        marks = {}
        try:
            if asset.get("currency") == currency and (symbol not in current or
                    same_fund_description(asset["description"], live.get("broker_description"))):
                marks.update(archived[symbol])
            read = reads.get(symbol)
            if ((isinstance(read, dict) and exact_nav_conflict_receipt(
                    read, symbol, currency, read.get("requested_valuation_date"), p.now))
                    or (same_day_nav_conflict(read, symbol, currency, p.now)
                        and (symbol not in current or instant(read["attempted_at"]) >= instant(live["last_read_at"])))):
                output[key] = None
                continue
            if symbol in current:
                valid = observed_history(live, symbol, currency, p.now)
                for day in live["marks"]:
                    if day not in valid:
                        marks.pop(day, None)
                marks.update(valid)
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            # A broken receipt for this fund cannot erase other funds or revive
            # an older archived value as if today's observation had succeeded.
            output[key] = None
            continue
        output[key] = [{"date": day, "close": mark["nav"], "observed_at": mark["known_at"],
                        "version_known_at": mark["known_at"], "source": "IOL_REST", "reference": mark["reference"],
                        "provider_at": mark.get("provider_bar_at"), "adjusted": 0, "metadata_json": "{}"}
                       for day, mark in sorted(marks.items(), reverse=True)]
    return output


def _matches(key, filters):
    return all(key[IDENTITY.index(name)] == value for name, value in filters.items())


def _fund_rows(p, filters):
    try:
        return _funds(p, filters)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        raise HistoryReadError("FCI_HISTORY_UNVERIFIED · No se pudieron verificar las cuotapartes IOL.") from None


def investment_series(p, identity, *, price_basis=None, adjustment_basis=None):
    """One exact 5-part identity. Omit both bases only for an unambiguous series."""
    if not history._parts(identity, len(IDENTITY)):
        return _empty((None,) * len(SERIES_KEY), "IDENTIDAD_INCOMPLETA", "Falta la identidad completa.")
    identity = tuple(identity)
    bases = (price_basis, adjustment_basis)
    key = (*identity, *bases)
    if bases != (None, None) and not history._parts(bases, len(BASES)):
        return _empty(key, "BASE_INCOMPLETA", "Se necesitan ambas bases de precio y ajuste.")
    if identity[1] == "FCI" and (bases == NAV_BASES or bases == (None, None)):
        nav = _fund_rows(p, dict(zip(IDENTITY, identity)))
        if nav:
            return _measure((*identity, *NAV_BASES), next(iter(nav.values())), p.now)
    with history.source(p) as store:
        if store is None:
            return _empty(key, "SIN_FUENTE", "Falta la tabla de cierres canónicos.")
        with history._bounded(store, REQUIRED):
            if bases == (None, None):
                pairs = history._select(store, f"SELECT DISTINCT {','.join(BASES)} FROM {TABLE} "
                                        f"WHERE {history._equal(IDENTITY)} LIMIT 2", identity)
                if not pairs:
                    return _empty(key)
                if len(pairs) != 1:
                    return _empty(key, "BASE_AMBIGUA", "Hay varias series. Seleccioná precio y ajuste.")
                key = (*identity, *pairs[0])
            bars = _bars(store, key, _cutoff(p.now))
    return _measure(key, bars, p.now)


def investment_page(p, cursor=""):
    """Return rows, next cursor and previous cursor. Pass p.filters['history_cursor']."""
    direction, anchor = history.parse_cursor(cursor)
    reverse = direction == "before"
    filters = {column: p.filters[param].strip().upper() for param, column in FILTERS.items()
               if p.filters.get(param, "").strip()}
    if any(len(value) > 80 for value in filters.values()):
        raise HistoryReadError("HISTORY_FILTER_INVALID · Filtro demasiado largo.")
    if anchor and not _matches(anchor, filters):
        raise HistoryReadError("HISTORY_CURSOR_INVALID · Volvé al inicio del selector con esos filtros.")
    if filters.get("instrument_type") == "FCI":
        data = _fund_rows(p, filters)
        keys = [k for k in sorted(data, reverse=reverse) if not anchor or (k < anchor if reverse else k > anchor)]
    else:
        with history.source(p) as store:
            if store is None:
                raise HistoryReadError("HISTORY_SOURCE_UNAVAILABLE · Falta la tabla de cierres canónicos.")
            with history._bounded(store, REQUIRED) as deadline:
                keys = _filter_keys(store, filters, anchor, reverse, deadline)
                data = {key: _bars(store, key, _cutoff(p.now)) for key in keys[:ROW_LIMIT]}
    more = len(keys) > ROW_LIMIT
    keys = keys[:ROW_LIMIT]
    if reverse:
        keys.reverse()
    rows = [_measure(key, data[key], p.now) for key in keys]
    following = history._encode("after", keys[-1]) if keys and (bool(anchor) if reverse else more) else ""
    previous = history._encode("before", keys[0]) if keys and (more if reverse else bool(anchor)) else ""
    return rows, following, previous
