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
        self.assertEqual(set(actual["jobs"]),set(previous["jobs"]))
        for name in actual["jobs"]:
            if name not in ("control-source","product-source"):
                self.assertEqual(actual["jobs"][name],previous["jobs"][name])
        for name in ("control-source","product-source"):
            self.assertEqual(actual["jobs"][name]["permissions"],{"contents":"read","actions":"read"})
            for step in actual["jobs"][name]["steps"]:
                if "run" in step:
                    self.assertEqual(subprocess.run(["bash","-n","-c",step["run"]],capture_output=True).returncode,0)

    def test_any_other_ci_mutation_is_denied(self):
        raw=(ROOT/CI).read_bytes()
        actual=g._ancestor_boundary_v3_yaml_bytes(raw)
        for bad in (raw+b"\n",raw.replace(b"actions: read",b"actions: write",1),raw.replace(b'--a14-prior-evidence',b'--bypass-prior-archive',1)):
            with self.assertRaises(t.Hold):t.project_raw(bad)
        for defect in ("permissions","aggregate","condition","token","archive","workflow"):
            changed=deepcopy(actual);job=changed["jobs"]["product-source"]
            step=next(s for s in job["steps"] if "Acquire exact authenticated" in s["name"])
            if defect=="permissions":job["permissions"]["actions"]="write"
            if defect=="aggregate":changed["jobs"]["application"]["needs"].remove("product-source")
            if defect=="condition":step["if"]="false"
            if defect=="token":step["env"]["GH_TOKEN"]="synthetic"
            if defect=="archive":step["run"]=step["run"].replace(" product"," control")
            if defect=="workflow":changed["on"]={}
            with self.subTest(defect=defect),self.assertRaises(t.Hold):t.project_semantic(changed)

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
