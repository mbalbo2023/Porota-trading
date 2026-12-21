"""Postdeploy exact historical fill/position reconciliation + installed cap check (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = r'''
from collections import Counter,defaultdict
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal
import hashlib,json,os,re,sqlite3,stat,sys,time as clock
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from cg_paper_workspace import database_path
if not __debug__:raise RuntimeError("ASSERTIONS_DISABLED")
def tag(v):
    if v is None:return None
    return v if isinstance(v,str) and re.fullmatch(r'[A-Z0-9_./+$()&%-]{1,96}',v) else "UNCLASSIFIED"
def iso(v):
    if not v:return None
    t=datetime.fromisoformat(v)
    assert t.tzinfo is not None
    return t.astimezone(timezone.utc).isoformat()
def num(v):
    if v is None:return None
    n=Decimal(str(v))
    assert n.is_finite() and len(str(n))<=64 and abs(n.adjusted())<=32
    return str(n)
def ident(v):return hashlib.sha256(str(v).encode()).hexdigest()[:24]
def canonical(v):return json.dumps(v,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(rows):return hashlib.sha256(canonical(sorted(rows,key=canonical)).encode()).hexdigest()
def limited(rows,limit):
    result=list(rows)
    assert len(result)<=limit
    return result
def sha(v):return v if isinstance(v,str) and re.fullmatch("[a-f0-9]{40}",v) else None
def project(column,paths):
    return ",".join("CASE WHEN length("+column+")<=65536 AND json_valid("+column+") THEN json_extract("+column+",'"+p+"') END" for p in paths)
assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(*sys.argv[1:3],"IOL_REST")
os.nice(8)
tz=ZoneInfo("America/Argentina/Buenos_Aires")
mode=sys.argv[4];assert mode in ("postdeploy","baseline_diagnostic")
installed=datetime.fromisoformat(sys.argv[3]);now=datetime.now(timezone.utc)
assert installed.tzinfo is not None and now>=installed
out={"scope":"CAPACITY_GATEWAY_20261221_ART_READ_ONLY","phase":mode,"source_sha":sys.argv[1],"source_tree":sys.argv[2],
     "new_install_at_utc":iso(sys.argv[3]),"cut_at_utc":now.isoformat(),"days":[],"query_only":True,"real_orders_sent":0}
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON");assert db.execute("PRAGMA query_only").fetchone()[0]==1
    db.execute("BEGIN")
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    end=clock.monotonic()+75;deadline=end
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    def part(target,name,fn,seconds):
        global deadline
        deadline=min(end,clock.monotonic()+seconds)
        try:
            assert clock.monotonic()<deadline
            target[name]=fn()
        except Exception as ex:target[name]={"status":"NO_VERIFICADO","error":type(ex).__name__,"sqlite_error":getattr(ex,"sqlite_errorname",None)}
    out["days"]=[{"session_date_art":now.astimezone(tz).date().isoformat()}]
    def scan_capacity():
        from rc6_dynamic_universe.iol_capacity import read_cycles,safe_iol_capacity
        def numeric(o,keys):
            return {k:o[k] for k in keys if isinstance(o,dict) and k in o and type(o[k]) in (bool,int,float)}
        def counts(o):
            if not isinstance(o,dict):return {}
            return {tag(str(k)):v for k,v in o.items() if type(v) is int and v>=0}
        def gate(o):
            return {"status":tag(o.get("status")),"reason_codes":[tag(v) for v in o.get("reason_codes",[]) if isinstance(v,str)],"safe_limit":o.get("safe_limit"),"shared_global_slots":o.get("shared_global_slots"),
                    "observation_counts":numeric(o.get("observation",{}),("completed_cycles","distinct_pairs","observed_distinct_pairs","last_cycle_pairs","served_pairs","wire_attempts","rate_limited_attempts"))}
        outrows=[]
        for row in db.execute("SELECT started_at,finished_at,CASE WHEN length(detail)<=1048576 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 8"):
            s,t,raw=row
            obj=json.loads(raw[raw.index("{"):]);scan=obj.get("paper_family_scan",{});cycle=obj.get("iol_capacity_cycle",{});plan=obj.get("active_plan",{});a=plan.get("iol_adaptive_batch",{});rot=plan.get("iol_read_rotation",{})
            pairfam=Counter()
            for p in cycle.get("pairs",[]):
                if isinstance(p,dict):
                    identity=p.get("identity",[]);fam=identity[1] if isinstance(identity,list) and len(identity)>1 else p.get("family")
                elif isinstance(p,(list,tuple)) and len(p)>1:fam=p[1]
                else:fam=None
                pairfam[tag(fam)]+=1
            outrows.append({"start":iso(s),"finish":iso(t),"selected":counts(scan.get("selected")),"reads":counts(scan.get("reads_started")),"fresh":counts(scan.get("fresh_pairs")),"hold":tag(scan.get("hold_reason")),
                "pair_n":len(cycle.get("pairs",[])),"pair_families":[{"family":k,"n":v} for k,v in pairfam.items()],"complete":cycle.get("complete"),"funded_dispatch":bool(cycle.get("funded_dispatch")),
                "budget":numeric(cycle.get("budget",{}),("scanner_batch_limit","planned_exit_calls","uncached_exit_calls","calls_per_minute","planned_collector_calls")),
                "adaptive":numeric(a,("window_slots","funded_per_batch","protected_positions","fresh_candidates","requested_reads","requested_discovery","rolling_slots","dispatch_limit","service_ms_per_key","position_ms_per_key","setup_ms","local_tail_ms")),
                "demand_by_family":counts(a.get("demand_by_family")),"dynamic_selection":numeric(plan.get("iol_dynamic_selection",{}),("selected","limit","equity_slots","scalping_slots","discovery_slots")),
                "rotation":numeric(rot,("equity_due","equity_gap")),"feasible":plan.get("feasible") if type(plan.get("feasible")) is bool else None,"warm_slots":plan.get("warm_slots") if type(plan.get("warm_slots")) is int else None,
                "plan_counts":{k:len(plan[k]) for k in ("cold","pinned","warm","opening_identities") if isinstance(plan.get(k),(list,dict))},"equity_fair_turn":bool(plan.get("iol_equity_fair_turn"))})
        capacity=gate(safe_iol_capacity(read_cycles(db,through=now),as_of=now))
        return {"status":"OBSERVED","rows":outrows,"capacity":capacity}
    part(out,"capacity_probe",scan_capacity,6)
    def scanner_causes():
        low=datetime.combine(now.astimezone(tz).date(),time(),tz)
        match=Counter();usd=Counter();ced=Counter();families=Counter();total=0;rows=0
        # Select bounded latest cycle rows; stop after the preceding ART day.
        for s,raw in db.execute("SELECT started_at,CASE WHEN length(detail)<=1048576 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1501"):
            at=datetime.fromisoformat(s)
            if at<low:break
            rows+=1
            assert rows<=1500 and raw is not None and clock.monotonic()<deadline
            d=json.loads(raw[raw.index("{"):]).get("paper_family_scan",{})
            if (d.get("source_sha"),d.get("source_tree"))!=(sys.argv[1],sys.argv[2]):continue
            for item in d.get("outcomes",[]):
                req=item.get("request",[]);family=tag(req[1]) if isinstance(req,list) and len(req)>1 else None
                evidence=item.get("source_evidence") or {};why=tag(item.get("first_veto") or item.get("reason"))
                families[(family,why)]+=1;total+=1
                if item.get("reason")=="IOL_TRADE_QUOTE_MISMATCH":
                    keys=("before_match_price","before_match_shares","before_match_clock","after_match_price","after_match_shares","after_match_clock","match_history")
                    match[(family,*[tag(evidence.get(k)) for k in keys])]+=1
                if why=="IOL_ASSET_DOLLAR_VENUE_UNVERIFIED":
                    usd[(family,tag(str(evidence.get("venue_field","")).upper()),tag(evidence.get("venue_reason")))]+=1
                if family=="CEDEARS":
                    ced[("BEFORE_US_OPEN" if at.astimezone(tz).hour*60+at.astimezone(tz).minute<690 else "POST_US_OPEN",why)]+=1
        def values(c):return [{"key":list(k),"n":v} for k,v in c.most_common()]
        return {"status":"OBSERVED","cycles":rows,"outcomes":total,"match":values(match),"usd":values(usd),"cedear":values(ced),"families":values(families)}
    part(out,"scanner_causes",scanner_causes,8)
    def paper_selection_capacity():
        from rc6_paper_selection_contract import root
        from rc6_paper_selection_reader import read_paper_operational_selection,paper_selection_source_identity
        sel=read_paper_operational_selection(root(database_path()),as_of=now,expected_source_identity=paper_selection_source_identity(database_path(),db))
        return {"status":tag(sel.get("state")),"reason":tag(sel.get("reason")),"last_success":iso(sel.get("last_success_at")),
               "engines":[{"engine":tag(k.upper()),"selected":len(v.get("selected",[])),"hot":v.get("hot_count"),"warm":v.get("warm_count"),"discovery":v.get("discovery_count"),
                    "capacity":{"status":tag(v.get("capacity",{}).get("status")),"reason_codes":[tag(x) for x in v.get("capacity",{}).get("reason_codes",[])],"safe_limit":v.get("capacity",{}).get("safe_limit"),"shared_global_slots":v.get("capacity",{}).get("shared_global_slots")}}
                            for k,v in sel.get("report",{}).get("engines",{}).items()]}
    part(out,"paper_selection_capacity",paper_selection_capacity,4)
    deadline=clock.monotonic()+1
    assert db.total_changes==0 and db.in_transaction and tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    print(json.dumps(out,allow_nan=False,separators=(",",":")))
'''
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


