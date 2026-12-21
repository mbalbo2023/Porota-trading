"""Bounded native scanner census, latest exact installed release only (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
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
out={"scope":"SCANNER_RECENT_CURRENT_RELEASE_READ_ONLY","phase":mode,"source_sha":sys.argv[1],"source_tree":sys.argv[2],
     "new_install_at_utc":iso(sys.argv[3]),"cut_at_utc":now.isoformat(),"days":[],"query_only":True,"real_orders_sent":0}
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON");assert db.execute("PRAGMA query_only").fetchone()[0]==1
    db.execute("BEGIN")
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    deadline=clock.monotonic()+9
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    day=now.astimezone(tz).date()
    assert day==date(2026,12,21)
    low=datetime.combine(day,time(),tz).isoformat();high=datetime.combine(day+timedelta(days=1),time(),tz).isoformat()
    row={"session_date_art":day.isoformat(),"start_utc":iso(low),"end_exclusive_utc":iso(high)}
    def scanner_rca():
        # Bounded, newest native scanner cycles. This is not a full-day censo,
        # and the earlier release is not silently counted as current evidence.
        fams=("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES")
        names=("before_trade_at","before_received_at","after_trade_at","after_received_at","quote_started_at","quote_received_at")
        categories={**{f"{side}_match_{field}":("MATCH","MISMATCH","UNVERIFIED","ABSENT","SCOPE_MISMATCH") for side in ("before","after") for field in ("price","shares","clock")},"match_history":("NOT_ELIGIBLE","NONE","MULTIPLE","UNVERIFIED","OVERFLOW")}
        fields=("request[1]","stage","reason","first_veto","scanner_reason","signal_veto","gate_veto","budget_cause","scanner_turn","action","read_started","fresh_pair")
        paths=list(fields)+["source_evidence."+n for n in (*names,*categories)]+["request","identity"]
        packed=",".join("json_extract(j.value,'$."+p+"')" for p in paths)
        source="substr(detail,instr(detail,'{'))"
        q="""WITH cycles AS (
             SELECT rowid AS cycle_id,started_at,CASE WHEN instr(detail,'{')>0 AND length(CAST(detail AS BLOB))<=1048576 AND json_valid("""+source+""") THEN """+source+""" END AS data
             FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) ORDER BY rowid DESC LIMIT 128
           ) SELECT cycle_id,started_at,json_extract(data,'$.paper_family_scan.source_sha'),json_extract(data,'$.paper_family_scan.source_tree'),
               json_extract(data,'$.paper_family_scan.selected'),json_type(data,'$.paper_family_scan.outcomes'),json_extract(data,'$.paper_family_scan.eligible'),
               (SELECT json_group_array(json_array("""+packed+""")) FROM json_each(data,'$.paper_family_scan.outcomes') j) FROM cycles ORDER BY cycle_id DESC"""
        groups={};bad=0;cycles=0;chars=0;older=0;causes=Counter();boundary=None;first=None;stop=None;latest_eligible=None
        def percentile(vals,q):return sorted(vals)[min(len(vals)-1,int((len(vals)-1)*q))] if vals else None
        try:
            for cycle_id,t,s,tr,selected,otype,eligible,raw in db.execute(q,(low,high)):
                if clock.monotonic()>=deadline:
                    stop="SCANNER_READ_DEADLINE";break
                if chars+len(raw or "")>6*1024*1024:
                    stop="SCANNER_PROJECTION_BYTE_BUDGET";break
                cycles+=1;chars+=len(raw or "");first=cycle_id if first is None else first;boundary=cycle_id
                if not sha(s) or not sha(tr) or selected is None or otype!="array":
                    bad+=1;causes["SCANNER_CYCLE_SCHEMA_UNVERIFIED"]+=1;continue
                if (s,tr)!=tuple(sys.argv[1:3]):
                    older+=1;continue
                if latest_eligible is None:
                    latest_eligible={"status":"NO_VERIFICADO","cycle_at":iso(t),"scope":"LATEST_CYCLE_ELIGIBLE_NOT_DISTINCT_COVERAGE"}
                    try:
                        d=json.loads(eligible)
                        if isinstance(d,dict) and all(f in fams and type(v) is int and v>=0 for f,v in d.items()):
                            latest_eligible.update(status="OBSERVED",by_family=d,total=sum(d.values()))
                    except (TypeError,ValueError):pass
                try:
                    planned=json.loads(selected);rows=json.loads(raw)
                    if not isinstance(planned,dict) or not isinstance(rows,list) or any(not isinstance(r,list) or len(r)!=len(paths) for r in rows):
                        raise ValueError("SCANNER_ROW_SCHEMA_UNVERIFIED")
                    if len(rows)>128:raise ValueError("SCANNER_OUTCOME_ROW_BUDGET")
                    if any(r[0] not in fams for r in rows):raise ValueError("SCANNER_FAMILY_UNSUPPORTED")
                    if any(f not in fams or type(v) is not int or v<0 for f,v in planned.items()):raise ValueError("SCANNER_PLAN_SCHEMA_UNVERIFIED")
                    if dict(Counter(r[0] for r in rows))!={f:v for f,v in planned.items() if v}:raise ValueError("SCANNER_PLAN_OUTCOME_COUNT_MISMATCH")
                    requests=[r[-2] for r in rows]
                    if any(not isinstance(r,list) or len(r)!=3 or not all(isinstance(p,str) and p for p in r) for r in requests):raise ValueError("SCANNER_REQUEST_SCHEMA_UNVERIFIED")
                    if len(set(map(tuple,requests)))!=len(requests):raise ValueError("SCANNER_DUPLICATE_REQUEST")
                except (ValueError,TypeError,KeyError) as exc:
                    known={"SCANNER_ROW_SCHEMA_UNVERIFIED","SCANNER_OUTCOME_ROW_BUDGET","SCANNER_FAMILY_UNSUPPORTED","SCANNER_PLAN_SCHEMA_UNVERIFIED","SCANNER_PLAN_OUTCOME_COUNT_MISMATCH","SCANNER_REQUEST_SCHEMA_UNVERIFIED","SCANNER_DUPLICATE_REQUEST"}
                    bad+=1;causes[str(exc) if str(exc) in known else "SCANNER_JSON_UNVERIFIED"]+=1;continue
                g=groups.setdefault((s,tr),{"cycles":0,"families":{}});g["cycles"]+=1
                for f,stage,reason,first_veto,sc,signal,gate,budget,turn,action,started,fresh,*tail in rows:
                    clocks=tail[:len(names)];category_values=tail[len(names):-2];request,identity=tail[-2:]
                    x=g["families"].setdefault(f,{"selected":0,"reads":0,"fresh":0,"causes":Counter(),"clock_receipts":Counter(),"match_categories":defaultdict(Counter),"field_coverage":Counter(),"durations":defaultdict(list),"samples":{},"exact_identities":{},"identity_unverified":0})
                    x["selected"]+=1;x["reads"]+=int(started==1);x["fresh"]+=int(fresh==1)
                    why=(tag(turn),tag(stage),tag(first_veto),tag(reason),tag(sc),tag(signal),tag(gate),tag(budget),tag(action));x["causes"][why]+=1
                    # Do not identify an instrument by ticker alone. Only the exact
                    # persisted 5-part native key can be attributed; no raw key is exported.
                    if (isinstance(identity,list) and len(identity)==5 and all(isinstance(p,str) and tag(p)==p and p not in ("UNKNOWN","NO_VERIFICADO","UNCLASSIFIED") for p in identity)
                            and isinstance(request,list) and request==[identity[0],f,identity[4]] and identity[1]==f):
                        ref=hashlib.sha256(canonical(identity).encode()).hexdigest()
                        i=x["exact_identities"].setdefault(ref,{"selected":0,"reads":0,"fresh":0,"causes":Counter()})
                        i["selected"]+=1;i["reads"]+=int(started==1);i["fresh"]+=int(fresh==1);i["causes"][why]+=1
                    else:x["identity_unverified"]+=1
                    if reason!="IOL_TRADE_QUOTE_MISMATCH":continue
                    x["clock_receipts"]["mismatch_total"]+=1
                    for (name,allow),value in zip(categories.items(),category_values):
                        x["match_categories"][name][value if isinstance(value,str) and value in allow else "ABSENT_FIELD" if value is None else "UNVERIFIED_FIELD"]+=1
                    val={}
                    for name,raw_clock in zip(names,clocks):
                        if raw_clock:
                            try:val[name]=iso(raw_clock)
                            except (TypeError,ValueError,AssertionError):x["clock_receipts"]["invalid_clock"]+=1
                    for key in val:x["field_coverage"][key]+=1
                    label="all_six" if len(val)==6 else "partial" if val else "absent"
                    x["clock_receipts"][label]+=1
                    if val and label not in x["samples"]:x["samples"][label]={"cycle_at":iso(t),"clocks":val}
                    def delta(a,b):return round((datetime.fromisoformat(val[a])-datetime.fromisoformat(val[b])).total_seconds()*1000,3)
                    for name,a,b in (("rest_roundtrip_ms","quote_received_at","quote_started_at"),("before_ws_transport_ms","before_received_at","before_trade_at"),("after_ws_transport_ms","after_received_at","after_trade_at"),("after_receipt_minus_rest_start_ms","after_received_at","quote_started_at"),("after_trade_minus_before_trade_ms","after_trade_at","before_trade_at")):
                        if a in val and b in val:x["durations"][name].append(delta(a,b))
                    if len(val)==6 and val["before_received_at"]<=val["quote_started_at"]<val["after_received_at"]<=val["quote_received_at"] and val["before_trade_at"]<val["after_trade_at"]:
                        x["clock_receipts"]["trade_crossed_rest_window"]+=1
        except sqlite3.Error as exc:
            # The same existing query deadline still interrupts SQLite. Preserve
            # accumulated evidence, do not promote a partial read to complete.
            stop="SCANNER_SQLITE_INTERRUPT" if getattr(exc,"sqlite_errorname",None)=="SQLITE_INTERRUPT" else "SCANNER_SQLITE_UNVERIFIED"
        releases=[];detail_chars=0;omitted_identities=0
        for (s,tr),g in groups.items():
            for x in g["families"].values():
                x["causes"]=[{"key":list(k),"count":v} for k,v in x["causes"].most_common()]
                x["durations"]={k:{"n":len(v),"min_ms":min(v),"p50_ms":percentile(v,.5),"p95_ms":percentile(v,.95),"max_ms":max(v)} for k,v in x["durations"].items()}
                x["exact_identity_count"]=len(x["exact_identities"])
                # Bounded projection: report every hashed key in the recent window,
                # and distinguish key-level attribution from unverified receipts.
                for key,i in list(x["exact_identities"].items()):
                    i["causes"]=[{"key":list(k),"count":v} for k,v in i["causes"].most_common()]
                    size=len(canonical({key:i}))
                    if detail_chars+size>1024*1024:
                        omitted_identities+=1;del x["exact_identities"][key]
                    else:detail_chars+=size
                x["exact_identity_rows_reported"]=len(x["exact_identities"])
            releases.append({"source_sha":s,"source_tree":tr,**g})
        if omitted_identities and stop is None:stop="SCANNER_IDENTITY_OUTPUT_BUDGET"
        return {"status":"OBSERVED" if groups and not bad and not stop else "NO_VERIFICADO","scope":"NEWEST_MAX_128_CYCLES_CURRENT_RELEASE_ONLY_NOT_UNIVERSE_CENSUS","cycles":cycles,"current_cycles":sum(g["cycles"] for g in groups.values()),"other_release_cycles":older,"unverified_cycles":bad,"unverified_reasons":dict(causes),"partial_reason":stop,"newest_rowid":first,"oldest_processed_rowid":boundary,"projected_chars":chars,"omitted_identity_rows":omitted_identities,"latest_eligible":latest_eligible or {"status":"NO_VERIFICADO"},
            "cause_key":["scanner_turn","stage","first_veto","reason","scanner_reason","signal_veto","gate_veto","budget_cause","action"],"releases":releases,"six_clock_scope":"PERSISTED_GATEWAY_MISMATCH_DIAGNOSTIC_ONLY; NO RAW PROVIDER VALUES OR SUCCESSFUL-PAIR CLOCK INFERENCE"}
    row["family_scanner_rca"]=scanner_rca()
    out["days"].append(row)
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
    assert physical["state"]=="DESPLEGADO" and receipt["state"]=="VALIDADO_RUNTIME" and receipt["health"]["orders_guard"]=="BLOCKED"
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
    print("READ_ONLY",result.get("status"),"SCANNER_RECENT_RECEIPT",matches,"real_orders_sent",result.get("real_orders_sent"))
    for d in result.get("days",[]):print("DAY",d["session_date_art"],"scanner",d.get("family_scanner_rca",{}).get("status"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
