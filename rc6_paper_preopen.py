"""Bounded, causal input bridge for the independent PAPER preopen selector.

This module opens existing SQLite sources in read-only mode. It deliberately
does not instantiate a Store: those constructors negotiate WAL or create
schemas. History Store v2's ``observed_at`` means ingestion, not a market
event. Its append-only versions need a separate explicit source clock; a
date-only canonical row cannot establish one. PPI raw history retains the
provider's daily session label and the time the engine actually received it.
Neither an unknown quantity unit nor interval volume becomes cumulative volume.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
import json
import re
from math import isfinite
from pathlib import Path
import sqlite3
from time import monotonic
from zoneinfo import ZoneInfo

import ak_byma_calendar as calendar
from co_market_sessions_hf6 import BYMA_PAPER_SPOT_CLOSE, BYMA_PAPER_SPOT_OPEN, byma_source_session_for
from cu_history_store_v2_hf6 import SOURCE_REPORTED, source_rank
from rc6_dynamic_universe.common import identity, stamp
from rc6_operational_market_profile import LIVE_SOURCE_ONLY_FROM, current_source_scope
from rc6_workspace_identity_contract import exact_paper_ledger_zero

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
RETIRED_PPI_END = datetime.combine(LIVE_SOURCE_ONLY_FROM, datetime.min.time(), TZ).isoformat()
IDENTITY_FIELDS = ("ticker", "instrument_type", "market", "currency", "settlement")
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_TOTAL_PAYLOAD_BYTES = 16 * 1024 * 1024
DAILY_SESSIONS = 20
INTRADAY_SESSIONS = 5


@contextmanager
def _source(database, deadline):
    _check_budget(deadline)
    path = Path(database).resolve(strict=True)
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.005)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
        # One coherent read snapshot, never BEGIN IMMEDIATE or journal negotiation.
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


def _check_budget(deadline):
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError("PREOPEN_READ_DEADLINE")


@contextmanager
def _stage(quality, source, name, deadline):
    """Keep optional read failures local. Never record a path or the SQLite message."""
    started = monotonic()
    try:
        yield
    except (sqlite3.Error, OSError) as exc:
        code = getattr(exc, "sqlite_errorname", None)
        if isinstance(exc, TimeoutError) or (code == "SQLITE_INTERRUPT" and monotonic() >= deadline):
            quality["budget_exhausted"].append(name)
            quality["truncated_sources"].append(name)
        else:
            quality["unavailable_sources"].append(f"{source}:{type(exc).__name__}")
        quality["read_errors"][name] = code or type(exc).__name__
    finally:
        if "stage_ms" in quality:
            quality["stage_ms"][name] = round((monotonic()-started)*1000, 3)


def _tables(connection):
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(connection, table):
    # All table names are module constants, never caller-controlled identifiers.
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _number(value, *, positive=False):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) and (result > 0 if positive else result >= 0) else None


def _object(value):
    if isinstance(value, dict):
        return value
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def _clock_pair(event, available, cutoff, rejected):
    try:
        observed, published = stamp(event), stamp(available)
    except (ValueError, TypeError, OverflowError):
        rejected["SOURCE_TIMESTAMP_NO_VERIFICADO"] += 1
        return None
    if observed > cutoff or published > cutoff:
        rejected["FUTURE_INFORMATION_REJECTED"] += 1
        return None
    if published < observed:
        rejected["SOURCE_CLOCK_ORDER_INVALID"] += 1
        return None
    return observed.isoformat(), published.isoformat()


def _retired_daily_source(source, *clocks):
    """PPI remains historical only: both event and availability precede cutover."""
    return (str(source or "").strip().upper().startswith("PPI")
            and any(current_source_scope(stamp(clock)) for clock in clocks))


def _availability(stored_at, *records):
    """Keep actual engine receipt and any later explicit publication clock."""
    clocks = [stamp(stored_at)]
    for record in records:
        for name in ("published_at", "provider_published_at", "available_to_engine_at"):
            if name in record:
                clocks.append(stamp(record[name]))
    return max(clocks).isoformat()


def _closed_by(session, key, available):
    """T+1 daily totals cannot be final at the earlier PAPER cutoff."""
    day = date.fromisoformat(session)
    window = byma_source_session_for(day, market=key["market"],
                                     family=key["instrument_type"], settlement=key["settlement"])
    close = window.regular_close if window else BYMA_PAPER_SPOT_CLOSE
    return stamp(available) >= datetime.combine(day, close, TZ)


def _audited_sessions(cutoff, opening, as_of):
    local_open = opening.astimezone(TZ)
    if (local_open.date().year not in calendar.ANIOS_AUDITADOS
            or not calendar.es_dia_habil_operativo(local_open.date())
            or as_of.astimezone(TZ).date() < calendar.CALENDARIO_AUDITADO_EL):
        return [], "AUDITED_CALENDAR_NO_VERIFICADO"
    result = []
    day = min(local_open.date() - timedelta(days=1), cutoff.astimezone(TZ).date())
    for _ in range(400):
        if day.year not in calendar.ANIOS_AUDITADOS:
            break
        close = datetime.combine(day, BYMA_PAPER_SPOT_CLOSE, TZ)
        if calendar.es_dia_habil_operativo(day) and close <= cutoff:
            result.append(day.isoformat())
            if len(result) == DAILY_SESSIONS:
                break
        day -= timedelta(days=1)
    return sorted(result), "VERIFIED_INPUT" if len(result) == DAILY_SESSIONS else "AUDITED_CALENDAR_INCOMPLETE"


def _identity_indexes(catalog, source_catalog):
    by_request, by_history = defaultdict(list), defaultdict(list)
    complete = {identity(record) for record in catalog}
    # Ambiguity belongs to the source request, including a non-READY sibling.
    # Readiness cannot make a provider route currency-qualified retroactively.
    for record in source_catalog:
        try:
            key = identity(record)
        except (ValueError, TypeError):
            continue
        by_request[(key[0], key[1], key[4])].append(key)
        by_history[(key[0], key[1], key[2], key[4])].append(key)
    return complete, by_request, by_history


def _resolve_identity(symbol, family, settlement, metadata, indexes, rejected, *, market=None):
    complete, by_request, by_history = indexes
    symbol, family, settlement = (str(value or "").strip().upper()
                                  for value in (symbol, family, settlement))
    explicit_market = str(metadata.get("market") or market or "").strip().upper()
    explicit_currency = str(metadata.get("currency") or "").strip().upper()
    candidates = (by_history.get((symbol, family, explicit_market, settlement), [])
                  if explicit_market else by_request.get((symbol, family, settlement), []))
    if explicit_currency:
        candidates = [key for key in candidates if key[3] == explicit_currency]
    if len(candidates) != 1 or candidates[0] not in complete:
        rejected["SOURCE_IDENTITY_NO_VERIFICADO"] += 1
        return None
    return dict(zip(IDENTITY_FIELDS, candidates[0]))


def _daily_metrics(row, metadata, key, rejected):
    unit = str(row.get("volume_unit") or row.get("volumeUnit")
               or metadata.get("volume_unit") or "NO_VERIFICADO").upper()
    volume = _number(row.get("volume"))
    turnover_currency = str(row.get("turnover_currency") or row.get("turnoverCurrency")
                            or metadata.get("turnover_currency") or "NO_VERIFICADO").upper()
    result = {"volume": volume, "volume_unit": unit,
              "turnover": _number(row.get("turnover", metadata.get("turnover"))), "turnover_currency": turnover_currency}
    if volume is not None and unit not in {"SHARES", "UNITS"}:
        rejected["VOLUME_UNIT_NO_VERIFICADO"] += 1
    if result["turnover"] is not None and turnover_currency != key["currency"]:
        rejected["TURNOVER_CURRENCY_NO_VERIFICADO"] += 1
    for field in ("trades", "interarrival_seconds", "range_bps"):
        value = _number(row.get(field, metadata.get(field)))
        if value is not None:
            result[field] = value
    if "trades" not in result:
        trades = _number(row.get("tradeCount", metadata.get("trade_count")))
        if trades is not None:
            result["trades"] = trades
    high = _number(row.get("high", row.get("max")), positive=True)
    low = _number(row.get("low", row.get("min")), positive=True)
    close = _number(row.get("close", row.get("price")), positive=True)
    if "range_bps" not in result and high is not None and low is not None and close is not None and low <= close <= high:
        result["range_bps"] = (high - low) / close * 10000
    return result


def _fetch(connection, query, parameters, limit, quality, source, *, payload_field=None,
           byte_budget=None, deadline=None):
    rows, byte_count, count = [], 0, 0
    for row in connection.execute(query, (*parameters, limit + 1)):
        if count == limit:
            quality["truncated_sources"].append(source)
            break
        count += 1
        if payload_field is not None:
            body = row[payload_field]
            # The SQL CASE supplies NULL for oversized payloads, preventing
            # even one unbounded blob from entering the Python process.
            if body is None:
                quality["truncated_sources"].append(source+"_oversized_payload")
                continue
            size = len(body.encode("utf-8"))
            _check_budget(deadline)
            if byte_count+size > byte_budget:
                quality["truncated_sources"].append(source+"_payload_budget")
                break
            byte_count += size
        rows.append(row)
    quality["source_rows_read"][source] = quality["source_rows_read"].get(source, 0) + count
    return rows


def _matches_daily_key(row, key):
    # A field declared on an individual bar cannot redirect the request or
    # silently contradict its identity. Missing fields retain the request scope.
    return all(str(row[field]).strip().upper() == key[canonical]
               for field, canonical in (("ticker", "ticker"), ("symbol", "ticker"),
                                        ("instrument_type", "instrument_type"), ("asset_class", "instrument_type"),
                                        ("market", "market"), ("currency", "currency"), ("settlement", "settlement"))
               if field in row)


def _raw_daily(payload, metadata, *, available_at, source, indexes, sessions, cutoff, rejected, deadline):
    if not isinstance(payload, list):
        rejected["HISTORY_PAYLOAD_NO_VERIFICADO"] += 1
        return []
    key = _resolve_identity(metadata.get("ticker", metadata.get("symbol")),
                            metadata.get("instrument_type", metadata.get("asset_class")),
                            metadata.get("settlement"), metadata, indexes, rejected)
    if key is None:
        return []
    if not _matches_daily_key(metadata, key):
        rejected["SOURCE_IDENTITY_NO_VERIFICADO"] += 1
        return []
    result = []
    for i, raw in enumerate(payload):
        if i % 128 == 0:
            _check_budget(deadline)
        if not isinstance(raw, dict):
            rejected["HISTORY_ROW_NO_VERIFICADO"] += 1
            continue
        # Provider date is a daily session label; never synthesize midnight or
        # closing timestamps when its timezone/clock is absent.
        session = str(raw.get("session") or raw.get("date") or "")[:10]
        if session not in sessions:
            rejected["SESSION_OUTSIDE_AUDITED_CUT"] += 1
            continue
        if not _matches_daily_key(raw, key):
            rejected["SOURCE_IDENTITY_NO_VERIFICADO"] += 1
            continue
        try:
            availability = _availability(available_at, metadata, raw)
        except (ValueError, TypeError, OverflowError):
            rejected["SOURCE_TIMESTAMP_NO_VERIFICADO"] += 1
            continue
        clocks = _clock_pair(raw.get("source_at", raw.get("date")), availability, cutoff, rejected)
        if clocks is None:
            continue
        if stamp(clocks[0]) > stamp(available_at):
            rejected["SOURCE_CLOCK_ORDER_INVALID"] += 1
            continue
        if _retired_daily_source(source, *clocks):
            rejected["RETIRED_DAILY_SOURCE_AFTER_CUTOVER"] += 1
            continue
        try:
            if date.fromisoformat(session) != date.fromisoformat(clocks[0][:10]):
                raise ValueError("SESSION_SOURCE_CLOCK_MISMATCH")
        except ValueError:
            rejected["SESSION_SOURCE_CLOCK_MISMATCH"] += 1
            continue
        # A daily total cannot have been received before that audited session
        # closed even if the provider's label denotes its start.
        if not _closed_by(session, key, available_at):
            rejected["DAILY_SESSION_NOT_CLOSED_AT_AVAILABILITY"] += 1
            continue
        result.append({**key, "session": session, "observed_at": clocks[0], "published_at": clocks[1],
                       "source": source, "source_clock_meaning": "PROVIDER_DAILY_SESSION_LABEL",
                       **_daily_metrics(raw, metadata, key, rejected)})
    return result


def _read_daily(connection, tables, indexes, sessions, cutoff, quality, rejected, limit, deadline):
    _check_budget(deadline)
    records, payload_bytes = [], 0
    cut = cutoff.isoformat()
    # A daily total cannot be present before the first audited session.
    # Prune before decoding payloads, retaining the per-row causal checks.
    earliest = min(sessions)
    # The append-only raw archive preserves prior versions even when the latest
    # mutable production_history payload was downloaded after the preopen cut.
    if "historical_raw_archive" in tables:
        rows = _fetch(connection, f"""SELECT CASE WHEN length(CAST(body_json AS BLOB))<={MAX_PAYLOAD_BYTES}
          THEN body_json END AS body_json,recorded_at FROM historical_raw_archive
          WHERE origin='PPI_HISTORY' AND julianday(recorded_at) BETWEEN julianday(?) AND julianday(?)
            AND julianday(recorded_at)<julianday(?)
          ORDER BY julianday(recorded_at) DESC,id DESC LIMIT ?""", (earliest, cut, RETIRED_PPI_END), min(limit, 1000), quality, "historical_raw_archive",
          payload_field="body_json", byte_budget=MAX_TOTAL_PAYLOAD_BYTES, deadline=deadline)
        for row in rows:
            _check_budget(deadline)
            size = len(row["body_json"].encode("utf-8"))
            if size > MAX_PAYLOAD_BYTES or payload_bytes + size > MAX_TOTAL_PAYLOAD_BYTES:
                quality["truncated_sources"].append("historical_raw_archive_payload_budget")
                break
            payload_bytes += size
            wrapper = _object(row["body_json"])
            metadata = _object(wrapper.get("metadata"))
            fields = ("symbol", "asset_class", "settlement", "currency", "market")
            if any(str(wrapper[k]).strip().upper() != str(metadata[k]).strip().upper()
                   for k in fields if k in wrapper and k in metadata):
                rejected["SOURCE_IDENTITY_NO_VERIFICADO"] += 1
                continue
            metadata = {**metadata, **{name: wrapper[name] for name in fields if name in wrapper}}
            try:
                payload = json.loads(wrapper.get("payload_json"))
            except (ValueError, TypeError):
                rejected["HISTORY_PAYLOAD_NO_VERIFICADO"] += 1
                continue
            records.extend(_raw_daily(payload, metadata, available_at=row["recorded_at"],
                source="PPI_PRODUCTION_HISTORY", indexes=indexes, sessions=sessions, cutoff=cutoff, rejected=rejected,
                deadline=deadline))
            if len(records) > limit:
                quality["truncated_sources"].append("daily_output_budget")
                records = records[:limit]
                break
    if "production_history" in tables and len(records) < limit:
        # A recent download may contain only much older sessions. Prune
        # disjoint request ranges before touching the large legacy JSON.
        overlap = ""
        bounds = ()
        if {"date_from", "date_to"} <= _columns(connection, "production_history"):
            overlap = """AND (date(date_to) IS NULL OR date(date_from) IS NULL
                          OR (date(date_to) >= ? AND date(date_from) <= ?))"""
            bounds = (earliest, max(sessions))
        rows = _fetch(connection, f"""SELECT symbol,instrument_type,settlement,downloaded_at,
          CASE WHEN length(CAST(payload_json AS BLOB))<={MAX_PAYLOAD_BYTES}
          THEN payload_json END AS payload_json
          FROM production_history WHERE julianday(downloaded_at) BETWEEN julianday(?) AND julianday(?) AND row_count>0
            AND julianday(downloaded_at)<julianday(?)
          {overlap}
          ORDER BY julianday(downloaded_at) DESC,symbol,instrument_type,settlement LIMIT ?""",
          (earliest, cut, RETIRED_PPI_END, *bounds), min(limit, 10000), quality, "production_history", payload_field="payload_json",
          byte_budget=MAX_TOTAL_PAYLOAD_BYTES-payload_bytes, deadline=deadline)
        for row in rows:
            _check_budget(deadline)
            body = row["payload_json"] or ""
            size = len(body.encode("utf-8"))
            if size > MAX_PAYLOAD_BYTES or payload_bytes + size > MAX_TOTAL_PAYLOAD_BYTES:
                quality["truncated_sources"].append("production_history_payload_budget")
                break
            payload_bytes += size
            try:
                payload = json.loads(body)
            except (ValueError, TypeError):
                rejected["HISTORY_PAYLOAD_NO_VERIFICADO"] += 1
                continue
            records.extend(_raw_daily(payload, dict(row), available_at=row["downloaded_at"],
                source="PPI_PRODUCTION_HISTORY", indexes=indexes, sessions=sessions, cutoff=cutoff, rejected=rejected,
                deadline=deadline))
            if len(records) > limit:
                quality["truncated_sources"].append("daily_output_budget")
                records = records[:limit]
                break
    quality["payload_bytes_read"] = payload_bytes
    return records


def _has_index(connection, table, index):
    return connection.execute("""SELECT 1 FROM sqlite_master
      WHERE type='index' AND tbl_name=? AND name=?""", (table, index)).fetchone() is not None


def _sample_iol_scope(connection, sessions, cutoff, stats, limit):
    """Explain empty exact reads without feeding provider-only siblings to the rank.

    History V2 stores version_known_at as UTC with microseconds. Seek backwards
    from the cut, inspecting at most 128 rows per IOL source, never all revisions.
    """
    if not _has_index(connection, "history_versions_v2", "idx_history_versions_v2_source"):
        stats["sample_index_missing"] += 1
        return
    query = """SELECT date,currency,settlement,observed_at,version_known_at
               FROM history_versions_v2 INDEXED BY idx_history_versions_v2_source
               WHERE source=? AND version_known_at<=?
               ORDER BY version_known_at DESC LIMIT ?"""
    for source in ("IOL_REST", "IOL_MCP"):
        for row in connection.execute(query, (source, cutoff.isoformat(timespec="microseconds"), min(limit, 128))):
            try:
                if not stamp(row["observed_at"]) <= stamp(row["version_known_at"]) <= cutoff:
                    continue
            except (ValueError, TypeError, OverflowError):
                continue
            stats["iol_sample_rows"] += 1
            if row["date"] in sessions:
                stats["iol_sample_in_window"] += 1
                stats["iol_sample_unknown_currency"] += int(row["currency"] == "UNKNOWN")
                stats["iol_sample_unknown_settlement"] += int(row["settlement"] == "UNKNOWN")


def _read_history_versions(connection, tables, indexes, sessions, cutoff, quality, rejected, limit, deadline=None):
    _check_budget(deadline)
    if "history_versions_v2" not in tables:
        if "history_canonical_v2" in tables:
            rejected["APPEND_ONLY_HISTORY_VERSIONS_UNAVAILABLE"] += 1
        return []
    slots = ",".join("?" for _ in sessions)
    scope = ""
    params = ()
    stats = Counter(quality.get("history_version_diagnostics", {}))
    if _has_index(connection, "history_versions_v2", "idx_history_versions_v2_identity"):
        # The index is ordered by the five normalized identity columns
        # before date. Skipping market/currency scans every historical
        # revision of the symbol, including other terms and old sessions.
        # Keep all source siblings in the independent ambiguity check below.
        requests = sorted(indexes[0])
        stats["indexed_sources"] += 1
        stats["searched_identities"] += len(requests)
        scope = """id IN (
          SELECT h.id FROM json_each(?) r CROSS JOIN history_versions_v2 h
          INDEXED BY idx_history_versions_v2_identity
          WHERE h.symbol=json_extract(r.value,'$[0]') AND h.instrument_type=json_extract(r.value,'$[1]')
            AND h.market=json_extract(r.value,'$[2]') AND h.currency=json_extract(r.value,'$[3]')
            AND h.settlement=json_extract(r.value,'$[4]') AND h.date BETWEEN ? AND ?
        ) AND"""
        params = (json.dumps(requests), min(sessions), max(sessions))
    # Filter retired source versions before LIMIT; a late PPI revision may
    # otherwise starve the valid IOL row even if a Python guard rejects it.
    retired_scope = ["date<?", "julianday(observed_at)<julianday(?)"]
    retired_params = [LIVE_SOURCE_ONLY_FROM.isoformat(), RETIRED_PPI_END]
    if "version_known_at" in _columns(connection, "history_versions_v2"):
        retired_scope.append("julianday(version_known_at)<julianday(?)")
        retired_params.append(RETIRED_PPI_END)
    rows = _fetch(connection, f"""SELECT * FROM history_versions_v2
      WHERE {scope} date IN ({slots}) AND julianday(observed_at)<=julianday(?)
        AND (upper(trim(coalesce(source,''))) NOT GLOB 'PPI*' OR ({' AND '.join(retired_scope)}))
      ORDER BY date DESC,julianday(observed_at) DESC,id DESC LIMIT ?""",
      (*params, *sessions, cutoff.isoformat(), *retired_params), limit, quality, "history_versions_v2")
    if scope and not rows:
        stats["empty_exact_queries"] += 1
        _sample_iol_scope(connection, sessions, cutoff, stats, limit)
    records = []
    for sqlite_row in rows:
        _check_budget(deadline)
        row = dict(sqlite_row)
        metadata = _object(row.get("metadata_json"))
        event = metadata.get("source_at") or metadata.get("event_at") or metadata.get("provider_observed_at")
        # The V2 writer puts the native clock in provider_at. The event_at
        # column is just a session label; observed_at is a receipt.
        using_provider = not event
        if using_provider:
            event = row.get("provider_at")
        if not event:
            rejected["HISTORY_SOURCE_EVENT_TIME_NO_VERIFICADO"] += 1
            continue
        if using_provider and (not row.get("version_known_at") or not row.get("price_basis")
                or row["price_basis"] == SOURCE_REPORTED or metadata.get("readiness_implication") == "NONE"
                or not row.get("currency") or metadata.get("currency") != row["currency"]):
            rejected["HISTORY_PROVIDER_SCOPE_NO_VERIFICADO"] += 1
            continue
        # The stored clock is the first engine availability of this immutable
        # version; an earlier provider publication never backdates availability.
        try:
            availability = _availability(row["observed_at"], metadata)
            if "version_known_at" in row:
                known = stamp(row["version_known_at"])
                if not stamp(event) <= stamp(row["observed_at"]) <= known:
                    rejected["SOURCE_CLOCK_ORDER_INVALID"] += 1
                    continue
                availability = max(stamp(availability), known).isoformat()
        except (ValueError, TypeError, OverflowError):
            rejected["SOURCE_TIMESTAMP_NO_VERIFICADO"] += 1
            continue
        clocks = _clock_pair(event, availability, cutoff, rejected)
        if clocks is None:
            continue
        if stamp(clocks[0]).astimezone(TZ).date().isoformat() != row["date"]:
            rejected["SESSION_SOURCE_CLOCK_MISMATCH"] += 1
            continue
        # Include later explicit publication metadata in the retire boundary;
        # SQL above handles the indexed/stored clocks, not nested receipt JSON.
        if _retired_daily_source(row["source"], *clocks):
            rejected["RETIRED_DAILY_SOURCE_AFTER_CUTOVER"] += 1
            continue
        if not _closed_by(row["date"], row, row["observed_at"]):
            rejected["DAILY_SESSION_NOT_CLOSED_AT_AVAILABILITY"] += 1
            continue
        key = _resolve_identity(row["symbol"], row["instrument_type"], row["settlement"], metadata,
                                indexes, rejected, market=row["market"])
        # Metadata must never redirect the stored version to a sibling,
        # including on legacy databases without the covering index.
        if key is not None and ((key["market"], key["currency"]) != (row["market"], row.get("currency"))
                                or not _matches_daily_key(metadata, key)):
            rejected["SOURCE_IDENTITY_NO_VERIFICADO"] += 1
            continue
        if key is not None:
            if using_provider:
                stats["provider_clock_used"] += 1
            records.append({**key, "session": row["date"], "observed_at": clocks[0], "published_at": clocks[1],
                            "source": row["source"], "adjusted": bool(row["adjusted"]),
                            "source_clock_meaning": "EXPLICIT_PROVIDER_EVENT",
                            **_daily_metrics(row, metadata, key, rejected)})
    stats["accepted_versions"] += len(records)
    quality["history_version_diagnostics"] = dict(stats)
    return records


def _reported_unit(row, key, rejected):
    contract = _object(row.get("contract_json"))
    units = {str(x).upper() for x in (row.get("depth_unit"), contract.get("quantity_unit")) if x is not None}
    native = _object(row.get("native_evidence"))
    if "depth_trace" in native and row.get("metadata_source") == "IOL_REST":
        from rc6_iol_market_data import depth_trace_error
        error = depth_trace_error(native, identity(key), row)
        if error:
            rejected[error] += 1
            return "NO_VERIFICADO", error
        # An order's lot/quantity convention cannot repair a missing or
        # conflicting label on the two specific levels from this response.
        if native.get("depth_basis") is None:
            reason = native.get("depth_unit_reason")
            if reason in ("IOL_UNIT_MISSING", "IOL_UNIT_ONE_SIDE", "IOL_UNIT_CONFLICT", "IOL_UNIT_UNSUPPORTED"):
                return "NO_VERIFICADO", reason
            return "NO_VERIFICADO", "IOL_DEPTH_PROJECTION_MISMATCH"
    basis = native.get("depth_basis")
    if basis is not None and row.get("metadata_source") == "IOL_REST":
        if (not isinstance(basis, dict) or native.get("identity") != list(identity(key))
                or basis.get("source") != "IOL_REST_DEPTH_SIZE_UNIT"
                or not re.fullmatch("[0-9a-f]{64}", str(basis.get("digest")))
                or basis.get("book_at") != row["book_at"] or basis.get("received_at") != row["observed_at"]
                or any(basis.get(field) != row[field] for field in ("bid_size", "ask_size"))):
            rejected["DEPTH_EVIDENCE_MISMATCH"] += 1
            return "NO_VERIFICADO", "DEPTH_EVIDENCE_MISMATCH"
        units.add(str(basis.get("unit")).upper())
    if len(units) > 1:
        rejected["DEPTH_UNIT_CONFLICT"] += 1
        return "NO_VERIFICADO", "DEPTH_UNIT_CONFLICT"
    if units:
        unit = next(iter(units))
        if unit in {"UNITS", "SHARES"}:
            return unit, "VERIFIED_" + unit
        return "NO_VERIFICADO", "DEPTH_UNIT_UNSUPPORTED"
    if row.get("metadata_source") != "IOL_REST":
        return "NO_VERIFICADO", "DEPTH_UNIT_ABSENT"
    if key["instrument_type"] not in {"ACCIONES", "CEDEARS", "ETFS"}:
        return "NO_VERIFICADO", "IOL_OUTSIDE_SPOT_UNIT_SCOPE"
    if row.get("oversized_receipt"):
        return "NO_VERIFICADO", "IOL_RECEIPT_OVERSIZE"
    if not native:
        return "NO_VERIFICADO", "IOL_RECEIPT_UNAVAILABLE"
    reason = native.get("depth_unit_reason")
    if (native.get("identity") == list(identity(key)) and reason in (
            "IOL_UNIT_MISSING", "IOL_UNIT_ONE_SIDE", "IOL_UNIT_CONFLICT", "IOL_UNIT_UNSUPPORTED")):
        return "NO_VERIFICADO", reason
    return "NO_VERIFICADO", "IOL_BASIS_UNRECORDED"


def _read_books(connection, tables, indexes, sessions, cutoff, quality, rejected, limit, deadline=None):
    _check_budget(deadline)
    if "market_snapshots" not in tables:
        return []
    needed = {"symbol", "asset_class", "market", "currency", "settlement", "observed_at", "book_at", "bid", "ask", "bid_size", "ask_size"}
    columns = _columns(connection, "market_snapshots")
    if not needed <= columns:
        rejected["BOOK_SCHEMA_NO_VERIFICADO"] += 1
        return []
    fields = sorted(needed | ({"contract_json", "depth_unit", "source", "metadata_source"} & columns))
    if "iol_trade_evidence" in columns:
        fields.append("CASE WHEN length(CAST(iol_trade_evidence AS BLOB))<=4096 THEN iol_trade_evidence END AS native_evidence")
        fields.append("length(CAST(iol_trade_evidence AS BLOB))>4096 AS oversized_receipt")
    # A usable receipt cannot precede its book. Bound both ends of the
    # existing receipt index before sorting by id. Otherwise a quiet close
    # scans every old payload looking for row_limit + 1 matching books.
    indexed = _has_index(connection, "market_snapshots", "idx_rc6_market_snapshot_observed_jd")
    hint = "INDEXED BY idx_rc6_market_snapshot_observed_jd" if indexed else ""
    first, last = (cutoff-timedelta(minutes=15)).isoformat(), cutoff.isoformat()
    rows = _fetch(connection, f"""SELECT {','.join(fields)} FROM market_snapshots {hint}
      WHERE julianday(observed_at) BETWEEN julianday(?) AND julianday(?)
        AND julianday(book_at) BETWEEN julianday(?) AND julianday(?)
      ORDER BY id DESC LIMIT ?""", (first, last, first, last),
      limit, quality, "market_snapshots")
    records, stats = [], Counter()
    for sqlite_row in rows:
        _check_budget(deadline)
        row = dict(sqlite_row)
        clocks = _clock_pair(row["book_at"], row["observed_at"], cutoff, rejected)
        if clocks is None:
            continue
        session = stamp(clocks[0]).astimezone(TZ).date().isoformat()
        if session not in sessions:
            rejected["SESSION_OUTSIDE_AUDITED_CUT"] += 1
            continue
        key = _resolve_identity(row["symbol"], row["asset_class"], row["settlement"], row, indexes, rejected)
        if key is None:
            continue
        bid, ask = _number(row["bid"], positive=True), _number(row["ask"], positive=True)
        bid_size, ask_size = _number(row["bid_size"]), _number(row["ask_size"])
        usable = bid is not None and ask is not None and bid <= ask and bid_size is not None and ask_size is not None and min(bid_size, ask_size) > 0
        # The productive contract has no quantity-unit field. Only an explicit
        # source attestation can establish a unit, never the family or ticker.
        unit, reason = _reported_unit(row, key, rejected)
        stats[reason] += 1
        if unit not in {"SHARES", "UNITS"}:
            rejected["DEPTH_UNIT_NO_VERIFICADO"] += 1
        records.append({**key, "session": session, "observed_at": clocks[0], "published_at": clocks[1],
                        "source": row.get("metadata_source") or row.get("source") or "PPI_MARKETDATA_BOOK", "usable": usable,
                        "spread_bps": (ask-bid)/((ask+bid)/2)*10000 if bid is not None and ask is not None and bid <= ask else None,
                        "depth_units": min(bid_size, ask_size) if bid_size is not None and ask_size is not None else None,
                        "depth_unit": unit})
    quality["depth_unit_diagnostics"] = dict(stats)
    return records


def _iol_activity(connection, books, sessions, cutoff, quality, rejected, limit, deadline):
    """One indexed witness per exact variant/session. A print proves activity,
    never a daily total, an inferred volume unit or a complete closing bar.
    """
    from decimal import Decimal, InvalidOperation
    _check_budget(deadline)
    keys = {identity(row) for row in books if row["source"] == "IOL_REST" and row["usable"]
            and row["market"] == "BYMA" and row["instrument_type"] in {"ACCIONES", "CEDEARS", "ETFS"}}
    if not keys or not _has_index(connection, "market_snapshots", "idx_snapshot_trade_window"):
        return []
    if not {"last", "trade_at", "last_kind", "iol_trade_evidence"} <= _columns(connection, "market_snapshots"):
        return []
    source = "iol_exact_activity"
    keys = sorted(keys)
    # Filter before LIMIT so a later delivery of the same trade cannot erase
    # an earlier receipt. julianday alone rounds to milliseconds at the cut.
    def in_window(value):
        try:
            return start <= stamp(value) <= end
        except (ValueError, TypeError, OverflowError, AttributeError):
            return False
    connection.create_function("rc6_iol_receipt_in_window", 1, in_window)
    sql = """SELECT trade_at,observed_at,last,CASE WHEN length(CAST(iol_trade_evidence AS BLOB))<=4096
               THEN iol_trade_evidence END AS receipt,metadata_source,last_kind
             FROM market_snapshots INDEXED BY idx_snapshot_trade_window
             WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
               AND trade_at IS NOT NULL AND julianday(trade_at) BETWEEN julianday(?) AND julianday(?)
               AND rc6_iol_receipt_in_window(observed_at)
             ORDER BY julianday(trade_at) DESC,julianday(substr(trade_at,1,10)) DESC,id DESC LIMIT 1"""
    rows = []
    seen = 0
    for day in reversed(sessions):
        start = datetime.combine(date.fromisoformat(day), BYMA_PAPER_SPOT_OPEN, TZ)
        end = min(cutoff, datetime.combine(start.date(), BYMA_PAPER_SPOT_CLOSE, TZ))
        for sym, family, market, currency, term in keys:
            if seen >= limit or monotonic() >= deadline:
                if seen < limit:
                    quality["budget_exhausted"].append(source)
                quality["truncated_sources"].append(source)
                quality["source_rows_read"][source] = seen
                return rows
            item = connection.execute(sql, (sym, family, term, currency, market,
                                             start.isoformat(), end.isoformat())).fetchone()
            if item is None:
                continue
            seen += 1
            if item["metadata_source"] != "IOL_REST" or item["last_kind"] != "TRADE":
                continue
            key = (sym, family, market, currency, term)
            receipt = _object(item["receipt"])
            try:
                trade, received = stamp(item["trade_at"]), stamp(item["observed_at"])
                price = Decimal(str(receipt["price"]))
                if (receipt["identity"] != list(key) or not price.is_finite() or price <= 0
                        or price != Decimal(str(item["last"])) or stamp(receipt["trade_at"]) != trade
                        or not re.fullmatch("[0-9a-f]{64}", str(receipt["gateway_generation"]))
                        or not start <= trade <= stamp(receipt["received_at"])
                        <= stamp(receipt["quote_received_at"]) <= received <= end):
                    raise ValueError
            except (KeyError, InvalidOperation, ValueError, TypeError, OverflowError):
                rejected["IOL_EXACT_ACTIVITY_UNVERIFIED"] += 1
                continue
            rows.append({**dict(zip(IDENTITY_FIELDS, key)), "session": day,
                         "source": "IOL_REST_MATCHED_TRADE", "observed_at": trade.isoformat(),
                         "published_at": received.isoformat(), "activity_only": True,
                         "source_clock_meaning": "EXPLICIT_PROVIDER_EVENT"})
    quality["source_rows_read"][source] = seen
    return rows


def _archived_activity(connection, books, sessions, cutoff, occupied, quality, rejected, limit, deadline):
    """Fill missing activity days from exact, hashed IOL trade receipts.

    The candle writer also records observations independent of the retained
    snapshot. Require the stored IOL counter and session evidence. TS is
    neither an end-of-day aggregate nor a unit on the order book.
    """
    from rc6_iol_intraday import FRESH_SECONDS, TRADE_SAMPLE_IDENTITY_SQL
    index = "idx_iol_trade_sample_identity_time"
    if not _has_index(connection, "historical_raw_archive", index):
        return []
    keys = {identity(row) for row in books if row["source"] == "IOL_REST" and row["usable"]
            and row["market"] == "BYMA" and row["instrument_type"] in {"ACCIONES", "CEDEARS", "ETFS"}}
    query = f"""SELECT row_key,body_hash,recorded_at,
                       CASE WHEN length(CAST(body_json AS BLOB))<=4096 THEN body_json END AS body
                  FROM historical_raw_archive INDEXED BY {index}
                 WHERE origin='IOL_REST_TRADE_SAMPLE' AND quality='SAMPLED'
                   AND {TRADE_SAMPLE_IDENTITY_SQL}=? AND recorded_at BETWEEN ? AND ?
                 ORDER BY recorded_at DESC,id DESC LIMIT 1"""
    rows = []
    stage = "iol_archived_activity"
    hashes = re.compile("[0-9a-f]{64}")
    requests = [(key, json.dumps(key, ensure_ascii=False, separators=(",", ":"))) for key in sorted(keys)]
    for day in reversed(sessions):
        start = datetime.combine(date.fromisoformat(day), BYMA_PAPER_SPOT_OPEN, TZ)
        end = min(cutoff, datetime.combine(start.date(), BYMA_PAPER_SPOT_CLOSE, TZ))
        bounds = tuple(stamp(clock).isoformat(timespec="microseconds") for clock in (start, end))
        for key, encoded in requests:
            if (key, day) in occupied:
                continue
            if quality["source_rows_read"].get(stage, 0) >= limit or monotonic() >= deadline:
                if monotonic() >= deadline:
                    quality["budget_exhausted"].append(stage)
                quality["truncated_sources"].append(stage)
                return rows
            item = connection.execute(query, (encoded, *bounds)).fetchone()
            if item is None:
                continue
            quality["source_rows_read"][stage] = quality["source_rows_read"].get(stage, 0) + 1
            try:
                raw = item["body"]
                body = _object(raw)
                counter = body["iol_day_counter"]
                trade, received = stamp(body["trade_at"]), stamp(item["recorded_at"])
                if (body["identity"] != list(key) or body["wire_sha256"] != item["row_key"]
                        or hashlib.sha256(raw.encode()).hexdigest() != item["body_hash"]
                        or not all(hashes.fullmatch(value) for value in (
                            item["row_key"], counter["gateway_generation"], counter["stream_session"]))
                        or _number(body["price"], positive=True) is None
                        or _number(counter["nominals"], positive=True) is None
                        or not start <= trade <= received <= end
                        or (received - trade).total_seconds() > FRESH_SECONDS):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError, AttributeError, RecursionError):
                rejected["IOL_ARCHIVED_ACTIVITY_UNVERIFIED"] += 1
                continue
            rows.append({**dict(zip(IDENTITY_FIELDS, key)), "session": day, "activity_only": True,
                         "source": "IOL_REST_TRADE_SAMPLE", "observed_at": trade.isoformat(),
                         "published_at": received.isoformat(), "receipt_sha256": item["body_hash"],
                         "source_clock_meaning": "EXPLICIT_PROVIDER_EVENT"})
    return rows


def _read_intraday(connection, tables, indexes, sessions, cutoff, quality, rejected, limit, deadline=None):
    _check_budget(deadline)
    if "ppi_intraday_points" not in tables:
        return []
    recent = sessions[-INTRADAY_SESSIONS:]
    earliest = datetime.combine(date.fromisoformat(recent[0]), BYMA_PAPER_SPOT_OPEN, TZ)
    rows = _fetch(connection, """SELECT * FROM ppi_intraday_points
      WHERE julianday(event_at)>=julianday(?) AND julianday(event_at)<=julianday(?)
        AND julianday(first_received_at)<=julianday(?) AND julianday(last_verified_at)<=julianday(?)
      ORDER BY julianday(event_at) DESC,symbol,asset_class,market,currency,settlement LIMIT ?""",
      (earliest.isoformat(), cutoff.isoformat(), cutoff.isoformat(), cutoff.isoformat()),
      limit, quality, "ppi_intraday_points")
    records = []
    for sqlite_row in rows:
        _check_budget(deadline)
        row = dict(sqlite_row)
        clocks = _clock_pair(row["event_at"], row["last_verified_at"], cutoff, rejected)
        if clocks is None:
            continue
        try:
            first = stamp(row["first_received_at"])
            if not stamp(clocks[0]) <= first <= stamp(clocks[1]):
                raise ValueError("INTRADAY_AVAILABILITY_CLOCK_ORDER_INVALID")
        except (ValueError, TypeError, OverflowError):
            rejected["INTRADAY_AVAILABILITY_CLOCK_ORDER_INVALID"] += 1
            continue
        observed = stamp(clocks[0]).astimezone(TZ)
        session = observed.date().isoformat()
        if session not in recent:
            rejected["SESSION_OUTSIDE_AUDITED_CUT"] += 1
            continue
        minute = (observed-datetime.combine(observed.date(), BYMA_PAPER_SPOT_OPEN, TZ)).total_seconds()/60
        if minute < 0 or minute >= 390 or minute != int(minute):
            rejected["INTRADAY_SESSION_MINUTE_NO_VERIFICADO"] += 1
            continue
        key = _resolve_identity(row["symbol"], row["asset_class"], row["settlement"], row, indexes, rejected)
        price = _number(row["price"], positive=True)
        if key is None or price is None:
            rejected["INTRADAY_PRICE_NO_VERIFICADO"] += int(price is None)
            continue
        record = {**key, "session": session, "minute_of_session": int(minute),
                  "observed_at": clocks[0], "published_at": clocks[1], "source": row["source"],
                  "price": price, "volume_unit": "NO_VERIFICADO", "volume_semantics": "NO_VERIFICADO"}
        # Most productive rows contain interval volume without an explicit unit.
        # A cumulative profile is accepted only if both meanings are explicit.
        unit = str(row.get("volume_unit") or "NO_VERIFICADO").upper()
        semantics = str(row.get("volume_semantics") or "NO_VERIFICADO").upper()
        cumulative = _number(row.get("cumulative_volume"))
        if unit in {"SHARES", "UNITS"} and semantics == "CUMULATIVE" and cumulative is not None:
            record.update(volume_unit=unit, volume_semantics=semantics, cumulative_volume=cumulative)
        else:
            rejected["INTRADAY_VOLUME_PROFILE_NO_VERIFICADO"] += 1
        records.append(record)
    return records


def _chosen_daily(records):
    # Reconstruct historical authority at the cut. Retired provider records
    # are historical only and cannot replace post-cutover native evidence.
    chosen = {}
    for row in records:
        if _retired_daily_source(row["source"], row["observed_at"], row["published_at"]):
            continue
        key = (identity(row), row["session"])
        ordering = (bool(row.get("adjusted")), -source_rank(row["source"]), stamp(row["published_at"]), stamp(row["observed_at"]))
        if key not in chosen or ordering > chosen[key][0]:
            chosen[key] = ordering, row
    return [chosen[key][1] for key in sorted(chosen)]


def build_preopen_inputs(database, history_database=None, *, as_of, session_open, cutoff,
                         row_limit=50000, query_budget_seconds=2.0, knowledge_cutoff=None):
    """Read real previous-session inputs for rank_tradeability/anomaly_events.

    The prior PAPER close bounds the calendar, books and trade witnesses.
    Only daily history may incorporate later releases known by knowledge_cutoff
    (by default the same close). A bounded/locked/missing source is explicit
    in ``quality``. No Store constructor, provider call, schema change or write.
    """
    at, opening, cut = stamp(as_of), stamp(session_open), stamp(cutoff)
    if not cut < at < opening or cut.date() >= opening.date():
        raise ValueError("PREOPEN_CUT_READ_OPEN_ORDER_REQUIRED")
    known = cut if knowledge_cutoff is None else stamp(knowledge_cutoff)
    if not cut <= known <= at:
        raise ValueError("PREOPEN_KNOWLEDGE_OUTSIDE_CUT_AND_READ")
    if not 1 <= row_limit <= 100000 or not 0 < query_budget_seconds <= 2:
        raise ValueError("INVALID_PREOPEN_READ_BUDGET")
    sessions, calendar_status = _audited_sessions(cut, opening, at)
    quality = {"status": "NO_VERIFICADO", "calendar_status": calendar_status,
               "calendar_source": calendar.FUENTE_OFICIAL,
               "calendar_audited_at": calendar.CALENDARIO_AUDITADO_EL.isoformat(),
               "cutoff": cut.isoformat(), "knowledge_cutoff": known.isoformat(),
               "source_database_effect": "READ_ONLY",
               "history_database_effect": "READ_ONLY" if history_database is not None else "NOT_CONFIGURED",
               "source_rows_read": {}, "truncated_sources": [], "unavailable_sources": [],
               "budget_exhausted": [], "read_errors": {},
               "catalog_view": "ALL_READY_PAPER_IDENTITIES_UNCHANGED",
               "daily_clock_policy": "EXPLICIT_PROVIDER_CLOCK_AND_REAL_ENGINE_AVAILABILITY",
               "intraday_revision_policy": "CURRENT_STORED_REVISION_AVAILABLE_BY_CUTOFF",
               "volume_policy": "EXPLICIT_UNIT_AND_SEMANTICS_REQUIRED",
               "real_orders_sent": 0}
    # Keep old replays reproducible. Timings are operational metadata of
    # the versioned read only, outside the rank and its input fingerprint.
    if knowledge_cutoff is not None:
        quality["stage_ms"] = {}
    rejected = Counter()
    records, books, intraday, activity = [], [], [], []
    deadline = monotonic()+query_budget_seconds
    # Safety failures and catalogue truncation are contract violations, not
    # ordinary unavailable optional evidence, and must propagate to the worker.
    with _stage(quality, "trading", "total", deadline), _source(database, deadline) as connection:
        indexes = None
        with _stage(quality, "trading", "catalog", deadline):
            tables = _tables(connection)
            if not exact_paper_ledger_zero(connection):
                raise ValueError("PAPER_SAFETY_REQUIRED")
            catalog = _fetch(connection, """SELECT ticker,instrument_type,market,currency,settlement
              FROM financial_instrument_catalog WHERE status='AVAILABLE' AND capability LIKE 'READY_PAPER%'
              ORDER BY instrument_type,market,currency,ticker,settlement LIMIT ?""", (), row_limit, quality, "catalog")
            if "catalog" in quality["truncated_sources"]:
                raise ValueError("CATALOG_READ_TRUNCATED")
            source_catalog = _fetch(connection, """SELECT ticker,instrument_type,market,currency,settlement
              FROM financial_instrument_catalog WHERE status='AVAILABLE'
              ORDER BY instrument_type,market,currency,ticker,settlement LIMIT ?""", (), row_limit, quality, "source_catalog")
            if "source_catalog" in quality["truncated_sources"]:
                raise ValueError("SOURCE_CATALOG_READ_TRUNCATED")
            indexes = _identity_indexes([dict(row) for row in catalog], [dict(row) for row in source_catalog])
            quality["ready_catalog_count"] = len(catalog)
        if sessions and indexes is not None:
            # Consume the same bounded read snapshot for books and activity.
            # Neither the legacy payloads nor a locked optional history DB
            # may erase a successful exact read or prevent the next one.
            with _stage(quality, "trading", "books", deadline):
                books = _read_books(connection, tables, indexes, set(sessions), cut, quality,
                                    rejected, row_limit, deadline)
            with _stage(quality, "trading", "trading_versions", deadline):
                records.extend(_read_history_versions(connection, tables, indexes, sessions, known,
                                                       quality, rejected, row_limit, deadline))
            if history_database is not None:
                with _stage(quality, "history", "history_versions", deadline), _source(history_database, deadline) as store:
                    records.extend(_read_history_versions(store, _tables(store), indexes, sessions, known,
                                                           quality, rejected, row_limit, deadline))
            with _stage(quality, "trading", "iol_exact_activity", deadline):
                activity = _iol_activity(connection, books, sessions, cut, quality, rejected, row_limit, deadline)
            with _stage(quality, "trading", "intraday", deadline):
                intraday = _read_intraday(connection, tables, indexes, sessions, cut,
                                          quality, rejected, row_limit, deadline)
            with _stage(quality, "trading", "legacy_daily", deadline):
                records.extend(_read_daily(connection, tables, indexes, set(sessions), known,
                                           quality, rejected, row_limit, deadline))
            if books and knowledge_cutoff is not None and monotonic() < deadline:
                with _stage(quality, "trading", "iol_archived_activity", deadline):
                    occupied = {(identity(row), row["session"]) for row in [*records, *activity]}
                    additions = _archived_activity(connection, books, sessions, cut, occupied, quality,
                        rejected, row_limit - quality["source_rows_read"].get("iol_exact_activity", 0), deadline)
                    activity.extend(additions)
                    quality["iol_archived_activity_only"] = len(additions)
    history = _chosen_daily(records)
    occupied = {(identity(row), row["session"]) for row in history}
    added = [row for row in activity if (identity(row), row["session"]) not in occupied]
    quality["iol_activity_only"] = len(added)
    has_daily = bool(history)
    history.extend(added)
    quality["truncated_sources"] = sorted(set(quality["truncated_sources"]))
    quality["rejected_inputs"] = dict(sorted(rejected.items()))
    quality["accepted_rows"] = {"history": len(history), "preopen_observations": len(books), "intraday_history": len(intraday)}
    if (calendar_status == "VERIFIED_INPUT" and has_daily and books
            and not quality["truncated_sources"] and not quality["unavailable_sources"]
            and not any("NO_VERIFICADO" in reason for reason in rejected)):
        quality["status"] = "VERIFIED_INPUT"
    return {"history": history, "preopen_observations": books, "sessions": sessions,
            "intraday_history": intraday, "quality": quality}
