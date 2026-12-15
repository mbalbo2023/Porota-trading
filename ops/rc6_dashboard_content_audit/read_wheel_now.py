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
    def trusted(p):return admission._read_gate(p,root_owned=True)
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
    def sqlshape():
        names=("paper_supervisor_state","paper_exit_reader_state","paper_notification_worker",
          "observer_state","paper_family_lifecycle","paper_family_lifecycle_events","candle_versions",
          "candle_dirty","universe_cycle_metrics","intraday_scalping_iol_cycles","market_snapshots",
          "paper_events","financial_instrument_catalog","paper_decisions","paper_positions",
          "decision_evidence_snapshots","iol_catalog_receipts","paper_fills","paper_equity_by_currency","scalping_candidates","paper_future_positions","intraday_scalping_worker_state","paper_caucion_cash_sweep_state")
        return {name:[x[1] for x in db.execute("PRAGMA table_info("+name+")")] for name in names}
    columns=sqlshape()
    def pulses():
        rows={}
        for name in ("paper_supervisor_state","paper_exit_reader_state","paper_notification_worker","observer_state","intraday_scalping_worker_state","paper_caucion_cash_sweep_state"):
            cols=[k for k in ("state","heartbeat_at","updated_at","last_cycle_at","cooldown_until","market_phase","session_state","process_state","last_market_data_at",
                    "market_status","phase","last_success_at","last_run_at","mode","real_orders_sent") if k in columns[name]]
            if cols:
                row=db.execute("select "+",".join(cols)+" from "+name+" where id=1").fetchone()
                rows[name]={k:(stamp(v) if k.endswith(("_at","_until")) else v if type(v)==int else safe(v))
                            for k,v in zip(cols,row or [])}
                if name=="observer_state" and "detail" in columns[name]:
                    txt=db.execute("SELECT substr(detail,1,350) FROM observer_state WHERE id=1").fetchone()[0] or ""
                    cnt=re.search(r"(\d+)/(\d+) instrumentos actualizados de (\d+)",txt)
                    codes=re.match(r"^([A-Z][A-Z0-9_]{4,95}):",txt)
                    rows[name]["updated_selected_eligible"]=list(map(int,cnt.groups())) if cnt else None
                    rows[name]["hold"]=codes[1] if codes else ("LOGIN_FAILED" if "Login fallo:" in txt else None)
        return rows
    observe("pulses",pulses)
    report["health"]=[[safe(c),safe(s),stamp(a),stamp(b)] for c,s,a,b in db.execute(
        "select component,state,checked_at,last_success_at from api_health where component like 'IOL%' or component in ('PAPER_SPOT_PIT_READINESS','PAPER_FOCUS_COVERAGE','PAPER_SIGNAL_ROTATION','PAPER_SIGNAL_SAMPLING') limit 50")]
    report["db"]=[path.stat().st_size,Path(str(path)+"-wal").stat().st_size if Path(str(path)+"-wal").is_file() else 0]
    db.rollback()
    def short_check():
        keys=[k for k in ("symbol","ticker","instrument","asset_class","instrument_type","opened_at","entry_at","currency","settlement","status") if k in columns['paper_positions']]
        trades=[]
        if keys:
            for p in db.execute("SELECT "+",".join(keys)+" FROM paper_positions WHERE status='OPEN' AND source='PRODUCTION_PAPER' LIMIT 32"):
                trades.append({k:stamp(v) if k.endswith("_at") else safe(v) for k,v in zip(keys,p)})
        return dict(journal=safe(db.execute("pragma journal_mode").fetchone()[0].upper()),
            active=trades,
            windows=[[i,stamp(a),stamp(b),n,k] for i,a,b,n,k in db.execute("select id,started_at,finished_at,selected_count,successful_count from universe_cycle_metrics order by id desc limit 6")],
            open=db.execute("select count(*) from paper_positions where status='OPEN' and source='PRODUCTION_PAPER'").fetchone()[0])
    observe("current",short_check)

    db.rollback()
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
        m=IOLGatewayClient(socket_path=iol_gateway_socket_path(path),timeout_seconds=3).owner_status()
        assert m["provider"]=="IOL_REST"
        at=datetime.now(timezone.utc)
        cycles=read_cycles(db,through=at)
        raw=safe_iol_capacity(cycles,as_of=at)
        def evidence():
            from rc6_dynamic_universe.iol_capacity import _configuration,_policy_basis,_follows
            pairs=[]
            previous=None
            for c in cycles:
                config=_configuration(c)
                p=_policy_basis(config)
                row=dict(start=stamp(c["started_at"]),end=stamp(c["finished_at"]),
                    proof=subset(c,"complete authenticated subscribed rate_limited_attempts"),
                    budget=subset(config["budget"],"calls_per_minute scanner_batch_limit planned_collector_calls planned_auth_calls planned_exit_calls exit_scope_sha256"),
                    rate=subset(config.get("rate_control") or {},"rate_mode capacity_per_minute rate_changes_total rate_reason"))
                if previous:
                    old=_policy_basis(previous)
                    row.update(transition=_follows(previous,config),same_policy=old==p,
                       changed=[k for k in set(p["budget"])|set(old["budget"]) if p["budget"].get(k)!=old["budget"].get(k)])
                previous=config
                pairs.append(row)
            return pairs
        try:report["rate_transitions"]=evidence()
        except ValueError as exc:
            report["rate_transitions"]=dict(state="HOLD",reason=safe(str(exc)))
        group,plan=read_paper_selection(SimpleNamespace(path=path),m,as_of=at)
        live=read_live_selection(artifact_root(path)/"dynamic-shadow",as_of=at)
        result=dict(measured=at.isoformat(),gateway=subset(m,"native_router authenticated trade_stream_state wire_attempts rate_limited_attempts catalog_scope_state planned_exit_calls_per_minute exit_wire_plan wire_budget wire_usage trade_coverage local_ipc access_window"),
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
            result["engines"][name]=dict(cohort_size=len(cohort),by_family=dict(Counter(x[0][1]for x in cohort if x[0])),
                selected_by_family=dict(Counter(safe(x[1])for x in exact)),
                eligibility_by_family=dict(Counter(x[0][1]for x in cohort if x[0] and x[-3] and x[-2])),
                exclusions=dict(Counter(x[5] or x[4] or "NONE" for x in cohort if not x[1])),capacity=cap(engine.get("capacity") or {}),count=len(selected),
                fields=sorted(k for k in engine if re.fullmatch("[a-z_]+",k)),
                summary=subset(engine,"status phase pipeline reason_codes exclusions_by_reason"))
        # Inside telemetry(), immediately before return result. Aggregate only.
        def live_link():
            from rc6_dynamic_universe import iol_capacity as ic
            from rc6_trader_dashboard.datasets import shadow_rows
            from rc6_trader_dashboard.projection import Projection, Store, json_object
            if live.get("state")!="LIVE_SELECTION":
                return subset(live,"state reason last_attempt_at")
            def clock(s):
                t=datetime.fromisoformat(s)
                assert t.tzinfo is not None
                return t.astimezone(timezone.utc)
            def keys(items):
                return {tuple(k) for k in items if isinstance(k,(tuple,list)) and len(k)==5}
            def same_release(row):
                return (row.get("source_sha"),row.get("source_tree"))==tuple(sys.argv[1:3])
            with Store(path,now=at) as st:
                assert st.connection.execute("PRAGMA query_only").fetchone()[0]==1
                st.connection.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
                pp=Projection(st)
                if pp.live_selection.get("pointer")!=live.get("pointer") or not live.get("pointer"):
                    return dict(state="NO_VERIFICADO",reason="SELECTOR_CHANGED_DURING_READ")
                capacity_page=shadow_rows(pp,"capacity")
                worker=json_object(pp.scalping_worker.get("detail"))
            selection=clock(publication["as_of"])
            out=dict(at=at.isoformat(),plan=selection.isoformat(),page=subset(vars(capacity_page),"state as_of"),
                     heartbeat=subset(worker,"cycle_trigger attempted_at batch_limit limit_source dispatched_count evaluated_count"),
                     engines={},scanner=[])
            # Intraday priorities have their own source. A matching key alone
            # does not prove that a reader used this particular recommendation.
            fresh=defaultdict(list)
            selected={}
            proofs={}
            for row in capacity_page.rows:
                name=row["engine"]
                if name not in ("SCALPING","EQUITY_SPOT"):continue
                engine=publication["engines"][name]
                picked=selected[name]=keys(engine["selected"])
                opened=keys(engine.get("opened_priority",[]))
                cap0=engine["capacity"]
                proofs[name]=cap0.get("evidence_digest")
                measured=keys(cap0.get("measured_identities",[]))
                counts=Counter()
                for item in engine["telemetry"]:
                    k=tuple(item["identity"])
                    if k not in picked or k in opened:continue
                    counts[safe(item.get("state") or "UNKNOWN")]+=1
                    if k in measured:
                        counts["MEASURED"]+=1
                        if ic._sampling_eligible(item,cap0,at):
                            counts["SAMPLING_ELIGIBLE"]+=1
                            if ic._hot_signal_ready(item,at):counts["HOT_SIGNAL_READY"]+=1
                out["engines"][name]=dict(
                    page=subset(row,"state safe_capacity capacity_pairs capacity_cycles exit_priority_count hot warm discovery retained evaluated"),
                    exact_selected=len(picked),selected_open_positions=len(picked & opened),
                    remaining=counts,rechecked=len((picked-opened)&keys(group.get("measured_identities",[]))))
            if set(selected)!={"EQUITY_SPOT","SCALPING"}:return dict(state="NO_VERIFICADO",reason="MISSING_ENGINE")
            # Match only the three rows already seen by read_cycles. No unbounded
            # timestamp search. Check raw trade, book and observation clocks.
            by_end={clock(c["finished_at"]):c for c in cycles if c.get("finished_at")}
            for begin,end,raw_row in db.execute("""SELECT started_at,finished_at,
                CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
                FROM universe_cycle_metrics ORDER BY id DESC LIMIT 4"""):
                final=clock(end)
                if not raw_row or final not in by_end:continue
                recorded=json.loads(raw_row[raw_row.index("{"):])
                scan=recorded["paper_family_scan"]
                c=by_end[final]
                if (not same_release(scan) or c.get("authenticated") is not True or c.get("subscribed") is not True
                        or c.get("started_at")!=begin or c.get("pairs")!=recorded["iol_capacity_cycle"].get("pairs")):continue
                owner=ic._cycle_owner(c)
                pairs=ic._pair_clocks(c,owner,clock(begin),final)
                promoted=keys([v.get("identity") for v in scan["outcomes"] if v.get("equity_priority") is True])
                dispatch=c.get("equity_dispatch") or {}
                proof=proofs["EQUITY_SPOT"]
                matched=set()
                for v in scan["outcomes"]:
                    k=tuple(v.get("identity") or ())
                    if k not in pairs or v.get("fresh_pair") is not True or v.get("read_started") is not True:continue
                    points=tuple(clock(v[field]) for field in ("trade_at","book_at","quote_at"))
                    if points!=pairs[k]:continue
                    matched.add(k)
                    if all(0<=(at-t).total_seconds()<=ic.CADENCE_SECONDS for t in points):
                        fresh[k].append((points,owner))
                out["scanner"].append(dict(end=final.isoformat(),complete=c["complete"],
                    funding_receipt_present="funded_dispatch" in c,paired=len(pairs),linked=len(matched),
                    overlap=len(selected["EQUITY_SPOT"]&matched),promoted=len(promoted),
                    promoted_with_pair=len(promoted&matched),
                    same_capacity=bool(proof and proof==dispatch.get("evidence_digest") and selection<=clock(begin)),
                    limits=subset(dispatch,"status reason_codes measured_limit pinned_equity_slots priority_room applied_limit promoted_slots")))
            for name,picked in selected.items():
                out["engines"][name]["fresh_overlap"]=len(picked & fresh.keys())
            out["fresh_exact_keys"]=len(fresh)
            for begin,end,raw_row in db.execute("""SELECT attempted_at,completed_at,
                CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END
                FROM intraday_scalping_iol_cycles ORDER BY attempted_at DESC LIMIT 24"""):
                if not raw_row or not end or clock(end)>at:continue
                cycle=json.loads(raw_row)
                if cycle.get("cycle_trigger")!="FULL_SELECTION":continue
                if not same_release(cycle):break
                same_print=Counter()
                for item in cycle.get("variant_results",[]):
                    k=tuple(item.get("identity") or ())
                    if not item.get("local_trade_at") or k not in fresh:continue
                    if any(owner==cycle.get("scan_generation") and pts[0]==clock(item["local_trade_at"])
                           and pts[2]<=clock(cycle["evaluated_at"]) for pts,owner in fresh[k]):
                        same_print[safe(item["result"])]+=1
                proof=proofs["SCALPING"]
                out["full_selection"]=dict(end=stamp(end),same_current_trade_by_result=same_print,
                    same_capacity=bool(proof and proof==cycle.get("capacity_evidence_digest") and selection<=clock(begin)),
                    limits=subset(cycle,"incomplete base_batch_limit batch_limit ranking_limit measured_safe_limit limit_source capacity_reason shadow_prioritized_count priority_source dispatched_count fresh_count evaluated_count"))
                break
            return out
        observe("live_link",live_link)

        return result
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
    def pending_funds():
        from rc6_fund_paper_runtime import pending_native_observation,_native_obligation_mark
        from rc6_fund_nav_history import nav_attempt
        f=Path("/app/data/market/iol_family_reference_latest.json")
        assert f.is_file() and not f.is_symlink() and f.stat().st_size<8388608
        native=_read(f)
        assert native["real_money_authorized"] is False
        reads=native.get("fci_nav_reads",{})
        assert len(reads)<3000
        records=db.execute("""SELECT l.instrument,l.state,e.detail_json,e.occurred_at AS opening_at,
            (SELECT r.occurred_at FROM paper_family_lifecycle_events r
              WHERE r.lifecycle_id=l.lifecycle_id AND r.to_state='REDEEM_REQUESTED'
              ORDER BY r.rowid DESC LIMIT 1) AS redemption_at
            FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e USING(lifecycle_id)
            WHERE l.family='FCI' AND e.to_state='SUBSCRIBE_REQUESTED'
            AND l.state IN ('REDEEM_REQUESTED','SUBSCRIBE_REQUESTED','PENDING')
            ORDER BY l.instrument LIMIT 65""").fetchall()
        assert len(records)<=64
        result=[]
        for row in records:
            symbol=row["instrument"]
            item={"instrument":safe(symbol),"state":safe(row["state"]),
                  "subscription":stamp(row["opening_at"]),"redemption":stamp(row["redemption_at"]),
                  "nav_attempt":None}
            past=native.get("fci_nav_histories",{}).get(symbol)
            latest=nav_attempt(reads.get(symbol),symbol,"ARS",now,past)
            if symbol=="ADBARFA" and past is not None:
                try:
                    marks=observed_history(past,symbol,"ARS",now)
                    item["history_count"]=len(marks)
                    if marks:item["latest_nav_clocks"]=subset(marks[max(marks)],"valuation_date provider_bar_at known_at")
                except (ValueError,TypeError,KeyError) as exc:
                    item["nav_history_error"]=safe(str(exc))
            if latest:
                item["attempt_evidence"]=subset(latest,"nav_attempt_reason nav_attempt_provider_at nav_attempt_valuation_date nav_attempt_preliminary_rows")
                item.update(nav_attempt=safe(latest.get("nav_attempt_state")),attempted=stamp(latest["nav_attempt_at"]),
                   requested=safe(reads[symbol].get("requested_valuation_date")),stage=safe(latest["nav_attempt_stage"]))
            try:
                phase=pending_native_observation(row,now,native)
                for k in ("expected_valuation_date","redemption_earliest_settlement_date",
                          "obligation_clock","obligation_nav"):
                    item[k]=safe(phase.get(k))
                if phase["obligation_nav"]=="MISSING":
                    day=datetime.fromisoformat(phase["expected_valuation_date"]).date()
                    entry=json.loads(row["detail_json"])["fci_entry_v1"]
                    try:_native_obligation_mark(native,entry,day,now,"WAIT_EXACT_DATED_READ")
                    except ValueError as e:item["missing_reason"]=safe(str(e))
                value=phase.get("settlement_hhmm")
                if value and re.fullmatch(r"\d{2}:\d{2}",value):item["settlement_hhmm"]=value
            except (TypeError,ValueError,KeyError) as error:
                item["state"]="NO_VERIFICADO"
                item["category"]=type(error).__name__
            result.append(item)
        return result
    def cycles():
        from rc6_dynamic_universe.iol_capacity import measured_dispatch
        summary={}
        for engine,query in [
            ("SCANNER","""SELECT started_at,finished_at,
             CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
             FROM universe_cycle_metrics ORDER BY id DESC LIMIT 3"""),
            ("SCALPING","""SELECT attempted_at,completed_at,
             CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END
             FROM (SELECT attempted_at,completed_at,detail FROM intraday_scalping_iol_cycles ORDER BY attempted_at DESC LIMIT 24)
             WHERE CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN
                 CASE WHEN json_valid(detail) THEN json_extract(detail,'$.cycle_trigger') END
             END IS NOT 'REST_CONFIRMATION'
             ORDER BY attempted_at DESC LIMIT 3""")]:
            attempts=[]
            inspected=[]
            for a,b,detail in db.execute(query):
                try:obj=json.loads(detail[detail.index("{"):])
                except (TypeError,AttributeError,ValueError):obj={}
                if engine=="SCALPING" and obj.get("cycle_trigger")=="REST_CONFIRMATION":continue
                attempts.append((a,b,detail))
                scan=obj.get("paper_family_scan",{}) if engine=="SCANNER" else obj
                merv=[]
                for row in scan.get("outcomes") or []:
                    ident=row.get("identity") or []
                    if not ident or ident[:4]!=["MERV","ETFS","BYMA","ARS"]:continue
                    evidence=row.get("source_evidence") or {}
                    merv.append([safe(ident[-1]),safe(row.get("reason")),safe(evidence.get("unit_state"))])
                cover=obj.get("iol_trade_coverage") or {}
                counters={k:cover[k] for k in ("ws_resubscriptions","ws_last_resubscribe_ms","ws_max_resubscribe_ms") if type(cover.get(k))==int}
                depth={k:v for k,v in (cover.get("depth_shadow") or {}).items()
                       if re.fullmatch("[a-z_]{1,48}",k) and type(v)==int and v>=0}
                signals={safe(f):{safe(k):v for k,v in counts.items() if k.startswith("EXIT_SHADOW_") and type(v)==int}
                         for f,counts in (scan.get("scanner_turns") or {}).items() if isinstance(counts,dict)}
                counts=Counter()
                for item in (scan.get("outcomes") or scan.get("variant_results") or [])[:512]:
                    code=item.get("scanner_turn") or item.get("result") or "NO_VERIFICADO"
                    counts[safe(code)]+=1
                reasons=Counter(safe(y.get("reason") or y.get("result") or "NONE") for y in (scan.get("outcomes") or scan.get("variant_results") or [])[:512])
                inspected.append(dict(start=stamp(a),end=stamp(b),reconnect=counters,depth=depth,reasons=reasons,
                    validity=subset(scan,"complete incomplete cycle_trigger abort_reason"),
                    capacity=subset(obj.get("iol_capacity_cycle") or {},"authenticated subscribed complete abort_reason funded_dispatch"),
                    this_install=datetime.fromisoformat(a)>=datetime.fromisoformat(sys.argv[4]),
                    counts=counts,limits=subset(scan,"batch_limit evaluated_count dispatched_count deferred_count selected reads_started fresh_pairs"),
                    dispatch=subset((obj.get("iol_capacity_cycle") or {}).get("equity_dispatch") or {},
                    "measured_limit funded_dispatch_limit applied_limit promoted_slots promoted_fresh excluded_by_reason"),
                    signals={k:v for k,v in signals.items() if v},
                    release=scan.get("source_sha")==sys.argv[1] and scan.get("source_tree")==sys.argv[2],
                    merv=merv[:2]))
                if len(attempts)==3:break
            check=measured_dispatch(attempts[::-1],engine=engine,source_sha=sys.argv[1],source_tree=sys.argv[2],now=datetime.now(timezone.utc))
            assert check["entry_authority"] is False
            summary[engine]=dict(state=check["state"],inspected=inspected,measured=compact(check.get("cycles")))
        return summary
    def fci_diagnostics():
        from rc6_iol_daily_bar import valid_normalization_diagnostic
        from rc6_iol_family_reference import _fund_retry_pending
        from rc6_fund_paper_runtime import validate_native_lifecycle
        f=Path("/app/data/market/iol_family_reference_latest.json")
        assert f.is_file() and not f.is_symlink() and f.stat().st_size<8388608
        prior=_read(f)
        assert prior['real_money_authorized'] is False
        result=[]
        for k,symbol,state in db.execute("SELECT lifecycle_id,instrument,state FROM paper_family_lifecycle WHERE family='FCI' ORDER BY updated_at DESC LIMIT 80"):
            row=dict(symbol=safe(symbol),state=safe(state))
            try:
                hist=validate_native_lifecycle(db,k,now)
                row["verified"]=hist["state"]==state
                rows=db.execute("SELECT event_id,to_state,detail_json FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT 257",(k,)).fetchall()
                meta=db.execute("SELECT metadata_json FROM paper_family_lifecycle WHERE lifecycle_id=?",(k,)).fetchone()[0]
                row["prefix"]=(meta==rows[-1][2] and k=='paper-fci-parking:v1:'+hist['entry']['calendar_date']+':'+symbol
                       and rows[0][0]==k+':subscribe' and all(i==k+':'+t+':'+json.loads(d).get('mark',{}).get('valuation_date','') for i,t,d in rows[1:]))
                if symbol=="ADBARFA":
                    history=prior.get("fci_nav_histories",{}).get(symbol)
                    bars=observed_history(history,symbol,"ARS",now) if history else {}
                    for mark in bars.values():
                        if mark.get("valuation_date")=="2026-12-14":
                            row["native"]=subset(mark,"valuation_date provider_bar_at known_at")
                            row["confirmation"]=subset(mark.get("nav_confirmation",{}),"first_received_at match")
            except Exception as exc:
                row["reason"]=safe(str(exc)) if re.fullmatch("FCI_[A-Z_0-9]{1,90}",str(exc)) else type(exc).__name__
            flow=db.execute("SELECT to_state,occurred_at,amount FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT 32",(k,)).fetchall()
            row["events"]=[[safe(s),stamp(t)] for s,t,_ in flow]
            row["accounting"]=dict(debits=sum(Decimal(value)<0 for _,_,value in flow),
                                   credits=sum(Decimal(value)>0 for _,_,value in flow),
                                   dated_credit=sum(s=="REDEEMED" and Decimal(value)>0 and
                                       datetime.fromisoformat(t).astimezone(TZ).date()==local.date() for s,t,value in flow))
            if state in ("SUBSCRIBE_REQUESTED","PENDING","REDEEM_REQUESTED"):
                rd=prior.get("fci_nav_reads",{}).get(symbol,{})
                diag=rd.get("normalization_diagnostic")
                row["read"]=dict(attempt=stamp(rd.get("attempted_at")),stage=safe(rd.get("stage")),reason=safe(rd.get("reason")),
                   requested=safe(rd.get("requested_valuation_date")),waiting=_fund_retry_pending(rd,now))
                rejected=rd.get("nav_close_rejection")
                if isinstance(rejected,dict) and symbol=="ADBARFA":
                    row["read"]["nav_close"]=subset(rejected,"provider_bar_at publication_floor received_at response_sha256 valuation_date")
                if symbol=="ADBARFA" and rd.get("reason")=="FCI_DAILY_NAV_PROVENANCE_INVALID":
                    row["read"]["clock_evidence"]="SOURCE_CLOCK_RECORDED" if rejected else "NO_SOURCE_CLOCK_RECORDED"
                if valid_normalization_diagnostic(diag):
                    row["read"]["diagnostic"]={key:diag[key] for key in ("specific_validation_reason","row_count","declared_row_count","first_bar_field_types","bar_layout","clock_flags","response_sha256")}
            result.append(row)
        return result
    def depth_since_release():
        from rc6_shadow_runtime.preopen import _reported_unit, IDENTITY_FIELDS
        start=datetime.fromisoformat(sys.argv[4])
        assert start<=now
        # Hard cap on indexed reads, including unrelated snapshots. No raw evidence leaves the container.
        rows=db.execute("""SELECT symbol, asset_class, market, currency, settlement, book_at, observed_at,
                bid, ask, bid_size, ask_size, metadata_source, last_kind,
                CASE WHEN length(CAST(contract_json AS BLOB))<=4096 THEN contract_json END AS contract_json,
                CASE WHEN length(CAST(iol_trade_evidence AS BLOB))<=4096 THEN iol_trade_evidence END AS native_evidence,
                length(CAST(iol_trade_evidence AS BLOB))>4096 AS oversized_receipt
            FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd
            WHERE julianday(observed_at) BETWEEN julianday(?) AND julianday(?)
            ORDER BY julianday(observed_at) DESC,id DESC LIMIT 513""",(start.isoformat(),now.isoformat())).fetchall()
        stats={}
        for raw in rows[:512]:
            row=dict(raw)
            family=row["asset_class"]
            if family not in ("ACCIONES","CEDEARS","ETFS") or row["metadata_source"]!="IOL_REST":continue
            if not start<=datetime.fromisoformat(row["observed_at"])<=now:continue
            agg=stats.setdefault(family,dict(trades=0,other=0,trace=0,basis=0,labels=Counter(),reasons=Counter(),
                                                    last=stamp(row["observed_at"]),earliest=None))
            agg["earliest"]=stamp(row["observed_at"])
            if row["last_kind"]!="TRADE":
                agg["other"]+=1
                continue
            agg["trades"]+=1
            try: native=json.loads(row["native_evidence"] or "{}")
            except (TypeError,ValueError):native={}
            if not isinstance(native,dict):native={}
            trace=native.get("depth_trace")
            agg["trace"]+=int(isinstance(trace,dict))
            agg["basis"]+=int(isinstance(native.get("depth_basis"),dict))
            labels=trace.get("labels") if isinstance(trace,dict) else None
            if isinstance(labels,str) and re.fullmatch("[-SUXC]{3}",labels):agg["labels"][labels]+=1
            key=dict(zip(IDENTITY_FIELDS,(row["symbol"],family,row["market"],row["currency"],row["settlement"])))
            unit,reason=_reported_unit(row,key,Counter())
            agg["reasons"][safe(reason)]+=1
        return dict(start=start.isoformat(),through=now.isoformat(),sampled=min(len(rows),512),
                    truncated=len(rows)>512,families=stats)
    def saved_rankings():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import EvidenceFiles,streamed_digest
        from rc6_shadow_runtime.worker import session_context
        files=EvidenceFiles(artifact_root(path)/"dynamic-shadow")
        context=session_context(now)
        assert context["session"]=="2026-12-15"
        stem="preopen-"+context["session"]
        fields=("stage morning_minutes status calendar_status cutoff knowledge_cutoff ready_catalog_count "
                "stage_ms read_errors budget_exhausted truncated_sources unavailable_sources iol_activity_only "
                "source_rows_read accepted_rows rejected_inputs depth_unit_diagnostics history_version_diagnostics "
                "symbol_references reference_diagnostics iol_references")
        def quality(q):
            values=subset(q,fields)
            for key in ("budget_exhausted","truncated_sources","unavailable_sources"):
                values[key]=[v if isinstance(v,str) and re.fullmatch("[A-Za-z_:]{1,75}",v) else safe(v)
                             for v in q.get(key,[])[:32]]
            return values
        def one(name):
            frozen=files.read(name,compact_preopen=True)
            if frozen is None:return dict(state="ABSENT")
            result={"state":"OBSERVED","quality":quality(frozen["quality"]),"engines":{}}
            for engine in ("EQUITY_SPOT","SCALPING"):
                part=frozen["frozen"][engine]
                data=part["payload"]
                assert streamed_digest(data)==part["digest"]
                known=data.get("knowledge_cutoff") or data["cutoff"]
                assert datetime.fromisoformat(data["cutoff"])==context["cutoff"]
                assert context["cutoff"]<=datetime.fromisoformat(known)<=datetime.fromisoformat(data["frozen_at"])<context["opening"]
                counts=defaultdict(Counter)
                for row in data["rows"]:
                    family=row["identity"][1]
                    if family not in ("ACCIONES","CEDEARS","ETFS"):continue
                    agg=counts[family]
                    agg["denominator"]+=1
                    agg["accepted"]+=int(row.get("tradeable") is True)
                    origin=row.get("provenance") or {}
                    agg["with_history"]+=int((origin.get("history_rows") or 0)>0)
                    agg["with_book"]+=int((origin.get("observation_rows") or 0)>0)
                    agg.update(safe(k) for k in row.get("reason_codes",[]))
                result["engines"][engine]=dict(frozen_at=stamp(data["frozen_at"]),cutoff=stamp(data["cutoff"]),
                    known=stamp(known),sha256=part["digest"],families=counts)
            return result
        cuts={}
        for tag in ("t45","t20","t10"):
            prefix=stem+("-"+tag if tag!="original" else "")
            cut=one(prefix+".json.gz")
            if cut["state"]=="ABSENT" and tag!="original":
                rejected=files.read(prefix+"-rejected.json")
                if rejected:
                    cut=dict(state="REJECTED",at=stamp(rejected["as_of"]),reason=safe(rejected["reason"]),
                             quality=quality(rejected["attempt_quality"]))
            cuts[tag]=cut
        return cuts
    if int(sys.argv[3])==34:
        db.rollback()
        deadline=time.monotonic()+5

        db.rollback()
        deadline=time.monotonic()+6
        db.execute("BEGIN")

        db.rollback()
        deadline=time.monotonic()+4
        observe("cycles",cycles)

        db.rollback()
        deadline=time.monotonic()+4
        observe("telemetry",telemetry)
    else:
        assert int(sys.argv[3])==3
        db.rollback()
        observe("preopen",saved_rankings)
    start="2026-12-15T13:30:00+00:00"
    def p2_clock():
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
        return dict(cut=now.isoformat(),attempt_at=stamp(audit.get("cycle_at")),terms=terms,state=safe(snap.get("section_states",{}).get("caucion:ARS")),reference=when,
                    failure=safe(audit.get("failure")),qualified=len(offers),holds=list(map(safe,holds))[:15],attempts=attempts,
                    open_count=db.execute("select count(*) from paper_cauciones where status='OPEN'").fetchone()[0])
    def contract_sources():
        f=Path("/app/data/market/iol_family_reference_latest.json")
        assert f.is_file() and not f.is_symlink() and f.stat().st_size<8388608
        native=_read(f)
        assert native["real_money_authorized"] is False and native["decision_effect"]=="OBSERVE_ONLY"
        groups=native.get("section_states",{})
        opt=Counter(safe(v) for k,v in groups.items() if k.startswith('options:'))
        fixed=native.get('fixed_income_shadow_books') or {}
        candidates=[x for x in native.get("records",[]) if x.get("instrument_type") in ("BONOS","ON","LETRAS","OBLIGACIONES")]
        has=[x.get("fixed_income_analytics")or{} for x in candidates]
        result=dict(collected=stamp(native.get("refreshed_at")),source=safe(native.get("source")),
            scope=safe(native.get("collection_scope")),options=opt,debt=safe(groups.get("fixed_income")),
            fixed_books=len(fixed),fixed_refs=len(has),fixed_flows=sum(bool(x.get("flows"))for x in has),
            cash=safe(groups.get("cauciones")))
        under=[]
        for sym,fam,ccy,venue,sett,parent in db.execute("""SELECT f.ticker,f.instrument_type,f.currency,f.market,
                     f.settlement,CASE WHEN json_valid(f.metadata_json) THEN json_extract(f.metadata_json,'$.financial_contract_v17.underlying') END
                     FROM financial_instrument_catalog f JOIN candidate_identity_v2 ci USING
                     (ticker,instrument_type,market,currency,settlement)
                     WHERE f.instrument_type='OPCIONES' AND f.market='BYMA' AND f.currency='ARS' AND f.settlement='INMEDIATA'
                     AND f.status='AVAILABLE' AND f.capability='READY_PAPER_OPTION_LONG' AND
                     (ci.status='AVAILABLE' OR (ci.can_simulate=0 and ci.status='PAUSED_EXPLICIT' and ci.detail like 'PAUSED_EXPLICIT:OPTION_CONTRACT_UNRESOLVED;%'))
                     ORDER BY f.ticker LIMIT 1501"""):
            under.append([safe(sym),safe(parent)])
        result.update(underlying=len(under),known=sum(bool(y) for x,y in under),limited=len(under)==1501)
        return result
    def independent():
        from rc6_futures_visor import CONTRACTS,SOURCE
        from di_caucion_cash_sweep_runtime_hf6 import configured_paper_schedule,paper_sweep_enabled
        schedule=configured_paper_schedule(now)
        row=db.execute("SELECT heartbeat_at,state,code,real_orders_sent,last_attempt_at FROM paper_caucion_cash_sweep_state WHERE id=1").fetchone()
        cash=[stamp(row[0]),safe(row[1]),safe(row[2]),row[3],stamp(row[4])]
        changes=[]
        for ts,body in db.execute("""SELECT event_at,detail FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                  WHERE event_type='A3_FUTURES_PAPER_SOURCE' and julianday(event_at)>=julianday(?)
                  ORDER BY julianday(event_at) DESC,id DESC LIMIT 16""",(start,)):
            event=json.loads(body)
            assert set(event["observed_contracts"])<=set(CONTRACTS)
            changes.append([stamp(ts),safe(event["state"]),event["observed_contracts"]])
        snap=[]
        for sym in sorted(CONTRACTS):
            data=db.execute("""select observed_at,trade_at,book_at,bid,ask,bid_size,ask_size,opening_block_reason from market_snapshots
                where symbol=? and metadata_source=? and source='PRODUCTION_PAPER' and observed_at>=? order by id desc limit 1""",
                    (sym,SOURCE,start)).fetchone()
            if data:
                t,tr,b,bid,ask,bs,az,hold=data
                snap.append([safe(sym),stamp(t),stamp(tr),stamp(b),all(Decimal(u or '0')>0 for u in (bid,ask,bs,az)),safe(hold)])
        return dict(sweep=paper_sweep_enabled(),cash=cash,clocks={k:v.isoformat() for k,v in schedule.items() if isinstance(v,datetime)},
            changes=changes,snap=snap)
    def notices():
        floor="2026-12-15T03:00:00+00:00"
        snaps=[]
        by_kind=Counter()
        delivered=Counter()
        for row in db.execute("""SELECT event_key,kind,created_at,state,attempts,sent_at,
                               message_id IS NOT NULL AND message_id<>'',last_error,priority,substr(body,1,3400)
                     FROM paper_notification_outbox WHERE julianday(created_at)>=julianday(?) OR state IN ('SENDING','PENDING')
                     ORDER BY id DESC LIMIT 301""",(floor,)):
            key,kind,created,state0,n,sent,ack,err,priority,body=row
            item=dict(kind=safe(kind),at=stamp(created),state=safe(state0),attempts=n,sent=stamp(sent),
                ack=bool(ack),error=safe(err) if err else None,priority=priority)
            by_kind[safe(kind)]+=1
            delivered[safe(state0)]+=1
            if kind.startswith('OPERATIONAL_HEALTH'):
                item["component"]=safe(key.split(':')[1])
                item["pair"]=hashlib.sha256(key.replace(':GOOD:',':BAD:').encode()).hexdigest()[:16]
            if sent:item['latency_s']=round((datetime.fromisoformat(sent)-datetime.fromisoformat(created)).total_seconds(),2)
            if kind=='INTROSPECTION':
                codes=[]
                for part in body.splitlines()[1:10]:
                    if re.fullmatch("[a-z0-9_:=]{1,96}",part):codes.append(part)
                    elif 'IOL REST' in part:
                        codes.append('IOL_RATE' if '429' in part else 'IOL_BOOK' if 'Current/Book' in part else 'IOL_AUTH')
                    else:codes.append(safe(part))
                item['codes']=codes
            if kind in ('SESSION_PHASE','PAPER_EXIT_STATE','OPERATIONAL_HEALTH_RED','OPERATIONAL_HEALTH_RECOVERY','PAPER_ADMISSION_CHANGE') or kind.startswith('IOL_MCP'):
                item['labels']=list(dict.fromkeys(re.findall(r'\b(?:GO|HOLD|(?:PAPER|IOL|EXIT|OPEN|SESSION)_[A-Z_0-9]{2,80})\b',body)))[:12]
            if kind=="OPERATIONAL_HEALTH_RED":
                item["cause_flags"]=[k for k,t0 in (("401","401"),("429","429"),("EXIT","lector de salidas"),("WS","flujo de negocios"),("GATEWAY","Gateway local"),("404","404"),("STALE","vencido"),("RENEWAL","renovación de sesión")) if t0 in body]
            snaps.append(item)
        recent=db.execute("SELECT incident_key IS NOT NULL,auth_at,first_pair_at,checked_at FROM paper_iol_health_incident WHERE id=1").fetchone()
        incident=[bool(recent[0]),*(stamp(i) for i in recent[1:])] if recent else None
        return dict(since=floor,truncated=len(snaps)==301,by_kind=by_kind,states=delivered,events=snaps,incident=incident)
    def trace_bad():
        out=[]
        for a,b,selected,ok,detail in db.execute("""SELECT started_at,finished_at,selected_count,successful_count,
             CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 650"""):
            if datetime.fromisoformat(a)<datetime.fromisoformat(start):break
            if not b or datetime.fromisoformat(b)>now:continue
            try: obj=json.loads(detail[detail.index("{"):])
            except (TypeError,ValueError,AttributeError):continue
            scan=obj.get("paper_family_scan") or {}
            if not ok or scan.get('hold_reason') not in (None,'IOL_SERVICE_WINDOW_DEFERRED') or (not scan.get("fresh_pairs")):
                c=obj.get("iol_capacity_cycle") or {}
                out.append(dict(begin=stamp(a),end=stamp(b),selected=selected,ok=ok,
                    cause=safe(scan.get("hold_reason")),reason=Counter(safe(i.get("reason"))for i in scan.get("outcomes",[])),
                    auth=subset(c,"authenticated subscribed rate_limited_attempts complete"),
                    service=subset(obj.get("iol_scan_timings_ms") or {},"readiness dispatch_setup stages"),
                    demand=compact((obj.get("active_plan",{}).get("iol_adaptive_batch")or{}).get("demand_by_family")),
                    fresh=compact(scan.get("fresh_pairs"))))
        return out[:80]
    if int(sys.argv[3])==34:
        for key,fn in (("notifications",notices),):
            db.rollback()
            deadline=time.monotonic()+4
            observe(key,fn)
    def notice_proof():
        delivery=report["notifications"]["events"]
        reds=[datetime.fromisoformat(item["at"]) for item in delivery if item["kind"]=="OPERATIONAL_HEALTH_RED"]
        samples=[]
        for i,a,b,sel,ok,bad,detail in db.execute("""SELECT id,started_at,finished_at,selected_count,successful_count,0,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 750"""):
            if datetime.fromisoformat(a)<datetime.fromisoformat(start):break
            if not b or not any(-70<=(datetime.fromisoformat(b)-red).total_seconds()<=40 for red in reds):continue
            try:obj=json.loads(detail[detail.index('{'):])
            except (TypeError,ValueError,AttributeError):obj={}
            scan=obj.get("paper_family_scan") or {}
            c=obj.get("iol_capacity_cycle") or {}
            samples.append(dict(cycle=i,begin=stamp(a),end=stamp(b),ok=ok,sel=sel,requested=compact(obj.get('observation_counts')),
                reasons=Counter(safe(row.get("reason")) or "NONE" for row in scan.get("outcomes",[]) if isinstance(row,dict)),
                wire={k:v for k,v in ((obj.get("iol_wire_usage") or {}).get("http_results") or {}).items() if type(v)==int and v>0 and re.fullmatch(r"[a-z_]{1,32}/(?:[a-z_]{1,32}/(?:401|403|429)|oauth/200)",k)},
                stream=subset(obj.get('iol_trade_coverage') or {},"pool_state degradation_reason protected_subscribed protected_desired"),
                markets=subset(scan,"hold_reason reads_started fresh_pairs"),
                auth=subset(c,"authenticated subscribed rate_limited_attempts complete")))
        closed=[]
        for item in db.execute("""SELECT paper_id,symbol,asset_class,status,opened_at,closed_at,close_reason FROM paper_positions
              WHERE source='PRODUCTION_PAPER' AND julianday(opened_at) BETWEEN julianday(?) AND julianday(?) ORDER BY rowid DESC LIMIT 80""",(start,now.isoformat())):
            key,sym,family,st,op,cl,cause=item
            events=[]
            for evt in ('PAPER_EXIT_STATE','FI_NATIVE_PAPER_MARKET_SALE','PAPER_FILLED_BUY','PAPER_FILLED_SELL'):
                events.extend([[safe(e[0]),stamp(e[1])] for e in db.execute("""SELECT event_type,event_at FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                      WHERE event_type=? AND julianday(event_at)>=julianday(?) AND paper_id=? LIMIT 24""",(evt,start,key))])
            messages=[[safe(k),stamp(t),safe(s)] for k,t,s in db.execute("""SELECT kind,created_at,state FROM paper_notification_outbox
                   WHERE event_key=? OR (event_key LIKE 'paper-event:%' AND instr(body,?)>0 AND julianday(created_at)>=julianday(?)) LIMIT 24""",("paper-exit:"+key,key,start))]
            closed.append(dict(symbol=safe(sym),family=safe(family),status=safe(st),entry=stamp(op),end=stamp(cl),
                               why=safe(cause),events=events,bus=messages))
        failures={}
        for red in reds[:32]:
            codes=Counter()
            for ts,raw in db.execute("""SELECT event_at,detail FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                     WHERE event_type='SCANNER_FAILURE' AND julianday(event_at) BETWEEN julianday(?)-30.0/86400 AND julianday(?)+0.5/86400
                     ORDER BY julianday(event_at) DESC LIMIT 80""",(red.isoformat(),red.isoformat())):
                try: f=json.loads(raw)
                except ValueError:continue
                if f.get("schema")=="rc6.scanner.failure.v1" and f.get("market_provider")=="IOL_REST":
                    codes[(safe(f["reason"]),safe(f.get('phase')),stamp(f.get('cycle_started')))]+=1
            failures[red.isoformat()]=[[*k,n] for k,n in codes.items()]
        return dict(cycles=samples,investments=closed,failures=failures)
    if int(sys.argv[3])==34:
        db.rollback()
        deadline=time.monotonic()+4

        observe("notice_proof",notice_proof)
        db.rollback()
        deadline=time.monotonic()+3
        def sampling():
            nowrow=db.execute("SELECT state,checked_at,detail FROM api_health WHERE component='PAPER_SIGNAL_SAMPLING'").fetchone()
            result={}
            if nowrow:
                state0,ts,detail=nowrow
                data=json.loads(detail[detail.index("{"):]) if "{" in detail and detail.endswith("}") else {}
                result=dict(state=safe(state0),at=stamp(ts),catalog_error=detail.startswith("CATALOG_READ_ERROR"),
                    metrics=subset(data,"feasible focus_feasible rotation_feasible full_catalog_feasible dispatch_limit rotation_slots rotation_pool focus_count required_samples estimated_samples_per_window rotation_estimated_samples_per_window scanner_batch_limit planned_exit_calls planned_auth_calls"))
            result["previous"]=[]
            for kind,t,raw in db.execute("""SELECT event_type,event_at,substr(detail,1,1000) FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                WHERE event_type IN ('SAMPLING_INFEASIBLE','CATALOG_READ_ERROR') AND julianday(event_at) BETWEEN julianday('2026-12-15T17:52:20+00:00') AND julianday('2026-12-15T17:52:30+00:00') LIMIT 8"""):
                try:raw_budget=json.JSONDecoder().raw_decode(raw.split('"active_budget":',1)[1].lstrip())[0]
                except (IndexError,ValueError,TypeError,AttributeError):raw_budget={}
                result["previous"].append([safe(kind),stamp(t),subset(raw_budget,"slots active_observable_requested catalog_ready required_samples")])
            return result
        observe("sampling",sampling)
        db.rollback()
        deadline=time.monotonic()+3

    if int(sys.argv[3])==34:
        db.rollback()
        deadline=time.monotonic()+4
        def equity_probe():
            from rc6_dynamic_universe.iol_capacity import read_cycles,safe_iol_capacity
            assert db.execute("PRAGMA query_only").fetchone()[0]==1 and state()==("PRODUCTION_PAPER",0)
            tx=["TXAR","ACCIONES","BYMA","ARS","A-24HS"]
            req=[tx[0],tx[1],tx[4]]
            out=dict(rows=[],complete=True)
            high=db.execute("SELECT max(id) FROM universe_cycle_metrics").fetchone()[0]
            sql="""SELECT id,started_at,finished_at,selected_count,successful_count,
                   CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
                   FROM universe_cycle_metrics WHERE id BETWEEN 20572 AND 20624 OR id BETWEEN ? AND ?
                   ORDER BY id DESC LIMIT 86"""
            for i,a,b,n,k,raw in db.execute(sql,(high-31,high)):
                if time.monotonic()>deadline-.5:out["complete"]=False;break
                if not b or datetime.fromisoformat(b)>now:continue
                item=dict(id=i,start=stamp(a),end=stamp(b),selected=n,ok=k)
                out["rows"].append(item)
                try:
                    o=json.loads(raw[raw.index("{"):])
                    s=o["paper_family_scan"]
                    if (s.get("source_sha"),s.get("source_tree"))!=tuple(sys.argv[1:3]):
                        item["state"]="OTHER_RELEASE";continue
                    p=o["active_plan"];c=o["iol_capacity_cycle"]
                    d=p.get("iol_shadow_selection") or c.get("equity_dispatch") or {}
                    rows=s.get("outcomes") or []
                    item.update(complete=c.get("complete") is True,hold=safe(s.get("hold_reason")),
                        auth=c.get("authenticated") is True,sub=c.get("subscribed") is True,
                        previous=stamp(s.get("previous_scanner_started_at")),proof=bool(c.get("funded_dispatch")),
                        equity_pairs=len(c.get("pairs",[])),started=sum(r.get("read_started") is True for r in rows),
                        turns=Counter(safe(r.get("scanner_turn")) or "UNKNOWN" for r in rows),
                        txar_pinned=req in (p.get("pinned") or []),
                        txar_pair=any(v[0]==tx for v in c.get("pairs",[])),
                        txar=[subset(r,"priority scanner_turn read_started fresh_pair reason") for r in rows if r.get("identity")==tx][:1],
                        txar_excluded=[safe(r.get("reason")) for r in p.get("iol_equity_exclusions",[]) if r.get("identity")==tx][:1],
                        plan=subset(o,"feasible required_samples estimated_samples_per_window focus_count rotation_slots rotation_pool"),
                        batch=subset(p.get("iol_adaptive_batch") or {},"window_slots rolling_slots protected_positions dispatch_limit fresh_candidates"),
                        budget=subset(c.get("budget") or {},"scanner_batch_limit planned_exit_calls uncached_exit_calls calls_per_minute"),
                        equity=subset(d,"status measured_limit applied_limit reserved_slots pinned_equity_slots priority_room eligible_candidates promoted_slots promoted_started promoted_fresh reason_codes excluded_by_reason"))
                    # Offline cut at the recorded end, never the decision at the start.
                    cut=datetime.fromisoformat(b)
                    chain=read_cycles(db,through=cut)
                    if not chain or chain[-1].get("finished_at")!=b:
                        item["end_replay"]={"state":"NO_VERIFICADO"};continue
                    replay=safe_iol_capacity(chain,as_of=cut)
                    item["end_replay"]=dict(**subset(replay,"safe_limit reason_codes"),
                        txar_measured=tuple(tx) in map(tuple,replay.get("measured_identities",[])),
                        **subset(replay.get("observation") or {},"completed_cycles distinct_pairs_per_cycle fresh_measured_identities minimum_useful_batch safety_reserved"))
                except (TypeError,ValueError,IndexError,KeyError,AttributeError,OverflowError):
                    item["state"]="NO_VERIFICADO"
            return out
        observe("equity_probe",equity_probe)
        db.rollback()
        deadline=time.monotonic()+3

    if int(sys.argv[3])==34:
        db.rollback()
        deadline=time.monotonic()+5
        def capacity_series():
            # Exact clocks at each historic cutoff. Hash equality-only identifiers.
            from rc6_dynamic_universe.iol_capacity import _rate_receipt, safe_iol_capacity
            assert db.execute("PRAGMA query_only").fetchone()[0]==1
            def hashed(v):
                if isinstance(v,str) and re.fullmatch('[0-9a-f]{64}',v):
                    return hashlib.sha256(v.encode()).hexdigest()
            def shape(d):
                for k,v in d.items():
                    if isinstance(v,dict):yield from shape(v)
                    elif type(v) not in (float,int) and not (isinstance(v,str) and re.fullmatch(r'[A-Z0-9_]{1,70}',v)):raise ValueError
                yield True
            base=datetime.fromisoformat(start)
            history=[]
            result=dict(raw=[],release=sys.argv[1],complete=False)
            size=0
            fields="calls_per_minute scanner_batch_limit scanner_calls_per_instrument batches_per_minute planned_exit_calls planned_auth_calls planned_collector_calls uncached_exit_calls exit_scope_sha256".split()
            for idx,t0,t1,detail in db.execute("""SELECT id,started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
                   FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1300"""):
                if datetime.fromisoformat(t0)<base:
                    result["complete"]=True;break
                if time.monotonic()>deadline-.28 or size>3000000:break
                if not t1 or datetime.fromisoformat(t1)>now:continue
                meta=dict(id=idx,started_at=stamp(t0),finished_at=stamp(t1))
                try:
                    obj=json.loads(detail[detail.index("{"):])
                    c=obj["iol_capacity_cycle"]
                    scan=obj["paper_family_scan"]
                    if (scan['source_sha'],scan['source_tree'])!=tuple(sys.argv[1:3]):raise ValueError
                    if "funded_dispatch" in c:raise ValueError
                    meta.update(hold=safe(scan.get("hold_reason")),previous=stamp(scan.get("previous_scanner_started_at")))
                    b=c["budget"]
                    if any(k not in fields or (k!="exit_scope_sha256" and type(v)!=int) for k,v in b.items()):raise ValueError
                    r=_rate_receipt(obj["iol_wire_budget"])
                    if not r or not all(shape(r)):raise ValueError
                    if not c.get('rate_control') or any(r.get(k)!=v for k,v in c["rate_control"].items()):raise ValueError
                    if c["schema"]!="rc6.iol-scanner-capacity.v1" or c["provider"]!="IOL_REST":raise ValueError
                    clone=dict(schema=c["schema"],provider=c["provider"],generation=hashed(c["generation"]),
                         rate_control=r,budget=dict(b),started_at=stamp(t0),finished_at=stamp(t1),pairs=[])
                    for k in ("complete","authenticated","subscribed","wire_attempts","rate_limited_attempts","scanner_asset_reuses_total"):
                        if k in c:
                            if type(c[k]) not in (bool,int):raise ValueError
                            clone[k]=c[k]
                    if "exit_scope_sha256" in b:clone["budget"]["exit_scope_sha256"]=hashed(b["exit_scope_sha256"])
                    if len(c["pairs"])>120:raise ValueError
                    for key,tr,bk,rec,owner in c["pairs"]:
                        if len(key5(key))!=5 or any(not re.fullmatch(r'[A-Z0-9_.$/&() -]{1,32}',i) for i in key):raise ValueError
                        clone["pairs"].append([key,stamp(tr),stamp(bk),stamp(rec),hashed(owner)])
                    meta["c"]=clone
                    e=c.get("equity_dispatch") or {}
                    meta["applied"]=subset(e,"status measured_limit applied_limit eligible_candidates promoted_slots promoted_started promoted_fresh reason_codes")
                except (ValueError,TypeError,IndexError,KeyError,AttributeError):
                    meta['gap']=sys.exc_info()[2].tb_lineno
                history.append(meta)
                size+=len(json.dumps(meta))
            history.reverse()
            for j,meta in enumerate(history):
                if j<2 or any('gap' in v for v in history[j-2:j+1]):continue
                a=[v["c"] for v in history[j-2:j+1]]
                seen=safe_iol_capacity(a,as_of=datetime.fromisoformat(meta["finished_at"]))
                meta["prior_result"]=[seen["safe_limit"],safe(next(iter(seen["reason_codes"]),"OK"))]
            result['raw']=history
            return result
        observe("capacity_series",capacity_series)
        db.rollback()
        deadline=time.monotonic()+3

    def local_events():
        result={}
        for evt in ("IOL_GATEWAY_METRICS_UNVERIFIED","IOL_GATEWAY_REATTACH_REQUIRED","EXIT_READER_GATEWAY_ATTACH_ERROR","EXIT_BOOK_ERROR","OPERATIONAL_ALERT_ERROR","SCANNER_FAILURE","IOL_TRADE_PREPARE_HOLD"):
            vals=[]
            for ts,raw in db.execute("""select event_at,substr(detail,1,1000) from paper_events indexed by idx_shadow_event_type_at_jd where event_type=? and julianday(event_at)>=julianday(?)-10./1440 order by julianday(event_at) desc limit 21""",(evt,now.isoformat())):
                if evt=="SCANNER_FAILURE":
                    try:
                        why=subset(json.loads(raw),"phase reason cause_code cycle_started")
                    except ValueError:why=None
                else:why=raw if raw in ("OperationalError","TimeoutError","SharedFeedUnavailable","IOLRestError","BrokenPipeError","OSError","ConnectionError","RuntimeError") else safe(raw)
                vals.append([stamp(ts),why])
            if vals:result[evt]=vals
        return result
    deadline=time.monotonic()+2
    observe("local_events",local_events)
    def dashboard_read():
        from rc6_trader_dashboard.projection import Store,Projection
        from rc6_trader_dashboard.views_trading import fund_paper_receipt
        from rc6_trader_dashboard.fund_movements import render_movements
        from rc6_trader_dashboard.views_validation import _review_at_cut
        from rc6_validation_projection import read
        with Store(path,now=now) as st:
            assert st.connection.execute("PRAGMA query_only").fetchone()[0]==1
            pp=Projection(st)
            tick=fund_paper_receipt(pp)
            html=render_movements(pp,tick)
            visible=re.findall("data-fund-movement='([A-Z_]+)' data-fund-instrument='([A-Z0-9.-]+)'",html)
            numbers=[int(x) for x in re.findall("data-fund-count='([0-9]+)'",html)]
            result=dict(overall=numbers,shown=len(visible),matching=sum(i=="ADBARFA" for k,i in visible),
                     statuses=Counter(k for k,i in visible),unreconciled=html.count("no concilia"),
                     tick=bool(tick),two_pages=len(numbers)==2 and sum(min(n,10)for n in numbers)==len(visible))
        review=read()
        check=review.get("current_review") or {}
        review_at=datetime.fromisoformat(check["evaluated_at"])
        audits=_review_at_cut(review,review_at)
        evidence={safe(k):dict(verified=v["verified"],state=safe(v["status"]),flags=Counter(safe(w.get("status"))for w in v.get("checks",{}).values()))for k,v in audits.items()}
        return dict(fci=result,snapshot=safe(review.get("snapshot_status")),source=check.get("source_sha")==sys.argv[1],
                    deployment=check.get("deployment_sha")==marker["deployment_sha"],milestones=evidence,probe_at=now.isoformat(),review_at=review_at.isoformat(),
                    checks={k:[(safe(v.get("status")),stamp(v.get("observed_at"))) for v in audits[k].get("checks",{}).values()] for k in ("M1","M2","M3","M7")})
    db.rollback()
    deadline=time.monotonic()+4
    observe("dashboard_read",dashboard_read)
    def learning_audit():
        from rc6_trader_dashboard.projection import Store,Projection
        from rc6_trader_dashboard.datasets import shadow_rows
        from rc6_counterfactual_results import read_page as outcomes
        from rc6_counterfactual_close import read_page as close
        from rc6_trader_dashboard import counterfactuals as cf
        with Store(path,now=now) as st:
            assert st.connection.execute("PRAGMA query_only").fetchone()[0]==1
            pp=Projection(st)
            lab={}
            for role,cut in (("now",pp.shadow),("history",pp.shadow_history),("selected",pp.live_selection),("live_learning",getattr(pp,"live_learning",{}))):
                rep=cut.get("report") or {}
                entry=rep.get("entry_signal_lab") or {}
                exp=entry.get("cohorts") or []
                lab[role]=dict(coverage=compact(entry.get('experiment_coverage')),state=safe(cut.get("state")),reason=safe(cut.get("reason")),as_of=stamp(rep.get("as_of")),
                    published=safe(entry.get("status")),lab_at=stamp(entry.get("as_of")),exposed=len(exp),fields=sorted(k for k in entry if re.fullmatch('[a-z_]{1,48}',k)),
                    counts={k:v for k,v in entry.items() if type(v) in (int,bool) and re.fullmatch('[a-z_]{1,48}',k)},
                    families=[[safe(i.get("family")),i.get("observations")] for i in exp[:10]])
            def report(page):
                return dict(rows=len(page.rows or []),total=page.total,state=safe(page.state),
                            reason=safe(page.reason),as_of=stamp(page.as_of) if isinstance(page.as_of,str) else None)
            for slot in ("signals","experiments"):lab[slot]=report(shadow_rows(pp,slot))
            for role,func in (("moment",cf.current_profiles),("profiles",cf.profile_decisions),("gates",cf.gates),("exits",cf.exits)):
                try:lab[role]=report(func(pp))
                except Exception as exc:lab[role]=type(exc).__name__
            for role,func in (("results",outcomes),("decisions",close)):
                try:
                    v=func(as_of=now,offset=0,db_path=path,session="2026-12-14")
                    lab[role]={k:t for k,t in v.items() if (type(t) in (int,bool) or k in ("state","session")) and re.fullmatch('[a-z_]{1,48}',k)}
                except Exception as exc:lab[role]=type(exc).__name__
            return lab
    db.rollback()
    deadline=time.monotonic()+4
    observe("learning_ledger",learning_audit)
    def outbox_schema():
        return [x[0] for x in db.execute("select name from sqlite_master where type='trigger' and name in ('paper_events_notify_v17','paper_events_notify_native_fi_v1') order by 1")]
    deadline=time.monotonic()+2
    observe("outbox_triggers",outbox_schema)
    def portfolio():
        active=[]
        for row in db.execute("""SELECT p.symbol,p.asset_class,p.opened_at,p.features_json,x.state,x.cause,x.due_at,x.supervised_at FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id) WHERE p.source='PRODUCTION_PAPER' AND p.status='OPEN' LIMIT 32"""):
            f=json.loads(row[3])
            active.append(dict(key=[safe(row[0]),safe(row[1]),stamp(row[2])],exit=[safe(row[4]),safe(row[5]),stamp(row[6]),stamp(row[7])],
                policy=subset(f.get("exit_policy")or{},"max_hold_minutes eod_at eod_disposition"),
                style=subset(f,"execution_style scalping_max_hold_minutes"),
                deadline=stamp((f.get("fixed_income_exit_plan")or{}).get("exit_at"))))
        audit=defaultdict(Counter)
        top=db.execute("SELECT max(id) FROM trade_gate_evaluations").fetchone()[0] or 0
        for row in db.execute("""SELECT decision_key,detail_json FROM trade_gate_evaluations WHERE id BETWEEN ? AND ? AND reason='FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY' AND julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?)""",(max(1,top-2047),top,start,now.isoformat())):
            proof=json.loads(row[1]).get("size_diagnostics") or {}
            f=safe(row[0].split(':')[2])
            labels=[label for label in proof.get("binding_limits",[]) if label in ("risk","cash","position_cap","total_cap","liquidity")]
            audit[f][",".join(labels) or "unverified"]+=1
            if labels:
                audit[f]["concurrent_tighter" if Decimal(proof["concurrent_risk_remaining"])<Decimal(proof["per_trade_risk_budget"]) else "per_trade_tighter"]+=1
                audit[f]["one_step_fits" if Decimal(proof["max_quantity_vn"])>=Decimal(proof["quantity_step"]) else "no_step_fits"]+=1
        return dict(active=active,binding=audit)
    def structural():
        sample=sectors.snapshot(path,now)
        stats=defaultdict(Counter)
        symbols=defaultdict(list)
        for item in sample['rows']:
            if item['scanner']:
                family=safe(item['family'])
                stats[family][safe(item['reason'])]+=1
                if item['entry']=="REQUIRES_LIVE_GATES" and family in ("LETRAS","OPCIONES") and len(symbols[family])<8:
                    symbols[family].append([safe(item["symbol"]),safe(item["settlement"])])
        return dict(counts=compact(sample["by_family"]),holds=stats,examples=symbols,totals=compact(sample["totals"]))
    def family_records():
        when="julianday(?) AND julianday(?)"
        def summary(q):
            return [[*(safe(x) for x in row[:-1]),row[-1]] for row in db.execute(q,(start,now.isoformat()))]
        return dict(start=start,
            positions=summary("SELECT asset_class,status,count(*) FROM paper_positions WHERE source='PRODUCTION_PAPER' AND julianday(opened_at) BETWEEN "+when+" GROUP BY 1,2"),
            fills=summary("SELECT p.asset_class, f.side,count(*) FROM paper_fills f JOIN paper_positions p USING(paper_id) WHERE f.source='PRODUCTION_PAPER' AND julianday(f.filled_at) BETWEEN "+when+" GROUP BY 1,2"),
            transitions=summary("SELECT family,to_state,count(*) FROM paper_family_lifecycle_events WHERE julianday(occurred_at) BETWEEN "+when+" GROUP BY 1,2"),
            native=summary("SELECT family,state,count(*) FROM paper_family_lifecycle WHERE julianday(updated_at) BETWEEN "+when+" GROUP BY 1,2"),
            caucion=summary("SELECT status,code,count(*) FROM paper_caucion_cash_sweep_attempts WHERE julianday(evaluated_at) BETWEEN "+when+" GROUP BY 1,2"),
            caucion_fills=summary("SELECT status,count(*) FROM paper_cauciones WHERE julianday(opened_at) BETWEEN "+when+" GROUP BY 1"),
            census=[[safe(f),safe(k),n] for f,k,n in db.execute("SELECT instrument_type,status,count(*) FROM financial_instrument_catalog GROUP BY 1,2")])
    def strategy():
        cutoff=now.isoformat()
        top=db.execute("SELECT max(id) FROM paper_decisions").fetchone()[0] or 0
        lo=max(1,top-255)
        while lo>1 and top-lo<14000:
            t=db.execute("SELECT decided_at FROM paper_decisions WHERE id>=? ORDER BY id LIMIT 1",(lo,)).fetchone()
            if t and datetime.fromisoformat(t[0])<datetime.fromisoformat(start):break
            lo=max(1,lo-256)
        first=db.execute("SELECT decided_at FROM paper_decisions WHERE id>=? ORDER BY id LIMIT 1",(lo,)).fetchone()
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
            WHERE d.id BETWEEN ? AND ? AND d.source='PRODUCTION_PAPER' AND julianday(d.decided_at) BETWEEN julianday(?) AND julianday(?)""",(lo,top,start,cutoff)):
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
        return dict(first_retained=stamp(first[0]) if first else None,last_id=top,lo=lo,
            futures_spacing=fut,debt=debt,actions=agg,after1130=after,variants={k:len(v) for k,v in asset.items()},observed=outcomes,gate=gates,
            why={k:v.most_common(20) for k,v in reason.items()})
    def census(engine):
        scanner=engine=="scanner"
        fields=("universe_cycle_metrics","started_at","finished_at","id",1100) if scanner else ("intraday_scalping_iol_cycles","attempted_at","completed_at","attempted_at",5200)
        table,first,last,by,limit=fields
        stats=defaultdict(lambda:defaultdict(Counter))
        unique=defaultdict(set)
        fresh=defaultdict(set)
        totals=Counter()
        recent=[]
        merv=[]
        epochs=[]
        exit_recovery=Counter()
        option_turns=[]
        bound=True
        earliest=latest=None
        for begin,end,detail in db.execute("SELECT "+first+","+last+",CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END FROM "+table+" ORDER BY "+by+" DESC LIMIT ?",(limit,)):
            if datetime.fromisoformat(begin)<datetime.fromisoformat(start):break
            if not end or datetime.fromisoformat(end)>now:continue
            if time.monotonic()>deadline-.12:bound=False;break
            earliest=stamp(begin)
            if not latest:latest=stamp(end)
            totals["cycles"]+=1
            try:obj=json.loads(detail[detail.index("{"):])
            except (TypeError,ValueError,AttributeError):totals["invalid"]+=1;continue
            s=obj.get("paper_family_scan") if scanner else obj
            if not isinstance(s,dict):totals["missing"]+=1;continue
            if scanner:
                ok=s.get("source_sha")==sys.argv[1] and s.get("source_tree")==sys.argv[2]
                totals["this_release"]+=int(ok)
                plan0=obj.get("active_plan") or {}
                specialist=plan0.get("iol_specialized_turn") or {}
                batch0=plan0.get("iol_adaptive_batch") or {}
                for fam,n in (batch0.get("demand_by_family")or{}).items():
                    if type(n)==int:stats[safe(fam)]["counts"]["demand"]+=n
                for cold in (plan0.get("cold")or[]):
                    if type(cold)==list and len(cold)==3:stats[safe(cold[1])]["counts"]["cold_plan"]+=1
                if specialist:totals["SPECIAL_"+(safe(specialist.get("family")) or "NONE")]+=1
                if specialist.get("family")=="OPCIONES" and len(option_turns)<8:
                    option_turns.append(dict(at=stamp(begin),turn=compact(specialist),read=[subset(x,"request priority reason read_started fresh_pair stage") for x in s["outcomes"] if x["request"] in (specialist.get("candidate"),specialist.get("planned"))]))
                wire=obj.get("iol_wire_usage") or {}
                calls=wire.get("http_results") or wire.get("by_route_status") or wire.get("by_route") or {}
                if isinstance(calls,dict):
                    for route,n in calls.items():
                        if type(n)==int and re.fullmatch("[a-z_]{1,30}/[a-z_]{1,32}/(401|429|403)",str(route)):
                            epochs.append([stamp(begin),route,n])
                if len(recent)<2:
                    t=obj.get("iol_scan_timings_ms") or {}
                    plan=(obj.get("active_plan")or{}).get("iol_adaptive_batch")or{}
                    recent.append(dict(start=stamp(begin),end=stamp(end),hold=safe(s.get("hold_reason")),
                        plan=subset(plan0,"iol_specialized_turn iol_mature_turn iol_dynamic_selection iol_signal_observations iol_stream_coverage iol_discovery_turn iol_rest_budget iol_family_rechecks"),
                        summaries={k:compact(v) for k,v in obj.items() if k in ("iol_activity_dispatch","observation_counts","iol_stream_subscriptions","opening_hold_reason","rotation_feasible","iol_trade_coverage") and isinstance(v,(int,bool,str,dict)) and len(str(v))<1800},
                        keys=sorted(k for k in plan0 if re.fullmatch("[a-z_]{1,48}",k)) if not recent else [],
                        counts=subset(s,"selected reads_started fresh_pairs eligible"),
                        budget=subset((obj.get("iol_capacity_cycle") or {}).get("budget") or {},"planned_exit_calls scanner_batch_limit"),
                        timing=subset(t,"readiness ws_priority_read dispatch_setup stages"),
                        batch={k:v for k,v in plan.items() if type(v) in (int,float) and re.fullmatch("[a-z0-9_]+",k)} if isinstance(plan,dict) else {},
                        latency=compact((obj.get("iol_wire_usage") or {}).get("latency_by_route_ms")),
                        variants=[dict(key=key5(item.get("identity")),proof=subset(item,"priority stage reason decision_state decision_action gate_state read_started fresh_pair equity_priority")) for item in (s.get("outcomes") or [])[:48]]))
                for key in ("selected","reads_started","fresh_pairs"):
                    for f,n in (s.get(key)or{}).items():
                        if type(n)==int:stats[safe(f)]["counts"][key]+=n
                totals[safe(s.get("hold_reason") or "COMPLETE")]+=1
            else:
                totals[safe(s.get("cycle_trigger") or "UNKNOWN")]+=1
                totals[safe(s.get("reason") or "NONE")]+=1
            for row in (s.get("outcomes") if scanner else s.get("variant_results")) or []:
                key=key5(row.get("identity"))
                f=key[1] if key else "UNKNOWN"
                if scanner and key and f=="ETFS" and key[0]=="MERV" and len(merv)<60:
                    ev=row.get("source_evidence") or row.get("scanner_evidence") or {}
                    merv.append([stamp(begin),safe(key[-1]),safe(row.get("reason")),safe(ev.get('unit_state'))])
                if scanner and isinstance(row.get('exit_signal_shadow'),dict):
                    sh=row['exit_signal_shadow']
                    exit_recovery["EXIT_SHADOW_"+str(safe(sh.get("signal")))]+=1
                if scanner and isinstance(row.get("exit_shadow_recovery"),dict):
                    link=row["exit_shadow_recovery"]
                    exit_recovery["EXIT_SHADOW_LINK_"+str(safe(link.get("state")))]+=1
                if key:unique[f].add(key)
                if key and row.get("fresh_pair") is True:fresh[f].add(key)
                stats[f]["counts"]["rows"]+=1
                for field in ("stage","reason","decision_state","gate_result","gate_reason","gate_veto","action","priority","result","admission_result"):
                    if row.get(field):stats[f][field][safe(row[field])]+=1
        else:
            if totals["cycles"]>=limit:bound=False
        for f in stats:
            stats[f]["counts"].update(unique=len(unique[f]),unique_fresh=len(fresh[f]))
        return dict(earliest=earliest,latest=latest,bounded=bound,totals=totals,stats=stats,recent=recent,option_turns=option_turns,merv=merv,exit_recovery=exit_recovery,wire_epochs=epochs[:36])
    def latency_probe():
        """Trailing 2h, capped rows and existing SQL progress deadline. No provider or sender."""
        import math,time,sys,json,re
        from datetime import datetime,timedelta
        from collections import Counter,defaultdict
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        eq=("ACCIONES","CEDEARS","ETFS")
        def clock(v):
            try:
                t=datetime.fromisoformat(v)
                return t if t.tzinfo else None
            except (TypeError,ValueError,OverflowError):return None
        floor=max(now-timedelta(hours=2),clock(start),clock(marker["recorded_at"]))
        times=defaultdict(list)
        def put(name,v):
            if type(v) in (int,float) and -86400000<=v<=86400000:times[name].append(v)
        def quant(values):
            x=sorted(values)
            return [len(x),*[round(x[math.ceil(len(x)*q)-1],2) for q in (.5,.95,1)]]
        def code(v):
            return v if type(v)==str and re.fullmatch("[A-Z0-9_]{1,72}",v) else "OTHER"
        def key(r):
            k=r.get("identity")
            if type(k)==list and len(k)==5 and all(type(part)==str and 0<len(part)<=64 for part in k):
                return tuple(k)
        def elapsed(a,b):
            if a and b and a<=b:return round((b-a).total_seconds()*1000,2)
        meta={}
        def rows(lane,sql,limit):
            m=meta[lane]=dict(n=0,missing=0,cut=False)
            for ix,(a,b,d) in enumerate(db.execute(sql,(limit+1,))):
                begin,end=clock(a),clock(b)
                if begin and begin<floor:break
                if ix>=limit or time.monotonic()>deadline-.25:
                    m["cut"]=True
                    break
                if not begin or not end or end<begin:
                    m["missing"]+=1
                    continue
                if end>now:continue
                try:obj=json.loads(d[d.index("{"):])
                except (ValueError,AttributeError,TypeError):obj=None
                if not isinstance(obj,dict):
                    m["missing"]+=1
                    continue
                m["n"]+=1
                m.setdefault("latest",end.isoformat())
                m["first"]=begin.isoformat()
                yield begin,end,obj
        latest=[]
        work=Counter()
        binding=Counter()
        stages=Counter()
        families=defaultdict(Counter)
        fresh=defaultdict(set)
        pairs=defaultdict(list)
        seen=defaultdict(set)
        outcomes=Counter()
        prev=None
        for begin,end,obj in rows("scanner","""SELECT started_at,finished_at,
                 CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
                 FROM universe_cycle_metrics ORDER BY id DESC LIMIT ?""",600):
            scan=obj.get("paper_family_scan") or {}
            if (scan.get("source_sha"),scan.get("source_tree"))!=tuple(sys.argv[1:3]):
                work["other_release_or_unknown"]+=1
                continue
            work["cycles"]+=1
            put("scanner_cycle_ms",elapsed(begin,end))
            put("scanner_start_gap_ms",elapsed(begin,prev))
            prev=begin
            t=obj.get("iol_scan_timings_ms") or {}
            for name in ("dispatch_setup","readiness","ws_priority_read"):
                put(name+"_ms",t.get(name))
            for name in ("contract_lookup_ms","rest_confirmation_ms","receipt_and_persistence_ms",
                         "broker_ms","ws_received_to_confirmation_ms","dispatched_key_ms","entry_work_ms","position_work_ms"):
                data=(t.get("stages") or {}).get(name) or {}
                put("cycle_p95_"+name,data.get("p95"))
                if type(data.get("n"))==int:stages[name]+=data["n"]
            plan=obj.get("active_plan") or {}
            batch=plan.get("iol_adaptive_batch") or {}
            budget=plan.get("iol_rest_budget") or {}
            wire=obj.get("iol_wire_usage") or {}
            limits=obj.get("iol_wire_budget") or {}
            cover=obj.get("iol_trade_coverage") or {}
            for fields,names in ((batch,"requested_reads funded_per_batch window_slots rolling_slots dispatch_limit service_ms_per_key local_tail_ms protected_positions"),
                (budget,"calls_per_minute planned_exit_calls planned_collector_calls scanner_calls_per_instrument"),
                (wire,"attempts_last_minute latency_ms_p50 latency_ms_p95"),
                (limits,"available_scanner reserved_exit capacity_per_minute min_interval_seconds"),
                (cover,"live_last_full_seconds rotating_last_full_seconds live_subscribed rotating_subscribed protected_desired protected_subscribed ws_max_resubscribe_ms")):
                for name in names.split():put(name,fields.get(name))
            for route in ("scanner/asset","scanner/quote","scanner/depth","exit_reader/depth"):
                timing=(wire.get("latency_by_route_ms") or {}).get(route) or {}
                for q in ("p50","p95"):put("rolling_"+route+"_"+q+"_ms",timing.get(q))
            if limits.get("cooldown_seconds",0):work["cooldown_cycles"]+=1
            if any(str(k).endswith("/429") and v for k,v in (wire.get("http_results") or {}).items()):
                work["cycles_reporting_429_previous_60s"]+=1
            if type(cover.get("protected_desired"))==int and type(cover.get("protected_subscribed"))==int:
                work["protected_measured"]+=1
                work["protected_shortfall"]+=int(cover["protected_subscribed"]<cover["protected_desired"])
            if scan.get("hold_reason")=="IOL_SERVICE_WINDOW_DEFERRED":work["service_hold_cycles"]+=1
            keys=("funded_per_batch","rolling_slots","window_slots","requested_reads")
            if all(type(batch.get(k))==int for k in (*keys,"dispatch_limit")):
                n=batch["dispatch_limit"]
                if n==min(batch[k] for k in keys):
                    binding["+".join(k for k in keys if batch[k]==n)]+=1
                else:binding["other"]+=1
            else:binding["missing"]+=1
            for row in scan.get("outcomes") or []:
                identity=key(row)
                fam=code(identity[1]) if identity else "UNKNOWN"
                if fam not in eq:continue
                f=families[fam]
                f["selected"]+=1
                if row.get("read_started") is not True:
                    f["before_read"]+=1
                    continue
                f["started"]+=1
                seen[fam].add(identity)
                why=code(row.get("reason"))
                a,b,q,tr,bk=(clock(row.get(k)) for k in ("started_at","at","quote_at","trade_at","book_at"))
                duration=elapsed(a,b)
                if duration is None:f["missing_lookup_clock"]+=1
                label="position" if row.get("priority")=="OPENED_CRITICAL" else "entry"
                put("equity_key_ms",duration)
                put(label+"_equity_key_ms",duration)
                put("equity_to_receipt_ms",elapsed(a,q))
                put("equity_after_receipt_ms",elapsed(q,b))
                ok=row.get("fresh_pair") is True
                if ok:
                    f["fresh_pair"]+=1
                    fresh[fam].add(identity)
                    put("equity_trade_age_at_receipt_ms",elapsed(tr,q))
                    put("equity_book_age_at_receipt_ms",elapsed(bk,q))
                    if tr and bk and q and max(tr,bk)<=q<=end:pairs[(identity,tr)].append((q,bk))
                else:outcomes[why]+=1
                if len(latest)<24:
                    ticker=identity[0] if re.fullmatch("[A-Z0-9.-]{1,12}",identity[0]) else "OTHER"
                    latest.append([begin.isoformat(),ticker,fam,code(identity[4].replace("-","_")),
                                   label,duration,elapsed(a,q),elapsed(q,b),ok,why])
        for fam in families:
            families[fam].update(unique_started=len(seen[fam]),unique_fresh=len(fresh[fam]))
        scalp=defaultdict(Counter)
        pending=Counter()
        reasons=Counter()
        variants=defaultdict(set)
        last={}
        for begin,end,obj in rows("scalping","""SELECT attempted_at,completed_at,
                CASE WHEN length(CAST(detail AS BLOB))<=65536 THEN detail END
                FROM intraday_scalping_iol_cycles ORDER BY attempted_at DESC LIMIT ?""",1600):
            kind=obj.get("cycle_trigger")
            if kind not in ("FULL_SELECTION","REST_CONFIRMATION"):kind="OTHER"
            f=scalp[kind]
            f["cycles"]+=1
            if obj.get("incomplete") is not False:
                f["incomplete_or_unknown"]+=1
                continue
            put(kind+"_cycle_ms",elapsed(begin,end))
            put(kind+"_start_gap_ms",elapsed(begin,last.get(kind)))
            last[kind]=begin
            for k in ("dispatched_count","deferred_count","fresh_count","native_window_count","evaluated_count"):
                if type(obj.get(k))==int:f[k]+=obj[k]
            at=clock(obj.get("evaluated_at"))
            for r in obj.get("variant_results") or []:
                k=key(r)
                if not k or k[1] not in eq:continue
                why=code(r.get("result"))
                reasons[why]+=1
                p=r.get("confirmation_pending") or {}
                if why=="IOL_SCALPING_REST_CONFIRMATION_PENDING":
                    pending[code(p.get("reason"))]+=1
                    put("pending_ws_minus_rest_s",p.get("ws_minus_rest_seconds"))
                    put("pending_book_age_s",p.get("book_age_seconds"))
                if why.endswith("_DEFERRED"):continue
                tr=clock(r.get("local_trade_at"))
                if not at or not tr or not 0<=(at-tr).total_seconds()<=120:continue
                f["trade_120s"]+=1
                variants["trade_120s"].add(k)
                age=r.get("rest_book_age_s")
                put("reported_book_age_s",age)
                if type(age) in (int,float) and 0<=age<=120:f["trade_and_book_clocks_120s"]+=1
                # Exact variant and trade clock. Correlation only, never proof of execution.
                aligned=any(q<=at and 0<=(at-bk).total_seconds()<=120 for q,bk in pairs.get((k,tr),()))
                if aligned:
                    f["same_scanner_pair_trade_clock_120s"]+=1
                    variants["same_scanner_pair_trade_clock_120s"].add(k)
                if why=="EVALUATED":
                    variants["evaluated"].add(k)
                    if aligned:f["evaluated_same_scanner_pair_clock"]+=1
                    if r.get("source")=="IOL_GATEWAY_TRADE_SERIES":f["native_evaluated"]+=1
        return dict(since=floor.isoformat(),through=now.isoformat(),coverage=meta,scanner=work,
                    limiting_slots=binding,equity=families,no_pair=outcomes.most_common(12),
                    stage_samples=stages,columns=["n","p50","p95","max"],
                    distributions={k:quant(v) for k,v in times.items()},
                    latest_columns="cycle symbol family settlement lane key_ms until_quote_ms after_quote_ms pair reason",
                    latest_equity_reads=latest,scalping=scalp,scalping_result=reasons.most_common(18),
                    scalping_pending=pending.most_common(12),scalping_unique={k:len(v) for k,v in variants.items()})

    def scalp_reason():
        return [[safe(k),safe(a),safe(v),n] for k,a,v,n in db.execute("""SELECT asset_class,action,reason,count(*) FROM scalping_candidates
             WHERE julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?) GROUP BY 1,2,3 ORDER BY 4 DESC LIMIT 100""",(start,now.isoformat()))]
    if int(sys.argv[3])==34:
        for key,fn in (("latency",latency_probe),("portfolio",portfolio),("pending_funds",pending_funds),("records",family_records),("scanner",lambda:census("scanner")),("scalping",lambda:census("scalping")),("strategy",strategy),("independent",independent)):
            db.rollback()
            deadline=time.monotonic()+5
            observe(key,fn)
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
                item["at"]=datetime.fromtimestamp(int(event["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
                item["match"]=d.get("source_sha")==SOURCE and d.get("image_id")==IMAGE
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
    for top in (34,):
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
             if isinstance(v,dict) and v.get("state")=="NO_VERIFICADO" and ("error" in v or part["page"]==34)]
    if receipt.get("schedule",{}).get("systemctl")!=0:missing.append("scheduler")
    required={34:("dashboard_read","learning_ledger","portfolio","notifications","cycles","telemetry","exit_check","t10","daily")}
    pages={z["page"]:z["report"] for z in receipt["chunks"]}
    for page,keys in required.items():
        missing.extend(str(page)+"/"+k for k in keys if k not in pages.get(page,{}))
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
