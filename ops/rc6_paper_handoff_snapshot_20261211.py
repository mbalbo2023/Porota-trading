"""Check the installed PAPER book and admission without publishing its ledger."""
import ast
import json
import os
from pathlib import Path
import sys

from scripts.porota_actions_host import connection, ssh_run

SOURCE = "e76eccf3358f1bb9571b67d8c5a26e1f4be4f1c5"
DEPLOYMENT = "414019275d7028f058efcc4fde6630f09f70a5bb"
TREE = "b79c3d2762c137e2c17b20c61d9decaa494b84fb"
PROBE = r'''
from datetime import datetime, timezone
import json, os, re, sys, time
from cg_paper_workspace import database_path
from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ, byma_paper_spot_phase
from rc6_paper_admission_gate import paper_admission_check
from rc6_trader_dashboard.projection import Projection, Store, utc_clock
from scripts.porota_rootless_host import Hold, pending_native_fund_handoff
from scripts.rc6_paper_deploy_preflight import EXPOSURES

assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA")) == tuple(sys.argv[1:3])
now=datetime.now(timezone.utc)
local=now.astimezone(TZ)

def code(value):
    return value if isinstance(value,str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}",value) else None

with Store(database_path(),now=now) as store:
    connection=store.connection
    assert connection is not None and connection.execute("PRAGMA query_only").fetchone()[0] == 1
    stop=time.monotonic()+5
    connection.set_progress_handler(lambda: int(time.monotonic()>stop),10000)
    p=Projection(store)
    runtime=p.runtime
    assert runtime["mode"]=="PRODUCTION_PAPER" and type(runtime["real_orders_sent"]) is int and runtime["real_orders_sent"]==0
    exposures={}
    for family,table,active in EXPOSURES:
        rows=store.query(f"SELECT COUNT(*) n FROM {table} WHERE status=?",(active,))
        exposures[family]=rows[0]["n"] if len(rows)==1 else None
    funds=store.query("""SELECT state,COUNT(*) n,MIN(updated_at) since,MAX(updated_at) latest
        FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED' GROUP BY state""")
    fci={code(r["state"]):dict(n=r["n"],earliest_update=utc_clock(r["since"]),latest_update=utc_clock(r["latest"]))
         for r in funds if code(r["state"])}
    assert len(fci)==len(funds)
    fci_total=sum(r["n"] for r in funds)
    fund_check={"status":"NO_LIABILITIES" if fci_total==0 else "NO_VERIFICADO"}
    if fci_total:
        try:
            count=pending_native_fund_handoff(connection,now)
            fund_check={"status":"ELIGIBLE_BY_NATIVE_GUARD","verified_count":count}
        except Hold as error:
            fund_check={"status":"BLOQUEADO","cause":code(str(error)) or "NATIVE_FUND_HANDOFF_UNVERIFIED"}
    receipt=paper_admission_check(now=now)
    out=dict(state="VALIDADO_RUNTIME",at_utc=now.isoformat(),at_art=local.isoformat(),
             mode=runtime["mode"],real_orders_sent=runtime["real_orders_sent"],orders_guard="BLOCKED",
             runtime_session=code(runtime.get("session_state")),process_state=code(runtime.get("process_state")),
             heartbeat=utc_clock(runtime.get("heartbeat_at")),market_phase=byma_paper_spot_phase(now),
             calendar_regular_close_art=BYMA_PAPER_SPOT.regular_close.isoformat(),
             open=exposures,fci_count=fci_total,fci_by_state=fci,fci_native_guard=fund_check,
             admission={"allowed":receipt.allowed,"cause":code(receipt.reason),"kind":code(receipt.source),
                        "receipt_at_utc":utc_clock(receipt.receipt_at),"t10_state":code(receipt.t10_state)},
             errors=len(store.errors))
    assert not store.errors
print(json.dumps(out,allow_nan=False))
'''


def host_source():
    tree = ast.parse(Path("ops/rc6_dashboard_wheel_audit_20261211.py").read_text())
    return next(ast.literal_eval(node.value) for node in tree.body
                if isinstance(node, ast.Assign) and any(isinstance(k, ast.Name) and k.id=="HOST_SOURCE" for k in node.targets))


def main():
    payload={"state":"NO_VERIFICADO","reason":"AUTHENTICATED_SOURCE_READ_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh, _, _):
            result=ssh_run(ssh,["/usr/bin/python3","-I","-B","-c",host_source(),SOURCE,DEPLOYMENT,TREE],
                           data=PROBE.encode(),timeout=32)
        if result.returncode==0 and len(result.stdout)<=20000:
            payload=json.loads(result.stdout)
            payload.update(source_sha=SOURCE,deployment_sha=DEPLOYMENT,source_tree=TREE,read_only=True)
        elif result.stderr:
            kind=result.stderr.strip().splitlines()[-1].split(b":",1)[0].decode(errors="ignore")
            payload["reason"]={"AssertionError":"SOURCE_ATTESTATION_MISMATCH","AttributeError":"SOURCE_ATTRIBUTE_UNAVAILABLE",
                               "TypeError":"SOURCE_TYPE_UNVERIFIED","KeyError":"SOURCE_FIELD_UNAVAILABLE",
                               "ValueError":"SOURCE_DATA_UNAVAILABLE","ModuleNotFoundError":"SOURCE_IMPORT_FAILED"}.get(kind,payload["reason"])
    except (OSError,ValueError):
        pass
    Path(sys.argv[1]).write_text(json.dumps(payload, ensure_ascii=False, indent=2)+"\n")
    return 0 if payload.get("state")=="VALIDADO_RUNTIME" else 1


if __name__=="__main__":
    raise SystemExit(main())
