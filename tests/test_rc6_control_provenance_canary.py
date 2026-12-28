"""Synthetic transport canary regressions; never a release-control receipt."""
import copy
import hashlib
import io
import json
import zipfile

import pytest

from scripts import rc6_control_provenance_canary as c


def stamp(sec):
    return f"2026-12-27T14:00:{sec:02}Z"


def fixture():
    expected = dict(workflow_id=100, main_sha="a" * 40, run_id=200,
                    run_attempt=1, consumer_job_id=304)
    run = dict(id=200, run_attempt=1, workflow_id=100, head_sha="a" * 40,
               head_branch="main", path=c.WORKFLOW_PATH, name=c.WORKFLOW_NAME,
               event="workflow_dispatch", status="in_progress", conclusion=None,
               repository={"full_name": c.REPO},
               head_repository={"full_name": c.REPO}, run_started_at=stamp(0))
    jobs = []
    for i, name in enumerate(c.JOB_NAMES):
        jobs.append(dict(id=301+i, run_id=200, run_attempt=1, head_sha="a"*40,
                         name=name, status="completed" if i < 3 else "in_progress",
                         conclusion="success" if i < 3 else None,
                         started_at=stamp(2+i*10), completed_at=stamp(7+i*10) if i < 3 else None,
                         steps=[dict(number=1, name=c.STEPS[i], status="completed",
                                     conclusion="success")] if i < 3 else []))
    payload = {"schema": c.PAYLOAD_SCHEMA, "purpose": "SYNTHETIC_TRANSPORT_ONLY",
               "run_id": 200, "run_attempt": 1, "automatic_go": False}
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as a:
        a.writestr(c.FILENAME, json.dumps(payload, sort_keys=True))
    raw = z.getvalue()
    artifact = dict(id=400, name=c.artifact_name(expected), expired=False,
                    digest="sha256:"+hashlib.sha256(raw).hexdigest(), size_in_bytes=len(raw),
                    workflow_run={"id":200, "head_sha":"a"*40},
                    created_at=stamp(23), updated_at=stamp(24))
    workflow = dict(id=100, path=c.WORKFLOW_PATH, name=c.WORKFLOW_NAME, state="active")
    obs = dict(run=run, attempt=copy.deepcopy(run), workflow=workflow,
               jobs={"total_count":4,"jobs":jobs},
               listing={"total_count":1,"artifacts":[copy.deepcopy(artifact)]},
               artifact=artifact)
    return expected, obs, raw


def verify(expected, obs, raw, final=None):
    return c.verify_injected_transport(expected=expected, observed=obs,
        reobserved=copy.deepcopy(obs) if final is None else final, raw_zip=raw)


def test_matched_injected_metadata_bytes_remain_synthetic_hold():
    e,o,z = fixture()
    result = verify(e,o,z)
    assert result["status"] == "SYNTHETIC_TRANSPORT_MATCH_ONLY"
    assert result["trusted_provenance"] == "NO_VERIFICADO"
    assert result["artifact_id"] == 400
    for key in ("artifact_admission", "runtime_authority", "release_authority",
                "physical_custody_certified", "automatic_go", "real_github_observed"):
        assert result[key] is False


@pytest.mark.parametrize("mutate", [
    lambda e,o: e.update(workflow_id=True),
    lambda e,o: e.update(run_attempt=2),
    lambda e,o: o["workflow"].update(path=".github/workflows/porota-predeploy-v2.yml"),
    lambda e,o: o["run"].update(head_branch="branch"),
    lambda e,o: o["attempt"].update(run_attempt=2),
    lambda e,o: o["jobs"]["jobs"][0].update(conclusion="failure"),
    lambda e,o: o["jobs"]["jobs"][1].update(started_at=stamp(7)),
    lambda e,o: o["jobs"]["jobs"][2]["steps"][0].update(conclusion="skipped"),
    lambda e,o: o["jobs"]["jobs"][3].update(id=301),
    lambda e,o: o["jobs"].update(total_count=5),
    lambda e,o: o["listing"]["artifacts"].append(copy.deepcopy(o["artifact"])),
    lambda e,o: o["artifact"].update(expired=True),
    lambda e,o: o["artifact"].update(created_at=stamp(12)),
    lambda e,o: o["artifact"].update(digest="sha256:"+"f"*64),
])
def test_mismatch_fails_closed(mutate):
    e,o,z = fixture()
    mutate(e,o)
    with pytest.raises(c.CanaryHold):
        verify(e,o,z)


def reseal(o,raw):
    for row in (o["artifact"],o["listing"]["artifacts"][0]):
        row.update(size_in_bytes=len(raw),digest="sha256:"+hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize("member,payload,trail", [
    ("rc6-control-ci-partition.json", "{}", b""),
    (c.FILENAME, '{"schema":"rc6.control-ci-partition.v1"}', b""),
    (c.FILENAME, '{"schema":"x","schema":"y"}', b""),
    (c.FILENAME, '{}', b"trailer"),
    ("../"+c.FILENAME, "{}", b""),
])
def test_resealed_foreign_payload_or_unsafe_archive_is_red(member,payload,trail):
    e,o,_ = fixture()
    z=io.BytesIO()
    with zipfile.ZipFile(z,"w",zipfile.ZIP_DEFLATED) as a:
        a.writestr(member,payload)
    raw=z.getvalue()+trail
    reseal(o,raw)
    with pytest.raises(c.CanaryHold):
        verify(e,o,raw)


def test_reobservation_race_and_wrong_raw_bytes_red():
    e,o,z=fixture()
    last=copy.deepcopy(o); last["run"]["run_attempt"]=2
    with pytest.raises(c.CanaryHold): verify(e,o,z,last)
    with pytest.raises(c.CanaryHold): verify(e,o,z+b"x")


def test_snapshot_size_type_and_typed_race_red():
    e,o,z=fixture()
    o["run"]["unused"] = "x"*2049
    with pytest.raises(c.CanaryHold): verify(e,o,z)
    e,o,z=fixture()
    o["run"]["unused"] = False
    last=copy.deepcopy(o); last["run"]["unused"]=0
    with pytest.raises(c.CanaryHold): verify(e,o,z,last)


@pytest.fixture
def catalog(tmp_path):
    from pathlib import Path
    import shutil
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root/".github/workflows",tmp_path/".github/workflows")
    shutil.copyfile(root/".github/dependabot.yml",tmp_path/".github/dependabot.yml")
    (tmp_path/"ops/policy").mkdir(parents=True)
    for name in ("retired-workflows.json","porota-policy.yaml"):
        shutil.copyfile(root/"ops/policy"/name,tmp_path/"ops/policy"/name)
    (tmp_path/"scripts").mkdir()
    for name in ("rc6_rotation_metadata_observer.py","rc6_control_provenance_canary.py"):
        shutil.copyfile(root/"scripts"/name,tmp_path/"scripts"/name)
    return tmp_path


def test_inert_canary_separate_ninth_pin(catalog):
    from scripts import rc6_workflow_authority_guard as guard
    evidence = guard.verify(catalog)
    assert evidence["catalog_size"] == 9 and evidence["stage"] == "SOURCE_BRIDGE_HOLD"
    assert evidence["automatic_go"] is False
    manifest = json.loads((catalog/"ops/policy/retired-workflows.json").read_text())
    assert manifest["post_bridge_compaction"]["retained_workflow_count"] == 7
    assert guard.CONTROL_CANARY_NAME not in manifest["workflow_catalog"]
    assert guard.CONTROL_CANARY_NAME not in manifest["operating_workflows"]


@pytest.mark.parametrize("change", [
    lambda d: d["jobs"]["synthetic-issuer"].update({"if": True}),
    lambda d: d["jobs"]["synthetic-consumer"].update({"if": "false"}),
    lambda d: d["jobs"]["synthetic-historical"].update(environment="production"),
    lambda d: d["permissions"].update(contents="read"),
    lambda d: d["on"].update(push={"branches":["main"]}),
    lambda d: d["jobs"]["synthetic-current"]["steps"][0].update(run="exit 0"),
    lambda d: d["jobs"]["synthetic-current"]["steps"][0].update(uses="actions/upload-artifact@v4"),
    lambda d: d["jobs"]["synthetic-issuer"].update(needs="synthetic-current"),
])
def test_canary_guard_cannot_activate(catalog,change):
    from scripts import rc6_workflow_authority_guard as guard
    import yaml
    path = catalog/c.WORKFLOW_PATH
    doc = guard._yaml(path)
    change(doc)
    path.write_text(yaml.safe_dump(doc,sort_keys=False))
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CANARY"):
        guard.verify(catalog)


def test_canary_pin_missing_or_resealed_drift_red(catalog):
    from scripts import rc6_workflow_authority_guard as guard
    path = catalog/guard.CONTROL_CANARY_SCRIPT
    path.write_text(path.read_text()+"\n# drift\n")
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CANARY_BYTES_DRIFT"):
        guard.verify(catalog)
    p=catalog/"ops/policy/retired-workflows.json"
    m=json.loads(p.read_text())
    m[guard.CONTROL_CANARY_EXTENSION]["script_sha256"]=hashlib.sha256(path.read_bytes()).hexdigest()
    p.write_text(json.dumps(m))
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CANARY_EXTENSION_INVALID"):
        guard.verify(catalog)
    m.pop(guard.CONTROL_CANARY_EXTENSION)
    p.write_text(json.dumps(m))
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CANARY_EXTENSION_INVALID"):
        guard.verify(catalog)


def test_resealed_stored_member_cannot_hide_unread_bytes():
    # Add an opaque byte to a syntactically complete STORED entry while
    # increasing its compressed length only; zipfile can silently truncate.
    import struct
    e,o,_ = fixture()
    z=io.BytesIO()
    payload = {"schema": c.PAYLOAD_SCHEMA, "purpose":"SYNTHETIC_TRANSPORT_ONLY",
               "run_id":200, "run_attempt":1, "automatic_go":False}
    with zipfile.ZipFile(z,"w",zipfile.ZIP_STORED) as a:
        a.writestr(c.FILENAME,json.dumps(payload,sort_keys=True))
    raw=bytearray(z.getvalue())
    cd=raw.index(b"PK\x01\x02")
    compressed=struct.unpack_from("<I",raw,18)[0]
    raw[cd:cd]=b"x"
    struct.pack_into("<I",raw,18,compressed+1)
    struct.pack_into("<I",raw,cd+1+20,compressed+1)
    struct.pack_into("<I",raw,len(raw)-22+16,cd+1)
    raw=bytes(raw); reseal(o,raw)
    with pytest.raises(c.CanaryHold): verify(e,o,raw)
