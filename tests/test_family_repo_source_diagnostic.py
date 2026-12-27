"""Persistence of exact native cache classifications, with unchanged attempt identity."""
from datetime import timedelta
from hashlib import sha256
import json
import pytest
import di_caucion_cash_sweep_runtime_hf6 as sweep
import rc6_caucion_repo_book as repo
import rc6_fixed_income_paper_model as model
from tests.test_rc6_iol_caucion_book_runtime import runtime,AT


def snapshot(at,reason):
    return {'schema':'rc6-iol-family-reference-v1','source':'IOL_REST',
            'section_states':{'caucion:ARS':'REST_NO_REPO_BOOK'},
            'caucion_observations':{'ARS':{'currency':'ARS','side':'COLOCADORA','cycle_at':(at-timedelta(seconds=5)).isoformat(),
                'status':'REST_NO_REPO_BOOK','entry_authority':False,'terms':[{'term_days':3,'status':'NO_VERIFIED_BOOK',
                    'book_reason':reason,'checked_at':(at-timedelta(seconds=2)).isoformat(),'raw_payload':'not permitted'},
                    {'term_days':4,'status':'READ_FAILED','read_reason':'IOL_REST_TRANSPORT_UNAVAILABLE'}]}}}


def test_same_snapshot_read_and_attempt_id_remain_stable(runtime,monkeypatch):
    reason='REPO_FIRST_LEVEL_AMBIGUOUS'; read=[]
    def source(_):read.append(1);return snapshot(AT,reason)
    monkeypatch.setattr(model,'reference_snapshot',source)
    diagnostic={}
    assert repo.iol_offers_from_store(runtime,at=AT,diagnostic=diagnostic)==([],['IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS'])
    assert len(read)==1 and diagnostic['status']=='OBSERVED' and diagnostic['entry_authority'] is False
    assert diagnostic['terms'][0]['book_reason']==reason and 'raw_payload' not in diagnostic['terms'][0]
    assert diagnostic['terms'][1]['read_reason']=='IOL_REST_TRANSPORT_UNAVAILABLE'
    request='paper-caucion-cash-sweep:test:ARS:v1'
    result={'status':'HOLD','code':'IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS','offer_rejections':['IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS']}
    identity=sha256((request+'|'+sha256(json.dumps(result,sort_keys=True,ensure_ascii=False,default=str,allow_nan=False).encode()).hexdigest()).encode()).hexdigest()
    sweep._persist_runtime(runtime,at=AT,state='HOLD',code=result['code'],request_id=request,result=result,source_diagnostic=diagnostic)
    changed={**diagnostic,'status':'NO_VERIFICADO'}
    sweep._persist_runtime(runtime,at=AT+timedelta(seconds=1),state='HOLD',code=result['code'],request_id=request,result=result,source_diagnostic=changed)
    with runtime.connect() as c:
        rows=c.execute('SELECT attempt_id,evidence_hash,result_json FROM paper_caucion_cash_sweep_attempts').fetchall()
    assert len(rows)==1
    row=rows[0];assert row[0]==identity and row[1]==sha256(row[2].encode()).hexdigest()
    assert json.loads(row[2])['repo_source_diagnostic']==diagnostic


def test_untrusted_fields_and_future_cycle_are_not_published():
    raw=snapshot(AT,'SECRET_PROVIDER_TEXT')
    value=repo._repo_observation_diagnostic(raw,AT)
    assert 'book_reason' not in value['terms'][0]
    raw['caucion_observations']['ARS']['cycle_at']=(AT+timedelta(seconds=1)).isoformat()
    assert repo._repo_observation_diagnostic(raw,AT)['status']=='NO_VERIFICADO'


def test_runtime_hold_retains_exact_cache_receipt_without_new_offer(runtime,monkeypatch):
    from tests.test_rc6_iol_caucion_book_runtime import _read_tick
    reads=[]
    def source(_):
        reads.append(1)
        return snapshot(AT,'REPO_FIRST_LEVEL_BID_CONFLICT')
    monkeypatch.setattr(model,'reference_snapshot',source)
    state=_read_tick(runtime,AT)
    assert state['state']=='HOLD' and state['code']=='IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS'
    with runtime.connect() as c:
        row=c.execute('SELECT result_json FROM paper_caucion_cash_sweep_attempts').fetchone()
        assert c.execute('SELECT count(*) FROM paper_caucion_allocations').fetchone()[0]==0
    assert len(reads)==1
    assert json.loads(row[0])['repo_source_diagnostic']['terms'][0]['book_reason']=='REPO_FIRST_LEVEL_BID_CONFLICT'
