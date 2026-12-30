"""A real synthetic native FCI chain exposes midnight-base reserve conservation."""
from decimal import Decimal as D
from tests.test_rc6_fund_native_paper import treasury_holding, native
from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
from rc6_paper_family_lifecycle import fund_risk_snapshot, fund_redemption_prior_net
from rc6_fund_treasury import family_allocation
from datetime import datetime
import pytest


def test_fci_prior_nav_gain_remains_in_daily_risk_until_payment(treasury_holding, monkeypatch):
    store, broker, clock, ref, nav, tick, key = treasury_holding
    clock[0] = '2026-12-11T10:00:00-03:00'
    nav('2026-12-10', '10.20')
    assert tick()['state'] == 'NAV_MARKED'
    # Monday's opening equity includes the immutable gain observed Friday.
    # The new NAV is higher still, but intraday gains must not enlarge reserve.
    clock[0] = '2026-12-14T10:00:00-03:00'
    nav('2026-12-11', '10.30')
    assert tick()['state'] == 'NAV_MARKED'
    now = clock[0]
    risk = broker.daily_risk.evaluate(now)['ARS']
    assert risk['state'] == 'READY'
    with store.connect() as db:
        start = datetime.fromisoformat('2026-12-14T00:00:00-03:00')
        prior_net = fund_redemption_prior_net(db, key, start)
        assert prior_net == D('20')
        funds = fund_risk_snapshot(store, 'ARS', now, connection=db)
        principal = funds['realized'] - funds['cash_effect']
        assert principal == D('1000')
        assert funds['exposure'] == D('1030')
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0
    cap = portfolio_capacity(broker, 'ARS', now)
    assert D(risk['baseline_equity']) == D('1000020')
    assert D(risk['last_equity']) == D('1000030')
    assert cap.open_stop_risk == D('1020'), cap
    old_limit = cap.soft_stop_budget - principal
    assert not portfolio_capacity(broker, 'ARS', now, candidate_risk=old_limit).admitted
    corrected = cap.soft_stop_budget - D('1020')
    assert portfolio_capacity(broker, 'ARS', now, candidate_risk=corrected).admitted
    # Cash and the separate family principal share remain unchanged.
    assert broker._cash(now, 'ARS') == D('999000')
    alloc = family_allocation(principal, cap, D(0))
    assert D(alloc['family_allocation']['principal_before']) == D('1000')

    # Requesting redemption releases neither the daily reserve nor cash.
    monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", "0.001")
    clock[0] = '2026-12-14T11:30:00-03:00'
    assert tick()['state'] == 'REDEEM_REQUESTED'
    assert portfolio_capacity(broker, 'ARS', clock[0]).open_stop_risk == D('1020')
    assert broker._cash(clock[0], 'ARS') == D('999000')
    # A lifetime gain of 15 after an opening gain of 20 is today's loss 5.
    clock[0] = '2026-12-14T19:10:00-03:00'
    nav('2026-12-14', '10.15')
    assert tick()['state'] == 'REDEEMED'
    settled = portfolio_capacity(broker, 'ARS', clock[0])
    assert settled.open_stop_risk == D(0)
    assert settled.realized_loss_consumed == D('5')
    assert broker._cash(clock[0], 'ARS') == D('1000015')
    # Fixture deliberately has no USD allocation: preserve that veto and
    # establish currency isolation directly from the independent ledger.
    from dh_paper_dynamic_risk_gate_hf6 import ConcurrentRiskGateError
    with pytest.raises(ConcurrentRiskGateError, match='DAILY_RISK_NO_CAPITAL'):
        portfolio_capacity(broker, 'USD', clock[0], candidate_risk=D('1'))
    with store.connect() as db:
        usd = fund_risk_snapshot(store, 'USD', clock[0], connection=db)
        assert usd['cash_effect'] == usd['realized'] == usd['exposure'] == 0
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


@pytest.mark.parametrize('bad', [None, 'NaN', 'Infinity'])
def test_unverified_opening_basis_holds_capacity_without_releasing_principal(treasury_holding, monkeypatch, bad):
    from dh_paper_dynamic_risk_gate_hf6 import ConcurrentRiskGateError
    import rc6_paper_family_lifecycle as lifecycle
    store, broker, clock, _, _, _, key = treasury_holding
    # Isolate only the reserve bridge's use of the already validated prefix.
    # DailyRisk still calls its real code; the held fund is unpaid.
    monkeypatch.setattr(lifecycle, 'fund_redemption_prior_net', lambda *args: bad)
    with pytest.raises(ConcurrentRiskGateError, match='FCI_DAILY_OPENING_BASIS_UNVERIFIED'):
        portfolio_capacity(broker, 'ARS', clock[0], candidate_risk=D('1'))
    assert broker._cash(clock[0], 'ARS') == D('999000')
    with store.connect() as db:
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


@pytest.mark.parametrize('prior', [D('-20'), D(0)])
def test_prior_loss_or_zero_does_not_release_original_principal(treasury_holding, monkeypatch, prior):
    import rc6_paper_family_lifecycle as lifecycle
    store, broker, clock, _, _, _, key = treasury_holding
    monkeypatch.setattr(lifecycle, 'fund_redemption_prior_net', lambda *args: prior)
    cap = portfolio_capacity(broker, 'ARS', clock[0], candidate_risk=D('1'))
    assert cap.open_stop_risk == D('1000')
    assert broker._cash(clock[0], 'ARS') == D('999000')
