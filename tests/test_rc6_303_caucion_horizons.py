"""Contractual ARS tenors, working capital and irrevocable native PAPER cash."""
from datetime import timedelta
from decimal import Decimal as D
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
import bu_instrument_catalog as catalog
import di_caucion_cash_sweep_runtime_hf6 as sweep
from rc6_caucion_horizon import compare_terms, native_review
from rc6_caucion_repo_book import iol_offers_from_store
from rc6_shadow_runtime import repo_execution as repo
from tests.test_rc6_iol_caucion_book_runtime import _read_tick
from tests.test_rc6_native_caucion_paper_model import AT, DUE, publish, runtime
from tests.test_rc6_shadow_repo_execution import prospective, snapshot


def offer(days, rate, depth=1_000_000):
    return dict(term_days=days, term_id=100+days, side='COLOCADORA', currency='ARS',
                due_date=(AT+timedelta(days=days)).date().isoformat(), minimum_amount=1000, tna=rate,
                available_amount=depth, book_position=1, provider_book_sides={'bid':dict(rate=rate,amount=depth)},
                received_at=AT.isoformat(), reference_only=True, transport='IOL_REST')


@pytest.fixture
def market(runtime, monkeypatch):
    # Existing allocation/race tests below exercise the historical v1
    # economics with a synthetic market only; production no longer admits
    # such reference offers. New-source integration regressions verify HOLD.
    import rc6_caucion_repo_book as reference_model
    monkeypatch.setattr(reference_model, "_native_counterparty_fill_error", lambda: "")
    store, source = runtime
    monkeypatch.setenv('PAPER_MAX_TOTAL_EXPOSURE_PCT', '0.60')
    with store.connect() as db:
        for days in (2, 5, 6):
            record = catalog.normalize_record(dict(ticker='PESOS'+str(days), type='CAUCIONES', market='BYMA',
                currency='Pesos', _discovery_source='PPI_PRIMARY'), 'INMEDIATA', AT.isoformat(), 'SYNTHETIC')
            catalog.persist(db, record)
        catalog.sync_candidate_universe(db, AT.isoformat())
    return store, source


def result(store):
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        return json.loads(db.execute("SELECT result_json FROM paper_caucion_cash_sweep_attempts ORDER BY rowid DESC LIMIT 1").fetchone()[0])


def reserve(store, amount, due):
    with store.connect() as db:
        db.execute("""INSERT INTO paper_family_lifecycle VALUES(
            'legacy-unposted','FCI','SYNTHETIC_FCI','ARS','SUBSCRIBE_REQUESTED',?,?,?)""",
            (AT.isoformat(), str(-amount), json.dumps({"due_at": due.isoformat()})))


def test_archived_ars_terms_are_compared_without_claiming_depth_or_booking_more_placements():
    opened, = repo._history(AT)
    assert opened['instrument'] == 'PESOS1'
    alternatives = opened['tenor_comparison']
    assert [c['days'] for c in alternatives] == [1,2,3]
    assert [c['rate_pct'] for c in alternatives] == ['21.6','20.5','20.8']
    assert all(not c['entry_authority'] and 'events' not in c for c in alternatives)
    assert [c['preferred'] for c in alternatives] == [True, False, False]
    assert D(alternatives[2]['net']) > D(alternatives[0]['net'])


@pytest.mark.parametrize('short,long,chosen', [(30,38,2), (30,20,1), (30,30,1)])
def test_shadow_compares_capital_days_while_retaining_the_original_net_benchmark(short,long,chosen):
    cases = prospective(snapshot([offer(1,short),offer(2,long)],section=AT),AT)
    baseline, = [item for item in cases if item['state']=='OPEN']
    assert baseline['term_days']==2
    selected, = [c for c in baseline['tenor_comparison'] if c['preferred']]
    assert selected['days']==chosen


@pytest.mark.parametrize('days', [2,5])
def test_longer_qualified_native_term_is_selected_and_never_credited_early(market, days):
    store, source = market
    rows = [offer(days, 34), offer(1,22)]
    publish(source,rows)
    placed = _read_tick(store,AT)
    assert placed['state']=='PLACED_SIMULATED', placed
    receipt = result(store)
    assert receipt['plan']['instrument_id']=='PESOS'+str(days)
    assert D(receipt['plan']['required_reserve']) == 1_200_000
    assert len(receipt['tenor_comparison'])==2
    assert _read_tick(PaperStore(store.path),AT+timedelta(seconds=1))['paper_id']==placed['paper_id']
    broker = PaperBroker(store, initial_cash='2000000')
    maturity = DUE+timedelta(days=days-1)
    assert broker.settle_cauciones(DUE)==[]
    assert broker._cash(DUE,'ARS')==1_900_000
    assert broker.settle_cauciones(maturity-timedelta(microseconds=1))==[]
    assert broker.settle_cauciones(maturity)==[placed['paper_id']]
    assert broker.settle_cauciones(maturity)==[]
    assert broker._cash(maturity,'ARS')==D('2000000')+D(receipt['plan']['net_profit'])


@pytest.mark.parametrize('other', [
    offer(2,20), offer(2,30), offer(2,40,10_000), offer(6,60),
    dict(offer(2,40),received_at=(AT-timedelta(seconds=91)).isoformat()),
    dict(offer(2,40),due_date='2026-12-14'), dict(offer(2,40),side='TOMADORA')])
def test_prefer_short_if_extra_term_has_no_net_daily_advantage_or_unverified(other,market):
    store, source = market
    publish(source,[other,offer(1,30)])
    assert _read_tick(store,AT)['state']=='PLACED_SIMULATED'
    assert result(store)['plan']['instrument_id']=='PESOS1'


def test_contract_reserves_obligations_after_first_close_without_debiting_again(market):
    store, source = market
    reserve(store, 777_777, DUE+timedelta(hours=9))
    publish(source,[offer(2,40)])
    assert _read_tick(store,AT)['state']=='PLACED_SIMULATED'
    receipt = result(store)
    assert D(receipt['plan']['required_reserve'])==1_977_777
    assert D(receipt['plan']['principal'])==22_223


def test_no_surplus_past_first_close_leaves_native_short_term_available(market):
    store, source = market
    reserve(store, 800_000, DUE+timedelta(hours=9))
    publish(source,[offer(1,20),offer(2,40)])
    assert _read_tick(store,AT)['state']=='PLACED_SIMULATED'
    assert result(store)['plan']['instrument_id']=='PESOS1'


@pytest.mark.parametrize('change', ['obligation','better_book','capital','direct'])
def test_later_offer_requires_locked_liquidity_and_a_reproducible_choice(market,monkeypatch,change):
    store, source = market
    publish(source,[offer(1,20),offer(2,40)])
    original = PaperBroker.allocate_caucion
    if change=='direct':
        broker = PaperBroker(store,initial_cash='2000000')
        offers,_ = iol_offers_from_store(store, at=AT)
        with pytest.raises(ValueError,match='CAUCION_REPO_BOOK'):
            broker.place_caucion(offers[-1],100000,sweep.daily_sweep_request_id(AT),AT,reserve=0)
    else:
        def race(self, *args, **kwargs):
            if change=='obligation':
                reserve(store, 800_000, DUE+timedelta(hours=9))
            elif change=='capital':
                monkeypatch.setenv('PAPER_INITIAL_CAPITAL_ARS','1000000')
            else:
                publish(source,[offer(1,50),offer(2,40)])
            return original(self,*args,**kwargs)
        monkeypatch.setattr(PaperBroker,'allocate_caucion',race)
        tick = _read_tick(store,AT)
        assert tick['state']=='HOLD' and tick['code'].startswith('CAUCION_REPO_BOOK'),tick
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_cauciones").fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM paper_caucion_allocations").fetchone()[0]==0


def test_only_later_term_and_no_free_surplus_explains_hold(market):
    store, source = market
    reserve(store, 800_000, DUE+timedelta(hours=9))
    publish(source,[offer(2,40)])
    assert _read_tick(store,AT)['state']=='HOLD'
    row, = result(store)['tenor_comparison']
    assert row['reason']=='NO_FREE_SETTLED_CASH_AFTER_RESERVE'
    assert D(row['required_reserve'])==2_000_000
    assert not row['preferred'] and not row['entry_authority']


def test_duplicate_term_cannot_overwrite_a_distinct_contract(market):
    store, source = market
    publish(source,[offer(2,38)])
    offers,_ = iol_offers_from_store(store,at=AT)
    with pytest.raises(ValueError,match='DUPLICATE_TERM'):
        native_review(offers * 2, at=AT,schedule=sweep.paper_schedule(AT),snapshot=None,
                      cash=D('2000000'),participation=D('.1'),max_age=90)
    with pytest.raises(ValueError,match='DUPLICATE_TERM'):
        compare_terms([(1,D('20'),D('100000'),D('50')),(1,D('21'),D('100000'),D('55'))])
