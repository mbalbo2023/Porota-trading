"""SHADOW-only clocked compatibility observations, captured OPEN, replayed CLOSED.

The native source bytes (including fallback candidates, in exactly the
selector's order) are copied, never decoded or modelled during OPEN.  Each
applied cut and the existing family journal mutation commit atomically in
one private SQLite transaction.  No provider call, PAPER DB access, timer
or authority is introduced. A limit or unverified observation is a
durable typed gap, never an invented financial result.
"""
from collections import OrderedDict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import time
import zlib

from co_market_sessions_hf6 import byma_paper_spot_open, TZ
from .learning_clock import downstream_learning_closed
from rc6_dynamic_universe.common import digest, stamp
from . import family_execution as family

SCHEMA = "rc6.shadow-legacy-family-observation.v1"
SOURCES = ("IOL_FAMILY_REFERENCE", "IOL_MCP")
FILE_BYTES = 8 * 1024**2  # same as worker._json_input
CUT_BYTES = 16 * 1024**2
STORED_BYTES = 128 * 1024**2
PHYSICAL_BYTES = 256 * 1024**2
FREE_FLOOR = 2 * 1024**3 + 2 * PHYSICAL_BYTES
MAX_CUTS = 20480
MAX_PATHS = 8
# A token contains concrete kernel metadata, never a model or source clock.
TOKEN_LIMIT = 64
_FILE_DIGESTS = OrderedDict()
_NEGATIVE_CAPS = OrderedDict()
CAPTURE_SECONDS = 1.0
REPLAY_SECONDS = 2.0
ZERO = "0" * 64
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
GAPS = {
    "SOURCE_BUDGET", "CAPTURE_DEADLINE", "SOURCE_CHANGED", "DISK_RESERVE",
    "STORED_CAP", "PHYSICAL_CAP", "CUT_CAP", "CLOCK_REGRESSION",
    "RELEASE_UNVERIFIED", "BASELINE_CHANGED", "RELEASE_MISMATCH",
    "DATASET_MISMATCH", "CUT_UNVERIFIED", "REPLAY_INVALID", "REPLAY_BUDGET",
}


class Gap(ValueError):
    def __init__(self, reason):
        if reason not in GAPS:
            raise ValueError("SHADOW_LEGACY_FAMILY_GAP_INVALID")
        super().__init__(reason)


def _require(ok, reason):
    if not ok:
        raise Gap(reason)


def _deadline(deadline, reason="CAPTURE_DEADLINE"):
    _require(time.monotonic() < deadline, reason)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _owner(files):
    if files.root.name != "dynamic-shadow":
        raise ValueError("SHADOW_LEGACY_FAMILY_OWNER_REQUIRED")
    return files.path(family.JOURNAL)


def _release():
    return os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA")


def _valid_release(pair):
    return all(isinstance(value, str) and HEX40.fullmatch(value) for value in pair)


def _sqlite(path):
    # This lane can use only the already existing private family journal.
    # The owning EvidenceFiles lock serializes capture/replay/full publish.
    if path.is_symlink() or not path.is_file():
        raise ValueError("SHADOW_LEGACY_FAMILY_JOURNAL_REQUIRED")
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=.005)
    connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, FILE_BYTES + 65536)
    return connection


def _initialize(connection):
    # Explicit statements: SQLite executescript commits an open transaction.
    connection.execute("""CREATE TABLE IF NOT EXISTS legacy_family_meta(
        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL,
        expected_revision INTEGER, anchor_revision INTEGER,
        overflow_gaps INTEGER NOT NULL DEFAULT 0, last_gap TEXT,
        stored_bytes INTEGER NOT NULL DEFAULT 0)""")
    connection.execute("INSERT OR IGNORE INTO legacy_family_meta(id,revision) VALUES(1,0)")
    connection.execute("""CREATE TABLE IF NOT EXISTS legacy_family_blob(
        sha TEXT PRIMARY KEY, raw_bytes INTEGER NOT NULL, stored BLOB NOT NULL) WITHOUT ROWID""")
    connection.execute("""CREATE TABLE IF NOT EXISTS legacy_family_cut(
        id INTEGER PRIMARY KEY, body TEXT NOT NULL, sha TEXT NOT NULL,
        at TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('CAPTURED','APPLIED','GAP')),
        reason TEXT, outcome TEXT)""")
    connection.execute("CREATE INDEX IF NOT EXISTS legacy_family_pending ON legacy_family_cut(state,id)")
    # A family journal mutation by an incumbent/full publisher or another
    # release invalidates unapplied observations instead of silently replaying
    # against a different financial starting state.
    for operation in ("INSERT", "UPDATE", "DELETE"):
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS legacy_family_revision_{operation.lower()}
            AFTER {operation} ON family_cases BEGIN
            UPDATE legacy_family_meta SET revision=revision+1 WHERE id=1; END""")


def _active(connection, dataset):
    return connection.execute("""SELECT 1 FROM family_cases AS o
        WHERE o.dataset=? AND o.state='OPEN' AND o.family IN ('FCI','BONOS','LETRAS','OBLIGACIONES')
        AND NOT EXISTS (SELECT 1 FROM family_cases AS c
            WHERE (c.dataset,c.family,c.instrument,c.currency,c.reference,c.state)=
                  (o.dataset,o.family,o.instrument,o.currency,o.reference,'CLOSED'))
        LIMIT 1""", (dataset,)).fetchone() is not None


def _meta(connection):
    return connection.execute("""SELECT revision,expected_revision,anchor_revision,
        overflow_gaps,last_gap FROM legacy_family_meta WHERE id=1""").fetchone()


def _summary(connection):
    counts = dict(connection.execute("SELECT state,COUNT(*) FROM legacy_family_cut GROUP BY state"))
    _, _, _, overflow, last_gap = _meta(connection)
    gaps = counts.get("GAP", 0) + overflow
    pending = counts.get("CAPTURED", 0)
    return {"status": "BACKLOG" if pending else ("PARTIAL_GAP" if gaps else "DRAINED"),
            "backlog": pending, "active": bool(pending), "applied": counts.get("APPLIED", 0),
            "gaps": gaps, "last_gap": last_gap, "entry_authority": False, "provider_requests": 0}


def _size(connection):
    return connection.execute("PRAGMA page_count").fetchone()[0] * connection.execute("PRAGMA page_size").fetchone()[0]


def _note_gap(connection, at, reason):
    connection.execute("UPDATE legacy_family_meta SET last_gap=? WHERE id=1",
                       (json.dumps({"at": at.isoformat(), "reason": reason}, sort_keys=True),))


def _overflow(connection, at, reason):
    _note_gap(connection, at, reason)
    connection.execute("UPDATE legacy_family_meta SET overflow_gaps=overflow_gaps+1 WHERE id=1")


def _token(info):
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


def _remember(cache,key,value):
    cache[key]=value
    cache.move_to_end(key)
    while len(cache)>TOKEN_LIMIT:
        cache.popitem(last=False)


def _frame(connection,path,deadline,remaining,journal_token,stored):
    # Match worker._json_input's missing/invalid candidate fallback. No model
    # or JSON decode OPEN. An unchanged kernel descriptor token can reuse an
    # existing persisted blob, but not an evaluated observation or old clock.
    path = Path(path)
    _deadline(deadline)
    try:
        if not path.is_file() or path.stat().st_size > FILE_BYTES:
            return None
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NONBLOCK),"rb") as stream:
            before=os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size>FILE_BYTES:
                return None
            _require(before.st_size<=remaining,"SOURCE_BUDGET")
            token=_token(before)
            key=_FILE_DIGESTS.get(token)
            if key is not None:
                row=connection.execute("SELECT raw_bytes FROM legacy_family_blob WHERE sha=?",(key,)).fetchone()
                if row and row[0]==before.st_size:
                    _require(_token(os.fstat(stream.fileno()))==token,"SOURCE_CHANGED")
                    _deadline(deadline)
                    _FILE_DIGESTS.move_to_end(token)
                    return token,key,before.st_size,None
            # Storage is terminal for an unknown new blob. If exact bytes
            # were already durably identified above they remain usable.
            _require(stored<STORED_BYTES,"STORED_CAP")
            current_size=_size(connection)
            _require(current_size+65536<PHYSICAL_BYTES,"PHYSICAL_CAP")
            negative=_NEGATIVE_CAPS.get((journal_token,token))
            if negative:
                reason,threshold=negative
                current=stored if reason=="STORED_CAP" else current_size
                if current>=threshold:
                    _require(_token(os.fstat(stream.fileno()))==token,"SOURCE_CHANGED")
                    raise Gap(reason)
            raw=stream.read(min(FILE_BYTES,remaining)+1)
            after=os.fstat(stream.fileno())
            _require(_token(after)==token and len(raw)==before.st_size and len(raw)<=remaining,
                     "SOURCE_CHANGED")
            _deadline(deadline)
            return token,_sha(raw),len(raw),raw
    except OSError:
        return None


def _capture_sources(connection, paths, deadline, journal_token):
    frames = {}
    charged = 0
    stored = connection.execute("SELECT stored_bytes FROM legacy_family_meta WHERE id=1").fetchone()[0]
    _require(type(stored) is int and 0<=stored<=STORED_BYTES,"STORED_CAP")
    for source in SOURCES:
        candidates = paths.get(source, ())
        _require(len(candidates) <= MAX_PATHS, "SOURCE_BUDGET")
        frames[source] = []
        for path in candidates:
            frame = _frame(connection,path,deadline,CUT_BYTES-charged,journal_token,stored)
            if frame is None:
                continue
            token,key,size,raw=frame
            charged+=size
            frames[source].append(key)
            if raw is None:  # exact descriptor token, proven persisted blob
                continue
            row=connection.execute("SELECT raw_bytes FROM legacy_family_blob WHERE sha=?",(key,)).fetchone()
            if row:
                _require(row[0]==size,"CUT_UNVERIFIED")
                _remember(_FILE_DIGESTS,token,key)
                continue
            packed=zlib.compress(raw,1)
            _deadline(deadline)
            physical=_size(connection)
            if stored+len(packed)>STORED_BYTES:
                _remember(_NEGATIVE_CAPS,(journal_token,token),("STORED_CAP",stored))
                raise Gap("STORED_CAP")
            if physical+len(packed)+65536>PHYSICAL_BYTES:
                _remember(_NEGATIVE_CAPS,(journal_token,token),("PHYSICAL_CAP",physical))
                raise Gap("PHYSICAL_CAP")
            connection.execute("INSERT INTO legacy_family_blob VALUES(?,?,?)",(key,size,packed))
            _remember(_FILE_DIGESTS,token,key)
            stored+=len(packed)
            connection.execute("UPDATE legacy_family_meta SET stored_bytes=? WHERE id=1",(stored,))
    _deadline(deadline)
    return frames


def _body(at, dataset, release, sequence, previous_sha, anchor, frames, reason=None):
    return {"schema": SCHEMA, "seq": sequence, "prev_sha": previous_sha, "at": at.isoformat(),
            "session": at.astimezone(TZ).date().isoformat(), "dataset": dataset,
            "source_sha": release[0], "source_tree": release[1], "anchor_revision": anchor,
            "frames": frames, "capture_gap": reason}


def _insert(connection, body, reason):
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    connection.execute("INSERT INTO legacy_family_cut VALUES(?,?,?,?,?,?,NULL)",
                       (body["seq"], raw, digest(body), body["at"], "GAP" if reason else "CAPTURED", reason))


def capture(files, source_paths, at, *, dataset):
    """Capture one real OPEN poll only when existing family positions remain."""
    try:
        return _capture(files,source_paths,at,dataset=dataset)
    except sqlite3.OperationalError as exc:
        if getattr(exc,"sqlite_errorcode",None)!=sqlite3.SQLITE_INTERRUPT:
            raise
        # An interrupted INSERT can abort the entire transaction. The original
        # cut cannot be reconstructed; a fresh bounded metadata transaction
        # records that lost opportunity (never a synthetic observation).
        path=_owner(files)
        with closing(_sqlite(path)) as connection,connection:
            connection.execute("BEGIN IMMEDIATE")
            _initialize(connection)
            _overflow(connection,stamp(at),"CAPTURE_DEADLINE")
            return {"capture":"GAP","reason":"CAPTURE_DEADLINE",**_summary(connection)}


def _capture(files, source_paths, at, *, dataset):
    path = _owner(files)
    at = stamp(at)
    if not byma_paper_spot_open(at) or not path.is_file():
        return {"status": "NOT_DUE", "backlog": 0, "active": False}
    if not isinstance(dataset, str) or HEX64.fullmatch(dataset) is None:
        raise ValueError("SHADOW_LEGACY_FAMILY_DATASET_INVALID")
    deadline = time.monotonic() + CAPTURE_SECONDS
    with closing(_sqlite(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        if not _active(connection, dataset):
            return {"status": "NO_EXISTING_CASES", "backlog": 0, "active": False}
        _initialize(connection)
        revision, expected, anchor, _, _ = _meta(connection)
        last = connection.execute("SELECT id,sha,at FROM legacy_family_cut ORDER BY id DESC LIMIT 1").fetchone()
        seq, previous_sha = (last[0]+1,last[1]) if last else (1,ZERO)
        release = _release()
        max_at = connection.execute("SELECT MAX(at) FROM legacy_family_cut").fetchone()[0]
        if max_at and stamp(max_at) == at:
            return {"capture": "ALREADY_CAPTURED", **_summary(connection)}
        if seq > MAX_CUTS:
            _overflow(connection, at, "CUT_CAP")
            return {"capture": "GAP", "reason": "CUT_CAP", **_summary(connection)}
        pending = connection.execute("SELECT 1 FROM legacy_family_cut WHERE state='CAPTURED' LIMIT 1").fetchone()
        if not pending:
            expected = anchor = revision
            connection.execute("UPDATE legacy_family_meta SET expected_revision=?,anchor_revision=? WHERE id=1",
                               (revision,revision))
        connection.execute("SAVEPOINT capture_inputs")
        try:
            _require(_valid_release(release), "RELEASE_UNVERIFIED")
            _require(not max_at or stamp(max_at) < at, "CLOCK_REGRESSION")
            _require(revision == expected, "BASELINE_CHANGED")
            _require(shutil.disk_usage(path.parent).free >= FREE_FLOOR, "DISK_RESERVE")
            journal_stat=path.stat()
            frames = _capture_sources(connection,source_paths,deadline,(journal_stat.st_dev,journal_stat.st_ino))
            _deadline(deadline)
            _insert(connection, _body(at,dataset,release,seq,previous_sha,anchor,frames), None)
            _require(_size(connection)<=PHYSICAL_BYTES,"PHYSICAL_CAP")
            connection.execute("RELEASE capture_inputs")
            return {"capture": "CAPTURED", **_summary(connection)}
        except Gap as exc:
            connection.set_progress_handler(None,0)
            connection.execute("ROLLBACK TO capture_inputs")
            connection.execute("RELEASE capture_inputs")
            reason = str(exc)
            _insert(connection, _body(at,dataset,release,seq,previous_sha,anchor,{},reason), reason)
            _note_gap(connection, at, reason)
            return {"capture": "GAP", "reason": reason, **_summary(connection)}


def _decode(connection, frames, deadline):
    _require(isinstance(frames,dict) and set(frames)==set(SOURCES), "CUT_UNVERIFIED")
    sources = {}
    charged = 0
    for source in SOURCES:
        keys = frames[source]
        _require(isinstance(keys,list) and len(keys)<=MAX_PATHS, "CUT_UNVERIFIED")
        for key in keys:
            _deadline(deadline,"REPLAY_BUDGET")
            _require(isinstance(key,str) and HEX64.fullmatch(key), "CUT_UNVERIFIED")
            row = connection.execute("SELECT raw_bytes,stored FROM legacy_family_blob WHERE sha=?", (key,)).fetchone()
            _require(row and 0<=row[0]<=FILE_BYTES and charged+row[0]<=CUT_BYTES, "CUT_UNVERIFIED")
            charged += row[0]
            try:
                inflater = zlib.decompressobj()
                raw = inflater.decompress(row[1], row[0]+1)
                _require(inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail
                         and len(raw)==row[0] and _sha(raw)==key, "CUT_UNVERIFIED")
            except zlib.error as exc:
                raise Gap("CUT_UNVERIFIED") from exc
            if source in sources:
                continue
            try:
                decoded = json.loads(raw)
            except (ValueError,TypeError):
                continue
            if decoded is not None and source not in sources:
                sources[source] = decoded
    return sources


def _verified_body(connection, row, dataset, actual, release, anchor):
    seq, encoded, sha, original = row
    body = json.loads(encoded)
    prior = connection.execute("SELECT sha FROM legacy_family_cut WHERE id=?", (seq-1,)).fetchone()
    _require(isinstance(body,dict) and set(body)=={"schema","seq","prev_sha","at","session","dataset",
             "source_sha","source_tree","anchor_revision","frames","capture_gap"}
             and digest(body)==sha and body.get("schema")==SCHEMA
             and body.get("seq")==seq and body.get("prev_sha")==(prior[0] if prior else ZERO)
             and (seq==1 or prior is not None) and body.get("at")==original
             and body.get("capture_gap") is None and body.get("anchor_revision")==anchor,
             "CUT_UNVERIFIED")
    at = stamp(original)
    _require(at<=actual and byma_paper_spot_open(at) and body.get("session")==at.astimezone(TZ).date().isoformat(),
             "CUT_UNVERIFIED")
    _require(body.get("dataset")==dataset, "DATASET_MISMATCH")
    _require(_valid_release(release) and (body.get("source_sha"),body.get("source_tree"))==release, "RELEASE_MISMATCH")
    return body,at


def drain(files, at, *, dataset, clock=None, max_cuts=8, max_seconds=12.0):
    """Replay original OPEN observations in CLOSED order; no source requery.

    A cut's financial effects and its APPLIED marker share a transaction.
    Crash or commit failure leaves both unapplied. A typed gap preserves the
    original bytes and permits later genuine observations to be considered.
    """
    path = _owner(files)
    actual = stamp(at)
    clock = clock or (lambda: actual)
    if not downstream_learning_closed(actual) or not path.is_file():
        return {"status":"NOT_DUE", "backlog":0, "active":False}
    if not (type(max_cuts) is int and 1<=max_cuts<=32 and 0<max_seconds<=30):
        raise ValueError("SHADOW_LEGACY_FAMILY_REPLAY_BOUND")
    deadline = time.monotonic()+max_seconds
    for _ in range(max_cuts):
        if time.monotonic() >= deadline or not downstream_learning_closed(stamp(clock())):
            break
        row=None
        try:
            with closing(_sqlite(path)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='legacy_family_cut'").fetchone():
                    return {"status":"DRAINED", "backlog":0, "active":False, "gaps":0, "applied":0}
                row=connection.execute("SELECT id,body,sha,at FROM legacy_family_cut WHERE state='CAPTURED' ORDER BY id LIMIT 1").fetchone()
                if row is None:
                    return _summary(connection)
                revision,expected,anchor,_,_ = _meta(connection)
                subdeadline=min(deadline,time.monotonic()+REPLAY_SECONDS)
                connection.set_progress_handler(lambda: int(time.monotonic()>=subdeadline),1000)
                connection.execute("SAVEPOINT replay_cut")
                try:
                    _require(revision==expected,"BASELINE_CHANGED")
                    body,original=_verified_body(connection,row,dataset,stamp(clock()),_release(),anchor)
                    inputs=lambda: _decode(connection,body["frames"],subdeadline)
                    result=family._continue_on_connection(connection,inputs,original,dataset,subdeadline)
                    _require(result["status"]!="LEGACY_CASE_BUDGET_EXCEEDED","REPLAY_BUDGET")
                    if not downstream_learning_closed(stamp(clock())):
                        connection.set_progress_handler(None,0)
                        connection.execute("ROLLBACK TO replay_cut")
                        connection.execute("RELEASE replay_cut")
                        return _summary(connection)
                    _deadline(subdeadline,"REPLAY_BUDGET")
                    connection.execute("UPDATE legacy_family_cut SET state='APPLIED',outcome=? WHERE id=?",
                                       (json.dumps(result,sort_keys=True,separators=(",",":")),row[0]))
                    connection.execute("UPDATE legacy_family_meta SET expected_revision=revision WHERE id=1")
                    connection.execute("RELEASE replay_cut")
                except (Gap,ValueError,TypeError,KeyError,ArithmeticError,RecursionError) as exc:
                    connection.set_progress_handler(None,0)
                    connection.execute("ROLLBACK TO replay_cut")
                    connection.execute("RELEASE replay_cut")
                    reason=str(exc) if isinstance(exc,Gap) else (
                        "REPLAY_BUDGET" if str(exc)=="SHADOW_LEGACY_CASE_BUDGET_EXCEEDED" else "REPLAY_INVALID")
                    connection.execute("UPDATE legacy_family_cut SET state='GAP',reason=? WHERE id=?",(reason,row[0]))
                    _note_gap(connection,stamp(row[3]),reason)
        except sqlite3.OperationalError as exc:
            if getattr(exc,"sqlite_errorcode",None)!=sqlite3.SQLITE_INTERRUPT or row is None:
                raise
            # The original atomic replay transaction has rolled back. Mark
            # the same still-pending cut, not its successor, as a gap.
            with closing(_sqlite(path)) as connection,connection:
                connection.execute("BEGIN IMMEDIATE")
                if connection.execute("UPDATE legacy_family_cut SET state='GAP',reason='REPLAY_BUDGET' "
                                      "WHERE id=? AND sha=? AND state='CAPTURED'",(row[0],row[2])).rowcount:
                    _note_gap(connection,stamp(row[3]),"REPLAY_BUDGET")
    with closing(_sqlite(path)) as connection:
        return _summary(connection)


def replay_status(files):
    """Read bounded aggregate receipts only; never reevaluate a family case."""
    path = _owner(files)
    if not path.is_file():
        return None
    try:
        with closing(_sqlite(path)) as connection:
            connection.execute("PRAGMA query_only=ON")
            deadline = time.monotonic() + .25
            connection.set_progress_handler(lambda: int(time.monotonic() > deadline),1000)
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='legacy_family_cut'").fetchone():
                return None
            result = _summary(connection)
            return {k: result[k] for k in ("status","backlog","applied","gaps")}
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError):
        return {"status":"NO_VERIFICADO"}
