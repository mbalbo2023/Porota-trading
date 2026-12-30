"""Local-only candidate for a distinct one-shot READ_ONLY diagnostic.

Never dispatches, opens host credentials, mutates, or grants runtime authority.
Port to a separately pinned successor actor only after full governance review.
The previous installed_sources contract is preserved, not bypassed.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

ROOT = Path("/opt/porota-trading")
MAX_MODULE = 256 * 1024
MAX_MANIFEST = 2 * 1024**2
PINNED_SOURCE = "59b30ab6082572754882f93b1752a8ae1652e94d"
PINNED_TREE = "ee302790f9a8d2f3efff3c3c4949fa6a0fa3fbfc"
PINNED_IMAGE = "sha256:ff09ffe812234810821225d0f5559c2ca0a303ff4c3cb1e4d76767b01f0c3c5a"
PINNED_ATTEMPT = "52823588537-1"
PINNED_RELEASE = "89b0ee84cdb8588265ff35126190a294db24e28381a0a55c5d8ee18254b985dc"
INSTALLED_PINS = {
    'scripts.porota_rootless_host': '4586807f385f8330f177a93187795fed61b98266b61f2b79c2fde3ec0f2ebd6a',
    'rc6_workspace_identity_contract': '15030afd775c1a10f15c8f1b1b501000a2f075b464571baf54821bfe5893318b',
    'scripts.rc6_operator_intent_read_contract':'c678ccdc773a14d300e26f72ea4b2a2495ebe95dc8405dcfdd54cc44249b6da8',
    'rc6_iol_observation_paths':'0e6d418edb0f6a6f90b0c509287ad0e39cdc5f0dbc248c5daad0329c37fada2c',
    'scripts.rc6_retired_runtime_custody':'51a2ba46364cad87ecca9c07c2a4a14024807e25580204719873366987e3e86f',
}
# No file names, values, actual metadata or exceptions are exported to receipt.
STAGES = frozenset({
    "ADMISSION_COORDINATES", "PRIVATE_ROOT_MISSING", "PRIVATE_ROOT_KIND", "PRIVATE_ROOT_UID",
    "PRIVATE_ROOT_MODE", "CURRENT_JSON", "CURRENT_SCHEMA", "CURRENT_STATE", "CURRENT_PHASE",
    "CURRENT_COORDINATES", "CURRENT_ROLES", "CURRENT_DATABASE", "CURRENT_MODE", "CURRENT_ORDER_GUARD",
    "CURRENT_RELEASE_DIGEST", "CURRENT_PAUSE", "RELEASE_DIGEST", "RELEASE_JSON", "RELEASE_SCHEMA",
    "RELEASE_COORDINATES", "RELEASE_MODE", "RELEASE_ORDER_GUARD", "MANIFEST_DESCRIPTOR",
    "MANIFEST_DIGEST", "MANIFEST_SIZE", "MANIFEST_JSON", "MANIFEST_SCHEMA", "MANIFEST_ROWS",
    "MODULE_MANIFEST_MISSING", "MODULE_ANCESTOR_MISSING", "MODULE_ANCESTOR_KIND",
    "MODULE_ANCESTOR_UID", "MODULE_ANCESTOR_MODE", "MODULE_MANIFEST_PIN", "MODULE_ACTUAL_PIN",
    "MODULE_SIZE", "CURRENT_REOBSERVATION", "INTERNAL_UNVERIFIED",
} | {prefix + "_" + suffix
     for prefix in ("CURRENT_READ", "RELEASE_READ", "MANIFEST_READ", "MODULE_READ", "CURRENT_RECHECK")
     for suffix in ("PATH", "ANCESTOR_MISSING", "ANCESTOR_ALIAS", "ANCESTOR_KIND", "ANCESTOR_MODE",
                    "OPEN", "KIND", "LINKS", "UID", "MODE", "SIZE", "STREAM", "DRIFT")})


class InstalledHold(ValueError):
    def __init__(self, stage):
        if stage not in STAGES:
            stage = "INTERNAL_UNVERIFIED"
        self.stage = stage
        super().__init__(stage)


def need(condition, stage):
    if not condition:
        raise InstalledHold(stage)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def hexid(v, n):
    return type(v) is str and re.fullmatch("[0-9a-f]{" + str(n) + "}", v) is not None and v != "0"*n


def strict(raw, limit, stage):
    def pairs(rows):
        result = {}
        for k,v in rows:
            need(k not in result, stage)
            result[k] = v
        return result
    def bad(_):
        raise InstalledHold(stage)
    need(type(raw) is bytes and 0 < len(raw) <= limit, stage)
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=bad)
    except (ValueError, RecursionError, UnicodeError):
        raise InstalledHold(stage) from None


def _stat(path, stage):
    try:
        return path.lstat()
    except OSError:
        raise InstalledHold(stage) from None


def read_exact(path, limit, uid, *, private, prefix):
    path = Path(path)
    def stage(suffix): return prefix + "_" + suffix
    need(path.is_absolute() and ".." not in path.parts, stage("PATH"))
    for ancestor in (path, *path.parents):
        meta = _stat(ancestor, stage("ANCESTOR_MISSING"))
        need(not stat.S_ISLNK(meta.st_mode), stage("ANCESTOR_ALIAS"))
        if ancestor != path:
            need(stat.S_ISDIR(meta.st_mode), stage("ANCESTOR_KIND"))
            need(not meta.st_mode & 0o022, stage("ANCESTOR_MODE"))
    try:
        fd = os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    except OSError:
        raise InstalledHold(stage("OPEN")) from None
    try:
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            need(stat.S_ISREG(before.st_mode), stage("KIND"))
            need(before.st_nlink == 1, stage("LINKS"))
            need(before.st_uid == uid, stage("UID"))
            need(not before.st_mode & (0o077 if private else 0o022), stage("MODE"))
            need(0 < before.st_size <= limit, stage("SIZE"))
            raw = stream.read(limit+1)
            after = os.fstat(stream.fileno())
        def identity(m):
            return m.st_dev,m.st_ino,m.st_size,m.st_mode,m.st_uid,m.st_nlink,m.st_mtime_ns,m.st_ctime_ns
        need(len(raw)==before.st_size and identity(before)==identity(after)==identity(_stat(path,stage("DRIFT"))),stage("DRIFT"))
        return raw
    except OSError:
        raise InstalledHold(stage("STREAM")) from None


def installed_sources(home, expected, release_digest, uid):
    """Preserve the old acceptance predicates with stage-local typed failures.

    Returns source bytes only privately to a caller; caller must compile them
    under pinned MemoryLoader after fixed identity and lock/current checks.
    No path, attribute, digest or exception text in stage-only HOLD.
    """
    expected_coords = {"source_sha":PINNED_SOURCE,"source_tree":PINNED_TREE,
                       "image_id":PINNED_IMAGE,"attempt":PINNED_ATTEMPT}
    need(type(uid) is int and uid==1000 and release_digest==PINNED_RELEASE
         and type(expected) is dict and all(expected.get(k)==v for k,v in expected_coords.items())
         and expected.get("release_manifest_sha256")==PINNED_RELEASE,"ADMISSION_COORDINATES")
    state=home/".local/state/porota-rc6"
    release_dir=state/"releases"/expected["source_sha"]
    for p in (home,state,state/"releases",release_dir,release_dir/"source"):
        m=_stat(p,"PRIVATE_ROOT_MISSING")
        need(stat.S_ISDIR(m.st_mode),"PRIVATE_ROOT_KIND")
        need(m.st_uid==uid,"PRIVATE_ROOT_UID")
        need(not m.st_mode&0o022,"PRIVATE_ROOT_MODE")
    current_raw=read_exact(state/"current.json",MAX_MANIFEST,uid,private=True,prefix="CURRENT_READ")
    current=strict(current_raw,MAX_MANIFEST,"CURRENT_JSON")
    need(type(current) is dict and current.get("schema")=="porota.rootless.deploy.v1","CURRENT_SCHEMA")
    need(current.get("state")=="VALIDADO_RUNTIME","CURRENT_STATE")
    need(current.get("phase")=="COMPLETE","CURRENT_PHASE")
    need(all(current.get(k)==v for k,v in expected_coords.items()),"CURRENT_COORDINATES")
    need(current.get("roles")==expected.get("roles"),"CURRENT_ROLES")
    need(current.get("database")==expected.get("database"),"CURRENT_DATABASE")
    need(current.get("operating_mode")=="PRODUCTION_PAPER" and current.get("execution_mode")=="SIMULATION","CURRENT_MODE")
    need(type(current.get("real_orders_sent")) is int and current["real_orders_sent"]==0,"CURRENT_ORDER_GUARD")
    need(current.get("release_manifest_sha256")==release_digest,"CURRENT_RELEASE_DIGEST")
    need(current.get("operator_pause")==expected.get("operator_pause"),"CURRENT_PAUSE")
    release_raw=read_exact(release_dir/"release.json",MAX_MANIFEST,uid,private=True,prefix="RELEASE_READ")
    need(sha(release_raw)==release_digest,"RELEASE_DIGEST")
    release=strict(release_raw,MAX_MANIFEST,"RELEASE_JSON")
    need(type(release) is dict and release.get("schema")=="porota.release.v1","RELEASE_SCHEMA")
    need(all(release.get(k)==expected[k] for k in ("source_sha","source_tree","image_id")),"RELEASE_COORDINATES")
    need(release.get("operating_mode")=="PRODUCTION_PAPER" and release.get("execution_mode")=="SIMULATION","RELEASE_MODE")
    need(release.get("real_order_capability")=="BLOCKED" and type(release.get("real_orders_sent_required")) is int
         and release["real_orders_sent_required"]==0,"RELEASE_ORDER_GUARD")
    try:
        member=release["members"]["porota-deploy-bundle-v2-manifest.json"]
        need(type(member) is dict and hexid(member.get("sha256"),64) and type(member.get("bytes")) is int
             and 0 < member["bytes"]<=MAX_MANIFEST,"MANIFEST_DESCRIPTOR")
    except (KeyError,TypeError):
        raise InstalledHold("MANIFEST_DESCRIPTOR") from None
    manifest_raw=read_exact(ROOT/"data/deploy/porota-deploy-bundle-v2-manifest.json",MAX_MANIFEST,uid,private=False,prefix="MANIFEST_READ")
    need(sha(manifest_raw)==member["sha256"],"MANIFEST_DIGEST")
    need(len(manifest_raw)==member["bytes"],"MANIFEST_SIZE")
    manifest=strict(manifest_raw,MAX_MANIFEST,"MANIFEST_JSON")
    need(type(manifest) is dict and manifest.get("schema_version")==1 and manifest.get("status")=="GREEN"
         and type(manifest.get("files")) is list and type(manifest.get("file_count")) is int
         and len(manifest["files"])==manifest["file_count"],"MANIFEST_SCHEMA")
    rows={}
    for row in manifest["files"]:
        need(type(row) is dict and set(row)=={"path","sha256","bytes"} and type(row["path"]) is str
             and row["path"] not in rows and hexid(row["sha256"],64)
             and type(row["bytes"]) is int and row["bytes"]>=0,"MANIFEST_ROWS")
        rows[row["path"]]=row
    modules={}
    for name,pin in INSTALLED_PINS.items():
        rel=name.replace(".","/")+".py"
        need(rel in rows,"MODULE_MANIFEST_MISSING")
        row=rows[rel]; path=release_dir/"source"/rel
        for p in path.parents:
            if p==release_dir: break
            m=_stat(p,"MODULE_ANCESTOR_MISSING")
            need(stat.S_ISDIR(m.st_mode),"MODULE_ANCESTOR_KIND")
            need(m.st_uid==uid,"MODULE_ANCESTOR_UID")
            need(not m.st_mode&0o077,"MODULE_ANCESTOR_MODE")
        raw=read_exact(path,MAX_MODULE,uid,private=True,prefix="MODULE_READ")
        need(row["sha256"]==pin,"MODULE_MANIFEST_PIN")
        need(sha(raw)==pin,"MODULE_ACTUAL_PIN")
        need(len(raw)==row["bytes"],"MODULE_SIZE")
        modules[name]=raw
    need(read_exact(state/"current.json",MAX_MANIFEST,uid,private=True,prefix="CURRENT_RECHECK")
         ==current_raw,"CURRENT_REOBSERVATION")
    return modules,(sha(current_raw),sha(release_raw),sha(manifest_raw))


def sanitized_hold(error):
    """Only a fixed enum survives. Do not publish paths, values, raw exception."""
    stage=error.stage if isinstance(error,InstalledHold) else "INTERNAL_UNVERIFIED"
    return {"schema":"rc6.installed-source-substage-hold.v1","state":"HOLD",
            "stage":stage,"current_binding":"NO_VERIFICADO","real_orders_sent":None,
            "write_authority":False,"archive_authority":False,"refresh_authority":False,
            "automatic_go":False}
