"""An optional caller session policy cannot permit a fill past frozen expiry."""
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

import dh_paper_dynamic_risk_gate_hf6 as risk
from tests.test_rc6_option_paper_execution import broker, option_quote, D

EXPIRY = datetime.fromisoformat("2026-10-16T15:30:00-03:00")
BEFORE = (EXPIRY - timedelta(seconds=1)).isoformat()
AFTER = (EXPIRY + timedelta(seconds=1)).isoformat()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(tmp_path / "unrelated-runtime.db"))
    return tmp_path


def fills(b):
    with b.store.connect() as connection:
        assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        return [row[0] for row in connection.execute("SELECT side FROM paper_fills ORDER BY id")]


def test_direct_buy_without_session_policy_rejects_expired_contract(isolated):
    b = broker(isolated, clock=AFTER)
    b.session_policy = None
    q = option_quote(at=AFTER)
    b.store.add_quote(q)
    assert b._open(q, D('.9'), {}) == (False, "OPTION_EXPIRED", None)
    assert fills(b) == []


def test_expiry_crossing_inside_buy_lock_is_rechecked(isolated, monkeypatch):
    b = broker(isolated, clock=BEFORE)
    b.session_policy = None
    q = option_quote(at=BEFORE)
    b.store.add_quote(q)
    preview = []
    original = risk.portfolio_capacity

    def interleave(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs.get('connection') is None and kwargs.get('candidate_risk'):
            preview.append(result.admitted)
            b.clock_fn = lambda: AFTER
        return result

    monkeypatch.setattr(risk, 'portfolio_capacity', interleave)
    assert b._open(q, D('.9'), {}) == (False, "OPTION_EXPIRED", None)
    assert preview == [True]
    assert fills(b) == []


@pytest.mark.parametrize('cross_at_lock', [False, True])
def test_no_synthetic_sale_after_frozen_expiry_even_if_quote_extends_expiry(isolated, cross_at_lock):
    b = broker(isolated)
    q = option_quote()
    b.store.add_quote(q)
    assert b._open(q, D('.9'), {})[0]
    p = b.store.open_position(q.symbol)
    b.session_policy = None
    b.clock_fn = iter([BEFORE, AFTER]).__next__ if cross_at_lock else lambda: AFTER
    stamp = BEFORE if cross_at_lock else AFTER
    misleading = replace(option_quote(at=stamp, bid='21', ask='22', last='21.5'),
                         contract=replace(q.contract, expires_at="2026-10-19T15:30:00-03:00"))
    assert not b._close(p, misleading, "SYNTHETIC_TEST_EXIT")
    assert b.store.open_position(q.symbol) is not None
    assert fills(b) == ['BUY_SIMULATED']


def test_valid_local_exit_before_frozen_expiry_is_not_blocked(isolated):
    b = broker(isolated)
    q = option_quote()
    b.store.add_quote(q)
    assert b._open(q, D('.9'), {})[0]
    p = b.store.open_position(q.symbol)
    b.session_policy = None
    b.clock_fn = lambda: BEFORE
    fresh = option_quote(at=BEFORE, bid='21', ask='22', last='21.5')
    assert b._close(p, fresh, 'SYNTHETIC_TEST_EXIT')
    assert fills(b) == ['BUY_SIMULATED', 'SELL_SIMULATED']
