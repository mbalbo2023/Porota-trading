"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = 'from datetime import datetime, timezone\nfrom hashlib import sha256\nimport json\nimport os\nimport re\nimport sqlite3\nimport sys\nimport time\n\nfrom cg_paper_workspace import database_path\nfrom rc6_dynamic_universe.iol_capacity import read_cycles\nfrom rc6_trader_dashboard.projection import Projection, Store\n\nassert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),\n        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")\nnow = datetime.now(timezone.utc)\ncutoff = datetime.fromisoformat("2026-12-11T18:41:34.599435+00:00")\nfrom_at, to_at = "2026-12-11T18:40:00", "2026-12-11T18:42:05"\n\ndef object_detail(raw):\n    try:\n        x = json.loads(raw[raw.index("{"):])\n        return x if isinstance(x, dict) else {}\n    except (AttributeError, TypeError, ValueError):\n        return {}\n\ndef bounded_int(value):\n    return value if type(value) is int and 0 <= value < 10**12 else None\n\ndef named_keys(row, keys):\n    if not isinstance(row, dict):\n        return None\n    return {k:v for k in keys if (v := bounded_int(row.get(k))) is not None}\n\ndef reason(value):\n    return value if isinstance(value,str) and re.fullmatch("[A-Z0-9_]{1,100}",value) else None\n\ndef section(fn):\n    deadline = time.monotonic() + 3\n    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)\n    try:\n        return {"state":"OBSERVED", "items":fn()}\n    except Exception as exc:\n        return {"state":"BLOQUEADO", "reason":type(exc).__name__}\n    finally:\n        db.set_progress_handler(None, 0)\n\nbegin,end="2026-12-11T03:00:00","2026-12-12T03:00:00"\nargs=(begin,end)\nfrom collections import Counter\ndef scans(top):\n    out=[]\n    for e in db.execute("""SELECT id,started_at,finished_at,selected_count,successful_count,failed_count,detail\n         FROM universe_cycle_metrics WHERE id<=? ORDER BY id DESC LIMIT 260""",(top,)):\n        if e["finished_at"] < begin: break\n        if e["finished_at"]>=end:continue\n        r=dict(e)\n        raw=r.pop(\'detail\') or ""\n        data=object_detail(raw)\n        r[\'hash\']=sha256(raw.encode()).hexdigest()\n        r[\'proof\']=data.get(\'paper_family_scan\') or {}\n        r[\'counts\']=data.get(\'observation_counts\')\n        plan=data.get("active_plan") or {}\n        cap=data.get("iol_capacity_cycle") or {}\n        r["capacity"]={k:v for k,v in cap.items() if k!=\'sampled_ws_events\'}\n        r["plan"]={k:plan[k] for k in ("iol_dispatch_limit","iol_dynamic_selection","iol_signal_observation",\n           "iol_specialized_openings","warm_slots","cold_slots","feasible","active_budget","iol_shadow_selection") if k in plan}\n        r["feasible"]=data.get("feasible")\n        r["dispatch"]=data.get("iol_activity_dispatch")\n        if len(out)==0:r["sample"]={k:plan.get(k) for k in (\'iol_adaptive_batch\',\'read_scopes\',\'iol_stream_coverage\')}\n        out.append(r)\n    return out\ndef failures():\n    out=[]\n    for typ in ("SCANNER_FAILURE","EXIT_BOOK_ERROR","EXIT_PENDING_NO_LIQUIDITY","PAPER_EXIT_STATE","SAMPLING_INFEASIBLE"):\n        for e in db.execute("""SELECT e.id,e.event_at,e.event_type,e.detail,p.symbol FROM paper_events e\n            INDEXED BY idx_shadow_event_type_at_jd LEFT JOIN paper_positions p USING(paper_id)\n            WHERE e.event_type=? AND julianday(e.event_at)>=julianday(?) AND julianday(e.event_at)<julianday(?)\n            ORDER BY julianday(e.event_at) LIMIT 5001""",(typ,*args)):\n            row=dict(e)\n            raw=row.pop("detail") or ""\n            if typ=="SCANNER_FAILURE":\n                detail=object_detail(raw)\n                row.update({k:detail.get(k) for k in ("identity","cause_code","phase","reason","exception","cycle_started","symbol")})\n            elif typ in ("PAPER_EXIT_STATE","EXIT_BOOK_ERROR","EXIT_PENDING_NO_LIQUIDITY"):row["event"]=raw[:700]\n            out.append(row)\n    return out\ndef rows(sql,params=()):\n    return [list(row) for row in db.execute(sql,params)]\ndef extra():\n    return {"failures":section(failures),\n       "tail":section(lambda:rows("""SELECT id,decided_at,decision_key FROM\n       (SELECT id,decided_at,decision_key,source FROM paper_decisions ORDER BY id DESC LIMIT 22000)\n       WHERE decided_at>=? AND decided_at<? AND source=\'PRODUCTION_PAPER\'""",args)),\n       "books":section(lambda:rows("""SELECT fill_id,book_at,side,quantity,book_json FROM paper_book_consumption\n           WHERE fill_id BETWEEN 370 AND 378 ORDER BY 1""")),\n       "full_counts":section(lambda:rows("""SELECT event_type,count(*),min(event_at),max(event_at)\n          FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE event_type IN\n          (\'DATA_ERROR\',\'EXIT_PENDING_NO_LIQUIDITY\',\'EXIT_BOOK_ERROR\',\'SCANNER_FAILURE\',\'SAMPLING_INFEASIBLE\')\n          AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?) GROUP BY 1""",args)),\n       "entry":section(lambda:rows("""SELECT d.id,d.decision_key,e.payload_json FROM trade_gate_evaluations g\n           JOIN paper_decisions d USING(decision_key) JOIN decision_evidence_snapshots e USING(decision_key)\n           WHERE g.id IN (852,883,888) AND length(e.payload_json)<150000""")),\n       "coverage":section(lambda:rows("""SELECT min(id),max(id),count(*),sum(selected_count) FROM\n          (SELECT id,finished_at,selected_count FROM universe_cycle_metrics ORDER BY id DESC LIMIT 4000)\n           WHERE finished_at>=? AND finished_at<?""",args))}\nwith Store(database_path(),now=now) as store:\n    db=store.connection\n    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction\n    runtime=Projection(store).runtime\n    assert runtime["mode"]=="PRODUCTION_PAPER" and runtime["real_orders_sent"]==0\n    page=int(sys.argv[3])\n    records=extra() if page==0 else section(lambda:scans(page))\n    data=json.dumps(records,separators=(",",":"),allow_nan=False).encode()\n    import base64,gzip\n    raw=base64.b64encode(gzip.compress(data,compresslevel=6)).decode()\n    if len(raw)>1000000:print(json.dumps(dict(probe_error="PAGE_SIZE",page=page,size=len(raw))))\n    else: print(json.dumps(dict(page=page,compressed=raw,mode=runtime["mode"],real_orders_sent=0,\n          observed_at_utc=now.isoformat(),query_only=True)))\n'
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
        for top in [0,19141,18881,18621,18361,18101,17841]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=12)
            if result.returncode:
                raise ValueError("OBSERVER_READ_UNVERIFIED")
            page=json.loads(result.stdout)
            if page.get("probe_error"):
                return dict(page,state="BLOQUEADO",read_only=True)
            assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
            payload["chunks"].append(page)
            if top:
                block=json.loads(gzip.decompress(base64.b64decode(page["compressed"],validate=True)))
                if block["state"]!="OBSERVED" or len(block["items"])<260:break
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
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=45)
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
