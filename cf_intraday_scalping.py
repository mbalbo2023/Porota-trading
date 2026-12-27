"""Colector intradiario y scanner de scalping PAPER v17 HF3.

El perfil PPI calcula señales con su serie intradiaria y libro ejecutable.
El perfil IOL verifica intervalos del contador de operaciones autenticado
y evalúa con el libro del mismo instrumento que dejó el Gateway.
"""
from __future__ import annotations

from contextlib import closing, nullcontext
from collections import OrderedDict
from dataclasses import asdict, replace

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, decimal_value, family_name, utc_microseconds
from rc6_operator_family_hold import paper_entry_hold_reason
from rc6_scalping_clock import closed_minutes, cycle_intervals
from rc6_signal_contracts import (
    CONFIRMED_INTRADAY_PRICE_STATES,
    CONFIRMED_INTERVAL_VOLUME,
    CONFIRMED_PRICE_EVENTS,
    event_window_contract,
    quantity_activity,
    register_exact_time,
    volume_contract,
)
from co_market_sessions_hf6 import byma_paper_spot_open
from fg_intraday_contract_policy_rc6 import classify_revision, previous_for_session
import rc6_iol_intraday as iol_intraday


TZ = ZoneInfo("America/Argentina/Buenos_Aires")
FOCUS = ("GGAL", "YPFD", "PAMP", "BMA", "BBAR", "SUPV", "CEPU", "AAPL")
# This strategy is an intraday spot strategy.  Contract support elsewhere in
# RC6 does not make a family suitable for this scanner: fixed income, funds,
# derivatives and cauciones have different economics/lifecycles.
SCALPING_STRATEGY_FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
SCALPING_HEALTHY_RUNTIME_STATES = frozenset({"RUNNING", "WAITING_MARKET"})
# A live intraday identity needs at least two stable observations. With the old
# 24-row batch, eight permanent focus symbols left only ~16 rotation slots and
# the current ~1.2k request universe needed ~447 minutes for two passes: longer
# than the regular 390-minute BYMA PAPER session. 40 is the already-supported
# PPI upper bound. For IOL this is only the fallback when the measured
# selection is unavailable. Verified capacity can move the batch either way.
DEFAULT_INTRADAY_SCAN_SECONDS = 180
DEFAULT_INTRADAY_BATCH_LIMIT = 40
# A newly fetched minute must be current when an entry is evaluated/promoted.
# Two minutes cover minute finalization and match the existing book/mutable
# window. The 45-minute history window is for indicators, never freshness;
# refreshing an old payload must not renew the underlying source evidence.
INTRADAY_SOURCE_MAX_AGE_SECONDS = 120
# Negative responses do not establish permanent vendor capability. Re-probes
# consume the ordinary read-only budget, with no authority to evaluate entry.
INTRADAY_NEGATIVE_TTL_SECONDS = 900
INTRADAY_NEGATIVE_MAX_TTL_SECONDS = 3600
INTRADAY_REPROBE_MIN_SPACING_SECONDS = 60
INTRADAY_CAPABILITY_CACHE_MAX_ENTRIES = 2048
INTRADAY_CAPABILITY_SCHEMA = "rc6.intraday-capability.v1"
# A closed-point revision must remain a HOLD even when its forensic budget is
# exhausted. These tiny, immutable samples help diagnose provider revisions
# without persisting entire payloads or expanding #478's data-retention scope.
INTRADAY_REVISION_FORENSICS_SCHEMA = "rc6.intraday-closed-revision-forensics.v1"
INTRADAY_REVISION_FORENSICS_MAX_DAILY = 64
INTRADAY_REVISION_FORENSICS_MAX_IDENTITY_DAILY = 4
INTRADAY_CAPABILITY_WARMUP_STATE = "INTRADAY_CAPABILITY_WARMUP_PENDING"
INTRADAY_CAPABILITY_REJECTED_STATE = "INTRADAY_CAPABILITY_WARMUP_REJECTED_CLOSED_POINTS"
INTRADAY_CAPABILITY_CLOSED_STATES = frozenset({"PPI_INSTRUMENT_NOT_FOUND",
    "INTRADAY_CAPABILITY_REPROBE_PENDING", "INTRADAY_CAPABILITY_REPROBE_FAILED",
    INTRADAY_CAPABILITY_WARMUP_STATE, INTRADAY_CAPABILITY_REJECTED_STATE})
SCALPING_PROVIDER_BACKPRESSURE = frozenset({
    "PPI_HTTP_429", "PPI_NATIVE_HTTP_429", "PPI_NATIVE_PROVIDER_BACKOFF_ACTIVE",
    "PPI_DIRECT_PROVIDER_429_BREAKER",
})
SCALPING_GATEWAY_REQUEST_HOLDS = frozenset({
    "PPI_BUDGET_BACKPRESSURE", "PPI_NATIVE_ROUTER_CAPACITY_HOLD",
    "PPI_NATIVE_GATEWAY_DEADLINE_UNVERIFIED", "PPI_DIRECT_SINGLE_WIRE_BUSY",
})
SCALPING_REQUEST_DENIALS = frozenset({
    "PPI_NATIVE_DEMAND_DENIED", "PPI_NATIVE_DEMAND_METHOD_DENIED",
    "PPI_NATIVE_DEMAND_ROLE_DENIED", "PPI_NATIVE_DEMAND_IDENTITY_DENIED",
    "PPI_GATEWAY_UNREGISTERED_CLIENT",
})


def _unique_capability_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("INTRADAY_CAPABILITY_DUPLICATE_KEY")
        result[key] = value
    return result


def _finite_capability_number(encoded):
    number = float(encoded)
    if not math.isfinite(number):
        raise ValueError("INTRADAY_CAPABILITY_NONFINITE_NUMBER")
    return number


def _capability_detail(contract):
    """The existing identity state durably owns the recovery/warmup barrier."""
    encoded = (contract or {}).get("detail") or "{}"
    if len(encoded) > 16 * 1024:
        raise ValueError("INTRADAY_CAPABILITY_STATE_BOUND")
    try:
        detail = json.loads(encoded, object_pairs_hook=_unique_capability_keys,
            parse_float=_finite_capability_number, parse_constant=_finite_capability_number)
    except (ValueError, TypeError):
        if ((contract or {}).get("state") in INTRADAY_CAPABILITY_CLOSED_STATES
                or '"capability"' in encoded or encoded.lstrip().startswith(("{", "["))):
            raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
        return None
    if not isinstance(detail, dict) or detail.get("schema") != INTRADAY_CAPABILITY_SCHEMA:
        if (contract or {}).get("state") in INTRADAY_CAPABILITY_CLOSED_STATES or (isinstance(detail, dict) and "capability" in detail):
            raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
        return None
    capability = detail.get("capability")
    if not isinstance(capability, dict):
        raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
    for field, count in (("identity", 5), ("request", 3), ("negative_origin_identity", 5)):
        values = capability.get(field)
        if (not isinstance(values, list) or len(values) != count
                or any(not isinstance(value, str) or not 0 < len(value) <= 256 for value in values)):
            raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
    request = [capability["identity"][index] for index in (0, 1, 4)]
    if (capability["request"] != request
            or [capability["negative_origin_identity"][index] for index in (0, 1, 4)] != request):
        raise ValueError("INTRADAY_CAPABILITY_IDENTITY_MISMATCH")
    try:
        first, last, due = [aware_datetime(capability[field]) for field in
            ("first_seen_at", "last_seen_at", "retry_due_at")]
        checked = aware_datetime(contract["checked_at"])
        if (not first <= last <= due or last > checked
                or (due - last).total_seconds() > INTRADAY_NEGATIVE_MAX_TTL_SECONDS):
            raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
        if not capability.get("warmup_reset_required"):
            if not aware_datetime(capability["warmup_after"]) == aware_datetime(capability["recovered_at"]) == last:
                raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID") from exc
    if (type(capability.get("attempts")) is not int or not 1 <= capability["attempts"] <= 2147483647
            or type(capability.get("consecutive_failures")) is not int
            or not 0 <= capability["consecutive_failures"] <= 3
            or not isinstance(capability.get("warmup_reset_required"), bool)
            or not isinstance(capability.get("catalog_config_fingerprint"), str)
            or len(capability["catalog_config_fingerprint"]) != 64
            or any(char not in "0123456789abcdef" for char in capability["catalog_config_fingerprint"])
            or capability.get("session_id") != last.astimezone(TZ).date().isoformat()
            or not isinstance(capability.get("identity"), list) or len(capability["identity"]) != 5
            or ((contract or {}).get("state") in {INTRADAY_CAPABILITY_WARMUP_STATE, INTRADAY_CAPABILITY_REJECTED_STATE}
                and capability["warmup_reset_required"])):
        raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
    cooldown = min(INTRADAY_NEGATIVE_MAX_TTL_SECONDS, INTRADAY_NEGATIVE_TTL_SECONDS *
        2 ** (max(1, capability["consecutive_failures"]) - 1))
    if (due - last).total_seconds() != cooldown:
        raise ValueError("INTRADAY_CAPABILITY_STATE_INVALID")
    return dict(capability)


def _capability_fingerprint(record, dynamic_selection):
    """Only this request's contract and effective config invalidate a negative.

    Catalog capture timestamps/run IDs and market-data clocks are excluded:
    refreshing the same catalog must not hammer an unsupported vendor route.
    """
    if any(not isinstance(item, str) or not 0 < len(item) <= 256 for item in _identity(record)):
        raise ValueError("INTRADAY_CAPABILITY_IDENTITY_BOUND")
    encoded_metadata = record.get("metadata_json") or "{}"
    if len(encoded_metadata) > 128 * 1024:
        raise ValueError("INTRADAY_CATALOG_METADATA_BOUND")
    raw = json.loads(encoded_metadata)
    raw = raw if isinstance(raw, dict) else {}
    metadata = {key: value for key, value in raw.items() if key in {
        "financial_contract_v17", "paper_family_contract_v1", "_contract_bridge",
        "_contract_conflicts", "_discovery_source", "_availability_source"}}
    def terms(value):
        if isinstance(value, dict):
            return {key: terms(item) for key, item in value.items() if key not in {
                "observed_at", "checked_at", "received_at", "first_received_at",
                "last_verified_at", "captured_at", "collected_at", "last_seen_at", "run_id"}}
        return [terms(item) for item in value] if isinstance(value, list) else value
    metadata = terms(metadata)
    config = {key: os.getenv(key) for key in (
        "PAPER_SCALPING_MODE", "PAPER_INTRADAY_SCAN_SECONDS", "PAPER_INTRADAY_BATCH_LIMIT",
        "PAPER_SCALPING_MIN_NET_MARGIN", "PAPER_SCALPING_MAX_SPREAD",
        "PAPER_SCALPING_SCORE_THRESHOLD", "PAPER_SCALPING_RISK_PER_TRADE",
        "PAPER_SCALPING_STOP_LOSS_PCT", "PAPER_SCALPING_TARGET_GAIN_PCT",
        "PAPER_SCALPING_MAX_HOLD_MINUTES", "PAPER_SCALPING_MAX_OPEN_POSITIONS")}
    value = {"schema": INTRADAY_CAPABILITY_SCHEMA, "identity": _identity(record),
        "status": record.get("status"), "capability": record.get("capability"),
        "settlement_source": record.get("settlement_source"), "contract": metadata,
        "config": config, "dynamic": dynamic_selection.get("dynamic", False),
        "dynamic_fingerprint": dynamic_selection.get("policy_state", {}).get("fingerprint"),
        "dynamic_configuration_fingerprint": dynamic_selection.get("policy_state", {}).get("configuration_fingerprint"),
        "effective_cadence_seconds": dynamic_selection.get("cadence_seconds"),
        "approved_limit": dynamic_selection.get("limit")}
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


class IntradayCapabilityCache:
    """Bounded LRU over durable request-scoped negative/recovery metadata.

    Eviction only drops a memory copy. The existing full-identity contract row
    retains cooldown and warmup, so neither eviction nor restart permits a BUY
    or an early retry. There is no new catalog status/AVAILABLE authority.
    """
    def __init__(self, maximum=INTRADAY_CAPABILITY_CACHE_MAX_ENTRIES):
        if not 1 <= maximum <= INTRADAY_CAPABILITY_CACHE_MAX_ENTRIES:
            raise ValueError("INTRADAY_CAPABILITY_CACHE_BOUND_INVALID")
        self.maximum = maximum
        self.entries = OrderedDict()
        self.evictions = 0

    @staticmethod
    def request(record):
        return (record["ticker"], record["instrument_type"], record["settlement"])

    def remember(self, record, value):
        key = self.request(record)
        self.entries[key] = dict(value, identity=list(_identity(record)))
        self.entries.move_to_end(key)
        while len(self.entries) > self.maximum:
            self.entries.popitem(last=False)
            self.evictions = min(2147483647, self.evictions + 1)
        return dict(self.entries[key])

    def restore(self, record, contract):
        # The request omits market/currency. Never transfer state to a sibling
        # full identity; selectors already deny simultaneously ambiguous aliases.
        value = _capability_detail(contract)
        if value is not None:
            if value.get("identity") != list(_identity(record)):
                raise ValueError("INTRADAY_CAPABILITY_IDENTITY_MISMATCH")
            return self.remember(record, value)
        cached = self.entries.get(self.request(record))
        return dict(cached) if cached and cached.get("identity") == list(_identity(record)) else None

    def decision(self, value, *, at, fingerprint):
        if value is None:
            return {"allowed": True, "reprobe": False, "reason": "NO_NEGATIVE_CAPABILITY"}
        now = aware_datetime(at)
        last = aware_datetime(value["last_seen_at"])
        if now < last:
            return {"allowed": False, "reprobe": False, "reason": "INTRADAY_CAPABILITY_CLOCK_ROLLBACK"}
        session_id = now.astimezone(TZ).date().isoformat()
        changed_session = session_id != value.get("session_id")
        changed_config = fingerprint != value.get("catalog_config_fingerprint")
        if not value["warmup_reset_required"] and not changed_session and not changed_config:
            return {"allowed": True, "reprobe": False, "reason": "RECOVERED_REQUIRES_NATIVE_WARMUP"}
        due = (now - last).total_seconds() >= INTRADAY_REPROBE_MIN_SPACING_SECONDS if (
            changed_session or changed_config) else now >= aware_datetime(value["retry_due_at"])
        reason = ("INTRADAY_CAPABILITY_SESSION_REPROBE" if changed_session else
                  "INTRADAY_CAPABILITY_CATALOG_CONFIG_REPROBE" if changed_config else
                  "INTRADAY_CAPABILITY_TTL_REPROBE")
        return {"allowed": due, "reprobe": due, "reason": reason if due else "INTRADAY_CAPABILITY_COOLDOWN"}

    def begin_probe(self, record, previous, *, at, fingerprint, reason):
        """Persistable attempt admission precedes the wire, even across death."""
        now = aware_datetime(at)
        if now < aware_datetime(previous["last_seen_at"]):
            raise ValueError("INTRADAY_CAPABILITY_CLOCK_ROLLBACK")
        session_id = now.astimezone(TZ).date().isoformat()
        same_context = (previous.get("session_id") == session_id
            and previous.get("catalog_config_fingerprint") == fingerprint)
        failures = previous["consecutive_failures"] if same_context else 0
        cooldown = min(INTRADAY_NEGATIVE_MAX_TTL_SECONDS, INTRADAY_NEGATIVE_TTL_SECONDS *
            2 ** (max(1, failures) - 1))
        pending = dict(previous, last_seen_at=_stamp(now),
            retry_due_at=_stamp(now + timedelta(seconds=cooldown)), session_id=session_id,
            attempts=min(2147483647, previous["attempts"] + 1),
            last_result="READ_ONLY_REPROBE_PENDING", reason_code=reason,
            capability_status="REPROBE_PENDING", catalog_config_fingerprint=fingerprint,
            consecutive_failures=failures, warmup_reset_required=True, warmup_after=None,
            reprobe_reason=reason, probe_started_at=_stamp(now))
        return self.remember(record, pending)

    def outcome(self, record, previous, *, at, fingerprint, result, recovered=False,
                probe_reason=None, attempt_started=False):
        now = aware_datetime(at)
        session_id = now.astimezone(TZ).date().isoformat()
        previous = previous or {}
        if previous and now < aware_datetime(previous.get("probe_started_at") or previous["last_seen_at"]):
            raise ValueError("INTRADAY_CAPABILITY_CLOCK_ROLLBACK")
        same_context = (previous.get("session_id") == session_id
            and previous.get("catalog_config_fingerprint") == fingerprint)
        failures = min(3, int(previous.get("consecutive_failures", 0)) + 1) if same_context else 1
        cooldown = INTRADAY_NEGATIVE_TTL_SECONDS if recovered else min(INTRADAY_NEGATIVE_MAX_TTL_SECONDS,
            INTRADAY_NEGATIVE_TTL_SECONDS * (2 ** (failures - 1)))
        value = {"first_seen_at": previous.get("first_seen_at") or _stamp(now),
            "last_seen_at": _stamp(now), "retry_due_at": _stamp(now + timedelta(seconds=cooldown)),
            "session_id": session_id, "attempts": min(2147483647, int(previous.get("attempts", 0)) + int(not attempt_started)),
            "last_result": result, "recovered_at": _stamp(now) if recovered else None,
            "reason_code": ("INTRADAY_CAPABILITY_RECOVERED_WARMUP_REQUIRED" if recovered else
                result if result == "PPI_INSTRUMENT_NOT_FOUND" else "INTRADAY_CAPABILITY_REPROBE_FAILED"),
            "capability_status": ("RECOVERED_WARMUP" if recovered else
                "UNSUPPORTED" if result == "PPI_INSTRUMENT_NOT_FOUND" else "REPROBE_FAILED"),
            "catalog_config_fingerprint": fingerprint, "consecutive_failures": 0 if recovered else failures,
            "warmup_reset_required": not recovered, "warmup_after": _stamp(now) if recovered else None,
            "identity": list(_identity(record)), "request": list(self.request(record)),
            "negative_origin_identity": previous.get("negative_origin_identity") or list(_identity(record))}
        value["reprobe_reason"] = probe_reason
        return self.remember(record, value)


def _invalidate_intraday_capability(store, record, capability, *, at):
    # Invalidate stale BUY authority before publishing the negative. Historical
    # source points/candidates are preserved for audit and excluded by the epoch.
    previous = previous_for_session(_state(store, _identity(record)), received_at=at) or {}
    detail = json.dumps({"schema": INTRADAY_CAPABILITY_SCHEMA, "capability": capability},
        sort_keys=True, separators=(",", ":"), allow_nan=False)
    state = ("INTRADAY_CAPABILITY_REPROBE_PENDING" if capability.get("capability_status") == "REPROBE_PENDING" else
        "PPI_INSTRUMENT_NOT_FOUND" if capability["last_result"] == "PPI_INSTRUMENT_NOT_FOUND" else
        "INTRADAY_CAPABILITY_REPROBE_FAILED")
    with store.connect() as connection:
        register_exact_time(connection)
        connection.execute("""INSERT OR REPLACE INTO ppi_intraday_contract_state
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (*_identity(record), state,
          0, 0, previous.get("changed_closed_points", 0), 0, None, _stamp(at), detail))


def _capability_event(store, kind, record, capability):
    if kind == "INTRADAY_SCALPING_UNSUPPORTED":
        # Existing SHADOW readers require the native code and terminal identity
        # JSON exactly. Detailed telemetry is a separate structured event.
        store.event(kind, f"{record['ticker']}: PPI_INSTRUMENT_NOT_FOUND;shadow_identity=" +
            json.dumps(_identity(record), separators=(",", ":")))
        kind = "INTRADAY_SCALPING_CAPABILITY_NEGATIVE"
    store.event(kind, json.dumps(capability, sort_keys=True,
        separators=(",", ":"), allow_nan=False))


def _intraday_read_error_code(reader, error, classify_read_error):
    """Keep SDK body exceptions behind the current sanitized transport result.

    Rate-limit/authentication statuses take precedence even if a malformed
    vendor body says Instrument not found. Other exact native classifications,
    including a legitimate 404 capability gap, remain request-scoped.
    """
    from rc6_ppi_gateway_reader_adapter import gateway_reader_needs_reattach
    if gateway_reader_needs_reattach(error):
        return "PPI_GATEWAY_REATTACH_REQUIRED"
    native = classify_read_error(error)
    transport = getattr(reader, "last_read_error_code", None)
    transport = transport if isinstance(transport, str) else None
    if transport in {"PPI_HTTP_401", "PPI_HTTP_403", "PPI_SESSION_INVALID"}:
        return "PPI_SESSION_INVALID"
    if (transport in SCALPING_PROVIDER_BACKPRESSURE
            or transport in SCALPING_GATEWAY_REQUEST_HOLDS
            or transport in SCALPING_REQUEST_DENIALS):
        return transport
    if native in SCALPING_PROVIDER_BACKPRESSURE or str(error) in SCALPING_PROVIDER_BACKPRESSURE:
        return native if native in SCALPING_PROVIDER_BACKPRESSURE else str(error)
    if native == "PPI_EXCEPTION" and transport in {
            "PPI_HTTP_408", "PPI_HTTP_500", "PPI_HTTP_502", "PPI_HTTP_503", "PPI_HTTP_504"}:
        return transport
    return native


def shadow_sampling_plan(catalog, *, at, session_open, frozen, capacity,
                         observations=(), events=(), opened=(), previous=None,
                         phase="OPEN", policy=None, market_provider="PPI", iol_windows=None):
    """Separate dense SHADOW scheduler; no change to the productive 40 policy.

    Uses the existing exact equity-family contract. Caller supplies empirical
    capacity and a preopen hash, not an arbitrary replacement batch number.
    This adapter never evaluates/promotes a PAPER candidate or writes its DB.
    Confirmed interval-volume/freshness/economics/risk still belong to the
    existing evaluator and broker; a SHADOW HOT state grants no BUY authority.
    """
    from rc6_dynamic_universe.orchestrator import UniverseOrchestrator, EnginePolicy
    selected_policy = policy or EnginePolicy()
    if selected_policy.engine != "SCALPING":
        raise ValueError("SCALPING_STRATEGY_REQUIRED")
    return UniverseOrchestrator(catalog, policy=selected_policy).plan(
        at=at, session_open=session_open, frozen=frozen, capacity=capacity,
        observations=observations, events=events, opened=opened,
        previous=previous, phase=phase, market_provider=market_provider, iol_windows=iol_windows)


def _stamp(value):
    return aware_datetime(value).astimezone(timezone.utc).isoformat(timespec="microseconds")


def _decimal(value, *, positive=False, nonnegative=False):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("INTRADAY_INVALID_NUMBER") from exc
    if not result.is_finite() or (positive and result <= 0) or (nonnegative and result < 0):
        raise ValueError("INTRADAY_NUMBER_OUT_OF_RANGE")
    return result


def _canonical_number_for_digest(value):
    """Exact numeric equality, bounded by coefficient length, not magnitude.

    ``Decimal.normalize()`` can round under the current arithmetic context;
    and fixed-point formatting can expand an enormous exponent. Represent the
    exact coefficient and exponent after removing insignificant trailing zeros.
    This is a one-way forensic commitment, never a trading-data conversion.
    """
    number = _decimal(value)
    sign, digits, exponent = number.as_tuple()
    end = len(digits)
    while end > 1 and digits[end - 1] == 0:
        end -= 1
        exponent += 1
    if end == 1 and digits[0] == 0:
        sign, exponent = 0, 0
    return f"{sign}:{''.join(str(digit) for digit in digits[:end])}:{exponent}"


def _revision_digest(price, volume):
    numeric_pair = [_canonical_number_for_digest(price),
                    _canonical_number_for_digest(volume)]
    return hashlib.sha256(json.dumps(numeric_pair, separators=(",", ":")).encode()).hexdigest()


def _sample_closed_revision(connection, identity, event_at, received_at,
                            baseline, incoming, *, age_seconds):
    """Record one bounded, hash-only causal pair; never relax a rejection.

    Daily/identity caps are fixed in code and enforced inside the caller's
    IMMEDIATE transaction. Duplicate retries use the same key and consume no
    additional budget. Source values and vendor payloads are never persisted.
    """
    day = aware_datetime(received_at).astimezone(TZ).date().isoformat()
    incoming_hash = _revision_digest(*incoming)
    prefix = (day, *identity, event_at, incoming_hash)
    if connection.execute("""SELECT 1 FROM ppi_intraday_revision_forensics
      WHERE session_day=? AND symbol=? AND asset_class=? AND market=?
        AND currency=? AND settlement=? AND event_at=? AND incoming_sha256=?""",
                          prefix).fetchone():
        return "DUPLICATE"
    if connection.execute("""SELECT COUNT(*) FROM ppi_intraday_revision_forensics
      WHERE session_day=?""", (day,)).fetchone()[0] >= INTRADAY_REVISION_FORENSICS_MAX_DAILY:
        return "BUDGET_CAPPED"
    if connection.execute("""SELECT COUNT(*) FROM ppi_intraday_revision_forensics
      WHERE session_day=? AND symbol=? AND asset_class=? AND market=?
        AND currency=? AND settlement=?""", (day, *identity)).fetchone()[0] >= INTRADAY_REVISION_FORENSICS_MAX_IDENTITY_DAILY:
        return "BUDGET_CAPPED"
    price_changed = int(_decimal(baseline[0]) != _decimal(incoming[0]))
    volume_changed = int(_decimal(baseline[1]) != _decimal(incoming[1]))
    if not (price_changed or volume_changed):
        raise ValueError("INTRADAY_REVISION_FORENSICS_INCONSISTENT")
    connection.execute("""INSERT INTO ppi_intraday_revision_forensics
      (session_day,symbol,asset_class,market,currency,settlement,event_at,
       incoming_sha256,baseline_sha256,received_at,age_seconds,
       price_changed,volume_changed,policy_schema)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
      (*prefix, _revision_digest(*baseline), received_at, str(age_seconds),
       price_changed, volume_changed, INTRADAY_REVISION_FORENSICS_SCHEMA))
    return "SAMPLED"


def _field(row, name):
    if not isinstance(row, dict):
        return None
    return {str(key).lower(): value for key, value in row.items()}.get(name.lower())


def normalize_payload(payload, *, received_at, local_day=None):
    """Valida la forma observada de PPI sin inventar OHLC ni unidad nominal."""
    if not isinstance(payload, list):
        raise ValueError("INTRADAY_NOT_A_LIST")
    received = aware_datetime(received_at).astimezone(timezone.utc)
    local_day = local_day or received.astimezone(TZ).date()
    points = []
    seen = set()
    for raw in payload:
        if not isinstance(raw, dict):
            raise ValueError("INTRADAY_ROW_NOT_OBJECT")
        event = aware_datetime(_field(raw, "date")).astimezone(timezone.utc)
        price = _decimal(_field(raw, "price"), positive=True)
        volume = _decimal(_field(raw, "volume"), nonnegative=True)
        if event > received + timedelta(seconds=5):
            raise ValueError("INTRADAY_EVENT_IN_FUTURE")
        if event.astimezone(TZ).date() != local_day:
            continue
        event_at = event.isoformat(timespec="microseconds")
        if event_at in seen:
            raise ValueError("INTRADAY_DUPLICATE_MINUTE")
        seen.add(event_at)
        points.append((event_at, price, volume))
    if points != sorted(points, key=lambda item: item[0]):
        raise ValueError("INTRADAY_NOT_ASCENDING")
    return points


def init_schema(store):
    """Initialize native inputs once, including the canonical #456 authority.

    PaperStore already owns this immutable evidence table. A standalone
    Intraday store uses the identical table/index before entering its loop;
    evaluation performs only its existing transactional INSERT OR IGNORE.
    """
    with store.connect() as connection:
        register_exact_time(connection)
        connection.executescript("""
        CREATE TABLE IF NOT EXISTS decision_evidence_snapshots(
          decision_key TEXT PRIMARY KEY, captured_at TEXT NOT NULL,
          schema_version TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
          payload_json TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_decision_evidence_captured
          ON decision_evidence_snapshots(captured_at, decision_key);
        CREATE TABLE IF NOT EXISTS ppi_intraday_points(
          symbol TEXT NOT NULL, asset_class TEXT NOT NULL, market TEXT NOT NULL,
          currency TEXT NOT NULL, settlement TEXT NOT NULL, event_at TEXT NOT NULL,
          price TEXT NOT NULL, volume TEXT NOT NULL, first_received_at TEXT NOT NULL,
          last_verified_at TEXT NOT NULL, source TEXT NOT NULL,
          PRIMARY KEY(symbol,asset_class,market,currency,settlement,event_at));
        CREATE INDEX IF NOT EXISTS idx_intraday_identity_time ON ppi_intraday_points(
          symbol,asset_class,market,currency,settlement,event_at);
        CREATE INDEX IF NOT EXISTS idx_shadow_intraday_event_jd
          ON ppi_intraday_points(julianday(event_at) DESC);
        CREATE TABLE IF NOT EXISTS ppi_intraday_contract_state(
          symbol TEXT NOT NULL, asset_class TEXT NOT NULL, market TEXT NOT NULL,
          currency TEXT NOT NULL, settlement TEXT NOT NULL, state TEXT NOT NULL,
          observations INTEGER NOT NULL, stable_overlap INTEGER NOT NULL,
          changed_closed_points INTEGER NOT NULL, new_points INTEGER NOT NULL,
          last_source_at TEXT, checked_at TEXT NOT NULL, detail TEXT NOT NULL,
          PRIMARY KEY(symbol,asset_class,market,currency,settlement));
        CREATE TABLE IF NOT EXISTS ppi_intraday_revision_forensics(
          session_day TEXT NOT NULL, symbol TEXT NOT NULL,
          asset_class TEXT NOT NULL, market TEXT NOT NULL,
          currency TEXT NOT NULL, settlement TEXT NOT NULL,
          event_at TEXT NOT NULL, incoming_sha256 TEXT NOT NULL,
          baseline_sha256 TEXT NOT NULL, received_at TEXT NOT NULL,
          age_seconds TEXT NOT NULL, price_changed INTEGER NOT NULL
            CHECK(price_changed IN (0,1)), volume_changed INTEGER NOT NULL
            CHECK(volume_changed IN (0,1)), policy_schema TEXT NOT NULL,
          PRIMARY KEY(session_day,symbol,asset_class,market,currency,
                      settlement,event_at,incoming_sha256));
        CREATE TABLE IF NOT EXISTS scalping_candidates(
          id INTEGER PRIMARY KEY AUTOINCREMENT, evaluated_at TEXT NOT NULL,
          symbol TEXT NOT NULL, asset_class TEXT NOT NULL, market TEXT NOT NULL,
          currency TEXT NOT NULL, settlement TEXT NOT NULL, action TEXT NOT NULL,
          score TEXT NOT NULL, price TEXT, volume TEXT, points INTEGER NOT NULL,
          reason TEXT NOT NULL, economics_json TEXT NOT NULL,
          UNIQUE(symbol,asset_class,market,currency,settlement,evaluated_at));
        CREATE INDEX IF NOT EXISTS idx_scalping_candidates_at ON scalping_candidates(evaluated_at,id);
        CREATE INDEX IF NOT EXISTS idx_shadow_candidate_evaluated_jd
          ON scalping_candidates(julianday(evaluated_at),id);
        CREATE TABLE IF NOT EXISTS intraday_scalping_worker_state(
          id INTEGER PRIMARY KEY CHECK(id=1), heartbeat_at TEXT NOT NULL,
          state TEXT NOT NULL, cursor INTEGER NOT NULL, selected INTEGER NOT NULL,
          successful INTEGER NOT NULL, failed INTEGER NOT NULL,
          points_inserted INTEGER NOT NULL, confirmed_identities INTEGER NOT NULL,
          candidates INTEGER NOT NULL, real_orders_sent INTEGER NOT NULL,
          detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS intraday_scalping_iol_cycles(
          attempted_at TEXT PRIMARY KEY, completed_at TEXT NOT NULL,
          evaluated_count INTEGER NOT NULL, detail TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_scalping_evaluated_cycle
          ON intraday_scalping_iol_cycles(completed_at) WHERE evaluated_count > 0;
        """)


def _identity(record):
    return tuple(record[key] for key in
                 ("ticker", "instrument_type", "market", "currency", "settlement"))


def _quote_identity(record):
    return dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), _identity(record)))


def _market_open(at):
    # Fuente única RC5: intervalo regular BYMA PAPER [10:30,17:00).
    return byma_paper_spot_open(aware_datetime(at))


def select_batch(store, *, limit, cursor=0):
    """Return only full-key READY identities supported by this strategy.

    ``candidate_identity_v2`` is the runtime readiness authority.  Falling
    back to every AVAILABLE catalog row used to spend most rotations on
    families that this strategy must reject later and could also collapse two
    currency/market identities into one request.  Absence of the v2 gate is
    therefore fail-closed for scalping. The PPI Intraday call has no venue
    selector: a foreign-market catalog identity cannot inherit a BYMA signal.
    """
    if not 8 <= limit <= 40:
        raise ValueError("INTRADAY_BATCH_LIMIT_OUT_OF_RANGE")
    with store.connect() as connection:
        register_exact_time(connection)
        if not connection.execute("""SELECT 1 FROM sqlite_master
          WHERE type='table' AND name='candidate_identity_v2'""").fetchone():
            return [], cursor, 0
        placeholders = ",".join("?" for _ in SCALPING_STRATEGY_FAMILIES)
        rows = [dict(row) for row in connection.execute(f"""
          SELECT c.ticker,c.instrument_type,c.market,c.currency,c.settlement,
                 c.capability,c.status,c.settlement_source,c.metadata_json
          FROM financial_instrument_catalog c
          JOIN candidate_identity_v2 r
            ON r.ticker=c.ticker AND r.instrument_type=c.instrument_type
           AND r.market=c.market AND r.currency=c.currency
           AND r.settlement=c.settlement
          WHERE c.status='AVAILABLE' AND r.status='AVAILABLE'
            AND r.can_simulate=1
            AND UPPER(c.instrument_type) IN ({placeholders})
            AND c.market='BYMA'
            AND c.capability LIKE 'READY_PAPER_%'
            AND c.currency<>'UNKNOWN' AND c.market<>'UNKNOWN'
          ORDER BY c.instrument_type,c.market,c.currency,c.ticker,c.settlement
        """, tuple(sorted(SCALPING_STRATEGY_FAMILIES))).fetchall()]
        opened = {tuple(row) for row in connection.execute("""
            SELECT symbol,asset_class,market,currency,settlement
            FROM paper_positions WHERE status='OPEN'""")}
    unique = {}
    for row in rows:
        try:
            family = family_name(row["instrument_type"])
        except ValueError:
            continue
        if family not in SCALPING_STRATEGY_FAMILIES:
            continue
        # The PPI intraday route does not take currency/market.  More than one
        # READY full identity for the same literal request is ambiguous and is
        # excluded instead of choosing an arbitrary sibling.
        request_key = (row["ticker"], row["instrument_type"], row["settlement"])
        unique.setdefault(request_key, []).append(row)
    rows = [values[0] for values in unique.values() if len(values) == 1]
    held = [row for row in rows if _identity(row) in opened]
    unheld = [row for row in rows if _identity(row) not in opened]
    focus = [row for row in unheld if row["ticker"] in FOCUS]
    # An eight-instrument focus list must not consume an entire supported
    # eight-instrument batch. Positions retain precedence over both groups.
    has_nonfocus = len(unheld) > len(focus)
    focus_limit = max(0, limit - len(held) - int(has_nonfocus))
    priority = held + focus[:focus_limit]
    priority_keys = {_identity(row) for row in priority}
    rotation = [row for row in unheld if _identity(row) not in priority_keys]
    slots = max(0, limit - len(priority))
    if rotation and slots:
        start = cursor % len(rotation)
        selected = [rotation[(start + index) % len(rotation)] for index in range(min(slots, len(rotation)))]
        next_cursor = (start + len(selected)) % len(rotation)
    else:
        selected, next_cursor = [], cursor
    return (priority + selected)[:limit], next_cursor, len(rows)


def select_runtime_batch(store, *, limit, cursor=0, at, controller=None):
    """OFF returns the original batch; approved selection has its own gate."""
    baseline, next_cursor, universe = select_batch(store, limit=limit, cursor=cursor)
    from rc6_dynamic_universe.promotion import capacity_controller_from_environment
    controller = controller or capacity_controller_from_environment(getattr(store, "path", None))
    if controller.state(at)["status"] != "APPROVED_DYNAMIC":
        return baseline, next_cursor, universe, {"dynamic": False}
    with store.connect() as c:
        opened = [tuple(r) for r in c.execute("""SELECT symbol,asset_class,market,currency,settlement
            FROM paper_positions WHERE status='OPEN' AND asset_class IN ('ACCIONES','CEDEARS','ETFS')""")]
        rows = [dict(r) for r in c.execute("""SELECT c.ticker,c.instrument_type,c.market,c.currency,c.settlement,
            c.capability,c.status,c.settlement_source,c.metadata_json FROM financial_instrument_catalog c JOIN candidate_identity_v2 r
            USING(ticker,instrument_type,market,currency,settlement)
            WHERE c.status='AVAILABLE' AND r.status='AVAILABLE' AND r.can_simulate=1
              AND c.market='BYMA'
              AND c.capability LIKE 'READY_PAPER_%' AND c.instrument_type IN ('ACCIONES','CEDEARS','ETFS')""")]
    selection = controller.selection("SCALPING", baseline, as_of=at, opened=opened)
    if not selection["dynamic"]:
        return baseline, next_cursor, universe, selection
    aliases = {}
    for row in rows:
        aliases.setdefault((row["ticker"], row["instrument_type"], row["settlement"]), []).append(row)
    ready = {_identity(values[0]): values[0] for values in aliases.values() if len(values) == 1}
    selected = [ready[k] for k in selection["selected"] if k in ready]
    return selected, cursor, universe, selection


def _state(store, identity):
    with store.connect() as connection:
        return _read_intraday_state(connection, identity)


def _read_intraday_state(connection, identity):
    row = connection.execute("""SELECT * FROM ppi_intraday_contract_state
      WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?""",
      identity).fetchone()
    return dict(row) if row else None


def _latest_intraday_event_at(connection, identity):
    row = connection.execute("""SELECT event_at FROM ppi_intraday_points
      WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
      ORDER BY event_at DESC LIMIT 1""", identity).fetchone()
    return row["event_at"] if row else None


def _request_capability_state(store, record):
    """A retired catalog alias cannot erase the same literal wire's negative.

    Only this request is queried, with one bounded result. The original full
    identity remains provenance; state/points/counters of sibling identities
    are never used for contract confirmation or entry.
    """
    current = _state(store, _identity(record))
    capability = _capability_detail(current)
    with store.connect() as connection:
        register_exact_time(connection)
        row = connection.execute("""SELECT * FROM ppi_intraday_contract_state
            WHERE symbol=? AND asset_class=? AND settlement=?
              AND state IN ('PPI_INSTRUMENT_NOT_FOUND','INTRADAY_CAPABILITY_REPROBE_FAILED',
                            'INTRADAY_CAPABILITY_REPROBE_PENDING','INTRADAY_CAPABILITY_WARMUP_PENDING',
                            'INTRADAY_CAPABILITY_WARMUP_REJECTED_CLOSED_POINTS')
            ORDER BY rc6_instant_us(checked_at) DESC,market,currency LIMIT 1""",
            IntradayCapabilityCache.request(record)).fetchone()
    if row is None:
        return current
    context = dict(row)
    negative = _capability_detail(context)
    source_identity = [context[key] for key in ("symbol", "asset_class", "market", "currency", "settlement")]
    if negative is None or negative.get("identity") != source_identity:
        raise ValueError("INTRADAY_CAPABILITY_IDENTITY_MISMATCH")
    if capability and aware_datetime(capability["last_seen_at"]) >= aware_datetime(negative["last_seen_at"]):
        return current
    rebound = dict(negative, identity=list(_identity(record)),
        negative_origin_identity=negative.get("negative_origin_identity") or source_identity)
    # Adapt the cache context only. persist_payload still reads its own full
    # identity; no alias history or closed-point rejection is inherited.
    return dict(context, detail=json.dumps({"schema": INTRADAY_CAPABILITY_SCHEMA,
        "capability": rebound}, sort_keys=True, separators=(",", ":"), allow_nan=False))


def persist_payload(store, record, points, *, received_at, capability_recovery=None):
    identity = _identity(record)
    received_at = _stamp(received_at)
    points = [(_stamp(t), _decimal(p, positive=True), _decimal(v, nonnegative=True)) for t,p,v in points]
    if any(aware_datetime(t) > aware_datetime(received_at) for t,_,_ in points):
        raise ValueError("INTRADAY_EVENT_IN_FUTURE")
    # Contract state is trading-session scoped. A rejection from a prior local
    # trading day must never poison the next session.
    previous = previous_for_session(_state(store, identity), received_at=received_at)
    capability = capability_recovery or _capability_detail(previous)
    if capability and aware_datetime(received_at) < aware_datetime(capability.get("probe_started_at") or capability["last_seen_at"]):
        raise ValueError("INTRADAY_CAPABILITY_CLOCK_ROLLBACK")
    payload_present = bool(points)
    if capability_recovery is not None:
        # A successful probe establishes a new causal epoch. Its historical
        # backfill is audit-only; every indicator point must arrive after it.
        previous = dict(previous or {}, observations=0, stable_overlap=0)
    if capability and capability.get("warmup_reset_required") and payload_present:
        # Direct/restarted callers cannot turn a negative into confirmed data
        # without performing the same fresh, read-only recovery protocol.
        source_age = (aware_datetime(received_at) - aware_datetime(points[-1][0])).total_seconds()
        if not 0 <= source_age <= INTRADAY_SOURCE_MAX_AGE_SECONDS:
            raise ValueError("INTRADAY_REPROBE_NO_FRESH_SOURCE")
        capability = dict(capability, warmup_reset_required=False,
            warmup_after=_stamp(received_at), recovered_at=_stamp(received_at),
            last_seen_at=_stamp(received_at), session_id=aware_datetime(received_at).astimezone(TZ).date().isoformat(),
            retry_due_at=_stamp(aware_datetime(received_at) + timedelta(seconds=INTRADAY_NEGATIVE_TTL_SECONDS)),
            attempts=min(2147483647, capability["attempts"] + 1), consecutive_failures=0,
            last_result="READ_ONLY_RECOVERED", reason_code="INTRADAY_CAPABILITY_RECOVERED_WARMUP_REQUIRED",
            capability_status="RECOVERED_WARMUP")
        previous = dict(previous or {}, observations=0, stable_overlap=0)
    if capability and aware_datetime(received_at) < aware_datetime(capability["last_seen_at"]):
        raise ValueError("INTRADAY_CAPABILITY_CLOCK_ROLLBACK")
    warmup_after = capability.get("warmup_after") if capability else None
    if warmup_after:
        epoch = aware_datetime(warmup_after)
        if epoch > aware_datetime(received_at):
            raise ValueError("INTRADAY_CAPABILITY_CLOCK_ROLLBACK")
        points = [point for point in points if aware_datetime(point[0]) > epoch]
    stable = changed = inserted = refreshed = sampled = capped = 0
    closed_volume_revised = False
    down_steps = sum(1 for left, right in zip(points, points[1:]) if right[2] < left[2])
    volume_evidence, volume_reason = _volume_diagnostics(record, [p[2] for p in points], received_at)
    with store.connect() as connection:
        register_exact_time(connection)
        connection.execute("BEGIN IMMEDIATE")
        for event_at, price, volume in points:
            existing = connection.execute("""SELECT price,volume FROM ppi_intraday_points
              WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=? AND event_at=?""",
              (*identity, event_at)).fetchone()
            values = (format(price, "f"), format(volume, "f"))
            if existing:
                decision = classify_revision(
                    event_at=event_at, received_at=received_at,
                    old_price=existing[0], old_volume=existing[1],
                    new_price=values[0], new_volume=values[1])
                if decision["closed_revision"]:
                    forensic = _sample_closed_revision(connection, identity,
                        event_at, received_at, existing, values,
                        age_seconds=decision["age_seconds"])
                    sampled += int(forensic == "SAMPLED")
                    capped += int(forensic == "BUDGET_CAPPED")
                    # A closed price revision invalidates the signal. Volume-only
                    # revisions are audited against the original stored point.
                    if _decimal(existing[0]) != price:
                        changed += 1
                        continue
                    closed_volume_revised = True
                if decision["refresh"]:
                    # PPI may finalize the still-forming recent minute. Persist
                    # the newest baseline now so it is not falsely rejected once
                    # the point ages beyond the mutable window.
                    connection.execute("""UPDATE ppi_intraday_points
                      SET price=?,volume=?,last_verified_at=?
                      WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=? AND event_at=?""",
                      (*values, received_at, *identity, event_at))
                    refreshed += 1
                else:
                    if decision["age_seconds"] > 120:
                        stable += 1
                    connection.execute("""UPDATE ppi_intraday_points SET last_verified_at=?
                      WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=? AND event_at=?""",
                      (received_at, *identity, event_at))
                continue
            connection.execute("""INSERT INTO ppi_intraday_points VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
              (*identity, event_at, *values, received_at, received_at, "PPI_MARKETDATA_INTRADAY"))
            inserted += 1
        # A re-probe's backfill supplies no post-recovery sample. Counting that
        # response would spend one of the fresh confirmation observations.
        observations = (previous or {}).get("observations", 0) + int(bool(points) or not warmup_after)
        prior_stable = (previous or {}).get("stable_overlap", 0)
        prior_changed = (previous or {}).get("changed_closed_points", 0)
        confirmed_now = (observations >= 2 and stable >= 5 and inserted >= 1
                         and changed == 0 and prior_changed == 0)
        if closed_volume_revised and not volume_reason:
            volume_reason = "PPI_CLOSED_VOLUME_REVISED"
        confirmed_state = CONFIRMED_PRICE_EVENTS if volume_reason else CONFIRMED_INTERVAL_VOLUME
        state = ("REJECTED_MUTABLE_CLOSED_POINTS" if changed or prior_changed
                 else "EMPTY_INTRADAY_PAYLOAD" if not payload_present
                 else confirmed_state if confirmed_now or (
                    (previous or {}).get("state") in CONFIRMED_INTRADAY_PRICE_STATES)
                 else "PENDING_LIVE_CONFIRMATION")
        volume_contract_state = volume_reason if payload_present and volume_reason else state
        if warmup_after:
            # Recovery is a distinct durable state until the *whole* native
            # warmup is satisfied. Even replacing metadata with valid legacy
            # text cannot borrow pre-epoch history before all 15 source samples.
            # Empty and rejected native transitions retain that authority too;
            # closed-minute rejection remains stronger than an ordinary warmup.
            if state == "REJECTED_MUTABLE_CLOSED_POINTS":
                state = INTRADAY_CAPABILITY_REJECTED_STATE
            elif state not in CONFIRMED_INTRADAY_PRICE_STATES:
                state = INTRADAY_CAPABILITY_WARMUP_STATE
            else:
                post_epoch_samples = connection.execute("""SELECT COUNT(*) FROM (
                SELECT 1 FROM ppi_intraday_points
                WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
                  AND rc6_instant_us(event_at)>rc6_instant_us(?) LIMIT 15)""",
                    (*identity, warmup_after)).fetchone()[0]
                if post_epoch_samples < 15:
                    state = INTRADAY_CAPABILITY_WARMUP_STATE
        last_source = points[-1][0] if points else None
        detail = (f"observaciones={observations}; solapamiento_estable={stable}; "
                  f"cerrados_modificados={changed}; nuevos={inserted}; "
                   f"mutables_refrescados={refreshed}; descensos_volumen={down_steps}; "
                   f"forense_muestras={sampled}; forense_cupo_agotado={capped}")
        if capability or volume_evidence or volume_reason:
            detail = json.dumps({"schema": INTRADAY_CAPABILITY_SCHEMA if capability else "rc6.intraday-source-contract.v1",
                **({"capability": capability} if capability else {}),
                "volume_contract": volume_evidence, "volume_contract_state": volume_contract_state,
                "contract_detail": detail},
                sort_keys=True, separators=(",", ":"), allow_nan=False)
        connection.execute("""INSERT OR REPLACE INTO ppi_intraday_contract_state
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (*identity, state, observations, max(prior_stable, stable), prior_changed + changed,
           inserted, last_source, received_at, detail))
    return {"state": state, "inserted": inserted, "stable": stable,
            "changed": changed, "refreshed": refreshed, "down_steps": down_steps,
            "revision_forensics_sampled": sampled, "revision_forensics_capped": capped}


SCALPING_PAPER_CAPABILITIES = frozenset({
    "READY_PAPER_SPOT", "READY_PAPER", "READY_PAPER_SHADOW",
    "READY_SHADOW", "READY_SHADOW_COMPLEMENTED", "READY_SHADOW_PARTIAL",
})


def _volume_diagnostics(record, volumes, at):
    evidence = None
    try:
        evidence = volume_contract(record, at)
        quantity_activity(volumes, evidence)
    except ValueError as exc:
        return evidence, str(exc)
    return evidence, ""


def _intraday_freshness_reason(contract, *, at, latest_event_at):
    """Fail closed unless the current source and indicator tail agree and age safely."""
    capability = _capability_detail(contract)
    if capability and capability.get("warmup_reset_required"):
        return contract.get("state") or "INTRADAY_CAPABILITY_REPROBE_REQUIRED"
    if contract.get("state") not in CONFIRMED_INTRADAY_PRICE_STATES:
        return contract.get("state") or "PENDING_LIVE_CONFIRMATION"
    source_at = contract.get("last_source_at")
    checked_at = contract.get("checked_at")
    if not source_at or not checked_at or not latest_event_at:
        return "NO_CURRENT_INTRADAY_SOURCE"
    try:
        now = aware_datetime(at)
        source = aware_datetime(source_at)
        checked = aware_datetime(checked_at)
        latest = aware_datetime(latest_event_at)
    except (ValueError, TypeError):
        return "INVALID_INTRADAY_TIMESTAMP"
    ages = [(now - value).total_seconds() for value in (source, checked, latest)]
    if any(age < 0 for age in ages) or source > checked:
        return "INTRADAY_TIMESTAMP_IN_FUTURE"
    if any(age > INTRADAY_SOURCE_MAX_AGE_SECONDS for age in ages):
        return "STALE_INTRADAY_SOURCE"
    if source != latest:
        return "INTRADAY_SOURCE_MISMATCH"
    return ""


def scalping_intraday_reason(connection, identity, at, *, quote=None, iol_window_end=None, iol_window_receipt=None):
    """Revalidate the same price source on the broker's write transaction."""
    if quote is not None and quote.metadata_source == "IOL_REST":
        if iol_window_receipt is not None:
            window = iol_intraday.read_frozen_stream_window(connection, iol_window_receipt, identity, at, quote)
        else:
            window = iol_intraday.read_windows(connection, at, identities=(identity,)).get(identity)
        points, contract = iol_intraday.inputs(window)
        latest = points[-1]["event_at"] if points else None
        return (_intraday_freshness_reason(contract, at=at, latest_event_at=latest)
                or event_window_contract(points, at)["reason_code"]
                or ("IOL_SCALPING_CURRENT_MISMATCH" if not iol_intraday.quote_matches(quote, window) else "")
                or ("IOL_SCALPING_WINDOW_CHANGED" if latest != iol_window_end else ""))
    return _intraday_freshness_reason(_read_intraday_state(connection, identity) or {},
        at=at, latest_event_at=_latest_intraday_event_at(connection, identity))


def _book_time_error(quote, at):
    reason = quote.time_error(at)
    if reason in {"BOOK_STALE", "BOOK_TIME_FUTURE"}:
        return "STALE_BOOK"
    if reason == "RECEIPT_STALE_OR_FUTURE" and utc_microseconds(quote.observed_at) <= utc_microseconds(at):
        return "STALE_BOOK"
    if reason in {"BOOK_TIME_MISSING", "INVALID_OR_NAIVE_TIMESTAMP"}:
        return "INVALID_BOOK_TIMESTAMP"
    if reason:
        return reason
    try:
        if quote.trade_at and utc_microseconds(quote.trade_at) > utc_microseconds(quote.observed_at):
            return "TRADE_TIME_FUTURE"
    except (ValueError, TypeError):
        return "INVALID_BOOK_TIMESTAMP"
    return ""


def scalping_book_spread(quote, at):
    """Validate the current executable book and return its spread fraction."""
    reason = _book_time_error(quote, at) or quote.opening_block_reason
    if reason:
        raise ValueError(reason)
    currency, market = quote.monetary_identity()
    if quote.contract and quote.contract.key != (quote.symbol, family_name(quote.asset_class),
                                                market, currency, quote.settlement):
        raise ValueError("SCALPING_BOOK_CONTRACT_IDENTITY_MISMATCH")
    if quote.bid <= 0 or quote.ask <= 0:
        raise ValueError("INVALID_SCALPING_BOOK")
    if quote.ask < quote.bid:
        raise ValueError("CROSSED_BOOK")
    if quote.bid_size <= 0 or quote.ask_size <= 0:
        raise ValueError("SCALPING_BOOK_DEPTH_UNAVAILABLE")
    spread = quote.ask / quote.bid - 1
    max_spread = _decimal(os.getenv("PAPER_SCALPING_MAX_SPREAD", "0.005"), nonnegative=True)
    if spread > max_spread:
        raise ValueError("SPREAD_TOO_WIDE")
    return spread


def _contract_digest(quote):
    from rc6_dynamic_universe.common import digest
    return digest(asdict(quote.contract)) if quote.contract else None


def sized_etf_range(connection, quote, policy, entry_notional, *, features, at):
    """Apply the frozen scalping range at the executable ETF notional."""
    from rc6_performance.common import identity
    key = features.get("signal_snapshot_key")
    frozen = connection.execute("SELECT payload_sha256,payload_json FROM decision_evidence_snapshots "
                                "WHERE decision_key=?", (key,)).fetchone()
    if (not frozen or frozen[0] != features.get("signal_snapshot_sha256")
            or hashlib.sha256(frozen[1].encode()).hexdigest() != frozen[0]):
        raise ValueError("SCALPING_ETF_RANGE_EVIDENCE_MISSING")
    snapshot = json.loads(frozen[1])
    screen = snapshot["inputs_used"]["economics"]
    age = (aware_datetime(at) - aware_datetime(snapshot["signal_at"])).total_seconds()
    if (snapshot["decision_key"] != key or snapshot["decision"]["action"] != "BUY_CANDIDATE"
            or not 0 <= age <= INTRADAY_SOURCE_MAX_AGE_SECONDS
            or identity(snapshot["quote_used"]) != identity(vars(quote))
            or screen.get("quantity_pending") is not True
            or screen["cost_contract"] != policy.diagnostic()):
        raise ValueError("SCALPING_ETF_RANGE_EVIDENCE_MISMATCH")
    observed_range = _decimal(screen["observed_event_window_range_fraction"], nonnegative=True)
    net_margin = _decimal(screen["minimum_net_margin_fraction"], nonnegative=True)
    fees = (policy.leg_cost(entry_notional, decision_at=at)
            + policy.leg_cost(entry_notional * (1 + observed_range), decision_at=at))
    roundtrip = fees / entry_notional + scalping_book_spread(quote, at) + Decimal("0.0004")
    required = roundtrip + net_margin
    return {**screen, "passed": observed_range > required, "quantity_pending": False,
            "modeled_roundtrip_fraction": str(roundtrip), "required_move_fraction": str(required),
            "entry_notional": str(entry_notional)}


def intraday_cost_comparison(quote, costs, *, at, spread, observed_range, net_margin):
    """Compare both PAPER fees at the same visible lot and decision cut."""
    from bq_exit_policy import PaperSessionPolicy

    comparison = {"state": "UNAVAILABLE", "entry_authority": False, "observed_at": _stamp(at)}
    contract = quote.contract
    policy = PaperSessionPolicy()
    if contract is None or costs.family not in SCALPING_STRATEGY_FAMILIES:
        return {**comparison, "reason": "SCALPING_EXACT_LOT_UNAVAILABLE"}
    reason = costs.binding_error(at) or policy.admission_error(quote, at)
    if reason:
        return {**comparison, "reason": reason}
    if (os.getenv("PAPER_EOD_POLICY", "FORCE_CLOSE").upper() != "FORCE_CLOSE"
            or os.getenv("PAPER_INTRADAY_FEE_REBATE", "true").strip().lower() not in {"1", "true", "yes", "si", "sí"}
            or costs.rebate_policy != "COMMISSION_ON_SMALLER_INTRADAY_LEG"):
        return {**comparison, "reason": "SCALPING_INTRADAY_REBATE_POLICY_UNAVAILABLE"}
    quantity = contract.minimum_quantity or contract.quantity_step
    if min(quote.bid_size, quote.ask_size) < quantity:
        return {**comparison, "reason": "SCALPING_VISIBLE_DEPTH_BELOW_CONTRACT_LOT"}

    buy = quote.ask * quantity * contract.cash_multiplier
    sell = quote.bid * quantity * contract.cash_multiplier
    buy_fee = costs.leg_cost(buy, decision_at=at)
    full_fees = buy_fee + costs.leg_cost(sell, decision_at=at)
    sale_fee, rebate = costs.sale_cost(buy_notional=buy, sell_notional=sell, buy_quantity=quantity,
                                      sell_quantity=quantity, bought_at=at, decision_at=at, intraday_eligible=True)
    intraday_fees = buy_fee + sale_fee
    slippage = Decimal("0.0004")
    full_required = full_fees / buy + spread + slippage + net_margin
    intraday_required = intraday_fees / buy + spread + slippage + net_margin
    _, close_at = policy.bounds(at, quote)
    return {**comparison, "state": "SHADOW_COMPARISON", "scope": "SAME_VISIBLE_LOT_AT_CURRENT_BOOK",
            "policy_version": costs.policy_version, "source": costs.source,
            "currency": contract.currency, "quantity": str(quantity),
            "buy_notional": str(buy), "sell_notional": str(sell),
            "full_fees": str(full_fees), "intraday_fees": str(intraday_fees), "modeled_rebate": str(rebate),
            "full_required_move_fraction": str(full_required),
            "intraday_required_move_fraction": str(intraday_required),
            "observed_range_fraction": str(observed_range), "slippage_fraction": str(slippage),
            "net_margin_fraction": str(net_margin),
            "full_range_above_cost": observed_range > full_required,
            "intraday_range_above_cost": observed_range > intraday_required,
            "force_close_from": _stamp(close_at - timedelta(minutes=policy.exit_minutes))}


def _iol_input_clock_error(snapshot, at, points=()):
    """Guard every native decision input, including samples of rejected signals."""
    try:
        cutoff = utc_microseconds(at)
        if snapshot is not None:
            received = utc_microseconds(snapshot["observed_at"])
            if received > cutoff:
                return "IOL_RECEIPT_OUTSIDE_DECISION_CUT"
            if any(utc_microseconds(snapshot[name]) > received for name in ("book_at", "trade_at")
                   if snapshot[name] is not None):
                return "IOL_QUOTE_CLOCK_INCONSISTENT"
        for point in points:
            if not (utc_microseconds(point["event_at"]) <= utc_microseconds(point["first_received_at"])
                    <= utc_microseconds(point["last_verified_at"]) <= cutoff):
                return "IOL_WINDOW_CLOCK_INCONSISTENT"
    except (KeyError, ValueError, TypeError, OverflowError):
        return "IOL_INPUT_CLOCK_INVALID"
    return ""


def _confirmation_cursor(snapshot, error):
    # An otherwise valid receipt after the cutoff can confirm a later cycle
    # without a new id. An internally inconsistent receipt must be replaced.
    if snapshot is None or error == "IOL_RECEIPT_OUTSIDE_DECISION_CUT":
        return 0
    return snapshot["id"]


def _defer_iol_confirmation(window, reason, *, seen=0):
    # Only the cycle records this wait. There was no candidate to commit.
    if window is not None:
        window["confirmation_pending"] = {"reason": reason}
        window["confirmation_after_id"] = seen
    return "IOL_SCALPING_REST_CONFIRMATION_PENDING"


def _native_etf_reference_eligible(record, at):
    """Requalify only the existing exact local model, not arbitrary ETF metadata."""
    from bu_instrument_catalog import _iol_local_etf_reference, quote_terms
    from rc6_etf_native_paper_model import exact_variant
    key = _identity(record)
    if key[1] != "ETFS" or not exact_variant(key) or record != _iol_local_etf_reference(key):
        return False
    terms = quote_terms(record, now=at, iol_live_settlement=True)
    return not terms["opening_block_reason"] and terms["contract"].key == key


def evaluate_candidate(store, record, *, at, iol_windows=None):
    identity = _identity(record)
    reason = ""
    action = "HOLD"
    score = Decimal("0")
    economics = {"binding": True, "execution_enabled": False, "passed": False}
    from rc6_quote_snapshot_read_contract import latest_quote_row, quote_from_snapshot
    iol = iol_windows is not None
    window = iol_windows.get(identity) if iol else None
    with store.connect() as connection:
        if iol:
            points, contract = iol_intraday.inputs(window)
        else:
            contract = _read_intraday_state(connection, identity) or {}
            warmup_after = (_capability_detail(contract) or {}).get("warmup_after")
            register_exact_time(connection)
            points = connection.execute("""SELECT event_at,price,volume,first_received_at,last_verified_at,source FROM ppi_intraday_points
          WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
            AND rc6_instant_us(event_at)>=rc6_instant_us(?) AND rc6_instant_us(event_at)<=rc6_instant_us(?)
            AND rc6_instant_us(first_received_at)<=rc6_instant_us(?)
            AND rc6_instant_us(last_verified_at)<=rc6_instant_us(?)
            AND (? IS NULL OR rc6_instant_us(event_at)>rc6_instant_us(?))
          ORDER BY event_at DESC LIMIT 30""",
              (*identity, _stamp(aware_datetime(at)-timedelta(minutes=45)), _stamp(at), _stamp(at), _stamp(at),
               warmup_after, warmup_after)).fetchall()
            points = list(reversed(points))
        quote = latest_quote_row(connection, _quote_identity(record))
    # The scanner can publish between selection and this second read. Never
    # backdate that pair into the decision or recover an older superseded book.
    if iol and (error := _iol_input_clock_error(quote, at, points)):
        return _defer_iol_confirmation(window, error, seen=_confirmation_cursor(quote, error))
    temporal = event_window_contract(points, at)
    economics["temporal_contract"] = temporal
    freshness_reason = _intraday_freshness_reason(
        contract, at=at, latest_event_at=points[-1]["event_at"] if points else None)
    # The independent worker checks this session before reading PPI. Recheck
    # at the signal boundary as well: a direct replay/caller must never turn
    # valid-looking after-hours or holiday events into BUY_CANDIDATE evidence.
    # This is the conservative BYMA PAPER window, not COM19031's wider T+1
    # source-observation clock nor its separate PPT/SENEBI intraday segment.
    operator_hold = paper_entry_hold_reason(record["instrument_type"])
    if operator_hold:
        reason = operator_hold
    elif not _market_open(at):
        reason = "OUTSIDE_SCALPING_PAPER_SESSION"
    elif (record.get("capability") not in SCALPING_PAPER_CAPABILITIES
          and not (iol and _native_etf_reference_eligible(record, at))):
        reason = record.get("capability") or "CONTRACT_NOT_SIMULATABLE"
    elif freshness_reason:
        reason = freshness_reason
    elif temporal["reason_code"]:
        reason = temporal["reason_code"]
    elif not quote:
        if iol and window:
            return _defer_iol_confirmation(window, "NO_CURRENT_BOOK")
        reason = "NO_CURRENT_BOOK"
    else:
        try:
            executable_quote = quote_from_snapshot(quote)
            if iol:
                from am_us_equity_calendar_rc6 import cedear_opening_gate
                allowed, calendar_reason = cedear_opening_gate(record["instrument_type"], aware_datetime(at))
                if not allowed:
                    raise ValueError(calendar_reason)
                if not iol_intraday.quote_matches(executable_quote, window):
                    reason = ("IOL_SCALPING_CURRENT_MISMATCH" if executable_quote.trade_at
                              else "IOL_SCALPING_REST_TRADE_MISSING")
                    return _defer_iol_confirmation(window, reason, seen=quote["id"])
            spread = scalping_book_spread(executable_quote, at)
            prices = [_decimal(row["price"], positive=True) for row in points]
            if iol:
                volume_evidence, volume_reason = contract["volume"], ""
            else:
                volume_evidence, volume_reason = _volume_diagnostics(record, [row["volume"] for row in points], at)
            economics["volume_contract"] = volume_evidence
            if volume_reason:
                economics["volume_diagnostic"] = volume_reason
            short = sum(prices[-3:]) / 3
            long = sum(prices[-15:]) / 15
            momentum = short / long - 1
            observed_range = max(prices[-15:]) / min(prices[-15:]) - 1
            from rc6_performance.costs import ledger_leg_rate, paper_quote_cost_contract
            costs = paper_quote_cost_contract(executable_quote, at)
            exact_etf = costs.family == "ETFS"
            net_margin = Decimal(os.getenv("PAPER_SCALPING_MIN_NET_MARGIN", "0.005"))
            modeled_roundtrip = spread + Decimal("0.0004")
            if exact_etf or iol:
                economics["cost_contract"] = costs.diagnostic()
                if cost_error := costs.binding_error(at):
                    raise ValueError(cost_error)
            if iol:
                # A failed diagnostic may never turn an admissible baseline decision into a HOLD.
                try:
                    economics["intraday_cost_comparison"] = intraday_cost_comparison(
                        executable_quote, costs, at=at, spread=spread, observed_range=observed_range,
                        net_margin=net_margin)
                except (ValueError, TypeError, ArithmeticError):
                    economics["intraday_cost_comparison"] = {"state": "UNAVAILABLE", "entry_authority": False,
                                                             "reason": "SCALPING_DIAGNOSTIC_INPUT_INVALID"}
            if exact_etf:
                economics.update(quantity_pending=True, minimum_net_margin_fraction=str(net_margin))
            else:
                one_leg = (costs.linear_leg_rate(decision_at=at) if iol else
                           ledger_leg_rate(family_name(record["instrument_type"]), currency=record["currency"]))
                modeled_roundtrip = one_leg * 2 + spread + Decimal("0.0004")
                economics["modeled_roundtrip_fraction"] = str(modeled_roundtrip)
            required_move = modeled_roundtrip + net_margin
            score = max(Decimal(0), min(Decimal(1), Decimal("0.5") + momentum*40 - spread*10))
            economics.update({
                "required_move_before_fees_fraction" if exact_etf else "required_move_fraction": str(required_move),
                "observed_event_window_range_fraction": str(observed_range),
                "observed_event_span_seconds": temporal["observed_span_seconds"],
                "spread_fraction": str(spread), "momentum": str(momentum),
            })
            if observed_range <= required_move:
                reason = "ECONOMICS_BINDING_RANGE_BELOW_COST"
            elif score < Decimal(os.getenv("PAPER_SCALPING_SCORE_THRESHOLD", "0.68")):
                reason = "SCALPING_SCORE_BELOW_THRESHOLD"
            else:
                action = "BUY_CANDIDATE"
                reason = "SCALPING_ETF_RANGE_PENDING_SIZE" if exact_etf else "VALIDATED_SCALPING_CANDIDATE"
                economics["passed"] = None if exact_etf else True
        except (ValueError, TypeError, InvalidOperation) as exc:
            reason = str(exc) or type(exc).__name__
    if iol and window:
        economics["minute_shadow"] = closed_minutes(
            window, at, comparison=economics.get("intraday_cost_comparison"))
    evaluated = _stamp(at)
    with store.connect() as connection:
        register_exact_time(connection)
        if action == "BUY_CANDIDATE" and window and window.get("proof"):
            economics["iol_window_receipt"] = iol_intraday.freeze_stream_window(connection, window, evaluated)
        connection.execute("""INSERT OR IGNORE INTO scalping_candidates
          VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (evaluated,*identity,action,str(score),str(points[-1]["price"]) if points else None,
           str(points[-1]["volume"]) if points else None,len(points),reason,
           json.dumps(economics,sort_keys=True)))
        quote_evidence = dict(quote) if quote else {
            "symbol": record["ticker"], "asset_class": record["instrument_type"],
            "market": record["market"], "currency": record["currency"],
            "settlement": record["settlement"], "observed_at": evaluated,
            "metadata_source": "NO_CURRENT_BOOK; IDENTITY_ONLY"}
        if action == "BUY_CANDIDATE":
            quote_evidence["market_snapshot_id"] = quote["id"]
            quote_evidence["financial_contract_sha256"] = _contract_digest(executable_quote)
        _record_native_entry_snapshot(connection, record, points, quote_evidence, contract,
            action=action, score=score, reason=reason, economics=economics, evaluated=evaluated)
    return action


def _record_native_entry_snapshot(connection, record, points, quote, contract, *,
                                  action, score, reason, economics, evaluated):
    """Same native writer/input vector; telemetry has no execution callback."""
    from rc6_dynamic_universe.common import digest
    from rc6_native_entry_evidence import native_entry_snapshot, NATIVE_INPUT_SCHEMA
    key = "scalping-native:" + digest(_identity(record)) + ":" + evaluated + ":" + str(quote.get("book_at"))
    config = {"version": "SCALPING_HF3_NATIVE_V2", "samples": 15, "window_minutes": 45,
        "min_net_margin": os.getenv("PAPER_SCALPING_MIN_NET_MARGIN", "0.005"),
        "max_spread": os.getenv("PAPER_SCALPING_MAX_SPREAD", "0.005"),
        "score_threshold": os.getenv("PAPER_SCALPING_SCORE_THRESHOLD", "0.68"),
        "source_max_age_seconds": INTRADAY_SOURCE_MAX_AGE_SECONDS}
    inputs = {"schema": NATIVE_INPUT_SCHEMA,
        "price_samples": [{"price": str(p["price"]), "source_at": p["event_at"],
            "received_at": p["last_verified_at"], "first_received_at": p["first_received_at"],
            "source": p["source"]} for p in points],
        "momentum": economics.get("momentum"), "spread_fraction": economics.get("spread_fraction"),
        "samples": len(points), "rvol": None,
        "temporal_contract": economics.get("temporal_contract"),
        "raw_volume_samples": [str(p["volume"]) for p in points],
        "volume_contract": economics.get("volume_contract"),
        "activity": {"intraday_price_state": contract.get("state", "NO_VERIFICADO"),
            "interval_volume_contract": economics.get("volume_diagnostic")
                or (CONFIRMED_INTERVAL_VOLUME if contract.get("state") == CONFIRMED_INTERVAL_VOLUME
                    and economics.get("volume_contract") else "NO_VERIFICADO"),
            "volume_unit": (economics.get("volume_contract") or {}).get("unit", "NO_VERIFICADO"),
            "volume_contract": economics.get("volume_contract"), "rvol_status": "NO_VERIFICADO"}}
    if points and points[-1]["source"] == iol_intraday.SOURCE:
        inputs["iol_interval_receipts"] = [[p["interval_start"], p["start_receipt"], p["end_receipt"]]
                                          for p in points]
    exact_quote = {name: quote.get(name) for name in ("symbol", "asset_class", "settlement", "currency", "market",
        "bid", "ask", "bid_size", "ask_size", "last", "book_at", "trade_at", "observed_at",
        "market_snapshot_id", "financial_contract_sha256")}
    exact_quote["metadata_source"] = quote.get("metadata_source") or quote.get("source")
    from bq_exit_policy import PaperSessionPolicy
    policy = PaperSessionPolicy()
    if policy.supports(exact_quote) and policy.close_at_eod:
        _, close_at = policy.bounds(evaluated, exact_quote)
        inputs["eod_at"] = _stamp(close_at - timedelta(minutes=policy.exit_minutes))
        inputs["eod_policy"] = {"source": "bq_exit_policy.PaperSessionPolicy",
            "exit_minutes": policy.exit_minutes, "close_at_eod": policy.close_at_eod}
    else:
        inputs["eod_at"] = None
        inputs["eod_reason"] = "NATIVE_EOD_HORIZON_UNAVAILABLE"
    snapshot = native_entry_snapshot(decision_key=key, quote=exact_quote, action=action,
        score=str(score), reason=reason, strategy_id="SCALPING_BASELINE", strategy_version=config["version"],
        signal_at=evaluated, decision_at=evaluated, configuration_fingerprint=digest(config),
        entry_signal_inputs=inputs, economics=economics, git_sha=os.getenv("POROTA_BUILD_SHA"))
    from rc6_deferred_profile_capture_contract import defer_at_decision
    defer_at_decision(snapshot, scalping_config=config)
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    connection.execute("""INSERT OR IGNORE INTO decision_evidence_snapshots
        (decision_key,captured_at,schema_version,payload_sha256,payload_json) VALUES(?,?,?,?,?)""",
        (key, snapshot["captured_at"], "rc6.decision-inputs.v1", hashlib.sha256(encoded.encode()).hexdigest(), encoded))


def promote_paper_candidate(store, record, *, at):
    """Convertir un candidato validado en fill exclusivamente simulado.

    Comparte caja, límite global, supervisor, daily-risk y ledger con el motor
    principal. No importa ni invoca ningún cliente de órdenes PPI.
    """
    mode = os.getenv("PAPER_SCALPING_MODE", "ACTIVE_OBSERVE").upper()
    if mode != "ACTIVE_PAPER":
        return "OBSERVE_ONLY"
    operator_hold = paper_entry_hold_reason(record["instrument_type"])
    if operator_hold:
        return operator_hold
    # A stale candidate may have been evaluated while the market was open.
    # Fail before recording a BUY decision or constructing any broker if a
    # weekend/holiday/after-close caller tries to promote that evidence.
    if not _market_open(at):
        return "OUTSIDE_SCALPING_PAPER_SESSION"
    from rc6_quote_snapshot_read_contract import latest_quote_row, quote_from_snapshot
    identity = _identity(record)
    with store.connect() as connection:
        register_exact_time(connection)
        scalp_open = 0
        for row in connection.execute("SELECT features_json FROM paper_positions WHERE status='OPEN'"):
            try:
                scalp_open += int(json.loads(row[0] or "{}").get("execution_style") == "SCALPING_PAPER")
            except (ValueError, TypeError):
                continue
        if scalp_open >= int(os.getenv("PAPER_SCALPING_MAX_OPEN_POSITIONS", "1")):
            return "SCALPING_POSITION_LIMIT"
        quote_row = latest_quote_row(connection, _quote_identity(record))
        candidate = connection.execute("""SELECT * FROM scalping_candidates
          WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
          ORDER BY id DESC LIMIT 1""", identity).fetchone()
        iol = quote_row is not None and quote_row["metadata_source"] == "IOL_REST"
        economics = json.loads(candidate["economics_json"] or "{}") if candidate is not None else {}
        stream_receipt = economics.get("iol_window_receipt")
        if iol:
            if stream_receipt is not None:
                try:
                    q = quote_from_snapshot(quote_row)
                except (ValueError, TypeError):
                    return "SCALPING_BOOK_CONTRACT_INVALID"
                window = iol_intraday.read_frozen_stream_window(connection, stream_receipt, identity, at, q)
            else:
                window = iol_intraday.read_windows(connection, at, identities=(identity,)).get(identity)
            points, contract = iol_intraday.inputs(window)
            latest_event_at = points[-1]["event_at"] if points else None
        else:
            contract = _read_intraday_state(connection, identity) or {}
            latest_event_at = _latest_intraday_event_at(connection, identity)
    freshness_reason = _intraday_freshness_reason(contract, at=at, latest_event_at=latest_event_at)
    if freshness_reason:
        return freshness_reason
    if not quote_row or not candidate or candidate["action"] != "BUY_CANDIDATE":
        return "CANDIDATE_NOT_AVAILABLE"
    # An entry can be delayed after evaluation. Recheck both inputs before
    # loading the broker; a fresh book alone cannot revive a stale signal.
    try:
        candidate_at = aware_datetime(candidate["evaluated_at"])
        capability = _capability_detail(contract)
        if capability and capability.get("warmup_after"):
            if candidate_at <= aware_datetime(capability["warmup_after"]):
                return "SCALPING_CANDIDATE_BEFORE_CAPABILITY_RECOVERY"
        candidate_age = (aware_datetime(at)-candidate_at).total_seconds()
    except (ValueError, TypeError):
        return "INVALID_SCALPING_CANDIDATE_TIMESTAMP"
    if not 0 <= candidate_age <= INTRADAY_SOURCE_MAX_AGE_SECONDS:
        return "STALE_SCALPING_CANDIDATE"
    try:
        q = quote_from_snapshot(quote_row)
    except (ValueError, TypeError):
        return "SCALPING_BOOK_CONTRACT_INVALID"
    try:
        spread = scalping_book_spread(q, at)
    except (ValueError, TypeError, InvalidOperation) as exc:
        return str(exc)
    from rc6_dynamic_universe.common import digest
    prefix = "scalping-native:" + digest(_identity(record)) + ":" + str(candidate["evaluated_at"])
    # Native keys use the BINARY primary key. ':' and ';' are consecutive, so
    # this half-open range selects every book suffix for this exact decision.
    # A second match already proves ambiguity. Avoid a ledger scan at admission.
    with store.connect() as connection:
        frozen_rows = connection.execute("""SELECT decision_key,payload_sha256,payload_json
            FROM decision_evidence_snapshots WHERE decision_key>=? AND decision_key<? LIMIT 2""",
            (prefix + ":", prefix + ";")).fetchall()
    if len(frozen_rows) != 1:
        return "SCALPING_NATIVE_EVIDENCE_UNAVAILABLE"
    frozen = dict(frozen_rows[0])
    if hashlib.sha256(frozen["payload_json"].encode()).hexdigest() != frozen["payload_sha256"]:
        return "SCALPING_NATIVE_EVIDENCE_HASH_INVALID"
    try:
        native = json.loads(frozen["payload_json"])
        signal_quote = native["quote_used"]
        signal_inputs = native["inputs_used"]["entry_signal_inputs"]
        if (not isinstance(signal_quote, dict) or not isinstance(signal_inputs, dict)
                or native["decision_key"] != frozen["decision_key"]
                or native["decision"]["action"] != "BUY_CANDIDATE"
                or native["decision"]["score"] != candidate["score"]):
            return "SCALPING_NATIVE_EVIDENCE_MISMATCH"
    except (KeyError, TypeError, ValueError):
        return "SCALPING_NATIVE_EVIDENCE_MISMATCH"
    if any(signal_quote.get(name) != value for name, value in _quote_identity(record).items()):
        return "SCALPING_NATIVE_EVIDENCE_IDENTITY_MISMATCH"
    if (native.get("signal_at") != candidate["evaluated_at"]
            or native.get("decision_at") != candidate["evaluated_at"]
            or frozen["decision_key"] != prefix + ":" + str(signal_quote.get("book_at"))):
        return "SCALPING_NATIVE_EVIDENCE_CLOCK_INVALID"
    if _book_time_error(replace(q, observed_at=signal_quote.get("observed_at"),
                                book_at=signal_quote.get("book_at"), trade_at=signal_quote.get("trade_at")),
                        candidate_at):
        return "SCALPING_NATIVE_EVIDENCE_CLOCK_INVALID"
    contract_sha = _contract_digest(q)
    if signal_quote.get("financial_contract_sha256") != contract_sha:
        return "SCALPING_BOOK_CONTRACT_CHANGED"
    if iol:
        from am_us_equity_calendar_rc6 import cedear_opening_gate
        allowed, calendar_reason = cedear_opening_gate(record["instrument_type"], aware_datetime(at))
        if not allowed:
            return calendar_reason
        if (not iol_intraday.quote_matches(q, window)
                or signal_inputs.get("iol_interval_receipts", [])[-1:] !=
                [[points[-1]["interval_start"], points[-1]["start_receipt"], points[-1]["end_receipt"]]]):
            return "IOL_SCALPING_WINDOW_CHANGED"
    if iol:
        from rc6_performance.costs import paper_quote_cost_contract

        try:
            frozen_economics = native["inputs_used"]["economics"]
            frozen_costs = frozen_economics["cost_contract"]
            if (frozen_costs != economics.get("cost_contract")
                    or frozen_costs != paper_quote_cost_contract(q, at).diagnostic()
                    or frozen_economics.get("iol_window_receipt") != stream_receipt):
                return "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION"
        except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError):
            return "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION"
    # Range screening is retrospective; the shared broker recomputes actual
    # net reward/risk for its Stop/TP and complete PAPER cost contract.
    economics.update(binding=True, execution_enabled=False, model="SCALPING_EVENT_RANGE_SCREEN_V1")
    features = {
        "execution_style": "SCALPING_PAPER",
        "scalping_max_hold_minutes": int(os.getenv("PAPER_SCALPING_MAX_HOLD_MINUTES", "30")),
        "intraday_points": candidate["points"], "intraday_score": candidate["score"],
        "candidate_reason": candidate["reason"], "economics": economics,
        "scalping_range_screen": dict(economics),
        "signal_snapshot_key": frozen["decision_key"], "signal_snapshot_sha256": frozen["payload_sha256"],
        "scalping_book_snapshot_id": quote_row["id"], "scalping_book_contract_sha256": contract_sha,
        "scalping_book_spread_fraction": str(spread),
        "entry_signal_inputs": signal_inputs,
    }
    key = "SCALPING:" + ":".join(_identity(record)) + ":" + str(candidate["evaluated_at"])
    features["native_decision_key"] = key
    if iol:
        features["iol_scalping_window_end"] = latest_event_at
        if stream_receipt is not None:
            features["iol_scalping_window_receipt"] = stream_receipt
    if not store.record_decision(key, q, "BUY", Decimal(candidate["score"]),
                                 "Candidato scalping validado", features):
        return "DUPLICATE_DECISION"
    from bv_paper_runtime import broker_from_environment
    from rc6_paper_admission_gate import paper_admission_guard
    broker = broker_from_environment(
        store, risk_pct=os.getenv("PAPER_SCALPING_RISK_PER_TRADE", "0.001"),
        stop_loss_pct=os.getenv("PAPER_SCALPING_STOP_LOSS_PCT", "0.008"),
        target_gain_pct=os.getenv("PAPER_SCALPING_TARGET_GAIN_PCT", "0.02"),
        admission_guard=paper_admission_guard)
    opened, reason, paper_id = broker.admit_paper_candidate(q, Decimal(candidate["score"]), features)
    store.record_gates(q, key, "APPROVE", "NOT_USED",
                       "APPROVE" if opened else "BLOCKED",
                       "OPENED_SIMULATED" if opened else "BLOCKED", reason,
                       paper_id=paper_id, detail=features)
    if opened:
        store.event("SCALPING_PAPER_FILLED_BUY", f"{q.symbol}: fill simulado", paper_id)
        return "OPENED_SIMULATED"
    return "BLOCKED:" + reason


def _heartbeat(store, *, at, state, cursor, selected=0, successful=0, failed=0,
               inserted=0, confirmed=0, candidates=0, detail="", iol_cycle=None, pending_cycles=None):
    # A health write must not kill the independent scanner during a transient
    # SQLite writer lock. Its durable heartbeat will become stale and the
    # runtime audit will still fail closed if contention persists.
    # Only cycle receipts are retried. Never replay a decision or backdate a
    # recovered worker heartbeat. A process crash can still lose queued rows.
    backlog = pending_cycles if pending_cycles is not None else []
    if iol_cycle is not None:
        backlog.append((iol_cycle["attempted_at"], _stamp(at), iol_cycle["evaluated_count"], detail))
    logger = logging.getLogger("intraday_scalping")
    for attempt in range(3):
        try:
            with closing(sqlite3.connect(store.path, timeout=0.4)) as connection:
                with connection:
                    connection.execute("PRAGMA busy_timeout=400")
                    mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
                    if str(mode).lower() != "wal":
                        raise RuntimeError("PAPER_SQLITE_WAL_REQUIRED")
                    register_exact_time(connection)
                    orders = connection.execute(
                        "SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()
                    real_orders = int(orders[0]) if orders else -1
                    connection.execute("""INSERT OR REPLACE INTO intraday_scalping_worker_state
                      VALUES(1,?,?,?,?,?,?,?,?,?,?,?)""",
                      (_stamp(at),state,cursor,selected,successful,failed,inserted,confirmed,
                       candidates,real_orders,detail))
                    if backlog:
                        connection.executemany("""INSERT OR REPLACE INTO intraday_scalping_iol_cycles
                            (attempted_at,completed_at,evaluated_count,detail) VALUES(?,?,?,?)""", backlog)
                        # Keep the whole ART session even on a busy confirmation feed.
                        session_start = aware_datetime(at).astimezone(TZ).replace(
                            hour=0, minute=0, second=0, microsecond=0)
                        connection.execute("""DELETE FROM intraday_scalping_iol_cycles
                            WHERE attempted_at < ? AND attempted_at < (SELECT attempted_at
                            FROM intraday_scalping_iol_cycles ORDER BY attempted_at DESC
                            LIMIT 1 OFFSET 1023)""", (_stamp(session_start),))
            recovered = len(backlog) - int(iol_cycle is not None)
            backlog.clear()
            if recovered or attempt:
                logger.info("SCALPING_HEARTBEAT_RECOVERED at=%s retries=%d recovered_cycles=%d",
                            _stamp(at), attempt, recovered)
            return True
        except sqlite3.OperationalError as exc:
            code = str(getattr(exc, "sqlite_errorname", "") or "").upper()
            if code not in {"SQLITE_BUSY", "SQLITE_LOCKED"} and "locked" not in str(exc).lower():
                raise
            if attempt < 2:
                time.sleep(0.1 * (attempt + 1))
    logger.warning("SCALPING_HEARTBEAT_SQLITE_CONTENTION at=%s state=%s attempts=3 pending_cycles=%d",
                   _stamp(at), state, len(backlog) if pending_cycles is not None else 0)
    return False



def _iol_scalping_priority(rows, *, at, limit):
    from rc6_dynamic_universe.iol_coverage import stream_priorities

    rows = tuple(rows)
    states = stream_priorities(rows, at=at)
    if not states:
        return None
    mature = {tuple(row["identity"]) for row in rows if isinstance(row, dict) and row.get("scalping_span") is True
              and isinstance(row.get("identity"), (list, tuple))
              and all(isinstance(part, str) for part in row["identity"])}
    return tuple(key for key, priority in states.items() if priority == "HOT" or key in mature)[:limit]


def _iol_unseen_first(priority, clocks, evaluated, paper_priority):
    """Keep the verified PAPER priority and move known WS repeats to the tail.

    A local receipt or book can be newer while the underlying trade is the
    same. Only the source clock of the exact variant can identify a repeat.
    The worker still verifies the actual window after dispatch.
    """
    repeated = set()
    for key in priority:
        if key not in evaluated or key in paper_priority:
            continue
        try:
            if aware_datetime(clocks[key]) <= evaluated[key]:
                repeated.add(key)
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    return tuple(sorted(priority, key=repeated.__contains__)) if repeated else priority


def _merge_iol_stream_windows(reader, store, windows, priority, at, *, watch=None):
    from rc6_quote_snapshot_read_contract import latest_quote_row, quote_from_snapshot
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_readonly_unix_transport import SharedFeedUnavailable

    receive = getattr(reader, "scalping_trades", None)
    if not priority or not callable(receive):
        return {}
    with closing(store.connect()) as connection:
        snapshots = {key: latest_quote_row(connection, dict(zip(
            ("symbol", "asset_class", "market", "currency", "settlement"), key))) for key in priority}
    vetoes = {}
    for key in priority:
        try:
            rows, generation = receive(key)
            snapshot = snapshots[key]
            clock_error = _iol_input_clock_error(snapshot, at)
            quote = quote_from_snapshot(snapshot) if snapshot and not clock_error else None
            live = iol_intraday.stream_window(rows, generation, key, at, quote=quote)
        except (IOLRestError, SharedFeedUnavailable, ValueError, TypeError, ArithmeticError):
            live = None
        if live is None:
            continue
        points, _ = iol_intraday.inputs(live)
        temporal = event_window_contract(points, at)
        if not temporal["passed"] and quote and len(rows) > temporal["minimum_samples"]:
            # A still-fresh REST endpoint can predate maturity. Keep watching the
            # later native window until the scanner confirms its actual endpoint.
            native = iol_intraday.stream_window(rows, generation, key, at)
            if native and native["fresh_trade_at"] > live["fresh_trade_at"]:
                native_points, _ = iol_intraday.inputs(native)
                native_contract = event_window_contract(native_points, at)
                if native_contract["passed"]:
                    live, temporal = native, native_contract
        if not temporal["passed"] and key in windows:
            archived, _ = iol_intraday.inputs(windows[key])
            if event_window_contract(archived, at)["passed"]:
                continue
        windows[key] = live
        if quote and quote.metadata_source == "IOL_REST":
            try:
                if aware_datetime(quote.book_at) <= aware_datetime(quote.observed_at) <= at:
                    live["rest_book_age_s"] = (at - aware_datetime(quote.book_at)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                pass
        if not temporal["passed"]:
            vetoes[key] = temporal["reason_code"]
        else:
            if watch is not None:
                watch[key] = _confirmation_cursor(snapshot, clock_error)
            confirmation = clock_error or ("NO_CURRENT_BOOK" if not quote else
                            "IOL_SCALPING_CURRENT_MISMATCH" if not iol_intraday.quote_matches(quote, live)
                            else _book_time_error(quote, at))
            if confirmation:
                vetoes[key] = "IOL_SCALPING_REST_CONFIRMATION_PENDING"
                # Distinguish an absent pair from a lagged REST trade or a
                # stale book without using either as a substitute for WS.
                timing = live["confirmation_pending"] = {"reason": confirmation}
                if quote and quote.metadata_source == "IOL_REST":
                    try:
                        if aware_datetime(quote.observed_at) <= at:
                            timing["ws_minus_rest_seconds"] = (
                                live["fresh_trade_at"] - aware_datetime(quote.trade_at)).total_seconds()
                            timing["book_age_seconds"] = (at - aware_datetime(quote.book_at)).total_seconds()
                    except (ValueError, TypeError, OverflowError):
                        pass
    return vetoes


def _wait_iol_confirmations(store, stop, watched, deadline):
    """Wake mature windows on a new persisted IOL pair without spending provider calls."""
    from rc6_iol_market_gateway import EXIT_POLL_SECONDS

    if not watched:
        stop.wait(max(0, deadline - time.monotonic()))
        return ()
    # Each correlated lookup uses idx_snapshot_identity and reads only the latest
    # receipt. An unverified newer observation must supersede an older valid one.
    values = ",".join("(?,?,?,?,?,?)" for key in watched)
    args = [value for key, seen in watched.items() for value in (*key, seen)]
    sql = f"""WITH pending(symbol,asset_class,market,currency,settlement,seen) AS (VALUES {values})
        SELECT q.symbol,q.asset_class,q.market,q.currency,q.settlement FROM pending p
        JOIN market_snapshots q ON q.id=(
            SELECT id FROM market_snapshots WHERE symbol=p.symbol AND asset_class=p.asset_class
              AND settlement=p.settlement AND currency=p.currency AND market=p.market AND id>p.seen
            ORDER BY id DESC LIMIT 1)
        LEFT JOIN market_snapshots prior ON prior.id=p.seen
        WHERE q.source='PRODUCTION_PAPER' AND q.metadata_source='IOL_REST'
          AND q.iol_trade_evidence IS NOT NULL AND q.opening_block_reason=''
          AND (q.source,q.metadata_source,q.opening_block_reason,q.trade_at,q.book_at,q.last,
               q.bid,q.ask,q.bid_size,q.ask_size,q.iol_trade_evidence)
              IS NOT (prior.source,prior.metadata_source,prior.opening_block_reason,prior.trade_at,prior.book_at,
                      prior.last,prior.bid,prior.ask,prior.bid_size,prior.ask_size,prior.iol_trade_evidence)"""
    try:
        with closing(store.connect()) as connection:
            while not stop.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                stop.wait(min(EXIT_POLL_SECONDS, remaining))
                if stop.is_set() or time.monotonic() >= deadline:
                    break
                changed = tuple(tuple(row) for row in connection.execute(sql, args))
                if changed:
                    return changed
    except sqlite3.OperationalError:
        # A busy or migrating store still gets its normal full selection.
        stop.wait(max(0, deadline - time.monotonic()))
    return ()


def _iol_cycle_catalog_summary(reason, variants, dispatched_count, evaluated_count):
    """Do not mislabel a real catalogue veto as a missing volume interval.

    Keep the existing progress summary in cycles that evaluated a candidate.
    In unevaluated cycles with a catalogue veto, report that cause only if it
    is consistent across all dispatched keys; deferred keys were not assessed.
    The per-variant receipts remain the authority for distinct first vetoes.
    """
    if evaluated_count:
        return reason
    causes = {row["result"] for row in variants[:dispatched_count]}
    if "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE" not in causes:
        return reason
    if len(causes) == 1:
        return "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE"
    return "IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES"


def _run_iol_scalping(store, stop, *, clock_fn, interval, batch_limit):
    from bu_instrument_catalog import iol_spot_catalog
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_dynamic_universe import iol_capacity
    from rc6_iol_market_gateway import (connect_iol_gateway_reader, iol_gateway_reader_needs_reattach)
    from rc6_readonly_unix_transport import SharedFeedUnavailable

    reader = None
    watched = {}
    confirmations = ()
    evaluated_trades = {}
    pending_cycles = []
    try:
        while not stop.is_set():
            at = aware_datetime(clock_fn())
            if not _market_open(at):
                watched.clear()
                evaluated_trades.clear()
                confirmations = ()
                _heartbeat(store, at=at, state="WAITING_MARKET", cursor=0,
                           detail="IOL REST · espera rueda PAPER", pending_cycles=pending_cycles)
                stop.wait(20)
                continue
            attempted = at
            if not confirmations:
                watched.clear()
                evaluated_trades = {key: trade for key, trade in evaluated_trades.items()
                                    if 0 <= (at - trade).total_seconds() <= INTRADAY_SOURCE_MAX_AGE_SECONDS}
                deadline = time.monotonic() + min(interval, 60)
                cycle_capacity = {"batch_limit": batch_limit, "base_batch_limit": batch_limit,
                                  "limit_source": "BASELINE",
                                  "capacity_reason": "IOL_SCALPING_GATEWAY_STATUS_UNAVAILABLE"}
                # The worker also records local windows during a gateway outage.
                # Bind its build before any I/O, independently of session evidence.
                for field, variable in (("source_sha", "POROTA_BUILD_SHA"), ("source_tree", "POROTA_CANDIDATE_TREE_SHA")):
                    value = os.getenv(variable, "")
                    cycle_capacity[field] = value if re.fullmatch("[0-9a-f]{40}", value) else None
            evaluated, admitted, confirmed, candidates = [], {}, 0, 0
            repeated = set()
            recent = []
            attempted_key = None
            phase = "GATEWAY_PRIORITY"
            try:
                priority, priority_source = None, "BASELINE"
                priority_reason = "IOL_SCALPING_GATEWAY_STATUS_UNAVAILABLE"
                paper_priority = ()
                deferred = {}
                try:
                    if reader is None:
                        reader = connect_iol_gateway_reader(store.path, consumer="scalping")
                    if confirmations:
                        priority = confirmations
                        priority_source = "IOL_WEBSOCKET"
                        priority_reason = "IOL_NEW_REST_CONFIRMATION"
                    else:
                        # The transport bounds its own local ranking. The release
                        # batch is a fallback, never proof of provider capacity.
                        ranking = getattr(reader, "scalping_ranking_limit", None)
                        ranking = ranking if type(ranking) is int and ranking > 0 else None
                        ceiling = ranking if ranking and batch_limit == DEFAULT_INTRADAY_BATCH_LIMIT else batch_limit
                        if ranking:
                            ceiling = min(ceiling, ranking)
                            cycle_capacity.update(ranking_limit=ranking, batch_limit=min(batch_limit, ranking))
                            if ranking < batch_limit:
                                cycle_capacity["limit_source"] = "TRANSPORT"
                        metrics = getattr(reader, "metrics", None)
                        if isinstance(metrics, dict):
                            at = aware_datetime(clock_fn())
                            if metrics.get("authenticated") is True and metrics.get("provider") == "IOL_REST":
                                owner = metrics.get("session_generation")
                                cycle_capacity["scan_generation"] = (
                                    owner if isinstance(owner, str) and re.fullmatch("[0-9a-f]{64}", owner) else None)
                            capacity, report = iol_capacity.read_paper_selection(store, metrics, as_of=at)
                            at = aware_datetime(clock_fn())
                            paper_ranked, reason = iol_capacity.paper_scalping_priority(
                                capacity, report, as_of=at, limit=ceiling)
                            cycle_capacity["capacity_reason"] = reason
                            if paper_ranked is not None:
                                paper_priority = paper_ranked
                                cycle_capacity.update(batch_limit=min(ceiling, capacity["safe_limit"]),
                                                      measured_safe_limit=capacity["safe_limit"],
                                                      limit_source=("CAPACITY" if capacity["safe_limit"] <= ceiling
                                                          else "TRANSPORT" if ranking == ceiling else "BASELINE"),
                                                      capacity_evidence_digest=capacity["evidence_digest"],
                                                      live_capacity_evidence_digest=capacity["live_evidence_digest"])
                        limit = cycle_capacity["batch_limit"]
                        rows = ()
                        if len(paper_priority) < limit or ranking:
                            if callable(getattr(reader, "scalping_trades", None)):
                                rows = reader.recent_trades(limit=ranking or limit)
                            else:
                                rows = reader.recent_trades()
                            at = aware_datetime(clock_fn())
                            priority = _iol_scalping_priority(rows, at=at, limit=ranking or limit)
                            if priority is not None:
                                priority_source = "IOL_WEBSOCKET"
                            priority_reason = ("IOL_WS_PRIORITY" if priority else "IOL_WS_NO_HOT_CANDIDATES"
                                               if priority is not None else "IOL_WS_NO_FRESH_CANDIDATES")
                        if paper_priority:
                            priority = tuple(dict.fromkeys((*paper_priority, *(priority or ()))))
                            priority_source = "PAPER_OPERATIONAL_SELECTION"
                            priority_reason = cycle_capacity["capacity_reason"]
                        if priority is not None and len(priority) > limit:
                            # Account for exactly the eligible keys in this ranking.
                            # No inference for symbols outside the received batch.
                            stamps = {tuple(row["identity"]): row.get("trade_at") for row in rows
                                      if isinstance(row, dict) and isinstance(row.get("identity"), (tuple, list))
                                      and all(isinstance(value, str) for value in row["identity"])}
                            priority = _iol_unseen_first(priority, stamps, evaluated_trades, paper_priority)
                            deferred = {key: stamps.get(key) for key in priority[limit:]}
                            priority = priority[:limit]
                except (IOLRestError, SharedFeedUnavailable) as exc:
                    if reader is not None and iol_gateway_reader_needs_reattach(exc):
                        reader.close()
                        reader = None
                    if not confirmations:
                        paper_priority = ()
                        # A lost ranking must not raise a previously verified
                        # dispatch bound. Fall back only to local, fresh receipts.
                        if "measured_safe_limit" not in cycle_capacity:
                            cycle_capacity["capacity_reason"] = priority_reason
                rejected = {}
                phase = "LOCAL_WINDOWS"
                with closing(store.connect()) as connection:
                    windows = iol_intraday.read_windows(connection, at, identities=priority, rejections=rejected)
                for key in confirmations:
                    watched.pop(key, None)
                phase = "STREAM_WINDOW_CONFIRMATION"
                stream_vetoes = _merge_iol_stream_windows(reader, store, windows, priority, at, watch=watched)
                recent = [key for key in (windows if priority is None else priority) if key in windows
                          and 0 <= (at - windows[key]["fresh_trade_at"]).total_seconds() <= INTRADAY_SOURCE_MAX_AGE_SECONDS]
                if priority is None:
                    recent.sort(key=lambda key: (-len(windows[key]["points"]), key))
                    limit = cycle_capacity["batch_limit"]
                    deferred = {key: _stamp(windows[key]["fresh_trade_at"]) for key in recent[limit:]}
                    recent = recent[:limit]
                ready = [key for key in recent if windows[key]["points"] and key not in stream_vetoes]
                if ready:
                    phase = "CATALOG_LOOKUP"
                    # One confirmation needs one exact contract. Multiple ready
                    # windows share a single coherent catalog projection.
                    eligible = iol_spot_catalog(store, now=at,
                        identity=ready[0] if len(ready) == 1 else None,
                        include_local_etf_reference=True)
                    for key in ready:
                        if key not in eligible:
                            continue
                        trade_at = windows[key]["fresh_trade_at"]
                        previous_trade = evaluated_trades.get(key)
                        if previous_trade is not None and trade_at <= previous_trade:
                            repeated.add(key)
                            continue
                        attempted_key = key
                        phase = "EVALUATE_CANDIDATE"
                        action = evaluate_candidate(store, eligible[key], at=at, iol_windows=windows)
                        if action == "IOL_SCALPING_REST_CONFIRMATION_PENDING":
                            stream_vetoes[key] = action
                            watched[key] = windows[key]["confirmation_after_id"]
                            continue
                        evaluated.append(key)
                        phase = "EVALUATION_WINDOW"
                        points, _ = iol_intraday.inputs(windows[key])
                        confirmed += int(event_window_contract(points, at)["passed"])
                        if action == "BUY_CANDIDATE":
                            candidates += 1
                            phase = "PROMOTE_PAPER_CANDIDATE"
                            admitted[key] = promote_paper_candidate(store, eligible[key], at=at)
                        # A newer book can confirm a pending window. Once the
                        # matched trade was evaluated, only a later trade can trigger a new signal.
                        if key in watched:
                            evaluated_trades[key] = trade_at
                reason = ("IOL_SCALPING_EVALUATING" if confirmed else
                          "IOL_SCALPING_REST_CONFIRMATION_PENDING" if "IOL_SCALPING_REST_CONFIRMATION_PENDING" in stream_vetoes.values() else
                          "IOL_SCALPING_WINDOW_WARMING" if evaluated or stream_vetoes else
                          "IOL_SCALPING_TRADE_ALREADY_EVALUATED" if repeated else
                          "IOL_INTERVAL_VOLUME_UNVERIFIED" if recent else "IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE")
                # Keep the actual prioritized identity, local clock and first unsuccessful
                # stage. The receipt explains this selection without changing its inputs.
                phase = "CYCLE_RECEIPT"
                assessed = list(priority) if priority is not None else list(recent)
                dispatched_count = len(assessed)
                assessed.extend(deferred)
                per_identity = []
                for key in assessed:
                    if key in deferred:
                        per_identity.append({"identity": key, "local_trade_at": deferred[key],
                            "source": "IOL_WEBSOCKET" if priority is not None else "IOL_REST_TRADE_SAMPLE",
                            "result": "IOL_SCALPING_" + cycle_capacity["limit_source"] + "_DEFERRED"})
                        continue
                    window = windows.get(key)
                    clock = window["fresh_trade_at"] if window else None
                    if not window:
                        result = rejected.get(key, "NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY")
                    elif key not in recent:
                        result = "LOCAL_TRADE_OUTSIDE_120S"
                    elif key in stream_vetoes:
                        result = stream_vetoes[key]
                    elif not window["points"]:
                        result = "IOL_INTERVAL_VOLUME_UNVERIFIED"
                    elif key in repeated:
                        result = "IOL_SCALPING_TRADE_ALREADY_EVALUATED"
                    elif key not in evaluated:
                        result = "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE"
                    else:
                        result = "EVALUATED"
                    per_identity.append({"identity": key, "result": result,
                                         "source": window.get("source", "IOL_REST_TRADE_SAMPLE") if window else None,
                                         "admission_result": admitted.get(key),
                                         "local_trade_at": _stamp(clock) if clock else None})
                    if window:
                        per_identity[-1].update(cycle_intervals(window, at))
                        if "confirmation_pending" in window:
                            per_identity[-1]["confirmation_pending"] = window["confirmation_pending"]
                reason = _iol_cycle_catalog_summary(reason, per_identity, dispatched_count, len(evaluated))
                cycle = {"source": iol_intraday.SOURCE, "reason": reason,
                         "priority_source": priority_source,
                         "priority_reason": priority_reason, "attempted_at": _stamp(attempted),
                         "evaluated_at": _stamp(at), "incomplete": False,
                         "cycle_trigger": "REST_CONFIRMATION" if confirmations else "FULL_SELECTION",
                         **cycle_capacity, "paper_prioritized_count": len(paper_priority),
                         "prioritized_count": len(assessed) if priority is not None or deferred else None,
                         "dispatched_count": dispatched_count, "deferred_count": len(deferred),
                         "with_window_count": sum(key in windows for key in assessed),
                         "native_window_count": sum(windows.get(key, {}).get("source") == "IOL_GATEWAY_TRADE_SERIES" for key in assessed),
                         "fresh_count": len(recent), "evaluated_count": len(evaluated),
                         "observed": recent, "evaluated": evaluated, "variant_results": per_identity}
                # Never sacrifice the exact identity census to diagnostics.
                # Keep the retrospective reader's existing byte contract.
                if len(json.dumps(cycle, separators=(",", ":")).encode()) > 32768:
                    for case in per_identity:
                        for name in ("volume_in_minutes", "crossing_minutes", "max_gap_s", "span_s", "rest_book_age_s"):
                            case.pop(name, None)
                    cycle["interval_detail_limited"] = True
                phase = "HEARTBEAT"
                _heartbeat(store, at=clock_fn(), state="RUNNING" if confirmed else "OBSERVING_IOL", cursor=0,
                           selected=len(recent), successful=len(recent), confirmed=confirmed, candidates=candidates,
                           detail=json.dumps(cycle, sort_keys=True, separators=(",", ":")), iol_cycle=cycle,
                           pending_cycles=pending_cycles)
            except sqlite3.OperationalError as exc:
                watched.clear()
                # evaluate_candidate commits each exact key independently. A
                # later SQLite failure cannot erase those completed evaluations.
                code = getattr(exc, "sqlite_errorcode", None)
                name = getattr(exc, "sqlite_errorname", None)
                cycle = {"source": iol_intraday.SOURCE, "reason": "IOL_SCALPING_SQLITE_CYCLE_INCOMPLETE",
                         "attempted_at": _stamp(attempted), "evaluated_at": _stamp(at),
                         "evaluated_count": len(evaluated), "evaluated": evaluated, "observed": recent,
                         "count_scope": "COMPLETED_EVALUATIONS_LOWER_BOUND", "incomplete": True,
                         "phase": phase, "attempted_key": attempted_key,
                         "error_class": type(exc).__name__,
                         "sqlite_errorcode": code if type(code) is int and 0 <= code <= 2147483647 else None,
                         "sqlite_errorname": name if isinstance(name, str) and re.fullmatch(r"SQLITE_[A-Z0-9_]{1,64}", name) else None,
                         "cycle_trigger": "REST_CONFIRMATION" if confirmations else "FULL_SELECTION",
                         **cycle_capacity}
                _heartbeat(store, at=clock_fn(), state="DEGRADED", cursor=0, failed=1,
                           selected=len(recent), successful=len(evaluated), confirmed=confirmed, candidates=candidates,
                           detail=json.dumps(cycle, sort_keys=True), iol_cycle=cycle, pending_cycles=pending_cycles)
            confirmations = _wait_iol_confirmations(store, stop, watched, deadline)
    finally:
        if reader is not None:
            reader.close()
        _heartbeat(store, at=clock_fn(), state="STOPPED", cursor=0, pending_cycles=pending_cycles)


def run_worker(store, stop, *, clock_fn):
    """Proceso independiente; un error de PPI nunca detiene reloj ni salidas."""
    from rc6_iol_market_gateway import iol_primary_enabled

    init_schema(store)
    interval = max(60, int(os.getenv(
        "PAPER_INTRADAY_SCAN_SECONDS", str(DEFAULT_INTRADAY_SCAN_SECONDS))))
    batch_limit = max(8, min(DEFAULT_INTRADAY_BATCH_LIMIT, int(os.getenv(
        "PAPER_INTRADAY_BATCH_LIMIT", str(DEFAULT_INTRADAY_BATCH_LIMIT)))))
    if iol_primary_enabled():
        return _run_iol_scalping(store, stop, clock_fn=clock_fn,
                                     interval=interval, batch_limit=batch_limit)

    from bd_ppi_readonly_guard import classify_read_error, instrument_not_found
    from rc6_ppi_gateway_reader_adapter import connect_paper_gateway_reader
    cursor = 0
    reader = None
    next_login = 0.0
    resume_reads_at = 0.0
    last_backpressure = None
    capability_cache = IntradayCapabilityCache()
    # Each rotating batch gets a second, fresh DB-selected pass on the next
    # cycle before the cursor advances. This makes PENDING_LIVE_CONFIRMATION a
    # bounded warm-up state instead of waiting for a full-universe rotation.
    paired_recheck = False
    paired_next_cursor = cursor
    try:
        while not stop.is_set():
            at = aware_datetime(clock_fn())
            if not _market_open(at):
                paired_recheck = False
                paired_next_cursor = cursor
                _heartbeat(store,at=at,state="WAITING_MARKET",cursor=cursor,
                           detail="Scanner activo; espera ventana intradiaria 10:30-17:00 Argentina")
                stop.wait(20)
                continue
            wait_seconds = resume_reads_at - time.monotonic()
            if wait_seconds > 0:
                _heartbeat(store, at=at, state="PROVIDER_BACKOFF", cursor=cursor,
                           detail=f"provider_hold={last_backpressure}")
                stop.wait(min(20, wait_seconds))
                continue
            if reader is None:
                if time.monotonic() < next_login:
                    _heartbeat(store,at=at,state="GATEWAY_ATTACH_RETRY",cursor=cursor)
                    stop.wait(20)
                    continue
                try:
                    reader = connect_paper_gateway_reader(store.path, consumer="scalping")
                    store.event("PPI_GATEWAY_ATTACHED", "consumer=scalping;no_sdk_login")
                except Exception as exc:
                    if reader:
                        reader.close()
                    reader = None
                    next_login = time.monotonic() + 15  # local AF_UNIX only; owner controls PPI login
                    _heartbeat(store,at=at,state="LOGIN_ERROR",cursor=cursor,failed=1,
                               detail=type(exc).__name__)
                    stop.wait(20)
                    continue
            # Keep the rotation cursor fixed for one extra cycle. Calling
            # select_batch again revalidates exact full-key readiness instead
            # of replaying stale record dictionaries from memory.
            selected, next_cursor, universe, dynamic_selection = select_runtime_batch(
                store, limit=batch_limit, cursor=cursor, at=at)
            rotation = (cursor, paired_recheck, paired_next_cursor)
            phase = "RECHECK" if paired_recheck else "BASELINE"
            if dynamic_selection["dynamic"]:
                phase = "APPROVED_DYNAMIC"
                paired_recheck = False
                paired_next_cursor = cursor
            elif paired_recheck:
                cursor = paired_next_cursor
                paired_recheck = False
            else:
                paired_next_cursor = next_cursor
                paired_recheck = True
            opened_keys = set()
            if getattr(reader, "budget_enabled", False) is True:
                opened_keys = {(p["symbol"], p["asset_class"], p["market"], p["currency"], p["settlement"])
                    for p in store.open_positions() if p["asset_class"] in SCALPING_STRATEGY_FAMILIES}
            successful = failed = inserted = confirmed = candidates = 0
            unsupported_this_batch = 0
            cooldown_skipped = reprobes = recovered = 0
            invalid_session = False
            provider_hold, security_block = None, False
            for record in selected:
                if stop.is_set():
                    break
                capability = None
                reprobe = False
                fingerprint = ""
                read_error_code = None
                try:
                    key = _identity(record)
                    capability = capability_cache.restore(record, _request_capability_state(store, record))
                    fingerprint = _capability_fingerprint(record, dynamic_selection)
                    decision = capability_cache.decision(capability, at=at, fingerprint=fingerprint)
                    if not decision["allowed"]:
                        cooldown_skipped += 1
                        continue
                    reprobe = decision["reprobe"]
                    if reprobe:
                        # Invalidate old signal authority before the read-only
                        # wire call, also for session/config-triggered probes.
                        capability = capability_cache.begin_probe(record, capability, at=at,
                            fingerprint=fingerprint, reason=decision["reason"])
                        _invalidate_intraday_capability(store, record, capability, at=at)
                        reprobes += 1
                    if dynamic_selection["dynamic"]:
                        state = dynamic_selection["rows"][key]["state"]
                        priority = "OPENED_CRITICAL" if key in dynamic_selection["opened_priority"] else {"HOT": "SCALPING_HOT", "WARM": "WARM"}.get(state, "DISCOVERY")
                    else:
                        priority = "OPENED_CRITICAL" if key in opened_keys else "DISCOVERY"
                    scope = (reader.read_scope(priority=priority, identity=key)
                        if getattr(reader, "budget_enabled", False) is True and hasattr(reader, "read_scope") else nullcontext())
                    with scope:
                        try:
                            payload = reader.intraday(
                                record["ticker"], record["instrument_type"], record["settlement"])
                        except Exception as read_error:
                            # Authentication/HTTP diagnostics belong only to
                            # the actual read. Local persistence/decoder errors
                            # cannot borrow an earlier transport result or turn
                            # malformed stored text into a new login attempt.
                            read_error_code = _intraday_read_error_code(reader, read_error, classify_read_error)
                            raise
                    received = _stamp(clock_fn())
                    if aware_datetime(received) < at:
                        raise ValueError("INTRADAY_CAPABILITY_CLOCK_ROLLBACK")
                    points = normalize_payload(payload,received_at=received)
                    if reprobe:
                        if not points or not 0 <= (aware_datetime(received) - aware_datetime(points[-1][0])).total_seconds() <= INTRADAY_SOURCE_MAX_AGE_SECONDS:
                            raise ValueError("INTRADAY_REPROBE_NO_FRESH_SOURCE")
                        recovery = capability_cache.outcome(record, capability, at=received,
                            fingerprint=fingerprint, result="READ_ONLY_RECOVERED", recovered=True,
                            probe_reason=decision["reason"], attempt_started=True)
                        result = persist_payload(store, record, points, received_at=received,
                            capability_recovery=recovery)
                        _capability_event(store, "INTRADAY_SCALPING_CAPABILITY_RECOVERED", record, recovery)
                        recovered += 1
                    else:
                        result = persist_payload(store,record,points,received_at=received)
                    inserted += result["inserted"]
                    confirmed += int(result["state"] in CONFIRMED_INTRADAY_PRICE_STATES)
                    candidate_action = "HOLD" if reprobe else evaluate_candidate(store,record,at=received)
                    if candidate_action == "BUY_CANDIDATE":
                        candidates += 1
                        result_action = ("DISCOVERY_OR_WARMUP_NO_ENTRY_AUTHORITY" if dynamic_selection["dynamic"]
                            and key not in dynamic_selection["entry_identities"] else
                            promote_paper_candidate(store,record,at=_stamp(clock_fn())))
                        store.event("SCALPING_PAPER_PROMOTION", f"{record['ticker']}: {result_action}")
                    successful += 1
                except Exception as exc:
                    failure_at = aware_datetime(clock_fn())
                    if failure_at < at or isinstance(exc, ValueError) and str(exc) == "INTRADAY_CAPABILITY_CLOCK_ROLLBACK":
                        # The durable admitted attempt remains pending. Publishing
                        # a negative/recovery at an earlier wall time would itself
                        # falsify its causal epoch; the next normal tick can retry.
                        failed += 1
                        store.event("INTRADAY_SCALPING_CLOCK_ROLLBACK", record["ticker"])
                        stop.wait(0.75)
                        continue
                    error_code = read_error_code or "PPI_" + type(exc).__name__.upper()
                    if read_error_code == "PPI_INSTRUMENT_NOT_FOUND" and instrument_not_found(exc):
                        negative_at = _stamp(clock_fn())
                        negative = capability_cache.outcome(record, capability, at=negative_at,
                            fingerprint=fingerprint, result="PPI_INSTRUMENT_NOT_FOUND",
                            probe_reason=decision["reason"] if reprobe else None, attempt_started=reprobe)
                        _invalidate_intraday_capability(store, record, negative, at=negative_at)
                        unsupported_this_batch += 1
                        _capability_event(store, "INTRADAY_SCALPING_UNSUPPORTED", record, negative)
                    else:
                        if reprobe:
                            retry_at = _stamp(clock_fn())
                            negative = capability_cache.outcome(record, capability, at=retry_at,
                                fingerprint=fingerprint, result=error_code,
                                probe_reason=decision["reason"], attempt_started=True)
                            _invalidate_intraday_capability(store, record, negative, at=retry_at)
                            _capability_event(store, "INTRADAY_SCALPING_CAPABILITY_REPROBE_FAILED", record, negative)
                        failed += 1
                        if error_code in SCALPING_PROVIDER_BACKPRESSURE:
                            provider_hold = error_code
                            cursor, paired_recheck, paired_next_cursor = rotation
                            store.event("INTRADAY_SCALPING_BACKPRESSURE",
                                        f"{record['ticker']}: {error_code};shadow_identity=" +
                                        json.dumps(_identity(record), separators=(",", ":")))
                            break
                        store.event("INTRADAY_SCALPING_ERROR",
                                    f"{record['ticker']}: {error_code};shadow_identity=" +
                                    json.dumps(_identity(record), separators=(",", ":")))
                        if error_code in SCALPING_REQUEST_DENIALS:
                            security_block = True
                            break
                        if error_code in SCALPING_GATEWAY_REQUEST_HOLDS:
                            cursor, paired_recheck, paired_next_cursor = rotation
                            break
                        if error_code in {"PPI_SESSION_INVALID", "PPI_GATEWAY_REATTACH_REQUIRED"}:
                            invalid_session = True
                            break
                stop.wait(0.75)
            metrics = {}
            try:
                if reader:
                    # Guard counters are cumulative. Use the current owner's backoff only.
                    metrics = reader.metrics
            except Exception as exc:
                from rc6_ppi_gateway_reader_adapter import gateway_reader_needs_reattach
                if not gateway_reader_needs_reattach(exc):
                    raise
                invalid_session = True
            state = ("SECURITY_BLOCK" if security_block else "PROVIDER_BACKOFF" if provider_hold
                     else "DEGRADED" if invalid_session or (failed and successful)
                     else "ERROR" if failed else "RUNNING")
            _heartbeat(store,at=clock_fn(),state=state,cursor=cursor,selected=len(selected),
                       successful=successful,failed=failed,inserted=inserted,
                       confirmed=confirmed,candidates=candidates,
                       detail=(f"universo={universe}; lote={len(selected)}; scanner activo; "
                               f"fase_confirmacion={phase}; paired_recheck={int(not dynamic_selection['dynamic'])}; "
                               f"intraday_unavailable={unsupported_this_batch}; "
                               f"unsupported_cached={sum(v['warmup_reset_required'] for v in capability_cache.entries.values())}; "
                               f"capability_cache_entries={len(capability_cache.entries)}; "
                               f"capability_cache_bound={capability_cache.maximum}; "
                               f"capability_cache_evictions={capability_cache.evictions}; "
                               f"capability_cooldown_skipped={cooldown_skipped}; "
                               f"capability_reprobes={reprobes}; capability_recovered={recovered}; "
                               f"provider_hold={provider_hold or 'NONE'}; "
                               f"modo={os.getenv('PAPER_SCALPING_MODE','ACTIVE_OBSERVE')}; "
                               "fills exclusivamente PAPER; órdenes reales bloqueadas"))
            if invalid_session:
                paired_recheck = False
                paired_next_cursor = cursor
                reader.close()
                reader = None
                next_login = time.monotonic() + 60
            cadence = dynamic_selection.get("cadence_seconds", interval)
            if provider_hold:
                observed_wait = metrics.get("native_backoff_remaining_seconds")
                if type(observed_wait) is not int or not 0 < observed_wait <= 86400:
                    observed_wait = min(cadence, 30)
                resume_reads_at = time.monotonic() + observed_wait
                last_backpressure = provider_hold
                stop.wait(min(20, observed_wait))
            else:
                stop.wait(cadence)
    finally:
        if reader:
            reader.close()
        _heartbeat(store,at=clock_fn(),state="STOPPED",cursor=cursor,
                   detail="Proceso detenido; no se enviaron órdenes")
