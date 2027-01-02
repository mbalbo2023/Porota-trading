"""Regression for the exact A386 source transition, not host admission."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from scripts import rc6_a386_source_custody_successor as successor
from scripts import rc6_fci_namespace_authority as first
from scripts import rc6_fci_namespace_authority_v2 as v2
from scripts import rc6_current_metadata_broad_authority as broad
from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = 'ops/policy/retired-workflows.json'


def read_full_manifest():
    return json.loads((ROOT / MANIFEST).read_text())


def read_manifest():
    return guard.pre_repair_v2_previous_manifest(read_full_manifest())


def opts(*, managed=True, row=None):
    # Use the pinned guard digest by default, not a self-attested manifest.
    # Recomputed digest in negative tests exercises structural validators.
    return dict(expected_revision_sha256=(guard.A386_CUSTODY_REVISION_SHA256
                                          if row is None else first.digest_row(row)),
                expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,
                expected_broad_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
                managed_stage=managed)


def check(root, manifest, **options):
    old = options or opts()
    validation = guard._ancestor_custody_validation(managed=old["managed_stage"])
    validation["expected_a386_revision_sha256"] = old["expected_revision_sha256"]
    p = guard._provisioner_custody_validation(managed=old["managed_stage"],ancestor_validation=validation)
    prior = guard._pre_repair_custody_validation(managed=old["managed_stage"],provisioner_validation=p)
    guard.pre_repair_catalog_custody.validate_row(manifest, **prior)
    live = read_full_manifest()
    live.update(manifest)
    return guard.pre_repair_v2_custody.catalog_extensions(
        root, live, yaml_load=guard._yaml,
        **guard._pre_repair_v2_custody_validation(managed=old["managed_stage"],prior_validation=prior))


class ExactA386SourceCustodyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manifest = read_manifest()
        self.row,pins = successor.validate_row(self.manifest, **opts())
        self.pins = successor.effective_pins(pins,self.row)
        self.pins.update(self.row['new_files_sha256'])
        custody, prior = guard.ancestor_catalog_custody.validate_row(
            self.manifest, **guard._ancestor_custody_validation(managed=True))
        self.current_pins = guard.ancestor_catalog_custody.effective_pins(prior,custody)
        self.current_pins.update(custody["new_files_sha256"])
        provisioner, prior = guard.provisioner_custody.validate_row(
            self.manifest, **guard._provisioner_custody_validation(managed=True))
        self.current_pins = guard.provisioner_custody.effective_pins(prior,provisioner)
        self.current_pins.update(provisioner["new_files_sha256"])
        latest, prior = guard.pre_repair_catalog_custody.validate_row(
            self.manifest, **guard._pre_repair_custody_validation(managed=True))
        self.current_pins = guard.pre_repair_catalog_custody.effective_pins(prior, latest)
        self.current_pins.update(latest["new_files_sha256"])
        new_row, new_old, _, _ = guard.pre_repair_v2_custody.validate_row(
            read_full_manifest(), **guard._pre_repair_v2_custody_validation(managed=True))
        self.current_pins = guard.pre_repair_v2_custody.source_pins(new_row, new_old)
        helper = guard._root_storage_bootstrap_module(ROOT)
        helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)
        for p in self.current_pins:
            dst = self.root/p
            dst.parent.mkdir(parents=True, exist_ok=True)
            raw=(ROOT/p).read_bytes()
            dst.write_bytes(helper.project_source(p,raw) if p in helper.PIN_PAIRS else raw)

    def test_exact_current_source_and_predecessor_rows(self):
        row,old = successor.validate_row(self.manifest, **opts())
        self.assertEqual(len(old),48)
        self.assertEqual(set(self.pins),set(old) | successor.NEW_PINS)
        self.assertEqual({p for p in old if old[p] != self.pins[p]}, successor.TRANSITION)
        with self.assertRaisesRegex(first.Hold,'FCI_NAMESPACE_AUTHORITY_SOURCE'):
            successor.catalog_extensions(self.root,self.manifest,yaml_load=guard._yaml,**opts())
        self.assertEqual(check(self.root,self.manifest),({first.FILENAME,v2.FILENAME},{broad.FILENAME}))
        # Original spent authorities still authenticate their own exact rows,
        # but cannot mistake changed current bytes for their original source.
        old_v2 = v2.validate_row(self.manifest,
            expected_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)
        old_broad = broad.validate_row(self.manifest,
            expected_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
            expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)
        with self.assertRaisesRegex(first.Hold,'FCI_NAMESPACE_AUTHORITY_SOURCE'):
            v2.verify_sources(self.root,self.manifest,old_v2,yaml_load=guard._yaml)
        with self.assertRaisesRegex(first.Hold,'FCI_NAMESPACE_AUTHORITY_SOURCE'):
            broad.verify_sources(self.root,self.manifest,old_broad,
                expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,yaml_load=guard._yaml)
        self.assertTrue(all(row[k] is False for k in successor.FALSE_FIELDS))

    def test_drift_in_any_reviewed_path_or_predecessor_fixed_source_is_denied(self):
        for path in sorted(successor.TRANSITION | successor.NEW_PINS |
            {first.WORKFLOW,v2.WORKFLOW,broad.WORKFLOW,'scripts/rc6_fci_namespace_probe.py'}):
            with self.subTest(path=path):
                p=self.root/path;original=p.read_bytes()
                try:
                    p.write_bytes(original+b'\n# unauthorized byte drift\n')
                    with self.assertRaisesRegex(first.Hold,'FCI_NAMESPACE_AUTHORITY_SOURCE'):
                        check(self.root,self.manifest)
                finally:p.write_bytes(original)

    def test_fixture_replacement_is_two_sided_not_generic(self):
        row,old=successor.validate_row(self.manifest,**opts())
        selected={successor.GUARD_TEST:old[successor.GUARD_TEST], 'untouched':'unchanged'}
        self.assertEqual(successor.effective_pins(selected,row),{
            successor.GUARD_TEST: row['current_source_sha256'][successor.GUARD_TEST], 'untouched':'unchanged'})
        selected[successor.GUARD_TEST]='1'*64
        with self.assertRaisesRegex(first.Hold,'A386_CUSTODY_PIN_FROM'):
            successor.effective_pins(selected,row)

    def test_tampered_successor_fails_even_if_self_hash_recomputed(self):
        for defect in ('authority','missing','extra','arbitrary_path','wrong_prior',
                       'unchanged','wrong_predecessor','unbound_test'):
            with self.subTest(defect=defect):
                manifest=deepcopy(self.manifest);row=manifest[successor.REVISION]
                if defect=='authority':row['runtime_authority']=True
                elif defect=='missing':del manifest[successor.REVISION]
                elif defect=='extra':row['extra']=False
                elif defect=='arbitrary_path':row['current_source_sha256']['scripts/other.py']='1'*64
                elif defect=='wrong_prior':row['prior_source_sha256'][successor.PLAN]='1'*64
                elif defect=='unchanged':row['current_source_sha256'][successor.PLAN]=row['prior_source_sha256'][successor.PLAN]
                elif defect=='wrong_predecessor':row['previous_fci_v2_revision_sha256']='1'*64
                elif defect=='unbound_test':del row['new_files_sha256'][successor.TEST]
                with self.assertRaisesRegex(first.Hold,'A386_CUSTODY_'):
                    check(self.root,manifest,**opts(row=row))

    def test_never_repin_or_drop_spent_authority_rows(self):
        for revision in (first.REVISION,v2.REVISION,broad.REVISION,v2.SCHEDULE_REV):
            with self.subTest(revision=revision):
                manifest=deepcopy(self.manifest)
                manifest[revision]['automatic_go']=True
                with self.assertRaises(first.Hold):check(self.root,manifest)

    def test_no_symlink_aliases_in_current_or_old_paths(self):
        p=self.root/successor.PLAN;alias=p.with_suffix('.alias')
        p.rename(alias);p.symlink_to(alias)
        with self.assertRaisesRegex(first.Hold,'FCI_NAMESPACE_AUTHORITY_SOURCE'):
            check(self.root,self.manifest)

    def test_source_hold_stage_cannot_admit_managed_successor(self):
        with self.assertRaisesRegex(first.Hold,'A386_CUSTODY_STAGE'):
            successor.catalog_extensions(self.root,self.manifest,yaml_load=guard._yaml,**opts(managed=False))
        with self.assertRaisesRegex(first.Hold,'PRE_REPAIR_CATALOG_CUSTODY_STAGE'):
            check(self.root,self.manifest,**opts(managed=False))

    def test_no_old_workflow_can_be_reintroduced_in_legacy_registry(self):
        self.manifest['workflow_catalog'][first.FILENAME]='PROMOTE'
        with self.assertRaisesRegex(first.Hold,'ALL_46_ROWS|PRE_REPAIR_CATALOG_CUSTODY_LEGACY_CATALOG'):
            check(self.root,self.manifest)


if __name__ == '__main__':
    unittest.main()
