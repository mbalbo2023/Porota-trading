"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = "import json, traceback\ntry:\n    exec(compile(\"from datetime import datetime, timezone\\nfrom hashlib import sha256\\nimport json\\nimport os\\nimport re\\nimport sqlite3\\nimport sys\\nimport time\\n\\nfrom cg_paper_workspace import database_path\\nfrom rc6_dynamic_universe.iol_capacity import read_cycles\\nfrom rc6_trader_dashboard.projection import Projection, Store\\n\\nassert (os.getenv(\\\"POROTA_BUILD_SHA\\\"), os.getenv(\\\"POROTA_CANDIDATE_TREE_SHA\\\"),\\n        os.getenv(\\\"POROTA_RC6_MARKET_PROVIDER\\\")) == (*sys.argv[1:3], \\\"IOL_REST\\\")\\nnow = datetime.now(timezone.utc)\\ncutoff = datetime.fromisoformat(\\\"2026-12-11T18:41:34.599435+00:00\\\")\\nfrom_at, to_at = \\\"2026-12-11T18:40:00\\\", \\\"2026-12-11T18:42:05\\\"\\n\\ndef object_detail(raw):\\n    try:\\n        x = json.loads(raw[raw.index(\\\"{\\\"):])\\n        return x if isinstance(x, dict) else {}\\n    except (AttributeError, TypeError, ValueError):\\n        return {}\\n\\ndef bounded_int(value):\\n    return value if type(value) is int and 0 <= value < 10**12 else None\\n\\ndef named_keys(row, keys):\\n    if not isinstance(row, dict):\\n        return None\\n    return {k:v for k in keys if (v := bounded_int(row.get(k))) is not None}\\n\\ndef reason(value):\\n    return value if isinstance(value,str) and re.fullmatch(\\\"[A-Z0-9_]{1,100}\\\",value) else None\\n\\ndef section(fn):\\n    deadline = time.monotonic() + 3\\n    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)\\n    try:\\n        return {\\\"state\\\":\\\"OBSERVED\\\", \\\"items\\\":fn()}\\n    except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:\\n        return {\\\"state\\\":\\\"BLOQUEADO\\\", \\\"reason\\\":type(exc).__name__}\\n    finally:\\n        db.set_progress_handler(None, 0)\\n\\ndef capacities():\\n    raw = db.execute(\\\"\\\"\\\"SELECT id, started_at, finished_at, detail FROM universe_cycle_metrics\\n        WHERE julianday(finished_at) <= julianday(?) ORDER BY id DESC LIMIT 3\\\"\\\"\\\",\\n        (cutoff.isoformat(),)).fetchall()\\n    cycles = read_cycles(db, through=cutoff)\\n    rows = []\\n    identities = []\\n    for record, cycle in zip(reversed(raw), cycles, strict=True):\\n        detail = object_detail(record[\\\"detail\\\"])\\n        generation = cycle.get(\\\"generation\\\", \\\"\\\")\\n        pairs = cycle.get(\\\"pairs\\\")\\n        distinct = {tuple(pair[0]) for pair in pairs if isinstance(pair,list) and pair\\n                    and isinstance(pair[0],list) and len(pair[0])==5\\n                    and all(isinstance(value,str) for value in pair[0])} if isinstance(pairs,list) else set()\\n        identities.append(distinct)\\n        dispatch = cycle.get(\\\"equity_dispatch\\\") or detail.get(\\\"iol_shadow_selection\\\") or detail.get(\\\"equity_dispatch\\\")\\n        rate = cycle.get(\\\"rate_control\\\") or detail.get(\\\"iol_wire_budget\\\")\\n        entry = {\\\"id\\\": record[\\\"id\\\"], \\\"started_at\\\": record[\\\"started_at\\\"], \\\"finished_at\\\": record[\\\"finished_at\\\"],\\n            \\\"detail_sha256\\\":sha256(record[\\\"detail\\\"].encode()).hexdigest(),\\n            \\\"generation\\\":generation if isinstance(generation,str) and re.fullmatch(\\\"[0-9a-f]{64}\\\",generation) else None,\\n            \\\"complete\\\":cycle.get(\\\"complete\\\") is True,\\n            \\\"pairs\\\":len(pairs) if isinstance(pairs,list) else None,\\n            \\\"distinct_identities\\\":len(distinct),\\n            \\\"wire_attempts\\\":bounded_int(cycle.get(\\\"wire_attempts\\\")),\\n            \\\"rate_limited_attempts\\\":bounded_int(cycle.get(\\\"rate_limited_attempts\\\")),\\n            \\\"budget\\\":named_keys(cycle.get(\\\"budget\\\"), (\\\"planned_exit_calls\\\",\\\"planned_collector_calls\\\",\\n                \\\"scanner_batch_limit\\\",\\\"batches_per_minute\\\",\\\"calls_per_minute\\\",\\\"scanner_calls_per_instrument\\\")),\\n            \\\"rate\\\":named_keys(rate, (\\\"capacity_per_minute\\\",\\\"initial_calls_per_minute\\\")),\\n            \\\"equity_dispatch\\\":named_keys(dispatch, (\\\"funded_dispatch_limit\\\",\\\"applied_limit\\\",\\\"promoted_slots\\\")),\\n            \\\"equity_reason_codes\\\": [r for value in dispatch.get(\\\"reason_codes\\\",[])[:8]\\n                if (r:=reason(value))] if isinstance(dispatch,dict) and isinstance(dispatch.get(\\\"reason_codes\\\"),list) else []}\\n        rows.append(entry)\\n    return {\\\"cycles\\\":rows, \\\"distinct_all_cycles\\\":len(set.intersection(*identities)) if identities else 0}\\n\\ndef scalping():\\n    rows = db.execute(\\\"\\\"\\\"SELECT rowid AS receipt_rowid, attempted_at, completed_at, evaluated_count, detail\\n        FROM intraday_scalping_iol_cycles WHERE attempted_at>=? AND attempted_at<?\\n        ORDER BY attempted_at DESC LIMIT 15\\\"\\\"\\\", (from_at,to_at)).fetchall()\\n    out = []\\n    for row in rows:\\n        raw = row[\\\"detail\\\"]\\n        detail = object_detail(raw)\\n        capacity = detail.get(\\\"capacity\\\")\\n        entry = {\\\"id\\\":row[\\\"receipt_rowid\\\"],\\\"attempted_at\\\":row[\\\"attempted_at\\\"],\\\"completed_at\\\":row[\\\"completed_at\\\"],\\n                 \\\"evaluated_count\\\":row[\\\"evaluated_count\\\"],\\\"detail_sha256\\\":sha256(raw.encode()).hexdigest(),\\n                 \\\"reason\\\":reason(detail.get(\\\"capacity_reason\\\")) or reason(detail.get(\\\"priority_reason\\\")),\\n                 \\\"quota\\\":named_keys(detail, (\\\"base_batch_limit\\\",\\\"batch_limit\\\",\\\"shadow_prioritized_count\\\")),\\n                 \\\"capacity\\\":named_keys(capacity,(\\\"safe_limit\\\",))}\\n        out.append(entry)\\n    return out\\n\\ndef futures():\\n    if not db.execute(\\\"\\\"\\\"SELECT 1 FROM sqlite_master WHERE type='index' AND tbl_name='market_snapshots'\\n        AND name='idx_snapshot_identity'\\\"\\\"\\\").fetchone():\\n        raise ValueError(\\\"A3_IDENTITY_INDEX_MISSING\\\")\\n    out = {}\\n    for symbol in (\\\"DLR/DIC26\\\",\\\"DLR/ENE27\\\",\\\"DLR/FEB27\\\"):\\n        rows = db.execute(\\\"\\\"\\\"SELECT id, source, metadata_source, observed_at, book_at, trade_at,\\n                 bid, bid_size, ask, ask_size FROM market_snapshots INDEXED BY idx_snapshot_identity\\n                 WHERE symbol=? AND asset_class='FUTUROS' AND market='A3' AND currency='ARS'\\n                 AND settlement='INMEDIATA' ORDER BY id DESC LIMIT 3\\\"\\\"\\\",(symbol,)).fetchall()\\n        out[symbol] = [dict(row) for row in rows]\\n    return out\\n\\ndef a3_events():\\n    records = db.execute(\\\"\\\"\\\"SELECT id,event_at,detail FROM paper_events WHERE event_type=?\\n        ORDER BY julianday(event_at) DESC LIMIT 4\\\"\\\"\\\", (\\\"A3_FUTURES_PAPER_SOURCE\\\",)).fetchall()\\n    symbols = {\\\"DLR/DIC26\\\", \\\"DLR/ENE27\\\", \\\"DLR/FEB27\\\"}\\n    out = []\\n    for row in records:\\n        payload = object_detail(row[\\\"detail\\\"])\\n        seen = payload.get(\\\"observed_contracts\\\", [])\\n        out.append({\\\"id\\\":row[\\\"id\\\"],\\\"event_at\\\":row[\\\"event_at\\\"],\\\"worker_state\\\":reason(payload.get(\\\"state\\\")),\\n            \\\"observed_contracts\\\":[symbol for symbol in seen if isinstance(symbol,str) and symbol in symbols]\\n                if isinstance(seen,list) else None})\\n    return out\\n\\nwith Store(database_path(), now=now) as store:\\n    db = store.connection\\n    assert db.execute(\\\"PRAGMA query_only\\\").fetchone()[0] == 1\\n    assert db.in_transaction\\n    runtime = Projection(store).runtime\\n    assert runtime[\\\"mode\\\"] == \\\"PRODUCTION_PAPER\\\" and runtime[\\\"real_orders_sent\\\"] == 0\\n    receipts = {\\\"scanner_cutoff\\\":cutoff.isoformat(), \\\"scanner_cycles\\\":section(capacities),\\n                \\\"scalping_cycles\\\":section(scalping), \\\"futures_snapshot\\\":section(futures), \\\"a3_events\\\":section(a3_events)}\\n    print(json.dumps({\\\"observed_at_utc\\\":now.isoformat(),\\\"mode\\\":runtime[\\\"mode\\\"],\\n                      \\\"real_orders_sent\\\":runtime[\\\"real_orders_sent\\\"],\\\"session_state\\\":runtime.get(\\\"session_state\\\"),\\n                      \\\"receipts\\\":receipts},sort_keys=True,allow_nan=False))\\n\", \"RC6_WHEEL_READ\", \"exec\"))\nexcept Exception as error:\n    frame = traceback.extract_tb(error.__traceback__)[-1]\n    print(json.dumps({\"probe_error\":type(error).__name__, \"exception_location\":frame.name,\n        \"exception_line\":frame.lineno}))\n"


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
        result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,timeout=24)
        if result.returncode:
            kinds = {"AssertionError", "AttributeError", "ImportError", "KeyError", "ModuleNotFoundError", "TypeError", "OperationalError", "ValueError"}
            error = (result.stderr or "").strip().splitlines()
            kind = error[-1].split(":", 1)[0] if error else ""
            raise ValueError("OBSERVER_READ_" + (kind.upper() if kind in kinds else "UNVERIFIED"))
        if len(result.stdout)>65536:
            raise ValueError("OBSERVER_RECEIPT_OVERSIZE")
        payload=json.loads(result.stdout)
        if "probe_error" in payload:
            return dict(payload, state="BLOQUEADO", read_only=True)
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
        if received.returncode or len(received.stdout)>65536:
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
