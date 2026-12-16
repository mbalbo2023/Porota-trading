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
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert "2026-12-16T08:00"<=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-16T10:00"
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
        return dict(polls=small,status=safe(receipt["status"]),at=stamp(receipt["observed_at"]),segments=receipt["segments"],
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
            if isinstance(read,dict):
                proof["exact_day_requested"]=read.get("requested_valuation_date")==date
                diagnostic=read.get("normalization_diagnostic")
                if isinstance(diagnostic,dict) and valid_normalization_diagnostic(diagnostic):
                    proof["diagnostic"]=safe(diagnostic.get("specific_validation_reason"))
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
            items.append(dict(symbol=safe(sym),events_today=observed_events,credits=len(payouts),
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
        book=fund_risk_snapshot(None,"ARS",now,connection=db)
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
        return dict(measured_at=stamp(row[0]),cash=str(Decimal(row[1])),pending=str(Decimal(row[2])),delta_cash=str(delta),
            equity=str(Decimal(row[3])),base=str(Decimal(row[4])) if row[4] else None,nominal_soft=str(soft) if soft else None,
            current_state=safe(row[5]),latched=bool(row[6]),active_principal=str(total),outside_mandate_held=str(outside),
            exposures={k:str(v) for k,v in book.items() if isinstance(v,Decimal)},stale=book["stale"],committed=str(book["committed"]),redeeming=str(book["redeeming"]),proof=proof)
    deadline=time.monotonic()+4
    observe("after_roll",committed_after_roll)
    def mark_day():
        from bs_instrument_contracts import utc_microseconds
        from rc6_fund_paper_runtime import validate_native_lifecycle
        from rc6_paper_family_lifecycle import fund_risk_snapshot
        from rc6_fund_nav_history import business_date
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        db.create_function("rc6_instant_us",1,utc_microseconds,deterministic=True)
        settle=business_date(local.date(),-1).isoformat()
        current=db.execute("SELECT state,baseline_equity,evaluated_at FROM paper_daily_risk WHERE currency='ARS' AND day=?",(local.date().isoformat(),)).fetchone()
        mark=db.execute("SELECT state,stale_positions,measured_at FROM paper_valuation_quality WHERE currency='ARS'").fetchone()
        rows=db.execute("SELECT lifecycle_id,instrument,state FROM paper_family_lifecycle WHERE family='FCI' AND currency='ARS' AND state<>'REDEEMED' LIMIT 40").fetchall()
        dates={}
        for key,sym,st in rows:
            check=validate_native_lifecycle(db,key,now)
            dates[safe(sym)]=(check.get("mark") or {}).get("valuation_date")
        result=dict(required=settle,marks=dates,stale=[k for k,v in dates.items() if v and v<settle],
            risk_state=safe(current[0]),has_base=current[1] is not None,risk_at=stamp(current[2]),
            quality=safe(mark[0]),stale_positions=mark[1],measured=stamp(mark[2]),
            open_spot=db.execute("SELECT COUNT(*) FROM paper_positions WHERE currency='ARS' AND status='OPEN'").fetchone()[0])
        try:
            snap=fund_risk_snapshot(None,"ARS",now,connection=db)
            result["projection"]=[bool(snap[k]) for k in ("stale","unpriced")]
        except Exception as exc:
            result["projection_error"]=type(exc).__name__
        return result
    deadline=time.monotonic()+3
    observe("mark_day",mark_day)
    def rollover():
        assert local.date().isoformat()=="2026-12-16" and 8<=local.hour<10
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
            asof=stamp(at),prior_cash_matches=Decimal(cash)==Decimal("834674.611680"),
            prior_receivables_match=Decimal(waiting)==Decimal("57424.462200"),
            events={safe(k):n for k,n in events})
    deadline=time.monotonic()+3
    observe("rollover",rollover)


    def dated_exit_sample():
        """Fixed, independent 30-minute marks. No reconstruction of fills or calls to a provider."""
        from datetime import timedelta
        from bisect import bisect_right
        from be_paper_engine import PaperStore
        from rc6_fixed_income_iol_evidence import iol_quote_book_fields
        from rc6_shadow_runtime.debt_execution import HORIZON
        from bs_instrument_contracts import aware_datetime
        assert db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0] == 1
        age=int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS","120"))
        assert HORIZON==timedelta(minutes=30) and age==120
        by_id=defaultdict(list)
        for did,dt,key,symbol,gt in db.execute("""SELECT d.id,d.decided_at,d.decision_key,d.symbol,g.evaluated_at
                FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents
                JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key AND g.symbol=d.symbol
                WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND (d.action||'')='BUY'
                  AND d.decided_at>=? AND d.decided_at<? AND g.reason='FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY'
                ORDER BY d.id LIMIT 452""",("2026-12-15T03:00:00+00:00","2026-12-16T03:00:00+00:00")):
            parts=key.split(":",6)
            assert dt==gt and safe(symbol)==symbol==parts[1] and parts[2] in ("OBLIGACIONES","BONOS")
            assert parts[3:5]==["A-24HS","ARS"]
            at=aware_datetime(dt)
            assert at.astimezone(TZ).date().isoformat()=="2026-12-15"
            by_id[(symbol,parts[2],"BYMA","ARS","A-24HS")].append((did,at,at+HORIZON))
        count=sum(map(len,by_id.values()))
        if count!=451 or len(by_id)!=40:
            return dict(state="NO_VERIFICADO",reason="ORIGINAL_COHORT_MISMATCH",count=count,instruments=len(by_id))
        out=[]
        scan=Counter()
        for identity,windows in sorted(by_id.items()):
            symbol,family,market,currency,term=identity
            begin=min(x[2] for x in windows)-timedelta(seconds=age)
            end=max(x[2] for x in windows)
            rows=db.execute("""SELECT id,observed_at FROM market_snapshots INDEXED BY idx_snapshot_identity
                WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
                  AND source='PRODUCTION_PAPER' AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?)
                ORDER BY id DESC LIMIT 4097""",(symbol,family,term,currency,market,begin.isoformat(),end.isoformat())).fetchall()
            scan["considered"]+=len(rows)
            points=sorted((aware_datetime(r[1]),r[0]) for r in rows)
            times=[x[0] for x in points]
            for did,at,review in windows:
                item=dict(id=did,symbol=symbol,family=family,decision=at.isoformat(),review=review.isoformat())
                out.append(item)
                if len(rows)>4096:
                    item["status"]="ROW_BUDGET"
                    continue
                i=bisect_right(times,review)-1
                if i<0 or review-times[i]>timedelta(seconds=age):
                    item["status"]="NO_RECENT_RECEIPT"
                    continue
                seen,rid=points[i]
                if i>0 and times[i-1]==seen:
                    item["status"]="SIMULTANEOUS_RECEIPTS"
                    continue
                try:
                    # No search backwards for a better bid if the latest quote fails.
                    row=db.execute("SELECT * FROM market_snapshots WHERE id=?",(rid,)).fetchone()
                    q=PaperStore.quote_from_snapshot(row)
                    consumer=q.iol_native_rest_book["consumer"]
                    assert consumer.upper() in ("SCANNER","EXIT_READER")
                    iol_quote_book_fields(q,identity,consumer=consumer)
                    assert q.contract.key==identity and aware_datetime(q.observed_at)==seen
                    assert re.fullmatch("[a-f0-9]{64}",q.iol_native_rest_book["receipt_sha256"])
                    if q.time_error(review,max_age_seconds=age):
                        item["status"]="STALE_OR_UNVERIFIED_CLOCK"
                        continue
                    assert at<aware_datetime(q.book_at)<=seen<=review and 0<q.bid<=q.ask and q.bid_size>0
                    item.update(status="QUOTED",received=seen.isoformat(),book=stamp(q.book_at),
                                bid=str(q.bid),bid_size=str(q.bid_size),multiplier=str(q.contract.cash_multiplier),
                                minimum=str(q.contract.minimum_quantity),step=str(q.contract.quantity_step),
                                consumer=consumer.upper(),evidence=q.iol_native_rest_book["receipt_sha256"])
                except (ValueError,TypeError,KeyError,AssertionError,ArithmeticError,AttributeError) as exc:
                    item.update(status="BOOK_UNVERIFIED",error=type(exc).__name__)
        assert len(out)==len({x["id"] for x in out})==451 and db.total_changes==0
        return dict(count=count,instruments=len(by_id),age=age,scan=scan,rows=out,
                    counts=Counter(x["status"] for x in out))
    deadline=time.monotonic()+6
    observe("exit_sample",dated_exit_sample)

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
                item=fields(d,"unit state exit_code failure_signature reason phase preopen_red_checks preopen_red_reasons")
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
    assert coordinates["deployment_sha"] == "ef02acfae219aefa06a0ec576c1bd0d0764a068d" and coordinates["source_tree"] == "83606834e13aac65d8f88ea2bca8bd2a6d674368"
    assert coordinates["source_sha"] == "db75e9d5721b9788bffb7c8568c47d098a664d0e" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:a75ed1d6eb31287ce3cd403d525a02f1facda8a44af9897f9adc645eb2560e6c" and coordinates["attempt"]=="49702472469-1"
    from datetime import datetime
    transfer=coordinates["paper_exit_continuity"]
    assert transfer["native_prefixes_verified_after_start"] and transfer["writer_reserved_through_retire"]
    assert transfer["predecessor_source_sha"]=="0b2dc2e64e09787456e8f998cda58499df98b2f0" and transfer["predecessor_attempt"]=="49691511096-1"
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
    required={35:("performance_progress","rollover","review_clocks","after_roll","mark_day","budget","fund_dates","scheduler")}
    pages={z["page"]:z["report"] for z in receipt["chunks"]}
    for page,keys in required.items():
        missing.extend(str(page)+"/"+k for k in keys if k not in pages.get(page,{}))
    if receipt["chunks"][0]["real_orders_sent"]!=0:missing.append("safety")
    report=pages[35]
    def summary(name,data):
        print(name,json.dumps(data,sort_keys=True,allow_nan=False,separators=(",",":")))
    summary("CUT",{k:receipt[k] for k in ("postflight","operating_mode","execution_mode","orders_guard","shadow_isolated","provider_requests","roles_running","scheduler_lock_seconds","deployment_sha","source_tree")})
    summary("SESSION",{k:report.get(k) for k in ("check","scheduler","weekday","spot","futures","rollover","performance_progress")})
    summary("FUNDS",{k:report.get(k) for k in ("budget","after_roll","review_clocks","mark_day")})
    nav=report.get("fund_dates",{})
    if nav.get("runtime_receipt_match") is not True:missing.append("fund_prefix")
    summary("PREFIX",{k:nav.get(k) for k in ("runtime_receipt_match","prior_liabilities","prior_events","selected")})
    for row in nav.get("records",[]):
        summary("NAV",row)
    sched=receipt["schedule"]
    sample=report.get("exit_sample",{})
    summary("EXIT_SAMPLE",{k:v for k,v in sample.items() if k!="rows"})
    if len(sample.get("rows",[]))!=451:missing.append("exit_sample")
    summary("T10",sched.get("scheduled"))
    summary("TIMERS",{k:{a:v for a,v in u.items() if a in {"LastTriggerUSec","NextElapseUSecRealtime","ActiveState","Result","ExecMainStatus","ExecMainExitTimestamp"}} for k,u in sched.get("units",{}).items()})
    last={}
    for record in sched.get("journal",{}).get("receipts",[]):
        last[(record.get("unit"),record.get("phase"))]=record
    for r in last.values():summary("WORKER",r)
    summary("LOGS",{k:receipt["logs"].get(k) for k in ("counts","sqlite_contention","performance","health_contention")})
    assert receipt["postflight"]["orders"]==0
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
