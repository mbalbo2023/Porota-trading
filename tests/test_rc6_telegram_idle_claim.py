"""No idle optional notification claim may monopolize the WAL writer."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from bn_telegram_bus import (
    CLAIM_HINT_SQL, HEARTBEAT_SECONDS, LIVE_LEASE_SQL,
    NEXT_PENDING_SQL, DeliveryError, OutboxWorker, enqueue, init_schema,
)


NOW = datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc)
AT = NOW.isoformat()


class Store:
    def __init__(self, path, before_begin=None, trace=None):
        self.path = str(path)
        self.before_begin = before_begin
        self.trace = trace

    def connect(self):
        hook = self.before_begin

        class HookedConnection(sqlite3.Connection):
            def execute(self, statement, parameters=()):
                if statement == "BEGIN IMMEDIATE" and hook is not None:
                    hook()
                return super().execute(statement, parameters)

        c = sqlite3.connect(self.path, timeout=.05, factory=HookedConnection)
        c.row_factory = sqlite3.Row
        if self.trace is not None:
            c.set_trace_callback(self.trace)
        return c


class IdleClaim(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(Path(self.directory.name) / 'paper.db')
        with closing(self.store.connect()) as c, c:
            self.assertEqual(c.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
            c.execute('CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_type TEXT,detail TEXT,paper_id TEXT,event_at TEXT,source TEXT)')
        init_schema(self.store)
        self.worker = OutboxWorker(self.store, clock_fn=lambda: NOW)

    def create(self, key='event1', at=AT, **changes):
        with closing(self.store.connect()) as c, c:
            enqueue(c, key, 'TEST', 'test', at)
            if changes:
                c.execute('UPDATE paper_notification_outbox SET ' + ','.join(f'{k}=?' for k in changes) + ' WHERE event_key=?', (*changes.values(), key))

    def row(self, key='event1'):
        with closing(self.store.connect()) as c:
            return dict(c.execute('SELECT * FROM paper_notification_outbox WHERE event_key=?', (key,)).fetchone())

    def test_schema_migration_preserves_borrowed_shared_connection(self):
        # Like the PAPER fund-risk MemoryBook, the migration owner may provide
        # one connection for a sequence of schema initializers.
        with closing(sqlite3.connect(':memory:')) as c:
            c.execute('CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_type TEXT,detail TEXT,paper_id TEXT,event_at TEXT,source TEXT)')

            class BorrowedStore:
                def connect(self):
                    return c

            store = BorrowedStore()
            init_schema(store)
            init_schema(store)
            with c:
                self.assertTrue(enqueue(c, 'new', 'TEST', 'test', AT))
                c.execute('CREATE TABLE subsequent_migration(value TEXT)')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM paper_notification_outbox').fetchone()[0], 1)
            indexes = {row[1] for row in c.execute('PRAGMA index_list(paper_notification_outbox)')}
            self.assertTrue({'idx_rc6_notification_pending', 'idx_rc6_notification_sending'} <= indexes)

    def assert_no_writer(self):
        calls = []
        read_worker = OutboxWorker(Store(self.store.path, before_begin=lambda: calls.append('BEGIN')),
                                  clock_fn=lambda: NOW)
        # A genuine competing WAL writer is active; a read hint can still run.
        with closing(self.store.connect()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                self.assertIsNone(read_worker.claim())
                self.assertEqual(calls, [])
            finally:
                c.rollback()

    def test_empty_queue_does_not_attempt_writer(self):
        self.assert_no_writer()

    def test_future_pending_does_not_attempt_writer(self):
        self.create(next_attempt_at=(NOW + timedelta(seconds=60)).isoformat())
        self.assert_no_writer()
        self.assertEqual(self.row()['state'], 'PENDING')

    def test_active_lease_does_not_attempt_writer(self):
        self.create(state='SENDING', lease_token='other', lease_until=(NOW + timedelta(seconds=60)).isoformat())
        self.create(key='event2')
        self.assert_no_writer()
        self.assertEqual(self.row()['lease_token'], 'other')
        self.assertEqual(self.row('event2')['state'], 'PENDING')

    def test_cooldown_does_not_attempt_writer(self):
        self.create()
        self.worker.status('RUNNING')
        with closing(self.store.connect()) as c, c:
            c.execute('UPDATE paper_notification_worker SET cooldown_until=? WHERE id=1', ((NOW+timedelta(minutes=1)).isoformat(),))
        self.assert_no_writer()
        self.assertEqual(self.row()['attempts'], 0)

    def test_expired_lease_recovered_under_writer(self):
        self.create(state='SENDING', attempts=1, lease_token='old', lease_until=(NOW - timedelta(seconds=1)).isoformat())
        claimed = self.worker.claim()
        self.assertEqual(claimed['state'], 'SENDING')
        self.assertEqual(claimed['attempts'], 2)
        self.assertNotEqual(claimed['lease_token'], 'old')
        self.assertEqual(claimed['last_error'], 'DELIVERY_UNKNOWN_AFTER_RESTART')

    def test_exhausted_future_pending_marked_dead(self):
        self.create(attempts=8, next_attempt_at=(NOW + timedelta(days=1)).isoformat())
        self.assertIsNone(self.worker.claim())
        self.assertEqual(self.row()['state'], 'DEAD')

    def test_race_positive_hint_rechecks_lease(self):
        self.create()
        self.create(key='event2')
        competitor_claims = []
        def before_begin():
            competitor_claims.append(self.worker.claim())
        challenger = OutboxWorker(Store(self.store.path, before_begin=before_begin), clock_fn=lambda: NOW)
        self.assertIsNone(challenger.claim())
        self.assertEqual(len(competitor_claims), 1)
        self.assertEqual(competitor_claims[0]['event_key'], 'event1')
        self.assertEqual(self.row()['attempts'], 1)
        self.assertEqual(self.row('event2')['attempts'], 0)

    def test_race_positive_hint_rechecks_cooldown(self):
        self.create()
        self.worker.status('RUNNING')
        def before_begin():
            with closing(self.store.connect()) as c, c:
                c.execute('UPDATE paper_notification_worker SET cooldown_until=? WHERE id=1', ((NOW+timedelta(minutes=1)).isoformat(),))
        worker = OutboxWorker(Store(self.store.path, before_begin=before_begin), clock_fn=lambda: NOW)
        self.assertIsNone(worker.claim())
        self.assertEqual(self.row()['attempts'], 0)


    def worker_state(self):
        with closing(self.store.connect()) as c:
            return dict(c.execute('SELECT * FROM paper_notification_worker WHERE id=1').fetchone())

    def test_idle_ticks_heartbeat_bound_without_wal_writes_or_delivery_delay(self):
        clock = [NOW]
        writes = []
        sent = []
        def trace(statement):
            if statement.lstrip().upper().startswith(('UPDATE ', 'INSERT ', 'BEGIN ')):
                writes.append(statement)
        worker = OutboxWorker(Store(self.store.path, trace=trace),
                              clock_fn=lambda: clock[0], send=lambda body: sent.append(body) or '42')
        self.assertFalse(worker.tick())
        self.assertEqual(self.worker_state()['heartbeat_at'], AT)
        writes.clear()
        # Repeated real ticks, not just claim(), must work while another WAL
        # writer is active, without attempting a heartbeat or claiming a row.
        with closing(self.store.connect()) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                for second in range(1, HEARTBEAT_SECONDS):
                    clock[0] = NOW + timedelta(seconds=second)
                    self.assertFalse(worker.tick())
                self.assertEqual(writes, [])
            finally:
                c.rollback()
        clock[0] = NOW + timedelta(seconds=HEARTBEAT_SECONDS)
        self.assertFalse(worker.tick())
        self.assertEqual(self.worker_state()['heartbeat_at'], clock[0].isoformat())
        self.assertEqual(len([v for v in writes if v.lstrip().upper().startswith('UPDATE ')]), 1)
        # New due work must not wait ten seconds for the heartbeat cadence.
        clock[0] += timedelta(seconds=1)
        self.create(at=clock[0].isoformat())
        self.assertTrue(worker.tick())
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.row()['state'], 'SENT')
        self.assertEqual(self.worker_state()['detail'], 'ACK confirmado')
        # A liveness pulse after the send preserves its factual ACK.
        clock[0] += timedelta(seconds=HEARTBEAT_SECONDS)
        self.assertFalse(worker.tick())
        self.assertEqual(self.worker_state()['detail'], 'ACK confirmado')
        self.assertEqual(self.worker_state()['heartbeat_at'], clock[0].isoformat())

    def test_429_cooldown_and_delivery_state_survive_idle_pulse_then_recover(self):
        clock = [NOW]
        sent = []
        def send(body):
            sent.append(body)
            if len(sent) == 1:
                raise DeliveryError(429, retry_after=60)
            return '42'
        worker = OutboxWorker(self.store, clock_fn=lambda: clock[0], send=send)
        self.create()
        self.assertTrue(worker.tick())
        receipt = self.worker_state()
        self.assertEqual(receipt['state'], 'DELIVERY_ERROR')
        clock[0] += timedelta(seconds=HEARTBEAT_SECONDS)
        self.assertFalse(worker.tick())
        current = self.worker_state()
        self.assertEqual(current['heartbeat_at'], clock[0].isoformat())
        for field in ('state', 'detail', 'cooldown_until'):
            self.assertEqual(current[field], receipt[field])
        clock[0] = NOW + timedelta(seconds=59)
        self.assertFalse(worker.tick())
        self.assertEqual(len(sent), 1)
        clock[0] += timedelta(seconds=1)
        self.assertTrue(worker.tick())
        self.assertEqual(self.worker_state()['detail'], 'ACK confirmado')
        self.assertEqual(self.row()['attempts'], 2)

    def test_unconfigured_and_changed_worker_states_publish_immediately(self):
        clock = [NOW]
        worker = OutboxWorker(self.store, clock_fn=lambda: clock[0])
        self.assertFalse(worker.tick())
        self.assertEqual(self.worker_state()['state'], 'NOT_CONFIGURED')
        clock[0] += timedelta(seconds=1)
        self.assertFalse(worker.tick())
        self.assertEqual(self.worker_state()['heartbeat_at'], AT)
        worker.status('ERROR', 'test_error')
        self.assertEqual(self.worker_state()['state'], 'ERROR')
        self.assertEqual(self.worker_state()['heartbeat_at'], clock[0].isoformat())
        worker.send = lambda _: '42'
        self.assertFalse(worker.tick())
        self.assertEqual(self.worker_state()['state'], 'RUNNING')
        worker.status('STOPPED')
        self.assertEqual(self.worker_state()['state'], 'STOPPED')

    def test_live_queue_indexes_exclude_terminal_history_and_preserve_priority(self):
        with closing(self.store.connect()) as c, c:
            c.executemany("""INSERT INTO paper_notification_outbox
                (event_key,kind,body,priority,created_at,state,next_attempt_at)
                VALUES(?, 'TEST','test',30,?,'SENT',?)""",
                [(f'old{i}', AT, AT) for i in range(2000)])
        self.create('due_regular', priority=30)
        # Same instant in another offset: not lexical timestamp comparison.
        self.create('due_urgent', priority=0,
                    next_attempt_at='2026-12-21T16:00:00-03:00')
        self.create('future', next_attempt_at=(NOW + timedelta(seconds=1)).isoformat(), priority=0)
        self.create('invalid', next_attempt_at='malformed', priority=0)
        # Simulate an installed DB upgraded by canonical schema owner. It
        # retains all terminal receipts, unchanged, through idempotent migration.
        with closing(self.store.connect()) as c, c:
            c.execute('DROP INDEX idx_rc6_notification_pending')
            c.execute('DROP INDEX idx_rc6_notification_sending')
        init_schema(self.store)
        init_schema(self.store)
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM paper_notification_outbox WHERE state='SENT'").fetchone()[0], 2000)
            for sql, params, indexes in (
                (CLAIM_HINT_SQL, (AT, 8, AT), ('pending', 'sending')),
                (LIVE_LEASE_SQL, (AT,), ('sending',)),
                (NEXT_PENDING_SQL, (AT,), ('pending',)),
            ):
                details = [r[3] for r in c.execute('EXPLAIN QUERY PLAN '+sql, params)]
                for index in indexes:
                    self.assertTrue(any('idx_rc6_notification_'+index in d for d in details), details)
                self.assertFalse(any(d == 'SCAN paper_notification_outbox' or 'TEMP B-TREE' in d for d in details), details)
        self.assertEqual(self.worker.claim()['event_key'], 'due_urgent')
        self.assertEqual(self.row('future')['attempts'], 0)
        self.assertEqual(self.row('invalid')['attempts'], 0)


if __name__ == '__main__':
    unittest.main()
