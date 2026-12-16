"""Read only the installed PAPER scenario and the session of 16 December 2026 for issue 1093."""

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
started = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert "2026-12-16T19:00"<=started.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-16T20:00"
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
    def pin_snapshot(conn, clock):
        conn.execute("BEGIN")
        row=conn.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        assert tuple(row)==("PRODUCTION_PAPER",0)
        return clock()
    now=pin_snapshot(db, lambda: datetime.now(timezone.utc))
    assert started<=now
    local=now.astimezone(TZ)
    assert local.date().isoformat()=="2026-12-16" and 19<=local.hour<20
    check=admission.paper_admission_check(now=now)
    report=dict(weekday=calendar.es_dia_habil_operativo(local.date()),spot=byma_paper_spot_phase(now),
             futures=paper_session_state(now),admission=[check.allowed,safe(check.reason),safe(check.source)])
    marker=bind_deploy(path.parent.parent,build=sys.argv[1],tree=sys.argv[2],now=now)
    assert marker["real_orders_sent"]==0
    sched=read_object(path.parent.parent/SCHEDULER_REF)
    report["scheduler"]=[stamp(sched.get("recorded_at")),len(sched.get("timers",[])),_scheduler_evidence(sched,now,marker)]
    def observe(name, fn):
        wall,cpu=time.monotonic(),time.process_time()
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
        finally:
            report.setdefault("cost_ms",{})[name]=[round((time.monotonic()-wall)*1000),round((time.process_time()-cpu)*1000)]
    report["check"]=[check.allowed,safe(check.reason),safe(check.source),
                     check.receipt_at.isoformat() if check.receipt_at else None,safe(check.t10_state)]
    # The same short read transaction pins the admission and all ledger checks.
    deadline=time.monotonic()+4
    def performance_progress():
        from contextlib import closing
        from types import SimpleNamespace
        from scripts.porota_rootless_host import read_performance_capture
        from rc6_performance.capture import BoundedCapture,REPORT_TABLES
        from rc6_performance.segments import evidence_paths
        base=Path(str(path)+".performance.sqlite")
        receipt=read_performance_capture(Path(str(base)+".latest.json"))
        assert receipt and [receipt["source_sha"],receipt["source_tree"]]==sys.argv[1:3]
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        evidence=evidence_paths(base)[-1]
        assert evidence.is_file() and not evidence.is_symlink()
        descriptor=BoundedCapture(path,SimpleNamespace(path=base),report_only=True)
        with closing(sqlite3.connect(evidence.as_uri()+"?mode=ro",uri=True,timeout=.2)) as store:
            store.execute("PRAGMA query_only=ON")
            assert store.execute("PRAGMA query_only").fetchone()==(1,)
            cursors=dict(store.execute("SELECT source_table,last_rowid FROM cursors WHERE source_key=?",(descriptor.source_key,)))
        assert evidence==evidence_paths(base)[-1]
        out={}
        for table in REPORT_TABLES:
            if table not in {"paper_fills","decision_evidence_snapshots","universe_cycle_metrics"}:continue
            high=db.execute("SELECT COALESCE(MAX(rowid),0) FROM "+table).fetchone()[0]
            cursor=cursors.get(table)
            out[table]=dict(high=high,cursor=cursor,unread=db.execute(
                "SELECT count(*) FROM (SELECT rowid FROM "+table+" WHERE rowid>? LIMIT 1001)",(cursor,)).fetchone()[0] if cursor is not None else None)
        import stat
        pointer=Path(str(base)+".latest.json")
        assert not pointer.is_symlink() and stat.S_ISREG(pointer.stat().st_mode) and pointer.stat().st_size<=1048576
        latest=json.loads(pointer.read_bytes())
        polls=(latest.get("capture") or {}).get("polls") or {}
        small={k:v for k,v in polls.items() if type(v)==int and re.fullmatch(r"[a-z_]{2,40}",k)}
        small["deadlines"]={safe(k):v for k,v in polls.get("deadlines",{}).items() if type(v)==int}
        # Never promote a historical cursor just because the worker restarted.
        from rc6_performance.report import _scanner_publication_gap
        from rc6_performance.capture import _scanner_projection
        from rc6_performance.common import canonical, digest as event_digest
        point=latest.get("scanner_source") or {}
        gate=latest.get("scanner") or {}
        idx=point.get("rowid")
        provenance=dict(id=idx,cursor=point.get("cursor"),published=stamp(latest["publication"]["observed_at"]),
                status=safe(gate.get("status")),gap=_scanner_publication_gap(point,latest["publication"]),
                recorded=safe(point.get("recorded_status")),finished=stamp(point.get("finished_at")))
        if provenance["gap"]:
            assert gate["status"]=="NO_VERIFICADO"
        table="universe_cycle_metrics"
        if type(idx)is int and 20870<idx<=out[table]["high"]:
            sqlrow=db.execute("SELECT rowid AS _rowid,* FROM universe_cycle_metrics WHERE rowid=? AND length(CAST(detail AS BLOB))<=1048576",(idx,)).fetchone()
            assert sqlrow is not None
            raw=canonical(dict(sqlrow)).encode()
            key=event_digest([descriptor.source_key,table,idx])
            with closing(sqlite3.connect(evidence.as_uri()+"?mode=ro",uri=True,timeout=.2)) as store:
                store.execute("PRAGMA query_only=ON")
                assert store.execute("PRAGMA query_only").fetchone()==(1,)
                archived=store.execute("SELECT payload_json,payload_sha256 FROM events WHERE event_key=? AND source_table=? AND source_rowid=?",(key,table,idx)).fetchone()
            assert evidence==evidence_paths(base)[-1] and archived is not None
            expected=_scanner_projection(dict(sqlrow),raw) if len(raw)>descriptor.max_payload else raw
            assert expected and archived[0].encode()==expected and hashlib.sha256(expected).hexdigest()==archived[1]
            assert point["projection"]==json.loads(expected).get("scanner_projection") and idx==point["cursor"]
            detail=sqlrow["detail"]
            rawbudget=json.loads(detail[detail.index("{"):])
            family=rawbudget.get("paper_family_scan")or{}
            assert point["finished_at"]==sqlrow["finished_at"]
            same=[family.get(k) for k in ("source_sha","source_tree")]==sys.argv[1:3]
            provenance.update(raw_sha256=hashlib.sha256(raw).hexdigest(),raw_bytes=len(raw),archived_sha256=archived[1],
                archived_bytes=len(expected),release=same,started=stamp(sqlrow["started_at"]),hash_verified=True)
            historical=[family.get(k) for k in ("source_sha","source_tree")]==["08f9a136deb51a80b087960865fd1d7a6cb4c71b","e308014261182503e5c12baf32cac50d44a2e2ee"]
            provenance["prior_release"]=historical
            if rawbudget.get("active_plan") and not provenance["gap"] and not historical:
                assert same and gate["status"]==("FEASIBLE" if rawbudget["feasible"] else "INFEASIBLE")
                assert all(rawbudget["active_plan"][k]==gate[k] for k in ("active_budget","full_catalog_budget"))
                provenance["active_plan_matches"]=True
        return dict(scanner=provenance,polls=small,status=safe(receipt["status"]),at=stamp(receipt["observed_at"]),segments=receipt["segments"],
                    rows=out,bytes=receipt["retained_bytes"])
    observe("performance_progress",performance_progress)
    def code(x):
        if isinstance(x,str) and re.fullmatch(r"[A-Za-z_0-9./$&+%()\-]{1,128}",x):return x
        return safe(x)
    def whitelist(d,fields):
        return {k:(v if type(v) in (int,bool,float) else code(v)) for k,v in d.items() if k in fields.split()}
    def tally(d):
        return {code(k):v for k,v in (d or {}).items() if type(v) in (int,bool)}
    def fund_dates():
        from types import SimpleNamespace
        from rc6_fund_paper_runtime import pending_native_observation,validate_native_lifecycle
        from rc6_fund_nav_history import nav_attempt
        from rc6_fixed_income_paper_model import reference_snapshot
        from rc6_iol_family_reference import fund_daily_read_due
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        cut=datetime.fromisoformat(sys.argv[6]) if sys.argv[6] else now
        assert cut<=now
        ref=reference_snapshot(SimpleNamespace(path=path))
        root=Path(os.environ.get("POROTA_IOL_SHADOW_ROOT",path.parent.parent/"market"))
        planned=fund_daily_read_due(root=root,db_path=str(path),now=now,pending_only=True)
        plan={k:(v if type(v) in (int,bool) else stamp(v) if k=="retry_not_before" else safe(v)) for k,v in planned.items()
              if k in ("due","status","reason","symbol","required_valuation_date","retry_interval_seconds","pending_symbol","retry_not_before","waiting_obligations")}
        def digest_of(obj):
            return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
        rows=db.execute("""SELECT lifecycle_id, instrument, state FROM paper_family_lifecycle
            WHERE family='FCI' AND (state<>'REDEEMED' OR julianday(updated_at)>=julianday(?))
            ORDER BY lifecycle_id LIMIT 65""",(cut.isoformat(),)).fetchall()
        assert len(rows)<=64
        items=[]
        prefix=[]
        active=[]
        for key,sym,st in rows:
            events=[dict(r) for r in db.execute("""SELECT * FROM paper_family_lifecycle_events
                      WHERE lifecycle_id=? ORDER BY rowid LIMIT 257""",(key,))]
            assert 0<len(events)<=256 and events[-1]["to_state"]==st
            if st!="REDEEMED":active.append((key,len(events),digest_of(events)))
            prior=[r for r in events if datetime.fromisoformat(r["occurred_at"])<=cut]
            assert prior==events[:len(prior)]
            if prior and prior[-1]["to_state"]!="REDEEMED":
                prefix.append((key,len(prior),digest_of(prior)))
            valid=validate_native_lifecycle(db,key,now)
            assert valid["entry"]["symbol"]==sym and valid["state"]==st
            opened=events[0]
            red=next((r for r in events if r['to_state']=='REDEEM_REQUESTED'),None)
            req=red or opened
            date=datetime.fromisoformat(req["occurred_at"]).astimezone(TZ).date().isoformat()
            liab=dict(instrument=sym,detail_json=opened["detail_json"],state=st,
                      opening_at=opened["occurred_at"],redemption_at=red["occurred_at"] if red else None)
            pending=pending_native_observation(liab,now,ref)
            history=ref.get("fci_nav_histories",{}).get(sym)
            read=ref.get("fci_nav_reads",{}).get(sym)
            attempt=nav_attempt(read,sym,"ARS",now,history)
            proof={k:(stamp(v) if k.endswith("_at") else safe(v)) for k,v in attempt.items()
                if k in ("nav_attempt_at","nav_attempt_valuation_date","nav_attempt_state","nav_attempt_reason","nav_attempt_provider_at")}
            if type(attempt.get("nav_attempt_preliminary_rows")) is int:
                proof["preliminary_rows"]=attempt["nav_attempt_preliminary_rows"]
            proof["nav_applied_events"]=sum(r["to_state"]=="NAV_APPLIED" for r in events)
            if isinstance(history,dict):
                try:
                    admitted=observed_history(history,sym,"ARS",now)
                    cached=history["marks"].get(date) or {}
                    conflict=cached.get("conflict_known_at")
                    known_conflict=bool(conflict and datetime.fromisoformat(conflict)<=now)
                    proof.update(history_read_at=stamp(history["last_read_at"]),mark_stored=date in history["marks"],
                        date_admitted=date in admitted,causal_conflict=known_conflict)
                    if known_conflict:assert date not in admitted
                    if date in admitted:
                        proof.update(native_time=stamp(cached.get("provider_bar_at")),known=stamp(cached.get("known_at")),
                            equivalent=cached.get("equivalent_source_rows"),discarded=cached.get("discarded_preliminary_rows"))
                except (KeyError,ValueError,TypeError) as exc:
                    proof["history_invalid"]=safe(str(exc)) or "UNVERIFIED"
            else:
                proof["no_history"]=True
            if isinstance(read,dict):
                proof["exact_day_requested"]=read.get("requested_valuation_date")==date
                proof.update(stage=safe(read.get("stage")),cause=safe(read.get("reason")),requested=safe(read.get("requested_valuation_date")))
                for label,entry in (("source",read),("rejection",read.get("nav_close_rejection")),("pending_confirmation",read.get("pending_confirmation"))):
                    if not isinstance(entry,dict):continue
                    part={k:entry[k] for k in ("bar_sha256","response_sha256") if re.fullmatch("[a-f0-9]{64}",str(entry.get(k)))}
                    part.update({k:stamp(entry[k]) for k in ("received_at","provider_bar_at","publication_floor","attempted_at") if entry.get(k)})
                    proof[label]=part
                diagnostic=read.get("normalization_diagnostic")
                if isinstance(diagnostic,dict) and valid_normalization_diagnostic(diagnostic):
                    proof["diagnostic"]=safe(diagnostic.get("specific_validation_reason"))
                    proof["schema"]=code(diagnostic.get("schema"))
                    profiles=[d.get("fund_profile") for d in diagnostic.get("bar_layout",{}).get("dates",[]) if d.get("valuation_date")==date]
                    if len(profiles)==1 and type(profiles[0]) is dict:
                        m=profiles[0]
                        evidence=whitelist(m,"non_intraday_nav_values non_intraday_post_floor_rows non_intraday_post_floor_nav_values class_id_rows distinct_class_ids settlement_term_rows distinct_settlement_terms root_interval root_finality")
                        evidence["interval_rows"]=tally(m.get("interval_rows"))
                        evidence["finality_rows"]=tally(m.get("finality_rows"))
                        proof["classification"]=evidence
                    h=diagnostic.get("response_sha256")
                    if isinstance(h,str) and re.fullmatch("[0-9a-f]{64}",h):proof["response_sha256"]=h
                    proof["declared_rows"]=diagnostic.get("declared_row_count")
                    proof["returned_rows"]=diagnostic.get("row_count")
                    dates_seen=diagnostic.get("bar_layout",{}).get("dates",[])
                    proof["shape"]=[{k:t[k] for k in ("rows","unique_source_clocks","distinct_nav_values","distinct_ohlcv_values","before_publication_rows") if type(t.get(k))is int} for t in dates_seen if t.get("valuation_date")==date]
            mark=next((json.loads(r["detail_json"])["mark"] for r in events if r["to_state"]=="NAV_APPLIED"),{})
            if mark:
                assert mark["valuation_date"]==datetime.fromisoformat(opened["occurred_at"]).astimezone(TZ).date().isoformat()
            conf=mark.get("nav_confirmation") or {}
            payouts=[r for r in events if r["to_state"]=="REDEEMED"]
            assert len(payouts)==int(st=="REDEEMED") and sum(r["to_state"]=="REDEEM_REQUESTED" for r in events)<=1
            observed_events=[dict(state=safe(r["to_state"]),at=stamp(r["occurred_at"]),amount=str(Decimal(r["amount"])),
                             review=safe((json.loads(r["detail_json"]).get("review") or {}).get("code")))
                             for r in events if datetime.fromisoformat(r["occurred_at"]).astimezone(TZ).date()==local.date()]
            items.append(dict(symbol=safe(sym),opening_at=stamp(opened['occurred_at']),events_today=observed_events,credits=len(payouts),
                principal=str(valid["paid"]),net=str(valid["realized"]) if payouts else None,state=safe(st),requested_day=safe(date),before=len(prior),after=len(events),
                before_state=safe(prior[-1]['to_state']) if prior else None,
                attempt=proof,clock=safe(pending.get("obligation_clock")),nav=safe(pending.get("obligation_nav")),
                due_date=safe(pending.get("redemption_due_date")),applied=safe(mark.get("valuation_date")),
                known=stamp(mark.get("known_at")),native_time=stamp(mark.get("provider_bar_at")),
                confirmation=safe(conf.get("match")),first=stamp(conf.get("first_received_at"))))
        inventory=ref.get("fci_nav_reads",{}) or {}
        assert len(inventory)<=5000
        hash_value=digest_of(prefix)
        return dict(snapshot_at=now.isoformat(),active_digest=digest_of(active),records=items,selected=plan,cut=cut.isoformat(),prior_liabilities=len(prefix),
                    prior_events=sum(i[1] for i in prefix),sha256=hash_value,
                    runtime_receipt_match=hash_value==sys.argv[7] if sys.argv[7] else None)
    deadline=time.monotonic()+4
    observe("fund_dates",fund_dates)
    def current_budget():
        import rc6_fund_treasury as treasury
        from rc6_fixed_income_paper_model import PROPOSAL_POLICY
        from rc6_fund_paper_runtime import validate_native_lifecycle
        from types import SimpleNamespace
        from decimal import ROUND_DOWN
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        assert treasury.enabled() and treasury.share()==Decimal("0.50")
        assert os.getenv('PAPER_FI_PROPOSAL_POLICY')==PROPOSAL_POLICY=="PRE_REVIEW_FULL_PRINCIPAL_V1"
        limits=[Decimal(os.getenv(field)) for field in ("PAPER_DAILY_SOFT_STOP_PCT","MAX_DAILY_LOSS_PCT","PAPER_RISK_PER_TRADE","PAPER_SCALPING_RISK_PER_TRADE")]
        assert limits==list(map(Decimal,("2","2.5","0.002","0.001")))
        daily=db.execute("SELECT state,baseline_equity,evaluated_at,latched_at FROM paper_daily_risk WHERE day=? AND currency='ARS'",(local.date().isoformat(),)).fetchone()
        assert daily and Decimal(daily[1])>0 and datetime.fromisoformat(daily[2])<=now
        soft=Decimal(daily[1])*limits[0]/100
        cap=soft*treasury.share()
        retained=Decimal(0);proof=[]
        for ident,symbol,st,amt,raw in db.execute("""SELECT l.lifecycle_id,l.instrument,l.state,e.amount,e.detail_json
           FROM paper_family_lifecycle AS l JOIN paper_family_lifecycle_events AS e USING(lifecycle_id)
           WHERE l.family='FCI' AND l.currency='ARS' AND l.state<>'REDEEMED' AND e.to_state='SUBSCRIBE_REQUESTED' LIMIT 33"""):
            entry=json.loads(raw)['fci_entry_v1']; assert entry['symbol']==symbol
            assert validate_native_lifecycle(db,ident,now)['state']==st
            money=-Decimal(amt);assert money>0
            retained+=money
            try:
                row=treasury.classify(symbol,entry['description'],entry['redemption_terms'],now)
                eligible=row.get("policy")==treasury.POLICY
                reason="CLASSIC_ARS_T0" if eligible else "UNKNOWN"
            except ValueError as exc:
                reason=safe(str(exc))
            proof.append(dict(symbol=safe(symbol),state=safe(st),classification=reason,principal=str(money)))
        assert len(proof)<33
        def check(amount):
            try:
                treasury.family_allocation(retained, SimpleNamespace(soft_stop_budget=soft),amount)
                return "PASSES_FAMILY_CAP_ONLY"
            except ValueError as exc:
                return safe(str(exc))
        assert check(soft)=="FCI_SHARED_RISK_RESERVE"
        return dict(state=safe(daily[0]),base=str(Decimal(daily[1])),soft=str(soft),hard=str(Decimal(daily[1])*limits[1]/100),ceiling=str(cap),
          latched=bool(daily[3]),last_mark=stamp(daily[2]),retained=str(retained),classifications=proof,one_cent=check(Decimal(".01")),
          per_trade=str(limits[2]),per_scalp=str(limits[3]),increment=str(Decimal(daily[1])*Decimal("0.005")))
    deadline=time.monotonic()+4
    observe("budget",current_budget)
    def review_clocks():
        from types import SimpleNamespace
        from rc6_fund_paper_runtime import _reference, validate_native_lifecycle, _native_mark, NATIVE_PAPER_POLICY
        from rc6_fund_nav_history import business_date
        import rc6_fund_treasury as treasury
        from bs_instrument_contracts import utc_microseconds
        assert db.execute("PRAGMA query_only").fetchone()[0]==1 and treasury.enabled()
        db.create_function("rc6_instant_us",1,utc_microseconds,deterministic=True)
        before=db.total_changes
        store=SimpleNamespace(path=path)
        ref,location,stat=_reference(store)
        desired=business_date(local.date(),-1)
        assert desired.isoformat()=="2026-12-15" and local.date().isoformat()=="2026-12-16"
        assert NATIVE_PAPER_POLICY["open_hhmm"]==NATIVE_PAPER_POLICY["settlement_hhmm"]=="10:00"
        focus=("ADBAICA","ADBARFA","ADRDOLA","CNXPOPA","CONIOLA","CONRETO","PRCPPEB")
        rows=db.execute("SELECT lifecycle_id,instrument,state FROM paper_family_lifecycle WHERE family='FCI' AND currency='ARS' AND state<>'REDEEMED' LIMIT 40").fetchall()
        output={}
        for key,sym,st in rows:
            assert safe(sym)==sym and sym not in output
            observed=validate_native_lifecycle(db,key,now)
            entry=observed["entry"]
            held=(observed.get("mark") or {}).get("valuation_date")
            info=dict(state=safe(st),booked=held)
            try:
                exact=_native_mark(ref,entry,desired,now)
                assert datetime.fromisoformat(exact["known_at"])<=now
                info.update(exact=exact["valuation_date"],known=stamp(exact["known_at"]))
            except (KeyError,ValueError,TypeError) as exc:
                info["exact_error"]=safe(str(exc))
            try:
                treasury.classify(sym,entry["description"],entry["redemption_terms"],now)
                info["mandate"]="CLASSIC"
            except ValueError as exc:
                info["mandate"]=safe(str(exc))
            # Use the actual worker receipt. No executor, connection
            # factory or order client, no writes to the attached read-only book.
            output[sym]=info
        end=location.stat(follow_symlinks=False)
        assert (end.st_dev,end.st_ino,end.st_size,end.st_mtime_ns)==(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns)
        assert before==db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        latest=db.execute("""SELECT event_at,CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END
                     FROM paper_events WHERE event_type='FCI_PAPER_TICK' ORDER BY rowid DESC LIMIT 1""").fetchone()
        tick=json.loads(latest[1]) if latest and latest[1] else {}
        return dict(last_tick=stamp(latest[0]) if latest else None,match=tick.get("release")==sys.argv[1:3],count=len(rows),
            rows=output,changes=db.total_changes,hold_reasons={safe(r.get("symbol")):safe(r.get("code")) for r in tick.get("instrument_results",[]) if r.get("symbol") in focus})
    deadline=time.monotonic()+4
    observe("review_clocks",review_clocks)
    def settlements():
        from bt_caucion_paper import pending_proceeds
        row=db.execute("""SELECT e.measured_at,e.pending_proceeds
              FROM paper_equity_by_currency e JOIN paper_equity_reconciliation x
              ON x.currency=e.currency AND x.equity_id=e.id WHERE e.currency='ARS'""").fetchone()
        clock=datetime.fromisoformat(row[0])
        assert clock<=now and db.execute("PRAGMA query_only").fetchone()[0]==1
        started=time.monotonic()
        amount=pending_proceeds(None,clock,"ARS",connection=db)
        assert amount==Decimal(row[1])
        return dict(at=stamp(row[0]),receivable=str(amount),elapsed_ms=round(1000*(time.monotonic()-started),3))
    deadline=time.monotonic()+11
    observe("settlements",settlements)
    def committed_after_roll():
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        from rc6_paper_family_lifecycle import fund_risk_snapshot
        from rc6_fund_paper_runtime import validate_native_lifecycle
        from rc6_fund_nav_history import valid_nav_confirmation
        from decimal import ROUND_HALF_UP
        from datetime import timedelta
        today=local.replace(hour=0,minute=0,second=0,microsecond=0)
        book=fund_risk_snapshot(None,"ARS",now,connection=db,redemption_start=today)
        prior=fund_risk_snapshot(None,"ARS",today,connection=db,exclusive=True)
        total_credit=prior_marks=net_paid=Decimal(0)
        payments={}
        for key,sym,payment,at in db.execute("""SELECT e.lifecycle_id,l.instrument,e.amount,e.occurred_at
            FROM paper_family_lifecycle_events e JOIN paper_family_lifecycle l USING(lifecycle_id)
            WHERE e.family='FCI' AND l.currency='ARS' AND e.to_state='REDEEMED'
            AND rc6_instant_us(e.occurred_at)>=rc6_instant_us(?) LIMIT 41""",(today.isoformat(),)):
            assert today<=datetime.fromisoformat(at)<=now and sym not in payments and len(payments)<40
            paid=validate_native_lifecycle(db,key,now)
            assert paid["state"]=="REDEEMED" and paid["paid"]+paid["realized"]==Decimal(payment)
            first=db.execute("SELECT occurred_at FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT 1",(key,)).fetchone()
            opened=validate_native_lifecycle(db,key,today-timedelta(microseconds=1)) if datetime.fromisoformat(first[0])<today else None
            start=opened["value"] if opened else paid["paid"]
            prior_marks+=start-paid["paid"]
            total_credit+=Decimal(payment)
            net_paid+=Decimal(payment)-start
            payments[safe(sym)]=dict(at=stamp(at),gross_credit=str(Decimal(payment)),prior_value=str(start),
                pnl_today=str(Decimal(payment)-start),pnl_lifetime=str(paid["realized"]))
        assert prior_marks==book["redeemed_prior_net"]
        assert net_paid==book["realized"]-prior["realized"]-prior_marks
        assert book["cash_effect"]-prior["cash_effect"]==sum((Decimal(r[0]) for r in db.execute("""
            SELECT e.amount FROM paper_family_lifecycle_events e JOIN paper_family_lifecycle l USING(lifecycle_id)
            WHERE e.family='FCI' AND l.currency='ARS' AND rc6_instant_us(e.occurred_at)>=rc6_instant_us(?)
            AND rc6_instant_us(e.occurred_at)<=rc6_instant_us(?)""",(today.isoformat(),now.isoformat()))),Decimal(0))
        row=db.execute("""SELECT e.measured_at,e.cash,e.pending_proceeds,e.equity,r.baseline_equity,r.state,r.latched_at
            FROM paper_equity_by_currency e JOIN paper_equity_reconciliation x ON x.currency=e.currency AND x.equity_id=e.id
            JOIN paper_daily_risk r ON r.currency=e.currency AND r.day=? WHERE e.currency='ARS'""",(local.date().isoformat(),)).fetchone()
        mark_time=datetime.fromisoformat(row[0])
        assert mark_time<=now and mark_time.astimezone(TZ).date()==local.date()
        balance=report.get("settlements",{})
        assert balance.get("at")==stamp(row[0]) and Decimal(balance["receivable"])==Decimal(row[2])
        delta=Decimal(row[1])-Decimal("867392.071320")
        soft=Decimal(row[4])*Decimal(os.getenv("PAPER_DAILY_SOFT_STOP_PCT"))/100 if row[4] else None
        total=Decimal(0);outside=Decimal(0);proof={}
        keys=db.execute("SELECT lifecycle_id,instrument,state FROM paper_family_lifecycle WHERE family='FCI' AND currency='ARS' AND state<>'REDEEMED' LIMIT 40").fetchall()
        assert len(keys)<40
        for ident,sym,st in keys:
            f=validate_native_lifecycle(db,ident,now)
            total+=f["paid"]
            if st not in ("NAV_MARKED","SETTLED"):continue
            if report["review_clocks"]["rows"][sym]["mandate"]=="FCI_TREASURY_CLASS_INELIGIBLE":
                outside+=f["paid"]
            if st!="NAV_MARKED":continue
            mark=f["mark"]
            assert valid_nav_confirmation(sym,"ARS",mark)
            cert=mark.get("nav_confirmation",{})
            proof[safe(sym)]=dict(day=mark["valuation_date"],known=stamp(mark["known_at"]),mode=safe(cert.get("match")),
               first=stamp(cert.get("first_received_at")),provider=stamp(mark["provider_bar_at"]))
        assert total==book["realized"]-book["cash_effect"]
        return dict(payments=payments,credits=str(total_credit),fund_cash_change=str(book["cash_effect"]-prior["cash_effect"]),
            non_fund_change_since_0918=str(delta-(book["cash_effect"]-prior["cash_effect"])),today_fund_realized=str(net_paid),
            measured_at=stamp(row[0]),cash=str(Decimal(row[1])),pending=str(Decimal(row[2])),delta_cash=str(delta),
            equity=str(Decimal(row[3])),base=str(Decimal(row[4])) if row[4] else None,nominal_soft=str(soft) if soft else None,
            current_state=safe(row[5]),latched=bool(row[6]),active_principal=str(total),outside_mandate_held=str(outside),
            exposures={k:str(v) for k,v in book.items() if isinstance(v,Decimal)},stale=book["stale"],committed=str(book["committed"]),redeeming=str(book["redeeming"]),proof=proof)
    deadline=time.monotonic()+4
    observe("after_roll",committed_after_roll)
    def deliveries():
        # No notification bodies, destinations, message IDs or keys in the receipt.
        # Read only terminal counters and the embedded public gate code.
        worker=db.execute("SELECT heartbeat_at,state,cooldown_until FROM paper_notification_worker WHERE id=1").fetchone()
        since="2026-12-15T03:00:00+00:00"
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        rows=db.execute("""SELECT created_at,state,kind,attempts,sent_at,
                   CASE WHEN message_id IS NULL OR length(message_id)=0 THEN 0 ELSE 1 END,
                   CASE WHEN state IN ('DEAD','PENDING') AND length(last_error)<=48 THEN last_error END
            FROM paper_notification_outbox WHERE julianday(created_at)>=julianday(?) AND julianday(created_at)<=julianday(?)
            ORDER BY id DESC LIMIT 4001""",(since,now.isoformat())).fetchall()
        assert len(rows)<=4000
        counts=Counter();events=Counter();errors=Counter();retries=0;unack=0
        for created,state,kind,attempts,sent,ack,error in rows:
            day=datetime.fromisoformat(created).astimezone(TZ).date().isoformat()
            counts[day+"/"+safe(state)]+=1
            events[day+"/"+safe(kind)+"/"+safe(state)]+=1
            if state=="SENT" and (not ack or not sent or not datetime.fromisoformat(created)<=datetime.fromisoformat(sent)<=now):unack+=1
            if error:errors[error if re.fullmatch(r"[A-Z_0-9]{1,44}",error) else "UNCLASSIFIED"]+=1
            retries+=int(attempts>1)
        backlog=db.execute("""SELECT state,COUNT(*),MIN(created_at),MAX(created_at)
              FROM paper_notification_outbox WHERE state IN ('PENDING','SENDING','DEAD') GROUP BY state""").fetchall()
        phases=[]
        for day in ("2026-12-15","2026-12-16"):
            row=db.execute("""SELECT created_at,state,sent_at,CASE WHEN length(body)<2048 THEN body END
                FROM paper_notification_outbox WHERE event_key=? AND kind='SESSION_PHASE'""",("session-phase:OPEN:"+day,)).fetchone()
            if not row:continue
            match=re.search(r"Admisión PAPER (GO|HOLD) · ([A-Z_0-9]{1,100}) · (\d{2}:\d{2}:\d{2} ART)\.",row[3] or "")
            phases.append(dict(day=day,created=stamp(row[0]),result=safe(row[1]),sent=stamp(row[2]),
                               gate=list(match.groups()) if match else None))
        return dict(hb=stamp(worker[0]) if worker else None,worker=safe(worker[1]) if worker else None,
            counts=counts,kinds=events,invalid_sent=unack,retries=retries,errors=errors,opening=phases,
            backlog=[(safe(s),n,stamp(f),stamp(l)) for s,n,f,l in backlog])
    deadline=time.monotonic()+2
    observe("deliveries",deliveries)
    deadline=time.monotonic()+3
    def worker_evidence():
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        item=db.execute("""SELECT event_at,CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END
                          FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                          WHERE event_type='FCI_PAPER_TICK' ORDER BY julianday(event_at) DESC,rowid DESC LIMIT 1""").fetchone()
        ticks={}
        if item:
            tick=json.loads(item[1])
            details=tick.get("instrument_results") or []
            assert tick["real_routes_used"]==[] and all(x.get("real_routes_used")==[] for x in details)
            ticks=dict(at=stamp(item[0]),evaluated=stamp(tick["evaluated_at"]),match=tick["release"]==sys.argv[1:3],
                       code=safe(tick.get("code")),classes=len(details),truncated=tick.get("truncated_instruments",0),
                       skipped=tick.get("unevaluated_instruments"),effects=Counter(safe(x.get("code")) for x in details),
                       tracked=[[safe(x["symbol"]),safe(x.get("state")),safe(x.get("code")),
                                 safe(x.get("obligation_clock")),safe(x.get("obligation_nav"))]
                         for x in details if x.get("symbol") in {"ADBARFA","ADBAICA","CONIOLA","CONRETO","CNXPOPA","ADRDOLA","PRCPPEB"}])
        worker=db.execute("SELECT heartbeat_at,state FROM candle_worker_state WHERE id=1").fetchone()
        counts=db.execute("""SELECT count(*),count(CASE WHEN julianday(bar_end) IS NULL THEN 1 END),
            count(CASE WHEN julianday(bar_end)<=julianday(?) THEN 1 END) FROM candle_dirty""",(now.isoformat(),)).fetchone()
        owned={}
        import stat
        parent=Path("/tmp/.porota-iol-collector")
        if parent.exists():
            meta=parent.lstat()
            owned["private_dir"]=(stat.S_ISDIR(meta.st_mode) and stat.S_IMODE(meta.st_mode)==0o700 and meta.st_uid==os.getuid())
            if owned["private_dir"]:
                for label in ("owner.lock","claimed"):
                    p=parent/label
                    if p.exists():
                        m=p.lstat()
                        owned[label]=(stat.S_ISREG(m.st_mode) and m.st_uid==os.getuid() and m.st_nlink==1
                                     and stat.S_IMODE(m.st_mode)==0o600 and (label!="claimed" or m.st_size==20))
        return dict(fund=ticks,candles=dict(hb=stamp(worker[0]),state=safe(worker[1]),dirty=counts[0],
                   invalid=counts[1],due=counts[2]),collector=owned)
    observe("worker_evidence",worker_evidence)
    deadline=time.monotonic()+3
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
    def contract(row):
        return [code(x) for x in row] if isinstance(row,(list,tuple)) and len(row) in (3,5) else None
    def decisions_today():
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        low=local.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
        hold=defaultdict(Counter);intents=[];fills=[];n=0
        boundary=local.replace(hour=11,minute=30,second=0,microsecond=0)
        post=defaultdict(Counter)
        for action in ("HOLD","BUY_SELL"):
            selector=("action='HOLD'" if action=="HOLD" else "action IN ('BUY','SELL')")
            idx="idx_decision_hold_session" if action=="HOLD" else "idx_paper_retrospective_intents"
            q="SELECT id,decision_key,decided_at,symbol,action,reason FROM paper_decisions INDEXED BY "+idx+" WHERE source='PRODUCTION_PAPER' AND "+selector+" AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<=julianday(?) LIMIT 25001"
            for ident,key,at,sym,side,why in db.execute(q,(low,now.isoformat())):
                parts=key.split(":",6)
                name=tuple([code(v) for v in parts[:6]]) if len(parts)>=6 and parts[1]==sym else ("UNVERIFIED",code(sym))
                if datetime.fromisoformat(at)>=boundary:
                    post[name][code(side)+"."+(safe(why) or "NO_REASON")]+=1
                if side=="HOLD":
                    hold[name][safe(why) or "NO_REASON"]+=1;n+=1
                else:
                    g=db.execute("SELECT final_result,reason FROM trade_gate_evaluations WHERE decision_key=? AND symbol=? AND evaluated_at=?",(key,sym,at)).fetchone()
                    intents.append(dict(id=ident,key=name,at=stamp(at),action=code(side),reason=safe(why),gate=code(g[0]) if g else None,veto=safe(g[1]) if g else None))
        assert n<=25000 and len(intents)<=5000
        for row in db.execute("""SELECT f.id,f.paper_id,f.filled_at,f.side,f.quantity,f.price,f.costs,f.slippage,
                 p.symbol,p.asset_class,p.settlement,p.currency,p.market,p.status,p.close_reason,p.opened_at,p.closed_at,p.net_pnl
            FROM paper_fills f JOIN paper_positions p USING(paper_id) WHERE f.source='PRODUCTION_PAPER' AND p.source=f.source
            AND julianday(filled_at)>=julianday(?) AND julianday(filled_at)<=julianday(?) ORDER BY f.id LIMIT 2001""",(low,now.isoformat())):
            a=dict(row)
            fills.append(dict(id=a["id"],ref=hashlib.sha256(str(a["paper_id"]).encode()).hexdigest()[:24],
               side=code(a["side"]),key=contract([a[k] for k in ("symbol","asset_class","settlement","currency","market")]),
               state=code(a["status"]),reason=safe(a["close_reason"]),at=stamp(a["filled_at"]),opened=stamp(a["opened_at"]),closed=stamp(a["closed_at"]),
               **{k:str(Decimal(a[k])) if a[k] is not None else None for k in ("price","costs","slippage","quantity","net_pnl")}))
        assert len(fills)<2001
        return dict(since_1130=[dict(key=k,why=why) for k,why in sorted(post.items())],
                    holds=[dict(key=k,why=why) for k,why in sorted(hold.items())],hold_count=n,intents=intents,fills=fills)
    deadline=time.monotonic()+8
    observe("decisions_today",decisions_today)
    def actual_ten():
        # Read the same trusted bytes as the runtime. Preserve only coordinates and codes.
        gate=admission.RUNTIME_V2_RECEIPT
        report={}
        def trusted(file):
            snap,raw=admission._read_gate(file,root_owned=True)
            report.update(phase=safe(snap.get("phase")),status=safe(snap.get("status")),
                date=safe(snap.get("trade_day_ar")),source_match=snap.get("candidate_sha")==sys.argv[1],historical_source=snap.get("candidate_sha")=="08f9a136deb51a80b087960865fd1d7a6cb4c71b",
                provider=safe(snap.get("market_provider")),reason=safe(snap.get("reason")),
                issued=stamp(snap.get("issued_at_ar")))
            return snap,raw
        try:
            verdict,h,point=admission._iol_t10_state(gate,trusted,now=local,candidate=sys.argv[1])
            report.update(classification=safe(verdict),sha256=h,issued=point.isoformat() if point else None)
        except (ValueError,KeyError,OSError,TypeError) as exc:
            report.update(classification="UNVERIFIED",proof_error=safe(str(exc)))
        report.update(in_window=bool(admission._iol_live_session(local)),admission_allowed=check.allowed,
                    admission_reason=safe(check.reason),authority=safe(check.source))
        return report
    observe("gate_ten",actual_ten)
    def caucion_proof():
        from types import SimpleNamespace
        from decimal import ROUND_CEILING
        from bs_instrument_contracts import aware_datetime as dt
        import di_caucion_cash_sweep_runtime_hf6 as sweep
        from bt_caucion_paper import CaucionBook,paper_caucion_economic_projection,caucion_cash_amounts,automatic_liquidity_cap
        from rc6_cauciones_contract import COLOCADORA_OPEN,COLOCADORA_CLOSE,is_same_day_concertation_window
        from rc6_caucion_repo_book import _native_reference_offers,MAX_BOOK_AGE_SECONDS
        from rc6_fixed_income_paper_model import reference_snapshot
        from rc6_caucion_horizon import reference_deadline
        assert db.in_transaction and db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        day=local.date()
        assert day.isoformat()=="2026-12-16"
        D=Decimal
        def tag(x):
            if x is None:return None
            return x if re.fullmatch("[A-Z][A-Z_0-9]{1,95}",str(x)) else "UNVERIFIED_CODE"
        def num(x):
            n=D(str(x))
            assert n.is_finite() and abs(n.adjusted())<=32 and len(str(n))<=64
            return str(n)
        s=sweep.configured_paper_schedule(now)
        first=s["liquidity_deadline"]
        last=reference_deadline(day)
        active=s["sweep_start_at"]<=now<s["order_cutoff_at"]
        hb,state,why,attempt,orders,routes=db.execute("""SELECT heartbeat_at,state,code,last_attempt_at,real_orders_sent,routes_json
            FROM paper_caucion_cash_sweep_state WHERE id=1""").fetchone()
        assert dt(hb)<=now and orders==0 and json.loads(routes)==[]
        ttl=min(MAX_BOOK_AGE_SECONDS,int(os.getenv("PAPER_CAUCION_QUOTE_MAX_AGE_SECONDS","90")))
        out=dict(asof=now.isoformat(),entry_authority=False,real_orders_sent=0,sweep=sweep.paper_sweep_enabled(),
            interval=max(15,int(os.getenv("PAPER_CAUCION_SWEEP_INTERVAL_SECONDS","30"))),currency="ARS",participation="0.10",
            session=[COLOCADORA_OPEN.isoformat(),COLOCADORA_CLOSE.isoformat()],market=is_same_day_concertation_window(now),
            schedule={k:v.isoformat() for k,v in s.items() if isinstance(v,datetime)},last_due=last.isoformat(),
            in_window=active,hb=stamp(hb),age_s=round((now-dt(hb)).total_seconds(),2),worker=tag(state),reason=tag(why),
            last_attempt=stamp(attempt),attempts=[],positions=[],books=[],terms=[])
        req=sweep.daily_sweep_request_id(now)
        rows=db.execute("""SELECT evaluated_at,status,code,evidence_hash,
            CASE WHEN length(CAST(result_json AS BLOB))<=65536 THEN result_json END
            FROM paper_caucion_cash_sweep_attempts WHERE request_id=? AND rowid>coalesce(
            (SELECT max(rowid)-256 FROM paper_caucion_cash_sweep_attempts),0) ORDER BY rowid DESC LIMIT 33""",(req,)).fetchall()
        out.update(attempt_tail=256,truncated=len(rows)>32)
        for t,status,c,h,j in rows[:32]:
            assert dt(t).astimezone(TZ).date()==day and dt(t)<=now and hashlib.sha256(j.encode()).hexdigest()==h
            d=json.loads(j);p=d.get("plan") or {}
            assert d["status"]==status and d["code"]==c
            out["attempts"].append(dict(at=stamp(t),status=tag(status),code=tag(c),
                rejects=[tag(k) for k in d.get("offer_rejections",[])[:8]],
                plan={k:num(p[k]) for k in ("required_reserve","sweep_budget","principal","net_profit") if p.get(k) is not None}))
        alloc=db.execute("SELECT evaluated_at,paper_id IS NOT NULL FROM paper_caucion_allocations WHERE request_id=?",(req,)).fetchone()
        out["allocation"]=[stamp(alloc[0]),bool(alloc[1])] if alloc else None
        repos=db.execute("SELECT * FROM paper_cauciones LIMIT 129").fetchall()
        assert len(repos)<=128
        states=Counter()
        for p in paper_caucion_economic_projection(db,repos,as_of=now) if repos else []:
            status=CaucionBook.state_at(p,now)
            states[tag(status)]+=1
            if status=="MATURED" and ("last_paid" not in out or dt(p["settled_at"])>dt(out["last_paid"])):
                out["last_paid"]=stamp(p["settled_at"])
            if status!="OPEN" and not (p["settled_at"] and dt(p["settled_at"]).astimezone(TZ).date()==day):continue
            debit,net=caucion_cash_amounts(D(p["principal"]),D(p["gross_interest"]),D(p["total_fees"]),p["fee_payment"])
            out["positions"].append(dict(unit=tag(p["currency"]),days=p["interest_days"],status=tag(status),
                opened=stamp(p["opened_at"]),due=stamp(p["maturity_at"]),paid=stamp(p["settled_at"]),
                debit=num(debit),net=num(net),credit=num(debit+net) if status=="MATURED" else None))
        out["ledger"]=states
        t,cash,pending=db.execute("""SELECT measured_at,cash,pending_proceeds FROM paper_equity_by_currency e JOIN
            paper_equity_reconciliation r ON r.currency=e.currency AND r.equity_id=e.id WHERE e.currency='ARS'""").fetchone()
        assert dt(t)<=now
        from porota_mode_manager import PAPER_DEFAULTS
        work=(D(os.getenv("PAPER_INITIAL_CAPITAL_ARS",PAPER_DEFAULTS["PAPER_INITIAL_CAPITAL_ARS"]))*D(os.getenv("PAPER_MAX_TOTAL_EXPOSURE_PCT",PAPER_DEFAULTS["PAPER_MAX_TOTAL_EXPOSURE_PCT"]))).quantize(D(".01"),rounding=ROUND_CEILING)
        assert not db.execute("SELECT 1 FROM paper_family_lifecycle LIMIT 1 OFFSET 512").fetchone()
        assert not db.execute("SELECT 1 FROM paper_family_lifecycle_events LIMIT 1 OFFSET 2048").fetchone()
        snap=sweep.obligation_snapshot_from_ledger(None,observed_at=now,liquidity_deadline=first,connection=db)
        def capacity(due):
            if not snap.complete or due>last:return None
            reserve=sweep.required_reserve(snap,currency="ARS",liquidity_deadline=max(first,due))
            floor=work if due>first else D(0)
            return dict(obligations=num(reserve),floor=num(floor),free=num(max(0,D(cash)-reserve-floor)))
        out.update(cash_at=stamp(t),cash_ars=num(cash),pending_excluded=num(pending),obligations_complete=snap.complete,
            by_due={},ttl=ttl,provider_clock_verified=False)
        due=first
        for i in range(3):
            out["by_due"][due.isoformat()]=capacity(due)
            if i<2:due=sweep.paper_schedule(due)["liquidity_deadline"]
        store=SimpleNamespace(path=path)
        file=Path(os.getenv("POROTA_IOL_SHADOW_ROOT",str(path.parent.parent/"market")))/"iol_family_reference_latest.json"
        if not file.exists():return dict(out,reference="IOL_REPO_REFERENCE_MISSING")
        def version():
            m=file.stat()
            return m.st_dev,m.st_ino,m.st_mtime_ns,m.st_size
        prior=version()
        ref=reference_snapshot(store)
        offers,holds=_native_reference_offers(store,db,now)
        if prior!=version():return dict(out,reference="CHANGED_DURING_READ")
        assert ref.get("source")=="IOL_REST" and ref.get("schema")=="rc6-iol-family-reference-v1"
        audit=ref.get("caucion_observations",{}).get("ARS") or {}
        rates=ref.get("cauciones",{}).get("ARS",[])
        terms=audit.get("terms",[])
        if any(dt(v)>now for v in ([a.get("checked_at") for a in terms]+[r["received_at"] for r in rates]+[audit.get("cycle_at")]) if v):
            return dict(out,reference="PUBLISHED_AFTER_CUT")
        out.update(reference=tag(ref.get("section_states",{}).get("caucion:ARS")),
            section=stamp(ref.get("section_observed_at",{}).get("caucion:ARS")),cycle=stamp(audit.get("cycle_at")),
            failure=tag(audit.get("failure")),holds=[tag(e) for e in holds],qualified=len(offers))
        assert len(rates)<=32 and len(terms)<=32
        for a in terms:
            days=a["term_days"]
            assert type(days) is int and 1<=days<=90
            out["terms"].append(dict(days=days,checked=stamp(a.get("checked_at")),status=tag(a.get("status")),
                gate=tag(a.get("book_reason")),read=tag(a.get("read_reason")),resolution=tag(a.get("first_level_resolution")),
                bid=a.get("bid") is True,ask=a.get("ask") is True))
        verified=sweep.fee_authorized_offers(offers)
        for r in rates:
            days=r["term_days"]
            assert type(days) is int and 1<=days<=90
            seen=dt(r["received_at"])
            item=dict(days=days,received=seen.isoformat(),age=round((now-seen).total_seconds(),2),same_day=seen.astimezone(TZ).date()==day,
                      size=num(r["available_amount"]),rate=num(r["tna"]),minimum=num(r["minimum_amount"]),qualified=False)
            out["books"].append(item)
            if not item["same_day"] or (now-seen).total_seconds()>ttl:
                item["timing"]="STALE"
                continue
            for o in verified:
                if o.interest_days!=days:continue
                limit=automatic_liquidity_cap(o,D(".10"))
                budget=capacity(dt(o.maturity_at))
                item.update(qualified=True,key=[o.instrument_id,"CAUCIONES","BYMA","ARS","INMEDIATA"],due=stamp(o.maturity_at),cap=num(limit))
                if budget:
                    amount=min(limit,D(budget["free"]))//o.principal_step*o.principal_step
                    item.update(sensitivity_ars=num(amount),meets_minimum=amount>=o.minimum_principal)
                    if amount>=o.minimum_principal:item["modeled_net"]=num(o.economics(amount)[2])
        assert db.total_changes==0 and len(json.dumps(out,allow_nan=False))<99000
        return out
    deadline=time.monotonic()+3
    observe("caucion_proof",caucion_proof)

    def incidents():
        from rc6_operational_alerts import _CAUSES, IOL_AUTH, IOL_MARKET
        labels=defaultdict(set)
        labels["Sesión o conexión sin verificar."].add("IOL_AUTH_OR_LINK_UNVERIFIED")
        labels["El ciclo no obtuvo cotizaciones útiles."].add("IOL_NO_USEFUL_QUOTES")
        for code,text in _CAUSES.items():
            labels[text].add(code.removesuffix("_HOLD"))
        rows=db.execute("""SELECT kind,event_key,created_at,state,sent_at,
                CASE WHEN length(CAST(body AS BLOB))<=3072 THEN body END
            FROM paper_notification_outbox WHERE kind IN ('OPERATIONAL_HEALTH_RED','OPERATIONAL_HEALTH_RECOVERY')
            AND julianday(created_at)>=julianday('2026-12-16T03:00:00+00:00')
            AND julianday(created_at)<=julianday(?) ORDER BY id LIMIT 513""",(now.isoformat(),)).fetchall()
        assert len(rows)<513
        pairs={};standalone=Counter();delays=[]
        for kind,key,created,delivery,sent,body in rows:
            parts=key.split(":")
            if len(parts)!=4 or parts[0]!="operational-health" or parts[1] not in (IOL_MARKET,IOL_AUTH):
                standalone[safe(kind)]+=1
                continue
            category={"OPERATIONAL_HEALTH_RED":"BAD","OPERATIONAL_HEALTH_RECOVERY":"GOOD"}[kind]
            assert parts[2]==category
            event=pairs.setdefault((parts[1],parts[3]),{"component":parts[1]})
            assert category not in event
            event[category]=stamp(created)
            event[category+"_delivery"]=safe(delivery)
            if sent:
                delays.append((datetime.fromisoformat(sent)-datetime.fromisoformat(created)).total_seconds())
            if category=="BAD":
                codes=set()
                for text,causes in labels.items():
                    if text in (body or ""):codes.update(causes)
                event["causes"]=sorted(safe(x) for x in codes) if codes else ["NO_VERIFICADO"]
        for item in pairs.values():
            if "BAD" in item and "GOOD" in item:
                item["seconds"]=round((datetime.fromisoformat(item["GOOD"])-datetime.fromisoformat(item["BAD"])).total_seconds(),3)
        current=db.execute("SELECT incident_key IS NOT NULL,checked_at FROM paper_iol_health_incident WHERE id=1").fetchone()
        return dict(pairs=list(pairs.values()),other=standalone,read=len(rows),delay_max=round(max(delays),3) if delays else None,
            open_incident=bool(current[0]) if current else None,health_at=stamp(current[1]) if current else None)
    deadline=time.monotonic()+2
    observe("incidents",incidents)
    def postclose_evidence():
        from rc6_validation_projection import COMPACT_NAME, snapshot_path
        import stat
        assert db.in_transaction and db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        def mark(s):return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns
        def publisher(f):
            if not f.exists():return dict(state="ABSENT")
            a=f.lstat()
            assert stat.S_ISREG(a.st_mode) and a.st_nlink==1 and 0<a.st_size<16*1024**2
            buf=f.read_bytes()
            p=json.loads(buf)
            release=p.get("release") or {}
            assert len(buf)==a.st_size and mark(f.lstat())==mark(a)
            rows={}
            def facts(v):
                fields="state status reason evidence_status evidence_state status_code freshness evidence_grade currentness evidence_level coverage_state source scope obligated verified observed target expected blocked blockers ready count missing stale total".split()
                return {k:(u if type(u) in (bool,int) else code(u)) for k,u in v.items() if k in fields and type(u) in (str,bool,int)}
            for k,row in (p.get("milestones")or{}).items():
                if not re.fullmatch("M(?:[0-9]|1[01])",k):continue
                meta=row.get("context_evidence") or {}
                rows[k]=dict(**facts(row),evidence={code(n):facts(d) for n,d in meta.items() if isinstance(d,dict) and facts(d)})
            return dict(state="PUBLISHED",kind=code(p.get("audit_kind")),ledger=code(p.get("ledger_status")),
                asof=stamp(p.get("generated_at")),sha256=hashlib.sha256(buf).hexdigest(),marker=release.get("candidate_sha")==sys.argv[1],
                orders=code(p.get("real_money_state")),rows=rows)
        f=snapshot_path()
        out=dict(campaign=publisher(f),worker=publisher(f.with_name(COMPACT_NAME)))
        try:
            rp=receipt_path(path)
            a=rp.lstat()
            receipt=read_receipt(path,now)
            wire=_read(rp)
            assert receipt["receipt_sha256"]==wire["receipt_sha256"] and mark(rp.lstat())==mark(a)
            ent=wire["entries"]
            data=[]
            for k,v in sorted(wire["targets"].items()):
                t=ent.get(k) or {}
                e=t.get("capture") or {}
                data.append([code(v["symbol"]),code(v["market"]),v["required"],bool(e),
                    code(t.get("reason")),code(t.get("status")),stamp(t.get("first_known_at")),code(t.get("capture_sha256"))])
            assert len(data)<30001
            out["eod"]=dict(day=code(receipt["session"]),known=stamp(receipt["known_at"]),last_success=stamp(receipt.get("source_success_at")),
                current_build=receipt["source_sha"]==sys.argv[1],scope=code(receipt.get("obligatory_scope")),
                hash=code(receipt["receipt_sha256"]),status=code(receipt.get("coverage_state")),
                additional_status=code(receipt.get("reference_coverage_state")),required=receipt["required_native_series"],
                verified=receipt["verified_native_series"],extra=receipt["reference_required_native_series"],
                extra_verified=receipt["reference_verified_native_series"],truncated=receipt.get("reference_catalog_truncated"),
                required_rows=[x for x in data if x[2]][:500],references=[x for x in data if not x[2]][:160],
                authority=receipt["paper_entry_authority"])
        except (OSError,ValueError,KeyError,AssertionError,TypeError) as ex:
            import traceback
            where=traceback.extract_tb(ex.__traceback__)[-6:]
            out["eod"]=dict(status="NO_VERIFICADO",kind=type(ex).__name__,at=[[code(x.name),x.lineno] for x in where],reason=code(str(ex)) if re.fullmatch(r"IOL_EOD_[A-Z_]+",str(ex)) else None)
        return out
    deadline=time.monotonic()+7
    observe("postclose_evidence",postclose_evidence)
    def home_reference():
        assert db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0]==1 and db.total_changes==0
        asof=now.isoformat()
        low=local.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
        a=report["after_roll"]
        dt,cash,exposure,equity=db.execute("""SELECT measured_at,cash,exposure,equity
            FROM paper_equity_by_currency WHERE currency='ARS' ORDER BY id DESC LIMIT 1""").fetchone()
        assert stamp(dt)==a["measured_at"] and Decimal(cash)==Decimal(a["cash"]) and Decimal(equity)==Decimal(a["equity"])
        assert datetime.fromisoformat(dt)<=now
        opened=db.execute("""SELECT count(*) FROM paper_positions WHERE status='OPEN' AND source='PRODUCTION_PAPER'""").fetchone()[0]
        data=defaultdict(list)
        for cur,asset,version,pnl,fee1,fee2 in db.execute("""SELECT currency,asset_class,strategy_version,net_pnl,entry_cost,exit_cost
          FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='CLOSED'
          AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<=julianday(?) LIMIT 101""",(low,asof)):
            assert cur=="ARS" and version and len(version)<128 and len(asset)<40
            value,cost=Decimal(pnl),Decimal(fee1)+Decimal(fee2)
            assert value.is_finite() and cost.is_finite() and cost>=0
            data[asset,hashlib.sha256(version.encode()).hexdigest()].append((value,cost))
        results=[dict(strategy=h,family=safe(f),n=len(rows),net=str(sum(x for x,y in rows)),fees=str(sum(y for x,y in rows)))
                 for (f,h),rows in sorted(data.items())]
        fills=report["decisions_today"]["fills"]
        sales=[v for v in fills if v["side"]=="SELL_SIMULATED"]
        assert len(data)<=10 and sum(z["n"] for z in results)==len(sales)==39 and len(fills)==78
        assert sum(Decimal(r["net"]) for r in results)==sum(Decimal(v["net_pnl"]) for v in sales)
        assert sum(Decimal(r["fees"]) for r in results)==sum(Decimal(v["costs"]) for v in fills)
        funds=[]
        book=[]
        for op in ("<>","="):
            records=db.execute("""SELECT instrument,state,lifecycle_id,ledger_total FROM paper_family_lifecycle WHERE family='FCI'
                AND state"""+op+"""'REDEEMED' AND rc6_instant_us(updated_at)<=rc6_instant_us(?)
                ORDER BY rc6_instant_us(updated_at) DESC,lifecycle_id LIMIT 21""",(asof,)).fetchall()
            assert len(records)<=(10 if op=="<>" else 20)
            funds.extend([[safe(x),safe(s)] for x,s,*_ in records[:10]])
            for sym,state,key,total in records:
                parts=db.execute("""SELECT to_state,amount,occurred_at FROM paper_family_lifecycle_events WHERE lifecycle_id=?
                    AND family='FCI' AND rc6_instant_us(occurred_at)<=rc6_instant_us(?) ORDER BY rowid LIMIT 21""",(key,asof)).fetchall()
                assert 0<len(parts)<=20 and parts[0][0]=="SUBSCRIBE_REQUESTED" and parts[-1][0]==state
                amounts=[Decimal(x[1]) for x in parts]
                assert all(v.is_finite() for v in amounts) and sum(amounts)==Decimal(total) and amounts[0]<0
                closed=state=="REDEEMED"
                assert all(v==0 for v in (amounts[1:-1] if closed else amounts[1:]))
                assert sum(x[0]=="REDEEMED" for x in parts)==int(closed)
                book.append(dict(symbol=safe(sym),state=safe(state),principal=str(-amounts[0]),opened=stamp(parts[0][2]),
                        realized=str(sum(amounts)) if closed else None,credit=str(amounts[-1]) if closed else None,
                        credited=stamp(parts[-1][2]) if closed else None))
        counts=report["exposure_now"]["by_fund_state"]
        totals=[sum(v for k,v in counts.items() if k!="REDEEMED"),counts.get("REDEEMED",0)]
        assert sum(min(k,10) for k in totals)==len(funds) and sum(totals)==len(book)
        assert db.total_changes==0
        return dict(balances={"cash":str(cash),"equity":str(equity),"exposure":str(exposure)},open=opened,
                    results=results,funds=funds,book=book,totals=totals,entry_authority=False)
    deadline=time.monotonic()+4
    observe("home_reference",home_reference)
    def classify_eod():
        import rc6_iol_daily_eod as day
        import stat
        def mark(s):return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns
        rp=receipt_path(path)
        a=rp.lstat()
        assert stat.S_ISREG(a.st_mode) and a.st_nlink==1 and 0<a.st_size<=day.FILE_LIMIT
        root=_read(rp)
        loaded=datetime.now(timezone.utc)
        witness=datetime.fromisoformat(root["known_at"])
        ds,targets,_,_=day._cohort(path,root["session"])
        required=lambda m:{k:v for k,v in m.items() if v.get("required") is True}
        gates=dict(schema=root.get("schema")==day.SCHEMA,scope=root.get("scope")==day.SCOPE,
            query=root.get("query_policy")==day.EOD_QUERY_POLICY,source=root.get("source")=="IOL_REST",
            dataset=root.get("paper_dataset_id")==ds,settlement=root.get("settlement")=="UNREPORTED",
            authority=all(root.get(k) is False for k in ("density_authority","all_families_approved","paper_entry_authority")),
            digest=day.digest({k:v for k,v in root.items() if k!="receipt_sha256"})==root["receipt_sha256"],
            cohort=root["source_cohort_sha256"]==day.digest(root["targets"]),
            required=required(root["targets"])==required(targets),source_sha=root.get("source_sha")==sys.argv[1],
            before_sql=witness<=now,before_read=witness<=loaded)
        tested=datetime.now(timezone.utc)
        try:
            validated=read_receipt(path,tested)
            statecode="VERIFIED" if validated["receipt_sha256"]==root["receipt_sha256"] else "CHANGED"
        except ValueError as exc:statecode=code(str(exc)) if re.fullmatch(r"IOL_EOD_[A-Z_]+",str(exc)) else "VALUE_ERROR"
        same=mark(rp.lstat())==mark(a)
        return dict(asof=now.isoformat(),known=witness.isoformat(),loaded=loaded.isoformat(),tested=tested.isoformat(),
            same=same,verdict=statecode,receipthash=code(root["receipt_sha256"]),targets_hash=code(root["source_cohort_sha256"]),
            gates=gates,totals=whitelist(root,"verified_native_series required_native_series reference_verified_native_series reference_required_native_series"),
            reasons=tally(root.get("reference_reason_counts")),missing=[[code(row["symbol"]),code(row["market"]),row["required"],code((root["entries"].get(k) or {}).get("reason"))] for k,row in root["targets"].items() if not ((root["entries"].get(k) or {}).get("capture") or {}).get("bar")][:100])
    deadline=time.monotonic()+8
    observe("classify_eod",classify_eod)
    def post_sources():
        import stat
        from cg_paper_workspace import artifact_root
        from rc6_snapshot import OUTPUT
        from rc6_postclose_review import OUTPUT as REVIEW
        from rc6_decision_evidence_report import output_path, LEARNING_PRODUCERS, COUNTERFACTUAL_NAME
        from rc6_postclose_source_contract import postclose_eod_receipt
        assert db.in_transaction and db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        parent=artifact_root(path)
        fields="phase state reason schema_version mode status real_orders_sent decision_count read_only paper_safety_status postclose_report_status postclose_report_reason projection_status projection_reason source_error_code learning_production_state session session_date required_native_series verified_native_series coverage_state source source_sha source_detail_sha256 source_cohort_sha256 required_native_sha256 decisions_total inspected decisions auxiliary revision reconciliation_error"
        def meta(x):
            if type(x)!=dict:return {}
            r=whitelist({k:v for k,v in x.items() if type(v) in (str,int,bool)},fields)
            for k in ("generated_at","known_at","completed_at","source_success_at","last_success_at","as_of"):
                if type(x.get(k))==str:r[k]=stamp(x[k])
            for k in ("urgent_alerts","findings","issues","postclose_paper_safety_findings"):
                if type(x.get(k))==list:r[k]=[safe(v) for v in x[k][:12]]
            for k in ("operations","decisions","records"):
                if type(x.get(k))==list:r["n_"+k]=len(x[k])
            for k in ("counts","coverage"):
                if type(x.get(k))==dict:r[k]=tally(x[k])
            return r
        def info(f):
            import os
            if f.is_symlink():return dict(error="SYMLINK")
            if not f.is_file():return dict(error="ABSENT")
            if not any(f.resolve().is_relative_to(z.resolve()) for z in (path.parent,Path("data/paper_v17"))):return dict(error="ROOT")
            def mark(s):return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns
            a=f.lstat()
            if not (stat.S_ISREG(a.st_mode) and a.st_nlink==1 and 0<a.st_size<32*1024**2):return dict(error="FILE",bytes=a.st_size)
            b=f.read_bytes()
            if len(b)!=a.st_size or mark(f.lstat())!=mark(a):return dict(error="REPLACED")
            try:q=json.loads(b)
            except (ValueError,UnicodeError):return dict(error="JSON")
            return dict(bytes=a.st_size,sha256=hashlib.sha256(b).hexdigest(),mtime=datetime.fromtimestamp(a.st_mtime,timezone.utc).isoformat(),
                summary=meta(q),steps={k:meta(q[k]) for k in (*LEARNING_PRODUCERS,"postclose_eod_source","aggregate") if k in q})
        dst=output_path()
        checks={"snapshot":OUTPUT,"review":REVIEW,"decision":dst,"alternatives":parent/"reports"/COUNTERFACTUAL_NAME,
                "paper":parent/"reports"/"rc6_paper_retrospective_latest.json","scalp":parent/"reports"/"scalping_retrospective_latest.json"}
        result={k:info(f) for k,f in checks.items()}
        try:result["latest"]=meta(postclose_eod_receipt(now,db_path=path))
        except Exception as exc:result["latest"]=dict(error=type(exc).__name__)
        assert db.total_changes==0
        return result
    deadline=time.monotonic()+8
    observe("post_sources",post_sources)
    def recovery_check():
        from hashlib import sha256
        import json
        import os
        from pathlib import Path
        import re
        import sqlite3
        import stat
        import tempfile

        from cg_paper_workspace import artifact_root, checked_path, database_path, identity_from_connection
        from rc6_postclose_source_contract import ART, verified_current_source
        from rc6_postclose_review import verified_snapshot_paper_safety
        from rc6_scheduler_snapshot import instant
        from scripts.rc6_source_cycle_dispatch import phase_status, postclose_window


        def require(ok):
            if not ok:
                raise ValueError("CAMPAIGN_RECOVERY_UNVERIFIED")


        def inputs(db):
            import rc6_snapshot as snapshot
            import rc6_decision_evidence_report as decisions
            import rc6_postclose_review as review
            return {"snapshot": snapshot.OUTPUT, "review": review.OUTPUT, "decision": decisions.output_path(),
                    "alternatives": artifact_root(db) / "reports" / decisions.COUNTERFACTUAL_NAME}


        def read_files(files, db):
            result = {}
            for name, path in files.items():
                path = checked_path(path)
                require(path.resolve().is_relative_to(db.parent.resolve()))
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
                    before = os.fstat(handle.fileno())
                    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 < before.st_size <= 32*1024**2)
                    raw = handle.read(before.st_size + 1)
                    after = path.lstat()
                    require(len(raw) == before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
                            and os.path.samestat(before, after))
                    result[name] = raw
            return result


        def fingerprint(files):
            return sha256(json.dumps({k: sha256(v).hexdigest() for k, v in files.items()},
                                     separators=(",", ":"), sort_keys=True).encode()).hexdigest()


        def validate(files, now, dataset, *, release=None, failed=None):
            """Bind the original joint digest, the actual cut and the distinct replay."""
            docs = {k: json.loads(v) for k, v in files.items()}
            require(all(type(x) is dict for x in docs.values()))
            snap, review, decision, alt = (docs[k] for k in ("snapshot","review","decision","alternatives"))
            clocks = [instant(x.get("generated_at")) for x in (snap, review, decision)]
            day = now.astimezone(ART).date()
            start, end = postclose_window(day)
            require(all(clocks) and start <= clocks[0] <= clocks[2] <= now
                    and clocks[0].replace(microsecond=0) <= clocks[1] <= clocks[2]
                    and review.get("source_snapshot_generated_at") == snap.get("generated_at")
                    and now >= end and phase_status(start, "postclose_snapshot")[0])
            require(snap.get("phase") == "postclose" and verified_snapshot_paper_safety(snap)
                    and snap.get("status") == review.get("status") == "VERIFIED"
                    and review.get("real_orders_authorized") is False and review.get("read_only") is True and decision.get("read_only") is True
                    and decision.get("real_orders_authorized") is False and alt.get("real_orders_authorized") is False
                    and decision.get("generated_at") == alt.get("generated_at")
                    and decision.get("postclose_eod_source") == alt.get("postclose_eod_source")
                    and decision.get("postclose_report_status") == alt.get("postclose_report_status")
                    and decision.get("postclose_paper_safety_findings", []) == [])
            native = snap.get("postclose_eod_source")
            require(isinstance(native, dict) and native.get("source") == "IOL_REST"
                    and native.get("paper_dataset_id") == dataset and native == review.get("postclose_eod_source")
                    and verified_current_source(native, clocks[0]))
            if failed is not None:
                require(fingerprint(files) == failed and clocks[2] < end
                        and decision.get("learning_production_state") == "BLOCKED"
                        and decision.get("scalping") == {"state":"BLOCKED","reason":"SCALPING_RETROSPECTIVE_TIME_BUDGET"})
            return clocks[2].isoformat()
        raw=read_files(inputs(path),path)
        archived=validate(raw,now,identity_from_connection(db)["dataset_id"],failed="87dc45a1a13bb9fcbffb6fa55223d800ffa2e122e415ad541da9589581232779")
        assert db.in_transaction and db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        return dict(state="ARCHIVABLE",at=archived,hash=fingerprint(raw),files=len(raw))
    deadline=time.monotonic()+8
    observe("recovery_check",recovery_check)
    def rollover():
        assert local.date().isoformat()=="2026-12-16" and 19<=local.hour<20
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        rows=db.execute("""SELECT state,baseline_equity,evaluated_at,latched_at FROM paper_daily_risk
            WHERE day=? AND currency='ARS' LIMIT 2""",(local.date().isoformat(),)).fetchall()
        assert len(rows)<=1
        balances=db.execute("""SELECT e.measured_at,e.cash,e.pending_proceeds FROM paper_equity_by_currency e
              JOIN paper_equity_reconciliation r ON r.currency=e.currency AND r.equity_id=e.id
              WHERE e.currency='ARS' LIMIT 2""").fetchall()
        assert len(balances)==1 and datetime.fromisoformat(balances[0][0])<=now
        at,cash,waiting=balances[0]
        origin="2026-12-16T03:00:00+00:00"
        events=db.execute("""SELECT to_state,COUNT(*) FROM paper_family_lifecycle_events
              WHERE family='FCI' AND julianday(occurred_at)>=julianday(?) GROUP BY to_state LIMIT 32""",(origin,)).fetchall()
        assert len(events)<32
        return dict(current_day=local.date().isoformat(),daily_rows=len(rows),daily_state=safe(rows[0][0]) if rows else None,
            asof=stamp(at),cash_at_0918_matches=Decimal(cash)==Decimal("867392.071320"),
            pending_at_0918_matches=Decimal(waiting)==Decimal("24707.002560"),
            events={safe(k):n for k,n in events})
    deadline=time.monotonic()+3
    observe("rollover",rollover)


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


def unique_journal(*batches):
    # journalctl may serialize the same row in a different key order across
    # the per-unit and multi-unit queries. Keep distinct journal cursors.
    seen=set()
    for batch in batches:
        for raw in batch.splitlines():
            try:
                event=json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event,dict):
                continue
            cursor=event.get("__CURSOR")
            identity=("cursor",cursor) if isinstance(cursor,str) and cursor else ("row",json.dumps(event,sort_keys=True))
            if identity not in seen:
                seen.add(identity)
                yield event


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
        keys="Id LoadState ActiveState SubState Result LastTriggerUSec LastTriggerUSecMonotonic NextElapseUSecRealtime NextElapseUSecMonotonic ExecMainStartTimestamp ExecMainExitTimestamp ExecMainStatus CPUUsageNSec MemoryPeak MemoryCurrent MemorySwapPeak MemoryAvailable EffectiveMemoryMax"
        r=run(["/usr/bin/systemctl","show","--no-pager","--property="+keys.replace(" ",","),*timed])
        report["systemctl"]=r.returncode
        report["units"]={}
        for block in r.stdout.strip().split("\n\n"):
            v=dict(l.split("=",1) for l in block.splitlines() if "=" in l)
            if v.get("Id") in timed:report["units"][v["Id"]]={k:v[k][:72] for k in keys.split() if k in v}
    except Exception as exc:report["systemctl"]=type(exc).__name__
    try:
        r=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-16 03:00:00 UTC","-n","155",
              *["--unit="+u for u in units]])
        preopen=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-15 12:40:00 UTC",
                     "--unit="+PREOPEN,"-n","48"])
        lines=list(unique_journal(preopen.stdout,r.stdout))
        report["journal"]={"code":r.returncode,"sampled":len(lines),"receipts":[]}
        for event in lines:
            try:
                d=json.loads(event.get("MESSAGE",""))
                if d.get("schema")!="porota.rootless.job.v1":continue
                if d.get("unit") is None and d.get("state")=="SKIPPED" and d.get("failure_signature")=="DEPLOY_IN_PROGRESS":
                    d["unit"]=event.get("_SYSTEMD_UNIT")
                if d.get("unit") not in units:continue
                item=fields(d,"unit state real_orders_sent exit_code failure_signature reason phase preopen_red_checks preopen_red_reasons")
                item["docker_failure"]=fields(d.get("docker_failure") or {},"operation result returncode")
                item["at"]=datetime.fromtimestamp(int(event["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
                item["match"]=d.get("source_sha")==SOURCE and d.get("image_id")==IMAGE
                if d.get("unit")==PREOPEN:
                    for name in ("image_id","source_sha"):
                        value=d.get(name)
                        if isinstance(value,str) and re.fullmatch(r"(?:[a-f0-9]{40}|sha256:[a-f0-9]{64})",value):
                            item[name]=value
                if d.get("candle_evidence"):
                    item["candles"]=fields(d["candle_evidence"],"status reason checks worker_state dirty_due_bars dirty_open_bars invalid_dirty_timestamp_count observed_at")
                item["commands"]=[dict(fields(c,"result source exit_code http_status"),cycle=fields(c.get("source_cycle") or {}, "status reason stages iol_effects fci_effects real_orders_sent")) for c in d.get("commands",[]) if type(c)==dict][:5]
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
        if role in {"observer","dashboard"}:
            expected={"EXECUTION_MODE":"SIMULATION","REAL_ORDER_CAPABILITY":"BLOCKED","PAPER_DAILY_SOFT_STOP_PCT":"2.0","PAPER_FCI_MAX_BUDGET_SHARE":"0.50","PAPER_FCI_TREASURY_POLICY":"ARS_CLASSIC_T0_REVIEW_V1","PAPER_FI_PROPOSAL_POLICY":"PRE_REVIEW_FULL_PRINCIPAL_V1","PAPER_SPOT_CARRY_POLICY":"RISK_CHECKED_NEXT_SESSION"}
            for k,v in expected.items():
                assert [setting for setting in container["Config"]["Env"] if setting.startswith(k+"=")]==[k+"="+v]
        config=container["HostConfig"]
        hosts[role]=dict(allocation_verified=(role in {"observer","dashboard"}),started=state.get("StartedAt"),oom=state.get("OOMKilled"),
            restarts=container.get("RestartCount"),memory=config.get("Memory"),
            nano_cpus=config.get("NanoCpus"),cpu_quota=config.get("CpuQuota"))
    def host_load():
        from datetime import datetime,timezone
        stamp=datetime.now(timezone.utc).isoformat()
        rates={}
        for scope in ("cpu","memory","io"):
            try:
                rows=Path("/proc/pressure",scope).read_text().splitlines()
            except OSError:
                continue
            for row in rows:
                fields=row.split()
                if not fields or fields[0] not in ("some","full"):
                    continue
                values={}
                for item in fields[1:]:
                    k,_,v=item.partition("=")
                    if k=="total" and v.isdigit():values[k]=int(v)
                    if k in ("avg10","avg60","avg300") and re.fullmatch("[0-9]+[.][0-9]+",v):
                        values[k]=float(v)
                rates[scope+"."+fields[0]]=values
        try:
            vm={k:int(v)for k,v in re.findall(r"^(pswpin|pswpout|pgmajfault)\s+(\d+)$",Path("/proc/vmstat").read_text(),re.M)}
        except OSError:
            vm={}
        return dict(at=stamp,vm=vm,pressure=rates)
    mem={k:int(v)*1024 for k,v in re.findall(r"^(MemAvailable|MemTotal|SwapTotal|SwapFree):\s+(\d+) kB$",
                                           Path("/proc/meminfo").read_text(),re.M)}
    payload={"chunks":[],"resources":dict(cpus=os.cpu_count(),load=os.getloadavg(),memory=mem,begin=host_load(),
            store_available=shutil.disk_usage(user.store).free,data_available=shutil.disk_usage(ROOT/"data").free,
            roles=hosts)}
    from scripts.porota_rootless_host import paper_exit_handoff, Hold
    try:
        carried={}
        with paper_exit_handoff(ROOT / DB_RELATIVE,current["database"],allow_native_fund_handoff=True,
                                carried_by_state=carried,read_only=True) as count:
            payload["quiet_window_without_successor"]=dict(state="FLAT_EXCEPT_NATIVE_FUNDS",pending=count,carried=carried)
    except Hold as exc:
        payload["quiet_window_without_successor"]=dict(state="HOLD",code=str(exc) if re.fullmatch(r"[A-Z0-9_]{1,110}",str(exc)) else "UNVERIFIED")
    except Exception as exc:
        payload["quiet_window_without_successor"]=dict(state="NO_VERIFICADO",code=type(exc).__name__)
    payload["schedule"]=scheduler(user,current)
    payload["schedule"]["uptime_s"]=round(time.monotonic(),2)
    payload["scheduler_lock_seconds"]=locked_seconds
    for top in (35,):
        result=manager.docker.command_result("container","exec",current["roles"]["observer"],
               "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,OBSERVER,CUT,EXPECTED,timeout=58)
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
    payload["logs"]["capture_stamps"]=[dict(utc=match[1]+"Z",stage=match[2],reason=match[3]) for line in lines
        if (match:=re.search(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d).*?PERFORMANCE_CAPTURE_UNVERIFIED:.*?stage=([A-Z0-9_]{1,80}).*?reason=([A-Z_]{1,74})",line))][-24:]
    payload["resources"]["end"]=host_load()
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
    assert coordinates["deployment_sha"] == "bb273c3fb27c405d6db1c228341ea316df5a9166" and coordinates["source_tree"] == "38e8ceca31a6c5ae869c575c0912a636e44e50eb"
    assert coordinates["source_sha"] == "5d5dbdab403dcf2b3bf579441b7fd9779738d596" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:b929de1c50dcff01e1be2d16c19bd26989ba0b082646b4fde85b65250c89ddcf" and coordinates["attempt"]=="49906216114-1"
    from datetime import datetime
    transfer=coordinates["paper_exit_continuity"]
    assert transfer["native_prefixes_verified_after_start"] and transfer["writer_reserved_through_retire"]
    assert transfer["predecessor_source_sha"]=="08f9a136deb51a80b087960865fd1d7a6cb4c71b" and transfer["predecessor_attempt"]=="49800227920-1"
    expected=transfer["native_ledger_sha256"]
    assert re.fullmatch("[0-9a-f]{64}",expected)
    cut=datetime.fromisoformat(transfer["checked_at"]).isoformat()
    source += f"\nCUT={cut!r}\nEXPECTED={expected!r}\n"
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
    required={35:("performance_progress","rollover","review_clocks","after_roll","budget","fund_dates","scheduler")}
    pages={z["page"]:z["report"] for z in receipt["chunks"]}
    for page,keys in required.items():
        missing.extend(str(page)+"/"+k for k in keys if k not in pages.get(page,{}))
    if receipt["chunks"][0]["real_orders_sent"]!=0:missing.append("safety")
    report=pages[35]
    def summary(name,data):
        print(name,json.dumps(data,sort_keys=True,allow_nan=False,separators=(",",":")))
    summary("CUT",{k:receipt[k] for k in ("postflight","operating_mode","execution_mode","orders_guard","shadow_isolated","provider_requests","roles_running","scheduler_lock_seconds","deployment_sha","source_tree")})
    summary("SESSION",{k:report.get(k) for k in ("check","scheduler","weekday","spot","futures","rollover","performance_progress")})
    eod=report.get("eod") or {}

    if "decisions_today" not in report:missing.append("decisions_today")
    decisions=report.get("decisions_today",{})
    summary("DECISIONS",{**{k:v for k,v in decisions.items() if k not in ("holds","intents","fills")},"intents":len(decisions.get("intents",[])),"fills":len(decisions.get("fills",[]))})

    for key in ("worker_evidence","deliveries","exposure_now","exit_check"):
        if key not in report:missing.append(key)
        summary(key.upper(),report.get(key))
    summary("FUNDS",{k:report.get(k) for k in ("budget","after_roll","review_clocks")})
    nav=report.get("fund_dates",{})
    if nav.get("runtime_receipt_match") is not True:missing.append("fund_prefix")
    summary("PREFIX",{k:nav.get(k) for k in ("runtime_receipt_match","prior_liabilities","prior_events","selected")})
    for row in nav.get("records",[]):
        summary("NAV",row)
    for k in ("postclose_evidence","incidents","caucion_proof","gate_ten"):
        if k not in report:missing.append(k)
    sched=receipt["schedule"]
    summary("T10",sched.get("scheduled"))
    summary("GATE",report["gate_ten"])
    summary("RECOVERY",report.get("recovery_check"))
    summary("EOD_GATES",report.get("classify_eod"))
    summary("POST_SOURCES",report.get("post_sources"))
    summary("PROJECTION",report.get("postclose_evidence"))
    ref=report.get("home_reference") or {}
    summary("HOME_REFERENCE",{k:ref.get(k) for k in ("totals","open","error","line")})
    if not ref.get("results"):missing.append("home_reference")
    summary("INCIDENTS_END",{k:report.get("incidents",{}).get(k) for k in ("health_at","open_incident","delay_max")})
    summary("PREOPEN",dict(records=[x for x in sched.get("journal",{}).get("receipts",[])
         if x.get("unit")=="porota-preopen-rc6.service" and x.get("at","")>="2026-12-16T03:00"]))
    summary("TIMERS",{k:{a:v for a,v in u.items() if a in {"LastTriggerUSec","NextElapseUSecRealtime","ActiveState","Result","ExecMainStatus","ExecMainExitTimestamp"}} for k,u in sched.get("units",{}).items()})
    last={}
    for record in sched.get("journal",{}).get("receipts",[]):
        last[(record.get("unit"),record.get("phase"),record["at"] if "preopen" in record["unit"] else "")]=record
    for r in last.values():summary("WORKER",r)
    summary("LOGS",{k:receipt["logs"].get(k) for k in ("counts","sqlite_contention","performance","health_contention")})
    assert receipt["postflight"]["orders"]==0
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
