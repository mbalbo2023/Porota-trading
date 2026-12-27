"""Release regression. Synthetic admission checks and a separate arithmetic replay."""
from dataclasses import replace
from decimal import Decimal

import pytest

from de_concurrent_risk_capacity_hf6 import capacity
from tests.test_rc6_final_shared_risk import (START, admit, default_native_policy, make_broker, spot_quote)


@pytest.mark.parametrize("symbol,family", [("GGAL", "ACCIONES"), ("AAPL", "CEDEARS")])
def test_equity_synthetic_book_can_still_size_and_commit_with_binding_sector(
        tmp_path, default_native_policy, symbol, family):
    # This exercises the final PAPER admission with synthetic market inputs.
    # Provider identity and the live preopen receipt need their own evidence.
    broker = make_broker(tmp_path, [START])
    quote = replace(spot_quote(symbol=symbol, depth="1000"), asset_class=family)
    result, detail = admit(broker, quote)
    assert result[0], result
    assert Decimal(detail["qty_by_risk"]) >= 1
    assert Decimal(detail["qty_by_cash"]) >= 1
    assert detail["concurrent_risk_locked"]["admitted"] is True
    assert broker.store.open_position(symbol)["asset_class"] == family
    with broker.store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_fills WHERE side='BUY_SIMULATED'").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_december15_shared_risk_replay_distinguishes_signal_and_cash_from_capacity():
    # #226, before TXAR and all thirteen subsequent risk rejections. No fit to prices.
    def with_risk(held, candidate):
        return capacity(baseline_equity="905204.40378", soft_stop_pct="1.5",
                        realized_loss_consumed="7.7379", open_stop_risk=held, candidate_stop_risk=candidate)

    txar = with_risk("12675.05", "890.247")
    assert txar.admitted and txar.soft_stop_budget == Decimal("13578.0660567")
    assert txar.remaining_before_candidate == Decimal("895.2781567")
    assert txar.remaining_after_candidate == Decimal("5.0311567")
    blocked = with_risk(txar.open_stop_risk + txar.candidate_stop_risk, "5.04")
    assert not blocked.admitted and blocked.reason == "CANDIDATE_EXCEEDS_REMAINING_CONCURRENT_RISK"
    assert blocked.remaining_before_candidate == txar.remaining_after_candidate
    assert with_risk(blocked.open_stop_risk, "5.03").admitted
