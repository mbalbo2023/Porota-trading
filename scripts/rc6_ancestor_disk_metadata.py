"""Independent advisory metadata, no installed release/runtime authority.

Exactly fixed coordinates after separately authenticated host identity. No
current.json, payload opens, database open, Docker/provider commands or writes.
Unsafe branches are skipped without weakening their ancestor checks.
"""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
import pwd
import re
import stat
import time

SCHEMA = "rc6.ancestor-disk-metadata.v1"
UID, GID, LOGIN, HOME = 1000, 1000, "porotaadmin", "/home/porotaadmin"
FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
GIB = 1024**3
GREEN, RESERVE, CRITICAL = 7*GIB, 2*GIB, GIB
MAX_ENTRIES, MAX_DEPTH, MAX_SECONDS = 8192, 16, 2
MAX_NUM = 2**63-1
FS_NAMES = ("root", "project", "data", "market", "docker_store", "release_state")
DB_NAMES = ("observer", "history")
SUFFIXES = ("main","wal","shm","journal")
SHA = re.compile(r"[0-9a-f]{40}\Z")
REASONS = frozenset({"IDENTITY_UNVERIFIED","DIRECTORY_UNAVAILABLE","DIRECTORY_OWNER_MODE",
                     "DIRECTORY_IDENTITY","DIRECTORY_MOUNT","STORAGE_METADATA_UNAVAILABLE",
                     "FS_METADATA_UNVERIFIED","FILE_METADATA_UNVERIFIED","FILE_METADATA_DRIFT",
                     "RELEASE_METADATA_BOUND","RELEASE_SCOPE_UNVERIFIED","RELEASE_METADATA_DRIFT"})
PROTECTED = {"data","paper_v17","market","credentials","secrets",".env",".secrets",".git","backups","cold2"}


class Hold(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Hold(reason)


def uint(x):
    return type(x) is int and 0 <= x <= MAX_NUM


def utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00","Z")


def ident(s):
    return (s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode)


def full(s):
    return (*ident(s),s.st_nlink,s.st_size,s.st_blocks,s.st_mtime_ns,s.st_ctime_ns)


def mount(fd):
    # Own descriptor kernel metadata, not another process nor file payload.
    with open(f"/proc/self/fdinfo/{fd}","rb",buffering=0) as f:
        raw=f.read(4097)
    ids=[line.split(b":",1)[1].strip() for line in raw.splitlines() if line.startswith(b"mnt_id:")]
    need(len(raw)<=4096 and len(ids)==1 and ids[0].isdigit(),"DIRECTORY_MOUNT")
    value=int(ids[0]); need(uint(value),"DIRECTORY_MOUNT")
    return value


def hold(reason):
    return {"state":"HOLD","reason":reason}


def branch_hold(ex):
    return hold(str(ex) if isinstance(ex,Hold) and str(ex) in REASONS else "DIRECTORY_UNAVAILABLE")


def scope(fn):
    try:
        return {"state":"OBSERVED",**fn()}
    except Hold as ex:
        return hold(str(ex) if str(ex) in REASONS else "STORAGE_METADATA_UNAVAILABLE")
    except (OSError,ValueError,TypeError,OverflowError):
        return hold("STORAGE_METADATA_UNAVAILABLE")


def safe_dir(m, owners):
    # Read-only metadata scope permits known root or login ownership where
    # specified; never enter a group/world-writable ancestor.
    need(stat.S_ISDIR(m.st_mode) and (m.st_uid,m.st_gid) in owners and not m.st_mode&0o022,
         "DIRECTORY_OWNER_MODE")


@contextmanager
def child(parent,name,owners,*,same_mount=False):
    need(type(name) is str and name not in {"",".",".."} and "/" not in name,"DIRECTORY_IDENTITY")
    fd=os.open(name,FLAGS,dir_fd=parent)
    try:
        m=os.fstat(fd); n=os.stat(name,dir_fd=parent,follow_symlinks=False)
        safe_dir(m,owners)
        need(ident(m)==ident(n),"DIRECTORY_IDENTITY")
        if same_mount:
            need(m.st_dev==os.fstat(parent).st_dev and mount(fd)==mount(parent),"DIRECTORY_MOUNT")
        yield fd
        need(ident(os.fstat(fd))==ident(os.stat(name,dir_fd=parent,follow_symlinks=False))==ident(m),
             "DIRECTORY_IDENTITY")
    finally:
        os.close(fd)


def filesystem(fd):
    m=os.fstat(fd); v=os.fstatvfs(fd); block=v.f_frsize
    total,free,available=[x*block for x in (v.f_blocks,v.f_bfree,v.f_bavail)]
    itotal,ifree,iavail=v.f_files,v.f_ffree,v.f_favail
    need(all(uint(x) for x in (m.st_dev,block,total,free,available,itotal,ifree,iavail))
         and block>0 and total>0 and itotal>0 and available<=free<=total and iavail<=ifree<=itotal,
         "FS_METADATA_UNVERIFIED")
    inode_ok=iavail*100>=itotal*10
    status=("CRITICAL" if available<CRITICAL else "BELOW_RESERVE_OR_INODES" if available<RESERVE or not inode_ok
            else "EARLY_WARNING" if available<GREEN else "GREEN")
    return {"device":m.st_dev,"mount_id":mount(fd),"total_bytes":total,"free_bytes":free,
            "available_bytes":available,"total_inodes":itotal,"free_inodes":ifree,
            "available_inodes":iavail,"inode_reserve_ok":inode_ok,"headroom":status}


def file_stat(parent,name,owner,device,optional):
    """lstat only: do not open a database or sidecar, even O_PATH."""
    def observed():
        try: m=os.stat(name,dir_fd=parent,follow_symlinks=False)
        except FileNotFoundError:
            need(optional,"FILE_METADATA_UNVERIFIED");return None
        need(stat.S_ISREG(m.st_mode) and (m.st_uid,m.st_gid)==owner and m.st_dev==device
             and m.st_nlink==1 and not m.st_mode&0o022 and uint(m.st_size) and uint(m.st_blocks*512),
             "FILE_METADATA_UNVERIFIED")
        return full(m)
    a,b=observed(),observed()
    need(a==b,"FILE_METADATA_DRIFT")
    return {"present":a is not None,"logical_bytes":a[6] if a else 0,
            "allocated_bytes":a[7]*512 if a else 0}


def database(parent,name,owner):
    # This is path-metadata only, no runtime binding, schema, WAL or identity
    # claims. File-level same-device bind aliases cannot be excluded by lstat.
    d=os.fstat(parent).st_dev
    return {key:scope(lambda key=key:file_stat(parent,name+("" if key=="main" else "-"+key),owner,d,key!="main"))
            for key in SUFFIXES}


def release_sources(state,owner):
    """Only exact SHA/release.json+source shape; source metadata, never content."""
    limit=time.monotonic()+MAX_SECONDS
    count=0
    totals={"releases":0,"files":0,"directories":0,"logical_bytes":0,"allocated_bytes":0}
    seen=set()
    dev=os.fstat(state).st_dev; mnt=mount(state)
    def step(depth=0):
        nonlocal count
        count+=1
        need(count<=MAX_ENTRIES and depth<=MAX_DEPTH and time.monotonic()<=limit,"RELEASE_METADATA_BOUND")
    def names(fd,depth=0):
        out=[]
        with os.scandir(fd) as it:
            for ent in it:
                step(depth)
                out.append(ent.name)
        return sorted(out)
    def walk(fd,depth):
        step(depth);before=full(os.fstat(fd))
        for name in names(fd,depth):
            step(depth)
            low=name.lower()
            need(low not in PROTECTED and not low.startswith(".env.") and
                 not low.endswith((".db",".sqlite",".sqlite3","-wal","-shm","-journal",".pem",".key")),
                 "RELEASE_SCOPE_UNVERIFIED")
            m=os.stat(name,dir_fd=fd,follow_symlinks=False); key=(m.st_dev,m.st_ino)
            need((m.st_uid,m.st_gid)==owner and m.st_dev==dev and key not in seen and
                 not m.st_mode&0o022 and uint(m.st_size) and uint(m.st_blocks*512),"RELEASE_SCOPE_UNVERIFIED")
            seen.add(key)
            if stat.S_ISDIR(m.st_mode):
                totals["directories"]+=1
                with child(fd,name,{owner},same_mount=True) as sub:
                    need(full(os.fstat(sub))==full(m),"RELEASE_METADATA_DRIFT")
                    walk(sub,depth+1)
            else:
                need(stat.S_ISREG(m.st_mode) and m.st_nlink==1,"RELEASE_SCOPE_UNVERIFIED")
                totals["files"]+=1;totals["logical_bytes"]+=m.st_size
            totals["allocated_bytes"]+=m.st_blocks*512
            need(full(os.stat(name,dir_fd=fd,follow_symlinks=False))==full(m),"RELEASE_METADATA_DRIFT")
            need(all(uint(x) for x in totals.values()),"RELEASE_METADATA_BOUND")
        need(full(os.fstat(fd))==before,"RELEASE_METADATA_DRIFT")
    with child(state,"releases",{owner},same_mount=True) as releases:
        before=full(os.fstat(releases))
        for sha in names(releases):
            need(SHA.fullmatch(sha) is not None,"RELEASE_SCOPE_UNVERIFIED")
            with child(releases,sha,{owner},same_mount=True) as rel:
                meta=full(os.fstat(rel));need(names(rel)==["release.json","source"],"RELEASE_SCOPE_UNVERIFIED")
                mf=os.stat("release.json",dir_fd=rel,follow_symlinks=False)
                need(stat.S_ISREG(mf.st_mode) and (mf.st_uid,mf.st_gid)==owner and mf.st_dev==dev
                     and mf.st_nlink==1 and not mf.st_mode&0o077,"RELEASE_SCOPE_UNVERIFIED")
                with child(rel,"source",{owner},same_mount=True) as src:
                    sm=os.fstat(src)
                    need(mount(src)==mnt and uint(sm.st_blocks*512),"RELEASE_SCOPE_UNVERIFIED")
                    totals["releases"]+=1;totals["directories"]+=1;totals["allocated_bytes"]+=sm.st_blocks*512
                    walk(src,0)
                need(full(os.fstat(rel))==meta and full(os.stat("release.json",dir_fd=rel,follow_symlinks=False))==full(mf),"RELEASE_METADATA_DRIFT")
        need(full(os.fstat(releases))==before and time.monotonic()<=limit,"RELEASE_METADATA_DRIFT")
    return totals


def empty():
    return {"schema":SCHEMA,"state":"HOLD","reason":"IDENTITY_UNVERIFIED","binding":"NO_VERIFICADO","deletion_authority":False,
            "paper_authority":False,"payload_bytes_read":0,"database_files_opened":0,
            "observed_from":utc(),"observed_to":None,"global_snapshot":False,
            "allocated_scope":"ST_BLOCKS_X_512_NOT_RECLAIMABLE",
            "file_scope":"PATH_LSTAT_ONLY_FILE_MOUNT_ALIAS_NOT_EXCLUDED",
            "filesystems":{k:hold("DIRECTORY_UNAVAILABLE") for k in FS_NAMES},
            "databases":{k:{s:hold("DIRECTORY_UNAVAILABLE") for s in SUFFIXES} for k in DB_NAMES},
            "release_sources":hold("DIRECTORY_UNAVAILABLE")}


def _observe(root,owner,*,login):
    """Pinned fd fixture entry; fixed names relative to authenticated host root."""
    result=empty()
    root_owner={(0,0)}
    app_owners={owner,(0,0)}
    # Individual branch contexts close and recheck directory identities before
    # publishing; a later unsafe branch cannot erase an earlier fixed FS cut.
    def project_branch(parent):
        with child(parent,"porota-trading",app_owners) as p:
            result["filesystems"]["project"]=scope(lambda:filesystem(p))
            try:
                with child(p,"data",{owner}) as d:
                    result["filesystems"]["data"]=scope(lambda:filesystem(d))
                    result["databases"]["history"]=database(d,"market_history.db",owner)
                    try:
                        with child(d,"paper_v17",{owner},same_mount=True) as paper:
                            result["databases"]["observer"]=database(paper,"observer_v17.db",owner)
                    except (OSError,Hold):
                        result["databases"]["observer"]={s:hold("DIRECTORY_UNAVAILABLE") for s in SUFFIXES}
                    try:
                        with child(d,"market",{owner}) as market:
                            result["filesystems"]["market"]=scope(lambda:filesystem(market))
                    except (OSError,Hold):
                        result["filesystems"]["market"]=hold("DIRECTORY_UNAVAILABLE")
            except (OSError,Hold):
                for k in ("data","market"): result["filesystems"][k]=hold("DIRECTORY_UNAVAILABLE")
                result["databases"]={k:{s:hold("DIRECTORY_UNAVAILABLE") for s in SUFFIXES} for k in DB_NAMES}
    def home_branch(h):
        with child(h,".local",{owner},same_mount=True) as local:
            try:
                with child(local,"share",{owner},same_mount=True) as share, child(share,"porota-rc6",{owner},same_mount=True) as porota, child(porota,"docker",{owner}) as docker:
                    result["filesystems"]["docker_store"]=scope(lambda:filesystem(docker))
            except (OSError,Hold) as ex:
                result["filesystems"]["docker_store"]=branch_hold(ex)
            try:
                with child(local,"state",{owner},same_mount=True) as parent, child(parent,"porota-rc6",{owner},same_mount=True) as state:
                    result["filesystems"]["release_state"]=scope(lambda:filesystem(state))
                    result["release_sources"]=scope(lambda:release_sources(state,owner))
            except (OSError,Hold) as ex:
                result["filesystems"]["release_state"]=branch_hold(ex)
                result["release_sources"]=branch_hold(ex)
    root_before=ident(os.fstat(root))
    safe_dir(os.fstat(root),root_owner)
    result["filesystems"]["root"]=scope(lambda:filesystem(root))
    try:
        with child(root,"opt",root_owner) as opt: project_branch(opt)
    except (OSError,Hold):
        for k in ("project","data","market"):result["filesystems"][k]=hold("DIRECTORY_UNAVAILABLE")
        result["databases"]={k:{s:hold("DIRECTORY_UNAVAILABLE") for s in SUFFIXES} for k in DB_NAMES}
    try:
        with child(root,"home",root_owner) as parent, child(parent,login,{owner}) as h: home_branch(h)
    except (OSError,Hold) as ex:
        for k in ("docker_store","release_state"):result["filesystems"][k]=branch_hold(ex)
        result["release_sources"]=branch_hold(ex)
    all_scopes=list(result["filesystems"].values())+[s for d in result["databases"].values() for s in d.values()]+[result["release_sources"]]
    result["state"]="OBSERVED" if all(s["state"]=="OBSERVED" for s in all_scopes) else "PARTIAL" if any(s["state"]=="OBSERVED" for s in all_scopes) else "HOLD"
    need(ident(os.fstat(root))==root_before,"DIRECTORY_IDENTITY")
    result["reason"]={"OBSERVED":"NONE","PARTIAL":"SCOPES_PARTIAL","HOLD":"NO_SCOPE_OBSERVED"}[result["state"]]
    result["observed_to"]=utc()
    return result


def observe_fixed_disk():
    """No input, no current.json; actor still owns independent identity admission."""
    result=empty()
    try:
        a=pwd.getpwuid(UID)
        need(os.getuid()==os.geteuid()==UID and os.getgid()==os.getegid()==GID and
             (a.pw_name,a.pw_dir,a.pw_gid)==(LOGIN,HOME,GID),"IDENTITY_UNVERIFIED")
        root=os.open("/",FLAGS)
        try:return _observe(root,(UID,GID),login=LOGIN)
        finally:os.close(root)
    except (OSError,KeyError,Hold) as ex:
        result["reason"]="IDENTITY_UNVERIFIED" if isinstance(ex,Hold) and str(ex)=="IDENTITY_UNVERIFIED" else "HOST_ROOT_UNVERIFIED"
        result["observed_to"]=utc()
        return result


def validate_disk_receipt(r):
    """Exact bounded public shape; validation does not authenticate evidence."""
    try:
        template=empty()
        need(type(r) is dict and set(r)==set(template),"RECEIPT_SHAPE")
        for k in ("schema","binding","deletion_authority","paper_authority","payload_bytes_read",
                  "database_files_opened","global_snapshot","allocated_scope","file_scope"):
            need(type(r[k]) is type(template[k]) and r[k]==template[k],"RECEIPT_CONSTANT")
        need(len(json.dumps(r,separators=(",",":"),ensure_ascii=True).encode())<=8192,"RECEIPT_SIZE")
        times=[]
        for k in ("observed_from","observed_to"):
            need(type(r[k]) is str and r[k].endswith("Z") and len(r[k])<=40,"RECEIPT_CLOCK")
            times.append(datetime.fromisoformat(r[k].replace("Z","+00:00")))
        need(times[1]>=times[0],"RECEIPT_CLOCK")
        seen=[]
        def classify(x,keys):
            need(type(x) is dict and x.get("state") in {"HOLD","OBSERVED"},"SCOPE_STATE")
            seen.append(x["state"])
            if x["state"]=="HOLD":
                need(set(x)=={"state","reason"} and x["reason"] in REASONS,"SCOPE_HOLD")
                return False
            need(set(x)==set(keys)|{"state"},"SCOPE_SHAPE")
            return True
        need(type(r["filesystems"]) is dict and set(r["filesystems"])==set(FS_NAMES),"FS_SHAPE")
        fields=("device","mount_id","total_bytes","free_bytes","available_bytes","total_inodes","free_inodes",
                "available_inodes","inode_reserve_ok","headroom")
        for x in r["filesystems"].values():
            if classify(x,fields):
                need(all(uint(x[k]) for k in fields[:8]) and x["total_bytes"]>0 and x["total_inodes"]>0
                     and x["available_bytes"]<=x["free_bytes"]<=x["total_bytes"]
                     and x["available_inodes"]<=x["free_inodes"]<=x["total_inodes"],"FS_VALUES")
                ok=x["available_inodes"]*100>=x["total_inodes"]*10
                a=x["available_bytes"]
                band="CRITICAL" if a<CRITICAL else "BELOW_RESERVE_OR_INODES" if a<RESERVE or not ok else "EARLY_WARNING" if a<GREEN else "GREEN"
                need(x["inode_reserve_ok"] is ok and x["headroom"]==band,"FS_BAND")
        need(type(r["databases"]) is dict and set(r["databases"])==set(DB_NAMES),"DB_SHAPE")
        for db in r["databases"].values():
            need(type(db) is dict and set(db)==set(SUFFIXES),"DB_FILE_SHAPE")
            for k,x in db.items():
                if classify(x,("present","logical_bytes","allocated_bytes")):
                    need(type(x["present"]) is bool and uint(x["logical_bytes"]) and uint(x["allocated_bytes"])
                         and x["allocated_bytes"]%512==0 and (x["present"] or (k!="main" and x["logical_bytes"]==x["allocated_bytes"]==0)),
                         "DB_FILE_VALUES")
        x=r["release_sources"]
        fields=("releases","files","directories","logical_bytes","allocated_bytes")
        if classify(x,fields):
            need(all(uint(x[k]) for k in fields) and x["allocated_bytes"]%512==0
                 and x["releases"]<=x["directories"] and x["files"]+x["directories"]<=MAX_ENTRIES,"RELEASE_VALUES")
        expected="OBSERVED" if all(v=="OBSERVED" for v in seen) else "PARTIAL" if "OBSERVED" in seen else "HOLD"
        need(r["state"]==expected,"RECEIPT_STATE")
        reasons={"OBSERVED":{"NONE"},"PARTIAL":{"SCOPES_PARTIAL"},"HOLD":{"NO_SCOPE_OBSERVED","IDENTITY_UNVERIFIED","HOST_ROOT_UNVERIFIED"}}
        need(r["reason"] in reasons[expected],"RECEIPT_REASON")
        return r
    except (Hold,ValueError,TypeError,KeyError,OverflowError):
        raise ValueError("ANCESTOR_DISK_RECEIPT_UNVERIFIED") from None
