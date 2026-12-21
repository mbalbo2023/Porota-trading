"""Exact #306 EXIT degraded causal receipt and Gateway rolling latency audit. READ_ONLY."""
from datetime import datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
EXPECTED={"2026-12-16":{"FUTUROS_HOLD":107,"SPOT_BUY_BLOCKED":11},"2026-12-17":{"FUTUROS_HOLD":100,"SPOT_BUY_BLOCKED":13},"2026-12-18":{"FUTUROS_HOLD":111,"SPOT_BUY_BLOCKED":11}}
OBSERVER=r'''
from collections import Counter,defaultdict
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal
from hashlib import sha256
import json,os,re,sqlite3,sys,time as clock
from cg_paper_workspace import database_path
from zoneinfo import ZoneInfo
if not __debug__:raise RuntimeError("ASSERTIONS_DISABLED")
ROUND_RE=re.compile(r"(\d{1,6}) errores de lectura de abiertas; round_seconds=([0-9]{1,6}\.[0-9]{6}); critical_cadence_seconds=([1-9][0-9]{0,4}(?:\.[0-9]{1,6})?); provider=IOL_REST; open_positions=(\d{1,6}); verified_books=(\d{1,6}); budget_round=(NO_VERIFICADO|COMPLETE|IDLE_NO_OPEN_POSITIONS)")
EVENT_RE=re.compile(r"[^:\r\n]{1,100}: ([A-Za-z][A-Za-z0-9_]{0,79});stage=(EXECUTION_POLICY|BROKER_BOOK|CATALOG_LOOKUP|NORMALIZE_QUOTE|PERSIST_QUOTE|VALIDATE_QUOTE)(?:;sqlite=(SQLITE_[A-Z0-9_]{1,64}))?(?:;iol_reason=([A-Z0-9_]{1,96}))?;elapsed_ms=([0-9]{1,9}(?:\.[0-9]{1,6})?)")
def classify(detail):
    if detail=="SQLite contention; reintento acotado, sin fill ni orden":
        return {"cause":"SQLITE_CONTENTION_EXPLICIT"}
    match=ROUND_RE.fullmatch(detail or "") if isinstance(detail,str) and len(detail)<=512 else None
    if not match:return {"cause":"READER_DETAIL_UNCLASSIFIED"}
    fail,elapsed,limit,opened,verified,budget=match.groups()
    a,b=Decimal(elapsed),Decimal(limit);f,o,v=int(fail),int(opened),int(verified)
    if budget!="NO_VERIFICADO" or v>o:return {"cause":"DEGRADED_DETAIL_CONTRADICTORY"}
    late=a>b
    flags=tuple(k for k,n in (("DEADLINE",late),("FAILED_READS",f>0),("COVERAGE_MISMATCH",v!=o)) if n)
    cause="+".join(flags) if flags else "PORTFOLIO_OWNER_OR_OTHER_READY_PREDICATE_UNRESOLVED"
    return {"cause":cause,"failures":f,"round_seconds":elapsed,"critical_cadence_seconds":limit,"open_positions":o,"verified_books":v,"budget_round":budget}
def event(detail):
    m=EVENT_RE.fullmatch(detail or "") if isinstance(detail,str) and len(detail)<=512 else None
    if not m:return {"exception":"UNCLASSIFIED","stage":None,"sqlite_code":None,"iol_reason":None,"elapsed_ms":None}
    typ,stage,sql,reason,ms=m.groups()
    # Only fixed fields emitted from the runtime's exact event formatter.
    if typ not in {"IOLRestError","ValueError","TypeError","KeyError","ArithmeticError","OperationalError","DatabaseError","IntegrityError","OSError","TimeoutError","RuntimeError","ConnectionError","AttributeError","OverflowError","IOLExitStatusUnavailable","IOLGatewayError","PermissionError","FileNotFoundError","LookupError"}:typ="OTHER_EXCEPTION_CLASS"
    return {"exception":typ,"stage":stage,"sqlite_code":sql,"iol_reason":reason,"elapsed_ms":ms}
def iso(s):
    if not s:return None
    t=datetime.fromisoformat(s);assert t.tzinfo is not None
    return t.astimezone(timezone.utc).isoformat()
def digest(v):return sha256(v.encode()).hexdigest()[:24]
def fields(col,names):
    return ",".join("CASE WHEN length("+col+")<=65536 AND json_valid("+col+") THEN json_extract("+col+",'$.exit_admission."+n+"') END" for n in names)
def bounded(rows,n):
    data=list(rows);assert len(data)<=n
    return data
def quantiles(vals):
    s=sorted(vals);n=len(s)
    if not s:return None
    return {"n":n,"min":str(s[0]),"p50":str(s[(n-1)//2]),"p95":str(s[(95*n+99)//100-1]),"max":str(s[-1])}
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(*sys.argv[1:3],"IOL_REST")
os.nice(8);tz=ZoneInfo("America/Argentina/Buenos_Aires")
now=datetime.now(timezone.utc)
out={"status":"OBSERVED","scope":"PERSISTED_DEGRADED_EXIT_DECISIONS_EVENTS_AND_ROLLING_GATEWAY_LATENCY","source_sha":sys.argv[1],"source_tree":sys.argv[2],
     "observed_at_utc":now.isoformat(),"query_only":True,"real_orders_sent":0,"days":[]}
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.execute("PRAGMA query_only=ON");assert db.execute("PRAGMA query_only").fetchone()[0]==1
    db.execute("BEGIN")
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    end=clock.monotonic()+32;deadline=end
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    def part(target,name,fn,seconds):
        global deadline
        deadline=min(end,clock.monotonic()+seconds)
        try:target[name]=fn()
        except Exception as ex:target[name]={"status":"NO_VERIFICADO","error":type(ex).__name__,"sqlite_error":getattr(ex,"sqlite_errorname",None)}
    for i in range(3):
        day=date(2026,12,16)+timedelta(days=i);low=datetime.combine(day,time(),tz).isoformat();high=datetime.combine(day+timedelta(days=1),time(),tz).isoformat()
        row={"session_date_art":day.isoformat(),"start_utc":iso(low),"end_exclusive_utc":iso(high)}
        def decisions():
            names=("evaluated_at","reader_heartbeat_at","reader_state","reader_detail","reason","locked")
            qf="""SELECT decided_at,decision_key,"""+fields("features_json",names)+"""
             FROM paper_decisions INDEXED BY idx_decision_hold_session WHERE source='PRODUCTION_PAPER' AND action='HOLD'
             AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?) AND reason='EXIT_READER_UNAVAILABLE'
             AND instr(decision_key,':FUTUROS:')>0 LIMIT 1025"""
            qs="""SELECT d.decided_at,d.decision_key,"""+fields("g.detail_json",names)+"""
             FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents JOIN trade_gate_evaluations g ON d.decision_key=g.decision_key
             WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND d.action='BUY' AND g.final_result='BLOCKED' AND g.reason='EXIT_READER_UNAVAILABLE'
             AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?) LIMIT 1025"""
            groups={};rounds={};scope_counts=Counter();per_hour=Counter()
            for label,q in (("FUTUROS_HOLD",qf),("SPOT_BUY_BLOCKED",qs)):
                for t,key,ev,hb,state,detail,why,locked in bounded(db.execute(q,(low,high)),1024):
                    if state!="DEGRADED":continue
                    parts=key.split(":",6);assert len(parts)>=6 and parts[2] in ("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES","FUTUROS")
                    family=parts[2];scope_counts[label]+=1
                    parsed=classify(detail);cause=parsed["cause"]
                    dt=iso(ev or t);hh=datetime.fromisoformat(dt).astimezone(tz).hour
                    per_hour[(label,family,hh,cause)]+=1
                    g=groups.setdefault((label,family,cause),{"decisions":0,"round_keys":set(),"elapsed":[],"failures":Counter(),"open_positions":Counter(),"verified_books":Counter(),"cadence":Counter()})
                    g["decisions"]+=1
                    if "round_seconds" in parsed:
                        g["elapsed"].append(Decimal(parsed["round_seconds"]));g["failures"][parsed["failures"]]+=1
                        g["open_positions"][parsed["open_positions"]]+=1;g["verified_books"][parsed["verified_books"]]+=1;g["cadence"][parsed["critical_cadence_seconds"]]+=1
                    if hb and isinstance(detail,str) and len(detail)<=512:
                        heart=iso(hb);rk=digest(heart+"|"+detail)
                        g["round_keys"].add(rk)
                        previous=rounds.setdefault(rk,{"reader_heartbeat_at":heart,**parsed,"decision_count":0,"futures_holds":0,"spot_buy_blocks":0})
                        previous["decision_count"]+=1
                        previous["futures_holds"]+=int(label=="FUTUROS_HOLD")
                        previous["spot_buy_blocks"]+=int(label=="SPOT_BUY_BLOCKED")
            report=[]
            for (scope,fam,cause),g in groups.items():
                report.append({"scope":scope,"family":fam,"cause":cause,"decision_count":g["decisions"],"distinct_round_receipts":len(g["round_keys"]),
                    "round_seconds":quantiles(g["elapsed"]),"failures":g["failures"],"open_positions":g["open_positions"],"verified_books":g["verified_books"],"cadence":g["cadence"]})
            return {"status":"OBSERVED","scope_counts":scope_counts,"groups":report,"by_hour_art":[{"key":list(k),"count":n} for k,n in per_hour.most_common()],
                    "rounds":[{"ref":k,**v} for k,v in sorted(rounds.items(),key=lambda kv:kv[1]["reader_heartbeat_at"])],
                    "scope":"DECISIONS_CAN_SHARE_SAME_READER_HEARTBEAT; NOT_UNIQUE_OUTAGES"}
        part(row,"exit_decisions",decisions,4)
        def book_errors():
            c=Counter();latency=defaultdict(list);per_hour=Counter();records=0
            q="""SELECT event_at,CASE WHEN length(detail)<=512 THEN detail END FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
               WHERE source='PRODUCTION_PAPER' AND event_type='EXIT_BOOK_ERROR' AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) LIMIT 2049"""
            for t,detail in bounded(db.execute(q,(low,high)),2048):
                records+=1;x=event(detail)
                key=(x["stage"],x["exception"],x["sqlite_code"],x["iol_reason"])
                c[key]+=1;per_hour[(datetime.fromisoformat(iso(t)).astimezone(tz).hour,*key)]+=1
                if x["elapsed_ms"] is not None:latency[key].append(Decimal(x["elapsed_ms"]))
            extra=Counter()
            for typ in ("EXIT_READER_GATEWAY_ATTACH_ERROR","EXIT_READER_GATEWAY_REATTACH"):
                q="""SELECT event_at,CASE WHEN length(detail)<=128 THEN detail END FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                     WHERE source='PRODUCTION_PAPER' AND event_type=? AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) LIMIT 513"""
                for t,k in bounded(db.execute(q,(typ,low,high)),512):
                    cls=k if isinstance(k,str) and re.fullmatch(r"(?:[A-Z][A-Za-z0-9_]{1,80})(?:Error|Exception|Unavailable)",k) else "UNCLASSIFIED"
                    extra[(typ,cls)]+=1
            return {"status":"OBSERVED","records":records,"by_stage_exception_sqlite_iol":[{"key":list(k),"count":n,"elapsed_ms":quantiles(latency[k])} for k,n in c.most_common()],
                    "by_hour_art":[{"key":list(k),"count":n} for k,n in per_hour.most_common()],
                    "extra_gateway_events":[{"key":list(k),"count":n} for k,n in extra.most_common()],
                    "scope":"TEMPORAL_COOCCURRENCE_NOT_EXACT_DECISION_ROUND_LINK; EVENT_WRITE_MAY_FAIL_ON_SQLITE_CONTENTION"}
        part(row,"exit_book_events",book_errors,2)
        def trade_latency():
            # Snapshot metrics are rolling sample aggregates, not disjoint frames.
            metric=("event_to_socket_ms","json_decode_ms","socket_to_callback_ms")
            labels=("distinct_frames","age_over_120_seconds",*[m+"."+p for m in metric for p in ("p50","p95")])
            paths=["$.iol_trade_coverage.trade_latency."+n for n in labels]
            source="substr(detail,instr(detail,'{'))";params=",".join("?" for _ in paths)
            query="""SELECT started_at,CASE WHEN instr(detail,'{')>0 AND length(CAST(detail AS BLOB))<=1048576 AND json_valid("""+source+""") THEN json_extract("""+source+","+params+""") END
            FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) ORDER BY julianday(started_at),rowid LIMIT 4001"""
            seen=0;valid=0;absent=0;zero=0;bad=0;negative_clock_snapshots=0;by_hour=defaultdict(lambda:defaultdict(list));by_day=defaultdict(list);last=None
            for t,raw in db.execute(query,(*paths,low,high)):
                seen+=1;assert seen<=4000 and clock.monotonic()<deadline
                if not raw:absent+=1;continue
                values=json.loads(raw);assert len(values)==len(labels)
                if values[0] is None:absent+=1;continue
                if values[0]==0:zero+=1;continue
                if type(values[0])is not int or type(values[1])is not int or not 0<=values[1]<=values[0]<=2048 or any(type(v) not in (int,float) for v in values[2:]):bad+=1;continue
                decimal_values=[Decimal(str(v)) for v in values]
                if not all(v.is_finite() and abs(v)<=Decimal("10000000000") for v in decimal_values) or any(decimal_values[n]<0 for n in (4,5)) or any(decimal_values[n]>decimal_values[n+1] for n in (2,4,6)):bad+=1;continue
                valid+=1;negative_clock_snapshots+=int(any(decimal_values[n]<0 for n in (2,3,6,7)));hh=datetime.fromisoformat(iso(t)).astimezone(tz).hour
                for k,v in zip(labels,decimal_values):by_hour[hh][k].append(v);by_day[k].append(v)
                last={"at":iso(t),**dict(zip(labels,values))}
            return {"status":"OBSERVED" if seen and not bad else "NO_VERIFICADO","cycles":seen,"valid_rolling_snapshots":valid,"missing_latency_snapshots":absent,"zero_frame_snapshots":zero,"invalid_snapshots":bad,"negative_clock_metric_snapshots":negative_clock_snapshots,
               "scope":"PERCENTILES_OF_RECORDED_ROLLING_WINDOW_METRICS_NOT_GLOBAL_FRAME_PERCENTILES_OR_DISJOINT_FRAME_COUNTS",
               "day_distribution_of_rolling_windows":{k:quantiles(v) for k,v in by_day.items()},
               "by_hour_art":[{"hour":hh,"distributions":{k:quantiles(v) for k,v in stats.items()}} for hh,stats in sorted(by_hour.items())],"last_valid_snapshot":last}
        part(row,"trade_latency",trade_latency,4)
        out["days"].append(row)
    deadline=clock.monotonic()+1
    assert db.total_changes==0 and db.in_transaction and tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    print(json.dumps(out,sort_keys=True,allow_nan=False,separators=(",",":")))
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
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,timeout=42)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True)
    return output

def reconcile(result,expected=EXPECTED):
    if result.get("status")!="OBSERVED" or result.get("real_orders_sent")!=0:return False
    days=result.get("days",[])
    if len(days)!=len(expected) or set(d["session_date_art"] for d in days)!=set(expected):return False
    status=True
    for d in days:
        good=d["exit_decisions"].get("scope_counts")==expected[d["session_date_art"]]
        d["exact_baseline_counts_match"]=good
        status=status and good and all(d[k].get("status")=="OBSERVED" for k in ("exit_decisions","exit_book_events","trade_latency"))
    result["prior_census_reconciliation"]={"expected":expected,"matches":all(d["exact_baseline_counts_match"] for d in days),"source_run":50712237114,"artifact_sha256":"6b035924835b034f3451a7a7425dd59a19cc359414abd9b02f216326d9c1300f"}
    return bool(status)

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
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

    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=68)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=reconcile(result)
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"exact_prior_census",matches,"real_orders_sent",result.get("real_orders_sent"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
