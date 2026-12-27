"""PAPER issuer payments and ordinary letter exits through the actual supervisor tick."""
import json

import pytest

from bm_exit_supervisor import PositionExitSupervisor
from rc6_fixed_income_paper_model import SCHEMA as MARKET_MODEL
from rc6_fixed_income_paper_strategy import NATIVE_MARKET_EXIT_MODE
from tests import test_rc6_a456_fi_native_maturity_chain as native


letter = native.lot
EVALUATED = "2026-10-30T16:00:03+00:00"


def _broken_book(letter):
    with letter.store.connect() as db:
        db.execute("""INSERT INTO market_snapshots
            (source,observed_at,symbol,asset_class,settlement,last,bid,ask,bid_size,ask_size,
             currency,market,contract_json)
            SELECT source,?,symbol,asset_class,settlement,'100','99','101','100','100',
                   currency,market,'{' FROM paper_positions""", (native.NEXT,))
    position, = letter.store.open_positions()
    with pytest.raises(json.JSONDecodeError):
        letter.store.latest_quote(position)


def _assert_ledger(letter, *, closed, payments):
    with letter.store.connect() as db:
        assert db.execute("SELECT status FROM paper_positions").fetchone()[0] == (
            "CLOSED" if closed else "OPEN")
        assert db.execute("SELECT count(*) FROM paper_fi_native_maturities").fetchone()[0] == int(closed)
        assert db.execute("SELECT count(*) FROM paper_fi_cash_entries").fetchone()[0] == payments
        assert [r[0] for r in db.execute("SELECT side FROM paper_fills")] == ["BUY_SIMULATED"]
        assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state").fetchone()) == (
            "PRODUCTION_PAPER", 0)


def test_tick_closes_paid_reviewed_letter_once_despite_corrupt_book(letter):
    native.paid(letter)
    _broken_book(letter)
    broker = native.broker(letter)
    cash = broker._cash(as_of=EVALUATED, currency="ARS")
    clocks = iter((native.NEXT, EVALUATED, EVALUATED))
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: next(clocks))
    result, = supervisor.tick()
    assert (result.state, result.cause) == ("CLOSED", "FI_NATIVE_MATURITY_REVIEWED")
    with letter.store.connect() as db:
        assert db.execute("SELECT closed_at FROM paper_positions").fetchone()[0] == EVALUATED
        assert tuple(db.execute("SELECT state,heartbeat_at FROM paper_supervisor_state").fetchone()) == (
            "RUNNING", native.NEXT)
    assert supervisor.tick() == []
    assert broker._cash(as_of=EVALUATED, currency="ARS") == cash
    _assert_ledger(letter, closed=True, payments=1)


@pytest.mark.parametrize("amount", [None, "30", "100"])
def test_tick_needs_full_payment_and_independent_review(letter, amount):
    if amount:
        letter._book(redeemed=amount)
    schedule = letter._review()["issuer_schedule"]
    native.add_exit_plan(letter, {"issuer_sha256": schedule["source_sha256"],
                                  "issuer_source_reference": schedule["source_reference"]})
    _broken_book(letter)
    broker = native.broker(letter)
    cash = broker._cash(as_of=native.NEXT, currency="ARS")
    result, = PositionExitSupervisor(broker, clock_fn=lambda: native.NEXT).tick()
    assert (result.state, result.reason) == ("OPEN", "FI_MATURITY_OFFICIAL_EVENT_RECEIPT_PENDING")
    assert broker._cash(as_of=native.NEXT, currency="ARS") == cash
    _assert_ledger(letter, closed=False, payments=int(amount is not None))


def _change_plan(letter, **changes):
    with letter.store.connect() as db:
        features = json.loads(db.execute("SELECT features_json FROM paper_positions").fetchone()[0])
        features["fixed_income_exit_plan"].update(changes)
        db.execute("UPDATE paper_positions SET features_json=?", (json.dumps(features),))


def test_tick_rechecks_revocation_under_the_terminal_writer_lock(letter, monkeypatch):
    native.paid(letter)
    _broken_book(letter)
    api = native.terminal_api()
    apply = api.apply_reviewed_maturity

    def revoke(*args, **kwargs):
        _change_plan(letter, revoked=True)
        return apply(*args, **kwargs)

    monkeypatch.setattr(api, "apply_reviewed_maturity", revoke)
    result, = PositionExitSupervisor(native.broker(letter), clock_fn=lambda: native.NEXT).tick()
    assert result.state == "WATCH_FI_NATIVE_LEDGER_BLOCKED"
    _assert_ledger(letter, closed=False, payments=1)


@pytest.mark.parametrize("changes", [
    {"paper_model": MARKET_MODEL, "mode": NATIVE_MARKET_EXIT_MODE},
    {"paper_model": MARKET_MODEL}, {"mode": NATIVE_MARKET_EXIT_MODE},
    {"strategy_id": "OTHER"}, {"verified": False}, {"revoked": True},
    {"nominal_rebase_required": False}, {"max_hold_minutes": 30},
])
def test_market_and_ambiguous_plans_still_read_the_book(letter, changes):
    native.paid(letter)
    _change_plan(letter, **changes)
    _broken_book(letter)
    result, = PositionExitSupervisor(native.broker(letter), clock_fn=lambda: native.NEXT).tick()
    assert (result.state, result.reason) == ("WATCH_ERROR", "JSONDecodeError")
    _assert_ledger(letter, closed=False, payments=1)
