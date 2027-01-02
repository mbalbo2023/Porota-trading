from __future__ import annotations
import os, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
from scripts import rc6_disk_housekeeping as h

class LegacyHousekeepingNoDeleteTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'porota-old'; self.path.write_bytes(b'fixture')
        t=time.time()-9*86400; os.utime(self.path,(t,t))
        safety={'required_runtime_mode':'PRODUCTION_PAPER','required_real_orders_sent':0,'ppi_watch_must_remain_untouched':True}
        back={'root':self.tmp.name,'glob':'*.never','keep_newest':0}
        self.policy={'disk':{'green_free_bytes':700,'auto_cleanup_below_bytes':700,'post_cleanup_min_free_bytes':200,'critical_free_bytes':100},'tmp':{'root':self.tmp.name,'prefixes':['porota'],'min_age_days':7},'backups':{'general':back,'paper':back,'history':back,'suspended':True,'protected_paths':[]},'apt':{'clean_cache':False,'clean_lists':False},'journal':{'max_bytes':1},'safety':safety}
        self.runtime={'observer':{'mode':'PRODUCTION_PAPER','real_orders_sent':0},'containers':{},'ppi_watch':{'state':'NO_VERIFICADO','reason':'RETIRED_NOT_QUERIED_BY_POLICY','queried':False}}
    def run_mode(self,mode,free):
        # Patch all real runtime and external commands. Legacy baseline still
        # attempts deletion of the disposable fixture only; no host resources.
        with patch.object(h,'disk_free_bytes',return_value=free), patch.object(h,'inode_free_percent',return_value=99), patch.object(h,'runtime_snapshot',return_value=self.runtime), patch.object(h,'_docker_observation',return_value='fixture'), patch.object(h.shutil,'which',return_value='/fixture/lsof'), patch.object(h,'_run') as cmd:
            cmd.return_value.stdout=''; cmd.return_value.returncode=0
            result,code=h.execute(mode,self.policy)
            return result,code,cmd.call_count
    def test_explicit_cleanup_never_deletes_or_calls_commands(self):
        result,code,calls=self.run_mode('cleanup',800)
        self.assertTrue(self.path.exists()); self.assertEqual(calls,0); self.assertEqual(code,50); self.assertEqual(result['status'],'RED'); self.assertEqual(result['deleted'],[])
    def test_low_space_auto_never_deletes_or_calls_commands(self):
        result,code,calls=self.run_mode('auto',400)
        self.assertTrue(self.path.exists()); self.assertEqual(calls,0); self.assertEqual(code,50); self.assertEqual(result['reason'],'LEGACY_CLEANUP_REQUIRES_AUTHORIZED_EXACT_DISPOSITION')
    def test_high_space_auto_still_audits(self):
        result,code,calls=self.run_mode('auto',800)
        self.assertTrue(self.path.exists()); self.assertEqual(code,0); self.assertEqual(calls,0); self.assertEqual(result['effective_mode'],'audit'); self.assertEqual(len(result['candidates']['tmp']),1)
    def test_critical_read_only_audit_still_red(self):
        result,code,calls=self.run_mode('audit',99)
        self.assertTrue(self.path.exists()); self.assertEqual(code,44); self.assertEqual(calls,0); self.assertEqual(result['reason'],'CRITICAL_FREE_SPACE_AUDIT_ONLY')

if __name__=='__main__': unittest.main()
