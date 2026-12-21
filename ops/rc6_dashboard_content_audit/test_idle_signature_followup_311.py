import json
import sys
from pathlib import Path
from datetime import timedelta
from types import SimpleNamespace
import pytest
from tests.test_rc6_shadow_runtime_wiring import make_store,OPEN
from rc6_shadow_runtime.worker import ShadowRuntime

HERE=Path(__file__).parent
sys.path.insert(0,str(HERE))
from idle_signature_followup_311 import PROBE

@pytest.fixture
def probe():
    data={}
    exec(PROBE.rsplit('if not __debug__:',1)[0],data)
    return data

CLOSED=OPEN+timedelta(hours=7,minutes=35)
@pytest.mark.parametrize('deep',[False,True])
def test_probe_existing_native_proof_fails_closed_and_never_writes(tmp_path,probe,deep):
    store,_=make_store(tmp_path,count=2)
    root=tmp_path/'shadow'
    before=Path(store.path).stat().st_mtime_ns
    worker=ShadowRuntime(store.path,evidence_root=root,source_roots=[])
    output=probe['audit_signature'](worker,CLOSED,deep)
    assert output['state']=='AVAILABLE'
    assert output['reason']=='NATIVE_PROOF_AVAILABLE'
    assert Path(store.path).stat().st_mtime_ns==before and not root.exists()
    assert set(output)=={'state','reason','native_deadline_elapsed','wall_seconds','cpu_seconds'}
    early=probe['audit_signature'](worker,OPEN,deep)
    assert early['reason']=='NOT_SETTLED'
    assert sys.gettrace() is None

def test_reason_schema_and_safety(tmp_path,probe):
    store,_=make_store(tmp_path,count=2)
    worker=ShadowRuntime(store.path,evidence_root=tmp_path/'shadow',source_roots=[])
    with store.connect() as db:
        db.execute('ALTER TABLE paper_equity_by_currency ADD COLUMN unknown TEXT')
    output=probe['audit_signature'](worker,CLOSED,False)
    assert output['reason']=='SHADOW_CLOSED_EQUITY_SCHEMA'
    assert output['table_role']=='paper_equity_by_currency'
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    output=probe['audit_signature'](worker,CLOSED,False)
    assert output['reason']=='SAFETY_UNAVAILABLE'

def test_unexpected_exception_does_not_leak():
    assert 'exc.__traceback__' not in PROBE
    assert "print(json.dumps(run_probe()" in PROBE

def test_wrapper_compiles():
    compile(PROBE,'probe','exec')
