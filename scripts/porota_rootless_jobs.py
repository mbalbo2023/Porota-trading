#!/usr/bin/env python3
"""Typed RC6 scheduler jobs on the current verified private Docker release.

The existing system timers retain their calendars. Bootstrap replaces only
reviewed Docker/preopen ExecStart commands with this unprivileged dispatcher.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
from shutil import disk_usage
import stat
import subprocess
import sys
import tempfile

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
)
from scripts.rc6_candle_inmarket_evidence import JOURNAL_SCHEMA, PPI_SAMPLE_SOURCE, SAMPLE_SOURCE_BY_PROVIDER, journal_evidence

POSTCLOSE = "porota-snapshot-postclose-rc6.service"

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
LAUNCHER = r'''#!/usr/bin/python3
import fcntl,json,os,pathlib,pwd,re,stat,sys
stage='IDENTITY'
try:
    p=pwd.getpwuid(os.getuid()); assert p.pw_uid>0
    stage='STATE_CUSTODY'
    state=pathlib.Path(p.pw_dir)/'.local/state/porota-rc6'
    assert not any(x.is_symlink() for x in (state,*state.parents))
    meta=state.stat(); assert meta.st_uid==p.pw_uid and stat.S_ISDIR(meta.st_mode) and not meta.st_mode&0o077
    stage='DEPLOY_LOCK'
    lock=os.open(state/'deploy.lock',os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    meta=os.fstat(lock); assert stat.S_ISREG(meta.st_mode) and meta.st_uid==p.pw_uid and meta.st_nlink==1 and not meta.st_mode&0o077
    try: fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({'schema':'porota.rootless.job.v1','state':'SKIPPED','failure_signature':'DEPLOY_IN_PROGRESS'}))
        raise SystemExit(0)
    # Keep lock open through source selection, import, the job and postflight.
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
    from scripts.porota_rootless_jobs import main
except Exception:
    print(json.dumps({'schema':'porota.rootless.job.v1','state':'BLOQUEADO','failure_signature':'SCHEDULER_LAUNCHER_CUSTODY','failure_stage':stage}))
    raise SystemExit(1)
raise SystemExit(main())
'''


@contextmanager
def scheduler_lock(identity):
    path = no_alias(identity.state / "deploy.lock")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == identity.uid and meta.st_nlink == 1 and
                not meta.st_mode & 0o077, "SCHEDULER_LOCK_UNSAFE")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Hold("DEPLOY_IN_PROGRESS") from exc
        yield
    finally:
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


def publish_validation(manager, current, root, identity):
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
    raw = manager.docker.call("container", "exec", cid, "python", "-B", "/app/rc6_validation_publish.py",
                              "--runtime-proof", json.dumps(proof, separators=(",", ":")), timeout=60)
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
    return manager.docker.command_result("container", "exec",
        "--env", "POROTA_IOL_SHADOW_MODE=OBSERVE_ONLY",
        "--env", "POROTA_IOL_SHADOW_SCOPE=AUDIT_ALL",
        "--env", "POROTA_IOL_SHADOW_ROOT=/app/data/market",
        "--env", "POROTA_IOL_OPERATIONAL_DB=/app/data/paper_v17/observer_v17.db",
        current["roles"]["observer"], "python", "-B", "-m", "scripts.rc6_iol_shadow_collect",
        *arguments, timeout=timeout)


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


def learning_release_receipt_valid(details, source_sha):
    """A refreshed hook is technical evidence; per-source availability stays explicit."""
    if (not isinstance(details, dict) or details.get("schema") != "rc6.learning-release-refresh.v1"
            or details.get("source") != "RC6_RELEASE_EVIDENCE" or details.get("release_sha") != source_sha
            or details.get("state") not in {"COMPLETE", "PARTIAL_SCOPE"} or details.get("result") != "REFRESHED"
            or type(details.get("exit_code")) is not int or details["exit_code"] != 0
            or type(details.get("real_orders_sent")) is not int or details["real_orders_sent"] != 0
            or instant(details.get("known_at")) is None):
        return False
    for key in ("counterfactual", "monthly"):
        value = details.get(key)
        if not isinstance(value, dict) or value.get("state") not in {"COMPLETE", "DEFERRED_ACTIVE_SESSION", "NOT_APPLICABLE"}:
            return False
        if value["state"] == "DEFERRED_ACTIVE_SESSION" and value.get("reason") != "RUNTIME_SESSION_NOT_CLOSED":
            return False
        if key == "counterfactual" and value["state"] == "COMPLETE" and any(
                type(value.get(name)) is not int or value[name] < 0 for name in ("inspected", "decisions", "auxiliary")):
            return False
        if key == "monthly" and value["state"] == "COMPLETE" and (not isinstance(value.get("revisions"), dict)
                or any(type(number) is not int or number < 1 for number in value["revisions"].values())):
            return False
    for key, states in (("paper_retrospective", {"COMPLETE"}), ("scalping", {"OBSERVED", "PARTIAL"})):
        value = details.get(key)
        if (not isinstance(value, dict) or value.get("state") not in states or not isinstance(value.get("counts"), dict)
                or any(number is not None and (type(number) is not int or number < 0) for number in value["counts"].values())):
            return False
    fci = details.get("fci")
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


def native_eod_receipt(raw, source_sha):
    require(isinstance(raw, str) and len(raw.encode()) <= 8192, "NATIVE_EOD_RELEASE_RECEIPT_OVERSIZE")
    result = json.loads(raw)
    require(isinstance(result, dict) and result.get("schema") == "rc6.iol.daily-eod.receipt.v1"
            and result.get("source") == "IOL_REST" and result.get("scope") == "NATIVE_IOL_SYMBOL_MARKET_DAILY"
            and result.get("state") in {"DEFERRED", "NO_VERIFICADO", "NATIVE_BARS_OBSERVED"}, "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
    if result["state"] == "DEFERRED":
        require(result.get("reason") == "IOL_EOD_PRODUCER_BUSY" and result.get("attempted_this_run") == 0,
                "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
    else:
        required, verified = result.get("required_native_series"), result.get("verified_native_series")
        require(result.get("source_sha") == source_sha and type(required) is int and type(verified) is int
                and 0 <= verified <= required and result.get("coverage_state") ==
                ("COMPLETE" if verified and verified == required else "PARTIAL")
                and result["state"] == ("NATIVE_BARS_OBSERVED" if verified else "NO_VERIFICADO")
                and result.get("paper_entry_authority") is False and result.get("density_authority") is False
                and result.get("all_families_approved") is False, "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED")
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
    from scripts.rc6_source_cycle_dispatch import SourceCycleBlocked, source_cycle_lock

    identity = identity or Identity.current()
    with scheduler_lock(identity):
        manager, current, _ = verified_host(root, identity)
        require(current.get("market_provider") == "IOL_REST", "IOL_RELEASE_PROVIDER_REQUIRED")
        before = database_snapshot(root / DB_RELATIVE)
        require(before == current.get("database"), "PAPER_RELEASE_DATABASE_IDENTITY_UNVERIFIED")
        # Share the regular source-cycle lock: the current minute's existing
        # timer cannot overwrite a newer fund map during initialization.
        try:
            with source_cycle_lock(identity.state / "iol-source-cycle.lock"):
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
        learned = manager.docker.command_result("container", "exec", current["roles"]["observer"],
                    "python", "-B", "-m", "scripts.rc6_learning_release_refresh", timeout=150)
        try:
            require(len(learned.stdout or "") <= 65536, "LEARNING_RELEASE_RECEIPT_OVERSIZE")
            details = json.loads(learned.stdout)
        except (ValueError, TypeError):
            raise Hold("LEARNING_RELEASE_RECEIPT_INVALID") from None
        require(learned.returncode == 0 and learning_release_receipt_valid(details, current["source_sha"]),
                "LEARNING_RELEASE_REFRESH_INCOMPLETE")
        details["native_eod"] = native_eod
        execute_commands(manager, current, "dashboard",
                         (("python", "-B", "/app/az_maintenance_job.py", "validation_projection"),), timeout=90)
        require(database_snapshot(root / DB_RELATIVE) == before, "PAPER_RELEASE_DATABASE_IDENTITY_CHANGED")
        return {"schema": "porota.rootless.job.v1", "state": "EXECUTED",
                "source_sha": current["source_sha"], "source_tree": current["source_tree"],
                "image_id": current["image_id"], "attempt": current["attempt"], "real_orders_sent": 0,
                "commands": [{"source": "RC6_RELEASE_EVIDENCE", "result": "REFRESHED", "exit_code": 0,
                              "fund_collection": funds["state"], "fund_collection_receipt": funds,
                              "details": details}], "exit_code": 0}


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
    child = _observer_iol_job(manager, current, args, timeout=15)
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


def run_paper_revalidation(root, identity, current, run, *, timeout):
    db = root / DB_RELATIVE
    require(database_snapshot(db) == current.get("database"), "PAPER_RELEASE_DATABASE_IDENTITY_UNVERIFIED")
    source = source_directory(identity, current)
    env = host_job_environment(root, identity, current, source)
    command = ("/usr/bin/python3", "-B", str(source / "rc6_preopen.py"),
               "--revalidate-release", current["source_sha"])
    try:
        with user_lock(identity.state / "paper-preopen-revalidation.lock"):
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
    identity = identity or Identity.current()
    require(unit in ADAPTED_SERVICES | IOL_JOBS and (not verify_rest or unit == IOL_HEALTH)
            and (not revalidate_paper_gate or unit == PREOPEN), "SCHEDULER_UNIT_SCOPE")
    with scheduler_lock(identity):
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
        elif unit in DOCKER_JOBS:
            role, commands = DOCKER_JOBS[unit]
            commands_result = execute_commands(manager, current, role, commands,
                timeout=900 if unit == "porota-full-db-integrity-rc6.service" else 600,
                classified_critical=unit == INTROSPECTION)
            if unit == POSTCLOSE:
                commands_result.append(publish_validation(manager, current, root, identity))
        elif unit in IOL_JOBS:
            result = run_iol_job(unit, root, identity, current, manager=manager, verify_rest=verify_rest, run=run)
            commands_result = [result]
            if (unit == IOL_HEALTH and not verify_rest and current.get("market_provider") == "IOL_REST"
                    and result["exit_code"] == 0 and iol_recovery_due(identity.operator, now=datetime.now(timezone.utc))):
                try:
                    paper_recovery = run_paper_revalidation(root, identity, current, run, timeout=45)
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
        reason = evidence["failure_signature"]
        print(json.dumps({"schema": "porota.rootless.job.v1", "state": "SKIPPED" if reason == "DEPLOY_IN_PROGRESS" else "BLOQUEADO",
                          **evidence, "unit": args.unit}))
        return 0 if reason == "DEPLOY_IN_PROGRESS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
