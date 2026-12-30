"""Exact source contracts, synthetic namespace/REST/lease, no host or network."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from scripts import rc6_fci_promote6_namespace_authority as a
from scripts import rc6_fci_promote6_namespace_admission as admission
from scripts import rc6_fci_promote6_namespace_host as host
from scripts import rc6_fci_promote6_namespace_receiver as receiver
from scripts import rc6_fci_promote6_namespace_transport as transport
from scripts import rc6_fci_promote6_installed_source_stage as installer
from scripts import rc6_fci_namespace_probe as probe

ROOT=Path(__file__).resolve().parents[1]
def manifest():return json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
BROAD_PIN="9aa4b406e9b069150c9615f6f34a1ddaf75ad51e6587747dc84a41efd2ae0979"
V2_PIN="085e723c05967d43f862a2ddb6eb8a32881a32526f68804e147fb8e3566d048a"
def validate(m,pin=None):
    return a.validate_row(m,expected_revision_sha256=pin or a.digest_row(m[a.REVISION]),
          expected_broad_revision_sha256=BROAD_PIN,expected_v2_revision_sha256=V2_PIN,managed_stage=True)

def success():
    fixed={"schema":probe.SCHEMA,"state":"OBSERVED_METADATA_ONLY","collector_root_effective":"FORCED_CANONICAL",
           "effective_fci_failure_cause":"NO_VERIFICADO","content_reads":0,"content_hashes":0,"writes":0,"provider_calls":0,
           "refresh_authority":False,"archive_authority":False,"deletion_authority":False,
           "runtime_authority":False,"server_enforced_read_only":False,"automatic_go":False}
    names=(*probe.FILES,*probe.LEGACY_FILES)
    files={n:{"present":False,"kind":"MISSING","single_link":None,"owner_matches":None} for n in names}
    size={n:{"present":False,"logical_bytes":None,"allocated_bytes":None,"same_device_as_root":None} for n in names}
    file=probe.LEGACY_FILES[0];files[file]={"present":True,"kind":"REGULAR","single_link":True,"owner_matches":True}
    size[file]={"present":True,"logical_bytes":123,"allocated_bytes":4096,"same_device_as_root":True}
    fixed.update(files=files,legacy_env_present={n:False for n in probe.LEGACY_ENV},
        observer_root_config="DEFAULT",observer_cache_config="CANONICAL",
        possible_writer_root_blockers=["IOL_OBSERVATION_CUSTODY_REQUIRED"])
    disk={"device":64769,"block_unit_bytes":4096,"total_bytes":4096*10000,"free_bytes":4096*100,
          "available_bytes":4096*90,"total_inodes":100000,"free_inodes":90000,"available_inodes":90000}
    cut={"application_root":disk,"writer_root":disk.copy()}
    return {"schema":host.SUCCESS_SCHEMA,"role":host.ROLE,**host.ORIGINAL,
            "current_binding":"OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE","real_orders_sent":0,
            "historical_integral_audit":"BLOQUEADO","window_start":"2026-12-30T21:40:00Z",
            "window_end":"2026-12-30T21:40:01.123456Z","canonical_data_bind_verified":True,
            "disk_metadata":{"before":copy.deepcopy(cut),"after":copy.deepcopy(cut)},
            "fci_namespace":fixed,"file_metadata":size}

class TestWire(unittest.TestCase):
    def test_valid_receipt_and_distinct_disk_available(self):
        x=success()
        x["disk_metadata"]["after"]["writer_root"]["available_bytes"]=4096*89
        self.assertEqual(receiver.decode_wire(receiver.canonical(x),0),x)
    def test_holds(self):
        for stage in host.HOST_STAGES:
            sub="CURRENT_READ_MODE" if stage in ("INSTALLED_SOURCE","SOURCE_REVERIFY") else None
            x=host.host_hold(stage,sub)
            self.assertEqual(receiver.decode_wire(receiver.canonical(x),2),x)
            with self.assertRaises(receiver.WireHold):receiver.decode_wire(receiver.canonical(x),0)
    def test_unknown_substage(self):
        x=host.host_hold("INSTALLED_SOURCE","UNKNOWN")
        with self.assertRaises(receiver.WireHold):receiver.decode_wire(receiver.canonical(x),2)
    def test_extra_substage_wrong_stage(self):
        x=host.host_hold("REQUEST");x["installed_substage"]="CURRENT_READ_MODE"
        with self.assertRaises(receiver.WireHold):receiver.decode_wire(receiver.canonical(x),2)
    def test_mutations(self):
        n=probe.LEGACY_FILES[0]
        for mutate in (
            lambda x:x.update(role=a.broad.ROLE),
            lambda x:x.update(original_promotion_run_id=a.PREVIOUS_RUN),
            lambda x:x.update(real_orders_sent=False),
            lambda x:x.update(current_binding="NO_VERIFICADO"),
            lambda x:x.update(canonical_data_bind_verified=False),
            lambda x:x.update(window_end="2026-12-30T21:43:00Z"),
            lambda x:x.update(window_end="2026-12-30T21:40:01+00:00"),
            lambda x:x["fci_namespace"].update(content_reads=1),
            lambda x:x["fci_namespace"].update(provider_calls=1),
            lambda x:x["fci_namespace"].update(archive_authority=True),
            lambda x:x["fci_namespace"].update(possible_writer_root_blockers=[]),
            lambda x:x["file_metadata"][n].update(allocated_bytes=11),
            lambda x:x["file_metadata"][n].update(logical_bytes=True),
            lambda x:x["file_metadata"][n].update(present=False),
            lambda x:x["disk_metadata"]["before"]["writer_root"].update(available_bytes=99999999999),
            lambda x:x["disk_metadata"]["before"]["application_root"].update(device=1),
            lambda x:x["disk_metadata"]["before"]["writer_root"].update(free_inodes=100001),
            lambda x:x.update(raw_env="must-not-serialize"),
        ):
            x=success();mutate(x)
            with self.subTest(mutation=mutate),self.assertRaises(receiver.WireHold):
                receiver.decode_wire(receiver.canonical(x),0)
    def test_bad_raw(self):
        for raw in (b'{"schema":"x","schema":"y"}',b'{"x":NaN}',b' ',b'{}',b'x'*16385,receiver.canonical(success())+b"\n"):
            with self.assertRaises(receiver.WireHold):receiver.decode_wire(raw,0)
    def test_hold_exit_cannot_be_success(self):
        with self.assertRaises(receiver.WireHold):receiver.decode_wire(receiver.canonical(success()),2)

class TestActor(unittest.TestCase):
    def test_fixed_directories_no_payload_read(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);market=root/"data"/"market";market.mkdir(parents=True)
            (market/probe.LEGACY_FILES[0]).write_bytes(b"synthetic")
            (market/probe.FILES[1]).symlink_to("never-follow")
            paths=Mock(FILES=probe.FILES,LEGACY_FILES=probe.LEGACY_FILES,LEGACY_ENV=probe.LEGACY_ENV,
                         HOST_ROOT=market,CONTAINER_ROOT=probe.CONTAINER_ROOT,ROOT_ENV=probe.ROOT_ENV,CACHE_ENV=probe.CACHE_ENV)
            item={"Config":{"Env":[]}}
            with patch.object(host,"ROOT",root),patch.object(probe,"ROOT",market):
                with patch("builtins.open",side_effect=AssertionError("must not read contents")):
                    n,rows,_=host.capture_fci_namespace(probe,paths,1000,item)
                    disk=host.capture_disk_metadata(probe)
            self.assertEqual(n["content_reads"],0)
            self.assertEqual(rows[probe.LEGACY_FILES[0]]["logical_bytes"],9)
            self.assertEqual(n["files"][probe.FILES[1]]["kind"],"SYMLINK")
            self.assertEqual(set(disk),{"application_root","writer_root"})
            self.assertEqual(disk["application_root"]["device"],disk["writer_root"]["device"])
    def test_no_general_docker(self):
        with patch.object(host,"_SOCKET","unix:///fixed"),patch.object(host,"_EXPECTED_ROLES",{"observer":"o","dashboard":"d"}),patch.object(host,"_PAUSE_PROBE","exact"):
            base=('/usr/bin/docker','--host','unix:///fixed')
            self.assertTrue(host.exact_docker_argv(base+('container','inspect','o')))
            self.assertTrue(host.exact_docker_argv(base+('container','exec','o','/usr/bin/timeout','--signal=TERM','--kill-after=2s','12s','python','-B','-c','exact')))
            for suffix in (('container','inspect','other'),('system','df'),('volume','rm','x'),('container','exec','o','sh'),('container','restart','o')):
                self.assertFalse(host.exact_docker_argv(base+suffix))
    def test_installed_substage_no_raw_exception(self):
        with patch.object(installer,"installed_sources",side_effect=installer.InstalledHold("MODULE_READ_UID")):
            with self.assertRaises(host.Hold):host.check_installed(installer,Path('/fictional'),{"release_manifest_sha256":"x"})
            self.assertEqual(host._INSTALLED_SUBSTAGE,"MODULE_READ_UID")
    def test_wrong_binding_digest_denied_before_host_identity(self):
        req={k:None for k in ('expected','metadata_id','metadata_region','stage_source','identity_guard','devnull_source','probe_source','diagnostic_role')}
        req['diagnostic_role']=host.ROLE;req['expected']={}
        with self.assertRaises(host.Hold):host._observe(req)
        self.assertEqual(host._STAGE,'REQUEST')

class TestAuthority(unittest.TestCase):
    def test_row_and_source_pins(self):
        m=manifest();r=validate(m)
        import yaml
        a.verify_sources(ROOT,m,r,yaml_load=lambda p:yaml.safe_load(p.read_bytes()))
        self.assertEqual(set(r["new_files_sha256"]),a.NEW_PATHS)
        self.assertEqual(r["expected_pause_sha256"],a.PAUSE_SHA)
        self.assertEqual(r["original"]["expected_binding_sha256"],host.EXPECTED_BINDING_SHA256)
    def test_source_scope_and_predecessor_rows(self):
        for mutate in (
            lambda m:m[a.REVISION].update(role="GO"),
            lambda m:m[a.REVISION].update(one_shot=False),
            lambda m:m[a.REVISION].update(first_attempt_only=1),
            lambda m:m[a.REVISION].update(scope=a.SCOPE+["DELETE"]),
            lambda m:m[a.REVISION]["original"].update(promotion_run_attempt=2),
            lambda m:m[a.REVISION]["prior_failed_diagnostic"].update(stage="REQUEST"),
            lambda m:m[a.REVISION]["new_files_sha256"].pop(a.WORKFLOW),
            lambda m:m[a.broad.REVISION].update(one_shot=False),
            lambda m:m[a.REVISION].update(expected_pause_sha256="a"*64),
        ):
            m=manifest();mutate(m)
            with self.assertRaises(a.Hold):validate(m)
        for field in a.FALSE_FIELDS:
            m=manifest();m[a.REVISION][field]=True
            with self.assertRaises(a.Hold):validate(m)
    def test_workflow_enforces_lease_and_no_early_credentials(self):
        w=a.expected_workflow()
        self.assertEqual(w["on"],{"workflow_dispatch":{}})
        self.assertEqual(w["concurrency"],{"group":"rc6-unified-paper-deploy","cancel-in-progress":False})
        ad,ob=w['jobs']['admit'],w['jobs']['observe']
        self.assertIn("github.run_number == 1",ad['if'])
        for job in (ad,ob):
            self.assertIn("github.run_attempt == 1",job['if']);self.assertIn("github.ref_protected == true",job['if'])
            self.assertEqual(job['steps'][1]['with']['ref'],a.BASE_SOURCE)
        self.assertEqual(ad['steps'][-2]['env'],{"GITHUB_TOKEN":"${{ github.token }}"})
        self.assertEqual(set(ob['steps'][-2]['env']),set(a.first.HOST_ALIASES))
    def test_lease_roundtrip_and_replay(self):
        source,tree,run,wid="a"*40,"b"*40,123,456
        row={"id":run,"workflow_id":wid,"run_number":1,"run_attempt":1,"head_sha":source,
             "head_branch":"main","event":"workflow_dispatch","name":a.NAME,"path":a.WORKFLOW,
             "repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
             "head_repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
             "actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
             "triggering_actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
             "status":"in_progress","conclusion":None,"created_at":"2026-12-30T21:40:00.1Z","run_started_at":"2026-12-30T21:40:00.123456Z"}
        ident=a._identity(row,source=source,workflow_id=wid,run_id=run)
        self.assertEqual(ident['created_at'],"2026-12-30T21:40:00.1Z")
        for key,value in (("run_attempt",2),("run_number",True),("path",a.broad.WORKFLOW),("name",a.broad.NAME),("status","completed"),
                          ("created_at","2026-12-30T21:40:00+00:00")):
            with self.assertRaises(ValueError):a._identity(dict(row,**{key:value}),source=source,workflow_id=wid,run_id=run)
        expected={"synthetic":True};m=manifest();r=validate(m);d=a.digest_row(expected)
        proof={"schema":"rc6.fci-promote6-exact-one-shot-proof.v1","lease":{"workflow_id":wid,"run_id":run,"run_attempt":1,"run_number":1,
            "source_sha":source,"source_tree":tree,**ident,"attempt_created_at":"2026-12-30T21:40:01Z",
            "attempt_run_started_at":ident["run_started_at"]},"prior_failed_diagnostic_sha256":a.digest_row(a.PREVIOUS_FAILURE),
            "authority_revision_sha256":a.digest_row(r),"expected_sha256":d,"mutation_authority":False,"automatic_go":False,"integral_audit_authority":False}
        with patch.object(a,"context",return_value=(ROOT,source,tree,run)),patch.object(host,"EXPECTED_BINDING_SHA256",d),patch.dict("os.environ",{},clear=True):
            a.verify_host_context(ROOT,r,expected,proof)
            for mutate in (lambda p:p["lease"].update(run_attempt=2),lambda p:p["lease"].update(workflow_id=a.PREVIOUS_WORKFLOW_ID),
                           lambda p:p["lease"].update(attempt_created_at="2026-12-30T21:40:06Z"),
                           lambda p:p["lease"].update(attempt_created_at="2026-12-30T21:40:00Z"),
                           lambda p:p["lease"].update(attempt_run_started_at="2026-12-30T21:40:01Z"),
                           lambda p:p["lease"].pop("attempt_created_at"),
                           lambda p:p.update(automatic_go=True),lambda p:p.update(expected_sha256="0"*64)):
                bad=copy.deepcopy(proof);mutate(bad)
                with self.assertRaises(ValueError):a.verify_host_context(ROOT,r,expected,bad)
    def test_observe_lease_separate_run_list_attempt_and_drift(self):
        source,tree,run,wid="a"*40,"b"*40,123,456
        row={"id":run,"workflow_id":wid,"run_number":1,"run_attempt":1,"head_sha":source,
             "head_branch":"main","event":"workflow_dispatch","name":a.NAME,"path":a.WORKFLOW,
             "repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
             "head_repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
             "actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
             "triggering_actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},"status":"in_progress","conclusion":None,
             "created_at":"2026-12-30T21:40:00Z","run_started_at":"2026-12-30T21:40:00Z"}
        attempt=dict(row,created_at="2026-12-30T21:40:01Z")
        def observe(*,run_row=row,attempt_row=attempt,list_row=row,changed_endpoint=None,change=None,changed_at=2):
            counts={}
            def get(path):
                endpoint="attempt" if "/attempts/1" in path else "list" if "/workflows/" in path else "run"
                counts[endpoint]=counts.get(endpoint,0)+1
                r=copy.deepcopy({"run":run_row,"attempt":attempt_row,"list":list_row}[endpoint])
                if endpoint==changed_endpoint and counts[endpoint]>=changed_at:r.update(change)
                return {"total_count":1,"workflow_runs":[r]} if endpoint=="list" else r
            client=Mock();client.get_json.side_effect=get
            with patch.object(a.managed,"_main"),patch.object(a.managed,"_workflow",return_value=wid):
                return a.observe_lease(client,ROOT,source,tree,run),counts
        result,counts=observe()
        self.assertEqual(result["created_at"],row["created_at"])
        self.assertEqual(result["attempt_created_at"],attempt["created_at"])
        self.assertEqual(result["attempt_run_started_at"],row["run_started_at"])
        self.assertEqual(counts,{"run":3,"attempt":3,"list":2})
        # The list is the exact run endpoint identity, not the attempt row.
        for kwargs in (
            {"list_row":attempt},
            {"run_row":dict(row,created_at="2026-12-30T21:40:01Z"),"list_row":dict(row,created_at="2026-12-30T21:40:01Z")},
            {"attempt_row":dict(attempt,created_at="2026-12-30T21:39:59Z")},
            {"attempt_row":dict(attempt,created_at="2026-12-30T21:40:06Z")},
            {"attempt_row":dict(attempt,run_started_at="2026-12-30T21:40:01Z")},
            {"attempt_row":dict(attempt,run_attempt=2)},
            {"attempt_row":dict(attempt,run_number=2)},
            {"attempt_row":dict(attempt,id=124)},
            {"attempt_row":dict(attempt,workflow_id=457)},
            {"attempt_row":dict(attempt,actor={"login":a.managed.OWNER,"id":0})},
            {"attempt_row":dict(attempt,triggering_actor={"login":"wrong","id":a.managed.OWNER_ID})},
        ):
            with self.subTest(rejected=kwargs),self.assertRaises(ValueError):observe(**kwargs)
        # Independently reobserved endpoints retain immutable timestamps and identity.
        for endpoint in ("run","attempt","list"):
            for change in ({"created_at":"2026-12-30T21:40:02Z"},{"run_started_at":"2026-12-30T21:40:01Z"},
                           {"run_number":2},{"actor":{"login":"wrong","id":0}}):
                with self.subTest(endpoint=endpoint,change=change),self.assertRaises(ValueError):
                    observe(changed_endpoint=endpoint,change=change)
        for endpoint in ("run","attempt"):
            for change in ({"created_at":"2026-12-30T21:40:02Z"},{"run_number":2},{"run_attempt":2},{"actor":{"login":"wrong","id":0}}):
                with self.subTest(endpoint=endpoint,change=change),self.assertRaises(ValueError):
                    observe(changed_endpoint=endpoint,change=change,changed_at=3)
    def test_promote6_exact_observed_timestamp_skew_only(self):
        run={"run_number":6,"created_at":"2026-12-30T19:28:25Z","run_started_at":"2026-12-30T19:28:25Z","updated_at":"2026-12-30T19:43:50Z"}
        attempt=dict(run,created_at="2026-12-30T19:28:26Z")
        start,end=admission._failed_run_window(run,attempt)
        self.assertLess(start,end)
        for mutate in ({"created_at":run["created_at"]},{"created_at":"2026-12-30T19:28:27Z"},
                       {"run_number":True},{"run_started_at":"2026-12-30T19:28:25+00:00"},
                       {"updated_at":"2026-12-30T19:43:51Z"}):
            with self.assertRaises(admission.Hold):admission._failed_run_window(run,dict(attempt,**mutate))
    def test_wrong_archives_never_parsed(self):
        for x in (b'PK',b'X'*635):
            with self.assertRaises(ValueError):a.prior_archive(x)
        for x in (b'PK',b'X'*18095):
            with self.assertRaises(ValueError):admission.archive(x)
    def test_build_exact_payload_and_reject_unscoped_inputs(self):
        m=manifest();r=validate(m)
        old=m[a.first.REVISION]['files_sha256'];prev=m[a.v2.REVISION]['new_files_sha256']
        expected={"synthetic":True}
        with patch.object(host,"EXPECTED_BINDING_SHA256",a.digest_row(expected)):
            b=transport.build_payload(ROOT,old,prev,r["new_files_sha256"],expected,('123456789','nyc3'))
            self.assertLessEqual(len(b),transport.MAX_STDIN);compile(b,"<offline>","exec")
            with self.assertRaises(transport.TransportHold):
                transport.build_payload(ROOT,old,prev,r["new_files_sha256"],{"synthetic":False},('123456789','nyc3'))
            bad=dict(r["new_files_sha256"]);bad[transport.STAGE]="0"*64
            with self.assertRaises(ValueError):
                transport.build_payload(ROOT,old,prev,bad,expected,('123456789','nyc3'))

if __name__=="__main__":unittest.main()
