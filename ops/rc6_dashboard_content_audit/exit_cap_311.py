"""Postdeploy exact historical fill/position reconciliation + installed cap check (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = 'import os,sqlite3,json,sys,re,time,statistics\nfrom datetime import datetime,timezone,timedelta\nfrom collections import Counter,defaultdict\nfrom zoneinfo import ZoneInfo\nfrom cg_paper_workspace import database_path\nfrom rc6_paper_admission_gate import paper_admission_check\nfrom rc6_dynamic_universe.iol_capacity import read_cycles,safe_iol_capacity\nfrom rc6_iol_market_gateway import _fi_stale_digest,FI_STALE_CLOCKS,FI_STALE_STATE\nassert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"\nassert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])\nos.nice(8)\nnow=datetime.now(timezone.utc)\nout={"source_sha":sys.argv[1],"source_tree":sys.argv[2],"phase":sys.argv[4],"query_only":True,"real_orders_sent":0,"cut_at_utc":now.isoformat(),"days":[{"session_date_art":now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()}]}\ndef tag(x):\n return x if isinstance(x,str) and re.fullmatch(r"[A-Z0-9_]{1,100}",x) else None\ndef t(x):\n if x is None:return None\n v=datetime.fromisoformat(x);assert v.utcoffset() is not None\n return v.astimezone(timezone.utc).isoformat()\ndef bounded(cursor,n):\n rows=list(cursor);assert len(rows)<=n\n return rows\nwith sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:\n db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n deadline=time.monotonic()+12\n db.set_progress_handler(lambda:int(time.monotonic()>deadline),3000)\n a=paper_admission_check(now=now)\n out["admission"]={"allowed":a.allowed,"reason":a.reason,"t10_state":a.t10_state}\n rows=bounded(db.execute("""SELECT p.paper_id,p.symbol,p.asset_class,p.market,p.currency,p.settlement,p.opened_at,\n CASE WHEN json_valid(p.features_json) AND length(p.features_json)<=65536 THEN json_extract(p.features_json,\'$.fixed_income_exit_plan.exit_at\') END,\n i.state,i.blocked_reason,i.supervised_at,i.attempts,a.evaluated_at\n FROM paper_positions p LEFT JOIN paper_exit_intents i ON i.paper_id=p.paper_id LEFT JOIN paper_exit_assessments a ON a.paper_id=p.paper_id AND a.phase=\'LATEST\' WHERE p.source=\'PRODUCTION_PAPER\' AND p.status=\'OPEN\' LIMIT 101"""),100)\n active=[]\n for pid,sym,fam,mkt,cur,sett,opened,plan,st,reason,supervised,attempts,assessment in rows:\n  h=db.execute("""SELECT h.state,h.reason,a.decision_key IS NOT NULL,h.witness_json IS NOT NULL FROM paper_fi_sale_witness_handoff h LEFT JOIN paper_causal_decision_receipts a ON a.decision_key=h.decision_key WHERE h.paper_id=?""",(pid,)).fetchone()\n  active.append(dict(symbol=tag(sym),family=tag(fam),currency=tag(cur),settlement=tag(sett),opened_at=t(opened),planned_deadline=t(plan),deadline_elapsed=bool(plan and datetime.fromisoformat(plan)<=now),intent_state=tag(st),reason=tag(reason),supervised_at=t(supervised),attempts=attempts,assessment=t(assessment),handoff=None if h is None else [tag(h[0]),tag(h[1]),bool(h[2]),bool(h[3])]))\n out["active_spot"]=active\n for table in ("paper_exit_reader_state","paper_supervisor_state"):\n  r=db.execute(f"SELECT heartbeat_at,state,detail FROM {table} WHERE id=1").fetchone()\n  if not r:continue\n  v={"heartbeat":t(r[0]),"state":tag(r[1])}\n  if table=="paper_exit_reader_state":\n   m=re.search(r"(\\d+) errores de lectura de abiertas; round_seconds=(\\d+(?:\\.\\d+)?); critical_cadence_seconds=(\\d+(?:\\.\\d+)?); provider=IOL_REST; open_positions=(\\d+); verified_books=(\\d+); budget_round=([A-Z_]+)",r[2])\n   if m:v.update(failures=int(m[1]),round_s=float(m[2]),cadence_s=float(m[3]),open_positions=int(m[4]),verified_books=int(m[5]),budget_round=m[6])\n  out[table]=v\n # Read only indexed paper_id for current open exposures; no scan of unrelated events.\n causes=Counter();proofs=defaultdict(list);bad=0\n for pid,sym,fam,mkt,cur,sett,*_ in rows:\n  for (event,) in bounded(db.execute("SELECT e.detail FROM paper_events e WHERE e.paper_id=? AND e.event_type=\'EXIT_BOOK_ERROR\' AND julianday(e.event_at)>=julianday(?) ORDER BY e.id DESC LIMIT 1001",(pid,(now-timedelta(minutes=15)).isoformat())),1000):\n   parts=dict(x.split("=",1) for x in event.split(";")[1:] if "=" in x)\n   stage,reason=tag(parts.get("stage")),tag(parts.get("iol_reason"))\n   causes[(tag(fam),stage,reason,tag(parts.get("sqlite")))]+=1\n   if reason!=FI_STALE_STATE:continue\n   ev={k:parts.get("fi_"+k) for k in FI_STALE_CLOCKS};ev["raw_depth_sha256"]=parts.get("fi_depth_sha256")\n   p=_fi_stale_digest(parts.get("fi_generation"),"exit_reader","depth",(sym,fam,mkt,cur,sett),reason,ev)\n   if p and p==parts.get("fi_rejection_sha256"):\n    age=(datetime.fromisoformat(ev["received_at"])-datetime.fromisoformat(ev["provider_at"])).total_seconds()\n    age_at_request=(datetime.fromisoformat(ev["request_at"])-datetime.fromisoformat(ev["provider_at"])).total_seconds()\n    proofs[fam].append((age,age_at_request))\n   else:bad+=1\n out["exit_errors"]=[{"family":k[0],"stage":k[1],"reason":k[2],"sqlite":k[3],"count":v} for k,v in sorted(causes.items(),key=lambda t:str(t[0]))]\n out["stale_witness"]={"verified":sum(map(len,proofs.values())),"missing_or_unverified":bad,"by_family":{tag(k):{"n":len(v),"age_s_min":min(x[0] for x in v),"age_s_median":statistics.median(x[0] for x in v),"age_s_max":max(x[0] for x in v),"age_at_request_s_min":min(x[1] for x in v),"age_at_request_s_max":max(x[1] for x in v)} for k,v in proofs.items()}}\n cap=safe_iol_capacity(read_cycles(db,through=now),as_of=now);obs=cap.get("observation",{})\n out["capacity"]={"status":cap["status"],"safe_limit":cap["safe_limit"],"reason_codes":cap["reason_codes"],"observation":{k:v for k,v in obs.items() if k in ("completed_cycles","funded_batch_limit","sustained_pair_count","distinct_pairs_per_cycle","fresh_measured_identities","minimum_useful_batch","safety_fraction","safety_reserved","reserve_basis","serviced_cycles")}}\n assert db.total_changes==0 and db.in_transaction\n print(json.dumps(out,allow_nan=False))\n'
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
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED")
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=88)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True,roles=roles)
    return output

def compare_baseline(result,expected=BASELINE,phase="postdeploy"):
    if result.get("status")!="OBSERVED" or result.get("real_orders_sent")!=0:return False
    days=result.get("days",[])
    if len(days)!=3 or set(d.get("session_date_art") for d in days)!=set(expected):return False
    checks=[]
    for d in days:
        key=d["session_date_art"];data=d["ledger"]
        same=data.get("status")=="OBSERVED" and data.get("census")==expected[key]
        d["baseline_match"]=same
        checks.append(same and all(d.get(k,{}).get("status")=="OBSERVED" for k in ("causal_buy_gate","family_scanner_rca","independent_family_rca")))
    result["baseline"]={"run_id":BASELINE_RUN,"artifact_id":BASELINE_ARTIFACT,"zip_sha256":BASELINE_ZIP_SHA256,
         "expected":expected,"all_ledger_days_match":all(d["baseline_match"] for d in days),"scope":"UNCHANGED_HISTORICAL_LEDGER_NOT_NEW_HISTORICAL_TRADES"}
    expected_cap_status="OBSERVED" if phase=="postdeploy" else "NOT_REQUESTED_BASELINE_DIAGNOSTIC"
    return all(checks) and result.get("phase")==phase and result.get("installed_cap_guard",{}).get("status")==expected_cap_status and result.get("fci_current_accounting",{}).get("status")=="OBSERVED"

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("baseline_diagnostic","postdeploy"),required=True)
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
    text=Path(__file__).read_text().split("def main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id")):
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
    matches=result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and len(result.get("days",[]))==1
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"LIVE_WHEEL_RECEIPT",matches,"real_orders_sent",result.get("real_orders_sent"))
    for d in result.get("days",[]):print("DAY",d["session_date_art"],"baseline_match",d.get("baseline_match"),"causal",d.get("causal_buy_gate",{}).get("status"))
    latest=result.get("caucion_latest_per_tenor",{}).get("status")
    print("CAUCION_LATEST_CACHE",latest)
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
