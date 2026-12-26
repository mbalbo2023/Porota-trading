"""Runtime PAPER: reloj, gateway, escáner, lector y archivo aislados.

No envía órdenes. Un hijo gateway es dueño del único login PPI de estos
consumidores; scanner/EXIT/scalping sólo demandan lectura por AF_UNIX.
Esto no prueba exclusividad account-wide ni aislamiento físico del secret
compartido en compose; A670/OPEN permanecen fail-closed sin ese test.
"""
from __future__ import annotations

# Capture native fatal-signal traceback in the container PID 1 runtime.
import faulthandler
faulthandler.enable(all_threads=True)

import fcntl
import errno
import json
import re
import tempfile
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
import os
import signal
import socket
import sqlite3
import stat
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

from cg_paper_workspace import DB_ENV, database_path, runtime_store, artifact_root

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("paper_runtime")


def now_iso() -> str:
    # Same UTC/microsecond contract as be_paper_engine.now_iso, without
    # importing its trading classes just to read a clock in a local role.
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def __getattr__(name):
    """Keep the historical class exports without loading another role at startup."""
    if name in {"PaperBroker", "PaperStore"}:
        import be_paper_engine
        return getattr(be_paper_engine, name)
    if name == "PositionExitSupervisor":
        from bm_exit_supervisor import PositionExitSupervisor
        return PositionExitSupervisor
    if name == "PaperSessionPolicy":
        from bq_exit_policy import PaperSessionPolicy
        return PaperSessionPolicy
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _role_component(name):
    # Resolve the actual class only in the owning role; also preserve runtime
    # overrides of the existing module attributes used by offline tests.
    return getattr(sys.modules[__name__], name)


def _startup_iol_enabled():
    # Same fail-closed selector contract as iol_primary_enabled in the
    # gateway, but do not import its transport/stream clients before dispatch.
    provider = os.getenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    if provider not in {"PPI", "IOL_REST"}:
        raise ValueError("RC6_MARKET_PROVIDER_INVALID")
    return provider == "IOL_REST"


def _performance_enabled(iol):
    # The capture implementation is not a dependency of unrelated roles.
    return iol and os.getenv("POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE") == "1"


def _ppi_gateway_catalog(store, *, expected_publication=None):
    from rc6_ppi_shared_session_owner import (
        PrimaryPPICatalogAuthority, load_primary_ppi_catalog_snapshot,
    )

    rows, query_keys, digest, provider_attested_keys = load_primary_ppi_catalog_snapshot(
        store.path, include_diagnostic_candidates=True,
        expected_publication=expected_publication)
    # Query keys stay separate from the literal PPI_FIELD authority.
    return dict(
        catalog_authority=PrimaryPPICatalogAuthority(
            provider_attested_keys, query_keys=query_keys),
        ppi_catalog_rows=rows, catalog_five_keys=query_keys,
        catalog_source_digest=digest,
        consumer_five_keys={role: list(query_keys)
                            for role in ("scanner", "exit_reader", "scalping")},
    )


def _make_ppi_gateway_owner(store):
    """Concreto owner PAPER0: una fábrica SDK, catálogo literal, guard real."""
    from bd_ppi_readonly_guard import ProductionMarketReader
    from bf_production_paper_observer import _secret
    from rc6_ppi_global_budget import PaperDirectReadBudget
    from rc6_ppi_gateway_reader_adapter import gateway_socket_path
    from rc6_ppi_native_request_receipt import SettlementReceiptSigner, release_coordinates
    from rc6_ppi_shared_session_owner import (
        PPISharedSessionOwner, ObservedPaperCapacityAuthority,
    )

    if os.getenv("POROTA_PPI_DIRECT_REST_RECOVERY") != "1":
        raise RuntimeError("PPI_OBSERVED_DIRECT_BUDGET_NOT_ENABLED")
    catalog = _ppi_gateway_catalog(store)
    budget = PaperDirectReadBudget(store.path)
    capacity = ObservedPaperCapacityAuthority(budget)
    release = release_coordinates()

    class _NoUnverifiedStreamPermit:
        def permits(self, action, *, five_key=None):
            return False  # no account/Watch subscription entitlement assumed

    def reader_factory():
        return ProductionMarketReader(
            *_secret(), audit=store.audit_http, budget=budget,
            consumer="SCANNER", priority="DISCOVERY", owner_managed_refresh=True)

    def sdk_instrument(ticker, family, settlement):
        from ppi_client.models.instrument import Instrument
        return Instrument(ticker, family, settlement)

    return PPISharedSessionOwner(
        reader_factory=reader_factory, instrument_factory=sdk_instrument,
        stream_authority=_NoUnverifiedStreamPermit(),
        external_capacity_authority=capacity,
        socket_path=gateway_socket_path(store.path), **catalog,
        settlement_signer=SettlementReceiptSigner(release) if release else None,
    )


@contextmanager
def ppi_gateway_lifetime_lease(socket_path):
    """Cross-PID lock held from BEFORE login to AFTER reader close.

    Unlike the 900s login interlock or per-GET flock, this prevents a second
    gateway worker in this PAPER workspace even after the cooldown expires.
    It does not exclude unrelated legacy jobs or another workspace/account.
    """
    private = Path(socket_path).parent
    if private.is_symlink():
        raise RuntimeError("PPI_GATEWAY_SOCKET_PATH_ALIAS")
    private.mkdir(parents=True, exist_ok=True, mode=0o700)
    if private.is_symlink() or (private.stat().st_mode & 0o077):
        raise RuntimeError("PPI_GATEWAY_SOCKET_DIRECTORY_NOT_PRIVATE")
    lock_path = private / "owner.lock"
    if lock_path.is_symlink():
        raise RuntimeError("PPI_GATEWAY_LIFETIME_LEASE_ALIAS")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                 0o600)
    try:
        metadata = os.fstat(fd)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
                or metadata.st_mode & 0o077):
            raise RuntimeError("PPI_GATEWAY_LIFETIME_LEASE_UNTRUSTED")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("PPI_GATEWAY_LIFETIME_LEASE_HELD") from None
        try:
            _reclaim_stale_gateway_socket_under_lease(Path(socket_path))
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _reclaim_stale_gateway_socket_under_lease(path):
    """Inode-checked AF_UNIX crash cleanup, only after lifetime flock.

    No regular file, symlink, foreign UID, open listener, changed inode or
    ambiguous connection error is ever removed. A SIGKILL leaves the socket
    node; this is the sole supported automatic stale-node recovery.
    """
    try:
        original = os.lstat(path)
    except FileNotFoundError:
        return False
    if (not stat.S_ISSOCK(original.st_mode)
            or original.st_uid != os.geteuid()
            or original.st_nlink != 1
            or original.st_mode & 0o077):
        raise RuntimeError("PPI_GATEWAY_STALE_SOCKET_UNTRUSTED")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(.25)
            probe.connect(str(path))
    except OSError as exc:
        if exc.errno != errno.ECONNREFUSED:
            raise RuntimeError("PPI_GATEWAY_SOCKET_LIVENESS_UNVERIFIED") from None
    else:
        raise RuntimeError("PPI_GATEWAY_SOCKET_LIVE_OWNER")
    try:
        observed = os.lstat(path)
    except FileNotFoundError:
        raise RuntimeError("PPI_GATEWAY_STALE_SOCKET_RACED") from None
    if (observed.st_dev, observed.st_ino, observed.st_mode, observed.st_uid,
            observed.st_nlink, observed.st_ctime_ns) != (
            original.st_dev, original.st_ino, original.st_mode,
            original.st_uid, original.st_nlink, original.st_ctime_ns):
        raise RuntimeError("PPI_GATEWAY_STALE_SOCKET_RACED")
    path.unlink()
    return True


def run_ppi_gateway_worker(store, stop):
    """One dedicated SDK process; NO reader login in any other PAPER child."""
    from rc6_ppi_gateway_reader_adapter import gateway_socket_path
    socket_path = gateway_socket_path(store.path)
    with ppi_gateway_lifetime_lease(socket_path):
        _run_ppi_gateway_owned_loop(store, stop)


def iol_reference_inventory(store, *, now=None, routes=None, daily_only=None, identity_counts=None,
                            spot_catalog=None, row_causes=None, eod_keys_only=False):
    from datetime import datetime, timezone
    from bu_instrument_catalog import iol_spot_catalog
    from rc6_iol_market_gateway import iol_gateway_identities
    from rc6_reference_identity import reference_plan

    now = now or datetime.now(timezone.utc)
    if spot_catalog is None:
        spot_catalog = iol_spot_catalog(store, now=now, include_contracts=True, eod_keys_only=eod_keys_only)
    scan_keys = iol_gateway_identities(spot_catalog)
    # Reference collection needs provider metadata for catalogue candidates before PAPER admission.
    with closing(store.connect()) as connection:
        if eod_keys_only:
            # The reference projection reads only positional columns. Avoid
            # constructing a sqlite3.Row wrapper per observation on this pass.
            connection.row_factory = None
        if not connection.in_transaction:
            connection.execute("BEGIN")
        # This inventory and all downstream consumers use positional fields.
        # Restrict tuple materialization to this cursor; the shared catalogue
        # cut and any independently reviewed rows retain their original factory.
        with closing(connection.cursor()) as cursor:
            cursor.row_factory = None
            inventory = cursor.execute("""SELECT ticker,instrument_type,market,currency,settlement,status,settlement_source
                FROM financial_instrument_catalog""").fetchall()
        reference_keys = reference_plan(connection, inventory, scan_keys, now, routes=routes,
                                        identity_counts=identity_counts, daily_only=daily_only,
                                        row_causes=row_causes)
    verified_t1 = iol_gateway_identities(tuple(row[:5]) for row in inventory
        if row[2] == "BYMA" and row[4] == "A-24HS" and row[5:] == ("AVAILABLE", "PPI_FIELD"))
    return scan_keys, reference_keys, verified_t1


def _iol_gateway_scopes(store, *, now=None, daily_only=None, hints=None, quiet_keys_only=False):
    from datetime import datetime, timezone
    from bu_instrument_catalog import iol_spot_catalog
    from rc6_iol_market_gateway import iol_gateway_identities
    now = now or datetime.now(timezone.utc)
    # Scope/hints consume exact keys and only materialize the current rows they
    # inspect. Keep all SQL, clock, identity and review guards fresh every
    # refresh; reuse only the existing verified static row-digest cache.
    from co_market_sessions_hf6 import byma_paper_spot_phase
    closed = byma_paper_spot_phase(now) == "CLOSED"
    if quiet_keys_only and not _iol_scope_idle(now):
        raise ValueError("IOL_GATEWAY_QUIET_KEYS_OUTSIDE_CLOSED")
    # Known-quiet CLOSED hints use only keys. The existing daily-key projection applies
    # the same identity/clock/review checks without keeping serialized row
    # objects alive during the reference and EXIT projection.
    inventory = iol_spot_catalog(store, now=now, include_contracts=True,
                                 scanner_plan=not quiet_keys_only, eod_keys_only=quiet_keys_only)
    scan_keys, reference_keys, verified_t1 = iol_reference_inventory(
        store, now=now, daily_only=daily_only, spot_catalog=inventory)
    if hints is not None:
        # The trade pool cannot subscribe outside spot OPEN. PREOPEN still
        # prepares its next live hints; CLOSED does not need a repeat of the
        # advisory sector/contract census. Keep native scope refresh intact
        # for dated references, exact late T1 reads and existing EXIT keys.
        if closed:
            hints.clear()
        else:
            try:
                hints.refresh(store, inventory, scan_keys, now)
            except (sqlite3.Error, ValueError, TypeError, KeyError, OSError) as exc:
                # A scheduling hint cannot invalidate the independent EXIT scope.
                hints.clear()
                LOG.warning("IOL_STREAM_CANDIDATE_HINTS_UNVERIFIED: %s", type(exc).__name__)
    exit_keys = _iol_gateway_exit_keys(store)
    return {"scanner": scan_keys, "exit_reader": scan_keys}, exit_keys, reference_keys, verified_t1


def _iol_gateway_exit_keys(store):
    from rc6_iol_market_gateway import iol_gateway_identities
    opened, _ = store.exit_positions()
    return tuple(key for position in opened for key in iol_gateway_identities((
        (position['symbol'], position['asset_class'], position['market'],
         position['currency'], position['settlement']),)))


def _iol_gateway_dormant_scopes(store, *, hints=None):
    # Do not enumerate candidate identities, contracts or reference reviews
    # solely because an IPC owner was started while the market is closed.
    # Independently retain held exact EXIT identities and the wire reserve;
    # accepted dated reference demand can hydrate its complete scope later.
    if hints is not None:
        hints.clear()
    return {"scanner": (), "exit_reader": ()}, _iol_gateway_exit_keys(store), (), ()


def _iol_scope_idle(at):
    """IOL scope admission, not the global PAPER/settlement calendar.

    An unknown or naive clock cannot justify speculative catalogue work.
    BYMA PREOPEN (including its warmup), OPEN and audited exact late T1
    are the only automatic full-scope windows. A3 has its own gateway/feed.
    """
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from iol_shadow_collector_rc6 import exact_t1_observation_phase, is_operational_market_window
    try:
        value = at if isinstance(at, datetime) else datetime.fromisoformat(str(at))
        if value.tzinfo is None or value.utcoffset() is None:
            return True
        return not (byma_paper_spot_phase(value) in {"PREOPEN", "OPEN"}
                    or is_operational_market_window(value)
                    or exact_t1_observation_phase(value) is not None)
    except (ValueError, TypeError, OSError, OverflowError, KeyError):
        return True


def _make_iol_gateway_owner(store, socket_path, *, hints=None, at=None):
    from co_market_sessions_hf6 import byma_paper_spot_open
    from iol_rest_readonly_rc6 import IOLRestReadOnly
    from iol_shadow_collector_rc6 import CollectionPolicy, RateGovernor
    from rc6_iol_market_gateway import IOLMarketGateway
    from rc6_iol_trade_stream import IOLTradeStreamPool

    from rc6_sector_coverage import StreamCandidateHints
    hints = hints if hints is not None else StreamCandidateHints()
    daily = set()
    at = at or datetime.now(timezone.utc)
    dormant = _iol_scope_idle(at)
    if dormant:
        allowed, opened, references, verified_t1 = _iol_gateway_dormant_scopes(store, hints=hints)
    else:
        allowed, opened, references, verified_t1 = _iol_gateway_scopes(
            store, now=at, daily_only=daily, hints=hints)
    config = os.getenv("POROTA_IOL_REST_CONFIG")
    credentials = {"config": config} if config else {}
    setting = os.getenv("POROTA_IOL_READS_PER_MINUTE", "AUTO")
    adaptive = setting == "AUTO"
    # Same-account capture #1305 offered 120 starts/min and saw 130 successful
    # reads. It supplies a startup cadence, not a provider quota.
    if not adaptive and (not setting.isascii() or not setting.isdecimal() or int(setting) < 1):
        raise ValueError("IOL_MARKET_READ_BUDGET_INVALID")
    initial_rate = 120 if adaptive else int(setting)
    market_policy = CollectionPolicy(max_calls_per_minute=initial_rate, min_interval_seconds=60 / initial_rate)
    market_policy.validate()
    rest = IOLRestReadOnly(socket_path.parent / "rest-session",
        governor=RateGovernor(market_policy, max_wait_seconds=1.0, adaptive=adaptive), owner_managed_auth=True,
        **credentials)
    stream = IOLTradeStreamPool(rest.stream_bearer, active=byma_paper_spot_open)
    # Preserve the measured busy-minute reference share within the same budget.
    collector_slots = 20 if initial_rate >= 120 else 0
    owner = IOLMarketGateway(rest, allowed=allowed, opened=opened, socket_path=socket_path,
                            supervisor_pid=os.getppid(), trade_stream=stream,
                            scheduled_references=True, reference_allowed=references, verified_t1=verified_t1,
                            collector_slots_per_minute=collector_slots, daily_only=daily,
                            live_candidates=hints.candidates)
    owner.catalog_projection_mode = "DORMANT_EXIT_ONLY" if dormant else "FULL"
    return owner


# These are scheduler cadences, not market/freshness policy. Never extend
# the operational 15s catalogue refresh or the 5s OPEN supervision clock.
_IOL_SCOPE_ACTIVE_SECONDS = 15
_IOL_SCOPE_IDLE_RETIRE_SECONDS = 60
_PAPER_QUIET_SUPERVISION_SECONDS = 15
_PAPER_QUIET_MARK_SECONDS = 60


def _quiet_paper_window(at):
    """Only a known, entirely non-executable market phase may yield CPU.

    Respect PREOPEN, the BYMA late/limited T+1 collector and the independent
    A3 DLR session. A missing/invalid calendar or clock keeps fast service;
    this function never confers a trading authorization. Daily references,
    including FCI, still have a separate demand path in any phase.
    """
    from co_market_sessions_hf6 import TZ, byma_paper_spot_phase
    from iol_shadow_collector_rc6 import exact_t1_observation_phase, is_operational_market_window
    from rc6_ppi_future_contract_policy import paper_session_state
    import ak_byma_calendar as calendar
    try:
        value = at if isinstance(at, datetime) else datetime.fromisoformat(str(at))
        if value.tzinfo is None or value.utcoffset() is None:
            return False
        if value.astimezone(TZ).year not in calendar.ANIOS_AUDITADOS:
            return False
        return (byma_paper_spot_phase(value) == "CLOSED"
                and not is_operational_market_window(value)
                and exact_t1_observation_phase(value) is None
                and bool(paper_session_state(value)))
    except (ValueError, TypeError, OSError, OverflowError, KeyError):
        return False


def _release_quiet_heap():
    """One best-effort allocator trim on a real idle transition, not on each loop."""
    try:
        import ctypes
        # No object/cache deletion; release only allocator-free pages. On
        # platforms without glibc nothing changes and health is unaffected.
        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (AttributeError, OSError, TypeError):
        pass


class _IOLScopeCadence:
    """Calendar-first scope owner; no periodic full census outside IOL windows.

    Valid scope-dependent reference demands can hydrate a compact full scope
    and retain the original <=15s refresh deadline while actually working.
    After the batch is idle, retire it once, retaining exact existing EXIT
    keys. Unknown calendar never creates an automatic census. Active
    requests preserve their independent native fast path.
    """
    def __init__(self, owner, refresh, retire, *, clock=time.monotonic,
                 wall_clock=lambda: datetime.now(timezone.utc), quiet=_iol_scope_idle,
                 initial_quiet=None):
        self.owner, self.refresh, self.retire = owner, refresh, retire
        self.clock, self.wall_clock, self.quiet = clock, wall_clock, quiet
        self.lock = threading.Lock()
        self.last_success = self.last_attempt = self.last_demand = clock()
        self.last_quiet = quiet(wall_clock()) if initial_quiet is None else initial_quiet
        self.hydrated = not self.last_quiet
        self.failed = False
        self.trim_pending = self.last_quiet

    def ensure(self, *, demand=False):
        if demand and self.last_quiet is False and not self.failed and not self.quiet(self.wall_clock()):
            return True
        with self.lock:
            now, at = self.clock(), self.wall_clock()
            quiet = self.quiet(at)
            transition = quiet != self.last_quiet
            if demand:
                self.last_demand = now
            self.trim_pending = quiet and (self.trim_pending or transition)
            if quiet and not demand:
                # Health polling has no authority to rebuild a full catalogue.
                # Retry only a failed *retirement* at a bounded cadence, or
                # retire an expired demand cut. No DB query when dormant.
                retire = (transition or (self.hydrated
                          and now - self.last_demand >= _IOL_SCOPE_IDLE_RETIRE_SECONDS))
                if not retire or (self.failed and not transition
                                  and now - self.last_attempt < _IOL_SCOPE_ACTIVE_SECONDS):
                    if self.trim_pending and not self.hydrated:
                        _release_quiet_heap()
                        self.trim_pending = False
                    return not self.failed
                action = self.retire
            else:
                if self.failed and not transition and now - self.last_attempt < (1 if demand else 15):
                    return False
                if not (transition or not self.hydrated or self.failed
                        or now - self.last_success >= _IOL_SCOPE_ACTIVE_SECONDS):
                    return True
                action = self.refresh
            self.last_attempt = now
            try:
                action(at)
            except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
                self.owner.note_scope_refresh_failed()
                self.failed = True
                self.last_quiet = quiet
                self.last_attempt = self.clock()
                # If retirement failed, retain hydrated=True so the next
                # bounded idle poll may retire the old scope; native windows
                # still block access. A failed lazy load cannot authorize reads.
                LOG.warning("IOL_GATEWAY_CATALOG_REFRESH_FAILED: %s",
                            getattr(exc, "sqlite_errorname", type(exc).__name__))
                return False
            self.failed = False
            self.last_success = self.clock()
            self.last_quiet = quiet
            self.hydrated = action is self.refresh
            if not self.hydrated:
                _release_quiet_heap()
                self.trim_pending = False
            return True


def run_iol_gateway_worker(store, stop):
    from rc6_iol_market_gateway import iol_gateway_socket_path
    from rc6_sector_coverage import StreamCandidateHints

    socket_path = iol_gateway_socket_path(store.path)
    with ppi_gateway_lifetime_lease(socket_path):
        hints = StreamCandidateHints()
        initial_at = datetime.now(timezone.utc)
        owner = _make_iol_gateway_owner(store, socket_path, hints=hints, at=initial_at)
        def refresh(at):
            daily = set()
            allowed, opened, references, verified_t1 = _iol_gateway_scopes(
                store, now=at, daily_only=daily, hints=hints, quiet_keys_only=_iol_scope_idle(at))
            owner.refresh_scope(allowed, opened=opened, reference_allowed=references,
                                verified_t1=verified_t1, daily_only=daily,
                                live_candidates=hints.candidates)
            owner.catalog_projection_mode = "FULL"

        def retire(at):
            allowed, opened, references, verified_t1 = _iol_gateway_dormant_scopes(store, hints=hints)
            owner.refresh_scope(allowed, opened=opened, reference_allowed=references,
                                verified_t1=verified_t1, daily_only=(),
                                live_candidates=())
            owner.catalog_projection_mode = "DORMANT_EXIT_ONLY"

        cadence = _IOLScopeCadence(owner, refresh, retire, initial_quiet=_iol_scope_idle(initial_at))
        owner.scope_refresh_on_demand = lambda: cadence.ensure(demand=True)
        owner.start()
        trade_stop = threading.Event()
        trade_reader = threading.Thread(target=owner.trade_stream.run, args=(trade_stop,),
                                        name="iol-owner-trade-stream", daemon=True)
        trade_reader.start()
        server = threading.Thread(target=owner.serve_forever, daemon=True,
                                  name="iol-owner-unix-server")
        server.start()
        try:
            while not stop.wait(1):
                if not server.is_alive():
                    raise RuntimeError("IOL_GATEWAY_SERVER_THREAD_EXITED")
                cadence.ensure()
        finally:
            trade_stop.set()
            if server.is_alive():
                owner.shutdown()
                server.join(timeout=5)
                if server.is_alive():
                    raise RuntimeError("IOL_GATEWAY_SOCKET_DRAIN_UNVERIFIED")
            owner.close()
            trade_reader.join(timeout=5)


def _start_ppi_gateway_server(owner):
    owner.start_gateway()
    server_thread = threading.Thread(
        target=owner.serve_gateway_forever,
        name="ppi-single-owner-unix-server", daemon=True)
    server_thread.start()
    return server_thread


def _close_ppi_gateway_server(owner, server_thread):
    if server_thread is not None and server_thread.is_alive():
        owner.shutdown_gateway()
        server_thread.join(timeout=5)
        if server_thread.is_alive():
            # Never restore the guard while a listener can dispatch reads.
            raise RuntimeError("PPI_GATEWAY_SOCKET_DRAIN_UNVERIFIED")
    owner.close_gateway()  # refuses an in-flight wire executor


def _run_ppi_gateway_owned_loop(store, stop):
    from rc6_scanner_login_interlock import ScannerLoginInterlock
    from rc6_ppi_shared_session_owner import (
        AUTH_COOLDOWN_SECONDS, complete_ppi_catalog_publication,
    )
    interlock = ScannerLoginInterlock(store.path, AUTH_COOLDOWN_SECONDS)
    next_attempt = 0.0
    while not stop.is_set():
        if time.monotonic() < next_attempt:
            stop.wait(5)
            continue
        owner = None
        server_thread = None
        try:
            # Validate source and PAPER identity BEFORE reserving a login.
            observed_publication = complete_ppi_catalog_publication(store.path)
            owner = _make_ppi_gateway_owner(store)
            decision = interlock.reserve()
            if decision != "ALLOWED":
                raise RuntimeError("PPI_GATEWAY_LOGIN_INTERLOCK_" + decision)
            owner.open_once()  # the only login_api in these four children
            server_thread = _start_ppi_gateway_server(owner)
            status = owner.status()
            _best_effort_runtime_event(store, "PPI_GATEWAY_OWNER_OPEN",
                "pid=" + str(status["owner_pid"]) +
                ";generation=" + status["session_generation"] +
                ";login_count=1;provider_quota=UNKNOWN;runtime_global=NO_VERIFICADO")
            while not stop.wait(5):
                if not server_thread.is_alive():
                    raise RuntimeError("PPI_GATEWAY_SERVER_THREAD_EXITED")
                status = owner.status()
                if status["session_recovery_pending"]:
                    refresh = owner.refresh_invalid_session()
                    if refresh:
                        _best_effort_runtime_event(store, "PPI_GATEWAY_AUTH_REFRESH", refresh)
                    if owner.session_recovery_due():
                        _best_effort_runtime_event(store, "PPI_GATEWAY_AUTH_RECOVERY", "PPI_HTTP_401")
                        break
                    continue
                try:
                    publication = complete_ppi_catalog_publication(store.path)
                    if publication is None or publication == observed_publication:
                        continue
                    catalog = _ppi_gateway_catalog(
                        store, expected_publication=publication)
                except ValueError as exc:
                    if str(exc) in {"PPI_PRIMARY_CATALOG_UNAVAILABLE",
                                    "PPI_PRIMARY_CATALOG_PUBLICATION_CHANGED"}:
                        # Keep the existing complete snapshot on a transient
                        # read or a newer catalog write. Check the marker again.
                        continue
                    _best_effort_runtime_event(
                        store, "PPI_GATEWAY_CATALOG_HOLD", type(exc).__name__)
                    raise
                digest = catalog["catalog_source_digest"]
                if digest != status["catalog_source_digest"]:
                    if not owner.begin_gateway_catalog_refresh():
                        continue
                    _close_ppi_gateway_server(owner, server_thread)
                    server_thread = None
                    if stop.is_set():
                        break
                    owner.bind_refreshed_gateway_catalog(**catalog)
                    server_thread = _start_ppi_gateway_server(owner)
                    _best_effort_runtime_event(
                        store, "PPI_GATEWAY_CATALOG_REFRESHED", digest)
                observed_publication = publication
        except Exception as exc:
            LOG.warning("PPI_GATEWAY_HOLD:%s", type(exc).__name__)
            _best_effort_runtime_event(store, "PPI_GATEWAY_HOLD", type(exc).__name__)
            next_attempt = time.monotonic() + AUTH_COOLDOWN_SECONDS
        finally:
            if owner is not None:
                _close_ppi_gateway_server(owner, server_thread)
                if owner.status()["state"] in {"OPEN", "CATALOG_REFRESH"}:
                    owner.close()


def _sqlite_contention(exc):
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = str(getattr(exc, "sqlite_errorname", "") or "").upper()
    msg = str(exc).lower()
    return code in {"SQLITE_BUSY", "SQLITE_LOCKED"} or "database is locked" in msg or "database table is locked" in msg


def _reader_status_write(store, state, detail=""):
    """Bounded health write; transient SQLite contention cannot kill exit-reader."""
    try:
        # sqlite3's transaction context commits or rolls back, but does not close.
        # Close after that context exits so WAITING_MARKET cannot accumulate FDs.
        with closing(sqlite3.connect(store.path, timeout=0.35)) as connection:
            with connection:
                connection.execute("PRAGMA busy_timeout=350")
                connection.execute(
                    "INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,?,?)",
                    (now_iso(), str(state), str(detail)[:500]),
                )
        return True
    except sqlite3.OperationalError as exc:
        if _sqlite_contention(exc):
            LOG.warning("EXIT_READER_STATUS_SQLITE_CONTENTION:%s",
                        getattr(exc, "sqlite_errorname", "SQLITE_LOCKED"))
            return False
        raise


def _best_effort_runtime_event(store, event_type, detail, paper_id=None):
    """Diagnostic persistence must not turn a lock into an exit-reader crash."""
    try:
        store.event(event_type, detail, paper_id)
        return True
    except sqlite3.OperationalError as exc:
        if _sqlite_contention(exc):
            LOG.warning("%s_DB_EVENT_DROPPED_SQLITE_CONTENTION:%s", event_type, detail)
            return False
        raise


def _best_effort_supervisor_heartbeat(supervisor, at, state, detail):
    """A contended health write must not terminate the independent exit clock.

    Admission reads the durable heartbeat and fails closed while it is stale.
    The next clock iteration retries supervision and its heartbeat.
    """
    try:
        supervisor.heartbeat(at, state, detail)
        return True
    except sqlite3.OperationalError as exc:
        if not _sqlite_contention(exc):
            raise
        LOG.warning("EXIT_SUPERVISOR_HEARTBEAT_SQLITE_CONTENTION:%s",
                    getattr(exc, "sqlite_errorname", "SQLITE_LOCKED"))
        return False



def broker_from_environment(store, **overrides):
    portfolio_reference = os.getenv("PAPER_RISK_PER_TRADE", "0.002")
    values = dict(
        initial_cash=os.getenv("PAPER_INITIAL_CAPITAL_ARS", "1000000"),
        initial_cash_usd=os.getenv("PAPER_INITIAL_CAPITAL_USD", "0"),
        initial_cash_by_currency={"USD_MEP": os.getenv("PAPER_INITIAL_CAPITAL_USD_MEP", "0"),
                                  "USD_CCL": os.getenv("PAPER_INITIAL_CAPITAL_USD_CCL", "0")},
        risk_pct=portfolio_reference,
        max_positions=os.getenv("PAPER_MAX_OPEN_POSITIONS", "5"),
        max_position_pct=os.getenv("PAPER_MAX_POSITION_PCT", "0.25"),
        max_total_exposure_pct=os.getenv("PAPER_MAX_TOTAL_EXPOSURE_PCT", "0.60"),
        clock_fn=now_iso, session_policy=_role_component("PaperSessionPolicy")(), require_supervisor=True,
        quote_max_age_seconds=int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS", "120")),
        trade_max_age_seconds=int(os.getenv("PAPER_TRADE_MAX_AGE_SECONDS", "900")),
        signal_min_samples=int(os.getenv("PAPER_SIGNAL_MIN_SAMPLES", "6")),
        signal_window_minutes=int(os.getenv("PAPER_SIGNAL_WINDOW_MINUTES", "90")),
        score_threshold=os.getenv("PAPER_SCORE_THRESHOLD", "0.62"),
        ai_mode=os.getenv("PAPER_AI_GATE_MODE", "OFF"),
        economics_mode=os.getenv("PAPER_ECONOMIC_GATE_MODE", "SHADOW"),
        min_net_reward_risk=os.getenv("PAPER_MIN_NET_REWARD_RISK", "1.20"),
        stop_loss_pct=os.getenv("PAPER_STOP_LOSS_PCT", "0.02"),
        target_gain_pct=os.getenv("PAPER_TARGET_GAIN_PCT", "0.05"),
        daily_loss_pct=os.getenv('MAX_DAILY_LOSS_PCT','2.5'),
        daily_soft_stop_pct=os.getenv('PAPER_DAILY_SOFT_STOP_PCT'))
    values.update(overrides)
    # All strategies share one ledger/technical cap, even when scalping
    # supplies a narrower risk_pct for its individual position size.
    values["emergency_reference_risk_pct"] = portfolio_reference
    return _role_component("PaperBroker")(store, **values)


class ChildProcesses:
    """Reinicia sólo el hijo caído; no espera su trabajo para avanzar el reloj."""
    def __init__(self, commands, *, cooldown_seconds=30, startup_grace_seconds=25,
                 spawn=subprocess.Popen, clock=time.monotonic):
        self.commands, self.cooldown = commands, cooldown_seconds
        self.spawn, self.clock = spawn, clock
        # El scanner recibe el primer acceso a SQLite/PPI. Arrancar todos los
        # consumidores juntos generaba I/O local antes de su primer pulso.
        started = self.clock()
        self.processes = {}
        self._gateway_registered = {}
        self._gateway_generation = None
        self._gateway_registration_due = started
        gateway_roles = {"iol_gateway", "ppi_gateway"}.intersection(commands)
        if len(gateway_roles) > 1:
            raise ValueError("RC6_MULTIPLE_MARKET_GATEWAYS")
        self.gateway_role = next(iter(gateway_roles), None)
        from rc6_fixed_income_sale_authority import deployed_exit_signing_model
        from rc6_fixed_income_sale_witness import ExitReaderKeyChannel

        model = deployed_exit_signing_model() if "exit_reader" in commands else None
        self.exit_sale = ExitReaderKeyChannel(model) if model else None
        self.health = {name: {"state": "STARTUP_WAIT", "pid": None,
            "restarts": 0, "spawn_failures": 0, "started_at": None,
            "last_exit_at": None, "last_error": None} for name in commands}
        first = self.gateway_role or "scanner"
        # Gateway owns the session first; scanner must still precede the
        # read-only shadow workload to avoid simultaneous startup SQLite IO.
        self.next_start = {
            name: (started if name == first else started + startup_grace_seconds * (
                2 if name in {"dynamic_shadow", "paper_operational_selector"} and self.gateway_role else 1))
            for name in commands
        }

    def poll(self):
        now = self.clock()
        for name, command in self.commands.items():
            process = self.processes.get(name)
            if process is not None and process.poll() is not None:
                if name == "exit_reader" and self.exit_sale:
                    self.exit_sale.clear()
                if name == "scanner" and self.exit_sale:
                    self.exit_sale.close_scanner()
                self.processes.pop(name)
                self.next_start[name] = now + self.cooldown
                self.health[name].update(state="CRASH_BACKOFF", pid=None,
                    restarts=self.health[name]["restarts"] + 1,
                    last_exit_at=now_iso(), last_error="CHILD_EXITED")
            if name not in self.processes and now >= self.next_start.get(name, 0):
                try:
                    launch = self.spawn
                    if self.exit_sale and name == "exit_reader":
                        self.processes[name] = self.exit_sale.launch(launch, command, cwd=ROOT)
                    elif self.exit_sale and name == "scanner":
                        self.processes[name] = self.exit_sale.launch_scanner(launch, command, cwd=ROOT)
                    else:
                        self.processes[name] = launch(command, cwd=ROOT)
                    self.health[name].update(state="RUNNING",
                        pid=getattr(self.processes[name], "pid", None),
                        started_at=now_iso(), last_error=None)
                    if name in {self.gateway_role, "scanner", "exit_reader", "intraday_scalping"}:
                        # A fresh PID/role must be registered immediately;
                        # an earlier owner-status poll may have deferred its
                        # next census for 15s before this child even existed.
                        self._gateway_registration_due = now
                except OSError:
                    self.next_start[name] = now + self.cooldown
                    self.health[name].update(state="SPAWN_FAILED", pid=None,
                        spawn_failures=self.health[name]["spawn_failures"] + 1,
                        last_error="CHILD_SPAWN_FAILED")
        if self.gateway_role and now >= self._gateway_registration_due:
            self._register_gateway_clients(now)
        if self.exit_sale:
            self.exit_sale.poll(self.processes.get("exit_reader"))
            self.exit_sale.sync_scanner_pin()

    def _register_gateway_clients(self, now):
        """Only runtime parent registers real child PID + Linux start tick.

        The gateway independently compares our AF_UNIX SO_PEERCRED PID to its
        captured parent PID. Failed registration leaves children denied; no
        consumer gains a provider credential or retries a local login.
        """
        roles = {"scanner": "scanner", "exit_reader": "exit_reader", "intraday_scalping": "scalping"}
        try:
            from rc6_ppi_shared_feed import (ReadOnlyUnixFeedClient,
                                             ReadOnlyUnixFeedServer)
            gateway = self.processes.get(self.gateway_role)
            if gateway is None or gateway.poll() is not None:
                raise RuntimeError("RC6_GATEWAY_PROCESS_NOT_RUNNING")
            if self.gateway_role == "iol_gateway":
                from rc6_iol_market_gateway import IOLGatewayClient, iol_gateway_socket_path

                client = IOLGatewayClient(socket_path=iol_gateway_socket_path(database_path()),
                                          timeout_seconds=.4)
            else:
                from rc6_ppi_gateway_reader_adapter import gateway_socket_path

                client = ReadOnlyUnixFeedClient(socket_path=gateway_socket_path(database_path()),
                                                timeout_seconds=.4)
            status = client.owner_status()
            if self.gateway_role == "iol_gateway" and status.get("owner_pid") != gateway.pid:
                raise RuntimeError("IOL_GATEWAY_SUPERVISED_PID_MISMATCH")
            if self.gateway_role == "ppi_gateway" and "settlement_signer_public_key" in status:
                from rc6_ppi_native_request_receipt import pin_gateway_signer

                try:
                    pin_gateway_signer(database_path(), status, expected_pid=gateway.pid)
                except (OSError, ValueError) as exc:
                    # A broken settlement pin blocks only new settlement
                    # authority. Existing PPI/EXIT roles still register.
                    LOG.warning("PPI_SETTLEMENT_SIGNER_HOLD:%s", type(exc).__name__)
            generation = status["session_generation"]
            if generation != self._gateway_generation:
                self._gateway_registered.clear()
                self._gateway_generation = generation
            waiting = False
            for child_name, role in roles.items():
                child = self.processes.get(child_name)
                if child is None or child.poll() is not None:
                    continue
                pid = getattr(child, "pid", None)
                birth_tick = ReadOnlyUnixFeedServer.process_starttime(pid)
                if birth_tick is None:
                    waiting = True
                    continue
                identity = (pid, birth_tick, generation)
                if self._gateway_registered.get(role) == identity:
                    continue
                client.register_client(role, pid=pid, proc_starttime=birth_tick)
                self._gateway_registered[role] = identity
            self._gateway_registration_due = now + (2 if waiting else 15)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            self._gateway_registration_due = now + 2

    def snapshot(self):
        return {name: dict(value) for name, value in self.health.items()}

    def close(self):
        if self.exit_sale:
            self.exit_sale.close_scanner()
            self.exit_sale.clear()
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
        for name, process in self.processes.items():
            try:
                # A sealed audit must drain within30s before orderly stop.
                # Signals were sent to ALL children above; financial readers
                # retain their existing5s rule and are not held by SHADOW.
                process.wait(timeout=35 if name == 'dynamic_shadow' else 5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        for value in self.health.values():
            value.update(state="STOPPED", pid=None)


def publish_child_health(store, children, *, recorded_at):
    """Atomic allowlisted child health; generation evidence is checked separately."""
    # Source pins supplied by the verified release are authoritative. Do not
    # reread/parse the potentially large provenance document every heartbeat
    # when both pins already exist. The fallback still has its original
    # bounds and invalid/missing pins still fail the health contract.
    sha = os.getenv("POROTA_BUILD_SHA")
    tree = os.getenv("POROTA_CANDIDATE_TREE_SHA")
    if not sha or not tree:
        metadata = {}
        try:
            path = ROOT / "POROTA_SOURCE_PROVENANCE.json"
            if path.is_file() and not path.is_symlink() and path.stat().st_size < 32 * 1024**2:
                metadata = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        sha = sha or metadata.get("candidate_sha") or metadata.get("source_sha")
        tree = tree or metadata.get("candidate_tree_sha") or metadata.get("source_tree_sha")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        sha = None
    if not isinstance(tree, str) or not re.fullmatch(r"[0-9a-f]{40}", tree):
        tree = None
    iol = getattr(children, "gateway_role", None) == "iol_gateway"
    budget_observation = {"status": "NOT_APPLICABLE" if iol else "UNVERIFIED"}
    if not iol:
        try:
            from rc6_ppi_global_budget import runtime_budget_snapshot
            budget_observation = runtime_budget_snapshot(store.path, as_of=recorded_at)
        except (ImportError, OSError, ValueError, sqlite3.Error):
            pass
    payload = {"schema": "rc6.runtime-child-health.v1", "recorded_at": recorded_at,
        "ppi_budget": budget_observation, "market_provider": "IOL_REST" if iol else "PPI",
        "source_sha": sha, "candidate_tree_sha": tree,
        "children": children.snapshot(), "mode": "PRODUCTION_PAPER",
        "real_orders_sent": 0, "real_routes": "NOT_CALLED"}
    if getattr(children, "exit_sale", None):
        payload["fixed_income_sale"] = children.exit_sale.status()
    root = artifact_root(store.path)
    root.mkdir(parents=True, exist_ok=True)
    target = root / "runtime-health.json"
    if root.is_symlink() or target.is_symlink() or target.exists() and target.stat().st_nlink != 1:
        raise ValueError("RUNTIME_CHILD_HEALTH_PATH_ALIAS")
    fd, temporary = tempfile.mkstemp(prefix=".runtime-health-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return payload


# A quiet valuation may be skipped only for an exactly sampled, bounded simple
# ledger. This is not evidence of entry readiness and is never an input to risk,
# execution or settlement. More complex ledgers retain full periodic valuation.
_PAPER_QUIET_MARK_WATCHDOG_SECONDS = 300
_PAPER_QUIET_MARK_ROWS = 8192
_PAPER_QUIET_MARK_BYTES = 16 * 1024 * 1024
_PAPER_QUIET_CUT_SECONDS = 0.5
_PAPER_QUIET_CUT_BUSY_MS = 250
# All rows, including history: ordinary spot fills/receivables, caucion
# positions/receipts/restated fees, and FCI lifecycle/immutable cash/NAV events.
# Do not inspect the market universe or unrelated heartbeats/decisions.
_PAPER_QUIET_MARK_TABLES = (
    ("paper_workspace", "id", ("created_at",), False),
    ("paper_positions", "paper_id", ("opened_at", "closed_at"), True),
    ("paper_fills", "id", ("filled_at",), True),
    ("paper_spot_sales", "fill_id", ("available_at",), True),
    ("paper_sale_receivables", "paper_id", ("available_at",), True),
    ("paper_cauciones", "paper_id", ("opened_at", "maturity_at", "settled_at"), True),
    ("paper_caucion_admin_cancellations", "paper_id", ("cancelled_at",), True),
    ("paper_caucion_fee_restatements", "paper_id", ("known_at_utc",), False),
    ("paper_caucion_fee_restatement_origin", "id", (), False),
    ("paper_family_lifecycle", "lifecycle_id", ("updated_at",), True),
    ("paper_family_lifecycle_events", "rowid", ("occurred_at",), True),
)
# These projections may read held market books or additional native/terminal
# proof. Never assume that a signature of the simple ledger covers them.
_PAPER_QUIET_MARK_COMPLEX = {
    "paper_admin_cancellations", "paper_fi_lots", "paper_fi_economic_events",
    "paper_fi_cash_entries", "paper_fi_native_sales", "paper_fi_admin_cancellations",
    "paper_fi_native_exits", "paper_future_positions", "paper_future_marks",
}


def _a3_entry_year_verified(at):
    # Match the exact frozen admission_error year. Unlike the physical A3
    # session predicate this is entry/reference-discovery authority, not
    # authority to block an already-held contract's EXIT.
    from rc6_ppi_future_contract_policy import A3_TZ
    value = at if isinstance(at, datetime) else datetime.fromisoformat(str(at))
    if value.utcoffset() is None:
        raise ValueError("FUTURES_SESSION_TIME_NAIVE")
    return value.astimezone(A3_TZ).year == 2026


def _controller_a3_feed_allowed(store, at):
    """Known calendar or actual held EXIT during a possible A3 physical session.

    Use one indexed, read-only holding check on the controller clock, not on
    each native frame/receive. Unknown ledger/clock retains EXIT availability
    but never confers new-entry permission.
    """
    from rc6_ppi_future_contract_policy import paper_session_state
    try:
        if _a3_entry_year_verified(at):
            return True  # native feed still enforces its own physical clock
        if paper_session_state(at):
            return False
        with closing(store.connect()) as c:
            return c.execute("""SELECT 1 FROM paper_future_positions
                WHERE status='ACTIVE' LIMIT 1""").fetchone() is not None
    except (sqlite3.Error, ValueError, TypeError, OSError, AttributeError, OverflowError):
        return True  # fail-conservative for existing EXIT obligations


def _controller_quiet_window(at, *, a3_feed_allowed=False):
    """The calendar gates speculative work, not existing cash/EXIT duties."""
    if _quiet_paper_window(at):
        return True
    from co_market_sessions_hf6 import TZ
    import ak_byma_calendar as calendar
    try:
        value = at if isinstance(at, datetime) else datetime.fromisoformat(str(at))
        if value.utcoffset() is None:
            return False  # invalid clock: retain original supervision cadence
        # An unaudited calendar is not an OPEN reason. In a possible A3
        # physical session with held (or uncertain) EXIT state retain 5s.
        return (value.astimezone(TZ).year not in calendar.ANIOS_AUDITADOS
                and not _a3_entry_year_verified(value) and not a3_feed_allowed)
    except (ValueError, TypeError, OSError, OverflowError, KeyError):
        return False


def _controller_futures_status(feed, at):
    """No entry-routing observation outside the independent A3 admission calendar."""
    from rc6_ppi_future_contract_policy import paper_session_state
    try:
        blocked = (paper_session_state(at) if _a3_entry_year_verified(at)
                   else "FUTURES_CALENDAR_YEAR_UNVERIFIED")
    except (ValueError, TypeError, OSError, OverflowError):
        blocked = "FUTURES_SESSION_CLOCK_UNVERIFIED"
    # Existing held contracts use broker.supervise_futures independently.
    return (blocked, {}) if blocked else feed.observation(at)


def _quiet_mark_clock(at):
    from co_market_sessions_hf6 import (TZ, BYMA_EOD_FLOOR_EFFECTIVE_DATE,
        BYMA_PAPER_SPOT_CLOSE, BYMA_T1_EQUITY_SOURCE)
    from ak_byma_calendar import es_dia_habil_operativo
    from datetime import timedelta
    point = at if isinstance(at, datetime) else datetime.fromisoformat(str(at))
    if point.utcoffset() is None:
        raise ValueError("PAPER_MARK_CLOCK_UNVERIFIED")
    local = point.astimezone(TZ)
    # Preserve the actual 2-minute close sampling window of
    # rc6_monthly_learning.record_equity_close; not the EOD publication floor.
    day = local.date()
    close = datetime.combine(day, BYMA_T1_EQUITY_SOURCE.regular_close
        if day >= BYMA_EOD_FLOOR_EFFECTIVE_DATE else BYMA_PAPER_SPOT_CLOSE, TZ)
    closing_window = es_dia_habil_operativo(day) and close <= local <= close + timedelta(minutes=2)
    return point, day, closing_window


def _paper_quiet_valuation_cut(store, at):
    """One read-only capped financial cut; None means do the normal full mark.

    Not a substitute for reconciliation. Only retained after a successful full
    mark, sampled *before* it to avoid losing a concurrent economic commit.
    Clocked rows contribute an explicit next deadline as well as their values.
    Active spot/futures, native FI, cancellation proof, unknown schema or an
    oversized ledger retain the previous conservative periodic projection.
    """
    import hashlib
    deadline_monotonic = time.monotonic() + _PAPER_QUIET_CUT_SECONDS
    def time_exhausted():
        return time.monotonic() >= deadline_monotonic
    try:
        instant, day, _ = _quiet_mark_clock(at)
        revision = hashlib.sha256(day.isoformat().encode("ascii"))
        next_due = None
        remaining = _PAPER_QUIET_MARK_ROWS
        remaining_bytes = _PAPER_QUIET_MARK_BYTES
        with closing(store.connect()) as c, c:
            # Verified PaperStore connection plus a local query-only fence;
            # SQLite operations and the incremental digest share a deadline.
            # OS I/O itself is not interruptible by SQLite, so check again
            # immediately after any returned row/statement as well.
            c.execute("PRAGMA query_only=ON")
            c.execute(f"PRAGMA busy_timeout={_PAPER_QUIET_CUT_BUSY_MS}")
            c.set_progress_handler(lambda: int(time_exhausted()), 1000)
            if time_exhausted():
                raise TimeoutError("PAPER_QUIET_CAUSAL_CUT_TIMEOUT")
            c.execute("BEGIN")
            names = {r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if any(table not in names for table, _, _, required in _PAPER_QUIET_MARK_TABLES
                   if required):
                return None
            # A missing required specialized base table is not an empty ledger.
            required_complex = {"paper_fi_lots", "paper_fi_economic_events",
                "paper_fi_cash_entries", "paper_future_positions", "paper_future_marks"}
            if not required_complex <= names:
                return None
            for table in sorted(_PAPER_QUIET_MARK_COMPLEX & names):
                if time_exhausted():
                    raise TimeoutError("PAPER_QUIET_CAUSAL_CUT_TIMEOUT")
                if c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    return None
            # Spot quality can age or change due to an exact held book. Native
            # FI and cancellation history has independent receipt dependencies.
            # Keep those on the full mark path rather than hashing the feed.
            if c.execute("SELECT 1 FROM paper_positions LIMIT 1 OFFSET ?",
                         (_PAPER_QUIET_MARK_ROWS,)).fetchone():
                return None
            if c.execute("""SELECT 1 FROM paper_positions
                WHERE status IS NOT 'CLOSED' OR asset_class IN
                ('BONOS','LETRAS','OBLIGACIONES','ON') LIMIT 1""").fetchone():
                return None
            for table, ordering, clocks, _ in _PAPER_QUIET_MARK_TABLES:
                if time_exhausted():
                    raise TimeoutError("PAPER_QUIET_CAUSAL_CUT_TIMEOUT")
                if table not in names:
                    revision.update((table + ":ABSENT\n").encode("ascii"))
                    continue
                # Fixed table and order identifiers; never interpolate user data.
                cursor = c.execute(f"SELECT * FROM {table} ORDER BY {ordering} LIMIT ?",
                                   (remaining + 1,))
                fields = tuple(col[0] for col in cursor.description)
                if any(field not in fields for field in clocks):
                    return None
                revision.update(repr((table, fields)).encode("utf-8"))
                for row in cursor:
                    if time_exhausted():
                        raise TimeoutError("PAPER_QUIET_CAUSAL_CUT_TIMEOUT")
                    remaining -= 1
                    if remaining < 0:
                        return None
                    raw = repr(tuple(row)).encode("utf-8")
                    remaining_bytes -= len(raw)
                    if remaining_bytes < 0:
                        return None
                    revision.update(len(raw).to_bytes(8, "big"))
                    revision.update(raw)
                    for field in clocks:
                        value = row[fields.index(field)]
                        if value is None:
                            continue
                        deadline = datetime.fromisoformat(str(value))
                        if deadline.utcoffset() is None:
                            return None
                        passed = deadline <= instant
                        revision.update(b"1" if passed else b"0")
                        if not passed and (next_due is None or deadline < next_due):
                            next_due = deadline
                    if table == "paper_positions":
                        closed_at = row[fields.index("closed_at")]
                        if not closed_at or datetime.fromisoformat(str(closed_at)) > instant:
                            return None  # PIT-open despite current CLOSED status
                    if table == "paper_family_lifecycle" and row[fields.index("family")] == "FUTUROS":
                        return None
        if time_exhausted():
            raise TimeoutError("PAPER_QUIET_CAUSAL_CUT_TIMEOUT")
        return revision.digest(), next_due
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
        if time_exhausted():
            LOG.warning("PAPER_QUIET_CAUSAL_CUT_TIMEOUT; full reconciliation fallback")
        return None


class _PaperQuietValuation:
    """A bounded causal scheduler; never advances its successful checkpoint on failure."""

    def __init__(self):
        self.last_mark = self.last_probe = self.last_wall = None
        self.last_day = None
        self.revision = None
        self.next_due = None

    def due(self, store, at, now, *, quiet, transition):
        try:
            point, day, closing_window = _quiet_mark_clock(at)
        except (ValueError, TypeError, OverflowError):
            # Retain the original full periodic behavior; no proof to skip.
            point, day, closing_window = None, None, False
        rolled_back = point is not None and self.last_wall is not None and point < self.last_wall
        self.last_wall = point
        boundary = day != self.last_day or rolled_back
        self.last_day = day
        age = float("inf") if self.last_mark is None else now - self.last_mark
        if not quiet or closing_window or point is None:
            self.revision = self.next_due = self.last_probe = None
            return (transition or boundary or age >= 30), None
        deadline = self.next_due is not None and self.next_due <= point
        probe_due = (transition or boundary or deadline or self.last_probe is None
                     or now - self.last_probe >= _PAPER_QUIET_MARK_SECONDS
                     or age >= _PAPER_QUIET_MARK_WATCHDOG_SECONDS)
        if not probe_due:
            return False, None
        self.last_probe = now
        cut = _paper_quiet_valuation_cut(store, point)
        self.next_due = cut[1] if cut else None
        # No supported proof means no new optimization. A successful mark at
        # least every previous 60s remains mandatory in complex/unknown ledgers.
        changed = cut is not None and cut[0] != self.revision
        due = (transition or boundary or self.last_mark is None or
               changed or cut is None
               or age >= _PAPER_QUIET_MARK_WATCHDOG_SECONDS)
        return due, cut

    def marked(self, now, cut):
        self.last_mark = now
        self.revision = cut[0] if cut else None
        self.next_due = cut[1] if cut else None

    def failed(self):
        # Do not consume the input revision or hold off a retry after failure.
        self.last_probe = None
        self.revision = None
        self.last_mark = None


def run_clock(store, children, stop, *, clock_fn=now_iso, interval=5):
    from rc6_performance.controller_timing import ControllerTiming, emit_controller_timing

    broker = broker_from_environment(store, clock_fn=clock_fn)
    # Operator-approved Performance ingestion disable: this optional exit
    # telemetry would otherwise keep writing to the capped evidence database
    # even after the dedicated capture child is removed. EXIT stays active.
    supervisor = _role_component("PositionExitSupervisor")(broker, clock_fn=clock_fn,
        session_policy=broker.session_policy,
        max_hold_minutes=int(os.getenv("PAPER_MAX_HOLD_MINUTES", "360")), telemetry=None)
    future_feed = None
    future_thread = None
    future_authorized = threading.Event()
    if getattr(children, "gateway_role", None) == "iol_gateway":
        from functools import partial
        from rc6_futures_visor import VisorFuturesFeed
        from rc6_paper_admission_gate import visor_futures_admission_guard

        if _controller_a3_feed_allowed(store, clock_fn()):
            future_authorized.set()
        future_feed = VisorFuturesFeed(book_seconds=broker.quote_max_age_seconds,
                                      trade_seconds=broker.trade_max_age_seconds,
                                      session_allowed=future_authorized.is_set)
        broker.a3_future_feed = future_feed
        broker.admission_guard = partial(visor_futures_admission_guard, feed=future_feed)
        future_thread = threading.Thread(target=future_feed.serve, args=(stop,), daemon=True,
                                         name="porota-a3-futures-data")
        future_thread.start()
    processed_futures = {}
    last_futures_status = None
    valuation = _PaperQuietValuation()
    last_supervision = last_quiet = None
    last_timing = None
    try:
        while not stop.is_set():
            cycle_started = time.monotonic()
            timing = ControllerTiming()
            with timing.stage("children_poll"):
                children.poll()
            try:
                with timing.stage("children_health"):
                    publish_child_health(store, children, recorded_at=clock_fn())
            except Exception:
                # Missing/stale health evidence fails the deploy gate, while
                # local IO failure must not interrupt existing-position exits.
                LOG.warning("RUNTIME_CHILD_HEALTH_PUBLICATION_FAILED")
            calendar_at = clock_fn()
            if future_feed is not None:
                a3_feed_allowed = _controller_a3_feed_allowed(store, calendar_at)
                if a3_feed_allowed:
                    future_authorized.set()
                else:
                    future_authorized.clear()
            quiet = (future_feed is not None and
                     _controller_quiet_window(calendar_at, a3_feed_allowed=a3_feed_allowed))
            transition = quiet != last_quiet
            supervision_due = (not quiet or transition or last_supervision is None
                               or cycle_started - last_supervision >= _PAPER_QUIET_SUPERVISION_SECONDS)
            try:
                if supervision_due:
                    with timing.stage("spot_supervisor"):
                        supervisor.tick()
                    if future_feed is not None:
                        with timing.stage("future_feed"):
                            try:
                                active = None
                                state, quotes = _controller_futures_status(future_feed, clock_fn())
                                status = (state, tuple(sorted(quotes)))
                                if status != last_futures_status and _best_effort_runtime_event(
                                    store, "A3_FUTURES_PAPER_SOURCE",
                                    json.dumps({"state": state, "observed_contracts": status[1]}, sort_keys=True),
                                ):
                                    last_futures_status = status
                                for symbol, quote in quotes.items():
                                    evidence = quote.a3_book_evidence
                                    observation = (evidence["session"], evidence["sequence"])
                                    if processed_futures.get(symbol) == observation:
                                        continue
                                    if active is None:
                                        # No new observation => no entry-routing
                                        # scope read. The exit supervisor below
                                        # still obtains its own fresh active book
                                        # and runs every round, even if paused.
                                        active = {position["symbol"] for position in store.active_future_positions()}
                                    store.add_quote(quote)
                                    if symbol not in active:
                                        broker.on_quote(quote)
                                    processed_futures[symbol] = observation
                            except (OSError, ValueError, sqlite3.Error) as exc:
                                _best_effort_runtime_event(store, "A3_FUTURES_PAPER_TICK_FAILED",
                                                           type(exc).__name__)
                    with timing.stage("future_supervisor"):
                        broker.supervise_futures(clock_fn())
                    last_supervision = cycle_started
                mark_at = clock_fn()
                with timing.stage("equity_cause"):
                    mark_due, cut = valuation.due(
                        store, mark_at, time.monotonic(), quiet=quiet, transition=transition)
                if mark_due:
                    with timing.stage("equity_mark"):
                        broker.mark_equity({}, as_of=clock_fn(), periodic=True)
                    valuation.marked(time.monotonic(), cut)
                if transition and quiet:
                    _release_quiet_heap()
                last_quiet = quiet
            except Exception as exc:
                # Retry failed full supervision on the next normal 5s clock.
                last_supervision = None
                valuation.failed()
                _best_effort_supervisor_heartbeat(
                    supervisor, clock_fn(), "DEGRADED", type(exc).__name__)
            if supervision_due and (last_timing is None or cycle_started - last_timing >= 60):
                emit_controller_timing(now_iso(), timing, getattr(supervisor, "last_cycle_timing", {}))
                last_timing = cycle_started
            # A cadence is a start-to-start target, not an extra sleep after
            # potentially expensive supervision and portfolio valuation. Do
            # not extend the independent admission freshness deadline.
            stop.wait(max(0.0, interval - (time.monotonic() - cycle_started)))
    finally:
        try:
            _best_effort_supervisor_heartbeat(
                supervisor, clock_fn(), "STOPPED", "Runtime detenido; nuevas entradas bloqueadas")
        finally:
            if future_feed is not None:
                future_feed.invalidate("STOPPED")
                future_thread.join(timeout=3)
            children.close()


def _exit_portfolio(store, *, include_futures=True):
    positions, invalid = store.exit_positions()
    futures = getattr(store, "active_future_positions", lambda: [])() if include_futures else ()
    return [*positions, *({**future, "asset_class": "FUTUROS", "paper_id": future["lifecycle_id"]}
                         for future in futures)], invalid


def collect_exit_books(reader, store, policy, at, *, should_stop=lambda: False,
                       pause=lambda: None, beat=lambda: None, sale_witness=None,
                       portfolio=None, verified=None, book_expiries=None):
    """Un book por abierta; jamás depende de último negocio o de Gemini."""
    from bf_production_paper_observer import normalize_quote
    from dataclasses import replace
    from bs_instrument_contracts import contract_from_metadata
    from rc6_fixed_income_sale_authority import SALE_FAMILIES, native_book_fields, native_market_sale_enabled
    from rc6_fixed_income_iol_evidence import iol_contract_reason
    from fe_fixed_income_nominal_contract_rc6 import FAMILIES as FIXED_INCOME_FAMILIES
    from bd_ppi_readonly_guard import retry_read, session_invalid
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_dynamic_universe.routing import EQUITY_FAMILIES
    from rc6_iol_market_gateway import IOLGatewayMarketReader, iol_gateway_reader_needs_reattach, fi_stale_event_suffix
    from rc6_ppi_gateway_reader_adapter import gateway_reader_needs_reattach
    import bu_instrument_catalog as catalog
    from rc6_paper_family_lifecycle import future_position_contract
    positions, invalid = _exit_portfolio(store) if portfolio is None else portfolio
    failures = len(invalid)
    for p in positions:
        if should_stop():
            break
        beat()
        stage = "EXECUTION_POLICY"
        iol_observation = None
        started = time.monotonic()
        try:
            is_future = p.get("asset_class") == "FUTUROS"
            if not is_future and policy.execution_error(p, at):
                continue
            original_contract = future_position_contract(p) if is_future else None
            stage = "BROKER_BOOK"
            scope = getattr(reader, "read_scope", None)
            identity = (p["symbol"], p["asset_class"], p["market"], p["currency"], p["settlement"])
            if isinstance(reader, IOLGatewayMarketReader):
                if p["asset_class"] not in EQUITY_FAMILIES | FIXED_INCOME_FAMILIES | {"OPCIONES"}:
                    raise IOLRestError("IOL_SPECIALIZED_EXIT_EVIDENCE_REQUIRED")
                terms = json.loads(p.get("features_json") or "{}").get("financial_contract")
                held_contract = contract_from_metadata(p["symbol"], p["asset_class"], terms) if terms else None
                if p["asset_class"] == "OPCIONES" and (
                        held_contract is None or held_contract.settlement != "INMEDIATA"):
                    raise IOLRestError("IOL_OPTION_HELD_CONTRACT_UNVERIFIED")
                if p["asset_class"] in FIXED_INCOME_FAMILIES:
                    reason = iol_contract_reason(identity, held_contract)
                    if reason:
                        raise ValueError(reason)
                decision = None
                if p["asset_class"] in SALE_FAMILIES and sale_witness:
                    try:
                        decision = sale_witness.acknowledge(p["paper_id"])
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        LOG.warning("FI_EXIT_ACK_UNAVAILABLE:%s", type(exc).__name__)
                iol_observation = reader.observe(identity, contract=held_contract, priority="EXIT_CRITICAL", exit_only=True)
                q = iol_observation.quote
                if decision:
                    try:
                        sale_witness.witness_first_later_book(decision)
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        LOG.warning("FI_EXIT_BOOK2_UNAVAILABLE:%s", type(exc).__name__)
            else:
                native_book_reader = getattr(reader, "book_with_native_receipt", None)
                native_book = None
                decision = None
                native_sale = (p["asset_class"] in SALE_FAMILIES and callable(native_book_reader)
                               and native_market_sale_enabled(identity))
                if native_sale and sale_witness:
                    try:
                        decision = sale_witness.acknowledge(p["paper_id"])
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        LOG.warning("FI_EXIT_ACK_UNAVAILABLE:%s", type(exc).__name__)
                with (scope(priority="EXIT_CRITICAL", identity=identity) if callable(scope) else nullcontext()):
                    if native_sale:
                        native_book = retry_read(lambda: native_book_reader(
                            p["symbol"], p["asset_class"], p["settlement"]), retries=1)
                        book = native_book["raw_payload"]
                    else:
                        book = retry_read(lambda: reader.book(
                            p["symbol"],p["asset_class"],p["settlement"]), retries=1)
                if decision:
                    try:
                        sale_witness.witness_first_later_book(decision)
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        LOG.warning("FI_EXIT_BOOK2_UNAVAILABLE:%s", type(exc).__name__)
                stage = "CATALOG_LOOKUP"
                metadata = catalog.lookup(store,p["symbol"],p["asset_class"],p["settlement"],
                                          market=p["market"], currency=p["currency"])
                stage = "NORMALIZE_QUOTE"
                q = normalize_quote(p["symbol"],p["asset_class"],p["settlement"],{},book,
                                    metadata=metadata, identity=identity)
                if native_book is not None:
                    try:
                        native_book_fields(native_book, identity)
                        held_contract = contract_from_metadata(p["symbol"], p["asset_class"],
                            json.loads(p["features_json"])["financial_contract"])
                        if held_contract.key == identity:
                            q = replace(q, contract=held_contract, ppi_native_rest_book=native_book)
                    except (ValueError, KeyError, TypeError, ArithmeticError):
                        # Preserve the ordinary exit mark, without binding an ambiguous witness.
                        pass
                if is_future:
                    # Request identity is the exact position; catalog changes cannot
                    # invent new exit terms or grant fresh entry authority.
                    q = replace(q, contract=original_contract, currency=p["currency"],
                                market=p["market"], opening_block_reason="FUTURES_EXIT_ONLY_DURABLE_CONTRACT")
            stage = "PERSIST_QUOTE"
            if verified is not None:
                # The IOL round only credits a book after exact identity,
                # venue time and the durable snapshot have all been checked.
                error = q.time_error(q.observed_at)
                if error or q.monetary_identity() != (p["currency"], p["market"]):
                    raise ValueError(error or "IOL_EXIT_BOOK_IDENTITY_MISMATCH")
            if iol_observation is not None and getattr(iol_observation, "reads", ()):
                if store.add_quote(q, iol_exit_observation=(p["paper_id"], iol_observation)) is False:
                    # Portfolio changed in flight. The writer recorded the
                    # exclusion. No book, expiry or credit for this reader.
                    failures += 1
                    pause()
                    continue
            else:
                store.add_quote(q)
            stage = "VALIDATE_QUOTE"
            if q.time_error(q.observed_at):
                failures += 1
            q.monetary_identity()
            if verified is not None:
                verified.add(p["paper_id"])
            if book_expiries is not None:
                from bs_instrument_contracts import utc_microseconds

                max_age = min(120, int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS", "120")))
                book_expiries.append(min(utc_microseconds(q.book_at), utc_microseconds(q.observed_at))
                                     + max_age * 1_000_000)
        except Exception as exc:
            if session_invalid(exc) or (stage == "BROKER_BOOK" and (
                    gateway_reader_needs_reattach(exc) or isinstance(reader, IOLGatewayMarketReader)
                    and iol_gateway_reader_needs_reattach(exc))):
                raise
            failures += 1
            sqlite_code = str(getattr(exc, "sqlite_errorname", "") or "")
            suffix = (";sqlite=" + sqlite_code) if sqlite_code else ""
            if isinstance(exc, IOLRestError) and re.fullmatch(r"[A-Z0-9_]{1,96}", str(exc)):
                suffix += f";iol_reason={exc}"
                if stage == "BROKER_BOOK" and isinstance(reader, IOLGatewayMarketReader):
                    suffix += fi_stale_event_suffix(exc, identity)
            suffix += f";elapsed_ms={round((time.monotonic() - started) * 1000, 3)}"
            _best_effort_runtime_event(
                store, "EXIT_BOOK_ERROR",
                f"{p['symbol']}: {type(exc).__name__};stage={stage}{suffix}",
                p["paper_id"])
        pause()
    return failures


def _collect_iol_exit_round(reader, store, policy, at, stop, *, beat, deadline_seconds, sale_witness=None):
    """Bind an observed IOL traversal to a stable portfolio and Gateway owner."""
    from bm_exit_supervisor import exit_scope_digest, iol_exit_proof_required, iol_exit_socket_digest
    from bs_instrument_contracts import utc_microseconds

    # The clock supervises A3 Futures using the same live feed that admitted
    # them. IOL neither supplies their book nor shares their read capacity.
    portfolio = _exit_portfolio(store, include_futures=False)
    positions, invalid = portfolio
    start = time.monotonic()
    proof_required = iol_exit_proof_required()
    owner_socket = iol_exit_socket_digest(store) if proof_required else None
    before = reader.exit_status()
    verified = set()
    book_expiries = []
    failures = collect_exit_books(reader, store, policy, at, should_stop=stop.is_set,
                                  beat=beat, portfolio=portfolio, verified=verified,
                                  sale_witness=sale_witness, book_expiries=book_expiries)
    after = reader.exit_status()
    remaining, now_invalid = _exit_portfolio(store, include_futures=False)
    elapsed = time.monotonic() - start
    # Spot horizon observation updates only these two path extrema while a
    # lot is open. They are not position identity, execution or accounting
    # inputs for the EXIT reader. Preserve equality of every other field,
    # including quantity, contract, status and entry/cost basis.
    def execution_scope(rows):
        return {p["paper_id"]: {k: v for k, v in p.items()
                               if k not in {"max_favorable", "max_adverse"}}
                for p in rows}

    scoped = execution_scope(positions)
    current = execution_scope(remaining)
    generation = after.get("session_generation")
    registration = (after.get("registered_clients") or {}).get("exit_reader") or {}
    # These are the same readiness predicates, not a weaker idle-round gate.
    # Preserve the failed predicate names (never provider payloads, identities,
    # PIDs or socket hashes) so a zero-book DEGRADED round is explainable.
    checks = (
        ("STOP_REQUESTED", not stop.is_set()),
        ("READ_FAILURE", not failures),
        ("LEDGER_BEFORE_INVALID", not invalid),
        ("LEDGER_AFTER_INVALID", not now_invalid),
        ("SCOPE_CHANGED", scoped == current),
        ("BOOKS_UNVERIFIED", set(scoped) == verified),
        ("DEADLINE", elapsed <= deadline_seconds),
        ("GENERATION_INVALID", isinstance(generation, str) and re.fullmatch(r"[0-9a-f]{64}", generation)),
        ("GENERATION_CHANGED", before.get("session_generation") == generation),
        ("PROVIDER_UNVERIFIED", after.get("provider") == "IOL_REST"),
        ("ROLE_UNVERIFIED", registration.get("pid") == os.getpid()),
        ("AUTH_NOT_CURRENT", after.get("authenticated") is True),
        ("WIRE_BUDGET_UNATTACHED", after.get("wire_budget_attached") is True),
    )
    failed_checks = [name for name, passed in checks if not passed]
    # Keep the original conditional socket lstat: a prior failed check cannot
    # cause extra filesystem access or imply a post-round proof was evaluated.
    if not failed_checks and proof_required and (owner_socket is None
            or owner_socket != iol_exit_socket_digest(store)):
        failed_checks.append("SOCKET_UNVERIFIED")
    ready = not failed_checks
    outcome = ("COMPLETE" if scoped else "IDLE_NO_OPEN_POSITIONS") if ready else "NO_VERIFICADO"
    detail = (f"{failures} errores de lectura de abiertas; round_seconds={elapsed:.6f}; "
              f"critical_cadence_seconds={deadline_seconds}; provider=IOL_REST; "
              f"open_positions={len(positions)}; verified_books={len(verified)}; budget_round={outcome}")
    if failed_checks:
        detail += "; failed_checks=" + ",".join(failed_checks)
    if ready and proof_required:
        expires = min(book_expiries, default=utc_microseconds(now_iso()) + 20 * 1_000_000)
        detail += f"; iol_exit_proof={exit_scope_digest(positions)}:{owner_socket}:{expires}"
    return ("READY" if ready else "DEGRADED"), detail, elapsed


def exit_reader_cadence(store, at):
    """Only a verified feasible dynamic envelope can change the read schedule."""
    from rc6_dynamic_universe.promotion import capacity_controller_from_environment
    state=capacity_controller_from_environment(store.path).state(at)
    if state.get("status")!="APPROVED_DYNAMIC":
        return None
    exit_capacity=state.get("exit_capacity",{})
    if exit_capacity.get("status")!="READY":
        return None
    cadence=state["budget_settings"]["critical_book_seconds"]
    if isinstance(cadence,bool) or not isinstance(cadence,int) or cadence<=0:
        return None
    return float(cadence)


def run_reader(store, stop):
    # Imports de red sólo en el hijo. El reloj padre no instala interceptores
    # ni comparte cliente HTTP mutable con el escáner.
    from bd_ppi_readonly_guard import session_invalid
    from bf_production_paper_observer import _support_schema, _market_phase
    from rc6_iol_market_gateway import (
        EXIT_POLL_SECONDS, IOLExitStatusUnavailable, connect_iol_gateway_reader,
        iol_gateway_reader_needs_reattach, iol_primary_enabled,
    )
    from rc6_ppi_gateway_reader_adapter import (
        connect_paper_gateway_reader, gateway_reader_needs_reattach)
    from rc6_dynamic_universe.promotion import DEFAULT_POLICY
    from rc6_fixed_income_sale_witness import exit_reader_witness_from_environment
    if os.getenv("POROTA_RUNTIME_SCHEMA_READY", "").strip() != "1":
        _support_schema(store)
    policy = _role_component("PaperSessionPolicy")()
    sale_witness = exit_reader_witness_from_environment(store)
    iol = iol_primary_enabled()
    connect_gateway = connect_iol_gateway_reader if iol else connect_paper_gateway_reader
    reader, next_login = None, 0.0
    pending_scope_reset = False
    def status(state,detail=""):
        return _reader_status_write(store, state, detail)
    try:
        while not stop.is_set():
            if _market_phase() != "OPEN":
                status("WAITING_MARKET")
                stop.wait(5)
                continue
            if reader is None:
                if time.monotonic() < next_login:
                    status("GATEWAY_ATTACH_RETRY")
                    stop.wait(5)
                    continue
                try:
                    reader = connect_gateway(store.path, consumer="exit_reader")
                    if pending_scope_reset:
                        reader.discard_exit_round_scope()
                        pending_scope_reset = False
                    store.event("IOL_GATEWAY_ATTACHED" if iol else "PPI_GATEWAY_ATTACHED",
                                "consumer=exit_reader;no_sdk_login")
                    status("VERIFYING", "Lector conectado; verificando cobertura de salida")
                except Exception as exc:
                    if reader:
                        reader.close()
                    reader = None
                    next_login = time.monotonic() + 15  # local AF_UNIX only, never PPI login
                    store.event("EXIT_READER_GATEWAY_ATTACH_ERROR", type(exc).__name__)
                    status("ERROR",type(exc).__name__)
                    continue
            try:
                if iol:
                    cadence = EXIT_POLL_SECONDS
                    state, detail, elapsed = _collect_iol_exit_round(
                        reader, store, policy, now_iso(), stop,
                        beat=lambda: None,
                        deadline_seconds=cadence, sale_witness=sale_witness)
                    status(state, detail)
                    stop.wait(max(0.0, cadence-elapsed))
                    continue
                round_started=time.monotonic()
                cadence=exit_reader_cadence(store,now_iso())
                budget_round="NOT_OBSERVED"
                try:
                    failures = collect_exit_books(
                        reader, store, policy, now_iso(), should_stop=stop.is_set,
                        sale_witness=sale_witness,
                        pause=(lambda: None) if cadence is not None else (lambda: stop.wait(1)),
                        beat=lambda: status("VERIFYING", "Recorriendo posiciones abiertas"))
                    elapsed=time.monotonic()-round_started
                    # A completed producer traversal is the only place that
                    # may report factual EXIT coverage to the shared budget.
                    # The budget itself verifies current PAPER ledger identity,
                    # native leases, failures and deadline before COMPLETE.
                    # A stop can make collect_exit_books return zero after a
                    # partial traversal; it must never certify that round.
                    if not stop.is_set():
                        try:
                            observed=reader.observe_exit_round(
                                elapsed_seconds=elapsed,
                                deadline_seconds=(cadence if cadence is not None else
                                    DEFAULT_POLICY["budget"]["critical_book_seconds"]),
                                failures=failures)
                            # Only the shared budget may certify a completed
                            # EXIT observation. Never show READY when it
                            # explicitly returned DEGRADED/unmeasured.
                            if isinstance(observed,dict) and observed.get("status") in {
                                    "COMPLETE","DEGRADED","BASELINE_NOT_MEASURED"}:
                                budget_round=observed["status"]
                            else:
                                budget_round="NO_VERIFICADO"
                        except Exception as exc:
                            LOG.warning("EXIT_READER_ROUND_OBSERVATION_UNAVAILABLE:%s",
                                        type(exc).__name__)
                finally:
                    # A partial/failed traversal must not carry a frozen
                    # admission scope into the next EXIT round. This local
                    # scope reset performs no PPI GET or sidecar mutation.
                    # If reset itself fails, stop this reader; reusing its
                    # unproven scope could authorize a false COMPLETE later.
                    try:
                        reader.discard_exit_round_scope()
                    except Exception as exc:
                        if gateway_reader_needs_reattach(exc):
                            # Verify reset on the next pin before any read.
                            pending_scope_reset = True
                            raise
                        # A reset failure cannot be recovered as Book contention.
                        raise RuntimeError("EXIT_READER_SCOPE_RESET_UNVERIFIED") from exc
            except sqlite3.OperationalError as exc:
                if not _sqlite_contention(exc):
                    raise
                status("DEGRADED", "SQLite contention; reintento acotado, sin fill ni orden")
                LOG.warning("EXIT_READER_SQLITE_CONTENTION:%s",
                            getattr(exc, "sqlite_errorname", "SQLITE_LOCKED"))
                stop.wait(1)
                continue
            except Exception as exc:
                if not (session_invalid(exc) or gateway_reader_needs_reattach(exc)
                        or iol and iol_gateway_reader_needs_reattach(exc)):
                    raise
                _best_effort_runtime_event(store, "EXIT_READER_GATEWAY_REATTACH", type(exc).__name__)
                status("ERROR", "Gateway ausente, rotado o auth inválida; reconexión local")
                reader.close()
                reader = None
                # Only a lost local status probe is safe to re-pin next pulse.
                # Preserve the cooldown for a possible in-flight provider GET,
                # a changed owner, failed authentication and every PPI failure.
                local_probe = iol and isinstance(exc, IOLExitStatusUnavailable) and not session_invalid(exc)
                next_login = time.monotonic() + (EXIT_POLL_SECONDS if local_probe else 60)
                stop.wait(5)
                continue
            missed=cadence is not None and elapsed>cadence
            detail=f"{failures} errores de lectura de abiertas; round_seconds={elapsed:.6f}; "
            detail+=(f"critical_cadence_seconds={cadence}; deadline_missed={missed}"
                if cadence is not None else "baseline_cadence=NO_VERIFICADO")
            detail+=f"; budget_round={budget_round}"
            status("DEGRADED" if failures or missed or budget_round!="COMPLETE" else "READY",detail)
            # Do not add per-position sleeps and a second five-second pause to
            # an approved EXIT round. Slow transport remains observable.
            stop.wait(max(0.0,cadence-elapsed) if cadence is not None else 5)
    finally:
        try:
            status("STOPPED")
        finally:
            if reader:
                reader.close()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ['--ppi-gateway-worker'], ['--iol-gateway-worker'], ['--exit-reader'], ['--notification-worker'], ['--candle-worker'], ['--dynamic-shadow-worker'],
                    ['--intraday-scalping-worker'], ['--caucion-cash-sweep-worker'], ['--performance-worker'], ['--paper-operational-selector']):
        raise ValueError("Argumentos desconocidos del runtime paper")
    iol = _startup_iol_enabled()
    performance = _performance_enabled(iol)
    if (iol and argv == ['--ppi-gateway-worker'] or
            not iol and argv == ['--iol-gateway-worker']):
        raise ValueError("RC6_WORKER_MARKET_PROVIDER_MISMATCH")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    if argv == ['--dynamic-shadow-worker']:
        # Local-only reader: no runtime_store/PaperBroker/schema/provider in
        # this worker. The rootless service owns its restart when isolated.
        from rc6_shadow_runtime.worker import run_worker
        run_worker(database_path(), stop, clock_fn=now_iso, downstream_paper=iol)
        return 0
    if argv == ['--paper-operational-selector']:
        if not iol:
            raise ValueError("PAPER_SELECTOR_MARKET_PROVIDER")
        # Local scheduler only. No runtime_store, broker, provider or gateway
        # registration; direct SQLite mode=ro and isolated PAPER evidence.
        from rc6_paper_operational_selector import run_worker
        run_worker(database_path(), stop, clock_fn=now_iso)
        return 0
    if argv == ['--performance-worker']:
        if not performance:
            raise ValueError("PERFORMANCE_SHADOW_CAPTURE_DISABLED")
        # Local evidence only. Do not open the trading database through the
        # writable runtime store or construct a broker for this child.
        from rc6_performance.capture import run_worker
        from rc6_performance.segments import SHADOW_DISK_RESERVE_BYTES
        run_worker(database_path(), stop, minimum_free_bytes=SHADOW_DISK_RESERVE_BYTES)
        return 0
    # Sólo el proceso padre prepara el esquema. Los hijos heredan la marca
    # y deben abrir SQLite sin ejecutar DDL ni reconstruir índices: al borrar
    # esa marca cada worker volvía a tomar el lock y el scanner nunca llegaba
    # a su primer login PPI.
    inherited_schema = os.getenv("POROTA_RUNTIME_SCHEMA_READY", "").strip() == "1"
    if argv and inherited_schema:
        # El padre ya verificó identidad, capital y esquema. Evitamos el lock
        # de inicialización y las lecturas WAL concurrentes en cada hijo.
        store = _role_component("PaperStore")(str(database_path()))
    else:
        os.environ.pop("POROTA_RUNTIME_SCHEMA_READY", None)
        store = runtime_store()
        from bf_production_paper_observer import _support_schema
        _support_schema(store)
        os.environ["POROTA_RUNTIME_SCHEMA_READY"] = "1"
    # Los hijos cambian cwd; todos deben heredar la misma ruta absoluta.
    os.environ[DB_ENV] = store.path
    if argv == ["--ppi-gateway-worker"]:
        run_ppi_gateway_worker(store, stop)
        return 0
    if argv == ["--iol-gateway-worker"]:
        run_iol_gateway_worker(store, stop)
        return 0
    if argv == ["--exit-reader"]:
        run_reader(store, stop)
        return 0
    if argv == ["--notification-worker"]:
        from bn_telegram_bus import run_worker
        run_worker(store,stop,clock_fn=now_iso)
        return 0
    if argv == ["--candle-worker"]:
        from bl_candle_engine import run_worker
        run_worker(store,stop,clock_fn=now_iso)
        return 0
    if argv == ["--intraday-scalping-worker"]:
        from cf_intraday_scalping import run_worker
        run_worker(store,stop,clock_fn=now_iso)
        return 0
    if argv == ["--caucion-cash-sweep-worker"]:
        from di_caucion_cash_sweep_runtime_hf6 import run_worker
        run_worker(store, stop, clock_fn=now_iso)
        return 0
    # Un reloj por libro, incluso si se intenta iniciar otro contenedor.
    with open(store.path + ".runtime.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        gateway = "iol_gateway" if iol else "ppi_gateway"
        gateway_flag = "--iol-gateway-worker" if iol else "--ppi-gateway-worker"
        children = ChildProcesses({
            gateway: [sys.executable, str(Path(__file__).resolve()), gateway_flag],
            "scanner": [sys.executable, str(ROOT / "bf_production_paper_observer.py")],
            **({"paper_operational_selector": [sys.executable, str(Path(__file__).resolve()), "--paper-operational-selector"]}
               if iol else {}),
            **({"dynamic_shadow": [sys.executable, str(Path(__file__).resolve()), "--dynamic-shadow-worker"]}
               if os.getenv("POROTA_RC6_SHADOW_ISOLATED") != "1" else {}),
            **({"performance": [sys.executable, str(Path(__file__).resolve()), "--performance-worker"]}
               if performance else {}),
            "exit_reader": [sys.executable, str(Path(__file__).resolve()), "--exit-reader"],
            "notifications": [sys.executable, str(Path(__file__).resolve()), "--notification-worker"],
            "candles": [sys.executable, str(Path(__file__).resolve()), "--candle-worker"],
            **({"intraday_scalping": [sys.executable, str(Path(__file__).resolve()), "--intraday-scalping-worker"]}
              if iol or os.getenv("PAPER_SCALPING_MODE", "OFF").upper() in {"ACTIVE_PAPER", "ACTIVE_OBSERVE"} else {}),
            **({"caucion_cash_sweep": [sys.executable, str(Path(__file__).resolve()), "--caucion-cash-sweep-worker"]}
              if iol or os.getenv("PAPER_CAUCION_SWEEP_MODE", "OFF").upper() == "ACTIVE_PAPER" else {}),
        })
        run_clock(store,children,stop)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
