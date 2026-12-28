"""Synthetic receipt and workflow contracts; no hosted capability claimed."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest
import yaml

from scripts import rc6_runner_resolute_observation as observation


CONTEXT = {
    "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
    "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "GITHUB_REPOSITORY": "mbalbo2023/Porota-trading",
    "GITHUB_REPOSITORY_ID": "1338680554", "GITHUB_REF": "refs/heads/main",
    "GITHUB_REF_PROTECTED": "true", "GITHUB_EVENT_NAME": "push", "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_SHA": "a"*40, "GITHUB_WORKFLOW_SHA": "a"*40, "GITHUB_RUN_ID": "1234",
    "ImageOS": "ubuntu26", "ImageVersion": "20261214.36.1",
}


def fake_read(path, *, content=True):
    raw = {
        "/usr/lib/os-release": b'ID=ubuntu\nVERSION_ID="26.04"\nVERSION_CODENAME=resolute\n',
        "/var/lib/dpkg/status": (
            b"Package: apparmor\nStatus: install ok installed\nArchitecture: amd64\nVersion: 5.0.0~beta1-0ubuntu7\n\n"
            b"Package: bubblewrap\nStatus: install ok installed\nArchitecture: amd64\nVersion: 0.11.1-1ubuntu0.3\n\n"
            b"Package: secret-package\nStatus: install ok installed\nArchitecture: amd64\nVersion: secret-value\n\n"),
        "/var/lib/dpkg/info/apparmor.list": b"/etc/apparmor.d/bwrap-userns-restrict\n/private-secret-path\n",
        "/var/lib/dpkg/info/bubblewrap.list": b"/usr/bin/bwrap\n",
        "/etc/apparmor.d/bwrap-userns-restrict": b"private fixture profile",
        "/usr/bin/bwrap": b"synthetic executable",
        "/usr/bin/python3.14": b"synthetic interpreter",
    }.get(path)
    if raw is None:
        return {"state": "ABSENT"}, None
    return {"state": "FILESYSTEM_OBSERVED_ONLY", "sha256": hashlib.sha256(raw).hexdigest(),
            "mode": "0644", "owner_uid": 0, "size": len(raw)}, raw if content else None


def test_resolute_observation_fixed_positive_negative_inventory(monkeypatch):
    monkeypatch.setattr(observation,"_fixed_file",fake_read)
    monkeypatch.setattr(observation,"_system_python",lambda:{"state":"SYSTEM_PYTHON_OBSERVED_ONLY","version":"3.14.4"})
    kernel = observation.apparmor
    readings={kernel.ENABLED:b"Y\n",kernel.RESTRICTED:b"1\n",kernel.PROCESS_LABEL:b"unconfined\n",
              kernel.LOADED:b"unpriv_bwrap (enforce)\nprivate-profile (complain)\n"}
    monkeypatch.setattr(kernel,"_read_kernel",lambda path,limit:readings[path])
    result=observation.observe(CONTEXT)
    assert result["image"] == {"os_release":"UBUNTU_26_04_RESOLUTE","image_os":"UBUNTU26",
                               "image_version":"20261214.36.1"}
    assert result["apparmor_enabled"] == result["restrict_unprivileged_userns"] == "YES"
    assert result["loaded_profile_names"]["unpriv_bwrap"] == "ENFORCE"
    assert result["loaded_profile_names"]["bwrap"] == "NOT_LISTED"
    assert result["packages"]["apparmor"]["version"] == "5.0.0~beta1-0ubuntu7"
    assert result["packages"]["util-linux"]["state"] == "NOT_LISTED"
    assert result["expected_package_map"]["/etc/apparmor.d/bwrap-userns-restrict"] == "apparmor"
    assert result["package_membership"]["/etc/apparmor.d/bwrap-userns-restrict"] == "LISTED"
    assert result["package_membership"]["/etc/apparmor.d/bwrap"] == "NOT_LISTED"
    assert result["package_membership"]["/usr/bin/bwrap"] == "LISTED"
    assert result["files"]["/usr/bin/bwrap"]["sha256"] == hashlib.sha256(b"synthetic executable").hexdigest()
    for field in ("loaded_policy_byte_identity","loaded_enforcing_transition","package_provenance",
                  "namespace_capability","runtime","syscall_root_cause"):
        assert result[field] == "NO_VERIFICADO"
    for field in ("namespace_execution_attempted","automatic_go","release_authority"):
        assert result[field] is False
    encoded=json.dumps(result)
    for private in ("private fixture profile","private-profile","private-secret-path","secret-package","secret-value"):
        assert private not in encoded


def test_resolute_observation_wrong_context_does_not_read(monkeypatch):
    def forbidden(*args,**kwargs):
        pytest.fail("unexpected observation")
    monkeypatch.setattr(observation,"_fixed_file",forbidden)
    monkeypatch.setattr(observation.apparmor,"_read_kernel",forbidden)
    for key,value in (("GITHUB_REF_PROTECTED","false"),("GITHUB_EVENT_NAME","pull_request"),
                      ("GITHUB_RUN_ATTEMPT","2"),("GITHUB_WORKFLOW_SHA","b"*40)):
        result=observation.observe({**CONTEXT,key:value})
        assert result["reason"] == "CONTEXT"
        assert not result["automatic_go"]
    assert observation.observe({**CONTEXT,"GITHUB_TOKEN":"fixture-secret"})["reason"] == "CONTEXT"


def test_resolute_observation_rejects_malformed_or_ambiguous_metadata(monkeypatch):
    package=b"Package: apparmor\nStatus: install ok installed\nArchitecture: amd64\nVersion: 5.0\n\n"
    for raw in (package+package, package.replace(b"5.0",b"malformed/version"),
                package.replace(b"Architecture:",b"Architecture: amd64\nArchitecture:")):
        assert observation._packages(raw)["apparmor"]["state"] in {"INVALID","AMBIGUOUS"}
    multi=observation._packages(package.replace(b"Package: apparmor",b"Package: apparmor\nPackage: bubblewrap"))
    assert multi["apparmor"]["state"] == multi["bubblewrap"]["state"] == "INVALID"
    assert observation._packages(None)["apparmor"]["state"] == "UNAVAILABLE"
    assert observation._image(b"ID=ubuntu\nVERSION_ID=24.04\nVERSION_CODENAME=noble\n",CONTEXT)["os_release"] == "UNVERIFIED"
    bad=observation._image(None,{**CONTEXT,"ImageOS":"private-image","ImageVersion":"private-version"})
    assert bad == {"os_release":"UNAVAILABLE","image_os":"UNVERIFIED","image_version":"UNVERIFIED"}


def test_resolute_observation_fixed_read_disallows_unsafe_path(tmp_path,monkeypatch):
    path=tmp_path/"target"
    path.write_bytes(b"profile")
    path.chmod(0o644)
    monkeypatch.setattr(observation,"FILE_BOUNDS",{str(path):32})
    actual_fstat=os.fstat; actual_stat=os.stat
    def synthetic(info):
        fields=("st_dev","st_ino","st_size","st_uid","st_gid","st_mode","st_nlink","st_mtime_ns","st_ctime_ns")
        row=SimpleNamespace(**{key:getattr(info,key) for key in fields})
        row.st_uid=0
        if stat.S_ISDIR(row.st_mode):
            row.st_mode &= ~0o022
        return row
    monkeypatch.setattr(observation.os,"fstat",lambda fd:synthetic(actual_fstat(fd)))
    monkeypatch.setattr(observation.os,"stat",lambda *args,**kw:synthetic(actual_stat(*args,**kw)))
    receipt,raw=observation._fixed_file(str(path))
    assert receipt["state"] == "FILESYSTEM_OBSERVED_ONLY" and raw == b"profile"
    assert receipt["sha256"] == hashlib.sha256(raw).hexdigest()
    path.chmod(0o666)
    assert observation._fixed_file(str(path))[0]["state"] == "UNSAFE"
    path.chmod(0o644)
    alias=tmp_path/"hardlink";os.link(path,alias)
    assert observation._fixed_file(str(path))[0]["state"] == "UNSAFE"
    alias.unlink()
    path.write_bytes(b"x"*33)
    assert observation._fixed_file(str(path))[0]["state"] == "INVALID"
    path.unlink(); path.symlink_to("/etc/passwd")
    assert observation._fixed_file(str(path))[1] is None
    assert observation._fixed_file("/etc/passwd")[0]["state"] == "UNAVAILABLE"


def test_resolute_workflow_is_protected_readonly_and_separate():
    workflow=yaml.load((Path(__file__).resolve().parents[1]/".github/workflows/ci.yml").read_text(),Loader=yaml.BaseLoader)
    job=workflow["jobs"]["control-resolute-observation"]
    assert job["runs-on"] == "ubuntu-26.04"
    assert job["permissions"] == {"contents":"read"}
    assert "needs" not in job and "environment" not in job
    assert job["if"] == workflow["jobs"]["control-custody-observation"]["if"]
    assert job["steps"][0]["with"]["persist-credentials"] == "false"
    run=job["steps"][1]["run"]
    assert "/usr/bin/env -i" in run and "/usr/bin/python3.14" in run
    assert "scripts.rc6_runner_resolute_observation" in run
    assert "GITHUB_TOKEN" not in run and "sudo" not in run
    assert "unshare" not in run and "bwrap" not in run
    assert "control-resolute-observation" not in workflow["jobs"]["application"]["needs"]
