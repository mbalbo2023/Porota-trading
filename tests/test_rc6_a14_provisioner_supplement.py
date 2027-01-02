"""Pure negative and format diagnostics. No sealed official or host evidence."""
import base64
from copy import deepcopy
import hashlib
import io
from pathlib import Path
from xml.etree import ElementTree as ET
import zipfile

import pytest

from scripts import rc6_a14_provisioner_supplement as supplement
from scripts import rc6_a14_phase_capture_plugin as phase

CTX = supplement.checked_context("a"*40, "b"*40, "c"*40, "pull_request",
                                  supplement.JOB, 123, 1)


def synthetic_capture():
    events = []
    for node in supplement.NODES:
        events.append({"kind":"start","nodeid":node})
        for event_phase in phase.PHASES:
            if event_phase == "call" and node == supplement.SUBTEST_NODE:
                for ordinal, ctx in enumerate(supplement.CONTEXTS, 1):
                    events.append({"kind":"subtest","nodeid":node,"phase":"call","outcome":"passed",
                                   "xfail":False,"ordinal":ordinal,"context_sha256":ctx})
            events.append({"kind":"parent","nodeid":node,"phase":event_phase,
                           "outcome":"passed","xfail":False})
        events.append({"kind":"finish","nodeid":node})
    return {"schema":"rc6.a14.private-native-phase-capture.v1",
            "pytest_version":"9.1.1","collected":list(supplement.NODES),
            "selected":list(supplement.NODES),"events":events,
            "deselected":0,"collect_errors":0,"unexpected_reports":0,"exit_code":0}


def synthetic_junit():
    suite = ET.Element("testsuite",tests="20",errors="0",failures="0",skipped="0")
    for cls, names in supplement.NODE_NAMES.items():
        for name in names:
            ET.SubElement(suite,"testcase",classname=supplement.MODULE[:-3].replace("/",".")+"."+cls,
                          name=name)
    return ET.tostring(suite)


def test_exact_roster_phase_subtests_and_junit_shape_are_not_authority():
    proof = supplement.reduce_observation(phase.canonical(synthetic_capture()), synthetic_junit(), 0)
    assert len(proof["nodes"]) == 14
    assert proof["node_census_sha256"] == supplement.CENSUS_SHA256
    assert sum(len(r["phases"]) for r in proof["nodes"]) == 42
    assert sum(len(r["subtests"]) for r in proof["nodes"]) == 6
    assert next(r for r in proof["nodes"] if r["node_sha256"] == supplement.OLD_NODE_SHA256)["base"] == supplement.OLD_NODE
    observation = supplement.make_observation(CTX,proof)
    assert observation["route_admission"] is observation["automatic_go"] is observation["release_authority"] is False
    assert observation["runtime"] == "NO_VERIFICADO"
    raw = phase.canonical(observation) + b"\n"
    assert supplement.validate_observation(raw,CTX)==observation
    # Positive synthetic parsing is never an official seal, mapping or release.
    with pytest.raises(supplement.Hold):
        supplement.verify_sealed_archive(raw)


@pytest.mark.parametrize("defect",("omit_node","deselected","duplicate_phase","omit_setup","skip",
                                  "xfail","missing_subtest","forged_context","wrong_subtest_node",
                                  "duplicate_ordinal","wrong_pytest","unexpected_reports",
                                  "collect_error","nonzero_exit"))
def test_capture_counterexamples_fail_closed(defect):
    c = synthetic_capture()
    events = c["events"]
    parent = next(i for i,r in enumerate(events) if r["kind"]=="parent")
    sub = next(i for i,r in enumerate(events) if r["kind"]=="subtest")
    exit_code=0
    if defect=="omit_node":
        c["collected"].pop()
    elif defect=="deselected":
        c["deselected"]=1
    elif defect=="duplicate_phase":
        events.insert(parent,deepcopy(events[parent]))
    elif defect=="omit_setup":
        events.pop(parent)
    elif defect=="skip":
        events[parent]["outcome"]="skipped"
    elif defect=="xfail":
        events[parent]["xfail"]=True
    elif defect=="missing_subtest":
        events.pop(sub+5)
    elif defect=="forged_context":
        events[sub]["context_sha256"]="f"*64
    elif defect=="wrong_subtest_node":
        events[sub]["nodeid"]=supplement.OLD_NODE
    elif defect=="duplicate_ordinal":
        events[sub+1]["ordinal"]=1
    elif defect=="wrong_pytest":
        c["pytest_version"]="8.4.2"
    elif defect=="unexpected_reports":
        c["unexpected_reports"]=1
    elif defect=="collect_error":
        c["collect_errors"]=1
    else:
        exit_code=1
    with pytest.raises(supplement.Hold):
        supplement.reduce_observation(phase.canonical(c),synthetic_junit(),exit_code)


@pytest.mark.parametrize("defect",("duplicate_parent","foreign_parent","skip","wrong_count","entity"))
def test_exact_junit_identities_and_totals(defect):
    c=phase.canonical(synthetic_capture())
    suite=ET.fromstring(synthetic_junit())
    if defect=="duplicate_parent":
        suite[1].attrib.update(suite[0].attrib)
    elif defect=="foreign_parent":
        suite[0].set("name","test_unrelated")
    elif defect=="skip":
        suite.set("skipped","1")
    elif defect=="wrong_count":
        suite.set("tests","14")
    raw=ET.tostring(suite)
    if defect=="entity":
        raw=b"<!DOCTYPE x>"+raw
    with pytest.raises(supplement.Hold):
        supplement.reduce_observation(c,raw,0)


def test_old_archive_cannot_be_supplemental_and_no_synthetic_authority(monkeypatch):
    monkeypatch.setattr(supplement,"OFFICIAL",None)  # Negative bootstrap only; never synthesize a seal.
    candidate = supplement.make_observation(CTX,supplement.expected_proof())
    class ForbiddenClient:
        def __getattr__(self,name):
            raise AssertionError("unsealed consumer must not access transport")
    with pytest.raises(supplement.Hold,match="OFFICIAL_ACQUISITION_HOLD"):
        supplement.acquire_official(ForbiddenClient())
    with pytest.raises(supplement.Hold):
        supplement.verify_sealed_archive(phase.canonical(candidate)+b"\n")
    for key,value in (("route_admission",True),("parent_count",659),("run_attempt",2),
                      ("candidate_tree","d"*40),("old_node_sha256","1"*64)):
        altered={**candidate,key:value}
        with pytest.raises(supplement.Hold):
            supplement.validate_observation(phase.canonical(altered)+b"\n",CTX)
    for key,value in (("subtests_sha256","1"*64),("process_exit_code",False),("node_census_sha256","1"*64)):
        altered=deepcopy(candidate)
        altered["proof"][key]=value
        with pytest.raises(supplement.Hold):
            supplement.validate_observation(phase.canonical(altered)+b"\n",CTX)


def test_archive_strict_member_and_digest_private_format_only():
    observation=supplement.make_observation(CTX,supplement.expected_proof())
    payload=phase.canonical(observation)+b"\n"
    def pack(name,payload,extra=False):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,"w") as z:
            z.writestr(name,payload)
            if extra:
                z.writestr("extra.json",b"{}")
        return stream.getvalue()
    def seal(raw,payload):
        # Intentionally hypothetical local parser fixture. Never assign OFFICIAL.
        return {"archive_size":len(raw),"archive_sha256":hashlib.sha256(raw).hexdigest(),
                "member_sha256":hashlib.sha256(payload).hexdigest(),"context":CTX}
    archive=pack(supplement.MEMBER,payload)
    parsed=supplement._parse_archive(archive,seal(archive,payload))
    assert parsed["route_admission"] is False
    with pytest.raises(supplement.Hold):
        supplement.verify_sealed_archive(archive)
    for name,extra in (("../"+supplement.MEMBER,False),(supplement.MEMBER,True)):
        bad=pack(name,payload,extra)
        with pytest.raises(supplement.Hold):
            supplement._parse_archive(bad,seal(bad,payload))
    with pytest.raises(supplement.Hold):
        supplement._parse_archive(archive+b"x",seal(archive,payload))
    with pytest.raises(supplement.Hold):
        supplement._parse_archive(archive,seal(archive,payload+b"x"))
    forged_json=b'{"schema":"duplicate",'+payload[1:]
    bad=pack(supplement.MEMBER,forged_json)
    with pytest.raises(supplement.Hold):
        supplement._parse_archive(bad,seal(bad,forged_json))


def test_private_capture_rejects_aliases_nonprivate_and_hardlinks(tmp_path):
    data=tmp_path/"data"
    data.write_bytes(b"observation")
    data.chmod(0o600)
    assert supplement._checked_private(data,100)==b"observation"
    alias=tmp_path/"alias"
    alias.symlink_to(data)
    with pytest.raises(supplement.Hold):
        supplement._checked_private(alias,100)
    data.chmod(0o644)
    with pytest.raises(supplement.Hold):
        supplement._checked_private(data,100)
    data.chmod(0o600)
    hard=tmp_path/"hard"
    hard.hardlink_to(data)
    with pytest.raises(supplement.Hold):
        supplement._checked_private(data,100)
    hard.unlink()
    with pytest.raises(supplement.Hold):
        supplement._checked_private(data,1)


def test_context_exact_job_attempt_and_no_boolean_ids():
    for event,job,run,attempt in (("workflow_dispatch",supplement.JOB,123,1),
                                   ("pull_request","other",123,1),
                                   ("pull_request",supplement.JOB,True,1),
                                   ("pull_request",supplement.JOB,123,True),
                                   ("pull_request",supplement.JOB,123,2)):
        with pytest.raises(supplement.Hold):
            supplement.checked_context("a"*40,"b"*40,"c"*40,event,job,run,attempt)


def rest_fixture():
    """Hypothetical API format/negative-test transcript, NOT an official seal."""
    ctx=CTX
    root="/repos/"+supplement.REPO
    actions=root+"/actions/"
    rid,jid,aid=ctx["run_id"],456,789
    obs=supplement.make_observation(ctx,supplement.expected_proof())
    payload=phase.canonical(obs)+b"\n"
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w") as archive:
        archive.writestr(supplement.MEMBER,payload)
    raw=stream.getvalue()
    def content(path,data):
        blob=hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
        return {"type":"file","path":path,"encoding":"base64","size":len(data),
                "content":base64.b64encode(data).decode("ascii"),"sha":blob}
    project=Path(supplement.__file__).resolve().parents[1]
    workflow=content(supplement.WORKFLOW,b"synthetic workflow format fixture")
    producer_path="scripts/rc6_a14_provisioner_supplement.py"
    producer=content(producer_path,Path(supplement.__file__).read_bytes())
    plugin_path="scripts/rc6_a14_phase_capture_plugin.py"
    plugin=content(plugin_path,Path(phase.__file__).read_bytes())
    module=content(supplement.MODULE,(project/supplement.MODULE).read_bytes())
    seal={"context":ctx,"job_id":jid,"artifact_id":aid,
          "archive_size":len(raw),"archive_sha256":hashlib.sha256(raw).hexdigest(),
          "member_sha256":hashlib.sha256(payload).hexdigest(),"run_conclusion":"failure",
          "workflow_blob":workflow["sha"],"producer_blob":producer["sha"]}
    repo={"id":supplement.REPO_ID,"full_name":supplement.REPO}
    run={"id":rid,"run_attempt":1,"head_sha":ctx["candidate_sha"],
         "workflow_id":supplement.WORKFLOW_ID,"path":supplement.WORKFLOW,
         "head_branch":supplement.HEAD_REF,"event":"pull_request","status":"completed","conclusion":"failure",
         "repository":repo,"head_repository":repo,"run_started_at":"2026-12-31T00:00:00Z",
         "updated_at":"2026-12-31T00:20:00Z",
         "pull_requests":[{"number":supplement.PR,"head":{"ref":supplement.HEAD_REF,"sha":ctx["candidate_sha"],"repo":{"id":supplement.REPO_ID}},
                           "base":{"ref":"main","sha":"e"*40,"repo":{"id":supplement.REPO_ID}}}]}
    job={"id":jid,"run_id":rid,"run_attempt":1,"head_sha":ctx["candidate_sha"],"status":"completed","conclusion":"success",
         "name":supplement.JOB_NAME,"started_at":"2026-12-31T00:01:00Z","completed_at":"2026-12-31T00:15:00Z",
         "steps":[{"name":supplement.CAPTURE_STEP,"status":"completed","conclusion":"success","number":4},
                  {"name":supplement.ARTIFACT_STEP,"status":"completed","conclusion":"success","number":5}]}
    artifact={"id":aid,"name":f"rc6-a14-provisioner-supplement-{rid}-1","expired":False,
              "size_in_bytes":len(raw),"digest":"sha256:"+seal["archive_sha256"],
              "created_at":"2026-12-31T00:10:00Z","updated_at":"2026-12-31T00:11:00Z",
              "workflow_run":{"id":rid,"head_sha":ctx["candidate_sha"],"repository_id":supplement.REPO_ID,
                              "head_repository_id":supplement.REPO_ID}}
    paths={"run":actions+f"runs/{rid}/attempts/1","jobs":actions+f"runs/{rid}/attempts/1/jobs?per_page=100",
           "listing":actions+f"runs/{rid}/artifacts?per_page=100","artifact":actions+f"artifacts/{aid}",
           "candidate":root+"/git/commits/"+ctx["candidate_sha"],"historical":root+"/git/commits/"+supplement.HISTORY,
           "workflow":root+"/contents/"+supplement.WORKFLOW+"?ref="+ctx["workflow_sha"],
           "candidate_workflow":root+"/contents/"+supplement.WORKFLOW+"?ref="+ctx["candidate_sha"],
           "producer":root+"/contents/"+producer_path+"?ref="+ctx["candidate_sha"],
           "plugin":root+"/contents/"+plugin_path+"?ref="+ctx["candidate_sha"],
           "module":root+"/contents/"+supplement.MODULE+"?ref="+supplement.HISTORY}
    records={paths["run"]:run,paths["jobs"]:{"total_count":1,"jobs":[job]},
             paths["listing"]:{"total_count":1,"artifacts":[deepcopy(artifact)]},
             paths["artifact"]:artifact,
             paths["candidate"]:{"sha":ctx["candidate_sha"],"tree":{"sha":ctx["candidate_tree"]}},
             paths["historical"]:{"sha":supplement.HISTORY,"tree":{"sha":supplement.TREE}},
             paths["workflow"]:workflow,paths["candidate_workflow"]:deepcopy(workflow),
             paths["producer"]:producer,paths["plugin"]:plugin,paths["module"]:module}
    class Client:
        def __init__(self):
            self.records=records
            self.archive_bytes=raw
            self.archive_calls=0
            self.drift=None
        def get(self,path):
            value=deepcopy(self.records[path])
            if path==self.drift and self.archive_calls:
                value["drift"]=True
            return value
        def archive(self,path,size):
            assert path==paths["artifact"]+"/zip" and size==len(raw)
            self.archive_calls+=1
            return self.archive_bytes
    return Client(),seal,paths


def test_rest_private_format_fixture_never_admits_route_or_bootstraps_seal(monkeypatch):
    monkeypatch.setattr(supplement,"OFFICIAL",None)  # Negative bootstrap only.
    client,seal,_=rest_fixture()
    # Positive shape of a mock transcript is still observation only; no route.
    row=supplement._rest_archive(client,seal)
    assert row["route_admission"] is row["automatic_go"] is row["release_authority"] is False
    assert client.archive_calls==1
    with pytest.raises(supplement.Hold):
        supplement.acquire_official(client)
    assert client.archive_calls==1


def test_rest_historical_run_head_is_not_mutable_pr_head():
    client,seal,p=rest_fixture()
    run=client.records[p["run"]]
    # Match the real API shape observed at run 53240979217: top-level
    # historical head is immutable while nested PR head advanced after the run.
    # These mutable refs are merely test geometry, never the official seal.
    run["pull_requests"][0]["head"]["sha"]="7a8713800b84f1a0bac850ed706fce37f1eb3e01"
    run["pull_requests"][0]["base"]["sha"]="80585afce2887328bb4e4448e096856375199c1b"
    assert run["head_sha"]==seal["context"]["candidate_sha"]
    assert run["pull_requests"][0]["head"]["sha"]!=run["head_sha"]
    row=supplement._rest_archive(client,seal)
    assert row["route_admission"] is row["automatic_go"] is row["release_authority"] is False
    assert client.archive_calls==1


@pytest.mark.parametrize("defect",("run_head","head_ref","base_ref","head_repo","base_repo",
                                  "head_sha","base_sha","head_sha_missing","pr_reread_drift"))
def test_rest_mutable_pr_metadata_does_not_relax_historical_pins(defect):
    client,seal,p=rest_fixture()
    run=client.records[p["run"]]
    pr=run["pull_requests"][0]
    pr["head"]["sha"]="7a8713800b84f1a0bac850ed706fce37f1eb3e01"
    if defect=="run_head":
        run["head_sha"]=pr["head"]["sha"]
    elif defect in ("head_ref","base_ref"):
        pr[defect.split("_")[0]]["ref"]="other"
    elif defect in ("head_repo","base_repo"):
        pr[defect.split("_")[0]]["repo"]["id"]=999
    elif defect in ("head_sha","base_sha"):
        pr[defect.split("_")[0]]["sha"]="not-a-sha"
    elif defect=="head_sha_missing":
        del pr["head"]["sha"]
    else:
        original=client.get
        def get(path):
            value=original(path)
            if path==p["run"] and client.archive_calls:
                value["pull_requests"][0]["head"]["sha"]="f"*40
            return value
        client.get=get
    with pytest.raises(supplement.Hold,match=("REST_RUN" if defect=="run_head" else
                       "REST_DRIFT" if defect=="pr_reread_drift" else "REST_PR")):
        supplement._rest_archive(client,seal)
    assert client.archive_calls==(1 if defect=="pr_reread_drift" else 0)


@pytest.mark.parametrize("defect",("wrong_run_attempt","wrong_repo","wrong_pr","wrong_job",
                                  "capture_failed","duplicate_job","wrong_artifact","expired",
                                  "wrong_window","wrong_tree","wrong_historical_tree","workflow_drift",
                                  "module_drift","plugin_drift","producer_drift","archive_drift","rest_drift"))
def test_rest_private_provenance_counterexamples(defect):
    client,seal,p=rest_fixture()
    r=client.records
    if defect=="wrong_run_attempt":
        r[p["run"]]["run_attempt"]=2
    elif defect=="wrong_repo":
        r[p["run"]]["head_repository"]["id"]=1
    elif defect=="wrong_pr":
        r[p["run"]]["pull_requests"][0]["number"]=1500
    elif defect=="wrong_job":
        r[p["jobs"]]["jobs"][0]["head_sha"]="f"*40
    elif defect=="capture_failed":
        r[p["jobs"]]["jobs"][0]["steps"][0]["conclusion"]="failure"
    elif defect=="duplicate_job":
        r[p["jobs"]]["jobs"].append({**r[p["jobs"]]["jobs"][0],"id":999})
        r[p["jobs"]]["total_count"]=2
    elif defect=="wrong_artifact":
        r[p["artifact"]]["digest"]="sha256:"+"f"*64
    elif defect=="expired":
        r[p["artifact"]]["expired"]=True
    elif defect=="wrong_window":
        r[p["artifact"]]["created_at"]=r[p["listing"]]["artifacts"][0]["created_at"]="2026-12-30T00:00:00Z"
    elif defect=="wrong_tree":
        r[p["candidate"]]["tree"]["sha"]="f"*40
    elif defect=="wrong_historical_tree":
        r[p["historical"]]["tree"]["sha"]="f"*40
    elif defect=="workflow_drift":
        r[p["candidate_workflow"]]["sha"]="f"*40
    elif defect=="module_drift":
        r[p["module"]]["sha"]="f"*40
    elif defect=="plugin_drift":
        r[p["plugin"]]["sha"]="f"*40
    elif defect=="producer_drift":
        r[p["producer"]]["sha"]="f"*40
    elif defect=="archive_drift":
        client.archive_bytes+=b"x"
    else:
        client.drift=p["run"]
    with pytest.raises(supplement.Hold):
        supplement._rest_archive(client,seal)
