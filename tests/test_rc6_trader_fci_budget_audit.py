"""Offhost FCI capital-reserve audit, no broker/provider or guest."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import importlib
import json
import sqlite3

import pytest

from rc6_trader_dashboard import views_risk
from rc6_trader_dashboard.projection import Store, Projection
from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
from tests.test_rc6_trader_fci_source_audit import cycle


NOW = datetime(2026,12,27,20,tzinfo=timezone.utc)
DAY = NOW.astimezone(views_risk.TZ).date().isoformat()


@pytest.fixture
def book(tmp_path, monkeypatch):
    for name,value in {"POROTA_RC6_MARKET_PROVIDER":"IOL_REST",
            "PAPER_DAILY_SOFT_STOP_PCT":"2.0", "MAX_DAILY_LOSS_PCT":"2.5",
            "PAPER_FCI_MAX_BUDGET_SHARE":"0.50", "PAPER_FCI_TREASURY_POLICY":"ARS_CLASSIC_T0_REVIEW_V1"}.items():
        monkeypatch.setenv(name,value)
    path=tmp_path/"budget.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT PRIMARY KEY,family TEXT,instrument TEXT,currency TEXT,state TEXT,updated_at TEXT,ledger_total TEXT);
        CREATE TABLE paper_family_lifecycle_events(event_id TEXT PRIMARY KEY,lifecycle_id TEXT,family TEXT,from_state TEXT,to_state TEXT,amount TEXT,occurred_at TEXT,detail_json TEXT);
        CREATE TABLE paper_daily_risk(day,currency,baseline_equity,limit_pct,loss_budget,evaluated_at,state);
        """)
        db.execute("INSERT INTO paper_daily_risk VALUES(?,?,?,?,?,?,?)",
            (DAY,"ARS","200000","2.5","5000",(NOW-timedelta(seconds=10)).isoformat(),"READY"))
        for i in range(3):
            key=FCI_PARKING_PREFIX+"synthetic"+str(i)
            cycle(db,key,i==2)
            # Principal budget does not rely on NAV economics. Use existing
            # lifecycle rows but legacy detail for this targeted producer check.
            db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(key,))
        # One payment occurs after cut, so its redemption remains reserved.
        future=NOW+timedelta(seconds=1)
        db.execute("UPDATE paper_family_lifecycle_events SET occurred_at=? WHERE lifecycle_id=? AND to_state='REDEEMED'",
                   (future.isoformat(),FCI_PARKING_PREFIX+"synthetic2"))
        db.execute("UPDATE paper_family_lifecycle SET updated_at=? WHERE lifecycle_id=?",
                   (future.isoformat(),FCI_PARKING_PREFIX+"synthetic2"))
        # First root is pending; second is held; third redeem requested.
        k=FCI_PARKING_PREFIX+"synthetic0"
        db.execute("DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id=? AND to_state IN ('NAV_APPLIED','SETTLED')",(k,))
        db.execute("UPDATE paper_family_lifecycle SET state='PENDING' WHERE lifecycle_id=?",(k,))
        cycle(db,FCI_PARKING_PREFIX+"paid",True)
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(FCI_PARKING_PREFIX+"paid",))
        cycle(db,"manual-not-auto",False)
    return path


def observe(book, now=NOW):
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with Store(book,now=now) as store:
        return helper.audit_fci_budget(Projection(store))


def test_pending_held_and_unpaid_redemption_over_ceiling(book):
    proof=observe(book)
    assert proof["state"]=="BLOQUEADO"
    assert proof["ceiling_state"]=="OVER_CEILING"
    assert proof["reserve_source_state"]=="OBSERVED"
    assert proof["reserve_projection_state"]=="MATCHED"
    assert proof["budget_projection_state"]=="MATCHED"
    assert proof["active_counts"]=={"pending":1,"held":1,"redeeming":1}
    serialized=json.dumps(proof)
    for secret in ("synthetic","manual-not-auto","200000","3000","1000","1250"):
        assert secret not in serialized


def test_current_date_required_not_historical_projection(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET day='2026-12-26', evaluated_at='2026-12-26T20:00:00+00:00'")
    proof=observe(book)
    assert proof["state"]=="NO_VERIFICADO"
    assert proof["ceiling_state"]=="NO_VERIFICADO"
    assert proof["reserve_projection_state"]=="MATCHED"


def test_paid_release_not_requested_release(book):
    proof=observe(book,NOW+timedelta(seconds=2))
    assert proof["state"]=="OBSERVED"
    assert proof["ceiling_state"]=="AT_CEILING"
    assert proof["active_counts"]=={"pending":1,"held":1,"redeeming":0}


def test_known_over_limit_not_hidden_by_producer_unavailable(book,monkeypatch):
    def unavailable(*args):
        raise ValueError("private synthetic")
    monkeypatch.setattr(views_risk,"_reserved_funds",unavailable)
    proof=observe(book)
    assert proof["state"]=="BLOQUEADO"
    assert proof["ceiling_state"]=="OVER_CEILING"
    assert proof["reserve_projection_state"]=="NO_VERIFICADO"
    assert "private synthetic" not in json.dumps(proof)


@pytest.mark.parametrize("fault", ["missing", "stale", "marks", "future", "bad-loss", "config-drift"])
def test_baseline_and_release_policy_fail_closed(book, monkeypatch, fault):
    with sqlite3.connect(book) as db:
        if fault=="missing": db.execute("DELETE FROM paper_daily_risk")
        elif fault=="stale": db.execute("UPDATE paper_daily_risk SET evaluated_at=?",((NOW-timedelta(seconds=181)).isoformat(),))
        elif fault=="marks": db.execute("UPDATE paper_daily_risk SET state='STALE_MARKS'")
        elif fault=="future": db.execute("UPDATE paper_daily_risk SET evaluated_at=?",((NOW+timedelta(seconds=1)).isoformat(),))
        elif fault=="bad-loss": db.execute("UPDATE paper_daily_risk SET loss_budget='4999'")
        else: monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT","1.5")
    observed=observe(book)
    assert observed["state"]==("BLOQUEADO" if fault in {"bad-loss","config-drift"} else "NO_VERIFICADO")
    assert observed["ceiling_state"]=="NO_VERIFICADO"


def test_projection_mismatch_distinguished_from_breach(book,monkeypatch):
    actual=views_risk._reserved_funds
    monkeypatch.setattr(views_risk,"_reserved_funds",lambda p:{**actual(p),"redeeming":Decimal(0)})
    found=observe(book)
    assert found["reserve_projection_state"]=="MISMATCH"
    assert found["ceiling_state"]=="OVER_CEILING"
    assert found["state"]=="BLOQUEADO"


def test_source_contradiction_zero_payout_not_actual_release(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount='0' WHERE lifecycle_id=? AND to_state='REDEEMED'",
                   (FCI_PARKING_PREFIX+"synthetic2",))
    found=observe(book,NOW+timedelta(seconds=2))
    assert found["reserve_source_state"]=="BLOQUEADO"
    assert found["state"]=="BLOQUEADO"
    assert found["active_counts"] is None


def test_known_over_from_partial_lower_bound(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='100000',loss_budget='2500'")
        db.execute("UPDATE paper_family_lifecycle_events SET amount=NULL WHERE lifecycle_id=? AND to_state='SUBSCRIBE_REQUESTED'",
                   (FCI_PARKING_PREFIX+"synthetic0",))
    found=observe(book)
    assert found["reserve_source_state"]=="NO_VERIFICADO"
    assert found["ceiling_state"]=="OVER_CEILING_LOWER_BOUND"
    assert found["state"]=="BLOQUEADO"


def test_all_active_not_first_page(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='2000000',loss_budget='50000'")
        for i in range(11):
            key=FCI_PARKING_PREFIX+"extra"+str(i)
            cycle(db,key,False)
            db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(key,))
    found=observe(book)
    assert found["state"]=="OBSERVED"
    assert found["active_counts"]=={"pending":1,"held":12,"redeeming":1}
    assert found["ceiling_state"]=="BELOW_CEILING"


def test_measured_empty_and_strict_public_receipt(book):
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with sqlite3.connect(book) as db:
        db.execute("DELETE FROM paper_family_lifecycle")
        db.execute("DELETE FROM paper_family_lifecycle_events")
    found=observe(book)
    assert found["active_counts"]=={"pending":0,"held":0,"redeeming":0}
    assert found["state"]=="OBSERVED" and helper.acceptable_fci_budget(found)
    for tampered in ({**found,"principal":"private"},{**found,"provider_requests":False},
            {**found,"active_counts":{"pending":False,"held":0,"redeeming":0}},
            {**found,"ceiling_state":[]},{**found,"reserve_source_state":[]},
            {**found,"state":"NO_VERIFICADO"},{**found,"ceiling_state":"AT_CEILING","admission_authority":True},
            {**found,"query_only":False},{**found,"ceiling_state":"OVER_CEILING"}):
        assert not helper.acceptable_fci_budget(tampered)


def test_recurring_display_ratio_is_not_false_mismatch(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='900001',loss_budget='22500.025'")
    found=observe(book)
    assert found["budget_projection_state"]=="MATCHED"
    assert found["state"]=="OBSERVED"


def test_unknown_receipt_is_not_promoted(book):
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with sqlite3.connect(book) as db:
        db.execute("DELETE FROM paper_daily_risk")
    found=observe(book)
    assert found["state"]=="NO_VERIFICADO" and helper.acceptable_fci_budget(found)
    assert not helper.acceptable_fci_budget({**found,"state":"OBSERVED"})
    assert not helper.acceptable_fci_budget({**found,"budget_projection_state":"MATCHED"})


def test_expired_deadline_and_snapshot_not_invented(book):
    import time
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with Store(book,now=NOW) as store:
        p=Projection(store)
        held=helper.audit_fci_budget(p,deadline=time.monotonic()-1)
        assert held["state"]=="NO_VERIFICADO" and helper.acceptable_fci_budget(held)
        store.connection.rollback()
        held=helper.audit_fci_budget(p)
        assert held["state"]=="NO_VERIFICADO" and not held["snapshot_transaction"]


def test_orphan_auto_event_not_silently_omitted(book):
    with sqlite3.connect(book) as db:
        db.execute("DELETE FROM paper_family_lifecycle WHERE lifecycle_id=?",(FCI_PARKING_PREFIX+"synthetic0",))
    found=observe(book)
    assert found["reserve_source_state"]=="BLOQUEADO"
    assert found["state"]=="BLOQUEADO"


def test_missing_amount_cannot_create_false_ledger_contradiction(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount=NULL WHERE lifecycle_id=? AND to_state='PENDING'",
                   (FCI_PARKING_PREFIX+"synthetic2",))
    found=observe(book,NOW+timedelta(seconds=2))
    # Paid historical roots are excluded based on positive payment + request.
    # Missing intermediate amount is relevant in an unpaid candidate only.
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount=NULL WHERE lifecycle_id=? AND to_state='PENDING'",
                   (FCI_PARKING_PREFIX+"synthetic1",))
    found=observe(book)
    assert found["reserve_source_state"]=="NO_VERIFICADO"


def test_active_bound_not_zero_invented(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='20000000',loss_budget='500000'")
        for i in range(33):
            key=FCI_PARKING_PREFIX+"cap"+str(i)
            cycle(db,key,False)
            db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(key,))
    found=observe(book)
    assert found["state"]=="NO_VERIFICADO"
    assert found["reserve_source_state"]=="NO_VERIFICADO"
    assert found["active_counts"] is None


def test_wrong_published_principal_cannot_pass_displayed_budget(book,monkeypatch):
    real=views_risk._reserved_funds
    monkeypatch.setattr(views_risk,"_reserved_funds",lambda p:{**real(p),"principal":Decimal(0)})
    found=observe(book)
    assert found["reserve_projection_state"]=="MISMATCH"
    assert found["budget_projection_state"]=="MISMATCH"
    assert found["ceiling_state"]=="OVER_CEILING"
