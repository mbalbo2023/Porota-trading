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

    report["catalog_clocks"]={}
    for table,field in (("financial_instrument_catalog","last_seen_at"),("candidate_identity_v2","checked_at")):
        report["catalog_clocks"][table]=[[safe(f),safe(s),n,stamp(a),stamp(b)] for f,s,n,a,b in db.execute(
            "select instrument_type,status,count(*),min("+field+"),max("+field+") from "+table+" group by 1,2 limit 150")]
    from rc6_iol_reference_inventory import family_catalog_assessments
    report["assessments"]={safe(k):{n:v.get(n) for n in ("assessment_at","source_as_of","checked","contract_verified","corroborated","reasons")}
        for k,v in family_catalog_assessments(path,now).items()}
    report["receipt_times"]=[[safe(f),n,stamp(t),stamp(u),r] for f,n,t,u,r in db.execute(
        "select instrument_type,count(*),max(asset_received_at),max(settlement_received_at),count(rejected_at) from iol_catalog_receipts group by 1 limit 50")]
    def receipt_review():
        from rc6_iol_reference_inventory import native_receipt,_bucket,_load,_assessment
        root=Path(os.getenv("POROTA_IOL_SHADOW_ROOT",path.parent.parent/"market"))
        focus=[[["AALD","CEDEARS","BYMA","USD_MEP","A-24HS"],["AAPLD","CEDEARS","BYMA","USD_MEP","A-24HS"],["ABBVC","CEDEARS","BYMA","USD_CCL","A-24HS"],["ACWID","CEDEARS","BYMA","USD_MEP","A-24HS"],["ADBED","CEDEARS","BYMA","USD_MEP","A-24HS"],["AE38C","BONOS","BYMA","USD_CCL","A-24HS"],["AE38D","BONOS","BYMA","USD_MEP","A-24HS"],["AEC3D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["AL29C","BONOS","BYMA","USD_CCL","A-24HS"],["AL29D","BONOS","BYMA","USD_MEP","A-24HS"],["AL30C","BONOS","BYMA","USD_CCL","A-24HS"],["AL30D","BONOS","BYMA","USD_MEP","A-24HS"],["AL35C","BONOS","BYMA","USD_CCL","A-24HS"],["AL35D","BONOS","BYMA","USD_MEP","A-24HS"],["AL41C","BONOS","BYMA","USD_CCL","A-24HS"],["AL41D","BONOS","BYMA","USD_MEP","A-24HS"],["ALAD","CEDEARS","BYMA","USD_MEP","A-24HS"],["ALUAD","ACCIONES","BYMA","USD_MEP","A-24HS"],["AMATD","CEDEARS","BYMA","USD_MEP","A-24HS"],["AMDD","CEDEARS","BYMA","USD_MEP","A-24HS"],["AMZNC","CEDEARS","BYMA","USD_CCL","A-24HS"],["AMZND","CEDEARS","BYMA","USD_MEP","A-24HS"],["AN29C","BONOS","BYMA","USD_CCL","A-24HS"],["AN29D","BONOS","BYMA","USD_MEP","A-24HS"],["ANETD","CEDEARS","BYMA","USD_MEP","A-24HS"],["ANTC","CEDEARS","BYMA","USD_CCL","A-24HS"],["AO27C","BONOS","BYMA","USD_CCL","A-24HS"],["AO27D","BONOS","BYMA","USD_MEP","A-24HS"],["AO28C","BONOS","BYMA","USD_CCL","A-24HS"],["AO28D","BONOS","BYMA","USD_MEP","A-24HS"],["AO29C","BONOS","BYMA","USD_CCL","A-24HS"],["AO29D","BONOS","BYMA","USD_MEP","A-24HS"],["ARC1D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["ARMD","CEDEARS","BYMA","USD_MEP","A-24HS"],["ASMLD","CEDEARS","BYMA","USD_MEP","A-24HS"],["ASTSD","CEDEARS","BYMA","USD_MEP","A-24HS"],["AVGOC","CEDEARS","BYMA","USD_CCL","A-24HS"],["AVGOD","CEDEARS","BYMA","USD_MEP","A-24HS"],["AXPD","CEDEARS","BYMA","USD_MEP","A-24HS"],["B.D","CEDEARS","BYMA","USD_MEP","A-24HS"],["BA.CD","CEDEARS","BYMA","USD_MEP","A-24HS"],["BA7DC","BONOS","BYMA","USD_CCL","A-24HS"],["BA7DD","BONOS","BYMA","USD_MEP","A-24HS"],["BABAD","CEDEARS","BYMA","USD_MEP","A-24HS"],["BACGD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["BACHD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["DNC5D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["DNCAD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["EAC4D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["IRCPC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["IRCPD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MGCOD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MUC","CEDEARS","BYMA","USD_CCL","A-24HS"],["MUD","CEDEARS","BYMA","USD_MEP","A-24HS"],["PLC3D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["SPYD","CEDEARS","BYMA","USD_MEP","A-24HS"],["TLCPD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["YFCJD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["YM34C","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["YM44D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["YMCYD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"]],[["A3","ACCIONES","BYMA","ARS","A-24HS"],["AAL","CEDEARS","BYMA","ARS","A-24HS"],["ADBE","CEDEARS","BYMA","ARS","A-24HS"],["AL30","BONOS","BYMA","ARS","A-24HS"],["AL35","BONOS","BYMA","ARS","A-24HS"],["AMD","CEDEARS","BYMA","ARS","A-24HS"],["ANET","CEDEARS","BYMA","ARS","A-24HS"],["AO29","BONOS","BYMA","ARS","A-24HS"],["ASML","CEDEARS","BYMA","ARS","A-24HS"],["AUSO","ACCIONES","BYMA","ARS","A-24HS"],["AVGO","CEDEARS","BYMA","ARS","A-24HS"],["B","CEDEARS","BYMA","ARS","A-24HS"],["BABA","CEDEARS","BYMA","ARS","A-24HS"],["BAK","CEDEARS","BYMA","ARS","A-24HS"],["BIDU","CEDEARS","BYMA","ARS","A-24HS"],["BPOD7","BONOS","BYMA","ARS","A-24HS"],["YMCJO","OBLIGACIONES","BYMA","ARS","A-24HS"]],[["MERV","ETFS","BYMA","ARS","A-24HS"],["MERV","ETFS","BYMA","ARS","INMEDIATA"],["VALOC","ACCIONES","BYMA","USD_CCL","A-24HS"]]]
        checks=[]
        for category,group in enumerate(focus):
            for item in group:
                k=tuple(item)
                s=k[0]
                rec=_load(_bucket(root,s)).get(s)
                row=db.execute("""select asset_received_at,settlement_received_at,rejected_at
                    from iol_catalog_receipts where ticker=? and instrument_type=? and market=? and currency=? and settlement=?""",k).fetchone()
                d=dict(sample=category,key=k,latest=[stamp(x) for x in row] if row else None,receipt=bool(rec))
                if rec:
                    when,asset=native_receipt(rec,s)
                    probe=_assessment(db,k,rec,now)
                    links=asset.get("related_symbols")
                    d.update(observed=when.isoformat(),recent=when.astimezone(TZ).date()==local.date(),
                        verdict=safe(probe["state"]),reason=safe(probe["reason"]),currency=safe(asset.get("currency")),
                        linked=isinstance(links,dict),matched=[x.upper() for x in ("ars","dollar","cable") if isinstance(links,dict) and links.get(x)==s],
                        populated=[x.upper() for x in ("ars","dollar","cable") if isinstance(links,dict) and links.get(x)])
                checks.append(d)
        return checks
    observe("venue_evidence",receipt_review)
    def measurable():
        ids=[19292,19220,19219,19218,19217,19351,19370,19376,19377,19403,19415,19424,19445,19455,19456,19457,19473]
        windows=[]
        for i in ids:
            rec=db.execute("select started_at,detail from universe_cycle_metrics where id=?",(i,)).fetchone()
            raw=rec[1]
            data=json.loads(raw[raw.index("{"):])
            eq=data["iol_capacity_cycle"]["equity_dispatch"]
            windows.append([i,stamp(rec[0]),{k:eq[k] for k in ("applied_limit","promoted_slots","funded_dispatch_limit","eligible_candidates",
              "measured_limit","reserved_slots","pinned_slots","priority_room") if type(eq.get(k)) is int},
              {safe(k):n for k,n in (eq.get("excluded_by_reason") or {}).items() if type(n) is int},[safe(z) for z in eq["reason_codes"]]])
        return windows
    observe("dispatch_receipts",measurable)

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
        measured=datetime.now(timezone.utc)
        cut=read_cut(root,as_of=measured)
        if cut.get("state")!="FAMILY_MODEL_CUT":
            from rc6_shadow_runtime.family_execution import CUT,SCHEMA
            from rc6_shadow_runtime.persistence import EvidenceFiles
            env=EvidenceFiles(root,payload_limit=4*1024**2).read(CUT) or {}
            when=datetime.now(timezone.utc)
            report["shadow_bound"]={"measured":measured.isoformat(),"observed_at":stamp(env.get("as_of")),
                   "source":env.get("source_sha")==sys.argv[1],"tree":env.get("source_tree")==sys.argv[2],
                   "schema":env.get("schema")==SCHEMA,"shadow":env.get("mode")=="SHADOW","entry_disabled":env.get("entry_authority") is False,
                   "denied":env.get("real_routes_used")==[],"at_end":when.isoformat()}
            cut=read_cut(root,as_of=when)
            if cut.get("state")!="FAMILY_MODEL_CUT":raise ValueError("FAMILY_MODEL_UNAVAILABLE")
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


    def money_markets():
        from di_caucion_cash_sweep_runtime_hf6 import configured_paper_schedule,daily_sweep_request_id,paper_sweep_enabled
        win=configured_paper_schedule(now)
        ref=daily_sweep_request_id(now)
        row=db.execute("""SELECT state,code,heartbeat_at,last_attempt_at,request_id,paper_id,real_orders_sent,routes_json
            FROM paper_caucion_cash_sweep_state WHERE id=1""").fetchone()
        assert row and row[6]==0 and json.loads(row[7])==[]
        receipt=dict(enabled=paper_sweep_enabled(),schedule={n:t.isoformat() for n,t in win.items() if isinstance(t,datetime)},
            state=safe(row[0]),code=safe(row[1]),heartbeat=stamp(row[2]),last_attempt=stamp(row[3]),
            today=ref==row[4],linked=bool(row[5]),attempts=[],book=[])
        for ts,sha,state,code,raw in db.execute("""select evaluated_at,evidence_hash,status,code,result_json
            from paper_caucion_cash_sweep_attempts where request_id=? order by evaluated_at desc limit 31""",(ref,)):
            result=json.loads(raw)
            assert hashlib.sha256(raw.encode()).hexdigest()==sha
            alloc=result.get("allocation") if isinstance(result.get("allocation"),dict) else {}
            receipt["attempts"].append(dict(at=stamp(ts),state=safe(state),code=safe(code),sha=sha,
                in_window=win["sweep_start_at"]<=datetime.fromisoformat(ts)<win["order_cutoff_at"],
                fields=sorted(k for k in result if re.fullmatch("[a-z_0-9]{1,58}",k)),
                allocation={k:safe(alloc[k]) for k in ("state","status","code","instrument_id","currency") if k in alloc},
                rejected=Counter(safe(x.get("code") or x.get("reason")) for x in result.get("rejected",[]) if type(x)==dict)))
        for inst,cc,state,amount,rate,days,basis,gross,fees,t,mat,settled,request,orig,pid in db.execute("""
           SELECT instrument_id,currency,status,principal,annual_rate_fraction,interest_days,day_count_basis,
                  gross_interest,total_fees,opened_at,maturity_at,settled_at,request_id,source,paper_id
           FROM paper_cauciones WHERE opened_at>=? OR settled_at>=? OR settled_at IS NULL ORDER BY opened_at DESC LIMIT 51""",(start,start)):
            nominal=Decimal(amount)
            expected=nominal*Decimal(rate)*Decimal(days)/Decimal(basis)
            receipt["book"].append(dict(key=safe(inst),currency=safe(cc),state=safe(state),source=safe(orig),
              opened=stamp(t),maturity=stamp(mat),settled=stamp(settled),principal=str(nominal),rate=str(Decimal(rate)),
              days=days,basis=basis,gross=str(Decimal(gross)),fees=str(Decimal(fees)),net=str(Decimal(gross)-Decimal(fees)),
              interest_within_cent=abs(expected-Decimal(gross))<=Decimal(".01"),today=request==ref,worker_link=pid==row[5]))
        return receipt
    observe("repos",money_markets)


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
