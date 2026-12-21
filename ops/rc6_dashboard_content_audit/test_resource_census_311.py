"""Deterministic resource deltas and optional visibility; no provider/host writes."""
import copy,json,sys,tempfile,time
from pathlib import Path
import unittest
from unittest.mock import patch
from lock_causal_followup_311 import (parse_disk,parse_psi,parse_flat,parse_cgroup,parse_cpu,
    parse_cgroup_io,resource_snapshot,resource_delta)


def snapshot():
    return {'db_device':(8,1),'db_inode':17,'monotonic_ns':20_000_000_000,
            'psi':{'cpu':{'some':1_000_000,'full':0},'memory':{'some':0,'full':0},'io':{'some':2_000_000,'full':500_000}},
            'cpu':dict.fromkeys(('user','nice','system','idle','iowait','irq','softirq','steal'),100),
            'memory_kib':{'MemTotal':8000,'MemAvailable':4500,'SwapTotal':0,'SwapFree':0},'vmstat':{'pswpin':0,'pswpout':0},
            'disk_device':{'reads':21,'read_bytes':4000,'writes':71,'write_bytes':7000,'read_ms':20,'write_ms':80,'in_flight':2,'io_ms':101,'weighted_io_ms':200},
            'wal_bytes':4096,'database_bytes':16384,'roles':{'observer':{'_cgroup':'/private/cgroup','_inode':2,'cpu':{'usage_usec':1_000_000,'nr_throttled':1,'throttled_usec':0},'memory_events':{'oom':0,'oom_kill':0},'memory_current':4096,'io':{'rbytes':100,'wbytes':200}}}}


class ResourceCensus(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(parse_psi('some avg10=1.20 avg60=0.15 avg300=0.05 total=1234\nfull avg10=0.02 avg60=0.00 avg300=0.00 total=43\n'),{'some':1234,'full':43})
        self.assertEqual(parse_cpu('cpu 1 2 3 4 5 6 7 8 9 10\ncpu0 1 2 3 4 5 6 7 8 9 10\n'),dict(zip(('user','nice','system','idle','iowait','irq','softirq','steal'),range(1,9))))
        self.assertEqual(parse_flat('usage_usec 123\nsystem_usec 35\nthrottled_usec 7\n',('usage_usec','throttled_usec')),{'usage_usec':123,'throttled_usec':7})
        self.assertEqual(parse_cgroup('0::/user.slice/role.scope\n'),Path('/sys/fs/cgroup/user.slice/role.scope'))
        with self.assertRaises(ValueError):parse_cgroup('0::/../role\n')
        self.assertEqual(parse_disk('8 1 sda1 1 2 3 4 5 6 7 8 9 10 11\n8 2 sda2 10 20 30 40 50 60 70 80 90 100 110\n',(8,2)),{'reads':10,'read_bytes':15360,'read_ms':40,'writes':50,'write_bytes':35840,'write_ms':80,'in_flight':90,'io_ms':100,'weighted_io_ms':110})
        self.assertIsNone(parse_disk('8 1 sda1 1 2 3 4 5 6 7 8 9 10 11\n',(8,2)))
        self.assertEqual(parse_cgroup_io('8:1 rbytes=10 wbytes=20 rios=1 wios=2 dbytes=0 dios=0\n8:2 rbytes=30 wbytes=0 rios=3 wios=0\n'),{'rbytes':40,'wbytes':20,'rios':4,'wios':2})

    def test_deltas_and_no_identity_export(self):
        a=snapshot(); b=copy.deepcopy(a); b['monotonic_ns']+=5_000_000_000
        b['cpu']['user']+=300;b['cpu']['idle']+=500;b['cpu']['iowait']+=150;b['cpu']['steal']+=50
        b['psi']['io']['some']+=1_000_000; b['psi']['io']['full']+=250_000
        b['disk_device']['io_ms']+=1000; b['disk_device']['in_flight']=0
        b['roles']['observer']['cpu']['usage_usec']+=7_500_000
        b['roles']['observer']['memory_events']['oom_kill']+=1
        p=resource_delta(a,b)
        self.assertEqual(p['status'],'OBSERVED')
        self.assertEqual(p['host_cpu'],{'busy_excluding_wait_steal_percent':30.0,'idle_percent':50.0,'iowait_percent':15.0,'steal_percent':5.0})
        self.assertEqual(p['host_psi_percent']['io'],{'some':20.0,'full':5.0})
        self.assertEqual(p['exact_db_device_delta']['mean_activity_percent'],20.0)
        self.assertEqual(p['roles']['observer']['effective_cpu_cores_mean'],1.5)
        self.assertEqual(p['roles']['observer']['memory_events_delta']['oom_kill'],1)
        self.assertNotIn('/private/cgroup',json.dumps(p))
        self.assertNotIn('db_inode',json.dumps(p))

    def test_changed_role_missing_device_reset_counter_are_partial_not_zero(self):
        a=snapshot(); b=copy.deepcopy(a); b['monotonic_ns']+=5_000_000_000
        b['disk_device']=None;b['roles']['observer']['_inode']=99;b['psi']['cpu']['some']=0
        p=resource_delta(a,b)
        self.assertEqual(p['status'],'OBSERVED_PARTIAL')
        self.assertIsNone(p['exact_db_device_delta']);self.assertIsNone(p['roles']['observer']);self.assertIsNone(p['host_psi_percent']['cpu'])

    def test_changed_db_and_invalid_interval_no_evidence(self):
        a=snapshot(); b=copy.deepcopy(a); b['db_inode']=18
        self.assertEqual(resource_delta(a,b)['reason'],'DB_IDENTITY_CHANGED')
        b['db_inode']=17
        self.assertEqual(resource_delta(a,b)['reason'],'INTERVAL_UNVERIFIED')

    def test_local_bounded_read_observation(self):
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/'sample.db';db.write_bytes(b'db')
            before=resource_snapshot(db,{'observer':None})
            time.sleep(.01)
            after=resource_snapshot(db,{'observer':None})
            r=resource_delta(before,after)
            self.assertEqual(r['status'],'OBSERVED_PARTIAL')
            self.assertEqual(r['database_bytes_start'],2)
            self.assertEqual(r['wal_bytes_start'],0)
            self.assertIsNone(r['roles']['observer'])
            self.assertNotIn(str(db),json.dumps(r))


if __name__=='__main__':
    unittest.main()
