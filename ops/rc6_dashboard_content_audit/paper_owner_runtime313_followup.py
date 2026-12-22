"""Exact PAPER selector and runtime Python provenance aggregate (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
OBSERVER = 'try:\n import os,sys,json,sqlite3\n from pathlib import Path\n from datetime import datetime,timezone\n from importlib.metadata import version\n from cg_paper_workspace import database_path,artifact_root\n from rc6_paper_selection_contract import root,ledger_source_identity\n from rc6_paper_selection_reader import _read,report_authority,read_paper_operational_selection\n from rc6_dynamic_universe.common import digest\n from co_market_sessions_hf6 import byma_paper_spot_phase\n from rc6_trader_dashboard.deferred import read_deferred_status\n assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])\n assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"\n at=datetime.now(timezone.utc); path=database_path(); identity=ledger_source_identity(path)\n with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15) as db:\n  db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n  assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n  assert db.total_changes==0\n out={"status":"OBSERVED","source_sha":sys.argv[1],"source_tree":sys.argv[2],"phase":sys.argv[4],"real_orders_sent":0,\n  "provider_requests":0,"query_only":True,"clock":at.isoformat(),"market_phase":byma_paper_spot_phase(at),\n  "python":".".join(map(str,sys.version_info[:3])),"dependencies":{k:version(k) for k in ("numpy","scipy","scikit-learn")},\n  "selection_root":root(path).name,"deferred_root":"dynamic-shadow"}\n try:\n  payload=_read(root(path)); report=payload.get("report",{})\n  out["selector"]={"publisher":payload.get("publisher"),"release_match":(payload.get("source_sha"),payload.get("source_tree"))==tuple(sys.argv[1:3]),\n  "digest_match":payload.get("sha256")==digest(report),"authority_valid":bool(report_authority(report)),\n  "dataset_match":report.get("source_identity")==identity,"as_of":report.get("as_of"),"phase":report.get("phase"),"status":report.get("status"),\n  "entry_authority":report.get("entry_authority"),"real_orders_sent":report.get("real_orders_sent"),"provider_requests":report.get("provider_requests")}\n except FileNotFoundError:\n  out["selector"]={"status":"NOT_PUBLISHED"}\n except (OSError,ValueError,TypeError,KeyError,AttributeError) as exc:\n  out["selector"]={"status":"NO_VERIFICADO","error":type(exc).__name__}\n from scripts.porota_rootless_host import read_controller_health,observe_paper_selector,classify_paper_selector\n controller=read_controller_health(artifact_root(path)/"runtime-health.json",provider="IOL_REST",shadow_isolated=True) or {}\n owner=controller.get("children",{}).get("paper_operational_selector",{})\n try:\n  age=(datetime.now(timezone.utc)-datetime.fromisoformat(controller.get("recorded_at"))).total_seconds()\n except (TypeError,ValueError): age=None\n out["selector_worker"]={"controller_fresh":type(age) in (int,float) and 0<=age<=120,"pid_alive":owner.get("alive") is True,"roles_match":controller.get("roles_match") is True}\n receipt=observe_paper_selector(path,controller)\n session={"OPEN":"MARKET_OPEN","PREOPEN":"PREOPEN","CLOSED":"MARKET_CLOSED"}.get(out["market_phase"])\n gate=classify_paper_selector(receipt,controller=controller,session_state=session,source_sha=sys.argv[1],source_tree=sys.argv[2],now=datetime.now(timezone.utc),started=datetime.fromisoformat(sys.argv[3]))\n out["selector_worker"]["canonical_gate"]=gate.get("status")\n out["selector_worker"]["canonical_receipt"]={k:receipt[k] for k in ("state","phase","source_sha","source_tree","observed_at","worker_started_at","current_worker_bound","source_observation_required","at","age_s","after_worker_start","dataset_identity_verified","real_orders_sent","selection_authority","entry_authority") if k in receipt}\n verified=read_paper_operational_selection(root(path),as_of=at,expected_source_identity=identity)\n out["operational_reader"]={k:verified.get(k) for k in ("state","reason","last_attempt_at","last_success_at")}\n try:\n  deferred=read_deferred_status(artifact_root(path)/"dynamic-shadow",as_of=at,expected_source_identity=identity)\n  # Only aggregate bounded status fields, never instrument identities.\n  out["deferred"]={k:deferred.get(k) for k in ("state","reason","producer_status","as_of","phase","captured","processed","backlog","retained_physical_bytes","archive_custody_required")}\n except (ValueError,TypeError,OSError,KeyError,AttributeError):\n  out["deferred"]={"state":"NO_VERIFICADO"}\n print(json.dumps(out,allow_nan=False))\nexcept Exception as e:\n import json\n print(json.dumps({"status":"NO_VERIFICADO","error":type(e).__name__}))\n'
def host():
    """This function runs streamed under rootless host identity; no host write."""
    import os, pwd, sys
    from datetime import datetime,timezone
    from zoneinfo import ZoneInfo
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    u=pwd.getpwuid(os.getuid())
    if u.pw_name!="porotaadmin" or os.getuid()!=os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot,read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    user=Identity.current()
    with scheduler_lock(user):
        state,_=read_release_state(user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"],state["attempt"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED",ATTEMPT)
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=30)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    if output.get("status")=="NO_VERIFICADO":
        return {"status":"NO_VERIFICADO","stage":"OBSERVER_READ","error":output.get("error")}
    assert output["status"]=="OBSERVED" and output["provider_requests"]==0
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    shadow=manager.check_role(state,"shadow")
    output["shadow_network_isolated"]=shadow["HostConfig"]["NetworkMode"]=="none"
    output["shadow_deferred_flag"]= "POROTA_SHADOW_DEFERRED_LEARNING=true" in shadow["Config"]["Env"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,attempt=ATTEMPT,host_mutations=0,provider_requests=0,read_only=True)
    return output

def ownership_verdict(result):
    # Exact safety and real worker binding are mandatory in every phase.
    safe=(result.get("status")=="OBSERVED" and type(result.get("real_orders_sent")) is int and result["real_orders_sent"]==0
          and type(result.get("provider_requests")) is int and result["provider_requests"]==0
          and type(result.get("host_mutations")) is int and result["host_mutations"]==0
          and result.get("query_only") is True and result.get("read_only") is True
          and result.get("python")=="3.12.16" and result.get("dependencies")=={"numpy":"2.5.5","scipy":"1.18.1","scikit-learn":"1.10.0"}
          and result.get("shadow_network_isolated") is True and result.get("shadow_deferred_flag") is True)
    worker=result.get("selector_worker",{}); receipt=worker.get("canonical_receipt",{}); phase=result.get("market_phase")
    worker_ok=(worker.get("controller_fresh") is True and worker.get("pid_alive") is True and worker.get("roles_match") is True
               and worker.get("canonical_gate")=="READY" and receipt.get("current_worker_bound") is True
               and receipt.get("phase")==phase and receipt.get("source_sha")==result.get("source_sha")
               and receipt.get("source_tree")==result.get("source_tree"))
    if not safe or not worker_ok: return "NO_VERIFICADO"
    selector=result.get("selector",{}); reader=result.get("operational_reader",{})
    valid_pub=(selector.get("publisher")=="PAPER_OPERATIONAL_SELECTOR" and all(selector.get(k) is True for k in ("release_match","digest_match","authority_valid","dataset_match"))
               and selector.get("entry_authority") is False and type(selector.get("real_orders_sent")) is int and selector["real_orders_sent"]==0
               and type(selector.get("provider_requests")) is int and selector["provider_requests"]==0)
    if phase=="OPEN":
        # An OPEN selector must have a current validated observation, never merely a live process.
        return "VERIFIED_CURRENT_OPEN" if (valid_pub and receipt.get("state")=="PAPER_OPERATIONAL_SELECTION"
             and receipt.get("after_worker_start") is True and receipt.get("dataset_identity_verified") is True
             and receipt.get("source_observation_required") is True and receipt.get("entry_authority") is False
             and receipt.get("selection_authority")=="OBSERVATION_PRIORITY_ONLY" and type(receipt.get("age_s")) in (int,float)
             and 0<=receipt["age_s"]<=120 and receipt.get("real_orders_sent")==0 and reader.get("state")=="PAPER_OPERATIONAL_SELECTION") else "NO_VERIFICADO"
    if phase not in ("CLOSED","PREOPEN"): return "NO_VERIFICADO"
    # Closed/preopen has no current publication requirement. If an exact-release publication exists, require its structural safety;
    # do not infer current market performance from a stale or absent historical payload.
    pub_ok=(selector.get("status")=="NOT_PUBLISHED" or selector.get("release_match") is False or valid_pub)
    if (pub_ok and selector.get("entry_authority") is not True and receipt.get("state")=="PAPER_SELECTION_NOT_DUE"
        and receipt.get("source_observation_required") is False and "at" in receipt and receipt["at"] is None
        and "age_s" in receipt and receipt["age_s"] is None and reader.get("state")!="PAPER_OPERATIONAL_SELECTION"):
        return "VERIFIED_NOT_DUE"
    return "NO_VERIFICADO"

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("postdeploy",),required=True)
    for field in ("deployment-sha","source-sha","source-tree","image-id","attempt"):
        parser.add_argument("--"+field,required=True)
    args=parser.parse_args()
    source_root=Path("installed-code").resolve()
    sys.path.insert(0,str(source_root))
    from scripts.porota_actions_host import connection,ssh_run
    receipt=json.loads(args.receipt.read_bytes())
    expected={k:getattr(args,k) for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")}
    assert all(re.fullmatch("[a-f0-9]{40}",expected[k]) for k in ("deployment_sha","source_sha","source_tree"))
    assert re.fullmatch("sha256:[a-f0-9]{64}",expected["image_id"]) and re.fullmatch("[0-9]+-[0-9]+",expected["attempt"])
    physical=receipt["deployment_phases"]["physical_installation"]
    installed=datetime.fromisoformat(physical["containers_started_at"]).astimezone(timezone.utc).isoformat()
    assert physical["state"]=="DESPLEGADO" and receipt["health"]["orders_guard"]=="BLOCKED"
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    text=Path(__file__).read_text().rsplit("\ndef main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id"),("ATTEMPT","attempt")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    verdict=ownership_verdict(result)
    result["ownership_verdict"]=verdict
    matches=verdict in ("VERIFIED_CURRENT_OPEN","VERIFIED_NOT_DUE")
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"owner_runtime_provenance",matches,"real_orders_sent",result.get("real_orders_sent"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())

