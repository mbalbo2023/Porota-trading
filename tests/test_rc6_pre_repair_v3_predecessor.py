"""Explicit synthetic REST shape + exact sanitized ZIP. No actual full listing claim."""
from copy import deepcopy
import unittest
from scripts import rc6_pre_repair_v3_predecessor as p
from scripts import rc6_ancestor_boundary_admission_v3 as bridge
from test_rc6_ancestor_boundary_admission_v3 import records, RAW


def fixture():
    out = records()
    result = {key:deepcopy(out[bridge.PREFIX+path]) for key,path in bridge.ROUTES.items()}
    result['raw'] = RAW
    return result

class TestExactPredecessor(unittest.TestCase):
    def test_available_not_listing_or_authority(self):
        r=fixture(); listing=r.pop('workflow_listing'); x=p.available(**r)
        self.assertFalse(x['full_listing_verified']); self.assertIsNone(x['real_orders_sent']); self.assertFalse(x['automatic_go']);self.assertEqual(x['actual_rest_origin'],'NO_VERIFICADO')
        with self.assertRaises(p.Hold): p.verify(workflow_listing=None,**r)
        x=p.verify(workflow_listing=listing,**r)
        self.assertEqual(x['state'],'OFFLINE_EXACT_V2_HOLD_MATCH_NOT_AUTHORITY'); self.assertFalse(x['observation_authority'])

    def test_complete_no_rerun(self):
        r=fixture(); original=r.pop('workflow_listing'); row=original['workflow_runs'][0]
        for bad in ({'total_count':2,'workflow_runs':[row]}, {'total_count':True,'workflow_runs':[row]},
                    {'total_count':1,'workflow_runs':[{**row,'run_attempt':2}]},{'total_count':1,'workflow_runs':[row,row]}):
            with self.subTest(bad=bad),self.assertRaises(p.Hold):p.verify(workflow_listing=bad,**r)

    def test_exact_metadata_fail_closed(self):
        changes=(('run_record',lambda r:r.update(run_attempt=2)),('attempt',lambda r:r.update(run_number=True)),
          ('run_record',lambda r:r['actor'].update(id=999)),('workflow_record',lambda r:r.update(id=999)),
          ('commit',lambda r:r['commit']['tree'].update(sha='0'*40)),
          ('jobs_record',lambda r:r['jobs'][1]['steps'][4].update(conclusion='failure')),
          ('jobs_record',lambda r:r['jobs'][1]['steps'][5].update(conclusion='success')),
          ('jobs_record',lambda r:r['jobs'][1]['steps'].pop()),
          ('jobs_record',lambda r:r['jobs'][1].update(id=r['jobs'][0]['id'])),
          ('artifacts',lambda r:r['artifacts'][0].update(expired=True)),
          ('artifacts',lambda r:r['artifacts'][0]['workflow_run'].update(head_sha='0'*40)))
        for part,alter in changes:
            r=fixture(); r.pop('workflow_listing'); alter(r[part])
            with self.subTest(part=part),self.assertRaises(p.Hold):p.available(**r)

    def test_archive_corruption_or_truncation(self):
        for raw in (RAW[:-1],bytes([RAW[0]^1])+RAW[1:]):
            with self.assertRaises(p.Hold):p.archive(raw)
