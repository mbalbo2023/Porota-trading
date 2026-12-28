"""OFFHOST #323: persisted Telegram ACKs are not delivery authority."""
from datetime import datetime, timezone
import hashlib
import json
import sqlite3

import pytest

from scripts.rc6_telegram_ack_sql_audit import audit_telegram_ack

UTC = timezone.utc
CUT = datetime(2026, 12, 27, 14, 30, tzinfo=UTC)
SINCE = datetime(2026, 12, 27, 14, 0, tzinfo=UTC)
SCHEMA = """
CREATE TABLE observer_state(id INTEGER,mode TEXT,real_orders_sent);
INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
CREATE TABLE paper_notification_outbox(
 id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
 body TEXT NOT NULL, priority INTEGER NOT NULL, created_at TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'PENDING', attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt_at TEXT NOT NULL, lease_token TEXT, lease_until TEXT, sent_at TEXT,
 message_id TEXT, last_error TEXT NOT NULL DEFAULT '');
CREATE TABLE paper_notification_worker(id INTEGER PRIMARY KEY,heartbeat_at TEXT NOT NULL,
 state TEXT NOT NULL,cooldown_until TEXT,detail TEXT NOT NULL);
INSERT INTO paper_notification_worker VALUES(1,'2026-12-27T14:29:55Z','RUNNING',NULL,'SECRET-WORKER-DETAIL');
"""


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'observer_v17.db'
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA)
    return path


def insert(db, state='PENDING', **overrides):
    values = {'created_at': '2026-12-27T14:01:00+00:00', 'state': state,
              'attempts': 0, 'next_attempt_at': '2026-12-27T14:02:00+00:00',
              'lease_token': None, 'lease_until': None, 'sent_at': None,
              'message_id': None, 'last_error': ''}
    values.update(overrides)
    with sqlite3.connect(db) as c:
        index = c.execute('SELECT COUNT(*) FROM paper_notification_outbox').fetchone()[0] + 1
        keys = tuple(values)
        c.execute('INSERT INTO paper_notification_outbox(event_key,kind,body,priority,' + ','.join(keys) +
                  ') VALUES(' + ','.join(['?'] * (len(keys) + 4)) + ')',
                  (f'SECRET-EVENT-{index}', 'PAPER_FILLED_BUY', 'SECRET-BODY-TOKEN', 30,
                   *(values[key] for key in keys)))


def sent(db, **overrides):
    fields = {'attempts': 1, 'sent_at': '2026-12-27T11:05:00-03:00',
              'message_id': '987654321123456'}
    fields.update(overrides)
    insert(db, 'SENT', **fields)


def audit(db):
    return audit_telegram_ack(db, since=SINCE, now=CUT)


def test_empty_measured_denominator_is_not_delivery_proof(db):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    proof = audit(db)
    assert proof['state'] == 'OBSERVED'
    assert proof['outbox']['total'] == 0
    assert proof['outbox']['counts'] == dict.fromkeys(('PENDING','SENDING','SENT','DEAD','SUPPRESSED_WEEKEND','UNKNOWN'), 0)
    assert proof['ack_window_state'] == 'NO_EVENTS_IN_WINDOW'
    assert proof['recipient_verification_state'] == proof['release_delivery_binding_state'] == 'NO_VERIFICADO'
    assert proof['worker']['state'] == 'OBSERVED'
    assert proof['real_orders_sent'] == 0 and type(proof['real_orders_sent']) is int
    assert proof['snapshot_transaction'] and proof['query_only'] and proof['provider_requests'] == 0
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_counts_ack_clock_and_queue_reconcile_without_sensitive_rows(db):
    sent(db)
    sent(db, created_at='2026-12-27T13:00:00Z', sent_at='2026-12-27T13:05:00Z')
    sent(db, created_at='2026-12-27T13:00:00Z', sent_at='2026-12-27T14:20:00Z')
    insert(db)
    insert(db, next_attempt_at='2026-12-27T15:00:00Z')
    insert(db,'SENDING',attempts=1,lease_token='SECRET-LEASE',lease_until='2026-12-27T14:25:00Z')
    insert(db,'DEAD',attempts=8,last_error='SECRET-ERROR')
    insert(db,'SUPPRESSED_WEEKEND',attempts=1,last_error='NON_BUSINESS_DAY_ROUTINE')
    proof = audit(db)
    outbox = proof['outbox']
    assert proof['state'] == 'OBSERVED' and proof['ack_window_state'] == 'ACK_PERSISTED_IN_WINDOW'
    assert outbox['total'] == 8 and sum(outbox['counts'].values()) == 8
    assert outbox['counts'] == {'PENDING':2,'SENDING':1,'SENT':3,'DEAD':1,'SUPPRESSED_WEEKEND':1,'UNKNOWN':0}
    assert outbox['valid_acks'] == 3 and outbox['valid_acks_in_window'] == 2
    assert outbox['events_created_in_window'] == 6 and outbox['valid_acks_for_window_events'] == 1
    assert outbox['pending_due'] == 1 and outbox['expired_sending'] == 1
    assert outbox['latest_valid_ack_at'] == '2026-12-27T14:20:00+00:00'
    assert proof['recipient_verification_state'] == proof['release_delivery_binding_state'] == 'NO_VERIFICADO'
    encoded = json.dumps(proof)
    assert all(value not in encoded for value in ('SECRET-', '987654321123456', 'message_id', 'event_key', 'lease_token'))


def test_old_ack_and_no_current_event_are_explicitly_not_current_delivery(db):
    sent(db, created_at='2026-12-27T13:00:00Z', sent_at='2026-12-27T13:05:00Z')
    proof = audit(db)
    assert proof['outbox']['valid_acks'] == 1
    assert proof['outbox']['valid_acks_in_window'] == 0
    assert proof['ack_window_state'] == 'NO_EVENTS_IN_WINDOW'
    assert proof['release_delivery_binding_state'] == 'NO_VERIFICADO'


def test_event_without_ack_remains_explicit(db):
    insert(db)
    proof = audit(db)
    assert proof['ack_window_state'] == 'NO_ACK_PERSISTED_IN_WINDOW'
    assert proof['outbox']['events_created_in_window'] == 1
    assert proof['outbox']['valid_acks_in_window'] == 0


@pytest.mark.parametrize('overrides', [
    {'message_id':'0'}, {'message_id':'001'}, {'message_id':'123\0SECRET'},
    {'sent_at':'2026-12-27T14:04:00'}, {'sent_at':'2026-12-27T15:00:00Z'},
    {'sent_at':'2026-12-27T13:00:00Z'}, {'attempts':0},
    {'lease_token':'SECRET-LEASE','lease_until':'2026-12-27T15:00:00Z'},
    {'last_error':'SECRET-ERR'}])
def test_sent_row_without_valid_durable_ack_cannot_green(db, overrides):
    sent(db, **overrides)
    proof = audit(db)
    assert proof['state'] == 'BLOQUEADO'
    assert proof['outbox']['invalid_ack_rows'] == 1
    assert proof['outbox']['valid_acks'] == 0 and proof['ack_window_state'] == 'NO_VERIFICADO'
    assert 'SECRET' not in json.dumps(proof)


def test_unknown_state_and_malformed_queue_clock_not_clean(db):
    insert(db,'UNREGISTERED-SECRET')
    insert(db, next_attempt_at='2026-12-27T14:00:01')
    proof = audit(db)
    assert proof['state'] == 'BLOQUEADO' and proof['outbox']['counts']['UNKNOWN'] == 1
    assert proof['outbox']['invalid_queue_rows'] == 2
    assert 'UNREGISTERED-SECRET' not in json.dumps(proof)


def test_missing_worker_does_not_erase_ack_but_prevents_complete_observation(db):
    sent(db)
    with sqlite3.connect(db) as c:
        c.execute('DELETE FROM paper_notification_worker')
    proof = audit(db)
    assert proof['state'] == 'NO_VERIFICADO'
    assert proof['worker']['state'] == 'NO_VERIFICADO'
    assert proof['outbox']['valid_acks'] == 1
    assert proof['ack_window_state'] == 'ACK_PERSISTED_IN_WINDOW'


def test_missing_db_unverified_not_zero(tmp_path):
    path = tmp_path / 'missing.db'
    proof = audit(path)
    assert proof['state'] == 'NO_VERIFICADO' and proof['outbox'] is None
    assert not path.exists()


def test_schema_missing_is_not_measured_zero(db):
    with sqlite3.connect(db) as c:
        c.execute('DROP TABLE paper_notification_outbox')
    proof = audit(db)
    assert proof['state'] == 'NO_VERIFICADO' and proof['outbox'] is None


def test_non_integer_paper_counter_never_authorizes_ro_observation(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET real_orders_sent='0'")
    proof = audit(db)
    assert proof['state'] == 'BLOQUEADO' and proof['outbox'] is None
    assert proof['real_orders_sent'] is None


def test_invalid_cut_and_database_alias_fail_closed(db, tmp_path):
    proof = audit_telegram_ack(db, since=CUT.replace(tzinfo=None), now=CUT)
    assert proof['state'] == 'NO_VERIFICADO' and proof['outbox'] is None
    alias = tmp_path / 'alias.db'
    alias.symlink_to(db)
    proof = audit(alias)
    assert proof['state'] == 'NO_VERIFICADO' and proof['outbox'] is None


def test_non_sent_ack_fields_are_contradiction_not_success(db):
    insert(db, 'PENDING', attempts=1, sent_at='2026-12-27T14:04:00Z', message_id='987654321123456')
    proof = audit(db)
    assert proof['state'] == 'BLOQUEADO'
    assert proof['outbox']['invalid_ack_rows'] == 1 and proof['outbox']['valid_acks'] == 0


def test_queue_clock_before_creation_is_contradiction(db):
    insert(db, next_attempt_at='2026-12-27T13:59:00Z')
    insert(db,'SENDING',attempts=1,lease_token='SECRET-LEASE',lease_until='2026-12-27T13:59:00Z')
    proof = audit(db)
    assert proof['state'] == 'BLOQUEADO' and proof['outbox']['invalid_queue_rows'] == 2


def test_unknown_worker_clock_and_status_are_not_exported(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_notification_worker SET state='PRIVATE-WORKER',heartbeat_at='2026-12-27T15:00:00Z'")
    proof = audit(db)
    assert proof['state'] == 'NO_VERIFICADO' and proof['outbox']['total'] == 0
    assert 'PRIVATE-WORKER' not in json.dumps(proof)


def test_expired_query_budget_discards_observed_counts_and_counter(db, monkeypatch):
    from scripts import rc6_telegram_ack_sql_audit as module
    sent(db)
    moments = iter((10.0,))
    monkeypatch.setattr(module.time, 'monotonic', lambda: next(moments, 20.0))
    proof = audit(db)
    assert proof['state'] == 'NO_VERIFICADO' and proof['outbox'] is None
    assert proof['snapshot_transaction'] is False and proof['real_orders_sent'] is None
