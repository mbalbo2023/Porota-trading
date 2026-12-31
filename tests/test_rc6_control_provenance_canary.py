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
                    run_attempt=1, consumer_job_id=304, fixture_sha256="d"*64,
                    issuer_receipt_sha256="e"*64)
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
               "run_id": 200, "run_attempt": 1, "automatic_go": False,
               "fixture_sha256": expected["fixture_sha256"],
               "issuer_receipt_sha256": expected["issuer_receipt_sha256"]}
    data = json.dumps(payload, sort_keys=True).encode()
    expected["wire_sha256"] = hashlib.sha256(data).hexdigest()
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as a:
        a.writestr(c.FILENAME, data)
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
    assert {k: result[k] for k in c.COMMITMENT_FIELDS} == {k: e[k] for k in c.COMMITMENT_FIELDS}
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
    from scripts import rc6_workflow_authority_guard as guard
    for name in guard.SOURCE_HOLD_FIXTURE_FILES:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, destination)
    return tmp_path


def test_hosted_synthetic_canary_separate_ninth_pin(catalog):
    from scripts import rc6_workflow_authority_guard as guard
    evidence = guard.verify(catalog)
    assert evidence["catalog_size"] == 22 and evidence["stage"] == "CONFIGURED_MAIN"
    from scripts import rc6_fci_promote6_namespace_authority as promote6_authority
    assert promote6_authority.FILENAME == "rc6-fci-promote6-namespace-diagnostic.yml"
    assert (catalog/guard.WORKFLOWS/promote6_authority.FILENAME).is_file()
    assert (catalog/guard.ancestor_metadata_authority.WORKFLOW).is_file()
    assert (catalog/guard.ancestor_pre_repair_authority.WORKFLOW).is_file()
    assert (catalog/guard.ancestor_pre_repair_authority_v2.WORKFLOW).is_file()
    assert not (catalog/guard.PRECLAIM_WORKFLOW_PATH).exists()
    assert not (catalog/guard.WORKFLOWS/guard.ACCESS_NAME).exists()
    assert (catalog/guard.ACCESS_ARCHIVE).is_file()
    assert evidence["configured_ref"] == "main" and evidence["provenance_mode"] == "GITHUB_MANAGED_V1"
    assert evidence["automatic_go"] is False and evidence["release_admission"] is False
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
def test_canary_guard_cannot_weaken_manual_synthetic_scope(catalog,change):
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
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CANARY_HOSTED_BYTES_DRIFT"):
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
    e,o,original = fixture()
    z=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as a:
        payload = a.read(c.FILENAME)
    with zipfile.ZipFile(z,"w",zipfile.ZIP_STORED) as a:
        a.writestr(c.FILENAME,payload)
    raw=bytearray(z.getvalue())
    cd=raw.index(b"PK\x01\x02")
    compressed=struct.unpack_from("<I",raw,18)[0]
    raw[cd:cd]=b"x"
    struct.pack_into("<I",raw,18,compressed+1)
    struct.pack_into("<I",raw,cd+1+20,compressed+1)
    struct.pack_into("<I",raw,len(raw)-22+16,cd+1)
    raw=bytes(raw); reseal(o,raw)
    with pytest.raises(c.CanaryHold): verify(e,o,raw)


@pytest.mark.parametrize("change", [
    lambda d: d["jobs"]["synthetic-current"].update({"if": "github.actor == 'mbalbo2023'"}),
    lambda d: d["jobs"]["synthetic-issuer"]["permissions"].update(actions="write"),
    lambda d: d["jobs"]["synthetic-issuer"]["steps"][2]["with"].update(name="rc6-control-ci-partition"),
    lambda d: d["jobs"]["synthetic-consumer"]["steps"][-1].update(run="exit 0"),
    lambda d: d["jobs"]["synthetic-consumer"]["steps"][0].update({"if": "false"}),
    lambda d: d["env"].update(RC6_REQUIRE_NAMESPACE_CANARY="0"),
    lambda d: d["jobs"]["synthetic-historical"]["steps"][0]["with"].update({"persist-credentials": True}),
])
def test_hosted_canary_cannot_become_release_or_skip_mandatory_kernel(catalog, change):
    from scripts import rc6_workflow_authority_guard as guard
    import yaml
    path = catalog / c.WORKFLOW_PATH
    doc = guard._yaml(path)
    change(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    with pytest.raises(guard.WorkflowAuthorityRed, match="CONTROL_CANARY"):
        guard.verify(catalog)


def test_actual_strict_fixture_cross_job_wire_is_synthetic_only(monkeypatch):
    import os
    from scripts import rc6_control_provenance_hosted as hosted
    from scripts import rc6_control_partition_namespace as ns
    from scripts.rc6_control_partition_runner import RunnerHold
    context = dict(main_sha="a" * 40, run_id=77, run_attempt=1, workflow_id=88)
    try:
        pins = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in ns.TOOLS}
        encoded = hosted.collect_fixture(context, pins)
    except (OSError, RunnerHold, ns.NamespaceHold):
        if os.environ.get("RC6_REQUIRE_NAMESPACE_CANARY") == "1":
            raise
        with pytest.raises(RunnerHold):
            hosted.collect_fixture(context, {})
        return
    fixture_sha256 = hosted.digest(hosted.fixture_bytes(encoded))
    original = hosted.issuer.propose_sealed_control_receipt
    receipts = []
    def issuer_spy(**kwargs):
        report = original(**kwargs)
        receipts.append(report["receipt"])
        return report
    monkeypatch.setattr(hosted.issuer, "propose_sealed_control_receipt", issuer_spy)
    result = hosted.issue_fixture(context, encoded, fixture_sha256)
    payload = json.loads(result)
    assert payload == {"schema": c.PAYLOAD_SCHEMA, "purpose": "SYNTHETIC_TRANSPORT_ONLY",
                       "run_id": 77, "run_attempt": 1, "automatic_go": False,
                       "fixture_sha256": fixture_sha256,
                       "issuer_receipt_sha256": hosted.digest(hosted.canonical(receipts[0]))}
    with pytest.raises(hosted.HostedHold, match="COLLECTOR_FIXTURE_COMMITMENT"):
        hosted.issue_fixture(context, encoded, "f" * 64)
    assert b"rc6.control-ci-partition" not in result
    with pytest.raises(hosted.HostedHold): hosted.issue_fixture({**context, "run_id": 78}, encoded, fixture_sha256)
    import base64
    bundle = json.loads(base64.b64decode(encoded))
    bundle["plan"]["future_control"]["current_modules"].append("tests/test_real.py")
    with pytest.raises(hosted.HostedHold):
        changed = hosted.canonical(bundle)
        hosted.issue_fixture(context, base64.b64encode(changed).decode(), hosted.digest(changed))


def test_hosted_dispatch_context_wrong_actor_and_exact_pin_red(monkeypatch):
    from scripts import rc6_control_provenance_hosted as hosted
    env = {"RC6_EXPECTED_SHA": "a" * 40, "RC6_WORKFLOW_ID": "88", "GITHUB_RUN_ID": "77"}
    with pytest.raises(hosted.HostedHold, match="DISPATCH_CONTEXT"):
        hosted.trusted_context(env)
    for raw in ("", "--force", "1.2;evil", "01/02", "1\n2"):
        with pytest.raises(hosted.HostedHold): hosted.package_version(raw)
    assert hosted.package_version("1:2.39.3-9ubuntu6.1") == "1:2.39.3-9ubuntu6.1"



def test_hosted_rest_projection_uses_exact_paths_pins_actor_and_raw_zip():
    import base64
    from pathlib import Path
    from scripts import rc6_control_provenance_hosted as hosted
    e, observation, raw = fixture()
    context = {k: v for k, v in e.items() if k not in {"consumer_job_id"} | c.COMMITMENT_FIELDS}
    commitments = {k: v for k, v in e.items() if k in c.COMMITMENT_FIELDS}
    source = (Path(__file__).resolve().parents[1] / c.WORKFLOW_PATH).read_bytes()
    for key in ("run", "attempt"):
        row = observation[key]
        row["actor"] = row["triggering_actor"] = {"id": hosted.OWNER_ID, "login": hosted.OWNER}
        row["repository"]["id"] = row["head_repository"]["id"] = hosted.REPO_ID
    pre = "/repos/" + c.REPO
    run = f"{pre}/actions/runs/200"
    values = {
        pre + "/git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type":"commit", "sha": e["main_sha"]}},
        pre + "/contents/" + c.WORKFLOW_PATH + "?ref=" + e["main_sha"]: {
            "type": "file", "name": c.WORKFLOW_PATH.rsplit("/",1)[1], "path": c.WORKFLOW_PATH,
            "encoding": "base64", "content": base64.b64encode(source).decode(), "size": len(source),
            "sha": hashlib.sha1(b"blob " + str(len(source)).encode() + b"\0" + source).hexdigest()},
        pre + "/actions/workflows/100": observation["workflow"],
        run: observation["run"], run + "/attempts/1": observation["attempt"],
        run + "/attempts/1/jobs?per_page=100": observation["jobs"],
        run + "/artifacts?per_page=100": observation["listing"],
        pre + "/actions/artifacts/400": observation["artifact"],
    }
    class Client:
        def get_json(self, path): return copy.deepcopy(values[path])
    expected, projected = hosted.observe(Client(), context, hosted.digest(source), commitments)
    assert expected == e
    assert c.verify_injected_transport(expected=expected, observed=projected,
        reobserved=projected, raw_zip=raw)["real_github_observed"] is False
    with pytest.raises(hosted.HostedHold, match="REST_WORKFLOW_PIN"):
        hosted.observe(Client(), context, "b" * 64, commitments)
    values[run]["actor"] = {"id": 1234, "login": hosted.OWNER}
    with pytest.raises(hosted.HostedHold, match="REST_DISPATCH_ACTOR"):
        hosted.observe(Client(), context, hosted.digest(source), commitments)


def test_legacy_unbound_same_run_transport_is_not_a_linked_fixture_receipt():
    # A perfectly framed same-run ZIP alone proves no collector→issuer link.
    # Before the fix the verifier accepted this without any commitments.
    expected, observed, raw = fixture()
    expected = {key: value for key, value in expected.items() if key not in
                {"fixture_sha256", "issuer_receipt_sha256", "wire_sha256"}}
    with pytest.raises(c.CanaryHold, match="SYNTHETIC_CANARY_IDENTITY"):
        verify(expected, observed, raw)


def repack_transport(observed, data):
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as a:
        a.writestr(c.FILENAME, data)
    raw = z.getvalue()
    reseal(observed, raw)
    return raw


@pytest.mark.parametrize("field", ["fixture_sha256", "issuer_receipt_sha256"])
def test_commitment_rejects_resealed_payload_even_with_updated_wire_digest(field):
    e, o, raw = fixture()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        payload = json.loads(z.read(c.FILENAME))
    payload[field] = "f" * 64
    changed = json.dumps(payload, sort_keys=True).encode()
    e["wire_sha256"] = hashlib.sha256(changed).hexdigest()
    with pytest.raises(c.CanaryHold, match="SYNTHETIC_CANARY_PAYLOAD"):
        verify(e, o, repack_transport(o, changed))


def test_wire_commitment_rejects_resealed_equivalent_json_with_different_bytes():
    e, o, raw = fixture()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        payload = json.loads(z.read(c.FILENAME))
    changed = json.dumps(payload, indent=2).encode()
    with pytest.raises(c.CanaryHold, match="ISSUER_WIRE_COMMITMENT"):
        verify(e, o, repack_transport(o, changed))


def test_legacy_transport_payload_rejected_even_with_resealed_wire():
    e, o, raw = fixture()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        payload = json.loads(z.read(c.FILENAME))
    payload["schema"] = "rc6.synthetic-control-transport.v1"
    for field in ("fixture_sha256", "issuer_receipt_sha256"):
        del payload[field]
    changed = json.dumps(payload, sort_keys=True).encode()
    e["wire_sha256"] = hashlib.sha256(changed).hexdigest()
    with pytest.raises(c.CanaryHold, match="SYNTHETIC_CANARY_PAYLOAD"):
        verify(e, o, repack_transport(o, changed))


@pytest.mark.parametrize("field", sorted(c.COMMITMENT_FIELDS))
def test_invalid_commitment_is_not_permitted(field):
    e, o, raw = fixture()
    e[field] = "0" * 64
    with pytest.raises(c.CanaryHold, match="SYNTHETIC_CANARY_IDENTITY"):
        verify(e, o, raw)


def test_cli_job_output_commits_exact_file_and_consumer_reads_job_output_env(monkeypatch, tmp_path, capsys):
    import base64
    from scripts import rc6_control_provenance_hosted as hosted
    expected, observed, raw = fixture()
    context = {k: v for k, v in expected.items() if k not in {"consumer_job_id"} | c.COMMITMENT_FIELDS}
    monkeypatch.setattr(hosted, "trusted_context", lambda: context)
    monkeypatch.setattr(hosted, "tool_pins", lambda: {})
    fixture_data = b'{"test":"synthetic"}'
    encoded = base64.b64encode(fixture_data).decode()
    monkeypatch.setattr(hosted, "collect_fixture", lambda actual, pins: encoded)
    output = tmp_path / "current.out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert hosted.main(["produce"]) == 0
    collector = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert collector == {"fixture": encoded, "fixture_sha256": hosted.digest(fixture_data)}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        payload = z.read(c.FILENAME)
    # Unit-test wiring only. The strict real-fixture test above exercises issuer itself.
    def issue(actual, value, digest):
        assert actual == context and value == encoded and digest == collector["fixture_sha256"]
        return payload
    monkeypatch.setattr(hosted, "issue_fixture", issue)
    output = tmp_path / "issuer.out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("RC6_SYNTHETIC_FIXTURE", collector["fixture"])
    monkeypatch.setenv("RC6_SYNTHETIC_FIXTURE_SHA256", collector["fixture_sha256"])
    assert hosted.main(["issue"]) == 0
    outputs = dict(line.split("=",1) for line in output.read_text().splitlines())
    assert outputs == {"issuer_receipt_sha256": expected["issuer_receipt_sha256"], "wire_sha256": expected["wire_sha256"]}
    assert hosted.digest((tmp_path/c.FILENAME).read_bytes()) == outputs["wire_sha256"]
    calls = []
    class Client:
        def get_zip(self, aid):
            assert aid == observed["artifact"]["id"]
            return raw
    def observe(client, actual, pin, commitments):
        assert actual == context and pin == "b"*64
        assert commitments == {k: expected[k] for k in c.COMMITMENT_FIELDS}
        calls.append(commitments)
        return {**actual, "consumer_job_id": expected["consumer_job_id"], **commitments}, copy.deepcopy(observed)
    monkeypatch.setattr(hosted.rest, "GitHubReadOnlyREST", lambda token: Client())
    monkeypatch.setattr(hosted, "observe", observe)
    env = {"GH_TOKEN": "synthetic-placeholder", "RC6_WORKFLOW_SHA256": "b"*64,
           "RC6_SYNTHETIC_FIXTURE_SHA256": expected["fixture_sha256"],
           **{"RC6_SYNTHETIC_" + k.upper(): v for k, v in outputs.items()}}
    hosted.consume(context, env)
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result["automatic_go"] is result["artifact_admission"] is result["runtime_authority"] is result["release_authority"] is False
    assert len(calls) == 2
    env.pop("RC6_SYNTHETIC_WIRE_SHA256")
    with pytest.raises(hosted.HostedHold):
        hosted.consume(context, env)
    assert len(calls) == 2


@pytest.mark.parametrize("mutate", [
    lambda d: d["jobs"]["synthetic-current"]["outputs"].pop("fixture_sha256"),
    lambda d: d["jobs"]["synthetic-issuer"]["outputs"].update(wire_sha256="${{ steps.issue.outputs.fixture_sha256 }}"),
    lambda d: d["jobs"]["synthetic-issuer"]["steps"][1]["env"].update(RC6_SYNTHETIC_FIXTURE_SHA256="unbound"),
    lambda d: d["jobs"]["synthetic-consumer"]["steps"][2]["env"].update(
        RC6_SYNTHETIC_ISSUER_RECEIPT_SHA256="${{ needs.synthetic-current.outputs.fixture_sha256 }}"),
    lambda d: d["jobs"]["synthetic-consumer"]["steps"][2]["env"].pop("RC6_SYNTHETIC_WIRE_SHA256"),
])
def test_exact_hosted_semantic_guard_rejects_commitment_route_mutation(catalog, mutate):
    # Exercise the semantic guard independently of the earlier byte-pin rejection.
    from scripts import rc6_workflow_authority_guard as guard
    doc = guard._yaml(catalog / c.WORKFLOW_PATH)
    guard._control_canary_hosted(doc)
    mutate(doc)
    with pytest.raises(guard.WorkflowAuthorityRed, match="CONTROL_CANARY_HOSTED"):
        guard._control_canary_hosted(doc)


@pytest.mark.parametrize("mutation", [
    None, "util_version", "util_status", "metadata_version", "archive", "deb_arch",
    "extracted_binary", "anchor_drift", "existing_bwrap", "namespace_pin",
])
def test_hosted_prepare_only_signed_bwrap_no_apt_install(tmp_path, monkeypatch, mutation):
    """Actual setup wiring with synthetic authenticated-index/DEB fixtures only."""
    from pathlib import Path
    from scripts import rc6_control_provenance_hosted as hosted
    from scripts import rc6_hosted_binding_toolchain as binding
    from scripts import rc6_hosted_toolchain_measurement as measurement

    binary = b"fixture-extracted-bwrap"
    archive = b"fixture-signed-bwrap-deb"
    pin = hosted.digest(binary)
    sha = hosted.digest(archive)
    version, util = "0.9.0-1ubuntu0.1", "2.39.3-9ubuntu6.6"
    env = {"RC6_BWRAP_VERSION": version, "RC6_UTIL_LINUX_VERSION": util,
           "RC6_UNSHARE_SHA256": "a" * 64, "RC6_BWRAP_SHA256": pin,
           "RC6_SETPRIV_SHA256": "b" * 64, "RUNNER_TEMP": str(tmp_path)}
    expected_pins = {"unshare": "a" * 64, "bwrap": pin, "setpriv": "b" * 64}
    calls = []
    work = []

    def context(observed):
        assert observed == env
        calls.append("context")
        return {"main_sha": "c" * 40}
    monkeypatch.setattr(hosted, "trusted_context", context)

    def gate(directory, coordinates):
        assert coordinates == {"source_sha": "c" * 40} and calls == ["context"]
        assert directory.is_dir() and directory.stat().st_mode & 0o777 == 0o700
        work.append(directory)
        calls.append("gate")
    monkeypatch.setattr(measurement, "gate_host", gate)

    def pinned_anchor(directory, req):
        assert directory == work[0] and req["ubuntu_keyring_sha256"] == measurement.ANCHOR_KEY_SHA256
        assert calls == ["context", "gate"]
        path = directory / "ubuntu-pinned-archive-keyring.gpg"
        path.write_bytes(b"fixture-pinned-anchor")
        calls.append("anchor")
        return path
    monkeypatch.setattr(binding, "pinned_anchor", pinned_anchor)
    digest_file = measurement.digest_file
    def observed_digest(path, **kwargs):
        if Path(path).name == "ubuntu-pinned-archive-keyring.gpg":
            key_pin = "d" * 64 if mutation == "anchor_drift" else measurement.ANCHOR_KEY_SHA256
            return key_pin, measurement.ANCHOR_KEY_SIZE
        return digest_file(path, **kwargs)
    monkeypatch.setattr(measurement, "digest_file", observed_digest)

    def run(argv, *, cwd, env, timeout):
        assert env == measurement.clean_env(work[0])
        assert not any(k in env for k in ("GH_TOKEN", "GITHUB_TOKEN", "DO_SSH_KEY"))
        assert Path(env["APT_CONFIG"]).is_file()
        assert f"signed-by={work[0]}/ubuntu-pinned-archive-keyring.gpg" in (work[0] / "sources.list").read_text()
        calls.append(tuple(argv))
        if argv == ["/usr/bin/apt-get", "update"]:
            return ""
        if argv[0] == "/usr/bin/dpkg-query":
            assert argv[1:] == ["-W", "-f=${Status}\\t${Architecture}\\t${Version}", "util-linux"]
            status = "deinstall ok config-files" if mutation == "util_status" else "install ok installed"
            observed = "0.0" if mutation == "util_version" else util
            return f"{status}\tamd64\t{observed}"
        if argv == ["/usr/bin/apt-cache", "show", f"bubblewrap:amd64={version}"]:
            observed = "0.0" if mutation == "metadata_version" else version
            return (f"Package: bubblewrap\nVersion: {observed}\nArchitecture: amd64\n"
                    f"Filename: pool/main/b/bubblewrap/bubblewrap.deb\nSize: {len(archive)}\nSHA256: {sha}\n")
        if argv == ["/usr/bin/apt-get", "download", f"bubblewrap:amd64={version}"]:
            (cwd / "bubblewrap.deb").write_bytes(archive + b"x" if mutation == "archive" else archive)
            return ""
        if argv[:2] == ["/usr/bin/dpkg-deb", "-f"]:
            arch = "arm64" if mutation == "deb_arch" else "amd64"
            return f"Package: bubblewrap\nVersion: {version}\nArchitecture: {arch}\n"
        if argv[:2] == ["/usr/bin/dpkg-deb", "-x"]:
            target = Path(argv[-1]) / "usr" / "bin"
            target.mkdir(parents=True)
            (target / "bwrap").write_bytes(binary + b"x" if mutation == "extracted_binary" else binary)
            return ""
        raise AssertionError(f"unexpected package command: {argv[0:2]}")
    monkeypatch.setattr(measurement, "_run", run)

    def fixed_install(source, expected, cmd):
        assert source.read_bytes() == binary and expected == pin
        assert source.is_relative_to(work[0])
        calls.append("fixed-install")
        if mutation == "existing_bwrap":
            raise binding.ToolchainHold("existing bwrap does not match")
    monkeypatch.setattr(binding, "install_bwrap_if_absent", fixed_install)

    def verify(pins):
        assert pins == expected_pins and "fixed-install" in calls
        calls.append("namespace-verify")
        if mutation == "namespace_pin":
            raise hosted.namespace.NamespaceHold("fixture installed binary drift")
    monkeypatch.setattr(hosted.namespace, "verify_tools", verify)

    def venv_run(argv, **kwargs):
        calls.append(tuple(argv))
        assert "namespace-verify" in calls
        assert not ("sudo" in argv or "apt-get" in argv)
        if len(argv) > 2 and argv[1:3] == ["-m", "venv"]:
            return
        if len(argv) > 3 and argv[1:4] in (["-m", "pip", "install"], ["-m", "pip", "check"]):
            return
        raise AssertionError("unexpected bootstrap command")
    monkeypatch.setattr(hosted.subprocess, "run", venv_run)

    if mutation is None:
        hosted.prepare(env)
        assert calls.count("fixed-install") == calls.count("namespace-verify") == 1
        assert all(entry[0] not in ("sudo", "/usr/bin/sudo")
                   and not (entry[0] in ("apt-get", "/usr/bin/apt-get") and "install" in entry)
                   for entry in calls if isinstance(entry, tuple))
        assert sum(entry[:2] == ("/usr/bin/apt-get", "download")
                   for entry in calls if isinstance(entry, tuple)) == 1
    else:
        with pytest.raises(ValueError):
            hosted.prepare(env)
        assert not any(isinstance(entry, tuple) and "-m" in entry for entry in calls)
        if mutation not in {"existing_bwrap", "namespace_pin"}:
            assert "fixed-install" not in calls
    assert work and not work[0].exists()
