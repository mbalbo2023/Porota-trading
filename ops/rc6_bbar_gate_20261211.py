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
from html import unescape
import json, os, re, sys, time
from cg_paper_workspace import database_path
from rc6_paper_admission_gate import RUNTIME_V2_RECEIPT, _gate_time, _read_gate, paper_admission_check
from rc6_trader_dashboard.components import Field, value_html
from rc6_trader_dashboard.datasets import artifact
from rc6_trader_dashboard.projection import Projection, Store, utc_clock
from rc6_trader_dashboard.views_system import SCHEDULER_DETAIL

assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA")) == tuple(sys.argv[1:3])
now=datetime.now(timezone.utc)
key=("BBAR","ACCIONES","BYMA","ARS","A-24HS")
at="2026-12-11T18:47:15Z"
conditions="symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?"

def label(value):
    return value if isinstance(value,str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_./:-]{0,110}",value) else None

def snap(row):
    return dict(source=label(row.get("source")),provider=label(row.get("metadata_source")),
                opening_block_reason=label(row.get("opening_block_reason")),kind=label(row.get("last_kind")),
                book_at=utc_clock(row.get("book_at")),trade_at=utc_clock(row.get("trade_at")),observed_at=utc_clock(row.get("observed_at")),
                trade_receipt_present=bool(row.get("trade_receipt_bytes")))

def scheduler_blank(store):
    columns=(Field("unit","Unidad / job"),Field("state","Estado","status"),Field("freshness","Vigencia de la captura","status"),
             Field("next_run","Próximo disparo","time"),Field("last_run","Último disparo","time"))
    out=[]
    for offset in (0,20):
        page=artifact(Projection(store,{"offset":str(offset)}),"scheduler")
        blanks=[]
        for row in page.rows:
            shown=tuple(f for f in SCHEDULER_DETAIL if row.get(f.key) not in (None, "") or row.get(f.key+"_reason"))
            for field in (*columns,*shown):
                rendered=unescape(re.sub(r"<[^>]+>","",value_html(row,field))).strip()
                if rendered.lower() in {"","null","undefined","infinity","nan"}:
                    blanks.append(dict(unit=label(row.get("unit")),field=field.label,literal=rendered.lower() or "EMPTY"))
        out.append(dict(offset=offset,captured=utc_clock(page.as_of),state=page.state,blanks=blanks))
    return out

def gate():
    result=paper_admission_check(now=now)
    out=dict(allowed=result.allowed,reason=label(result.reason),receipt_kind=label(result.source),
             receipt_at=utc_clock(result.receipt_at),t10_state=label(result.t10_state))
    try:
        item,_=_read_gate(RUNTIME_V2_RECEIPT,root_owned=True)
        out.update(t10_recorded_at=utc_clock(_gate_time(item,now)),t10_recorded_state=label(item.get("decision")),
                   t10_source_sha_matches=item.get("candidate_sha")==sys.argv[1])
    except (OSError, TypeError, KeyError, ValueError):
        out["t10_recorded_at"]=None
    return out

def ae38(store):
    try:
        from rc6_fixed_income_paper_model import reference_snapshot
        snapshot=reference_snapshot(store)
    except (ImportError, ValueError):
        return {"status":"REFERENCE_UNAVAILABLE"}
    key=("AE38","BONOS","BYMA","ARS","A-24HS")
    rows=[row for row in snapshot.get("records", ()) if isinstance(row,dict) and
          tuple(row.get(k) for k in ("ticker","instrument_type","market","currency","settlement"))==key]
    result=dict(snapshot_at=utc_clock(snapshot.get("refreshed_at")),transport=label(snapshot.get("source")),
                fixed_income_state=label((snapshot.get("section_states") or {}).get("fixed_income")),
                fixed_income_at=utc_clock((snapshot.get("section_observed_at") or {}).get("fixed_income")),
                matching_records=len(rows),exact_rows=[])
    for row in rows[:3]:
        a=row.get("fixed_income_analytics") or {}
        flow=a.get("flows") or {}
        maturity=a.get("maturity_date")
        asset_units=str(row.get("units_per_lot") or "")
        vals=flow.get("value")
        result["exact_rows"].append(dict(observed_at=utc_clock(row.get("observed_at")),transport=label(row.get("transport")),
            status=label(a.get("provider_flow_status")),reason=label(a.get("provider_flow_reason")),
            received=utc_clock(a.get("provider_flow_received_at")),
            maturity=maturity if isinstance(maturity,str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}",maturity) else None,
            payment_currency=label(a.get("provider_payment_currency")),simulation_payment_currency=label(a.get("simulation_payment_currency")),
            analytics=label(a.get("analytics_symbol")),simulation=label(a.get("simulation_symbol")),
            lot=asset_units if re.fullmatch(r"[0-9.]{1,12}",asset_units) else None,
            flows=len(vals) if isinstance(vals,list) else None,
            both_calculation_clocks=bool(utc_clock(flow.get("analytics_calculated_at")) and utc_clock(flow.get("simulation_calculated_at"))),
            currency=label(flow.get("payment_currency"))))
    return result

with Store(database_path(),now=now) as store:
    assert store.connection is not None and store.connection.execute("PRAGMA query_only").fetchone()[0] == 1
    stop=time.monotonic()+5
    store.connection.set_progress_handler(lambda: int(time.monotonic()>stop),10000)
    runtime=Projection(store).runtime
    assert runtime.get("mode")=="PRODUCTION_PAPER" and type(runtime.get("real_orders_sent")) is int
    schema=store.columns("market_snapshots")
    known=("source","metadata_source","opening_block_reason","last_kind","observed_at","book_at","trade_at")
    assert set(known)<=schema
    cols=",".join(known)+(",length(iol_trade_evidence) trade_receipt_bytes" if "iol_trade_evidence" in schema else "")
    same_second=store.query(f"""SELECT {cols} FROM market_snapshots WHERE {conditions}
            AND julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?,'+1 second')
            ORDER BY id DESC LIMIT 6""",(*key,at,at))
    prior=store.query(f"""SELECT {cols} FROM market_snapshots WHERE {conditions}
            AND metadata_source='IOL_REST' AND last_kind='TRADE'
            AND COALESCE(opening_block_reason,'')<>'IOL_EXIT_OBSERVATION_ONLY'
            AND julianday(observed_at)<julianday(?,'+1 second') ORDER BY id DESC LIMIT 3""",(*key,at))
    store.connection.set_progress_handler(None,0)
    out=dict(state="VALIDADO_RUNTIME",at=now.isoformat(),mode=runtime["mode"],real_orders_sent=runtime["real_orders_sent"],
       orders_guard="BLOCKED",identity=key,received_at_column="received_at" in schema,
       same_second=[snap(r) for r in same_second],previous_scanner=[snap(r) for r in prior],errors=len(store.errors),
       paper_gate=gate(),scheduler_cells=scheduler_blank(store),ae38=ae38(store))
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
