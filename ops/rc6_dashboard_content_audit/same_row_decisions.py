"""Off-host prototype for bounded same-key decision evidence; not certification.

No SSH, browser, product write, or transport. Call only inside an already
authenticated query-only transaction with a deadline, passing IDs in memory.
The host adapter must never emit them to logs/artifacts/process arguments.
"""
from datetime import datetime, timezone
import hashlib
import re

QUERY = """SELECT d.id,d.decision_key,d.symbol,d.strategy_version,d.decided_at,
                  d.action,d.source,COALESCE(NULLIF(g.reason,''),d.reason),g.id
           FROM paper_decisions AS d LEFT JOIN trade_gate_evaluations AS g
           ON g.decision_key=d.decision_key WHERE d.decision_key=? LIMIT 2"""
ANCHOR_QUERY = "SELECT decision_key FROM paper_decisions WHERE id<=? ORDER BY id DESC LIMIT 10"
LABEL = "ID de evidencia"
GAPS = ("NO_VERIFICADO", "NO_VERIFICADA", "NOT_EVALUATED", "PENDING_QUANTITY",
        "EXIT_READER_UNAVAILABLE", "SIGNAL_EVENT_SPAN_INSUFFICIENT")


def normalized(value):
    if not isinstance(value,str):
        raise ValueError("DECISION_FIELD_NOT_TEXT")
    return " ".join(value.split())


def key_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def validate_keys(keys):
    if not isinstance(keys,(tuple,list)) or not 1 <= len(keys) <= 10:
        raise ValueError("DECISION_SCOPE_BOUND")
    for key in keys:
        if (not isinstance(key,str) or not 1 <= len(key) <= 512
                or not key.isprintable() or normalized(key)!=key):
            raise ValueError("DECISION_KEY_UNVERIFIED")
    if len(set(keys)) != len(keys):
        raise ValueError("DECISION_DUPLICATE_KEY")
    return tuple(keys)


def visible_keys(item,expected_rows):
    """Only dialogs actually observed by ui.contents, not hidden markup.

    No empty synthetic PASS and no silently skipped controls.
    """
    if not 1 <= len(expected_rows) <= 10:
        raise ValueError("DECISION_SCOPE_BOUND")
    dialogs={}
    for dialog in item["dialogs"]:
        target=dialog["target"]
        if target in expected_rows:
            if target in dialogs:
                raise ValueError("DECISION_DUPLICATE_DIALOG")
            dialogs[target]=dialog["content"]["fields"]
    keys=[]
    for target in expected_rows:
        if target not in dialogs:
            raise ValueError("DECISION_DIALOG_MISSING")
        ids=[v for label,v in dialogs[target] if normalized(label)==LABEL]
        if len(ids)!=1:
            raise ValueError("DECISION_ID_UNVERIFIED")
        keys.append(ids[0])
    return validate_keys(keys)


def same_rows(db,keys,now):
    """Unique index equality lookups; max ten keys, never scan/hash whole DB.

    Keep raw IDs and gate versions inside process RAM. Existing comparator
    accepts the same hashed fact schema; it tests UI reason against the
    currently observed (mutable) gate, not a historical gate-at-render proof.
    """
    keys=validate_keys(keys)
    if not db.in_transaction or db.execute("PRAGMA query_only").fetchone() != (1,):
        raise ValueError("DECISION_SQL_NOT_QUERY_ONLY")
    initial_changes=db.total_changes
    facts=[]
    row_order=[]
    for key in keys:
        rows=db.execute(QUERY,(key,)).fetchall()
        if len(rows)!=1:
            raise ValueError("DECISION_SQL_CARDINALITY")
        row_id,k,sym,version,at,action,origin,reason,gate_id=rows[0]
        if k!=key or type(row_id) is not int or row_id<=0:
            raise ValueError("DECISION_SQL_IDENTITY")
        if gate_id is not None and (type(gate_id) is not int or gate_id<=0):
            raise ValueError("DECISION_GATE_IDENTITY")
        if not all(isinstance(v,str) and 0<len(v)<=512 for v in (sym,version,action,origin)):
            raise ValueError("DECISION_SQL_FIELDS")
        stamp=datetime.fromisoformat(at.replace("Z","+00:00"))
        if stamp.utcoffset() is None or stamp>now:
            raise ValueError("DECISION_SQL_CLOCK")
        reason=(key_hash(reason) if isinstance(reason,str) and 0<len(reason)<=96
                and re.fullmatch(r"[A-Z][A-Z0-9_]+",reason)
                and not any(gap in reason for gap in GAPS) else None)
        facts.append(dict(key=key_hash(k),symbol=key_hash(sym),strategy=key_hash(version),
                    at=stamp.astimezone(timezone.utc).isoformat(),action=action,
                    record_origin=origin,reason=reason))
        row_order.append(row_id)
    if not all(a>b for a,b in zip(row_order,row_order[1:])):
        raise ValueError("DECISION_SQL_ORDER")
    # Prove complete prefix at the observed first-row ID, *not* that this ID
    # was the freshest global head at render time. Later append-only rows
    # are above the anchor and cannot invalidate the prior visible page.
    anchor_keys=tuple(k for (k,) in db.execute(ANCHOR_QUERY,(row_order[0],)))
    if anchor_keys!=keys:
        raise ValueError("DECISION_ANCHORED_PREFIX")
    if db.total_changes != initial_changes or db.execute("PRAGMA query_only").fetchone()!=(1,):
        raise ValueError("DECISION_SQL_MUTATED")
    return facts
