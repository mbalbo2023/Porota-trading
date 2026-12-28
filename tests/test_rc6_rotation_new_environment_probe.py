"""Synthetic fixtures only: no network, actual credential, host or mutation."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace

import pytest
from scripts import rc6_rotation_new_environment_probe as p

SHA="a"*40
TREE="b"*40
WF="c"*64
HOST="192.0.2.4"
OLD="d"*64
LEASE=12345
NOW=datetime(2026,12,28,12,10,tzinfo=timezone.utc)
ACTOR={"login":"mbalbo2023","id":151845499}
REPO={"full_name":p.REPO,"id":1338680554,"owner":ACTOR,"default_branch":"main"}
MANUAL_BODY="""Workstream ID: RC6_323_PRODUCTION_SECRET_STAGE_BREAKGLASS_20261228
Ownership status: RELEASED
Ownership role: DEPLOY_OWNER
Work branch: main (no code mutation)
Base SHA: debfe7b34e2c22965da672361ca6aab35d74651f
Disposition: RETENER_CON_CAUSA
One-time manual stage: STAGED_AWAITING_ACTIONS_PROBE; secrets written 6/6; new public authorization added 1. No legacy removal or release; independent Actions probe still required."""


def comment(id_,body,stamp):
    return {"id":id_,"issue_url":f"https://api.github.com/repos/{p.REPO}/issues/980",
        "html_url":f"https://github.com/{p.REPO}/issues/980#issuecomment-{id_}",
        "user":ACTOR,"author_association":"OWNER","body":body,"created_at":stamp,"updated_at":stamp}


LEASE_BODY=f"""Workstream ID: RC6_323_NEW_PRODUCTION_KEY_PROBE_SYNTHETIC
Ownership status: ACTIVE
Ownership role: DEPLOY_OWNER
Work branch: main
Base SHA: {SHA}
Run number: 1
Host scope: {p.HOST_SCOPE}
Expires: 2026-12-28T12:20:00Z"""


@pytest.fixture
def setup(monkeypatch):
    env={"GITHUB_ACTIONS":"true","GITHUB_REPOSITORY":p.REPO,"GITHUB_REPOSITORY_ID":"1338680554",
        "GITHUB_ACTOR":"mbalbo2023","GITHUB_ACTOR_ID":"151845499","GITHUB_TRIGGERING_ACTOR":"mbalbo2023",
        "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true",
        "RUNNER_ENVIRONMENT":"github-hosted","GITHUB_WORKFLOW_REF":p.WORKFLOW_REF,"GITHUB_RUN_ATTEMPT":"1",
        "GITHUB_SHA":SHA,"GITHUB_WORKFLOW_SHA":SHA,"GITHUB_RUN_ID":"9876","GITHUB_RUN_NUMBER":"1",
        p.LEASE_INPUT:str(LEASE)}
    pin={"schema":"rc6.rotation.provider-pin.v1","droplet_id":1234567,"region":"nyc1",
        "public_ipv4_sha256":hashlib.sha256(HOST.encode()).hexdigest(),
        "provider_key_id":987,"provider_key_fingerprint_sha256":OLD}
    monkeypatch.setattr(p,"checkout",lambda _: (TREE,WF))
    monkeypatch.setattr(p,"utc_now",lambda:NOW)
    monkeypatch.setattr(p.binding,"provider_pin",lambda:pin)
    monkeypatch.setattr(p.binding,"PROVIDER_PIN_SHA256",p.digest(pin))
    # Fail loudly if any fixture forgets to mock the host transport.
    def forbidden(*args,**kwargs):
        raise AssertionError("real guest transport forbidden in synthetic tests")
    monkeypatch.setattr(p.transport,"connection",forbidden)
    monkeypatch.setattr(p.transport,"ssh_run",forbidden)
    manual=comment(p.MANUAL_RECEIPT,MANUAL_BODY,p.MANUAL_RECEIPT_UPDATED)
    lease=comment(LEASE,LEASE_BODY,"2026-12-28T12:01:00Z")
    class Client:
        def __init__(self):
            self.rows={
                f"/issues/comments/{p.MANUAL_RECEIPT}":manual,f"/issues/comments/{LEASE}":lease,
                "/actions/runs/9876/attempts/1":{"id":9876,"run_number":1,"run_attempt":1,
                    "name":p.WORKFLOW_NAME,"workflow_id":999,"head_sha":SHA,"head_branch":"main",
                    "event":"workflow_dispatch","status":"in_progress","conclusion":None,"path":p.WORKFLOW_PATH,
                    "repository":REPO,"head_repository":REPO,"actor":ACTOR,"triggering_actor":ACTOR,
                    "created_at":"2026-12-28T12:02:00Z","run_started_at":"2026-12-28T12:03:00Z"},
                "":REPO, f"/actions/workflows/{p.Path(p.WORKFLOW_PATH).name}":{
                    "id":999,"path":p.WORKFLOW_PATH,"name":p.WORKFLOW_NAME,"state":"active"},
                "/branches/main":{"name":"main","protected":True,"commit":{"sha":SHA}},
                p.ENV_PATH:{"name":"production","id":22,"deployment_branch_policy":{
                    "protected_branches":False,"custom_branch_policies":True}},
                p.POLICY_PATH:{"total_count":1,"branch_policies":[{"id":33,"type":"branch","name":"main"}]}}
            self.comments=[lease,manual]
        def get(self,path):
            return deepcopy(self.rows[path])
        def ledger(self):
            return deepcopy(self.comments)
    return env,Client(),pin


def test_metadata_exact_one_run_no_authority(setup):
    env,client,pin=setup
    value=p.metadata_envelope(env,client)
    assert value["new_key_fingerprint_sha256"]==p.NEW_FINGERPRINT
    assert value["manual_receipt_id"]==p.MANUAL_RECEIPT and value["lease_comment_id"]==LEASE
    assert value["provider_pin_sha256"]==p.digest(pin) and value["main_sha"]==SHA
    assert p.verified_metadata({**env,p.METADATA_INPUT:p.canonical(value)})==value
    assert "DO_SSH_KEY" not in p.canonical(value)


@pytest.mark.parametrize("defect",["manual","lease_expired","lease_role","lease_scope","lease_number","lease_modified",
    "lease_overlap","lease_released","lease_absent","branch","run_attempt","run_actor","run_number",
    "workflow","env_selector","env_extra","ambient_new","ambient_old"])
def test_metadata_rejects_invalid_context_receipt_lease_or_selector(setup,defect):
    env,client,pin=setup
    lease=client.rows[f"/issues/comments/{LEASE}"]
    run=client.rows["/actions/runs/9876/attempts/1"]
    if defect=="manual":client.rows[f"/issues/comments/{p.MANUAL_RECEIPT}"]["body"]+="changed"
    if defect=="lease_expired":lease["body"]=LEASE_BODY.replace("12:20:00","12:09:00")
    if defect=="lease_role":lease["body"]=LEASE_BODY.replace("DEPLOY_OWNER","WRITE_OWNER")
    if defect=="lease_scope":lease["body"]=LEASE_BODY.replace(p.HOST_SCOPE,"OTHER")
    if defect=="lease_number":lease["body"]=LEASE_BODY.replace("Run number: 1","Run number: 2")
    if defect=="lease_modified":lease["updated_at"]="2026-12-28T12:02:00Z"
    if defect=="lease_overlap":
        client.comments.append(comment(LEASE+1,LEASE_BODY.replace("SYNTHETIC","OTHER"),lease["created_at"]))
    if defect=="lease_released":
        client.comments.append(comment(LEASE+1,LEASE_BODY.replace("ACTIVE","RELEASED"),lease["created_at"]))
    if defect=="lease_absent":client.comments.remove(lease)
    if defect=="branch":client.rows["/branches/main"]["protected"]=False
    if defect=="run_attempt":run["run_attempt"]=2
    if defect=="run_actor":run["triggering_actor"]={"login":"mbalbo2023","id":2}
    if defect=="run_number":run["run_number"]=2
    if defect=="workflow":client.rows[f"/actions/workflows/{p.Path(p.WORKFLOW_PATH).name}"]["state"]="disabled_manually"
    if defect=="env_selector":client.rows[p.POLICY_PATH]["branch_policies"][0]["name"]="other"
    if defect=="env_extra":client.rows[p.POLICY_PATH]["total_count"]=2
    if defect=="ambient_new":env["RC6_PRODUCTION_SSH_KEY"]="synthetic"
    if defect=="ambient_old":env["DO_SSH_KEY"]="synthetic"
    with pytest.raises((p.ProbeHold,p.metadata.MetadataHold,p.rotation.RotationHold)):
        p.metadata_envelope(env,client)


def probe_env(env,meta):
    return {**env,p.METADATA_INPUT:p.canonical(meta),
        "RC6_PRODUCTION_HOST":HOST,"RC6_PRODUCTION_USER":"porotaadmin",
        "RC6_PRODUCTION_SSH_KEY":"synthetic credential, never real",
        "RC6_PRODUCTION_KNOWN_HOSTS":"synthetic known host, never real",
        "RC6_PRODUCTION_EXPECTED_DO_ID":"1234567","RC6_PRODUCTION_EXPECTED_DO_REGION":"nyc1"}


def stub_ssh(monkeypatch,defect=None):
    calls=[]
    monkeypatch.setattr(p,"host_identity_sha256",lambda _: "7"*64)
    @contextmanager
    def conn(values,*,expected_key_fingerprint):
        assert set(values)==set(p.SECRET_MAP) and expected_key_fingerprint==p.NEW_FINGERPRINT
        assert values["DO_SSH_KEY"].startswith("synthetic")
        calls.append("connection")
        yield ["synthetic-ssh"],None,None
    def ssh_run(ssh,cmd,*,data,timeout):
        assert ssh==["synthetic-ssh"] and cmd==["/usr/bin/python3","-I","-B","-","1234567","nyc1"]
        assert timeout==20 and data==p.precheck.guest_payload()
        calls.append("inventory")
        rows=sorted([{"fingerprint_sha256":OLD,"authorization_record_sha256":"8"*64},
                     {"fingerprint_sha256":p.NEW_FINGERPRINT,"authorization_record_sha256":"9"*64}],
                    key=lambda r:r["fingerprint_sha256"])
        if defect=="missing_new":rows=[r for r in rows if r["fingerprint_sha256"]!=p.NEW_FINGERPRINT]
        if defect=="missing_old":rows=[r for r in rows if r["fingerprint_sha256"]!=OLD]
        host={"schema":p.guest.SCHEMA,"host_account":"porotaadmin","host_account_uid":1000,
              "authorized_keys_file_sha256":"f"*64,"authorizations":rows}
        if defect=="uid":host["host_account_uid"]=1001
        if defect=="extra":host["secret"]="never disclose"
        return SimpleNamespace(returncode=79 if defect=="ssh_red" else 0,stdout=p.canonical(host).encode())
    monkeypatch.setattr(p.transport,"connection",conn)
    monkeypatch.setattr(p.transport,"ssh_run",ssh_run)
    return calls


def test_probe_and_report_sanitize_strict_new_key_only(setup,monkeypatch):
    env,client,pin=setup
    meta=p.metadata_envelope(env,client)
    calls=stub_ssh(monkeypatch)
    result=p.observe(probe_env(env,meta))
    assert calls==["connection","inventory"]
    assert result["new_key_authentication_observed"] and result["new_and_provider_key_present"]
    for key,value in p.NO_AUTHORITY.items():
        assert result[key]==value
    assert "synthetic" not in p.canonical(result) and "authorizations" not in result
    # GitHub masks a job output if it contains any exact environment secret.
    # The account has already been validated against the secret and expected UID.
    assert result["host_account_matches_expected"] is True and "host_account" not in result
    for name in p.SECRET_MAP.values():
        assert probe_env(env,meta)[name] not in p.canonical(result)
    final=p.report({**env,p.METADATA_INPUT:p.canonical(meta),p.RESULT_INPUT:p.canonical(result)},client)
    assert final["probe_result_sha256"]==p.digest(result) and final["release_authority"] is False
    with pytest.raises(p.ProbeHold):
        p.report({**env,p.METADATA_INPUT:p.canonical(meta),
                  p.RESULT_INPUT:p.canonical({**result,"host_account":"porotaadmin"})},client)


@pytest.mark.parametrize("defect",["old_alias","token","missing_secret","provider","uid","extra","ssh_red",
                                  "missing_new","missing_old","meta_tamper","result_tamper"])
def test_probe_and_report_fail_closed(setup,monkeypatch,defect):
    env,client,pin=setup
    meta=p.metadata_envelope(env,client)
    probe=probe_env(env,meta)
    calls=stub_ssh(monkeypatch,defect)
    if defect=="old_alias":probe["DO_SSH_KEY"]="synthetic old secret"
    if defect=="token":probe["GH_TOKEN"]="synthetic"
    if defect=="missing_secret":del probe["RC6_PRODUCTION_SSH_KEY"]
    if defect=="provider":probe["RC6_PRODUCTION_HOST"]="192.0.2.9"
    if defect=="meta_tamper":probe[p.METADATA_INPUT]=p.canonical({**meta,"main_sha":"f"*40})
    if defect=="result_tamper":
        result=p.observe(probe)
        result["release_authority"]=True
        with pytest.raises(p.ProbeHold):
            p.report({**env,p.METADATA_INPUT:p.canonical(meta),p.RESULT_INPUT:p.canonical(result)},client)
    else:
        with pytest.raises((p.ProbeHold,p.rotation.RotationHold)):
            p.observe(probe)
        if defect in {"old_alias","token","missing_secret","provider","meta_tamper"}:
            assert calls==[]


def test_cli_terminal_hold_no_raw_credentials(setup,monkeypatch,tmp_path,capsys):
    env,client,pin=setup
    output=tmp_path/"out"
    env={**env,"GITHUB_OUTPUT":str(output),"GH_TOKEN":"synthetic-token"}
    monkeypatch.setattr(p,"ProbeREST",lambda *a:client)
    assert p.main(["metadata"],env)==0
    meta=json.loads(output.read_text().split("=",1)[1])
    stub_ssh(monkeypatch)
    probe=probe_env({k:v for k,v in env.items() if k!="GH_TOKEN"},meta)
    assert p.main(["probe"],probe)==0
    result=json.loads(output.read_text().splitlines()[-1].split("=",1)[1])
    report={**env,p.METADATA_INPUT:p.canonical(meta),p.RESULT_INPUT:p.canonical(result)}
    assert p.main(["report"],report)==79
    printed=capsys.readouterr().out
    assert json.loads(printed)["release_authority"] is False and "synthetic-token" not in printed
    assert p.main(["probe"],{**probe,"RC6_PRODUCTION_SSH_KEY":""})==79
    assert "synthetic" not in capsys.readouterr().out


def test_observed_historical_role_and_workstream_variants_without_age_guess():
    active="Workstream: HISTORICAL_X\nOwnership role: DEPLOY_OWNER\nOwnership status: ACTIVE"
    released="Workstream ID: HISTORICAL_X\nOwnership role: WRITE_OWNER / DEPLOY_OWNER\nOwnership status: RELEASED"
    undated=comment(101,active,"2026-11-01T00:00:00Z")
    close=comment(102,released,"2026-11-02T00:00:00Z")
    assert p.deploy_owner_decisions([undated])=={"HISTORICAL_X":(101,"ACTIVE")}
    assert p.deploy_owner_decisions([undated,close])=={"HISTORICAL_X":(102,"RELEASED")}
    unrelated=comment(103,released.replace("WRITE_OWNER / DEPLOY_OWNER","WRITE_OWNER (no DEPLOY_OWNER)"),
                      "2026-11-03T00:00:00Z")
    assert p.deploy_owner_decisions([undated,unrelated])=={"HISTORICAL_X":(101,"ACTIVE")}
    unknown=comment(104,released.replace("WRITE_OWNER / DEPLOY_OWNER","UNKNOWN DEPLOY_OWNER ROLE"),
                    "2026-11-04T00:00:00Z")
    with pytest.raises(p.ProbeHold):
        p.deploy_owner_decisions([undated,unknown])


def test_historical_exception_exact_owner_bytes_not_generic_release_or_transfer(monkeypatch):
    transfer=comment(111,"synthetic exact owner transfer","2026-11-02T00:00:00Z")
    expected=hashlib.sha256(transfer["body"].encode()).hexdigest()
    monkeypatch.setattr(p,"HISTORICAL_COMPAT",{111:(expected,(("OLD","SUPERSEDED"),("NEW","ACTIVE")))})
    old=comment(110,"Workstream: OLD\nOwnership role: DEPLOY_OWNER\nOwnership status: ACTIVE",
                "2026-11-01T00:00:00Z")
    assert p.deploy_owner_decisions([old,transfer])=={"OLD":(111,"SUPERSEDED"),"NEW":(111,"ACTIVE")}
    for change in ({"body":"different transfer"},{"user":{"id":1,"login":"mbalbo2023"}},
                   {"issue_url":"https://example.invalid"}):
        with pytest.raises(p.ProbeHold):
            p.deploy_owner_decisions([old,{**transfer,**change}])


def test_refresh_rechecks_exact_initial_metadata_without_credentials(setup, monkeypatch, tmp_path, capsys):
    env, client, _ = setup
    prior = p.metadata_envelope(env, client)
    path = tmp_path / 'out'
    monkeypatch.setattr(p, 'ProbeREST', lambda *_: client)
    refresh = {**env, 'GH_TOKEN': 'synthetic', 'GITHUB_OUTPUT': str(path), p.METADATA_INPUT: p.canonical(prior)}
    assert p.main(['refresh'], refresh) == 0
    assert path.read_text() == 'metadata_json=' + p.canonical(prior) + '\n'
    path.unlink()
    client.rows[p.POLICY_PATH]['branch_policies'][0]['id'] += 1
    assert p.main(['refresh'], refresh) == p.HOLD and not path.exists()
    assert json.loads(capsys.readouterr().out)['automatic_go'] is False
    assert p.main(['refresh'], {**refresh, 'RC6_PRODUCTION_SSH_KEY': 'synthetic'}) == p.HOLD
    assert p.main(['metadata'], refresh) == p.HOLD
    assert not path.exists()
