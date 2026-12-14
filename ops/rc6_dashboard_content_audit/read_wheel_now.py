"""Read only the installed PAPER scenario and closed-market evidence for issue 1093."""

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
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).hour<9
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
    assert not check.allowed and report["spot"]!="OPEN"
    marker=bind_deploy(path.parent.parent,build=sys.argv[1],tree=sys.argv[2],now=now)
    assert marker["real_orders_sent"]==0
    sched=read_object(path.parent.parent/SCHEDULER_REF)
    report["scheduler"]=[stamp(sched.get("recorded_at")),len(sched.get("timers",[])),_scheduler_evidence(sched,now,marker)]
    def trusted(p):return admission._read_gate(p,root_owned=True)
    status,sha,ts=admission._iol_t10_state(admission.RUNTIME_V2_RECEIPT,trusted,now=local,candidate=sys.argv[1])
    report["t10"]=[status,sha,ts.isoformat() if ts else None]
    report["health"]=[[safe(c),safe(s),stamp(a),stamp(b)] for c,s,a,b in db.execute(
        "select component,state,checked_at,last_success_at from api_health where component like 'IOL%' limit 50")]
    report["notifications"]=[[safe(k),safe(s),stamp(t),stamp(sent),bool(ack),n,
        "GO" if re.search(r"\bGO\b",b) else "HOLD" if "HOLD" in b else None] for k,s,t,sent,ack,n,b in db.execute(
        """select kind,state,created_at,sent_at,message_id,attempts,body from paper_notification_outbox
        where created_at>='2026-12-11T03:00:00' and (event_key LIKE 'session-phase:%' or kind like '%PREOPEN%')
        order by id desc limit 20""")]
    report["catalog_clocks"]={}
    for table,field in (("financial_instrument_catalog","last_seen_at"),("candidate_identity_v2","checked_at")):
        report["catalog_clocks"][table]=[[safe(f),safe(s),n,stamp(a),stamp(b)] for f,s,n,a,b in db.execute(
            "select instrument_type,status,count(*),min("+field+"),max("+field+") from "+table+" group by 1,2 limit 150")]
    report["db"]=[path.stat().st_size,Path(str(path)+"-wal").stat().st_size if Path(str(path)+"-wal").is_file() else 0]
    report["candles"]=list(db.execute("""select state,heartbeat_at,cursor,(select count(*) from candle_dirty),
        (select count(*) from market_snapshots where id>cursor) from candle_worker_state where id=1""").fetchone())
    assert report["candles"][0] in ("RUNNING","ERROR","STOPPED","BACKLOG")
    start,end="2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00"
    counts=defaultdict(Counter)
    clocks={}
    releases=Counter()
    decisions=db.execute("""SELECT d.symbol,d.decision_key,d.action,d.reason,d.decided_at,
        json_extract(d.features_json,'$.reason_code'),json_extract(d.features_json,'$.observed_signal.entry_gate_trace.first_veto'),
        g.final_result,g.reason,g.technical_gate,g.patrimonial_gate,g.paper_id,
        json_extract(e.payload_json,'$.runtime.git_sha')
        FROM paper_decisions d left join trade_gate_evaluations g on g.decision_key=d.decision_key
        left join decision_evidence_snapshots e on e.decision_key=d.decision_key
        WHERE d.source='PRODUCTION_PAPER' AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
        order by d.id limit 10001""",(start,end))
    for index,(sym,key,action,why,at,reason,veto,result,block,tech,risk,pid,release) in enumerate(decisions):
        assert index<10000
        parts=key.split(":")
        assert parts[1]==sym
        identity=tuple(map(safe,(sym,parts[2],parts[5],parts[4],parts[3])))
        cause=why.removeprefix("STRATEGY_NOT_VALIDATED: ")
        event=tuple(map(safe,(action,block or veto or reason or cause,result,tech,risk)))
        counts[identity][event+(bool(pid),)]+=1
        t=stamp(at)
        times=clocks.setdefault(identity,[t,t])
        times[0],times[1]=min(times[0],t),max(times[1],t)
        releases[release if re.fullmatch("[0-9a-f]{40}",str(release)) else "UNKNOWN"]+=1
    report["decisions"]=[[key,clocks[key],[list(k)+[n] for k,n in c.items()]] for key,c in counts.items()]
    report["decision_sources"]=releases
    from rc6_iol_reference_inventory import family_catalog_assessments
    report["assessments"]={safe(k):{n:v.get(n) for n in ("assessment_at","source_as_of","checked","contract_verified","corroborated","reasons")}
        for k,v in family_catalog_assessments(path,now).items()}
    report["receipt_times"]=[[safe(f),n,stamp(t),stamp(u),r] for f,n,t,u,r in db.execute(
        "select instrument_type,count(*),max(asset_received_at),max(settlement_received_at),count(rejected_at) from iol_catalog_receipts group by 1 limit 50")]
    def delta(a,b):
        if a and b:return round((datetime.fromisoformat(a)-datetime.fromisoformat(b)).total_seconds()*1000,3)
    report["realized"]={cur:[[stamp(ts),str(Decimal(pnl))] for ts,pnl in db.execute(
        "select measured_at,realized_pnl from paper_equity_by_currency where currency=? order by id desc limit 1",(cur,))]
        for cur in ("ARS","USD_MEP")}
    def admissions():
        from be_paper_engine import PaperStore
        links=Counter()
        gaps=[]
        for pos in db.execute("""select p.paper_id,p.symbol,p.opened_at,p.features_json as pf,l.features_json as lf
              from paper_positions p left join paper_learning_samples l using(paper_id)
              order by p.opened_at desc limit 500"""):
            p,l=json.loads(pos["pf"] or "{}"),json.loads(pos["lf"] or "{}")
            name="financial_admission_snapshot_key"
            if p.get(name):links["position"]+=1
            if not l.get(name):
                links["no_sample_key"]+=1
                continue
            try:
                d=PaperStore.financial_admission_snapshot(db,l[name],l[name.replace("_key","_sha256")],paper_id=pos["paper_id"])
                links["attested"]+=1
                if pos["opened_at"]>=start and pos["opened_at"]<end:
                    gaps.append([safe(pos["symbol"]),stamp(pos["opened_at"]),stamp(d.get("admission_at")),
                        stamp(d.get("captured_at")),delta(d.get("captured_at"),pos["opened_at"])])
            except (ValueError,KeyError):
                links["rejected"]+=1
        return [links,gaps]
    def learning():
        from rc6_counterfactual_results import read_page
        from rc6_counterfactual_close import read_page as current
        out={}
        for k,values in [("profiles",read_page(as_of=now,session="2026-12-11",limit=1,source_connection=db)),
            ("closure",current(as_of=now,session="2026-12-11",offset=0,limit=1))]:
            out[k]={i:values.get(i) for i in ("state","as_of","release_sha","manifest","revision","inspected",
                "decision_total","total","native","reconstructed","excluded","counts","comparable","summary")}
        return out
    def flow():
        from rc6_paper_family_lifecycle import fund_risk_snapshot,fund_cash_effect,future_cash_effect
        from bt_caucion_paper import CaucionBook
        f=fund_risk_snapshot(None,"ARS",now,connection=db)
        return dict(fund_reconciled=f["cash_effect"]==fund_cash_effect(None,"ARS",now,connection=db),
            realized=str(f["realized"]),stale=f["stale"],unpriced=f["unpriced"],committed=str(f["committed"]),
            exposure=str(f["exposure"]),unrealized=str(f["unrealized"]),net_flow=str(f["cash_effect"]),
            repo=str(CaucionBook(None).cash_effect("ARS",now,connection=db)),
            futures=str(future_cash_effect(None,"ARS",now,connection=db)))
    def nav():
        file=Path("/app/data/market/iol_family_reference_latest.json")
        assert file.is_file() and not file.is_symlink() and file.stat().st_size<4194304
        native=_read(file)
        assert native["real_money_authorized"] is False
        rows=[]
        for symbol,history in native.get("fci_nav_histories",{}).items():
            series=observed_history(history,symbol,history["currency"],now)
            day=max(series,default=None)
            from rc6_fund_nav_history import nav_attempt
            observed=nav_attempt(native.get("fci_nav_reads",{}).get(symbol),symbol,history["currency"],now,history)
            rows.append([safe(symbol),safe(history["currency"]),day,stamp(series[day]["known_at"]) if day else None,
                stamp(history["last_read_at"]),safe(history.get("last_read_state")),history.get("cafci_class_id"),observed])
        return rows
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
        cut=read_cut(root,as_of=now)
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
    def audit_ledger():
        from bl_candle_engine import fingerprint
        from bs_instrument_contracts import family_name
        from cf_sale_settlement import modeled_sale_settlement_date, validated_sale_settlement,t1_full_date_release_enabled
        from bt_caucion_paper import pending_proceeds
        from cd_spot_ledger import entry_terms
        from rc6_trader_dashboard.projection import Store,Projection
        from rc6_portfolio_sessions import session_diagnostics
        out={"modeled_t1":t1_full_date_release_enabled(),"marks":{},"friday":[]}
        # Use the same bounded query-only view as Trading > Inversión.
        with Store(path,now=now) as view:
            assert view.connection.execute("PRAGMA query_only").fetchone()[0]==1
            view.connection.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
            assert view.connection.execute("SELECT count(*) FROM paper_positions").fetchone()[0]<=500
            cohorts,problem=session_diagnostics(view)
            assert not problem and len(cohorts)<=80 and all(not c["entry_authority"] for c in cohorts)
            allowed=("asset_class","currency","trades","days","symbols","first_day","last_day","mean_daily_net_return_pct",
                "hac_se_pct","hac_lags","block_days","block_low_pct","block_high_pct","block_replicates","block_seed",
                "without_day_min_pct","without_day_max_pct","without_symbol_min_pct","without_symbol_max_pct",
                "later_days","later_mean_pct","entry_authority","basis")
            out["cohorts"]=[dict({k:c.get(k) for k in allowed},ok=not c.get("problem"),
                                    strategy=safe(c.get("strategy_version","").upper())) for c in cohorts]
            for m in Projection(view).balances().rows:
                currency=m["currency"]
                assert re.fullmatch(r"[A-Z_]{3,12}",currency)
                out["marks"][currency]=dict(at=stamp(m["measured_at"]),state=safe(m["valuation_state"]),
                    stale=m["stale_positions"],reconciled=m["reconciliation_state"]=="Conciliado",
                    delta=m.get("reconciliation_delta"),pending=str(m["pending_proceeds"]),
                    computed_pending=str(pending_proceeds(None,now,currency,connection=view.connection)))
            assert not view.errors and out["marks"]
        summary=Counter()
        seen=Counter()
        for number,f in enumerate(db.execute("""SELECT f.id, f.paper_id, f.filled_at, f.side,f.price,f.quantity,f.costs,f.slippage,
            p.symbol,p.asset_class,p.market,p.currency,p.settlement,p.entry_cost,p.entry_price,p.quantity AS original,
            CASE WHEN length(p.features_json)<=262144 THEN p.features_json END as features_json,
            b.instrument_key,b.side as consumed_side,b.quantity as consumed_qty,b.book_at,
            CASE WHEN length(b.book_json)<=4096 THEN b.book_json END as book_json,
            s.net_proceeds as sn,s.available_at as sa,s.basis as sb,s.paper_id as sp,
            r.net_proceeds as rn,r.available_at as ra,r.basis as rb,r.currency as rc
            FROM paper_fills f JOIN paper_positions p ON p.paper_id=f.paper_id
            LEFT JOIN paper_book_consumption b ON b.fill_id=f.id
            LEFT JOIN paper_spot_sales s ON s.fill_id=f.id
            LEFT JOIN paper_sale_receivables r ON r.paper_id=f.paper_id
            WHERE f.source='PRODUCTION_PAPER' AND p.source=f.source ORDER BY f.id LIMIT 1001""")):
            assert number<1000
            summary["fills"]+=1
            buy=f["side"]=="BUY_SIMULATED"
            assert buy or f["side"]=="SELL_SIMULATED"
            key=dict(symbol=f["symbol"],family=family_name(f["asset_class"]),market=f["market"],
                     currency=f["currency"],settlement=f["settlement"])
            price,qty,slip,fees=map(Decimal,(f["price"],f["quantity"],f["slippage"],f["costs"]))
            t=stamp(f["filled_at"])
            rec=dict(id=f["id"],symbol=safe(f["symbol"]),when=t,side=safe(f["side"]),quantity=str(qty))
            if f["book_at"] and f["book_json"]:
                book=json.loads(f["book_json"])
                summary["books"]+=1
                aligned=(f["instrument_key"]==fingerprint(key) and f["consumed_side"]==f["side"] and
                           Decimal(f["consumed_qty"])==qty and delta(t,f["book_at"])>=0)
                side="ask" if buy else "bid"
                ref=Decimal(book[side])
                size=Decimal(book[side+"_size"])
                assert ref>0 and size>=0
                adjusted=price-ref if buy else ref-price
                idx=(f["instrument_key"],f["book_at"],side)
                seen[idx]+=qty
                summary["identity_and_clock"]+=int(aligned)
                summary["slippage_exact"]+=int(adjusted==slip)
                summary["two_bps"]+=int(adjusted*10000==ref*2)
                summary["in_10pct"]+=int(seen[idx]*10<=size)
                rec.update(book_at=stamp(f["book_at"]),age_ms=delta(t,f["book_at"]),aligned=aligned,
                    bid=str(Decimal(book["bid"])),ask=str(Decimal(book["ask"])),size=str(size),
                    cumulative_consumed=str(seen[idx]),cost_matches=adjusted==slip,
                    slippage_bps=str(adjusted*10000/ref))
                if start<=t<end:
                    quotes=[]
                    for bid,ask,bs,az,at,opened in db.execute("""SELECT bid,ask,bid_size,ask_size,observed_at,book_at
                      FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd
                      WHERE source='PRODUCTION_PAPER' AND metadata_source='IOL_REST'
                      AND julianday(observed_at)>=julianday(?) AND julianday(observed_at)<=julianday(?)
                      AND symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
                      ORDER BY julianday(observed_at),id LIMIT 1501""",
                      (f["book_at"],t,f["symbol"],f["asset_class"],f["settlement"],f["currency"],f["market"])):
                        if (opened and delta(opened,f["book_at"])==0 and delta(t,at)>=0 and delta(at,opened)>=0
                             and all(Decimal(book[k])==Decimal(x) for k,x in
                               (("bid",bid),("ask",ask),("bid_size",bs),("ask_size",az)))):
                            quotes.append(stamp(at))
                    rec.update(matching_observations=len(quotes),first=quotes[0] if quotes else None,
                               last=quotes[-1] if quotes else None)
            if not buy:
                summary["sells"]+=1
                partial=f["sp"] is not None
                basis,available,net=(f["sb"],f["sa"],f["sn"]) if partial else (f["rb"],f["ra"],f["rn"])
                if basis:
                    summary["receipts"]+=1
                    row=dict(f)
                    row["quantity"]=f["original"]
                    factor=entry_terms(row)[3]
                    net=Decimal(net)
                    economic=((f["sp"]==f["paper_id"] and f["rb"] is None if partial else f["rc"]==f["currency"])
                              and price*qty*factor-fees==net)
                    summary["net_matched"]+=int(economic)
                    args=dict(family=f["asset_class"],market=f["market"],currency=f["currency"])
                    when=validated_sale_settlement(f["settlement"],t,available,basis,**args)
                    summary["held_now"]+=int(when is None or when>now)
                    rec.update(basis=safe(basis),partial_ledger=partial,matched=economic,net=str(net),
                        settlement_day=modeled_sale_settlement_date(f["settlement"],t,**args),
                        paper_boundary=when.isoformat() if when else None,pending=when is None or when>now)
            if start<=t<end:out["friday"].append(rec)
        out["receipts"]=summary
        return out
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
    def chronology():
        from rc6_shadow_profiles import input_clock_error,SPECIALIZED_CLOCKS
        items=Counter()
        versions=Counter()
        for i,(when,raw,fingerprint) in enumerate(db.execute("""SELECT captured_at,
            CASE WHEN length(payload_json)<262144 THEN payload_json END,payload_sha256
            FROM decision_evidence_snapshots WHERE captured_at>=? AND captured_at<?
            ORDER BY captured_at,decision_key LIMIT 6001""",(start,end))):
            assert i<6000 and raw and hashlib.sha256(raw.encode()).hexdigest()==fingerprint
            obj=json.loads(raw)
            rt=obj.get("runtime") or {}
            quote=obj.get("quote_used") or {}
            issue=input_clock_error(obj,quote,when,now)
            family=quote.get("asset_class")
            strategy=rt.get("strategy_id")
            group=strategy in SPECIALIZED_CLOCKS.get(family,())
            items[safe(family),group,safe(issue or "CAUSAL")]+=1
            sha=rt.get("git_sha")
            versions[sha if re.fullmatch("[0-9a-f]{40}",str(sha)) else "UNKNOWN"]+=1
        return dict(counts=[list(k)+[n] for k,n in items.items()],versions=versions)
    def lineage():
        from cg_paper_workspace import artifact_root,checked_path
        from rc6_scalping_retrospective import DB_NAME, _guard, _encode,MAX_CELL
        from contextlib import closing
        dataset=_guard(db)
        source=path.stat()
        ledger=checked_path(artifact_root(path)/"reports"/DB_NAME)
        assert ledger.is_file() and not os.path.samestat(ledger.stat(),source)
        with closing(sqlite3.connect(ledger.as_uri()+"?mode=ro",uri=True,timeout=.25)) as learning:
            learning.execute("PRAGMA query_only=ON")
            assert learning.execute("PRAGMA query_only").fetchone()==(1,)
            learning.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
            learning.execute("BEGIN")
            run=learning.execute("""SELECT r.id,p.published_sha256,r.candidate_scanned,r.cycle_scanned,r.cutoff
                FROM scalping_audit_runs r JOIN scalping_audit_publications p ON r.id=p.run_id
                WHERE r.dataset=? AND r.source_dev=? AND r.source_inode=? AND r.release_sha=?
                AND r.stage='DONE' AND p.published_sha256 IS NOT NULL ORDER BY r.id DESC LIMIT 1""",
                (dataset,source.st_dev,source.st_ino,sys.argv[1])).fetchone()
            assert run and re.fullmatch("[0-9a-f]{64}",run[1])
            links=learning.execute("""SELECT count(*),count(distinct h.k),count(distinct h.source_sha256)
                FROM scalping_audit_cycle_links h JOIN scalping_audit_publications p ON p.run_id=h.run_id
                WHERE h.dataset=? AND h.source_dev=? AND h.source_inode=? AND p.published_sha256 IS NOT NULL""",
                (dataset,source.st_dev,source.st_ino)).fetchone()
            matched,missing=0,0
            witnesses=Counter()
            for k,h,key,received,completed in learning.execute("""SELECT j.k,c.source_sha256,c.source_id,c.attempted_at,
                json_extract(c.record,'$.completed_at') FROM scalping_audit_claims j
                JOIN scalping_audit_evaluations e ON e.run_id=j.run_id AND e.k=j.k
                JOIN scalping_audit_cycles c ON c.run_id=j.run_id AND c.source_id=j.cycle_id
                WHERE j.run_id=? AND e.claim_count=1 AND e.candidate_count=1 AND e.invalid_claim_count=0
                AND json_type(c.record,'$.incomplete')='false' AND json_type(c.record,'$.pre_evaluation_exclusions')='array'
                LIMIT 5001""",(run[0],)):
                assert matched+missing<5000
                link=learning.execute("""SELECT 1 FROM scalping_audit_cycle_links WHERE dataset=? AND source_dev=?
                    AND source_inode=? AND k=? AND source_sha256=? AND source_rowid=? AND attempted_at=? AND completed_at=?""",
                    (dataset,source.st_dev,source.st_ino,k,h,key,received,completed)).fetchone()
                if not link:
                    missing+=1
                    continue
                matched+=1
                witnesses[key,h]+=1
            native=0
            for key,h in witnesses:
                row=db.execute("""SELECT rowid,attempted_at,completed_at,evaluated_count,
                    CASE WHEN length(CAST(detail AS BLOB))<=? THEN detail END
                    FROM intraday_scalping_iol_cycles WHERE rowid=?""",(MAX_CELL,key)).fetchone()
                if row and hashlib.sha256(_encode(list(row)).encode()).hexdigest()==h:
                    native+=witnesses[key,h]
            assert native==matched and matched>0 and not missing
            return dict(dataset_hash=hashlib.sha256(dataset.encode()).hexdigest(),published_sha256=run[1],
                scanned=run[2],cycles=run[3],cutoff=stamp(run[4]),witnesses=links,matched=matched,missing=missing,native=native)
    def criteria():
        from rc6_validation_projection import read as review
        cut=review(now=now)["current_review"]
        assert cut["source_sha"]==sys.argv[1] and cut["entry_authority"] is False
        assert cut["deployment_sha"]==marker["deployment_sha"] and cut["campaign_modified"] is False
        return {key:[[k,safe(v["status"]),stamp(v.get("observed_at")),safe(v.get("review_source"))]
                     for k,v in check.get("criteria_evidence",{}).items()]
                for key,check in cut["milestones"].items() if re.fullmatch(r"M(?:10|11|[0-9])",key)}
    def archive():
        info=read_receipt(path,now)
        raw=_read(receipt_path(path))
        assert info["source_sha"]==sys.argv[1] and info["receipt_sha256"]==raw["receipt_sha256"]
        assert raw["session"]=="2026-12-11" and not info["paper_entry_authority"]
        from rc6_iol_daily_eod import _selection_digest, EOD_QUERY_POLICY
        assert not Path("/app/ops/policy/rc6-iol-daily-reconciliation-v1.json").exists()
        assert raw["query_policy"] == EOD_QUERY_POLICY
        assert info["all_families_approved"] is False and info["density_authority"] is False
        assert info["settlement"] == "UNREPORTED" and sum(info["reason_counts"].values()) == info["pending_series"]
        series, additional, hashes = {}, {}, {}
        focus=("BMA","BBAR","AL30","AL35","AO29")
        records=receipt_path(path).parent/"iol_daily_eod_records"
        for label,target in sorted(raw["targets"].items()):
            symbol=target["symbol"]
            assert re.fullmatch("[A-Z0-9][A-Z0-9._-]{0,39}",symbol) and label==symbol+"|"+target["market"]
            entry=raw["entries"].get(label,{})
            reason=entry.get("reason","NOT_QUERIED")
            if not re.fullmatch("[A-Z0-9_]{1,120}",reason):
                reason="UNCLASSIFIED"
            item={"state":entry.get("state","NOT_QUERIED"), "required":target["required"], "family":target["keys"][0][1]}
            if symbol in focus and target["market"]=="BCBA":
                series[symbol]=item
            elif len(additional)<100:
                additional[label]=item
            item["status"]=entry.get("http_status") if type(entry.get("http_status")) is int else None
            cap=entry.get("capture") or {}
            if not cap.get("bar"):
                item["reason"]=reason
                diag=entry.get("normalization_diagnostic")
                if valid_normalization_diagnostic(diag):
                    item.update(rows=diag["row_count"],validation=diag["specific_validation_reason"],
                                fields=diag["first_bar_field_types"],flags=diag["clock_flags"])
                continue
            row=cap["bar"]
            bar_stamp=datetime.fromisoformat(row["provider_bar_at"])
            proof=cap["session_selection"]
            assert bar_stamp.tzinfo and proof["policy"]==EOD_QUERY_POLICY
            assert proof["method"] in ("EXPLICIT_DAILY","NATIVE_SESSION_CLOSE","SESSION_SUMMARY","SESSION_VOLUME_SNAPSHOT")
            assert _selection_digest(cap)==proof["result_sha256"]
            assert cap["readiness"]=="NONE" and cap["density_authority"] is False
            assert entry["capture_sha256"]==digest(cap) and _read(records/(digest(cap)+".json"))==cap
            assert (cap["symbol"],cap["market"])==(symbol,target["market"])
            assert (datetime.fromisoformat(entry["first_known_at"])<=datetime.fromisoformat(cap["known_at"])
                    <=datetime.fromisoformat(entry["last_query_at"])<=now)
            item.update(record_valid=True,session=cap["session"],method=proof["method"],
                        wire_rows=proof["wire_rows"],excluded_session_rows=proof["excluded_session_rows"],
                        outside_session_rows=proof["outside_session_rows"],known_at=cap["known_at"],
                        first_known_at=entry["first_known_at"],provider_bar_at=bar_stamp.isoformat(),
                        bar_sha256=digest([symbol,cap["market"],cap["session"],int(bar_stamp.timestamp()),
                            *[format(Decimal(row[f]).normalize(),'f') for f in ("open","high","low","close","volume")]]))
            hashes[label]=item["bar_sha256"]
            first=entry.get("first_capture_sha256")
            if first:
                old=_read(records/(first+".json"))
                assert digest(old)==first and old["known_at"]==entry["first_known_at"]
                item["prior_record_retained"]=first!=digest(cap)
        extension=raw["catalog_extension"]
        # Verify every successful rotating reference, including prior batches not present in targets.
        archived={}
        for label,progress in raw["catalog_progress"].items():
            if progress[1]!="OK":continue
            fingerprint,status,capture_sha256=progress
            assert re.fullmatch(r"[0-9a-f]{64}",capture_sha256)
            assert re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}\|(BCBA|NYSE|NASDAQ)",label)
            stored=_read(records/(capture_sha256+".json"))
            symbol,market=label.split("|")
            assert digest(stored)==capture_sha256 and stored["session"]==extension["sessions"][market]
            assert (stored["symbol"],stored["market"])==(symbol,market)
            assert stored["readiness"]=="NONE" and stored["density_authority"] is False
            assert stored["session_selection"]["policy"]==EOD_QUERY_POLICY
            assert _selection_digest(stored)==stored["session_selection"]["result_sha256"]
            bar=stored["bar"]
            bar_stamp=datetime.fromisoformat(bar["provider_bar_at"])
            assert bar_stamp.tzinfo and bar_stamp<=datetime.fromisoformat(stored["known_at"])<=now
            archived[label]=digest([symbol,market,stored["session"],int(bar_stamp.timestamp()),
                             *[format(Decimal(bar[f]).normalize(),'f') for f in ("open","high","low","close","volume")]])
            assert hashes.get(label,archived[label])==archived[label]
        assert len(archived)==extension["observed"]

        for totals in [extension,*extension["by_family"].values()]:
            assert totals["series"]==totals["observed"]+totals["unqueried"]+totals["held"]+totals["deferred"]
        assert sum(g["series"] for g in extension["by_family"].values())==extension["series"]
        assert info["reference_verified_native_series"]+sum(info["reference_reason_counts"].values())==info["reference_required_native_series"]
        # A rotating reference can leave the current batch without being lost.
        # Follow only the key cohort named in #1093 and validate the whole counter.
        focus_labels={k+"|BCBA" for k in ("42986","71090","71092","81662","81663","ABBV","ABEV3",
                 "ABEV","ALUC1050DI","ALUC1150DI","AUSO","AZUC","BAES","BLD25","BLL25","D15E7")}
        progress=raw["catalog_progress"]
        assert extension["state"]=="OBSERVED"
        assert len(progress)==extension["series"]-extension["unqueried"]
        targets={}
        for label in sorted(focus_labels):
            row=progress.get(label)
            if not row:
                targets[label]=["NO_PROGRESS",None,None]
            elif row[1]=="OK":
                targets[label]=["OK",None,archived[label]]
            else:
                code=row[3] if len(row)>3 and type(row[3]) is int else None
                targets[label]=[safe(row[5] if row[1]=="DEFERRED" else row[1]),code,stamp(row[2])]
        assert all(re.fullmatch(r"[A-Za-z0-9_|]+",key) and
                      (type(value) is bool or re.fullmatch(r"[a-zA-Z0-9$_.\-|]{1,90}",value))
                  for key,value in raw["catalog_cursor"].items())
        safe_batch={k:v for k,v in raw["batch_diagnostic"].items() if (type(v) in (bool,int)
                      or v is None or k in ("stop_reason","last_family","next_family","next_turn",
                                               "resume_after","rate_cause","http_status_counts","resume_stage"))}
        assert info["verified_native_series"]+info["pending_series"]==info["required_native_series"]
        from rc6_scalping_retrospective import _guard as checked_dataset
        assert raw["paper_dataset_id"]==checked_dataset(db)

        return dict(session=raw["session"],hash=info["receipt_sha256"],source=info["source_sha"],
            fixed=series,batch=additional,confirmed=archived,rotation=extension,
            periodic=raw.get("periodic_archive"),last=stamp(raw["known_at"]),
            attempts=info["attempted_this_run"],reason_counts=info["reference_reason_counts"],
            cohort=info["source_cohort_sha256"],batch_diagnostic=safe_batch,watch=targets,cursor=raw["catalog_cursor"])
    for name,fn in [("workers",workers),("ledger",audit_ledger),("chronology",chronology),("lineage",lineage),("criteria",criteria),("archive",archive),("admissions",admissions),("learning",learning),("flow",flow),("nav",nav),("shadow",shadow)]:
        try:report[name]=fn()
        except Exception as e:
            import traceback
            report[name]=dict(state="NO_VERIFICADO",kind=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
    assert state()==("PRODUCTION_PAPER",0)
    db.rollback()
    census=sectors.snapshot(path,now)
    assert not census["paper_entry_authority"]
    rows=census.pop("rows")
    report["census"]=census
    fields=(*sectors.FIELDS,"data_route","entry","reason","missing","resolution")
    report["keys"]=[[*[safe(row[k]) for k in fields],row["scanner"],bool(row["sector"]),safe(row.get("daily_hold"))] for row in rows]
    assert len(rows)<=30000 and len({tuple(k[:5]) for k in report["keys"]})==len(rows)
    assert state()==("PRODUCTION_PAPER",0)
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
            shadow_idle=status["idle"],shadow_status=status["status"],cold_queue=status["cold_queue"],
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


def check_panel(runtime):
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates,dashboard_tunnel
    from scripts.porota_actions_host import validate_runtime_receipt
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    from datetime import datetime, timezone
    from time import sleep
    expected=coordinates(runtime)
    validate_runtime_receipt(runtime,expected,0)
    cases={
        "summary":("",["Universo de claves de mercado","Sector acreditado","Velas diarias IOL"]),
        "sectors":("?channel=sectores",["Cobertura sectorial por familia","Con sector","Ambigüedad diaria"]),
        "keys":("?channel=claves",["Acceso y admisión por clave de mercado","Ruta de datos","Entrada PAPER"]),
        "next":("?channel=claves&offset=10",["Acceso y admisión por clave de mercado","Primer motivo excluyente"]),
        "option":("?channel=claves&family=OPCIONES",["OPCIONES","Acceso y admisión por clave de mercado"]),
        "daily":("?channel=diarias",["Faltantes diarios por mercado y familia","Referencias del lote","Universo diario adicional"])}
    for sym in ("MERV","VALOC","NZC4O","NZC6O","BGD26"):
        cases[sym]=("?channel=claves&q="+sym,["Escáner · serie diaria ambigua","Acceso y admisión por clave de mercado"])
    out={}
    metrics={}
    seen_page=None
    with dashboard_tunnel(expected, os.environ) as base:
        url=urlsplit(base)
        assert url.hostname=="127.0.0.1"
        for name,(query,titles) in cases.items():
            sleep(.4)
            for trial in range(6):
                conn=HTTPConnection(url.hostname,url.port,timeout=10)
                try:
                    conn.request('GET','/universo/coverage'+query)
                    response=conn.getresponse()
                    text=response.read(4194305)
                    assert len(text)<=4194304
                    text=text.decode()
                finally:conn.close()
                if "se está calculando en segundo plano" not in text:break
                sleep(1)
            items=re.findall(r"<tr [^>]*data-row=['\"]true['\"]>([\s\S]*?)</tr>",text)
            if name in ("summary","daily"):
                visible={"Claves de mercado","Sector acreditado","Solo diarias","Bloqueo estructural",
                         "Otras rutas","Ambigüedad diaria","Obligatorias","Referencias del lote","Universo diario adicional"}
                for label,value in re.findall(r"<h2>([^<>]*)</h2><div class='metric-value'>([0-9. /]+)</div>",text):
                    if label in visible and re.fullmatch(r"[0-9.]+(?: / [0-9.]+)?",value):
                        metrics[label]=[int(v.replace(".","")) for v in value.split(" / ")]
            exact=True
            if name=="keys":
                seen_page=items
            if name=="next":
                exact=bool(seen_page) and seen_page!=items
            if name in ("MERV","VALOC","NZC4O","NZC6O","BGD26"):
                focused=[item for item in items if name+" · " in item and "Escáner · serie diaria ambigua" in item]
                count,reason={"MERV":(2,"Requiere controles en rueda"),"VALOC":(1,"Requiere controles en rueda"),
                              "NZC4O":(2,"Suscripción intradiaria ambigua"),"NZC6O":(2,"Suscripción intradiaria ambigua"),
                              "BGD26":(1,"Sector sin acreditar")}[name]
                exact=len(focused)==count and all(reason in item for item in focused)
            if name=="option":
                exact=bool(items) and all("OPCIONES" in item for item in items)
            if name!="summary":
                exact=exact and 0<len(items)<=10 and all("data-detail-dialog=" in item for item in items)
            if name in ("keys","next","option") and "[REDACTED] sensitive detail" in text:exact=False
            out[name]=dict(http=response.status,labels=[t in text for t in titles],rows=len(items),
                           content_valid=exact,
                           verified=response.status==200 and exact and all(t in text for t in titles))
    return dict(state="OBSERVED",read_only=True,dashboard=out,metrics=metrics,source_sha=expected["source_sha"],
        observed_at_utc=datetime.now(timezone.utc).isoformat())

def main():
    sys.path.insert(0,str(Path("installed-code").resolve()))
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3] in ("inspect","panel")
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
    if sys.argv[3]=="panel":
        output=check_panel(coordinates)
        Path(sys.argv[1]).write_text(json.dumps(output,allow_nan=False))
        return 0 if len(output["metrics"])==9 and all(row["verified"] for row in output["dashboard"].values()) else 1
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
