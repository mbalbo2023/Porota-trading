"""Current ROOTLESS BYMA authority pins survive loss of comparison state.

Only local fixture files and the existing compare/persist consumer are used;
no network, host reads, admission publication, rearm, or market mutation.
"""
from datetime import datetime, timedelta
from contextlib import ExitStack
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rc6_preopen as preopen
from scripts import rc6_byma_morning_watch as watch


NOW = datetime.fromisoformat('2026-12-30T10:20:30-03:00')
REVIEWED = json.loads((Path(preopen.__file__).resolve().parent /
    'ops/policy/rc6-byma-reviewed-authority-v1.json').read_text())
ERROR = 'BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED'


class CurrentAuthorityBaseline(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.policy = root/'ops/policy/rc6-byma-reviewed-authority-v1.json'
        self.policy.parent.mkdir(parents=True)
        self.policy.write_text(json.dumps(REVIEWED))
        stack.enter_context(patch.dict(os.environ, {'POROTA_RUNTIME_BACKEND':'ROOTLESS'}))
        stack.enter_context(patch.object(preopen, '__file__', str(root/'rc6_preopen.py')))
        stack.enter_context(patch.object(preopen, '_rootless_identity', return_value=object()))
        self.latest = root/'byma_morning_watch_latest.json'
        stack.enter_context(patch.object(preopen, 'BYMA_MORNING_WATCH', self.latest))
        self.receipt = self.fresh_receipt()

    def fresh_receipt(self):
        pages = {component: {
            'status': 'OK', 'scope': watch.SIGNATURE_SCOPE,
            'url': REVIEWED['pages'][component]['url'],
            'sha256': REVIEWED['pages'][component]['sha256'],
        } for component in ('HOURS', 'CALENDAR')}
        return {'schema': watch.SCHEMA, 'observed_at': NOW.isoformat(), 'pages': pages,
                'state': 'NO_CHANGE', 'changed_components': [], 'pending_review': {},
                'structured_byma': {}, 'errors': [], 'signature': 'synthetic-fixture-only',
                'decision_effect': 'OBSERVE_ONLY',
                'real_money_authorized': False}

    def observe(self, at=NOW, *, allow_latest_safe=False, persist=True):
        if persist:
            self.latest.write_text(json.dumps(self.receipt))
        return preopen.byma_morning_watch(at.date(), now=at,
            allow_latest_safe=allow_latest_safe)

    def test_lost_comparator_history_cannot_approve_first_observation(self):
        for prior in ('absent','corrupt'):
            for component in ('HOURS','CALENDAR'):
                with self.subTest(prior=prior, component=component):
                    self.latest.unlink(missing_ok=True)
                    history = self.latest.parent/'byma_morning_watch_history.jsonl'
                    history.unlink(missing_ok=True)
                    if prior == 'corrupt':
                        self.latest.write_text('{not-json')
                    self.receipt = self.fresh_receipt()
                    self.receipt['pages'][component]['sha256'] = 'f'*64
                    first = watch.persist(self.latest.parent, self.receipt)
                    self.assertEqual(first['state'], 'BASELINE_CREATED')
                    self.assertEqual(first['pending_review'], {})
                    self.assertEqual(self.observe(persist=False)['reason'], ERROR)
                    later = watch.persist(self.latest.parent, dict(self.receipt))
                    self.assertEqual(later['state'], 'NO_CHANGE')
                    self.assertFalse(later['pending_review'])
                    self.assertEqual(self.observe(persist=False)['reason'], ERROR)
                    self.assertEqual(len(history.read_text().splitlines()), 2)

    def test_known_exact_2026_pins_do_not_create_a_false_red(self):
        for state in ('BASELINE_CREATED','NO_CHANGE','CHANGED_REVIEW_REQUIRED'):
            with self.subTest(state=state):
                self.receipt = self.fresh_receipt()
                self.receipt['state'] = state
                if state == 'CHANGED_REVIEW_REQUIRED':
                    self.receipt['changed_components'] = ['OPTIONS']
                got = self.observe()
                expected = 'AMBER' if state == 'CHANGED_REVIEW_REQUIRED' else 'GREEN'
                self.assertEqual(got['state'], expected)
                self.receipt['pages']['CALENDAR']['sha256'] = REVIEWED['pages']['CALENDAR']['previous_reviewed_sha256']
                self.assertEqual(self.observe()['state'], expected)

    def test_both_critical_pages_are_required_regardless_of_watch_diff(self):
        for state in ('BASELINE_CREATED','NO_CHANGE','CHANGED_REVIEW_REQUIRED'):
            for defect in ('missing','digest','scope','status','url','pending'):
                with self.subTest(state=state, defect=defect):
                    self.receipt = self.fresh_receipt()
                    self.receipt['state'] = state
                    if state == 'CHANGED_REVIEW_REQUIRED':
                        self.receipt['changed_components'] = ['OPTIONS']
                    page = self.receipt['pages']['HOURS']
                    if defect == 'missing':
                        del self.receipt['pages']['HOURS']
                    elif defect == 'digest':
                        page['sha256'] = '0'*64
                    elif defect == 'scope':
                        page['scope'] = 'legacy'
                    elif defect == 'status':
                        page['status'] = 'ERROR'
                    elif defect == 'url':
                        page['url'] = 'https://example.invalid/horarios'
                    elif defect == 'pending':
                        self.receipt['pending_review']['HOURS'] = {'sha256': '1'*64}
                    result = self.observe()
                    self.assertEqual(result['state'], 'RED')
                    self.assertEqual(result['reason'], ERROR)
                    if 'required_review_components' in result:
                        self.assertEqual(result['required_review_components'], ['CALENDAR','HOURS'])

    def test_no_change_cannot_approve_absent_or_invalid_exact_policy(self):
        for defect in ('missing','expired','schema','effect','real-money','approved-url'):
            with self.subTest(defect=defect):
                self.receipt = self.fresh_receipt()
                self.policy.write_text(json.dumps(REVIEWED))
                doc = copy.deepcopy(REVIEWED)
                if defect == 'missing':
                    self.policy.unlink()
                else:
                    if defect == 'expired':
                        doc['valid_through_ar'] = '2026-12-29'
                    elif defect == 'schema':
                        doc['schema'] = 'wrong'
                    elif defect == 'effect':
                        doc['decision_effect'] = 'ALLOW_ENTRY'
                    elif defect == 'real-money':
                        doc['real_money_authorized'] = True
                    elif defect == 'approved-url':
                        del doc['pages']['HOURS']['url']
                        del self.receipt['pages']['HOURS']['url']
                    self.policy.write_text(json.dumps(doc))
                self.assertEqual(self.observe()['reason'], ERROR)

    def test_unknown_next_year_still_denied_at_empty_pending(self):
        at = datetime.fromisoformat('2027-01-04T10:20:30-03:00')
        self.receipt['observed_at'] = at.isoformat()
        self.assertEqual(self.observe(at)['reason'], ERROR)

    def test_degraded_unknown_and_stale_are_not_reclassified_green(self):
        self.receipt['state'] = 'DEGRADED'
        self.assertEqual(self.observe()['reason'], 'BYMA_WATCH_DEGRADED')
        self.receipt['state'] = 'UNKNOWN'
        self.assertEqual(self.observe()['reason'], 'BYMA_WATCH_STATE_UNKNOWN')
        self.receipt['state'] = 'NO_CHANGE'
        self.receipt['observed_at'] = (NOW-timedelta(days=1)).isoformat()
        self.assertEqual(self.observe()['reason'], 'BYMA_WATCH_NOT_TODAY')
        self.assertEqual(self.observe(allow_latest_safe=True)['reason'], 'DRY_VALIDATION_LATEST_SAFE')
        self.receipt['pages']['HOURS']['sha256'] = 'e'*64
        self.assertEqual(self.observe(allow_latest_safe=True)['reason'], ERROR)

    def test_legacy_historical_changed_component_contract_not_rewritten(self):
        with patch.dict(os.environ, {'POROTA_RUNTIME_BACKEND':''}), patch.object(
                preopen, '_rootless_identity', side_effect=AssertionError('legacy identity read')):
            self.receipt.pop('pages')
            self.receipt.pop('pending_review')
            self.assertEqual(self.observe()['reason'], 'NO_CHANGE')

    def test_current_identity_required_but_degraded_watch_does_not_probe_it(self):
        for mocked_call in ({'return_value':None},
                            {'side_effect':FileNotFoundError('identity not present')}):
            with self.subTest(mocked_call=mocked_call), patch.object(
                    preopen, '_rootless_identity', **mocked_call):
                result = self.observe()
                self.assertEqual(result['reason'], ERROR)
                self.assertEqual(result['detail'], 'BYMA_ROOTLESS_IDENTITY_UNVERIFIED')
                self.assertEqual(preopen.deploy_optional_source_availability(
                    'byma_morning_watch', result), result)
        with patch.object(preopen, '_rootless_identity',
                          side_effect=AssertionError('degraded identity read')):
            self.receipt['state'] = 'DEGRADED'
            self.assertEqual(self.observe()['reason'], 'BYMA_WATCH_DEGRADED')


if __name__ == '__main__':
    unittest.main()
