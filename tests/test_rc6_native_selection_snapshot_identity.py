"""Native selection evidence must preserve its source/safety/read snapshot."""
import ast
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cg_paper_workspace import mark_new_database
from rc6_paper_selection_contract import ledger_source_identity
import rc6_paper_selection_native_evidence as native

AT=datetime(2026,12,30,15,0,10,tzinfo=timezone.utc)
IDENT=('TEST','ACCIONES','BYMA','ARS','CI')

# Exact native source schemas (cf_intraday_scalping and bw_daily_risk).
CANDIDATES='''CREATE TABLE scalping_candidates(
 id INTEGER PRIMARY KEY AUTOINCREMENT,evaluated_at TEXT NOT NULL,
 symbol TEXT NOT NULL,asset_class TEXT NOT NULL,market TEXT NOT NULL,currency TEXT NOT NULL,
 settlement TEXT NOT NULL,action TEXT NOT NULL,score TEXT NOT NULL,price TEXT,volume TEXT,
 points INTEGER NOT NULL,reason TEXT NOT NULL,economics_json TEXT NOT NULL,
 UNIQUE(symbol,asset_class,market,currency,settlement,evaluated_at))'''
RISK='''CREATE TABLE paper_daily_risk(
 day TEXT NOT NULL,currency TEXT NOT NULL,baseline_equity TEXT,limit_pct TEXT NOT NULL,
 loss_budget TEXT,last_equity TEXT,daily_pnl TEXT,state TEXT NOT NULL,latched_at TEXT,
 evaluated_at TEXT NOT NULL,detail TEXT NOT NULL,PRIMARY KEY(day,currency))'''


def add_candidate(c, reason, at):
    c.execute('''INSERT INTO scalping_candidates(symbol,asset_class,market,currency,settlement,
      evaluated_at,action,score,points,reason,economics_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
      (*IDENT,at.isoformat(),'HOLD','0',10,reason,'{}'))


def seed(path, *, journal='DELETE', reason='ORIGINAL_SIGNAL'):
    with closing(sqlite3.connect(path)) as db,db:
        db.execute('PRAGMA journal_mode='+journal)
        mark_new_database(db)
        db.execute('CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INTEGER)')
        db.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0)")
        db.execute(CANDIDATES);db.execute(RISK)
        add_candidate(db,reason,AT-timedelta(seconds=2))
        db.execute('''INSERT INTO paper_daily_risk(day,currency,limit_pct,state,evaluated_at,detail)
                      VALUES(?,?,?,?,?,?)''',(AT.date().isoformat(),'ARS','0.02','ORIGINAL_RISK',AT.isoformat(),'{}'))


def report():
    row={'identity':IDENT,'pipeline':{'SIGNAL_READY':True},'entry_authority':False}
    return {'engines':{'SCALPING':{'telemetry':[row]}}},row


class NativeSelectionSnapshotTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'source.sqlite';seed(self.path)
        self.expected=ledger_source_identity(self.path)

    def enrich(self,data):
        return native.enrich_pipeline(self.path,data,as_of=AT,compact_missing=True,
                                      expected_source_identity=self.expected)

    def test_verified_source_preserves_native_observation_only(self):
        data,row=report();self.enrich(data)
        self.assertEqual(row['native_signal']['reason'],'ORIGINAL_SIGNAL')
        self.assertEqual(row['native_risk']['native_state'],'ORIGINAL_RISK')
        self.assertEqual(row['native_risk']['reason'],'FRESH_NATIVE_RISK_OBSERVED')
        self.assertFalse(row['entry_authority']);self.assertFalse(row['native_signal']['entry_authority'])
        self.assertFalse(row['native_risk']['entry_authority']);self.assertEqual(row['factual_execution'],'NOT_CALLED')

    def test_stale_native_risk_keeps_unavailable_reason(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE paper_daily_risk SET evaluated_at=?",((AT-timedelta(seconds=121)).isoformat(),))
        data,row=report();self.enrich(data)
        self.assertEqual(row['native_risk']['status'],'NO_VERIFICADO')
        self.assertEqual(row['native_risk']['reason'],'FRESH_NATIVE_RISK_UNAVAILABLE')

    def test_replaced_dataset_cannot_supply_native_evidence_to_prior_source(self):
        alternate=self.path.with_name('alternate.sqlite');seed(alternate,reason='REPLACEMENT_SIGNAL')
        os.replace(alternate,self.path)
        self.assertNotEqual(ledger_source_identity(self.path),self.expected)
        data,row=report()
        with self.assertRaisesRegex(ValueError,'^PAPER_SELECTION_NATIVE_DATASET_MISMATCH$'):self.enrich(data)
        self.assertNotIn('native_signal',row)

    def test_changed_paper_safety_cannot_supply_native_evidence(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('UPDATE observer_state SET real_orders_sent=1 WHERE id=1')
        data,row=report()
        with self.assertRaisesRegex(ValueError,'^PAPER_SELECTION_NATIVE_LEDGER_SAFETY_INVALID$'):self.enrich(data)
        self.assertNotIn('native_signal',row)

    def test_symlink_replacement_is_not_a_readable_native_source(self):
        self.path.rename(self.path.with_name('original.sqlite'))
        self.path.symlink_to(self.path.with_name('original.sqlite'))
        data,row=report()
        with self.assertRaisesRegex(ValueError,'ALIAS_FORBIDDEN'):self.enrich(data)
        self.assertNotIn('native_signal',row)

    def test_risk_and_signal_share_read_snapshot_during_real_wal_commit(self):
        original=sqlite3.connect
        with closing(original(self.path)) as c, c:c.execute('PRAGMA journal_mode=WAL')
        writes=[];observed_queries=[]
        def connecting(*args,**kwargs):
            c=original(*args,**kwargs)
            def trace(sql):
                observed_queries.append(sql)
                if 'FROM scalping_candidates' in sql and not writes:
                    with closing(original(self.path)) as writer,writer:
                        writer.execute("UPDATE paper_daily_risk SET state='LATER_RISK'")
                        add_candidate(writer,'LATER_SIGNAL',AT-timedelta(seconds=1))
                    writes.append(True)
            c.set_trace_callback(trace);return c
        data,row=report()
        with patch.object(native.sqlite3,'connect',side_effect=connecting):self.enrich(data)
        self.assertEqual(writes,[True])
        self.assertEqual(row['native_risk']['native_state'],'ORIGINAL_RISK')
        self.assertEqual(row['native_signal']['reason'],'ORIGINAL_SIGNAL')
        self.assertIn('BEGIN',observed_queries)
        with closing(original(self.path)) as after:
            self.assertEqual(after.execute('SELECT state FROM paper_daily_risk').fetchone()[0],'LATER_RISK')
            self.assertEqual(after.execute('SELECT COUNT(*) FROM scalping_candidates').fetchone()[0],2)

    def test_read_connection_closed_before_in_memory_telemetry_projection(self):
        original=sqlite3.connect;handles=[]
        def connecting(*args,**kwargs):
            connection=original(*args,**kwargs);handles.append(connection);return connection
        test_case=self
        class ObserveClose(list):
            def __iter__(inner):
                test_case.assertEqual(len(handles),1)
                with test_case.assertRaises(sqlite3.ProgrammingError):
                    handles[0].execute('SELECT 1')
                return super().__iter__()
        data,row=report();data['engines']['SCALPING']['telemetry']=ObserveClose([row])
        with patch.object(native.sqlite3,'connect',side_effect=connecting):self.enrich(data)
        self.assertEqual(row['native_signal']['reason'],'ORIGINAL_SIGNAL')

    def test_path_replaced_during_read_disallows_publication(self):
        alternate=self.path.with_name('alternate.sqlite');seed(alternate,reason='REPLACEMENT_SIGNAL')
        original=sqlite3.connect;swapped=[]
        def connecting(*args,**kwargs):
            c=original(*args,**kwargs)
            def trace(sql):
                if 'FROM sqlite_master' in sql and not swapped:
                    os.replace(alternate,self.path);swapped.append(True)
            c.set_trace_callback(trace);return c
        data,row=report()
        with patch.object(native.sqlite3,'connect',side_effect=connecting):
            with self.assertRaisesRegex(ValueError,'^PAPER_SELECTION_NATIVE_DATABASE_REPLACED$'):self.enrich(data)
        self.assertEqual(swapped,[True]);self.assertNotIn('native_signal',row)

    def test_entry_authority_rejected_explicitly_not_assert(self):
        for value in (True,0,None):
            data,row=report();row['entry_authority']=value
            with self.subTest(value=value),self.assertRaisesRegex(ValueError,'^PAPER_SELECTION_TELEMETRY_AUTHORITY_INVALID$'):
                self.enrich(data)
            self.assertNotIn('native_signal',row)

    def test_operational_core_passes_exact_selected_source_identity(self):
        # This guard complements real SQLite checks and prevents the sole
        # production writer from accidentally using the standalone probe API.
        import importlib.util
        src=importlib.util.find_spec('rc6_paper_selector_core').origin
        tree=ast.parse(Path(src).read_text())
        calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='enrich_pipeline']
        self.assertEqual(len(calls),1)
        binding=[k.value for k in calls[0].keywords if k.arg=='expected_source_identity']
        self.assertEqual(len(binding),1);self.assertIsInstance(binding[0],ast.Name)
        self.assertEqual(binding[0].id,'source_id')

if __name__=='__main__':unittest.main()
