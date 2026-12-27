"""Repricing and cutoff guards for scripts.rc6_debt_horizon_replay."""
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest

from scripts.rc6_debt_horizon_replay import _decision, _prepare


# Three price paths retained from sanitized audit #247. Reproduce relative
# source times with uniform synthetic receipt delay and adequate model depth.
# The complete exported evidence (including missing cases) is replayed off CI.
VECTORS = [
    ("T31Y7", "17:39:12.070151", "133.4187", ".08", ("133.401","133.385","133.385"),
     "133.4", (60.395861,65.001662), "-0.001500"),
    ("T30A7", "18:09:50.069998", "142.2294", ".09", ("142.161","142.16","142.16"),
     "142.161", (86.076115,62.5106), "-0.000100"),
    ("T30A7", "18:48:54.923599", "142.2084", ".09", ("142.188","142.188","142.189"),
     "142.2", (108.629857,87.755664), "-0.001100"),
]


def fixture(vector):
    symbol, when, entry, cost, bids, ask, gaps, advantage = vector
    now = datetime.fromisoformat("2026-12-14T" + when + "+00:00")
    opened = (now - timedelta(minutes=30)).isoformat()
    rows = []
    for i, age in enumerate((sum(gaps), gaps[-1], 0)):
        received = now - timedelta(seconds=age)
        book = received - timedelta(seconds=1)
        rows.append([i+1, book.isoformat(), received.isoformat(), bids[i],
                     str(max(D(ask), D(bids[i]))), "10000", "10000", "EXIT_READER", str(i)*64])
    original = dict(bid=bids[-1], bid_size="10000", book_at=rows[-1][1], received_at=rows[-1][2],
                    hold_cause="MAX_HOLD_PAPER", market_source="IOL_REST", price_state="WITHIN_THRESHOLDS",
                    eod_due=False, state="EXIT_DUE")
    path = dict(symbol=symbol, reviewed=now.isoformat(), planned=now.isoformat(), opened=opened,
                evaluated=opened, book_age=120, observations=rows, counts={"valid.before":3},
                quantity="10", entry_price=entry, entry_cost=cost, cash_multiplier=".01",
                stop_price=str(D(entry)*D(".98")), target_price=str(D(entry)*D("1.05")))
    return path, original


@pytest.mark.parametrize("vector", VECTORS)
def test_observed_prices_cannot_justify_carrying_by_loss_alone(vector):
    out = _decision(*fixture(vector))
    assert out["result"] == "NET_INSUFFICIENT"
    assert D(out["sensitivity"]["net_advantage_after_stress"]) == D(vector[-1])
    assert D(out["sensitivity"]["immediate_exit_net"]) < 0


def test_no_future_revision_or_unknown_book_in_replay():
    path, original = fixture(VECTORS[0])
    path["observations"][0][2] = (datetime.fromisoformat(path["reviewed"])+timedelta(microseconds=1)).isoformat()
    with pytest.raises(ValueError, match="FI_HORIZON_EVIDENCE"):
        _prepare(path, original)
    path, original = fixture(VECTORS[1])
    original["bid"] = "1"
    with pytest.raises(ValueError, match="FI_HORIZON_ANCHOR"):
        _prepare(path, original)
    path, original = fixture(VECTORS[2])
    path["counts"]["invalid.before"] = 1
    with pytest.raises(ValueError, match="FI_HORIZON_COVERAGE"):
        _prepare(path, original)


def test_no_imputation_of_missing_history_or_superseded_terminal():
    path, original = fixture(VECTORS[1])
    path["observations"][1][5] = "1"
    assert _decision(path, original)["result"] == "INSUFFICIENT_BIDS"
    path, original = fixture(VECTORS[2])
    path["observations"][1][3] = path["stop_price"]
    path["observations"][1][5] = "1"
    assert _decision(path, original)["result"] == "PRICE_OR_REVISION_VETO"
    path, original = fixture(VECTORS[0])
    original["state"] = "EXIT_PENDING_FI_NATIVE_EVIDENCE"
    assert _decision(path, original)["result"] == "PENDING_NATIVE_EVIDENCE"
    original["state"] = "EXIT_DUE"
    path["observations"].append([4, *path["observations"][-1][1:]])
    path["observations"][-2][2] = original["received_at"] = (
        datetime.fromisoformat(original["received_at"]) - timedelta(microseconds=1)).isoformat()
    path["counts"]["valid.before"] = 4
    assert _decision(path, original)["result"] == "NEWER_RECEIPT_BEFORE_REVIEW"
