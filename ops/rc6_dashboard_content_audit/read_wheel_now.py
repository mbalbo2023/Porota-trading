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
    from collections import Counter, defaultdict
    from rc6_iol_eod_catalog import _Reader
    from bu_instrument_catalog import iol_spot_catalog, contract_for
    from rc6_iol_market_gateway import iol_gateway_identities
    from es_policy_context_rc6 import _explicit_sector_map, _candidate_mapping
    import ck_policy_gate_hf6 as gate
    import time
    until=time.monotonic()+20
    db.set_progress_handler(lambda: int(time.monotonic()>until),10000)
    db.execute("PRAGMA temp_store=MEMORY")
    raw=_read(receipt_path(path))
    info=read_receipt(path,now)
    assert info["receipt_sha256"]==raw["receipt_sha256"] and info["source_sha"]==sys.argv[1]
    assert raw["session"]=="2026-12-11" and not raw["paper_entry_authority"]
    def code(x):
        if not x:return "NONE"
        return x if isinstance(x,str) and re.fullmatch("[A-Z][A-Z0-9_]{0,94}",x) else "OTHER"
    inventory=iol_spot_catalog(_Reader(path),now=now,include_contracts=True)
    allkeys=iol_gateway_identities(inventory)
    mode=gate.active_policies()["sector_concentration"]
    assert mode=="BINDING"
    mapping=_explicit_sector_map()
    sector,contracts,by_currency=Counter(),Counter(),Counter()
    mapped=set()
    for k in allkeys:
        cand=dict(zip(("symbol","family","market","currency","settlement"),k))
        if k[1]=="OPCIONES":
            try:
                cand["underlying"]=contract_for(inventory[k]).underlying
                contracts["UNDERLYING_PRESENT" if cand["underlying"] else "UNDERLYING_ABSENT"]+=1
            except (AttributeError,KeyError,TypeError,ValueError):
                contracts["NO_CONTRACT"]+=1
        row=_candidate_mapping(mapping,cand)
        check=gate.evaluate(sectors={"groups":[]},candidate_sector=(row or {}).get("sector"))["gates"]["sector"]
        if row:
            assert check["state"]=="PASS" and not check["execute_block"]
            outcome=code(row["resolution"])
            mapped.add(k)
        else:
            assert check["execute_block"] and check["execute_reason"]=="SECTOR_UNMAPPED_BINDING"
            outcome="UNMAPPED"
        sector[code(k[1])+"|"+outcome]+=1
        by_currency[code(k[3])+"|"+outcome]+=1
    assert sum(sector.values())==len(allkeys)
    report=dict(mode=mode,sector_rows=len(mapping),keys=len(allkeys),sector=sector,options=contracts,
        by_currency=by_currency,matched=len(mapped),missing=len(allkeys-mapped),
        test_only=True,empty_sector_portfolio=True,entry_authority=False)
    start,end="2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00"
    def window(c):return "julianday("+c+")>=julianday(?) AND julianday("+c+")<julianday(?)"
    breakdown,observed,causes,coverage=Counter(),Counter(),Counter(),Counter()
    groups=defaultdict(set)
    for symbol,key,action,reason,why,obs,veto,trace in db.execute("""
        SELECT d.symbol,d.decision_key,d.action,d.reason,
        json_extract(d.features_json,'$.reason_code'),json_extract(d.features_json,'$.observed_signal.action'),
        g.reason,json_extract(d.features_json,'$.observed_signal.entry_gate_trace.first_veto')
        FROM paper_decisions d LEFT JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key
        WHERE d.source='PRODUCTION_PAPER' AND """+window("d.decided_at"),(start,end)):
        parts=key.split(":")
        assert len(parts)>=7 and parts[1]==symbol
        k=(symbol,parts[2],parts[5],parts[4],parts[3])
        f=code(k[1])
        classification="YES" if k in mapped else ("NO" if k in allkeys else "OUT")
        groups["ALL"].add(k)
        reason=reason.removeprefix("STRATEGY_NOT_VALIDATED: ")
        primary=code(reason) if code(reason)!="OTHER" else code(why)
        breakdown[f+"|"+code(action)+"|"+primary]+=1
        if veto=="SECTOR_UNMAPPED_BINDING":
            groups["HISTORICAL_SECTOR_VETO"].add(k)
            coverage["HISTORICAL_SECTOR_VETO|"+classification]+=1
        if action=="BUY":
            groups["BUY"].add(k)
            coverage["BUY|"+classification]+=1
        if reason=="IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY":
            observed[f+"|"+code(obs)]+=1
            causes[code(obs)+"|"+code(trace)]+=1
            if obs=="BUY":
                groups["OBSERVED_BUY"].add(k)
                coverage["OBSERVED_BUY|"+classification]+=1
    def count_keys(pool):return Counter(code(k[1])+"|"+("YES" if k in mapped else ("NO" if k in allkeys else "OUT")) for k in pool)
    report.update(decisions=breakdown,observed=observed,trace=causes,coverage=coverage,
        groups={k:count_keys(g) for k,g in groups.items()},outside_map_cohorts=count_keys(groups["OBSERVED_BUY"]-groups["BUY"]))
    report["other_family_events"]={code(f)+"|"+code(s):n for f,s,n in db.execute(
        "SELECT family,to_state,count(*) FROM paper_family_lifecycle_events WHERE "+window("occurred_at")+" GROUP BY 1,2",(start,end))}
    report["current_family"]={code(f)+"|"+code(s):n for f,s,n in db.execute(
        "SELECT family,state,count(*) FROM paper_family_lifecycle GROUP BY 1,2")}
    report["outside_hours"]=True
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
    if receipt.get("state")!="OBSERVED":
        print("Read-only audit incomplete",receipt.get("state"),receipt.get("line"))
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
