"""Synthetic local DB + physical-identity doubles; no Telegram/host execution."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from scripts import rc6_telegram_ack_postflight as postflight
from scripts import porota_rootless_host as host_api
from scripts.porota_rootless_host import DB_RELATIVE, database_snapshot

UTC = timezone.utc
NOW = datetime(2026, 12, 28, 16, 0, tzinfo=UTC)
SHA = 'a' * 40
TREE = 'b' * 40
IMAGE = 'sha256:' + 'c' * 64
CID = 'd' * 64
ATTEMPT = '52300000000-1'


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    db = tmp_path / DB_RELATIVE
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as c:
        c.executescript('''CREATE TABLE observer_state(id INTEGER,mode TEXT,real_orders_sent);
          INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
          CREATE TABLE paper_workspace(id INTEGER,dataset_id TEXT);
          INSERT INTO paper_workspace VALUES(1,'PRIVATE-DATASET');
          CREATE TABLE paper_notification_outbox(id INTEGER PRIMARY KEY,event_key TEXT,kind TEXT,body TEXT,
            priority INTEGER, created_at TEXT,state TEXT,attempts INTEGER,next_attempt_at TEXT,lease_token TEXT,
            lease_until TEXT,sent_at TEXT,message_id TEXT,last_error TEXT);
          CREATE TABLE paper_notification_worker(id INTEGER,heartbeat_at TEXT,state TEXT,cooldown_until TEXT,detail TEXT);
          INSERT INTO paper_notification_worker VALUES(1,'2026-12-28T15:59:55Z','RUNNING',NULL,'SECRET-WORKER');
          INSERT INTO paper_notification_outbox VALUES(1,'SECRET-EVENT','PAPER_FILLED_BUY','SECRET-BODY',30,
           '2026-12-28T14:01:00Z','SENT',1,'2026-12-28T14:02:00Z',NULL,NULL,'2026-12-28T15:30:00Z','987654321','');
        ''')
    release = {'source_sha': SHA, 'source_tree': TREE, 'image_id': IMAGE}
    current = {**release, 'attempt': ATTEMPT, 'state': 'VALIDADO_RUNTIME', 'runtime_topology': 'PAPER_ONLY_V1',
               'market_provider':'IOL_REST','operating_mode':'PRODUCTION_PAPER','execution_mode':'SIMULATION',
               'real_orders_sent':0, 'roles': {'observer':CID,'dashboard':'e'*64}, 'database':database_snapshot(db)}
    marker = tmp_path/'data/deploy/CURRENT_STATE_V2.json'
    marker.parent.mkdir()
    data = {'candidate_sha':SHA,'candidate_tree_sha':TREE,'image_id':IMAGE,'validation_status':'VALIDATED_RUNTIME',
            'market_provider':'IOL_REST','mode':'PRODUCTION_PAPER','real_orders_sent':0,'real_order_capability':'BLOCKED',
            'real_order_routes':'NOT_CALLED','deployment_backend':'ROOTLESS_SPLIT','recorded_at':'2026-12-28T15:00:00Z'}
    marker.write_text(json.dumps(data))
    state = {'Running':True,'Restarting':False,'Pid':77,'StartedAt':'2026-12-28T14:59:59.123456789Z'}
    inspection = {'Id':CID,'State':state,'RestartCount':0}
    def check_role(document, role):
        assert document == current and role == 'observer'
        return deepcopy(inspection)
    manager = SimpleNamespace(root=tmp_path,identity=object(),check_role=check_role)
    monkeypatch.setattr(host_api, 'read_release_state', lambda identity: (deepcopy(current),deepcopy(release)))
    return SimpleNamespace(manager=manager,current=current,db=db,marker=marker,marker_data=data,inspection=inspection)


def observe(r):
    return postflight.observe_telegram_postflight(r.manager,r.current,now=NOW,host_api=host_api)


def test_real_sql_release_window_and_private_fields(runtime):
    original = hashlib.sha256(runtime.db.read_bytes()).hexdigest()
    receipt = observe(runtime)
    assert receipt['state'] == 'OBSERVED'
    assert receipt['source_sha'] == SHA and receipt['source_tree'] == TREE and receipt['attempt'] == ATTEMPT
    assert receipt['image_id'] == IMAGE and receipt['observer_cid'] == CID
    assert receipt['window_started_at'] == '2026-12-28T15:00:00+00:00'
    assert receipt['observed_at'] == NOW.isoformat()
    assert receipt['runtime_identity_state'] == 'OBSERVED'
    assert receipt['sql_ack']['outbox']['valid_acks_in_window'] == 1
    assert receipt['sql_ack']['outbox']['valid_acks_for_window_events'] == 0
    assert receipt['recipient_verification_state'] == receipt['release_delivery_binding_state'] == 'NO_VERIFICADO'
    assert receipt['provider_requests'] == receipt['real_orders_sent'] == 0
    assert receipt['read_only'] is True and receipt['admission_authority'] is False
    assert not any(x in json.dumps(receipt) for x in ('SECRET','987654321','PRIVATE-DATASET',str(runtime.db),'message_id'))
    assert hashlib.sha256(runtime.db.read_bytes()).hexdigest() == original
    assert postflight.telegram_postflight_valid(receipt,runtime.current,host_api=host_api)


def test_restarted_observer_does_not_attribute_earlier_ack(runtime):
    runtime.inspection['State']['StartedAt']='2026-12-28T15:45:00.123456789Z'
    runtime.inspection['RestartCount']=2
    receipt=observe(runtime)
    assert receipt['state']=='OBSERVED'
    assert receipt['window_started_at']=='2026-12-28T15:45:00.123457+00:00'
    assert receipt['sql_ack']['ack_window_state']=='NO_EVENTS_IN_WINDOW'
    assert receipt['sql_ack']['outbox']['valid_acks']==1
    assert receipt['sql_ack']['outbox']['valid_acks_in_window']==0


@pytest.mark.parametrize('change',[
    {'candidate_sha':'f'*40}, {'candidate_tree_sha':'f'*40}, {'image_id':'sha256:'+'f'*64},
    {'real_orders_sent':False}, {'real_orders_sent':1}, {'validation_status':'NO_VERIFICADO'},
    {'recorded_at':'2026-12-28T17:00:00Z'}, {'recorded_at':'2026-12-28T15:00:00'},
    {'mode':'REAL'}, {'real_order_capability':'ALLOWED'}])
def test_marker_mismatch_prevents_sql(runtime,monkeypatch,change):
    runtime.marker_data.update(change)
    runtime.marker.write_text(json.dumps(runtime.marker_data))
    monkeypatch.setattr(postflight,'audit_telegram_ack',lambda *a,**kw: pytest.fail('unexpected SQL audit'))
    receipt=observe(runtime)
    assert receipt['state']!='OBSERVED' and receipt['sql_ack'] is None


@pytest.mark.parametrize('drift',['observer','database','marker','release'])
def test_identity_drift_discards_entire_sql_result(runtime,monkeypatch,drift):
    original=postflight.audit_telegram_ack
    def changed(*a,**kw):
        result=original(*a,**kw)
        if drift=='observer': runtime.inspection['State']['Pid']+=1
        elif drift=='database':
            with sqlite3.connect(runtime.db) as c: c.execute("UPDATE paper_workspace SET dataset_id='OTHER'")
        elif drift=='marker': runtime.marker.write_text(json.dumps({**runtime.marker_data,'recorded_at':'2026-12-28T15:01:00Z'}))
        elif drift=='release':
            monkeypatch.setattr(host_api,'read_release_state',lambda identity: ({**runtime.current,'attempt':'other'},runtime.current))
        return result
    monkeypatch.setattr(postflight,'audit_telegram_ack',changed)
    receipt=observe(runtime)
    assert receipt['state']!='OBSERVED' and receipt['sql_ack'] is None
    assert receipt['runtime_identity_state']!='OBSERVED' and receipt['real_orders_sent'] is None


def test_actual_missing_worker_is_no_verificado(runtime):
    with sqlite3.connect(runtime.db) as c: c.execute('DELETE FROM paper_notification_worker')
    result=observe(runtime)
    assert result['state']=='NO_VERIFICADO' and result['runtime_identity_state']=='OBSERVED'
    assert result['sql_ack']['outbox']['valid_acks']==1
    assert postflight.telegram_postflight_valid(result,runtime.current,host_api=host_api)


def test_actual_contradiction_propagates_blocked(runtime):
    with sqlite3.connect(runtime.db) as c: c.execute("UPDATE paper_notification_outbox SET message_id='0'")
    result=observe(runtime)
    assert result['state']=='BLOQUEADO' and result['runtime_identity_state']=='OBSERVED'
    assert result['sql_ack']['outbox']['invalid_ack_rows']==1
    assert postflight.telegram_postflight_valid(result,runtime.current,host_api=host_api)


@pytest.mark.parametrize('mutate',[
    lambda x:x.update(source_tree='f'*40), lambda x:x.update(attempt='other'),
    lambda x:x.update(recipient_verification_state='OBSERVED'), lambda x:x.update(admission_authority=True),
    lambda x:x['sql_ack'].update(provider_requests=1), lambda x:x['sql_ack']['outbox'].update(valid_acks_in_window=100),
    lambda x:x['sql_ack']['worker'].update(detail='PRIVATE'), lambda x:x.update(observed_at='2026-12-28T17:00:00Z')])
def test_consumer_rejects_tampered_receipt(runtime,mutate):
    result=observe(runtime)
    mutate(result)
    assert not postflight.telegram_postflight_valid(result,runtime.current,host_api=host_api)


def test_missing_outbox_is_unverified_not_empty(runtime):
    with sqlite3.connect(runtime.db) as c: c.execute('DROP TABLE paper_notification_outbox')
    result=observe(runtime)
    assert result['state']=='NO_VERIFICADO' and result['runtime_identity_state']=='OBSERVED'
    assert result['sql_ack']['outbox'] is None and result['real_orders_sent'] is None
    assert postflight.telegram_postflight_valid(result,runtime.current,host_api=host_api)


def test_measured_empty_denominator_not_delivery_proof(runtime):
    with sqlite3.connect(runtime.db) as c: c.execute('DELETE FROM paper_notification_outbox')
    result=observe(runtime)
    assert result['state']=='OBSERVED' and result['sql_ack']['outbox']['total']==0
    assert result['sql_ack']['ack_window_state']=='NO_EVENTS_IN_WINDOW'
    assert result['release_delivery_binding_state']=='NO_VERIFICADO'


def test_window_cannot_exceed_24h_even_on_long_running_observer(runtime):
    runtime.marker_data['recorded_at']='2026-12-20T12:00:00Z'
    runtime.marker.write_text(json.dumps(runtime.marker_data))
    runtime.inspection['State']['StartedAt']='2026-12-20T11:59:00Z'
    result=observe(runtime)
    assert result['state']=='OBSERVED' and result['window_started_at']=='2026-12-27T16:00:00+00:00'


@pytest.mark.parametrize('raw',['future','stopped','alias','duplicate','fifo'])
def test_invalid_runtime_or_marker_never_calls_aggregate(runtime,monkeypatch,raw):
    if raw=='future': runtime.inspection['State']['StartedAt']='2026-12-29T00:00:00Z'
    elif raw=='stopped': runtime.inspection['State']['Running']=False
    elif raw=='alias':
        alternate=runtime.marker.with_suffix('.other')
        runtime.marker.rename(alternate)
        runtime.marker.symlink_to(alternate)
    elif raw=='duplicate':
        runtime.marker.write_text('{"candidate_sha":"WRONG",' + json.dumps(runtime.marker_data)[1:])
    elif raw=='fifo':
        import os
        runtime.marker.unlink()
        os.mkfifo(runtime.marker)
    monkeypatch.setattr(postflight,'audit_telegram_ack',lambda *a,**kw: pytest.fail('unexpected SQL audit'))
    result=observe(runtime)
    assert result['state']=='NO_VERIFICADO' and result['sql_ack'] is None
