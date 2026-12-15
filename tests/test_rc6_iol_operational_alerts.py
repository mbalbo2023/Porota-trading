"""Exercise the real scanner health bridge on temporary SQLite, without a sender."""
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import count
from types import SimpleNamespace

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


@pytest.mark.parametrize("feasible", [True, False])
def test_scanner_health_counts_only_selected_candidates_and_persists_complete_rotation(store, monkeypatch, feasible):
    import json
    import rc6_iol_market_gateway as gateway
    all_candidates = [(f"SYM{n}", "ACCIONES", "A-24HS") for n in range(41)]
    selected = all_candidates[:10] + [("TEST", "BONOS", "A-24HS"), ("SYM0", "ACCIONES", "INMEDIATA")]
    plan = dict(opening_identities=all_candidates, feasible=feasible, focus_feasible=True,
                catalog_status="AVAILABLE", active_budget={"status":"FEASIBLE"},
                iol_stream_coverage={"dispatch":{"rest_full_signal_window_possible":False}},
                read_scopes=[{"identity":x} for x in all_candidates])
    monkeypatch.setattr(gateway, "iol_primary_enabled", lambda: True)
    monkeypatch.setattr(observer, "_focus_coverage", lambda _: {"matched":[]})
    monkeypatch.setattr(observer, "_publish_focus_health", lambda *a, **kw: None)
    monkeypatch.setattr(observer, "_cycle_plan", lambda *a, **kw: (selected,150,0,12,plan))
    focus, symbols, _, _, _, result = observer._runtime_readiness(store)
    assert symbols == selected and focus["matched"] == all_candidates
    assert not focus["allow_new_openings"] and result["active_plan"] == plan
    with store.connect() as c:
        details = dict(c.execute("SELECT component,detail FROM api_health"))
    pit = details["PAPER_SPOT_PIT_READINESS"]
    assert "10/12" in pit and "41" in pit and "41/12" not in pit
    for component in ("PAPER_SIGNAL_ROTATION","PAPER_SIGNAL_SAMPLING"):
        text = details[component]
        payload = json.loads(text[text.index("{"):])
        assert len(text) < 1000 and "read_scopes" not in text
        assert payload["focus_count"] == 10 and payload["feasible"] is feasible
        assert payload["rotation_feasible"] is False and payload["full_catalog_feasible"] is False


def notices(store):
    with store.connect() as c:
        return c.execute('SELECT * FROM paper_notification_outbox ORDER BY id').fetchall()


def test_busy_scanner_health_cannot_kill_dispatch_or_claim_a_recovery(store, monkeypatch, capsys):
    import json
    import time
    import sqlite3

    pair(store, monkeypatch, 0)
    observe(store, monkeypatch, AUTH, 'ROJO', 2)
    with store.connect() as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        assert observer._health(store, AUTH, "VERDE", "PRIVATE", "IOL REST", success=True) is False
        assert time.monotonic() - start < 2
        logged = json.loads(capsys.readouterr().err)
        assert logged["event"] == "SCANNER_HEALTH_DEFERRED" and logged["persisted"] is False
        assert "PRIVATE" not in str(logged)
        assert blocker.execute("SELECT state FROM api_health WHERE component=?", (AUTH,)).fetchone()[0] == "ROJO"
    pair(store, monkeypatch, 3)
    assert [r["kind"] for r in notices(store)] == [RED]
    pair(store, monkeypatch, 5)
    assert [r["kind"] for r in notices(store)] == [RED, RECOVERY]
    with store.connect() as c:
        c.execute("DROP TABLE api_health")
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        observe(store, monkeypatch, AUTH, 'ROJO', 7)


@pytest.mark.parametrize("superseded", [False, True, "invalid"])
def test_deferred_readiness_uses_next_transaction_with_original_clock(store, monkeypatch, capsys, superseded):
    import json
    name = "PAPER_FOCUS_COVERAGE"
    pending = {}
    at = START.isoformat()
    monkeypatch.setattr(observer, "now_iso", lambda: at)
    with store.connect() as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert not observer._health(store, name, "AMARILLO", "private", "test", deferred=pending)
    assert set(pending) == {name}
    later = (START + timedelta(seconds=1)).isoformat()
    monkeypatch.setattr(observer, "now_iso", lambda: later)
    if superseded:
        observer._health(store, name, "ROJO", "newer", "test")
        if superseded == "invalid":
            later = "invalid"
            with store.connect() as db:
                db.execute("UPDATE api_health SET checked_at=? WHERE component=?", (later, name))
    assert observer._health(store, "PAPER_SPOT_PIT_READINESS", "AMARILLO", "x", "test", deferred=pending)
    assert not pending
    logs = [json.loads(s) for s in capsys.readouterr().err.splitlines()]
    assert len(logs) == (1 if superseded else 2) and "private" not in str(logs)
    if not superseded:
        assert logs[-1]["event"] == "SCANNER_HEALTH_PERSISTED" and logs[-1]["observed_at"] == at
    with store.connect() as db:
        row = db.execute("select state,checked_at,last_success_at from api_health where component=?", (name,)).fetchone()
        assert tuple(row) == (("ROJO", later, None) if superseded else ("AMARILLO", at, None))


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


def test_scanner_partial_success_does_not_recover_through_a_429(tmp_path, monkeypatch):
    """Exercise the producer, including its two independent Gateway samples."""
    import bv_paper_runtime as runtime
    import rc6_iol_market_gateway as gateway
    from iol_rest_readonly_rc6 import IOLRestError

    monkeypatch.setenv('POROTA_RC6_MARKET_PROVIDER', 'IOL_REST')
    monkeypatch.delenv('POROTA_RUNTIME_SCHEMA_READY', raising=False)
    monkeypatch.setattr(observer, 'DB_PATH', str(tmp_path / 'scanner.sqlite'))
    store = observer.runtime_store(observer.DB_PATH)
    monkeypatch.setattr(observer, 'STOP', False)
    clock = count()
    monkeypatch.setattr(observer, 'now_iso', lambda: (START + timedelta(milliseconds=next(clock))).isoformat())
    monkeypatch.setattr(observer.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(observer.operations, 'service_tick', lambda *_: None)
    monkeypatch.setattr(observer, '_market_phase', lambda: 'OPEN')
    monkeypatch.setattr(observer, '_announce_phase', lambda *_: None)
    monkeypatch.setattr(observer, '_public_probe', lambda *_, **__: None)
    monkeypatch.setattr(observer, '_publish_economic_shadow_health', lambda *_: None)
    monkeypatch.setattr(observer, '_refresh_iol_trade_before_dispatch', lambda *_, **__: None)
    broker = SimpleNamespace(on_quote=lambda *_, **__: None, settle_cauciones=lambda: None,
                             mark_equity=lambda *_: None, quote_max_age_seconds=30, trade_max_age_seconds=60)
    monkeypatch.setattr(runtime, 'broker_from_environment', lambda *_, **__: broker)
    keys = [(ticker, 'ACCIONES', 'BYMA', 'ARS', 'A-24HS') for ticker in ('GGAL', 'YPFD')]
    requests = [(key[0], key[1], key[4]) for key in keys]
    scopes = [dict(request=req, identity=key, priority='HOT') for req, key in zip(requests, keys)]
    monkeypatch.setattr(observer, '_runtime_readiness', lambda *_, **__: (
        {'matched': []}, requests, 2, 0, 0, {'feasible': False, 'active_plan': {
            'catalog_status': 'AVAILABLE', 'read_scopes': scopes}}))
    generation = 'a' * 64
    reader = SimpleNamespace(recent_trades=lambda: (), close=lambda: None, metrics={
        'authenticated': True, 'session_generation': generation, 'rate_limited_attempts': 0,
        'wire_budget': {'cooldown_seconds': 0}})
    monkeypatch.setattr(gateway, 'connect_iol_gateway_reader', lambda *_, **__: reader)
    cycles = iter(('local', 'rejected', 'ok', 'partial', 'ok', 'blocked'))
    cycle = next(cycles)
    results = []

    def read(*args, identity, **kwargs):
        if cycle == 'local':
            raise IOLRestError('IOL_GATEWAY_RATE_HOLD')
        if cycle == 'rejected' or (cycle == 'partial' and identity == keys[1]):
            reader.metrics = {**reader.metrics, 'rate_limited_attempts': reader.metrics['rate_limited_attempts'] + 1}
            raise IOLRestError('IOL_REST_HTTP_ERROR', status_code=429)
        at = observer.now_iso()
        return observer.Quote(*identity[:2], identity[4], *(Decimal('100') for _ in range(5)), at,
            currency='ARS', market='BYMA', metadata_source='IOL_REST', trade_at=at, book_at=at,
            last_kind='TRADE', opening_block_reason='CONTRACT_UNVERIFIED' if cycle == 'blocked' else '',
            iol_trade_evidence={'identity': list(identity), 'trade_at': at, 'received_at': at,
                                'gateway_generation': generation})

    def finish(*args, **kwargs):
        nonlocal cycle
        with store.connect() as db:
            state, = db.execute('SELECT state FROM api_health WHERE component=?', (MARKET,)).fetchone()
        results.append((cycle, state, [row['kind'] for row in notices(store)]))
        cycle = next(cycles, None)
        observer.STOP = cycle is None
        return None, ()

    monkeypatch.setattr(observer, '_read_scanner_quote', read)
    monkeypatch.setattr(observer, '_wait_iol_activity', finish)
    monkeypatch.setattr(observer, 'time', SimpleNamespace(
        **{k: getattr(observer.time, k) for k in ('time', 'monotonic', 'perf_counter')}, sleep=finish))
    assert observer.run() == 0
    assert results == [('local', 'AMARILLO', []), ('rejected', 'ROJO', [RED]), ('ok', 'VERDE', [RED]),
                       ('partial', 'AMARILLO', [RED]), ('ok', 'VERDE', [RED]),
                       ('blocked', 'VERDE', [RED, RECOVERY])]


@pytest.mark.parametrize('scenario', [
    'clean', 'new_429', 'counter_reset', 'missing_counter', 'pause_before', 'pause_after',
    'invalid_budget', 'owner_changed', 'wrong_generation', 'wrong_identity', 'expired_trade',
    'expired_book', 'stopped', 'partial_local_pause',
])
def test_recovery_checks_the_gateway_and_the_pair_at_cycle_end(scenario):
    at = START.isoformat()
    identity = ('GGAL', 'ACCIONES', 'BYMA', 'ARS', 'A-24HS')
    generation = 'a' * 64
    before = dict(authenticated=True, session_generation=generation, rate_limited_attempts=3,
                  wire_budget={'cooldown_seconds': 1 if scenario == 'pause_before' else 0})
    after = dict(before, wire_budget={'cooldown_seconds': 1 if scenario == 'pause_after' else 0})
    after.update({'new_429': {'rate_limited_attempts': 4}, 'counter_reset': {'rate_limited_attempts': 0},
                  'invalid_budget': {'wire_budget': 'unknown'}, 'missing_counter': {'rate_limited_attempts': None},
                  'owner_changed': {'session_generation': 'b' * 64}}.get(scenario, {}))
    evidence = dict(identity=list(identity), trade_at=at, received_at=at,
                    gateway_generation='b' * 64 if scenario == 'wrong_generation' else generation)
    quote = observer.Quote('YPFD' if scenario == 'wrong_identity' else 'GGAL', 'ACCIONES', 'A-24HS',
        *(Decimal('100') for _ in range(5)), at, currency='ARS', market='BYMA', metadata_source='IOL_REST',
        trade_at=at, book_at=at, last_kind='TRADE', iol_trade_evidence=evidence)
    # Both clocks are fresh when read. A long batch may outlast either deadline.
    broker = SimpleNamespace(quote_max_age_seconds=1 if scenario == 'expired_book' else 30,
                             trade_max_age_seconds=1 if scenario == 'expired_trade' else 60)
    interruption = {'stopped': 'SCANNER_STOP_REQUESTED', 'partial_local_pause': 'IOL_GATEWAY_RATE_HOLD'}
    state, note = observer._iol_market_health(before, after, requested=1, samples=[(quote, identity)],
        broker=broker, at=(START + timedelta(seconds=2)).isoformat(), interruption=interruption.get(scenario))
    assert state == ('VERDE' if scenario == 'clean' else 'AMARILLO')
    assert ('HTTP 429' in note) == (scenario == 'new_429')
