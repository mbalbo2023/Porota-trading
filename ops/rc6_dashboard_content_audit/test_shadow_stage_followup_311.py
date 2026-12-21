import copy, json, tempfile, unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
import shadow_stage_followup_311 as module

# Execute exact body in isolated namespace, no host/network invocation.
ns={}
exec(module.PROBE.split('\nif not __debug__:',1)[0],ns)
EvidenceFiles=ns['EvidenceFiles']
SHA='a'*40; TREE='b'*40

def make_cut(files,now,phase='CLOSED'):
    clock=(now-timedelta(seconds=50)).isoformat()
    published=(now-timedelta(seconds=20)).isoformat()
    worker={'pid':47162,'pid_alive':True,'started_at':(now-timedelta(minutes=20)).isoformat()}
    pointer={'generation_id':'e'*64,'manifest_sha256':'f'*64,'sequence':999}
    timing={'tick_measurement_boundary':'BEFORE_STATUS_AND_CURRENT','poll_seconds':30,'tick_seconds':30,'tick_cpu_seconds':25,
       'stages_seconds':{'family_routing':12,'entry_signal_lab':10,'do_not_export_me':50},
       'stages_cpu_seconds':{'family_routing':11,'entry_signal_lab':9,'do_not_export_me':50},
       'stages_process_peak_rss_kib':{'family_routing':1234,'entry_signal_lab':2345,'do_not_export_me':999},
       'process_peak_rss_kib':2345,
       'storage_profile':{'latest':{'wall_seconds':.5,'cpu_seconds':.3,'sensitive':47162},'unknown':{'cpu_seconds':99}}}
    status={'phase':phase,'as_of':clock,'status':'SHADOW_OBSERVING','real_orders_sent':0,
            'real_routes':'NOT_CALLED','generation_timing':timing,'configuration_fingerprint':'c'*64}
    pub={**pointer,'schema':'rc6.publication-cost.v1','source_as_of':clock,'publish_completed_at':published,
         'total_seconds':30.1,'total_cpu_seconds':25.1,'publish_seconds':.1}
    latest={**{k:pub[k] for k in (*ns['PUBLICATION_COORDINATES'],'source_as_of','publish_completed_at','total_seconds','total_cpu_seconds')},
             'phase':phase,'tick_seconds':timing['tick_seconds'],'cold_snapshot_id':'d'*32}
    hist={'schema':ns['PUBLICATION_HISTORY_SCHEMA'],'worker_pid':worker['pid'],'source_sha':SHA,'source_tree':TREE,'observations':[latest]}
    idle={'schema':'rc6.shadow-closed-idle.v1','state':'SHADOW_IDLE_MARKET_CLOSED','heartbeat_at':(now-timedelta(seconds=3)).isoformat(),
           'last_generation_id':pointer['generation_id'],'last_source_as_of':clock,'source_freshness_renewed':False,'real_orders_sent':0,'real_routes':'NOT_CALLED'}
    with files:
        for name,item in [('CURRENT.json',pointer),('status.json',status),('publication.json',pub),('publication-history.json',hist),('idle.json',idle)]:
            files.write(name,item)
    return worker,pointer,status,pub,hist,idle

class StageFixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.files=EvidenceFiles(Path(self.temp.name)/'shadow',payload_limit=131072)
        self.now=datetime.now(timezone.utc)
        self.worker,self.pointer,self.status,self.pub,self.hist,self.idle=make_cut(self.files,self.now)

    def see(self,worker=None):
        with patch.dict(ns,{'byma_paper_spot_phase':lambda dt:'CLOSED'}):
            return ns['observe'](self.files,worker or self.worker,SHA,TREE,self.now)

    def write(self,name,value):
        with self.files:self.files.write(name,value)

    def test_good_exact_metadata_current_worker_and_idle(self):
        data=self.see()
        self.assertEqual(data['state'],'OBSERVED')
        self.assertTrue(data['current_worker_bound'])
        self.assertTrue(data['historical_source_only'])
        self.assertEqual(data['idle']['state'],'SHADOW_IDLE_MARKET_CLOSED')
        self.assertIs(data['idle']['source_freshness_renewed'],False)
        self.assertEqual(data['stage_profile']['stages_cpu_seconds'],{'entry_signal_lab':9,'family_routing':11})
        exported=json.dumps(data)
        for item in ('47162','do_not_export_me','sensitive','worker_pid','d'*32,'e'*64):
            self.assertNotIn(item,exported)

    def test_worker_or_release_mismatch_fails_closed(self):
        for worker in ({**self.worker,'pid':12},{**self.worker,'started_at':(self.now-timedelta(seconds=1)).isoformat()}):
            self.assertEqual(self.see(worker)['state'],'NO_VERIFICADO')
        self.hist['source_sha']='0'*40
        self.write('publication-history.json',self.hist)
        self.assertEqual(self.see()['state'],'NO_VERIFICADO')

    def test_publication_pointer_and_clock_mismatch(self):
        self.pub['generation_id']='1'*64
        self.write('publication.json',self.pub)
        self.assertEqual(self.see()['reason'],'SHADOW_PUBLICATION_BINDING_UNVERIFIED')

    def test_bad_idle_not_claimed_live(self):
        self.idle['source_freshness_renewed']=True
        self.write('idle.json',self.idle)
        self.assertEqual(self.see()['idle']['state'],'NO_VERIFICADO')

    def test_invalid_numeric_stage_values_rejected(self):
        self.status['generation_timing']['stages_cpu_seconds']['family_routing']=True
        self.write('status.json',self.status)
        self.assertEqual(self.see()['state'],'NO_VERIFICADO')

    def test_queue_pending_no_pack_read(self):
        with self.files:
            with ns['Directory'](self.files,create=True) as directory:
                directory.write('queue.json',{'state':'PENDING','snapshot_id':'d'*32})
        result=self.see()['cold_queue']
        self.assertEqual(result,{'state':'OBSERVED','queue_state':'PENDING','matches_current_generation':True})

    def test_complete_metadata_identity_and_timing_verified(self):
        from rc6_shadow_runtime import cold_audit
        from rc6_dynamic_universe.common import digest
        sha='b'*64
        ident='d'*32
        name='computed-'+sha+'.json.gz'
        path=self.files.path(name)
        # Deliberately not gzip: exact source resolve uses immutable identity
        # only, so a successful diagnostic proves no report decompression.
        path.write_bytes(b'fixture private bytes')
        desc={'offset':0,'length':1,'sha256':'a'*64}
        sealed=(self.now-timedelta(seconds=35)).timestamp()
        manifest={'snapshot_id':ident,'epoch':cold_audit.EPOCH,'pack':ident+'.pack',
            'pack_bytes':1,'segments':[desc],'root':desc,'sealed_at':sealed,
            'deadline_at':sealed+cold_audit.DEADLINE,'source_as_of':self.status['as_of'],
            'configuration_fingerprint':self.status['configuration_fingerprint']}
        h=digest(manifest)
        receipt={'state':'COMPLETE','epoch':cold_audit.EPOCH,'snapshot_id':ident,'manifest_sha256':h,
            'source_as_of':manifest['source_as_of'],'configuration_fingerprint':manifest['configuration_fingerprint'],
            'completed_at':sealed+1,'computed_report':{'file':name,'sha256':sha},
            'computed_identity':cold_audit._identity(path.stat()),'wall_seconds':1,'cpu_seconds':.7}
        with self.files:
            with ns['Directory'](self.files,create=True) as directory:
                directory.write('manifest-'+ident+'.json',manifest)
                directory.write('receipt-'+ident+'.json',receipt)
                directory.write('queue.json',{'state':'COMPLETE','snapshot_id':ident,'manifest_sha256':h})
        result=self.see()['cold_queue']
        self.assertEqual(result,{'state':'OBSERVED','queue_state':'COMPLETE','matches_current_generation':True,
                                'receipt_verified':True,'wall_seconds':1,'cpu_seconds':.7})
        path.write_bytes(b'changed')
        self.assertEqual(self.see()['cold_queue']['state'],'NO_VERIFICADO')

    def test_digest_failure_not_accepted(self):
        path=self.files.path('status.json')
        envelope=json.loads(path.read_bytes())
        envelope['payload']['phase']='OPEN'
        path.write_text(json.dumps(envelope))
        with self.assertRaises(ValueError):
            self.see()

    def test_wrapper_split_preserves_actual_probe(self):
        prefix=Path(module.__file__).read_text().rsplit('\ndef main():',1)[0]
        local={};exec(prefix,local)
        self.assertEqual(local['PROBE'],module.PROBE)

if __name__=='__main__':unittest.main()
