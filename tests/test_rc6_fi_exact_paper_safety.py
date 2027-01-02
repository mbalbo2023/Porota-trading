"""Synthetic FI transitions must not trust a filtered observer row."""
from contextlib import closing
import pytest

from rc6_fixed_income_event_ledger import record_opening_lot
import test_rc6_fixed_income_native_redemption as redemption
from test_rc6_a456_fi_native_maturity_chain import paid, mature, snapshot
import test_rc6_fixed_income_admin_cancel as admin
from test_rc6_fixed_income_admin_cancel import broker as admin_broker


@pytest.fixture
def fx(request):
    lot = redemption.NativeRedemptionReviewTest("test_bond_full_redemption_review_is_idempotent_and_never_pays_or_closes")
    lot.setUp()
    request.addfinalizer(lot.doCleanups)
    lot._set_family("LETRAS")
    return lot


def corrupt(store, corruption):
    # Simulate physical/schema corruption that ordinary schema constraints avoid.
    # Preserve existing fields and values other than the intended invalid proof.
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("ALTER TABLE observer_state RENAME TO former_observer_state")
        db.execute("CREATE TABLE observer_state AS SELECT * FROM former_observer_state")
        db.execute("DROP TABLE former_observer_state")
        # CREATE TABLE AS SELECT can retain the numeric affinity of the old PK;
        # explicitly remove affinity so a malformed REAL id is not coerced.
        db.execute("ALTER TABLE observer_state RENAME TO numeric_observer_state")
        cols = [row[1] for row in db.execute("PRAGMA table_info(numeric_observer_state)")]
        db.execute("CREATE TABLE observer_state (" + ",".join(cols) + ")")
        db.execute("INSERT INTO observer_state SELECT * FROM numeric_observer_state")
        db.execute("DROP TABLE numeric_observer_state")
        if corruption == "extra":
            db.execute("INSERT INTO observer_state SELECT * FROM observer_state")
            db.execute("UPDATE observer_state SET id=2,real_orders_sent=1 WHERE rowid=2")
        elif corruption == "real_id":
            db.execute("UPDATE observer_state SET id=1.0")
        elif corruption == "real_orders_zero":
            db.execute("UPDATE observer_state SET real_orders_sent=0.0")
        elif corruption == "absent":
            db.execute("DELETE FROM observer_state")
        else:
            raise AssertionError(corruption)


@pytest.mark.parametrize("corruption", ["extra", "real_id", "real_orders_zero", "absent"])
@pytest.mark.parametrize("transition", ["opening", "economic", "review", "terminal"])
def test_fi_transition_rejects_ambiguous_or_nonexact_safety(fx, corruption, transition):
    if transition == "review":
        fx._book()
    elif transition == "terminal":
        approved = paid(fx)
    corrupt(fx.store, corruption)
    before = snapshot(fx)
    with pytest.raises(ValueError, match=r"FI_(LEDGER|REDEMPTION|TERMINAL)_PAPER_SAFETY_REQUIRED"):
        if transition == "opening":
            with closing(fx.store.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                record_opening_lot(db, "PAPER-AL30")
        elif transition == "economic":
            fx._book()
        elif transition == "review":
            fx._apply()
        else:
            mature(fx, approved)
    assert snapshot(fx) == before

@pytest.mark.parametrize("corruption", ["extra", "real_id", "real_orders_zero", "absent"])
@pytest.mark.parametrize("transition", ["plan", "apply"])
def test_fi_admin_requires_exact_paper_state(admin_broker, corruption, transition):
    store = admin_broker.store
    with closing(store.connect()) as db:
        plan = admin.plan(db, admin.PAPER, admin.AT)
    corrupt(store, corruption)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        before = list(db.iterdump())
        with pytest.raises(ValueError, match="FI_ADMIN_CANCEL_PAPER_SAFETY_REQUIRED"):
            if transition == "plan":
                admin.plan(db, admin.PAPER, admin.AT)
            else:
                admin.apply(db, plan)
        assert list(db.iterdump()) == before
