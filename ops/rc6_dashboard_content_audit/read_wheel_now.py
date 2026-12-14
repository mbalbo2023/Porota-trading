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
        from scripts.porota_rootless_host import observe_iol_owner
        o=observe_iol_owner(str(path))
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
    def nav():
        file=Path("/app/data/market/iol_family_reference_latest.json")
        assert file.is_file() and not file.is_symlink() and file.stat().st_size<4194304
        native=_read(file)
        assert native["real_money_authorized"] is False
        keys={k:set(native.get(k,{})) for k in ("fci_nav_histories","fci_nav_reads","fci_asset_references")}
        report["fund_sets"]={k:len(v) for k,v in keys.items()}
        report["attempts_without_history"]=dict(Counter(safe((native["fci_nav_reads"].get(k) or {}).get("state") or "UNKNOWN")
            for k in keys["fci_nav_reads"]-keys["fci_nav_histories"]))
        rows=[]
        for symbol,history in native.get("fci_nav_histories",{}).items():
            series=observed_history(history,symbol,history["currency"],now)
            day=max(series,default=None)
            from rc6_fund_nav_history import nav_attempt
            observed=nav_attempt(native.get("fci_nav_reads",{}).get(symbol),symbol,history["currency"],now,history)
            rows.append([safe(symbol),safe(history["currency"]),day,stamp(series[day]["known_at"]) if day else None,
                stamp(history["last_read_at"]),safe(history.get("last_read_state")),history.get("cafci_class_id"),observed])
        return rows
    observe("nav",nav)
    def m2_evidence():
        from rc6_validation_projection import read
        from rc6_validation_dynamic import _observer_evidence,_iol_coverage,iol_read_check
        from rc6_validation_runtime import technical_observations
        a=_observer_evidence(path)
        clock=datetime.now(timezone.utc)
        assert a["mode"]=="PRODUCTION_PAPER" and a["real_orders_sent"]==0
        safety=technical_observations(path.parent.parent,a,marker,clock)["M1"]
        coverage=_iol_coverage(path.parent.parent, now=clock, release=marker)
        sign=iol_read_check(coverage,safety,marker,clock)
        screen=read()["current_review"]["milestones"]["M2"].get("context_evidence",{}).get("iol_coverage") or {}
        def slim(item):
            return {k:item[k] for k in ("status","observed_at","observed","target","missing_keys","extra_keys","previous_keys",
                    "ambiguous_keys","unresolved_keys","generation_started_at","generation","last_capture_at") if k in item}
        return dict(as_of=clock.isoformat(),cache=slim(coverage),read_check=slim(sign),screen=slim(screen))
    observe("m2",m2_evidence)

    def fund_activity():
        from rc6_fund_paper_runtime import _native_gate
        status="IN_WINDOW_AND_INTENT"
        try:_native_gate(now)
        except ValueError as e:status=safe(str(e))
        f=Path("/app/data/market/iol_family_reference_latest.json")
        assert f.is_file() and not f.is_symlink() and f.stat().st_size<8388608
        native=_read(f)
        assert native["real_money_authorized"] is False
        reads=native.get("fci_nav_reads",{})
        assert len(reads)<3000
        references=native.get("fci_asset_references",{})
        histories=native.get("fci_nav_histories",{})
        records=[]
        for key,v in reads.items():
            records.append([safe(key),safe(v.get("requested_currency") or v.get("currency")),stamp(v["attempted_at"]),
                safe(v.get("stage")),safe(v.get("state")),safe(v.get("reason")),key in references,key in histories])
        data=[[safe(t),safe(c),safe(s),stamp(when)] for t,c,s,when in db.execute(
            "SELECT ticker,currency,status,last_seen_at FROM financial_instrument_catalog WHERE instrument_type='FCI' limit 3000")]
        ticks=[]
        for ts,detail in db.execute("""select event_at,case when length(detail)<200000 then detail end from paper_events
          INDEXED BY idx_shadow_event_type_at_jd where event_type='FCI_PAPER_TICK'
          and julianday(event_at)>=julianday(?) order by julianday(event_at) desc,id desc limit 5""",(start,)):
            d=json.loads(detail)
            items=[]
            for m in d.get("instrument_results",[]):
                assert m.get("real_routes_used",[])==[]
                items.append([safe(m.get(k)) for k in ("symbol","state","code","lifecycle_state",
                    "expected_valuation_date","nav_valuation_date","nav_attempt_state")]+[m.get("redemption_business_days")])
            ticks.append([stamp(ts),safe(d.get("state")),d.get("unevaluated_instruments"),d.get("truncated_instruments"),items])
        return dict(gate=status,reads=records,catalog=data,ticks=ticks,
                    collector={k:safe(native.get("fci_collection",{}).get(k)) for k in ("symbol","state","stage","reason")},
                    broker_inventory=len(native.get("fci",[])))
    observe("fund_activity",fund_activity)
    def lifecycle():
        def pub(v):return hashlib.sha256(v.encode()).hexdigest()[:16]
        events=[[pub(lid),safe(f),safe(b),safe(a),stamp(ts),str(Decimal(x))] for lid,f,b,a,ts,x in db.execute("""
            SELECT lifecycle_id,family,from_state,to_state,occurred_at,amount FROM paper_family_lifecycle_events
            WHERE occurred_at>=? order by occurred_at DESC LIMIT 501""",(start,))]
        states=[[pub(lid),safe(f),safe(i),safe(c),safe(a),stamp(ts),str(Decimal(x))] for lid,f,i,c,a,ts,x in db.execute("""
            SELECT lifecycle_id,family,instrument,currency,state,updated_at,ledger_total FROM paper_family_lifecycle
            ORDER BY updated_at DESC LIMIT 501""")]
        return dict(events=events,states=states,truncated=501 in (len(states),len(events)))
    observe("lifecycle",lifecycle)
    def balances():
        from rc6_trader_dashboard.projection import Store,Projection
        from bt_caucion_paper import pending_proceeds
        with Store(path,now=now) as view:
            assert view.connection.execute("PRAGMA query_only").fetchone()[0]==1
            view.connection.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
            marks={}
            for v in Projection(view).balances().rows:
                cur=safe(v["currency"])
                pending=pending_proceeds(None,now,cur,connection=view.connection)
                marks[cur]=dict(measured=stamp(v["measured_at"]),state=safe(v["valuation_state"]),
                       reconciled=v["reconciliation_state"]=="Conciliado",delta=v.get("reconciliation_delta"),
                       pending=str(v["pending_proceeds"]),computed_pending=str(pending),stale=v["stale_positions"])
            assert not view.errors and marks
        current=[[safe(cur),stamp(t),Decimal(cash)>0,Decimal(exposure)>0,str(Decimal(pending)),str(Decimal(pnl))]
            for cur,t,cash,exposure,pending,pnl in db.execute("""SELECT currency,measured_at,cash,exposure,pending_proceeds,realized_pnl
                FROM paper_equity_by_currency WHERE id IN (SELECT MAX(id) FROM paper_equity_by_currency GROUP BY currency)""")]
        return dict(marks=marks,current=current)
    observe("balances",balances)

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

    def futures_read():
        from rc6_futures_visor import CONTRACTS, SOURCE, book_clock_error
        receipt={"snapshots":{},"evidence":{},"source":safe(SOURCE)}
        for sym in sorted(CONTRACTS):
            rows=db.execute("""select observed_at,trade_at,book_at,bid,ask,bid_size,ask_size,opening_block_reason from market_snapshots
                where symbol=? and metadata_source=? and source='PRODUCTION_PAPER' and observed_at>=? order by id desc limit 4""",
                    (sym,SOURCE,start)).fetchall()
            receipt["snapshots"][safe(sym)]=[[stamp(t),stamp(tr),stamp(b),str(Decimal(bid)),str(Decimal(ask)),str(Decimal(bs)),
                        str(Decimal(az)),safe(hold)] for t,tr,b,bid,ask,bs,az,hold in rows]
        events=[[safe(ev),stamp(t)] for ev,t in db.execute("""select event_type,event_at from paper_events 
               where event_type in ('A3_FUTURES_PAPER_SOURCE','A3_FUTURES_PAPER_TICK_FAILED') and event_at>=?
               order by id desc limit 16""",(start,))]
        receipt["events"]=events
        transitions=[]
        for ts,body in db.execute("""SELECT event_at,detail FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                  WHERE event_type='A3_FUTURES_PAPER_SOURCE' and julianday(event_at)>=julianday(?)
                  ORDER BY julianday(event_at) DESC,id DESC LIMIT 101""",(start,)):
            event=json.loads(body)
            assert set(event["observed_contracts"])<=set(CONTRACTS)
            transitions.append([stamp(ts),safe(event["state"]),event["observed_contracts"]])
        receipt["changes"]=transitions
        receipt["terms"]={k:[str(v.cash_multiplier),str(v.minimum_quantity),str(v.quantity_step),safe(v.paper_margin_policy),
             str(v.paper_margin_rate)] for k,v in CONTRACTS.items()}
        receipt["positions"]=[[safe(s),safe(state),stamp(o),stamp(cl),str(Decimal(q)),str(Decimal(marg)),stamp(last)]
            for s,state,o,cl,q,marg,last in db.execute("""select symbol,status,opened_at,closed_at,quantity,margin_reserved,last_book_at
             from paper_future_positions where opened_at>=? or closed_at is null or closed_at>=? limit 51""",(start,start))]
        return receipt
    observe("a3",futures_read)
    def dlr_clock():
        from rc6_futures_visor import CONTRACTS, book_clock_error
        out=defaultdict(list)
        faults=Counter()
        cutoff=0
        for key,ts,sha,payload in db.execute("""select decision_key,captured_at,payload_sha256,
            case when length(payload_json)<=524288 then payload_json end from decision_evidence_snapshots
            where captured_at>=? and (decision_key glob 'futures-dlr-paper-v1:*' or decision_key glob 'PAPER_FUTURE_*'
            or decision_key glob 'PAPER_ADMISSION:futures-dlr-paper-v1:*') order by captured_at desc limit 151""",(start,)):
            cutoff+=1
            if not payload or hashlib.sha256(payload.encode()).hexdigest()!=sha:
                faults["DIGEST_OR_SIZE"]+=1
                continue
            obj=json.loads(payload)
            q=obj.get("quote_used") or obj.get("quote") or {}
            symbol=q.get("symbol")
            if symbol not in CONTRACTS:
                faults["NO_CONTRACT"]+=1
                continue
            ev=q.get("a3_book_evidence") or {}
            if not ev:
                faults["NO_ANCHOR"]+=1
                continue
            at=datetime.fromisoformat(ts)
            err=book_clock_error(q,at,book_seconds=int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS","120")),
                            trade_seconds=int(os.getenv("PAPER_TRADE_MAX_AGE_SECONDS","900")))
            if err:faults[safe(err)]+=1
            out[symbol].append(dict(ts=stamp(ts),quote_at=stamp(q.get("observed_at")),trade_at=stamp(q.get("trade_at")),
                book_at=stamp(q.get("book_at")),bid=str(Decimal(str(q["bid"]))),ask=str(Decimal(str(q["ask"]))),
                size=[str(Decimal(str(q[k]))) for k in ("bid_size","ask_size")],anchor=safe(ev.get("anchor_symbol")),
                anchor_sequence=ev.get("anchor_sequence"),anchor_trade_at=stamp(ev.get("anchor_trade_at")),
                anchor_received=stamp(ev.get("anchor_received_at")),sequence=ev.get("sequence"),previous=ev.get("previous_sequence"),
                release=(obj.get("runtime") or {}).get("git_sha")==sys.argv[1],verdict=safe(err or "CLOCK_VALID"),
                session=hashlib.sha256(str(ev.get("session")).encode()).hexdigest()[:12]))
        return dict(checked=cutoff,truncated=cutoff==151,issues=faults,proof=out)
    observe("dlr",dlr_clock)
    def dlr_sizing_bound():
        from rc6_futures_visor import CONTRACTS
        from rc6_ppi_future_contract_policy import standard_dlr_terms
        at,cash,equity=db.execute("""SELECT measured_at,cash,equity FROM paper_equity_by_currency WHERE currency='ARS'
                    ORDER BY id DESC LIMIT 1""").fetchone()
        capital=min(Decimal(os.getenv("PAPER_INITIAL_CAPITAL_ARS","1000000")),max(Decimal("0"),Decimal(equity)))
        by_position=capital*Decimal(os.getenv("PAPER_MAX_POSITION_PCT","0.25"))
        by_total=capital*Decimal(os.getenv("PAPER_MAX_TOTAL_EXPOSURE_PCT","0.60"))
        by_trade=capital*Decimal(os.getenv("PAPER_RISK_PER_TRADE","0.002"))
        out=dict(capital=str(capital),position_limit=str(by_position),total_limit=str(by_total),
            single_risk=str(by_trade),measured=stamp(at),quotes={})
        for sym,contract in CONTRACTS.items():
            data=report.get("a3",{}).get("snapshots",{}).get(sym,[])
            if not data:continue
            capture,trade,book,bid,ask,bs,az,reason=data[0]
            notional=contract.notional(Decimal(ask),contract.quantity_step)
            out["quotes"][sym]=dict(quote=capture,trade=trade,expiry=stamp(standard_dlr_terms(sym,visor=True)["expires_at"]),
                minimum_before_costs=str(notional),position_possible=by_position>=notional,
                total_possible=by_total>=notional,cash_possible=Decimal(cash)>=notional)
        return out
    observe("dlr_sizing",dlr_sizing_bound)

    def key5(item):
        if not isinstance(item,(list,tuple)) or len(item)!=5:return ()
        return tuple(safe(v) for v in item)
    def compact(v,depth=0):
        if v is None or type(v) in (int,float,bool):return v
        if depth>=6:return None
        if isinstance(v,str):
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9T:.Z+-]{5,44}",v):return stamp(v)
            if re.fullmatch("[0-9a-f]{64}",v):return v[:16]
            return safe(v)
        if isinstance(v,list):return [compact(x,depth+1) for x in v[:32]]
        if isinstance(v,dict):
            return {k:compact(x,depth+1) for k,x in list(v.items())[:90]
                    if re.fullmatch(r"[A-Za-z0-9_./:-]{1,86}",k) and not re.search(
                    "password|credential|client|token|session_id|account|user_id|raw|debug|detail|message|cookie|bearer|path",k,re.I)}
    def subset(d,ks):return {k:compact(d[k]) for k in ks.split() if k in d}
    def cap(x):
        return subset(x,"status safe_limit shared_global_slots recommended_limit reason_codes expires_at generated_at observation completed_cycles max_cycle_gap_seconds evidence_digest configuration_fingerprint live_evidence_digest")
    def telemetry():
        from rc6_iol_market_gateway import IOLGatewayClient,iol_gateway_socket_path
        from rc6_dynamic_universe.iol_capacity import safe_iol_capacity,read_cycles,read_paper_selection
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import read_live_selection
        from types import SimpleNamespace
        m=IOLGatewayClient(socket_path=iol_gateway_socket_path(path),timeout_seconds=1).owner_status()
        assert m["provider"]=="IOL_REST"
        at=datetime.now(timezone.utc)
        cycles=read_cycles(db,through=now)
        raw=safe_iol_capacity(cycles,as_of=now)
        group,plan=read_paper_selection(SimpleNamespace(path=path),m,as_of=at)
        live=read_live_selection(artifact_root(path)/"dynamic-shadow",as_of=at)
        result=dict(measured=at.isoformat(),gateway=subset(m,"authenticated trade_stream_state wire_attempts rate_limited_attempts catalog_scope_state planned_exit_calls_per_minute exit_wire_plan wire_budget wire_usage trade_coverage"),
           snapshot_capacity=cap(raw),recheck_capacity=cap(group),bound=bool(plan),published=subset(live,"state reason last_attempt_at last_success_at"),engines={})
        receipt=live.get("retained_receipt") or {}
        result["retention"]=subset(receipt,"status as_of sha256")
        publication=live.get("report") or {}
        result["as_of"]=stamp(publication.get("as_of"))
        if publication:
            assert publication.get("mode")=="SHADOW" and publication.get("real_orders_sent")==0 and publication.get("real_routes")=="NOT_CALLED"
        for name,engine in (publication.get("engines") or {}).items():
            if name not in ("EQUITY_SPOT","SCALPING"):continue
            selected=engine.get("selected") or []
            exact={tuple(x) for x in selected if isinstance(x,(list,tuple)) and len(x)==5}
            population=engine.get("telemetry") or []
            assert len(population)<=20000
            cohort=[]
            for m in population:
                k=key5(m.get("identity"))
                z=m.get("pipeline") or {}
                cohort.append([list(k),k in exact,safe(m.get("state")),safe(m.get("signal_result")),
                    safe(m.get("reason")),safe(m.get("first_veto")),z.get("STRATEGY_ELIGIBLE"),z.get("TRADEABLE"),
                    z.get("SIGNAL_READY")])
            result["engines"][name]=dict(cohort=cohort,capacity=cap(engine.get("capacity") or {}),count=len(selected),
                fields=sorted(k for k in engine if re.fullmatch("[a-z_]+",k)),
                summary=subset(engine,"status phase pipeline reason_codes exclusions_by_reason"),
                sample=[subset(y,"symbol family settlement market currency identity score state reason") for y in selected[:30] if type(y)==dict])
        return result
    observe("telemetry",telemetry)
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
            clocks[nm]=[stamp(hb),safe(st),round((point-datetime.fromisoformat(hb)).total_seconds(),3)]
        return dict(at=point.isoformat(),pulse=clocks,proof=safe(why or "OK"),
            timing=dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]+)",detail)),
            active=db.execute("""SELECT count(*) from paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN')""").fetchone()[0])
    observe("exit_check",exit_check)
    def scan_cycles():
        tracked=defaultdict(Counter)
        latest=[]
        nc=0
        errors=Counter()
        stats=Counter()
        clocks=[]
        orphan=Counter()
        turns=defaultdict(Counter)
        windows=[]
        governors=[]
        lags=[]
        bad_clock=Counter()
        for row in db.execute("""select id,started_at,finished_at,eligible_total,selected_count,successful_count,failed_count,
               duration_seconds,recommended_limit,case when length(detail)<=2097152 then detail end
               from universe_cycle_metrics where started_at>=? order by id desc limit 361""",(start,)):
            nc+=1
            if nc>360:break
            raw=row[-1] or ""
            if "{" not in raw:
                errors["NO_JSON_OR_TOO_LARGE"]+=1
                continue
            data=json.loads(raw[raw.index("{"):])
            fam=data.get("paper_family_scan") or {}
            if fam.get("source_sha")!=sys.argv[1] or fam.get("source_tree")!=sys.argv[2]:
                errors["RELEASE_UNVERIFIED"]+=1
                continue
            clocks.append([stamp(row[1]),stamp(row[2])])
            outcomes=fam.get("outcomes") or []
            pairs={key5(k) for k in fam.get("fresh_pair_identities",[])}
            stats["selected"]+=row[4]
            stats["outcomes"]+=len(outcomes)
            stats["pairs"]+=len(pairs)
            stats["complete"]+=int(bool(fam.get("complete")))
            for m in outcomes:
                k=key5(m.get("identity"))
                if not k:
                    orphan[safe(m.get("reason"))]+=1
                    continue
                outcome=tuple(safe(m.get(field)) for field in ("stage","reason","action","decision_state","gate_result","gate_veto"))
                tracked[k][outcome+(k in pairs,)]+=1
                turn=tuple(safe(m.get(field)) for field in ("engine","priority","planned_turn","scanner_turn","first_veto","budget_cause","observed_action","action","fill_state"))
                turns[k][turn]+=1
            cycle=data.get("iol_capacity_cycle") or {}
            eq=cycle.get("equity_dispatch") or {}
            governor=data.get("iol_wire_budget") or {}
            usage=data.get("iol_wire_usage") or {}
            faults={k:v for k,v in (usage.get("http_results") or {}).items() if not k.endswith("/200") and
                         re.fullmatch("[a-z_]+/[a-z_]+/[A-Z0-9_]+",k) and type(v)==int}
            governors.append([row[0],governor.get("capacity_per_minute"),safe(governor.get("rate_reason")),
                 governor.get("rate_changes_total"),governor.get("cooldown_seconds"),governor.get("reserved_exit"),
                 faults,usage.get("latency_ms_p95"),governor.get("available_scanner"),len(cycle.get("pairs") or [])])
            windows.append([row[0],stamp(row[1]),stamp(row[2]),row[4],len(outcomes),len(pairs),bool(fam.get("complete")),
               safe(fam.get("hold_reason")),eq.get("applied_limit"),eq.get("promoted_slots"),eq.get("promoted_started"),eq.get("promoted_fresh"),
               cycle.get("wire_attempts"),cycle.get("rate_limited_attempts"),eq.get("funded_dispatch_limit"),compact(eq.get("reason_codes"))])
            for pair in cycle.get("pairs",[]):
                if not isinstance(pair,list) or len(pair)!=5:bad_clock["MISSING"]+=1;continue
                ident,trade,book,observed,owner=pair
                try:
                    times=[delta(observed,trade),delta(observed,book),delta(book,trade)]
                    if any(t is None for t in times):bad_clock["PARTIAL"]+=1;continue
                    if min(times[:2])<0:bad_clock["FUTURE"]+=1
                    if owner!=cycle.get("generation"):bad_clock["OWNER"]+=1
                    lags.append([key5(ident),row[0],*times])
                except (TypeError,ValueError,ArithmeticError):bad_clock["BAD_TIME"]+=1
            if len(latest)<5:
                cc=data.get("iol_capacity_cycle",{})
                latest.append(dict(id=row[0],window=clocks[-1],counts=list(row[3:9]),families=subset(fam,"eligible selected reads_started fresh_pairs complete hold_reason interrupted_before_dispatch"),
                  stages=Counter(safe(x.get("stage")) for x in outcomes),causes=Counter(safe(x.get("reason")) for x in outcomes),
                  limits=subset(cc,"authenticated subscribed complete sampled_ws_events equity_dispatch budget rate_control"),
                  performance=subset(data,"iol_wire_usage iol_wire_budget iol_trade_coverage iol_scan_timings_ms"),
                  sections=[k for k in data if re.fullmatch("[a-z_]+",k)][:64]))
        return dict(governors=governors,windows=windows,clock_errors=bad_clock,pair_lags_ms=lags,
           turns=[[list(k),[list(event)+[v] for event,v in counts.items()]] for k,counts in turns.items()],
           count=nc,truncated=nc>360,errors=errors,stats=stats,orphan=orphan,
           first=clocks[-1] if clocks else None,latest=latest,keys=[[list(k),[list(key)+[n] for key,n in outcomes.items()]] for k,outcomes in tracked.items()])
    observe("scanner",scan_cycles)
    def scalper():
        bykey=defaultdict(Counter)
        stats=Counter()
        latest=[]
        n=0
        cadence=[]
        for ts,done,ev,detail in db.execute("""select attempted_at,completed_at,evaluated_count,
           case when length(detail)<1048576 then detail end from intraday_scalping_iol_cycles
           where attempted_at>=? order by rowid desc limit 721""",(start,)):
            n+=1
            if n>720:break
            if not detail:
                stats["missing_or_large"]+=1
                continue
            rec=json.loads(detail)
            stats["evaluated"]+=ev or 0
            for key in ("deferred_count","dispatched_count","prioritized_count","fresh_count","with_window_count","truncated_variants"):
                if type(rec.get(key))==int:stats[key]+=rec[key]
            for m in rec.get("variant_results",[]):
                k=key5(m.get("identity"))
                bykey[k][(safe(m.get("result")),safe(m.get("admission_result")),safe((m.get("confirmation_pending") or {}).get("reason")))]+=1
            cadence.append([stamp(ts),stamp(done),ev,safe(rec.get("cycle_trigger")),safe(rec.get("capacity_reason")),
                safe(rec.get("priority_reason")),safe(rec.get("limit_source")),rec.get("batch_limit"),rec.get("measured_safe_limit"),
                rec.get("prioritized_count"),rec.get("shadow_prioritized_count"),rec.get("dispatched_count"),rec.get("deferred_count")])
            if len(latest)<8:
                latest.append([stamp(ts),stamp(done),subset(rec,"cycle_trigger incomplete reason priority_reason limit_source batch_limit base_batch_limit measured_safe_limit prioritized_count shadow_prioritized_count dispatched_count deferred_count fresh_count evaluated_count with_window_count")])
        keys=[[list(k),[list(outcome)+[v] for outcome,v in counts.items()]] for k,counts in bykey.items()]
        return dict(cadence=cadence,cycles=n,truncated=n>720,stats=stats,latest=latest,keys=keys)
    observe("scalping",scalper)

    def signals():
        before="2026-12-14T13:30:00+00:00"
        tally,groups=Counter(),defaultdict(Counter)
        clocks={}
        unverified=Counter()
        match=Counter()
        live_fills=[]
        releases=Counter()
        for idx,row in enumerate(db.execute("""select d.symbol,d.decision_key,d.action,d.decided_at,
           d.reason,json_extract(d.features_json,'$.reason_code'),
           json_extract(d.features_json,'$.observed_signal.entry_gate_trace.first_veto'),
           json_extract(d.features_json,'$.entry_gate_trace.first_veto'),
           json_extract(d.features_json,'$.scanner_opening_block_reason'),
           g.final_result,g.reason,g.technical_gate,g.patrimonial_gate,g.paper_id,g.evaluated_at,g.symbol,
           case when json_valid(g.detail_json) then json_extract(g.detail_json,'$.reason_code') end,
           e.captured_at,json_extract(e.payload_json,'$.runtime.git_sha')
           from paper_decisions d left join trade_gate_evaluations g on d.decision_key=g.decision_key
           left join decision_evidence_snapshots e on e.decision_key=d.decision_key
           where d.source='PRODUCTION_PAPER' and d.decided_at>=? and d.decided_at<? order by d.id desc limit 12001""",(start,end))):
            if idx>=12000:
                unverified["WINDOW_TRUNCATED"]+=1
                break
            sym,key,action,ts,why,code,veto,gate1,opening,result,block,tech,risk,pid,evalat,gsym,gcode,frozen,release=row
            parts=key.split(":")
            if len(parts)<6 or parts[1]!=sym:
                unverified["NO_KEY"]+=1
                continue
            identity=tuple(map(safe,(sym,parts[2],parts[5],parts[4],parts[3])))
            tally[safe(action)]+=1
            if ts<before:tally["pre_spot"]+=1
            err=block or veto or gate1 or code or gcode or (why or "").removeprefix("STRATEGY_NOT_VALIDATED: ")
            event=tuple(map(safe,(action,err,result,tech,risk,opening)))
            groups[identity][event+(bool(pid),ts<before)]+=1
            c=clocks.setdefault(identity,[stamp(ts),stamp(ts)])
            c[0],c[1]=min(c[0],stamp(ts)),max(c[1],stamp(ts))
            releases[release if re.fullmatch(r"[0-9a-f]{40}",str(release)) else "UNKNOWN"]+=1
            if frozen!=ts:unverified["FROZEN_TIME_OR_ABSENT"]+=1
            if action=="BUY":
                match["buys"]+=1
                if gsym==sym and evalat==ts:match["gate_link"]+=1
                else:unverified["BUY_GATE_OR_CLOCK"]+=1
            if result=="OPENED_SIMULATED":
                if ts<before:unverified["OPEN_BEFORE_SPOT"]+=1
                match["opened"]+=1
                if parts[2]=="FUTUROS":
                    match["future_lifecycle"]+=1
                    continue
                query=db.execute("""SELECT p.opened_at,p.symbol,p.status,f.filled_at,f.id,bb.book_at,f.quantity,bb.quantity
                  from paper_positions p left join paper_fills f on p.paper_id=f.paper_id and f.side='BUY_SIMULATED'
                  left join paper_book_consumption bb on bb.fill_id=f.id
                  where p.paper_id=? and p.source='PRODUCTION_PAPER' limit 2""",(pid,)).fetchall()
                if len(query)==1:
                    entered,ticker,st,ft,fid,bt,q,used=query[0]
                    ok=(ticker==sym and entered==ft and bt and delta(entered,bt)>=0 and Decimal(q)==Decimal(used))
                    match["accounted"]+=int(bool(ok))
                    live_fills.append([identity,stamp(ts),stamp(entered),stamp(ft),stamp(bt),bool(ok),safe(st)])
                    if not ok:unverified["FILL_MISMATCH"]+=1
                else:unverified["MISSING_OR_DUPLICATE_FILL"]+=1
        return dict(tally=tally,proof=match,issues=unverified,source=releases,fills=live_fills,
              keys=[[k,clocks[k],[list(e)+[count] for e,count in v.items()]] for k,v in groups.items()])
    observe("signals",signals)
    def position_read():
        return [[safe(sym),safe(f),safe(c),safe(state),stamp(t),stamp(closed),safe(why),
             str(Decimal(pnl)) if pnl is not None else None,mfe is not None,mae is not None]
             for sym,f,c,state,t,closed,why,pnl,mfe,mae in db.execute("""select symbol,asset_class,currency,status,
             opened_at,closed_at,close_reason,net_pnl,max_favorable,max_adverse from paper_positions where source='PRODUCTION_PAPER'
             and (opened_at>=? or closed_at>=? or status='OPEN') order by opened_at desc limit 501""",(start,start))]
    observe("positions",position_read)
    def scalping_series():
        outcomes=defaultdict(Counter)
        risks=[]
        seen=0
        for t,s,f,m,c,p,act,why in db.execute("""select evaluated_at,symbol,asset_class,market,currency,settlement,action,reason
              from scalping_candidates where evaluated_at>=? order by id desc limit 10001""",(start,)):
            seen+=1
            if seen>10000:break
            k=tuple(map(safe,(s,f,m,c,p)))
            outcomes[k][safe(act),safe(why)]+=1
            if len(risks)<50 and any(x in str(why) for x in ("MISMATCH","FUTURE","CONFLICT")):
                prefix="scalping-native:"+evidence_digest((s,f,m,c,p))+":"+t+":"
                snapshots=db.execute("""select payload_sha256,payload_json from decision_evidence_snapshots
                    where decision_key>=? and decision_key<? limit 2""",(prefix,prefix+"~")).fetchall()
                info=dict(key=k,reason=safe(why),at=stamp(t),matches=len(snapshots))
                if len(snapshots)==1:
                    sha,raw=snapshots[0]
                    assert sha==hashlib.sha256(raw.encode()).hexdigest()
                    obj=json.loads(raw)
                    q=obj.get("quote_used") or {}
                    points=((obj.get("inputs_used") or {}).get("entry_signal_inputs") or {}).get("price_samples") or []
                    info.update(samples=len(points),receipt_vs_decision_ms=delta(q.get("observed_at"),t),
                               book_vs_decision_ms=delta(q.get("book_at"),t))
                risks.append(info)
        return dict(seen=seen,truncated=seen>10000,issues=risks,
                keys=[[list(k),[list(e)+[count] for e,count in v.items()]] for k,v in outcomes.items()])
    observe("scalping_series",scalping_series)

    def confirm_debt():
        def D(x):
            v=Decimal(str(x))
            assert v.is_finite()
            return v
        daily=db.execute("SELECT baseline_equity FROM paper_daily_risk WHERE day=? AND currency='ARS'",(local.date().isoformat(),)).fetchone()
        if not daily or not daily[0]:return {"available":False}
        soft_pct=D(os.getenv("PAPER_DAILY_SOFT_STOP_PCT",os.getenv("MAX_DAILY_LOSS_PCT","2.5")))
        full=D(daily[0])*soft_pct/100
        trade_cap=D(os.getenv("PAPER_INITIAL_CAPITAL_ARS","1000000"))*D(os.getenv("PAPER_RISK_PER_TRADE","0.002"))
        flows=[]
        from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
        for ts,pay,redemption,amount in db.execute("""SELECT e.occurred_at,p.occurred_at,p.amount,e.amount FROM paper_family_lifecycle l
               JOIN paper_family_lifecycle_events e ON e.lifecycle_id=l.lifecycle_id AND e.to_state='SUBSCRIBE_REQUESTED'
               LEFT JOIN paper_family_lifecycle_events p ON p.lifecycle_id=e.lifecycle_id AND p.to_state='REDEEMED'
               WHERE l.family='FCI' AND l.currency='ARS' AND l.lifecycle_id GLOB ?""",(FCI_PARKING_PREFIX+"*",)):
            flows.append((datetime.fromisoformat(ts),datetime.fromisoformat(pay) if pay else None,-D(amount),D(redemption) if redemption else None))
        rows=[]
        issues=Counter()
        for symbol,t,key,features,reason,raw,sha,action,gate in db.execute("""SELECT d.symbol,d.decided_at,d.decision_key,
            case when length(d.features_json)<=524288 then d.features_json end,
            g.reason,case when length(e.payload_json)<=1048576 then e.payload_json end,e.payload_sha256,d.action,g.final_result
            FROM paper_decisions d JOIN trade_gate_evaluations g USING(decision_key)
            LEFT JOIN decision_evidence_snapshots e USING(decision_key)
            WHERE d.source='PRODUCTION_PAPER' AND d.decided_at>=? AND d.action='BUY'
            AND (d.decision_key LIKE '%:BONOS:%' OR d.decision_key LIKE '%:OBLIGACIONES:%' OR d.decision_key LIKE '%:LETRAS:%')
            ORDER BY d.id limit 1001""",(start,)):
            if not raw or not features or hashlib.sha256(raw.encode()).hexdigest()!=sha:
                issues["SNAPSHOT_MISSING"]+=1
                continue
            receipt=json.loads(raw)
            quote=receipt["quote_used"]
            f=json.loads(features)
            model=f.get("model_entry") or {}
            det=model.get("detail") or {}
            plan=f.get("fixed_income_exit_plan") or {}
            if not det.get("quantity_vn") or not model.get("entry_cash"):
                issues["NO_NOMINAL_PLAN"]+=1
                continue
            at=datetime.fromisoformat(t)
            reserve=sum((principal for ts,pay,principal,redemption in flows if ts<=at and (not pay or pay>at)),D(0))
            ceiling=max(D(0),min(trade_cap,full-reserve))
            qty=D(plan["quantity_vn"])
            gross,entry=D(det["entry_gross"]),D(model["entry_cash"])
            fee=D(det["entry_fee"])
            if not (qty==D(det["quantity_vn"]) and gross+fee==entry and D(quote["ask"])==D(det["entry_ask"])
                   and symbol==quote["symbol"] and receipt["captured_at"]==t and quote["observed_at"]==t
                   and (receipt.get("runtime") or {}).get("git_sha")==sys.argv[1]):
                issues["PLAN_OR_CLOCK"]+=1
            rows.append(dict(key=key5(plan.get("identity")),at=stamp(t),gate=safe(gate),reason=safe(reason),
                   vn=str(qty),ask=str(D(quote["ask"])),size=str(D(quote["ask_size"])),gross=str(gross),fee=str(fee),
                   total=str(entry),fund_reserve=str(reserve),budget_at_most=str(ceiling),exceeds_before_fees=gross>ceiling,
                   exceeds_trade_cap=gross>trade_cap,digest=sha))
        return dict(rows=rows,issues=issues,truncated=len(rows)>=1001,soft=str(full),limit_before_losses=str(trade_cap))
    observe("debt_sizing",confirm_debt)

    def bars():
        from scripts.rc6_candle_inmarket_evidence import journal_evidence,IOL_SAMPLE_SOURCE
        e=read_object(Path("/app/data/validation/candle_inmarket_latest.json"))
        result=dict(record=journal_evidence(e,IOL_SAMPLE_SOURCE),
          clocks={k:stamp(e.get(k)) for k in ("observed_at","expires_at","heartbeat_at")},
          checks=e.get("checks"),boundaries=e.get("boundary_observations"),progress=e.get("iol_sampled_progress"),
          summary={k:e.get(k) for k in ("baseline_cursor","current_cursor","dirty_due_bars","dirty_open_bars",
            "invalid_dirty_timestamp_count","status","worker_state","sample_source","oldest_due_age_s")})
        result["dirty"]=[list(db.execute("""select count(*),count(case when julianday(bar_end)<=julianday(?) then 1 end),
           count(case when julianday(bar_end) is null then 1 end) from candle_dirty""",(now.isoformat(),)).fetchone()),
           db.execute("select max(id) from market_snapshots").fetchone()[0],db.execute("select max(id) from candle_versions").fetchone()[0]]
        return result
    observe("bars",bars)
    def coverage():
        grouped=Counter()
        symbols=defaultdict(set)
        invalid=Counter()
        n=0
        for i,begin,endbar,known,body,sha,raw in db.execute("""select v.id,v.bar_start,v.bar_end,v.known_at,
         case when length(v.body_json)<32768 then v.body_json end,v.body_hash,s.identity_json
         from candle_versions v join candle_series s using(series_id) where v.id>244468 and v.known_at>=?
         order by v.id DESC limit 40001""",(start,)):
            n+=1
            if n>40000:break
            if not body or hashlib.sha256(body.encode()).hexdigest()!=sha:
                invalid["BODY_HASH_OR_SIZE"]+=1
                continue
            series=json.loads(raw)
            bar=json.loads(body)
            group=(safe(series.get("source")),safe(series.get("asset_class")),safe(str(series.get("resolution")).upper()))
            if (bar.get("start")!=begin or bar.get("end")!=endbar or datetime.fromisoformat(endbar)>datetime.fromisoformat(known)):
                invalid["CLOCK_OR_BAR_MISMATCH"]+=1
            if bar.get("synthetic") is not False:invalid["SYNTHETIC_OR_UNVERIFIED"]+=1
            grouped[group]+=1
            symbols[group].add(tuple(series.get(k) for k in ("symbol","market","currency","settlement")))
        return dict(scanned=n,limit_reached=n>40000,invalid=invalid,counts=[list(k)+[v,len(symbols[k])] for k,v in grouped.items()])
    observe("candle_coverage",coverage)
    def independent_bars():
        from scripts.rc6_candle_inmarket_evidence import IOL_SAMPLE_SOURCE,_iol_samples_match_receipts
        summary=Counter()
        details=defaultdict(set)
        bad=Counter()
        matched=Counter()
        limit=time.monotonic()+2
        scanned=0
        seen=set()
        latest={}
        for sid,beg,finish,known,body,sha,raw in db.execute("""select v.series_id,v.bar_start,v.bar_end,v.known_at,
               case when length(v.body_json)<32768 then v.body_json end,v.body_hash,s.identity_json
               from candle_versions v join candle_series s using(series_id) where v.id>244468 and v.known_at>=?
               order by v.id desc limit 2001""",(start,)):
            if time.monotonic()>limit or scanned>=2000:break
            scanned+=1
            series=json.loads(raw)
            if series.get("source")!=IOL_SAMPLE_SOURCE or (sid,beg) in seen:continue
            seen.add((sid,beg))
            key=tuple(series[n] for n in ("symbol","asset_class","market","currency","settlement"))
            res=safe(str(series["resolution"]).upper())
            summary[res]+=1
            if not body or hashlib.sha256(body.encode()).hexdigest()!=sha:
                bad["HASH"]+=1
                continue
            candle=json.loads(body)
            if (not datetime.fromisoformat(finish)<=datetime.fromisoformat(known)<=datetime.now(timezone.utc)
                or candle.get("synthetic") is not False or candle.get("quality")!="SAMPLED" or candle.get("volume") is not None
                or candle.get("start")!=beg or candle.get("end")!=finish or candle.get("samples",0)<1):
                bad["CLOCK_OR_CONTENT"]+=1
                continue
            if not _iol_samples_match_receipts(db,sid,key,candle,known):
                bad["RECEIPT_MISMATCH"]+=1
                continue
            matched[res]+=candle["samples"]
            details[key].add(res)
            latest.setdefault(res,stamp(known))
        return dict(scan=scanned,reached_limit=scanned>=2000 or time.monotonic()>limit,summary=summary,bad=bad,samples=matched,
           both=sum(v=={"1M","5M"} for v in details.values()),latest=latest,
           keys=[[list(map(safe,k)),sorted(v)] for k,v in details.items()])
    observe("candle_proofs",independent_bars)

    def m2_internal():
        from rc6_validation_dynamic import IOL_CACHE,_SIZE_LIMIT,instant,IOL_REST
        inp=Path(os.getenv("POROTA_IOL_SHADOW_CACHE_PATH") or path.parent.parent/IOL_CACHE)
        if not inp.is_file() or inp.is_symlink():return {"status":"NO_SAFE_READ"}
        before=inp.stat()
        v=read_object(inp,max_bytes=_SIZE_LIMIT)
        clock=datetime.now(timezone.utc)
        p=v.get("progress") or {}
        symbols=p.get("scheduled_symbols") or []
        updated=instant(v.get("refreshed_at"))
        started=instant(p.get("generation_started_at"))
        data=v.get("symbols") or []
        n=p.get("scheduled")
        checks={"provider":v.get("source")==IOL_REST,"shadow":v.get("mode")=="SHADOW","decision":v.get("decision_effect")=="OBSERVE_ONLY",
            "market":(v.get("market"),v.get("term"))==("BCBA","t1"),"rows":isinstance(v.get("symbols"),list),
            "schedule":isinstance(p.get("scheduled_symbols"),list) and 0<len(symbols)==n and len(set(symbols))==n,
            "valid":all(isinstance(x,str) and x and x==x.strip().upper() and "," not in x for x in symbols),
            "digest":hashlib.sha256(",".join(symbols).encode()).hexdigest()[:16]==p.get("universe_fingerprint"),
            "cycle_id":type(p.get("cycle_id")) is int and p.get("cycle_id")>0,
            "clock":bool(started and updated and started<=updated<=clock)}
        return dict(clock=clock.isoformat(),read_count=len(data),scheduled=n,size=before.st_size,limit=_SIZE_LIMIT,
            within_size_limit=before.st_size<=_SIZE_LIMIT,generation=p.get("cycle_id"),published=updated.isoformat() if updated else None,
            start=started.isoformat() if started else None,same_file=before.st_ino==inp.stat().st_ino,
            failed=[k for k,v in checks.items() if not v],states=Counter(safe(z.get("state")) for z in data if type(z)==dict))
    observe("m2_internal",m2_internal)
    def checklist():
        from rc6_validation_projection import read
        current=read()["current_review"]
        assert current["source_sha"]==sys.argv[1] and current["entry_authority"] is False
        assert current["deployment_sha"]==marker["deployment_sha"] and current["campaign_modified"] is False
        return dict(evaluated_at=stamp(current["evaluated_at"]),criteria={key:[[k,safe(v["status"]),stamp(v.get("observed_at")),safe(v.get("review_source"))]
                     for k,v in check.get("criteria_evidence",{}).items()]
                for key,check in current["milestones"].items() if re.fullmatch(r"M(?:10|11|[0-9])",key)})
    observe("checklist",checklist)

    def stable_values(rows,from_dashboard):
        def cash(v):
            return None if v is None or v=="" else format(Decimal(str(v)).normalize(),'f')
        keys=[]
        for row in rows:
            ref=row.get("reference_sha256") if from_dashboard else hashlib.sha256(row["reference"].encode()).hexdigest()
            assert re.fullmatch(r"[a-f0-9]{64}",ref)
            keys.append([ref,row.get("instrument"),row.get("basis") or row.get("execution_basis"),
               row.get("reason"),row.get("state"),row.get("currency"),
               *[cash(row.get(field)) for field in ("entry_cash","exit_cash","net_pnl")]])
        def sha(obj):
            return hashlib.sha256(json.dumps(obj,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
        return dict(records=len(keys),unique=len({v[0] for v in keys}),ordered_sha256=sha(keys),
            fields=[sha([v[i] for v in keys]) for i in range(9)],batches=[sha(keys[k:k+10]) for k in range(0,len(keys),10)])

    def shadow():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.family_execution import read_cut,additional_rows
        root=Path(os.getenv("POROTA_SHADOW_RUNTIME_ROOT",str(artifact_root(path)/"dynamic-shadow")))
        cut=read_cut(root,as_of=now)
        v=cut["report"]["family_execution"]
        assert v["source_sha"]==sys.argv[1] and not v["entry_authority"] and v["real_routes_used"]==[]
        rows=v["rows"]+additional_rows(root,v)
        assert cut["state"]=="FAMILY_MODEL_CUT" and v["source_tree"]==sys.argv[2]
        from rc6_trader_dashboard.family_execution import STATES
        report["shadow_generation"]=cut["pointer"]["generation_id"]
        assert re.fullmatch("[a-f0-9]{64}",report["shadow_generation"])
        report["shadow_digests"]={}
        for fam in ("FCI","BONOS","OBLIGACIONES","LETRAS","CAUCIONES"):
            values=[item for item in rows if item["family"]==fam]
            values.sort(key=lambda r:tuple(STATES).index(r["state"]))
            report["shadow_digests"][fam]=stable_values(values,False)
        return [stamp(v["as_of"]),[list(k)+[n] for k,n in Counter(
            tuple(safe(r.get(i)) for i in ("family","state","reason")) for r in rows).items()]]
    observe("shadow",shadow)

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
            command=("/usr/bin/docker","--host",f"unix://{user.socket}","logs","--since",cutoff,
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
