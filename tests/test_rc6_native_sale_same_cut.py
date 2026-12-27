"""One witnessed native-sale reconciliation within a pinned call, not a cache."""
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker
from rc6_fixed_income_paper_market_sale import native_partition
import rc6_fixed_income_paper_market_sale as sale
import rc6_fixed_income_portfolio_bridge as bridge
import test_rc6_fi_market_sale_authority as native


@pytest.fixture(params=[1000, 320], ids=["full-sale", "partial-sale"])
def witnessed_sale(tmp_path, monkeypatch, request):
    store, paper_id, key, decision, book, *_ = native.setup(
        tmp_path, monkeypatch, ticker="AL30", family="BONOS", settlement="A-24HS",
        bid_qty=request.param)
    book(30, 100)
    proof = native.authority.attest_market_sale_book2(
        store.path, decision_key=decision, signing_key_path=key, release=native.RELEASE)
    cutoff = (native.AT + 50 * native.MILLISECOND).isoformat()
    broker = PaperBroker(store, initial_cash="1000", daily_loss_pct="5")
    result = native.apply_paper_market_sale(
        store, broker, paper_id=paper_id, applied_at=cutoff, witness=proof)
    return store, broker, paper_id, cutoff, result


def test_pinned_native_partition_reconciles_once_and_matches_independent_walk(
        witnessed_sale, monkeypatch):
    store, _, paper_id, cutoff, _ = witnessed_sale
    original = sale.sale_rows_checked
    calls = []

    def observed(db, pid):
        calls.append((db, pid))
        return original(db, pid)

    monkeypatch.setattr(sale, "sale_rows_checked", observed)
    for cut in (datetime.fromisoformat(cutoff) - timedelta(microseconds=1),
                datetime.fromisoformat(cutoff), datetime.fromisoformat(cutoff) + timedelta(seconds=1)):
        with closing(store.connect()) as db:
            assert not db.in_transaction
            root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()
            independent = native_partition(db, root, cut)
            assert calls == [(db, paper_id), (db, paper_id)]
            calls.clear()
            db.execute("BEGIN IMMEDIATE")
            root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()
            assert native_partition(db, root, cut) == independent
            assert calls == [(db, paper_id)]
            db.rollback()
            calls.clear()


def test_later_native_corruption_is_never_hidden(witnessed_sale):
    store, broker, paper_id, cutoff, result = witnessed_sale
    assert broker.mark_equity({}, as_of=cutoff)["ARS"]["realized_pnl"] == Decimal(result["net_pnl"])
    with closing(store.connect()) as db, db:
        db.execute("UPDATE paper_fills SET costs='999' WHERE paper_id=? AND side='SELL_SIMULATED'",
                   (paper_id,))
    # Both independent and pinned reads must reject the altered native journal.
    for pinned in (False, True):
        with closing(store.connect()) as db:
            if pinned:
                db.execute("BEGIN IMMEDIATE")
            root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()
            with pytest.raises(ValueError, match="FI_NATIVE_SALE_ECONOMIC_RECONCILIATION_FAILED"):
                native_partition(db, root, cutoff)


@pytest.mark.parametrize("defect", ["mutation", "cutoff", "connection", "transaction", "generation"])
def test_same_cut_proof_rejects_invalid_scope(witnessed_sale, monkeypatch, defect):
    store, _, paper_id, cutoff, _ = witnessed_sale
    original = bridge.position_at

    def different_scope(db, pid, cut, *, _native_sales_proof=None):
        assert _native_sales_proof is not None
        if defect == "mutation":
            db.execute("UPDATE paper_positions SET symbol=symbol WHERE paper_id=?", (pid,))
        elif defect == "cutoff":
            cut = datetime.fromisoformat(cut) + timedelta(microseconds=1)
        elif defect == "connection":
            with closing(store.connect()) as other:
                other.execute("BEGIN")
                return original(other, pid, cut, _native_sales_proof=_native_sales_proof)
        elif defect == "transaction":
            db.rollback()
        elif defect == "generation":
            # The same connection reopens a *different* database snapshot,
            # with no local total_changes increment. The generation fences it.
            db.rollback()
            with closing(store.connect()) as other, other:
                other.execute("UPDATE paper_positions SET target_price='98765' WHERE paper_id=?", (pid,))
            db.execute("BEGIN IMMEDIATE")
        return original(db, pid, cut, _native_sales_proof=_native_sales_proof)

    monkeypatch.setattr(bridge, "position_at", different_scope)
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()
        with pytest.raises(ValueError, match="FI_NATIVE_SALE_SAME_CUT_CHANGED"):
            native_partition(db, root, cutoff)


def test_wal_external_commit_does_not_invalidate_the_same_pinned_read_snapshot(
        witnessed_sale, monkeypatch):
    store, _, paper_id, cutoff, _ = witnessed_sale
    original = bridge.position_at

    def concurrent_commit(db, pid, cut, *, _native_sales_proof=None):
        assert _native_sales_proof is not None
        version = db.execute("PRAGMA data_version").fetchone()[0]
        with closing(store.connect()) as other, other:
            other.execute("UPDATE paper_positions SET target_price='98765' WHERE paper_id=?", (pid,))
        assert db.execute("PRAGMA data_version").fetchone()[0] == version
        assert db.execute("SELECT target_price FROM paper_positions WHERE paper_id=?", (pid,)).fetchone()[0] != '98765'
        return original(db, pid, cut, _native_sales_proof=_native_sales_proof)

    monkeypatch.setattr(bridge, "position_at", concurrent_commit)
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()
        native_partition(db, root, cutoff)
        db.rollback()
        assert db.execute("SELECT target_price FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()[0] == '98765'


def test_full_sale_marks_and_risk_keep_exact_values_with_fewer_checks(witnessed_sale, monkeypatch):
    store, broker, paper_id, cutoff, result = witnessed_sale
    if Decimal(result["residual_after"]) != 0:
        return  # partial equivalence is checked above and in native mark tests
    original = sale.sale_rows_checked
    calls = []

    def observed(db, pid):
        calls.append((db, pid))
        return original(db, pid)

    monkeypatch.setattr(sale, "sale_rows_checked", observed)
    risk = broker.daily_risk.evaluate(cutoff)["ARS"]
    assert len(calls) == 1
    assert risk["last_equity"] == "998.760000"
    calls.clear()
    amounts = broker.mark_equity({}, as_of=cutoff)["ARS"]
    assert len(calls) == 5  # previously seven, all other independent walks remain
    assert amounts["cash"] == Decimal("899.39")
    assert amounts["pending_proceeds"] == Decimal("99.37")
    assert amounts["realized_pnl"] == Decimal("-1.24")
    assert amounts["equity"] == Decimal("998.76")
