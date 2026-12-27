"""Private append-only legacy tenure observation cuts; no economic evaluation.

The journal stores only due-case exact catalog and latest native snapshot rows.
A report publication owns the cursor: an interrupted publication cannot advance
the cursor independently of the associated economic state. No raw cut is removed.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat

from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_dynamic_universe.common import digest, stamp
from porota_mode_manager import PAPER_DEFAULTS
from .deferred_learning import FREE_FLOOR_BYTES
from .persistence import EvidenceFiles

SCHEMA = "rc6.shadow.legacy-tenure-open-cut.v1"
DIRECTORY = "legacy-tenure-open-inputs"
JOURNAL = "cuts.sqlite"
GAP = "capture-gap.json"
CURSOR = "deferred_open_cursor"
MAX_BYTES = 96 * 1024**2
MAX_CUT_BYTES = 8 * 1024**2
MAX_CUTS = 4096
MAX_REPLAY_PER_CALL = 4
ZERO = "0" * 64
HEX = re.compile("[0-9a-f]{64}\\Z")
SETTINGS = ("PAPER_MAX_POSITION_PCT", "PAPER_MAX_TOTAL_EXPOSURE_PCT",
            "PAPER_INITIAL_CAPITAL_ARS", "PAPER_INITIAL_CAPITAL_USD",
            "PAPER_INITIAL_CAPITAL_USD_MEP", "PAPER_INITIAL_CAPITAL_USD_CCL")
FEE_SETTINGS = tuple(f"FEE_{family}_{field}" for family in ("ACCIONES", "CEDEARS", "ETFS")
                     for field in ("COMISION", "DERECHO", "DERECHO_SOBRE_PRIMA"))
BUILD_HASH = re.compile(r"[0-9a-f]{40}\Z")


def binding():
    # Capture actual policy inputs, not an inferred or current replay value.
    from au_fee_schedule import IVA_PCT
    from decimal import getcontext
    context = getcontext()
    return {"source_sha": os.getenv("POROTA_BUILD_SHA"),
            "source_tree": os.getenv("POROTA_CANDIDATE_TREE_SHA"),
            "settings": {k: os.getenv(k, PAPER_DEFAULTS.get(k)) for k in SETTINGS},
            "fees": {k: os.getenv(k) for k in FEE_SETTINGS},
            "vat": str(IVA_PCT),
            "decimal_context": {"prec": context.prec, "rounding": context.rounding,
                                "Emax": context.Emax, "Emin": context.Emin,
                                "clamp": context.clamp,
                                "traps": sorted(k.__name__ for k, v in context.traps.items() if v)}}


def _private(path, *, directory=False):
    info = path.lstat()
    required = stat.S_ISDIR if directory else stat.S_ISREG
    if (not required(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or (not directory and (info.st_nlink != 1 or info.st_size > MAX_BYTES))):
        raise ValueError("TENURE_DEFERRED_PRIVATE_PATH")
    return info


def _directory(files, create=False):
    if files.root.name != "dynamic-shadow" or files.lock is None:
        raise ValueError("SHADOW_LEGACY_TENURE_OWNER_REQUIRED")
    root = files.root / DIRECTORY
    if not root.exists() and not root.is_symlink():
        if not create:
            return None
        if shutil.disk_usage(files.root).free < FREE_FLOOR_BYTES + 2 * MAX_BYTES:
            raise ValueError("TENURE_DEFERRED_FREE_FLOOR")
        root.mkdir(mode=0o700)
        fd = os.open(files.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try: os.fsync(fd)
        finally: os.close(fd)
    _private(root, directory=True)
    return root


@contextmanager
def _database(files, *, create=False):
    root = _directory(files, create=create)
    if root is None:
        yield None
        return
    path = root / JOURNAL
    if not path.exists() and not path.is_symlink():
        if not create:
            yield None
            return
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try: os.fsync(directory_fd)
        finally: os.close(directory_fd)
    _private(path)
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            _private(sidecar)
    # Replay need not mutate the journal; use rw for rollback recovery only,
    # and disallow SQL writes on the replay/status connection.
    conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=.005)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA busy_timeout=5")
        if create:
            if shutil.disk_usage(root).free < FREE_FLOOR_BYTES + 2 * MAX_BYTES:
                raise ValueError("TENURE_DEFERRED_FREE_FLOOR")
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
            page = conn.execute("PRAGMA page_size").fetchone()[0]
            if conn.execute("PRAGMA page_count").fetchone()[0] * page > MAX_BYTES:
                raise ValueError("TENURE_DEFERRED_PHYSICAL_CAP")
            conn.execute("PRAGMA max_page_count=" + str(MAX_BYTES // page))
            conn.execute("""CREATE TABLE IF NOT EXISTS cuts(
                seq INTEGER PRIMARY KEY CHECK(seq>0),
                sha TEXT NOT NULL UNIQUE, prev TEXT NOT NULL,
                observed_at TEXT NOT NULL, dataset TEXT NOT NULL, body BLOB NOT NULL)""")
            # Append-only durable evidence. No consumer may mutate raw cuts.
            conn.execute("""CREATE TRIGGER IF NOT EXISTS cuts_no_update BEFORE UPDATE ON cuts
                BEGIN SELECT RAISE(ABORT,'TENURE_DEFERRED_IMMUTABLE'); END""")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS cuts_no_delete BEFORE DELETE ON cuts
                BEGIN SELECT RAISE(ABORT,'TENURE_DEFERRED_IMMUTABLE'); END""")
            conn.commit()
        else:
            conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        conn.close()


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def record_gap(files, at, reason, *, retention_pressure=False):
    """A bounded durable non-completeness receipt, never a substitute result."""
    root = _directory(files, create=True)
    gap_files = EvidenceFiles(root, protected=files.protected, maximum_bytes=MAX_BYTES*2,
                              payload_limit=8192)
    with gap_files as owner:
        old = owner.read(GAP) or {}
        # A single bounded receipt; preserve the first missed capture.
        if old.get("retention_pressure"):
            return
        owner.write(GAP, {"first_at": old.get("first_at", stamp(at).isoformat()),
                          "last_at": stamp(at).isoformat(), "count": old.get("count", 0)+1,
                          "last_reason": reason, "state": "NO_VERIFICADO_CAPTURE_GAP",
                          "retention_pressure": retention_pressure,
                          "subsequent_capture": ("BLOCKED_UNTIL_VERIFIED_RETENTION_REVIEW"
                                                 if retention_pressure else "ALLOWED")})


def capture(files, dataset, at, rows):
    at = stamp(at)
    if byma_paper_spot_phase(at) != "OPEN":
        raise ValueError("TENURE_DEFERRED_CAPTURE_CLOCK")
    gap = capture_gaps(files)
    if gap and gap.get("retention_pressure"):
        return {"status": "NO_VERIFICADO_RETENTION_PRESSURE", "captured": 0}
    body = {"schema": SCHEMA, "dataset": dataset, "as_of": at.isoformat(),
            "binding": binding(), "rows": rows, "real_orders_sent": 0,
            "entry_authority": False}
    if (not isinstance(dataset, str) or not HEX.fullmatch(dataset)
            or any(not BUILD_HASH.fullmatch(str(body["binding"][k])) for k in ("source_sha", "source_tree"))):
        record_gap(files, at, "TENURE_DEFERRED_SOURCE_BINDING_UNVERIFIED")
        return {"status": "NO_VERIFICADO_CAPTURE_GAP", "captured": 0}
    raw = _encode(body)
    if len(raw) > MAX_CUT_BYTES:
        record_gap(files, at, "TENURE_DEFERRED_CUT_CAP")
        return {"status": "NO_VERIFICADO_CAPTURE_GAP", "captured": 0}
    try:
        with _database(files, create=True) as conn:
            conn.execute("BEGIN IMMEDIATE")
            tail = conn.execute("SELECT seq,sha,observed_at,dataset FROM cuts ORDER BY seq DESC LIMIT 1").fetchone()
            if tail and (tail[3] != dataset or stamp(tail[2]) > at):
                raise ValueError("TENURE_DEFERRED_SOURCE_CONTINUITY")
            seq, prev = (tail[0]+1, tail[1]) if tail else (1, ZERO)
            # Multiple exact cuts in a single second can contain distinct latest
            # snapshots. Only byte-identical tail retries are idempotent.
            if tail and tail[2] == at.isoformat():
                old = conn.execute("SELECT body FROM cuts WHERE seq=?", (tail[0],)).fetchone()[0]
                if old == raw:
                    return {"status": "CAPTURED_IDENTICAL_RETRY", "captured": 0, "sequence": tail[0]}
            if seq > MAX_CUTS:
                raise ValueError("TENURE_DEFERRED_CUT_COUNT_CAP")
            sha = digest([seq, prev, body])
            conn.execute("INSERT INTO cuts VALUES(?,?,?,?,?,?)",
                         (seq, sha, prev, at.isoformat(), dataset, raw))
            conn.commit()
            return {"status": "CAPTURED_RAW_ONLY", "captured": len(rows), "sequence": seq, "sha256": sha}
    except (sqlite3.Error, ValueError) as exc:
        # Keep existing raw inputs intact. Never silently mark replay complete.
        reason = str(exc) if str(exc).startswith("TENURE_DEFERRED_") else "TENURE_DEFERRED_SQLITE_CAPTURE_FAILED"
        retention = (reason in {"TENURE_DEFERRED_CUT_COUNT_CAP", "TENURE_DEFERRED_PHYSICAL_CAP"}
                     or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL)
        if retention:
            reason = "TENURE_DEFERRED_RETENTION_PRESSURE"
        record_gap(files, at, reason, retention_pressure=retention)
        return {"status": "NO_VERIFICADO_RETENTION_PRESSURE" if retention else "NO_VERIFICADO_CAPTURE_GAP",
                "captured": 0, "reason": reason}


def _position(conn, previous):
    cursor = previous.get(CURSOR, {"sequence": 0, "sha256": ZERO, "gap_count": 0})
    if (not isinstance(cursor, dict) or type(cursor.get("sequence")) is not int
            or not 0 <= cursor["sequence"] <= MAX_CUTS or not HEX.fullmatch(str(cursor.get("sha256")))
            or type(cursor.get("gap_count")) is not int or cursor["gap_count"] < 0):
        raise ValueError("TENURE_DEFERRED_CURSOR_INVALID")
    seq, sha = cursor["sequence"], cursor["sha256"]
    tail = conn.execute("SELECT COALESCE(MAX(seq),0) FROM cuts").fetchone()[0]
    if seq > tail or (seq == 0 and sha != ZERO):
        raise ValueError("TENURE_DEFERRED_CURSOR_INVALID")
    if seq and conn.execute("SELECT sha FROM cuts WHERE seq=?", (seq,)).fetchone() != (sha,):
        raise ValueError("TENURE_DEFERRED_CURSOR_INVALID")
    return cursor, tail


def pending(files, previous):
    with _database(files) as conn:
        if conn is None:
            if previous and CURSOR in previous:
                raise ValueError("TENURE_DEFERRED_CURSOR_JOURNAL_MISSING")
            return 0
        if previous is None:
            raise ValueError("TENURE_DEFERRED_PRIOR_REPORT_MISSING")
        cursor, tail = _position(conn, previous)
        return tail - cursor["sequence"]


def next_cut(files, previous):
    """Verify exact next immutable cut; no scan/decode of the entire backlog."""
    with _database(files) as conn:
        if conn is None:
            if previous and CURSOR in previous:
                raise ValueError("TENURE_DEFERRED_CURSOR_JOURNAL_MISSING")
            return None
        cursor, tail = _position(conn, previous)
        seq = cursor["sequence"] + 1
        if seq > tail:
            return None
        row = conn.execute("SELECT sha,prev,observed_at,dataset,body FROM cuts WHERE seq=? AND length(body)<=?",
                           (seq, MAX_CUT_BYTES)).fetchone()
        if row is None or row[1] != cursor["sha256"] or not HEX.fullmatch(row[0]):
            raise ValueError("TENURE_DEFERRED_CHAIN_INVALID")
        sha, prev, at, dataset, raw = row
        body = json.loads(raw)
        if (body.get("schema") != SCHEMA or body.get("as_of") != at or body.get("dataset") != dataset
                or body.get("entry_authority") is not False or body.get("real_orders_sent") != 0
                or byma_paper_spot_phase(stamp(at)) != "OPEN"
                or _encode(body) != raw or digest([seq, prev, body]) != sha):
            raise ValueError("TENURE_DEFERRED_CHAIN_INVALID")
        return cursor, seq, sha, body, tail-seq


def capture_gaps(files):
    root = _directory(files)
    if root is None:
        return None
    return EvidenceFiles(root, protected=files.protected, payload_limit=8192).read(GAP)
