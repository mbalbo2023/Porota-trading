from datetime import timedelta,date
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import hashlib,importlib,json,os,sqlite3
from pathlib import Path
import pytest

from scripts.rc6_deferred_deploy_continuity import observe
from scripts import porota_rootless_host as host
from rc6_paper_selector_schedule import Ledger,planned_session_seal,_path
from rc6_paper_selection_contract import root,ledger_source_identity
from rc6_paper_selection_reader import read_paper_operational_selection
from rc6_shadow_runtime.worker import ShadowRuntime
from rc6_shadow_runtime import live_learning as ll
from tests.test_rc6_shadow_runtime_wiring import make_store,OPEN,PRE
from tests.test_rc6_paper_selector_owner import SHA,TREE
from scripts.rc6_source_cycle_dispatch import postclose_window


def test_legacy_absence_and_open_race(tmp_path):
    db=tmp_path/'paper.sqlite'
    assert observe(db,enabled=False,source_sha=SHA,source_tree=TREE,now=OPEN)['state']=='LEGACY_LANE_ABSENT'
    assert observe(db,enabled=True,source_sha=SHA,source_tree=TREE,now=PRE)['state']=='ACTIVE_WINDOW'
    assert observe(db,enabled=True,source_sha=SHA,source_tree=TREE,now=OPEN)['state']=='ACTIVE_WINDOW'
    assert observe(db,enabled=True,source_sha=SHA,source_tree=TREE,now=OPEN+timedelta(hours=7))['state']=='NO_ACTIVE_EPOCH'


def test_exact_old_release_bridge_custody_and_corruption(tmp_path,monkeypatch):
    for k,v in {'POROTA_BUILD_SHA':SHA,'POROTA_CANDIDATE_TREE_SHA':TREE,'EXECUTION_MODE':'SIMULATION',
                'REAL_ORDER_CAPABILITY':'BLOCKED','ALLOW_REAL_ORDERS':'false','POROTA_SHADOW_DEFERRED_LEARNING':'true',
                'POROTA_RC6_MARKET_PROVIDER':'IOL_REST'}.items():monkeypatch.setenv(k,v)
    store,_=make_store(tmp_path,count=1)
    namespace=root(store.path);source=ledger_source_identity(store.path)
    producer=ShadowRuntime(store.path,evidence_root=namespace,source_roots=[],paper_selection_owner=True)
    producer.tick(PRE,live_selection=True)
    consumer=ShadowRuntime(store.path,evidence_root=namespace.parent/'dynamic-shadow',source_roots=[],downstream_paper=True)
    session=OPEN.date().isoformat();stop=Event()
    with Ledger(namespace,session,source) as ledger:
        for i in (1,31,61):
            at=OPEN+timedelta(seconds=i);planned=ledger.begin(at)
            report=producer.tick(at,live_selection=True,planned_attempt=planned);ledger.commit(planned,report)
            received=read_paper_operational_selection(namespace,as_of=at,include_schedule=True)
            result=ll.advance_from_paper(consumer,received,clock=lambda:at,stop=stop)
            assert result['last_planned_sequence']==planned['sequence']
        before=observe(store.path,enabled=True,source_sha=SHA,source_tree=TREE,now=at)
        assert before['state']=='UNBRIDGED_EVIDENCE' and before['unbridged']==[{'session':session,'producer_epoch':planned['epoch'],'source_sha':SHA,'source_tree':TREE}]
        close=postclose_window(date.fromisoformat(session))[0]+timedelta(minutes=45)
        ledger.seal(close,continuity_verified=ledger.reconcile_latest(namespace))
    with sqlite3.connect(store.path) as db:db.execute("UPDATE observer_state SET session_state='CLOSED'")
    # Test live deploy custody separately; archival has its own exact tests.
    monkeypatch.setattr(ll,"_archive_completed",lambda *a,**kw:{"archive_state":"NO_VERIFICADO"})
    done=ll.progress_deferred_close(consumer,clock=lambda:close,stop=stop)
    assert done['active'] is False and done['status']=='DEFERRED_CLOSE_BRIDGED',done
    old=observe(store.path,enabled=True,source_sha=SHA,source_tree=TREE,now=close)
    assert old['state']=='NO_ACTIVE_EPOCH' and old['bridged_count']==1
    old_path=_path(namespace,session)
    monkeypatch.setenv('POROTA_BUILD_SHA','c'*40);monkeypatch.setenv('POROTA_CANDIDATE_TREE_SHA','d'*40)
    assert planned_session_seal(namespace,session)['state']=='NO_VERIFICADO'
    later=observe(store.path,enabled=True,source_sha='c'*40,source_tree='d'*40,now=close)
    assert later['state']=='NO_ACTIVE_EPOCH' and later['bridged_count']==1
    with sqlite3.connect(old_path) as db:db.execute("UPDATE seal SET sha='broken' WHERE id=1")
    invalid=observe(store.path,enabled=True,source_sha='c'*40,source_tree='d'*40,now=close)
    assert invalid['state']=='UNBRIDGED_EVIDENCE' and invalid['unbridged']==before['unbridged']


def test_normal_deploy_holds_before_mutation_and_stopped_recovery_custody(tmp_path,monkeypatch):
    current={'roles':{'shadow':'fixture'},'source_sha':SHA,'source_tree':TREE,'image_id':'sha256:'+'c'*64,'state':'VALIDADO_RUNTIME'}
    receipt={};state={'Running':True,'Restarting':False}
    item={'Config':{'Env':['POROTA_SHADOW_DEFERRED_LEARNING=true']},'State':state}
    manager=SimpleNamespace(root=tmp_path,receipt=receipt,check_role=lambda *_:item,identity=SimpleNamespace(state=tmp_path,uid=os.getuid()))
    proof={'state':'UNBRIDGED_EVIDENCE','enabled':True,'unbridged':[{'source_sha':SHA,'source_tree':TREE}]}
    continuity = importlib.import_module('scripts.rc6_deferred_deploy_continuity')
    monkeypatch.setattr(continuity, 'observe', lambda *a,**kw:dict(proof))
    with pytest.raises(host.Hold,match='DEFERRED_LEARNING_CONTINUITY_BLOCKED'):
        host.Host.deferred_preflight(manager,current)
    assert receipt['deferred_deploy_continuity']==proof
    current.update(state='NO_VERIFICADO',fix_forward_ready=True);state['Running']=False
    path=tmp_path/'releases'/SHA/'release.json';path.parent.mkdir(parents=True,mode=0o700)
    raw=json.dumps({'schema':'porota.release.v1','operating_mode':'PRODUCTION_PAPER','execution_mode':'SIMULATION','real_orders_sent_required':0,
                    'real_order_capability':'BLOCKED',**{k:current[k] for k in ('source_sha','source_tree','image_id')}}).encode()
    path.write_bytes(raw);path.chmod(0o600);current['release_manifest_sha256']=hashlib.sha256(raw).hexdigest()
    manager.docker=SimpleNamespace(json=lambda *_:[{'Id':current['image_id'],'Config':{'Env':['POROTA_BUILD_SHA='+SHA,'POROTA_CANDIDATE_TREE_SHA='+TREE]}}])
    host.Host.deferred_preflight(manager,current)
    assert receipt['deferred_deploy_continuity']['recovery_state']=='OFFLINE_RECOVERY_REQUIRED'
    assert receipt['deferred_recovery_custody'][0]['image_id']==current['image_id']
    # Exact stopped previous image survives normal cleanup, no rollback.
    cleanup={'image_id':'sha256:'+'d'*64,'deferred_recovery_custody':receipt['deferred_recovery_custody'],
             'cleanup_pending':{**{k:current[k] for k in ('source_sha','source_tree','image_id')},'preserve_image_for_deferred_recovery':True}}
    manager.cleanup_runtime=lambda _:None
    with patch.object(host,'image_present',return_value=True),patch.object(host,'remove_unreferenced_image') as remove:
        host.Host.resume_cleanup(manager,cleanup,tmp_path/'current.json')
        remove.assert_not_called()
    assert cleanup['deferred_deploy_continuity']['predecessor_image_retained'] is True
