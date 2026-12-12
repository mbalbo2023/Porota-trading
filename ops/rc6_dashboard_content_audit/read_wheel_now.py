"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = 'from datetime import datetime, timezone\nfrom hashlib import sha256\nimport json\nimport os\nimport re\nimport sqlite3\nimport sys\nimport time\n\nfrom cg_paper_workspace import database_path\nfrom rc6_dynamic_universe.iol_capacity import read_cycles\nfrom rc6_trader_dashboard.projection import Projection, Store\n\nassert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),\n        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")\nnow = datetime.now(timezone.utc)\ncutoff = datetime.fromisoformat("2026-12-11T18:41:34.599435+00:00")\nfrom_at, to_at = "2026-12-11T18:40:00", "2026-12-11T18:42:05"\n\ndef object_detail(raw):\n    try:\n        x = json.loads(raw[raw.index("{"):])\n        return x if isinstance(x, dict) else {}\n    except (AttributeError, TypeError, ValueError):\n        return {}\n\ndef bounded_int(value):\n    return value if type(value) is int and 0 <= value < 10**12 else None\n\ndef named_keys(row, keys):\n    if not isinstance(row, dict):\n        return None\n    return {k:v for k in keys if (v := bounded_int(row.get(k))) is not None}\n\ndef reason(value):\n    return value if isinstance(value,str) and re.fullmatch("[A-Z0-9_]{1,100}",value) else None\n\ndef section(fn):\n    deadline = time.monotonic() + 3\n    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)\n    try:\n        return {"state":"OBSERVED", "items":fn()}\n    except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:\n        return {"state":"BLOQUEADO", "reason":type(exc).__name__}\n    finally:\n        db.set_progress_handler(None, 0)\n\nfrom decimal import Decimal as D\nfrom datetime import timedelta\nimport base64,gzip\ndef instant(x):\n    v=datetime.fromisoformat(x)\n    assert v.utcoffset() is not None\n    return v\ndef summarize(p):\n    x=object_detail(p[\'features_json\'])\n    policy=x.get(\'exit_policy\') or {}\n    economic=x.get(\'economics\') or {}\n    op,cl=instant(p[\'opened_at\']),instant(p[\'closed_at\'])\n    if (cl-op).total_seconds()>86400: raise ValueError("UNBOUNDED_INTERVAL")\n    q=(p[\'symbol\'],p[\'asset_class\'],p[\'market\'],p[\'currency\'],p[\'settlement\'])\n    row=dict(identity=q,opened_at=p[\'opened_at\'],closed_at=p[\'closed_at\'],reason=p[\'close_reason\'],\n        policy={k:policy.get(k) for k in (\'max_hold_minutes\',\'eod_at\',\'book_max_age_seconds\',\'end_of_day\')},\n        economy={k:economic.get(k) for k in (\'passed\',\'breakeven_win_rate\',\'net_risk_reward\',\'net_reward\',\'net_loss\')},\n        max_favorable=p["max_favorable"],max_adverse=p["max_adverse"])\n    upper,lower=D(p[\'target_price\']),D(p[\'stop_price\'])\n    duration=cl-op\n    checks=Counter()\n    firsts={}\n    maxgap=0\n    prev=op\n    prices=[]\n    source=Counter()\n    count=0\n    for z in db.execute("""SELECT id,observed_at,book_at,bid,ask,bid_size,metadata_source\n        FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd\n        WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<=julianday(?)\n        AND symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?\n        AND source=\'PRODUCTION_PAPER\' ORDER BY julianday(observed_at) LIMIT 15001""",\n        (op.isoformat(),cl.isoformat(),*q)):\n        count+=1\n        try:\n            at,book = instant(z["observed_at"]),instant(z["book_at"])\n            bid,ask,size=D(z["bid"]),D(z["ask"]),D(z["bid_size"])\n            if not op<=book<=at<=cl or (at-book).total_seconds()>120:\n                checks["time"]+=1\n                continue\n            if not 0<bid<=ask or size<=0:\n                checks["book"]+=1\n                continue\n        except (ArithmeticError,TypeError,ValueError,AssertionError):\n            checks["malformed"]+=1\n            continue\n        source[z[\'metadata_source\'] or \'UNKNOWN\']+=1\n        maxgap=max(maxgap,(at-prev).total_seconds())\n        prev=at\n        t=[z["id"],z["observed_at"],z[\'book_at\'],str(bid),str(size)]\n        if not prices or bid>prices[-1][0]:\n            prices.append((bid,t))\n        if "min" not in firsts or bid<D(firsts["min"][3]):firsts["min"]=t\n        firsts.setdefault("first",t)\n        firsts["last"]=t\n        if bid>=upper:firsts.setdefault("target",t)\n        if bid<=lower:firsts.setdefault("stop",t)\n        if at>=op+timedelta(minutes=15):firsts.setdefault("m15",t)\n        if at>=op+timedelta(minutes=60):firsts.setdefault("m60",t)\n    if prices:firsts[\'max\']=prices[-1][1]\n    row.update(raw=count,valid=sum(source.values()),sources=source,rejected=checks,witness=firsts,\n               max_gap_s=round(max(maxgap,(cl-prev).total_seconds()),3))\n    return row\ndef scopes():\n    details=[]\n    for r in db.execute("SELECT id,detail FROM universe_cycle_metrics WHERE id BETWEEN 18188 AND 19141 ORDER BY id"):\n        data=object_detail(r["detail"])\n        plan=data.get(\'active_plan\') or {}\n        reads=plan.get(\'read_scopes\') or []\n        details.append([r["id"],[[t.get(\'identity\'),t.get(\'priority\')] for t in reads if isinstance(t,dict)],\n                         plan.get("iol_adaptive_batch"),data.get("iol_scan_timings_ms",{}).get(\'stages\')])\n    return details\nfrom collections import Counter\nwith Store(database_path(),now=now) as store:\n    db=store.connection\n    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction\n    runtime=Projection(store).runtime\n    assert runtime["mode"]=="PRODUCTION_PAPER" and runtime["real_orders_sent"]==0\n    page=int(sys.argv[3])\n    until=time.monotonic()+6\n    db.set_progress_handler(lambda:int(time.monotonic()>until),1000)\n    records=[]\n    try:\n        if page==0:\n            records=scopes()\n        else:\n            positions=db.execute("""SELECT symbol,asset_class,currency,market,settlement,opened_at,closed_at,close_reason,\n              stop_price,target_price,features_json,max_favorable,max_adverse FROM paper_positions WHERE\n              source=\'PRODUCTION_PAPER\' AND status=\'CLOSED\' AND asset_class IN (\'ACCIONES\',\'CEDEARS\')\n              AND opened_at<\'2026-12-12T03:00:00\' ORDER BY opened_at,paper_id LIMIT 25 OFFSET ?""",(page-1,)).fetchall()\n            for p in positions:\n                records.append(summarize(p))\n    except Exception as error:\n        records.append(dict(problem=type(error).__name__))\n    data=json.dumps(records,separators=(",",":"),allow_nan=False).encode()\n    raw=base64.b64encode(gzip.compress(data,compresslevel=5)).decode()\n    if len(raw)>1000000: print(json.dumps(dict(probe_error="PAGE_SIZE",page=page,size=len(raw))))\n    else: print(json.dumps(dict(page=page,compressed=raw,mode=runtime["mode"],real_orders_sent=0,\n          observed_at_utc=now.isoformat(),query_only=True)))\n'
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
        for top in [0,1,26,51,76,101,126,151]:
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
