"""Additive current V3 successor tests. Historical original remains sealed.
Derived reviewed assertions; V3 source authenticates all historical projections.
"""
from rc6_v3_current_product_fixture import current_prior, current_plan_transition, current_a14_transition

from copy import deepcopy


import hashlib


from pathlib import Path


import unittest


from unittest.mock import patch


from scripts import rc6_workflow_authority_guard as guard


ROOT = Path(__file__).resolve().parents[1]


class ScheduleAuthorityTest(unittest.TestCase):

    def setUp(self):
        self.manifest = current_prior()
        self.name = guard.MANAGED_SCHEDULE_DIAGNOSTIC_REVISION
        self.row = self.manifest[self.name]
        self.old = guard._managed_revision_row(self.manifest)
        self.prior = dict(self.old["current_sha256"])

    def effective(self, manifest=None, prior=None, managed=True):
        return guard._managed_schedule_diagnostic_effective_pins(
            ROOT, self.manifest if manifest is None else manifest,
            self.prior if prior is None else prior, managed=managed, v3_plan_transition=current_plan_transition(),
            a14_transition=current_a14_transition())

    def assert_structural_red(self, modify):
        manifest = deepcopy(self.manifest)
        modify(manifest[self.name])
        # Even a maliciously repinned row must fail structural constraints;
        # the real immutable digest is tested separately.
        with patch.object(guard, "MANAGED_SCHEDULE_DIAGNOSTIC_REVISION_SHA256", guard._digest_rows(manifest[self.name])):
            with self.assertRaisesRegex(guard.WorkflowAuthorityRed, "MANAGED_SCHEDULE_DIAGNOSTIC_REVISION_INVALID"):
                self.effective(manifest=manifest)

    def test_exact_current_catalog_uses_additive_diagnostic_only_row(self):
        self.assertEqual(guard._digest_rows(self.old), guard.MANAGED_REVISION_SHA256)
        self.assertEqual(guard._digest_rows(self.row), guard.MANAGED_SCHEDULE_DIAGNOSTIC_REVISION_SHA256)
        prior = dict(self.prior)
        effective = self.effective()
        self.assertEqual(self.prior, prior)
        self.assertEqual(effective[guard.MANAGED_PROMOTE], prior[guard.MANAGED_PROMOTE])
        workflow = ROOT/guard.WORKFLOWS/guard.MANAGED_PREDEPLOY
        self.assertEqual(effective[guard.MANAGED_PREDEPLOY], hashlib.sha256(workflow.read_bytes()).hexdigest())
        self.assertNotEqual(effective[guard.MANAGED_PREDEPLOY], prior[guard.MANAGED_PREDEPLOY])
        evidence = guard.verify(ROOT)
        self.assertEqual(evidence["stage"], "CONFIGURED_MAIN")
        self.assertEqual(evidence["scope"], "SOURCE_ONLY")
        self.assertIs(evidence["release_admission"], False)
        self.assertIs(evidence["automatic_go"], False)
        self.assertEqual(evidence["runtime"], "NO_VERIFICADO")
        fci = guard.FCI_NAMESPACE_REVISION in self.manifest
        self.assertEqual(guard.FCI_NAMESPACE_WORKFLOW, "rc6-fci-namespace-diagnostic.yml")
        self.assertEqual((ROOT / guard.WORKFLOWS / guard.FCI_NAMESPACE_WORKFLOW).is_file(), fci)
        v2 = guard.FCI_NAMESPACE_V2_REVISION in self.manifest
        self.assertEqual(guard.FCI_NAMESPACE_V2_WORKFLOW, "rc6-fci-namespace-diagnostic-v2.yml")
        self.assertEqual((ROOT / guard.WORKFLOWS / guard.FCI_NAMESPACE_V2_WORKFLOW).is_file(), v2)
        broad = guard.CURRENT_METADATA_BROAD_REVISION in self.manifest
        self.assertEqual(guard.CURRENT_METADATA_BROAD_WORKFLOW, "rc6-current-metadata-broad-diagnostic.yml")
        self.assertEqual((ROOT / guard.WORKFLOWS / guard.CURRENT_METADATA_BROAD_WORKFLOW).is_file(), broad)
        promote6 = guard.FCI_PROMOTE6_NAMESPACE_REVISION in self.manifest
        from scripts import rc6_fci_promote6_namespace_authority as promote6_authority
        self.assertEqual(promote6_authority.FILENAME, "rc6-fci-promote6-namespace-diagnostic.yml")
        self.assertEqual((ROOT / guard.WORKFLOWS / promote6_authority.FILENAME).is_file(), promote6)
        ancestor = guard.ANCESTOR_METADATA_REVISION in self.manifest
        self.assertEqual(guard.ancestor_metadata_authority.FILENAME, "rc6-ancestor-metadata-diagnostic.yml")
        self.assertEqual((ROOT / guard.ancestor_metadata_authority.WORKFLOW).is_file(), ancestor)
        pre_repair = guard.ANCESTOR_PRE_REPAIR_REVISION in self.manifest
        self.assertEqual(guard.ancestor_pre_repair_authority.FILENAME, "rc6-ancestor-pre-repair-proof.yml")
        self.assertEqual((ROOT / guard.ancestor_pre_repair_authority.WORKFLOW).is_file(), pre_repair)
        pre_repair_v2 = guard.ANCESTOR_PRE_REPAIR_V2_REVISION in self.manifest
        self.assertEqual(guard.ancestor_pre_repair_authority_v2.FILENAME, "rc6-ancestor-pre-repair-proof-v2.yml")
        self.assertEqual((ROOT / guard.ancestor_pre_repair_authority_v2.WORKFLOW).is_file(), pre_repair_v2)
        self.assertTrue(pre_repair_v2 and pre_repair and ancestor and promote6 and broad and v2 and fci)
        self.assertEqual(evidence["catalog_size"], 16 + int(fci) + int(v2) + int(broad) + int(promote6) + int(ancestor) + int(pre_repair) + int(pre_repair_v2))

    def test_current_source_digest_and_alias_must_match(self):
        target = ROOT/"scripts/rc6_ci_shard_schedule_diagnostic.py"
        original = Path.read_bytes
        def corrupted(path):
            raw = original(path)
            return raw+b"\n# changed" if path == target else raw
        with patch.object(Path, "read_bytes", corrupted):
            with self.assertRaisesRegex(guard.WorkflowAuthorityRed, "MANAGED_SCHEDULE_DIAGNOSTIC_SOURCE_BYTES_DRIFT"):
                self.effective()
        original_link = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda path: path == target or original_link(path)):
            with self.assertRaisesRegex(guard.WorkflowAuthorityRed, "MANAGED_SCHEDULE_DIAGNOSTIC_SOURCE_BYTES_DRIFT"):
                self.effective()
