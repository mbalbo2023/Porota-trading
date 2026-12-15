"""Read only the installed PAPER scenario and the session of 15 December 2026 for issue 1093."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = r'''from datetime import datetime, timezone
from decimal import Decimal
import hashlib, json, os, re, sys, sqlite3
from cg_paper_workspace import database_path
from rc6_iol_daily_eod import read_receipt, receipt_path, _read, digest
from rc6_iol_daily_bar import valid_normalization_diagnostic
assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
os.nice(8)
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert "2026-12-15T09:45"<=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-15T19:00"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    import time
    from pathlib import Path
    from collections import Counter,defaultdict
    import rc6_paper_admission_gate as admission
    import rc6_sector_coverage as sectors
    import ak_byma_calendar as calendar
    from co_market_sessions_hf6 import byma_paper_spot_phase, TZ
    from rc6_ppi_future_contract_policy import paper_session_state
    from rc6_dynamic_universe.common import digest as evidence_digest
    from rc6_validation_runtime import bind_deploy,read_object,SCHEDULER_REF,_scheduler_evidence
    from rc6_fund_nav_history import observed_history
    deadline=time.monotonic()+4
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
    db.execute("PRAGMA temp_store=MEMORY")
    db.row_factory=sqlite3.Row
    db.execute("BEGIN")
    def safe(value):
        if isinstance(value,str):
            if re.fullmatch("Aprendiendo serie: [0-9]{1,3}/[0-9]{1,3} muestras",value):return 'SIGNAL_WARMUP'
            if value=="Score paper debajo del umbral versionado":return 'BASELINE_SCORE_THRESHOLD'
            if value=="Todos los portones aprobaron; compra simulada registrada":return "PAPER_SIMULATED_BUY"
            match=re.fullmatch(r"Portón patrimonial/liquidez: (riesgo|caja|profundidad|tope_posicion|exposicion_total) dejó cantidad ejecutable en 0(?:\.0+)?",value)
            if match:return "NO_LOT_"+match[1].upper()
            match=re.fullmatch(r"STRATEGY_NOT_VALIDATED: (FI_[A-Z0-9_]{3,78})",value)
            if match:return match[1]
            if value=="Momentum positivo y friccion admisible":return 'MOMENTUM_SPREAD_OK'
        if value is None:return None
        if isinstance(value,str) and re.fullmatch(r"[A-Z0-9_\-+./$%&() ÁÉÍÓÚÑ]{1,100}",value):return value
        return "HASH-"+hashlib.sha256(str(value).encode()).hexdigest()[:24]
    def stamp(x):
        return datetime.fromisoformat(x).isoformat() if x else None
    def state():
        return tuple(db.execute("select mode,real_orders_sent from observer_state where id=1").fetchone())
    assert state()==("PRODUCTION_PAPER",0)
    local=now.astimezone(TZ)
    check=admission.paper_admission_check(now=now)
    report=dict(weekday=calendar.es_dia_habil_operativo(local.date()),spot=byma_paper_spot_phase(now),
             futures=paper_session_state(now),admission=[check.allowed,safe(check.reason),safe(check.source)])
    marker=bind_deploy(path.parent.parent,build=sys.argv[1],tree=sys.argv[2],now=now)
    assert marker["real_orders_sent"]==0
    sched=read_object(path.parent.parent/SCHEDULER_REF)
    report["scheduler"]=[stamp(sched.get("recorded_at")),len(sched.get("timers",[])),_scheduler_evidence(sched,now,marker)]
    def observe(name, fn):
        try:
            value=fn()
            json.dumps(value,allow_nan=False)
            report[name]=value
        except Exception as exc:
            import traceback
            tb=traceback.extract_tb(exc.__traceback__)
            report[name]=dict(state="NO_VERIFICADO", error=type(exc).__name__,
                sqlite_code=getattr(exc,"sqlite_errorname",None),
                location=[t.lineno for t in tb if t.filename=="<read-only-probe>"][-3:],
                reason=str(exc) if re.fullmatch(r"[A-Z_0-9]{4,96}",str(exc)) else None)
    report["check"]=[check.allowed,safe(check.reason),safe(check.source),
                     check.receipt_at.isoformat() if check.receipt_at else None,safe(check.t10_state)]
    start="2026-12-15T13:30:00+00:00"
    def cohort():
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        found=[]
        for symbol, family, origin, booked in (("SPY","CEDEARS",20484,20486),("GGAL","ACCIONES",20586,20588),
                 ("BMA","ACCIONES",20655,20661),("MSTR","CEDEARS",20658,20659),("MSTR","CEDEARS",20659,20659),("BMA","ACCIONES",20672,20673)):
            key=[symbol,family,"BYMA","ARS","A-24HS"]
            def one(idx):
                a,b,body=db.execute("SELECT started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END FROM universe_cycle_metrics WHERE id=?",(idx,)).fetchone()
                assert datetime.fromisoformat(start)<=datetime.fromisoformat(a)<=datetime.fromisoformat(b)<=now
                obj=json.loads(body[body.index("{"):]);scan=obj["paper_family_scan"]
                assert (scan.get("source_sha"),scan.get("source_tree"))==tuple(sys.argv[1:3])
                return a,b,scan,obj["active_plan"]
            ostart,oend,prior,op=one(origin)
            event=[ex for ex in op['iol_equity_exclusions'] if ex['identity']==key]
            assert len(event)==1
            a,b,scan,plan=one(booked)
            matches=[r for r in scan['outcomes'] if r.get("identity")==key]
            assert len(matches)==1
            row=matches[0]
            link=row.get('decision_key')
            evidence=dict(symbol=symbol,family=family,origin=origin,turn=booked,origin_start=stamp(ostart),origin_end=stamp(oend),start=stamp(a),end=stamp(b),
                state=safe(event[0]['state']),filter=safe(event[0]['reason']),pair=row.get('fresh_pair') is True,
                admission=safe(row.get("scanner_turn")),native=safe(row.get("reason")),receipt=safe(row.get("decision_state")),quote=stamp(row.get('quote_at')),linked=False)
            found.append(evidence)
            if not link or link.split(":")[1:6]!=[symbol,family,"A-24HS","ARS","BYMA"]:continue
            act=db.execute("""SELECT id,decided_at,action,reason FROM paper_decisions WHERE decision_key=?
                        AND symbol=? AND source='PRODUCTION_PAPER' AND decided_at=? LIMIT 2""",(link,symbol,row["quote_at"])).fetchall()
            if len(act)!=1:continue
            rid,at,action,why=act[0]
            evidence.update(linked=True,at=stamp(at),action=safe(action),why=safe(why),
                 elapsed_to_finish_seconds=round((datetime.fromisoformat(b)-datetime.fromisoformat(ostart)).total_seconds(),3))
            if action=="BUY":
                stage=db.execute("SELECT final_result,reason FROM trade_gate_evaluations WHERE decision_key=? AND symbol=? AND evaluated_at=? LIMIT 2",(link,symbol,at)).fetchall()
                if len(stage)==1:evidence.update(result=safe(stage[0][0]),gate=safe(stage[0][1]))
        return found
    if int(sys.argv[3])==34:observe('cohort',cohort)
    db.rollback()
    deadline=time.monotonic()+6
    def strategy():
        cutoff=now.isoformat()
        top=db.execute("SELECT max(id) FROM paper_decisions").fetchone()[0] or 0
        # #209 collected the clock before reading the table horizon. Re-read
        # its tail and reconcile both the timestamp and high-water mark.
        prior="2026-12-15T19:08:18.548605+00:00"
        lo=146590
        anchor=db.execute("SELECT id,decided_at FROM paper_decisions WHERE id=?",(lo,)).fetchone()
        assert anchor and anchor[0]==lo and datetime.fromisoformat(start)<=datetime.fromisoformat(anchor[1])<datetime.fromisoformat(prior)
        edge=db.execute("SELECT decided_at FROM paper_decisions WHERE id=146717").fetchone()
        assert edge and datetime.fromisoformat(start)<=datetime.fromisoformat(edge[0])<=now
        assert 146717<=top<lo+2600
        first=db.execute("SELECT decided_at FROM paper_decisions WHERE id=?",(lo,)).fetchone()
        agg=defaultdict(Counter)
        outcomes=defaultdict(Counter)
        reason=defaultdict(Counter)
        asset=defaultdict(set)
        gates=defaultdict(Counter)
        after=defaultdict(Counter)
        from rc6_signal_contracts import spaced_event_indices
        fut=defaultdict(Counter)
        debt=defaultdict(Counter)
        for a,b,k,action,why,result,code,underlying,block,vector in db.execute("""SELECT d.id,d.decided_at,d.decision_key,d.action,d.reason,g.final_result,g.reason,
             CASE WHEN d.reason='IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY' AND json_valid(d.features_json) THEN json_extract(d.features_json,'$.observed_signal.action') END,
             CASE WHEN d.reason='IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY' AND json_valid(d.features_json) THEN json_extract(d.features_json,'$.scanner_opening_block_reason') END,
             CASE WHEN d.reason IN ('SIGNAL_EVENT_INTERVAL_TOO_SHORT','SIGNAL_EVENT_SPAN_INSUFFICIENT') AND json_valid(d.features_json) THEN json_extract(d.features_json,'$.entry_signal_inputs') END
            FROM paper_decisions d LEFT JOIN trade_gate_evaluations g ON g.decision_key=CASE WHEN d.action='BUY' THEN d.decision_key END
            WHERE d.id BETWEEN ? AND ? AND (d.id>146717 OR julianday(d.decided_at)>julianday('2026-12-15T19:08:18.548605+00:00')) AND d.source='PRODUCTION_PAPER' AND julianday(d.decided_at) BETWEEN julianday(?) AND julianday(?)""",(lo,top,start,cutoff)):
            parts=k.split(":",6)
            f=safe(parts[2]) if len(parts)>=6 else "UNKNOWN"
            agg[f][safe(action)]+=1
            if datetime.fromisoformat(b)>=datetime.fromisoformat("2026-12-15T14:30:00+00:00"):after[f][safe(why)]+=1
            if f=="LETRAS" and len(parts)>=6:
                ident="_".join(safe(x) for x in parts[1:6])
                if len(debt)<40 or ident in debt:debt[ident][safe(why)]+=1
            if f=="FUTUROS" and why in ("SIGNAL_EVENT_INTERVAL_TOO_SHORT","SIGNAL_EVENT_SPAN_INSUFFICIENT"):
                try:
                    x=json.loads(vector); contract=x["temporal_contract"];rows=x["price_samples"]
                    if not rows or not all(z.get('metadata_source')=="A3_VISOR_SEQUENCED" and z.get("asset_class")=="FUTUROS" for z in rows):raise ValueError
                    if len({tuple(r0[k0] for k0 in ("symbol","asset_class","currency","market","settlement")) for r0 in rows})!=1:raise ValueError
                    at=datetime.fromisoformat(b)
                    times=[datetime.fromisoformat(z["source_at"]) for z in rows]
                    if not all(t<=datetime.fromisoformat(z["received_at"])<=datetime.fromisoformat(z["known_at"])<=at for t,z in zip(times,rows)):raise ValueError
                    gap=contract["maximum_gap_seconds"]
                    idx=spaced_event_indices(times,max(contract["scored_event_count"],contract["minimum_samples"]),minimum_gap_seconds=contract["safety_floor_seconds_per_interval"],maximum_gap_seconds=gap)
                    if (at-times[-1]).total_seconds()>gap:label="STALE"
                    elif idx and idx[-1]==len(times)-1:label="TEMPORAL_CHAIN"
                    else:label="NO_CHAIN"
                    fut[safe(rows[-1]["symbol"])][label]+=1
                except (ValueError,KeyError,TypeError,AttributeError,IndexError):fut["UNVERIFIED"]["MISSING"]+=1
            asset[f].add(tuple(parts[1:6]))
            reason[f][safe(why)]+=1
            if underlying:outcomes[f][safe(underlying)+"_"+(safe(block) or "NONE")]+=1
            if action=="BUY":gates[f][(safe(result)or"UNSEEN")+"_"+(safe(code)or"UNKNOWN")]+=1
        return dict(baseline_run=49623431249,baseline_last_id=146717,edge=stamp(edge[0]),anchor=stamp(anchor[1]),through=cutoff,first_retained=stamp(first[0]) if first else None,last_id=top,lo=lo,
            futures_spacing=fut,debt=debt,actions=agg,after1130=after,variants={k:len(v) for k,v in asset.items()},observed=outcomes,gate=gates,
            why={k:v.most_common(20) for k,v in reason.items()})
    if int(sys.argv[3])==34:observe('strategy_increment',strategy)
    db.rollback()
    deadline=time.monotonic()+6
    def equity_gate():
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        stop=db.execute("SELECT max(id) FROM paper_decisions").fetchone()[0]
        assert 146717<=stop<=149400
        head=db.execute("SELECT decided_at FROM paper_decisions WHERE id=142878").fetchone()
        assert head and datetime.fromisoformat(head[0])<datetime.fromisoformat(start)
        stats=defaultdict(Counter)
        data=[]
        def numbers(d,ks):
            return {k:str(d[k]) for k in ks.split() if k in d and re.fullmatch(r'-?[0-9]{1,24}(?:[.][0-9]{1,40})?(?:E[+-]?[0-9]{1,2})?',str(d[k]))}
        gtop=db.execute("SELECT max(id) FROM trade_gate_evaluations").fetchone()[0]
        low=max(1,gtop-1152)
        gh=db.execute("SELECT evaluated_at FROM trade_gate_evaluations WHERE id=?",(low,)).fetchone()
        assert gh and datetime.fromisoformat(gh[0])<datetime.fromisoformat(start)
        keys=db.execute("""SELECT decision_key FROM trade_gate_evaluations INDEXED BY sqlite_autoindex_trade_gate_evaluations_1
              WHERE id BETWEEN ? AND ? AND (decision_key LIKE '%:ACCIONES:%' OR decision_key LIKE '%:CEDEARS:%')""",(low,gtop)).fetchall()
        assert len(keys)<=320
        for (key,) in keys:
            drow=db.execute("""SELECT id,decided_at,symbol,action FROM paper_decisions WHERE decision_key=? AND id BETWEEN 142878 AND ?
                          AND source='PRODUCTION_PAPER' AND julianday(decided_at) BETWEEN julianday(?) AND julianday(?)""",(key,stop,start,now.isoformat())).fetchone()
            if not drow:continue
            did,dt,symbol,act=drow
            parts=key.split(":",6)
            if len(parts)<6 or parts[2] not in ("ACCIONES","CEDEARS"):continue
            f=parts[2];stats[f][safe(act)]+=1
            if act!='BUY':continue
            assert len(data)<100 and symbol==parts[1]
            hit=dict(id=did,at=stamp(dt),identity=list(map(safe,parts[1:6])),bound=False)
            data.append(hit)
            row=db.execute("""SELECT g.final_result,g.reason,g.detail_json,e.payload_json,e.payload_sha256
                FROM trade_gate_evaluations g JOIN decision_evidence_snapshots e USING(decision_key)
                WHERE g.decision_key=? AND g.symbol=? AND g.evaluated_at=?""",(key,symbol,dt)).fetchone()
            if not row:continue
            final,reason,detail,raw,sha=row
            if hashlib.sha256(raw.encode()).hexdigest()!=sha:continue
            snap=json.loads(raw)
            qq=snap.get('quote_used') or {}
            if [qq.get(k) for k in ('symbol','asset_class','settlement','currency','market')]!=parts[1:6]:continue
            ff=snap.get('inputs_used') or {}; g=json.loads(detail);decision=snap["decision"]
            if decision.get("final_result")!=final or decision.get("symbol")!=symbol:continue
            cost=ff.get("economics")or{}
            kk="risk_budget per_trade_risk_budget qty_by_risk qty_by_cash qty_by_liquidity qty_by_position_cap qty_by_total_cap contract_quantity_step contract_cash_multiplier max_position_pct max_total_exposure_pct"
            actual=numbers(ff,kk)
            hit.update(bound=True,result=safe(final),reason=safe(reason),agreement=actual==numbers(g,kk),limits=actual,
                price=numbers(qq,"ask bid ask_size bid_size"),capital_source=safe(ff.get("risk_capital_source")),
                concurrent=numbers(ff.get("concurrent_risk_before")or{},"soft_stop_pct soft_stop_budget realized_loss_consumed open_stop_risk remaining_before_candidate"),
                econ_mode=safe(ff.get('economics_mode') or cost.get('mode')),econ_pass=cost.get('passed') is True,economic=numbers(cost,"net_loss_per_unit net_reward_per_unit full_leg_rate rebated_leg_rate net_reward_risk minimum_net_reward_risk"))
        return dict(through=now.isoformat(),buy_gate_scan=stats,events=sorted(data,key=lambda v:v["id"]),range_checked=[low,gtop],prior=stamp(gh[0]))
    observe("equity_gate",equity_gate)
    db.rollback()
    deadline=time.monotonic()+3
    def commitments():
        from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        lots=[]
        for symbol,entered,amt,paid,payout in db.execute("""SELECT l.instrument,e.occurred_at,e.amount,p.occurred_at,p.amount
            FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e ON e.lifecycle_id=l.lifecycle_id AND e.to_state='SUBSCRIBE_REQUESTED'
            LEFT JOIN paper_family_lifecycle_events p ON p.lifecycle_id=l.lifecycle_id AND p.to_state='REDEEMED'
            WHERE l.family='FCI' AND l.currency='ARS' AND l.lifecycle_id GLOB ?
            ORDER BY e.occurred_at LIMIT 256""",(FCI_PARKING_PREFIX+'*',)):
            principal=-Decimal(str(amt))
            assert principal.is_finite() and principal>0
            lots.append((safe(symbol),datetime.fromisoformat(entered),principal,datetime.fromisoformat(paid) if paid else None,Decimal(str(payout)) if paid else None))
        assert len(lots)<256
        def state_as_of(at):
            opened=[v for v in lots if v[1]<=at and (v[3] is None or v[3]>at)]
            lost=sum((max(Decimal(0),p-q) for _,_,p,s,q in lots if s and s<=at and s>=datetime.fromisoformat("2026-12-15T03:00:00+00:00")),Decimal(0))
            return dict(active=len(opened),committed=str(sum((v[2] for v in opened),Decimal(0))),consumed=str(lost))
        latest=state_as_of(now)
        latest['commitments']=[dict(instrument=s,entered=e.isoformat(),principal=str(v)) for s,e,v,t,_ in lots if e<=now and (t is None or t>now)]
        impact=[]
        for evt in report['equity_gate']['events']:
            assert evt["bound"] and evt["agreement"] and evt["identity"][3]=="ARS"
            r=evt.get("concurrent",{})
            if not r:continue
            at=datetime.fromisoformat(evt["at"])
            fci=state_as_of(at);other=Decimal(r['open_stop_risk'])-Decimal(fci["committed"])
            assert other>=0
            assert Decimal(r['soft_stop_budget'])-Decimal(r['realized_loss_consumed'])-Decimal(r['open_stop_risk'])==Decimal(r["remaining_before_candidate"])
            impact.append(dict(id=evt["id"],other_open=str(other),**fci))
        return dict(asof=now.isoformat(),lots=len(lots),current=latest,impact=impact)
    observe("commitments",commitments)
    db.rollback()
    deadline=time.monotonic()+3
    def p2_clock():
        from di_caucion_cash_sweep_runtime_hf6 import configured_paper_schedule,paper_sweep_enabled
        schedule=configured_paper_schedule(now) or {}
        state=db.execute("SELECT heartbeat_at,state,code,real_orders_sent,last_attempt_at FROM paper_caucion_cash_sweep_state WHERE id=1").fetchone()
        assert state[3]==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        worker=[stamp(state[0]),safe(state[1]),safe(state[2]),stamp(state[4])]
        def subset(d,keys):
            return {k:(v if type(v) in (int,bool,float) else safe(v)) for k in keys.split() if (v:=d.get(k)) is not None}
        from types import SimpleNamespace
        from rc6_caucion_repo_book import iol_offers_from_store
        from rc6_fixed_income_paper_model import reference_snapshot
        store=SimpleNamespace(path=path)
        snap=reference_snapshot(store) or {}
        when=stamp(snap.get("section_observed_at",{}).get("caucion:ARS"))
        offers, holds=iol_offers_from_store(store, at=now,connection=db)
        attempts=[]
        for at,status,code,res in db.execute("""select evaluated_at,status,code,case when length(result_json)<65536 then result_json end
            from paper_caucion_cash_sweep_attempts where evaluated_at>=? order by rowid desc limit 6""",(start,)):
            obj=json.loads(res or '{}')
            attempts.append([stamp(at),safe(status),safe(code),list(map(safe,obj.get("offer_rejections") or []))[:8]])
        audit=(snap.get("caucion_observations") or {}).get("ARS") or {}
        terms=[dict(days=z.get("term_days") if type(z.get("term_days")) is int else None,
                    checked=stamp(z.get("checked_at")),status=safe(z.get("status")),
                    reason=safe(z.get("book_reason")),resolution=safe(z.get("first_level_resolution")),
                    comparison=subset(z.get("first_level_comparison") or {},"rows bid_count ask_count bid_diff ask_diff parsed_rows_sha256"),
                    bid=z.get("bid") is True, ask=z.get("ask") is True)
               for z in audit.get("terms",[])[:12] if isinstance(z,dict)]
        return dict(sweep=paper_sweep_enabled(),worker=worker,clocks={k:v.isoformat() for k,v in schedule.items() if isinstance(v,datetime)},cut=now.isoformat(),attempt_at=stamp(audit.get("cycle_at")),terms=terms,state=safe(snap.get("section_states",{}).get("caucion:ARS")),reference=when,
                    failure=safe(audit.get("failure")),qualified=len(offers),holds=list(map(safe,holds))[:15],attempts=attempts,
                    open_count=db.execute("select count(*) from paper_cauciones where status='OPEN'").fetchone()[0])
    observe("cash_window",p2_clock)
    db.rollback()
    deadline=time.monotonic()+3
    def equity_tail():
        # The first 727 plans were audited through the end of #20797.
        prev=db.execute("SELECT finished_at FROM universe_cycle_metrics WHERE id=20797").fetchone()
        assert prev and datetime.fromisoformat(prev[0])==datetime.fromisoformat("2026-12-15T19:31:04.990924+00:00")
        counts=Counter()
        pairs=Counter()
        turns=Counter()
        motives=Counter()
        scope=Counter()
        last=20797;last_time=prev[0]
        deadline_id=20797+350
        for idx,begin,end,body in db.execute("""SELECT id,started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
                FROM universe_cycle_metrics WHERE id>20797 ORDER BY id LIMIT 351"""):
            assert idx<=deadline_id
            if not end or datetime.fromisoformat(end)>now:break
            assert idx==last+1
            last=idx;last_time=end
            obj=json.loads(body[body.index("{"):])
            scan=obj["paper_family_scan"]
            assert (scan["source_sha"],scan["source_tree"])==tuple(sys.argv[1:3])
            plan=obj["active_plan"]; capacity=obj.get("iol_capacity_cycle") or {}
            sel=plan['iol_shadow_selection']
            counts["records"]+=1
            counts["promoted"]+=int(sel["promoted_slots"])
            counts["promoted_fresh"]+=int(sel.get("promoted_fresh",0))
            for k in sel.get('reason_codes',[]):motives[safe(k)]+=1
            for triplet in capacity.get('pairs',[]):
                pairs[safe(triplet[0][1])]+=1
            for item in scan["outcomes"]:
                key=item.get("identity") or []
                if len(key)!=5 or key[1] not in ('ACCIONES','CEDEARS','ETFS'):continue
                turns[safe(item.get("scanner_turn")) or 'NONE']+=1
            if sel.get('measured_limit'):
                scope['measured']+=1
                scope['with_room']+=int(sel["priority_room"]>0)
                scope['eligible']+=int(sel["eligible_candidates"]>0)
                scope['both']+=int(sel["eligible_candidates"]>0 and sel["priority_room"]>0)
        return dict(last=last,at=stamp(last_time),counts=counts,pairs=pairs,turns=turns,motives=motives,scope=scope)
    observe('equity_tail',equity_tail)
    db.rollback()
    deadline=time.monotonic()+3
    def txar_close():
        # Redacted receipt for the position observed by #218. A CARRY or EXIT
        # decision, an intent and a filled sale are separate facts.
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        rows=db.execute("""SELECT p.*,i.state AS intent,i.cause AS intent_cause,
                  i.supervised_at AS supervised,c.decision AS carry,c.evaluated_at AS reviewed,
                  c.resume_at,c.deadline_at,c.receipt_json
           FROM paper_positions p LEFT JOIN paper_exit_intents i USING(paper_id)
           LEFT JOIN paper_spot_carry c USING(paper_id)
           WHERE p.source='PRODUCTION_PAPER' AND p.asset_class='ACCIONES'
           AND p.symbol='TXAR' AND julianday(p.opened_at)=julianday(?) LIMIT 2""",
           ("2026-12-15T14:15:11.325004+00:00",)).fetchall()
        assert len(rows)==1
        p=rows[0]
        assert (p['currency'],p['market'])==('ARS','BYMA')
        assert datetime.fromisoformat(p['opened_at'])==datetime.fromisoformat('2026-12-15T14:15:11.325004+00:00')
        key=p['paper_id']
        terms=json.loads(p['features_json']).get('exit_policy') or {}
        fills=db.execute("""SELECT side,filled_at,quantity,price,costs FROM paper_fills
                  WHERE paper_id=? AND source='PRODUCTION_PAPER' ORDER BY id LIMIT 129""",(key,)).fetchall()
        assert 0<len(fills)<=128 and fills[0]['side']=='BUY_SIMULATED'
        assert all(r['side']=='SELL_SIMULATED' for r in fills[1:])
        assert all(Decimal(r['quantity'])>0 and Decimal(r['price'])>0 for r in fills)
        assert Decimal(fills[0]['quantity'])==Decimal(p['quantity']) and fills[0]['filled_at']==p['opened_at']
        assert Decimal(fills[0]['price'])==Decimal(p['entry_price']) and Decimal(fills[0]['costs'])==Decimal(p['entry_cost'])
        sales=fills[1:]
        sold=sum((Decimal(r['quantity']) for r in sales),Decimal(0))
        assert sold<=Decimal(p['quantity'])
        done=p['status']=='CLOSED'
        matched=False
        if done and sales:
            gross=sum(((Decimal(r['price'])-Decimal(p['entry_price']))*Decimal(r['quantity']) for r in sales),Decimal(0))
            fees=sum((Decimal(r['costs']) for r in sales),Decimal(0))
            matched=(sold==Decimal(p['quantity']) and sales[-1]['filled_at']==p['closed_at']
                     and gross==Decimal(p['gross_pnl']) and fees==Decimal(p['exit_cost'])
                     and gross-fees-Decimal(p['entry_cost'])==Decimal(p['net_pnl']))
        carry=json.loads(p['receipt_json'] or '{}')
        bound=None
        if p['carry']:
            bound=(carry.get('decision')==p['carry'] and carry.get('evaluated_at')==p['reviewed']
                and all(carry.get('identity',{}).get(k)==p[k] for k in ('paper_id','asset_class','symbol','opened_at','market','currency','settlement'))
                and bool(db.execute("""SELECT 1 FROM paper_events WHERE event_type='PAPER_SPOT_CARRY'
                   AND paper_id=? AND detail=? AND julianday(event_at)=julianday(?) LIMIT 1""",
                   (key,p['receipt_json'],p['reviewed'])).fetchone()))
        return dict(state=safe(p['status']),opened_at=stamp(p['opened_at']),closed_at=stamp(p['closed_at']),
                intent=safe(p['intent']),intent_cause=safe(p['intent_cause']),supervised=stamp(p['supervised']),
                disposition=safe(terms.get('eod_disposition')),review_at=stamp(terms.get('eod_at')),
                reviewed_at=stamp(p['reviewed']),decision=safe(p['carry']),reason=safe(carry.get('reason')),
                decision_bound=bound,resume=stamp(p['resume_at']),deadline=stamp(p['deadline_at']),
                close_reason=safe(p['close_reason']),sale_count=len(sales),
                full_quantity_sold=sold==Decimal(p['quantity']),closed_and_reconciled=matched)

    def native_funds():
        # Use only the validator of the installed source. The successor must
        # still bind its own deployment, journal prefix and owner at promotion.
        from rc6_fund_paper_runtime import validate_native_lifecycle
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        data=db.execute("""SELECT lifecycle_id, state, updated_at, metadata_json
               FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'
               ORDER BY lifecycle_id LIMIT 33""").fetchall()
        assert len(data)<=32
        records=[]
        for key,current,updated,metadata in data:
            chain=db.execute("""SELECT occurred_at,to_state,detail_json FROM paper_family_lifecycle_events
                       WHERE lifecycle_id=? ORDER BY rowid LIMIT 257""",(key,)).fetchall()
            assert 0<len(chain)<=256
            valid=validate_native_lifecycle(db,key,now)
            assert chain[-1]['to_state']==current==valid['state']
            assert chain[-1]['occurred_at']==updated and chain[-1]['detail_json']==metadata
            assert all(datetime.fromisoformat(row['occurred_at'])<=now for row in chain)
            records.append(dict(symbol=safe(valid['entry']['symbol']),state=safe(current),events=len(chain),
                  entered=stamp(chain[0]['occurred_at']),latest=stamp(updated),
                  due_date=safe(json.loads(metadata).get('due_date')) if current=='REDEEM_REQUESTED' else None))
        return dict(checked=len(records),events=sum(item['events'] for item in records),records=records)
    db.execute("BEGIN")
    observe("txar_close",txar_close)
    observe("native_funds",native_funds)
    def exposure_now():
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        EXPOSURES=(("spot","paper_positions","OPEN"),("caucion","paper_cauciones","OPEN"),("future","paper_future_positions","ACTIVE"))
        open_now={family:db.execute("SELECT count(*) FROM "+table+" WHERE status=?",(status,)).fetchone()[0] for family,table,status in EXPOSURES}
        risk_hooks=[(safe(t.upper()),safe(n.upper())) for t,n in db.execute("SELECT tbl_name,name FROM sqlite_master WHERE type='trigger' AND tbl_name IN ('paper_daily_risk','paper_risk_capital','paper_exit_intents','paper_events')")]
        curr=Counter()
        for st,n in db.execute("SELECT state,count(*) FROM paper_family_lifecycle WHERE family='FCI' GROUP BY 1"):curr[safe(st)]+=n
        active=[]
        for a,b,c,h,i,j,k in db.execute("""SELECT p.symbol,p.asset_class,p.opened_at,x.state,x.cause,x.supervised_at,p.features_json
             FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id) WHERE p.status='OPEN' LIMIT 32"""):
            terms=json.loads(k).get('exit_policy') or {}
            active.append(dict(symbol=safe(a),family=safe(b),at=stamp(c),state=safe(h),cause=safe(i),supervised=stamp(j),eod=stamp(terms.get("eod_at")),policy=safe(terms.get("eod_disposition"))))
        return dict(active=active,open_by_family=open_now,by_fund_state=curr,risk_hooks=risk_hooks)
    observe("exposure_now",exposure_now)
    def exit_check():
        from types import SimpleNamespace
        from bm_exit_supervisor import _iol_reader_proof_error
        fields=db.execute("select heartbeat_at,state,detail from paper_exit_reader_state where id=1").fetchone()
        point=datetime.now(timezone.utc)
        detail=fields[2] or ""
        why=_iol_reader_proof_error(db,SimpleNamespace(path=path),detail,point)
        clocks={}
        for nm in ("paper_exit_reader_state","paper_supervisor_state"):
            hb,st=db.execute("select heartbeat_at,state from "+nm+" where id=1").fetchone()
            clocks[nm]=[stamp(hb),safe(st),round((datetime.now(timezone.utc)-datetime.fromisoformat(hb)).total_seconds(),3)]
        return dict(at=point.isoformat(),pulse=clocks,proof=safe(why or "OK"),
            timing=dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]+)",detail)),
            active=db.execute("""SELECT count(*) from paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN')""").fetchone()[0])
    observe("exit_check",exit_check)
    db.rollback()
    deadline=time.monotonic()+3
    def latest():
        from rc6_dynamic_universe.iol_capacity import read_cycles,safe_iol_capacity
        cut=datetime.now(timezone.utc)
        cycles=read_cycles(db,through=cut)
        rep=safe_iol_capacity(cycles,as_of=cut)
        vals=[]
        for i,begin,end,body in db.execute("SELECT id,started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 12"):
            if datetime.fromisoformat(begin)<datetime.fromisoformat(sys.argv[4]):break
            try:
                obj=json.loads(body[body.index("{"):])
                scan=obj["paper_family_scan"]
                assert (scan.get('source_sha'),scan.get('source_tree'))==tuple(sys.argv[1:3])
                plan=obj["active_plan"]
                sel=plan.get("iol_shadow_selection") or {}
                cycle=obj.get("iol_capacity_cycle") or {}
                vals.append(dict(id=i,end=stamp(end),hold=safe(scan.get("hold_reason")),pairs=len(cycle.get("pairs",[])),measured=sel.get("measured_limit"),funded="funded_dispatch" in cycle,
                    applied=sel.get("applied_limit"),started=sel.get("promoted_started"),fresh=sel.get("promoted_fresh"),
                    causes=[safe(v)for v in sel.get("reason_codes",[])],
                    auth=cycle.get("authenticated"),sub=cycle.get("subscribed"),rate_limited=cycle.get("rate_limited_attempts")))
            except (ValueError,TypeError,IndexError,KeyError,AttributeError,AssertionError):vals.append(dict(id=i,invalid=True))
        return dict(through=cut.isoformat(),recent=vals,current_limit=rep["safe_limit"],status=safe(rep["status"]),causes=[safe(v)for v in rep["reason_codes"]])
    observe("latest",latest)
    db.rollback()
    deadline=time.monotonic()+.5
    assert state()==("PRODUCTION_PAPER",0)
    print(json.dumps(dict(page=int(sys.argv[3]),observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report),
                     separators=(",",":"),allow_nan=False))
'''

PROBE = r'''import json,sys,traceback
try:
    exec(compile(sys.argv[5],"<read-only-probe>","exec"))
except Exception as e:
    lines=[x.lineno for x in traceback.extract_tb(e.__traceback__) if x.filename=="<read-only-probe>"]
    print(json.dumps(dict(probe_error=type(e).__name__,line=lines[-1] if lines else 0)))
'''


def scheduler(user,current):
    import subprocess
    from datetime import datetime,timezone
    from scripts.porota_rootless_host import read_regular
    from scripts.porota_rootless_jobs import PREOPEN, IOL_HEALTH, INMARKET, PREOPEN_T10_FILE, PREOPEN_T10_COORDINATES
    units=[PREOPEN,IOL_HEALTH,INMARKET,"porota-candle-integrity-rc6.service","porota-local-eod-history-rc6.service","porota-snapshot-postclose-rc6.service","porota-byma-morning-watch-rc6.service","porota-snapshot-preopen-rc6.service","porota-iol-shadow-collector-rc6.service","porota-runtime-evidence-rc6.service"]
    def run(cmd):
        return subprocess.run(cmd,cwd="/",env=user.environment(),capture_output=True,text=True,timeout=4)
    def redact(x):
        if type(x) in (int,bool) or x is None:return x
        if isinstance(x,str): return x if re.fullmatch(r"[-A-Za-z_0-9:.+]{1,100}",x) else None
        if type(x)==list:return [redact(v) for v in x[:24]]
        if type(x)==dict:return {k:redact(v) for k,v in x.items() if re.fullmatch("[a-z_]{1,50}",k)}
    def fields(row,names):return {k:redact(row.get(k)) for k in names.split() if k in row}
    report={}
    p=user.state/PREOPEN_T10_FILE
    try:
        if not p.exists():report["scheduled"]={"state":"ABSENT"}
        else:
            t=json.loads(read_regular(p,8192))
            a=fields(t,"schema state phase session_date_ar started_at generated_at exit_code admission_result preopen_red_checks preopen_red_reasons reason")
            a["matching"]={k:current[k]==t.get(k) for k in PREOPEN_T10_COORDINATES}
            report["scheduled"]=a
    except Exception as exc:report["scheduled"]={"state":"NO_VERIFICADO","error":type(exc).__name__}
    try:
        timed=units+[u.replace(".service",".timer") for u in units]
        keys="Id LoadState ActiveState SubState Result LastTriggerUSec NextElapseUSecRealtime ExecMainStartTimestamp ExecMainExitTimestamp ExecMainStatus CPUUsageNSec MemoryPeak MemoryCurrent MemorySwapPeak MemoryAvailable EffectiveMemoryMax"
        r=run(["/usr/bin/systemctl","show","--no-pager","--property="+keys.replace(" ",","),*timed])
        report["systemctl"]=r.returncode
        report["units"]={}
        for block in r.stdout.strip().split("\n\n"):
            v=dict(l.split("=",1) for l in block.splitlines() if "=" in l)
            if v.get("Id") in timed:report["units"][v["Id"]]={k:v[k][:72] for k in keys.split() if k in v}
    except Exception as exc:report["systemctl"]=type(exc).__name__
    try:
        r=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-15 12:35:00 UTC","-n","155",
              *["--unit="+u for u in units]])
        lines=r.stdout.splitlines()
        report["journal"]={"code":r.returncode,"sampled":len(lines),"receipts":[]}
        for line in lines:
            try:
                event=json.loads(line)
                d=json.loads(event.get("MESSAGE",""))
                if d.get("schema")!="porota.rootless.job.v1":continue
                if d.get("unit") is None and d.get("state")=="SKIPPED" and d.get("failure_signature")=="DEPLOY_IN_PROGRESS":
                    d["unit"]=event.get("_SYSTEMD_UNIT")
                if d.get("unit") not in units:continue
                item=fields(d,"unit state exit_code failure_signature preopen_red_checks preopen_red_reasons")
                item["docker_failure"]=fields(d.get("docker_failure") or {},"operation result returncode")
                item["at"]=datetime.fromtimestamp(int(event["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
                item["match"]=d.get("source_sha")==SOURCE and d.get("image_id")==IMAGE
                if d.get("candle_evidence"):
                    item["candles"]=fields(d["candle_evidence"],"status reason checks worker_state dirty_due_bars dirty_open_bars invalid_dirty_timestamp_count observed_at")
                item["commands"]=[fields(c,"result source exit_code http_status") for c in d.get("commands",[]) if type(c)==dict][:5]
                item["funds"]=fields(d.get("fci_pending_nav") or {},"state reason checked_at wire_calls oauth_calls steps observed unavailable nav_values remaining")
                item["recovery"]=fields(d.get("paper_recovery") or {},"result reason exit_code preopen_red_checks preopen_red_reasons t10_timer_state t10_state")
                report["journal"]["receipts"].append(item)
            except (ValueError,KeyError,TypeError,AttributeError):continue
    except Exception as exc:report["journal"]={"state":"NO_VERIFICADO","error":type(exc).__name__}
    return report

def on_host():
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if (source/"ops/policy/rc6-iol-daily-reconciliation-v1.json").exists():
        raise ValueError("OLD_POLICY_PRESENT")
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    import time
    started=time.monotonic()
    with scheduler_lock(user):
        current,_=read_release_state(user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        if (current["operating_mode"],current["execution_mode"],current["shadow_isolated"],
                current["real_orders_sent"])!=("PRODUCTION_PAPER","SIMULATION",True,0):
            raise ValueError("PAPER_GUARD_MISMATCH")
    locked_seconds=round(time.monotonic()-started,3)
    # The release and its pinned container IDs are immutable. Never hold
    # deploy.lock while querying the journal, inspecting SQLite or reading ranks.
    manager,verified,_=verified_host(ROOT,user)
    if current!=verified:raise ValueError("INSTALLED_RELEASE_CHANGED")
    import shutil
    hosts={}
    for role in ("observer","dashboard","shadow"):
        container=manager.check_role(current,role)
        state=container["State"]
        assert state["Running"] and container.get("Image")==IMAGE
        config=container["HostConfig"]
        hosts[role]=dict(started=state.get("StartedAt"),oom=state.get("OOMKilled"),
            restarts=container.get("RestartCount"),memory=config.get("Memory"),
            nano_cpus=config.get("NanoCpus"),cpu_quota=config.get("CpuQuota"))
    mem={k:int(v)*1024 for k,v in re.findall(r"^(MemAvailable|MemTotal|SwapTotal|SwapFree):\s+(\d+) kB$",
                                           Path("/proc/meminfo").read_text(),re.M)}
    payload={"chunks":[],"resources":dict(cpus=os.cpu_count(),load=os.getloadavg(),memory=mem,
            store_available=shutil.disk_usage(user.store).free,data_available=shutil.disk_usage(ROOT/"data").free,
            roles=hosts)}
    from scripts.porota_rootless_host import paper_exit_handoff, Hold
    try:
        carried={}
        with paper_exit_handoff(ROOT / DB_RELATIVE,current["database"],allow_native_fund_handoff=True,
                                carried_by_state=carried,read_only=True) as count:
            payload["handoff"]=dict(state="FLAT_EXCEPT_NATIVE_FUNDS",pending=count,carried=carried)
    except Hold as exc:
        payload["handoff"]=dict(state="HOLD",code=str(exc) if re.fullmatch(r"[A-Z0-9_]{1,110}",str(exc)) else "UNVERIFIED")
    except Exception as exc:
        payload["handoff"]=dict(state="NO_VERIFICADO",code=type(exc).__name__)
    payload["schedule"]=scheduler(user,current)
    payload["scheduler_lock_seconds"]=locked_seconds
    for top in (35,):
        result=manager.docker.command_result("container","exec",current["roles"]["observer"],
               "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,OBSERVER,timeout=58)
        if result.returncode:
            import re as pattern
            positions=pattern.findall(r'File "<string>", line ([0-9]{1,4})',str(result.stderr))
            if positions:
                return dict(state="BLOQUEADO",read_only=True,line=int(positions[-1]))
            raise ValueError("OBSERVER_READ_UNVERIFIED")
        page=json.loads(result.stdout)
        if page.get("probe_error"):
            return dict(page,state="BLOQUEADO",read_only=True)
        assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
        payload["chunks"].append(page)
    import subprocess
    from datetime import datetime,timezone
    unit=current['roles']['observer']
    if not re.fullmatch("[0-9a-f]{64}",unit):raise ValueError("INVALID_ROLE")
    cutoff=datetime.fromisoformat(INSTALLED).astimezone(timezone.utc).isoformat().replace("+00:00","Z")
    c=("/usr/bin/docker","--host",f"unix://{user.socket}","logs","--timestamps","--since",cutoff,"--tail","12000",unit)
    output=subprocess.run(c,cwd="/",env=user.environment(),capture_output=True,timeout=7)
    if output.returncode or len(output.stdout)+len(output.stderr)>12*1024*1024:
        raise ValueError("LOG_READ_LIMIT")
    lines=(output.stdout+b"\n"+output.stderr).decode("utf-8","replace").splitlines()
    notices=[]
    for line in lines:
        if "SCANNER_METRICS_DEFERRED" not in line:continue
        try:entry=json.loads(line[line.index("{"):])
        except (ValueError,TypeError):continue
        if not isinstance(entry,dict) or entry.get("stage")!="UNIVERSE":continue
        notices.append(dict(stage="UNIVERSE",at=datetime.fromisoformat(entry["observed_at"]).isoformat(),
            end=datetime.fromisoformat(entry["finished_at"]).isoformat(),
            counts={k:v for k,v in entry.items() if k in ("selected","ok","failed","sqlite_errorcode") and type(v)==int}))
    payload["logs"]=dict(n=len(lines),deferred=notices[-60:],
        counts={k:sum(k in line for line in lines) for k in ("SCANNER_METRICS_DEFERRED","SCANNER_HEALTH_DEFERRED","SCANNER_HEALTH_PERSISTED","Traceback (most recent call last)","OperationalError","ProgrammingError","MemoryError","HTTP_401","HTTP_429","SCANNER_TIMEOUT")})
    deferred={}
    for line in lines:
        if not any(event in line for event in ('SCANNER_HEALTH_DEFERRED','SCANNER_HEALTH_PERSISTED')):continue
        try: item=json.loads(line[line.index("{"):])
        except (ValueError,TypeError):continue
        name=item.get("component") if isinstance(item,dict) else None
        if name not in ("IOL_REST_AUTH","IOL_REST_MARKETDATA","PAPER_FOCUS_COVERAGE","PAPER_SPOT_PIT_READINESS","PAPER_SIGNAL_SAMPLING","PAPER_SIGNAL_ROTATION"):continue
        stamp=item.get("observed_at")
        if not isinstance(stamp,str) or not re.fullmatch(r"[0-9T:.+Z-]{19,40}",stamp):continue
        bucket=deferred.setdefault(name,{"n":0,"first":stamp,"last":stamp,"persisted":0})
        if item.get("event")=="SCANNER_HEALTH_PERSISTED":
            bucket["persisted"]+=1
            at=item.get("persisted_at")
            if isinstance(at,str) and re.fullmatch(r"[0-9T:.+Z-]{19,40}",at):bucket.setdefault("first_persisted",at)
            continue
        bucket["n"]+=1
        bucket["last"]=stamp
    payload["logs"]["health_contention"]=deferred
    frames=[]
    for line in lines:
        match=re.search(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)",line)
        if "Traceback (most recent call last)" in line:
            frames.append(dict(at=match[1]+"Z" if match else None,stack=[],error=None))
            continue
        if not frames or frames[-1]["error"]:continue
        step=re.search(r'File "(?:[^"]*/)?([a-z0-9_]{1,68}\.py)", line ([0-9]{1,6}), in ([\w<>]{1,82})$',line)
        if step and len(frames[-1]["stack"])<32:
            frames[-1]["stack"].append([step[1],int(step[2]),step[3]])
        error=re.search(r" (?:[a-zA-Z0-9_.]+\.)?([A-Za-z]{0,55}(?:Error|Exception|Unavailable|Timeout|Interrupt|Closed|Cancelled|Disconnect))(?:: |$)",line)
        if error:
            frames[-1]["error"]=error[1]
            frames[-1]["category"]=next((x for x in ("DATABASE IS LOCKED","DATABASE TABLE IS LOCKED","DATABASE OR DISK IS FULL","READONLY","DISK I/O","INTERRUPTED","GATEWAY","UNAVAILABLE","TIMEOUT","TIMED OUT","REFUSED","RESOURCE","MEMORY","PIPE","RESET","CLOSED","SQLITE") if x in line.upper()),None)
    payload["logs"]["trace_summary"]=frames[-8:]
    from collections import Counter
    payload['logs']['exceptions']=dict(Counter((re.search(r"\b([A-Za-z_0-9]{1,70}Error)\b",x) or ["UNKNOWN","UNKNOWN"])[1] for x in lines if "Error" in x))
    payload['logs']['sqlite_contention']=sum("database is locked" in x.lower() for x in lines)
    payload['logs']['performance']=dict(Counter(
        (re.search(r"PERFORMANCE_CAPTURE_UNVERIFIED[: ]+([A-Za-z0-9_]{1,42})",line)[1] if re.search(r"PERFORMANCE_CAPTURE_UNVERIFIED[: ]+([A-Za-z0-9_]{1,42})",line) else "UNKNOWN")
        + "_" + "_".join(re.findall(r"\b(?:stage|sqlite_code|reason)=([0-9A-Z_]{1,40})\b",line)[:3])
        for line in lines if "PERFORMANCE_CAPTURE_UNVERIFIED" in line))
    payload["postflight"]=dict(observed_at=payload["chunks"][-1]["observed_at_utc"],source_sha=SOURCE,orders=0)
    if database_snapshot(ROOT / DB_RELATIVE) != current["database"]:raise ValueError("DATABASE_CHANGED_IDENTITY")
    started=time.monotonic()
    with scheduler_lock(user):
        latest,_=read_release_state(user)
        if current != latest:raise ValueError("INSTALLED_RELEASE_CHANGED")
    payload["scheduler_lock_seconds"]+=round(time.monotonic()-started,3)
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",operating_mode=current["operating_mode"],execution_mode=current["execution_mode"],shadow_isolated=current["shadow_isolated"],roles_running=True)


def main():
    sys.path.insert(0,str(Path("installed-code").resolve()))
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3]=="inspect"
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["deployment_sha"] == "6468dfc60eb33c9adc89bf7d6e84cfc6c37f7168" and coordinates["source_tree"] == "6a88a9f34a0248cf5ddb3d5cd554a70138d2b315"
    assert coordinates["source_sha"] == "741f9ff2228129bc6b6fef99d8cc7822830c8435" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:73a34180ced00c954f359657ce1b4655375ee51e29feb111258250824bab08da" and coordinates["attempt"]=="49548847414-1"
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n if reason=='DOCKER_COMMAND_UNAVAILABLE' and getattr(error,'public_details',{}).get('docker_failure',{}).get('result')=='TIMEOUT': reason='READ_ONLY_DOCKER_TIMEOUT'\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=105)
        if received.returncode or len(received.stdout)>8388608:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    if receipt.get("state")!="OBSERVED":
        print("Read-only audit incomplete",sys.argv[3],receipt.get("state"),receipt.get("line"), receipt.get("probe_error"),receipt.get("reason"))
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    missing=[str(part["page"])+"/"+k for part in receipt["chunks"] for k,v in part["report"].items()
             if isinstance(v,dict) and v.get("state")=="NO_VERIFICADO" and ("error" in v or part["page"]==35)]
    if receipt.get("schedule",{}).get("systemctl")!=0:missing.append("scheduler")
    required={35:("exposure_now","latest","exit_check","scheduler","txar_close","native_funds","equity_gate","commitments","cash_window","equity_tail")}
    pages={z["page"]:z["report"] for z in receipt["chunks"]}
    for page,keys in required.items():
        missing.extend(str(page)+"/"+k for k in keys if k not in pages.get(page,{}))
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
