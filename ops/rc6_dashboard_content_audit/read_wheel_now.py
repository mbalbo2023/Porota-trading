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

    def history_exact():
        from dd_history_metrics_hf6 import target_universe,history_db_path
        from contextlib import closing
        from rc6_preopen_freshness_audit import previous_expected_byma_session
        target=previous_expected_byma_session(local.date()).isoformat()
        items=target_universe(db,families=("ACCIONES","CEDEARS"))
        partial={(x['symbol'],x['family'],x['market'],x['settlement']) for x in items}
        currencies=defaultdict(set)
        status=defaultdict(set)
        for sym,f,m,c,t,st in db.execute("""select ticker,instrument_type,market,currency,settlement,status
             from financial_instrument_catalog where instrument_type in ('ACCIONES','CEDEARS')"""):
            key=tuple(str(x or "").upper() for x in (sym,f,m,t))
            if key in partial:
                currencies[key].add(str(c or "").upper())
                status[key].add(safe(st))
        unknown={k for k in partial if len(currencies[k])!=1 or next(iter(currencies[k])) in ("","UNKNOWN")}
        result=dict(universe=len(partial),expected=target,ambiguous=[[*map(safe,k),sorted(map(safe,currencies[k])),sorted(status[k])]
             for k in sorted(unknown)],eligible=len(partial)-len(unknown))
        variants=sorted((sym,f,m,c,t) for (sym,f,m,t),currs in currencies.items() for c in currs
                if c in {"ARS","USD","USD_MEP","USD_CCL"})
        result.update(variants=len(variants),unmapped=sum(not currencies[k] for k in unknown),
              multiple=sum(len(currencies[k])>1 for k in unknown),unknown_currency=sum(currencies[k]=={"UNKNOWN"} for k in unknown))
        path_h=history_db_path()
        if not path_h.is_file() or path_h.is_symlink():
            return dict(result,availability="HISTORY_DB_UNAVAILABLE")
        with closing(sqlite3.connect(path_h.absolute().as_uri()+"?mode=ro",uri=True,timeout=.2)) as hh:
            hh.execute("pragma query_only=ON")
            assert hh.execute("pragma query_only").fetchone()==(1,)
            window=time.monotonic()+3
            hh.set_progress_handler(lambda:int(time.monotonic()>window),5000)
            hist=hh.execute("pragma table_info(history_canonical_v2)").fetchall()
            if not hist:return dict(result,availability="HISTORY_V2_UNAVAILABLE")
            sql="""select date from history_canonical_v2 where symbol=? and instrument_type=? and market=? and currency=?
               and settlement=? and price_basis='RAW' and adjustment_basis='RAW_NO_ADJUSTMENT' and date<=?
               and open is not null and high is not null and low is not null and close is not null
               order by date desc limit 1"""
            plans=hh.execute("EXPLAIN QUERY PLAN "+sql,("*","ACCIONES","BYMA","ARS","A-24HS",target)).fetchall()
            if not any("SEARCH" in x[3] and "symbol=?" in x[3] for x in plans):
                return dict(result,availability="INDEX_SCOPE_UNVERIFIED")
            grouped=Counter()
            dates=Counter()
            sampled=0
            hh.execute("BEGIN")
            samplekeys=[]
            for sym,f,m,c,t in sorted(variants,key=lambda k:((k[0],k[1],k[2],k[4]) in unknown,k)):
                if time.monotonic()>window-.15:break
                definite=(sym,f,m,t) not in unknown
                row=hh.execute(sql,(sym,f,m,c,t,target)).fetchone()
                if row:dates[str(datetime.fromisoformat(str(row[0])).date())]+=1
                flag="EXACT_DATE" if row and row[0]==target else "OLD" if row else "MISSING"
                samplekeys.append([safe(sym),safe(f),safe(m),safe(c),safe(t),definite,flag,str(datetime.fromisoformat(str(row[0])).date()) if row else None])
                grouped[f,flag,definite]+=1
                sampled+=1
            result.update(keys=samplekeys,sampled=sampled,breakdown=[list(k)+[v] for k,v in grouped.items()],last_dates=dates.most_common(10))
            return result
    observe("history",history_exact)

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
