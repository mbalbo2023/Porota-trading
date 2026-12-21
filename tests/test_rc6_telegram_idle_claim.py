"""No idle optional notification claim may monopolize the WAL writer."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from bn_telegram_bus import OutboxWorker, enqueue, init_schema


NOW = datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc)
AT = NOW.isoformat()


class Store:
    def __init__(self, path, before_begin=None):
        self.path = str(path)
        self.before_begin = before_begin

    def connect(self):
        hook = self.before_begin

        class HookedConnection(sqlite3.Connection):
            def execute(self, statement, parameters=()):
                if statement == "BEGIN IMMEDIATE" and hook is not None:
                    hook()
                return super().execute(statement, parameters)

        c = sqlite3.connect(self.path, timeout=.05, factory=HookedConnection)
        c.row_factory = sqlite3.Row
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


if __name__ == '__main__':
    unittest.main()
