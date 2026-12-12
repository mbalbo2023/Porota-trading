"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = "import json, traceback\ntry:\n    exec(compile(\"import json, os, sys\\nfrom datetime import datetime, timezone\\nfrom cg_paper_workspace import database_path\\nfrom iol_rest_readonly_rc6 import IOLRestError\\nfrom rc6_iol_market_gateway import IOLGatewayReferenceClient\\nfrom rc6_trader_dashboard.projection import Projection, Store\\n\\nassert (os.getenv(\\\"POROTA_BUILD_SHA\\\"), os.getenv(\\\"POROTA_CANDIDATE_TREE_SHA\\\"),\\n        os.getenv(\\\"POROTA_RC6_MARKET_PROVIDER\\\")) == (*sys.argv[1:3], \\\"IOL_REST\\\")\\ndb = database_path()\\nnow = datetime.now(timezone.utc)\\nwith Store(db, now=now) as store:\\n    assert store.connection.execute(\\\"PRAGMA query_only\\\").fetchone()[0] == 1\\n    runtime = Projection(store).runtime\\n    assert runtime[\\\"mode\\\"] == \\\"PRODUCTION_PAPER\\\" and runtime[\\\"real_orders_sent\\\"] == 0\\n\\nreader = IOLGatewayReferenceClient(str(db), consumer=\\\"collector\\\", allow_renew=False)\\nreadings = {}\\nfor ticker in (\\\"IOLCAMA\\\", \\\"IOLPORA\\\"):\\n    args = {\\\"symbol\\\": ticker, \\\"market\\\": \\\"BCBA\\\"}\\n    output = {}\\n    try:\\n        asset = reader.call(\\\"get_fci_asset_info\\\", args)\\n        assert (asset.get(\\\"symbol\\\"), asset.get(\\\"market\\\"), asset.get(\\\"currency\\\"), asset.get(\\\"type\\\")) == (\\n            ticker, \\\"BCBA\\\", \\\"ARS\\\", \\\"FCI\\\")\\n        history = reader.call(\\\"get_fci_daily_closes\\\", {**args, \\\"valuation_date\\\": \\\"2026-12-11\\\"})\\n        output.update(state=history[\\\"last_read_state\\\"], marks=history[\\\"marks\\\"],\\n                      last_read_at=history[\\\"last_read_at\\\"], response_sha256=history[\\\"last_response_sha256\\\"])\\n    except IOLRestError as error:\\n        output.update(state=\\\"REJECTED\\\", reason=str(error), http_status=error.status_code,\\n                      normalization_diagnostic=error.normalization_diagnostic)\\n    readings[ticker] = output\\nassert type(reader.calls_total) is int and reader.calls_total <= 4 and reader.calls_oauth == 0\\nprint(json.dumps({\\\"funds\\\": readings, \\\"observed_at_utc\\\": datetime.now(timezone.utc).isoformat(),\\n                  \\\"real_orders_sent\\\": 0, \\\"mode\\\": runtime[\\\"mode\\\"], \\\"wire_calls\\\": reader.calls_total},\\n                 sort_keys=True, allow_nan=False))\\n\", \"FCI_SOURCE_PROBE\", \"exec\"))\nexcept Exception as error:\n    frame = traceback.extract_tb(error.__traceback__)[-1]\n    print(json.dumps({\"probe_error\": type(error).__name__, \"exception_location\": frame.name, \"exception_line\": frame.lineno}))\n"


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
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=payload['wire_calls'],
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
