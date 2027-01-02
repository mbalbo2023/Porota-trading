"""New focal tests of exact MAIN-only successor; no host operations."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

import yaml
from scripts import rc6_root_storage_bootstrap_authority as bootstrap
from scripts import rc6_account_stage_runner as runner
from scripts import rc6_account_stage_transport as transport

ROOT=Path(__file__).resolve().parents[1]

def parse(raw):
    doc=yaml.safe_load(raw)
    if True in doc:doc["on"]=doc.pop(True)
    return doc

class MainSourceTests(unittest.TestCase):
    def test_full_source_pins_and_exact_two_ancestor_projections(self):
        raw=(ROOT/bootstrap.WORKFLOW).read_bytes()
        predecessor=bootstrap.project_account_stage_previous(raw)
        self.assertEqual(bootstrap.sha(predecessor),bootstrap.WORKFLOW_MAIN_PREVIOUS_SHA256)
        historical=bootstrap.verify_sources(ROOT)
        self.assertEqual(bootstrap.sha(historical),bootstrap.WORKFLOW_PREVIOUS_SHA256)
        self.assertEqual(bootstrap.project_graph(parse(raw),parse(historical)),parse(historical))
        self.assertEqual(parse(predecessor)["jobs"],{k:parse(raw)["jobs"][k] for k in ("host","root-storage")})
        self.assertFalse(parse(raw)["jobs"]["host"]["if"])
        self.assertEqual(parse(raw)["concurrency"],parse(predecessor)["concurrency"])
    def test_new_actor_or_command_or_root_job_drift_denied(self):
        raw=(ROOT/bootstrap.WORKFLOW).read_bytes()
        for prior,after in ((b"inputs.operation == 'inspect-account-stage-metadata'",b"inputs.operation == 'prepare'"),
                            (b"python3 -B -m scripts.rc6_account_stage_runner",b"sudo -n arbitrary"),
                            (b"cancel-in-progress: false",b"cancel-in-progress: true")):
            bad=raw.replace(prior,after,1);self.assertNotEqual(raw,bad)
            with self.assertRaises(bootstrap.Hold):bootstrap.project_previous(bad)
    def test_semantic_extra_step_or_input_denied(self):
        raw=(ROOT/bootstrap.WORKFLOW).read_bytes()
        historical=bootstrap.project_previous(raw)
        doc=parse(raw)
        for change in ("step","input","permission"):
            bad=deepcopy(doc)
            if change=="step":bad["jobs"]["account-stage-metadata"]["steps"].append({"run":"arbitrary"})
            elif change=="input":bad["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].append("cleanup")
            else:bad["permissions"]["contents"]="write"
            with self.assertRaises(bootstrap.Hold):bootstrap.project_graph(bad,parse(historical))
    def test_old_main_not_accepted_as_new_successor(self):
        raw=(ROOT/bootstrap.WORKFLOW).read_bytes()
        prev=bootstrap.project_account_stage_previous(raw)
        with self.assertRaises(bootstrap.Hold):bootstrap.project_account_stage_previous(prev)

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
