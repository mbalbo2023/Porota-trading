"""Adversarial actor V2 checks, entirely offhost and without credentials."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
from unittest.mock import Mock

import pytest
from scripts import rc6_ancestor_pre_repair_authority_v2 as a
from scripts import rc6_ancestor_pre_repair_workflow_v2 as launcher
from scripts import rc6_workflow_authority_guard as guard

ROOT=Path(__file__).resolve().parents[1]


def doc_and_row():
    doc=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
    if a.REVISION in doc:
        doc=guard.pre_repair_v2_actor_manifest(doc)
        return doc,doc[a.REVISION]
    pins={p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() if (ROOT/p).is_file() else "a"*64 for p in a.NEW_PATHS}
    row=a.row_fields(pins)
    return {**doc,a.REVISION:row},row


def validated(doc,row):
    return a.validate_row(doc,expected_revision_sha256=a.digest_row(row),managed_stage=True)


def test_exact_base_and_new_actor_row():
    doc,row=doc_and_row()
    assert validated(doc,row)==row
    assert len(doc)==50 and len(row["new_files_sha256"])==15
    assert row["previous_revision_sha256"]==a.PREVIOUS_REVISION_SHA256
    assert row["prior_diagnostic"]["run_id"]==a.failed.RUN
    assert all(row[k] is False for k in a.FALSE_FIELDS)


@pytest.mark.parametrize("name,value",[("one_shot",False),("repair_authority",True),
    ("mutation_authority",0),("prior_diagnostic",{}),("source_stage","PR"),("new_files_sha256",{})])
def test_row_scope_rejected_even_if_rehashed(name,value):
    doc,row=doc_and_row()
    bad={**row,name:value}
    doc[a.REVISION]=bad
    with pytest.raises(a.Hold):
        validated(doc,bad)


def test_prior_rows_and_scope_exact():
    doc,row=doc_and_row()
    for key in set(doc)-{a.REVISION}:
        bad={**doc,key:None}
        with pytest.raises(a.Hold):
            validated(bad,row)
    with pytest.raises(a.Hold):
        validated({**doc,"unauthenticated":{}},row)
    with pytest.raises(a.Hold):
        a.validate_row(doc,expected_revision_sha256=a.digest_row(row),managed_stage=False)


def test_workflow_reviewed_no_inputs_single_host_secret_step():
    cfg=guard._yaml(ROOT/a.WORKFLOW)
    assert a.digest_row(cfg)==a.WORKFLOW_SHA256 and cfg["on"]=={"workflow_dispatch":{}}
    assert cfg["permissions"]=={"contents":"read","actions":"read"}
    assert cfg["concurrency"]=={"group":"rc6-unified-paper-deploy","cancel-in-progress":False}
    assert set(cfg["jobs"])=={"admit","observe"}
    seen=[]
    for name,job in cfg["jobs"].items():
        assert "github.run_attempt == 1" in job["if"] and "github.run_number == 1" in job["if"]
        for step in job["steps"]:
            env=step.get("env",{})
            assert not ("GITHUB_TOKEN" in env and "DO_SSH_KEY" in env)
            if "DO_SSH_KEY" in env:
                assert name=="observe" and " observe" in step["run"]
                seen.append(name)
    assert seen==["observe"]


@pytest.mark.parametrize("run",sorted(a.spent_ids()[0]))
def test_spent_run_context_rejected_before_checkout(monkeypatch,run):
    _,_,source_contract,managed=a._dependencies()
    env={**source_contract.ENV,"GITHUB_WORKFLOW_REF":managed.REPO+"/"+a.WORKFLOW+"@refs/heads/main",
         "GITHUB_JOB":"observe","GITHUB_SHA":"a"*40,"GITHUB_WORKFLOW_SHA":"a"*40,"GITHUB_RUN_ID":str(run)}
    for key,v in env.items():monkeypatch.setenv(key,v)
    monkeypatch.setattr(managed,"_checkout",Mock(side_effect=AssertionError("must not reach checkout")))
    with pytest.raises(a.Hold,match="SPENT_RUN"):
        a.context(ROOT,"observe")


class RestFixture:
    def __init__(self,records,archive=b"fake-archive"):
        self.records=records;self.archive=archive;self.calls=[]
    def get_json(self,path):
        self.calls.append(path);return deepcopy(self.records[path])
    def get_zip(self,artifact):
        self.calls.append(("zip",artifact));return self.archive


def test_full_consumed_workflow_listing_is_required_and_reobserved(monkeypatch):
    _,_,_,managed=a._dependencies()
    p=a.failed;prefix=managed.PREFIX+f"/actions/runs/{p.RUN}"
    listing=managed.PREFIX+f"/actions/workflows/{p.WORKFLOW}/runs?per_page=100"
    commit=managed.PREFIX+"/git/commits/"+a.BASE_SOURCE
    identity={"id":p.RUN,"workflow_id":p.WORKFLOW,"run_number":1,"run_attempt":1,
              "event":"workflow_dispatch","status":"completed","conclusion":"failure",
              "name":p.NAME,"path":p.PATH,"head_sha":p.SOURCE,"head_branch":"main",**p.TIMES,
              "actor":p.ACTOR,"triggering_actor":p.ACTOR,"repository":{"id":p.REPO},"head_repository":{"id":p.REPO}}
    records={commit:{"sha":a.BASE_SOURCE,"tree":{"sha":a.BASE_TREE}},prefix:identity,
             prefix+"/attempts/1":identity,prefix+"/attempts/1/jobs?per_page=100":{"total_count":2,"jobs":p.EXPECTED_JOBS},
             prefix+"/artifacts?per_page=100":{},listing:{"total_count":1,"workflow_runs":[identity]}}
    # Archive and artifact byte checks are covered by pure predecessor tests;
    # use real listing, run, step and capture/re-observe checks here.
    monkeypatch.setattr(managed,"_workflow",lambda *args:p.WORKFLOW)
    monkeypatch.setattr(p,"archive",Mock(return_value=b"synthetic"))
    monkeypatch.setattr(p,"artifact",Mock())
    rest=RestFixture(records)
    value,raw=a.authenticate_failed(rest,ROOT)
    assert value["state"]=="OFFLINE_EXACT_HOLD_NOT_AUTHORITY" and raw==rest.archive
    assert rest.calls.count(listing)==2 and rest.calls.count(("zip",a.host.FAILED_ARTIFACT))==1
    for bad in ({"total_count":0,"workflow_runs":[]},{"total_count":True,"workflow_runs":[identity]},
                {"total_count":2,"workflow_runs":[identity,identity]}):
        rest=RestFixture({**records,listing:bad})
        with pytest.raises(p.Hold,match="FULL_WORKFLOW_LIST_REQUIRED"):
            a.authenticate_failed(rest,ROOT)
    class Drift(RestFixture):
        def get_json(self,path):
            if path==listing and path in self.calls:return {"total_count":0,"workflow_runs":[]}
            return super().get_json(path)
    with pytest.raises(ValueError,match="REST_DRIFT"):
        a.authenticate_failed(Drift(records),ROOT)


def lease_fixture():
    _,_,_,managed=a._dependencies()
    source,tree,run,wid="c"*40,"d"*40,9876543210,987654321
    now="2026-12-31T00:50:00Z"
    owner={"id":managed.OWNER_ID,"login":managed.OWNER}
    repo={"id":managed.REPO_ID,"full_name":managed.REPO}
    identity={"id":run,"workflow_id":wid,"run_number":1,"run_attempt":1,"head_sha":source,
        "head_branch":"main","event":"workflow_dispatch","name":a.NAME,"path":a.WORKFLOW,
        "repository":repo,"head_repository":repo,"actor":owner,"triggering_actor":owner,
        "status":"in_progress","conclusion":None,"created_at":now,"run_started_at":now}
    listing=managed.PREFIX+f"/actions/workflows/{wid}/runs?per_page=100"
    prefix=managed.PREFIX+f"/actions/runs/{run}"
    records={prefix:identity,prefix+"/attempts/1":identity,listing:{"total_count":1,"workflow_runs":[identity]}}
    lease={"workflow_id":wid,"run_id":run,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,
        "created_at":now,"run_started_at":now,"attempt_created_at":now,"attempt_run_started_at":now}
    return managed,identity,listing,records,lease


def test_lease_requires_full_listing_and_exact_identity(monkeypatch):
    managed,identity,listing,records,lease=lease_fixture()
    monkeypatch.setattr(managed,"_main",Mock())
    monkeypatch.setattr(managed,"_workflow",lambda *args:lease["workflow_id"])
    args=(ROOT,lease["source_sha"],lease["source_tree"],lease["run_id"])
    rest=RestFixture(records)
    assert a.observe_lease(rest,*args)==lease
    assert rest.calls.count(listing)==2
    for bad in ({"total_count":True,"workflow_runs":[identity]},{"total_count":2,"workflow_runs":[identity,identity]},
                {"total_count":1,"workflow_runs":[{**identity,"run_number":2}]}):
        with pytest.raises(ValueError):
            a.observe_lease(RestFixture({**records,listing:bad}),*args)
    monkeypatch.setattr(managed,"_workflow",lambda *args:a.failed.WORKFLOW)
    with pytest.raises(a.Hold,match="SPENT"):
        a.observe_lease(rest,*args)


def test_host_proof_is_bound_to_current_exact_lease_and_no_token(monkeypatch):
    _,_,_,_,lease=lease_fixture()
    _,row=doc_and_row()
    proof={"schema":a.PROOF_SCHEMA,"lease":lease,"prior_sha256":a.digest_row(a.PRIOR),
           "authority_revision_sha256":a.digest_row(row),"original_binding_sha256":a.ORIGINAL_BINDING_SHA,
           **{k:False for k in a.FALSE_FIELDS}}
    monkeypatch.delenv("GITHUB_TOKEN",raising=False)
    monkeypatch.setattr(a,"context",lambda *args:(ROOT,lease["source_sha"],lease["source_tree"],lease["run_id"]))
    a.verify_host_context(ROOT,row,proof)
    for bad in ({**proof,"original_binding_sha256":"a"*64},{**proof,"repair_authority":True},
                {**proof,"lease":{**lease,"workflow_id":a.failed.WORKFLOW}},
                {**proof,"lease":{**lease,"run_number":2}},{**proof,"lease":{**lease,"run_attempt":True}}):
        with pytest.raises(a.Hold):
            a.verify_host_context(ROOT,row,bad)
    monkeypatch.setenv("GITHUB_TOKEN","synthetic-not-credential")
    with pytest.raises(a.Hold,match="PROOF"):
        a.verify_host_context(ROOT,row,proof)


def test_proof_rejects_early_credentials_and_lease_drift(monkeypatch):
    doc,row=doc_and_row()
    _,_,_,_,lease=lease_fixture()
    v1,_,contract,_=a._dependencies()
    for k,v in contract.HOST_ALIASES.items():
        monkeypatch.delenv(k,raising=False);monkeypatch.delenv(v,raising=False)
    monkeypatch.setattr(a,"context",lambda *args:(ROOT,lease["source_sha"],lease["source_tree"],lease["run_id"]))
    monkeypatch.setattr(a,"verify_sources",Mock())
    f=Mock(return_value=({"state":"HOLD"},b"failed"));monkeypatch.setattr(a,"authenticate_failed",f)
    p=Mock(return_value=({"state":"NOT_AUTHORITY"},b"ancestor"));monkeypatch.setattr(v1,"authenticate_predecessor",p)
    binding={"synthetic":True}
    monkeypatch.setattr(a,"ORIGINAL_BINDING_SHA",a.digest_row(binding))
    monkeypatch.setattr(v1,"authenticate_original",Mock(return_value=(binding,b"original")))
    observe=Mock(side_effect=[lease,lease]);monkeypatch.setattr(a,"observe_lease",observe)
    args=dict(client=object(),control_repository=ROOT,manifest=doc,expected_revision_sha256=a.digest_row(row),
              phase="admit",yaml_load=guard._yaml)
    proof,ancestor,original,failed=a.authenticate(**args)
    assert proof["lease"]==lease and (ancestor,original,failed)==(b"ancestor",b"original",b"failed")
    assert f.call_count==p.call_count==observe.call_count==2
    monkeypatch.setattr(a,"observe_lease",Mock(side_effect=[lease,{**lease,"run_id":1}]))
    with pytest.raises(a.Hold,match="LEASE_DRIFT"):
        a.authenticate(**args)
    monkeypatch.setenv(next(iter(contract.HOST_ALIASES)),"synthetic-only")
    with pytest.raises(a.Hold,match="EARLY_CREDENTIAL"):
        a.authenticate(**args)


def test_packet_requires_all_archives_and_exact_original_digest(monkeypatch):
    digest=a.digest_row({"synthetic":True})
    proof={"original_binding_sha256":digest}
    data=launcher.packet(proof,b"a",b"b",b"c")
    ext=Mock(return_value=(b"x",b"y",b"z",{"synthetic":True}))
    monkeypatch.setattr(a,"extract_raw",ext)
    assert launcher.unpack(data)==(proof,b"x",b"y",b"z")
    ext.assert_called_once_with(b"a",b"b",b"c")
    for bad in ({**data,"unknown":False},{**data,"failed_zip":"bad!"},
                {**data,"proof":{"original_binding_sha256":"0"*64}}):
        with pytest.raises(ValueError):
            launcher.unpack(bad)


def fake_argv():
    return ("/usr/bin/ssh",*a.ssh.SSH_FLAGS,"-i","/tmp/rc6-audit-ssh-test/key","-o",
            "UserKnownHostsFile=/tmp/rc6-audit-ssh-test/known_hosts","--","porotaadmin@example.invalid",
            shlex.join(a.ssh.REMOTE_COMMAND))


@pytest.mark.parametrize("rc",[0,2])
def test_bounded_exchange_handles_remote_success_and_typed_hold_without_network(rc):
    child=[]
    def fake_spawn(argv,**kw):
        assert argv==fake_argv() and kw["start_new_session"] is True and kw["stderr"]==subprocess.DEVNULL
        assert kw["env"]=={"PATH":"/usr/bin:/bin","LC_ALL":"C"}
        process=subprocess.Popen([sys.executable,"-c",f"import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write(data); sys.exit({rc})"],**kw)
        child.append(process);return process
    assert a._bounded_exchange(fake_argv(),b"synthetic",_popen=fake_spawn)==(rc,b"synthetic")
    assert child[0].returncode==rc


@pytest.mark.parametrize("script,stage",[("import sys;sys.stdin.buffer.read();sys.stdout.buffer.write(b'x'*5000)","TRANSPORT_SSH_STDOUT_BOUND"),
    ("import time;time.sleep(10)","TRANSPORT_SSH_TIMEOUT"),("import sys;sys.stdin.buffer.read();sys.exit(9)","TRANSPORT_REMOTE_EXIT")])
def test_bounded_exchange_reaps_owned_child_on_error(monkeypatch,script,stage):
    child=[]
    monkeypatch.setattr(a.ssh,"LOCAL_TIMEOUT",0.4)
    def fake_spawn(argv,**kw):
        process=subprocess.Popen([sys.executable,"-c",script],**kw)
        child.append(process);return process
    start=time.monotonic()
    with pytest.raises(a.transport.TransportHold) as exc:
        a._bounded_exchange(fake_argv(),b"x",_popen=fake_spawn)
    assert exc.value.stage==stage and time.monotonic()-start<3
    assert child[0].returncode is not None and child[0].stdin.closed and child[0].stdout.closed


def test_invalid_command_does_not_spawn():
    never=Mock(side_effect=AssertionError("must not spawn"))
    with pytest.raises(a.transport.TransportHold) as exc:
        a._bounded_exchange((*fake_argv()[:-1],"invalid"),b"x",_popen=never)
    assert exc.value.stage=="TRANSPORT_SSH_COMMAND"
    never.assert_not_called()


def test_authenticate_and_acquire_reject_spoofed_caller_before_rest_or_transport(monkeypatch):
    doc,row=doc_and_row()
    never=Mock(side_effect=AssertionError("never reach runner context, REST or SSH"))
    monkeypatch.setattr(a,"context",never)
    monkeypatch.setattr(a,"observe_lease",never)
    monkeypatch.setattr(a,"verify_host_context",never)
    monkeypatch.setattr(a.transport,"build_payload",never)
    fake=deepcopy(row)
    fake["new_files_sha256"][a.WORKFLOW]="1"*64
    fake_doc={**doc,a.REVISION:fake}
    # A self-consistent caller-supplied row/hash is not the pinned disk row.
    assert a.validate_row(fake_doc,expected_revision_sha256=a.digest_row(fake),managed_stage=True)==fake
    with pytest.raises(a.Hold,match="MANIFEST_DRIFT"):
        a.authenticate(client=never,control_repository=ROOT,manifest=fake_doc,
            expected_revision_sha256=a.digest_row(fake),phase="admit",yaml_load=guard._yaml)
    with pytest.raises(a.Hold,match="AUTHORITY_PIN"):
        a.authenticate(client=never,control_repository=ROOT,manifest=doc,
            expected_revision_sha256=a.digest_row(fake),phase="admit",yaml_load=guard._yaml)
    with pytest.raises(a.Hold,match="AUTHORITY_REQUIRED"):
        a.acquire(control_repository=ROOT,manifest=doc,row=fake,env={},proof={},
            ancestor_raw=b"",runtime_raw=b"",failed_raw=b"",canonical_sources={})
    never.assert_not_called()
