"""History migration preserves evidence and never duplicates a concurrent seed."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from cq_history_attempt_ledger_hf6 import HistoryAttempt, append_attempt, init_schema, migrate_legacy_latest


class Store:
    def __init__(self,path, *, before_seed_insert=None):
        self.path=path
        self.handles=[]
        self.materialized=[]
        self.before_seed_insert=before_seed_insert

    def connect(self):
        owner=self
        class LegacyCursor:
            def __init__(self, cursor): self.cursor=cursor
            def __iter__(self): return iter(self.cursor)
            def fetchall(self):
                owner.materialized.append(True)
                return self.cursor.fetchall()
        class DuplicateCursor:
            def __init__(self,cursor): self.cursor=cursor
            def fetchone(self):
                row=self.cursor.fetchone()
                if row is None and owner.before_seed_insert is not None:
                    callback,owner.before_seed_insert=owner.before_seed_insert,None
                    callback()
                return row
        class Connection(sqlite3.Connection):
            def execute(self, sql, *args,**kwargs):
                cursor=super().execute(sql,*args,**kwargs)
                if 'SELECT symbol,instrument_type,settlement,attempted_at' in sql:
                    return LegacyCursor(cursor)
                if 'SELECT 1 FROM history_attempt_ledger_v2' in sql:
                    return DuplicateCursor(cursor)
                return cursor
        conn=sqlite3.connect(self.path,timeout=.03,factory=Connection)
        self.handles.append(conn)
        return conn

    def close(self):
        for conn in self.handles: conn.close()


class HistoryAttemptOwnedStreamTest(unittest.TestCase):
    at='2026-12-30T15:00:00+00:00'
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'history.sqlite'
        self.store=Store(self.path)
        self.addCleanup(self.store.close)
        with closing(sqlite3.connect(self.path)) as c,c:
            self.assertEqual(c.execute('PRAGMA journal_mode=WAL').fetchone()[0],'wal')
            c.execute('''CREATE TABLE production_history_attempts(
                symbol TEXT NOT NULL,instrument_type TEXT NOT NULL,settlement TEXT NOT NULL,
                attempted_at TEXT NOT NULL,state TEXT NOT NULL,valid_rows INTEGER,detail TEXT,
                PRIMARY KEY(symbol,instrument_type,settlement))''')

    def seed_legacy(self, count):
        with closing(sqlite3.connect(self.path)) as c,c:
            c.executemany('INSERT INTO production_history_attempts VALUES(?,?,?,?,?,?,?)',
                          [(f'TEST{i}','ACCIONES','A-24HS',self.at,'VALID_PAYLOAD',1,'legacy evidence') for i in range(count)])

    def count(self):
        with closing(sqlite3.connect(self.path)) as c:
            return c.execute('SELECT COUNT(*) FROM history_attempt_ledger_v2').fetchone()[0]

    def test_concurrent_migration_cannot_seed_duplicate(self):
        self.seed_legacy(1)
        init_schema(self.store)
        rival=Store(self.path)
        self.addCleanup(rival.close)
        outcomes=[]
        def rival_between_probe_and_insert():
            try:
                outcomes.append(migrate_legacy_latest(rival,migrated_at=self.at))
            except sqlite3.OperationalError as error:
                if 'locked' not in str(error).lower(): raise
                outcomes.append('WRITE_LOCK_HELD')
        self.store.before_seed_insert=rival_between_probe_and_insert
        self.assertEqual(migrate_legacy_latest(self.store,migrated_at=self.at),1)
        self.assertEqual(migrate_legacy_latest(rival,migrated_at=self.at),0)
        self.assertEqual(self.count(),1)
        self.assertEqual(outcomes,['WRITE_LOCK_HELD'])

    def test_migration_streams_complete_legacy_cohort(self):
        self.seed_legacy(1025)
        self.assertEqual(migrate_legacy_latest(self.store,migrated_at=self.at),1025)
        self.assertEqual(self.count(),1025)
        self.assertEqual(self.store.materialized,[])

    def test_owned_schema_and_append_connections_released(self):
        init_schema(self.store)
        attempt=HistoryAttempt('TEST','ACCIONES','A-24HS','PPI_HISTORY',self.at,'VALID_PAYLOAD',
                               provider_rows=1,valid_rows=1)
        append_attempt(self.store,attempt)
        self.assertEqual(self.count(),1)
        for connection in self.store.handles:
            with self.assertRaises(sqlite3.ProgrammingError):connection.execute('SELECT 1')

    def test_owned_migration_connections_released(self):
        self.seed_legacy(1)
        migrate_legacy_latest(self.store,migrated_at=self.at)
        self.assertEqual(self.count(),1)
        for connection in self.store.handles:
            with self.assertRaises(sqlite3.ProgrammingError):connection.execute('SELECT 1')

    def test_migration_sequential_replay_preserves_single_evidence_row(self):
        self.seed_legacy(2)
        self.assertEqual(migrate_legacy_latest(self.store,migrated_at=self.at),2)
        self.assertEqual(migrate_legacy_latest(self.store,migrated_at=self.at),0)
        self.assertEqual(self.count(),2)

    def test_append_retains_every_actual_attempt_even_if_clock_identical(self):
        init_schema(self.store)
        attempt=HistoryAttempt('TEST','ACCIONES','A-24HS','PPI_HISTORY',self.at,'VALID_PAYLOAD',
                               provider_rows=1,valid_rows=1)
        first=append_attempt(self.store,attempt)
        second=append_attempt(self.store,attempt)
        self.assertNotEqual(first,second)
        self.assertEqual(self.count(),2)

    def test_malformed_legacy_counter_rolls_back_migration(self):
        self.seed_legacy(2)
        with closing(sqlite3.connect(self.path)) as c,c:
            c.execute("UPDATE production_history_attempts SET valid_rows='invalid' WHERE symbol='TEST1'")
        with self.assertRaises(ValueError):
            migrate_legacy_latest(self.store,migrated_at=self.at)
        self.assertEqual(self.count(),0)
