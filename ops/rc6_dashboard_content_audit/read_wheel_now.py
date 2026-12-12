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
        return {"state": "NO_VERIFICADO", "reason": type(exc).__name__,"line":traceback.extract_tb(exc.__traceback__)[-1].lineno}
    finally:
        db.set_progress_handler(None, 0)


def candidates():
    return rows("""SELECT instrument_type,status,can_simulate,count(*) AS n,
        min(checked_at) AS min_checked_at,max(checked_at) AS max_checked_at,
        min(utc_clock(checked_at)) AS first_utc,max(utc_clock(checked_at)) AS last_utc,
        sum(utc_clock(checked_at) IS NULL) AS invalid_clock
        FROM candidate_identity_v2 GROUP BY 1,2,3 ORDER BY 1,2,3""")


def inventory():
    return rows("""SELECT instrument_type,count(*) AS n,min(last_seen_at) AS min_last_seen_at,
        max(last_seen_at) AS max_last_seen_at,min(utc_clock(last_seen_at)) AS first_utc,
        max(utc_clock(last_seen_at)) AS last_utc,sum(utc_clock(last_seen_at) IS NULL) AS invalid_clock
        FROM financial_instrument_catalog GROUP BY 1 ORDER BY 1""")


def coverage():
    return rows("""SELECT instrument_type,declared,queries,observed_count,ready_paper_count,
        discovery_status,checked_at FROM catalog_family_coverage ORDER BY 1""")


def refresh():
    return rows("SELECT state,checked_at FROM candidate_refresh_state WHERE id=1")


def contracts():
    return rows("""SELECT family,source_class,count(*) AS n,min(utc_clock(observed_at)) AS first_utc,
        max(utc_clock(observed_at)) AS last_utc FROM contract_evidence_v2_current GROUP BY 1,2 ORDER BY 1,2""")


def changes():
    reviewed = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='contract_evidence_v2_reviews'").fetchone()
    flag = "r.change_id IS NOT NULL" if reviewed else "NULL"
    join = "LEFT JOIN contract_evidence_v2_reviews r USING(change_id)" if reviewed else ""
    return rows(f"""SELECT family,source_class,status,{flag} AS has_review,count(*) AS n,
        min(utc_clock(detected_at)) AS first_utc,max(utc_clock(detected_at)) AS last_utc
        FROM contract_evidence_v2_changes {join} GROUP BY 1,2,3,4 ORDER BY 1,2,3,4""")


def native():
    groups = Counter()
    items = []
    for r in db.execute("SELECT * FROM iol_catalog_receipts ORDER BY instrument_type,ticker,market,currency,settlement"):
        r = dict(r)
        key = [r[k] for k in CATALOG_KEY]
        times = clocks(r, now)
        rejected = r.get("rejected_at")
        state = "NO_VERIFICADO" if not times else freshness(r["asset_received_at"], now, ttl)
        if rejected and (not utc_clock(rejected) or utc_clock(rejected) > now.isoformat(timespec="microseconds")):
            state = "NO_VERIFICADO"
        elif rejected and (not times or utc_clock(rejected) >= utc_clock(r["asset_received_at"])):
            state = "BLOCKED"
        groups[key[1],state] += 1
        items.append(key+[r["asset_received_at"],r["settlement_received_at"],rejected,state])
    return {"scope":"NATIVE_CLOCKS_BEFORE_CATALOG_AMBIGUITY_AND_FALLBACK",
            "columns":[*CATALOG_KEY,"asset_received_at","settlement_received_at","rejected_at","clock_state"],
            "counts":[[*k,n] for k,n in groups.items()],"rows":items}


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


def installed_readings():
    from rc6_iol_reference_inventory import family_catalog_assessments
    return family_catalog_assessments(store.path,now)


def trading_readings():
    from rc6_portfolio import attribution
    from rc6_portfolio_sessions import session_diagnostics
    values = {"attribution":attribution(store), "by_session":session_diagnostics(store)}
    return json.loads(json.dumps(values,allow_nan=False,default=str))


def observed_debt_terms():
    from rc6_shadow_runtime import debt_execution as debt
    scope = debt._coverage(debt.SUPPLEMENT_FILE,debt.SUPPLEMENT_SHA256)
    result=[]
    for case in debt.evaluate({}, now):
        data=case.get("detail",{})
        key=tuple(data.get("identity") or ())
        if key not in scope or case["basis"]!=debt.OBSERVED:
            continue
        review=data["investment_review"]
        result.append([*key,case["state"],case["reason"],review["status"],review.get("comparison"),
                       review.get("next_payment_per_vn"),bool(case["events"]),
                       review["entry_authority"],review["coupon_cash_booked"]])
    return {"offline_review":True,"n":len(scope),"rows":result}


def usd_rules():
    from rc6_iol_catalog_review import _excluded,reviewed_candidates
    excluded = _excluded(db)
    passed = reviewed_candidates(db,store,now,None)
    return {"excluded_pool":excluded, "received":list(passed)}


def spot_rules():
    return {"hold_policy":os.getenv("PAPER_SPOT_CARRY_POLICY"),
            "carry":rows("SELECT decision,count(*) n FROM paper_spot_carry GROUP BY decision"),
            "open":rows("SELECT asset_class,currency,count(*) n FROM paper_positions WHERE status='OPEN' GROUP BY 1,2"),
            "closures":rows("""SELECT asset_class,currency,close_reason,count(*) n
                               FROM paper_positions WHERE status='CLOSED' GROUP BY 1,2,3""")}



def family_panel():
    page = family_summary(Projection(store))
    if page.reason or page.total != len(page.rows):
        raise ValueError("PANEL_INCOMPLETE")
    return [{k:r.get(k) for k in ("family","catalog_variants","ready","ledger_rows","paused","catalog_as_of",
                                 "readiness_as_of","catalog_check","identity_controls","inventory_labels")} for r in page.rows]


def catalog():
    # Apply the installed dashboard's actual joins, witness checks and labels.
    # No receipt substitution and no simulated new provider calls.
    total = db.execute("SELECT count(*) FROM financial_instrument_catalog").fetchone()[0]
    points, groups, seen = [], Counter(), set()
    fields = ("identity_source","settlement_source","status","capability","last_seen_at","freshness",
              "readiness","readiness_as_of","iol_catalog_freshness","iol_asset_received_at",
              "iol_settlement_received_at","iol_catalog_rejected_at","identity_check","reviewed_at","review_reason")
    errors = len(store.errors)
    reason = ""
    for offset in range(0,total,10):
        if time.monotonic() > finish - 2 or offset > 100000:
            reason = "READ_BUDGET"
            break
        page = Projection(store, {"offset":offset}).catalog()
        if (len(store.errors) != errors or page.total != total or len(page.rows) != min(10,total-offset)):
            reason = "PROJECTION_UNVERIFIED"
            break
        for row in page.rows:
            key = tuple(row[k] for k in CATALOG_KEY)
            if key in seen:
                raise ValueError("DUPLICATE_CATALOG_KEY")
            seen.add(key)
            label = contract_readiness(row)
            source = tag(row.get("identity_source"))
            points.append([*key,source,*[row.get(k) for k in fields[1:]],label])
            groups[key[1],source,row.get("status"),row.get("freshness"),row.get("readiness"),
                   row.get("iol_catalog_freshness"),label] += 1
    return {"coverage":"PARTIAL" if reason else "COMPLETE","reason":reason,"total":total,"read":len(points),
            "columns":[*CATALOG_KEY,*fields,"rendered_label"],"rows":points,
            "group_columns":["family","source","status","freshness","candidate","iol","rendered_label","n"],
            "groups":[[*k,n] for k,n in groups.items()]}



def inspect_legacy():
    from rc6_iol_reference_inventory import _prior_debt_witness
    from bu_instrument_catalog import iol_spot_catalog, quote_terms
    from rc6_fixed_income_iol_evidence import iol_book_contract_units
    from types import SimpleNamespace
    def readonly():
        c=sqlite3.connect(store.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.2)
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        return c
    pool=iol_spot_catalog(SimpleNamespace(path=store.path,connect=readonly),now=now,include_contracts=True)
    result=[]
    for key,record in pool.items():
        if key[1] not in ("BONOS","LETRAS","OBLIGACIONES"):
            continue
        witness=_prior_debt_witness(db,key,now)
        if not witness: continue
        spec=quote_terms(record,now=now,iol_live_settlement=True).get("contract")
        lot=witness["asset"].get("units_per_lot")
        status="UNRECORDED" if lot is None else "MATCH"
        if lot is not None:
            try: iol_book_contract_units(witness,spec)
            except ValueError:status="MISMATCH"
        result.append([*key,witness["asset_received_at_utc"],str(lot),str(spec.cash_multiplier) if spec else None,status])
    return result

def inspect_admission():
    from rc6_iol_catalog_review import _excluded, _primary, _verify_ledger, _verify_transition, _basis, DEBT, Hold, CHANGED
    result=[]
    for name,flags in _excluded(db).items():
        key=tuple(name.split("|"))
        stage="PROVENANCE"
        basis=None
        try:
            actual,alias=_primary(db,key)
            if key[1] not in DEBT: raise Hold("IOL_NON_DEBT_MANUAL_REVIEW")
            stage="LEDGER"
            _verify_ledger(db,key,actual,alias)
            stage="BASIS"
            basis=_basis(actual["raw"].get("nominalInPrice"))
            stage="TRANSITION"
            _verify_transition(db,key,basis,actual["capability"]==CHANGED,now)
            stage="SOURCE"
            status="LOCAL_CHECKS_ONLY_REQUIRES_NATIVE_T1"
        except Hold as e:status=tag(str(e)) or "LOCAL_HOLD"
        except (ValueError,KeyError,ArithmeticError,TypeError,sqlite3.Error) as e:status=type(e).__name__
        result.append([*key,*flags,stage,status,str(basis)])
    return result

def checks():
    from pathlib import Path
    src=Path("/app/data/validation/candle_inmarket_latest.json")
    if src.is_symlink() or not src.is_file() or src.stat().st_size>65536:
        return {"state":"NO_SAVED_SUMMARY"}
    doc=json.loads(src.read_bytes())
    fields=("schema_version","status","source","observed_at","checks","sample_source","worker_state",
            "heartbeat_at","dirty_due_bars","dirty_open_bars","invalid_dirty_timestamp_count","table_quick_checks",
            "iol_sampled_progress","expires_at","current_cursor")
    return {**{k:doc.get(k) for k in fields},"collection_error":bool(doc.get("collection_error"))}

def bars():
    from scripts.rc6_candle_inmarket_evidence import IOL_SAMPLE_SOURCE, _iol_samples_match_receipts
    from hashlib import sha256
    data=checks()
    stamp=data.get("observed_at")
    if not stamp:
        return {"state":"NO_STAMP"}
    observed=datetime.fromisoformat(stamp)
    counts=Counter()
    bases={}
    first={}
    for ix,row in enumerate(db.execute("""SELECT v.id,v.series_id,v.bar_start,v.known_at,v.bar_end,v.body_json,
       v.body_hash,s.identity_json FROM (SELECT * FROM candle_versions ORDER BY id DESC LIMIT 4096) v
       JOIN candle_series s USING(series_id) ORDER BY v.id DESC"""),1):
        i,series,begin,known,end,body,digest,identity=row
        if datetime.fromisoformat(known)>observed:
            counts["later"]+=1
            continue
        idx=ix-counts["later"]
        tier="prefix" if idx<=256 else "extra"
        meta=json.loads(identity)
        res=meta["resolution"]
        counts[tier+" "+str(meta.get("source"))+" "+res]+=1
        if not 0<=(observed-datetime.fromisoformat(end)).total_seconds()<=900:
            counts[tier+"_old"]+=1
            continue
        if datetime.fromisoformat(known)<datetime.fromisoformat(end) or meta["source"]!=IOL_SAMPLE_SOURCE or res not in ("1m","5m"):
            continue
        candle=json.loads(body)
        if (sha256(body.encode()).hexdigest()!=digest or candle.get("synthetic") is not False or
            candle.get("volume") is not None or candle.get("quality")!="SAMPLED" or candle.get("samples",0)<1
            or candle.get("start")!=begin or candle.get("end")!=end or meta.get("price_kind")!="TRADE_SAMPLES"):
            counts[tier+"_ineligible"]+=1
            continue
        key=tuple(meta[name] for name in ("symbol","asset_class","market","currency","settlement"))
        basis=tuple(meta[name] for name in ("adjustment","adjustment_basis","cash_multiplier"))
        slot=bases.setdefault((key,basis),{})
        if res in slot or counts["tested"]>=384:continue
        counts["tested"]+=1
        if not _iol_samples_match_receipts(db,series,key,candle,known):
            counts[tier+"_unmatched"]+=1
            continue
        slot[res]=[idx,i,begin,known]
        if len(slot)==2 and not first:
            first={"key":key,"res":slot}
    return {"counts":dict(counts),"first":first,"paired":sum(len(v)==2 for v in bases.values())}

def account():
    projection=Projection(store)
    return dict(balances=projection.balances().rows,
      workers=[{k:r.get(k) for k in ("worker","source","as_of","state","freshness","heartbeat_budget_seconds","observed_state")} for r in projection.workers(False).rows],
      mode={k:runtime.get(k) for k in ("mode","process_state","session_state","heartbeat_at","real_orders_sent","heartbeat_freshness","last_market_data_at")},
      window=rows("SELECT cursor,heartbeat_at,state FROM candle_worker_state WHERE id=1"),
      events=rows("SELECT event_type,count(*) n,min(event_at) first_at,max(event_at) last_at FROM paper_events WHERE event_at>=? GROUP BY event_type LIMIT 120",("2026-12-12T18:37:34.400229+00:00",)))

def ledgers():
    return dict(positions=rows("""SELECT p.paper_id,p.strategy_version,p.symbol,p.asset_class,p.currency,p.settlement,
          p.status,p.quantity,p.opened_at,p.closed_at,p.entry_price,p.entry_cost,p.exit_price,p.exit_cost,p.stop_price,
          p.target_price,p.close_reason,p.net_pnl,p.gross_pnl,p.max_favorable,p.max_adverse,
          e.cause,e.state,e.due_at,e.supervised_at,e.attempts,e.blocked_reason
          FROM paper_positions p LEFT JOIN paper_exit_intents e USING(paper_id)
          WHERE p.source='PRODUCTION_PAPER' AND (p.status='OPEN' OR p.closed_at>='2026-12-11T03:00:00') LIMIT 60"""),
       sales=rows("""SELECT f.id,f.paper_id,f.side,f.quantity,f.price,f.costs,f.slippage,f.filled_at,
           s.gross_pnl,s.entry_cost,s.net_pnl,s.net_proceeds,s.available_at,s.reason FROM paper_fills f
           LEFT JOIN paper_spot_sales s ON s.fill_id=f.id WHERE f.source='PRODUCTION_PAPER'
           AND f.filled_at>='2026-12-11T03:00:00' ORDER BY f.id LIMIT 240"""),
       carry=rows("SELECT evaluated_at,decision,resume_at,deadline_at FROM paper_spot_carry ORDER BY evaluated_at DESC LIMIT 60"),
       funds=rows("""SELECT f.family,f.instrument,f.currency,f.state,f.ledger_total,f.updated_at,
         e.occurred_at,e.amount,e.to_state,e.from_state FROM paper_family_lifecycle f
         JOIN paper_family_lifecycle_events e USING(lifecycle_id)
         WHERE f.family='FCI' ORDER BY e.occurred_at DESC LIMIT 100"""))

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

def series():
    from rc6_investment_series import investment_page
    from rc6_portfolio import review_horizon
    out=[]
    for family,symbol,m in (("FCI","",1),("ACCIONES","BBAR",3),("CEDEARS","AAPL",12)):
        try:
            records,_,_=investment_page(Projection(store,{"family":family,"q":symbol,"horizonte":str(m)}))
            out.append([family,m,[[{k:v for k,v in rec.items() if k in ("symbol","ticker","currency","market","settlement","state","instrument_type","price_basis","as_of","last_session") or k.endswith("m_pct")},review_horizon(rec,m)] for rec in records]])
        except Exception as err:out.append([family,m,type(err).__name__])
    return json.loads(json.dumps(out,default=str))

def activity():
    return dict(cycles=rows("""SELECT id,started_at,finished_at,eligible_total,selected_count,successful_count,failed_count,
             duration_seconds,recommended_limit FROM universe_cycle_metrics ORDER BY id DESC LIMIT 6"""),
      scalping=rows("""SELECT attempted_at,completed_at,evaluated_count FROM intraday_scalping_iol_cycles ORDER BY rowid DESC LIMIT 6"""),
      latest=rows("SELECT captured_at FROM decision_evidence_snapshots ORDER BY captured_at DESC LIMIT 1"),
      by_day=rows("""SELECT CASE WHEN captured_at<'2026-12-12T18:37:34.400229+00:00' THEN 'BEFORE' ELSE 'AFTER' END period,
               count(*) n FROM decision_evidence_snapshots WHERE captured_at>='2026-12-12T03:00:00' GROUP BY period"""))


with Store(database_path(),now=now) as store:
    db = store.connection
    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction
    runtime = Projection(store).runtime
    assert now.date().isoformat()=="2026-12-12"
    assert runtime["mode"] == "PRODUCTION_PAPER" and runtime["real_orders_sent"] == 0
    records = {fn.__name__: section(fn,4) for fn in (checks, account, ledgers, activity,
        installed_readings, family_panel, native, changes, inventory, learning, bars, series)}
    for fn in (profile_results, trading_readings, spot_rules, observed_debt_terms, usd_rules, inspect_admission, inspect_legacy):
        records[fn.__name__] = section(fn,6) if time.monotonic() < finish else {"state":"NO_VERIFICADO"}
    records["catalog"] = section(catalog,48) if time.monotonic() < finish-2 else {"state":"NO_VERIFICADO"}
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
    assert coordinates["deployment_sha"] == "3fbbf0b2f9db831f33cef9ed69b4711262acfde8" and coordinates["source_tree"] == "e601e007fa1c72f161d256005431649e9891b301"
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
