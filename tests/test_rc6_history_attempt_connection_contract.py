"""HF6 ledger must honor raw, borrowed, managed, and self-closing stores."""
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from cq_history_attempt_ledger_hf6 import HistoryAttempt, append_attempt, init_schema, migrate_legacy_latest

AT = '2026-12-31T13:00:00Z'
ATTEMPT = HistoryAttempt('TEST', 'ACCIONES', 'A-24HS', 'PPI_HISTORY', AT, 'VALID_PAYLOAD', provider_rows=1, valid_rows=1)
LEGACY = '''CREATE TABLE production_history_attempts(
 symbol TEXT, instrument_type TEXT, settlement TEXT, attempted_at TEXT,
 state TEXT, valid_rows INTEGER, detail TEXT)'''


def seed(connection, *, bad=False):
    with connection:
        connection.execute(LEGACY)
        connection.executemany('INSERT INTO production_history_attempts VALUES (?,?,?,?,?,?,?)', [
            ('A','ACCIONES','A-24HS',AT,'VALID_PAYLOAD',1,'legacy'),
            ('B','ACCIONES','A-24HS',AT,'VALID_PAYLOAD','invalid' if bad else 2,'legacy')])


class BorrowedContext:
    def __init__(self, connection):
        self.connection = connection
    def __enter__(self):
        return self.connection.__enter__()
    def __exit__(self, *error):
        return self.connection.__exit__(*error)


class BorrowedStore:
    def __init__(self):
        self.connection = sqlite3.connect(':memory:')
    def connect(self):
        return BorrowedContext(self.connection)


class ManagedStore:
    def __init__(self, path):
        self.path = path
        self.handles = []
        self.events = []
    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path)
        self.handles.append(connection)
        self.events.append('enter')
        try:
            yield connection
            connection.commit()
            self.events.append('commit')
        except BaseException:
            connection.rollback()
            self.events.append('rollback')
            raise
        finally:
            connection.close()
            self.events.append('close')


class SelfClosingStore:
    def __init__(self, path):
        self.path = path
        self.handles = []
        self.closes = []
    def connect(self):
        store = self
        class Owned(sqlite3.Connection):
            def __exit__(self, *error):
                try:
                    return super().__exit__(*error)
                finally:
                    self.close()
            def close(self):
                store.closes.append(self)
                return super().close()
        connection = sqlite3.connect(self.path, factory=Owned)
        self.handles.append(connection)
        return connection


class HistoryConnectionContract(unittest.TestCase):
    def assert_closed(self, handles):
        for connection in handles:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute('SELECT 1')

    def assert_ledger_count(self, connection, expected):
        self.assertEqual(connection.execute('SELECT COUNT(*) FROM history_attempt_ledger_v2').fetchone()[0], expected)

    def test_borrowed_context_preserves_shared_connection_and_commits(self):
        store = BorrowedStore()
        self.addCleanup(store.connection.close)
        seed(store.connection)
        init_schema(store)
        append_attempt(store, ATTEMPT)
        self.assertEqual(migrate_legacy_latest(store, migrated_at=AT), 2)
        self.assertEqual(migrate_legacy_latest(store, migrated_at=AT), 0)
        self.assert_ledger_count(store.connection, 3)
        self.assertFalse(store.connection.in_transaction)

    def test_managed_context_enters_and_closes_all_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ManagedStore(Path(directory)/'db.sqlite')
            with store.connect() as connection:
                seed(connection)
            init_schema(store)
            append_attempt(store, ATTEMPT)
            self.assertEqual(migrate_legacy_latest(store,migrated_at=AT), 2)
            with store.connect() as connection:
                self.assert_ledger_count(connection, 3)
            self.assertEqual(store.events, ['enter','commit','close'] * len(store.handles))
            self.assert_closed(store.handles)

    def test_managed_context_rolls_back_failed_migration_and_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ManagedStore(Path(directory)/'db.sqlite')
            with store.connect() as connection:
                seed(connection,bad=True)
            with self.assertRaises(ValueError):
                migrate_legacy_latest(store,migrated_at=AT)
            self.assertEqual(store.events[-3:], ['enter','rollback','close'])
            with store.connect() as connection:
                self.assert_ledger_count(connection, 0)
            self.assert_closed(store.handles)

    def test_self_closing_sqlite_subclass_is_not_closed_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SelfClosingStore(Path(directory)/'db.sqlite')
            with store.connect() as connection:
                connection.execute(LEGACY)
                connection.execute('INSERT INTO production_history_attempts VALUES (?,?,?,?,?,?,?)',
                                   ('A','ACCIONES','A-24HS',AT,'VALID_PAYLOAD',1,'legacy'))
            init_schema(store)
            append_attempt(store, ATTEMPT)
            self.assertEqual(migrate_legacy_latest(store,migrated_at=AT), 1)
            with store.connect() as connection:
                self.assert_ledger_count(connection, 2)
            self.assertEqual(store.closes, store.handles)
            self.assert_closed(store.handles)
