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
            "State": {"Running": False, "OOMKilled": False},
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


@pytest.mark.parametrize("condition", ["success", "test_failure", "invalid_receipt", "foreign_mount", "retained",
                                       "native_skipped", "native_missing", "native_zero"])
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
    receipt = {"schema": "porota.iol.focus.v1", "status": "FAIL" if condition == "test_failure" else "PASS"}
    receipt["native_fund_paper"] = {"status": "PASS", "collected": 14, "executed": 14, "skipped": 0, "failed": 0}
    if condition == "native_skipped":
        receipt["native_fund_paper"].update(executed=13, skipped=1)
    elif condition == "native_zero":
        receipt["native_fund_paper"].update(collected=0, executed=0)
    elif condition == "native_missing":
        del receipt["native_fund_paper"]
    docker = SimpleNamespace(call=call, command_result=Mock(return_value=SimpleNamespace(
        stdout=json.dumps({} if condition == "invalid_receipt" else receipt), returncode=0)))
    manager = SimpleNamespace(root=tmp_path, identity=SimpleNamespace(store=tmp_path), docker=docker, inspect=lambda cid: item)
    current = {"attempt": ATTEMPT, "market_provider": "IOL_REST", "database": {"inode": 5}, "image_id": IMAGE}
    monkeypatch.setattr(porota_rootless_jobs, "scheduler_lock", lambda _identity: nullcontext())
    monkeypatch.setattr(porota_rootless_jobs, "verified_host", lambda *_: (manager, current, {"source_sha": SHA, "source_tree": TREE}))
    monkeypatch.setattr(replay, "database_snapshot", lambda _: {"inode": 5})
    if condition in {"success", "test_failure"}:
        result = replay.run_host(manager, SHA, TREE, ATTEMPT)
        assert result["operational_mounts"] == 0 and result["network"] == "NONE"
        assert result["fixture_storage"]["mounted"] == 1 and result["fixture_storage"]["remaining"] == 0
        assert "docker_free_bytes_after" in result["fixture_storage"] and result["status"] == receipt["status"]
    else:
        with pytest.raises(Hold):
            replay.run_host(manager, SHA, TREE, ATTEMPT)
    assert "type=volume,dst=/tmp" in calls[0] and "TMPDIR=/tmp" in calls[0]
    assert calls[0][calls[0].index("--user") + 1] == "0:0"
    if condition == "foreign_mount":
        assert calls[-1] == ("container", "rm", CID)
        docker.command_result.assert_not_called()
    else:
        assert calls[-2:] == [("container", "rm", "--volumes", CID),
                              ("volume", "ls", "--quiet", "--filter", "name=" + VOLUME)]


def test_failed_cold_receipt_preserves_codepoint_and_errno_without_private_values(tmp_path):
    tree = ET.Element("testsuite")
    case = ET.SubElement(tree, "testcase", classname="tests.test_rc6_shadow_family_execution", name="case[committed]")
    message = "OSError: [Errno 95] Operation not supported: /private/customer"
    ET.SubElement(case, "failure", message=message).text = (
        "tests/test_rc6_shadow_family_execution.py:112: in test_case\n"
        "/sensitive/owner/secret.py:31: OSError\nE   " + message + "\n"
        "rc6_shadow_runtime/cold_audit.py:223: OSError\n")
    doc = tmp_path / "cases.xml"
    ET.ElementTree(tree).write(doc)
    result = rc6_iol_offhost.summarize_focus(doc, 1, gateway_ipc=True)["failed_cases"][0]
    assert (result["exception"], result["errno"], result["errno_name"]) == ("OSError", 95, errno.errorcode[95])
    assert result["frames"] == [("tests/test_rc6_shadow_family_execution.py:112", "call"),
                                ("rc6_shadow_runtime/cold_audit.py:223", "OSError")]
    assert all(word not in json.dumps(result) for word in ("private", "customer", "sensitive", "secret"))
    failed = ET.Element("failure", message="ValueError: SHADOW_COLD_DISK_ADMISSION_BLOCKED")
    assert rc6_iol_offhost._failure_details(failed)["code"] == "SHADOW_COLD_DISK_ADMISSION_BLOCKED"
    collection = ET.Element("error", message="collection failure")
    collection.text = ("tests/test_rc6_shadow_family_execution.py:12: in <module>\n"
                       "E   ModuleNotFoundError: No module named 'private-module'")
    assert rc6_iol_offhost._failure_details(collection) == {
        "exception": "ModuleNotFoundError", "frames": [("tests/test_rc6_shadow_family_execution.py:12", "call")]}


def test_predeploy_mount_and_cleanup_match_the_installed_replay():
    workflow = yaml.safe_load(Path(".github/workflows/porota-predeploy-v2.yml").read_text())
    body = next(step["run"] for job in workflow["jobs"].values() for step in job["steps"]
                if 'rc6_iol_installed_replay)' in step.get("run", ""))
    assert "--mount type=volume,dst=/tmp -e TMPDIR=/tmp" in body
    assert '--user 0:0 --pids-limit 96' in body
    assert '.native_fund_paper.skipped == 0' in body
    assert "workspace_volume(json.load(sys.stdin)[0])" in body
    assert 'docker rm --volumes "$cid"' in body and 'docker volume ls --quiet --filter "name=$replay_workspace"' in body


def test_fixture_receipt_requires_both_cold_inode_and_byte_parity(tmp_path):
    tree = ET.Element("testsuite")
    cases = []
    for name in ("test_mutable_capture_has_no_path_and_seal_links_same_inode",
                 "test_worker_deferred_full_sha_checkpoint_and_business_parity"):
        cases.append(ET.SubElement(tree, "testcase", classname="tests.test_rc6_shadow_cold_audit", name=name))
    doc = tmp_path / "cases.xml"
    def storage_status():
        ET.ElementTree(tree).write(doc)
        return rc6_iol_offhost.summarize_focus(doc, 0, gateway_ipc=False)["domains"]["cold_fixture_storage"]
    assert storage_status() == "PASS"
    tree.remove(cases[0])
    assert storage_status() == "FAIL"
    tree.append(cases[0])
    ET.SubElement(cases[1], "failure")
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
