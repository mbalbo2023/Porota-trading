"""Keep signed checkpoint SHA/UTF-8 bound exact while removing redundant encodes."""
from copy import deepcopy
from unittest.mock import patch
import pytest
from rc6_shadow_runtime import lab
from rc6_performance.common import canonical,digest
from test_rc6_shadow_lab_runtime import source,clock,quote

@pytest.mark.parametrize('document',[{}, {'x':1}, {'z':['ñ','€','🧪'],'a':{'escaped"': '\n'}},
    {'checkpoint_sha256':'legacy-invalid','a':False,'x':{'checkpoint_sha256':'nested'}}])
def test_seal_exact_utf8_size_and_digest(document):
    value=deepcopy(document)
    expected=digest({k:v for k,v in value.items() if k!='checkpoint_sha256'})
    size=lab._checkpoint_seal(value)
    assert value['checkpoint_sha256']==expected==lab._checkpoint_hash(value)
    assert size==len(canonical(value).encode())

def test_reused_prior_serialization_preserves_parent_and_exact_output(tmp_path):
    db=source(tmp_path)
    _,previous=lab.evaluate_runtime_lab(db,as_of=clock(1))
    previous['history']={'fixture':[{'available_at':clock(1),'book':quote(clock(1))}]}
    previous['checkpoint_sha256']=lab._checkpoint_hash(previous)
    retained=deepcopy(previous)
    exact=[]
    canon=lab.canonical
    def track(value):
        if value is previous:exact.append(True)
        return canon(value)
    with patch.object(lab,'canonical',side_effect=track):
        report,updated=lab.evaluate_runtime_lab(db,as_of=clock(2),previous=previous)
    assert len(exact)==1
    assert previous==retained
    assert updated['history']==previous['history']
    assert updated['checkpoint_sha256']==lab._checkpoint_hash(updated)==report['checkpoint_sha256']
    assert report['checkpoint_invalidation'] is None

def test_final_bound_rejects_exact_one_byte_overflow(tmp_path):
    db=source(tmp_path)
    _,checkpoint=lab.evaluate_runtime_lab(db,as_of=clock(1))
    size=len(canonical(checkpoint).encode())
    with patch.object(lab,'MAX_CHECKPOINT_BYTES',size-1):
        with pytest.raises(ValueError,match='SHADOW_LAB_CHECKPOINT_CAPACITY_EXCEEDED'):
            lab.evaluate_runtime_lab(db,as_of=clock(1))
    with patch.object(lab,'MAX_CHECKPOINT_BYTES',size):
        _,bounded=lab.evaluate_runtime_lab(db,as_of=clock(1))
        assert bounded==checkpoint
