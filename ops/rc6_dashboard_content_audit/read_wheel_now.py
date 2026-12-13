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


def focused_books():
    names=("DLR/DIC26","DLR/ENE27","DLR/FEB27","AD1LD","BDCLD","BUE7D","GP39D","MGCVD","RC8CD","SOC3D","AD1LC","BDCLC","BUE7C","GP39C","MGCVC")
    records=[]
    for name in names:
        for x in rows("""SELECT ticker,instrument_type,market,currency,settlement FROM financial_instrument_catalog WHERE ticker=? LIMIT 50""",(name,)):
            history=rows("""SELECT id,source,book_at,trade_at,metadata_source,bid,bid_size,ask,ask_size,observed_at,opening_block_reason
              FROM market_snapshots INDEXED BY idx_snapshot_identity WHERE (symbol,asset_class,market,currency,settlement)=(?,?,?,?,?)
              ORDER BY id DESC LIMIT 1""",tuple(x[k] for k in CATALOG_KEY))
            records.append(dict(x,last=history[0] if history else None))
    return records

def schema_check():
    keys={r[1] for r in db.execute("PRAGMA table_info(market_snapshots)")}
    return {k:k in keys for k in ("book_at","observed_at","trade_at","received_at","metadata_source","opening_block_reason")}

def transitions():
    # Compact summary per transition state. No free text and no event tail cutoff.
    items=[]
    for r in rows("""SELECT e.paper_id, substr(e.detail,1,instr(e.detail,';')-1) code, count(*) n, min(e.event_at) lo, max(e.event_at) hi
        FROM paper_events e INDEXED BY idx_shadow_event_type_at_jd JOIN paper_positions p ON p.paper_id=e.paper_id
        JOIN paper_exit_intents i ON i.paper_id=e.paper_id
        WHERE e.event_type='PAPER_EXIT_STATE' AND p.source='PRODUCTION_PAPER' AND p.status='CLOSED'
          AND julianday(e.event_at)>=julianday('2026-08-30') AND julianday(e.event_at)<julianday('2026-12-12T12:00:00Z')
          AND julianday(e.event_at)>=julianday(i.due_at) AND julianday(e.event_at)<=julianday(p.closed_at)
        GROUP BY e.paper_id,code ORDER BY e.paper_id,lo LIMIT 2001"""):
        if not re.fullmatch("[A-Z_0-9]{1,80}",r.get("code") or ""):r["code"]="UNRECOGNIZED"
        items.append(r)
    return dict(rows=items[:2000],clipped=len(items)>2000)

with Store(database_path(),now=now) as store:
    db = store.connection
    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction
    runtime = Projection(store).runtime
    assert now.date().isoformat()=="2026-12-13"
    assert runtime["mode"] == "PRODUCTION_PAPER" and runtime["real_orders_sent"] == 0
    records = dict(focused_books=section(focused_books,6),transitions=section(transitions,8),schema_check=section(schema_check))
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
    assert coordinates["deployment_sha"] == "4b83119bd14aa0a279a39cfa0ffba89e7b7eb7ca" and coordinates["source_tree"] == "64dbffd0ed339a240133bd07cae091640ba2848a"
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
