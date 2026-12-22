"""Narrow, receipt-backed withdrawal of an untouched native ON PAPER buy.

No executed sale, coupon, principal event, PnL or training label is created.
The original economic seed and BUY are retained, including point-in-time
visibility before the cancellation. A privileged caller independently proves
live operator authority and stopped predecessor; this module never does I/O
outside the caller's SQLite transaction.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import timezone

from bs_instrument_contracts import aware_datetime, decimal_value
from cd_spot_ledger import ADMIN_CANCEL_REASON
from rc6_fixed_income_event_ledger import _canonical, _seed

SCHEMA = "rc6.fixed-income-admin-cancellation.v1"
PENDING = "EXIT_PENDING_MARKET_CLOSED"
CANCELLED = "CANCELLED_ADMIN"
BLOCKED = "OPERATOR_ADMIN_CANCELLATION_NO_EXECUTION"
EVENT = "PAPER_ADMIN_CANCELLED_NO_MARKET"
TABLE = "paper_fi_admin_cancellations"
_AUTHORITY_KEYS = frozenset({"candidate_sha", "candidate_tree", "predecessor_sha",
    "predecessor_tree", "predecessor_attempt", "approval_comment_id", "paper_id", "plan_sha256"})
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_SHA64 = re.compile(r"[0-9a-f]{64}\Z")


def _require(condition, reason):
    if not condition:
        raise ValueError("FI_ADMIN_CANCEL_" + reason)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _time(value):
    return aware_datetime(value).astimezone(timezone.utc)


def _table(connection, table):
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _one(connection, table, paper_id, *, optional=False):
    if optional and not _table(connection, table):
        return None
    row = connection.execute(f"SELECT * FROM {table} WHERE paper_id=?", (paper_id,)).fetchone()
    return dict(row) if row else None


def _normalize_authority(authority, paper_id, plan_sha256):
    _require(isinstance(authority, dict) and set(authority) == _AUTHORITY_KEYS, "AUTHORITY_FIELDS")
    for key in ("candidate_sha", "candidate_tree", "predecessor_sha", "predecessor_tree"):
        _require(isinstance(authority[key], str) and _SHA40.fullmatch(authority[key]), "AUTHORITY_SHA")
    _require(isinstance(authority["predecessor_attempt"], str) and
             re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", authority["predecessor_attempt"]) and
             isinstance(authority["approval_comment_id"], str) and
             re.fullmatch(r"[1-9][0-9]*", authority["approval_comment_id"]),
             "AUTHORITY_ID")
    _require(authority["paper_id"] == paper_id and isinstance(plan_sha256, str)
             and _SHA64.fullmatch(plan_sha256) and authority["plan_sha256"] == plan_sha256,
             "AUTHORITY_TARGET")
    return dict(authority)


def _immutable_plan(connection, paper_id, at, *, cancelled=False):
    at = _time(at)
    root = _one(connection, "paper_positions", paper_id)
    _require(root and root["asset_class"] == "OBLIGACIONES" and root["source"] == "PRODUCTION_PAPER"
             and paper_id.startswith("PAPER-") and root["status"] == (CANCELLED if cancelled else "OPEN"),
             "EXACT_NATIVE_ON_REQUIRED")
    _require(all(root[k] is None for k in ("exit_price", "exit_cost", "gross_pnl", "net_pnl")),
             "TERMINAL_ECONOMICS")
    if not cancelled:
        _require(root["closed_at"] is None and root["close_reason"] is None, "ROOT_ALREADY_TERMINAL")
    seed = (_seed(connection, paper_id, _admin_cancelled_read=True)
            if cancelled else _seed(connection, paper_id))
    lot = _one(connection, "paper_fi_lots", paper_id)
    _require(lot and lot["seed_sha256"] == seed.position_sha256 and lot["seed_json"] == _canonical(seed.__dict__),
             "IMMUTABLE_SEED_MISMATCH")
    # _seed verifies the original single BUY and exact contract, but native
    # sale rows also require rejection even if a malformed writer left no SELL.
    fills = connection.execute("SELECT * FROM paper_fills WHERE paper_id=?", (paper_id,)).fetchall()
    _require(len(fills) == 1 and fills[0]["side"] == "BUY_SIMULATED", "UNTOUCHED_BUY_REQUIRED")
    for table in ("paper_fi_economic_events", "paper_fi_cash_entries", "paper_fi_native_sales",
                  "paper_spot_sales", "paper_sale_receivables", "paper_fi_native_maturities"):
        _require(_one(connection, table, paper_id, optional=table == "paper_fi_native_maturities") is None,
                 "ECONOMIC_HISTORY_" + table.upper())
    witness = _one(connection, "paper_fi_sale_witness_handoff", paper_id)
    _require(witness is None or (witness["state"] == "REPLAN" and witness["witness_json"] is None),
             "ACTIVE_SALE_WITNESS")
    # A retired handoff still forms part of the exact authority target.
    witness_proof = ({key: witness[key] for key in ("decision_key", "scope_sha256", "state")}
                     if witness else None)
    sample = _one(connection, "paper_learning_samples", paper_id)
    _require(sample is None or (sample["source"] == root["source"] and
             all(sample[k] is None for k in ("label_timestamp", "net_return_pct", "outcome", "duration_minutes"))),
             "LABEL_OR_OUTCOME_PRESENT")
    intent = _one(connection, "paper_exit_intents", paper_id)
    _require(intent and intent["state"] == (CANCELLED if cancelled else PENDING)
             and isinstance(intent["cause"], str) and bool(intent["cause"].strip())
             and bool(intent["due_at"]) and bool(intent["supervised_at"]),
             "LATCHED_EXIT_REQUIRED")
    _require(_time(root["opened_at"]) <= _time(intent["due_at"]) <= _time(intent["supervised_at"]) <= at,
             "EXIT_CLOCK_ORDER")
    if cancelled:
        _require(intent["blocked_reason"] == BLOCKED and _time(intent["supervised_at"]) == at,
                 "TERMINAL_INTENT_MISMATCH")
    trigger = _one(connection, "paper_exit_triggers", paper_id)
    if trigger:
        _require(trigger["cause"] == intent["cause"] and
                 _time(trigger["book_at"]) <= _time(trigger["received_at"]) <=
                 _time(trigger["evaluated_at"]) <= at and
                 _time(trigger["evaluated_at"]) == _time(intent["due_at"]),
                 "TRIGGER_CLOCK_OR_CAUSE")
        for key in ("threshold_price", "bid", "bid_size"):
            decimal_value(trigger[key], key, positive=True)
    # The immutable plan binds the original root/contract/BUY via the seed,
    # the exact label-free sample if present, and the latched cause and due.
    # The supervisor's attempts, reason and monotonically increasing clock
    # deliberately do not invalidate an otherwise unchanged physical plan.
    return {"paper_id": paper_id, "seed_sha256": seed.position_sha256,
            "identity": [root[k] for k in ("symbol", "asset_class", "market", "currency", "settlement")],
            "opened_at": root["opened_at"], "buy": dict(fills[0]),
            "learning_sample": sample, "intent": {"state": PENDING, "cause": intent["cause"],
                                                   "due_at": intent["due_at"]},
            "trigger": trigger, "retired_witness": witness_proof}


def plan_open_fi_admin_cancel(connection, paper_id, at):
    """Read-only exact target; no receipt/schema writes or operational authority."""
    safety = connection.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
    _require(safety and safety[0] == "PRODUCTION_PAPER" and type(safety[1]) is int and safety[1] == 0,
             "PAPER_SAFETY_REQUIRED")
    plan = _immutable_plan(connection, paper_id, at)
    _require(_one(connection, "paper_admin_cancellations", paper_id) is None
             and _one(connection, TABLE, paper_id, optional=True) is None
             and not connection.execute("SELECT 1 FROM paper_events WHERE paper_id=? AND event_type=?",
                                        (paper_id, EVENT)).fetchone(), "ALREADY_CANCELLED")
    return dict(plan, plan_sha256=_digest(plan))


def _init_schema(connection):
    # No executescript: it would commit the enclosing privileged transaction.
    connection.execute("""CREATE TABLE IF NOT EXISTS paper_fi_admin_cancellations(
        paper_id TEXT PRIMARY KEY REFERENCES paper_fi_lots(paper_id),
        receipt_json TEXT NOT NULL, receipt_sha256 TEXT NOT NULL)""")
    for suffix, op in (("update", "UPDATE"), ("delete", "DELETE")):
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS fi_admin_cancel_no_{suffix}
            BEFORE {op} ON {TABLE} BEGIN SELECT RAISE(ABORT,'FI_ADMIN_CANCEL_IMMUTABLE'); END""")
    connection.execute(f"""CREATE TRIGGER IF NOT EXISTS fi_admin_cancel_no_replace
        BEFORE INSERT ON {TABLE} WHEN EXISTS(SELECT 1 FROM {TABLE} WHERE paper_id=NEW.paper_id)
        BEGIN SELECT RAISE(ABORT,'FI_ADMIN_CANCEL_IMMUTABLE'); END""")
    connection.execute(f"""CREATE TRIGGER IF NOT EXISTS fi_admin_cancel_no_reopen
        BEFORE UPDATE OF status ON paper_positions
        WHEN OLD.status='CANCELLED_ADMIN' AND NEW.status<>'CANCELLED_ADMIN'
        AND EXISTS(SELECT 1 FROM {TABLE} WHERE paper_id=OLD.paper_id)
        BEGIN SELECT RAISE(ABORT,'FI_ADMIN_CANCEL_IMMUTABLE'); END""")
    for suffix, operation, target in (("root_delete", "DELETE", "OLD"), ("root_replace", "INSERT", "NEW")):
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS fi_admin_cancel_no_{suffix}
            BEFORE {operation} ON paper_positions
            WHEN EXISTS(SELECT 1 FROM {TABLE} WHERE paper_id={target}.paper_id)
            BEGIN SELECT RAISE(ABORT,'FI_ADMIN_CANCEL_IMMUTABLE'); END""")


def _event_detail(receipt):
    return _canonical({"schema": SCHEMA, "receipt_sha256": receipt["receipt_sha256"],
                       "authority": receipt["authority"]})


def validate_cancellation(connection, paper_id):
    """Rebuild the terminal proof from immutable evidence, including prior PIT reads."""
    saved = _one(connection, TABLE, paper_id, optional=True)
    _require(saved is not None, "RECEIPT_MISSING")
    receipt = json.loads(saved["receipt_json"])
    _require(isinstance(receipt, dict) and _canonical(receipt) == saved["receipt_json"] and
             _digest(receipt) == saved["receipt_sha256"] and receipt.get("schema") == SCHEMA and
             receipt.get("paper_id") == paper_id, "RECEIPT_DIGEST")
    expected_fields = {"schema", "paper_id", "plan", "plan_sha256", "cancelled_at", "at",
                       "authority", "state", "real_orders_sent", "sell_simulated_created"}
    _require(set(receipt) == expected_fields and receipt["state"] == CANCELLED and
             type(receipt["real_orders_sent"]) is int and receipt["real_orders_sent"] == 0 and
             receipt["sell_simulated_created"] is False and receipt["at"] == receipt["cancelled_at"],
             "RECEIPT_FIELDS")
    when = _time(receipt["cancelled_at"])
    plan = _immutable_plan(connection, paper_id, when, cancelled=True)
    _require(plan == receipt["plan"] and _digest(plan) == receipt["plan_sha256"], "PLAN_CHANGED")
    authority = _normalize_authority(receipt["authority"], paper_id, receipt["plan_sha256"])
    root = _one(connection, "paper_positions", paper_id)
    generic = _one(connection, "paper_admin_cancellations", paper_id)
    _require(root["close_reason"] == ADMIN_CANCEL_REASON and _time(root["closed_at"]) == when and
             generic and generic["reason"] == ADMIN_CANCEL_REASON and
             _time(generic["cancelled_at"]) == when and generic["authority"] == _canonical(authority) and
             all(generic["original_" + k] == root[k] for k in ("quantity", "entry_price", "entry_cost")),
             "GENERIC_RECEIPT_OR_ROOT_MISMATCH")
    receipt = dict(receipt, receipt_sha256=saved["receipt_sha256"])
    events = connection.execute("SELECT * FROM paper_events WHERE paper_id=? AND event_type=?",
                                (paper_id, EVENT)).fetchall()
    _require(len(events) == 1 and events[0]["source"] == "PRODUCTION_PAPER" and
             _time(events[0]["event_at"]) == when and events[0]["detail"] == _event_detail(receipt),
             "AUDIT_EVENT_MISMATCH")
    return receipt


def cancel_open_fi_position(connection, paper_id, at, authority, *, expected_plan_sha256):
    """Atomic, exact-plan execution under caller-owned stopped-host transaction."""
    _require(connection.in_transaction, "TRANSACTION_REQUIRED")
    authority = _normalize_authority(authority, paper_id, expected_plan_sha256)
    when = _time(at).isoformat()
    root = _one(connection, "paper_positions", paper_id)
    if root and root["status"] == CANCELLED:
        receipt = validate_cancellation(connection, paper_id)
        _require(receipt["authority"] == authority and receipt["plan_sha256"] == expected_plan_sha256
                 and _time(when) >= _time(receipt["cancelled_at"]), "REPLAY_CONFLICT")
        return receipt
    plan = plan_open_fi_admin_cancel(connection, paper_id, when)
    _require(plan.pop("plan_sha256") == expected_plan_sha256, "EXPECTED_PLAN_CHANGED")
    receipt = {"schema": SCHEMA, "paper_id": paper_id, "plan": plan,
               "plan_sha256": expected_plan_sha256, "cancelled_at": when, "at": when,
               "authority": authority, "state": CANCELLED, "real_orders_sent": 0,
               "sell_simulated_created": False}
    receipt_sha = _digest(receipt)
    connection.execute("SAVEPOINT fi_admin_cancel")
    try:
        _init_schema(connection)
        connection.execute(f"INSERT INTO {TABLE} VALUES(?,?,?)", (paper_id, _canonical(receipt), receipt_sha))
        connection.execute("""INSERT INTO paper_admin_cancellations
            (paper_id,cancelled_at,authority,original_quantity,original_entry_price,original_entry_cost,reason)
            VALUES(?,?,?,?,?,?,?)""",
            (paper_id, when, _canonical(authority), root["quantity"],
             root["entry_price"], root["entry_cost"], ADMIN_CANCEL_REASON))
        updated = connection.execute("""UPDATE paper_positions SET status=?,closed_at=?,close_reason=?
            WHERE paper_id=? AND status='OPEN'""", (CANCELLED, when, ADMIN_CANCEL_REASON, paper_id))
        _require(updated.rowcount == 1, "ROOT_CHANGED")
        updated = connection.execute("""UPDATE paper_exit_intents SET state=?,blocked_reason=?,supervised_at=?
            WHERE paper_id=? AND state=?""", (CANCELLED, BLOCKED, when, paper_id, PENDING))
        _require(updated.rowcount == 1, "INTENT_CHANGED")
        connection.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                           (when, "PRODUCTION_PAPER", EVENT, paper_id,
                            _event_detail(dict(receipt, receipt_sha256=receipt_sha))))
        checked = validate_cancellation(connection, paper_id)
        connection.execute("RELEASE fi_admin_cancel")
        return checked
    except BaseException:
        connection.execute("ROLLBACK TO fi_admin_cancel")
        connection.execute("RELEASE fi_admin_cancel")
        raise
