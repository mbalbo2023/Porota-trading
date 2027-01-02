"""Rotating read-only IOL market observation for the RC6 operational universe.

The collector is observational only.  It never changes PAPER readiness, signals,
sizing or order routing.  Coverage is defined by the active universe cycle, not
by arbitrary rows accumulated in cache across older cycles.
"""
from __future__ import annotations

from rc6_iol_observation_paths import observation_root, writer_root

import argparse
from contextlib import ExitStack, closing
from collections import Counter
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
from iol_market_collector_rc6 import (CollectionPolicy, _atomic_json, exact_t1_observation_phase,
                                      is_late_observation_window,
                                      is_operational_market_window,
                                      run_batch)
import rc6_iol_family_reference as family_reference
from rc6_iol_market_gateway import IOLGatewayReferenceClient
from rc6_ppi_shared_feed import SharedFeedUnavailable
from rc6_deploy_identity_contract import IDENTITY, bind_deploy
from scripts.rc6_fund_release_failure import WRITER_REASONS, emit_failure

DEFAULT_UNIVERSE = ("GGAL", "YPFD", "PAMP", "BMA", "BBAR", "SUPV", "CEPU", "AAPL")
DEFAULT_ROOT = observation_root()
DEFAULT_DB = os.getenv("POROTA_IOL_OPERATIONAL_DB", "/opt/porota-trading/data/paper_v17/observer_v17.db")
BATCH_SIZE = 12
LATE_CATALOG_MAX_ROWS = 20000


AUDIT_FAMILIES = frozenset({
    "ACCIONES", "CEDEARS", "BONOS", "ON", "OBLIGACIONES", "LETRAS", "CAUCIONES",
    "ETF", "ETFS", "FUTUROS", "OPCIONES", "INDICES", "FCI", "LICITACIONES",
})

def _catalog_symbols(rows):
    """Normalize streamed SQLite rows to the existing unique ticker domain."""
    return {str(row[0]).strip().upper() for row in rows if row and row[0]}


def _read_operational_catalog() -> list[str] | None:
    """Read every catalog identity admitted for PAPER observation."""
    try:
        with closing(sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=10)) as conn:
            conn.execute("PRAGMA query_only=ON")
            rows = conn.execute(
                "SELECT DISTINCT ticker FROM financial_instrument_catalog "
                "WHERE status='AVAILABLE' AND upper(instrument_type) IN ("
                + ",".join("?" for _ in AUDIT_FAMILIES)
                + ") AND trim(ticker)<>'' ORDER BY ticker",
                tuple(sorted(AUDIT_FAMILIES)),
            )
            return sorted(_catalog_symbols(rows))
    except sqlite3.Error:
        return None


def _read_auditable_catalog() -> list[str] | None:
    """Read every AVAILABLE family for complementary IOL observation only."""
    try:
        with closing(sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=10)) as conn:
            conn.execute("PRAGMA query_only=ON")
            symbols = _catalog_symbols(conn.execute(
                "SELECT DISTINCT ticker FROM financial_instrument_catalog "
                "WHERE status='AVAILABLE' AND upper(instrument_type) IN ("
                + ",".join("?" for _ in AUDIT_FAMILIES)
                + ") AND trim(ticker)<>''",
                tuple(sorted(AUDIT_FAMILIES)),
            ))
            # Contract evidence can contain families not yet admitted to the
            # operational catalog. Include those identifiers for IOL observation,
            # while keeping them fail-closed for trading.
            symbols.update(_catalog_symbols(conn.execute(
                "SELECT DISTINCT ticker FROM contract_evidence "
                "WHERE trim(ticker)<>'' AND ticker<>'*'"
            )))
            symbols.update(_catalog_symbols(conn.execute(
                "SELECT DISTINCT ticker FROM candidate_universe "
                "WHERE trim(ticker)<>'' AND upper(instrument_type) IN ("
                + ",".join("?" for _ in AUDIT_FAMILIES)
                + ")",
                tuple(sorted(AUDIT_FAMILIES)),
            )))
            return sorted(symbols)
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
                         os.getenv("POROTA_IOL_OBSERVATION_UNIVERSE", "").split(",") if item.strip()})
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
    """Admit restricted references only from exact native IOL T+1 receipts.

    BYMA COM19031 does not extend immediate settlement, fixed income,
    cauciones or every future to 18:00. No fallback tickers, new OAuth grant,
    DB writes, or PAPER entry authority are conferred here.
    """
    from rc6_iol_reference_inventory import native_t1_reference_keys

    phase = exact_t1_observation_phase(now)
    if phase is None:
        return [], "NOT_LATE_WINDOW"
    try:
        conn = sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=2)
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            keys = native_t1_reference_keys(conn, DEFAULT_ROOT, now,
                                            max_rows=LATE_CATALOG_MAX_ROWS)
        finally:
            conn.close()
    except ValueError as exc:
        if str(exc) == "LATE_CATALOG_CAPACITY_UNVERIFIED":
            return [], str(exc)
        return [], "LATE_EXACT_CATALOG_UNAVAILABLE"
    except (sqlite3.Error, OSError):
        return [], "LATE_EXACT_CATALOG_UNAVAILABLE"
    # This generic reference route supports native ARS/USD only, exactly
    # as before. Qualified dollar venues use independent exact adapters.
    eligible = {key[0] for key in keys if key[3] in {"ARS", "USD"}}
    key = "POROTA_IOL_EVIDENCE_UNIVERSE" if scope == "AUDIT_ALL" else "POROTA_IOL_OBSERVATION_UNIVERSE"
    configured = {symbol.strip().upper() for symbol in os.getenv(key, "").split(",")
                  if symbol.strip()}
    if configured:
        eligible &= configured
    source = "IOL_NATIVE_EXACT_BYMA_T1_LATE_SESSION" if phase == "LATE_T1" else "IOL_NATIVE_EXACT_BYMA_T1_WITHOUT_SETTLEMENT"
    return sorted(eligible), source


def _fingerprint(universe: list[str]) -> str:
    return sha256(",".join(universe).encode("utf-8")).hexdigest()[:16]




def _priority_symbols(universe: list[str]) -> list[str]:
    """Return observed hot/candidate/position symbols without widening scope."""
    allowed = set(universe)
    if not allowed:
        return []
    counts: dict[str, int] = {}
    candidates: list[str] = []
    positions: list[str] = []
    position_seen: set[str] = set()
    try:
        with closing(sqlite3.connect(f"file:{DEFAULT_DB}?mode=ro", uri=True, timeout=3)) as conn:
            conn.execute("PRAGMA query_only=ON")
            tables = {str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            # Positions take precedence in the existing scheduling contract.
            # If they already fill the cap, there is no need to read/decode
            # up to 3000 historical advisory snapshots on every market tick.
            if "paper_positions" in tables:
                for (symbol,) in conn.execute(
                    "SELECT DISTINCT symbol FROM paper_positions "
                    "WHERE upper(COALESCE(status,'')) IN ('OPEN','ACTIVE','OPENED','OPENED_SIMULATED')"
                ):
                    symbol = str(symbol or "").strip().upper()
                    if symbol in allowed and symbol not in position_seen:
                        positions.append(symbol)
                        position_seen.add(symbol)
                        if len(positions) == BATCH_SIZE:
                            return positions
            if "decision_evidence_snapshots" in tables:
                # Stream rows rather than materializing every JSON string.
                for (raw,) in conn.execute(
                    "SELECT payload_json FROM decision_evidence_snapshots "
                    "WHERE captured_at >= datetime('now','-390 minutes') "
                    "ORDER BY captured_at DESC LIMIT 3000"
                ):
                    try:
                        payload = json.loads(raw or "{}")
                    except (TypeError, ValueError, RecursionError):
                        continue
                    decision = payload.get("decision") if isinstance(payload, dict) else None
                    if not isinstance(decision, dict):
                        continue  # an advisory legacy/malformed row grants no priority
                    symbol = str(decision.get("symbol") or "").strip().upper()
                    if symbol not in allowed:
                        continue
                    counts[symbol] = counts.get(symbol, 0) + 1
                    action = str(decision.get("final_result") or decision.get("action") or "").upper()
                    if action in {"BUY", "OPEN", "OPENED_SIMULATED", "ENTER"}:
                        candidates.append(symbol)
    except (sqlite3.Error, OSError):
        return []
    ordered = list(positions)
    used = set(position_seen)
    for symbol in candidates + [
        symbol for symbol, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]:
        if symbol in allowed and symbol not in used:
            ordered.append(symbol)
            used.add(symbol)
            if len(ordered) == BATCH_SIZE:
                break
    return ordered


def _rotation(universe: list[str], fingerprint: str, source: str | None = None) -> tuple[list[str], int, dict[str, Any]]:
    state_path = DEFAULT_ROOT / "iol_observation_rotation.json"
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
    remaining = max(0, BATCH_SIZE - len(selected_priority))
    background = []
    if remaining:
        excluded = set(selected_priority)
        # Preserve deterministic wraparound order without creating a catalog-
        # sized list (or even indexing it when priority already fills the batch).
        size = len(universe)
        for offset in range(size):
            symbol = universe[(start + offset) % size]
            if symbol not in excluded and symbol not in seen:
                background.append(symbol)
                if len(background) == remaining:
                    break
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
        _atomic_json(DEFAULT_ROOT / "iol_observation_rotation.json", committed)
    return committed

def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo and parsed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _publish_progress(universe: list[str] | int, batch: list[str], source: str, fingerprint: str,
                      cycle: dict[str, Any], payload=None) -> dict[str, Any]:
    path = DEFAULT_ROOT / "iol_observation_latest.json"
    if payload is None:
        payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("symbols") if isinstance(payload.get("symbols"), list) else []
    keyed = [(str(row.get("symbol") or "").upper(), row) for row in rows if isinstance(row, dict)]
    counts = Counter(key for key, _ in keyed)
    # Duplicate keys are ambiguous, not additional observations.
    by_symbol = {key: row for key, row in keyed if key and counts[key] == 1}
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
        observed = provider_time(row)
        captured = _parse_time(row.get("captured_at"))
        age = age_seconds(observed.isoformat() if observed else None)
        return (str(row.get("state") or "").upper() == "READY"
                and age is not None and 0 <= age <= 120
                and captured is not None and observed <= captured <= now)

    def capture_recent(row):
        age = age_seconds(row.get("captured_at"))
        return (str(row.get("state") or "").upper() == "READY"
                and age is not None and 0 <= age <= 120)

    cache_seen = [symbol for symbol in scope if symbol in by_symbol]
    cache_ready = sum(str(by_symbol[symbol].get("state") or "").upper() == "READY" for symbol in cache_seen)
    source_fresh = sum(provider_fresh(by_symbol[symbol]) for symbol in cache_seen)
    capture_fresh = sum(capture_recent(by_symbol[symbol]) for symbol in cache_seen)
    source_timestamped = sum(provider_time(by_symbol[symbol]) is not None for symbol in cache_seen)
    generation_start = _parse_time(cycle.get("generation_started_at"))
    def generation_observed(row):
        captured = _parse_time(row.get("captured_at"))
        observed = provider_time(row)
        return bool(generation_start and captured and observed
                    and generation_start <= captured <= now
                    and observed <= captured
                    and row.get("source") == REST_SOURCE
                    and row.get("market") == payload.get("market") == "BCBA"
                    and row.get("term") == payload.get("term") == "t1"
                    and row.get("currency") and row.get("asset_type")
                    and row.get("state") == "READY")
    current_generation = [symbol for symbol in cycle_seen if generation_observed(by_symbol[symbol])]
    # Distinguish continuity of cursor/coverage from generation-bound proof.
    # A reinstall or replay of already-seen keys cannot renew old observations.
    cycle_source_fresh = sum(provider_fresh(by_symbol[symbol]) for symbol in current_generation)
    cycle_capture_fresh = sum(capture_recent(by_symbol[symbol]) for symbol in current_generation)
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
        "generation_observed": len(current_generation),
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
    payload.pop("primary_comparison_contract", None)
    payload["telemetry"] = {**telemetry, "ready_total": ready, "last_batch_size": len(batch)}
    _atomic_json(path, payload)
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


def _collection_error(scope, error):
    # Fixed vocabulary only. Never include exception text, path or provider data.
    category = ("SQLITE_ERROR" if isinstance(error, sqlite3.Error) else
                "VALUE_ERROR" if isinstance(error, ValueError) else
                "IO_ERROR" if isinstance(error, OSError) else "FAILED")
    return "ERROR:" + scope + "_COLLECTION_" + category


def _collect_family_references(client, *, now=None, funds_only=False):
    try:
        family_reference.collect(client, root=DEFAULT_ROOT, db_path=DEFAULT_DB,
                                 now=now, funds_only=funds_only)
        return "UPDATED"
    except Exception as exc:
        return _collection_error("FAMILY", exc)


def collect_funds(now: datetime | None = None, *, max_steps=1, pending_only=False) -> int:
    """Refresh dated fund references independently of spot quote hours.

    This is a daily NAV obligation, never a live market scan. The due check
    precedes both Gateway access and OAuth, and keeps negative-result retry
    deadlines. A bounded batch can refresh multiple outstanding valuations.
    """
    release_diagnostic = type(max_steps) is int and max_steps == 64 and not pending_only
    try:
        writer_root(DEFAULT_ROOT)
    except ValueError as exc:
        if release_diagnostic:
            return emit_failure(2, WRITER_REASONS.get(str(exc), "WRITER_ROOT_UNVERIFIED"))
        print(str(exc))
        return 2
    if os.getenv("POROTA_IOL_OBSERVATION_MODE", "OBSERVE_ONLY").strip() != "OBSERVE_ONLY":
        if release_diagnostic:
            return emit_failure(2, "OBSERVATION_MODE_BLOCKED")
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
            if release_diagnostic:
                reason = ("FAMILY_COLLECTION_VALUE_ERROR" if isinstance(exc, ValueError) else
                          "FAMILY_COLLECTION_SQLITE_ERROR" if isinstance(exc, sqlite3.Error) else
                          "FAMILY_COLLECTION_IO_ERROR" if isinstance(exc, OSError) else
                          "FAMILY_COLLECTION_FAILED")
                return emit_failure(2, reason)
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
    try:
        writer_root(DEFAULT_ROOT)
    except ValueError as exc:
        reason = WRITER_REASONS.get(str(exc), "WRITER_ROOT_UNVERIFIED")
        print("IOL_OBSERVATION_COLLECTION=BLOCKED REASON=" + reason)
        return 2
    if os.getenv("POROTA_IOL_OBSERVATION_MODE", "OBSERVE_ONLY").strip() != "OBSERVE_ONLY":
        print("IOL_OBSERVATION_COLLECTION=BLOCKED_BY_POLICY")
        return 0
    current = now or datetime.now(timezone.utc)
    exact_t1 = exact_t1_observation_phase(current)
    if not is_operational_market_window(current) and not exact_t1:
        print("IOL_OBSERVATION_COLLECTION=NOT_DUE_OUTSIDE_MARKET CALLS=0 OAUTH=0 BATCH=0 BATCH_READY=0 BATCH_FRESH=0")
        return 0
    scope = os.getenv("POROTA_IOL_OBSERVATION_SCOPE", "OPERATIONAL").strip().upper()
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
            print("IOL_OBSERVATION_COLLECTION=NOT_DUE_LATE_NO_VERIFIED_T1 SOURCE=" + universe_source
                  + " CALLS=0 OAUTH=0 BATCH=0 BATCH_READY=0 BATCH_FRESH=0")
        else:
            print("IOL_OBSERVATION_COLLECTION=BLOCKED_EMPTY_OPERATIONAL_UNIVERSE")
        return 0
    client = IOLGatewayReferenceClient(DEFAULT_DB, consumer="collector", allow_renew=not exact_t1)
    try:
        client.owner_status()
    except SharedFeedUnavailable:
        print("IOL_OBSERVATION_COLLECTION=GATEWAY_UNAVAILABLE")
        return 2
    if only_families:
        state = _collect_family_references(client, now=now)
        _publish_asset_evidence(client, now=now, assess=True)
        print(f"IOL_OBSERVATION_COLLECTION=FAMILY_REFERENCE_ONLY QUOTE_REFERENCE=NOT_DUE_FAMILY_ONLY FAMILY_REFERENCE={state} "
              f"CALLS={client.calls_total} OAUTH={client.calls_oauth} BATCH=0 BATCH_READY=0 BATCH_FRESH=0")
        return 0 if state == "UPDATED" else 2
    fingerprint = _fingerprint(universe)
    batch, rotation_start, prior_cycle = _rotation(universe, fingerprint, universe_source)
    policy = CollectionPolicy(batch_size=BATCH_SIZE, retry_attempts=0)
    # Both consumers reuse one collector wire allocation. Alternate the first
    # turn so a full spot batch cannot spend every first wire start.
    next_family = prior_cycle.get("family_first", True)
    family_first = not exact_t1 and (next_family or family_reference.cash_reference_priority(
        root=DEFAULT_ROOT, db_path=DEFAULT_DB, now=current))
    family_reference_state = (_collect_family_references(client, now=now) if family_first else
                              "NOT_DUE_LATE_T1_SCOPE" if exact_t1 else "NOT_ATTEMPTED")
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
    try:
        collected = run_batch(batch, client, root=DEFAULT_ROOT,
                              policy=policy, publish_cache=False)
    except Exception as exc:
        print(f"IOL_OBSERVATION_COLLECTION=FAILED QUOTE_REFERENCE={_collection_error('QUOTE', exc)} "
              f"FAMILY_REFERENCE={family_reference_state} CALLS={client.calls_total} OAUTH={client.calls_oauth}")
        return 2
    if not exact_t1:
        if not family_first:
            family_reference_state = _collect_family_references(client, now=now)
        prior_cycle["family_first"] = not next_family

    _publish_asset_evidence(client, now=now, assess=not exact_t1)
    try:
        cycle = _commit_rotation(universe, fingerprint, rotation_start, batch, prior_cycle, persist=False)
        payload = _publish_progress(universe, batch, universe_source, fingerprint, cycle, collected)
        _atomic_json(DEFAULT_ROOT / "iol_observation_rotation.json", cycle)
    except Exception as exc:
        print(f"IOL_OBSERVATION_COLLECTION=FAILED QUOTE_REFERENCE={_collection_error('QUOTE', exc)} "
              f"FAMILY_REFERENCE={family_reference_state} CALLS={client.calls_total} OAUTH={client.calls_oauth}")
        return 2
    progress = payload.get("progress", {})
    batch_ready = payload.get("telemetry", {}).get("ready_in_batch", "NO_VERIFICADO")
    family_ok = family_reference_state == ("NOT_DUE_LATE_T1_SCOPE" if exact_t1 else "UPDATED")
    outcome = "COMPLETE" if family_ok else "PARTIAL"
    print(f"IOL_OBSERVATION_COLLECTION={outcome} QUOTE_REFERENCE=UPDATED READY={progress.get('ready', 0)} OBSERVED={progress.get('completed', 0)} "
          f"UNIVERSE={len(universe)} SOURCE={universe_source} FAMILY_REFERENCE={family_reference_state} "
          f"LATE_T1_ONLY={str(is_late_observation_window(current)).lower()} CALLS={client.calls_total} "
          f"OAUTH={client.calls_oauth} BATCH={len(batch)} BATCH_READY={batch_ready} "
          f"BATCH_FRESH={progress.get('batch_provider_fresh', 'NO_VERIFICADO')}")
    return 0 if family_ok else 2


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

    release_diagnostic = (options.funds_only and not options.pending_funds_only
                          and options.max_fund_steps == 64)

    def failed(code, reason):
        return emit_failure(code, reason) if release_diagnostic else code

    def collect():
        if not release_diagnostic:
            return (collect_funds(max_steps=options.max_fund_steps, pending_only=options.pending_funds_only)
                    if options.funds_only else main())
        try:
            return collect_funds(max_steps=options.max_fund_steps, pending_only=options.pending_funds_only)
        except Exception:
            # The original uncaught Python failure exited 1. Preserve it
            # without exposing a traceback or guessing its root cause.
            return failed(1, "COLLECTOR_UNEXPECTED_FAILURE")

    raw = os.getenv("POROTA_IOL_COLLECTOR_DISPATCH")
    if (raw is None and DEFAULT_ROOT != Path("/app/data/market")
            and Path(__file__).resolve().parents[1] != Path("/app")):
        # The direct host dispatcher owns the actual child, not a Docker client.
        return collect()
    match = re.fullmatch(r"([1-9][0-9]{0,19}),([1-9][0-9]{0,2})", raw or "")
    if not match:
        return failed(78, "DISPATCH_INVALID")
    started, budget = map(int, match.groups())
    expected = (45 if options.pending_funds_only else
                300 if options.funds_only and options.max_fund_steps == 64 else 110)
    # Only a pending-only obligation can inherit the shorter remainder
    # of its parent health turn. Neither regular collection nor release
    # diagnostics may change their existing exact dispatch budget.
    valid_budget = 1 <= budget <= expected if options.pending_funds_only else budget == expected
    if not valid_budget:
        return failed(78, "DISPATCH_BUDGET_MISMATCH")
    deadline = started + budget * 1_000_000_000
    if not started <= monotonic_ns() < deadline:
        return failed(124, "DISPATCH_EXPIRED")

    from scripts.rc6_source_cycle_dispatch import SourceCycleBlocked, source_cycle_lock
    with ExitStack() as owner:
        try:
            _CUSTODY.mkdir(mode=0o700, exist_ok=True)
            meta = _CUSTODY.lstat()
            if (not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid()
                    or stat.S_IMODE(meta.st_mode) != 0o700):
                return failed(78, "COLLECTOR_CUSTODY_UNSAFE")
            owner.enter_context(source_cycle_lock(_CUSTODY / "owner.lock"))
            if not _claim_dispatch(started):
                return failed(75, "DISPATCH_ALREADY_CLAIMED")
        except SourceCycleBlocked as exc:
            return (failed(75, "COLLECTOR_OWNER_BUSY") if str(exc) == "SOURCE_CYCLE_LOCK_BUSY"
                    else failed(78, "COLLECTOR_OWNER_UNSAFE"))
        except OSError:
            return failed(78, "COLLECTOR_CUSTODY_UNSAFE")
        remaining = deadline - monotonic_ns()
        if remaining <= 0:
            return failed(124, "COLLECTOR_DEADLINE_EXPIRED")
        # The child retains the lock even if the Docker CLI disappears.
        previous = signal.signal(signal.SIGALRM, _expire_collector)
        try:
            signal.setitimer(signal.ITIMER_REAL, remaining / 1_000_000_000)
            if monotonic_ns() >= deadline:
                return failed(124, "COLLECTOR_DEADLINE_EXPIRED")
            code = collect()
            return code if monotonic_ns() < deadline else failed(124, "COLLECTOR_DEADLINE_EXPIRED")
        except SystemExit as exc:
            if release_diagnostic and exc.code == 124:
                return failed(124, "COLLECTOR_DEADLINE_EXPIRED")
            raise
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
