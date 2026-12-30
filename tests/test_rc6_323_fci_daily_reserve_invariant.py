"""Native FCI ledger reserve conservation, executable in UID1000 source CI.

Use the existing source-side WAL event fixture, whose immutable native event
snapshots are recomputed by the real lifecycle validator. The distinct native
scheduler/owner suite remains covered in its dedicated UID0 release context;
this source regression neither invokes nor mocks that authority gate.
"""
from datetime import datetime
from decimal import Decimal as D

import pytest

from be_paper_engine import PaperBroker
from dh_paper_dynamic_risk_gate_hf6 import ConcurrentRiskGateError, portfolio_capacity
from rc6_fund_paper_runtime import validate_native_lifecycle
from rc6_fund_treasury import family_allocation
from rc6_paper_family_lifecycle import fund_risk_snapshot, fund_redemption_prior_net
from tests.test_rc6_304_fund_daily_risk import FundFixtureBook, PAID, REQUESTED, seed


MARKED = '2026-12-14T10:00:00-03:00'
START = datetime.fromisoformat('2026-12-14T00:00:00-03:00')
SYMBOL = 'PRCPPEB'


@pytest.fixture
def source_book(tmp_path):
    store = FundFixtureBook(tmp_path / 'native-fci-risk.db')
    broker = PaperBroker(store, daily_loss_pct='2.5', daily_soft_stop_pct='2')
    try:
        yield store, broker
    finally:
        store.db.close()


def _seed_position(store, *, prior='10.20', payout=None):
    # Use the existing exact synthetic native-chain builder, not the owner
    # gate or a mocked risk evaluator. Date-bounded reads see only each
    # immutable prefix, just as the production financial controller does.
    seed(store, SYMBOL, prior, payout, intraday='10.30', mark_at=MARKED)
    return store.db.execute('SELECT lifecycle_id FROM paper_family_lifecycle').fetchone()[0]


def _events(store):
    return [tuple(row) for row in store.db.execute(
        'SELECT * FROM paper_family_lifecycle_events ORDER BY rowid')]


def _zero_orders(store):
    assert store.db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


def test_fci_prior_nav_gain_remains_in_daily_risk_until_payment(source_book, monkeypatch):
    store, broker = source_book
    key = _seed_position(store, payout='10.15')
    immutable_events = _events(store)
    # Monday's opening equity includes the immutable gain observed Friday.
    # The actual synthetic ledger's newer NAV is 10.30, not reserve authority.
    risk = broker.daily_risk.evaluate(MARKED)['ARS']
    assert risk['state'] == 'READY'
    with store.connect() as db:
        held = validate_native_lifecycle(db, key, MARKED)
        assert held['state'] == 'NAV_MARKED' and held['value'] == D('1030')
        assert fund_redemption_prior_net(db, key, START) == D('20')
        funds = fund_risk_snapshot(store, 'ARS', MARKED, connection=db)
        principal = funds['realized'] - funds['cash_effect']
        assert principal == D('1000')
        assert funds['exposure'] == D('1030')
    _zero_orders(store)
    cap = portfolio_capacity(broker, 'ARS', MARKED)
    assert D(risk['baseline_equity']) == D('1000020')
    assert D(risk['last_equity']) == D('1000030')
    assert cap.open_stop_risk == D('1020'), cap
    old_limit = cap.soft_stop_budget - principal
    assert not portfolio_capacity(broker, 'ARS', MARKED, candidate_risk=old_limit).admitted
    corrected = cap.soft_stop_budget - D('1020')
    assert portfolio_capacity(broker, 'ARS', MARKED, candidate_risk=corrected).admitted
    # Cash and separate family principal share remain unchanged.
    assert broker._cash(MARKED, 'ARS') == D('999000')
    monkeypatch.setenv('PAPER_FCI_TREASURY_POLICY', 'ARS_CLASSIC_T0_REVIEW_V1')
    monkeypatch.setenv('PAPER_FCI_MAX_BUDGET_SHARE', '0.50')
    alloc = family_allocation(principal, cap, D(0))
    assert D(alloc['family_allocation']['principal_before']) == D('1000')

    # A real validated REDEEM_REQUESTED event in the next immutable prefix
    # releases neither the daily reserve nor cash; only payment does.
    with store.connect() as db:
        assert validate_native_lifecycle(db, key, REQUESTED)['state'] == 'REDEEM_REQUESTED'
    assert portfolio_capacity(broker, 'ARS', REQUESTED).open_stop_risk == D('1020')
    assert broker._cash(REQUESTED, 'ARS') == D('999000')
    with store.connect() as db:
        redeemed = validate_native_lifecycle(db, key, PAID)
        assert redeemed['state'] == 'REDEEMED' and redeemed['realized'] == D('15')
    # A lifetime gain of 15 after an opening gain of 20 is today's loss 5.
    settled = portfolio_capacity(broker, 'ARS', PAID)
    assert settled.open_stop_risk == D(0)
    assert settled.realized_loss_consumed == D('5')
    assert broker._cash(PAID, 'ARS') == D('1000015')
    # This synthetic ledger has no USD allocation: preserve that veto and
    # prove the same exact native events cannot credit a different currency.
    with pytest.raises(ConcurrentRiskGateError, match='DAILY_RISK_NO_CAPITAL'):
        portfolio_capacity(broker, 'USD', PAID, candidate_risk=D('1'))
    with store.connect() as db:
        usd = fund_risk_snapshot(store, 'USD', PAID, connection=db)
        assert usd['cash_effect'] == usd['realized'] == usd['exposure'] == 0
    assert _events(store) == immutable_events
    _zero_orders(store)


@pytest.mark.parametrize('bad', [None, 'NaN', 'Infinity'])
def test_unverified_opening_basis_holds_capacity_without_releasing_principal(source_book, monkeypatch, bad):
    import rc6_paper_family_lifecycle as lifecycle
    store, broker = source_book
    key = _seed_position(store)
    immutable_events = _events(store)
    # Only inject a malformed return at the bridge's input after proving the
    # real fixture. DailyRisk, native validator, capacity and cash all run;
    # no gates are replaced or mocked, and the only accepted result is HOLD.
    assert validate_native_lifecycle(store.db, key, MARKED)['state'] == 'NAV_MARKED'
    assert fund_redemption_prior_net(store.db, key, START) == D('20')
    monkeypatch.setattr(lifecycle, 'fund_redemption_prior_net', lambda *args: bad)
    with pytest.raises(ConcurrentRiskGateError, match='FCI_DAILY_OPENING_BASIS_UNVERIFIED'):
        portfolio_capacity(broker, 'ARS', MARKED, candidate_risk=D('1'))
    assert broker._cash(MARKED, 'ARS') == D('999000')
    assert _events(store) == immutable_events
    _zero_orders(store)


@pytest.mark.parametrize(('prior_nav', 'prior_net'), [('9.80', D('-20')), ('10.00', D(0))])
def test_prior_loss_or_zero_does_not_release_original_principal(source_book, prior_nav, prior_net):
    store, broker = source_book
    key = _seed_position(store, prior=prior_nav)
    immutable_events = _events(store)
    assert fund_redemption_prior_net(store.db, key, START) == prior_net
    cap = portfolio_capacity(broker, 'ARS', MARKED, candidate_risk=D('1'))
    assert cap.baseline_equity == D('1000000') + prior_net
    assert cap.open_stop_risk == D('1000')
    assert broker._cash(MARKED, 'ARS') == D('999000')
    assert _events(store) == immutable_events
    _zero_orders(store)
