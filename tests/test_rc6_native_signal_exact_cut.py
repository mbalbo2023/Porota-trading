import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rc6_paper_selection_native_evidence import enrich_pipeline


class NativeSignalExactCutTest(unittest.TestCase):
    cutoff = datetime(2026, 12, 30, 15, 0, 0, 100, tzinfo=timezone.utc)
    identity = ('TEST', 'ACCIONES', 'BYMA', 'ARS', 'CI')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.database = Path(tmp.name) / 'native.sqlite'
        with closing(sqlite3.connect(self.database)) as c,c:
            c.execute('''CREATE TABLE scalping_candidates(
                id INTEGER PRIMARY KEY AUTOINCREMENT, evaluated_at TEXT NOT NULL,
                symbol TEXT NOT NULL, asset_class TEXT NOT NULL, market TEXT NOT NULL,
                currency TEXT NOT NULL, settlement TEXT NOT NULL, action TEXT NOT NULL,
                score TEXT NOT NULL, price TEXT, volume TEXT, points INTEGER NOT NULL,
                reason TEXT NOT NULL, economics_json TEXT NOT NULL,
                UNIQUE(symbol,asset_class,market,currency,settlement,evaluated_at))''')

    def add(self, clock, reason, identity=None):
        with closing(sqlite3.connect(self.database)) as c,c:
            c.execute('''INSERT INTO scalping_candidates(symbol,asset_class,market,currency,
                settlement,evaluated_at,action,score,reason,points,economics_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (*(identity or self.identity), clock, 'HOLD', '1', reason, 10, '{}'))

    def evidence(self, *, compact_missing=False):
        row = {'identity': self.identity, 'pipeline': {'SIGNAL_READY': True},
               'entry_authority': False}
        report = {'engines': {'SCALPING': {'telemetry': [row]}}}
        enrich_pipeline(self.database, report, as_of=self.cutoff, compact_missing=compact_missing)
        self.assertFalse(row['entry_authority'])
        self.assertEqual(row['factual_execution'], 'NOT_CALLED')
        return row['native_signal']

    def test_future_submillisecond_signal_is_not_observed(self):
        self.add((self.cutoff+timedelta(microseconds=50)).isoformat(),'future')
        self.assertEqual(self.evidence()['status'], 'NO_VERIFICADO')

    def test_future_signal_does_not_mask_prior_valid_signal(self):
        self.add((self.cutoff-timedelta(microseconds=1)).isoformat(),'prior')
        self.add((self.cutoff+timedelta(microseconds=50)).isoformat(),'future')
        self.assertEqual(self.evidence(compact_missing=True)['reason'], 'prior')

    def test_stale_submillisecond_signal_is_not_observed(self):
        self.add((self.cutoff-timedelta(seconds=120,microseconds=50)).isoformat(),'stale')
        self.assertEqual(self.evidence()['status'], 'NO_VERIFICADO')

    def test_missing_timezone_is_not_native_clock(self):
        self.add(self.cutoff.replace(tzinfo=None).isoformat(),'naive')
        self.assertEqual(self.evidence()['status'], 'NO_VERIFICADO')

    def test_inclusive_cutoff_is_observed(self):
        self.add(self.cutoff.isoformat(),'at')
        self.assertEqual(self.evidence()['reason'], 'at')

    def test_inclusive_lower_bound_with_offset_is_observed(self):
        clock = (self.cutoff-timedelta(seconds=120)).astimezone(timezone(timedelta(hours=-3)))
        self.add(clock.isoformat(),'at lower bound')
        self.assertEqual(self.evidence()['reason'], 'at lower bound')

    def test_other_identity_cannot_supply_signal(self):
        self.add(self.cutoff.isoformat(),'other',('TEST','ACCIONES','BYMA','USD','CI'))
        self.assertEqual(self.evidence()['status'], 'NO_VERIFICADO')
