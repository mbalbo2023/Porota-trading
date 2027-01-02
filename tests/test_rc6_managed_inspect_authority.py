"""Independent exact current managed inspect-only graph regressions."""
from copy import deepcopy
from pathlib import Path
import hashlib
import unittest
from scripts import rc6_managed_inspect_authority as a
from scripts import rc6_workflow_authority_guard as g

ROOT=Path(__file__).resolve().parents[1]

class ManagedInspectAuthorityTests(unittest.TestCase):
    def test_exact_source_semantic_and_old_fixture(self):
        raw=(ROOT/a.WORKFLOW).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),a.WORKFLOW_CURRENT_SHA256)
        doc=g._yaml(ROOT/a.WORKFLOW)
        self.assertEqual(a.verify_document(doc)["release_authority"],False)
        self.assertEqual(hashlib.sha256((ROOT/a.FIXTURE).read_bytes()).hexdigest(),a.WORKFLOW_PREVIOUS_SHA256)
        held=g._yaml(ROOT/a.FIXTURE)
        self.assertIs(held["jobs"]["host"]["if"],False)
        g._compact_role("HOST_MAINTENANCE",held)
    def test_no_stage_guard_credential_or_mutation_escape(self):
        doc=g._yaml(ROOT/a.WORKFLOW)
        for defect in ("prepare","repair","actor","branch","protected","firstattempt","environment","permission","token","credential","droplet","command","step","checkout","upload","cancel","concurrency","ignore"):
            d=deepcopy(doc);job=d["jobs"]["host"];command=job["steps"][2]
            if defect=="prepare":d["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].append("prepare")
            if defect=="repair":d["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].append("config_parent_repair")
            if defect=="actor":job["if"]=job["if"].replace("'mbalbo2023'","'other'",1)
            if defect=="branch":job["if"]=job["if"].replace("refs/heads/main","refs/heads/other")
            if defect=="protected":job["if"]=job["if"].replace("github.ref_protected == true","true")
            if defect=="firstattempt":job["if"]=job["if"].replace("github.run_attempt == 1","true")
            if defect=="environment":job["environment"]="staging"
            if defect=="permission":d["permissions"]["contents"]="write"
            if defect=="token":command["env"]["GH_TOKEN"]="${{ github.token }}"
            if defect=="credential":command["env"]["DO_SSH_KEY"]="${{ secrets.OLD }}"
            if defect=="droplet":del command["env"]["RC6_EXPECTED_DO_ID"]
            if defect=="command":command["run"]+="\nsudo true\n"
            if defect=="step":job["steps"].append({"run":"true"})
            if defect=="checkout":job["steps"][0]["with"]["persist-credentials"]=True
            if defect=="upload":job["steps"][3]["with"]["path"]="${{ runner.temp }}"
            if defect=="cancel":d["concurrency"]["cancel-in-progress"]=True
            if defect=="concurrency":d["concurrency"]["group"]="rc6-unified-paper-deploy"
            if defect=="ignore":command["continue-on-error"]=True
            with self.subTest(defect=defect),self.assertRaises(a.Hold):a.verify_document(d)
    def test_historical_pin_effective_only_for_known_preimages(self):
        for path,(old,new) in a.PAIRS.items():
            self.assertEqual(a.effective({path:old},a.PAIRS),{path:new})
            with self.assertRaises(a.Hold):a.effective({path:"0"*64},a.PAIRS)
        self.assertEqual(a.effective({"unrelated":"x"},None),{"unrelated":"x"})
        with self.assertRaises(a.Hold):a.effective({}, {})
if __name__=="__main__":unittest.main()
