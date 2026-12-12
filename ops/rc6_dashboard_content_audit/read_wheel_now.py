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
    return rows("""SELECT instrument_id,currency,status,opened_at,settled_at,maturity_at,principal,
        annual_rate_fraction,interest_days,day_count_basis,total_fees,gross_interest,fee_payment FROM paper_cauciones
        ORDER BY opened_at DESC LIMIT 20""")

def visible():
    from rc6_shadow_runtime.family_execution import read_cut
    receipt=read_cut(Projection(store).shadow_root,as_of=now)
    if receipt["state"]!="FAMILY_MODEL_CUT":
        return {"state":receipt["state"]}
    data=receipt["report"]["family_execution"]
    fields=("reference","family","instrument","currency","reason","state","basis","entry_cash","exit_cash","net_pnl","entry_at","exit_at","source_at")
    return dict(as_of=data["as_of"],counts=data["counts"],total=data["rows_total"],rows=[{k:r.get(k) for k in fields} for r in data["rows"]])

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

with Store(database_path(),now=now) as store:
    db = store.connection
    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction
    runtime = Projection(store).runtime
    assert now.date().isoformat()=="2026-12-12"
    assert runtime["mode"] == "PRODUCTION_PAPER" and runtime["real_orders_sent"] == 0
    records = {fn.__name__:section(fn,5) for fn in (settlements,tick,placements,visible,family_cases,signal_tail)}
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
