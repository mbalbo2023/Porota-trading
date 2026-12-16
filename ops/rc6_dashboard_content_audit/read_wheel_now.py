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
assert "2026-12-15T18:45"<=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-16T08:00"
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
    start="2026-12-15T13:30:00+00:00"
    def p2_clock():
        from di_caucion_cash_sweep_runtime_hf6 import configured_paper_schedule,paper_sweep_enabled
        schedule=configured_paper_schedule(now) or {}
        state=db.execute("SELECT heartbeat_at,state,code,real_orders_sent,last_attempt_at FROM paper_caucion_cash_sweep_state WHERE id=1").fetchone()
        assert state[3]==0 and db.execute("PRAGMA query_only").fetchone()[0]==1
        worker=[stamp(state[0]),safe(state[1]),safe(state[2]),stamp(state[4])]
        def subset(d,keys):
            return {k:(v if type(v) in (int,bool,float) else safe(v)) for k in keys.split() if (v:=d.get(k)) is not None}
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
                    reason=safe(z.get("book_reason")),read_reason=safe(z.get("read_reason")),resolution=safe(z.get("first_level_resolution")),
                    comparison=subset(z.get("first_level_comparison") or {},"rows bid_count ask_count bid_diff ask_diff parsed_rows_sha256"),
                    bid=z.get("bid") is True, ask=z.get("ask") is True)
               for z in audit.get("terms",[])[:12] if isinstance(z,dict)]
        return dict(sweep=paper_sweep_enabled(),worker=worker,clocks={k:v.isoformat() for k,v in schedule.items() if isinstance(v,datetime)},cut=now.isoformat(),attempt_at=stamp(audit.get("cycle_at")),terms=terms,state=safe(snap.get("section_states",{}).get("caucion:ARS")),reference=when,
                    failure=safe(audit.get("failure")),qualified=len(offers),holds=list(map(safe,holds))[:15],attempts=attempts,
                    open_count=db.execute("select count(*) from paper_cauciones where status='OPEN'").fetchone()[0])
    observe("cash_window",p2_clock)
    db.rollback()
    deadline=time.monotonic()+3
    def txar_close():
        # Redacted receipt for the position observed by #218. A CARRY or EXIT
        # decision, an intent and a filled sale are separate facts.
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        rows=db.execute("""SELECT p.*,i.state AS intent,i.cause AS intent_cause,
                  i.supervised_at AS supervised,c.decision AS carry,c.evaluated_at AS reviewed,
                  c.resume_at,c.deadline_at,c.receipt_json
           FROM paper_positions p LEFT JOIN paper_exit_intents i USING(paper_id)
           LEFT JOIN paper_spot_carry c USING(paper_id)
           WHERE p.source='PRODUCTION_PAPER' AND p.asset_class='ACCIONES'
           AND p.symbol='TXAR' AND julianday(p.opened_at)=julianday(?) LIMIT 2""",
           ("2026-12-15T14:15:11.325004+00:00",)).fetchall()
        assert len(rows)==1
        p=rows[0]
        assert (p['currency'],p['market'])==('ARS','BYMA')
        assert datetime.fromisoformat(p['opened_at'])==datetime.fromisoformat('2026-12-15T14:15:11.325004+00:00')
        key=p['paper_id']
        terms=json.loads(p['features_json']).get('exit_policy') or {}
        fills=db.execute("""SELECT side,filled_at,quantity,price,costs FROM paper_fills
                  WHERE paper_id=? AND source='PRODUCTION_PAPER' ORDER BY id LIMIT 129""",(key,)).fetchall()
        assert 0<len(fills)<=128 and fills[0]['side']=='BUY_SIMULATED'
        assert all(r['side']=='SELL_SIMULATED' for r in fills[1:])
        assert all(Decimal(r['quantity'])>0 and Decimal(r['price'])>0 for r in fills)
        assert Decimal(fills[0]['quantity'])==Decimal(p['quantity']) and fills[0]['filled_at']==p['opened_at']
        assert Decimal(fills[0]['price'])==Decimal(p['entry_price']) and Decimal(fills[0]['costs'])==Decimal(p['entry_cost'])
        sales=fills[1:]
        sold=sum((Decimal(r['quantity']) for r in sales),Decimal(0))
        assert sold<=Decimal(p['quantity'])
        done=p['status']=='CLOSED'
        matched=False
        if done and sales:
            gross=sum(((Decimal(r['price'])-Decimal(p['entry_price']))*Decimal(r['quantity']) for r in sales),Decimal(0))
            fees=sum((Decimal(r['costs']) for r in sales),Decimal(0))
            matched=(sold==Decimal(p['quantity']) and sales[-1]['filled_at']==p['closed_at']
                     and gross==Decimal(p['gross_pnl']) and fees==Decimal(p['exit_cost'])
                     and gross-fees-Decimal(p['entry_cost'])==Decimal(p['net_pnl']))
        carry=json.loads(p['receipt_json'] or '{}')
        bound=None
        if p['carry']:
            bound=(carry.get('decision')==p['carry'] and carry.get('evaluated_at')==p['reviewed']
                and all(carry.get('identity',{}).get(k)==p[k] for k in ('paper_id','asset_class','symbol','opened_at','market','currency','settlement'))
                and bool(db.execute("""SELECT 1 FROM paper_events WHERE event_type='PAPER_SPOT_CARRY'
                   AND paper_id=? AND detail=? AND julianday(event_at)=julianday(?) LIMIT 1""",
                   (key,p['receipt_json'],p['reviewed'])).fetchone()))
        return dict(state=safe(p['status']),opened_at=stamp(p['opened_at']),closed_at=stamp(p['closed_at']),
                intent=safe(p['intent']),intent_cause=safe(p['intent_cause']),supervised=stamp(p['supervised']),
                disposition=safe(terms.get('eod_disposition')),review_at=stamp(terms.get('eod_at')),
                reviewed_at=stamp(p['reviewed']),decision=safe(p['carry']),reason=safe(carry.get('reason')),
                decision_bound=bound,resume=stamp(p['resume_at']),deadline=stamp(p['deadline_at']),
                close_reason=safe(p['close_reason']),sale_count=len(sales),
                full_quantity_sold=sold==Decimal(p['quantity']),closed_and_reconciled=matched)

    def native_funds():
        # Use only the validator of the installed source. The successor must
        # still bind its own deployment, journal prefix and owner at promotion.
        from rc6_fund_paper_runtime import validate_native_lifecycle
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        data=db.execute("""SELECT lifecycle_id, state, updated_at, metadata_json
               FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'
               ORDER BY lifecycle_id LIMIT 33""").fetchall()
        assert len(data)<=32
        records=[]
        for key,current,updated,metadata in data:
            chain=db.execute("""SELECT occurred_at,to_state,detail_json FROM paper_family_lifecycle_events
                       WHERE lifecycle_id=? ORDER BY rowid LIMIT 257""",(key,)).fetchall()
            assert 0<len(chain)<=256
            valid=validate_native_lifecycle(db,key,now)
            assert chain[-1]['to_state']==current==valid['state']
            assert chain[-1]['occurred_at']==updated and chain[-1]['detail_json']==metadata
            assert all(datetime.fromisoformat(row['occurred_at'])<=now for row in chain)
            records.append(dict(symbol=safe(valid['entry']['symbol']),state=safe(current),events=len(chain),
                  paid=str(-Decimal(db.execute("SELECT amount FROM paper_family_lifecycle_events WHERE lifecycle_id=? AND to_state='SUBSCRIBE_REQUESTED'",(key,)).fetchone()[0])),
                  entered=stamp(chain[0]['occurred_at']),latest=stamp(updated),
                  due_date=safe(json.loads(metadata).get('due_date')) if current=='REDEEM_REQUESTED' else None))
        return dict(checked=len(records),events=sum(item['events'] for item in records),records=records)
    db.execute("BEGIN")
    observe("txar_close",txar_close)
    observe("native_funds",native_funds)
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
            items.append(dict(symbol=safe(sym),state=safe(st),requested_day=safe(date),before=len(prior),after=len(events),
                before_state=safe(prior[-1]['to_state']) if prior else None,
                attempt=proof,clock=safe(pending.get("obligation_clock")),nav=safe(pending.get("obligation_nav")),
                due_date=safe(pending.get("redemption_due_date")),applied=safe(mark.get("valuation_date")),
                known=stamp(mark.get("known_at")),native_time=stamp(mark.get("provider_bar_at")),
                confirmation=safe(conf.get("match")),first=stamp(conf.get("first_received_at"))))
        inventory=ref.get("fci_nav_reads",{}) or {}
        assert len(inventory)<=5000
        by_read=Counter()
        t0=datetime.fromisoformat("2026-12-15T23:09:14+00:00")
        t1=datetime.fromisoformat("2026-12-15T23:15:48+00:00")
        for info in inventory.values():
            if not isinstance(info,dict) or not info.get("attempted_at"):continue
            if t0<=datetime.fromisoformat(info["attempted_at"])<t1:
                by_read[".".join((safe(info.get(k))or"EMPTY")for k in ("state","stage","reason"))]+=1
        hash_value=digest_of(prefix)
        return dict(snapshot_at=now.isoformat(),source_window_latest=by_read,active_digest=digest_of(active),records=items,selected=plan,cut=cut.isoformat(),prior_liabilities=len(prefix),
                    prior_events=sum(i[1] for i in prefix),sha256=hash_value,
                    runtime_receipt_match=hash_value==sys.argv[7] if sys.argv[7] else None)
    observe("fund_dates",fund_dates)
    report["model_events"]=[[safe(k),n,m] for k,n,m in db.execute("""SELECT to_state,COUNT(*),SUM(CASE WHEN json_extract(detail_json,'$.execution')='SIMULATION' THEN 1 ELSE 0 END) FROM paper_family_lifecycle_events WHERE family='FCI' AND lifecycle_id GLOB 'paper-fci-parking:v1:*' AND to_state<>'SUBSCRIBE_REQUESTED' GROUP BY to_state""")]
    def treasury_ledger():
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
        daily=db.execute("SELECT state,baseline_equity,evaluated_at,latched_at FROM paper_daily_risk WHERE day=? AND currency='ARS'",("2026-12-15",)).fetchone()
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
    observe("treasury_ledger",treasury_ledger)
    def repo_cash_by_due():
        from decimal import ROUND_CEILING
        from di_caucion_cash_sweep_runtime_hf6 import paper_schedule, obligation_snapshot_from_ledger, required_reserve
        from porota_mode_manager import PAPER_DEFAULTS
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        initial,share=(Decimal(os.getenv(k,PAPER_DEFAULTS[k])) for k in ("PAPER_INITIAL_CAPITAL_ARS","PAPER_MAX_TOTAL_EXPOSURE_PCT"))
        assert initial>0 and 0<share<=1
        floor=(initial*share).quantize(Decimal(".01"),rounding=ROUND_CEILING)
        row=db.execute("""SELECT e.id,e.measured_at,e.cash,e.pending_proceeds,c.initial_capital FROM paper_equity_by_currency e
              JOIN paper_equity_reconciliation r ON r.currency=e.currency AND r.equity_id=e.id
              JOIN paper_risk_capital c ON c.currency=e.currency WHERE e.currency='ARS'""").fetchone()
        assert row and Decimal(row[4])==initial and datetime.fromisoformat(row[1])<=now
        cursor=datetime.fromisoformat(row[1]).astimezone(TZ)
        cash=Decimal(row[2]);rows=[]
        for step in range(3):
            calendar_row=paper_schedule(cursor)
            if not calendar_row:break
            cursor=calendar_row["liquidity_deadline"]
            snapshot=obligation_snapshot_from_ledger(None,observed_at=now,liquidity_deadline=cursor,connection=db)
            reserve=required_reserve(snapshot,currency="ARS",liquidity_deadline=cursor)
            rows.append(dict(due=cursor.isoformat(),obligations=str(reserve),operating_floor=str(floor if step else 0),
                        uncommitted_at_mark=str(max(Decimal(0),cash-reserve-(floor if step else 0)))))
        return dict(initial=str(initial),max_total_fraction=str(share),p7=row[0],measured_at=stamp(row[1]),
                    cash=str(cash),unsettled_excluded=str(Decimal(row[3])),sessions=rows,entry_authority=False)
    deadline=time.monotonic()+2
    observe("repo_cash_by_due",repo_cash_by_due)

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
        span=("2026-12-15T03:00:00+00:00","2026-12-16T03:00:00+00:00")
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
        return dict(day="2026-12-15",buys=len(purchases),holds=len(h),malformed=invalid,initial=status,
             by_lane={k:dict(actions=counts,top=reasons[k].most_common(5)) for k,counts in buckets.items()},
             catalog_rows_by_market_only=book,canonical=sorted(CANONICAL_PAPER_FAMILIES),
             shadow={k:family_role(k)[0] for k in EXPLORATORY_FAMILIES},entry_authority=False)
    deadline=time.monotonic()+4
    observe("venue_review",venue_review)

    def realized_clocks():
        from rc6_fund_paper_runtime import validate_native_lifecycle
        from bt_caucion_paper import paper_caucion_economic_projection,CaucionBook
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        assert not db.execute("SELECT 1 FROM paper_future_positions LIMIT 1").fetchone()
        assert not db.execute("SELECT 1 FROM paper_fi_cash_entries LIMIT 1").fetchone()
        pnl=defaultdict(Decimal)
        times=defaultdict(dict)
        def record(unit,kind,when,value):
            assert unit in ("ARS","USD_MEP","USD","USD_CCL")
            at=datetime.fromisoformat(when)
            assert at<=now and value.is_finite()
            times[unit][kind]=max(times[unit].get(kind,at),at)
            pnl[unit]+=value
        spot=db.execute("SELECT currency,net_pnl,closed_at,status FROM paper_positions LIMIT 1001").fetchall()
        assert 0<len(spot)<=1000 and all(r[3]=="CLOSED" or (r[3]=="CANCELLED_ADMIN" and Decimal(r[1] or "0")==0) for r in spot)
        for unit,value,when,status in spot:
            record(unit,"closed",when,Decimal(value if status=="CLOSED" else 0))
        repos=[dict(r) for r in db.execute("SELECT * FROM paper_cauciones LIMIT 129")]
        assert len(repos)<=128
        for r in paper_caucion_economic_projection(db,repos,as_of=now) if repos else []:
            assert CaucionBook.state_at(r,now)=="MATURED"
            record(r["currency"],"repo",r["settled_at"],Decimal(r["gross_interest"])-Decimal(r["total_fees"]))
        funds=db.execute("SELECT lifecycle_id,currency,state,updated_at FROM paper_family_lifecycle WHERE family='FCI' LIMIT 257").fetchall()
        assert len(funds)<=256
        for key,unit,st,when in funds:
            native=validate_native_lifecycle(db,key,now)
            assert st==native["state"]
            record(unit,"redeemed" if st=="REDEEMED" else "pending",when,native["realized"] if st=="REDEEMED" else Decimal(0))
        result={}
        for unit,clocks in times.items():
            row=db.execute("SELECT measured_at,realized_pnl FROM paper_equity_by_currency WHERE currency=? ORDER BY id DESC LIMIT 1",(unit,)).fetchone()
            result[unit]=dict(clocks={k:v.isoformat() for k,v in clocks.items()},
                 measured=stamp(row[0]) if row else None,same_realized=bool(row and Decimal(row[1])==pnl[unit]),
                 covers_all=bool(row and max(clocks.values())<=datetime.fromisoformat(row[0])<=now))
            cutoff=datetime.fromisoformat("2026-12-15T23:16:10.506735+00:00")
            samples=[(i,datetime.fromisoformat(t),Decimal(r)) for i,t,r in db.execute(
                "SELECT id,measured_at,realized_pnl FROM paper_equity_by_currency WHERE currency=? ORDER BY id DESC LIMIT 3000",(unit,))]
            def sample(items):
                if not items:return None
                i,at,r=items[0]
                return dict(id=i,at=at.isoformat(),matches=r==pnl[unit],covers=at>=max(clocks.values()),
                    covers_cash=at>=max(v for k,v in clocks.items() if k!="pending"))
            result[unit]["retrospective"]=dict(cutoff=cutoff.isoformat(),before=sample([x for x in samples if x[1]<=cutoff]),
                after=sample([x for x in reversed(samples) if x[1]>cutoff]))
            from rc6_paper_retrospective import _realized_at_cutoff
            class Reader:
                conn=db
                def check(self):
                    if time.monotonic()>deadline: raise TimeoutError
            event=max(v for k,v in clocks.items() if k!="pending")
            if event<=cutoff:
                observed=_realized_at_cutoff(Reader(),unit,event,cutoff,pnl[unit])
                result[unit]["engine_at_prior_cutoff"]=observed
                assert datetime.fromisoformat(observed["measured_at"])<=cutoff
            result[unit]["engine_now"]=_realized_at_cutoff(Reader(),unit,event,now,pnl[unit])
        return dict(spot=len(spot),repos=len(repos),funds=len(funds),currencies=result)
    deadline=time.monotonic()+3
    observe("realized_clocks",realized_clocks)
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
    def source_coverage():
        from types import SimpleNamespace
        from rc6_fixed_income_paper_model import reference_snapshot
        from rc6_fund_nav_history import observed_history,valuation_complete
        ref=reference_snapshot(SimpleNamespace(path=path))
        reads=ref.get("fci_nav_reads") or {}
        assets=ref.get("fci_asset_references") or {}
        histories=ref.get("fci_nav_histories") or {}
        clock=datetime.fromisoformat(sys.argv[4])
        proof_day=local.date().isoformat()
        native={}; other=Counter(); since=Counter(); refresh=Counter()
        starts=datetime.fromisoformat("2026-12-15T20:38:45+00:00")
        ends=datetime.fromisoformat("2026-12-15T20:39:59+00:00")
        for symbol,receipt in reads.items():
            code="/".join(safe(receipt.get(k)) or "-" for k in ("stage","state","reason"))
            seen=datetime.fromisoformat(receipt["attempted_at"])
            if symbol not in assets:other[code]+=1
            if clock<=seen<=now:since[code]+=1
            if starts<=seen<ends:refresh[code]+=1
        for symbol,a in assets.items():
            if not isinstance(a,dict) or a.get("currency")!="ARS":continue
            history=histories.get(symbol)
            try:
                marks=observed_history(history,symbol,"ARS",now) if history else {}
            except (KeyError,TypeError,ValueError,AttributeError):
                native[safe(symbol)]={"history":"UNVERIFIED"}
                continue
            receipt=reads.get(symbol) or {}
            rejection=receipt.get("nav_close_rejection") or {}
            exact=marks.get(proof_day,{})
            native[safe(symbol)]=dict(last=safe(max(marks,default=None)),known=stamp(exact.get("known_at")),
                requested=safe(receipt.get("requested_valuation_date")),attempt=stamp(receipt.get("attempted_at")),
                state=safe(receipt.get("state")),reason=safe(receipt.get("reason")),provider_at=stamp(exact.get("provider_bar_at")),
                clock_rejected=stamp(rejection.get("provider_bar_at")),
                confirmed=safe((exact.get("nav_confirmation") or {}).get("match")))
        return dict(eligible=valuation_complete(local.date(),now),symbols=len(assets),reads=len(reads),last_by_code=other,
                    since_install=since,prior_299_recovery_window=refresh,native_ars=native)
    observe("source_coverage",source_coverage)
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
    db.rollback()
    deadline=time.monotonic()+3
    dates=["2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"]
    db.execute("BEGIN")
    deadline=time.monotonic()+15
    current_contracts=[]
    def debt_lots():
        from rc6_fixed_income_paper_model import reference_snapshot, nominal_terms, digest as terms_digest
        from bs_instrument_contracts import InstrumentContract
        from types import SimpleNamespace
        source=reference_snapshot(SimpleNamespace(path=path))
        lots=[]
        for did,dt,key,symbol,why,gdt,j in db.execute("""SELECT d.id,d.decided_at,d.decision_key,d.symbol,g.reason,g.evaluated_at,
                CASE WHEN length(g.detail_json)<1048576 THEN g.detail_json END
            FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents
            JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key AND g.symbol=d.symbol
            WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND (d.action||'')='BUY'
              AND d.decided_at>=? AND g.reason LIKE '%REVIEWED_LOT_EXCEEDS_CAPACITY%' ORDER BY d.id LIMIT 1001""",(start,)):
            parts=key.split(":",6)
            assert dt==gdt and len(parts)>=6 and parts[1]==symbol
            if datetime.fromisoformat(dt).astimezone(TZ).date().isoformat()!="2026-12-15":continue
            attr=json.loads(j or '{}')
            diag=attr.get("size_diagnostics") or {}
            lot=dict(id=did,t=stamp(dt),sym=safe(symbol),family=safe(parts[2]),settlement=safe(parts[3]),
                currency=safe(parts[4]),reason=safe(why))
            def number(v):
                return str(v) if re.fullmatch(r'-?[0-9]{1,26}(?:[.][0-9]{1,42})?(?:E[+-]?[0-9]{1,2})?',str(v)) else None
            for k in "reviewed_quantity_vn max_quantity_vn quantity_step qty_by_risk qty_by_cash qty_by_liquidity qty_by_position_cap qty_by_total_cap per_trade_risk_budget concurrent_risk_remaining".split():
                lot[k]=number(diag.get(k))
            for k in ("binding_limits","insufficient_limits"):
                lot[k]=[safe(v.upper()) for v in diag.get(k,[]) if v in ("cash","risk","liquidity","position_cap","total_cap")]
            plan=attr.get("fixed_income_exit_plan") or {}
            model=attr.get("model_entry") or {}
            detail=model.get("detail") or {}
            lot.update(ask=number(detail.get("ask")),entry_cash=number(model.get("entry_cash")),lot_vn=number(detail.get("lot_vn")),
                plan_vn=number(plan.get("quantity_vn")),model_vn=number(detail.get("quantity_vn")))
            proof=attr.get("fixed_income_runtime_evidence") or {}
            def fingerprint(v):
                return v if isinstance(v,str) and re.fullmatch("[a-f0-9]{64}",v) else None
            lot.update(nominal_source_reference=fingerprint(str(proof.get("nominal_source_reference")).split(":",1)[0]),nominal_source_known_at=stamp(proof.get("nominal_source_known_at")))
            snaprow=db.execute("""SELECT payload_json,payload_sha256 FROM decision_evidence_snapshots WHERE decision_key=? AND length(payload_json)<=2000000""",(key,)).fetchone()
            if snaprow and hashlib.sha256(snaprow[0].encode()).hexdigest()==snaprow[1]:
                snap=json.loads(snaprow[0]);q=snap.get("quote_used") or {};inputs=snap.get('inputs_used') or {}
                contract=q.get("financial_contract") or {}
                if [q.get(k) for k in ('symbol','asset_class','settlement','currency','market')]==parts[1:6]:
                    lot.update(bound=True,price=number(q.get("ask")),minimum=number(contract.get("minimum_quantity")),
                        multiplier=number(contract.get("cash_multiplier")),step=number(contract.get("quantity_step")),
                        fee_digest=fingerprint(((inputs.get("economics") or {}).get("cost_contract") or {}).get("policy_sha256")))
            if symbol=="DNC5O":
                ref=proof.get("nominal_source_reference") or ""
                lot.update(terms_sha256=fingerprint(proof.get("terms_sha256")),local_issuer=ref.startswith("IOL_FAMILY_REFERENCE:DNC5O:"))
                try:
                    contract=InstrumentContract("DNC5O","OBLIGACIONES","ARS","BYMA","A-24HS",".01","1",
                          "PAPER_GATE_RECEIPT",minimum_quantity="1")
                    terms=nominal_terms(contract.key,contract,datetime.fromisoformat(dt),snapshot=source)
                    lot.update(recomputed=terms_digest(terms)==lot["terms_sha256"],
                          same_provider_source=ref==terms["reference"],recomputed_at=stamp(terms["known_at"]))
                except (ValueError,KeyError,TypeError) as e:
                    lot.update(recomputed=False,recompute_reason=safe(str(e)))
            lots.append(lot)
        assert len(lots)<=1000
        return lots
    deadline=time.monotonic()+4
    observe("debt_lots",debt_lots)
    def rejected_clocks():
        from be_paper_engine import PaperStore
        from rc6_fixed_income_iol_evidence import iol_reviewed_position_book
        from types import SimpleNamespace
        from porota_mode_manager import PAPER_DEFAULTS
        from datetime import timedelta
        cap=int(os.getenv('PAPER_BOOK_MAX_AGE_SECONDS') or PAPER_DEFAULTS['PAPER_BOOK_MAX_AGE_SECONDS'])
        positions=list(db.execute("""SELECT * FROM paper_positions
           WHERE source='PRODUCTION_PAPER' AND status IN ('CLOSED','OPEN')
           AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) LIMIT 101""",(start,)))
        assert len(positions)<101
        def point(cut):return datetime.fromisoformat(cut)
        def mark(p,at):
            ids=tuple(p[k] for k in ('symbol','asset_class','settlement','currency','market'))
            data=db.execute("""SELECT * FROM market_snapshots INDEXED BY idx_snapshot_identity
                   WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
                   AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?) ORDER BY id DESC LIMIT 512""",
                   (*ids,(at-timedelta(seconds=cap+5)).isoformat(), (at+timedelta(seconds=12)).isoformat())).fetchall()
            assert len(data)<512
            before=next((r for r in data if point(r['observed_at'])<=at),None)
            after=next((r for r in reversed(data) if point(r['observed_at'])>at and (not before or r['id']>before['id'])),None)
            reason='ABSENT';reason2='ABSENT';book=None
            if before:
                q=PaperStore.quote_from_snapshot(before)
                reason=q.time_error(at,max_age_seconds=cap) or "OK"
                if not (0<q.bid<=q.ask):reason="BID_ASK"
                if q.monetary_identity()!=(ids[3],ids[4]):reason="IDENTITY"
                if q.metadata_source=='IOL_REST' and p['asset_class'] in ('BONOS','LETRAS','OBLIGACIONES'):
                    try:iol_reviewed_position_book(SimpleNamespace(path=path),p,q,at)
                    except (KeyError,ValueError,ArithmeticError,TypeError,OSError) as exc: reason='DEBT.'+safe(str(exc))
                book=stamp(q.book_at)
            if after:
                reason2=PaperStore.quote_from_snapshot(after).time_error(at,max_age_seconds=cap) or "OK"
            def ref(row):
                if row:
                    return [row['id'],int((point(row['observed_at'])-at).total_seconds()*1000000), safe(row['opening_block_reason'] or 'OK')]
            return [safe(ids[0]),safe(reason),book,ref(before),ref(after),safe(reason2)]
        gates=[]
        for i,dt,k,gt,j,h in db.execute("""SELECT d.id,d.decided_at,d.decision_key,g.evaluated_at,
                CASE WHEN length(e.payload_json)<=2000000 THEN e.payload_json END,e.payload_sha256
            FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents
            JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key AND g.symbol=d.symbol
            JOIN decision_evidence_snapshots e ON e.decision_key=d.decision_key
            WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND (d.action||'')='BUY'
              AND d.decided_at>=? AND g.reason LIKE '%DAILY_RISK_STALE_MARKS%' ORDER BY d.id LIMIT 201""",(start,)):
            tag=k.split(':',6);observed=point(gt)
            assert len(tag)>=6 and dt==gt and j and hashlib.sha256(j.encode()).hexdigest()==h
            payload=json.loads(j);assert payload["decision_key"]==k
            issued=payload.get('decision_at'); tick=point(issued or gt)
            events=db.execute("""SELECT id,event_at FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                WHERE event_type='DECISION_PAPER' AND julianday(event_at) BETWEEN julianday(?) AND julianday(?)
                AND detail LIKE ? ORDER BY id LIMIT 8""",(tick.isoformat(),(tick+timedelta(seconds=20)).isoformat(),tag[1]+" BUY:%")).fetchall()
            t=point(events[0][1]) if len(events)==1 else tick
            book=[mark(p,t) for p in positions if p['currency']==tag[4] and point(p['opened_at'])<=t and (not p['closed_at'] or point(p['closed_at'])>t)]
            inp=payload.get("inputs_used",{})
            line=inp.get("performance_lineage",{})
            gates.append(dict(id=i,quote=stamp(gt),decision=stamp(issued),intent=stamp(payload.get("intent_at")),events=len(events),
                 event=stamp(events[0][1]) if len(events)==1 else None,position=book,asset=safe(tag[1]),family=safe(tag[2]),
                 clock=safe(line.get("clock_mode")),stage=safe(inp.get("reason_code")),entry=bool(inp.get("exit_admission")),
                 observed_cut=stamp((inp.get("exit_admission") or {}).get("evaluated_at")),locked=(inp.get("exit_admission") or {}).get("locked") is True,signal_cut=stamp((inp.get("signal_exit_admission") or {}).get("evaluated_at")),capacity=bool(inp.get("concurrent_risk_before")),preview=bool(inp.get("concurrent_risk_preview"))))
        assert len(gates)<=200
        return dict(cap=cap,rows=gates)
    deadline=time.monotonic()+10
    observe("rejected_clocks",rejected_clocks)
    def marks_census():
        from be_paper_engine import PaperStore
        from rc6_fund_nav_history import business_date
        from porota_mode_manager import PAPER_DEFAULTS
        cap=int(os.environ.get('PAPER_BOOK_MAX_AGE_SECONDS') or PAPER_DEFAULTS["PAPER_BOOK_MAX_AGE_SECONDS"])
        positions=list(db.execute("""SELECT symbol,asset_class,settlement,currency,market,opened_at,closed_at FROM paper_positions
           WHERE source='PRODUCTION_PAPER' AND status IN ('CLOSED','OPEN')
           AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?)) LIMIT 101""",(start,)))
        funds=list(db.execute("""SELECT l.lifecycle_id,l.instrument,l.currency,e.occurred_at,e.to_state,
           json_extract(e.detail_json,'$.mark.valuation_date')
           FROM paper_family_lifecycle_events e JOIN paper_family_lifecycle l USING(lifecycle_id)
           WHERE e.family='FCI' AND l.family='FCI' ORDER BY e.rowid LIMIT 2049"""))
        assert len(funds)<2049 and len(positions)<101
        gates=[]
        for i,dt,k,gt in db.execute("""SELECT d.id,d.decided_at,d.decision_key,g.evaluated_at
            FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents
            JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key AND g.symbol=d.symbol
            WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND (d.action||'')='BUY'
              AND d.decided_at>=? AND g.reason LIKE '%DAILY_RISK_STALE_MARKS%' ORDER BY d.id LIMIT 201""",(start,)):
            tag=k.split(':',6)
            t=datetime.fromisoformat(gt)
            assert len(tag)>=6 and dt==gt
            spots=[];stale=[];missing=[];book={}
            for symbol,family,settle,ccy,market,opened,closed in positions:
                if ccy!=tag[4] or datetime.fromisoformat(opened)>t or (closed and datetime.fromisoformat(closed)<=t):continue
                obs=db.execute("""SELECT * FROM market_snapshots INDEXED BY idx_snapshot_identity
                     WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
                     AND julianday(observed_at)<=julianday(?) AND observed_at<=? ORDER BY id DESC LIMIT 1""",
                     (symbol,family,settle,ccy,market,gt,gt)).fetchone()
                q=PaperStore.quote_from_snapshot(obs)
                cause=q.time_error(t,max_age_seconds=cap) if q else 'ABSENT'
                if q and not (0<q.bid<=q.ask):cause='BID_ASK'
                spots.append([safe(symbol),safe(cause),stamp(q.observed_at) if q else None,stamp(q.book_at) if q else None])
            for key,name,ccy,when,state,valued in funds:
                if ccy==tag[4] and datetime.fromisoformat(when)<=t:
                    book[key]=(name,state,valued or book.get(key,(None,None,None))[2])
            prior=business_date(t.astimezone(TZ).date(),-1).isoformat()
            for name,state,valued in book.values():
                if state in ('SETTLED','REDEEM_REQUESTED','NAV_MARKED'):
                    if not valued:missing.append(safe(name))
                    elif valued<prior:stale.append(safe(name))
            gates.append([i,stamp(gt),safe(tag[1]),safe(tag[2]),spots,stale,missing])
        assert len(gates)<=200
        return dict(cap=cap,rows=gates)
    deadline=time.monotonic()+8
    observe("marks_census",marks_census)
    def futures_replay():
        from dataclasses import asdict
        from rc6_futures_visor import CONTRACTS, SOURCE, book_clock_error
        from rc6_signal_contracts import instant_us
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        origin="2026-12-15T13:00:00+00:00"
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
            AND julianday(decided_at)>=julianday('2026-12-15T03:00:00Z') AND julianday(decided_at)<julianday('2026-12-16T03:00:00Z')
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
                AND julianday(trade_at) BETWEEN julianday(?) AND julianday('2026-12-15T18:00:01Z') LIMIT 16001""",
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
    def hold_census():
        holds=defaultdict(Counter)
        samples=defaultdict(set)
        clocks=[];visits=0
        for key,why,dt in db.execute("""SELECT decision_key,reason,decided_at FROM paper_decisions INDEXED BY idx_decision_hold_session
           WHERE source='PRODUCTION_PAPER' AND action='HOLD'
             AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday('2026-12-16T03:00:00+00:00') LIMIT 20001""",("2026-12-15T03:00:00+00:00",)):
            visits+=1
            tag=key.split(":",6)
            if len(tag)<6:holds["UNKNOWN"]["IDENTITY"]+=1;continue
            family=safe(tag[2]); symbol=safe(tag[1])
            lane=("SCALPING." if tag[0]=="SCALPING" else "")+family
            samples[lane].add(symbol)
            code=safe(why) or "MISSING"
            holds[lane][code]+=1
            if family=="LETRAS" and len(clocks)<20:
                clocks.append([symbol,stamp(dt),code])
        assert visits<=20000
        return dict(visited=visits,letras=clocks,holds={k:dict(rows=sum(v.values()),symbols=len(samples[k]),reasons=v.most_common(20)) for k,v in holds.items()})
    deadline=time.monotonic()+6
    observe("hold_census",hold_census)
    def letras():
        holds=Counter()
        for k,r in db.execute("""SELECT decision_key,reason FROM paper_decisions INDEXED BY idx_decision_hold_session
                WHERE source='PRODUCTION_PAPER' AND action='HOLD' AND julianday(decided_at)>=julianday(?)
                AND decision_key LIKE '%:LETRAS:%' LIMIT 501""",(start,)):
            holds[safe(k.split(":",6)[1])+"."+(safe(r) or "MISSING")]+=1
        assert sum(holds.values())<=500
        return holds
    deadline=time.monotonic()+3
    observe("letras",letras)
    report["profile"]={k:safe(os.getenv(k)) for k in ("PAPER_DAILY_SOFT_STOP_PCT","MAX_DAILY_LOSS_PCT","PAPER_RISK_PER_TRADE","PAPER_SCALPING_RISK_PER_TRADE","PAPER_FCI_MAX_BUDGET_SHARE","PAPER_FCI_TREASURY_POLICY","PAPER_SPOT_CARRY_POLICY","PAPER_FI_PROPOSAL_POLICY","EXECUTION_MODE","REAL_ORDER_CAPABILITY")}
    deadline=time.monotonic()+4
    def causal():
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        daylast={};labels=defaultdict(Counter);equity=[];links=[];missing=Counter()
        for did,dt,key,symbol,result,why,patr,gdt,pid in db.execute("""SELECT d.id,d.decided_at,d.decision_key,d.symbol,
                 g.final_result,g.reason,g.patrimonial_gate,g.evaluated_at,g.paper_id
              FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents
              LEFT JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key AND g.symbol=d.symbol
              WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND (d.action||'')='BUY'
              ORDER BY d.id LIMIT 5001"""):
            art=datetime.fromisoformat(dt).astimezone(TZ)
            day=art.date().isoformat()
            if day not in dates:continue
            daylast[day]=art.isoformat()
            if gdt!=dt:missing['clock']+=1
            parts=key.split(":",6)
            if len(parts)<6 or parts[1]!=symbol:
                missing["identity"]+=1
                continue
            family=parts[2]
            if parts[0]=="SCALPING":parts[3],parts[5]=parts[5],parts[3]
            if result=='OPENED_SIMULATED':
                p=db.execute("SELECT opened_at,symbol,asset_class,settlement,currency FROM paper_positions WHERE paper_id=? AND source='PRODUCTION_PAPER'",(pid,)).fetchone()
                bound=bool(p and list(p[1:])==parts[1:5] and datetime.fromisoformat(p[0])>=art)
                links.append([did,safe(symbol),safe(family),hashlib.sha256((pid or "").encode()).hexdigest(),bound])
            if family not in ("ACCIONES","CEDEARS"):
                labels[day][safe(family)+"."+(safe(patr) or "MISSING")]+=1
                continue
            item=dict(id=did,engine="SCALPING" if parts[0]=="SCALPING" else "SPOT",art=art.isoformat(),family=family,symbol=safe(symbol),gate=safe(patr),binding=False)
            equity.append(item)
            row=db.execute("""SELECT e.payload_json,e.payload_sha256,g.detail_json FROM decision_evidence_snapshots e
                 JOIN trade_gate_evaluations g USING(decision_key) WHERE e.decision_key=? AND length(e.payload_json)<=2000000
                 AND length(g.detail_json)<1048576""",(key,)).fetchone()
            if not row or hashlib.sha256(row[0].encode()).hexdigest()!=row[1]:continue
            snap=json.loads(row[0]);q=snap.get('quote_used')or{};dd=snap.get('decision')or{}
            if [q.get(k) for k in ('symbol','asset_class','settlement','currency','market')]!=parts[1:6] or dd.get('symbol')!=symbol or dd.get('final_result')!=result or dt!=gdt:continue
            current_contracts.append(tuple(parts[1:6]))
            features=snap.get('inputs_used') or {}
            detail=json.loads(row[2])
            econ=features.get('economics')or{}
            item.update(binding=True,mode=safe(features.get('economics_mode') or econ.get('mode')),
                passed=econ['passed'] if type(econ.get('passed')) is bool else None,
                inputs_agree=all(features.get(k)==detail.get(k) for k in ("risk_budget","qty_by_risk","qty_by_cash","qty_by_liquidity")))
            for field,value in [('unit',econ.get('net_loss_per_unit')),('ratio',econ.get('net_reward_risk')),
                  ('threshold',econ.get('minimum_net_reward_risk')),('risk',features.get('risk_budget')),
                  ('max_trade',features.get('per_trade_risk_budget')),('size',features.get('qty_by_risk')),
                  ('cash',features.get('qty_by_cash')),('book',features.get('qty_by_liquidity')),
                  ('per_position',features.get('qty_by_position_cap')),('total',features.get('qty_by_total_cap'))]:
                if re.fullmatch(r'-?[0-9]{1,24}(?:[.][0-9]{1,42})?(?:E[+-]?[0-9]{1,2})?',str(value)):
                    item[field]=str(value)
            # SHADOW replay of the two dates with NO_LOT_RIESGO. Reuse the
            # already hash-checked decision receipt, no provider or DB calls.
            if day in ('2026-12-14','2026-12-15') and 'size' in item:
                risk=features.get('concurrent_risk_before') or {}
                terms=q.get('financial_contract') or {}
                fees=econ.get('cost_contract') or {}
                if not all(isinstance(obj,dict) for obj in (risk,terms,fees)):continue
                lot=dict(reason=safe(why),currency=safe(q.get('currency')),
                         settlement=safe(q.get('settlement')),market=safe(q.get('market')),
                         exit=safe((features.get('exit_admission')or{}).get('reason')))
                if re.fullmatch('[a-f0-9]{64}',str(fees.get('policy_sha256'))):
                    lot['fee_digest']=fees['policy_sha256']
                for field,value in [('ask',q.get('ask')),('stop',(features.get('exit_policy')or{}).get('stop_loss_price')),
                        ('full_rate',econ.get('full_leg_rate')),('tick',terms.get('price_tick')),
                        ('factor',features.get('contract_cash_multiplier')),('step',features.get('contract_quantity_step')),
                        ('minimum',terms.get('minimum_quantity')),('emergency',features.get('emergency_position_cap')),
                        ('soft_pct',risk.get('soft_stop_pct')),('budget',risk.get('soft_stop_budget')),
                        ('open',risk.get('open_stop_risk')),('loss',risk.get('realized_loss_consumed')),
                        ('remaining',risk.get('remaining_before_candidate'))]:
                    if re.fullmatch(r'-?[0-9]{1,24}(?:[.][0-9]{1,42})?(?:E[+-]?[0-9]{1,2})?',str(value)):
                        lot[field]=str(value)
                assert len(json.dumps(lot))<=2048
                item['lot']=lot
        assert len(links)<=190 and len(equity)<=600
        return dict(latest_buy=daylast,links=links,integrity=missing,non_equity=labels,equity=equity)
    observe("causal",causal)
    db.rollback()
    def sector_snapshots():
        import es_policy_context_rc6 as sector
        assert db.execute("PRAGMA query_only").fetchone()[0]==1
        assert len(current_contracts)==len(report["causal"]["equity"])==154
        distinct=sorted(set(current_contracts))
        syms=sorted({k[0] for k in distinct})
        assert 1<=len(syms)<=64
        result={}
        for label,dt in (("control_at_dec11", datetime.fromisoformat("2026-12-11T12:00:00-03:00")),("at_probe",now)):
            sectors=sector._explicit_sector_map(db, symbols=syms, at=dt)
            by_reason=Counter()
            by_family=defaultdict(Counter)
            gaps=[]
            matched=0
            for token in distinct:
                item=dict(zip(("symbol","family","settlement","currency","market"),token))
                m,reason=sector._resolve(sectors,item)
                by_reason[safe(reason)]+=1
                by_family[safe(item["family"])]["resolved" if m else "unresolved"]+=1
                if m:matched+=current_contracts.count(token)
                else:gaps.append([safe(w)for w in token]+[safe(reason)])
            result[label]=dict(resolved=len(distinct)-len(gaps),matched=matched,contracts=len(distinct),
                sample=len(syms),by_family=by_family,reasons=by_reason,gaps=gaps)
        return result
    deadline=time.monotonic()+3
    observe("sector_snapshots",sector_snapshots)
    db.rollback()
    deadline=time.monotonic()+3
    def cycle_sizes():
        from contextlib import closing
        from types import SimpleNamespace
        from rc6_performance.capture import BoundedCapture
        from rc6_performance.common import digest as event_digest,canonical
        from rc6_performance.segments import evidence_paths
        base=Path(str(path)+".performance.sqlite")
        archives=evidence_paths(base)
        assert 1<=len(archives)<=12
        desc=BoundedCapture(path,SimpleNamespace(path=base),report_only=True)
        unit="universe_cycle_metrics"
        ceiling=desc.max_payload
        sizes=[]
        for row in db.execute("select rowid as _rowid,* from universe_cycle_metrics order by rowid desc limit 20"):
            entry=dict(row);length=len(canonical(entry).encode())
            detail=entry["detail"]
            if not isinstance(detail,str) or length>1048576:raise ValueError("CYCLE_SAMPLE_LIMIT")
            fields={}
            try:
                budget=json.loads(detail[detail.index("{"):])
                plan=budget.get("active_plan")or{}
                for k in ("active_budget","full_catalog_budget"):
                    if k in plan:fields[k]=len(canonical(plan[k]).encode())
                fields["has_feasible"]=type(budget.get("feasible")) is bool
                fields["rotation"]=all(k in budget for k in ("rotation_pool","rotation_slots","estimated_cycle_seconds","required_samples","window_minutes"))
                if length>ceiling:
                    from rc6_performance.capture import _scanner_projection
                    small=_scanner_projection(entry,canonical(entry).encode())
                    assert small and len(small)<=ceiling
                    kept=json.loads(small)
                    assert kept["scanner_projection"]=={"schema":"scanner-budget.v1","source_bytes":length,"source_sha256":event_digest(entry)}
                    for k in ("id","_rowid","started_at","finished_at"):assert kept[k]==entry[k]
                    reduced=json.loads(kept["detail"])
                    for k in ("rotation_pool","rotation_slots","estimated_cycle_seconds","required_samples","window_minutes","feasible"):
                        assert reduced[k]==budget[k]
                    assert type(reduced["feasible"]) is bool
                    for k in ("active_budget","full_catalog_budget"):
                        assert isinstance(plan[k],dict) and reduced["active_plan"][k]==plan[k]
                    fields.update(projection_matches=True,reduced_bytes=len(small),feasible=reduced["feasible"])
            except (TypeError,AttributeError,ValueError):pass
            sizes.append(dict(id=row["_rowid"],at=stamp(row["finished_at"]),bytes=length,detail=len(detail.encode()),over=length>ceiling,archived=0,schema=fields))
        for archive in reversed(archives):
            assert archive.is_file() and not archive.is_symlink()
            with closing(sqlite3.connect(archive.as_uri()+"?mode=ro",uri=True,timeout=.15)) as read:
                read.execute("PRAGMA query_only=ON")
                read.set_progress_handler(lambda:int(time.monotonic()>deadline),500)
                for item in sizes:
                    key=event_digest([desc.source_key,unit,item["id"]])
                    item["archived"]+=read.execute("SELECT COUNT(*) FROM events WHERE event_key=?",(key,)).fetchone()[0]
        assert evidence_paths(base)==archives
        report_file=read_object(Path(str(base)+".latest.json"),max_bytes=1048576)
        reported=report_file.get("last_capture")or{}
        published=report_file.get("scanner")or{}
        binding=report_file.get("scanner_source")or{}
        publication=report_file.get("publication")or{}
        assert publication.get("source_sha")==sys.argv[1]
        assert len(sizes)==20 and all(not x['over'] or x['schema'].get('projection_matches') for x in sizes)
        assert binding.get("cursor")==sizes[0]["id"]
        if not sizes[0]["archived"]:
            assert binding.get("rowid") is None and published.get("status")=="NO_VERIFICADO"
            assert published.get("reason")=="scanner_cursor_unrepresented"
        else:
            assert sizes[0]["archived"]==1 and binding["rowid"]==sizes[0]["id"]
        return dict(rows=sizes,max_bytes=ceiling,scanner=safe(published.get("status")),reason=published.get("reason"),
                    stored_row=binding.get("rowid"),cursor=binding.get("cursor"),bound_to_deployment=True,
                    observed_at=stamp(publication.get("observed_at")),oversize_at_last_capture=reported.get("oversize_rows_not_captured"))
    deadline=time.monotonic()+4
    observe("cycle_sizes",cycle_sizes)
    def daily_and_captures():
        from contextlib import closing
        from types import SimpleNamespace
        from rc6_performance.capture import BoundedCapture, REPORT_TABLES
        from rc6_performance.segments import evidence_paths
        from rc6_performance.common import digest as event_digest
        base=Path(str(path)+".performance.sqlite")
        archives=evidence_paths(base)
        assert 1<=len(archives)<=12
        desc=BoundedCapture(path,SimpleNamespace(path=base),report_only=True)
        targets={k:[row[0]for row in db.execute("SELECT rowid FROM "+k+" ORDER BY rowid DESC LIMIT 3")] for k in REPORT_TABLES}
        tally={k:0 for k in targets}
        for archive in reversed(archives):
            assert not archive.is_symlink() and archive.is_file()
            with closing(sqlite3.connect(archive.as_uri()+"?mode=ro",uri=True,timeout=.15)) as read:
                read.execute("PRAGMA query_only=ON")
                assert read.execute("PRAGMA query_only").fetchone()[0]==1
                read.set_progress_handler(lambda:int(time.monotonic()>deadline),500)
                for table,ids in targets.items():
                    for ident in ids:
                        key=event_digest([desc.source_key,table,ident])
                        stored=read.execute("SELECT source_table,source_rowid,payload_sha256,CASE WHEN length(CAST(payload_json AS BLOB))<=65536 THEN payload_json END FROM events WHERE event_key=?",(key,)).fetchone()
                        if stored:
                            assert stored[:2]==(table,ident) and stored[3] and hashlib.sha256(stored[3].encode()).hexdigest()==stored[2]
                            tally[table]+=1
        assert evidence_paths(base)==archives
        result=dict(checked={k:len(v) for k,v in targets.items()},found=tally)
        try:
            e=read_receipt(path,datetime.now(timezone.utc))
            result["eod"]={k:(v if type(v) is int else safe(v))for k in ("session","coverage_state","verified_native_series","required_native_series","reference_verified_native_series","reference_required_native_series")if (v:=e.get(k)) is not None}
            result["eod"].update(at=stamp(e.get("known_at")),current=e.get("source_sha")==sys.argv[1])
            item=result["eod"]
            item.update(reference_coverage_state=safe(e.get("reference_coverage_state")),authority=e.get("paper_entry_authority") is True)
            for nk in ("reason_counts","reference_reason_counts"):
                item[nk]={safe(k):v for k,v in (e.get(nk)or{}).items() if type(v)is int}
            extension=e.get("catalog_extension") or {}
            def progress_counts(record):
                return {k:v for k in ("series","observed","unqueried","held","deferred","retry_wait","retry_due")
                        if type(v:=record.get(k)) is int}
            item["reference_catalog_truncated"]=e.get("reference_catalog_truncated") is True
            item["catalog_extension"]=dict(progress_counts(extension),
                state=safe(extension.get("state")),inventory_reason=safe(extension.get("inventory_reason")),
                sessions={safe(k):safe(v) for k,v in (extension.get("sessions") or {}).items()},
                reason_counts={safe(k):v for k,v in (extension.get("reason_counts") or {}).items() if type(v) is int},
                by_family={(k if re.fullmatch(r"BCBA\|(ACCIONES|BONOS|CEDEARS|ETFS|OBLIGACIONES|LETRAS|OPCIONES)",k) else safe(k)):
                    dict(progress_counts(v),reason_counts={safe(code):count for code,count in (v.get("reason_counts") or {}).items() if type(count)is int})
                    for k,v in (extension.get("by_family") or {}).items()})
            diag=e.get("batch_diagnostic")or{}
            item["progress"]={k:v if type(v) in (bool,int) else safe(v)for k,v in diag.items() if k in ("catalog_attempted","catalog_unattempted","next_turn","stop_reason","backpressure","http_status","last_family","next_family")}
        except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
            result["eod"]=dict(state="NO_VERIFICADO",reason=safe(str(exc)) if re.fullmatch("[A-Z_0-9]{1,90}",str(exc)) else type(exc).__name__)
        return result
    deadline=time.monotonic()+5
    observe("daily_and_captures",daily_and_captures)
    deadline=time.monotonic()+3
    def daily_shadow_rotation():
        from rc6_validation_dynamic import _iol_coverage, iol_exclusions_reconcile
        coverage=_iol_coverage(path.parent.parent,now=now,release=marker)
        if "missing_by_reason" not in coverage:
            return {"available":False,"status":safe(coverage.get("status"))}
        assert iol_exclusions_reconcile(coverage)
        result={k:coverage[k] for k in ("observed","target","missing_keys","extra_keys","generation","missing_by_reason")}
        sha=coverage.get("source_sha")
        result.update(status=safe(coverage["status"]),at=stamp(coverage.get("observed_at")),
                      as_of_generation=stamp(coverage.get("generation_started_at")),available=True,
                      sha=sha if re.fullmatch("[0-9a-f]{40}",str(sha)) else None)
        return result
    observe("daily_shadow_rotation",daily_shadow_rotation)
    def close_query_plans():
        # Compile the daily aggregate and HOLD queries from the installed
        # projection. Run no ledger scans and return no row values or SQL text.
        from rc6_trader_dashboard.projection import Projection, Store
        from rc6_trader_dashboard.daily import hold_reasons
        tables=("trade_gate_evaluations","paper_decisions")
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
            hold_reasons(projection,local.date())
            assert not local_store.errors
        assert [a["table"] for a in plans]==list(tables)
        return plans
    observe("close_query_plans",close_query_plans)
    def latest():
        from rc6_dynamic_universe.iol_capacity import read_cycles,safe_iol_capacity
        cut=datetime.now(timezone.utc)
        cycles=read_cycles(db,through=cut)
        rep=safe_iol_capacity(cycles,as_of=cut)
        vals=[]
        for i,begin,end,body in db.execute("SELECT id,started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 12"):
            if datetime.fromisoformat(begin)<datetime.fromisoformat(sys.argv[4]):break
            try:
                obj=json.loads(body[body.index("{"):])
                scan=obj["paper_family_scan"]
                assert (scan.get('source_sha'),scan.get('source_tree'))==tuple(sys.argv[1:3])
                plan=obj["active_plan"]
                sel=plan.get("iol_shadow_selection") or {}
                cycle=obj.get("iol_capacity_cycle") or {}
                vals.append(dict(id=i,end=stamp(end),hold=safe(scan.get("hold_reason")),pairs=len(cycle.get("pairs",[])),measured=sel.get("measured_limit"),funded="funded_dispatch" in cycle,
                    applied=sel.get("applied_limit"),started=sel.get("promoted_started"),fresh=sel.get("promoted_fresh"),
                    causes=[safe(v)for v in sel.get("reason_codes",[])],
                    auth=cycle.get("authenticated"),sub=cycle.get("subscribed"),rate_limited=cycle.get("rate_limited_attempts")))
            except (ValueError,TypeError,IndexError,KeyError,AttributeError,AssertionError):vals.append(dict(id=i,invalid=True))
        return dict(through=cut.isoformat(),recent=vals,current_limit=rep["safe_limit"],status=safe(rep["status"]),causes=[safe(v)for v in rep["reason_codes"]])
    observe("latest",latest)
    db.rollback()
    def exits_by_family():
        from rc6_spot_carry import _next_day
        rows=db.execute("""SELECT p.paper_id,p.asset_class,p.currency,p.status,p.opened_at,p.closed_at,
           p.close_reason,p.gross_pnl,p.net_pnl,p.entry_cost,p.exit_cost,p.quantity,
           json_extract(p.features_json,'$.execution_style') AS style,
           json_extract(p.features_json,'$.fixed_income_exit_plan.mode') AS fi_mode,
           json_extract(p.features_json,'$.exit_policy.max_hold_minutes') AS hold,
           json_extract(p.features_json,'$.exit_policy.end_of_day') AS eod
           FROM paper_positions p WHERE p.source='PRODUCTION_PAPER' LIMIT 1025""").fetchall()
        assert len(rows)<1025
        fills=defaultdict(list)
        for pid,side,t,n in db.execute("SELECT paper_id,side,filled_at,quantity FROM paper_fills WHERE source='PRODUCTION_PAPER' ORDER BY id LIMIT 4097"):
            fills[pid].append((side,t,Decimal(n)))
        assert sum(map(len,fills.values()))<4097
        stats={}
        for row in rows:
            label='.'.join(safe(x) or 'UNKNOWN' for x in (row['asset_class'],row['currency'],row['style'] or row['fi_mode'] or 'OTHER',row['close_reason'] or row['status']))
            obj=stats.setdefault(label,dict(n=0,negative=0,net='0',matched=0,same_session_date=0,next_business=0,clocks={}))
            obj['n']+=1
            plan=str(row['hold'])+'m.'+str(row['eod'])
            if not re.fullmatch(r'(None|[0-9.]{1,12})m\.(None|1|0)',plan):plan='UNKNOWN'
            obj['clocks'][plan]=obj['clocks'].get(plan,0)+1
            if row['status']!='CLOSED':continue
            seq=fills[row['paper_id']]
            b=sum((n for side,t,n in seq if side=='BUY_SIMULATED'),Decimal(0))
            a=sum((n for side,t,n in seq if side=='SELL_SIMULATED'),Decimal(0))
            if (not seq or seq[-1][1]!=row['closed_at'] or b<=0 or b!=a or row['net_pnl'] is None
                or Decimal(row['gross_pnl'])-Decimal(row['entry_cost'])-Decimal(row['exit_cost'])!=Decimal(row['net_pnl'])):continue
            obj['matched']+=1
            opened=datetime.fromisoformat(row['opened_at']).astimezone(TZ).date()
            closed=datetime.fromisoformat(row['closed_at']).astimezone(TZ).date()
            obj['negative']+=int(Decimal(row['net_pnl'])<0)
            obj['net']=str(Decimal(obj['net'])+Decimal(row['net_pnl']))
            obj['same_session_date']+=int(opened==closed)
            obj['next_business']+=int(_next_day(opened)==closed)
        repos=[[safe(k),d,n] for k,d,n in db.execute("SELECT status,interest_days,count(*) FROM paper_cauciones GROUP BY 1,2 LIMIT 32")]
        debt=[]
        for rr in db.execute("""SELECT p.symbol,p.currency,p.settlement,p.opened_at,p.closed_at,p.net_pnl,x.due_at,x.cause,
                 json_extract(p.features_json,'$.fixed_income_exit_plan.exit_at') AS planned,
                 json_extract(a.evidence_json,'$.price_state') AS price_state
            FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id)
            LEFT JOIN paper_exit_assessments a ON p.paper_id=a.paper_id AND a.phase='ORIGINAL'
            WHERE p.source='PRODUCTION_PAPER' AND p.asset_class IN ('BONOS','LETRAS','OBLIGACIONES')
            ORDER BY p.opened_at LIMIT 129"""):
            assert len(debt)<128
            debt.append(dict(symbol=safe(rr["symbol"]),ccy=safe(rr["currency"]),settlement=safe(rr["settlement"]),
                opened=stamp(rr["opened_at"]),closed=stamp(rr["closed_at"]),intent_at=stamp(rr["due_at"]),intent=safe(rr["cause"]),
                planned=stamp(rr["planned"]),trigger=safe(rr["price_state"]),
                net=str(Decimal(rr["net_pnl"])) if rr["net_pnl"] is not None else None))
        return dict(by_case=stats,repos=repos,total=len(rows),debt=debt)
    deadline=time.monotonic()+2
    observe("exits_by_family",exits_by_family)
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
                " WHERE source='PRODUCTION_PAPER' AND "+clause+" AND julianday(decided_at)>=julianday(?) AND symbol='MERV' LIMIT 2049",("2026-12-15T03:00:00+00:00",)):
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
    required={35:("repo_cash_by_due","venue_review","treasury_ledger","rejected_clocks","marks_census","futures_replay","hold_census","letras","debt_lots","profile","realized_clocks","sector_snapshots","cycle_sizes","daily_and_captures","daily_shadow_rotation","close_query_plans","causal","exposure_now","latest","exit_check","scheduler","txar_close","native_funds","fund_dates","cash_window","worker_evidence","source_coverage","performance_progress")}
    pages={z["page"]:z["report"] for z in receipt["chunks"]}
    for page,keys in required.items():
        missing.extend(str(page)+"/"+k for k in keys if k not in pages.get(page,{}))
    if pages.get(35,{}).get("fund_dates",{}).get("runtime_receipt_match") is not True:missing.append("fund_prefixes")
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
