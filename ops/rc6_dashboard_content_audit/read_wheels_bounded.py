"""One-shot, three-day retrospective from an exact installed receipt. No market/provider/order calls.
Reuses the existing diagnostic branch's rootless host receipt and SSH contracts.
Outputs only aggregate or allowlisted simulated fields; never raw DB, logs or bodies.
"""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import argparse
import json
import re

ROOT = Path("/opt/porota-trading")

# Host code and SQL must be streamed, not written into production.
OBSERVER = r'''
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import json, os, re, sqlite3, sys, time as clock
from cg_paper_workspace import database_path
from rc6_fund_paper_runtime import validate_native_lifecycle
from bm_exit_supervisor import _iol_reader_proof_error
if not __debug__: raise RuntimeError('ASSERTIONS_DISABLED')

def tag(x):
    if x is None: return None
    return x if isinstance(x,str) and re.fullmatch(r'[A-Z0-9_./+$()&%-]{1,96}',x) else "UNCLASSIFIED"
def iso(x):
    if not x: return None
    t=datetime.fromisoformat(x)
    assert t.tzinfo is not None
    return t.astimezone(timezone.utc).isoformat()
def why_code(x):
    if isinstance(x,str):
        if re.fullmatch("Aprendiendo serie: [0-9]{1,3}/[0-9]{1,3} muestras",x):return "SIGNAL_WARMUP"
        if x=="Score paper debajo del umbral versionado":return "BASELINE_SCORE_THRESHOLD"
        if x=="Todos los portones aprobaron; compra simulada registrada":return "PAPER_SIMULATED_BUY"
        m=re.fullmatch(r"Portón patrimonial/liquidez: (riesgo|caja|profundidad|tope_posicion|exposicion_total) dejó cantidad ejecutable en 0(?:\.0+)?",x)
        if m:return "NO_LOT_"+m[1].upper()
        m=re.fullmatch(r"STRATEGY_NOT_VALIDATED: (FI_[A-Z0-9_]{3,78})",x)
        if m:return m[1]
        if x=="Momentum positivo y friccion admisible":return "MOMENTUM_SPREAD_OK"
    return tag(x)
def num(x):
    if x is None:return None
    y=Decimal(str(x))
    assert y.is_finite() and len(str(y))<=64 and abs(y.adjusted())<=32
    return str(y)
def ident(x):
    return sha256(str(x).encode()).hexdigest()[:24]
def bounded(rows, limit):
    data=list(rows)
    assert len(data)<=limit
    return data
def days_between(a,b):
    assert 0 <= (b-a).days <= 2
    return [a+timedelta(days=n) for n in range((b-a).days+1)]
def published_clock(x):
    return datetime.fromisoformat(x).astimezone(timezone.utc)

assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
os.nice(8)
tz=ZoneInfo("America/Argentina/Buenos_Aires")
requested=days_between(date.fromisoformat(sys.argv[3]),date.fromisoformat(sys.argv[4]))
now=datetime.now(timezone.utc)
assert requested[-1] < now.astimezone(tz).date()
path=database_path()
installed_at=datetime.fromisoformat(sys.argv[5])
assert installed_at.tzinfo is not None
out={"source_sha":sys.argv[1],"source_tree":sys.argv[2],"install_at_utc":installed_at.astimezone(timezone.utc).isoformat(),"days":[],"query_only":True,
     "scope":"HISTORICAL_ACTUAL_NOT_REPLAY"}
def install_relation(at):
    return "AFTER_CURRENT_INSTALL" if published_clock(at)>=installed_at else "BEFORE_CURRENT_INSTALL"
def lineage(sha,tree,status):
    if status=="FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED" and isinstance(sha,str) and isinstance(tree,str) and re.fullmatch("[a-f0-9]{40}",sha) and re.fullmatch("[a-f0-9]{40}",tree):
        return {"sha":sha,"tree":tree,"status":status,
                "matches_observed_runtime":(sha,tree)==tuple(sys.argv[1:3])}
    return {"sha":None,"tree":None,"status":"NO_VERIFICADO"}
def lineage_select(col):
    # SQLite projects only three explicitly allowlisted scalars, not raw features.
    return ",".join("CASE WHEN length("+col+")<=65536 AND json_valid("+col+") THEN json_extract("+col+",'$.performance_lineage."+k+"') END AS "+alias for k,alias in
                   (("git_sha","recorded_sha"),("candidate_tree_sha","recorded_tree"),("source_status","recorded_status")))
with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()[0]==1
    db.execute("BEGIN")
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()) == ("PRODUCTION_PAPER",0)
    now = datetime.now(timezone.utc)
    out["observed_at_utc"]=now.isoformat()
    out["real_orders_sent"]=0
    absolute_deadline=clock.monotonic()+55
    deadline=min(absolute_deadline,clock.monotonic()+4)
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    def part(target,name,fn,seconds=4):
        global deadline
        if sys.argv[6]=="remaining" and name!="scanner":return
        deadline=min(absolute_deadline,clock.monotonic()+seconds)
        if deadline<=clock.monotonic():
            target[name]={"status":"NO_VERIFICADO","reason":"AUDIT_TIME_BOUND"}
            return
        try:
            value=fn()
            json.dumps(value,allow_nan=False)
            target[name]=value
        except Exception as ex:
            target[name]={"status":"NO_VERIFICADO","error":type(ex).__name__,"sqlite_code":getattr(ex,"sqlite_errorname",None)}
    def interval(day):
        return (datetime.combine(day,time(),tz).isoformat(),datetime.combine(day+timedelta(days=1),time(),tz).isoformat())
    for day in requested:
        low,high=interval(day)
        row={"session_date_art":day.isoformat(),"start_utc":iso(low),"end_exclusive_utc":iso(high)}
        def ledger():
            positions=bounded(db.execute("""SELECT symbol,asset_class,settlement,currency,market,paper_id,
             opened_at,closed_at,status,close_reason,net_pnl,entry_cost,exit_cost,"""+lineage_select("features_json")+""" FROM paper_positions
             WHERE source='PRODUCTION_PAPER' AND julianday(opened_at)<julianday(?)
              AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) LIMIT 1001""",(high,low)),1000)
            fills=bounded(db.execute("""SELECT f.id,f.paper_id,f.filled_at,f.side,f.quantity,f.price,f.costs,f.slippage,
             p.symbol,p.asset_class,p.settlement,p.currency,p.market
             FROM paper_fills f JOIN paper_positions p USING(paper_id)
             WHERE f.source='PRODUCTION_PAPER' AND p.source=f.source
             AND julianday(f.filled_at)>=julianday(?) AND julianday(f.filled_at)<julianday(?) ORDER BY f.id LIMIT 2001""",(low,high)),2000)
            summary=defaultdict(lambda:Counter())
            exact=[]
            for p in positions:
                c=summary[(tag(p["asset_class"]),tag(p["currency"]))]
                opened=published_clock(p["opened_at"]).astimezone(tz).date()==day
                closed=p["closed_at"] and published_clock(p["closed_at"]).astimezone(tz).date()==day
                c["opened"]+=int(opened); c["closed"]+=int(bool(closed))
                if closed:
                    net=Decimal(num(p["net_pnl"]))
                    c["wins"]+=int(net>0);c["net"]+=net
                    c["fees"]+=Decimal(num(p["entry_cost"]))+Decimal(num(p["exit_cost"]))
                exact.append({"ref":ident(p["paper_id"]),"key":[tag(p[k]) for k in ("symbol","asset_class","settlement","currency","market")],
                 "opened_at":iso(p["opened_at"]),"closed_at":iso(p["closed_at"]),"close_reason":tag(p["close_reason"]),
                 "entry_install_relation":install_relation(p["opened_at"]),"entry_lineage":lineage(p["recorded_sha"],p["recorded_tree"],p["recorded_status"]),
                 "close_install_relation":install_relation(p["closed_at"]) if p["closed_at"] else None,
                 "current_record_status":tag(p["status"]),"crosses_start":published_clock(p["opened_at"])<published_clock(low),
                 "net":num(p["net_pnl"]) if closed else None})
            records=[{"ref":ident(f["paper_id"]),"side":tag(f["side"]),"key":[tag(f[k]) for k in ("symbol","asset_class","settlement","currency","market")],
                      "filled_at":iso(f["filled_at"]),"install_relation":install_relation(f["filled_at"]),"quantity":num(f["quantity"]),"price":num(f["price"]),
                      "costs":num(f["costs"]),"slippage":num(f["slippage"])} for f in fills]
            futures=bounded(db.execute("""SELECT lifecycle_id,symbol,currency,market,settlement,opened_at,closed_at,status FROM paper_future_positions
              WHERE julianday(opened_at)<julianday(?) AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) LIMIT 257""",(high,low)),256)
            return {"status":"OBSERVED","futures_intervals":[{"ref":ident(x[0]),"symbol":tag(x[1]),"currency":tag(x[2]),"market":tag(x[3]),"settlement":tag(x[4]),
                          "opened_at":iso(x[5]),"closed_at":iso(x[6]),"status_now":tag(x[7])} for x in futures],
                    "summary":[{"family":k[0],"currency":k[1],**{x:num(y) if isinstance(y,Decimal) else y for x,y in c.items()}} for k,c in sorted(summary.items(),key=str)],
              "positions":exact,"fills":records}
        part(row,"ledger",ledger)
        def decisions():
            q="""SELECT id,CASE WHEN length(decision_key)<=512 THEN decision_key ELSE '' END AS decision_key,decided_at,symbol,action,CASE WHEN length(reason)<=512 THEN reason END AS reason,"""+lineage_select("features_json")+""" FROM paper_decisions INDEXED BY {}
             WHERE source='PRODUCTION_PAPER' AND {} AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?) LIMIT {}"""
            holds=Counter();intents=[]
            for idx,selector,limit in (("idx_decision_hold_session","action='HOLD'",25000),("idx_paper_retrospective_intents","action IN ('BUY','SELL')",5000)):
                data=bounded(db.execute(q.format(idx,selector,limit+1),(low,high)),limit)
                for p in data:
                    key=p["decision_key"].split(":",6)
                    family=tag(key[3]) if len(key)>=6 and key[1]==p["symbol"] else "UNCLASSIFIED"
                    # Preserve component, not assume family key order.
                    origin=lineage(p["recorded_sha"],p["recorded_tree"],p["recorded_status"])
                    relation=install_relation(p["decided_at"])
                    code=why_code(p["reason"])
                    if p["action"]=="HOLD":
                        holds[(family,code,origin["sha"],origin["tree"],origin["status"],relation)]+=1;continue
                    g=db.execute("SELECT final_result,reason FROM trade_gate_evaluations WHERE decision_key=? AND symbol=? AND evaluated_at=?",(p["decision_key"],p["symbol"],p["decided_at"])).fetchone()
                    intents.append({"key":[tag(v) for v in key[:6]] if len(key)>=6 and key[1]==p["symbol"] else None,
                      "symbol":tag(p["symbol"]),"at":iso(p["decided_at"]),"action":tag(p["action"]),
                      "reason":code,"recorded_lineage":origin,"install_relation":relation,"result":tag(g[0]) if g else None,"veto":why_code(g[1]) if g else None})
            return {"status":"OBSERVED","hold_by_key_component_and_reason":[{"component":k[0],"reason":k[1],"recorded_sha":k[2],"recorded_tree":k[3],"source_status":k[4],"install_relation":k[5],"count":n} for k,n in sorted(holds.items(),key=str)],"intents":intents}
        part(row,"decisions",decisions,5)
        def opening_and_risk():
            p=db.execute("""SELECT created_at,state,sent_at,CASE WHEN length(body)<2048 THEN body END
             FROM paper_notification_outbox WHERE event_key=? AND kind='SESSION_PHASE'""",("session-phase:OPEN:"+day.isoformat(),)).fetchone()
            match=re.search(r"Admisión PAPER (GO|HOLD) · ([A-Z_0-9]{1,100}) · (\d{2}:\d{2}:\d{2} ART)\.",p[3] or "") if p else None
            risk=bounded(db.execute("SELECT currency,state,baseline_equity,evaluated_at,latched_at FROM paper_daily_risk WHERE day=? LIMIT 17",(day.isoformat(),)),16)
            return {"status":"OBSERVED","opening_notification":dict(created=iso(p[0]),delivery=tag(p[1]),sent=iso(p[2]),gate=list(match.groups()) if match else None) if p else None,
              "risk":[dict(currency=tag(x[0]),state=tag(x[1]),baseline=num(x[2]),evaluated_at=iso(x[3]),latched_at=iso(x[4])) for x in risk]}
        part(row,"opening_risk",opening_and_risk)
        def cycle_coverage():
            # Exact compact receipt fields from bf_production_paper_observer.py:5169-5187.
            # Do not transfer raw detail/outcomes. SQLite projects only this bounded JSON array.
            cols=("$.paper_family_scan.source_sha","$.paper_family_scan.source_tree","$.feasible",
                  "$.paper_family_scan.complete","$.paper_family_scan.hold_reason",
                  "$.paper_family_scan.eligible","$.paper_family_scan.selected","$.paper_family_scan.reads_started",
                  "$.paper_family_scan.fresh_pairs","$.paper_family_scan.scanner_turns",
                  "$.paper_family_scan.fresh_pair_identities","$.active_plan.iol_dispatch_limit",
                  "$.active_plan.active_budget.status","$.active_plan.iol_rest_budget.scanner_batch_limit")
            args=",".join("?" for _ in cols)
            source="substr(detail,instr(detail,'{'))"
            q="""SELECT started_at,finished_at,CASE WHEN instr(detail,'{')>0
                AND length(CAST(detail AS BLOB))<=1048576 AND json_valid("""+source+""")
                THEN json_extract("""+source+","+args+""") END FROM universe_cycle_metrics
                WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) ORDER BY rowid LIMIT 4001"""
            times=defaultdict(list);scope=Counter();releases={};seen=0;projected_chars=0;truncated=False
            for x in db.execute(q,(*cols,low,high)):
                seen+=1;projected_chars+=len(x[2] or "")
                if seen>4000 or projected_chars>8*1024*1024 or clock.monotonic()>deadline:
                    truncated=True;break
                if not x[2] or len(x[2])>32768:
                    scope["DETAIL_UNVERIFIED"]+=1;continue
                sha,tree,feasible,complete,hold,eligible,selected,started,fresh,turns,keys,limit,active_status,wire_limit=json.loads(x[2])
                if not isinstance(sha,str) or not isinstance(tree,str) or not re.fullmatch("[a-f0-9]{40}",sha) or not re.fullmatch("[a-f0-9]{40}",tree):
                    scope["SOURCE_TREE_UNVERIFIED"]+=1;continue
                relation=install_relation(x[0]);group=(sha,tree,relation)
                info=releases.setdefault(group,{"cycles":0,"complete":0,"hold":Counter(),"feasible":Counter(),"families":{},"projection_unverified":0,"last":None})
                info["cycles"]+=1;info["complete"]+=int(complete is True);info["hold"][tag(hold) or "NONE"]+=1
                info["feasible"]["FEASIBLE" if feasible is True else "INFEASIBLE" if feasible is False else "NO_VERIFICADO"]+=1
                scope["MATCH" if [sha,tree]==sys.argv[1:3] else "RECORDED_OTHER_RELEASE"]+=1
                if x[0] and x[1]:times[group].append((published_clock(x[1])-published_clock(x[0])).total_seconds())
                info["last"]={"at":iso(x[0]),"dispatch_limit":limit if type(limit)is int else None,"active_budget_status":tag(active_status),
                              "scanner_batch_limit":wire_limit if type(wire_limit)is int else None}
                if not all(isinstance(v,dict) for v in (selected,started,fresh,turns)):
                    info["projection_unverified"]+=1;continue
                clean=True
                for raw_family in set(selected)|set(started)|set(fresh)|set(turns):
                    family=tag(raw_family);a,b,c=selected.get(raw_family,0),started.get(raw_family,0),fresh.get(raw_family,0);ts=turns.get(raw_family,{})
                    if family is None or not isinstance(ts,dict) or not all(type(n)is int and n>=0 for n in (a,b,c,*ts.values())) or not 0<=ts.get("ENTRY_EVALUATION",0)<=c<=b<=a:
                        clean=False;continue
                    f=info["families"].setdefault(family,{"selected":0,"reads_started":0,"fresh_pairs":0,"turns":Counter(),"distinct_fresh_keys":set(),"eligible_min":None,"eligible_max":None})
                    f["selected"]+=a;f["reads_started"]+=b;f["fresh_pairs"]+=c
                    for code,n in ts.items():f["turns"][tag(code) or "UNCLASSIFIED"]+=n
                    e=eligible.get(raw_family) if isinstance(eligible,dict) else None
                    if type(e)is int and e>=0:
                        f["eligible_min"]=e if f["eligible_min"] is None else min(e,f["eligible_min"])
                        f["eligible_max"]=e if f["eligible_max"] is None else max(e,f["eligible_max"])
                if not clean: info["projection_unverified"]+=1
                if isinstance(keys,list) and len(keys)<=500:
                    for key in keys:
                        if isinstance(key,list) and len(key)==5 and all(isinstance(v,str) and tag(v)!="UNCLASSIFIED" for v in key) and key[1] in info["families"]:
                            info["families"][key[1]]["distinct_fresh_keys"].add(tuple(key))
            output=[]
            for group,info in sorted(releases.items()):
                ts=sorted(times[group])
                for f in info["families"].values():f["distinct_fresh_keys"]=len(f["distinct_fresh_keys"])
                output.append({"sha":group[0],"tree":group[1],"install_relation":group[2],**info,
                               "seconds_p95":ts[min(len(ts)-1,int(len(ts)*.95))] if ts else None})
            return {"status":"NO_VERIFICADO" if truncated else "OBSERVED","rows_sampled":seen,"truncated":truncated,
                    "projected_chars":projected_chars,"source_scope":scope,"by_recorded_release":output,
                    "count_scope":"REPEATED_TURNS_NOT_DISTINCT_EXCEPT_DISTINCT_FRESH_KEYS"}
        part(row,"scanner",cycle_coverage,5)
        def native_events():
            data=bounded(db.execute("""SELECT l.instrument,l.currency,e.lifecycle_id,e.to_state,e.amount,e.occurred_at
             FROM paper_family_lifecycle_events e JOIN paper_family_lifecycle l USING(lifecycle_id)
             WHERE e.family='FCI' AND julianday(e.occurred_at)>=julianday(?) AND julianday(e.occurred_at)<julianday(?) ORDER BY e.rowid LIMIT 257""",(low,high)),256)
            before=bounded(db.execute("""SELECT e.lifecycle_id,e.to_state,e.amount,e.occurred_at FROM paper_family_lifecycle_events e
             WHERE e.family='FCI' AND julianday(e.occurred_at)<julianday(?) ORDER BY julianday(e.occurred_at),e.rowid LIMIT 2049""",(low,)),2048)
            states={};cash=defaultdict(Decimal)
            for k,st,amt,_ in before:
                states[k]=st;cash[k]+=Decimal(num(amt))
            return {"status":"OBSERVED","active_at_start":[{"ref":ident(k),"state":tag(st),"cash_effect":num(cash[k])} for k,st in sorted(states.items()) if st!="REDEEMED"],
                    "events":[{"symbol":tag(x[0]),"currency":tag(x[1]),"ref":ident(x[2]),"state":tag(x[3]),"amount":num(x[4]),"at":iso(x[5])} for x in data]}
        part(row,"fund_events",native_events)
        out["days"].append(row)
    def current_funds():
        rows=bounded(db.execute("SELECT lifecycle_id,instrument,state,currency FROM paper_family_lifecycle WHERE family='FCI' ORDER BY lifecycle_id LIMIT 257"),256)
        current=[]
        for key,sym,st,cur in rows:
            events=bounded(db.execute("SELECT to_state,amount,occurred_at FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT 257",(key,)),256)
            assert events and events[-1][0]==st
            valid=validate_native_lifecycle(db,key,now)
            assert valid["state"]==st and valid["entry"]["symbol"]==sym
            pays=sum(e[0]=="REDEEMED" for e in events)
            assert pays==int(st=="REDEEMED")
            current.append({"ref":ident(key),"symbol":tag(sym),"currency":tag(cur),"state":tag(st),"principal":num(valid["paid"]),
              "credits":pays,"realized":num(valid["realized"]) if pays else None,"events":len(events)})
        return {"status":"OBSERVED","lifecycle":current}
    part(out,"funds_current",current_funds)
    def exits():
        p=db.execute("SELECT heartbeat_at,state,detail FROM paper_exit_reader_state WHERE id=1").fetchone()
        if p is None:return {"status":"NO_VERIFICADO","reason":"EXIT_STATE_ABSENT"}
        proof=_iol_reader_proof_error(db,SimpleNamespace(path=path),p[2] or "",now)
        sup=db.execute("SELECT heartbeat_at,state FROM paper_supervisor_state WHERE id=1").fetchone()
        return {"status":"OBSERVED","reader":{"at":iso(p[0]),"state":tag(p[1]),"proof":tag(proof or "OK")},"supervisor":{"at":iso(sup[0]),"state":tag(sup[1])} if sup else None,
                "open_by_family":{f:db.execute("SELECT count(*) FROM "+t+" WHERE status=?",(s,)).fetchone()[0] for f,t,s in (("spot","paper_positions","OPEN"),("future","paper_future_positions","ACTIVE"),("caucion","paper_cauciones","OPEN"))}}
    part(out,"exit_current",exits)
    def current_marks():
        data=bounded(db.execute("""SELECT currency,measured_at,cash,pending_proceeds,exposure,equity FROM paper_equity_by_currency
          WHERE id IN (SELECT MAX(id) FROM paper_equity_by_currency GROUP BY currency) LIMIT 17"""),16)
        return {"status":"OBSERVED","by_currency":[{"currency":tag(x[0]),"at":iso(x[1]),"cash":num(x[2]),"pending":num(x[3]),"exposure":num(x[4]),"equity":num(x[5])} for x in data]}
    part(out,"marks_current",current_marks)
    deadline=clock.monotonic()+1
    assert db.total_changes==0 and db.in_transaction and tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    print(json.dumps(out,allow_nan=False,separators=(",",":")))
'''
def host():
    """This function runs streamed under rootless host identity; no host write."""
    import os, pwd, subprocess, sys, time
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
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host,PREOPEN,PREOPEN_T10_FILE,PREOPEN_T10_COORDINATES
    from scripts.porota_rootless_host import read_regular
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
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,LOW,HIGH,INSTALLED,MODE,timeout=65)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True
    # Reuse scheduler evidence discipline of read_wheel_now.py; keep only schema-tagged, allowlisted fields.
    def tag(x):
        return x if isinstance(x,str) and re.fullmatch(r'[-A-Za-z_0-9:.+]{1,110}',x) else x if type(x) in (int,bool) else None
    sched={}
    try:
        p=user.state/PREOPEN_T10_FILE
        val=json.loads(read_regular(p,8192))
        sched["latest_t10"]={k:tag(val.get(k)) for k in ("state","phase","session_date_ar","started_at","generated_at","exit_code","admission_result")}
        sched["matches_current"]={k:state.get(k)==val.get(k) for k in PREOPEN_T10_COORDINATES}
    except Exception as ex:sched["latest_t10"]={"status":"NO_VERIFICADO","error":type(ex).__name__}
    units=(PREOPEN,"porota-iol-oauth-health-rc6.service","porota-snapshot-postclose-rc6.service","porota-candle-integrity-rc6.service","porota-local-eod-history-rc6.service","porota-runtime-evidence-rc6.service")
    report=[]
    if MODE=="remaining": units=("porota-iol-oauth-health-rc6.service","porota-local-eod-history-rc6.service","porota-runtime-evidence-rc6.service")
    journal_deadline=time.monotonic()+35
    for unit in units:
        session=date.fromisoformat(LOW)
        while session<=date.fromisoformat(HIGH):
            # Project only schema-tagged job receipts, separately per day.
            low=session.isoformat();high=(session+timedelta(days=1)).isoformat()
            session+=timedelta(days=1)
            try:
                remain=journal_deadline-time.monotonic()
                if remain<=0:raise ValueError("JOURNAL_TIME_BOUND")
                tz=ZoneInfo("America/Argentina/Buenos_Aires")
                art=lambda day:datetime.fromisoformat(day+"T00:00:00").replace(tzinfo=tz).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                r=subprocess.run(["/usr/bin/journalctl","--no-pager","-o","json","--since",art(low),"--until",art(high),"--unit="+unit,
                                  "--grep=porota\\.rootless\\.job\\.v1","-n","361"],cwd="/",env=user.environment(),capture_output=True,text=True,timeout=min(4,remain))
                if r.returncode or len(r.stdout)>2*1024*1024:raise ValueError("JOURNAL_BOUND")
                records=[]
                for line in r.stdout.splitlines():
                    try:
                        outer=json.loads(line);d=json.loads(outer.get("MESSAGE",""))
                        if d.get("schema")!="porota.rootless.job.v1" or d.get("unit")!=unit: continue
                        rec={k:tag(d.get(k)) for k in ("unit","state","real_orders_sent","exit_code","failure_signature","reason","phase")}
                        rec["at"]=datetime.fromtimestamp(int(outer["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
                        if not low<=datetime.fromisoformat(rec["at"]).astimezone(tz).date().isoformat()<high:continue
                        rec["matches_release"]=d.get("source_sha")==SOURCE and d.get("image_id")==IMAGE
                        records.append(rec)
                    except (ValueError,KeyError,AttributeError,TypeError):continue
                report.append({"unit":unit,"day_art":low,"status":"OBSERVED","sampled":len(r.stdout.splitlines()),"truncated_possible":len(r.stdout.splitlines())>=361,"records":records})
            except Exception as ex:report.append({"unit":unit,"day_art":low,"status":"NO_VERIFICADO","error":type(ex).__name__})
    sched["journal"]=report
    output["scheduler"]=sched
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
    parser.add_argument("--mode",choices=("all","remaining"),default="all")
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
    text+=f"\nLOW={args.from_day.isoformat()!r}\nHIGH={args.through_day.isoformat()!r}\nINSTALLED={installed!r}\nMODE={args.mode!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    if result.get("status")=="OBSERVED" and args.mode=="all":
        day16=next((d for d in result["days"] if d["session_date_art"]=="2026-12-16"),None)
        if day16 and day16["ledger"].get("status")=="OBSERVED":
            from decimal import Decimal
            facts=day16["ledger"];summary=facts["summary"]
            observed={"fills":len(facts["fills"]),"closed":sum(c.get("closed",0) for c in summary),
                      "net_ars":str(sum((Decimal(c.get("net","0")) for c in summary if c["currency"]=="ARS"),Decimal(0)))}
            expected16={"fills":78,"closed":39,"net_ars":"-2380.602940"}
            matches=observed["fills"]==expected16["fills"] and observed["closed"]==expected16["closed"] and Decimal(observed["net_ars"])==Decimal(expected16["net_ars"])
            result["historical_baseline_check"]={"source":"1093#issuecomment-7784142711","scope":"PAPER_SPOT_EXCLUDING_FCI","expected":expected16,"observed":observed,"matches":matches}
    result["probe_mode"]=args.mode
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"days",len(result.get("days",[])),"real_orders_sent",result.get("real_orders_sent"))
    if result.get("status")=="OBSERVED":
        for day in result["days"]:
            print("SESSION",day["session_date_art"],"ledger",day.get("ledger",{}).get("status","NOT_REQUESTED"),"decisions",day.get("decisions",{}).get("status","NOT_REQUESTED"),"scanner",day.get("scanner",{}).get("status"))
    incomplete=[]
    if result.get("status")=="OBSERVED":
        for day in result["days"]:
            incomplete.extend(day["session_date_art"]+"/"+k for k in (("ledger","decisions","opening_risk","scanner","fund_events") if args.mode=="all" else ("scanner",)) if day.get(k,{}).get("status")!="OBSERVED")
        if args.mode=="all":incomplete.extend(k for k in ("funds_current","exit_current","marks_current") if result.get(k,{}).get("status")!="OBSERVED")
        incomplete.extend("journal/"+j["unit"] for j in result["scheduler"]["journal"] if j["status"]!="OBSERVED" or j.get("truncated_possible"))
        if (result.get("historical_baseline_check") or {}).get("matches") is False:incomplete.append("16HISTORICAL_BASELINE_MISMATCH")
        if incomplete:print("PARTIAL",",".join(incomplete))
    return int(result.get("status")!="OBSERVED" or result.get("real_orders_sent")!=0 or bool(incomplete))

if __name__=="__main__":
    raise SystemExit(main())
