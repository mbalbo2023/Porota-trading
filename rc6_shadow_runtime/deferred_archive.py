"""Atomic local custody of completed deferred evidence; never deletes data.

Archives are outside the active scheduler inventory. No network, source DB
writes, recomputation, external custody claim or automatic disposal.
"""
from contextlib import closing
from datetime import date
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile

from .learning_clock import downstream_learning_closed
from rc6_dynamic_universe.common import digest,stamp
from rc6_paper_selector_schedule import planned_session_seal
from .deferred_learning import Journal,PHYSICAL_BYTES,FREE_FLOOR_BYTES

SCHEMA="rc6.shadow-deferred-local-archive.v1"
MANIFEST="archive-custody.json"
NAME=re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-([0-9a-f]{64})\Z")
HEX=re.compile(r"[0-9a-f]{64}\Z")
MAX_MANIFEST=8192
MAX_ARCHIVE_EPOCHS=4096


def _dir(path):
    if any(p.is_symlink() for p in (path,*path.parents)):raise ValueError("DEFERRED_ARCHIVE_ALIAS")
    s=path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=os.geteuid() or s.st_mode&0o077:
        raise ValueError("DEFERRED_ARCHIVE_DIRECTORY")
    return s


def _fd_private(fd,maximum):
    s=os.fstat(fd)
    if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.geteuid() or s.st_mode&0o077 or not 0<=s.st_size<=maximum):
        raise ValueError("DEFERRED_ARCHIVE_FILE")
    return s


def _require_closed(clock,stop):
    # The PAPER spot clock is not the end of A3 or US observation. Keep this
    # guard SHADOW-only and independent from PAPER admission.
    if stop is not None and stop.is_set():
        raise ValueError("DEFERRED_ARCHIVE_NOT_DUE")
    at=stamp(clock()) if clock is not None else None
    if at is not None and not downstream_learning_closed(at):
        raise ValueError("DEFERRED_ARCHIVE_NOT_DUE")
    return at


def _file_digest(path,*,stop=None,clock=None):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        before=_fd_private(stream.fileno(),PHYSICAL_BYTES)
        sha=hashlib.sha256();size=0
        while True:
            if stop is not None and stop.is_set():raise ValueError("DEFERRED_ARCHIVE_INTERRUPTED")
            _require_closed(clock,None)
            chunk=stream.read(1024**2)
            if not chunk:break
            size+=len(chunk)
            if size>PHYSICAL_BYTES:raise ValueError("DEFERRED_ARCHIVE_FILE")
            sha.update(chunk)
        after=_fd_private(stream.fileno(),PHYSICAL_BYTES)
        if size!=before.st_size or (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns):
            raise ValueError("DEFERRED_ARCHIVE_CHANGED")
        return {"raw_sha256":sha.hexdigest(),"raw_bytes":size}


def _sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _write_manifest(path,value,*,guard=None):
    payload={"payload":value,"digest":digest(value)}
    data=json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
    if len(data)>MAX_MANIFEST:raise ValueError("DEFERRED_ARCHIVE_MANIFEST_BOUND")
    if path.exists() or path.is_symlink():
        previous=_read_manifest(path)
        for key in ("session","producer_epoch","source_sha","source_tree","source_identity","seal_sha","journal_head","raw_sha256","raw_bytes"):
            if previous.get(key)!=value.get(key):raise ValueError("DEFERRED_ARCHIVE_MANIFEST_CHANGED")
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".archive-custody.",delete=False) as f:
        temp=Path(f.name)
        try:
            f.write(data);f.flush();os.fsync(f.fileno())
            if guard is not None:guard()
            os.replace(temp,path);_sync_dir(path.parent)
        finally:temp.unlink(missing_ok=True)


def _read_manifest(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        _fd_private(stream.fileno(),MAX_MANIFEST)
        value=json.loads(stream.read(MAX_MANIFEST+1))
    if (not isinstance(value,dict) or set(value)!={"payload","digest"} or value["digest"]!=digest(value["payload"]) or
            value["payload"].get("schema")!=SCHEMA):raise ValueError("DEFERRED_ARCHIVE_MANIFEST_INVALID")
    return value["payload"]


def _bridge(path,paper_root):
    binding=Journal.peek_binding(path)
    if not Journal.bridge_exists(path):raise ValueError("DEFERRED_ARCHIVE_UNBRIDGED")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.05)) as db:
        db.execute("PRAGMA query_only=ON")
        head,seal_sha=db.execute("SELECT head,seal_sha FROM bridge WHERE id=1").fetchone()
    seal=planned_session_seal(paper_root,binding["session"],expected_source_identity=binding["source_identity"],
        source_sha=binding["source_sha"],source_tree=binding["source_tree"])
    if (seal.get("state")!="SEALED" or seal.get("complete") is not True or seal.get("epoch")!=binding["producer_epoch"] or
            seal.get("seal_sha")!=seal_sha or not HEX.fullmatch(head)):
        raise ValueError("DEFERRED_ARCHIVE_SEAL_UNVERIFIED")
    return {**{k:binding[k] for k in ("session","producer_epoch","source_sha","source_tree","source_identity")},
            "seal_sha":seal_sha,"journal_head":head,"final_sequence":seal["final_sequence"]}


def archive_epoch(path,paper_root,*,clock,stop):
    """One exclusive, CLOSED-only same-device directory rename and readback.

    If interrupted before or after rename, the complete original directory
    remains in one of the two namespaces. No raw file is unlinked.
    """
    path=Path(path).absolute(); src=path.parent; live=src.parent
    if (path.name!="shadow-cuts.sqlite" or live.name!="dynamic-shadow-deferred" or
            not NAME.fullmatch(src.name)):
        raise ValueError("DEFERRED_ARCHIVE_NOT_DUE")
    def guard():return _require_closed(clock,stop)
    guard()
    _dir(live);_dir(src)
    if shutil.disk_usage(live).free<FREE_FLOOR_BYTES:raise ValueError("DEFERRED_ARCHIVE_RESERVE")
    lock=os.open(src/"deferred-writer.lock",os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        _fd_private(lock,4096);fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for suffix in ("-journal","-wal","-shm"):
            p=path.with_name(path.name+suffix)
            if p.exists() or p.is_symlink():raise ValueError("DEFERRED_ARCHIVE_SIDECAR_PRESENT")
        guard()
        coords=_bridge(path,paper_root)
        if src.name!=coords["session"]+"-"+coords["producer_epoch"]:raise ValueError("DEFERRED_ARCHIVE_EPOCH_MISMATCH")
        raw=_file_digest(path,stop=stop,clock=clock)
        parent=live.parent/"dynamic-shadow-deferred-archive"
        parent.mkdir(mode=0o700,exist_ok=True)
        if _dir(parent).st_dev!=_dir(live).st_dev or _dir(src).st_dev!=_dir(parent).st_dev:
            raise ValueError("DEFERRED_ARCHIVE_DEVICE_MISMATCH")
        dest=parent/src.name
        if dest.exists() or dest.is_symlink():raise ValueError("DEFERRED_ARCHIVE_DESTINATION_EXISTS")
        prepared={"schema":SCHEMA,"state":"ARCHIVE_PREPARED",**coords,**raw,
                  "prepared_at":guard().isoformat(),"external_custody":"NOT_CLAIMED","disposal":"NOT_AUTHORIZED"}
        _write_manifest(src/MANIFEST,prepared,guard=guard)
        # A phase crossing during manifest fsync must not authorize the move.
        # The intact PREPARED source can be retried in the next global CLOSED.
        guard()
        os.rename(src,dest)
        _sync_dir(live);_sync_dir(parent);_sync_dir(live.parent)
        # Once moved, finish directory fsync regardless of phase. If the
        # native window opened, retain PREPARED in destination for recovery.
        guard()
        if _file_digest(dest/path.name,stop=stop,clock=clock)!=raw:raise ValueError("DEFERRED_ARCHIVE_READBACK_MISMATCH")
        verified={**prepared,"state":"LOCAL_ARCHIVE_VERIFIED","verified_at":guard().isoformat()}
        _write_manifest(dest/MANIFEST,verified,guard=guard)
        if _read_manifest(dest/MANIFEST)!=verified:raise ValueError("DEFERRED_ARCHIVE_MANIFEST_INVALID")
        return {"state":"LOCAL_ARCHIVE_VERIFIED","raw_bytes":raw["raw_bytes"],"session":coords["session"]}
    finally:os.close(lock)


def archive_inventory(artifacts,*,clock=None,stop=None):
    """Bounded small-manifest inventory; does not rehash full DBs each poll."""
    parent=Path(artifacts).absolute()/"dynamic-shadow-deferred-archive"
    count=0;raw_bytes=0;unverified=0
    try:
        _require_closed(clock,stop)
        if not parent.exists() and not parent.is_symlink():return {"state":"NOT_CREATED","archived_epochs":0,"archive_physical_bytes":0}
        _dir(parent)
        with os.scandir(parent) as entries:
            for item in entries:
                _require_closed(clock,stop)
                count+=1
                if count>MAX_ARCHIVE_EPOCHS:raise ValueError("DEFERRED_ARCHIVE_INVENTORY_BOUND")
                directory=Path(item.path);_dir(directory)
                if not NAME.fullmatch(item.name):raise ValueError("DEFERRED_ARCHIVE_EPOCH_MISMATCH")
                manifest=_read_manifest(directory/MANIFEST)
                fd=os.open(directory/"shadow-cuts.sqlite",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                try:s=_fd_private(fd,PHYSICAL_BYTES)
                finally:os.close(fd)
                raw_bytes+=s.st_size
                if (manifest.get("state")!="LOCAL_ARCHIVE_VERIFIED" or manifest.get("raw_bytes")!=s.st_size or
                        item.name!=manifest.get("session","")+"-"+manifest.get("producer_epoch","") or
                        not HEX.fullmatch(str(manifest.get("raw_sha256","")))):unverified+=1
        return {"state":"LOCAL_ARCHIVE_INVENTORY" if not unverified else "NO_VERIFICADO","archived_epochs":count,
                "archive_physical_bytes":raw_bytes,"archive_unverified_epochs":unverified,"free_bytes":shutil.disk_usage(parent).free,
                "free_floor_bytes":FREE_FLOOR_BYTES,"external_custody":"NOT_CLAIMED","disposal":"NOT_AUTHORIZED"}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,sqlite3.Error):return {"state":"NO_VERIFICADO"}


def recover_one_prepared(artifacts,paper_root,*,clock,stop):
    """Restart recovery for a rename completed before final manifest fsync."""
    parent=Path(artifacts).absolute()/"dynamic-shadow-deferred-archive"
    if not parent.exists() and not parent.is_symlink():return {"state":"NOT_CREATED"}
    def guard():return _require_closed(clock,stop)
    try:guard()
    except ValueError:return {"state":"NOT_DUE"}
    _dir(parent)
    with os.scandir(parent) as entries:
        for idx,item in enumerate(entries):
            guard()
            if idx>=MAX_ARCHIVE_EPOCHS:raise ValueError("DEFERRED_ARCHIVE_INVENTORY_BOUND")
            directory=Path(item.path);_dir(directory)
            if not NAME.fullmatch(item.name):raise ValueError("DEFERRED_ARCHIVE_EPOCH_MISMATCH")
            manifest=_read_manifest(directory/MANIFEST)
            if manifest.get("state")=="LOCAL_ARCHIVE_VERIFIED":continue
            if manifest.get("state")!="ARCHIVE_PREPARED":raise ValueError("DEFERRED_ARCHIVE_MANIFEST_INVALID")
            path=directory/"shadow-cuts.sqlite"
            fd=os.open(directory/"deferred-writer.lock",os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
            try:
                _fd_private(fd,4096);fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                guard()
                proof=_bridge(path,paper_root)
                raw=_file_digest(path,stop=stop,clock=clock)
                if any(manifest.get(k)!=v for k,v in {**proof,**raw}.items()):raise ValueError("DEFERRED_ARCHIVE_READBACK_MISMATCH")
                verified={**manifest,"state":"LOCAL_ARCHIVE_VERIFIED","verified_at":guard().isoformat()}
                _write_manifest(directory/MANIFEST,verified,guard=guard)
                if _read_manifest(directory/MANIFEST)!=verified:raise ValueError("DEFERRED_ARCHIVE_MANIFEST_INVALID")
                return {"state":"LOCAL_ARCHIVE_VERIFIED","raw_bytes":raw["raw_bytes"],"session":proof["session"]}
            finally:os.close(fd)
    guard()
    return {"state":"NO_PREPARED_ARCHIVE"}
