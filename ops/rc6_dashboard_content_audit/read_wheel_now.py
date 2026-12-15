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
assert "2026-12-14T23"<=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-15T10"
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
    deadline=time.monotonic()+2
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
    report["health"]=[[safe(c),safe(s),stamp(a),stamp(b)] for c,s,a,b in db.execute(
        "select component,state,checked_at,last_success_at from api_health where component like 'IOL%' or component in ('PAPER_SPOT_PIT_READINESS','PAPER_FOCUS_COVERAGE','PAPER_SIGNAL_ROTATION','PAPER_SIGNAL_SAMPLING') limit 50")]
    report["db"]=[path.stat().st_size,Path(str(path)+"-wal").stat().st_size if Path(str(path)+"-wal").is_file() else 0]
    report["candles"]=list(db.execute("""select state,heartbeat_at,cursor,(select count(*) from candle_dirty),
        (select count(*) from market_snapshots where id>cursor) from candle_worker_state where id=1""").fetchone())
    assert report["candles"][0] in ("RUNNING","ERROR","STOPPED","BACKLOG")
    def delta(a,b):
        if a and b:return round((datetime.fromisoformat(a)-datetime.fromisoformat(b)).total_seconds()*1000,3)
    def rebind():
        original,raw=trusted(admission.RUNTIME_V2_RECEIPT)
        current,_=trusted(admission.RUNTIME_V2_RECEIPT.with_name(admission.REVALIDATION_NAME))
        auth,reason,intent=admission.evaluate_rearm(now=local)
        t10,digest,issued=admission._iol_t10_state(admission.RUNTIME_V2_RECEIPT,trusted,now=local,candidate=sys.argv[1])
        return dict(as_of=local.isoformat(),t10=safe(t10),t10_at=stamp(original["issued_at_ar"]),
            prior_status=safe(original.get("status")),operator_present=bool(auth and intent),
            original_input=bool(hashlib.sha256(raw).hexdigest()==digest==current.get("daily_gate_sha256")),
            installed=all(current.get(k)==marker[k] for k in ("image_id",)) and
                current.get("candidate_sha")==sys.argv[1] and current.get("candidate_tree_sha")==sys.argv[2],
            valid=bool(auth and admission._valid_iol_revalidation(current,t10,digest,now=local,intent=intent)),
            public_api=bool(check.allowed),at=stamp(current["issued_at_ar"]),status=safe(current.get("status")),
            reason=safe(current.get("reason")))
    observe("rebind",rebind)
    def exit_history():
        since=stamp(marker["recorded_at"])
        out=[]
        reasons=Counter()
        events=Counter()
        last=db.execute("select max(id) from paper_decisions").fetchone()[0]
        for i,t,r,raw in db.execute("""select id,decided_at,reason,case when reason LIKE 'EXIT_%' and length(features_json)<=262144 then features_json end
           from paper_decisions where id>? and decided_at>=? and source='PRODUCTION_PAPER' order by id desc""",(last-2048,since)):
            if time.monotonic()>deadline-.4: break
            reasons[safe(r)]+=1
            if "EXIT_" not in str(r) or len(out)>=350: continue
            a=json.loads(raw or "{}")
            b=a.get("exit_admission") or a.get("signal_exit_admission") or {}
            detail=b.get("reader_detail") or ""
            out.append([i,stamp(t),safe(r),safe(b.get("reader_state")),stamp(b.get("reader_heartbeat_at")),
              dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]+)",detail)),
              safe(b.get("reason"))])
        last_ev=db.execute("SELECT max(id) from paper_events").fetchone()[0]
        for t,ev,raw in db.execute("select event_at,event_type,substr(detail,1,500) from paper_events where id>? and event_at>=? order by id desc",(last_ev-1000,since)):
            if "EXIT_" in ev or "GATEWAY" in ev:
                codes=".".join(re.findall(r"\b(?:stage|iol_reason|sqlite)=([A-Z0-9_]+)",raw or ""))
                events[(safe(ev),safe(codes) if codes else None)]+=1
        return dict(since=since,through=last,out=out,reasons=reasons.most_common(40),events=[[*k,v] for k,v in events.items()])

    def exit_intents():
        items=[]
        for r in db.execute("""SELECT p.symbol,p.status,p.opened_at,p.closed_at,p.close_reason,
            x.state,x.cause,x.due_at,x.blocked_reason,x.supervised_at,x.attempts
            FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id)
            WHERE p.rowid>(SELECT max(rowid)-128 FROM paper_positions) AND p.source='PRODUCTION_PAPER'
            AND (p.opened_at>=? OR p.status='OPEN') ORDER BY p.rowid desc LIMIT 64""",(start,)):
            items.append([safe(r[0]),safe(r[1]),stamp(r[2]),stamp(r[3]),safe(r[4]),safe(r[5]),safe(r[6]),stamp(r[7]),
                safe(r[8]) if r[8] else None,stamp(r[9]),r[10]])
        return items
    if int(sys.argv[3])==0:observe("exit_intents",exit_intents)
    def exit_latencies():
        from datetime import timedelta
        result=[]
        for pid,sym,op,due,closed in db.execute("""SELECT p.paper_id,p.symbol,p.opened_at,x.due_at,p.closed_at
            FROM paper_positions p JOIN paper_exit_intents x USING(paper_id)
            WHERE p.rowid>(SELECT max(rowid)-128 FROM paper_positions) AND p.source='PRODUCTION_PAPER'
            AND p.opened_at>=? AND x.due_at IS NOT NULL ORDER BY p.rowid DESC LIMIT 8""",(start,)):
            dt=datetime.fromisoformat(due)
            last=datetime.fromisoformat(closed) if closed else now
            summary=Counter()
            chain=[]
            for at,ev,raw in db.execute("""SELECT event_at,event_type,substr(detail,1,600) FROM paper_events
                WHERE id>(select max(id)-3072 from paper_events) AND paper_id=? AND event_at between ? and ? ORDER BY id desc limit 160""",
                (pid,(dt-timedelta(seconds=12)).isoformat(),last.isoformat())):
                why=safe(ev)
                if ev=="EXIT_BOOK_ERROR":
                    match=re.search(r"\biol_reason=([A-Z0-9_]+)",raw or "")
                    if match:why=safe(match[1])
                delta=round((datetime.fromisoformat(at)-dt).total_seconds(),3)
                chain.append([delta,why])
                if delta>=0:summary[why]+=1
            snapshots=[]
            for ts,book,yes in db.execute("""SELECT observed_at,book_at,case when json_valid(iol_native_rest_book) then json_extract(iol_native_rest_book,'$.consumer')='exit_reader' else 0 end FROM market_snapshots
                 where id>(select max(id)-4096 from market_snapshots) and source='PRODUCTION_PAPER' and symbol=? and observed_at between ? and ? order by id desc limit 96""",
                 (sym,(dt-timedelta(seconds=12)).isoformat(),last.isoformat())):
                snapshots.append([round((datetime.fromisoformat(ts)-dt).total_seconds(),3),round((datetime.fromisoformat(ts)-datetime.fromisoformat(book)).total_seconds(),3) if book else None,bool(yes)])
            result.append(dict(symbol=safe(sym),opened=stamp(op),due=stamp(due),closed=stamp(closed),
                lag=round((last-dt).total_seconds(),3),events=dict(summary),chain=chain[::-1],books=snapshots[::-1]))
        return result
    if int(sys.argv[3])==2:observe("exit_latencies",exit_latencies)
    def retrospective_checkpoint():
        from cg_paper_workspace import artifact_root
        from rc6_scalping_retrospective import DB_NAME
        db2=artifact_root(path)/"reports"/DB_NAME
        assert db2.is_file() and not db2.is_symlink()
        with sqlite3.connect(db2.as_uri()+"?mode=ro",uri=True,timeout=.20) as r:
            r.execute("PRAGMA query_only=ON")
            r.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
            return [dict(id=i,at=stamp(a),stage=safe(s),cycles=[c,e],candidates=[u,v],prepared=bool(p),published=stamp(t),same=bool(eq),working=safe(w))
                for i,a,s,c,e,u,v,p,t,eq,w in r.execute("""SELECT r.id,r.cutoff,r.stage,r.cycle_scanned,r.cycle_expected,
                    r.candidate_scanned,r.candidate_expected,p.prepared_sha256 is not null,p.published_at,
                    p.prepared_sha256=p.published_sha256,p.working_state FROM scalping_audit_runs r LEFT JOIN scalping_audit_publications p on p.run_id=r.id order by r.id desc limit 4""")]
    def retrospective_file():
        from cg_paper_workspace import artifact_root,checked_path
        from rc6_scalping_retrospective import DB_NAME,FILENAME
        parent=artifact_root(path)/"reports"
        target=checked_path(parent/FILENAME)
        db2=checked_path(parent/DB_NAME)
        assert target.is_file() and not (parent/FILENAME).is_symlink() and not (parent/DB_NAME).is_symlink()
        with sqlite3.connect(db2.as_uri()+"?mode=ro",uri=True,timeout=.20) as r:
            r.execute("PRAGMA query_only=ON")
            r.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
            record=r.execute("""SELECT run_id,prepared_sha256,published_sha256,prepared_at,published_at
                 FROM scalping_audit_publications where published_at IS NOT NULL ORDER BY run_id DESC LIMIT 1""").fetchone()
        with target.open("rb") as f:
            raw=f.read(16*1024*1024+1)
        assert 0<len(raw)<=16*1024*1024
        digest=hashlib.sha256(raw).hexdigest()
        if not record:return dict(file=digest,verified=False)
        i,prepared,published,t,u=record
        return dict(id=i,file=digest,verified=digest==prepared==published,prepared=stamp(t),published=stamp(u))
    if int(sys.argv[3])==7:
        observe("checkpoint",retrospective_checkpoint)
        observe("physical_learning",retrospective_file)
    def ack_ledger():
        def dt(x):return datetime.fromisoformat(x)
        from datetime import timedelta
        items=[]
        for s,op,due,closed,hand,state,ack,received,provider,millis in db.execute("""
            SELECT p.symbol,p.opened_at,x.due_at,p.closed_at,h.state,x.state,a.decision_known_at,
                   json_extract(h.witness_json,'$.payload.book2.received_at_utc'),
                   json_extract(h.witness_json,'$.payload.book2.depth.last_updated'),
                   json_extract(d.features_json,'$.fixed_income_market_sale.minimum_post_ack_ms')
            FROM paper_positions p JOIN paper_exit_intents x USING(paper_id)
            LEFT JOIN paper_fi_sale_witness_handoff h ON h.paper_id=p.paper_id
            LEFT JOIN paper_causal_decision_receipts a ON a.decision_key=h.decision_key
            LEFT JOIN paper_decisions d ON d.decision_key=h.decision_key
            WHERE p.rowid>(SELECT max(rowid)-128 FROM paper_positions) AND p.source='PRODUCTION_PAPER'
              AND p.opened_at>=? AND x.due_at IS NOT NULL AND p.asset_class in ('BONOS','OBLIGACIONES','LETRAS')
            ORDER BY p.rowid DESC LIMIT 16""",(start,)):
            record=dict(symbol=safe(s),open=stamp(op),due=stamp(due),closed=stamp(closed),handoff=safe(hand),
                intent=safe(state),ack=stamp(ack),received=stamp(received),origin=stamp(provider),min_ms=millis)
            items.append(record)
            if not (ack and closed and received and provider and type(millis)==int and 0<=millis<=1000):continue
            origin=dt(due)
            cut=dt(ack)+timedelta(milliseconds=millis)
            end=dt(closed)
            def dtime(u,v):return round((u-v).total_seconds(),6)
            record.update(ack_after_due=dtime(dt(ack),origin),book_after_ack=dtime(dt(provider),cut),
                receipt_after_due=dtime(dt(received),origin),closed_after_receipt=dtime(end,dt(received)),
                elapsed=dtime(end,origin),clock_valid=origin<=dt(ack)<=cut<dt(provider)<=dt(received)<=end)
            n=Counter()
            for t,raw in db.execute("""select event_at,substr(detail,1,300) from paper_events where
                id>(select max(id)-8192 from paper_events) and event_type='PAPER_EXIT_STATE'
                and event_at between ? and ? and paper_id=(select paper_id from paper_positions
                   where rowid>(select max(rowid)-128 from paper_positions) and opened_at=? and source='PRODUCTION_PAPER' and symbol=? limit 1)
                order by id desc limit 128""",(due,closed,op,s)):
                tags=raw.split('; ',2)
                if len(tags)==3:
                    code=safe(tags[-1]) if re.fullmatch(r"[A-Z][A-Z0-9_]{2,97}",tags[-1]) else safe(tags[0])
                    n[code]+=1
            record["states"]=dict(n)
        return items
    if int(sys.argv[3])==6:observe("ack_ledger",ack_ledger)
    def option_clock():
        upper=db.execute("select max(id) from paper_decisions").fetchone()[0]
        hits=[]
        for i,s,t,reason,raw in db.execute("""SELECT id,symbol,decided_at,reason,features_json
            FROM paper_decisions WHERE id between ? and ? and source='PRODUCTION_PAPER' and decided_at>=?
            and (reason like 'OPTION_UNDERLYING_%' or symbol='GFGC5400DI') order by id desc limit 64""",(max(1,upper-4095),upper,start)):
            f=json.loads(raw)
            receipt=f.get("underlying_receipt") or {}
            ident=receipt.get("identity") or []
            lin=f.get("performance_lineage")or{}
            a,b=lin.get("signal_started_at"),lin.get("signal_at")
            z=dict(id=i,sym=safe(s),quote=stamp(t),state=safe(receipt.get("status")),reason=safe(f.get("reason_code")),underlying=safe(receipt.get("symbol")),
                 identity=list(map(safe,ident)),required=safe(receipt.get("required_settlement")),observation_only=receipt.get("observation_only")==True,
                 first=stamp(a),last=stamp(b))
            hits.append(z)
            if len(ident)!=5 or not a or not b or ident[1] not in ("ACCIONES","CEDEARS"):continue
            rows=db.execute("""select observed_at,book_at,trade_at from market_snapshots indexed by idx_snapshot_identity
                where symbol=? and asset_class=? and market=? and currency=? and settlement=? and source='PRODUCTION_PAPER'
                and observed_at<=? order by id desc limit 2""",(*ident,b)).fetchall()
            if not rows:continue
            z["observed_by_end"]=stamp(rows[0][0])
            if datetime.fromisoformat(rows[0][0])<=datetime.fromisoformat(a):
                z["min_age"]=[round((datetime.fromisoformat(a)-datetime.fromisoformat(v)).total_seconds(),3) if v else None for v in rows[0]]
        return dict(upper=upper,lower=max(1,upper-4095),items=hits)
    def catalog_timestamps():
        c=db.execute("select state,checked_at from candidate_refresh_state where id=1").fetchone()
        rows=[[safe(f),n,stamp(ts),stamp(rej),n_today,n_rej]
              for f,n,ts,rej,n_today,n_rej in db.execute("""SELECT instrument_type, count(*), max(settlement_received_at),max(rejected_at),
                  sum(case when settlement_received_at>=? and settlement_received_at<=? then 1 else 0 end),
                  sum(case when rejected_at>=? and rejected_at<=? then 1 else 0 end)
                  FROM iol_catalog_receipts GROUP BY instrument_type LIMIT 32""",(start,now.isoformat(),start,now.isoformat()))]
        return dict(refresh=[safe(c[0]),stamp(c[1])] if c else None,receipt_rows=rows)
    if int(sys.argv[3])==7:
        observe("catalog_timestamps",catalog_timestamps)
        observe("option_clock",option_clock)
    def scalp_window():
        events=[]
        reasons=Counter()
        families=Counter()
        errors=[]
        low=datetime.fromisoformat(marker["recorded_at"])
        for rowid,at,done,n,raw in db.execute("""select rowid,attempted_at,completed_at,evaluated_count,
            case when length(detail)<=32768 then detail end from intraday_scalping_iol_cycles
            order by rowid desc limit 320"""):
            if datetime.fromisoformat(at)<low:continue
            if time.monotonic()>deadline-.2:
                errors.append("TIME")
                break
            if not raw:
                errors.append(rowid)
                continue
            v=json.loads(raw)
            def tag(k):
                x=v.get(k)
                return hashlib.sha256(str(x).encode()).hexdigest()[:16] if x else None
            variants=v.get("variant_results") or []
            for case in variants:
                key=case.get("identity")
                if isinstance(key,list) and len(key)==5:
                    reasons[(safe(key[1]),safe(case.get("result")),safe(case.get("admission_result")))]+=1
            for key in v.get("evaluated") or []:
                if isinstance(key,list) and len(key)==5:families[safe(key[1])]+=1
            events.append([rowid,stamp(at),stamp(done),n,safe(v.get("limit_source")),
                safe(v.get("capacity_reason")),v.get("batch_limit"),v.get("measured_safe_limit"),
                v.get("shadow_prioritized_count"),v.get("fresh_count"),v.get("dispatched_count"),
                v.get("deferred_count"),v.get("incomplete"),tag("capacity_evidence_digest"),
                tag("live_capacity_evidence_digest"),safe(v.get("reason"))])
        return dict(since=low.isoformat(),events=events[::-1],errors=errors,
                    evaluated_by_family=dict(families),variants=[[*k,n] for k,n in reasons.items()])
    if int(sys.argv[3])==7:observe("scalp_window",scalp_window)
    def scalp_evidence():
        import os
        keys={(stamp(at),sym,fam,mkt,cur,term):[] for at,sym,fam,mkt,cur,term in db.execute(
             """SELECT evaluated_at,symbol,asset_class,market,currency,settlement FROM scalping_candidates
             INDEXED BY idx_shadow_candidate_evaluated_jd WHERE julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?)
             AND action='BUY_CANDIDATE' ORDER BY julianday(evaluated_at) LIMIT 64""",(start,now.isoformat()))}
        times={k[0]for k in keys}
        clocks=[]
        incomplete=False
        for idx,at,raw in db.execute("""SELECT rowid,attempted_at,case when length(detail)<=32768 then detail end
             FROM intraday_scalping_iol_cycles WHERE evaluated_count>0 ORDER BY rowid DESC LIMIT 1024"""):
            if time.monotonic()>deadline-.25:
                incomplete=True
                break
            clocks.append(stamp(at))
            if not raw:continue
            v=json.loads(raw)
            t=stamp(v.get("evaluated_at"))
            if t not in times:continue
            for row in v.get("variant_results") or []:
                k=(t,*(row.get("identity") or []))
                if k in keys:
                    keys[k].append([idx,safe(row.get("result")),safe(row.get("admission_result"))])
        return dict(limit=int(os.getenv("PAPER_SCALPING_MAX_OPEN_POSITIONS","1")),partial=incomplete,
             earliest=min(clocks) if clocks else None, cases=[[k[0],safe(k[1]),v]for k,v in keys.items()])
    if int(sys.argv[3])==7:observe("scalp_evidence",scalp_evidence)
    def exit_rpcs():
        since=stamp(marker["recorded_at"])
        last=db.execute("SELECT max(id) from paper_events").fetchone()[0] or 0
        groups=defaultdict(list)
        examples=[]
        events=Counter()
        loaded=0
        oldest=None
        complete=True
        for t,ev,raw in db.execute("""select event_at,event_type,substr(detail,1,3000) from paper_events where id>? and event_at>=? and event_type in ('EXIT_BOOK_ERROR','IOL_EXIT_BOOK_PERSISTED') order by id desc""",(last-4096,since)):
            if time.monotonic()>deadline-.4:
                complete=False
                break
            oldest=t
            loaded+=1
            if ev=="EXIT_BOOK_ERROR":
                code=".".join(re.findall(r"\b(?:stage|iol_reason|sqlite)=([A-Z0-9_]+)",raw or ""))
                ms=re.search(r"elapsed_ms=([\d.]+)",raw or "")
                val=float(ms[1]) if ms else None
                events[safe(code)]+=1
                if val is not None:groups["error"].append(val)
                if len(examples)<12:examples.append([stamp(t),safe(code),val])
                continue
            r=json.loads(raw)
            for name in ("connect","serialize","insert"):
                if name in (r.get("store_us") or {}):groups[name].append(r["store_us"][name]/1000)
            for name in ("asset","depth"):
                for y in r["reads"]:
                    if y["endpoint"]==name:groups[name].append(float(y["rpc_elapsed_ms"]))
            groups["rpc_sum"].append(sum(float(y["rpc_elapsed_ms"]) for y in r["reads"]))
            for key,u,v in (("to_event",t,r["received_at"]),("book_age",r["received_at"],r["book_at"])):
                if u and v:
                    groups[key].append(round(1e3*(datetime.fromisoformat(u)-datetime.fromisoformat(v)).total_seconds(),2))
        def measure(a):
            import math
            a=sorted(a)
            return dict(n=len(a),p50=a[math.ceil(len(a)*.5)-1],p95=a[math.ceil(len(a)*.95)-1],max=a[-1],over5=sum(x>5000 for x in a))
        return dict(loaded=loaded,oldest=stamp(oldest),last=last,complete=complete,errors=list(events.items()),examples=examples,ms={k:measure(v) for k,v in groups.items()})
    if int(sys.argv[3])==2:
        def attach_times():
            marks=[]
            for name in ("IOL_GATEWAY_ATTACHED","IOL_GATEWAY_REATTACH_REQUIRED",
                         "IOL_GATEWAY_METRICS_UNVERIFIED","IOL_GATEWAY_UNAVAILABLE"):
                for i,t,role in db.execute("""SELECT id,event_at,case detail when 'consumer=scanner;no_sdk_login' then 'SCANNER'
                    when 'consumer=exit_reader;no_sdk_login' then 'EXIT' else 'OTHER' end FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                    WHERE event_type=? AND julianday(event_at)>=julianday(?) ORDER BY julianday(event_at) DESC,id DESC LIMIT 48""",
                    (name,start)):
                    marks.append([i,stamp(t),name,role])
            return sorted(marks)
        observe("local_attaches",attach_times)
        def resume_interval():
            kinds=Counter()
            for ev,ts in db.execute("""SELECT event_type,event_at FROM paper_events where id BETWEEN 733700 AND 734200
                    and event_at BETWEEN ? AND ? order by id limit 240""",
                    ("2026-12-14T19:37:07+00:00","2026-12-14T19:38:36+00:00")):
                kinds[(safe(ev),stamp(ts)[11:19])]+=1
            return [[k,s,n] for (k,s),n in kinds.items()]
        observe("recovery_events",resume_interval)
        def recovery_causes():
            results=[]
            for i,ts,raw in db.execute("""SELECT id,event_at,case when length(detail)<=1000 then detail end
                    FROM paper_events WHERE id BETWEEN 733700 AND 734200 AND event_type='SCANNER_FAILURE'
                      AND event_at BETWEEN ? AND ? ORDER BY id LIMIT 12""",
                    ("2026-12-14T19:37:07+00:00","2026-12-14T19:38:36+00:00")):
                item=json.loads(raw or "{}")
                assert item["schema"]=="rc6.scanner.failure.v1"
                error=item["exception"]
                name=error.get("class","")
                results.append(dict(id=i,at=stamp(ts),started=stamp(item.get("cycle_started")),
                    stage=safe(item.get("phase")),reason=safe(item.get("reason")),cause=safe(item.get("cause_code")),
                    identity=list(map(safe,item.get("identity",[]))),symbol=safe(item.get("symbol")),
                    kind=name if re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,47}",name) else None,
                    sqlite=safe(error.get("sqlite_code")),sha=item.get("source_sha") if
                    re.fullmatch("[a-f0-9]{40}",item.get("source_sha","")) else None))
            return results
        observe("recovery_causes",recovery_causes)
        def symbol_continuity():
            return [[stamp(ts),safe(state),count,round(latency,3),bool(present)]
                for ts,state,count,latency,present in db.execute("""WITH detail AS
                  (select cycle_started_at,state,count(*) as cnt,max(latency_ms) as latency
                   from symbol_cycle_metrics where id>(select max(id)-10010 from symbol_cycle_metrics)
                     and cycle_started_at between ? and ? group by cycle_started_at,state)
                  select cycle_started_at,state,cnt,latency,exists(
                     select 1 from universe_cycle_metrics where id BETWEEN 20015 AND 20024
                     and started_at=cycle_started_at) from detail order by cycle_started_at limit 32""",
                     ("2026-12-14T19:36:48+00:00","2026-12-14T19:39:07+00:00"))]
        observe("recovery_symbols",symbol_continuity)
        observe("exit_history",exit_history)
        observe("exit_rpcs",exit_rpcs)
    def discovery():
        from rc6_iol_market_gateway import SCANNER_ASSET_TTL_SECONDS
        from rc6_iol_trade_stream import MAX_TRADES,MAX_CONNECTIONS,HEARTBEAT_SECONDS
        from rc6_iol_intraday import FRESH_SECONDS
        idx={}
        def token(k):
            if not isinstance(k,(tuple,list)) or len(k)!=5:return -1
            key=tuple(map(safe,k))
            return idx.setdefault(key,len(idx))
        ans=[]
        errs=[]
        for i,a,b,old,new,raw in db.execute("""select id,started_at,finished_at,cursor_before,cursor_after,
            case when length(detail)<=2097152 then detail end from universe_cycle_metrics
            where id>? and started_at>=? order by id DESC limit 64""",(19879,start)):
            if time.monotonic()>deadline-.32:break
            if not raw or "{" not in raw:
                errs.append(i)
                continue
            d=json.loads(raw[raw.index("{"):])
            scan=d["paper_family_scan"]
            if not (scan.get("source_sha")==sys.argv[1] and scan.get("source_tree")==sys.argv[2]):
                break   # boundary of the current deployment
            p=d["active_plan"]
            m=p.get("iol_adaptive_batch") or {}
            cov=p.get("iol_stream_coverage") or {}
            wire=d.get("iol_trade_coverage") or {}
            budget=d.get("iol_wire_budget") or {}
            cyc=d.get("iol_capacity_cycle") or {}
            g=cyc.get("generation")
            by_key={token(z["identity"]):z.get("catalog_digest") for z in p.get("read_scopes",[]) if z.get("identity")}
            def stamp_digest(v):
                return hashlib.sha256(str(v).encode()).hexdigest()[:16] if v else None
            items=[]
            for z in scan["outcomes"]:
                kt=token(z.get("identity"))
                items.append([kt,safe(z.get("priority")),z.get("read_started")==True,safe(z.get("stage")),safe(z.get("reason")),
                    safe(z.get("scanner_turn")),safe(z.get("first_veto")),safe(z.get("planned_turn")),stamp(z.get("at")),
                    stamp_digest(by_key.get(kt)),z.get("fresh_pair")==True])
            missed=[[token(y.get("identity")),safe(y.get("priority"))] for y in p.get("iol_ws_not_selected",[])]
            assert len(missed)<4000
            q=dict(id=i,start=stamp(a),end=stamp(b),cursor=[old,new],gen=stamp_digest(g),
              budget=[m.get(k) for k in "candidate_demand requested_discovery dispatch_limit rolling_slots window_slots funded_per_batch protected_positions deferred_by_capacity".split()],
              pool=[wire.get(k) for k in "continuous_subscribed rotating_subscribed rotating_eligible rotating_sweeps_completed rotating_last_full_seconds".split()],
              cold=len(p.get("cold") or []),warm=len(p.get("warm") or []),pending=len(p.get("iol_family_rechecks") or []),
              prepared=cov.get("prepared"),discovery=[token(x) for x in cov.get("discovery",[])],follow=token(cov.get("rest_followed_trade")),
              reserved=[token(x) for x in cov.get("priority",[])],outcomes=items,ranked_out=missed,
              available=budget.get("available_scanner"),exit_minimum=budget.get("reserved_exit"))
            q["lease"]={k:wire.get(k) for k in "open_connections continuous_desired live_candidates live_eligible live_rejected live_subscribed live_sweep_acknowledged live_sweeps_completed live_last_full_acknowledged live_last_full_seconds rotating_sockets retained_for_continuity protected_desired protected_subscribed accepted_quote_frames_total accepted_trade_frames_total".split()}
            q["rechecks"]=dict(Counter(safe(x.get("reason")) for x in p.get("iol_family_rechecks",[])))
            q["safety"]=[cyc.get(k) for k in ("complete","authenticated","subscribed","wire_attempts","rate_limited_attempts")]
            q["rate"]=[budget.get(k) for k in ("rate_mode","capacity_per_minute","reserved_exit","reserved_auth","collector_slots_per_minute","available_scanner","cooldown_seconds")]
            q["started"]=m.get("discovery_started")
            q["reserved_cold"]=m.get("reserved_discovery")
            q["retained"]=p.get("warm_retained")
            timing=d.get("iol_scan_timings_ms") or {}
            q["window"]=[p.get("cadence_seconds"),m.get("setup_ms"),m.get("service_ms_per_key"),
                        timing.get("dispatch_setup"),timing.get("readiness")]
            q["sample"]={k:(cyc.get("sampled_ws_events") or {}).get(k)for k in ("new_events","new_when_no_slot","confirmed","expired_without_pair","mature_expired_without_pair","pending")}
            q["warm_epoch"]=p.get("started_at")
            q["signal"]=[(p.get("iol_signal_budget") or {}).get(k) for k in ("slots","recurring","specialized","equity_hot")]
            q["dispatched"]=dict(Counter(safe(z.get("priority")) for z in scan["outcomes"] if z.get("read_started")))
            q["precluded"]=dict(Counter(safe(z.get("budget_cause")) for z in scan["outcomes"] if z.get("budget_cause")))
            eq=p.get("iol_shadow_selection") or {}
            q["excluded"]=[[token(y.get("identity")),safe(y.get("state")),safe(y.get("reason"))]
                for y in (p.get("iol_equity_exclusions") or [])[:64]]
            q["cost"]={k:eq.get(k) for k in "eligible_candidates priority_room pinned_slots pinned_equity_slots reserved_slots measured_limit excluded_by_reason".split()}
            q["warm_families"]=dict(Counter(safe(y[1]) for y in p.get("warm",[])))
            q["warm_changes"]=dict(Counter(safe(y[1]) for y in p.get("confirmed_warm",[])))
            q["equity"]=[safe(eq.get("status")),list(map(safe,eq.get("reason_codes") or [])),eq.get("promoted_slots"),eq.get("promoted_started"),eq.get("promoted_fresh")]
            q["by_family"]={k:scan.get(k) for k in ("eligible","selected","reads_started","fresh_pairs")}
            q["complete"]=scan.get("complete")
            q["hold"]=safe(scan.get("hold_reason"))
            q["timings"]=d.get("iol_scan_timings_ms",{}).get("stages",{})
            q["safe_turns"]=dict(Counter((safe(z.get('scanner_turn')) or 'NONE') for z in scan["outcomes"]))
            q["tx"]=[[token(y.get("identity")),stamp(y.get("started_at")),stamp(y.get("quote_at")),stamp(y.get("at")),safe(y.get("decision_state")),safe(y.get("decision_action"))] for y in scan["outcomes"] if y.get("read_started")]
            q["venue"]=[[token(y.get("identity")),safe((y.get("source_evidence") or {}).get("venue_reason")),bool((y.get("source_evidence") or {}).get("asset_sha256")),stamp((y.get("source_evidence") or {}).get("asset_at"))] for y in scan["outcomes"] if (y.get("source_evidence") or {}).get("venue_reason")]
            q["clocks"]=[[token(y[0]),stamp(y[1]),stamp(y[2]),stamp(y[3])] for y in cyc.get("pairs",[])]
            q["rank_at"]=stamp(p.get("iol_ranking_at"))
            q["cap_pairs"]=[token(row[0]) for row in cyc.get("pairs",[])]
            q["revisions"]=(cyc.get("rate_control") or {}).get("rate_changes_total")
            q["rates"]=dict((safe(k.upper()),v) for k,v in (d.get("iol_wire_usage") or {}).get("http_results",{}).items()
                      if type(v)==int and not k.endswith("/200"))
            ans.append(q)
        return dict(keys=list(idx),cycles=ans[::-1],issues=errs,through=db.execute("select max(id) from universe_cycle_metrics").fetchone()[0],
           ttl=SCANNER_ASSET_TTL_SECONDS,fresh=FRESH_SECONDS,connections=MAX_CONNECTIONS,per_socket=MAX_TRADES,heartbeat=HEARTBEAT_SECONDS)
    if int(sys.argv[3])==0:observe("discovery",discovery)
    def replay_spot():
        from be_paper_engine import PaperStore, PaperBroker
        from rc6_signal_contracts import register_exact_time
        from types import SimpleNamespace
        from contextlib import nullcontext
        register_exact_time(db)
        store=SimpleNamespace(connect=lambda:nullcontext(db),quote_from_snapshot=PaperStore.quote_from_snapshot)
        broker=object.__new__(PaperBroker)
        broker.signal_min_samples=int(os.getenv("PAPER_SIGNAL_MIN_SAMPLES","6"))
        broker.trade_max_age_seconds=int(os.getenv("PAPER_TRADE_MAX_AGE_SECONDS","900"))
        window=int(os.getenv("PAPER_SIGNAL_WINDOW_MINUTES","90"))
        target=Decimal(os.getenv("PAPER_SCORE_THRESHOLD","0.62"))
        data=[]
        for i,key,t,raw in db.execute("select id,decision_key,decided_at,features_json from paper_decisions where id=141536 and source='PRODUCTION_PAPER' and reason='EXIT_READER_UNAVAILABLE'"):
            fields=key.split(':',6)[1:6]
            if fields[0] !="V" or fields[1] not in ("ACCIONES","CEDEARS"):continue
            g=json.loads(raw).get("exit_admission") or {}
            at=g["evaluated_at"]
            matches=db.execute("""SELECT * FROM market_snapshots indexed by idx_snapshot_identity
                WHERE symbol=? and asset_class=? and settlement=? and currency=? and market=? and observed_at=?
                and source='PRODUCTION_PAPER' and metadata_source='IOL_REST' order by id desc limit 2""",(*fields,t)).fetchall()
            row=dict(id=i,identity=list(map(safe,fields)),asof=stamp(at),seen=stamp(t),matches=len(matches),entry_authority=False,threshold=str(target),window=window,minimum=broker.signal_min_samples)
            data.append(row)
            if len(matches)!=1:continue
            q=PaperStore.quote_from_snapshot(matches[0])
            if not (q.ask>=q.bid>0 and q.ask_size>0):
                row["block"]="BOOK_DEPTH_INVALID"
                continue
            vals=PaperStore.signal_prices(store,q,at,limit=max(20,broker.signal_min_samples),window_minutes=window)
            row.update(samples=len(vals),snapshot=matches[0]["id"])
            if len(vals)<broker.signal_min_samples:
                row["block"]="SIGNAL_WARMUP"
                continue
            v,temporal=broker._signal_prices_for_scoring(vals,q,at)
            row.update(events=len(v),time_pass=temporal["temporal_ready"])
            if not temporal["temporal_ready"]:
                row["block"]=safe(temporal["reason_code"])
                continue
            short=sum(v[-3:])/Decimal(3)
            long=sum(v[-8:])/Decimal(min(8,len(v)))
            spread=q.ask/q.bid-1
            score=max(Decimal(0),min(Decimal(1),Decimal("0.5")+(short/long-1)*40-spread*10))
            row.update(spread=str(spread),score=str(score),block="SPREAD_LIMIT" if spread>Decimal("0.02") else "BASELINE_SCORE_THRESHOLD" if score<target else "LATER_GATES_UNVERIFIED")
        return data
    def clock_and_size():
        part=int(sys.argv[3])
        lo=137700+1350*(part-12)
        hi=min(lo+1349,142947)
        why=Counter()
        outcomes=Counter()
        alerts=[]
        for i,t,key,action,reason,raw,gcode,matched,proof,age in db.execute("""
          SELECT d.id,d.decided_at,d.decision_key,d.action,d.reason,
            CASE WHEN d.reason='IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY' AND length(d.features_json)<=262144 THEN d.features_json END,
            g.reason,g.evaluated_at=d.decided_at AND g.symbol=d.symbol,
            CASE WHEN g.reason=? AND JSON_VALID(g.detail_json) THEN JSON_TYPE(g.detail_json,'$.size_diagnostics') END,
            CASE WHEN g.reason=? AND JSON_VALID(g.detail_json) THEN JSON_EXTRACT(g.detail_json,'$.performance_lineage.git_sha') END
          FROM paper_decisions d LEFT JOIN trade_gate_evaluations g
            ON g.decision_key=CASE WHEN d.action='BUY' THEN d.decision_key END
          WHERE d.id BETWEEN ? AND ? AND d.source='PRODUCTION_PAPER'
            AND (d.action='BUY' OR d.reason='IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY')
            AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
          ORDER BY d.id LIMIT 1351""",("FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY",)*2+(lo,hi,start,end)):
            if time.monotonic()>deadline-.12:raise TimeoutError
            parts=key.split(":",6)
            family=safe(parts[2])
            if gcode=="FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY":
                assert matched
                sha=age if isinstance(age,str) and re.fullmatch("[a-f0-9]{40}",age) else "NO_SHA"
                why[family,sha,proof=="object",t<"2026-12-14T16:55:31.742644+00:00"]+=1
            if reason!="IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY":continue
            feat=json.loads(raw or "{}")
            act=feat.get("observed_signal") or {}
            gate=act.get("entry_gate_trace")or {}
            state=safe(act.get("action"))
            hold=safe(feat.get("scanner_opening_block_reason"))
            authority=feat.get("entry_authority") is False
            outcomes[family,state,hold,authority]+=1
            if state=="BUY" and len(alerts)<80:
                alerts.append([i,stamp(t),list(map(safe,parts[1:6])),safe(action),hold,state,safe(act.get("reason_code")),
                               safe(gate.get("first_veto")),authority])
        return dict(lo=lo,hi=hi,lot_reasons=[[*k,v]for k,v in why.items()],
                    observations=[[*k,v]for k,v in outcomes.items()],buy=alerts)
    if int(sys.argv[3]) in (12,13,14,15):observe("sampling",clock_and_size)
    if int(sys.argv[3])==16:observe("spot_cut",replay_spot)
    def day_evidence():
        page=int(sys.argv[3])
        lo=137700+1350*(page-8)
        hi=min(lo+1349,142947)
        assert db.execute("SELECT max(id) FROM paper_decisions").fetchone()[0]==142947
        name="FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY"
        rows=Counter()
        sizes=Counter()
        details=Counter()
        exit_rows=[]
        n=0
        buckets=Counter()
        for i,t,sym,key,act,reason,raw,gcode,sizing,original,matched in db.execute("""
          SELECT d.id,d.decided_at,d.symbol,d.decision_key,d.action,substr(d.reason,1,100),
             case when d.reason like 'EXIT_%' and length(d.features_json)<=262144 then d.features_json end,
             substr(g.reason,1,100),
             case when g.reason=? and length(g.detail_json)<=262144 and json_valid(g.detail_json)
               then json_extract(g.detail_json,'$.size_diagnostics') end,
             case when g.reason=? and length(s.payload_json)<=524288 and json_valid(s.payload_json)
               then json_extract(s.payload_json,'$.inputs_used.size_diagnostics') end,
             g.evaluated_at=d.decided_at AND g.symbol=d.symbol
          FROM paper_decisions d LEFT JOIN trade_gate_evaluations g
            ON g.decision_key=CASE WHEN d.action='BUY' THEN d.decision_key END
          LEFT JOIN decision_evidence_snapshots s ON s.decision_key=CASE WHEN g.reason=? THEN d.decision_key END
          WHERE d.id BETWEEN ? AND ? AND d.source='PRODUCTION_PAPER'
            AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
          ORDER BY d.id LIMIT 1351""",(name,name,name,lo,hi,start,end)):
            if time.monotonic()>deadline-.10:raise TimeoutError
            n+=1
            parts=key.split(":",6)
            family="FI_SELL" if key.startswith("FI_SELL:") else safe(parts[2])
            engine="SCALPING" if key.startswith("SCALPING:") else "PRIMARY"
            rows[(family,engine,safe(act),safe(reason))]+=1
            if gcode and gcode.startswith("Portón patrimonial/liquidez"):
                bucket=next((b for b in ("riesgo","caja","liquidez","tope_posicion","exposicion_total")
                              if f": {b} " in gcode),"OTHER")
                buckets[(engine,family,bucket)]+=1
            if str(reason).startswith("EXIT_"):
                data=json.loads(raw or "{}")
                evidence=data.get("exit_admission") or data.get("signal_exit_admission") or {}
                clocks=dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]+)",evidence.get("reader_detail") or ""))
                exit_rows.append([i,stamp(t),safe(sym),family,safe(reason),safe(evidence.get("reader_state")),clocks])
            if name!=gcode:continue
            assert matched
            proofs=json.loads(sizing or "{}")
            confirmed=json.loads(original or "{}")
            if not proofs or proofs!=confirmed:
                sizes[(family,"NO_DIAGNOSTIC" if not proofs else "SNAPSHOT_MISMATCH","",False,False)]+=1
                continue
            assert proofs["stage"]=="REVIEWED_LOT_SIZING"
            reviewed=Decimal(proofs["reviewed_quantity_vn"])
            available=Decimal(proofs["max_quantity_vn"])
            step=Decimal(proofs["quantity_step"])
            values={k:Decimal(proofs["qty_by_"+k]) for k in ("risk","cash","liquidity","position_cap","total_cap")}
            binding=sorted(k for k,x in values.items() if x==min(values.values()))
            low=sorted(k for k,x in values.items() if x<reviewed)
            assert binding==sorted(proofs["binding_limits"]) and low==sorted(proofs["insufficient_limits"])
            assert 0<=available<reviewed and 0<step and available==(min(values.values())//step)*step
            concurrent=Decimal(proofs["concurrent_risk_remaining"])<Decimal(proofs["per_trade_risk_budget"])
            sizes[(family,"+".join(binding),"+".join(low),concurrent,available>0)]+=1
            details[(family,safe(sym),str(reviewed),str(available),str(step),"+".join(binding))]+=1
        return dict(lo=lo,hi=hi,n=n,reasons=[[*k,v] for k,v in rows.items()],
                    sizes=[[*k,v] for k,v in sizes.items()],limits=[[*k,v] for k,v in details.items()][:350],
                    buckets=[[*k,v] for k,v in buckets.items()],exit_rows=exit_rows)
    if int(sys.argv[3]) in (8,9,10,11):observe("day_evidence",day_evidence)
    def exit_replay():
        origin=datetime.fromisoformat("2026-12-14T17:00:00+00:00")
        def us(x):
            if not x:return None
            td=datetime.fromisoformat(x)-origin
            return (td.days*86400+td.seconds)*1000000+td.microseconds
        samples=[]
        for i,when,raw in db.execute("""SELECT id,decided_at,case when length(features_json)<=262144
                  then features_json end FROM paper_decisions WHERE id BETWEEN 140552 AND 141393 AND
                  source='PRODUCTION_PAPER' AND reason='EXIT_READER_UNAVAILABLE' ORDER BY id LIMIT 850"""):
            f=json.loads(raw or "{}")
            g=f.get("exit_admission") or f.get("signal_exit_admission") or {}
            d=dict(re.findall(r"\b(round_seconds|verified_books|open_positions)=([0-9.]+)",g.get("reader_detail") or ""))
            if d.get("open_positions")=="2" and d.get("verified_books") in ("0","1"):
                samples.append([i,us(when),us(g.get("evaluated_at")),us(g.get("reader_heartbeat_at")),
                                int(d["verified_books"]),int(Decimal(d["round_seconds"])*1000000)])
        positions={}
        for key,sym,a,b in db.execute("""SELECT paper_id,symbol,opened_at,closed_at FROM paper_positions
            WHERE rowid>(SELECT max(rowid)-128 FROM paper_positions) AND source='PRODUCTION_PAPER'
            AND opened_at>=? AND opened_at<? AND asset_class='BONOS' ORDER BY opened_at LIMIT 12""",
            (origin.isoformat(),"2026-12-14T18:25:00+00:00")):
            positions[key]=[len(positions),safe(sym),us(a),us(b)]
        events=[]
        generations={}
        for kind in ("EXIT_BOOK_ERROR","IOL_EXIT_BOOK_PERSISTED"):
            for idx,at,pid,raw in db.execute("""select id,event_at,paper_id,case when length(detail)<=8192
                  then detail end from paper_events INDEXED BY idx_shadow_event_type_at_jd
                  where event_type=? and julianday(event_at) between julianday(?) and julianday(?)
                  order by julianday(event_at) desc,id desc limit 4097""",
                  (kind,"2026-12-14T17:11:00+00:00","2026-12-14T18:28:00+00:00")):
                if time.monotonic()>deadline-.05:raise TimeoutError
                if pid not in positions:continue
                k=positions[pid][0]
                if kind=="EXIT_BOOK_ERROR":
                    why=".".join(re.findall(r"\b(?:stage|iol_reason|sqlite)=([A-Z0-9_]+)",raw or ""))
                    events.append([us(at),idx,k,safe(why) if why else "UNVERIFIED"])
                    continue
                r=json.loads(raw or "{}")
                reads=r.get("reads",[])
                assert r["reader"]=="exit_reader" and [x["endpoint"] for x in reads]==["asset","depth"]
                gen=reads[0]["generation"]
                assert re.fullmatch("[0-9a-f]{64}",gen) and gen==reads[1]["generation"]
                stamp_id=generations.setdefault(gen,len(generations))
                events.append([us(at),idx,k,"BOOK",us(r["received_at"]),us(r["book_at"]),stamp_id,
                      round(sum(x["rpc_elapsed_ms"] for x in reads),3),sum(r.get("store_us",{}).values())])
        assert len(events)<4097
        return dict(samples=samples,positions=list(positions.values()),events=sorted(events))
    if int(sys.argv[3])==21:observe("exit_replay",exit_replay)
    def follow_up():
        from be_paper_engine import PaperStore
        from rc6_paper_admission_gate import iol_market_quote_reason
        from rc6_performance.costs import paper_quote_cost_contract
        from datetime import timedelta
        marks={138715: [379784, {'0': 379793, '300': 379871}], 138724: [379793, {'0': 379796, '300': 379888}], 138735: [379806, {'0': 379819, '300': 379917}], 138757: [379831, {'0': 379855, '300': 379972}], 138776: [379855, {'0': 379864, '300': 380007}], 138865: [380022, {'300': 380108}], 138906: [380067, {'300': 380132}], 138915: [380084, {'0': 380100, '300': 380164}], 138929: [380100, {'300': 380164}], 138957: [380139, {'300': 380213}], 138982: [380164, {'0': 380178, '300': 380246}], 138995: [380178, {'0': 380193, '300': 380265}], 139008: [380193, {'0': 380213}], 139026: [380213, {'0': 380227, '300': 380287}], 139139: [380350, {'0': 380363}], 139207: [380427, {'300': 380508}], 139276: [380508, {'0': 380542, '300': 380580}], 139308: [380552, {'0': 380563}], 139466: [380767, {'0': 380795}]}
        result=[]
        def get_quote(idx):
            row=db.execute("SELECT * FROM market_snapshots WHERE id=? and source='PRODUCTION_PAPER' and metadata_source='IOL_REST'",(idx,)).fetchone()
            q=PaperStore.quote_from_snapshot(row)
            t=datetime.fromisoformat(q.observed_at)
            if iol_market_quote_reason(q,t):raise ValueError("UNVERIFIED_SOURCE")
            policy=paper_quote_cost_contract(q,t)
            assert policy.market_data_identity and not policy.binding_error(t)
            return q,t,policy
        for i,(origin,tails) in marks.items():
            src,at,one=get_quote(origin)
            r=dict(id=i,key=list(map(safe,one.market_data_identity)),snapshot=origin,stamp=stamp(src.observed_at),samples=0,origin_error="OK",marks={})
            result.append(r)
            for tag,idx in tails.items():
                q,t,two=get_quote(idx)
                assert one.diagnostic()["policy_sha256"]==two.diagnostic()["policy_sha256"]
                assert src.iol_trade_evidence["gateway_generation"]==q.iol_trade_evidence["gateway_generation"]
                dt=(t-at).total_seconds()
                assert 0<dt and int(tag)<=dt<=int(tag)+120 and q.bid_size>=1 and src.ask_size>=1
                qty=Decimal(1)
                entry=one.leg_cost(src.ask,decision_at=at)
                sale,rebate=one.sale_cost(buy_notional=src.ask,sell_notional=q.bid,buy_quantity=qty,sell_quantity=qty,
                                           bought_at=at,decision_at=t,intraday_eligible=True)
                full=entry+one.leg_cost(q.bid,decision_at=t)
                assert full==entry+sale+rebate
                def bps(x):return round(float(x/src.ask*10000),4)
                r["marks"][tag]=dict(id=idx,wait_s=round(dt,3),gross_bps=bps(q.bid-src.ask),
                     fees_bps=bps(full),adjusted_bps=bps(q.bid-src.ask-full),optimistic_bps=bps(q.bid-src.ask-full+rebate))
        return result
    if int(sys.argv[3])==20:observe("follow_up",follow_up)
    def family_min(db, now, safe, deadline):
        """RC6 2026-12-14. Call with an existing query_only connection and 2s SQL progress deadline."""
        import json, time
        from collections import Counter
        from datetime import datetime
        if db.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise ValueError("READ_ONLY_REQUIRED")
        if tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()) != ("PRODUCTION_PAPER",0):
            raise ValueError("PAPER_STATE_UNVERIFIED")
        limit = min(time.monotonic() + 1.65, deadline - .12)
        lo, hi = "2026-12-14T03:00:00+00:00", "2026-12-15T03:00:00+00:00"
        if not datetime.fromisoformat(lo) <= now < datetime.fromisoformat(hi):
            raise ValueError("WINDOW_MISMATCH")
        result = {"as_of":now.isoformat(), "incomplete":[]}
        def end():
            return time.monotonic() >= limit
        def rows(c):
            return [list(k)+[n] for k,n in c.items()]
        if end():
            return dict(result, incomplete=["NO_REMAINING_BUDGET"])
        fills = []
        for a in db.execute("""SELECT f.id,f.filled_at,f.side,f.quantity,f.price,f.costs,p.symbol,p.asset_class,
                  p.market,p.currency,p.settlement,p.status,p.close_reason,p.net_pnl,
                  CASE WHEN json_valid(p.features_json) THEN json_extract(p.features_json,'$.execution_style') END,
                  CASE WHEN json_valid(p.features_json) THEN json_extract(p.features_json,'$.contract_cash_multiplier') END,
                  p.gross_pnl, p.entry_cost, p.exit_cost, p.opened_at, p.closed_at
               FROM paper_fills f LEFT JOIN paper_positions p ON p.paper_id=f.paper_id AND p.source=f.source
               WHERE f.id BETWEEN 379 AND 635 AND f.source='PRODUCTION_PAPER'
               AND julianday(f.filled_at) >= julianday(?) AND julianday(f.filled_at) <= julianday(?)
               ORDER BY f.id LIMIT 257""", (lo,now.isoformat())):
            fills.append([a[0],datetime.fromisoformat(a[1]).isoformat(),safe(a[2]),*a[3:6],*map(safe,a[6:13]),a[13],safe(a[14]),
                *[safe(str(v)) if v is not None else None for v in a[15:19]],stamp(a[19]),stamp(a[20])])
            if end():
                result["incomplete"].append("FILLS_DEADLINE")
                break
        if db.execute("SELECT 1 FROM paper_fills WHERE id>635 LIMIT 1").fetchone():
            result["incomplete"].append("FILLS_ID_RANGE")
        result["fills"] = fills
        candidates=[]
        for ts,sym,family,market,cur,term in db.execute("""SELECT evaluated_at,symbol,asset_class,market,currency,settlement
              FROM scalping_candidates INDEXED BY idx_shadow_candidate_evaluated_jd WHERE julianday(evaluated_at)
              BETWEEN julianday(?) AND julianday(?) AND action='BUY_CANDIDATE' ORDER BY julianday(evaluated_at) LIMIT 64""",
              (lo,now.isoformat())):
            decision=":".join(["SCALPING",sym,family,market,cur,term,ts])
            receipt=db.execute("""SELECT d.id,d.decided_at,g.final_result,substr(g.reason,1,120)
                 FROM paper_decisions d LEFT JOIN trade_gate_evaluations g ON d.decision_key=g.decision_key
                 WHERE d.decision_key=? and d.source='PRODUCTION_PAPER'""",(decision,)).fetchone()
            match=None
            if receipt:
                code=receipt[3] or ""
                buckets=("portón patrimonial","ya existe","posición abierta","portón técnico","saldo","exposición",
                        "caja","stop","costo","riesgo","límite","recompra","enfriamiento","instrumento","operación",
                        "señal","ganancia","spread","pérdida","bloqueo","liquidez","capital","precio","horario")
                match=[receipt[0],stamp(receipt[1]),safe(receipt[2]),safe(receipt[3]),
                       [k for k in buckets if k in code.lower()]]
            candidates.append([stamp(ts),safe(sym),safe(family),safe(cur),safe(term),match])
        result["scalp_buys"]=candidates
        scalp = Counter()
        if not end():
            for i,row in enumerate(db.execute("""SELECT symbol,asset_class,market,currency,settlement,action,reason
                FROM scalping_candidates INDEXED BY idx_shadow_candidate_evaluated_jd
                WHERE julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?)
                ORDER BY julianday(evaluated_at),id LIMIT 1025""", (lo,now.isoformat()))):
                if i==1024 or end():
                    result["incomplete"].append("SCALPING_LIMIT")
                    break
                scalp[tuple(map(safe,row))]+=1
            result["scalp_rows"]=rows(scalp)
        else:
            result["incomplete"].append("SCALPING_NOT_READ")
        if end():
            result["incomplete"].append("DECISIONS_AND_WINDOWS_NOT_READ")
            return result
        highest = db.execute("SELECT id FROM paper_decisions WHERE id>0 ORDER BY id DESC LIMIT 1").fetchone()
        top = int(highest[0]) if highest else 0
        result["tail"]=top
        if int(sys.argv[3])==3:
            bottom,top=137700,140249
        else:
            bottom=140250
        assert 140250<=result["tail"]<=143600
        oldest = db.execute("SELECT decided_at FROM paper_decisions WHERE id BETWEEN ? AND ? ORDER BY id LIMIT 1",
                            (bottom,top)).fetchone()
        if bottom==137700 and (not oldest or datetime.fromisoformat(oldest[0])>=datetime.fromisoformat(lo)):
            result["incomplete"].append("DECISIONS_ONLY_TAIL")
        agg = Counter()
        bad = 0
        for row in db.execute("""SELECT d.id,d.decision_key,d.symbol,d.action,g.final_result,substr(g.reason,1,120),
                       g.evaluated_at=d.decided_at AND g.symbol=d.symbol
              FROM paper_decisions d LEFT JOIN trade_gate_evaluations g
                ON g.decision_key=CASE WHEN d.action IN ('BUY','SELL') THEN d.decision_key END
              WHERE d.id BETWEEN ? AND ? AND d.source='PRODUCTION_PAPER'
                AND julianday(d.decided_at) BETWEEN julianday(?) AND julianday(?)
              ORDER BY d.id LIMIT 8192""",(bottom,top,lo,now.isoformat())):
            if end():
                result["incomplete"].append("DECISIONS_DEADLINE")
                break
            i,key,sym,action,gate,reason,match=row
            if action=="SELL" and re.fullmatch(r"FI_SELL:[a-f0-9]{64}",key):
                k=db.execute("""SELECT json_extract(features_json,'$.fixed_income_market_sale.identity')
                       FROM paper_decisions WHERE id=? AND json_valid(features_json)""",(i,)).fetchone()
                exact=json.loads(k[0]) if k and k[0] else []
                if len(exact)==5 and exact[0]==sym and exact[1] in ("BONOS","LETRAS","OBLIGACIONES"):
                    agg[(*map(safe,exact),"FIXED_INCOME_ANALYTICS","SELL",safe(gate),safe(reason),match)]+=1
                    continue
            parts=key.split(":",6)
            if len(parts)!=7 or parts[1]!=sym:
                bad+=1
                continue
            if parts[0]=="SCALPING":
                k=tuple(parts[1:6])
                engine="SCALPING"
            else:
                k=(sym,parts[2],parts[5],parts[4],parts[3])
                engine={"FUTUROS":"FUTURES_LIFECYCLE","BONOS":"FIXED_INCOME_ANALYTICS",
                        "OBLIGACIONES":"FIXED_INCOME_ANALYTICS","LETRAS":"FIXED_INCOME_ANALYTICS",
                        "OPCIONES":"OPTION_STRUCTURE"}.get(k[1],"EQUITY_SPOT")
            agg[(*map(safe,k),engine,safe(action),safe(gate),safe(reason),match)]+=1
        result["decisions"]=dict(lo=bottom,hi=top,unclassified=bad,rows=rows(agg))
        return result

    if int(sys.argv[3])==1:
        observe("trades" if int(sys.argv[3])==1 else "early_trades",lambda:family_min(db,now,safe,deadline))
        db.rollback()
    def budget_observations():
        items=[]
        for i,t,sym,key,act,raw in db.execute("""SELECT id,decided_at,symbol,decision_key,action,
                  case when length(features_json)<=196608 then features_json end
             FROM paper_decisions where id between 138400 and 141700 and source='PRODUCTION_PAPER'
             and reason='IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY'
             and decided_at between ? and ? order by id limit 1001""",
             ("2026-12-14T17:12:30.445103+00:00","2026-12-14T18:39:54.736227+00:00")):
            if time.monotonic()>deadline:raise TimeoutError
            parts=key.split(":",6)
            if len(parts)!=7 or parts[1]!=sym or parts[2] not in ("ACCIONES","CEDEARS"):continue
            feat=json.loads(raw or '{}')
            observed=feat.get("observed_signal") or {}
            gate=observed.get("entry_gate_trace") or {}
            sha=(feat.get("performance_lineage") or {}).get("git_sha")
            items.append([i,stamp(t),list(map(safe,(sym,parts[2],parts[5],parts[4],parts[3]))),
                safe(act),safe(feat.get("scanner_opening_block_reason")),safe(observed.get("action")),
                safe(observed.get("reason_code")),safe(gate.get("first_veto")),feat.get("entry_authority") is False,
                sha if isinstance(sha,str) and re.fullmatch("[0-9a-f]{40}",sha) else None])
        return items
    if int(sys.argv[3])==6:observe("budget_observations",budget_observations)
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
    if int(sys.argv[3])==1:observe("nav",nav)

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
    if int(sys.argv[3])==4:observe("fund_activity",fund_activity)
    def lifecycle():
        def pub(v):return hashlib.sha256(v.encode()).hexdigest()[:16]
        events=[[pub(lid),safe(f),safe(b),safe(a),stamp(ts),str(Decimal(x))] for lid,f,b,a,ts,x in db.execute("""
            SELECT lifecycle_id,family,from_state,to_state,occurred_at,amount FROM paper_family_lifecycle_events
            WHERE occurred_at>=? order by occurred_at DESC LIMIT 501""",(start,))]
        states=[[pub(lid),safe(f),safe(i),safe(c),safe(a),stamp(ts),str(Decimal(x))] for lid,f,i,c,a,ts,x in db.execute("""
            SELECT lifecycle_id,family,instrument,currency,state,updated_at,ledger_total FROM paper_family_lifecycle
            ORDER BY updated_at DESC LIMIT 501""")]
        return dict(events=events,states=states,truncated=501 in (len(states),len(events)))
    if int(sys.argv[3])==1:observe("lifecycle",lifecycle)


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
                    bid=z.get("bid") is True, ask=z.get("ask") is True)
               for z in audit.get("terms",[])[:12] if isinstance(z,dict)]
        return dict(cut=now.isoformat(),attempt_at=stamp(audit.get("cycle_at")),terms=terms,state=safe(snap.get("section_states",{}).get("caucion:ARS")),reference=when,
                    failure=safe(audit.get("failure")),qualified=len(offers),holds=list(map(safe,holds))[:15],attempts=attempts,
                    open_count=db.execute("select count(*) from paper_cauciones where status='OPEN'").fetchone()[0])
    if int(sys.argv[3])==1:observe("p2_clock",p2_clock)
    def cash_window():
        row=db.execute("SELECT heartbeat_at,state,code,real_orders_sent,last_attempt_at FROM paper_caucion_cash_sweep_state WHERE id=1").fetchone()
        return list((stamp(row[0]),safe(row[1]),safe(row[2]),row[3],stamp(row[4])))
    observe("cash_window",cash_window)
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
                  ORDER BY julianday(event_at) DESC,id DESC LIMIT 1001""",(start,)):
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
    if int(sys.argv[3])==0:observe("a3",futures_read)
    def dlr_clock():
        from rc6_futures_visor import CONTRACTS, book_clock_error
        out=defaultdict(list)
        faults=Counter()
        cutoff=0
        for key,ts,sha,payload in db.execute("""select decision_key,captured_at,payload_sha256,
            case when length(payload_json)<=524288 then payload_json end from decision_evidence_snapshots
            where captured_at>=? and (decision_key glob 'futures-dlr-paper-v1:*' or decision_key glob 'PAPER_FUTURE_*'
            or decision_key glob 'PAPER_ADMISSION:futures-dlr-paper-v1:*') order by captured_at desc limit 36""",(start,)):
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
        return dict(checked=cutoff,truncated=cutoff==36,issues=faults,proof=out)
    if int(sys.argv[3])==0:observe("dlr",dlr_clock)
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
    if int(sys.argv[3])==0:observe("dlr_sizing",dlr_sizing_bound)

    db.rollback()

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
        result.update(underlying=under,limited=len(under)==1501)
        return result
    if int(sys.argv[3])==5:observe("contract_sources",contract_sources)
    db.rollback()
    def short_check():
        return dict(journal=safe(db.execute("pragma journal_mode").fetchone()[0].upper()),
            windows=[[i,stamp(a),stamp(b),n,k] for i,a,b,n,k in db.execute("select id,started_at,finished_at,selected_count,successful_count from universe_cycle_metrics order by id desc limit 6")],
            open=db.execute("select count(*) from paper_positions where status='OPEN' and source='PRODUCTION_PAPER'").fetchone()[0])
    observe("current",short_check)

    db.rollback()
    def instant_exit():
        from bm_exit_supervisor import _iol_reader_proof_error
        from types import SimpleNamespace
        db.execute("BEGIN")
        try:
            supervisor=db.execute("select heartbeat_at,state from paper_supervisor_state where id=1").fetchone()
            reader=db.execute("select heartbeat_at,state,detail from paper_exit_reader_state where id=1").fetchone()
            point=datetime.now(timezone.utc)
            store=SimpleNamespace(path=path)
            code=_iol_reader_proof_error(db,store,reader[2]or "",point)
            live="NOT_APPLICABLE"
            if sys.argv[1]!="a1f8a7c0816e733cd2723a5c199f654cb207608c":
                from bm_exit_supervisor import admission_at_snapshot
                at,err=admission_at_snapshot(store,lambda:point,connection=db)
                live=safe(err or "READY")
            return dict(at=point.isoformat(),proof=safe(code or "OK"),admission=live,
                active=db.execute("""SELECT count(*) from paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN')""").fetchone()[0],
                reader=[safe(reader[1]),stamp(reader[0]),round((point-datetime.fromisoformat(reader[0])).total_seconds(),3)],
                supervisor=[safe(supervisor[1]),stamp(supervisor[0]),round((point-datetime.fromisoformat(supervisor[0])).total_seconds(),3)])
        finally:
            db.rollback()
    observe("instant_exit",instant_exit)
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
        cycles=read_cycles(db,through=now)
        raw=safe_iol_capacity(cycles,as_of=now)
        group,plan=read_paper_selection(SimpleNamespace(path=path),m,as_of=at)
        live=read_live_selection(artifact_root(path)/"dynamic-shadow",as_of=at)
        result=dict(measured=at.isoformat(),gateway=subset(m,"native_router authenticated trade_stream_state wire_attempts rate_limited_attempts catalog_scope_state planned_exit_calls_per_minute exit_wire_plan wire_budget wire_usage trade_coverage"),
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
                selected_keys=[list(map(safe,k)) for k in sorted(exact)[:40]],
                selected_telemetry=[x for x in cohort if x[1]][:40],
                selected_by_family=dict(Counter(safe(x[1])for x in exact)),
                eligibility_by_family=dict(Counter(x[0][1]for x in cohort if x[0] and x[-3] and x[-2])),
                exclusions=dict(Counter(x[5] or x[4] or "NONE" for x in cohort if not x[1])),capacity=cap(engine.get("capacity") or {}),count=len(selected),
                fields=sorted(k for k in engine if re.fullmatch("[a-z_]+",k)),
                summary=subset(engine,"status phase pipeline reason_codes exclusions_by_reason"),
                sample=[subset(y,"symbol family settlement market currency identity score state reason") for y in selected[:30] if type(y)==dict])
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
            clocks[nm]=[stamp(hb),safe(st),round((point-datetime.fromisoformat(hb)).total_seconds(),3)]
        return dict(at=point.isoformat(),pulse=clocks,proof=safe(why or "OK"),
            timing=dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]+)",detail)),
            active=db.execute("""SELECT count(*) from paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN')""").fetchone()[0])
    observe("exit_check",exit_check)
    db.rollback()
    if int(sys.argv[3])==0:observe("telemetry",telemetry)


    def current_m2():
        from rc6_validation_projection import read, _live_iol_evidence
        point=datetime.now(timezone.utc)
        data=path.parent.parent
        live=_live_iol_evidence(data,now=point,marker=marker)
        ch=read()["current_review"]["milestones"]["M2"]
        ctx=ch.get("context_evidence",{}).get("iol_coverage") or {}
        check=ch.get("criteria_evidence",{}).get("IOL REST read-only") or {}
        measured=live.get("M2",{}).get("context_evidence",{}).get("iol_coverage") or {}
        def slim(a):
            return {k:a[k] for k in ("status","review_source","observed_at","observed","target","missing_keys","extra_keys",
                       "previous_keys","unresolved_keys","last_capture_at","generation_started_at","generation") if k in a}
        return dict(producer=slim(measured),review=slim(ctx),criterion=slim(check),same=bool(ctx and measured and measured==ctx))
    if int(sys.argv[3])==0:observe("m2_compact",current_m2)
    def proof_clock():
        from rc6_validation_dynamic import IOL_REVIEW, iol_cache_path,iol_cache_identity,IOL_REVIEW_SCHEMA
        from rc6_validation_runtime import IDENTITY
        import iol_shadow_decision_input_rc6 as adapter
        p=iol_cache_path(path.parent.parent)
        assert p.is_file() and not p.is_symlink() and p.stat().st_size<64*1024**2
        first=iol_cache_identity(p)
        receipt=read_object(p.with_name(IOL_REVIEW),max_bytes=16384)
        sha=receipt.pop("sha256",None)
        audit=dict(size=first[1],mtime=datetime.fromtimestamp(first[2]/1e9,timezone.utc).isoformat(),
                    receipt_at=stamp(receipt.get('evaluated_at')),digest=sha==evidence_digest(receipt),
                    release=receipt.get("release")=={k:marker[k] for k in IDENTITY},
                    schema=receipt.get("schema")==IOL_REVIEW_SCHEMA,
                    exact=receipt.get("publication")==first,shares_path=adapter.cache_path()==p)
        a=time.monotonic()
        cpu=time.process_time()
        row=adapter.read_for_decision("GGAL",root=p.parent)
        audit.update(wall_ms=round((time.monotonic()-a)*1000,2),cpu_ms=round((time.process_time()-cpu)*1000,2),
                    cycle=(row.get("coverage") or {}).get("cycle_id"),
                    covered=(row.get("coverage") or {}).get("universe_source") not in (None,"UNKNOWN"),
                    same_before_after=iol_cache_identity(p)==first)
        if hasattr(adapter,"_index") and audit["same_before_after"]:
            hit=adapter._index.cache_info().hits
            a=time.monotonic()
            again=adapter.read_for_decision("GGAL", root=p.parent)
            audit.update(repeat_ms=round(1000*(time.monotonic()-a),4),repeat_hit=adapter._index.cache_info().hits-hit,
                        same_publication=iol_cache_identity(p)==first,
                        same_identity=all(row.get(k)==again.get(k) for k in ("symbol","mode","source","coverage","decision_effect")))
        return audit
    def repo_config():
        from di_caucion_cash_sweep_runtime_hf6 import configured_paper_schedule,paper_sweep_enabled
        window=configured_paper_schedule(now)
        return dict(enabled=paper_sweep_enabled(),start=window["sweep_start_at"].isoformat(),
                    cutoff=window["order_cutoff_at"].isoformat())
    observe("repo_config",repo_config)
    if int(sys.argv[3])==0:observe("proof_clock",proof_clock)

    assert state()==("PRODUCTION_PAPER",0)
    db.rollback()
    replay_keys=[]
    def ranking_proof(day="2026-12-14"):
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import EvidenceFiles,streamed_digest
        files=EvidenceFiles(artifact_root(path)/"dynamic-shadow")
        name="preopen-"+day+".json.gz"
        ranking=files.read(name,compact_preopen=True)
        if not ranking:return {"state":"ABSENT"}
        q=ranking["quality"]
        proof=dict(quality=subset(q,"status calendar_status cutoff iol_activity_only source_rows_read accepted_rows rejected_inputs truncated_sources unavailable_sources ready_catalog_count"),engines={})
        for engine,item in ranking["frozen"].items():
            if engine not in ("EQUITY_SPOT","SCALPING"):continue
            origin=item["payload"]
            assert streamed_digest(origin)==item["digest"]
            rows=origin["rows"]
            byfamily=defaultdict(Counter)
            examples=[]
            for x in rows:
                symbol,family,market,currency,term=x["identity"]
                if family not in ("ACCIONES","CEDEARS","ETFS"):continue
                if day=="2026-12-15" and engine=="EQUITY_SPOT":
                    replay_keys.append(tuple(x["identity"]))
                stats=byfamily[family]
                stats["denominator"]+=1
                stats["accepted"]+=int(x["tradeable"] is True)
                reasons=[safe(k) for k in x.get("reason_codes",[])]
                stats.update(reasons)
                if symbol in ("GGAL","BYMA","CRES","BMA","AVGO","DIA","JPM","MERV") and currency=="ARS" and term=="A-24HS":
                    stats0=x.get("provenance",{})
                    examples.append([list(map(safe,x["identity"])),reasons,stats0.get("history_rows"),
                                    stats0.get("observation_rows"),stamp(stats0.get("latest_observation_at"))])
            proof["engines"][engine]=dict(status="VERIFIED_DIGEST",sha256=item["digest"],cutoff=stamp(origin["cutoff"]),
                frozen_at=stamp(origin["frozen_at"]),families=byfamily,examples=examples[:15])
        return proof
    def live_history():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import EvidenceFiles
        archive=EvidenceFiles(artifact_root(path)/"dynamic-shadow"/"live-receipts-0",payload_limit=2*1024**2)
        verified=[]
        for index in range(40,81):
            body=archive.read("quarter-%02d.json.gz"%index)
            if not body:continue
            assert body["schema"]=="rc6.live-selection-receipts.v1"
            for z in body["entries"]:
                when=datetime.fromisoformat(z["as_of"])
                if when.astimezone(TZ).date().isoformat()!="2026-12-14" or z.get("phase")!="OPEN":continue
                assert z.pop("receipt_sha256")==evidence_digest(z)
                assert re.fullmatch("[0-9a-f]{40}",z["source_sha"])
                engines={}
                for label,pl in z["plans"].items():
                    if label not in ("EQUITY_SPOT","SCALPING"):continue
                    cap0=pl.get("capacity") or {}
                    engines[label]=[pl.get("evaluated"),pl.get("retained_total"),cap0.get("safe_limit"),
                        list(map(safe,cap0.get("reason_codes") or []))[:5]]
                agg=Counter()
                for values in (z.get("by_currency") or {}).values():
                    for k in ("evaluated","eligible","tradeable","hot","warm","signal_evaluated","signals"):
                        if type(values.get(k)) is int:agg[k]+=values[k]
                verified.append([stamp(z["as_of"]),z["source_sha"],agg,engines])
        return verified[-800:]
    def score_read_only(pre,cutoff):
        from rc6_dynamic_universe.tradeability import rank_tradeability, IDENTITY_KEYS
        from rc6_dynamic_universe.common import identity
        expected=report["frozen_next"]["engines"]["EQUITY_SPOT"]
        assert expected["sha256"]=="78a2c431388cdd2a395dafe442a6028aa5979a497d493906baa66c21c8951127"
        keys=set(replay_keys)
        assert len(keys)==len(replay_keys)==sum(v["denominator"] for v in expected["families"].values())
        catalog=[dict(zip(IDENTITY_KEYS,k)) for k in replay_keys]
        books=pre["preopen_observations"]
        by_family=defaultdict(Counter)
        for x in books:
            t=by_family[safe(x["instrument_type"])]
            t["rows"]+=1
            t["two_sided"]+=int(x["usable"] is True)
            t["depth_attested"]+=int(x["usable"] is True and x.get("depth_unit") in ("UNITS","SHARES"))
            t["in_cohort"]+=int(identity(x) in keys)
        score=rank_tradeability(catalog,[x for x in pre["history"] if identity(x) in keys],
              [x for x in books if identity(x) in keys],cutoff=cutoff,sessions=pre["sessions"])
        assert score["real_orders_sent"]==0 and score["mode"]=="SHADOW" and len(score["rows"])==len(keys)
        reasons=defaultdict(Counter)
        for r in score["rows"]:
            family=safe(r["identity"][1])
            t=by_family[family]
            t["variants"]+=1
            t["with_daily"]+=int(r["provenance"]["history_rows"]>0)
            t["with_book"]+=int(r["provenance"]["observation_rows"]>0)
            t["would_qualify"]+=int(r["tradeable"] is True)
            reasons[family].update(map(safe,r["reason_codes"]))
        return dict(mode="DIAGNOSTIC_ONLY",cohort=expected["sha256"],counts=by_family,reasons=reasons,
                    config=score["config_fingerprint"],inputs=score["inputs_hash"])
    def check_preopen():
        from rc6_shadow_runtime.preopen import build_preopen_inputs
        from rc6_shadow_runtime.worker import session_context
        context=session_context(now)
        assert context["session"]=="2026-12-15"
        history=Path(os.getenv("HIST_DB_PATH",str(Path(os.getenv("DATA_DIR","data"))/"market_history.db")))
        mark=time.monotonic()
        pre=build_preopen_inputs(path,history if history.is_file() else None,as_of=now,
                session_open=context["opening"],cutoff=context["cutoff"])
        quality=pre["quality"]
        elapsed=round(1000*(time.monotonic()-mark),2)
        observe("score_same_cut",lambda:score_read_only(pre,context["cutoff"]))
        return dict(elapsed_ms=elapsed,sources=bool(history.is_file()),
                    quality=subset(quality,"status calendar_status cutoff iol_activity_only source_rows_read accepted_rows rejected_inputs truncated_sources unavailable_sources ready_catalog_count"),
                    books=Counter((safe(v["depth_unit"]) or "UNKNOWN") for v in pre["preopen_observations"]),
                    provenance=Counter(safe(v["source"]) for v in pre["preopen_observations"]))
    if int(sys.argv[3])==3:
        observe("frozen_next",lambda:ranking_proof("2026-12-15"))
        observe("read_preopen_now",check_preopen)
    def close_query_plans():
        from rc6_trader_dashboard.projection import Projection, Store
        from rc6_trader_dashboard.daily import hold_reasons
        tables=("trade_gate_evaluations","paper_decisions","paper_positions")
        plans=[]
        class PlanOnly(Store):
            def query(self,sql,params=()):
                if sql in ['PRAGMA table_info("'+name+'")' for name in tables]:
                    return super().query(sql,params)
                active=[name for name in tables if name in sql]
                assert len(active)==1 and sql.lstrip().startswith(("WITH ","SELECT "))
                table=active[0]
                steps=[row["detail"] for row in self.connection.execute("EXPLAIN QUERY PLAN "+sql,params)]
                access=["SEARCH" if x.startswith("SEARCH ") else "SCAN" for x in steps if x.startswith(("SCAN "+table,"SEARCH "+table))]
                plans.append(dict(table=table,access=access,index=any(table in x and "INDEX" in x for x in steps),
                                  temp_sort=any("TEMP B-TREE" in x for x in steps)))
                return []
        with PlanOnly(path,now=now) as local_store:
            assert local_store.connection.execute("PRAGMA query_only").fetchone()[0]==1
            projection=Projection(local_store)
            hold_reasons(projection,datetime.fromisoformat(start).astimezone(TZ).date())
            projection.performance(today=True,session=datetime.fromisoformat(start).astimezone(TZ).date())
            assert not local_store.errors
        return plans
    if int(sys.argv[3])==34:observe("close_query_plans",close_query_plans)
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
            if latest:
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
             FROM intraday_scalping_iol_cycles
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
                inspected.append(dict(start=stamp(a),end=stamp(b),reconnect=counters,depth=depth,
                    signals={k:v for k,v in signals.items() if v},
                    release=scan.get("source_sha")==sys.argv[1] and scan.get("source_tree")==sys.argv[2],
                    merv=merv[:2]))
                if len(attempts)==3:break
            check=measured_dispatch(attempts[::-1],engine=engine,source_sha=sys.argv[1],source_tree=sys.argv[2],now=now)
            assert check["entry_authority"] is False
            summary[engine]=dict(state=check["state"],inspected=inspected)
        return summary
    if int(sys.argv[3])==34:
        observe("pending_funds",pending_funds)
        observe("cycles",cycles)
        observe("p2_clock",p2_clock)
        observe("m2_compact",current_m2)
    def close_clocks():
        from rc6_fixed_income_paper_model import policy_digest
        from rc6_shadow_runtime.debt_execution import HORIZON
        result=[]
        def seconds(t,u):
            if not t or not u:return None
            return round((datetime.fromisoformat(u)-datetime.fromisoformat(t)).total_seconds(),4)
        for p in db.execute("""SELECT p.paper_id,p.symbol,p.asset_class,p.opened_at,p.closed_at,
              p.close_reason,p.status,x.state AS intent,x.cause,x.due_at,x.attempts,x.supervised_at,
              w.state AS witness,w.reason AS witness_reason,
              CASE WHEN length(CAST(p.features_json AS BLOB))<524288 THEN p.features_json END AS frozen
            FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id)
            LEFT JOIN paper_fi_sale_witness_handoff w USING(paper_id)
            WHERE p.rowid>(SELECT max(rowid)-256 FROM paper_positions) AND p.source='PRODUCTION_PAPER'
             AND p.closed_at>=? AND p.closed_at<? ORDER BY p.rowid LIMIT 65""",(start,end)):
            frozen=json.loads(p["frozen"] or "{}")
            plan=frozen.get("fixed_income_exit_plan") or {}
            evidence=frozen.get("fixed_income_runtime_evidence") or {}
            op=p["opened_at"];due=p["due_at"];sale=p["closed_at"]
            decision=evidence.get("decision_at")
            deadline=plan.get("exit_at")
            data=dict(symbol=safe(p["symbol"]),family=safe(p["asset_class"]),status=safe(p["status"]),
                 recorded=safe(p["close_reason"]),intent=safe(p["intent"]),cause=safe(p["cause"]),
                 attempts=p["attempts"],witness=safe(p["witness"]),decision=stamp(decision),opening=stamp(op),
                 deadline=stamp(deadline),due=stamp(due),closed=stamp(sale),
                 strategy=safe(plan.get("strategy_id")),same_policy=bool(plan and plan.get("model_policy_sha256")==policy_digest()),
                 frozen_minutes=plan.get("max_hold_minutes"),plan_s=seconds(decision,deadline),wait_until_open_s=seconds(decision,op),
                 threshold_to_due_s=seconds(deadline,due),due_to_close_s=seconds(due,sale),held_s=seconds(op,sale),
                 oos=evidence.get("oos_edge_verified") is True,
                 first_state=None,events=[],native_sales=[])
            for at,raw in db.execute("""SELECT event_at,substr(detail,1,250) FROM paper_events
             WHERE id>(select max(id)-12000 from paper_events) AND paper_id=? AND event_type='PAPER_EXIT_STATE'
             AND event_at>=? AND event_at<=? ORDER BY id DESC LIMIT 60""",(p["paper_id"],due,sale)):
                parts=(raw or "").split("; ",2)
                code=parts[2] if len(parts)==3 and re.fullmatch("[A-Z0-9_]{2,90}",parts[2]) else None
                data["events"].append([seconds(due,at),safe(parts[0]),code])
            data["events"].reverse()
            for book,applied,nominal in db.execute("""SELECT book_at,applied_at,nominal FROM paper_fi_native_sales
                         WHERE paper_id=? ORDER BY applied_at LIMIT 8""",(p["paper_id"],)):
                data["native_sales"].append([seconds(due,book),seconds(book,applied),seconds(applied,sale)])
            result.append(data)
        return dict(horizon=HORIZON.total_seconds(),records=result,limit=len(result)==65)
    if int(sys.argv[3])==35:observe("closed14",close_clocks)

    def funds_recheck():
        from rc6_iol_family_reference import fund_daily_read_due
        from rc6_fund_paper_runtime import validate_native_lifecycle,native_advancement
        f=Path("/app/data/market/iol_family_reference_latest.json")
        assert f.is_file() and not f.is_symlink() and f.stat().st_size<8388608
        prior=_read(f)
        assert prior['real_money_authorized'] is False
        todo=fund_daily_read_due(root=f.parent,db_path=str(path),now=now,pending_only=True)
        checked=[]
        for k,symbol,state in db.execute("""SELECT lifecycle_id,instrument,state FROM paper_family_lifecycle
            WHERE family='FCI' AND state<>'REDEEMED' ORDER BY instrument LIMIT 64"""):
            item=dict(symbol=safe(symbol),state=safe(state))
            try:
                ledger=validate_native_lifecycle(db,k,now)
                entry=ledger["entry"]
                item["validated"]=ledger["state"]==state
                item["days"]=entry["redemption_terms"]["business_days"]
                row=db.execute("SELECT detail_json,amount FROM paper_family_lifecycle_events WHERE lifecycle_id=? AND to_state='SUBSCRIBE_REQUESTED'",(k,)).fetchone()
                old=json.loads(row[0])
                item["open_terms"]={p:[safe(v.get(i)) for i in ("symbol","market","currency","settlement")] for p in ("fund_terms","fci_entry_v1") if isinstance((v:=old.get(p)),dict)}
                item["mode"]=[safe(old.get("mode")),safe(old.get("execution")),safe(row[1])]
                item["variants"]=[[safe(c),safe(m),safe(t)] for c,m,t in db.execute("SELECT currency,market,settlement FROM financial_instrument_catalog WHERE ticker=? AND instrument_type='FCI' LIMIT 8",(symbol,))]

                item["events"]=[[safe(status),stamp(at)] for status,at in db.execute("""SELECT to_state,occurred_at
                    FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT 24""",(k,))]
                hist=prior.get("fci_nav_histories",{}).get(symbol,{})
                marks=observed_history(hist,symbol,"ARS",now)
                item["marks"]=[(safe(day),stamp(marks[day]["provider_bar_at"]),stamp(marks[day]["known_at"])) for day in sorted(marks)[-3:]]
                if state in ("SUBSCRIBE_REQUESTED","PENDING","REDEEM_REQUESTED"):
                    steps=native_advancement(None,db,k,now,prior)
                    item["model_only"]=[safe(v["state"]) for v in steps]
            except Exception as error:
                item["reason"]=safe(str(error)) if re.fullmatch('FCI_[A-Z_0-9]{1,90}',str(error)) else type(error).__name__
            checked.append(item)
        return dict(pending=checked,next_due=bool(todo["due"]),next_symbol=safe(todo.get("symbol")),reason=safe(todo["reason"]),
            required=safe(todo.get("required_valuation_date")),all_states=[[safe(state),cnt] for state,cnt in db.execute(
                "SELECT state, count(*) FROM paper_family_lifecycle WHERE family='FCI' GROUP BY state")])
    if int(sys.argv[3])==36:observe("funds_recheck",funds_recheck)
    def sale_totals():
        from bt_caucion_paper import pending_proceeds
        from rc6_fixed_income_paper_market_sale import sale_cash_effect
        native=list(db.execute("""SELECT s.fill_id,s.net_proceeds,r.net_proceeds,s.available_at,r.available_at
 FROM paper_fi_native_sales s JOIN paper_positions p ON p.paper_id=s.paper_id
 JOIN paper_fills f ON f.id=s.fill_id AND f.paper_id=p.paper_id AND f.side='SELL_SIMULATED'
 LEFT JOIN paper_sale_receivables r ON r.paper_id=p.paper_id AND r.currency=p.currency
 WHERE p.currency='ARS' AND s.applied_at>=? AND s.applied_at<? ORDER BY s.fill_id LIMIT 64""",(start,end)))
        out=dict(native=[(int(k),safe(v),safe(w),stamp(h),stamp(j))for k,v,w,h,j in native])
        report["cash_overlap"]=out
        out["fi_pending"]=str(sale_cash_effect(db,"ARS",now,pending=True))
        out["pending"]=str(pending_proceeds(None,now,"ARS",connection=db))
        return True
    if int(sys.argv[3])==42:observe("cash_authority",sale_totals)
    def accrued_sales():
        from rc6_trader_dashboard.projection import Store
        from cr_pending_settlement_diagnostics_hf6 import receipt_page
        with Store(path,now=now) as st:
            assert st.connection.execute("PRAGMA query_only").fetchone()[0]==1
            def inspect(day):
                lo=datetime.fromisoformat(day+"T00:00:00-03:00")
                hi=datetime.fromisoformat(day+"T23:59:59.999999-03:00")
                rows,count=receipt_page(st,currency="ARS",start=lo,end=hi,cut=now,offset=0,limit=40)
                assert not st.errors
                return dict(count=count,sales=[[safe(z["ticker"]),safe(z["state"]),stamp(z["closed_at"]),
                    stamp(z.get("paper_available_at")),stamp(z.get("modeled_available_at")),safe(z.get("net_proceeds")),safe(z["origin"]),int(z["reference"][5:]) if re.fullmatch(r"FILL:[0-9]{1,15}",z["reference"]or"")else None] for z in rows])
            return {d:inspect(d) for d in ("2026-12-11","2026-12-14")}
    if int(sys.argv[3])==36:observe("accrued_sales",accrued_sales)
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
            except Exception as exc:
                row["reason"]=safe(str(exc)) if re.fullmatch("FCI_[A-Z_0-9]{1,90}",str(exc)) else type(exc).__name__
            row["events"]=[[safe(s),stamp(t),safe(v)] for s,t,v in db.execute("SELECT to_state,occurred_at,amount FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT 32",(k,))]
            if state in ("SUBSCRIBE_REQUESTED","PENDING","REDEEM_REQUESTED"):
                rd=prior.get("fci_nav_reads",{}).get(symbol,{})
                diag=rd.get("normalization_diagnostic")
                row["read"]=dict(attempt=stamp(rd.get("attempted_at")),stage=safe(rd.get("stage")),reason=safe(rd.get("reason")),
                   requested=safe(rd.get("requested_valuation_date")),waiting=_fund_retry_pending(rd,now))
                if valid_normalization_diagnostic(diag):
                    row["read"]["diagnostic"]={key:diag[key] for key in ("specific_validation_reason","row_count","declared_row_count","first_bar_field_types","bar_layout","clock_flags","response_sha256")}
            result.append(row)
        return result
    if int(sys.argv[3])==37:observe("fci_diagnostics",fci_diagnostics)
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
            for role,cut in (("now",pp.shadow),("history",pp.shadow_history)):
                rep=cut.get("report") or {}
                entry=rep.get("entry_signal_lab") or {}
                exp=entry.get("cohorts") or []
                lab[role]=dict(coverage=entry.get('experiment_coverage'),state=safe(cut.get("state")),reason=safe(cut.get("reason")),as_of=stamp(rep.get("as_of")),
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
    if int(sys.argv[3])==38:observe("lab_check",learning_audit)
    def lab_window():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import EvidenceFiles,checkpoint_ascii_chunks
        from rc6_shadow_runtime.checkpoint_parts import CheckpointParts,_index
        from rc6_shadow_runtime.entry_signals import _fingerprint,SCHEMA
        files=EvidenceFiles(artifact_root(path)/"dynamic-shadow")
        q=files.path("checkpoint.json.gz")
        assert q.is_file() and not q.is_symlink()
        with q.open('rb') as stream:assert _index(stream) is not None
        with CheckpointParts(files,checkpoint_ascii_chunks) as parts:
            assert not parts.temporary_bytes
            cp=parts.load("entry_signals")
        assert cp["schema"]==SCHEMA and _fingerprint(cp)==cp["checkpoint_sha256"]
        rec=list(cp["active"].values())+cp["archive"]
        rows=Counter()
        strategies=Counter()
        evaluated=Counter()
        for r in rec:
            inp=r["input"]
            ident=inp.get("identity") or []
            strategies[(safe(inp.get("strategy_id")),safe(ident[1]))]+=1
            for label in r.get("labels",[]):
                rows[(label.get("horizon_seconds"),safe(label.get("status")),safe(label.get("reason")))]+=1
            for variant,item in r.get("variants",{}).items():
                result=item.get("decision") or {}
                evaluated[(safe(result.get("status")),result.get("score") is not None)]+=1
        from rc6_performance.shadow import usable_book
        from rc6_performance.common import identity
        from rc6_shadow_runtime.entry_signals import _book
        from datetime import timedelta
        start=min(datetime.fromisoformat(v["input"]["decision_at"]) for v in rec)
        end=max(datetime.fromisoformat(v["input"]["decision_at"]) for v in rec)+timedelta(seconds=1020)
        buckets=defaultdict(list)
        total=Counter()
        for row in db.execute("""SELECT source,metadata_source,symbol,asset_class,settlement,currency,market,
                    observed_at,book_at,trade_at,last_kind,last,bid,ask,bid_size,ask_size
                    FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd
                    WHERE julianday(observed_at) BETWEEN julianday(?) AND julianday(?) LIMIT 10001""",(start.isoformat(),end.isoformat())):
            if total['read']>=10000:raise ValueError('LIMIT_EXCEEDED')
            total['read']+=1
            book=_book(dict(row))
            try: ident=identity(book)
            except (TypeError,ValueError):total['unbound']+=1;continue
            reason=usable_book(book,book['observed_at'])
            buckets[ident].append((datetime.fromisoformat(book["observed_at"]),book["book_at"],reason))
        by_horizon=defaultdict(Counter)
        for x in rec:
            inp=x['input']
            placed=datetime.fromisoformat(inp['decision_at'])
            registered=datetime.fromisoformat(x['registered_at'])
            for label in x['labels']:
                h=label['horizon_seconds']
                t=placed+timedelta(seconds=h)
                group=by_horizon[str(h)]
                if t.astimezone(TZ).date()!=placed.astimezone(TZ).date() or t.astimezone(TZ).hour>=17:group['at_or_after_close']+=1
                scope=[b for b in buckets.get(tuple(inp['identity']),()) if t<=b[0]<=t+timedelta(seconds=120)]
                if not scope:group["no_same_identity"]+=1
                elif not any(not b[2] for b in scope):group["all_invalid"]+=1
                elif not any(not b[2] and b[0]>registered and datetime.fromisoformat(b[1])>placed for b in scope):group["clock_excluded"]+=1
                else:group["eligible_in_store"]+=1
        return dict(books_scanned=total,by_horizon=by_horizon,counts={k:cp.get(k) for k in ("registered","retired","censored","native_decisions_observed")},
            at=stamp(cp["last_as_of"]),rejected=[[safe(k),v] for k,v in Counter(cp["rejections"]).most_common(20)],
            active=len(cp["active"]),archived=len(cp["archive"]),registry=[safe(k) for k in cp["registries"]],
            decisions=[[list(k),v] for k,v in evaluated.items()],labels=[[list(k),v] for k,v in rows.items()],
            strategy=[[list(k),v] for k,v in strategies.items()],cut=[min((stamp(r["input"]["decision_at"]) for r in rec),default=None),max((stamp(r["input"]["decision_at"]) for r in rec),default=None)])
    if int(sys.argv[3])==39:observe("lab_window",lab_window)
    def seven_sections():
        from html.parser import HTMLParser
        from urllib.parse import urlsplit,parse_qs
        from rc6_trader_dashboard.views_analytics import render
        from rc6_trader_dashboard.navigation import BY_KEY
        from rc6_trader_dashboard.projection import Projection,Store
        class Sections(HTMLParser):
            def __init__(self):
                super().__init__()
                self.reading=False
                self.nav=0
                self.total=0
                self.destinations=[]
                self.current=[]
                self.tables=0
                self.results=[]
                self.headers=[]
                self.cases=[]
            def handle_starttag(self,tag,attrs):
                v=dict(attrs)
                if tag=="nav" and v.get("aria-label")=="Aprendizaje":
                    self.reading=True
                    self.nav+=1
                if tag=="a" and self.reading:
                    url=urlsplit(v['href'])
                    assert url.path=="/analitica/contrafactuales" and not url.netloc
                    key=parse_qs(url.query).get("channel",["resultados"])[0]
                    self.destinations.append(key)
                    if v.get("aria-current")=="page":self.current.append(key)
                if tag=="table":self.tables+=1
                if tag=="th":self.headers.append(1)
                if tag=="tr":self.total+=1
                if v.get("id")=="profile-outcomes":self.results.append(int(v['data-comparable']))
                if "data-experiment-cases" in v:self.cases.append(int(v['data-experiment-cases']))
            def handle_endtag(self,tag):
                if tag=="nav":self.reading=False
        receipts={}
        expected=("resultados","profiles","momento","gates","exits","rendimiento","receipts")
        for key in (*expected,"experimentos"):
            with Store(path,now=now) as st:
                assert st.connection.execute("PRAGMA query_only").fetchone()[0]==1
                p=Projection(st,{} if key in ("resultados","experimentos") else {"channel":key})
                page=render(p,BY_KEY["analitica"],"experimentos" if key=="experimentos" else "contrafactuales")
                evidence=Sections()
                evidence.feed(page)
                evidence.close()
                receipts[key]=dict(nav=evidence.nav,unique=len(set(evidence.destinations)),count=len(evidence.destinations),
                    match=set(evidence.destinations)==set(expected),selected=evidence.current==[key],
                    tables=evidence.tables,headers=len(evidence.headers),rows=evidence.total,summary=evidence.results,
                    experiments=evidence.cases,repeated="Clases contrafácticas" in page,
                    displayed_error="Traceback" in page or "Internal Server Error" in page)
        return receipts
    if int(sys.argv[3])==40:observe("learning_sections",seven_sections)
    def health_reasons():
        report={}
        for name,state,detail,checked,good in db.execute("SELECT component,state,detail,checked_at,last_success_at FROM api_health WHERE component IN ('PAPER_SIGNAL_ROTATION','PAPER_SPOT_PIT_READINESS','IOL_REST_MARKETDATA','IOL_REST_AUTH')"):
            data=dict(state=safe(state),at=stamp(checked),last=stamp(good),
                      codes=[safe(k) for k in re.findall(r"\b(?:IOL|PAPER|PIT|NATIVE|POINT_IN_TIME)_[A-Z_0-9]{2,65}\b",detail)[:4]])
            pair=re.search(r"\b(\d{1,7})/(\d{1,7})\b",detail)
            if pair:data["success_ratio"]=list(map(int,pair.groups()))
            if name=="PAPER_SPOT_PIT_READINESS":
                plan=re.search(r"Candidatas del plan · (\d+)",detail)
                data["plan_count"]=int(plan.group(1)) if plan else None
                data["checked_on_release"]=datetime.fromisoformat(checked)>=datetime.fromisoformat(sys.argv[4])
                data["in_range"]=bool(pair and int(pair.group(1))<=int(pair.group(2)))
            if name=="PAPER_SIGNAL_ROTATION":data["complete"]=len(detail)<1000 and detail.endswith("}")
            if name=="IOL_REST_MARKETDATA":
                data.update(rate_limited="HTTP 429" in detail,interrupted="Ciclo interrumpido" in detail,
                            no_pair="cotización útil" in detail and detail.startswith("0/"),
                            no_fresh="no se acreditó un negocio" in detail)
            elif name=="PAPER_SIGNAL_ROTATION":
                obj=detail[detail.find("{"):]
                try:
                    v=json.loads(obj)
                    data["capacity"]={k:v[k] for k in ("feasible","focus_feasible","rotation_feasible","rotation_pool","rotation_slots","full_catalog_feasible","estimated_cycle_seconds","rotation_turns","required_samples","rotation_estimated_samples_per_window") if type(v.get(k)) in (int,bool,float)}
                except ValueError:data["capacity"]=None
            report[safe(name)]=data
        return report
    if int(sys.argv[3])==41:observe("health_reasons",health_reasons)
    def ledger_crosscheck():
        from rc6_trader_dashboard.fund_movements import render_movements
        from rc6_trader_dashboard.projection import Projection,Store
        from rc6_trader_dashboard.components import number
        with Store(path,now=now) as st:
            c=st.connection
            assert c.execute('PRAGMA query_only').fetchone()[0]==1
            html=render_movements(Projection(st,{}),{})
            rows=c.execute("""SELECT x.instrument,x.state,x.lifecycle_id,
                 (select amount from paper_family_lifecycle_events where lifecycle_id=x.lifecycle_id and to_state='SUBSCRIBE_REQUESTED' order by rowid limit 1) sub,
                 (select amount from paper_family_lifecycle_events where lifecycle_id=x.lifecycle_id and to_state='REDEEMED' order by rowid desc limit 1) credit
                 from paper_family_lifecycle x where x.family='FCI' and utc_clock(x.updated_at)<=utc_clock(?) limit 41""",(now.isoformat(),)).fetchall()
            from decimal import Decimal
            records=Counter()
            for v in rows:
                k="data-fund-movement='"+v["state"]+"' data-fund-instrument='"+v["instrument"]+"'"
                subs=number(abs(Decimal(v["sub"])))+" ARS"
                detail=next((t.split("</details>",1)[0] for t in html.split(k)[1:] if subs in t.split("</details>",1)[0]),"")
                records["visible"]+=int(bool(detail))
                if v["state"]=="REDEEMED":
                    records["paid"]+=1
                    records["matching_amount"]+=int(v["credit"]!=None and "Efectivo acreditado" in detail and number(v["credit"])+" ARS" in detail)
                else:records["phantom_credit"]+=int("Efectivo acreditado" in detail)
            return dict(sql=len(rows),rendered=html.count("data-fund-movement="),sequence=html.count("<dt>Secuencia</dt>"),checks=records)
    if int(sys.argv[3])==41:observe("ledger_crosscheck",ledger_crosscheck)
    def family_clocks():
        from rc6_trader_dashboard.datasets import family_catalog_counts
        from rc6_trader_dashboard.projection import Store,Projection
        from rc6_trader_dashboard.catalog_controls import WINDOW
        with Store(path,now=now) as st:
            assert st.connection.execute("PRAGMA query_only").fetchone()[0]
            p=Projection(st)
            assert p.market_provider=="IOL_REST"
            result={}
            for k,v in family_catalog_counts(p).items():
                label=v.get("catalog_check","")
                source=label.split(" · ")[0]
                result[safe(k)]=[v.get("catalog_variants"),v.get("ledger_rows"),stamp(v.get("readiness_as_of")),safe(source.upper()),re.findall(r"\d\d/\d\d \d\d:\d\d:\d\d",label)[:1],re.findall(r"vigentes (\d+) de (\d+)",v.get("identity_controls",""))[:1]]
            return dict(days=WINDOW.days,families=result,errors=len(st.errors))
    if int(sys.argv[3])==41:observe("family_clocks",family_clocks)
    def intent_crosscheck():
        from collections import Counter
        by_state=Counter()
        counted=0
        for status,state,has_sale,family in db.execute("""SELECT p.status,x.state,
                EXISTS(SELECT 1 FROM paper_fi_native_sales s WHERE s.paper_id=x.paper_id),
                p.asset_class FROM paper_exit_intents x LEFT JOIN paper_positions p ON p.paper_id=x.paper_id
                WHERE x.state NOT IN ('CLOSED','CANCELLED') LIMIT 10001"""):
            counted+=1
            by_state[safe(status) or "MISSING",safe(state),int(has_sale),safe(family)]+=1
        assert counted<10001
        from scripts.rc6_paper_state_inventory import exit_intent_counts
        return dict(reconciled=exit_intent_counts(db),raw=counted,grouped=[list(k)+[n] for k,n in by_state.items()],
                    open_count=db.execute("SELECT count(*) FROM paper_positions where status='OPEN'").fetchone()[0],
                    by_position=[(safe(k),n) for k,n in db.execute("SELECT status,count(*) FROM paper_positions GROUP BY status")])
    if int(sys.argv[3])==35:observe("intent_crosscheck",intent_crosscheck)
    if int(sys.argv[3])==5:observe("ranking_proof",ranking_proof)
    if int(sys.argv[3])==4:observe("live_history",live_history)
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
        for top in [34,3,35,36,7,5,0,4,37,38,39,40,41,42]:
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
            live_selection=status.get("live_selection"),shadow_idle=status["idle"],shadow_status=status["status"],publication=status.get("publication_window"),cold_queue=status["cold_queue"],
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
                    "memory":r"MemoryError|out of memory|no space left on device",
                    "scanner_metrics_deferred":r"SCANNER_METRICS_DEFERRED",
                    "scanner_health_deferred":r"SCANNER_HEALTH_DEFERRED",
                    "scanner_health_persisted":r"SCANNER_HEALTH_PERSISTED"}
                payload["postflight"]["logs"][role]=dict(state="OBSERVED",since=cutoff,
                    lines=sum(bool(line) for line in lines),may_be_truncated=sum(bool(x) for x in lines)>=10000,
                    counts={k:sum(bool(re.search(rx,line)) for line in lines) for k,rx in counts.items()})
                if role=="observer":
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
                    payload["postflight"]["logs"][role]["health_contention"]=deferred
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
    assert coordinates["deployment_sha"] == "c15b004640c5b17f11696d52f7d8cb72a5c84956" and coordinates["source_tree"] == "efd91a355687e72aea1e8df5bbafad64ec140ea4"
    assert coordinates["source_sha"] == "610f5631ecd32b7928e47129922ecd73d271fe79" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:153695c01cd89a140b4569ca79c6429074fdd56baf0e5c59c40288cffac1b1d9" and coordinates["attempt"]=="49451562654-1"
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=130)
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
