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
assert "2026-12-16T10:00"<=started.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-16T12:00"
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
    assert local.date().isoformat()=="2026-12-16" and 10<=local.hour<12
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
            if rawbudget.get("active_plan") and not provenance["gap"]:
                assert same and gate["status"]==("FEASIBLE" if rawbudget["feasible"] else "INFEASIBLE")
                assert all(rawbudget["active_plan"][k]==gate[k] for k in ("active_budget","full_catalog_budget"))
                provenance["active_plan_matches"]=True
        return dict(scanner=provenance,polls=small,status=safe(receipt["status"]),at=stamp(receipt["observed_at"]),segments=receipt["segments"],
                    rows=out,bytes=receipt["retained_bytes"])
    observe("performance_progress",performance_progress)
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
                except (KeyError,ValueError,TypeError) as exc:
                    proof["history_invalid"]=safe(str(exc)) or "UNVERIFIED"
            else:
                proof["no_history"]=True
            if isinstance(read,dict):
                proof["exact_day_requested"]=read.get("requested_valuation_date")==date
                diagnostic=read.get("normalization_diagnostic")
                if isinstance(diagnostic,dict) and valid_normalization_diagnostic(diagnostic):
                    proof["diagnostic"]=safe(diagnostic.get("specific_validation_reason"))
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
    def committed_after_roll():
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        from rc6_paper_family_lifecycle import fund_risk_snapshot
        from rc6_fund_paper_runtime import validate_native_lifecycle
        from rc6_fund_nav_history import valid_nav_confirmation
        from bt_caucion_paper import pending_proceeds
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
        assert mark_time<=now and pending_proceeds(None,mark_time,"ARS",connection=db)==Decimal(row[2])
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
                          FROM paper_events WHERE event_type='FCI_PAPER_TICK' ORDER BY rowid DESC LIMIT 1""").fetchone()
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
    def code(x):
        if isinstance(x,str) and re.fullmatch(r"[A-Za-z_0-9./$&+%()\-]{1,128}",x):return x
        return safe(x)
    def whitelist(d,fields):
        return {k:(v if type(v) in (int,bool,float) else code(v)) for k,v in d.items() if k in fields.split()}
    def tally(d):
        return {code(k):v for k,v in (d or {}).items() if type(v) in (int,bool)}
    def contract(row):
        return [code(x) for x in row] if isinstance(row,(list,tuple)) and len(row) in (3,5) else None
    def shadow_cut():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import read_live_selection,EvidenceFiles
        from rc6_shadow_runtime.selection_measurements import FIELDS,digest as stored_digest
        root=artifact_root(path)/"dynamic-shadow"
        data=read_live_selection(root,as_of=now)
        result=dict(status=code(data.get("state")),reason=code(data.get("reason")),
                    last=stamp(data.get("last_attempt_at")),plans={},families=[])
        if data.get("state")!="LIVE_SELECTION":return result
        live=data["report"]
        assert live["real_orders_sent"]==live["provider_requests"]==0 and live["phase"]=="OPEN"
        assert datetime.fromisoformat(live["as_of"])<=now
        measure=live.get("selection_measurements") or {}
        assert measure.get("entry_authority") is False and measure["as_of"]==live["as_of"]
        result.update(cut=stamp(live.get("as_of")),fingerprint=data["pointer"]["generation_id"],
            status=code(live["status"]),phase=code(live["phase"]),catalog=live.get("catalog_ready_count"),
            plans_missing=[code(k) for k in measure.get("missing_plans",[])],
            truncated=(live.get("input_quality") or {}).get("observation_read_truncated"),
            entry_authority=False,storage="NOT_RETAINED")
        slots=data.get("retained_receipt")or{}
        if slots.get("file"):
            archive=EvidenceFiles(root/slots["directory"],payload_limit=2*1024**2).read(slots["file"])
            batch=archive.get("entries") or []
            exact=[row for row in batch if row.get("receipt_sha256")==slots["sha256"]]
            assert len(exact)==1
            send=exact[0]
            assert stored_digest({k:v for k,v in send.items() if k!="receipt_sha256"})==slots["sha256"]
            assert [send["source_sha"],send["source_tree"]]==sys.argv[1:3] and send["selection_digest"]==result["fingerprint"]
            dates=sorted(stamp(x["as_of"]) for x in batch if x.get("source_sha")==sys.argv[1] and x.get("source_tree")==sys.argv[2]
                and datetime.fromisoformat(x["as_of"])<=now and datetime.fromisoformat(x["as_of"]).astimezone(TZ).date()==local.date())
            result.update(storage="MATCH",receipt_sha256=slots["sha256"],bucket_records=len(dates),bucket_first=dates[0] if dates else None)
        for f in measure["families"]:
            result["families"].append(whitelist(f,"family engine strategy status strategy_status cadence_seconds entry_authority "+" ".join(FIELDS)))
        def detail(rec):
            why=rec.get("rejection_reason")or[]
            if isinstance(why,str):why=[why]
            sig=rec.get("signal_shadow") or {}
            return dict(identity=contract(rec.get("identity")),stage=code(rec.get("state")),
                rejected=[code(v) for v in why[:14]],limit=code(rec.get("capacity_rejection")),
                signal=whitelist(sig,"status action reason") if isinstance(sig,dict) else {},
                pipeline=tally(rec.get("pipeline")),book=stamp(rec.get("book_at")),seen=stamp(rec.get("last_useful_observation_at")))
        for k,p in live["engines"].items():
            info=measure.get("plans",{}).get(k) or {}
            c=p.get("capacity") or {}
            rows=p.get("telemetry") or []
            assert len(rows)<=1024
            result["plans"][code(k)]=dict(whitelist(info,"evaluated retained with_reasons signal_ready"),
               selection=len(p.get("selected",[])),exits=len(p.get("opened_priority",[])),telemetry_total=p.get("telemetry_total"),
               budget=whitelist(c,"status safe_limit"),budget_reasons=[code(x) for x in c.get("reason_codes",[])],
               reasons=tally(info.get("reason_counts")),retained_rows=[detail(a) for a in rows],
               examples=[detail(a) for a in info.get("exclusion_examples",[])])
        return result
    deadline=time.monotonic()+4
    observe("shadow_cut",shadow_cut)
    def scan_cut():
        from rc6_dynamic_universe.iol_capacity import safe_iol_capacity,read_cycles,measured_dispatch
        from rc6_trader_dashboard.datasets import paper_family_scan
        class Snapshot:
            def columns(self,table):
                assert table=="universe_cycle_metrics"
                return {row[1] for row in db.execute("PRAGMA table_info(universe_cycle_metrics)")}
            def query(self,q):return [dict(r) for r in db.execute(q)]
        from types import SimpleNamespace
        view,clock,_=paper_family_scan(SimpleNamespace(store=Snapshot(),now=now))
        cycles=read_cycles(db,through=now)
        cap=safe_iol_capacity(cycles,as_of=now)
        assert cap["real_orders_sent"]==0 and not cap["production_limit_modified"]
        rec=dict(limit=whitelist(cap,"status safe_limit shared_global_slots"),reason_codes=[code(v) for v in cap["reason_codes"]],
            n=len(cycles),view_usable=bool(view),view_at=stamp(clock.get("finished_at")),counts={},three={},rows={})
        for en,sql in (
             ("SCANNER","""SELECT started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
                 FROM universe_cycle_metrics ORDER BY id DESC LIMIT 3"""),
             ("SCALPING","""SELECT attempted_at,completed_at,CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END
                 FROM intraday_scalping_iol_cycles WHERE CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN
                 CASE WHEN json_valid(detail) THEN json_extract(detail,'$.cycle_trigger') END END IS NOT 'REST_CONFIRMATION'
                 ORDER BY attempted_at DESC LIMIT 3""")):
            sample=[tuple(r) for r in db.execute(sql)]
            measured=measured_dispatch(sample[::-1],engine=en,source_sha=sys.argv[1],source_tree=sys.argv[2],now=now)
            rec["three"][en]=dict(state=code(measured.get("state")),cycles=[dict(whitelist(c,"started limit dispatch_limit"),
                at=stamp(c["finished_at"]),families={code(k):tally(v) for k,v in c["families"].items()}) for c in measured.get("cycles",[])])
            batch=[]
            for start,end,raw in sample[::-1]:
                if not end or not raw or "{" not in raw:continue
                dt=datetime.fromisoformat(end)
                if dt>now or dt.astimezone(TZ).date()!=local.date():continue
                full=json.loads(raw[raw.index("{"):])
                p=full.get("paper_family_scan",{}) if en=="SCANNER" else full
                if [p.get("source_sha"),p.get("source_tree")]!=sys.argv[1:3]:continue
                item=dict(start=stamp(start),end=stamp(end),details=[],data=whitelist(p,"complete hold_reason incomplete cycle_trigger attempted_count evaluated_count deferred_count dispatched_count batch_limit"))
                if en=="SCANNER":
                    item["counts"]={k:tally(p.get(k)) for k in ("eligible","selected","reads_started","fresh_pairs")}
                    item["view_equal"]=bool(view) and p==view
                    item["pair_keys"]=[contract(key) for key in p.get("fresh_pair_identities",[])]
                    entries=p.get("outcomes",[])
                else:entries=p.get("variant_results",[])
                assert len(entries)<=512
                for r in entries:
                    item["details"].append(dict(whitelist(r,"result action stage engine signal_veto planned_turn read_started admission_result confirmation_pending source decision_state allow_new_openings observation_only gate_code scanner_turn first_veto scanner_reason reason budget_cause gate_veto gate_result fill_state fresh_pair equity_priority decision_action"),
                       key=contract(r.get("identity")),request=contract(r.get("request"))))
                batch.append(item)
            rec["rows"][en]=batch
        return rec
    deadline=time.monotonic()+4
    observe("scan_cut",scan_cut)
    def decisions_today():
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        low=local.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
        hold=defaultdict(Counter);intents=[];fills=[];n=0
        for action in ("HOLD","BUY_SELL"):
            selector=("action='HOLD'" if action=="HOLD" else "action IN ('BUY','SELL')")
            idx="idx_decision_hold_session" if action=="HOLD" else "idx_paper_retrospective_intents"
            q="SELECT id,decision_key,decided_at,symbol,action,reason FROM paper_decisions INDEXED BY "+idx+" WHERE source='PRODUCTION_PAPER' AND "+selector+" AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<=julianday(?) LIMIT 25001"
            for ident,key,at,sym,side,why in db.execute(q,(low,now.isoformat())):
                parts=key.split(":",6)
                name=tuple([code(v) for v in parts[:6]]) if len(parts)>=6 and parts[1]==sym else ("UNVERIFIED",code(sym))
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
        return dict(holds=[dict(key=k,why=why) for k,why in sorted(hold.items())],hold_count=n,intents=intents,fills=fills)
    deadline=time.monotonic()+5
    observe("decisions_today",decisions_today)
    def actual_ten():
        # Read the same trusted bytes as the runtime. Preserve only coordinates and codes.
        gate=admission.RUNTIME_V2_RECEIPT
        report={}
        def trusted(file):
            snap,raw=admission._read_gate(file,root_owned=True)
            report.update(phase=safe(snap.get("phase")),status=safe(snap.get("status")),
                date=safe(snap.get("trade_day_ar")),source_match=snap.get("candidate_sha")==sys.argv[1],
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
    def fi_proof():
        """SHADOW paired observations. No hypothetical fill, cash release or gate change."""
        from datetime import timedelta
        from bisect import bisect_right
        from functools import lru_cache
        from bs_instrument_contracts import aware_datetime as dt, InstrumentContract
        from be_paper_engine import PaperStore
        from bq_exit_policy import PaperSessionPolicy
        from cd_spot_ledger import partition
        from dh_paper_dynamic_risk_gate_hf6 import _prior_spot_net
        from de_concurrent_risk_capacity_hf6 import derive_emergency_position_cap
        from rc6_fixed_income_paper_model import PROPOSAL_POLICY, quantity_proposal, policy_digest
        from rc6_fixed_income_iol_evidence import iol_quote_book_fields
        from rc6_paper_causal_decision_receipt import read_verified_freeze
        from rc6_paper_retrospective import fi_exit_cause,fi_reviews
        from rc6_paper_family_lifecycle import fund_risk_snapshot,fund_redemption_prior_net,future_positions,FCI_PARKING_PREFIX
        from rc6_performance.costs import paper_cost_contract
        from rc6_shadow_runtime.debt_execution import HORIZON,FAMILIES
        start=local.replace(hour=0,minute=0,second=0,microsecond=0)
        assert __debug__ and start.date().isoformat()=="2026-12-16" and start<=now<start+timedelta(days=1)
        assert db.in_transaction and db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        D=Decimal
        from cg_paper_workspace import capital_profile
        initial=D(json.loads(capital_profile())["ARS"])
        soft,trade,share=[D(os.getenv(k)) for k in ("PAPER_DAILY_SOFT_STOP_PCT","PAPER_RISK_PER_TRADE","PAPER_FCI_MAX_BUDGET_SHARE")]
        cap,kind=derive_emergency_position_cap(soft_stop_pct=soft,risk_per_trade_fraction=trade,configured=os.getenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS","AUTO"))
        age=int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS","120"))
        assert os.getenv("PAPER_FI_PROPOSAL_POLICY")==PROPOSAL_POLICY and HORIZON==timedelta(minutes=30)
        assert (soft,trade,share,age)==(2,D(".002"),D(".50"),120)
        def num(x):
            n=D(str(x))
            assert n.is_finite() and len(str(n))<=72 and abs(n.adjusted())<=72
            return str(n)
        def sha(x):
            assert re.fullmatch("[a-f0-9]{64}",x)
            return x
        def ref(x):
            return hashlib.sha256(x.encode()).hexdigest()[:24]
        cursor=0
        raw=db.execute("""SELECT id,decision_key,decided_at,symbol FROM paper_decisions INDEXED BY idx_paper_retrospective_intents
          WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL') AND (action||'')='BUY' AND id>?
          AND julianday(decided_at) BETWEEN julianday(?) AND julianday(?) ORDER BY id LIMIT 5001""",
          (cursor,start.isoformat(),now.isoformat())).fetchall()
        cases=[]
        for did,k,at,sym in raw[:5000]:
            parts=k.split(":",6)
            if not start<=dt(at)<=now or len(parts)<6 or parts[2] not in FAMILIES:continue
            assert parts[1]==sym==safe(sym)
            cases.append((did,k,at,(sym,parts[2],parts[5],parts[4],parts[3])))
        result=dict(mode="SHADOW",entry_authority=False,real_orders_sent=0,changes=0,asof=now.isoformat(),
            soft=num(soft),trade=num(trade),share=num(share),cap=cap,cap_source=safe(kind),policy=PROPOSAL_POLICY,age=age,
            initial=num(initial),slip_bps=2,depth_pct=10,after=cursor,coverage={},
            verification="LOCAL_RECEIPTS_AND_PROPOSAL_ONLY",mark_anchor="PAPER_DECIDED_AT_PLUS_30M",buy_scan=len(raw),fi_seen=len(cases),rows=[],
            truncated=len(raw)>5000 or len(cases)>250,positions=[])
        daily=db.execute("SELECT baseline_equity FROM paper_daily_risk WHERE day=? AND currency='ARS'",(start.date().isoformat(),)).fetchone()
        if daily and daily[0]:result.update(baseline=num(daily[0]),soft_budget=num(D(daily[0])*soft/100))
        result.update(position_pct=num(os.getenv("PAPER_MAX_POSITION_PCT",".25")),total_pct=num(os.getenv("PAPER_MAX_TOTAL_EXPOSURE_PCT",".60")))
        if not cases:
            if len(raw)>5000:result["next_after"]=raw[4999][0]
            return result
        ps=db.execute("""SELECT paper_id,source,symbol,asset_class,market,currency,settlement,status,opened_at,closed_at,
            quantity,entry_price,entry_cost,exit_price,exit_cost,gross_pnl,net_pnl,close_reason,currency_source,
            CASE WHEN length(CAST(features_json AS BLOB))<=262144 THEN features_json END AS features_json
            FROM paper_positions WHERE rowid>0 AND source='PRODUCTION_PAPER' AND julianday(opened_at)<=julianday(?)
            AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) ORDER BY rowid LIMIT 1001""",
            (now.isoformat(),start.isoformat())).fetchall()
        assert len(ps)<=1000
        ledger={}
        for p in ps:
            pid=p["paper_id"]
            features=json.loads(p["features_json"])
            fam=p["asset_class"]
            held,closed=partition(db,p,now)
            if not held and not closed:continue
            assert (held is None)==(p["status"]=="CLOSED")
            if fam in FAMILIES:
                assert not db.execute("""SELECT 1 FROM paper_fi_economic_events e LEFT JOIN paper_fi_native_sales s
                     ON s.event_row_id=e.id WHERE e.paper_id=? AND s.fill_id IS NULL LIMIT 1""",(pid,)).fetchone()
            item=dict(ref=ref(pid),family=safe(fam),symbol=safe(p["symbol"]),unit=safe(p["currency"]),
                qty=num(p["quantity"]),entry=num(p["entry_price"]),fee=num(p["entry_cost"]),
                multiplier=num(features.get("contract_cash_multiplier",1)),opened=stamp(p["opened_at"]),
                closed=stamp(p["closed_at"]),slices=[])
            if features.get("candidate_stop_risk"):item["opening_risk"]=num(features["candidate_stop_risk"])
            for z in closed:
                net=D(z["net_pnl"])
                today=None
                if start<=dt(z["closed_at"])<=now:
                    today=num(net-(_prior_spot_net(db,z,start) or 0))
                item["slices"].append([stamp(z["closed_at"]),num(z["quantity"]),num(z["exit_price"]),num(z["exit_cost"]),num(net),today])
            ledger[pid]=(p,item)
            result["positions"].append(item)
        result["slice_fields"]="time qty price fee net net_day"
        funds=db.execute("""SELECT e.lifecycle_id,e.to_state,e.amount,e.occurred_at,l.currency FROM paper_family_lifecycle_events e
             JOIN paper_family_lifecycle l USING(lifecycle_id) WHERE e.family='FCI' ORDER BY e.rowid LIMIT 2001""").fetchall()
        assert len(funds)<=2000
        moves=sorted(((dt(t),key,state,D(num(value)),unit) for key,state,value,t,unit in funds),key=lambda m:m[0])
        times=[m[0] for m in moves]
        result["fund_events"]=[[t.isoformat(),ref(key),safe(state),num(value),safe(unit)] for t,key,state,value,unit in moves if start<=t<=now]
        fut=db.execute("SELECT opened_at,closed_at FROM paper_future_positions LIMIT 101").fetchall()
        assert len(fut)<=100
        @lru_cache(None)
        def fundcut(n):
            active={};loss=D(0)
            for t,key,st,v,u in moves[:n]:
                if st=="SUBSCRIBE_REQUESTED":
                    assert key not in active and v<0
                    active[key]=-v
                elif st=="REDEEMED":
                    paid=active.pop(key)
                    if t>=start and u=="ARS" and key.startswith(FCI_PARKING_PREFIX):
                        loss+=max(0,paid+fund_redemption_prior_net(db,key,start)-v)
            snap=fund_risk_snapshot(None,"ARS",times[n-1],connection=db) if active else {}
            principal=sum(v for k,v in active.items() if k.startswith(FCI_PARKING_PREFIX) and k in ars)
            return len(active),sum(snap.get(k,0) for k in ("exposure","committed","redeeming")),principal,loss
        ars={k for t,k,s,v,u in moves if u=="ARS"}
        def before(t,exclude):
            slots=Counter();expo=Counter();loss=Counter()
            slots["FCI"],expo["FCI"],principal,loss["FCI"]=fundcut(bisect_right(times,t))
            if fut:
                for f in future_positions(None,connection=db,as_of=t):
                    if f["status"]=="ACTIVE":
                        slots["FUTUROS"]+=1
                        if f["currency"]=="ARS":
                            expo["FUTUROS"]+=D(f["last_mark_price"])*D(f["quantity"])*D(f["cash_multiplier"])
                    elif f["currency"]=="ARS" and start<=dt(f["closed_at"])<=t:
                        loss["FUTUROS"]+=max(0,-D(json.loads(f["metadata_json"])["realized_pnl"]))
            for pid,(p,item) in ledger.items():
                if pid==exclude or dt(item["opened"])>t:continue
                qty=D(item["qty"]);fam=item["family"]
                for end,sold,price,fee,net,daily in item["slices"]:
                    if dt(end)>t:continue
                    qty-=D(sold)
                    if item["unit"]=="ARS" and daily is not None:loss[fam]+=max(0,-D(daily))
                assert qty>=0
                if qty:
                    slots[fam]+=1
                    if item["unit"]=="ARS":expo[fam]+=qty*D(item["entry"])*D(item["multiplier"])
            return dict(at=t.isoformat(),slots=slots,total_slots=sum(slots.values()),fund_principal=num(principal),
                 exposure={k:num(v) for k,v in expo.items()},exposure_ars=num(sum(expo.values())),
                 losses={k:num(v) for k,v in loss.items()},loss_ars=num(sum(loss.values())))
        def fee(key,at):
            return paper_cost_contract(key[1],key[3],at,symbol=key[0],market=key[2],settlement=key[4],market_data_channel="IOL_REST")
        session=PaperSessionPolicy()
        @lru_cache(None)
        def snapshots(key):
            a,b,m,c,s=key
            rows=db.execute("""SELECT id,observed_at FROM market_snapshots INDEXED BY idx_snapshot_identity
              WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=? AND source='PRODUCTION_PAPER'
              AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?) ORDER BY id DESC LIMIT 4097""",
              (a,b,s,c,m,start.isoformat(),now.isoformat())).fetchall()
            points=sorted((dt(x[1]),x[0]) for x in rows)
            return [p[0] for p in points],points
        def mark(at,review,spec,qty,debit,pin):
            if review>=session.bounds(at)[1]-timedelta(minutes=session.exit_minutes):return dict(status="SESSION_CUTOFF")
            if review>now:return dict(status="PENDING")
            times,points=snapshots(spec.key)
            if len(times)>4096:return dict(status="ROW_BUDGET")
            i=bisect_right(times,review)-1
            if i<0 or review-times[i]>timedelta(seconds=age):return dict(status="NO_RECENT_RECEIPT")
            if i and times[i-1]==times[i]:return dict(status="SIMULTANEOUS_RECEIPTS")
            seen,rid=points[i]
            r=db.execute("""SELECT * FROM market_snapshots WHERE id=? AND length(CAST(iol_native_rest_book AS BLOB))<=131072
                AND length(CAST(contract_json AS BLOB))<=65536""",(rid,)).fetchone()
            q=PaperStore.quote_from_snapshot(r)
            who=q.iol_native_rest_book["consumer"]
            assert who in ("scanner","exit_reader")
            iol_quote_book_fields(q,spec.key,consumer=who)
            if q.contract!=spec:return dict(status="CONTRACT_MISMATCH")
            if q.time_error(review,max_age_seconds=age):return dict(status="STALE_OR_UNVERIFIED_CLOCK")
            assert at<dt(q.book_at)<=seen==dt(q.observed_at)<=review and 0<q.bid<=q.ask and q.bid_size>0
            obs=dict(status="DEPTH",bid=num(q.bid),bid_size=num(q.bid_size),received=stamp(q.observed_at),
                book=stamp(q.book_at),consumer=who.upper(),digest=sha(q.iol_native_rest_book["receipt_sha256"]))
            if q.bid_size*D(".10")<qty:return obs
            cost=fee(spec.key,review)
            assert cost.diagnostic()["policy_sha256"]==pin and not cost.binding_error(review)
            price=(q.bid*D(".9998")).quantize(D(".0001"))
            cash=price*qty*spec.cash_multiplier
            charge=cost.leg_cost(cash,decision_at=review)
            obs.update(status="SHADOW_MARK",price=num(price),fee_out=num(charge),net_at_bid=num(cash-charge-debit))
            return obs
        def admission(item,pid,k,v,qty,debit,model):
            pos,entry=ledger[pid]
            assert list(item["key"])==[pos[x] for x in ("symbol","asset_class","market","currency","settlement")]
            opened=dt(pos["opened_at"])
            pin=sha(v["financial_admission_snapshot_sha256"])
            frozen=PaperStore.financial_admission_snapshot(db,v["financial_admission_snapshot_key"],pin,paper_id=pid)
            assert frozen["native_decision_key"]==k and model<=opened==dt(frozen["admission_at"])<=dt(frozen["captured_at"])<=now
            assert frozen["decision"]["final_result"]=="OPENED_SIMULATED" and frozen["runtime"]["real_money_authorized"] is False
            assert all(frozen["inputs_used"][x]==v[x] for x in ("concurrent_risk_locked","fixed_income_runtime_evidence","fixed_income_exit_plan"))
            assert D(entry["qty"])==qty and D(entry["entry"])*qty*D(entry["multiplier"])+D(entry["fee"])==debit
            fill,=db.execute("""SELECT filled_at,quantity,price,costs FROM paper_fills WHERE paper_id=? AND
                 source='PRODUCTION_PAPER' AND side='BUY_SIMULATED' LIMIT 2""",(pid,)).fetchall()
            assert dt(fill[0])==opened and list(map(D,fill[1:]))==[qty,D(entry["entry"]),D(entry["fee"])]
            actual=dict(ref=entry["ref"],opened=entry["opened"],closed=entry["closed"],state=safe(pos["status"]),
                atomic=pin,ledger_cause=safe(pos["close_reason"]),net=num(pos["net_pnl"]) if pos["net_pnl"] is not None else None)
            item["actual"]=actual
            if entry["slices"]:
                ins=db.execute("SELECT paper_id,cause,due_at FROM paper_exit_intents WHERE paper_id=?",(pid,)).fetchone()
                origin=db.execute("""SELECT paper_id,phase,evaluated_at,clock_us,
                      CASE WHEN length(CAST(evidence_json AS BLOB))<=65536 THEN evidence_json END AS evidence_json
                     FROM paper_exit_assessments WHERE paper_id=? AND phase='ORIGINAL'""",(pid,)).fetchone()
                actual["cause"]=safe(fi_exit_cause(pos,ins,origin,now))
                if actual["cause"]:
                    checks=fi_reviews(pos,v,json.loads(origin["evidence_json"]),ins["due_at"])
                    actual["reviews"]=[[stamp(r["evaluated_at"]),safe(r["decision"]),safe(r["reason"])] for r in checks.values()]
                actual["availability"]=[stamp(s[0]) for s in db.execute("""SELECT available_at FROM paper_fi_native_sales
                    WHERE paper_id=? ORDER BY applied_at LIMIT 32""",(pid,))]
                assert len(actual["availability"])==len(entry["slices"])
            return opened
        errors=(AssertionError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError,IndexError)
        release=policy_digest()
        def inspect_one(item,k,at,key):
            item["stage"]="GATE"
            g=db.execute("""SELECT g.final_result,g.paper_id,g.reason,g.evaluated_at,g.symbol,g.patrimonial_gate,
                 e.captured_at,e.payload_sha256,CASE WHEN length(CAST(e.payload_json AS BLOB))<=1048576 THEN e.payload_json END AS body
                 FROM trade_gate_evaluations g LEFT JOIN decision_evidence_snapshots e USING(decision_key)
                 WHERE g.decision_key=?""",(k,)).fetchone()
            pid=g["paper_id"]
            item.update(gate=safe(g["final_result"]),reason=safe(g["reason"]),patrimonial=safe(g["patrimonial_gate"]))
            item["stage"]="SNAPSHOT"
            assert hashlib.sha256(g["body"].encode()).hexdigest()==g["payload_sha256"]
            b=json.loads(g["body"]);q=b["quote_used"];v=b["inputs_used"];d=b["decision"]
            assert b["decision_key"]==k and dt(g["evaluated_at"])==dt(g["captured_at"])==dt(b["captured_at"])==at==dt(q["observed_at"])
            assert q["metadata_source"]=="IOL_REST" and g["symbol"]==d["symbol"]==key[0] and b["runtime"]["real_money_authorized"] is False
            assert all(d[x]==g[x] for x in ("final_result","paper_id","reason","patrimonial_gate"))
            assert [q[x] for x in ("symbol","asset_class","market","currency","settlement")]==list(key)
            item.update(snapshot=sha(g["payload_sha256"]),stage="FREEZE")
            signal,pin,why=read_verified_freeze(db,k)
            assert not why and signal["identity"]==list(key) and dt(signal["quote_observed_at"])==at
            assert signal["action"]=="BUY" and all(D(signal["quote_used"][x])==D(q[x]) for x in ("bid","ask","bid_size","ask_size"))
            item.update(freeze=sha(pin),stage="PLAN")
            spec=InstrumentContract(**q["financial_contract"])
            ev=v["fixed_income_runtime_evidence"];plan=v["fixed_income_exit_plan"];detail=v["model_entry"]["detail"]
            assert key==spec.key and key[2:]==("BYMA","ARS","A-24HS") and ev["identity"]==plan["identity"]==list(key)
            assert ev["model_policy_sha256"]==plan["model_policy_sha256"]==release
            model=dt(ev["decision_at"]);review=at+HORIZON
            assert dt(ev["nominal_source_known_at"])<=model and at<=model<=now
            rv=ev.get("intraday_review")
            assert plan.get("intraday_review")==rv and (not rv or dt(rv["review_at"])==model+HORIZON)
            assert ev["terms_sha256"]==plan["model_terms_sha256"]
            item.update(model_at=model.isoformat(),review=review.isoformat(),planned=stamp(rv["review_at"]) if rv else None,
                deadline=stamp(plan["exit_at"]),terms=sha(ev["terms_sha256"]),book_digest=sha(ev["book_receipt_sha256"]),stage="LOT")
            proposal=ev["quantity_proposal"]
            assert proposal==detail["quantity_proposal"] and proposal["account_capacity_granted"] is False
            qty=spec.quantity(proposal["quantity_vn"])
            ask=D(q["ask"]);price=(ask*D("1.0002")).quantize(D(".0001"))
            assert D(detail["ask"])==ask and qty==D(detail["quantity_vn"])==D(plan["quantity_vn"])
            cost=fee(key,model)
            assert D(proposal["initial_cash_ars"])==initial and D(proposal["risk_fraction"])==trade
            assert proposal==quantity_proposal(spec,cost,model,depth_limit=proposal["depth_capped_vn"],entry_price=price,
                initial_cash=proposal["initial_cash_ars"],risk_pct=proposal["risk_fraction"])
            fee_pin=sha(proposal["cost_policy_sha256"])
            debit=D(proposal["principal_at_risk"])
            item.update(vn=num(qty),ask=num(ask),entry=num(price),entry_fee=num(proposal["entry_fee"]),debit=num(debit),
                multiplier=num(spec.cash_multiplier),minimum=num(spec.minimum_quantity),step=num(spec.quantity_step),fee_digest=fee_pin,stage="LIMITS")
            limits=v.get("size_diagnostics") or v
            item["limits"]={name:num(limits[name]) for name in ("qty_by_risk","qty_by_cash","qty_by_liquidity","qty_by_position_cap",
                "qty_by_total_cap","per_trade_risk_budget","concurrent_risk_remaining","risk_capital","max_position_pct","max_total_exposure_pct") if name in limits}
            risk=v.get("concurrent_risk_locked") or v.get("concurrent_risk_before") or {}
            item["risk"]={name:num(risk[name]) for name in ("baseline_equity","soft_stop_pct","soft_stop_budget","realized_loss_consumed",
                "open_stop_risk","candidate_stop_risk","remaining_before_candidate","remaining_after_candidate") if name in risk}
            item.update(locked=bool(v.get("concurrent_risk_locked")),stage="ADMISSION")
            assert (g["final_result"]=="OPENED_SIMULATED")==bool(pid)
            if risk:
                assert D(risk["soft_stop_pct"])==soft
                if pid:assert D(risk["candidate_stop_risk"])==debit
            cut=admission(item,pid,k,v,qty,debit,model) if pid else model
            item.update(stage="BOOK")
            item.update(before=before(cut,pid),stage="VERIFIED")
            try:item["mark"]=mark(at,review,spec,qty,debit,fee_pin)
            except errors as exc:item["mark"]=dict(status="BOOK_UNVERIFIED",error=type(exc).__name__)
        used=len(json.dumps(result,allow_nan=False))
        for did,k,t,key in cases[:250]:
            if time.monotonic()>deadline-.35:
                result["truncated"]=True
                break
            item=dict(id=did,t=stamp(t),key=[safe(s) for s in key])
            try:inspect_one(item,k,dt(t),key)
            except errors as exc:item["error"]=type(exc).__name__
            used+=len(json.dumps(item,allow_nan=False))+2
            if used>1470000:
                result["truncated"]=True
                break
            result["rows"].append(item)
        if result["truncated"]:
            result["next_after"]=raw[4999][0] if len(raw)>5000 and len(result["rows"])==len(cases) else (result["rows"][-1]["id"] if result["rows"] else cursor)
        result["coverage"]=Counter(r["stage"] for r in result["rows"])
        assert len(json.dumps(result,allow_nan=False))<1490000 and db.total_changes==0
        return result
    deadline=time.monotonic()+4
    observe("fi_proof",fi_proof)
    def venue_review():
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        from rc6_family_readiness import CANONICAL_PAPER_FAMILIES,EXPLORATORY_FAMILIES,family_role
        buckets=defaultdict(Counter);reasons=defaultdict(Counter)
        invalid=Counter();book=Counter();status=Counter()
        def collect(sym,key,action,result,cause):
            parts=key.split(":",6)
            if len(parts)<6 or parts[1]!=sym:
                invalid[action]+=1
                return
            if parts[0]=="SCALPING":parts[3],parts[5]=parts[5],parts[3]
            unit=parts[4]
            if unit not in ("ARS","USD","USD_MEP","USD_CCL"):
                invalid[action]+=1
                return
            lane=".".join([safe(parts[2]),safe(parts[5]),unit])
            buckets[lane][action]+=1
            if result=="OPENED_SIMULATED":buckets[lane]["FILLED"]+=1
            if cause and result!="OPENED_SIMULATED":reasons[lane][action+"."+(safe(cause)or"UNKNOWN")]+=1
        span=("2026-12-16T03:00:00+00:00","2026-12-17T03:00:00+00:00")
        h=db.execute("""SELECT symbol,decision_key,reason FROM paper_decisions INDEXED BY idx_decision_hold_session
            WHERE source='PRODUCTION_PAPER' AND action='HOLD'
            AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?) LIMIT 20001""",span).fetchall()
        assert len(h)<=20000
        for sym,key,cause in h:collect(sym,key,"HOLD",None,cause)
        purchases=db.execute("""SELECT d.symbol,d.decision_key,g.final_result,g.reason FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents
             LEFT JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key AND g.symbol=d.symbol
             WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND (d.action||'')='BUY'
             AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?) LIMIT 5001""",span).fetchall()
        assert len(purchases)<=5000
        for sym,key,result,cause in purchases:collect(sym,key,"BUY",result,cause or "MISSING_GATE")
        assert sum(s["HOLD"]+s["BUY"] for s in buckets.values())+sum(invalid.values())==len(h)+len(purchases)
        for fam,mkt,ccy,n in db.execute("""SELECT instrument_type,market,currency,COUNT(*) FROM financial_instrument_catalog
                    WHERE currency IN ('USD','USD_CCL','USD_MEP') GROUP BY instrument_type,market,currency LIMIT 129"""):
            book[".".join((safe(fam) or "UNKNOWN",safe(mkt) or "UNKNOWN",safe(ccy)))]+=n
        assert len(book)<129
        for ccy,initial in db.execute("SELECT currency,initial_capital FROM paper_risk_capital LIMIT 10"):
            if ccy in ("ARS","USD","USD_CCL","USD_MEP"):status[ccy]=str(Decimal(initial))
        assert len(buckets)<96
        return dict(day="2026-12-16",buys=len(purchases),holds=len(h),malformed=invalid,initial=status,
             by_lane={k:dict(actions=counts,top=reasons[k].most_common(5)) for k,counts in buckets.items()},
             catalog_rows_by_market_only=book,canonical=sorted(CANONICAL_PAPER_FAMILIES),
             shadow={k:family_role(k)[0] for k in EXPLORATORY_FAMILIES},entry_authority=False)
    deadline=time.monotonic()+4
    observe("venue_review",venue_review)

    def merv():
        from bu_instrument_catalog import iol_spot_catalog,quote_terms
        from rc6_performance.costs import local_etf_reference_keys
        from rc6_iol_reference_inventory import visible
        from rc6_iol_eod_catalog import _Reader
        import es_policy_context_rc6 as sector
        root=Path(os.environ.get("POROTA_IOL_SHADOW_ROOT",path.parent.parent/"market"))
        references=local_etf_reference_keys(now)
        records=visible(db,root,now,references)
        reader=_Reader(path)
        sectors=sector._explicit_sector_map(db,symbols=['MERV'],at=now)
        etf=[]
        for key in references:
            symbol,family,market,ccy,term=key
            proof=records.get(key,{})
            lane=iol_spot_catalog(reader,now=now,identity=key,include_contracts=True)
            cfg=quote_terms(lane.get(key),now=now,iol_live_settlement=True)
            _,why=sector._resolve(sectors,dict(symbol=symbol,family=family,market=market,currency=ccy,settlement=term))
            etf.append(dict(term=safe(term),in_scope=key in lane,sector=safe(why),buy_model=safe(cfg.get("opening_block_reason")) or "PRESENT",
                inventory=safe(proof.get("state")),inventory_reason=safe(proof.get("reason")),at=stamp(proof.get("checked_at"))))
        cat=[[safe(x)for x in rr]for rr in db.execute("""SELECT instrument_type,market,currency,settlement,status,settlement_source,capability FROM financial_instrument_catalog WHERE ticker='MERV' LIMIT 32""")]
        receipts=[[safe(x)for x in rr[:4]]+[stamp(x)for x in rr[4:]] for rr in db.execute("""SELECT instrument_type,market,currency,settlement,asset_received_at,settlement_received_at,rejected_at FROM iol_catalog_receipts WHERE ticker='MERV' LIMIT 32""")]
        books=Counter()
        snapshot_at=None
        for family,sc,dt,why in db.execute("SELECT asset_class,settlement,observed_at,opening_block_reason FROM market_snapshots INDEXED BY idx_snap_symbol WHERE symbol='MERV' AND source='PRODUCTION_PAPER' ORDER BY id DESC LIMIT 10001"):
            point=datetime.fromisoformat(dt)
            if not snapshot_at:snapshot_at=stamp(dt)
            if point.astimezone(TZ).date()==local.date():
                books['.'.join([safe(family),safe(sc),safe(why) or 'NO_BLOCK'])]+=1
        holds=Counter()
        for field,extra in (("HOLD","idx_decision_hold_session"),("TRADE","idx_paper_retrospective_intents")):
            clause="action='HOLD'" if field=="HOLD" else "action IN ('BUY','SELL')"
            for key,ac,why in db.execute("""SELECT decision_key,action,reason FROM paper_decisions INDEXED BY """+extra+
                " WHERE source='PRODUCTION_PAPER' AND "+clause+" AND julianday(decided_at)>=julianday(?) AND symbol='MERV' LIMIT 2049",("2026-12-16T03:00:00+00:00",)):
                holds['.'.join([safe(key.split(':',6)[2]),safe(ac),safe(why) or 'MISSING'])]+=1
        metrics=db.execute("""SELECT id,started_at,detail FROM universe_cycle_metrics
             WHERE id>0 ORDER BY id DESC LIMIT 120""")
        n=present=0
        counts=Counter()
        for i,start_at,data in metrics:
            if datetime.fromisoformat(start_at).astimezone(TZ).date()!=local.date():continue
            n+=1
            if '"MERV"' not in data:continue
            present+=1
            def dive(x,scope):
                if isinstance(x,list):
                    for item in x:dive(item,scope)
                elif isinstance(x,dict):
                    if 'MERV' in x.values():
                        detail=next((x.get(key) for key in ('reason','code','status','reason_code','state','hold_reason','exclusion_reason') if isinstance(x.get(key),str)),None)
                        counts[scope+':'+(safe(detail) or 'NO_CODE')]+=1
                    for name,value in x.items():
                        if isinstance(value,(list,dict)):dive(value,scope+'.'+(name if re.fullmatch('[a-z_]{1,50}',name) else '_'))
            dive(json.loads(data[data.index('{'):]),'scanner')
        assert sum(books.values())<10001
        return dict(checked=etf,catalog=cat,receipts=receipts,books=books,latest=snapshot_at,decisions=holds,cycles=n,mentioned=present,fields=counts.most_common(20))
    deadline=time.monotonic()+5
    observe("merv",merv)
    def futures_replay():
        from dataclasses import asdict
        from rc6_futures_visor import CONTRACTS, SOURCE, book_clock_error
        from rc6_signal_contracts import instant_us
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        origin="2026-12-16T13:00:00+00:00"
        base=instant_us(origin)
        def us(t):return instant_us(t)-base
        def amount(v):
            n=Decimal(str(v))
            assert n.is_finite() and 0<n<10**10 and len(str(n))<24
            return str(n)
        lanes={s:{"decisions":[],"snapshots":[]} for s in CONTRACTS}
        reasons=["SIGNAL_EVENT_INTERVAL_TOO_SHORT","SIGNAL_EVENT_SPAN_INSUFFICIENT","FUTURES_SCORE_BELOW_VERSIONED_THRESHOLD"]
        seen=defaultdict(Counter); absent=Counter(); options=[]; total=0; before1030=0
        maxage=int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS","120"))
        maxtrade=int(os.getenv("PAPER_TRADE_MAX_AGE_SECONDS","900"))
        for i,key,when,why in db.execute("""SELECT id,decision_key,decided_at,reason FROM paper_decisions INDEXED BY idx_decision_hold_session
            WHERE source='PRODUCTION_PAPER' AND action='HOLD'
            AND julianday(decided_at)>=julianday('2026-12-16T03:00:00Z') AND julianday(decided_at)<julianday('2026-12-17T03:00:00Z')
            AND (decision_key LIKE '%:FUTUROS:%' OR decision_key LIKE '%:OPCIONES:%') LIMIT 2001"""):
            total+=1
            tag=key.split(":",6)
            sym,fam=tag[1:3]
            if fam not in ("FUTUROS","OPCIONES"):continue
            seen[fam][safe(why)]+=1
            if fam=="FUTUROS":
                if us(when)<1800000000:before1030+=1
                if why not in reasons or sym not in lanes:continue
            try:
                e=db.execute("""SELECT payload_sha256,CASE WHEN length(CAST(payload_json AS BLOB))<=131072 THEN payload_json END
                    FROM decision_evidence_snapshots WHERE decision_key=?""",(key,)).fetchone()
                assert e and e[1] and hashlib.sha256(e[1].encode()).hexdigest()==e[0]
                payload=json.loads(e[1]); q=payload["quote_used"]; f=payload["inputs_used"]
                assert payload["decision_key"]==key and payload["decision"]["action"]=="HOLD"
                assert (q["symbol"],q["asset_class"],q["observed_at"])==(sym,fam,when)
                if fam=="OPCIONES":
                    u=f.get("underlying_receipt") or {}
                    options.append([i,safe(sym),us(when),safe(why),safe(u.get("status")),list(map(safe,u.get("identity") or [])),
                       u.get("observation_only"),u.get("available_trades"),u.get("sample_count"),amount(q["bid"]),amount(q["ask"])])
                    continue
                sig=f["entry_signal_inputs"]; t=sig["temporal_contract"]; cut=sig["available_at"]
                lineage=f.get("performance_lineage") or {}
                sha=lineage.get("git_sha") or lineage.get("source_sha") or lineage.get("build_sha")
                seen["FUTURES_BUILD"][sha if re.fullmatch("[a-f0-9]{40}",str(sha)) else "UNKNOWN"]+=1
                seen["VISOR_MATCH"][str(all(p.get("visor_snapshot_matches") for p in sig['price_samples']))]+=1
                samples=sig["price_samples"]; ids=[x["source_row_id"] for x in samples]
                assert ids and all(type(n) is int and n>0 for n in ids) and len(ids)==t.get("samples",sig["samples"])<=64
                assert not book_clock_error(q,cut,book_seconds=maxage,trade_seconds=maxtrade)
                assert q["financial_contract"]==json.loads(json.dumps(asdict(CONTRACTS[sym]),default=str))
                assert us(when)<=us(cut)<=us(payload["decision_at"])
                digest=hashlib.sha256(json.dumps(ids,separators=(",",":")).encode()).hexdigest()
                lanes[sym]["decisions"].append([i,reasons.index(why),us(cut),us(when),us(q["trade_at"]),
                    us(q["a3_book_evidence"]["subscribed_at"]),amount(q["bid"]),amount(q["ask"]),amount(q["last"]),
                    t["minimum_samples"],t["lookback_limit_minutes"],t["maximum_gap_seconds"],len(ids),digest])
            except (ValueError,TypeError,KeyError,AssertionError,ArithmeticError,AttributeError) as exc:
                absent[fam+"."+type(exc).__name__]+=1
        assert total<=2000
        for sym,lane in lanes.items():
            if not lane["decisions"]:continue
            contract=json.dumps(asdict(CONTRACTS[sym]),default=str)
            for rid,ts,at,price,kind,origin_ok in db.execute("""SELECT id,trade_at,observed_at,last,last_kind,
                    source='PRODUCTION_PAPER' AND book_at=observed_at AND COALESCE(opening_block_reason,'')='' AND contract_json=?
                FROM market_snapshots INDEXED BY idx_snapshot_trade_window
                WHERE symbol=? AND asset_class='FUTUROS' AND settlement='INMEDIATA' AND currency='ARS'
                AND market='A3' AND metadata_source=? AND trade_at IS NOT NULL
                AND julianday(trade_at) BETWEEN julianday(?) AND julianday('2026-12-16T18:00:01Z') LIMIT 16001""",
                (contract,sym,SOURCE,origin)):
                event,received=us(ts),us(at)
                if not 0<=event<18_000_000_000:continue
                state=1
                try:
                    if kind=="TRADE" and event<=received:
                        price=amount(price)
                        state=0 if origin_ok else 2
                except (AssertionError,ArithmeticError,TypeError,ValueError):pass
                lane["snapshots"].append([rid,event,received,price if state!=1 else None,state])
            if len(lane["snapshots"])>=16000:
                absent["row_limit"]+=len(lane["decisions"]);lane.clear()
        out=dict(origin=origin,unit="us",status=["eligible","tombstone","invalid_binding"],reasons=reasons,
            counts=dict(seen),before1030=before1030,missing=absent,options=options,series=lanes,
            threshold_at_probe=amount(os.getenv("PAPER_SCORE_THRESHOLD","0.62")))
        # A deterministic time prefix retains every earlier revision needed for each decision.
        for upper in range(18000,0,-900):
            out["until_exclusive_us"]=upper*1000000
            for lane in lanes.values():
                if not lane:continue
                days=lane["decisions"]
                lane["decisions"]=[d for d in days if d[2]<upper*1000000]
                absent["size_limit"]+=len(days)-len(lane["decisions"])
                lane["snapshots"]=[r for r in lane["snapshots"] if r[2]<upper*1000000]
            if len(json.dumps(out,allow_nan=False).encode())<=490000:return out
        raise ValueError("FUTURES_REPLAY_LIMIT")
    deadline=time.monotonic()+10
    observe("futures_replay",futures_replay)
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
        work=(D(os.environ["PAPER_INITIAL_CAPITAL_ARS"])*D(os.getenv("PAPER_MAX_TOTAL_EXPOSURE_PCT",".60"))).quantize(D(".01"),rounding=ROUND_CEILING)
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
    def exit_history():
        from collections import Counter,defaultdict
        assert db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0]==1
        def metrics(s):
            base=dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]{1,24})",s))
            m=re.match(r"(\d+) errores de lectura",s)
            if m:base["read_errors"]=int(m.group(1))
            return base
        rows=db.execute("""SELECT id,decision_key,decided_at,symbol,reason FROM paper_decisions INDEXED BY idx_decision_hold_session
          WHERE source='PRODUCTION_PAPER' AND action='HOLD' AND julianday(decided_at)>=julianday('2026-12-16T03:00:00Z')
          AND julianday(decided_at)<=julianday(?) AND (reason LIKE 'EXIT_%' OR reason LIKE 'OPEN_%NEEDS_SUPERVISION%')
          ORDER BY julianday(decided_at),id LIMIT 601""",(now.isoformat(),)).fetchall()
        counts=defaultdict(Counter)
        result=dict(held=[],issues=Counter(),truncated=len(rows)>600,period=counts)
        for ident,key,at,symbol,reason in rows[:600]:
            p=key.split(":",6)
            if len(p)<6 or p[1]!=symbol:
                result["issues"]["NO_KEY"]+=1;continue
            one=dict(id=ident,at=stamp(at),sym=code(symbol),family=code(p[2]),why=safe(reason))
            result["held"].append(one)
            s=db.execute("""SELECT payload_sha256,CASE WHEN length(CAST(payload_json AS BLOB))<=131072 THEN payload_json END
              FROM decision_evidence_snapshots WHERE decision_key=?""",(key,)).fetchone()
            if not s or not s[1] or hashlib.sha256(s[1].encode()).hexdigest()!=s[0]:
                result["issues"]["NO_SNAPSHOT"]+=1;continue
            d=json.loads(s[1]); q=d["quote_used"]
            assert d["decision_key"]==key and d["decision"]["action"]=="HOLD" and q["symbol"]==symbol
            one.update(digest=s[0],observed=stamp(q["observed_at"]),decided=stamp(d["decision_at"]))
            if (d.get("source_sha")or d.get("candidate_sha")):one["same_build"]=(d.get("source_sha")or d.get("candidate_sha"))==sys.argv[1]
            z=d.get("inputs_used",{}).get("exit_signal_shadow") or {}
            if z.get("mode")=="SHADOW" and z.get("entry_authority") is False and z.get("decision_effect")=="NONE":
                one["shadow"]=whitelist(z,"state signal score reason samples diagnostic_error")
            e=d.get("inputs_used",{}).get("exit_admission")
            if not isinstance(e,dict) or e.get("reason")!=reason:
                result["issues"]["MISSING_EXIT_EVIDENCE"]+=1;continue
            tag=code(e.get("reader_state")) or "UNAVAILABLE"
            dt=datetime.fromisoformat(e["evaluated_at"]).astimezone(TZ)
            one.update(evaluated=dt.isoformat(),reader=tag,supervisor=code(e.get("supervisor_state")),
                pulse=stamp(e.get("reader_heartbeat_at")),timing=metrics(e.get("reader_detail") or ""))
            counts["before_1030" if (dt.hour,dt.minute)<(10,30) else "from_1030"][tag]+=1
        return result
    deadline=time.monotonic()+4
    observe("exit_history",exit_history)
    def capacity_history():
        from rc6_dynamic_universe import iol_capacity as a
        from datetime import timedelta
        out=[]
        cuts=["13:30:24.237852","13:31:54.238907","13:32:09.995495"]
        current=report.get("shadow_cut",{}).get("cut")
        if current:cuts+=[datetime.fromisoformat(current).astimezone(timezone.utc).strftime("%H:%M:%S.%f")]
        for instant in cuts:
            end=datetime.fromisoformat("2026-12-16T"+instant+"+00:00")
            if end>now:continue
            recent=a.read_cycles(db,through=end)
            cap=a.safe_iol_capacity(recent,as_of=end)
            assert cap["real_orders_sent"]==0 and not cap["production_limit_modified"]
            point=dict(cut=end.isoformat(),reason=[code(x) for x in cap["reason_codes"]],slots=cap["safe_limit"],cycles=[])
            out.append(point)
            previous=None
            for c in recent:
                v=dict(whitelist(c,"wire_attempts rate_limited_attempts authenticated subscribed funded_batch_limit"),
                     start=stamp(c.get("started_at")),end=stamp(c.get("finished_at")))
                point["cycles"].append(v)
                try:
                    current=a._configuration(c)
                    v.update(limit=current["funded_batch_limit"],follows=a._follows(previous,current) if previous else None)
                    previous=current
                except (ValueError,KeyError,TypeError) as exc:v["invalid"]=safe(str(exc))
        return dict(cuts=out,entry_authority=False)
    deadline=time.monotonic()+4
    observe("capacity_history",capacity_history)
    def rollover():
        assert local.date().isoformat()=="2026-12-16" and 10<=local.hour<12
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


    db.rollback()
    assert not db.in_transaction
    def source_matrix():
        import math
        import rc6_validation_dynamic as v
        from rc6_validation_projection import _freshness_pulse
        clock=datetime.now(timezone.utc)
        def summary(x):
            out={k:x[k] for k in ("available","fresh_total","target_total","observed","target","previous_keys","extra_keys",
                    "ambiguous_keys","missing_keys","unresolved_keys","generation") if type(x.get(k)) in (int,bool)}
            for k in ("observed_at","generation_started_at","last_capture_at"):
                if x.get(k):out[k]=stamp(x[k])
            for k in ("status","expected_session_date","date_ar","store_latest_date","universe_source"):
                if x.get(k):out[k]=safe(x[k])
            for k in ("depth_counts","missing_by_reason"):
                if isinstance(x.get(k),dict):out[k]={safe(a):b for a,b in x[k].items() if type(b)==int}
            return out
        fresh=_freshness_pulse(now=clock,release=marker)
        cache=v.iol_cache_path(path.parent.parent)
        result=dict(preopen=summary(fresh),snapshot=clock.isoformat(),rows=[],entry_authority=False)
        from rc6_validation_projection import _daily_evidence,snapshot_path
        ranked=_daily_evidence(None,now=clock,marker=marker)
        daily={code:dict(claim=safe(row.get("claim_status")),grade=safe(row.get("state")),
            counts=[row.get(k) for k in ("verified_count","required_count")],
            checks=[safe(a.get("status")) for a in (row.get("criteria_evidence") or {}).values() if isinstance(a,dict)])
            for code,row in ranked.get("milestones",{}).items() if re.fullmatch("M[0-9]{1,2}",code)}
        result.update(daily=summary(ranked),milestones=daily)
        proof=read_object(snapshot_path().parent/"preopen_freshness_rc6.json",max_bytes=4*1024**2)
        result.update(audit_state=safe(proof.get("state")),audit_time=stamp(proof.get("generated_at")))
        data=proof.get("metrics") or {}
        if fresh["available"] and proof.get("generated_at")==fresh["observed_at"]:
            rows=data["instrument_rows"]
            assert len(rows)==fresh["target_total"] and sum(k["freshness"]=="FRESH" for k in rows)==fresh["fresh_total"]
            assert len({tuple(r[k] for k in ("symbol","family","market","currency","settlement")) for r in rows})==len(rows)
            assert len(rows)<=10000 and all(k.get("expected_session_date")==fresh["expected_session_date"] for k in rows)
            result.update(series=[[*[safe(r[k]) for k in ("symbol","family","market","currency","settlement")],
                r["rows"],safe(r["last_date"]),safe(r["freshness"]),r["business_gap"]] for r in rows],
                freshness={safe(k):v for k,v in data["freshness_counts"].items() if type(v)==int})
        if not cache.exists():return dict(result,observation="NO_CACHE")
        inode=v.iol_cache_identity(cache)
        from rc6_validation_projection import _live_iol_evidence
        from rc6_shadow_runtime.checkpoint_parts import _JSONBlocks
        import codecs
        # Validate the small receipt against the current inode, then stream only
        # the fields actually consumed by the deployed IOL coverage function.
        result["size"]=inode[1]
        allowed=frozenset(("progress scheduled_symbols refreshed_at generation_started_at market term scheduled universe_fingerprint "
            "cycle_id source mode decision_effect symbols release universe_source symbol captured_at state quote provider_observed_at "
            "last ticker instrument_type family asset_type asset_class currency settlement settlement_code").split())|set(v.IDENTITY)
        def project(obj):
            return {k:x for k,x in obj.items() if k in allowed}
        def chunks(stream):
            decoded=codecs.getincrementaldecoder('utf-8')()
            count=0; stop=time.monotonic()+6
            while block:=stream.read(65536):
                count+=len(block)
                if count>inode[1] or time.monotonic()>stop:raise ValueError("IOL_AUDIT_READ_BUDGET")
                yield decoded.decode(block)
            assert count==inode[1]
            yield decoded.decode(b"",final=True)
        with os.fdopen(os.open(cache,os.O_RDONLY|os.O_NOFOLLOW),"rb") as stream:
            meta=os.fstat(stream.fileno())
            if [meta.st_ino,meta.st_size,meta.st_mtime_ns]!=inode:return dict(result,observation="GENERATION_CHANGED")
            x=_JSONBlocks(chunks(stream),project).read()
        clock=datetime.now(timezone.utc)
        bound=_live_iol_evidence(path.parent.parent,now=clock,marker=marker)
        exposed=bound.get("M2",{}).get("context_evidence",{}).get("iol_coverage")
        if v.iol_cache_identity(cache)!=inode:return dict(result,observation="GENERATION_CHANGED")
        clock=datetime.now(timezone.utc)
        c=v.iol_coverage_from_payload(x,now=clock,release=marker)
        result["coverage"]=summary(c)
        result["view_receipt"]=bool(exposed)
        result["coverage_matches"]=c==exposed if exposed else None
        if exposed:
            assert c==exposed
            result["read_criterion"]=safe(v.iol_read_check(c,bound["M1"]["criteria_evidence"],marker,clock)["status"])
        result["unbound"]=[safe(k.upper()) for k in c.get("unbound_release_fields",[])]
        if not c.get("target"):return dict(result,observation="UNVERIFIED_SOURCE")
        assert v.iol_exclusions_reconcile(c)
        assert c["target"]<=16000 and len(x["symbols"])<=40000
        first=v.instant(c['generation_started_at'])
        end=v.instant(x['refreshed_at'])
        bykey=defaultdict(list)
        for r in x["symbols"]:
            if isinstance(r,dict) and (r.get("market"),r.get("term"))==("BCBA","t1") and isinstance(r.get("symbol"),str):
                bykey[r["symbol"]].append(r)
        counts=Counter()
        for sym in x["progress"]["scheduled_symbols"]:
            recs=bykey[sym]
            why=key=native=received=None
            if not recs:why="ABSENT"
            elif len(recs)>1:why="DUPLICATE"
            elif recs[0].get("source")!=v.IOL_REST:why="SOURCE"
            else:
                rec,=recs
                received=v.instant(rec.get("captured_at"))
                quote=rec.get("quote") if isinstance(rec.get("quote"),dict) else {}
                native=v.instant(quote.get("provider_observed_at"))
                last=quote.get("last")
                if received and (received<first or received.astimezone(TZ).date()<end.astimezone(TZ).date()):why="PREVIOUS"
                elif not received or received>end:why="CAPTURE_CLOCK"
                elif rec.get("state")!="READY":why="UNAVAILABLE"
                elif not native or native>received:why="SOURCE_CLOCK"
                elif type(last) not in (int,float) or not math.isfinite(last) or last<=0:why="PRICE"
                else:
                    try:key=list(map(safe,v._canonical_identity(rec)))
                    except ValueError:why="IDENTITY"
            if why:counts[why]+=1
            result["rows"].append([safe(sym),why or "OBSERVED",key,received.isoformat() if received else None,
                                     native.isoformat() if native else None])
        assert dict(counts)==c["missing_by_reason"] and len(result["rows"])==c["target"]
        assert len(result["rows"])-sum(counts.values())==c["observed"]
        result.update(snapshot=clock.isoformat(),observation="RECONCILED",published=end.isoformat(),term="t1",market="BCBA")
        return result
    observe("source_matrix",source_matrix)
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
    assert coordinates["deployment_sha"] == "ed2d41ab621c51c541e8ca2b7d688e60eb07d49e" and coordinates["source_tree"] == "e308014261182503e5c12baf32cac50d44a2e2ee"
    assert coordinates["source_sha"] == "08f9a136deb51a80b087960865fd1d7a6cb4c71b" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:18f048888923e4749ffa0681db38df3de64f4720957bfa825849cf154503b532" and coordinates["attempt"]=="49800227920-1"
    from datetime import datetime
    transfer=coordinates["paper_exit_continuity"]
    assert transfer["native_prefixes_verified_after_start"] and transfer["writer_reserved_through_retire"]
    assert transfer["predecessor_source_sha"]=="db75e9d5721b9788bffb7c8568c47d098a664d0e" and transfer["predecessor_attempt"]=="49702472469-1"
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

    for key in ("shadow_cut","scan_cut","decisions_today"):
        if key not in report:missing.append(key)
    shadow=report.get("shadow_cut",{})
    summary("LIVE",{**{k:v for k,v in shadow.items() if k!="plans"},"plans":{k:{a:b for a,b in v.items() if a not in ("examples","retained_rows")} for k,v in shadow.get("plans",{}).items()}})
    scan=report.get("scan_cut",{})
    summary("SCAN",{**{k:v for k,v in scan.items() if k!="rows"},"rows":{k:[{a:b for a,b in v.items() if a not in ("details","pair_keys")} for v in vs] for k,vs in scan.get("rows",{}).items()}})
    decisions=report.get("decisions_today",{})
    summary("DECISIONS",{**{k:v for k,v in decisions.items() if k not in ("holds","intents","fills")},"intents":len(decisions.get("intents",[])),"fills":len(decisions.get("fills",[]))})
    if "source_matrix" not in report:missing.append("source_matrix")
    summary("SOURCES",{k:v for k,v in report.get("source_matrix",{}).items() if k not in ("rows","series")})

    for key in ("worker_evidence","deliveries","exposure_now","exit_check"):
        if key not in report:missing.append(key)
        summary(key.upper(),report.get(key))
    summary("FUNDS",{k:report.get(k) for k in ("budget","after_roll","review_clocks")})
    nav=report.get("fund_dates",{})
    if nav.get("runtime_receipt_match") is not True:missing.append("fund_prefix")
    summary("PREFIX",{k:nav.get(k) for k in ("runtime_receipt_match","prior_liabilities","prior_events","selected")})
    for row in nav.get("records",[]):
        summary("NAV",row)
    if "capacity_history" not in report:missing.append("capacity_history")
    if "fi_proof" not in report:missing.append("fi")
    if "venue_review" not in report:missing.append("venue")
    if "merv" not in report:missing.append("etf")
    if "futures_replay" not in report:missing.append("deriv")
    if "caucion_proof" not in report:missing.append("caucion")
    if "exit_history" not in report:missing.append("exit_decisions")
    if "fi_proof" in report:
        fw=report["fi_proof"]
        summary("FIXED_INCOME",{k:v for k,v in fw.items() if k not in ("rows","positions","movements","funds") and type(v) not in (list,dict)})
    if "futures_replay" in report:
        ds=report["futures_replay"]
        summary("DERIVATIVES",{k:v for k,v in ds.items() if k not in ("options","series")})
    if "merv" in report:summary("ETF",report["merv"])
    if "venue_review" in report:summary("VENUE",report["venue_review"])
    sched=receipt["schedule"]
    summary("T10",sched.get("scheduled"))
    summary("GATE",report["gate_ten"])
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
