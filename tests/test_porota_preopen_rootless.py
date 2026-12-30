"""Exercise preopen against private release files and a bounded Docker transport.

Filesystem custody, JSON/manifest checks, daemon boundary and container guards
remain real. Docker responses, socket metadata and the account's home are fixture
boundaries; no daemon, market, order route or systemd mutation is used.
"""
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
import stat

import pytest

import rc6_preopen as preopen
import rc6_paper_admission_gate as gate
from scripts import porota_operator_intent as intent
from scripts import rc6_operator_paper_rearm as rearm
from scripts import porota_rootless_host as host

SHA = "a" * 40
TREE = "b" * 40
IMAGE = "sha256:" + "c" * 64
AT = datetime(2026, 11, 16, 10, 21, tzinfo=preopen.TZ)


class FixtureIdentity(host.Identity):
    @property
    def socket(self):
        return self.home / "run/porota.sock"


def write_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return raw


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    home, root = tmp_path / "home", tmp_path / "porota"
    home.mkdir(mode=0o700)
    root.mkdir()
    identity = FixtureIdentity(os.getuid(), os.getgid(), "porota-test", home)
    identity.socket.parent.mkdir(mode=0o700)
    # Socket creation is prohibited in this offline test environment. Simulate
    # only its lstat result; Host.boundary still checks real directory custody
    # and the Docker transport's daemon identity/security options.
    identity.socket.touch()
    identity.state.mkdir(parents=True, mode=0o700)
    (identity.state / "releases").mkdir(mode=0o700)
    release = {
        "schema": "porota.release.v1", "source_sha": SHA, "source_tree": TREE,
        "image_id": IMAGE, "image_size_bytes": 100,
        "build_run_id": 123, "build_run_attempt": 1,
        "operating_mode": "PRODUCTION_PAPER", "execution_mode": "SIMULATION",
        "real_orders_sent_required": 0, "real_order_capability": "BLOCKED",
        "members": {name: {"bytes": 10, "sha256": "d" * 64} for name in (
            "porota-predeploy-image.tar.gz", "porota-deploy-bundle-v2.tgz",
            "porota-deploy-bundle-v2-manifest.json", "code-tests.json", "functional.json")},
    }
    manifest = identity.state / "releases" / SHA / "release.json"
    raw = write_private(manifest, release)
    current = {
        "schema": "porota.rootless.deploy.v1", "state": "VALIDADO_RUNTIME",
        "source_sha": SHA, "source_tree": TREE, "image_id": IMAGE,
        "attempt": "migration1", "daemon_id": "dedicated-daemon",
        "roles": {"observer": "1" * 64, "dashboard": "2" * 64},
        "real_orders_sent": 0, "operating_mode": "PRODUCTION_PAPER",
        "execution_mode": "SIMULATION",
        "release_manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "uid_mapping": {"container_uid": 0, "host_uid": identity.uid,
                        "host_gid": identity.gid, "effective_cgroup_limits": "VERIFIED"},
    }
    current_path = identity.state / "current.json"
    write_private(current_path, current)
    marker = {"candidate_sha": SHA, "candidate_tree_sha": TREE, "image_id": IMAGE,
              "validation_status": "VALIDATED_RUNTIME", "mode": "PRODUCTION_PAPER",
              "real_orders_sent": 0, "real_order_routes": "NOT_CALLED",
              "ppi_watch_untouched": True, "deployment_backend": "ROOTLESS_SPLIT"}
    marker_path = root / "data/deploy/CURRENT_STATE_V2.json"
    write_private(marker_path, marker)
    containers = {}
    for role, cid in current["roles"].items():
        mounts = [{"Type": "bind", "Destination": "/app/data", "Source": str(root / "data"), "RW": True},
                  {"Type": "bind", "Destination": "/app/operator", "Source": str(identity.operator), "RW": False}]
        if role == "observer":
            mounts.append({"Type": "bind", "Destination": "/run/secrets/ppi_production.json",
                           "Source": str(root / ".secrets/ppi_production.json"), "RW": False})
        containers[cid] = {
            "Id": cid, "Name": "/porota-rc6-" + role + "-migration1", "Image": IMAGE,
            "RestartCount": 0,
            "Config": {"Image": IMAGE, "User": "0:0", "WorkingDir": "/app", "Entrypoint": None,
                "Cmd": ["python", "o_dashboard.py" if role == "dashboard" else "bv_paper_runtime.py"],
                "Labels": {"io.porota.project": "rc6", "io.porota.role": role, "io.porota.attempt": "migration1"},
                "Env": ["POROTA_BUILD_SHA=" + SHA, "POROTA_CANDIDATE_TREE_SHA=" + TREE,
                    "DASHBOARD_OPERATION_MODE=PRODUCTION_PAPER", "EXECUTION_MODE=SIMULATION",
                    "REAL_ORDER_CAPABILITY=BLOCKED", "PAPER_V17_DB_PATH=/app/data/paper_v17/observer_v17.db"]},
            "Mounts": mounts,
            "State": {"Running": True, "OOMKilled": False, "Health": {"Status": "healthy"}},
            "HostConfig": {"ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"], "NetworkMode": "private", "PidMode": "",
                "Memory": 512 * 1024**2, "NanoCpus": 500_000_000, "PidsLimit": 128,
                "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=128m",
                          "/home/botuser/.cache": "rw,noexec,nosuid,size=64m",
                          "/home/botuser/.config": "rw,noexec,nosuid,size=16m"},
                "PortBindings": {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}
                    if role == "dashboard" else {}},
        }
    info = {"SecurityOptions": ["name=rootless"], "CgroupVersion": "2", "CgroupDriver": "systemd",
            "DockerRootDir": str(identity.store), "ID": "dedicated-daemon",
            "Driver": "overlay2", "DriverStatus": [["Backing Filesystem", "extfs"]]}
    state = {"identity": identity, "current": current, "current_path": current_path,
             "manifest": manifest, "release": release, "marker": marker, "marker_path": marker_path,
             "containers": containers, "info": info, "legacy": False,
             "socket_uid": identity.uid, "socket_kind": stat.S_IFSOCK}
    original_lstat = Path.lstat

    def socket_metadata(path):
        observed = original_lstat(path)
        if path == identity.socket:
            fields = list(observed)
            fields[0] = state["socket_kind"] | stat.S_IMODE(observed.st_mode)
            fields[4] = state["socket_uid"]
            return os.stat_result(fields)
        return observed

    def transport(_client, *args, **_kwargs):
        if args == ("info", "--format", "{{json .}}"):
            return json.dumps(info)
        if len(args) == 3 and args[:2] == ("container", "inspect"):
            return json.dumps([containers[args[2]]])
        raise AssertionError("Preopen requested a non-readonly or unexpected Docker operation: " + repr(args))

    def legacy_command(args, timeout=20):
        if args[:3] == ["docker", "inspect", "-f"]:
            image = preopen.EXPECTED_IMAGE if state["legacy"] else IMAGE
            return 0, "true|" + image + "|" + IMAGE + "|0|false|true", ""
        if args[:4] == ["docker", "image", "inspect", "-f"]:
            return 0, IMAGE, ""
        raise AssertionError(args)

    monkeypatch.setattr(host.Identity, "current", classmethod(lambda cls: identity))
    monkeypatch.setattr(host.Docker, "call", transport)
    monkeypatch.setattr(Path, "lstat", socket_metadata)
    monkeypatch.setattr(preopen, "ROOT", root)
    monkeypatch.setattr(preopen, "cmd", legacy_command)
    monkeypatch.setenv("POROTA_RUNTIME_BACKEND", "ROOTLESS")
    yield state


@pytest.mark.parametrize("role", ["observer", "dashboard"])
def test_exact_rootless_release_is_accepted_by_id_without_tags(runtime, role):
    result = preopen.container("porota_production_" + role, role == "observer")
    assert result["state"] == "GREEN", result
    assert result["image_id"] == IMAGE
    assert result["container_id"] == runtime["current"]["roles"][role]


def test_preopen_uses_critical_roles_of_the_isolated_shadow_release(runtime):
    current = runtime["current"]
    current["shadow_isolated"] = True
    current["roles"]["shadow"] = "3" * 64
    for role in ("observer", "dashboard"):
        item = runtime["containers"][current["roles"][role]]
        item["HostConfig"].update(Init=True, CpuShares=host.CPU_SHARES[role], Memory=0, NanoCpus=0)
        if role == "observer":
            item["Config"]["Env"].append(f"{host.SHADOW_ISOLATED_ENV}=1")
    write_private(runtime["current_path"], current)
    for role in ("observer", "dashboard"):
        result = preopen.container("porota_production_" + role, role == "observer")
        assert result["state"] == "GREEN", result
    del current["roles"]["shadow"]
    write_private(runtime["current_path"], current)
    result = preopen.container("porota_production_observer", True)
    assert result["reason"] == "PREOPEN_ROOTLESS_TOPOLOGY_INVALID"


def test_private_current_selects_rootless_without_environment_or_public_marker(runtime, monkeypatch):
    monkeypatch.delenv("POROTA_RUNTIME_BACKEND")
    runtime["marker_path"].unlink()
    assert preopen.container("porota_production_observer", True)["state"] == "GREEN"


def test_legacy_readonly_inspection_still_works_before_any_migration(runtime, monkeypatch):
    monkeypatch.delenv("POROTA_RUNTIME_BACKEND")
    runtime["current_path"].unlink()
    runtime["marker"].pop("deployment_backend")
    write_private(runtime["marker_path"], runtime["marker"])
    runtime["legacy"] = True
    assert preopen.container("porota_production_observer", True)["state"] == "GREEN"


@pytest.mark.parametrize("change", [
    {"state": "NO_VERIFICADO"}, {"state": "BLOQUEADO"}, {"daemon_id": "foreign"},
    {"image_id": "sha256:" + "e" * 64}, {"source_sha": "e" * 40}, {"source_tree": "e" * 40},
    {"real_orders_sent": 1}, {"real_orders_sent": None}, {"real_orders_sent": False},
    {"roles": {"observer": "1" * 64}}, {"roles": {"observer": "2" * 64, "dashboard": "1" * 64}},
    {"roles": {"observer": "1" * 64, "dashboard": "1" * 64}},
    {"release_manifest_sha256": "f" * 64}, {"uid_mapping": None},
    {"operating_mode": "PRODUCTION"}, {"execution_mode": "LIVE"},
])
def test_invalid_private_identity_never_falls_back_to_healthy_legacy(runtime, change):
    runtime["legacy"] = True
    write_private(runtime["current_path"], {**runtime["current"], **change})
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


@pytest.mark.parametrize("damage", ["missing", "malformed", "symlink", "public"])
def test_current_custody_cannot_be_replaced_by_data_marker(runtime, monkeypatch, damage):
    monkeypatch.delenv("POROTA_RUNTIME_BACKEND")
    runtime["legacy"] = True
    path = runtime["current_path"]
    if damage == "public":
        path.chmod(0o666)
    else:
        path.unlink()
        if damage == "malformed":
            path.write_text("not-json")
        elif damage == "symlink":
            path.symlink_to(runtime["marker_path"])
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


@pytest.mark.parametrize("change", [
    {"SecurityOptions": ["name=seccomp"]}, {"DockerRootDir": "/var/lib/docker"},
    {"CgroupVersion": "1"}, {"CgroupDriver": "cgroupfs"},
    {"Driver": "overlayfs", "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]]},
    {"Driver": "vfs"}, {"DriverStatus": None},
])
def test_wrong_daemon_boundary_cannot_reuse_private_receipt(runtime, change):
    runtime["info"].update(change)
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


@pytest.mark.parametrize("change", [{"socket_uid": 0}, {"socket_kind": stat.S_IFREG}])
def test_wrong_socket_owner_or_type_is_rejected(runtime, change):
    runtime.update(change)
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


@pytest.mark.parametrize("change", [
    {"container_uid": 1000}, {"container_uid": False}, {"host_uid": 0}, {"host_gid": 0},
    {"effective_cgroup_limits": "NO_VERIFICADO"},
])
def test_receipt_mapping_must_bind_namespace_zero_to_current_account(runtime, change):
    runtime["current"]["uid_mapping"].update(change)
    write_private(runtime["current_path"], runtime["current"])
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


@pytest.mark.parametrize("field", ["image", "source", "tree", "mount", "uid", "namespace", "restart", "stopped", "oom"])
def test_actual_container_drift_revokes_identity(runtime, field):
    item = runtime["containers"]["1" * 64]
    if field == "image": item["Image"] = "sha256:" + "f" * 64
    elif field in {"source", "tree"}:
        item["Config"]["Env"][0 if field == "source" else 1] += "bad"
    elif field == "mount": item["Mounts"][0]["Source"] = "/foreign/data"
    elif field == "uid": item["Config"]["User"] = "1000:1000"
    elif field == "namespace": item["HostConfig"]["PidMode"] = "host"
    elif field == "restart": item["RestartCount"] = 1
    elif field == "stopped": item["State"]["Running"] = False
    elif field == "oom": item["State"]["OOMKilled"] = True
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


def test_other_candidate_argument_cannot_borrow_validated_runtime(runtime):
    assert preopen.container("porota_production_observer", True, "f" * 40)["state"] == "RED"
    assert preopen.container("porota_production_observer", True, SHA)["state"] == "GREEN"


def test_manifest_changed_after_publication_is_rejected(runtime):
    runtime["manifest"].write_text(json.dumps({**runtime["release"], "source_tree": "e" * 40}))
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


def test_dashboard_health_is_required(runtime):
    runtime["containers"]["2" * 64]["State"]["Health"]["Status"] = "unhealthy"
    assert preopen.container("porota_production_dashboard")["state"] == "RED"


def test_explicit_legacy_request_cannot_downgrade_recorded_rootless(runtime, monkeypatch):
    runtime["legacy"] = True
    monkeypatch.setenv("POROTA_RUNTIME_BACKEND", "LEGACY")
    assert preopen.container("porota_production_observer", True)["state"] == "RED"


@pytest.fixture
def operator(runtime, monkeypatch):
    record = {"schema": rearm.REARM_SCHEMA, "status": rearm.REARM_STATUS,
              "candidate_sha": "3" * 40, "candidate_tree_sha": "4" * 40,
              "image_id": "sha256:" + "5" * 64,
              "deploy_run_id": 111, "deploy_run_attempt": 1, "runtime_validation_run_id": 111,
              "operator_comment_id": 222, "operator_github_login": "mbalbo2023", "rearm_run_id": 333,
              "issued_at_ar": "2026-11-10T10:00:00-03:00", "paper_mode": "PRODUCTION_PAPER",
              "real_orders_sent": 0, "real_order_routes": "NOT_CALLED", "ppi_watch_untouched": True}
    path = runtime["identity"].operator / rearm.RECEIPT_NAME
    write_private(path, record)
    monkeypatch.setattr(gate, "HOST_ROOT", preopen.ROOT)
    runtime.update(intent=record, intent_path=path)
    return runtime


def test_host_reads_original_private_intent_and_current_release(operator):
    authorized, reason, proof = rearm.evaluate_rearm(now=AT, context="host")
    assert authorized and reason == "OPERATOR_REARM_AUTHORIZED"
    assert proof["candidate_sha"] == SHA
    assert proof["operator_comment_id"] == operator["intent"]["operator_comment_id"]
    assert json.loads(operator["intent_path"].read_bytes()) == operator["intent"]


def test_host_publishes_private_gate_only_from_green_existing_active_intent(operator):
    before = operator["intent_path"].read_bytes()
    receipt = gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)
    target = operator["identity"].operator / "paper-preopen-v2.json"
    assert receipt["status"] == "GO_PAPER_SCALPING"
    assert receipt["candidate_sha"] == SHA
    assert target.stat().st_mode & 0o777 == 0o600
    assert json.loads(target.read_bytes()) == receipt
    assert operator["intent_path"].read_bytes() == before


def test_intraday_revalidation_keeps_daily_receipt_and_requires_exact_release(operator, monkeypatch):
    at = AT.replace(hour=13)
    daily = operator["identity"].operator / "paper-preopen-v2.json"
    original = gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)
    old_release = "e" * 40
    daily_raw = write_private(daily, {**original, "candidate_sha": old_release})
    ready = {"status": "GREEN", "phase": gate.REVALIDATION_PHASE}
    revalidated = gate.publish_release_revalidation(ready, now=at, expected_source_sha=SHA)
    assert revalidated["status"] == "GO_PAPER_SCALPING"
    assert revalidated["candidate_sha"] == SHA and revalidated["issued_at_ar"] == at.isoformat()
    assert revalidated["daily_gate_sha256"] == hashlib.sha256(daily_raw).hexdigest()
    assert daily.read_bytes() == daily_raw and revalidated["phase"] != original["phase"]

    # The verified bind mount maps this fixture's SSH UID to namespace root.
    read_gate = gate._read_gate
    monkeypatch.setattr(gate, "_read_gate", lambda path, **kwargs: read_gate(path, root_owned=False))
    monkeypatch.setattr(gate, "RUNTIME_V2_RECEIPT", daily)
    monkeypatch.setattr(gate, "evaluate_rearm", lambda now, **_: rearm.evaluate_rearm(now=now, context="host"))
    assert gate.admission_status(now=at, candidate_sha=SHA) == (True, "")
    assert not gate.admission_status(now=at, candidate_sha="f" * 40)[0]
    assert not gate.admission_status(now=at.replace(day=at.day + 1), candidate_sha=SHA)[0]
    assert not gate.admission_status(now=at.replace(hour=17), candidate_sha=SHA)[0]
    write_private(daily, {**original, "candidate_sha": old_release, "reason": "CHANGED"})
    assert not gate.admission_status(now=at, candidate_sha=SHA)[0]


@pytest.mark.parametrize("issue", ["red", "wrong_release", "missing_t10", "prior_no_go", "after_hours", "pause"])
def test_intraday_revalidation_does_not_create_go_without_its_authorities(operator, issue):
    daily = operator["identity"].operator / "paper-preopen-v2.json"
    if issue != "missing_t10":
        original = gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)
        if issue == "prior_no_go":
            original.update(status="NO_GO_PAPER_SCALPING", reason="PREOPEN_OR_RELEASE_NOT_GREEN")
        write_private(daily, {**original, "candidate_sha": "e" * 40})
    if issue == "pause":
        paused = {key: value for key, value in operator["intent"].items() if key in rearm._PAUSED_KEYS}
        write_private(operator["intent_path"], {**paused, "status": rearm.PAUSE_STATUS})
    now = AT.replace(hour=17 if issue == "after_hours" else 13)
    redone = gate.publish_release_revalidation(
        {"status": "RED" if issue == "red" else "GREEN", "phase": gate.REVALIDATION_PHASE},
        now=now, expected_source_sha="f" * 40 if issue == "wrong_release" else SHA)
    assert redone["status"] == "NO_GO_PAPER_SCALPING"
    if issue == "prior_no_go":
        assert not daily.with_name(gate.REVALIDATION_NAME).exists()


def test_pause_survives_invalid_release_and_never_creates_consent(operator):
    paused = {key: value for key, value in operator["intent"].items() if key in rearm._PAUSED_KEYS}
    paused["status"] = rearm.PAUSE_STATUS
    before = write_private(operator["intent_path"], paused)
    operator["current_path"].unlink()
    assert not rearm.evaluate_rearm(now=AT, context="host")[0]
    assert rearm.trusted_operator_pause(now=AT, context="host")["operator_comment_id"] == 222
    receipt = gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)
    assert receipt["status"] == "NO_GO_PAPER_SCALPING"
    assert operator["intent_path"].read_bytes() == before


def test_reading_missing_intent_never_creates_the_private_directory(runtime):
    directory = runtime["identity"].operator
    assert intent.read_intent(runtime["identity"].home, now=AT) is None
    assert not directory.exists()


@pytest.mark.parametrize("damage", ["missing", "symlink", "hardlink", "public", "wrong_owner"])
def test_private_intent_custody_is_required_for_host_authorization(operator, monkeypatch, damage):
    path = operator["intent_path"]
    if damage == "public":
        path.chmod(0o644)
    elif damage == "wrong_owner":
        real_fstat, target = os.fstat, path.stat()
        def foreign_owner(fd):
            observed = real_fstat(fd)
            if (observed.st_dev, observed.st_ino) == (target.st_dev, target.st_ino):
                fields = list(observed)
                fields[4] = os.getuid() + 1
                return os.stat_result(fields)
            return observed
        monkeypatch.setattr(os, "fstat", foreign_owner)
    elif damage == "hardlink":
        os.link(path, path.with_name("linked.json"))
    else:
        path.unlink()
        if damage == "symlink":
            fake = preopen.ROOT / "data/forged-intent.json"
            write_private(fake, operator["intent"])
            path.symlink_to(fake)
    assert rearm.evaluate_rearm(now=AT, context="host")[0] is False
    assert rearm.trusted_operator_pause(now=AT, context="host") is None


def test_data_intent_cannot_be_substituted_for_private_authority(operator):
    fake = preopen.ROOT / "data/forged-operator"
    write_private(fake / rearm.RECEIPT_NAME, operator["intent"])
    assert rearm.evaluate_rearm(now=AT, context="host", directory=fake)[0] is False
    with pytest.raises(ValueError):
        gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"},
                             now=AT, receipt_path=fake / "paper-preopen-v2.json")


def test_public_marker_cannot_replace_private_release_validation(operator):
    operator["current_path"].unlink()
    assert rearm.evaluate_rearm(now=AT, context="host")[0] is False
    receipt = gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)
    assert receipt["status"] == "NO_GO_PAPER_SCALPING"


def test_runtime_context_still_requires_namespace_root_custody(operator):
    # The same host UID is namespace zero only inside the verified container;
    # host context cannot weaken the existing runtime UID-zero reader.
    assert rearm.evaluate_rearm(now=AT, context="runtime",
                                directory=operator["identity"].operator,
                                candidate_sha=SHA, candidate_tree_sha=TREE)[0] is False


@pytest.mark.parametrize("damage", ["public", "parent_writable", "symlink", "wrong_owner"])
def test_private_operator_directory_custody_blocks_reads_and_publication(operator, monkeypatch, damage):
    directory = operator["identity"].operator
    if damage == "public":
        directory.chmod(0o755)
    elif damage == "parent_writable":
        directory.parent.chmod(0o777)
    elif damage == "symlink":
        moved = directory.with_name("moved")
        directory.rename(moved)
        directory.symlink_to(moved, target_is_directory=True)
    else:
        # The private reader pins each directory with open(O_NOFOLLOW) and
        # checks its owner through fstat(fd), not Path.stat(path). Simulate a
        # foreign owner at that exact trust boundary, identified by inode.
        own_directory = os.stat(directory)
        original_fstat = os.fstat

        def foreign_directory(fd):
            observed = original_fstat(fd)
            if (observed.st_dev, observed.st_ino) == (own_directory.st_dev, own_directory.st_ino):
                fields = list(observed)
                fields[4] = os.getuid() + 1
                return os.stat_result(fields)
            return observed

        monkeypatch.setattr(os, "fstat", foreign_directory)
    assert rearm.evaluate_rearm(now=AT, context="host")[0] is False
    with pytest.raises((OSError, ValueError)):
        gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)


def test_rootless_host_reader_cannot_run_as_root(operator, monkeypatch):
    def root_account(cls):
        raise host.Hold("NONROOT_SSH_IDENTITY_REQUIRED")
    monkeypatch.setattr(host.Identity, "current", classmethod(root_account))
    assert preopen.container("porota_production_observer", True)["state"] == "RED"
    assert rearm.evaluate_rearm(now=AT, context="host")[0] is False
    with pytest.raises(ValueError, match="NONROOT_SSH_IDENTITY_REQUIRED"):
        gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)


@pytest.mark.parametrize("damage", ["public", "symlink"])
def test_existing_unsafe_gate_cannot_be_overwritten(operator, damage):
    path = operator["identity"].operator / "paper-preopen-v2.json"
    if damage == "public":
        original = write_private(path, {"status": "NO_GO_PAPER_SCALPING"})
        path.chmod(0o644)
    else:
        original = operator["intent_path"].read_bytes()
        path.symlink_to(operator["intent_path"])
    with pytest.raises((OSError, ValueError)):
        gate.publish_preopen({"status": "GREEN", "phase": "T_MINUS_10"}, now=AT)
    assert path.read_bytes() == original


@pytest.mark.parametrize("result, at", [
    ({"status": "RED", "phase": "T_MINUS_10"}, AT),
    ({"status": "GREEN", "phase": "T_MINUS_45"}, AT),
    ({"status": "GREEN", "phase": "T_MINUS_10"}, AT.replace(hour=11)),
])
def test_private_publication_keeps_full_green_and_time_requirements(operator, result, at):
    receipt = gate.publish_preopen(result, now=at)
    assert receipt["status"] == "NO_GO_PAPER_SCALPING"


@pytest.fixture
def byma_review(runtime, monkeypatch):
    source = runtime["manifest"].parent / "source"
    source.mkdir(mode=0o700)
    module = source / "rc6_preopen.py"
    module.touch()
    relative = "ops/policy/rc6-byma-reviewed-authority-v1.json"
    paths = {"release": source / relative, "legacy": preopen.ROOT / relative}
    review = {"schema": "porota-byma-authority-review-v1", "decision_effect": "OBSERVE_ONLY",
              "real_money_authorized": False, "valid_through_ar": "2026-12-31",
              "pages": {"HOURS": {"url": "https://www.byma.com.ar/mercado/horarios",
                                   "sha256": "a" * 64},
                        "CALENDAR": {"url": "https://www.byma.com.ar/mercado/calendario-bursatil",
                                     "sha256": "c" * 64}}}
    for path in paths.values():
        write_private(path, review)
    watch = preopen.ROOT / "data/market/byma_morning_watch_latest.json"
    write_private(watch, {"observed_at": AT.isoformat(), "state": "CHANGED_REVIEW_REQUIRED",
                          "changed_components": ["HOURS"],
                          "pages": {name: {**review["pages"][name], "status": "OK",
                                           "scope": "h1-to-footer-v2"}
                                    for name in ("HOURS", "CALENDAR")},
                          "pending_review": {"HOURS": {"sha256": "a" * 64}}})
    monkeypatch.setattr(preopen, "__file__", str(module))
    monkeypatch.setattr(preopen, "BYMA_MORNING_WATCH", watch)
    monkeypatch.setattr(preopen, "BYMA_AUTHORITY_REVIEW", paths["legacy"])
    return paths, review


@pytest.mark.parametrize("explicit_backend", [True, False])
def test_rootless_byma_review_comes_from_release_source(runtime, byma_review, monkeypatch, explicit_backend):
    paths, _review = byma_review
    paths["legacy"].write_text("{}")
    if not explicit_backend:
        monkeypatch.delenv("POROTA_RUNTIME_BACKEND")
    result = preopen.byma_morning_watch(AT.date())
    assert result["state"] == "AMBER", result
    assert result["reason"] == "BYMA_CRITICAL_REVIEWED_EXACT"


@pytest.mark.parametrize("damage", ["missing", "digest", "expired", "real_money"])
def test_rootless_byma_review_never_falls_back_to_legacy_policy(byma_review, damage):
    paths, review = byma_review
    if damage == "missing":
        paths["release"].unlink()
    else:
        if damage == "digest": review["pages"]["HOURS"]["sha256"] = "b" * 64
        elif damage == "expired": review["valid_through_ar"] = "2026-11-15"
        elif damage == "real_money": review["real_money_authorized"] = True
        write_private(paths["release"], review)
    result = preopen.byma_morning_watch(AT.date())
    assert result["state"] == "RED", result
    assert result["reason"] == "BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED"


def test_legacy_byma_review_keeps_original_host_path(runtime, byma_review, monkeypatch):
    paths, _review = byma_review
    monkeypatch.delenv("POROTA_RUNTIME_BACKEND")
    runtime["current_path"].unlink()
    runtime["marker_path"].unlink()
    paths["release"].write_text("{}")
    assert preopen.byma_morning_watch(AT.date())["reason"] == "BYMA_CRITICAL_REVIEWED_EXACT"
    paths["legacy"].unlink()
    assert preopen.byma_morning_watch(AT.date())["reason"] == "BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED"


def live_iol_preopen(at):
    return {"schema": "POROTA_RC6_PREOPEN_V3", "status": "GREEN", "phase": gate.REVALIDATION_PHASE,
            "generated_at_ar": at.isoformat(), "red_checks": [], "dry_equivalent": False,
            "checks": {"observer_db": {"state": "GREEN", "market_provider": "IOL_REST",
                                       "iol_owner_authenticated": True,
                                       "observer_state": {"mode": "PRODUCTION_PAPER",
                                                          "session_state": "MARKET_OPEN",
                                                          "process_state": "RUNNING",
                                                          "real_orders_sent": 0}}}}


def test_current_iol_t10_reports_the_issued_clock(operator, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    issued = AT.replace(second=24)
    now = issued.replace(hour=11)
    daily = operator["identity"].operator / gate.HOST_V2_RECEIPT.name
    result = {**live_iol_preopen(issued), "phase": "T_MINUS_10"}
    assert gate.publish_preopen(result, now=issued)["status"] == "GO_PAPER_SCALPING"
    original = daily.read_bytes()
    late = gate.publish_preopen({**result, "status": "RED"}, now=now)
    assert late["reason"] == "PAPER_T10_OUTSIDE_SCHEDULE"
    assert daily.read_bytes() == original

    read_gate = gate._read_gate
    monkeypatch.setattr(gate, "_read_gate", lambda path, **kwargs: read_gate(path, root_owned=False))
    monkeypatch.setattr(gate, "RUNTIME_V2_RECEIPT", daily)
    monkeypatch.setattr(gate, "evaluate_rearm", lambda now, **_: rearm.evaluate_rearm(now=now, context="host"))

    check = gate.paper_admission_check(now=now, candidate_sha=SHA)
    assert check == gate.PaperAdmissionCheck(True, "PREOPEN_GREEN_RELEASE_PAPER_ZERO", "T_MINUS_10", issued, "T10_CURRENT")
    assert gate.admission_status(now=now, candidate_sha=SHA) == (True, "")


def test_iol_recovery_rechecks_provider_after_missing_observer_evidence_at_t10(operator, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    directory = operator["identity"].operator
    now = AT.replace(hour=11)
    t10 = {**live_iol_preopen(AT), "phase": "T_MINUS_10", "checks": {}}
    receipt = gate.publish_preopen(t10, now=AT)
    assert (receipt["status"], receipt["reason"]) == (
        "NO_GO_PAPER_SCALPING", "PAPER_PREOPEN_PROVIDER_UNAVAILABLE")
    assert gate.iol_recovery_due(directory, now=now)

    proof = live_iol_preopen(now)
    observer = proof["checks"]["observer_db"]
    observer["iol_owner_authenticated"] = False
    rejected = gate.publish_release_revalidation(proof, now=now, expected_source_sha=SHA)
    assert rejected["status"] == "NO_GO_PAPER_SCALPING"
    assert gate.iol_recovery_due(directory, now=now)

    observer["iol_owner_authenticated"] = True
    recovered = gate.publish_release_revalidation(proof, now=now, expected_source_sha=SHA)
    assert (recovered["status"], recovered["t10_state"]) == ("GO_PAPER_SCALPING", "T10_TECHNICAL_HOLD")
    assert not gate.iol_recovery_due(directory, now=now)


@pytest.mark.parametrize("recorded_provider", ["IOL_REST", None])
def test_iol_recovers_technical_t10_for_current_release_without_rewriting_daily(operator, monkeypatch, recorded_provider):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    now = AT.replace(hour=15)
    directory = operator["identity"].operator
    daily = directory / gate.HOST_V2_RECEIPT.name
    original = gate.publish_preopen({**live_iol_preopen(AT), "phase": "T_MINUS_10", "status": "RED"}, now=AT)
    original["candidate_sha"] = "e" * 40
    if recorded_provider is None:
        del original["market_provider"]
    raw = write_private(daily, original)
    assert gate.iol_recovery_due(directory, now=now)

    receipt = gate.publish_release_revalidation(live_iol_preopen(now), now=now, expected_source_sha=SHA)
    assert receipt["status"] == "GO_PAPER_SCALPING"
    assert receipt["phase"] == gate.RECOVERY_PHASE
    assert receipt["reason"] == "PAPER_INTRADAY_PREOPEN_RECOVERED"
    assert receipt["daily_gate_sha256"] == hashlib.sha256(raw).hexdigest()
    assert (receipt["candidate_sha"], receipt["candidate_tree_sha"], receipt["image_id"]) == (SHA, TREE, IMAGE)
    assert daily.read_bytes() == raw
    assert not gate.iol_recovery_due(directory, now=now)

    read_gate = gate._read_gate
    monkeypatch.setattr(gate, "_read_gate", lambda path, **kwargs: read_gate(path, root_owned=False))
    monkeypatch.setattr(gate, "RUNTIME_V2_RECEIPT", daily)
    monkeypatch.setattr(gate, "evaluate_rearm", lambda now, **_: rearm.evaluate_rearm(now=now, context="host"))
    assert gate.admission_status(now=now, candidate_sha=SHA) == (True, "")
    assert not gate.admission_status(now=now, candidate_sha="f" * 40)[0]
    assert not gate.admission_status(now=now.replace(hour=17), candidate_sha=SHA)[0]
    assert not gate.admission_status(now=now.replace(day=now.day + 1), candidate_sha=SHA)[0]
    write_private(daily, {**original, "candidate_sha": "f" * 40})
    assert not gate.admission_status(now=now, candidate_sha=SHA)[0]
    write_private(daily, original)
    write_private(directory / gate.REVALIDATION_NAME, {**receipt, "candidate_tree_sha": "f" * 40})
    assert not gate.admission_status(now=now, candidate_sha=SHA)[0]


@pytest.mark.parametrize("defect", ["operator_pause", "provider", "explicit_hold", "wrong_day",
                                    "not_live", "probe_red", "stale_probe", "invalid_owner", "real_order"])
def test_iol_recovery_keeps_operator_provider_clock_and_safety_holds(operator, monkeypatch, defect):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    now = AT.replace(hour=15, minute=20)
    directory = operator["identity"].operator
    daily = directory / gate.HOST_V2_RECEIPT.name
    original = gate.publish_preopen({**live_iol_preopen(AT), "phase": "T_MINUS_10", "status": "RED"}, now=AT)
    result = live_iol_preopen(now)
    observer = result["checks"]["observer_db"]
    if defect == "operator_pause":
        paused = {key: value for key, value in operator["intent"].items() if key in rearm._PAUSED_KEYS}
        write_private(operator["intent_path"], {**paused, "status": rearm.PAUSE_STATUS})
    elif defect == "provider":
        original["market_provider"] = "PPI"
    elif defect == "explicit_hold":
        original["reason"] = "PAPER_PREOPEN_PROVIDER_MISMATCH"
    elif defect == "wrong_day":
        original["trade_day_ar"] = AT.replace(day=AT.day - 1).date().isoformat()
    elif defect == "not_live":
        result["dry_equivalent"] = True
    elif defect == "probe_red":
        result["red_checks"] = ["observer_db"]
    elif defect == "stale_probe":
        result["generated_at_ar"] = now.replace(minute=10).isoformat()
    elif defect == "invalid_owner":
        observer["iol_owner_authenticated"] = False
    elif defect == "real_order":
        observer["observer_state"]["real_orders_sent"] = 1
    raw = write_private(daily, original)
    receipt = gate.publish_release_revalidation(result, now=now, expected_source_sha=SHA)
    assert receipt["status"] == "NO_GO_PAPER_SCALPING"
    assert daily.read_bytes() == raw


@pytest.mark.parametrize(("kind", "expected"), [
    ("absent", "T10_ABSENT"), ("late", "T10_LATE"),
    ("other_release", "T10_OTHER_RELEASE"), ("prior_session", "T10_PRIOR_SESSION"),
])
def test_iol_proof_restores_the_current_session_with_an_incomplete_t10(operator, monkeypatch, kind, expected):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    now = AT.replace(hour=15)
    directory = operator["identity"].operator
    daily = directory / gate.HOST_V2_RECEIPT.name
    raw = None
    if kind != "absent":
        source_time = {"late": AT.replace(minute=30), "prior_session": AT.replace(day=13)}.get(kind, AT)
        result = {**live_iol_preopen(source_time), "phase": "T_MINUS_10"}
        if kind == "late":
            # A late receipt left by the previous release can still be recovered.
            original = {"schema": "RC6_PAPER_PREOPEN_GATE_V2", "status": "NO_GO_PAPER_SCALPING",
                        "reason": gate.TECHNICAL_T10_HOLD, "candidate_sha": SHA,
                        "market_provider": gate.IOL_PROVIDER, "trade_day_ar": source_time.date().isoformat(),
                        "issued_at_ar": source_time.isoformat(), "phase": "MANUAL_OR_OUTSIDE_SCHEDULE"}
        else:
            original = gate.publish_preopen(result, now=source_time)
        if kind == "other_release":
            original["candidate_sha"] = "f" * 40
        raw = write_private(daily, original)

    read_gate = gate._read_gate
    monkeypatch.setattr(gate, "_read_gate", lambda path, **kwargs: read_gate(path, root_owned=False))
    monkeypatch.setattr(gate, "RUNTIME_V2_RECEIPT", daily)
    monkeypatch.setattr(gate, "evaluate_rearm", lambda now, **_: rearm.evaluate_rearm(now=now, context="host"))
    check = gate.paper_admission_check(now=now, candidate_sha=SHA)
    assert check == gate.PaperAdmissionCheck(False, "PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID", t10_state=expected)
    assert gate.admission_status(now=now, candidate_sha=SHA) == (False, check.reason)
    assert gate.iol_recovery_due(directory, now=now)

    receipt = gate.publish_release_revalidation(live_iol_preopen(now), now=now, expected_source_sha=SHA)
    assert receipt["t10_state"] == expected and receipt["status"] == "GO_PAPER_SCALPING"
    assert receipt["daily_gate_sha256"] == (hashlib.sha256(raw).hexdigest() if raw is not None else None)
    assert gate.paper_admission_check(now=now, candidate_sha=SHA) == gate.PaperAdmissionCheck(
        True, "PAPER_INTRADAY_PREOPEN_RECOVERED", gate.RECOVERY_PHASE, now, expected)
    assert gate.admission_status(now=now, candidate_sha=SHA) == (True, "")
    assert not gate.iol_recovery_due(directory, now=now)
    assert not gate.admission_status(now=now.replace(hour=17), candidate_sha=SHA)[0]
    if raw is None:
        assert not daily.exists()
    else:
        assert daily.read_bytes() == raw

    write_private(directory / gate.REVALIDATION_NAME, {**receipt, "image_id": "sha256:" + "f" * 64})
    assert not gate.admission_status(now=now, candidate_sha=SHA)[0]
    assert gate.iol_recovery_due(directory, now=now)


def test_invalid_daily_custody_is_not_treated_as_missing(operator, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    now = AT.replace(hour=15)
    directory = operator["identity"].operator
    daily = directory / gate.HOST_V2_RECEIPT.name
    daily.symlink_to(directory / "missing")
    result = gate.publish_release_revalidation(live_iol_preopen(now), now=now, expected_source_sha=SHA)
    assert result["reason"] == "PAPER_RELEASE_REVALIDATION_DAILY_GATE_INVALID"
    assert not gate.iol_recovery_due(directory, now=now)


def test_iol_intraday_marks_only_the_t10_timer_as_advisory():
    check = {"state": "RED", "units": {"porota-preopen-rc6.timer": {"state": "RED"}}}
    diagnostic = preopen._intraday_timer_check(check)
    assert diagnostic["state"] == "AMBER" and diagnostic["reason"] == "T10_TIMER_NOT_READY"
    assert diagnostic["units"]["porota-preopen-rc6.timer"]["state"] == "RED"
    check["units"]["porota-fast-functional-health-rc6.timer"] = {"state": "RED"}
    assert preopen._intraday_timer_check(check)["state"] == "RED"
