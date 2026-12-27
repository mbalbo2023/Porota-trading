from datetime import timedelta
from pathlib import Path
import sqlite3
import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import root,ledger_source_identity
from rc6_shadow_runtime import worker as runtime,family_execution,tenure
from rc6_shadow_runtime.persistence import EvidenceFiles
from tests.test_rc6_shadow_runtime_wiring import make_store,OPEN,PRE
from tests.test_rc6_paper_selector_owner import SHA,TREE

CLOSED=OPEN+timedelta(hours=7,minutes=30)


def _env(monkeypatch):
    for k,v in {'POROTA_RC6_MARKET_PROVIDER':'IOL_REST','POROTA_BUILD_SHA':SHA,'POROTA_CANDIDATE_TREE_SHA':TREE}.items():
        monkeypatch.setenv(k,v)


def test_paper_never_executes_experimental_models_or_optional_quote_sql(tmp_path,monkeypatch):
    _env(monkeypatch)
    store,_=make_store(tmp_path,count=2)
    namespace=root(store.path)
    producer=runtime.ShadowRuntime(store.path,evidence_root=namespace,source_roots=[],paper_selection_owner=True)
    monkeypatch.setattr(family_execution,'publish',lambda *a,**kw:pytest.fail('PAPER called experimental family model'))
    monkeypatch.setattr(tenure,'publish',lambda *a,**kw:pytest.fail('PAPER called experimental tenure model'))
    import rc6_dynamic_universe.runtime as native
    monkeypatch.setattr(native,'_read_tenure_books',lambda *a,**kw:pytest.fail('PAPER requested optional full quote SQL'))
    original=runtime.read_runtime;calls=[]
    def reader(*a,**kw):
        assert kw['tenure_quotes'] is None
        calls.append(kw['as_of'])
        return original(*a,**kw)
    monkeypatch.setattr(runtime,'read_runtime',reader)
    # Compare logical source records; a WAL checkpoint can legitimately change
    # main-file bytes without a factual write.
    def source_snapshot():
        with sqlite3.connect(Path(store.path).as_uri()+"?mode=ro",uri=True) as db:
            return tuple(db.iterdump())
    before=source_snapshot()
    for at in (PRE,OPEN+timedelta(seconds=1),CLOSED):
        report=producer.tick(at,live_selection=True)
        assert report['entry_authority'] is False and report['real_orders_sent']==0
        assert report['provider_requests']==0 and 'family_execution' not in report
    assert len(calls)==3 and source_snapshot()==before
    assert not any((namespace/name).exists() for name in (family_execution.CUT,family_execution.JOURNAL,family_execution.INDEX,tenure.FILE))
    assert not (namespace.parent/'dynamic-shadow').exists()


def test_only_downstream_actual_closed_observation_preserves_existing_journal(tmp_path,monkeypatch):
    _env(monkeypatch)
    store,_=make_store(tmp_path,count=1)
    namespace=root(store.path);source=ledger_source_identity(store.path)
    producer=runtime.ShadowRuntime(store.path,evidence_root=namespace,source_roots=[],paper_selection_owner=True)
    producer.tick(PRE,live_selection=True)
    producer.tick(CLOSED,live_selection=True)
    analytics=runtime.ShadowRuntime(store.path,evidence_root=namespace.parent/'dynamic-shadow',source_roots=[],downstream_paper=True)
    # Previously observed SHADOW case history stays in the original owner.
    case={'identity':['HIST','ACCIONES','BYMA','ARS','A-24HS'],'state':'OPEN','months':1,
          'entry':{'at':OPEN.isoformat(),'cash':'1'},'due':'2026-11-05','observations':1,
          'mark':{'book_at':OPEN.isoformat(),'cash':'1'}}
    prior={'schema':tenure.SCHEMA,'dataset':source,'as_of':OPEN.isoformat(),'mode':'SHADOW',
           'entry_authority':False,'real_routes_used':[],'cases':{'one':case}}
    family={'family':'FCI','instrument':'HIST-FUND','currency':'ARS','reference':'historical-open',
            'state':'OPEN','reason':'fixture','basis':'FORWARD_SHADOW','source_at':OPEN.isoformat(),
            'entry_at':OPEN.isoformat(),'entry_cash':'1'}
    with analytics.files as files:
        files.write(tenure.FILE,prior)
        family_execution.run(files,{},OPEN,dataset=source,evaluators=[(('FCI',),lambda *_:[family])])
    calls=[]; original_family=family_execution.publish; original_tenure=tenure.publish
    def family_publish(files,sources,at,dataset,**kwargs):
        calls.append(('family',files.root,at,kwargs))
        return original_family(files,sources,at,dataset,**kwargs)
    def tenure_publish(files,catalog,quotes,at,dataset,**kwargs):
        calls.append(('tenure',files.root,at,kwargs))
        assert quotes=={}
        return original_tenure(files,catalog,quotes,at,dataset,**kwargs)
    monkeypatch.setattr(family_execution,'publish',family_publish)
    monkeypatch.setattr(tenure,'publish',tenure_publish)
    report=analytics.tick(CLOSED)
    assert [x[0] for x in calls]==['family','tenure']
    assert all(x[1]==analytics.root and x[2]==CLOSED and x[3]=={'closed_observation':True} for x in calls)
    family_cut=analytics.files.read(family_execution.CUT)
    assert family_cut['as_of']==CLOSED.isoformat() and family_cut['observation_scope']=='CLOSED_SOURCE_OBSERVATION_ONLY'
    assert family_cut['prospective_intraday_replay']=='NO_VERIFICADO_NO_DURABLE_OPEN_INPUT'
    ten=analytics.files.read(tenure.FILE)
    assert ten['as_of']==CLOSED.isoformat() and ten['session_open'] is False and ten['updates']==0
    assert ten['cases']==prior['cases'] and ten['observation_scope']=='CLOSED_STATE_PRESERVATION_ONLY'
    assert ten['prospective_intraday_replay']=='NO_VERIFICADO_NO_DURABLE_OPEN_INPUT'
    with sqlite3.connect(analytics.root/family_execution.JOURNAL) as db:
        rows=db.execute("SELECT payload FROM family_cases WHERE reference='historical-open'").fetchall()
    assert len(rows)>=1 and 'historical-open' in rows[0][0]
    assert report['real_orders_sent']==0 and report['provider_requests']==0


def test_family_dashboard_only_reads_shadow_owner_and_surfaces_scope(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from rc6_trader_dashboard import family_execution as dashboard
    _env(monkeypatch)
    shadow=tmp_path/'dynamic-shadow';paper=tmp_path/'paper-operational-selection'
    receipt=family_execution.journal_unavailable(CLOSED,closed_observation=True)
    receipt.update(source_sha=SHA,source_tree=TREE)
    with EvidenceFiles(shadow) as files:files.write(family_execution.CUT,receipt)
    # A plausible PAPER-side experimental receipt must never be read.
    with EvidenceFiles(paper) as files:files.write(family_execution.CUT,{**receipt,'rows_total':999})
    original=family_execution.read_cut;calls=[]
    def reader(root,**kw):
        calls.append(root);assert root==shadow
        return original(root,**kw)
    monkeypatch.setattr(family_execution,'read_cut',reader)
    page=SimpleNamespace(shadow_root=shadow,paper_selection_root=paper,now=CLOSED,shadow={},shadow_history={},shadow_fresh=False,
                         filters={},offset=0)
    actual,_,scope,problem=dashboard._receipt(page,'CLOSED')
    assert actual==receipt and scope=='FAMILY_MODEL_CUT' and not problem
    assert calls==[shadow]
    html=dashboard.render_execution(page,'/trading')
    assert 'Oportunidades intradía no capturadas' in html and 'no se reconstruye la rueda' in html
    assert 'PAPER_FAMILY_MODEL' not in html
    receipt["legacy_existing_case_open_replay"]={"status":"PARTIAL_GAP","applied":3,"backlog":1,"gaps":2}
    with EvidenceFiles(shadow) as files: files.write(family_execution.CUT,receipt)
    html=dashboard.render_execution(page,'/trading')
    assert "3 observaciones de rueda reproducidas al cierre" in html and "1 pendientes, 2 brechas" in html
    assert "No acredita nuevas oportunidades intradía ni operaciones PAPER" in html



def test_model_apis_guard_paper_owner_and_closed_scope_directly(tmp_path):
    with EvidenceFiles(tmp_path/'paper-operational-selection') as files:
        with pytest.raises(ValueError,match='PAPER_EXPERIMENTAL_MODEL_OWNER_FORBIDDEN'):
            family_execution.publish(files,{},OPEN,'dataset')
        with pytest.raises(ValueError,match='PAPER_EXPERIMENTAL_MODEL_OWNER_FORBIDDEN'):
            tenure.publish(files,[],{},OPEN,'dataset')
        assert not files.path(family_execution.JOURNAL).exists() and not files.path(tenure.FILE).exists()
    with EvidenceFiles(tmp_path/'dynamic-shadow') as files:
        with pytest.raises(ValueError,match='OBSERVATION_CLOCK_INVALID'):
            family_execution.publish(files,{},OPEN,'dataset',closed_observation=True)
        with pytest.raises(ValueError,match='OBSERVATION_CLOCK_INVALID'):
            tenure.publish(files,[],{},OPEN,'dataset',closed_observation=True)
