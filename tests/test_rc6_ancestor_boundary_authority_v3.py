"""Negative/shape regressions only; synthetic data never grants actor authority."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import yaml

from scripts import rc6_ancestor_boundary_admission_v3 as admission
from scripts import rc6_ancestor_boundary_authority_v3 as authority
from scripts import rc6_ancestor_boundary_workflow_v3 as launcher


class AdmissionDenial(unittest.TestCase):
    def test_missing_guard_pin_holds(self):
        names = ("ANCESTOR_BOUNDARY_V3_REVISION_SHA256",
                 "ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION_SHA256",
                 "ANCESTOR_BOUNDARY_V3_WORKFLOW_SHA256")
        for missing in names:
            for invalid in (None, "", "0"*64, "X"*64):
                with self.subTest(missing=missing, invalid=invalid):
                    pins = dict.fromkeys(names,"a"*64)
                    pins[missing] = invalid
                    with self.assertRaisesRegex(authority.Hold, "GUARD_PINS"):
                        authority.require_guard_pins(SimpleNamespace(**pins))

    def test_source_seal_is_not_selector_admission(self):
        from scripts import rc6_workflow_authority_guard as guard
        with mock.patch.object(authority,"require_guard_pins"), \
             mock.patch.object(guard,"verify",return_value={"ancestor_boundary_v3_source_custody":True,
                 "ancestor_boundary_v3_selector_admitted":False}), \
             mock.patch.object(authority,"_dependencies",side_effect=AssertionError("must not reach REST")):
            with self.assertRaisesRegex(authority.Hold,"SELECTOR_ADMISSION_HOLD"):
                authority.sealed_row(Path("."))

    def test_partial_or_extra_lease_listing_denied(self):
        for bad in (None, {}, {"total_count":0,"workflow_runs":[]},
                    {"total_count":2,"workflow_runs":[{}]},
                    {"total_count":1,"workflow_runs":[{},{}]},
                    {"total_count":True,"workflow_runs":[{}]},
                    {"total_count":1,"workflow_runs":{}}):
            with self.subTest(bad=bad), self.assertRaisesRegex(authority.Hold,"LEASE_SET"):
                authority.single_listing(bad)

    def test_bad_context_does_not_access_historical_graph_or_token(self):
        for key,value in (("GITHUB_RUN_NUMBER","2"),("GITHUB_RUN_ATTEMPT","2"),
                          ("GITHUB_REF_PROTECTED","false"),("GITHUB_ACTOR","other"),
                          ("RUNNER_ENVIRONMENT","self-hosted"),("GITHUB_JOB","observe"),
                          ("GITHUB_WORKFLOW","other")):
            env={**admission.ENV, "GITHUB_JOB":"admit","GITHUB_WORKFLOW":authority.NAME}
            env[key]=value
            with self.subTest(key=key), mock.patch.dict(os.environ,env,clear=True), \
                 mock.patch.object(authority,"_dependencies",side_effect=AssertionError("not reached")):
                with self.assertRaisesRegex(authority.Hold,"CONTEXT"):
                    authority.context(Path("."),"admit")

    def test_early_host_alias_fails_before_dependencies(self):
        env={**admission.ENV,"GITHUB_JOB":"observe","GITHUB_WORKFLOW":authority.NAME,
             "DO_HOST":"TEST_NOT_CREDENTIAL"}
        with mock.patch.dict(os.environ,env,clear=True), \
             mock.patch.object(authority,"_dependencies",side_effect=AssertionError("not reached")):
            with self.assertRaisesRegex(admission.Hold,"EARLY_HOST_CREDENTIAL"):
                authority.context(Path("."),"refresh")

    def test_refresh_requires_nonzero_admit_digest_before_context(self):
        with mock.patch.object(authority,"context",side_effect=AssertionError("not reached")):
            for bad in (None,"0"*64,"X"*64):
                with self.assertRaisesRegex(authority.Hold,"ADMIT_DIGEST"):
                    authority.authenticate_official(control_repository=Path("."),phase="refresh",
                                                    expected_admit_digest=bad)

    def test_lease_denial_precedes_predecessor_and_legacy_custody(self):
        with mock.patch.object(authority,"observe_lease",side_effect=authority.Hold("FIXTURE_HOLD")), \
             mock.patch.object(admission,"authenticate_exact_predecessor",side_effect=AssertionError("not reached")), \
             mock.patch.object(authority,"_legacy_custody",side_effect=AssertionError("not reached")):
            with self.assertRaisesRegex(authority.Hold,"FIXTURE_HOLD"):
                authority._authenticate_official(repository=Path("."),source="TEST",tree="TEST",
                                                 run=1,row={},client=None)

    def test_host_token_or_digest_drift_denies_before_context(self):
        for env,expected,proof in (({"GITHUB_TOKEN":"TEST_NOT_CREDENTIAL"},"a"*64,{}),
                                  ({launcher.ADMIT_ENV:"b"*64},"a"*64,{}),
                                  ({launcher.ADMIT_ENV:"a"*64},"a"*64,{})):
            with self.subTest(env_keys=tuple(env)), mock.patch.dict(os.environ,env,clear=True), \
                 mock.patch.object(authority,"context",side_effect=AssertionError("not reached")):
                with self.assertRaisesRegex(authority.Hold,"HOST_PROOF"):
                    authority.verify_host_context(Path("."),{},proof,expected_admit_digest=expected)

    def test_bad_host_context_never_opens_transport(self):
        with mock.patch.object(authority,"verify_host_context",side_effect=authority.Hold("FIXTURE_HOLD")), \
             mock.patch.object(authority,"_bounded_exchange",side_effect=AssertionError("not reached")):
            with self.assertRaisesRegex(authority.Hold,"FIXTURE_HOLD"):
                authority.acquire(control_repository=Path("."),row={},proof={},expected_admit_digest="x")

    def test_proof_shape_never_grants_runtime_authority(self):
        # Pure shape check, intentionally not a valid lease or authority.
        lease=dict.fromkeys(authority.LEASE_FIELDS,"FIXTURE_NOT_A_LEASE")
        lineage=dict.fromkeys(authority.LINEAGE_FIELDS,"a"*64)
        proof=authority._proof({},lease,lineage)
        self.assertTrue(all(proof[k] is False for k in authority.FALSE_FIELDS))
        self.assertIsNone(proof["real_orders_sent"])
        self.assertEqual(proof["physical_runtime"],"NO_VERIFICADO")
        with self.assertRaisesRegex(authority.Hold,"PROOF_SCOPE"):
            authority._proof({},lease,{**lineage,"extra":"a"*64})


class PrivateHandoff(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.p=self.root/"proof"

    def test_private_mode_exclusive_and_one_shot(self):
        raw=b'{"fixture":"NOT_AUTHORITY"}'
        launcher.write_private(self.p,raw)
        self.assertEqual(stat.S_IMODE(self.p.stat().st_mode),0o600)
        with self.assertRaises(FileExistsError):
            launcher.write_private(self.p,raw)
        self.assertEqual(launcher.consume_private(self.p),{"fixture":"NOT_AUTHORITY"})
        self.assertFalse(self.p.exists())
        with self.assertRaises(FileNotFoundError):
            launcher.consume_private(self.p)

    def test_bad_noncanonical_duplicate_and_nonregular_consumed(self):
        for raw in (b'{"x":1,"x":2}',b'{"x": 1}',b'{"x":NaN}'):
            launcher.write_private(self.p,raw)
            with self.assertRaises(ValueError):
                launcher.consume_private(self.p)
            self.assertFalse(self.p.exists())
        if hasattr(os,"mkfifo"):
            os.mkfifo(self.p,0o600)
            with self.assertRaises(ValueError):
                launcher.consume_private(self.p)
            self.assertFalse(self.p.exists())

    def test_symlink_target_not_read_or_deleted(self):
        target=self.root/"target"
        target.write_bytes(b'{"fixture":"NOT_AUTHORITY"}')
        self.p.symlink_to(target)
        with self.assertRaises(OSError):
            launcher.consume_private(self.p)
        self.assertFalse(self.p.is_symlink())
        self.assertTrue(target.exists())

    def test_wrong_mode_and_hardlink_denied(self):
        launcher.write_private(self.p,b'{}')
        self.p.chmod(0o644)
        with self.assertRaises(ValueError):
            launcher.consume_private(self.p)
        launcher.write_private(self.p,b'{}')
        target=self.root/"hardlink"
        os.link(self.p,target)
        with self.assertRaises(ValueError):
            launcher.consume_private(self.p)
        self.assertTrue(target.exists())

    def test_digest_output_bound_to_runner_temp(self):
        target=self.root/"output"
        target.write_bytes(b"")
        launcher.emit_digest(str(target),self.root,"a"*64)
        self.assertEqual(target.read_text(),"proof="+"a"*64+"\n")
        with self.assertRaises(ValueError):
            launcher.emit_digest("/tmp/not-runner-output",self.root,"a"*64)

    def test_hold_envelope_unverified_no_sensitive_payload(self):
        row=launcher.envelope("HOLD","FIXTURE",("a"*40,"b"*40,9))
        self.assertEqual(row["state"],"HOLD")
        self.assertEqual(row["physical_runtime"],"NO_VERIFICADO")
        self.assertIsNone(row["real_orders_sent"])
        self.assertTrue(all(row[k] is False for k in authority.FALSE_FIELDS))
        self.assertNotIn("observation",row)


class WorkflowStatic(unittest.TestCase):
    def test_exact_yaml_separates_token_and_host_only_after_refresh(self):
        root=Path(__file__).resolve().parents[1]
        row=yaml.safe_load((root/authority.WORKFLOW).read_text())
        self.assertEqual(hashlib.sha256(admission.canonical(row)).hexdigest(),
                         "4ee5e7c4ae408b7ab211e8512424adb0eb6146417e7d55c217fc0a18820be5b2")
        self.assertEqual(row["on"],{"workflow_dispatch":{}})
        self.assertEqual(row["permissions"],{"contents":"read","actions":"read"})
        self.assertEqual(row["concurrency"],{"group":"rc6-unified-paper-deploy","cancel-in-progress":False})
        jobs=row["jobs"]
        self.assertEqual(set(jobs),{"admit","observe"})
        self.assertNotIn("environment",jobs["admit"])
        self.assertEqual(jobs["observe"]["environment"],"production")
        self.assertEqual(jobs["observe"]["needs"],"admit")
        for job in jobs.values():
            self.assertIn("github.run_number == 1",job["if"])
            self.assertIn("github.run_attempt",job["if"])
            self.assertIn("github.ref_protected == true",job["if"])
            self.assertEqual(job["permissions"],row["permissions"])
            self.assertIs(job["steps"][0]["with"]["persist-credentials"],False)
        admit=jobs["admit"]["steps"][3]
        refresh,observe=jobs["observe"]["steps"][3:5]
        self.assertEqual(set(admit["env"]),{"GITHUB_TOKEN"})
        self.assertEqual(set(refresh["env"]),{"GITHUB_TOKEN",launcher.ADMIT_ENV})
        self.assertEqual(set(observe["env"])-{launcher.ADMIT_ENV},
            {"DO_HOST","DO_USER","DO_SSH_KEY","DO_KNOWN_HOSTS","RC6_EXPECTED_DO_ID","RC6_EXPECTED_DO_REGION"})
        self.assertIn("steps.refresh.outcome == 'success'",observe["if"])
        self.assertNotIn("GITHUB_TOKEN",observe["env"])
        self.assertIn("needs.admit.result == 'success'",jobs["observe"]["if"])


if __name__=="__main__":
    unittest.main()
