"""No external commands, real local temporary files only. C source guard."""
import os, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
from scripts import rc6_disk_housekeeping as h
RETIRED={'state':'NO_VERIFICADO','reason':'RETIRED_NOT_QUERIED_BY_POLICY','queried':False}
class LegacyAuditNoPPI(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'porota-test-old'
        self.path.write_bytes(b'test-fixture')
        t=time.time()-9*86400; os.utime(self.path,(t,t))
        b={'root':self.tmp.name,'glob':'*.never','keep_newest':0}
        self.policy={'disk':{'green_free_bytes':700,'auto_cleanup_below_bytes':700,'post_cleanup_min_free_bytes':200,'critical_free_bytes':100},'tmp':{'root':self.tmp.name,'prefixes':['porota'],'min_age_days':7},'backups':{'general':b,'paper':b,'history':b,'suspended':True,'protected_paths':[]},'apt':{'clean_cache':False,'clean_lists':False},'journal':{'max_bytes':1},'safety':{'required_runtime_mode':'PRODUCTION_PAPER','required_real_orders_sent':0,'ppi_watch_must_remain_untouched':True}}
        self.runtime={'mode':'PRODUCTION_PAPER','real_orders_sent':0}
    def run_mode(self,mode,free):
        # Any attempt to execute an external command fails before invocation,
        # including legacy PPI probe. Runtime and Docker inputs are mocked.
        with patch.object(h,'disk_free_bytes',return_value=free), patch.object(h,'inode_free_percent',return_value=99), patch.object(h,'_runtime_db_state',return_value=self.runtime),patch.object(h,'_container_state',return_value={}),patch.object(h,'_docker_observation',return_value='fixture'),patch.object(h.shutil,'which',return_value=None),patch.object(h,'_run',side_effect=AssertionError('EXTERNAL_CALL_FORBIDDEN')) as commands:
            data,code=h.execute(mode,self.policy)
            commands.assert_not_called()
        self.assertEqual(self.path.read_bytes(),b'test-fixture')
        self.assertEqual(data['deleted'],[]); self.assertEqual(data['actions'],[])
        return data,code
    def assert_no_observed_ppi(self,data):
        self.assertEqual(data['runtime_before']['ppi_watch'],RETIRED)
        self.assertEqual(data['runtime_after']['ppi_watch'],RETIRED)
    def test_direct_receipt_never_probes(self):
        with patch.object(h,'_run',side_effect=AssertionError('EXTERNAL_CALL_FORBIDDEN')) as commands:
            self.assertEqual(h._ppi_watch_state(),RETIRED); commands.assert_not_called()
    def test_explicit_audit_never_probes(self):
        d,code=self.run_mode('audit',800)
        self.assertEqual(code,0); self.assert_no_observed_ppi(d)
    def test_high_space_auto_never_probes(self):
        d,code=self.run_mode('auto',800)
        self.assertEqual(code,0); self.assertEqual(d['effective_mode'],'audit'); self.assert_no_observed_ppi(d)
    def test_critical_audit_never_probes_and_holds(self):
        d,code=self.run_mode('audit',99)
        self.assertEqual(code,44); self.assert_no_observed_ppi(d)
    def test_cleanup_still_hold(self):
        d,code=self.run_mode('cleanup',800)
        self.assertEqual(code,50); self.assertFalse(d['cleanup_executed']); self.assertEqual(d['candidate_disposition'],'COUNTERFACTUAL_ONLY')
    def test_low_auto_still_hold(self):
        d,code=self.run_mode('auto',400)
        self.assertEqual(code,50); self.assertFalse(d['cleanup_executed'])
    def test_critical_cleanup_still_hold(self):
        d,code=self.run_mode('cleanup',99)
        self.assertEqual(code,43); self.assertFalse(d['cleanup_executed'])
    def test_equal_fabricated_absence_is_not_receipt(self):
        s={'observer':self.runtime,'containers':{},'ppi_watch':[]}
        with self.assertRaisesRegex(RuntimeError,'PPI_WATCH_RETIREMENT_RECEIPT_UNVERIFIED'):
            h.compare_runtime(s,s,self.policy)
    def test_fabricated_observation_is_not_receipt(self):
        before={'observer':self.runtime,'containers':{},'ppi_watch':RETIRED}
        after={**before,'ppi_watch':{'state':'OBSERVED','reason':'ABSENT','queried':True}}
        with self.assertRaisesRegex(RuntimeError,'PPI_WATCH_RETIREMENT_RECEIPT_UNVERIFIED'):
            h.compare_runtime(before,after,self.policy)
    def test_numeric_zero_is_not_literal_false(self):
        before={'observer':self.runtime,'containers':{},'ppi_watch':RETIRED}
        after={**before,'ppi_watch':{**RETIRED,'queried':0}}
        with self.assertRaisesRegex(RuntimeError,'PPI_WATCH_RETIREMENT_RECEIPT_UNVERIFIED'):
            h.compare_runtime(before,after,self.policy)
    def test_observer_state_change_still_denied(self):
        before={'observer':self.runtime,'containers':{},'ppi_watch':RETIRED}
        after={**before,'observer':{'mode':'PRODUCTION_PAPER','real_orders_sent':1}}
        with self.assertRaisesRegex(RuntimeError,'real_orders_sent invariant failed'):
            h.compare_runtime(before,after,self.policy)
if __name__=='__main__':unittest.main(verbosity=2)
