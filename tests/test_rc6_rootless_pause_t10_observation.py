"""New narrow regression: rootless V2 PAUSE observability vs legacy timer hold.

All systemd, role/database/provider operations are synthetic or mocked. No
runtime admission, source refresh, rearm, or service changes are performed.
"""
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import rc6_preopen as preopen
import rc6_paper_admission_gate as gate
from scripts import rc6_deploy_scheduler_suspend as legacy

NOW = datetime(2026,12,30,11,1,24,tzinfo=preopen.TZ)
NO_GO = 'OPERATOR_NO_GO_PENDING_EXPLICIT_REARM'
TIMER = 'porota-preopen-rc6.timer'
SERVICE = 'porota-preopen-rc6.service'
PAUSE = {'status':'PAPER_PAUSED_BY_OPERATOR','receipt_sha256':'a'*64,'operator_comment_id':1,
         'rearm_run_id':2,'issued_at_ar':'2026-12-28T17:00:00-03:00',
         'candidate_sha':'b'*40,'candidate_tree_sha':'c'*40}


class RootlessPauseTimer(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(preopen.os.environ,{'POROTA_RUNTIME_BACKEND':'ROOTLESS'}))
        self.stack.enter_context(patch.object(preopen,'datetime',SimpleNamespace(now=lambda _:NOW)))
        self.stack.enter_context(patch.object(preopen,'evaluate_rearm',return_value=(False,NO_GO,None)))
        self.stack.enter_context(patch.object(preopen,'trusted_operator_pause',return_value=PAUSE))
        self.stack.enter_context(patch.object(preopen,'_rootless_identity',return_value=SimpleNamespace(uid=1000)))
        self.stack.enter_context(patch.object(legacy,'exact_a176_operator_no_go_continuation',side_effect=AssertionError('legacy replay forbidden')))
        self.timer_enabled='enabled';self.timer_active='active';self.service_state='inactive';self.unit_target=SERVICE;self.load='loaded';self.other_red=None
        self.calls=[]
        self.stack.enter_context(patch.object(preopen,'cmd',side_effect=self.systemctl))

    def systemctl(self,args):
        self.calls.append(tuple(args))
        self.assertEqual(args[0],'systemctl')
        op,unit=args[1:3]
        # Strictly only read-only systemd operations.
        self.assertIn(op,('is-active','is-enabled','show'))
        if op=='is-enabled':
            state=self.timer_enabled if unit==TIMER else 'enabled'
            return (0 if state=='enabled' else 1,state,'')
        if op=='is-active':
            if unit==TIMER:state=self.timer_active
            elif unit==SERVICE:state=self.service_state
            else:state='inactive' if unit==self.other_red else 'active'
            return (0 if state=='active' else 3,state,'')
        if args[3:]==['-p','Unit','--value']:
            return 0,self.unit_target,''
        if args[3:]==['-p','LoadState','--value']:
            return 0,self.load,''
        raise AssertionError('unreviewed systemd query')

    def test_exact_enabled_active_rootless_pause_is_observation_topology_not_T10_or_GO(self):
        # Historical behavior still expects disabled timer; exactly reproduces
        # the mismatch in authenticated #5 without weakening legacy authority.
        old=preopen.required_timers();self.assertEqual(old['state'],'RED')
        self.assertEqual(preopen._intraday_timer_check(old)['reason'],'T10_TIMER_NOT_READY')
        new=preopen.required_timers(rootless_observation=True)
        self.assertEqual(new['state'],'GREEN');self.assertTrue(new['operator_paper_paused'])
        self.assertEqual(new['operator_pause_v2'],PAUSE)
        self.assertEqual(new['operator_pause_timer_policy'],preopen.ROOTLESS_PAUSE_TIMER_POLICY)
        self.assertEqual(new['units'][TIMER]['reason'],'ROOTLESS_PAUSE_OBSERVATION_TOPOLOGY_ONLY')
        self.assertEqual(new['units'][TIMER]['scheduled_t10_state'],'NO_VERIFICADO')

    def test_previous_failed_service_amber_preserves_transport_signal(self):
        self.service_state='failed'  # exact #5 historical service state
        result=preopen.required_timers(rootless_observation=True)
        self.assertEqual(result['state'],'AMBER');self.assertEqual(result['reason'],'T10_TIMER_NOT_READY')
        self.assertTrue(result['operator_paper_paused'])
        self.assertEqual(result['units'][TIMER]['reason'],'ROOTLESS_PAUSE_T10_PREVIOUS_SERVICE_FAILED')
        self.assertEqual(result['units'][TIMER]['service_state'],'failed')
        self.assertEqual(result['units'][TIMER]['scheduled_t10_state'],'NO_VERIFICADO')
        self.assertEqual(preopen._intraday_timer_check(result),result)

    def test_wrong_topology_fails_closed_not_iol_intraday_exception(self):
        for attr,bad in (('timer_enabled','disabled'),('timer_active','inactive'),('unit_target','wrong.service'),
                         ('load','not-found'),('service_state','unknown')):
            with self.subTest(attr=attr),patch.object(self,attr,bad):
                result=preopen.required_timers(rootless_observation=True)
                self.assertEqual(result['state'],'RED')
                self.assertEqual(preopen._intraday_timer_check(result)['state'],'RED')
                self.assertEqual(result['units'][TIMER]['reason'],'ROOTLESS_PAUSE_OBSERVATION_TOPOLOGY_UNVERIFIED')
        self.other_red=preopen.REQUIRED_TIMERS[0]
        result=preopen.required_timers(rootless_observation=True)
        self.assertEqual(result['state'],'RED');self.assertEqual(preopen._intraday_timer_check(result)['state'],'RED')

    def test_legacy_disabled_contract_unchanged_and_unverified_identity_cannot_select_rootless(self):
        self.timer_enabled='disabled'; self.timer_active='inactive'; self.service_state='inactive'
        result=preopen.required_timers()
        self.assertEqual(result['state'],'GREEN'); self.assertNotIn('operator_pause_timer_policy',result)
        self.assertEqual(result['units'][TIMER],{'state':'GREEN','enabled':'disabled','active':'inactive'})
        self.timer_enabled='enabled'; self.timer_active='active'
        with patch.object(preopen,'_rootless_identity',return_value=None):
            self.assertEqual(preopen.required_timers(rootless_observation=True)['state'],'RED')
        with patch.dict(preopen.os.environ,{'POROTA_RUNTIME_BACKEND':'LEGACY'}):
            self.assertEqual(preopen.required_timers(rootless_observation=True)['state'],'RED')

    def test_real_main_retains_byma_red_and_no_go_or_pause_without_publishing(self):
        with ExitStack() as st:
            for name in ('release_identity','container','iol_reference_state','blocked_history_timers','foreign_market_policy','focus_contracts'):
                st.enter_context(patch.object(preopen,name,return_value={'state':'GREEN'}))
            st.enter_context(patch.object(preopen,'observer_db',return_value={'state':'GREEN','market_provider':'IOL_REST'}))
            st.enter_context(patch.object(preopen.shutil,'disk_usage',return_value=SimpleNamespace(free=10*1024**3)))
            st.enter_context(patch.object(preopen,'operator_pause_reason',return_value=NO_GO))
            st.enter_context(patch.object(gate,'rootless_host_operator_directory',return_value=Path('/not-actually-accessed-fixture')))
            st.enter_context(patch.object(gate,'evaluate_rearm',return_value=(False,NO_GO,None)))
            writer=st.enter_context(patch.object(gate,'_write_gate',side_effect=AssertionError('PAUSE must not mint a gate')))
            daily=st.enter_context(patch.object(preopen,'publish_preopen',side_effect=AssertionError('PAUSE must not mint a daily gate')))
            # Test the exact existing BYMA consumer with synthetic unreviewed current hash.
            tmp=st.enter_context(tempfile.TemporaryDirectory()); watcher=Path(tmp)/'test_watch.json'
            reviewed=json.loads((Path(preopen.__file__).parent/'ops/policy/rc6-byma-reviewed-authority-v1.json').read_text())
            payload={'observed_at':'2026-12-30T11:30:30+00:00','state':'NO_CHANGE','changed_components':[],
                     'pending_review':{'CALENDAR':{'sha256':'9'*64}},'pages':{'CALENDAR':{'status':'OK',
                       'scope':'h1-to-footer-v2','url':reviewed['pages']['CALENDAR']['url'],'sha256':'9'*64},
                       'HOURS':{'status':'OK','scope':'h1-to-footer-v2','url':reviewed['pages']['HOURS']['url'],
                                'sha256':reviewed['pages']['HOURS']['sha256']}}}
            watcher.write_text(json.dumps(payload));st.enter_context(patch.object(preopen,'BYMA_MORNING_WATCH',watcher))
            # Patch datetime class with actual fromisoformat for watcher parser.
            with patch.object(preopen,'datetime',SimpleNamespace(now=lambda _:NOW,fromisoformat=datetime.fromisoformat)):
                buf=io.StringIO()
                with redirect_stdout(buf): ret=preopen.main(revalidate_release='b'*40)
                doc=json.loads(buf.getvalue());self.assertEqual(ret,2);self.assertEqual(doc['status'],'RED')
                self.assertEqual(doc['red_checks'],['byma_morning_watch'])
                self.assertEqual(doc['checks']['byma_morning_watch']['reason'],'BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED')
                self.assertEqual(doc['paper_admission_receipt'],{'status':'NO_GO_PAPER_SCALPING','reason':NO_GO})
                self.assertTrue(doc['operator_paper_paused'])
                # Synthetic reviewed hash, not a real source approval. Same
                # PAUSE decision, no new receipt/writer call.
                h=reviewed['pages']['CALENDAR']['sha256'];payload['pages']['CALENDAR']['sha256']=h
                payload['pending_review']['CALENDAR']['sha256']=h;watcher.write_text(json.dumps(payload))
                buf=io.StringIO()
                with redirect_stdout(buf): ret=preopen.main(publish_paper_gate=True)
                doc=json.loads(buf.getvalue());self.assertEqual(ret,0);self.assertEqual(doc['status'],'PAUSED_NO_GO')
                self.assertEqual(doc['paper_admission_receipt']['status'],'NO_GO_PAPER_SCALPING')
                self.assertIs(doc['paper_admission_receipt']['new_receipt_written'],False)
                self.assertTrue(doc['operator_paper_paused'])
                writer.assert_not_called();daily.assert_not_called()

if __name__=='__main__': unittest.main()
