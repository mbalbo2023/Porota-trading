#!/usr/bin/env python3
"""UID1000 fixed-scope stage metadata diagnostic; source-only proposal.

Self-contained for an eventual reviewed stdin transport: no sudo, arbitrary
paths, subprocesses, Docker, SQLite, databases, payload files or mutations.
Not a cleanup permit. Must not be dispatched before protected adoption.
"""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import json
import os
import pwd
import re
import stat
import sys
import time

SCHEMA="rc6.account-stage-metadata.v1"
UID=GID=1000
LOGIN="porotaadmin"
HOME="/home/porotaadmin"
FIXED_PARTS=("home",LOGIN,".local","state","porota-rc6")
DIR=os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
MAX_TOP=512
MAX_STAGES=32
MAX_SECONDS=2.0
MAX_OUTPUT=64*1024
STAGE=re.compile(r"stage\.[A-Za-z0-9_-]{1,64}\Z")
HEX64=re.compile(r"[0-9a-f]{64}\Z")
FILE_ROLES={"download_receipt":"download.json","image_tar":"porota-predeploy-image.tar.gz",
            "bundle":"porota-deploy-bundle-v2.tgz"}
HOLD_REASONS=frozenset(("ACCOUNT_UNVERIFIED","ARGUMENTS_FORBIDDEN","ROOT_IDENTITY_UNVERIFIED",
    "ANCESTOR_OWNER_OR_MODE","DIRECTORY_IDENTITY_DRIFT","DIRECTORY_MOUNT_UNVERIFIED",
    "TOP_ENTRY_BUDGET","STAGE_COUNT_BUDGET","TIME_BUDGET","CLOCK_UNVERIFIED",
    "DIRECTORY_IO_UNVERIFIED","FILE_IDENTITY_UNVERIFIED","FILE_IDENTITY_DRIFT",
    "OUTPUT_BOUND","TRANSPORT_UNVERIFIED","RECEIPT_UNVERIFIED"))

NO_AUTH={"host_mutations":0,"cleanup_authority":False,"mutation_authority":False,
         "release_authority":False,"automatic_go":False,"reclaimable_bytes":None,
         "file_payload_bytes_read":0,"database_payload_bytes_read":0,
         "docker_requests":0,"global_snapshot":False,
         "regular_file_mount_identity_verified":False,
         "stage_writer_exclusion_verified":False,"stage_terminal_outcome_verified":False,
         "complete_stage_bytes":False,"scope_totals_additive":False}

class Hold(ValueError):pass

def need(ok,reason):
    if not ok:raise Hold(reason)

def uint(value):return type(value) is int and 0<=value<2**63

def stamp(st):
    return (st.st_dev,st.st_ino,st.st_uid,st.st_gid,st.st_mode,st.st_size,
            st.st_blocks,st.st_nlink,st.st_mtime_ns,st.st_ctime_ns)

def identity(st):return stamp(st)[:5]

def hash_stamp(st):
    return hashlib.sha256(json.dumps(stamp(st),separators=(",",":")).encode("ascii")).hexdigest()

def stage_ref(name):
    need(type(name) is str and STAGE.fullmatch(name) is not None,"DIRECTORY_IDENTITY_DRIFT")
    return hashlib.sha256(b"rc6.account-stage-name.v1\0"+name.encode("ascii")).hexdigest()

def mount_id(fd):
    # Own descriptor kernel metadata only; no regular data file open.
    with open(f"/proc/self/fdinfo/{fd}","rb",buffering=0) as stream:
        raw=stream.read(4097)
    rows=[x.split(b":",1)[1].strip() for x in raw.splitlines() if x.startswith(b"mnt_id:")]
    need(len(raw)<=4096 and len(rows)==1 and rows[0].isdigit(),"DIRECTORY_MOUNT_UNVERIFIED")
    result=int(rows[0]);need(uint(result),"DIRECTORY_MOUNT_UNVERIFIED")
    return result

def safe_dir(st,owners,private=False):
    need(stat.S_ISDIR(st.st_mode) and (st.st_uid,st.st_gid) in owners
         and not st.st_mode&(0o077 if private else 0o022),"ANCESTOR_OWNER_OR_MODE")

@contextmanager
def child_dir(parent,name,owners,*,private=False,same_mount=False):
    need(type(name) is str and name not in ("",".","..") and "/" not in name,"DIRECTORY_IDENTITY_DRIFT")
    before=os.stat(name,dir_fd=parent,follow_symlinks=False)
    safe_dir(before,owners,private)
    fd=os.open(name,DIR,dir_fd=parent)
    try:
        observed=os.fstat(fd);safe_dir(observed,owners,private)
        need(stamp(before)==stamp(observed),"DIRECTORY_IDENTITY_DRIFT")
        if same_mount:
            need(observed.st_dev==os.fstat(parent).st_dev and mount_id(fd)==mount_id(parent),
                 "DIRECTORY_MOUNT_UNVERIFIED")
        yield fd
        need(stamp(observed)==stamp(os.fstat(fd))==stamp(os.stat(name,dir_fd=parent,follow_symlinks=False)),
             "DIRECTORY_IDENTITY_DRIFT")
    finally:os.close(fd)

def file_meta(parent,name,owner):
    # A known absent direct file is not a zero-size observed file. Never open
    # regular files even O_PATH; same-device bind aliases remain unverified.
    def observed():
        try:st=os.stat(name,dir_fd=parent,follow_symlinks=False)
        except FileNotFoundError:return None
        need(stat.S_ISREG(st.st_mode) and (st.st_uid,st.st_gid)==owner and st.st_nlink==1
             and not st.st_mode&0o022 and st.st_dev==os.fstat(parent).st_dev
             and uint(st.st_size) and uint(st.st_blocks*512),"FILE_IDENTITY_UNVERIFIED")
        return st
    first,second=observed(),observed()
    need((first is None and second is None) or (first is not None and second is not None
         and stamp(first)==stamp(second)),"FILE_IDENTITY_DRIFT")
    if first is None:return {"state":"NOT_PRESENT_AT_SAMPLE"}
    return {"state":"OBSERVED_FIXED_FILE_METADATA","logical_bytes":first.st_size,
            "allocated_bytes":first.st_blocks*512,"identity_sha256":hash_stamp(first)}

def missing_dir(parent,name):
    # Distinguish stable absence from I/O/permissions/symlink.
    def probe():
        try:return os.stat(name,dir_fd=parent,follow_symlinks=False)
        except FileNotFoundError:return None
    a,b=probe(),probe()
    need((a is None and b is None) or (a is not None and b is not None and stamp(a)==stamp(b)),
         "DIRECTORY_IDENTITY_DRIFT")
    return a is None

def hold(reason,*,account=False):
    return {"schema":SCHEMA,"state":"HOLD","reason":reason if reason in HOLD_REASONS else "DIRECTORY_IO_UNVERIFIED",
            "account_verified":account,**NO_AUTH}

def _stage(fd,name,owner,time_check):
    ref=stage_ref(name)
    try:
        time_check()
        with child_dir(fd,name,{owner},private=True,same_mount=True) as stage:
            observed_stage=os.fstat(stage)
            source="NOT_PRESENT_AT_SAMPLE"
            if not missing_dir(stage,"source"):
                with child_dir(stage,"source",{owner},same_mount=True):
                    source="OBSERVED_FIXED_DIRECTORY_METADATA"
            time_check()
            release="NOT_PRESENT_AT_SAMPLE"
            files={"download_receipt":file_meta(stage,FILE_ROLES["download_receipt"],owner)}
            if missing_dir(stage,"release"):
                files.update({k:{"state":"PARENT_NOT_PRESENT_AT_SAMPLE"} for k in ("image_tar","bundle")})
            else:
                with child_dir(stage,"release",{owner},same_mount=True) as r:
                    release="OBSERVED_FIXED_DIRECTORY_METADATA"
                    for key in ("image_tar","bundle"):
                        time_check();files[key]=file_meta(r,FILE_ROLES[key],owner)
            time_check()
            total=sum(node.get("allocated_bytes",0) for node in files.values())
            need(uint(total),"FILE_IDENTITY_UNVERIFIED")
            row={"stage_ref":ref,"state":"OBSERVED_FIXED_STAGE_METADATA",
                 "stage_identity_sha256":hash_stamp(observed_stage),
                 "source_directory":source,"release_directory":release,
                 "known_files":files,"known_file_allocated_bytes":total}
        return row
    except Hold as e:
        if str(e) in ("TIME_BUDGET","CLOCK_UNVERIFIED"):raise
        return {"stage_ref":ref,"state":"HOLD","reason":str(e) if str(e) in HOLD_REASONS else "DIRECTORY_IO_UNVERIFIED"}
    except (OSError,ValueError,TypeError,OverflowError):
        return {"stage_ref":ref,"state":"HOLD","reason":"DIRECTORY_IO_UNVERIFIED"}

def scan_state_fd(fd,owner,*,clock=time.monotonic,max_top=MAX_TOP,max_stages=MAX_STAGES,
                  seconds=MAX_SECONDS):
    """Internal fixture entry only; account proof belongs to fixed host wrapper."""
    if (type(max_top) is not int or not 1<=max_top<=MAX_TOP or type(max_stages) is not int
        or not 1<=max_stages<=MAX_STAGES or type(seconds) not in (int,float) or not 0<seconds<=MAX_SECONDS):
        return hold("TOP_ENTRY_BUDGET")
    start=clock()
    def check():
        elapsed=clock()-start
        need(0<=elapsed,"CLOCK_UNVERIFIED");need(elapsed<=seconds,"TIME_BUDGET")
    try:
        before=os.fstat(fd);safe_dir(before,{owner},private=True);mnt=mount_id(fd)
        names=[];entries=ambiguous=0
        with os.scandir(fd) as rows:
            for row in rows:
                check();entries+=1;need(entries<=max_top,"TOP_ENTRY_BUDGET")
                if STAGE.fullmatch(row.name):
                    names.append(row.name);need(len(names)<=max_stages,"STAGE_COUNT_BUDGET")
                elif row.name.startswith("stage."):ambiguous+=1
        results=[_stage(fd,name,owner,check) for name in sorted(names)]
        check()
        need(stamp(os.fstat(fd))==stamp(before) and mount_id(fd)==mnt,"DIRECTORY_IDENTITY_DRIFT")
        # Sort by public token to make receipt order canonical w/o revealing names.
        results.sort(key=lambda x:x["stage_ref"])
        observed=sum(r["state"]=="OBSERVED_FIXED_STAGE_METADATA" for r in results)
        return {"schema":SCHEMA,"state":"OBSERVED" if observed==len(results) and not ambiguous else "PARTIAL",
                "reason":"DIAGNOSTIC_ONLY","account_verified":False,
                "state_directory_device":before.st_dev,"state_directory_mount_id":mnt,
                "top_entries_examined":entries,"stage_entries":len(names),
                "unclassified_stage_like_entries":ambiguous,"stages":results,**NO_AUTH}
    except Hold as e:return hold(str(e))
    except (OSError,ValueError,TypeError,OverflowError):return hold("DIRECTORY_IO_UNVERIFIED")

def observe_fixed_account():
    verified=False
    try:
        a=pwd.getpwuid(UID)
        need(os.getuid()==os.geteuid()==UID and os.getgid()==os.getegid()==GID
             and (a.pw_name,a.pw_dir,a.pw_gid)==(LOGIN,HOME,GID),"ACCOUNT_UNVERIFIED")
        verified=True;owner=(UID,GID)
        root=os.open("/",DIR)
        from contextlib import ExitStack
        try:
            safe_dir(os.fstat(root),{(0,0)})
            with ExitStack() as stack:
                parent=root
                for i,part in enumerate(FIXED_PARTS):
                    owners={(0,0)} if i==0 else {owner}
                    parent=stack.enter_context(child_dir(parent,part,owners,
                                        private=i==len(FIXED_PARTS)-1,same_mount=i>=2))
                out=scan_state_fd(parent,owner)
            out["account_verified"]=True
            return out
        finally:os.close(root)
    except (OSError,ValueError,TypeError,KeyError):
        return hold("ROOT_IDENTITY_UNVERIFIED" if verified else "ACCOUNT_UNVERIFIED",account=verified)

def digest(value):return type(value) is str and HEX64.fullmatch(value) is not None

def validate_receipt(row,*,require_fixed_account=True):
    """Strict sanitized shape. Schema validation is not Actions authentication."""
    base={"schema","state","reason","account_verified",*NO_AUTH}
    need(type(row) is dict and row.get("schema")==SCHEMA and type(row.get("account_verified")) is bool,
         "RECEIPT_UNVERIFIED")
    need(all(type(row.get(k)) is type(v) and row[k]==v for k,v in NO_AUTH.items()),"RECEIPT_UNVERIFIED")
    if row.get("state")=="HOLD":
        need(set(row)==base and type(row.get("reason")) is str and row["reason"] in HOLD_REASONS,
             "RECEIPT_UNVERIFIED")
        return row
    need(row.get("state") in ("OBSERVED","PARTIAL") and row.get("reason")=="DIAGNOSTIC_ONLY"
         and (row["account_verified"] or not require_fixed_account),"RECEIPT_UNVERIFIED")
    counts=("state_directory_device","state_directory_mount_id","top_entries_examined","stage_entries",
            "unclassified_stage_like_entries")
    need(set(row)==base|set(counts)|{"stages"} and all(uint(row[k]) for k in counts)
         and row["top_entries_examined"]<=MAX_TOP and row["stage_entries"]<=MAX_STAGES
         and row["stage_entries"]+row["unclassified_stage_like_entries"]<=row["top_entries_examined"]
         and type(row["stages"]) is list and len(row["stages"])==row["stage_entries"],"RECEIPT_UNVERIFIED")
    refs=[];observed=0
    for item in row["stages"]:
        need(type(item) is dict and digest(item.get("stage_ref")),"RECEIPT_UNVERIFIED");refs.append(item["stage_ref"])
        if item.get("state")=="HOLD":
            need(set(item)=={"stage_ref","state","reason"} and type(item.get("reason")) is str
                 and item["reason"] in HOLD_REASONS,"RECEIPT_UNVERIFIED");continue
        observed+=1
        need(set(item)=={"stage_ref","state","stage_identity_sha256","source_directory","release_directory",
                         "known_files","known_file_allocated_bytes"}
             and item["state"]=="OBSERVED_FIXED_STAGE_METADATA" and digest(item["stage_identity_sha256"])
             and item["source_directory"] in ("NOT_PRESENT_AT_SAMPLE","OBSERVED_FIXED_DIRECTORY_METADATA")
             and item["release_directory"] in ("NOT_PRESENT_AT_SAMPLE","OBSERVED_FIXED_DIRECTORY_METADATA")
             and type(item["known_files"]) is dict and set(item["known_files"])==set(FILE_ROLES),"RECEIPT_UNVERIFIED")
        total=0
        for key,value in item["known_files"].items():
            need(type(value) is dict,"RECEIPT_UNVERIFIED")
            parent_missing=key in ("image_tar","bundle") and item["release_directory"]=="NOT_PRESENT_AT_SAMPLE"
            if parent_missing:
                need(value=={"state":"PARENT_NOT_PRESENT_AT_SAMPLE"},"RECEIPT_UNVERIFIED");continue
            if value=={"state":"NOT_PRESENT_AT_SAMPLE"}:continue
            need(set(value)=={"state","logical_bytes","allocated_bytes","identity_sha256"}
                 and value["state"]=="OBSERVED_FIXED_FILE_METADATA" and uint(value["logical_bytes"])
                 and uint(value["allocated_bytes"]) and digest(value["identity_sha256"]),"RECEIPT_UNVERIFIED")
            total+=value["allocated_bytes"]
        need(uint(total) and uint(item["known_file_allocated_bytes"])
             and total==item["known_file_allocated_bytes"],"RECEIPT_UNVERIFIED")
    expected="OBSERVED" if observed==len(refs) and not row["unclassified_stage_like_entries"] else "PARTIAL"
    need(refs==sorted(set(refs)) and row["state"]==expected,"RECEIPT_UNVERIFIED")
    return row

def strict_json(raw):
    need(type(raw) is bytes and 0<len(raw)<=MAX_OUTPUT,"OUTPUT_BOUND")
    def no_duplicates(pairs):
        obj=dict(pairs);need(len(obj)==len(pairs),"RECEIPT_UNVERIFIED");return obj
    def reject(_):raise Hold("RECEIPT_UNVERIFIED")
    try:
        return validate_receipt(json.loads(raw,object_pairs_hook=no_duplicates,parse_constant=reject))
    except Hold:raise
    except (ValueError,TypeError,KeyError,RecursionError,OverflowError):
        raise Hold("RECEIPT_UNVERIFIED") from None

def main():
    out=observe_fixed_account() if len(sys.argv)==1 else hold("ARGUMENTS_FORBIDDEN")
    out=validate_receipt(out)
    raw=json.dumps(out,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")
    if len(raw)+1>MAX_OUTPUT:
        out=hold("OUTPUT_BOUND")
        raw=json.dumps(out,sort_keys=True,separators=(",",":")).encode("ascii")
    sys.stdout.buffer.write(raw+b"\n")
    return 0 if out["state"] in ("OBSERVED","PARTIAL") else 2

if __name__=="__main__":raise SystemExit(main())
