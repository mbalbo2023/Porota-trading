"""CLOSED proof excludes only the worker-owned output, never genuine inputs."""
from datetime import timedelta
import pytest
from rc6_shadow_runtime.worker import ShadowRuntime,closed_input_signature
from tests.test_rc6_shadow_runtime_wiring import OPEN,make_store

CLOSED=OPEN+timedelta(hours=7,minutes=35)

@pytest.mark.parametrize('deep',[False,True])
def test_own_latest_publication_does_not_invalidate_closed_input_proof(tmp_path,monkeypatch,deep):
    store,_=make_store(tmp_path,count=2)
    root=tmp_path/'shadow'
    monkeypatch.setenv('POROTA_CAPACITY_SHADOW_PATH',str(root/'latest.json.gz'))
    monkeypatch.setenv('POROTA_RC6_MARKET_PROVIDER','IOL_REST')
    policy=tmp_path/'policy.json';policy.write_text('{}')
    monkeypatch.setenv('POROTA_CAPACITY_POLICY_PATH',str(policy))
    worker=ShadowRuntime(store.path,evidence_root=root,source_roots=[])
    with worker.files as files:
        files.write('latest.json.gz',{'as_of':CLOSED.isoformat(),'mode':'SHADOW'})
    first=closed_input_signature(worker,CLOSED,deep_catalog=deep)
    assert first is not None
    with worker.files as files:
        files.write('latest.json.gz',{'as_of':(CLOSED+timedelta(seconds=30)).isoformat(),'mode':'SHADOW'})
    assert closed_input_signature(worker,CLOSED+timedelta(seconds=30),deep_catalog=deep)==first
    policy.write_text('{"changed":true}')
    assert closed_input_signature(worker,CLOSED+timedelta(seconds=31),deep_catalog=deep)!=first

def test_external_shadow_source_and_shared_protected_input_are_never_exempt(tmp_path,monkeypatch):
    store,_=make_store(tmp_path,count=1)
    root=tmp_path/'shadow'
    external=tmp_path/'separate.json.gz'
    external.write_text('one')
    monkeypatch.setenv('POROTA_CAPACITY_SHADOW_PATH',str(external))
    worker=ShadowRuntime(store.path,evidence_root=root,source_roots=[])
    first=closed_input_signature(worker,CLOSED)
    external.write_text('two changed')
    assert closed_input_signature(worker,CLOSED+timedelta(seconds=1))!=first
    monkeypatch.setenv('POROTA_CAPACITY_SHADOW_PATH',str(root/'latest.json.gz'))
    monkeypatch.setenv('POROTA_CAPACITY_POLICY_PATH',str(root/'latest.json.gz'))
    with pytest.raises(ValueError,match='SHADOW_OUTPUT_MUST_BE_SEPARATE'):
        ShadowRuntime(store.path,evidence_root=root,source_roots=[])
