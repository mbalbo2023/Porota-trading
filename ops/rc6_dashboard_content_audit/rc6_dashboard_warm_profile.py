"""Bounded offhost dashboard memory diagnosis; never invoke on a deployed host.

Run inside the authenticated release image, --network none, read-only /app,
tmpfs /tmp, UID 1000, no provider secrets or production DB. The existing
release_fixture builds a synthetic ledger in a separate preparation process.
Call actual o_dashboard.app through in-process ASGI TestClient and read-only
GETs, not the fixture's lighter build_page-only HTTP shim.
"""
import argparse
from collections import Counter
import ctypes
import gc
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

SCHEMA = "rc6.dashboard-offhost-warm-profile.v1"
TOKEN = "dashboard-warm-synthetic-only-" + "x" * 32
MAX_CHILD_OUTPUT_BYTES = 512 * 1024
MAX_ROUTES = 110
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_FIXTURE_DB_BYTES = 32 * 1024 * 1024
REQUIRED_REJECTIONS = {"401", "403"}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("PROFILE_MODULE_UNAVAILABLE")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FIXTURE_DB_BYTES:
        raise RuntimeError("PROFILE_FIXTURE_FILE_BOUND")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixtures_root(root, trial):
    path = trial / "data"
    path.mkdir(parents=True, exist_ok=False)
    # Both paths only point under this child's own temporary directory.
    os.environ.update(PAPER_V17_DB_PATH=str(path / "observer.db"),
                      DB_PATH=str(path / "observer.db"), DATA_DIR=str(path),
                      DASHBOARD_OPERATION_MODE="PRODUCTION_PAPER",
                      POROTA_RC6_MARKET_PROVIDER="IOL_REST",
                      POROTA_SHADOW_RUNTIME_ROOT=str(trial / "shadow"),
                      DASHBOARD_SESSION_STORE=str(trial / "sessions.json"),
                      DASHBOARD_ACCESS_TOKEN=TOKEN)
    return path


def prepare(root, trial):
    data=fixtures_root(root,trial)
    sys.path.insert(0, str(root))
    fixture=load(root / "tests/ci_trader_terminal_browser.py", "profile_ci_browser_fixture")
    from cg_paper_workspace import mark_new_database, identity_from_connection
    # Existing fixture: same reproducible synthetic schemas and route clock as CI.
    with fixture.release_fixture(str(data)) as (database, now):
        if Path(database).resolve() != (data / "observer.db").resolve():
            raise RuntimeError("PROFILE_FIXTURE_DB_COORDINATE_MISMATCH")
        with sqlite3.connect(database) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='paper_workspace'").fetchone():
                mark_new_database(db)
            row=db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if row != ("PRODUCTION_PAPER",0):
                raise RuntimeError("PROFILE_UNSAFE_FIXTURE")
            identity_from_connection(db)
        (trial / "operation_mode.json").write_text(json.dumps({"mode":"PRODUCTION_PAPER"}))
        (trial / "fixture.json").write_text(json.dumps({"clock": now.isoformat(),
                                                      "db_sha256":sha(database)}))
    return {"state":"PREPARED_SYNTHETIC_FIXTURE"}


def snap(profile):
    out=profile.memory()
    # PSS_Anon is distinct from total PSS and from file page cache.
    attributes={"Pss_Anon":"pss_anon_kib","Pss_File":"pss_file_kib","SwapPss":"swap_pss_kib",
                "Private_Dirty":"private_dirty_kib"}
    with open("/proc/self/smaps_rollup", encoding="utf-8") as fh:
        for line in fh:
            key,_,value=line.partition(":")
            if key in attributes:
                out[attributes[key]]=int(value.strip().split()[0])
    return out


def network_and_process_guard(trial):
    counts=Counter()
    # No child subprocesses/provider wire or sockets addressing another host.
    # TestClient's AnyIO/asyncio self-pipe socketpair is an in-process transport;
    # never connect, DNS, sendto, bind/listen or spawn.
    blocked={"socket.connect","socket.getaddrinfo","socket.gethostbyname",
             "socket.gethostbyaddr","socket.getnameinfo","socket.sendto","socket.sendmsg","socket.bind",
             "subprocess.Popen","os.system","os.exec","os.posix_spawn","os.fork","os.forkpty"}
    def guard(event,args):
        if event in blocked:
            counts[event]+=1
            raise PermissionError("PROFILE_SIDE_EFFECT_BLOCKED")
    sys.addaudithook(guard)
    return counts


def get_routes():
    from rc6_trader_dashboard.navigation import CANONICAL_PATHS
    from scripts.rc6_dashboard_playwright_postdeploy import SECONDARY_ROUTES
    canonical=tuple(sorted(CANONICAL_PATHS))
    secondary=tuple(sorted(SECONDARY_ROUTES))
    if not 1 <= len(canonical) <= MAX_ROUTES or len(canonical)+len(secondary)>MAX_ROUTES:
        raise RuntimeError("PROFILE_ROUTE_BOUND")
    # Only relative GETs chosen by the canonical audit's static inventory.
    for path in canonical+secondary:
        if not isinstance(path,str) or not path.startswith("/") or path.startswith("//") or "://" in path:
            raise RuntimeError("PROFILE_ROUTE_INVALID")
    return canonical,secondary


def route_round(client, paths, canonical):
    results=[]
    for path in paths:
        t=time.monotonic_ns()
        try:
            with client.stream("GET",path,follow_redirects=False) as response:
                size=0
                digest=hashlib.sha256()
                for chunk in response.iter_bytes():
                    size+=len(chunk)
                    if size>MAX_RESPONSE_BYTES:
                        raise RuntimeError("PROFILE_RESPONSE_TOO_LARGE")
                    digest.update(chunk)
                result={"path":path,"status":response.status_code,
                        "bytes":size,"sha256":digest.hexdigest(),
                        "read_queries":response.headers.get("x-porota-read-queries"),
                        "canonical_projection":bool(response.headers.get("x-porota-projection"))}
        except Exception as error:
            result={"path":path,"error_type":type(error).__name__}
        result["elapsed_ms"]=round((time.monotonic_ns()-t)/1_000_000,3)
        results.append(result)
        if path in canonical and (result.get("status")!=200 or not result.get("canonical_projection")):
            break
    return results


def measure(root, trial):
    from datetime import datetime
    witness=json.loads((trial/"fixture.json").read_text())
    database=trial/"data"/"observer.db"
    if not database.is_file() or sha(database)!=witness["db_sha256"]:
        raise RuntimeError("PROFILE_FIXTURE_MUTATED_BEFORE_MEASUREMENT")
    sys.path.insert(0,str(root))
    os.environ.update(PAPER_V17_DB_PATH=str(database), DB_PATH=str(database),
                      DATA_DIR=str(database.parent), DASHBOARD_OPERATION_MODE="PRODUCTION_PAPER",
                      POROTA_RC6_MARKET_PROVIDER="IOL_REST",
                      POROTA_SHADOW_RUNTIME_ROOT=str(trial/"shadow"),
                      DASHBOARD_SESSION_STORE=str(trial/"sessions.json"),
                      DASHBOARD_ACCESS_TOKEN=TOKEN)
    profile=load(Path(__file__).with_name("rc6_import_profile.py"),"rc6_import_profile_helper")
    measurements={}
    def point(name):
        measurements[name]=snap(profile)
    point("stdlib_before_dashboard")
    roots_before=set(sys.modules)
    side_effects=network_and_process_guard(trial)
    t=time.monotonic_ns()
    import o_dashboard as dashboard
    cold_ms=round((time.monotonic_ns()-t)/1_000_000,3)
    point("dashboard_imported")
    cold_modules=set(sys.modules)
    # Match CI's fixed synthetic observation cut. No change to installed code.
    from functools import partial
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from rc6_trader_dashboard.projection import Store
    import ay_dashboard_auth as auth
    canonical,secondary=get_routes()
    paths=canonical+secondary
    with patch("rc6_trader_dashboard.routes.Store",partial(Store,now=datetime.fromisoformat(witness["clock"]))):
        with TestClient(dashboard.app,base_url="http://profile.invalid") as client:
            unauthorized=client.get(canonical[0],follow_redirects=False).status_code
            if str(unauthorized) not in REQUIRED_REJECTIONS:
                raise RuntimeError("PROFILE_AUTHORIZATION_NOT_ENFORCED")
            if auth.TOKEN_BEARER!=TOKEN:
                raise RuntimeError("PROFILE_AUTH_TOKEN_CONFIG_MISMATCH")
            client.headers["Authorization"]="Bearer "+TOKEN
            point("asgi_client_ready")
            first=route_round(client,paths,canonical)
            point("warm_first_round")
            n_collected=gc.collect()
            point("after_gc")
            trim_status="UNAVAILABLE"
            try:
                trim=ctypes.CDLL(None).malloc_trim
                trim.argtypes=[ctypes.c_size_t]; trim.restype=ctypes.c_int
                trim_status=f"RETURN_{trim(0)}"
            except (AttributeError,OSError):
                pass
            point("after_fixture_only_malloc_trim")
            second=route_round(client,paths,canonical)
            point("warm_second_round")
        # Close TestClient to distinguish AnyIO thread lifetime from heap retention.
        point("asgi_client_closed")
    with sqlite3.connect(database.resolve().as_uri()+"?mode=ro",uri=True) as db:
        state=db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
    post_modules=set(sys.modules)
    heavy=("numpy","scipy","pandas","sklearn","onnxruntime","torch","matplotlib","polars")
    statuses_ok=(len(first)==len(second)==len(paths) and
                 all(r.get("status")==200 and r.get("canonical_projection") for rows in (first,second)
                     for r in rows))
    same_status=(len(first)==len(second) and all((a.get("status"),a.get("error_type"))==
                  (b.get("status"),b.get("error_type")) for a,b in zip(first,second)))
    stable_db=sha(database)==witness["db_sha256"]
    observed=(statuses_ok and same_status and stable_db and state==("PRODUCTION_PAPER",0) and
              not side_effects)
    return {"state":"OBSERVED_OFFHOST_SYNTHETIC" if observed else "NO_VERIFICADO",
            "scope":"actual_dashboard_asgi_testclient_synthetic_ledger_serial_GET",
            "real_runtime":"NO_VERIFICADO","provider_or_process_attempts":dict(side_effects),
            "db_unchanged":stable_db,"fixture_paper_zero_orders":state==("PRODUCTION_PAPER",0),
            "first_unauthorized_status":unauthorized,
            "canonical_count":len(canonical),"secondary_count":len(secondary),
            "route_sequence_sha256":hashlib.sha256(json.dumps(paths,separators=(",",":")).encode()).hexdigest(),
            "cold_ms":cold_ms,"gc_collected":n_collected,"fixture_only_malloc_trim":trim_status,
            "measurements":measurements,"cold_module_roots":profile.module_roots(cold_modules-roots_before),
            "warm_module_roots":profile.module_roots(post_modules-cold_modules),
            "heavy_roots_after_cold":[x for x in heavy if x in cold_modules],
            "heavy_roots_after_warm":[x for x in heavy if x in post_modules],
            "new_modules_cold":len(cold_modules-roots_before),"new_modules_warm":len(post_modules-cold_modules),
            "rounds":[first,second],"repeat_status_parity":same_status,
            "identical_response_digests":sum(a.get("sha256") is not None and a.get("sha256")==b.get("sha256")
                                              for a,b in zip(first,second)),
            "limits":"serial fixture, not production DB/workload, no browser process; malloc_trim only offhost"}


def child(root,trial,kind):
    try:
        result=prepare(root,trial) if kind=="prepare" else measure(root,trial)
    except Exception as exc:
        # Never leak route response body, paths, credentials or exception values.
        result={"state":"NO_VERIFICADO","error_type":type(exc).__name__}
        import traceback
        result["frames"]=[{"module":Path(x.filename).name,"line":x.lineno,"function":x.name}
                           for x in traceback.extract_tb(exc.__traceback__)[-8:]]
    print("PROFILE_RESULT="+json.dumps(result,sort_keys=True,allow_nan=False))


def isolated_env(trial):
    return {"PATH":os.environ.get("PATH","/usr/local/bin:/usr/bin:/bin"),
            "HOME":str(trial),"LANG":"C.UTF-8","LC_ALL":"C.UTF-8","TZ":"UTC",
            "PYTHONDONTWRITEBYTECODE":"1","PYTHONHASHSEED":"0","POROTA_RC6_MARKET_PROVIDER":"IOL_REST"}


def one_child(root,trial,kind,timeout):
    cmd=[sys.executable,"-I","-B",str(Path(__file__).resolve()),"--app-root",str(root),
         "--trial",str(trial),"--child",kind]
    # Capture output outside app; only final safe JSON marker is extracted.
    try:
        import resource
        def bounded():
            resource.setrlimit(resource.RLIMIT_FSIZE,(MAX_CHILD_OUTPUT_BYTES,MAX_CHILD_OUTPUT_BYTES))
        log=trial/(kind+".stdout")
        with open(log,"wb") as handle:
            completed=subprocess.run(cmd,env=isolated_env(trial),cwd=trial,
                                     stdout=handle,stderr=subprocess.STDOUT,timeout=timeout,
                                     check=False,preexec_fn=bounded)
        if log.stat().st_size>MAX_CHILD_OUTPUT_BYTES or completed.returncode:
            return {"state":"NO_VERIFICADO","child_exit":completed.returncode}
        markers=[line.removeprefix("PROFILE_RESULT=") for line in log.read_text(errors="replace").splitlines()
                 if line.startswith("PROFILE_RESULT=")]
        if len(markers)!=1:
            return {"state":"NO_VERIFICADO","reason":"PROFILE_CHILD_RECEIPT_MISSING"}
        return json.loads(markers[0])
    except subprocess.TimeoutExpired:
        return {"state":"NO_VERIFICADO","reason":"PROFILE_CHILD_TIMEOUT"}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--app-root",type=Path,required=True)
    parser.add_argument("--source-sha");parser.add_argument("--source-tree");parser.add_argument("--image-id")
    parser.add_argument("--repetitions",type=int,default=3);parser.add_argument("--timeout",type=int,default=150)
    parser.add_argument("--output",type=Path);parser.add_argument("--trial",type=Path)
    parser.add_argument("--child",choices=("prepare","measure"))
    args=parser.parse_args()
    root=args.app_root.resolve()
    if args.child:
        child(root,args.trial.resolve(),args.child);return
    if (not 1<=args.repetitions<=3 or not 10<=args.timeout<=180 or
        not all(re.fullmatch(r"[0-9a-f]{40}",v or "") for v in (args.source_sha,args.source_tree)) or
        not re.fullmatch(r"sha256:[0-9a-f]{64}",args.image_id or "") or not args.output):
        parser.error("invalid bounded profile identity")
    trials=[]
    for n in range(args.repetitions):
        with tempfile.TemporaryDirectory(prefix="rc6-dashboard-profile-",dir="/tmp") as name:
            trial=Path(name)
            prepared=one_child(root,trial,"prepare",min(45,args.timeout))
            measured=one_child(root,trial,"measure",args.timeout) if prepared.get("state")=="PREPARED_SYNTHETIC_FIXTURE" else None
            trials.append({"trial":n+1,"prepared":prepared,"measurement":measured})
    ok=[r["measurement"] for r in trials if (r["measurement"] or {}).get("state")=="OBSERVED_OFFHOST_SYNTHETIC"]
    report={"schema":SCHEMA,"source_sha":args.source_sha,"source_tree":args.source_tree,"image_id":args.image_id,
            "state":"OBSERVED_OFFHOST_SYNTHETIC" if len(ok)==args.repetitions else "NO_VERIFICADO",
            "trials":trials}
    if ok:
        report["median_memory_kib"]={phase:{key:statistics.median(row["measurements"][phase][key] for row in ok)
               for key in ("pss_kib","uss_kib","rss_kib","pss_anon_kib","swap_pss_kib","native_threads")
               if all(key in row["measurements"][phase] for row in ok)}
               for phase in ok[0]["measurements"]}
    args.output.write_text(json.dumps(report,sort_keys=True,allow_nan=False)+"\n")
    print(json.dumps({"state":report["state"],"observed_trials":len(ok),"required":args.repetitions,
                      "median_memory_kib":report.get("median_memory_kib")},sort_keys=True))


if __name__=="__main__":
    main()
