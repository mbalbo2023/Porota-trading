"""One spot projection per capacity check, after the independent daily gate."""
from contextlib import closing
from datetime import datetime
from decimal import Decimal

import pytest

import dh_paper_dynamic_risk_gate_hf6 as risk
from be_paper_engine import PaperBroker, PaperStore
from de_concurrent_risk_capacity_hf6 import capacity
from test_daily_risk_outbox_v17 import seed_closed
import test_production_paper_v1634 as paper_fixtures


AT = datetime.fromisoformat("2026-08-28T11:02:00-03:00")
partial_spot = paper_fixtures.partial_spot


@pytest.fixture
def book(tmp_path):
    store = PaperStore(str(tmp_path / "capacity.db"))
    seed_closed(store, key="loser", net="-37")
    seed_closed(store, key="winner", net="200")
    seed_closed(store, key="other", currency="USD_MEP", net="-5")
    return PaperBroker(store, initial_cash_by_currency=dict.fromkeys(
        ("ARS", "USD", "USD_MEP", "USD_CCL"), "10000"),
        daily_loss_pct="3", daily_soft_stop_pct="2")


def independent(broker, at, candidate, quotes=None):
    """Reference calculation with the two independent public ledger readers."""
    with closing(broker.store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = broker.daily_risk.evaluate(at, connection=db, quotes=quotes)["ARS"]
        assert row["state"] == "READY"
        loss = risk.realized_losing_fills_today(broker, "ARS", at, connection=db)
        reserve = risk.open_stop_risk(broker, "ARS", at, connection=db)
        db.rollback()
    return capacity(baseline_equity=row["baseline_equity"],
                    soft_stop_pct=broker.daily_risk.soft_limit_pct,
                    realized_loss_consumed=loss, open_stop_risk=reserve,
                    candidate_stop_risk=candidate)


def count_walks(monkeypatch):
    calls = []
    original = risk.spot_ledger.positions_at

    def walk(db, at):
        calls.append((db, db.in_transaction, at))
        return original(db, at)

    monkeypatch.setattr(risk.spot_ledger, "positions_at", walk)
    return calls


@pytest.mark.parametrize("preview,candidate", [(True, 163), (False, 164)])
def test_two_walks_match_independent_gates_without_netting_gains(book, monkeypatch, preview, candidate):
    reference = independent(book, AT, candidate)
    calls = count_walks(monkeypatch)
    with closing(book.store.connect()) as db, db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        if not preview:
            db.execute("BEGIN IMMEDIATE")
        result = risk.portfolio_capacity(book, "ARS", AT, candidate_risk=candidate,
                                         connection=None if preview else db)
        assert result == reference
        assert result.realized_loss_consumed == 37 and result.open_stop_risk == 0
        assert result.admitted is (candidate == 163)
        assert len(calls) == 2  # DailyRisk first, then losses and reserves together.
        conn = calls[0][0] if preview else db
        assert calls == [(conn, True, AT)] * 2
        assert db.in_transaction is (not preview)
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_partial_loss_and_remaining_reserve_are_detached(partial_spot, monkeypatch):
    broker, position, _, sell = partial_spot(daily_loss_pct="2")
    quote = sell(1, "40", "97")
    assert broker._close(position, quote, "TEST_PARTIAL")
    quotes = {position["symbol"]: quote}
    expected = independent(broker, quote.observed_at, 1, quotes)
    assert expected.realized_loss_consumed > 0 and expected.open_stop_risk > 0
    produced = []
    project = risk.spot_ledger.positions_at
    reference = risk._prior_spot_net

    def walk(db, at):
        rows = project(db, at)
        produced.append(rows[0])
        return rows

    def inspect(db, row, start):
        if "sale_fill_id" in row:
            # A retained producer reference must not change the pending reserve.
            produced[-1][0]["quantity"] = "0"
        return reference(db, row, start)

    monkeypatch.setattr(risk.spot_ledger, "positions_at", walk)
    monkeypatch.setattr(risk, "_prior_spot_net", inspect)
    result = risk.portfolio_capacity(broker, "ARS", quote.observed_at, candidate_risk=1, quotes=quotes)
    assert result == expected
    assert len(produced) == 2 and produced[-1][0]["quantity"] == "0"


def test_no_reuse_across_same_clock_savepoint_or_new_day(book):
    with closing(book.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        first = risk.portfolio_capacity(book, "ARS", AT, connection=db)
        db.execute("SAVEPOINT damaged")
        db.execute("UPDATE paper_fills SET costs='1' WHERE paper_id='winner' AND side='SELL_SIMULATED'")
        with pytest.raises(risk.ConcurrentRiskGateError, match="DAILY_RISK_INVALID_LEDGER"):
            risk.portfolio_capacity(book, "ARS", AT, connection=db)
        db.execute("ROLLBACK TO damaged")
        db.execute("RELEASE damaged")
        assert risk.portfolio_capacity(book, "ARS", AT, connection=db) == first
        next_day = risk.portfolio_capacity(book, "ARS", "2026-08-29T03:00:00+00:00", connection=db)
        assert next_day.realized_loss_consumed == 0 and next_day.baseline_equity == 10163
        with pytest.raises(risk.ConcurrentRiskGateError, match="DAILY_RISK_CLOCK_ROLLBACK"):
            risk.portfolio_capacity(book, "ARS", AT, connection=db)


def test_autocommit_keeps_independent_reads(book, monkeypatch):
    calls = count_walks(monkeypatch)
    with closing(book.store.connect()) as db:
        db.isolation_level = None
        assert risk.portfolio_capacity(book, "ARS", AT, connection=db).realized_loss_consumed == 37
        assert calls == [(db, False, AT)] * (len(book.initial_balances) + 2)


@pytest.mark.parametrize("stage", ["projection", "loss", "transaction"])
def test_changed_snapshot_cannot_supply_capacity_or_commit_a_stray_write(book, monkeypatch, stage):
    original = risk.spot_ledger.positions_at
    reference = risk._prior_spot_net
    walks = 0

    def damage(db):
        db.execute("UPDATE paper_fills SET costs='9' WHERE paper_id='winner' AND side='SELL_SIMULATED'")

    def walk(db, at):
        nonlocal walks
        walks += 1
        rows = original(db, at)
        if stage == "projection" and walks == 2:
            damage(db)
        return rows

    def drift(db, row, start):
        if stage == "loss":
            damage(db)
        if stage == "transaction":
            db.rollback()
        return reference(db, row, start)

    monkeypatch.setattr(risk.spot_ledger, "positions_at", walk)
    monkeypatch.setattr(risk, "_prior_spot_net", drift)
    with pytest.raises(risk.ConcurrentRiskGateError, match="CONCURRENT_RISK_PROJECTION_CHANGED"):
        risk.portfolio_capacity(book, "ARS", AT, candidate_risk=1)
    with closing(book.store.connect()) as db:
        fee = db.execute("""SELECT costs FROM paper_fills
            WHERE paper_id='winner' AND side='SELL_SIMULATED'""").fetchone()[0]
        assert Decimal(fee) == 0
        if stage != "transaction":
            assert db.execute("SELECT state FROM paper_daily_risk WHERE currency='ARS'").fetchone()[0] == "READY"


def test_reserve_write_cannot_leak_or_rollback_the_callers_work(partial_spot, monkeypatch):
    broker, position, quote, _ = partial_spot()
    reserve = risk.position_stop_risk

    def drift(owner, row, **kwargs):
        result = reserve(owner, row, **kwargs)
        kwargs["connection"].execute("UPDATE paper_positions SET target_price='0' WHERE paper_id=?",
                                     (row["paper_id"],))
        return result

    monkeypatch.setattr(risk, "position_stop_risk", drift)
    with closing(broker.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE paper_positions SET max_favorable='0.01'")
        with pytest.raises(risk.ConcurrentRiskGateError, match="CONCURRENT_RISK_PROJECTION_CHANGED"):
            risk.portfolio_capacity(broker, "ARS", quote.observed_at, connection=db, quotes={quote.symbol: quote})
        assert db.in_transaction
        saved = db.execute("SELECT max_favorable,target_price FROM paper_positions").fetchone()
        assert tuple(saved) == ("0.01", position["target_price"])


def test_preview_retains_hard_loss_latch_and_one_notification(book):
    seed_closed(book.store, key="hard_loss", net="-500")
    for _ in range(2):
        with pytest.raises(risk.ConcurrentRiskGateError, match="DAILY_RISK_LATCHED"):
            risk.portfolio_capacity(book, "ARS", AT)
    with closing(book.store.connect()) as db:
        assert db.execute("SELECT state FROM paper_daily_risk WHERE currency='ARS'").fetchone()[0] == "LATCHED"
        for table, field in (("paper_events", "event_type"), ("paper_notification_outbox", "kind")):
            assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE {field}='PAPER_DAILY_LOSS'").fetchone()[0] == 1
