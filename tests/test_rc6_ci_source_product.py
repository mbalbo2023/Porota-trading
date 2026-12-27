"""Fail-closed source-only wrapper tests; no remote, host, or Docker operations."""
from copy import deepcopy
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import rc6_ci_source_product as guard


ENV = dict(HOME="/private", PATH="/usr/bin", GITHUB_ACTIONS="true",
           RUNNER_ENVIRONMENT="github-hosted", GITHUB_REPOSITORY="mbalbo2023/Porota-trading",
           POROTA_MODE="PRODUCTION_PAPER", POROTA_EXECUTION_MODE="SIMULATION",
           PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
STATUS = "NoNewPrivs:\t1\n" + "".join(f"{field}:\t00000000\n" for field in
                                       ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))
SHA, TREE = "a"*40, "b"*40


@pytest.mark.parametrize("changes", [
    {"GH_TOKEN": "secret"}, {"IOL_PASSWORD": "secret"}, {"PYTHONPATH": "/outside"},
    {"GITHUB_ACTIONS": "false"}, {"RUNNER_ENVIRONMENT": "self-hosted"},
    {"GITHUB_REPOSITORY": "other/repo"}, {"POROTA_MODE": "PRODUCTION_LIVE"},
    {"POROTA_EXECUTION_MODE": "REAL"}, {"PYTHONNOUSERSITE": "0"},
])
def test_environment_denies_extra_credentials_and_context(changes):
    guard.check_env(ENV)
    with pytest.raises(guard.SourceProductRed):
        guard.check_env({**ENV, **changes})


@pytest.mark.parametrize("status,uid,gid,groups", [
    (STATUS, 0, 1000, []), (STATUS, 1000, 0, []), (STATUS, 1000, 1000, [999]),
    (STATUS.replace("NoNewPrivs:\t1", "NoNewPrivs:\t0"), 1000, 1000, []),
    (STATUS.replace("CapBnd:\t00000000", "CapBnd:\t00000001"), 1000, 1000, []),
    (STATUS.replace("CapEff:\t00000000\n", ""), 1000, 1000, []),
])
def test_real_nonroot_no_caps_no_new_privileges(status, uid, gid, groups):
    guard.check_privileges(STATUS, 1000, 1000, [])
    with pytest.raises(guard.SourceProductRed):
        guard.check_privileges(status, uid, gid, groups)


@pytest.mark.parametrize("interfaces,ipv4,ipv6", [
    ([(1, "lo"), (2, "eth0")], "Iface Destination\n", ""),
    ([(1, "lo")], "Iface Destination\neth0 00000000\n", ""),
    ([(1, "lo")], "Iface Destination\n", "0000 eth0\n"),
    ([(1, "lo")], "", ""),
    ([], "Iface Destination\n", ""),
])
def test_namespace_must_have_only_loopback_and_no_external_route(interfaces, ipv4, ipv6):
    guard.check_network([(1, "lo")], "Iface Destination\n", "0000 lo\n")
    with pytest.raises(guard.SourceProductRed):
        guard.check_network(interfaces, ipv4, ipv6)


def test_socket_environment_failure_is_red_not_skip(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise PermissionError("private environment error")
    monkeypatch.setattr(guard.socket, "socket", forbidden)
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_NATIVE_SOCKET_UNAVAILABLE"):
        guard.probe_sockets(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_docker_socket_writable_is_denied(monkeypatch, tmp_path):
    monkeypatch.setattr(guard.os, "access", lambda p, mode: str(p) == "/run/docker.sock")
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_DOCKER_ACCESS_DENIED"):
        guard.check_docker_access(1000, tmp_path)


def test_short_scratch_rule_rejects_user_or_tmpfs_paths(tmp_path):
    for path in (tmp_path, Path("/tmp/r6.abcdef"), Path("/var/tmp/rc6.abcdef")):
        with pytest.raises(guard.SourceProductRed, match="SHORT_SCRATCH"):
            guard.check_scratch(tmp_path, {"RUNNER_TEMP": str(path), "TMPDIR": str(path)})


def proof(tmp_path):
    junit = tmp_path / "product.junit.xml"
    junit.write_bytes(b'<testsuites><testsuite tests="2" failures="0" errors="0" skipped="0">'
                      b'<testcase name="active"/><testcase name="archive"/></testsuite></testsuites>')
    junit.chmod(0o600)
    value = dict(schema_version=1, status="SOURCE_ENGINEERING_PRODUCT_QUORUM_GREEN",
                 source_sha=SHA, source_tree_sha=TREE, artifact_admission=False,
                 automatic_go=False, runtime_authority=False, ci_activated=False, shards=16,
                 execution_workers=1, discovered=2, executed=2, retired_testcases=3,
                 globally_discovered=5, combined_junit_sha256=hashlib.sha256(junit.read_bytes()).hexdigest(),
                 collection_sha256="c"*64, sdk_partition={
                     "schema": "rc6.ci.sdk-partition.v1", "active_scope_verified": "SDK_ABSENT",
                     "archive_scope_verified": "PINNED_OFFHOST_OVERLAY_ONLY",
                     "discovery_scope_verified": "ARCHIVE_DISCOVERY_ONLY",
                     "active_collected_executed": 1, "archive_collected_executed": 1})
    return value, junit


def test_source_receipt_never_claims_image_artifact_or_runtime(tmp_path):
    value, junit = proof(tmp_path)
    result = guard.verify_receipt(value, SHA, TREE, junit)
    assert result["status"] == "SOURCE_ONLY_GREEN"
    assert result["image"] == "NOT_BUILT" and result["artifact"] == "NOT_CREATED"
    assert result["native_fund_paper"] == "NOT_EXECUTED_ISOLATED_IMAGE_REQUIRED"
    assert result["runtime"] == "NO_VERIFICADO" and result["artifact_admission"] is False


@pytest.mark.parametrize("field,wrong", [
    ("status", "GREEN_QUORUM_OFFLINE_ONLY"), ("source_sha", "d"*40), ("source_tree_sha", "e"*40),
    ("artifact_admission", True), ("automatic_go", True), ("runtime_authority", True),
    ("ci_activated", True), ("executed", 1), ("shards", 15), ("globally_discovered", 4),
])
def test_receipt_wrong_source_authority_or_quorum_denied(tmp_path, field, wrong):
    value, junit = proof(tmp_path)
    value[field] = wrong
    with pytest.raises(guard.SourceProductRed):
        guard.verify_receipt(value, SHA, TREE, junit)


def test_receipt_sdk_and_xml_failure_deny_even_if_digest_updated(tmp_path):
    value, junit = proof(tmp_path)
    changed = deepcopy(value)
    changed["sdk_partition"]["active_collected_executed"] = 2
    with pytest.raises(guard.SourceProductRed, match="SDK_QUORUM"):
        guard.verify_receipt(changed, SHA, TREE, junit)
    junit.write_bytes(junit.read_bytes().replace(b'<testcase name="active"/>', b'<testcase name="active"><skipped/></testcase>'))
    value["combined_junit_sha256"] = hashlib.sha256(junit.read_bytes()).hexdigest()
    with pytest.raises(guard.SourceProductRed, match="JUNIT_QUORUM"):
        guard.verify_receipt(value, SHA, TREE, junit)


def test_runner_red_no_receipt_and_private_directory_cleaned(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "preflight", lambda *args: tmp_path)
    monkeypatch.setattr(guard, "quiet", lambda *args, **kwargs: SimpleNamespace(
        returncode=2, stdout="private", stderr="secret"))
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_RUNNER_RED"):
        guard.run(tmp_path, SHA, TREE)
    assert list(tmp_path.iterdir()) == []
