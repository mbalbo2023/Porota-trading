"""Read the exact allowlisted wheel clocks without publishing raw records."""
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
from bs_instrument_contracts import FAMILIES
from cg_paper_workspace import database_path
from rc6_trader_dashboard import paper_evidence
from rc6_trader_dashboard.datasets import artifact
from rc6_trader_dashboard.projection import Projection, Store, json_object, utc_clock

assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA")) == tuple(sys.argv[1:3])
now = datetime.now(timezone.utc)
targets = dict(AAPL="18:43:01", ACN="18:42:59", ADBE="18:42:55", AE38="18:42:54")
families = set(FAMILIES) | {"FCI_LOCAL","CAUCION","ON","ETF","OTRO","UNKNOWN"}
book_key = ("BBAR","ACCIONES","BYMA","ARS","A-24HS")
conditions = "symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?"

def codes(value):
    return re.findall(r"\b[A-Z][A-Z0-9_]{1,90}\b",value)[:4] if isinstance(value,str) else []

def code(value):
    return value if isinstance(value,str) and re.fullmatch("[A-Z][A-Z0-9_]{1,90}",value) else None

def sign(value):
    parsed = paper_evidence.number(value)
    return (1 if parsed>0 else -1 if parsed<0 else 0) if parsed is not None else None

def snap(row):
    return dict(row_source=code(row.get("source")), provider=code(row.get("metadata_source")),
                block=code(row.get("opening_block_reason")), kind=code(row.get("last_kind")),
                book_at=utc_clock(row.get("book_at")), trade_at=utc_clock(row.get("trade_at")),
                received_at=utc_clock(row.get("received_at")), observed_at=utc_clock(row.get("observed_at")),
                trade_receipt_present=bool(row.get("trade_receipt_bytes")))

def decision(store, row):
    gs = store.by_keys("trade_gate_evaluations","decision_key",[row["decision_key"]])
    gate = gs[0] if len(gs)==1 else {}
    native = json_object(row["features_json"])
    gd = json_object(gate.get("detail_json"))
    econ = gd.get("economics") if isinstance(gd.get("economics"),dict) else {}
    retained = paper_evidence.receipts_by_key(store,[row["decision_key"]])
    receipt = paper_evidence.payload(retained.get(row["decision_key"],{}),row["decision_key"])
    inputs = json_object(receipt.get("inputs_used"))
    signal = json_object(inputs.get("observed_signal"))
    trace = json_object(native.get("entry_gate_trace")) or json_object(inputs.get("entry_gate_trace"))
    econ_state = ("PENDING_QUANTITY" if econ.get("quantity_pending") is True else "PASS" if econ.get("passed") is True
                  else "FAIL" if econ.get("passed") is False else code(econ.get("state")) or "NO_VERIFICADO") if econ else (
                  "NOT_EVALUATED" if row["action"]=="HOLD" and not gate else "NO_VERIFICADO")
    return dict(ticker=row["symbol"], at=utc_clock(row["decided_at"]), action=code(row["action"]),
                reason=codes(row["reason"]), first_veto=codes(trace.get("first_veto")), stage=code(trace.get("stage")),
                fact_reason=codes(native.get("reason_code")), gate_receipt=bool(gate),
                technical=code(gate.get("technical_gate")), patrimonial=code(gate.get("patrimonial_gate")),
                observed_signal=code(signal.get("action")), final=code(gate.get("final_result")) or code(row["action"]),
                capture=code(receipt.get("capture_phase")), economics=econ_state,
                economics_reason=codes(econ.get("reason_code")),
                economic_net_reward_sign=sign(econ.get("net_reward_per_unit")), economic_rr_sign=sign(econ.get("net_reward_risk")))

with Store(database_path(),now=now) as s:
    assert s.connection is not None and s.connection.execute("PRAGMA query_only").fetchone()[0] == 1
    stop=time.monotonic()+5
    s.connection.set_progress_handler(lambda: int(time.monotonic()>stop), 10000)
    p=Projection(s)
    state=p.runtime
    assert state.get("mode")=="PRODUCTION_PAPER" and type(state.get("real_orders_sent")) is int
    bb_at="2026-12-11T18:47:15Z"
    columns="source,metadata_source,opening_block_reason,last_kind,observed_at,received_at,book_at,trade_at,length(iol_trade_evidence) trade_receipt_bytes"
    exit_rows=s.query(f"""SELECT {columns} FROM market_snapshots WHERE {conditions}
        AND julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?,'+1 second')
        ORDER BY id DESC LIMIT 6""",(*book_key,bb_at,bb_at))
    scanner_rows=s.query(f"""SELECT {columns} FROM market_snapshots WHERE {conditions}
        AND metadata_source='IOL_REST' AND last_kind='TRADE' AND opening_block_reason<>'IOL_EXIT_OBSERVATION_ONLY'
        AND julianday(observed_at)<julianday(?,'+1 second')
        ORDER BY id DESC LIMIT 3""",(*book_key,bb_at))
    candidates=s.query("""SELECT symbol,decided_at,action,reason,decision_key,
        CASE WHEN length(CAST(features_json AS BLOB))<=65536 THEN features_json END features_json
        FROM paper_decisions WHERE id>MAX(0,(SELECT MAX(id) FROM paper_decisions)-16384)
          AND symbol IN ('AAPL','ACN','ADBE','AE38') AND source='PRODUCTION_PAPER'
          AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?)
        ORDER BY id DESC LIMIT 32""",("2026-12-11T18:42:54Z","2026-12-11T18:43:02Z"))
    exact=[decision(s,row) for row in candidates
           if (stamp:=utc_clock(row["decided_at"])) and stamp[11:19]==targets[row["symbol"]]]
    catalogue=s.query("""SELECT instrument_type family,COUNT(*) total,
        SUM(CASE WHEN UPPER(COALESCE(status,''))='STALE' OR julianday(last_seen_at)<julianday(?,'-14 days')
                 THEN 1 ELSE 0 END) stale,
        SUM(CASE WHEN julianday(last_seen_at) IS NULL OR julianday(last_seen_at)>julianday(?) THEN 1 ELSE 0 END) invalid_clock,
        strftime('%Y-%m-%dT%H:%M:%fZ',MAX(julianday(last_seen_at))) newest,
        strftime('%Y-%m-%dT%H:%M:%fZ',MIN(julianday(last_seen_at))) oldest
        FROM financial_instrument_catalog GROUP BY instrument_type""",(now.isoformat(),now.isoformat()))
    positions=s.query("""SELECT asset_class family,COUNT(*) n FROM paper_positions
        WHERE status='OPEN' GROUP BY asset_class""")
    other={}
    for key,sql in (
        ("cauciones","SELECT COUNT(*) n FROM paper_cauciones WHERE status='OPEN'"),
        ("futuros","SELECT COUNT(*) n FROM paper_future_positions WHERE status='ACTIVE'"),
        ("fci","SELECT COUNT(*) n FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'"),
    ):
        rows=s.query(sql)
        other[key]=rows[0]["n"] if rows else None
    task=artifact(p,"scheduler")
    timers=[dict(unit=row["unit"], status=code(row["state"]), clock=utc_clock(row.get("as_of")),
                 last=utc_clock(row.get("last_run")), next=utc_clock(row.get("next_run"))) for row in task.rows
            if isinstance(row.get("unit"),str) and re.fullmatch("porota-[a-z0-9-]*(?:catalog|readiness|instruments|scheduler)[a-z0-9-]*[.]timer",row["unit"])]
    s.connection.set_progress_handler(None,0)
    result=dict(state="VALIDADO_RUNTIME", received_at=now.isoformat(),mode=state["mode"],
        market=code(state.get("session_state")),real_orders_sent=state["real_orders_sent"],orders_guard="BLOCKED",
        heartbeat=utc_clock(state.get("heartbeat_at")), provider_clock=utc_clock(state.get("last_market_data_at")),
        BBAR=dict(identity=book_key,exact_exit=[snap(row) for row in exit_rows],scanner_before_exit=[snap(row) for row in scanner_rows]),
        decisions=exact,catalog=[r for r in catalogue if r["family"] in families],
        open_spot=[r for r in positions if r["family"] in families], open_other=other,
        scheduler=dict(state=code(task.state),as_of=utc_clock(task.as_of),relevant=timers), query_errors=len(s.errors))
print(json.dumps(result, allow_nan=False))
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
