"""Focal product rebind of exact MAIN-only successor; no host operations."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

import yaml
from scripts import rc6_managed_inspect_authority as authority
from scripts import rc6_account_stage_runner as runner
from scripts import rc6_account_stage_transport as transport

ROOT=Path(__file__).resolve().parents[1]

def parse(raw):
    doc=yaml.safe_load(raw)
    if True in doc:doc["on"]=doc.pop(True)
    return doc

class MainSourceTests(unittest.TestCase):
    def test_full_source_pins_and_exact_two_ancestor_projections(self):
        raw=(ROOT/authority.WORKFLOW).read_bytes()
        predecessor=authority.project_account_stage_previous(raw)
        self.assertEqual(authority.sha(predecessor),authority.WORKFLOW_AAH_PREVIOUS_SHA256)
        older=authority.project_inspect_workflow_bytes(raw)
        self.assertEqual(authority.sha(older),authority.WORKFLOW_INSPECT_ONLY_SHA256)
        self.assertFalse(authority.verify_document(parse(raw))["release_authority"])
        result=authority.verify_diagnostic_sources(ROOT)
        self.assertEqual(result["runtime"],"NO_VERIFICADO")
        self.assertEqual(parse(predecessor)["jobs"],{k:parse(raw)["jobs"][k] for k in ("host","root-storage")})
        self.assertIn("rc6-unified-paper-deploy",parse(raw)["concurrency"]["group"])
        self.assertFalse(parse(raw)["concurrency"]["cancel-in-progress"])
        self.assertEqual(authority.verify_main_maintenance_ancestor(ROOT)["runtime"],"NO_VERIFICADO")
    def test_new_actor_or_command_or_root_job_drift_denied(self):
        raw=(ROOT/authority.WORKFLOW).read_bytes()
        for prior,after in ((b"inputs.operation == 'inspect-account-stage-metadata'",b"inputs.operation == 'prepare'"),
                            (b"python3 -B -m scripts.rc6_account_stage_runner",b"sudo -n arbitrary"),
                            (b"cancel-in-progress: false",b"cancel-in-progress: true")):
            bad=raw.replace(prior,after,1);self.assertNotEqual(raw,bad)
            with self.assertRaises(authority.Hold):authority.project_inspect_workflow_bytes(bad)
    def test_semantic_extra_step_or_input_denied(self):
        raw=(ROOT/authority.WORKFLOW).read_bytes()
        doc=parse(raw)
        for change in ("step","input","permission"):
            bad=deepcopy(doc)
            if change=="step":bad["jobs"]["account-stage-metadata"]["steps"].append({"run":"arbitrary"})
            elif change=="input":bad["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].append("cleanup")
            else:bad["permissions"]["contents"]="write"
            with self.assertRaises(authority.Hold):authority.verify_document(bad)
    def test_old_main_not_accepted_as_new_successor(self):
        raw=(ROOT/authority.WORKFLOW).read_bytes()
        prev=authority.project_account_stage_previous(raw)
        with self.assertRaises(authority.Hold):authority.project_account_stage_previous(prev)

    def test_main_fixture_and_current_payload_tamper_denied(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in (authority.MAIN_MAINTENANCE_FIXTURE,authority.BOOTSTRAP_MODULE,*authority.ACCOUNT_STAGE_PINS):
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(ROOT/name,p)
            self.assertEqual(authority.verify_main_maintenance_ancestor(root)["runtime"],"NO_VERIFICADO")
            for name in (authority.MAIN_MAINTENANCE_FIXTURE,authority.BOOTSTRAP_MODULE,
                         "scripts/rc6_account_stage_runner.py"):
                p=root/name;original=p.read_bytes();p.write_bytes(original+b"\n")
                with self.assertRaises(authority.Hold):authority.verify_main_maintenance_ancestor(root)
                p.write_bytes(original)

    def test_a14_exact_source_custody_and_predecessor_rebind(self):
        from scripts import rc6_a14_guard_transition as a14
        pin=authority.sha((ROOT/a14.MODULE).read_bytes())
        result=a14.observe(ROOT,managed=True,expected_module_sha256=pin)
        self.assertEqual(result,a14.PIN_PAIRS)
        old,new=result[authority.WORKFLOW]
        self.assertEqual(old,authority.WORKFLOW_PREVIOUS_SHA256)
        self.assertEqual(new,authority.WORKFLOW_CURRENT_SHA256)
        self.assertEqual(a14.effective({authority.WORKFLOW:old},result),{authority.WORKFLOW:new})
        with self.assertRaises(a14.Hold):a14.effective({authority.WORKFLOW:authority.WORKFLOW_AAH_PREVIOUS_SHA256},result)
        with self.assertRaises(a14.Hold):a14.observe(ROOT,managed=False,expected_module_sha256=pin)

class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.temp=Path(self.tmp.name);(self.temp/"_github_workflow").mkdir()
        self.event=self.temp/"_github_workflow/event.json"
        self.event.write_text(json.dumps({"inputs":{"operation":transport.OPERATION}}))
        self.env={**transport.BASE_CONTEXT,"GITHUB_SHA":"a"*40,"GITHUB_WORKFLOW_SHA":"a"*40,
            "GITHUB_RUN_ID":"123456","RUNNER_TEMP":str(self.temp),"GITHUB_EVENT_PATH":str(self.event),
            "GITHUB_WORKSPACE":str(Path.cwd().absolute())}
        self.calls=[]
    def verify(self,p):self.calls.append("verify")
    def observe(self,*args):
        self.calls.append("observe")
        return {"state":"OBSERVED","cleanup_authority":False,"reclaimable_bytes":None}
    def dispatch(self,*,args=(),verify=None,observe=None):
        return runner.run(self.env,args=args,verify_sources=self.verify if verify is None else verify,
                          observe=self.observe if observe is None else observe)
    def read(self):return json.loads((self.temp/runner.RECEIPT).read_text())
    def test_exact_source_gate_precedes_observation_exclusive_receipt(self):
        self.assertEqual(self.dispatch(),0);self.assertEqual(self.calls,["verify","observe"])
        self.assertEqual(self.read()["state"],"OBSERVED")
        self.assertEqual((self.temp/runner.RECEIPT).stat().st_mode&0o777,0o600)
    def test_wrong_event_never_source_or_transport(self):
        self.event.write_text('{"inputs":{"operation":"cleanup"}}')
        self.assertEqual(self.dispatch(),2);self.assertEqual(self.calls,[])
        self.assertEqual(self.read()["state"],"HOLD")
    def test_preflight_failure_never_transport_secret_not_exported(self):
        def fail(_):raise ValueError("fixture-secret")
        self.assertEqual(self.dispatch(verify=fail),2);self.assertEqual(self.calls,[])
        self.assertNotIn("fixture-secret",json.dumps(self.read()))
    def test_symlink_receipt_target_never_written(self):
        target=self.temp/"protected";target.write_text("original")
        (self.temp/runner.RECEIPT).symlink_to(target)
        self.assertEqual(self.dispatch(),2)
        self.assertEqual(target.read_text(),"original");self.assertEqual(self.calls,[])
    def test_partial_preserved_but_nonzero(self):
        self.assertEqual(self.dispatch(observe=lambda *a:{"state":"PARTIAL"}),2)
        self.assertEqual(self.read()["state"],"PARTIAL")
    def test_arguments_prohibited(self):
        self.assertEqual(self.dispatch(args=("--path","/")),2);self.assertEqual(self.calls,[])
    def test_fixed_event_symlink_held(self):
        target=self.temp/"elsewhere";self.event.rename(target);self.event.symlink_to(target)
        self.assertEqual(self.dispatch(),2);self.assertEqual(self.calls,[])

if __name__=="__main__":unittest.main()
