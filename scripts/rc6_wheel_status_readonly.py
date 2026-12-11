"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")
PRODUCT = "414019275d7028f058efcc4fde6630f09f70a5bb"
SOURCE = "e76eccf3358f1bb9571b67d8c5a26e1f4be4f1c5"
TREE = "b79c3d2762c137e2c17b20c61d9decaa494b84fb"

OBSERVER = r'''
from collections import Counter
from datetime import datetime, timezone
import json, os, re, sqlite3, sys
from time import monotonic
from zoneinfo import ZoneInfo
from rc6_paper_admission_gate import paper_admission_check
from rc6_trader_dashboard.projection import Projection, Store, json_object

def code(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_.:-]{1,110}", value) else "NO_VERIFICADO"

def reason(value):
    x = code(value)
    if x != "NO_VERIFICADO":
        return x
    if isinstance(value, str) and value.startswith("Sin capital asignado"):
        return "NO_ALLOCATED_CAPITAL"
    return "MOTIVO_SIN_CODIGO"

def clock(value):
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant.isoformat() if instant.tzinfo else None
    except (AttributeError, TypeError, ValueError):
        return None

def metrics(data, names):
    return {k: data[k] for k in names
            if k in data and type(data[k]) in (int, float, bool)
            and (type(data[k]) is bool or abs(data[k]) < 10**12)}

def bounded(db, sql, params=()):
    end = monotonic() + 0.8
    db.set_progress_handler(lambda: int(monotonic() >= end), 1000)
    try:
        return [dict(row) for row in db.execute(sql, params)]
    except sqlite3.Error:
        return None
    finally:
        db.set_progress_handler(None, 0)

at = datetime.now(timezone.utc)
local = at.astimezone(ZoneInfo("America/Argentina/Buenos_Aires"))
start = local.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
assert (os.environ.get("POROTA_BUILD_SHA"), os.environ.get("POROTA_CANDIDATE_TREE_SHA"),
        os.environ.get("POROTA_RC6_MARKET_PROVIDER")) == (sys.argv[1], sys.argv[2], "IOL_REST")
admission = paper_admission_check(now=at)
payload = dict(observed_at_utc=at.isoformat(), day_art=local.date().isoformat(),
               admission=dict(allowed=admission.allowed, reason=code(admission.reason),
                              source=code(admission.source), t10_state=code(admission.t10_state),
                              receipt_at=admission.receipt_at.isoformat() if admission.receipt_at else None))
with Store("/app/data/paper_v17/observer_v17.db", now=at) as store:
    db = store.connection
    assert db is not None and db.execute("PRAGMA query_only").fetchone()[0] == 1
    p = Projection(store)
    state = p.runtime
    assert state.get("mode")=="PRODUCTION_PAPER"
    assert type(state.get("real_orders_sent")) is int
    payload["observer"] = dict(phase=code(state.get("session_state")), process=code(state.get("process_state")),
                               heartbeat=clock(state.get("heartbeat_at")), last_market_data=clock(state.get("last_market_data_at")),
                               real_orders_sent=state["real_orders_sent"])
    payload["iol"] = {}
    for k in ("IOL_REST_AUTH","IOL_REST_MARKETDATA"):
        row = store.one("api_health", "component=?", (k,))
        payload["iol"][k] = dict(state=code(row.get("state")), at=clock(row.get("checked_at")),
                                 last_success=clock(row.get("last_success_at")))
    payload["iol"]["sample"] = {k: v if k == "data_freshness" else clock(v)
                                 for k,v in p.iol_scanner_sample.items()
                                 if k in {"receipt_clock","provider_clock","book_clock","data_freshness"}}
    payload["ledger"] = {
      "positions": bounded(db, """SELECT asset_class family,
        SUM(status='OPEN') open_now,
        SUM(CASE WHEN julianday(opened_at)>=julianday(?) AND julianday(opened_at)<=julianday(?) THEN 1 ELSE 0 END) opened_today,
        SUM(CASE WHEN status='CLOSED' AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<=julianday(?) THEN 1 ELSE 0 END) closed_today
        FROM paper_positions WHERE source='PRODUCTION_PAPER' GROUP BY asset_class""",
        (start,at.isoformat(),start,at.isoformat())),
      "fills": bounded(db, """SELECT side,COUNT(*) n,MAX(filled_at) last FROM paper_fills
        WHERE source='PRODUCTION_PAPER' AND julianday(filled_at) BETWEEN julianday(?) AND julianday(?) GROUP BY side""",
        (start,at.isoformat())),
      "decisions_tail": bounded(db, """WITH tail AS (SELECT action,reason,decided_at FROM paper_decisions
        WHERE source='PRODUCTION_PAPER' ORDER BY id DESC LIMIT 16000)
        SELECT action,reason,COUNT(*) n FROM tail WHERE julianday(decided_at) BETWEEN julianday(?) AND julianday(?)
        GROUP BY action,reason""",(start,at.isoformat())),
      "decision_tail_size": 16000,
      "gates_tail": bounded(db, """WITH tail AS (SELECT final_result,patrimonial_gate,reason,evaluated_at
        FROM trade_gate_evaluations ORDER BY id DESC LIMIT 4000)
        SELECT final_result,patrimonial_gate,reason,COUNT(*) n FROM tail
        WHERE julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?) GROUP BY 1,2,3""",
        (start,at.isoformat())),
      "cauciones": bounded(db, """SELECT status,COUNT(*) n FROM paper_cauciones WHERE source='PRODUCTION_PAPER'
        AND julianday(opened_at) BETWEEN julianday(?) AND julianday(?) GROUP BY status""",(start,at.isoformat())),
      "fci_transitions": bounded(db, """SELECT to_state,COUNT(*) n FROM paper_family_lifecycle_events WHERE family='FCI'
        AND julianday(occurred_at) BETWEEN julianday(?) AND julianday(?) GROUP BY to_state""",(start,at.isoformat())),
    }
    for key in ("decisions_tail","gates_tail"):
        rows=payload["ledger"][key]
        if rows is not None:
            safe=Counter()
            for row in rows:
                group=tuple(reason(row[k]) if k=="reason" else code(row[k]) for k in row if k!="n")
                safe[group]+=row["n"]
            payload["ledger"][key]={"by_reason":[[*g,n] for g,n in safe.most_common(10)],"rows_in_window":sum(safe.values())}
    payload["workers"] = {}
    for label, table in (("scalping","intraday_scalping_worker_state"),("exit","paper_exit_reader_state"),
                         ("supervisor","paper_supervisor_state"),("cauciones","paper_caucion_cash_sweep_state")):
        row=store.one(table)
        details=json_object(row.get("detail"))
        payload["workers"][label]=dict(state=code(row.get("state")), at=clock(row.get("heartbeat_at")),
                                       reason=code(row.get("code") or details.get("reason")),
                                       **metrics(row,("selected","successful","failed","candidates")),
                                       **metrics(details,("evaluated_count","fresh_count","prioritized_count","with_window_count")))
    fund = bounded(db, """SELECT event_at, CASE WHEN length(detail)<=32768 THEN detail END detail FROM paper_events
                          INDEXED BY idx_shadow_event_type_at_jd
                          WHERE event_type='FCI_PAPER_TICK' ORDER BY julianday(event_at) DESC LIMIT 1""")
    if fund:
        body=json_object(fund[0]["detail"])
        results=body.get("instrument_results")
        payload["fci_worker"]=dict(at=clock(fund[0]["event_at"]),state=code(body.get("state")),
                    reason=code(body.get("code")), verdicts=dict(Counter(code(x.get("code")) for x in results
                             if isinstance(x,dict))) if isinstance(results,list) else {})
    live = p.live_selection
    report = live.get("report") or {}
    measurement = report.get("selection_measurements") or {}
    ars = (measurement.get("by_currency") or {}).get("ARS", {})
    payload["shadow"]=dict(state=code(live.get("state")),reason=code(live.get("reason")),at=clock(report.get("as_of")),
                           ars=metrics(ars,("eligible","tradeable","evaluated","hot","warm","signal_evaluated","signals","exit_priority")))
print(json.dumps(payload, allow_nan=False, sort_keys=True))
'''


def on_host():
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import Identity, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,timeout=20)
        if result.returncode:
            kinds = {"AssertionError", "AttributeError", "ImportError", "KeyError", "ModuleNotFoundError", "TypeError", "OperationalError", "ValueError"}
            error = result.stderr.strip().splitlines()
            kind = error[-1].split(":", 1)[0] if error else ""
            raise ValueError("OBSERVER_READ_" + (kind.upper() if kind in kinds else "UNVERIFIED"))
        if len(result.stdout)>32768:
            raise ValueError("OBSERVER_RECEIPT_OVERSIZE")
        payload=json.loads(result.stdout)
        latest,_=read_release_state(user)
        if current!=latest:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,orders_guard="BLOCKED")


def main():
    from scripts.porota_actions_host import connection, ssh_run
    source=Path(__file__).read_text().split("def main():",1)[0]
    source+='\ntry:\n print(json.dumps(on_host(), allow_nan=False))\nexcept Exception as e:\n reason=str(e)\n print(json.dumps({"state":"NO_VERIFICADO","reason":reason if re.fullmatch("[A-Z_]{3,100}",reason) else type(e).__name__}))\n'
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=35)
        if received.returncode or len(received.stdout)>32768:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    return 0 if receipt.get("state")=="OBSERVED" and receipt.get("read_only") is True else 1


if __name__=="__main__":
    raise SystemExit(main())
