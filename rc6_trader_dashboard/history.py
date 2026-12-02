"""Read the installed canonical history using its five-column primary-key prefix."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import time

from cu_history_store_v2_hf6 import IDENTITY
from .projection import Page, ROW_LIMIT, Store

TABLE = "history_canonical_v2"
BASES = ("price_basis", "adjustment_basis")
SERIES_KEY = (*IDENTITY, *BASES)
BUDGET_SECONDS = .25
INPUT_LIMITS = {"identity": 512, "price_basis": 80, "adjustment_basis": 512, "history_cursor": 2048}
SUMMARY_COLUMNS = set(SERIES_KEY) | {"date", "observed_at", "source"}
BAR_COLUMNS = ("date", "open", "high", "low", "close", "volume", "source", "adjusted",
               "observed_at", "version_known_at")


class HistoryReadError(Exception):
    """Only public reason codes and field names are included in messages."""


@dataclass
class HistoryPage(Page):
    next_cursor: str = ""
    previous_cursor: str = ""


def _select(store, sql, params=()):
    store.query_count += 1
    return list(store.connection.execute(sql, params))


def _columns(store):
    if store.connection is None:
        raise HistoryReadError("HISTORY_SOURCE_UNAVAILABLE · No se pudo abrir el archivo en modo lectura.")
    if TABLE not in store.schema:
        store.schema[TABLE] = {r["name"] for r in _select(store, f"PRAGMA table_info({TABLE})")}
    return store.schema[TABLE]


@contextmanager
def source(projection):
    """Use the same source precedence for both the selector and the linked detail."""
    primary = projection.store
    try:
        if primary.connection is not None and _columns(primary):
            yield primary
            return
        path = Path(os.getenv("HIST_DB_PATH", "data/market_history.db"))
        if path.is_file() and path.resolve() != primary.path.resolve():
            with Store(path, now=projection.now, trace=primary.trace) as external:
                try:
                    yield external if _columns(external) else None
                finally:
                    primary.query_count += external.query_count
        elif primary.connection is None:
            raise HistoryReadError("HISTORY_SOURCE_UNAVAILABLE · No se pudo abrir el archivo en modo lectura.")
        else:
            yield None
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorname", None) or "SQLITE_ERROR"
        reason = ("La consulta alcanzó el límite de 250 ms." if code == "SQLITE_INTERRUPT"
                  else "SQLite no pudo leer el histórico canónico.")
        raise HistoryReadError(f"{code} · {reason}") from exc


@contextmanager
def _bounded(store, required):
    missing = sorted(required - _columns(store))
    if missing:
        raise HistoryReadError("HISTORY_SCHEMA_INCOMPLETE · Faltan columnas: " + ", ".join(missing))
    deadline = time.monotonic() + BUDGET_SECONDS
    store.connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 200)
    try:
        yield deadline
        _check_time(deadline)
    finally:
        store.connection.set_progress_handler(None, 0)


def _check_time(deadline):
    if time.monotonic() >= deadline:
        raise HistoryReadError("HISTORY_READ_BUDGET · La lectura alcanzó el límite de 250 ms.")


def _parts(values, size):
    return (isinstance(values, (tuple, list)) and len(values) == size
            and all(isinstance(value, str) and value.strip() and len(value) <= INPUT_LIMITS["identity"] for value in values))


def parse_cursor(raw):
    if not raw:
        return "after", ()
    try:
        if len(raw) > INPUT_LIMITS["history_cursor"]:
            raise ValueError
        direction, key = json.loads(raw)
        if direction not in ("after", "before") or not _parts(key, len(SERIES_KEY)):
            raise ValueError
        return direction, tuple(key)
    except (ValueError, TypeError, RecursionError):
        raise HistoryReadError("HISTORY_CURSOR_INVALID · Volvé al inicio del selector.") from None


def _encode(direction, key):
    return json.dumps((direction, key), ensure_ascii=False, separators=(",", ":"))


def _ordered(columns, reverse):
    return ",".join(name + (" DESC" if reverse else " ASC") for name in columns)


def _equal(columns):
    return " AND ".join(name + "=?" for name in columns)


def _seek(columns, op):
    return "(" + ",".join(columns) + ")" + op + "(" + ",".join("?" for _ in columns) + ")"


def _window(store, anchor, reverse, skip, deadline):
    # 'date' separates the five identity columns from the bases in the installed PK.
    # Seek past each identity, then enumerate bases only for that fixed prefix.
    op = "<" if reverse else ">"
    prefix = anchor[:len(IDENTITY)]
    basis = anchor[len(IDENTITY):]
    keys = []
    while len(keys) <= ROW_LIMIT:
        _check_time(deadline)
        if not basis:
            where = " WHERE " + _seek(IDENTITY, op) if prefix else ""
            found = _select(store, f"SELECT {','.join(IDENTITY)} FROM {TABLE}{where} "
                            f"ORDER BY {_ordered(IDENTITY, reverse)} LIMIT 1", prefix)
            if not found:
                break
            prefix = tuple(found[0])
        if not _parts(prefix, len(IDENTITY)):
            raise HistoryReadError("HISTORY_SERIES_KEY_INVALID · La identidad guardada es incompleta.")
        where = _equal(IDENTITY) + (" AND " + _seek(BASES, op) if basis else "")
        pairs = _select(store, f"SELECT DISTINCT {','.join(BASES)} FROM {TABLE} WHERE {where} "
                        f"ORDER BY {_ordered(BASES, reverse)} LIMIT ?",
                        (*prefix, *basis, skip + ROW_LIMIT + 1 - len(keys)))
        for row in pairs:
            if not _parts(tuple(row), len(BASES)):
                raise HistoryReadError("HISTORY_SERIES_KEY_INVALID · Faltan bases en la clave guardada.")
            if skip:
                skip -= 1
            else:
                keys.append((*prefix, *row))
        basis = ()
    return keys


def catalog(store, offset, raw_cursor):
    direction, anchor = parse_cursor(raw_cursor)
    reverse = direction == "before"
    with _bounded(store, SUMMARY_COLUMNS) as deadline:
        keys = _window(store, anchor, reverse, 0 if anchor else offset, deadline)
        more = len(keys) > ROW_LIMIT
        keys = keys[:ROW_LIMIT]
        if reverse:
            keys.reverse()
        quality = ("SUM(CASE WHEN quality_state='FULL_OHLC' THEN 1 ELSE 0 END) full_ohlc,"
                   if "quality_state" in _columns(store) else "")
        summaries = []
        for key in keys:
            row = _select(store, f"SELECT COUNT(*) row_count, MIN(date) date_from, MAX(date) date_to, "
                          f"MAX(observed_at) observed_at, {quality}"
                          "CASE WHEN COUNT(source)<COUNT(*) THEN NULL WHEN MIN(source)=MAX(source) "
                          f"THEN MIN(source) ELSE 'MULTIPLE_SOURCES' END source FROM {TABLE} "
                          f"WHERE {_equal(SERIES_KEY)}", key)[0]
            summaries.append({**dict(zip(SERIES_KEY, key)), **dict(row)})
    # The first slice can establish the entire count only when it actually ends.
    total = len(keys) if not anchor and not offset and not more else None
    next_key = _encode("after", keys[-1]) if keys and (bool(anchor) if reverse else more) else ""
    previous_key = _encode("before", keys[0]) if keys and (more if reverse else bool(anchor or offset)) else ""
    return HistoryPage(TABLE, summaries, total, "AVAILABLE", offset,
                       next_cursor=next_key, previous_cursor=previous_key)


def bars(store, key, last_date):
    required = set(SERIES_KEY) | set(BAR_COLUMNS)
    with _bounded(store, required):
        rows = _select(store, f"SELECT {','.join(BAR_COLUMNS)} FROM {TABLE} WHERE {_equal(SERIES_KEY)} "
                       "AND date<=? ORDER BY date DESC LIMIT 520", (*key, last_date))
    return [dict(row) for row in rows]
