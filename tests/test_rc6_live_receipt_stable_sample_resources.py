"""Local-only receipt resource regression, no real DB/host/archive lifecycle."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tracemalloc
import unittest
from unittest.mock import patch

import rc6_paper_evidence_files as evidence
import rc6_paper_selection_measurements as subject
from rc6_dynamic_universe.common import digest

AT='2026-12-30T13:01:00+00:00'
SOURCE='a'*40
TREE='b'*40

class ArchiveSpy:
    """Receipt shape faithful, no path reads or writes; fail if retention evicts."""
    captured=None
    def __init__(self,root, **kw): self.root=root
    def __enter__(self): return self
    def __exit__(self,*args): return None
    def read(self,name): return None
    def write(self,name,body): type(self).captured=(name,body)


def make_row(i,priority):
    row={'identity':[f'FAKE{i}', 'ACCIONES','BYMA','ARS','CI'], 'state':'WARM',
         'rank':i, 'entry_authority':False, 'exit_priority':priority}
    return row

def fixture(rows):
    return {'as_of':AT,'phase':'OPEN','engines':{'SCALPING':{
        'telemetry':rows,'capacity':{'status':'PAPER_OPERATIONAL_CAPACITY','safe_limit':len(rows)}}},
        'selection_measurements':{'plans':{'SCALPING':{'evaluated':len(rows),'with_reasons':0,
             'reason_counts':{},'exclusion_examples':[]}}, 'by_currency':{'ARS':{'evaluated':len(rows)}}}}

def measure_call(rows, *, measure=False):
    data=fixture(rows)
    files=SimpleNamespace(root=Path('/fixture-not-a-real-root'), protected=(), maximum_bytes=128*1024**2)
    ArchiveSpy.captured=None
    with patch.object(evidence,'EvidenceFiles',ArchiveSpy), patch.object(subject.shutil,'disk_usage',return_value=SimpleNamespace(free=20*1024**3)):
        if measure: tracemalloc.start()
        try:
            receipt=subject.retain_live_receipt(files,data,'c'*64,SOURCE,TREE)
            peak=tracemalloc.get_traced_memory()[1] if measure else None
        finally:
            if measure: tracemalloc.stop()
    name,body=ArchiveSpy.captured
    return receipt,name,body,peak

class RetentionResources(unittest.TestCase):
    def test_stable_examples_and_receipt(self):
        vectors=[[],[False], [True]*28, [False]*28, [bool(i%3) for i in range(100)],
                 [False]*30+[True]*19+[False]*3, [False]*30+[True]*20+[False]*3,
                 [None,0,1,'', 'x']*11]
        for flags in vectors:
            rows=[make_row(i,p) for i,p in enumerate(flags)]
            with self.subTest(n=len(rows)):
                original=json.dumps(rows,sort_keys=True)
                receipt,name,body,_=measure_call(rows)
                plan=body['entries'][0]['plans']['SCALPING']
                expected=[subject._sample(r) for r in sorted(rows,key=lambda row:not row.get('exit_priority'))[:subject.DETAIL_ROWS]]
                self.assertEqual(plan['selected_examples'],expected)
                self.assertEqual(plan['retained_total'],len(rows))
                self.assertEqual(plan['evaluated'],len(rows))
                item=body['entries'][0]
                self.assertEqual(receipt['sha256'],item['receipt_sha256'])
                self.assertEqual(receipt['sha256'],digest({k:v for k,v in item.items() if k!='receipt_sha256'}))
                self.assertEqual(receipt['file'],name)
                self.assertEqual(json.dumps(rows,sort_keys=True),original)

    def test_malformed_suffix_is_not_hidden(self):
        rows=[make_row(i,True) for i in range(subject.DETAIL_ROWS)] + [None]
        with self.assertRaises(AttributeError): measure_call(rows)

    def test_peak_no_full_telemetry_sort(self):
        # Stress fixture deliberately above normal selected count; allocation before tracing.
        rows=[make_row(i, bool(i%3)) for i in range(30_000)]
        receipt,name,body,peak=measure_call(rows,measure=True)
        self.assertEqual(len(body['entries'][0]['plans']['SCALPING']['selected_examples']),20)
        self.assertLess(peak,192*1024,f'new sampling should not copy/sort the full vector; peak={peak}')

if __name__=='__main__': unittest.main(verbosity=2)
