"""Daily marks stay causal even when the collector wins the WAL writer race."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tests.test_rc6_final_shared_risk import default_native_policy, make_broker, open_ok, spot_quote


CUT = datetime.fromisoformat("2026-12-15T14:17:33.986152+00:00")
BEFORE = CUT - timedelta(microseconds=1)
AFTER = CUT + timedelta(microseconds=1)
IDENTITY = ("GGAL", "ACCIONES", "INMEDIATA", "ARS", "BYMA")


def mark(at=CUT, bid="1100"):
    stamp = at.astimezone(timezone(timedelta(hours=-3))).isoformat()
    return spot_quote(stamp, bid=bid, ask=str(Decimal(bid) + 1))


@pytest.fixture
def held(tmp_path, default_native_policy):
    clock = [(CUT - timedelta(seconds=5)).isoformat()]
    broker = make_broker(tmp_path, clock)
    open_ok(broker, spot_quote(clock[0]))
    clock[0] = CUT.isoformat()
    return broker


def test_precheck_uses_exact_receipt_at_cutoff_even_after_a_later_writer(held):
    held.store.add_quote(mark(BEFORE, "1001"))
    held.store.add_quote(mark())
    expected = held.daily_risk.evaluate(CUT)["ARS"]
    assert expected["state"] == "READY" and Decimal(expected["daily_pnl"]) > 0
    held.store.add_quote(mark(AFTER, "900"))
    assert held.daily_risk.evaluate(CUT)["ARS"] == expected
    assert held.daily_risk.admission_error("ARS", CUT) == ""
    # The next receipt becomes eligible at its own microsecond, never sooner.
    assert Decimal(held.daily_risk.evaluate(AFTER)["ARS"]["daily_pnl"]) < 0


def test_projection_may_replay_a_cut_but_locked_live_admission_cannot_revive_withdrawn_bid(held):
    held.store.add_quote(mark())
    held.store.add_quote(mark(AFTER, "0"))
    with held.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        preview = held.daily_risk.evaluate(CUT, connection=db, projection_only=True)["ARS"]
        assert preview["state"] == "READY"
        evidence = {}
        reason = held.daily_risk.admission_error("ARS", CUT, connection=db, stale_evidence=evidence)
        assert reason == "DAILY_RISK_STALE_MARKS"
        assert evidence["issues"][0]["reason"] == "RECEIPT_AFTER_LOCKED_CUTOFF"
        assert held.daily_risk.admission_error("ARS", AFTER, connection=db) == reason
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_same_connection_sees_pending_tombstone_and_no_secondary_reader(held, monkeypatch):
    held.store.add_quote(mark())
    with held.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE market_snapshots SET bid='0' WHERE id=(SELECT MAX(id) FROM market_snapshots)")
        monkeypatch.setattr(held.store, "connect", lambda: pytest.fail("daily valuation escaped the writer"))
        row = held.daily_risk.evaluate(CUT, connection=db)["ARS"]
        assert row["state"] == "STALE_MARKS" and row["daily_pnl"] is None
        assert row["stale_marks"]["issues"][0]["reason"] == "BID_ASK_INVALID"


@pytest.mark.parametrize("variant", [
    {"currency": "USD_MEP"}, {"market": "BCBA"}, {"asset_class": "CEDEARS"}, {"settlement": "A-24HS"},
])
def test_homonym_in_scanner_input_never_masks_the_held_variant(held, variant):
    held.store.add_quote(mark())
    expected = held.daily_risk.evaluate(CUT)["ARS"]
    other = replace(mark(bid="300"), **variant)
    held.store.add_quote(other)
    assert held.daily_risk.evaluate(CUT, quotes={"GGAL": other})["ARS"] == expected
    assert held.daily_risk.evaluate(CUT, quotes={IDENTITY: mark(), "GGAL": other})["ARS"] == expected


@pytest.mark.parametrize("key", [IDENTITY, IDENTITY[:3], IDENTITY[0]])
@pytest.mark.parametrize("bad", [None, mark(bid="0"), mark(AFTER), replace(mark(), book_at=None),
                                 replace(mark(), currency=None)])
def test_explicit_bad_quote_cannot_fall_back_to_a_good_stored_bid(held, key, bad):
    held.store.add_quote(mark())
    row = held.daily_risk.evaluate(CUT, quotes={key: bad})["ARS"]
    assert row["state"] == "STALE_MARKS" and row["last_equity"] is None


@pytest.mark.parametrize("bad", [
    mark(bid="0"), replace(mark(), book_at=None), replace(mark(), book_at=AFTER.isoformat()),
    replace(mark(), observed_at="not-a-clock"), replace(mark(), ask=Decimal("1")),
])
def test_last_eligible_id_is_final_even_when_invalid(held, bad):
    held.store.add_quote(mark(BEFORE))
    held.store.add_quote(bad)
    held.store.add_quote(mark(AFTER))
    row = held.daily_risk.evaluate(CUT)["ARS"]
    assert row["state"] == "STALE_MARKS" and row["daily_pnl"] is None
    assert held.daily_risk.admission_error("ARS", CUT) == "DAILY_RISK_STALE_MARKS"


def test_stale_receipt_is_bounded_and_does_not_relabel_a_reused_snapshot(held):
    held.store.add_quote(replace(mark(), book_at=None))
    evidence = {}
    assert held.daily_risk.admission_error("ARS", CUT, stale_evidence=evidence) == "DAILY_RISK_STALE_MARKS"
    assert evidence == {
        "currency": "ARS", "input_at": CUT.isoformat(), "evaluated_at": CUT.isoformat(),
        "reused": False, "truncated": False,
        "issues": [{"origin": "POSITION", "symbol": "GGAL", "reason": "BOOK_TIME_MISSING",
                    "observed_at": mark().observed_at, "book_at": None}],
    }
    reused = held.daily_risk.evaluate(BEFORE)["ARS"]["stale_marks"]
    assert reused["reused"] and reused["input_at"] == BEFORE.isoformat()
    assert reused["evaluated_at"] == CUT.isoformat()
    assert reused["issues"][0]["origin"] == "REUSED_DAILY_RISK"
    assert reused["issues"][0]["symbol"] is None
    held.store.add_quote(mark(AFTER))
    clean = {}
    assert held.daily_risk.admission_error("ARS", AFTER, stale_evidence=clean) == ""
    assert not clean


@pytest.mark.parametrize("first,withdrawal", [(BEFORE, CUT), (CUT, CUT), (CUT, BEFORE)])
def test_locked_explicit_bid_cannot_overrule_a_later_id_withdrawal(held, first, withdrawal):
    held.store.add_quote(mark(first))
    held.store.add_quote(mark(withdrawal, "0"))
    with held.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = held.daily_risk.evaluate(CUT, connection=db, quotes={"GGAL": mark(first)})["ARS"]
        assert row["state"] == "STALE_MARKS"
        assert row["daily_pnl"] is None


def test_future_receipt_scan_is_bounded_under_the_writer_lock(held):
    held.store.add_quote(mark())
    held.store.add_quote(mark(AFTER))
    with held.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        columns = ",".join(row[1] for row in db.execute("PRAGMA table_info(market_snapshots)") if row[1] != "id")
        duplicate = f"""INSERT INTO market_snapshots({columns})
                        SELECT {columns} FROM market_snapshots ORDER BY id DESC LIMIT 1"""
        for _ in range(63):
            db.execute(duplicate)
        assert held.daily_risk.evaluate(CUT, connection=db, projection_only=True)["ARS"]["state"] == "READY"
        db.execute(duplicate)
        row = held.daily_risk.evaluate(CUT, connection=db, projection_only=True)["ARS"]
        assert row["state"] == "STALE_MARKS"
        assert row["stale_marks"]["issues"][0]["reason"] == "MARK_LOOKBACK_LIMIT"


def test_locked_live_clock_reversal_cannot_reuse_ready_after_a_withdrawal(held):
    held.store.add_quote(mark())
    assert held.daily_risk.evaluate(CUT)["ARS"]["state"] == "READY"
    held.store.add_quote(mark(CUT, "0"))
    with held.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        assert held.daily_risk.admission_error("ARS", BEFORE, connection=db).startswith("DAILY_RISK_CLOCK_ROLLBACK")
