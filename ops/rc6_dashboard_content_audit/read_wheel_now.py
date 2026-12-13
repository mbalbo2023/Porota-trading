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
    inventory={}
    for table in ("financial_instrument_catalog","candidate_identity_v2"):
        if not db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]:
            continue
        items=db.execute("SELECT ticker,instrument_type,market,currency,settlement FROM "+table+"").fetchall()
        identities=iol_gateway_identities(items,daily_reference=True)
        def families(pool):
            return dict(Counter(market+"|"+family for symbol,family,market in set(row[:3] for row in pool)
              if all(type(s)==str and re.fullmatch("[A-Z0-9_]{1,25}",s) for s in (market,family))))
        inventory[table]={"rows":len(items),"distinct":families(items),"gateway":families(identities)}
info = read_receipt(path, now)
raw = _read(receipt_path(path))
assert info["source_sha"] == sys.argv[1] and info["receipt_sha256"] == raw["receipt_sha256"]
assert raw["session"] == "2026-12-11" and not info["paper_entry_authority"]
from contextlib import closing
from collections import defaultdict
from rc6_iol_eod_catalog import _inventory
from rc6_iol_market_data import MARKETS, SPOT
from rc6_multisource_discovery import canonical_family
from bl_candle_engine import SampleMaterializer,init_schema,stamp as clock,_insert_sampled_trade
from ak_byma_calendar import es_dia_habil_operativo
import time
assert not es_dia_habil_operativo(now.date())
routes=Counter()
scan,refs=_inventory(path,now,False,routes)
assert scan<=refs and all(k[1] in SPOT for k in scan)
labels=defaultdict(set)
for sym,fam,mkt,ccy,term in refs:
    labels[(sym,mkt)].add((fam,ccy))
# Reconcile the entire population without joining a symbol to a different
# market, family, currency or term. The report exports counts only.
unproven=Counter()
with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.25)) as r:
    r.execute("PRAGMA query_only=ON")
    assert r.execute("PRAGMA query_only").fetchone()==(1,)
    for sym,fam,mkt,ccy,term,status in r.execute("SELECT ticker,instrument_type,market,currency,settlement,status FROM financial_instrument_catalog"):
        if status not in ("AVAILABLE","STALE","OBSERVED_SHADOW"):continue
        if fam in {"FCI","CAUCIONES"} and mkt=="BYMA":continue
        if fam in {"FUTUROS","OPCIONES"} and mkt in {"A3","ROFEX"}:continue
        if (sym,canonical_family(fam),mkt,ccy,term) in refs:continue
        why=("MARKET_MISSING_OR_UNSUPPORTED" if mkt not in MARKETS else
             "CURRENCY_MISSING_OR_UNSUPPORTED" if ccy not in {"ARS","USD","USD_MEP","USD_CCL"} else
             "OTHER_IDENTITY_FOR_SYMBOL" if (sym,mkt) in labels else "NO_MATCHING_CONTRACT")
        unproven[why]+=1
assert sum(unproven.values())==routes["UNVERIFIED_IDENTITY"]
eligible=sorted(k for k in refs if k[1] in SPOT and len(labels[(k[0],k[2])])==1)
def families(keys):return dict(Counter(k[2]+"|"+k[1] for k in keys))
report=dict(physical_rows=sum(routes.values()),unverified=unproven,scanner_scope=families(scan),
    eligible=families(eligible),eligible_in_scan=families(set(eligible)&scan),daily_scope_only=families(set(eligible)-scan),
    ambiguous_in_scan=families(scan-set(eligible)),unique_labels=len({(k[0],k[2]) for k in eligible}),
    provider_requests=0,used_for_trading=False,simulated_prices=True,simulated_times=True,simulation="MEMORY_ONLY")
# Two ticks with known order in one interval. Keep each database small. No
# writing a sample, binding, receipt or bar into any persistent file.
t0=clock('2026-12-11T13:10:02-03:00')
t1=clock('2026-12-11T13:10:27-03:00')
cut=clock('2026-12-11T13:10:59-03:00')
one=clock('2026-12-11T13:11:00-03:00')
five=clock('2026-12-11T13:15:00-03:00')
later=clock('2026-12-11T13:20:00-03:00')
def run_group(group):
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute('PRAGMA temp_store=MEMORY')
        assert c.execute('PRAGMA database_list').fetchall()==[(0,"main","")]
        c.row_factory=sqlite3.Row
        class Store:
            path=":memory:"
            def connect(self):return c
        init_schema(Store())
        c.execute("CREATE TABLE observer_state(id,mode,real_orders_sent)")
        c.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0)")
        c.execute("CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY)")
        for i,key in enumerate(group):
            for at,px in [(t0,str(101+i)),(t1,str(99+i))]:
                ident=digest(["simulation",i,at])
                assert _insert_sampled_trade(c,key,source="IOL_REST_TRADE_SAMPLE",event=at,received=at,
                    price=px,receipt_id=ident,wire_sha256=ident,cash_multiplier="UNKNOWN")
        c.commit()
        worker=SampleMaterializer(Store())
        for when,count in [(cut,0),(one,len(group)),(five,len(group)),(later,0)]:
            result=worker.tick(when)
            assert (result["versions"],result["rejected"],result["state"])==(count,0,"RUNNING")
        expected={(k,res) for k in group for res in ('1m','5m')}
        for meta,payload,known in c.execute('SELECT identity_json,body_json,known_at FROM candle_series JOIN candle_versions USING(series_id)'):
            identity,row=json.loads(meta),json.loads(payload)
            key=tuple(identity[x] for x in ("symbol","asset_class","market","currency","settlement"))
            res=identity["resolution"]
            expected.remove((key,res))
            assert known==row["end"]==(one if res=="1m" else five)
            assert tuple(Decimal(row[x]) for x in ("open","high","low","close"))==tuple(x+group.index(key) for x in (101,101,99,99))
            assert row["samples"]==2 and row["volume"] is None and row["quality"]=="SAMPLED"
        assert not expected and not c.execute("select count(*) from candle_dirty").fetchone()[0]
# Verify separation when an authorised scanner has an exact contract but the
# daily endpoint cannot disambiguate by ticker and exchange. Simulate only
# in the throw-away candle store. Never bind a daily price to those contracts.
unresolved=sorted(scan-set(eligible))
assert all(len(labels[(k[0],k[2])])>1 for k in unresolved)
for i in range(0,len(unresolved),100):
    run_group(unresolved[i:i+100])
from rc6_iol_eod_catalog import Catalog
daily=Catalog(path,now,{}, {},30000)
assert daily.state=="OBSERVED" and len(daily.series)==len(daily.batch)
included=sum((k[0]+"|"+MARKETS[k[2]]) in daily.batch for k in unresolved)
report.update(separate_contracts=len(unresolved),daily_candidates_from_conflicts=included)
with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.25)) as r:
    r.execute("PRAGMA query_only=ON")
    assert r.execute("PRAGMA query_only").fetchone()==(1,)
    r.execute("PRAGMA temp_store=MEMORY")
    deadline=time.monotonic()+6
    r.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
    r.execute("BEGIN")
    catalog=defaultdict(set)
    for sym,fam,mkt,ccy,term,status,capability,allowed,ledger,origin in r.execute("""
       SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement,f.status,f.capability,
         p.can_simulate,p.status,f.settlement_source FROM financial_instrument_catalog f
       LEFT JOIN candidate_identity_v2 p USING(ticker,instrument_type,market,currency,settlement)"""):
        k=(sym,canonical_family(fam),mkt,ccy,term)
        if k in scan or k not in refs:continue
        # Describe the first observable mismatch. Never reverse-engineer a
        # reason past the available columns or publish an instrument payload.
        if fam!=k[1]:reason="FAMILY_ALIAS"
        elif status=="STALE":reason="STALE"
        elif status=="OBSERVED_SHADOW":reason="OBSERVED_SHADOW"
        elif status!="AVAILABLE":reason="OTHER_CATALOG_STATUS"
        elif fam=="OPCIONES" and (ccy!="ARS" or term!="INMEDIATA"):reason="OPTION_TERMS"
        elif capability!=("READY_PAPER_OPTION_LONG" if fam=="OPCIONES" else "READY_PAPER_SPOT"):reason="CAPABILITY"
        elif ledger is None:reason="NO_LEDGER_KEY"
        elif ledger!="AVAILABLE":reason="LEDGER_NOT_AVAILABLE"
        elif allowed!=1:reason="SIMULATION_NOT_ATTESTED"
        else:reason="NEEDS_CONTRACT_REVIEW"
        catalog[k].add(reason)
    categories=Counter()
    for k in set(eligible)-scan:
        group=catalog.get(k,set())
        why=next(iter(group)) if len(group)==1 else ("MULTIPLE_ROWS" if group else "NO_CATALOG_ROW")
        categories[k[1]+"|"+why]+=1
    report.update(reference_only_observations=categories)
    row=r.execute("""SELECT state,heartbeat_at,(select count(*) from candle_dirty),
                (select count(*) from market_snapshots where id>cursor) FROM candle_worker_state WHERE id=1""").fetchone()
    if row and row[0] in ("RUNNING","BACKLOG","ERROR","STOPPED"):
        report.update(current_worker=dict(state=row[0],heartbeat=datetime.fromisoformat(row[1]).isoformat(),
                      pending_intervals=row[2],pending_snapshots=row[3]))
    actual=defaultdict(set)
    start,end="2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00"
    for ticker,fam,mkt,ccy,term,kind in r.execute("""SELECT DISTINCT symbol,asset_class,market,currency,settlement,last_kind
      FROM market_snapshots WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?)""",(start,end)):
        actual["trades" if kind=="TRADE" else "book"].add((ticker,fam,mkt,ccy,term))
    assert all(k[1] in SPOT and k[2] in MARKETS for rows in actual.values() for k in rows)
    report.update(friday_observed_contracts=families(actual["trades"]|actual["book"]),
          friday_with_trade=families(actual["trades"]),friday_reference_only=families(actual["book"]-actual["trades"]))
assert info["receipt_sha256"]==_read(receipt_path(path))["receipt_sha256"]
print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report,
    receipt_unchanged=True),allow_nan=False))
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
    assert coordinates["deployment_sha"] == "3e094d97a27b1092a307d5c1a5bf3ed7b07f7833" and coordinates["source_tree"] == "49784ed283f44b7d8c327e947c7a5367f18e8249"
    assert coordinates["source_sha"] == "dbd64c84a287107729885eaeb5b907c6ca1d7dcd" and coordinates["real_orders_sent"] == 0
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
