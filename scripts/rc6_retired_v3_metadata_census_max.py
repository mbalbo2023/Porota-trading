"""READ_ONLY metadata census of exact retired-history V3 scope; local proposal.

No CLI, workflow, locks, release/host credentials or mutation. Internal caller
must first authenticate a currently bound runtime receipt, physical DB root,
owner, PAPER0 and effective PAUSE, then hold existing shared host fences and
recheck current identity before/after. A metadata census is not custody,
deletion authority, runtime certification or global atomicity.
"""
from contextlib import ExitStack, contextmanager
import errno
import json
import os
from pathlib import Path
import re
import stat
import time

from scripts import rc6_retired_runtime_custody as v3
from scripts.porota_rootless_host import DB_RELATIVE

SCHEMA="rc6.retired-history-v3-metadata-census.v2"
# Existing retired metadata survey's bound; NOT the deployment hash budget.
MAX_SECONDS=10
MAX_ENTRIES=v3.MAX_ENTRIES
MAX_ANCESTOR_DEPTH=32
MAX_DEPTH=16
UINT_MAX=2**63-1
FAMILIES=("performance","shadow")
KINDS=("base","segment","manifest","sidecar","latest_report","unknown")
COUNTS=("files","directories","entries","logical_bytes","allocated_file_bytes")
MAXIMA=("max_file_logical_bytes","max_file_allocated_bytes")
SIDECARS=("-wal","-shm","-journal")
HEX=re.compile(r"[0-9a-f]{64}\Z")
DB_KEYS={"device","inode","dataset_sha256","paper_mode","real_orders_sent"}


class CensusHold(ValueError):
    def __init__(self,reason,dimension=None,limit=None):
        super().__init__(reason)
        self.reason=reason
        self.dimension=dimension
        self.limit=limit


def need(ok,reason):
    if not ok:
        raise CensusHold(reason)


def uint(value):
    return type(value) is int and 0<=value<=UINT_MAX


def counts():
    return dict.fromkeys(COUNTS+MAXIMA,0)


def fixed_receipt():
    return {"schema":SCHEMA,"scope":"NON_COLD2_V3_METADATA_ONLY","read_only":True,
            "cold2_archive_policy":"DECOMMISSIONED_OUT_OF_SCOPE",
            "allocated_bytes_scope":"REGULAR_FILE_ST_BLOCKS_TIMES_512_NOT_RECLAIM",
            "global_snapshot":"NO_VERIFICADO","runtime_state":"NO_VERIFICADO",
            "hash_custody":False,"admission_authority":False,"deletion_authority":False,
            "runtime_authority":False}


def performance_kind(name,base,is_file):
    if not is_file:
        return "unknown"
    prefix=base+".performance.sqlite"
    if name==prefix:
        return "base"
    segment=re.escape(prefix)+r"\.segment\.[0-9]{6,}\.sqlite"
    if re.fullmatch(segment,name):
        return "segment"
    if name==prefix+".segments.json":
        return "manifest"
    if name==prefix+".latest.json":
        return "latest_report"
    if any(name==prefix+s for s in SIDECARS) or re.fullmatch(segment+r"(?:-wal|-shm|-journal)",name):
        return "sidecar"
    return "unknown"


def _meta(meta):
    # Reuse canonical V3 stable object identity, add ownership and allocation
    # evidence relevant to this metadata census; no payload reads.
    return (*v3._identity(meta),meta.st_uid,meta.st_gid,meta.st_blocks)


def _anchor(meta):
    # Ancestors outside the enumerated namespace may have unrelated churn.
    # Their named directory inode/type/owner/mode must still stay identical.
    return (meta.st_dev,meta.st_ino,meta.st_mode,meta.st_uid,meta.st_gid)


def _validated_db(expected):
    return (type(expected) is dict and set(expected)==DB_KEYS
            and uint(expected["device"]) and uint(expected["inode"]) and expected["inode"]>0
            and type(expected["dataset_sha256"]) is str and HEX.fullmatch(expected["dataset_sha256"])
            and expected["dataset_sha256"]!="0"*64
            and expected["paper_mode"]=="PRODUCTION_PAPER"
            and type(expected["real_orders_sent"]) is int and expected["real_orders_sent"]==0)


def observe(validated_root, expected_db, owner_uid, *, _clock=time.monotonic):
    """Internal observation of fixed DB namespace, not a callable host CLI.

    validated_root is supplied only by future reviewed admitted host binding,
    never by dispatch. Synthetic tests pass temporary roots. No arbitrary DB
    basename/path/SQL is accepted. Caller owns authenticating expected_db;
    this helper checks exact named metadata and owner against that binding.
    """
    result=fixed_receipt()
    try:
        need(_validated_db(expected_db),"DATABASE_BINDING_UNVERIFIED")
        need(type(owner_uid) is int and owner_uid==os.geteuid() and owner_uid>0,"OWNER_UNVERIFIED")
        root=Path(validated_root)
        need(root.is_absolute() and ".." not in root.parts and len(root.parts)>1,"ROOT_UNVERIFIED")
        database=root/DB_RELATIVE
        need(len(database.parent.parts)<=MAX_ANCESTOR_DEPTH,"ROOT_UNVERIFIED")
        deadline=_clock()+MAX_SECONDS
        path_flags=os.O_PATH|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
        read_flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK

        def budget(dimension,limit):
            raise CensusHold("CENSUS_BUDGET",dimension,limit)

        def check_time():
            if _clock()>=deadline:
                budget("DEADLINE_SECONDS",MAX_SECONDS)

        def measured(fn):
            check_time()
            value=fn()
            check_time()
            return value

        def named(name,parent,*,optional=False):
            check_time()
            try:
                value=os.stat(name,dir_fd=parent,follow_symlinks=False)
            except FileNotFoundError:
                if optional:
                    check_time()
                    return None
                raise
            check_time()
            return value

        def owned(meta):
            need(meta.st_uid==owner_uid,"OWNER_UNVERIFIED")
            need(meta.st_dev==expected_db["device"],"DEVICE_UNVERIFIED")

        @contextmanager
        def directory(name,parent,before,*,managed=False,strong=False):
            need(stat.S_ISDIR(before.st_mode),"SHAPE_UNVERIFIED")
            if managed:
                owned(before)
            fingerprint=_meta if strong else _anchor
            fd=None
            try:
                check_time()
                # Assign before checking the deadline; always close even if
                # the post-open deadline expires.
                fd=os.open(name,path_flags,dir_fd=parent)
                opened=measured(lambda:os.fstat(fd))
                need(fingerprint(opened)==fingerprint(before),"OBSERVATION_DRIFT")
                yield fd
                need(fingerprint(measured(lambda:os.fstat(fd)))==fingerprint(before)
                     and fingerprint(named(name,parent))==fingerprint(before),"OBSERVATION_DRIFT")
            finally:
                if fd is not None:
                    os.close(fd)

        def db_anchor(parent):
            info=named(database.name,parent)
            need(stat.S_ISREG(info.st_mode) and info.st_nlink==1,"DATABASE_BINDING_UNVERIFIED")
            owned(info)
            need((info.st_dev,info.st_ino)==(expected_db["device"],expected_db["inode"]),
                 "DATABASE_BINDING_UNVERIFIED")
            # Native data may be undergoing normal writes even under PAUSE.
            # Only named immutable identity metadata is bound here, not bytes.
            return _anchor(info)+(info.st_nlink,)

        def one_pass():
            family={k:counts() for k in FAMILIES}
            kinds={k:counts() for k in KINDS}
            private={}
            seen=set()
            scanned=visited=0

            def children(fd,before):
                nonlocal scanned
                read_fd=None
                try:
                    check_time()
                    read_fd=os.open(".",read_flags,dir_fd=fd)
                    need(_meta(measured(lambda:os.fstat(read_fd)))==_meta(before),"OBSERVATION_DRIFT")
                    found=[]
                    with os.scandir(read_fd) as iterator:
                        for item in iterator:
                            scanned+=1
                            if scanned>MAX_ENTRIES:
                                budget("SCANNED_ENTRIES",MAX_ENTRIES)
                            check_time()
                            found.append(item.name)
                    need(_meta(measured(lambda:os.fstat(read_fd)))==_meta(before),"OBSERVATION_DRIFT")
                    return sorted(found)
                finally:
                    if read_fd is not None:
                        os.close(read_fd)

            def add(target,meta,is_file):
                target["entries"]+=1
                target["files" if is_file else "directories"]+=1
                if is_file:
                    need(uint(meta.st_size) and uint(meta.st_blocks),"METADATA_UNVERIFIED")
                    target["logical_bytes"]+=meta.st_size
                    target["allocated_file_bytes"]+=meta.st_blocks*512
                    target[MAXIMA[0]]=max(target[MAXIMA[0]],meta.st_size)
                    target[MAXIMA[1]]=max(target[MAXIMA[1]],meta.st_blocks*512)
                if not all(uint(v) for v in target.values()):
                    budget("COUNT_REPRESENTATION",UINT_MAX)

            def visit(name,parent,relative,family_name,depth=0,*,optional=False,kind=None):
                nonlocal visited
                if depth>MAX_DEPTH:
                    budget("DEPTH",MAX_DEPTH)
                before=named(name,parent,optional=optional)
                if before is None:
                    return
                owned(before)
                visited+=1
                if visited>MAX_ENTRIES:
                    budget("TOTAL_ENTRIES",MAX_ENTRIES)
                ident=(before.st_dev,before.st_ino)
                need(ident not in seen and ident!=(expected_db["device"],expected_db["inode"]),
                     "INODE_ALIAS")
                seen.add(ident)
                is_file=stat.S_ISREG(before.st_mode)
                is_dir=stat.S_ISDIR(before.st_mode)
                need(is_file and before.st_nlink==1 or is_dir,"SHAPE_UNVERIFIED")
                need(uint(before.st_size) and uint(before.st_blocks),"METADATA_UNVERIFIED")
                key=(family_name,relative)
                need(key not in private,"INODE_ALIAS")
                private[key]=_meta(before)
                add(family[family_name],before,is_file)
                if family_name=="performance":
                    if kind is None:
                        kind=performance_kind(name,database.name,is_file)
                    add(kinds[kind],before,is_file)
                if is_dir:
                    with directory(name,parent,before,managed=True,strong=True) as fd:
                        for child in children(fd,before):
                            visit(child,fd,relative+(child,),family_name,depth+1,kind=kind)
                else:
                    # lstat only: never open regular file payload.
                    need(_meta(named(name,parent))==_meta(before),"OBSERVATION_DRIFT")

            with ExitStack() as stack:
                ancestors={}
                for path in reversed(database.parents):
                    parent=ancestors.get(path.parent)
                    # Root '/' is only absolute open; all other traversal uses
                    # dirfd. Anchor ancestors allow unrelated entry churn.
                    actual_name=str(path) if parent is None else path.name
                    before=named(actual_name,parent)
                    managed=path==database.parent
                    # Tie ancestor custody across both passes as well as before/
                    # after each pass. No path or fingerprint escapes the child.
                    private[("anchor",path.parts)]=_meta(before) if managed else _anchor(before)
                    fd=stack.enter_context(directory(actual_name,parent,before,managed=managed,strong=managed))
                    ancestors[path]=fd
                    # Avoid path.parent==path at root on subsequent iterations.
                db_fd=ancestors[database.parent]
                identity_before=db_anchor(db_fd)
                db_meta=measured(lambda:os.fstat(db_fd))
                # Same V3 fixed shadow roots. Never enumerate data/deploy or
                # inspect COLD2. Optional ancestors must be actual directories.
                artifact_parent=named("artifacts",db_fd,optional=True)
                if artifact_parent is not None:
                    private[("anchor",("artifacts",))]=_meta(artifact_parent)
                    with directory("artifacts",db_fd,artifact_parent,managed=True,strong=True) as art_fd:
                        artifact=named(database.name,art_fd,optional=True)
                        if artifact is not None:
                            private[("anchor",("artifacts",database.name))]=_meta(artifact)
                            with directory(database.name,art_fd,artifact,managed=True,strong=True) as namespace:
                                for name in v3._ARTIFACT_NAMES:
                                    visit(name,namespace,(name,),"shadow",optional=True)
                prefix=database.name+".performance.sqlite"
                for name in children(db_fd,db_meta):
                    if name.startswith(prefix):
                        visit(name,db_fd,(name,),"performance")
                need(db_anchor(db_fd)==identity_before,"DATABASE_BINDING_UNVERIFIED")
            total={k:sum(x[k] for x in family.values()) for k in COUNTS}
            total.update({k:max(x[k] for x in family.values()) for k in MAXIMA})
            if not all(uint(v) for v in total.values()):
                budget("COUNT_REPRESENTATION",UINT_MAX)
            need(all(sum(x[k] for x in kinds.values())==family["performance"][k] for k in COUNTS)
                 and all(max(x[k] for x in kinds.values())==family["performance"][k] for k in MAXIMA),
                 "COUNTER_QUORUM")
            check_time()
            return family,kinds,total,private,identity_before

        # Strong consistency proof across two bounded passes, with one shared
        # deadline. No claims of atomic filesystem snapshot or byte custody.
        first=one_pass()
        second=one_pass()
        need(first==second,"OBSERVATION_DRIFT")
        check_time()
        return {**result,"state":"OBSERVED_METADATA_ONLY","families":first[0],
                "performance_kinds":first[1],"total":first[2],
                "database_identity_metadata_rechecked":True,"stable_metadata_passes":2}
    except CensusHold as exc:
        detail={"reason":exc.reason}
        if exc.dimension is not None:
            detail.update(dimension=exc.dimension,limit=exc.limit)
        return {**result,"state":"BLOQUEADO",**detail}
    except OSError as exc:
        reason={errno.EACCES:"ACCESS_DENIED",errno.EPERM:"ACCESS_DENIED",
                errno.ENOENT:"ENTRY_MISSING",errno.ELOOP:"SHAPE_UNVERIFIED",
                errno.ENOTDIR:"SHAPE_UNVERIFIED",errno.ESTALE:"OBSERVATION_DRIFT"}.get(exc.errno,"IO_ERROR")
        return {**result,"state":"BLOQUEADO","reason":reason}
    except (TypeError,ValueError,AttributeError,OverflowError,RecursionError):
        return {**result,"state":"BLOQUEADO","reason":"INPUT_UNVERIFIED"}



# Future transport consumer seam; no network, credentials, file I/O or action.
MAX_WIRE_BYTES=8192
FAIL_REASONS=frozenset(("DATABASE_BINDING_UNVERIFIED","OWNER_UNVERIFIED",
    "ROOT_UNVERIFIED","SHAPE_UNVERIFIED","DEVICE_UNVERIFIED","OBSERVATION_DRIFT",
    "INODE_ALIAS","METADATA_UNVERIFIED","COUNTER_QUORUM","ACCESS_DENIED","IO_ERROR",
    "ENTRY_MISSING","INPUT_UNVERIFIED","CENSUS_BUDGET"))


def decode_receipt(raw):
    """Strict, sanitized wire schema. Never admits deployment/deletion."""
    def demand(ok):
        if not ok:
            raise ValueError("CENSUS_RECEIPT_INVALID")
    def unique(items):
        out={}
        for k,v in items:
            demand(k not in out)
            out[k]=v
        return out
    def count_ok(row):
        return (type(row) is dict and set(row)==set(COUNTS+MAXIMA)
                and all(uint(x) for x in row.values())
                and row["entries"]==row["files"]+row["directories"]<=MAX_ENTRIES
                and row["allocated_file_bytes"]%512==0
                and row[MAXIMA[1]]%512==0
                and all((0<=row[maximum]<=row[sum_key] and
                         (row["files"]*row[maximum]>=row[sum_key]) and
                         (row["files"]>0 or row[maximum]==row[sum_key]==0))
                        for maximum,sum_key in zip(MAXIMA,COUNTS[-2:])))
    demand(type(raw) is bytes and 0<len(raw)<=MAX_WIRE_BYTES)
    try:
        p=json.loads(raw,object_pairs_hook=unique,
            parse_constant=lambda _:(_ for _ in ()).throw(ValueError("CENSUS_RECEIPT_INVALID")))
        fixed=fixed_receipt()
        demand(type(p) is dict and all(k in p and type(p[k]) is type(v) and p[k]==v for k,v in fixed.items()))
        if p.get("state")=="OBSERVED_METADATA_ONLY":
            demand(set(p)==set(fixed)|{"state","families","performance_kinds","total",
                       "database_identity_metadata_rechecked","stable_metadata_passes"}
                   and p["database_identity_metadata_rechecked"] is True
                   and type(p["stable_metadata_passes"]) is int and p["stable_metadata_passes"]==2
                   and type(p["families"]) is dict and set(p["families"])==set(FAMILIES)
                   and type(p["performance_kinds"]) is dict and set(p["performance_kinds"])==set(KINDS)
                   and all(count_ok(x) for x in (*p["families"].values(),*p["performance_kinds"].values(),p["total"]))
                   and all(sum(x[k] for x in p["families"].values())==p["total"][k] for k in COUNTS)
                   and all(sum(x[k] for x in p["performance_kinds"].values())==p["families"]["performance"][k] for k in COUNTS)
                   and all(max(x[k] for x in p["families"].values())==p["total"][k] for k in MAXIMA)
                   and all(max(x[k] for x in p["performance_kinds"].values())==p["families"]["performance"][k] for k in MAXIMA))
        else:
            demand(p.get("state")=="BLOQUEADO" and type(p.get("reason")) is str and p["reason"] in FAIL_REASONS)
            exact=set(fixed)|{"state","reason"}
            if p["reason"]=="CENSUS_BUDGET":
                limits={"DEADLINE_SECONDS":MAX_SECONDS,"SCANNED_ENTRIES":MAX_ENTRIES,
                        "TOTAL_ENTRIES":MAX_ENTRIES,"DEPTH":MAX_DEPTH,
                        "COUNT_REPRESENTATION":UINT_MAX}
                demand(set(p)==exact|{"dimension","limit"} and type(p["dimension"]) is str
                       and p["dimension"] in limits and type(p["limit"]) is int
                       and p["limit"]==limits[p["dimension"]])
            else:
                demand(set(p)==exact)
        return p
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,RecursionError):
        raise ValueError("CENSUS_RECEIPT_INVALID") from None
