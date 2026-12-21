"""One-shot RCA for ETF/options/caucion/futures and SHADOW rates: installed evidence only."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
OBSERVER = r'''
from collections import Counter, defaultdict
from datetime import datetime,date,time,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
import json,os,re,sqlite3,sys,time as clock
from cg_paper_workspace import database_path
if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
FAMILIES=("ETFS","OPCIONES","FUTUROS")
def tag(v):
    if v is None:return None
    return v if isinstance(v,str) and re.fullmatch(r"[A-Z0-9_./+-]{1,96}",v) else "UNCLASSIFIED"
def reason(v):
    if isinstance(v,str) and re.fullmatch("Aprendiendo serie: [0-9]{1,3}/[0-9]{1,3} muestras",v):return "SIGNAL_WARMUP"
    if v=="Score paper debajo del umbral versionado":return "BASELINE_SCORE_THRESHOLD"
    if v=="Momentum positivo y friccion admisible":return "MOMENTUM_SPREAD_OK"
    return tag(v)
def sha(v):
    return v if isinstance(v,str) and re.fullmatch("[a-f0-9]{40}",v) else None
def at(v):
    t=datetime.fromisoformat(v)
    assert t.tzinfo is not None
    return t.astimezone(timezone.utc).isoformat()
def num(v):
    if v is None:return None
    n=Decimal(str(v))
    assert n.is_finite() and len(str(n))<=64 and abs(n.adjusted())<=32
    return str(n)
def limited(rows,limit):
    result=list(rows)
    assert len(result)<=limit
    return result
def counts(c):
    return [{"key":list(k) if isinstance(k,tuple) else k,"count":v} for k,v in c.most_common()]
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(*sys.argv[1:3],"IOL_REST")
os.nice(8)
tz=ZoneInfo("America/Argentina/Buenos_Aires")
lo,hi=map(date.fromisoformat,sys.argv[3:5])
installed=datetime.fromisoformat(sys.argv[5])
assert installed.tzinfo is not None and date(2026,12,16)<=lo<=hi<=date(2026,12,18) and hi<datetime.now(tz).date()
def relation(t):
    return "AFTER_CURRENT_INSTALL" if datetime.fromisoformat(t)>=installed else "BEFORE_CURRENT_INSTALL"
out={"source_sha":sys.argv[1],"source_tree":sys.argv[2],"install_at_utc":at(sys.argv[5]),"days":[],"query_only":True,
     "scope":"PERSISTED_HISTORICAL_CAUSES_NOT_REPLAY","real_orders_sent":0}
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()[0]==1
    db.execute("BEGIN")
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    end=clock.monotonic()+53
    deadline=end
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    def part(row,name,fn,seconds):
        global deadline
        deadline=min(end,clock.monotonic()+seconds)
        try:
            assert clock.monotonic()<deadline
            row[name]=fn()
        except Exception as ex:
            row[name]={"status":"NO_VERIFICADO","error":type(ex).__name__,"sqlite_error":getattr(ex,"sqlite_errorname",None)}
    for i in range((hi-lo).days+1):
        day=lo+timedelta(days=i)
        low=datetime.combine(day,time(),tz).isoformat()
        high=datetime.combine(day+timedelta(days=1),time(),tz).isoformat()
        row={"session_date_art":day.isoformat(),"start_utc":at(low),"end_exclusive_utc":at(high)}
        def scanner():
            # Project only target outcomes within SQLite, never the complete receipt.
            source="substr(detail,instr(detail,'{'))"
            paths=["request[0]","request[1]","request[2]","identity","stage","reason","first_veto","scanner_reason","signal_veto","gate_veto","budget_cause","scanner_turn","action","decision_state","read_started","fresh_pair","source_evidence.quantity_field","source_evidence.quantity_condition","source_evidence.quantity_value","source_evidence.asset_at"]
            proj=",".join("json_extract(j.value,'$."+p+"')" for p in paths)
            q="""WITH cycles AS (
               SELECT started_at, CASE WHEN instr(detail,'{')>0 AND length(CAST(detail AS BLOB))<=1048576 AND json_valid("""+source+""") THEN """+source+""" END AS data
               FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) ORDER BY rowid LIMIT 4001
             ) SELECT started_at,json_extract(data,'$.paper_family_scan.source_sha'),json_extract(data,'$.paper_family_scan.source_tree'),
               json_extract(data,'$.paper_family_scan.selected.ETFS'),json_extract(data,'$.paper_family_scan.selected.OPCIONES'),
               json_type(data,'$.paper_family_scan.selected'),json_type(data,'$.paper_family_scan.outcomes'),
               (SELECT json_group_array(json_array("""+proj+""")) FROM json_each(data,'$.paper_family_scan.outcomes') j
                WHERE json_extract(j.value,'$.request[1]') IN ('ETFS','OPCIONES')) FROM cycles"""
            groups={};n=0;bad=0;chars=0
            for t,s,tr,et,op,selected_type,outcomes_type,packed in db.execute(q,(low,high)):
                n+=1;chars+=len(packed or "")
                assert n<=4000 and chars<=2*1024*1024 and clock.monotonic()<deadline
                if not sha(s) or not sha(tr) or selected_type!="object" or outcomes_type!="array":
                    bad+=1;continue
                projected=json.loads(packed)
                assert len(projected)<=128 and all(len(p)==len(paths) for p in projected)
                g=groups.setdefault((s,tr,relation(t)),{"cycles":0,"families":{f:{"selected":0,"projected":0,"reads_started":0,"fresh_pairs":0,"causes":Counter(),"etf_quantity_witness":Counter(),"identity_cause":Counter()} for f in FAMILIES[:2]}})
                g["cycles"]+=1
                for f,expected in (("ETFS",et),("OPCIONES",op)):
                    subset=[p for p in projected if p[1]==f]
                    exp=0 if expected is None else expected
                    assert type(exp)is int and exp>=0
                    x=g["families"][f];x["selected"]+=exp;x["projected"]+=len(subset)
                    if exp!=len(subset):bad+=1
                    for symbol,_,term,identity,stage,code,first,scanner_code,signal,gate,budget,turn,action,decision_state,started,fresh,qfield,qcondition,qvalue,qclock in subset:
                        x["reads_started"]+=int(started==1);x["fresh_pairs"]+=int(fresh==1)
                        x["causes"][(tag(turn),tag(stage),reason(first),reason(code),tag(scanner_code),reason(signal),reason(gate),tag(budget),tag(action),tag(decision_state))]+=1
                        if f=="ETFS":
                            assert isinstance(symbol,str) and isinstance(term,str)
                            x["identity_cause"][(tag(symbol),tag(term),reason(first),reason(code))]+=1
                            # Recorded metadata facts, not fresh provider calls or independently reverified hashes.
                            if qfield is not None:
                                assert qfield in ("trading_info","lot_size","minimum_quantity","minimum_investment")
                                x["etf_quantity_witness"][(tag(symbol),tag(term),qfield,tag(qcondition),num(qvalue),at(qclock))]+=1
            releases=[]
            for (s,tr,rel),g in sorted(groups.items()):
                for x in g["families"].values():
                    for k in ("causes","identity_cause","etf_quantity_witness"):x[k]=counts(x[k])
                releases.append({"source_sha":s,"source_tree":tr,"install_relation":rel,**g})
            return {"status":"OBSERVED" if n>0 and bad==0 else "NO_VERIFICADO","cycles":n,"unverified_cycles":bad,"projected_chars":chars,
                    "cause_key":["scanner_turn","stage","first_veto","reason","scanner_reason","signal_veto","gate_veto","budget_cause","action","decision_state"],
                    "identity_cause_key":["symbol","request_component","first_veto","reason"],"etf_quantity_key":["symbol","request_component","field","condition","value","recorded_at_utc"],"releases":releases}
        part(row,"scanner",scanner,8)
        def caucion():
            request="paper-caucion-cash-sweep:"+day.isoformat()+":ARS:v1"
            q="""SELECT evaluated_at,status,code,CASE WHEN length(result_json)<=65536 AND json_valid(result_json) THEN json_extract(result_json,'$.offer_rejections') END
                 FROM paper_caucion_cash_sweep_attempts WHERE request_id=? AND julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?) ORDER BY julianday(evaluated_at) LIMIT 513"""
            attempts=[]
            for t,st,code,reject in limited(db.execute(q,(request,low,high)),512):
                rejects=json.loads(reject) if reject else []
                assert isinstance(rejects,list) and len(rejects)<=32
                attempts.append({"at":at(t),"install_relation":relation(t),"status":tag(st),"code":tag(code),"offer_rejections":[tag(v) for v in rejects]})
            # This table is idempotent per request/evidence, not a continuous worker heartbeat log.
            allocations=limited(db.execute("SELECT evaluated_at,paper_id IS NOT NULL FROM paper_caucion_allocations WHERE request_id=? LIMIT 2",(request,)),1)
            positions=limited(db.execute("""SELECT opened_at,settled_at,status FROM paper_cauciones WHERE
                 julianday(opened_at)<julianday(?) AND (settled_at IS NULL OR julianday(settled_at)>=julianday(?)) LIMIT 257""",(high,low)),256)
            return {"status":"OBSERVED","attempts":attempts,"attempt_semantics":"DISTINCT_PERSISTED_RESULT_DIGESTS_NOT_REEVALUATION_COUNT",
                    "allocations":[{"at":at(t),"paper_id_present":bool(p)} for t,p in allocations],
                    "crossing_positions":[{"open_at":at(a),"settled_at":at(b) if b else None,"current_status":tag(st)} for a,b,st in positions]}
        part(row,"cauciones",caucion,2)
        def futures():
            # Source events are state transitions; capture last before the day for context only.
            q="""SELECT event_at,event_type,CASE WHEN length(detail)<=8192 AND json_valid(detail) THEN json_extract(detail,'$.state') END,
                 CASE WHEN length(detail)<=8192 AND json_valid(detail) THEN json_extract(detail,'$.observed_contracts') END
                 FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE source='PRODUCTION_PAPER' AND event_type='A3_FUTURES_PAPER_SOURCE' """
            def ev(v):
                t,_,state,contracts=v
                members=json.loads(contracts) if contracts else None
                assert isinstance(members,list) and len(members)<=3 and all(isinstance(k,str) and re.fullmatch(r"DLR/[A-Z0-9]{3,8}",k) for k in members)
                return {"at":at(t),"install_relation":relation(t),"state":tag(state),"observed_contracts":members}
            prior=db.execute(q+"AND julianday(event_at)<julianday(?) ORDER BY julianday(event_at) DESC,id DESC LIMIT 1",(low,)).fetchone()
            changes=limited(db.execute(q+"AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) ORDER BY julianday(event_at),id LIMIT 513",(low,high)),512)
            failed=limited(db.execute("""SELECT event_at,detail FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
             WHERE source='PRODUCTION_PAPER' AND event_type='A3_FUTURES_PAPER_TICK_FAILED' AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) LIMIT 257""",(low,high)),256)
            snapshots=limited(db.execute("""SELECT observed_at,symbol,metadata_source FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd WHERE
              source='PRODUCTION_PAPER' AND julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?) AND asset_class='FUTUROS' LIMIT 4097""",(low,high)),4096)
            positions=limited(db.execute("""SELECT opened_at,closed_at,status FROM paper_future_positions WHERE julianday(opened_at)<julianday(?)
                AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) LIMIT 257""",(high,low)),256)
            return {"status":"OBSERVED","prior_transition_context_only":ev(prior) if prior else None,"transitions":[ev(v) for v in changes],
                    "tick_errors":counts(Counter(tag(v[1]) for v in failed)),
                    "persisted_snapshots_by_symbol_source":counts(Counter((tag(k),tag(s)) for _,k,s in snapshots)),
                    "crossing_positions":[{"open_at":at(a),"close_at":at(b) if b else None,"current_status":tag(st)} for a,b,st in positions],
                    "transition_semantics":"STATE_CHANGES_NOT_PERIODIC_HEARTBEATS_OR_CONTINUOUS_BOOK_PROOF"}
        part(row,"futuros",futures,3)
        def decisions():
            result=Counter()
            for action,where,index in (("HOLD","d.action='HOLD'","idx_decision_hold_session"),("INTENT","d.action IN ('BUY','SELL')","idx_paper_retrospective_intents")):
                query="""SELECT d.decided_at,d.decision_key,d.action,d.reason,CASE WHEN length(d.features_json)<=65536 AND json_valid(d.features_json)
                         THEN json_extract(d.features_json,'$.performance_lineage.git_sha') END,
                         CASE WHEN length(d.features_json)<=65536 AND json_valid(d.features_json)
                         THEN json_extract(d.features_json,'$.performance_lineage.candidate_tree_sha') END,
                         CASE WHEN length(d.features_json)<=65536 AND json_valid(d.features_json)
                         THEN json_extract(d.features_json,'$.performance_lineage.source_status') END,
                         g.final_result,g.reason
                         FROM paper_decisions d INDEXED BY """+index+""" LEFT JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key
                         WHERE d.source='PRODUCTION_PAPER' AND """+where+""" AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
                         AND (instr(d.decision_key,':ETFS:')>0 OR instr(d.decision_key,':OPCIONES:')>0 OR instr(d.decision_key,':FUTUROS:')>0) LIMIT 2049"""
                for t,key,a,r,s,tr,proof,g,gwhy in limited(db.execute(query,(low,high)),2048):
                    parts=key.split(":")
                    assert len(parts)>=7 and parts[2] in FAMILIES
                    exact=proof=="FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED"
                    result[(parts[2],tag(a),reason(r),tag(g),reason(gwhy),sha(s) if exact else None,sha(tr) if exact else None,relation(t))]+=1
            return {"status":"OBSERVED","key":["family","action","reason","gate_result","gate_reason","source_sha","source_tree","install_relation"],"counts":counts(result)}
        part(row,"decisions",decisions,3)
        out["days"].append(row)
    deadline=clock.monotonic()+1
    assert db.total_changes==0 and db.in_transaction and tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    out["observed_at_utc"]=datetime.now(timezone.utc).isoformat()
    print(json.dumps(out,allow_nan=False,separators=(",",":")))
'''
def normalize_shadow_report(raw,source,tree):
    # Contract is explicit: the lab publishes 'state', the probe publishes 'status'.
    assert len(raw.encode("utf-8") if isinstance(raw,str) else raw)<=262144
    value=json.loads(raw)
    assert isinstance(value,dict) and value.get("state") in ("OBSERVED","NO_VERIFICADO")
    assert value.get("status",value["state"])==value["state"]
    assert value.get("real_orders_sent")==0
    if value["state"]=="OBSERVED":
        assert (value.get("source_sha"),value.get("source_tree"))==(source,tree)
        assert value.get("rates_reconciled") is True and value.get("sample_independent") is False
    return dict(value,status=value["state"])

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
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,LOW,HIGH,INSTALLED,timeout=60)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True
    if SHADOW:
        try:
            sr=manager.docker.command_result("container","exec",state["roles"][SHADOW_ROLE],"python","-B","-c",SHADOW,SOURCE,TREE,timeout=20)
            assert sr.returncode==0
            output["shadow_rates"]=normalize_shadow_report(sr.stdout,SOURCE,TREE)
        except Exception as ex:
            output["shadow_rates"]={"status":"NO_VERIFICADO","error":type(ex).__name__}
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True)
    return output

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--from-day",type=date.fromisoformat,required=True)
    parser.add_argument("--through-day",type=date.fromisoformat,required=True)
    for field in ("deployment-sha","source-sha","source-tree","image-id","attempt"):
        parser.add_argument("--"+field,required=True)
    parser.add_argument("--shadow-source",type=Path)
    parser.add_argument("--shadow-role",choices=("dashboard","shadow"),default="dashboard")
    args=parser.parse_args()
    assert 0 <= (args.through_day-args.from_day).days <= 2
    assert date(2026,12,16)<=args.from_day<=args.through_day<=date(2026,12,18)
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
    text+=f"\nLOW={args.from_day.isoformat()!r}\nHIGH={args.through_day.isoformat()!r}\nINSTALLED={installed!r}\nSHADOW_ROLE={args.shadow_role!r}\n"
    shadow=args.shadow_source.read_text() if args.shadow_source else ""
    assert len(shadow)<=65536
    text+=f"\nSHADOW={shadow!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"days",len(result.get("days",[])),"real_orders_sent",result.get("real_orders_sent"))
    incomplete=[]
    if result.get("status")=="OBSERVED":
        for d in result["days"]:
            for k in ("scanner","cauciones","futuros","decisions"):
                print("SESSION",d["session_date_art"],k,d.get(k,{}).get("status"))
                if d.get(k,{}).get("status")!="OBSERVED":incomplete.append(d["session_date_art"]+"/"+k)
        if args.shadow_source and result.get("shadow_rates",{}).get("status")!="OBSERVED":incomplete.append("shadow_rates")
    if incomplete:print("PARTIAL",",".join(incomplete))
    return int(result.get("status")!="OBSERVED" or result.get("real_orders_sent")!=0 or bool(incomplete))

if __name__=="__main__":
    raise SystemExit(main())
