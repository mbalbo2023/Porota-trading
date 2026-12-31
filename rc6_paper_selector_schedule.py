"""Bounded PAPER planned-attempt ledger; diagnostic only, never entry authority.

Every OPEN calculation has a write-ahead STARTED marker. COMMITTED binds
exact published operational receipt. A failure/crash is retained, not skipped.
Only the afterhours learner consumes this optional, independent ledger.
"""
from contextlib import closing
from datetime import date, datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat

from co_market_sessions_hf6 import TZ, BYMA_PAPER_SPOT_CLOSE, byma_paper_spot_open
from rc6_dynamic_universe.common import digest, stamp

SCHEMA = "rc6.paper-selector-planned-attempt.v1"
SEAL_SCHEMA = "rc6.paper-selector-planned-seal.v1"
META_SCHEMA = "rc6.paper-selector-planned-epoch.v1"
MAX_ATTEMPTS = 2048
MAX_BYTES = 8*1024**2
MAX_STORAGE_ENTRIES = 4096
RESERVE = 2*1024**3
ZERO = "0"*64
ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError, EOFError)


def _hex(value, n=64):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{n}}}", value) is not None


def _coordinates(session, *, source_sha=None, source_tree=None):
    if not isinstance(session, str) or date.fromisoformat(session).isoformat()!=session:
        raise ValueError("PAPER_PLANNED_SESSION_INVALID")
    release = source_sha if source_sha is not None else os.getenv("POROTA_BUILD_SHA")
    tree = source_tree if source_tree is not None else os.getenv("POROTA_CANDIDATE_TREE_SHA")
    if not _hex(release,40) or not _hex(tree,40):
        raise ValueError("PAPER_PLANNED_RELEASE_INVALID")
    return {"session":session,"source_sha":release,"source_tree":tree}


def _directory(root):
    path=Path(root).absolute()/"planned-sequences"
    if path.parent.name!="paper-operational-selection" or any(p.is_symlink() for p in (path,*path.parents)):
        raise ValueError("PAPER_PLANNED_PATH_INVALID")
    for candidate,private in ((path.parent,False),(path,True)):
        try:s=candidate.lstat()
        except FileNotFoundError:continue
        if (not stat.S_ISDIR(s.st_mode) or s.st_uid!=os.geteuid() or
                s.st_mode & (0o077 if private else 0o022)):
            raise ValueError("PAPER_PLANNED_DIRECTORY_OWNERSHIP")
    return path


def _path(root,session,*,source_sha=None,source_tree=None):
    fields=_coordinates(session,source_sha=source_sha,source_tree=source_tree)
    return _directory(root)/f'{session}-{fields["source_sha"]}-{fields["source_tree"]}.sqlite'


def _regular(path, *, optional=False):
    try:
        s=path.lstat()
    except FileNotFoundError:
        if optional:return False
        raise
    if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_size>MAX_BYTES or
            s.st_uid!=os.geteuid() or s.st_mode & 0o077):
        raise ValueError("PAPER_PLANNED_FILE_INVALID")
    return True


def _encode(data):
    raw=json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True)
    if len(raw)>2048:raise ValueError("PAPER_PLANNED_ROW_BOUND")
    return raw,digest(data)


def _decode(raw,sha):
    if not isinstance(raw,str) or len(raw)>2048 or not _hex(sha):
        raise ValueError("PAPER_PLANNED_ROW_INVALID")
    value=json.loads(raw)
    if not isinstance(value,dict) or _encode(value)!=(raw,sha):
        raise ValueError("PAPER_PLANNED_ROW_DIGEST")
    return value


def _connect(path, *, write=False):
    _regular(path)
    before=path.lstat()
    _regular(path.with_name(path.name+"-journal"),optional=True)
    # No WAL publication or persistent memory cache in this small one-writer ledger.
    for suffix in ("-wal","-shm"):
        if path.with_name(path.name+suffix).exists() or path.with_name(path.name+suffix).is_symlink():raise ValueError("PAPER_PLANNED_JOURNAL_INVALID")
    db=sqlite3.connect(path.as_uri()+("?mode=rw" if write else "?mode=ro"),uri=True,timeout=.05)
    try:
        _regular(path);after=path.lstat()
        if (before.st_dev,before.st_ino)!=(after.st_dev,after.st_ino):raise ValueError("PAPER_PLANNED_FILE_REPLACED")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA mmap_size=0")
        db.execute("PRAGMA cache_size=-256")
        if db.execute("PRAGMA journal_mode").fetchone()[0]!="delete":raise ValueError("PAPER_PLANNED_JOURNAL_INVALID")
        if not write:db.execute("PRAGMA query_only=ON")
        return db
    except BaseException:
        db.close();raise


DDL={
    "meta":"CREATE TABLE meta(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL,sha TEXT NOT NULL)",
    "attempts":"CREATE TABLE attempts(seq INTEGER PRIMARY KEY,start TEXT NOT NULL,start_sha TEXT NOT NULL,terminal TEXT,terminal_sha TEXT)",
    "seal":"CREATE TABLE seal(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL,sha TEXT NOT NULL)",
}


def _tables(db):
    return set(db.execute("SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 4"))


TABLES={("table",name,sql) for name,sql in DDL.items()}


def _meta(db,session,source_id=None,*,source_sha=None,source_tree=None):
    if _tables(db)!=TABLES:raise ValueError("PAPER_PLANNED_SCHEMA_INVALID")
    rows=db.execute("SELECT id,payload,sha FROM meta LIMIT 2").fetchall()
    if len(rows)!=1 or rows[0][0]!=1:raise ValueError("PAPER_PLANNED_META_INVALID")
    value=_decode(*rows[0][1:])
    expected={"schema":META_SCHEMA,**_coordinates(session,source_sha=source_sha,source_tree=source_tree),"source_identity":value.get("source_identity")}
    if not _hex(expected["source_identity"]) or value!={**expected,"epoch":digest(expected)}:
        raise ValueError("PAPER_PLANNED_META_INVALID")
    if source_id is not None and value["source_identity"]!=source_id:raise ValueError("PAPER_PLANNED_DATASET_MISMATCH")
    return {k:v for k,v in value.items() if k!="schema"}


def _attempt(row,meta):
    seq,start_raw,start_sha,terminal_raw,terminal_sha=row
    start=_decode(start_raw,start_sha)
    base={"schema":SCHEMA,**meta,"sequence":seq}
    if (type(seq) is not int or not 1<=seq<=MAX_ATTEMPTS or
        start!={**base,"planned_as_of":start.get("planned_as_of"),"prev_terminal_sha":start.get("prev_terminal_sha")} or
        not _hex(start["prev_terminal_sha"]) or not byma_paper_spot_open(stamp(start["planned_as_of"])) or
        stamp(start["planned_as_of"]).astimezone(TZ).date().isoformat()!=meta["session"]):
        raise ValueError("PAPER_PLANNED_START_INVALID")
    observed={**start,"attempt_start_sha":start_sha}
    if terminal_raw is None and terminal_sha is None:
        return {**observed,"state":"STARTED","terminal_sha":None,"reason":"PAPER_PLANNED_NOT_TERMINAL", "selector_as_of":None,"selector_digest":None}
    term=_decode(terminal_raw,terminal_sha)
    state=term.get("state")
    if (state not in {"COMMITTED","FAILED"} or
        term!={**observed,"state":state,"reason":term.get("reason"),"selector_as_of":term.get("selector_as_of"),"selector_digest":term.get("selector_digest")}):
        raise ValueError("PAPER_PLANNED_TERMINAL_INVALID")
    if state=="COMMITTED":
        if term["reason"]!="PAPER_PLANNED_COMMITTED" or term["selector_as_of"]!=start["planned_as_of"] or not _hex(term["selector_digest"]):
            raise ValueError("PAPER_PLANNED_COMMIT_INVALID")
    elif (term["selector_as_of"] is not None or term["selector_digest"] is not None or
          term["reason"] not in {"PAPER_PLANNED_ATTEMPT_FAILED","PAPER_PLANNED_PREVIOUS_UNRESOLVED","PAPER_PLANNED_UNAVAILABLE"}):
        raise ValueError("PAPER_PLANNED_FAILURE_INVALID")
    return {**term,"terminal_sha":terminal_sha}


def _unavailable(reason="PAPER_PLANNED_UNVERIFIED"):
    return {"state":"NO_VERIFICADO","reason":reason}


def _lookup(db,meta,seq):
    row=db.execute("SELECT seq,start,start_sha,terminal,terminal_sha FROM attempts WHERE seq=?",(seq,)).fetchone()
    if row is None:return _unavailable("PAPER_PLANNED_ATTEMPT_NOT_FOUND")
    current=_attempt(row,meta)
    previous=ZERO if seq==1 else db.execute("SELECT terminal_sha FROM attempts WHERE seq=?",(seq-1,)).fetchone()
    if current["prev_terminal_sha"] != (ZERO if seq==1 else previous[0] if previous else None):
        raise ValueError("PAPER_PLANNED_CHAIN_GAP")
    return current


def planned_attempt_status(root,session,sequence,*,expected_source_identity=None):
    if type(sequence) is not int or not 1<=sequence<=MAX_ATTEMPTS:return _unavailable()
    try:
        with closing(_connect(_path(root,session))) as db:
            db.execute("BEGIN")
            return _lookup(db,_meta(db,session,expected_source_identity),sequence)
    except ERRORS:return _unavailable()


def _chain(db,meta):
    prev=ZERO; previous_at=None; complete=True; seq=0
    for row in db.execute("SELECT seq,start,start_sha,terminal,terminal_sha FROM attempts ORDER BY seq LIMIT ?",(MAX_ATTEMPTS+1,)):
        item=_attempt(row,meta)
        seq+=1
        at=stamp(item["planned_as_of"])
        if (item["sequence"]!=seq or item["prev_terminal_sha"]!=prev or not item["terminal_sha"] or
                (previous_at is not None and at<=previous_at)):
            raise ValueError("PAPER_PLANNED_CHAIN_GAP")
        prev=item["terminal_sha"];previous_at=at
        complete=complete and item["state"]=="COMMITTED"
    return seq,prev,complete and seq>0


def planned_session_seal(root,session,*,expected_source_identity=None,source_sha=None,source_tree=None):
    # Explicit coordinates are read-only archival/deploy custody lookups.
    # Live operational writers and readers keep their installed env binding.
    if (source_sha is None)!=(source_tree is None):return _unavailable()
    try:
        with closing(_connect(_path(root,session,source_sha=source_sha,source_tree=source_tree))) as db:
            db.execute("BEGIN")
            meta=_meta(db,session,expected_source_identity,source_sha=source_sha,source_tree=source_tree)
            row=db.execute("SELECT payload,sha FROM seal WHERE id=1").fetchone()
            if row is None:return _unavailable("PAPER_PLANNED_SESSION_NOT_SEALED")
            value=_decode(*row)
            seq,last,complete=_chain(db,meta)
            continuity=value.get("continuity_verified")
            if (type(continuity) is not bool or value!={"schema":SEAL_SCHEMA,**meta,"state":"SEALED","final_sequence":seq,"final_terminal_sha":last,
                       "complete":complete and continuity,"continuity_verified":continuity,"closed_at":value.get("closed_at")} or
                stamp(value["closed_at"])<datetime.combine(date.fromisoformat(session),BYMA_PAPER_SPOT_CLOSE,TZ)):
                raise ValueError("PAPER_PLANNED_SEAL_INVALID")
            return {**value,"seal_sha":row[1]}
    except ERRORS:return _unavailable()


class Ledger:
    """One bounded writer under an exclusive, nonblocking process lock."""
    def __init__(self,root,session,source_identity):
        if not _hex(source_identity):raise ValueError("PAPER_PLANNED_DATASET_INVALID")
        self.path=_path(root,session); self.session=session; self.source_identity=source_identity
        self.db=None; self.lock=None

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            _directory(self.path.parent.parent)
            lock=self.path.with_name(self.path.name+".lock")
            self.lock=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
            s=os.fstat(self.lock)
            if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.geteuid() or s.st_mode & 0o077):
                raise ValueError("PAPER_PLANNED_LOCK_INVALID")
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if shutil.disk_usage(self.path.parent).free<RESERVE+2*MAX_BYTES:raise ValueError("PAPER_PLANNED_DISK_RESERVE")
            new=not _regular(self.path,optional=True)
            if new:
                fd=os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600);os.close(fd)
            self.db=_connect(self.path,write=True)
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute(f"PRAGMA max_page_count={MAX_BYTES//self.db.execute('PRAGMA page_size').fetchone()[0]}")
            if new:
                with self.db:
                    for sql in DDL.values():self.db.execute(sql)
                    meta={"schema":META_SCHEMA,**_coordinates(self.session),"source_identity":self.source_identity}
                    self.db.execute("INSERT INTO meta VALUES(1,?,?)",_encode({**meta,"epoch":digest(meta)}))
            self.meta=_meta(self.db,self.session,self.source_identity)
            if new:
                fd=os.open(self.path.parent,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
                try:os.fsync(fd)
                finally:os.close(fd)
            return self
        except BaseException:
            self.__exit__(None,None,None); raise

    def __exit__(self,*_):
        if self.db is not None:self.db.close();self.db=None
        if self.lock is not None:os.close(self.lock);self.lock=None

    def _verify_report(self,attempt,report):
        from rc6_paper_selection_reader import report_authority
        if (not report_authority(report) or report.get("status")!="PAPER_SELECTION_OBSERVED" or report.get("phase")!="OPEN" or
                report.get("session")!=self.session or report.get("source_identity")!=self.source_identity or
                report.get("as_of")!=attempt["planned_as_of"] or report.get("planned_attempt")!=report_binding(attempt)):
            raise ValueError("PAPER_PLANNED_REPORT_MISMATCH")

    def _publication(self,attempt):
        # The atomic JSON publication is the authority, not Python's
        # in-memory container types (e.g. selected identity tuples).
        from rc6_paper_selection_reader import _read, _retention, SCHEMA as PUBLICATION_SCHEMA, PUBLISHER
        payload=_read(self.path.parent.parent)
        report=payload.get("report")
        if (set(payload)!={"schema","publisher","source_sha","source_tree","report","sha256","retained_receipt"}
                or payload["schema"]!=PUBLICATION_SCHEMA or payload["publisher"]!=PUBLISHER
                or payload["source_sha"]!=self.meta["source_sha"] or payload["source_tree"]!=self.meta["source_tree"]
                or not isinstance(report,dict) or payload["sha256"]!=digest(report)):
            raise ValueError("PAPER_PLANNED_REPORT_MISMATCH")
        self._verify_report(attempt,report)
        _retention(payload["retained_receipt"],report["as_of"])
        return report,payload["sha256"]

    def _terminal(self,attempt,state,reason,report=None,*,report_sha=None):
        if attempt["state"]!="STARTED":raise ValueError("PAPER_PLANNED_NOT_STARTED")
        value={k:v for k,v in attempt.items() if k not in {"state","terminal_sha","reason","selector_as_of","selector_digest"}}
        if report is not None:
            self._verify_report(attempt,report)
        value.update(state=state,reason=reason,selector_as_of=report["as_of"] if report else None,
                     selector_digest=(report_sha if report_sha is not None else digest(report)) if report else None)
        with self.db:
            changed=self.db.execute("UPDATE attempts SET terminal=?,terminal_sha=? WHERE seq=? AND terminal IS NULL AND terminal_sha IS NULL AND start_sha=?",
                                  (*_encode(value),attempt["sequence"],attempt["attempt_start_sha"]))
            if changed.rowcount!=1:raise ValueError("PAPER_PLANNED_TERMINAL_CONFLICT")
            # Validate the stored transition and chain inside the transaction;
            # a rejected terminal must leave the original STARTED marker intact.
            verified=_lookup(self.db,self.meta,attempt["sequence"])
            if verified["state"]!=state:raise ValueError("PAPER_PLANNED_TERMINAL_CONFLICT")
        return verified

    def _last(self):
        row=self.db.execute("SELECT seq,start,start_sha,terminal,terminal_sha FROM attempts ORDER BY seq DESC LIMIT 1").fetchone()
        if row is None:return None
        item=_lookup(self.db,self.meta,row[0])
        if item["state"]=="STARTED":
            # An interrupted terminal write does not erase the original
            # published observation. Recover only its exact current receipt;
            # no source requery, inferred payload or retained quarter file.
            try:
                report,report_sha=self._publication(item)
            except (FileNotFoundError,ValueError,TypeError,KeyError,AttributeError,OverflowError,EOFError):
                return self.fail(item,"PAPER_PLANNED_PREVIOUS_UNRESOLVED")
            # Transient I/O/SQLite failures propagate without minting a
            # terminal result. The caller preserves PAPER observation authority.
            return self._terminal(item,"COMMITTED","PAPER_PLANNED_COMMITTED",report,report_sha=report_sha)
        return item

    def reconcile_latest(self,root):
        """On a writer restart or I/O interruption detect unlogged publication.

        A previous COMMITTED row must bind the still-current receipt; an
        OPEN receipt from the same release cannot predate a new ledger.
        No guess is made from retained quarter-hour snapshots.
        """
        from rc6_paper_selection_reader import _read
        last=self._last()
        if last and last["state"]=="FAILED":return True  # already incomplete
        try:
            payload=_read(root)
        except FileNotFoundError:
            return last is None
        except ERRORS:
            return False
        report=payload.get("report")
        if last is None:
            return not (payload.get("source_sha")==self.meta["source_sha"] and
                        payload.get("source_tree")==self.meta["source_tree"] and
                        (isinstance(report,dict) and report.get("phase")=="OPEN" and report.get("session")==self.session or
                         payload.get("status")=="FAIL_CLOSED" and
                         stamp(payload["as_of"]).astimezone(TZ).date().isoformat()==self.session))
        return (isinstance(report,dict) and payload.get("source_sha")==self.meta["source_sha"] and
                payload.get("source_tree")==self.meta["source_tree"] and
                payload.get("sha256")==digest(report)==last["selector_digest"] and
                report.get("planned_attempt")==report_binding(last))

    def begin(self,at):
        at=stamp(at)
        if not byma_paper_spot_open(at) or at.astimezone(TZ).date().isoformat()!=self.session:
            raise ValueError("PAPER_PLANNED_NOT_OPEN")
        if self.db.execute("SELECT 1 FROM seal LIMIT 1").fetchone():raise ValueError("PAPER_PLANNED_ALREADY_SEALED")
        last=self._last(); seq=last["sequence"]+1 if last else 1
        if seq>MAX_ATTEMPTS or (last and stamp(last["planned_as_of"])>=at):raise ValueError("PAPER_PLANNED_SEQUENCE_BOUND")
        start={"schema":SCHEMA,**self.meta,"sequence":seq,"planned_as_of":at.isoformat(),
               "prev_terminal_sha":last["terminal_sha"] if last else ZERO}
        with self.db:self.db.execute("INSERT INTO attempts(seq,start,start_sha) VALUES(?,?,?)",(seq,*_encode(start)))
        return _lookup(self.db,self.meta,seq)

    def commit(self,attempt,report):
        # A STARTED marker alone cannot bind an in-memory hypothetical report.
        # Re-read only the bounded exact atomic publication, never source DB.
        published,report_sha=self._publication(attempt)
        # Canonical JSON digest binds all values including nested arrays.
        # A tuple and its wire-format list have the same canonical digest;
        # object equality would falsely reject populated native plans.
        if report_sha!=digest(report):
            raise ValueError("PAPER_PLANNED_REPORT_MISMATCH")
        return self._terminal(attempt,"COMMITTED","PAPER_PLANNED_COMMITTED",published,report_sha=report_sha)
    def fail(self,attempt,reason="PAPER_PLANNED_ATTEMPT_FAILED"):return self._terminal(attempt,"FAILED",reason)

    def seal(self,at,*,continuity_verified):
        at=stamp(at)
        if type(continuity_verified) is not bool:raise ValueError("PAPER_PLANNED_CONTINUITY_INVALID")
        if at<datetime.combine(date.fromisoformat(self.session),BYMA_PAPER_SPOT_CLOSE,TZ):raise ValueError("PAPER_PLANNED_CLOSE_NOT_DUE")
        if self.db.execute("SELECT 1 FROM seal LIMIT 1").fetchone():return
        self._last(); seq,terminal,complete=_chain(self.db,self.meta)
        value={"schema":SEAL_SCHEMA,**self.meta,"state":"SEALED","final_sequence":seq,"final_terminal_sha":terminal,
               "complete":complete and continuity_verified,"continuity_verified":continuity_verified,"closed_at":at.isoformat()}
        with self.db:self.db.execute("INSERT INTO seal VALUES(1,?,?)",_encode(value))


def planned_storage_status(root):
    """Bounded one-shot storage inventory; never delete or archive by age."""
    try:
        directory=_directory(root)
        if not directory.exists():return {"state":"NOT_CREATED","epoch_count":0,"file_count":0,"bytes_total":0}
        count=epochs=total=0
        names=re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9a-f]{40}-[0-9a-f]{40}\.sqlite(?:\.lock|-journal)?\Z")
        with os.scandir(directory) as entries:
            for item in entries:
                count+=1
                if count>MAX_STORAGE_ENTRIES or not names.fullmatch(item.name):
                    return _unavailable("PAPER_PLANNED_STORAGE_UNVERIFIED")
                _regular(Path(item.path));s=item.stat(follow_symlinks=False)
                total+=s.st_size;epochs+=item.name.endswith(".sqlite")
        free=shutil.disk_usage(directory).free
        return {"state":"WITHIN_RESERVE" if free>=RESERVE+2*MAX_BYTES else "BELOW_RESERVE",
                "epoch_count":epochs,"file_count":count,"bytes_total":total,"free_bytes":free,
                "reserve_bytes":RESERVE,"per_epoch_db_limit_bytes":MAX_BYTES,
                "archive_policy":"NO_UNVERIFIED_DISPOSAL"}
    except ERRORS:return _unavailable("PAPER_PLANNED_STORAGE_UNVERIFIED")


def ledger_exists(root,session):
    return _regular(_path(root,session),optional=True)


def report_binding(attempt):
    return {key:attempt[key] for key in ("epoch","sequence","attempt_start_sha","prev_terminal_sha","planned_as_of")}


def selection_attempt(root,report):
    binding=report.get("planned_attempt")
    if not isinstance(binding,dict):return _unavailable("PAPER_PLANNED_RECEIPT_UNBOUND")
    item=planned_attempt_status(root,report.get("session"),binding.get("sequence"),expected_source_identity=report.get("source_identity"))
    if item["state"]=="NO_VERIFICADO":return item
    if (report_binding(item)!=binding or item["planned_as_of"]!=report.get("as_of") or
            (item["state"]=="COMMITTED" and item["selector_digest"]!=digest(report))):return _unavailable("PAPER_PLANNED_REPORT_MISMATCH")
    return item
