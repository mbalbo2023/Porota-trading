"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = "import json, traceback\ntry:\n    exec(compile(\"from datetime import datetime, timezone\\nimport json, os, sys\\n\\nfrom cg_paper_workspace import database_path\\nfrom co_market_sessions_hf6 import TZ\\nfrom rc6_fund_nav_history import observed_history\\nfrom rc6_fund_paper_runtime import PREFIX, validate_native_lifecycle\\nfrom rc6_paper_admission_gate import paper_admission_check\\nfrom rc6_fixed_income_paper_model import reference_snapshot\\nfrom rc6_trader_dashboard.projection import Projection, Store\\n\\nassert (os.getenv(\\\"POROTA_BUILD_SHA\\\"), os.getenv(\\\"POROTA_CANDIDATE_TREE_SHA\\\"),\\n        os.getenv(\\\"POROTA_RC6_MARKET_PROVIDER\\\")) == (*sys.argv[1:3], \\\"IOL_REST\\\")\\nsession = \\\"2026-12-11\\\"\\nnow = datetime.now(timezone.utc)\\nwith Store(database_path(), now=now) as store:\\n    db = store.connection\\n    assert db.execute(\\\"PRAGMA query_only\\\").fetchone()[0] == 1\\n    assert db.in_transaction\\n    runtime = Projection(store).runtime\\n    assert runtime[\\\"mode\\\"] == \\\"PRODUCTION_PAPER\\\" and runtime[\\\"real_orders_sent\\\"] == 0\\n    cache = reference_snapshot(store)\\n    funds = {}\\n    for symbol in (\\\"IOLCAMA\\\", \\\"IOLPORA\\\", \\\"PCOMAGB\\\", \\\"PRCPPEB\\\", \\\"PRFAHOB\\\"):\\n        lifecycle_id = PREFIX + session + \\\":\\\" + symbol\\n        events = db.execute(\\\"\\\"\\\"SELECT to_state, occurred_at, detail_json FROM paper_family_lifecycle_events\\n            WHERE lifecycle_id=? ORDER BY rowid\\\"\\\"\\\", (lifecycle_id,)).fetchall()\\n        assert events and events[0][\\\"to_state\\\"] == \\\"SUBSCRIBE_REQUESTED\\\"\\n        ledger = validate_native_lifecycle(db, lifecycle_id, now)\\n        entry = ledger[\\\"entry\\\"]\\n        assert (entry[\\\"symbol\\\"], entry[\\\"market\\\"], entry[\\\"currency\\\"]) == (symbol, \\\"BCBA\\\", \\\"ARS\\\")\\n        assert datetime.fromisoformat(events[0][\\\"occurred_at\\\"]).astimezone(TZ).date().isoformat() == session\\n        applied = [event for event in events if event[\\\"to_state\\\"] == \\\"NAV_APPLIED\\\"]\\n        settled = [event for event in events if event[\\\"to_state\\\"] == \\\"SETTLED\\\"]\\n        assert len(applied) == len(settled) <= 1\\n        fields = (\\\"valuation_date\\\", \\\"nav\\\", \\\"provider_bar_at\\\", \\\"known_at\\\", \\\"reference\\\")\\n        history = cache.get(\\\"fci_nav_histories\\\", {}).get(symbol)\\n        marks = observed_history(history, symbol, \\\"ARS\\\", now) if history else {}\\n        newest = marks[max(marks)] if marks else None\\n        value = {\\\"state\\\": ledger[\\\"state\\\"], \\\"requested_at\\\": events[0][\\\"occurred_at\\\"],\\n                 \\\"valuation_expected\\\": session, \\\"market\\\": \\\"BCBA\\\", \\\"currency\\\": \\\"ARS\\\",\\n                 \\\"history_last_read\\\": history[\\\"last_read_at\\\"] if history else None,\\n                 \\\"last_nav\\\": {key: newest[key] for key in fields} if newest else None,\\n                 \\\"ledger_sequence\\\": [event[\\\"to_state\\\"] for event in events]}\\n        if applied:\\n            mark = json.loads(applied[0][\\\"detail_json\\\"])[\\\"mark\\\"]\\n            assert mark == json.loads(settled[0][\\\"detail_json\\\"])[\\\"mark\\\"] and mark[\\\"valuation_date\\\"] == session\\n            value.update(applied_at=applied[0][\\\"occurred_at\\\"], settled_at=settled[0][\\\"occurred_at\\\"],\\n                         applied_nav={key: mark[key] for key in fields})\\n        read = cache.get(\\\"fci_nav_reads\\\", {}).get(symbol) or {}\\n        diag = read.get(\\\"normalization_diagnostic\\\") or {}\\n        value[\\\"read_receipt\\\"] = {key: read.get(key) for key in (\\n            \\\"stage\\\", \\\"state\\\", \\\"reason\\\", \\\"attempted_at\\\", \\\"requested_valuation_date\\\", \\\"normalization_policy\\\",\\n            \\\"response_sha256\\\", \\\"retry_policy\\\", \\\"scope\\\")}\\n        if diag:\\n            value[\\\"normalization_diagnostic\\\"] = diag\\n        value[\\\"asset_observed_at\\\"] = (cache.get(\\\"fci_asset_references\\\", {}).get(symbol) or {}).get(\\\"observed_at\\\")\\n        funds[symbol] = value\\n    check = paper_admission_check(now=now)\\n    print(json.dumps({\\\"funds\\\": funds, \\\"observed_at_utc\\\": now.isoformat(), \\\"real_orders_sent\\\": 0,\\n                      \\\"admission_reason\\\": check.reason, \\\"admission\\\": check.allowed,\\n                      \\\"mode\\\": runtime[\\\"mode\\\"], \\\"session_state\\\": runtime.get(\\\"session_state\\\")},\\n                     sort_keys=True, allow_nan=False))\\n\", \"FCI_SOURCE_PROBE\", \"exec\"))\nexcept Exception as error:\n    frame = traceback.extract_tb(error.__traceback__)[-1]\n    print(json.dumps({\"probe_error\": type(error).__name__, \"exception_location\": frame.name, \"exception_line\": frame.lineno}))\n"


def health_receipts():
    from datetime import datetime, timezone
    import subprocess

    unit = "porota-iol-oauth-health-rc6.service"
    selectors = (["-u", unit], ["--user-unit", unit])
    output = []
    log_readable = False
    for selector in selectors:
        run = subprocess.run(["/usr/bin/journalctl", "--no-pager", "--quiet",
            "--since", "2026-12-12 02:35:00 UTC", "-n", "160", "-o", "json", *selector],
            capture_output=True, check=False, timeout=5)
        if run.returncode != 0 or len(run.stdout) > 1024*1024:
            continue
        log_readable = True
        for line in run.stdout.splitlines():
            try:
                entry = json.loads(line)
                data = json.loads(entry.get("MESSAGE", ""))
                if (data.get("schema") != "porota.rootless.job.v1"
                        or data.get("unit") != unit or data.get("source_sha") != SOURCE):
                    continue
                time = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"])/1000000, timezone.utc)
                result = next((x for x in data.get("commands", []) if isinstance(x, dict) and "result" in x), {})
                code = result.get("result")
                if not isinstance(code, str) or not re.fullmatch("(?:AUTHENTICATED|IOL_[A-Z_0-9]{1,90})", code):
                    code = None
                status = result.get("http_status")
                if type(status) is not int or not 100 <= status <= 599:
                    status = None
                fund = data.get("fci_pending_nav")
                fund_state = "NO_COLLECTION_REPORTED"
                if isinstance(fund, dict):
                    observed = fund.get("state")
                    fund_state = observed if isinstance(observed, str) and re.fullmatch("[A-Z_]{1,50}", observed) else "COLLECTION_REPORTED"
                fund_reason = fund.get("reason") if isinstance(fund, dict) else None
                if not isinstance(fund_reason, str) or not re.fullmatch("[A-Z_0-9]{1,100}", fund_reason):
                    fund_reason = None
                wire_calls = fund.get("wire_calls") if isinstance(fund, dict) else None
                if type(wire_calls) is not int or not 0 <= wire_calls <= 100:
                    wire_calls = None
                output.append({"at_utc": time.isoformat(), "auth_result": code, "http_status": status,
                               "fund_state": fund_state, "fund_reason": fund_reason, "fund_wire_calls": wire_calls})
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        if output:
            break
    state = "OBSERVED" if output else ("NO_MATCHING_RECORDS" if log_readable else "JOURNAL_UNREADABLE")
    return {"state": state, "records": output[-10:]}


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
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",exit_continuity=carried if check_continuity else None, iol_health=health_receipts())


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
