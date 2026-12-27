"""Native factual funnel, custody and realized-ledger successors.

Removed synthetic preopen/discovery/retention funnel strata are historical
only. Current decision evidence is keyed by exact identity and immutable
native receipt, not reconstructed as a second observer.
"""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from be_paper_engine import PaperStore
from bs_instrument_contracts import InstrumentContract
from rc6_native_entry_evidence import native_entry_snapshot
from rc6_paper_family_lifecycle import FamilyPaperExecutor, future_positions, future_cash_effect
from rc6_performance.metrics import decision_funnel
from rc6_performance.costs import realized_round_trip_cost

START = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)


def snapshot(at, key="native-1", *, economics=True, risk="APPROVE", action="BUY", currency="ARS"):
    quote = {"symbol": "A", "asset_class": "ACCIONES", "settlement": "A-24HS", "currency": currency, "market": "BYMA",
        "last": "100", "bid": "100", "ask": "100.2", "bid_size": "100", "ask_size": "100",
        "book_at": at.isoformat(), "trade_at": at.isoformat(), "observed_at": at.isoformat(), "metadata_source": "PPI_NATIVE_FIXTURE"}
    payload = native_entry_snapshot(decision_key=key, quote=quote, action=action, score=".72", reason="NATIVE_FIXTURE",
        strategy_id="SPOT_MOMENTUM_BASELINE", strategy_version="spot-v1", signal_at=at.isoformat(),
        decision_at=(at+timedelta(seconds=1)).isoformat(), configuration_fingerprint="native-config",
        entry_signal_inputs={"schema": "rc6.native-entry-signal-input.v1", "momentum": ".006", "samples": 8},
        economics={"passed": economics, "net_reward_risk": "2"} if economics is not None else None)
    payload["decision"].update(patrimonial_gate=risk, final_result="OPENED_SIMULATED", paper_id="p1")
    return payload




def position(store, at, *, paper_id="p1", currency="ARS"):
    data = {"paper_id": paper_id, "source": "PAPER_NATIVE_FIXTURE", "strategy_version": "spot-v1", "symbol": "A",
        "asset_class": "ACCIONES", "settlement": "A-24HS", "status": "OPEN", "quantity": "1", "entry_price": "100.2",
        "entry_cost": ".1", "stop_price": "99", "target_price": "110", "opened_at": at.isoformat(), "currency": currency,
        "market": "BYMA", "features_json": json.dumps({"performance_lineage": {"strategy_id": "SPOT_MOMENTUM_BASELINE"}})}
    with store.connect() as c:
        c.execute("INSERT INTO paper_positions("+",".join(data)+") VALUES("+",".join("?" for _ in data)+")", tuple(data.values()))


def fill(store, at, *, paper_id="p1", side="BUY_SIMULATED", quantity="1", price="100.2", costs=".1"):
    with store.connect() as c:
        c.execute("INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage) VALUES(?,?,?,?,?,?,?,'0')",
            (paper_id, "PAPER_NATIVE_FIXTURE", side, at.isoformat(), quantity, price, costs))


def close(store, at, *, paper_id="p1"):
    with store.connect() as c:
        c.execute("UPDATE paper_positions SET status='CLOSED',closed_at=?,exit_price='105',exit_cost='.1',gross_pnl='4.8',net_pnl='4.6',close_reason='EOD_PAPER' WHERE paper_id=?",
            (at.isoformat(), paper_id))


def dlr():
    return InstrumentContract("DLR/OCT26", "FUTUROS", "ARS", "A3", "INMEDIATA", Decimal("1000"), Decimal("1"),
        "PPI_PRIMARY+A3_OFFICIAL:TEST:v1", expires_at="2026-10-30T15:00:00-03:00", minimum_quantity=Decimal(1),
        paper_margin_policy="CONSERVATIVE_NOTIONAL_RATE", paper_margin_rate=Decimal(1), underlying="DOLAR_A3500")


def test_native_decisions_preserve_identity_lineage_and_distinct_receipts():
    at = START + timedelta(minutes=2)
    one = snapshot(at)
    two = snapshot(at, "native-2", economics=False, risk="DENY", currency="USD")
    two["decision"].update(final_result="BLOCKED", reason_code="NATIVE_RISK_BLOCKED", paper_id=None)
    three = snapshot(at, "native-3", economics=None, risk="NOT_EVALUATED", action="HOLD")
    three["decision"].update(final_result="OBSERVED_NATIVE_SIGNAL", paper_id=None)
    report = decision_funnel([one, one, two, three])
    assert report["decisions"] == 3 and report["observed_identities"] == 2
    assert report["stages"]["BUY_CANDIDATE"] == 2 and report["stages"]["OPENED"] == 1
    assert report["stages"]["REJECTED"] == 1 and report["rejection_reasons"]["NATIVE_RISK_BLOCKED"] == 1
    assert {row["identity"][3] for row in report["lineage"]} == {"ARS", "USD"}
    assert report["signal_opportunities"] == "NO_VERIFICADO"
    assert all(row["configuration_fingerprint"] == "native-config" for row in report["lineage"])


def test_closed_native_spot_fill_reconciliation_and_currency_separation(tmp_path):
    store = PaperStore(str(tmp_path / "source.db"))
    at = START + timedelta(minutes=2)
    position(store, at)
    fill(store, at, quantity=".4"); fill(store, at, quantity=".6")
    closed = at + timedelta(seconds=10)
    fill(store, closed, side="SELL_SIMULATED", quantity=".5", price="105", costs=".05")
    fill(store, closed, side="SELL_SIMULATED", quantity=".5", price="105", costs=".05")
    close(store, closed)
    with store.connect() as db:
        db.execute("UPDATE paper_fills SET costs='.05' WHERE side='BUY_SIMULATED'")
        state = dict(db.execute("SELECT * FROM paper_positions WHERE paper_id='p1'").fetchone())
        fills = [dict(row) for row in db.execute("SELECT * FROM paper_fills WHERE paper_id='p1' ORDER BY id")]
    totals = realized_round_trip_cost(state, fills)
    assert totals["net"] == Decimal("4.6") and totals["costs"] == Decimal(".2") and totals["currency"] == "ARS"
    with pytest.raises(ValueError, match="FILL_QUANTITY_RECONCILIATION"):
        realized_round_trip_cost(state, fills[:-1])
    with pytest.raises(ValueError, match="FILL_IDENTITY_OR_DUPLICATE"):
        realized_round_trip_cost(state, fills + [fills[0]])
    with pytest.raises(ValueError, match="FILL_IDENTITY_MISMATCH"):
        realized_round_trip_cost(state, [fills[0] | {"currency": "USD"}, *fills[1:]])


def test_native_future_cash_variation_reconciles_once_and_contract_tamper_fails(tmp_path):
    store = PaperStore(str(tmp_path / "source.db"))
    executor = FamilyPaperExecutor(store)
    contract = dlr()
    at = START + timedelta(minutes=2)
    executor.open_future(contract, lifecycle_id="future-1", event_id="future-open", entry_price="1500", quantity="1", entry_cost="100",
        occurred_at=at.isoformat(), book_at=at.isoformat())
    var_at = at + timedelta(minutes=30)
    executor.mark_future(contract, lifecycle_id="future-1", event_id="variation", mark_price="1510", book_at=var_at.isoformat(),
        occurred_at=var_at.isoformat(), settlement=True)
    closed = at + timedelta(hours=1)
    args = dict(lifecycle_id="future-1", event_id="future-close", exit_price="1520", exit_cost="100", book_at=closed.isoformat(),
        occurred_at=closed.isoformat(), reason="EOD_PAPER")
    executor.close_future(contract, **args)
    assert future_cash_effect(store, "ARS", closed) == Decimal("19800")
    current, = future_positions(store, as_of=closed)
    assert current["status"] == "CLOSED" and Decimal(current["realized_pnl"]) == Decimal("19800")
    executor.close_future(contract, **args)
    assert future_cash_effect(store, "ARS", closed) == Decimal("19800")
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0
        detail = json.loads(db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE event_id='future-open'").fetchone()[0])
        detail["financial_contract"]["currency"] = "USD"
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json=? WHERE event_id='future-open'", (json.dumps(detail),))
    with pytest.raises(ValueError, match="FUTURES_OPEN_CONTRACT_EVENT_MISMATCH"):
        future_positions(store, as_of=closed)
