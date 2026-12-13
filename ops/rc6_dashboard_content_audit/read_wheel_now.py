"""Read only the installed PAPER scenario and closed-market evidence for issue 1093."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = r'''from datetime import datetime, timezone
from collections import Counter
import base64, gzip, json, os, re, sqlite3, sys, time
from cg_paper_workspace import database_path
from rc6_trader_dashboard.projection import (
    Projection, Store, PAPER_PPI_IDENTITY_LKG_SECONDS, CATALOG_KEY, freshness, utc_clock)
from rc6_trader_dashboard.views_trading import contract_readiness
from rc6_trader_dashboard.datasets import family_summary
from rc6_iol_catalog_receipt import clocks

assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
now = datetime.now(timezone.utc)
ttl = PAPER_PPI_IDENTITY_LKG_SECONDS
finish = time.monotonic() + 48


def rows(sql, args=()):
    return [dict(r) for r in db.execute(sql, args)]


def tag(value):
    return value if isinstance(value, str) and re.fullmatch("[A-Za-z0-9_.: -]{1,100}", value) else None


def section(fn, seconds=3):
    until = min(finish, time.monotonic() + seconds)
    db.set_progress_handler(lambda: int(time.monotonic() > until), 2000)
    try:
        return {"state": "OBSERVED", "items": fn()}
    except Exception as exc:
        import traceback
        return {"state": "NO_VERIFICADO", "reason": type(exc).__name__,"code":getattr(exc,"sqlite_errorname",None),"timeout":time.monotonic()>=until,"line":traceback.extract_tb(exc.__traceback__)[-1].lineno}
    finally:
        db.set_progress_handler(None, 0)


def eod_envelope():
    from pathlib import Path
    from rc6_iol_daily_eod import read_receipt, receipt_path, _read
    path = Path(store.path)
    if not receipt_path(path).is_file():
        return {"state":"NO_RECEIPT"}
    info=read_receipt(path,now)
    raw=_read(receipt_path(path))
    assert info["receipt_sha256"]==raw["receipt_sha256"]
    entries={}
    for name,val in raw["entries"].items():
        cap=val.get("capture") or {}
        diag=val.get("normalization_diagnostic") or {}
        entries[name]={"state":val.get("state"),"at":val.get("last_query_at"),"cause":val.get("reason"),
                 "granularity":val.get("granularity_hold"),"read_policy":val.get("query_policy"),
                 "origin":cap.get("source"),"selection":cap.get("response_selection"),
                 "first_known":val.get("first_known_at"),"native":cap.get("state"),
                 "raw_rows":diag.get("row_count"),"layout":diag.get("bar_layout")}
    return dict(info=info,entries=entries)

def time_exit():
    from datetime import timedelta
    from decimal import Decimal
    from bq_exit_policy import PaperSessionPolicy
    from rc6_spot_carry import TZ,_next_day
    from rc6_trader_dashboard.paper_evidence import _book_origin,identity,clock,number
    import inspect
    from be_paper_engine import PaperBroker
    policy=PaperSessionPolicy()
    terms=inspect.signature(PaperBroker.__init__).parameters
    outcomes=[]
    for p in rows("""SELECT paper_id,status,opened_at,closed_at,symbol,asset_class,market,currency,settlement,close_reason,
        CASE WHEN length(features_json)<=262144 THEN features_json END AS j
        FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='CLOSED'
        AND asset_class IN ('ACCIONES','CEDEARS','ETFS') AND close_reason IN
        ('EOD_PAPER','MAX_HOLD_PAPER','SCALPING_MAX_HOLD_PAPER') ORDER BY closed_at DESC LIMIT 201"""):
        result={"id":p["paper_id"],"state":"NO_VERIFICADO"}
        outcomes.append(result)
        try:
            fields=identity(p)
            ft=json.loads(p["j"] or "{}")
            rules=ft.get("exit_policy") or {}
            max_age=number(rules.get("book_max_age_seconds"))
            result.update(factor=ft.get("contract_cash_multiplier"), grid=ft.get("financial_contract"),
                          cost=(ft.get("economics") or {}).get("cost_contract"), max_age=str(max_age))
            closed=clock(p["closed_at"]).astimezone(TZ)
            next_date=_next_day(closed.date())
            start,end=policy.bounds(datetime.combine(next_date,closed.time(),TZ),p)
            until=start+timedelta(minutes=policy.exit_minutes)
            result["start"]=start.isoformat()
            result["until"]=until.isoformat()
            if now<until:
                result["state"]="NOT_DUE"
                continue
            # Only observed books in the existing first ten-minute opening window.
            # Narrow the identity scan with the ledger's two physical indexes.
            since=(start-timedelta(milliseconds=2)).isoformat()
            thru=(until+timedelta(milliseconds=2)).isoformat()
            lo,hi=db.execute("""SELECT min(id),max(id) FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd
                WHERE julianday(observed_at) BETWEEN julianday(?) AND julianday(?)""",(since,thru)).fetchone()
            if lo is None:
                result["state"]="NO_RECEIPTS"
                continue
            quotes=rows("""SELECT id,book_at,observed_at,bid,ask,bid_size,ask_size,source,metadata_source,
                CASE WHEN length(ppi_native_rest_book)<=65536 THEN ppi_native_rest_book END AS native_book
                FROM market_snapshots INDEXED BY idx_snapshot_identity WHERE
                (symbol,asset_class,market,currency,settlement)=(?,?,?,?,?) AND id BETWEEN ? AND ?
                AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?) LIMIT 5001""",(*fields,lo,hi,since,thru))
            result["samples"]=len(quotes)
            if len(quotes)>5000:
                result["state"]="BOUND"
                continue
            rejected=Counter()
            eligible=[]
            for r in quotes:
                at,event=clock(r["observed_at"]),clock(r["book_at"])
                source,problem=_book_origin(r,fields)
                prices=tuple(number(r[k]) for k in ("bid","ask","bid_size","ask_size"))
                if problem:
                    rejected[problem]+=1
                elif not (at and event and start<=event<=at<until):
                    rejected["clock"]+=1
                elif max_age is None or max_age<=0 or Decimal(str((at-event).total_seconds()))>max_age:
                    rejected["age"]+=1
                elif None in prices or not (0<prices[0]<=prices[1] and prices[2]>0 and prices[3]>=0):
                    rejected["book"]+=1
                else:
                    eligible.append((at,event,r["id"],source,prices))
            result["reasons"]=rejected
            if not eligible:
                result["state"]="NO_VERIFIED_OPEN_BID"
                continue
            at,stamp,i,source,prices=min(eligible)
            if any((e==stamp and v!=prices) or (a==at and e!=stamp) for a,e,_,_,v in eligible):
                result["state"]="CONFLICT"
                continue
            result.update(state="OBSERVED",snapshot=i,at=at.isoformat(),book=stamp.isoformat(),
                          provider=source,bid=str(prices[0]),bid_size=str(prices[2]))
        except (ValueError,TypeError,AttributeError,KeyError,ArithmeticError) as exc:
            result["failure"]=type(exc).__name__
    return dict(clipped=len(outcomes)>200,rows=outcomes[:200],
            base_slip_bps=str(terms["slippage_bps"].default),base_participation=str(terms["participation"].default))

def fills():
    return rows("""SELECT f.id,f.paper_id,f.filled_at,f.side,f.price,f.quantity,f.costs,b.book_at
       FROM paper_fills f LEFT JOIN paper_book_consumption b ON f.id=b.fill_id
       WHERE f.source='PRODUCTION_PAPER' ORDER BY f.id LIMIT 1500""")

def current_intents():
    return rows("""SELECT p.paper_id,p.asset_class, p.status,c.decision,c.evaluated_at,c.resume_at,c.deadline_at,
                  c.reference_net FROM paper_positions p LEFT JOIN paper_spot_carry c USING(paper_id)
                  WHERE p.source='PRODUCTION_PAPER' AND (p.status='OPEN' OR c.decision IS NOT NULL) LIMIT 200""")



def settlements():
    result=[]
    for row in rows("""SELECT f.instrument, f.currency,e.occurred_at,e.to_state,e.amount,
        CASE WHEN length(e.detail_json)<=262144 THEN e.detail_json END body FROM paper_family_lifecycle f
        JOIN paper_family_lifecycle_events e USING(lifecycle_id)
        WHERE f.family='FCI' ORDER BY e.occurred_at DESC LIMIT 100"""):
        body=json.loads(row.pop("body") or "{}")
        mark=body.get("mark") or {}
        row.update({key:mark.get(key) for key in ("nav","provider_bar_at","known_at","valuation_date")})
        row.update({key:body.get(key) for key in ("paper_only","execution","source","units","residual_cash_ars","subscription_fee_ars","redemption_fee_ars","rounding_cash_ars","due_date")})
        row["days"]=body.get("fci_entry_v1",{}).get("redemption_terms",{}).get("business_days")
        result.append(row)
    return result

def tick():
    from rc6_trader_dashboard.views_trading import FCI_TICK_SQL
    data=json.loads(rows(FCI_TICK_SQL)[0]["detail"])
    assert data["real_routes_used"]==[] and data["release"]==sys.argv[1:3]
    fields=("symbol","code","state","lifecycle_state","nav_value","nav_known_at","nav_provider_at","last_read_at","nav_valuation_date","redemption_business_days")
    return dict(at=data["evaluated_at"],native=data["native_symbols"],ars=data["native_ars"],rows=[{k:r.get(k) for k in fields} for r in data["instrument_results"]])

def placements():
    return rows("""SELECT paper_id,instrument_id,currency,status,opened_at,settled_at,maturity_at,principal,
        annual_rate_fraction,interest_days,day_count_basis,total_fees,gross_interest,fee_payment FROM paper_cauciones
        ORDER BY opened_at DESC LIMIT 20""")

def restatement():
    return rows("""SELECT paper_id,original_total_fees,public_model_fees,effective_total_fees,
        adjustment_delta,known_at_utc,broker_account_fees_verified FROM paper_caucion_fee_restatements LIMIT 21""")

def visible():
    from rc6_shadow_runtime.family_execution import read_cut,additional_rows
    receipt=read_cut(Projection(store).shadow_root,as_of=now)
    if receipt["state"]!="FAMILY_MODEL_CUT":
        return {"state":receipt["state"]}
    data=receipt["report"]["family_execution"]
    more=additional_rows(Projection(store).shadow_root,data)
    fields=("reference","family","instrument","currency","reason","state","basis","entry_cash","exit_cash","net_pnl","entry_at","exit_at","source_at","tenure_months","review_from","entry_nav","redemption_requested_at")
    return dict(as_of=data["as_of"],counts=data["counts"],total=data["rows_total"],extra=len(more),rows=[{k:r.get(k) for k in fields} for r in data["rows"]+more])

def family_cases():
    from rc6_shadow_runtime.family_execution import JOURNAL
    from rc6_shadow_runtime.persistence import EvidenceFiles
    from contextlib import closing
    obj=EvidenceFiles(Projection(store).shadow_root)
    path=obj.path(JOURNAL)
    if not path.is_file():
        return {"state":"UNAVAILABLE"}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.2)) as conn:
        conn.execute("PRAGMA query_only=ON")
        assert conn.execute("PRAGMA query_only").fetchone()[0]==1
        end=time.monotonic()+3
        conn.set_progress_handler(lambda:int(time.monotonic()>end),1500)
        fields=("reference","family","instrument","currency","reason","state","basis","entry_cash","exit_cash","net_pnl","entry_at","exit_at","source_at","units","redemption_cash")
        data=[]
        for ds,raw in conn.execute("""SELECT dataset,payload FROM family_cases WHERE length(payload)<131072
              AND state IN ('OPEN','CLOSED') LIMIT 1201"""):
            r=json.loads(raw)
            data.append(dict(dataset=tag(ds),**{k:r.get(k) for k in fields}))
        return dict(clipped=len(data)>1200,rows=data[:1200])

def signal_tail():
    from rc6_trader_dashboard.projection import Projection
    return rows("""SELECT event_at,event_type,source FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
        WHERE event_type='FCI_PAPER_TICK' ORDER BY julianday(event_at) DESC,id DESC LIMIT 8""")

def learning():
    from rc6_counterfactual_close import _reports, DB_NAME, ART
    import hashlib
    from contextlib import closing
    path=_reports(store.path,None)/DB_NAME
    out=[]
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.2)) as c:
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        c.set_progress_handler(lambda:int(time.monotonic()>=finish),2000)
        for cut in c.execute("""SELECT h.session,h.id,h.revision,h.manifest,h.inspected,h.decisions,h.auxiliary,h.completed_at,
            r.id cid,r.revision profile_revision,r.manifest profile_manifest,r.comparable,r.native,r.published_at
            FROM closures h JOIN profile_result_cuts r ON h.id=r.closure_id ORDER BY h.session DESC,r.id DESC LIMIT 1"""):
            item=dict(cut)
            evidence=dict(c.execute("SELECT decision_key,source_hash FROM evidence WHERE closure_id=?",(cut["id"],)))
            current={}
            digest=hashlib.sha256()
            for key,stamp,sha in db.execute("""SELECT decision_key,captured_at,payload_sha256 FROM decision_evidence_snapshots
               INDEXED BY idx_decision_evidence_captured WHERE captured_at>='2026-12-10' AND captured_at<'2026-12-13'
               ORDER BY captured_at,decision_key"""):
                if datetime.fromisoformat(stamp).astimezone(ART).date().isoformat()!=cut["session"]:continue
                digest.update(json.dumps([key,stamp,sha],separators=(",",":")).encode()+b"\n")
                current[key]=sha
            item.update(snapshot_count=len(current),evidence_count=len(evidence),source_diff=len(current.items()^evidence.items()),
                        recomputed=digest.hexdigest(),
                        receipts=c.execute("SELECT COUNT(*) FROM decision_receipts_v3 WHERE closure_id=?",(cut["id"],)).fetchone()[0],
                        joined=c.execute("""SELECT COUNT(*) FROM profile_result_rows r JOIN decision_receipts_v3 d
                        ON d.closure_id=? AND d.decision_key=r.decision_key JOIN evidence e ON e.closure_id=d.closure_id
                        AND e.decision_key=d.decision_key WHERE r.cut_id=?""",(cut["id"],cut["cid"])).fetchone()[0])
            out.append(item)
    return out

def profile_results():
    from rc6_counterfactual_results import read_page
    kwargs = dict(as_of=now,db_path=store.path,source_connection=db)
    head = read_page(**kwargs)
    if head["state"] != "HISTORICAL_OBSERVABLE":
        return head
    fields = ("decision_key","source_hash","symbol","family","engine","decision_at","currency","market",
              "settlement","origin","net_pnl","factual_result","veto","aggressive","balanced","conservative",
              "close_reason","followup","paper_id","entry_authority","observed_action","balanced_reason","aggressive_reason","conservative_reason")
    result = {k: v for k, v in head.items() if k not in {"rows","dataset"}}
    result["rows"]=[]
    for offset in range(0,head["total"],10):
        if time.monotonic() > finish-8:
            break
        page = head if not offset else read_page(**kwargs,offset=offset,session=head["session"],
                                                 revision=head["revision"],manifest=head["manifest"])
        if page.get("manifest") != head["manifest"] or page.get("total") != head["total"]:
            break
        result["rows"].extend({k:r.get(k) for k in fields} for r in page["rows"])
    result["complete"] = len(set(r["decision_key"] for r in result["rows"]))==len(result["rows"])==head["total"]
    return result

def spot_rules():
    return {"hold_policy":os.getenv("PAPER_SPOT_CARRY_POLICY"),
            "carry":rows("SELECT decision,count(*) n FROM paper_spot_carry GROUP BY decision"),
            "open":rows("SELECT asset_class,currency,count(*) n FROM paper_positions WHERE status='OPEN' GROUP BY 1,2"),
            "closures":rows("""SELECT asset_class,currency,close_reason,count(*) n
                               FROM paper_positions WHERE status='CLOSED' GROUP BY 1,2,3""")}

def account():
    projection=Projection(store)
    return dict(balances=projection.balances().rows,
      workers=[{k:r.get(k) for k in ("worker","source","as_of","state","freshness","heartbeat_budget_seconds","observed_state")} for r in projection.workers(False).rows],
      mode={k:runtime.get(k) for k in ("mode","process_state","session_state","heartbeat_at","real_orders_sent","heartbeat_freshness","last_market_data_at")},
      window=rows("SELECT cursor,heartbeat_at,state FROM candle_worker_state WHERE id=1"),
      events=rows("SELECT event_type,count(*) n,min(event_at) first_at,max(event_at) last_at FROM paper_events WHERE event_at>=? GROUP BY event_type LIMIT 120",("2026-12-13T01:50:02+00:00",)))

def trading_readings():
    from rc6_portfolio import attribution
    from rc6_portfolio_sessions import session_diagnostics
    values = {"attribution":attribution(store), "by_session":session_diagnostics(store)}
    return json.loads(json.dumps(values,allow_nan=False,default=str))

def installed_readings():
    from rc6_iol_reference_inventory import family_catalog_assessments
    return family_catalog_assessments(store.path,now)

def closures():
    return rows("""SELECT paper_id,symbol,asset_class,currency,settlement,market,status,opened_at,closed_at,quantity,entry_price,
          entry_cost,exit_price,exit_cost,close_reason,gross_pnl,net_pnl,stop_price,target_price FROM paper_positions WHERE source='PRODUCTION_PAPER'
          ORDER BY closed_at DESC LIMIT 200""")


def census():
    import hashlib
    # Unique monetary identities only, preserving duplicates in the counters.
    query=",".join(CATALOG_KEY)
    def groups(table,cols):
        cur=db.execute("SELECT "+query+","+cols+" FROM "+table+" ORDER BY "+query+" LIMIT 50001")
        result={}
        for r in cur:
            k=tuple(r)[:5]
            result.setdefault(k,[]).append(dict(r))
        if sum(map(len,result.values()))>50000:raise ValueError("size")
        return result
    book=groups("financial_instrument_catalog","status,last_seen_at")
    matrix=groups("candidate_identity_v2","status,can_simulate,checked_at")
    proofs=groups("iol_catalog_receipts","asset_received_at,settlement_received_at,asset_sha256,settlement_sha256,rejected_at")
    data={}
    latest=[]
    for k,rr in book.items():
        tab=data.setdefault(k[1],Counter());tab["total"]+=1
        if len(rr)>1:tab["duplicate"]+=1
        led=matrix.get(k,[]);tab["unique_candidate"]+=int(len(led)==1)
        if len(led)==1 and led[0]['can_simulate']==1 and led[0]['status']=='AVAILABLE':tab["eligible"]+=1
        if len(led)==1 and led[0]['checked_at']:latest.append(led[0]['checked_at'])
        items=proofs.get(k,[])
        if len(items)==1:
            tab["receipt"]+=1
            if items[0]["rejected_at"]:tab["rejected"]+=1
            elif clocks(items[0],now):tab["ordered_native_clocks"]+=1
    return dict(families=data,raw=sum(map(len,book.values())),keys=len(book),hash=hashlib.sha256(json.dumps(list(book),separators=(",",":")).encode()).hexdigest(),
        candidate_keys=len(matrix),unmatched=len(matrix.keys()-book.keys()),native_keys=len(proofs),unmatched_proofs=len(proofs.keys()-book.keys()),
        last_check=max(latest or [None]),summary=family_summary(Projection(store)).rows)

def focused_books():
    names=("DLR/DIC26","DLR/ENE27","DLR/FEB27","AD1LD","BDCLD","BUE7D","GP39D","MGCVD","RC8CD","SOC3D","AD1LC","BDCLC","BUE7C","GP39C","MGCVC")
    records=[]
    for name in names:
        for x in rows("""SELECT ticker,instrument_type,market,currency,settlement FROM financial_instrument_catalog WHERE ticker=? LIMIT 50""",(name,)):
            history=rows("""SELECT id,source,book_at,trade_at,metadata_source,bid,bid_size,ask,ask_size,observed_at,received_at,opening_block_reason
              FROM market_snapshots INDEXED BY idx_snapshot_identity WHERE (symbol,asset_class,market,currency,settlement)=(?,?,?,?,?)
              ORDER BY id DESC LIMIT 1""",tuple(x[k] for k in CATALOG_KEY))
            records.append(dict(x,last=history[0] if history else None))
    return records

def exit_transitions():
    # Only state codes and precise clocks for the archived PAPER book. No free-form log text.
    items=[]
    for r in rows("""SELECT e.paper_id,e.event_at,substr(e.detail,1,128) head FROM paper_events e
        INDEXED BY idx_shadow_event_type_at_jd JOIN paper_positions p ON p.paper_id=e.paper_id
        WHERE e.event_type='PAPER_EXIT_STATE' AND p.source='PRODUCTION_PAPER'
        AND julianday(e.event_at)>=julianday('2026-08-30')
        AND julianday(e.event_at)<julianday('2026-12-12T12:00:00Z')
        ORDER BY julianday(e.event_at), e.id LIMIT 4001"""):
        tokens=(r.pop("head") or "").split(";",2)
        codes=[v.strip() if re.fullmatch("[A-Z0-9_]{1,80}",v.strip()) else None for v in tokens[:2]]
        items.append(dict(r,codes=codes))
    return dict(clipped=len(items)>4000,rows=items[:4000])

def exit_times():
    return rows("""SELECT p.paper_id,i.due_at,i.cause,i.supervised_at,i.attempts, 
                  t.evaluated_at AS triggered_at,t.book_at AS trigger_book_at,t.bid AS trigger_bid,
                  a.evaluated_at AS first_assessment,b.evaluated_at AS last_assessment
             FROM paper_positions p LEFT JOIN paper_exit_intents i ON p.paper_id=i.paper_id
             LEFT JOIN paper_exit_triggers t ON t.paper_id=p.paper_id
             LEFT JOIN paper_exit_assessments a ON a.paper_id=p.paper_id AND a.phase='ORIGINAL'
             LEFT JOIN paper_exit_assessments b ON b.paper_id=p.paper_id AND b.phase='LATEST'
             WHERE p.status='CLOSED' AND p.source='PRODUCTION_PAPER' ORDER BY p.closed_at DESC LIMIT 201""")

def original_terms():
    out = []
    for row in rows("""SELECT paper_id, opened_at, closed_at, status, close_reason, symbol, asset_class, strategy_version,
             CASE WHEN length(features_json)<=262144 THEN features_json END j
             FROM paper_positions WHERE source='PRODUCTION_PAPER' ORDER BY opened_at DESC LIMIT 201"""):
        packed = row.pop("j")
        try:
            features = json.loads(packed) if packed else {}
            assert isinstance(features,dict)
            policy = features.get("exit_policy") or {}
            signal = features.get("entry_signal_inputs") or {}
            shadow = features.get("entry_horizon_shadow") or {}
            econ=features.get("economics")
            econ=econ if isinstance(econ,dict) else {}
            cc=econ.get("cost_contract") or {}
            if not isinstance(cc,dict):cc={}
            row["gate"]={k:econ.get(k) for k in ("modeled_tariff","full_leg_rate","rebated_leg_rate","intraday_rebate_eligible","net_reward_per_unit","net_loss_per_unit","net_reward_risk","breakeven_win_rate","minimum_net_reward_risk","passed","reason_code")}
            row["fee"]={k:cc.get(k) for k in ("policy_sha256","tariff_provenance","policy_version","source")}
            row.update(vector=[{k:v.get(k) for k in ("price","source_at","received_at")} for v in (signal.get("price_samples") or [])[-8:] if type(v) is dict],economics={k:features.get(k) for k in ("spread","momentum","samples","paper_threshold","signal_window_minutes","contract_cash_multiplier")},
                signal={k:signal.get(k) for k in ("eod_at","available_at","momentum","spread","samples","price_sample_status")},
                sensitivity={k:shadow.get(k) for k in ("available_at","state","full_rate","matched_rate","bid_move_to_breakeven","signal_span_s")},
                score=(features.get("candidate") or {}).get("score") or features.get("score"),fallback_deadline=features.get('eod_deadline'),style=features.get("execution_style"),scalping_minutes=features.get("scalping_max_hold_minutes"),
                 horizon={k:policy.get(k) for k in ("mode","max_hold_minutes","eod_at","end_of_day","eod_disposition","maturity_at","execution")})
        except (ValueError,AttributeError,TypeError,AssertionError):
            row.update(state="INVALID_OR_MISSING")
        out.append(row)
    return {"positions":out[:200],"clipped":len(out)>200}

def model_cost():
    from rc6_performance.costs import paper_cost_contract
    c=paper_cost_contract("ACCIONES","ARS",now.isoformat(),symbol="BBAR",market="BYMA",settlement="A-24HS",market_data_channel="IOL_REST")
    r=c.diagnostic()
    return {k:r.get(k) for k in ("policy_sha256","policy_version","tariff_provenance","components","source")}

def policy_limits():
    from porota_mode_manager import PAPER_DEFAULTS
    return {k:dict(setting=os.getenv(k),default=PAPER_DEFAULTS.get(k)) for k in
          ("PAPER_MAX_HOLD_MINUTES","PAPER_SCALPING_MAX_HOLD_MINUTES","PAPER_SPOT_CARRY_POLICY")}

def road():
    from rc6_validation_projection import read
    answer=read(now=now)
    review=answer["current_review"]
    return dict(release=review["source_sha"],installed=review["deployment_sha"],when=review["evaluated_at"],
                checkpoints={k:{f:r.get(f) for f in ("milestone","criteria_status","criteria_evidence","verified_count","required_count","implementation_status","objective","evidence_status","work_status")} for k,r in review["milestones"].items()})

def horizon():
    from rc6_shadow_runtime.tenure import read
    d=read(Projection(store).shadow_root, now)
    if not d: return dict(state="NO_MATCHING_CUT")
    return {k:v for k,v in d.items() if k!="cases"} | {"state":"BOUND","observations":len(d["cases"])}

with Store(database_path(),now=now) as store:
    db = store.connection
    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction
    runtime = Projection(store).runtime
    assert now.date().isoformat()=="2026-12-13"
    assert runtime["mode"] == "PRODUCTION_PAPER" and runtime["real_orders_sent"] == 0
    records = {fn.__name__:section(fn,9 if fn in (profile_results,time_exit) else 4) for fn in (
        road, policy_limits, spot_rules, original_terms, account, closures, exit_times, fills, current_intents,
        time_exit, eod_envelope, placements, restatement, visible, family_cases, horizon, signal_tail, tick,
        settlements, installed_readings, trading_readings, learning, profile_results, focused_books, census, exit_transitions, model_cost)}
    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction
    packed = base64.b64encode(gzip.compress(json.dumps(records,default=str,separators=(",",":"),allow_nan=False).encode(),5)).decode()
    if len(packed)>11000000:
        print(json.dumps(dict(probe_error="PAGE_SIZE",size=len(packed))))
    else:
        print(json.dumps(dict(page=0,compressed=packed,mode=runtime["mode"],real_orders_sent=0,
                identity_ttl_seconds=ttl,observed_at_utc=now.isoformat(),query_only=True)))
'''
def on_host(check_continuity):
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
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
        carried = {}
        import base64,gzip
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=65)
            if result.returncode:
                raise ValueError("OBSERVER_READ_UNVERIFIED")
            page=json.loads(result.stdout)
            if page.get("probe_error"):
                return dict(page,state="BLOQUEADO",read_only=True)
            assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
            payload["chunks"].append(page)
        latest,_=read_release_state(user)
        if current != latest or database_snapshot(ROOT / DB_RELATIVE) != current["database"]:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",operating_mode=current["operating_mode"],execution_mode=current["execution_mode"],shadow_isolated=current["shadow_isolated"],roles_running=True)


def main():
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3] == "inspect"
    check_continuity = False
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["deployment_sha"] == "a1f2221850e202a5607066b9986147efa3c10f18" and coordinates["source_tree"] == "f1f9267b4aeac9e4dbaae61c5696dabb69e1bc4d"
    assert coordinates["real_orders_sent"] == 0
    source += "\ntry:\n print(json.dumps(on_host(" + repr(check_continuity) + "), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>12582912:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
