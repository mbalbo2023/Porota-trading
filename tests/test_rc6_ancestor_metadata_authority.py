"""Fresh authority, real preserved bytes, synthetic lease and host fixtures only."""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import yaml

from scripts import rc6_ancestor_metadata_authority as a
from scripts import rc6_ancestor_metadata_host as host
from scripts import rc6_ancestor_metadata_receiver as receiver
from scripts import rc6_ancestor_metadata_transport as transport
from scripts import rc6_ancestor_metadata_workflow as launcher
from scripts import rc6_ancestor_mode_metadata as mode
from scripts import rc6_ancestor_disk_metadata as disk
from scripts import rc6_droplet_identity_guard as identity

ROOT=Path(__file__).resolve().parents[1]
FIXTURE=json.loads((ROOT/"tests/fixtures/rc6_ancestor_metadata_predecessor.json").read_bytes())
ZIP=base64.b64decode(FIXTURE["zip_base64"],validate=True)
def manifest():return json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
def row(m):return a.validate_row(m,expected_revision_sha256=a.digest_row(m[a.REVISION]),
    expected_previous_revision_sha256=a.PREVIOUS_REVISION_SHA256,managed_stage=True)

def prior_client(f=FIXTURE):
    base=f"/actions/runs/{a.PREVIOUS_RUN}"
    mapping={base:f["run"],base+"/attempts/1":f["attempt"],base+"/attempts/1/jobs?per_page=100":f["jobs"],
        base+"/artifacts?per_page=100":f["artifacts"],f"/actions/workflows/{a.PREVIOUS_WORKFLOW_ID}/runs?per_page=100":
        {"total_count":1,"workflow_runs":[f["run"]]}}
    c=Mock();c.get_json.side_effect=lambda path:copy.deepcopy(mapping[path.removeprefix(a.managed.PREFIX)])
    c.get_zip.return_value=base64.b64decode(f["zip_base64"],validate=True)
    return c

def active_run(source="a"*40,run=123,wid=456):
    x=copy.deepcopy(FIXTURE["run"])
    x.update(id=run,workflow_id=wid,head_sha=source,name=a.NAME,path=a.WORKFLOW,status="in_progress",conclusion=None,
        created_at="2026-12-30T22:40:00Z",run_started_at="2026-12-30T22:40:00Z")
    return x

def lease(client,source="a"*40,tree="b"*40,run=123,wid=456):
    with patch.object(a.managed,"_main"),patch.object(a.managed,"_workflow",return_value=wid):
        return a.observe_lease(client,ROOT,source,tree,run)

def current_client(x=None,attempt=None,listing=None):
    x=active_run() if x is None else x
    attempt=dict(x,created_at="2026-12-30T22:40:01Z") if attempt is None else attempt
    listing=x if listing is None else listing
    c=Mock()
    c.get_json.side_effect=lambda p:copy.deepcopy({"total_count":1,"workflow_runs":[listing]} if "/workflows/" in p
        else attempt if "/attempts/" in p else x)
    return c

def partial_disk():
    d=disk.empty();d["observed_to"]=disk.utc();d["state"]="PARTIAL";d["reason"]="SCOPES_PARTIAL"
    d["filesystems"]["root"]={"state":"OBSERVED","device":64769,"mount_id":100,"total_bytes":20*disk.GIB,
        "free_bytes":6*disk.GIB,"available_bytes":5*disk.GIB,"total_inodes":1000,"free_inodes":800,
        "available_inodes":800,"inode_reserve_ok":True,"headroom":"EARLY_WARNING"}
    return d

def observed():return host.observed(mode._wire("UNSAFE_ANCESTOR_OBSERVED",category="LOCAL",write_class="GROUP_WRITE"),partial_disk())

class Authority(unittest.TestCase):
    def test_pinned_predecessor_archive_and_live_projection(self):
        self.assertEqual(a.prior_archive(ZIP),a.PREVIOUS_HOLD)
        with patch.object(a.managed,"_workflow",return_value=a.PREVIOUS_WORKFLOW_ID):
            self.assertEqual(a.authenticate_previous_failure(prior_client(),ROOT),json.loads(a.canonical(a.PREVIOUS_FAILURE)))
        for wrong in (b"PK",bytes(662),ZIP[:-1]+b"x"):
            with self.assertRaises(ValueError):a.prior_archive(wrong)

    def test_predecessor_mutations_fail_closed(self):
        for modify in (lambda f:f["run"].update(run_number=2),lambda f:f["attempt"].update(created_at="2026-12-30T22:18:34Z"),
            lambda f:f["run"].update(actor={"login":"wrong","id":1}),lambda f:f["jobs"]["jobs"][1]["steps"][6].update(conclusion="success"),
            lambda f:f["artifacts"]["artifacts"][0].update(expired=True),lambda f:f["artifacts"]["artifacts"][0].update(digest="sha256:"+"a"*64),
            lambda f:f["artifacts"]["artifacts"][0]["workflow_run"].update(head_sha="a"*40)):
            f=copy.deepcopy(FIXTURE);modify(f)
            with self.subTest(modify=modify),patch.object(a.managed,"_workflow",return_value=a.PREVIOUS_WORKFLOW_ID),self.assertRaises(ValueError):
                a.authenticate_previous_failure(prior_client(f),ROOT)

    def test_row_scope_and_workflow_document(self):
        m=manifest();r=row(m);a.verify_sources(ROOT,m,r,yaml_load=lambda p:yaml.safe_load(p.read_bytes()))
        self.assertEqual(set(r["new_files_sha256"]),a.NEW_PATHS)
        doc=yaml.safe_load((ROOT/a.WORKFLOW).read_bytes())
        self.assertEqual(doc["on"],{"workflow_dispatch":{}})
        self.assertEqual(doc["concurrency"],{"group":"rc6-unified-paper-deploy","cancel-in-progress":False})
        ad,ob=doc["jobs"]["admit"],doc["jobs"]["observe"]
        self.assertNotIn("environment",ad);self.assertEqual(ob["environment"],"production")
        self.assertEqual(ad["steps"][-2]["env"],{"GITHUB_TOKEN":"${{ github.token }}"})
        self.assertEqual(set(ob["steps"][-2]["env"]),set(a.source_contract.HOST_ALIASES))
        for v in (ad,ob):
            self.assertIn("github.run_number == 1",v["if"]);self.assertIn("github.run_attempt == 1",v["if"])
        for change in (lambda x:x[a.REVISION].update(one_shot=False),lambda x:x[a.REVISION].update(repair_authority=True),
                       lambda x:x[a.REVISION]["scope"].append("CURRENT_JSON_READ"),lambda x:x[a.PREVIOUS_REVISION].update(one_shot=False)):
            corrupted=copy.deepcopy(m);change(corrupted)
            with self.assertRaises(ValueError):row(corrupted)

    def test_lease_attempt_lag_spent_ids_wrong_actor_and_drift(self):
        l=lease(current_client());self.assertEqual(l["attempt_created_at"],"2026-12-30T22:40:01Z")
        for bad in ({"run_attempt":2},{"run_number":True},{"actor":{"login":"wrong","id":1}},
                    {"created_at":"2026-12-30T22:40:06Z"},{"run_started_at":"2026-12-30T22:40:01Z"}):
            x=active_run();bad_attempt=dict(x,**bad)
            with self.subTest(bad=bad),self.assertRaises(ValueError):lease(current_client(x,attempt=bad_attempt))
        with self.assertRaises(ValueError):lease(current_client(),wid=a.PREVIOUS_WORKFLOW_ID)
        with self.assertRaises(ValueError):lease(current_client(),run=a.PREVIOUS_RUN)
        c=current_client();original=c.get_json.side_effect;calls={}
        def drifting(path):
            calls[path]=calls.get(path,0)+1;r=original(path)
            if calls[path]>1 and "/attempts/" in path:r["run_number"]=2
            return r
        c.get_json.side_effect=drifting
        with self.assertRaises(ValueError):lease(c)

    def test_new_proof_and_consumed_previous_never_replay(self):
        m=manifest();r=row(m);l=lease(current_client());pin=a.digest_row(r)
        with patch.dict(os.environ,{},clear=True),patch.object(a,"context",return_value=(ROOT,"a"*40,"b"*40,123)), \
                patch.object(a,"observe_lease",return_value=l),patch.object(a,"authenticate_previous_failure",return_value=json.loads(a.canonical(a.PREVIOUS_FAILURE))):
            p=a.authenticate(client=Mock(),control_repository=ROOT,manifest=m,expected_revision_sha256=pin,
                expected_previous_revision_sha256=a.PREVIOUS_REVISION_SHA256,phase="admit",yaml_load=lambda x:yaml.safe_load(x.read_bytes()))
            a.verify_host_context(ROOT,r,p)
            for mutate in (lambda x:x["lease"].update(run_attempt=2),lambda x:x["lease"].update(workflow_id=a.PREVIOUS_WORKFLOW_ID),
                           lambda x:x.update(previous_failure_sha256="0"*64),lambda x:x.update(automatic_go=True)):
                bad=copy.deepcopy(p);mutate(bad)
                with self.assertRaises(ValueError):a.verify_host_context(ROOT,r,bad)

class Wire(unittest.TestCase):
    def test_metadata_partial_preserved_not_binding(self):
        x=observed();self.assertEqual(receiver.decode_wire(host.canonical(x),0),x)
        self.assertIsNone(x["real_orders_sent"]);self.assertEqual(x["current_binding"],"NO_VERIFICADO")
        for mutate in (lambda v:v.update(real_orders_sent=0),lambda v:v.update(automatic_go=True),
                       lambda v:v["ancestor_mode"].update(ancestor_category="/raw/path"),
                       lambda v:v["disk_metadata"].update(payload_bytes_read=1),lambda v:v.update(raw_secret="x")):
            bad=copy.deepcopy(x);mutate(bad)
            with self.assertRaises(receiver.WireHold):receiver.decode_wire(host.canonical(bad),0)
        with self.assertRaises(receiver.WireHold):receiver.decode_wire(host.canonical(x),2)
        for stage in host.HOST_STAGES:
            h=host.host_hold(stage);self.assertEqual(receiver.decode_wire(host.canonical(h),2),h)

    def test_pinned_stdin_and_fixed_audit_hook(self):
        m=manifest();r=row(m);identity_raw=Path(identity.__file__).read_bytes()
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/"scripts").mkdir()
            for name in (transport.ACTOR,transport.MODE,transport.DISK):
                (root/name).write_bytes((ROOT/name).read_bytes())
            (root/transport.prior.IDENTITY).write_bytes(identity_raw)
            pins={transport.prior.IDENTITY:hashlib.sha256(identity_raw).hexdigest()}
            payload=transport.build_payload(root,pins,r["new_files_sha256"],("123456789","nyc3"))
            compile(payload,"<synthetic-payload>","exec");self.assertLessEqual(len(payload),transport.MAX_STDIN)
            with self.assertRaises(ValueError):transport.build_payload(root,pins,dict(r["new_files_sha256"],**{transport.MODE:"0"*64}),("123456789","nyc3"))
        fd=os.open("/",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:host.readonly_hook("open",(f"/proc/self/fdinfo/{fd}","rb",os.O_RDONLY|os.O_CLOEXEC))
        finally:os.close(fd)
        for path,flags in (("current.json",os.O_RDONLY),("/proc/1/fdinfo/3",os.O_RDONLY),("/etc/passwd",os.O_RDONLY),
                           ("/tmp",os.O_DIRECTORY|os.O_WRONLY),("/tmp",os.O_DIRECTORY)):
            with self.assertRaises(ValueError):host.readonly_hook("open",(path,None,flags))
        for event in ("socket.connect","subprocess.Popen","sqlite3.connect","os.chmod","os.rename"):
            with self.assertRaises(ValueError):host.readonly_hook(event,())

    def test_host_result_through_receiver_after_module_pins(self):
        m=observed()["ancestor_mode"];d=partial_disk()
        g=Mock();mode_mock=Mock();disk_mock=Mock()
        mode_mock.observe_current_ancestor_mode.return_value=m;disk_mock.observe_fixed_disk.return_value=d
        req={"role":host.ROLE,"previous_receipt_sha256":host.PREVIOUS_RECEIPT_SHA,"metadata_id":"123456789",
             "metadata_region":"nyc3","identity_guard":b"x","mode_source":b"x","disk_source":b"x"}
        with patch.object(host,"_module",side_effect=[g,mode_mock,disk_mock]),patch.object(host.sys,"addaudithook") as hook:
            x=host._observe(req)
        g.verify_fixed_account.assert_called_once_with();g.verify.assert_called_once_with("123456789","nyc3")
        hook.assert_called_once_with(host.readonly_hook);self.assertEqual(receiver.decode_wire(host.canonical(x),0),x)

class Launcher(unittest.TestCase):
    def test_admit_refresh_observe_consumes_proof_once(self):
        m=manifest();r=row(m);proof={"synthetic":True};digest=hashlib.sha256(a.canonical(proof)).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/".rc6-ancestor-control";root.mkdir();out=Path(td)/"gh-output"
            env={"RUNNER_TEMP":td,"GITHUB_OUTPUT":str(out),"GITHUB_TOKEN":"synthetic-token","RC6_ANCESTOR_ADMIT_PROOF":digest}
            with patch.object(launcher.Path,"cwd",return_value=root),patch.object(launcher,"row_for",return_value=(m,r)),\
                 patch.object(a,"context",return_value=(root,"a"*40,"b"*40,123)),patch.object(a,"authenticate",return_value=proof),\
                 patch("scripts.rc6_r163_trusted_postrun_byte_audit.GitHubReadOnlyREST"),patch.dict(os.environ,env,clear=True):
                with patch.object(launcher.guard,"ANCESTOR_METADATA_REVISION_SHA256",a.digest_row(r),create=True):
                    self.assertEqual(launcher.main(["admit"]),0);self.assertEqual(out.read_text(),"proof="+digest+"\n")
                    self.assertEqual(launcher.main(["refresh"]),0)
                    os.environ.pop("GITHUB_TOKEN");os.environ.update({k:"synthetic" for k in a.source_contract.HOST_ALIASES})
                    with patch.object(transport,"acquire",return_value=observed()) as invoke:
                        self.assertEqual(launcher.main(["observe"]),0);self.assertEqual(launcher.main(["observe"]),2)
                        invoke.assert_called_once()
                    self.assertFalse((Path(td)/"rc6-ancestor-metadata-private-admission.json").exists())
                    self.assertEqual(json.loads((Path(td)/"rc6-ancestor-metadata.json").read_bytes())["state"],"OBSERVED_METADATA_ONLY")

if __name__=="__main__":unittest.main()
