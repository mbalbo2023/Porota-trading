"""M1: atomic terminal closure of an already paid and reviewed PAPER LETRA.

An issuer review is necessary but is not an order or an admission decision.
This transition is invoked explicitly by the release-reviewed PAPER owner; it
never fetches data, creates SELL fills, translates FX, or credits cash.  The
existing event ledger has *already* booked every issuer payment exactly once.

Market sales are deliberately a separate operation: an issuer's repayment is
not a bid, an order book, a clearing receipt, or a sale settlement.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import timezone

from bs_instrument_contracts import aware_datetime, decimal_value
from rc6_fixed_income_event_ledger import (
    NATIVE_MATURITY_MODE, _canonical, _hash, _seed, complete_native_exit_intent,
)
from rc6_fixed_income_portfolio_bridge import _valuation_from_view, position_at, valuation_at
from rc6_fixed_income_runtime import _digest

PAPER_ONLY = True
REAL_ROUTES_USED = ()
ENTRY_AUTHORITY = False
MARKET_SALE_AUTHORITY = False
SCHEMA = "rc6.fi-maturity-terminal.v1"
REASON = "FI_NATIVE_MATURITY_REVIEWED"
_RESULT_FIELDS = frozenset({
    "schema", "paper_id", "request_id", "closed_at", "kind", "family",
    "review_receipt_sha256", "issuer_sha256", "ledger_sha256",
    "residual_nominal", "realized_pnl", "pnl_quality",
    "economic_cash_written", "sell_fills_created", "paper_only",
    "real_routes_used", "real_orders_sent",
})
_PLAN_FIELDS = frozenset({
    "mode", "verified", "strategy_id", "max_hold_minutes", "nominal_rebase_required",
    "exit_at", "quantity_vn", "issuer_source_sha256", "issuer_source_reference",
})


def _validate_persisted_plan(root, seed, reviewed, at):
    """Recheck the current stored consent/identity under the writer's lock.

    A supervisor's prior read is not authority for a later transaction. This
    also makes replay/readers reject a revoked or altered terminal plan.
    """
    try:
        features = json.loads(root["features_json"] or "{}")
        plan = features.get("fixed_income_exit_plan")
        if not isinstance(plan, dict) or not _PLAN_FIELDS.issubset(plan):
            raise ValueError("missing plan fields")
        maturity = aware_datetime(plan["exit_at"])
        if (seed.family != "LETRAS" or plan["verified"] is not True
                or plan.get("revoked", False) is not False
                or plan["mode"] != NATIVE_MATURITY_MODE
                or plan["strategy_id"] != "FI_LETRA_PAPER_V1"
                or plan["max_hold_minutes"] is not None
                or plan["nominal_rebase_required"] is not True
                or reviewed.get("paper_id") != seed.paper_id
                or reviewed.get("family") != "LETRAS"
                or not aware_datetime(seed.opened_at) < maturity <= aware_datetime(at)
                or maturity != aware_datetime(reviewed["maturity_at"])
                or decimal_value(plan["quantity_vn"], "plan VN", positive=True) !=
                   decimal_value(seed.initial_nominal, "seed VN", positive=True)
                or _digest(plan["issuer_source_sha256"]) != reviewed.get("issuer_sha256")
                or not isinstance(plan["issuer_source_reference"], str)
                or not plan["issuer_source_reference"].strip()
                or plan["issuer_source_reference"] != reviewed.get("issuer_source_reference")):
            raise ValueError("plan/review mismatch")
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as exc:
        raise ValueError("FI_TERMINAL_PERSISTED_PLAN_UNVERIFIED") from exc


_TABLE_NAME = "paper_fi_native_maturities"
_TABLE_SQL = """CREATE TABLE paper_fi_native_maturities(
          paper_id TEXT PRIMARY KEY REFERENCES paper_positions(paper_id),
          request_id TEXT NOT NULL, review_receipt_sha256 TEXT NOT NULL,
          issuer_sha256 TEXT NOT NULL, ledger_sha256 TEXT NOT NULL,
          closed_at TEXT NOT NULL, result_json TEXT NOT NULL)"""
_TRIGGER_SQL = {
    "paper_fi_native_maturity_no_update": """CREATE TRIGGER paper_fi_native_maturity_no_update
          BEFORE UPDATE ON paper_fi_native_maturities
          BEGIN SELECT RAISE(ABORT,'FI_TERMINAL_RECEIPT_IMMUTABLE'); END""",
    "paper_fi_native_maturity_no_delete": """CREATE TRIGGER paper_fi_native_maturity_no_delete
          BEFORE DELETE ON paper_fi_native_maturities
          BEGIN SELECT RAISE(ABORT,'FI_TERMINAL_RECEIPT_IMMUTABLE'); END""",
    # REPLACE skips DELETE triggers when recursive_triggers=0. An INSERT
    # guard checks the old PK before SQLite's replacement can delete it.
    "paper_fi_native_maturity_no_replace": """CREATE TRIGGER paper_fi_native_maturity_no_replace
          BEFORE INSERT ON paper_fi_native_maturities
          WHEN EXISTS(SELECT 1 FROM paper_fi_native_maturities WHERE paper_id=NEW.paper_id)
          BEGIN SELECT RAISE(ABORT,'FI_TERMINAL_RECEIPT_IMMUTABLE'); END""",
}


def _schema_object(connection, kind, name, sql):
    rows = connection.execute(
        "SELECT type,tbl_name,sql FROM sqlite_master WHERE name=?", (name,)).fetchall()
    if not rows:
        return False
    expected = (kind, _TABLE_NAME, " ".join(sql.split()))
    if len(rows) != 1 or (rows[0][0], rows[0][1],
                         " ".join((rows[0][2] or "").split())) != expected:
        raise ValueError("FI_TERMINAL_SCHEMA_INVALID")
    return True


def _validate_schema(connection):
    if not _schema_object(connection, "table", _TABLE_NAME, _TABLE_SQL):
        raise ValueError("FI_TERMINAL_SCHEMA_INVALID")
    columns = [tuple(row) for row in connection.execute(
        "PRAGMA table_info(paper_fi_native_maturities)")]
    expected_columns = [
        (0, "paper_id", "TEXT", 0, None, 1),
        *[(i, name, "TEXT", 1, None, 0) for i, name in enumerate((
            "request_id", "review_receipt_sha256", "issuer_sha256",
            "ledger_sha256", "closed_at", "result_json"), start=1)],
    ]
    foreign_keys = [tuple(row) for row in connection.execute(
        "PRAGMA foreign_key_list(paper_fi_native_maturities)")]
    if columns != expected_columns or foreign_keys != [(
            0, 0, "paper_positions", "paper_id", "paper_id", "NO ACTION", "NO ACTION", "NONE")]:
        raise ValueError("FI_TERMINAL_SCHEMA_INVALID")
    for name, sql in _TRIGGER_SQL.items():
        if not _schema_object(connection, "trigger", name, sql):
            raise ValueError("FI_TERMINAL_SCHEMA_INVALID")


def init_schema(store):
    """Parent-only atomic DDL; never silently accept a same-name object.

    Individual execute calls preserve BEGIN IMMEDIATE: executescript would
    implicitly commit before executing and could leave a partial schema.
    """
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            for kind, name, sql in [
                    ("table", _TABLE_NAME, _TABLE_SQL),
                    *(("trigger", name, sql) for name, sql in _TRIGGER_SQL.items())]:
                if not _schema_object(db, kind, name, sql):
                    db.execute(sql)
            _validate_schema(db)
            db.commit()
        except BaseException:
            db.rollback()
            raise


def _table(connection):
    exists = bool(connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name=?", (_TABLE_NAME,)).fetchone())
    if exists:
        _validate_schema(connection)
    return exists


def terminal_row(connection, paper_id):
    if not _table(connection):
        return None
    return connection.execute(
        "SELECT * FROM paper_fi_native_maturities WHERE paper_id=?", (paper_id,)
    ).fetchone()


def _ledger_digest(connection, seed, view):
    rows = connection.execute("""SELECT event_json,receipt_sha256,booked_at
        FROM paper_fi_economic_events WHERE paper_id=? ORDER BY id""",
        (seed.paper_id,)).fetchall()
    return _hash(_canonical({
        "seed": asdict(seed), "view": asdict(view),
        "events": [[r[0], r[1], r[2]] for r in rows],
    }).encode()), rows


def terminal_at(connection, paper_id, as_of=None):
    """Validate the durable close; return None before its PIT booking clock.

    This is a reader of the *same* transaction as paper_positions. A corrupt
    sidecar must fail even for a historical cutoff instead of disappearing.
    """
    # If the caller owns a transaction, the root and verified position view
    # below share its SQLite cut. Observe all local mutation, including
    # trigger effects; fall back to the independent valuation otherwise.
    pinned = connection.in_transaction
    changes = connection.total_changes
    row = terminal_row(connection, paper_id)
    if row is None:
        return None
    root = connection.execute("SELECT * FROM paper_positions WHERE paper_id=?",
                              (paper_id,)).fetchone()
    if (root is None or root["status"] != "CLOSED" or root["close_reason"] != REASON
            or aware_datetime(root["closed_at"]) != aware_datetime(row["closed_at"])):
        raise ValueError("FI_TERMINAL_POSITION_RECEIPT_MISMATCH")
    review = connection.execute("""SELECT receipt_sha256,issuer_sha256,ledger_sha256,
        reviewed_at,review_json FROM paper_fi_native_redemption_reviews
        WHERE paper_id=?""", (paper_id,)).fetchone()
    if (review is None or tuple(row[k] for k in (
            "review_receipt_sha256", "issuer_sha256", "ledger_sha256")) !=
            (review[0], review[1], review[2]) or
            aware_datetime(review[3]) > aware_datetime(row["closed_at"])):
        raise ValueError("FI_TERMINAL_REVIEW_RECEIPT_MISMATCH")
    receipt = json.loads(row["result_json"])
    reviewed = json.loads(review[4])
    if (_canonical(reviewed) != review[4] or
            reviewed.get("receipt_sha256") != review[0] or
            reviewed.get("issuer_sha256") != review[1] or
            reviewed.get("ledger_sha256") != review[2] or
            reviewed.get("reviewed_at") != review[3] or
            reviewed.get("paper_only") is not True or
            reviewed.get("real_routes_used") != [] or
            reviewed.get("residual_nominal") != "0" or
            reviewed.get("native_exit_authorized") is not False):
        raise ValueError("FI_TERMINAL_REVIEW_CONTENT_CHANGED")
    if (_canonical(receipt) != row["result_json"] or set(receipt) != _RESULT_FIELDS or
            receipt.get("schema") != SCHEMA or receipt.get("paper_id") != paper_id or
            receipt.get("request_id") != row["request_id"] or
            receipt.get("closed_at") != row["closed_at"] or
            receipt.get("review_receipt_sha256") != row["review_receipt_sha256"] or
            receipt.get("issuer_sha256") != row["issuer_sha256"] or
            receipt.get("ledger_sha256") != row["ledger_sha256"] or
            receipt.get("residual_nominal") != "0" or
            receipt.get("kind") != "MATURITY" or
            receipt.get("real_routes_used") != [] or receipt.get("paper_only") is not True or
            receipt.get("real_orders_sent") != 0 or
            receipt.get("economic_cash_written") != "0" or
            receipt.get("sell_fills_created") != 0):
        raise ValueError("FI_TERMINAL_IMMUTABLE_RECEIPT_INVALID")
    seed = _seed(connection, paper_id)
    if seed.family != "LETRAS":
        raise ValueError("FI_TERMINAL_LETRAS_ONLY")
    _validate_persisted_plan(root, seed, reviewed, row["closed_at"])
    view = position_at(connection, paper_id, row["closed_at"])
    if view is None or view.residual_nominal != 0:
        raise ValueError("FI_TERMINAL_NOMINAL_RECONCILIATION_FAILED")
    digest, events = _ledger_digest(connection, seed, view)
    if digest != row["ledger_sha256"] or any(
            aware_datetime(e["booked_at"]) > aware_datetime(row["closed_at"])
            for e in events):
        raise ValueError("FI_TERMINAL_EVENT_LEDGER_CHANGED")
    if pinned and connection.in_transaction and connection.total_changes == changes:
        valuation = _valuation_from_view(root, view, root["entry_price"])
    else:
        valuation = valuation_at(connection, paper_id, row["closed_at"], root["entry_price"])
    pnl = valuation.realized_pnl
    gross = (pnl + decimal_value(root["entry_cost"], "FI entry cost", nonnegative=True)
             * view.redeemed_nominal / view.initial_nominal
             if pnl is not None else None)
    if (receipt["family"] != seed.family or
            receipt["realized_pnl"] != (str(pnl) if pnl is not None else None) or
            receipt["pnl_quality"] != (
                "FI_PAPER_COST_BASIS_RECONCILED" if pnl is not None
                else "FI_CROSS_CURRENCY_PNL_UNVERIFIED") or
            root["net_pnl"] != receipt["realized_pnl"] or
            root["gross_pnl"] != (str(gross) if gross is not None else None) or
            root["exit_price"] is not None or root["exit_cost"] != "0"):
        raise ValueError("FI_TERMINAL_PNL_OR_SETTLEMENT_CONFLICT")
    if as_of is not None and aware_datetime(as_of) < aware_datetime(row["closed_at"]):
        return None
    return receipt


def apply_reviewed_maturity(store, *, paper_id, request_id,
                            approved_review_receipt_sha256, applied_at):
    """One atomic no-SELL terminal transition, with exact idempotent retry.

    External approval of the review receipt must precede calling this API;
    caller-selected synthetic hashes never demonstrate issuer authenticity.
    The ledger's payment cash remains in its original currency exactly once.
    """
    if (not isinstance(paper_id, str) or not paper_id.startswith("PAPER-") or
            not isinstance(request_id, str) or not 0 < len(request_id) <= 128 or
            request_id != request_id.strip()):
        raise ValueError("FI_TERMINAL_REQUEST_IDENTITY_INVALID")
    approved = _digest(approved_review_receipt_sha256)
    at = aware_datetime(applied_at)
    at_iso = at.astimezone(timezone.utc).isoformat()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _table(db):
            raise ValueError("FI_TERMINAL_SCHEMA_MISSING")
        state = db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        if (state is None or state[0] != "PRODUCTION_PAPER" or
                type(state[1]) is not int or state[1] != 0):
            raise ValueError("FI_TERMINAL_PAPER_SAFETY_REQUIRED")
        previous = terminal_row(db, paper_id)
        if previous is not None:
            if (previous["request_id"] != request_id or
                    previous["review_receipt_sha256"] != approved):
                raise ValueError("FI_TERMINAL_REPLAY_CONFLICT")
            if at < aware_datetime(previous["closed_at"]):
                raise ValueError("FI_TERMINAL_CLOCK_ROLLBACK")
            return terminal_at(db, paper_id)
        review = db.execute("""SELECT * FROM paper_fi_native_redemption_reviews
            WHERE paper_id=?""", (paper_id,)).fetchone()
        if review is None or review["receipt_sha256"] != approved:
            raise ValueError("FI_TERMINAL_APPROVED_REVIEW_REQUIRED")
        review_json = json.loads(review["review_json"])
        if (_canonical(review_json) != review["review_json"] or
                review_json.get("receipt_sha256") != approved or
                review_json.get("ledger_sha256") != review["ledger_sha256"] or
                review_json.get("issuer_sha256") != review["issuer_sha256"] or
                review_json.get("residual_nominal") != "0" or
                review_json.get("cash_side_effect") != "0" or
                review_json.get("paper_fills_created") != 0 or
                review_json.get("real_routes_used") != [] or
                review_json.get("paper_only") is not True):
            raise ValueError("FI_TERMINAL_REVIEW_FIELDS_INVALID")
        if at < aware_datetime(review["reviewed_at"]):
            raise ValueError("FI_TERMINAL_REVIEW_NOT_YET_KNOWN")
        seed = _seed(db, paper_id)
        if seed.family != "LETRAS":
            raise ValueError("FI_TERMINAL_LETRAS_ONLY")
        view = position_at(db, paper_id, at_iso)
        if view is None or view.residual_nominal != 0:
            raise ValueError("FI_TERMINAL_NOT_FULLY_REDEEMED")
        digest, events = _ledger_digest(db, seed, view)
        if digest != review["ledger_sha256"] or any(
                aware_datetime(e["booked_at"]) > at for e in events):
            raise ValueError("FI_TERMINAL_LEDGER_REVIEW_DRIFT")
        root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?",
                          (paper_id,)).fetchone()
        _validate_persisted_plan(root, seed, review_json, at)
        if root["status"] != "OPEN" or root["closed_at"] is not None:
            raise ValueError("FI_TERMINAL_ALREADY_CLOSED_OR_INVALID")
        # A native PAPER sale is an allocated SELL with its own receipt. It
        # cannot be reclassified as issuer cash or another maturity event.
        from rc6_fixed_income_paper_market_sale import sale_rows_checked
        sale_rows_checked(db,paper_id)
        valuation = valuation_at(db, paper_id, at_iso, root["entry_price"])
        pnl = valuation.realized_pnl
        gross = (pnl + decimal_value(root["entry_cost"], "FI entry cost", nonnegative=True)
                 * view.redeemed_nominal / view.initial_nominal
                 if pnl is not None else None)
        result = {
            "schema": SCHEMA, "paper_id": paper_id, "request_id": request_id,
            "closed_at": at_iso, "kind": "MATURITY", "family": seed.family,
            "review_receipt_sha256": approved,
            "issuer_sha256": review["issuer_sha256"],
            "ledger_sha256": digest, "residual_nominal": "0",
            "realized_pnl": str(pnl) if pnl is not None else None,
            "pnl_quality": ("FI_PAPER_COST_BASIS_RECONCILED" if pnl is not None
                            else "FI_CROSS_CURRENCY_PNL_UNVERIFIED"),
            "economic_cash_written": "0", "sell_fills_created": 0,
            "paper_only": True, "real_routes_used": [], "real_orders_sent": 0,
        }
        db.execute("""INSERT INTO paper_fi_native_maturities VALUES(?,?,?,?,?,?,?)""",
                   (paper_id, request_id, approved, review["issuer_sha256"],
                    digest, at_iso, _canonical(result)))
        db.execute("""UPDATE paper_positions SET status='CLOSED',closed_at=?,
            close_reason=?,exit_price=NULL,exit_cost='0',gross_pnl=?,net_pnl=?
            WHERE paper_id=? AND status='OPEN'""",
            (at_iso, REASON, str(gross) if gross is not None else None,
             str(pnl) if pnl is not None else None, paper_id))
        if db.execute("SELECT changes()").fetchone()[0] != 1:
            raise ValueError("FI_TERMINAL_ATOMIC_POSITION_CONFLICT")
        complete_native_exit_intent(db, paper_id)
        db.execute("""INSERT INTO paper_events
            (event_at,source,event_type,paper_id,detail) VALUES(?,?,?,?,?)""",
            (at_iso, "PRODUCTION_PAPER", "FI_NATIVE_MATURITY_NO_SELL", paper_id,
             "Issuer cash already booked; no new money, no SELL, no FX conversion"))
        if terminal_at(db, paper_id) != result:
            raise ValueError("FI_TERMINAL_POSTWRITE_RECONCILIATION_FAILED")
        return result
