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
        items=db.execute("SELECT ticker,instrument_type,market,currency,settlement FROM "+table+" WHERE status IN ('AVAILABLE','STALE')").fetchall()
        identities=iol_gateway_identities(items)
        def families(pool):
            return dict(Counter(market+"|"+family for symbol,family,market in set(row[:3] for row in pool)
              if all(type(s)==str and re.fullmatch("[A-Z0-9_]{1,25}",s) for s in (market,family))))
        inventory[table]={"rows":len(items),"distinct":families(items),"gateway":families(identities)}
info = read_receipt(path, now)
raw = _read(receipt_path(path))
assert info["source_sha"] == sys.argv[1] and info["receipt_sha256"] == raw["receipt_sha256"]
assert raw["session"] == "2026-12-11" and not info["paper_entry_authority"]
series = {}
for symbol in ("BMA","BBAR","AL30","AL35","AO29"):
    entry = raw["entries"].get(symbol+"|BCBA",{})
    diag = entry.get("normalization_diagnostic")
    item = series[symbol] = {}
    if valid_normalization_diagnostic(diag):
        item["rows"] = diag["row_count"]
        item["validation"] = diag["specific_validation_reason"]
        item["fields"] = diag["first_bar_field_types"]
        item["flags"] = diag["clock_flags"]
        item["hash"] = diag["response_sha256"]
    cap = entry.get("capture") or {}
    if cap.get("bar"):
        row = cap["bar"]
        stamp = datetime.fromisoformat(row["provider_bar_at"])
        assert stamp.tzinfo and stamp.microsecond==0
        item["bar_sha256"] = digest([symbol,cap["market"],cap["session"],int(stamp.timestamp()),
            *[format(Decimal(row[f]).normalize(),'f') for f in ("open","high","low","close","volume")]])
        item["native_rows"] = cap.get("response_selection",{}).get("raw_rows")
        proof = cap.get("session_selection") or {}
        for field in ("wire_rows", "excluded_session_rows", "outside_session_rows"):
            if type(proof.get(field)) is int:
                item[field] = proof[field]
        if proof.get("method") in ("IOL_DAILY_EXACT_MATCH", "EXPLICIT_DAILY", "SINGLE_SESSION_ROW", "SESSION_SUMMARY"):
            item["method"] = proof["method"]
        if "daily_sha256" in proof:
            item["daily_match"] = proof["daily_sha256"] == item["bar_sha256"]
        item["session_market_match"] = (cap["symbol"],cap["market"],cap["session"]) == (symbol,"BCBA","2026-12-11")
        item["first_known_at"] = datetime.fromisoformat(entry["first_known_at"]).isoformat()
        item["record_valid"] = _read(receipt_path(path).parent/"iol_daily_eod_records"/(digest(cap)+".json")) == cap
print(json.dumps(dict(page=0, inventory=inventory, observed_at_utc=now.isoformat(), real_orders_sent=0, query_only=True,
    receipt=info["receipt_sha256"], required=info["verified_native_series"], references=info["reference_verified_native_series"],
    series=series, attempted=info["attempted_this_run"], pending=info["pending_series"],
    paper_entry_authority=info["paper_entry_authority"], ready_for_all=info["all_families_approved"]),allow_nan=False))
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
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=15)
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
    assert coordinates["deployment_sha"] == "71db39eeac53dde53b0d2d28c78d28ce4d1d2047" and coordinates["source_tree"] == "ef3f735d118b74238ffea98eb3024f41ea7d7061"
    assert coordinates["source_sha"] == "616d198694ff1c6de5302e6b2cda4df98306f3d0" and coordinates["real_orders_sent"] == 0
    source += "\ntry:\n print(json.dumps(on_host(" + repr(check_continuity) + "), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>15000:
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
