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

from rc6_iol_daily_eod import _valid_capture, latest_complete_session, EOD_QUERY_POLICY
from rc6_iol_eod_catalog import Catalog
from rc6_iol_market_gateway import IOLGatewayReferenceClient
from ak_byma_calendar import es_dia_habil_operativo
from iol_rest_readonly_rc6 import IOLRestError
import time
assert not es_dia_habil_operativo(now.date())
# Installed reader only. Keep the normal, single gateway owner, identity window
# and request budget. Do not invoke the collector that persists captures.
catalog=Catalog(path,now,{}, {},30000)
assert catalog.state=="OBSERVED"
reader=IOLGatewayReferenceClient(path,consumer="collector",allow_renew=True)
samples=[("AAPL","BCBA","CEDEARS"),("S29E7","BCBA","LETRAS"),("YMCJO","BCBA","OBLIGACIONES"),
  ("GFGC5000DI","BCBA","OPCIONES"),("MERV","BCBA","ETFS"),("BMA","BCBA","ACCIONES"),
  ("AAPL","NASDAQ","ACCIONES"),("SPY","NYSE","ETFS")]
results={}
began=time.monotonic()
attempts=0
for sym,venue,family in samples:
    if time.monotonic()-began>32:break
    key=sym+"|"+venue
    target=catalog.batch.get(key)
    if not target or {k[1] for k in target["keys"]}!={family}:
        results[key]=dict(state="NO_UNIQUE_CATALOG_KEY")
        continue
    day=latest_complete_session(now,venue).isoformat()
    assert day==raw["session"]
    if attempts:time.sleep(1.2)
    attempts+=1
    try:
        cap=reader.call("get_daily_eod_reference",dict(symbol=sym,market=venue,session=day))
        assert _valid_capture(cap,target,day,datetime.now(timezone.utc))
        if not cap.get("bar"):
            results[key]=dict(state="NO_BAR")
            continue
        row=cap["bar"]
        values=[sym,venue,day,int(datetime.fromisoformat(row["provider_bar_at"]).timestamp())]
        values.extend(format(Decimal(str(row[k])).normalize(),"f") for k in ("open","high","low","close","volume"))
        results[key]=dict(state="VALIDATED_CAPTURE",family=family,comparison=digest(values),
            method=cap["session_selection"]["method"],response_digest=cap["response_sha256"],
            used_for_trading=False)
    except IOLRestError as exc:
        code=getattr(exc,"status_code",None)
        detail=getattr(exc,"normalization_diagnostic",None)
        why=str(exc) if re.fullmatch("IOL_[A-Z0-9_]{1,80}",str(exc)) else type(exc).__name__
        results[key]=dict(state=why,status=code if type(code)==int else None)
        if valid_normalization_diagnostic(detail):
            results[key]["normalization"]=detail["specific_validation_reason"]
        if code in (401,403,429) or (type(code)==int and code>=500) or any(part in why for part in ("AUTH","RATE","CAPACITY","RETRY","BUDGET","IPC","CIRCUIT","SESSION_UNAVAILABLE")):break
    except Exception as exc:
        results[key]=dict(state=type(exc).__name__)
        break
assert _read(receipt_path(path))["receipt_sha256"]==info["receipt_sha256"]
print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,results=results,
    receipt_unchanged=True,installed_policy=EOD_QUERY_POLICY,reference_calls=attempts,wire_calls=reader.calls_total,
    oauth=reader.calls_oauth,status_429=reader.calls_429,used_for_trading=False),allow_nan=False))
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
    return dict(payload,state="OBSERVED",read_only=True,reference_calls=page["reference_calls"],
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
