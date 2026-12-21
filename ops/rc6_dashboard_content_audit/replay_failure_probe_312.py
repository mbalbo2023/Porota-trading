"""One-shot #312 isolated replay diagnosis. No production/provider mutation.

Runs the exact installed replay procedure, imported canonically in a nonroot
process. Observes typed error/exit/resource metadata only (never raw stdout,
stderr, exception text, credentials, paths, or market data).
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import time

PRODUCT = "e18018fe23d989ec0e77cb462ffba039962c47d2"
SOURCE = "130c0466bf11fbbcb1eb281c1dc8a144b5f89646"
TREE = "48cdd90ef2b0688b22ae21eb9580ea2dbd683743"
IMAGE = "sha256:79109454385daa516aa73cf73fa0b0c7700b029ba74574e4cb1082e06401cf08"
ATTEMPT = "50899455802-1"
RUNTIME_RECEIPT_SHA256 = "71d0b91084c4b46aed0294235abccca950605482afae223b9bd3ae73ae6a951a"
COORDINATES = dict(deployment_sha=PRODUCT, source_sha=SOURCE, source_tree=TREE,
                   image_id=IMAGE, attempt=ATTEMPT)
ROOT = Path("/opt/porota-trading")
PINS = {
    "scripts/porota_rootless_host.py": "496233c436bddcd4db70d5b795224d4a243caa955e35420143c08853fec75374",
    "scripts/rc6_iol_installed_replay.py": "de4f7021ff3f56d0dc00c613451c931771aa9f41970347ebd4572581d60cc21c",
    "scripts/porota_rootless_jobs.py": "cbb89b14219d66d48291aa52009c23f6a9108c851cded503273fdb831962214d",
    "scripts/rc6_iol_offhost.py": "2cbf9e1e48890600e1d23a35e3dd1d360709d8ceeed6dcc576ac4aa5bffe2b73",
    "scripts/porota_release.py": "cdef58137275f92f6c1e5c20a771de5035059cbdf431e55be4f3b7aabeafd317",
    "scripts/porota_actions_host.py": "29b821218418fca2cb13c6f91f2767f8adea96793a390946637bfe3e50298902",
}
EXCEPTIONS = frozenset(("Hold", "ValueError", "AssertionError", "TypeError", "KeyError",
    "AttributeError", "OSError", "FileNotFoundError", "PermissionError", "TimeoutExpired",
    "TimeoutError", "JSONDecodeError", "OperationalError", "DatabaseError",
    "IntegrityError", "ImportError", "ModuleNotFoundError", "OverflowError",
    "RecursionError", "RuntimeError", "CalledProcessError"))
PUBLIC_HOLDS = frozenset("""
REPLAY_PROCESS_ISOLATION_UNVERIFIED REPLAY_ISOLATION_UNVERIFIED
REPLAY_WORKSPACE_IDENTITY_UNVERIFIED REPLAY_INSTALLED_RELEASE_MISMATCH
REPLAY_DATABASE_IDENTITY_UNVERIFIED REPLAY_CONTAINER_ID_INVALID
REPLAY_CONTAINER_IDENTITY_UNVERIFIED REPLAY_FIXTURE_RECEIPT_UNVERIFIED
REPLAY_NATIVE_FUND_NOT_EXERCISED REPLAY_WORKSPACE_CHANGED REPLAY_WORKSPACE_NOT_REMOVED
REPLAY_DATABASE_IDENTITY_CHANGED REPLAY_ISOLATION_REQUIRED
DOCKER_COMMAND_FAILED DOCKER_COMMAND_UNAVAILABLE DOCKER_RESPONSE_INVALID
JSON_EVIDENCE_INVALID DEPLOY_IN_PROGRESS SCHEDULER_LOCK_UNSAFE
SCHEDULER_DAEMON_CHANGED SCHEDULER_PAIR_REQUIRED SCHEDULER_RUNTIME_STOPPED
PAPER_DATABASE_SAFETY PAPER_DATABASE_UNREADABLE DATABASE_REPLACED DATABASE_ALIAS DATABASE_REQUIRED
EXACT_CONTAINER_REQUIRED CONTAINER_ID_INVALID CURRENT_RELEASE_UNVERIFIED
PRIVATE_RELEASE_DIRECTORY_UNSAFE PRIVATE_RELEASE_MANIFEST_CHANGED PRIVATE_RELEASE_IDENTITY_MISMATCH
PATH_ALIAS REQUIRED_FILE_UNSAFE REQUIRED_FILE_UNREADABLE REQUIRED_FILE_OVERSIZE
ROOTLESS_DAEMON_REQUIRED ROOTLESS_CGROUP_REQUIRED DEDICATED_DOCKER_STORE_REQUIRED
DAEMON_ID_REQUIRED ROOTLESS_CLASSIC_IMAGE_STORE_REQUIRED ROOTLESS_RUNTIME_DIRECTORY ROOTLESS_SOCKET_REQUIRED
""".split())
DOCKER_OPS = frozenset(("INFO","COMPOSE","IMAGE_LOAD","IMAGE_INSPECT","IMAGE_LS","IMAGE_RM",
    "CONTAINER_CREATE","CONTAINER_START","CONTAINER_INSPECT","CONTAINER_EXEC","CONTAINER_STOP",
    "CONTAINER_RM","CONTAINER_UPDATE","CONTAINER_LS","NETWORK_LS","NETWORK_INSPECT","NETWORK_RM","OTHER"))


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def typed_error(exc, hold_type):
    kind = type(exc).__name__
    result = {"exception": kind if kind in EXCEPTIONS else "OTHER",
              "reason": "UNCLASSIFIED_HOST_FAILURE"}
    if isinstance(exc, hold_type) and str(exc) in PUBLIC_HOLDS:
        result["reason"] = str(exc)
    details = getattr(exc, "public_details", None)
    docker = details.get("docker_failure") if isinstance(details, dict) else None
    if (isinstance(docker, dict) and docker.get("operation") in DOCKER_OPS
            and docker.get("result") in ("EXIT_NONZERO", "TIMEOUT", "UNAVAILABLE")):
        code = docker.get("returncode")
        result["docker_failure"] = {"operation": docker["operation"], "result": docker["result"],
                                    "returncode": code if type(code) is int and -255 <= code <= 255 else None}
    return result


def stage(line):
    # Exact pinned blob, not a guessed function name or arbitrary traceback.
    if line < 47: return "IMPORT"
    if line == 47: return "SCHEDULER_LOCK"
    if line == 48: return "VERIFIED_HOST"
    if line <= 55: return "PIN_DATABASE"
    if line <= 62: return "CREATE_FIXTURE"
    if line <= 73: return "VERIFY_ISOLATION"
    if line == 74: return "RUN_FIXTURE"
    if line == 75: return "DECODE_RECEIPT"
    if line <= 78: return "VALIDATE_RECEIPT"
    if line <= 83: return "VALIDATE_NATIVE_FUND"
    if line <= 94: return "CLEANUP"
    if line == 95: return "VERIFY_DATABASE_AFTER"
    return "FINALIZE"


class ReplayTrace:
    """Trace only the installed function. Never publish locals except typed state."""
    def __init__(self, run_host, hold):
        self.filename = run_host.__code__.co_filename
        self.hold = hold
        self.errors = []
        self.observation = {}
        self.started = time.monotonic()

    def __call__(self, frame, event, arg):
        if frame.f_code.co_filename != self.filename or frame.f_code.co_name not in (
                "run_host", "inspect", "workspace_volume"):
            return None
        name = frame.f_code.co_name
        if name == "run_host":
            line = frame.f_lineno
            self.observation["stage"] = stage(line)
            self.observation["line"] = line
            if event == "line" and line == 74:
                self.observation["isolation_verified"] = True
            if event == "line" and line == 75:
                proc = frame.f_locals.get("proc")
                code, output = getattr(proc,"returncode",None), getattr(proc,"stdout",None)
                if type(code) is int and -255 <= code <= 255:
                    self.observation["fixture_exit_code"] = code
                if isinstance(output,str):
                    self.observation["fixture_stdout_chars"] = len(output)
            if event == "line" and line == 95:
                self.observation["cleanup_guard_passed"] = True
        if name == "inspect" and event == "return" and isinstance(arg, dict):
            state = arg.get("State")
            if isinstance(state, dict):
                for key in ("Running","OOMKilled","ExitCode"):
                    value = state.get(key)
                    if type(value) is bool or (key=="ExitCode" and type(value) is int and -255 <= value <= 255):
                        self.observation["fixture_"+key] = value
        if event == "exception" and len(self.errors) < 8:
            _, exc, _ = arg
            self.errors.append({"function": name, "line": frame.f_lineno,
                "stage": self.observation.get("stage","IMPORT"), **typed_error(exc,self.hold)})
        return self

    def result(self):
        return {**self.observation, "errors": self.errors,
                "elapsed_seconds": round(time.monotonic()-self.started,3)}


def verify_source(source, uid):
    need(source.is_dir() and not any(p.is_symlink() for p in (source,*source.parents)),
         "INSTALLED_SOURCE_UNVERIFIED")
    for directory in (source,*source.parents[:3]):
        meta=directory.stat()
        need(stat.S_ISDIR(meta.st_mode) and meta.st_uid==uid and not meta.st_mode&0o022,
             "INSTALLED_SOURCE_DIRECTORY_CUSTODY")
    for name, expected in PINS.items():
        path=source/name
        need(not any(p.is_symlink() for p in (path,*path.parents)), "INSTALLED_SOURCE_ALIAS")
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC),"rb") as f:
            meta=os.fstat(f.fileno())
            need(stat.S_ISREG(meta.st_mode) and meta.st_uid==uid and meta.st_nlink==1
                 and not meta.st_mode&0o022 and 0<meta.st_size<=2*1024**2,"INSTALLED_SOURCE_CUSTODY")
            raw=f.read(2*1024**2+1)
        need(len(raw)==meta.st_size and hashlib.sha256(raw).hexdigest()==expected,
             "INSTALLED_SOURCE_HASH_MISMATCH")


def verify_pin(state, release, expected):
    need(all(state.get(k)==v for k,v in COORDINATES.items()), "INSTALLED_COORDINATES_MISMATCH")
    need(all(release.get(k)==COORDINATES[k] for k in ("source_sha","source_tree","image_id")),
         "INSTALLED_RELEASE_MISMATCH")
    need(state.get("state")=="VALIDADO_RUNTIME" and state.get("market_provider")=="IOL_REST"
         and state.get("operating_mode")=="PRODUCTION_PAPER" and state.get("execution_mode")=="SIMULATION"
         and type(state.get("real_orders_sent")) is int and state["real_orders_sent"]==0
         and state.get("health",{}).get("orders_guard")=="BLOCKED"
         and state.get("ppi_watch_touched") is False and state.get("boca_touched") is False
         and state.get("shadow_isolated") is True, "INSTALLED_PAPER_SAFETY_MISMATCH")
    for k in ("roles","database","daemon_id","release_manifest_sha256"):
        need(state.get(k)==expected[k], "INSTALLED_RECEIPT_MISMATCH")


def summarize(proof):
    need(isinstance(proof,dict) and proof.get("schema")=="porota.iol.focus.v1"
         and proof.get("status") in ("PASS","FAIL"),"REPLAY_TYPED_SUMMARY_UNVERIFIED")
    need(all(proof.get(k)==COORDINATES[k] for k in ("source_sha","source_tree","image_id","attempt"))
         and proof.get("dataset")=="SYNTHETIC_ISOLATED" and proof.get("network")=="NONE"
         and type(proof.get("operational_mounts")) is int and proof["operational_mounts"]==0
         and type(proof.get("real_orders_sent")) is int and proof["real_orders_sent"]==0
         and proof.get("workspace")=="DISPOSABLE_CONTAINER"
         and proof.get("fixture_storage",{}).get("remaining")==0,"REPLAY_RESULT_ISOLATION_UNVERIFIED")
    out={"status":proof["status"], "count":proof.get("count"), "failed_or_skipped":proof.get("failed_or_skipped"),
         "native_gateway_transport":proof.get("native_gateway_transport") if proof.get("native_gateway_transport") in ("AF_UNIX_PEERCRED","IN_PROCESS") else None,
         "iol_gateway_transport":proof.get("iol_gateway_transport") if proof.get("iol_gateway_transport") in ("AF_UNIX_PEERCRED","IN_PROCESS") else None,
         "dataset":"SYNTHETIC_ISOLATED","network":"NONE","operational_mounts":0,
         "disposable_cleanup_verified":True,"real_orders_sent":0}
    out["domains"]={k:v for k,v in proof.get("domains",{}).items()
                   if isinstance(k,str) and re.fullmatch("[a-z_]{1,50}",k) and v in ("PASS","FAIL")}
    for name in ("native_fund_paper","native_local_etf_paper","native_fi_regular_catalog_paper"):
        row=proof.get(name,{})
        out[name]={k:v for k,v in row.items() if (k=="status" and v in ("PASS","FAIL")) or
                   (k in ("collected","executed","skipped","failed") and type(v) is int and 0<=v<=10000)}
    # Fixture runner already sanitizes failure records; re-project names/types
    # from the exact synthetic image. Do not return arbitrary details/tracebacks.
    out["failed_cases"]=[{k:v for k,v in row.items() if
        (k=="case" and isinstance(v,str) and re.fullmatch(r"[A-Za-z0-9_.\[\]:/,+-]{1,220}",v)) or
        (k=="kind" and v in ("error","skipped","failure","duplicate")) or
        (k=="exception" and isinstance(v,str) and v in EXCEPTIONS)}
        for row in proof.get("failed_cases",[])[:20] if isinstance(row,dict)]
    return out


def remote(expected):
    from scripts import porota_rootless_host as host  # canonical import AFTER pin (see invoke_remote)
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host, source_directory
    from scripts.rc6_iol_installed_replay import run_host

    identity=host.Identity.current()
    initial=None
    output={"schema":"rc6.replay312-diagnostic.v1","status":"NO_VERIFICADO",**COORDINATES,
            "provider_requests":0,"production_mutations_attempted":0,"original_integral_receipt_modified":False,
            "started_at":datetime.now(timezone.utc).isoformat()}
    try:
        with scheduler_lock(identity):
            manager,initial,release=verified_host(ROOT,identity)
            verify_pin(initial,release,expected)
            need(source_directory(identity,initial).resolve()==Path(host.REPO).resolve(),"INSTALLED_SOURCE_MISMATCH")
            need(host.database_snapshot(ROOT/host.DB_RELATIVE)==expected["database"],"DATABASE_BEFORE_MISMATCH")
            for role in ("observer","dashboard","shadow"):
                item=manager.check_role(initial,role)
                need(item["State"].get("Running") is True and item["Image"]==IMAGE,"ROLE_BEFORE_MISMATCH")
            output["before_verified"]=True
            trace=ReplayTrace(run_host,host.Hold)
            try:
                sys.settrace(trace)
                result=run_host(manager,SOURCE,TREE,ATTEMPT)
                output["replay"]=summarize(result)
                output["status"]=output["replay"]["status"]
            except Exception as exc:
                output["error"]=typed_error(exc,host.Hold)
            finally:
                sys.settrace(None)
                output["trace"]=trace.result()
                current,_=host.read_release_state(identity)
                verify_pin(current,release,expected)
                need(current==initial and host.database_snapshot(ROOT/host.DB_RELATIVE)==expected["database"],
                     "DATABASE_OR_RELEASE_AFTER_MISMATCH")
                for role in ("observer","dashboard","shadow"):
                    item=manager.check_role(current,role)
                    need(item["State"].get("Running") is True and item["Image"]==IMAGE,"ROLE_AFTER_MISMATCH")
                output["after_verified"]=True
                output["production_mutations"]=0
    except Exception as exc:
        output["status"]="NO_VERIFICADO"
        # Print neither arbitrary exception text nor traceback.
        if isinstance(exc,host.Hold):
            output["guard_error"]=typed_error(exc,host.Hold)
        else:
            output["guard_error"]={"exception":type(exc).__name__ if type(exc).__name__ in EXCEPTIONS else "OTHER",
                                   "reason":"REPLAY_DIAGNOSTIC_GUARD_UNVERIFIED"}
    output["finished_at"]=datetime.now(timezone.utc).isoformat()
    return output


def invoke_remote(expected):
    uid=os.getuid()
    account=pwd.getpwuid(uid)
    need(uid==os.geteuid()>0 and account.pw_name=="porotaadmin","NONROOT_HOST_REQUIRED")
    source=Path(account.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    verify_source(source,uid)
    sys.path.insert(0,str(source))
    return remote(expected)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--source",type=Path,default=Path("installed-code"))
    args=parser.parse_args()
    # The workflow authenticates the exact downloaded artifact before invoking.
    raw=args.receipt.read_bytes()
    need(len(raw)<=131072,"RUNTIME_RECEIPT_OVERSIZE")
    need(hashlib.sha256(raw).hexdigest()==RUNTIME_RECEIPT_SHA256,"RUNTIME_RECEIPT_DIGEST_MISMATCH")
    receipt=json.loads(raw)
    need(all(receipt.get(k)==v for k,v in COORDINATES.items()) and receipt.get("real_orders_sent")==0
         and receipt.get("synthetic_replay")=={"status":"NO_VERIFICADO","reason":"UNCLASSIFIED_HOST_FAILURE"}
         and receipt.get("deployment_phases",{}).get("physical_installation",{}).get("state")=="DESPLEGADO"
         and receipt.get("deployment_phases",{}).get("initial_health",{}).get("state")=="VALIDADO_RUNTIME"
         and receipt.get("deployment_phases",{}).get("integral_audit",{}).get("checks",{}).get("isolated_replay") is False,
         "EXACT_BASELINE_RECEIPT_REQUIRED")
    sys.path.insert(0,str(args.source.resolve()))
    from scripts.porota_actions_host import connection,ssh_run,validate_runtime_receipt,decode_receipt
    validate_runtime_receipt(receipt,receipt,0)
    expected={k:receipt[k] for k in ("roles","database","daemon_id","release_manifest_sha256")}
    source=Path(__file__).read_text().rsplit("\nif __name__ == ",1)[0]
    source+=("\ntry:\n print(json.dumps(invoke_remote("+repr(expected)+"),sort_keys=True,allow_nan=False))\n"
        "except Exception as exc:\n"
        " print(json.dumps({'schema':'rc6.replay312-diagnostic.v1','status':'NO_VERIFICADO',"
        "'reason':'REMOTE_PRECHECK_UNVERIFIED','exception':type(exc).__name__ if type(exc).__name__ in EXCEPTIONS else 'OTHER'}))\n")
    result={"schema":"rc6.replay312-diagnostic.v1","status":"NO_VERIFICADO",**COORDINATES,
            "reason":"REPLAY_DIAGNOSTIC_TRANSPORT_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            proc=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=960)
        if proc.returncode==0 and len(proc.stdout)<=65536:
            result=decode_receipt(proc.stdout)
    except (ValueError,OSError):
        pass
    args.out.write_text(json.dumps(result,sort_keys=True,allow_nan=False)+"\n")
    print("ISOLATED_REPLAY_DIAGNOSTIC",result.get("status"),"before",result.get("before_verified"),
          "after",result.get("after_verified"),"stage",result.get("trace",{}).get("stage"),
          "reason",result.get("error",{}).get("reason",result.get("reason")))
    # Re-observation never modifies original historical deployment receipt.
    return int(result.get("status")!="PASS" or result.get("after_verified") is not True)


if __name__ == "__main__":
    raise SystemExit(main())
