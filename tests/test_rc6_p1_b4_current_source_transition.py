"""Exact source-only transition regressions; temporary fixture, no host."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from scripts import rc6_p1_b4_source_transition as transition
from scripts import rc6_workflow_authority_guard as guard

ROOT=Path(__file__).resolve().parents[1]


class SourceTransitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.raw=(ROOT/transition.INTENT).read_bytes()
        self.doc=json.loads(self.raw)
        for name in (transition.INTENT,*sorted(transition.PATHS)):
            dest=self.root/name;dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/name,dest)

    def observe(self, **override):
        args=dict(managed=True,has_v3=True,expected_digest=guard.P1_B4_SOURCE_TRANSITION_SHA256)
        return transition.observe(self.root,**(args|override))

    def test_all_seven_source_pins_and_effective_four_only(self):
        pins=self.observe()
        self.assertEqual(set(pins),transition.INHERITED)
        prior={name:self.doc['paths'][name]['before']['sha256'] for name in transition.INHERITED}
        prior['unchanged']='unrelated'
        expected={name:self.doc['paths'][name]['after']['sha256'] for name in transition.INHERITED}
        self.assertEqual(transition.effective(prior,pins),expected|{'unchanged':'unrelated'})
        self.assertEqual(prior['unchanged'],'unrelated')
        self.assertTrue(all(v is False for v in self.doc['authority'].values()))

    def test_every_current_path_drift_denied(self):
        for name in sorted(transition.PATHS):
            with self.subTest(name=name):
                p=self.root/name;old=p.read_bytes()
                p.write_bytes(old+b'\n# unapproved\n')
                try:
                    with self.assertRaises(ValueError):self.observe()
                finally:p.write_bytes(old)

    def test_every_effective_predecessor_is_required(self):
        pins=self.observe()
        prior={name:pair[0] for name,pair in pins.items()}
        for name in sorted(pins):
            with self.subTest(name=name):
                with self.assertRaises(transition.Hold):
                    transition.effective(prior|{name:'1'*64},pins)
        self.assertEqual(transition.effective(prior,None),prior)

    def test_self_resealed_authority_and_extra_path_rejected(self):
        p=self.root/transition.INTENT
        for mutation in ('authority','path','missing'):
            with self.subTest(mutation=mutation):
                doc=json.loads(self.raw)
                if mutation=='authority':doc['authority']['runtime_authority']=True
                elif mutation=='path':doc['paths']['scripts/other.py']={}
                else:del doc['paths'][sorted(transition.PATHS)[0]]
                tampered=json.dumps(doc).encode();p.write_bytes(tampered)
                with self.assertRaises(transition.Hold):self.observe()
                with self.assertRaises(transition.Hold):
                    self.observe(expected_digest=hashlib.sha256(tampered).hexdigest())

    def test_stage_and_expected_pin_required(self):
        for kwargs in ({'managed':False},{'has_v3':False},{'expected_digest':None},{'expected_digest':'1'*64}):
            with self.subTest(kwargs=kwargs),self.assertRaises(transition.Hold):self.observe(**kwargs)

    def test_missing_intent_neither_grants_nor_replaces(self):
        (self.root/transition.INTENT).unlink()
        self.assertIsNone(self.observe())
        self.assertEqual(transition.effective({'x':'y'},None),{'x':'y'})

    def test_source_symlink_and_hardlink_rejected(self):
        path=self.root/sorted(transition.PATHS)[0]
        raw=path.read_bytes();path.unlink()
        outside=self.root/'outside';outside.write_bytes(raw)
        path.symlink_to(outside)
        with self.assertRaises(ValueError):self.observe()
        path.unlink();path.hardlink_to(outside)
        with self.assertRaises(ValueError):self.observe()


if __name__ == '__main__':
    unittest.main()
