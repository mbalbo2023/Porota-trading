"""Local, synthetic only tests for the fixed preclaim observation boundary."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import ast
import fcntl
import errno
import stat
import subprocess
import sys
import hashlib
import io
import json
import os
import re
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
    assert result["inventory"]["schema"] == "rc6.retired-history.v3"
    assert result["inventory"]["cold2_archive_policy"] == "DECOMMISSIONED_OUT_OF_SCOPE"
    assert result["family_census"]["families"]["performance"]["logical_bytes"] == len(b"telemetry-copy")
    assert "inventory_sha256" not in result["inventory"]
    assert result["runtime_validation"] == "NO_VERIFICADO"
    assert launcher.validate_receipt(receipt_bytes(result), SHA, RUN) == result


def test_metadata_receipt_validates_exact_historical_v1_and_v3_policy(runtime):
    observed = observe(runtime)
    current = observed["inventory"]
    old = {key: current[key] for key in ("files", "entries", "bytes")}
    old["schema"] = "rc6.retired-history.v1"
    assert launcher.validate_receipt(receipt_bytes({**observed, "inventory": old}), SHA, RUN)["inventory"] == old
    for forbidden in (
            {**current, "cold2_archive_policy": "PRESERVED"},
            {key: val for key, val in current.items() if key != "cold2_archive_policy"},
            {**old, "cold2_archive_policy": "DECOMMISSIONED_OUT_OF_SCOPE"},
            {**current, "schema": "rc6.retired-history.v2"},
            {**current, "inventory_sha256": "0"*64},
            {**current, "files": -1}):
        with pytest.raises(ValueError, match="RECEIPT_INVALID"):
            launcher.validate_receipt(receipt_bytes({**observed, "inventory": forbidden}), SHA, RUN)


def test_budget_hold_typed_and_census_is_not_an_admission(runtime):
    _, _, _, _, perf = runtime
    # Current dormant local validator uses the successor producer. Historical
    # receipt/source bytes remain unchanged in the independently pinned archives.
    with perf.open("wb") as f:
        f.truncate(2*1024**3+1)
    within = observe(runtime)
    assert within["state"] == "OBSERVED_METADATA_ONLY"
    assert within["inventory"]["bytes"] == 2*1024**3+1
    assert within["deletion_authority"] is False
    assert launcher.validate_receipt(receipt_bytes(within), SHA, RUN) == within
    with perf.open("wb") as f:
        f.truncate(3*1024**3+1)
    result = observe(runtime)
    assert result["state"] == "BLOCKED"
    assert result["reason"] == "RETIRED_HISTORY_INVENTORY_UNVERIFIED"
    assert result["inventory_failure"]["dimension"] == "TOTAL_BYTES"
    assert result["inventory_failure"]["observed"] == 3*1024**3+1
    assert result["inventory_failure"]["limit"] == 3*1024**3
    assert result["family_census"]["families"]["performance"]["logical_bytes"] == 3*1024**3+1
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
    home,_,root,_,_=runtime
    result=probe.access_observation(home,os.getuid(),root,SHA,RUN)
    seen=[]
    @contextmanager
    def connection(env):
        seen.append("strict-connection")
        yield ["ssh"],["scp-not-used"],"target-not-used"
    def ssh_run(ssh, command, *, data, timeout):
        assert ssh==["ssh"]
        assert command==["/usr/bin/python3","-I","-B","-S","-","--access-inspection",SHA,RUN]
        assert isinstance(data,bytes) and timeout==120
        seen.append("fixed-stdin")
        return SimpleNamespace(returncode=0,stdout=receipt_bytes(result),stderr=b"secret-never-published")
    with patch.object(launcher,"checked_context",return_value=(SHA,RUN)), \
         patch.object(launcher,"require_access_predecessors_proof",return_value=None), \
         patch.object(launcher.transport,"connection",side_effect=connection), \
         patch.object(launcher.transport,"ssh_run",side_effect=ssh_run):
        assert launcher.execute({})=={**result,"failed_promote_receipt_verified":True,"prior_diagnostic_receipt_verified":True}
    assert seen==["strict-connection","fixed-stdin"]
    result["raw_path"]="secret-never-published"
    with pytest.raises(ValueError,match="ACCESS_RECEIPT_INVALID"):
        launcher.validate_access_receipt(receipt_bytes(result),SHA,RUN)


def test_context_denied_before_transport_credentials():
    with patch.object(launcher.transport,"connection",side_effect=AssertionError("no credentials")):
        with pytest.raises(ValueError,match="CONTEXT_DENIED"):
            launcher.execute({})


def test_reviewed_catalog_has_exact_protected_readonly_extension():
    manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_text())
    assert guard._preclaim_catalog_contract(ROOT,manifest,managed=True,
        bootstrap_transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))==set()
    assert not (ROOT/guard.WORKFLOWS/guard.PRECLAIM_NAME).exists()
    assert not (ROOT/guard.WORKFLOWS/guard.ACCESS_NAME).exists()
    assert (ROOT/guard.ACCESS_ARCHIVE).is_file()
    assert guard.PRECLAIM_NAME not in manifest["workflow_catalog"]
    assert guard.ACCESS_NAME not in manifest["workflow_catalog"]
    assert guard.ACCESS_NAME not in manifest["operating_workflows"]
    with pytest.raises(guard.WorkflowAuthorityRed,match="PRECLAIM_STAGE_DENIED"):
        guard._preclaim_catalog_contract(ROOT,manifest,managed=False)


@pytest.mark.parametrize("defect",["input","actor","environment","step","secret","upload","command","permission"])
def test_readonly_workflow_contract_denies_scope_drift(defect):
    manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_text())
    raw=guard._access_archive_members(ROOT,manifest[guard.ACCESS_REVISION],
        manifest[guard.ACCESS_RETIREMENT]["current_files_sha256"][guard.ACCESS_ARCHIVE])[guard.ACCESS_WORKFLOW_PATH]
    doc=guard.yaml.load(raw.decode(),Loader=guard._UniqueLoader)
    observe=doc["jobs"]["inspect"]
    if defect=="input":doc["on"]["workflow_dispatch"]["inputs"]={"command":{}}
    elif defect=="actor":observe["if"]="always()"
    elif defect=="environment":observe["environment"]="alternate"
    elif defect=="step":observe["steps"].append({"name":"injection","run":"exit 0"})
    elif defect=="secret":observe["steps"][2]["env"]["EXTRA"]="${{ secrets.EXTRA }}"
    elif defect=="upload":observe["steps"][3]["with"]["path"]="${{ runner.temp }}"
    elif defect=="command":observe["steps"][2]["run"]+="\nssh raw-command"
    elif defect=="permission":doc["permissions"]["contents"]="write"
    with pytest.raises(guard.WorkflowAuthorityRed,match="ACCESS_WORKFLOW_CONTRACT"):
        guard._access_workflow_contract(doc)


@pytest.mark.parametrize("defect",["missing","authority","previous_pin","workflow_bytes","source_bytes","old_reintroduced","archive","access_archive","access_reintroduced","access_symlink","retirement_missing","retirement_lineage","retirement_admission",
    "budget_missing","budget_lineage","budget_authority","budget_limit","budget_source_bytes"])
def test_preclaim_manifest_successor_and_source_pins_fail_closed(tmp_path,defect):
    manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_text())
    helper=guard._root_storage_bootstrap_module(ROOT)
    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)
    for rel in guard.ACCESS_RETIREMENT_FILES:
        destination=tmp_path/rel
        destination.parent.mkdir(parents=True,exist_ok=True)
        raw=(ROOT/rel).read_bytes()
        destination.write_bytes(helper.project_source(rel,raw) if rel in helper.PIN_PAIRS else raw)
    (tmp_path/guard.WORKFLOWS).mkdir(parents=True,exist_ok=True)
    assert guard._preclaim_catalog_contract(tmp_path,manifest,managed=True)==set()
    if defect=="missing":
        del manifest[guard.ACCESS_REVISION]
    elif defect=="authority":
        manifest[guard.ACCESS_REVISION]["release_authority"]=True
    elif defect=="previous_pin":
        manifest[guard.PRECLAIM_REVISION]["previous_canary_test_sha256"]="0"*64
    elif defect=="old_reintroduced":
        path=tmp_path/guard.WORKFLOWS/guard.PRECLAIM_NAME
        path.write_text("name: unauthorized\n")
    elif defect in ("archive","access_archive"):
        path=tmp_path/(guard.PRECLAIM_ARCHIVE if defect=="archive" else guard.ACCESS_ARCHIVE)
        path.write_bytes(path.read_bytes()+b"\n# drift\n")
    elif defect=="access_reintroduced":
        (tmp_path/guard.ACCESS_WORKFLOW_PATH).write_text("name: unauthorized\n")
    elif defect=="access_symlink":
        (tmp_path/guard.ACCESS_WORKFLOW_PATH).symlink_to(tmp_path/"absent")
    elif defect=="retirement_missing":
        del manifest[guard.ACCESS_RETIREMENT]
    elif defect=="retirement_lineage":
        manifest[guard.ACCESS_RETIREMENT]["previous_access_revision_sha256"]="0"*64
    elif defect=="retirement_admission":
        manifest[guard.ACCESS_RETIREMENT]["runtime_authority"]=True
    elif defect=="budget_missing":
        del manifest[guard.RETIRED_BUDGET_REVISION]
    elif defect=="budget_lineage":
        manifest[guard.RETIRED_BUDGET_REVISION]["previous_access_retirement_revision_sha256"]="0"*64
    elif defect=="budget_authority":
        manifest[guard.RETIRED_BUDGET_REVISION]["runtime_authority"]=True
    elif defect=="budget_limit":
        manifest[guard.RETIRED_BUDGET_REVISION]["current_max_bytes"]=4*1024**3
    elif defect=="budget_source_bytes":
        path=tmp_path/"scripts/rc6_retired_runtime_custody.py"
        path.write_bytes(path.read_bytes()+b"\n# drift\n")
    else:
        path=tmp_path/(guard.ACCESS_NEW_FILES[0] if defect=="workflow_bytes" else guard.ACCESS_NEW_FILES[1])
        path.write_bytes((path.read_bytes() if path.exists() else b"")+b"\n# drift\n")
    with pytest.raises(guard.WorkflowAuthorityRed,match="(PRECLAIM|ACCESS|RETIRED_BUDGET)_(REVISION_INVALID|RETIREMENT_REVISION_INVALID|SOURCE_BYTES_DRIFT|WORKFLOW_REINTRODUCED|ARCHIVE_INVALID)"):
        guard._preclaim_catalog_contract(tmp_path,manifest,managed=True)


def test_bundled_probe_is_importable_in_isolated_memory_only():
    payload=launcher._bundle(ROOT)
    payload=payload.removesuffix(b"raise SystemExit(m.main())\n")+b"assert callable(m.observation)\n"
    # Local exact-image tests use its pinned interpreter, not the Droplet's
    # fixed absolute interpreter. Keep isolated flags and the remote contract.
    result=subprocess.run([sys.executable,"-I","-B","-S","-"], input=payload,
                          capture_output=True,timeout=10)
    assert result.returncode==0 and result.stdout==b"" and result.stderr==b""


def _literal_absolute_local_python_calls(source):
    """Detect direct local subprocess Python literals, not remote argv assertions."""
    tree = ast.parse(source)
    subprocess_names = {"subprocess"}
    methods = {"run", "Popen", "call", "check_call", "check_output"}
    imported_methods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            subprocess_names.update(a.asname or a.name for a in node.names if a.name == "subprocess")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            imported_methods.update(a.asname or a.name for a in node.names if a.name in methods)
    violations = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        direct = (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                  and fn.value.id in subprocess_names and fn.attr in methods)
        direct = direct or (isinstance(fn, ast.Name) and fn.id in imported_methods)
        if not direct:
            continue
        argv = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
        if isinstance(argv, (ast.List, ast.Tuple)) and argv.elts:
            argv = argv.elts[0]
        executable = next((k.value for k in node.keywords if k.arg == "executable"), None)
        for candidate in (argv, executable):
            if (isinstance(candidate, ast.Constant) and isinstance(candidate.value, str)
                    and re.fullmatch(r"/(?:[^/]+/)*python(?:\d+(?:\.\d+)*)?", candidate.value)):
                violations.append((node.lineno, candidate.value))
    return violations


def test_local_python_subprocess_paths_are_portable():
    # RED controls reproduce the failure, including alias and executable override.
    assert _literal_absolute_local_python_calls('import subprocess\nsubprocess.run(["/usr/bin/python3", "-I"])') == [(2, "/usr/bin/python3")]
    assert _literal_absolute_local_python_calls('from subprocess import Popen as launch\nlaunch(["python"], executable="/usr/local/bin/python3.12")') == [(2, "/usr/local/bin/python3.12")]
    # Fixed remote transport remains intentionally absolute and is not a local launch.
    assert not _literal_absolute_local_python_calls('import subprocess\nassert command == ["/usr/bin/python3", "-I"]\nsubprocess.run([sys.executable, "-I"])')
    failures = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        failures.extend((str(path.relative_to(ROOT)), line, executable)
                        for line, executable in _literal_absolute_local_python_calls(path.read_bytes()))
    assert not failures, f"Local test Python must use sys.executable (keep remote contracts fixed): {failures}"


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


# Distinct metadata-only successor regressions; no network or host.
@pytest.fixture
def database(tmp_path):
    db = tmp_path / 'data' / 'paper_v17' / 'observer_v17.db'
    db.parent.mkdir(parents=True)
    db.write_bytes(b'never read native')
    (db.parent / (db.name + '.performance.sqlite')).write_bytes(b'perf')
    cold = db.parent.parent / 'deploy' / 'rc6-failed-cold-private'
    cold.mkdir(parents=True)
    (cold/'subtree').mkdir()
    (cold/'subtree'/'unique-private-name').write_bytes(b'cold')
    shadow = db.parent/'artifacts'/db.name/'dynamic-shadow'
    shadow.mkdir(parents=True)
    (shadow/'private-payload').write_bytes(b'shadow')
    return db


def assert_failure(result, reason, family, op, loc, relation, depth=None):
    assert set(result) == {'state','failure'} and result['state']=='BLOCKED'
    failure=result['failure']
    assert set(failure) == {'reason','family','operation','location','depth','metadata_relation','metadata','errno','ancestor_metadata_drift'}
    assert (failure['reason'],failure['family'],failure['operation'],failure['location'],failure['metadata_relation']) == (reason,family,op,loc,relation)
    if depth is not None:
        assert failure['depth']==depth
    assert 'private' not in repr(result)
    return failure


def test_distinct_full_census_never_opens_payload_or_writes(database, monkeypatch):
    original = os.open
    def checked(name, flags, *args, **kwargs):
        assert flags & os.O_DIRECTORY and flags & os.O_NOFOLLOW
        assert not flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC)
        return original(name, flags, *args, **kwargs)
    monkeypatch.setattr(os, 'open', checked)
    assert probe.access_inspection(database) == {'state':'OBSERVED_METADATA_ONLY','families': {
        'performance':{'files':1,'entries':1,'logical_bytes':4},
        'shadow':{'files':1,'entries':2,'logical_bytes':6},
        'cold2':{'files':1,'entries':3,'logical_bytes':4}}}


def test_denied_lstat_records_parent_not_unseen_target(database, monkeypatch):
    genuine = os.stat
    def denied(name, *args, **kwargs):
        if name == 'unique-private-name':
            raise PermissionError(errno.EACCES,'do not publish: secret/path')
        return genuine(name,*args,**kwargs)
    monkeypatch.setattr(os,'stat',denied)
    failure=assert_failure(probe.access_inspection(database),'ACCESS_DENIED','cold2','LSTAT','DESCENDANT','PARENT',2)
    parent=database.parent.parent/'deploy'/'rc6-failed-cold-private'/'subtree'
    meta=parent.lstat()
    assert failure['errno']=='EACCES' and not failure['ancestor_metadata_drift']
    assert failure['metadata']=={'uid':meta.st_uid,'gid':meta.st_gid,'mode':stat.S_IMODE(meta.st_mode),
        'owner_matches':meta.st_uid==os.geteuid(),'group_matches':meta.st_gid in {os.getegid(), *os.getgroups()}}


@pytest.mark.parametrize('error',[errno.EACCES,errno.EPERM])
def test_denied_scandir_records_target_meta(database, monkeypatch,error):
    genuine = os.scandir
    bad_dir=database.parent.parent/'deploy'/'rc6-failed-cold-private'/'subtree'
    target=bad_dir.stat()
    def denied(fd):
        if os.fstat(fd).st_ino==target.st_ino:
            raise PermissionError(error,'forbidden/raw/secret')
        return genuine(fd)
    monkeypatch.setattr(os,'scandir',denied)
    failure=assert_failure(probe.access_inspection(database),'ACCESS_DENIED','cold2','SCANDIR','DESCENDANT','TARGET',1)
    assert failure['errno']==errno.errorcode[error] and not failure['ancestor_metadata_drift']
    assert failure['metadata']['uid']==target.st_uid and failure['metadata']['mode']==stat.S_IMODE(target.st_mode)


def test_denied_directory_open_records_actual_stage(database,monkeypatch):
    genuine=os.open
    target=(database.parent/'artifacts'/database.name/'dynamic-shadow').stat()
    def denied(name,flags,*args,**kwargs):
        if name=='.' and os.fstat(kwargs['dir_fd']).st_ino==target.st_ino:
            raise PermissionError(errno.EACCES,'raw/never')
        return genuine(name,flags,*args,**kwargs)
    monkeypatch.setattr(os,'open',denied)
    assert_failure(probe.access_inspection(database),'ACCESS_DENIED','shadow','OPEN_DIRECTORY','SHADOW_ROOT','TARGET',0)


def test_discovery_denial_is_not_inferred_child_failure(database,monkeypatch):
    genuine=os.stat
    def denied(name,*args,**kwargs):
        if name=='artifacts':
            raise PermissionError(errno.EACCES,'private/path')
        return genuine(name,*args,**kwargs)
    monkeypatch.setattr(os,'stat',denied)
    assert_failure(probe.access_inspection(database),'ACCESS_DENIED','shadow','LSTAT','SHADOW_ARTIFACT_PARENT','PARENT',0)


def test_symlink_declines_and_never_traverses(database):
    path=database.parent/'artifacts'/database.name/'dynamic-shadow'
    (path/'not-a-root').symlink_to('/tmp', target_is_directory=True)
    assert_failure(probe.access_inspection(database),'SHAPE_INVALID','shadow','LSTAT','DESCENDANT','TARGET',1)


def test_budget_exhaustion_no_partial_counts(database,monkeypatch):
    monkeypatch.setattr(probe,'MAX_CENSUS_ENTRIES',1)
    value=probe.access_inspection(database)
    assert value['state']=='BLOCKED' and 'families' not in value and value['failure']['reason']=='BUDGET'


def test_deadline_exhaustion_no_partial_counts(database,monkeypatch):
    times=iter([1,2,3,4,5,20,21])
    monkeypatch.setattr(probe.time,'monotonic',lambda:next(times,30))
    value=probe.access_inspection(database)
    assert value['state']=='BLOCKED' and 'families' not in value and value['failure']['reason']=='BUDGET'


def test_change_before_recheck_discards_census(database,monkeypatch):
    genuine=os.stat
    count=0
    def modified(name,*args,**kwargs):
        nonlocal count
        if name=='unique-private-name':
            count+=1
            if count==2:
                with (database.parent.parent/'deploy'/'rc6-failed-cold-private'/'subtree'/name).open('ab') as stream:
                    stream.write(b'drift')
        return genuine(name,*args,**kwargs)
    monkeypatch.setattr(os,'stat',modified)
    assert_failure(probe.access_inspection(database),'CHANGED','cold2','RECHECK','DESCENDANT','TARGET',2)


def test_successor_observation_rebinds_before_and_after_and_discards_drift(database,monkeypatch):
    calls=[]
    @contextmanager
    def locked(*args):
        calls.append('lock'); yield; calls.append('unlock')
    monkeypatch.setattr(probe,'shared_existing_locks',locked)
    monkeypatch.setattr(probe,'bound_predecessor',lambda *args: calls.append('receipt') or 'digest')
    monkeypatch.setattr(probe,'absent_failed_claim',lambda *args: calls.append('claim') or None)
    monkeypatch.setattr(probe,'trusted_rootless_pause',lambda **kw: calls.append('pause') or {'pause':True})
    root=database.parent.parent.parent
    observed=probe.access_observation(root,os.getuid(),root,'a'*40,'52619999999')
    assert observed['state']=='OBSERVED_METADATA_ONLY'
    assert observed['schema']==probe.ACCESS_SCHEMA and observed['prior_diagnostic_run_id']=='52614869777'
    assert observed['claim_absence_verified'] and observed['persistent_pause_verified']
    assert observed['deletion_authority'] is False and observed['runtime_validation']=='NO_VERIFICADO'
    assert calls==['lock','receipt','claim','pause','receipt','pause','claim','unlock']
    seq=iter(['digest','changed']); monkeypatch.setattr(probe,'bound_predecessor',lambda *args:next(seq))
    rejected=probe.access_observation(root,os.getuid(),root,'a'*40,'52619999999')
    assert rejected['state']=='BLOCKED' and rejected['reason']=='PREDECESSOR_CHANGED'
    assert 'access_inspection' not in rejected and not rejected['claim_absence_verified']


def test_old_main_cli_and_previous_run_rejected_before_identity(monkeypatch):
    monkeypatch.setattr(probe.pwd,'getpwuid',lambda _:pytest.fail('identity reached for prohibited dispatch'))
    for argv in (["probe",'a'*40,'52619999999'],["probe",'--access-inspection','a'*40,'52614869777']):
        monkeypatch.setattr(probe.sys,'argv',argv)
        assert probe.main()==2


def test_shared_root_lstat_denial_has_no_unseen_meta(database,monkeypatch):
    genuine=os.stat
    def denied(name,*args,**kwargs):
        if name=='/':
            raise PermissionError(errno.EACCES,'private/root')
        return genuine(name,*args,**kwargs)
    monkeypatch.setattr(os,'stat',denied)
    failure=assert_failure(probe.access_inspection(database),'ACCESS_DENIED','shared','LSTAT','DATABASE_ANCESTOR','NONE',0)
    assert failure['metadata'] is None and failure['errno']=='EACCES'


def test_unrelated_directory_churn_preserves_denial_but_marks_drift(database,monkeypatch):
    genuine=os.scandir
    target=(database.parent.parent/'deploy'/'rc6-failed-cold-private'/'subtree').stat()
    def denied(fd):
        if os.fstat(fd).st_ino==target.st_ino:
            (database.parent/'unrelated-new-file').touch()
            raise PermissionError(errno.EPERM,'secret')
        return genuine(fd)
    monkeypatch.setattr(os,'scandir',denied)
    failure=assert_failure(probe.access_inspection(database),'ACCESS_DENIED','cold2','SCANDIR','DESCENDANT','TARGET',1)
    assert failure['errno']=='EPERM' and failure['ancestor_metadata_drift'] is True


def test_structural_mode_change_invalidates_denial(database,monkeypatch):
    genuine=os.scandir
    target=(database.parent.parent/'deploy'/'rc6-failed-cold-private'/'subtree').stat()
    def denied(fd):
        if os.fstat(fd).st_ino==target.st_ino:
            database.parent.chmod(0o700)
            raise PermissionError(errno.EACCES,'secret')
        return genuine(fd)
    monkeypatch.setattr(os,'scandir',denied)
    failure=assert_failure(probe.access_inspection(database),'CHANGED','shared','RECHECK','DATABASE_PARENT','TARGET')
    assert failure['errno'] is None and not failure['ancestor_metadata_drift']


def test_unclassified_errno_bounded_and_not_access_denied(database,monkeypatch):
    genuine=os.scandir
    target=(database.parent.parent/'deploy'/'rc6-failed-cold-private'/'subtree').stat()
    def denied(fd):
        if os.fstat(fd).st_ino==target.st_ino:
            raise OSError(errno.EIO,'private/uncategorized/path')
        return genuine(fd)
    monkeypatch.setattr(os,'scandir',denied)
    failure=assert_failure(probe.access_inspection(database),'IO_ERROR','cold2','SCANDIR','DESCENDANT','TARGET',1)
    assert failure['errno']=='OTHER'


# Prior physical receipt binding and strict successor schema regressions.
def old_blocked():
    return {'schema': probe.SCHEMA, 'state': 'BLOCKED', 'source_sha': launcher.PRIOR_DIAGNOSTIC_SOURCE_SHA,
            'run_id': launcher.PRIOR_DIAGNOSTIC_RUN_ID, 'run_attempt': 1, 'failed_promote_run_id': launcher.FAILURE_RUN_ID,
            'predecessor_attempt': probe.PREDECESSOR['attempt'], 'read_only': True, 'inventory_hash_bytes': False,
            'runtime_validation': 'NO_VERIFICADO', 'deletion_authority': False, 'live_database_safety': 'NO_VERIFICADO',
            'live_roles': 'NO_VERIFICADO', 'effective_pause_gate': 'NO_VERIFICADO',
            'predecessor_receipt_verified': True, 'persistent_pause_verified': True,
            'claim_absence_verified': True, 'failed_promote_receipt_verified': True,
            'family_census': {'state': 'NO_VERIFICADO'}, 'reason': 'RETIRED_HISTORY_INVENTORY_UNVERIFIED',
            'inventory_failure': {'schema':'rc6.retired-history-inventory-failure.v1',
                'reason':'RETIRED_HISTORY_ACCESS_DENIED'}}


class PriorClient:
    def __init__(self, monkeypatch):
        receipt = json.dumps(old_blocked()).encode()
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as z:
            z.writestr(launcher.PRIOR_DIAGNOSTIC_RECEIPT_NAME, receipt)
        self.raw = stream.getvalue()
        for k,v in {'PRIOR_DIAGNOSTIC_ZIP_BYTES':len(self.raw),
                    'PRIOR_DIAGNOSTIC_ZIP_SHA256':hashlib.sha256(self.raw).hexdigest(),
                    'PRIOR_DIAGNOSTIC_RECEIPT_BYTES':len(receipt),
                    'PRIOR_DIAGNOSTIC_RECEIPT_SHA256':hashlib.sha256(receipt).hexdigest()}.items():
            monkeypatch.setattr(launcher, k, v)
        self.attempt = {'id': int(launcher.PRIOR_DIAGNOSTIC_RUN_ID), 'run_attempt':1,'run_number':1,
                        'workflow_id':launcher.PRIOR_DIAGNOSTIC_WORKFLOW_ID,'path':launcher.PRIOR_DIAGNOSTIC_WORKFLOW_PATH,
                        'head_sha':launcher.PRIOR_DIAGNOSTIC_SOURCE_SHA,'head_branch':'main','status':'completed',
                        'conclusion':'success','event':'workflow_dispatch',
                        'actor': {'login':'mbalbo2023','id':151845499},
                        'triggering_actor': {'login':'mbalbo2023','id':151845499}}
        self.artifact = {'id':launcher.PRIOR_DIAGNOSTIC_ARTIFACT_ID,'size_in_bytes':len(self.raw),
                         'name':launcher.PRIOR_DIAGNOSTIC_ARTIFACT_NAME,'expired':False,
                         'digest':'sha256:'+launcher.PRIOR_DIAGNOSTIC_ZIP_SHA256,
                         'workflow_run':{'id':int(launcher.PRIOR_DIAGNOSTIC_RUN_ID),'head_sha':launcher.PRIOR_DIAGNOSTIC_SOURCE_SHA,
                             'head_branch':'main','repository_id':1338680554,'head_repository_id':1338680554}}
        self.calls=[]
    def get_json(self,path):
        self.calls.append(path)
        if path.endswith('/attempts/1'): return self.attempt
        assert path.endswith('/artifacts/'+str(launcher.PRIOR_DIAGNOSTIC_ARTIFACT_ID))
        return self.artifact
    def download_zip_into(self,artifact_id,target,**kwargs):
        assert artifact_id==launcher.PRIOR_DIAGNOSTIC_ARTIFACT_ID
        assert kwargs['expected_size']==kwargs['max_bytes']==launcher.PRIOR_DIAGNOSTIC_ZIP_BYTES
        self.calls.append('zip')
        target.write(self.raw)


@pytest.fixture
def prior_client(monkeypatch):
    monkeypatch.setattr(launcher,'checked_context',lambda _: (SHA,RUN))
    return PriorClient(monkeypatch)


def test_prior_typed_exact_receipt_before_host(prior_client):
    with patch.object(launcher.transport,'connection',side_effect=AssertionError('no host')):
        assert launcher.verify_prior_diagnostic({},client=prior_client)==launcher.prior_diagnostic_proof()
    assert prior_client.calls[-1]=='zip'


@pytest.mark.parametrize('defect',['attempt','run_number','source','actor','artifact_run','digest','bytes','receipt_hash','host_key'])
def test_prior_proof_denies_drift(prior_client,monkeypatch,defect):
    c=prior_client
    env={}
    if defect=='attempt':c.attempt['run_attempt']=2
    elif defect=='run_number':c.attempt['run_number']=2
    elif defect=='source':c.attempt['head_sha']='0'*40
    elif defect=='actor':c.attempt['triggering_actor']['id']=123
    elif defect=='artifact_run':c.artifact['workflow_run']['id']=1
    elif defect=='digest':c.artifact['digest']='sha256:'+'0'*64
    elif defect=='bytes':c.raw=b'tampered'
    elif defect=='receipt_hash':monkeypatch.setattr(launcher,'PRIOR_DIAGNOSTIC_RECEIPT_SHA256','0'*64)
    else:env['DO_SSH_KEY']='must-not-be-used'
    with patch.object(launcher.transport,'connection',side_effect=AssertionError('no host')):
        with pytest.raises(ValueError,match='PRIOR_DIAGNOSTIC_'):
            launcher.verify_prior_diagnostic(env,client=c)


def test_both_proofs_needed_and_prior_exact_run_bound(tmp_path,prior_client,monkeypatch):
    monkeypatch.setattr(launcher,'verify_failed_promote',lambda env,client:launcher.failure_proof(SHA,RUN))
    proof=launcher.verify_access_predecessors({},client=prior_client)
    env={'RUNNER_TEMP':str(tmp_path)}
    with pytest.raises(ValueError, match='ACCESS_PROOF_UNVERIFIED'):
        launcher.require_access_predecessors_proof(env,SHA,RUN)
    path=tmp_path/launcher.ACCESS_PROOF_NAME
    path.write_text(json.dumps(proof,sort_keys=True)+'\n')
    launcher.require_access_predecessors_proof(env,SHA,RUN)
    with pytest.raises(ValueError,match='HOST_PROBE_SCOPE_DENIED'):
        launcher.require_access_predecessors_proof({**env,'GITHUB_TOKEN':'not-host'},SHA,RUN)
    with pytest.raises(ValueError,match='ACCESS_PROOF_UNVERIFIED'):
        launcher.require_access_predecessors_proof(env,SHA,str(int(RUN)+1))
    del proof['prior_diagnostic']
    path.write_text(json.dumps(proof,sort_keys=True)+'\n')
    with pytest.raises(ValueError,match='ACCESS_PROOF_UNVERIFIED'):
        launcher.require_access_predecessors_proof(env,SHA,RUN)


def access_blocked():
    row=old_blocked()
    for k in ('failed_promote_receipt_verified','inventory_failure','family_census'):row.pop(k)
    row.update(schema=probe.ACCESS_SCHEMA,source_sha=SHA,run_id=RUN,prior_diagnostic_run_id=launcher.PRIOR_DIAGNOSTIC_RUN_ID)
    row['access_inspection']={'state':'BLOCKED','failure':{'reason':'ACCESS_DENIED','errno':'EACCES','family':'shadow',
        'operation':'OPEN_DIRECTORY','location':'DESCENDANT','depth':4,'metadata_relation':'TARGET',
        'ancestor_metadata_drift':False,'metadata':{'uid':1000,'gid':1000,'mode':0o700,'owner_matches':True,'group_matches':True}}}
    return row


@pytest.mark.parametrize('defect',['raw_path','unknown_family','wrong_errno','relation','mode','uid','bool_drift','missing_binding','extra_metadata','forged_authority','negative_depth'])
def test_strict_access_receipt_denies_unsafe_fields(defect):
    row=access_blocked()
    assert launcher.validate_access_receipt(json.dumps(row).encode(),SHA,RUN)==row
    f=row['access_inspection']['failure']
    if defect=='raw_path':f['raw_path']='/private'
    elif defect=='unknown_family':f['family']='/private'
    elif defect=='wrong_errno':f['errno']='ENOENT'
    elif defect=='relation':f['metadata_relation']='NONE'
    elif defect=='mode':f['metadata']['mode']=0o100000
    elif defect=='uid':f['metadata']['uid']=2**32
    elif defect=='bool_drift':f['ancestor_metadata_drift']=1
    elif defect=='missing_binding':row.pop('prior_diagnostic_run_id')
    elif defect=='extra_metadata':f['metadata']['name']='private'
    elif defect=='forged_authority':row['runtime_validation']='VALIDADO_RUNTIME'
    else:f['depth']=-1
    with pytest.raises(ValueError,match='ACCESS_RECEIPT_INVALID'):
        launcher.validate_access_receipt(json.dumps(row).encode(),SHA,RUN)


def test_fixed_stdin_transport_and_no_old_cli(monkeypatch):
    row=access_blocked();seen=[]
    @contextmanager
    def connect(env):
        seen.append('connection')
        yield ['ssh'],['scp-not-used'],'target-not-used'
    def ssh(ssh,command,*,data,timeout):
        assert ssh==['ssh']
        assert command==['/usr/bin/python3','-I','-B','-S','-','--access-inspection',SHA,RUN]
        assert isinstance(data,bytes) and timeout==120
        seen.append('fixed-stdin')
        return SimpleNamespace(returncode=0,stdout=json.dumps(row).encode(),stderr=b'never-published')
    with patch.object(launcher,'checked_context',return_value=(SHA,RUN)), \
         patch.object(launcher,'require_access_predecessors_proof'), \
         patch.object(launcher.transport,'connection',side_effect=connect), \
         patch.object(launcher.transport,'ssh_run',side_effect=ssh):
        assert launcher.execute({})=={**row,'failed_promote_receipt_verified':True,'prior_diagnostic_receipt_verified':True}
    assert seen==['connection','fixed-stdin']
    for argv in (['launcher'], ['launcher','--verify-failure']):
        monkeypatch.setattr(sys,'argv',argv)
        with patch.object(launcher,'execute',side_effect=AssertionError('retired authority')):
            with pytest.raises(SystemExit) as exc:launcher.main()
        assert exc.value.code==2
    # Synthetic local invocation; the SSH command above still requires the
    # exact remote /usr/bin/python3 transport.
    remote=subprocess.run([sys.executable,'-I','-B','-S','-',SHA,RUN],input=launcher._bundle(launcher.REPO),capture_output=True,timeout=10)
    assert remote.returncode==2 and remote.stdout==b'' and remote.stderr==b''


@pytest.mark.parametrize('k,v',[('GITHUB_RUN_NUMBER','2'),('GITHUB_RUN_ATTEMPT','2'),('GITHUB_WORKFLOW_REF','mbalbo2023/Porota-trading/.github/workflows/rc6-retired-history-preclaim-readonly.yml@refs/heads/main')])
def test_prior_or_repeat_authority_rejected_before_shell(k,v):
    env={**launcher.ENV_REQUIRED,'GITHUB_SHA':SHA,'GITHUB_RUN_ID':RUN,'GITHUB_WORKFLOW_SHA':SHA,
         'GITHUB_WORKFLOW_REF':launcher.WORKFLOW,'GITHUB_WORKSPACE':str(launcher.REPO)}
    env[k]=v
    with patch.object(launcher.subprocess,'run',side_effect=AssertionError('no subprocess')):
        with pytest.raises(ValueError,match='CONTEXT_DENIED'):
            launcher.checked_context(env)


def test_consumed_authority_denies_even_exact_new_context_and_cli(monkeypatch):
    env={**launcher.ENV_REQUIRED,'GITHUB_SHA':SHA,'GITHUB_RUN_ID':RUN,'GITHUB_WORKFLOW_SHA':SHA,
         'GITHUB_WORKFLOW_REF':launcher.WORKFLOW,'GITHUB_WORKSPACE':str(launcher.REPO)}
    with patch.object(launcher.subprocess,'run',side_effect=AssertionError('no subprocess')), \
         patch.object(launcher.transport,'connection',side_effect=AssertionError('no transport')), \
         patch.object(launcher,'GitHubReadOnlyREST',side_effect=AssertionError('no REST')):
        with pytest.raises(ValueError,match='CONTEXT_DENIED'):
            launcher.execute(env)
        with pytest.raises(ValueError,match='CONTEXT_DENIED'):
            launcher.verify_access_predecessors(env)
        for mode in ('--verify-access-predecessors','--access-inspection','--verify-failure'):
            monkeypatch.setattr(sys,'argv',['launcher',mode])
            with pytest.raises(SystemExit) as exc:
                launcher.main()
            assert exc.value.code==2
    monkeypatch.setattr(sys,'argv',['probe','--access-inspection',SHA,RUN])
    with patch.object(probe,'access_observation',side_effect=AssertionError('no observation')):
        assert probe.main()==2
