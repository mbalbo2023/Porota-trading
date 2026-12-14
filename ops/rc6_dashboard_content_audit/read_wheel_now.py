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
        "select component,state,checked_at,last_success_at from api_health where component like 'IOL%' limit 50")]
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
            where id>? and started_at>=? order by id DESC limit 30""",(0,start)):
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
            q["warm_epoch"]=p.get("started_at")
            q["signal"]=[(p.get("iol_signal_budget") or {}).get(k) for k in ("slots","recurring","specialized","equity_hot")]
            q["dispatched"]=dict(Counter(safe(z.get("priority")) for z in scan["outcomes"] if z.get("read_started")))
            q["precluded"]=dict(Counter(safe(z.get("budget_cause")) for z in scan["outcomes"] if z.get("budget_cause")))
            eq=p.get("iol_shadow_selection") or {}
            q["equity"]=[safe(eq.get("status")),list(map(safe,eq.get("reason_codes") or [])),eq.get("promoted_slots"),eq.get("promoted_started"),eq.get("promoted_fresh")]
            q["by_family"]={k:scan.get(k) for k in ("eligible","selected","reads_started","fresh_pairs")}
            q["complete"]=scan.get("complete")
            q["hold"]=safe(scan.get("hold_reason"))
            ans.append(q)
        return dict(keys=list(idx),cycles=ans[::-1],issues=errs,through=db.execute("select max(id) from universe_cycle_metrics").fetchone()[0],
           ttl=SCANNER_ASSET_TTL_SECONDS,fresh=FRESH_SECONDS,connections=MAX_CONNECTIONS,per_socket=MAX_TRADES,heartbeat=HEARTBEAT_SECONDS)
    observe("discovery",discovery)

    def family_min(db, now, safe, deadline, after_cycle=19514):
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
        # #91 first fill of 14 Dec is 379. This path verifies subsequent fills and their owning strategy.
        fills = []
        for a in db.execute("""SELECT f.id,f.filled_at,f.side,f.quantity,f.price,f.costs,p.symbol,p.asset_class,
                  p.market,p.currency,p.settlement,p.status,p.close_reason,p.net_pnl,
                  CASE WHEN json_valid(p.features_json) THEN json_extract(p.features_json,'$.execution_style') END
               FROM paper_fills f LEFT JOIN paper_positions p ON p.paper_id=f.paper_id AND p.source=f.source
               WHERE f.id BETWEEN 379 AND 635 AND f.source='PRODUCTION_PAPER'
               AND julianday(f.filled_at) >= julianday(?) AND julianday(f.filled_at) <= julianday(?)
               ORDER BY f.id LIMIT 257""", (lo,now.isoformat())):
            fills.append([a[0],datetime.fromisoformat(a[1]).isoformat(),safe(a[2]),*a[3:6],*map(safe,a[6:13]),a[13],safe(a[14])])
            if end():
                result["incomplete"].append("FILLS_DEADLINE")
                break
        if db.execute("SELECT 1 FROM paper_fills WHERE id>635 LIMIT 1").fetchone():
            result["incomplete"].append("FILLS_ID_RANGE")
        result["fills"] = fills
        # Each evaluated candidate is recorded separately from its later PAPER authorization.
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
        # Rowid-bounded tail, never read features or the full decisions table.
        highest = db.execute("SELECT id FROM paper_decisions WHERE id>0 ORDER BY id DESC LIMIT 1").fetchone()
        top = int(highest[0]) if highest else 0
        bottom = max(1,top-4095)
        oldest = db.execute("SELECT decided_at FROM paper_decisions WHERE id BETWEEN ? AND ? ORDER BY id LIMIT 1",
                            (bottom,top)).fetchone()
        if bottom>1 and (not oldest or datetime.fromisoformat(oldest[0])>=datetime.fromisoformat(lo)):
            result["incomplete"].append("DECISIONS_ONLY_TAIL")
        agg = Counter()
        bad = 0
        for row in db.execute("""SELECT d.id,d.decision_key,d.symbol,d.action,g.final_result,substr(g.reason,1,120),
                       g.evaluated_at=d.decided_at AND g.symbol=d.symbol
              FROM paper_decisions d LEFT JOIN trade_gate_evaluations g
                ON g.decision_key=CASE WHEN d.action IN ('BUY','SELL') THEN d.decision_key END
              WHERE d.id BETWEEN ? AND ? AND d.source='PRODUCTION_PAPER'
                AND julianday(d.decided_at) BETWEEN julianday(?) AND julianday(?)
              ORDER BY d.id LIMIT 4096""",(bottom,top,lo,now.isoformat())):
            if end():
                result["incomplete"].append("DECISIONS_DEADLINE")
                break
            i,key,sym,action,gate,reason,match=row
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
        if end():
            result["incomplete"].append("WINDOWS_NOT_READ")
            return result
        # Increment from the last covered scanner cycle. No overlapping cumulative counters.
        stop = db.execute("SELECT id FROM universe_cycle_metrics WHERE id>0 ORDER BY id DESC LIMIT 1").fetchone()
        last = stop[0] if stop else after_cycle
        prev = after_cycle
        observed = Counter()
        size = 0
        failed = []
        versions,by_version = {},{}
        for ident,ts,te,expected,good,body in db.execute("""SELECT id,started_at,finished_at,selected_count,
               successful_count, CASE WHEN length(CAST(detail AS BLOB))<=524288 THEN detail END
               FROM universe_cycle_metrics WHERE id>? AND id<=? ORDER BY id LIMIT 96""", (after_cycle,last)):
            size += len(body) if body else 0
            if end() or size > 12582912:
                break
            if ident!=prev+1 or not body or not datetime.fromisoformat(lo)<=datetime.fromisoformat(ts)<=datetime.fromisoformat(te)<=now:
                failed.append(ident)
                break
            try:
                scan=json.loads(body.split("factibilidad=",1)[1])["paper_family_scan"]
                outcomes=scan["outcomes"]
                if (scan["source_sha"],scan["source_tree"]) not in {("a1f8a7c0816e733cd2723a5c199f654cb207608c","fd386d15c451ec2a49f9fd7b2d93101b0855d949"),tuple(sys.argv[1:3])} or len(outcomes)!=expected:
                    raise ValueError()
                if sum(bool(o.get("fresh_pair")) for o in outcomes)!=sum(scan["fresh_pairs"].values()):
                    raise ValueError()
                if any(not isinstance(o.get("identity"),list) or len(o["identity"])!=5 for o in outcomes):
                    raise ValueError()
            except (ValueError,IndexError,KeyError,TypeError):
                failed.append(ident)
                break
            source=scan['source_sha'][:12]
            versions.setdefault(source,[ident,ident,0]); versions[source][1]=ident; versions[source][2]+=1
            via=by_version.setdefault(source,Counter())
            for o in outcomes:
                via[(*map(safe,o["identity"]),bool(o["read_started"]),bool(o.get("fresh_pair")),safe(o.get("scanner_turn")),safe(o.get("first_veto")),safe(o.get("budget_cause")))]+=1
                observed[(*map(safe,o["identity"]),bool(o["read_started"]),bool(o.get("fresh_pair")),
                          safe(o.get("scanner_turn")),safe(o.get("first_veto")),safe(o.get("budget_cause")))]+=1
            prev=ident
        if prev!=last or failed:
            result["incomplete"].append("WINDOWS_PARTIAL")
        result["windows"]=dict(after=after_cycle,through=prev,latest=last,failed=failed,versions=versions,rows=rows(observed),parts={key:rows(v) for key,v in by_version.items()})
        return result
    observe("family_min", lambda: family_min(db,now,safe,deadline,19643))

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
            result["engines"][name]=dict(cohort_size=len(cohort),by_family=dict(Counter(x[0][1]for x in cohort if x[0])),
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
    observe("telemetry",telemetry)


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
                       "previous_keys","unresolved_keys","last_capture_at") if k in a}
        return dict(producer=slim(measured),review=slim(ctx),criterion=slim(check),same=bool(ctx and measured and measured==ctx))
    observe("m2_compact",current_m2)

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
    assert coordinates["deployment_sha"] == "1cc831a50509f4059661437459cb9cdf93b3da53" and coordinates["source_tree"] == "45f6a882c01fb8f62b6d3c9cbd83a378a149d271"
    assert coordinates["source_sha"] == "827dfead191f564f7e0cbd6d491a40e28e281ab9" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:57181f00d076d2264d8f1ddec2c4c2990c0b697ba04856ed19aa24f86a19d0e9" and coordinates["attempt"]=="49338990014-1"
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
