"""Bounded IOL collector for RC6 observation-only SHADOW validation.

The collector never imports PPI, execution, portfolio, or order modules. Credentials
remain inside an injected adapter. IOL data is recorded separately and cannot alter
signals, READY/HOLD, sizing, or orders.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, time as clock_time, timezone
from zoneinfo import ZoneInfo

import ak_byma_calendar as byma
from ak_byma_t1_source_clock import BYMA_T1_SOURCE_ONLY_LIMITED_DAYS
from co_market_sessions_hf6 import byma_source_session_for
import json
from math import floor, isfinite
from pathlib import Path
import random
from threading import Lock
import time
from typing import Any, Callable, Iterable, Protocol
from uuid import uuid4

from iol_shadow_observation_rc6 import (
    DECISION_EFFECT, DEFAULT_MARKET, MODE, SOURCE, _number, _quote_summary, cache_path,
)
from rc6_market_publication import publish_market_json as _atomic_json
from rc6_ppi_iol_reconciliation_rc6 import reconcile

# The collector may use only instrument/reference tools.  Account,
# order, validation, subscription and redemption tools remain excluded.
ALLOWED_TOOLS = frozenset({
    "get_asset_info", "get_asset_quote", "get_price_history",
    "get_intraday_prices", "get_fixed_income_analytics",
    "simulate_fixed_income_by_amount", "simulate_fixed_income_by_nominals",
    "get_options_chain", "get_caucion_rates", "get_caucion_rate",
    "get_caucion_guarantee_assets", "get_fci_funds",
    "get_next_corporate_events",
})
MAX_BATCH_SIZE = 50
DEFAULT_TERM = "t1"
METADATA_TTL_SECONDS = 24 * 60 * 60
QUOTE_CACHE_TTL_SECONDS = 5 * 60
CACHE_SCHEMA_VERSION = 3
CHECKPOINT_SCHEMA_VERSION = 2
MARKET_TZ = ZoneInfo("America/Argentina/Buenos_Aires")
MARKET_OPEN = clock_time(10, 30)
MARKET_CLOSE = clock_time(17, 0)
COM19031_EFFECTIVE = date(2026, 11, 2)
COM19031_REVIEWED_THROUGH = date(2026, 12, 31)
# BYMA official COM19031 (28-Oct-2026) supersedes COM19024 from 02-Nov.
# https://www.byma.com.ar/comunicados/com19031-horarios
# PDF SHA256: fe31c7baf8c51692e4bbbcc9138455563025964e9ae7178337c3c55990df6af0
# It moves only *intraday PPT/SENEBI* 17:45 -> 17:30, not regular T+1.
# This is a *family* contract, not one universal market close.
# Unverified futures underlyings/FCI/ETF sessions are not assigned a guessed
# end-of-day window or promoted to PAPER readiness by this observation helper.
COM19031_1800_FAMILIES = frozenset({"ACCIONES", "CEDEARS", "OPCIONES"})
COM19031_1700_FAMILIES = frozenset({
    "CAUCIONES", "BONOS", "LETRAS", "OBLIGACIONES", "ON"})


def is_operational_market_window(now: datetime | None = None, *,
                                 family: str | None = None) -> bool:
    """Audited regular BYMA window, with optional verified family after 02-Nov.

    The legacy caller without identity retains the 10:30–17:00 composite
    subset, never treating a mixed family basket as eligible until 18:00.
    This family-only compatibility API identifies possible trading windows,
    not an exact settlement. Actual late collection MUST also pass
    is_verified_late_contract_window(). Neither API authorizes PAPER opening.
    """
    if now is not None and (now.tzinfo is None or now.utcoffset() is None):
        return False
    local = (now or datetime.now(MARKET_TZ)).astimezone(MARKET_TZ)
    if local.year not in byma.ANIOS_AUDITADOS:
        return False
    try:
        if not byma.es_dia_habil_operativo(local.date()):
            return False
    except (ValueError, TypeError, KeyError, OSError):
        return False
    if local.date() < COM19031_EFFECTIVE:
        return MARKET_OPEN <= local.time() < MARKET_CLOSE
    if family is None:
        # Mixed/unknown identity cannot implicitly stretch all families.
        return MARKET_OPEN <= local.time() < MARKET_CLOSE
    normalized = str(family).strip().upper()
    if normalized in COM19031_1800_FAMILIES:
        return MARKET_OPEN <= local.time() < clock_time(18, 0)
    if normalized in COM19031_1700_FAMILIES:
        return MARKET_OPEN <= local.time() < MARKET_CLOSE
    return False  # Futures/subtypes and unknown contracts need their own proof.


def exact_t1_observation_phase(now: datetime | None = None) -> str | None:
    """When only verified T+1 keys may be observed. Never admits PAPER."""
    if now is not None and (now.tzinfo is None or now.utcoffset() is None):
        return None
    local = (now or datetime.now(MARKET_TZ)).astimezone(MARKET_TZ)
    if (not COM19031_EFFECTIVE <= local.date() <= COM19031_REVIEWED_THROUGH
            or local.year not in byma.ANIOS_AUDITADOS):
        return None
    try:
        if byma.es_dia_habil_operativo(local.date()):
            return "LATE_T1" if MARKET_CLOSE <= local.time() < clock_time(18) else None
        if local.date() in BYMA_T1_SOURCE_ONLY_LIMITED_DAYS:
            # The last verified source close bounds dispatch. Individual keys
            # are checked again against their own family and settlement.
            session = byma_source_session_for(local.date(), market="BYMA",
                                              family="ACCIONES", settlement="A-24HS")
            if session and session.regular_open <= local.time() < session.regular_close:
                return "LIMITED_T1"
    except (ValueError, TypeError, KeyError, OSError):
        return None
    return None


def is_late_observation_window(now: datetime | None = None) -> bool:
    now = now or datetime.now(MARKET_TZ)
    return bool(exact_t1_observation_phase(now) and now.astimezone(MARKET_TZ).time() >= MARKET_CLOSE)


def is_verified_t1_reference_window(now: datetime, *, family: str, market: str,
                                    settlement: str, native_receipt: bool = False,
                                    settlement_source: str | None = None) -> bool:
    """Calendar policy for an exact, independently attested native IOL key.

    A legacy source label is accepted for call compatibility only; it is
    intentionally insufficient to grant the restricted window.
    """
    phase = exact_t1_observation_phase(now)
    if (phase is None or str(market).strip().upper() != "BYMA"
            or str(settlement).strip().upper() != "A-24HS"
            or native_receipt is not True):
        return False
    family = str(family).strip().upper()
    if phase == "LATE_T1":
        return family in COM19031_1800_FAMILIES
    local = now.astimezone(MARKET_TZ)
    session = byma_source_session_for(local.date(), market="BYMA", family=family, settlement="A-24HS")
    return bool(session and session.regular_open <= local.time() < session.regular_close)


def is_verified_late_contract_window(now: datetime | None = None, *,
                                     family: str, market: str,
                                     settlement: str, native_receipt: bool = False,
                                     settlement_source: str | None = None) -> bool:
    """Fail closed on late quotes lacking native IOL T+1 BYMA identity.

    IOL's quote adapter requests term=t1 only. Option contracts on other terms,
    variable-income cash-immediate routes and all unidentified futures need
    their own verified adapter/segment before any after-17 collection.
    """
    now = now or datetime.now(MARKET_TZ)
    return (is_late_observation_window(now)
            and is_verified_t1_reference_window(now, family=family, market=market,
                                                settlement=settlement, native_receipt=native_receipt,
                                                settlement_source=settlement_source))


class ReadOnlyMarketData(Protocol):
    """Credential-owning adapter. OAuth refresh is internal and never logged here."""
    def call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class CollectionPolicy:
    batch_size: int = 25
    min_interval_seconds: float = 1.0
    max_calls_per_minute: int = 40
    metadata_ttl_seconds: int = METADATA_TTL_SECONDS
    tolerance_pct: float = 2.0
    retry_attempts: int = 2
    circuit_breaker_seconds: float = 60.0

    def validate(self) -> None:
        if not 1 <= self.batch_size <= MAX_BATCH_SIZE:
            raise ValueError("batch_size must be between 1 and 50")
        if not isfinite(self.min_interval_seconds) or self.min_interval_seconds <= 0:
            raise ValueError("min_interval_seconds must be positive and finite")
        if type(self.max_calls_per_minute) is not int or self.max_calls_per_minute < 1:
            raise ValueError("max_calls_per_minute must be a positive integer")
        if self.metadata_ttl_seconds < 60:
            raise ValueError("metadata_ttl_seconds must be at least 60")
        if self.retry_attempts < 0:
            raise ValueError("retry_attempts must be non-negative")


class CircuitOpenError(RuntimeError):
    def __init__(self, *args, rate_cause=None):
        super().__init__(*args)
        self.rate_cause = rate_cause


class _MinuteAttempts:
    """Count every admitted request. A millisecond bucket expires with its last member."""

    def __init__(self):
        self.buckets = deque()
        self.used = 0

    def expire(self, now):
        while self.buckets and now - self.buckets[0][0] >= 60:
            self.used -= self.buckets.popleft()[1]

    def record(self, now):
        total = 1
        if self.buckets and floor(self.buckets[-1][0] * 1000) == floor(now * 1000):
            total += self.buckets.pop()[1]
        self.buckets.append((now, total))
        self.used += 1

    def wait(self, now, capacity):
        excess = self.used - capacity + 1
        if excess > 0:
            for at, count in self.buckets:
                excess -= count
                if excess <= 0:
                    return max(0.0, at + 60 - now)
        return 0.0


class RateGovernor:
    """Single-process global cadence, bounded rolling window and 429 circuit breaker."""

    def __init__(self, policy: CollectionPolicy, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, jitter: Callable[[], float] = random.random,
                 max_wait_seconds: float | None = None, adaptive: bool = False) -> None:
        if max_wait_seconds is not None and (
                type(max_wait_seconds) not in (int, float) or not isfinite(max_wait_seconds)
                or max_wait_seconds < 0):
            raise ValueError("IOL_WIRE_WAIT_BUDGET_INVALID")
        self.policy, self.clock, self.sleep, self.jitter = policy, clock, sleep, jitter
        self.max_wait_seconds = max_wait_seconds
        self._minute = _MinuteAttempts()
        self._admission_lock = Lock()
        self.adaptive = adaptive
        self._rate = policy.max_calls_per_minute
        self._window_started = clock()
        self._successes = self._pressured = 0
        self._service_seconds = 0.0
        self._attempt_waited = False
        self._last_feedback = None
        self._last_backoff = None
        self._rate_reason = "INITIAL_PROFILE" if adaptive else "FIXED_CONFIGURATION"
        self._rate_changes = 0
        self._last_window = None
        # Evidence only. A successful window at an unchanged rate does not
        # constitute a rate adjustment or erase the cause of the last one.
        self._transport_failure = 0
        self._clean_start = self._recovery = None
        self._clean_last = 0
        self._unfunded_reads = 0
        self._unfunded_at = None
        self.last: float | None = None
        self.open_until = 0.0
        self.calls_total = 0
        self.calls_429 = 0

    @property
    def capacity_per_minute(self):
        return self._rate if self.adaptive else self.policy.max_calls_per_minute

    @property
    def min_interval_seconds(self):
        return 60 / self._rate if self.adaptive else self.policy.min_interval_seconds

    def _reset_window(self, now):
        self._window_started = now
        self._successes = self._pressured = 0
        self._service_seconds = 0.0

    def _backoff(self, now, reason):
        if self._last_backoff is None or now - self._last_backoff >= 60 or reason == "HTTP_429":
            reduced = max(1, self._rate // 2)
            self._rate_changes += int(reduced != self._rate)
            self._rate = reduced
            self._last_backoff = now
        self._rate_reason = reason
        self._transport_failure = self.calls_total if reason == "TRANSPORT_OR_SERVER_ERROR" and not self.calls_429 else 0
        self._clean_start = self._recovery = None
        self._unfunded_reads = 0
        self._reset_window(now)

    def note_unfunded_reads(self, count):
        """A repeated local poll cannot add demand to the same native observations."""
        if self.adaptive and type(count) is int and count > 0:
            with self._admission_lock:
                now = self.clock()
                if self._unfunded_at is None or now - self._unfunded_at >= 60:
                    self._unfunded_reads = 0
                self._unfunded_reads = max(self._unfunded_reads, count)
                self._unfunded_at = now

    def record_response(self, *, market_read, status, elapsed, valid):
        """Only serialized, completed market reads can increase an AUTO budget."""
        if not self.adaptive:
            return
        with self._admission_lock:
            now = self.clock()
            if status == "TRANSPORT_ERROR" or (status.isdecimal() and 500 <= int(status) < 600):
                self._backoff(now, "TRANSPORT_OR_SERVER_ERROR")
                return
            success = (market_read and valid and status.isdecimal() and 200 <= int(status) < 300
                       and isfinite(elapsed) and elapsed > 0)
            if self._transport_failure:
                # Only consecutive, completed physical market reads count.
                # No idle minute, missing callback or cache hit can repair a receipt.
                if status == "429":
                    self._transport_failure = 0
                if (not success or now < self.open_until or self._last_feedback is None
                        or not 0 < now - self._last_feedback < 60
                        or self.calls_total != self._clean_last + 1):
                    self._clean_start = self._recovery = None
                if success and now >= self.open_until:
                    if self._clean_start is None:
                        self._clean_start = (now, self.calls_total)
                    self._clean_last = self.calls_total
            if status in {"401", "403", "429"}:
                self._unfunded_reads = 0
                self._reset_window(now)
                return
            if not success:
                return
            if self._last_feedback is None or now - self._last_feedback > max(60, 2 * self.min_interval_seconds):
                self._reset_window(now)
            self._last_feedback = now
            self._successes += 1
            self._pressured += int(self._attempt_waited)
            self._service_seconds += elapsed
            if now - self._window_started < 60:
                return
            before = self._rate
            unfunded = self._unfunded_reads if self._unfunded_at is not None and now - self._unfunded_at <= 60 else 0
            demand = max(self._pressured, min(unfunded, self._successes))
            serial_rate = max(1, floor(60 * self._successes / self._service_seconds))
            if serial_rate < self._rate:
                self._rate = serial_rate
                self._rate_reason = "MEASURED_SERVICE_LATENCY"
            elif demand and serial_rate > self._rate:
                self._rate = min(serial_rate, self._rate + demand)
                self._rate_reason = ("PENDING_WS_CONFIRMATIONS" if unfunded > self._pressured
                                     else "PACED_DEMAND_AND_SUCCESSFUL_SERVICE")
            self._rate_changes += int(before != self._rate)
            self._last_window = {"successful_reads": self._successes, "paced_successful_reads": self._pressured,
                                 "mean_service_ms": round(1000 * self._service_seconds / self._successes, 3),
                                 "unfunded_ws_read_demand": unfunded, "before_per_minute": before, "after_per_minute": self._rate}
            self._recovery = None
            if before != self._rate:
                self._transport_failure = 0
            elif self._transport_failure and self._clean_start:
                since, first = self._clean_start
                if (now - since >= 60 and first > self._transport_failure
                        and 2 <= self._successes <= self.calls_total - first + 1):
                    self._recovery = dict(failed_attempt=self._transport_failure, first_attempt=first,
                                          through_attempt=self.calls_total, clean_ms=floor((now - since) * 1000),
                                          rate_changes_total=self._rate_changes)
            self._unfunded_reads = 0
            self._reset_window(now)

    def snapshot(self, *, reserved_exit: int = 0, reserved_auth: int = 0) -> dict:
        with self._admission_lock:
            now = self.clock()
            capacity = self.capacity_per_minute
            self._minute.expire(now)
            used = self._minute.used
            cooldown = max(0.0, self.open_until - now)
            recovery = {}
            if (self._recovery and not cooldown and not self.calls_429
                    and self._clean_last == self.calls_total and 0 <= now - self._last_feedback < 60):
                recovery["transport_recovery"] = dict(self._recovery, observed_attempt=self._clean_last)
            return {
                "capacity_per_minute": capacity, "used_last_minute": used,
                "min_interval_seconds": self.min_interval_seconds,
                "rate_mode": "AUTO" if self.adaptive else "FIXED",
                "initial_calls_per_minute": self.policy.max_calls_per_minute,
                "rate_reason": self._rate_reason, "rate_changes_total": self._rate_changes,
                "last_rate_window": self._last_window,
                **recovery,
                "reserved_exit": reserved_exit, "reserved_auth": reserved_auth,
                "available_non_exit": 0 if cooldown else max(0, capacity - used - reserved_exit - reserved_auth),
                "cooldown_seconds": cooldown,
            }

    def acquire(self, *, reserve: int = 0, admit: Callable[[], None] | None = None) -> None:
        now = self.clock()
        if now < self.open_until:
            raise CircuitOpenError("IOL_SHADOW_CIRCUIT_OPEN", rate_cause="CIRCUIT_OPEN")
        capacity = self.capacity_per_minute - reserve
        if capacity <= 0:
            raise CircuitOpenError("IOL_WIRE_BUDGET_HOLD", rate_cause="RESERVED_CAPACITY")
        with self._admission_lock:
            self._minute.expire(now)
            delay = self._minute.wait(now, capacity)
        minute_wait = delay
        if self.last is not None:
            delay = max(delay, self.min_interval_seconds - (now - self.last))
        if self.max_wait_seconds is not None and delay > self.max_wait_seconds:
            raise CircuitOpenError("IOL_WIRE_BUDGET_HOLD", rate_cause=(
                "MINUTE_BUDGET" if minute_wait > self.max_wait_seconds else "PACING_WAIT"))
        if delay:
            self.sleep(delay)
        now = self.clock()
        with self._admission_lock:
            self._minute.expire(now)
            if now < self.open_until or self._minute.used >= self.capacity_per_minute - reserve:
                raise CircuitOpenError("IOL_WIRE_BUDGET_HOLD", rate_cause=(
                    "CIRCUIT_OPEN" if now < self.open_until else "ADMISSION_RECHECK"))
            if admit is not None:
                admit()  # The pacing wait may have crossed the source close.
            self._minute.record(now)
            self._attempt_waited = delay > 0
            self.last = now
            self.calls_total += 1

    def trip(self, retry_after: float | None = None) -> None:
        delay = retry_after if retry_after is not None else self.policy.circuit_breaker_seconds
        with self._admission_lock:
            self.calls_429 += 1
            now = self.clock()
            self.open_until = max(self.open_until, now + max(1.0, delay))
            if self.adaptive:
                self._backoff(now, "HTTP_429")

    def retry_delay(self, attempt: int, retry_after: float | None = None) -> float:
        if retry_after is not None:
            return max(0.0, retry_after)
        return min(30.0, 2.0 ** attempt) + self.jitter()


def _load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}


def _cache_state(row: dict[str, Any], observed_at: datetime,
                 ttl_seconds: int = QUOTE_CACHE_TTL_SECONDS) -> str:
    """Classify cached dynamic data without expiring its static metadata."""
    quote = row.get("quote") or {}
    stamp = quote.get("provider_observed_at") if row.get("source") == "IOL_REST" else row.get("captured_at")
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        age = (observed_at.astimezone(timezone.utc) -
               parsed.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        return "CACHE_STALE"
    return "CACHE_FRESH" if 0 <= age <= ttl_seconds else "CACHE_STALE"


def _root_path(root: Path | str | None) -> Path:
    return Path(root) if root is not None else cache_path().parent


def _checkpoint_path(root: Path | str | None) -> Path:
    return _root_path(root) / "iol_shadow_checkpoint.json"


def _metadata_path(root: Path | str | None) -> Path:
    return _root_path(root) / "iol_shadow_metadata.json"


def _symbols(values: Iterable[str]) -> list[str]:
    return sorted({str(v or "").upper().strip() for v in values if str(v or "").strip()})


def _metadata_key(symbol: str, market: str) -> str:
    return f"{market}:{symbol}"


def _is_rate_limited(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) == 429 or "429" in str(exc) or "RATE_LIMIT" in str(exc).upper()


def _is_transient(exc: Exception) -> bool:
    text = (type(exc).__name__ + ":" + str(exc)).upper()
    return (_is_rate_limited(exc) or any(token in text for token in (
        "TRANSPORT", "UNAVAILABLE", "TIMEOUT", "HTTP_500", "HTTP_502",
        "HTTP_503", "HTTP_504", "OAUTH_REFRESH_FAILED", "INVALID_GRANT",
        "EMPTY_UNEXPECTED",
    )))


def _retry_after(exc: Exception) -> float | None:
    value = getattr(exc, "retry_after", None)
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _safe_call(client: ReadOnlyMarketData, tool_name: str, arguments: dict[str, Any],
               governor: RateGovernor, policy: CollectionPolicy) -> dict[str, Any]:
    if tool_name not in ALLOWED_TOOLS:
        raise PermissionError(f"IOL_SHADOW_TOOL_DENIED:{tool_name}")
    wire_budget = getattr(client, "uses_wire_budget", False)
    for attempt in range(policy.retry_attempts + 1):
        if not wire_budget:
            governor.acquire()
        try:
            result = client.call(tool_name, arguments)
            return result if isinstance(result, dict) else {}
        except Exception as exc:
            if wire_budget and _is_rate_limited(exc):
                raise  # The REST client already applied Retry-After to the shared wire budget.
            if not _is_transient(exc) or attempt >= policy.retry_attempts:
                if _is_rate_limited(exc):
                    governor.trip(_retry_after(exc))
                raise
            if _is_rate_limited(exc):
                governor.trip(_retry_after(exc))
            governor.sleep(governor.retry_delay(attempt, _retry_after(exc)))
    raise AssertionError("unreachable")


def _comparison(primary_last: Any, shadow_last: Any, tolerance_pct: float) -> dict[str, Any]:
    # PPI is primary; IOL is complementary. The contract keeps legacy price
    # state for the existing dashboard and adds field-level reconciliation.
    result = reconcile(primary_last, shadow_last, tolerance_pct=tolerance_pct)
    return result


def _metadata_from(info: dict[str, Any]) -> dict[str, Any]:
    payload = info if isinstance(info, dict) else {}
    return {
        "asset_type": str(payload.get("type") or payload.get("asset_type") or ""),
        "currency": str(payload.get("currency") or ""),
        "units_per_lot": payload.get("units_per_lot") or payload.get("lot_size"),
        **{key: payload[key] for key in ("provider_asset_type", "provider_trading_info") if key in payload},
    }


def run_batch(symbols: Iterable[str], client: ReadOnlyMarketData, *, root: Path | str | None = None,
              market: str = DEFAULT_MARKET, term: str = DEFAULT_TERM,
              primary_last_by_symbol: dict[str, Any] | None = None,
              policy: CollectionPolicy = CollectionPolicy(), run_id: str | None = None,
              resume: bool = False, governor: RateGovernor | None = None,
              now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
              publish_cache: bool = True) -> dict:
    """Collect one *new* quote cycle; resume only when callers explicitly supply run_id."""
    policy.validate()
    universe = _symbols(symbols)
    if len(universe) > policy.batch_size:
        raise ValueError("IOL_SHADOW_BATCH_TOO_LARGE")
    if term != DEFAULT_TERM:
        raise ValueError("IOL_SHADOW_UNSUPPORTED_TERM")
    active_run_id = run_id or f"IOL-SHADOW-{now().strftime('%Y%m%dT%H%M%S')}-{uuid4().hex[:8]}"
    source = getattr(client, "source", SOURCE)
    checkpoint_file = _checkpoint_path(root)
    prior = _load_json(checkpoint_file)
    state = prior if (resume and run_id and prior.get("run_id") == active_run_id and prior.get("source") == source and
                      prior.get("symbols") == universe and prior.get("market") == market and
                      prior.get("term") == term) else {"schema_version": CHECKPOINT_SCHEMA_VERSION, "run_id": active_run_id,
                      "source": source, "mode": MODE, "decision_effect": DECISION_EFFECT, "market": market,
                      "term": term, "symbols": universe, "completed": {}, "status": "RUNNING",
                      "real_money_authorized": False, "live_decision_authority": False}
    metadata_store = _load_json(_metadata_path(root))
    metadata_entries = dict(metadata_store.get("entries") or {}) if metadata_store.get("source", SOURCE) == source else {}
    completed, primary = dict(state.get("completed") or {}), primary_last_by_symbol or {}
    rate_governor = governor or RateGovernor(policy)

    errors_total = 0
    fallback_rows = None
    for symbol in universe:
        if symbol in completed:
            continue
        capture_started_at = now().isoformat()
        try:
            raw = _safe_call(client, "get_asset_quote", {"symbol": symbol, "market": market, "term": term},
                             rate_governor, policy)
            quote = _quote_summary(raw)
            if quote.get("last") is None:
                raise RuntimeError("IOL_EMPTY_UNEXPECTED")
            # Capture completion records when the response became available.
            # It is intentionally separate from IOL's provider timestamp.
            captured_at = now().isoformat()
            key, cached = _metadata_key(symbol, market), metadata_entries.get(_metadata_key(symbol, market), {})
            expires_at = cached.get("expires_at", "")
            if not cached or expires_at <= captured_at:
                info = _safe_call(client, "get_asset_info", {"symbol": symbol, "market": market}, rate_governor, policy)
                cached = {**_metadata_from(info), "fetched_at": captured_at,
                          "expires_at": datetime.fromtimestamp(now().timestamp() + policy.metadata_ttl_seconds, timezone.utc).isoformat()}
                metadata_entries[key] = cached
            metadata = _metadata_from(cached)
            if raw.get("currency") and metadata.get("currency") != raw["currency"]:
                raise ValueError("IOL_QUOTE_ASSET_CURRENCY_MISMATCH")
            source_state = "LIVE_FRESH"
            if source == "IOL_REST":
                stamp = quote.get("provider_observed_at")
                source_state = ("REFERENCE_ONLY" if not stamp else
                                "LIVE_FRESH" if _cache_state({"source": source, "quote": quote}, now(), 120) == "CACHE_FRESH"
                                else "CACHE_STALE")
            completed[symbol] = {"symbol": symbol, "market": market, "term": term, "source": source,
                "state": "READY" if quote.get("last") is not None else "UNAVAILABLE",
                "source_state": source_state,
                "capture_started_at": capture_started_at, "captured_at": captured_at,
                "quote": quote, **metadata,
                "primary_comparison": _comparison(primary.get(symbol), quote, policy.tolerance_pct),
                "decision_effect": DECISION_EFFECT}
        except Exception as exc:
            errors_total += 1
            if fallback_rows is None:
                snapshot = _load_json(cache_path(root))
                fallback_rows = {str(row.get("symbol") or "").upper(): row
                                 for row in (snapshot.get("symbols") or [])
                                 if isinstance(row, dict) and row.get("source", snapshot.get("source", SOURCE)) == source}
            prior_row = fallback_rows.get(symbol)
            failure_state = ("EMPTY_UNEXPECTED" if "EMPTY_UNEXPECTED" in str(exc).upper()
                             else "SOURCE_UNAVAILABLE")
            failed_at = now()
            completed[symbol] = ({**prior_row, "state": _cache_state(prior_row, failed_at),
                "source_state": failure_state, "last_refresh_failed_at": failed_at.isoformat(),
                "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
                "decision_effect": DECISION_EFFECT} if prior_row else {
                "symbol": symbol, "market": market, "term": term, "source": source, "state": failure_state,
                "capture_started_at": capture_started_at, "captured_at": now().isoformat(),
                "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
                "decision_effect": DECISION_EFFECT})
        state["completed"], state["status"] = completed, "RUNNING"
        _atomic_json(checkpoint_file, state)

    metadata_store = {"schema_version": 1, "source": source, "mode": MODE, "entries": metadata_entries}
    _atomic_json(_metadata_path(root), metadata_store)
    state["status"], state["completed_at"] = "COMPLETE", now().isoformat()
    _atomic_json(checkpoint_file, state)
    # Preserve prior symbols so a rotating universe accumulates evidence instead
    # of replacing the dashboard with only the latest batch.
    prior_cache = _load_json(cache_path(root))
    prior_rows = {
        str(row.get("symbol") or "").upper(): (
            row if row.get("source", prior_cache.get("source", SOURCE)) == source else
            {**row, "source": row.get("source", prior_cache.get("source", SOURCE)),
             "state": "CACHE_STALE", "source_state": "PREVIOUS_TRANSPORT_REFERENCE"})
        for row in (prior_cache.get("symbols") or []) if isinstance(row, dict) and row.get("symbol")
    }
    prior_rows.update({symbol: completed[symbol] for symbol in universe if symbol in completed})
    payload = {"schema_version": CACHE_SCHEMA_VERSION, "source": source, "mode": MODE,
        "decision_effect": DECISION_EFFECT, "live_decision_authority": False, "real_money_authorized": False,
        "run_id": active_run_id, "market": market, "term": term, "refreshed_at": state["completed_at"],
        "previous_publication_at": prior_cache.get("refreshed_at") if prior_cache.get("source") == source else None,
        "telemetry": {"batch_symbols": len(universe), "attempted_in_batch": len(universe), "ready_in_batch": sum(
            1 for symbol in universe if completed.get(symbol, {}).get("state") == "READY"),
            "unavailable_in_batch": sum(1 for symbol in universe if completed.get(symbol, {}).get("state") != "READY"),
            "calls_total": getattr(client, "calls_total", rate_governor.calls_total),
            "calls_429": getattr(client, "calls_429", rate_governor.calls_429),
            "errors_total": errors_total},
        "symbols": [prior_rows[symbol] for symbol in sorted(prior_rows)]}
    if publish_cache:
        _atomic_json(cache_path(root), payload)
    return payload
