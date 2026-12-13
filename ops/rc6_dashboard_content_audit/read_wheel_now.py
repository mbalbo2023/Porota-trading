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


def native_eod():
    from rc6_iol_daily_eod import receipt_path, _read, digest, read_receipt
    from rc6_iol_daily_bar import valid_normalization_diagnostic
    path=receipt_path(store.path)
    verified=read_receipt(store.path,now)
    raw=_read(path)
    assert digest({k:v for k,v in raw.items() if k!="receipt_sha256"})==raw["receipt_sha256"]==verified["receipt_sha256"]
    assert raw["source_sha"]==sys.argv[1] and raw["session"]=="2026-12-11"
    assert raw["density_authority"] is False and raw["paper_entry_authority"] is False
    info=[]
    for key,target in raw["targets"].items():
        assert len(info)<12
        value=raw["entries"].get(key,{})
        data=value.get("normalization_diagnostic") or {}
        detail={k:value.get(k) for k in ("state","reason","normalization_policy","last_query_at","first_known_at","capture_sha256")}
        if valid_normalization_diagnostic(data):
            detail["diagnostic"]={k:data.get(k) for k in ("specific_validation_reason","hash_scope","response_sha256","row_count","declared_row_count","root_field_types","first_bar_field_types","clock_flags","bar_layout")}
        capture=value.get("capture") or {}
        detail.update(symbol=tag(target["symbol"]),required=target["required"],market=tag(target["market"]),session=capture.get("session"),settlement=capture.get("settlement"),source_at=capture.get("source_at"))
        info.append(detail)
    return dict(when=raw["known_at"],digest=raw["receipt_sha256"],expected="b86de0b4d8ff426b6b9b91741344f36ffc509b3bbcba150096a2f5eeb7251a19",items=info)

def eod_sale_evidence():
    # A temporal cause can persist across partial fills. Tie each sale to the original intent and settlement.
    return rows("""SELECT f.id,f.paper_id,f.filled_at,f.price,f.quantity,f.costs,f.slippage,
        p.symbol,p.currency,p.closed_at,p.close_reason,i.cause,i.due_at,i.attempts,
        s.entry_cost,s.gross_pnl,s.net_pnl,s.net_proceeds,s.available_at,s.basis,s.reason,
        c.decision,c.evaluated_at,c.resume_at,c.deadline_at
        FROM paper_fills f JOIN paper_positions p ON f.paper_id=p.paper_id
        LEFT JOIN paper_spot_sales s ON s.fill_id=f.id AND p.paper_id=s.paper_id
        LEFT JOIN paper_exit_intents i ON i.paper_id=f.paper_id
        LEFT JOIN paper_spot_carry c ON c.paper_id=f.paper_id
        WHERE f.side='SELL_SIMULATED' AND p.status='CLOSED' AND p.source='PRODUCTION_PAPER'
          AND f.source='PRODUCTION_PAPER' AND p.close_reason IN ('EOD_PAPER','MAX_HOLD_PAPER','SCALPING_MAX_HOLD_PAPER')
        ORDER BY f.id LIMIT 901""")

with Store(database_path(),now=now) as store:
    db = store.connection
    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction
    runtime = Projection(store).runtime
    assert now.date().isoformat()=="2026-12-13"
    assert runtime["mode"] == "PRODUCTION_PAPER" and runtime["real_orders_sent"] == 0
    records = dict(native_eod=section(native_eod,8),eod_sale_evidence=section(eod_sale_evidence,4))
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
