"""Operational observation selector: owned by PAPER, no Trading/SHADOW API."""
from contextlib import ExitStack
from datetime import datetime, timezone, timedelta
import logging
import os
from pathlib import Path
import time

from rc6_dynamic_universe.common import digest, stamp
from rc6_paper_selection_contract import FILE, PAYLOAD_LIMIT, failure, root, ledger_source_identity
from rc6_paper_selector_schedule import Ledger, ledger_exists, ERRORS as SCHEDULE_ERRORS
from rc6_paper_selector_timing import PROFILE_TIMING_SCHEMA, validated_phase_profile
from co_market_sessions_hf6 import TZ
from rc6_observation_clock import completed_session_today, session_context, POLL_SECONDS
from rc6_shadow_runtime.worker import ShadowRuntime, bind_evidence

LOG = logging.getLogger("paper_operational_selector")


TIMING_FILE = "operational-selector-timing.json"
TIMING_SCHEMA = "rc6.paper-operational-selector-timing.v1"


def process_started_at():
    fields = Path("/proc/self/stat").read_text(encoding="ascii").rsplit(") ",1)[1].split()
    age = time.clock_gettime(time.CLOCK_BOOTTIME)-int(fields[19])/os.sysconf("SC_CLK_TCK")
    if age < 0:
        raise ValueError("PAPER_SELECTOR_PROCESS_CLOCK_INVALID")
    return (datetime.now(timezone.utc)-timedelta(seconds=age)).isoformat()


def publish_timing(worker, report, *, started, wall, cpu):
    # Separate diagnostic: do not renew selection freshness or feed dispatch.
    source,tree=os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA")
    if not isinstance(source,str) or not isinstance(tree,str) or not started:
        return
    completed=datetime.now(timezone.utc).isoformat()
    if (not stamp(started)<=stamp(report["as_of"])<=stamp(completed)
            or not 0<=wall<=3600 or not 0<=cpu<=3600):
        return
    receipt={"schema":TIMING_SCHEMA,"source_sha":source,"source_tree":tree,
             "selector_digest":digest(report),"source_as_of":report["as_of"],
             "phase":report["phase"],"observed_at":completed,"worker_pid":os.getpid(),
             "worker_started_at":started,"selector_wall_seconds":round(wall,6),
             "selector_cpu_seconds":round(cpu,6),"poll_seconds":POLL_SECONDS}
    # Upgrade only a complete profile bound to this very report. Older,
    # missing or invalid diagnostic data does not discard the v1 totals.
    try:
        candidate = getattr(worker, "last_live_selector_profile", None)
        if (isinstance(candidate, dict) and set(candidate) == {"selector_digest", "profile"}
                and candidate["selector_digest"] == receipt["selector_digest"]):
            profile = validated_phase_profile(candidate["profile"], receipt["selector_wall_seconds"],
                                              receipt["selector_cpu_seconds"])
            receipt.update(schema=PROFILE_TIMING_SCHEMA, phase_profile=profile)
    except Exception:
        LOG.warning("PAPER_SELECTOR_TIMING_PROFILE_UNAVAILABLE")
    with worker.files as files:
        files.write(TIMING_FILE,receipt,payload_limit=16384)


def run_worker(database, stop, *, clock_fn=None):
    if os.getenv("POROTA_RC6_MARKET_PROVIDER") != "IOL_REST":
        raise ValueError("PAPER_SELECTOR_MARKET_PROVIDER")
    clock_fn = clock_fn or (lambda: datetime.now(timezone.utc))
    try:
        os.nice(10)
    except OSError:
        pass
    try:
        actual_started = process_started_at()
    except (OSError, ValueError, IndexError):
        actual_started = None
    worker = None
    provisioned = None
    previous_success = None
    schedule_session = None
    schedule_reconciled = False
    source_id = None
    sealed_session = None
    while not stop.is_set():
        start = time.monotonic()
        context = None
        try:
            at = stamp(clock_fn())
            try:
                context = session_context(at)
            except ValueError as error:
                if str(error) != "AUDITED_CALENDAR_UNAVAILABLE":
                    raise
                # The end of audited coverage does not annul today's real
                # close, but cannot authorize a synthetic next-session freeze.
                prior_session = completed_session_today(at)
                if prior_session is None:
                    raise
            else:
                prior_session = context["cutoff"].astimezone(TZ).date().isoformat()
            # Seal the actual trading session before publishing a CLOSED/
            # PREOPEN or FAIL_CLOSED report over its last OPEN cut.
            if prior_session != sealed_session:
                try:
                    if ledger_exists(root(database),prior_session):
                        with Ledger(root(database),prior_session,ledger_source_identity(database)) as journal:
                            journal.seal(at,continuity_verified=journal.reconcile_latest(root(database)))
                    sealed_session = prior_session
                except SCHEDULE_ERRORS:
                    LOG.warning("PAPER_PLANNED_SEAL_UNAVAILABLE")
            if context is None:
                raise ValueError("AUDITED_CALENDAR_UNAVAILABLE")
            # One next-session provisional freeze after the close; every
            # PREOPEN/OPEN cut remains at the original native cadence. The
            # native preopen resolver owns immutable morning reviews.
            if context["phase"] != "CLOSED" or provisioned != context["session"]:
                if worker is None:
                    history = Path(os.getenv("HIST_DB_PATH", str(Path(os.getenv("DATA_DIR", "data")) / "market_history.db")))
                    worker = ShadowRuntime(database, evidence_root=root(database),
                        history_database=history if history.exists() else None,
                        paper_selection_owner=True, shutdown_requested=stop.is_set)
                tick_wall, tick_cpu = time.monotonic(), time.process_time()
                with ExitStack() as stack:
                    journal = attempt = None
                    if context["phase"] == "OPEN":
                        if schedule_session != context["session"]:
                            schedule_session=context["session"]
                            source_id=None
                            schedule_reconciled=False
                        try:
                            if source_id is None: source_id=ledger_source_identity(database)
                            journal=stack.enter_context(Ledger(root(database),schedule_session,source_id))
                            continuous=schedule_reconciled or journal.reconcile_latest(root(database))
                            attempt=journal.begin(at)
                            if not continuous:
                                journal.fail(attempt,"PAPER_PLANNED_UNAVAILABLE")
                                attempt=None
                            schedule_reconciled=True
                        except SCHEDULE_ERRORS:
                            schedule_reconciled=False
                            LOG.warning("PAPER_PLANNED_START_UNAVAILABLE")
                        try:
                            report=worker.tick(at,live_selection=True,planned_attempt=attempt or {"state":"NO_VERIFICADO"})
                        except Exception:
                            if journal is not None and attempt is not None:
                                try:journal.fail(attempt)
                                except SCHEDULE_ERRORS:schedule_reconciled=False
                            raise
                        if journal is not None and attempt is not None:
                            try:
                                if report.get("status") == "PAPER_SELECTION_OBSERVED":journal.commit(attempt,report)
                                else:journal.fail(attempt)
                            except SCHEDULE_ERRORS as error:
                                schedule_reconciled=False
                                # No raw SQL/paths/report data; retain typed
                                # diagnostics for recurring commit failures.
                                reason=str(error)
                                LOG.warning("PAPER_PLANNED_TERMINAL_UNAVAILABLE:%s",
                                            reason if reason in {"PAPER_PLANNED_REPORT_MISMATCH","PAPER_PLANNED_TERMINAL_CONFLICT",
                                                                 "PAPER_PLANNED_CHAIN_GAP","PAPER_PLANNED_ROW_BOUND"}
                                            else type(error).__name__)
                    else:
                        report=worker.tick(at,live_selection=True)
                try:
                    publish_timing(worker, report, started=actual_started,
                                   wall=time.monotonic()-tick_wall, cpu=time.process_time()-tick_cpu)
                except Exception:
                    # This diagnostic follows the committed operational cut;
                    # even an unexpected telemetry error cannot revoke it.
                    LOG.warning("PAPER_SELECTOR_TIMING_UNAVAILABLE")
                if report["status"] == "PAPER_SELECTION_OBSERVED":
                    previous_success = report["as_of"]
                    if context["phase"] == "CLOSED" and report.get("preopen_immutable") is True:
                        provisioned = context["session"]
                LOG.info("PAPER_OPERATIONAL_SELECTOR phase=%s status=%s real_orders_sent=0",
                         report["phase"], report["status"])
                del report
        except Exception as error:
            # The current publisher revokes stale authority on a failed cut
            # exactly as before; no old SHADOW report can substitute for it.
            LOG.warning("PAPER_OPERATIONAL_SELECTOR_FAIL_CLOSED:%s", type(error).__name__)
            if worker is not None or (context is None and isinstance(error, ValueError)
                                      and str(error) == "AUDITED_CALENDAR_UNAVAILABLE"):
                try:
                    # On restart there may be no analytical owner yet. Use the
                    # same protected publication binding, not a successor cut.
                    if worker is None:
                        history = Path(os.getenv("HIST_DB_PATH", str(Path(os.getenv("DATA_DIR", "data")) / "market_history.db")))
                        files_owner = bind_evidence(database, evidence_root=root(database),
                            history_database=history if history.exists() else None, paper_selection_owner=True)
                    else:
                        files_owner = worker
                    with files_owner.files as files:
                        files.write(FILE, failure(clock_fn(), source_sha=os.getenv("POROTA_BUILD_SHA"),
                            source_tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), last_success_at=previous_success),
                            payload_limit=PAYLOAD_LIMIT)
                except (OSError, ValueError):
                    LOG.warning("PAPER_OPERATIONAL_SELECTOR_FAILURE_UNAVAILABLE")
        stop.wait(max(0, POLL_SECONDS-(time.monotonic()-start)))
