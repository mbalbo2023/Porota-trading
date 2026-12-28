"""Shared PAPER report storage: no producer, evaluator, or component schema.

The historical filename is preserved to retain the existing artifact inode and
all its independent tables. Each caller owns exclusively the schema it passes
to writer; opening a report never initializes another component's tables.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sqlite3

from ak_byma_calendar import es_dia_habil_operativo
from rc6_workspace_identity_contract import checked_path
from rc6_workspace_path_policy import artifact_root, database_path
from co_market_sessions_hf6 import TZ, postclose_window
from rc6_sqlite_snapshot_contract import SnapshotError

DB_NAME = "counterfactual_learning.sqlite"  # Historical shared artifact; not a schema owner.
MAX_DECISION_RECEIPT_BYTES = 262144


def clock(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise SnapshotError("DECISION_TIMEZONE_MISSING")
    return result.astimezone(timezone.utc)


def latest_complete_session(at):
    """Resolve a completed audited session, including on a closed-market day.

    Publication still uses ``at`` as its knowledge clock. A deployment on a
    holiday must never attribute its new comparison to the previous close.
    """
    at = clock(at)
    for offset in range(32):
        day = at.astimezone(TZ).date() - timedelta(days=offset)
        if es_dia_habil_operativo(day) and at >= postclose_window(day)[0]:
            return day
    raise SnapshotError("POSTCLOSE_CALENDAR_SESSION_UNAVAILABLE")


def reports(source, root):
    return Path(root) if root is not None else artifact_root(source) / "reports"


def error_code(exc):
    code = str(exc)
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", code) else (
        getattr(exc, "sqlite_errorname", None) or type(exc).__name__.upper())


@contextmanager
def source_reader(path=None):
    source = database_path()
    if path is not None and Path(path).absolute() != source:
        raise SnapshotError("PAPER_SOURCE_DATABASE_UNVERIFIED")
    # A populated WAL without its SHM belongs to the writer's recovery path.
    # Never rebuild that index from the learning reader or ignore the live WAL.
    wal, shm = Path(str(source) + "-wal"), Path(str(source) + "-shm")
    if wal.exists() and wal.stat().st_size and not shm.exists():
        raise SnapshotError("PAPER_WAL_INDEX_UNAVAILABLE")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=.25)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        yield conn


def writer(path, *, schema):
    """Open the checked shared artifact, initializing only the caller schema.

    A caller that must first inspect a source guard may pass None and apply
    its own schema afterwards. There is no default schema and no other owner.
    """
    path = checked_path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    con = sqlite3.connect(checked_path(path).as_uri() + "?mode=rw", uri=True, timeout=2)
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA journal_mode=WAL")
        if schema is not None:
            con.executescript(schema)
        return con
    except BaseException:
        con.close()
        raise
