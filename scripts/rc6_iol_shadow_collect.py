"""Rotating read-only IOL SHADOW collection for the RC6 operational universe.

The collector is observational only.  It never changes PAPER readiness, signals,
sizing or order routing.  Coverage is defined by the active universe cycle, not
by arbitrary rows accumulated in cache across older cycles.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import signal
import sqlite3
import stat
from time import monotonic_ns
from typing import Any

from iol_rest_readonly_rc6 import IOLRestError, SOURCE as REST_SOURCE
from iol_shadow_collector_rc6 import (CollectionPolicy, _atomic_json, exact_t1_observation_phase,
                                      is_late_observation_window,
                                      is_operational_market_window,
                                      is_verified_t1_reference_window, run_batch)
import rc6_iol_family_reference as family_reference
from rc6_iol_market_gateway import IOLGatewayReferenceClient
from rc6_ppi_shared_feed import SharedFeedUnavailable
from rc6_source_consolidation import consolidate
from rc6_validation_runtime import IDENTITY, bind_deploy

DEFAULT_UNIVERSE = ("GGAL", "YPFD", "PAMP", "BMA", "BBAR", "SUPV", "CEPU", "AAPL")
DEFAULT_ROOT = Path(os.getenv("POROTA_IOL_SHADOW_ROOT", "/opt/porota-trading/data/market"))
DEFAULT_DB = os.getenv("POROTA_IOL_OPERATIONAL_DB", "/opt/porota-trading/data/paper_v17/observer_v17.db")
BATCH_SIZE = 12
PRIMARY_MAX_AGE_SECONDS = 300
LATE_CATALOG_MAX_ROWS = 20000


AUDIT_FAMILIES = frozenset({
    "ACCIONES", "CEDEARS", "BONOS", "ON", "OBLIGACIONES", "LETRAS", "CAUCIONES",
    "ETF", "ETFS", "FUTUROS", "OPCIONES", "INDICES", "FCI", "LICITACIONES",
})

def _read_operational_catalog() -> list[str] | None:
    """Read every catalog identity admitted for PAPER/SHADOW observation."""
    try:
        conn = sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=10)
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute(
            "SELECT DISTINCT ticker FROM financial_instrument_catalog "
            "WHERE status='AVAILABLE' AND upper(instrument_type) IN ("
            + ",".join("?" for _ in AUDIT_FAMILIES)
            + ") AND trim(ticker)<>'' ORDER BY ticker",
            tuple(sorted(AUDIT_FAMILIES)),
        ).fetchall()
        conn.close()
        return sorted({str(row[0]).strip().upper() for row in rows if row and row[0]})
    except sqlite3.Error:
        return None


def _read_auditable_catalog() -> list[str] | None:
    """Read every AVAILABLE family for complementary IOL observation only."""
    try:
        conn = sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=10)
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute(
            "SELECT DISTINCT ticker FROM financial_instrument_catalog "
            "WHERE status='AVAILABLE' AND upper(instrument_type) IN ("
            + ",".join("?" for _ in AUDIT_FAMILIES)
            + ") AND trim(ticker)<>''",
            tuple(sorted(AUDIT_FAMILIES)),
        ).fetchall()
        # Contract evidence can contain families not yet admitted to the
        # operational catalog. Include those identifiers for IOL observation,
        # while keeping them fail-closed for trading.
        evidence_rows = conn.execute(
            "SELECT DISTINCT ticker FROM contract_evidence "
            "WHERE trim(ticker)<>'' AND ticker<>'*'"
        ).fetchall()
        candidate_rows = conn.execute(
            "SELECT DISTINCT ticker FROM candidate_universe "
            "WHERE trim(ticker)<>'' AND upper(instrument_type) IN ("
            + ",".join("?" for _ in AUDIT_FAMILIES)
            + ")",
            tuple(sorted(AUDIT_FAMILIES)),
        ).fetchall()
        conn.close()
        return sorted({
            str(row[0]).strip().upper()
            for row in [*rows, *evidence_rows, *candidate_rows]
            if row and row[0]
        })
    except sqlite3.Error:
        return None

def _evidence_universe_with_source() -> tuple[list[str], str]:
    configured = sorted({item.strip().upper() for item in
                         os.getenv("POROTA_IOL_EVIDENCE_UNIVERSE", "").split(",") if item.strip()})
    catalog = _read_auditable_catalog()
    if configured and catalog is not None:
        selected = sorted(set(configured) & set(catalog))
        return selected, "CONFIGURED_AUDITABLE_SUBSET"
    if catalog is not None:
        return catalog, "ALL_AUDITABLE_CATALOG"
    return [], "AUDITABLE_CATALOG_UNAVAILABLE"

def _operational_universe_with_source() -> tuple[list[str], str]:
    """Configured symbols may narrow the allowed universe, never widen it."""
    configured = sorted({item.strip().upper() for item in
                         os.getenv("POROTA_IOL_SHADOW_UNIVERSE", "").split(",") if item.strip()})
    catalog = _read_operational_catalog()
    allowed = set(catalog) if catalog is not None else set(DEFAULT_UNIVERSE)
    if configured:
        selected = sorted(set(configured) & allowed)
        if selected:
            return selected, "CONFIGURED_OPERATIONAL_SUBSET" if catalog is not None else "CONFIGURED_FALLBACK_SUBSET"
        return [], "CONFIGURED_UNIVERSE_REJECTED_BY_SCOPE"
    if catalog is not None:
        return (catalog, "OBSERVER_OPERATIONAL_CATALOG") if catalog else ([], "OPERATIONAL_CATALOG_EMPTY")
    return list(DEFAULT_UNIVERSE), "EMERGENCY_FALLBACK_8"
def _operational_universe() -> list[str]:
    """Compatibility API: callers needing provenance use the explicit helper."""
    return _operational_universe_with_source()[0]


def _late_verified_universe_with_source(now: datetime, scope: str) -> tuple[list[str], str]:
    """In restricted sessions, admit only exact BYMA/T+1 identities verified by PPI.

    BYMA COM19031 (02-Nov-2026, replacing COM19024) does not extend immediate
    settlement, fixed income, cauciones or every future to 18:00. Its separate
    PPT/SENEBI intraday limit is 17:30, NOT a limit on regular T+1 equities.
    This IOL adapter requests term=t1, so broader
    family-only catalog queries are unsafe. No emergency ticker fallback,
    IOL reauthentication, writes to the DB or PAPER admission occur here.
    """
    phase = exact_t1_observation_phase(now)
    if phase is None:
        return [], "NOT_LATE_WINDOW"
    try:
        conn = sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=2)
        try:
            conn.execute("PRAGMA query_only=ON")
            rows = conn.execute(
                "SELECT ticker,instrument_type,market,currency,settlement,settlement_source "
                "FROM financial_instrument_catalog WHERE status='AVAILABLE' "
                "AND upper(trim(market))='BYMA' AND upper(trim(settlement))='A-24HS' "
                "AND trim(ticker)<>'' ORDER BY ticker LIMIT ?",
                (LATE_CATALOG_MAX_ROWS + 1,),
            ).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return [], "LATE_EXACT_CATALOG_UNAVAILABLE"
    if len(rows) > LATE_CATALOG_MAX_ROWS:
        return [], "LATE_CATALOG_CAPACITY_UNVERIFIED"
    identities: dict[str, set[tuple[str, ...]]] = {}
    eligible = set()
    for ticker, family, market, currency, settlement, provenance in rows:
        symbol = str(ticker).strip().upper()
        identity = tuple(str(value).strip().upper() for value in (family, market, currency, settlement))
        # Check collisions across every key on the provider's symbol/market/T1
        # route, including rows whose family or currency cannot be admitted.
        identities.setdefault(symbol, set()).add(identity)
        if identity[2] in {"ARS", "USD"} and is_verified_t1_reference_window(
                now, family=family, market=market, settlement=settlement,
                settlement_source=provenance):
            eligible.add(symbol)
    eligible = {symbol for symbol in eligible if len(identities[symbol]) == 1}
    key = "POROTA_IOL_EVIDENCE_UNIVERSE" if scope == "AUDIT_ALL" else "POROTA_IOL_SHADOW_UNIVERSE"
    configured = {symbol.strip().upper() for symbol in os.getenv(key, "").split(",")
                  if symbol.strip()}
    if configured:
        eligible &= configured
    source = "PPI_EXACT_BYMA_T1_LATE_SESSION" if phase == "LATE_T1" else "PPI_EXACT_BYMA_T1_WITHOUT_SETTLEMENT"
    return sorted(eligible), source


def _fingerprint(universe: list[str]) -> str:
    return sha256(",".join(universe).encode("utf-8")).hexdigest()[:16]




def _priority_symbols(universe: list[str]) -> list[str]:
    """Return observed hot/candidate/position symbols without widening scope."""
    allowed = set(universe)
    counts: dict[str, int] = {}
    candidates: list[str] = []
    positions: list[str] = []
    try:
        conn = sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=3)
        conn.execute("PRAGMA query_only=ON")
        tables = {str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "decision_evidence_snapshots" in tables:
            rows = conn.execute(
                "SELECT payload_json FROM decision_evidence_snapshots "
                "WHERE captured_at >= datetime('now','-390 minutes') "
                "ORDER BY captured_at DESC LIMIT 3000").fetchall()
            for (raw,) in rows:
                try:
                    payload = json.loads(raw or "{}")
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                decision = payload.get("decision") if isinstance(payload, dict) else {}
                symbol = str(decision.get("symbol") or "").strip().upper()
                if symbol not in allowed:
                    continue
                counts[symbol] = counts.get(symbol, 0) + 1
                action = str(decision.get("final_result") or decision.get("action") or "").upper()
                if action in {"BUY", "OPEN", "OPENED_SIMULATED", "ENTER"}:
                    candidates.append(symbol)
        if "paper_positions" in tables:
            for (symbol,) in conn.execute(
                "SELECT DISTINCT symbol FROM paper_positions "
                "WHERE upper(COALESCE(status,'')) IN ('OPEN','ACTIVE','OPENED','OPENED_SIMULATED')"):
                symbol = str(symbol or "").strip().upper()
                if symbol in allowed:
                    positions.append(symbol)
        conn.close()
    except (sqlite3.Error, OSError):
        return []
    ordered: list[str] = []
    for symbol in positions + candidates + [
        symbol for symbol, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]:
        if symbol in allowed and symbol not in ordered:
            ordered.append(symbol)
    return ordered[:BATCH_SIZE]


def _rotation(universe: list[str], fingerprint: str, source: str | None = None) -> tuple[list[str], int, dict[str, Any]]:
    state_path = DEFAULT_ROOT / "iol_shadow_rotation.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    if (state.get("universe_fingerprint") != fingerprint or state.get("transport") != REST_SOURCE
            or int(state.get("universe_size") or 0) != len(universe)):
        state = {"schema_version": 3, "cycle_id": 1, "next_index": 0, "seen": []}
    universe_set = set(universe)
    seen = {str(x).upper() for x in state.get("seen", []) if str(x).upper() in universe_set}
    if len(seen) >= len(universe):
        seen = set()
        state = {"schema_version": 3, "cycle_id": int(state.get("cycle_id") or 0) + 1,
                 "next_index": 0, "seen": [], "family_first": state.get("family_first", True),
                 "catalog_cursor": state.get("catalog_cursor", 0),
                 "catalog_cold_turn": state.get("catalog_cold_turn", False)}
    build = os.getenv("POROTA_BUILD_SHA")
    tree = os.getenv("POROTA_CANDIDATE_TREE_SHA")
    now = datetime.now(timezone.utc)
    marker = bind_deploy(DEFAULT_ROOT.parent, build=build, tree=tree, now=now)
    release = {key: marker[key] for key in IDENTITY if key in marker}
    started = _parse_time(state.get("generation_started_at"))
    # A retry of the same package keeps every release ID. Match the
    # validator's installation boundary without restarting the rotation.
    installed = _parse_time(marker.get("recorded_at"))
    if (state.get("release") != release or state.get("universe_source") != source
            or started is None or started > now or (installed and started < installed)):
        state.update(generation_started_at=now.isoformat(), release=release, universe_source=source)
    start = int(state.get("next_index") or 0) % max(1, len(universe))
    priority = _priority_symbols(universe)
    selected_priority = [symbol for symbol in priority if symbol not in seen][:BATCH_SIZE]
    background = [
        universe[(start + offset) % len(universe)]
        for offset in range(len(universe))
        if universe[(start + offset) % len(universe)] not in selected_priority
        and universe[(start + offset) % len(universe)] not in seen
    ][:max(0, BATCH_SIZE - len(selected_priority))]
    selected = selected_priority + background
    state["seen"] = sorted(seen)
    state["background_count"] = len(background)
    state["priority_count"] = len(selected_priority)
    return selected, start, state


def _commit_rotation(universe: list[str], fingerprint: str, start: int, selected: list[str],
                     state: dict[str, Any], *, persist=True) -> dict[str, Any]:
    seen = {str(x).upper() for x in state.get("seen", [])}
    background_count = int(state.get("background_count") or 0)
    # run_batch records an outcome for every selected symbol before returning;
    # READY and UNAVAILABLE both count as attempted cycle coverage.
    seen.update(str(symbol).upper() for symbol in selected)
    committed = {
        "schema_version": 3,
        "transport": REST_SOURCE,
        "universe_size": len(universe),
        "universe_fingerprint": fingerprint,
        "cycle_id": int(state.get("cycle_id") or 1),
        "next_index": (start + background_count) % len(universe) if background_count else start,
        "seen": sorted(seen),
        "priority_count": int(state.get("priority_count") or 0),
        "background_count": background_count,
        "family_first": state.get("family_first", True),
        "catalog_cursor": state.get("catalog_cursor", 0),
        "catalog_cold_turn": state.get("catalog_cold_turn", False),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "generation_started_at": state.get("generation_started_at"),
        "release": state.get("release"),
        "universe_source": state.get("universe_source"),
    }
    if persist:
        _atomic_json(DEFAULT_ROOT / "iol_shadow_rotation.json", committed)
    return committed

def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo and parsed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _primary_sqlite_rows(conn, selected, schema, source_rank):
    """Project the original newest 20k rows, then filter source without broadening scope.

    In the installed schema almost all rows are ledger-labelled PRODUCTION_PAPER,
    not explicit PPI provider evidence. Avoid materializing their quote fields
    and Python dictionaries. Keep the original cap on *all* rows, not on PPI
    rows, and read the ID/source and payload from one SQLite read transaction.
    Legacy schemas without the exact integer primary key use the former read.
    """
    columns = {str(row[1]) for row in schema}
    order = "id DESC" if "id" in columns else "rowid DESC"
    integer_id = any(row[1] == "id" and str(row[2]).upper() == "INTEGER" and row[5] == 1
                     for row in schema) and sum(bool(row[5]) for row in schema) == 1
    # INTEGER PRIMARY KEY DESC and legacy WITHOUT ROWID schemas can expose a
    # separate PK index. Do not assume rowid alias/null semantics for them.
    rowid_alias = integer_id and not any(row[3] == "pk" for row in
                                        conn.execute("PRAGMA index_list(market_snapshots)"))
    if not rowid_alias or "source" not in columns:
        rows = conn.execute(f"SELECT {', '.join(selected)} FROM market_snapshots ORDER BY {order} LIMIT 20001").fetchall()
        return rows[:20000], len(rows) > 20000
    if not conn.in_transaction:
        conn.execute("BEGIN")
    latest = conn.execute("SELECT id,source FROM market_snapshots ORDER BY id DESC LIMIT 20001").fetchall()
    # SQLite values are immutable primitives. Cache the exact Python rank per
    # observed value; do not translate it to a weaker SQL LIKE/UPPER filter.
    allowed_sources = {}
    ids = []
    for row_id, source in latest[:20000]:
        if source not in allowed_sources:
            allowed_sources[source] = not source or source_rank(source) == 0
        if allowed_sources[source]:
            ids.append(row_id)
    rows = []
    for offset in range(0, len(ids), 500):
        chunk = ids[offset:offset + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(conn.execute(f"SELECT {', '.join(selected)} FROM market_snapshots "
                                 f"WHERE id IN ({placeholders}) ORDER BY id DESC", chunk))
    return rows, len(latest) > 20000

def _primary_snapshot() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    from rc6_dynamic_universe.sources import _canonical_identity
    from rc6_shadow_runtime.source_authority import native_time, receipt_time, source_rank

    current = datetime.now(timezone.utc)

    def bind(records, *, capture=None):
        by_symbol, reviews = {}, []
        for record in records:
            row = dict(record)
            native = _parse_time(native_time(row))
            received = _parse_time(receipt_time(row) or capture)
            try:
                key = tuple(_canonical_identity(row))
            except (ValueError, TypeError):
                if len(reviews) < 1000:
                    reviews.append({"symbol": row.get("symbol"), "reason": "EXACT_IDENTITY_REQUIRED", "identity_assigned": False})
                continue
            if not native or not received or not native <= received <= current or not 0 <= (current-native).total_seconds() <= PRIMARY_MAX_AGE_SECONDS:
                if len(reviews) < 1000:
                    reviews.append({"symbol": key[0], "identity": list(key), "reason": "NATIVE_QUOTE_CLOCK_MISSING_STALE_OR_UNAVAILABLE", "identity_assigned": False})
                continue
            row.update(provider_observed_at=native.isoformat(), captured_at=received.isoformat(),
                       canonical_identity=list(key), provider_clock_basis="NATIVE_EVENT_TIME")
            by_symbol.setdefault(key[0], {}).setdefault(key, []).append(row)
        values = {}
        for symbol, identities in by_symbol.items():
            if len(identities) != 1:
                reviews.append({"symbol": symbol, "identities": [list(key) for key in sorted(identities)],
                                "reason": "MULTIPLE_CURRENCY_MARKET_SETTLEMENT_IDENTITIES", "identity_assigned": False})
                continue
            candidates = next(iter(identities.values()))
            latest = max(_parse_time(row["captured_at"]) for row in candidates)
            candidates = [row for row in candidates if _parse_time(row["captured_at"]) == latest]
            # Same receipt with incompatible observations cannot select a scalar.
            signatures = {json.dumps({name: row.get(name) for name in ("last", "bid", "ask", "bid_size", "ask_size", "provider_observed_at", "book_at")}, sort_keys=True) for row in candidates}
            if len(signatures) != 1:
                reviews.append({"symbol": symbol, "reason": "DUPLICATE_SOURCE_EVIDENCE_CONFLICT", "identity_assigned": False})
                continue
            values[symbol] = candidates[0]
        return values, reviews[:1000]

    for candidate in (os.getenv("POROTA_PRIMARY_LAST_CACHE_PATH", "").strip(), str(DEFAULT_ROOT / "primary_last.json"), "/app/data/market/primary_last.json"):
        if not candidate:
            continue
        try:
            payload = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        raw = payload.get("quotes_by_symbol") or payload.get("last_by_symbol")
        capture = payload.get("received_at") or payload.get("captured_at") or payload.get("observed_at") or payload.get("refreshed_at")
        source = str(payload.get("source") or "").upper()
        records = []
        for symbol, quote in raw.items() if isinstance(raw, dict) else []:
            row = dict(quote) if isinstance(quote, dict) else {"last": quote}
            row.setdefault("symbol", str(symbol).strip().upper())
            if row["symbol"] != str(symbol).strip().upper():
                row["ticker"] = str(symbol).strip().upper()  # explicit conflicting claim, never overwrite
            if payload.get("market"):
                row.setdefault("market", payload["market"])
            records.append(row)
        values, reviews = bind(records, capture=capture)
        if source_rank(source) != 0:
            values = {}
        return values, {"state": "READY" if values else "UNAVAILABLE", "source": source or "UNKNOWN",
            "market": payload.get("market") or "UNKNOWN", "capture_observed_at": capture,
            "capture_clock_basis": "AVAILABILITY_ONLY", "provider_clock_basis": "PER_ROW_NATIVE_EVENT_TIME",
            "identity_binding": "EXACT_FIVE_PART_IDENTITY", "identity_reviews": reviews,
            "provider_available": None, "reason": "OK" if values else "PRIMARY_CACHE_NATIVE_CLOCK_OR_IDENTITY_NO_VERIFICADO"}

    # Existing SQLite read-only fallback. LAST requires trade_at; BOOK keeps its
    # independent book_at. observed_at is receipt and never provider time.
    for database in (os.getenv("POROTA_OBSERVER_DB", "").strip(), DEFAULT_DB,
                     "/opt/porota-trading/data/paper_v17/observer_v17.db", "/app/data/paper_v17/observer_v17.db"):
        if not database:
            continue
        conn = None
        try:
            conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=10)
            conn.execute("PRAGMA query_only=ON")
            schema = conn.execute("PRAGMA table_info(market_snapshots)").fetchall()
            columns = {str(row[1]) for row in schema}
            if not {"symbol", "last"}.issubset(columns):
                continue
            selected = [name for name in ("id", "source", "symbol", "asset_class", "settlement", "currency", "market",
                "observed_at", "trade_at", "book_at", "bid", "ask", "bid_size", "ask_size", "last") if name in columns]
            rows, read_truncated = _primary_sqlite_rows(conn, selected, schema, source_rank)
            index = {name: position for position, name in enumerate(selected)}
            records = []
            for raw in rows:
                row = {name: raw[position] for name, position in index.items() if raw[position] is not None}
                if row.get("source") and source_rank(row["source"]) != 0:
                    continue
                # Never infer a currency/market/settlement from a ticker or default.
                row["source_at"] = row.get("trade_at")
                row["received_at"] = row.get("observed_at")
                records.append(row)
            values, reviews = bind(records)
            times = [_parse_time(row["provider_observed_at"]) for row in values.values()]
            latest = max(times) if times else None
            return values, {"state": "READY" if values else "UNAVAILABLE", "source": "PPI_SQLITE_MARKET_SNAPSHOTS", "market": "MULTI_MARKET",
                "observed_at": latest.isoformat() if latest else None, "provider_clock_basis": "NATIVE_TRADE_AT",
                "capture_clock_basis": "OBSERVED_AT_IS_RECEIPT_ONLY", "identity_binding": "EXACT_FIVE_PART_IDENTITY",
                "identity_reviews": reviews, "provider_available": None, "read_truncated": read_truncated,
                "reason": "OK" if values else "PRIMARY_SQLITE_NATIVE_CLOCK_OR_IDENTITY_NO_VERIFICADO"}
        except (sqlite3.Error, OSError):
            continue
        finally:
            if conn is not None:
                conn.close()
    return {}, {"state": "UNAVAILABLE", "provider_available": None, "reason": "PRIMARY_CACHE_AND_SQLITE_NOT_FOUND"}


def _publish_validation(path, payload):
    """Project the in-memory SHADOW publication, never a second market read."""
    import rc6_validation_dynamic as validation
    from rc6_dynamic_universe.common import digest
    from rc6_validation_runtime import technical_observations

    data = path.parent.parent
    if Path(DEFAULT_DB).parent.parent != data:
        return
    publication = validation.iol_cache_identity(path)
    # A busy observer must not stall collection or earn an M1 credit.
    observer = validation._observer_evidence(DEFAULT_DB, timeout=0)
    now = datetime.now(timezone.utc)
    marker = bind_deploy(data, build=os.getenv("POROTA_BUILD_SHA"),
                         tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), now=now)
    if marker.get("market_provider") != "IOL_REST":
        return
    coverage = validation.iol_coverage_from_payload(payload, now=now, release=marker)
    if coverage.get("status") != "OBSERVADO":
        return
    receipt = {"schema": validation.IOL_REVIEW_SCHEMA, "evaluated_at": now.isoformat(),
               "release": {k: marker[k] for k in IDENTITY}, "publication": publication,
               "entry_authority": False, "coverage": coverage,
               "safety": technical_observations(data, observer, marker, now)["M1"]}
    _atomic_json(path.with_name(validation.IOL_REVIEW), {**receipt, "sha256": digest(receipt)})


def _publish_progress(universe: list[str] | int, batch: list[str], source: str, fingerprint: str,
                      cycle: dict[str, Any], primary_contract: dict[str, Any], payload=None) -> dict[str, Any]:
    path = DEFAULT_ROOT / "iol_shadow_latest.json"
    if payload is None:
        payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("symbols") if isinstance(payload.get("symbols"), list) else []
    by_symbol = {str(row.get("symbol") or "").upper(): row for row in rows if isinstance(row, dict)}
    scope = universe if isinstance(universe, list) else list(cycle.get("seen", []))
    cycle_seen = [symbol for symbol in cycle.get("seen", []) if symbol in by_symbol]
    ready = sum(str(by_symbol[symbol].get("state") or "").upper() == "READY" for symbol in cycle_seen)
    unavailable = len(cycle_seen) - ready
    total = universe if isinstance(universe, int) else len(universe)
    cycle_complete = len(cycle_seen) == total and total > 0
    now = datetime.now(timezone.utc)

    def age_seconds(value):
        parsed = _parse_time(value)
        return (now - parsed.astimezone(timezone.utc)).total_seconds() if parsed else None

    def provider_time(row):
        quote = row.get("quote") if isinstance(row.get("quote"), dict) else {}
        return _parse_time(quote.get("provider_observed_at"))

    def provider_fresh(row):
        age = age_seconds((provider_time(row).isoformat() if provider_time(row) else None))
        return (str(row.get("state") or "").upper() == "READY"
                and age is not None and 0 <= age <= 120)

    def capture_recent(row):
        age = age_seconds(row.get("captured_at"))
        return (str(row.get("state") or "").upper() == "READY"
                and age is not None and 0 <= age <= 120)

    cache_seen = [symbol for symbol in scope if symbol in by_symbol]
    cache_ready = sum(str(by_symbol[symbol].get("state") or "").upper() == "READY" for symbol in cache_seen)
    source_fresh = sum(provider_fresh(by_symbol[symbol]) for symbol in cache_seen)
    capture_fresh = sum(capture_recent(by_symbol[symbol]) for symbol in cache_seen)
    source_timestamped = sum(provider_time(by_symbol[symbol]) is not None for symbol in cache_seen)
    cycle_source_fresh = sum(provider_fresh(by_symbol[symbol]) for symbol in cycle_seen)
    cycle_capture_fresh = sum(capture_recent(by_symbol[symbol]) for symbol in cycle_seen)
    telemetry = payload.get("telemetry") if isinstance(payload.get("telemetry"), dict) else {}
    rest = payload.get("source") == REST_SOURCE
    payload["progress"] = {
        "scheduled": total,
        "completed": len(cycle_seen),
        "ready": ready,
        "unavailable": unavailable,
        "fresh": source_fresh if rest else capture_fresh,
        "provider_fresh": source_fresh,
        "provider_timestamped": source_timestamped,
        "capture_recent": capture_fresh,
        "cycle_fresh": cycle_source_fresh,
        "batch_provider_fresh": sum(provider_fresh(by_symbol[symbol]) for symbol in batch if symbol in by_symbol),
        "cycle_capture_recent": cycle_capture_fresh,
        "cache_ready": cache_ready,
        "cache_symbols": len(cache_seen),
        "cache_stale_or_unavailable": len(cache_seen) - source_fresh,
        "freshness_basis": "IOL_REST_PROVIDER_LAST_UPDATED" if rest else "IOL_PROVIDER_TRADE_TIMESTAMP",
        "freshness_max_age_seconds": 120,
        "batch_size": len(batch),
        "cycle_id": cycle.get("cycle_id"),
        "cycle_complete": cycle_complete,
        "universe_fingerprint": fingerprint,
        "universe_source": source,
    }
    if isinstance(universe, list) and rest:
        # The rotation schedules an exact IOL request (symbol / market / term).
        # Family, currency and settlement authority are separate observations.
        # Publish the actual scope in this same atomic cache generation.
        payload["progress"].update(
            scheduled_symbols=universe,
            generation_started_at=cycle.get("generation_started_at"),
            release=cycle.get("release"),
        )
    payload["primary_comparison_contract"] = primary_contract
    payload["telemetry"] = {**telemetry, "ready_total": ready, "last_batch_size": len(batch)}
    _atomic_json(path, payload)
    if rest and cycle.get("release"):
        try:
            _publish_validation(path, payload)
        except Exception as exc:
            # Keep the original cache, rotation, consolidation and wire budget
            # independent of this optional proof. Never log provider payloads.
            print("IOL_SHADOW_VALIDATION=UNAVAILABLE REASON=" + type(exc).__name__)
    return payload

def _publish_asset_evidence(client, *, now=None, assess=False):
    from rc6_iol_reference_inventory import ERRORS, assess_families, family_catalog_assessments, publish
    try:
        publish(client, DEFAULT_ROOT)
        if assess:
            checked = now or datetime.now(timezone.utc)
            prior = family_catalog_assessments(DEFAULT_DB, checked)
            last = _parse_time(next(iter(prior.values()), {}).get("assessment_at"))
            interval = max(60, int(os.getenv("PAPER_COMPLEMENTARY_RECONCILE_SECONDS", "300")))
            if not last or (checked - last).total_seconds() >= interval:
                assess_families(DEFAULT_DB, DEFAULT_ROOT, now=checked)
    except ERRORS as exc:
        print("IOL_CATALOG_EVIDENCE=UNAVAILABLE REASON=" + type(exc).__name__)


def _collect_family_references(client, *, now=None, funds_only=False):
    try:
        family_reference.collect(client, root=DEFAULT_ROOT, db_path=DEFAULT_DB,
                                 now=now, funds_only=funds_only)
        return "UPDATED"
    except Exception as exc:
        return "ERROR:" + type(exc).__name__


def collect_funds(now: datetime | None = None, *, max_steps=1, pending_only=False) -> int:
    """Refresh dated fund references independently of spot quote hours.

    This is a daily NAV obligation, never a live market scan. The due check
    precedes both Gateway access and OAuth, and keeps negative-result retry
    deadlines. A bounded batch can refresh multiple outstanding valuations.
    """
    if os.getenv("POROTA_IOL_SHADOW_MODE", "OBSERVE_ONLY").strip() != "OBSERVE_ONLY":
        print("IOL_FUND_COLLECTION=BLOCKED_BY_POLICY")
        return 2
    if type(max_steps) is not int or not 1 <= max_steps <= 64:
        raise ValueError("FCI_REFRESH_BOUND_INVALID")
    def clock():
        return now if now is not None else datetime.now(timezone.utc)
    def plan():
        return family_reference.fund_daily_read_due(root=DEFAULT_ROOT, db_path=DEFAULT_DB,
                                                    now=clock(), pending_only=pending_only)
    def emit(state, *, reason, client=None, remaining=False, steps=0, observed=0, unavailable=0, nav_values=0):
        reason = reason if isinstance(reason, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", reason) else "FCI_SOURCE_REASON_UNVERIFIED"
        calls = client.calls_total if client is not None else 0
        oauth = client.calls_oauth if client is not None else 0
        print(f"IOL_FUND_COLLECTION={state} CALLS={calls} OAUTH={oauth} STEPS={steps} "
              f"OBSERVED={observed} UNAVAILABLE={unavailable} NAV_VALUES={nav_values} "
              f"REMAINING={int(remaining)} REASON={reason} CHECKED_AT={clock().isoformat()}")
    due = plan()
    if not due["due"]:
        emit("UNAVAILABLE" if due.get("status") == "BLOCKED" else "NOT_DUE",
             reason=due["reason"])
        return 0
    # The after-hours health job owns renewal. Its RPC can remain in
    # flight after a timeout. Pending NAV work must never issue a second
    # grant, even when the token expires between the asset and bars reads.
    client = IOLGatewayReferenceClient(DEFAULT_DB, consumer="collector", allow_renew=not pending_only)
    try:
        owner = client.owner_status()
    except SharedFeedUnavailable:
        emit("UNAVAILABLE", reason="IOL_GATEWAY_UNAVAILABLE", client=client, remaining=True)
        return 0
    if pending_only and (not isinstance(owner, dict) or owner.get("authenticated") is not True):
        emit("DEFERRED", reason="IOL_REST_AUTH_ON_HOLD", client=client, remaining=True)
        return 0
    steps = observed = unavailable = nav_values = 0
    while steps < max_steps and due["due"]:
        try:
            payload = family_reference.collect(client, root=DEFAULT_ROOT, db_path=DEFAULT_DB,
                                               now=now, funds_only=True, pending_only=pending_only)
        except Exception as exc:
            print(f"IOL_FUND_COLLECTION=FAILED REASON={type(exc).__name__} STEPS={steps}")
            return 2
        _publish_asset_evidence(client, now=now)
        collected = payload.get("fci_collection", {})
        if collected.get("state") == "NOT_DUE" and pending_only:
            due = {"due": False, "reason": "FCI_NO_DATED_OBLIGATION_DUE"}
            break
        steps += 1
        if collected.get("state") == "DEFERRED":
            emit("DEFERRED", reason=collected.get("reason", "FCI_SHARED_SOURCE_DEFERRED"), client=client,
                 remaining=True, steps=steps, observed=observed, unavailable=unavailable, nav_values=nav_values)
            return 0
        if collected.get("state") == "OBSERVED":
            observed += 1
            history = payload.get("fci_nav_histories", {}).get(collected.get("symbol"), {})
            count = history.get("last_read_bar_count")
            if type(count) is int and count >= 0:
                nav_values += count
        else:
            unavailable += 1
        # A returned NAV is known after its provider read. Production must
        # re-plan against the current clock, never the pre-GET start instant.
        due = plan()
        if due.get("status") == "BLOCKED":
            emit("DEFERRED", reason=due["reason"], client=client, remaining=True,
                 steps=steps, observed=observed, unavailable=unavailable, nav_values=nav_values)
            return 0
    state = "UPDATED" if observed else "UNAVAILABLE" if steps else "NOT_DUE"
    emit(state, reason="FCI_NATIVE_STEP_OBSERVED" if observed else "FCI_NATIVE_SOURCE_UNAVAILABLE" if steps else due["reason"],
         client=client, remaining=due["due"], steps=steps, observed=observed,
         unavailable=unavailable, nav_values=nav_values)
    return 0


def main(now: datetime | None = None) -> int:
    if os.getenv("POROTA_IOL_SHADOW_MODE", "OBSERVE_ONLY").strip() != "OBSERVE_ONLY":
        print("IOL_SHADOW_COLLECTION=BLOCKED_BY_POLICY")
        return 0
    current = now or datetime.now(timezone.utc)
    exact_t1 = exact_t1_observation_phase(current)
    if not is_operational_market_window(current) and not exact_t1:
        print("IOL_SHADOW_COLLECTION=NOT_DUE_OUTSIDE_MARKET CALLS=0 OAUTH=0 BATCH=0 BATCH_READY=0 BATCH_FRESH=0")
        return 0
    scope = os.getenv("POROTA_IOL_SHADOW_SCOPE", "OPERATIONAL").strip().upper()
    if exact_t1:
        universe, universe_source = _late_verified_universe_with_source(current, scope)
    elif scope == "AUDIT_ALL":
        universe, universe_source = _evidence_universe_with_source()
    else:
        universe, universe_source = _operational_universe_with_source()
    only_families = not universe and not exact_t1 and universe_source in {
        "OPERATIONAL_CATALOG_EMPTY", "ALL_AUDITABLE_CATALOG"}
    if not universe and not only_families:
        if exact_t1:
            print("IOL_SHADOW_COLLECTION=NOT_DUE_LATE_NO_VERIFIED_T1 SOURCE=" + universe_source
                  + " CALLS=0 OAUTH=0 BATCH=0 BATCH_READY=0 BATCH_FRESH=0")
        else:
            print("IOL_SHADOW_COLLECTION=BLOCKED_EMPTY_OPERATIONAL_UNIVERSE")
        return 0
    client = IOLGatewayReferenceClient(DEFAULT_DB, consumer="collector", allow_renew=not exact_t1)
    try:
        client.owner_status()
    except SharedFeedUnavailable:
        print("IOL_SHADOW_COLLECTION=GATEWAY_UNAVAILABLE")
        return 2
    if only_families:
        state = _collect_family_references(client, now=now)
        _publish_asset_evidence(client, now=now, assess=True)
        print(f"IOL_SHADOW_COLLECTION=FAMILY_REFERENCE_ONLY FAMILY_REFERENCE={state} "
              f"CALLS={client.calls_total} OAUTH={client.calls_oauth} BATCH=0 BATCH_READY=0 BATCH_FRESH=0")
        return 0 if state == "UPDATED" else 2
    fingerprint = _fingerprint(universe)
    batch, rotation_start, prior_cycle = _rotation(universe, fingerprint, universe_source)
    primary, primary_contract = _primary_snapshot()
    policy = CollectionPolicy(batch_size=BATCH_SIZE, retry_attempts=0)
    # Both consumers reuse one collector wire allocation. Alternate the first
    # turn so a full spot batch cannot spend every first wire start.
    next_family = prior_cycle.get("family_first", True)
    family_first = not exact_t1 and (next_family or family_reference.cash_reference_priority(
        root=DEFAULT_ROOT, db_path=DEFAULT_DB, now=current))
    family_reference_state = _collect_family_references(client, now=now) if family_first else "NOT_DUE_LATE_T1_SCOPE"
    # Independent catalog evidence replaces one background slot. No new
    # quota, client, retry loop, late reads or changes to priority coverage.
    if (not family_first and not exact_t1 and universe_source in
            {"OBSERVER_OPERATIONAL_CATALOG", "ALL_AUDITABLE_CATALOG"}
            and prior_cycle.get("background_count", 0) and len(batch) > 1):
        from rc6_iol_catalog_review import READ_ERRORS, collect_review
        from rc6_iol_reference_inventory import cold_asset
        try:
            # Alternate dedicated dollar review and cross-family discovery
            # without letting a persistent provider denial starve either queue.
            cold = bool(prior_cycle.get("catalog_cold_turn"))
            used = cold and cold_asset(client, db_path=DEFAULT_DB, root=DEFAULT_ROOT, now=now, cycle=prior_cycle)
            if not used:
                used = collect_review(client, db_path=DEFAULT_DB, root=DEFAULT_ROOT, now=now)
            if not used and not cold:
                used = cold_asset(client, db_path=DEFAULT_DB, root=DEFAULT_ROOT, now=now, cycle=prior_cycle)
            prior_cycle["catalog_cold_turn"] = not cold
        except READ_ERRORS as exc:
            used = True  # A post-read write error must not spend the slot twice.
            print("IOL_CATALOG_REVIEW=UNAVAILABLE REASON=" + type(exc).__name__)
        if used:
            batch = batch[:-1]
            prior_cycle["background_count"] -= 1
    # A raw batch lacks the generation, exact universe and release binding.
    # Keep the last complete publication visible until its replacement is ready.
    collected = run_batch(batch, client, root=DEFAULT_ROOT, primary_last_by_symbol=primary,
                          policy=policy, publish_cache=False)
    if not exact_t1:
        if not family_first:
            family_reference_state = _collect_family_references(client, now=now)
        prior_cycle["family_first"] = not next_family

    _publish_asset_evidence(client, now=now, assess=not exact_t1)
    cycle = _commit_rotation(universe, fingerprint, rotation_start, batch, prior_cycle, persist=False)
    payload = _publish_progress(universe, batch, universe_source, fingerprint, cycle, primary_contract, collected)
    _atomic_json(DEFAULT_ROOT / "iol_shadow_rotation.json", cycle)
    ppi_rows = []
    for symbol, quote in primary.items():
        row = dict(quote) if isinstance(quote, dict) else {"last": quote}
        family = str(row.get("asset_class") or row.get("family") or "").upper()
        market = str(row.get("market") or "BYMA").upper()
        settlement = str(row.get("settlement") or row.get("term") or "").upper()
        row.update({"family": family, "symbol": symbol, "market": market,
                    "term": settlement})
        ppi_rows.append(row)
    iol_rows = []
    for row in payload.get("symbols", []):
        if not isinstance(row, dict):
            continue
        quote = row.get("quote") if isinstance(row.get("quote"), dict) else {}
        merged = {**quote, **{key: row.get(key) for key in ("family", "symbol", "market", "term", "asset_type", "currency", "units_per_lot")}}
        merged.update(source=row.get("source", payload.get("source")), state=row.get("state"),
                      captured_at=row.get("captured_at"))
        iol_rows.append(merged)
    official_rows = []
    try:
        public_payload = json.loads((DEFAULT_ROOT / "rc6_public_sources_latest.json").read_text(encoding="utf-8"))
        for source in public_payload.get("sources", []) if isinstance(public_payload, dict) else []:
            if str(source.get("source") or "").upper() != "BYMA":
                continue
            observed = source.get("observed_at") or public_payload.get("collected_at")
            for raw in source.get("records", []) if isinstance(source.get("records"), list) else []:
                if not isinstance(raw, dict):
                    continue
                row = dict(raw)
                # Collection proves availability, not the provider event time.
                # A missing native timestamp stays unknown downstream.
                row.setdefault("captured_at", observed)
                row.setdefault("market", "BYMA")
                official_rows.append(row)
    except (OSError, ValueError, json.JSONDecodeError):
        official_rows = []
    consolidated = consolidate(ppi_rows, iol_rows, official_rows)
    _atomic_json(DEFAULT_ROOT / "rc6_consolidated_ppi_iol_latest.json", consolidated)
    progress = payload.get("progress", {})
    batch_ready = payload.get("telemetry", {}).get("ready_in_batch", "NO_VERIFICADO")
    print(f"IOL_SHADOW_COLLECTION=COMPLETE READY={progress.get('ready', 0)} OBSERVED={progress.get('completed', 0)} "
          f"UNIVERSE={len(universe)} SOURCE={universe_source} FAMILY_REFERENCE={family_reference_state} "
          f"LATE_T1_ONLY={str(is_late_observation_window(current)).lower()} CALLS={client.calls_total} "
          f"OAUTH={client.calls_oauth} BATCH={len(batch)} BATCH_READY={batch_ready} "
          f"BATCH_FRESH={progress.get('batch_provider_fresh', 'NO_VERIFICADO')}")
    return 0


def oauth_health(*, verify_rest=False):
    client = IOLGatewayReferenceClient(DEFAULT_DB, consumer="health")
    try:
        result = client.call("verify_rest" if verify_rest else "authenticate", {})
    except IOLRestError as exc:
        print(json.dumps({"result": str(exc), "http_status": exc.status_code}))
        return 2
    print(json.dumps(result))
    return 0


# This is the verified observer's private tmpfs, never the shared data volume.
_CUSTODY = Path("/tmp/.porota-iol-collector")


def _claim_dispatch(started: int) -> bool:
    """Consume one dispatch under the child flock, even if the job later fails."""
    path = _CUSTODY / "claimed"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
                or stat.S_IMODE(meta.st_mode) != 0o600 or meta.st_nlink != 1
                or meta.st_size not in (0, 20) or not os.path.samestat(meta, path.lstat())):
            raise OSError("collector dispatch custody")
        if meta.st_size:
            previous = os.pread(fd, 20, 0)
            if not re.fullmatch(rb"[0-9]{20}", previous):
                raise OSError("collector dispatch state")
            if started <= int(previous):
                return False
        if os.pwrite(fd, f"{started:020d}".encode("ascii"), 0) != 20:
            raise OSError("collector dispatch write")
        return True
    finally:
        os.close(fd)


def _expire_collector(_signal, _frame):
    raise SystemExit(124)


def _run_collector(options):
    if options.oauth_health:
        return oauth_health(verify_rest=options.verify_rest)

    def collect():
        return (collect_funds(max_steps=options.max_fund_steps, pending_only=options.pending_funds_only)
                if options.funds_only else main())

    raw = os.getenv("POROTA_IOL_COLLECTOR_DISPATCH")
    if (raw is None and DEFAULT_ROOT != Path("/app/data/market")
            and Path(__file__).resolve().parents[1] != Path("/app")):
        # The direct host dispatcher owns the actual child, not a Docker client.
        return collect()
    match = re.fullmatch(r"([1-9][0-9]{0,19}),(45|110|300)", raw or "")
    if not match:
        return 78
    started, budget = map(int, match.groups())
    expected = (45 if options.pending_funds_only else
                300 if options.funds_only and options.max_fund_steps == 64 else 110)
    if budget != expected:
        return 78
    deadline = started + budget * 1_000_000_000
    if not started <= monotonic_ns() < deadline:
        return 124

    from scripts.rc6_source_cycle_dispatch import SourceCycleBlocked, source_cycle_lock
    with ExitStack() as owner:
        try:
            _CUSTODY.mkdir(mode=0o700, exist_ok=True)
            meta = _CUSTODY.lstat()
            if (not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid()
                    or stat.S_IMODE(meta.st_mode) != 0o700):
                return 78
            owner.enter_context(source_cycle_lock(_CUSTODY / "owner.lock"))
            if not _claim_dispatch(started):
                return 75
        except SourceCycleBlocked as exc:
            return 75 if str(exc) == "SOURCE_CYCLE_LOCK_BUSY" else 78
        except OSError:
            return 78
        remaining = deadline - monotonic_ns()
        if remaining <= 0:
            return 124
        # The child retains the lock even if the Docker CLI disappears.
        previous = signal.signal(signal.SIGALRM, _expire_collector)
        try:
            signal.setitimer(signal.ITIMER_REAL, remaining / 1_000_000_000)
            if monotonic_ns() >= deadline:
                return 124  # Descheduled between measuring and arming the timer.
            code = collect()
            return code if monotonic_ns() < deadline else 124
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--oauth-health", action="store_true")
    parser.add_argument("--verify-rest", action="store_true")
    parser.add_argument("--funds-only", action="store_true")
    parser.add_argument("--pending-funds-only", action="store_true")
    parser.add_argument("--max-fund-steps", type=int, default=1)
    options = parser.parse_args()
    if options.verify_rest and not options.oauth_health:
        parser.error("--verify-rest requires --oauth-health")
    if options.funds_only and options.oauth_health:
        parser.error("--funds-only and --oauth-health are exclusive")
    if options.max_fund_steps != 1 and not options.funds_only:
        parser.error("--max-fund-steps requires --funds-only")
    if options.pending_funds_only and not options.funds_only:
        parser.error("--pending-funds-only requires --funds-only")
    raise SystemExit(_run_collector(options))
