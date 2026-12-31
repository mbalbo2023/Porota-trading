import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bm_exit_supervisor import admission_error, exit_scope_digest, init_schema, utc_microseconds


class Store:
    def __init__(self, path):
        self.path = path

    def connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection


class ExitAdmissionScopeTest(unittest.TestCase):
    now = datetime(2026, 12, 31, 15, tzinfo=timezone.utc)
    blocked = 'OPEN_POSITION_NEEDS_SUPERVISION_OR_EXIT'

    def setUp(self):
        self.env = patch.dict(os.environ, {'POROTA_RC6_MARKET_PROVIDER': 'PAPER_TEST'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'paper.sqlite')
        with closing(self.store.connect()) as c, c:
            # The production spot schema declares status TEXT NOT NULL without a CHECK.
            c.executescript('''CREATE TABLE paper_positions(
                paper_id TEXT PRIMARY KEY, status TEXT NOT NULL, opened_at TEXT NOT NULL,
                symbol TEXT NOT NULL,asset_class TEXT NOT NULL,market TEXT NOT NULL,
                currency TEXT NOT NULL,settlement TEXT NOT NULL);
                CREATE TABLE paper_future_positions(lifecycle_id TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK(status IN ('ACTIVE','CLOSED')));''')
        init_schema(self.store)
        with closing(self.store.connect()) as c,c:
            for table,state in [('paper_supervisor_state','RUNNING'), ('paper_exit_reader_state','READY')]:
                c.execute(f'INSERT INTO {table} VALUES(1,?,?,?)', (self.now.isoformat(),state,''))

    def spot(self,status,intent=None):
        with closing(self.store.connect()) as c,c:
            c.execute('INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?)',
                      ('p',status,self.now.isoformat(),'TEST','ACCIONES','BYMA','ARS','CI'))
            if intent is not None:
                c.execute('INSERT INTO paper_exit_intents(paper_id,state,blocked_reason,supervised_at) VALUES(?,?,?,?)', ('p',intent,'',self.now.isoformat()))

    def test_unknown_status_without_intent_blocks_admission(self):
        self.spot('UNKNOWN_INVALID')
        self.assertEqual(admission_error(self.store, self.now), self.blocked)

    def test_unknown_status_even_with_previous_open_intent_blocks(self):
        self.spot('UNKNOWN_INVALID', 'OPEN')
        self.assertEqual(admission_error(self.store, self.now), self.blocked)

    def test_open_with_open_intent_is_permitted(self):
        self.spot('OPEN', 'OPEN')
        self.assertEqual(admission_error(self.store, self.now), '')

    def test_open_without_intent_still_blocks(self):
        self.spot('OPEN')
        self.assertEqual(admission_error(self.store, self.now), self.blocked)

    def test_closed_is_not_a_supervision_candidate(self):
        self.spot('CLOSED')
        self.assertEqual(admission_error(self.store, self.now), '')

    def test_admin_cancel_is_not_a_supervision_candidate(self):
        self.spot('CANCELLED_ADMIN')
        self.assertEqual(admission_error(self.store, self.now), '')

    def test_active_future_without_intent_still_blocks(self):
        with closing(self.store.connect()) as c,c:
            c.execute('INSERT INTO paper_future_positions VALUES(?,?)', ('f','ACTIVE'))
        self.assertEqual(admission_error(self.store,self.now), 'OPEN_FUTURE_NEEDS_SUPERVISION_OR_EXIT')

    def test_locked_caller_sees_unknown_status_while_disconnected_reader_would_not(self):
        self.spot('OPEN', 'OPEN')
        with closing(self.store.connect()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            c.execute("UPDATE paper_positions SET status='UNKNOWN_INVALID' WHERE paper_id='p'")
            self.assertEqual(admission_error(self.store,self.now,connection=c), self.blocked)
            self.assertTrue(c.in_transaction)

    def test_matching_iol_reader_proof_alone_cannot_authorize_unknown_status(self):
        self.spot('OPEN', 'OPEN')
        socket_digest = 'a' * 64
        with closing(self.store.connect()) as c,c:
            rows = c.execute('SELECT paper_id,symbol,asset_class,market,currency,settlement FROM paper_positions').fetchall()
            portfolio_digest = exit_scope_digest(rows)
            proof = f'iol_exit_proof={portfolio_digest}:{socket_digest}:{utc_microseconds(self.now)+5_000_000};'
            c.execute('UPDATE paper_exit_reader_state SET detail=?', (proof,))
            c.execute("UPDATE paper_positions SET status='UNKNOWN_INVALID' WHERE paper_id='p'")
        with patch.dict(os.environ, {'POROTA_RC6_MARKET_PROVIDER':'IOL_REST', 'POROTA_RUNTIME_SCHEMA_READY':'1'}), \
             patch('bm_exit_supervisor.iol_exit_socket_digest', return_value=socket_digest):
            self.assertEqual(admission_error(self.store,self.now), self.blocked)
