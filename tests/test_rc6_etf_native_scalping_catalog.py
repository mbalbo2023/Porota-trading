"""Exercise the released local MERV PAPER cost model through native scalping."""
from datetime import timedelta
from decimal import Decimal
from threading import Event
from types import SimpleNamespace
import json

import pytest

from be_paper_engine import PaperStore
import bf_production_paper_observer as observer
import bu_instrument_catalog as catalog
import bv_paper_runtime as runtime
import cf_intraday_scalping as scalping
import rc6_iol_market_gateway as gateway
import rc6_paper_admission_gate as admission
from bm_exit_supervisor import PositionExitSupervisor
from rc6_iol_market_data import iol_trade_stream_key
from rc6_iol_trade_stream import last_trade
from rc6_etf_native_paper_model import manifest, KNOWN_AT
from bs_instrument_contracts import aware_datetime
from tests.test_rc6_etf_native_paper_model import AT, Clock, preopen_fixture
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register


@pytest.mark.parametrize('term', ['INMEDIATA','A-24HS'])
@pytest.mark.parametrize('minimum, expected', [(1, 'OPENED_SIMULATED'), (1000000, 'BLOCKED:IOL_ETF_MINIMUM_INVESTMENT_NOTIONAL_INSUFFICIENT'),
                                             (1, 'IOL_CATALOG_IDENTITY_NOT_ELIGIBLE'),
                                             (1, 'BLOCKED:ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT')])
def test_native_merv_worker_uses_reference_and_full_paper_guards(tmp_path, tmp_path_factory, monkeypatch, term, minimum, expected):
    key=('MERV','ETFS','BYMA','ARS',term)
    store=PaperStore(str(tmp_path / 'paper.db'))
    observer._support_schema(store)
    scalping.init_schema(store)
    store.state(mode='PRODUCTION_PAPER', real_orders_sent=0)
    monkeypatch.setenv('POROTA_RC6_MARKET_PROVIDER','IOL_REST')
    monkeypatch.setenv('PAPER_SCALPING_MODE','ACTIVE_PAPER')
    # Keep actual economic authority binding. The default 2% target is
    # tested separately; only the hypothetical positive/minimum paths use
    # the synthetic 5% profile to reach the intended downstream guards.
    monkeypatch.setenv('PAPER_ECONOMIC_GATE_MODE','BINDING')
    monkeypatch.setenv('PAPER_SCALPING_TARGET_GAIN_PCT',
                       '0.02' if expected == 'BLOCKED:ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT' else '0.05')
    monkeypatch.setenv('PAPER_SCALPING_STOP_LOSS_PCT','0.008')
    monkeypatch.setenv('PAPER_MIN_NET_REWARD_RISK','1.20')
    monkeypatch.setenv('PAPER_SECTOR_CONCENTRATION_POLICY','OBSERVATION_ONLY')
    monkeypatch.setattr(Clock,'value',AT)
    monkeypatch.setattr(admission,'datetime',Clock)
    preopen_fixture(tmp_path, monkeypatch)
    with open_fixture_iol_gateway(tmp_path,tmp_path_factory,key) as (server,client,http,advance):
        http.now=AT
        http.responses['MERV']={'symbol':'MERV','market':'BCBA','currency':'ARS',
            'asset_type':'FONDOS COTIZ.','units_per_lot':1,'trading_info':{'minimum_investment':minimum}}
        register(client,'scanner'); register(client,'exit_reader'); register(client,'scalping')
        monkeypatch.setattr(observer,'now_iso',lambda: http.now.isoformat())
        monkeypatch.setattr(runtime,'now_iso',lambda: http.now.isoformat())
        series=[]
        def evidence():
            event={'type':'T','code':200,'msg':{'S':'MERV','M':'BCBA','T':http.term,
                'D':(http.now-timedelta(seconds=2)).isoformat(),'P':http.price,'X':100,'TS':1000+17*len(series)}}
            wire, proof=last_trade(event,http.now-timedelta(seconds=1))
            assert wire==iol_trade_stream_key(key)
            return {**proof,'stream_session':'a'*64}
        server.trade_stream=SimpleNamespace(want=lambda _:None,observation=lambda _:(series[-1],''),
            trade_series=lambda _:series,recent_trades=lambda:[(iol_trade_stream_key(key),dict(series[-1],scalping_span=True))],
            state='SUBSCRIBED')
        scanner=gateway.IOLGatewayMarketReader(client,consumer='scanner',clock=lambda:http.now)
        for index in range(16):
            advance(60); http.now=AT+timedelta(minutes=index); Clock.value=http.now; http.price=100+index
            series.append(evidence())
            quote=observer._read_scanner_quote(scanner,store,*key[:2],term,identity=key,priority='HOT',persist_iol=True)
            assert quote.contract.key==key and not quote.opening_block_reason
        assert admission.paper_admission_guard(quote,store)==(True,'')
        assert key in catalog.iol_spot_catalog(store,now=http.now,include_contracts=True)
        broker=runtime.broker_from_environment(store)
        supervisor=PositionExitSupervisor(broker,clock_fn=lambda:http.now.isoformat())
        supervisor.tick()
        exit_reader=gateway.IOLGatewayMarketReader(client,consumer='exit_reader',clock=lambda:http.now)
        state,detail,_=runtime._collect_iol_exit_round(exit_reader,store,runtime.PaperSessionPolicy(),http.now,Event(),beat=lambda:None,deadline_seconds=5)
        assert state=='READY'
        runtime._reader_status_write(store,state,detail)
        if expected == 'IOL_CATALOG_IDENTITY_NOT_ELIGIBLE':
            # Contradiction after sampling is the first real veto; it is not
            # evidence of absent interval volume or a transport failure.
            conflicting=catalog.normalize_record({'ticker':'MERV','type':'ACCIONES',
                'market':'BYMA','currency':'USD','_discovery_source':'PPI_PRIMARY'},
                term,http.now.isoformat(),'OFFHOST_CONFLICT_FIXTURE')
            assert conflicting['status']=='AVAILABLE'
            with store.connect() as db:
                catalog.persist(db,conflicting)
            assert key not in catalog.iol_spot_catalog(store,now=http.now,include_contracts=True)
        scalp_reader=gateway.IOLGatewayMarketReader(client,consumer='scalping',clock=lambda:http.now)
        monkeypatch.setattr(gateway,'connect_iol_gateway_reader',lambda *_a,**_kw:scalp_reader)
        stop=Event(); monkeypatch.setattr(stop,'wait',lambda _:stop.set())
        cycles=[]; real_heartbeat=scalping._heartbeat
        def heartbeat(*args,**kwargs):
            if kwargs.get('iol_cycle'): cycles.append(kwargs['iol_cycle'])
            return real_heartbeat(*args,**kwargs)
        monkeypatch.setattr(scalping,'_heartbeat',heartbeat)
        before=len(http.calls)
        scalping.run_worker(store,stop,clock_fn=lambda:http.now)
        assert len(http.calls)==before # worker uses WS and persisted REST only
        assert cycles and cycles[0]['variant_results'][0]['identity']==key
        if expected == 'IOL_CATALOG_IDENTITY_NOT_ELIGIBLE':
            assert cycles[0]['variant_results'][0]['result']==expected
            assert cycles[0]['reason']==expected
            assert cycles[0]['evaluated_count']==0 and not store.open_positions()
            with store.connect() as db:
                assert db.execute('SELECT COUNT(*) FROM paper_fills').fetchone()[0]==0
                assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0]==0
            return
        assert cycles[0]['variant_results'][0]['result']=='EVALUATED', cycles[0]
        assert cycles[0]['variant_results'][0]['admission_result']==expected,cycles[0]
        if expected != 'OPENED_SIMULATED':
            assert not store.open_positions()
            with store.connect() as db:
                assert db.execute('SELECT COUNT(*) FROM paper_fills').fetchone()[0]==0
                assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0]==0
                if expected == 'BLOCKED:ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT':
                    gate=json.loads(db.execute('SELECT detail_json FROM trade_gate_evaluations').fetchone()[0])
                    assert gate['economics_mode']=='BINDING' and gate['economics']['passed'] is False
            return
        position,=store.open_positions()
        features=json.loads(position['features_json'])
        assert features['execution_style']=='SCALPING_PAPER'
        assert features['economics_mode']=='BINDING' and features['economics']['passed'] is True
        assert features['economics']['cost_contract']['paper_model']==manifest()
        assert features['scalping_range_screen']['passed'] is True
        assert features['native_etf_minimum_locked']==features['native_etf_minimum_preview']
        assert Decimal(features['native_etf_minimum_locked']['minimum_investment'])==1
        with store.connect() as db:
            assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0]==0


def test_reference_eligibility_does_not_widen_catalog_or_model(tmp_path):
    store=PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    key=("MERV","ETFS","BYMA","ARS","A-24HS")
    assert key not in catalog.iol_spot_catalog(store,now=AT)
    eligible=catalog.iol_spot_catalog(store,now=AT,include_local_etf_reference=True)
    assert set(eligible)=={key,(*key[:-1],"INMEDIATA")}
    record=eligible[key]
    assert scalping._native_etf_reference_eligible(record,AT)
    assert not scalping._native_etf_reference_eligible(record,aware_datetime(KNOWN_AT)-timedelta(microseconds=1))
    for altered in (dict(record,ticker="SPY"),dict(record,market="NASDAQ"),dict(record,currency="USD"),
            dict(record,settlement="A-48HS"),dict(record,raw={}),dict(record,capability="PAUSED_EXPLICIT")):
        assert not scalping._native_etf_reference_eligible(altered,AT)


@pytest.mark.parametrize("causes, dispatched, evaluated, old, expected", [
    (["IOL_INTERVAL_VOLUME_UNVERIFIED"], 1, 0, "IOL_INTERVAL_VOLUME_UNVERIFIED", "IOL_INTERVAL_VOLUME_UNVERIFIED"),
    (["IOL_CATALOG_IDENTITY_NOT_ELIGIBLE", "IOL_SCALPING_CAPACITY_DEFERRED"], 1, 0,
     "IOL_INTERVAL_VOLUME_UNVERIFIED", "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE"),
    (["IOL_CATALOG_IDENTITY_NOT_ELIGIBLE", "IOL_INTERVAL_VOLUME_UNVERIFIED"], 2, 0,
     "IOL_INTERVAL_VOLUME_UNVERIFIED", "IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES"),
    (["IOL_SCALPING_REST_CONFIRMATION_PENDING", "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE"], 2, 0,
     "IOL_SCALPING_REST_CONFIRMATION_PENDING", "IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES"),
    (["IOL_CATALOG_IDENTITY_NOT_ELIGIBLE", "EVALUATED"], 2, 1,
     "IOL_SCALPING_EVALUATING", "IOL_SCALPING_EVALUATING"),
])
def test_cycle_summary_preserves_other_states_and_distinguishes_mixed_vetoes(causes, dispatched, evaluated, old, expected):
    variants=[{"result": cause} for cause in causes]
    assert scalping._iol_cycle_catalog_summary(old,variants,dispatched,evaluated)==expected
    from rc6_trader_dashboard.views_trading import SCALPING_REASONS
    if "CATALOG" in expected or "MULTIPLE" in expected:
        assert expected in SCALPING_REASONS and "volumen" not in SCALPING_REASONS[expected]
