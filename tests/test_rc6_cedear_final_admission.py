"""US regular-session authority is evaluated at the native entry lock only."""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

import dh_paper_dynamic_risk_gate_hf6 as risk
from be_paper_engine import PaperBroker, PaperStore
from bq_exit_policy import PaperSessionPolicy
from test_production_paper_v1634 import quote
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors


# 27 Nov 2026: audited US shortened session ends 13:00 NY = 15:00 ART;
# the ordinary local BYMA PAPER execution session continues thereafter.
OPEN = datetime.fromisoformat("2026-11-27T14:59:59-03:00")
CLOSED = OPEN + timedelta(seconds=2)


def candidate(at, family="CEDEARS", symbol="AAPL"):
    return replace(quote(symbol=symbol, at=at.isoformat()), asset_class=family)


def make_broker(tmp_path, monkeypatch, clock, policy):
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(tmp_path / "runtime-other.db"))
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    return PaperBroker(PaperStore(str(tmp_path / "independent.db")), initial_cash="1000000",
                       clock_fn=lambda: clock[0].isoformat(), session_policy=policy,
                       ai_mode="OFF", economics_mode="REPORT_ONLY")


@pytest.mark.parametrize("policy", [None, PaperSessionPolicy()])
def test_cedear_preview_open_but_us_closes_before_native_buy_lock(
        tmp_path, monkeypatch, reviewed_spot_sectors, policy):
    clock = [OPEN]
    broker = make_broker(tmp_path, monkeypatch, clock, policy)
    q = candidate(OPEN)
    broker.store.add_quote(q)
    original = risk.portfolio_capacity
    preview_calls = []

    def interleave(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get("connection") is None and kwargs.get("candidate_risk"):
            preview_calls.append((clock[0], result.admitted))
            clock[0] = CLOSED
        return result

    monkeypatch.setattr(risk, "portfolio_capacity", interleave)
    features = {}
    assert broker._open(q, Decimal(".85"), features) == (
        False, "CEDEAR_UNDERLYING_US_CLOSED", None)
    assert preview_calls == [(OPEN, True)]
    with broker.store.connect() as connection:
        for table in ("paper_positions", "paper_fills", "paper_book_consumption", "decision_evidence_snapshots"):
            assert connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_us_close_blocks_new_cedear_not_existing_exit_or_argentina_action(
        tmp_path, monkeypatch, reviewed_spot_sectors):
    clock = [OPEN]
    policy = PaperSessionPolicy()
    broker = make_broker(tmp_path, monkeypatch, clock, policy)
    q = candidate(OPEN)
    broker.store.add_quote(q)
    assert broker._open(q, Decimal(".85"), {})[0] is True
    p = broker.store.open_position(q.symbol)
    clock[0] = CLOSED
    closing_quote = candidate(CLOSED)
    broker.store.add_quote(closing_quote)
    assert broker.admission_error(closing_quote, CLOSED) == "CEDEAR_UNDERLYING_US_CLOSED"
    assert policy.execution_error(p, CLOSED) == ""
    assert broker._close(p, closing_quote, "SYNTHETIC_TEST_EXIT")
    action = candidate(CLOSED, "ACCIONES", "GGAL")
    broker.store.add_quote(action)
    assert broker.admission_error(action, CLOSED) == ""
    with broker.store.connect() as connection:
        assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert [row[0] for row in connection.execute("SELECT side FROM paper_fills ORDER BY id")] == [
            "BUY_SIMULATED", "SELL_SIMULATED"]


@pytest.mark.parametrize(("stamp", "reason"), [
    ("2026-01-19T13:00:00-03:00", "HOLIDAY"),
    ("2026-01-05T11:00:00-03:00", "PREOPEN"),
    ("2028-01-05T13:00:00-03:00", "UNAUDITED_YEAR"),
])
def test_broker_direct_without_session_policy_cannot_open_unverified_us_window(
        tmp_path, monkeypatch, stamp, reason):
    at = datetime.fromisoformat(stamp)
    broker = make_broker(tmp_path, monkeypatch, [at], None)
    assert broker.admission_error(candidate(at), at) == "CEDEAR_UNDERLYING_US_" + reason
