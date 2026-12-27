from contextlib import nullcontext
from copy import deepcopy
import errno
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest
import yaml

from scripts import porota_rootless_jobs, rc6_iol_installed_replay as replay, rc6_iol_offhost
from scripts.porota_rootless_host import Hold


CID, VOLUME = "a" * 64, "b" * 64
IMAGE, SHA, TREE, ATTEMPT = "sha256:" + "c" * 64, "d" * 40, "e" * 40, "42-1"


def container():
    return {"Name": "/porota-rc6-iol-replay-" + ATTEMPT, "Image": IMAGE,
            "Config": {"User": "0:0", "Labels": {"io.porota.scope": "rc6-iol-replay"}},
            "State": {"Running": False, "OOMKilled": False, "ExitCode": 0},
            "HostConfig": {"NetworkMode": "none", "CapDrop": ["ALL"],
                           "SecurityOpt": ["no-new-privileges:true"],
                           "Mounts": [{"Type": "volume", "Target": "/tmp"}]},
            "Mounts": [{"Type": "volume", "Name": VOLUME, "Driver": "local", "Destination": "/tmp", "RW": True}]}


@pytest.mark.parametrize("case", ["named", "other_volume", "bind", "extra", "tmpfs", "bind_options",
                                  "driver", "subpath", "volumes_from", "network", "user", "cap_add",
                                  "cap_drop", "privileged", "new_privileges", "devices", "pid_host", "userns_host"])
def test_replay_refuses_an_operational_or_unattributed_mount(case):
    item = container()
    host = item["HostConfig"]
    spec = host["Mounts"][0]
    volume = item["Mounts"][0]
    if case == "named":
        spec["Source"] = VOLUME
    elif case == "other_volume":
        volume["Name"] = "preexisting-operational-volume"
    elif case == "bind":
        host["Binds"] = ["/private:/tmp"]
    elif case == "extra":
        item["Mounts"].append(deepcopy(volume))
    elif case == "tmpfs":
        host["Tmpfs"] = {"/tmp": "size=128m"}
    elif case == "bind_options":
        spec["BindOptions"] = {"Propagation": "shared"}
    elif case == "driver":
        volume["Driver"] = "external"
    elif case == "subpath":
        spec["VolumeOptions"] = {"Subpath": "preexisting"}
    elif case == "volumes_from":
        host["VolumesFrom"] = ["another-container"]
    elif case == "network":
        host["NetworkMode"] = "bridge"
    elif case == "user":
        item["Config"]["User"] = "1000:1000"
    elif case == "cap_add":
        host["CapAdd"] = ["SYS_ADMIN"]
    elif case == "cap_drop":
        host["CapDrop"] = []
    elif case == "privileged":
        host["Privileged"] = True
    elif case == "new_privileges":
        host["SecurityOpt"] = []
    elif case == "devices":
        host["Devices"] = [{"PathOnHost": "/dev/kvm", "PathInContainer": "/dev/kvm"}]
    elif case == "pid_host":
        host["PidMode"] = "host"
    elif case == "userns_host":
        host["UsernsMode"] = "host"
    with pytest.raises(Hold, match="REPLAY_"):
        replay.workspace_volume(item)


@pytest.mark.parametrize("condition", ["success", "test_failure", "typed_timeout", "invalid_receipt",
                                       "missing_execution", "partial_execution", "forged_timeout_pass",
                                       "foreign_mount", "retained",
                                       "native_skipped", "native_missing", "native_zero",
                                       "sdk_missing", "sdk_legacy", "sdk_bad_count", "sdk_no_archive"])
def test_exact_owned_container_removes_only_its_anonymous_volume(tmp_path, monkeypatch, condition):
    item = container()
    if condition == "foreign_mount":
        item["HostConfig"]["Mounts"][0]["Source"] = VOLUME
    calls = []
    def call(*args):
        calls.append(args)
        if args[:2] == ("container", "create"):
            return CID
        return VOLUME if condition == "retained" and args[:2] == ("volume", "ls") else ""
    # The isolated process must attest its real exit and complete selection;
    # test doubles use the same public receipt grammar without bypassing guards.
    modules = {selector.split("::")[0]: {"collected": 1, "completed": 1, "seconds": 0.1}
               for selector in rc6_iol_offhost._fixture_selection()}
    native_count = rc6_iol_offhost.FCI_NATIVE_MIN_CASES
    modules[rc6_iol_offhost.FCI_NATIVE].update(collected=native_count, completed=native_count)
    count = sum(row["collected"] for row in modules.values())
    progress = {"schema": rc6_iol_offhost._PROGRESS_SCHEMA, "collected": count, "completed": count,
                "last_module": sorted(modules)[-1], "modules": modules}
    receipt = {"schema": "porota.iol.focus.v1", "status": "FAIL" if condition in {"test_failure", "typed_timeout"} else "PASS",
               "count": count,
               "fixture_execution": {"state": "PYTEST_EXIT_NONZERO" if condition == "test_failure" else "COMPLETED",
                                     "timeout_seconds": rc6_iol_offhost.FIXTURE_TIMEOUT_SECONDS,
                                     "elapsed_seconds": 5.0, "pytest_exit_code": 1 if condition == "test_failure" else 0,
                                     "progress": progress}}
    # Installed replay is ACTIVE without the retired SDK. The archived
    # predicates qualify only via the separate offhost exact quorum.
    receipt["sdk_focus"] = {"scope": "ACTIVE_SDK_ABSENT",
                           "selection": {"active": count, "archive": 1},
                           "archive_qualification": "OFFHOST_GLOBAL_EXACT_QUORUM_REQUIRED"}
    receipt["native_fund_paper"] = {"status": "PASS", "collected": native_count, "executed": native_count,
                                   "skipped": 0, "failed": 0}
    if condition == "missing_execution":
        del receipt["fixture_execution"]
    elif condition == "partial_execution":
        module = progress["last_module"]
        modules[module]["completed"] -= 1
        progress["completed"] -= 1
    elif condition in {"typed_timeout", "forged_timeout_pass"}:
        receipt["fixture_execution"].update(state="TIMEOUT", pytest_exit_code=None,
                                            elapsed_seconds=rc6_iol_offhost.FIXTURE_TIMEOUT_SECONDS)
        if condition == "typed_timeout":
            receipt["native_fund_paper"].update(status="FAIL", collected=0, executed=0)
    if condition == "native_skipped":
        receipt["native_fund_paper"].update(executed=native_count-1, skipped=1)
    elif condition == "native_zero":
        receipt["native_fund_paper"].update(collected=0, executed=0)
    elif condition == "native_missing":
        del receipt["native_fund_paper"]
    if condition == "sdk_missing":
        del receipt["sdk_focus"]
    elif condition == "sdk_legacy":
        receipt["sdk_focus"]["scope"] = "ARCHIVE"
    elif condition == "sdk_bad_count":
        receipt["sdk_focus"]["selection"]["active"] -= 1
    elif condition == "sdk_no_archive":
        receipt["sdk_focus"]["selection"]["archive"] = 0
    docker = SimpleNamespace(call=call, command_result=Mock(return_value=SimpleNamespace(
        stdout=json.dumps({} if condition == "invalid_receipt" else receipt), returncode=0)))
    manager = SimpleNamespace(root=tmp_path, identity=SimpleNamespace(store=tmp_path), docker=docker, inspect=lambda cid: item)
    current = {"attempt": ATTEMPT, "market_provider": "IOL_REST", "database": {"inode": 5}, "image_id": IMAGE}
    monkeypatch.setattr(porota_rootless_jobs, "scheduler_lock", lambda _identity: nullcontext())
    monkeypatch.setattr(porota_rootless_jobs, "verified_host", lambda *_: (manager, current, {"source_sha": SHA, "source_tree": TREE}))
    monkeypatch.setattr(replay, "database_snapshot", lambda _: {"inode": 5})
    if condition in {"success", "test_failure", "typed_timeout"}:
        result = replay.run_host(manager, SHA, TREE, ATTEMPT)
        assert result["operational_mounts"] == 0 and result["network"] == "NONE"
        assert result["fixture_storage"]["mounted"] == 1 and result["fixture_storage"]["remaining"] == 0
        assert "docker_free_bytes_after" in result["fixture_storage"] and result["status"] == receipt["status"]
        assert result["fixture_execution"]["state"] == receipt["fixture_execution"]["state"]
    else:
        expected = {
            "invalid_receipt": "REPLAY_FIXTURE_RECEIPT_UNVERIFIED",
            "foreign_mount": "REPLAY_WORKSPACE_IDENTITY_UNVERIFIED",
            "retained": "REPLAY_WORKSPACE_NOT_REMOVED",
            "missing_execution": "REPLAY_FIXTURE_EXECUTION_UNVERIFIED",
            "partial_execution": "REPLAY_FIXTURE_EXECUTION_UNVERIFIED",
            "forged_timeout_pass": "REPLAY_FIXTURE_EXECUTION_UNVERIFIED",
            "native_skipped": "REPLAY_NATIVE_FUND_NOT_EXERCISED",
            "native_missing": "REPLAY_NATIVE_FUND_NOT_EXERCISED",
            "native_zero": "REPLAY_NATIVE_FUND_NOT_EXERCISED",
            "sdk_missing": "REPLAY_ACTIVE_SDK_SCOPE_UNVERIFIED",
            "sdk_legacy": "REPLAY_FIXTURE_EXECUTION_UNVERIFIED",
            "sdk_bad_count": "REPLAY_FIXTURE_EXECUTION_UNVERIFIED",
            "sdk_no_archive": "REPLAY_FIXTURE_EXECUTION_UNVERIFIED",
        }[condition]
        with pytest.raises(Hold, match=expected):
            replay.run_host(manager, SHA, TREE, ATTEMPT)
    assert "type=volume,dst=/tmp" in calls[0] and "TMPDIR=/tmp" in calls[0]
    assert calls[0][calls[0].index("--user") + 1] == "0:0"
    if condition == "foreign_mount":
        assert calls[-1] == ("container", "rm", CID)
        docker.command_result.assert_not_called()
    else:
        assert calls[-2:] == [("container", "rm", "--volumes", CID),
                              ("volume", "ls", "--quiet", "--filter", "name=" + VOLUME)]


def test_failed_native_receipt_preserves_codepoint_and_errno_without_private_values(tmp_path):
    tree = ET.Element("testsuite")
    case = ET.SubElement(tree, "testcase", classname="tests.test_rc6_selection_trace", name="case[committed]")
    message = "OSError: [Errno 95] Operation not supported: /private/customer"
    ET.SubElement(case, "failure", message=message).text = (
        "tests/test_rc6_selection_trace.py:112: in test_case\n"
        "/sensitive/owner/secret.py:31: OSError\nE   " + message + "\n"
        "rc6_paper_evidence_files.py:223: OSError\n")
    doc = tmp_path / "cases.xml"
    ET.ElementTree(tree).write(doc)
    result = rc6_iol_offhost.summarize_focus(doc, 1, gateway_ipc=True)["failed_cases"][0]
    assert (result["exception"], result["errno"], result["errno_name"]) == ("OSError", 95, errno.errorcode[95])
    assert result["frames"] == [("tests/test_rc6_selection_trace.py:112", "call"),
                                ("rc6_paper_evidence_files.py:223", "OSError")]
    assert all(word not in json.dumps(result) for word in ("private", "customer", "sensitive", "secret"))
    # Retired engine error strings are no longer accepted as producer-defined codes.
    failed = ET.Element("failure", message="ValueError: SHADOW_COLD_DISK_ADMISSION_BLOCKED")
    assert rc6_iol_offhost._failure_details(failed) == {"exception": "ValueError", "frames": []}
    collection = ET.Element("error", message="collection failure")
    collection.text = ("tests/test_rc6_selection_trace.py:12: in <module>\n"
                       "E   ModuleNotFoundError: No module named 'private-module'")
    assert rc6_iol_offhost._failure_details(collection) == {
        "exception": "ModuleNotFoundError", "frames": [("tests/test_rc6_selection_trace.py:12", "call")]}


def test_predeploy_mount_and_cleanup_match_the_installed_replay():
    workflow = yaml.safe_load(Path(".github/workflows/porota-predeploy-v2.yml").read_text())
    body = next(step["run"] for job in workflow["jobs"].values() for step in job["steps"]
                if 'rc6_iol_installed_replay)' in step.get("run", ""))
    assert "--mount type=volume,dst=/tmp -e TMPDIR=/tmp" in body
    assert '--user 0:0 --pids-limit 96' in body
    assert '.native_fund_paper.skipped == 0' in body
    assert "workspace_volume(json.load(sys.stdin)[0])" in body
    assert 'docker rm --volumes "$cid"' in body and 'docker volume ls --quiet --filter "name=$replay_workspace"' in body


def test_fixture_receipt_requires_all_native_storage_guards(tmp_path):
    tree = ET.Element("testsuite")
    cases = []
    required = rc6_iol_offhost.DOMAINS["paper_evidence_storage"]
    assert len(required) == 3
    for selector in required:
        path, _, name = selector.partition("::")
        cases.append(ET.SubElement(tree, "testcase",
            classname=path.removesuffix(".py").replace("/", "."), name=name))
    doc = tmp_path / "cases.xml"
    def storage_status():
        ET.ElementTree(tree).write(doc)
        report = rc6_iol_offhost.summarize_focus(doc, 0, gateway_ipc=False)
        assert "cold_fixture_storage" not in report["domains"]
        assert "connected_family_models" not in report["domains"]
        assert all("worker_shadow_model" not in row for row in report["families"].values())
        return report["domains"]["paper_evidence_storage"]
    assert storage_status() == "PASS"
    original_name=cases[0].get("name")
    cases[0].set("name", original_name + "_unrelated")
    assert storage_status() == "FAIL"
    cases[0].set("name", original_name)
    for case in cases:
        tree.remove(case)
        assert storage_status() == "FAIL"
        tree.append(case)
    marked = ET.SubElement(cases[-1], "failure")
    assert storage_status() == "FAIL"
    cases[-1].remove(marked)
    ET.SubElement(cases[-1], "skipped")
    assert storage_status() == "FAIL"


def test_native_fund_receipt_requires_real_positive_entry_roundtrip_and_no_skip(tmp_path):
    tree = ET.Element("testsuite")
    cases = []
    for selector in rc6_iol_offhost.FCI_NATIVE_REQUIRED:
        path, _, name = selector.partition("::")
        cases.append(ET.SubElement(tree, "testcase", classname=path.removesuffix(".py").replace("/", "."), name=name))
    for index in range(rc6_iol_offhost.FCI_NATIVE_MIN_CASES - len(cases)):
        ET.SubElement(tree, "testcase", classname="tests.test_rc6_fund_native_paper", name="test_other_required_case_" + str(index))
    doc = tmp_path / "native.xml"
    def proof():
        ET.ElementTree(tree).write(doc)
        return rc6_iol_offhost.summarize_focus(doc, 0, gateway_ipc=True)["native_fund_paper"]
    result = proof()
    assert result["status"] == "PASS" and result["collected"] == result["executed"] == 14 and result["skipped"] == 0
    ET.SubElement(cases[0], "skipped")
    result = proof()
    assert result["status"] == "FAIL" and result["executed"] == 13 and result["skipped"] == 1
    tree.remove(cases[0])
    result = proof()
    assert result["status"] == "FAIL" and result["executed"] == 13 and result["skipped"] == 0


def test_owner_integration_exclusion_cannot_remove_native_cases_from_immutable_replay():
    from scripts.porota_ci import _policy
    root = Path(__file__).resolve().parents[1]
    ignored, _ = _policy(root)
    assert "--ignore=" + rc6_iol_offhost.FCI_NATIVE in ignored
    assert rc6_iol_offhost.DOMAINS["native_fund_paper"] == (rc6_iol_offhost.FCI_NATIVE,)
    assert len(rc6_iol_offhost.FCI_NATIVE_REQUIRED) == 3 and rc6_iol_offhost.FCI_NATIVE_MIN_CASES >= 14
    assert all(selector in rc6_iol_offhost.PAPER_CYCLES["FCI"][1] for selector in rc6_iol_offhost.FCI_NATIVE_REQUIRED)
