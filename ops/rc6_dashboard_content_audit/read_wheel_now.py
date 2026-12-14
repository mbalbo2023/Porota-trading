"""Read only the installed PAPER scenario and the session of 14 December 2026 for issue 1093."""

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
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()=="2026-12-14"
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
    deadline=time.monotonic()+32
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
    db.execute("PRAGMA temp_store=MEMORY")
    db.row_factory=sqlite3.Row
    db.execute("BEGIN")
    def safe(value):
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
    def trusted(p):return admission._read_gate(p,root_owned=True)
    start,end="2026-12-14T03:00:00+00:00","2026-12-15T03:00:00+00:00"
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
    def authorized():
        auth,reason,intent=admission.evaluate_rearm(now=local)
        return dict(allowed=auth,reason=safe(reason),source_match=(intent or {}).get("candidate_sha")==sys.argv[1],
                    tree_match=(intent or {}).get("candidate_tree_sha")==sys.argv[2])
    observe("intent",authorized)
    def daily():
        status,sha,ts=admission._iol_t10_state(admission.RUNTIME_V2_RECEIPT,trusted,now=local,candidate=sys.argv[1])
        return [status,sha,ts.isoformat() if ts else None]
    observe("t10",daily)
    def receipt(p):
        try: d,body=trusted(p)
        except FileNotFoundError:return {"state":"ABSENT"}
        return dict(state="READ",digest=hashlib.sha256(body).hexdigest(),source=d.get("candidate_sha")==sys.argv[1],
            at=stamp(d["issued_at_ar"]),day=str(datetime.fromisoformat(d["trade_day_ar"]).date()),
            fields={k:safe(d.get(k)) for k in ("status","reason","market_provider","phase","t10_state","schema")})
    observe("daily",lambda:receipt(admission.RUNTIME_V2_RECEIPT))
    observe("revalidation",lambda:receipt(admission.RUNTIME_V2_RECEIPT.with_name(admission.REVALIDATION_NAME)))
    def notification():
        rows=[]
        for k,s,t,sent,ack,n,b in db.execute("""select kind,state,created_at,sent_at,cast(message_id as integer)>0,
                attempts,body from paper_notification_outbox where created_at>=? and
                (event_key LIKE 'session-phase:%' or kind like '%PREOPEN%') order by id desc limit 24""",(start,)):
            m=re.search(r"Admisión PAPER (GO|HOLD) · ([A-Z0-9_]+) · (\d\d:\d\d:\d\d) ART",b or "")
            rows.append([safe(k),safe(s),stamp(t),stamp(sent),bool(ack),n,list(m.groups()) if m else None])
        return rows
    observe("notifications",notification)
    def gateway():
        begin=time.monotonic()
        o=None
        from rc6_iol_market_gateway import IOLGatewayClient,iol_gateway_socket_path
        from rc6_ppi_shared_feed import ReadOnlyUnixFeedServer
        other=IOLGatewayClient(socket_path=iol_gateway_socket_path(path),timeout_seconds=4).owner_status()
        kids=other.get('registered_clients') or {}
        valid=all(type(kids.get(n,{}).get("pid"))==int and type(kids[n].get('proc_starttime'))==str
              and ReadOnlyUnixFeedServer.process_starttime(kids[n]['pid'])==kids[n]['proc_starttime'] for n in ("scanner","exit_reader"))
        if valid and other.get('provider')=='IOL_REST':
            budget=other.get("wire_budget") or {}
            o=dict(registered=["scanner","exit_reader"],authenticated=other.get("authenticated"),
                trade_stream_configured=other.get("trade_stream_configured"),wire_attempts=other.get("wire_attempts"),
                reads_per_minute=budget.get("capacity_per_minute"),rate_mode=budget.get("rate_mode"),
                initial_reads_per_minute=budget.get("initial_calls_per_minute"),rate_reason=budget.get("rate_reason"),
                rate_changes_total=budget.get("rate_changes_total"),collector_slots_per_minute=budget.get("collector_slots_per_minute"))
        report["owner_probe"]={"first_ms":round((time.monotonic()-begin)*1000,2),"first_pass":bool(o)}
        assert o and set(o["registered"])=={"scanner","exit_reader"}
        return {k:o.get(k) for k in ("authenticated","trade_stream_configured","wire_attempts",
            "reads_per_minute","rate_mode","initial_reads_per_minute","rate_reason","rate_changes_total",
            "collector_slots_per_minute")}
    observe("owner",gateway)
    def sqlshape():
        names=("paper_supervisor_state","paper_exit_reader_state","paper_notification_worker",
          "observer_state","paper_family_lifecycle","paper_family_lifecycle_events","candle_versions",
          "candle_dirty","universe_cycle_metrics","intraday_scalping_iol_cycles","market_snapshots",
          "paper_events","financial_instrument_catalog","paper_decisions","paper_positions",
          "decision_evidence_snapshots","iol_catalog_receipts","paper_fills","paper_equity_by_currency","scalping_candidates","paper_future_positions","intraday_scalping_worker_state","paper_caucion_cash_sweep_state")
        return {name:[x[1] for x in db.execute("PRAGMA table_info("+name+")")] for name in names}
    report["columns"]=sqlshape()
    def pulses():
        rows={}
        for name in ("paper_supervisor_state","paper_exit_reader_state","paper_notification_worker","observer_state","intraday_scalping_worker_state","paper_caucion_cash_sweep_state"):
            cols=[k for k in ("state","heartbeat_at","updated_at","last_cycle_at","cooldown_until","market_phase","session_state","process_state","last_market_data_at",
                    "market_status","phase","last_success_at","last_run_at","mode","real_orders_sent") if k in report["columns"][name]]
            if cols:
                row=db.execute("select "+",".join(cols)+" from "+name+" where id=1").fetchone()
                rows[name]={k:(stamp(v) if k.endswith(("_at","_until")) else v if type(v)==int else safe(v))
                            for k,v in zip(cols,row or [])}
        return rows
    observe("pulses",pulses)
    def recent():
        return [[safe(a),n,stamp(b)] for a,n,b in db.execute("""select event_type,count(*),max(event_at)
            from (select event_type,event_at from paper_events order by id desc limit 1200)
            where event_at>=? group by 1 limit 140""",(start,))]
    observe("recent",recent)
    def card():
        from rc6_trader_dashboard.views_home import admission_card
        m=admission_card(now)
        line=str(m)
        return dict(type=type(m).__name__,has_build=sys.argv[1][:12] in line,has_reason=check.reason in line,
          has_label="Admisión PAPER" in line,display=[x for x in ("GO","HOLD","Fuera de rueda","Preapertura","Recibo","Evaluado")
            if re.search(r"\b"+x+r"\b",line)])
    observe("dashboard_model",card)

    report["health"]=[[safe(c),safe(s),stamp(a),stamp(b)] for c,s,a,b in db.execute(
        "select component,state,checked_at,last_success_at from api_health where component like 'IOL%' limit 50")]
    report["db"]=[path.stat().st_size,Path(str(path)+"-wal").stat().st_size if Path(str(path)+"-wal").is_file() else 0]
    report["candles"]=list(db.execute("""select state,heartbeat_at,cursor,(select count(*) from candle_dirty),
        (select count(*) from market_snapshots where id>cursor) from candle_worker_state where id=1""").fetchone())
    assert report["candles"][0] in ("RUNNING","ERROR","STOPPED","BACKLOG")
    def workers():
        from cg_paper_workspace import checked_path,artifact_root
        from rc6_futures_visor import CONTRACTS
        data=read_object(checked_path(artifact_root(path)/"runtime-health.json"))
        assert data and data["market_provider"]=="IOL_REST" and data["mode"]=="PRODUCTION_PAPER"
        assert data["source_sha"]==sys.argv[1] and data["candidate_tree_sha"]==sys.argv[2]
        assert data["real_orders_sent"]==0 and data["real_routes"]=="NOT_CALLED"
        components={}
        for name,row in data["children"].items():
            assert re.fullmatch("[a-z_0-9]{1,42}",name)
            components[name]=[safe(row.get("state")),row.get("restarts"),row.get("spawn_failures"),stamp(row.get("started_at"))]
        result=dict(observed_at=stamp(data["recorded_at"]),children=components,visor_contracts=sorted(CONTRACTS))
        latest=db.execute("""SELECT event_at,detail FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
            WHERE event_type='A3_FUTURES_PAPER_SOURCE' ORDER BY julianday(event_at) DESC,id DESC LIMIT 1""").fetchone()
        if latest:
            content=json.loads(latest[1])
            assert set(content["observed_contracts"])<=set(CONTRACTS)
            result.update(visor_at=stamp(latest[0]),visor_state=safe(content["state"]),observed=len(set(content["observed_contracts"])))
        result.update(engine_data_pages=db.execute("PRAGMA page_count").fetchone()[0],
                      reserved_pages=db.execute("PRAGMA freelist_count").fetchone()[0],
                      page_size=db.execute("PRAGMA page_size").fetchone()[0])
        return result
    observe("workers",workers)
    def delta(a,b):
        if a and b:return round((datetime.fromisoformat(a)-datetime.fromisoformat(b)).total_seconds()*1000,3)
    def clock_check():
        keydb=list(db.execute("""select max(id) from universe_cycle_metrics""").fetchone())[0]
        return dict(through=keydb,observed=datetime.now(timezone.utc).isoformat(),
                   latest_execution=max((x[0] for x in db.execute(
                   "select max(filled_at) from paper_fills where source='PRODUCTION_PAPER'")),default=None))
    observe("clock_check",clock_check)
    def provider_events():
        attempts=[]
        for a,b,reason in db.execute("""select created_at,sent_at,kind from paper_notification_outbox where created_at>=?
            AND kind IN ('OPERATIONAL_HEALTH_RED','OPERATIONAL_HEALTH_RECOVERY') order by id desc limit 121""",(start,)):
            attempts.append([stamp(a),stamp(b),safe(reason)])
        return dict(attempts=attempts)
    observe("incidents",provider_events)

    def preopen():
        from rc6_preopen_freshness_audit import snapshot_path,previous_expected_byma_session
        from rc6_validation_runtime import IDENTITY
        obj=read_object(snapshot_path())
        expected=previous_expected_byma_session(local.date()).isoformat()
        metrics=obj.get("metrics") or {}
        return dict(at=stamp(obj.get("generated_at")),session=safe(obj.get("session_date_ar")),state=safe(obj.get("state")),
            match=all(marker.get(k) and obj.get(k)==marker.get(k) for k in IDENTITY),
            expected=expected,actual=safe(obj.get("expected_session_date")),
            fresh=obj.get("fresh_total"),target=obj.get("target_total"),stale_90=obj.get("stale_ge90_count"),
            depth=metrics.get("depth_counts"),reason=safe(metrics.get("reason")),unresolved=metrics.get("unresolved_target_total"),metric_keys=sorted(k for k in metrics if re.fullmatch("[a-z_0-9]{1,60}",k)))
    observe("preopen",preopen)
    def incident():
        return [[bool(z),stamp(a),stamp(p),stamp(t)] for z,a,p,t in db.execute(
            "SELECT incident_key,auth_at,first_pair_at,checked_at FROM paper_iol_health_incident WHERE id=1")]
    observe("incident",incident)
    def tally():
        return [[safe(kind),safe(st),num,stamp(first),stamp(last),ok] for kind,st,num,first,last,ok in db.execute(
            """SELECT kind,state,count(*),min(created_at),max(sent_at),sum(case when cast(message_id as integer)>0 then 1 else 0 end)
              FROM paper_notification_outbox WHERE created_at>=? GROUP BY kind,state LIMIT 120""",(start,))]
    observe("outbox_summary",tally)
    def snapshot_view():
        x=read_object(path.parent/"snapshots/latest.json")
        m=x.get("metrics") or {}
        return dict(generated=stamp(x.get("generated_at")),phase=safe(str(x.get("phase","")).upper()),
            state=safe(x.get("status")),mode=safe(x.get("mode")),guard=safe(x.get("paper_safety_status")),
            orders=x.get("real_orders_sent"),decisions=m.get("decisions_observed"),closed=m.get("closed_operations"))
    observe("snapshot",snapshot_view)

    def scalp_proof():
        rows=[]
        for key,obs,features,why,gate,detail,esh,e in db.execute("""select d.decision_key,d.decided_at,d.features_json,
               g.reason,g.final_result,g.detail_json,e.payload_sha256,e.payload_json
               from paper_decisions d join trade_gate_evaluations g using(decision_key)
               left join decision_evidence_snapshots e using(decision_key) where d.source='PRODUCTION_PAPER'
               and d.decided_at>=? and (d.decision_key glob 'SCALPING:*' or g.reason like 'EXIT_%')
               and d.action='BUY' order by d.id limit 601""",(start,)):
            parts=key.split(":")
            scalp=parts[0]=="SCALPING"
            sym=parts[1]
            ident=parts[1:6] if scalp else [sym,parts[2],parts[5],parts[4],parts[3]]
            f=json.loads(features)
            body=json.loads(detail or '{}')
            ex=body.get("exit_admission") or {}
            v=dict(key=list(map(safe,ident)),at=stamp(obs),reason=safe(why),result=safe(gate),
                trigger=scalp,quote_digest_ok=bool(e and hashlib.sha256(e.encode()).hexdigest()==esh),
                gate_clock=stamp(ex.get("evaluated_at")),reader_state=safe(ex.get("reader_state")),
                reader_ms=delta(ex.get("evaluated_at"),ex.get("reader_heartbeat_at")),
                supervisor_ms=delta(ex.get("evaluated_at"),ex.get("supervisor_heartbeat_at")),
                max_silence=ex.get("max_silence_seconds"))
            if scalp:
                signal=db.execute("select payload_json,payload_sha256 from decision_evidence_snapshots where decision_key=?",
                    (f.get("signal_snapshot_key"),)).fetchone()
                event=stamp(":".join(parts[6:]))
                v.update(signal_at=event,elapsed_ms=delta(event,obs),snapshot=f.get('scalping_book_snapshot_id'))
                if signal:
                    raw,sha=signal
                    a=json.loads(raw)
                    q=a['quote_used']
                    m=a['runtime']
                    v.update(digest_ok=hashlib.sha256(raw.encode()).hexdigest()==sha==f.get('signal_snapshot_sha256'),
                         source_ok=m.get('git_sha')==sys.argv[1],at_key=stamp(a['decision_at'])==event==stamp(a['signal_at']),
                         real_off=m.get("real_money_authorized") is False,
                         native_quote=stamp(q.get("observed_at")),native_book=stamp(q.get("book_at")),
                         native_trade=stamp(q.get("trade_at")),native_id=q.get('market_snapshot_id'),
                         samples=len((a["inputs_used"].get("entry_signal_inputs") or {}).get("price_samples") or []),
                         identity=[q.get(n) for n in ("symbol","asset_class","market","currency","settlement")]==ident)
                x=list(db.execute("""select id,observed_at,book_at,trade_at,ask,bid,ask_size,bid_size from market_snapshots
                    where symbol=? and asset_class=? and market=? and currency=? and settlement=? and id>=? order by id limit 2""",
                    [*ident,v["snapshot"]]))
                if x:
                    v.update(same_row=x[0][0]==v["snapshot"] and x[0][1]==obs,book_age_ms=delta(event,x[0][2]))
                    if len(x)>1:
                        v.update(next_id=x[1][0],next_after_signal_ms=delta(x[1][1],event),next_after_obs_ms=delta(x[1][1],obs),
                                 changed_fields=[n for n,l,r in zip(("BOOK","TRADE","ASK","BID","ASK_SIZE","BID_SIZE"),x[0][2:],x[1][2:]) if l!=r])
            rows.append(v)
        return dict(rows=rows,truncated=len(rows)>600)
    observe("scalp_proof",scalp_proof)
    def replay_budget():
        from rc6_dynamic_universe.iol_capacity import read_cycles,safe_iol_capacity
        t=datetime.fromisoformat('2026-12-14T14:08:19.008191+00:00')
        cycles=read_cycles(db,through=t)
        cap=safe_iol_capacity(cycles,as_of=t)
        m=cap.get("observation",{})
        return dict(at=t.isoformat(),status=safe(cap["status"]),why=[safe(v) for v in cap["reason_codes"]],
            safe=cap["safe_limit"],cycles=[[stamp(v["started_at"]),stamp(v["finished_at"]),v.get("complete"),
               v.get("authenticated"),v.get("subscribed"),v.get("wire_attempts"),v.get("rate_limited_attempts")] for v in cycles],
            evidence=cap.get("evidence_digest"),observation={k:m.get(k) for k in ("funded_batch_limit","sustained_pair_count",
                "distinct_pairs_per_cycle","fresh_measured_identities","minimum_useful_batch","safety_fraction","safety_reserved")})
    observe("replay_budget",replay_budget)


    def fees():
        from rc6_performance.costs import VersionedPaperCostContract
        from cd_spot_ledger import entry_terms
        outcomes=[]
        for position in db.execute("""select * from paper_positions where source='PRODUCTION_PAPER' and opened_at>=?
               and asset_class in ('ACCIONES','CEDEARS','ETFS','OPCIONES') order by opened_at limit 501""",(start,)):
            row=dict(position)
            fills=db.execute("select id,price,quantity,costs,side,filled_at from paper_fills where paper_id=? order by id limit 51",(row["paper_id"],)).fetchall()
            econ=json.loads(row['features_json'])['economics']
            diag=econ['cost_contract']
            policy=VersionedPaperCostContract.from_diagnostic(diag)
            original=Decimal(fills[0][2])
            row['quantity']=str(original)
            multiplier=entry_terms(row)[3]
            purchase=Decimal(fills[0][1])*original*multiplier
            opened=datetime.fromisoformat(row['opened_at'])
            assert fills[0][4]=='BUY_SIMULATED' and stamp(fills[0][5])==opened.isoformat()
            sold=Decimal(0)
            for fid,px,qty,paid,side,t in fills:
                q=Decimal(qty)
                gross=q*Decimal(px)*multiplier
                regular=policy.leg_cost(gross,decision_at=t)
                if side=='BUY_SIMULATED':
                    fee,rebate=regular,Decimal(0)
                else:
                    assert side=='SELL_SIMULATED'
                    same=opened.astimezone(TZ).date()==datetime.fromisoformat(t).astimezone(TZ).date()
                    fee,rebate=policy.sale_cost(buy_notional=purchase,sell_notional=gross,buy_quantity=original,sell_quantity=q,
                       sold_quantity=sold,bought_at=opened,decision_at=t,intraday_eligible=econ['intraday_rebate_eligible'] and same)
                    sold+=q
                outcomes.append(dict(id=fid,symbol=safe(row["symbol"]),side=safe(side),full=str(regular),rebate=str(rebate),
                    booked=str(Decimal(paid)),checked=fee==Decimal(paid) and fee+rebate==regular,policy=diag.get("policy_sha256"),
                    identity=policy.market_data_identity==tuple(row[k] for k in ("symbol","asset_class","market","currency","settlement")),
                    eligibility=econ["intraday_rebate_eligible"]))
        return outcomes
    observe("fee_check",fees)
    def sizing():
        rows=[]
        for sym,t,key,why,detail in db.execute("""select d.symbol,d.decided_at,d.decision_key,g.reason,g.detail_json
          from paper_decisions d join trade_gate_evaluations g using(decision_key)
          where d.source='PRODUCTION_PAPER' and d.action='BUY' and d.decided_at>=?
          and g.reason like 'Portón patrimonial/liquidez%' order by d.id limit 1001""",(start,)):
            d=json.loads(detail)
            b=d.get("concurrent_risk_before") or {}
            keys=("qty_by_risk","qty_by_cash","qty_by_liquidity","qty_by_position_cap","qty_by_total_cap","per_trade_risk_budget","risk_budget")
            keys2=("soft_stop_budget","remaining_before_candidate","open_stop_risk","realized_loss_consumed")
            out={k:str(Decimal(str(w[k]))) for w,ks in [(d,keys),(b,keys2)] for k in ks if w.get(k)!=None}
            rows.append([safe(sym),stamp(t),key.startswith("SCALPING:"),safe(why),out])
        return rows
    observe("sizing",sizing)

    def fund_ledger_risk():
        from rc6_fund_paper_runtime import _native_redemption_schedule
        from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
        from de_concurrent_risk_capacity_hf6 import capacity
        from co_market_sessions_hf6 import byma_eod_publication_floor
        from dataclasses import asdict
        entries=[]
        live=Decimal("0")
        actual=Decimal("0")
        candidate=None
        for ticker,lid,st,submitted,ts,paid,redeemed,amt,opening in db.execute("""
             SELECT l.instrument,l.lifecycle_id,l.state,e.occurred_at,r.occurred_at,p.occurred_at,p.amount,e.amount,e.detail_json
             FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e ON e.lifecycle_id=l.lifecycle_id
             AND e.to_state='SUBSCRIBE_REQUESTED'
             LEFT JOIN paper_family_lifecycle_events r ON r.lifecycle_id=e.lifecycle_id AND r.to_state='REDEEM_REQUESTED'
             LEFT JOIN paper_family_lifecycle_events p ON p.lifecycle_id=e.lifecycle_id AND p.to_state='REDEEMED'
             WHERE l.family='FCI' AND l.currency='ARS' AND l.lifecycle_id glob ? AND (p.occurred_at>=? OR p.occurred_at IS NULL)
             ORDER BY e.occurred_at LIMIT 101""",(FCI_PARKING_PREFIX+"*",start)):
            item=json.loads(opening)["fci_entry_v1"]
            assert item["real_routes_used"]==[]
            money=-Decimal(amt)
            assert money>0
            if paid: actual+=max(Decimal("0"),money-Decimal(redeemed))
            else: live+=money
            if submitted>=start:candidate=money
            due=_native_redemption_schedule(opening,ts) if ts else {}
            terms=item["redemption_terms"]
            entries.append(dict(symbol=safe(ticker),state=safe(st),requested=stamp(submitted),principal=str(money),
                days=terms["business_days"],redeem_time=stamp(ts),paid=stamp(paid),
                rate=str(Decimal(item["risk_inputs"]["risk_pct"])),base=str(Decimal(item["capital_ars"])),
                full_day=stamp(byma_eod_publication_floor(datetime.fromisoformat(ts or submitted)).isoformat()),
                earliest_clock=safe(item["paper_policy"]["settlement_hhmm"].replace(":",".")),dates=due))
        assert len(entries)<101
        rows=db.execute("""select currency,baseline_equity,limit_pct,state,evaluated_at,latched_at
                          from paper_daily_risk where day=?""",(local.date().isoformat(),)).fetchall()
        hard=Decimal(os.getenv("MAX_DAILY_LOSS_PCT","2.5"))
        soft=Decimal(os.getenv("PAPER_DAILY_SOFT_STOP_PCT",str(hard)))
        data=dict(entries=entries,principal=str(live),fund_losses=str(actual),soft=str(soft),hard=str(hard),
                  gates=[[safe(cr),safe(st),stamp(t),stamp(p)] for cr,base,limit,st,t,p in rows])
        active=0
        for tbl in ("paper_positions","paper_future_positions"):
            source=" AND source='PRODUCTION_PAPER'" if tbl=="paper_positions" else ""
            active+=db.execute("SELECT count(*) FROM "+tbl+" WHERE currency='ARS' AND (closed_at IS NULL OR closed_at>=?)"+source,(start,)).fetchone()[0]
        data["other_positions_or_closures"]=active
        for cr,base,limit,st,t,p in rows:
            if cr!="ARS" or not base or not candidate or st!="READY" or not soft<=hard or hard!=Decimal(limit):continue
            snapshot=capacity(baseline_equity=base,soft_stop_pct=soft,realized_loss_consumed=actual,
                               open_stop_risk=live,candidate_stop_risk=candidate)
            data["fund_only_upper_bound"]={k:str(v) if isinstance(v,Decimal) else v for k,v in asdict(snapshot).items()}
        return data
    observe("fund_risk",fund_ledger_risk)


    def deals():
        checked=[]
        for row in db.execute("""select symbol,asset_class,currency,settlement,opened_at,closed_at,status,entry_price,entry_cost,
             quantity,stop_price,target_price,exit_price,exit_cost,gross_pnl,net_pnl,close_reason,max_favorable,max_adverse,
             json_extract(features_json,'$.execution_style'),json_extract(features_json,'$.scalping_max_hold_minutes'),
             json_extract(features_json,'$.entry_book_binding.snapshot_id'),json_extract(features_json,'$.candidate_stop_risk'),
             paper_id,market from paper_positions where source='PRODUCTION_PAPER' and (opened_at>=? or closed_at>=?) order by opened_at limit 501""",(start,start)):
            q=list(row)
            fills=[]
            for f in db.execute("""select f.id,f.filled_at,f.side,f.price,f.quantity,f.costs,f.slippage,b.book_at,b.book_json,b.quantity
                from paper_fills f left join paper_book_consumption b on f.id=b.fill_id
                where f.paper_id=? and f.source='PRODUCTION_PAPER' order by f.id limit 51""",(q[23],)):
                b=json.loads(f[8] or '{}')
                fills.append([f[0],stamp(f[1]),safe(f[2]),*[str(Decimal(x)) for x in f[3:7]],stamp(f[7]),delta(f[1],f[7]),
                    Decimal(f[4])==Decimal(f[9]) if f[9] else False,{k:str(Decimal(b[k])) for k in ("bid","ask","bid_size","ask_size") if b.get(k)!=None}])
            vals={k:str(Decimal(q[n])) if q[n]!=None else None for n,k in zip([*range(7,16),17,18,22],
                ["entry_price","entry_cost","quantity","stop","target","exit_price","exit_cost","gross","net","mfe","mae","risk"])}
            checked.append(dict(key=list(map(safe,(q[0],q[1],q[24],q[2],q[3]))),opened=stamp(q[4]),closed=stamp(q[5]),
                 status=safe(q[6]),values=vals,reason=safe(q[16]),strategy=safe(q[19]),max_hold=q[20],row=q[21],fills=fills))
        return checked
    observe("deals",deals)
    def reader_holds():
        result=[]
        for s,t,body in db.execute("""SELECT symbol,decided_at,json_extract(features_json,'$.exit_admission') from paper_decisions
              where source='PRODUCTION_PAPER' and decided_at>=? and action='HOLD' and features_json like '%exit_admission%'
              order by id limit 600""",(start,)):
            if not body:continue
            obj=json.loads(body)
            at=obj.get("evaluated_at")
            result.append([safe(s),stamp(t),stamp(at),safe(obj.get("reason")),safe(obj.get("reader_state")),obj.get("max_silence_seconds"),
                    delta(at,obj.get("reader_heartbeat_at")),delta(at,obj.get("supervisor_heartbeat_at"))])
        return result
    observe("reader_holds",reader_holds)


    assert state()==("PRODUCTION_PAPER",0)
    db.rollback()
    print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report),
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
    units=[PREOPEN,IOL_HEALTH,INMARKET,"porota-candle-integrity-rc6.service","porota-local-eod-history-rc6.service","porota-snapshot-postclose-rc6.service","porota-byma-morning-watch-rc6.service","porota-snapshot-preopen-rc6.service","porota-iol-shadow-collector-rc6.service"]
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
        keys="Id LoadState ActiveState SubState Result LastTriggerUSec NextElapseUSecRealtime ExecMainStartTimestamp ExecMainExitTimestamp ExecMainStatus"
        r=run(["/usr/bin/systemctl","show","--no-pager","--property="+keys.replace(" ",","),*timed])
        report["systemctl"]=r.returncode
        report["units"]={}
        for block in r.stdout.strip().split("\n\n"):
            v=dict(l.split("=",1) for l in block.splitlines() if "=" in l)
            if v.get("Id") in timed:report["units"][v["Id"]]={k:v[k][:72] for k in keys.split() if k in v}
    except Exception as exc:report["systemctl"]=type(exc).__name__
    try:
        r=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-14 11:25:00 UTC","-n","300",
              *["--unit="+u for u in units]])
        lines=r.stdout.splitlines()
        report["journal"]={"code":r.returncode,"sampled":len(lines),"receipts":[]}
        for line in lines:
            try:
                event=json.loads(line)
                d=json.loads(event.get("MESSAGE",""))
                if d.get("schema")!="porota.rootless.job.v1" or d.get("unit") not in units:continue
                item=fields(d,"unit state exit_code failure_signature preopen_red_checks preopen_red_reasons")
                item["at"]=datetime.fromtimestamp(int(event["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
                item["match"]=d.get("source_sha")==SOURCE and d.get("image_id")==IMAGE
                item["commands"]=[fields(c,"result source exit_code http_status") for c in d.get("commands",[]) if type(c)==dict][:5]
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
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        if (current["operating_mode"],current["execution_mode"],current["shadow_isolated"],
                current["real_orders_sent"])!=("PRODUCTION_PAPER","SIMULATION",True,0):
            raise ValueError("PAPER_GUARD_MISMATCH")
        for role in ("observer","dashboard","shadow"):
            if manager.check_role(current, role)["State"].get("Running") is not True:
                raise ValueError("ROLE_NOT_RUNNING")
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
        payload["schedule"]=scheduler(user,current)
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,OBSERVER,timeout=50)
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
        from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics
        pulse=observe_runtime_metrics(manager,current)
        assert pulse["state"]=="OBSERVED" and pulse["real_orders_sent"]==0
        assert pulse["provider_traffic_generated"]==0 and pulse["read_only"] is True
        obs=pulse["containers"]["observer"]
        shadow=pulse["containers"]["shadow"]
        ctr=obs["controller"]
        workers=ctr["workers"]
        status=shadow["dynamic_shadow"]
        payload["postflight"]=dict(
            observed_at=pulse["observed_at"],source_sha=pulse["source_sha"],
            controller=ctr["state"],roles_match=ctr["roles_match"],fresh=ctr["fresh_within_120s"],
            workers={k:dict(alive=v["pid_alive"],state=v["state"]) for k,v in workers.items()},
            shadow_worker=shadow["worker"]["state"],shadow_alive=shadow["worker"]["pid_alive"],
            shadow_idle=status["idle"],shadow_status=status["status"],publication=status.get("publication_window"),cold_queue=status["cold_queue"],
            gateway=obs["gateway_control"],candles=obs["hot"]["candles"],catalog=obs["hot"]["catalog_refresh"],
            hot=obs["hot"]["state"],cold=obs["cold"]["state"],orders=obs["hot"]["real_orders_sent"],
            containers={k:dict(state=v["state"],oom=v["cgroup"]["memory_events"]["oom"],
                killed=v["cgroup"]["memory_events"]["oom_kill"]) for k,v in pulse["containers"].items()})
        # Keep raw logs on the host. Emit counts of exceptions and HTTP failures only.
        import subprocess
        from datetime import datetime,timezone
        cutoff=datetime.fromisoformat(INSTALLED).astimezone(timezone.utc).isoformat().replace("+00:00","Z")
        payload["postflight"]["logs"]={}
        for role in ("observer","dashboard","shadow"):
            unit=current["roles"][role]
            assert re.fullmatch("[0-9a-f]{64}",unit)
            command=("/usr/bin/docker","--host",f"unix://{user.socket}","logs","--timestamps","--since",cutoff,
                     "--tail","10000",unit)
            try:
                output=subprocess.run(command,cwd="/",env=user.environment(),capture_output=True,timeout=5)
                if output.returncode or len(output.stdout)+len(output.stderr)>8*1024*1024:
                    raise ValueError("LOG_READ_LIMIT")
                lines=(output.stdout+b"\n"+output.stderr).decode("utf-8","replace").splitlines()
                counts={"http_401_403_429":r'HTTP/[0-9.]+[" ]+(?:401|403|429)(?: |$)', "traceback":r"Traceback \(most recent call last\)",
                    "critical":r"(?i)(?:^|\s)(?:FATAL|CRITICAL|ERROR)(?:\s|:|$)",
                    "http5xx":r'HTTP/[0-9.]+[" ]+5[0-9]{2}(?: |$)',
                    "sqlite":r"sqlite3\.(?:Database|Operational|Integrity|Programming)Error",
                    "memory":r"MemoryError|out of memory|no space left on device"}
                payload["postflight"]["logs"][role]=dict(state="OBSERVED",since=cutoff,
                    lines=sum(bool(line) for line in lines),may_be_truncated=sum(bool(x) for x in lines)>=10000,
                    counts={k:sum(bool(re.search(rx,line)) for line in lines) for k,rx in counts.items()})
                if role=="observer":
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
                            frames[-1]["category"]=next((x for x in ("GATEWAY","UNAVAILABLE","TIMEOUT","TIMED OUT","REFUSED","RESOURCE","MEMORY","PIPE","RESET","CLOSED","SQLITE") if x in line.upper()),None)
                    payload["postflight"]["logs"][role]["trace_summary"]=frames[-8:]
            except (ValueError,OSError,subprocess.TimeoutExpired):
                payload["postflight"]["logs"][role]=dict(state="READ_FAILED")
        latest,_=read_release_state(user)
        if current != latest or database_snapshot(ROOT / DB_RELATIVE) != current["database"]:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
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
    assert coordinates["deployment_sha"] == "bfeaf6bec2c87694656ce8203cfd67aead0e228f" and coordinates["source_tree"] == "fd386d15c451ec2a49f9fd7b2d93101b0855d949"
    assert coordinates["source_sha"] == "a1f8a7c0816e733cd2723a5c199f654cb207608c" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:741ff39a04005201db0536c023d221872264c341e365e2e6954d1ef5637d67b7" and coordinates["attempt"]=="49210393429-1"
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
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
    report=receipt["chunks"][0]["report"]
    missing=[k for k,v in report.items() if isinstance(v,dict) and v.get("state")=="NO_VERIFICADO"]
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
