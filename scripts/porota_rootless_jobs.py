#!/usr/bin/env python3
"""Typed RC6 scheduler jobs on the current verified private Docker release.

The existing system timers retain their calendars. Bootstrap replaces only
reviewed Docker/preopen ExecStart commands with this unprivileged dispatcher.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from shutil import disk_usage
import sqlite3
import stat
import subprocess
import sys
import tempfile
from time import monotonic, monotonic_ns

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from rc6_paper_admission_gate import IOL_T10_STATES, iol_recovery_due
from rc6_validation_runtime import PROOF_SOURCE
from co_market_sessions_hf6 import TZ, byma_paper_spot_phase
from rc6_scheduler_snapshot import instant
from scripts.porota_rootless_host import (
    Hold, Host, Identity, DB_RELATIVE, ROLES, database_snapshot, docker_failure, failure_evidence, no_alias,
    read_regular, read_release_state, require, runtime_roles, user_lock, write_json,
    DEPLOY_ADMISSION_LOCK, private_lock_fd,
)
from scripts.rc6_candle_inmarket_evidence import JOURNAL_SCHEMA, PPI_SAMPLE_SOURCE, SAMPLE_SOURCE_BY_PROVIDER, journal_evidence

POSTCLOSE = "porota-snapshot-postclose-rc6.service"
# Keep one cumulative deadline bounded by the existing seven-minute
# postclose window, plus an outer ten-second receipt/termination reserve.
POSTCLOSE_BUDGET_SECONDS = 7 * 60
POSTCLOSE_RESERVE_SECONDS = 10
# Absolute host monotonic deadline follows the established IOL collector
# dispatch contract; a late Docker exec cannot start fresh work after cutoff.
# GNU timeout owns the process group inside the container (not Docker CLI).
POSTCLOSE_CHILD_BUDGET = """import os,sys,time
remaining=(int(sys.argv[1])-time.monotonic_ns())//1_000_000_000-2
if remaining<1: raise SystemExit(124)
os.execv('/usr/bin/timeout',['timeout','--signal=TERM','--kill-after=2s',str(remaining)+'s',*sys.argv[2:]])
"""


def postclose_deadline(started_at, at, *, clock=monotonic):
    from scripts.rc6_source_cycle_dispatch import phase_status, postclose_window
    if not phase_status(at, "postclose_snapshot")[0]:
        return None
    _, end = postclose_window(at.astimezone(TZ).date())
    return min(started_at + POSTCLOSE_BUDGET_SECONDS,
               clock() + (end-at).total_seconds()) - POSTCLOSE_RESERVE_SECONDS


def postclose_call(manager, current, role, command, deadline, *, maximum=None):
    require(deadline-monotonic() >= 3, "POSTCLOSE_TIME_BUDGET_EXHAUSTED")
    require(manager.check_role(current, role)["State"].get("Running") is True, "SCHEDULER_RUNTIME_STOPPED")
    now = monotonic()
    stage_deadline = min(deadline, now + maximum) if maximum is not None else deadline
    require(stage_deadline - now >= 3, "POSTCLOSE_TIME_BUDGET_EXHAUSTED")
    # Host-side timeout includes the in-container termination reserve; never
    # rely on a Docker CLI timeout to cancel daemon-side execution.
    child = manager.docker.command_result("container", "exec", current["roles"][role],
        "python", "-B", "-c", POSTCLOSE_CHILD_BUDGET, str(int(stage_deadline*1_000_000_000)),
        *command, timeout=stage_deadline - now)
    require(child.returncode == 0, "POSTCLOSE_CHILD_TIMEOUT" if child.returncode in {124, 137, 143} else "POSTCLOSE_CHILD_FAILED")
    require(monotonic() < stage_deadline, "POSTCLOSE_TIME_BUDGET_EXHAUSTED")
    return child.stdout.strip()


def execute_postclose(manager, current, root, identity, deadline):
    results = []
    role, commands = DOCKER_JOBS[POSTCLOSE]
    stages = ("SNAPSHOT", "REVIEW", "DECISION_EVIDENCE")
    stage = "SNAPSHOT"
    try:
        for stage, command in zip(stages, commands):
            started = monotonic()
            postclose_call(manager, current, role, command, deadline)
            results.append({"role": role, "command": stage, "exit_code": 0,
                            "elapsed_seconds": round(monotonic()-started, 3), "result": "EXIT_ZERO"})
        stage = "VALIDATION"
        started = monotonic()
        result = publish_validation(manager, current, root, identity, postclose_deadline=deadline)
        require(result.get("result") in {"PUBLISHED", "UNCHANGED"}, "POSTCLOSE_VALIDATION_NOT_DUE")
        results.append({**result, "elapsed_seconds": round(monotonic()-started, 3)})
        return results, None
    except (Hold, OSError, ValueError, subprocess.SubprocessError) as exc:
        # Never claim a partial sequence as successful. Retain only controlled
        # stage/reason names, without child stdout or exception contents.
        safe_reasons = {"POSTCLOSE_TIME_BUDGET_EXHAUSTED", "POSTCLOSE_CHILD_TIMEOUT",
                        "POSTCLOSE_CHILD_FAILED", "SCHEDULER_RUNTIME_STOPPED",
                        "VALIDATION_PUBLICATION_UNVERIFIED", "POSTCLOSE_VALIDATION_NOT_DUE"}
        reason = str(exc) if str(exc) in safe_reasons else "POSTCLOSE_STAGE_UNVERIFIED"
        return results, {"stage": stage, "reason": reason}

LEARNING_COMPONENTS = ("counterfactual", "monthly", "paper_retrospective", "scalping", "fci")
LEARNING_FAILURE_SCHEMA = "rc6.learning-release-failure.v1"
LEARNING_CHILD_MAX_BYTES = 65536
LEARNING_FAILURE_MAX_BYTES = 16384
LEARNING_STATES = frozenset({"COMPLETE", "PARTIAL_SCOPE", "PARTIAL", "BLOCKED", "DEFERRED_ACTIVE_SESSION",
                             "NOT_APPLICABLE", "OBSERVED", "NO_VERIFICADO", "UNAVAILABLE", "DEFERRED_NOT_DUE"})
LEARNING_RESULTS = frozenset({"REFRESHED", "REFRESH_PARTIAL", "BLOCKED"})
LEARNING_DECODE_STATES = frozenset({"DECODED", "UNAVAILABLE", "OVERSIZE", "INVALID_JSON", "NOT_OBJECT",
                                    "DUPLICATE_KEY", "NONFINITE"})
# Only local public guard codes cross this boundary. A provider message, even
# if it happens to be uppercase, is never a diagnostic reason authority.
LEARNING_REASON_CODES = frozenset("""
UNCLASSIFIED_COMPONENT_REASON RUNTIME_SESSION_NOT_CLOSED CANONICAL_POSTCLOSE_OWNER_ONLY
VALUEERROR TYPEERROR KEYERROR OSERROR FILENOTFOUNDERROR PERMISSIONERROR OVERFLOWERROR
OPERATIONALERROR DATABASEERROR INTEGRITYERROR INVALIDOPERATION SNAPSHOTERROR
SQLITE_BUSY SQLITE_LOCKED SQLITE_INTERRUPT SQLITE_ERROR SQLITE_CORRUPT SQLITE_NOTADB
SQLITE_READONLY SQLITE_FULL SQLITE_IOERR SQLITE_CANTOPEN SQLITE_CONSTRAINT SQLITE_SCHEMA
LEARNING_RELEASE_PAPER_STATE_UNVERIFIED LEARNING_RELEASE_SOURCE_REPLACED
LEARNING_RELEASE_PAPER_SAFETY_CONTRADICTION LEARNING_RELEASE_NATIVE_SOURCE_REQUIRED
LEARNING_CUT_CLOCK_ROLLBACK LEARNING_POLICY_VERSION_DIVERGED LEARNING_WRITER_BUSY
LEARNING_POLICY_RECEIPT_MISSING IMMUTABLE_DECISION_DIVERGED SESSION_COMPARISONS_DO_NOT_RECONCILE
PAPER_SOURCE_DATABASE_UNVERIFIED PAPER_WAL_INDEX_UNAVAILABLE PAPER_SOURCE_REPLACED
POSTCLOSE_CALENDAR_SESSION_UNAVAILABLE POSTCLOSE_PAPER_STATE_UNVERIFIED
POSTCLOSE_PAPER_SAFETY_CONTRADICTION POSTCLOSE_SESSION_REQUIRED
DECISION_TIMEZONE_MISSING DECISION_SESSION_INDEX_REQUIRED DECISION_CLOCK_AFTER_CLOSE_CUT
DECISION_KEY_MISSING DECISION_SESSION_READ_BUDGET DECISION_PAYLOAD_READ_BUDGET
COUNTERFACTUAL_PROCESSING_TIME_BUDGET
MONTHLY_CLOCK_UNVERIFIED MONTHLY_AMOUNT_UNVERIFIED MONTHLY_POSITION_FILL_READ_BUDGET
MONTHLY_POSITION_FILL_SIDE_UNVERIFIED MONTHLY_POSITION_CURRENCY_UNVERIFIED
MONTHLY_CLOSE_POSITION_FEATURES_UNVERIFIED MONTHLY_ENTRY_FILL_UNVERIFIED MONTHLY_CLOSE_NOT_RECONCILED
MONTHLY_CLOSE_AMOUNT_UNVERIFIED MONTHLY_PAPER_SOURCE_UNVERIFIED MONTHLY_POSTCLOSE_PAPER_REQUIRED
MONTHLY_PAPER_SAFETY_CONTRADICTION MONTHLY_PAPER_STATE_UNVERIFIED MONTHLY_PAPER_SOURCE_REPLACED
MONTHLY_CUT_CLOCK_ROLLBACK IPC_PUBLICATION_READ_BUDGET IPC_PUBLICATION_CLOCK_ROLLBACK
RETROSPECTIVE_NATIVE_SOURCE_UNVERIFIED RETROSPECTIVE_PAPER_SAFETY_CONTRADICTION
RETROSPECTIVE_PAPER_STATE_UNVERIFIED RETROSPECTIVE_NATIVE_SOURCE_REPLACED
RETROSPECTIVE_NATIVE_LEDGER_TABLES_REQUIRED RETROSPECTIVE_QUERY_TIME_BUDGET
RETROSPECTIVE_DECISION_INDEX_REQUIRED
RETROSPECTIVE_TOTAL_POSITION_BUDGET RETROSPECTIVE_TOTAL_EVENT_BUDGET RETROSPECTIVE_JSON_READ_BUDGET
RETROSPECTIVE_REPORT_BYTE_BUDGET RETROSPECTIVE_AMOUNT_UNVERIFIED
RETROSPECTIVE_PAPER_POSITIONS_ROW_BUDGET RETROSPECTIVE_PAPER_FILLS_ROW_BUDGET
RETROSPECTIVE_PAPER_DECISIONS_ROW_BUDGET RETROSPECTIVE_TRADE_GATE_EVALUATIONS_ROW_BUDGET
RETROSPECTIVE_PAPER_EXIT_ASSESSMENTS_ROW_BUDGET RETROSPECTIVE_PAPER_EXIT_TRIGGERS_ROW_BUDGET
RETROSPECTIVE_PAPER_CAUCIONES_ROW_BUDGET RETROSPECTIVE_PAPER_FAMILY_LIFECYCLE_ROW_BUDGET
RETROSPECTIVE_PAPER_FAMILY_LIFECYCLE_EVENTS_ROW_BUDGET RETROSPECTIVE_PAPER_FUTURE_POSITIONS_ROW_BUDGET
RETROSPECTIVE_PAPER_FI_CASH_ENTRIES_ROW_BUDGET
SCALPING_RETROSPECTIVE_IDENTITY_INVALID SCALPING_RECORDED_COMPARISON_INVALID
SCALPING_RECORDED_COMPARISON_SCOPE_MISMATCH SCALPING_RECORDED_COMPARISON_INCONSISTENT
SCALPING_RETROSPECTIVE_PAPER_STATE_UNVERIFIED SCALPING_RETROSPECTIVE_LOCK_UNSAFE
SCALPING_RETROSPECTIVE_BUSY SCALPING_RETROSPECTIVE_LEARNING_SOURCE_ALIAS
SCALPING_RETROSPECTIVE_CAPTURE_REWIND SCALPING_RETROSPECTIVE_SOURCE_ROSTER_CHANGED
SCALPING_RETROSPECTIVE_CANDIDATE_COHORT_CHANGED SCALPING_CYCLE_CLOCK_INVALID
SCALPING_RECORDED_COUNT_INVALID SCALPING_CYCLE_DETAIL_INVALID SCALPING_CYCLE_EVALUATION_CLOCK_INVALID
SCALPING_RETROSPECTIVE_ROW_ACCOUNTING_FAILED SCALPING_RETROSPECTIVE_TIME_BUDGET
SCALPING_RETROSPECTIVE_PREPARED_REPORT_UNVERIFIED SCALPING_RETROSPECTIVE_SOURCE_UNVERIFIED
SCALPING_RETROSPECTIVE_SOURCE_REPLACED SCALPING_RETROSPECTIVE_REPORT_BYTE_BUDGET
SCALPING_RETROSPECTIVE_COMPLETION_BUDGET_INVALID
FCI_NATIVE_IDENTITY_OR_HISTORY_MISSING FCI_RELEASE_REFERENCE_READ_BUDGET FCI_NATIVE_IDENTITY_UNVERIFIED
""".split())
# Extended SQLite errors (for example SQLITE_IOERR_FSYNC) are enumerated by
# the local driver, rather than accepted from a free-form error string.
LEARNING_REASON_CODES |= frozenset(name for name, value in vars(sqlite3).items()
                                   if name.startswith("SQLITE_") and type(value) is int)
LEARNING_COUNTERS = {
    "counterfactual": ("inspected", "decisions", "auxiliary", "revision"), "monthly": (),
    "paper_retrospective": ("positions", "fills", "simulated_order_intents"),
    "scalping": ("candidate_rows", "cycle_rows", "reported_cycle_evaluations", "exactly_linked_candidates",
                 "ambiguous_cycle_claims", "unlinked_candidate_rows", "invalid_candidate_identity_rows",
                 "invalid_candidate_clock_rows", "invalid_cycle_rows", "future_candidate_rows_excluded",
                 "future_cycle_rows_excluded", "comparable_candidate_rows", "candidate_comparison_unavailable",
                 "candidate_linkage_not_assessed"),
    "fci": ("native_assets", "nav_histories", "dated_terms_ready", "required_nav_ready", "native_ars_inputs_verified"),
}
LEARNING_P7_FAILURE_PHASES = frozenset({
    "PAPER_POSITIONS", "PAPER_FILLS", "PAPER_DECISIONS", "TRADE_GATE_EVALUATIONS", "PAPER_EXIT_ASSESSMENTS",
    "PAPER_EXIT_TRIGGERS", "PAPER_CAUCIONES", "PAPER_FAMILY_LIFECYCLE", "PAPER_FAMILY_LIFECYCLE_EVENTS",
    "PAPER_FUTURE_POSITIONS", "PAPER_FI_CASH_ENTRIES", "OPERATION_RECONCILIATION", "ROSTER", "LEGACY_GATE_REASONS",
})
# Mirror the installed child's closed phase vocabulary without importing the
# child producer into the rootless host process.
LEARNING_SCALPING_FAILURE_PHASES = frozenset({
    "SOURCE_IDENTITY_INITIAL", "CHECKPOINT_OPEN", "SOURCE_SNAPSHOT",
    "SOURCE_IDENTITY_SNAPSHOT", "SOURCE_SCHEMA", "CHECKPOINT_LOOKUP",
    "SOURCE_CANDIDATE_ROSTER", "SOURCE_CANDIDATE_PREFIX", "SOURCE_CYCLE_ROSTER",
    "CHECKPOINT_CREATE", "SOURCE_CHUNK", "CHECKPOINT_SAVE", "SOURCE_IDENTITY_RECHECK",
    "CHECKPOINT_COMMIT", "REPORT_BUILD", "REPORT_ENCODE", "PUBLICATION_PREPARE",
    "PUBLICATION_REPLACE", "PUBLICATION_CONFIRM",
})
LEARNING_COUNTERFACTUAL_FAILURE_PHASES = frozenset({
    "SOURCE_GUARD", "SOURCE_MANIFEST_CLOCKS", "SOURCE_MANIFEST_HASHES",
    "SOURCE_DECISION_PAYLOADS", "DECISION_PROJECTION", "SOURCE_FACTUAL_FOLLOWUP",
    "PROFILE_RESULTS", "SOURCE_IDENTITY_RECHECK", "PUBLICATION",
})
LEARNING_FAILURE_PHASES = {"counterfactual": LEARNING_COUNTERFACTUAL_FAILURE_PHASES,
                           "paper_retrospective": LEARNING_P7_FAILURE_PHASES,
                           "scalping": LEARNING_SCALPING_FAILURE_PHASES}
LEARNING_COVERAGE_BOOLS = frozenset({"all_retained_rows_read", "all_retained_rows_scanned", "cycle_capture_complete",
                                      "candidate_linkage_finalized"})
LEARNING_COVERAGE_INTS = frozenset({"sessions", "unreconciled_positions", "candidate_source_rows",
                                    "candidate_rows_scanned", "cycle_source_rows", "cycle_rows_scanned",
                                    "candidate_upper_id", "cycle_upper_rowid", "scanned_rows",
                                    "continuation_run_id", "continuation_candidate_cursor", "continuation_cycle_cursor"})


class LearningReleaseFailure(Hold):
    def __init__(self, reason, diagnostics):
        super().__init__(reason)
        self.diagnostics = diagnostics

DOCKER_JOBS = {
    "porota-candle-integrity-rc6.service": ("observer", (("python", "/app/rc6_candle_integrity.py"),)),
    "porota-fast-functional-health-rc6.service": ("observer", (("python", "/app/rc6_fast_functional_health.py"),)),
    "porota-market-watch-silence-rc6.service": ("observer", (("python", "-B", "/app/rc6_market_watch_silence.py"),)),
    "porota-full-db-integrity-rc6.service": ("observer", (("python", "/app/rc6_full_db_integrity.py"),)),
    "porota-snapshot-preopen-rc6.service": ("dashboard", (("python", "/app/rc6_snapshot.py", "--phase", "preopen"),)),
    POSTCLOSE: ("dashboard", (
        ("python", "/app/rc6_snapshot.py", "--phase", "postclose"),
        ("python", "/app/rc6_postclose_review.py"), ("python", "/app/rc6_decision_evidence_report.py"))),
    "porota-local-eod-history-rc6.service": ("observer", (
        ("timeout", "--signal=TERM", "--kill-after=5s", "45s", "nice", "-n", "15", "python", "/app/rc6_local_eod_history.py"),)),
    "porota-introspection-rc6.service": ("observer", (("python", "/app/ops_introspection_rc6.py", "--enqueue-critical"),)),
}
PREOPEN = "porota-preopen-rc6.service"
PUBLISH = "porota-introspection-publish-rc6.service"
INMARKET = "porota-rc6-candle-inmarket-verify.service"
INTROSPECTION = "porota-introspection-rc6.service"
IOL_COLLECTOR = "porota-iol-shadow-collector-rc6.service"
IOL_HEALTH = "porota-iol-oauth-health-rc6.service"
IOL_JOBS = frozenset({IOL_COLLECTOR, IOL_HEALTH})
# The legacy host ExecCondition is not release-bound. Recheck its exact phase
# contract in the private, current-release dispatcher under the deploy fence.
# POSTCLOSE already has its own phase and cumulative-deadline guard.
SCHEDULED_PHASES = {
    "porota-candle-integrity-rc6.service": "business_day",
    "porota-full-db-integrity-rc6.service": "db_postclose",
    INMARKET: "open",
}


def scheduled_phase_denial(unit, at):
    phase = SCHEDULED_PHASES.get(unit)
    if phase is None:
        return None
    from scripts.rc6_source_cycle_dispatch import phase_status
    allowed, reason = phase_status(at, phase)
    if allowed:
        return None
    known_not_due = reason in {"NON_TRADING_DAY", "OUTSIDE_DB_POSTCLOSE",
                               "OUTSIDE_COLLECTOR_WINDOW"}
    return {"phase": phase, "reason": reason,
            "state": "NOT_DUE" if known_not_due else "BLOQUEADO",
            "exit_code": 0 if known_not_due else 2,
            "commands": [], "real_orders_sent": 0}
# Existing systemd TimeoutStartSec limits. Leave margin for launch and DB postflight.
IOL_JOB_TIMEOUT_SECONDS = {IOL_COLLECTOR: 210, IOL_HEALTH: 60}
IOL_JOB_MARGIN_SECONDS = 5
ADAPTED_SERVICES = frozenset((*DOCKER_JOBS, PREOPEN, PUBLISH, INMARKET))
PRESERVED_SERVICES = frozenset({
    "porota-runtime-evidence-rc6.service", "porota-iol-shadow-collector-rc6.service",
    "porota-iol-oauth-health-rc6.service", "porota-byma-morning-watch-rc6.service",
    "porota-scheduler-export-rc6.service",
})
PRESERVED_COMPANIONS = frozenset({
    "porota-critical-approval-rc6.service", "porota-critical-github-proxy-rc6.service",
})

# Relay only fixed check names and reason codes. The child receipt may
# contain runtime or provider details that must stay out of journald.
PREOPEN_RED_KEYS = frozenset((
    "release_identity", "observer_container", "dashboard_container",
    "observer_db", "disk", "required_rc6_timers", "byma_morning_watch",
    "iol_reference_fallback", "history_quarantine", "foreign_market_policy",
    "paper_admission_receipt",
))
PREOPEN_BYMA_RED_REASONS = frozenset((
    "BYMA_WATCH_TIMESTAMP_NAIVE", "BYMA_WATCH_TIMESTAMP_FUTURE",
    "BYMA_PENDING_REVIEW_INVALID", "BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED",
    "BYMA_WATCH_NOT_TODAY", "BYMA_DRY_VALIDATION_LATEST_NOT_SAFE",
    "BYMA_WATCH_DEGRADED", "BYMA_WATCH_STATE_UNKNOWN", "BYMA_WATCH_UNAVAILABLE",
))
PREOPEN_CAPTURE_LIMIT = 1024 * 1024
PREOPEN_T10_FILE = "preopen-last-t10.json"
PREOPEN_T10_SCHEMA = "porota.rc6.scheduled-t10.v1"
PREOPEN_T10_COORDINATES = ("source_sha", "source_tree", "image_id", "attempt")


def _closed_report_receipt(unit, current, phase):
    return {"schema": "porota.rootless.job.v1", "unit": unit, "state": "SKIPPED",
            "source_sha": current["source_sha"], "image_id": current["image_id"],
            "reason": "REPORT_OUTSIDE_PAPER_WHEEL", "phase": phase, "exit_code": 0}

# A stable bootstrap-installed launcher selects source by the validated private
# release SHA. It never evaluates a path supplied by a caller or JSON field.
# The bootstrap v1 bytes are explicitly pinned in porota_rootless_host.
# V2 remains compatible with the predecessor jobs module after an interrupted
# promotion; the outer lock is authoritative even if the old main() is used.
LAUNCHER = r'''#!/usr/bin/python3
import fcntl,json,os,pathlib,pwd,re,stat,sys
def validate_lock(fd,path,uid):
    assert not any(x.is_symlink() for x in (path,*path.parents))
    meta=os.fstat(fd); named=path.lstat()
    assert stat.S_ISREG(meta.st_mode) and meta.st_uid==uid and meta.st_nlink==1 and not meta.st_mode&0o077
    assert (meta.st_dev,meta.st_ino)==(named.st_dev,named.st_ino)
def lock_file(path,uid):
    assert not any(x.is_symlink() for x in (path,*path.parents))
    # SH locks need only read access. Hardened report units have a read-only
    # home namespace; only the deploy owner may provision admission.
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        validate_lock(fd,path,uid)
        return fd
    except BaseException:
        os.close(fd)
        raise
stage='IDENTITY'
try:
    p=pwd.getpwuid(os.getuid()); assert p.pw_uid>0
    stage='STATE_CUSTODY'
    state=pathlib.Path(p.pw_dir)/'.local/state/porota-rc6'
    assert not any(x.is_symlink() for x in (state,*state.parents))
    meta=state.stat(); assert meta.st_uid==p.pw_uid and stat.S_ISDIR(meta.st_mode) and not meta.st_mode&0o077
    stage='DEPLOY_LOCK'
    admission=lock_file(state/'deploy-admission.lock',p.pw_uid)
    try:
        lock=lock_file(state/'deploy.lock',p.pw_uid)
        try:
            fcntl.flock(admission,fcntl.LOCK_SH|fcntl.LOCK_NB)
            fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
            validate_lock(admission,state/'deploy-admission.lock',p.pw_uid)
            validate_lock(lock,state/'deploy.lock',p.pw_uid)
        except BlockingIOError:
            print(json.dumps({'schema':'porota.rootless.job.v1','state':'SKIPPED','failure_signature':'DEPLOY_IN_PROGRESS'}))
            raise SystemExit(0)
    finally:
        os.close(admission)
    # Hold only the main lock throughout the job. Do not take the admission
    # lock recursively: a queued writer must let pre-admitted readers finish.
    stage='CURRENT_RELEASE'
    current=state/'current.json'
    fd=os.open(current,os.O_RDONLY|os.O_NOFOLLOW); meta=os.fstat(fd)
    assert stat.S_ISREG(meta.st_mode) and meta.st_uid==p.pw_uid and meta.st_nlink==1 and not meta.st_mode&0o077 and meta.st_size<131072
    raw=os.read(fd,131073); os.close(fd); data=json.loads(raw)
    sha=data.get('source_sha',''); assert re.fullmatch('[0-9a-f]{40}',sha)
    stage='SOURCE_CUSTODY'
    source=state/'releases'/sha/'source'
    for directory in (state/'releases',source.parent,source):
        assert not directory.is_symlink()
        meta=directory.stat(); assert stat.S_ISDIR(meta.st_mode) and meta.st_uid==p.pw_uid and not meta.st_mode&0o022
    sys.path.insert(0,str(source))
    stage='SOURCE_IMPORT'
    from scripts import porota_rootless_jobs as jobs
except Exception:
    print(json.dumps({'schema':'porota.rootless.job.v1','state':'BLOQUEADO','failure_signature':'SCHEDULER_LAUNCHER_CUSTODY','failure_stage':stage}))
    raise SystemExit(1)
try:
    raise SystemExit(jobs._run_from_launcher(lock) if hasattr(jobs,'_run_from_launcher') else jobs.main())
finally:
    os.close(lock)
'''

# The descriptor is set only inside this process by the private launcher. No
# CLI token or environment variable can claim admission.
_LAUNCHER_FD = ContextVar("scheduler_launcher_fd", default=None)


def _run_from_launcher(fd):
    token = _LAUNCHER_FD.set(fd)
    try:
        return main()
    finally:
        _LAUNCHER_FD.reset(token)


@contextmanager
def scheduler_lock(identity):
    path = identity.state / "deploy.lock"
    inherited = _LAUNCHER_FD.get()
    if inherited is not None:
        # Validate the live descriptor and retain its real SH lock; do not
        # wait for admission while the outer SH prevents a writer progressing.
        private_lock_fd(path, identity.uid, existing_fd=inherited)
        try:
            fcntl.flock(inherited, fcntl.LOCK_SH | fcntl.LOCK_NB)
            private_lock_fd(path, identity.uid, existing_fd=inherited)
        except BlockingIOError as exc:
            raise Hold("DEPLOY_IN_PROGRESS") from exc
        yield
        return
    admission = private_lock_fd(identity.state / DEPLOY_ADMISSION_LOCK, identity.uid, create=True)
    fd = None
    try:
        try:
            fcntl.flock(admission, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fd = private_lock_fd(path, identity.uid)
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            private_lock_fd(identity.state / DEPLOY_ADMISSION_LOCK, identity.uid, existing_fd=admission)
            private_lock_fd(path, identity.uid, existing_fd=fd)
        except BlockingIOError as exc:
            raise Hold("DEPLOY_IN_PROGRESS") from exc
        finally:
            os.close(admission)
        yield
    finally:
        if fd is not None:
            os.close(fd)


def source_directory(identity, current):
    source = no_alias(identity.state / "releases" / current["source_sha"] / "source")
    meta = source.stat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == identity.uid and not meta.st_mode & 0o022,
            "SCHEDULER_SOURCE_CUSTODY")
    return source


def publish_runtime_evidence(identity, *, root=Path("/opt/porota-trading"), run=subprocess.run):
    """Run the existing read-only publisher from the verified release source."""
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        phase = byma_paper_spot_phase(datetime.now(timezone.utc))
        if phase != "OPEN":
            return _closed_report_receipt("porota-runtime-evidence-rc6.service", current, phase)
        source = source_directory(identity, current)
        script = source / "scripts/porota_publish_runtime_evidence_github_rc6.sh"
        environment = identity.environment()
        environment.update(POROTA_BUILD_SHA=current["source_sha"],
                           POROTA_CANDIDATE_TREE_SHA=current["source_tree"])
        result = run(("/bin/sh", str(script), "--verified-release"),
                     cwd=root, env=environment, timeout=150, check=False)
        require(result.returncode == 0, "RUNTIME_EVIDENCE_PUBLISH_FAILED")


def verified_host(root, identity):
    current, release = read_release_state(identity)
    manager = Host(root, identity)
    require(manager.boundary() == current.get("daemon_id"), "SCHEDULER_DAEMON_CHANGED")
    require(set(current.get("roles", {})) == set(runtime_roles(current)), "SCHEDULER_PAIR_REQUIRED")
    # Scheduled PAPER work requires the observer and dashboard. SHADOW has
    # its own restart boundary and is independently observed by the inventory.
    for role in ROLES:
        require(manager.check_role(current, role)["State"].get("Running") is True, "SCHEDULER_RUNTIME_STOPPED")
    database_snapshot(root / DB_RELATIVE)
    return manager, current, release


def execute_commands(manager, current, role, commands, *, timeout=600, classified_critical=False):
    results = []
    for command in commands:
        require(manager.check_role(current, role)["State"].get("Running") is True, "SCHEDULER_RUNTIME_STOPPED")
        if classified_critical:
            # The original introspection unit explicitly accepts exit 2 for a
            # completed CRITICAL report. No other job acquires that exception.
            result = manager.docker.command_result("container", "exec", current["roles"][role], *command, timeout=timeout)
            require(result.returncode in {0, 2}, "SCHEDULER_JOB_FAILED")
            code = result.returncode
        else:
            manager.docker.call("container", "exec", current["roles"][role], *command, timeout=timeout)
            code = 0
        results.append({"role": role, "cid": current["roles"][role], "command": command[0],
                        "exit_code": code, "result": "CLASSIFIED_CRITICAL" if code == 2 else "EXIT_ZERO"})
    return results


def read_candle_journal(result, sample_source):
    """Use only this child's bounded stdout, including when Docker returns nonzero."""
    if isinstance(result.stdout, str) and 0 < len(result.stdout) <= 4096:
        try:
            child = json.loads(result.stdout)
        except (ValueError, RecursionError):
            child = None
        if isinstance(child, dict) and child.get("schema") == JOURNAL_SCHEMA:
            receipt = journal_evidence(child, sample_source)
            if receipt and (result.returncode, receipt["status"]) in ((0, "GREEN"), (1, "RED")):
                return receipt
    return {"sample_source": sample_source, "status": "NO_VERIFICADO", "reason": "CANDLE_JOURNAL_RECEIPT_UNVERIFIED"}


def publisher_command(arguments):
    prefix = ("exec", "porota_production_observer", "python", "/app/ops_publish_introspection_rc6.py")
    require(tuple(arguments[:4]) == prefix, "SCHEDULER_DOCKER_BRIDGE_SCOPE")
    choices = {
        "--input-dir": {"/app/data/introspection"}, "--output-dir": {"/app/data/introspection_publish"},
        "--record-status": {"FAILED", "UNCHANGED", "PUBLISHED"}, "--retention-days": {"90"},
    }
    rest = list(arguments[4:])
    seen = set()
    while rest:
        key = rest.pop(0)
        require(key not in seen, "SCHEDULER_DOCKER_BRIDGE_SCOPE")
        seen.add(key)
        if key == "--prune-only":
            continue
        require(rest, "SCHEDULER_DOCKER_BRIDGE_SCOPE")
        value = rest.pop(0)
        require((key in choices and value in choices[key]) or
                key == "--day" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) or
                key == "--detail" and re.fullmatch(r"PUBLISHER_EXIT_\d{1,3}", value),
                "SCHEDULER_DOCKER_BRIDGE_SCOPE")
    require("--output-dir" in seen, "SCHEDULER_DOCKER_BRIDGE_SCOPE")
    return tuple(arguments[2:])


def _read_preopen_child(output):
    try:
        output.flush()
        size = output.tell()
        if not 0 < size <= PREOPEN_CAPTURE_LIMIT:
            return None
        output.seek(0)
        receipt = json.loads(output.read(PREOPEN_CAPTURE_LIMIT))
        return receipt if type(receipt) is dict and receipt.get("schema") == "POROTA_RC6_PREOPEN_V3" else None
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return None


def _preopen_red_summary(receipt):
    """Project the allowlisted portion of a bounded RED child receipt."""
    from rc6_preopen import IOL_PREOPEN_RED_REASONS

    if receipt is None or receipt.get("status") != "RED":
        return None
    try:
        names = receipt.get("red_checks")
        if (type(names) is not list or not 1 <= len(names) <= len(PREOPEN_RED_KEYS) or
                any(type(name) is not str or name not in PREOPEN_RED_KEYS for name in names) or
                len(set(names)) != len(names)):
            return None
        summary = {"preopen_red_checks": names}
        checks = receipt.get("checks")
        for name, allowlist in (("byma_morning_watch", PREOPEN_BYMA_RED_REASONS),
                                ("observer_db", IOL_PREOPEN_RED_REASONS)):
            check = checks.get(name) if type(checks) is dict else None
            if name in names and type(check) is dict and check.get("state") == "RED":
                reason = check.get("reason")
                if type(reason) is str and reason in allowlist:
                    summary.setdefault("preopen_red_reasons", {})[name] = reason
        return summary
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return None


def persist_scheduled_t10(identity, current, started, child, exit_code):
    """Record the actual scheduled invocation separately from revalidation."""
    from ak_byma_calendar import es_dia_habil_operativo
    from rc6_preopen import preopen_phase

    local = started.astimezone(TZ)
    if (current.get("market_provider") != "IOL_REST" or preopen_phase(local) != "T_MINUS_10"
            or not es_dia_habil_operativo(local.date())):
        return
    receipt = {"schema": PREOPEN_T10_SCHEMA, "phase": "T_MINUS_10", "state": "NO_VERIFICADO",
               "session_date_ar": local.date().isoformat(), "started_at": started.isoformat(),
               "exit_code": exit_code if type(exit_code) is int and -255 <= exit_code <= 255 else None,
               "reason": "PREOPEN_CHILD_RECEIPT_UNVERIFIED",
               **{key: current[key] for key in PREOPEN_T10_COORDINATES}}
    generated = instant(child.get("generated_at_ar")) if child else None
    if (generated is not None and preopen_phase(generated) == "T_MINUS_10"
            and generated.astimezone(TZ).date() == local.date()
            and -1 <= (generated - started).total_seconds() <= 60
            and child.get("dry_equivalent") is False and child.get("read_only") is False
            and child.get("network_order_test_performed") is False and child.get("phase") == "T_MINUS_10"):
        status = child.get("status")
        red = _preopen_red_summary(child)
        if (status in ("GREEN", "PAUSED_NO_GO") and exit_code == 0) or (red is not None and exit_code == 2):
            gate = child.get("paper_admission_receipt")
            result = gate.get("status") if isinstance(gate, dict) else None
            go = (result == "GO_PAPER_SCALPING" and status == "GREEN"
                  and gate.get("candidate_sha") == current["source_sha"]
                  and gate.get("trade_day_ar") == local.date().isoformat())
            if result == "NO_GO_PAPER_SCALPING" or go:
                receipt["admission_result"] = result
            receipt.update(red or {}, state=status, generated_at=generated.isoformat())
            receipt.pop("reason")
    write_json(identity.state / PREOPEN_T10_FILE, receipt)


def read_release_revalidation(output, code):
    result = _read_preopen_child(output)
    require(result is not None and code in {0, 2}, "PAPER_RELEASE_REVALIDATION_CHILD_UNVERIFIED")
    gate = result.get("paper_admission_receipt")
    require(type(gate) is dict, "PAPER_RELEASE_REVALIDATION_CHILD_UNVERIFIED")
    status, reason = gate.get("status"), gate.get("reason")
    require(status in ("GO_PAPER_SCALPING", "NO_GO_PAPER_SCALPING")
            and (status != "GO_PAPER_SCALPING" or code == 0 and result.get("status") == "GREEN")
            and isinstance(reason, str) and re.fullmatch(r"[A-Z_]{1,96}", reason),
            "PAPER_RELEASE_REVALIDATION_CHILD_UNVERIFIED")
    summary = {"source": "PAPER_RELEASE_REVALIDATION", "result": status, "reason": reason, "exit_code": code}
    red = _preopen_red_summary(result)
    if red is not None:
        summary.update(red)
    checked = instant(result.get("generated_at_ar"))
    if checked is not None:
        summary.update(checked_at_utc=checked.astimezone(timezone.utc).isoformat(),
                       checked_at_ar=checked.astimezone(TZ).isoformat())
    t10 = gate.get("t10_state")
    if isinstance(t10, str) and t10 in IOL_T10_STATES:
        summary["t10_state"] = t10
    checks = result.get("checks")
    timers = checks.get("required_rc6_timers") if isinstance(checks, dict) else None
    if isinstance(timers, dict) and timers.get("reason") == "T10_TIMER_NOT_READY":
        summary["t10_timer_state"] = "T10_TIMER_NOT_READY"
    return summary


def recover_failed_close(expected, *, root=Path("/opt/porota-trading"), identity=None):
    """Explicit controller repair. Never invoked by a timer or by installation."""
    identity = identity or Identity.current()
    require(isinstance(expected, str) and re.fullmatch("[0-9a-f]{64}", expected), "SCHEDULER_UNIT_SCOPE")
    with scheduler_lock(identity), user_lock(identity.state / "postclose-recovery.lock"):
        manager, current, _ = verified_host(root, identity)
        before = database_snapshot(root / DB_RELATIVE)
        require(before == current.get("database") and current.get("market_provider") == "IOL_REST"
                and (current.get("health") or {}).get("orders_guard") == "BLOCKED",
                "PAPER_RELEASE_DATABASE_IDENTITY_UNVERIFIED")
        role, commands = DOCKER_JOBS[POSTCLOSE]
        archive = ("python", "-B", "-m", "rc6_postclose_recovery", "--archive-failed", expected)
        execute_commands(manager, current, role, (archive, *commands), timeout=150)
        require(database_snapshot(root / DB_RELATIVE) == before, "PAPER_RELEASE_DATABASE_IDENTITY_CHANGED")
        result = publish_validation(manager, current, root, identity, recovery=expected)
        require(result.get("result") in {"PUBLISHED", "UNCHANGED"} and result.get("records") == 12,
                "VALIDATION_PUBLICATION_UNVERIFIED")
        return {"state": result["result"], "session_date": result["session_date"], "records": result["records"],
                "failed_sha256": expected, "source_sha": current["source_sha"], "on_time": False}


def publish_validation(manager, current, root, identity, *, recovery=None, postclose_deadline=None):
    """Pass the already verified rootless identity to the fixed container command."""
    health = current.get("health") or {}
    controller = current.get("controller") or {}
    proof = {
        "source": PROOF_SOURCE, "observed_at": datetime.now(timezone.utc).isoformat(),
        "candidate_sha": current.get("source_sha"), "candidate_tree_sha": current.get("source_tree"),
        "deployment_sha": current.get("deployment_sha"), "image_id": current.get("image_id"),
        "download_receipt_sha256": current.get("download_receipt_sha256"),
        "orders_guard": health.get("orders_guard"), "rootless_pair": True,
        "startup_verified": (health.get("observer") == "running" and health.get("dashboard") == "healthy"
                             and controller.get("status") == "READY"
                             and controller.get("source_sha") == current.get("source_sha")
                             and controller.get("source_tree") == current.get("source_tree")),
        "data_free_bytes": disk_usage(root / "data").free,
        "docker_free_bytes": disk_usage(identity.store).free,
    }
    cid = current["roles"]["dashboard"]
    extra = ("--recover-failed-close", recovery) if recovery is not None else ()
    command = ("python", "-B", "/app/rc6_validation_publish.py",
               "--runtime-proof", json.dumps(proof, separators=(",", ":")), *extra)
    if postclose_deadline is not None:
        raw = postclose_call(manager, current, "dashboard", command, postclose_deadline, maximum=60)
    else:
        raw = manager.docker.call("container", "exec", cid, *command, timeout=60)
    receipt = json.loads(raw)
    state = receipt.get("state")
    require(state in {"PUBLISHED", "UNCHANGED", "NOT_DUE"}, "VALIDATION_PUBLICATION_UNVERIFIED")
    entry = {"role": "dashboard", "cid": cid, "command": "validation_publish", "exit_code": 0,
             "result": state}
    if state != "NOT_DUE":
        day, records = receipt.get("session_date"), receipt.get("records")
        require(isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
                and type(records) is int and records > 0, "VALIDATION_PUBLICATION_UNVERIFIED")
        entry.update(session_date=day, records=records)
    return entry


def _observer_iol_job(manager, current, arguments, *, timeout):
    require(manager.check_role(current, "observer")["State"].get("Running") is True,
            "SCHEDULER_RUNTIME_STOPPED")
    # Docker CLI expiry says nothing about the lifetime of a daemon-side exec.
    # Charge startup to the same budget, even if delivery to the child is late.
    dispatch = ()
    if "--oauth-health" not in arguments:
        started = monotonic_ns()
        dispatch = ("--env", f"POROTA_IOL_COLLECTOR_DISPATCH={started},{timeout}")
    child = manager.docker.command_result("container", "exec",
        "--env", "POROTA_IOL_SHADOW_MODE=OBSERVE_ONLY",
        "--env", "POROTA_IOL_SHADOW_SCOPE=AUDIT_ALL",
        "--env", "POROTA_IOL_SHADOW_ROOT=/app/data/market",
        "--env", "POROTA_IOL_OPERATIONAL_DB=/app/data/paper_v17/observer_v17.db",
        *dispatch,
        current["roles"]["observer"], "python", "-B", "-m", "scripts.rc6_iol_shadow_collect",
        *arguments, timeout=timeout)
    if dispatch and monotonic_ns() >= started + timeout * 1_000_000_000:
        # Never publish a successful receipt delivered beyond its deadline.
        return subprocess.CompletedProcess((), 124, stdout="")
    return child


def fund_collection_receipt(raw):
    lines = [line for line in (raw or "").splitlines() if line.startswith("IOL_FUND_COLLECTION=")]
    require(len(lines) == 1 and len(lines[0]) <= 2048, "FCI_RELEASE_SOURCE_REFRESH_UNVERIFIED")
    parts = [part.split("=", 1) for part in lines[0].split()]
    require(all(len(part) == 2 for part in parts) and len({part[0] for part in parts}) == len(parts),
            "FCI_RELEASE_SOURCE_REFRESH_UNVERIFIED")
    row = dict(parts)
    require(set(row) == {"IOL_FUND_COLLECTION", "CALLS", "OAUTH", "STEPS", "OBSERVED", "UNAVAILABLE",
                         "NAV_VALUES", "REMAINING", "REASON", "CHECKED_AT"}
            and row["IOL_FUND_COLLECTION"] in {"UPDATED", "NOT_DUE", "DEFERRED", "UNAVAILABLE"}
            and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", row["REASON"])
            and instant(row["CHECKED_AT"]) is not None, "FCI_RELEASE_SOURCE_REFRESH_UNVERIFIED")
    result = {"schema": "rc6.fci.release-source-query.v1", "source": "IOL_REST",
              "state": row["IOL_FUND_COLLECTION"], "reason": row["REASON"], "checked_at": row["CHECKED_AT"]}
    for field, name in (("CALLS", "wire_calls"), ("OAUTH", "oauth_calls"), ("STEPS", "steps"),
                        ("OBSERVED", "observed"), ("UNAVAILABLE", "unavailable"), ("NAV_VALUES", "nav_values"),
                        ("REMAINING", "remaining")):
        value = row[field]
        require(re.fullmatch(r"[0-9]{1,8}", value) or field in {"CALLS", "OAUTH"} and value == "NO_VERIFICADO",
                "FCI_RELEASE_SOURCE_COUNTER_UNVERIFIED")
        result[name] = None if value == "NO_VERIFICADO" else int(value)
    require(result["remaining"] in (0, 1) and 0 <= result["observed"] + result["unavailable"] <= result["steps"] <= 64
            and (result["state"] != "UPDATED" or result["observed"] > 0)
            and (result["state"] != "NOT_DUE" or result["steps"] == 0), "FCI_RELEASE_SOURCE_COUNTER_UNVERIFIED")
    return result


def _learning_component_valid(key, value):
    if not isinstance(value, dict) or not isinstance(value.get("state"), str):
        return False
    if key == "counterfactual":
        # Exact release-hook scope (not a closure completion receipt). Keep
        # booleans/integers distinct and reject invented counts/publications.
        return (set(value) == {"state", "reason", "calendar_phase_due", "calendar_phase_reason",
                                "latest_complete_session", "canonical_window_start", "mode", "real_orders_sent",
                                "source_freshness_renewed", "analysis_performed"}
                and value["state"] == "DEFERRED_NOT_DUE"
                and value["reason"] == "CANONICAL_POSTCLOSE_OWNER_ONLY"
                and type(value["calendar_phase_due"]) is bool
                and value["source_freshness_renewed"] is False and value["analysis_performed"] is False
                and value["mode"] == "PRODUCTION_PAPER"
                and type(value["real_orders_sent"]) is int and value["real_orders_sent"] == 0)
    if key == "monthly":
        if value.get("state") not in {"COMPLETE", "DEFERRED_ACTIVE_SESSION", "NOT_APPLICABLE"}:
            return False
        if value["state"] == "DEFERRED_ACTIVE_SESSION" and value.get("reason") != "RUNTIME_SESSION_NOT_CLOSED":
            return False
        return not (value["state"] == "COMPLETE" and
                    (not isinstance(value.get("revisions"), dict) or
                     any(type(number) is not int or number < 1 for number in value["revisions"].values())))
    if key in {"paper_retrospective", "scalping"}:
        states = {"COMPLETE"} if key == "paper_retrospective" else {"OBSERVED", "PARTIAL"}
        return (value.get("state") in states and isinstance(value.get("counts"), dict) and
                all(number is None or type(number) is int and number >= 0 for number in value["counts"].values()))
    fci = value
    names = ("native_assets", "nav_histories", "dated_terms_ready", "required_nav_ready")
    if (not isinstance(fci, dict) or not all(name in fci for name in names)
            or fci.get("state") not in {"OBSERVED", "UNAVAILABLE", "NO_VERIFICADO"}
            or not all(number is None or type(number) is int and number >= 0 for number in (fci[name] for name in names))):
        return False
    if fci["state"] == "NO_VERIFICADO":
        return all(fci[name] is None for name in names) and fci.get("availability") == "UNAVAILABLE"
    return (all(type(fci[name]) is int for name in names)
            and fci["required_nav_ready"] <= fci["nav_histories"] <= fci["native_assets"]
            and fci["dated_terms_ready"] <= fci["native_assets"]
            and fci.get("availability") == ("AVAILABLE" if fci["required_nav_ready"] else "UNAVAILABLE")
            and (fci["native_assets"] > 0 if fci["state"] == "OBSERVED" else fci["native_assets"] == 0))


def learning_release_receipt_checks(details, source_sha):
    """Name the existing acceptance predicates without changing their meaning."""
    row = details if isinstance(details, dict) else {}
    checks = {
        "object": isinstance(details, dict), "schema": row.get("schema") == "rc6.learning-release-refresh.v1",
        "source": row.get("source") == "RC6_RELEASE_EVIDENCE", "release_sha": row.get("release_sha") == source_sha,
        "state": isinstance(row.get("state"), str) and row["state"] in {"COMPLETE", "PARTIAL_SCOPE"},
        "result": row.get("result") == "REFRESHED",
        "exit_code": type(row.get("exit_code")) is int and row["exit_code"] == 0,
        "real_orders_sent": type(row.get("real_orders_sent")) is int and row["real_orders_sent"] == 0,
        "known_at": instant(row.get("known_at")) is not None,
    }
    checks.update({key: _learning_component_valid(key, row.get(key)) for key in LEARNING_COMPONENTS})
    if checks["counterfactual"]:
        from scripts.rc6_source_cycle_dispatch import counterfactual_release_deferral
        try:
            expected = counterfactual_release_deferral(instant(row.get("known_at")))
            checks["counterfactual"] = (row.get("state") == "PARTIAL_SCOPE"
                                        and row.get("session") == expected["latest_complete_session"]
                                        and row["counterfactual"] == expected)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            checks["counterfactual"] = False
    return checks


def learning_release_receipt_valid(details, source_sha):
    """A refreshed hook is technical evidence; per-source availability stays explicit."""
    return all(learning_release_receipt_checks(details, source_sha).values())


def _learning_child(raw):
    """Decode one bounded child reply; return public parser status, never text."""
    if not isinstance(raw, str):
        return None, "UNAVAILABLE", None
    if len(raw) > LEARNING_CHILD_MAX_BYTES:
        return None, "OVERSIZE", None
    try:
        encoded = raw.encode("utf-8")
    except UnicodeError:
        return None, "INVALID_JSON", None
    if len(encoded) > LEARNING_CHILD_MAX_BYTES:
        return None, "OVERSIZE", encoded
    def distinct(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("DUPLICATE_KEY")
            result[key] = value
        return result
    def reject(_):
        raise ValueError("NONFINITE")
    def number(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("NONFINITE")
        return result
    try:
        value = json.loads(encoded, object_pairs_hook=distinct, parse_constant=reject, parse_float=number)
    except (ValueError, RecursionError) as exc:
        reason = str(exc) if str(exc) in {"DUPLICATE_KEY", "NONFINITE"} else "INVALID_JSON"
        return None, reason, encoded
    return (value, "DECODED", encoded) if type(value) is dict else (None, "NOT_OBJECT", encoded)


def _learning_integer(value, *, signed=False):
    return type(value) is int and (-255 if signed else 0) <= value <= (255 if signed else 2**63 - 1)


def _learning_clock(value):
    parsed = instant(value) if isinstance(value, str) and len(value) <= 80 else None
    return parsed.astimezone(timezone.utc).isoformat() if parsed is not None else None


def _learning_reason(value):
    return value if isinstance(value, str) and value in LEARNING_REASON_CODES else (
        None if value is None else "UNCLASSIFIED_COMPONENT_REASON")


def _learning_component_summary(key, value):
    row = value if isinstance(value, dict) else {}
    state = row.get("state")
    phase = row.get("failure_phase")
    result = {"state": state if isinstance(state, str) and state in LEARNING_STATES else "NO_VERIFICADO",
              "state_recognized": isinstance(state, str) and state in LEARNING_STATES,
              "reason": _learning_reason(row.get("reason")), "counts": {}, "invalid_counters": [], "coverage": {},
              "failure_phase": (phase if isinstance(phase, str)
                                and phase in LEARNING_FAILURE_PHASES.get(key, ()) else None)}
    counts = row.get("counts") if isinstance(row.get("counts"), dict) else row
    for name in LEARNING_COUNTERS[key]:
        if name not in counts:
            continue
        value = counts[name]
        if value is None or _learning_integer(value):
            result["counts"][name] = value
        else:
            result["invalid_counters"].append(name)
    coverage = row.get("coverage") if isinstance(row.get("coverage"), dict) else {}
    for name in LEARNING_COVERAGE_BOOLS:
        if type(coverage.get(name)) is bool:
            result["coverage"][name] = coverage[name]
    for name in LEARNING_COVERAGE_INTS:
        if _learning_integer(coverage.get(name)):
            result["coverage"][name] = coverage[name]
    continuation = coverage.get("continuation")
    if isinstance(continuation, dict):
        for name in ("run_id", "candidate_cursor", "cycle_cursor"):
            if _learning_integer(continuation.get(name)):
                result["coverage"]["continuation_" + name] = continuation[name]
        if isinstance(continuation.get("stage"), str) and continuation["stage"] in {"CYCLES", "CANDIDATES", "DONE", "MISSING"}:
            result["coverage"]["continuation_stage"] = continuation["stage"]
    return result


def learning_failure_diagnostic(current, learned, details, decode_state, encoded):
    """Keep the failed component and exact fixed guard through the host relay."""
    row = details if isinstance(details, dict) else {}
    checks = {"child_exit": type(learned.returncode) is int and learned.returncode == 0,
              "receipt_decode": decode_state == "DECODED", **learning_release_receipt_checks(details, current["source_sha"])}
    observed_sha = row.get("release_sha")
    state, result = row.get("state"), row.get("result")
    return {"schema": LEARNING_FAILURE_SCHEMA, "source": "RC6_RELEASE_EVIDENCE",
            **{name: current.get(name) for name in ("source_sha", "source_tree", "image_id", "attempt")},
            "child_exit_code": learned.returncode if _learning_integer(learned.returncode, signed=True) else None,
            "child_stdout_bytes": len(encoded) if encoded is not None else None,
            "child_stdout_sha256": sha256(encoded).hexdigest() if encoded is not None else None,
            "decode_state": decode_state, "known_at": _learning_clock(row.get("known_at")),
            "receipt_source_sha": observed_sha if isinstance(observed_sha, str) and re.fullmatch(r"[0-9a-f]{40}", observed_sha) else None,
            "receipt_state": state if isinstance(state, str) and state in LEARNING_STATES else None,
            "receipt_result": result if isinstance(result, str) and result in LEARNING_RESULTS else None,
            "receipt_exit_code": row["exit_code"] if _learning_integer(row.get("exit_code"), signed=True) else None,
            "receipt_real_orders_sent": row["real_orders_sent"] if _learning_integer(row.get("real_orders_sent")) else None,
            "reason": _learning_reason(row.get("reason")), "checks": checks,
            "failed_checks": sorted(name for name, valid in checks.items() if not valid),
            "components": {key: _learning_component_summary(key, row.get(key)) for key in LEARNING_COMPONENTS}}


def _learning_failure_receipt_valid(value, release):
    """Independent bounded contract used again by the Actions host reader."""
    keys = {"schema", "source", "source_sha", "source_tree", "image_id", "attempt", "child_exit_code",
            "child_stdout_bytes", "child_stdout_sha256", "decode_state", "known_at", "receipt_source_sha",
            "receipt_state", "receipt_result", "receipt_exit_code", "receipt_real_orders_sent", "reason", "checks", "failed_checks", "components"}
    if not isinstance(value, dict) or set(value) != keys:
        return False
    try:
        encoded = json.dumps(value, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        return False
    if (len(encoded) > LEARNING_FAILURE_MAX_BYTES or value["schema"] != LEARNING_FAILURE_SCHEMA
            or value["source"] != "RC6_RELEASE_EVIDENCE" or any(value[name] != release.get(name)
               for name in ("source_sha", "source_tree", "image_id"))):
        return False
    if release.get("attempt") is not None and value["attempt"] != release["attempt"]:
        return False
    for name, pattern in (("source_sha", r"[0-9a-f]{40}"), ("source_tree", r"[0-9a-f]{40}"),
                          ("image_id", r"sha256:[0-9a-f]{64}"), ("attempt", r"[0-9]{1,20}-[0-9]{1,6}"),
                          ("receipt_source_sha", r"[0-9a-f]{40}"), ("child_stdout_sha256", r"[0-9a-f]{64}")):
        raw = value[name]
        if raw is None and name in {"attempt", "receipt_source_sha", "child_stdout_sha256"}:
            continue
        if not isinstance(raw, str) or not re.fullmatch(pattern, raw):
            return False
    if any(value[name] is not None and not _learning_integer(value[name], signed=True)
           for name in ("child_exit_code", "receipt_exit_code")):
        return False
    if value["receipt_real_orders_sent"] is not None and not _learning_integer(value["receipt_real_orders_sent"]):
        return False
    size = value["child_stdout_bytes"]
    if (size is not None and (not _learning_integer(size) or size > 4 * LEARNING_CHILD_MAX_BYTES)
            or (size is None) != (value["child_stdout_sha256"] is None)
            or not isinstance(value["decode_state"], str) or value["decode_state"] not in LEARNING_DECODE_STATES
            or value["known_at"] is not None and _learning_clock(value["known_at"]) != value["known_at"]
            or value["receipt_state"] is not None and value["receipt_state"] not in LEARNING_STATES
            or value["receipt_result"] is not None and value["receipt_result"] not in LEARNING_RESULTS
            or value["reason"] is not None and value["reason"] not in LEARNING_REASON_CODES):
        return False
    checks = value["checks"]
    expected = {"child_exit", "receipt_decode", *learning_release_receipt_checks(None, release["source_sha"])}
    if (not isinstance(checks, dict) or set(checks) != expected or any(type(v) is not bool for v in checks.values())
            or value["failed_checks"] != sorted(name for name, valid in checks.items() if not valid) or not value["failed_checks"]):
        return False
    components = value["components"]
    if not isinstance(components, dict) or set(components) != set(LEARNING_COMPONENTS):
        return False
    for key, row in components.items():
        if (not isinstance(row, dict) or set(row) != {"state", "state_recognized", "reason", "counts", "invalid_counters", "coverage", "failure_phase"}
                or not isinstance(row["state"], str) or row["state"] not in LEARNING_STATES
                or type(row["state_recognized"]) is not bool
                or row["reason"] is not None and row["reason"] not in LEARNING_REASON_CODES):
            return False
        if row["failure_phase"] is not None and (not isinstance(row["failure_phase"], str)
                or row["failure_phase"] not in LEARNING_FAILURE_PHASES.get(key, ())):
            return False
        counts, invalid, coverage = row["counts"], row["invalid_counters"], row["coverage"]
        if (not isinstance(counts, dict) or not set(counts) <= set(LEARNING_COUNTERS[key])
                or any(v is not None and not _learning_integer(v) for v in counts.values())
                or not isinstance(invalid, list) or len(invalid) != len(set(invalid))
                or any(not isinstance(v, str) or v not in LEARNING_COUNTERS[key] for v in invalid)
                or not isinstance(coverage, dict) or not set(coverage) <= LEARNING_COVERAGE_BOOLS | LEARNING_COVERAGE_INTS | {"continuation_stage"}):
            return False
        for name, raw in coverage.items():
            if (name in LEARNING_COVERAGE_BOOLS and type(raw) is not bool
                    or name in LEARNING_COVERAGE_INTS and not _learning_integer(raw)
                    or name == "continuation_stage" and raw not in {"CYCLES", "CANDIDATES", "DONE", "MISSING"}):
                return False
    return True


def learning_failure_receipt_valid(value, release):
    try:
        return _learning_failure_receipt_valid(value, release)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return False


def native_eod_receipt(raw, source_sha):
    # The old 8 KiB summary lacked per-family HTTP, retry and rollover counts.
    # Reserve at most a quarter of the bounded 128 KiB host receipt for EOD.
    require(isinstance(raw, str) and len(raw.encode()) <= 32768, "NATIVE_EOD_RELEASE_RECEIPT_OVERSIZE")
    result = json.loads(raw)
    require(isinstance(result, dict) and result.get("schema") == "rc6.iol.daily-eod.receipt.v1"
            and result.get("source") == "IOL_REST" and result.get("scope") == "NATIVE_IOL_SYMBOL_MARKET_DAILY"
            and result.get("state") in {"DEFERRED", "NO_VERIFICADO", "NATIVE_BARS_OBSERVED"}, "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
    if result["state"] == "DEFERRED":
        fields = {"schema", "source", "scope", "state", "reason", "attempted_this_run"}
        require(type(result.get("attempted_this_run")) is int and result["attempted_this_run"] == 0,
                "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
        if result.get("reason") == "SHARED_COOLDOWN":
            # Validate at the recorded observation time, including on later
            # evidence reads. A prior release can attest only the pause.
            fields.update({"source_sha", "prior_source_sha", "prior_receipt_sha256", "http_status",
                           "prior_known_at", "observed_at", "resume_after"})
            prior, observed, until = (instant(result.get(k)) for k in ("prior_known_at", "observed_at", "resume_after"))
            require(set(result) == fields and result["source_sha"] == source_sha
                    and all(isinstance(result[k], str) and re.fullmatch("[0-9a-f]{40}", result[k])
                            for k in ("source_sha", "prior_source_sha"))
                    and isinstance(result["prior_receipt_sha256"], str)
                    and re.fullmatch("[0-9a-f]{64}", result["prior_receipt_sha256"])
                    and type(result["http_status"]) is int and result["http_status"] in (401, 403, 429)
                    and prior and observed and until and prior <= observed < until
                    and (until - prior).total_seconds() <= 86400, "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
        else:
            require(set(result) == fields and result["reason"] == "IOL_EOD_PRODUCER_BUSY",
                    "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
    else:
        required, verified = result.get("required_native_series"), result.get("verified_native_series")
        require(result.get("source_sha") == source_sha and type(required) is int and type(verified) is int
                and 0 <= verified <= required and result.get("coverage_state") ==
                ("COMPLETE" if verified and verified == required else "PARTIAL")
                and result["state"] == ("NATIVE_BARS_OBSERVED" if verified else "NO_VERIFICADO")
                and result.get("paper_entry_authority") is False and result.get("density_authority") is False
                and result.get("all_families_approved") is False, "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
        require(not {"targets", "entries", "catalog_progress", "catalog_cursor", "paper_dataset_id"} & result.keys(),
                "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
        ext = result.get("catalog_extension")
        if isinstance(ext, dict) and ext.get("state") == "OBSERVED":
            groups = ext.get("by_family")
            require(isinstance(groups, dict), "NATIVE_EOD_FAMILIES_UNVERIFIED")
            fields = ("series", "observed", "held", "deferred", "unqueried", "retry_due", "retry_wait")
            for row in (ext, *groups.values()):
                require(isinstance(row, dict) and all(type(row.get(k)) is int and row[k] >= 0 for k in fields)
                        and row["series"] == sum(row[k] for k in fields[1:5])
                        and row["held"] + row["deferred"] == row["retry_due"] + row["retry_wait"],
                        "NATIVE_EOD_FAMILY_PARTITION_INVALID")
            require(all(ext[k] == sum(row[k] for row in groups.values()) for k in fields),
                    "NATIVE_EOD_FAMILY_TOTAL_INVALID")
    return result


def release_evidence_valid(value, source_sha):
    details = value.get("details") if isinstance(value, dict) else None
    funds = value.get("fund_collection_receipt") if isinstance(value, dict) else None
    if not learning_release_receipt_valid(details, source_sha) or not isinstance(funds, dict):
        return False
    if (funds.get("schema") != "rc6.fci.release-source-query.v1" or funds.get("source") != "IOL_REST"
            or funds.get("state") != value.get("fund_collection")
            or funds.get("state") not in {"UPDATED", "NOT_DUE", "DEFERRED", "UNAVAILABLE"}):
        return False
    try:
        native_eod_receipt(json.dumps(details.get("native_eod")), source_sha)
    except (ValueError, TypeError, Hold):
        return False
    return True


def run_release_evidence(*, root=Path("/opt/porota-trading"), identity=None):
    """Initialize the release's existing evidence producers once after deploy.

    Source refresh obeys the shared read-only Gateway budget. Historical
    decisions keep their original clocks; new publications use the actual
    installation clock. This command installs no timer or background worker.
    """
    from scripts.rc6_source_cycle_dispatch import RELEASE_LOCK_WAIT_SECONDS, SourceCycleBlocked, source_cycle_lock

    identity = identity or Identity.current()
    with scheduler_lock(identity):
        manager, current, _ = verified_host(root, identity)
        require(current.get("market_provider") == "IOL_REST", "IOL_RELEASE_PROVIDER_REQUIRED")
        before = database_snapshot(root / DB_RELATIVE)
        require(before == current.get("database"), "PAPER_RELEASE_DATABASE_IDENTITY_UNVERIFIED")
        # Share the regular source-cycle lock: the current minute's existing
        # timer cannot overwrite a newer fund map during initialization.
        try:
            with source_cycle_lock(identity.state / "iol-source-cycle.lock", wait_seconds=RELEASE_LOCK_WAIT_SECONDS):
                child = _observer_iol_job(manager, current,
                                          ("--funds-only", "--max-fund-steps", "64"), timeout=300)
        except SourceCycleBlocked as exc:
            reason = "OWNER_BUSY" if str(exc) == "SOURCE_CYCLE_LOCK_BUSY" else "LOCK_UNSAFE"
            raise Hold(reason) from exc
        require(child.returncode == 0, "FCI_RELEASE_SOURCE_REFRESH_FAILED")
        funds = fund_collection_receipt(child.stdout)
        native = manager.docker.command_result("container", "exec", current["roles"]["observer"],
                     "python", "-B", "/app/rc6_iol_daily_eod.py", timeout=30)
        require(native.returncode == 0, "NATIVE_EOD_RELEASE_REFRESH_FAILED")
        native_eod = native_eod_receipt(native.stdout, current["source_sha"])
        # Technical M0/M1 evidence does not depend on P7/P8 reconstruction.
        # Publish the same existing daily producer even when learning later
        # fails; that failure still blocks the integral release acceptance.
        require(database_snapshot(root / DB_RELATIVE) == before, "PAPER_RELEASE_DATABASE_IDENTITY_CHANGED")
        execute_commands(manager, current, "dashboard",
                         (("python", "-B", "/app/az_maintenance_job.py", "validation_projection"),), timeout=90)
        learned = manager.docker.command_result("container", "exec", current["roles"]["observer"],
                    "python", "-B", "-m", "scripts.rc6_learning_release_refresh", timeout=150)
        details, decode_state, encoded = _learning_child(learned.stdout)
        if (decode_state != "DECODED" or type(learned.returncode) is not int or learned.returncode != 0
                or not learning_release_receipt_valid(details, current["source_sha"])):
            reason = ("LEARNING_RELEASE_RECEIPT_OVERSIZE" if decode_state == "OVERSIZE" else
                      "LEARNING_RELEASE_RECEIPT_INVALID" if decode_state != "DECODED" else
                      "LEARNING_RELEASE_REFRESH_INCOMPLETE")
            diagnostic = learning_failure_diagnostic(current, learned, details, decode_state, encoded)
            require(learning_failure_receipt_valid(diagnostic, current), "LEARNING_FAILURE_DIAGNOSTIC_INVALID")
            raise LearningReleaseFailure(reason, diagnostic)
        details["native_eod"] = native_eod
        require(database_snapshot(root / DB_RELATIVE) == before, "PAPER_RELEASE_DATABASE_IDENTITY_CHANGED")
        return {"schema": "porota.rootless.job.v1", "state": "EXECUTED",
                "source_sha": current["source_sha"], "source_tree": current["source_tree"],
                "image_id": current["image_id"], "attempt": current["attempt"], "real_orders_sent": 0,
                "commands": [{"source": "RC6_RELEASE_EVIDENCE", "result": "REFRESHED", "exit_code": 0,
                              "fund_collection": funds["state"], "fund_collection_receipt": funds,
                              "details": details}], "exit_code": 0}


def refresh_pending_fund_nav(manager, current, root, identity, *, now):
    from rc6_iol_family_reference import fund_daily_read_due
    from scripts.rc6_source_cycle_dispatch import SourceCycleBlocked, phase_status, source_cycle_lock

    if phase_status(now, "open")[0] or phase_status(now, "late_source")[0]:
        return None  # The ordinary collector owns the active market window.
    plan = fund_daily_read_due(root=root / "data/market", db_path=str(root / DB_RELATIVE),
                               now=now, pending_only=True)
    if not plan["due"]:
        if plan.get("status") == "BLOCKED":
            return {"state": "DEFERRED", "reason": plan["reason"]}
        return None
    try:
        with source_cycle_lock(identity.state / "iol-source-cycle.lock"):
            child = _observer_iol_job(manager, current,
                ("--funds-only", "--pending-funds-only", "--max-fund-steps", "8"), timeout=45)
    except SourceCycleBlocked:
        return {"state": "DEFERRED", "reason": "FCI_SOURCE_CYCLE_LOCK_UNAVAILABLE"}
    except subprocess.TimeoutExpired:
        return {"state": "DEFERRED", "reason": "FCI_OBLIGATION_REFRESH_TIMEOUT"}
    if child.returncode != 0:
        return {"state": "UNAVAILABLE", "reason": "FCI_OBLIGATION_REFRESH_FAILED"}
    try:
        return fund_collection_receipt(child.stdout)
    except Hold:
        return {"state": "UNAVAILABLE", "reason": "FCI_OBLIGATION_REFRESH_RECEIPT_INVALID"}


def run_reference_renewal(root, identity, current, *, now, started_at, run=subprocess.run):
    """One public reference-only claim in the existing health timer budget."""
    from scripts.rc6_reference_renewal import SCHEMA, SOURCES, STATUS, in_window
    from scripts.rc6_source_cycle_dispatch import SourceCycleBlocked, source_cycle_lock

    if not in_window(now):
        return None
    def deferred(reason):
        return {"schema": SCHEMA, "status": "UNAVAILABLE", "reason": reason,
                "reference_only": True, "entry_authority": False, "real_orders_sent": 0}

    # Leave the original health/revalidation deadline and termination margin
    # intact. Never invoke another task once that shared service is exhausted.
    if monotonic() - started_at > IOL_JOB_TIMEOUT_SECONDS[IOL_HEALTH] - IOL_JOB_MARGIN_SECONDS - 8:
        return deferred("REFERENCE_HEALTH_BUDGET")
    try:
        with source_cycle_lock(identity.state / "iol-source-cycle.lock"):
            require(database_snapshot(root / DB_RELATIVE) == current.get("database"),
                    "REFERENCE_RELEASE_DATABASE_IDENTITY_CHANGED")
            source = source_directory(identity, current)
            child = run(("/usr/bin/python3", "-B", "-m", "scripts.rc6_reference_renewal",
                         "--root", str(root / "data/market"), "--at", now.isoformat()),
                        cwd=source,
                        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(source),
                             "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"},
                        timeout=6, check=False, capture_output=True, text=True)
    except SourceCycleBlocked:
        return deferred("REFERENCE_SOURCE_LOCK_UNAVAILABLE")
    except (OSError, Hold, subprocess.TimeoutExpired):
        return deferred("REFERENCE_CAPTURE_UNAVAILABLE")
    prefix = "RC6_REFERENCE_RENEWAL="
    if (child.returncode != 0 or not isinstance(child.stdout, str)
            or len(child.stdout) > 2048 or not child.stdout.startswith(prefix)):
        return deferred("REFERENCE_RECEIPT_UNVERIFIED")
    try:
        receipt = json.loads(child.stdout[len(prefix):])
        if (not isinstance(receipt, dict) or set(receipt) != {
                "schema", "status", "source", "target", "sha256", "reference_only",
                "entry_authority", "real_orders_sent"}
                or receipt["schema"] != SCHEMA or receipt["status"] not in STATUS
                or receipt["source"] not in (None, *SOURCES)
                or type(receipt["target"]) not in (type(None), int, str)
                or (receipt["sha256"] is not None and not re.fullmatch(r"[a-f0-9]{64}", receipt["sha256"]))
                or receipt["entry_authority"] is not False or receipt["reference_only"] is not True
                or type(receipt["real_orders_sent"]) is not int or receipt["real_orders_sent"] != 0):
            return deferred("REFERENCE_RECEIPT_UNVERIFIED")
    except (ValueError, TypeError, RecursionError):
        return deferred("REFERENCE_RECEIPT_UNVERIFIED")
    return receipt


def run_iol_job(unit, root, identity, current, *, manager, verify_rest=False, run=subprocess.run):
    from iol_rest_readonly_rc6 import SOURCE
    from scripts.rc6_source_cycle_dispatch import run_cycle

    db = root / DB_RELATIVE
    sealed_db = current.get("database")
    require(sealed_db == database_snapshot(db), "IOL_RELEASE_DATABASE_IDENTITY_UNVERIFIED")
    if unit == IOL_COLLECTOR:
        env = {**identity.environment(), "POROTA_IOL_SHADOW_MODE": "OBSERVE_ONLY",
               "POROTA_IOL_SHADOW_SCOPE": "AUDIT_ALL", "POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": str(source_directory(identity, current))}
        cycle = run_cycle(db=db, market_root=root / "data/market", lock=identity.state / "iol-source-cycle.lock",
                          release_database=sealed_db, environment=env, runner=run,
                          iol_runner=lambda *, timeout: _observer_iol_job(manager, current, (), timeout=timeout),
                          funds_runner=lambda *, timeout: _observer_iol_job(manager, current, ("--funds-only",), timeout=timeout))
        code = 0 if cycle["status"] in {"NOT_DUE", "COMPLETE"} else 2
        return {"source": SOURCE, "source_cycle": cycle, "exit_code": code}

    args = ("--oauth-health", "--verify-rest") if verify_rest else ("--oauth-health",)
    try:
        child = _observer_iol_job(manager, current, args, timeout=15)
    except subprocess.TimeoutExpired:
        return {"source": SOURCE, "result": "IOL_GATEWAY_HEALTH_TIMEOUT", "exit_code": 2}
    try:
        payload = json.loads(child.stdout)
    except (ValueError, TypeError):
        payload = None
    expected = "REFERENCE_GD30_VERIFIED" if verify_rest else "AUTHENTICATED"
    if isinstance(payload, dict) and child.returncode == 0 and payload == {"result": expected}:
        return {"source": SOURCE, "result": expected, "exit_code": 0}
    reason = payload.get("result") if isinstance(payload, dict) else None
    status = payload.get("http_status") if isinstance(payload, dict) else None
    if child.returncode == 2 and isinstance(reason, str) and re.fullmatch(r"IOL_[A-Z0-9_]{1,100}", reason):
        return {"source": SOURCE, "result": reason,
                "http_status": status if type(status) is int and 100 <= status <= 599 else None, "exit_code": 2}
    return {"source": SOURCE, "result": "IOL_GATEWAY_HEALTH_RECEIPT_UNVERIFIED", "exit_code": 2}


def host_job_environment(root, identity, current, source):
    env = identity.environment()
    env.update({"POROTA_RUNTIME_BACKEND": "ROOTLESS", "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": str(source), "PAPER_V17_DB_PATH": str(root / DB_RELATIVE),
                "DOCKER_HOST": f"unix://{identity.socket}"})
    if current.get("market_provider") == "IOL_REST":
        env["POROTA_RC6_MARKET_PROVIDER"] = "IOL_REST"
    return env


def run_paper_revalidation(root, identity, current, run, *, timeout, automatic_deadline=None):
    try:
        with user_lock(identity.state / "paper-preopen-revalidation.lock"):
            # Check under the same lock as publication. An overlapping health
            # or collector tick must not replace a freshly recovered GO.
            if automatic_deadline is not None and not iol_recovery_due(
                    identity.operator, now=datetime.now(timezone.utc)):
                return None
            db = root / DB_RELATIVE
            require(database_snapshot(db) == current.get("database"), "PAPER_RELEASE_DATABASE_IDENTITY_UNVERIFIED")
            source = source_directory(identity, current)
            env = host_job_environment(root, identity, current, source)
            command = ("/usr/bin/python3", "-B", str(source / "rc6_preopen.py"),
                       "--revalidate-release", current["source_sha"])
            if automatic_deadline is not None:
                timeout = min(timeout, automatic_deadline - monotonic())
                if timeout <= 0:
                    return {"source": "PAPER_RELEASE_REVALIDATION", "result": "NO_GO_PAPER_SCALPING",
                            "reason": "PAPER_INTRADAY_REVALIDATION_TIMEOUT", "exit_code": 2}
            with tempfile.TemporaryFile(dir=identity.state) as output:
                result = run(command, cwd=root, env=env, check=False, stdout=output,
                             stderr=subprocess.DEVNULL, timeout=timeout)
                receipt = read_release_revalidation(output, result.returncode)
            require(database_snapshot(db) == current.get("database"), "PAPER_RELEASE_DATABASE_IDENTITY_CHANGED")
            return {**receipt, "source_sha": current["source_sha"], "source_tree": current["source_tree"],
                    "image_id": current["image_id"]}
    except Hold as error:
        if str(error) != "OWNER_BUSY":
            raise
        return {"source": "PAPER_RELEASE_REVALIDATION", "result": "NO_GO_PAPER_SCALPING",
                "reason": "PAPER_RELEASE_REVALIDATION_IN_PROGRESS", "exit_code": 2}


def run_job(unit, *, root=Path("/opt/porota-trading"), identity=None, verify_rest=False,
            revalidate_paper_gate=False, run=subprocess.run):
    started_at = monotonic()
    identity = identity or Identity.current()
    require(unit in ADAPTED_SERVICES | IOL_JOBS and (not verify_rest or unit == IOL_HEALTH)
            and (not revalidate_paper_gate or unit == PREOPEN), "SCHEDULER_UNIT_SCOPE")
    with scheduler_lock(identity):
        phase_denial = (scheduled_phase_denial(unit, datetime.now(timezone.utc))
                        if unit in SCHEDULED_PHASES else None)
        if phase_denial is not None:
            current, _ = read_release_state(identity)
            return {"schema": "porota.rootless.job.v1", "unit": unit,
                    "source_sha": current["source_sha"], "image_id": current["image_id"],
                    **phase_denial}
        if unit in {INTROSPECTION, PUBLISH}:
            phase = byma_paper_spot_phase(datetime.now(timezone.utc))
            if phase != "OPEN":
                current, _ = read_release_state(identity)
                return _closed_report_receipt(unit, current, phase)
        manager, current, _ = verified_host(root, identity)
        job_receipt = {"schema": "porota.rootless.job.v1", "unit": unit,
                       "source_sha": current["source_sha"], "image_id": current["image_id"]}
        preopen_failure = None
        paper_recovery = None
        if revalidate_paper_gate:
            commands_result = [run_paper_revalidation(root, identity, current, run, timeout=120)]
        elif unit == POSTCLOSE:
            deadline = postclose_deadline(started_at, datetime.now(timezone.utc))
            if deadline is None:
                return {**job_receipt, "state": "NOT_DUE", "reason": "POSTCLOSE_WINDOW_REQUIRED",
                        "real_orders_sent": 0, "exit_code": 0, "commands": []}
            commands_result, failure = execute_postclose(manager, current, root, identity, deadline)
            if failure is not None:
                return {**job_receipt, "state": "BLOQUEADO", "real_orders_sent": 0,
                        "exit_code": 1, "commands": commands_result, "postclose_failure": failure}
        elif unit in DOCKER_JOBS:
            role, commands = DOCKER_JOBS[unit]
            commands_result = execute_commands(manager, current, role, commands,
                timeout=900 if unit == "porota-full-db-integrity-rc6.service" else 600,
                classified_critical=unit == INTROSPECTION)
        elif unit in IOL_JOBS:
            result = run_iol_job(unit, root, identity, current, manager=manager, verify_rest=verify_rest, run=run)
            commands_result = [result]
            # Public evidence recovery remains independent of OAuth success.
            # Never runs in manual REST verification or after the morning
            # window; it cannot publish a calendar or native IOL admission.
            if unit == IOL_HEALTH and not verify_rest and current.get("market_provider") == "IOL_REST":
                reference = run_reference_renewal(root, identity, current,
                                                  now=datetime.now(timezone.utc),
                                                  started_at=started_at, run=run)
                if reference is not None:
                    job_receipt["public_reference_renewal"] = reference
            # A queued health RPC can miss its deadline while the owner
            # still has a valid session. Keep the failed receipt and exit
            # code. Only the independent, no-renew NAV job may then run.
            health_deadline = (result.get("result") == "IOL_GATEWAY_READ_DEADLINE"
                               and result.get("http_status") is None and result["exit_code"] == 2)
            if (unit == IOL_HEALTH and not verify_rest and (result["exit_code"] == 0 or health_deadline)
                    and current.get("market_provider") == "IOL_REST"):
                pending_funds = refresh_pending_fund_nav(manager, current, root, identity,
                                                         now=datetime.now(timezone.utc))
                if pending_funds is not None:
                    job_receipt["fci_pending_nav"] = pending_funds
            # At 10:30 the first health tick can precede the observer's first
            # RUNNING pulse. Recheck after a completed capture releases the
            # source lock, without waiting ten minutes for health. Neither
            # capture nor OAuth is admission authority. Only the installed
            # preopen probe can publish the separate live session receipt.
            if (not verify_rest and current.get("market_provider") == "IOL_REST"
                    and (unit == IOL_HEALTH or result["source_cycle"]["status"] == "COMPLETE")):
                deadline = started_at + IOL_JOB_TIMEOUT_SECONDS[unit] - IOL_JOB_MARGIN_SECONDS
                try:
                    paper_recovery = run_paper_revalidation(
                        root, identity, current, run, timeout=45 if unit == IOL_HEALTH else 15,
                        automatic_deadline=deadline)
                except subprocess.TimeoutExpired:
                    paper_recovery = {"source": "PAPER_RELEASE_REVALIDATION", "result": "NO_GO_PAPER_SCALPING",
                                      "reason": "PAPER_INTRADAY_REVALIDATION_TIMEOUT", "exit_code": 2}
        elif unit == INMARKET:
            sample_source = SAMPLE_SOURCE_BY_PROVIDER.get(current.get("market_provider", "PPI"))
            require(sample_source is not None, "INMARKET_MARKET_PROVIDER_UNVERIFIED")
            baseline_args = ()
            if sample_source == PPI_SAMPLE_SOURCE:
                baseline_path = identity.state / "inmarket-baseline-20260917"
                if not baseline_path.exists():
                    baseline_path = Path("/var/lib/porota/rc6-candle-inmarket-baseline-20260917")
                baseline = read_regular(baseline_path, 128).decode().strip()
                require(re.fullmatch(r"[0-9]{1,20}", baseline), "INMARKET_BASELINE_UNVERIFIED")
                baseline_args = ("--baseline-cursor", baseline)
            require(manager.check_role(current, "observer")["State"].get("Running") is True, "SCHEDULER_RUNTIME_STOPPED")
            cid = current["roles"]["observer"]
            child = manager.docker.command_result("container", "exec", cid, "python",
                "/app/scripts/rc6_candle_inmarket_evidence.py", *baseline_args, "--sample-source", sample_source,
                "--summary-path", "/app/data/validation/candle_inmarket_latest.json", "--journal-receipt", timeout=600)
            job_receipt["candle_evidence"] = read_candle_journal(child, sample_source)
            if child.returncode != 0:
                failure = docker_failure(("container", "exec"), "EXIT_NONZERO", child.returncode)
                return {**job_receipt, **failure_evidence(failure), "state": "BLOQUEADO", "exit_code": 1}
            commands_result = [{"role": "observer", "cid": cid, "command": "python", "exit_code": 0, "result": "EXIT_ZERO"}]
        else:
            source = source_directory(identity, current)
            env = host_job_environment(root, identity, current, source)
            if unit == PREOPEN:
                command = ("/usr/bin/python3", "-B", str(source / "rc6_preopen.py"), "--publish-paper-gate")
                # The child already emits a typed JSON receipt and exit 2 for RED.
                # Keep its complete output private; journal only allowlisted metadata.
                with tempfile.TemporaryFile(dir=identity.state) as output:
                    started = datetime.now(timezone.utc)
                    try:
                        result = run(command, cwd=root, env=env, check=False, stdout=output,
                                     stderr=subprocess.DEVNULL, timeout=600)
                    except subprocess.TimeoutExpired:
                        try:
                            persist_scheduled_t10(identity, current, started, None, 124)
                        except (OSError, Hold):
                            pass  # The diagnostic cannot change the admission result.
                        raise
                    child = _read_preopen_child(output)
                    try:
                        persist_scheduled_t10(identity, current, started, child, result.returncode)
                    except (OSError, Hold):
                        pass
                    if result.returncode != 0:
                        receipt = _preopen_red_summary(child) if result.returncode == 2 else None
                        signature = ("PREOPEN_RED_CHECKS" if receipt is not None else
                                     "PREOPEN_CHILD_RECEIPT_UNVERIFIED" if result.returncode == 2 else
                                     "PREOPEN_CHILD_EXIT_" + str(result.returncode)
                                     if type(result.returncode) is int and 1 <= result.returncode <= 255 else
                                     "PREOPEN_CHILD_EXIT_UNVERIFIED")
                        preopen_failure = {"failure_signature": signature,
                                           **(receipt or {"preopen_red_checks": []}),
                                           "child_exit_code": result.returncode if type(result.returncode) is int else None,
                                           "exit_code": 2 if result.returncode == 2 else 1}
                    else:
                        preopen_failure = None
            else:
                # Only this unchanged publisher uses bare 'docker'. The shim
                # accepts its exact local formatting/status commands above.
                env["PATH"] = str(identity.state / "bin") + ":" + env["PATH"]
                command = ("/bin/sh", str(source / "scripts/porota_publish_introspection_github_rc6.sh"))
                result = run(command, cwd=root, env=env, check=False, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=600)
                require(result.returncode == 0, "SCHEDULER_HOST_JOB_FAILED")
                preopen_failure = None
            commands_result = [{"executor": "HOST_SSH_UID",
                                "result": "EXIT_ZERO" if preopen_failure is None else "PREOPEN_FAILED"}]
        observed_database = database_snapshot(root / DB_RELATIVE)
        if unit in IOL_JOBS:
            require(observed_database == current.get("database"), "IOL_RELEASE_DATABASE_IDENTITY_CHANGED")
        if unit == PREOPEN and preopen_failure is not None:
            return {**job_receipt, "state": "BLOQUEADO", "real_orders_sent": 0, **preopen_failure}
        return {**job_receipt, "state": "EXECUTED", "real_orders_sent": 0, "commands": commands_result,
                **({"paper_recovery": paper_recovery} if paper_recovery is not None else {}),
                "exit_code": 2 if any(row.get("exit_code") == 2 for row in commands_result) else 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unit", choices=sorted(ADAPTED_SERVICES | IOL_JOBS))
    parser.add_argument("--verify-iol-rest", action="store_true")
    parser.add_argument("--revalidate-paper-gate", action="store_true")
    parser.add_argument("--docker-bridge", nargs=argparse.REMAINDER)
    parser.add_argument("--publish-runtime-evidence", action="store_true")
    parser.add_argument("--refresh-release-evidence", action="store_true")
    args = parser.parse_args(argv)
    try:
        identity = Identity.current()
        if args.refresh_release_evidence:
            require(args.unit is None and not args.verify_iol_rest and not args.revalidate_paper_gate
                    and not args.publish_runtime_evidence and args.docker_bridge is None, "SCHEDULER_UNIT_SCOPE")
            receipt = run_release_evidence(identity=identity)
            print(json.dumps(receipt, sort_keys=True))
            return receipt["exit_code"]
        if args.publish_runtime_evidence:
            require(args.unit is None and not args.verify_iol_rest and not args.revalidate_paper_gate
                    and args.docker_bridge is None,
                    "SCHEDULER_UNIT_SCOPE")
            receipt = publish_runtime_evidence(identity)
            if receipt is not None:
                print(json.dumps(receipt, sort_keys=True))
            return 0
        if args.docker_bridge is not None:
            require(not args.revalidate_paper_gate, "SCHEDULER_UNIT_SCOPE")
            command = publisher_command(args.docker_bridge)
            with scheduler_lock(identity):
                manager, current, _ = verified_host(Path("/opt/porota-trading"), identity)
                execute_commands(manager, current, "observer", (command,))
            return 0
        require(args.unit is not None, "SCHEDULER_UNIT_REQUIRED")
        result = run_job(args.unit, identity=identity, verify_rest=args.verify_iol_rest,
                         revalidate_paper_gate=args.revalidate_paper_gate)
        print(json.dumps(result, sort_keys=True))
        return result["exit_code"]
    except Exception as exc:
        evidence = failure_evidence(exc) if isinstance(exc, Hold) else {"failure_signature": "UNCLASSIFIED_SCHEDULER_FAILURE"}
        if isinstance(exc, LearningReleaseFailure):
            evidence["learning_failure"] = exc.diagnostics
        reason = evidence["failure_signature"]
        print(json.dumps({"schema": "porota.rootless.job.v1", "state": "SKIPPED" if reason == "DEPLOY_IN_PROGRESS" else "BLOQUEADO",
                          **evidence, "unit": args.unit}))
        return 0 if reason == "DEPLOY_IN_PROGRESS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
