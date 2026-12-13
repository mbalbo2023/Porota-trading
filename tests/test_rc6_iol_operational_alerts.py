"""Exercise the real scanner health bridge on temporary SQLite, without a sender."""
from datetime import datetime, timedelta

import pytest

import bf_production_paper_observer as observer
import rc6_operational_alerts as alerts


START = datetime.fromisoformat('2026-12-11T11:00:00-03:00')
AUTH = 'IOL_REST_AUTH'
MARKET = 'IOL_REST_MARKETDATA'
RED = 'OPERATIONAL_HEALTH_RED'
RECOVERY = 'OPERATIONAL_HEALTH_RECOVERY'


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv('POROTA_RUNTIME_SCHEMA_READY', raising=False)
    db = observer.PaperStore(str(tmp_path / 'paper.sqlite'))
    observer._support_schema(db)
    return db


def observe(store, monkeypatch, component, state, seconds, *, success=None, source='IOL REST'):
    at = (START + timedelta(seconds=seconds)).isoformat()
    monkeypatch.setattr(observer, 'now_iso', lambda: at)
    observer._health(store, component, state, 'Authorization: Bearer private', source,
                     success=state == 'VERDE' if success is None else success)


def pair(store, monkeypatch, seconds):
    observe(store, monkeypatch, AUTH, 'VERDE', seconds)
    observe(store, monkeypatch, MARKET, 'VERDE', seconds + 1)


def notices(store):
    with store.connect() as c:
        return c.execute('SELECT * FROM paper_notification_outbox ORDER BY id').fetchall()


def test_iol_incident_survives_restart_and_recovers_once(store, monkeypatch):
    pair(store, monkeypatch, 0)
    observe(store, monkeypatch, AUTH, 'ROJO', 2)
    observe(store, monkeypatch, MARKET, 'ROJO', 3)
    observe(store, monkeypatch, AUTH, 'AMARILLO', 4)
    observe(store, monkeypatch, AUTH, 'ERROR', 5)
    pair(store, monkeypatch, 6)
    assert [row['kind'] for row in notices(store)] == [RED]
    store = observer.PaperStore(store.path)
    observer._support_schema(store)
    pair(store, monkeypatch, 8)
    pair(store, monkeypatch, 10)
    observe(store, monkeypatch, MARKET, 'RATE_LIMIT', 12)
    observe(store, monkeypatch, MARKET, 'COOLDOWN', 13)
    notices_seen = notices(store)
    assert [row['kind'] for row in notices_seen] == [RED, RECOVERY, RED]
    assert [row['priority'] for row in notices_seen] == [5, 8, 5]
    first, recovered, second = notices_seen
    assert AUTH in first['event_key'] and MARKET in second['event_key']
    assert recovered['event_key'] == first['event_key'].replace(':BAD:', ':GOOD:')
    assert all('private' not in r['body'] and r['state'] == 'PENDING' for r in notices_seen)
    with store.connect() as c:
        assert c.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0
        assert not c.execute("SELECT 1 FROM paper_events WHERE event_type='OPERATIONAL_ALERT_ERROR'").fetchone()


def test_iol_recovery_requires_two_fresh_uninterrupted_cycles(store, monkeypatch):
    observe(store, monkeypatch, MARKET, 'ROJO', 0)
    pair(store, monkeypatch, 1)
    # Stale successes, attachment, invalidated AUTH and duplicate MARKETDATA are insufficient.
    observe(store, monkeypatch, AUTH, 'VERDE', 3)
    observe(store, monkeypatch, MARKET, 'VERDE', 4, success=False)
    pair(store, monkeypatch, 5)
    observe(store, monkeypatch, AUTH, 'AMARILLO', 7)
    pair(store, monkeypatch, 8)
    observe(store, monkeypatch, AUTH, 'VERDE', 10)
    observe(store, monkeypatch, AUTH, 'ROJO', 11)
    observe(store, monkeypatch, MARKET, 'VERDE', 12)
    pair(store, monkeypatch, 13)
    observe(store, monkeypatch, MARKET, 'VERDE', 15)
    pair(store, monkeypatch, 16)
    pair(store, monkeypatch, 16)
    pair(store, monkeypatch, 1)
    pair(store, monkeypatch, 317)
    pair(store, monkeypatch, 3 * 86400)
    assert [r['kind'] for r in notices(store)] == [RED]
    pair(store, monkeypatch, 3 * 86400 + 2)
    assert [r['kind'] for r in notices(store)] == [RED, RECOVERY]


def test_only_exact_iol_components_during_byma_spot_session(store, monkeypatch):
    observe(store, monkeypatch, AUTH, 'ROJO', -3 * 86400)  # BYMA holiday
    observe(store, monkeypatch, AUTH, 'ROJO', -1801)  # preopen
    observe(store, monkeypatch, 'IOL_REST_HISTORY', 'ROJO', 0)
    observe(store, monkeypatch, MARKET, 'ROJO', 1, source='IOL MCP')
    observe(store, monkeypatch, MARKET, 'AMARILLO', 2)
    observe(store, monkeypatch, MARKET, 'ROJO', 6 * 3600)  # close
    observe(store, monkeypatch, AUTH, 'ROJO', 86400)  # Saturday
    assert not notices(store)


def test_failed_enqueue_preserves_health_without_swallowing_the_incident(store, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError('simulated outbox failure')

    with monkeypatch.context() as isolated:
        isolated.setattr(alerts, 'enqueue', fail)
        observe(store, isolated, MARKET, 'ROJO', 0)
    with store.connect() as c:
        assert c.execute('SELECT state FROM api_health WHERE component=?', (MARKET,)).fetchone()[0] == 'ROJO'
        assert c.execute("SELECT detail FROM paper_events WHERE event_type='OPERATIONAL_ALERT_ERROR'").fetchone()[0] == 'RuntimeError'
        assert not c.execute('SELECT 1 FROM paper_iol_health_incident').fetchone()
    observe(store, monkeypatch, MARKET, 'ROJO', 1)
    assert [r['kind'] for r in notices(store)] == [RED]
