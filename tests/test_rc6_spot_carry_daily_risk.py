"""Daily loss is the change since the prior PAPER reference, including the gap."""
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker, PaperStore
from rc6_spot_carry import _persist
from test_daily_risk_outbox_v17 import seed_closed
from test_production_paper_v1634 import partial_spot


TODAY = "2026-08-28T11:02:00-03:00"
OPENED = "2026-08-27T11:00:00-03:00"


def receipt(db, p, mark, *, day="2026-08-27", following="2026-08-28"):
    _persist(db, p, dict(evaluated_at=day + "T16:50:00-03:00", decision="CARRY",
                          reference_net=str(mark), reason="QUALIFIED",
                          resume_at=following + "T10:30:00-03:00",
                          deadline_at=following + "T11:30:00-03:00"))


def closed(tmp_path, mark, net, *, family="ACCIONES"):
    store = PaperStore(str(tmp_path / "paper.db"))
    seed_closed(store, opened=OPENED, net=str(net))
    with store.connect() as db:
        if family != "ACCIONES":
            db.execute("UPDATE paper_positions SET asset_class=?", (family,))
        if mark is not None:
            p = dict(db.execute("SELECT * FROM paper_positions").fetchone())
            receipt(db, p, mark)
    return PaperBroker(store, initial_cash="10000", initial_cash_by_currency={"USD_MEP": "10000"},
                       daily_loss_pct="1")


@pytest.mark.parametrize("mark,net,state", [
    (0, 45, "READY"), (90, 108, "READY"), (55, -38, "READY"),
    (-150, -130, "READY"),  # Lifetime loss, but the gap was positive.
    (-100, -199, "LATCHED"),  # Exact inclusive budget of 99.
    (150, 30, "LATCHED"),  # Lifetime profit, but the gap exceeded the budget.
])
@pytest.mark.parametrize("family", ["ACCIONES", "CEDEARS"])
def test_gap_from_previous_reference_is_the_daily_result(tmp_path, mark, net, state, family):
    broker = closed(tmp_path, mark, net, family=family)
    result = broker.daily_risk.evaluate(TODAY)
    row = result["ARS"]
    assert row["state"] == state
    assert Decimal(row["baseline_equity"]) == 10000 + mark
    assert Decimal(row["last_equity"]) == 10000 + net
    assert Decimal(row["daily_pnl"]) == net - mark
    assert Decimal(row["loss_budget"]) == Decimal(10000 + mark) / 100
    assert result["USD_MEP"]["state"] == "READY"
    assert Decimal(result["USD_MEP"]["daily_pnl"]) == 0
    if state == "LATCHED":
        seed_closed(broker.store, key="recovery", net="1000")
        restarted = PaperBroker(PaperStore(broker.store.path), initial_cash="10000", daily_loss_pct="1")
        again = restarted.daily_risk.evaluate(TODAY)["ARS"]
        assert again["state"] == "LATCHED" and again["latched_at"] == row["latched_at"]
        assert Decimal(again["daily_pnl"]) > 0
        with broker.store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM paper_events WHERE event_type='PAPER_DAILY_LOSS'").fetchone()[0] == 1


@pytest.mark.parametrize("fault", ["absent", "changed", "lost_event", "lost_after_snapshot"])
def test_missing_or_inconsistent_prior_mark_never_enables_admission(tmp_path, fault):
    broker = closed(tmp_path, None if fault == "absent" else 10, 50)
    if fault == "lost_after_snapshot":
        assert broker.daily_risk.evaluate(TODAY)["ARS"]["state"] == "READY"
    with broker.store.connect() as db:
        if fault == "changed":
            db.execute("UPDATE paper_spot_carry SET reference_net='0'")
        elif fault in {"lost_event", "lost_after_snapshot"}:
            db.execute("DELETE FROM paper_events WHERE event_type='PAPER_SPOT_CARRY'")
    row = broker.daily_risk.evaluate(TODAY)["ARS"]
    assert row["state"] == "BASELINE_UNAVAILABLE" and row["daily_pnl"] is None
    assert broker.daily_risk.admission_error("ARS", TODAY) == "DAILY_RISK_BASELINE_UNAVAILABLE"
    assert broker.daily_risk.evaluate("2026-08-31T10:45:00-03:00")["ARS"]["state"] == "READY"


def test_open_then_two_partial_lots_use_the_reference_once(partial_spot):
    broker, p, _, sell = partial_spot(daily_loss_pct="1")
    with broker.store.connect() as db:
        receipt(db, p, "-250", day="2026-08-25", following="2026-08-26")
    # A stale quote cannot mark the position. Its previous net remains fixed.
    risk = broker.daily_risk
    stale = risk.evaluate("2026-08-26T10:25:00-03:00")["ARS"]
    assert stale["state"] == "STALE_MARKS" and Decimal(stale["baseline_equity"]) == 9750
    first = sell(1440, "40", "69")
    assert broker._close(p, first, "TEST_PARTIAL")
    row = risk.evaluate(first.observed_at, quotes={p["symbol"]: first})["ARS"]
    assert row["state"] == "READY"
    assert Decimal(row["daily_pnl"]) == Decimal(row["last_equity"]) - 9750
    remaining = broker.store.open_positions()[0]
    assert Decimal(remaining["quantity"]) == 6
    final = sell(1441, "100", "79")
    assert broker._close(remaining, final, "TEST_FINAL")
    row = risk.evaluate(final.observed_at)["ARS"]
    assert row["state"] == "READY"
    assert Decimal(row["daily_pnl"]) == Decimal(broker.store.recent_closed()[0]["net_pnl"]) + 250


def test_realized_gap_on_partial_sale_latches_even_when_the_remainder_recovers(partial_spot):
    broker, p, _, sell = partial_spot(daily_loss_pct="1")
    with broker.store.connect() as db:
        receipt(db, p, "60", day="2026-08-25", following="2026-08-26")
    # Simulate a restart before the first risk read of the day, after the partial.
    risk, broker.daily_risk = broker.daily_risk, None
    assert broker._close(p, sell(1440, "40", "80"), "TEST_PARTIAL")
    recovery = sell(1441, "100", "145")
    row = risk.evaluate(recovery.observed_at, quotes={p["symbol"]: recovery})["ARS"]
    assert Decimal(row["baseline_equity"]) == 10060
    assert Decimal(row["daily_pnl"]) > 0
    with broker.store.connect() as db:
        net = Decimal(db.execute("SELECT net_pnl FROM paper_spot_sales").fetchone()[0])
        assert net > -Decimal(row["loss_budget"]) >= net - 24
    assert row["state"] == "LATCHED"


def test_same_bid_on_both_sides_of_midnight_does_not_create_a_tick_gap(partial_spot):
    from dataclasses import replace
    from bs_instrument_contracts import InstrumentContract
    from rc6_spot_horizon import _net_bid_mark

    broker, p, _, sell = partial_spot(daily_loss_pct="1")
    grid = InstrumentContract(p["symbol"], p["asset_class"], p["currency"], p["market"],
                              p["settlement"], Decimal("1"), Decimal("1"), "TEST",
                              price_tick=".50", price_tick_source="TEST")
    previous = replace(sell(350, "1000", "103.10"), contract=grid)
    with broker.store.connect() as db:
        net = _net_bid_mark(db, broker, p, previous, previous.observed_at, intraday=False)["net_mark"]
        receipt(db, p, net, day="2026-08-25", following="2026-08-26")
    today = replace(sell(1440, "1000", "103.10"), contract=grid)
    row = broker.daily_risk.evaluate(today.observed_at, quotes={p["symbol"]: today})["ARS"]
    assert row["state"] == "READY" and Decimal(row["daily_pnl"]) == 0


@pytest.mark.parametrize("mark,net,loss", [(150, 80, 70), (-150, -130, 0), (-110, -130, 20)])
def test_capacity_consumes_today_loss_only_and_does_not_offset_winning_sales(tmp_path, mark, net, loss):
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    broker = closed(tmp_path, mark, net)
    seed_closed(broker.store, key="other_loss", net="-10")
    seed_closed(broker.store, key="other_gain", net="200")
    snapshot = portfolio_capacity(broker, "ARS", TODAY)
    assert snapshot.realized_loss_consumed == loss + 10
    assert snapshot.open_stop_risk == 0
    assert snapshot.baseline_equity == 10000 + mark


@pytest.mark.parametrize("mark", ["30", "0", "-30"])
def test_capacity_reserves_each_partial_once_and_keeps_original_stop_floor(partial_spot, mark):
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity, position_stop_risk
    broker, p, _, sell = partial_spot(daily_loss_pct="2")
    with broker.store.connect() as db:
        receipt(db, p, mark, day="2026-08-25", following="2026-08-26")
    q = sell(1440, "40", "101")
    assert broker._close(p, q, "TEST_PARTIAL")
    snapshot = portfolio_capacity(broker, "ARS", q.observed_at, quotes={p["symbol"]: q})
    with broker.store.connect() as db:
        opened, realized = broker._positions_at(q.observed_at, db)
        assert len(realized) == len(opened) == 1
        reserve = position_stop_risk(broker, opened[0], connection=db)
        sale = Decimal(realized[0]["net_pnl"])
    assert snapshot.baseline_equity == 10000 + Decimal(mark)
    assert snapshot.open_stop_risk == reserve + max(0, Decimal(mark) * 6 / 10)
    assert snapshot.realized_loss_consumed == max(0, Decimal(mark) * 4 / 10 - sale)


def test_capacity_fails_closed_on_missing_reference(tmp_path):
    from dh_paper_dynamic_risk_gate_hf6 import (ConcurrentRiskGateError, portfolio_capacity,
                                                realized_losing_fills_today)
    broker = closed(tmp_path, None, 30)
    with pytest.raises(ConcurrentRiskGateError, match="DAILY_RISK_BASELINE_UNAVAILABLE"):
        portfolio_capacity(broker, "ARS", TODAY)
    with broker.store.connect() as db, pytest.raises(ConcurrentRiskGateError, match="BASELINE_UNAVAILABLE"):
        realized_losing_fills_today(broker, "ARS", TODAY, connection=db)


def test_schema_and_heartbeat_release_every_owned_handle_before_snapshot(tmp_path, monkeypatch):
    """A later garbage collection must not checkpoint the WAL during risk reads."""
    import sqlite3
    from contextlib import closing

    path = str(tmp_path / "paper.db")
    held = []
    connect = PaperStore.connect

    def trace(self):
        connection = connect(self)
        held.append(connection)  # Reproduce the open handles without relying on GC timing.
        return connection

    monkeypatch.setattr(PaperStore, "connect", trace)
    store = PaperStore(path)
    store.state(real_orders_sent=0, process_state="READY")
    assert held
    for connection in held:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
    with closing(connect(store)) as connection:
        assert tuple(connection.execute("SELECT process_state,real_orders_sent FROM observer_state").fetchone()) == ("READY", 0)
        assert connection.execute("SELECT COUNT(*) FROM paper_spot_carry").fetchone()[0] == 0
