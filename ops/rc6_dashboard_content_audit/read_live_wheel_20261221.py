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
out={"scope":"LIVE_WHEEL_20261221_ART_READ_ONLY","phase":mode,"source_sha":sys.argv[1],"source_tree":sys.argv[2],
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
    for n in range(1):
        day=now.astimezone(tz).date()
        assert day==date(2026,12,21)
        low=datetime.combine(day,time(),tz).isoformat();high=datetime.combine(day+timedelta(days=1),time(),tz).isoformat()
        row={"session_date_art":day.isoformat(),"start_utc":iso(low),"end_exclusive_utc":iso(high)}
        def ledger():
            ps=limited(db.execute("""SELECT symbol,asset_class,settlement,currency,market,paper_id,opened_at,closed_at,status,close_reason,net_pnl,entry_cost,exit_cost,"""+
              project("features_json",("$.performance_lineage.git_sha","$.performance_lineage.candidate_tree_sha","$.performance_lineage.source_status"))+
              """ FROM paper_positions WHERE source='PRODUCTION_PAPER' AND julianday(opened_at)<julianday(?) AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) LIMIT 1001""",(high,low)),1000)
            fs=limited(db.execute("""SELECT f.paper_id,f.filled_at,f.side,f.quantity,f.price,f.costs,f.slippage,p.symbol,p.asset_class,p.settlement,p.currency,p.market
              FROM paper_fills f JOIN paper_positions p USING(paper_id) WHERE f.source='PRODUCTION_PAPER' AND p.source=f.source
              AND julianday(f.filled_at)>=julianday(?) AND julianday(f.filled_at)<julianday(?) LIMIT 2001""",(low,high)),2000)
            positions=[];fills=[];summary=defaultdict(Counter);lineages=Counter();quantities=defaultdict(lambda:defaultdict(Decimal));costs=defaultdict(Decimal)
            for p in ps:
                c=summary[(tag(p["asset_class"]),tag(p["currency"]))]
                opened=datetime.fromisoformat(p["opened_at"]).astimezone(tz).date()==day
                closed=bool(p["closed_at"] and datetime.fromisoformat(p["closed_at"]).astimezone(tz).date()==day)
                c["opened"]+=int(opened);c["closed"]+=int(closed)
                if closed:
                    net=Decimal(num(p["net_pnl"]));c["wins"]+=int(net>0);c["net"]+=net;c["fees"]+=Decimal(num(p["entry_cost"]))+Decimal(num(p["exit_cost"]))
                s,tr,proof=p[-3],p[-2],p[-1]
                ok=bool(sha(s) and sha(tr) and proof=="FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED")
                lineages[(s if ok else None,tr if ok else None)]+=1
                positions.append({"ref":ident(p["paper_id"]),"key":[tag(p[k]) for k in ("symbol","asset_class","settlement","currency","market")],
                    "opened_at":iso(p["opened_at"]),"closed_at":iso(p["closed_at"]),"close_reason":tag(p["close_reason"]),"current_record_status":tag(p["status"]),
                    "crosses_start":datetime.fromisoformat(p["opened_at"])<datetime.fromisoformat(low),"net":num(p["net_pnl"]) if closed else None,
                    "entry_sha":s if ok else None,"entry_tree":tr if ok else None,"entry_source_status":proof if ok else "NO_VERIFICADO"})
            for f in fs:
                ref=ident(f["paper_id"]);side=tag(f["side"])
                fills.append({"ref":ref,"side":side,"key":[tag(f[k]) for k in ("symbol","asset_class","settlement","currency","market")],
                    "filled_at":iso(f["filled_at"]),"quantity":num(f["quantity"]),"price":num(f["price"]),"costs":num(f["costs"]),"slippage":num(f["slippage"])})
                quantities[ref][side]+=Decimal(num(f["quantity"]));costs[ref]+=Decimal(num(f["costs"]))
            # Exact fill conservation and financial fee reconciliation over each historical closed position.
            assert len(positions)==len({p["ref"] for p in positions})
            for p in ps:
                ref=ident(p["paper_id"])
                if p["closed_at"] and datetime.fromisoformat(p["closed_at"]).astimezone(tz).date()==day and datetime.fromisoformat(p["opened_at"]).astimezone(tz).date()==day:
                    q=quantities[ref];assert set(q)=={"BUY_SIMULATED","SELL_SIMULATED"} and q["BUY_SIMULATED"]==q["SELL_SIMULATED"]>0
                    assert costs[ref]==Decimal(num(p["entry_cost"]))+Decimal(num(p["exit_cost"]))
            sums=[{"family":k[0],"currency":k[1],**{x:num(y) if isinstance(y,Decimal) else y for x,y in c.items()}} for k,c in sorted(summary.items(),key=str)]
            for r in sums:
                r.setdefault("net","0");r.setdefault("fees","0");r.setdefault("wins",0)
            census={"positions":len(positions),"closed":sum(r["closed"] for r in sums),"wins":sum(r["wins"] for r in sums),"fills":len(fills),
                "net":str(sum(Decimal(r["net"]) for r in sums)),"fees":str(sum(Decimal(r["fees"]) for r in sums)),
                "fills_digest":digest(fills),"positions_digest":digest(positions),"summary_digest":digest(sums)}
            return {"status":"OBSERVED","census":census,"summary":sums,"historical_entry_lineages":[{"source_sha":s,"source_tree":tr,"positions":c} for (s,tr),c in lineages.items()],
                    "closed_quantities_and_fees_reconciled":True}
        part(row,"ledger",ledger,3)
        def causal():
            # Only historical BUY intents and their gate evidence; never raw reader_detail/payload.
            paths=tuple("$.exit_admission."+k for k in ("evaluated_at","reason","locked","supervisor_state","supervisor_heartbeat_at","supervisor_age_us","reader_state","reader_heartbeat_at","reader_age_us"))
            query="""SELECT d.decided_at,d.decision_key,g.final_result,g.reason,"""+project("g.detail_json",paths)+"""
                 FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents LEFT JOIN trade_gate_evaluations g ON d.decision_key=g.decision_key
                 WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND d.action='BUY'
                 AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?) LIMIT 1001"""
            counts=Counter();exit_counts=Counter();proof=[];total=0
            def age(v):return v if type(v)is int and abs(v)<=366*86400*1000000 else None
            for t,key,result,reason,ev,why,locked,sstate,sat,sage,rstate,rat,rage in limited(db.execute(query,(low,high)),1000):
                total+=1
                parts=key.split(":",6)
                family=tag(parts[2]) if len(parts)>=6 else "UNCLASSIFIED"
                counts[(family,tag(result),tag(reason))]+=1
                if ev is None:continue
                exit_counts[(family,tag(why),locked==1,tag(sstate),tag(rstate))]+=1
                if tag(why)!="READY" or tag(result)=="OPENED_SIMULATED":
                    proof.append({"ref":ident(key),"at":iso(t),"family":family,"result":tag(result),"exit_at":iso(ev),"exit_reason":tag(why),"locked":locked==1,
                       "supervisor_state":tag(sstate),"supervisor_at":iso(sat),"supervisor_age_us":age(sage),"reader_state":tag(rstate),"reader_at":iso(rat),"reader_age_us":age(rage)})
            return {"status":"OBSERVED","scope":"PERSISTED_BUY_INTENT_GATE_JSON_ONLY_NO_HISTORICAL_FABRICATION","buy_intents":total,
               "gate_counts":[{"key":list(k),"count":n} for k,n in counts.most_common()],
               "exit_receipt_counts":[{"key":list(k),"count":n} for k,n in exit_counts.most_common()],
               "clock_receipts_count":len(proof),"missing_exit_receipt":total-sum(exit_counts.values())}
        part(row,"causal_buy_gate",causal,4)
        def scanner_rca():
            # SQL extracts only family, stable stage/reason and six native clocks.
            # The historical raw cycle JSON and provider bodies never leave SQLite.
            fams=("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES")
            names=("before_trade_at","before_received_at","after_trade_at","after_received_at","quote_started_at","quote_received_at")
            fields=("request[1]","stage","reason","first_veto","scanner_reason","signal_veto","gate_veto","budget_cause","scanner_turn","action","read_started","fresh_pair")
            paths=list(fields)+["source_evidence."+n for n in names]
            packed=",".join("json_extract(j.value,'$."+p+"')" for p in paths)
            source="substr(detail,instr(detail,'{'))"
            q="""WITH cycles AS (
                 SELECT started_at,CASE WHEN instr(detail,'{')>0 AND length(CAST(detail AS BLOB))<=1048576 AND json_valid("""+source+""") THEN """+source+""" END AS data
                 FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) ORDER BY rowid LIMIT 4001
               ) SELECT started_at,json_extract(data,'$.paper_family_scan.source_sha'),json_extract(data,'$.paper_family_scan.source_tree'),
                   json_extract(data,'$.paper_family_scan.selected'),json_type(data,'$.paper_family_scan.outcomes'),
                   (SELECT json_group_array(json_array("""+packed+""")) FROM json_each(data,'$.paper_family_scan.outcomes') j) FROM cycles"""
            groups={};bad=0;cycles=0;chars=0
            def percentile(vals,q):return sorted(vals)[min(len(vals)-1,int((len(vals)-1)*q))] if vals else None
            for t,s,tr,selected,otype,raw in db.execute(q,(low,high)):
                cycles+=1;chars+=len(raw or "")
                assert cycles<=4000 and chars<=6*1024*1024 and clock.monotonic()<deadline
                if not sha(s) or not sha(tr) or not selected or otype!="array":bad+=1;continue
                planned=json.loads(selected);rows=json.loads(raw)
                assert isinstance(planned,dict) and len(rows)<=128 and all(len(r)==len(paths) for r in rows)
                actual=Counter(r[0] for r in rows)
                if dict(actual)!={f:n for f,n in planned.items() if n}:bad+=1
                g=groups.setdefault((s,tr),{"cycles":0,"families":{}})
                g["cycles"]+=1
                for f,stage,reason,first,sc,signal,gate,budget,turn,action,started,fresh,*clocks in rows:
                    assert f in fams
                    x=g["families"].setdefault(f,{"selected":0,"reads":0,"fresh":0,"causes":Counter(),"clock_receipts":Counter(),"field_coverage":Counter(),"durations":defaultdict(list),"samples":{}})
                    x["selected"]+=1;x["reads"]+=int(started==1);x["fresh"]+=int(fresh==1)
                    x["causes"][(tag(turn),tag(stage),tag(first),tag(reason),tag(sc),tag(signal),tag(gate),tag(budget),tag(action))]+=1
                    if reason!="IOL_TRADE_QUOTE_MISMATCH":continue
                    x["clock_receipts"]["mismatch_total"]+=1
                    val={}
                    for name,raw_clock in zip(names,clocks):
                        if raw_clock:
                            try:val[name]=iso(raw_clock)
                            except (TypeError,ValueError,AssertionError):x["clock_receipts"]["invalid_clock"]+=1
                    for key in val:x["field_coverage"][key]+=1
                    label="all_six" if len(val)==6 else "partial" if val else "absent"
                    x["clock_receipts"][label]+=1
                    if val and label not in x["samples"]:x["samples"][label]={"cycle_at":iso(t),"clocks":val}
                    def delta(a,b):
                        return round((datetime.fromisoformat(val[a])-datetime.fromisoformat(val[b])).total_seconds()*1000,3)
                    for name,a,b in (("rest_roundtrip_ms","quote_received_at","quote_started_at"),("before_ws_transport_ms","before_received_at","before_trade_at"),("after_ws_transport_ms","after_received_at","after_trade_at"),("after_receipt_minus_rest_start_ms","after_received_at","quote_started_at"),("after_trade_minus_before_trade_ms","after_trade_at","before_trade_at")):
                        if a in val and b in val:x["durations"][name].append(delta(a,b))
                    if len(val)==6:
                        if val["before_received_at"]<=val["quote_started_at"]<val["after_received_at"]<=val["quote_received_at"] and val["before_trade_at"]<val["after_trade_at"]:
                            x["clock_receipts"]["trade_crossed_rest_window"]+=1
            releases=[]
            for (s,tr),g in groups.items():
                for x in g["families"].values():
                    x["causes"]=[{"key":list(k),"count":n} for k,n in x["causes"].most_common()]
                    x["durations"]={k:{"n":len(v),"min_ms":min(v),"p50_ms":percentile(v,.5),"p95_ms":percentile(v,.95),"max_ms":max(v)} for k,v in x["durations"].items()}
                releases.append({"source_sha":s,"source_tree":tr,**g})
            return {"status":"OBSERVED" if cycles and not bad else "NO_VERIFICADO","cycles":cycles,"unverified_cycles":bad,
                "cause_key":["scanner_turn","stage","first_veto","reason","scanner_reason","signal_veto","gate_veto","budget_cause","action"],
                "releases":releases,"six_clock_scope":"PERSISTED_GATEWAY_MISMATCH_DIAGNOSTIC_ONLY; NO RAW PROVIDER VALUES OR SUCCESSFUL-PAIR CLOCK INFERENCE"}
        part(row,"family_scanner_rca",scanner_rca,9)
        def independent_rca():
            attempts=[];request="paper-caucion-cash-sweep:"+day.isoformat()+":ARS:v1"
            for t,st,code,reject in limited(db.execute("""SELECT evaluated_at,status,code,CASE WHEN length(result_json)<=65536 AND json_valid(result_json) THEN json_extract(result_json,'$.offer_rejections') END
              FROM paper_caucion_cash_sweep_attempts WHERE request_id=? AND julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?) LIMIT 513""",(request,low,high)),512):
                vals=json.loads(reject) if reject else []
                assert isinstance(vals,list) and len(vals)<=32
                attempts.append({"at":iso(t),"state":tag(st),"code":tag(code),"offer_rejections":[tag(v) for v in vals]})
            future=Counter();ticks=Counter()
            for t,st,contracts in limited(db.execute("""SELECT event_at,CASE WHEN length(detail)<=8192 AND json_valid(detail) THEN json_extract(detail,'$.state') END,
                CASE WHEN length(detail)<=8192 AND json_valid(detail) THEN json_extract(detail,'$.observed_contracts') END
                FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE source='PRODUCTION_PAPER' AND event_type='A3_FUTURES_PAPER_SOURCE'
                AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) LIMIT 513""",(low,high)),512):
                members=json.loads(contracts) if contracts else []
                assert isinstance(members,list) and len(members)<=3
                future[(tag(st),len(members))]+=1
            for t,st,code,cut,release in limited(db.execute("""SELECT event_at,CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.state') END,
               CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.code') END,
               CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.truncated_instruments') END,
               CASE WHEN length(detail)<=1048576 AND json_valid(detail) THEN json_extract(detail,'$.release.source_sha') END
               FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE source='PRODUCTION_PAPER' AND event_type='FCI_PAPER_TICK'
               AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) LIMIT 513""",(low,high)),512):
                ticks[(tag(st),tag(code),cut if type(cut)is int else 0,sha(release))]+=1
            future_holds=Counter()
            for t,key,reason,ev,reader,sup in limited(db.execute("""SELECT decided_at,decision_key,reason,"""+project("features_json",("$.exit_admission.evaluated_at","$.exit_admission.reader_state","$.exit_admission.supervisor_state"))+"""
              FROM paper_decisions INDEXED BY idx_decision_hold_session WHERE source='PRODUCTION_PAPER' AND action='HOLD'
              AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?) AND instr(decision_key,':FUTUROS:')>0 LIMIT 2049""",(low,high)),2048):
                future_holds[(tag(reason),tag(reader),tag(sup),bool(ev))]+=1
            # Day's immutable FCI cash movements and state at both boundaries from one compact read.
            events=limited(db.execute("""SELECT lifecycle_id,from_state,to_state,amount,occurred_at FROM paper_family_lifecycle_events
               WHERE family='FCI' AND julianday(occurred_at)<julianday(?) ORDER BY julianday(occurred_at),rowid LIMIT 2049""",(high,)),2048)
            before={};after={};movements=[];cash=Decimal(0)
            for k,fr,to,amount,t in events:
                ident_key=ident(k);after[ident_key]=tag(to)
                if datetime.fromisoformat(t)<datetime.fromisoformat(low):before[ident_key]=tag(to)
                else:
                    cash+=Decimal(num(amount));movements.append({"ref":ident_key,"from_state":tag(fr),"to_state":tag(to),"cash_effect":num(amount),"at":iso(t)})
            return {"status":"OBSERVED","caucion":{"attempts":sorted(attempts,key=lambda v:v["at"]),"attempt_scope":"DISTINCT_RESULT_DIGESTS",
               "per_tenor_for_past_wheel":"NO_VERIFICADO_FROM_ATTEMPT_TABLE","allocations":db.execute("SELECT count(*) FROM paper_caucion_allocations WHERE request_id=?",(request,)).fetchone()[0],
               "crossing_positions":db.execute("SELECT count(*) FROM paper_cauciones WHERE julianday(opened_at)<julianday(?) AND (settled_at IS NULL OR julianday(settled_at)>=julianday(?))",(high,low)).fetchone()[0]},
               "futures":{"source_transition_counts":[{"key":list(k),"count":n} for k,n in future.most_common()],"scope":"TRANSITIONS_NOT_CONTINUOUS_READINESS",
                   "hold_counts":[{"key":list(k),"count":n} for k,n in future_holds.most_common()]},
               "fci":{"tick_counts":[{"key":list(k),"count":n} for k,n in ticks.most_common()],"active_start":sum(v!="REDEEMED" for v in before.values()),
               "active_end":sum(v!="REDEEMED" for v in after.values()),"cash_movement_count":len(movements),"net_cash_effect":num(cash)}}
        part(row,"independent_family_rca",independent_rca,3)
        out["days"].append(row)
    def guard():
        # Capture actual installed broker configuration without constructing a broker,
        # opening a provider session, initializing tables, or performing a candidate trade.
        from unittest.mock import patch
        import bv_paper_runtime as runtime
        from be_paper_engine import PaperBroker
        from bw_daily_risk import DailyRisk
        from bs_instrument_contracts import register_exact_time_sql
        from de_concurrent_risk_capacity_hf6 import emergency_position_guard
        with patch.object(runtime,"PaperBroker",lambda store,**kwargs:kwargs):
            params=runtime.broker_from_environment(None)
            scalable=runtime.broker_from_environment(None,risk_pct="0.0005")
        assert params["emergency_reference_risk_pct"]==scalable["emergency_reference_risk_pct"]
        def model(kwargs):
            stub=SimpleNamespace(store=None,risk_pct=Decimal(kwargs["risk_pct"]),emergency_reference_risk_pct=kwargs["emergency_reference_risk_pct"])
            stub.daily_risk=DailyRisk(stub,kwargs["daily_loss_pct"],soft_limit_pct=kwargs["daily_soft_stop_pct"])
            return stub
        b=model(params);s=model(scalable)
        cap,source=PaperBroker._emergency_position_cap(b)
        assert (cap,source)==PaperBroker._emergency_position_cap(s)
        assert emergency_position_guard(max(0,cap-1),emergency_cap=cap)=="" and emergency_position_guard(cap,emergency_cap=cap)=="EMERGENCY_POSITION_CAP"
        register_exact_time_sql(db)
        funds=PaperBroker._admission_fund_count(b,now,connection=db)
        spots=db.execute("SELECT count(*) FROM paper_positions WHERE status='OPEN'").fetchone()[0]
        futures=db.execute("SELECT count(*) FROM paper_future_positions WHERE status='ACTIVE'").fetchone()[0]
        fci_current=db.execute("SELECT count(*) FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'").fetchone()[0]
        assert funds==fci_current
        total=spots+futures+funds
        return {"status":"OBSERVED","cap":cap,"cap_source":source,"reference_risk_fraction":num(params["emergency_reference_risk_pct"]),
            "daily_soft_limit_pct":num(b.daily_risk.soft_limit_pct),"global_same_for_strategy_risk_override":True,
            "current_spot_count":spots,"current_future_count":futures,"current_fci_count":funds,"global_count":total,
            "current_guard_result":emergency_position_guard(total,emergency_cap=cap) or "CAP_NOT_REACHED",
            "synthetic_boundary":{"at_cap_minus_one":"NOT_BLOCKED_BY_CAP","at_cap":"EMERGENCY_POSITION_CAP"},
            "scope":"INSTALLED_CAP_FUNCTION_AND_CURRENT_OPEN_LEDGER_COUNT_NOT_TRADE_ADMISSION_NOT_HISTORICAL_REPLAY"}
    if mode=="postdeploy":part(out,"installed_cap_guard",guard,8)
    else:out["installed_cap_guard"]={"status":"NOT_REQUESTED_BASELINE_DIAGNOSTIC","scope":"NEW_GUARD_NOT_INSTALLED_ON_BASELINE"}
    def latest_caucion():
        # Same root as installed FCI consumer and observer. An explicitly
        # configured root is authoritative; never search a legacy path.
        root=Path(os.getenv("POROTA_IOL_SHADOW_ROOT",database_path().parent.parent/"market"))
        path=root/"iol_family_reference_latest.json"
        basis="CONFIGURED_ROOT" if "POROTA_IOL_SHADOW_ROOT" in os.environ else "DATABASE_SIBLING_MARKET"
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as source:
            pre=os.fstat(source.fileno())
            assert stat.S_ISREG(pre.st_mode) and pre.st_nlink==1 and 0<pre.st_size<=8*1024*1024
            raw=source.read(pre.st_size+1)
            post=os.fstat(source.fileno())
            assert len(raw)==pre.st_size and (pre.st_ino,pre.st_mtime_ns,pre.st_size)==(post.st_ino,post.st_mtime_ns,post.st_size)
        payload=json.loads(raw)
        assert (payload["schema"],payload["source"],payload["decision_effect"])==("rc6-iol-family-reference-v1","IOL_REST","OBSERVE_ONLY")
        assert payload["real_money_authorized"] is False
        receipt=payload["caucion_observations"]["ARS"]
        assert receipt["currency"]=="ARS" and receipt["side"]=="COLOCADORA" and receipt["entry_authority"] is False
        terms=receipt["terms"];assert isinstance(terms,list) and len(terms)<=64
        from rc6_iol_market_gateway import _valid_repo_comparison
        sanitized=[]
        for r in terms:
            days=r["term_days"];assert type(days)is int and 1<=days<=366
            x={"term_days":days,"status":tag(r.get("status")),"checked_at":iso(r.get("checked_at")),"read_reason":tag(r.get("read_reason")),
               "book_reason":tag(r.get("book_reason")),"resolution":tag(r.get("first_level_resolution")),"bid":r.get("bid") if type(r.get("bid"))is bool else None,
               "ask":r.get("ask") if type(r.get("ask"))is bool else None}
            c=r.get("first_level_comparison")
            if c is not None:
                assert _valid_repo_comparison(c)
                x["comparison"]={k:c[k] for k in ("rows","bid_count","ask_count","bid_diff","ask_diff")}
            sanitized.append(x)
        stamp=iso(receipt["cycle_at"])
        return {"status":"OBSERVED","cycle_at":stamp,"session_date_art":datetime.fromisoformat(stamp).astimezone(tz).date().isoformat(),
                "source_status":tag(receipt.get("status")),"failure":tag(receipt.get("failure")),"terms":sanitized,
                "scope":"LATEST_OVERWRITABLE_CACHE_NOT_ALL_HISTORICAL_ATTEMPTS","entry_authority":False,"reference_path_basis":basis}
    part(out,"caucion_latest_per_tenor",latest_caucion,2)
    def fci_current():
        from rc6_fund_paper_runtime import validate_native_lifecycle
        rows=limited(db.execute("SELECT lifecycle_id,instrument,currency,state FROM paper_family_lifecycle WHERE family='FCI' LIMIT 257"),256)
        result=[]
        for key,symbol,currency,state in rows:
            native=validate_native_lifecycle(db,key,now)
            assert native["state"]==state and native["entry"]["symbol"]==symbol
            result.append({"ref":ident(key),"symbol":tag(symbol),"currency":tag(currency),"state":tag(state),"paid":num(native["paid"]),
               "realized":num(native["realized"]) if state=="REDEEMED" else None})
        return {"status":"OBSERVED","scope":"NATIVE_IMMUTABLE_PAPER_ACCOUNTING_NOT_EXTERNAL_BROKER","funds_by_state":[{"state":k[0],"currency":k[1],"count":v} for k,v in Counter((r["state"],r["currency"]) for r in result).items()]}
    part(out,"fci_current_accounting",fci_current,4)
    def runtime_health():
        from rc6_paper_admission_gate import paper_admission_check
        from co_market_sessions_hf6 import byma_paper_spot_phase
        def age(t):
            try:return round((now-datetime.fromisoformat(t)).total_seconds(),2)
            except (TypeError,ValueError):return None
        check=paper_admission_check(now=now)
        row=db.execute("SELECT process_state,session_state,ppi_auth,heartbeat_at,last_market_data_at FROM observer_state WHERE id=1").fetchone()
        state=dict(zip(("process","session","auth_field_legacy","heartbeat","market_data"),row))
        state.update(heartbeat_age_s=age(state["heartbeat"]),market_data_age_s=age(state["market_data"]))
        workers={}
        for table in ("paper_supervisor_state","paper_exit_reader_state","paper_runtime_state","intraday_scalping_worker_state","paper_caucion_cash_sweep_state","paper_notification_worker"):
            try:
                r=db.execute("SELECT heartbeat_at,state FROM "+table+" ORDER BY id DESC LIMIT 1").fetchone()
                workers[table]={"heartbeat":iso(r[0]),"age_s":age(r[0]),"state":tag(r[1])} if r else None
            except Exception as e:workers[table]={"status":"NO_VERIFICADO","error":type(e).__name__}
        health=[]
        for component,st,checked,last,source in limited(db.execute("SELECT component,state,checked_at,last_success_at,source FROM api_health LIMIT 129"),128):
            health.append({"component":tag(component),"state":tag(st),"checked_at":iso(checked),"age_s":age(checked),"last_success_at":iso(last)})
        return {"status":"OBSERVED","session_phase":byma_paper_spot_phase(now),"admission":{"allowed":check.allowed,"reason":tag(check.reason),"source":tag(check.source),"receipt_at":check.receipt_at.isoformat() if check.receipt_at else None,"t10_state":tag(check.t10_state)},"observer":state,"workers":workers,"api_health":health}
    part(out,"runtime_health",runtime_health,4)
    def cycle_latest():
        r=db.execute("SELECT started_at,finished_at,eligible_total,selected_count,successful_count,failed_count,duration_seconds,recommended_limit,CASE WHEN length(detail)<=1048576 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1").fetchone()
        if not r:return {"status":"NO_VERIFICADO","reason":"NO_CYCLE"}
        raw=r[-1];payload=json.loads(raw[raw.index("{"):])
        c=payload.get("iol_capacity_cycle",{});scan=payload.get("paper_family_scan",{})
        def nums(obj,keys):
            return {k:obj.get(k) for k in keys if type(obj.get(k)) in (int,float,bool)}
        budget=c.get("budget",{});rate=c.get("rate_control",{})
        return {"status":"OBSERVED","start":iso(r[0]),"finish":iso(r[1]),"eligible":r[2],"selected":r[3],"successful":r[4],"failed":r[5],"duration_s":r[6],"recommended":r[7],
                "scan_sha":sha(scan.get("source_sha")),"scan_tree":sha(scan.get("source_tree")),"scan_hold":tag(scan.get("hold_reason")),
                "gateway":nums(c,("authenticated","subscribed","complete","wire_attempts","rate_limited_attempts")),
                "budget":{k:v for k,v in budget.items() if type(v) in (int,float,bool) and tag(k.upper())!="UNCLASSIFIED"},
                "rate":{k:v for k,v in rate.items() if type(v) in (int,float,bool) and tag(k.upper())!="UNCLASSIFIED"},
                "last_cycle_selected":scan.get("selected",{}),"last_cycle_reads":scan.get("reads_started",{}),"last_cycle_fresh":scan.get("fresh_pairs",{}),
                "last_cycle_eligible":scan.get("eligible",{}),"counts":nums(payload.get("observation_counts",{}),("selected","instruments_dispatched","identity_rejections","temporal_rejections","deferred_by_service_window","waiting_for_discovery_trade","stream_expired_before_rest","stream_recovered_before_rest"))}
    part(out,"latest_cycle",cycle_latest,3)
    def decisions_today():
        low=datetime.combine(now.astimezone(tz).date(),time(),tz).isoformat()
        counts=Counter();actions=Counter();latest=None
        query="""SELECT decided_at,decision_key,action,reason FROM paper_decisions WHERE source='PRODUCTION_PAPER' AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<=julianday(?) LIMIT 15001"""
        for t,key,action,reason in limited(db.execute(query,(low,now.isoformat())),15000):
            p=key.split(":",6);fam=tag(p[2]) if len(p)>=6 else "UNCLASSIFIED"
            actions[(fam,tag(action))]+=1;counts[(fam,tag(action),tag(reason))]+=1
            latest=max(latest or iso(t),iso(t))
        return {"status":"OBSERVED","last":latest,"by_action":[{"key":list(k),"n":v} for k,v in actions.most_common()],"top_causes":[{"key":list(k),"n":v} for k,v in counts.most_common(50)]}
    part(out,"decisions_today",decisions_today,4)
    def shadow():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import read_live_selection
        from rc6_shadow_runtime.live_learning import read
        root=Path(os.getenv("POROTA_SHADOW_RUNTIME_ROOT",str(artifact_root(database_path())/"dynamic-shadow")))
        selection=read_live_selection(root,as_of=now)
        lab=read(root,now=now,selection=selection)
        return {"status":"OBSERVED","selection_state":tag(selection.get("state")),"reason":tag(selection.get("reason")),"last_attempt":iso(selection.get("last_attempt_at")),"last_success":iso(selection.get("last_success_at")),
                "learning":tag(lab.get("state")) or "NO_VERIFICADO","learning_as_of":iso(lab.get("report",{}).get("as_of"))}
    part(out,"shadow_live",shadow,4)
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
