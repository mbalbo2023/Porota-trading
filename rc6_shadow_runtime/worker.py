"""Canonical periodic SHADOW worker over existing observations only.

No market-data client, trading writer, broker, fill, network transport or manual
bundle. A missing preopen/OPEN capacity remains an explicit closed gate.
"""
from collections import deque
from datetime import datetime, timedelta, timezone
from contextlib import ExitStack, closing, contextmanager
import gc
import hashlib
import json
import logging
import math
import os
import resource
from pathlib import Path
import sqlite3
import stat
import time
import traceback
from types import MappingProxyType, SimpleNamespace

from co_market_sessions_hf6 import TZ, byma_paper_spot_phase
from rc6_observation_clock import completed_session_today, session_context
from rc6_dynamic_universe.common import digest, stamp
from rc6_dynamic_universe.live import run_shadow
from rc6_dynamic_universe.runtime import read_runtime
from rc6_dynamic_universe.sources import source_observations
from .persistence import (EvidenceFiles, EvidencePayloadLimit, canonical_ascii_chunks,
                          checkpoint_ascii_chunks)
from .audit_spool import AuditSpool
from . import cold_audit, preopen_revision
from .learning_clock import (downstream_learning_closed, postclose_session, workload_reason,
                             PhaseRunScope, PhaseRunExit, phase_run_scope_permits)
from .daily_work import DailyWork
from .checkpoint_parts import CheckpointParts
from .timing import (POLL_SECONDS, PUBLICATION_COORDINATES, PUBLICATION_HISTORY_FILE,
                     PUBLICATION_HISTORY_LIMIT, PUBLICATION_HISTORY_SCHEMA)

LOG = logging.getLogger("dynamic_shadow")
VERSION = "WS-CLOSE-PROGRAMMING-05-RUNTIME-v2"
SOURCE_FILES = {"BYMA": "rc6_public_sources_latest.json",
                "IOL_MCP": "iol_shadow_latest.json",
                "IOL_FAMILY_REFERENCE": "iol_family_reference_latest.json"}

# These are the bounded native inputs of the planner, family, lab, signal and
# funnel readers. Tables without an append-only native contract are scanned in
# full inside a time-bounded, streaming read; a slow/unknown read is not equality.
_CLOSED_INPUT_TABLES = (
    ("financial_instrument_catalog", 20000),
    ("paper_positions", 4096),
    ("paper_future_positions", 4096),
    ("paper_family_lifecycle", 4096),
    ("paper_daily_risk", 32),
    ("paper_equity_by_currency", 500),
    ("ppi_intraday_contract_state", 20000),
    ("ppi_intraday_points", 5000),
    ("market_snapshots", 5000),
    ("paper_events", 3000),
    ("scalping_candidates", 2000),
    ("decision_evidence_snapshots", 3000),
    ("paper_fills", 3000),
    ("paper_family_lifecycle_events", 3000),
)
_CLOSED_PROSPECTIVE_TAILS = frozenset((
    "ppi_intraday_points", "market_snapshots",
    "paper_events", "scalping_candidates", "decision_evidence_snapshots",
    "paper_fills", "paper_family_lifecycle_events"))
_CLOSED_EQUITY_COLUMNS = (
    "id", "measured_at", "currency", "cash", "exposure", "pending_proceeds",
    "caucion_principal", "caucion_accrued", "unrealized_pnl",
    "realized_pnl", "equity")
_CLOSED_RISK_COLUMNS = (
    "day", "currency", "baseline_equity", "limit_pct", "loss_budget",
    "last_equity", "daily_pnl", "state", "latched_at", "evaluated_at", "detail")


def _closed_daily_risk_input(c, at):
    """Keep the current day's economic/latch state and its freshness class.

    The supervisor updates evaluated_at in place while CLOSED. An identical
    risk result may idle, but a new state, loss, latch or 120-second freshness
    boundary must rebuild the cut. The historical cut is never marked fresh by
    the independent idle heartbeat.
    """
    columns = tuple(row[1] for row in c.execute('PRAGMA table_info("paper_daily_risk")'))
    if columns != _CLOSED_RISK_COLUMNS:
        raise ValueError("SHADOW_CLOSED_RISK_SCHEMA")
    day = at.astimezone(TZ).date().isoformat()
    rows = c.execute('SELECT * FROM "paper_daily_risk" WHERE day=? '
                     'ORDER BY currency LIMIT 9', (day,)).fetchall()
    if len(rows) > 8:
        raise ValueError("SHADOW_CLOSED_RISK_ROWS")
    effective = []
    for row in rows:
        evaluated = stamp(row[9])
        age = (at - evaluated).total_seconds()
        if age < 0:
            raise ValueError("SHADOW_CLOSED_RISK_FUTURE")
        effective.append((tuple(row[:9] + row[10:]), age <= 120))
    return tuple(effective)


def _closed_equity_input(c, at, limit):
    """The family reader uses the latest eligible cash row per currency.

    The PAPER clock appends four identical valuations every 30 seconds even
    when the market is closed. A later timestamp alone must not refresh a
    committed SHADOW cut. Preserve the full economic row, the reader's 500-row
    window and truncation bit; an unfamiliar schema or future row is not an
    equality proof. The idle marker explicitly revokes source freshness.
    """
    columns = tuple(row[1] for row in c.execute(
        'PRAGMA table_info("paper_equity_by_currency")'))
    if columns != _CLOSED_EQUITY_COLUMNS:
        raise ValueError("SHADOW_CLOSED_EQUITY_SCHEMA")
    rows = c.execute('SELECT * FROM "paper_equity_by_currency" '
                     'ORDER BY id DESC LIMIT ?', (limit + 1,)).fetchall()
    latest = {}
    for row in rows[:limit]:
        measured = stamp(row[1])
        if measured > at or not isinstance(row[2], str) or not row[2]:
            raise ValueError("SHADOW_CLOSED_EQUITY_CLOCK_OR_CURRENCY")
        currency = row[2]
        if currency not in latest or measured > latest[currency][0]:
            latest[currency] = (measured, tuple(row[2:]))
    return (len(rows) > limit,
            tuple(sorted((currency, value) for currency, (_, value) in latest.items())))


def capacity_protected_inputs(controller, root):
    """Use the same exact ownership exception for protection and CLOSED input proof."""
    capacity_protected = controller.protected_paths
    configured_shadow = controller.environ.get("POROTA_CAPACITY_SHADOW_PATH")
    owned_latest = (root / "latest.json.gz").absolute()
    if configured_shadow and Path(configured_shadow).absolute() == owned_latest:
        # The factual selectors read this worker's own output. Only that
        # exact output role is writable; a policy/report/approval sharing
        # the same path remains protected, as do aliases handled by files.
        other_inputs = {Path(v).absolute() for k, v in controller.environ.items()
            if k.startswith("POROTA_CAPACITY_") and k.endswith("_PATH")
            and k != "POROTA_CAPACITY_SHADOW_PATH" and v}
        capacity_protected = [p for p in capacity_protected
            if p.absolute() != owned_latest or p.absolute() in other_inputs]
    return capacity_protected



def _capacity_protected_inputs(worker):
    return capacity_protected_inputs(worker.capacity_controller, worker.root)

# Bound only fallback work for uncertain settled CLOSED evidence. Genuine
# changed native proof or known learning backlog retains the original cadence.
CLOSED_UNCERTAIN_RETRY_SECONDS = 120


def _settled_closed(at, context):
    return context["phase"] == "CLOSED" and at >= context["cutoff"] + timedelta(hours=1)


def closed_input_signature(worker, as_of, *, deep_catalog=False):
    """Bounded read-only equality proof for a CLOSED idle interval.

    The signature is private to this process, never a financial watermark.
    Ambiguous schema, oversize input, lock or deadline returns None, which
    forces the unchanged full worker tick. No new cut is published from here.
    """
    at = stamp(as_of)
    context = session_context(at)
    if not _settled_closed(at, context):
        return None
    deadline = time.monotonic() + (2.0 if deep_catalog else .75)
    hasher = hashlib.sha256()
    def add(value):
        raw = repr(value).encode("utf-8", "surrogatepass")
        if len(raw) > 65536 or time.monotonic() > deadline:
            raise ValueError("SHADOW_CLOSED_PROBE_BUDGET")
        hasher.update(len(raw).to_bytes(4, "big"))
        hasher.update(raw)
    try:
        path = worker.database
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.005)) as c:
            c.execute("PRAGMA query_only=ON")
            # Prevent an arbitrarily large SQLite scalar from being loaded
            # before add() enforces its smaller canonical row bound.
            c.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
            c.set_progress_handler(lambda: int(time.monotonic() > deadline), 200)
            c.execute("BEGIN")
            safety = c.execute(
                "SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if safety is None or tuple(safety) != ("PRODUCTION_PAPER", 0):
                return None
            tables = {row[0] for row in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' LIMIT 1000")}
            add((path.stat().st_dev, path.stat().st_ino, context["session"]))
            # A stable DB does not imply that the next morning review has run.
            if getattr(worker, "market_provider", None) == "IOL_REST":
                add(preopen_revision.window(context, at))
            for name, limit in _CLOSED_INPUT_TABLES:
                add(name)
                if name not in tables:
                    add("ABSENT")
                    continue
                if name == "financial_instrument_catalog" and not deep_catalog:
                    # The native catalog writer uses INSERT OR REPLACE. An
                    # unversioned in-place edit is caught by the full bounded
                    # reconciliation every five CLOSED minutes, or by the
                    # unconditional PREOPEN/OPEN tick. Never claim this scalar
                    # probe alone is a complete content hash.
                    add(tuple(c.execute("""SELECT COUNT(*),COALESCE(MAX(rowid),0),
                        MAX(last_seen_at) FROM financial_instrument_catalog""").fetchone()))
                    continue
                if name == "paper_equity_by_currency":
                    add(_closed_equity_input(c, at, limit))
                    continue
                if name == "paper_daily_risk":
                    add(_closed_daily_risk_input(c, at))
                    continue
                # The native readers consume these append-only/current-window
                # projections with their own smaller caps. Earlier rows are
                # already in the checkpoint or outside their selection window;
                # mutable catalog/positions/contracts are always read in full.
                order = 'julianday(event_at)' if name == 'ppi_intraday_points' else 'rowid'
                if name in _CLOSED_PROSPECTIVE_TAILS:
                    add(c.execute(f'SELECT COALESCE(MAX(rowid),0) FROM "{name}"').fetchone()[0])
                projection = ('rowid,captured_at,payload_sha256'
                              if name == 'decision_evidence_snapshots' else '*')
                # A fixed row count (e.g. 4096 positions) used to make
                # *every* future proof impossible even on a settled database.
                # Mutable rows are streamed to completion or the existing
                # hard wall deadline interrupts the proof. No old rows are
                # skipped and no larger in-memory list is materialized.
                if name in _CLOSED_PROSPECTIVE_TAILS:
                    rows = c.execute(
                        f'SELECT {projection} FROM "{name}" ORDER BY {order} DESC LIMIT ?', (limit,))
                else:
                    rows = c.execute(f'SELECT {projection} FROM "{name}" ORDER BY {order} DESC')
                for row in rows:
                    add(tuple(row))
            c.rollback()
        source_paths = worker.source_inputs + list(_capacity_protected_inputs(worker))
        if getattr(worker, "downstream_paper", False):
            from rc6_paper_selection_contract import root
            # A new immutable PAPER freeze is a real downstream input. Track
            # only the exact current-session immutable revisions; never the
            # operational output directory, process timing or SHADOW's own file.
            base = root(worker.database)
            stem = "preopen-" + context["session"]
            source_paths += [base/(stem + ".json.gz")]
            source_paths += [base/f"{stem}-t{minutes}.json.gz" for minutes in preopen_revision.MILESTONES]
        for source in sorted(set(source_paths), key=str):
            if time.monotonic() > deadline:
                return None
            if not source.exists():
                add((str(source), "ABSENT"))
                continue
            if source.is_symlink() or not source.is_file():
                return None
            st = source.stat()
            add((str(source), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        return hasher.hexdigest()
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        return None


def _closed_probe(worker, as_of, *, prefer_deep=False):
    """Return a mode-bound native proof, never a weaker proof on failure.

    The shallow scan can exhaust its .75s budget on a busy/large database
    while the existing exact, bounded catalog reconciliation still succeeds.
    Once the exact mode is established, reuse it rather than spending the
    shallow budget on every poll. Both modes have the native CLOSED/settled
    gate; neither changes the financial cut or lends it freshness.
    """
    if not prefer_deep:
        shallow = closed_input_signature(worker, as_of)
        if shallow is not None:
            return "shallow", shallow
    if session_context(as_of)["phase"] != "CLOSED":
        return None
    deep = closed_input_signature(worker, as_of, deep_catalog=True)
    return ("deep", deep) if deep is not None else None


def closed_learning_progress(worker, checkpoint, report):
    """Proof of no remaining bounded prospective rows/active clocks for IDLE.

    Source equality alone is insufficient: a stable backlog can take many
    native batches. Compare the exact committed cursor candidates against one
    bounded read-only snapshot of live tails. A bad/partial proof never idles.
    """
    from .lab import TABLES as LAB_TABLES
    from .funnel import TABLES as FUNNEL_TABLES
    roles = {"lab": ("economic_exit_lab", LAB_TABLES),
             "entry_signals": ("entry_signal_lab", ("decision_evidence_snapshots", "market_snapshots")),
             "funnel": ("operational_funnel", FUNNEL_TABLES)}
    unknown = {"state": "NO_VERIFICADO", "reason": "LEARNING_PROGRESS_UNAVAILABLE"}
    try:
        # Validate exact type, not truthiness. Preserve unmatched immutable
        # evidence until the corresponding new row arrives; advancing an empty
        # tail cannot resolve it and is not an excuse to discard it.
        lab_state = checkpoint["lab"]
        entry_state = checkpoint["entry_signals"]
        if not all(isinstance(v, dict) for v in
                   (lab_state["active"], lab_state["pending_positions"],
                    lab_state["pending_evidence"], entry_state["active"])):
            return unknown
        counts = {"lab_active": len(lab_state["active"]), "entry_active": len(entry_state["active"]),
                  "pending_positions": len(lab_state["pending_positions"]),
                  "unmatched_immutable_evidence": len(lab_state["pending_evidence"])}
        deadline = time.monotonic()+.15
        connection = sqlite3.connect(worker.database.as_uri()+"?mode=ro", uri=True, timeout=.005)
        with closing(connection) as db:
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda: int(time.monotonic()>deadline), 200)
            db.execute("BEGIN")
            state = db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if state is None or tuple(state) != ("PRODUCTION_PAPER",0):
                return unknown
            available = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 1000")}
            tables = set().union(*(tables for _, tables in roles.values()))
            if not tables <= available:
                return unknown
            tails = {table: db.execute(f'SELECT COALESCE(MAX(rowid),0) FROM "{table}"').fetchone()[0]
                     for table in sorted(tables)}
        checks = {}
        coordinates = []
        for name,(key,tables) in roles.items():
            truncated = report[key]["source_read_truncated"]
            cursors = checkpoint[name]["cursors"]
            if (type(truncated) is not bool or not isinstance(cursors,dict)
                    or any(type(cursors.get(t)) is not int or type(tails[t]) is not int
                           or cursors[t]<0 or cursors[t]>tails[t] for t in tables)):
                return unknown
            checks[name] = {"source_read_truncated":truncated,
                            "pending_tail_tables":sum(cursors[t]<tails[t] for t in tables)}
            coordinates.extend((name, t, cursors[t], tails[t]) for t in sorted(tables))
        if time.monotonic()>deadline:
            return unknown
        ready = (not any(v["source_read_truncated"] or v["pending_tail_tables"] for v in checks.values())
                 and not any(counts[k] for k in ("lab_active","entry_active","pending_positions")))
        # The exact cursor/tail tuple makes a stagnant consecutive cut
        # distinguishable from a real large advancing backlog. No payload or
        # identity is exported. Active cases have economic clocks and never
        # qualify for the no-progress backoff.
        return {"state": "DRAINED" if ready else "BACKLOG", "consumers":checks, **counts,
                "cursor_progress_sha256": digest(coordinates),
                "no_active_clock_work": not any(counts[k] for k in
                    ("lab_active", "entry_active", "pending_positions")),
                "unmatched_evidence_waits_for_new_source": True}
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,AttributeError):
        return unknown


def publish_closed_idle(worker, at, pointer_id, *, heartbeat_due=True):
    """Keep worker liveness separate from the last immutable market cut."""
    with worker.files as files:
        pointer = files.read("CURRENT.json")
        status = files.read("status.json")
        if (not isinstance(pointer, dict) or pointer.get("generation_id") != pointer_id
                or not isinstance(status, dict) or status.get("phase") != "CLOSED"
                or status.get("status") != "SHADOW_OBSERVING"
                or type(status.get("real_orders_sent")) is not int
                or status["real_orders_sent"] != 0 or status.get("real_routes") != "NOT_CALLED"):
            return False
        if heartbeat_due:
            files.write("idle.json", {"schema": "rc6.shadow-closed-idle.v1",
                "state": "SHADOW_IDLE_MARKET_CLOSED", "heartbeat_at": stamp(at).isoformat(),
                "last_generation_id": pointer_id, "last_source_as_of": status["as_of"],
                "source_freshness_renewed": False, "real_orders_sent": 0,
                "real_routes": "NOT_CALLED"})
        return True


def publish_closed_uncertainty(worker, at, *, reason="SHADOW_CLOSED_INPUT_PROOF_RETRY"):
    """Explicitly revoke current freshness while retaining the immutable cut.

    Only the downstream analytics owner uses this bounded retry status. The
    original pointer, checkpoints, COLD bytes and source clocks are untouched.
    """
    at = stamp(at)
    if reason not in ("SHADOW_CLOSED_INPUT_PROOF_RETRY", "SHADOW_CLOSED_BACKLOG_STALLED"):
        raise ValueError("SHADOW_CLOSED_RETRY_REASON")
    if not _settled_closed(at, session_context(at)):
        raise ValueError("SHADOW_CLOSED_RETRY_WRONG_PHASE")
    with worker.files as files:
        try:
            status = files.read("status.json")
        except (OSError, ValueError, TypeError):
            # An existing corrupt/missing safety receipt is already
            # fail-closed; never synthesize a replacement safety statement.
            return False
        if (not isinstance(status, dict) or status.get("phase") != "CLOSED"
                or status.get("mode") != "SHADOW"
                or type(status.get("real_orders_sent")) is not int or status["real_orders_sent"] != 0
                or type(status.get("provider_requests")) is not int or status["provider_requests"] != 0
                or status.get("real_routes") != "NOT_CALLED"):
            return False
        # Preserve every previous negative incident receipt. Repeated
        # uncertainty is not a new source observation or a new failure.
        if status.get("status") == "FAIL_CLOSED":
            return status.get("reason") == reason
        if status.get("status") not in ("SHADOW_OBSERVING", "PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION"):
            return False
        files.write("status.json", {"schema": VERSION, "as_of": at.isoformat(),
            "phase": "CLOSED", "mode": "SHADOW", "status": "FAIL_CLOSED",
            "reason": reason, "source_state": "NO_VERIFICADO",
            "source_freshness_renewed": False, "decision_effect": "NONE",
            "provider_requests": 0, "real_orders_sent": 0, "real_routes": "NOT_CALLED"})
        return True


def _downstream_failure_safety(files):
    """Preserve the last bounded observation; a failure is not evidence of zero."""
    try:
        prior = EvidenceFiles(files.root, payload_limit=256 * 1024).read("status.json")
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        prior = None
    prior = prior if isinstance(prior, dict) else {}
    counters = {
        name: value if type(value := prior.get(name)) is int and value >= 0 else None
        for name in ("real_orders_sent", "provider_requests")
    }
    routes = prior.get("real_routes")
    if not isinstance(routes, str) or routes not in ("NOT_CALLED", "CALLED"):
        routes = None
    return {**counters, "real_routes": routes,
            "safety_observation": ("PRIOR_STATUS" if all(value is not None for value in counters.values())
                                   and routes is not None else "NO_VERIFICADO"),
            "source_state": "NO_VERIFICADO", "source_freshness_renewed": False,
            "decision_effect": "NONE"}


def release_idle_heap():
    """Return already-free glibc heap pages after the full report is released.

    This changes neither a live object nor a cgroup/host policy. The optional
    allocator capability and actual RSS delta are recorded, never assumed.
    """
    def rss():
        try:
            return next(int(line.split()[1]) for line in
                Path('/proc/self/status').read_text().splitlines() if line.startswith('VmRSS:'))
        except (OSError, ValueError, StopIteration):
            return None
    before = rss()
    started = time.monotonic()
    gc.collect()
    available = False
    try:
        import ctypes
        libc = ctypes.CDLL(None)
        trim = libc.malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
        available = True
    except (AttributeError, OSError):
        pass
    return {'allocator_trim_available': available, 'rss_before_kib': before,
            'rss_after_kib': rss(), 'elapsed_seconds': round(time.monotonic()-started, 6)}


def _json_input(path, *, limit=8 * 1024**2):
    path = Path(path)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError("SHADOW_INPUT_SIZE_LIMIT")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("SHADOW_INPUT_SIZE_LIMIT")
    return json.loads(raw)


def _paper_public_source_input(path, *, limit=8 * 1024**2):
    """Read the public-capture envelope, not a renamed SHADOW cache."""
    import stat
    from rc6_source_consolidation import SCHEMA as PUBLIC_SCHEMA
    path = Path(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > limit
                or path.resolve() != path.absolute()):
            raise ValueError("PAPER_PUBLIC_SOURCE_FILE_UNVERIFIED")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("PAPER_PUBLIC_SOURCE_FILE_UNVERIFIED")
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get("schema") != PUBLIC_SCHEMA
            or value.get("decision_effect") != "OBSERVE_ONLY"
            or value.get("real_money_authorized") is not False
            or not isinstance(value.get("sources"), list)):
        raise ValueError("PAPER_PUBLIC_SOURCE_ENVELOPE_UNVERIFIED")
    return value

def _fits_hot_report(value, limit_bytes=1024**2):
    size = 0
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"),
                               default=str, allow_nan=False)
    for fragment in encoder.iterencode(value):
        size += len(fragment.encode())
        if size > limit_bytes:
            return False
    return True


def _runtime_sql_status(diagnostics):
    """Small allowlisted SQL counters for the durable PAPER status only."""
    if not isinstance(diagnostics, dict):
        return None
    stages = diagnostics.get("stages", [])
    allowed = {"CATALOG_FULL", "CATALOG_READY", "OPEN_POSITIONS", "SCHEMA_TABLES",
               "INTRADAY_CONTRACTS", "INTRADAY_POINTS", "MARKET_SNAPSHOTS"}
    if not isinstance(stages, list):
        return None
    rows = [{key: stage[key] for key in ("stage", "elapsed_ms", "rows",
             "remaining_ms", "deadline_elapsed", "interrupted_by_deadline", "sqlite_errorname")
             if key in stage}
            for stage in stages[:6] if isinstance(stage, dict)
            and stage.get("stage") in allowed]
    plans = diagnostics.get("plans", {})
    return {"budget_ms": diagnostics.get("budget_ms"),
            "sql_elapsed_ms": diagnostics.get("sql_elapsed_ms"),
            "sql_remaining_ms": diagnostics.get("sql_remaining_ms"),
            "transform_elapsed_ms": diagnostics.get("transform_elapsed_ms"),
            "transform_expired_stage": diagnostics.get("transform_expired_stage"),
            "stages": rows,
            "plans": {name: [item[:120] for item in values[:3] if isinstance(item, str)]
                      for name, values in plans.items() if name in allowed
                      and isinstance(values, list)}}


def _generation_funnel(report):
    counts = report.get('denominators', {})
    return {'status': report.get('status'), 'read_truncated': report.get('source_read_truncated'),
            'retained_sessions': report.get('sessions_retained', []),
            'counts': {key: counts[key] for key in ('native_evaluations', 'distinct_frozen_native_inputs',
                       'stage_identity_reaches', 'events_recorded') if type(counts.get(key)) is int}}


def _durable_family_routing(report):
    if _fits_hot_report(report):
        return report
    authority = report.get("source_authority") or {}
    return {
        "schema": report.get("schema"), "as_of": report.get("as_of"),
        "status": report.get("status"), "catalog_count": report.get("catalog_count"),
        "catalog_preserved": report.get("catalog_preserved"),
        "instruments_scope": "FULL_COMPUTED_AUDIT",
        "instruments_total": len(report.get("instruments", [])),
        "families": [{"family": row.get("family"), "catalog_count": row.get("catalog_count"),
                      "status": row.get("status"), "entry_authority": row.get("entry_authority")}
                     for row in report.get("families", [])],
        "source_authority": {key: authority.get(key) for key in (
            "policy_version", "identity_primary", "identity_complement_policy",
            "catalog_identity_mutated", "iol_runtime_contract",
            "byma_runtime_contract", "byma_api")},
    }


def durable_exit_observations(lab):
    rows=[]
    for observation in reversed(lab.get('entries',[])[-100:]):
        entry=observation.get('entry') or {}
        label=observation.get('forward_label') or {}
        for variant in observation.get('variants',[])[:20]:
            result=variant.get('result') or {}
            measured=label.get('status')=='MEDIDO' and result.get('state')=='CLOSED'
            rows.append({**{k:entry.get(k) for k in ('paper_id','symbol','currency','market','settlement')},
                'family':entry.get('asset_class'),'opened_at':entry.get('opened_at'),
                'policy':variant.get('policy'),'state':'EVALUABLE' if measured else 'INSUFFICIENT_EVIDENCE',
                'modeled_net':result.get('net') if measured else None,
                'registered_at':observation.get('registered_at'),
                'entry_evidence_sha256':observation.get('entry_evidence_sha256'),
                'path_sha256':observation.get('path_sha256'),
                'coverage':label.get('status'),'path_observations':observation.get('path_observations'),
                'comparison_basis':'SAME_FACTUAL_ENTRY_PAPER_SENSITIVITY',
                'entry_authority':False,'economic_edge_validated':False})
            if len(rows)>=100: break
        if len(rows)>=100: break
    return {'status':lab.get('status'),'as_of':lab.get('as_of'),'rows':rows,
            'scope':'LATEST_100_POLICY_OBSERVATIONS; no portfolio feedback or continuous market path claim',
            'economic_edge_validated':False,'decision_effect':'NONE'}


def experiment_coverage(entry):
    """Summarize the retained trials even when none has a forward price."""
    try:
        return _experiment_groups(entry)
    except (KeyError, TypeError, IndexError, AttributeError):
        # Old receipts may only contain measured cohorts. Keep those visible.
        return None


def _experiment_groups(entry):
    import re
    from .entry_signals import MAX_ACTIVE, MAX_ARCHIVED
    records = entry.get("experiments")
    if not isinstance(records, list) or len(records) > MAX_ACTIVE + MAX_ARCHIVED:
        return None
    groups = {}
    for row in records:
        data = row["input"]
        strategy, family = data["strategy_id"], data["identity"][1]
        if not all(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", name)
                   for name in (strategy, family)):
            return None
        group = groups.setdefault((strategy,family), dict(strategy=strategy, family=family,
            cases=0, evaluations=0, scored=0, horizons={}))
        if len(groups) > 64:
            return None
        group["cases"] += 1
        for variant in row["variants"].values():
            decision = variant["decision"]
            group["evaluations"] += 1
            group["scored"] += int(decision.get("status") == "EVALUATED" and decision.get("score") is not None)
        for label in row.get("labels", []):
            seconds = label.get("horizon_seconds")
            if type(seconds) is not int or seconds <= 0 or len(group["horizons"]) > 16:
                return None
            counter = group["horizons"].setdefault(str(seconds), {"measured":0,"unavailable":0,"other":0})
            field = ("measured" if label.get("status") == "MEDIDO" else
                     "unavailable" if label.get("reason") == "horizon_or_book_unavailable" else "other")
            counter[field] += 1
    return {"retained": len(records), "groups": [groups[k] for k in sorted(groups)]}


def durable_report_view(report, *, catalog_ready_count, engine_views=None, family_view=None):
    """Persist a bounded selection contract; preserve full in-memory evaluation.

    Immutable preopen evidence and the causal checkpoint remain separate. The
    full computed report is stored and fingerprinted separately; large derived
    inventories are not repeated in the hot-path file.
    """
    base = ("schema", "mode", "as_of", "session", "phase", "status",
            "source_database_effect", "provider_requests", "provider_additional_budget",
            "production_limits_modified", "factual_execution", "real_orders_sent",
            "real_routes", "ppi_watch", "source_identity", "runtime_configuration",
            "capacity_policy", "checkpoint_reused", "preopen_immutable",
            "preopen_file", "preopen_quality", "capacity_open_status", "observation_execution",
            "active_paper_scanner_authority", "catalog_ready_count", "family_execution")
    view = {key: report[key] for key in base if key in report}
    quality = report.get("input_quality")
    truncated = (quality.get("observation_read_truncated")
                 if isinstance(quality, dict) else None)
    # Keep only this bounded read-coverage verdict in the public cut. An
    # unknown source value stays unknown; it is never promoted to complete.
    view["input_quality"] = {"observation_read_truncated":
                             truncated if type(truncated) is bool else "NO_VERIFICADO"}
    event_risk = report.get("event_risk")
    if isinstance(event_risk, list):
        event_risk = {"rows": event_risk}
    if isinstance(event_risk, dict):
        event_rows = event_risk.get("rows")
        if isinstance(event_rows, list):
            keys = ("symbol", "state", "reason", "as_of", "known_at", "published_at", "source")
            view["event_risk"] = {k: event_risk[k] for k in ("source", "state", "as_of") if k in event_risk}
            # A bounded page retains the producer's observed sample size.
            view["event_risk"].update(total=event_risk.get("total", len(event_rows)),
                                      rows=[{k: row[k] for k in keys if k in row} if isinstance(row, dict)
                                            else None for row in event_rows[:100]])
    view["catalog_ready_count"] = catalog_ready_count
    view["engines"] = {}
    for engine, plan in (() if engine_views is not None else report["engines"].items()):
        needed = {tuple(key) for key in plan["selected"]}
        needed.update(tuple(key) for key in plan.get("opened_priority", []))
        rows = [row for row in plan["telemetry"]
                if tuple(row["identity"]) in needed]
        if {tuple(row["identity"]) for row in rows} != needed:
            raise ValueError("SHADOW_SELECTED_TELEMETRY_INCOMPLETE")
        view["engines"][engine] = {
            "capacity": plan["capacity"],
            "phase": plan.get("phase", report.get("phase")),
            "preopen_digest": plan["preopen_digest"],
            "selected": plan["selected"],
            "opened_priority": plan.get("opened_priority", []),
            "telemetry": rows,
            "telemetry_total": len(plan["telemetry"]),
            "discovery": plan.get("discovery", {}),
        }
        for name in ("hot_count", "warm_count", "discovery_count"):
            if name in plan:
                view["engines"][engine][name] = plan[name]
    if engine_views is not None:
        view['engines'] = engine_views
    if family_view is not None:
        view['family_routing'] = family_view
    elif "family_routing" in report:
        view["family_routing"] = _durable_family_routing(report["family_routing"])
    # The dashboard consumes this bounded aggregate, never the full audit.
    # Previously only its status survived, so every funnel count was absent.
    funnel = report.get("operational_funnel", {})
    view["operational_funnel"] = {key: funnel[key] for key in (
        "status", "as_of", "by_currency_channel", "counts") if key in funnel}
    view['economic_exit_lab']=durable_exit_observations(report.get('economic_exit_lab',{}))
    entry = report.get("entry_signal_lab", {})
    if isinstance(entry, dict):
        cohorts = entry.get("cohorts") if isinstance(entry.get("cohorts"), list) else []
        # The full prospective audit stays in computed_report. CURRENT only
        # exposes a bounded, explicit sample with its original denominator.
        selected = sorted((row for row in cohorts if isinstance(row, dict)),
                          key=lambda row: (-(row.get("observations") if type(row.get("observations")) is int
                                              and row["observations"] >= 0 else 0),
                                           str(row.get("strategy_id") or ""),
                                           str(row.get("variant") or "")))[:10]
        keys = ("strategy_id", "variant", "family", "currency", "identity", "observations",
                "horizon_seconds", "entry_hour_art", "regime", "native_strategy_version",
                "native_configuration_fingerprint", "candidate_labels",
                "net_economic_observations", "net_candidate_labels", "net_cost_basis_counts",
                "net_candidate_cost_basis_counts", "distinct_native_market_inputs",
                 "hit_rate_gross", "candidate_hit_rate_gross", "hit_rate_modeled_net",
                 "candidate_hit_rate_modeled_net", "path_censored_observations", "auc_gross", "auc_modeled_net",
                "registry_sha256")
        view["entry_signal_lab"] = {
            "experiment_coverage": experiment_coverage(entry),
            "status": entry.get("status"), "as_of": entry.get("as_of"),
            "registered": entry.get("registered"),
            "registry_total": len(entry.get("registries")) if isinstance(entry.get("registries"), dict) else None,
            "native_decisions_observed": entry.get("native_decisions_observed"),
            "source_read_truncated": entry.get("source_read_truncated"),
            "cohort_total": len(cohorts), "cohorts_truncated": len(cohorts) > len(selected),
            "cohorts": [{key: row[key] for key in keys if key in row} for row in selected],
            "score_is_probability": False, "economic_edge_validated": False,
        }
        if "session_history" in entry:
            from .entry_signals import checked_session_history
            try:
                history = checked_session_history(entry["session_history"], entry["registered"], entry["as_of"])
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                history = None
            view["entry_signal_lab"]["session_history"] = history
    view["section_status"] = {key: report[key].get("status")
        for key in ("economic_exit_lab", "entry_signal_lab", "operational_funnel")
        if isinstance(report.get(key), dict)}
    return view


def _same_frozen_json(left, right):
    """Typed canonical equality for decoded JSON; no new encoding allocation."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return (left.keys() == right.keys() and all(
            _same_frozen_json(value, right[key]) for key, value in left.items()))
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(
            _same_frozen_json(a, b) for a, b in zip(left, right))
    if type(left) is float:
        return left == right and math.copysign(1, left) == math.copysign(1, right)
    return type(left) in (str, int, bool) and left == right


def _share_equal_frozen_rows(frozen):
    """Equal immutable rankings can share storage within this private tick.

    Engines retain independent envelopes/capacity fingerprints. Compare full
    values before sharing; no row, identity or provenance field is discarded.
    """
    rows = None
    for engine in frozen.get("frozen", {}).values():
        payload = engine.get("payload", {})
        candidate = payload.get("rows")
        if isinstance(candidate, list):
            # Python equality treats e.g. 0 and False or -0.0 and 0.0 as
            # equal. A canonical comparison is required before aliasing
            # independently attested rows. The OPEN cache shares these rows
            # once; subsequent ticks take the object-identity path.
            if rows is not None and _same_frozen_json(candidate, rows):
                payload["rows"] = rows
            else:
                rows = candidate
    return frozen


def durable_checkpoint_view(checkpoint):
    """Keep only causal state required by the next SHADOW tick."""
    view = {key: value for key, value in checkpoint.items()
            if key not in ("catalog_ready", "source_errors", "native_ppi_errors")}
    if "engines" in view:
        view["engines"] = {engine: {
            key: plan[key] for key in ("configuration_fingerprint", "planned_at", "instruments")
            if key in plan}
            for engine, plan in checkpoint["engines"].items()}
    return view


def shared_preopen_row_lists(report):
    """Only equal immutable preopen lists shared by engine envelopes are reusable."""
    if report.get("preopen_immutable") is not True:
        return ()
    groups = {}
    for engine in report.get("frozen", {}).values():
        if not isinstance(engine, dict):
            continue
        payload = engine.get("payload", {})
        rows = payload.get("rows") if isinstance(payload, dict) else None
        if type(rows) is list and len(rows) > 256:
            entry = groups.setdefault(id(rows), [rows, 0])
            entry[1] += 1
    return tuple(rows for rows, count in groups.values() if count > 1)


FUNNEL_TELEMETRY_FIELDS = frozenset(('identity', 'strategy', 'pipeline', 'state', 'source',
    'rejection_reason', 'promotion_reasons', 'promoted_at', 'discovery_age',
    'discovery_age_lower_bound', 'revisit_seconds', 'achieved_revisit_seconds',
    'time_to_warmup_seconds', 'event_to_promotion_seconds', 'warmup_progress'))
FAMILY_FIELDS = frozenset(('identity', 'strategy', 'engine', 'reason_codes', 'catalog_ready', 'readiness'))
CATALOG_FIELDS = frozenset(('ticker', 'instrument_type', 'market', 'currency', 'settlement', 'status', 'capability'))
_FUNNEL_FIELD_ORDER = tuple(sorted(FUNNEL_TELEMETRY_FIELDS))
_FUNNEL_FIELD_INDEX = MappingProxyType({name: index for index, name in enumerate(_FUNNEL_FIELD_ORDER)})
_MISSING_PROJECTION_FIELD = object()


class _ProjectionRow:
    """Readonly field bindings used only by the owned, consumed funnel view.

    The full audit and selected dashboard rows have independent owners. No
    complete source row, serialized value or cross-tick data cache is retained.
    """
    __slots__ = ('_values',)

    def __init__(self, row):
        object.__setattr__(self, '_values', tuple(row.get(name, _MISSING_PROJECTION_FIELD)
                                                for name in self._order))

    def __setattr__(self, name, value):
        raise TypeError('SHADOW_FUNNEL_PROJECTION_READONLY')

    def __getitem__(self, name):
        value = self._values[self._index[name]]
        if value is _MISSING_PROJECTION_FIELD:
            raise KeyError(name)
        return value

    def get(self, name, default=None):
        index = self._index.get(name)
        if index is None:
            return default
        value = self._values[index]
        return default if value is _MISSING_PROJECTION_FIELD else value


class _FunnelProjectionRow(_ProjectionRow):
    __slots__ = ()
    _order, _index = _FUNNEL_FIELD_ORDER, _FUNNEL_FIELD_INDEX


class _FamilyProjectionRow(_ProjectionRow):
    __slots__ = ()
    _order = tuple(sorted(FAMILY_FIELDS))
    _index = MappingProxyType({name: index for index, name in enumerate(_order)})


class _CatalogProjectionRow(_ProjectionRow):
    __slots__ = ()
    _order = tuple(sorted(CATALOG_FIELDS))
    _index = MappingProxyType({name: index for index, name in enumerate(_order)})


def _project(row, fields):
    return {key: value for key, value in row.items() if key in fields}


def _funnel_engine_views(engines):
    return {engine: {**{key: value for key, value in plan.items() if key != 'telemetry'},
                     'telemetry': [_FunnelProjectionRow(row) for row in plan['telemetry']]}
            for engine, plan in engines.items()}


def _stage_audit(spool, role, value):
    return spool.stage(role, value if isinstance(spool, cold_audit.Snapshot)
                       else canonical_ascii_chunks(value))


def _stage_preopen_rows(report, spool):
    nodes = {}
    wrappers = [engine.get('payload', {}) for engine in report.get('frozen', {}).values()]
    wrappers.append(report.get('tradeability', {}))
    for wrapper in wrappers:
        rows = wrapper.get('rows')
        if type(rows) is not list:
            continue
        key = id(rows)
        if key not in nodes:
            nodes[key] = _stage_audit(spool, 'preopen_rows', rows)
        wrapper['rows'] = nodes[key]


def bind_evidence(database, *, evidence_root=None, history_database=None,
                  source_roots=None, capacity_path=None, maximum_bytes=128 * 1024**2,
                  paper_selection_owner=False, downstream_paper=False):
    """One exact custody boundary for PAPER, CLOSED analytics and OPEN capture."""
    if paper_selection_owner:
        from rc6_workspace_identity_contract import checked_path
        database = checked_path(database).resolve(strict=True)
    else:
        database = Path(database).resolve(strict=True)
    history_database = Path(history_database).resolve() if history_database else None
    evidence_root = Path(evidence_root or (str(database) + ".shadow"))
    data_root = Path(os.getenv("DATA_DIR", str(database.parent.parent)))
    source_roots = list(dict.fromkeys(Path(p).resolve() for p in (
        source_roots if source_roots is not None else
        [data_root / "market", database.parent.parent / "market",
         Path(os.getenv("POROTA_IOL_SHADOW_ROOT", str(data_root / "market")))])))
    capacity_path = Path(capacity_path) if capacity_path else None
    from rc6_dynamic_universe.promotion import capacity_controller_from_environment
    controller = capacity_controller_from_environment(database)
    market_provider = controller.environ.get("POROTA_RC6_MARKET_PROVIDER", "PPI")
    if paper_selection_owner or downstream_paper:
        from rc6_paper_selection_contract import root
        if (market_provider != "IOL_REST" or
                (evidence_root.resolve() == root(database).resolve()) is not paper_selection_owner):
            raise ValueError("PAPER_SELECTOR_DIRECTORY_OR_PROVIDER_INVALID")
    all_source_paths = {source: [root / name for root in source_roots]
                        for source, name in SOURCE_FILES.items()}
    configured_iol = os.getenv("POROTA_IOL_SHADOW_CACHE_PATH", "").strip()
    if configured_iol:
        all_source_paths["IOL_MCP"].insert(0, Path(configured_iol).resolve())
    # PAPER samples native IOL from the ledger/runtime. The rotating audit
    # cache is not a native strategy sample. Only public BYMA is an external
    # observation input for the independent PAPER selector.
    source_paths = {"BYMA": all_source_paths["BYMA"]} if paper_selection_owner else all_source_paths
    # Excluding a read never removes input no-write protection.
    source_inputs = [p for paths in all_source_paths.values() for p in paths]
    source_inputs += [root / "rc6_ppi_capacity_latest.json" for root in source_roots]
    if paper_selection_owner:
        from rc6_workspace_identity_contract import artifact_root_for_path
        shadow_root = (artifact_root_for_path(database)/"dynamic-shadow").resolve()
        if any(p.resolve().is_relative_to(shadow_root) for p in source_inputs):
            raise ValueError("PAPER_SELECTION_SHADOW_ANALYTICS_SOURCE_FORBIDDEN")
    protected = ([database, history_database, capacity_path] + source_inputs
                 + capacity_protected_inputs(controller, evidence_root))
    files = EvidenceFiles(evidence_root, protected=protected, maximum_bytes=maximum_bytes)
    return SimpleNamespace(database=database, history_database=history_database,
        root=evidence_root, source_roots=source_roots, capacity_path=capacity_path,
        capacity_controller=controller, market_provider=market_provider,
        source_paths=source_paths, source_inputs=source_inputs, files=files,
        all_source_paths=all_source_paths)


def continue_legacy_cases(self, at):
    # Preserve actual OPEN evidence for existing SHADOW obligations only.
    # Neither family valuation nor tenure scoring executes in this lane.
    from . import family_execution, legacy_family, tenure
    from rc6_paper_selection_contract import ledger_source_identity
    if (self.paper_selection_owner or not self.downstream_paper or self.market_provider != "IOL_REST"
            or session_context(at)["phase"] != "OPEN"):
        return
    if not any(self.files.path(name).is_file() for name in (family_execution.JOURNAL, tenure.FILE)):
        return
    dataset = ledger_source_identity(self.database)
    with self.files as files:
        try:
            family = legacy_family.capture(files, self.source_paths, at, dataset=dataset)
            if family["active"] or family["status"] not in ("NO_EXISTING_CASES", "NOT_DUE"):
                LOG.info("SHADOW_LEGACY_FAMILY_CAPTURE status=%s backlog=%s gaps=%s provider_requests=0",
                         family["status"], family.get("backlog"), family.get("gaps"))
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError):
            LOG.warning("SHADOW_LEGACY_FAMILY_CAPTURE_UNAVAILABLE")
        try:
            path = files.path(tenure.FILE)
            if path.is_file():
                stat = path.stat()
                token = (dataset, stamp(at).astimezone(TZ).date(), stat.st_ino, stat.st_size, stat.st_mtime_ns)
                if token != self._legacy_tenure_no_due:
                    result = tenure.continue_due(files, self.database, at, dataset)
                    if result["due"] or str(result.get("status", "")).startswith("NO_VERIFICADO"):
                        LOG.info("SHADOW_LEGACY_TENURE_CAPTURE status=%s due=%s captured=%s provider_requests=0",
                                 result.get("status"), result["due"], result.get("captured"))
                    elif result["due"] == 0:
                        self._legacy_tenure_no_due = token
        except (OSError, EOFError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError):
            LOG.warning("SHADOW_LEGACY_TENURE_CAPTURE_UNAVAILABLE")



class OpenCapture:
    """No analytic ownership: retain only inputs needed by causal capture."""
    __slots__ = ("database", "root", "files", "source_paths", "_legacy_tenure_no_due")
    market_provider = "IOL_REST"
    downstream_paper = True
    paper_selection_owner = False

    def __init__(self, database, *, evidence_root, history_database=None):
        binding = bind_evidence(database, evidence_root=evidence_root,
                                history_database=history_database, downstream_paper=True)
        self.database = binding.database
        self.root = binding.root
        self.files = binding.files
        self.source_paths = binding.source_paths
        self._legacy_tenure_no_due = None
        # No retained capacity controller, runtime/report configuration or
        # analytics checkpoint. Protection of their paths is still identical.

    _continue_legacy_cases = continue_legacy_cases


class ShadowRuntime:
    def __init__(self, database, *, evidence_root=None, history_database=None,
                 source_roots=None, capacity_path=None, policies=None,
                 maximum_bytes=128 * 1024**2, row_limit=20000, spool_audit=False, defer_audit=False, shutdown_requested=None,
                 paper_selection_owner=False, downstream_paper=False, custody_should_abort=None):
        if type(defer_audit) is not bool or (defer_audit and not spool_audit):
            raise ValueError('SHADOW_DEFERRED_AUDIT_MODE_INVALID')
        if shutdown_requested is not None and not callable(shutdown_requested):
            raise ValueError('SHADOW_SHUTDOWN_CALLBACK_INVALID')
        if (type(paper_selection_owner) is not bool or type(downstream_paper) is not bool
                or (paper_selection_owner and (downstream_paper or spool_audit or defer_audit))):
            raise ValueError("PAPER_SELECTOR_OWNER_INVALID")
        self.paper_selection_owner = paper_selection_owner
        self.downstream_paper = downstream_paper
        self.shutdown_requested = shutdown_requested
        if custody_should_abort is not None and not callable(custody_should_abort):
            raise ValueError("SHADOW_CUSTODY_ABORT_CALLBACK_INVALID")
        self.custody_should_abort = custody_should_abort
        self.defer_audit = defer_audit
        self.pointer_committed_monotonic = None
        self._legacy_tenure_no_due = None
        self.publication_history = deque(maxlen=PUBLICATION_HISTORY_LIMIT)
        if type(spool_audit) is not bool:
            raise ValueError('SHADOW_SPOOL_MODE_INVALID')
        self.spool_audit = spool_audit
        binding = bind_evidence(database, evidence_root=evidence_root,
            history_database=history_database, source_roots=source_roots,
            capacity_path=capacity_path, maximum_bytes=maximum_bytes,
            paper_selection_owner=paper_selection_owner, downstream_paper=downstream_paper)
        self.database = binding.database
        self.history_database = binding.history_database
        self.root = binding.root
        self.source_roots = binding.source_roots
        self.capacity_path = binding.capacity_path
        self.policies = policies or {}
        self.capacity_controller = binding.capacity_controller
        self.market_provider = binding.market_provider
        self.maximum_bytes, self.row_limit = maximum_bytes, row_limit
        self.source_paths = binding.source_paths
        self.source_inputs = binding.source_inputs
        self.files = binding.files
        all_source_paths = binding.all_source_paths
        self._paper_open_freeze_cache = (preopen_revision.OpenFreezeCache(_share_equal_frozen_rows)
                                         if self.paper_selection_owner else None)
        configuration_inputs = {"version": VERSION, "row_limit": row_limit,
            "provider_additional_requests": 0, "tick_seconds": 30,
            "policies": self.policies, "history": str(self.history_database),
            "sources": {k: list(map(str, v)) for k, v in self.source_paths.items()},
            **({"source_policy": "PAPER_NATIVE_LEDGER_AND_PUBLIC_BYMA_V1"}
               if self.paper_selection_owner else {}),
            "capacity": str(self.capacity_path)}
        self.configuration = digest(configuration_inputs)
        # Reconstruct the independent PAPER owner's actual configuration for
        # the CLOSED consumer's continuity check, not as a selection input.
        self.paper_owner_configuration = digest({**configuration_inputs,
            "sources": {"BYMA": list(map(str, all_source_paths["BYMA"]))},
            "source_policy": "PAPER_NATIVE_LEDGER_AND_PUBLIC_BYMA_V1"})

    def _metadata(self, at, since):
        if self.paper_selection_owner:
            from rc6_workspace_identity_contract import checked_path
            expected = checked_path(self.database).stat()
        c = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=.005)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA query_only=ON")
            end = time.monotonic() + .75
            c.set_progress_handler(lambda: int(time.monotonic() > end), 1000)
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            dataset = None
            if self.paper_selection_owner:
                from rc6_workspace_identity_contract import identity_from_connection
                c.execute("BEGIN")
                safety = c.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
                if safety is None or tuple(safety) != ("PRODUCTION_PAPER", 0):
                    raise ValueError("PAPER_SELECTION_LEDGER_SAFETY_INVALID")
                dataset = identity_from_connection(c)["dataset_id"]
                info = self.database.stat()
                if (info.st_dev, info.st_ino) != (expected.st_dev, expected.st_ino):
                    raise ValueError("PAPER_SELECTION_LEDGER_REPLACED")
            else:
                if "paper_workspace" in tables:
                    row = c.execute("SELECT dataset_id FROM paper_workspace WHERE id=1").fetchone()
                    dataset = row[0] if row else None
                info = self.database.stat()
            source_id = digest({"dataset": dataset, "path": str(self.database),
                "inode": info.st_ino, "device": info.st_dev})
            failures = []
            if "paper_events" in tables:
                for r in c.execute("""SELECT event_at,event_type,detail FROM paper_events
                        WHERE event_type IN ('INTRADAY_SCALPING_UNSUPPORTED','INTRADAY_SCALPING_ERROR')
                        AND julianday(event_at)>=julianday(?) AND julianday(event_at)<=julianday(?)
                        ORDER BY id DESC LIMIT 200""", (since, at.isoformat())):
                    # New collector diagnostics retain exact five-part identity.
                    marker = ";shadow_identity="
                    if marker not in r["detail"]:
                        failures.append({"received_at": r["event_at"], "reason": "LEGACY_ERROR_IDENTITY_UNVERIFIED"})
                        continue
                    detail, encoded = r["detail"].split(marker, 1)
                    key = json.loads(encoded)
                    code = detail.split(":", 1)[-1].strip()
                    if len(key) != 5 or not all(isinstance(s, str) and s for s in key):
                        raise ValueError("PPI_ERROR_IDENTITY_INVALID")
                    failures.append({"identity": key, "source_at": r["event_at"],
                        "received_at": r["event_at"], "source": "PPI_INTRADAY_DIAGNOSTIC",
                        "endpoint": "intraday", "useful": False, "native_reason": code,
                        "source_clock_basis": "native error occurrence; no market quote", "fields": {}})
            return source_id, failures
        finally:
            c.close()

    def _sources(self, *, only=None):
        reports, errors = {}, []
        for source, paths in self.source_paths.items():
            if only is not None and source not in only:
                continue
            # Defence in depth if a future caller extends source_paths. Only
            # the official source capture envelope is a permitted PAPER read.
            if self.paper_selection_owner and source != "BYMA":
                continue
            for path in paths:
                try:
                    value = (_paper_public_source_input(path) if self.paper_selection_owner
                             else _json_input(path))
                    if value is not None:
                        reports[source] = value
                        break
                except (OSError, ValueError, TypeError):
                    errors.append({"source": source, "reason": "SOURCE_UNAVAILABLE_OR_INVALID"})
        return reports, errors

    _continue_legacy_cases = continue_legacy_cases

    def _capacity(self, *, as_of=None, capacity_policy=None):
        if (capacity_policy or {}).get("status") == "APPROVED_DYNAMIC":
            return self.capacity_controller.validated_report(
                as_of, expected_fingerprint=capacity_policy["fingerprint"])
        paths = [self.capacity_path] if self.capacity_path else [
            p / "rc6_ppi_capacity_latest.json" for p in self.source_roots]
        for path in paths:
            value = _json_input(path)
            if value is not None:
                return value
        return {}

    def _radar(self, observations, old, at, opening):
        """Only observed last-trade timestamps count, never total venue volume.

        A repeated source clock cannot create a new business. Minute points
        retained prospectively support same-window spread/price/new-trade events.
        """
        cutoff = at - timedelta(minutes=10)
        points = {digest((o["identity"], o.get("source"), o["source_at"])): o for o in old.get("points", [])
                  if cutoff <= stamp(o["source_at"]) <= at}
        counters = dict(old.get("counters", {}))
        last = dict(old.get("last_trade", {}))
        for o in sorted(observations, key=lambda r: (r["source_at"], r["received_at"])):
            if not o.get("useful") or o.get("endpoint") not in {"current", "radar"}:
                continue
            when = stamp(o["source_at"])
            if when < max(opening, cutoff) or (at - when).total_seconds() > 120:
                continue
            ident = digest(o["identity"])
            previous = stamp(last[ident]) if ident in last else None
            if o.get("is_trade") and (previous is None or when > previous):
                counters[ident] = counters.get(ident, 0) + 1
                last[ident] = when.isoformat()
            # Preserve the originally observed count on repeat/revision.
            key = digest((o["identity"], o.get("source"), o["source_at"]))
            fields = dict(o.get("fields", {}))
            if o.get("is_trade"):
                fields["trades"] = points.get(key, {}).get("fields", {}).get("trades", counters.get(ident))
            points[key] = {**o, "endpoint": "radar", "fields": fields,
                "trade_count_basis": ("WORKER_OBSERVED_DISTINCT_NATIVE_LAST_TRADE_TIMESTAMPS"
                    if o.get("is_trade") else "NATIVE_SOURCE_FIELDS_ONLY; no inferred trade count")}
        if len(points) > self.row_limit:
            raise ValueError("SHADOW_RADAR_CAPACITY_REACHED")
        return {"points": list(points.values()), "counters": counters, "last_trade": last}

    def tick(self, as_of, *, live_selection=False, planned_attempt=None):
        # In-memory diagnostic only. A failed/new cut cannot reuse a prior
        # live profile; its digest is bound later by the PAPER timing writer.
        self.last_live_selector_profile = None
        tick_started = time.monotonic()
        measured_at = tick_started
        tick_cpu_started = time.process_time()
        measured_cpu_at = tick_cpu_started
        phase_seconds, phase_cpu_seconds, phase_peak_rss = {}, {}, {}
        storage_profile = {}
        allocator_phases = {}
        def stored(name, operation):
            wall, cpu = time.monotonic(), time.process_time()
            before = resource.getrusage(resource.RUSAGE_SELF)
            value = operation()
            after = resource.getrusage(resource.RUSAGE_SELF)
            storage_profile[name] = {'wall_seconds':round(time.monotonic()-wall, 6),
                'cpu_seconds':round(time.process_time()-cpu, 6),
                'major_faults':after.ru_majflt-before.ru_majflt,
                'block_outputs':after.ru_oublock-before.ru_oublock,
                'peak_rss_kib':after.ru_maxrss}
            return value
        def measured(name):
            nonlocal measured_at, measured_cpu_at
            if (self.downstream_paper and self.custody_should_abort is not None
                    and self.custody_should_abort()):
                raise ValueError("SHADOW_DAILY_WORK_WINDOW_EXPIRED")
            ended = time.monotonic()
            cpu_ended = time.process_time()
            phase_seconds[name] = round(max(0, ended-measured_at), 3)
            phase_cpu_seconds[name] = round(max(0, cpu_ended-measured_cpu_at), 3)
            phase_peak_rss[name] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            measured_at, measured_cpu_at = ended, cpu_ended
        def measured_live(name):
            # No additional SQL, files, allocator work or authority. Missing
            # measurements invalidate the profile, never the live selection.
            nonlocal measured_at, measured_cpu_at
            try:
                ended, cpu_ended = time.monotonic(), time.process_time()
                phase_seconds[name] = round(max(0, ended-measured_at), 3)
                phase_cpu_seconds[name] = round(max(0, cpu_ended-measured_cpu_at), 3)
                measured_at, measured_cpu_at = ended, cpu_ended
            except Exception:
                pass
        at = stamp(as_of)
        self.last_closed_learning_progress = None
        self.last_closed_audit_reference = None
        if ((self.paper_selection_owner and not live_selection) or
                (self.downstream_paper and live_selection)):
            raise ValueError("PAPER_SELECTOR_WRONG_OWNER")
        if (self.downstream_paper and self.market_provider == "IOL_REST"
                and postclose_session(at) is None):
            raise ValueError("SHADOW_NEW_CLOSED_WORK_OUTSIDE_CLOSED")
        with self.files as files, ExitStack() as stack:
            spool = (stack.enter_context(cold_audit.Snapshot(files, should_abort=self.shutdown_requested, custody_should_abort=self.custody_should_abort) if self.defer_audit else AuditSpool(files))
                     if self.spool_audit and not live_selection else None)
            parts = stack.enter_context(CheckpointParts(files, checkpoint_ascii_chunks)) if spool else None
            if spool:
                spool.external_bytes = parts.temporary_bytes
            engine_views = family_view = None
            capacity_policy = self.capacity_controller.state(at)
            configuration_inputs = {"runtime": self.configuration,
                "capacity_policy": capacity_policy["fingerprint"],
                "entry_signal_lab": "rc6.runtime-entry-signals.v1",
                "operational_funnel": "rc6.prospective-operational-funnel.v1"}
            configuration = digest(configuration_inputs)
            checkpoint_name = "live-selection-checkpoint.json.gz" if live_selection else "checkpoint.json.gz"
            previous = dict(parts.head) if parts else (files.read(checkpoint_name) or {})
            if parts:
                allocator_phases['checkpoint_verified'] = release_idle_heap()
            if previous and stamp(previous["as_of"]) > at:
                raise ValueError("SHADOW_CHECKPOINT_FROM_FUTURE")
            self.last_sqlite_diagnostics = {}
            source_id, failures = self._metadata(at, previous.get("as_of", at.isoformat()))
            sources, source_errors = self._sources()
            family_cut = None
            # PAPER owns selection, not experimental family cash journals or
            # buy-and-hold models. The downstream SHADOW owner observes the
            # real CLOSED cut; an uncaptured OPEN cut is not reconstructed.
            closed_models = self.downstream_paper and session_context(at)["phase"] == "CLOSED"
            model_owner = (self.market_provider == "IOL_REST" and not self.paper_selection_owner
                           and (not self.downstream_paper or closed_models))
            if model_owner:
                # Each family owns its window. A missing equity preopen plan
                # must not suppress a fund NAV, debt mark or matured repo.
                from . import family_execution
                try:
                    family_cut = family_execution.publish(files, sources, at, source_id,
                        **({"closed_observation":True} if closed_models else {}))
                except (OSError, sqlite3.Error):
                    LOG.exception("SHADOW_FAMILY_PUBLICATION_UNAVAILABLE")
                    family_cut = family_execution.journal_unavailable(at, closed_observation=closed_models)
                measured("family_execution")
            # The optional full-quote read is not a selection input. Avoid
            # its SQL and quote reconstruction in PAPER and CLOSED SHADOW.
            tenure_quotes = {} if model_owner and not closed_models else None
            inputs = read_runtime(self.database, as_of=at, tenure_quotes=tenure_quotes, row_limit=self.row_limit, market_provider=self.market_provider,
                                  query_budget_seconds=2.0,
                                  diagnostics=self.last_sqlite_diagnostics,
                                  live_selection=live_selection)
            if model_owner:
                from . import tenure
                try:
                    tenure.publish(files, inputs["catalog"], tenure_quotes or {}, at, source_id,
                                   **({"closed_observation":True} if closed_models else {}))
                except (OSError, EOFError, KeyError, TypeError, ValueError, ArithmeticError):
                    LOG.exception("SHADOW_TENURE_PUBLICATION_UNAVAILABLE")
                if tenure_quotes is not None:
                    tenure_quotes.clear()
            reuse = (previous.get("source_identity") == source_id and
                     previous.get("runtime_configuration") == configuration)
            if not reuse:
                previous = {}
            elif parts and previous.get('session') == session_context(at)['session']:
                previous['engines'] = parts.load('engines')
            # Source identity and runtime configuration are part of the durable
            # checkpoint, independent of the planner's capacity fingerprint.
            started = previous.get("started_at", at.isoformat())
            context = session_context(at)
            iol_cycles = inputs.pop("iol_capacity_cycles")
            capacity = (iol_cycles if self.market_provider == "IOL_REST" else
                        self._capacity(as_of=at, capacity_policy=capacity_policy))
            measured("state_and_inputs")
            def build_cut(known):
                from .preopen import build_preopen_inputs
                pre = build_preopen_inputs(self.database, self.history_database, as_of=at,
                    session_open=context["opening"], cutoff=context["cutoff"], knowledge_cutoff=known)
                hints = {}
                if known is not None and pre["sessions"]:
                    from .preopen_reference import read_references
                    hints, pre["quality"]["symbol_references"] = read_references(
                        self.database, catalog=inputs["catalog"], source_identity=source_id,
                        session=pre["sessions"][-1], knowledge_cutoff=known)
                bundle = {**inputs, **pre, "as_of": at.isoformat(),
                    "session_open": context["opening"].isoformat(),
                    "preopen_cutoff": context["cutoff"].isoformat(), "frozen_at": at.isoformat(),
                    "knowledge_cutoff": known, "discovery_references": hints,
                    "capacity_report": capacity, "capacity_policy": capacity_policy,
                    "policies": self.policies, "observations": [], "market_provider": self.market_provider}
                pre_report = run_shadow(bundle, frozen_only=True, owned_frozen=True)
                return {"schema": VERSION, "source_identity": source_id,
                    "frozen": pre_report["frozen"], "quality": pre["quality"],
                    "intraday_history": pre.get("intraday_history", [])}
            if self.downstream_paper:
                from rc6_paper_selection_contract import root
                freeze_name, frozen = preopen_revision.read_existing(EvidenceFiles(root(self.database)),
                    source_id=source_id, context=context, at=at, iol=True)
            else:
                cache = self._paper_open_freeze_cache
                if cache is not None:
                    cache.bind((source_id, context["session"]) if context["phase"] == "OPEN" else None)
                    if context["phase"] != "OPEN":
                        cache = None
                freeze_name, frozen = preopen_revision.resolve(files, source_id=source_id, context=context,
                    at=at, iol=self.market_provider == "IOL_REST", build=build_cut, cache=cache)
            del build_cut
            if frozen is not None:
                _share_equal_frozen_rows(frozen)
            measured("preopen")
            base = {"schema": VERSION, "mode": "SHADOW", "as_of": at.isoformat(),
                "session": context["session"], "phase": context["phase"],
                "source_database_effect": "READ_ONLY", "provider_requests": 0,
                "provider_additional_budget": {"current": 0, "book": 0, "intraday": 0},
                "production_limits_modified": capacity_policy["production_limits_modified"],
                "factual_execution": "NOT_CALLED",
                "real_orders_sent": 0, "real_routes": "NOT_CALLED", "ppi_watch": "UNTOUCHED",
                "source_errors": source_errors, "native_ppi_errors": failures,
                "checkpoint_reused": reuse, "runtime_configuration": configuration,
                "capacity_policy": capacity_policy,
                "catalog_ready": inputs["catalog"],
                "source_identity": source_id}
            checkpoint = {**base, "started_at": started}
            ready_count = len(inputs['catalog'])
            preopen_digests = {key: value['digest']
                for key, value in (frozen or {}).get('frozen', {}).items()}
            if frozen is None:
                report = {**base, "status": "PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION",
                          "engines": {}, "catalog_ready_count": len(inputs["catalog"])}
            else:
                # Retain only causal radar points; re-reading a historical DB
                # row cannot create an event before this worker first existed.
                observations = [o for o in inputs["observations"]
                    if stamp(o["source_at"]) >= stamp(started)
                    and stamp(o["received_at"]) > stamp(previous.get("as_of", started))]
                observations += [o for o in failures if o.get("identity")]
                compatible = previous if previous.get("session") == context["session"] else {}
                source_reports = [source_observations(value, source=name, as_of=at)
                    for name, value in sources.items() if name != "IOL_FAMILY_REFERENCE"]
                external = [{**o, "endpoint": "radar"} for r in source_reports for o in r["observations"]
                    if o.get("identity") and o.get("source_at") and o.get("received_at")
                    and stamp(started) <= stamp(o["source_at"]) <= stamp(o["received_at"]) <= at
                    and stamp(o["received_at"]) > stamp(previous.get("as_of", started))]
                radar = self._radar(observations + external, compatible.get("radar", {}), at, context["opening"])
                checkpoint["radar"] = radar
                observations += radar["points"]
                bundle = {**inputs, "as_of": at.isoformat(),
                    "session_open": context["opening"].isoformat(),
                    "preopen_cutoff": context["cutoff"].isoformat(),
                    "frozen_at": frozen["frozen"]["SCALPING"]["payload"]["frozen_at"],
                    "sessions": frozen["frozen"]["SCALPING"]["payload"]["sessions"],
                    "rankings": frozen["frozen"]["SCALPING"]["payload"],
                    "frozen": frozen["frozen"], "intraday_history": frozen["intraday_history"],
                    "capacity_report": capacity, "capacity_policy": capacity_policy,
                    "policies": self.policies, "market_provider": self.market_provider,
                    "observations": observations,
                    "source_observation_reports": source_reports,
                    "observation_not_before": started,
                    "observation_received_after": previous.get("as_of", started),
                    "sources": {k: v for k, v in sources.items() if k != "IOL_FAMILY_REFERENCE"}}
                result = run_shadow(bundle, previous=compatible)
                from .stages import enrich_pipeline
                result = enrich_pipeline(self.database, result, as_of=at, compact_missing=True)
                report = {**result, **base, "status": "SHADOW_OBSERVING",
                    "preopen_quality": frozen["quality"],
                    "preopen_immutable": True, "preopen_file": freeze_name,
                    "capacity_open_status": (result["engines"]["EQUITY_SPOT"]["capacity"]["status"]
                        if self.market_provider == "IOL_REST" else
                        "NO_VERIFICADO" if not capacity else capacity.get("status")),
                    "observation_execution": ("LOCAL_REUSE_ONLY; IOL REST"
                                              if self.market_provider == "IOL_REST" else
                                              "LOCAL_REUSE_ONLY; native PPI Intraday preserved"),
                    "active_paper_scanner_authority": "FACTUAL_SIGNAL_AND_ADMISSION_UNCHANGED; sampling_policy="
                        + capacity_policy["status"] + "; PAPER broker NOT_CALLED"}
                checkpoint["engines"] = result["engines"]
                # The planner has completed all reads and shared allocation
                # against its old state. New plans own their surviving values.
                # Do not retain the decoded old instruments beside the full
                # family/funnel audit; lab/entry/funnel keep their own roles.
                previous.pop("engines", None)
                compatible = bundle = observations = source_reports = None
                if not spool:
                    allocator_phases['planner_completed'] = release_idle_heap()
            measured("planner_pipeline")
            if family_cut is not None:
                report["family_execution"] = family_cut
            if live_selection:
                from .persistence import LIVE_SELECTION_FILE, LIVE_SELECTION_SCHEMA

                live = durable_report_view(report, catalog_ready_count=ready_count)
                from .selection_measurements import retain_live_receipt, selection_measurements
                if live.get("status") == "SHADOW_OBSERVING":
                    live["selection_measurements"] = selection_measurements(report)
                if self.paper_selection_owner:
                    from rc6_paper_selection_contract import operational_report
                    live = operational_report(live)
                    if live["phase"] == "OPEN" and planned_attempt is not None:
                        # Report digest binds the already durable STARTED marker.
                        # An unavailable learning ledger never changes observation authority.
                        from rc6_paper_selector_schedule import report_binding
                        if (planned_attempt.get("state") == "STARTED" and
                                planned_attempt.get("source_identity") == live["source_identity"] and
                                planned_attempt.get("session") == live["session"] and
                                planned_attempt.get("planned_as_of") == live["as_of"]):
                            live["planned_attempt"] = report_binding(planned_attempt)
                        else:
                            live["planned_attempt"] = {"state":"NO_VERIFICADO"}
                fingerprint = digest(live)
                source, tree = os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA")
                try:
                    receipt = retain_live_receipt(files, live, fingerprint, source, tree)
                except (ValueError, OSError, TypeError):
                    receipt = {"status": "RETENTION_UNAVAILABLE"}
                    LOG.warning("SHADOW_LIVE_RECEIPT_RETENTION_UNAVAILABLE")
                files.write(checkpoint_name, durable_checkpoint_view(checkpoint))
                if self.paper_selection_owner:
                    measured_live("receipt_and_checkpoint")
                if self.paper_selection_owner:
                    from rc6_paper_selection_contract import FILE, PAYLOAD_LIMIT, envelope
                    files.write(FILE, envelope(live, receipt, source_sha=source, source_tree=tree),
                                payload_limit=PAYLOAD_LIMIT)
                    trace_ready = live["status"] == "PAPER_SELECTION_OBSERVED"
                else:
                    files.write(LIVE_SELECTION_FILE, {"schema": LIVE_SELECTION_SCHEMA,
                        "report": live, "sha256": fingerprint, "source_sha": source,
                        "source_tree": tree, "retained_receipt": receipt})
                    trace_ready = live["status"] == "SHADOW_OBSERVING"
                if self.paper_selection_owner:
                    measured_live("selection_publication")
                trace_state = "NOT_ATTEMPTED"
                if live["phase"] == "OPEN" and trace_ready:
                    try:
                        from .selection_trace import publish
                        publish(files, report, live, fingerprint, started=tick_started, stop=self.shutdown_requested)
                        trace_state = "RETURNED"
                    except Exception as error:
                        # A diagnostic cannot revoke an already committed selection.
                        trace_state = "FAILED"
                        LOG.warning("SHADOW_SELECTION_TRACE_UNAVAILABLE:%s", type(error).__name__)
                if self.paper_selection_owner:
                    measured_live("selection_trace")
                    try:
                        # No SQL plans, identities, or exception text enter the
                        # receipt. Keep the report and its fingerprint untouched.
                        sql = self.last_sqlite_diagnostics
                        self.last_live_selector_profile = {"selector_digest": fingerprint,
                            "profile": {"stages": {name: {"wall_seconds": seconds,
                                "cpu_seconds": phase_cpu_seconds[name]}
                                for name, seconds in phase_seconds.items()},
                                "sql": {"elapsed_ms": sql["sql_elapsed_ms"],
                                        "transform_ms": sql["transform_elapsed_ms"],
                                        "stage_count": len(sql["stages"])}
                                    if {"sql_elapsed_ms", "transform_elapsed_ms", "stages"} <= sql.keys() else None,
                                "trace_state": trace_state}}
                    except Exception:
                        self.last_live_selector_profile = None
                return live
            hot = report
            if spool:
                engine_views = durable_report_view(report, catalog_ready_count=ready_count)['engines']
                hot = {**base, 'status': report['status'],
                       'engines': _funnel_engine_views(report['engines']),
                       'input_quality': report.get('input_quality')}
                # Only explicit operational inputs survive the completed planner.
                if 'causal_discovery_evidence' in report:
                    hot['causal_discovery_evidence'] = report['causal_discovery_evidence']
                hot['catalog_ready'] = [_CatalogProjectionRow(row) for row in inputs['catalog']]
                checkpoint = durable_checkpoint_view(checkpoint)
                result = compatible = bundle = external = observations = source_reports = None
                _stage_preopen_rows(report, spool)
                report['engines'] = _stage_audit(spool, 'engines', report['engines'])
                for key in ('source_reports', 'events'):
                    if key in report:
                        report[key] = _stage_audit(spool, key, report[key])
                frozen = pre = pre_report = None
                allocator_phases['planner_staged'] = release_idle_heap()
            from .families import family_reports
            from .lab import evaluate_runtime_lab
            from .entry_signals import evaluate_runtime_entry_signals
            from .funnel import evaluate_runtime_funnel
            report["family_routing"] = family_reports(self.database, as_of=at,
                catalog=inputs["full_catalog"], sources=sources,compact_missing=True)
            measured("family_routing")
            if spool:
                family = report['family_routing']
                family_view = _durable_family_routing(family)
                hot['family_routing'] = {'families': family.get('families', []),
                    'instruments': [_FamilyProjectionRow(row) for row in family.get('instruments', [])]}
                report['family_routing'] = _stage_audit(spool, 'family_routing', family)
                report['catalog_ready'] = _stage_audit(spool, 'catalog_ready', report['catalog_ready'])
                family = inputs = sources = base = None
                allocator_phases['family_staged'] = release_idle_heap()
            if self.market_provider == "IOL_REST" and context["phase"] == "CLOSED":
                from .live_learning import resume_at_close
                expected_paper_configuration = (digest({**configuration_inputs,
                    "runtime": self.paper_owner_configuration}) if self.downstream_paper else None)
                recovered = resume_at_close(files, previous, checkpoint,
                    expected_paper_configuration=expected_paper_configuration)
            else:
                recovered = {}
            if recovered:
                previous["lab"] = recovered.pop("lab")
            elif parts and reuse:
                previous['lab'] = parts.load('lab')
            report["economic_exit_lab"], checkpoint["lab"] = evaluate_runtime_lab(
                self.database, as_of=at, previous=previous.get("lab"))
            previous.pop("lab", None)
            measured("economic_exit_lab")
            if recovered:
                previous["entry_signals"] = recovered.pop("entry_signals")
            elif parts and reuse:
                previous['entry_signals'] = parts.load('entry_signals')
            report["entry_signal_lab"], checkpoint["entry_signals"] = evaluate_runtime_entry_signals(
                self.database, as_of=at, previous=previous.get("entry_signals"))
            previous.pop("entry_signals", None)
            measured("entry_signal_lab")
            if parts and reuse:
                previous['funnel'] = parts.load('funnel')
            report["operational_funnel"], checkpoint["funnel"] = evaluate_runtime_funnel(
                self.database, as_of=at, planner_report=hot,
                entry_signal_report=report["entry_signal_lab"],
                exit_lab_report=report["economic_exit_lab"], previous=previous.get("funnel"),
                private_runtime=True, consume_planner=bool(spool))
            if self.downstream_paper and context["phase"] == "CLOSED":
                self.last_closed_learning_progress = closed_learning_progress(self, checkpoint, report)
            measured("operational_funnel")
            # Never call a signal, economics or risk result as an execution
            # callback. These reports cannot reach the factual broker.
            if spool:
                for key in ('economic_exit_lab', 'entry_signal_lab', 'operational_funnel', 'event_risk'):
                    if key in report:
                        hot[key] = report[key]
                # Restore all bounded dashboard metadata from the actual audit.
                for key in ('preopen_immutable', 'preopen_file', 'preopen_quality',
                            'capacity_open_status', 'observation_execution', 'active_paper_scanner_authority',
                            'family_execution'):
                    if key in report:
                        hot[key] = report[key]
            reusable_rows = () if spool else shared_preopen_row_lists(report)
            durable = durable_report_view(hot, catalog_ready_count=ready_count,
                engine_views=engine_views, family_view=family_view)
            causal = durable_checkpoint_view(checkpoint)
            # These inputs have no remaining caller. Releasing local references
            # preserves every value still owned by report/durable/causal, while
            # avoiding a previous tick and unused source data beside the audit.
            previous = compatible = bundle = inputs = sources = source_reports = observations = None
            capacity = frozen = checkpoint = result = base = None
            audit = stored('computed', lambda: (
                spool.seal(report, source_as_of=at.isoformat(), configuration=configuration)
                if self.defer_audit else
                files.write_streamed_report(report, immutable_shared_rows=reusable_rows)
                if reusable_rows else files.write_streamed_report(report)))
            # Deferred HOT is the current snapshot seal; the retained writer
            # profile belongs to the PREVIOUS COLD materialization.
            if not self.defer_audit:
                storage_profile['computed'].update(getattr(files,'report_write_profile',{}))
            durable["computed_report"] = audit
            if self.last_closed_learning_progress is not None:
                self.last_closed_audit_reference = audit
            stored('latest', lambda: files.write("latest.json.gz", durable))
            stored('checkpoint', lambda: files.write_checkpoint(causal) if spool
                   else files.write("checkpoint.json.gz", causal))
            measured("durable_serialization")
            status = {k: report[k] for k in ("schema", "as_of", "phase", "status", "mode",
                "provider_requests", "real_orders_sent", "real_routes", "source_database_effect")}
            status.update(configuration_fingerprint=configuration,
                preopen_digests=preopen_digests,
                catalog_ready_count=ready_count, report_digest=digest(durable),
                computed_report_digest=audit.get("sha256"), report_projection="SELECTION_CONTRACT_V1",
                provider_capacity_open="NO_VERIFICADO", ppi_watch="UNTOUCHED",
                capacity_policy_status=capacity_policy["status"],
                entry_signal_lab_status=report["entry_signal_lab"]["status"],
                operational_funnel_status=report["operational_funnel"]["status"])
            if self.last_closed_learning_progress is not None:
                status["closed_learning_progress"] = self.last_closed_learning_progress
            if self.defer_audit:
                status["computed_audit_contract"] = "rc6.computed-audit-reference.v2"
            status["runtime_sql_diagnostics"] = _runtime_sql_status(self.last_sqlite_diagnostics)
            status['generation_timing'] = {'poll_seconds':POLL_SECONDS,
                'tick_seconds':round(time.monotonic()-tick_started,3),
                'tick_measurement_boundary':'BEFORE_STATUS_AND_CURRENT',
                'stages_seconds':phase_seconds,
                'tick_cpu_seconds':round(time.process_time()-tick_cpu_started,3),
                'stages_cpu_seconds':phase_cpu_seconds,
                'stages_process_peak_rss_kib':phase_peak_rss,
                'storage_profile':storage_profile,
                'allocator_phases':allocator_phases,
                'process_peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
            if spool:
                status['generation_timing']['audit_staging'] = list(spool.profile)
            publish_started = time.monotonic()
            files.write("status.json", status)
            committed = files.publish_generation(durable, status)
            publish_completed = time.monotonic()
            self.pointer_committed_monotonic = publish_completed
            if not self.defer_audit:
                files.prune_computed_reports(keep=audit["file"])
            # Separate receipt avoids a circular hash: the immutable cut is
            # already committed. These clocks never replace the source as_of.
            publication = {"schema":"rc6.publication-cost.v1",
                **committed, "source_as_of":at.isoformat(),
                "publish_completed_at":datetime.now(timezone.utc).isoformat(),
                "start_compute_monotonic":tick_started,
                "pointer_committed_monotonic":publish_completed,
                "total_seconds":round(publish_completed-tick_started,6),
                "total_cpu_seconds":round(time.process_time()-tick_cpu_started,6),
                "publish_seconds":round(publish_completed-publish_started,6),
                "prune_seconds":round(time.monotonic()-publish_completed,6),
                "poll_seconds":POLL_SECONDS}
            files.write("publication.json", publication)
            observation = {key: publication[key] for key in (*PUBLICATION_COORDINATES, 'source_as_of',
                           'publish_completed_at', 'total_seconds', 'total_cpu_seconds')}
            observation.update(phase=status['phase'], tick_seconds=status['generation_timing']['tick_seconds'],
                               funnel=_generation_funnel(report['operational_funnel']),
                               cold_snapshot_id=audit.get('snapshot_id'))
            if self.publication_history and self.publication_history[-1]['sequence'] == observation['sequence']:
                self.publication_history.pop()
            self.publication_history.append(observation)
            try:
                files.write(PUBLICATION_HISTORY_FILE, {'schema': PUBLICATION_HISTORY_SCHEMA,
                    'worker_pid': os.getpid(), 'source_sha': os.getenv('POROTA_BUILD_SHA'),
                    'source_tree': os.getenv('POROTA_CANDIDATE_TREE_SHA'), 'observations': list(self.publication_history)})
            except (OSError, ValueError) as exc:
                LOG.warning('DYNAMIC_SHADOW_PUBLICATION_HISTORY_UNAVAILABLE:%s', type(exc).__name__)
            return hot


# At most one extra allocator collection per minute; never on every one-second
# OPEN poll. Full CLOSED cuts retain their existing post-commit collection.
_IDLE_HEAP_TRIM_INTERVAL_SECONDS = 60


def _release_idle_heap_logged():
    try:
        LOG.info("DYNAMIC_SHADOW_IDLE_MEMORY %s", json.dumps(release_idle_heap(), sort_keys=True))
    except Exception as memory_error:
        # Optional allocator telemetry cannot revoke a committed financial cut
        # or terminate the scanner's child loop.
        LOG.warning("DYNAMIC_SHADOW_IDLE_MEMORY_UNAVAILABLE:%s", type(memory_error).__name__)


class _PaperPublicationCursor:
    """Retain only the receipt token and retry clock between OPEN polls."""
    __slots__ = ("last", "pending", "pending_since")

    def __init__(self):
        self.last = self.pending = self.pending_since = None

    def capture(self, worker, database, as_of, clock_fn, stop):
        # Scope the verified report, schedule and downstream result to this
        # call: a multi-MiB publication must not stay live until the next cut.
        from rc6_paper_selection_contract import FILE, root
        from rc6_paper_selection_reader import read_paper_operational_selection
        from .live_learning import advance_from_paper, _deferred_root_exists, publish_deferred_status, strict_downstream
        attempted = False
        try:
            stat = (root(database)/FILE).stat()
            token = stat.st_ino, stat.st_size, stat.st_mtime_ns
            if token != self.last:
                attempted = True
                wants_schedule=(strict_downstream(worker)
                                or os.getenv("POROTA_SHADOW_DEFERRED_LEARNING","false").lower() in ("true","1")
                                or _deferred_root_exists(worker))
                if wants_schedule:
                    published=read_paper_operational_selection(root(database),as_of=as_of,include_schedule=True)
                else:
                    published=read_paper_operational_selection(root(database),as_of=as_of)
                # A producer publication and the small diagnostic SQLite
                # terminal commit are independently atomic. Retry the SAME
                # token within one native budget; never poll an unchanged
                # broken receipt indefinitely.
                if self.pending != token:
                    self.pending = token
                    self.pending_since = time.monotonic()
                schedule=published.get("schedule") or {}
                retry_window=time.monotonic()-self.pending_since<POLL_SECONDS
                retryable=wants_schedule and (
                    schedule.get("state")=="STARTED" or
                    (schedule.get("state")=="NO_VERIFICADO" and schedule.get("reason") in
                        {"PAPER_PLANNED_UNVERIFIED","PAPER_PLANNED_ATTEMPT_NOT_FOUND"}) or
                    (published.get("state")=="NO_VERIFICADO" and published.get("reason") in
                        {"PAPER_SELECTION_UNVERIFIED","PAPER_SELECTION_NOT_PUBLISHED"}))
                if not (retryable and retry_window):
                    downstream=advance_from_paper(worker,published,clock=clock_fn,stop=stop)
                    retry_downstream=(wants_schedule and isinstance(downstream,dict) and
                                      downstream.get("status")=="DEFERRED_STATUS_UNAVAILABLE")
                    if not (retry_downstream and retry_window):
                        self.last = token
                        if wants_schedule:
                            publish_deferred_status(worker,downstream,clock=clock_fn,phase="OPEN",selection=published)
                        if isinstance(downstream,dict):
                            LOG.info("SHADOW_DEFERRED_PROGRESS status=%s backlog=%s real_orders_sent=0",
                                     downstream.get("status"),downstream.get("backlog"))
        except (OSError, ValueError, KeyError, TypeError):
            LOG.warning("SHADOW_PAPER_SELECTION_CAPTURE_UNAVAILABLE")
        return attempted


def _runtime_failure_location(exc):
    """Extract only scalar coordinates; a worker must never own traceback frames.

    The innermost frame's f_back chain retains a failed tick's full inputs and
    outputs even after Python clears the exception variable. Confine traceback
    traversal to this short-lived call; preserve the deepest reviewed site.
    """
    # Only a reviewed source location is published. Never
    # persist exception text, SQL, paths or a traceback.
    allowed = {
        "rc6_dynamic_universe/runtime.py": "runtime",
        "rc6_shadow_runtime/worker.py": "worker",
        "rc6_shadow_runtime/preopen.py": "preopen",
        "rc6_dynamic_universe/promotion.py": "promotion",
        "rc6_shadow_runtime/stages.py": "stages",
        "rc6_shadow_runtime/families.py": "families",
        "rc6_shadow_runtime/lab.py": "lab",
        "rc6_shadow_runtime/entry_signals.py": "entry_signals",
        "rc6_shadow_runtime/funnel.py": "funnel",
        "rc6_shadow_runtime/source_reads.py": "source_reads",
        "rc6_shadow_runtime/read_contract.py": "read_contract",
        "rc6_shadow_runtime/persistence.py": "persistence",
        "rc6_shadow_runtime/cold_audit.py": "cold_audit",
        "rc6_audit_evidence/sqlite_snapshot.py": "snapshot",
        "rc6_dynamic_universe/common.py": "common",
        "rc6_dynamic_universe/live.py": "live",
    }
    location = {}
    for frame, line in traceback.walk_tb(exc.__traceback__):
        filename = frame.f_code.co_filename.replace("\\", "/")
        for suffix, module in allowed.items():
            if filename.endswith("/" + suffix):
                location["error_module"] = module
                location["error_line"] = line
    return location


# Keep the fast cadence on normal cuts. Only a measured, overdue downstream
# CLOSED cycle gets a recovery interval. Reuse the existing retry ceiling and
# poll slice: this never grants source freshness or any market authority.
# Marker checks are deliberately cheaper than the authoritative CLOSED proof.
# A match only postpones work through an existing reconciliation deadline.
# Unknown/changed metadata can NEVER establish source equality or liveness.
_CLOSED_WAKE_SQL_TABLES = tuple(sorted(_CLOSED_PROSPECTIVE_TAILS | {
    "financial_instrument_catalog", "paper_positions", "paper_future_positions",
    "paper_family_lifecycle", "ppi_intraday_contract_state",
    "paper_spot_exit_facts", "paper_fi_capacity_capture",
}))
_CLOSED_WAKE_DEADLINE_SECONDS = .25
_CLOSED_WAKE_MAX_PATHS = 128
_CLOSED_WAKE_MAX_DEFERRED_EPOCHS = 21  # existing deferred learning MAX_EPOCHS
_CLOSED_IDLE_RECONCILE_SECONDS = 60  # existing verified idle heartbeat cadence


def _closed_batch_frontier(worker, as_of):
    """Cheap, bounded wake hint, not a cut or a content equality proof.

    Known append-only tails/new file revisions wake at the next poll. Mutable
    same-row edits and in-place file changes that evade metadata MUST be
    reconciled by the existing full proof within its bounded deadline. No
    PAPER writes, no provider request, no source clock published.
    """
    at = stamp(as_of)
    context = session_context(at)
    if not (_settled_closed(at, context) and downstream_learning_closed(at)):
        return None
    deadline = time.monotonic() + _CLOSED_WAKE_DEADLINE_SECONDS
    tokens = []
    def add(value):
        if time.monotonic() > deadline or len(tokens) >= _CLOSED_WAKE_MAX_PATHS:
            raise ValueError("SHADOW_CLOSED_WAKE_BUDGET")
        tokens.append(value)

    def path_revision(path, *, directory=False):
        path = Path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            add((str(path), "ABSENT"))
            return False
        valid = stat.S_ISDIR(info.st_mode) if directory else (
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        if not valid:
            raise ValueError("SHADOW_CLOSED_WAKE_PATH_UNKNOWN")
        add((str(path), info.st_dev, info.st_ino, info.st_size,
             info.st_mtime_ns, info.st_ctime_ns))
        return True

    def sqlite_revision(path):
        path_revision(path)
        path_revision(str(path) + "-wal")
        path_revision(str(path) + "-journal")

    try:
        path = worker.database
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.005)) as c:
            c.execute("PRAGMA query_only=ON")
            c.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
            c.set_progress_handler(lambda: int(time.monotonic() > deadline), 200)
            c.execute("BEGIN")
            safety = c.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if safety is None or tuple(safety) != ("PRODUCTION_PAPER", 0):
                return None
            add((before.st_dev, before.st_ino, context["session"],
                 c.execute("PRAGMA schema_version").fetchone()[0],
                 preopen_revision.window(context, at)))
            tables = {row[0] for row in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' LIMIT 1001")}
            if len(tables) > 1000:
                return None
            if "paper_workspace" in tables:
                identity = c.execute("SELECT id,dataset_id,namespace,origin,imported_legacy,created_at "
                    "FROM paper_workspace LIMIT 2").fetchall()
                if len(identity) != 1:
                    return None
                add(("paper_workspace", identity[0]))
            for name in _CLOSED_WAKE_SQL_TABLES:
                # Each literal table is reviewed. MAX(rowid) is a tail/index
                # probe, never a row payload scan or financial watermark.
                add((name, c.execute(f'SELECT COALESCE(MAX(rowid),0) FROM "{name}"').fetchone()[0]
                     if name in tables else "ABSENT"))
            # PAPER valuations append even outside the wheel. Admit economic
            # changes, not the redundant measurement IDs/timestamps.
            if "paper_equity_by_currency" in tables:
                add(("equity", _closed_equity_input(c, at, 16)))
            if "paper_daily_risk" in tables:
                add(("risk", _closed_daily_risk_input(c, at)))
            c.rollback()
        after = path.lstat()
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            return None
        sources = list(worker.source_inputs) + list(_capacity_protected_inputs(worker))
        from rc6_paper_selection_contract import root
        base = root(worker.database)
        stem = "preopen-" + context["session"]
        sources += [base/(stem + ".json.gz")]
        sources += [base/f"{stem}-t{minutes}.json.gz" for minutes in preopen_revision.MILESTONES]
        for source in sorted(set(sources), key=str):
            path_revision(source)
        own = Path(worker.root)
        # Private cursor owners. Keep the writer-lock and mutable SHM
        # bookkeeping out of the hint: only possible durable work changes.
        for name in ("CURRENT.json", "status.json", "investment-tenure.json.gz"):
            path_revision(own/name)
        sqlite_revision(own/"family-execution.sqlite3")
        tenure_root = own/"legacy-tenure-open-inputs"
        if path_revision(tenure_root, directory=True):
            sqlite_revision(tenure_root/"cuts.sqlite")
            path_revision(tenure_root/"capture-gap.json")
        for folder in ("cold-audit", "computed-custody"):
            private = own/folder
            if path_revision(private, directory=True) and folder == "cold-audit":
                path_revision(private/"queue.json")
        deferred = own.parent/"dynamic-shadow-deferred"
        if path_revision(deferred, directory=True):
            with os.scandir(deferred) as entries:
                for i, item in enumerate(entries):
                    if i >= _CLOSED_WAKE_MAX_DEFERRED_EPOCHS:
                        return None
                    epoch = Path(item.path)
                    if not item.is_dir(follow_symlinks=False):
                        return None
                    path_revision(epoch, directory=True)
                    sqlite_revision(epoch/"shadow-cuts.sqlite")
        path_revision(own.parent/"dynamic-shadow-deferred-archive", directory=True)
        if time.monotonic() > deadline:
            return None
        return digest(sorted(tokens, key=repr))
    except (OSError, ValueError, sqlite3.Error, TypeError, KeyError, AttributeError, OverflowError):
        return None


class _ClosedBatchAdmission:
    """In-memory admission lease; restart and native session entry reset it."""
    def __init__(self):
        self.clear()

    def clear(self):
        self.marker = self.until = self.kind = None

    def can_wait(self, frontier, now):
        return (self.marker is not None and frontier == self.marker
                and self.until is not None and now < self.until)

    def arm(self, before, after, *, until, now, kind):
        # Not rolling renewal: only an actual reconciled iteration can arm.
        self.clear()
        if before is not None and before == after and until > now:
            self.marker, self.until, self.kind = before, until, kind


def _closed_cycle_overdue(elapsed, cpu_seconds):
    # A full cycle can occupy almost an entire core even without missing its
    # start-to-start cadence. Share at least half of the existing cadence's
    # CPU budget with other processes during sustained CLOSED work.
    return (elapsed >= POLL_SECONDS
            or (cpu_seconds is not None and cpu_seconds >= POLL_SECONDS / 2))


def _closed_recovery_delay(elapsed, requested, cpu_seconds=None):
    if not _closed_cycle_overdue(elapsed, cpu_seconds):
        return requested
    # Equal elapsed recovery (or more for measured multi-core CPU) targets
    # <= half a core across compute + recovery, but never blocks learning
    # longer than the existing bounded uncertain-retry interval.
    share = max(elapsed, 2 * cpu_seconds - elapsed) if cpu_seconds is not None else elapsed
    return max(requested, min(share, CLOSED_UNCERTAIN_RETRY_SECONDS))


def _cycle_cpu_now():
    try:
        return time.process_time()
    except (OSError, ValueError, AttributeError):
        return None


def _wait_closed_recovery(stop, seconds, clock_fn):
    # Check all native-family clocks between waits, not just BYMA spot. The
    # durable cursor remains available; OPEN/PREOPEN capture is never delayed
    # by the entire CLOSED recovery budget, and shutdown stays interruptible.
    while seconds > 0 and not stop.is_set():
        try:
            if postclose_session(clock_fn()) is None:
                break
        except (OSError, ValueError, TypeError, AttributeError):
            # Let the existing fail-closed worker handle a broken clock on
            # its next pass. No extra CLOSED work was admitted here.
            stop.wait(min(POLL_SECONDS, seconds))
            break
        step = min(POLL_SECONDS, seconds)
        stop.wait(step)
        seconds -= step


class _ClosedCycleProfile:
    """Bounded process-owned diagnostics, independent of committed cuts.

    Stage timings include COLD and prework *outside* generation_timing. This
    receipt is not a market observation, ledger statement or readiness proof.
    No source payload, exception text, symbol or path is stored.
    """
    def __init__(self):
        self.enabled = False
        self.rows = {}
        self.admission = None

    @staticmethod
    def sample():
        try:
            use = resource.getrusage(resource.RUSAGE_SELF)
            return (time.monotonic(), time.process_time(), use.ru_inblock,
                    use.ru_oublock, use.ru_majflt, use.ru_maxrss)
        except (OSError, ValueError, AttributeError):
            return None

    @contextmanager
    def stage(self, name):
        before = self.sample() if self.enabled else None
        try:
            yield
        finally:
            if before is not None:
                after = self.sample()
                if after is not None:
                    row = self.rows.setdefault(name, {"calls": 0, "wall_seconds": 0.0,
                        "cpu_seconds": 0.0, "block_inputs": 0, "block_outputs": 0,
                        "major_faults": 0, "process_peak_rss_kib": 0})
                    row["calls"] += 1
                    for index, key in enumerate(("wall_seconds", "cpu_seconds",
                            "block_inputs", "block_outputs", "major_faults")):
                        row[key] += max(0, after[index] - before[index])
                    row["process_peak_rss_kib"] = max(row["process_peak_rss_kib"], after[5])

    def call(self, name, operation, *args, **kwargs):
        with self.stage(name):
            return operation(*args, **kwargs)

    def publish(self, worker, elapsed, delay, recovery, cpu_seconds=None):
        if not self.enabled or not self.rows:
            return
        try:
            payload = {"schema": "rc6.shadow-closed-work.v1",
                "measured_at": datetime.now(timezone.utc).isoformat(),
                "source_sha": os.getenv("POROTA_BUILD_SHA"),
                "source_tree": os.getenv("POROTA_CANDIDATE_TREE_SHA"),
                "worker_pid": os.getpid(),
                "cycle_wall_seconds": round(elapsed, 6),
                "cycle_cpu_seconds": round(cpu_seconds, 6) if cpu_seconds is not None else None,
                "next_wait_seconds": round(delay, 6),
                "overdue_recovery": recovery,
                "stages": self.rows,
                "diagnostic_only": True,
                "source_freshness_renewed": False}
            if self.admission is not None:
                payload["batch_admission"] = self.admission
            with worker.files as files:
                files.write("closed-work.json", payload, payload_limit=16384)
        except Exception as exc:
            # Optional diagnostic failure cannot invalidate or stop learning.
            LOG.warning("SHADOW_CLOSED_WORK_PROFILE_UNAVAILABLE:%s", type(exc).__name__)


def run_worker(database, stop, *, clock_fn=None, downstream_paper=False, phase_scope=None):
    """Existing resident loop, or a future exclusive single-lane process.

    Production still uses the resident owner. A phase-scoped caller must own
    exclusivity itself; no new scheduling authority or host receipt is granted.
    Return from this function permits its process entrypoint to exit, never
    attests a PID stopped or a daily batch completed.
    """
    if phase_scope is not None and (type(phase_scope) is not PhaseRunScope or downstream_paper is not True):
        raise ValueError("SHADOW_PHASE_RUN_SCOPE_INVALID")
    clock_fn = clock_fn or (lambda: datetime.now(timezone.utc).isoformat())
    try:
        os.nice(10)
    except OSError:
        pass
    worker = None
    capture_lane = False
    idle_baseline = idle_deep = idle_pointer = None
    idle_heartbeat = 0.0
    deep_checked = 0.0
    paper_publication = _PaperPublicationCursor()
    last_legacy_continuation = None
    other_native_session_wait = False
    last_idle_release = None
    idle_release_pending = False
    downstream_iol = False

    def release_after_work(*, force=False):
        nonlocal last_idle_release, idle_release_pending
        if not force and (not downstream_iol or not idle_release_pending or stop.is_set()):
            return
        now = time.monotonic()
        if not force and last_idle_release is not None and now-last_idle_release < _IDLE_HEAP_TRIM_INTERVAL_SECONDS:
            return
        last_idle_release = now
        idle_release_pending = False
        _release_idle_heap_logged()

    cycle_started = None
    cycle_cpu_started = None
    cycle_profile = None

    def wait_idle(seconds, *, recovery_allowed=True):
        # Only downstream analytics, with every native market CLOSED and a
        # measured cycle overdue, may recover resource headroom. Do not
        # alter the phase-crossing 1s wait, source proof/backlog handling,
        # legacy workers, PAPER, or the one-second OPEN capture.
        elapsed = max(0.0, time.monotonic() - cycle_started) if cycle_started is not None else 0.0
        cpu_seconds = None
        recovery = False
        if cycle_profile is not None and cycle_profile.enabled:
            cpu_now = _cycle_cpu_now()
            if cpu_now is not None and cycle_cpu_started is not None:
                cpu_seconds = max(0.0, cpu_now - cycle_cpu_started)
        if (cycle_profile is not None and cycle_profile.enabled and recovery_allowed
                and _closed_cycle_overdue(elapsed, cpu_seconds)):
            try:
                current = clock_fn()
                if (postclose_session(current) is not None
                        and _settled_closed(stamp(current), session_context(current))):
                    seconds = _closed_recovery_delay(elapsed, seconds, cpu_seconds)
                    recovery = True
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                LOG.warning("SHADOW_CLOSED_RECOVERY_CLOCK_UNAVAILABLE:%s", type(exc).__name__)
        if seconds > 0:
            if cycle_profile is not None:
                cycle_profile.call("idle_allocator", release_after_work)
            else:
                release_after_work()
        if cycle_profile is not None and (recovery or "hot_cut" in cycle_profile.rows
                or cycle_profile.admission is not None):
            cycle_profile.publish(worker, elapsed, seconds, recovery, cpu_seconds)
        if recovery:
            _wait_closed_recovery(stop, seconds, clock_fn)
        else:
            stop.wait(seconds)
    # Legacy non-isolated workloads keep their startup cadence. The
    # downstream IOL worker is not the PAPER selector; rootless Deploy V2
    # does not require manufacturing twelve CLOSED analytics cuts.
    bootstrap_cuts_remaining = 12
    closed_uncertainty = None
    # In-memory only: a stalled consumer still owns its original cursor and
    # immutable report. Restart always attempts real work again.
    stalled_witness = stalled_until = None
    batch_admission = _ClosedBatchAdmission()
    daily = None
    daily_session = None
    park_key = None
    park_at = None

    def release_parked_runtime():
        nonlocal worker, paper_publication, last_legacy_continuation
        nonlocal idle_baseline, idle_deep, idle_pointer, closed_uncertainty
        nonlocal stalled_witness, stalled_until, downstream_iol
        if worker is None:
            return
        # Drop owned analytical state, not the durable source/journal/checkpoint.
        # The allocator must run after that object is no longer referenced.
        worker = None
        paper_publication = _PaperPublicationCursor()
        last_legacy_continuation = None
        idle_baseline = idle_deep = idle_pointer = None
        closed_uncertainty = None
        stalled_witness = stalled_until = None
        batch_admission.clear()
        release_after_work(force=True)
        downstream_iol = False

    while not stop.is_set():
        cycle_started = time.monotonic()
        cycle_cpu_started = _cycle_cpu_now()
        cycle_profile = _ClosedCycleProfile()
        tick_failed = False
        live_selection = False
        finished_unowned_batch = False
        try:
            as_of = clock_fn()
            if phase_scope is not None and not phase_run_scope_permits(phase_scope, as_of):
                return PhaseRunExit.OUTSIDE_SCOPE
            if downstream_paper:
                # Calendar first: never instantiate SHADOW, read native SQL,
                # replay debt or drain COLD on a non-session or before close.
                from rc6_workspace_identity_contract import artifact_root_for_path
                if daily is None:
                    daily = DailyWork(artifact_root_for_path(database) / "dynamic-shadow")
                reason = workload_reason(as_of)
                daily_session = daily.admit(as_of)
                if daily_session is None and reason in {"POSTCLOSE_ELIGIBLE", "POSTCLOSE_WINDOW_MISSED"}:
                    daily.owned = None
                wants_capture = reason == "OPEN_CAPTURE_ONLY"
                parked = daily_session is None and not wants_capture
                # A scoped process never publishes a resident-PID heartbeat
                # which would become stale the instant its entrypoint exits.
                if parked and phase_scope is not None:
                    return PhaseRunExit.DAILY_NOT_ADMITTED
                if parked or wants_capture != capture_lane:
                    # Drop either previous owner before crossing lanes. Use
                    # the same release-before-wait path as terminal batches.
                    release_parked_runtime()
                capture_lane = wants_capture
                if parked:
                    key = (reason, stamp(as_of).astimezone(TZ).date())
                    now_mono = time.monotonic()
                    if park_key != key or park_at is None or now_mono-park_at >= 60:
                        daily.park(as_of)
                        park_key, park_at = key, now_mono
                    stop.wait(POLL_SECONDS)
                    continue
                park_key = park_at = None
            if worker is None:
                from rc6_workspace_identity_contract import artifact_root_for_path
                history = Path(os.getenv("HIST_DB_PATH", str(Path(os.getenv("DATA_DIR", "data")) / "market_history.db")))
                if capture_lane:
                    worker = OpenCapture(database,
                        evidence_root=artifact_root_for_path(database) / "dynamic-shadow",
                        history_database=history if history.exists() else None)
                else:
                    worker = ShadowRuntime(database,
                        evidence_root=artifact_root_for_path(database) / "dynamic-shadow",
                        history_database=history if history.exists() else None, spool_audit=True, defer_audit=True,
                        shutdown_requested=lambda: stop.is_set() or (
                            downstream_paper and daily_session is not None
                            and postclose_session(clock_fn()) != daily_session),
                        downstream_paper=downstream_paper,
                        custody_should_abort=lambda: stop.is_set() or (
                            downstream_paper and (daily_session is None or
                                postclose_session(clock_fn()) != daily_session)))
                if downstream_paper and getattr(worker, "market_provider", None) == "IOL_REST":
                    bootstrap_cuts_remaining = 1
                    idle_release_pending = True
            as_of = clock_fn()
            if phase_scope is not None and not phase_run_scope_permits(phase_scope, as_of):
                return PhaseRunExit.OUTSIDE_SCOPE
            iol_owner = getattr(worker, "market_provider", None) == "IOL_REST"
            downstream_iol = downstream_paper and iol_owner
            try:
                phase = session_context(as_of)["phase"] if iol_owner else None
            except ValueError as error:
                if (str(error) != "AUDITED_CALENDAR_UNAVAILABLE" or not downstream_iol
                        or daily_session is None or completed_session_today(as_of) != daily_session
                        or postclose_session(as_of) != daily_session):
                    raise
                # Terminal audited close: drain only the already captured
                # journal under its original seal/replay guards. No next-day
                # plan, hot cut, fresh generation or daily COMPLETE is valid.
                from .live_learning import _deferred_root_exists, progress_deferred_close, publish_deferred_status
                if _deferred_root_exists(worker):
                    idle_release_pending = True
                    deferred = progress_deferred_close(worker, clock=clock_fn, stop=stop)
                    observed = stamp(clock_fn())
                    if postclose_session(observed) != daily_session:
                        wait_idle(1, recovery_allowed=False)
                        continue
                    if deferred.get("status") != "DEFERRED_NOT_ACTIVE":
                        publish_deferred_status(worker, deferred, clock=lambda:observed, phase="CLOSED")
                    if deferred.get("active") is True:
                        wait_idle(POLL_SECONDS, recovery_allowed=False)
                        continue
                # The conventional negative path leaves the daily admission
                # unresolved; a bridge receipt never proves the full batch.
                raise
            live_selection = phase in {"PREOPEN", "OPEN"}

            def crossed_into_live():
                if not downstream_iol:
                    return False
                current = clock_fn()
                phase = byma_paper_spot_phase(stamp(current))
                if daily_session is not None and postclose_session(current) == daily_session:
                    return False
                LOG.info("SHADOW_NEW_CLOSED_WORK_DEFERRED phase=%s provider_requests=0 real_orders_sent=0", phase)
                return True
            if downstream_paper and capture_lane and session_context(as_of)["phase"] != "OPEN":
                # The second clock may cross the boundary during construction.
                # Neither a non-OPEN capture nor an analytic tick is admitted.
                wait_idle(1, recovery_allowed=False)
                continue
            if live_selection and downstream_paper:
                if not capture_lane:
                    # A batch admission cannot become an OPEN capture owner.
                    wait_idle(1, recovery_allowed=False)
                    continue
                batch_admission.clear()
                closed_uncertainty = None
                stalled_witness = stalled_until = None
                # PAPER owns scheduling and the preopen. SHADOW only captures
                # committed causal inputs and legacy factual observations.
                if session_context(as_of)["phase"] == "OPEN":
                    if paper_publication.capture(worker, database, as_of, clock_fn, stop):
                        idle_release_pending = True
                    # The regular committed-input capture has priority. This
                    # existing compatibility capture also works when no new
                    # PAPER publication exists; no model runs during OPEN.
                    now = time.monotonic()
                    if last_legacy_continuation is None or now-last_legacy_continuation >= POLL_SECONDS:
                        last_legacy_continuation = now
                        idle_release_pending = True
                        try:
                            worker._continue_legacy_cases(clock_fn())
                        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                            LOG.warning("SHADOW_LEGACY_CASE_CAPTURE_UNAVAILABLE")
                wait_idle(1, recovery_allowed=False)
                continue
            if live_selection:
                tick_started = time.monotonic()
                report = worker.tick(as_of, live_selection=True)
                LOG.info("DYNAMIC_SHADOW_LIVE_SELECTION status=%s phase=%s real_orders_sent=0",
                         report["status"], report["phase"])
                from .live_learning import advance, BINDINGS
                selector = {k: report.get(k) for k in (*BINDINGS, "as_of", "phase", "status")}
                del report
                advance(worker, selector, clock=clock_fn, started=tick_started, stop=stop)
                wait_idle(max(0, POLL_SECONDS - (time.monotonic() - tick_started)))
                continue
            if downstream_iol and (daily_session is None or postclose_session(as_of) != daily_session):
                batch_admission.clear()
                # Other native families are still OPEN/PREOPEN. Never start a
                # full cut, replay, COLD audit or idle proof from a spot close.
                stalled_witness = stalled_until = None
                if not other_native_session_wait:
                    LOG.info("SHADOW_LEARNING_DEFERRED_OTHER_NATIVE_SESSION provider_requests=0")
                    other_native_session_wait = True
                wait_idle(POLL_SECONDS)
                continue
            other_native_session_wait = False
            cycle_profile.enabled = downstream_iol and session_context(as_of)["phase"] == "CLOSED"
            frontier = (cycle_profile.call("batch_frontier", _closed_batch_frontier,
                                           worker, as_of) if cycle_profile.enabled else None)
            # Every native clock was checked before reading the cheap hint.
            # Do not use it to refresh idle.json or status.json; only a real
            # full proof/negative retry may publish those. Any changed or
            # unknown hint, phase transition or due reconciliation wins.
            if cycle_profile.enabled and crossed_into_live():
                batch_admission.clear()
                wait_idle(1, recovery_allowed=False)
                continue
            if batch_admission.can_wait(frontier, time.monotonic()):
                cycle_profile.admission = {"decision": "WAIT_EXISTING_PROOF_RECONCILIATION",
                    "prior_proof_kind": batch_admission.kind, "source_equality_proven": False,
                    "next_full_check_in_seconds": max(0.0, batch_admission.until-time.monotonic())}
                wait_idle(min(POLL_SECONDS, max(0.0, batch_admission.until-time.monotonic())),
                          recovery_allowed=False)
                continue
            batch_admission.clear()
            auxiliary_terminal = frontier is not None
            known_auxiliary_pending = False

            def arm_batch(kind, until):
                if not auxiliary_terminal:
                    return False
                if crossed_into_live():
                    return True
                after_frontier = cycle_profile.call("batch_frontier_after", _closed_batch_frontier,
                                                    worker, clock_fn())
                if crossed_into_live():
                    return True
                now = time.monotonic()
                batch_admission.arm(frontier, after_frontier, until=until, now=now, kind=kind)
                if batch_admission.marker is not None:
                    cycle_profile.admission = {"decision": "ARMED_AFTER_RECONCILIATION",
                        "prior_proof_kind": kind, "source_equality_proven": False,
                        "next_full_check_in_seconds": max(0.0, until-now)}
                return False

            legacy_pending = False
            if downstream_paper and session_context(as_of)["phase"] == "CLOSED":
                if downstream_iol and Path(database).is_file():
                    from .spot_exit_replay import run_closed
                    idle_release_pending = True
                    try:
                        replay = cycle_profile.call("spot_exit_replay", run_closed, database, as_of, clock=clock_fn)
                        auxiliary_terminal &= (isinstance(replay, dict) and replay.get("state") == "DRAINED"
                            and type(replay.get("cursor")) is int and replay["cursor"] >= 0
                            and type(replay.get("highest")) is int and replay["highest"] == replay["cursor"]
                            and isinstance(replay.get("debt_capacity"), dict)
                            and replay["debt_capacity"].get("state") == "DRAINED"
                            and type(replay["debt_capacity"].get("cursor")) is int
                            and replay["debt_capacity"]["cursor"] >= 0)
                        known_auxiliary_pending |= isinstance(replay, dict) and replay.get("state") == "BACKLOG"
                        del replay
                    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                        auxiliary_terminal = False
                        LOG.warning("SPOT_EXIT_REPLAY_UNVERIFIED:%s", type(exc).__name__)
                    if crossed_into_live():
                        wait_idle(1, recovery_allowed=False)
                        continue
                    from . import family_execution, legacy_family, tenure
                    from rc6_paper_selection_contract import ledger_source_identity
                    if any(worker.files.path(name).is_file() for name in (family_execution.JOURNAL, tenure.FILE)):
                        try:
                            dataset = ledger_source_identity(database)
                            with worker.files as files:
                                family = cycle_profile.call("legacy_family", legacy_family.drain,
                                    files, as_of, dataset=dataset, clock=clock_fn)
                                legacy_pending = bool(family["active"])
                                auxiliary_terminal &= (family.get("status") in ("DRAINED", "PARTIAL_GAP")
                                    and type(family.get("backlog")) is int and family["backlog"] == 0
                                    and family.get("active") is False)
                                if legacy_pending or family.get("gaps"):
                                    LOG.info("SHADOW_LEGACY_FAMILY_REPLAY status=%s backlog=%s gaps=%s provider_requests=0",
                                             family["status"], family.get("backlog"), family.get("gaps"))
                                if not crossed_into_live():
                                    report = cycle_profile.call("legacy_tenure", tenure.replay_due,
                                        files, as_of, dataset, clock=clock_fn, stop=stop)
                                    legacy_pending |= bool(report.get("pending"))
                                    auxiliary_terminal &= (report.get("status") in (
                                        "NO_INPUT", "REPLAYED", "NO_VERIFICADO_REPLAY_GAPS")
                                        and type(report.get("pending")) is int and report["pending"] == 0)
                                    if report.get("replayed") or report.get("pending") or report.get("status") in ("PARTIAL_GAP", "NO_VERIFICADO"):
                                        LOG.info("SHADOW_LEGACY_TENURE_REPLAY status=%s pending=%s provider_requests=0",
                                                 report.get("status"), report.get("pending"))
                        except (OSError, EOFError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                            # Do not mutate a family/tenure baseline on an
                            # unverified replay cut. PAPER never waits here.
                            legacy_pending = True
                            auxiliary_terminal = False
                            LOG.warning("SHADOW_LEGACY_REPLAY_UNVERIFIED:%s", type(exc).__name__)
                        finally:
                            # Only the pending boolean survives the durable replay.
                            family = report = None
                    if crossed_into_live():
                        wait_idle(1, recovery_allowed=False)
                        continue
                elif downstream_iol:
                    auxiliary_terminal = False
                from .live_learning import _deferred_root_exists,progress_deferred_close,publish_deferred_status
                if _deferred_root_exists(worker):
                    idle_release_pending = True
                    deferred_close=cycle_profile.call("deferred_learning", progress_deferred_close,
                        worker,clock=clock_fn,stop=stop)
                    try:
                        deferred_crossed = crossed_into_live()
                        if not deferred_crossed:
                            # Preserve the successful bridge receipt until a new
                            # downstream cut. Do not refresh an old effective clock.
                            if deferred_close.get("status")!="DEFERRED_NOT_ACTIVE":
                                publish_deferred_status(worker,deferred_close,clock=clock_fn,phase="CLOSED")
                            deferred_active = bool(deferred_close.get("active"))
                            auxiliary_terminal &= (deferred_close.get("active") is False
                                and deferred_close.get("status") == "DEFERRED_NOT_ACTIVE")
                            if deferred_active:
                                stalled_witness = stalled_until = None
                                LOG.info("DYNAMIC_SHADOW_RUNTIME status=%s phase=CLOSED real_orders_sent=0 provider_requests=0",
                                         deferred_close["status"])
                    finally:
                        del deferred_close
                    if deferred_crossed:
                        # A committed replay remains in its journal. Do not
                        # redatetime its completion as a current CLOSED cut.
                        wait_idle(1, recovery_allowed=False)
                        continue
                    if deferred_active:
                        # Active replay owns the lab cursor. Do not run an
                        # independent CLOSED lab from the stale incumbent state.
                        # Other PAPER services remain independent.
                        wait_idle(POLL_SECONDS)
                        continue
            if legacy_pending:
                # The original observations must be consumed before a newer
                # full SHADOW cut mutates the incumbent learning baseline.
                # Independent PAPER and the deferred journal above never wait.
                stalled_witness = stalled_until = None
                wait_idle(POLL_SECONDS)
                continue
            # Replay the original durable input before observing a new source.
            if getattr(worker, 'defer_audit', False):
                idle_release_pending = True
                with worker.files as files:
                    if getattr(worker, "market_provider", None) == "IOL_REST":
                        cycle_profile.call("cold_park", cold_audit.park_expired,
                            files, os.getenv("POROTA_BUILD_SHA"))
                    prior_audit = cycle_profile.call("cold_drain_before", cold_audit.drain, files)
                    auxiliary_terminal &= (prior_audit is None or
                        (isinstance(prior_audit, dict) and prior_audit.get("state") == "COMPLETE"))
                    known_auxiliary_pending |= (isinstance(prior_audit, dict) and prior_audit.get("state") == "PENDING")
                    del prior_audit
            as_of = clock_fn()
            if downstream_iol and (daily_session is None or postclose_session(as_of) != daily_session):
                # The previous sealed audit was drained, not discarded. Its
                # completion cannot authorize a new full PREOPEN/OPEN cut.
                LOG.info("SHADOW_NEW_CLOSED_WORK_DEFERRED phase=%s provider_requests=0 real_orders_sent=0",
                         session_context(as_of)["phase"])
                wait_idle(1, recovery_allowed=False)
                continue
            idle_release_pending = True
            probe = (cycle_profile.call("source_probe", _closed_probe, worker, as_of, prefer_deep=(
                idle_baseline is not None and idle_baseline[0] == "deep")) if
                     hasattr(worker, "source_inputs") and bootstrap_cuts_remaining <= 1 else None)
            if (bootstrap_cuts_remaining == 0 and probe is not None
                    and probe == idle_baseline and idle_pointer and idle_deep):
                deep_ok = True
                if probe[0] == "deep":
                    # This poll already reconciled the full bounded catalog.
                    deep_ok = probe[1] == idle_deep
                    if deep_ok:
                        deep_checked = time.monotonic()
                elif time.monotonic() - deep_checked >= 300:
                    deep_ok = cycle_profile.call("source_deep", closed_input_signature,
                        worker, as_of, deep_catalog=True) == idle_deep
                    if deep_ok:
                        deep_checked = time.monotonic()
                due = time.monotonic() - idle_heartbeat >= 60
                if crossed_into_live():
                    wait_idle(1, recovery_allowed=False)
                    continue
                if deep_ok:
                    try:
                        idle_published = publish_closed_idle(worker, as_of, idle_pointer, heartbeat_due=due)
                    except (OSError, ValueError, TypeError):
                        if not downstream_iol:
                            raise
                        idle_published = False
                    if idle_published:
                        if due:
                            idle_heartbeat = time.monotonic()
                            LOG.info("DYNAMIC_SHADOW_RUNTIME status=SHADOW_IDLE_MARKET_CLOSED phase=CLOSED "
                                     "real_orders_sent=0 provider_requests=0")
                        if arm_batch("EXACT_IDLE", min(time.monotonic() + _CLOSED_IDLE_RECONCILE_SECONDS,
                                idle_heartbeat + _CLOSED_IDLE_RECONCILE_SECONDS)):
                            wait_idle(1, recovery_allowed=False)
                            continue
                        wait_idle(POLL_SECONDS)
                        continue
                    # An unavailable successor PAPER freeze or bad current
                    # status/pointer cannot create a positive idle. The
                    # exact unchanged source & complete learning/audit proof
                    # already rejects indiscriminate new full ticks.
                    if downstream_iol:
                        closed_uncertainty = (probe, idle_deep), time.monotonic() + CLOSED_UNCERTAIN_RETRY_SECONDS
                        idle_baseline = idle_deep = idle_pointer = None
            # Preserve minimum start-to-start cadence for ordinary cuts.
            # An overdue settled downstream CLOSED cycle gets a bounded
            # recovery interval in wait_idle; committed evidence is never
            # refreshed merely to hide that delay. COLD is still drained
            # before each new source read.
            before_deep = None
            if probe is not None:
                before_deep = (probe[1] if probe[0] == "deep" else
                               cycle_profile.call("source_deep", closed_input_signature,
                                   worker, as_of, deep_catalog=True))
            if crossed_into_live():
                wait_idle(1, recovery_allowed=False)
                continue
            # PREOPEN/OPEN and the unsettled post-close interval never take
            # this retry path. A new proof always overrides it; known native
            # backlog must continue at the existing cadence.
            settled_downstream = downstream_iol and _settled_closed(stamp(as_of), session_context(as_of))
            progress = (getattr(worker, "last_closed_learning_progress", None) or {}).get("state")
            proof = (probe, before_deep)
            if (settled_downstream and stalled_witness is not None and stalled_until is not None
                    and proof == stalled_witness[0] and time.monotonic() < stalled_until):
                # Same full independent source proof after two real matching
                # committed stalled cuts; any changed proof immediately wins.
                if crossed_into_live():
                    wait_idle(1, recovery_allowed=False)
                    continue
                if not publish_closed_uncertainty(worker, as_of, reason="SHADOW_CLOSED_BACKLOG_STALLED"):
                    LOG.warning("SHADOW_CLOSED_BACKLOG_STALLED_STATUS_UNVERIFIED")
                elif arm_batch("EXISTING_STALLED_RETRY", stalled_until):
                    wait_idle(1, recovery_allowed=False)
                    continue
                wait_idle(POLL_SECONDS)
                continue
            stalled_until = None
            if stalled_witness is not None and proof != stalled_witness[0]:
                stalled_witness = None
            if (settled_downstream and closed_uncertainty is not None
                    and progress != "BACKLOG"
                    and (proof == closed_uncertainty[0] or probe is None)
                    and time.monotonic() < closed_uncertainty[1]):
                # Recheck the phase immediately before publishing a negative
                # CLOSED-only status. No positive idle or source watermark.
                if crossed_into_live():
                    wait_idle(1, recovery_allowed=False)
                    continue
                if not publish_closed_uncertainty(worker, as_of):
                    LOG.warning("SHADOW_CLOSED_INPUT_PROOF_RETRY_STATUS_UNVERIFIED")
                elif arm_batch("EXISTING_UNVERIFIED_RETRY", closed_uncertainty[1]):
                    wait_idle(1, recovery_allowed=False)
                    continue
                idle_baseline = idle_deep = idle_pointer = None
                wait_idle(POLL_SECONDS)
                continue
            closed_uncertainty = None
            if crossed_into_live():
                wait_idle(1, recovery_allowed=False)
                continue
            tick_started = time.monotonic()
            report = cycle_profile.call("hot_cut", worker.tick, as_of)
            bootstrap_cuts_remaining = max(0, bootstrap_cuts_remaining - 1)
            try:
                LOG.info("DYNAMIC_SHADOW_RUNTIME status=%s phase=%s real_orders_sent=0 provider_requests=0",
                         report["status"], report["phase"])
            finally:
                # The full audit already lives in private committed bytes.
                # Do not retain it while the next tick allocates another one.
                del report
                if getattr(worker, 'defer_audit', False) and not crossed_into_live():
                    with worker.files as files:
                        completed_audit = cycle_profile.call("cold_drain_after", cold_audit.drain, files)
                        cycle_profile.call("cold_prune", cold_audit.prune_completed, files)
                    after = after_deep = None
                    if probe is not None and before_deep is not None:
                        # Do not switch proof modes across the HOT/COLD cut.
                        # If either proof now fails, another full tick is
                        # necessary; unrelated shallow/deep digests must
                        # never satisfy the equality guard.
                        after_at = clock_fn()
                        after_digest = cycle_profile.call("source_after", closed_input_signature,
                            worker, after_at, deep_catalog=probe[0] == "deep")
                        if after_digest is not None:
                            after = probe[0], after_digest
                        if after == probe:
                            after_deep = (after_digest if probe[0] == "deep" else
                                cycle_profile.call("source_deep", closed_input_signature,
                                    worker, after_at, deep_catalog=True))
                    learning_drained = (not downstream_paper or
                        (getattr(worker, "last_closed_learning_progress", None) or {}).get("state") == "DRAINED")
                    reference = getattr(worker, "last_closed_audit_reference", None)
                    audit_complete = (not downstream_paper or
                        (isinstance(reference, dict) and reference.get("state") == "PENDING"
                         and isinstance(completed_audit, dict) and completed_audit.get("state") == "COMPLETE"
                         and all(reference.get(k) is not None and reference[k] == completed_audit.get(k)
                                 for k in ("snapshot_id","manifest_sha256","source_as_of","configuration_fingerprint","epoch"))))
                    progress_witness = getattr(worker, "last_closed_learning_progress", None) or {}
                    if (daily_session is not None and auxiliary_terminal and learning_drained
                            and audit_complete and not crossed_into_live()):
                        # Complete the admitted logical daily batch. A late
                        # revision is retained for the next actual close; no
                        # idle-signature change may start a second batch.
                        daily.complete(daily_session, clock_fn(), progress_witness, completed_audit)
                        finished_unowned_batch = True
                    elif daily_session is not None and not crossed_into_live():
                        if audit_complete and progress_witness.get("state") == "BACKLOG":
                            # Restart only from a committed PENDING witness.
                            # A failed proof keeps this process's admitted
                            # batch, but cannot transfer ownership on restart.
                            daily.pending(daily_session, clock_fn(), progress_witness, completed_audit)
                        elif not known_auxiliary_pending and progress_witness.get("state") != "BACKLOG":
                            # No verified outstanding cursor: do not blindly
                            # start another full cut after an uncertain attempt.
                            daily.owned = None
                            finished_unowned_batch = True
                    token = progress_witness.get("cursor_progress_sha256")
                    if (settled_downstream and audit_complete and probe is not None and after == probe
                            and before_deep is not None and after_deep == before_deep
                            and progress_witness.get("state") == "BACKLOG"
                            and progress_witness.get("no_active_clock_work") is True
                            and type(token) is str and len(token) == 64):
                        candidate = (proof, token)
                        if stalled_witness == candidate:
                            stalled_until = time.monotonic() + CLOSED_UNCERTAIN_RETRY_SECONDS
                        stalled_witness = candidate
                    else:
                        stalled_witness = stalled_until = None
                    if (learning_drained and audit_complete and probe is not None and after == probe
                            and before_deep is not None and after_deep == before_deep):
                        with worker.files as files:
                            try:
                                pointer = files.read("CURRENT.json")
                            except (OSError, ValueError, TypeError):
                                if not downstream_iol:
                                    raise
                                pointer = None
                            idle_pointer = pointer.get("generation_id") if isinstance(pointer, dict) else None
                        if downstream_iol and not (type(idle_pointer) is str and len(idle_pointer) == 64
                                and all(ch in "0123456789abcdef" for ch in idle_pointer)):
                            idle_pointer = None
                            if settled_downstream:
                                closed_uncertainty = proof, time.monotonic() + CLOSED_UNCERTAIN_RETRY_SECONDS
                        idle_baseline = after if idle_pointer else None
                        idle_deep = after_deep if idle_pointer else None
                        idle_heartbeat = 0.0
                        deep_checked = time.monotonic()
                    else:
                        idle_baseline = idle_deep = idle_pointer = None
                        # Proof unavailable is not a material source change.
                        # Back off only repeated uncertain work after a real
                        # committed attempt. Never delay observed backlog or
                        # an independently observed new input.
                        if (settled_downstream
                                and (getattr(worker, "last_closed_learning_progress", None) or {}).get("state") != "BACKLOG"
                                and (probe is None or before_deep is None or after is None
                                     or (after == probe and after_deep is None)
                                     or (after == probe and after_deep == before_deep
                                         and (not learning_drained or not audit_complete)))):
                            closed_uncertainty = proof, time.monotonic() + CLOSED_UNCERTAIN_RETRY_SECONDS
                if finished_unowned_batch:
                    # No analytical batch is allowed to start again. Do not
                    # retain the runtime through normal/overdue recovery sleep.
                    # A small evidence handle suffices for the terminal profile;
                    # the next iteration records parking before its first wait.
                    diagnostics = SimpleNamespace(files=worker.files)
                    cycle_profile.call("idle_allocator", release_parked_runtime)
                    elapsed = max(0.0, time.monotonic() - cycle_started)
                    cpu_now = _cycle_cpu_now()
                    cpu_seconds = (max(0.0, cpu_now - cycle_cpu_started)
                                   if cpu_now is not None and cycle_cpu_started is not None else None)
                    # The terminal cycle schedules an immediate calendar
                    # redispatch (no wait). A new phase may require OPEN
                    # capture or a different parking receipt before sleeping.
                    cycle_profile.publish(diagnostics, elapsed, 0, False, cpu_seconds)
                    if phase_scope is not None:
                        return PhaseRunExit.BATCH_OWNER_RELEASED
                    continue
                cycle_profile.call("idle_allocator", release_after_work, force=True)
        except Exception as exc:
            if daily is not None:
                daily.owned = None
            batch_admission.clear()
            tick_failed = True
            stalled_witness = stalled_until = None
            idle_baseline = idle_deep = idle_pointer = None
            # A bounded failed SHADOW read/write cannot stop the exit clock or
            # turn a stale prior report into current success. No source event.
            LOG.warning("DYNAMIC_SHADOW_RUNTIME_FAIL_CLOSED:%s", type(exc).__name__)
            if worker is not None:
                try:
                    failure = {"schema": VERSION, "as_of": clock_fn(),
                        "status": "FAIL_CLOSED", "error_class": type(exc).__name__,
                        "real_orders_sent": 0, "real_routes": "NOT_CALLED", "provider_requests": 0}
                    if isinstance(exc, EvidencePayloadLimit):
                        failure["evidence_file"] = exc.evidence_file
                        failure["evidence_measured_bytes"] = exc.measured_bytes
                        failure["evidence_limit_bytes"] = exc.limit_bytes
                    if isinstance(exc, sqlite3.Error):
                        code = getattr(exc, "sqlite_errorcode", None)
                        label = getattr(exc, "sqlite_errorname", None)
                        if type(code) is int:
                            failure["sqlite_errorcode"] = code
                        if isinstance(label, str) and label.startswith("SQLITE_"):
                            failure["sqlite_errorname"] = label[:48]
                    stage = getattr(exc, "rc6_stage", None)
                    if stage in {"CATALOG_FULL", "CATALOG_READY", "OPEN_POSITIONS", "SCHEMA_TABLES",
                                 "INTRADAY_CONTRACTS", "INTRADAY_POINTS",
                                 "MARKET_SNAPSHOTS", "COMPLETE"}:
                        failure["runtime_read_stage"] = stage
                        failure["runtime_deadline_expired"] = (
                            getattr(exc, "rc6_deadline_expired", None) is True)
                    if isinstance(exc, (sqlite3.Error, ValueError)):
                        failure.update(_runtime_failure_location(exc))
                    failure["runtime_sql_diagnostics"] = _runtime_sql_status(
                        getattr(worker, "last_sqlite_diagnostics", None))
                    with worker.files as files:
                        if live_selection and not downstream_paper:
                            from .persistence import LAST_SELECTION_FAILURE, LIVE_SELECTION_FILE, read_live_selection
                            prior = read_live_selection(files.root, as_of=failure["as_of"])
                            failure["last_success_at"] = prior.get("last_success_at")
                            failure.update(source_sha=os.getenv("POROTA_BUILD_SHA"),
                                           source_tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"))
                            failure["failure_digest"] = digest(failure)
                            files.write(LIVE_SELECTION_FILE, failure)
                            files.write(LAST_SELECTION_FAILURE, failure)
                        else:
                            if downstream_paper:
                                failure.update(_downstream_failure_safety(files))
                            files.write("status.json", failure)
                except (OSError, ValueError):
                    LOG.warning("DYNAMIC_SHADOW_STATUS_UNAVAILABLE")
        if tick_failed and phase_scope is not None:
            # Existing failed/ambiguous daily custody stays fail-closed; no
            # implicit resident retry or synthetic successful park on exit.
            return PhaseRunExit.FAIL_CLOSED
        remaining = POLL_SECONDS
        if not tick_failed and worker is not None and getattr(worker, 'pointer_committed_monotonic', None) is not None:
            remaining = max(0, tick_started + POLL_SECONDS - time.monotonic())
        wait_idle(remaining)
    if phase_scope is not None:
        return PhaseRunExit.STOP_REQUESTED
