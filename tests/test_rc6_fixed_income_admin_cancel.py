"""Native ON administrative reversal, isolated synthetic ledger only."""
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal
import json
import sqlite3

import pytest

from be_paper_engine import PaperBroker
from bs_instrument_contracts import contract_from_metadata
import cd_spot_ledger as spot
from rc6_fixed_income_admin_cancel import (
    plan_open_fi_admin_cancel as plan, cancel_open_fi_position as cancel,
    validate_cancellation as validate, TABLE,
)
from rc6_fixed_income_event_ledger import record_opening_lot, snapshot_at, cash_effect, _seed
from rc6_fixed_income_portfolio_bridge import position_at, cash_effects_checked
from test_rc6_fixed_income_event_ledger import lot

PAPER = "PAPER-AL30"
DUE = "2026-10-27T15:00:00+00:00"
BEFORE = "2026-10-27T20:00:00+00:00"
AT = "2026-10-27T21:00:00+00:00"
AFTER = "2026-10-28T21:00:00+00:00"


@pytest.fixture
def broker(tmp_path):
    store, _ = lot(tmp_path)
    contract = contract_from_metadata("YM34O", "OBLIGACIONES", {
        "market": "BYMA", "currency": "ARS", "settlement": "A-24HS",
        "cash_multiplier": "0.01", "quantity_step": "1", "minimum_quantity": "1",
        "metadata_source": "SYNTHETIC_PPI_EXACT_CONTRACT",
    })
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        root = db.execute("SELECT * FROM paper_positions").fetchone()
        features = json.loads(root["features_json"])
        features["financial_contract"] = asdict(contract)
        db.execute("UPDATE paper_positions SET symbol='YM34O',asset_class='OBLIGACIONES',features_json=?",
                   (json.dumps(features, default=str),))
        record_opening_lot(db, PAPER)
        db.execute("INSERT INTO paper_exit_intents VALUES(?,?,?,?,?,?,?)",
                   (PAPER, "EXIT_PENDING_MARKET_CLOSED", "STOP_PAPER", DUE, "MARKET_CLOSED", BEFORE, 1))
        db.execute("INSERT INTO paper_exit_triggers VALUES(?,?,?,?,?,?,?,?,?)",
                   (PAPER, "STOP_PAPER", DUE, DUE, DUE, "90", "89", "100", "IOL_REST"))
        db.execute("INSERT INTO paper_learning_samples VALUES(?,?,?,?,?,NULL,NULL,NULL,NULL)",
                   (PAPER, root["source"], root["strategy_version"], root["opened_at"], "{}"))
    return PaperBroker(store, initial_cash="1000")


def authority(p):
    return {"candidate_sha": "a" * 40, "candidate_tree": "b" * 40,
            "predecessor_sha": "c" * 40, "predecessor_tree": "d" * 40,
            "predecessor_attempt": "123456-1", "approval_comment_id": "123456789",
            "paper_id": PAPER, "plan_sha256": p["plan_sha256"]}


def apply(db, p=None, at=AT):
    p = p or plan(db, PAPER, at)
    return cancel(db, PAPER, at, authority(p), expected_plan_sha256=p["plan_sha256"])


def test_untouched_on_releases_reservation_once_and_preserves_pit_and_seed(broker):
    invested = broker._cash(BEFORE)
    assert invested == Decimal("899.39")
    with closing(broker.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        preseed = tuple(db.execute("SELECT * FROM paper_fi_lots").fetchone())
        prebuy = tuple(db.execute("SELECT * FROM paper_fills").fetchone())
        p = plan(db, PAPER, AT)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone()
        # Passive supervisor advancement cannot invalidate immutable plan.
        db.execute("UPDATE paper_exit_intents SET attempts=attempts+1,supervised_at=?",
                   ("2026-10-27T20:30:00+00:00",))
        assert plan(db, PAPER, AT)["plan_sha256"] == p["plan_sha256"]
        receipt = apply(db, p)
        assert receipt == validate(db, PAPER) == apply(db, p, AFTER)
        assert len(receipt["receipt_sha256"]) == 64 and receipt["real_orders_sent"] == 0
        assert tuple(db.execute("SELECT * FROM paper_fi_lots").fetchone()) == preseed
        assert tuple(db.execute("SELECT * FROM paper_fills").fetchone()) == prebuy
        assert [tuple(r) for r in db.execute("SELECT cause,due_at,attempts FROM paper_exit_intents")] == [
            ("STOP_PAPER", DUE, 2)]
        assert snapshot_at(db, PAPER, BEFORE).residual_nominal == 100
        assert position_at(db, PAPER, BEFORE).residual_nominal == 100
        assert snapshot_at(db, PAPER, AT) is None and position_at(db, PAPER, AT) is None
        assert spot.positions_at(db, BEFORE)[0][0]["paper_id"] == PAPER
        assert spot.positions_at(db, AT) == ([], [])
        assert cash_effect(db, "ARS", AT) == 0 and cash_effects_checked(db, ("ARS",), AT) == {"ARS": 0}
        for table in ("paper_fi_economic_events", "paper_fi_cash_entries", "paper_fi_native_sales",
                      "paper_spot_sales", "paper_sale_receivables"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM paper_events WHERE event_type='PAPER_ADMIN_CANCELLED_NO_MARKET'").fetchone()[0] == 1
        assert db.execute("SELECT label_timestamp FROM paper_learning_samples").fetchone()[0] is None
        with pytest.raises(ValueError, match="INTACT_BUY_LOT_REQUIRED"):
            _seed(db, PAPER)
        for statement in ("UPDATE paper_fi_admin_cancellations SET receipt_sha256='wrong'",
                          "DELETE FROM paper_fi_admin_cancellations",
                          "INSERT OR REPLACE INTO paper_fi_admin_cancellations SELECT * FROM paper_fi_admin_cancellations",
                          "UPDATE paper_positions SET status='OPEN'"):
            with pytest.raises(sqlite3.IntegrityError, match="FI_ADMIN_CANCEL_IMMUTABLE"):
                db.execute(statement)
    assert broker.store.open_positions() == broker.store.recent_closed() == []
    assert broker._cash(BEFORE) == invested
    assert broker._cash(AT) == broker._cash(AFTER) == Decimal("1000")
    assert broker._cash(AFTER, "USD") == 0
    with pytest.raises(ValueError, match="CASH_CLOCK_ROLLBACK"):
        broker._cash(BEFORE, for_execution=True)
    result = broker.mark_equity({}, AT)
    assert result["ARS"]["equity"] == Decimal("1000")


@pytest.mark.parametrize("mutation", [
    "UPDATE paper_positions SET asset_class='BONOS'",
    "UPDATE paper_positions SET net_pnl='0'",
    "UPDATE paper_fi_lots SET seed_sha256='altered'",
    "UPDATE paper_learning_samples SET outcome='LOSS'",
    "UPDATE paper_exit_intents SET state='OPEN'",
    "UPDATE paper_exit_intents SET due_at='2026-10-29T21:00:00+00:00'",
    "UPDATE paper_exit_triggers SET cause='TAKE_PROFIT_PAPER'",
    "INSERT INTO paper_fi_economic_events VALUES(NULL,'PAPER-AL30','e','o','COUPON','{}','s','s','2026-10-27T18:00:00+00:00',NULL)",
    "INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage) SELECT paper_id,source,'SELL_SIMULATED',filled_at,'10',price,costs,slippage FROM paper_fills",
])
def test_unsafe_or_partial_lot_never_produces_receipt(broker, mutation):
    with closing(broker.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(mutation)
        before = db.total_changes
        with pytest.raises(ValueError):
            plan(db, PAPER, AT)
        assert db.total_changes == before
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone()


def test_guarded_transaction_plan_clock_authority_and_rollback(broker):
    with closing(broker.store.connect()) as db:
        p = plan(db, PAPER, AT)
        with pytest.raises(ValueError, match="TRANSACTION_REQUIRED"):
            apply(db, p)
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="CLOCK"):
            plan(db, PAPER, DUE)
        with pytest.raises(ValueError, match="AUTHORITY_TARGET"):
            cancel(db, PAPER, AT, authority(p), expected_plan_sha256="f" * 64)
        db.execute("UPDATE paper_learning_samples SET features_json='changed'")
        with pytest.raises(ValueError, match="EXPECTED_PLAN_CHANGED"):
            apply(db, p)
        db.rollback()
        db.execute("BEGIN IMMEDIATE")
        apply(db, p)
        db.rollback()
        assert db.execute("SELECT status FROM paper_positions").fetchone()[0] == "OPEN"
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone()


def test_corrupted_terminal_evidence_fails_even_for_past_cut(broker):
    with closing(broker.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        p = plan(db, PAPER, AT)
        apply(db, p)
        db.execute("UPDATE paper_exit_intents SET cause='EOD_PAPER'")
        for audit in (lambda: validate(db, PAPER), lambda: spot.positions_at(db, BEFORE),
                      lambda: position_at(db, PAPER, BEFORE), lambda: snapshot_at(db, PAPER, AT)):
            with pytest.raises(ValueError):
                audit()


def test_active_witness_rejected_and_retired_scope_bound(broker):
    with closing(broker.store.connect()) as db, db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO paper_fi_sale_witness_handoff VALUES(?,?,?,?,?,?)",
                   (PAPER, "synthetic-decision", "a"*64, "PENDING", None, "pending"))
        with pytest.raises(ValueError, match="ACTIVE_SALE_WITNESS"):
            plan(db, PAPER, AT)
        db.execute("UPDATE paper_fi_sale_witness_handoff SET state='REPLAN'")
        p = plan(db, PAPER, AT)
        assert p["retired_witness"]["state"] == "REPLAN"
        db.execute("UPDATE paper_fi_sale_witness_handoff SET scope_sha256=?", ("b"*64,))
        with pytest.raises(ValueError, match="EXPECTED_PLAN_CHANGED"):
            apply(db, p)


def test_physical_shape_max_hold_no_trigger_no_witness_preserves_cause(broker):
    """Observed eligible shape: MAX_HOLD_PAPER, unlabeled, no price trigger."""
    with closing(broker.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM paper_exit_triggers")
        db.execute("UPDATE paper_exit_intents SET cause='MAX_HOLD_PAPER'")
        p = plan(db, PAPER, AT)
        assert p["trigger"] is p["retired_witness"] is None
        receipt = apply(db, p)
        assert receipt["plan"]["intent"] == {"state": "EXIT_PENDING_MARKET_CLOSED",
                                            "cause": "MAX_HOLD_PAPER", "due_at": DUE}
        assert validate(db, PAPER) == receipt
        assert db.execute("SELECT cause FROM paper_exit_intents").fetchone()[0] == "MAX_HOLD_PAPER"
        assert db.execute("SELECT label_timestamp FROM paper_learning_samples").fetchone()[0] is None
    assert broker._cash(BEFORE) == Decimal("899.39")
    assert broker._cash(AT) == Decimal("1000")
