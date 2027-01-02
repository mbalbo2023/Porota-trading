#!/usr/bin/env python3
"""Bounded host scheduler for the existing RC6 read-only source cycle.

The systemd timer fires each minute during the currently audited IOL window.
IOL and public BYMA/CNV/A3 capture retain their one-minute cadence because
PAPER source evidence consumes the public snapshot directly. Full-universe
evidence has a five-minute TTL. These deadlines are
durably recorded so a slow IOL run cannot accidentally skip a boundary.

No broker, order route or provider client is imported into this dispatcher.
Each child is an explicit allowlisted observational script, admitted only
after a read-only PAPER/zero-order check and one exclusive source-cycle lock.
"""
from __future__ import annotations

from rc6_iol_observation_paths import observation_root

import argparse
from contextlib import closing, contextmanager
from datetime import date, datetime, time as clock_time, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import pwd
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

import ak_byma_calendar as calendar
from co_market_sessions_hf6 import postclose_phase_status, postclose_window
from iol_market_collector_rc6 import exact_t1_observation_phase, is_late_observation_window


ROOT = Path(__file__).resolve().parents[1]
ART = ZoneInfo("America/Argentina/Buenos_Aires")
OPEN = clock_time(10, 30)
CLOSE = clock_time(17, 0)  # Current collector baseline; 02-Nov family extension is separate.
LATE_CLOSE = clock_time(18, 0)
PPT_SENEBI_INTRADAY_CLOSE = clock_time(17, 30)
MORNING_OPEN = clock_time(8, 30)
MORNING_END = clock_time(9, 0)
# BYMA COM19031 (28-Oct-2026) explicitly supersedes COM19024 from 02-Nov.
# Official PDF SHA256: fe31c7baf8c51692e4bbbcc9138455563025964e9ae7178337c3c55990df6af0
# https://www.byma.com.ar/comunicados/com19031-horarios
# COM19031 changes only PPT/SENEBI intraday operations (17:45 -> 17:30);
# regular T+1 equities/options and postclose still depend on the 18:00 close.
COM19031_EFFECTIVE = date(2026, 11, 2)
COM19031_REVIEWED_THROUGH = date(2026, 12, 31)
# This is a live observation input, not an optional background scraper. A longer
# TTL would silently change source-observation cadence and market observation checkpoints.
PUBLIC_TTL_SECONDS = 60
EVIDENCE_TTL_SECONDS = 5 * 60
STATE_SCHEMA = "rc6.source-cycle-dispatch.v1"
DEFAULT_MARKET_ROOT = observation_root()
DEFAULT_DB = Path(os.getenv("PAPER_V17_DB_PATH", "/opt/porota-trading/data/paper_v17/observer_v17.db"))
DEFAULT_LOCK = Path("/var/lock/porota-rc6-source-cycle.lock")
STAGES = (
    ("iol", "scripts/rc6_iol_observation_collect.py", 110,
     "iol_observation_latest.json"),
    ("public", "scripts/rc6_public_source_capture.py", 50,
     "rc6_public_sources_latest.json"),
    ("evidence", "scripts/rc6_full_universe_evidence.py", 25,
     "rc6_instrument_evidence_latest.json"),
)
# Let the current holder finish all three existing stages and publish state.
RELEASE_LOCK_WAIT_SECONDS = sum(stage[2] for stage in STAGES) + 15


class SourceCycleBlocked(ValueError):
    """An unproven clock, state, identity or safety condition fails closed."""


def next_postclose_window(now, completed_day=None):
    day = now.astimezone(ART).date()
    while day.year in calendar.ANIOS_AUDITADOS:
        start, end = postclose_window(day)
        if day.isoformat() != completed_day and now < end and phase_status(start, "business_day")[0]:
            return start, end
        day += timedelta(days=1)
    return None


def phase_status(instant: datetime, phase: str) -> tuple[bool, str]:
    """Check an audited Argentine trading day before scheduling external work.

    The OPEN phase is intentionally the current *collector* window, not an
    assertion that every family closes at 17:00 after the COM19031 transition.
    """
    if phase == "postclose_snapshot":
        return postclose_phase_status(instant)
    if instant.tzinfo is None or instant.utcoffset() is None:
        return False, "CLOCK_MISSING_TIMEZONE"
    local = instant.astimezone(ART)
    if local.year not in calendar.ANIOS_AUDITADOS:
        return False, "CALENDAR_YEAR_UNVERIFIED"
    if phase == "late_source" and is_late_observation_window(local):
        return True, "COM19031_EXACT_LATE_SOURCE"
    try:
        if not calendar.es_dia_habil_operativo(local.date()):
            return False, "NON_TRADING_DAY"
    except (KeyError, TypeError, ValueError, OSError):
        return False, "CALENDAR_UNVERIFIED"
    if phase == "business_day":
        return True, "AUDITED_BUSINESS_DAY"
    if phase == "morning":
        return (MORNING_OPEN <= local.time() < MORNING_END,
                "MORNING_WINDOW" if MORNING_OPEN <= local.time() < MORNING_END
                else "OUTSIDE_MORNING_WINDOW")
    if phase == "db_postclose":
        allowed = clock_time(23, 20) <= local.time() < clock_time(23, 45)
        return allowed, "DB_POSTCLOSE_WINDOW" if allowed else "OUTSIDE_DB_POSTCLOSE"
    if phase == "open":
        allowed = OPEN <= local.time() < CLOSE
        return allowed, "COLLECTOR_BASELINE_WINDOW" if allowed else "OUTSIDE_COLLECTOR_WINDOW"
    if phase == "intraday_ppt_senebi":
        # This is a separate audited eligibility check, NOT the IOL T+1
        # observation window and NOT the regular 18:00 equity close.
        allowed = (COM19031_EFFECTIVE <= local.date() <= COM19031_REVIEWED_THROUGH
                   and OPEN <= local.time() < PPT_SENEBI_INTRADAY_CLOSE)
        return (allowed, "COM19031_PPT_SENEBI_INTRADAY"
                if allowed else "PPT_SENEBI_INTRADAY_NOT_DUE")
    if phase == "late_source":
        # This admits a bounded *attempt*, not a market-wide quote collection.
        # The IOL child selects only PPI_FIELD/BYMA/A-24HS exact identities;
        # futures, cash-immediate and cauciones cannot inherit an 18:00 close.
        return False, "LATE_SOURCE_NOT_DUE"
    raise SourceCycleBlocked("UNKNOWN_PHASE")


def counterfactual_release_deferral(at):
    """A deployment is never the daily counterfactual producer.

    The one existing postclose timer owns that work, even if deploy happens
    during its window. Report the exact audited schedule rather than asserting
    today's (or the previous rueda's) comparisons were rebuilt.
    """
    due, reason = phase_status(at, "postclose_snapshot")
    if reason in {"CLOCK_MISSING_TIMEZONE", "CALENDAR_YEAR_UNVERIFIED", "CALENDAR_UNVERIFIED"}:
        raise SourceCycleBlocked(reason)
    day = at.astimezone(ART).date()
    latest = None
    for offset in range(32):
        candidate = day - timedelta(days=offset)
        start, _ = postclose_window(candidate)
        if phase_status(start, "business_day")[0] and at >= start:
            latest = candidate.isoformat()
            break
    if latest is None:
        raise SourceCycleBlocked("POSTCLOSE_CALENDAR_SESSION_UNAVAILABLE")
    window = next_postclose_window(at)
    return {"state": "DEFERRED_NOT_DUE", "reason": "CANONICAL_POSTCLOSE_OWNER_ONLY",
            "calendar_phase_due": due, "calendar_phase_reason": reason,
            "latest_complete_session": latest,
            "canonical_window_start": window[0].isoformat() if window else None,
            "mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "source_freshness_renewed": False,
            "analysis_performed": False}


def _paper_zero(db: Path, *, release_database: dict | None = None) -> None:
    """Read negative PAPER evidence; do not certify DB/WAL ownership from a row.

    An independent identity/seal must attest the actual SQLite handle and
    its WAL before any successful source cycle. Existing path checks and a
    PRODUCTION_PAPER/zero value are necessary, never sufficient.
    """
    if release_database is not None:
        from scripts.porota_rootless_host import Hold, database_snapshot

        try:
            observed = database_snapshot(db)
        except Hold as exc:
            raise SourceCycleBlocked("PAPER_DATABASE_IDENTITY_UNVERIFIED") from exc
        if observed != release_database:
            raise SourceCycleBlocked("PAPER_DATABASE_IDENTITY_UNVERIFIED")
        return
    if not db.is_absolute() or not db.is_file() or db.is_symlink():
        raise SourceCycleBlocked("PAPER_DATABASE_IDENTITY_UNVERIFIED")
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.25)) as c:
            c.execute("PRAGMA query_only=ON")
            row = c.execute(
                "SELECT mode,real_orders_sent FROM observer_state WHERE id=1"
            ).fetchone()
    except sqlite3.Error as exc:
        raise SourceCycleBlocked("PAPER_DATABASE_UNVERIFIED") from exc
    if row != ("PRODUCTION_PAPER", 0):
        raise SourceCycleBlocked("PAPER_ZERO_REQUIRED")
    # The legacy entrypoint only sees a local row and cannot attest ownership.
    raise SourceCycleBlocked("PAPER_DATABASE_IDENTITY_UNVERIFIED")


def _state_read(path: Path, now: datetime) -> dict:
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return {"schema": STATE_SCHEMA, "session_date": None,
                "last_public_success_at": None, "last_evidence_success_at": None}
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > 4096:
        raise SourceCycleBlocked("SOURCE_CYCLE_STATE_UNSAFE")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise SourceCycleBlocked("SOURCE_CYCLE_STATE_INVALID") from exc
    if not isinstance(payload, dict) or payload.get("schema") != STATE_SCHEMA:
        raise SourceCycleBlocked("SOURCE_CYCLE_STATE_SCHEMA_INVALID")
    if payload.get("session_date") is not None and not isinstance(payload.get("session_date"), str):
        raise SourceCycleBlocked("SOURCE_CYCLE_SESSION_DATE_INVALID")
    for key in ("last_public_success_at", "last_evidence_success_at"):
        value = payload.get(key)
        if value is None:
            continue
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise SourceCycleBlocked("SOURCE_CYCLE_CLOCK_INVALID") from exc
        if parsed.tzinfo is None or parsed.astimezone(timezone.utc) > now.astimezone(timezone.utc):
            raise SourceCycleBlocked("SOURCE_CYCLE_CLOCK_INVALID")
    return payload


def _due(state: dict, field: str, now: datetime, ttl: int) -> bool:
    if state.get("session_date") != now.astimezone(ART).date().isoformat():
        return True
    value = state.get(field)
    if value is None:
        return True
    last = datetime.fromisoformat(value)
    return (now.astimezone(timezone.utc) - last.astimezone(timezone.utc)).total_seconds() >= ttl


def _state_write(path: Path, data: dict) -> None:
    if path.is_symlink():
        raise SourceCycleBlocked("SOURCE_CYCLE_STATE_ALIAS")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".source-cycle-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o644)
            json.dump(data, stream, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _source_lock_private_state(path: Path) -> bool:
    """Only the fixed rootless lock may adopt the old dispatcher mode.

    Its location comes from the operating-system account, never from a
    caller-supplied home or state directory. Other source locks must already
    satisfy the private contract and cannot use the legacy migration.
    """
    state = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/state/porota-rc6"
    if path != state / "iol-source-cycle.lock":
        return False
    metadata = state.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
            or stat.S_IMODE(metadata.st_mode) != 0o700):
        raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_UNSAFE")
    return True


def _source_lock_metadata(metadata, *, allow_legacy: bool) -> None:
    modes = {0o600, 0o644} if allow_legacy else {0o600}
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_nlink != 1 or metadata.st_size != 0
            or stat.S_IMODE(metadata.st_mode) not in modes):
        raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_UNSAFE")


def _source_lock_named(path: Path, metadata, *, allow_legacy: bool) -> None:
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_UNSAFE")
    _source_lock_private_state(path)
    named = path.lstat()
    _source_lock_metadata(named, allow_legacy=allow_legacy)
    if (metadata.st_dev, metadata.st_ino) != (named.st_dev, named.st_ino):
        raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_UNSAFE")


@contextmanager
def source_cycle_lock(path: Path, *, wait_seconds=0):
    """Share one private inode between regular capture and release refresh.

    Previous capture code created 0644 locks. Adopt exactly that empty owned
    regular-file profile only at the fixed private rootless location, after
    obtaining its existing flock. Never replace/unlink an inode: another
    process may already hold or be waiting for the same kernel lock.
    """
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_PATH_UNSAFE")
    fd = None
    try:
        try:
            if any(part.is_symlink() for part in (path, *path.parents)):
                raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_UNSAFE")
            legacy = _source_lock_private_state(path)
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
            metadata = os.fstat(fd)
            _source_lock_metadata(metadata, allow_legacy=legacy)
            _source_lock_named(path, metadata, allow_legacy=legacy)
            deadline = time.monotonic() + wait_seconds
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_BUSY") from exc
                    time.sleep(min(0.1, remaining))
            # Recheck custody after acquiring the lock and again after fchmod;
            # neither a rename race nor a failed migration may enter the body.
            metadata = os.fstat(fd)
            _source_lock_metadata(metadata, allow_legacy=legacy)
            _source_lock_named(path, metadata, allow_legacy=legacy)
            if stat.S_IMODE(metadata.st_mode) == 0o644:
                os.fchmod(fd, 0o600)
            metadata = os.fstat(fd)
            _source_lock_metadata(metadata, allow_legacy=False)
            _source_lock_named(path, metadata, allow_legacy=False)
        except OSError as exc:
            raise SourceCycleBlocked("SOURCE_CYCLE_LOCK_UNSAFE") from exc
        yield
    finally:
        if fd is not None:
            os.close(fd)


def _chmod_owned(path: Path) -> None:
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise SourceCycleBlocked("SOURCE_CYCLE_OUTPUT_UNSAFE")
    path.chmod(0o644)


def _published_file_identity(path: Path) -> tuple[int, ...] | None:
    """Identify an output without following aliases or inspecting provider data.

    A zero exit code (or a collector's success marker) cannot prove that the
    current cycle published anything: an old file may still be present. The
    actual producers atomically replace their snapshots, so inode/metadata
    identity is sufficient even when two successive snapshots have identical
    content. This is publication evidence, not quote-freshness certification.
    """
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise SourceCycleBlocked("SOURCE_CYCLE_OUTPUT_UNSAFE")
    return (metadata.st_dev, metadata.st_ino, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


# Only the fixed child protocol crosses the dispatcher/journal boundary. The
# two independent file observations prove publication, not fresh NAV or prices.
_COLLECTION_ERRORS = {
    name: frozenset(f"ERROR:{name.upper()}_COLLECTION_{suffix}"
                    for suffix in ("SQLITE_ERROR", "VALUE_ERROR", "IO_ERROR", "FAILED"))
    for name in ("quote", "family")
}
_LEGACY_FAMILY_ERRORS = {
    "ERROR:ValueError": "ERROR:FAMILY_COLLECTION_VALUE_ERROR",
    "ERROR:OSError": "ERROR:FAMILY_COLLECTION_IO_ERROR",
    "ERROR:OperationalError": "ERROR:FAMILY_COLLECTION_SQLITE_ERROR",
}


def _marker_field(marker, key):
    prefix = key + "="
    values = [word[len(prefix):] for word in marker.split() if word.startswith(prefix)]
    return values[0] if len(values) == 1 else None


def _publication_observation(path, before):
    try:
        after = _published_file_identity(path)
    except (OSError, ValueError):
        return "UNVERIFIED"
    if after is None:
        return "MISSING" if before is None else "DISAPPEARED"
    return "UNCHANGED" if after == before else "REPUBLISHED"


def _iol_publication_receipt(result, marker, *, quote_path, before_quote,
                             family_path, before_family, exact_t1, checked):
    """Validate child scope and independent file identities, without retries."""
    status = _marker_field(marker, "IOL_OBSERVATION_COLLECTION")
    reported = {name: _marker_field(marker, name.upper() + "_REFERENCE")
                for name in ("quote", "family")}
    # The predecessor's COMPLETE marker itself declared quote publication;
    # the family outcome was separate even then. Missing family is not proof.
    if status == "COMPLETE" and reported["quote"] is None and not any(
            word.startswith("QUOTE_REFERENCE=") for word in marker.split()):
        reported["quote"] = "UPDATED"
    if status == "FAMILY_REFERENCE_ONLY" and reported["quote"] is None and not any(
            word.startswith("QUOTE_REFERENCE=") for word in marker.split()):
        reported["quote"] = "NOT_DUE_FAMILY_ONLY"
    reported["family"] = _LEGACY_FAMILY_ERRORS.get(reported["family"], reported["family"])
    allowed = {"quote": {"UPDATED", "NOT_DUE_FAMILY_ONLY"},
               "family": {"UPDATED", "NOT_DUE_LATE_T1_SCOPE", "NOT_ATTEMPTED"}}
    for name in reported:
        if reported[name] not in allowed[name] | _COLLECTION_ERRORS[name]:
            reported[name] = "NO_VERIFICADO"
    late_allowed = bool(exact_t1 or exact_t1_observation_phase(checked))
    late = bool(exact_t1 or (late_allowed and reported["family"] == "NOT_DUE_LATE_T1_SCOPE"))
    family_only = status == "FAMILY_REFERENCE_ONLY" and not late
    skipped = None
    if result.returncode == 0:
        if status == "NOT_DUE_LATE_NO_VERIFIED_T1" and late_allowed:
            skipped = "NOT_DUE_LATE_EXACT_CONTRACT"
        if (status == "NOT_DUE_OUTSIDE_MARKET" and not phase_status(checked, "open")[0]
                and not exact_t1_observation_phase(checked)):
            skipped = "NOT_DUE_PHASE"
    required = {"quote": not family_only and not skipped, "family": not late and not skipped}
    paths = {"quote": (quote_path, before_quote), "family": (family_path, before_family)}
    evidence = {}
    for name, (path, before) in paths.items():
        observed = _publication_observation(path, before)
        evidence[name] = {"scope": "REQUIRED" if required[name] else "NOT_DUE",
                          "publication": observed, "collector": reported[name]}
    # A failed child still carries diagnostics; no malformed/unknown marker can
    # promote a new publication into a successful stage.
    if skipped:
        if any(row["publication"] not in {"UNCHANGED", "MISSING"} for row in evidence.values()):
            return "OUTPUT_UNVERIFIED", evidence
        return skipped, evidence
    if status not in {"COMPLETE", "PARTIAL", "FAILED", "FAMILY_REFERENCE_ONLY"}:
        if status == "BLOCKED":
            from scripts.rc6_fund_release_failure import WRITER_REASONS
            reason = _marker_field(marker, "REASON")
            if reason in set(WRITER_REASONS.values()) | {"WRITER_ROOT_UNVERIFIED"}:
                evidence["blocked_reason"] = reason
        return ("FAILED" if result.returncode else "COLLECTOR_NOT_COMPLETED"), evidence
    # Bind NOT_DUE to an independently known allowed scope. A fresh-looking
    # file or a claim from the wrong scope is never proof.
    for name, row in evidence.items():
        if not required[name]:
            if row["publication"] not in {"UNCHANGED", "MISSING"}:
                return "OUTPUT_UNVERIFIED", evidence
            expected = "NOT_DUE_FAMILY_ONLY" if name == "quote" else "NOT_DUE_LATE_T1_SCOPE"
            if reported[name] != expected:
                return "COLLECTOR_NOT_COMPLETED", evidence
    confirmed = []
    for name in ("quote", "family"):
        if required[name] and reported[name] == "UPDATED" and evidence[name]["publication"] == "REPUBLISHED":
            try:
                _chmod_owned(paths[name][0])
            except (OSError, ValueError):
                evidence[name]["publication"] = "UNVERIFIED"
            else:
                confirmed.append(name)
    if result.returncode or status in {"FAILED", "PARTIAL"} or any(
            reported[name] in _COLLECTION_ERRORS[name] for name in reported):
        return "FAILED", evidence
    if any(required[name] and reported[name] != "UPDATED" for name in reported):
        return "COLLECTOR_NOT_COMPLETED", evidence
    if any(row["publication"] == "UNVERIFIED" for row in evidence.values()):
        return "OUTPUT_UNVERIFIED", evidence
    if any(required[name] and name not in confirmed for name in reported):
        return "OUTPUT_NOT_REPUBLISHED", evidence
    return "OK", evidence


def _child_environment(market_root: Path, db: Path, environment=None) -> dict[str, str]:
    """One canonical output/DB identity for all three already-existing jobs.

    An operator override pointing at another root must not silently create
    conflicting .tmp writers or make the published evidence follow another DB.
    """
    canonical = {
        "POROTA_IOL_OBSERVATION_ROOT": market_root,
        "POROTA_PUBLIC_SOURCE_CAPTURE_PATH": market_root / "rc6_public_sources_latest.json",
        "POROTA_EVIDENCE_ROOT": market_root,
        "POROTA_FULL_EVIDENCE_PATH": market_root / "rc6_instrument_evidence_latest.json",
        "POROTA_IOL_OPERATIONAL_DB": db,
        "POROTA_OBSERVER_DB": db,
    }
    environment = os.environ if environment is None else environment
    for key, target in canonical.items():
        configured = environment.get(key)
        if configured is not None and Path(configured) != target:
            raise SourceCycleBlocked("SOURCE_CYCLE_PATH_OVERRIDE_DIVERGED:" + key)
    return {**environment, **{key: str(value) for key, value in canonical.items()}}


def _iol_effects(marker: str, *, funds: bool = False) -> dict:
    """Allowlist only the child's per-run counts. A process exit cannot supply them."""
    names = {"CALLS": "wire_calls", "OAUTH": "oauth_calls"}
    if funds:
        names.update(STEPS="steps", OBSERVED="observed", UNAVAILABLE="unavailable",
                     NAV_VALUES="nav_values", REMAINING="remaining")
    else:
        names.update(BATCH="batch_symbols", BATCH_READY="batch_ready", BATCH_FRESH="batch_provider_fresh")
    counts = {name: "NO_VERIFICADO" for name in names.values()}
    seen = set()
    for field in marker.split():
        key, _, value = field.partition("=")
        if key not in names:
            continue
        if key in seen:
            # A repeated field cannot be an independent per-run receipt.
            # Never let a later value replace the first, even if identical.
            counts[names[key]] = "NO_VERIFICADO"
        elif 0 < len(value) <= 12 and value.isascii() and value.isdecimal():
            counts[names[key]] = int(value)
        seen.add(key)
    total, oauth = counts["wire_calls"], counts["oauth_calls"]
    counts["market_calls"] = total - oauth if type(total) is int and type(oauth) is int and oauth <= total else "NO_VERIFICADO"
    return counts


def run_cycle(*, now: datetime | None = None, clock=None, db: Path = DEFAULT_DB,
              market_root: Path = DEFAULT_MARKET_ROOT, lock: Path = DEFAULT_LOCK,
              runner=subprocess.run, iol_runner=None, funds_runner=None, release_database: dict | None = None,
              environment=None) -> dict:
    if clock is None:
        clock = (lambda: now) if now is not None else (lambda: datetime.now(timezone.utc))
    now = now or clock()
    regular, reason = phase_status(now, "open")
    exact_t1 = exact_t1_observation_phase(now)
    if not regular and not exact_t1:
        # A missing dated NAV is a daily reference obligation, not a spot
        # scan. Reuse this existing job and lock without opening other feeds
        # outside their independently audited market windows.
        if (environment or os.environ).get("POROTA_RC6_MARKET_PROVIDER") != "IOL_REST":
            return {"status": "NOT_DUE", "reason": reason, "stages": {}}
        from rc6_iol_family_reference import funds_reference_due
        if not funds_reference_due(root=market_root, db_path=str(db), now=now):
            return {"status": "NOT_DUE", "reason": reason, "stages": {}}
        if os.getenv("POROTA_IOL_OBSERVATION_MODE", "OBSERVE_ONLY").strip() != "OBSERVE_ONLY":
            raise SourceCycleBlocked("OBSERVE_ONLY_REQUIRED")
        if not market_root.is_absolute() or market_root.is_symlink():
            raise SourceCycleBlocked("SOURCE_CYCLE_OUTPUT_ROOT_UNSAFE")
        _paper_zero(db, release_database=release_database)
        with source_cycle_lock(lock):
            output = market_root / "iol_family_reference_latest.json"
            before = _published_file_identity(output)
            try:
                child = (funds_runner(timeout=110) if funds_runner is not None else
                         runner([sys.executable, str(ROOT / "scripts/rc6_iol_observation_collect.py"), "--funds-only"],
                                cwd=str(ROOT), env=_child_environment(market_root, db, environment),
                                capture_output=True, text=True, timeout=110, check=False))
            except (OSError, subprocess.TimeoutExpired):
                return {"status": "DEGRADED", "reason": "FCI_DAILY_REFERENCE",
                        "stages": {"fci": "EXECUTION_UNVERIFIED"}, "real_orders_sent": 0}
            markers = [line for line in (child.stdout or "").splitlines()
                       if line.startswith("IOL_FUND_COLLECTION=")]
            marker = markers[0] if len(markers) == 1 and len(markers[0]) <= 2048 else ""
            # Use the same unique-field receipt rule and size bound as the
            # ordinary IOL dispatcher and the existing FCI release parser.
            collection = _marker_field(marker, "IOL_FUND_COLLECTION") if " " in marker else None
            effects = _iol_effects(marker if child.returncode == 0 and collection is not None else "", funds=True)
            after = _published_file_identity(output)
            if child.returncode == 0 and collection in {"UPDATED", "DEFERRED"}:
                if after is None or after == before:
                    state = "OUTPUT_NOT_REPUBLISHED"
                else:
                    _chmod_owned(output)
                    if collection == "DEFERRED":
                        state = "SOURCE_DEFERRED"
                    elif (type(effects["market_calls"]) is not int or effects["market_calls"] == 0
                          or type(effects["nav_values"]) is not int):
                        state = "SOURCE_EFFECT_UNVERIFIED"
                    else:
                        state = "OBSERVED_NO_NAV" if effects["nav_values"] == 0 else "OK"
            elif child.returncode == 0 and collection == "NOT_DUE":
                state = "NOT_DUE" if after == before else "UNEXPECTED_PUBLICATION"
            elif child.returncode == 0 and collection == "UNAVAILABLE":
                state = "SOURCE_UNAVAILABLE"
            else:
                state = "COLLECTOR_NOT_COMPLETED"
        status = "COMPLETE" if state in {"OK", "OBSERVED_NO_NAV"} else "NOT_DUE" if state == "NOT_DUE" else "DEGRADED"
        return {"status": status, "reason": "FCI_DAILY_REFERENCE", "stages": {"fci": state},
                "fci_effects": effects, "real_orders_sent": 0}
    if os.getenv("POROTA_IOL_OBSERVATION_MODE", "OBSERVE_ONLY").strip() != "OBSERVE_ONLY":
        raise SourceCycleBlocked("OBSERVE_ONLY_REQUIRED")
    if not market_root.is_absolute() or market_root.is_symlink():
        raise SourceCycleBlocked("SOURCE_CYCLE_OUTPUT_ROOT_UNSAFE")
    if release_database is None:
        _paper_zero(db)
    else:
        _paper_zero(db, release_database=release_database)
    child_env = _child_environment(market_root, db, environment)
    state_path = market_root / "rc6_source_cycle_dispatch_state.json"
    with source_cycle_lock(lock):
        state = _state_read(state_path, now)
        public_due = _due(state, "last_public_success_at", now, PUBLIC_TTL_SECONDS)
        # A public refresh does not imply that the heavier full-universe
        # projection must run at every observation source tick. Its own bounded TTL
        # is independent, and consumers still recompute evidence freshness.
        evidence_due = _due(state, "last_evidence_success_at", now, EVIDENCE_TTL_SECONDS)
        due = {"iol": True, "public": public_due, "evidence": evidence_due}
        results = {}
        effects = _iol_effects("")
        iol_publications = {}
        changed = False
        # After 17:00 only the exact T+1/regular-options BYMA IOL subset may
        # be observed. Public-source sweeping and global projections keep the
        # established baseline and are not silently extended by this timer.
        stages = STAGES[:1] if exact_t1 else STAGES
        for name, relative, timeout, output in stages:
            if not due[name]:
                results[name] = "NOT_DUE_TTL"
                continue
            if name == "public" and not phase_status(clock(), "open")[0]:
                results[name] = "NOT_DUE_PHASE"
                continue
            output_path = market_root / output
            before_publication = _published_file_identity(output_path)
            family_path = market_root / "iol_family_reference_latest.json"
            before_family = _published_file_identity(family_path) if name == "iol" else None
            try:
                if name == "iol" and iol_runner is not None:
                    result = iol_runner(timeout=timeout)
                else:
                    result = runner([sys.executable, str(ROOT / relative)], cwd=str(ROOT),
                                    env=({**child_env, "POROTA_PUBLIC_MARKET_CYCLE": "1"} if name == "public" else child_env),
                                    capture_output=True, text=True,
                                    timeout=timeout, check=False)
            except (OSError, subprocess.TimeoutExpired):
                results[name] = "EXECUTION_UNVERIFIED"
                if name == "iol":
                    iol_publications = {
                        "quote": {"scope": "REQUIRED", "publication": _publication_observation(output_path, before_publication),
                                  "collector": "NO_VERIFICADO"},
                        "family": {"scope": "NOT_DUE" if exact_t1 else "REQUIRED",
                                   "publication": _publication_observation(family_path, before_family),
                                   "collector": "NO_VERIFICADO"}}
                continue
            if name == "iol":
                markers = [line for line in (result.stdout or "").splitlines()
                           if line.startswith("IOL_OBSERVATION_COLLECTION=")]
                marker = markers[0] if len(markers) == 1 and len(markers[0]) <= 2048 else ""
                effects = _iol_effects(marker)
                results[name], iol_publications = _iol_publication_receipt(
                    result, marker, quote_path=output_path, before_quote=before_publication,
                    family_path=family_path, before_family=before_family, exact_t1=exact_t1,
                    checked=clock())
                continue
            if result.returncode:
                results[name] = "FAILED"
                continue
            try:
                after_publication = _published_file_identity(output_path)
                if (name == "public" and (result.stdout or "").strip() == "PUBLIC_SOURCE_CAPTURE=NOT_DUE_PHASE"
                        and after_publication == before_publication):
                    results[name] = "NOT_DUE_PHASE"
                    continue
                if after_publication is None or after_publication == before_publication:
                    # Never advance public/evidence TTLs on a retained output.
                    # This also protects IOL when an old output coexists with
                    # a misleading success marker from a future code change.
                    results[name] = "OUTPUT_NOT_REPUBLISHED"
                    continue
                _chmod_owned(output_path)
            except (OSError, ValueError):
                results[name] = "OUTPUT_UNVERIFIED"
                continue
            results[name] = "OK"
            if name in {"public", "evidence"}:
                state["session_date"] = now.astimezone(ART).date().isoformat()
                state[f"last_{name}_success_at"] = now.astimezone(timezone.utc).isoformat()
                changed = True
        if changed:
            _state_write(state_path, state)
    skipped = {"NOT_DUE_LATE_EXACT_CONTRACT", "NOT_DUE_TTL", "NOT_DUE_PHASE"}
    outcomes = set(results.values())
    status = "NOT_DUE" if outcomes <= skipped else "COMPLETE" if outcomes <= skipped | {"OK"} else "DEGRADED"
    return {"status": status,
            "reason": {"LATE_T1": "COM19031_EXACT_LATE_T1_OBSERVE_ONLY",
                       "LIMITED_T1": "BYMA_T1_WITHOUT_SETTLEMENT_OBSERVE_ONLY"}.get(exact_t1, "PAPER_OBSERVE_ONLY"),
            "stages": results, "iol_effects": effects, "iol_publications": iol_publications,
            "real_orders_sent": 0}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-phase", choices=("morning", "open", "late_source", "intraday_ppt_senebi", "business_day", "db_postclose", "postclose_snapshot"))
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    if args.check_phase:
        ok, _ = phase_status(now, args.check_phase)
        return 0 if ok else 1
    try:
        result = run_cycle()
    except (OSError, ValueError) as exc:
        # Stable class/reason only: no OAuth token, provider data or DB paths.
        result = {"status": "BLOCKED", "reason": str(exc)[:80], "stages": {}}
    print("RC6_SOURCE_CYCLE_DISPATCH=" + json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"NOT_DUE", "COMPLETE"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
