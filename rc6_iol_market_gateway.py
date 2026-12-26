"""Read-only IOL market RPCs over the existing RC6 local peer transport."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache, partial
from hashlib import sha256
import logging
from math import ceil, inf
import os
from pathlib import Path
import re
from secrets import token_hex
from threading import Lock
import time

from bs_instrument_contracts import aware_datetime, utc_microseconds
from co_market_sessions_hf6 import TZ, byma_paper_spot_open
from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly, SOURCE, SYMBOL
from iol_shadow_collector_rc6 import (
    CircuitOpenError, RateGovernor, exact_t1_observation_phase, is_operational_market_window,
    is_verified_t1_reference_window,
)
from fe_fixed_income_nominal_contract_rc6 import FAMILIES as FIXED_INCOME_FAMILIES
from rc6_dynamic_universe.iol_dispatch import ETF_QUANTITY_ERROR, etf_quantity_digest
from rc6_dynamic_universe.promotion import DEFAULT_POLICY
from rc6_dynamic_universe.routing import EQUITY_FAMILIES
from rc6_fixed_income_iol_evidence import (MAX_BOOK_AGE_SECONDS, create_iol_book, iol_contract_reason,
                                          iol_quote_book_fields)
from rc6_ppi_option_contract_policy import BYMA_OPTION_REFERENCE_LOTS
from rc6_iol_market_data import (
    IOLMarketReader, MARKETS, SPOT, TERMS, iol_trade_stream_key, read_iol_market_payload, validate_asset_identity,
)
from rc6_iol_trade_stream import (
    FrozenMarketCatalog, IOLTradeStreamPool, MAX_CONNECTIONS, MAX_TRADES, TRADE_EVIDENCE, TRADE_STATUS, WINDOW_BUCKETS, matched_trade,
    trade_match_diagnostic,
)
from rc6_iol_daily_bar import normalization_diagnostic, valid_normalization_diagnostic
from rc6_ppi_shared_feed import (
    NATIVE_RPC_WAIT_SECONDS, ReadOnlyUnixFeedClient, ReadOnlyUnixFeedServer,
    SharedFeedUnavailable, _canonical_bytes, _sha,
)


CONTROL_SCHEMA = "rc6.iol.market-gateway-control.v1"
DATA_SCHEMA = "rc6.iol.market-gateway-receipt.v1"
ROLE_PRIORITIES = {
    "scanner": frozenset({"DISCOVERY", "WARM", "HOT", "STRATEGY_HOT", "OPENED_CRITICAL"}),
    "exit_reader": frozenset({"EXIT_CRITICAL"}),
}
ROLE_ENDPOINTS = {"scanner": frozenset({"asset", "quote", "depth"}),
                  "exit_reader": frozenset({"asset", "depth"})}
EXIT_POLL_SECONDS = DEFAULT_POLICY["budget"]["critical_book_seconds"]
STREAM_PRIORITY_CONSUMERS = ("scanner", "scalping")
REQUEST_FIELDS = {"op", "consumer", "endpoint", "identity", "priority", "session_generation"}
SUBSCRIPTION_FIELDS = {"op", "consumer", "identities", "session_generation"}
RECENT_TRADES_FIELDS = {"op", "consumer", "limit", "session_generation"}
SCALPING_TRADES_FIELDS = {"op", "consumer", "identity", "session_generation"}
TRADE_ACTIVITY_FIELDS = SUBSCRIPTION_FIELDS | {"after", "wait_ms"}
TRADE_ACTIVITY_WAIT_MS = 3500
REFERENCE_FIELDS = {"op", "consumer", "method", "arguments", "session_generation", "allow_renew"}
REFERENCE_METHODS = {
    "collector": frozenset({"get_asset_info", "get_asset_quote", "get_asset_depth", "get_options_chain",
                            "get_caucion_terms", "get_caucion_rate", "get_fci_asset_info", "get_fci_daily_closes",
                            "get_daily_eod_reference"}),
    "health": frozenset({"authenticate", "verify_rest"}),
}
REFERENCE_OPTION_TTL = 120.0
DAILY_ASSET_TTL_SECONDS = 120.0
REFERENCE_OPTION_LIMIT = 1024
SCANNER_ASSET_TTL_SECONDS = 120.0
SCANNER_ASSET_LIMIT = 1024
# FI native books permit 30 seconds from asset to depth. Keep the original
# clocks, reserve one RPC for depth and enforce a stricter bound at completion.
FI_EXIT_ASSET_SECONDS = 20.0
TRADE_COVERAGE_STATES = frozenset({"TRADE_OBSERVED", "IOL_TRADE_SAMPLE_ABSENT", "SUBSCRIPTION_PENDING",
                                   "NOT_READY", "SCOPE_DENIED"})
SALE_BOOK2_FIELDS = {"op", "consumer", "identity", "session_generation", "book1_receipt_sha256",
                     "cutoff_at", "cutoff_monotonic_ns"}
SALE_BOOK_RETENTION = 256
PREPARE_TRADES_LIMIT = MAX_TRADES // 2  # A full batch must fit the 4 KiB IPC request.
RECENT_SCANNER_LIMIT = MAX_CONNECTIONS * MAX_TRADES  # Only a scalar is sent in the request.
RECENT_TRADE_SECONDS = 120
TRADE_POOL_COUNTS = ("catalog_transport_keys", "continuous_desired", "continuous_subscribed",
                     "rotating_desired", "rotating_subscribed", "open_connections",
                     "accepted_trade_frames_total", "accepted_quote_frames_total", "rotating_eligible",
                     "rotating_sweep_acknowledged", "rotating_sweeps_completed",
                     "rotating_last_full_acknowledged", "rotating_last_full_seconds", "rotating_rejected",
                     "protected_desired", "protected_subscribed", "live_candidates", "live_subscribed",
                     "live_eligible", "live_rejected", "ws_resubscriptions",
                     "ws_last_resubscribe_ms", "ws_max_resubscribe_ms",
                     "live_sweep_acknowledged", "live_sweeps_completed", "live_last_full_acknowledged",
                     "live_last_full_seconds", "rotating_sockets", "retained_for_continuity")
TRADE_POOL_STATES = frozenset({"WAITING_FOR_SESSION", "WAITING_FOR_SCANNER", "WAITING_FOR_BEARER",
                               "SUBSCRIBING", "SUBSCRIBED", "DEGRADED"})
TRADE_POOL_REASONS = frozenset({"", "IOL_WS_ROTATION_CAPACITY", "IOL_WS_RATE_LIMITED", "IOL_WS_FORBIDDEN",
                                "IOL_WS_AUTH_REJECTED", "IOL_WS_CONNECTION_FAILED",
                                "IOL_WS_SUBSCRIPTION_REJECTED"})
RECENT_TRADE_ROW = {"identity", "state", "trade_at", "received_at"}
BBO_RANKING_FIELDS = {"quote_at", "spread_bps"}
_REASON = re.compile(r"IOL_[A-Z0-9_]{1,100}\Z")
DAILY_RATE_CAUSES = frozenset({"CIRCUIT_OPEN", "RESERVED_CAPACITY", "MINUTE_BUDGET",
                               "PACING_WAIT", "ADMISSION_RECHECK"})
PROFILE_ENV = "POROTA_RC6_MARKET_PROVIDER"
_IPC_OPERATIONS = frozenset({
    "owner_status", "iol_exit_status", "register_client", "iol_market_read", "iol_scheduled_reference",
    "iol_prepare_trades", "iol_trade_coverage", "iol_recent_trades", "iol_scalping_trades",
    "iol_trade_activity", "iol_native_sale_book2",
})


@lru_cache(maxsize=2048)
def _parse_native_clock_text(value):
    # Cache only the pure parse of a short immutable provider timestamp.
    # Eligibility, causality, freshness and bearer/scope are checked afresh.
    return aware_datetime(value).astimezone(timezone.utc)


def _native_clock(value):
    if type(value) is str and 0 < len(value) <= 64:
        return _parse_native_clock_text(value)
    return aware_datetime(value).astimezone(timezone.utc)


class IOLExitStatusUnavailable(SharedFeedUnavailable):
    """Only a lost local EXIT status probe. No provider read can be in that RPC."""


def _fi_book_rejection(error):
    """Expose a closed vocabulary across IPC, never exception or provider text."""
    nested = error.__cause__
    if isinstance(nested, IOLRestError) and str(nested) in {
            "IOL_BOOK_TWO_SIDED_UNVERIFIED", "IOL_BOOK_BEST_LEVEL_AMBIGUOUS",
            "IOL_MARKET_CLOCK_IN_FUTURE", "IOL_MARKET_CLOCK_UNVERIFIED",
            "IOL_MARKET_IDENTITY_MISMATCH", "IOL_MARKET_CURRENCY_MISMATCH",
            "IOL_MARKET_NUMERIC_UNVERIFIED", "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"}:
        return "IOL_FI_" + str(nested)[4:]
    if str(error) in {"FI_IOL_GATEWAY_BOOK_STALE", "FI_IOL_GATEWAY_BOOK_CROSSED",
                      "FI_IOL_GATEWAY_BOOK_CAPTURE_CLOCK_UNVERIFIED", "FI_IOL_GATEWAY_BOOK_ASSET_MISMATCH",
                      "FI_IOL_GATEWAY_BOOK_OVERSIZE", "FI_IOL_GATEWAY_BOOK_DEPTH_OR_CLOCK_UNVERIFIED"}:
        return str(error).replace("FI_IOL_GATEWAY_", "IOL_FI_")
    return "IOL_FI_BOOK_RECEIPT_UNVERIFIED"


FI_STALE_SCHEMA = "rc6.fi-exit-stale-book.v1"
FI_STALE_STATE = "IOL_FI_BOOK_STALE"
FI_STALE_CLOCKS = ("provider_at", "received_at", "asset_at", "request_at")
FI_STALE_FIELDS = frozenset((*FI_STALE_CLOCKS, "raw_depth_sha256"))


def _fi_stale_digest(generation, consumer, endpoint, identity, state, evidence):
    """A diagnostic only, bound to the existing authenticated Gateway peer.

    This cannot be a native book receipt: no prices, quantity, paper authority,
    or executable payload are included. Unknown/malformed diagnostics vanish.
    """
    if (consumer != "exit_reader" or endpoint != "depth" or state != FI_STALE_STATE
            or not isinstance(identity, (tuple, list)) or len(identity) != 5
            or identity[1] not in FIXED_INCOME_FAMILIES
            or not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{64}", generation)
            or not isinstance(evidence, dict) or set(evidence) != FI_STALE_FIELDS
            or not isinstance(evidence["raw_depth_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", evidence["raw_depth_sha256"])):
        return None
    try:
        clocks = []
        for field in FI_STALE_CLOCKS:
            stamp = evidence[field]
            if (type(stamp) is not str or len(stamp) > 32
                    or aware_datetime(stamp).astimezone(timezone.utc).isoformat() != stamp):
                return None
            clocks.append(utc_microseconds(stamp))
        provider, received, asset, request = clocks
    except (ValueError, TypeError, OverflowError):
        return None
    if (received - provider <= MAX_BOOK_AGE_SECONDS * 1_000_000
            or not 0 <= received - asset <= 30_000_000 or request > received):
        return None
    return _sha({"schema": FI_STALE_SCHEMA, "provider": SOURCE, "session_generation": generation,
                 "consumer": consumer, "endpoint": endpoint, "identity": list(identity),
                 "state": state, "evidence": evidence})


def fi_stale_event_suffix(error, identity):
    """Persist a bounded proof into the already existing EXIT_BOOK_ERROR event."""
    if not isinstance(error, IOLRestError) or str(error) != FI_STALE_STATE:
        return ""
    receipt = getattr(error, "fi_stale_receipt", None)
    if not isinstance(receipt, dict) or set(receipt) != {"generation", "proof_sha256", "evidence"}:
        return ""
    generation, evidence = receipt["generation"], receipt["evidence"]
    proof = _fi_stale_digest(generation, "exit_reader", "depth", identity, FI_STALE_STATE, evidence)
    if not proof or proof != receipt["proof_sha256"]:
        return ""
    provider, received, _, requested = (utc_microseconds(evidence[field]) for field in FI_STALE_CLOCKS)
    return (f";fi_stale_schema={FI_STALE_SCHEMA};fi_generation={generation};fi_rejection_sha256={proof}"
            + "".join(f";fi_{field}={evidence[field]}" for field in FI_STALE_CLOCKS)
            + f";fi_depth_sha256={evidence['raw_depth_sha256']}"
            + f";fi_age_us={received-provider};fi_age_at_request_us={requested-provider}")


def _venue_rejection_digest(generation, consumer, endpoint, identity, state, evidence):
    if (consumer != "scanner" or endpoint != "asset" or not isinstance(identity, (tuple, list)) or len(identity) != 5
            or identity[1] not in EQUITY_FAMILIES or identity[2] != "BYMA"
            or not isinstance(evidence, dict)
            or not isinstance(evidence.get("asset_sha256"), str)
            or not re.fullmatch("[a-f0-9]{64}", evidence["asset_sha256"])):
        return None
    if state == ETF_QUANTITY_ERROR:
        return etf_quantity_digest(generation, identity, evidence)
    if state == "IOL_LOCAL_ETF_UNIT_UNVERIFIED":
        from rc6_etf_native_paper_model import exact_variant
        if (not exact_variant(tuple(identity))
                or set(evidence) != {"unit_field", "unit_state", "term", "asset_at", "asset_sha256"}
                or evidence["unit_field"] != "units_per_lot" or evidence["term"] != identity[4]
                or evidence["unit_state"] not in ("MISSING", "CONFLICT_OR_INVALID")):
            return None
    elif (state != "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED" or identity[3] not in ("USD_MEP", "USD_CCL")
            or set(evidence) != {"venue_field", "venue_reason", "asset_at", "asset_sha256"}
            or evidence["venue_field"] != ("dollar" if identity[3] == "USD_MEP" else "cable")
            or evidence["venue_reason"] not in ("LINKS_ABSENT", "LINKS_INVALID", "LINK_MISSING",
                                                 "LINK_MISMATCH", "LINK_DUPLICATE")):
        return None
    try:
        if datetime.fromisoformat(evidence["asset_at"]).tzinfo is None:
            return None
    except (TypeError, ValueError):
        return None
    return _sha({"provider": SOURCE, "session_generation": generation, "consumer": consumer,
                 "endpoint": endpoint, "identity": list(identity), "state": state, "scanner_evidence": evidence})


def _normalization_proof(generation, consumer, method, arguments, state, diagnostic):
    return {"provider": SOURCE, "session_generation": generation, "consumer": consumer,
            "method": method, "arguments": arguments, "state": state,
            "normalization_diagnostic": diagnostic}


def iol_primary_enabled():
    provider = os.getenv(PROFILE_ENV, "PPI")
    if provider not in {"PPI", "IOL_REST"}:
        raise ValueError("RC6_MARKET_PROVIDER_INVALID")
    return provider == "IOL_REST"


def iol_gateway_socket_path(database):
    # The observer's existing private tmpfs is also shared by its scanner, EXIT and exec jobs.
    # Its socket, lifetime lease and OAuth state must stay off the dashboard's data volume.
    workspace = sha256(os.fsencode(Path(database).resolve())).hexdigest()[:24]
    return Path("/tmp") / f"porota-iol-{workspace}" / "market.sock"


def iol_gateway_identities(keys, *, daily_reference=False):
    """Use exact local keys only as a read scope, not as provider attestations."""
    scoped = set()
    for key in keys:
        try:
            scoped.add(_identity(key, daily_reference=daily_reference))
        except ValueError:
            continue
    return frozenset(scoped)


def iol_gateway_reader_needs_reattach(error):
    return isinstance(error, SharedFeedUnavailable) or (
        isinstance(error, IOLRestError) and str(error) in {
            "IOL_GATEWAY_OWNER_CHANGED", "IOL_GATEWAY_OWNER_NOT_PINNED",
            "IOL_GATEWAY_UNREGISTERED_CLIENT",
        })


def _identity(value, *, daily_reference=False):
    # Scope refreshes validate thousands of exact native tuples. Avoid a
    # generator per key without skipping any coordinate or changing the
    # original validation of tuple/list subclasses or malformed inputs.
    if type(value) is tuple or type(value) is list:
        if len(value) != 5:
            raise ValueError("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED")
        symbol, family, market, currency, term = value
        if (type(symbol) is not str or type(family) is not str or type(market) is not str
                or type(currency) is not str or type(term) is not str):
            raise ValueError("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED")
    else:
        if (not isinstance(value, (tuple, list)) or len(value) != 5
                or any(type(part) is not str for part in value)):
            raise ValueError("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED")
        symbol, family, market, currency, term = value
    # Index closes have no scanner, depth, stream or settlement authority.
    if (daily_reference and family == "INDICES" and market == "BYMA"
            and SYMBOL.fullmatch(symbol) and currency in ("ARS", "USD") and term in TERMS):
        return tuple(value)
    if (not SYMBOL.fullmatch(symbol) or family not in SPOT or market not in MARKETS
            or currency not in {"ARS", "USD", "USD_MEP", "USD_CCL"} or term not in TERMS
            or (currency in {"USD_MEP", "USD_CCL"} and (market != "BYMA" or family == "OPCIONES"))):
        raise ValueError("IOL_GATEWAY_EXACT_IDENTITY_UNSUPPORTED")
    return tuple(value)


def _reference_arguments(role, method, arguments):
    if (type(role) is not str or role not in REFERENCE_METHODS or type(method) is not str
            or method not in REFERENCE_METHODS[role] or not isinstance(arguments, dict)
            or any(type(value) is not str for value in arguments.values())):
        raise IOLRestError("IOL_GATEWAY_REFERENCE_METHOD_DENIED")
    fields = set(arguments)
    if role == "health" and not fields:
        return {}
    if method in {"get_fci_asset_info", "get_fci_daily_closes"} and fields == {"symbol", "market"}:
        if arguments["market"] == "BCBA" and SYMBOL.fullmatch(arguments["symbol"]):
            return dict(arguments)
    if method == "get_fci_daily_closes" and fields == {"symbol", "market", "valuation_date"}:
        try:
            day = date.fromisoformat(arguments["valuation_date"])
        except ValueError:
            day = None
        if (arguments["market"] == "BCBA" and SYMBOL.fullmatch(arguments["symbol"])
                and day is not None and day.isoformat() == arguments["valuation_date"]):
            return dict(arguments)
    if method == "get_daily_eod_reference" and fields == {"symbol", "market", "session"}:
        try:
            session = date.fromisoformat(arguments["session"])
        except ValueError:
            session = None
        if (SYMBOL.fullmatch(arguments["symbol"]) and arguments["market"] in MARKETS.values()
                and session is not None and session.isoformat() == arguments["session"]):
            return dict(arguments)
    repo_fields = {"currency", "caucion_type"}
    if (method == "get_caucion_terms" and fields == repo_fields
            or method == "get_caucion_rate" and fields == repo_fields | {"term_days"}):
        if (arguments["currency"] in ("ARS", "USD") and arguments["caucion_type"] == "colocadora"
                and re.fullmatch(r"[1-9][0-9]{0,2}", arguments.get("term_days", "1"))):
            return dict(arguments)
    if (method == "get_asset_info" and fields == {"symbol", "market"}
            or method in ("get_asset_quote", "get_asset_depth") and fields == {"symbol", "market", "term"}
            or method == "get_options_chain" and fields in ({"symbol"}, {"symbol", "market"})):
        symbol, market = arguments["symbol"].upper(), arguments.get("market", "BCBA").upper()
        canonical = {"symbol": symbol, "market": market}
        if SYMBOL.fullmatch(symbol) and market in MARKETS.values():
            if method not in ("get_asset_quote", "get_asset_depth"):
                return canonical
            term = arguments["term"].upper()
            if term in TERMS.values():
                return {**canonical, "term": term}
    raise IOLRestError("IOL_GATEWAY_REFERENCE_ARGUMENTS_DENIED")


@dataclass(frozen=True)
class _CatalogScope:
    allowed: dict
    reference_allowed: frozenset
    verified_t1: frozenset
    reference_symbols: dict
    stream_keys: dict
    stream_identities: dict
    exit_round_calls: int
    planned_exit_calls: int
    opened: tuple
    opened_digest: str
    revision: str
    daily_only: frozenset
    daily_symbols: dict
    state: str = "CURRENT"


@dataclass(frozen=True)
class _ScannerWireReservation:
    identity: tuple[str, ...]
    pending_calls: int
    expires_at: float


@dataclass(frozen=True)
class _AssetReceipt:
    payload: dict
    received_at: datetime
    expires_at: float
    bearer_sha256: bytes
    bearer_renew_at: float


def _nominal_exit(consumer, priority, identity):
    return (consumer == "exit_reader" and priority == "EXIT_CRITICAL"
            and identity[1] in FIXED_INCOME_FAMILIES and identity[2:] == ("BYMA", "ARS", "A-24HS"))


@dataclass(frozen=True)
class _FIExitAsset:
    fields: tuple
    received_at: datetime
    received_tick: float
    scope: _CatalogScope
    binding: tuple
    book_sha256: str = ""

    @property
    def payload(self):
        return dict(self.fields)


def exit_wire_demand(open_count):
    """Budget the physical worst case, even when equity metadata is cached."""
    read_count = len(ROLE_ENDPOINTS["exit_reader"])
    return read_count * max(1, open_count * ceil(60 / EXIT_POLL_SECONDS))


def exit_scope_digest(opened):
    """Bind the wire plan to every exit traversal, including duplicate positions."""
    return _sha(sorted(opened))


def scanner_exit_budget(positions, metrics):
    """Accept the owner's cache allowance only for the exact current portfolio."""
    fields = ("symbol", "asset_class", "market", "currency", "settlement")
    try:
        identity_digest = exit_scope_digest([_identity(tuple(p[field] for field in fields)) for p in positions])
    except (KeyError, ValueError, TypeError, IndexError, IOLRestError):
        identity_digest = None
    return _scoped_exit_budget(len(positions), identity_digest, metrics)


def _scoped_exit_budget(count, identity_digest, metrics):
    """Use one complete, identity-bound EXIT plan for scanner and AUTO demand."""
    full = exit_wire_demand(count)
    metrics = metrics if isinstance(metrics, dict) else {}
    planned = metrics.get("planned_exit_calls_per_minute")
    fallback = max(full, planned) if type(planned) is int else full
    proof = metrics.get("exit_wire_plan")
    if (not isinstance(proof, dict) or metrics.get("provider") != "IOL_REST"
            or metrics.get("authenticated") is not True or metrics.get("catalog_scope_state") != "CURRENT"
            or type(planned) is not int or full != planned
            or type(proof.get("position_count")) is not int or proof["position_count"] != count
            or type(proof.get("uncached_calls")) is not int or proof["uncached_calls"] != full):
        return fallback, None
    protected = proof.get("protected_calls")
    # Each position still requires every book plus at least one cold asset.
    minimum = (1 + ceil(60 / EXIT_POLL_SECONDS)) * count if count else full
    if type(protected) is not int or not minimum <= protected <= full:
        return fallback, None
    if identity_digest is None or proof.get("scope_sha256") != identity_digest:
        return fallback, None
    return protected, {"exit_scope_sha256": identity_digest, "uncached_exit_calls": full}


class IOLMarketGateway(ReadOnlyUnixFeedServer):
    """Keep the REST session and budget in the owner, one endpoint per demand."""

    control_schema = CONTROL_SCHEMA

    def __init__(self, rest, *, allowed, socket_path, supervisor_pid, clock=None, trade_stream=None,
                 opened=(), scheduled_references=False, reference_allowed=None, verified_t1=(),
                 collector_slots_per_minute=0, daily_only=(), live_candidates=()):
        if (not isinstance(rest, IOLRestReadOnly) or not isinstance(rest.governor, RateGovernor)
                or rest.governor.max_wait_seconds is None
                or rest.governor.max_wait_seconds >= NATIVE_RPC_WAIT_SECONDS):
            raise ValueError("IOL_GATEWAY_BOUNDED_WIRE_BUDGET_REQUIRED")
        rest.governor.policy.validate()
        if type(collector_slots_per_minute) is not int or collector_slots_per_minute < 0:
            raise ValueError("IOL_GATEWAY_COLLECTOR_BUDGET_INVALID")
        self._rest = rest
        self._scheduled_references = scheduled_references
        self._collector_slots_per_minute = collector_slots_per_minute if scheduled_references else 0
        self._reference_options = {}
        self._reference_fund_asset = None
        self._pending_daily_asset = None
        self._reference_repo_terms = {}
        self._scope = None
        # Configured only by the runtime's verified catalogue owner. Test
        # gateways that supply their own explicit scopes retain their original
        # behavior. The callback cannot grant authority or widen role scope.
        self.scope_refresh_on_demand = None
        self._scope_lock = Lock()
        self._live_candidates = frozenset()
        self._last_scanner_attempts = {}
        self._last_scanner_books = {}
        self._last_unfunded_trade = {}
        self._assets = {}
        # Separate from equity receipts. FI must never discount the wire plan.
        self._fi_exit_assets = {}
        self._fi_assets = {}
        self._scanner_asset_reuses = 0
        self._exit_asset_reuses = 0
        self._scanner_wire = None
        self.trade_stream = trade_stream
        self.refresh_scope(allowed, opened=opened, reference_allowed=reference_allowed,
                           verified_t1=verified_t1, daily_only=daily_only, live_candidates=live_candidates)
        # The effective rate can change within the minute. Expire by native
        # attempt time so a previous rate cannot evict still-active EXIT reads.
        self._wire = deque()
        self._wire_lock = Lock()
        self._ipc_lock = Lock()
        self._peer_closed = Counter()
        self._peer_closed_max_ms = {}
        self._ipc_cost = {}  # fixed operation vocabulary, no request bodies
        self._wire_consumer = None
        self._fi_exit_books = deque(maxlen=SALE_BOOK_RETENTION)
        self._fi_exit_books_lock = Lock()
        rest.wire_observer = self._record_wire
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._generation = token_hex(32)
        super().__init__(None, socket_path=socket_path, supervisor_pid=supervisor_pid,
                         native_acquirer=self._capture, owner_status=partial(self._status, include_coverage=True))

    @property
    def allowed(self):
        return self._scope.allowed

    def refresh_scope(self, allowed, *, opened=(), reference_allowed=None, verified_t1=(), daily_only=(),
                      live_candidates=()):
        if set(allowed) != set(ROLE_PRIORITIES):
            raise ValueError("IOL_GATEWAY_ROLE_SCOPE_REQUIRED")
        # The normal selector supplies the same exact scanner inventory to
        # both roles, then adds independent EXIT positions. Do not validate
        # that very same iterable twice. Distinct inputs retain their full
        # validation path, and ranks cannot widen the scope.
        scanner_keys, exit_keys = allowed["scanner"], allowed["exit_reader"]
        scanner = frozenset(_identity(key) for key in scanner_keys)
        scoped = {"scanner": scanner,
                  "exit_reader": scanner if exit_keys is scanner_keys and
                  type(scanner_keys) in (tuple, list, set, frozenset) else
                  frozenset(_identity(key) for key in exit_keys)}
        # Ranking information only. It can neither extend the read scope nor resolve a collision.
        live_candidates = scoped["scanner"].intersection(map(_identity, live_candidates))
        opened = tuple(sorted(_identity(key) for key in opened))
        scoped["exit_reader"] |= frozenset(opened)
        references = scoped["scanner"] if reference_allowed is None else frozenset(
            _identity(key, daily_reference=True) for key in reference_allowed)
        daily_only = frozenset(_identity(key,daily_reference=True) for key in daily_only)
        verified_t1 = frozenset(k for k in references.intersection(verified_t1) if k[1] in SPOT)
        exit_round_calls = len(ROLE_ENDPOINTS["exit_reader"]) * max(1, len(opened))
        planned_exit_calls = exit_wire_demand(len(opened))
        previous = self._scope
        if (previous is not None and previous.allowed == scoped
                and previous.reference_allowed == references and previous.verified_t1 == verified_t1
                and previous.opened == opened and previous.daily_only == daily_only):
            with self._scope_lock:
                if previous.state != "CURRENT":
                    self._scope = replace(previous, state="CURRENT")
                    self._retire_scope_receipts()
                # A ranking refresh must not invalidate in-flight EXIT and daily reads.
                self._live_candidates = live_candidates
                self._sync_trade_catalog()
            return
        by_transport = defaultdict(list)
        for key in scoped["scanner"]:
            try:
                by_transport[iol_trade_stream_key(key)].append(key)
            except IOLRestError:
                continue
        reference_symbols = defaultdict(list)
        for key in references:
            reference_symbols[(key[0], MARKETS[key[2]])].append(key)
        daily_symbols = defaultdict(list)
        for key in daily_only:
            daily_symbols[(key[0], MARKETS[key[2]])].append(key)
        # A shadow-only identity never changes a live reference.
        daily_symbols.update(reference_symbols)
        stream_identities = FrozenMarketCatalog({transport: keys[0] for transport, keys in by_transport.items()
                                                 if len(keys) == 1})
        stream_keys = {identity: transport for transport, identity in stream_identities.items()}
        opened_digest = exit_scope_digest(opened)
        revision = _sha({"allowed": {role: sorted(keys) for role, keys in scoped.items()},
                         "references": sorted(references), "verified_t1": sorted(verified_t1),
                         "daily_only": sorted(daily_only),
                         "planned_exit_calls": planned_exit_calls, "opened_digest": opened_digest})
        with self._scope_lock:
            self._scope = _CatalogScope(scoped, references, verified_t1, dict(reference_symbols), stream_keys, stream_identities,
                                        exit_round_calls, planned_exit_calls, opened, opened_digest, revision,
                                        daily_only, dict(daily_symbols))
            self._live_candidates = live_candidates
            self._retire_scope_receipts()
            if previous is not None and self.trade_stream is not None:
                retired = {key for key, identity in previous.stream_identities.items()
                           if stream_identities.get(key) != identity}
                if retired:
                    self.trade_stream.retire(retired)
                for identity in previous.stream_keys.keys() - stream_keys.keys():
                    self._last_scanner_attempts.pop(identity, None)
                    self._last_scanner_books.pop(identity, None)
                    self._last_unfunded_trade.pop(identity, None)
            self._sync_trade_catalog()

    def _sync_trade_catalog(self):
        schedule = getattr(self.trade_stream, "sync_market_catalog", None)
        if callable(schedule):
            scope = self._scope
            schedule(scope.stream_identities,
                     opened=(scope.stream_keys[k] for k in scope.opened if k in scope.stream_keys),
                     live_candidates=(scope.stream_keys[k] for k in self._live_candidates if k in scope.stream_keys))
            depth = getattr(self.trade_stream, "depth_shadow", None)
            if depth is not None:
                # stream_keys excludes ambiguous symbol/venue/term bindings.
                depth.track({scope.stream_keys[k]: k for k in scope.opened if k in scope.stream_keys})
            return
        sync = getattr(self.trade_stream, "sync_catalog", None)
        if callable(sync):
            sync(self._scope.stream_identities)

    def _require_fresh_scope(self, *, existing_exit=False):
        if existing_exit:
            # EXIT never waits for this extra refresh. Preserve the original
            # exact-key LAST_VERIFIED fallback and the existing independent
            # provider book/clock/role proofs. No new scope can be inferred.
            return
        refresh = getattr(self, "scope_refresh_on_demand", None)
        if refresh is not None and refresh() is not True:
            raise IOLRestError("IOL_GATEWAY_CATALOG_SCOPE_UNVERIFIED")

    @staticmethod
    def _reference_scope_required(consumer, method):
        # Explicit finite allowlist of scope-free operations. Their separate
        # native identity, term/valuation, OAuth and wire guards still apply.
        # A new/unrecognised route must not silently bypass scope validation.
        return (consumer, method) not in {
            ("health", "authenticate"),
            ("collector", "get_fci_asset_info"),
            ("collector", "get_fci_daily_closes"),
            ("collector", "get_caucion_terms"),
            ("collector", "get_caucion_rate"),
        }

    def _scope_demand_precheck(self, consumer, method, arguments, *, refresh=True):
        # Standalone gateways retain the original explicit provided scopes.
        # Real runtime with a lazy catalogue owner may attempt rehydration
        # only after role, generation and request shape checks, in an eligible
        # calendar window. This check grants no read authority: the exact
        # scope and wire guards still execute at native start.
        if getattr(self, "scope_refresh_on_demand", None) is None or consumer == "exit_reader":
            return
        if arguments is None and method == "stream":
            # Stream control is valid during verified PREOPEN too; the
            # transport's own active predicate still defers subscriptions.
            from co_market_sessions_hf6 import byma_paper_spot_phase
            if byma_paper_spot_phase(self._clock()) not in {"PREOPEN", "OPEN"}:
                raise IOLRestError("IOL_GATEWAY_MARKET_WINDOW_CLOSED", failure_class="WIRE_WINDOW")
        else:
            self._require_read_window(consumer, method, arguments, precheck_only=True)
        if refresh and (arguments is None or self._reference_scope_required(consumer, method)):
            self._require_fresh_scope()

    def _retire_scope_receipts(self):
        # Caller holds _scope_lock and has changed the scope pointer. Never
        # retain an old complete catalogue in the bounded daily/EXIT caches.
        # An independent fresh FI asset may still bind its later native
        # depth; remove its scope-only reuse candidate, not the raw receipt.
        # A previously reused asset, however, must fail closed on retirement.
        self._pending_daily_asset = None
        self._assets.clear()
        self._fi_exit_assets.clear()
        for consumer, entry in tuple(self._fi_assets.items()):
            candidate = entry[3]
            if candidate is not None:
                if candidate.book_sha256:
                    self._fi_assets.pop(consumer, None)
                else:
                    self._fi_assets[consumer] = (*entry[:3], None)

    def note_scope_refresh_failed(self):
        with self._scope_lock:
            self._scope = replace(self._scope, state="LAST_VERIFIED")
            self._retire_scope_receipts()

    def _exit_wire_plan(self, scope):
        """Fund every depth read and a full cold round. Credit only unexpired EXIT metadata."""
        planned = scope.planned_exit_calls
        bearer = self._rest.stream_bearer() if scope.opened and scope.state == "CURRENT" else None
        if bearer is None:
            return planned
        governor = self._rest.governor
        now = governor.clock()
        bearer_hash = sha256(bearer.encode()).digest()
        renew_at = self._rest.active["renew_at"]
        bearer_seconds = renew_at - self._rest.clock()
        with self._scope_lock:
            if scope is not self._scope or now < governor.open_until:
                return planned
            for key in scope.opened:
                entry = self._assets.get(("exit_reader", key))
                if (entry is None or entry.bearer_sha256 != bearer_hash
                        or entry.bearer_renew_at != renew_at):
                    continue
                remaining = min(60, entry.expires_at - now, bearer_seconds)
                # One cold asset call per traversal remains reserved even when
                # its metadata covers all twelve books in the rolling minute.
                planned -= max(0, ceil(remaining / EXIT_POLL_SECONDS) - 1)
        return planned

    def _wire_reserves(self, scope, planned):
        governor = self._rest.governor
        capacity = governor.capacity_per_minute
        now = governor.clock()
        with self._wire_lock:
            spent = sum(consumer == "exit_reader" and endpoint != "oauth" and 0 <= now - started < 60
                        for started, _, consumer, endpoint, _, _ in self._wire)
        reserved = max(scope.exit_round_calls, planned - spent)
        # At the AUTO backoff floor there is no room for a separate AUTH
        # reservation. An open position still needs the only physical turn;
        # EXIT can use it to authenticate if required. Otherwise an ordinary
        # read from a previously funded batch could starve the exit reader.
        if capacity == 1 and scope.opened:
            return 1, 0
        return min(capacity - 1, reserved), int(capacity > 1)

    def _shared_entry_reserves(self, exit_reserve, auth_reserve):
        """Partition demand within the same moving window while the spot cycle runs."""
        governor = self._rest.governor
        entry_slots = max(0, governor.capacity_per_minute - exit_reserve - auth_reserve)
        collector_slots = min(self._collector_slots_per_minute,
                              max(0, entry_slots - len(ROLE_ENDPOINTS["scanner"])))
        if not collector_slots or not byma_paper_spot_open(self._clock()):
            return 0, 0, 0
        now = governor.clock()
        with self._wire_lock:
            used = Counter(consumer if endpoint != "oauth" else "oauth"
                           for started, _, consumer, endpoint, _, _ in self._wire if 0 <= now - started < 60)
        used_outside_entries = sum(used.values()) - used["scanner"] - used["collector"]
        return (collector_slots, max(0, collector_slots - used["collector"]),
                max(0, entry_slots - collector_slots - used["scanner"] - used_outside_entries))

    def _observe_disconnected_peer(self, operation, elapsed_ms):
        # A fixed vocabulary bounds memory. Never store the request or peer.
        if type(operation) is not str or operation not in _IPC_OPERATIONS:
            operation = "other"
        with self._ipc_lock:
            self._peer_closed[operation] += 1
            self._peer_closed_max_ms[operation] = max(elapsed_ms, self._peer_closed_max_ms.get(operation, 0))
            count = self._peer_closed[operation]
        if count & (count - 1) == 0:
            logging.getLogger(__name__).warning(
                "IOL_IPC_PEER_CLOSED op=%s elapsed_ms=%d count=%d", operation, elapsed_ms, count)

    def _owner_identity(self):
        return {"state": "OPEN", "provider": "IOL_REST", "wire_budget_attached": True,
                "owner_pid": os.getpid(), "session_generation": self._generation,
                "authenticated": self._rest.session_current}

    def _status(self, *, include_coverage=False):
        scope = self._scope
        planned = self._exit_wire_plan(scope)
        exit_reserve, auth_reserve = self._wire_reserves(scope, planned)
        budget = self._rest.governor.snapshot(reserved_exit=exit_reserve, reserved_auth=auth_reserve)
        collector_slots, collector_left, _ = self._shared_entry_reserves(exit_reserve, auth_reserve)
        if collector_slots:
            budget.update(collector_slots_per_minute=collector_slots,
                          available_scanner=max(0, budget["available_non_exit"] - collector_left))
        coverage = self._trade_pool_metrics() if include_coverage else None
        if include_coverage and isinstance(self.trade_stream, IOLTradeStreamPool):
            # Same rule as IOLTradeStreamPool.state. The counts and state must
            # describe one set of current ACKs, without reacquiring every lock.
            stream_state = ("SUBSCRIBED" if coverage["continuous_subscribed"] or coverage["rotating_subscribed"]
                            else coverage["pool_state"])
        else:
            stream_state = self.trade_stream.state if self.trade_stream else "NOT_CONFIGURED"
        return {**self._owner_identity(),
                **({"trade_coverage": coverage} if include_coverage else {}),
                "trade_stream_configured": self.trade_stream is not None,
                "trade_stream_state": stream_state,
                "wire_attempts": self._rest.governor.calls_total,
                "rate_limited_attempts": self._rest.governor.calls_429,
                "catalog_scope_state": scope.state, "catalog_scope_revision": scope.revision,
                **({"catalog_projection_mode": self.catalog_projection_mode}
                   if getattr(self, "catalog_projection_mode", None) in
                   {"DORMANT_EXIT_ONLY", "FULL"} else {}),
                "planned_exit_calls_per_minute": scope.planned_exit_calls,
                "exit_wire_plan": {"scope_sha256": scope.opened_digest, "position_count": len(scope.opened),
                                   "uncached_calls": scope.planned_exit_calls, "protected_calls": planned},
                "wire_budget": budget}

    def _record_wire(self, endpoint, started, ended, status, body_bytes):
        with self._wire_lock:
            attempt_at = self._rest.governor.last
            while self._wire and attempt_at - self._wire[0][0] >= 60:
                self._wire.popleft()
            self._wire.append((attempt_at, ended - started, self._wire_consumer,
                               endpoint, status, body_bytes))

    def _wire_usage(self):
        now = self._rest.governor.clock()
        with self._wire_lock:
            recent = [row for row in self._wire if 0 <= now - row[0] < 60]
        results = Counter(f"{consumer}/{endpoint}/{status}" for
                          _, _, consumer, endpoint, status, _ in recent)
        # Percentile work stays bounded even when the effective rate grows.
        # HTTP counts, reserves and bytes above/below still use every attempt.
        sample_size = min(1024, len(recent))
        sample = [recent[((2*i + 1) * len(recent)) // (2*sample_size)] for i in range(sample_size)]
        latencies = sorted(row[1] for row in sample)
        by_route = {}
        for _, duration, consumer, endpoint, _, _ in sample:
            by_route.setdefault(f"{consumer}/{endpoint}", []).append(duration)
        for route, durations in by_route.items():
            durations.sort()
            by_route[route] = {"n": len(durations), **{
                f"p{p}": round(1000 * durations[ceil(p * len(durations) / 100) - 1], 2) for p in (50, 95)}}
        return {
            "attempts_last_second": sum(now - row[0] < 1 for row in recent),
            "attempts_last_minute": len(recent),
            "http_results": dict(results),
            "response_body_bytes_read": sum(row[5] or 0 for row in recent),
            "latency_sample_count": sample_size,
            "latency_by_route_ms": by_route,
            "scanner_asset_reuses_total": self._scanner_asset_reuses,
            "exit_asset_reuses_total": self._exit_asset_reuses,
            "latency_ms_p50": round(1000 * latencies[ceil(.5 * len(latencies)) - 1], 2) if latencies else None,
            "latency_ms_p95": round(1000 * latencies[ceil(.95 * len(latencies)) - 1], 2) if latencies else None,
        }

    def _response(self, state, *, wire_calls=0, **fields):
        return {"schema": DATA_SCHEMA, **self._status(), "state": state,
                "wire_calls": wire_calls, "paper_ready": False, "order_route": "NOT_PRESENT", **fields}

    def _trade_pool_metrics(self):
        metrics_reader = getattr(self.trade_stream, "coverage_metrics", None)
        if not callable(metrics_reader):
            return {}
        metrics = metrics_reader(include_keys=False)
        result = {key: metrics[key] for key in TRADE_POOL_COUNTS
                  if type(metrics.get(key)) is int and metrics[key] >= 0}
        for field, allowed in (("pool_state", TRADE_POOL_STATES), ("degradation_reason", TRADE_POOL_REASONS)):
            value = metrics.get(field)
            result[field] = value if type(value) is str and value in allowed else "NO_VERIFICADO"
        timing = getattr(self.trade_stream, "trade_latency", None)
        if callable(timing):
            result["trade_latency"] = timing()
        depth = getattr(self.trade_stream, "depth_shadow", None)
        if depth is not None:
            result["depth_shadow"] = depth.metrics()
        return result

    def _reference_permitted(self, peer_pid):
        # The reference job runs inside the observer namespace through the verified scheduler.
        # Reference jobs have no access to supervisor registration or operational market RPCs.
        return (self._scheduled_references and self.process_starttime(peer_pid) is not None
                and self._supervisor_starttime is not None
                and self.process_starttime(self._supervisor_pid) == self._supervisor_starttime)

    def _require_read_window(self, consumer, method, arguments, oauth=False, *, precheck_only=False):
        """Re-evaluate the owner's clock and exact current scope at each native start.

        Private precheck_only is for scheduler admission before catalogue
        refresh. It is never used by the native wire guard or as a scope proof.
        """
        now = self._clock()
        if consumer == "collector" and method == "get_daily_eod_reference":
            from rc6_iol_daily_eod import latest_complete_session
            if not precheck_only:
                scope = self._scope
                keys = scope.daily_symbols.get((arguments["symbol"], arguments["market"]), ())
                if scope.state != "CURRENT" or len({(key[1], key[3]) for key in keys}) != 1:
                    raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
            try:
                complete = latest_complete_session(now, arguments["market"])
            except (KeyError, TypeError, ValueError, OSError) as exc:
                raise IOLRestError("IOL_DAILY_VALUATION_CALENDAR_UNVERIFIED", failure_class="WIRE_WINDOW") from exc
            if complete is None or arguments["session"] != complete.isoformat():
                raise IOLRestError("IOL_DAILY_SESSION_NOT_COMPLETE", failure_class="WIRE_WINDOW")
            return
        if consumer == "collector" and method in {"get_fci_asset_info", "get_fci_daily_closes"}:
            # A completed daily NAV has its own valuation session. It does not
            # need an open spot book; the existing owner still enforces auth,
            # wire reservations, exact native identity and bounded history.
            from rc6_fund_nav_history import required_valuation_date, valuation_complete
            try:
                required_valuation_date(now)
                exact = arguments.get("valuation_date")
                completed = not exact or valuation_complete(date.fromisoformat(exact), now)
            except (KeyError, TypeError, ValueError, OSError) as exc:
                raise IOLRestError("IOL_FUND_VALUATION_CALENDAR_UNVERIFIED", failure_class="WIRE_WINDOW") from exc
            if method == "get_fci_daily_closes" and not completed:
                raise IOLRestError("IOL_FUND_VALUATION_DAY_NOT_COMPLETE", failure_class="WIRE_WINDOW")
            return
        if consumer == "health":
            # This role only authenticates or performs the explicit release probe.
            # Normal late reference collection already prohibits a new grant.
            if oauth and exact_t1_observation_phase(now) == "LATE_T1":
                raise IOLRestError("IOL_REST_AUTH_ON_HOLD", failure_class="WIRE_WINDOW")
            return
        if is_operational_market_window(now):
            return
        if consumer != "collector" or not exact_t1_observation_phase(now):
            raise IOLRestError("IOL_GATEWAY_MARKET_WINDOW_CLOSED", failure_class="WIRE_WINDOW")
        if oauth:
            raise IOLRestError("IOL_REST_AUTH_ON_HOLD", failure_class="WIRE_WINDOW")
        if method in {"get_asset_quote", "get_asset_depth", "get_asset_info"} and arguments.get("term", "T1") == "T1":
            if precheck_only:
                # Eligible method/window only. The unique, provider-attested
                # T+1 key is still required at the actual native wire start.
                return
            scope = self._scope
            keys = [key for key in scope.reference_symbols.get((arguments["symbol"], arguments["market"]), ())
                    if key[4] == "A-24HS"]
            if scope.state == "CURRENT" and len(keys) == 1 and keys[0] in scope.verified_t1:
                _, family, market, _, settlement = keys[0]
                if is_verified_t1_reference_window(now, family=family, market=market,
                                                   settlement=settlement, settlement_source="PPI_FIELD"):
                    return keys[0]
        raise IOLRestError("IOL_GATEWAY_LATE_REFERENCE_SCOPE_DENIED", failure_class="WIRE_WINDOW")

    def _read_reference(self, method, arguments, exact_key=None):
        if method in REFERENCE_METHODS["health"]:
            self._rest.authenticate()
            if method == "authenticate":
                return {"result": "AUTHENTICATED"}
            if ("GD30", "BONOS", "BYMA", "ARS", "A-24HS") not in self._scope.reference_allowed:
                raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
            asset = self._rest.call("get_asset_info", {"symbol": "GD30", "market": "BCBA"})
            if (asset.get("type"), asset.get("currency"), asset.get("term")) != ("BONOS", "ARS", "T1"):
                raise IOLRestError("IOL_REST_REFERENCE_IDENTITY_UNVERIFIED")
            return {"result": "REFERENCE_GD30_VERIFIED"}
        if method.startswith("get_caucion_"):
            currency = arguments["currency"]
            if method == "get_caucion_terms":
                terms = self._rest._repo_terms(currency)
                self._reference_repo_terms[currency] = (terms, time.monotonic() + REFERENCE_OPTION_TTL)
                return {"term_days": sorted(terms)}
            terms, expires = self._reference_repo_terms.get(currency, ({}, 0))
            days = int(arguments["term_days"])
            if expires <= time.monotonic() or days not in terms:
                raise IOLRestError("IOL_GATEWAY_REPO_TERM_UNVERIFIED")
            diagnostic = {}
            rate = self._rest._repo_quote(currency, days, terms[days], diagnostic=diagnostic)
            return {"rate": rate, **diagnostic}
        symbol, market = arguments["symbol"], arguments["market"]
        if method == "get_daily_eod_reference":
            from rc6_iol_daily_eod import market_capture, read_session_envelope
            scope = self._scope
            keys = scope.daily_symbols.get((symbol, market), ())
            if scope.state != "CURRENT" or len({(key[1], key[3]) for key in keys}) != 1:
                raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
            # If AUTO spacing exceeds the wire wait bound, restarting with the
            # asset on every tick would never reach /bars. Keep at most one
            # interrupted operation, only in this owner, for the exact session.
            session = date.fromisoformat(arguments["session"])
            key = (symbol, market, session)
            pending = self._pending_daily_asset
            governor = self._rest.governor
            partial = None
            if pending is not None and pending[0] is scope and pending[1] == key:
                self._pending_daily_asset = None
                saved = pending[2]
                bearer = self._rest.stream_bearer()
                if (bearer and saved.expires_at > governor.clock()
                        and saved.bearer_renew_at == self._rest.active["renew_at"]
                        and saved.bearer_sha256 == sha256(bearer.encode()).digest()):
                    partial = saved
            def daily_read(stage, read, *args):
                # OAuth can fail inside either call. Only a confirmed market
                # request on this exact owner scope can identify a missing
                # asset or history endpoint.
                before = self._rest.wire_attempts - self._rest.oauth_attempts
                try:
                    return read(*args)
                except IOLRestError as exc:
                    if (exc.status_code == 404 and str(exc) == "IOL_REST_HTTP_ERROR"
                            and self._rest.wire_attempts - self._rest.oauth_attempts == before + 1
                            and self._scope is scope):
                        raise IOLRestError(f"IOL_EOD_{stage}_NOT_FOUND", status_code=404,
                                           retry_after=exc.retry_after) from exc
                    raise

            asset = partial.payload if partial else daily_read(
                "ASSET", self._rest.call, "get_asset_info", {"symbol": symbol, "market": market})
            try:
                validate_asset_identity(asset, keys[0])
            except IOLRestError as exc:
                # EOD persists a reason code, not the scanner's rejection
                # payload. Distinguish currency conflicts from missing links.
                if str(exc) == "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED":
                    venue = {"USD_MEP": "MEP", "USD_CCL": "CCL"}.get(keys[0][3])
                    evidence = getattr(exc, "scanner_evidence", {})
                    cause = evidence.get("venue_reason")
                    if asset.get("currency") not in ("USD", keys[0][3]):
                        raise IOLRestError("IOL_ASSET_CURRENCY_UNVERIFIED") from exc
                    if venue and cause in ("LINKS_ABSENT", "LINKS_INVALID", "LINK_MISSING",
                                          "LINK_MISMATCH", "LINK_DUPLICATE"):
                        raise IOLRestError(f"IOL_EOD_{venue}_{cause}") from exc
                raise
            # The provider can spell LETRAS as Letras. Only bind the type
            # after the native identity matched the unique catalog family.
            received = partial.received_at if partial else aware_datetime(self._clock())
            bearer = self._rest.stream_bearer()
            if not partial and bearer:
                partial = _AssetReceipt(asset, received, governor.clock() + DAILY_ASSET_TTL_SECONDS,
                                        sha256(bearer.encode()).digest(), self._rest.active["renew_at"])
            try:
                raw = daily_read("BARS", read_session_envelope, self._rest, symbol, market, session)
            except CircuitOpenError as exc:
                with self._scope_lock:
                    if partial and scope is self._scope and partial.expires_at > governor.clock():
                        self._pending_daily_asset = (scope, key, partial)
                        exc.daily_asset_pending = True
                raise
            if scope is not self._scope:
                raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
            asset = {**asset, "type": keys[0][1], "observed_at": received.isoformat()}
            try:
                # A qualified dollar venue must retain its link to the USD
                # response. Native same-currency bars have no settlement key.
                if asset["currency"] != keys[0][3]:
                    return market_capture(asset, raw, session, received_at=self._clock(), identity=keys[0])
                return market_capture(asset, raw, session, received_at=self._clock())
            except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
                raise IOLRestError("IOL_EOD_DAILY_BARS_UNVERIFIED",
                    normalization_diagnostic=normalization_diagnostic(raw, str(exc))) from exc
        if method == "get_fci_asset_info":
            self._reference_fund_asset = None
            try:
                asset = self._rest.call("get_asset_info", arguments)
            except IOLRestError as exc:
                if exc.status_code == 404:
                    raise IOLRestError("IOL_FUND_SYMBOL_NOT_FOUND", status_code=404) from exc
                raise
            if ((asset.get("symbol"), asset.get("market"), asset.get("type")) != (symbol, market, "FCI")
                    or asset.get("currency") not in {"ARS", "USD", "USD_MEP", "USD_CCL"}):
                raise IOLRestError("IOL_FUND_ASSET_IDENTITY_MISMATCH")
            self._reference_fund_asset = asset, time.monotonic() + REFERENCE_OPTION_TTL
            return asset
        if method == "get_fci_daily_closes":
            from rc6_fund_nav_history import market_capture
            pinned, self._reference_fund_asset = self._reference_fund_asset, None
            at = aware_datetime(self._clock())
            if not pinned or pinned[1] <= time.monotonic():
                raise IOLRestError("IOL_FUND_DAILY_ASSET_RECEIPT_REQUIRED")
            asset = pinned[0]
            if (asset["symbol"], asset["market"]) != (symbol, market):
                raise IOLRestError("IOL_FUND_DAILY_ASSET_IDENTITY_MISMATCH")
            end = (date.fromisoformat(arguments["valuation_date"]) if "valuation_date" in arguments
                   else at.astimezone(TZ).date() - timedelta(days=1))
            start = end if "valuation_date" in arguments else end - timedelta(days=9)
            try:
                raw = self._rest.read_daily_bars(symbol, market, start, end)
            except IOLRestError as exc:
                if exc.status_code == 404:
                    raise IOLRestError("IOL_FUND_HISTORY_ENDPOINT_NOT_FOUND", status_code=404) from exc
                if str(exc) == "IOL_REST_HISTORICAL_IDENTITY_MISMATCH":
                    raise IOLRestError("IOL_FUND_DAILY_BARS_IDENTITY_MISMATCH",
                        normalization_diagnostic=exc.normalization_diagnostic) from exc
                raise
            try:
                return market_capture(asset, raw, start, end, received_at=self._clock())
            except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
                if str(exc) in {"FCI_DAILY_HISTORY_IDENTITY_MISMATCH", "FCI_DAILY_BAR_IDENTITY_MISMATCH"}:
                    raise IOLRestError("IOL_FUND_DAILY_BARS_IDENTITY_MISMATCH",
                        normalization_diagnostic=normalization_diagnostic(raw, str(exc))) from exc
                raise IOLRestError("IOL_FUND_DAILY_BARS_UNVERIFIED",
                    normalization_diagnostic=normalization_diagnostic(raw, str(exc))) from exc
        keys = tuple(k for k in self._scope.reference_symbols.get((symbol, market), ()) if k[1] in SPOT)
        if method in ("get_asset_quote", "get_asset_depth"):
            matches = [key for key in keys if TERMS[key[4]] == arguments["term"]]
            if len(matches) != 1:
                raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
            term, currency = arguments["term"], matches[0][3]
            if method == "get_asset_depth":
                return self._rest._quote_depth(symbol, market, term, currency)
            quote = self._rest._quote(symbol, market, term, include_depth=False)
            if quote.get("currency") != currency:
                raise IOLRestError("IOL_REST_QUOTE_IDENTITY_UNVERIFIED")
            return quote
        if method == "get_asset_info":
            if not keys and self._reference_options.get((symbol, market), 0) <= time.monotonic():
                raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
            asset = self._rest.call(method, arguments)
            if exact_key is not None:
                validate_asset_identity(asset, exact_key)
            return asset
        if not any(key[1] in BYMA_OPTION_REFERENCE_LOTS and key[2] == "BYMA" for key in keys):
            raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
        chain = self._rest.call(method, arguments)
        expires = time.monotonic() + REFERENCE_OPTION_TTL
        for row in chain["options"][:REFERENCE_OPTION_LIMIT]:
            self._reference_options[(row["symbol"], market)] = expires
        while len(self._reference_options) > REFERENCE_OPTION_LIMIT:
            self._reference_options.pop(next(iter(self._reference_options)))
        return chain

    def _cached_asset(self, consumer, identity, scope):
        """Reuse each role's original exact-key receipt within its verified bearer and catalog."""
        bearer = self._rest.stream_bearer()
        if bearer is None:
            return None
        governor = self._rest.governor
        now = governor.clock()
        with self._scope_lock:
            entry = self._assets.get((consumer, identity))
            if (entry is not None and scope is self._scope
                    and governor.open_until <= now < entry.expires_at
                    and entry.bearer_renew_at == self._rest.active["renew_at"]
                    and entry.bearer_sha256 == sha256(bearer.encode()).digest()):
                return entry
        return None

    def _fi_exit_binding(self, scope, identity, peer_pid):
        governor = self._rest.governor
        bearer = self._rest.stream_bearer()
        if (not bearer or scope is not self._scope or scope.state != "CURRENT"
                or identity not in scope.opened or governor.clock() < governor.open_until):
            return None
        return (self._generation, peer_pid, identity, sha256(bearer.encode()).digest(),
                self._rest.active["renew_at"], governor.open_until)

    def _fi_exit_current(self, asset, identity, peer_pid, *, reserve=0):
        limit = FI_EXIT_ASSET_SECONDS - reserve
        return (asset.binding == self._fi_exit_binding(asset.scope, identity, peer_pid)
                and 0 <= self._rest.governor.clock() - asset.received_tick < limit
                and 0 <= (aware_datetime(self._clock()) - asset.received_at).total_seconds() < limit)

    def _fi_exit_candidate(self, scope, identity, peer_pid, payload, received, tick):
        binding = self._fi_exit_binding(scope, identity, peer_pid)
        if binding is None or payload.get("term") not in (None, TERMS[identity[4]]):
            return None
        validate_asset_identity(payload, identity)
        # Keep only scalar metadata, including all original family labels and
        # the provider's unit if published. Never retain quote or depth data.
        fields = tuple((key, payload[key]) for key in (
            "symbol", "market", "currency", "type", "asset_type", "provider_asset_type",
            "units_per_lot", "term") if key in payload)
        if any(value is not None and type(value) not in (str, int, float) for _, value in fields):
            return None
        return _FIExitAsset(fields, received, tick, scope, binding)

    def _matched_quote_trade(self, key, payload, received, started, preceding, *, clocks=None,
                             match_window=None):
        window_end, events, window_status = match_window or (None, (), "NOT_ELIGIBLE")
        latest, hold = window_end if window_end is not None else self.trade_stream.observation(key)
        if clocks is not None:
            for name, sample in (("before", preceding), ("after", latest)):
                if not isinstance(sample, dict) or sample.get("transport_key") != list(key):
                    continue
                for field in ("trade_at", "received_at"):
                    try:
                        clocks[f"{name}_{field}"] = aware_datetime(sample[field]).isoformat()
                    except (KeyError, TypeError, ValueError, OverflowError):
                        pass
            if started is not None:
                clocks["quote_started_at"] = started.isoformat()
            clocks["quote_received_at"] = received.isoformat()
        if matched_trade(latest, payload, received):
            return latest, ""
        # A newer trade can reach the stream while this REST quote is in
        # flight. Use the preceding exact match only within the same session.
        prior_time = matched_trade(preceding, payload, received)
        if prior_time and isinstance(latest, dict):
            session = preceding.get("stream_session")
            try:
                if (session and session == latest.get("stream_session")
                        and preceding.get("transport_key") == latest.get("transport_key") == list(key)
                        and aware_datetime(prior_time) < aware_datetime(latest["trade_at"])
                        and aware_datetime(preceding["received_at"]) <= started
                        < aware_datetime(latest["received_at"]) <= received):
                    return preceding, ""
            except (KeyError, ValueError, TypeError):
                pass
        # Several trades can cross one REST request. Only recover a unique
        # exact intermediate event observed during this RPC, in the same
        # subscription as both bookends. No network retry or price-only match.
        history_diagnostic = ("NOT_ELIGIBLE" if window_status == "COMPLETE" else window_status)
        if (window_status == "COMPLETE" and window_end is not None
                and started is not None and isinstance(preceding, dict)
                and isinstance(latest, dict) and not hold):
            try:
                session = preceding["stream_session"]
                if (session and session == latest["stream_session"]
                        and preceding["transport_key"] == latest["transport_key"] == list(key)
                        and aware_datetime(preceding["received_at"]) <= started
                        < aware_datetime(latest["received_at"]) <= received):
                    # Count every exact competing observation in the complete
                    # captured window BEFORE checking whether its clocks
                    # qualify for intermediate recovery. A print tied to a
                    # bookend, stale source or start clock can still make the
                    # REST price/quantity ambiguous. Filtering it out first
                    # would manufacture uniqueness for another print.
                    candidates = [row for row in events
                        if matched_trade(row, payload, received)
                        and row.get("transport_key") == list(key) and row.get("stream_session") == session]
                    if len(candidates) == 1:
                        row = candidates[0]
                        if (started < aware_datetime(row["received_at"]) <= aware_datetime(latest["received_at"])
                                and aware_datetime(preceding["trade_at"]) < aware_datetime(row["trade_at"])
                                < aware_datetime(latest["trade_at"])
                                and (received - aware_datetime(row["trade_at"])).total_seconds() <= RECENT_TRADE_SECONDS):
                            return row, ""
                        history_diagnostic = "UNVERIFIED"
                    else:
                        history_diagnostic = "MULTIPLE" if candidates else "NONE"
            except (KeyError, ValueError, TypeError, OverflowError):
                history_diagnostic = "UNVERIFIED"
        if clocks is not None:
            for name, sample in (("before", preceding), ("after", latest)):
                clocks.update({f"{name}_match_{field}": result for field, result in
                               trade_match_diagnostic(sample, payload, received, key).items()})
            clocks["match_history"] = history_diagnostic
        return None, hold or "IOL_TRADE_QUOTE_MISMATCH"

    def _capture(self, *, endpoint, identity, priority, consumer, peer_pid, arguments=None, allow_renew=True,
                 prior_fi_book=None):
        reference = arguments is not None
        if reference:
            if not self._reference_permitted(peer_pid):
                return self._response("IOL_GATEWAY_UNREGISTERED_CLIENT")
        else:
            if not self._role_permitted(consumer, peer_pid):
                return self._response("IOL_GATEWAY_UNREGISTERED_CLIENT")
        # Native router queue wait cannot turn a previously verified quiet
        # scope into unconditional read authority. Recheck immediately before
        # any wire work without holding the scope lock across the callback.
        try:
            self._scope_demand_precheck(consumer, endpoint, arguments)
        except IOLRestError as exc:
            return self._response(str(exc))
        scope = self._scope
        if not reference and identity not in scope.allowed[consumer]:
            return self._response("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
        governor = self._rest.governor
        before = self._rest.wire_attempts
        oauth_before = self._rest.oauth_attempts

        def wire_response(state, **fields):
            if reference:
                fields["oauth_wire_calls"] = self._rest.oauth_attempts - oauth_before
            return self._response(state, wire_calls=self._rest.wire_attempts - before, **fields)

        self._wire_consumer = consumer
        exit_reserve, auth_reserve = self._wire_reserves(scope, self._exit_wire_plan(scope))
        _, collector_left, scanner_left = self._shared_entry_reserves(exit_reserve, auth_reserve)
        if priority == "EXIT_CRITICAL":
            exit_reserve = 0
        self._rest.wire_reserve = exit_reserve + auth_reserve
        self._rest.oauth_wire_reserve = exit_reserve
        # All native reads run in the same owner thread. A scanner observation
        # spans more than one RPC, so keep the budget for its remaining reads.
        reservation = self._scanner_wire
        if reservation is not None and (governor.clock() >= reservation.expires_at
                                        or reservation.identity not in scope.allowed["scanner"]):
            self._scanner_wire = reservation = None
        if consumer == "scanner":
            self._scanner_wire = None
            self._rest.wire_reserve += collector_left
        elif consumer == "collector":
            self._rest.wire_reserve += max(scanner_left, reservation.pending_calls if reservation else 0)
        original_renew = self._rest.allow_renew
        captured_book_ns = None
        match_capture = None
        match_source = None
        try:
            self._rest.wire_guard = partial(self._require_read_window, consumer, endpoint, arguments)
            exact_key = self._rest.wire_guard(False)
            if reference:
                phase = exact_t1_observation_phase(self._clock())
                hold_renew = exact_key is not None or (consumer == "health" and phase == "LATE_T1")
                self._rest.allow_renew = original_renew and allow_renew and not hold_renew
                payload = self._read_reference(endpoint, arguments, exact_key)
                body = {"consumer": consumer, "method": endpoint, "arguments": arguments,
                        "received_at": aware_datetime(self._clock()).isoformat(), "payload": payload}
                if len(_canonical_bytes(body)) > 120_000:
                    raise IOLRestError("IOL_GATEWAY_REFERENCE_PAYLOAD_OVERSIZE")
                proof = {"provider": SOURCE, "session_generation": self._generation, **body}
                return wire_response("OK", receipt_sha256=_sha(proof), **body)
            fixed_income = identity[1] in FIXED_INCOME_FAMILIES
            nominal_exit = _nominal_exit(consumer, priority, identity)
            if fixed_income and endpoint == "asset":
                self._fi_assets.pop(consumer, None)
            trade_key = None
            preceding = None
            quote_started = None
            if endpoint == "quote" and self.trade_stream is not None:
                with self._scope_lock:
                    trade_key = self._scope.stream_keys.get(identity)
                    if trade_key is not None:
                        self.trade_stream.want(trade_key)
                if trade_key is not None:
                    # Atomically start a lossless capture before issuing the
                    # Current RPC. Strategy buckets are never intermediate evidence.
                    match_source = self.trade_stream
                    start_match = getattr(match_source, "start_quote_match", None)
                    if callable(start_match) and callable(getattr(match_source, "finish_quote_match", None)):
                        preceding, match_capture, quote_started = start_match(trade_key, clock=self._clock)
                    if match_capture is None:
                        preceding, _ = match_source.observation(trade_key)
                        quote_started = aware_datetime(self._clock())
            reusable = (consumer in ROLE_ENDPOINTS and endpoint == "asset"
                        and identity[1] in EQUITY_FAMILIES and scope.state == "CURRENT")
            asset = self._cached_asset(consumer, identity, scope) if reusable else None
            if nominal_exit and endpoint == "asset":
                # Consume once. Only a validated, freshly read depth may rearm
                # this entry, and the reader must confirm the resulting book.
                with self._scope_lock:
                    previous = self._fi_exit_assets.pop(identity, None)
                if (previous is not None and previous.book_sha256 == prior_fi_book
                        and self._fi_exit_current(previous, identity, peer_pid, reserve=NATIVE_RPC_WAIT_SECONDS)):
                    validate_asset_identity(previous.payload, identity)
                    asset = previous
            if consumer == "scanner" and endpoint == "asset":
                needed = len(ROLE_ENDPOINTS["scanner"]) - int(asset is not None)
                budget = governor.snapshot(reserved_exit=exit_reserve, reserved_auth=auth_reserve)
                if budget["available_non_exit"] - collector_left < needed:
                    return self._response("IOL_GATEWAY_RATE_HOLD")
            depth_request_at = None
            if asset is None:
                if fixed_income and consumer == "exit_reader" and endpoint == "depth":
                    depth_request_at = aware_datetime(self._clock()).astimezone(timezone.utc).isoformat()
                payload = read_iol_market_payload(self._rest, endpoint, identity)
                received = aware_datetime(self._clock()).astimezone(timezone.utc)
                if nominal_exit and endpoint == "asset":
                    received_tick = governor.clock()
            else:
                payload, received = asset.payload, asset.received_at
            received_ns = time.monotonic_ns()
            if not isinstance(payload, dict):
                raise ValueError("IOL_GATEWAY_MARKET_PAYLOAD_INVALID")
            if endpoint == "depth" and consumer == "exit_reader" and scope is self._scope:
                compare = getattr(self.trade_stream, "compare_exit_depth", None)
                if callable(compare):
                    try:
                        if identity[3] in ("USD_MEP", "USD_CCL"):
                            # Use only the matching EXIT receipt from the same
                            # scope. No new request, cache refresh or pop.
                            prior = self._fi_assets.get(consumer) if fixed_income else None
                            cached = None if fixed_income else self._cached_asset(consumer, identity, scope)
                            bound_asset = (prior[1] if prior and prior[0] == identity else
                                           cached.payload if cached is not None else None)
                            if scope is self._scope:
                                compare(identity, payload, received, asset=bound_asset)
                        else:
                            compare(identity, payload, received)
                    except Exception:
                        # A diagnostic must never suppress the native sale witness.
                        pass
            if endpoint == "quote":
                payload = dict(payload)
                payload.pop(TRADE_EVIDENCE, None)
                payload.pop(TRADE_STATUS, None)
                payload.pop("gateway_match_clocks", None)
                if self.trade_stream is not None:
                    clocks = {}
                    evidence, hold = None, "IOL_TRADE_STREAM_NOT_READY"
                    match_window = None
                    if match_capture is not None:
                        match_window = match_source.finish_quote_match(match_capture, received=received)
                        match_capture = None
                        if scope is not self._scope:
                            match_window = (None, (), "UNVERIFIED")
                    if (trade_key is not None and match_source is self.trade_stream
                            and self._scope.stream_keys.get(identity) == trade_key):
                        evidence, hold = self._matched_quote_trade(
                            trade_key, payload, received, quote_started, preceding, clocks=clocks,
                            match_window=match_window)
                    if evidence is not None:
                        payload[TRADE_EVIDENCE] = {**evidence, "identity": list(identity),
                                                   "gateway_generation": self._generation,
                                                   "quote_received_at": received.isoformat()}
                    else:
                        payload[TRADE_STATUS] = hold
                        if clocks:
                            payload["gateway_match_clocks"] = clocks
            body = {"endpoint": endpoint, "identity": list(identity),
                    "received_at": received.isoformat(), "payload": payload}
            if asset is not None:
                body["asset_reused"] = True
            if len(_canonical_bytes(body)) > 120_000:
                raise ValueError("IOL_GATEWAY_MARKET_PAYLOAD_INVALID")
            if reusable and asset is None:
                try:
                    validate_asset_identity(payload, identity)
                except IOLRestError as exc:
                    if consumer == "scanner" and str(exc) in (
                            "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED", "IOL_LOCAL_ETF_UNIT_UNVERIFIED", ETF_QUANTITY_ERROR):
                        evidence = {**exc.scanner_evidence, "asset_at": received.isoformat(),
                                    "asset_sha256": _sha(payload)}
                        proof = _venue_rejection_digest(self._generation, consumer, endpoint, identity,
                                                        str(exc), evidence)
                        if proof:
                            return wire_response(str(exc), scanner_evidence=evidence, scanner_evidence_sha256=proof)
                    raise
                bearer = self._rest.stream_bearer()
                with self._scope_lock:
                    if bearer is not None and scope is self._scope:
                        cache_key = consumer, identity
                        self._assets.pop(cache_key, None)
                        self._assets[cache_key] = _AssetReceipt(
                            payload, received, governor.clock() + SCANNER_ASSET_TTL_SECONDS,
                            sha256(bearer.encode()).digest(), self._rest.active["renew_at"])
                        if len(self._assets) > SCANNER_ASSET_LIMIT:
                            self._assets.pop(next(iter(self._assets)))
            proof = {"provider": "IOL_REST", "session_generation": self._generation, **body}
            fields = {}
            if fixed_income and endpoint == "asset":
                candidate = None
                if nominal_exit:
                    candidate = asset or self._fi_exit_candidate(
                        scope, identity, peer_pid, payload, received, received_tick)
                with self._scope_lock:
                    if candidate is not None and candidate.scope is not self._scope:
                        if candidate.book_sha256:
                            raise IOLRestError("IOL_FI_EXIT_ASSET_EXPIRED")
                        candidate = None
                    self._fi_assets[consumer] = (identity, payload, received.isoformat(), candidate)
            if fixed_income and endpoint == "depth":
                asset_entry = self._fi_assets.pop(consumer, None)
                if asset_entry is None or asset_entry[0] != identity:
                    raise IOLRestError("IOL_FI_BOOK_ASSET_CAPTURE_MISSING")
                try:
                    receipt = create_iol_book(
                        identity, asset=asset_entry[1], asset_at=asset_entry[2], depth=payload,
                        depth_at=received.isoformat(), depth_monotonic_ns=received_ns,
                        generation=self._generation, consumer=consumer, depth_sha256=_sha(payload))
                except (KeyError, ValueError, TypeError, IOLRestError) as exc:
                    state = _fi_book_rejection(exc)
                    evidence = getattr(exc, "fi_stale_evidence", None)
                    if isinstance(evidence, dict) and depth_request_at is not None:
                        evidence = {**evidence, "request_at": depth_request_at}
                        witness = _fi_stale_digest(self._generation, consumer, endpoint, identity, state, evidence)
                        if witness:
                            return wire_response(state, http_status=None, retry_after_seconds=None,
                                                 fi_stale_evidence=evidence, fi_stale_evidence_sha256=witness)
                    raise IOLRestError(state) from exc
                fields["native_book"] = receipt
                if len(_canonical_bytes({**body, **fields})) > 126_000:
                    raise IOLRestError("IOL_FI_BOOK_RECEIPT_OVERSIZE")
                if consumer == "exit_reader":
                    candidate = asset_entry[3]
                    if candidate is not None:
                        with self._scope_lock:
                            if self._fi_exit_current(candidate, identity, peer_pid):
                                self._fi_exit_assets[identity] = replace(
                                    candidate, book_sha256=receipt["receipt_sha256"])
                            elif candidate.book_sha256:
                                raise IOLRestError("IOL_FI_EXIT_ASSET_EXPIRED")
                    with self._fi_exit_books_lock:
                        self._fi_exit_books.append(receipt)
            if endpoint == "depth":
                captured_book_ns = received_ns
            if asset is not None:
                self._scanner_asset_reuses += int(consumer == "scanner")
                self._exit_asset_reuses += int(consumer == "exit_reader")
            if consumer == "scanner" and endpoint == "asset":
                self._scanner_wire = _ScannerWireReservation(
                    identity, len(ROLE_ENDPOINTS["scanner"]) - 1, governor.clock() + NATIVE_RPC_WAIT_SECONDS)
            elif (consumer == "scanner" and endpoint == "quote" and reservation is not None
                  and reservation.identity == identity):
                self._scanner_wire = replace(
                    reservation, pending_calls=1, expires_at=governor.clock() + NATIVE_RPC_WAIT_SECONDS)
            return wire_response("OK", receipt_sha256=_sha(proof), **body, **fields)
        except CircuitOpenError as exc:
            if consumer == "collector" and endpoint == "get_daily_eod_reference":
                return wire_response("IOL_GATEWAY_RATE_HOLD", rate_cause=exc.rate_cause,
                                     daily_asset_pending=getattr(exc, "daily_asset_pending", False))
            return wire_response("IOL_GATEWAY_RATE_HOLD")
        except IOLRestError as exc:
            state = str(exc)
            status = exc.status_code if type(exc.status_code) is int else None
            if status == 404 and state == "IOL_REST_HTTP_ERROR":
                state = "IOL_HTTP_404_" + endpoint.upper()
            retry = exc.retry_after if type(exc.retry_after) is int and exc.retry_after >= 0 else None
            diagnostics = {}
            value = exc.normalization_diagnostic
            if (reference and endpoint in {"get_fci_daily_closes", "get_daily_eod_reference"}
                    and valid_normalization_diagnostic(value)):
                diagnostics = {"normalization_diagnostic": value,
                    "normalization_diagnostic_sha256": _sha(_normalization_proof(
                        self._generation, consumer, endpoint, arguments, state, value))}
            return wire_response(state if _REASON.fullmatch(state) else "IOL_GATEWAY_READ_FAILED",
                                 http_status=status, retry_after_seconds=retry, **diagnostics)
        except (ValueError, TypeError, OSError):
            return wire_response("IOL_GATEWAY_MARKET_PAYLOAD_INVALID")
        finally:
            if match_capture is not None:
                match_source.finish_quote_match(match_capture)
            if consumer == "exit_reader" and endpoint == "depth":
                self._fi_assets.pop(consumer, None)
            # An asset rejection consumed a turn too. Do not charge an OAuth-only
            # failure, cache hit or a reservation denied before the wire.
            if (consumer == "scanner" and endpoint in ROLE_ENDPOINTS["scanner"]
                    and self._rest.wire_attempts - before > self._rest.oauth_attempts - oauth_before):
                with self._scope_lock:
                    if identity in self._scope.stream_keys:
                        self._last_scanner_attempts[identity] = time.monotonic_ns()
                        if captured_book_ns is not None:
                            self._last_scanner_books[identity] = captured_book_ns
            self._rest.allow_renew = original_renew
            self._rest.wire_guard = None
            self._rest.wire_reserve = self._rest.oauth_wire_reserve = 0
            self._wire_consumer = None

    def _first_sale_book2(self, request, peer_pid):
        """Read the first later retained EXIT book from the pinned owner."""
        from rc6_fixed_income_sale_authority import SALE_FAMILIES

        if set(request) != SALE_BOOK2_FIELDS or request["consumer"] != "exit_reader":
            return self._response("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        if peer_pid is None or not self._role_permitted("exit_reader", peer_pid):
            return self._response("IOL_GATEWAY_UNREGISTERED_CLIENT")
        if request["session_generation"] != self._generation:
            return self._response("IOL_FI_BOOK2_SESSION_CHANGED")
        try:
            self._require_fresh_scope(existing_exit=True)
        except IOLRestError as exc:
            return self._response(str(exc))
        try:
            identity = _identity(request["identity"])
            cutoff_at = aware_datetime(request["cutoff_at"])
            cutoff_ns, book1_sha = request["cutoff_monotonic_ns"], request["book1_receipt_sha256"]
            if (identity[1] not in SALE_FAMILIES or identity not in self.allowed["exit_reader"]
                    or type(cutoff_ns) is not int or not 0 < cutoff_ns <= time.monotonic_ns()
                    or cutoff_at > aware_datetime(self._clock())
                    or not isinstance(book1_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", book1_sha)):
                raise ValueError("IOL_FI_BOOK2_SCOPE_UNVERIFIED")
        except (TypeError, ValueError, OverflowError):
            return self._response("IOL_FI_BOOK2_SCOPE_UNVERIFIED")
        found_book1 = False
        with self._fi_exit_books_lock:
            for book in self._fi_exit_books:
                if book["identity"] != list(identity):
                    continue
                if not found_book1:
                    found_book1 = book["receipt_sha256"] == book1_sha
                    continue
                if (book["receive_monotonic_ns"] > cutoff_ns
                        and aware_datetime(book["received_at_utc"]) > cutoff_at
                        and aware_datetime(book["depth"]["last_updated"]) > cutoff_at):
                    return self._response("OK", receipt=book)
        return self._response("IOL_FI_BOOK2_NOT_YET_CAPTURED" if found_book1
                              else "IOL_FI_BOOK1_NOT_RETAINED")

    def _validate_trade_request(self, request, peer_pid, fields, *, consumers=("scanner",)):
        if set(request) != fields or request["consumer"] not in consumers:
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        if peer_pid is None or not self._role_permitted(request["consumer"], peer_pid):
            raise IOLRestError("IOL_GATEWAY_UNREGISTERED_CLIENT")
        if request["session_generation"] != self._generation:
            raise IOLRestError("IOL_GATEWAY_OWNER_CHANGED")

    def _trade_request(self, request, peer_pid):
        self._validate_trade_request(request, peer_pid, SUBSCRIPTION_FIELDS)
        items = request["identities"]
        if not isinstance(items, list) or not 0 < len(items) <= PREPARE_TRADES_LIMIT:
            raise IOLRestError("IOL_GATEWAY_SUBSCRIPTION_LIMIT")
        try:
            identities = tuple(map(_identity, items))
        except ValueError as exc:
            raise IOLRestError("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED") from exc
        self._scope_demand_precheck(request["consumer"], "stream", None)
        return identities

    def _prepare_trades(self, identities):
        with self._scope_lock:
            stream_keys = self._scope.stream_keys
            keys = tuple(dict.fromkeys(stream_keys[identity] for identity in identities if identity in stream_keys))
            if not keys:
                error = "IOL_GATEWAY_IDENTITY_SCOPE_DENIED"
            elif self.trade_stream is None:
                error = "IOL_TRADE_STREAM_NOT_READY"
            else:
                error = None
                self.trade_stream.want_many(keys)
        # Status measures the protected EXIT budget under this same lock.
        if error:
            return self._response(error)
        return self._response("OK", scheduled_subscriptions=len(keys))

    def _trade_coverage(self, identities):
        states = {"IOL_TRADE_SUBSCRIPTION_PENDING": "SUBSCRIPTION_PENDING",
                  "IOL_TRADE_SAMPLE_ABSENT": "IOL_TRADE_SAMPLE_ABSENT"}
        observations = []
        scope = self._scope
        for identity in identities:
            key = scope.stream_keys.get(identity)
            row = {"identity": list(identity)}
            if identity not in scope.allowed["scanner"]:
                state = "SCOPE_DENIED"
            elif self.trade_stream is None or key is None:
                state = "NOT_READY"
            else:
                sample, hold = self.trade_stream.observation(key)
                if isinstance(sample, dict) and sample.get("transport_key") == list(key):
                    try:
                        row["trade_at"] = aware_datetime(sample.get("trade_at")).isoformat()
                    except (TypeError, ValueError, OverflowError):
                        pass
                state = "TRADE_OBSERVED" if "trade_at" in row else states.get(hold, "NOT_READY")
            observations.append({**row, "state": state})
        proof = {"provider": SOURCE, "session_generation": self._generation, "observations": observations}
        return self._response("OK", observations=observations, receipt_sha256=_sha(proof))

    def _recent_trades(self, request, peer_pid):
        self._validate_trade_request(request, peer_pid, RECENT_TRADES_FIELDS,
                                     consumers=STREAM_PRIORITY_CONSUMERS)
        limit = request["limit"]
        ceiling = MAX_TRADES if request["consumer"] == "scalping" else RECENT_SCANNER_LIMIT
        if type(limit) is not int or not 0 < limit <= ceiling:
            raise IOLRestError("IOL_GATEWAY_SUBSCRIPTION_LIMIT")
        self._scope_demand_precheck(request["consumer"], "stream", None)
        recent = getattr(self.trade_stream, "recent_trades", None)
        observations = {}
        native_spans = set()
        with self._scope_lock:
            scope = self._scope
            if scope.state != "CURRENT":
                raise IOLRestError("IOL_GATEWAY_CATALOG_SCOPE_UNVERIFIED")
            samples = recent() if callable(recent) else ()
            checked_at = aware_datetime(self._clock())
            for key, sample in samples:
                identity = scope.stream_identities.get(key)
                if identity is None or not isinstance(sample, dict) or sample.get("transport_key") != list(key):
                    continue
                if request["consumer"] == "scalping" and identity[1] not in EQUITY_FAMILIES:
                    continue
                try:
                    trade_at = _native_clock(sample.get("trade_at"))
                    received_at = _native_clock(sample.get("received_at"))
                except (ValueError, TypeError, OverflowError):
                    continue
                if (not trade_at <= received_at <= checked_at
                        or (checked_at - trade_at).total_seconds() > RECENT_TRADE_SECONDS):
                    continue
                if identity not in observations or trade_at > observations[identity][0]:
                    observations[identity] = (trade_at, received_at, self._bbo_ranking(sample, checked_at))
                    if identity[1] in EQUITY_FAMILIES and sample.get("scalping_span") is True:
                        native_spans.add(identity)
                    else:
                        native_spans.discard(identity)
            recent_book_floor = time.monotonic_ns() - RECENT_TRADE_SECONDS * 10**9
            scalping = request["consumer"] == "scalping"
            ranking = {
                identity: (scalping and identity not in native_spans,
                           scalping and self._last_scanner_books.get(identity, 0) < recent_book_floor,
                           max(self._last_scanner_books.get(identity, 0),
                               self._last_scanner_attempts.get(identity, 0)),
                           bbo.get("spread_bps", inf),
                           -trade_at.timestamp(), identity)
                for identity, (trade_at, _, bbo) in observations.items()
            }
            ordered = sorted(observations, key=ranking.get)
            if not scalping:
                # Keep an opportunity for each family even if the IPC envelope
                # fills with equities. This must not depend on optional sector
                # hints. T/Q is a reason to seek the REST pair, not proof of a book.
                if self._live_candidates:
                    ordered.sort(key=lambda k: (k not in scope.opened,
                        k in self._last_scanner_attempts and self._last_scanner_attempts[k] >= recent_book_floor,
                        k not in self._live_candidates, not observations[k][2]))
                else:
                    ordered.sort(key=lambda k: k not in scope.opened)
                family_seen = set()
                first, rest = [], []
                for key in ordered:
                    if key in scope.opened or key[1] not in family_seen:
                        first.append(key)
                    else:
                        rest.append(key)
                    if key not in scope.opened:
                        family_seen.add(key[1])
                ordered = first + rest
            if not scalping and native_spans:
                # Reuse one normal confirmation slot for a mature stream
                # window. Keep the original ordering for the rest of the scan.
                next_window = min(native_spans, key=ranking.get)
                ordered.remove(next_window)
                ordered.insert(0 if next_window in scope.opened else
                               sum(key in scope.opened for key in ordered), next_window)
        rows = [{"identity": list(identity), "state": "TRADE_OBSERVED",
                 "trade_at": observations[identity][0].isoformat(),
                 "received_at": observations[identity][1].isoformat(), **observations[identity][2],
                 **({"scalping_span": True} if identity in native_spans else {})}
                for identity in ordered[:limit]]
        result = self._response("OK", limit=limit, observations=[], receipt_sha256="0" * 64)
        # IPC counts the terminating newline. Measure the actual envelope and
        # complete rows, including the longest supported identities and clocks.
        remaining = 131_072 - 1 - len(_canonical_bytes(result))
        for index, row in enumerate(rows):
            remaining -= len(_canonical_bytes(row)) + int(index > 0)
            if remaining < 0:
                rows = rows[:index]
                break
        result["observations"] = rows
        result["receipt_sha256"] = _sha({"provider": SOURCE, "session_generation": self._generation,
                                         "limit": limit, "observations": rows})
        if (not scalping and self._rest.governor.adaptive and native_spans
                and result["authenticated"] and result["trade_stream_state"] == "SUBSCRIBED"
                and byma_paper_spot_open(checked_at)):
            self._observe_unfunded_confirmations(scope, rows, recent_book_floor, result)
        return result

    def _observe_unfunded_confirmations(self, scope, rows, book_floor, status):
        budget = status["wire_budget"]
        if budget["cooldown_seconds"] > 0:
            return
        cost = len(ROLE_ENDPOINTS["scanner"])
        # The uncached upper bound double-counts verified cache savings.
        # Reuse the scanner's full-minute plan and still cap by live room.
        planned, _ = _scoped_exit_budget(len(scope.opened), scope.opened_digest, status)
        nominal = max(0, budget["capacity_per_minute"] - planned
                      - budget["reserved_auth"] - budget.get("collector_slots_per_minute", 0))
        available = budget.get("available_scanner", budget["available_non_exit"])
        funded = min(nominal, available) // cost
        with self._scope_lock:
            if scope is not self._scope:
                return
            waiting = {tuple(row["identity"]): row["trade_at"] for row in rows if row.get("scalping_span") is True}
            waiting = {key: trade for key, trade in waiting.items() if key not in scope.opened and
                       (key not in self._last_scanner_books or self._last_scanner_books[key] < book_floor)}
            missing = len(waiting) - funded
            if missing <= 0:
                return
            # All trade clocks here are normalized UTC ISO strings. Keep at most
            # one watermark per exact catalog identity across control windows.
            new = {key: trade for key, trade in waiting.items() if trade > self._last_unfunded_trade.get(key, "")}
            self._last_unfunded_trade.update(new)
        self._rest.governor.note_unfunded_reads(min(missing, len(new)) * cost)

    def _scalping_trades(self, request, peer_pid):
        self._validate_trade_request(request, peer_pid, SCALPING_TRADES_FIELDS, consumers=("scalping",))
        try:
            identity = _identity(request["identity"])
        except ValueError as exc:
            raise IOLRestError("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED") from exc
        self._scope_demand_precheck(request["consumer"], "stream", None)
        with self._scope_lock:
            scope = self._scope
            transport = scope.stream_keys.get(identity)
            if (scope.state != "CURRENT" or identity[1] not in EQUITY_FAMILIES
                    or transport is None or scope.stream_identities.get(transport) != identity):
                raise IOLRestError("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
            series = getattr(self.trade_stream, "trade_series", None)
            trades = list(series(transport)) if callable(series) else []
        proof = {"provider": SOURCE, "session_generation": self._generation,
                 "identity": list(identity), "trades": trades}
        return self._response("OK", **proof, receipt_sha256=_sha(proof))

    def _trade_activity(self, request, peer_pid):
        self._validate_trade_request(request, peer_pid, TRADE_ACTIVITY_FIELDS)
        items, after, wait_ms = request["identities"], request["after"], request["wait_ms"]
        if (not isinstance(items, list) or not 0 < len(items) <= PREPARE_TRADES_LIMIT
                or after is not None and (type(after) is not int or after < 0)
                or type(wait_ms) is not int or not 0 <= wait_ms <= TRADE_ACTIVITY_WAIT_MS):
            raise IOLRestError("IOL_GATEWAY_ACTIVITY_REQUEST_INVALID")
        try:
            identities = tuple(dict.fromkeys(map(_identity, items)))
        except ValueError as exc:
            raise IOLRestError("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED") from exc
        self._scope_demand_precheck(request["consumer"], "stream", None)
        waiter = getattr(self.trade_stream, "wait_trade_activity", None)
        if not callable(waiter):
            return self._response("IOL_TRADE_STREAM_NOT_READY")
        scope = self._scope
        keys = {scope.stream_keys[key]: key for key in identities
                if key in scope.allowed["scanner"] and key in scope.stream_keys}
        if not keys:
            return self._response("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
        cursor, activity = waiter(tuple(keys), after, wait_ms / 1000)
        if not self._role_permitted("scanner", peer_pid):
            return self._response("IOL_GATEWAY_ACTIVITY_SCOPE_CHANGED")
        current = self._scope
        now = aware_datetime(self._clock())
        rows = [{"identity": list(keys[key]), "trade_at": at.isoformat(), "received_at": received.isoformat()}
                for key, at, received in activity if at <= received <= now
                and (now - at).total_seconds() < RECENT_TRADE_SECONDS
                and current.stream_keys.get(keys[key]) == key and keys[key] in current.allowed["scanner"]]
        proof = {"provider": SOURCE, "session_generation": self._generation, "cursor": cursor, "trades": rows}
        return self._response("OK", cursor=cursor, trades=rows, receipt_sha256=_sha(proof))

    @staticmethod
    def _bbo_ranking(sample, checked_at):
        spread = sample.get("spread_bps")
        if type(spread) not in (int, float) or not 0 <= spread < 20_000:
            return {}
        try:
            quoted = _native_clock(sample.get("quote_at"))
            received = _native_clock(sample.get("quote_received_at"))
        except (TypeError, ValueError, OverflowError):
            return {}
        if quoted <= received <= checked_at and (checked_at - quoted).total_seconds() <= RECENT_TRADE_SECONDS:
            return {"quote_at": quoted.isoformat(), "spread_bps": spread}
        return {}

    def _scheduled_reference(self, request, peer_pid):
        if set(request) != REFERENCE_FIELDS or type(request["allow_renew"]) is not bool:
            return self._response("IOL_GATEWAY_REQUEST_DENIED")
        if not self._reference_permitted(peer_pid):
            return self._response("IOL_GATEWAY_UNREGISTERED_CLIENT")
        if request["session_generation"] != self._generation:
            return self._response("IOL_GATEWAY_OWNER_CHANGED")
        consumer, method = request["consumer"], request["method"]
        try:
            arguments = _reference_arguments(consumer, method, request["arguments"])
            # A queued reference can expire or become ineligible. Recheck
            # calendar now; defer the single scope refresh to native capture.
            self._scope_demand_precheck(consumer, method, arguments, refresh=False)
        except IOLRestError as exc:
            return self._response(str(exc))
        return self._demand(endpoint=method, identity=None, priority="DISCOVERY", consumer=consumer,
                            peer_pid=peer_pid, arguments=arguments, allow_renew=request["allow_renew"])

    def _demand(self, **request):
        try:
            return self._native_router.demand(**request)
        except RuntimeError:
            return self._response("IOL_GATEWAY_SCHEDULER_HOLD", wire_calls="NO_VERIFICADO")
        except TimeoutError:
            return self._response("IOL_GATEWAY_READ_DEADLINE", wire_calls="NO_VERIFICADO")

    def dispatch(self, request, *, peer_pid=None):
        # Thread CPU excludes time waiting on the separate native demand
        # router. Wall time includes that wait. Fixed labels bound residency.
        op = request.get("op") if isinstance(request, dict) else None
        label = op if type(op) is str and op in _IPC_OPERATIONS else "other"
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        try:
            return self._dispatch(request, peer_pid=peer_pid)
        finally:
            elapsed, spent = time.monotonic_ns() - start, time.thread_time_ns() - cpu
            with self._ipc_lock:
                count, wall, total_cpu, peak = self._ipc_cost.get(label, (0, 0, 0, 0))
                self._ipc_cost[label] = count + 1, wall + elapsed, total_cpu + spent, max(peak, elapsed)

    def _dispatch(self, request, *, peer_pid=None):
        if not isinstance(request, dict):
            return self._response("IOL_GATEWAY_REQUEST_DENIED")
        operation = request.get("op")
        if operation == "iol_exit_status":
            # A fresh control-plane check for the registered EXIT reader only.
            # No ranking, catalogue work, provider access or cached session.
            if (set(request) != {"op"} or peer_pid is None or not self._role_permitted("exit_reader", peer_pid)):
                return {"schema": self.control_schema, "state": "IOL_GATEWAY_UNREGISTERED_CLIENT",
                        "owner_pid": os.getpid()}
            return {"schema": self.control_schema, **self._owner_identity(),
                    "registered_clients": self.role_registry_status()}
        if operation in ("iol_prepare_trades", "iol_trade_coverage"):
            try:
                identities = self._trade_request(request, peer_pid)
                return (self._prepare_trades if operation == "iol_prepare_trades" else self._trade_coverage)(
                    identities)
            except IOLRestError as exc:
                return self._response(str(exc))
        if operation in {"iol_recent_trades", "iol_scalping_trades"}:
            try:
                if operation == "iol_recent_trades":
                    return self._recent_trades(request, peer_pid)
                return self._scalping_trades(request, peer_pid)
            except IOLRestError as exc:
                return self._response(str(exc))
        if operation == "iol_trade_activity":
            try:
                return self._trade_activity(request, peer_pid)
            except IOLRestError as exc:
                return self._response(str(exc))
        if operation == "iol_scheduled_reference":
            return self._scheduled_reference(request, peer_pid)
        if operation == "iol_native_sale_book2":
            return self._first_sale_book2(request, peer_pid)
        if operation in ("register_client", "owner_status"):
            if operation == "register_client" and request.get("consumer") not in (*STREAM_PRIORITY_CONSUMERS, "exit_reader"):
                return self._response("IOL_GATEWAY_ROLE_SCOPE_DENIED")
            result = super().dispatch(request, peer_pid=peer_pid)
            if operation == "owner_status" and result.get("provider") == "IOL_REST":
                result["wire_usage"] = self._wire_usage()
                result["local_renewal_due"] = (result.get("authenticated") is False
                                               and getattr(self._rest, "local_renewal_due", None) is True)
                # Numeric bounds from the last successful local grant only.
                # No authority, access material, absolute times or identities.
                window = getattr(self._rest, "access_window", None)
                if isinstance(window, dict):
                    result["access_window"] = {key: window[key] for key in (
                        "limit_s", "renew_after_s", "relative_over_cap", "absolute")
                        if type(window.get(key)) in (bool, int)}
                with self._ipc_lock:
                    result["local_ipc"] = {"peer_closed": dict(self._peer_closed),
                                           "peer_closed_max_ms": dict(self._peer_closed_max_ms),
                                           "dispatch_cost": {
                                               op: {"calls": count, "wall_ms": wall // 1_000_000,
                                                    "thread_cpu_ms": cpu // 1_000_000,
                                                    "max_wall_ms": peak // 1_000_000}
                                               for op, (count, wall, cpu, peak) in self._ipc_cost.items()},
                                           "scope": "IPC_DISPATCH_THREAD_NOT_NATIVE_ROUTER_CPU"}
            return result
        if operation != "iol_market_read" or set(request) not in (
                REQUEST_FIELDS, REQUEST_FIELDS | {"prior_fi_book"}):
            return self._response("IOL_GATEWAY_REQUEST_DENIED")
        role, endpoint, priority = (request[k] for k in ("consumer", "endpoint", "priority"))
        if (type(role) is not str or role not in ROLE_PRIORITIES
                or type(endpoint) is not str or type(priority) is not str
                or endpoint not in ROLE_ENDPOINTS[role] or priority not in ROLE_PRIORITIES[role]):
            return self._response("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        if peer_pid is None or not self._role_permitted(role, peer_pid):
            return self._response("IOL_GATEWAY_UNREGISTERED_CLIENT")
        if request["session_generation"] != self._generation:
            return self._response("IOL_GATEWAY_OWNER_CHANGED")
        try:
            identity = _identity(request["identity"])
        except ValueError:
            return self._response("IOL_GATEWAY_EXACT_IDENTITY_REQUIRED")
        if "prior_fi_book" in request and (
                endpoint != "asset" or not _nominal_exit(role, priority, identity)
                or type(request["prior_fi_book"]) is not str
                or not re.fullmatch("[a-f0-9]{64}", request["prior_fi_book"])):
            return self._response("IOL_GATEWAY_REQUEST_DENIED")
        try:
            self._scope_demand_precheck(role, endpoint, None)
        except IOLRestError as exc:
            return self._response(str(exc))
        if identity not in self.allowed[role]:
            return self._response("IOL_GATEWAY_IDENTITY_SCOPE_DENIED")
        return self._demand(endpoint=endpoint, identity=identity, priority=priority,
                            consumer=role, peer_pid=peer_pid, prior_fi_book=request.get("prior_fi_book"))


class IOLGatewayClient(ReadOnlyUnixFeedClient):
    control_schema = CONTROL_SCHEMA

    def _owner_status_matches_provider(self, response):
        return (response.get("provider") == "IOL_REST" and
                response.get("wire_budget_attached") is True)

    def exit_status(self):
        if self._pinned_owner is None:
            raise SharedFeedUnavailable("IOL_GATEWAY_OWNER_NOT_PINNED")
        try:
            status = self._checked_owner_status("iol_exit_status")
        except SharedFeedUnavailable as exc:
            if str(exc) == "PPI_GATEWAY_UNAVAILABLE":
                raise IOLExitStatusUnavailable("IOL_EXIT_STATUS_IPC_UNAVAILABLE") from exc
            raise
        pid = os.getpid()
        tick = ReadOnlyUnixFeedServer.process_starttime(pid)
        clients = status.get("registered_clients")
        if (tick is None or not isinstance(clients, dict)
                or clients.get("exit_reader") != {"pid": pid, "proc_starttime": tick}):
            raise SharedFeedUnavailable("IOL_GATEWAY_UNREGISTERED_CLIENT")
        return status

    def _scanner_trade_query(self, operation, *, consumer="scanner", **fields):
        if self._pinned_owner is None:
            raise IOLRestError("IOL_GATEWAY_OWNER_NOT_PINNED")
        owner_pid, generation = self._pinned_owner
        response = self._request({"op": operation, "consumer": consumer,
            **fields, "session_generation": generation},
            require_owner_identity=True)
        if (response.get("schema") != DATA_SCHEMA or response.get("provider") != "IOL_REST"
                or type(response.get("wire_calls")) is not int or response["wire_calls"] != 0
                or response.get("paper_ready") is not False
                or response.get("order_route") != "NOT_PRESENT"):
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
        if (response.get("owner_pid"), response.get("session_generation")) != (owner_pid, generation):
            raise SharedFeedUnavailable("IOL_GATEWAY_OWNER_CHANGED")
        if response.get("state") != "OK":
            reason = response.get("state")
            raise IOLRestError(reason if isinstance(reason, str) and _REASON.fullmatch(reason)
                               else "IOL_GATEWAY_RECEIPT_UNVERIFIED")
        return response

    def _request_trade_batch(self, operation, identities):
        if not 0 < len(identities) <= PREPARE_TRADES_LIMIT:
            raise IOLRestError("IOL_GATEWAY_SUBSCRIPTION_LIMIT")
        return self._scanner_trade_query(operation, identities=[list(_identity(key)) for key in identities])

    def prepare_trades(self, identities):
        response = self._request_trade_batch("iol_prepare_trades", identities)
        count = response.get("scheduled_subscriptions")
        if type(count) is not int or not 0 < count <= len(identities):
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
        return count

    def trade_coverage(self, identities):
        identities = tuple(_identity(key) for key in identities)
        response = self._request_trade_batch("iol_trade_coverage", identities)
        rows = response.get("observations")
        try:
            if not isinstance(rows, list) or len(rows) != len(identities):
                raise ValueError
            for row, identity in zip(rows, identities):
                if (not isinstance(row, dict) or row.get("identity") != list(identity)
                        or row.get("state") not in TRADE_COVERAGE_STATES):
                    raise ValueError
                if row["state"] == "TRADE_OBSERVED":
                    if set(row) != {"identity", "state", "trade_at"}:
                        raise ValueError
                    aware_datetime(row["trade_at"])
                elif set(row) != {"identity", "state"}:
                    raise ValueError
            proof = {"provider": SOURCE, "session_generation": self._pinned_owner[1], "observations": rows}
            if response.get("receipt_sha256") != _sha(proof):
                raise ValueError
        except (TypeError, ValueError, OverflowError) as exc:
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED") from exc
        return rows

    def wait_trade_activity(self, identities, *, after, wait_ms):
        identities = tuple(map(_identity, identities))
        response = self._scanner_trade_query("iol_trade_activity", identities=[list(key) for key in identities],
                                             after=after, wait_ms=wait_ms)
        cursor, rows = response.get("cursor"), response.get("trades")
        try:
            if (type(cursor) is not int or cursor < (after or 0) or not isinstance(rows, list)
                    or len(rows) > len(identities)):
                raise ValueError
            seen = set()
            for row in rows:
                if set(row) != {"identity", "trade_at", "received_at"}:
                    raise ValueError
                identity = _identity(row["identity"])
                if (identity not in identities or identity in seen
                        or aware_datetime(row["trade_at"]) > aware_datetime(row["received_at"])):
                    raise ValueError
                seen.add(identity)
            proof = {"provider": SOURCE, "session_generation": self._pinned_owner[1],
                     "cursor": cursor, "trades": rows}
            if _sha(proof) != response.get("receipt_sha256"):
                raise ValueError
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED") from exc
        return cursor, rows

    def recent_trades(self, limit=PREPARE_TRADES_LIMIT, *, consumer="scanner"):
        ceiling = MAX_TRADES if consumer == "scalping" else RECENT_SCANNER_LIMIT
        if type(limit) is not int or not 0 < limit <= ceiling:
            raise IOLRestError("IOL_GATEWAY_SUBSCRIPTION_LIMIT")
        response = self._scanner_trade_query("iol_recent_trades", consumer=consumer, limit=limit)
        rows = response.get("observations")
        try:
            if (not isinstance(rows, list) or len(rows) > limit or type(response.get("limit")) is not int
                    or response["limit"] != limit):
                raise ValueError
            seen = set()
            for row in rows:
                if (not isinstance(row, dict) or set(row) - {"scalping_span"} not in (
                        RECENT_TRADE_ROW, RECENT_TRADE_ROW | BBO_RANKING_FIELDS)
                        or ("scalping_span" in row and row["scalping_span"] is not True)
                        or row["state"] != "TRADE_OBSERVED"):
                    raise ValueError
                identity = _identity(row["identity"])
                if identity in seen or aware_datetime(row["trade_at"]) > aware_datetime(row["received_at"]):
                    raise ValueError
                if BBO_RANKING_FIELDS <= row.keys():
                    if type(row["spread_bps"]) not in (int, float) or not 0 <= row["spread_bps"] < 20_000:
                        raise ValueError
                    aware_datetime(row["quote_at"])
                seen.add(identity)
            proof = {"provider": SOURCE, "session_generation": self._pinned_owner[1],
                     "limit": limit, "observations": rows}
            if response.get("receipt_sha256") != _sha(proof):
                raise ValueError
        except (TypeError, ValueError, OverflowError) as exc:
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED") from exc
        return rows

    def scalping_trades(self, identity):
        key = _identity(identity)
        result = self._scanner_trade_query("iol_scalping_trades", consumer="scalping", identity=list(key))
        generation = self._pinned_owner[1]
        rows = result.get("trades")
        proof = {"provider": SOURCE, "session_generation": generation, "identity": list(key), "trades": rows}
        if (result.get("identity") != list(key) or not isinstance(rows, list) or len(rows) > WINDOW_BUCKETS + 1
                or _sha(proof) != result.get("receipt_sha256")):
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
        return rows, generation

    def market_read(self, endpoint, identity, *, consumer, priority, native_books=None, read_receipts=None,
                    prior_fi_book=None):
        if self._pinned_owner is None:
            raise IOLRestError("IOL_GATEWAY_OWNER_NOT_PINNED")
        identity = _identity(identity)
        owner_pid, generation = self._pinned_owner
        started = time.monotonic()
        acknowledge = (prior_fi_book is not None and endpoint == "asset"
                       and _nominal_exit(consumer, priority, identity))
        response = self._request({"op": "iol_market_read", "consumer": consumer,
            "endpoint": endpoint, "identity": list(identity), "priority": priority,
            **({"prior_fi_book": prior_fi_book} if acknowledge else {}),
            "session_generation": generation}, require_owner_identity=True)
        if (response.get("schema") != DATA_SCHEMA or response.get("provider") != "IOL_REST"
                or response.get("paper_ready") is not False or response.get("order_route") != "NOT_PRESENT"):
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
        if (response.get("owner_pid"), response.get("session_generation")) != (owner_pid, generation):
            raise SharedFeedUnavailable("IOL_GATEWAY_OWNER_CHANGED")
        state = response.get("state")
        if state != "OK":
            if (not isinstance(state, str) or not _REASON.fullmatch(state)
                    or "payload" in response or "receipt_sha256" in response):
                raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
            error = IOLRestError(state, status_code=response.get("http_status"),
                                 retry_after=response.get("retry_after_seconds"))
            quantity_veto = consumer == "scanner" and state == ETF_QUANTITY_ERROR
            if quantity_veto or "scanner_evidence" in response or "scanner_evidence_sha256" in response:
                evidence = response.get("scanner_evidence")
                proof = _venue_rejection_digest(generation, consumer, endpoint, identity, state, evidence)
                if (not proof or proof != response.get("scanner_evidence_sha256")
                        or type(response.get("wire_calls")) is not int or response["wire_calls"] < 1):
                    raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
                error.scanner_evidence = ({**evidence, "generation": generation, "proof_sha256": proof}
                                          if quantity_veto else evidence)
            # Never let the optional diagnostic change a failure into a book,
            # or a malformed/legacy diagnostic become trusted evidence.
            evidence = response.get("fi_stale_evidence")
            digest = _fi_stale_digest(generation, consumer, endpoint, identity, state, evidence)
            if (digest and digest == response.get("fi_stale_evidence_sha256")
                    and type(response.get("wire_calls")) is int and response["wire_calls"] >= 1):
                error.fi_stale_receipt = {"generation": generation, "proof_sha256": digest, "evidence": evidence}
            raise error
        proof = {key: response.get(key) for key in
                 ("provider", "session_generation", "endpoint", "identity", "received_at", "payload")}
        wire_calls = response.get("wire_calls")
        if response.get("asset_reused") is True:
            proof["asset_reused"] = True
            valid_wire = (consumer in ROLE_ENDPOINTS and endpoint == "asset"
                          and (identity[1] in EQUITY_FAMILIES or acknowledge) and wire_calls == 0)
        else:
            valid_wire = "asset_reused" not in response and type(wire_calls) is int and wire_calls >= 1
        if (proof["endpoint"] != endpoint or proof["identity"] != list(identity)
                or not isinstance(proof["payload"], dict)
                or type(wire_calls) is not int or not valid_wire
                or response.get("receipt_sha256") != _sha(proof)):
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
        if native_books is not None and endpoint == "depth":
            book = response.get("native_book")
            if (not isinstance(book, dict) or book.get("session_fingerprint") != generation
                    or book.get("raw_depth_sha256") != _sha(proof["payload"])):
                raise IOLRestError("IOL_FI_BOOK_RECEIPT_UNVERIFIED")
            native_books.append(book)
        if read_receipts is not None:
            from rc6_etf_minimum_investment import applicable, native_asset_terms
            # Derive the bounded amount directly from the verified payload
            # before returning it to the market adapter. No raw text copied.
            amount_fields = ({"etf_native_amount": native_asset_terms(proof["payload"], identity)}
                             if endpoint == "asset" and applicable(identity) else {})
            read_receipts.append({**amount_fields, "endpoint": endpoint, "received_at": proof["received_at"],
                                  "receipt_sha256": response["receipt_sha256"], "generation": generation,
                                  "wire_calls": wire_calls, "asset_reused": proof.get("asset_reused", False),
                                  "rpc_elapsed_ms": round((time.monotonic() - started) * 1000, 3)})
        return proof["payload"], aware_datetime(proof["received_at"])

    def first_sale_book2(self, book1, *, cutoff_at, cutoff_ns):
        if self._pinned_owner is None:
            raise IOLRestError("IOL_GATEWAY_OWNER_NOT_PINNED")
        owner_pid, generation = self._pinned_owner
        if generation != book1["session_fingerprint"]:
            raise ValueError("IOL_FI_BOOK2_SESSION_CHANGED")
        response = self._request({"op": "iol_native_sale_book2", "consumer": "exit_reader",
            "identity": book1["identity"], "session_generation": generation,
            "book1_receipt_sha256": book1["receipt_sha256"], "cutoff_at": cutoff_at.isoformat(),
            "cutoff_monotonic_ns": cutoff_ns}, require_owner_identity=True)
        if ((response.get("owner_pid"), response.get("session_generation")) != (owner_pid, generation)):
            raise SharedFeedUnavailable("IOL_GATEWAY_OWNER_CHANGED")
        if (response.get("schema") != DATA_SCHEMA or response.get("provider") != "IOL_REST"
                or response.get("paper_ready") is not False or response.get("order_route") != "NOT_PRESENT"
                or type(response.get("wire_calls")) is not int or response["wire_calls"] != 0):
            raise ValueError("IOL_FI_BOOK2_GATEWAY_RECEIPT_UNVERIFIED")
        return {"state": response.get("state"), "receipt": response.get("receipt"),
                "provider_calls_by_rpc": response["wire_calls"]}


class IOLGatewayMarketReader:
    """Consumer adapter with zero provider credentials or HTTP client."""

    # Maximum local ranking receipt. The strategy funds its own smaller batch.
    scalping_ranking_limit = MAX_TRADES

    def __init__(self, client, *, consumer, trade_clock=None, clock=None):
        if consumer not in (*ROLE_PRIORITIES, "scalping"):
            raise ValueError("IOL_GATEWAY_ROLE_SCOPE_REQUIRED")
        self.client, self.consumer = client, consumer
        self.trade_clock, self.clock = trade_clock, clock
        self._fi_confirmed = {}

    def prepare_trades(self, identities):
        if self.consumer != "scanner":
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        return self.client.prepare_trades(identities)

    def trade_coverage(self, identities):
        if self.consumer != "scanner":
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        return self.client.trade_coverage(identities)

    def recent_trades(self, limit=PREPARE_TRADES_LIMIT):
        if self.consumer not in STREAM_PRIORITY_CONSUMERS:
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        return self.client.recent_trades(limit, consumer=self.consumer)

    def scalping_trades(self, identity):
        if self.consumer != "scalping":
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        return self.client.scalping_trades(identity)

    def wait_trade_activity(self, identities, *, after, wait_ms):
        if self.consumer != "scanner":
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        return self.client.wait_trade_activity(identities, after=after, wait_ms=wait_ms)

    def observe(self, identity, *, contract=None, priority="DISCOVERY", exit_only=False, catalog_received=None):
        if self.consumer not in ROLE_PRIORITIES or exit_only != (self.consumer == "exit_reader"):
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        capture = partial(self.client.market_read, consumer=self.consumer, priority=priority)
        read_receipts = []
        from rc6_etf_minimum_investment import applicable, bind_gateway
        minimum_scope = applicable(identity) and not exit_only
        if exit_only or catalog_received is not None or minimum_scope:
            capture = partial(capture, read_receipts=read_receipts)
        catalog_callback = None
        if catalog_received is not None:
            if self.consumer != "scanner":
                raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
            from rc6_iol_catalog_receipt import from_gateway

            def catalog_callback():
                catalog_received(from_gateway(identity, read_receipts[0], read_receipts[-1]))
        native_books = [] if identity[1] in FIXED_INCOME_FAMILIES else None
        if native_books is not None:
            capture = partial(capture, native_books=native_books)
        confirm = _nominal_exit(self.consumer, priority, tuple(identity))
        if confirm:
            prior = self._fi_confirmed.pop(tuple(identity), None)
            confirm = not iol_contract_reason(identity, contract)
            if confirm and prior is not None and contract == prior[0]:
                capture = partial(capture, prior_fi_book=prior[1])
        observed = IOLMarketReader(None, capture=capture, trade_clock=self.trade_clock,
                                   clock=self.clock, gateway_evidence=True, catalog_received=catalog_callback).observe(
                                       identity, contract=contract, exit_only=exit_only)
        if minimum_scope and observed.quote.iol_trade_evidence:
            try:
                observed = replace(observed, quote=bind_gateway(observed.quote, read_receipts))
            except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
                raise IOLRestError("IOL_ETF_MINIMUM_INVESTMENT_EVIDENCE_INVALID") from exc
        if read_receipts:
            observed = replace(observed, reads=tuple(read_receipts))
        if native_books is None:
            return observed
        if len(native_books) != 1:
            raise IOLRestError("IOL_FI_BOOK_RECEIPT_UNVERIFIED")
        quote = replace(observed.quote, iol_native_rest_book=native_books[0])
        iol_quote_book_fields(quote, identity, consumer=self.consumer)
        if confirm:
            # Never acknowledge a failed or interrupted observation. Bind the
            # original asset and clock to the immutable held nominal contract.
            book = native_books[0]
            original = (book["asset_received_at_utc"], _sha(book["asset"]))
            if (read_receipts[0]["received_at"] != original[0]
                    or (read_receipts[0]["asset_reused"] and (prior is None or original != prior[2]))):
                raise IOLRestError("IOL_FI_BOOK_RECEIPT_UNVERIFIED")
            self._fi_confirmed[tuple(identity)] = (contract, book["receipt_sha256"], original)
            if len(self._fi_confirmed) > SCANNER_ASSET_LIMIT:
                self._fi_confirmed.pop(next(iter(self._fi_confirmed)))
        return replace(observed, quote=quote)

    @property
    def metrics(self):
        return self.client.owner_status()

    def exit_status(self):
        if self.consumer != "exit_reader":
            raise IOLRestError("IOL_GATEWAY_ROLE_SCOPE_DENIED")
        return self.client.exit_status()

    def close(self):
        # Every RPC opens its own bounded socket. There is no provider session
        # on this side of the transport.
        self.client = None


def connect_iol_gateway_reader(database, *, consumer, trade_clock=None):
    """Attach only after the runtime parent registers this PID and birth tick."""
    if consumer not in (*ROLE_PRIORITIES, "scalping"):
        raise ValueError("IOL_GATEWAY_ROLE_SCOPE_REQUIRED")
    client = IOLGatewayClient(socket_path=iol_gateway_socket_path(database),
                              timeout_seconds=5)
    pid = os.getpid()
    tick = ReadOnlyUnixFeedServer.process_starttime(pid)
    if tick is None:
        raise SharedFeedUnavailable("IOL_GATEWAY_CLIENT_PID_STARTTIME_UNVERIFIED")
    deadline = time.monotonic() + 5
    while True:
        status = client.owner_status()
        registered = (status.get("registered_clients") or {}).get(consumer)
        if registered == {"pid": pid, "proc_starttime": tick}:
            return IOLGatewayMarketReader(client, consumer=consumer, trade_clock=trade_clock)
        if time.monotonic() >= deadline:
            raise SharedFeedUnavailable("IOL_GATEWAY_CLIENT_ROLE_NOT_REGISTERED")
        time.sleep(.2)


def _repo_read_cause(stage, error):
    code = error.status_code
    reason = ("AUTH" if code in (401, 403) else "RATE_LIMIT" if code == 429 else
              "SERVER" if type(code) is int and 500 <= code <= 599 else "UNVERIFIED")
    return stage + "_" + reason


def _valid_repo_comparison(value):
    """Allow only bounded counts, difference labels and the parsed-level digest."""
    if not isinstance(value, dict) or set(value) != {
            "rows", "bid_count", "ask_count", "bid_diff", "ask_diff", "parsed_rows_sha256"}:
        return False
    rows = value["rows"]
    digest = value["parsed_rows_sha256"]
    if (type(rows) is not int or not 2 <= rows <= 1_048_576
            or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
        return False
    for side in ("bid", "ask"):
        count, labels = value[side + "_count"], value[side + "_diff"]
        if (type(count) is not int or not 0 <= count <= rows or not isinstance(labels, list)
                or len(labels) > 4 or (labels and count < 2)
                or any(label not in ("RATE", "AMOUNT", "OTHER", "NUMERIC_TYPE") for label in labels)
                or labels != sorted(set(labels))):
            return False
    return bool(value["bid_diff"] or value["ask_diff"])


class IOLGatewayReferenceClient(IOLGatewayClient):
    """Bounded read-only client for jobs executed inside the observer."""

    source = SOURCE
    uses_wire_budget = True

    def __init__(self, database, *, consumer, allow_renew=True):
        if consumer not in REFERENCE_METHODS or type(allow_renew) is not bool:
            raise ValueError("IOL_GATEWAY_REFERENCE_METHOD_DENIED")
        super().__init__(socket_path=iol_gateway_socket_path(database), timeout_seconds=5)
        self.consumer, self.allow_renew = consumer, allow_renew
        self.catalog_asset_receipts = {}
        self.calls_total = self.calls_429 = self.calls_oauth = 0

    def call(self, method, arguments):
        if self.consumer == "collector" and method == "get_caucion_rates":
            # Keep the attempt separate from the list of usable books. A
            # vanished tenor is evidence of a read, never a zero-rate offer.
            attempts = []
            self.repo_observation = {"currency": arguments["currency"], "side": "COLOCADORA",
                                     "terms": attempts, "entry_authority": False}
            try:
                terms = self._read_reference("get_caucion_terms", arguments)["term_days"]
            except IOLRestError as exc:
                self.repo_observation["failure"] = _repo_read_cause("TERMS", exc)
                raise
            rates = []
            for days in terms:
                attempt = {"term_days": days, "status": "READ_FAILED"}
                attempts.append(attempt)
                try:
                    result = self._read_reference("get_caucion_rate", {**arguments, "term_days": str(days)})
                    rate = result["rate"]
                except IOLRestError as exc:
                    if exc.status_code != 404:
                        self.repo_observation["failure"] = _repo_read_cause("BOOK", exc)
                        # The aggregate BOOK_UNVERIFIED alone cannot distinguish
                        # local scheduling from transport or native format errors.
                        if str(exc) in (
                                "IOL_GATEWAY_RATE_HOLD", "IOL_GATEWAY_SCHEDULER_HOLD",
                                "IOL_GATEWAY_READ_DEADLINE", "IOL_GATEWAY_IPC_UNAVAILABLE",
                                "IOL_GATEWAY_REPO_TERM_UNVERIFIED", "IOL_GATEWAY_RECEIPT_UNVERIFIED",
                                "IOL_GATEWAY_MARKET_WINDOW_CLOSED", "IOL_REST_TRANSPORT_UNAVAILABLE",
                                "IOL_REST_RESPONSE_UNVERIFIED", "IOL_REST_AUTH_ON_HOLD"):
                            attempt["read_reason"] = str(exc)
                        raise  # Keep auth, rate and shared source failures on the existing circuit.
                    attempt["status"] = "TENOR_NOT_FOUND"
                    continue  # A vanished tenor does not void the other exact books.
                finally:
                    attempt["checked_at"] = datetime.now(timezone.utc).isoformat()
                comparison = result.get("first_level_comparison")
                if _valid_repo_comparison(comparison):
                    attempt["first_level_comparison"] = comparison
                if rate is not None:
                    rates.append(rate)
                    sides = rate.get("provider_book_sides") or {}
                    attempt.update(status="BOOK_REFERENCE", term_id=rate.get("term_id"),
                                   due_date=rate.get("due_date"), bid="bid" in sides, ask="ask" in sides)
                    if result.get("first_level_resolution") in (
                            "SEPARATE_SIDES", "REPEATED_LEVEL", "REPEATED_NUMERIC_LEVEL"):
                        attempt["first_level_resolution"] = result["first_level_resolution"]
                    elif result.get("first_level_resolution") is None and rate.get("book_position") == 1:
                        attempt["first_level_resolution"] = "SINGLE_LEVEL"
                else:
                    attempt["status"] = "NO_VERIFIED_BOOK"
                    if result.get("book_reason") in (
                            "REPO_FORMAT_UNVERIFIED", "REPO_EMPTY_RESPONSE", "REPO_FIRST_LEVEL_AMBIGUOUS",
                            "REPO_FIRST_LEVEL_METADATA_CONFLICT", "REPO_FIRST_LEVEL_INCOMPLETE",
                            "REPO_FIRST_LEVEL_BID_CONFLICT", "REPO_FIRST_LEVEL_ASK_CONFLICT",
                            "REPO_FIRST_LEVEL_MISSING", "REPO_IDENTITY_MISMATCH", "REPO_MATURITY_INVALID",
                            "REPO_MATURITY_MISMATCH", "REPO_NO_POSITIVE_RATE_AND_AMOUNT", "REPO_CROSSED_BID_ASK"):
                        attempt["book_reason"] = result["book_reason"]
            if rates:
                return {"rates": rates}
            return {"rates": [], "observation": "REST_NO_REPO_BOOK" if terms else "REST_NO_VERIFIED_REPO_TERMS"}
        payload = self._read_reference(method, arguments)
        if self.consumer == "collector" and method == "get_asset_quote":
            try:
                payload = {**payload, **self._read_reference("get_asset_depth", arguments)}
            except IOLRestError as exc:
                if exc.status_code in (401, 403, 429):
                    raise
        return payload

    def _read_reference(self, method, arguments):
        arguments = _reference_arguments(self.consumer, method, arguments)
        try:
            if self._pinned_owner is None:
                self.owner_status()
            owner_pid, generation = self._pinned_owner
            response = self._request({"op": "iol_scheduled_reference", "consumer": self.consumer,
                "method": method, "arguments": arguments, "session_generation": generation,
                "allow_renew": self.allow_renew}, require_owner_identity=True)
        except SharedFeedUnavailable as exc:
            self.calls_total = self.calls_429 = self.calls_oauth = "NO_VERIFICADO"
            raise IOLRestError("IOL_GATEWAY_IPC_UNAVAILABLE") from exc
        if ((response.get("owner_pid"), response.get("session_generation")) != (owner_pid, generation)
                or response.get("schema") != DATA_SCHEMA or response.get("provider") != SOURCE
                or response.get("paper_ready") is not False or response.get("order_route") != "NOT_PRESENT"):
            self.calls_total = self.calls_429 = self.calls_oauth = "NO_VERIFICADO"
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
        count, status = response.get("wire_calls"), response.get("http_status")
        oauth = response.get("oauth_wire_calls", 0 if count == 0 else None)
        if type(count) is int and type(oauth) is int and 0 <= oauth <= count:
            if type(self.calls_oauth) is int:
                self.calls_oauth += oauth
        else:
            self.calls_oauth = "NO_VERIFICADO"
        if type(count) is not int or count < 0:
            self.calls_total = self.calls_429 = "NO_VERIFICADO"
        elif type(self.calls_total) is int:
            self.calls_total += count
            self.calls_429 += status == 429
        if response.get("state") != "OK":
            reason = response.get("state")
            diagnostic = response.get("normalization_diagnostic")
            if "normalization_diagnostic" in response or "normalization_diagnostic_sha256" in response:
                if (method not in {"get_fci_daily_closes", "get_daily_eod_reference"}
                        or not valid_normalization_diagnostic(diagnostic)
                        or response.get("normalization_diagnostic_sha256") != _sha(_normalization_proof(
                            generation, self.consumer, method, arguments, reason, diagnostic))):
                    raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED")
            cause = response.get("rate_cause")
            if not (method == "get_daily_eod_reference" and self.consumer == "collector"
                    and reason == "IOL_GATEWAY_RATE_HOLD" and isinstance(cause, str) and cause in DAILY_RATE_CAUSES):
                cause = None
            error = IOLRestError(reason if isinstance(reason, str) and _REASON.fullmatch(reason)
                                 else "IOL_GATEWAY_RECEIPT_UNVERIFIED", failure_class=cause,
                                 status_code=status if type(status) is int else None,
                                 retry_after=response.get("retry_after_seconds"), normalization_diagnostic=diagnostic)
            budget = response.get("wire_budget")
            if self.consumer == "collector" and method == "get_daily_eod_reference" and isinstance(budget, dict):
                # Keep only the owner's aggregate measurements at refusal.
                error.daily_wire_budget = {key: budget[key] for key in (
                    "capacity_per_minute", "used_last_minute", "reserved_exit", "reserved_auth",
                    "available_non_exit", "cooldown_seconds") if type(budget.get(key)) is int and budget[key] >= 0}
                if budget.get("rate_mode") in ("FIXED", "AUTO"):
                    error.daily_wire_budget["rate_mode"] = budget["rate_mode"]
                if type(budget.get("cooldown_seconds")) in (int, float) and 0 <= budget["cooldown_seconds"] < 1e17:
                    error.daily_wire_budget["cooldown_seconds"] = ceil(budget["cooldown_seconds"])
                error.daily_asset_pending = reason == "IOL_GATEWAY_RATE_HOLD" and response.get("daily_asset_pending") is True
            raise error
        try:
            body = {key: response[key] for key in ("consumer", "method", "arguments", "received_at", "payload")}
            aware_datetime(body["received_at"])
            if ((body["consumer"], body["method"], body["arguments"]) != (self.consumer, method, arguments)
                    or not isinstance(body["payload"], dict) or type(count) is not int or count < 0
                    or response.get("receipt_sha256") != _sha({"provider": SOURCE,
                       "session_generation": generation, **body})):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            self.calls_total = self.calls_429 = self.calls_oauth = "NO_VERIFICADO"
            raise IOLRestError("IOL_GATEWAY_RECEIPT_UNVERIFIED") from exc
        # Keep the native clock and digest for a passive catalog witness.
        # Never refresh either field from a cache publication timestamp.
        if (self.consumer == "collector" and method in {"get_asset_info", "get_fci_asset_info"}
                and arguments["market"] == "BCBA"):
            self.last_reference_receipt = {"provider": SOURCE, "session_generation": generation,
                                           **body, "receipt_sha256": response["receipt_sha256"]}
            self.catalog_asset_receipts[arguments["symbol"]] = self.last_reference_receipt
        return body["payload"]
