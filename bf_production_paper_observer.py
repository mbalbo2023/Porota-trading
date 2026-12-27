"""Observador productivo con paper trading completo y cero capacidad operativa."""

from __future__ import annotations
from collections import Counter
from collections.abc import Mapping
from contextlib import closing, contextmanager, nullcontext, suppress
from dataclasses import replace

import faulthandler
import fcntl

import json
import math
import os
if __name__ == "__main__" and os.getenv("POROTA_RC6_MARKET_PROVIDER") != "IOL_REST":
    raise SystemExit("RC6_MARKET_PROVIDER_INVALID")
import re
import signal
import sqlite3
import statistics
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path
from time import perf_counter, process_time
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from be_paper_engine import D, PaperBroker, PaperStore, Quote, now_iso
import bi_operational_services as operations
import bu_instrument_catalog as financial_catalog
from _version import VERSION
from am_us_equity_calendar_rc6 import cedear_opening_gate
from rc6_multisource_discovery import (
    ppi_query_plan, complementary_discovery, canonical_family, canonical_market,
)
from rc6_paper_admission_gate import paper_admission_guard
from rc6_scanner_login_interlock import ScannerLoginInterlock
from rc6_scanner_storage_guard import scanner_with_storage_quarantine
from co_market_sessions_hf6 import byma_eod_publication_floor
from scripts.rc6_history_cutoff_repair_once import CUTOFF as HISTORY_CUTOFF


# Historical compatibility only. The deployed IOL runtime does not call these
# functions. Keep replay/import callers working without eagerly loading the
# retired provider SDK-bearing modules.
def retry_read(*args, **kwargs):
    from bd_ppi_readonly_guard import retry_read as archived
    return archived(*args, **kwargs)


def session_invalid(error):
    from bd_ppi_readonly_guard import session_invalid as archived
    return archived(error)


def classify_read_error(error):
    from bd_ppi_readonly_guard import classify_read_error as archived
    return archived(error)


def assert_native_ppi_response_identity(*args, **kwargs):
    from rc6_ppi_global_budget import assert_native_ppi_response_identity as archived
    return archived(*args, **kwargs)


def native_ppi_response_settlement(*args, **kwargs):
    from rc6_ppi_global_budget import native_ppi_response_settlement as archived
    return archived(*args, **kwargs)


def __getattr__(name):
    # Old unit/replay fixtures patch these exact imports explicitly. They are
    # not part of the IOL scanner's imports or route selection.
    if name in {"ProductionMarketReader", "ReadOnlyPolicyViolation"}:
        from bd_ppi_readonly_guard import ProductionMarketReader, ReadOnlyPolicyViolation
        return {"ProductionMarketReader": ProductionMarketReader, "ReadOnlyPolicyViolation": ReadOnlyPolicyViolation}[name]
    if name in {"ScannerPrimaryRecorder", "PPI_SCANNER_RECEIPT_FILENAME"}:
        from rc6_ppi_scanner_provenance import ScannerPrimaryRecorder, FILENAME
        return ScannerPrimaryRecorder if name == "ScannerPrimaryRecorder" else FILENAME
    raise AttributeError(name)


def _archived_setting(name, default):
    # The exact deployed provider is explicit; archived tests may still
    # exercise their historical configuration without accessing any SDK.
    return default if os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST" else os.getenv(name, default)


PAPER_DIRECT_WIRE_BACKPRESSURE = frozenset({"PPI_DIRECT_PROVIDER_429_BREAKER", "PPI_DIRECT_SINGLE_WIRE_BUSY"})


TZ = ZoneInfo(os.getenv("SERVER_TIMEZONE", "America/Argentina/Buenos_Aires"))
from cg_paper_workspace import database_path, runtime_store

DB_PATH = str(database_path())
SECRET_PATH = _archived_setting("PPI_PRODUCTION_SECRET_FILE", "/run/secrets/ppi_production.json")
INTERVAL = max(15, int(os.getenv("PAPER_OBSERVER_INTERVAL_SECONDS", "60")))
IOL_CONTINUOUS_DISPATCH_SECONDS = 30
COMMAND_POLL_SECONDS = max(3, int(os.getenv("PAPER_COMMAND_POLL_SECONDS", "5")))
PUBLIC_CHECK_SECONDS = max(900, int(os.getenv("PUBLIC_SOURCE_CHECK_SECONDS", "21600")))
PUBLIC_STRUCTURED_CAPTURE_SECONDS = max(900, int(os.getenv("PUBLIC_STRUCTURED_CAPTURE_SECONDS", "900")))
# Inside the immutable observer container, persistent market data is mounted
# at /app/data. Host-side systemd pipelines keep their explicit /opt root.
PUBLIC_CAPTURE_PATH = Path(os.getenv(
    "POROTA_PUBLIC_SOURCE_CAPTURE_PATH",
    "/app/data/market/rc6_public_sources_latest.json",
))
PUBLIC_CAPTURE_MAX_BYTES = 16 * 1024 * 1024
PUBLIC_CAPTURE_MAX_AGE_SECONDS = max(1800, 3 * PUBLIC_STRUCTURED_CAPTURE_SECONDS)
LOGIN_COOLDOWN_SECONDS = max(300, int(_archived_setting("PPI_LOGIN_COOLDOWN_SECONDS", "900")))
GATEWAY_LOCAL_ATTACH_RETRY_SECONDS = 15  # socket IPC only, never another broker login
BACKGROUND_INGEST_SECONDS = max(
    3600, int(_archived_setting("PPI_BACKGROUND_INGEST_SECONDS", "21600"))
)
READINESS_CHECK_SECONDS = max(
    60, int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300"))
)
COMPLEMENTARY_RECONCILE_SECONDS = max(
    60, int(os.getenv("PAPER_COMPLEMENTARY_RECONCILE_SECONDS", "300"))
)
# CLOSED has no market execution. Full catalog reconciliation allocates a
# large temporary working set and writes SQLite even when the market is shut.
# PREOPEN retains its shorter cadence before entry admission resumes.
OFFHOURS_RECONCILE_SECONDS = max(
    COMPLEMENTARY_RECONCILE_SECONDS,
    int(os.getenv("PAPER_OFFHOURS_RECONCILE_SECONDS", "3600")),
)
CAUCION_LIVE_REFRESH_SECONDS = max(30, int(os.getenv("PAPER_CAUCION_LIVE_REFRESH_SECONDS", "60")))
COMPLEMENTARY_CONTRACT_TTL_SECONDS = max(
    300, int(os.getenv("PAPER_COMPLEMENTARY_CONTRACT_TTL_SECONDS", "86400"))
)
ACTIVE_SYMBOL_LIMIT = max(3, min(int(os.getenv("PAPER_ACTIVE_SYMBOL_LIMIT", "20")), 60))
PPI_CALL_BUDGET_SECONDS = max(0.1, float(_archived_setting("PAPER_PPI_CALL_BUDGET_SECONDS", "2")))
SIGNAL_MIN_SAMPLES = max(3, int(os.getenv("PAPER_SIGNAL_MIN_SAMPLES", "6")))
SIGNAL_WINDOW_MINUTES = max(15, int(os.getenv("PAPER_SIGNAL_WINDOW_MINUTES", "90")))
HISTORY_BATCH_LIMIT = max(5, min(int(_archived_setting("PPI_HISTORY_BATCH_LIMIT", "40")), 100))
CATALOG_QUERY_SLEEP_SECONDS = max(0.0, float(_archived_setting("PPI_CATALOG_QUERY_SLEEP_SECONDS", "0.05")))
CATALOG_DEFERRED_STATUS = "DEFERRED_PROVIDER"
CATALOG_GATEWAY_DEFERRED_STATUS = "DEFERRED_GATEWAY_REATTACH"
CATALOG_PROVIDER_BACKPRESSURE = PAPER_DIRECT_WIRE_BACKPRESSURE | {
    "PPI_AUX_HTTP_401",
    "PPI_AUX_HTTP_429",
    "PPI_AUX_PROVIDER_BACKOFF_ACTIVE",
    "PPI_GATEWAY_SESSION_RECOVERY_PENDING",
}
NATIVE_PROVIDER_BACKPRESSURE = PAPER_DIRECT_WIRE_BACKPRESSURE | {
    "PPI_HTTP_429", "PPI_NATIVE_HTTP_429", "PPI_NATIVE_PROVIDER_BACKOFF_ACTIVE",
}
MARKET_OPEN_HOUR = int(os.getenv("MARKET_OPEN_HOUR", "10"))
MARKET_OPEN_MINUTE = int(os.getenv("MARKET_OPEN_MINUTE", "30"))
MARKET_CLOSE_HOUR = int(os.getenv("MARKET_CLOSE_HOUR", "17"))
MARKET_CLOSE_MINUTE = int(os.getenv("MARKET_CLOSE_MINUTE", "0"))
PREOPEN_MINUTES = max(5, int(os.getenv("PAPER_PREOPEN_MINUTES", "15")))
# Universo PAPER/SHADOW ampliado. PPI sigue siendo primario; IOL y BYMA
# complementan. Las familias sin contrato completo permanecen en HOLD/SHADOW
# y nunca habilitan dinero real.
OPERATIONAL_FAMILIES = frozenset({
    "ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES",
    "OPCIONES", "FUTUROS", "CAUCIONES", "FCI",
})
_PPI_REFERENCE_OBSERVED = {
    "FCI": "FCI_CURRENT_REFERENCE_OBSERVED",
    "CAUCIONES": "CAUCION_CURRENT_REFERENCE_OBSERVED",
}

# Only families that can produce the paired native settlement receipt use
# these turns. The dedicated caucion book and fund class/NAV have their own
# input contracts. Manual reference diagnostics remain available.
PPI_DIAGNOSTIC_FAMILY_ROTATION = (
    "ACCIONES", "CEDEARS", "BONOS", "LETRAS", "OBLIGACIONES",
    "OPCIONES", "FUTUROS", "ETFS",
)


def _next_ppi_diagnostic_family(cursor):
    """Keep discovering identities after the first READY key in a family."""
    if type(cursor) is not int or cursor < 0:
        raise ValueError("PPI_DIAGNOSTIC_CURSOR_INVALID")
    size = len(PPI_DIAGNOSTIC_FAMILY_ROTATION)
    return PPI_DIAGNOSTIC_FAMILY_ROTATION[cursor % size], (cursor + 1) % size
CORE_SYMBOLS = (
    ("GGAL", "ACCIONES", "A-24HS"),
    ("AAPL", "CEDEARS", "A-24HS"),
)
# Núcleo operativo observado en todos los ciclos. La lista no habilita un
# contrato: catálogo, identidad monetaria, puntas y profundidad siguen siendo
# obligatorios. Las posiciones abiertas conservan prioridad absoluta.
DEFAULT_FOCUS_SYMBOLS = (
    ("GGAL", "ACCIONES", "A-24HS"),
    ("YPFD", "ACCIONES", "A-24HS"),
    ("PAMP", "ACCIONES", "A-24HS"),
    ("BMA", "ACCIONES", "A-24HS"),
    ("BBAR", "ACCIONES", "A-24HS"),
    ("SUPV", "ACCIONES", "A-24HS"),
    ("CEPU", "ACCIONES", "A-24HS"),
    ("AAPL", "CEDEARS", "A-24HS"),
)
PAPER_SPOT_FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})


def configured_focus(raw=None):
    """Foco versionado configurable, con estructura estricta y sin duplicados."""
    raw = os.getenv("PAPER_FOCUS_SYMBOLS", "") if raw is None else raw
    if not str(raw).strip():
        return DEFAULT_FOCUS_SYMBOLS
    result = []
    for item in str(raw).split(","):
        parts = tuple(part.strip().upper() for part in item.split(":"))
        if len(parts) != 3 or not all(parts):
            raise ValueError("PAPER_FOCUS_SYMBOLS requiere SIMBOLO:CLASE:PLAZO")
        if parts not in result:
            result.append(parts)
    if not 1 <= len(result) <= 24:
        raise ValueError("PAPER_FOCUS_SYMBOLS admite entre 1 y 24 identidades")
    return tuple(result)


FOCUS_SYMBOLS = configured_focus()
FOCUS_MINIMUM_FOR_OPENINGS = max(
    1, min(int(os.getenv("PAPER_FOCUS_MINIMUM_FOR_OPENINGS", "4")), len(FOCUS_SYMBOLS))
)
# Discovery is generated dynamically in rc6_multisource_discovery.py.
# DEFAULT_FOCUS_SYMBOLS only prioritizes sampling; it never defines the universe.
DISCOVERY_SEEDS = {}
STOP = False

SAFE_PAPER_TYPES = set(OPERATIONAL_FAMILIES)
SETTLEMENT_BY_TYPE = {"ACCIONES": "A-24HS", "CEDEARS": "A-24HS"}
WATCHLIST_PATH = Path(os.getenv("INSTRUMENT_WATCHLIST_PATH", "n_instrument_watchlist.json"))  # legacy, not universe authority


def _stop(*_):
    global STOP
    STOP = True


def _secret():
    with open(SECRET_PATH, encoding="utf-8") as f:
        value = json.load(f)
    key, secret = value.get("api_key", ""), value.get("api_secret", "")
    if not key or not secret:
        raise RuntimeError("El archivo secreto productivo esta incompleto.")
    return key, secret


def _scanner_gateway_reader_lost(error):
    """Only a dead/rotated owner or auth loss needs a new local AF_UNIX pin."""
    from rc6_ppi_gateway_reader_adapter import gateway_reader_needs_reattach
    return gateway_reader_needs_reattach(error)


def _scanner_ppi_error(error):
    from rc6_ppi_gateway_reader_adapter import GatewayEvidenceRejected, SharedFeedUnavailable

    if isinstance(error, (GatewayEvidenceRejected, SharedFeedUnavailable)):
        reason = str(error)
        if re.fullmatch(r"PPI_[A-Z0-9_]{1,100}", reason):
            return reason
    return classify_read_error(error)


def _scanner_iol_error(error):
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_gateway import iol_gateway_reader_needs_reattach

    if isinstance(error, IOLRestError):
        if str(error) == "IOL_REST_HTTP_ERROR" and error.status_code in (401, 403, 429):
            return f"IOL_HTTP_{error.status_code}"
        if re.fullmatch(r"IOL_[A-Z0-9_]{1,100}", str(error)):
            return str(error)
        return "IOL_MARKET_OBSERVATION_FAILED"
    if iol_gateway_reader_needs_reattach(error):
        return "IOL_GATEWAY_UNAVAILABLE"
    # This try also contains local quote persistence and PAPER admission.
    # A Python/SQLite failure there must not be attributed to an IOL outage.
    if isinstance(error, sqlite3.Error):
        return "SCANNER_SQLITE_ERROR"
    if isinstance(error, TimeoutError):
        return "SCANNER_TIMEOUT"
    if isinstance(error, OSError):
        return "SCANNER_OS_ERROR"
    if isinstance(error, ArithmeticError):
        return "SCANNER_ARITHMETIC_ERROR"
    if isinstance(error, (ValueError, TypeError, KeyError)):
        return "SCANNER_INVALID_INPUT"
    return "SCANNER_INTERNAL_ERROR"


def _scanner_exception_type(error):
    """Public Python type metadata only; never exception args, repr or traceback."""
    kind = type(error)
    result = {
        "module": kind.__module__ if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,63}", kind.__module__) else "unknown",
        "class": kind.__name__ if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", kind.__name__) else "Exception",
    }
    if isinstance(error, sqlite3.Error):
        sql_code = getattr(error, "sqlite_errorname", None)
        if isinstance(sql_code, str) and re.fullmatch(r"SQLITE_[A-Z0-9_]{1,64}", sql_code):
            result["sqlite_code"] = sql_code
    if isinstance(error, OSError) and type(error.errno) is int and 0 < error.errno <= 4095:
        result["errno"] = error.errno
    return result


def _record_scanner_failure(store, symbol, error, *, iol, phase, identity=None,
                            quote_observed_at=None, cycle_started=None):
    """Keep the legacy counter and a causal, indexed receipt in one transaction."""
    classify = _scanner_iol_error if iol else _scanner_ppi_error
    reason = classify(error)
    root, seen = error, {id(error)}
    for _ in range(5):
        cause = root.__cause__ or (None if root.__suppress_context__ else root.__context__)
        if cause is None or id(cause) in seen:
            break
        seen.add(id(cause))
        root = cause
    safe_part = re.compile(r"[A-Z0-9][A-Z0-9./_-]{0,47}\Z")
    safe_symbol = symbol if isinstance(symbol, str) and safe_part.fullmatch(symbol) else "UNVERIFIED"
    payload = {
        "schema": "rc6.scanner.failure.v1", "market_provider": "IOL_REST" if iol else "PPI",
        "phase": phase if phase in {"IDENTITY", "TRADE_REFRESH", "QUOTE_READ", "QUOTE_PERSIST",
                                     "TEMPORAL_GUARD", "PAIR_EVIDENCE", "PAPER_ENTRY", "STATE_WRITE"} else "UNKNOWN",
        "symbol": safe_symbol, "reason": reason,
        "exception": _scanner_exception_type(root),
    }
    if root is not error:
        payload["raised"] = _scanner_exception_type(error)
        payload["cause_code"] = classify(root)
    if (isinstance(identity, (tuple, list)) and len(identity) == 5
            and all(isinstance(part, str) and safe_part.fullmatch(part) for part in identity)):
        payload["identity"] = list(identity)
    for name, value in (("quote_observed_at", quote_observed_at), ("cycle_started", cycle_started)):
        try:
            parsed = datetime.fromisoformat(value) if isinstance(value, str) and len(value) <= 40 else None
            if parsed is not None and parsed.utcoffset() is not None:
                payload[name] = parsed.isoformat()
        except (ValueError, OverflowError):
            pass
    build = os.getenv("POROTA_BUILD_SHA", "")
    if re.fullmatch(r"[0-9a-f]{40}", build):
        payload["source_sha"] = build
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    for optional in ("raised", "source_sha", "cycle_started"):
        if len(encoded) <= 1000:
            break
        # PaperStore.event's legacy payload budget is 1,000 characters.
        # Retain the original cause and exact identity instead of broken JSON.
        payload.pop(optional, None)
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    at = now_iso()
    with store.connect() as connection:
        connection.executemany("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)", (
            (at, "PRODUCTION_PAPER", "DATA_ERROR", None, f"{safe_symbol}: {reason}"),
            (at, "PRODUCTION_PAPER", "SCANNER_FAILURE", None, encoded),
        ))
    return reason


# Calendario BYMA RC6, fuente auditada: https://www.byma.com.ar/mercado/calendario-bursatil
# Está deliberadamente embebido en el observer: el primer pulso no debe depender
# de una importación diferida ni de I/O del filesystem del contenedor.
BYMA_CALENDAR_AUDITED_YEAR = 2026
BYMA_NON_OPERATIVE_DAYS = frozenset({
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-03-23", "2026-03-24",
    "2026-04-02", "2026-04-03", "2026-05-01", "2026-05-25", "2026-06-15",
    "2026-07-09", "2026-07-10", "2026-08-17", "2026-10-12", "2026-11-06",
    "2026-11-23", "2026-12-07", "2026-12-08", "2026-12-24", "2026-12-25",
    "2026-12-31",
})


def _business_day(day):
    """Use the single audited BYMA calendar authority and fail closed."""
    try:
        import ak_byma_calendar as calendar
        return bool(calendar.es_dia_habil_operativo(day))
    except Exception:
        return False


def _market_phase(now=None):
    now = now or datetime.now(TZ)
    if not _business_day(now.date()):
        return "CLOSED"
    minute = now.hour * 60 + now.minute
    opening = MARKET_OPEN_HOUR * 60 + MARKET_OPEN_MINUTE
    closing = MARKET_CLOSE_HOUR * 60 + MARKET_CLOSE_MINUTE
    if opening - PREOPEN_MINUTES <= minute < opening:
        return "PREOPEN"
    if opening <= minute < closing:
        return "OPEN"
    return "CLOSED"


def _market_open(now=None):
    return _market_phase(now) == "OPEN"


def _cooldown_session_state(phase, now=None, *, iol=False):
    """Certify the local postclose window even when PPI login is cooling down.

    The local EOD copier needs a fresh, explicit closed heartbeat. A failed
    login must not turn BOOT_CALENDAR into a synthetic OPEN/PREOPEN receipt.
    Only the independently audited BYMA calendar and postclose clock can
    produce MARKET_CLOSED here; an unknown year or calendar error stays boot.
    """
    if iol and phase == "OPEN":
        return "IOL_GATEWAY_REATTACH_PENDING"
    local = (now or datetime.now(TZ)).astimezone(TZ)
    if phase != "CLOSED" or local.hour * 60 + local.minute < 17 * 60 + 15:
        return "BOOT_CALENDAR"
    try:
        import ak_byma_calendar as calendar
        if (local.year in calendar.ANIOS_AUDITADOS and
                calendar.es_dia_habil_operativo(local.date())):
            return "MARKET_CLOSED"
    except Exception:
        pass
    return "BOOT_CALENDAR"


def _candidate_universe(*, include_reference_indices=False):
    """Plan de discovery automático.

    No usa watchlist/tickers versionados como autoridad. Los prefijos se generan
    por código y rotan; PPI confirma existencia. IOL/BYMA se fusionan después
    como fuentes complementarias y nunca reemplazan un campo PPI presente.
    """
    return ppi_query_plan(day=datetime.now(TZ).date(),
                          include_reference_indices=include_reference_indices)


def _walk_numbers(value, keys):
    """Encuentra el primer numero bajo cualquiera de las claves, sin asumir SDK."""
    if isinstance(value, dict):
        lowered = {str(k).lower(): v for k, v in value.items()}
        for key in keys:
            if key.lower() in lowered and lowered[key.lower()] not in (None, ""):
                candidate = D(lowered[key.lower()], "-1")
                if candidate >= 0:
                    return candidate
        for child in value.values():
            found = _walk_numbers(child, keys)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _walk_numbers(child, keys)
            if found is not None:
                return found
    return None


def _levels(book, side):
    if not isinstance(book, dict):
        return []
    aliases = ("bids", "bid", "buy", "compras") if side == "bid" else (
        "offers", "offer", "asks", "ask", "sell", "ventas")
    for key, value in book.items():
        if str(key).lower() in aliases:
            return value if isinstance(value, list) else [value]
    for value in book.values():
        if isinstance(value, dict):
            found = _levels(value, side)
            if found:
                return found
    return []


def _level(level):
    price = _walk_numbers(level, ("price", "precio"))
    size = _walk_numbers(level, ("quantity", "size", "cantidad", "volume"))
    return price or Decimal(0), size or Decimal(0)


def normalize_quote(symbol, asset_class, settlement, current, book, *, metadata=None, identity=None):
    terms = financial_catalog.quote_terms(metadata)
    expected = (symbol, asset_class,
                identity[2] if identity is not None else terms.get("market"),
                identity[3] if identity is not None else terms.get("currency"),
                settlement)
    assert_native_ppi_response_identity(current, expected)
    assert_native_ppi_response_identity(book, expected)
    # Current documenta price/date en la raíz. Un cierre diario o un precio
    # anidado arbitrario no constituye el último negocio de este instrumento.
    last = D(current.get("price")) if isinstance(current, dict) else Decimal(0)
    bids, asks = _levels(book, "bid"), _levels(book, "ask")
    bid, bid_size = _level(bids[0]) if bids else (Decimal(0), Decimal(0))
    ask, ask_size = _level(asks[0]) if asks else (Decimal(0), Decimal(0))
    # Algunas respuestas planas traen las puntas sin arreglos.
    bid = bid or _walk_numbers(book, ("bidprice", "bid", "compra")) or Decimal(0)
    ask = ask or _walk_numbers(book, ("offerprice", "askprice", "ask", "venta")) or Decimal(0)
    bid_size = bid_size or _walk_numbers(book, ("bidsize", "bidquantity")) or Decimal(0)
    ask_size = ask_size or _walk_numbers(book, ("offersize", "asksize", "offerquantity")) or Decimal(0)
    return Quote(symbol, asset_class, settlement, last, bid, ask, bid_size, ask_size, now_iso(),
                 book_at=book.get("date") if isinstance(book, dict) else None,
                 trade_at=current.get("date") if isinstance(current, dict) else None,
                 last_kind="TRADE" if last > 0 else "UNAVAILABLE",
                 **terms)


def _ppi_native_book_identity(store, symbol, asset_class, settlement, identity=None):
    """Resolve a unique primary PPI five-key before binding diagnostic Book1.

    This is a post-read witness only. Ambiguous identities never acquire
    capacity or trading authority from the optional local journal.
    """
    try:
        with store.connect() as connection:
            rows = connection.execute("""SELECT market,currency
              FROM financial_instrument_catalog
              WHERE ticker=? AND instrument_type=? AND settlement=?
                AND settlement_source='PPI_FIELD'
              LIMIT 2""", (symbol, asset_class, settlement)).fetchall()
            if not rows:
                candidates = connection.execute("""SELECT ticker,instrument_type,market,currency,
                    settlement,settlement_source,metadata_json
                  FROM financial_instrument_catalog
                  WHERE ticker=? AND instrument_type=? AND settlement=?
                    AND status='AVAILABLE' AND settlement_source='REQUEST_CANDIDATE'
                    AND market NOT IN ('','UNKNOWN','NO_VERIFICADO')
                    AND currency NOT IN ('','UNKNOWN','NO_VERIFICADO')
                  LIMIT 2""", (symbol, asset_class, settlement)).fetchall()
                if len(candidates) == 1:
                    record = dict(candidates[0])
                    market, currency = record["market"], record["currency"]
                    if (not financial_catalog.ppi_full_key_evidence_reason(record, database=store.path)
                            and financial_catalog._unique_native_catalog_scope(
                                connection, symbol, asset_class, market, currency)):
                        rows = [(market, currency)]
    except (sqlite3.Error, OSError, ValueError, TypeError):
        raise ValueError("PPI_BOOK_PRIMARY_CATALOG_IDENTITY_UNVERIFIED") from None
    if len(rows) != 1:
        raise ValueError("PPI_BOOK_PRIMARY_IDENTITY_AMBIGUOUS")
    market, currency = (str(value or "").strip().upper() for value in rows[0])
    if (not market or market == "UNKNOWN"
            or not currency or currency == "UNKNOWN"):
        raise ValueError("PPI_BOOK_PRIMARY_CATALOG_IDENTITY_UNVERIFIED")
    exact = (symbol, asset_class, market, currency, settlement)
    if identity is not None:
        if not isinstance(identity, (tuple, list)) or len(identity) != 5:
            raise ValueError("PPI_BOOK_REQUEST_SCOPE_IDENTITY_INVALID")
        if tuple(identity) != exact:
            raise ValueError("PPI_BOOK_REQUEST_SCOPE_IDENTITY_MISMATCH")
    return exact


def _read_iol_scanner_quote(reader, store, *, request, identity, priority, catalog_read_error,
                            persist_iol=False, observation_hold=None, timings=None):
    from bl_candle_engine import record_iol_trade_sample
    from bs_instrument_contracts import aware_datetime
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_dynamic_universe.routing import EQUITY_FAMILIES
    from rc6_fixed_income_paper_strategy import FAMILIES as FIXED_INCOME_FAMILIES

    if (not identity or len(identity) != 5
            or (identity[0], identity[1], identity[4]) != request):
        raise IOLRestError("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED")
    checked = aware_datetime(now_iso())
    lookup_started = perf_counter()
    # Test comparators and specialized observations can retain their legacy
    # catalog path. The installed IOL spot profile uses its exact venue terms.
    from rc6_iol_market_gateway import IOLGatewayMarketReader, iol_primary_enabled
    from rc6_readonly_unix_transport import SharedFeedUnavailable
    live_spot = iol_primary_enabled() and identity[1] in EQUITY_FAMILIES | FIXED_INCOME_FAMILIES | {"OPCIONES"}
    metadata = None
    if not catalog_read_error:
        if live_spot:
            metadata = financial_catalog.iol_spot_catalog(
                store, now=checked, identity=identity, include_contracts=True).get(tuple(identity))
        else:
            metadata = financial_catalog.lookup(store, *request, market=identity[2], currency=identity[3])
    terms = financial_catalog.quote_terms(metadata, now=checked, iol_live_settlement=live_spot)
    rest_started = perf_counter()
    if timings is not None:
        timings["contract_lookup_ms"] = (rest_started - lookup_started) * 1000
    receipts = []
    catalog_reader = persist_iol and metadata is not None and live_spot and isinstance(reader, IOLGatewayMarketReader)
    try:
        if catalog_reader:
            observation = reader.observe(identity, contract=terms.get("contract"), priority=priority,
                                         catalog_received=receipts.append)
        else:
            observation = reader.observe(identity, contract=terms.get("contract"), priority=priority)
        if metadata and metadata.get("iol_contract_review"):
            # A passive reference never substitutes for native, simultaneous
            # quote/depth economics. Missing VN is a hold even for basis 1.
            from rc6_fixed_income_iol_evidence import iol_quote_book_fields
            current = observation.quote
            iol_quote_book_fields(current, identity, consumer="scanner")
            book = current.iol_native_rest_book
            if (book["asset"].get("units_per_lot") is None
                    or aware_datetime(book["asset_received_at_utc"]) <
                    aware_datetime(metadata["iol_contract_review"]["received_at"])):
                raise IOLRestError("IOL_REVIEW_LIVE_BASIS_UNVERIFIED")
    except (IOLRestError, SharedFeedUnavailable, ValueError) as exc:
        if catalog_reader:
            from rc6_iol_catalog_receipt import IDENTITY_REJECTIONS, persist, reject

            contradicts = str(exc) in IDENTITY_REJECTIONS
            try:
                if contradicts or receipts:
                    with closing(store.connect()) as connection, connection:
                        if contradicts:
                            reject(connection, identity, now_iso())
                        else:
                            persist(connection, receipts[-1], now_iso())
            except (sqlite3.Error, ValueError, OSError):
                with suppress(sqlite3.Error, OSError):
                    store.event("IOL_CATALOG_RECEIPT_HOLD", identity[0])
        raise
    receipt_started = perf_counter()
    if timings is not None:
        timings["rest_confirmation_ms"] = (receipt_started - rest_started) * 1000
    reason = ("CATALOG_READ_ERROR" if catalog_read_error else terms["opening_block_reason"])
    if metadata and metadata.get("raw", {}).get("iol_local_etf_reference") is True:
        try:
            financial_catalog.persist_iol_etf_observation(store, metadata, observation)
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            store.event("IOL_ETF_CATALOG_WRITE_HOLD", type(exc).__name__)
    if identity[1] not in EQUITY_FAMILIES and not (live_spot and metadata is not None):
        reason = reason or "IOL_SPECIALIZED_ENTRY_EVIDENCE_REQUIRED"
    quote = replace(observation.quote, opening_block_reason=reason) if reason else observation.quote
    # Preserve each exact native trade independently of the strategy family.
    # A reference book or an unbound identity cannot supply a trade sample.
    from rc6_iol_market_data import SPOT
    candle_observation = (observation if identity[1] in SPOT and not catalog_read_error
                          and (not reason or metadata is not None)
                          and observation.current is not None and quote.last_kind == "TRADE"
                          and (quote.symbol, quote.asset_class, quote.market, quote.currency,
                               quote.settlement) == tuple(identity) else None)
    if persist_iol:
        if observation_hold:
            quote = replace(quote, opening_block_reason=observation_hold)
        store.add_quote(quote, iol_candle_observation=candle_observation, iol_sample_as_of=now_iso(),
                        iol_catalog_receipt=receipts[-1] if receipts else None)
    elif candle_observation is not None:
        try:
            record_iol_trade_sample(store, observation, as_of=now_iso())
        except (OSError, sqlite3.Error, ValueError, TypeError, ArithmeticError) as exc:
            with suppress(OSError, sqlite3.Error):
                code = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
                store.event("IOL_CANDLE_TRADE_SAMPLE_HOLD", f"{identity[0]}: {code}")
    if timings is not None:
        timings["receipt_and_persistence_ms"] = (perf_counter() - receipt_started) * 1000
    return quote


def _read_scanner_quote(reader, store, symbol, asset_class, settlement, *,
                        priority="DISCOVERY", identity=None, scanner_primary=None,
                        catalog_read_error=False, persist_iol=False, observation_hold=None, timings=None):
    """Reuse one Current+Book GET pair for an optional private native Book1.

    A missing/ambiguous five-key cannot bind the diagnostic hash; it does not
    authorize retry, new provider requests, BUY or bypass PAPER holds.
    """
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from rc6_ppi_gateway_reader_adapter import SharedPPIReaderAdapter

    if isinstance(reader, IOLGatewayMarketReader):
        return _read_iol_scanner_quote(reader, store, request=(symbol, asset_class, settlement),
                                       identity=identity, priority=priority,
                                       catalog_read_error=catalog_read_error, persist_iol=persist_iol,
                                       observation_hold=observation_hold, timings=timings)

    scope = reader.read_scope(priority=priority, identity=identity) if hasattr(reader, "read_scope") else nullcontext()
    with scope:
        current_capture = None
        if isinstance(reader, SharedPPIReaderAdapter) and identity and not catalog_read_error:
            current_capture = retry_read(lambda: reader.current_with_optional_native_capture(
                symbol, asset_class, settlement), retries=1)
            current = current_capture["native_payload"]
        else:
            current = retry_read(lambda: reader.current(symbol, asset_class, settlement), retries=1)
        try:
            book = retry_read(lambda: reader.book(symbol, asset_class, settlement), retries=1)
        except Exception:
            if current_capture is not None and isinstance(current_capture.get("guard_wire_receipt"), dict):
                _record_scanner_current_sample(store, identity, current_capture, priority)
            raise
    metadata = None
    if not catalog_read_error:
        metadata = financial_catalog.lookup(store, symbol, asset_class, settlement,
            market=identity[2], currency=identity[3]) if identity else financial_catalog.lookup(store, symbol, asset_class, settlement)
    quote = normalize_quote(symbol, asset_class, settlement, current, book,
        metadata=metadata, identity=identity)
    if catalog_read_error:
        # A verified Gateway request for an opened position can still supply
        # an EXIT book when PIT metadata is unreadable. It grants no entry.
        quote = replace(quote, market=identity[2], currency=identity[3],
                        opening_block_reason="CATALOG_READ_ERROR")
    if scanner_primary is None or (priority == "OPENED_CRITICAL" and identity is None):
        return quote
    try:
        exact = _ppi_native_book_identity(
            store, symbol, asset_class, settlement, identity)
        currency, market = quote.monetary_identity()
        if (quote.symbol, quote.asset_class, market, currency, quote.settlement) != exact:
            return quote
    except (TypeError, ValueError, AttributeError):
        return quote
    try:
        capture = getattr(scanner_primary, "capture_raw_book", None)
        result = (capture(quote, raw_book=book,
                          request=(symbol, asset_class, settlement), identity=exact,
                          observed_at=quote.observed_at)
                  if callable(capture) else None)
        if isinstance(result, dict) and result.get("status") == "CAPTURED":
            native_sha = result.get("event_sha256")
            if (isinstance(native_sha, str) and len(native_sha) == 64
                    and all(char in "0123456789abcdef" for char in native_sha)
                    and not quote.time_error(now_iso(), require_trade=False)):
                return replace(quote, ppi_book1_event_sha256=native_sha)
        if not isinstance(result, dict) or result.get("status") not in {"CAPTURED", "DEDUPLICATED"}:
            status = result.get("status") if isinstance(result, dict) else None
            reason = result.get("reason") if isinstance(result, dict) else None
            if status not in {"CAPTURE_INVALID_HOLD", "CAPTURE_CAPACITY_HOLD", "CAPTURE_INTEGRITY_HOLD"}:
                status = "CAPTURE_UNVERIFIED_HOLD"
            if (not isinstance(reason, str) or not 1 <= len(reason) <= 96
                    or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for char in reason)):
                reason = "PPI_BOOK_CAPTURE_REASON_UNVERIFIED"
            store.event("PPI_SCANNER_NATIVE_BOOK_JOURNAL_HOLD", status + ":" + reason)
    except Exception as origin_error:
        try:
            store.event("PPI_SCANNER_NATIVE_BOOK_JOURNAL_ERROR", type(origin_error).__name__)
        except Exception:
            pass
    return quote


def _record_scanner_current_sample(store, identity, capture, priority):
    """Preserve a guarded Current for the existing sampled candle queue."""
    from bl_candle_engine import record_guarded_current_sample

    symbol, family, market, currency, settlement = identity
    try:
        _ppi_native_book_identity(store, symbol, family, settlement, identity)
        record = financial_catalog.lookup(store, symbol, family, settlement,
                                          market=market, currency=currency)
        checked_at = now_iso()
        if financial_catalog.ppi_full_key_evidence_reason(record, database=store.path, now=checked_at):
            return
        contract = financial_catalog.quote_terms(record).get("contract")
        record_guarded_current_sample(store, identity, capture, priority=priority,
                                      as_of=checked_at, cash_multiplier=str(
                                          getattr(contract, "cash_multiplier", "UNKNOWN")))
    except (OSError, sqlite3.Error, RuntimeError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
        try:
            store.event("PPI_CANDLE_CURRENT_OBSERVATION_HOLD", type(exc).__name__)
        except (OSError, sqlite3.Error):
            pass


def _support_schema(store):
    with store.connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS observer_commands(
          id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
          command TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT,
          finished_at TEXT, result TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS api_health(
          component TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL,
          checked_at TEXT NOT NULL, last_success_at TEXT, source TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_iol_health_incident(
          id INTEGER PRIMARY KEY CHECK(id=1), incident_key TEXT,
          auth_at TEXT, first_pair_at TEXT, checked_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS instrument_catalog(
          instrument_type TEXT NOT NULL, ticker TEXT NOT NULL, description TEXT,
          market TEXT, settlement TEXT, downloaded_at TEXT NOT NULL, raw_json TEXT,
          PRIMARY KEY(instrument_type,ticker));
        CREATE TABLE IF NOT EXISTS production_history(
          symbol TEXT NOT NULL, instrument_type TEXT NOT NULL,
          settlement TEXT NOT NULL, date_from TEXT NOT NULL, date_to TEXT NOT NULL,
          downloaded_at TEXT NOT NULL, row_count INTEGER NOT NULL, payload_json TEXT,
          PRIMARY KEY(symbol,instrument_type,settlement));
        CREATE TABLE IF NOT EXISTS production_history_attempts(
          symbol TEXT NOT NULL, instrument_type TEXT NOT NULL, settlement TEXT NOT NULL,
          attempted_at TEXT NOT NULL, state TEXT NOT NULL, valid_rows INTEGER NOT NULL,
          detail TEXT NOT NULL, PRIMARY KEY(symbol,instrument_type,settlement));
        CREATE TABLE IF NOT EXISTS source_sync(
          source TEXT PRIMARY KEY, status TEXT NOT NULL, last_attempt_at TEXT NOT NULL,
          last_success_at TEXT, items INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS candidate_universe(
          ticker TEXT NOT NULL, instrument_type TEXT NOT NULL, settlement TEXT NOT NULL,
          market TEXT NOT NULL, can_simulate INTEGER NOT NULL, status TEXT NOT NULL,
          detail TEXT NOT NULL, last_checked_at TEXT NOT NULL,
          PRIMARY KEY(ticker,instrument_type,market));
        CREATE TABLE IF NOT EXISTS complementary_contract_retry(
          ticker TEXT NOT NULL, instrument_type TEXT NOT NULL, market TEXT NOT NULL,
          currency TEXT NOT NULL, settlement TEXT NOT NULL, source TEXT NOT NULL,
          observed_at TEXT, state TEXT NOT NULL, reason TEXT NOT NULL,
          last_attempt_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(ticker,instrument_type,market,currency,settlement,source));
        CREATE TABLE IF NOT EXISTS paper_book_consumption(
          fill_id INTEGER PRIMARY KEY REFERENCES paper_fills(id),
          instrument_key TEXT NOT NULL, book_at TEXT NOT NULL,
          side TEXT NOT NULL, quantity TEXT NOT NULL, book_json TEXT NOT NULL);
        """)
    operations.init_schema(store)
    financial_catalog.init_schema(store)


def _health(store, component, state, detail, source, success=False, *, deferred=None, evidence=None):
    checked = now_iso()
    # Scanner health is telemetry, distinct from the current gateway receipt.
    # Keep the transaction and its alert atomic even under writer contention.
    optional = component in {"IOL_REST_AUTH", "IOL_REST_MARKETDATA", "PAPER_FOCUS_COVERAGE",
                             "PAPER_SPOT_PIT_READINESS", "PAPER_SIGNAL_SAMPLING", "PAPER_SIGNAL_ROTATION"}
    continuity = None
    if source == "IOL REST" and component in {"IOL_REST_AUTH", "IOL_REST_MARKETDATA"}:
        from rc6_operational_alerts import iol_continuity
        continuity = iol_continuity(store, checked)
    # Only advisory readings from this readiness pass can share the next
    # successful transaction. Never replay authentication or market state.
    pending = deferred if deferred is not None and component.startswith("PAPER_") and optional else {}
    pending.pop(component, None)
    recovered = []
    try:
        with closing(store.connect()) as c, c:
            if optional:
                c.execute("PRAGMA busy_timeout=200")
                c.execute("BEGIN IMMEDIATE")
            for name, args in pending.items():
                row = c.execute("SELECT checked_at FROM api_health WHERE component=?", (name,)).fetchone()
                if row:
                    try:
                        if datetime.fromisoformat(row[0]) >= datetime.fromisoformat(args[-1]):
                            continue
                    except (TypeError, ValueError, OverflowError):
                        # Unknown order. Preserve the stored row and continue the live pass.
                        continue
                _record_health(c, name, *args)
                recovered.append((name, args[-1]))
            bridged = _record_health(c, component, state, detail, source, success, checked,
                                     evidence=evidence, continuity=continuity)
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        if not optional or not isinstance(code, int) or code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        if component in {"PAPER_FOCUS_COVERAGE", "PAPER_SPOT_PIT_READINESS", "PAPER_SIGNAL_SAMPLING"}:
            pending[component] = (state, str(detail)[:1000], source, success, checked)
        extra = {}
        if continuity is not None:
            continuity.interrupted(component, state, checked, evidence)
            extra = {"state": state if state in ("ROJO", "VERDE", "AMARILLO") else "OTHER",
                     "red_pending": bool(continuity.pending_red)}
        print(json.dumps({"event": "SCANNER_HEALTH_DEFERRED", "component": component, **extra,
                          "sqlite_errorcode": code, "observed_at": checked, "persisted": False}),
              file=sys.stderr, flush=True)
        return False
    # Retire the pending notice only after SQLite committed the outbox and
    # incident. The health row alone does not prove a successful transition.
    if continuity is not None:
        if bridged:
            continuity.committed(component, checked, state == "VERDE" and success)
        elif bridged is False:
            continuity.interrupted(component, state, checked, evidence)
    pending.clear()
    for name, at in recovered:
        print(json.dumps({"event": "SCANNER_HEALTH_PERSISTED", "component": name,
                          "observed_at": at, "persisted_at": now_iso(), "persisted": True}),
              file=sys.stderr, flush=True)
    return True


def _record_health(c, component, state, detail, source, success, checked, *, evidence=None,
                   continuity=None):
    previous = c.execute("SELECT state,last_success_at FROM api_health WHERE component=?", (component,)).fetchone()
    previous_state = previous[0] if previous else None
    previous_success = previous[1] if previous else None
    if (component in {"IOL_REST_AUTH", "IOL_REST_MARKETDATA"} and source == "IOL REST"
            and state == "ROJO" and not success):
        from rc6_operational_alerts import single_sample_gap, stream_notice
        notice = stream_notice(evidence)
        if notice:
            detail = f"{evidence} · {notice} {detail}"
        if (component == "IOL_REST_MARKETDATA"
                and (continuity is None or continuity.market_success == previous_success)
                and single_sample_gap(evidence, previous_state, previous_success, checked)):
            # No new success. A second miss or an expired last success is RED.
            state = "AMARILLO"
            if not notice:
                detail = f"{evidence} · Una especie sin par útil. {detail}"
    last_success = checked if success else previous_success
    c.execute("""INSERT INTO api_health VALUES(?,?,?,?,?,?)
      ON CONFLICT(component) DO UPDATE SET state=excluded.state,detail=excluded.detail,checked_at=excluded.checked_at,last_success_at=excluded.last_success_at,source=excluded.source""",
      (component,state,str(detail)[:1000],checked,last_success,source))
    try:
        from rc6_operational_alerts import enqueue_transition
        row=c.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()
        result = enqueue_transition(c, component=component, previous_state=previous_state, state=state,
                                    detail=detail, checked_at=checked, last_success_at=last_success,
                                    source=source, real_orders_sent=(row[0] if row else 0),
                                    evidence=evidence, continuity=continuity)
        return None if result is None else True  # ignore duplicate/out-of-order clocks
    except Exception as exc:
        c.execute("INSERT INTO paper_events(event_at,source,event_type,paper_id,detail) VALUES(?,?,?,?,?)",(checked,'OPERATIONAL_ALERT_BRIDGE','OPERATIONAL_ALERT_ERROR',None,type(exc).__name__))
        return False


def _iol_rate_evidence(before, after, interruption):
    """Return whether the counters are comparable and whether this cycle hit a limit."""
    before, after = before or {}, after or {}
    generation = after.get("session_generation")
    same_owner = (isinstance(generation, str) and re.fullmatch(r"[0-9a-f]{64}", generation)
                  and generation == before.get("session_generation"))
    start, end = before.get("rate_limited_attempts"), after.get("rate_limited_attempts")
    counted = bool(same_owner and type(start) is int and type(end) is int and 0 <= start <= end)
    return counted, interruption == "IOL_HTTP_429" or (counted and end > start)


def _iol_market_health(before, after, *, requested, samples, at, broker, interruption):
    """Only a fresh native pair in an uninterrupted cycle can count toward recovery."""
    before, after = before or {}, after or {}
    generation = after.get("session_generation")
    counted, limited = _iol_rate_evidence(before, after, interruption)
    if limited:
        return ("AMARILLO" if samples or not requested else "ROJO"), "El Gateway registró HTTP 429 en el ciclo."
    if interruption:
        # A local reservation, shutdown or reattachment is not a provider outage.
        return "AMARILLO", "Ciclo interrumpido. Falta confirmar la continuidad de los datos."
    pauses = [budget.get("cooldown_seconds") if isinstance(budget, dict) else None
              for budget in (before.get("wire_budget"), after.get("wire_budget"))]
    if any(type(pause) in (int, float) and pause > 0 for pause in pauses):
        return "AMARILLO", "El Gateway estuvo en pausa durante el ciclo."
    if not samples:
        return ("ROJO" if requested else "AMARILLO"), ""
    if (not counted or after.get("authenticated") is not True
            or any(type(pause) not in (int, float) or pause != 0 for pause in pauses)):
        return "AMARILLO", "Falta verificar la sesión y la continuidad del Gateway."
    # Admission can be held even when the source is healthy. Do not use
    # paired_sample here: its opening_block_reason veto belongs to trading.
    for quote, identity in reversed(samples):
        evidence = quote.iol_trade_evidence
        if (quote.metadata_source == "IOL_REST" and isinstance(evidence, dict)
                and (quote.symbol, quote.asset_class, quote.market, quote.currency, quote.settlement) == tuple(identity)
                and evidence.get("identity") == list(identity)
                and evidence.get("gateway_generation") == generation
                and 0 < quote.bid <= quote.ask and min(quote.bid_size, quote.ask_size) > 0
                and not quote.time_error(at, require_trade=True, max_age_seconds=broker.quote_max_age_seconds,
                                         max_trade_age_seconds=broker.trade_max_age_seconds)):
            return "VERDE", ""
    return "AMARILLO", "Al finalizar el ciclo no se acreditó un negocio y un libro frescos de la misma identidad."


def _sync_state(store, source, status, items, detail, success=False):
    attempted = now_iso()
    with store.connect() as c:
        previous = c.execute(
            "SELECT last_success_at FROM source_sync WHERE source=?", (source,)
        ).fetchone()
        last_success = attempted if success else (previous[0] if previous else None)
        c.execute("""INSERT INTO source_sync VALUES(?,?,?,?,?,?)
          ON CONFLICT(source) DO UPDATE SET status=excluded.status,
          last_attempt_at=excluded.last_attempt_at,last_success_at=excluded.last_success_at,
          items=excluded.items,detail=excluded.detail""",
          (source, status, attempted, last_success, int(items), str(detail)[:1000]))


def _observe_structured_public_capture(store):
    """Consume the host's single public-source publication without HTTP/write.

    The host collector is the only writer of rc6_public_sources_latest.json.
    The observer must not fetch and atomically replace the same file: two
    independent writers used the same .tmp path and raced every 15 minutes.
    """
    try:
        stat = PUBLIC_CAPTURE_PATH.stat()
        if not 0 < stat.st_size <= PUBLIC_CAPTURE_MAX_BYTES:
            raise ValueError("PUBLIC_CAPTURE_SIZE_INVALID")
        age = time.time() - stat.st_mtime
        if not -60 <= age <= PUBLIC_CAPTURE_MAX_AGE_SECONDS:
            raise ValueError("PUBLIC_CAPTURE_MISSING_OR_STALE")
        result = json.loads(PUBLIC_CAPTURE_PATH.read_text(encoding="utf-8"))
        if not isinstance(result, dict) or not isinstance(result.get("sources"), list):
            raise ValueError("PUBLIC_CAPTURE_SCHEMA_INVALID")
        byma = next((item for item in result["sources"]
                     if isinstance(item, dict) and item.get("source") == "BYMA"), {})
        count = int(byma.get("record_count") or 0)
        if count < 0:
            raise ValueError("PUBLIC_CAPTURE_COUNT_INVALID")
        ok = byma.get("status") == "SCRAPED_PUBLIC_DATA"
        state = "VERDE" if ok else "AMARILLO"
        detail = (f"Captura pública compartida, sólo lectura: {count} instrumentos; "
                  f"age_s={int(age)}; SHADOW_ONLY; single_writer=host_collector.")
        _health(store, "BYMA_STRUCTURED_CAPTURE", state, detail,
                "BYMA Open Data", success=ok)
        _sync_state(store, "BYMA_STRUCTURED_CAPTURE", state, count, detail, success=ok)
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        # A missing or stale publication never authorizes market readiness.
        detail = "PUBLIC_CAPTURE_UNVERIFIED:" + type(exc).__name__
        _health(store, "BYMA_STRUCTURED_CAPTURE", "ROJO", detail, "BYMA Open Data")
        _sync_state(store, "BYMA_STRUCTURED_CAPTURE", "ROJO", 0, detail)


def _plain_public_probe_due(phase, last_check, now):
    # Web availability diagnostics only; not a native market-data or
    # admission receipt. Two synchronous HTTP probes must not delay PAPER
    # scanner dispatch or preopen. Keep the actual observed clock; the
    # structured local publication follows its separate live/cierre cadence.
    return (operations.postclose_maintenance_start(phase, datetime.fromtimestamp(now, TZ))
            and now - last_check >= PUBLIC_CHECK_SECONDS)


def _public_probe(store, *, structured=False):
    if structured:
        return _observe_structured_public_capture(store)
    sources = (
        ("BYMA_OPEN_DATA", "https://open.bymadata.com.ar/"),
        ("BYMA_WEB", "https://www.byma.com.ar/"),
    )
    for component, url in sources:
        try:
            request = Request(url, headers={"User-Agent": "PorotaReadOnlyHealth/16.3.4"}, method="GET")
            with urlopen(request, timeout=12) as response:
                response.read(512)
                ok = 200 <= response.status < 400
                _health(store, component, "VERDE" if ok else "AMARILLO",
                        f"HTTP {response.status}; consulta pública GET sin credenciales.",
                        "sonda pública oficial", success=ok)
                _sync_state(store, component, "VERDE" if ok else "AMARILLO", 0,
                            f"HTTP {response.status}; disponibilidad web oficial.", success=ok)
        except Exception as exc:
            _health(store, component, "ROJO", f"{type(exc).__name__}: {str(exc)[:180]}",
                    "sonda pública oficial")
            _sync_state(store, component, "ROJO", 0,
                        f"{type(exc).__name__}: {str(exc)[:180]}")
    _health(store, "BYMA_INSTRUMENTS_API", "GRIS",
            "Los planes oficiales de instrumentos/market data requieren alta o suscripcion, incluso los gratuitos; no se usan endpoints ocultos.",
            "catálogo oficial BYMA")
    _sync_state(store, "BYMA_CALENDAR", "VERDE", 1,
                f"Calendario local auditado: fase actual {_market_phase()}.", success=True)
    _health(store, "BYMA_CALENDAR", "VERDE",
            f"Calendario operativo auditado; fase actual {_market_phase()}.",
            "ak_byma_calendar", success=True)
    return None


def _claim_command(store):
    with store.connect() as c:
        # The ordinary scanner poll is empty.  An unconditional BEGIN
        # IMMEDIATE every five seconds would reserve the sole SQLite writer
        # despite there being no command to claim.  The first look is only a
        # hint: ALWAYS reselect under the writer lock before claiming one.
        pending = c.execute(
            "SELECT 1 FROM observer_commands WHERE status='QUEUED' LIMIT 1"
        ).fetchone()
        if pending is None:
            return None
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT id,command FROM observer_commands WHERE status='QUEUED' ORDER BY id LIMIT 1"
        ).fetchone()
        if not row:
            return None
        c.execute("UPDATE observer_commands SET status='RUNNING',started_at=? WHERE id=?",
                  (now_iso(), row[0]))
        return int(row[0]), str(row[1])


def _finish_command(store, command_id, status, result):
    with store.connect() as c:
        c.execute("UPDATE observer_commands SET status=?,finished_at=?,result=? WHERE id=?",
                  (status, now_iso(), str(result)[:2000], command_id))


def _catalog_records(value):
    found = []
    def walk(node):
        if isinstance(node, dict):
            ticker = node.get("ticker") or node.get("symbol") or node.get("Ticker")
            if ticker:
                found.append(node)
            else:
                for child in node.values():
                    walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)
    walk(value)
    return found


class _CatalogGatewayDisconnected(RuntimeError):
    """Catalog reads lost their gateway pin before the first catalog write."""


@contextmanager
def _candidate_publication(store):
    """Mark discovery, policy and projection as one incomplete publication.

    Catalog writers are serialized between the observer and deploy runner.
    A nested complementary pass finishes the last candidate write before the
    outer download records its health/source-sync receipts.
    """
    started_at = now_iso()
    with store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS candidate_refresh_state(
            id INTEGER PRIMARY KEY CHECK(id=1),state TEXT NOT NULL,
            checked_at TEXT NOT NULL)""")
        previous = connection.execute(
            "SELECT state,checked_at FROM candidate_refresh_state WHERE id=1"
        ).fetchone()
        connection.execute("""INSERT INTO candidate_refresh_state VALUES(1,'RUNNING',?)
            ON CONFLICT(id) DO UPDATE SET state=excluded.state,
            checked_at=excluded.checked_at""", (started_at,))
    try:
        yield
    except BaseException as error:
        try:
            with store.connect() as connection:
                if isinstance(error, _CatalogGatewayDisconnected):
                    if previous is None:
                        connection.execute("""DELETE FROM candidate_refresh_state
                            WHERE id=1 AND state='RUNNING' AND checked_at=?""", (started_at,))
                    else:
                        connection.execute("""UPDATE candidate_refresh_state SET state=?,checked_at=?
                            WHERE id=1 AND state='RUNNING' AND checked_at=?""",
                            (*previous, started_at))
                else:
                    connection.execute("UPDATE candidate_refresh_state SET state='FAILED' WHERE id=1")
        except Exception as marker_error:
            error.add_note("CANDIDATE_REFRESH_FAILURE_MARKER:" + type(marker_error).__name__)
        raise
    else:
        with store.connect() as connection:
            connection.execute("UPDATE candidate_refresh_state SET state='COMPLETE' WHERE id=1")


def _download_catalog(reader, store):
    try:
        with _candidate_publication(store):
            return _download_catalog_generation(reader, store)
    except _CatalogGatewayDisconnected as exc:
        reason = str(exc)
        _sync_state(store, "PPI_PRODUCTION_CATALOG", CATALOG_GATEWAY_DEFERRED_STATUS, 0, reason)
        _health(store, "PPI_PRODUCTION_CATALOG", "AMARILLO", reason, "PPI Producción")
        store.event("CATALOG_DISCOVERY_DEFERRED", reason)
        raise


def _download_catalog_generation(reader, store):
    """Publica un lote atómico; conserva registros previos como STALE.

    Los filtros de búsqueda y los instrumentos devueltos son entidades
    diferentes. No se inventa una especie por haber consultado un prefijo.
    """
    failures = available = 0
    downloaded = now_iso()
    run_id = uuid.uuid4().hex
    found, query_results = {}, []
    configuration = None
    types_by_family, markets_by_key = {}, {}
    provider_queries = set()
    deferred_reason = ""
    if hasattr(reader, "market_configuration"):
        try:
            configuration = financial_catalog.validate_configuration(reader.market_configuration())
        except Exception as exc:
            reason = _scanner_ppi_error(exc)
            store.event("CATALOG_CONFIGURATION_UNAVAILABLE", reason)
            if reason in CATALOG_PROVIDER_BACKPRESSURE:
                deferred_reason = reason
            elif _scanner_gateway_reader_lost(exc):
                raise _CatalogGatewayDisconnected(reason) from exc
        else:
            for literal in configuration["instrument_types"]:
                types_by_family.setdefault(canonical_family(literal), []).append(literal)
            for literal in configuration["markets"]:
                markets_by_key.setdefault(canonical_market(literal), []).append(literal)
    plan = (_candidate_universe(include_reference_indices=True)
            if "INDICES" in types_by_family else _candidate_universe())
    for ticker_query, provider_type, fallback_settlement, market_query, _, instrument_type in plan:
        if deferred_reason:
            break
        status, detail = "EMPTY_FILTER_RESULT", "Este filtro no devolvió coincidencias; no prueba indisponibilidad."
        count = 0
        name_query = ticker_query
        if configuration is not None:
            declared_types = types_by_family.get(instrument_type, [])
            if provider_type not in configuration["instrument_types"] and len(declared_types) == 1:
                provider_type = declared_types[0]
            declared_markets = markets_by_key.get(canonical_market(market_query), [])
            if market_query not in configuration["markets"] and len(declared_markets) == 1:
                market_query = declared_markets[0]
            missing = ('TYPE' if provider_type not in configuration['instrument_types'] else
                       'MARKET' if market_query not in configuration['markets'] else None)
            if missing:
                query_results.append((run_id, ticker_query, name_query, instrument_type,
                    market_query, missing + '_NOT_ENUMERATED', 0, 'No se consultó: ausente de la configuración actual.'))
                continue
        query_key = (ticker_query, provider_type, market_query)
        if query_key in provider_queries:
            continue
        provider_queries.add(query_key)
        try:
            payload = reader.search_instruments(
                ticker_query, provider_type, name=name_query, market=market_query)
            if not isinstance(payload, list) or any(not isinstance(r, dict) for r in payload):
                raise ValueError('PPI_SEARCH_INVALID_SHAPE')
            records = payload  # contrato público: lista directa; no extraer de errores anidados
            for raw in records:
                try:
                    record = financial_catalog.normalize_record(raw, fallback_settlement, downloaded, run_id)
                except (ValueError, TypeError):
                    continue
                if configuration is not None:
                    if record['instrument_type'] not in types_by_family:
                        record['capability'] = 'TYPE_NOT_ENUMERATED'
                    elif market_query not in configuration['markets']:
                        record['capability'] = 'MARKET_NOT_ENUMERATED'
                key = tuple(record[k] for k in ("ticker", "instrument_type", "market", "currency", "settlement"))
                if not financial_catalog.retain_ppi_settlement_witness(found.get(key), record):
                    found[key] = record
                count += 1
            if count:
                status, detail, available = "AVAILABLE", f"{count} coincidencia(s).", available + 1
            elif records:
                status, detail = "INVALID_METADATA", "Respuestas sin ticker/clase verificables."
        except Exception as exc:
            failures += 1
            detail = _scanner_ppi_error(exc)
            if detail in CATALOG_PROVIDER_BACKPRESSURE:
                deferred_reason = detail
            elif _scanner_gateway_reader_lost(exc):
                raise _CatalogGatewayDisconnected(detail) from exc
            status = CATALOG_DEFERRED_STATUS if deferred_reason else "ERROR"
        query_results.append((run_id, ticker_query, name_query, instrument_type, market_query, status, count, detail))
        if CATALOG_QUERY_SLEEP_SECONDS and not deferred_reason:
            time.sleep(CATALOG_QUERY_SLEEP_SECONDS)
    if deferred_reason:
        store.event("CATALOG_DISCOVERY_DEFERRED", deferred_reason)
        if not found:
            _sync_state(store, "PPI_PRODUCTION_CATALOG", CATALOG_DEFERRED_STATUS, 0, deferred_reason)
            _health(store, "PPI_PRODUCTION_CATALOG", "AMARILLO", deferred_reason, "PPI Producción")
            return 0
    # PPI keeps identity authority.  Fresh complementary evidence may complete
    # a missing financial contract on that exact identity; otherwise it can only
    # widen the observed SHADOW universe.
    try:
        complements = list(complementary_discovery("/app/data/market"))
        for raw in complements:
            try:
                record = financial_catalog.normalize_complementary_record(raw, downloaded, run_id)
            except (ValueError, TypeError):
                continue
            key = tuple(record[k] for k in ("ticker","instrument_type","market","currency","settlement"))
            fresh = financial_catalog.complementary_is_fresh(
                raw, max_age_seconds=COMPLEMENTARY_CONTRACT_TTL_SECONDS)
            if key in found and fresh:
                found[key] = financial_catalog.complete_with_complement(found[key], raw)
            elif key not in found:
                if not fresh:
                    record["status"] = "OBSERVED_SHADOW"
                found[key] = record
    except Exception as exc:
        store.event("COMPLEMENTARY_DISCOVERY_UNAVAILABLE", type(exc).__name__)

    with store.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if configuration is not None:
            for name, payload in configuration.items():
                c.execute("INSERT OR REPLACE INTO broker_market_configuration VALUES(?,?,?)",
                          (name, downloaded, json.dumps(payload, ensure_ascii=False)))
        c.execute("""UPDATE financial_instrument_catalog SET status='STALE'
          WHERE julianday(last_seen_at) < julianday(?, '-14 days')""", (downloaded,))
        c.execute("""UPDATE candidate_universe SET status='STALE',can_simulate=0
          WHERE julianday(last_checked_at) < julianday(?, '-14 days')""", (downloaded,))
        for record in found.values():
            discovery_source = str((record.get("raw") or {}).get("_discovery_source") or "PPI_PRIMARY")
            existing = c.execute("""SELECT * FROM financial_instrument_catalog
              WHERE ticker=? AND instrument_type=? AND market=? AND currency=? AND settlement=?""",
              (record["ticker"],record["instrument_type"],record["market"],record["currency"],record["settlement"])).fetchone()
            if discovery_source != "PPI_PRIMARY" and existing:
                try:
                    prior_meta=json.loads(existing["metadata_json"] or "{}")
                except (TypeError,ValueError,json.JSONDecodeError):
                    prior_meta={}
                if str(prior_meta.get("_discovery_source") or "").upper()=="PPI_PRIMARY":
                    # Complementary evidence may widen/fill elsewhere, but cannot
                    # replace a still-retained primary catalog identity.
                    continue
            if existing and financial_catalog.retain_ppi_settlement_witness(dict(existing), record):
                continue
            financial_catalog.persist(c, record)
            c.execute("INSERT OR REPLACE INTO instrument_catalog VALUES(?,?,?,?,?,?,?)",
                      (record["instrument_type"], record["ticker"], record["description"],
                       record["market"], record["settlement"], downloaded,
                       json.dumps(record["raw"], ensure_ascii=False, default=str)))
            c.execute("INSERT OR REPLACE INTO candidate_universe VALUES(?,?,?,?,?,?,?,?)",
                      (record["ticker"], record["instrument_type"], record["settlement"], record["market"],
                       int(record["status"] == "AVAILABLE" and
                           str(record["capability"]).startswith("READY_PAPER_")),
                       record["status"], record["capability"], downloaded))
        financial_catalog.sync_candidate_universe(c, downloaded)
        c.executemany("INSERT INTO catalog_query_results VALUES(?,?,?,?,?,?,?,?)", query_results)
        financial_catalog.persist_family_coverage(c, configuration, query_results,
                                                  found.values(), run_id, downloaded)
    # Materialize policies again from the just-persisted PPI full keys, then
    # reconcile immediately.  This closes the race where a daily refresh could
    # replace READY capabilities written moments earlier by the deploy runner.
    try:
        import cr_contract_evidence_v2_mass_hf6 as evidence_v2_mass
        mass_result = evidence_v2_mass.collect(
            store, run_id="catalog-refresh-v2-mass-" + uuid.uuid4().hex)
        promoted_after_refresh = _reconcile_complementary_catalog(store)
        store.event("CATALOG_PAPER_POLICY_MATERIALIZATION", json.dumps({
            "promoted": promoted_after_refresh,
            "catalog_available": mass_result.get("catalog_available"),
            "real_routes_used": mass_result.get("real_routes_used"),
        }, sort_keys=True))
    except Exception as exc:
        store.event("CATALOG_PAPER_POLICY_MATERIALIZATION_ERROR", type(exc).__name__)
        raise
    total = len(found)
    rofex_available = sum(r["market"] in {"ROFEX", "A3"} for r in found.values())
    state = "VERDE" if available and not failures and configuration is not None else "AMARILLO" if available else "ROJO"
    detail = (f"{available} búsquedas con coincidencias; {total} identidades únicas; "
              f"{failures} búsquedas fallidas. Ticker y Name siempre no vacíos. "
              f"Configuración actual: {'verificada' if configuration is not None else 'no disponible'}.")
    if deferred_reason:
        detail += f" Lote aplazado: {deferred_reason}."
    _sync_state(store, "PPI_PRODUCTION_CATALOG", CATALOG_DEFERRED_STATUS if deferred_reason else state,
                total, detail, success=bool(available) and not deferred_reason)
    _health(store, "PPI_PRODUCTION_CATALOG", state, detail, "PPI Producción",
            success=bool(available) and not deferred_reason)
    rofex_state = "AMARILLO" if rofex_available else "GRIS"
    rofex_detail = (f"{rofex_available} contrato(s) visible(s); contexto únicamente. "
                    "No se simulan futuros sin multiplicador y margen atribuible."
                    if rofex_available else
                    "Sin contrato ROFEX validado. Contexto desactivado; no afecta contado.")
    _health(store, "ROFEX_MARKETDATA", rofex_state, rofex_detail,
            "PPI Producción / ROFEX", success=bool(rofex_available))
    return total


def _reconcile_complementary_catalog(store):
    with _candidate_publication(store):
        return _reconcile_complementary_catalog_generation(store)


def _reconcile_complementary_catalog_generation(store):
    """Apply complements in strict PPI-primary -> IOL -> BYMA order.

    PPI rows remain the canonical identity whenever they exist. IOL and BYMA
    are gap-fill sources: they may add missing contract/freshness evidence but
    never overwrite explicit higher-priority identity fields.
    """
    from time import sleep
    from rc6_contract_reconciliation_guard import (
        reconciliation_allowed, select_verified_primary)

    market_root = Path(os.getenv("POROTA_MARKET_DATA_ROOT", "/app/data/market"))
    try:
        iol_path = market_root / "iol_family_reference_latest.json"
        if iol_path.is_file():
            payload = json.loads(iol_path.read_text(encoding="utf-8"))
            with store.connect() as connection:
                ppi_catalog = [dict(row) for row in connection.execute(
                    "SELECT * FROM financial_instrument_catalog")]
            from rc6_broker_parity_evidence import ingest_iol_structured_cache
            ingest_iol_structured_cache(store, payload, ppi_catalog)
    except Exception as exc:
        store.event("IOL_EVIDENCE_INGEST_UNAVAILABLE", type(exc).__name__)
    try:
        complementary = complementary_discovery(market_root)
        from rc6_contract_bridge import complements_from_store, is_static_caucion_policy
        complementary += complements_from_store(store)
    except Exception as exc:
        store.event("COMPLEMENTARY_RECONCILIATION_UNAVAILABLE", type(exc).__name__)
        return 0
    # An empty or temporarily unavailable complementary snapshot never deletes
    # the PPI identity or closes the retry loop.  We still inventory every
    # incomplete contract below, so the next periodic reconciliation can retry.
    checked = now_iso()
    promoted = inserted = refreshed = 0
    retry_pending = 0
    applied_by_source = {}

    with store.connect() as connection:
        candidate_tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('candidate_universe','candidate_identity_v2')")}

        def pause_projection(record):
            # Close only an identity whose catalogue or retry status is changing.
            # Other verified PAPER identities stay available through this long
            # off-session rebuild. The final projection restores exact status.
            ticker, family, market = (record[k] for k in (
                "ticker", "instrument_type", "market"))
            if "candidate_universe" in candidate_tables:
                connection.execute("""UPDATE candidate_universe
                  SET can_simulate=0,status='PAUSED_EXPLICIT',detail='PAUSED_EXPLICIT:CATALOG_RECONCILIATION'
                  WHERE ticker=? AND instrument_type=? AND market=?""",
                  (ticker, family, market))
            if "candidate_identity_v2" in candidate_tables:
                connection.execute("""UPDATE candidate_identity_v2
                  SET can_simulate=0,status='PAUSED_EXPLICIT',detail='PAUSED_EXPLICIT:CATALOG_RECONCILIATION'
                  WHERE ticker=? AND instrument_type=? AND market=? AND currency=? AND settlement=?""",
                  (ticker, family, market, record["currency"], record["settlement"]))

        for offset in range(0, len(complementary), 32):
            connection.execute("BEGIN IMMEDIATE")
            for raw in complementary[offset:offset + 32]:
                negative_bridge = (raw.get("source") == "CONTRACT_EVIDENCE_V2"
                                   and (raw.get("contract_bridge") or {}).get("status") == "BLOCKED")
                normalized_bridge = (
                    raw.get("source") == "CONTRACT_EVIDENCE_V2"
                    and (raw.get("contract_bridge") or {}).get("status") == "NORMALIZED"
                )
                if raw.get("instrument_type") == "CAUCIONES":
                    static_caucion_policy = normalized_bridge and is_static_caucion_policy(raw)
                    static_v2_contract = static_caucion_policy
                else:
                    static_caucion_policy = False
                    static_v2_contract = normalized_bridge and (
                        raw.get("financial_contract_v17") or raw.get("paper_family_contract_v1"))
                if not negative_bridge and not static_v2_contract and not financial_catalog.complementary_is_fresh(
                        raw, max_age_seconds=COMPLEMENTARY_CONTRACT_TTL_SECONDS):
                    continue

                ticker = str(raw.get("ticker") or raw.get("symbol") or "").strip().upper()
                if not ticker:
                    continue
                candidates = connection.execute(
                    "SELECT * FROM financial_instrument_catalog WHERE ticker=?",
                    (ticker,)).fetchall()
                matches = [
                    dict(candidate) for candidate in candidates
                    if financial_catalog.complement_matches_primary(dict(candidate), raw)
                ]
                # A stale alias does not overrule a unique current PPI identity
                # when ISIN, quote basis and all other dimensions prove equality.
                matches = select_verified_primary(matches, raw, checked_at=checked)
                if len(matches) > 1:
                    family = financial_catalog.canonical_family(
                        raw.get("instrument_type") or raw.get("asset_type") or raw.get("family"))
                    source = financial_catalog.complement_source(raw)
                    # The reconciliation holds BEGIN IMMEDIATE, so use that
                    # connection for the event too; PaperStore.event() opens a
                    # second writer and would self-lock SQLite here.
                    connection.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                      (checked, "PAPER_ENGINE", "COMPLEMENTARY_IDENTITY_AMBIGUOUS", None,
                       f"{ticker}|{family}|{source}|matches={len(matches)}"))
                    # Keep every colliding primary identity in the explicit retry
                    # ledger.  No row is selected or mutated while the provider
                    # evidence cannot distinguish the canonical PPI identity.
                    for candidate in matches:
                        pause_projection(candidate)
                        connection.execute("""INSERT INTO complementary_contract_retry
                          VALUES(?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(ticker,instrument_type,market,currency,settlement,source)
                          DO UPDATE SET observed_at=excluded.observed_at,state=excluded.state,
                            reason=excluded.reason,last_attempt_at=excluded.last_attempt_at,
                            attempts=complementary_contract_retry.attempts+1""",
                          (candidate["ticker"], candidate["instrument_type"], candidate["market"],
                           candidate["currency"], candidate["settlement"], source,
                           raw.get("provider_observed_at") or raw.get("observed_at"),
                           "PENDING_SPECIAL",
                           f"COMPLEMENTARY_IDENTITY_AMBIGUOUS:matches={len(matches)}",
                           checked, 1))
                    continue

                if not matches:
                    # A static PAPER policy can complete an existing PPI
                    # identity only. The quote TTL remains in the sweep.
                    if static_caucion_policy:
                        continue
                    # A complement-only identity may enter only if that provider
                    # supplied a complete, internally consistent PAPER contract.
                    try:
                        complement = financial_catalog.normalize_complementary_record(
                            raw, checked, "COMPLEMENTARY_RECONCILE")
                    except (ValueError, TypeError):
                        continue
                    if (complement.get("status") == "AVAILABLE"
                            and str(complement.get("capability") or "").startswith("READY_PAPER_")):
                        pause_projection(complement)
                        financial_catalog.persist(connection, complement)
                        connection.execute("""INSERT OR REPLACE INTO instrument_catalog
                          VALUES(?,?,?,?,?,?,?)""",
                          (complement["instrument_type"], complement["ticker"],
                           complement["description"], complement["market"],
                           complement["settlement"], checked,
                           json.dumps(complement["raw"], ensure_ascii=False, default=str)))
                        inserted += 1
                        promoted += 1
                        source = financial_catalog.complement_source(raw)
                        applied_by_source[source] = applied_by_source.get(source, 0) + 1
                    continue

                primary = matches[0]
                try:
                    primary["raw"] = json.loads(primary.pop("metadata_json"))
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if static_caucion_policy and (primary.get("status") != "AVAILABLE"
                                              or financial_catalog.ppi_full_key_evidence_reason(primary)):
                    continue

                # A policy complement may satisfy a missing PAPER term, but it
                # cannot overturn an explicit primary-provider rejection such as
                # TYPE_NOT_ENUMERATED or UNSUPPORTED_FAMILY.
                # A local review may be reconsidered only with complete, exact
                # canonical V2 evidence. Genuine PPI vetoes and material conflicts
                # cannot be cleared by this reconciliation path.
                if not reconciliation_allowed(primary, raw, checked_at=checked):
                    continue

                before_ready = (
                    primary.get("status") == "AVAILABLE"
                    and str(primary.get("capability") or "").startswith("READY_PAPER_"))
                before = (
                    primary.get("status"), primary.get("capability"),
                    primary.get("last_seen_at"), primary.get("currency"),
                    primary.get("settlement"), primary.get("market"),
                    json.dumps(primary.get("raw") or {}, sort_keys=True, default=str),
                )
                merged = financial_catalog.complete_with_complement(primary, raw)
                after = (
                    merged.get("status"), merged.get("capability"),
                    merged.get("last_seen_at"), merged.get("currency"),
                    merged.get("settlement"), merged.get("market"),
                    json.dumps(merged.get("raw") or {}, sort_keys=True, default=str),
                )
                if after == before:
                    continue

                # Hard invariant: a complement must not mutate the primary identity.
                for field in ("ticker","instrument_type","market","currency","settlement",
                              "settlement_source","description","last_seen_at","run_id"):
                    if merged.get(field) != primary.get(field):
                        raise RuntimeError(f"COMPLEMENT_OVERWRITE_BLOCKED:{field}:{ticker}")

                pause_projection(primary)
                financial_catalog.persist(connection, merged)
                connection.execute("""INSERT OR REPLACE INTO instrument_catalog
                  VALUES(?,?,?,?,?,?,?)""",
                  (merged["instrument_type"], merged["ticker"], merged["description"],
                   merged["market"], merged["settlement"], checked,
                   json.dumps(merged["raw"], ensure_ascii=False, default=str)))
                refreshed += 1
                source = financial_catalog.complement_source(raw)
                applied_by_source[source] = applied_by_source.get(source, 0) + 1
                now_ready = (
                    merged.get("status") == "AVAILABLE"
                    and str(merged.get("capability") or "").startswith("READY_PAPER_"))
                if now_ready and not before_ready:
                    promoted += 1

            connection.commit()
            sleep(.005)

        # Persist the exact unresolved contract condition even when IOL/BYMA
        # supplied no usable row in this cycle. This is retry state, not a
        # rejection: the scheduler and IOL timer will reconcile it again.
        retry_rows = connection.execute("""SELECT ticker,instrument_type,market,currency,
          settlement,capability,status,last_seen_at,metadata_json
          FROM financial_instrument_catalog""").fetchall()
        for offset in range(0, len(retry_rows), 32):
            connection.execute("BEGIN IMMEDIATE")
            for row in retry_rows[offset:offset + 32]:
                (ticker, family, market, currency, settlement, capability, status,
                 last_seen, metadata_json) = row
                ready = (status == "AVAILABLE"
                         and str(capability or "").startswith("READY_PAPER_"))
                if ready:
                    connection.execute("""DELETE FROM complementary_contract_retry
                      WHERE ticker=? AND instrument_type=? AND market=? AND currency=? AND settlement=?""",
                      (ticker, family, market, currency, settlement))
                    continue
                reason = str(capability or "").strip()
                if not (reason.startswith("NEEDS_") or reason.startswith("READY_CONTRACT_")):
                    continue
                try:
                    metadata = json.loads(metadata_json or "{}")
                except (TypeError, ValueError, json.JSONDecodeError):
                    metadata = {}
                bridge_gaps = ((metadata.get("_contract_bridge") or {}).get("gaps", [])
                               if isinstance(metadata, dict) else [])
                missing = sorted({str(gap).split(":", 1)[1]
                                  for gap in bridge_gaps
                                  if str(gap).startswith("MISSING:")})
                if missing:
                    reason = "MISSING_FIELDS:" + ",".join(missing)
                connection.execute("""INSERT INTO complementary_contract_retry
                  VALUES(?,?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(ticker,instrument_type,market,currency,settlement,source)
                  DO UPDATE SET observed_at=excluded.observed_at,state=excluded.state,
                    reason=excluded.reason,last_attempt_at=excluded.last_attempt_at,
                    attempts=complementary_contract_retry.attempts+1""",
                  (ticker, family, market, currency, settlement,
                   "CONTRACT_EVIDENCE_RECONCILER", last_seen, "PENDING_RETRY",
                   reason, checked, 1))
                retry_pending += 1

            connection.commit()
            sleep(.005)

        financial_catalog.sync_candidate_universe(connection, checked, bounded_batch=64)
        ready_total = connection.execute("""SELECT COUNT(*) FROM financial_instrument_catalog
          WHERE status='AVAILABLE' AND capability LIKE 'READY_PAPER_%'""").fetchone()[0]
        catalog_total = connection.execute(
            "SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0]
        ready_by_family = {
            str(family): int(count)
            for family, count in connection.execute("""SELECT instrument_type,COUNT(*)
              FROM financial_instrument_catalog
              WHERE status='AVAILABLE' AND capability LIKE 'READY_PAPER_%'
              GROUP BY instrument_type ORDER BY instrument_type""").fetchall()
        }

    store.event(
        "COMPLEMENTARY_CATALOG_RECONCILIATION",
        f"promoted_this_run={promoted}; inserted_this_run={inserted}; "
        f"refreshed_this_run={refreshed}; ready_total={ready_total}; "
        f"pending_total={catalog_total-ready_total}; "
        f"pending_contract_retry={retry_pending}; "
        f"ready_by_family={json.dumps(ready_by_family,sort_keys=True)}; "
        f"sources={json.dumps(applied_by_source,sort_keys=True)}; "
        "precedence=PPI>IOL>BYMA; real_orders=blocked")
    return promoted


def _closed_iol_contract_checks(store, last_completed):
    """Local contract review only. No provider session or changes to PPI."""
    if last_completed and time.monotonic() - last_completed < OFFHOURS_RECONCILE_SECONDS:
        return last_completed
    from rc6_iol_reference_inventory import ERRORS, assess_families
    try:
        root = Path(os.getenv("POROTA_IOL_SHADOW_ROOT", Path(store.path).parent.parent / "market"))
        assess_families(store.path, root)
    except ERRORS as exc:
        with suppress(sqlite3.Error, OSError):
            store.event("IOL_CATALOG_ASSESSMENT_HOLD", type(exc).__name__)
    return time.monotonic()


def _periodic_complementary_reconcile(store, phase, last_completed):
    """Defer the full-catalog writer until live market work has finished.

    This reconciliation holds BEGIN IMMEDIATE while it projects the catalog.
    During OPEN it blocked PAPER health and SHADOW readers for minutes.
    Existing identities retain their normal freshness and admission checks;
    missing complements remain unavailable.
    """
    interval = (OFFHOURS_RECONCILE_SECONDS if phase == "CLOSED"
                else COMPLEMENTARY_RECONCILE_SECONDS)
    if phase == "OPEN" or time.time() - last_completed < interval:
        return last_completed
    _reconcile_complementary_catalog(store)
    if phase == "CLOSED":
        memory = _release_idle_catalog_heap()
        store.event("CLOSED_CATALOG_HEAP_RELEASE", json.dumps(memory, sort_keys=True))
    return time.time()


def _caucion_blocked_closed_catalog_tick(store, phase, last_attempt):
    """A blocked PAPER caucion fee ledger must not starve CLOSED catalog repair.

    The local catalog/evidence publication does not grant PAPER admission,
    reach a broker, or trigger any PPI network call. OPEN and T+1 never write.
    """
    if phase != "CLOSED":
        return last_attempt
    try:
        return _periodic_complementary_reconcile(store, phase, last_attempt)
    except Exception as exc:
        reason = ("SQLITE_OPERATIONAL_ERROR" if isinstance(exc, sqlite3.OperationalError)
                  else "CATALOG_RECONCILE_ERROR")
        try:
            store.event("CAUCION_BLOCKED_CATALOG_RECONCILE_ERROR", reason)
        except Exception:
            print("CAUCION_BLOCKED_CATALOG_RECONCILE_ERROR:" + reason,
                  file=sys.stderr, flush=True)
        return time.time()


def _release_idle_catalog_heap():
    """Return free catalog allocations to Linux after the closed-session pass.

    Live broker/reader objects remain untouched. Report the actual RSS change:
    an allocator trim does not imply that memory was reclaimed.
    """
    def rss_kib():
        try:
            with open("/proc/self/status", encoding="ascii") as status:
                for line in status:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return None

    before = rss_kib()
    import gc
    gc.collect()
    available = False
    try:
        import ctypes
        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
        available = True
    except (AttributeError, OSError):
        pass
    return {"rss_before_kib": before, "rss_after_kib": rss_kib(),
            "allocator_trim_available": available}


def _eligible_symbols(store):
    """Compatibilidad para consumidores de las solicitudes de tres campos."""
    return tuple(_eligible_scanner_identities(store))


def _eligible_scanner_identities(store):
    """Map scanner requests to their exact PIT identities in rotation order."""
    family_order = (
        "ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS",
        "OBLIGACIONES", "OPCIONES", "FUTUROS",
    )
    allowed_sql = ",".join("?" for _ in family_order)
    with store.connect() as c:
        full_keys = c.execute("""SELECT 1 FROM sqlite_master
            WHERE type='table' AND name='candidate_identity_v2'""").fetchone()
        if full_keys:
            # A held sibling with a real contract still makes the three-field
            # request ambiguous. Retired diagnostic placeholders do not.
            aliases = financial_catalog.scanner_diagnostic_aliases_sql(c)
            rows = c.execute(f"""WITH diagnostic_aliases AS ({aliases})
              SELECT p.ticker,p.instrument_type,p.market,p.currency,p.settlement
              FROM candidate_identity_v2 p LEFT JOIN diagnostic_aliases h
                USING(ticker,instrument_type,market,currency,settlement)
              WHERE UPPER(TRIM(p.instrument_type)) IN ({allowed_sql}) AND h.ticker IS NULL
              GROUP BY UPPER(TRIM(p.ticker)),UPPER(TRIM(p.instrument_type)),UPPER(TRIM(p.settlement))
              HAVING COUNT(*)=1 AND MAX(p.can_simulate)=1 AND MAX(p.status)='AVAILABLE'
              ORDER BY CASE WHEN p.ticker IN ('GGAL','AAPL') THEN 0 ELSE 1 END,
                       p.instrument_type,p.ticker,p.settlement""", family_order).fetchall()
        else:
            rows = c.execute(f"""SELECT ticker,instrument_type,market,NULL,settlement
              FROM candidate_universe
              WHERE can_simulate=1 AND status='AVAILABLE'
                AND UPPER(instrument_type) IN ({allowed_sql})
              ORDER BY CASE WHEN ticker IN ('GGAL','AAPL') THEN 0 ELSE 1 END,
                       instrument_type,ticker,settlement""", family_order).fetchall()
    groups = {family: {} for family in family_order}
    for row in rows:
        key = tuple(str(part or "").strip().upper() for part in row)
        ticker, family, _, _, settlement = key
        # The old summary is preserved for diagnostics, without inventing CCY.
        exact = key if all(v not in {"", "UNKNOWN", "NO_VERIFICADO"} for v in key) else None
        groups[family][(ticker, family, settlement)] = exact
    # Rotate all families in the existing order without repeatedly shifting lists.
    return dict(item for turn in zip_longest(*(iter(group.items()) for group in groups.values()))
                for item in turn if item is not None)


def _ppi_direct_rest_probe_candidates(store, *, limit=1, family=None, after=None,
                                      pending_settlement=False):
    """PPI-primary observation only, independent of simulation readiness.

    A zero-READY bootstrap must still be able to *observe* an unequivocal
    native PPI catalog identity. PPI's documented SearchInstrument response
    can omit settlement: REQUEST_CANDIDATE is a native GET hypothesis. A
    verified receipt can later attest the requested term independently.
    An old STALE PPI-primary row is likewise eligible only for this probe.
    Selection itself grants no trading or scanner authority.
    """
    if type(limit) is not int or not 1 <= limit <= 3:
        raise ValueError("PPI_DIRECT_PROBE_BATCH_INVALID")
    if family is not None and (type(family) is not str or family not in OPERATIONAL_FAMILIES):
        raise ValueError("PPI_DIRECT_PROBE_FAMILY_INVALID")
    return _ppi_rest_probe_keys(store, limit=limit, family=family, after=after,
                                pending_settlement=pending_settlement)


def _ppi_rest_probe_keys(store, *, limit, family, after, pending_settlement):
    pending = ""
    contract_priority = ""
    archived_priority = ""
    if pending_settlement:
        # Only identities whose venue and currency can be attested should
        # consume discovery turns. A currency/venue sibling at another term
        # would invalidate the proof when it is published.
        pending = """AND f.status='AVAILABLE' AND f.settlement_source='REQUEST_CANDIDATE'
                  AND NOT EXISTS (
                    SELECT 1 FROM financial_instrument_catalog other
                    WHERE other.ticker=f.ticker AND other.instrument_type=f.instrument_type
                      AND other.status IN ('AVAILABLE','STALE')
                      AND other.market NOT IN ('','UNKNOWN','NO_VERIFICADO')
                      AND other.currency NOT IN ('','UNKNOWN','NO_VERIFICADO')
                      AND (other.market!=f.market OR other.currency!=f.currency)
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM candidate_identity_v2 p
                    WHERE p.ticker=f.ticker AND p.instrument_type=f.instrument_type
                      AND p.market=f.market AND p.currency=f.currency
                      AND p.settlement=f.settlement
                      AND p.status='AVAILABLE' AND p.can_simulate=1
                  )"""
        contract_priority = "CASE WHEN f.capability LIKE 'READY_PAPER_%' THEN 0 ELSE 1 END,"
        # A stored TRADE and Book select the first key to revisit. They are
        # insufficient for live freshness or settlement authority.
        archived_priority = """EXISTS (
                    SELECT 1 FROM market_snapshots q
                    WHERE q.symbol=f.ticker AND q.asset_class=f.instrument_type
                      AND q.settlement=f.settlement AND q.market=f.market
                      AND q.currency=f.currency AND q.source='PRODUCTION_PAPER'
                      AND q.last_kind='TRADE' AND q.trade_at IS NOT NULL
                      AND q.book_at IS NOT NULL
                  ) DESC,"""
    if after is None:
        order = f"""CASE WHEN f.status='AVAILABLE' THEN 0 ELSE 1 END,
                   {contract_priority}
                   {archived_priority}
                   CASE WHEN f.ticker IN ('GGAL','AL30','AAPL') THEN 0 ELSE 1 END,
                   f.last_seen_at DESC,f.instrument_type,f.ticker,f.settlement"""
        position = ()
    else:
        ticker, _, market, currency, settlement = after
        # Stable order within a family even if a catalog refresh changes last_seen_at.
        order = """(f.ticker,f.market,f.currency,f.settlement) <= (?,?,?,?),
                   f.ticker,f.market,f.currency,f.settlement"""
        position = (ticker, market, currency, settlement)
    try:
        with store.connect() as c:
            rows = c.execute(f"""WITH unique_identity AS (
                  SELECT ticker,instrument_type,settlement
                  FROM financial_instrument_catalog
                  WHERE status IN ('AVAILABLE','STALE')
                    AND (? IS NULL OR instrument_type=?)
                    AND settlement_source IN ('PPI_FIELD','REQUEST_CANDIDATE')
                    AND json_valid(metadata_json)
                    AND json_extract(metadata_json,'$._discovery_source')='PPI_PRIMARY'
                  GROUP BY ticker,instrument_type,settlement HAVING COUNT(*)=1
                )
                SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement
                FROM financial_instrument_catalog f JOIN unique_identity u
                  ON f.ticker=u.ticker AND f.instrument_type=u.instrument_type
                 AND f.settlement=u.settlement
                WHERE f.status IN ('AVAILABLE','STALE')
                  AND f.settlement_source IN ('PPI_FIELD','REQUEST_CANDIDATE')
                  AND f.market NOT IN ('','UNKNOWN') AND f.currency NOT IN ('','UNKNOWN')
                  AND (? IS NULL OR f.instrument_type=?)
                  AND json_valid(f.metadata_json)
                  AND json_extract(f.metadata_json,'$._discovery_source')='PPI_PRIMARY'
                  {pending}
                ORDER BY {order}
                LIMIT ?""", (family, family, family, family, *position, limit)).fetchall()
        return [tuple(str(v).strip().upper() for v in row) for row in rows]
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return []


def _safe_ppi_evidence_timestamp(value):
    """Persist a bounded ISO clock, never an arbitrary provider body field."""
    if not isinstance(value, str) or not 10 <= len(value) <= 64:
        return "UNVERIFIED"
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None or not 2000 <= stamp.year <= 2100:
            return "UNVERIFIED"
        return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, TypeError, OverflowError):
        return "UNVERIFIED"


def _ppi_direct_rest_observe_only(reader, store, *, family=None, command_id=None,
                                  pre_wire=None, update_market_clock=False,
                                  confirm_settlement=False, after=None):
    """Read genuine native evidence without inventing provider-side fields.

    Spot/market-book families need Current+Book to claim a fresh executable
    *diagnostic* quote. FCI NAV and CAUCIONES rates are class-specific: a
    guarded Current is only a REFERENCE, never a PPI-signed NAV/TNA, Book,
    economic terms, PAPER_READY or an order. No second reader/login.
    """
    candidates = _ppi_direct_rest_probe_candidates(store, limit=1, family=family, after=after)
    if not candidates:
        return {"status": "CATALOG_IDENTITY_UNAVAILABLE", "paper_ready": False,
                "native_receipts": []}
    return _observe_native_candidate(
        reader, store, candidates[0], command_id=command_id, pre_wire=pre_wire,
        update_market_clock=update_market_clock, confirm_settlement=confirm_settlement)


def _observe_native_candidate(reader, store, key, *, command_id=None, pre_wire=None,
                              update_market_clock=False, confirm_settlement=False):
    ticker, family, market, currency, settlement = key
    observation = {"paper_ready": False}
    if confirm_settlement:
        # Rotation advances even when the attempted key has invalid market data.
        observation["identity"] = list(key)
        observation["settlement_attested"] = False
    witnessed = {}
    try:
        # Require the EXISTING native wire receipt contract. An SDK cache,
        # synthetic Book/Current or pre-send HTTP counter does not establish
        # freshness. No extra REST retry is made to obtain this evidence.
        capture = getattr(reader, "capture_guarded_native", None)
        if not callable(capture):
            raise ValueError("PPI_DIRECT_NATIVE_WIRE_WITNESS_REQUIRED")
        endpoints = (("current",) if family in _PPI_REFERENCE_OBSERVED
                     else ("current", "book"))
        for endpoint in endpoints:
            if pre_wire is not None:
                pre_wire()
            witness = capture(endpoint, key, priority="DISCOVERY")
            receipt = witness.get("guard_wire_receipt") if isinstance(witness, dict) else None
            if (not isinstance(receipt, dict)
                    or receipt.get("schema") != "RC6_PPI_NATIVE_WIRE_RECEIPT_V1"
                    or receipt.get("endpoint") != endpoint
                    or receipt.get("http_method") != "GET"
                    or receipt.get("http_status_code") != 200
                    or receipt.get("adapter_send_invoked") is not True
                    or receipt.get("adapter_response_completed") is not True
                    or receipt.get("request_identity_3key") != [ticker, family, settlement]
                    or receipt.get("claimed_five_key") != list(key)
                    or not isinstance(receipt.get("raw_body_sha256"), str)
                    or len(receipt["raw_body_sha256"]) != 64
                    or any(c not in "0123456789abcdef" for c in receipt["raw_body_sha256"])):
                raise ValueError("PPI_DIRECT_NATIVE_WIRE_WITNESS_INVALID")
            # Evidence of an actual HTTP200 must survive even if the *next*
            # REST GET fails or the paired quote is stale. Do not attribute
            # success to a synthetic/current-only Book or imply READY.
            witnessed[endpoint] = witness
            payload = witness.get("native_payload")
            native_time = (payload.get("date") if isinstance(payload, dict)
                           else None)
            settlement_status, settlement_literal = native_ppi_response_settlement(payload)
            store.event("PPI_DIRECT_REST_NATIVE_WIRE_WITNESS",
                        f"command_id={command_id or 0};{ticker}:{family}:{settlement};"
                        f"identity5={ticker}:{family}:{market}:{currency}:{settlement};"
                        f"endpoint={endpoint};http_status=200;"
                        f"wire_received_at_utc={_safe_ppi_evidence_timestamp(receipt.get('received_at_utc'))};"
                        f"market_timestamp_utc={_safe_ppi_evidence_timestamp(native_time)};"
                        f"response_settlement_status={settlement_status};"
                        f"response_settlement_literal={settlement_literal};"
                        f"wire_sha256={receipt['raw_body_sha256']};paper_ready=false")
            if endpoint == "current" and confirm_settlement and len(endpoints) == 2:
                from rc6_ppi_native_request_receipt import SETTLEMENT_PAIR_MAX_SECONDS

                try:
                    trade_at = datetime.fromisoformat(native_time.replace("Z", "+00:00"))
                    age = (datetime.fromisoformat(now_iso()) - trade_at).total_seconds()
                    valid = 0 <= age <= SETTLEMENT_PAIR_MAX_SECONDS and D(payload["price"]) > 0
                except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
                    valid = False
                if not valid:
                    reason = "PPI_DISCOVERY_CURRENT_STALE_OR_INVALID"
                    store.event("PPI_DIRECT_REST_PROBE_HOLD", reason)
                    return {**observation, "status": "STALE_OR_INVALID", "reason": reason,
                            "native_receipts": list(witnessed)}
        if family in _PPI_REFERENCE_OBSERVED:
            # PPI SearchInstrument does not promise settlement, and funds/
            # money-market rates are not an equity two-sided order book.
            # Preserve the *actual* native Current receipt but do not insert
            # an executable Quote or infer NAV, TNA or a fund cutoff.
            payload = witnessed["current"].get("native_payload")
            try:
                if not isinstance(payload, dict):
                    raise ValueError("PPI_REFERENCE_CURRENT_PAYLOAD_INVALID")
                raw_at = payload.get("date")
                if not isinstance(raw_at, str) or not 10 <= len(raw_at) <= 60:
                    raise ValueError("PPI_REFERENCE_SOURCE_CLOCK_MISSING")
                mark_at = datetime.fromisoformat(raw_at.replace("Z", "+00:00"))
                if mark_at.tzinfo is None or mark_at.utcoffset() is None:
                    raise ValueError("PPI_REFERENCE_SOURCE_CLOCK_UNVERIFIED")
                age = (datetime.now(timezone.utc) - mark_at.astimezone(
                    timezone.utc)).total_seconds()
                price = Decimal(str(payload.get("price")))
                if (not 0 <= age <= 7 * 86400 or
                        not price.is_finite() or price <= 0):
                    raise ValueError("PPI_REFERENCE_SOURCE_STALE_OR_UNUSABLE")
            except (ValueError, TypeError, KeyError, OverflowError, ArithmeticError):
                store.event("PPI_DIRECT_REST_REFERENCE_HOLD",
                            "family=" + family + ";reason=REFERENCE_UNUSABLE")
                return {**observation, "status": "REFERENCE_UNUSABLE",
                        "native_receipts": list(witnessed)}
            status = _PPI_REFERENCE_OBSERVED[family]
            store.event("PPI_DIRECT_REST_REFERENCE_OBSERVED",
                        f"family={family};identity5={':'.join(key)};"
                        f"wire_sha256={witnessed['current']['guard_wire_receipt']['raw_body_sha256']};"
                        "basis=PPI_NATIVE_CURRENT_ONLY;paper_ready=false")
            return {**observation, "status": status, "identity": list(key),
                    "native_receipts": list(witnessed)}
        witnessed_current = witnessed["current"]
        witnessed_book = witnessed["book"]
        current = witnessed_current["native_payload"]
        book = witnessed_book["native_payload"]
        metadata = financial_catalog.lookup(store, ticker, family, settlement,
                                              market=market, currency=currency)
        quote = normalize_quote(ticker, family, settlement, current, book,
                                metadata=metadata, identity=key)
        # The exact PPI-primary catalog supplies Market/Currency even when
        # capability is not READY and lookup returns no tradeable contract.
        quote = replace(quote, market=market, currency=currency)
        quote.monetary_identity()  # reject any existing contract contradiction
        # HTTP200 on both endpoints proves wire reachability, not a usable
        # Current/Book market-data sample. Require an actual fresh Current
        # trade and a fresh two-sided Book with strictly positive size and a
        # non-crossed spread before labeling the *diagnostic* FRESH_OBSERVED.
        # This is still weaker than PIT/Book1/decision/Book2/costs/EXIT READY.
        if (quote.time_error(now_iso(), require_trade=True) or
                quote.last <= 0 or quote.bid <= 0 or quote.ask <= 0 or
                quote.bid_size <= 0 or quote.ask_size <= 0 or
                quote.bid > quote.ask):
            store.event("PPI_DIRECT_REST_PROBE_HOLD", "NATIVE_CURRENT_OR_BOOK_STALE_OR_INVALID")
            return {**observation, "status": "STALE_OR_INVALID",
                    "native_receipts": list(witnessed)}
        quote = replace(quote, opening_block_reason="PPI_DIRECT_REST_OBSERVE_ONLY")
        store.add_quote(quote)
        proof = witnessed_book.get("settlement_proof")
        if confirm_settlement and isinstance(proof, dict):
            try:
                same_pair = all(isinstance(proof.get(endpoint), dict)
                                and witnessed[endpoint]["guard_wire_receipt"].get("guard_budget_receipt_sha256")
                                and proof[endpoint].get("guard_sha256")
                                == witnessed[endpoint]["guard_wire_receipt"].get("guard_budget_receipt_sha256")
                                for endpoint in ("current", "book"))
                # Both signed references must correspond to this capture,
                # not another eligible Current/Book pair for the same key.
                confirmed = same_pair and financial_catalog.publish_native_settlement_receipt(
                    store, key, proof, now_iso())
                if confirmed:
                    observation["settlement_attested"] = True
                    store.event("PPI_NATIVE_SETTLEMENT_ATTESTED",
                                ":".join(key) + ";source=PPI_NATIVE_REQUEST_RECEIPT")
                    _record_scanner_current_sample(store, key, witnessed_current, "DISCOVERY")
            except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
                store.event("PPI_NATIVE_SETTLEMENT_PUBLISH_HOLD", type(exc).__name__)
        if update_market_clock:
            store.state(last_market_data_at=quote.observed_at)
        # Digest of the *actual* guarded GET body, never its raw JSON, URL
        # or broker credentials. Useful to reconcile with Deploy V2 evidence.
        store.event("PPI_DIRECT_REST_PROBE_OBSERVED",
                    f"{ticker}:{family}:{settlement}:read_only;"
                    f"current_wire_sha256={witnessed_current['guard_wire_receipt']['raw_body_sha256']};"
                    f"book_wire_sha256={witnessed_book['guard_wire_receipt']['raw_body_sha256']}")
        return {**observation, "status": "FRESH_OBSERVED", "identity": list(key),
                "native_receipts": list(witnessed)}
    except ValueError as error:
        if (str(error).startswith(("PPI_POSTCLOSE_", "PPI_OPEN_")) or
                str(error) == "PPI_SINGLE_SESSION_GLOBAL_UNVERIFIED"):
            store.event("PPI_DIRECT_REST_PROBE_HOLD", str(error))
            return {**observation, "status": "PRE_WIRE_GUARD_HOLD",
                    "reason": str(error), "native_receipts": list(witnessed)}
        reason = _scanner_ppi_error(error)
    except Exception as error:
        reason = _scanner_ppi_error(error)
    store.event("PPI_DIRECT_REST_PROBE_HOLD", reason)
    return {**observation, "status": "PROVIDER_OR_CONTRACT_HOLD",
            "reason": reason, "native_receipts": list(witnessed)}


def _discover_native_settlements(reader, store, *, slots, deadline, cursor, after, last_pulse):
    """Fill free scanner turns with guarded native reads during the same cycle."""
    exhausted = set()
    visited = set()
    planned = {}
    result = {"slots": slots, "attempted": 0, "fresh_pairs": 0, "attested": 0}

    def pre_wire():
        if STOP or time.monotonic() >= deadline or not _market_open():
            raise ValueError("PPI_OPEN_DISCOVERY_WINDOW_ELAPSED")
        if store.open_positions() or store.active_future_positions():
            raise ValueError("PPI_OPEN_EXIT_EXPOSURE_PRESENT")

    while (len(visited) < slots and len(exhausted) < len(PPI_DIAGNOSTIC_FAMILY_ROTATION)
           and not STOP and time.monotonic() < deadline):
        candidate_cursor = cursor
        family, cursor = _next_ppi_diagnostic_family(cursor)
        if family in exhausted:
            continue
        if family not in planned:
            previous = after.get(family)
            if previous is None:
                first = _ppi_direct_rest_probe_candidates(
                    store, family=family, after=previous, pending_settlement=True)
                if first and slots > 1:
                    follow = _ppi_rest_probe_keys(store, limit=slots - 1, family=family,
                                                  after=first[0], pending_settlement=True)
                    first.extend(key for key in follow if key != first[0])
                planned[family] = iter(first)
            else:
                planned[family] = iter(_ppi_rest_probe_keys(
                    store, limit=slots, family=family, after=previous, pending_settlement=True))
        key = next(planned[family], None)
        if key is None or key in visited:
            exhausted.add(family)
            continue
        observed = _observe_native_candidate(
            reader, store, key, pre_wire=pre_wire, update_market_clock=True,
            confirm_settlement=True)
        visited.add(key)
        status, reason = observed["status"], observed.get("reason")
        if reason in NATIVE_PROVIDER_BACKPRESSURE:
            # A genuine 429 spent one attempt. Local backpressure did not,
            # unless the Current half of this pair had already reached PPI.
            result["attempted"] += (bool(observed["native_receipts"])
                                    or reason in {"PPI_HTTP_429", "PPI_NATIVE_HTTP_429"})
            result["reason"] = reason
            return candidate_cursor, last_pulse, result
        if status != "PRE_WIRE_GUARD_HOLD" or observed["native_receipts"]:
            result["attempted"] += 1
            after[family] = key
            last_pulse = _pulse_observed_progress(store, last_pulse)
        result["fresh_pairs"] += status == "FRESH_OBSERVED"
        result["attested"] += observed.get("settlement_attested") is True
        if reason == "PPI_NATIVE_DEMAND_IDENTITY_DENIED":
            result.setdefault("identities_denied_by_gateway", []).append(list(key))
            continue
        if status == "PRE_WIRE_GUARD_HOLD" or (
                status == "PROVIDER_OR_CONTRACT_HOLD" and reason not in {
                    "PPI_INSTRUMENT_NOT_FOUND", "PPI_CATALOG_INDEPENDENT_AUTHORITY_UNVERIFIED",
                    "PPI_RESPONSE_IDENTITY_MISMATCH", "PPI_NATIVE_RECEIPT_CLOCK_INVALID"}):
            result["reason"] = reason or status
            break
    return cursor, last_pulse, result


_PPI_POSTCLOSE_COMMAND_PREFIX = "PPI_DIRECT_REST_POSTCLOSE_ONCE:"
_PPI_OPEN_COMMAND_PREFIX = "PPI_DIRECT_REST_OPEN_ONCE:"
_PPI_OPEN_FAMILIES = (
    "ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS",
    "OBLIGACIONES", "OPCIONES", "FUTUROS", "CAUCIONES", "FCI",
)


def _ppi_open_catalog_coverage(store):
    """Separate authoritative unique PPI identities from unresolved catalog.

    SQL aggregates the whole stored denominator. At most 10k small raw PPI
    records are then passed to the existing *pure* full five-key proof helper;
    a PPI_FIELD label alone is never counted as provider attestation. Neither
    this nor the separate REQUEST_CANDIDATE wire probe performs a provider GET.
    """
    try:
        with store.connect() as c:
            total = int(c.execute(
                "SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0])
            if not 0 <= total <= 1_000_000:
                return None
            rows = c.execute("""WITH attributed AS (
              SELECT f.instrument_type,f.settlement_source,
                     CASE WHEN json_valid(f.metadata_json)
                       THEN COALESCE(json_extract(f.metadata_json,'$._discovery_source'),'')
                       ELSE '' END AS discovery
                FROM financial_instrument_catalog f
            )
            SELECT instrument_type,COUNT(*) FROM attributed
             WHERE discovery='PPI_PRIMARY'
                OR (discovery='' AND settlement_source IN
                    ('PPI_FIELD','REQUEST_CANDIDATE'))
             GROUP BY instrument_type""").fetchall()
            candidates = c.execute("""WITH identity_groups AS (
                SELECT ticker,instrument_type,settlement,COUNT(*) AS rows_in_identity
                  FROM financial_instrument_catalog
                 GROUP BY ticker,instrument_type,settlement
            )
            SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement,
                   f.settlement_source,f.metadata_json
              FROM financial_instrument_catalog f JOIN identity_groups g
                ON f.ticker=g.ticker AND f.instrument_type=g.instrument_type
               AND f.settlement=g.settlement
             WHERE g.rows_in_identity=1
               AND f.status IN ('AVAILABLE','STALE')
               AND f.settlement_source='PPI_FIELD'
               AND f.market NOT IN ('','UNKNOWN')
               AND f.currency NOT IN ('','UNKNOWN')
               AND length(f.metadata_json)<=4096
               AND (CASE WHEN json_valid(f.metadata_json)
                         THEN json_extract(f.metadata_json,'$._discovery_source')
                         ELSE '' END)='PPI_PRIMARY'
             ORDER BY f.instrument_type,f.ticker,f.settlement
             LIMIT 10001""").fetchall()
        if len(candidates) > 10000:
            return None
        exact = dict.fromkeys(_PPI_OPEN_FAMILIES, 0)
        unverified = dict.fromkeys(_PPI_OPEN_FAMILIES, 0)
        counted = 0
        for family, count in rows:
            if family in unverified:
                unverified[family] += int(count)
                counted += int(count)
        for ticker, family, market, currency, settlement, source, raw_json in candidates:
            record = {"ticker": ticker, "instrument_type": family,
                      "market": market, "currency": currency,
                      "settlement": settlement, "settlement_source": source,
                      "metadata_json": raw_json}
            if (family in exact and
                    not financial_catalog.ppi_full_key_evidence_reason(record)):
                exact[family] += 1
                unverified[family] -= 1
        return {"enumerated_exact": exact, "unverified": unverified,
                "catalog_scope": "PPI_CLAIMED_ONLY",
                "outside_ppi_scope": total - counted}
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return None


def _ppi_open_global_session_evidence_gate():
    """Fail closed until *physical* PPI single-session custody is integrated.

    In the proposed PAPER Gateway code path scanner, EXIT and scalping attach
    to the single owner over AF_UNIX rather than creating their own reader.
    This is local custody evidence ONLY: compose still shares UID0/bound
    credentials and legacy entrypoints may authenticate independently.
    Scanner-local `metrics`, socket owner PID/generation, an environment flag,
    a DB command, or process-local budget lease cannot attest account-global
    exclusivity without independent host/process inventory and a physical
    owner-login witness. Neither is certified here.

    This deliberate hard HOLD is checked at OPEN admission and before every
    native Current/Book SEND. It may be replaced only alongside a separately
    reviewed shared-session owner with independent positive evidence; this
    code must never infer singleton status from the command issuer's JSON.
    """
    raise ValueError("PPI_SINGLE_SESSION_GLOBAL_UNVERIFIED")


def _ppi_open_evidence_gate(store, requested_day, *, now=None):
    """No OPEN diagnostic may compete with EXIT or leave PAPER/0 custody."""
    local = (now or datetime.now(TZ)).astimezone(TZ)
    minute = local.hour * 60 + local.minute
    if (requested_day != local.date().isoformat() or
            not _business_day(local.date()) or _market_phase(local) != "OPEN" or
            not (10 * 60 + 30 <= minute < 17 * 60)):
        raise ValueError("PPI_OPEN_COMMAND_EXPIRED_OR_SESSION_INVALID")
    if os.getenv("POROTA_PPI_DIRECT_REST_RECOVERY") != "1":
        raise ValueError("PPI_OPEN_RUNTIME_FLAG_NOT_ENABLED")
    with store.connect() as c:
        state = c.execute("""SELECT mode,real_orders_sent,ppi_auth
            FROM observer_state WHERE id=1""").fetchone()
    if (not state or tuple(state) != ("PRODUCTION_PAPER", 0, "OK") or
            type(state[1]) is not int):
        raise ValueError("PPI_OPEN_PAPER_ZERO_AUTH_NOT_ATTESTED")
    opened, invalid = store.exit_positions()
    if opened or invalid or store.active_future_positions():
        raise ValueError("PPI_OPEN_EXIT_EXPOSURE_PRESENT")
    with store.connect() as c:
        fci_open = c.execute("""SELECT 1 FROM paper_family_lifecycle
            WHERE family='FCI' AND state!='REDEEMED' LIMIT 1""").fetchone()
        caucion_open = c.execute("""SELECT 1 FROM paper_cauciones
            WHERE status NOT IN ('MATURED','CANCELLED_ADMIN')
               OR (status='MATURED' AND settled_at IS NULL)
               OR (status='CANCELLED_ADMIN' AND settled_at IS NOT NULL)
            LIMIT 1""").fetchone()
    if fci_open or caucion_open:
        raise ValueError("PPI_OPEN_EXIT_EXPOSURE_PRESENT")
    try:
        from bt_caucion_paper import CaucionBook
        CaucionBook(store).positions()
    except (ValueError, TypeError, sqlite3.Error, OSError):
        raise ValueError("PPI_OPEN_CAUCION_RECEIPT_UNVERIFIED") from None
    # A670 issuer is an independent witness, not a capability to bypass the
    # scanner's own pre-SEND guard: direct observer_commands writers exist.
    _ppi_open_global_session_evidence_gate()


def _run_ppi_open_command(store, reader, command_id, name, *, now=None):
    """One typed ten-family OPEN witness in the already authenticated scanner.

    At most one Current+Book pair per family; neither native HTTP200 nor a
    fresh quote grants simulation readiness, which requires the independent
    full PIT/Book1/decision/Book2/costs/EXIT admission evidence.
    """
    try:
        parts = name.split(":")
        if (len(parts) != 3 or parts[0] != _PPI_OPEN_COMMAND_PREFIX[:-1] or
                len(parts[1]) != 10 or
                date.fromisoformat(parts[1]).isoformat() != parts[1] or
                parts[2] != "ALL"):
            raise ValueError("PPI_OPEN_COMMAND_FORMAT_INVALID")
        _, requested_day, _ = parts
        with store.connect() as c:
            prior = c.execute("""SELECT 1 FROM observer_commands
                WHERE id<? AND command=? LIMIT 1""", (command_id, name)).fetchone()
            row = c.execute("""SELECT created_at,status FROM observer_commands
                WHERE id=? AND command=?""", (command_id, name)).fetchone()
        if prior:
            raise ValueError("PPI_OPEN_ALREADY_REQUESTED_NO_RETRY")
        if not row or row[1] != "RUNNING":
            raise ValueError("PPI_OPEN_COMMAND_CUSTODY_INVALID")
        issued_at = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
        local_now = (now or datetime.now(TZ)).astimezone(TZ)
        if issued_at.tzinfo is None or issued_at.utcoffset() is None:
            raise ValueError("PPI_OPEN_COMMAND_ISSUE_CLOCK_UNVERIFIED")
        if not -5 <= (local_now - issued_at).total_seconds() <= 600:
            raise ValueError("PPI_OPEN_COMMAND_ISSUE_TTL_EXPIRED")
        if reader is None:
            raise ValueError("PPI_OPEN_EXISTING_SCANNER_SESSION_UNAVAILABLE")
        metrics = getattr(reader, "metrics", None)
        if not isinstance(metrics, dict) or metrics.get("authenticated") is not True:
            raise ValueError("PPI_OPEN_EXISTING_SCANNER_AUTH_UNVERIFIED")
        if getattr(reader, "budget_enabled", False) is not True:
            raise ValueError("PPI_OPEN_SHARED_READ_BUDGET_UNVERIFIED")

        def pre_wire():
            wire_now = (now or datetime.now(TZ)).astimezone(TZ)
            if not -5 <= (wire_now - issued_at).total_seconds() <= 600:
                raise ValueError("PPI_OPEN_COMMAND_ISSUE_TTL_EXPIRED")
            current_metrics = getattr(reader, "metrics", None)
            if (not isinstance(current_metrics, dict) or
                    current_metrics.get("authenticated") is not True or
                    getattr(reader, "budget_enabled", False) is not True):
                raise ValueError("PPI_OPEN_SCANNER_SESSION_OR_BUDGET_LOST")
            _ppi_open_evidence_gate(store, requested_day, now=now)

        pre_wire()
        catalog_coverage = _ppi_open_catalog_coverage(store)
        if catalog_coverage is None:
            raise ValueError("PPI_OPEN_CATALOG_UNVERIFIED")
        catalog_counts = catalog_coverage["enumerated_exact"]
        statuses = dict.fromkeys(_PPI_OPEN_FAMILIES, "NOT_ATTEMPTED_ABORTED")
        coverage = {}
        for family in _PPI_OPEN_FAMILIES:
            n = catalog_counts[family] + catalog_coverage["unverified"][family]
            coverage[family] = {"enumerated_exact": catalog_counts[family],
                                "attempted": 0,
                                "native_pair_qa_pass": 0, "ready": 0,
                                "hold": n, "unattempted": n}
        abort = False
        witnessed = False
        for family in _PPI_OPEN_FAMILIES:
            try:
                pre_wire()
            except ValueError:
                statuses[family] = "PRE_WIRE_GUARD_HOLD"
                abort = True
                break
            if not (catalog_counts[family] + catalog_coverage["unverified"][family]):
                statuses[family] = "CATALOG_IDENTITY_UNAVAILABLE"
                continue
            result = _ppi_direct_rest_observe_only(
                reader, store, family=family, command_id=command_id,
                pre_wire=pre_wire)
            status = result.get("status")
            if result.get("paper_ready") is not False:
                raise ValueError("PPI_OPEN_UNEXPECTED_READINESS")
            outcome_receipts = (
                {_PPI_REFERENCE_OBSERVED[family]: ["current"], "REFERENCE_UNUSABLE": ["current"]}
                if family in _PPI_REFERENCE_OBSERVED else
                {"FRESH_OBSERVED": ["current", "book"], "STALE_OR_INVALID": ["current", "book"]}
            )
            if status not in outcome_receipts and status not in {
                "CATALOG_IDENTITY_UNAVAILABLE", "PROVIDER_OR_CONTRACT_HOLD", "PRE_WIRE_GUARD_HOLD"
            }:
                raise ValueError("PPI_OPEN_UNEXPECTED_PROBE_STATUS")
            receipts = result.get("native_receipts")
            if receipts not in ([], ["current"], ["current", "book"]):
                raise ValueError("PPI_OPEN_NATIVE_WIRE_EVIDENCE_INVALID")
            if status in outcome_receipts and receipts != outcome_receipts[status]:
                # A reference proves one Current reading. Only the market-book
                # families can prove a Current+Book pair.
                status = "PROVIDER_OR_CONTRACT_HOLD"
            statuses[family] = status
            attempted = int("current" in receipts)
            coverage[family]["attempted"] = attempted
            coverage[family]["unattempted"] -= attempted
            if status == "FRESH_OBSERVED" and receipts == ["current", "book"]:
                coverage[family]["native_pair_qa_pass"] = 1
            if status in outcome_receipts:
                witnessed = True
            if status in {"PROVIDER_OR_CONTRACT_HOLD", "PRE_WIRE_GUARD_HOLD"}:
                abort = True
                break
        report = {"schema": "RC6_PPI_OPEN_TEN_FAMILY_V1",
                  "day": requested_day, "paper_ready": False,
                  "order_authority": False,
                  "readiness_reason": "FULL_READINESS_NOT_EVIDENCED",
                  "unattempted_reason": "BOUNDED",
                  "statuses": statuses, "coverage": coverage,
                  "unverified": catalog_coverage["unverified"],
                  "catalog_scope": catalog_coverage["catalog_scope"],
                  "outside_ppi_scope": catalog_coverage["outside_ppi_scope"]}
        detail = json.dumps(report, separators=(",", ":"), sort_keys=True)
        if len(detail) > 2000:
            raise ValueError("PPI_OPEN_COVERAGE_RECEIPT_TOO_LARGE")
        _finish_command(store, command_id,
                        "HOLD" if abort or not witnessed else "EVIDENCE", detail)
    except (ValueError, TypeError, sqlite3.Error, RuntimeError, OSError) as error:
        reason = (str(error) if type(error) is ValueError and
                  (str(error).startswith("PPI_OPEN_") or
                   str(error) == "PPI_SINGLE_SESSION_GLOBAL_UNVERIFIED") else
                  "PPI_OPEN_GUARD_" + type(error).__name__.upper())
        _finish_command(store, command_id, "HOLD", reason)
    return reader


def _ppi_postclose_evidence_gate(store, requested_day, *, now=None):
    """Validate only a short observe-only GET window on the scanner's store.

    The scope is checked again before each endpoint; this never pauses the
    broker, changes a position or claims an EXIT/provider quota. Uncertainty
    rejects a diagnostic; it does not disable ordinary PAPER simulation.
    """
    local = (now or datetime.now(TZ)).astimezone(TZ)
    minute = local.hour * 60 + local.minute
    if (requested_day != local.date().isoformat() or
            not _business_day(local.date()) or _market_phase(local) != "CLOSED" or
            not 17 * 60 <= minute < 23 * 60):
        raise ValueError("PPI_POSTCLOSE_COMMAND_EXPIRED_OR_SESSION_INVALID")
    if os.getenv("POROTA_PPI_DIRECT_REST_RECOVERY") != "1":
        raise ValueError("PPI_DIRECT_REST_RUNTIME_FLAG_NOT_ENABLED")
    with store.connect() as c:
        state = c.execute("""SELECT mode,real_orders_sent,ppi_auth
            FROM observer_state WHERE id=1""").fetchone()
    if (not state or tuple(state) != ("PRODUCTION_PAPER", 0, "OK") or
            type(state[1]) is not int):
        raise ValueError("PPI_POSTCLOSE_PAPER_ZERO_AUTH_NOT_ATTESTED")
    opened, invalid = store.exit_positions()
    if opened or invalid or store.active_future_positions():
        raise ValueError("PPI_POSTCLOSE_SUPERVISABLE_EXPOSURE_PRESENT")
    # FCI/caucion positions live in independent PAPER ledgers; neither an
    # empty spot book nor zero futures proves there is no EXIT duty.
    # Missing schema is not evidence of zero exposure.
    with store.connect() as c:
        other_exposure = c.execute("""SELECT 1 FROM paper_family_lifecycle
            WHERE family='FCI' AND state!='REDEEMED' LIMIT 1""").fetchone()
        caucion_open = c.execute("""SELECT 1 FROM paper_cauciones
            WHERE status NOT IN ('MATURED','CANCELLED_ADMIN')
               OR (status='MATURED' AND settled_at IS NULL)
               OR (status='CANCELLED_ADMIN' AND settled_at IS NOT NULL)
            LIMIT 1""").fetchone()
    if other_exposure:
        raise ValueError("PPI_POSTCLOSE_FCI_EXPOSURE_PRESENT")
    if caucion_open:
        raise ValueError("PPI_POSTCLOSE_CAUCION_EXPOSURE_PRESENT")
    # Do not treat a raw CANCELLED_ADMIN label as proof of settlement.
    # The existing ledger projection verifies its immutable cancellation
    # receipt and all legacy fee restatement seals without any DDL/write.
    try:
        from bt_caucion_paper import CaucionBook
        CaucionBook(store).positions()
    except (ValueError, TypeError, sqlite3.Error, OSError):
        raise ValueError("PPI_POSTCLOSE_CAUCION_RECEIPT_UNVERIFIED") from None


def _run_ppi_postclose_command(store, reader, command_id, name, *, now=None):
    """Route one bounded family sample through the ALREADY logged-in reader.

    A crashed RUNNING command must remain a forensic partial/unknown outcome;
    a later identical request cannot silently repeat a completed Current.
    """
    try:
        parts = name.split(":")
        if (len(parts) != 3 or parts[0] != _PPI_POSTCLOSE_COMMAND_PREFIX[:-1]
                or len(parts[1]) != 10 or
                date.fromisoformat(parts[1]).isoformat() != parts[1]
                or parts[2] not in OPERATIONAL_FAMILIES):
            raise ValueError("PPI_POSTCLOSE_COMMAND_FORMAT_INVALID")
        _, requested_day, family = parts
        with store.connect() as c:
            prior = c.execute("""SELECT 1 FROM observer_commands
                WHERE id<? AND command=? LIMIT 1""", (command_id, name)).fetchone()
            row = c.execute("""SELECT created_at,status FROM observer_commands
                WHERE id=? AND command=?""", (command_id, name)).fetchone()
        if prior:
            raise ValueError("PPI_POSTCLOSE_ALREADY_REQUESTED_NO_RETRY")
        if not row or row[1] != "RUNNING":
            raise ValueError("PPI_POSTCLOSE_COMMAND_CUSTODY_INVALID")
        issued_at = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
        local_now = (now or datetime.now(TZ)).astimezone(TZ)
        if issued_at.tzinfo is None or issued_at.utcoffset() is None:
            raise ValueError("PPI_POSTCLOSE_COMMAND_ISSUE_CLOCK_UNVERIFIED")
        age_seconds = (local_now - issued_at).total_seconds()
        if not -5 <= age_seconds <= 600:
            raise ValueError("PPI_POSTCLOSE_COMMAND_ISSUE_TTL_EXPIRED")
        if reader is None:
            raise ValueError("PPI_POSTCLOSE_EXISTING_AUTH_SESSION_UNAVAILABLE")
        def pre_wire():
            wire_now = (now or datetime.now(TZ)).astimezone(TZ)
            if not -5 <= (wire_now - issued_at).total_seconds() <= 600:
                raise ValueError("PPI_POSTCLOSE_COMMAND_ISSUE_TTL_EXPIRED")
            _ppi_postclose_evidence_gate(store, requested_day, now=now)
        pre_wire()
        # Existing observe-only function, budget, broker-wire guard and
        # catalog identities. No ProductionMarketReader() or login_once().
        result = _ppi_direct_rest_observe_only(
            reader, store, family=family, command_id=command_id,
            pre_wire=pre_wire)
        if result.get("paper_ready") is not False:
            raise ValueError("PPI_POSTCLOSE_UNEXPECTED_READINESS")
        evidence_status = {"FRESH_OBSERVED", "STALE_OR_INVALID"}
        if family in _PPI_REFERENCE_OBSERVED:
            evidence_status.add(_PPI_REFERENCE_OBSERVED[family])
        status = ("EVIDENCE" if result.get("status") in evidence_status else "HOLD")
        detail = json.dumps({"command_id": command_id, "family": family,
                             "provider_status": result.get("status"),
                             "reason": result.get("reason"),
                             "paper_ready": False, "order_authority": False},
                            sort_keys=True)
        _finish_command(store, command_id, status, detail)
    except (ValueError, TypeError, sqlite3.Error, RuntimeError, OSError) as error:
        # A stable reason code is useful operationally; never log a raw SDK
        # payload or potentially secret-bearing exception to this command.
        reason = (str(error) if type(error) is ValueError and
                  str(error).startswith("PPI_") else
                  "PPI_POSTCLOSE_GUARD_" + type(error).__name__.upper())
        _finish_command(store, command_id, "HOLD", reason)
    return reader


def _active_symbols(store):
    """Compatibilidad: devuelve el primer lote, no el universo histórico."""
    return _eligible_symbols(store)[:ACTIVE_SYMBOL_LIMIT]


def _focus_coverage(store):
    """Diagnóstico del foco histórico de muestreo; no autoriza aperturas.

    Un ticker parecido no alcanza: tipo y liquidacion deben coincidir, y el
    catalogo normalizado debe declarar READY_PAPER_SPOT. El fallback legado se
    usa solo cuando aun no existe ningun registro normalizado.
    """
    configured = tuple(FOCUS_SYMBOLS)
    observed_by_ticker = {}
    ready = set()
    source = "PPI_FINANCIAL_CATALOG"
    with closing(store.connect()) as c:
        has_catalog = c.execute(
            "SELECT EXISTS(SELECT 1 FROM financial_instrument_catalog)"
        ).fetchone()[0]
        placeholders = ",".join("?" for _ in configured)
        tickers = tuple(value[0] for value in configured)
        if has_catalog:
            rows = c.execute(f"""SELECT ticker,instrument_type,settlement,status,capability
              FROM financial_instrument_catalog WHERE ticker IN ({placeholders})""",
              tickers).fetchall()
            for ticker, kind, settlement, status, capability in rows:
                identity = (ticker, kind, settlement)
                observed_by_ticker.setdefault(ticker, []).append(
                    {"identity": identity, "status": status, "capability": capability}
                )
                if status == "AVAILABLE" and capability == "READY_PAPER_SPOT":
                    ready.add(identity)
        else:
            source = "LEGACY_CANDIDATE_UNIVERSE"
            rows = c.execute(f"""SELECT ticker,instrument_type,settlement,status,can_simulate,detail
              FROM candidate_universe WHERE ticker IN ({placeholders})""",
              tickers).fetchall()
            for ticker, kind, settlement, status, can_simulate, detail in rows:
                identity = (ticker, kind, settlement)
                observed_by_ticker.setdefault(ticker, []).append(
                    {"identity": identity, "status": status, "capability": detail}
                )
                if status == "AVAILABLE" and int(can_simulate) == 1:
                    ready.add(identity)

    matched = tuple(value for value in configured if value in ready)
    missing = []
    for identity in configured:
        if identity in ready:
            continue
        candidates = observed_by_ticker.get(identity[0], [])
        if not candidates:
            reason = "NO_OBSERVADO_EN_CATALOGO"
        elif any(item["identity"] == identity for item in candidates):
            exact = next(item for item in candidates if item["identity"] == identity)
            reason = f"{exact['status']}:{exact['capability']}"
        else:
            actual = ",".join(
                f"{item['identity'][1]}/{item['identity'][2]}:{item['capability']}"
                for item in candidates[:4]
            )
            reason = "IDENTIDAD_DISTINTA:" + actual
        missing.append({"identity": identity, "reason": reason})

    count = len(matched)
    state = ("VERDE" if count == len(configured) else
             "AMARILLO" if count >= FOCUS_MINIMUM_FOR_OPENINGS else "ROJO")
    return {
        "state": state,
        "source": source,
        "configured_count": len(configured),
        "matched_count": count,
        "minimum_for_openings": FOCUS_MINIMUM_FOR_OPENINGS,
        "allow_new_openings": count >= FOCUS_MINIMUM_FOR_OPENINGS,
        "matched": matched,
        "missing": missing,
    }


def _exact_pit_ready_spot_requests(store):
    """Spot READY en catálogo y ledger PIT, sin elegir hermanos monetarios.

    La proyección es por identidad completa; un request PPI sin market/currency
    inequívocos queda fuera. No sustituye frescura, sesión, preopen ni el gate
    de contrato individual en la transacción PAPER.
    """
    try:
        with store.connect() as c:
            aliases = financial_catalog.scanner_diagnostic_aliases_sql(c)
            rows = c.execute(f"""WITH
                diagnostic_aliases AS ({aliases}),
                f_request AS (
                  SELECT f.ticker,f.instrument_type,f.settlement
                  FROM financial_instrument_catalog f LEFT JOIN diagnostic_aliases h
                    USING(ticker,instrument_type,market,currency,settlement)
                  WHERE f.instrument_type IN ('ACCIONES','CEDEARS','ETFS') AND h.ticker IS NULL
                  GROUP BY f.ticker,f.instrument_type,f.settlement
                  HAVING COUNT(*)=1),
                p_request AS (
                  SELECT p.ticker,p.instrument_type,p.settlement
                  FROM candidate_identity_v2 p LEFT JOIN diagnostic_aliases h
                    USING(ticker,instrument_type,market,currency,settlement)
                  WHERE p.instrument_type IN ('ACCIONES','CEDEARS','ETFS') AND h.ticker IS NULL
                  GROUP BY p.ticker,p.instrument_type,p.settlement
                  HAVING COUNT(*)=1)
                SELECT f.ticker,f.instrument_type,f.settlement
                FROM financial_instrument_catalog f
                JOIN candidate_identity_v2 p
                  USING(ticker,instrument_type,market,currency,settlement)
                JOIN f_request fr USING(ticker,instrument_type,settlement)
                JOIN p_request pr USING(ticker,instrument_type,settlement)
                WHERE f.status='AVAILABLE' AND f.capability='READY_PAPER_SPOT'
                  AND p.status='AVAILABLE' AND p.can_simulate=1
                ORDER BY f.instrument_type,f.ticker,f.settlement""").fetchall()
    except sqlite3.Error:
        # A missing/incomplete PIT ledger never falls back to ticker-only GO.
        return ()
    return tuple(tuple(row) for row in rows)


def _publish_focus_health(store, coverage, *, deferred=None):
    missing = "; ".join(
        f"{item['identity'][0]}={item['reason']}" for item in coverage["missing"]
    ) or "ninguno"
    detail = (
        f"Foco efectivo {coverage['matched_count']}/{coverage['configured_count']}; "
        f"meta observacional histórica {coverage['minimum_for_openings']}; "
        f"fuente {coverage['source']}; faltantes: {missing}. "
        f"Ingesta y cierres permanecen activos."
    )
    # En A248 un faltante de la lista histórica es aviso de muestreo, no un
    # fallo operativo ROJO ni una autorización/veto de nuevas entradas.
    advisory_state = "AMARILLO" if coverage["state"] == "ROJO" else coverage["state"]
    _health(store, "PAPER_FOCUS_COVERAGE", advisory_state, detail,
            "Catálogo normalizado", success=coverage["state"] == "VERDE", deferred=deferred)


def _iol_service_history(metrics, previous, checked_at):
    """Bound local timing samples by the scanner's own session and freshness window."""
    from bs_instrument_contracts import aware_datetime
    from rc6_dynamic_universe.iol_dispatch import DEFERRED
    from rc6_iol_intraday import FRESH_SECONDS

    try:
        owner = metrics["session_generation"]
        capacity = previous["iol_capacity_cycle"]
        receipt = previous["iol_scan_timings_ms"]
        if (not owner or metrics["provider"] != "IOL_REST" or metrics["authenticated"] is not True
                or metrics["trade_stream_state"] != "SUBSCRIBED" or capacity["generation"] != owner
                or capacity["authenticated"] is not True or capacity["subscribed"] is not True
                or capacity["rate_limited_attempts"] != metrics["rate_limited_attempts"]
                or receipt["generation"] != owner
                or previous["paper_family_scan"]["hold_reason"] not in (None, DEFERRED)):
            return []
        prior = previous["active_plan"]["iol_adaptive_batch"].get("recent_service", [])
        latest = {"at": receipt["measured_at"], "owner": owner,
                  **{k: receipt["stages"][k] for k in ("entry_work_ms", "position_work_ms")
                     if k in receipt["stages"]}}
        now = aware_datetime(checked_at)
        samples = []
        for row in [latest, *prior[:2]]:
            at = aware_datetime(row["at"])
            if (row["owner"] != owner or not 0 <= (now - at).total_seconds() <= FRESH_SECONDS
                    or samples and at >= aware_datetime(samples[-1]["at"])):
                break
            for kind in ("entry_work_ms", "position_work_ms"):
                if kind in row:
                    stage = row[kind]
                    if (type(stage["n"]) is not int or stage["n"] < 1
                            or not all(type(stage[k]) in (int, float) and math.isfinite(stage[k])
                                       for k in ("total", "p95"))
                            or not 0 < stage["p95"] <= stage["total"]):
                        return []
            samples.append(row)
        return samples
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return []


def _iol_service_window(cadence, setup, per_key, protected, samples):
    """Charge the observed local tail once per lane, preserving the wire floor for every read."""
    def service(kind, fallback):
        rows = [s[kind] for s in samples if kind in s]
        if not rows:
            return fallback, 0
        mean = max(per_key, sum(r["total"] for r in rows) / (1000 * sum(r["n"] for r in rows)))
        return mean, max(0, max(r["p95"] for r in rows) / 1000 - mean)

    ordinary, tail = service("entry_work_ms", per_key)
    position, position_tail = service("position_work_ms", ordinary)
    available = max(0, cadence - setup - (position_tail if protected else 0))
    pinned = min(protected, math.floor(available / position))
    room = max(0, available - protected * position - tail)
    return ordinary, pinned + math.floor(room / ordinary), {
        "position_ms_per_key": round(1000 * position, 3),
        "local_tail_ms": round(1000 * (tail + (position_tail if protected else 0)), 3),
    }


def _iol_batch_service(metrics, previous, checked_at, wire_seconds, calls, catalog_ms, *, samples=()):
    """Bound the next serial batch by measured provider and local service, in seconds."""
    from rc6_iol_intraday import FRESH_SECONDS
    from bs_instrument_contracts import aware_datetime

    from rc6_iol_market_gateway import ROLE_ENDPOINTS

    usage = metrics.get("wire_usage") or {}
    spacing = wire_seconds
    http_ms = usage.get("latency_ms_p95")
    if (type(usage.get("latency_sample_count")) is int and usage["latency_sample_count"] > 0
            and type(http_ms) in (int, float) and math.isfinite(http_ms) and http_ms > 0):
        wire_seconds = max(wire_seconds, http_ms / 1000)
    per_key, setup = calls * wire_seconds, catalog_ms / 1000
    # A slow scanner route can disappear below the combined p95 when
    # reference traffic dominates. Charge the serialized routes separately
    # without reducing either the owner's spacing or the existing estimate.
    routes = usage.get("latency_by_route_ms")
    if isinstance(routes, dict) and calls == len(ROLE_ENDPOINTS["scanner"]):
        services = []
        for endpoint in sorted(ROLE_ENDPOINTS["scanner"]):
            service = routes.get(f"scanner/{endpoint}")
            p95 = service.get("p95") if isinstance(service, dict) else None
            if (type(p95) in (int, float) and math.isfinite(p95) and p95 > 0
                    and type(service.get("n")) is int and service["n"] > 0):
                services.append(max(spacing, p95 / 1000))
            else:
                services.append(wire_seconds)
        per_key = max(per_key, sum(services))
    try:
        timing = previous["iol_scan_timings_ms"]
        age = (aware_datetime(checked_at) - aware_datetime(timing["measured_at"])).total_seconds()
        if (timing["generation"] == metrics["session_generation"] and 0 <= age <= FRESH_SECONDS):
            observed = timing["stages"]["dispatched_key_ms"]["p95"] / 1000
            dispatch_setup = timing.get("dispatch_setup", timing["readiness"]) / 1000
            if math.isfinite(observed) and observed > 0 and math.isfinite(dispatch_setup) and dispatch_setup >= 0:
                # Keep the legacy estimate until local entry work is measured.
                # A position-only round cannot size the next entry batch.
                if not any("entry_work_ms" in row for row in samples):
                    per_key = max(per_key, observed)
                setup = max(setup, dispatch_setup)
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return per_key, setup


def _iol_option_dependencies(catalog, exact, priorities):
    """Find exact ARS underlying reads for fresh option candidates in this lot."""
    from rc6_option_paper_strategy import iol_underlying_identity
    from rc6_byma_option_reference import (
        OPTION_LOT_BY_UNDERLYING_FAMILY, BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT,
    )

    dependencies = {}
    for key in priorities:
        if key[1] != "OPCIONES":
            continue
        record = catalog.get(key, {})
        spec = record.get("raw", {}).get("financial_contract_v17", {})
        underlying = spec.get("underlying") if isinstance(spec, dict) else None
        if not isinstance(underlying, str) or not underlying:
            continue
        # A T+1 dependency can use an existing observation slot only. It
        # cannot replace the immediate settlement in the option contract.
        parents = [(underlying, family, "BYMA", "ARS", term)
                   for term in (BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT, "A-24HS")
                   for family in OPTION_LOT_BY_UNDERLYING_FAMILY
                   if exact.get((underlying, family, term)) == (underlying, family, "BYMA", "ARS", term)]
        parent = iol_underlying_identity(underlying, parents)
        if parent:
            dependencies[(key[0], key[1], key[4])] = parent[0], parent[1], parent[4]
    return dependencies


def _cycle_plan(store, focus_candidates=None, *, include_legacy_summary=False, iol=False, iol_metrics=None,
                iol_trades=(), iol_confirmed=None):
    """Existing catalog/quote authority, with a durable feasible active basket."""
    from rc6_performance.scanner import sampling_plan
    catalog_error = None
    gateway_rejections = {}
    iol_keys = {}
    checked_at = now_iso()
    catalog_started, catalog_cpu = perf_counter(), process_time()
    try:
        if iol:
            from bs_instrument_contracts import aware_datetime
            from rc6_iol_market_gateway import iol_gateway_identities

            iol_keys = financial_catalog.iol_spot_catalog(
                store, now=aware_datetime(checked_at), include_contracts=True, scanner_plan=True)
            supported = iol_gateway_identities(iol_keys)
            identities = {(key[0], key[1], key[4]): key for key in iol_keys if key in supported}
            gateway_rejections = dict(Counter(key[1] for key in iol_keys if key not in supported))
        else:
            identities = _eligible_scanner_identities(store)
    except sqlite3.Error as exc:
        identities = {}
        catalog_error = getattr(exc, "sqlite_errorname", type(exc).__name__)
    catalog_ms = (perf_counter() - catalog_started) * 1000
    catalog_cpu_ms = (process_time() - catalog_cpu) * 1000
    exact = {request: key for request, key in identities.items() if key is not None}
    legacy_catalog = bool(identities) and not exact
    universe = list(identities if include_legacy_summary and legacy_catalog else exact)
    if iol:
        by_family = {}
        for request in universe:
            by_family.setdefault(request[1], []).append(request)
        universe = [request for batch in zip_longest(*by_family.values())
                    for request in batch if request is not None]
    positions = store.open_positions()
    opened = list(dict.fromkeys((p["symbol"], p["asset_class"], p["settlement"])
                                for p in positions))
    with closing(store.connect()) as c:
        row = c.execute("SELECT cursor_after,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1").fetchone()
    previous, previous_receipt = None, {}
    if row:
        try:
            text = row[1] or ""
            previous_receipt = json.loads(text[text.index("{"):])
            previous = previous_receipt.get("active_plan")
        except (ValueError, TypeError, AttributeError):
            pass
    eligible_total = len(universe)
    all_exact = exact
    dependencies = {}
    if iol:
        from rc6_dynamic_universe.iol_dispatch import family_rechecks, resume_fresh, trace_plan
        from rc6_dynamic_universe.iol_coverage import scanner_rotation, stream_priorities
        from rc6_iol_market_gateway import SCANNER_ASSET_TTL_SECONDS

        generation = iol_metrics.get("session_generation") if isinstance(iol_metrics, dict) else None
        pending = family_rechecks(previous, iol_keys, opened, at=checked_at, generation=generation,
                                  ttl=SCANNER_ASSET_TTL_SECONDS)
        if pending:
            exact = {request: key for request, key in exact.items() if key not in pending}
            universe = [request for request in universe if request in exact]
        priorities = stream_priorities(iol_trades, at=checked_at, confirmed=iol_confirmed)
        iol_trades, resumed = resume_fresh(iol_trades, priorities, previous_receipt, iol_metrics, at=checked_at)
    limit = ACTIVE_SYMBOL_LIMIT
    cadence = INTERVAL
    dispatch_limit = None
    adaptive_batch = None
    if iol:
        from iol_shadow_collector_rc6 import CollectionPolicy
        from rc6_iol_market_gateway import ROLE_ENDPOINTS, exit_scope_digest, scanner_exit_budget

        policy = CollectionPolicy()
        reported = iol_metrics.get("wire_budget") if isinstance(iol_metrics, dict) else None
        reported = reported if isinstance(reported, dict) else {}
        owner_budget = reported.get("capacity_per_minute")
        calls_per_minute = (owner_budget if type(owner_budget) is int and owner_budget > 0
                            else policy.max_calls_per_minute)
        wire_spacing = reported.get("min_interval_seconds", policy.min_interval_seconds)
        if type(wire_spacing) not in (int, float) or not math.isfinite(wire_spacing) or wire_spacing <= 0:
            wire_spacing = policy.min_interval_seconds
        scanner_calls = len(ROLE_ENDPOINTS["scanner"])
        # Size the minute's plan from all EXIT rounds. Live dispatch also
        # checks the Gateway's remaining room in the current rolling window.
        exit_calls, exit_proof = scanner_exit_budget(positions, iol_metrics)
        if not positions:
            # The SQLite book establishes this exact empty EXIT scope. Keep
            # the gateway's fallback reservation for its control reads.
            exit_proof = {"exit_scope_sha256": exit_scope_digest(()), "uncached_exit_calls": exit_calls}
        auth_reserve = reported.get("reserved_auth")
        auth_calls = auth_reserve if type(auth_reserve) is int and auth_reserve >= 1 else 1
        stream_status = iol_metrics.get("trade_coverage") if isinstance(iol_metrics, dict) else None
        # With elastic subscriptions, a live reader can have 600 ACKs and
        # zero permanently assigned positions. Count confirmed activity only.
        if isinstance(stream_status, dict) and any(
                type(stream_status.get(field)) is int and stream_status[field] > 0
                for field in ("continuous_subscribed", "live_subscribed")):
            cadence = min(cadence, IOL_CONTINUOUS_DISPATCH_SECONDS)
        batches_per_minute = math.ceil(60 / cadence)
        collector_slots = reported.get("collector_slots_per_minute", 0)
        if type(collector_slots) is not int or not 0 <= collector_slots <= calls_per_minute:
            collector_slots = 0
        available_calls = max(0, calls_per_minute - exit_calls - auth_calls - collector_slots)
        funded_reads = available_calls // scanner_calls
        if 0 < funded_reads < batches_per_minute:
            # One funded observation per minute must not round to zero in
            # each half-minute. The owner still admits every physical call.
            cadence = math.ceil(60 / funded_reads)
            batches_per_minute = math.ceil(60 / cadence)
        funded_limit = available_calls // (scanner_calls * batches_per_minute)
        adaptive = reported.get("rate_mode") == "AUTO"
        limit = min(len(universe), funded_limit) if adaptive else min(limit, funded_limit)
        current_room = reported.get("available_scanner", reported.get("available_non_exit"))
        if type(current_room) is int and current_room >= 0:
            dispatch_limit = min(limit, current_room // scanner_calls)
        seconds_per_key = scanner_calls * max(wire_spacing, 60 / calls_per_minute)
        if adaptive:
            fresh = {request for request, key in exact.items() if key in priorities}
            protected = set(opened)
            demand = len(protected | fresh)
            # One discovery turn inside, never above, the funded wire budget.
            requested = demand + int(len(exact) > demand)
            recent_service = _iol_service_history(iol_metrics, previous_receipt, checked_at)
            seconds_per_key, setup = _iol_batch_service(iol_metrics, previous_receipt, checked_at,
                seconds_per_key / scanner_calls, scanner_calls, catalog_ms, samples=recent_service)
            seconds_per_key, window, service = _iol_service_window(
                cadence, setup, seconds_per_key, len(protected), recent_service)
            dispatch_limit = min(dispatch_limit or 0, window, requested)
            adaptive_batch = {"funded_per_batch": limit, "window_slots": window,
                "fresh_candidates": len(fresh), "protected_positions": len(protected),
                "candidate_demand": demand, "ranking_rows": len(iol_trades),
                "requested_reads": requested, "requested_discovery": requested - demand,
                "rolling_slots": current_room // scanner_calls if type(current_room) is int and current_room >= 0 else None,
                "deferred_by_capacity": max(0, demand - dispatch_limit),
                "demand_by_family": dict(Counter(req[1] for req in protected | fresh)),
                "service_ms_per_key": round(1000 * seconds_per_key, 3),
                "recent_service": recent_service, **service,
                "setup_ms": round(1000 * setup, 3), "dispatch_limit": dispatch_limit}
        # The independent EXIT reader supervises the whole portfolio even when
        # existing positions exhaust the scanner's observation budget.
        opened = opened[:limit]
    else:
        seconds_per_key = 2 * PPI_CALL_BUDGET_SECONDS
    # Preserve historical focus ordering when starting a new IOL sampling plan.
    if iol:
        focus_candidates = (() if adaptive_batch is not None
                            else tuple(dict.fromkeys((*FOCUS_SYMBOLS, *exact))))
    focus = FOCUS_SYMBOLS if focus_candidates is None else focus_candidates
    plan_limit = min(limit, adaptive_batch["window_slots"]) if adaptive_batch is not None else limit
    cycle_seconds = cadence + max(plan_limit, len(opened)) * seconds_per_key
    budget = dict(limit=plan_limit, cycle_seconds=cycle_seconds, required_samples=SIGNAL_MIN_SAMPLES,
                  window_seconds=SIGNAL_WINDOW_MINUTES * 60)
    if adaptive_batch is not None:
        from rc6_performance.common import digest
        from rc6_dynamic_universe.iol_coverage import returning_pairs
        lookup = {identity: request for request, identity in exact.items()}
        returning = returning_pairs(iol_trades, iol_confirmed, iol_metrics, at=checked_at)
        budget.update(returning=[lookup[key] for key in returning if key in lookup],
                      active_requests=fresh | {lookup[key] for key in (iol_confirmed or {}) if key in lookup})
        # Suppressed retries are temporary. Keep the exact catalogue boundary
        # independent of those retries and of service/latency measurements.
        budget.update(continuity_scope=digest([generation, sorted(all_exact.values())]),
                      discovery_candidates=fresh - {
                          (key[0], key[1], key[4]) for event in iol_trades
                          if isinstance(event, dict) and event.get("scalping_span") is True
                          and isinstance((key := event.get("identity")), (tuple, list))
                          and len(key) == 5 and all(isinstance(part, str) for part in key)})
    symbols, before, after, plan = sampling_plan(
        universe, opened, focus, **budget, dispatch_limit=dispatch_limit,
        now=checked_at, cursor=row[0] if row else 0, previous=previous)
    if not iol and not catalog_error and not legacy_catalog:
        from rc6_dynamic_universe.promotion import capacity_controller_from_environment
        controller = capacity_controller_from_environment(store.path)
        if controller.state(checked_at)["status"] == "APPROVED_DYNAMIC":
            full_opened = [(p["symbol"], p["asset_class"], p["market"], p["currency"], p["settlement"])
                           for p in positions if p["asset_class"] in PAPER_SPOT_FAMILIES]
            selected = controller.selection("EQUITY_SPOT", symbols, opened=full_opened, as_of=checked_at)
            if selected["dynamic"]:
                try:
                    symbols, plan = _approved_equity_selection(store, selected, plan, exact)
                except sqlite3.Error as exc:
                    catalog_error = getattr(exc, "sqlite_errorname", type(exc).__name__)
    if catalog_error:
        symbols = tuple(opened)
        universe = []
        plan.update(catalog_status="CATALOG_READ_ERROR", catalog_error=catalog_error,
                    feasible=False, focus_feasible=False, opening_identities=[])
    elif legacy_catalog:
        plan.update(catalog_status="CATALOG_IDENTITY_UNVERIFIED",
                    feasible=False, focus_feasible=False, opening_identities=[])
    else:
        plan["catalog_status"] = "ELIGIBLE_INSTRUMENTS" if exact else "NO_ELIGIBLE_INSTRUMENTS"
    if iol:
        plan["iol_catalog_timings_ms"] = {"wall": round(catalog_ms, 3), "cpu": round(catalog_cpu_ms, 3)}
        if gateway_rejections:
            plan["iol_catalog_identity_rejections"] = {
                "reason": "IOL_GATEWAY_EXACT_IDENTITY_UNSUPPORTED",
                "by_family": gateway_rejections,
            }
        plan["cadence_seconds"] = cadence
        if dispatch_limit is not None:
            plan["iol_dispatch_limit"] = dispatch_limit
        if resumed:
            plan["iol_reconsidered"] = resumed
        if adaptive_batch is not None:
            plan["iol_adaptive_batch"] = adaptive_batch
            plan["iol_read_rotation"] = scanner_rotation(previous_receipt, generation)
            if not adaptive_batch["requested_discovery"]:
                plan["cold"] = []
            adaptive_batch["reserved_discovery"] = len(plan["cold"])
            # The feasible warm basket can already contain every catalog key,
            # leaving the model's reserved cold slot empty. Give unused room
            # to a fresh ranked key before ending this batch.
            live_requests = (lookup[key] for key in priorities if key in lookup)
            symbols = tuple(dict.fromkeys((*symbols, *live_requests)))[:dispatch_limit]
        plan["iol_rest_budget"] = {
            "calls_per_minute": calls_per_minute,
            "scanner_batch_limit": limit,
            "scanner_calls_per_instrument": scanner_calls,
            "batches_per_minute": batches_per_minute,
            "planned_exit_calls": exit_calls,
        }
        if auth_calls != 1:
            plan["iol_rest_budget"]["planned_auth_calls"] = auth_calls
        if collector_slots:
            plan["iol_rest_budget"]["planned_collector_calls"] = collector_slots
        if exit_proof:
            plan["iol_rest_budget"].update(exit_proof)
        if exact and not catalog_error:
            from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads

            dependencies = (_iol_option_dependencies(iol_keys, exact, priorities)
                            if adaptive_batch is not None and isinstance(iol_keys, Mapping) else {})
            prior_specialized = (previous or {}).get("iol_specialized_turn") or {}
            if (previous or {}).get("iol_read_rotation"):
                prior_specialized = {}  # New receipts advance on a started read, not on a plan.
            symbols = prioritize_ws_reads(symbols, plan, exact, opened, iol_trades,
                                          at=checked_at, confirmed=iol_confirmed,
                                          previous_specialized_family=prior_specialized.get("family"),
                                          option_underlyings=dependencies, returning=budget.get("returning", ()))
            if symbols:
                from rc6_dynamic_universe.iol_capacity import prioritize_paper_equities, read_paper_selection

                capacity, selection = read_paper_selection(store, iol_metrics, as_of=checked_at,
                                                           budget=plan["iol_rest_budget"])
                symbols, plan = prioritize_paper_equities(symbols, plan, exact, opened, capacity, selection,
                                                          as_of=checked_at)
                from rc6_dynamic_universe.iol_coverage import prioritize_funded_discovery
                symbols = prioritize_funded_discovery(symbols, plan)
            next_symbols, _, _, _ = sampling_plan(
                universe, opened, focus, **budget, now=checked_at, cursor=after, previous=plan)
            plan["next_iol_subscriptions"] = [exact[request] for request in next_symbols if request in exact]
    if "read_scopes" not in plan:
        plan["read_scopes"] = [
            {"request": request, "identity": exact[request], "priority": "DISCOVERY"}
            for request in symbols if request in exact and not catalog_error]
    if iol and all_exact and not catalog_error:
        from rc6_dynamic_universe.iol_coverage import coverage_feasibility, plan_stream_coverage
        from rc6_iol_intraday import FRESH_SECONDS
        from rc6_iol_trade_stream import MAX_TRADES

        priority_keys = [scope["identity"] for scope in plan["read_scopes"]]
        specialist = plan.get("iol_specialized_turn")
        if specialist and (dependency := dependencies.get(specialist["candidate"])):
            priority_keys.append(exact[dependency])
        # Keep the exact underlying in WS coverage even when
        # another family took this REST turn. It cannot grant an opening.
        if dependencies:
            parents = list(dict.fromkeys(exact[request] for request in dependencies.values()))
            priority_keys.extend(parents)
            plan["iol_option_parents"] = parents
        priority_keys.extend(plan.get("next_iol_subscriptions", []))
        prior_coverage = previous.get("iol_stream_coverage") if isinstance(previous, dict) else None
        coverage = plan_stream_coverage(all_exact.values(), priority_keys, prior_coverage, slots=MAX_TRADES,
            rest_budget={**plan["iol_rest_budget"], "scanner_batch_limit": plan_limit})
        coverage["dispatch"] = coverage_feasibility(coverage, cadence_seconds=cadence,
            freshness_seconds=FRESH_SECONDS, window_minutes=SIGNAL_WINDOW_MINUTES,
            required_samples=SIGNAL_MIN_SAMPLES)
        if isinstance(stream_status, dict):
            coverage["connection_status"] = stream_status
            eligible_rotation = stream_status.get("rotating_eligible")
            if type(eligible_rotation) is int and eligible_rotation > 0:
                # The Gateway rotates actual unassigned keys. The scanner's
                # local plan is a list of read hints, not the stream roster.
                verified = stream_status.get("rotating_last_full_acknowledged") == eligible_rotation
                measured = stream_status.get("rotating_last_full_seconds") if verified else None
                coverage["dispatch"].update(best_case_rotation_seconds=None,
                    observed_rotation_seconds=measured,
                    rotation_within_freshness=type(measured) is int and 0 < measured <= FRESH_SECONDS)
        plan["iol_stream_coverage"] = coverage
    if iol:
        trace_plan(plan, iol_keys, priorities, exact, symbols, pending, generation=generation, at=checked_at)
        if adaptive_batch is not None:
            # Only the dispatch receipt commits the cold cursor. A plan can
            # be deferred, interrupted or replaced by a fresher WS probe.
            if plan["cold"]:
                adaptive_batch.update(discovery_request=plan["cold"][0], proposed_cursor=after)
            after = before
        if plan.get("iol_equity_turns"):
            plan["iol_equity_owner"] = generation
    return symbols, eligible_total, before, after, plan


def _confirmed_discovery_cursor(plan, outcomes, fallback):
    batch = plan.get("iol_adaptive_batch")
    if not batch or not batch.get("discovery_request"):
        return fallback
    request = tuple(batch["discovery_request"])
    started = any(row.get("read_started") is True and row.get("priority") == "DISCOVERY"
                  and tuple(row["request"]) == request for row in outcomes)
    batch["discovery_started"] = started
    return batch["proposed_cursor"] if started else fallback


def _advance_iol_discovery(reader, coverage, *, active_plan=None, recent_rows=None):
    """Read the preceding slice after its dwell, then queue the next slice."""
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_dynamic_universe.iol_coverage import current_trade_receipts, follow_fresh_discovery, stream_batches
    from rc6_iol_market_gateway import PREPARE_TRADES_LIMIT
    from rc6_readonly_unix_transport import SharedFeedUnavailable
    from rc6_iol_intraday import FRESH_SECONDS

    states = {}
    previous = coverage.pop("previous_targets", ())
    if previous:
        # The predecessor remains subscribed until a new prepare() replaces
        # its slots. Capture after the dwell without a provider request.
        try:
            rows = []
            read = getattr(reader, "trade_coverage", None)
            if callable(read):
                for offset in range(0, len(previous), PREPARE_TRADES_LIMIT):
                    rows.extend(read(previous[offset:offset + PREPARE_TRADES_LIMIT]))
                states, coverage["observed_previous_slice"] = current_trade_receipts(
                    rows, at=now_iso(), max_age_seconds=FRESH_SECONDS)
            else:
                coverage["observation_hold_reason"] = "IOL_GATEWAY_COVERAGE_UNAVAILABLE"
        except (IOLRestError, SharedFeedUnavailable) as exc:
            coverage["observation_hold_reason"] = _scanner_iol_error(exc)
        except (TypeError, KeyError, ValueError):
            coverage["observation_hold_reason"] = "IOL_GATEWAY_COVERAGE_UNVERIFIED"
    recent = getattr(reader, "recent_trades", None)
    recent_received_at = {}
    if recent_rows is not None or callable(recent):
        try:
            rows = recent_rows if recent_rows is not None else recent(PREPARE_TRADES_LIMIT)
            candidates, report = current_trade_receipts(rows, at=now_iso(), max_age_seconds=FRESH_SECONDS)
            recent_received_at = {tuple(row["identity"]): row.get("received_at") for row in rows}
            coverage["recent_stream_activity"] = {name: report[name] for name in ("observed_at", "by_family")}
            states = {**candidates, **{key: state for key, state in states.items() if key not in candidates}}
        except (IOLRestError, SharedFeedUnavailable) as exc:
            coverage["recent_stream_hold_reason"] = _scanner_iol_error(exc)
        except (TypeError, KeyError, ValueError):
            coverage["recent_stream_hold_reason"] = "IOL_GATEWAY_COVERAGE_UNVERIFIED"
    followed = follow_fresh_discovery(active_plan, coverage, states, previous=previous)
    if followed and (received_at := recent_received_at.get(coverage["rest_followed_trade"])):
        coverage["followed_trade_received_at"] = received_at
    requested = stream_batches(coverage, PREPARE_TRADES_LIMIT)
    scheduled = 0
    for items in requested:
        try:
            scheduled += reader.prepare_trades(items)
        except ValueError:
            coverage["preparation_hold_reason"] = "IOL_GATEWAY_PREPARATION_UNVERIFIED"
            break
        except (IOLRestError, SharedFeedUnavailable) as exc:
            coverage["preparation_hold_reason"] = _scanner_iol_error(exc)
            # A lost connection is retried at the same cursor. A rejected
            # local scope is an explicit outcome for this slice.
            if str(exc) != "IOL_GATEWAY_IDENTITY_SCOPE_DENIED":
                break
    else:
        coverage["prepared"] = bool(requested)
    coverage["scheduled_subscriptions"] = scheduled
    return states, followed


def _iol_activity_order(symbols, plan, trades):
    """A fresh trade may advance an existing slot, never authorize a new one."""
    candidates = {tuple(row["identity"]) for row in trades}
    scopes = {tuple(row["request"]): row for row in plan.get("read_scopes", ())}
    hit = {request for request in symbols
           if tuple(scopes.get(request, {}).get("identity") or ()) in candidates}
    protected = set()
    if plan.get("iol_adaptive_batch"):
        opening = set(map(tuple, plan.get("opening_identities", ())))
        protected.update(request for request in opening if request in hit or
                         scopes.get(request, {}).get("priority") in {"WARM", "HOT", "STRATEGY_HOT"})
        protected.update(map(tuple, plan.get("iol_specialized_openings", ())))
        protected.update(map(tuple, plan.get("iol_paper_priorities", ())))
        specialized = plan.get("iol_specialized_turn") or {}
        for request in (plan.get("iol_mature_turn"), specialized.get("planned"), specialized.get("then")):
            if request:
                protected.add(tuple(request))

    def order(request):
        priority = scopes.get(request, {}).get("priority")
        reserved = request in protected
        return (priority != "OPENED_CRITICAL", not reserved,
                not reserved and request not in hit, not reserved and priority != "HOT")

    return tuple(sorted(symbols, key=order)), len(hit)


def _refresh_iol_trade_before_dispatch(reader, identity, state, trade_at, now):
    """Recheck missing or aged stream evidence just before spending REST budget."""
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_dynamic_universe.iol_coverage import current_trade_receipts
    from rc6_iol_intraday import FRESH_SECONDS
    from rc6_readonly_unix_transport import SharedFeedUnavailable

    if trade_at is not None and (now - trade_at).total_seconds() > FRESH_SECONDS:
        state = "TRADE_OUTSIDE_WINDOW"
    if state not in {"IOL_TRADE_SAMPLE_ABSENT", "TRADE_OUTSIDE_WINDOW"}:
        return None
    try:
        statuses, _ = current_trade_receipts(reader.trade_coverage((identity,)), at=now,
                                             max_age_seconds=FRESH_SECONDS)
    except (IOLRestError, SharedFeedUnavailable, AttributeError, ValueError, TypeError, KeyError):
        return state
    return statuses.get(identity, state)


def _wait_iol_activity(reader, plan, after, *, dispatch_started, metrics):
    """Wait locally for a new eligible business within the scheduled scan window."""
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_gateway import PREPARE_TRADES_LIMIT, TRADE_ACTIVITY_WAIT_MS
    from rc6_readonly_unix_transport import SharedFeedUnavailable

    cadence = plan.get("cadence_seconds", INTERVAL)
    deadline = dispatch_started + cadence
    opening = set(map(tuple, plan.get("opening_identities", ())))
    interests = tuple(dict.fromkeys(tuple(row["identity"]) for row in plan.get("read_scopes", ())
        if row.get("identity") and (row.get("priority") in {"WARM", "HOT", "STRATEGY_HOT"}
                                     or tuple(row["request"]) in opening)))[:PREPARE_TRADES_LIMIT]
    waiter = getattr(reader, "wait_trade_activity", None)
    budget = (metrics or {}).get("wire_budget", {})
    spacing = budget.get("min_interval_seconds")
    calls = plan.get("iol_rest_budget", {}).get("scanner_calls_per_instrument")
    if not interests or not callable(waiter) or type(spacing) not in (int, float) or spacing <= 0 or not calls:
        time.sleep(max(0, deadline - time.monotonic()))
        return after, ()
    # Advancing a batch does not spend its entire provider budget twice.
    earliest = dispatch_started + spacing * calls * max(1, len(plan.get("read_scopes", ())))
    pending = {}
    try:
        while not STOP:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if not pending:
                    after, trades = waiter(interests, after=after, wait_ms=0)
                    return after, tuple(trades)
                break
            if pending and time.monotonic() >= earliest:
                return after, tuple(pending.values())
            step = remaining if not pending else min(remaining, max(0, earliest - time.monotonic()))
            after, trades = waiter(interests, after=after,
                                   wait_ms=min(TRADE_ACTIVITY_WAIT_MS, max(1, int(step * 1000))))
            pending.update((tuple(row["identity"]), row) for row in trades)
    except (IOLRestError, SharedFeedUnavailable):
        time.sleep(max(0, deadline - time.monotonic()))
        return None, ()
    return after, tuple(pending.values())


def _approved_equity_selection(store, selected, baseline_plan, identities):
    """Reuse full-key readiness; financial ranking never becomes a BUY gate."""
    with store.connect() as c:
        rows = c.execute("""SELECT c.ticker,c.instrument_type,c.market,c.currency,c.settlement
            FROM financial_instrument_catalog c JOIN candidate_identity_v2 r
            USING(ticker,instrument_type,market,currency,settlement)
            WHERE c.status='AVAILABLE' AND r.status='AVAILABLE' AND r.can_simulate=1
              AND c.capability LIKE 'READY_PAPER%' AND c.instrument_type IN ('ACCIONES','CEDEARS','ETFS')""").fetchall()
    ready = set(map(tuple, rows)).intersection(identities.values())
    opened = set(selected["opened_priority"])
    keys = [tuple(k) for k in selected["selected"] if tuple(k) in ready or tuple(k) in opened]
    request = lambda k: (k[0], k[1], k[4])
    entry = [request(k) for k in keys if k in ready and k in selected["entry_identities"]]
    scope = []
    for k in keys:
        row = selected["rows"][k]
        priority = "OPENED_CRITICAL" if k in opened else {"HOT": "STRATEGY_HOT", "WARM": "WARM"}.get(row["state"], "DISCOVERY")
        scope.append({"request": request(k), "identity": k, "priority": priority})
    plan = dict(baseline_plan, schema="rc6.approved-dynamic-sampling.v1",
        configuration_fingerprint=selected["policy_state"]["fingerprint"],
        opening_identities=entry, feasible=True, focus_feasible=True,
        active_budget={"status": "FEASIBLE", "authority": "VERIFIED_OPEN_CAPACITY"},
        dynamic_selection=True, read_scopes=scope, cadence_seconds=selected["cadence_seconds"],
        approved_limit=selected["limit"], family_quota=False,
        deep_priority_authority="STRATEGY_TRADEABILITY_CAPACITY", catalog_effect="NONE")
    return tuple(dict.fromkeys(map(request, keys))), plan


def _cycle_symbols(store, focus_candidates=None):
    """Return the historical rotation summary, including legacy triples."""
    return _cycle_plan(store, focus_candidates, include_legacy_summary=True)[:4]


def _sampling_feasibility(selected_count, *, eligible_total=None, focus_count=None,
                          open_count=0):
    """Cota conservadora separada para foco y universo rotativo."""
    cycle_seconds = INTERVAL + max(0, selected_count) * 2 * PPI_CALL_BUDGET_SECONDS
    window_seconds = SIGNAL_WINDOW_MINUTES * 60
    capacity = int(window_seconds / max(cycle_seconds, 1))
    focus_count = selected_count if focus_count is None else max(0, focus_count)
    eligible_total = selected_count if eligible_total is None else max(0, eligible_total)
    rotation_slots = max(0, selected_count - max(0, open_count) - focus_count)
    rotation_pool = max(0, eligible_total - focus_count - max(0, open_count))
    rotation_turns = (math.ceil(rotation_pool / rotation_slots)
                      if rotation_pool and rotation_slots else None)
    rotation_capacity = (int(window_seconds / max(cycle_seconds * rotation_turns, 1))
                         if rotation_turns else 0)
    return {
        "feasible": (bool(focus_count) and capacity >= SIGNAL_MIN_SAMPLES and
                     (rotation_pool == 0 or rotation_capacity >= SIGNAL_MIN_SAMPLES)),
        "focus_feasible": bool(focus_count) and capacity >= SIGNAL_MIN_SAMPLES,
        "rotation_feasible": (rotation_pool == 0 or
                              (rotation_slots > 0 and rotation_capacity >= SIGNAL_MIN_SAMPLES)),
        "estimated_cycle_seconds": round(cycle_seconds, 2),
        "estimated_samples_per_window": capacity,
        "focus_count": focus_count,
        "focus_estimated_samples_per_window": capacity if focus_count else 0,
        "rotation_slots": rotation_slots,
        "rotation_pool": rotation_pool,
        "rotation_turns": rotation_turns,
        "rotation_estimated_samples_per_window": rotation_capacity,
        "required_samples": SIGNAL_MIN_SAMPLES,
        "window_minutes": SIGNAL_WINDOW_MINUTES,
    }


def _iol_sampling_feasibility(plan, selected_focus):
    """Report the same conservative budgets used to build the IOL basket.

    The recurring slots in the full-catalog model exclude pinned and cold
    turns. A temporary change in rolling room affects dispatch, not that model.
    Neither estimate certifies a trade, a fresh book or admission.
    """
    active = plan["active_budget"]
    full = plan.get("full_catalog_budget", {})
    wire = plan.get("iol_rest_budget", {})
    dispatch = plan.get("iol_stream_coverage", {}).get("dispatch", {})
    cycle = active.get("cycle_seconds")
    samples = active.get("estimated_samples_per_window")
    if cycle and not active.get("active_observable_requested") and plan.get("pinned"):
        # A pinned-only basket has no warm pool and is revisited each turn.
        samples = math.floor(active["window_seconds"] / cycle)
    full_feasible = (full.get("status") == "FEASIBLE"
                     and dispatch.get("rest_full_signal_window_possible") is True
                     and not plan.get("iol_family_rechecks"))
    return {
        "rotation_basis": "IOL_REST_PLAN",
        "estimated_cycle_seconds": round(cycle, 2) if cycle else None,
        "estimated_samples_per_window": samples,
        "focus_estimated_samples_per_window": samples if selected_focus else 0,
        "focus_count": selected_focus,
        "rotation_pool": full.get("active_observable_requested"),
        "rotation_slots": full.get("slots"),
        "rotation_turns": full.get("full_cycle_turns"),
        "rotation_estimated_samples_per_window": full.get("estimated_samples_per_window"),
        "required_samples": active.get("required_samples"),
        "window_minutes": dispatch.get("signal_window_minutes", SIGNAL_WINDOW_MINUTES),
        "dispatch_interval_seconds": plan.get("cadence_seconds"),
        "dispatch_limit": plan.get("iol_dispatch_limit"),
        "scanner_batch_limit": wire.get("scanner_batch_limit"),
        "planned_exit_calls": wire.get("planned_exit_calls"),
        "planned_auth_calls": wire.get("planned_auth_calls", 1) if wire else None,
        "planned_collector_calls": wire.get("planned_collector_calls", 0) if wire else None,
        "full_catalog_feasible": full_feasible,
        "rotation_feasible": full_feasible and dispatch.get("rotation_within_freshness") is True,
    }


def _economic_shadow_summary(store):
    """SQL projection for the whole ART day, including invalid evidence."""
    from rc6_fixed_income_paper_model import SCHEMA as native_fi_model
    today = datetime.now(TZ).date()
    start = datetime.combine(today, datetime.min.time(), tzinfo=TZ)
    end = start + timedelta(days=1)
    # Native receipts use JSON booleans. Never coerce malformed strings or
    # parse/transport complete decision payloads through the scanner.
    with store.connect() as c:
        row = c.execute("""
          WITH receipt AS MATERIALIZED (
            SELECT final_result,
              CASE WHEN NOT json_valid(detail_json) THEN 'invalid'
                   WHEN json_type(detail_json) != 'object' THEN 'invalid'
                   WHEN json_type(detail_json,'$.economics') IS NULL
                     THEN CASE WHEN final_result='OPENED_SIMULATED' THEN 'invalid' ELSE 'absent' END
                   WHEN json_type(detail_json,'$.economics') != 'object' THEN 'invalid'
                   WHEN json_type(detail_json,'$.economics.passed') IS NULL
                     THEN CASE WHEN final_result='OPENED_SIMULATED' THEN 'invalid' ELSE 'absent' END
                   WHEN json_type(detail_json,'$.economics.passed') IN ('true','false')
                     THEN json_type(detail_json,'$.economics.passed')
                   ELSE 'invalid' END AS verdict,
              CASE WHEN json_valid(detail_json) THEN
                       CASE WHEN json_extract(detail_json,'$.economics.paper_model')=? THEN 1 ELSE 0 END
                   ELSE 0 END AS fi_experiment
              FROM trade_gate_evaluations
              WHERE julianday(evaluated_at)>=julianday(?)
                AND julianday(evaluated_at)<julianday(?)
          )
          SELECT count(*) FILTER (WHERE verdict IN ('true','false')),
                 count(*) FILTER (WHERE verdict='true'),
                 count(*) FILTER (WHERE verdict='false'),
                 count(*) FILTER (WHERE verdict='false' AND final_result='OPENED_SIMULATED'),
                 count(*) FILTER (WHERE verdict='false' AND final_result='BLOCKED'),
                 count(*) FILTER (WHERE verdict='invalid'),
                 count(*) FILTER (WHERE verdict='true' AND fi_experiment=1)
          FROM receipt""", (native_fi_model, start.isoformat(), end.isoformat())).fetchone()
    result = dict(zip(("evaluated", "passed", "failed",
                       "opened_with_failure", "blocked_with_failure"), row[:5]))
    if row[5]:
        result["invalid_evidence"] = row[5]
    if row[6]:
        result["fi_experiment_passed"] = row[6]
    return result


def _publish_economic_shadow_health(store):
    summary = _economic_shadow_summary(store)
    binding = os.getenv("PAPER_ECONOMIC_GATE_MODE", "SHADOW").upper() == "BINDING"
    if not summary["evaluated"]:
        state = "AMARILLO"
        detail = "Sin señales BUY evaluadas hoy; esperando evidencia de rueda."
    elif summary["failed"]:
        state = ("ROJO" if binding and summary["opened_with_failure"] else
                 "VERDE" if binding else "AMARILLO")
        detail = (
            f"Evaluadas={summary['evaluated']}; aprueban={summary['passed']}; "
            f"fallan={summary['failed']}; abrieron simuladas pese al fallo="
            f"{summary['opened_with_failure']}; bloqueadas={summary['blocked_with_failure']}."
        )
    else:
        state = "VERDE"
        detail = f"Evaluadas={summary['evaluated']}; todas registraron aprobación del chequeo."
    if summary.get("fi_experiment_passed"):
        detail += (f" FI: {summary['fi_experiment_passed']} aprobaciones de experimento de liquidez; "
                   "no certifican edge ni pronóstico de ganancia.")
    if summary.get("invalid_evidence"):
        # An unknown receipt must not make the health projection green;
        # preserve RED if a known binding violation was found.
        if state != "ROJO":
            state = "AMARILLO"
        detail += f" Evidencia económica inválida={summary['invalid_evidence']}."
    detail += (" BINDING bloquea entradas que no cumplen la economía nativa del contrato PAPER; "
               "una autorización experimental no equivale a rentabilidad ni habilita dinero real." if binding else
               " SHADOW valida el pipeline; no demuestra rentabilidad ni habilita dinero real.")
    _health(store, "PAPER_ECONOMIC_GATE_SHADOW", state, detail,
            "Motor matemático Python", success=state == "VERDE")
    return summary


def _economic_health_tick(store, last_attempt, *, force=False, clock=time.monotonic):
    """The aggregate is a service check, never an admission or EXIT gate."""
    started = clock()
    if not force and last_attempt is not None and started - last_attempt < READINESS_CHECK_SECONDS:
        return last_attempt
    try:
        _publish_economic_shadow_health(store)
    except Exception as exc:
        # A transient SQL/diagnostic failure cannot interrupt the scanner or
        # generate a repeated busy-loop. An old success must not be redated.
        print("PAPER_ECONOMIC_HEALTH_DEFERRED", type(exc).__name__, file=sys.stderr, flush=True)
        try:
            _health(store, "PAPER_ECONOMIC_GATE_SHADOW", "AMARILLO",
                    "Resumen económico no verificado; próximo chequeo en cadencia normal.",
                    "Motor matemático Python", success=False)
        except Exception as health_exc:
            print("PAPER_ECONOMIC_HEALTH_STATUS_DEFERRED", type(health_exc).__name__,
                  file=sys.stderr, flush=True)
    return started


def _runtime_readiness(store, *, record_event=False, iol_metrics=None, iol_trades=(), iol_confirmed=None):
    """Distingue cobertura histórica, presupuesto de señales y PIT exacto."""
    focus = _focus_coverage(store)
    deferred = {}
    from rc6_iol_market_gateway import iol_primary_enabled
    iol = iol_primary_enabled()
    pit_ready = () if iol else _exact_pit_ready_spot_requests(store)
    ready_set = set(pit_ready)
    # El foco antiguo sólo influye el orden de lectura cuando también prueba
    # PIT/capacidad. No exige 4/8 ni vetará otro ticker exacto READY_PAPER.
    priority = tuple(dict.fromkeys(
        (*(tuple(key) for key in focus["matched"] if tuple(key) in ready_set),
         *pit_ready)))
    # IOL takes its portfolio snapshot inside _cycle_plan with the EXIT proof.
    open_count = len(store.open_positions()) if not iol else 0
    symbols, eligible_total, cursor_before, cursor_after, active_plan = _cycle_plan(
        store, focus_candidates=priority, iol=iol, iol_metrics=iol_metrics, iol_trades=iol_trades,
        iol_confirmed=iol_confirmed,
    )
    catalog_read_error = active_plan["catalog_status"] == "CATALOG_READ_ERROR"
    if iol or not active_plan.get("dynamic_selection"):
        _publish_focus_health(store, focus, deferred=deferred)
    if iol:
        # Static candidates may accumulate signals. Their exact market proof
        # and session GO still belong to the final broker admission.
        candidates = [tuple(key) for key in active_plan["opening_identities"]]
        focus = dict(focus, source="IOL_EXACT_CATALOG_AWAITING_LIVE_EVIDENCE",
                     matched=candidates, matched_count=len(candidates),
                     configured_count=len(symbols), allow_new_openings=False, state="AMARILLO",
                     missing=[])
    elif active_plan.get("dynamic_selection"):
        native_ready = list(active_plan["opening_identities"])
        focus = dict(focus, source="POINT_IN_TIME_TRADEABILITY_APPROVED_CAPACITY",
            matched=native_ready, matched_count=len(native_ready),
            configured_count=len(symbols), minimum_for_openings=1,
            allow_new_openings=bool(native_ready), state="VERDE" if native_ready else "AMARILLO",
            missing=[{"identity": symbol, "reason": "NATIVE_SIGNAL_WINDOW_NOT_READY"}
                for symbol in symbols if symbol not in native_ready])
        _publish_focus_health(store, focus, deferred=deferred)
    else:
        # Sólo la capacidad exacta de cada identidad seleccionada puede abrir
        # una señal Spot en fallback. El diagnóstico 4/8 ya no decide GO.
        selected_spot = [key for key in symbols if key[1] in PAPER_SPOT_FAMILIES]
        native_ready = [key for key in selected_spot if not catalog_read_error and key in ready_set]
        focus = dict(focus, source="POINT_IN_TIME_EXACT_SPOT_FALLBACK",
            matched=native_ready, matched_count=len(native_ready),
            configured_count=len(selected_spot), minimum_for_openings=1,
            allow_new_openings=bool(native_ready),
            state="VERDE" if native_ready else "AMARILLO",
            missing=[{"identity": key,
                      "reason": "CATALOG_READ_ERROR" if catalog_read_error else "PIT_SPOT_EXACT_NOT_READY"}
                     for key in selected_spot if key not in native_ready])
    matched_set = set(focus["matched"])
    selected_focus = sum(symbol in matched_set for symbol in symbols)
    # The plan can contain many more candidates than the batch. Preserve the
    # complete set for capacity decisions and count only selected requests here.
    if iol:
        pit_detail = (f"Solicitudes candidatas en el lote · {selected_focus}/{len(symbols)}. "
                      f"Candidatas del plan · {len(matched_set)}. Fuente {focus['source']}. "
                      "Cada apertura requiere evidencia vigente, contrato y riesgo por instrumento.")
    else:
        pit_detail = (f"Identidades Spot candidatas en lote: {focus['matched_count']}/{focus['configured_count']}; "
                      f"fuente {focus['source']}; cobertura histórica 4/8 sin veto; "
                      "sesión, fuente, contrato y riesgo siguen por instrumento.")
    _health(store, "PAPER_SPOT_PIT_READINESS", focus["state"], pit_detail,
            "Catálogo y candidate_identity_v2", success=not iol and bool(focus["matched"]), deferred=deferred)
    if iol:
        feasibility = _iol_sampling_feasibility(active_plan, selected_focus)
    else:
        feasibility = _sampling_feasibility(
            len(symbols), eligible_total=eligible_total,
            focus_count=selected_focus, open_count=open_count
        )
        feasibility["full_catalog_feasible"] = feasibility["rotation_feasible"]
        feasibility["rotation_feasible"] = (not catalog_read_error and
                                            active_plan["active_budget"]["status"] == "FEASIBLE")
    feasibility["active_plan"] = active_plan
    feasibility["feasible"] = active_plan["feasible"]
    feasibility["focus_feasible"] = active_plan["focus_feasible"]
    # api_health.detail is limited to 1,000 characters. Keep all scalar
    # feasibility measures intact, with the full plan in the cycle evidence.
    metrics_text = json.dumps({k: v for k, v in feasibility.items() if k != "active_plan"},
                              sort_keys=True, separators=(",", ":"))
    if not feasibility["feasible"]:
        reason = "CATALOG_READ_ERROR" if catalog_read_error else "SAMPLING_INFEASIBLE"
        if record_event:
            store.event(reason, json.dumps(feasibility, sort_keys=True))
        _health(store, "PAPER_SIGNAL_SAMPLING", "ROJO",
                reason + " " + metrics_text, "Runtime PAPER", deferred=deferred)
    else:
        _health(store, "PAPER_SIGNAL_SAMPLING", "VERDE",
                "Canasta activa con capacidad teórica suficiente; catálogo completo separado: " +
                metrics_text, "Runtime PAPER", success=True, deferred=deferred)
    rotation_state = "VERDE" if feasibility["rotation_feasible"] else "AMARILLO"
    _health(store, "PAPER_SIGNAL_ROTATION", rotation_state,
            "Factibilidad rotativa: " + metrics_text,
            "Runtime PAPER", success=rotation_state == "VERDE", deferred=deferred)
    return focus, symbols, eligible_total, cursor_before, cursor_after, feasibility


def _scanner_opening_capacity(request, *, focus, feasibility):
    """Presupuesto de señal + PIT Spot, nunca autorización de ejecución.

    El camino dinámico usa las identidades ya verificadas por la selección
    aprobada; el fallback sólo admite un Spot si el *mismo* request está PIT
    READY. El broker mantiene sus gates por identidad, sesión, riesgo y PAPER/0.
    """
    plan = feasibility["active_plan"]
    if plan.get("catalog_status") == "CATALOG_READ_ERROR":
        return False, "CATALOG_READ_ERROR"
    if not feasibility["feasible"]:
        return False, "SCANNER_INFEASIBLE"
    if (request not in {tuple(key) for key in plan["opening_identities"]}
            or ("iol_recurring_turns" in plan and request not in map(tuple, plan.get("pinned", ()))
                and request not in map(tuple, plan["iol_recurring_turns"]))):
        if any(tuple(row["request"]) == request and row["priority"] in {"HOT", "WARM", "STRATEGY_HOT"}
               for row in plan.get("read_scopes", ())):
            return False, "OBSERVATION_NO_SIGNAL_BUDGET"
        return False, "COLD_DISCOVERY_NO_SIGNAL_BUDGET"
    if request[1] in PAPER_SPOT_FAMILIES and request not in {
            tuple(key) for key in focus["matched"]}:
        return False, "PAPER_SPOT_EXACT_PIT_NOT_READY"
    return True, ""


def _scanner_quote_entry_options(request, *, focus, feasibility, confirmed_pair, cedear_window, pair=None,
                                 iol_session=False):
    from rc6_dynamic_universe.iol_coverage import SPECIALIZED_SCANNER_FAMILIES

    if iol_session:
        from rc6_paper_admission_gate import operator_pause_reason

        # This check is deliberately per quote, after the market observation
        # has been persisted. A missing or revoked rearm retains the canonical
        # NO_GO reason. Reopening is never authorized here: the broker still
        # enforces the full live release/session/contract gate at admission.
        # Do not suppress technical HOLD observations or cache a GO decision.
        reason = operator_pause_reason(datetime.now(TZ))
        if reason == "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM":
            return dict(allow_new_openings=False, opening_block_reason=reason,
                        evaluate_when_blocked=False, observation_only=False,
                        scanner_opening_block_reason=reason)

    allow_openings, reason = _scanner_opening_capacity(request, focus=focus, feasibility=feasibility)
    if (allow_openings and not confirmed_pair
            and request in map(tuple, feasibility["active_plan"].get("confirmed_warm", ()))):
        allow_openings, reason = False, "IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED"
    cedear_allowed, cedear_reason = cedear_window
    if not cedear_allowed:
        allow_openings, reason = False, cedear_reason
    plan = feasibility["active_plan"]
    no_signal_budget = reason in {"COLD_DISCOVERY_NO_SIGNAL_BUDGET", "OBSERVATION_NO_SIGNAL_BUDGET"}
    funded_observation = ((no_signal_budget or reason == "SCANNER_INFEASIBLE")
                          and request in map(tuple, plan.get("iol_signal_observation", ())))
    scanner_opening_block_reason = ""
    native_turn = request in map(tuple, plan.get("iol_specialized_openings", ()))
    if (funded_observation and confirmed_pair and native_turn and feasibility["feasible"]
            and request[1] in SPECIALIZED_SCANNER_FAMILIES):
        # Native models can evaluate the confirmed instrument in an existing
        # funded turn. The broker still owns GO, exact contract, risk and EXIT.
        allow_openings, reason, funded_observation = True, "", False
    elif (funded_observation and confirmed_pair and feasibility["feasible"]
          and no_signal_budget and plan.get("iol_equity_turns")):
        from rc6_dynamic_universe.iol_capacity import verified_equity_turn

        if verified_equity_turn(plan, request, pair, now_iso()):
            allow_openings, reason, funded_observation = True, "", False
    if funded_observation:
        scanner_opening_block_reason = reason
        reason = ("IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY" if confirmed_pair
                  else "IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED")
    return dict(
        allow_new_openings=allow_openings,
        opening_block_reason=reason,
        evaluate_when_blocked=(not allow_openings and not funded_observation and request in map(tuple, focus["matched"])),
        observation_only=funded_observation and confirmed_pair,
        scanner_opening_block_reason=scanner_opening_block_reason,
    )


def _scanner_pause_valuation_reuse(store, *, iol, checked_at):
    """Coalesce a duplicate mark only during NO_GO with no spot exposure.

    A complete, recent same-cut valuation plus an independently fresh clock is
    required. The existing controller cadence is 30s; if it has not produced
    a current cut, the scanner performs its normal valuation. This is a
    descriptive receipt, never an admission/EXIT readiness credential.
    """
    if not iol:
        return None
    from bs_instrument_contracts import CASH_CURRENCIES, aware_datetime
    from rc6_paper_admission_gate import operator_pause_reason

    if operator_pause_reason(checked_at) != "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM":
        return None
    try:
        with closing(store.connect()) as c, c:
            c.execute("BEGIN")
            # A scanner book can change the mark of an existing spot lot; in
            # that case keep the scanner's valuation with its current quotes.
            # Unknown statuses also fall back to full ledger reconciliation.
            if c.execute("""SELECT 1 FROM paper_positions
                         WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN') LIMIT 1""").fetchone():
                return None
            clock = c.execute("SELECT heartbeat_at,state FROM paper_supervisor_state WHERE id=1").fetchone()
            if not clock or clock[1] != "RUNNING" or not (
                    0 <= (checked_at - aware_datetime(clock[0])).total_seconds() <= 20):
                return None
            rows = []
            for currency in sorted(CASH_CURRENCIES):
                row = c.execute("""SELECT e.measured_at,q.measured_at,q.state,q.stale_positions,
                                            e.id,r.equity_id
                    FROM paper_equity_by_currency e
                    JOIN paper_equity_reconciliation r ON r.currency=e.currency
                    JOIN paper_valuation_quality q ON q.currency=e.currency
                    WHERE e.currency=? ORDER BY e.id DESC LIMIT 1""", (currency,)).fetchone()
                if (not row or row[0] != row[1] or row[2] != "CURRENT"
                        or row[3] != 0 or row[4] != row[5]
                        or not 0 <= (checked_at - aware_datetime(row[0])).total_seconds() <= 30):
                    return None
                rows.append(row[0])
            if len(set(rows)) != 1:
                return None
            return {"state": "REUSED_RECENT_COHERENT_FLAT_MARK_NO_GO", "measured_at": rows[0],
                    "checked_at": checked_at.isoformat(), "entry_authority": False}
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return None


def _scanner_gateway_dispatch_cost(metrics):
    """Bounded cumulative gateway IPC counters, no requests or identities."""
    from rc6_iol_market_gateway import _IPC_OPERATIONS

    ipc = metrics.get("local_ipc") if isinstance(metrics, dict) else None
    if not isinstance(ipc, dict) or ipc.get("scope") != "IPC_DISPATCH_THREAD_NOT_NATIVE_ROUTER_CPU":
        return None
    counters = ipc.get("dispatch_cost")
    if not isinstance(counters, dict):
        return None
    fields = ("calls", "wall_ms", "thread_cpu_ms", "max_wall_ms")
    result = {}
    for key in sorted(_IPC_OPERATIONS | {"other"}):
        value = counters.get(key)
        if isinstance(value, dict) and all(type(value.get(f)) is int and value[f] >= 0 for f in fields):
            result[key] = {f: value[f] for f in fields}
    return result


def _link_scanner_gates(store, outcomes):
    """Read only gates for fresh native BUYs. A gate approval is not a fill receipt."""
    buys = [row for row in outcomes if row.get("decision_state") == "RECORDED"
            and row.get("action") == "BUY" and row.get("decision_key")]
    if not buys:
        return
    for row in buys:
        row["gate_result"] = "NO_VERIFICADO"
    try:
        with closing(store.connect()) as db:
            db.execute("PRAGMA busy_timeout=50")
            db.execute("BEGIN")
            for row in buys:
                key = tuple(row["identity"])
                if (len(key) != 5 or row["decision_key"].split(":")[1:6]
                        != [key[0], key[1], key[4], key[3], key[2]]):
                    continue
                gate = db.execute("""SELECT g.id, g.evaluated_at, g.final_result, g.reason, g.paper_id,
                           CASE WHEN json_valid(g.detail_json) THEN json_extract(g.detail_json,'$.reason_code') END
                    FROM trade_gate_evaluations g JOIN paper_decisions d USING (decision_key)
                    WHERE g.decision_key=? AND g.symbol=? AND d.symbol=g.symbol AND d.action='BUY'
                      AND d.source='PRODUCTION_PAPER' AND d.decided_at=? AND g.evaluated_at=d.decided_at""",
                    (row["decision_key"], key[0], row["quote_at"])).fetchone()
                if gate is None:
                    continue
                gate_id, evaluated, result, reason, paper_id, gate_code = gate
                row.update(gate_id=gate_id, gate_at=evaluated, gate_result=result)
                if result == "BLOCKED":
                    row["gate_veto"] = next((code for code in (reason, gate_code) if isinstance(code, str)
                                              and re.fullmatch(r"[A-Z][A-Z0-9_]{1,127}", code)), "PAPER_GATE_BLOCKED")
                if result != "OPENED_SIMULATED" or not paper_id:
                    continue
                row.update(paper_id=paper_id, fill_state="NO_VERIFICADO")
                fills = db.execute("""SELECT f.id, f.filled_at FROM paper_fills f
                    JOIN paper_positions p USING (paper_id)
                    WHERE f.paper_id=? AND f.side='BUY_SIMULATED' AND f.source='PRODUCTION_PAPER'
                      AND p.source=f.source AND p.symbol=? AND p.asset_class=? AND p.market=?
                      AND p.currency=? AND p.settlement=? AND f.filled_at=p.opened_at LIMIT 2""",
                    (paper_id, *key)).fetchall()
                if len(fills) == 1:
                    row.update(fill_id=fills[0][0], filled_at=fills[0][1], fill_state="BUY_SIMULATED")
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        # Scanner evidence is supplemental. A missing link must stay unverified
        # without retrying a decision or altering the committed PAPER ledger.
        return


def _gemini_context(store, symbol):
    """Contexto compacto: historico PPI y fase BYMA, sin red adicional."""
    result = {"market_phase": _market_phase(), "source": "PPI_PRODUCTION_READ_ONLY"}
    try:
        with store.connect() as c:
            row = c.execute("""SELECT row_count,date_from,date_to,downloaded_at
              FROM production_history WHERE symbol=? ORDER BY downloaded_at DESC LIMIT 1""",
              (symbol,)).fetchone()
        if row:
            result["historical"] = dict(row)
    except Exception:
        pass
    return result


def _gemini_health(store, gate):
    try:
        result = gate.healthcheck()
        detail = f"Modelo {result['model']} disponible; contrato JSON correcto; porton critico activo."
        _health(store, "GEMINI_DECISION", "VERDE", detail, "Google Gemini", success=True)
        return True, detail
    except Exception as exc:
        detail = f"{type(exc).__name__}: {str(exc)[:500]}. Porton cerrado: no se abren posiciones paper."
        _health(store, "GEMINI_DECISION", "ROJO", detail, "Google Gemini")
        return False, detail


def _history_count(value, *, as_of=None, date_from=None, date_to=None):
    # El contrato documentado es una lista de OHLC/volumen. Una lista de
    # mensajes de error o claves anidadas no equivale a una serie financiera.
    from bs_instrument_contracts import aware_datetime, decimal_value
    at=aware_datetime(as_of or now_iso())
    seen=set()
    valid = 0
    for row in value if isinstance(value,list) else []:
        try:
            if not isinstance(row,dict):
                continue
            source_at=aware_datetime(row.get('date'))
            if source_at>at or source_at in seen:
                continue
            source_day=source_at.astimezone(TZ).date()
            if (date_from and source_day<date_from) or (date_to and source_day>date_to):
                continue
            prices={k:decimal_value(row.get(k),k,positive=True) for k in ('openingPrice','max','min','price')}
            decimal_value(row.get('volume'),'volume',nonnegative=True)
            if prices['min']<=min(prices['openingPrice'],prices['price'])<=max(prices['openingPrice'],prices['price'])<=prices['max']:
                valid+=1
                seen.add(source_at)
        except (ValueError,TypeError):
            continue
    return valid

def _history_batch_semantics(statuses):
    """Clasifica el lote sin descartar evidencia parcial válida.

    VALID_PAYLOAD es completo; PARTIAL conserva evidencia usable pero obliga
    a AMARILLO; EMPTY_OR_INVALID y ERROR son fallas duras. Cualquier estado
    desconocido falla cerrado para no maquillar degradación de históricos.
    """
    allowed = {"VALID_PAYLOAD", "PARTIAL", "EMPTY_OR_INVALID", "ERROR"}
    normalized = []
    for raw in statuses:
        status = str(raw).strip().upper()
        if status == "VALID_ROWS_WITH_REJECTIONS":
            status = "PARTIAL"
        if status not in allowed:
            raise ValueError(f"PPI_HISTORY_BATCH_UNKNOWN_STATUS:{raw}")
        normalized.append(status)
    full_valid = normalized.count("VALID_PAYLOAD")
    partial = normalized.count("PARTIAL")
    empty_invalid = normalized.count("EMPTY_OR_INVALID")
    errors = normalized.count("ERROR")
    usable = full_valid + partial
    hard_failures = empty_invalid + errors
    if normalized and full_valid == len(normalized):
        state = "VERDE"
    elif usable:
        state = "AMARILLO"
    else:
        state = "ROJO"
    return {
        "full_valid": full_valid,
        "partial_with_valid_evidence": partial,
        "empty_invalid": empty_invalid,
        "errors": errors,
        "usable": usable,
        "hard_failures": hard_failures,
        "state": state,
    }


def _historical_targets(store):
    """The whole exact-key PPI catalog, ordered by its own durable attempt.

    The old three-field caches remain diagnostic evidence. They cannot grant
    coverage or redirect a request to a different market or currency.
    """
    import cq_history_attempt_ledger_hf6 as history_ledger
    history_ledger.init_schema(store)
    with store.connect() as c:
        rows = c.execute("""SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement,
          (SELECT MAX(a.attempted_at) FROM history_attempt_ledger_v2 a
           WHERE a.symbol=f.ticker AND a.instrument_type=f.instrument_type
             AND a.settlement=f.settlement AND json_valid(a.metadata_json)
             AND json_extract(a.metadata_json,'$.market')=f.market
             AND json_extract(a.metadata_json,'$.currency')=f.currency) AS attempted_at
          FROM financial_instrument_catalog f
          WHERE f.status='AVAILABLE' AND f.market<>'UNKNOWN' AND f.currency<>'UNKNOWN'
            AND (f.capability LIKE 'READY_PAPER_%' OR f.instrument_type='INDICES')
            AND json_valid(f.metadata_json)
            AND COALESCE(json_extract(f.metadata_json,'$._discovery_source'),
                         json_extract(f.metadata_json,'$.raw._discovery_source'),'PPI_PRIMARY')='PPI_PRIMARY'
          ORDER BY attempted_at IS NOT NULL,attempted_at,f.instrument_type,f.ticker,
                   f.market,f.currency,f.settlement""").fetchall()
    return [tuple(row[:5]) for row in rows]


def _exact_history_target(store, target):
    if len(target)==5:
        symbol, family, market, currency, settlement=target
        metadata=financial_catalog.lookup(store,symbol,family,settlement,market=market,currency=currency)
    elif len(target)==3:
        # Compatibility callers must still resolve a unique complete catalog
        # identity; lookup refuses ambiguous monetary matches.
        symbol,family,settlement=target
        metadata=financial_catalog.lookup(store,symbol,family,settlement)
        market=(metadata or {}).get('market')
        currency=(metadata or {}).get('currency')
    else:
        return None
    if not metadata or not market or market=='UNKNOWN' or currency not in {'ARS','USD','USD_MEP','USD_CCL'}:
        return None
    return (symbol,family,market,currency,settlement),metadata


def _ppi_history_request_is_ambiguous(connection, identity):
    """PPI history accepts only ticker/family/term, never market or currency.

    A second known catalog identity for that request makes an unlabelled
    provider payload impossible to attribute to the requested exact series.
    The primary catalog key starts with ticker/family, so this read is bounded
    to one provider request and stops at its first conflicting identity.
    """
    symbol,family,market,currency,settlement=identity
    return connection.execute("""SELECT 1 FROM financial_instrument_catalog
      WHERE ticker=? AND instrument_type=? AND settlement=?
        AND (market<>? OR currency<>?) LIMIT 1""",
      (symbol,family,settlement,market,currency)).fetchone() is not None


def _history_cutoff_repair_complete() -> bool:
    try:
        from cv_history_store_adapter_hf6 import default_history_store
        with default_history_store().connect() as c:
            exists = c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rc6_history_cutoff_repair_runs'"
            ).fetchone()
            if not exists:
                return False
            row = c.execute(
                "SELECT state FROM rc6_history_cutoff_repair_runs WHERE cutoff=?",
                (HISTORY_CUTOFF.isoformat(),),
            ).fetchone()
            return bool(row and str(row[0]).upper() == "COMPLETE")
    except (sqlite3.Error, OSError):
        return False


def _history_end_date(now=None):
    now = now or datetime.now(TZ)
    if now.tzinfo is None or now.utcoffset() is None:
        return None
    now = now.astimezone(TZ)
    # Spot close at 17:00 does not imply published PPI EOD RAW evidence.
    if now < byma_eod_publication_floor(now):
        return None
    day = now.date()
    while day.year == BYMA_CALENDAR_AUDITED_YEAR and not _business_day(day):
        day -= timedelta(days=1)
    return day if day.year == BYMA_CALENDAR_AUDITED_YEAR else None


def _history_daily_session(now):
    day = _history_end_date(now)
    if day is not None and day > HISTORY_CUTOFF and day == now.astimezone(TZ).date():
        return day
    return None


def _history_repair_lock_path(history_store):
    return Path(history_store.path).parent / ".rc6-history-cutoff-repair.lock"


def _history_migration_blocked(store, reason):
    """Preserve the legacy dataset until a complete, reviewed copy is available."""
    store.event("HISTORY_V2_BLOCKED", reason)
    _health(store, "PPI_PRODUCTION_HISTORY", "AMARILLO",
            f"Historico V2 NO_VERIFICADO: {reason}; source preserved; readiness=NONE",
            "PPI_PRODUCTION_HISTORY")
    return 0


def _download_histories(reader, store, *, incremental_only=False, session_only=False):
    """Keep date-range recovery behind the annual cutoff and share its write lock."""
    if not session_only and not _history_cutoff_repair_complete():
        return 0
    from cv_history_store_adapter_hf6 import default_history_store
    history_store = default_history_store()
    lock_path = _history_repair_lock_path(history_store)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            store.event("HISTORY_V2_LOCKED", "La reparación histórica RC6 está activa; no se duplica la consulta.")
            if incremental_only:
                raise ValueError('HISTORY_RECOVERY_LOCK_HELD') from None
            return 0
        try:
            # HistoricalStore validates schema metadata directly in a bounded
            # read-only transaction when the database exceeds the private-copy
            # budget. A size-only veto here would also reject a *migrated*
            # database and cannot repair the legacy schema. Keep the scratch
            # limit for smaller sources; fail closed on the actual schema.
            try:
                return _download_histories_locked(reader, store, history_store,
                                                  incremental_only=incremental_only,
                                                  session_only=session_only)
            except ValueError as exc:
                if str(exc) in {"HISTORY_COPY_MIGRATION_REQUIRED",
                                "HISTORY_CLOSE_COPY_MIGRATION_REQUIRED",
                                "SOURCE_BYTE_BUDGET_EXHAUSTED"}:
                    _history_migration_blocked(store, str(exc))
                    if incremental_only:
                        raise
                    return 0
                raise
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _history_provider_instrument_type(metadata, canonical_family):
    """Use PPI's literal provider family only for the read-only history request.

    The canonical family remains authoritative inside Porota storage/readiness.
    This prevents aliases such as OBLIGACIONES -> ON from being sent back to
    PPI as if they were provider enum values.
    """
    raw = (metadata or {}).get("raw") if isinstance(metadata, dict) else {}
    provider = str((raw or {}).get("_provider_instrument_type") or "").strip().upper()
    return provider or str(canonical_family or "").strip().upper()


def _history_covered_target_count(connection, targets):
    """Count covered production-history identities inside the same target scope.

    The numerator and denominator must describe the same identity set. Legacy
    production_history may contain rows from older/wider scopes, so a global
    COUNT(*) can legitimately exceed the current target universe and must never
    be rendered as coverage.
    """
    target_keys = {
        (
            str(symbol or "").strip().upper(),
            str(instrument_type or "").strip().upper(),
            str(settlement or "").strip().upper(),
        )
        for symbol, instrument_type, settlement in targets
    }
    if not target_keys:
        return 0
    covered_keys = {
        (
            str(row[0] or "").strip().upper(),
            str(row[1] or "").strip().upper(),
            str(row[2] or "").strip().upper(),
        )
        for row in connection.execute(
            """SELECT symbol,instrument_type,settlement
               FROM production_history WHERE row_count>0"""
        )
    }
    return len(target_keys & covered_keys)


def _verified_ppi_eod_keys(history_store, exact_keys, session, at):
    """Find genuine same-session, five-key PPI RAW EOD publications.

    Request dates and historical coverage cannot substitute for the actual
    stored source, RAW basis and postclose version-known timestamp.
    """
    if at.tzinfo is None or at.utcoffset() is None:
        return set()
    now = at.astimezone(TZ)
    if now.date() != session:
        return set()
    floor = byma_eod_publication_floor(now)
    if now < floor:
        return set()
    from ct_ppi_history_salvage_hf6 import VERIFIED_PPI_HISTORY_CONTRACTS

    verified = set()
    with history_store.connect() as conn:
        for identity in dict.fromkeys(exact_keys):
            if len(identity) != 5:
                continue
            rows = conn.execute("""SELECT source,version_known_at,metadata_json
              FROM history_canonical_v2 WHERE symbol=? AND instrument_type=?
                AND market=? AND currency=? AND settlement=? AND date=?
                AND price_basis='RAW' AND adjustment_basis='RAW_NO_ADJUSTMENT' AND adjusted=0""",
                (*identity, session.isoformat())).fetchall()
            # Canonical full-key+date RAW identity is unique in the actual
            # schema. Any duplicate or missing record means no source proof.
            if len(rows) != 1 or rows[0][0] != "PPI_PRODUCTION_HISTORY":
                continue
            try:
                metadata = json.loads(rows[0][2])
                if (not isinstance(metadata, dict)
                        or metadata.get("history_quality") not in {"FULL_OHLC", "FULL_OHLCV"}
                        or metadata.get("provider_contract_id") not in VERIFIED_PPI_HISTORY_CONTRACTS):
                    continue
                known = datetime.fromisoformat(str(rows[0][1]).replace("Z", "+00:00"))
                if known.tzinfo and known.utcoffset() is not None and floor <= known <= now:
                    verified.add(identity)
            except (TypeError, ValueError):
                continue
    return verified


def _download_histories_locked(reader, store, history_store, *,
                               incremental_only=False, session_only=False):
    retention_now = datetime.now(TZ)
    end = _history_daily_session(retention_now) if session_only else _history_end_date()
    if end is None:
        return 0
    import ct_ppi_history_salvage_hf6 as history_salvage

    archive_without_contract = session_only and not history_salvage.VERIFIED_PPI_HISTORY_CONTRACTS
    if session_only:
        # The shared cutoff lock is held here. Persist the existing per-day
        # attempt before a GET so a restarted scanner cannot repeat the batch.
        if not _source_sync_due(store, "PPI_PRODUCTION_HISTORY", retention_now):
            return 0
        _sync_state(store, "PPI_PRODUCTION_HISTORY", "AMARILLO", 0,
                    f"session_requested={end.isoformat()}; HISTORY_SESSION_ATTEMPT_STARTED")
    from rc6_data_retention import bounded_daily_start
    import cu_history_store_v2_hf6 as history_v2
    import cq_history_attempt_ledger_hf6 as history_ledger
    history_v2.init_schema(history_store)
    history_ledger.init_schema(store)
    total, batch_statuses = 0, []
    archived_ohlcv = 0
    exact_targets, requests = [], []
    already_verified = 0
    for target in _historical_targets(store):
        resolved=_exact_history_target(store,target)
        if resolved is None:
            batch_statuses.append('ERROR')
            store.event('HISTORY_V2_ERROR',f'{target[0]}: HISTORY_FULL_IDENTITY_MISSING')
            continue
        identity,metadata=resolved
        if identity in exact_targets:
            continue
        exact_targets.append(identity)
        if session_only:
            requests.append((identity, end, end, metadata))
            if archive_without_contract and len(requests) >= HISTORY_BATCH_LIMIT:
                break
            continue
        symbol,family,market,currency,settlement=identity
        with history_store.connect() as c:
            row=c.execute("""SELECT MAX(date) FROM history_canonical_v2
              WHERE symbol=? AND instrument_type=? AND market=? AND currency=?
                AND settlement=? AND price_basis='RAW' AND adjustment_basis='RAW_NO_ADJUSTMENT'""",
              identity).fetchone()
        latest=str(row[0])[:10] if row and row[0] else None
        if incremental_only and not latest:
            # A post-close recovery cannot silently turn into an annual
            # bootstrap when an exact series has no canonical baseline.
            continue
        requested_start=(date.fromisoformat(latest)+timedelta(days=1)
                         if latest else end-timedelta(days=365))
        start=bounded_daily_start(requested_start,retention_now)
        if start<=end:
            request_end=min(end,start+timedelta(days=29)) if incremental_only else end
            requests.append((identity,start,request_end,metadata))
    if session_only and not archive_without_contract:
        verified = _verified_ppi_eod_keys(history_store, exact_targets, end, retention_now)
        requests = [request for request in requests if request[0] not in verified]
        already_verified = len(verified)

    from bl_candle_engine import canonical
    from fb_raw_evidence_exact_v1 import enabled as exact_enabled, archive_wrapper as archive_exact
    for identity,start,request_end,metadata in requests[:HISTORY_BATCH_LIMIT]:
        symbol,family,market,currency,settlement=identity
        attempted=now_iso()
        try:
            # Run only for the bounded scheduled batch. The existing attempt
            # ledger rotates rejected identities instead of retrying the same
            # ambiguous provider request every cycle.
            with store.connect() as c:
                if _ppi_history_request_is_ambiguous(c,identity):
                    raise ValueError('HISTORY_PROVIDER_IDENTITY_AMBIGUOUS')
            payload=reader.history(symbol,_history_provider_instrument_type(metadata,family),settlement,start,request_end)
            attempted=now_iso()
            row_key=canonical([list(identity),start.isoformat(),request_end.isoformat(),attempted])
            wrapper={'symbol':symbol,'asset_class':family,'market':market,'currency':currency,
                'settlement':settlement,'date_from':start.isoformat(),'date_to':request_end.isoformat(),
                'metadata':metadata,'payload_json':json.dumps(payload,ensure_ascii=False,default=str),
                'authority':'RAW_PROVIDER_EVIDENCE_ONLY'}
            if exact_enabled():
                archive_exact(row_key=row_key,wrapper=wrapper,recorded_at=attempted,quality='UNVALIDATED')
            else:
                from bl_candle_engine import archive_raw
                with store.connect() as c:
                    archive_raw(c,origin='PPI_HISTORY',row_key=row_key,payload=wrapper,
                        recorded_at=attempted,quality='UNVALIDATED')
            # Universal sink validation, atomic steps and its durable attempt
            # own accepted rows. Filtering a bad provider row here would hide it.
            result=history_salvage.ingest_ppi_payload(store,symbol=symbol,instrument_type=family,
                market=market,currency=currency,settlement=settlement,payload=payload,
                requested_from=start,requested_to=request_end,attempted_at=attempted,history_store=history_store)
            if archive_without_contract:
                # The archive and rejection ledger retain the evidence. The
                # ingest still requires a verified contract for canonical rows.
                archived_ohlcv += _history_count(payload,as_of=attempted,date_from=start,date_to=request_end)
            count=int(result['full_ohlc_rows'])
            status=result['storage_quality']
            total+=count
            batch_statuses.append(status)
            with store.connect() as c:
                # Retain the old diagnostic cache only when the three-field
                # identity is unique; production coverage never reads it.
                unique=c.execute("""SELECT COUNT(*) FROM financial_instrument_catalog
                  WHERE ticker=? AND instrument_type=? AND settlement=? AND status='AVAILABLE'""",
                  (symbol,family,settlement)).fetchone()[0]==1
                if unique:
                    c.execute('INSERT OR REPLACE INTO production_history_attempts VALUES(?,?,?,?,?,?,?)',
                        (symbol,family,settlement,attempted,status,count,'NON_BINDING_LEGACY_CACHE; canonical full identity in v2 ledger'))
                    if status=='VALID_PAYLOAD':
                        c.execute('INSERT OR REPLACE INTO production_history VALUES(?,?,?,?,?,?,?,?)',
                            (symbol,family,settlement,start.isoformat(),request_end.isoformat(),attempted,count,
                             json.dumps(payload,ensure_ascii=False,default=str)))
            store.event('HISTORY_V2_INGEST',f'{symbol}: accepted={count}; rejected={result["rejected_rows"]}; full_key={identity}; readiness=NONE')
        except Exception as exc:
            batch_statuses.append('ERROR')
            # The provider-key rejection is a fixed, safe diagnostic code;
            # arbitrary broker exceptions must never leak payloads or URLs.
            reason=('HISTORY_PROVIDER_IDENTITY_AMBIGUOUS'
                    if str(exc)=='HISTORY_PROVIDER_IDENTITY_AMBIGUOUS'
                    else type(exc).__name__)
            history_ledger.append_attempt(store,history_ledger.HistoryAttempt(
                symbol=symbol,instrument_type=family,settlement=settlement,source='PPI_PRODUCTION_HISTORY',
                attempted_at=attempted,state='ERROR',requested_from=start.isoformat(),requested_to=request_end.isoformat(),
                error_class=type(exc).__name__,detail=f'{reason}; retry follows durable full-key saga',
                metadata={'market':market,'currency':currency,'identity':list(identity),
                          'guard_reason':reason,'readiness_implication':'NONE'}))
            store.event('HISTORY_V2_ERROR',f'{symbol}: {reason}')
    # Certify only the bounded exact-key batch requested in this cycle.
    # Neither a requested end date nor global historical coverage proves EOD.
    batch_keys=[identity for identity,_,_,_ in requests[:HISTORY_BATCH_LIMIT]]
    with history_store.connect() as c:
        coverage=history_v2.coverage_inventory(
            c, batch_keys if session_only else exact_targets, as_of=now_iso(),
            consumer='PPI_HISTORY_INGEST_MONITOR',session=end.isoformat(),minimum_rows=30)
    exact_eod = 0
    if not archive_without_contract:
        exact_eod = len(_verified_ppi_eod_keys(history_store, batch_keys, end, datetime.now(TZ)))
    exact_required=len(batch_keys)
    current_session_verified=bool(exact_required and exact_eod==exact_required)
    semantics=_history_batch_semantics(batch_statuses)
    state=semantics['state']
    if not batch_statuses or archived_ohlcv:
        state='AMARILLO'
    if state=='VERDE' and not current_session_verified:
        state='AMARILLO'
    provenance = (f"HISTORY_PROVENANCE_UNVERIFIED; ohlcv_archivado_sin_certificar={archived_ohlcv}; "
                  if archive_without_contract else
                  "source_raw_provenance=OBSERVER_PPI_HISTORY_CANONICAL_V2_RAW_FULL_KEY; ")
    detail=(f"session={end.isoformat()}; "
        f"source_session_verified={end.isoformat()}:{exact_eod}/{exact_required}; "
        f"{provenance}"
        f"Lote aceptado={semantics['full_valid']}/{min(len(requests),HISTORY_BATCH_LIMIT)}; "
        f"parciales={semantics['partial_with_valid_evidence']}; errores={semantics['hard_failures']}; "
        f"cobertura exacta {coverage['covered']}/{coverage['denominator']}; "
        f"suficientes30={coverage['sufficient']}; faltantes={coverage['missing']}; "
        f"cohort={coverage['cohort_sha256']}; consumer={coverage['consumer']}; "
        f"cut={coverage['as_of']}; session_requested={coverage['session']}; readiness=NONE; "
        f"same_session_already_verified={already_verified}; "
        f"by_currency={json.dumps(coverage['by_currency'],sort_keys=True)}; "
        f"{total} filas FULL_OHLC válidas hasta {end.isoformat()}.")
    usable=bool(semantics['usable'] and current_session_verified and state=='VERDE')
    _sync_state(store,'PPI_PRODUCTION_HISTORY',state,total,detail,success=usable)
    _health(store,'PPI_PRODUCTION_HISTORY',state,detail,'PPI Producción',success=usable)
    return total


def _source_sync_due(store, source, now=None):
    """Use the *local* trading date for UTC-persisted source attempts.

    A UTC timestamp after 21:00 ART already starts the following UTC day.
    Comparing its literal YYYY-MM-DD to today in Argentina would trigger
    repeated catalog/history downloads on each CLOSED scanner cycle.
    """
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    today = now.astimezone(TZ).date()
    with store.connect() as connection:
        cursor = connection.execute("SELECT * FROM source_sync WHERE source=?", (source,))
        row = cursor.fetchone()
        receipt = dict(zip((column[0] for column in cursor.description), row)) if row else {}
    last_attempt = receipt.get("last_attempt_at")
    if not last_attempt:
        return True
    try:
        raw = str(last_attempt).strip()
        if len(raw) == 10:
            # Older local-day receipts predate the UTC timestamp format.
            attempted_date = date.fromisoformat(raw)
        else:
            attempt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            # Interpret legacy naive timestamps as local, never as the host's
            # possibly different OS timezone.
            if attempt.tzinfo is None:
                attempt = attempt.replace(tzinfo=TZ)
            attempted_local = attempt.astimezone(TZ)
            attempted_date = attempted_local.date()
            status = receipt.get("status")
            if status and source == "PPI_PRODUCTION_CATALOG" and attempted_date == today:
                if status == CATALOG_DEFERRED_STATUS:
                    # Any longer provider hold still applies at the gateway.
                    return (now - attempt).total_seconds() >= LOGIN_COOLDOWN_SECONDS
                if status == CATALOG_GATEWAY_DEFERRED_STATUS:
                    return (now - attempt).total_seconds() >= GATEWAY_LOCAL_ATTACH_RETRY_SECONDS
                if status == "ROJO":
                    # Unclassified failures, including older releases, can be
                    # revisited once after the same session closes.
                    close = now.astimezone(TZ).replace(
                        hour=MARKET_CLOSE_HOUR, minute=MARKET_CLOSE_MINUTE,
                        second=0, microsecond=0)
                    return attempted_local < close <= now
        # A future receipt or clock skew does not authorize a provider storm.
        return attempted_date < today
    except (ValueError, TypeError):
        # Corrupt receipts stay NO_VERIFICADO; do not retry every 5 seconds.
        return False


def _history_daily_sync_due(store, now=None):
    """The current session can advance independently of prior data gaps."""
    now = now or datetime.now(TZ)
    return (_history_daily_session(now) is not None
            and _source_sync_due(store, "PPI_PRODUCTION_HISTORY", now))


def _daily_sync_needed(store, now=None):
    """Trade-session sync only; never redownload Friday on a closed weekend."""
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    if not _business_day(now.astimezone(TZ).date()):
        return False
    return (
        _source_sync_due(store, "PPI_PRODUCTION_CATALOG", now)
        or _history_daily_sync_due(store, now)
    )


def _daily_sync(reader, store, now=None):
    """Return true when the scanner must drop its obsolete local reader."""
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    now = now.astimezone(TZ)
    # A CLOSED scanner may remain alive across weekends/holidays.  The
    # historical backfill has a separate explicit business-day admission.
    # Do not re-fetch the previous session's catalog/history just because a
    # non-trading calendar date changed.
    if not _business_day(now.date()):
        return
    catalog_due = _source_sync_due(store, "PPI_PRODUCTION_CATALOG", now)
    history_due = _history_daily_sync_due(store, now)
    if not catalog_due and not history_due:
        return
    try:
        catalog = _download_catalog(reader, store) if catalog_due else 0
        histories = _download_histories(reader, store, session_only=True) if history_due else 0
        store.event(
            "DAILY_READONLY_SYNC",
            f"{catalog} instrumentos; {histories} filas históricas; "
            f"catalog_due={catalog_due}; history_due={history_due}.",
        )
    except _CatalogGatewayDisconnected as exc:
        reader.close()
        store.event("PPI_GATEWAY_REATTACH_REQUIRED", str(exc))
        return True
    except Exception as exc:
        detail = f"{type(exc).__name__}: {str(exc)[:500]}"
        _sync_state(store, "PPI_PRODUCTION_DAILY_SYNC", "ROJO", 0, detail)
        store.event("DAILY_READONLY_SYNC_ERROR", detail)


def _background_ingest_due(store, now=None):
    """At most one historical attempt after the BYMA EOD publication floor."""
    now = now or datetime.now(TZ)
    if now.tzinfo is None or now.utcoffset() is None:
        return False
    local_now = now.astimezone(TZ)
    if not _business_day(local_now.date()):
        return False
    if local_now < byma_eod_publication_floor(local_now):
        return False
    with store.connect() as connection:
        source = connection.execute("""SELECT last_attempt_at FROM source_sync
          WHERE source='PPI_PRODUCTION_HISTORY'""").fetchone()
        background = connection.execute("""SELECT checked_at FROM api_health
          WHERE component='PPI_BACKGROUND_INGEST'""").fetchone()
    # A blocked history migration cannot advance source_sync. Its own health
    # timestamp still records the attempt, including a failed one, so CLOSED
    # does not retry and write another event every scanner poll (~5 seconds).
    for row in (source, background):
        if not row or not row[0]:
            continue
        try:
            last = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
            if last.tzinfo is None:
                last = last.replace(tzinfo=TZ)
            if last.astimezone(TZ).date() >= local_now.date():
                return False
        except (TypeError, ValueError):
            continue
    return True

def _background_ingest(reader, store, *, force=False):
    """Completa históricos una vez por rueda después del cierre; force no salta el límite."""
    if not _background_ingest_due(store):
        return None
    try:
        rows = _download_histories(reader, store, session_only=True)
        with store.connect() as connection:
            source = connection.execute("""SELECT status,detail FROM source_sync
              WHERE source='PPI_PRODUCTION_HISTORY'""").fetchone()
        state = str(source[0] if source else "AMARILLO")
        detail = (
            f"Lote histórico incremental completado: {rows} filas válidas; "
            f"próximo intento no antes de {BACKGROUND_INGEST_SECONDS // 3600} h. "
            f"resultado de origen={state}. No se consultaron cotizaciones ni "
            "libros fuera de rueda."
        )
        _health(store, "PPI_BACKGROUND_INGEST", state, detail,
                "PPI Producción / History", success=state == "VERDE")
        store.event("BACKGROUND_READONLY_INGEST", detail)
        return rows
    except Exception as exc:
        detail = f"{type(exc).__name__}: {str(exc)[:500]}"
        _health(store, "PPI_BACKGROUND_INGEST", "ROJO", detail,
                "PPI Producción / History")
        store.event("BACKGROUND_READONLY_INGEST_ERROR", detail)
        return None


def _run_command(store, reader, command, gemini_gate=None, login_interlock=None):
    from rc6_iol_market_gateway import iol_primary_enabled

    command_id, name = command
    if iol_primary_enabled() and (name == "LOGIN_AND_SYNC" or name.startswith(
            (_PPI_OPEN_COMMAND_PREFIX, _PPI_POSTCLOSE_COMMAND_PREFIX))):
        _finish_command(store, command_id, "NOT_APPLICABLE", "IOL_REST_PROFILE_PPI_COMMAND_RETIRED")
        return reader
    if name.startswith(_PPI_OPEN_COMMAND_PREFIX):
        return _run_ppi_open_command(store, reader, command_id, name)
    if name.startswith(_PPI_POSTCLOSE_COMMAND_PREFIX):
        return _run_ppi_postclose_command(store, reader, command_id, name)
    if name == "GEMINI_PREFLIGHT":
        if gemini_gate is None:
            detail = "IA intradiaria desactivada por política; no participa de decisiones PAPER."
            _finish_command(store, command_id, "NOT_APPLICABLE", detail)
            return reader
        ok, detail = _gemini_health(store, gemini_gate)
        _finish_command(store, command_id, "OK" if ok else "ERROR", detail)
        return reader
    if name != "LOGIN_AND_SYNC":
        _finish_command(store, command_id, "ERROR", "Comando no permitido.")
        return reader
    if reader is None and login_interlock is not None:
        # A caller-supplied manual interlock still gates diagnostic commands.
        # Normal scanner startup delegates the actual login reservation to
        # the gateway owner and passes no second scanner-local reservation.
        decision = login_interlock.reserve()
        if decision != "ALLOWED":
            _finish_command(store, command_id,
                            "COOLDOWN" if decision == "COOLDOWN" else "ERROR",
                            "PPI_LOGIN_INTERLOCK_" + decision)
            store.state(process_state="DEGRADED",
                        ppi_auth="COOLDOWN" if decision == "COOLDOWN" else "ERROR",
                        real_orders_sent=0, detail="Comando manual bloqueado por interlock.")
            return None
    try:
        if reader is None:
            from rc6_ppi_gateway_reader_adapter import connect_paper_gateway_reader
            reader = connect_paper_gateway_reader(store.path, consumer="scanner")
            store.event("PPI_GATEWAY_ATTACHED", "consumer=scanner_manual;no_sdk_login")
    except Exception as exc:
        detail = f"{type(exc).__name__}: {str(exc)[:500]}"
        _health(store, "PPI_PRODUCTION_AUTH", "ROJO", detail, "PPI Producción")
        _finish_command(store, command_id, "ERROR", detail)
        store.state(ppi_auth="ERROR", detail=f"Prueba manual falló: {detail}")
        if reader:
            reader.close()
        return None
    _health(store, "PPI_PRODUCTION_AUTH", "VERDE", "Login de solo lectura correcto.",
            "PPI Producción", success=True)
    store.state(ppi_auth="OK", detail="Login correcto; sincronizando configuración, catálogo e históricos.")
    problems = []
    if gemini_gate is not None:
        gemini_ok, gemini_detail = _gemini_health(store, gemini_gate)
        if not gemini_ok:
            problems.append("Gemini: " + gemini_detail[:120])
    try:
        catalog = _download_catalog(reader, store)
    except _CatalogGatewayDisconnected as exc:
        reader.close()
        reason = str(exc)
        store.event("PPI_GATEWAY_REATTACH_REQUIRED", reason)
        _finish_command(store, command_id, "PARTIAL", reason)
        store.state(ppi_auth="ERROR", detail=reason)
        return None
    except Exception as exc:
        catalog = 0
        problems.append(f"catálogo: {type(exc).__name__}")
        _sync_state(store, "PPI_PRODUCTION_CATALOG", "ROJO", 0, str(exc)[:500])
    try:
        histories = _download_histories(reader, store)
    except Exception as exc:
        histories = 0
        problems.append(f"históricos: {type(exc).__name__}")
        _sync_state(store, "PPI_PRODUCTION_HISTORY", "ROJO", 0, str(exc)[:500])
    suffix = ("; advertencias: " + ", ".join(problems)) if problems else ""
    result = (f"Login correcto; {catalog} instrumentos y {histories} filas históricas "
              f"descargadas{suffix}. Fuera de rueda no se ejecutó la estrategia.")
    _finish_command(store, command_id, "PARTIAL" if problems else "OK", result)
    store.state(detail=result)
    return reader


def _announce_phase(store, previous, current):
    """Aviso idempotente por transición; nunca confunde arranque con rueda."""
    if previous is None or previous == current:
        return
    messages = {
        "PREOPEN": ("🟡 POROTA — PREAPERTURA",
                    "Login e ingesta activos. Cero evaluaciones y cero operaciones."),
        "OPEN": ("🟢 POROTA — RUEDA ABIERTA",
                 "Motor Python evaluando. Operaciones 100% simuladas. Órdenes reales: NINGUNA."),
        "CLOSED": ("🌙 POROTA — RUEDA CERRADA",
                   "Estrategia detenida. Ingesta histórica y dashboard continúan activos."),
    }
    if current not in messages:
        return
    from bn_telegram_bus import enqueue
    from rc6_iol_market_gateway import iol_primary_enabled
    title, detail = messages[current]
    at = now_iso()
    local_at = datetime.fromisoformat(at).astimezone(TZ)
    local_day = local_at.date().isoformat()
    try:
        if iol_primary_enabled():
            if current == "OPEN":
                from rc6_paper_admission_gate import paper_admission_check

                admission = paper_admission_check(now=local_at)
                status = "GO" if admission.allowed else "HOLD"
                clock = (admission.receipt_at or local_at).astimezone(TZ).strftime("%H:%M:%S ART")
                detail = f"Rueda abierta. Admisión PAPER {status} · {admission.reason} · {clock}."
            else:
                detail = {"PREOPEN": "Preapertura IOL. La admisión PAPER requiere evidencia de rueda.",
                          "CLOSED": "Rueda cerrada. Se conservan históricos y dashboard."}[current]
        with store.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            enqueue(c, f"session-phase:{current}:{local_day}", "SESSION_PHASE",
                    f"{title}\n{detail}\n{at}", at, priority=15)
    except Exception as exc:
        store.event("PHASE_NOTICE_ERROR", f"{current}: {type(exc).__name__}")


def _pulse_observed_progress(store, last_pulse, *, monotonic_now=None):
    """Beat only after a completed scanner stage, at most once per 25 seconds.

    A blocked provider call cannot refresh this pulse. The existing cycle
    metrics still distinguish a completed cycle from per-symbol progress.
    """
    instant = time.monotonic() if monotonic_now is None else monotonic_now
    if instant - last_pulse < 25:
        return last_pulse
    store.state(heartbeat_at=now_iso(), real_orders_sent=0)
    return instant


def _deferred_scanner_metric(stage, values, exc):
    # The service journal preserves a redacted header even if SQLite cannot
    # accept the cycle row. It is never ingested as usable capacity.
    header = {}
    if stage == "UNIVERSE":
        header = dict(zip(("started_at", "finished_at", "eligible", "selected", "ok", "failed"), values[:6]))
    print(json.dumps({"event": "SCANNER_METRICS_DEFERRED", "stage": stage, **header,
                      "sqlite_errorcode": exc.sqlite_errorcode,
                      "sqlite_errorname": getattr(exc, "sqlite_errorname", None),
                      "observed_at": now_iso(), "persisted": False}),
          file=sys.stderr, flush=True)
    return False


def _deferred_heartbeat(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    if type(code) is not int or code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return False
    print(json.dumps({"event": "SCANNER_HEARTBEAT_DEFERRED", "sqlite_errorcode": code,
                      "observed_at": now_iso(), "persisted": False}),
          file=sys.stderr, flush=True)
    return True


@contextmanager
def _scanner_cycle_writer(store, heartbeat, *, receipt=None):
    # Only an unsuccessful acquisition may be deferred. Never swallow an
    # exception from a savepoint, counter guard, commit, or rollback.
    from contextlib import ExitStack
    with ExitStack() as stack:
        try:
            writer = stack.enter_context(store._state_transaction(**heartbeat))
        except sqlite3.OperationalError as exc:
            if not _deferred_heartbeat(exc):
                raise
            if receipt is not None:
                _deferred_scanner_metric("UNIVERSE", receipt, exc)
            writer = None
        yield writer


def _resume_scanner_heartbeat(store):
    # Record a new degraded state before any next scan. The missed cycle
    # remains missing, and neither its business effects nor health are replayed.
    pulse = dict(process_state="DEGRADED", heartbeat_at=now_iso(), real_orders_sent=0,
                 detail="SQLite disponible. Ciclo anterior sin comprobante.")
    with _scanner_cycle_writer(store, pulse) as c:
        return c is not None


def _write_scanner_metrics(store, stage, values, *, heartbeat=None):
    """Persist optional telemetry without making contention fatal to scanning.

    Trading writes never use this path. Return True for a saved metric, False
    for deferred optional metrics and None for a missed mandatory heartbeat.
    Only the latter suspends the scan loop pending a fresh guarded pulse.
    """
    statements = {
        "SYMBOL": """INSERT INTO symbol_cycle_metrics
          (cycle_started_at,symbol,latency_ms,state,detail) VALUES(?,?,?,?,?)""",
        "UNIVERSE": """INSERT INTO universe_cycle_metrics
          (started_at,finished_at,eligible_total,selected_count,successful_count,
           failed_count,duration_seconds,cursor_before,cursor_after,recommended_limit,detail)
          VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
    }
    statement = statements[stage]

    def persist(c):
        c.execute(statement, values)
        if stage == "UNIVERSE":
            c.execute("""DELETE FROM symbol_cycle_metrics WHERE id <
                (SELECT id FROM symbol_cycle_metrics ORDER BY id DESC LIMIT 1 OFFSET 9999)""")
            c.execute("""DELETE FROM universe_cycle_metrics WHERE id <
                (SELECT id FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1 OFFSET 4999)""")

    if heartbeat is not None:
        if stage != "UNIVERSE" or heartbeat.get("real_orders_sent") != 0 or not heartbeat.get("heartbeat_at"):
            raise ValueError("SCANNER_CYCLE_HEARTBEAT_REQUIRED")
        # The scanner already needs this writer once per cycle. Acquire it
        # for the guarded heartbeat, then use it for the finished receipt. No
        # new wait, network I/O, health transition or business retry here.
        deferred = None
        with _scanner_cycle_writer(store, heartbeat, receipt=values) as c:
            if c is None:
                return None
            budget = c.execute("PRAGMA busy_timeout").fetchone()[0]
            c.execute("PRAGMA busy_timeout=0")
            c.execute("SAVEPOINT scanner_receipt")
            try:
                persist(c)
            except sqlite3.Error as exc:
                code = getattr(exc, "sqlite_errorcode", None)
                if (not c.in_transaction or type(code) is not int or code & 0xff not in (
                        sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_CONSTRAINT)):
                    # Includes SQLITE_FULL, corruption and schema errors.
                    raise
                c.execute("ROLLBACK TO scanner_receipt")
                deferred = exc
            c.execute("RELEASE scanner_receipt")
            c.execute(f"PRAGMA busy_timeout={budget}")
        return deferred is None or _deferred_scanner_metric(stage, values, deferred)

    try:
        with closing(store.connect()) as c:
            # Local budget for optional metrics, never the broker connection.
            c.execute("PRAGMA busy_timeout=200")
            with c:
                persist(c)
    except sqlite3.OperationalError as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        # Extended BUSY/LOCKED codes retain the primary code in the low byte.
        if not isinstance(code, int) or code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        return _deferred_scanner_metric(stage, values, exc)
    return True


CAUCION_LEDGER_RECHECK_SECONDS = 3600


def _scanner_trade_temporal_rejection(q, broker, store, *, checked_at, observe_only=False):
    """Reject stale trade for entry while preserving independent fresh-Book EXIT.

    A stale Book remains fully rejected. No entry path sees a rejected trade.
    """
    data_error = q.time_error(
        checked_at, require_trade=True,
        max_age_seconds=broker.quote_max_age_seconds,
        max_trade_age_seconds=broker.trade_max_age_seconds)
    if not data_error:
        return ""
    if not observe_only:
        if q.time_error(checked_at, max_age_seconds=broker.quote_max_age_seconds):
            broker.record_observation_rejection(q, data_error)
        else:
            broker.on_quote(
                q, allow_new_openings=False,
                opening_block_reason=data_error,
                evaluate_when_blocked=False)
    store.event("DATA_REJECTED", f"{q.symbol}: {data_error}")
    return data_error


def _settle_cauciones_fail_closed(broker, blocked, next_retry, tick):
    """Keep an invalid PAPER caucion ledger out of the admission loop.

    A broken historical fee authority must not be silently migrated, used for
    cash/equity, or retried on every 5-second scanner tick. The durable DB
    remains authoritative; an hourly read-validation can detect a separately
    reviewed reconciliation without any automatic ledger modification.
    """
    if broker is None or (blocked and tick < next_retry):
        return blocked, next_retry
    try:
        broker.settle_cauciones()
    except ValueError as exc:
        if not str(exc).startswith("CAUCION_LEDGER_INVALID:"):
            raise
        return True, tick + CAUCION_LEDGER_RECHECK_SECONDS
    return False, 0.0


def run():
    # Also fence programmatic execution of the production scanner; imported
    # historical analysis/helpers remain available without a runtime profile.
    if os.getenv("POROTA_RC6_MARKET_PROVIDER") != "IOL_REST":
        raise ValueError("RC6_MARKET_PROVIDER_INVALID")
    from rc6_dynamic_universe.iol_coverage import SampledTradeCoverage
    from rc6_iol_market_gateway import (
        connect_iol_gateway_reader, iol_gateway_reader_needs_reattach,
    )

    iol = True
    sampled_coverage = SampledTradeCoverage() if iol else None
    previous_scanner_started_at = None
    source_label = "IOL REST" if iol else "PPI Producción"
    auth_component = "IOL_REST_AUTH" if iol else "PPI_PRODUCTION_AUTH"
    market_component = "IOL_REST_MARKETDATA" if iol else "PPI_PRODUCTION_MARKETDATA"
    read_error_code = _scanner_iol_error if iol else _scanner_ppi_error
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    # Sólo ante un arranque anormalmente lento se vuelca la pila Python para
    # localizar I/O local; no contiene ni lee secretos.
    faulthandler.enable()
    # Startup watchdog only: repeating dumps every 45s made a healthy long-lived
    # scanner emit perpetual "Timeout (0:00:45)!" traces, obscuring real crashes.
    # Disarm it as soon as the runtime reaches the normal loop below.
    faulthandler.dump_traceback_later(45, repeat=False)
    # Bajo el runtime padre, el esquema y la identidad ya fueron validados
    # una sola vez. El scanner no debe competir por el lock de arranque.
    if os.getenv("POROTA_RUNTIME_SCHEMA_READY", "").strip() == "1":
        store = PaperStore(DB_PATH)
    else:
        store = runtime_store(DB_PATH)
        _support_schema(store)
    store.state(process_state="STARTING", session_state="CHECKING",
                ppi_auth="NOT_ATTEMPTED", heartbeat_at=now_iso(),
                real_orders_sent=0, detail="Inicializando servicios 24x7.")
    # El login PPI no depende del motor. Se posterga la construcción de
    # componentes de decisión/settlement hasta que la sesión de sólo lectura
    # esté confirmada, para que un componente local lento no simule un fallo
    # de autenticación ni bloquee el primer pulso.
    from bv_paper_runtime import broker_from_environment
    broker = None
    store.state(process_state="STARTING", session_state="CHECKING",
                ppi_auth="NOT_ATTEMPTED", real_orders_sent=0,
                detail=f"Inicializando Gateway de sólo lectura {source_label} antes del motor PAPER.")
    # La fase de mercado se resuelve dentro del ciclo, después de publicar
    # BOOT_COMMAND/BOOT_CALENDAR. Así un calendario lento nunca deja al
    # operador con STARTING/CHECKING sin evidencia del punto de arranque.
    reader = None
    login_interlock = None  # only gateway reserves the physical PPI login
    quotes = {}
    # Diagnostic evidence only: reuse the scanner's existing current+book
    # result. PRODUCTION_PAPER remains an execution mode, not PPI provenance.
    scanner_primary = None
    if not iol:
        from rc6_ppi_scanner_provenance import ScannerPrimaryRecorder, FILENAME
        scanner_primary = ScannerPrimaryRecorder(Path(os.getenv("DATA_DIR", "/app/data")) / "market" / FILENAME)
    last_public_check = 0.0
    last_direct_rest_probe = 0.0
    direct_probe_family_cursor = 0
    direct_probe_after = {}
    last_structured_capture = 0.0
    last_readiness_check = 0.0
    last_economic_health_attempt = None
    last_complementary_reconcile = 0.0
    last_iol_contract_checks = 0.0
    last_caucion_live_refresh = 0.0
    caucion_ledger_blocked = False
    next_caucion_ledger_recheck = 0.0
    next_login_at = 0.0
    last_phase = None  # Publicar BOOT_* antes de resolver el calendario.
    admission_notice_day = None
    activity_reader, activity_after, new_trades = None, None, ()
    startup_watchdog_armed = True
    heartbeat_missing = False
    try:
        while not STOP:
            if heartbeat_missing:
                if not _resume_scanner_heartbeat(store):
                    time.sleep(2)
                    continue
                heartbeat_missing = False
            if startup_watchdog_armed:
                faulthandler.cancel_dump_traceback_later()
                startup_watchdog_armed = False
            # A contract can mature when CLOSED; invalid historical PAPER fee
            # evidence blocks every new admission and is rechecked hourly.
            caucion_ledger_blocked, next_caucion_ledger_recheck = (
                _settle_cauciones_fail_closed(
                    broker, caucion_ledger_blocked, next_caucion_ledger_recheck,
                    time.monotonic()))
            # Breadcrumbs de arranque: permiten distinguir qué paso local
            # antecede al login sin tocar órdenes ni datos de mercado.
            if reader is None and not caucion_ledger_blocked:
                store.state(session_state="BOOT_COMMAND", ppi_auth="NOT_ATTEMPTED",
                            heartbeat_at=now_iso(), real_orders_sent=0,
                            detail="Arranque: revisando comandos locales.")
            # La lectura de PPI tiene prioridad sobre mantenimiento y sondas.
            # No se bloquea una rueda recién abierta con backups/reportes.
            command = _claim_command(store)
            if command:
                reader = _run_command(store, reader, command, None, login_interlock)
            if reader is None and not caucion_ledger_blocked:
                store.state(session_state="BOOT_CALENDAR", ppi_auth="NOT_ATTEMPTED",
                            heartbeat_at=now_iso(), real_orders_sent=0,
                            detail="Arranque: verificando calendario operativo.")
            phase = _market_phase()
            if iol and phase == "CLOSED":
                last_iol_contract_checks = _closed_iol_contract_checks(store, last_iol_contract_checks)
            previous_phase = last_phase
            if phase != last_phase:
                _announce_phase(store, previous_phase, phase)
                last_phase = phase
            if caucion_ledger_blocked:
                store.state(process_state="DEGRADED",
                            session_state="MARKET_CLOSED" if phase == "CLOSED" else phase,
                            heartbeat_at=now_iso(), real_orders_sent=0,
                            detail="CAUCION_LEDGER_INVALID: PAPER admission blocked; "
                                   "cost evidence requires reconciliation.")
                if not iol:
                    last_complementary_reconcile = _caucion_blocked_closed_catalog_tick(
                        store, phase, last_complementary_reconcile)
                if phase != "OPEN":
                    time.sleep(max(30, COMMAND_POLL_SECONDS))
                    continue
            # Autenticación, catálogo e históricos son útiles también durante
            # noches, fines de semana y feriados. Sólo current/book y la
            # estrategia quedan condicionados a rueda abierta.
            attached = reader is None
            if attached:
                if time.time() < next_login_at:
                    store.state(process_state="DEGRADED", ppi_auth="NOT_ATTEMPTED" if iol else "COOLDOWN",
                                session_state=_cooldown_session_state(phase, iol=iol),
                                heartbeat_at=now_iso(), real_orders_sent=0,
                                detail=f"Gateway {source_label} en espera de reconexión local.")
                    time.sleep(COMMAND_POLL_SECONDS)
                    continue
                store.state(session_state="BOOT_IOL_GATEWAY" if iol else "BOOT_PPI_GATEWAY",
                            ppi_auth="NOT_ATTEMPTED", heartbeat_at=now_iso(), real_orders_sent=0,
                            detail=f"Arranque: conectando al Gateway {source_label}.")
                try:
                    store.state(session_state="BOOT_IOL_GATEWAY_IDENTITY" if iol else "BOOT_PPI_GATEWAY_IDENTITY",
                                ppi_auth="NOT_ATTEMPTED",
                                heartbeat_at=now_iso(), real_orders_sent=0,
                                detail="Arranque: comprobando PID/generación del propietario.")
                    reader = connect_iol_gateway_reader(store.path, consumer="scanner")
                    store.event("IOL_GATEWAY_ATTACHED" if iol else "PPI_GATEWAY_ATTACHED",
                                "consumer=scanner;no_sdk_login")
                    _health(store, auth_component, "AMARILLO" if iol else "VERDE",
                            "Gateway local verificado; sesión IOL se comprueba al leer." if iol else
                            "Gateway local autenticado; identidad del productor comprobada.",
                            source_label, success=not iol)
                    # A successful login can follow a 900s interlock hold.
                    # Clear its DEGRADED process state atomically with auth;
                    # readiness remains STARTING until the PAPER engine and
                    # closed-session services finish initialization.
                    store.state(process_state="STARTING", ppi_auth="NOT_ATTEMPTED" if iol else "OK",
                                session_state=phase, heartbeat_at=now_iso(),
                                real_orders_sent=0,
                                detail="Gateway único conectado; inicializando motor PAPER.")
                except Exception as exc:
                    reason = read_error_code(exc)
                    _health(store, auth_component, "ROJO", f"{type(exc).__name__}: {reason}", source_label)
                    store.state(process_state="DEGRADED", ppi_auth="NOT_ATTEMPTED" if iol else "ERROR",
                                heartbeat_at=now_iso(), detail=f"Gateway {source_label}: {reason}")
                    local_attach_failure = iol or reader is None or _scanner_gateway_reader_lost(exc)
                    if reader is not None:
                        reader.close()
                    reader = None
                    next_login_at = time.time() + (
                        GATEWAY_LOCAL_ATTACH_RETRY_SECONDS if local_attach_failure
                        else LOGIN_COOLDOWN_SECONDS)
                    time.sleep(COMMAND_POLL_SECONDS)
                    continue
            if broker is None:
                # The inherited PPI receipt cannot authorize opens in the IOL
                # profile. A live IOL receipt and exact authority still have to
                # be qualified before this testing profile can admit entries.
                broker = broker_from_environment(store, ai_gate=None, require_ai=False,
                                                 ai_mode="OFF", context_fn=None,
                                                 admission_guard=paper_admission_guard)
                # Validate before the first strategy tick, including startup
                # during OPEN with an already invalid historical ledger.
                caucion_ledger_blocked, next_caucion_ledger_recheck = (
                    _settle_cauciones_fail_closed(
                        broker, caucion_ledger_blocked, next_caucion_ledger_recheck,
                        time.monotonic()))
                if caucion_ledger_blocked and phase != "OPEN":
                    continue
            if phase == "PREOPEN" and not iol:
                # Verify the scanner's pin even when preopen issues no market GET.
                try:
                    reason = ("" if reader.metrics.get("authenticated") is True
                              else "PPI_GATEWAY_SESSION_RECOVERY_PENDING")
                except Exception as exc:
                    if not _scanner_gateway_reader_lost(exc):
                        raise
                    reason = _scanner_ppi_error(exc)
                if reason:
                    reader.close()
                    reader = None
                    next_login_at = time.time() + GATEWAY_LOCAL_ATTACH_RETRY_SECONDS
                    _health(store, "PPI_PRODUCTION_AUTH", "ROJO", reason, "PPI Producción")
                    store.event("PPI_GATEWAY_REATTACH_REQUIRED", reason)
                    store.state(process_state="DEGRADED", ppi_auth="ERROR", session_state=phase,
                                heartbeat_at=now_iso(), real_orders_sent=0, detail=reason)
                    continue
            # Login listo: recién ahora corren servicios no críticos por TTL.
            if not caucion_ledger_blocked:
                if not iol and attached and phase != "OPEN" and _daily_sync(reader, store):
                    reader = None
                    next_login_at = time.time() + GATEWAY_LOCAL_ATTACH_RETRY_SECONDS
                    continue
                # The scanner initialized this fixed schema at startup.
                operations.service_tick(store, phase, False, True)
                if not iol and phase == "OPEN" and time.time() - last_caucion_live_refresh >= CAUCION_LIVE_REFRESH_SECONDS:
                    try:
                        import dj_caucion_live_ppi_rc6 as caucion_live
                        if caucion_live.collection_window(datetime.now(TZ)):
                            result=caucion_live.refresh(reader,store,now=datetime.now(TZ))
                            store.event("CAUCION_LIVE_BOOK_REFRESH", json.dumps(result,sort_keys=True))
                            last_caucion_live_refresh=time.time()
                    except Exception as exc:
                        store.event("CAUCION_LIVE_BOOK_REFRESH_ERROR", type(exc).__name__)
                if _plain_public_probe_due(phase, last_public_check, time.time()):
                    _public_probe(store)
                    last_public_check = time.time()
                should_capture = phase == "OPEN" and time.time() - last_structured_capture >= PUBLIC_STRUCTURED_CAPTURE_SECONDS
                closing_snapshot = previous_phase == "OPEN" and phase == "CLOSED"
                if should_capture or closing_snapshot:
                    _public_probe(store, structured=True)
                    last_structured_capture = time.time()
                if not iol:
                    last_complementary_reconcile = _periodic_complementary_reconcile(
                        store, phase, last_complementary_reconcile)
            if phase == "CLOSED":
                # El catálogo se renueva una vez por fecha local. Los históricos
                # avanzan en lotes con TTL aunque sea noche, fin de semana o feriado.
                if not iol and _daily_sync(reader, store):
                    reader = None
                    next_login_at = time.time() + GATEWAY_LOCAL_ATTACH_RETRY_SECONDS
                    continue
                if not iol:
                    _background_ingest(reader, store)
                if time.time() - last_readiness_check >= READINESS_CHECK_SECONDS:
                    _runtime_readiness(store)
                    last_readiness_check = time.time()
                last_economic_health_attempt = _economic_health_tick(
                    store, last_economic_health_attempt, force=previous_phase == "OPEN")
                store.state(process_state="WAITING_MARKET", session_state="MARKET_CLOSED",
                            heartbeat_at=now_iso(), real_orders_sent=0,
                            detail=f"Gateway {source_label} conectado. Estrategia y market data vivo detenidos por mercado cerrado.")
                time.sleep(COMMAND_POLL_SECONDS)
                continue
            if phase == "PREOPEN":
                # Readiness is published after PAPER initialization and local
                # services. Recheck the pinned local IOL owner at this exact
                # boundary: the owner/role can rotate while those services run.
                # This is owner-status IPC only, never OAuth or a market GET.
                # PREOPEN does not require an authenticated provider session.
                from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer

                try:
                    owner_status = reader.metrics
                    scanner_tick = ReadOnlyUnixFeedServer.process_starttime(os.getpid())
                    registrations = owner_status.get("registered_clients")
                    reason = ("" if scanner_tick is not None and isinstance(registrations, dict)
                              and registrations.get("scanner") == {
                                  "pid": os.getpid(), "proc_starttime": scanner_tick}
                              else "IOL_GATEWAY_UNREGISTERED_CLIENT")
                except Exception as exc:
                    reason = _scanner_iol_error(exc)
                if reason:
                    reader.close()
                    reader = None
                    next_login_at = time.time() + GATEWAY_LOCAL_ATTACH_RETRY_SECONDS
                    _health(store, auth_component, "ROJO", reason, source_label)
                    store.event("IOL_GATEWAY_REATTACH_REQUIRED", reason)
                    store.state(process_state="DEGRADED", ppi_auth="NOT_ATTEMPTED",
                                session_state=phase, heartbeat_at=now_iso(), real_orders_sent=0,
                                detail=reason)
                    continue
                store.state(process_state="READY_PREOPEN", session_state="PREOPEN",
                            heartbeat_at=now_iso(), real_orders_sent=0,
                            detail="Preapertura: Gateway conectado; cero evaluaciones y cero operaciones.")
            if phase != "OPEN":
                time.sleep(COMMAND_POLL_SECONDS)
                continue
            dispatch_started = time.monotonic()
            if reader is not activity_reader:
                activity_reader, activity_after, new_trades = reader, None, ()
                confirmed_trades = {}
                confirmed_generation = None
            iol_metrics = None
            ws_rows = ()
            ws_elapsed_ms = None
            sampled_at = None
            prior_confirmed = {}
            if iol:
                try:
                    iol_metrics = reader.metrics
                except Exception as exc:
                    if not iol_gateway_reader_needs_reattach(exc):
                        raise
                else:
                    from iol_rest_readonly_rc6 import IOLRestError
                    from rc6_readonly_unix_transport import SharedFeedUnavailable
                    from rc6_iol_intraday import FRESH_SECONDS

                    cutoff = datetime.now(timezone.utc) - timedelta(seconds=FRESH_SECONDS)
                    generation = iol_metrics.get("session_generation")
                    if not generation or generation != confirmed_generation:
                        confirmed_trades.clear()
                        confirmed_generation = generation
                    confirmed_trades = {key: clocks for key, clocks in confirmed_trades.items()
                                        if clocks[0] >= cutoff}
                    prior_confirmed = confirmed_trades.copy()
                    ws_started = perf_counter()
                    try:
                        if (iol_metrics.get("wire_budget") or {}).get("rate_mode") == "AUTO":
                            from rc6_iol_market_gateway import RECENT_SCANNER_LIMIT
                            ws_rows = reader.recent_trades(limit=RECENT_SCANNER_LIMIT)
                        else:
                            ws_rows = reader.recent_trades()
                        sampled_at = datetime.now(timezone.utc)
                    except (IOLRestError, SharedFeedUnavailable):
                        pass  # REST retains its existing guards and discovery cadence.
                    ws_elapsed_ms = (perf_counter() - ws_started) * 1000
            readiness_started = perf_counter()
            (focus, symbols, eligible_total, cursor_before, cursor_after,
             feasibility) = _runtime_readiness(store, record_event=True, iol_metrics=iol_metrics,
                                                 iol_trades=ws_rows, iol_confirmed=confirmed_trades if iol else None)
            readiness_ms = (perf_counter() - readiness_started) * 1000
            active_plan = feasibility["active_plan"]
            catalog_read_error = active_plan.get("catalog_status") == "CATALOG_READ_ERROR"
            observation_hold = ("CAUCION_LEDGER_INVALID" if caucion_ledger_blocked else
                                "CATALOG_READ_ERROR" if catalog_read_error else "")
            if not observation_hold and active_plan.get("iol_dispatch_limit") == 0:
                if active_plan.get("iol_family_rechecks") and not active_plan.get("read_scopes") and (
                        active_plan.get("catalog_status") == "NO_ELIGIBLE_INSTRUMENTS"):
                    from rc6_dynamic_universe.iol_dispatch import DOLLAR_VENUE_ERROR, FAMILY_ERROR
                    reasons = {row["reason"] for row in active_plan["iol_family_rechecks"]}
                    observation_hold = ("IOL_ASSET_DOLLAR_VENUE_RECHECK_PENDING" if reasons == {DOLLAR_VENUE_ERROR}
                                        else "IOL_ASSET_FAMILY_RECHECK_PENDING" if reasons == {FAMILY_ERROR}
                                        else "IOL_ASSET_RECHECK_PENDING")
                elif active_plan.get("iol_adaptive_batch", {}).get("window_slots") == 0:
                    observation_hold = "IOL_SERVICE_WINDOW_DEFERRED"
                else:
                    observation_hold = "IOL_GATEWAY_RATE_HOLD"
            fresh_observation = False
            # Readiness completed; a long current/book round must not leave
            # the heartbeat frozen at the previous cycle's completion.
            store.state(heartbeat_at=now_iso(), real_orders_sent=0)
            last_cycle_pulse = time.monotonic()
            batch_policy = active_plan.get("iol_adaptive_batch") if iol else None
            cycle_origin = dispatch_started if batch_policy is not None else last_cycle_pulse
            cycle_deadline = cycle_origin + min(
                INTERVAL, active_plan.get("cadence_seconds", INTERVAL))
            cycle_started = now_iso()
            # Each IOL observation is durably inserted before this map is
            # updated. The valuation already reads the latest persisted quote
            # under its own pinned cut. Retaining every historical identity's
            # full Quote (book/contract/receipts) in RAM is redundant; retain
            # only the current batch. Keep the legacy PPI path unchanged.
            if iol:
                quotes.clear()
            cycle_clock = time.perf_counter()
            cycle_ok = 0
            cycle_failures = 0
            cycle_requested = 0
            cycle_stream_wait = 0
            cycle_stream_expired = 0
            cycle_stream_recovered = 0
            cycle_window_deferred = 0
            cycle_identity_rejections = 0
            cycle_temporal_rejections = 0
            cycle_session_invalid = False
            latencies = []
            iol_pairs = []
            iol_health_samples = []
            capacity_pairs = []
            family_reads = Counter()
            iol_stages = {}
            if iol:
                from rc6_dynamic_universe.iol_capacity import cycle_evidence, paired_sample
                from rc6_dynamic_universe.iol_coverage import book_followup, scanner_turns
            coverage = active_plan.get("iol_stream_coverage") if iol else None
            stream_states = {}
            if coverage:
                stream_states, followed = _advance_iol_discovery(
                    reader, coverage, active_plan=active_plan, recent_rows=ws_rows)
                if followed:
                    cold, probed = followed
                    symbols = tuple(probed if request == cold else request for request in symbols)
                feasibility["iol_stream_subscriptions"] = coverage["scheduled_subscriptions"]
                if coverage.get("preparation_hold_reason"):
                    store.event("IOL_TRADE_PREPARE_HOLD", coverage["preparation_hold_reason"])
            if new_trades:
                symbols, matched = _iol_activity_order(symbols, active_plan, new_trades)
                feasibility["iol_activity_dispatch"] = {"observed": len(new_trades), "scheduled": matched}
                new_trades = ()
            if iol:
                from rc6_dynamic_universe.iol_coverage import prioritize_funded_discovery
                symbols = prioritize_funded_discovery(symbols, active_plan)
            scopes = {tuple(s["request"]): s for s in active_plan.get("read_scopes", [])}
            ws_receipt_times = {tuple(row["identity"]): datetime.fromisoformat(row["received_at"]) for row in ws_rows}
            ws_trade_times = {tuple(row["identity"]): datetime.fromisoformat(row["trade_at"]) for row in ws_rows}
            opened_identities = {}
            if iol or getattr(reader, "budget_enabled", False):
                for p in store.open_positions():
                    opened_identities.setdefault((p["symbol"], p["asset_class"], p["settlement"]), set()).add(
                        (p["symbol"], p["asset_class"], p["market"], p["currency"], p["settlement"]))
            if iol:
                from rc6_dynamic_universe.iol_dispatch import Dispatch, DEFERRED
                dispatch = Dispatch(symbols, scopes, active_plan, (iol_metrics or {}).get("session_generation"))
            dispatch_setup_ms = (time.monotonic() - dispatch_started) * 1000
            for symbol, asset_class, settlement in symbols:
                request_key = (symbol, asset_class, settlement)
                if STOP:
                    break
                if (batch_policy is not None and (symbol, asset_class, settlement) not in opened_identities
                        and time.monotonic() + batch_policy["service_ms_per_key"] / 1000 > cycle_deadline):
                    cycle_window_deferred += 1
                    if iol:
                        dispatch.record(request_key, now_iso(), "BEFORE_REST", DEFERRED)
                    continue
                symbol_clock = time.perf_counter()
                symbol_timings = {} if iol else None
                requested_before = cycle_requested
                failure_phase, failure_identity, failure_quote_clock = "IDENTITY", None, None
                try:
                    scope = scopes.get(request_key, {})
                    exact_opened = opened_identities.get(request_key, set())
                    priority, scope_identity = scope.get("priority", "DISCOVERY"), scope.get("identity")
                    if exact_opened:
                        priority = "OPENED_CRITICAL"
                        scope_identity = next(iter(exact_opened)) if len(exact_opened) == 1 else None
                    elif priority == "OPENED_CRITICAL":
                        priority = "DISCOVERY"
                    failure_identity = scope_identity
                    if iol:
                        dispatch.rows[request_key].update(priority=priority, identity=scope_identity)
                    if scope_identity is None:
                        cycle_identity_rejections += 1
                        cycle_failures += 1
                        reason = "IOL_GATEWAY_EXACT_IDENTITY_REQUIRED" if iol else "PPI_GATEWAY_EXACT_IDENTITY_REQUIRED"
                        if iol:
                            dispatch.record(request_key, now_iso(), failure_phase, reason)
                        store.event("DATA_REJECTED", f"{symbol}: {reason}")
                        continue
                    if iol and priority != "OPENED_CRITICAL":
                        failure_phase = "TRADE_REFRESH"
                        key = tuple(scope_identity)
                        stream_result = _refresh_iol_trade_before_dispatch(
                            reader, key, stream_states.get(key), ws_trade_times.get(key), datetime.now(timezone.utc))
                        if stream_result == "TRADE_FRESH":
                            cycle_stream_recovered += 1
                        elif stream_result is not None:
                            dispatch.record(request_key, now_iso(), failure_phase, stream_result)
                            cycle_stream_wait += 1
                            cycle_stream_expired += int(stream_result == "TRADE_OUTSIDE_WINDOW")
                            continue
                    cycle_requested += 1
                    if iol:
                        dispatch.rows[request_key].update(read_started=True, started_at=now_iso())
                        family_reads[asset_class] += 1
                    if iol and priority in {"WARM", "HOT"} and tuple(scope_identity) in ws_receipt_times:
                        elapsed = (datetime.now(timezone.utc) - ws_receipt_times[tuple(scope_identity)]).total_seconds()
                        if elapsed >= 0:
                            symbol_timings["ws_received_to_confirmation_ms"] = elapsed * 1000
                    failure_phase = "QUOTE_READ"
                    q = _read_scanner_quote(reader, store, symbol, asset_class, settlement,
                        priority=priority, identity=scope_identity, scanner_primary=scanner_primary,
                        catalog_read_error=catalog_read_error, persist_iol=iol, observation_hold=observation_hold,
                        timings=symbol_timings)
                    failure_phase, failure_quote_clock = "QUOTE_PERSIST", q.observed_at
                    if coverage and tuple(scope_identity) == coverage.get("rest_followed_trade"):
                        coverage["followed_book"] = book_followup(
                            coverage.get("followed_trade_received_at"), q.book_at, q.observed_at)
                    if observation_hold and not iol:
                        q = replace(q, opening_block_reason=observation_hold)
                    if scanner_primary is not None:
                        try:
                            scanner_primary.capture(q, request=request_key)
                        except Exception as origin_error:
                            # A receipt failure cannot interrupt PAPER quote/EXIT.
                            print("PPI_SCANNER_PRIMARY_CAPTURE_ERROR=" + type(origin_error).__name__,
                                  file=sys.stderr, flush=True)
                    # Stale Book never reaches the broker; stale trade with a
                    # fresh Book can supervise exits only, never new entry.
                    if not iol:
                        store.add_quote(q)
                    quotes[(symbol, asset_class, settlement, q.currency, q.market)] = q
                    failure_phase = "TEMPORAL_GUARD"
                    if _scanner_trade_temporal_rejection(
                            q, broker, store, checked_at=now_iso(), observe_only=bool(observation_hold)):
                        if iol:
                            dispatch.record(request_key, now_iso(), failure_phase,
                                            q.opening_block_reason or "SCANNER_TRADE_TEMPORAL_REJECTED")
                        cycle_temporal_rejections += 1
                        continue
                    failure_phase = "PAIR_EVIDENCE"
                    pair = paired_sample(q, scope_identity) if iol else None
                    if iol:
                        dispatch.rows[request_key].update(quote_at=q.observed_at, book_at=q.book_at,
                                                          trade_at=q.trade_at)
                    if pair:
                        dispatch.rows[request_key]["fresh_pair"] = True
                        iol_pairs.append(pair)
                        if asset_class in PAPER_SPOT_FAMILIES:
                            capacity_pairs.append(pair)
                        confirmed_trades[tuple(scope_identity)] = (
                            datetime.fromisoformat(q.trade_at),
                            datetime.fromisoformat(q.iol_trade_evidence["received_at"]))
                    # The independent EXIT supervisor can use the exact
                    # persisted Book without granting a new entry or cash.
                    if not observation_hold:
                        failure_phase = "PAPER_ENTRY"
                        entry_policy_started = perf_counter() if iol else None
                        entry_policy_cpu = process_time() if iol else None
                        cedear_window = cedear_opening_gate(asset_class, datetime.now(TZ))
                        entry_options = _scanner_quote_entry_options(
                            request_key, focus=focus, feasibility=feasibility, confirmed_pair=bool(pair),
                            cedear_window=cedear_window, pair=pair, iol_session=iol)
                        if iol:
                            symbol_timings["entry_policy_ms"] = (perf_counter() - entry_policy_started) * 1000
                            symbol_timings["entry_policy_cpu_ms"] = (process_time() - entry_policy_cpu) * 1000
                            entry_options["scanner_receipt"] = dispatch.rows[request_key]
                        broker_started = perf_counter() if iol else None
                        broker_cpu = process_time() if iol else None
                        # Always call the broker, even under NO_GO; its first
                        # obligation is to supervise/close existing exposure.
                        broker.on_quote(q, **entry_options)
                        if iol:
                            symbol_timings["broker_ms"] = (perf_counter() - broker_started) * 1000
                            symbol_timings["broker_cpu_ms"] = (process_time() - broker_cpu) * 1000
                            dispatch.record(request_key, now_iso(), failure_phase,
                                            entry_options["opening_block_reason"] or "PAPER_BROKER_CALLED",
                                            scanner_reason=entry_options["scanner_opening_block_reason"],
                                            observation_only=entry_options["observation_only"],
                                            allow_new_openings=entry_options["allow_new_openings"])
                    elif iol:
                        dispatch.record(request_key, now_iso(), "OBSERVATION_HOLD", observation_hold)
                    cycle_ok += 1
                    if iol:
                        iol_health_samples.append((q, scope_identity))
                    failure_phase = "STATE_WRITE"
                    store.state(last_market_data_at=q.observed_at)
                except Exception as exc:
                    if not iol:
                        from bd_ppi_readonly_guard import ReadOnlyPolicyViolation
                        if isinstance(exc, ReadOnlyPolicyViolation):
                            store.event("HTTP_BLOCKED", str(exc))
                            store.state(process_state="DEGRADED", detail="La barrera bloqueo una ruta no permitida.")
                            continue
                    cycle_failures += 1
                    read_error = _record_scanner_failure(
                        store, symbol, exc, iol=iol, phase=failure_phase, identity=failure_identity,
                        quote_observed_at=failure_quote_clock, cycle_started=cycle_started)
                    if iol:
                        dispatch.record(request_key, now_iso(), failure_phase, read_error,
                                        source_evidence=getattr(exc, "scanner_evidence", None))
                    if (iol_gateway_reader_needs_reattach(exc) if iol else
                            session_invalid(exc) or _scanner_gateway_reader_lost(exc)):
                        cycle_session_invalid = True
                        if iol:
                            dispatch.abort_reason = read_error
                        store.event("IOL_GATEWAY_REATTACH_REQUIRED" if iol else "PPI_GATEWAY_REATTACH_REQUIRED",
                                    "Gateway cambió/no responde o auth inválida; reconexión local")
                        break
                    if read_error in NATIVE_PROVIDER_BACKPRESSURE or iol and (
                            getattr(exc, "status_code", None) in (401, 429)
                            or read_error == "IOL_GATEWAY_RATE_HOLD"):
                        observation_hold = read_error
                        if iol:
                            dispatch.abort_reason = read_error
                        break
                finally:
                    for stage, elapsed in (symbol_timings or {}).items():
                        iol_stages.setdefault(stage, []).append(elapsed)
                    latency = round((time.perf_counter() - symbol_clock) * 1000, 2)
                    latencies.append(latency)
                    if iol and cycle_requested > requested_before:
                        iol_stages.setdefault("dispatched_key_ms", []).append(latency)
                    _write_scanner_metrics(store, "SYMBOL",
                          (cycle_started, symbol, latency,
                           "VERDE" if latency < INTERVAL * 500 else "AMARILLO",
                           f"current + book; {source_label} sólo lectura"))
                    last_cycle_pulse = _pulse_observed_progress(store, last_cycle_pulse)
                    if iol and dispatch.rows[request_key].get("stage") == "PAPER_ENTRY":
                        # Count the complete service path including the state,
                        # metric and heartbeat writes. A failed lookup is not
                        # evidence of how quickly a usable pair can be served.
                        kind = "position_work_ms" if request_key in opened_identities else "entry_work_ms"
                        iol_stages.setdefault(kind, []).append((time.perf_counter() - symbol_clock) * 1000)
            if (not iol and not observation_hold and not cycle_session_invalid
                    and os.getenv("POROTA_PPI_DIRECT_REST_RECOVERY") == "1"
                    and last_direct_rest_probe + 60 <= time.monotonic() < cycle_deadline
                    and not store.open_positions() and not store.active_future_positions()):
                # Retain the existing diagnostic turn with a full basket.
                # An empty basket can use its ordinary scanner turns here.
                slots = max(1, ACTIVE_SYMBOL_LIMIT - len(symbols))
                last_direct_rest_probe = time.monotonic()
                direct_probe_family_cursor, last_cycle_pulse, discovery = _discover_native_settlements(
                    reader, store, slots=slots, deadline=cycle_deadline,
                    cursor=direct_probe_family_cursor, after=direct_probe_after,
                    last_pulse=last_cycle_pulse)
                fresh_observation = discovery["fresh_pairs"] > 0
                feasibility["native_settlement_discovery"] = discovery
                detail = (f"turnos={slots};intentos={discovery['attempted']};"
                          f"pares_frescos={discovery['fresh_pairs']};plazos={discovery['attested']}")
                if discovery.get("reason"):
                    detail += ";reason=" + discovery["reason"]
                _health(store, "PPI_DIRECT_REST_RECOVERY",
                        "VERDE" if fresh_observation else "AMARILLO",
                        detail, "PPI Producción", success=fresh_observation)
            if scanner_primary is not None:
                try:
                    primary_receipt = scanner_primary.publish()
                    print("PPI_SCANNER_PRIMARY_RECEIPT=" + json.dumps(primary_receipt, sort_keys=True),
                          file=sys.stderr, flush=True)
                except Exception as origin_error:
                    print("PPI_SCANNER_PRIMARY_PUBLISH_ERROR=" + type(origin_error).__name__,
                          file=sys.stderr, flush=True)
            if not observation_hold:
                try:
                    # The controller also writes a complete portfolio mark
                    # every 30s. Under explicit pause, coalesce only when its
                    # recent cut is already proven and no spot quote changes
                    # are needed. Missing, stale or inconsistent cuts always
                    # retain the original full scanner valuation.
                    reuse_mark = _scanner_pause_valuation_reuse(
                        store, iol=iol, checked_at=datetime.now(TZ))
                    if reuse_mark is None:
                        valuation_started, valuation_cpu = perf_counter(), process_time()
                        broker.mark_equity(quotes)
                        if iol:
                            feasibility["scanner_valuation"] = {
                                "state": "MARKED", "wall_ms": (perf_counter() - valuation_started) * 1000,
                                "cpu_ms": (process_time() - valuation_cpu) * 1000}
                    else:
                        feasibility["scanner_valuation"] = reuse_mark
                except ValueError as exc:
                    if not str(exc).startswith("CAUCION_LEDGER_INVALID:"):
                        raise
                    # Another service can change the ledger during this cycle.
                    # An invalid valuation must also enter the hourly hold.
                    caucion_ledger_blocked = True
                    next_caucion_ledger_recheck = time.monotonic() + CAUCION_LEDGER_RECHECK_SECONDS
                    observation_hold = "CAUCION_LEDGER_INVALID"
                    store.event(observation_hold, "Valuación PAPER suspendida hasta validar el ledger.")
            # No unbounded residual quote map across IOL cycles or CLOSED.
            if iol:
                quotes.clear()
            feasibility["observation_counts"] = {
                "selected": len(symbols), "instruments_dispatched": cycle_requested,
                "identity_rejections": cycle_identity_rejections,
                "temporal_rejections": cycle_temporal_rejections,
            }
            if iol:
                feasibility["observation_counts"]["deferred_by_service_window"] = cycle_window_deferred
                feasibility["observation_counts"]["waiting_for_discovery_trade"] = cycle_stream_wait
                feasibility["observation_counts"]["stream_expired_before_rest"] = cycle_stream_expired
                feasibility["observation_counts"]["stream_recovered_before_rest"] = cycle_stream_recovered
            if observation_hold:
                feasibility["opening_hold_reason"] = observation_hold
            duration = round(time.perf_counter() - cycle_clock, 3)
            avg_seconds = (statistics.fmean(latencies) / 1000) if latencies else INTERVAL
            budget = max(1.0, INTERVAL * 0.75)
            recommended = max(5, min(60, int(budget / max(avg_seconds, .05))))
            if cycle_failures / max(1, len(symbols)) > .10:
                recommended = min(recommended, max(5, ACTIVE_SYMBOL_LIMIT - 5))
            scanner_limit = active_plan.get("iol_rest_budget", {}).get("scanner_batch_limit", ACTIVE_SYMBOL_LIMIT)
            recommended = min(recommended, scanner_limit) if iol else recommended
            cycle_finished = now_iso()
            try:
                metrics = reader.metrics
                if iol:
                    authenticated = metrics.get("authenticated") is True
                    if (not authenticated or (iol_metrics or {}).get("session_generation")
                            != metrics.get("session_generation")):
                        cycle_session_invalid = True
                    _health(store, auth_component, "VERDE" if authenticated else "AMARILLO",
                            "Sesión IOL vigente." if authenticated else "Sesión IOL sin vigencia acreditada.",
                            source_label, success=authenticated)
                elif metrics.get("authenticated") is False:
                    cycle_session_invalid = True
            except Exception as exc:
                if not (_scanner_gateway_reader_lost(exc) or iol and iol_gateway_reader_needs_reattach(exc)):
                    raise
                cycle_session_invalid = True
                metrics = None  # keep last physical owner HTTP counts, never false zeros
                store.event("IOL_GATEWAY_METRICS_UNVERIFIED" if iol else "PPI_GATEWAY_METRICS_UNVERIFIED",
                            type(exc).__name__)
            if iol:
                outcomes = dispatch.finish(cycle_finished, stopped=STOP)
                cursor_after = _confirmed_discovery_cursor(active_plan, outcomes, cursor_after)
                _link_scanner_gates(store, outcomes)
                hold_reason = (observation_hold or dispatch.abort_reason or
                               ("IOL_SESSION_UNVERIFIED" if cycle_session_invalid else
                                "SCANNER_STOP_REQUESTED" if STOP else DEFERRED if cycle_window_deferred else None))
                feasibility["paper_family_scan"] = {
                    "previous_scanner_started_at": previous_scanner_started_at,
                    "source_sha": os.getenv("POROTA_BUILD_SHA"),
                    "source_tree": os.getenv("POROTA_CANDIDATE_TREE_SHA"),
                    "eligible": (coverage or {}).get("eligible_by_family", {}) if not catalog_read_error else None,
                    "selected": dict(Counter(request[1] for request in symbols)),
                    "reads_started": dict(family_reads),
                    "fresh_pairs": dict(Counter(pair[0][1] for pair in iol_pairs)),
                    "fresh_pair_identities": [pair[0] for pair in iol_pairs],
                    "complete": not hold_reason, "hold_reason": hold_reason, "outcomes": outcomes,
                    "scanner_turns": scanner_turns(outcomes, active_plan),
                    "interrupted_before_dispatch": sum(r["stage"] == "NOT_DISPATCHED" for r in outcomes),
                }
                feasibility["iol_scan_timings_ms"] = {
                    "generation": (metrics or {}).get("session_generation"), "measured_at": cycle_finished,
                    "ws_priority_read": round(ws_elapsed_ms, 3) if ws_elapsed_ms is not None else None,
                    "readiness": round(readiness_ms, 3),
                    "dispatch_setup": round(dispatch_setup_ms, 3),
                    "stages": {name: {"n": len(values), "total": round(sum(values), 3), "p95": round(
                        sorted(values)[math.ceil(len(values) * .95) - 1], 3)}
                        for name, values in iol_stages.items()},
                }
                feasibility["iol_capacity_cycle"] = cycle_evidence(
                    metrics, capacity_pairs, active_plan.get("iol_rest_budget", {}),
                    complete=not hold_reason, owner_before=iol_metrics, scan=feasibility["paper_family_scan"])
                receipt = feasibility["iol_capacity_cycle"]
                equity_dispatch = active_plan.get("iol_paper_selection")
                if equity_dispatch:
                    receipt["equity_dispatch"] = equity_dispatch
                owner = receipt["generation"] if receipt["authenticated"] and receipt["subscribed"] else None
                if not iol_metrics or iol_metrics.get("session_generation") != owner:
                    owner = None
                receipt["sampled_ws_events"] = sampled_coverage.update(
                    ws_rows, capacity_pairs, sampled_at=sampled_at, finished_at=cycle_finished,
                    generation=owner, no_slot=active_plan.get("iol_dispatch_limit") == 0,
                    prior_confirmed=prior_confirmed)
                if metrics and isinstance(metrics.get("wire_usage"), dict):
                    feasibility["iol_wire_usage"] = metrics["wire_usage"]
                if metrics and isinstance(metrics.get("wire_budget"), dict):
                    feasibility["iol_wire_budget"] = metrics["wire_budget"]
                if metrics and isinstance(metrics.get("trade_coverage"), dict):
                    feasibility["iol_trade_coverage"] = metrics["trade_coverage"]
                ipc_cost = _scanner_gateway_dispatch_cost(metrics)
                if ipc_cost is not None:
                    feasibility["iol_gateway_dispatch_cost_cumulative"] = ipc_cost
            # Link to the previous actual scan even if its receipt was deferred.
            previous_scanner_started_at = cycle_started
            renewal_due = False
            if cycle_session_invalid:
                cause = None
                if iol:
                    from rc6_operational_alerts import LOCAL_RENEWAL_DUE, auth_failure_cause, local_renewal_transition
                    cause = auth_failure_cause(dispatch.abort_reason, iol_metrics, metrics)
                    if (not STOP and not observation_hold and dispatch.abort_reason is None
                            and not cycle_failures and not cycle_window_deferred and sampled_at is not None
                            and not any((coverage or {}).get(key) for key in (
                                "observation_hold_reason", "preparation_hold_reason", "recent_stream_hold_reason"))
                            and local_renewal_transition(iol_metrics, metrics)):
                        renewal_due = True
                        cause = LOCAL_RENEWAL_DUE
                _health(store, auth_component, "ROJO",
                        "Sesión pendiente de renovación." if renewal_due else
                        "Sesión del gateway pendiente de recuperación o de nueva conexión local.",
                        source_label, evidence=cause)
            cycle_detail = (f"{cycle_ok}/{len(symbols)} instrumentos actualizados de "
                            f"{eligible_total} elegibles; rotación activa; operaciones solo simuladas.")
            if observation_hold:
                cycle_detail = f"{observation_hold}: observación sin nuevas aperturas PAPER. " + cycle_detail
            if renewal_due:
                cycle_detail = "Sesión pendiente de renovación. " + cycle_detail
            elif cycle_session_invalid:
                cycle_detail = "Login fallo: sesión del gateway pendiente o desconectada. " + cycle_detail
            recorded_cycle = _write_scanner_metrics(store, "UNIVERSE",
                  (cycle_started, cycle_finished, eligible_total, len(symbols), cycle_ok,
                   cycle_failures, duration, cursor_before, cursor_after, recommended,
                   f"Límite={scanner_limit}; foco+rotación; factibilidad={json.dumps(feasibility,sort_keys=True)}"),
                  heartbeat=dict(
                        process_state="DEGRADED" if observation_hold or cycle_session_invalid or not cycle_ok else "RUNNING",
                        session_state="MARKET_OPEN", heartbeat_at=now_iso(),
                        ppi_auth="NOT_ATTEMPTED" if iol else "ERROR" if cycle_session_invalid else "OK",
                        **({"http_allowed": metrics["http_allowed"],
                            "http_blocked": metrics["http_blocked"]} if metrics and not iol else {}),
                        real_orders_sent=0,
                        detail=cycle_detail))
            if recorded_cycle is None:
                heartbeat_missing = True
                activity_reader, activity_after, new_trades = None, None, ()
                if cycle_session_invalid and reader is not None:
                    reader.close()
                    reader = None
                    next_login_at = time.time() + (GATEWAY_LOCAL_ATTACH_RETRY_SECONDS if iol else 60)
                time.sleep(2)
                continue
            market_detail = f"{active_plan['catalog_status']} sin consultas de cotización en el ciclo."
            if fresh_observation:
                market_detail = "Par Current/Book nativo fresco en observación."
            if cycle_requested:
                market_detail = f"{cycle_ok}/{len(symbols)} instrumentos con cotización útil."
            if iol and observation_hold and not (cycle_ok or fresh_observation):
                market_detail = f"{observation_hold}. {market_detail}"
            if iol:
                interruption = dispatch.abort_reason
                if not interruption and (cycle_session_invalid or STOP
                        or observation_hold in {"IOL_GATEWAY_RATE_HOLD", "IOL_SERVICE_WINDOW_DEFERRED"}):
                    interruption = "IOL_CYCLE_INTERRUPTED"
                market_state, note = _iol_market_health(
                    iol_metrics, metrics, requested=cycle_requested, samples=iol_health_samples,
                    at=now_iso(), broker=broker, interruption=interruption)
                if note:
                    market_detail += " " + note
            else:
                market_state = "VERDE" if cycle_ok or fresh_observation else "ROJO" if cycle_requested else "AMARILLO"
            market_cause = None
            if iol and market_state == "ROJO":
                from rc6_operational_alerts import market_sample_cause
                counted, limited = _iol_rate_evidence(iol_metrics, metrics, interruption)
                market_cause = market_sample_cause(outcomes, iol_metrics, metrics, counted=counted,
                    limited=limited, measured_at=cycle_finished, checked_at=now_iso())
            recorded = _health(store, market_component, market_state, market_detail, source_label,
                               success=market_state == "VERDE", evidence=market_cause)
            if iol and recorded and market_state == "VERDE":
                try:
                    from rc6_operational_alerts import report_admission_recovery
                    observed = datetime.fromisoformat(now_iso()).astimezone(TZ)
                    if admission_notice_day != observed.date() and report_admission_recovery(store, observed):
                        admission_notice_day = observed.date()
                except Exception as error:
                    # Loss of optional notification evidence never changes admission or stops EXIT.
                    print("PAPER_ADMISSION_NOTICE_DEFERRED", type(error).__name__, file=sys.stderr, flush=True)
            last_economic_health_attempt = _economic_health_tick(
                store, last_economic_health_attempt, force=previous_phase != "OPEN")
            if renewal_due:
                # Keep only the pinned local channel. Discard all activity
                # hints on the next iteration and wait the normal cadence.
                activity_reader = None
            elif cycle_session_invalid:
                reader.close()
                reader = None
                if iol:
                    # Only the local IPC consumer is being reattached. The
                    # owner enforces broker authentication and rate limits.
                    next_login_at = time.time() + GATEWAY_LOCAL_ATTACH_RETRY_SECONDS
                    continue
                next_login_at = time.time() + 60
            cadence = active_plan.get("cadence_seconds", INTERVAL)
            if iol and reader is not None and not observation_hold and not renewal_due:
                activity_after, new_trades = _wait_iol_activity(
                    reader, active_plan, activity_after, dispatch_started=dispatch_started, metrics=metrics)
            else:
                time.sleep(max(0, cadence - (time.monotonic() - dispatch_started)) if iol else cadence)
    finally:
        if reader:
            reader.close()
        store.state(process_state="STOPPED", heartbeat_at=now_iso(), real_orders_sent=0,
                    detail="Observador detenido ordenadamente.")
    return 0


if __name__ == "__main__":
    # SQLITE_FULL/ENOSPC must not turn a degraded PAPER scanner into hundreds
    # of container restarts. Quarantine is in-process and never writes SQLite;
    # it stays red/stale until normal startup succeeds after disk recovery.
    sys.exit(scanner_with_storage_quarantine(
        run, stopped=lambda: STOP,
        emit=lambda item: print(json.dumps(item, sort_keys=True),
                                file=sys.stderr, flush=True)))
