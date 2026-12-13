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
assert now.date().isoformat()=="2026-12-13"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    from collections import Counter
    from rc6_iol_market_gateway import iol_gateway_identities
    from collections import defaultdict
    from rc6_iol_market_data import MARKETS, TERMS, SPOT
    from rc6_iol_eod_catalog import _inventory, Catalog
    from rc6_multisource_discovery import canonical_family
    from rc6_iol_daily_eod import MAX_STEPS
    from iol_rest_readonly_rc6 import SYMBOL, CURRENCIES
    from ak_byma_calendar import es_dia_habil_operativo
    from co_market_sessions_hf6 import byma_eod_publication_floor
    import time
    deadline=time.monotonic()+20
    db.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
    db.execute("PRAGMA temp_store=MEMORY")
    raw=_read(receipt_path(path))
    info=read_receipt(path,now)
    assert info["receipt_sha256"]==raw["receipt_sha256"] and info["source_sha"]==sys.argv[1]
    assert raw["session"]=="2026-12-11" and not raw["paper_entry_authority"]
    routes=Counter()
    scan,refs=_inventory(path,now,False,routes)
    assert scan<=refs
    def code(x):
        if not x:return "NONE"
        return x if isinstance(x,str) and re.fullmatch("[A-Z][A-Z0-9_]{0,89}",x) else "UNCLASSIFIED"
    groups=defaultdict(set)
    for k in refs:groups[k[0],k[2]].add((k[1],k[3]))
    conflicts={label:keys for label,keys in groups.items() if len(keys)>1}
    unique={k for k in refs if (k[0],k[2]) not in conflicts}
    def families(keys):return Counter(code(k[1]) for k in keys)
    def conflict(keys):
        cross=len({k[0] for k in keys})>1
        money=len({k[1] for k in keys})>1
        return ("FAMILY_CURRENCY" if money else "FAMILY") if cross else "CURRENCY"
    collision=Counter(conflict(g)+"|"+"+".join(sorted({code(k[0]) for k in g})) for g in conflicts.values())
    catalog=defaultdict(set)
    physical=defaultdict(Counter)
    unknown_sources=Counter()
    unknown_overlaps=Counter()
    reference_reason=Counter()
    records=db.execute("""SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement,f.status,
           f.capability,p.can_simulate,p.status,f.settlement_source,f.last_seen_at
           FROM financial_instrument_catalog f LEFT JOIN candidate_identity_v2 p
           USING(ticker,instrument_type,market,currency,settlement)""").fetchall()
    unverified=Counter()
    for sym,fam,mkt,ccy,term,status,capability,allowed,ledger,source,seen in records:
        k=(sym,canonical_family(fam),mkt,ccy,term)
        f=code(k[1])
        category="EXCLUDED"
        if status not in ("AVAILABLE","STALE","OBSERVED_SHADOW"):category="STATUS"
        elif fam in {"FCI","CAUCIONES"} and mkt=="BYMA":category="NAV" if fam=="FCI" else "RATE"
        elif fam in {"FUTUROS","OPCIONES"} and mkt in {"A3","ROFEX"}:category="A3"
        elif k in refs:
            category="AMBIGUOUS" if k not in unique else ("IN_SCAN" if k in scan else "DAILY_ONLY")
            if k in unique and k not in scan:
                if fam!=k[1]:why="ALIAS"
                elif status!="AVAILABLE":why=code(status)
                elif fam=="OPCIONES" and (ccy!="ARS" or term!="INMEDIATA"):why="OPTION_TERMS"
                elif capability!=("READY_PAPER_OPTION_LONG" if fam=="OPCIONES" else "READY_PAPER_SPOT"):why="CAPABILITY"
                elif ledger is None:why="NO_LEDGER"
                elif ledger!="AVAILABLE":why="LEDGER_NOT_AVAILABLE"
                elif allowed!=1:why="SIMULATION_NOT_ATTESTED"
                else:why="OTHER"
                catalog[k].add(why)
        else:
            related=groups.get((sym,mkt),set())
            if mkt not in MARKETS:category="UNKNOWN_MARKET"
            elif ccy not in CURRENCIES:category="UNKNOWN_CURRENCY"
            elif not SYMBOL.fullmatch(sym):category="SYMBOL_FORMAT"
            elif term not in TERMS:category="SETTLEMENT"
            elif related:
                if (k[1],ccy) in related:category="OTHER_TERM"
                elif any(x[0]==k[1] for x in related):
                    category="GENERIC_USD_ALIAS" if ccy=="USD" and any(x[0]==k[1] and x[1] in {"USD_MEP","USD_CCL"} for x in related) else "CURRENCY_COLLISION"
                else:category="FAMILY_COLLISION"
            else:category="NO_ELIGIBLE_KEY"
            unverified[category]+=1
            unknown_sources[category+"|"+code(source)+"|"+code(status)]+=1
            unknown_overlaps[category+"|"+("BOTH" if mkt not in MARKETS and ccy not in CURRENCIES else "SINGLE_OR_OTHER")]+=1
        physical[f][category]+=1
    assert len(records)==sum(routes.values()) and sum(unverified.values())==routes["UNVERIFIED_IDENTITY"]
    for k in unique-scan:
        v=catalog.get(k,set())
        reference_reason[code(k[1])+"|"+(next(iter(v)) if len(v)==1 else ("MULTIPLE_ROWS" if v else "NO_ROW"))]+=1
    # Recalculate the next batch without making a request or updating the cursor.

    from rc6_iol_daily_eod import _cohort
    _,base,_,_= _cohort(path,raw["session"])
    upcoming=Catalog(path,now,base,raw,MAX_STEPS)
    assert upcoming.state=="OBSERVED" and len(upcoming.series)+len(base)==len(groups)-len(conflicts)
    queue=Counter()
    for label,target in raw["targets"].items():
        e=raw["entries"].get(label,{})
        bucket="REQUIRED" if target["required"] else ("FIXED" if label in base else "ROTATING")
        queue[bucket+"|"+code(e.get("state","NOT_QUERIED"))+"|"+code(e.get("reason"))]+=1
    upcoming_status=Counter(code(raw['entries'].get(label,{}).get("state","UNSEEN")) for label in upcoming.batch)
    receipt=dict(session=raw["session"],known=raw["known_at"],digest=raw["receipt_sha256"],
        periodic_archive=raw["periodic_archive"],market_day=es_dia_habil_operativo(now.date()),
        publication_floor=byma_eod_publication_floor(now).isoformat(),max_steps=MAX_STEPS,
        attempted=raw["attempted_this_run"],queue=queue,extension=raw["catalog_extension"],
        next_batch_if_due=upcoming_status,simulated_only=True,authority=raw["paper_entry_authority"])
    report=dict(physical=physical,unverified=unverified,unknown_sources=unknown_sources,overlap=unknown_overlaps,
        routes=routes,unambiguous_series=len(groups)-len(conflicts),ambiguous_series=collision,
        ambiguous_scan=families(scan-unique),ambiguous_rows=families(refs-unique),scan=families(scan),
        daily_contracts=families(unique),daily_only=families(unique-scan),reference_reason=reference_reason,
        ledger={code(s)+"|"+str(int(v)):n for s,v,n in db.execute(
            "SELECT status,can_simulate,count(*) FROM candidate_identity_v2 GROUP BY 1,2")},receipt=receipt)
    start,end="2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00"
    def date_window(c):return "julianday("+c+")>=julianday(?) AND julianday("+c+")<julianday(?)"
    totals,breakdown,underlying,outcome,gate=Counter(),Counter(),Counter(),Counter(),Counter()
    decided,hold,buy,other,scalp=set(),set(),set(),set(),set()
    missing=0
    snapshot={tuple(r) for r in db.execute("""SELECT DISTINCT symbol,asset_class,market,currency,settlement
                FROM market_snapshots WHERE last_kind='TRADE' AND """+date_window("observed_at"),(start,end))}
    for symbol,key,action,reason,detail,result,veto in db.execute("""
        SELECT d.symbol,d.decision_key,d.action,d.reason,
        CASE WHEN d.reason='IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY' THEN d.features_json END,
        g.final_result,g.reason FROM paper_decisions d
        LEFT JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key
        WHERE d.source='PRODUCTION_PAPER' AND """+date_window("d.decided_at"),(start,end)):
        parts=key.split(":")
        if len(parts)<7 or parts[1]!=symbol or parts[2] not in SPOT:
            missing+=1
            continue
        k=(parts[1],parts[2],parts[5],parts[4],parts[3])
        f=code(k[1])
        decided.add(k)
        if action=="HOLD":hold.add(k)
        elif action=="BUY":buy.add(k)
        else:other.add(k)
        totals[code(action)]+=1
        breakdown[f+"|"+code(action)+"|"+code(reason)]+=1
        if result:gate[f+"|"+code(action)+"|"+code(result)+"|"+code(veto)]+=1
        if detail:
            d=json.loads(detail)
            obs=d.get("observed_signal") or {}
            underlying[f+"|"+code(d.get("scanner_opening_block_reason"))]+=1
            outcome[code(obs.get("action"))+"|"+code(obs.get("reason"))]+=1
    scalping=Counter()
    for sym,f,m,c,t,action,reason in db.execute("""SELECT symbol,asset_class,market,currency,settlement,
        action,reason FROM scalping_candidates WHERE """+date_window("evaluated_at"),(start,end)):
        scalp.add((sym,f,m,c,t))
        scalping[code(f)+"|"+code(action)+"|"+code(reason)]+=1
    report["friday"]=dict(actions=totals,by_family=breakdown,trigger=underlying,
        embedded_signal=outcome,gates=gate,unparsed=missing,unique_decided=families(decided),
        keys_with_hold=families(hold),only_hold=families(hold-buy-other),keys_with_buy=families(buy),
        keys_hold_and_buy=families(hold&buy),observed_trades=families(snapshot),
        decisions_without_trade=families(decided-snapshot),trades_without_decision=families(snapshot-decided),
        friday_keys_outside_sunday_scan=families(decided-scan),scalping=scalping,
        scalping_distinct=families(scalp),scalping_without_spot=families(scalp-decided))
    report["health"]={code(comp):[code(state),datetime.fromisoformat(ts).isoformat()] for comp,state,ts in
        db.execute("SELECT component,state,checked_at FROM api_health WHERE component IN ('IOL_REST_AUTH','IOL_REST_MARKETDATA')")}
    report["candle"]=db.execute("""SELECT state,(select count(*) from candle_dirty),
        (select count(*) from market_snapshots where id>cursor) FROM candle_worker_state WHERE id=1""").fetchone()
    assert report["candle"][0] in ("RUNNING","ERROR","STOPPED","BACKLOG")
    assert raw["receipt_sha256"]==_read(receipt_path(path))["receipt_sha256"]
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,
         report=report,receipt_unchanged=True),allow_nan=False))
'''
def on_host(check_continuity):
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
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=50)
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
    assert coordinates["deployment_sha"] == "95230b70b63d4f92db8fe1f7d0d774d3258e8de8" and coordinates["source_tree"] == "5ee8bcba83fa273cbc801419cb6a9aa9b016e8df"
    assert coordinates["source_sha"] == "89306ba68824cfecc6245797adc19f02efff6ba7" and coordinates["real_orders_sent"] == 0
    source += "\ntry:\n print(json.dumps(on_host(" + repr(check_continuity) + "), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>65536:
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
