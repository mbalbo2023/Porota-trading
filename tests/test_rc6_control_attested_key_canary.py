"""Synthetic parser/contract tests only; no GitHub, attestation or provider call."""
import hashlib
import io
import json
from pathlib import Path
import stat
import zipfile

import pytest
import yaml

from scripts import rc6_control_attested_key_canary as c


CTX={"run_id":712,"run_attempt":1,"main_sha":"a"*40,"main_tree_sha":"b"*40,
     "role_job_ids":{"recipient":51,"producer":52}}
PUBLIC_A=c.DER_PREFIX+bytes([11])*32
PUBLIC_B=c.DER_PREFIX+bytes([22])*32
KEY=c.key_document(CTX,PUBLIC_A,b"n"*16)
SYNTHETIC_SHARED=b"k"*32


def verified_output(raw,role,kind):
    # Fictional CLI-shaped bytes for policy-parser tests, never verification.
    signer=f"https://github.com/{c.REPO}/{c.ROLE_PATHS[role]}@refs/heads/main"
    cert={"issuer":"https://token.actions.githubusercontent.com",
          "subjectAlternativeName":signer,
          "buildSignerURI":signer,"buildSignerDigest":CTX["main_sha"],
          "buildConfigURI":f"https://github.com/{c.REPO}/{c.WORKFLOW_PATH}@refs/heads/main",
          "buildConfigDigest":CTX["main_sha"],"buildTrigger":"workflow_dispatch",
          "runnerEnvironment":"github-hosted","sourceRepositoryURI":f"https://github.com/{c.REPO}",
          "sourceRepositoryIdentifier":str(c.REPO_ID),"sourceRepositoryDigest":CTX["main_sha"],
          "sourceRepositoryOwnerURI":f"https://github.com/{c.OWNER}","sourceRepositoryOwnerIdentifier":str(c.OWNER_ID),
          "sourceRepositoryRef":"refs/heads/main",
          "runInvocationURI":f"https://github.com/{c.REPO}/actions/runs/712/attempts/1"}
    return [{"attestation":{"bundle":{"fictional":True}},
             "verificationResult":{"signature":{"certificate":cert},
                "verifiedTimestamps":[{"type":"Tlog","timestamp":"2026-12-28T13:00:10Z"}],
                "statement":{"predicateType":"https://slsa.dev/provenance/v1",
                    "subject":[{"name":c.FILENAMES[kind],"digest":{"sha256":c.sha(raw)}}],
                    "predicate":{"run_id":"untrusted-ignored"}}}}]


def parse(output,role="recipient",kind="key",raw=KEY):
    return c.check_verified_cli_fields(c.canonical(output),CTX,role,kind,raw,
            ("2026-12-28T13:00:01Z","2026-12-28T13:00:15Z"))


def test_documentary_cli_projection_does_not_claim_verification():
    r=parse(verified_output(KEY,"recipient","key"))
    assert r is None # just a field check; caller must run actual pinned gh


@pytest.mark.parametrize("mutation",["wrong_run","wrong_attempt","wrong_signer","wrong_source","wrong_source_id",
                                    "wrong_source_ref","wrong_digest","wrong_caller","wrong_san","san_object","wrong_owner_id","self_hosted",
                                    "wrong_issuer","wrong_trigger","missing_cert","predicate_only","subject_digest",
                                    "subject_name","duplicate_subject","duplicate_result","no_timestamp","late_timestamp"])
def test_reject_wrong_certificate_and_subject(mutation):
    rows=verified_output(KEY,"recipient","key")
    result=rows[0]["verificationResult"]; cert=result["signature"]["certificate"]
    if mutation=="wrong_run": cert["runInvocationURI"]=cert["runInvocationURI"].replace("/712/","/713/")
    elif mutation=="wrong_attempt": cert["runInvocationURI"]=cert["runInvocationURI"].replace("/attempts/1","/attempts/2")
    elif mutation=="wrong_signer": cert["buildSignerURI"]=cert["buildSignerURI"].replace(c.ROLE_PATHS["recipient"],c.ROLE_PATHS["producer"])
    elif mutation=="wrong_source": cert["sourceRepositoryURI"]="https://github.com/other/repo"
    elif mutation=="wrong_source_id":cert["sourceRepositoryIdentifier"]="1"
    elif mutation=="wrong_source_ref":cert["sourceRepositoryRef"]="refs/heads/other"
    elif mutation=="wrong_digest":cert["sourceRepositoryDigest"]="c"*40
    elif mutation=="wrong_caller":cert["buildConfigURI"]="https://github.com/other/path"
    elif mutation=="wrong_san":cert["subjectAlternativeName"]="https://github.com/other/path"
    elif mutation=="san_object":cert["subjectAlternativeName"]={"type":"URI","value":cert["buildSignerURI"]}
    elif mutation=="wrong_owner_id":cert["sourceRepositoryOwnerIdentifier"]="1"
    elif mutation=="self_hosted":cert["runnerEnvironment"]="self-hosted"
    elif mutation=="wrong_issuer":cert["issuer"]="https://invalid.example"
    elif mutation=="wrong_trigger":cert["buildTrigger"]="pull_request"
    elif mutation=="missing_cert":del result["signature"]["certificate"]
    elif mutation=="predicate_only":result["signature"]={};result["statement"]["predicate"]["certificate"]=cert
    elif mutation=="subject_digest":result["statement"]["subject"][0]["digest"]["sha256"]="d"*64
    elif mutation=="subject_name":result["statement"]["subject"][0]["name"]="other.json"
    elif mutation=="duplicate_subject":result["statement"]["subject"].append(result["statement"]["subject"][0].copy())
    elif mutation=="duplicate_result":rows.append(rows[0])
    elif mutation=="no_timestamp":result["verifiedTimestamps"]=[]
    elif mutation=="late_timestamp":result["verifiedTimestamps"][0]["timestamp"]="2026-12-28T13:00:20Z"
    with pytest.raises(c.Hold):parse(rows)


def test_fixture_only_hmac_bindings_and_distinct_public_keys():
    key=c.parse_key(KEY,CTX)
    proof=c.proof_document(CTX,key,KEY,PUBLIC_B,SYNTHETIC_SHARED)
    c.check_proof(proof,CTX,key,KEY,SYNTHETIC_SHARED)
    with pytest.raises(c.Hold):
        c.check_proof(proof,CTX,key,KEY,b"x"*32)
    with pytest.raises(c.Hold):
        c.proof_document(CTX,key,KEY,PUBLIC_A,SYNTHETIC_SHARED)
    val=json.loads(proof);val["recipient_key_sha256"]="e"*64
    with pytest.raises(c.Hold):
        c.check_proof(c.canonical(val),CTX,key,KEY,SYNTHETIC_SHARED)


@pytest.mark.parametrize("defect",["extra_private","wrong_run","bad_key","bad_nonce","wrong_job","noncanonical"])
def test_key_manifest_rejects_unsafe_or_rebound_payload(defect):
    value=json.loads(KEY)
    if defect=="extra_private":value["private_key"]="NEVER"
    elif defect=="wrong_run":value["run_id"]=713
    elif defect=="bad_key":value["recipient_public_der"]="00"*44
    elif defect=="bad_nonce":value["challenge_nonce"]="00"
    elif defect=="wrong_job":value["recipient_job_id"]=52
    raw=json.dumps(value).encode() if defect=="noncanonical" else c.canonical(value)
    with pytest.raises(c.Hold):c.parse_key(raw,CTX)


@pytest.mark.parametrize("defect",["extra","symlink","wrong_name","tamper"])
def test_strict_public_zip_bytes(defect):
    target=io.BytesIO()
    with zipfile.ZipFile(target,"w",compression=zipfile.ZIP_DEFLATED) as z:
        name=c.FILENAMES["key"]
        if defect=="symlink":
            info=zipfile.ZipInfo(name);info.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(info,KEY)
        else:z.writestr("other.json" if defect=="wrong_name" else name,KEY)
        if defect=="extra":z.writestr("private.pem",b"never")
    raw=target.getvalue()
    pin=c.sha(raw)
    if defect=="tamper":raw=raw[:-1]+b"x"
    with pytest.raises(c.Hold):c.read_zip(raw,c.FILENAMES["key"],len(raw),pin)


def test_exact_zip_single_public_subject():
    target=io.BytesIO()
    with zipfile.ZipFile(target,"w",compression=zipfile.ZIP_DEFLATED) as z:z.writestr(c.FILENAMES["key"],KEY)
    raw=target.getvalue()
    assert c.read_zip(raw,c.FILENAMES["key"],len(raw),c.sha(raw))==KEY


def test_no_duplicate_or_unattributed_attestation_lookup():
    rows=[{"attestations":[{"repository_id":c.REPO_ID,"bundle_url":"https://fixture.invalid"}]}]
    c.check_attestation_listing(c.canonical(rows))
    for bad in ([{"attestations":[]}],[{"attestations":[{"repository_id":1}]}],
                [rows[0],rows[0]],[{"attestations":rows[0]["attestations"]*2}]):
        with pytest.raises(c.Hold):c.check_attestation_listing(c.canonical(bad))


def test_poll_is_bounded_and_never_retries_rejected_evidence(monkeypatch):
    t=[0];count=[]
    def clock():return t[0]
    def sleep(n):t[0]+=n
    def absent():count.append(1);return None
    with pytest.raises(c.Hold,match="WAIT_EXPIRED"):
        c.poll_ready(absent,seconds=3,clock=clock,sleep=sleep)
    assert len(count)<=4
    def red():raise c.Hold("WRONG_ID")
    with pytest.raises(c.Hold,match="WRONG_ID"):
        c.poll_ready(red,seconds=3,clock=clock,sleep=sleep)


def test_workflow_exact_scope_and_terminal_hold(tmp_path):
    root=Path(__file__).resolve().parents[1]
    # Managed-main changes the dual-suite source but cannot repin or activate
    # the synthetic HOLD canary. Reuse the exact reviewed predecessor fixture.
    from scripts import rc6_workflow_authority_guard as authority
    from tests.test_rc6_workflow_authority_guard import restore_exact_hold_fixture, _HOLD_FILES
    manifest=json.loads((root/"ops/policy/retired-workflows.json").read_text())
    historical=tmp_path/"exact_hold"
    for name in _HOLD_FILES:
        (historical/name).parent.mkdir(parents=True,exist_ok=True)
    restore_exact_hold_fixture(historical)
    current_plan="scripts/rc6_dual_suite_plan.py"
    if authority.MANAGED_REVISION in manifest:
        revision=authority._managed_revision_row(manifest)
        assert revision["previous_source_sha256"][current_plan]==c.DEPENDENCIES[current_plan]
        assert c.sha((root/current_plan).read_bytes())==revision["current_source_sha256"][current_plan]
        assert revision["current_source_sha256"][current_plan]!=c.DEPENDENCIES[current_plan]
        assert authority.verify(root)["automatic_go"] is False
    else:
        assert c.sha((root/current_plan).read_bytes())==c.DEPENDENCIES[current_plan]

    caller=yaml.safe_load((root/c.WORKFLOW_PATH).read_text())
    assert set(caller[True])=={"workflow_dispatch"}
    assert caller["permissions"]=={}
    jobs=caller["jobs"]
    assert set(jobs)=={"recipient","producer","summary"}
    assert not jobs["recipient"].get("needs") and not jobs["producer"].get("needs")
    for role in ("recipient","producer"):
        path=root/c.ROLE_PATHS[role];doc=yaml.safe_load(path.read_text())
        assert set(doc[True])=={"workflow_call"}
        assert jobs[role]["uses"]=="./"+c.ROLE_PATHS[role]
        assert jobs[role]["permissions"]==c.ROLE_PERMISSIONS==doc["jobs"][role]["permissions"]
        assert doc["permissions"]=={}
        assert "secrets" not in jobs[role] and "secrets" not in doc[True]["workflow_call"]
        assert set(caller[True]["workflow_dispatch"]["inputs"])==set(doc[True]["workflow_call"]["inputs"])
        assert all(v["required"] is True and v["type"]=="string"
                   for v in doc[True]["workflow_call"]["inputs"].values())
        row=doc["jobs"][role]
        for guard in ("github.repository ==","github.actor ==","github.actor_id ==",
                      "github.triggering_actor ==","github.run_attempt ==","github.ref_protected",
                      "inputs.expected_sha == github.sha","github.ref == 'refs/heads/main'"):
            assert guard in row["if"] and guard in jobs[role]["if"]
        assert c.WORKFLOW_PATH+"@refs/heads/main" in row["if"]
        assert "workflow_dispatch" in row["if"] and "workflow_dispatch" in jobs[role]["if"]
        assert row["runs-on"]=="ubuntu-26.04"
        assert row["timeout-minutes"]<=10
        steps=row["steps"]
        uses=[s["uses"] for s in steps if "uses" in s]
        assert uses==[c.CHECKOUT_ACTION,c.ATTEST_ACTION,c.UPLOAD_ACTION]
        checkout=next(s for s in steps if s.get("uses")==c.CHECKOUT_ACTION)
        assert checkout["with"]["persist-credentials"] is False
        assert checkout["with"]["ref"]=="${{ github.sha }}"
        attest=next(s for s in steps if s.get("uses")==c.ATTEST_ACTION)
        assert attest["with"]["push-to-registry"] is False
        assert attest["with"]["show-summary"] is False
        assert attest["with"]["subject-digest"]=="sha256:${{ steps.prepare.outputs.subject_sha256 }}"
        upload=next(s for s in steps if s.get("uses")==c.UPLOAD_ACTION)
        kind="key" if role=="recipient" else "proof"
        assert upload["with"]["path"].endswith("/"+c.FILENAMES[kind])
        assert upload["with"]["overwrite"] is False
        assert "private" not in upload["with"]["path"]
        text=path.read_text()
        assert "secrets." not in text and "sudo" not in text and "ssh " not in text
        assert "environment:" not in text
        for step in (x for x in steps if "run" in x):
            assert c.TOOLS["/usr/bin/python3.14"] in step["run"]
            assert "RC6_HELPER_SHA256" in step["run"]
            assert c.TOOLS["/usr/bin/git"] in step["run"]
            assert "status --porcelain=v1 --untracked-files=all" in step["run"]
            for dep,pin in c.DEPENDENCIES.items():
                assert dep in step["run"] and pin in step["run"]
                pinned_source=historical/dep if dep==current_plan else root/dep
                assert c.sha(pinned_source.read_bytes())==pin
            assert "/usr/bin/python3.14 -B -E -s -S -m" in step["run"]
        assert steps[-1]["if"]=="${{ always() }}"
        assert "GH_TOKEN" not in steps[-1].get("env",{})
    s=jobs["summary"]
    assert s["if"]=="${{ always() }}" and set(s["needs"])=={"recipient","producer"}
    assert s["permissions"]=={} and s["steps"][-1]["run"]=="exit 79"


def fixture_jobs():
    def step(name,number,start,end):
        return {"name":name,"number":number,"started_at":start,"completed_at":end,
                "status":"completed","conclusion":"success"}
    def job(role,kind):
        return {"name":c.ROLE_NAMES[role],"id":CTX["role_job_ids"][role],"run_id":CTX["run_id"],
                "run_attempt":1,"head_sha":CTX["main_sha"],"status":"in_progress","conclusion":None,
                "started_at":"2026-12-28T13:00:00Z","steps":[
                    step(c.ATTEST_STEPS[kind],3,"2026-12-28T13:00:01Z","2026-12-28T13:00:12Z"),
                    step(c.UPLOAD_STEPS[kind],4,"2026-12-28T13:00:13Z","2026-12-28T13:00:16Z")]}
    recipient=job("recipient","key");producer=job("producer","proof")
    recipient["steps"].append({"name":"Verify producer attestation and fixture possession",
        "number":5,"started_at":"2026-12-28T13:00:17Z","status":"in_progress","conclusion":None})
    producer["steps"]=[{"name":"Prepare public producer fixture","number":2,
        "started_at":"2026-12-28T13:00:02Z","status":"in_progress","conclusion":None}]
    return [recipient,producer]


def fixture_artifact():
    return {"id":17,"name":c._artifact_name(CTX,"key"),"expired":False,"size_in_bytes":100,
            "digest":"sha256:"+"a"*64,"workflow_run":{"id":CTX["run_id"],"head_sha":CTX["main_sha"]},
            "created_at":"2026-12-28T13:00:14Z","updated_at":"2026-12-28T13:00:15Z"}


def fixture_client(jobs,artifacts,detail):
    class FakeREST:
        def get_json(self,path):
            if "/jobs?" in path:return {"total_count":len(jobs),"jobs":jobs}
            if "/artifacts?" in path:return {"total_count":len(artifacts),"artifacts":artifacts}
            if path.endswith("/actions/artifacts/17"):return detail
            raise AssertionError(path)
    return FakeREST()


def test_artifact_readiness_is_rest_metadata_not_uploader_certificate():
    jobs=fixture_jobs();art=fixture_artifact()
    got=c._ready_artifact(fixture_client(jobs,[art],dict(art)),CTX,"key")
    assert got[0]==(17,"a"*64,100)
    assert got[1]==("2026-12-28T13:00:01Z","2026-12-28T13:00:12Z")
    assert c.DENIED["artifact_uploader_job_verified"] is False
    assert c.DENIED["numeric_job_certificate_verified"] is False


@pytest.mark.parametrize("defect",["role_completed","wrong_role_id","wrong_attempt","source_drift",
    "wrong_artifact_run","wrong_artifact_digest","artifact_duplicate","wrong_step_order","artifact_expired",
    "artifact_precedes_job","artifact_post_upload","duplicate_step","unknown_job","processing_complete","processing_before_publish","artifact_repo","artifact_head_repo","artifact_branch"])
def test_reject_inconsistent_job_window_or_artifact(defect):
    import copy
    jobs=fixture_jobs();art=fixture_artifact();detail=copy.deepcopy(art);artifacts=[art]
    if defect=="role_completed":jobs[0].update(status="completed",conclusion="success")
    elif defect=="wrong_role_id":jobs[0]["id"]=56
    elif defect=="wrong_attempt":jobs[0]["run_attempt"]=2
    elif defect=="source_drift":jobs[0]["head_sha"]="d"*40
    elif defect=="wrong_artifact_run":art["workflow_run"]["id"]=99
    elif defect=="wrong_artifact_digest":detail["digest"]="sha256:"+"c"*64
    elif defect=="artifact_duplicate":artifacts.append(copy.deepcopy(art))
    elif defect=="wrong_step_order":jobs[0]["steps"][1]["number"]=2
    elif defect=="artifact_expired":art["expired"]=detail["expired"]=True
    elif defect=="artifact_precedes_job":art["created_at"]=detail["created_at"]="2026-12-28T12:59:59Z"
    elif defect=="artifact_post_upload":art["updated_at"]=detail["updated_at"]="2026-12-28T13:00:17Z"
    elif defect=="duplicate_step":jobs[0]["steps"].append(copy.deepcopy(jobs[0]["steps"][0]))
    elif defect=="unknown_job":jobs.append({**jobs[0],"name":"Attacker duplicate role","id":81})
    elif defect=="processing_complete":jobs[1]["steps"][0].update(status="completed",conclusion="success")
    elif defect=="processing_before_publish":jobs[0]["steps"][2]["started_at"]="2026-12-28T13:00:12Z"
    elif defect=="artifact_repo":art["workflow_run"]["repository_id"]=detail["workflow_run"]["repository_id"]=1
    elif defect=="artifact_head_repo":art["workflow_run"]["head_repository_id"]=detail["workflow_run"]["head_repository_id"]=1
    elif defect=="artifact_branch":art["workflow_run"]["head_branch"]=detail["workflow_run"]["head_branch"]="other"
    with pytest.raises((c.Hold,c.rest.PostrunEvidenceRed)):
        c._ready_artifact(fixture_client(jobs,artifacts,detail),CTX,"key")


def test_missing_steps_or_artifact_pending_not_success():
    jobs=fixture_jobs();art=fixture_artifact()
    jobs[0]["steps"][0]["status"]="in_progress"
    assert c._ready_artifact(fixture_client(jobs,[art],dict(art)),CTX,"key") is None
    assert c._ready_artifact(fixture_client(fixture_jobs(),[],{}),CTX,"key") is None


def test_verify_fails_closed_when_real_cli_is_unavailable(tmp_path,monkeypatch):
    subject=tmp_path/"subject.json";c._write_file(subject,KEY)
    called=[]
    monkeypatch.setattr(c,"_tool_bytes",lambda:None)
    def command(argv,**kwargs):
        if argv[1]=="api":
            return c.canonical([{"attestations":[{"repository_id":c.REPO_ID}]}])
        assert argv[1:3]==["attestation","verify"]
        raise c.Hold("COMMAND_RED")
    monkeypatch.setattr(c,"_command",command)
    monkeypatch.setattr(c,"check_verified_cli_fields",lambda *args:called.append(True))
    with pytest.raises(c.Hold,match="COMMAND_RED"):
        c.verify_attestation(subject,CTX,"recipient","key",KEY,
              ("2026-12-28T13:00:01Z","2026-12-28T13:00:15Z"),"FAKE_TEST_TOKEN",tmp_path)
    assert not called
    assert list(tmp_path.iterdir())==[subject]


def test_local_ephemeral_x25519_possession_only(tmp_path,monkeypatch):
    # Local OpenSSL exercise only; deliberately no provider identity claim.
    import os
    import shutil
    if not shutil.which("openssl") or not Path("/usr/bin/openssl").is_file():
        pytest.skip("local synthetic OpenSSL unavailable")
    monkeypatch.setattr(c,"_tool_bytes",lambda:None)
    old=os.umask(0o077)
    try:
        aa=tmp_path/"recipient";bb=tmp_path/"producer";aa.mkdir(mode=0o700);bb.mkdir(mode=0o700)
        pub_a,pub_b=c._gen(aa),c._gen(bb)
        assert pub_a!=pub_b
        shared_a,shared_b=c._shared(aa,pub_b),c._shared(bb,pub_a)
        key_raw=c.key_document(CTX,pub_a,b"n"*16);key=c.parse_key(key_raw,CTX)
        proof=c.proof_document(CTX,key,key_raw,pub_b,shared_b)
        c.check_proof(proof,CTX,key,key_raw,shared_a)
        assert b"PRIVATE KEY" not in key_raw and b"PRIVATE KEY" not in proof
    finally:
        for path in (aa/"private.pem",aa/"peer.der",bb/"private.pem",bb/"peer.der"):
            if path.is_file():path.unlink()
        os.umask(old)


def test_proof_ready_only_when_producer_completed():
    jobs=fixture_jobs()
    p=jobs[1]
    p["steps"]=[
        {"name":c.ATTEST_STEPS["proof"],"number":3,"status":"completed","conclusion":"success",
         "started_at":"2026-12-28T13:00:20Z","completed_at":"2026-12-28T13:00:24Z"},
        {"name":c.UPLOAD_STEPS["proof"],"number":4,"status":"completed","conclusion":"success",
         "started_at":"2026-12-28T13:00:25Z","completed_at":"2026-12-28T13:00:28Z"},
    ]
    art=fixture_artifact()
    art.update(name=c._artifact_name(CTX,"proof"),created_at="2026-12-28T13:00:26Z",updated_at="2026-12-28T13:00:27Z")
    assert c._ready_artifact(fixture_client(jobs,[art],dict(art)),CTX,"proof") is None
    p.update(status="completed",conclusion="success")
    got=c._ready_artifact(fixture_client(jobs,[art],dict(art)),CTX,"proof")
    assert got[1]==("2026-12-28T13:00:20Z","2026-12-28T13:00:24Z")
    p["conclusion"]="failure"
    with pytest.raises(c.Hold,match="PREDECESSOR_RED"):
        c._ready_artifact(fixture_client(jobs,[art],dict(art)),CTX,"proof")


def fixture_run():
    return {"id":CTX["run_id"],"run_attempt":1,"workflow_id":431,"name":c.WORKFLOW_NAME,
            "path":c.WORKFLOW_PATH+"@refs/heads/main","head_sha":CTX["main_sha"],"head_branch":"main",
            "event":"workflow_dispatch","status":"in_progress","conclusion":None,
            "repository":{"full_name":c.REPO,"id":c.REPO_ID},
            "head_repository":{"full_name":c.REPO,"id":c.REPO_ID},
            "actor":{"login":c.OWNER,"id":c.OWNER_ID},
            "triggering_actor":{"login":c.OWNER,"id":c.OWNER_ID},
            "created_at":"2026-12-28T12:59:30Z","run_started_at":"2026-12-28T13:00:00Z",
            "updated_at":"2026-12-28T13:00:15Z"}


def run_client(top,first,ref):
    class FakeREST:
        def get_json(self,path):
            if path.endswith("/git/ref/heads/main"):return ref
            if path.endswith("/attempts/1"):return first
            if path.endswith("/actions/runs/712"):return top
            raise AssertionError(path)
    return FakeREST()


@pytest.mark.parametrize("defect",["none","main_drift","rerun","wrong_workflow","wrong_actor","wrong_trigger",
    "wrong_head_repo","wrong_sha","wrong_path","wrong_status","missing_conclusion","future_start"])
def test_exact_active_first_attempt_and_actor(defect):
    import copy
    top=fixture_run();first=copy.deepcopy(top)
    ref={"ref":"refs/heads/main","object":{"type":"commit","sha":CTX["main_sha"]}}
    if defect=="main_drift":ref["object"]["sha"]="d"*40
    elif defect=="rerun":top["run_attempt"]=2
    elif defect=="wrong_workflow":first["workflow_id"]=432
    elif defect=="wrong_actor":first["actor"]["id"]=88
    elif defect=="wrong_trigger":top["triggering_actor"]["login"]="other"
    elif defect=="wrong_head_repo":first["head_repository"]["id"]=89
    elif defect=="wrong_sha":first["head_sha"]="d"*40
    elif defect=="wrong_path":first["path"]=c.ROLE_PATHS["producer"]
    elif defect=="wrong_status":first["status"]="completed"
    elif defect=="missing_conclusion":del first["conclusion"]
    elif defect=="future_start":first["run_started_at"]="2026-12-28T13:05:00Z"
    ctx={**CTX,"workflow_id":431}
    if defect=="none":c._run_context(run_client(top,first,ref),ctx)
    else:
        with pytest.raises(c.Hold):c._run_context(run_client(top,first,ref),ctx)


def test_direct_rest_disables_ambient_proxy_and_ca(monkeypatch):
    import ssl
    import urllib.request
    monkeypatch.setenv("HTTPS_PROXY","https://fixture.invalid")
    monkeypatch.setenv("https_proxy","https://fixture.invalid")
    monkeypatch.setenv("SSL_CERT_FILE","/no/untrusted/ca.pem")
    monkeypatch.setenv("SSL_CERT_DIR","/no/untrusted/certs")
    # Construct only; no HTTP, no real token. The first base opener is never
    # used; final one is explicitly direct and deny-redirect.
    client=c.DirectREST("SYNTHETIC_TEST_TOKEN")
    assert all(not isinstance(h,urllib.request.ProxyHandler) or h.proxies=={}
               for h in client._opener.handlers)
    handlers=[h for h in client._opener.handlers if isinstance(h,urllib.request.HTTPSHandler)]
    assert len(handlers)==1
    assert handlers[0]._context.verify_mode==ssl.CERT_REQUIRED
    assert handlers[0]._context.check_hostname
    assert isinstance(next(h for h in client._opener.handlers
        if isinstance(h,urllib.request.HTTPRedirectHandler)),c.rest._NoRedirect)
    with pytest.raises(c.rest.PostrunEvidenceRed):
        client._api_request("/other/repository")
    with pytest.raises(c.rest.PostrunEvidenceRed):
        c.DirectREST("")
