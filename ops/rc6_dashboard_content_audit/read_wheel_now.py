"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = 'from datetime import datetime, timezone\nfrom hashlib import sha256\nimport json\nimport os\nimport re\nimport sqlite3\nimport sys\nimport time\n\nfrom cg_paper_workspace import database_path\nfrom rc6_dynamic_universe.iol_capacity import read_cycles\nfrom rc6_trader_dashboard.projection import Projection, Store\n\nassert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),\n        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")\nnow = datetime.now(timezone.utc)\ncutoff = datetime.fromisoformat("2026-12-11T18:41:34.599435+00:00")\nfrom_at, to_at = "2026-12-11T18:40:00", "2026-12-11T18:42:05"\n\ndef object_detail(raw):\n    try:\n        x = json.loads(raw[raw.index("{"):])\n        return x if isinstance(x, dict) else {}\n    except (AttributeError, TypeError, ValueError):\n        return {}\n\ndef bounded_int(value):\n    return value if type(value) is int and 0 <= value < 10**12 else None\n\ndef named_keys(row, keys):\n    if not isinstance(row, dict):\n        return None\n    return {k:v for k in keys if (v := bounded_int(row.get(k))) is not None}\n\ndef reason(value):\n    return value if isinstance(value,str) and re.fullmatch("[A-Z0-9_]{1,100}",value) else None\n\ndef section(fn):\n    deadline = time.monotonic() + 3\n    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)\n    try:\n        return {"state":"OBSERVED", "items":fn()}\n    except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:\n        return {"state":"BLOQUEADO", "reason":type(exc).__name__}\n    finally:\n        db.set_progress_handler(None, 0)\n\n\nimport base64,gzip\nstart,end="2026-12-11T03:00:00","2026-12-12T03:00:00"\ndef symbols():\n    return [list(z) for z in db.execute("""SELECT id,cycle_started_at,symbol,latency_ms,state FROM\n      (SELECT id,cycle_started_at,symbol,latency_ms,state FROM symbol_cycle_metrics ORDER BY id DESC LIMIT 10000)\n      WHERE cycle_started_at>=? AND cycle_started_at<? ORDER BY id""",(start,end))]\ndef repo():\n    return [list(z) for z in db.execute("""SELECT evaluated_at,status,code,evidence_hash FROM paper_caucion_cash_sweep_attempts\n      WHERE julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?) ORDER BY evaluated_at LIMIT 200""",(start,end))]\ndef fundticks():\n    out=[]\n    for z in db.execute("""SELECT id,event_at,detail FROM paper_events INDEXED BY idx_shadow_event_type_at_jd\n         WHERE event_type=\'FCI_PAPER_TICK\' AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?)\n         ORDER BY julianday(event_at) LIMIT 700""",(start,end)):\n        obj=object_detail(z["detail"])\n        out.append([z[\'id\'],z["event_at"],sorted(obj) if not out else None,\n              {k:obj.get(k) for k in ("state","reason","code","status","source","evaluated","candidate_count")\n                 if isinstance(obj.get(k),(int,str))},\n              [{k:v for k,v in sub.items() if k in ("symbol","currency","instrument","state","code","reason","lifecycle_state","expected_valuation_date","nav_valuation_date")}\n                 for sub in (obj.get("results") or []) if isinstance(sub,dict)][:35]])\n    return out\ndef ranges():\n    return [list(z) for z in db.execute("""SELECT p.opened_at,p.closed_at,p.symbol,i.cause,i.due_at,i.supervised_at,i.attempts,i.blocked_reason,\n        t.cause,t.evaluated_at,t.book_at,t.bid,t.threshold_price FROM paper_positions p\n        LEFT JOIN paper_exit_intents i USING(paper_id) LEFT JOIN paper_exit_triggers t USING(paper_id)\n        WHERE p.status=\'CLOSED\' AND p.asset_class IN (\'ACCIONES\',\'CEDEARS\') AND p.source=\'PRODUCTION_PAPER\'\n        ORDER BY p.opened_at LIMIT 200""")]\nwith Store(database_path(),now=now) as store:\n    db=store.connection\n    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction\n    runtime=Projection(store).runtime\n    assert runtime["mode"]=="PRODUCTION_PAPER" and runtime["real_orders_sent"]==0\n    records={"symbol":section(symbols),"repo":section(repo),"fundtick":section(fundticks),"intents":section(ranges)}\n    data=json.dumps(records,separators=(",",":"),allow_nan=False).encode()\n    raw=base64.b64encode(gzip.compress(data,compresslevel=5)).decode()\n    if len(raw)>1000000: print(json.dumps(dict(probe_error="PAGE_SIZE",size=len(raw))))\n    else: print(json.dumps(dict(page=0,compressed=raw,mode=runtime["mode"],real_orders_sent=0,\n          observed_at_utc=now.isoformat(),query_only=True)))\n'
def on_host(check_continuity):
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, paper_exit_handoff, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        carried = {}
        if check_continuity:
            with paper_exit_handoff(ROOT / DB_RELATIVE, current["database"], allow_native_fund_handoff=True,
                                    carried_by_state=carried, read_only=True):
                pass
        import base64,gzip
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=12)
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
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",exit_continuity=carried if check_continuity else None)


def main():
    from scripts.porota_actions_host import connection, ssh_run
    check_continuity = sys.argv[3] == "before"
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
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
    return int(sys.argv[3] == "after" and any(not item.get("applied_nav") for item in receipt["funds"].values()))


if __name__=="__main__":
    raise SystemExit(main())
