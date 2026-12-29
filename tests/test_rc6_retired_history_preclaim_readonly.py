"""Local, synthetic only tests for the fixed preclaim observation boundary."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import pytest
from zoneinfo import ZoneInfo

from scripts import rc6_retired_history_preclaim as launcher
from scripts import rc6_retired_history_preclaim_probe as probe
from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]
SHA = "d" * 40
RUN = "52599999999"


def write_private(path, document):
    path.write_text(json.dumps(document))
    path.chmod(0o600)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    home = tmp_path / "home"
    state = home / ".local/state/porota-rc6"
    state.mkdir(parents=True, mode=0o700)
    home.chmod(0o700)
    roles = {k:k for k in ("observer", "dashboard", "shadow")}
    monkeypatch.setattr(probe, "PREDECESSOR_ROLES_SHA256",
        hashlib.sha256(json.dumps(roles, sort_keys=True, separators=(",",":")).encode()).hexdigest())
    release = {"schema":"porota.release.v1", "operating_mode":"PRODUCTION_PAPER",
        "execution_mode":"SIMULATION", "real_order_capability":"BLOCKED", "real_orders_sent_required":0,
        **{k:probe.PREDECESSOR[k] for k in ("source_sha","source_tree","image_id")}}
    directory = state / "releases" / probe.PREDECESSOR["source_sha"]
    directory.mkdir(parents=True, mode=0o700)
    write_private(directory / "release.json", release)
    predecessor = {**probe.PREDECESSOR, "release_manifest_sha256":
        hashlib.sha256((directory/"release.json").read_bytes()).hexdigest()}
    monkeypatch.setattr(probe, "PREDECESSOR", predecessor)
    current = {**predecessor, "schema":"porota.rootless.deploy.v1", "state":"VALIDADO_RUNTIME",
        "shadow_isolated":True, "roles":roles, "operating_mode":"PRODUCTION_PAPER",
        "execution_mode":"SIMULATION", "real_orders_sent":0}
    write_private(state/"current.json", current)
    for name in ("deploy.lock","deploy-admission.lock"):
        (state/name).touch(mode=0o600)
    operator = home / ".config/porota-rc6/operator"
    operator.mkdir(parents=True, mode=0o700)
    at = datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")) - timedelta(minutes=1)
    write_private(operator/"paper-rearm-v1.json", {"schema":"RC6_OPERATOR_PAPER_INTENT_V2",
        "status":"PAPER_PAUSED_BY_OPERATOR", "candidate_sha":"e"*40, "candidate_tree_sha":"f"*40,
        "operator_comment_id":1,"operator_github_login":"mbalbo2023","rearm_run_id":2,
        "issued_at_ar":at.isoformat()})
    root = tmp_path / "project"
    database = root / probe.DB_RELATIVE
    database.parent.mkdir(parents=True)
    database.write_bytes(b"native-never-read")
    perf = database.with_name(database.name+".performance.sqlite")
    perf.write_bytes(b"telemetry-copy")
    return home, state, root, database, perf


def observe(runtime):
    home, _, root, _, _ = runtime
    return probe.observation(home, os.getuid(), root, SHA, RUN)


def receipt_bytes(value):
    return json.dumps(value).encode()


def test_metadata_observation_never_opens_native_or_telemetry_payload(runtime):
    _, _, _, native, perf = runtime
    genuine = os.open
    forbidden = {native, perf}

    def guarded(path, flags, *args, **kwargs):
        if Path(path) in forbidden or flags & (os.O_CREAT|os.O_WRONLY|os.O_RDWR):
            raise AssertionError("content or mutating open")
        return genuine(path, flags, *args, **kwargs)

    with patch.object(os,"open", side_effect=guarded):
        result = observe(runtime)
    assert result["state"] == "OBSERVED_METADATA_ONLY"
    assert result["inventory"]["bytes"] == len(b"telemetry-copy")
    assert result["family_census"]["families"]["performance"]["logical_bytes"] == len(b"telemetry-copy")
    assert "inventory_sha256" not in result["inventory"]
    assert result["runtime_validation"] == "NO_VERIFICADO"
    assert launcher.validate_receipt(receipt_bytes(result), SHA, RUN) == result


def test_budget_hold_typed_and_census_is_not_an_admission(runtime):
    _, _, _, _, perf = runtime
    with perf.open("wb") as f:
        f.truncate(2*1024**3+1)
    result = observe(runtime)
    assert result["state"] == "BLOCKED"
    assert result["reason"] == "RETIRED_HISTORY_INVENTORY_UNVERIFIED"
    assert result["inventory_failure"]["dimension"] == "TOTAL_BYTES"
    assert result["family_census"]["families"]["performance"]["logical_bytes"] == 2*1024**3+1
    assert result["deletion_authority"] is False
    assert result["claim_absence_verified"] is True
    assert result["live_database_safety"] == result["live_roles"] == result["effective_pause_gate"] == "NO_VERIFICADO"
    assert "inventory" not in result
    assert launcher.validate_receipt(receipt_bytes(result), SHA, RUN) == result


@pytest.mark.parametrize("defect", ["wrong_predecessor","missing_lock","busy_lock","missing_pause"])
def test_predecessor_and_lock_gate_fails_closed(runtime, defect):
    home, state, _, _, _ = runtime
    fd = None
    if defect == "wrong_predecessor":
        path = state/"current.json"
        row = json.loads(path.read_text()); row["source_sha"] = "0"*40
        write_private(path,row)
    elif defect == "missing_lock":
        (state/"deploy-admission.lock").unlink()
    elif defect == "busy_lock":
        fd = os.open(state/"deploy.lock",os.O_RDONLY)
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    else:
        (home/".config/porota-rc6/operator/paper-rearm-v1.json").unlink()
    try:
        with patch.object(probe,"inventory",side_effect=AssertionError("must not reach inventory")):
            result = observe(runtime)
        assert result["state"] == "BLOCKED"
        assert result["predecessor_receipt_verified"] is False
        assert "inventory" not in result
        assert launcher.validate_receipt(receipt_bytes(result),SHA,RUN)==result
        if defect == "missing_lock":
            assert not (state/"deploy-admission.lock").exists()
    finally:
        if fd is not None:
            os.close(fd)


def test_changed_receipt_discards_observation(runtime):
    _,state,_,_,_ = runtime
    genuine=probe.inventory
    def mutate(*args,**kwargs):
        result=genuine(*args,**kwargs)
        path=state/"current.json"
        row=json.loads(path.read_text());row["additional_test_value"]=1
        write_private(path,row)
        return result
    with patch.object(probe,"inventory",side_effect=mutate):
        result=observe(runtime)
    assert result["state"]=="BLOCKED" and result["reason"]=="PREDECESSOR_CHANGED"
    assert "inventory" not in result and "family_census" not in result
    assert launcher.validate_receipt(receipt_bytes(result),SHA,RUN)==result


def test_runner_only_uses_fixed_stdin_transport_and_no_raw_result(runtime):
    result=observe(runtime)
    seen=[]
    @contextmanager
    def connection(env):
        seen.append("strict-connection")
        yield ["ssh"],["scp-not-used"],"target-not-used"
    def ssh_run(ssh, command, *, data, timeout):
        assert ssh==["ssh"]
        assert command==["/usr/bin/python3","-I","-B","-S","-",SHA,RUN]
        assert isinstance(data,bytes) and timeout==120
        seen.append("fixed-stdin")
        return SimpleNamespace(returncode=0,stdout=receipt_bytes(result),stderr=b"secret-never-published")
    with patch.object(launcher,"checked_context",return_value=(SHA,RUN)), \
         patch.object(launcher,"require_failed_promote_proof",return_value=None), \
         patch.object(launcher.transport,"connection",side_effect=connection), \
         patch.object(launcher.transport,"ssh_run",side_effect=ssh_run):
        assert launcher.execute({})=={**result,"failed_promote_receipt_verified":True}
    assert seen==["strict-connection","fixed-stdin"]
    result["raw_path"]="secret-never-published"
    with pytest.raises(ValueError,match="RECEIPT_INVALID"):
        launcher.validate_receipt(receipt_bytes(result),SHA,RUN)


def test_context_denied_before_transport_credentials():
    with patch.object(launcher.transport,"connection",side_effect=AssertionError("no credentials")):
        with pytest.raises(ValueError,match="CONTEXT_DENIED"):
            launcher.execute({})


def test_reviewed_catalog_has_exact_protected_readonly_extension():
    manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_text())
    assert guard._preclaim_catalog_contract(ROOT,manifest,managed=True)=={guard.PRECLAIM_NAME}
    assert guard.PRECLAIM_NAME not in manifest["workflow_catalog"]
    assert guard.PRECLAIM_NAME not in manifest["operating_workflows"]
    with pytest.raises(guard.WorkflowAuthorityRed,match="PRECLAIM_STAGE_DENIED"):
        guard._preclaim_catalog_contract(ROOT,manifest,managed=False)


@pytest.mark.parametrize("defect",["input","actor","environment","step","secret","upload","command","permission"])
def test_readonly_workflow_contract_denies_scope_drift(defect):
    doc=guard._yaml(ROOT/guard.WORKFLOWS/guard.PRECLAIM_NAME)
    observe=doc["jobs"]["observe"]
    if defect=="input":doc["on"]["workflow_dispatch"]["inputs"]={"command":{}}
    elif defect=="actor":observe["if"]="always()"
    elif defect=="environment":observe["environment"]="alternate"
    elif defect=="step":observe["steps"].append({"name":"injection","run":"exit 0"})
    elif defect=="secret":observe["steps"][2]["env"]["EXTRA"]="${{ secrets.EXTRA }}"
    elif defect=="upload":observe["steps"][3]["with"]["path"]="${{ runner.temp }}"
    elif defect=="command":observe["steps"][2]["run"]+="\nssh raw-command"
    elif defect=="permission":doc["permissions"]["contents"]="write"
    with pytest.raises(guard.WorkflowAuthorityRed,match="PRECLAIM_WORKFLOW_CONTRACT"):
        guard._preclaim_workflow_contract(doc)


@pytest.mark.parametrize("defect",["missing","authority","previous_pin","workflow_bytes","source_bytes"])
def test_preclaim_manifest_successor_and_source_pins_fail_closed(tmp_path,defect):
    manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_text())
    import shutil
    for rel in guard.PRECLAIM_SOURCE_FILES:
        destination=tmp_path/rel
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/rel,destination)
    assert guard._preclaim_catalog_contract(tmp_path,manifest,managed=True)=={guard.PRECLAIM_NAME}
    if defect=="missing":
        del manifest[guard.PRECLAIM_REVISION]
    elif defect=="authority":
        manifest[guard.PRECLAIM_REVISION]["release_authority"]=True
    elif defect=="previous_pin":
        manifest[guard.PRECLAIM_REVISION]["previous_canary_test_sha256"]="0"*64
    else:
        path=tmp_path/(guard.PRECLAIM_NEW_FILES[0] if defect=="workflow_bytes" else guard.PRECLAIM_NEW_FILES[1])
        path.write_bytes(path.read_bytes()+b"\n# drift\n")
    with pytest.raises(guard.WorkflowAuthorityRed,match="PRECLAIM_(REVISION_INVALID|SOURCE_BYTES_DRIFT)"):
        guard._preclaim_catalog_contract(tmp_path,manifest,managed=True)


def test_bundled_probe_is_importable_in_isolated_memory_only():
    import subprocess
    payload=launcher._bundle(ROOT)
    payload=payload.removesuffix(b"raise SystemExit(m.main())\n")+b"assert callable(m.observation)\n"
    result=subprocess.run(["/usr/bin/python3","-I","-B","-S","-"], input=payload,
                          capture_output=True,timeout=10)
    assert result.returncode==0 and result.stdout==b"" and result.stderr==b""


@pytest.mark.parametrize("defect", ["present", "symlink", "created", "changed_parent", "unsafe_parent"])
def test_failed_tree_claim_must_be_absent_prepost(runtime, defect):
    _,state,_,_,_ = runtime
    parent = state/"consumed-promotions"
    parent.mkdir(mode=0o700)
    claim = parent/(probe.FAILURE_SOURCE_TREE + ".json")
    if defect == "present":
        write_private(claim,{"state":"RESERVED_NO_REUSE"})
    elif defect == "symlink":
        claim.symlink_to(parent/"never-exists")
    elif defect == "unsafe_parent":
        parent.chmod(0o755)
    genuine = probe.inventory
    def observe_then_change(*args, **kwargs):
        if defect not in ("created", "changed_parent"):
            raise AssertionError("inventory before claim gate")
        result = genuine(*args, **kwargs)
        if defect == "created":
            write_private(claim,{"state":"RESERVED_NO_REUSE"})
        else:
            parent.rename(parent.with_name("moved"))
            parent.mkdir(mode=0o700)
        return result
    with patch.object(probe,"inventory",side_effect=observe_then_change):
        result = observe(runtime)
    assert result["state"] == "BLOCKED" and result["claim_absence_verified"] is False
    assert "inventory" not in result and "family_census" not in result
    assert launcher.validate_receipt(receipt_bytes(result),SHA,RUN)==result


def test_claim_absence_checked_without_creating_parent(runtime):
    _,state,_,_,_=runtime
    result=observe(runtime)
    assert result["claim_absence_verified"] is True and not (state/"consumed-promotions").exists()
    del result["claim_absence_verified"]
    with pytest.raises(ValueError,match="RECEIPT_INVALID"):
        launcher.validate_receipt(receipt_bytes(result),SHA,RUN)


@pytest.fixture
def failure_client(monkeypatch):
    # Deliberately synthetic receipt: exact authentic bytes remain private.
    row = {"schema":"porota.rootless.deploy.v1", "attempt":launcher.FAILURE_RUN_ID+"-1",
        "source_sha":launcher.FAILURE_SOURCE_SHA, "source_tree":probe.FAILURE_SOURCE_TREE,
        "phase":"RETIRED_HISTORY_PREFLIGHT", "state":"BLOQUEADO",
        "failure_signature":"RETIRED_HISTORY_INVENTORY_UNVERIFIED",
        "transport_failure":"HOST_COMMAND_FAILED", "real_orders_sent":None}
    receipt = json.dumps(row).encode()
    raw = io.BytesIO()
    with zipfile.ZipFile(raw,"w") as archive:
        archive.writestr("download.json",b"{}")
        archive.writestr("runtime.json",receipt)
    raw=raw.getvalue()
    for key,value in {"FAILURE_ZIP_BYTES":len(raw),"FAILURE_ZIP_SHA256":hashlib.sha256(raw).hexdigest(),
        "FAILURE_RECEIPT_BYTES":len(receipt),"FAILURE_RECEIPT_SHA256":hashlib.sha256(receipt).hexdigest()}.items():
        monkeypatch.setattr(launcher,key,value)
    monkeypatch.setattr(launcher,"checked_context",lambda env:(SHA,RUN))
    class Client:
        def __init__(self):
            self.calls=[]
            self.attempt={"id":int(launcher.FAILURE_RUN_ID),"run_attempt":1,"head_sha":launcher.FAILURE_SOURCE_SHA,
                          "status":"completed","conclusion":"failure","event":"workflow_dispatch"}
            self.artifact={"id":launcher.FAILURE_ARTIFACT_ID,"size_in_bytes":len(raw),
                "name":launcher.FAILURE_ARTIFACT_NAME,"expired":False,"digest":"sha256:"+launcher.FAILURE_ZIP_SHA256,
                "workflow_run":{"id":int(launcher.FAILURE_RUN_ID),"head_sha":launcher.FAILURE_SOURCE_SHA}}
            self.raw=raw
        def get_json(self,path):
            self.calls.append(path)
            if path.endswith("/attempts/1"):
                return self.attempt
            assert path.endswith("/artifacts/"+str(launcher.FAILURE_ARTIFACT_ID))
            return self.artifact
        def download_zip_into(self,artifact_id,target,**kwargs):
            self.calls.append("zip")
            assert artifact_id==launcher.FAILURE_ARTIFACT_ID and kwargs["expected_size"]==kwargs["max_bytes"]==len(raw)
            target.write(self.raw)
    return Client(),row


def test_failure_receipt_is_bound_before_host_secrets(failure_client,tmp_path):
    client,_=failure_client
    with patch.object(launcher.transport,"connection",side_effect=AssertionError("no host credentials")):
        proof=launcher.verify_failed_promote({},client=client)
    assert proof==launcher.failure_proof(SHA,RUN) and client.calls[-1]=="zip"
    env={"RUNNER_TEMP":str(tmp_path)}
    with pytest.raises(ValueError,match="FAILURE_PROOF_UNVERIFIED"):
        launcher.require_failed_promote_proof(env,SHA,RUN)
    (tmp_path/launcher.FAILURE_PROOF_NAME).write_text(json.dumps(proof,sort_keys=True)+"\n")
    launcher.require_failed_promote_proof(env,SHA,RUN)
    with pytest.raises(ValueError,match="HOST_PROBE_SCOPE_DENIED"):
        launcher.require_failed_promote_proof({**env,"GITHUB_TOKEN":"unsafe"},SHA,RUN)
    with pytest.raises(ValueError,match="FAILURE_PROOF_SCOPE_DENIED"):
        launcher.verify_failed_promote({"DO_SSH_KEY":"unsafe"},client=client)


@pytest.mark.parametrize("defect", ["attempt", "wrong_run", "digest", "bytes", "receipt_pin", "failed_reason"])
def test_failed_promote_proof_rejects_drift(failure_client, monkeypatch, defect):
    client,row=failure_client
    if defect=="attempt":client.attempt["run_attempt"]=2
    elif defect=="wrong_run":client.artifact["workflow_run"]["id"]=1
    elif defect=="digest":client.artifact["digest"]="sha256:"+"0"*64
    elif defect=="bytes":client.raw=b"invalid"
    elif defect=="receipt_pin":monkeypatch.setattr(launcher,"FAILURE_RECEIPT_SHA256","0"*64)
    else:
        row["failure_signature"]="unknown"
        receipt=json.dumps(row).encode();raw=io.BytesIO()
        with zipfile.ZipFile(raw,"w") as archive:
            archive.writestr("download.json",b"{}")
            archive.writestr("runtime.json",receipt)
        client.raw=raw.getvalue()
        for key,value in {"FAILURE_ZIP_BYTES":len(client.raw),"FAILURE_ZIP_SHA256":hashlib.sha256(client.raw).hexdigest(),
            "FAILURE_RECEIPT_BYTES":len(receipt),"FAILURE_RECEIPT_SHA256":hashlib.sha256(receipt).hexdigest()}.items():
            monkeypatch.setattr(launcher,key,value)
        client.artifact.update(size_in_bytes=len(client.raw),digest="sha256:"+launcher.FAILURE_ZIP_SHA256)
        with pytest.raises(ValueError,match="FAILURE_RECEIPT_UNVERIFIED"):
            launcher.verify_failure_zip(client.raw)
        return
    with pytest.raises(ValueError,match="FAILURE_(RUN|ARTIFACT|ARTIFACT_BYTES|RECEIPT_BYTES)_UNVERIFIED"):
        launcher.verify_failed_promote({},client=client)
