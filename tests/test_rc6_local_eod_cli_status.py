"""A local archive success must not mask an independent native EOD error."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import sqlite3
import unittest
from unittest.mock import patch

import rc6_local_eod_history as local


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026,12,30,22,0,tzinfo=timezone.utc).astimezone(tz)


class LocalEodCliStatusTests(unittest.TestCase):
    def run_case(self, local_state='LOCAL_EOD_READY', native=None, error=None,
                 provider='IOL_REST', business=True, budget=0):
        stream=io.StringIO()
        native = native if native is not None else {'state':'NATIVE_BARS_OBSERVED'}
        with patch.dict(local.os.environ, {'POROTA_RC6_MARKET_PROVIDER':provider}), \
             patch('cg_paper_workspace.database_path', return_value='/isolated/paper.db'), \
             patch.object(local,'consolidate',return_value={'state':local_state}) as copy, \
             patch.object(local,'datetime',FixedClock), \
             patch.object(local.calendar,'es_dia_habil_operativo',return_value=business), \
             patch.object(local,'byma_eod_publication_floor',return_value=datetime(2026,12,30,21,0,tzinfo=timezone.utc)), \
             patch.object(local.time,'monotonic',side_effect=[0,budget]), \
             patch('rc6_iol_daily_eod.collect',return_value=native,side_effect=error) as collect, \
             redirect_stdout(stream):
            code=local.main()
        self.assertEqual(copy.call_count,1)
        return code,json.loads(stream.getvalue()),collect.call_count

    def test_local_success_does_not_mask_native_error(self):
        for state in ('NOT_DUE','LOCAL_EOD_READY','BACKLOG'):
            for error in (OSError('private'),sqlite3.OperationalError('private'),ValueError('private')):
                with self.subTest(state=state,error=type(error).__name__):
                    code,receipt,n=self.run_case(state,error=error)
                    self.assertEqual((code,n),(2,1))
                    self.assertEqual(receipt['state'],state)
                    self.assertEqual(receipt['iol_native_eod'], {'state':'NO_VERIFICADO',
                        'reason':'IOL_EOD_COLLECTION_FAILED','exception_class':type(error).__name__})

    def test_normal_or_no_operated_series_remains_nonfatal(self):
        for local_state in ('NOT_DUE','LOCAL_EOD_READY','BACKLOG'):
            for native in ({'state':'NATIVE_BARS_OBSERVED'}, {'state':'NO_VERIFICADO','required_cohort_state':'NO_OPERATED_SERIES'},
                           {'state':'DEFERRED','reason':'IOL_EOD_PRODUCER_BUSY'}, {'state':'NOT_DUE','reason':'SHARED_COOLDOWN'}):
                with self.subTest(local=local_state,native=native):
                    code,receipt,n=self.run_case(local_state,native=native)
                    self.assertEqual((code,n),(0,1)); self.assertEqual(receipt['iol_native_eod'],native)

    def test_schedule_budget_and_provider_gates_unchanged(self):
        code,receipt,n=self.run_case(business=False)
        self.assertEqual((code,n),(0,0));self.assertEqual(receipt['iol_native_eod']['reason'],'POSTCLOSE_NATIVE_WINDOW_REQUIRED')
        code,receipt,n=self.run_case(budget=33)
        self.assertEqual((code,n),(0,0));self.assertEqual(receipt['iol_native_eod']['reason'],'LOCAL_ARCHIVE_PROCESS_BUDGET')
        code,receipt,n=self.run_case(provider='PPI')
        self.assertEqual((code,n),(0,0));self.assertNotIn('iol_native_eod',receipt)
        code,receipt,n=self.run_case(local_state='BLOCKED')
        self.assertEqual((code,n),(2,1))

if __name__=='__main__':unittest.main()
