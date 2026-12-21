"""Same-key product reason version witness. Raw keys/values never enter output."""
import hashlib
import json
import re
from datetime import datetime

REASON_SOURCE = "Fuente exacta del motivo registrado"
REASON_DIGEST = "Huella del motivo registrado (v1)"
GATE_STATE = "Estado de versión del motivo de evaluación factual"
GATE_ID = "ID de versión de evaluación factual al corte"
GATE_AT = "Reloj de evaluación factual al corte (UTC en recibo)"
NATIVE = "paper_decisions"
GATE = "trade_gate_evaluations"
SCHEMA = "rc6.dashboard.decision-reason.v1"
VERSION_STATES = {
    "VERSION_AL_CORTE", "VERSION_SIN_ACREDITAR", "IDENTIDAD_DE_EVALUACION_EN_CONFLICTO",
    "ESQUEMA_DE_EVALUACION_SIN_ACREDITAR", "SIN_EVALUACION_DE_ENTRADA_AL_CORTE",
    "SIN_RECIBO_DE_EVALUACION_AL_CORTE",
}
MISSING_GATE = {"SIN_EVALUACION_DE_ENTRADA_AL_CORTE", "SIN_RECIBO_DE_EVALUACION_AL_CORTE"}
VERSION_QUERY = """SELECT d.id,d.decision_key,d.symbol,d.decided_at,d.action,d.reason,
                          g.id,g.symbol,g.evaluated_at,g.reason
                   FROM paper_decisions d LEFT JOIN trade_gate_evaluations g
                   ON g.decision_key=d.decision_key WHERE d.decision_key=? LIMIT 2"""
MATCH = {"MATCH_GATE_VERSION", "MATCH_NATIVE_HOLD", "MATCH_NATIVE_REASON"}
DRIFT = {"GATE_VERSION_DRIFT", "NATIVE_REASON_MATCH_GATE_DRIFT"}


def _one(fields, label, *, optional=False):
    values = [v for k,v in fields if " ".join(k.split()) == label]
    if optional and not values:
        return None
    if len(values) != 1 or not isinstance(values[0], str):
        raise ValueError("REASON_VERSION_FIELD_CARDINALITY")
    return values[0].strip()


def _valid_clock(at):
    if not isinstance(at, str) or len(at) > 100:
        return False
    try:
        return datetime.fromisoformat(at.replace("Z", "+00:00")).utcoffset() is not None
    except (ValueError, AttributeError, OverflowError):
        return False


def extend_visible_clock_mapping(text):
    """Read the exact datetime attribute tied to its own visible label.

    Only augment this audit's in-memory browser extraction. No reopening
    stale dialogs, inferred timezone, or matching on displayed second alone.
    """
    anchor = "        fields: collect('dt,th[data-label]', node => [node.innerText, node.nextElementSibling?.innerText || '']),"
    if text.count(anchor) != 1 or "version_field_clocks:" in text:
        raise ValueError("REASON_VERSION_BROWSER_CONTRACT")
    extra = """        version_field_clocks: collect('dt', node => [node.innerText,
            [...(node.nextElementSibling?.querySelectorAll('time') || [])].filter(visible).map(t=>t.dateTime)]),
"""
    return text.replace(anchor, anchor+"\n"+extra, 1)


def observed_reason_versions(item, targets):
    """Mapping is from dialogs actually opened, not a hidden DOM scrape."""
    if not 1 <= len(targets) <= 10:
        raise ValueError("REASON_VERSION_SCOPE")
    dialogs = {}
    for entry in item["dialogs"]:
        if entry["target"] in targets:
            if entry["target"] in dialogs:
                raise ValueError("REASON_VERSION_DUPLICATE_DIALOG")
            dialogs[entry["target"]] = entry["content"]
    results = []
    for target in targets:
        try:
            content = dialogs[target]
            fields = content["fields"]
            source = _one(fields, REASON_SOURCE)
            digest = _one(fields, REASON_DIGEST)
            state = _one(fields, GATE_STATE)
            gate_id = _one(fields, GATE_ID, optional=True)
            raw_clock = [v for k,v in content["version_field_clocks"] if " ".join(k.split()) == GATE_AT]
            if len(raw_clock) > 1 or (raw_clock and len(raw_clock[0]) != 1):
                raise ValueError("REASON_CLOCK_CARDINALITY")
            at = raw_clock[0][0] if raw_clock else None
            if (source not in (NATIVE, GATE) or state not in VERSION_STATES
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                raise ValueError("REASON_VERSION_INVALID")
            if gate_id is not None:
                if not re.fullmatch(r"[1-9][0-9]{0,18}", gate_id) or not _valid_clock(at):
                    raise ValueError("REASON_GATE_VERSION_INVALID")
                gate_id = int(gate_id)
            elif at is not None:
                raise ValueError("REASON_GATE_CLOCK_WITHOUT_ID")
            if source == GATE and (gate_id is None or state != "VERSION_AL_CORTE"):
                raise ValueError("REASON_GATE_VERSION_NOT_PUBLISHED")
            if state in MISSING_GATE and gate_id is not None:
                raise ValueError("REASON_GATE_UNEXPECTED_VERSION")
            results.append(dict(source=source,digest=digest,state=state,gate_id=gate_id,gate_at=at))
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            results.append(None)
    return results


def _digest(source,key,rowid,clock,reason):
    if type(rowid) is not int or rowid<=0 or not _valid_clock(clock) or not isinstance(reason,str) or not reason:
        return None
    raw=json.dumps([SCHEMA,source,key,rowid,clock,reason],ensure_ascii=False,separators=(",",":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compare_reason_version(key, sql, observed):
    if observed is None:
        return "NO_VERIFICADO_UI_VERSION"
    did,dkey,symbol,decided_at,action,native_reason,gid,gsymbol,gat,gate_reason=sql
    if dkey != key:
        return "NO_VERIFICADO_SQL_IDENTITY"
    if observed["source"] == NATIVE:
        expected = _digest(NATIVE,key,did,decided_at,native_reason)
        if expected is None:
            return "NO_VERIFICADO_SQL_VERSION"
        if observed["digest"] != expected:
            return "EXACT_REASON_MISMATCH"
        # Native version remains independently verifiable after a new gate
        # appears, but don't claim unchanged gate or complete render match.
        if observed["state"] in MISSING_GATE:
            if gid is not None:
                return "NATIVE_REASON_MATCH_GATE_DRIFT"
            return "MATCH_NATIVE_HOLD" if action == "HOLD" else "MATCH_NATIVE_REASON"
        return "NATIVE_MATCH_GATE_UNVERIFIED"
    if gid != observed["gate_id"] or gat != observed["gate_at"]:
        return "GATE_VERSION_DRIFT"
    if symbol != gsymbol:
        return "EXACT_GATE_IDENTITY_MISMATCH"
    expected = _digest(GATE,key,gid,gat,gate_reason)
    if expected is None:
        return "NO_VERIFICADO_SQL_VERSION"
    return "MATCH_GATE_VERSION" if expected == observed["digest"] else "EXACT_REASON_MISMATCH"


def same_key_reason_versions(db,keys,observed):
    """At most ten unique-index probes, same query-only SQLite cut as immutable facts."""
    if not 1<=len(keys)<=10 or len(keys)!=len(set(keys)) or len(observed)!=len(keys):
        raise ValueError("REASON_VERSION_SCOPE")
    if not db.in_transaction or tuple(db.execute("PRAGMA query_only").fetchone())!=(1,):
        raise ValueError("REASON_VERSION_QUERY_ONLY")
    initial=db.total_changes
    results=[]
    for i,(key,version) in enumerate(zip(keys,observed,strict=True),1):
        rows=db.execute(VERSION_QUERY,(key,)).fetchall()
        status=compare_reason_version(key,rows[0],version) if len(rows)==1 else "NO_VERIFICADO_SQL_CARDINALITY"
        results.append({"ordinal":i,"status":status})
    if db.total_changes!=initial or tuple(db.execute("PRAGMA query_only").fetchone())!=(1,):
        raise ValueError("REASON_VERSION_QUERY_MUTATED")
    return results


def summarize_versions(results, expected):
    if (not isinstance(results,list) or not 1<=expected<=10 or len(results)!=expected
            or any(set(r)!={"ordinal","status"} or r["ordinal"]!=i
                   for i,r in enumerate(results,1))):
        raise ValueError("REASON_RESULT_SCOPE")
    allowed=MATCH|DRIFT|{"EXACT_REASON_MISMATCH","EXACT_GATE_IDENTITY_MISMATCH",
                        "NO_VERIFICADO_UI_VERSION","NO_VERIFICADO_SQL_IDENTITY",
                        "NO_VERIFICADO_SQL_VERSION","NO_VERIFICADO_SQL_CARDINALITY",
                        "NATIVE_MATCH_GATE_UNVERIFIED"}
    if any(r["status"] not in allowed for r in results):
        raise ValueError("REASON_RESULT_STATUS")
    counts={s:sum(r["status"]==s for r in results) for s in sorted(allowed)}
    return {"rows":results,"matched":sum(counts[s] for s in MATCH),
            "version_drift":sum(counts[s] for s in DRIFT),
            "exact_mismatch":counts["EXACT_REASON_MISMATCH"]+counts["EXACT_GATE_IDENTITY_MISMATCH"],
            "not_comparable":sum(counts[s] for s in allowed-MATCH-DRIFT-{"EXACT_REASON_MISMATCH","EXACT_GATE_IDENTITY_MISMATCH"}),
            "native_hold_matches":counts["MATCH_NATIVE_HOLD"],
            "native_reason_matches_with_drift":counts["NATIVE_REASON_MATCH_GATE_DRIFT"],
            "complete":all(r["status"] in MATCH for r in results)}
