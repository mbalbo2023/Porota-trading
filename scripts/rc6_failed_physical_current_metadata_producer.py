"""Inert producer seam: future reviewed in-memory caller only.

No main, transport, credential, workflow, provider, host exec, timer command
or generic path. Reuse exact PR1491 host adapter; caller must separately
qualify its reviewed in-memory loader and registered read-only hook.
"""
from pathlib import Path
import stat

from scripts import rc6_failed_physical_current_metadata as meta

MARKET=Path("/opt/porota-trading/data/market")
WATCH=MARKET/"byma_morning_watch_latest.json"
REFERENCE=MARKET/"reference_renewal"/"state.json"
MANIFEST=Path("/opt/porota-trading/data/deploy/porota-deploy-bundle-v2-manifest.json")
REVIEW_REL="ops/policy/rc6-byma-reviewed-authority-v1.json"
UID=1000

def require(ok,reason):
    if not ok:raise meta.MetadataHold(reason)

def optional_existing(adapter,path,cap,*,private=False,private_parent=False):
    """A missing leaf may be unavailable; an alias/racy/unsafe read is RED."""
    require(path.is_absolute(),"FIXED_SOURCE_PATH")
    for parent in path.parents:
        row=parent.lstat()
        require(stat.S_ISDIR(row.st_mode) and not row.st_mode&0o022,"METADATA_PARENT_UNSAFE")
    if private_parent:
        parent=path.parent.lstat()
        require(parent.st_uid==UID and not parent.st_mode&0o077,"REFERENCE_STAGE_UNSAFE")
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    return adapter.read_exact(path,cap,UID,private=private)

def _sources(adapter,identity,manifest_identity):
    """Read only those three fixed metadata files and exact installed policy."""
    expected_dir=identity.state/"releases"/meta.SOURCE/"source"
    policy_path=expected_dir/REVIEW_REL
    raw=adapter.read_exact(policy_path,65536,UID,private=True)
    require(meta.digest(raw)==meta.POLICY,"REVIEW_POLICY_BYTES_DRIFT")
    manifest=adapter.read_exact(MANIFEST,adapter.MAX_MANIFEST,UID,private=False)
    require(meta.digest(manifest)==manifest_identity[2],"INSTALLED_MANIFEST_DRIFT")
    obj=meta.decode(manifest,adapter.MAX_MANIFEST)
    rows=obj.get("files")
    require(type(rows) is list,"INSTALLED_MANIFEST_SCHEMA")
    matches=[r for r in rows if type(r) is dict and r.get("path")==REVIEW_REL]
    require(len(matches)==1 and matches[0]=={"path":REVIEW_REL,"sha256":meta.POLICY,"bytes":len(raw)},
            "REVIEW_POLICY_NOT_EXACT_INSTALLED_MEMBER")
    try:
        REFERENCE.parent.lstat()
    except FileNotFoundError:
        # Missing staging directory is not a successfully observed renewal.
        reference=None
    else:
        reference=optional_existing(adapter,REFERENCE,65536,private=True,private_parent=True)
    return (optional_existing(adapter,WATCH,1024*1024),raw,
            optional_existing(adapter,identity.state/"preopen-last-t10.json",65536,private=True),
            reference)

def _inspect_projection(item, *, role):
    """Only configured limits already validated by Host.check_role, not cgroup use."""
    state=item.get("State");cfg=item.get("HostConfig")
    require(type(state) is dict and type(cfg) is dict and state.get("Running") is True
            and state.get("Restarting") is False,"ROLE_INSPECT_UNVERIFIED")
    keys=("Memory","NanoCpus","CpuQuota","CpuShares","PidsLimit")
    require(all(type(cfg.get(k,0)) is int for k in keys)
            and all(cfg.get(k,0)==0 for k in ("Memory","NanoCpus","CpuQuota"))
            and type(cfg.get("CpuShares")) is int and cfg["CpuShares"]>0
            and type(cfg.get("PidsLimit")) is int and 0<cfg["PidsLimit"]<=512,
            "ROLE_CONFIGURED_POLICY_UNVERIFIED")
    health=state.get("Health")
    status=health.get("Status") if type(health) is dict else None
    require(status is None or status in ("healthy","unhealthy","starting"),"ROLE_HEALTH_UNVERIFIED")
    return {"running":True,"docker_health":status or "NO_VERIFICADO",
            "configured_limits":{"memory_bytes":0,"nano_cpus":0,"cpu_quota":0,
                                 "cpu_shares":cfg["CpuShares"],"pids_limit":cfg["PidsLimit"]},
            "effective_cgroup_limits":"NO_VERIFICADO","instantaneous_host_counters":"NO_VERIFICADO",
            "worker_health":"NO_VERIFICADO"}

def _stable_inspects(manager,current,observer):
    dashboard=manager.check_role(current,"dashboard") # pre-approved exact role inspect only
    return {"observer":_inspect_projection(observer,role="observer"),
            "dashboard":_inspect_projection(dashboard,role="dashboard")}

def _assert_same(a,b):
    require(a==b,"BOUNDED_CURRENT_METADATA_DRIFT")

RETIREMENT={"state":"RETIRED_NON_COLD2_HISTORY_PRESERVED","analytical_completion":"NO_VERIFICADO",
            "historical_files_modified":False}
INVENTORY={"schema":"rc6.retired-history.v3","files":286,"entries":300,"bytes":2979393526,
           "inventory_sha256":"b736cc15caba88c4115278b0e059326787fc7f82b55cee5a2e97602917da8bd6",
           "cold2_archive_policy":"DECOMMISSIONED_OUT_OF_SCOPE"}

def historical_declaration(runtime):
    """Match the exact historical declaration in the authenticated original receipt.
    No predecessor container/source IDs are emitted. Caller must authenticate
    original bytes independently, and current exact release before reading.
    """
    require(type(runtime) is dict,"RETIRED_DECLARATION_UNVERIFIED")
    held=runtime.get("retired_runtime_history")
    require(type(held) is dict and set(held)=={*RETIREMENT,"inventory","predecessor"}
            and all(type(held.get(k)) is type(v) and held[k]==v for k,v in RETIREMENT.items())
            and type(held["inventory"]) is dict and set(held["inventory"])==set(INVENTORY)
            and all(type(held["inventory"].get(k)) is type(v) and held["inventory"][k]==v for k,v in INVENTORY.items()),
            "RETIRED_DECLARATION_UNVERIFIED")
    return {**RETIREMENT,"inventory":dict(INVENTORY)}

def verify_resource_profiles(profiles):
    require(type(profiles) is dict and set(profiles)=={"dashboard","observer"},"RESOURCE_PROFILE")
    for row in profiles.values():
        require(type(row) is dict and set(row)=={"cpu_max","memory_max","cpu_weight"}
                and type(row["cpu_max"]) is str and len(row["cpu_max"])<=18
                and row["cpu_max"].startswith("max ") and row["cpu_max"][4:].isascii()
                and row["cpu_max"][4:].isdigit() and not row["cpu_max"][4:].startswith("0")
                and 1<=int(row["cpu_max"][4:])<=10**9 and row["memory_max"]=="max"
                and type(row["cpu_weight"]) is int and 1<=row["cpu_weight"]<=10000,"RESOURCE_PROFILE")
    require(profiles["observer"]["cpu_weight"]>profiles["dashboard"]["cpu_weight"],"RESOURCE_PROFILE")
    return profiles

def sample_resources(manager,current,canonical_host):
    # This exact short source is pinned in the new actor's hook and can only
    # execute on the two already validated exact roles. No general exec.
    profiles={role:manager.docker.json("container","exec",current["roles"][role],
                  "python","-B","-c",canonical_host.RESOURCE_PROBE,role,timeout=10)
              for role in ("dashboard","observer")}
    canonical_host.validate_resource_evidence(profiles,paper_only=True)
    return verify_resource_profiles(profiles)

def compare_census(census):
    """Count equality is metadata only, never content hash or reclaim proof."""
    require(type(census) is dict and census["state"] in ("OBSERVED_METADATA_ONLY","BLOQUEADO"),"CENSUS_STATE")
    if census["state"]=="BLOQUEADO":
        return {"comparison":"NO_VERIFICADO","counts_equal":None,"hash_custody":False}
    total=census["total"]
    eq=(total["files"],total["entries"],total["logical_bytes"])==(INVENTORY["files"],INVENTORY["entries"],INVENTORY["bytes"])
    return {"comparison":"MATCHED_DECLARATION_COUNTS_ONLY" if eq else "DECLARATION_COUNTS_DIFFER",
            "counts_equal":eq,"hash_custody":False}

def assemble(expected,window_start,window_end,before,after,sources,configured,effective,census):
    result=meta.projection(expected,window_start=window_start,window_end=window_end,
            binding_before=before,binding_after=after,byma_raw=sources[0],policy_raw=sources[1],
            t10_raw=sources[2],reference_raw=sources[3],timer=None)
    result["container_configured_metadata"]=configured
    result["container_effective_cgroup_metadata"]=verify_resource_profiles(effective)
    result["timed_host_utilization"]="NO_VERIFICADO"
    result["t10_timer_reason"]="EXACT_SYSTEMD_READ_NOT_AUTHORIZED_BY_THIS_ROLE"
    result["authenticated_current_producer"]=False
    result["historical_retired_declaration"]={**RETIREMENT,"inventory":dict(INVENTORY)}
    result["retired_metadata_census"]=census
    result["retired_declaration_comparison"]=compare_census(census)
    return result
