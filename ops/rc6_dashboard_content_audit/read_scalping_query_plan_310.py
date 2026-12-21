"""Scalping query-plan only #310 read-only witness after blocked integral audit."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = r'''import os,sys,time,sqlite3,json,re,stat,ssl
from datetime import datetime,timezone
from pathlib import Path
from cg_paper_workspace import database_path,artifact_root,identity_from_connection,checked_path
from rc6_counterfactual_close import DB_NAME
from rc6_scalping_retrospective import ALGORITHM
assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(*sys.argv[1:3],"IOL_REST")
mode=sys.argv[4];assert mode=="postdeploy"
source=database_path();m=source.stat();assert stat.S_ISREG(m.st_mode) and m.st_nlink==1
result={"scope":"QUERY_PLAN_ONLY_NO_COHORT_COUNT_EXECUTED","phase":mode,"source_sha":sys.argv[1],"source_tree":sys.argv[2],
        "real_orders_sent":0,"query_only":True,"status":"OBSERVED","plan_status":"NO_VERIFICADO",
        "sqlite_version":sqlite3.sqlite_version,"python_version":list(sys.version_info[:3]),"openssl_version":ssl.OPENSSL_VERSION,"source_bytes":m.st_size,"tables":{},"plans":{},"checkpoint":{"status":"NO_VERIFICADO"}}
expiry=time.monotonic()+2.0
def connect(path):
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.1)
    db.execute("PRAGMA query_only=ON");assert db.execute("PRAGMA query_only").fetchone()==(1,)
    db.set_progress_handler(lambda:int(time.monotonic()>=expiry),500)
    db.execute("BEGIN");return db
def error(e):
    name=getattr(e,"sqlite_errorname",None)
    return {"status":"NO_VERIFICADO","error":type(e).__name__,"sqlite_error":name if isinstance(name,str) and re.fullmatch(r"SQLITE_[A-Z0-9_]+",name) else None}
def ident(s):
    assert isinstance(s,str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}",s)
    return '"'+s+'"'
def plan(db,sql,args=()):
    rows=db.execute("EXPLAIN QUERY PLAN "+sql,args).fetchall()
    assert len(rows)<=32
    return [{"id":r[0],"parent":r[1],"detail":str(r[3])[:240]} for r in rows]
def exists(db,name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None
def schema(db,t):
    if not exists(db,t):return {"exists":False}
    cols=db.execute("PRAGMA table_info("+ident(t)+")").fetchall()
    ir=db.execute("PRAGMA index_list("+ident(t)+")").fetchall()
    assert len(cols)<=128 and len(ir)<=32
    return {"exists":True,"columns":[{"name":r[1],"type":r[2],"pk":r[5],"notnull":bool(r[3])} for r in cols],
        "indexes":[{"name":i[1],"unique":bool(i[2]),"origin":i[3],"partial":bool(i[4]),
                    "columns":[r[2] for r in db.execute("PRAGMA index_info("+ident(i[1])+")")]} for i in ir]}
with connect(source) as db:
    assert db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchall()==[("PRODUCTION_PAPER",0)]
    ds=identity_from_connection(db)["dataset_id"]
    result["cut_utc"]=datetime.now(timezone.utc).isoformat()
    tables=("scalping_candidates","intraday_scalping_iol_cycles")
    for t in tables:result["tables"][t]=schema(db,t)
    result["pages"]={name:db.execute("PRAGMA "+name).fetchone()[0] for name in ("page_count","page_size","freelist_count","journal_mode")}
    if exists(db,"sqlite_stat1"):
        rows=db.execute("SELECT tbl,idx,stat FROM sqlite_stat1 WHERE tbl IN (?,?) LIMIT 33",tables).fetchall()
        assert len(rows)<=32
        result["sqlite_stat1"]=[{"table":a,"index":b,"stat":str(c)[:256] if re.fullmatch(r"[0-9 ]+(?:[a-z][a-z0-9_ = ]*)?",str(c)) else "UNCLASSIFIED"} for a,b,c in rows]
    else:result["sqlite_stat1"]=None
    # Only the most recent matching checkpoint row; prove index use before execution.
    cp=checked_path(artifact_root(source)/"reports"/DB_NAME)
    upper=1;origin="PLAN_ONLY_PLACEHOLDER"
    try:
        if cp.is_file() and not cp.is_symlink():
            cm=cp.stat();assert stat.S_ISREG(cm.st_mode) and cm.st_nlink==1 and (cm.st_dev,cm.st_ino)!=(m.st_dev,m.st_ino)
            result["checkpoint"]["file_bytes"]=cm.st_size
            with connect(cp) as chk:
                q="SELECT id,stage,candidate_upper,candidate_expected,candidate_scanned,candidate_cursor,cycle_upper,cycle_expected,cycle_scanned,cycle_cursor,processing_sha256,cutoff FROM scalping_audit_runs WHERE dataset=? AND source_dev=? AND source_inode=? AND algorithm=? ORDER BY id DESC LIMIT 3"
                args=(ds,m.st_dev,m.st_ino,ALGORITHM)
                eqp=plan(chk,q,args)
                if any("SEARCH scalping_audit_runs USING INDEX scalping_audit_current" in r["detail"] for r in eqp):
                    rows=chk.execute(q,args).fetchall()
                    if rows:
                        fields=("run","stage","candidate_upper","candidate_expected","candidate_scanned","candidate_cursor","cycle_upper","cycle_expected","cycle_scanned","cycle_cursor","processing_sha256","cutoff")
                        cleaned=[]
                        assert len(rows)<=3
                        for row in rows:
                            assert all(type(x) is int and x>=0 for i,x in enumerate(row[:10]) if i!=1) and row[1] in ("CYCLES","CANDIDATES","DONE","MISSING")
                            assert row[10] is None or isinstance(row[10],str) and re.fullmatch("[0-9a-f]{64}",row[10])
                            at=datetime.fromisoformat(row[11]);assert at.tzinfo is not None
                            cleaned.append(dict(zip(fields,(*row[:11],at.astimezone(timezone.utc).isoformat()))))
                        result["checkpoint"].update(status="OBSERVED",latest=cleaned,index_plan=eqp)
                        upper=rows[0][2];origin="PINNED_SOURCE_CHECKPOINT"
                    else:result["checkpoint"].update(status="MISSING_CURRENT_COHORT",index_plan=eqp)
                else:result["checkpoint"].update(status="SKIPPED_NOT_INDEXED",index_plan=eqp)
                assert chk.total_changes==0 and chk.execute("PRAGMA query_only").fetchone()==(1,)
        else:result["checkpoint"]["status"]="MISSING"
    except (sqlite3.Error,ValueError,AssertionError,OSError) as e:
        result["checkpoint"].update(error(e))
    result["parameter_origin"]=origin
    if all(result["tables"][t]["exists"] for t in tables):
        statements={
          "candidate_prefix_original":("SELECT COUNT(*) FROM scalping_candidates WHERE id<=?",(upper,)),
          "candidate_tail":("SELECT COUNT(*) FROM scalping_candidates WHERE id>?",(upper,)),
          "candidate_total_minus_tail":("SELECT (SELECT COUNT(*) FROM scalping_candidates)-(SELECT COUNT(*) FROM scalping_candidates WHERE id>?)",(upper,)),
          "candidate_roster_original":("SELECT COALESCE(MAX(id),0),COUNT(*) FROM scalping_candidates",()),
          "candidate_roster_max":("SELECT COALESCE(MAX(id),0) FROM scalping_candidates",()),
          "candidate_roster_count":("SELECT COUNT(*) FROM scalping_candidates",()),
          "candidate_roster_split":("SELECT COALESCE((SELECT MAX(id) FROM scalping_candidates),0),(SELECT COUNT(*) FROM scalping_candidates)",()),
          "cycle_roster_original":("SELECT COALESCE(MAX(rowid),0),COUNT(*) FROM intraday_scalping_iol_cycles",()),
          "cycle_roster_max":("SELECT COALESCE(MAX(rowid),0) FROM intraday_scalping_iol_cycles",()),
          "cycle_roster_count":("SELECT COUNT(*) FROM intraday_scalping_iol_cycles",()),
          "cycle_roster_split":("SELECT COALESCE((SELECT MAX(rowid) FROM intraday_scalping_iol_cycles),0),(SELECT COUNT(*) FROM intraday_scalping_iol_cycles)",())}
        if any(i["name"]=="idx_scalping_candidates_at" for i in result["tables"]["scalping_candidates"]["indexes"]):
            statements["candidate_prefix_covering_index"]=("SELECT COUNT(*) FROM scalping_candidates INDEXED BY idx_scalping_candidates_at WHERE id<=?",(upper,))
        for label,(sql,params) in statements.items():result["plans"][label]=plan(db,sql,params)
        result["plan_status"]="OBSERVED"
    assert db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchall()==[("PRODUCTION_PAPER",0)]
result["elapsed_bound_seconds"]=2
result["cut_finished_utc"]=datetime.now(timezone.utc).isoformat()
print(json.dumps(result,sort_keys=True,allow_nan=False))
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
        assert state["attempt"]==ATTEMPT and state["roles"]==EXPECTED_ROLES
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=15)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,attempt=ATTEMPT,host_mutations=0,provider_requests=0,read_only=True,roles=roles,physical_scope_only=True,integral_audit="BLOQUEADO")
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
    assert receipt["state"]=="BLOQUEADO" and receipt["phase"]=="COMPLETE" and receipt["deployment_phases"]["initial_health"]["state"]=="VALIDADO_RUNTIME" and receipt["deployment_phases"]["integral_audit"]["state"]=="BLOQUEADO" and receipt["deployment_phases"]["integral_audit"]["reason"]=="HOST_PROCEDURE_INCOMPLETE"
    assert receipt["health"]["dashboard"]=="healthy" and receipt["health"]["observer"]=="running" and receipt["cleanup"]["state"]=="COMPLETE"
    assert set(receipt["roles"])=={"observer","dashboard","shadow"} and all(re.fullmatch("[0-9a-f]{64}",v) for v in receipt["roles"].values())
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    text=Path(__file__).read_text().split("def main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id"),("ATTEMPT","attempt")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\nEXPECTED_ROLES={receipt['roles']!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=34)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=result.get("status")=="OBSERVED" and result.get("plan_status")=="OBSERVED" and result.get("real_orders_sent")==0
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("SCALPING_QUERY_PLAN_READ_ONLY",result.get("status"),"PLAN_WITNESS",matches,"plans",len(result.get("plans",{})),"checkpoint",result.get("checkpoint",{}).get("status"),"real_orders_sent",result.get("real_orders_sent"))
    for d in result.get("days",[]):print("DAY",d["session_date_art"],"baseline_match",d.get("baseline_match"),"causal",d.get("causal_buy_gate",{}).get("status"))
    latest=result.get("caucion_latest_per_tenor",{}).get("status")
    print("CAUCION_LATEST_CACHE",latest)
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())

