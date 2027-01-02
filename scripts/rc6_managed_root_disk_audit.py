"""Fixed managed read-only root storage diagnostic; no deploy authority.

Fixed private mount/storage observer. No raw names or rows exported, no
persistent host writes. SQLite and rootless Docker diagnostics are bounded. Age
classes are allocation now, not historical byte growth. Scope totals overlap.
"""
import argparse
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import select
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

MAX_ENTRIES = 50000
MAX_DEPTH = 24
MAX_SECONDS = 3.0
GIB = 1024**3
DAY_NS = 86400 * 10**9
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
AGES = ("0_7D", "7_30D", "OVER_30D", "FUTURE_OR_UNKNOWN")
NO_AUTHORITY = {"mutation_authority": False, "cleanup_authority": False,
                "release_authority": False, "automatic_go": False,
                "growth_inferred": False, "database_payload_opened": False,
                "file_payload_bytes_read": 0, "scopes_additive": False}


class Hold(ValueError):
    pass


def need(value, reason):
    if not value:
        raise Hold(reason)


def number(value):
    return type(value) is int and 0 <= value < 2**63


def identity(st):
    return st.st_dev, st.st_ino, st.st_uid, st.st_gid, st.st_mode


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", "rb", buffering=0) as stream:
        raw = stream.read(4097)
    rows = [v.split(b":",1)[1].strip() for v in raw.splitlines() if v.startswith(b"mnt_id:")]
    need(len(raw)<=4096 and len(rows)==1 and rows[0].isdigit() and number(int(rows[0])), "MOUNT_UNVERIFIED")
    return int(rows[0])


def age_bucket(now, mtime):
    if not number(now) or not number(mtime) or mtime > now:
        return "FUTURE_OR_UNKNOWN"
    age=now-mtime
    return "0_7D" if age<7*DAY_NS else "7_30D" if age<30*DAY_NS else "OVER_30D"


def capacity(fd):
    st=os.fstat(fd); v=os.fstatvfs(fd); size=v.f_frsize
    values=(st.st_dev,size,v.f_blocks,v.f_bfree,v.f_bavail,v.f_files,v.f_ffree,v.f_favail)
    need(all(number(x) for x in values) and size>0 and v.f_blocks>0 and v.f_files>0 and
         v.f_bavail<=v.f_bfree<=v.f_blocks and v.f_favail<=v.f_ffree<=v.f_files,"CAPACITY_UNVERIFIED")
    total,free,available=(n*size for n in (v.f_blocks,v.f_bfree,v.f_bavail))
    need(all(number(n) for n in (total,free,available)),"CAPACITY_UNVERIFIED")
    return {"device":st.st_dev,"mount_id":mount_id(fd),"total_bytes":total,
            "free_bytes":free,"available_bytes":available,"total_inodes":v.f_files,
            "available_inodes":v.f_favail,"floor_ok":available>=2*GIB,
            "inode_floor_ok":v.f_favail*10>=v.f_files}


def scope_metadata(fd, *, max_entries=MAX_ENTRIES, max_depth=MAX_DEPTH,
                   seconds=MAX_SECONDS, now_ns=None, clock=time.monotonic):
    """Bounded non-payload walk of one already-open trusted directory.

    No mount crossing, symlink following, special-file opening, or claims of
    complete current filesystem coverage. Cross-scope hardlinks can overlap.
    A budget/race/failure suppresses the entire attribution total.
    """
    need(type(max_entries) is int and 1<=max_entries<=MAX_ENTRIES and
         type(max_depth) is int and 0<=max_depth<=MAX_DEPTH and
         type(seconds) in (float,int) and 0<seconds<=MAX_SECONDS,"LIMIT")
    now=time.time_ns() if now_ns is None else now_ns
    need(number(now),"CLOCK")
    start=clock(); count=0; skipped_mounts=0; unique=set(); bytes_by_age={k:0 for k in AGES}
    totals={"regular_files":0,"allocated_regular_bytes":0,"logical_regular_bytes":0,
            "duplicate_hardlinks":0,"symlinks":0,"special_files":0,"directory_count":0}
    rootst=os.fstat(fd); rootmount=mount_id(fd)
    def scan(current,depth):
        nonlocal count, skipped_mounts
        need(depth<=max_depth and 0<=clock()-start<=seconds,"WALK_BOUND")
        before=os.fstat(current); totals["directory_count"]+=1
        with os.scandir(current) as items:
            for row in items:
                count+=1
                need(count<=max_entries and 0<=clock()-start<=seconds,"WALK_BOUND")
                first=os.stat(row.name,dir_fd=current,follow_symlinks=False)
                if stat.S_ISDIR(first.st_mode):
                    child=os.open(row.name,DIR,dir_fd=current)
                    try:
                        need(identity(os.fstat(child))==identity(first),"NAME_DRIFT")
                        if first.st_dev!=rootst.st_dev or mount_id(child)!=rootmount:
                            skipped_mounts+=1
                        else:scan(child,depth+1)
                        need(identity(os.stat(row.name,dir_fd=current,follow_symlinks=False))==identity(first),"NAME_DRIFT")
                    finally:os.close(child)
                elif stat.S_ISREG(first.st_mode):
                    # Never open the data file, even O_PATH. A second lstat
                    # checks observed metadata; file-level same-mount aliases
                    # cannot be asserted absent, preserving diagnostic scope.
                    second=os.stat(row.name,dir_fd=current,follow_symlinks=False)
                    need(identity(second)==identity(first) and
                         (second.st_blocks,second.st_size,second.st_mtime_ns,second.st_nlink)==
                         (first.st_blocks,first.st_size,first.st_mtime_ns,first.st_nlink),"FILE_DRIFT")
                    if first.st_dev!=rootst.st_dev:
                        skipped_mounts+=1; continue
                    key=(first.st_dev,first.st_ino)
                    if key in unique:
                        totals["duplicate_hardlinks"]+=1;continue
                    unique.add(key); size=first.st_blocks*512
                    need(number(size) and number(first.st_size),"FILE_METADATA")
                    totals["regular_files"]+=1
                    totals["allocated_regular_bytes"]+=size
                    totals["logical_regular_bytes"]+=first.st_size
                    bytes_by_age[age_bucket(now,first.st_mtime_ns)]+=size
                elif stat.S_ISLNK(first.st_mode):
                    totals["symlinks"]+=1
                else: totals["special_files"]+=1
        after=os.fstat(current)
        need(identity(before)==identity(after) and
             (before.st_mtime_ns,before.st_ctime_ns)==(after.st_mtime_ns,after.st_ctime_ns),"DIRECTORY_DRIFT")
    try:
        scan(fd,0)
        need(all(number(v) for v in totals.values()) and all(number(v) for v in bytes_by_age.values()),"TOTAL_BOUND")
        return {"status":"BOUNDED_OBSERVED","mounts_not_traversed":skipped_mounts,
                "entries_examined":count,"age_allocated_bytes":bytes_by_age,**totals,**NO_AUTHORITY}
    except (OSError,Hold,ValueError,OverflowError):
        return {"status":"HOLD","reason":"INVENTORY_BOUND_OR_DRIFT",**NO_AUTHORITY}


def same_filesystem_delta(earlier, later):
    """Compare two already-authenticated numeric cuts; not their authentication."""
    keys=("device","mount_id","total_bytes","available_bytes")
    for row in (earlier,later):
        need(type(row) is dict and all(number(row.get(k)) for k in keys) and
             row["total_bytes"]>0 and row["available_bytes"]<=row["total_bytes"],"CUT_INVALID")
    need(all(earlier[k]==later[k] for k in keys[:-1]),"FILESYSTEM_IDENTITY_DRIFT")
    return {"available_bytes_delta":later["available_bytes"]-earlier["available_bytes"],
            "causal_attribution":False,"growth_model":False,"cleanup_authority":False}

SAMPLE_ROWS=256
MAX_DB_SECONDS=0.75
MAX_CELL_BYTES=64*1024
MAX_ITEMS=4096
UINT_LIMIT=2**63-1
NO_AUTH={"cleanup_authority":False,"release_authority":False,"automatic_go":False,
         "reclaimable_bytes":None,"raw_rows_exported":0,"raw_paths_exported":0}
QUOTE_FIELDS=("source","observed_at","symbol","asset_class","settlement","last","bid","ask","bid_size",
              "ask_size","currency","market","book_at","trade_at","last_kind","contract_json",
              "metadata_source","opening_block_reason","ppi_native_rest_book","iol_trade_evidence",
              "iol_native_rest_book")
TABLES={
 "candle_samples":(("series_id","event_at","price"),"series_id,event_at,price","DECLARED_PRIMARY_KEY"),
 "paper_decisions":(("decision_key",),"id DESC","DECLARED_UNIQUE_KEY"),
 "candle_versions":(("series_id","bar_start","known_at"),"id DESC","DECLARED_UNIQUE_KEY"),
 "historical_raw_archive":(("origin","row_key","body_hash"),"id DESC","DECLARED_UNIQUE_KEY"),
 "market_snapshots":(QUOTE_FIELDS,"id DESC","EXACT_OBSERVED_FIELDS_NOT_DEDUP_AUTHORITY"),
}

def uint(v):
    return type(v) is int and 0<=v<=UINT_LIMIT

def aggregate_sample(con, table):
    need(table in TABLES,"QUERY_SCOPE")
    columns,order,kind=TABLES[table]
    present={r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    need(set(columns)<=present and ("id" in present or table=="candle_samples"),"SCHEMA_UNVERIFIED")
    if kind=="DECLARED_PRIMARY_KEY":
        primary=tuple(r[1] for r in sorted(con.execute(f"PRAGMA table_info({table})"),key=lambda r:r[5]) if r[5])
        need(primary==columns,"SCHEMA_UNVERIFIED")
    if kind=="DECLARED_UNIQUE_KEY":
        indexes=con.execute("SELECT name FROM pragma_index_list(?) WHERE [unique]=1 AND partial=0",(table,)).fetchall()
        matches=[]
        for (name,) in indexes:
            keys=tuple(r[0] for r in con.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno",(name,)))
            if keys==columns:matches.append(name)
        need(bool(matches),"SCHEMA_UNVERIFIED")
    keys=",".join(columns)
    fixed=f"SELECT {keys} FROM {table} ORDER BY {order} LIMIT {SAMPLE_ROWS}"
    n=con.execute(f"SELECT COUNT(*) FROM ({fixed})").fetchone()[0]
    groups,extras=con.execute(f"SELECT COUNT(*),coalesce(SUM(n-1),0) FROM (SELECT COUNT(*) AS n FROM ({fixed}) GROUP BY {keys} HAVING COUNT(*)>1)").fetchone()
    need(all(uint(v) for v in (n,groups,extras)) and n<=SAMPLE_ROWS and extras+groups<=n,"SAMPLE_INVALID")
    return {"state":"OBSERVED_SAMPLE_ONLY","sample_rows":n,"duplicate_groups":groups,
            "extra_rows_in_groups":extras,"key_meaning":kind,"whole_table":False,
            "deletion_authority":False}

def _stat_sizes(con,table):
    # Optional virtual table; no per-page rows retained or returned.
    n=con.execute("SELECT sum(pgsize) FROM dbstat WHERE name=?",(table,)).fetchone()[0]
    if n is None:return {"state":"NO_VERIFICADO"}
    need(uint(n),"DBSTAT_INVALID")
    return {"state":"OBSERVED_SQLITE_PAGE_BYTES","page_bytes":n,"filesystem_allocation":False}

def audit_connection(con,*,include_dbstat=False,budget=MAX_DB_SECONDS):
    """Only a connection already created mode=ro by reviewed caller.
    Fixture tests additionally prove query-only. One short WAL read transaction.
    No immutable=1, checkpoint, VACUUM, or raw data export.
    """
    need(type(budget) in (int,float) and 0<budget<=MAX_DB_SECONDS,"BUDGET")
    if con.in_transaction:
        return {"state":"HOLD","reason":"CONNECTION_NOT_FRESH",**NO_AUTH}
    end=time.monotonic()+budget
    con.set_progress_handler(lambda:int(time.monotonic()>=end),200)
    report={"state":"DIAGNOSTIC_ONLY","tables":{},"dbstat":{},"page_metrics":{"state":"NO_VERIFICADO"},
            "wal_checkpoint_executed":False,"snapshot_is_live":True,**NO_AUTH}
    original_limit=None
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA busy_timeout=0")
        con.execute("PRAGMA temp_store=MEMORY")
        con.execute("PRAGMA trusted_schema=OFF")
        if hasattr(con,"enable_load_extension"):con.enable_load_extension(False)
        if hasattr(con,"setlimit"):original_limit=con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,MAX_CELL_BYTES)
        need(con.execute("PRAGMA query_only").fetchone()==(1,) and
             con.execute("PRAGMA trusted_schema").fetchone()==(0,),"QUERY_ONLY_UNVERIFIED")
        need(con.execute("PRAGMA journal_mode").fetchone()[0].lower()=="wal","WAL_MODE_UNVERIFIED")
        con.execute("BEGIN")
        try:
            pages,size,free=(con.execute("PRAGMA "+name).fetchone()[0] for name in ("page_count","page_size","freelist_count"))
            need(all(uint(v) for v in (pages,size,free)) and size>0 and free<=pages and uint(pages*size),"PAGES")
            report["page_metrics"]={"state":"OBSERVED_SQLITE_PAGE_GEOMETRY","page_count":pages,"page_size":size,
                 "freelist_count":free,"database_page_bytes":pages*size,"freelist_page_bytes":free*size}
        except (sqlite3.Error,Hold,ValueError,TypeError):pass
        for table in TABLES:
            try:
                need(time.monotonic()<end,"DEADLINE")
                report["tables"][table]=aggregate_sample(con,table)
            except (sqlite3.Error,Hold,ValueError,TypeError):
                report["tables"][table]={"state":"NO_VERIFICADO"}
            if include_dbstat:
                try:
                    need(time.monotonic()<end,"DEADLINE")
                    result=_stat_sizes(con,table)
                    if result["state"]=="OBSERVED_SQLITE_PAGE_BYTES":
                        names=[r[0] for r in con.execute("SELECT name FROM pragma_index_list(?)",(table,))]
                        need(len(names)<=64 and len(set(names))==len(names),"INDEX_BOUND")
                        sizes=[]
                        for name in names:
                            need(time.monotonic()<end,"DEADLINE")
                            observed=_stat_sizes(con,name)
                            need(observed.get("state")=="OBSERVED_SQLITE_PAGE_BYTES","INDEX_DBSTAT")
                            sizes.append(observed["page_bytes"])
                        need(uint(sum(sizes)),"INDEX_BOUND")
                        result["index_page_bytes"]=sum(sizes)
                        result["index_count"]=len(sizes)
                    report["dbstat"][table]=result
                except (sqlite3.Error,Hold,ValueError,TypeError):
                    report["dbstat"][table]={"state":"NO_VERIFICADO"}
        return report
    except (sqlite3.Error,Hold,ValueError,TypeError):
        return {"state":"HOLD","reason":"READ_SNAPSHOT_UNVERIFIED",**NO_AUTH}
    finally:
        con.set_progress_handler(None,0)
        if con.in_transaction:con.rollback()
        if original_limit is not None:con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,original_limit)

def audit_path(path,*,include_dbstat=False):
    """Fail-closed operational entry design: expects an already prepared
    server read-only mount and extant live WAL+SHM. No fallback to writable
    mount, raw file copy or immutable URI. External worker timeout is required.
    """
    path=Path(path)
    try:
        need(path.is_absolute() and not any(p.is_symlink() for p in (path,*path.parents)),"DB_PATH")
        need(path.is_file() and os.statvfs(path).f_flag&os.ST_RDONLY,"DB_MOUNT_NOT_READONLY")
        before=path.stat()
        for suffix in ("-wal","-shm"):
            side=Path(str(path)+suffix)
            need(side.is_file() and not side.is_symlink(),"WAL_SIDECAR_UNVERIFIED")
        with closing(sqlite3.connect("file:"+quote(str(path),safe="/")+"?mode=ro",uri=True,timeout=0)) as c:
            out=audit_connection(c,include_dbstat=include_dbstat)
        after=path.stat()
        need((before.st_dev,before.st_ino)==(after.st_dev,after.st_ino),"DB_IDENTITY_DRIFT")
        return out
    except (OSError,sqlite3.Error,Hold,ValueError,TypeError):
        return {"state":"HOLD","reason":"DB_ROOT_READONLY_MOUNT_OR_IDENTITY_UNVERIFIED",**NO_AUTH}

def docker_df_projection(raw):
    """Bounded numeric projection only. Engine has no host-mutating endpoint
    here; caller validates exact rootless daemon and fixed GET response.
    Docker sizes are API-reported logical usage, not physical exclusivity.
    """
    try:
        need(type(raw) is dict,"DOCKER_DF")
        images,containers,volumes,cache=(raw.get(k) for k in ("Images","Containers","Volumes","BuildCache"))
        need(all(type(v) is list and len(v)<=MAX_ITEMS for v in (images,containers,volumes,cache)),"DOCKER_LIST")
        total=raw.get("LayersSize")
        need(uint(total),"DOCKER_LAYERS")
        def values(rows,fields):
            result={k:0 for k in fields}; unknown=0
            for row in rows:
                need(type(row) is dict,"DOCKER_ROW")
                seen=[row.get(k) for k in fields]
                if any(not uint(v) for v in seen):
                    unknown+=1;continue
                for key,val in zip(fields,seen):result[key]+=val
            need(all(uint(v) for v in result.values()),"DOCKER_OVERFLOW")
            return result,unknown
        i,iu=values(images,("Size","SharedSize"))
        exclusive=0
        for row in images:
            if uint(row.get("Size")) and uint(row.get("SharedSize")):
                need(row["SharedSize"]<=row["Size"],"DOCKER_IMAGE_ACCOUNTING")
                exclusive+=row["Size"]-row["SharedSize"]
        need(uint(exclusive),"DOCKER_OVERFLOW")
        c,cu=values(containers,("SizeRw","SizeRootFs"))
        v,vu=values([r.get("UsageData",{}) if type(r) is dict else None for r in volumes],("Size","RefCount"))
        b,bu=values(cache,("Size",))
        return {"state":"ENGINE_REPORTED_DIAGNOSTIC_ONLY","layers_size_reported":total,
                "images":{"count":len(images),"unknown":iu,**i,"reported_per_image_exclusive_sum":exclusive},
                "containers":{"count":len(containers),"unknown":cu,**c},
                "volumes":{"count":len(volumes),"unknown":vu,**v},
                "build_cache":{"count":len(cache),"unknown":bu,**b},
                "docker_log_bytes":"NO_VERIFICADO_SEPARATE_FILE_METADATA",
                "sum_across_scopes":False,"filesystem_allocation":False,**NO_AUTH}
    except (Hold,ValueError,TypeError):
        return {"state":"HOLD","reason":"DOCKER_DF_SCHEMA_OR_ARITHMETIC_UNVERIFIED",**NO_AUTH}

# No operator path, shell, command or provider inputs. Operational root role
# only consumes a separately authenticated exact source payload.
SCHEMA="rc6.managed-root-storage.inspect.v1"
SCOPES={
 "root":"/",
 "project":"/opt/porota-trading",
 "data":"/opt/porota-trading/data",
 "rootless_store":"/home/porotaadmin/.local/share/porota-rc6/docker",
 "rootless_overlay2":"/home/porotaadmin/.local/share/porota-rc6/docker/overlay2",
 "rootless_volumes":"/home/porotaadmin/.local/share/porota-rc6/docker/volumes",
 "rootless_buildkit":"/home/porotaadmin/.local/share/porota-rc6/docker/buildkit",
 "rootless_containers":"/home/porotaadmin/.local/share/porota-rc6/docker/containers",
 "rootful_store":"/var/lib/docker",
 "release_state":"/home/porotaadmin/.local/state/porota-rc6",
 "system_state":"/var/lib",
 "system_cache":"/var/cache",
 "system_logs":"/var/log",
 "journal":"/var/log/journal",
 "apt_cache":"/var/cache/apt/archives",
}
DB_PATHS={"observer":"paper_v17/observer_v17.db","history":"market_history.db"}
DB_FILES={"db":"","wal":"-wal","shm":"-shm"}
MOUNT="/usr/bin/mount"
ROOT_COMMAND=("/usr/bin/unshare","--mount","--propagation","private","--",
              "/usr/bin/timeout","--kill-after=2s","100s","/usr/bin/python3","-I","-S","-B","-c")
MAX_PAYLOAD=128*1024
MAX_OUTPUT=128*1024

def empty():
    return {"schema":SCHEMA,"state":"HOLD","reason":"ROOT_AUDIT_UNVERIFIED",
            "root_effective_verified":False,"private_mount_namespace_verified":False,
            "host_mutations":0,"mutation_authorized":False,"cleanup_authority":False,
            "release_authority":False,"automatic_go":False,"runtime":"NO_VERIFICADO",
            "filesystems":{k:{"state":"NO_VERIFICADO"} for k in SCOPES},
            "inventory":{k:{"status":"HOLD"} for k in SCOPES},
            "databases":{k:{"state":"NO_VERIFICADO"} for k in DB_PATHS},
            "database_files":{k:{q:{"state":"NO_VERIFICADO"} for q in DB_FILES} for k in DB_PATHS},
            "rootless_json_logs":{"state":"NO_VERIFICADO"},
            "docker":{"state":"NO_VERIFICADO"},"deleted_fd":{"state":"NO_VERIFICADO"}}

def fixed_directory(path):
    """Descriptor-relative, no aliases, including the fixed parent chain."""
    walk=Path(path)
    need(walk.is_absolute() and '..' not in walk.parts,"SCOPE")
    fd=os.open('/',DIR)
    try:
        for part in walk.parts[1:]:
            child=os.open(part,DIR,dir_fd=fd)
            try:need(identity(os.fstat(child))==identity(os.stat(part,dir_fd=fd,follow_symlinks=False)),"DIRECTORY_DRIFT")
            except BaseException:
                os.close(child);raise
            os.close(fd);fd=child
        return fd
    except BaseException:
        os.close(fd);raise

def mount_call(args,*,fds=()):
    result=subprocess.run([MOUNT,"-n","--no-canonicalize",*args],stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,pass_fds=fds,timeout=4)
    need(result.returncode==0,"PRIVATE_MOUNT_FAILED")

def namespace_verified():
    need(os.geteuid()==0 and os.getuid()==0 and os.environ.get("SUDO_USER")=="porotaadmin"
         and os.environ.get("SUDO_UID")=="1000","ROOT_IDENTITY")
    need(pwd.getpwnam("porotaadmin").pw_uid==1000 and pwd.getpwnam("porotaadmin").pw_gid==1000,"ROOT_IDENTITY")
    need(os.readlink("/proc/self/ns/mnt")!=os.readlink("/proc/1/ns/mnt"),"MOUNT_NAMESPACE")
    with open("/proc/self/mountinfo","rb") as stream: raw=stream.read(2*1024*1024+1)
    need(len(raw)<=2*1024*1024 and all(b" - " in row and not any(
         v.startswith(b"shared:") for v in row.split(b" - ",1)[0].split()[6:]) for row in raw.splitlines()),"MOUNT_PROPAGATION")

def scratch_private():
    # Mount tmpfs *only* after verifying private propagation: no named host
    # files are created. No global /tmp is chmod'd, removed or remounted.
    before=fixed_directory("/tmp")
    try:
        old=mount_id(before)
        mount_call(["-t","tmpfs","-o","size=8m,mode=0700,nosuid,nodev,noexec","porota-audit","/tmp"])
        after=fixed_directory("/tmp")
        try:need(mount_id(after)!=old and os.fstat(after).st_uid==0 and
                 stat.S_IMODE(os.fstat(after).st_mode)==0o700,"SCRATCH_UNVERIFIED")
        finally:os.close(after)
    finally:os.close(before)
    return Path(tempfile.mkdtemp(prefix="storage-audit-",dir="/tmp"))

def mount_scope(scope,scratch):
    source=SCOPES[scope];fd=fixed_directory(source)
    target=scratch/scope; target.mkdir(mode=0o700)
    try:
        before=identity(os.fstat(fd)); original=capacity(fd)
        mount_call(["--bind",f"/proc/self/fd/{fd}",str(target)],fds=(fd,))
        mount_call(["-o","remount,bind,ro",str(target)])
        observed=fixed_directory(target)
        try:
            need(identity(os.fstat(observed))==before and os.fstatvfs(observed).f_flag&os.ST_RDONLY,"SCOPE_MOUNT_UNVERIFIED")
            fresh=fixed_directory(source)
            try:need(identity(os.fstat(fresh))==before and mount_id(fresh)==original["mount_id"],"SOURCE_DRIFT")
            finally:os.close(fresh)
            return observed,target,{"state":"OBSERVED","mount_readonly":True,"recursive_bind":False,**original}
        except BaseException:
            os.close(observed);raise
    finally:os.close(fd)

def file_metadata_at(fd,name):
    # Fixed basename only. Never open the file; check lstat before/after.
    try:
        need(type(name) is str and name not in ("",".","..") and "/" not in name,"METADATA_SCOPE")
        first=os.stat(name,dir_fd=fd,follow_symlinks=False)
        second=os.stat(name,dir_fd=fd,follow_symlinks=False)
        need(stat.S_ISREG(first.st_mode) and first.st_dev==os.fstat(fd).st_dev and
             identity(first)==identity(second) and
             (first.st_size,first.st_blocks,first.st_mtime_ns,first.st_ctime_ns)==
             (second.st_size,second.st_blocks,second.st_mtime_ns,second.st_ctime_ns) and
             uint(first.st_size) and uint(first.st_blocks*512),"FILE_METADATA")
        return {"state":"OBSERVED","logical_bytes":first.st_size,"allocated_bytes":first.st_blocks*512}
    except FileNotFoundError:return {"state":"NOT_PRESENT_AT_SAMPLE"}
    except (OSError,Hold,ValueError,TypeError):return {"state":"NO_VERIFICADO"}


def fixed_db_file_metadata(fd,relative):
    out={k:{"state":"NO_VERIFICADO"} for k in DB_FILES}
    local=os.dup(fd)
    try:
        need(relative in DB_PATHS.values(),"DB_METADATA_SCOPE")
        path=Path(relative)
        root_mount=mount_id(fd)
        for component in path.parts[:-1]:
            child=os.open(component,DIR,dir_fd=local)
            try:need(mount_id(child)==root_mount and
                     identity(os.fstat(child))==identity(os.stat(component,dir_fd=local,follow_symlinks=False)),"DB_METADATA_SCOPE")
            except BaseException:os.close(child);raise
            os.close(local);local=child
        return {k:file_metadata_at(local,path.name+suffix) for k,suffix in DB_FILES.items()}
    except (OSError,ValueError,TypeError):return out
    finally:os.close(local)


def rootless_json_log_metadata(fd):
    # Only the conventional json-file filenames in exact 64-hex container
    # directories, including bounded numeric rotations. Other drivers,
    # renamed/custom logs, and missing entries are never counted as zero.
    end=time.monotonic()+2;containers=matched=logical=allocated=unknown=examined=0
    try:
        root_mount=mount_id(fd)
        with os.scandir(fd) as rows:
            for row in rows:
                containers+=1;need(containers<=MAX_ITEMS and time.monotonic()<end,"LOG_BOUND")
                if not re.fullmatch(r"[0-9a-f]{64}",row.name):unknown+=1;continue
                child=os.open(row.name,DIR,dir_fd=fd)
                try:
                    need(mount_id(child)==root_mount and identity(os.fstat(child))==identity(os.stat(row.name,dir_fd=fd,follow_symlinks=False)),"LOG_SCOPE")
                    n=0
                    with os.scandir(child) as entries:
                        for entry in entries:
                            examined+=1;need(examined<=MAX_ENTRIES and time.monotonic()<end,"LOG_BOUND")
                            if not re.fullmatch(row.name+r"-json\.log(?:\.[1-9][0-9]{0,2}(?:\.gz)?)?",entry.name):continue
                            meta=file_metadata_at(child,entry.name)
                            need(meta["state"]=="OBSERVED","LOG_DRIFT")
                            n+=1;matched+=1;logical+=meta["logical_bytes"];allocated+=meta["allocated_bytes"]
                    if n==0:unknown+=1
                finally:os.close(child)
        need(uint(logical) and uint(allocated),"LOG_TOTAL")
        return {"state":"OBSERVED_CONVENTIONAL_JSON_LOGS","entries_examined":examined,"directory_entries":containers,
                "unknown_directory_entries":unknown,"matched_files":matched,"logical_bytes":logical,
                "allocated_bytes":allocated,"whole_docker_logs":False,"cleanup_authority":False}
    except (OSError,ValueError,TypeError):return {"state":"NO_VERIFICADO"}


def bounded_worker(callback,seconds):
    """Process bound also covers sqlite virtual-table steps that may outlast
    progress handler calls. No raw output; kill/read transaction on timeout."""
    rd,wr=os.pipe()
    pid=os.fork()
    if pid==0:
        os.close(rd)
        try:
            raw=json.dumps(callback(),sort_keys=True,separators=(",",":"),allow_nan=False).encode()
            if len(raw)>MAX_OUTPUT:os._exit(2)
            with os.fdopen(wr,"wb",buffering=0) as stream:stream.write(raw)
            os._exit(0)
        except BaseException:os._exit(2)
    os.close(wr);end=time.monotonic()+seconds;data=bytearray();done=False
    try:
        while time.monotonic()<end:
            ready,_,_=select.select([rd],[],[],max(0,end-time.monotonic()))
            if not ready:break
            block=os.read(rd,4096)
            if not block:done=True;break
            data.extend(block)
            need(len(data)<=MAX_OUTPUT,"WORKER_BOUND")
        need(done,"WORKER_TIMEOUT")
        while True:
            ended,status=os.waitpid(pid,os.WNOHANG)
            if ended:pid=None;break
            need(time.monotonic()<end,"WORKER_TIMEOUT")
            time.sleep(0.005)
        need(os.WIFEXITED(status) and os.WEXITSTATUS(status)==0,"WORKER_HOLD")
        return json.loads(data)
    except (OSError,ValueError,TypeError):
        return {"state":"NO_VERIFICADO"}
    finally:
        os.close(rd)
        if pid is not None:
            try:os.kill(pid,signal.SIGKILL)
            except ProcessLookupError:pass
            os.waitpid(pid,0)

def rootless_docker():
    # No rootful endpoint/CLI. Drop privileges irreversibly before any
    # Docker request. Root data directory observations are separate.
    os.setgroups([]);os.setgid(1000);os.setuid(1000)
    need(os.getuid()==os.geteuid()==1000,"DOCKER_UID")
    path=Path("/run/user/1000/porota-rc6-docker.sock")
    parent=fixed_directory(path.parent)
    try:
        before=os.stat(path.name,dir_fd=parent,follow_symlinks=False)
        meta=os.fstat(parent)
        need(stat.S_ISSOCK(before.st_mode) and before.st_uid==1000 and meta.st_uid==1000 and not meta.st_mode&0o022,"DOCKER_SOCKET")
        def get(endpoint):
            need(endpoint in ("/info","/system/df"),"DOCKER_ENDPOINT")
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
                s.settimeout(3)
                s.connect(f"/proc/self/fd/{parent}/{path.name}")
                s.sendall(("GET "+endpoint+" HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n").encode())
                h=http.client.HTTPResponse(s)
                try:
                    h.begin();need(h.status==200,"DOCKER_RESPONSE")
                    raw=h.read(2*1024**2+1);need(len(raw)<=2*1024**2,"DOCKER_BOUND")
                    def distinct(rows):
                        v=dict(rows);need(len(v)==len(rows),"DOCKER_DUPLICATE");return v
                    def reject(_):raise Hold("DOCKER_NONFINITE")
                    out=json.loads(raw,object_pairs_hook=distinct,parse_constant=reject)
                    need(type(out) is dict,"DOCKER_SCHEMA")
                    return out
                finally:h.close()
        a=get("/info")
        need(type(a.get("SecurityOptions")) is list and "name=rootless" in a["SecurityOptions"] and
             a.get("DockerRootDir")==SCOPES["rootless_store"] and a.get("Driver")=="overlay2" and
             type(a.get("ID")) is str and bool(a["ID"]),"DOCKER_DAEMON")
        out=docker_df_projection(get("/system/df"));after=get("/info")
        need(after.get("ID")==a["ID"] and after.get("DockerRootDir")==a["DockerRootDir"] and
             identity(os.stat(path.name,dir_fd=parent,follow_symlinks=False))==identity(before),"DOCKER_DRIFT")
        return out
    except (OSError,ValueError,TypeError,http.client.HTTPException):
        return {"state":"NO_VERIFICADO"}
    finally:os.close(parent)

def deleted_fd_metadata():
    end=time.monotonic()+2; seen=set(); found=0; total=0; examined=0; pids=0
    try:
        with os.scandir("/proc") as processes:
            for proc in processes:
                if not proc.name.isascii() or not proc.name.isdigit():continue
                pids+=1;need(pids<=1024 and time.monotonic()<end,"FD_BOUND")
                try:
                    with os.scandir("/proc/"+proc.name+"/fd") as fds:
                        for item in fds:
                            examined+=1;need(examined<=16384 and time.monotonic()<end,"FD_BOUND")
                            try:st=os.stat(item.path)
                            except (FileNotFoundError,PermissionError,ProcessLookupError):continue
                            if stat.S_ISREG(st.st_mode) and st.st_nlink==0:
                                k=(st.st_dev,st.st_ino)
                                if k not in seen:
                                    seen.add(k);found+=1;total+=st.st_blocks*512
                except (FileNotFoundError,PermissionError,ProcessLookupError):continue
        need(uint(total),"FD_TOTAL")
        return {"state":"BOUNDED_NONATOMIC","regular_deleted_objects":found,"allocated_bytes":total,
                "fds_examined":examined,"reclaim_authority":False,"global_snapshot":False}
    except (OSError,ValueError,TypeError):return {"state":"NO_VERIFICADO"}

def all_bounded_observations_received(out):
    # No claim of whole filesystem or table coverage. OBSERVED means all fixed
    # bounded observations returned; absence, partial dbstat or sample,
    # unknown Docker count, or fd scan bound leaves PARTIAL.
    return (all(r["state"]=="OBSERVED" for r in out["filesystems"].values()) and
        all(r.get("status")=="BOUNDED_OBSERVED" for r in out["inventory"].values()) and
        all(row["state"]=="OBSERVED" for files in out["database_files"].values() for row in files.values()) and
        out["rootless_json_logs"].get("state")=="OBSERVED_CONVENTIONAL_JSON_LOGS" and
        out["rootless_json_logs"].get("unknown_directory_entries")==0 and
        all(r.get("state")=="DIAGNOSTIC_ONLY" and
            r.get("page_metrics",{}).get("state")=="OBSERVED_SQLITE_PAGE_GEOMETRY" and
            set(r.get("tables",{}))==set(TABLES) and
            all(x.get("state")=="OBSERVED_SAMPLE_ONLY" for x in r["tables"].values()) and
            set(r.get("dbstat",{}))==set(TABLES) and
            all(x.get("state")=="OBSERVED_SQLITE_PAGE_BYTES" for x in r["dbstat"].values())
            for r in out["databases"].values()) and
        out["docker"].get("state")=="ENGINE_REPORTED_DIAGNOSTIC_ONLY" and
        all(out["docker"][k]["unknown"]==0 for k in ("images","containers","volumes","build_cache")) and
        out["deleted_fd"].get("state")=="BOUNDED_NONATOMIC")


def observe_root():
    out=empty()
    try:
        namespace_verified();out["root_effective_verified"]=True;out["private_mount_namespace_verified"]=True
        scratch=scratch_private()
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):return out
    for scope in SCOPES:
        try:
            fd,target,fs=mount_scope(scope,scratch)
            try:
                out["filesystems"][scope]=fs
                out["inventory"][scope]=scope_metadata(fd)
                if scope=="data":
                    for key,relative in DB_PATHS.items():
                        out["database_files"][key]=fixed_db_file_metadata(fd,relative)
                        out["databases"][key]=bounded_worker(lambda relative=relative:audit_path(target/relative,include_dbstat=True),2)
                if scope=="rootless_containers":out["rootless_json_logs"]=rootless_json_log_metadata(fd)
            finally:os.close(fd)
        except (OSError,ValueError,TypeError,subprocess.SubprocessError):continue
    out["docker"]=bounded_worker(rootless_docker,8)
    out["deleted_fd"]=bounded_worker(deleted_fd_metadata,3)
    out["state"]="OBSERVED" if all_bounded_observations_received(out) else "PARTIAL"
    out["reason"]="DIAGNOSTIC_ONLY"
    # Process exit discards private tmpfs and submounts; do not umount host
    # paths or delete any persistent file.
    return out

def exact_command(pin,size):
    need(type(pin) is str and len(pin)==64 and all(x in "0123456789abcdef" for x in pin)
         and type(size) is int and 0<size<=MAX_PAYLOAD,"PAYLOAD_PIN")
    # Only the exact reviewed payload can reach compile/exec; no argument,
    # path or code from operator or root shell. The digest is injected only
    # from the pinned workflow authority, not calculated to bless arbitrary bytes.
    launcher=("import hashlib,sys\nraw=sys.stdin.buffer.read("+str(size+1)+")\n"
              "if len(raw)!="+str(size)+" or hashlib.sha256(raw).hexdigest()!="+repr(pin)+":raise SystemExit(2)\n"
              "sys.argv=['fixed-root-audit','--observe']\n"
              "exec(compile(raw,'<reviewed-root-audit>','exec'),{'__name__':'__main__'})\n")
    return [*ROOT_COMMAND,launcher]

CAPACITY_SCHEMA="rc6.root-storage-capacity-cut.v1"
CAPACITY_SCOPES=("root","data","rootless_store","release_state")


def empty_capacity():
    return {"schema":CAPACITY_SCHEMA,"state":"HOLD","reason":"CAPACITY_UNVERIFIED",
            "account_verified":False,"host_mutations":0,"cleanup_authority":False,
            "release_authority":False,"automatic_go":False,"artifact_required_bytes":"NO_VERIFICADO",
            "filesystems":{key:{"state":"NO_VERIFICADO"} for key in CAPACITY_SCOPES}}


def observe_capacity():
    out=empty_capacity()
    try:
        need(os.getuid()==os.geteuid()==1000 and pwd.getpwuid(1000).pw_name=="porotaadmin","CAPACITY_ACCOUNT")
        out["account_verified"]=True
        for key in CAPACITY_SCOPES:
            try:
                fd=fixed_directory(SCOPES[key])
                try:out["filesystems"][key]={"state":"OBSERVED",**capacity(fd)}
                finally:os.close(fd)
            except (OSError,ValueError,TypeError):continue
        out["state"]="OBSERVED" if all(x["state"]=="OBSERVED" for x in out["filesystems"].values()) else "PARTIAL"
        out["reason"]="CAPACITY_DIAGNOSTIC_ONLY"
    except (OSError,ValueError,TypeError,KeyError):pass
    return out


def validate_capacity_receipt(out):
    base=empty_capacity()
    dynamic={"state","reason","account_verified","filesystems"}
    need(type(out) is dict and set(out)==set(base) and all(type(out[k]) is type(base[k]) and out[k]==base[k] for k in set(base)-dynamic),"CAPACITY_FIELDS")
    need(type(out["account_verified"]) is bool and type(out["filesystems"]) is dict and set(out["filesystems"])==set(CAPACITY_SCOPES),"CAPACITY_FIELDS")
    if not out["account_verified"]:
        need(out==base,"CAPACITY_UNVERIFIED")
        return out
    need(out["reason"]=="CAPACITY_DIAGNOSTIC_ONLY","CAPACITY_REASON")
    for row in out["filesystems"].values():
        if row=={"state":"NO_VERIFICADO"}:continue
        nums=("device","mount_id","total_bytes","free_bytes","available_bytes","total_inodes","available_inodes")
        need(type(row) is dict and set(row)==set((*nums,"state","floor_ok","inode_floor_ok")) and
             row["state"]=="OBSERVED" and all(uint(row[k]) for k in nums) and row["total_bytes"]>0 and row["total_inodes"]>0 and
             0<=row["available_bytes"]<=row["free_bytes"]<=row["total_bytes"] and
             row["available_inodes"]<=row["total_inodes"] and
             row["floor_ok"] is (row["available_bytes"]>=2*GIB) and
             row["inode_floor_ok"] is (row["available_inodes"]*10>=row["total_inodes"]),"CAPACITY_ROW")
    expected="OBSERVED" if all(x["state"]=="OBSERVED" for x in out["filesystems"].values()) else "PARTIAL"
    need(out["state"]==expected,"CAPACITY_STATE")
    return out


def run_receipt(path,capacity_path):
    from scripts import rc6_root_storage_bootstrap_authority as authority
    from scripts.porota_actions_host import connection,ssh_run,decode_receipt
    raw=Path(__file__).read_bytes()
    out=empty();cut=empty_capacity()
    try:
        pin=authority.ROOT_AUDIT_SHA256
        need(len(raw)==authority.ROOT_AUDIT_SIZE and hashlib.sha256(raw).hexdigest()==pin,"PIN")
        command=exact_command(pin,len(raw))
        with connection(os.environ) as (ssh,_scp,_target):
            # Even without sudo authority, preserve a strict non-root actual capacity cut.
            try:
                capacity_result=ssh_run(ssh,["/usr/bin/python3","-I","-S","-B","-","--capacity"],data=raw,timeout=15)
                need(capacity_result.returncode==0 and len(capacity_result.stdout)<=MAX_OUTPUT,"CAPACITY_TRANSPORT")
                cut=validate_capacity_receipt(decode_receipt(capacity_result.stdout))
            except (OSError,ValueError,TypeError,KeyError):pass
            query=ssh_run(ssh,["/usr/bin/sudo","-n","-l","--",*command],timeout=12)
            need(query.returncode==0,"SUDO_EXACT_COMMAND_NOT_AUTHORIZED")
            done=ssh_run(ssh,["/usr/bin/sudo","-n","--",*command],data=raw,timeout=110)
            need(done.returncode==0 and len(done.stdout)<=MAX_OUTPUT,"ROOT_EXECUTION_UNVERIFIED")
            out=validate_root_receipt(decode_receipt(done.stdout))
    except (OSError,ValueError,TypeError,KeyError):pass
    capacity_path.write_text(json.dumps(cut,sort_keys=True)+"\n",encoding="utf-8")
    path.write_text(json.dumps(out,sort_keys=True)+"\n",encoding="utf-8")
    print("RC6_ROOT_DISK_AUDIT="+out["state"]+"|diagnostic_only|automatic_go=NO")
    return 0 if out["state"] in ("OBSERVED","PARTIAL") and out["root_effective_verified"] else 2

def validate_root_receipt(out):
    """Exact redacted allowed shapes, bounded integers, fixed states. Never
    relay arbitrary remote stdout, names, paths, SQL rows or exception text."""
    base=empty(); dynamic={"state","reason","root_effective_verified","private_mount_namespace_verified",
                          "filesystems","inventory","databases","database_files","rootless_json_logs","docker","deleted_fd"}
    need(type(out) is dict and set(out)==set(base) and all(type(out[k]) is type(base[k]) and out[k]==base[k]
        for k in set(base)-dynamic),"RECEIPT_TOP")
    need(out["state"] in ("HOLD","PARTIAL","OBSERVED") and out["reason"] in ("ROOT_AUDIT_UNVERIFIED","DIAGNOSTIC_ONLY")
         and type(out["root_effective_verified"]) is bool and type(out["private_mount_namespace_verified"]) is bool,"RECEIPT_STATE")
    if out["state"]!="HOLD":
        need(out["reason"]=="DIAGNOSTIC_ONLY" and out["root_effective_verified"] and out["private_mount_namespace_verified"],"ROOT_UNVERIFIED")
    else:need(out["reason"]=="ROOT_AUDIT_UNVERIFIED" and
              all(out[k]==base[k] for k in ("filesystems","inventory","databases","database_files","rootless_json_logs","docker","deleted_fd")),"RECEIPT_STATE")
    def maps(name,keys):
        row=out[name];need(type(row) is dict and set(row)==set(keys),"RECEIPT_KEYS");return row
    def nothing(row):return row=={"state":"NO_VERIFICADO"}
    def numbers(row,keys):need(all(uint(row[k]) for k in keys),"RECEIPT_NUMERIC")
    def exact(row,keys):need(type(row) is dict and set(row)==set(keys),"RECEIPT_KEYS")
    for row in maps("filesystems",SCOPES).values():
        if nothing(row):continue
        ns=("device","mount_id","total_bytes","free_bytes","available_bytes","total_inodes","available_inodes")
        exact(row,(*ns,"state","mount_readonly","recursive_bind","floor_ok","inode_floor_ok"));numbers(row,ns)
        need(row["state"]=="OBSERVED" and row["mount_readonly"] is True and row["recursive_bind"] is False and
             0<=row["available_bytes"]<=row["free_bytes"]<=row["total_bytes"] and
             0<=row["available_inodes"]<=row["total_inodes"] and row["total_bytes"]>0 and row["total_inodes"]>0 and
             row["floor_ok"] is (row["available_bytes"]>=2*GIB) and row["inode_floor_ok"] is (row["available_inodes"]*10>=row["total_inodes"]),"RECEIPT_FS")
    for row in maps("inventory",SCOPES).values():
        if row=={"status":"HOLD"}:continue
        need(type(row) is dict and all(type(row.get(k)) is type(v) and row[k]==v for k,v in NO_AUTHORITY.items()),"RECEIPT_SCOPE")
        if row["status"]=="HOLD":
            exact(row,("status","reason",*NO_AUTHORITY));need(row["reason"]=="INVENTORY_BOUND_OR_DRIFT","RECEIPT_SCOPE");continue
        counts=("mounts_not_traversed","entries_examined","regular_files","allocated_regular_bytes","logical_regular_bytes",
                "duplicate_hardlinks","symlinks","special_files","directory_count")
        exact(row,("status","age_allocated_bytes",*counts,*NO_AUTHORITY));numbers(row,counts)
        need(row["status"]=="BOUNDED_OBSERVED" and row["entries_examined"]<=MAX_ENTRIES,"RECEIPT_SCOPE")
        exact(row["age_allocated_bytes"],AGES);numbers(row["age_allocated_bytes"],AGES)
        need(sum(row["age_allocated_bytes"].values())==row["allocated_regular_bytes"],"RECEIPT_AGE")
    for entries in maps("database_files",DB_PATHS).values():
        exact(entries,DB_FILES)
        for row in entries.values():
            if nothing(row) or row=={"state":"NOT_PRESENT_AT_SAMPLE"}:continue
            exact(row,("state","logical_bytes","allocated_bytes"));numbers(row,("logical_bytes","allocated_bytes"))
            need(row["state"]=="OBSERVED","RECEIPT_DB_METADATA")
    logs=out["rootless_json_logs"]
    if not nothing(logs):
        ns=("entries_examined","directory_entries","unknown_directory_entries","matched_files","logical_bytes","allocated_bytes")
        exact(logs,("state",*ns,"whole_docker_logs","cleanup_authority"));numbers(logs,ns)
        need(logs["state"]=="OBSERVED_CONVENTIONAL_JSON_LOGS" and
             logs["unknown_directory_entries"]<=logs["directory_entries"]<=MAX_ITEMS and
             logs["matched_files"]<=logs["entries_examined"]<=MAX_ENTRIES and
             logs["whole_docker_logs"] is False and logs["cleanup_authority"] is False,"RECEIPT_LOGS")
    for row in maps("databases",DB_PATHS).values():
        if nothing(row):continue
        need(type(row) is dict and all(type(row.get(k)) is type(v) and row[k]==v for k,v in NO_AUTH.items()),"RECEIPT_DB")
        if row["state"]=="HOLD":
            exact(row,("state","reason",*NO_AUTH));need(row["reason"] in ("DB_ROOT_READONLY_MOUNT_OR_IDENTITY_UNVERIFIED","READ_SNAPSHOT_UNVERIFIED","CONNECTION_NOT_FRESH"),"RECEIPT_DB");continue
        exact(row,("state","tables","dbstat","page_metrics","wal_checkpoint_executed","snapshot_is_live",*NO_AUTH))
        need(row["state"]=="DIAGNOSTIC_ONLY" and row["wal_checkpoint_executed"] is False and row["snapshot_is_live"] is True,"RECEIPT_DB")
        exact(row["tables"],TABLES)
        for key,entry in row["tables"].items():
            if nothing(entry):continue
            exact(entry,("state","sample_rows","duplicate_groups","extra_rows_in_groups","key_meaning","whole_table","deletion_authority"))
            numbers(entry,("sample_rows","duplicate_groups","extra_rows_in_groups"))
            need(entry["state"]=="OBSERVED_SAMPLE_ONLY" and entry["key_meaning"]==TABLES[key][2] and
                 entry["whole_table"] is False and entry["deletion_authority"] is False and
                 entry["sample_rows"]<=SAMPLE_ROWS and entry["duplicate_groups"]+entry["extra_rows_in_groups"]<=entry["sample_rows"],"RECEIPT_SAMPLE")
        need(type(row["dbstat"]) is dict and set(row["dbstat"])<=set(TABLES),"RECEIPT_DBSTAT")
        for entry in row["dbstat"].values():
            if nothing(entry):continue
            exact(entry,("state","page_bytes","filesystem_allocation","index_page_bytes","index_count"))
            numbers(entry,("page_bytes","index_page_bytes","index_count"))
            need(entry["state"]=="OBSERVED_SQLITE_PAGE_BYTES" and entry["filesystem_allocation"] is False and entry["index_count"]<=64,"RECEIPT_DBSTAT")
        pg=row["page_metrics"]
        if not nothing(pg):
            ns=("page_count","page_size","freelist_count","database_page_bytes","freelist_page_bytes")
            exact(pg,("state",*ns));numbers(pg,ns)
            need(pg["state"]=="OBSERVED_SQLITE_PAGE_GEOMETRY" and pg["page_size"]>0 and pg["freelist_count"]<=pg["page_count"] and
                 pg["database_page_bytes"]==pg["page_count"]*pg["page_size"] and pg["freelist_page_bytes"]==pg["freelist_count"]*pg["page_size"],"RECEIPT_PAGES")
    d=out["docker"]
    if not nothing(d):
        need(type(d) is dict and all(type(d.get(k)) is type(v) and d[k]==v for k,v in NO_AUTH.items()),"RECEIPT_DOCKER")
        if d["state"]=="HOLD":
            exact(d,("state","reason",*NO_AUTH));need(d["reason"]=="DOCKER_DF_SCHEMA_OR_ARITHMETIC_UNVERIFIED","RECEIPT_DOCKER")
        else:
            exact(d,("state","layers_size_reported","images","containers","volumes","build_cache","docker_log_bytes","sum_across_scopes","filesystem_allocation",*NO_AUTH))
            need(d["state"]=="ENGINE_REPORTED_DIAGNOSTIC_ONLY" and d["docker_log_bytes"]=="NO_VERIFICADO_SEPARATE_FILE_METADATA" and d["sum_across_scopes"] is False and d["filesystem_allocation"] is False and uint(d["layers_size_reported"]),"RECEIPT_DOCKER")
            for key,ns in {"images":("Size","SharedSize","reported_per_image_exclusive_sum"),"containers":("SizeRw","SizeRootFs"),
                           "volumes":("Size","RefCount"),"build_cache":("Size",)}.items():
                v=d[key];exact(v,("count","unknown",*ns));numbers(v,("count","unknown",*ns));need(v["unknown"]<=v["count"]<=MAX_ITEMS,"RECEIPT_DOCKER")
            i=d["images"];need(i["Size"]==i["SharedSize"]+i["reported_per_image_exclusive_sum"],"RECEIPT_IMAGE")
    f=out["deleted_fd"]
    if not nothing(f):
        ns=("regular_deleted_objects","allocated_bytes","fds_examined")
        exact(f,("state",*ns,"reclaim_authority","global_snapshot"));numbers(f,ns)
        need(f["state"]=="BOUNDED_NONATOMIC" and f["fds_examined"]<=16384 and f["reclaim_authority"] is False and f["global_snapshot"] is False,"RECEIPT_FD")
    if out["state"]!="HOLD":
        need((out["state"]=="OBSERVED")==all_bounded_observations_received(out),"RECEIPT_COMPLETENESS")
    return out

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--observe",action="store_true")
    group.add_argument("--receipt",type=Path)
    group.add_argument("--capacity",action="store_true")
    parser.add_argument("--capacity-receipt",type=Path)
    a=parser.parse_args()
    if a.capacity:
        if a.capacity_receipt is not None:parser.error("capacity receipt is runner-only")
        try:cut=validate_capacity_receipt(observe_capacity())
        except (ValueError,OSError,TypeError,KeyError):cut=empty_capacity()
        print(json.dumps(cut,sort_keys=True,separators=(",",":")));return 0
    if a.observe:
        try:result=validate_root_receipt(observe_root())
        except (ValueError,OSError,TypeError,KeyError):result=empty()
        print(json.dumps(result,sort_keys=True,separators=(",",":")));return 0
    if a.capacity_receipt is None:parser.error("--capacity-receipt required with --receipt")
    return run_receipt(a.receipt,a.capacity_receipt)

if __name__=="__main__":raise SystemExit(main())
