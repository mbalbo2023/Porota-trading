"""Current exact CI successor only; truthful source regression, no authority."""
from copy import deepcopy
from pathlib import Path
import hashlib
import subprocess
import unittest
from scripts import rc6_a14_ci_workflow_transition as t
from scripts import rc6_workflow_authority_guard as g

ROOT=Path(__file__).resolve().parents[1]
CI=".github/workflows/ci.yml"


class ExactExistingCI(unittest.TestCase):
    def test_both_inverse_and_legacy_contract(self):
        from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as c
        raw=(ROOT/CI).read_bytes()
        old=t.project_raw(raw)
        actual=g._ancestor_boundary_v3_yaml_bytes(raw)
        previous=t.project_semantic(actual)
        self.assertEqual(previous,g._ancestor_boundary_v3_yaml_bytes(old))
        self.assertEqual(hashlib.sha256(old).hexdigest(),t.OLD_RAW)
        base=c.project_previous_ci(actual)
        self.assertEqual(c.extend_ci_workflow(base),previous)
        self.assertEqual(c.verify_ci_extension(base,actual)["state"],"ADDITIVE_CI_WITNESS_SOURCE_MATCH_ONLY")
        self.assertEqual(actual["jobs"]["application"],previous["jobs"]["application"])
        self.assertEqual(set(actual["jobs"]),set(previous["jobs"])|{t.SUPPLEMENT_JOB})
        observer=actual["jobs"][t.SUPPLEMENT_JOB]
        self.assertEqual(observer["permissions"], {"contents":"read"})
        self.assertEqual(observer["needs"],"infrastructure")
        self.assertNotIn(t.SUPPLEMENT_JOB,actual["jobs"]["application"]["needs"])
        self.assertNotIn("environment",observer)
        self.assertNotIn("outputs",observer)
        self.assertIn("github.event.pull_request.draft == true",observer["if"])
        self.assertIn("github.event.pull_request.number == 1499",observer["if"])
        self.assertIn("github.run_attempt == 1",observer["if"])
        self.assertIn("github.event_name == 'pull_request'",observer["if"])
        capture=next(x for x in observer["steps"] if x["name"]=="Execute exact immutable provisioner phase observation")
        upload=next(x for x in observer["steps"] if x["name"]=="Preserve supplemental provisioner observation (HOLD)")
        self.assertIn("launch offline",capture["run"])
        self.assertIn("scripts.rc6_a14_provisioner_supplement",capture["run"])
        self.assertIn("sudo unshare --net --fork",capture["run"])
        private_reads=[line for line in capture["run"].splitlines()
                       if 'sha256sum "$repo/scripts/' in line]
        self.assertEqual(len(private_reads),2)
        self.assertTrue(all('launch offline /usr/bin/sha256sum ' in line for line in private_reads))
        self.assertIn('test "$actual_uid" = 1000',capture["run"])
        self.assertIn('test "$actual_gid" = 1000',capture["run"])
        self.assertNotIn('repo="$scratch/legacy"\n',capture["run"])
        self.assertEqual(upload["with"]["name"],"rc6-a14-provisioner-supplement-${{ github.run_id }}-${{ github.run_attempt }}")
        self.assertEqual(upload["with"]["path"],"${{ runner.temp }}/rc6-a14-provisioner-supplement.json")
        self.assertIs(upload["with"]["overwrite"],False)
        for step in observer["steps"]:
            if "run" in step:
                self.assertEqual(subprocess.run(["bash","-n","-c",step["run"]],capture_output=True).returncode,0)
        self._assert_actual_source_plan_and_both_historical_inverses()
        from scripts import rc6_a14_prior_archive as prior
        self.assertEqual(t.LEGACY_DIAGNOSTIC_SOURCE,prior.SOURCE)
        for name in actual["jobs"]:
            if name in t.LEGACY_DIAGNOSTIC_JOBS:
                job=deepcopy(actual["jobs"][name])
                self.assertIn(t.LEGACY_APPLICABILITY_SUFFIX,job["if"])
                job["if"]=job["if"].replace(t.LEGACY_APPLICABILITY_SUFFIX,"",1)
                self.assertEqual(job,previous["jobs"][name])
                self.assertNotIn(name,actual["jobs"]["application"]["needs"])
            elif name not in ("control-source","product-source",t.SUPPLEMENT_JOB):
                self.assertEqual(actual["jobs"][name],previous["jobs"][name])
        for name in ("control-source","product-source"):
            self.assertEqual(actual["jobs"][name]["permissions"],{"contents":"read","actions":"read"})
            for step in actual["jobs"][name]["steps"]:
                if "run" in step:
                    self.assertEqual(subprocess.run(["bash","-n","-c",step["run"]],capture_output=True).returncode,0)

    def _assert_actual_source_plan_and_both_historical_inverses(self):
        from scripts import rc6_dual_suite_plan as dual
        from scripts import rc6_a14_guard_transition as a14
        from scripts import rc6_ancestor_boundary_catalog_custody_v3 as custody
        from scripts import rc6_managed_inspect_authority as inspection
        raw=(ROOT/dual.POLICY).read_bytes()
        exact=dual.verify_source(ROOT)
        self.assertEqual(exact["status"],"PROPOSAL_SOURCE_VERIFIED")
        self.assertFalse(exact["application_exclusions_activated"])
        self.assertEqual(dual.strict_json(raw),dual._source_bound_plan(ROOT))
        previous_v3=a14.project_v3_plan(raw)
        previous_route=a14.project_route_plan(raw)
        scope_raw=(ROOT/custody.CURRENT_SCOPE_TEST).read_bytes()
        previous_scope=a14.project_v3_scope_test(scope_raw)
        self.assertEqual(hashlib.sha256(previous_scope).hexdigest(),a14.SCOPE_TEST_PREVIOUS_SHA)
        self.assertEqual(custody.project_previous_dual_plan(previous_v3,previous_scope),
                         inspection.project_plan(previous_route))
        with self.assertRaises(a14.Hold):a14.project_v3_scope_test(scope_raw+b" ")
        for prev,current in a14.FIX_FORWARD_PLAN_ROWS:
            self.assertEqual(prev["declared_selector_count"],current["declared_selector_count"])
            self.assertEqual(prev["classification"],current["classification"])
            self.assertEqual(prev["historical_exact_nodes"],current["historical_exact_nodes"])
        for bad in (raw+b" ",raw.replace(b"PRODUCT_APPLICATION_DISCOVERY_PRESERVED",b"CONTROL_ONLY_SOURCE_BOUND",1)):
            with self.assertRaises(a14.Hold):a14.project_v3_plan(bad)
            with self.assertRaises(a14.Hold):a14.project_route_plan(bad)

    def test_any_other_ci_mutation_is_denied(self):
        raw=(ROOT/CI).read_bytes()
        actual=g._ancestor_boundary_v3_yaml_bytes(raw)
        for bad in (raw+b"\n",raw.replace(b"actions: read",b"actions: write",1),raw.replace(b'--a14-prior-evidence',b'--bypass-prior-archive',1)):
            with self.assertRaises(t.Hold):t.project_raw(bad)
        for defect in ("permissions","aggregate","condition","token","archive","workflow",
                       "supplement_gate","supplement_authority","supplement_host","supplement_missing",
                       "supplement_archive","supplement_skip","supplement_wrong_uid",
                       "legacy_widen","legacy_sha","legacy_authorize"):
            changed=deepcopy(actual);job=changed["jobs"]["product-source"]
            step=next(s for s in job["steps"] if "Acquire exact authenticated" in s["name"])
            if defect=="permissions":job["permissions"]["actions"]="write"
            if defect=="aggregate":changed["jobs"]["application"]["needs"].remove("product-source")
            if defect=="condition":step["if"]="false"
            if defect=="token":step["env"]["GH_TOKEN"]="synthetic"
            if defect=="archive":step["run"]=step["run"].replace(" product"," control")
            if defect=="workflow":changed["on"]={}
            if defect.startswith("supplement_"):
                observer=changed["jobs"][t.SUPPLEMENT_JOB]
                if defect=="supplement_gate": observer["if"]="true"
                if defect=="supplement_authority": changed["jobs"]["application"]["needs"].append(t.SUPPLEMENT_JOB)
                if defect=="supplement_host": observer["runs-on"]="self-hosted"
                if defect=="supplement_missing": del changed["jobs"][t.SUPPLEMENT_JOB]
                if defect=="supplement_archive": observer["steps"][-1]["with"]["overwrite"]=True
                if defect=="supplement_skip": observer["steps"][-2]["continue-on-error"]=True
                if defect=="supplement_wrong_uid":
                    observer["steps"][-2]["run"]=observer["steps"][-2]["run"].replace(
                        "launch offline /usr/bin/sha256sum", "sha256sum", 1)
            if defect.startswith("legacy_"):
                historical=changed["jobs"][t.LEGACY_DIAGNOSTIC_JOBS[0]]
                if defect=="legacy_widen": historical["if"]=historical["if"].replace(t.LEGACY_APPLICABILITY_SUFFIX,"")
                if defect=="legacy_sha": historical["if"]=historical["if"].replace(t.LEGACY_DIAGNOSTIC_SOURCE,"a"*40)
                if defect=="legacy_authorize": changed["jobs"]["application"]["needs"].append(t.LEGACY_DIAGNOSTIC_JOBS[0])
            with self.subTest(defect=defect),self.assertRaises(t.Hold):t.project_semantic(changed)

    def test_only_a14_exact_current_suite_gets_bounded_longer_timeout(self):
        from unittest.mock import patch
        from scripts import rc6_main_ci_scope as scope
        node = "tests/test_rc6_a14_ci_workflow_transition.py::ExactExistingCI::test_only_a14_exact_current_suite_gets_bounded_longer_timeout"
        with patch.object(scope, "_git_output", side_effect=["1"*40, "2"*40]), \
             patch.object(scope.subprocess, "run", side_effect=subprocess.TimeoutExpired("pytest", 1)) as run:
            for options, expected in (({},120), ({"isolated":True},120),
                                      ({"isolated":True,"exact_nodes":[node]},300)):
                with self.subTest(options=options), self.assertRaisesRegex(scope.ScopeError,"CI_CONTROL_TESTS_TIMEOUT"):
                    scope._run_control_suite(ROOT,[node],**options)
                self.assertEqual(run.call_args.kwargs["timeout"],expected)
            with self.assertRaisesRegex(scope.ScopeError,"CI_CONTROL_A14_CURRENT_SCOPE"):
                scope._run_control_suite(ROOT,[node],exact_nodes=[node])
            self.assertEqual(run.call_count,3)

    def test_v3_transition_requires_exact_externally_sealed_module_digest(self):
        import json
        from scripts import rc6_ancestor_boundary_catalog_custody_v3 as custody
        from scripts import rc6_ancestor_boundary_contract_v3 as actor
        manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
        opts=g._ancestor_boundary_v3_validation(managed=True)
        for pin in (None,"f"*64):
            with self.subTest(pin=pin),self.assertRaises(ValueError):
                custody.verify_sources(ROOT,manifest,yaml_load_bytes=g._ancestor_boundary_v3_yaml_bytes,
                                       expected_a14_module_sha256=pin,**opts)
        previous=custody.verify_sources(ROOT,manifest,yaml_load_bytes=g._ancestor_boundary_v3_yaml_bytes,
                                        expected_a14_module_sha256=g.A14_ROUTE_TRANSITION_SHA256,**opts)
        self.assertEqual(actor.digest_row(previous),actor.BASE_MANIFEST_CANONICAL_SHA)

    def test_effective_pins_only_exact_current_sources(self):
        from scripts import rc6_a14_guard_transition as a
        binding=g._a14_route_transition(ROOT,managed=True)
        self.assertEqual(binding,a.PIN_PAIRS)
        for path,(old,new) in a.PIN_PAIRS.items():
            with self.subTest(path=path):
                self.assertEqual(a.effective({path:old,"unrelated":"x"},binding),{path:new,"unrelated":"x"})
                with self.assertRaises(a.Hold):a.effective({path:"a"*64},binding)
        with self.assertRaises(a.Hold):a.effective({},{})


if __name__=="__main__":unittest.main()
