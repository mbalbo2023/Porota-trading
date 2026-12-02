"""Replay selected dashboard contracts of product c3573407 on isolated synthetic data.

Run this historical diagnostic from its checkout using PYTHONPATH=. and Python.
Assertions describe observed behavior of that release. Fix-forward acceptance
reverses each confirmed projection defect. All fixture state is temporary.
"""
from datetime import datetime, timezone, timedelta
from decimal import Decimal as D
import json, os, tempfile, socket
from pathlib import Path
from unittest.mock import patch
from be_paper_engine import PaperBroker, PaperStore, Quote
from bm_exit_supervisor import PositionExitSupervisor, admission_error
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard import datasets, view_common
from rc6_shadow_runtime.persistence import EvidenceFiles, digest, LIVE_SELECTION_FILE, LIVE_SELECTION_SCHEMA
import fc_mfe_mae_provenance_rc6 as excursions

report={}
base=datetime(2026,12,2,15,13,28,tzinfo=timezone.utc)
def quote(symbol, price='100', shift=0):
    at=(base+timedelta(seconds=shift)).isoformat()
    p=D(price)
    return Quote(symbol,'ACCIONES','A-24HS',p,p-D('.10'),p+D('.10'),D('1000'),D('1000'),at,
                 currency='ARS',market='BYMA',metadata_source='TEST_FIXTURE',book_at=at,trade_at=at,last_kind='TRADE')
def connect_guard(s, endpoint):
    raise AssertionError('network forbidden in this local fixture')
with tempfile.TemporaryDirectory() as tmp, patch.object(socket.socket,'connect',connect_guard):
    root=Path(tmp); shadow=root/'shadow'
    os.environ.update(POROTA_RUNTIME_SCHEMA_READY='', POROTA_IOL_SHADOW_ROOT=str(root/'iol'),
                      POROTA_IOL_SHADOW_CACHE_PATH=str(root/'cache-fixture.json'),
                      POROTA_RC6_MARKET_PROVIDER='IOL_REST',POROTA_BUILD_SHA='a'*40,
                      POROTA_CANDIDATE_TREE_SHA='b'*40,POROTA_SHADOW_RUNTIME_ROOT=str(shadow),
                      PAPER_SECTOR_CONCENTRATION_POLICY='OBSERVATION_ONLY')
    db=root/'offline.sqlite'; store=PaperStore(str(db)); broker=PaperBroker(store)
    position_q=quote('SYNTH_OPEN')
    opened, cause, paper_id=broker._open(position_q,D('.8'),{})
    assert opened,(opened,cause)
    h=quote('SYNTH_HOLD')
    with store.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','fixture')",(h.observed_at,))
        conn.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,'DEGRADED','fixture')",(h.observed_at,))
    assert admission_error(store,h.observed_at)=='EXIT_READER_UNAVAILABLE'
    assert store.record_decision('synth-hold',h,'HOLD',D(0),'EXIT_READER_UNAVAILABLE',{'samples':0})
    positive=quote('SYNTH_BUY')
    econ=broker._economic_diagnostics(positive)
    assert 'passed' in econ and 'state' not in econ
    assert store.record_decision('synth-buy',positive,'BUY',D('.8'),'ACCESO_SYNTH',{})
    store.record_gates(positive,'synth-buy','APPROVE','NOT_USED','APPROVE','OBSERVATION_ONLY','ACCESO_SYNTH',
                       detail={'economics':econ,'economics_mode':'SHADOW'})
    with Store(db,now=base) as ro:
        ui=Projection(ro); decisions={r['symbol']:r for r in ui.decisions().rows}; parsed=decisions['SYNTH_HOLD']
        buy=decisions['SYNTH_BUY']
        report['hold']={'cause':parsed['reason'],'economics':parsed['economics'],'pit_currency':parsed['evidence']['quote_used']['currency'],'display_currency':parsed['currency']}
        report['evaluated_buy']={'engine_passed':econ['passed'],'has_state_key':'state' in econ,'display':buy['economics']}
        assert parsed['currency'] is None and parsed['economics']=='NOT_EVALUATED' and parsed['evidence']['quote_used']['currency']=='ARS'
        assert buy['economics']=='NO_VERIFICADO'
        pos=ui.positions().rows[0]
        with store.connect() as conn:
            fill=conn.execute("SELECT side FROM paper_fills WHERE paper_id=?",(paper_id,)).fetchone()[0]
        report['open']={'fill':fill, 'side':pos['side'],'unit':pos['unit'],'executable':pos['executable_mark'],'partial':pos['partial_sales'],'exit_cost':pos['exit_cost']}
        assert fill=='BUY_SIMULATED' and pos['side']=='NO_VERIFICADO' and pos['executable_mark']=='NO_VERIFICADO' and pos['partial_sales']==[]
    q2=quote('SYNTH_OPEN','96',shift=60)
    stop=PositionExitSupervisor(broker,clock_fn=lambda:q2.observed_at)
    open_pos=store.open_positions()[0]
    store.add_quote(position_q); store.add_quote(q2)
    outcome=stop.supervise(open_pos,q2,q2.observed_at)
    assert outcome.state=='CLOSED' and outcome.cause=='STOP_PAPER',outcome
    ident=excursions.Identity(q2.symbol,q2.asset_class,q2.market,q2.settlement,q2.currency)
    ref=excursions.measure(excursions.TradeWindow(paper_id,ident,'LONG',open_pos['entry_price'],open_pos['opened_at'],q2.observed_at),
                           [excursions.PriceObservation(ident,quote.book_at,quote.bid,'BID','SYNTHETIC_RETAINED_BOOK') for quote in (position_q,q2)])
    with Store(db,now=base+timedelta(minutes=1)) as ro:
        p=Projection(ro); closed=p.positions(closed=True).rows[0]
        report['closed']={'label_Cierre':[f.key for f in view_common.CLOSES if f.label=='Cierre'],'ledger_reason':closed['close_reason'],
                         'mfe':closed['mfe'],'mae':closed['mae'],'same_fixture_observed_excursions':ref['status'],'samples':ref['observations_used'],
                         'runtime_maxhold_property':closed.get('maxhold_at'),'expected_economics':closed.get('expected_economics')}
        assert closed['mfe']=='NO_MEDIDO' and ref['status']=='MEDIDO'
        assert report['closed']['label_Cierre']==['symbol','closed_at']
    id5=('SYNTHETIC','ACCIONES','BYMA','ARS','A-24HS')
    plans={plan:{'phase':'OPEN','hot_count':1,'warm_count':0,'telemetry':[{'identity':id5,'state':'HOT','strategy':plan,
           'rejection_reason':['SCANNER_CAPACITY','DEPTH_NO_VERIFICADO','NO_RECENT_TRADES'],'tradeability_score':None,'strategy_source_at':base.isoformat()}]}
           for plan in ('EQUITY_SPOT','SCALPING')}
    payload={'as_of':base.isoformat(),'status':'SHADOW_OBSERVING', 'phase':'OPEN','mode':'SHADOW',
             'source_database_effect':'READ_ONLY','factual_execution':'NOT_CALLED','real_routes':'NOT_CALLED',
             'real_orders_sent':0,'provider_requests':0,'engines':plans,'runtime_configuration':'c'*64}
    with EvidenceFiles(shadow) as bundle:
        bundle.write(LIVE_SELECTION_FILE,{'schema':LIVE_SELECTION_SCHEMA,'sha256':digest(payload),'report':payload,'source_sha':'a'*40,'source_tree':'b'*40})
    with Store(db,now=base) as ro:
        ui=Projection(ro); ds=datasets.shadow_rows(ui,'discovery')
        report['archive_missing_live_selection']={'page_source':ds.source,'rows':len(ds.rows),'distinct_identities':len({r['identity'] for r in ds.rows}),
            'plans':sorted({r['engine'] for r in ds.rows}), 'hot_card':ui.counts().get('HOT'),'signal_card':ui.counts().get('SIGNAL'),
            'all_details_include_all_reasons':all(len(r['rejection_reason'])==3 for r in ds.rows)}
        assert len(ds.rows)==2 and ui.counts().get('HOT') is None
        ui=Projection(ro)
        ui.__dict__['shadow']={'state':'COMMITTED_COHERENT_SHADOW','status':{},'reason':'','report':{'as_of':base.isoformat(),
            'operational_funnel':{'by_currency_channel':[{'currency':'ARS','channel':'NATIVE_FACTUAL','stages':{'SIGNAL_EVALUATED':9}},
              {'currency':'ARS','channel':'UNIVERSE_SHADOW','stages':{'HOT':3}}]}}}
        values=ui.counts()
        report['committed_multiple_cohorts']={'native_stage_sample':9,'universe_hot':3,'entry_experiment_present':False,
            'default_hot':values.get('HOT'),'default_signal':values.get('SIGNAL'),'universe_hot_read':ui.funnel_stage('HOT','UNIVERSE_SHADOW')}
        assert values['HOT']==0 and values['SIGNAL']==0 and ui.funnel_stage('HOT','UNIVERSE_SHADOW')==3
print(json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2))
