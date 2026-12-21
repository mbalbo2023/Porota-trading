"""Run the family models on worker inputs and journal their simulated cash.

Each strategy case has its own notional. The journal lives alongside SHADOW
evidence; neither the PAPER broker nor its cash database is a dependency.
"""
from collections import Counter
from contextlib import closing
from decimal import Decimal
import json
import os
import re
import sqlite3

from rc6_dynamic_universe.common import digest, stamp

SCHEMA = "rc6.family-shadow-execution.v1"
FAMILIES = ("FCI", "CAUCIONES", "BONOS", "LETRAS", "OBLIGACIONES")
JOURNAL = "family-execution.sqlite3"
CUT = "family-execution.json.gz"
DISPLAY_PER_FAMILY = 100
# Keep the hot worker envelope bounded. The dashboard can also search
# receipts outside that envelope, pinned to this exact cut and release.
INDEX = "family-execution-index.json.gz"
INDEX_ROWS = 8000
INDEX_BYTES = 3 * 1024**2
KEY = ("family", "instrument", "currency", "reference")
STATES = {"OPEN", "CLOSED", "HOLD", "EVALUATED"}


def _evaluators():
    from . import debt_execution, fund_execution, repo_execution
    return ((("FCI",), fund_execution.evaluate),
            (("CAUCIONES",), repo_execution.evaluate),
            (debt_execution.FAMILIES, debt_execution.evaluate))


def _hold(family, reason, original=None):
    row = original or {}
    return {"family": family, "instrument": row.get("instrument") or family,
            "currency": row.get("currency") or "", "state": "HOLD", "reason": reason,
            "reference": row.get("reference") or reason, "source_at": None}


def _cash(value):
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("SHADOW_NONFINITE_CASH")
    return number


def _validated(row, families, at):
    if not isinstance(row, dict) or row.get("family") not in families:
        raise ValueError("SHADOW_FAMILY_INVALID")
    if (row.get("state") not in STATES or not isinstance(row.get("reason"), str)
            or not row["reason"].strip()):
        raise ValueError("SHADOW_DECISION_INVALID")
    source = row.get("source_at")
    if source is not None and stamp(source) > at:
        raise ValueError("SHADOW_SOURCE_IN_FUTURE")
    if row["state"] not in {"OPEN", "CLOSED"}:
        return row
    if not all(isinstance(row.get(k), str) and row[k].strip() for k in KEY):
        raise ValueError("SHADOW_CASE_IDENTITY_INVALID")
    if source is None or not (row.get("basis") or row.get("execution_basis")):
        raise ValueError("SHADOW_CASE_SOURCE_REQUIRED")
    entry = _cash(row.get("entry_cash"))
    opened = stamp(row["entry_at"])
    if entry <= 0 or opened > at:
        raise ValueError("SHADOW_ENTRY_INVALID")
    if row["state"] == "CLOSED":
        closed = stamp(row["exit_at"])
        proceeds = _cash(row.get("exit_cash"))
        if not opened <= closed <= at or proceeds < 0 or proceeds - entry != _cash(row.get("net_pnl")):
            raise ValueError("SHADOW_SETTLEMENT_NOT_RECONCILED")
    return row


def _record(connection, dataset, row, at):
    key = (dataset, *(row[k] for k in KEY))
    previous = connection.execute(
        "SELECT state,payload FROM family_cases WHERE dataset=? AND family=? "
        "AND instrument=? AND currency=? AND reference=? ORDER BY state", key).fetchall()
    if not previous and row["state"] == "CLOSED" and row.get("basis") != "HISTORICAL_REPLAY":
        return _hold(row["family"], "SHADOW_SETTLEMENT_WITHOUT_OPENING", row)
    for state, payload in previous:
        old = json.loads(payload)
        if stamp(old["exit_at"] if state == "CLOSED" else old["entry_at"]) > at:
            return _hold(row["family"], "SHADOW_JOURNAL_AHEAD_OF_CUT", row)
        if state == "CLOSED" and row["state"] == "OPEN":
            # A strategy can propose the same session/term after settlement.
            # The original lifecycle is complete and cannot be reopened.
            return old
        if (_cash(old["entry_cash"]) != _cash(row["entry_cash"])
                or stamp(old["entry_at"]) != stamp(row["entry_at"])):
            return _hold(row["family"], "SHADOW_OPENING_RECEIPT_CONFLICT", row)
        if state == "CLOSED":
            if row["state"] == "CLOSED" and (
                    _cash(old["exit_cash"]) != _cash(row["exit_cash"])
                    or stamp(old["exit_at"]) != stamp(row["exit_at"])):
                return _hold(row["family"], "SHADOW_SETTLEMENT_RECEIPT_CONFLICT", row)
            return old
    # A later OPEN can describe a new stage (e.g. redemption requested). Keep
    # that state for the family's next evaluation without rebooking the debit.
    payload = json.dumps(row, allow_nan=False, sort_keys=True, separators=(",", ":"))
    connection.execute(
        "INSERT INTO family_cases VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(dataset,family,instrument,currency,reference,state) "
        "DO UPDATE SET payload=excluded.payload WHERE payload<>excluded.payload",
        (*key, row["state"], payload))
    return row


def _open_cases(connection, dataset):
    rows = connection.execute("""
        SELECT opened.payload FROM family_cases AS opened WHERE opened.dataset=?
          AND opened.state='OPEN' AND NOT EXISTS (
            SELECT 1 FROM family_cases AS closed
            WHERE (closed.dataset,closed.family,closed.instrument,closed.currency,closed.reference)
                = (opened.dataset,opened.family,opened.instrument,opened.currency,opened.reference)
              AND closed.state='CLOSED')""", (dataset,))
    return [json.loads(raw) for raw, in rows]


def _fund_realized_cash(connection, dataset, at):
    # SQLite SUM coerces decimal strings to floats. This cash sleeve settles
    # once per investment; sum only its own mature ARS receipts, in Decimal.
    rows = connection.execute("""SELECT json_extract(payload,'$.exit_at'),json_extract(payload,'$.net_pnl')
        FROM family_cases WHERE dataset=? AND family='FCI' AND currency='ARS' AND state='CLOSED'
        AND json_extract(payload,'$.basis')='FORWARD_SHADOW'""", (dataset,))
    return str(sum((_cash(pnl) for settled, pnl in rows if stamp(settled) <= at), Decimal(0)))


def run(files, sources, as_of, *, dataset, evaluators=None, overflow=None):
    if files.root.name == "paper-operational-selection":
        raise ValueError("PAPER_EXPERIMENTAL_MODEL_OWNER_FORBIDDEN")
    at = stamp(as_of)
    results = {}
    with closing(sqlite3.connect(files.path(JOURNAL), timeout=2)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS family_cases(
            dataset TEXT NOT NULL, family TEXT NOT NULL, instrument TEXT NOT NULL,
            currency TEXT NOT NULL, reference TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('OPEN','CLOSED')), payload TEXT NOT NULL,
            PRIMARY KEY(dataset,family,instrument,currency,reference,state)) WITHOUT ROWID""")
        open_cases = _open_cases(connection, dataset)
        active_models = _evaluators() if evaluators is None else evaluators
        for families, evaluate in active_models:
            inputs = dict(sources, OPEN_FAMILY_CASES=[case for case in open_cases if case["family"] in families])
            if "FCI" in families:
                inputs["FCI_FORWARD_REALIZED_ARS"] = _fund_realized_cash(connection, dataset, at)
            handled = set()
            try:
                rows = evaluate(inputs, at)
                if not isinstance(rows, list):
                    raise ValueError("SHADOW_ADAPTER_RETURN_INVALID")
                for original in rows:
                    try:
                        row = _validated(original, families, at)
                        if row["state"] in {"OPEN", "CLOSED"}:
                            row = _record(connection, dataset, row, at)
                    except (ValueError, TypeError, KeyError, ArithmeticError, OverflowError) as exc:
                        if not isinstance(original, dict) or original.get("family") not in families:
                            raise
                        reason = str(exc) if str(exc).startswith("SHADOW_") else "SHADOW_ADAPTER_RECEIPT_INVALID"
                        row = _hold(original["family"], reason, original)
                    handled.add(row["family"])
                    identity = tuple(row.get(k) for k in KEY)
                    if row["state"] == "CLOSED":
                        results.pop((*identity, "OPEN"), None)
                    results[(*identity, row["state"])] = row
            except (ValueError, TypeError, KeyError, OSError, ArithmeticError, OverflowError):
                for family in families:
                    results[(family, "error")] = _hold(family, "SHADOW_MODEL_INPUT_INVALID")
                    handled.add(family)
            for family in set(families) - handled:
                results[(family, "empty")] = _hold(family, "SHADOW_MODEL_INPUT_UNAVAILABLE")
        for row in _open_cases(connection, dataset):
            results.setdefault(tuple(row[k] for k in KEY) + ("OPEN",), row)
    counts, visible = {}, []
    for family in FAMILIES:
        members = [r for r in results.values() if r["family"] == family]
        counts[family] = dict(Counter(r["state"] for r in members))
        order = {"OPEN": 0, "CLOSED": 1, "EVALUATED": 2, "HOLD": 3}
        members.sort(key=lambda r: (order[r["state"]], str(r.get("instrument")), str(r.get("reference"))))
        visible.extend(members[:DISPLAY_PER_FAMILY])
        if overflow is not None:
            overflow.extend(members[DISPLAY_PER_FAMILY:])
    return {"schema": SCHEMA, "as_of": at.isoformat(), "mode": "SHADOW",
            "entry_authority": False, "real_routes_used": [], "counts": counts,
            "rows_total": len(results), "rows": visible}


def _observation_scope(closed_observation):
    return ({"observation_scope":"CLOSED_SOURCE_OBSERVATION_ONLY",
             "prospective_intraday_replay":"NO_VERIFICADO_NO_DURABLE_OPEN_INPUT"}
            if closed_observation else {})


def journal_unavailable(as_of, *, closed_observation=False):
    return {**_observation_scope(closed_observation),"schema": SCHEMA, "as_of": stamp(as_of).isoformat(), "mode": "SHADOW",
            "entry_authority": False, "real_routes_used": [], "rows_total": len(FAMILIES),
            "counts": {family: {"HOLD": 1} for family in FAMILIES},
            "rows": [_hold(family, "SHADOW_FAMILY_JOURNAL_UNAVAILABLE") for family in FAMILIES]}


def publish(files, sources, at, dataset, *, closed_observation=False):
    from co_market_sessions_hf6 import byma_paper_spot_phase
    if type(closed_observation) is not bool or closed_observation and byma_paper_spot_phase(stamp(at))!="CLOSED":
        raise ValueError("SHADOW_FAMILY_OBSERVATION_CLOCK_INVALID")
    try:
        extra = []
        report = run(files, dict(sources, TENURE_OBSERVE=True), at, dataset=dataset, overflow=extra)
        report.update(_observation_scope(closed_observation))
        if extra:
            size, rows = 0, []
            for row in extra[:INDEX_ROWS]:
                size += len(json.dumps(row, ensure_ascii=True).encode()) + 1
                if size > INDEX_BYTES:
                    break
                rows.append(row)
            if rows:
                index = {"cut": digest(report), "rows": rows, "sha": os.getenv("POROTA_BUILD_SHA"),
                         "tree": os.getenv("POROTA_CANDIDATE_TREE_SHA")}
                try:
                    files.write(INDEX, index)
                    report["index_digest"] = digest(index)
                except (OSError, ValueError):
                    report["index_error"] = "FAMILY_INDEX_UNAVAILABLE"
    except (OSError, sqlite3.Error):
        report = journal_unavailable(at, closed_observation=closed_observation)
    report.update(source_sha=os.getenv("POROTA_BUILD_SHA"), source_tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"))
    files.write(CUT, report)
    return report


def additional_rows(root, receipt):
    """A concurrent replacement can only drop coverage, never mix cuts."""
    from .persistence import EvidenceFiles
    expected = receipt.get("index_digest")
    if not expected:
        return []
    try:
        data = EvidenceFiles(root, payload_limit=4 * 1024**2).read(INDEX)
        base = {k: v for k, v in receipt.items() if k not in ("source_sha", "source_tree", "index_digest")}
        if (isinstance(data, dict) and data.get("sha") == receipt["source_sha"]
                and data.get("tree") == receipt["source_tree"] and data.get("cut") == digest(base)
                and digest(data) == expected and isinstance(data["rows"], list)
                and len(data["rows"]) <= min(INDEX_ROWS, receipt["rows_total"] - len(receipt["rows"]))
                and all(isinstance(r, dict) and r.get("family") in FAMILIES and r.get("state") in STATES
                        for r in data["rows"])):
            return data["rows"]
    except (KeyError, ValueError, TypeError, OSError, EOFError):
        pass
    return []


def read_cut(root, *, as_of):
    from .persistence import EvidenceFiles
    unavailable = {"state": "UNAVAILABLE", "report": {}}
    try:
        # EvidenceFiles checks the atomic envelope, bounded payload and digest.
        receipt = EvidenceFiles(root, payload_limit=4 * 1024**2).read(CUT)
        if not isinstance(receipt, dict):
            return unavailable
        for field, env in (("source_sha", "POROTA_BUILD_SHA"), ("source_tree", "POROTA_CANDIDATE_TREE_SHA")):
            expected = os.getenv(env, "")
            if not re.fullmatch(r"[a-f0-9]{40}", expected) or receipt.get(field) != expected:
                return unavailable
        if (receipt.get("schema") != SCHEMA or receipt.get("mode") != "SHADOW"
                or receipt.get("entry_authority") is not False or receipt.get("real_routes_used") != []
                or stamp(receipt["as_of"]) > stamp(as_of)):
            return unavailable
        return {"state": "FAMILY_MODEL_CUT", "report": {"as_of": receipt["as_of"], "family_execution": receipt},
                "pointer": {"generation_id": digest(receipt)}}
    except (EOFError, KeyError, OSError, ValueError, TypeError):
        return unavailable
