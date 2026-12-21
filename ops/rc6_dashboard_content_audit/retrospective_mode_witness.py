"""Offhost artifact scope + bounded RO mode evidence; aggregate output only."""
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import zipfile
from zoneinfo import ZoneInfo

ZIP_SHA="57adf1918630382ebff7beee8d3b0ce2638adb40f0f139811a02097909329400"
RELEASE="988225493b3f8034341e43f56efb9892cb4796ae"
REPORT_PATH="reports/rc6_paper_retrospective_latest.json"
MODE={"BINDING","SHADOW"}
EQUITY={"ACCIONES","CEDEARS","ETFS"}
ART=ZoneInfo("America/Argentina/Buenos_Aires")
MAX_RECEIPT=262144
GATE_FIELDS=("id","decision_key","evaluated_at","technical_gate","ai_gate","patrimonial_gate","final_result")
POSITION_FIELDS=("paper_id","source","strategy_version","symbol","asset_class","market","currency","settlement","status","opened_at","closed_at")
IDENTITY_FIELDS=("symbol","asset_class","market","currency","settlement")

# The gate's paper_id is not indexed in the source. Constrain both the
# position PK and unique gate key; paper_id equality verifies the exact join.
JOIN_QUERY="""SELECT p.paper_id,p.source,p.strategy_version,p.symbol,p.asset_class,p.market,
    p.currency,p.settlement,p.status,p.opened_at,p.closed_at,
    g.id AS gate_id,g.decision_key,g.evaluated_at,g.technical_gate,g.ai_gate,
    g.patrimonial_gate,g.final_result,g.paper_id AS gate_paper_id,g.symbol AS gate_symbol,
    CASE WHEN length(CAST(g.detail_json AS BLOB))<=? THEN g.detail_json END AS detail_json
    FROM paper_positions p LEFT JOIN trade_gate_evaluations g
      ON g.decision_key=? AND g.paper_id=p.paper_id WHERE p.paper_id=? LIMIT 2"""
RECEIPT_QUERY="""SELECT decision_key,captured_at,schema_version,payload_sha256,
    CASE WHEN length(CAST(payload_json AS BLOB))<=? THEN payload_json END AS payload_json
    FROM decision_evidence_snapshots WHERE decision_key=? LIMIT 2"""

def _clock(raw):
    if not isinstance(raw,str):
        raise ValueError("CLOCK")
    stamp=datetime.fromisoformat(raw.replace("Z","+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("CLOCK")
    return stamp

def _art_date(raw):
    return _clock(raw).astimezone(ART).date().isoformat()

def _obj(raw):
    if not isinstance(raw,str) or len(raw.encode("utf-8"))>MAX_RECEIPT:
        return {}
    try:
        body=json.loads(raw)
    except (ValueError,TypeError,RecursionError):
        return {}
    return body if isinstance(body,dict) else {}

def load_targets(zip_path):
    """Strict artifact digest and exact nine-row cut; return PRIVATE in-memory scope."""
    with Path(zip_path).open("rb") as f:
        digest=hashlib.sha256()
        for chunk in iter(lambda:f.read(65536),b""):
            digest.update(chunk)
    if digest.hexdigest()!=ZIP_SHA:
        raise ValueError("ARTIFACT_DIGEST")
    with zipfile.ZipFile(zip_path) as archive:
        info=archive.getinfo(REPORT_PATH)
        if info.file_size>2*1024*1024:
            raise ValueError("ARTIFACT_BOUND")
        report=json.loads(archive.read(info))
    if (report.get("schema")!="rc6.paper-retrospective.v1" or report.get("release_sha")!=RELEASE
            or report.get("state")!="COMPLETE" or report["safety"]["mode"]!="PRODUCTION_PAPER"
            or report["safety"]["native_real_orders_sent"]!=0):
        raise ValueError("ARTIFACT_SCOPE")
    roster=sorted(r["session_date_art"] for r in report["roster"])[-20:]
    if len(set(roster))!=20 or roster[0]!="2026-11-02" or roster[-1]!="2026-12-21":
        raise ValueError("ROSTER_CUT")
    targets=[]
    for row in report["operations"]:
        entry=row["entry_assessment"]
        if (row.get("status")!="CLOSED" or not row.get("closed_at")
                or _art_date(row["closed_at"]) not in roster or row["asset_class"] not in EQUITY
                or entry.get("economic_correctness")!="RECORDED_GATE_FAILED"):
            continue
        if (entry.get("state")!="RECORDED_ATOMIC_ADMISSION" or entry.get("gate_receipts_truncated")
                or entry.get("recorded_economics",{}).get("passed") is not False
                or len(entry.get("gate_receipts",[]))!=1):
            raise ValueError("HISTORICAL_SCOPE")
        gate=entry["gate_receipts"][0]
        if (gate["final_result"]!="OPENED_SIMULATED" or
                entry["atomic_admission_key"]!="PAPER_ADMISSION:"+gate["decision_key"]
                or not re.fullmatch(r"[a-f0-9]{64}",entry["atomic_admission_sha256"])):
            raise ValueError("HISTORICAL_LINK")
        target={k:row[k] for k in POSITION_FIELDS}
        target.update(gate={k:gate[k] for k in GATE_FIELDS},
                      atomic_key=entry["atomic_admission_key"],atomic_sha=entry["atomic_admission_sha256"],
                      captured_at=entry["captured_at"],admission_at=entry["admission_at"],report_cut=report["known_at"])
        targets.append(target)
    if (len(targets)!=9 or len({x["paper_id"] for x in targets})!=9 or
            len({x["gate"]["decision_key"] for x in targets})!=9
            or Counter(x["asset_class"] for x in targets)!={"ACCIONES":5,"CEDEARS":4}):
        raise ValueError("EXACT_TARGET_CENSUS")
    return targets

def _indexed(db,query,params):
    plan=db.execute("EXPLAIN QUERY PLAN "+query,params).fetchall()
    if not plan or any("SEARCH" not in str(row[3]).upper() or "SCAN" in str(row[3]).upper() for row in plan):
        raise ValueError("UNINDEXED_SOURCE_PROBE")

def _gate_mode(joined,target):
    gate=target["gate"]
    if joined["gate_id"] is None:
        return "GATE_MISSING_OR_LINK_CHANGED",None
    if joined["gate_id"]!=gate["id"] or joined["evaluated_at"]!=gate["evaluated_at"]:
        return "GATE_VERSION_DRIFT",None
    if (joined["decision_key"]!=gate["decision_key"] or joined["gate_paper_id"]!=target["paper_id"]
            or joined["gate_symbol"]!=target["symbol"]
            or any(joined[k]!=gate[k] for k in ("technical_gate","ai_gate","patrimonial_gate","final_result"))):
        return "GATE_IDENTITY_CONFLICT",None
    detail=_obj(joined["detail_json"])
    econ=detail.get("economics")
    if not isinstance(econ,dict) or econ.get("passed") is not False:
        return "GATE_OUTCOME_NOT_MATCHED",None
    mode=detail.get("economics_mode")
    return ("GATE_MODE_MATCHED",mode) if isinstance(mode,str) and mode in MODE else ("GATE_MODE_MISSING",None)

def _atomic_mode(receipt,target):
    if receipt is None or receipt["payload_json"] is None:
        return "ATOMIC_RECEIPT_UNAVAILABLE",None
    raw=receipt["payload_json"]
    if (not isinstance(raw,str) or receipt["decision_key"]!=target["atomic_key"]
            or receipt["schema_version"]!="rc6.decision-inputs.v1"
            or receipt["payload_sha256"]!=target["atomic_sha"]
            or hashlib.sha256(raw.encode("utf-8")).hexdigest()!=target["atomic_sha"]):
        return "ATOMIC_DIGEST_MISMATCH",None
    body=_obj(raw)
    try:
        if (body["schema"]!="rc6.decision-inputs.v1" or body["capture_phase"]!="ATOMIC_PAPER_ADMISSION"
                or body["decision_key"]!=target["atomic_key"]
                or body["native_decision_key"]!=target["gate"]["decision_key"]
                or body["decision"]["paper_id"]!=target["paper_id"]
                or body["decision"]["final_result"]!="OPENED_SIMULATED"
                or body["runtime"]["source"]!=target["source"]
                or body["runtime"]["execution_mode"]!="PRODUCTION_PAPER_SIMULATED"
                or body["runtime"]["real_money_authorized"] is not False
                or body.get("entry_fill_committed_at") is not None
                or body["runtime"].get("entry_fill_committed_at") is not None
                or _clock(body["entry_fill_recorded_at"])!=_clock(body["captured_at"])
                or any(body.get(field) is not None and _clock(body[field])>_clock(body["captured_at"])
                       for field in ("signal_at","decision_at","intent_at"))
                or _clock(body["captured_at"])!=_clock(receipt["captured_at"])
                or _clock(body["captured_at"])!=_clock(target["captured_at"])
                or _clock(body["admission_at"])!=_clock(target["admission_at"])
                or _clock(body["admission_at"])!=_clock(target["opened_at"])
                or not _clock(body["admission_at"])<=_clock(body["captured_at"])<=_clock(target["report_cut"])
                or any(body["quote_used"][k]!=target[k] for k in IDENTITY_FIELDS)):
            return "ATOMIC_IDENTITY_CONFLICT",None
        inputs=body["inputs_used"]
        if not isinstance(inputs,dict):
            return "ATOMIC_MODE_MISSING",None
        mode=inputs.get("economics_mode")
        if not isinstance(mode,str) or mode not in MODE:
            return "ATOMIC_MODE_MISSING",None
        recorded=inputs.get("economics")
        if isinstance(recorded,dict) and recorded.get("passed") is True:
            return "ATOMIC_OUTCOME_CONFLICT",mode
        return "ATOMIC_MODE_MATCHED",mode
    except (KeyError,ValueError,TypeError,AttributeError,OverflowError):
        return "ATOMIC_IDENTITY_CONFLICT",None

def read_modes(db,targets):
    """At most nine paired indexed probes; returns only aggregate enum counts."""
    if not 1<=len(targets)<=9 or len({t["paper_id"] for t in targets})!=len(targets):
        raise ValueError("SCOPE_BOUND")
    if not db.in_transaction or tuple(db.execute("PRAGMA query_only").fetchone())!=(1,):
        raise ValueError("QUERY_ONLY_REQUIRED")
    paper=db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
    if paper is None or tuple(paper)!=("PRODUCTION_PAPER",0):
        raise ValueError("PAPER_ZERO_REQUIRED")
    from sqlite3 import Row
    original_factory=db.row_factory
    initial=db.total_changes
    statuses=Counter(); sources=Counter(); mode_counts=Counter(); by_fam=Counter(); gate_statuses=Counter(); atomic_statuses=Counter()
    try:
        db.row_factory=Row
        first=targets[0]
        _indexed(db,JOIN_QUERY,(MAX_RECEIPT,first["gate"]["decision_key"],first["paper_id"]))
        _indexed(db,RECEIPT_QUERY,(MAX_RECEIPT,first["atomic_key"]))
        for t in targets:
            joined=db.execute(JOIN_QUERY,(MAX_RECEIPT,t["gate"]["decision_key"],t["paper_id"])).fetchall()
            if len(joined)!=1 or any(joined[0][k]!=t[k] for k in POSITION_FIELDS):
                statuses["POSITION_NOT_MATCHED"]+=1
                mode_counts["NO_VERIFICADO"]+=1
                by_fam[(t["asset_class"],"NO_VERIFICADO")]+=1
                continue
            gate_state,gate_mode=_gate_mode(joined[0],t)
            receipts=db.execute(RECEIPT_QUERY,(MAX_RECEIPT,t["atomic_key"])).fetchall()
            atomic_state,atomic_mode=_atomic_mode(receipts[0] if len(receipts)==1 else None,t)
            gate_statuses[gate_state]+=1; atomic_statuses[atomic_state]+=1
            mode=None; evidence=None
            if ((gate_mode and atomic_mode and gate_mode!=atomic_mode)
                    or atomic_state=="ATOMIC_OUTCOME_CONFLICT"
                    or gate_state in {"GATE_IDENTITY_CONFLICT","GATE_OUTCOME_NOT_MATCHED"}):
                state="RECEIPT_CONFLICT"
            elif atomic_state=="ATOMIC_MODE_MATCHED":
                mode=atomic_mode; evidence="ATOMIC_AND_EXACT_GATE" if gate_mode==atomic_mode else "ATOMIC_ONLY"
                state="SHADOW_FAILURE_OBSERVATIONAL" if mode=="SHADOW" else "BINDING_FAILURE_ADMITTED_REVIEW"
            elif atomic_state in {"ATOMIC_DIGEST_MISMATCH","ATOMIC_IDENTITY_CONFLICT"}:
                # Never overwrite an immutable-receipt contradiction using a
                # mutable gate, even when that mutable gate looks plausible.
                state="RECEIPT_CONFLICT"
            elif gate_mode:
                mode=gate_mode; evidence="EXACT_RETAINED_GATE_ONLY"
                state="SHADOW_FAILURE_GATE_ONLY" if mode=="SHADOW" else "BINDING_FAILURE_GATE_ONLY_REVIEW"
            else:
                state="MODE_NO_VERIFICADO"
            statuses[state]+=1
            if evidence:sources[evidence]+=1
            mode_counts[mode or "NO_VERIFICADO"]+=1
            by_fam[(t["asset_class"],mode or "NO_VERIFICADO")]+=1
        if db.total_changes!=initial or tuple(db.execute("PRAGMA query_only").fetchone())!=(1,):
            raise ValueError("QUERY_ONLY_VIOLATION")
        return {"scope_count":len(targets),"mode_counts":dict(mode_counts),"classifications":dict(statuses),
                "mode_evidence_counts":dict(sources),"gate_version_counts":dict(gate_statuses),
                "atomic_receipt_counts":dict(atomic_statuses),
                "family_mode_counts":{f"{family}:{mode}":n for (family,mode),n in by_fam.items()},
                "real_orders_sent":0,"query_only":True}
    finally:
        db.row_factory=original_factory

if __name__=="__main__":
    import sys
    try:
        targets=load_targets(sys.argv[1])
        print(json.dumps({"artifact_sha256":ZIP_SHA,"source_release":RELEASE,"scope_count":len(targets),
                          "family_counts":dict(Counter(t["asset_class"] for t in targets)),
                          "mode_counts":{"NO_VERIFICADO":len(targets)}},sort_keys=True))
    except Exception as exc:
        print(json.dumps({"state":"NO_VERIFICADO","error_type":type(exc).__name__}))
        sys.exit(1)
