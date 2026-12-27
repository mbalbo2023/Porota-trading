"""Preserve a provably terminal incomplete SHADOW epoch, never bridge it.

Planning is read-only. The Deploy V2 owner must establish exact predecessor
retirement before commit; the exclusive journal lock is a second defence,
not evidence of retirement. No source database/evaluator/provider writes.
"""
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3

from cg_paper_workspace import artifact_root
from co_market_sessions_hf6 import TZ, byma_paper_spot_phase
from rc6_dynamic_universe.common import digest, stamp
from rc6_paper_selector_schedule import MAX_ATTEMPTS, MAX_BYTES, planned_session_seal, _path
from rc6_shadow_runtime.deferred_learning import Journal, MAX_CUTS, ZERO
from rc6_shadow_runtime.deferred_archive import (
    _dir, _fd_private, _file_digest, _sync_dir, NAME, HEX,
)

SCHEMA = "rc6.shadow-deferred-incomplete-custody.v1"
ACTIVE = "dynamic-shadow-deferred"
CUSTODY = "dynamic-shadow-deferred-incomplete"
RAW = "shadow-cuts.sqlite"
LOCK = "deferred-writer.lock"
MANIFEST = "incomplete-custody.json"
TEMP = ".incomplete-custody.preparing"
MAX_MANIFEST = 8192
MAX_EPOCHS = 64
SHA40 = re.compile(r"[0-9a-f]{40}\Z")
REASONS = {
    "DEFERRED_PLANNED_CUT_GAP", "DEFERRED_CAPTURE_GUARD",
    "DEFERRED_CAPTURE_WINDOW_EXHAUSTED", "DEFERRED_CAPTURE_SOURCE_UNVERIFIED",
    "DEFERRED_DISK_RESERVE", "DEFERRED_CUT_CAP",
    "DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED", "DEFERRED_RUNNING_OR_INTERRUPTED",
    "DEFERRED_RETENTION_ANCHOR_UNAVAILABLE", "DEFERRED_RETENTION_WATERMARK_MISSING",
    "DEFERRED_RETENTION_ANCHOR_CHANGED", "DEFERRED_NATIVE_ROWID_GAP",
    "DEFERRED_PREMATERIALIZATION_BYTE_CAP", "DEFERRED_CUT_PAYLOAD_CAP",
    "DEFERRED_TOTAL_PAYLOAD_CAP", "DEFERRED_CAPTURE_DEADLINE",
    "DEFERRED_UNEXPECTED_BOOTSTRAP", "DEFERRED_SOURCE_CHANGED_DURING_CUT",
    "DEFERRED_ENTRY_TABLE_MISSING",
}


def _require(test, reason):
    if not test:
        raise ValueError("DEFERRED_INCOMPLETE_" + reason)


def _hex(value, pattern=HEX):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _closed(now):
    at = stamp(now or datetime.now(timezone.utc))
    _require(byma_paper_spot_phase(at) == "CLOSED", "NOT_CLOSED")
    from rc6_shadow_runtime.worker import session_context
    from scripts.rc6_source_cycle_dispatch import postclose_window, phase_status
    day = session_context(at)["cutoff"].astimezone(TZ).date()
    start, _ = postclose_window(day)
    _require(phase_status(start, "business_day")[0] and at >= start,
             "POSTCLOSE_REPLAY_FLOOR_REQUIRED")
    return day.isoformat()


def _exists(path):
    return path.exists() or path.is_symlink()


def _private_file(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        return _fd_private(fd, maximum)
    finally:
        os.close(fd)


def _epoch_contents(directory):
    _dir(directory)
    names = set()
    with os.scandir(directory) as entries:
        for item in entries:
            names.add(item.name)
            _require(len(names) <= 4 and item.name in {RAW, LOCK, MANIFEST, TEMP},
                     "UNKNOWN_EPOCH_FILE")
    _require({RAW, LOCK} <= names, "EPOCH_CONTENTS")
    _private_file(directory / LOCK, 4096)
    for name in (MANIFEST, TEMP):
        if name in names:
            _private_file(directory / name, MAX_MANIFEST)


def _inventory(parent):
    if not _exists(parent):
        return []
    _dir(parent)
    paths = []
    with os.scandir(parent) as entries:
        for item in entries:
            _require(len(paths) < MAX_EPOCHS and NAME.fullmatch(item.name), "INVENTORY_BOUND")
            path = Path(item.path)
            _dir(path)
            paths.append(path)
    return sorted(paths)


def _stable_digest(path, maximum):
    before = _private_file(path, maximum)
    _require(before.st_size > 0, "EMPTY_EVIDENCE")
    raw = _file_digest(path)
    after = _private_file(path, maximum)
    _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
             (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns), "EVIDENCE_CHANGED")
    return raw


def _proof(artifacts, directory, source_sha, source_tree):
    """No Journal writer or large source reads; only bounded own SQLite."""
    _epoch_contents(directory)
    path = directory / RAW
    raw = _stable_digest(path, 192 * 1024**2)
    binding = Journal.peek_binding(path)
    _require(binding.get("source_sha") == source_sha and binding.get("source_tree") == source_tree
             and _hex(source_sha, SHA40) and _hex(source_tree, SHA40)
             and _hex(binding.get("source_identity")) and _hex(binding.get("producer_epoch"))
             and directory.name == binding.get("session", "") + "-" + binding["producer_epoch"],
             "BINDING_MISMATCH")
    base = binding.get("base_producer_sequence")
    _require(type(base) is int and 0 <= base <= MAX_ATTEMPTS, "BASE_SEQUENCE")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        _require(db.execute("PRAGMA journal_mode").fetchone()[0] == "delete", "JOURNAL_MODE")
        names = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' LIMIT 7")}
        _require(names == {"binding", "cuts", "progress", "capture_attempt", "last_report", "bridge"},
                 "JOURNAL_SCHEMA")
        captured, count = db.execute(
            "SELECT COALESCE(MAX(seq),0),COUNT(*) FROM (SELECT seq FROM cuts LIMIT ?)",
            (MAX_CUTS + 1,)).fetchone()
        progress = db.execute("SELECT id,seq,head FROM progress LIMIT 2").fetchall()
        pending = db.execute("SELECT id,seq,reason FROM capture_attempt LIMIT 2").fetchall()
        bridge = db.execute("SELECT 1 FROM bridge LIMIT 1").fetchone()
        _require(bridge is None and len(progress) == 1 and progress[0][0] == 1
                 and type(captured) is int and 0 <= captured == count <= MAX_CUTS
                 and type(count) is int and type(progress[0][1]) is int and 0 <= progress[0][1] <= captured
                 and _hex(progress[0][2]), "JOURNAL_STATE")
        _require(len(pending) == 1, "UNRESOLVED_MARKER_REQUIRED")
        processed, head = progress[0][1:]
        latest = db.execute("SELECT sha FROM cuts WHERE seq=?", (processed,)).fetchone() if processed else (ZERO,)
        _require(latest is not None and latest[0] == head, "PROGRESS_HEAD")
        _require((pending[0][0] == 1 and type(pending[0][1]) is int
                                 and pending[0][1] == captured + 1
                                 and pending[0][2] in REASONS), "UNRESOLVED_MARKER")
    _require(raw == _stable_digest(path, 192 * 1024**2), "JOURNAL_CHANGED")
    paper = artifacts / "paper-operational-selection"
    session = binding["session"]
    selector = _path(paper, session, source_sha=source_sha, source_tree=source_tree)
    _require(not any(_exists(Path(str(selector) + suffix)) for suffix in ("-journal", "-wal", "-shm")),
             "SELECTOR_SIDECAR")
    selector_raw = _stable_digest(selector, MAX_BYTES)
    seal = planned_session_seal(paper, session, expected_source_identity=binding["source_identity"],
                                source_sha=source_sha, source_tree=source_tree)
    _require(seal.get("state") == "SEALED" and seal.get("complete") is False
             and seal.get("continuity_verified") is True
             and seal.get("epoch") == binding["producer_epoch"]
             and seal.get("source_sha") == source_sha and seal.get("source_tree") == source_tree
             and seal.get("session") == session and _hex(seal.get("seal_sha"))
             and _hex(seal.get("final_terminal_sha"))
             and type(seal.get("final_sequence")) is int
             and base + captured <= seal["final_sequence"] <= MAX_ATTEMPTS,
             "TERMINAL_INCOMPLETE_SEAL_REQUIRED")
    # The canonical seal above verifies every terminal payload and chain.
    # Independently require actual FAILED records; continuity=false alone is
    # insufficient authority to quarantine an otherwise committed cohort.
    with closing(sqlite3.connect(selector.as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        terminals = db.execute("SELECT terminal FROM attempts ORDER BY seq LIMIT ?", (MAX_ATTEMPTS + 1,)).fetchall()
        _require(len(terminals) == seal["final_sequence"], "SELECTOR_COUNT")
        states = [json.loads(row[0]).get("state") for row in terminals]
        committed, failed = states.count("COMMITTED"), states.count("FAILED")
        _require(committed + failed == len(states) and failed > 0, "FAILED_ATTEMPT_REQUIRED")
    _require(selector_raw == _stable_digest(selector, MAX_BYTES), "SELECTOR_CHANGED")
    return {
        "schema": SCHEMA, "state": "INCOMPLETE_CUSTODY_READY",
        "source_sha": source_sha, "source_tree": source_tree,
        "session": session, "producer_epoch": binding["producer_epoch"],
        "source_identity": binding["source_identity"],
        "seal_sha": seal["seal_sha"], "final_terminal_sha": seal["final_terminal_sha"],
        "final_sequence": seal["final_sequence"], "seal_complete": False,
        "committed_attempts": committed, "failed_attempts": failed,
        "continuity_verified": seal["continuity_verified"],
        "planned_base": base, "captured": captured, "processed": processed,
        "backlog": captured - processed,
        "unresolved_sequence": base + pending[0][1] if pending else None,
        "unresolved_reason": pending[0][2] if pending else None,
        "journal_head": head, **raw,
        "selector_sha256": selector_raw["raw_sha256"], "selector_bytes": selector_raw["raw_bytes"],
        "bridge_present": False, "learning_complete": False, "decision_effect": "NONE",
        "source_database_effect": "READ_ONLY", "real_orders_sent": 0, "provider_requests": 0,
        "external_custody": "NOT_CLAIMED", "disposal": "NOT_AUTHORIZED",
    }


def _plan(artifacts, directory, source_sha, source_tree):
    value = _proof(artifacts, directory, source_sha, source_tree)
    return {**value, "plan_sha256": digest(value)}


def _validate_plan(plan):
    _require(isinstance(plan, dict) and plan.get("schema") == SCHEMA
             and plan.get("state") == "INCOMPLETE_CUSTODY_READY"
             and _hex(plan.get("plan_sha256"))
             and digest({k: v for k, v in plan.items() if k != "plan_sha256"}) == plan["plan_sha256"]
             and _hex(plan.get("source_sha"), SHA40) and _hex(plan.get("source_tree"), SHA40)
             and _hex(plan.get("producer_epoch")) and isinstance(plan.get("session"), str)
             and NAME.fullmatch(plan["session"] + "-" + plan["producer_epoch"]), "PLAN_INVALID")


def _read_manifest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        _fd_private(stream.fileno(), MAX_MANIFEST)
        value = json.loads(stream.read(MAX_MANIFEST + 1))
    _require(isinstance(value, dict) and set(value) == {"plan", "manifest_sha256"}
             and digest(value["plan"]) == value["manifest_sha256"], "MANIFEST_INVALID")
    _validate_plan(value["plan"])
    return value["plan"]


def _prepare_manifest(directory, plan):
    target = directory / MANIFEST
    if _exists(target):
        _require(_read_manifest(target) == plan, "MANIFEST_CHANGED")
        _require(not _exists(directory / TEMP), "UNEXPECTED_TEMP")
        return
    temp = directory / TEMP
    if _exists(temp):
        # Only our bounded private staging file can be left by a crash;
        # never unlink original evidence.
        _private_file(temp, MAX_MANIFEST)
        temp.unlink()
    data = json.dumps({"plan": plan, "manifest_sha256": digest(plan)}, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()
    _require(len(data) <= MAX_MANIFEST, "MANIFEST_BOUND")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, target)
    _sync_dir(directory)
    _require(_read_manifest(target) == plan, "MANIFEST_READBACK")


def _paths(database, plan):
    _validate_plan(plan)
    artifacts = artifact_root(database)
    name = plan["session"] + "-" + plan["producer_epoch"]
    return artifacts, artifacts / ACTIVE / name, artifacts / CUSTODY / name


def _receipt(plan):
    value = {**plan, "state": "INCOMPLETE_CUSTODY_VERIFIED", "custody": "LOCAL_TERMINAL_INCOMPLETE"}
    return {**value, "receipt_sha256": digest(value)}


def plan_incomplete_custody(database, *, enabled, source_sha, source_tree, now=None):
    """Exact single current epoch; never create files, locks or directories."""
    session = _closed(now)
    _require(enabled is True, "LANE_DISABLED")
    artifacts = artifact_root(database)
    active = _inventory(artifacts / ACTIVE)
    _require(len(active) == 1, "EXACT_ACTIVE_EPOCH_REQUIRED")
    archived = _inventory(artifacts / CUSTODY)
    _require(len(archived) < MAX_EPOCHS and active[0].name not in {p.name for p in archived},
             "CUSTODY_COLLISION_OR_BOUND")
    plan = _plan(artifacts, active[0], source_sha, source_tree)
    _require(plan["session"] == session, "CURRENT_SESSION_REQUIRED")
    if _exists(active[0] / MANIFEST):
        _require(_read_manifest(active[0] / MANIFEST) == plan, "MANIFEST_CHANGED")
    return plan


def verify_incomplete_custody(database, *, plan, receipt=None):
    """Read-only exact post-rename proof, including original PAPER seal bytes."""
    artifacts, source, dest = _paths(database, plan)
    _require(not _exists(source) and dest in _inventory(dest.parent), "CUSTODY_LOCATION")
    _require(not _exists(dest / TEMP) and _read_manifest(dest / MANIFEST) == plan,
             "CUSTODY_MANIFEST")
    _require(_plan(artifacts, dest, plan["source_sha"], plan["source_tree"]) == plan,
             "CUSTODY_READBACK")
    observed = _receipt(plan)
    _require(receipt is None or receipt == observed, "RECEIPT_CHANGED")
    return observed


def commit_incomplete_custody(database, *, plan, now=None):
    """ONLY after caller proves exact predecessor retirement; no source writes."""
    session = _closed(now)
    artifacts, source, dest = _paths(database, plan)
    _require(plan["session"] == session, "CURRENT_SESSION_REQUIRED")
    if not _exists(source):
        observed = verify_incomplete_custody(database, plan=plan)
        # The first caller may have crashed immediately after rename.
        _sync_dir(source.parent)
        _sync_dir(dest.parent)
        _sync_dir(artifacts)
        return observed
    _require(not _exists(dest) and _inventory(source.parent) == [source], "CUSTODY_LOCATION")
    _epoch_contents(source)
    lock = os.open(source / LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        _fd_private(lock, 4096)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _require(_plan(artifacts, source, plan["source_sha"], plan["source_tree"]) == plan,
                 "PLAN_CHANGED")
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        _require(_dir(dest.parent).st_dev == _dir(source).st_dev == _dir(source.parent).st_dev,
                 "DEVICE_MISMATCH")
        _require(len(_inventory(dest.parent)) < MAX_EPOCHS and not _exists(dest), "CUSTODY_COLLISION_OR_BOUND")
        _require(_closed(now) == session, "CURRENT_SESSION_REQUIRED")
        _prepare_manifest(source, plan)
        _require(_closed(now) == session, "CURRENT_SESSION_REQUIRED")
        os.rename(source, dest)
        _sync_dir(source.parent)
        _sync_dir(dest.parent)
        _sync_dir(artifacts)
        return verify_incomplete_custody(database, plan=plan)
    finally:
        os.close(lock)
