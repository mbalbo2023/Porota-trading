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


def balances():
    page=Projection(store).balances()
    return dict(rows=page.rows,reason=page.reason)

def workers():
    return [{k:r.get(k) for k in ("worker","source","as_of","state","freshness","heartbeat_budget_seconds","observed_state")} for r in Projection(store).workers(False).rows]

def current():
    return {k:runtime.get(k) for k in ("mode","process_state","session_state","heartbeat_at","real_orders_sent","heartbeat_freshness","last_market_data_at")}

def event_plan():
    return rows("EXPLAIN QUERY PLAN SELECT event_type,count(*) n,min(event_at) first_at,max(event_at) last_at FROM paper_events WHERE event_at>=? GROUP BY event_type LIMIT 120",("2026-12-12T18:37:34.400229+00:00",))

def events():
    return rows("""SELECT event_type,count(*) n,min(event_at) first_at,max(event_at) last_at FROM
        (SELECT event_type,event_at FROM paper_events ORDER BY id DESC LIMIT 2000)
        WHERE event_at>=? GROUP BY event_type LIMIT 120""",("2026-12-12T18:37:34.400229+00:00",))

def candles():
    return dict(worker=rows("SELECT cursor,heartbeat_at,state FROM candle_worker_state WHERE id=1"),
        backlog=rows("SELECT count(*) n,min(bar_end) oldest,max(bar_end) latest FROM candle_dirty"),
        bars=rows("""WITH newer AS MATERIALIZED (SELECT series_id,bar_end,known_at,id FROM candle_versions ORDER BY id DESC LIMIT 6000),
           firsts AS (SELECT series_id,bar_end,min(known_at) written,count(*) n,min(id) id FROM newer
           WHERE substr(bar_end,1,19) BETWEEN '2026-12-11T19:49:00' AND '2026-12-11T19:51:00' GROUP BY 1,2)
           SELECT bar_end,written,json_extract(s.identity_json,'$.resolution') resolution,count(*) num,sum(n) versions,min(id) lo,max(id) hi
           FROM firsts JOIN candle_series s USING(series_id) GROUP BY 1,2,3 ORDER BY 1,2,3 LIMIT 200"""))

def units():
    keys=("nav_effective_at","nav_per_unit","units","cash_amount","explicit_fee","recorded_at","source_at","source_kind","class_key","currency")
    result=[]
    for row in rows("""SELECT f.instrument, f.state, e.occurred_at,e.to_state,
        CASE WHEN length(e.detail_json)<=262144 THEN e.detail_json END body FROM paper_family_lifecycle f
        JOIN paper_family_lifecycle_events e USING(lifecycle_id)
        WHERE f.family='FCI' ORDER BY e.occurred_at DESC LIMIT 100"""):
        body=json.loads(row.pop("body") or "{}")
        receipt=body.get("fci_receipt_v1") or {}
        row.update({key:receipt.get(key,body.get(key)) for key in keys})
        result.append(row)
    return result

def trades():
    return rows("""SELECT paper_id,symbol,asset_class,market,currency,settlement,opened_at,closed_at,entry_price,
          CASE WHEN length(features_json)<262144 THEN features_json END features FROM paper_positions
          WHERE source='PRODUCTION_PAPER' AND opened_at>='2026-12-11T03:00:00' AND closed_at<'2026-12-12T03:00:00'
          ORDER BY opened_at LIMIT 3""")

def trajectory(row):
    from rc6_trader_dashboard.paper_evidence import book_window,clock
    policy=json.loads(row.get("features") or "{}").get("exit_policy") or {}
    if isinstance(policy,str):
        policy=json.loads(policy)
    age=float(policy.get("book_max_age_seconds",120) or 120)
    started=time.monotonic()
    value=book_window(store,row,"LONG",clock(row["closed_at"]),age,min(started+6,finish))
    return dict(opening=row["opened_at"],symbol=row["symbol"],value=value,seconds=round(time.monotonic()-started,4))

def closures():
    return rows("""SELECT paper_id,symbol,asset_class,currency,settlement,market,status,opened_at,closed_at,quantity,entry_price,
          entry_cost,exit_price,exit_cost,close_reason,gross_pnl,net_pnl FROM paper_positions WHERE source='PRODUCTION_PAPER'
          ORDER BY closed_at DESC LIMIT 200""")

with Store(database_path(),now=now) as store:
    db = store.connection
    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction
    runtime = Projection(store).runtime
    assert now.date().isoformat()=="2026-12-12"
    assert runtime["mode"] == "PRODUCTION_PAPER" and runtime["real_orders_sent"] == 0
    records = {fn.__name__:section(fn,3) for fn in (balances,workers,current,event_plan,events,candles,units,closures)}
    for i,row in enumerate(trades()):
        records["trajectory"+str(i)]=section(lambda:trajectory(row),7) if time.monotonic()<finish-1 else {"state":"NO_VERIFICADO"}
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
