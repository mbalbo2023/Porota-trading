"""Exact PAPER selector and runtime Python provenance aggregate (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
OBSERVER = 'import os,sys,json,sqlite3\nfrom pathlib import Path\nfrom datetime import datetime,timezone\nfrom importlib.metadata import version\nfrom cg_paper_workspace import database_path,artifact_root\nfrom rc6_paper_selection_contract import root,ledger_source_identity\nfrom rc6_paper_selection_reader import _read,report_authority,read_paper_operational_selection\nfrom rc6_dynamic_universe.common import digest\nfrom co_market_sessions_hf6 import byma_paper_spot_phase\nfrom rc6_trader_dashboard.deferred import read_deferred_status\nassert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])\nassert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"\nat=datetime.now(timezone.utc); path=database_path(); identity=ledger_source_identity(path)\nwith sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15) as db:\n db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n assert db.total_changes==0\nout={"status":"OBSERVED","source_sha":sys.argv[1],"source_tree":sys.argv[2],"phase":sys.argv[4],"real_orders_sent":0,\n "provider_requests":0,"query_only":True,"clock":at.isoformat(),"market_phase":byma_paper_spot_phase(at),\n "python":".".join(map(str,sys.version_info[:3])),"dependencies":{k:version(k) for k in ("numpy","scipy","scikit-learn")},\n "selection_root":root(path).name,"deferred_root":"dynamic-shadow"}\ntry:\n payload=_read(root(path)); report=payload.get("report",{})\n out["selector"]={"publisher":payload.get("publisher"),"release_match":(payload.get("source_sha"),payload.get("source_tree"))==tuple(sys.argv[1:3]),\n "digest_match":payload.get("sha256")==digest(report),"authority_valid":bool(report_authority(report)),\n "dataset_match":report.get("source_identity")==identity,"as_of":report.get("as_of"),"phase":report.get("phase"),"status":report.get("status"),\n "entry_authority":report.get("entry_authority"),"real_orders_sent":report.get("real_orders_sent"),"provider_requests":report.get("provider_requests")}\nexcept (OSError,ValueError,TypeError,KeyError,AttributeError):\n out["selector"]={"status":"NO_VERIFICADO"}\nfrom scripts.rc6_installed_runtime_metrics import controller_metrics,paper_selection_metrics\ncontroller=controller_metrics(sys.argv[1],sys.argv[2])\nowner=controller.get("workers",{}).get("paper_operational_selector",{}) if controller.get("fresh_within_120s") else {}\nout["selector_worker"]={"controller_fresh":controller.get("fresh_within_120s") is True,"pid_alive":owner.get("pid_alive") is True}\nmetrics=paper_selection_metrics(root(path),owner,sys.argv[1],sys.argv[2],now=at,database=path)\nout["selector_worker"]["metrics"]={k:metrics.get(k) for k in ("state","phase","reason","age_s","selection_authority","entry_authority")}\nfor key in ("timing_current","timing_historical"):\n timing=metrics.get(key,{})\n out["selector_worker"][key]={k:timing.get(k) for k in ("state","reason","selector_wall_seconds","selector_cpu_seconds","phase","as_of","source_as_of")}\nverified=read_paper_operational_selection(root(path),as_of=at,expected_source_identity=identity)\nout["operational_reader"]={k:verified.get(k) for k in ("state","reason","last_attempt_at","last_success_at")}\ntry:\n deferred=read_deferred_status(artifact_root(path)/"dynamic-shadow",as_of=at,expected_source_identity=identity)\n # Only aggregate bounded status fields, never instrument identities.\n out["deferred"]={k:deferred.get(k) for k in ("state","reason","producer_status","as_of","phase","captured","processed","backlog","retained_physical_bytes","archive_custody_required")}\nexcept (ValueError,TypeError,OSError,KeyError,AttributeError):\n out["deferred"]={"state":"NO_VERIFICADO"}\nprint(json.dumps(out,allow_nan=False))\n'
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
    matches=(result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and result.get("provider_requests")==0 and result.get("host_mutations")==0 and result.get("python")=="3.12.16" and result.get("dependencies")=={"numpy":"2.5.5","scipy":"1.18.1","scikit-learn":"1.10.0"} and result.get("shadow_network_isolated") is True and result.get("shadow_deferred_flag") is True and result.get("selector",{}).get("publisher")=="PAPER_OPERATIONAL_SELECTOR" and all(result.get("selector",{}).get(k) is True for k in ("release_match","digest_match","authority_valid","dataset_match")) and result.get("selector",{}).get("entry_authority") is False and result.get("selector",{}).get("real_orders_sent")==0 and result.get("selector_worker",{}).get("controller_fresh") is True and result.get("selector_worker",{}).get("pid_alive") is True)
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"owner_runtime_provenance",matches,"real_orders_sent",result.get("real_orders_sent"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())

