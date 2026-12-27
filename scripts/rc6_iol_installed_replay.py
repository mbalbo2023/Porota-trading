"""Exercise the installed image with fixtures in a private Docker sandbox."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import shutil

from scripts.porota_rootless_host import CID, DB_RELATIVE, database_snapshot, decode, require


def workspace_volume(item):
    """Accept only the anonymous local /tmp the engine created for this one container."""
    settings = item.get("HostConfig")
    require(isinstance(settings, dict), "REPLAY_ISOLATION_UNVERIFIED")
    # Namespace UID0 is the real producer identity in the rootless observer.
    # This isolated replay must exercise the owner-file gate without stubs.
    require(item.get("Config", {}).get("User") == "0:0"
            and settings.get("Privileged") in (None, False)
            and set(settings.get("CapDrop") or ()) == {"ALL"}
            and not settings.get("CapAdd")
            and "no-new-privileges:true" in (settings.get("SecurityOpt") or ())
            and not settings.get("Devices") and not settings.get("DeviceRequests")
            and not settings.get("PidMode") and not settings.get("IpcMode") == "host"
            and not settings.get("UsernsMode") == "host", "REPLAY_PROCESS_ISOLATION_UNVERIFIED")
    declared, mounted = settings.get("Mounts"), item.get("Mounts")
    require(settings.get("NetworkMode") == "none" and not settings.get("Binds") and not settings.get("Tmpfs")
            and not settings.get("VolumesFrom") and isinstance(declared, list) and len(declared) == 1
            and isinstance(mounted, list) and len(mounted) == 1, "REPLAY_ISOLATION_UNVERIFIED")
    spec, volume = declared[0], mounted[0]
    require(isinstance(spec, dict) and isinstance(volume, dict), "REPLAY_WORKSPACE_IDENTITY_UNVERIFIED")
    options = spec.get("VolumeOptions")
    require(spec.get("Type") == "volume" and spec.get("Target") == "/tmp" and spec.get("Source", "") == ""
            and spec.get("ReadOnly", False) is False and not spec.get("BindOptions") and not spec.get("TmpfsOptions")
            and (options is None or isinstance(options, dict) and not any(options.values()))
            and volume.get("Type") == "volume" and volume.get("Destination") == "/tmp"
            and volume.get("Driver") == "local" and volume.get("RW") is True
            and isinstance(volume.get("Name"), str) and CID.fullmatch(volume["Name"]),
            "REPLAY_WORKSPACE_IDENTITY_UNVERIFIED")
    return volume["Name"]


def run_host(manager, source_sha, source_tree, attempt):
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    from scripts.rc6_iol_offhost import FCI_NATIVE_MIN_CASES, fixture_execution_valid

    with scheduler_lock(manager.identity):
        manager, current, release = verified_host(manager.root, manager.identity)
        require((release["source_sha"], release["source_tree"], current["attempt"], current.get("market_provider")) ==
                (source_sha, source_tree, attempt, "IOL_REST"), "REPLAY_INSTALLED_RELEASE_MISMATCH")
        before = database_snapshot(manager.root / DB_RELATIVE)
        require(before == current["database"], "REPLAY_DATABASE_IDENTITY_UNVERIFIED")
        image = current["image_id"]
        name = "porota-rc6-iol-replay-" + attempt
        free_before = shutil.disk_usage(manager.identity.store).free
        # A private disk volume also supports the worker's anonymous COLD pack and same-inode publication.
        cid = manager.docker.call("container", "create", "--name", name, "--label", "io.porota.scope=rc6-iol-replay",
            "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--user", "0:0", "--cpus", "0.75", "--memory", "512m", "--pids-limit", "96",
            "--mount", "type=volume,dst=/tmp", "--env", "TMPDIR=/tmp", "--env", "POROTA_IOL_OFFHOST_IPC=1",
            "--no-healthcheck", "--entrypoint", "python", image, "-B", "-m", "scripts.rc6_iol_installed_replay")
        require(CID.fullmatch(cid), "REPLAY_CONTAINER_ID_INVALID")

        def inspect():
            item = manager.inspect(cid)
            require(item.get("Name") == "/" + name and item.get("Image") == image and
                    (item.get("Config", {}).get("Labels") or {}).get("io.porota.scope") == "rc6-iol-replay",
                    "REPLAY_CONTAINER_IDENTITY_UNVERIFIED")
            return item

        volume = None
        try:
            volume = workspace_volume(inspect())
            proc = manager.docker.command_result("container", "start", "--attach", cid, timeout=385)
            fixture_state = inspect()["State"]
            require(fixture_state.get("OOMKilled") is False, "REPLAY_FIXTURE_OOM_OR_UNVERIFIED")
            require(proc.returncode == 0 and fixture_state.get("ExitCode") == 0,
                    "REPLAY_FIXTURE_PROCESS_EXIT_NONZERO")
            require(bool(proc.stdout.strip()), "REPLAY_FIXTURE_RECEIPT_EMPTY")
            result = decode(proc.stdout.strip())
            require(isinstance(result, dict) and result.get("schema") == "porota.iol.focus.v1"
                    and result.get("status") in {"PASS", "FAIL"}, "REPLAY_FIXTURE_RECEIPT_UNVERIFIED")
            execution = result.get("fixture_execution")
            require(fixture_execution_valid(execution, result), "REPLAY_FIXTURE_EXECUTION_UNVERIFIED")
            native = result.get("native_fund_paper")
            if result["status"] == "PASS":
                require(result.get("sdk_focus", {}).get("scope") == "ACTIVE_SDK_ABSENT",
                        "REPLAY_ACTIVE_SDK_SCOPE_UNVERIFIED")
                require(execution["state"] == "COMPLETED" and execution.get("pytest_exit_code") == 0,
                        "REPLAY_FIXTURE_EXECUTION_INCOMPLETE")
                require(isinstance(native, dict)
                        and all(type(native.get(key)) is int for key in ("collected", "executed", "skipped", "failed"))
                        and native["collected"] >= FCI_NATIVE_MIN_CASES and native["executed"] == native["collected"]
                        and native["skipped"] == 0 and native["failed"] == 0 and native["status"] == "PASS",
                        "REPLAY_NATIVE_FUND_NOT_EXERCISED")
            # A typed FAIL (including timeout) is evidence of an incomplete or
            # unsuccessful replay, *not* a completed native proof. Preserve
            # its causal stage without promoting it to PASS or hiding it.

        finally:
            stopped = inspect()
            if stopped["State"].get("Running") is True:
                manager.docker.call("container", "stop", "--time", "5", cid)
            if volume is None:
                manager.docker.call("container", "rm", cid)
            else:
                require(workspace_volume(inspect()) == volume, "REPLAY_WORKSPACE_CHANGED")
                manager.docker.call("container", "rm", "--volumes", cid)
                remaining = manager.docker.call("volume", "ls", "--quiet", "--filter", "name=" + volume)
                require(volume not in remaining.splitlines(), "REPLAY_WORKSPACE_NOT_REMOVED")
            # Failures must not bypass the same post-cleanup custody check.
            require(database_snapshot(manager.root / DB_RELATIVE) == before, "REPLAY_DATABASE_IDENTITY_CHANGED")
        result.update({"source_sha": source_sha, "source_tree": source_tree, "image_id": image,
                       "attempt": attempt, "dataset": "SYNTHETIC_ISOLATED", "network": "NONE",
                       "operational_mounts": 0, "workspace": "DISPOSABLE_CONTAINER", "real_orders_sent": 0,
                       "fixture_storage": {"kind": "ANONYMOUS_LOCAL_VOLUME", "mounted": 1, "remaining": 0,
                                           "docker_free_bytes_before": free_before,
                                           "docker_free_bytes_after": shutil.disk_usage(manager.identity.store).free},
                       "observed_at": datetime.now(timezone.utc).isoformat()})
        return result


def main():
    from scripts.rc6_iol_offhost import run_fixture_suite

    require(os.geteuid() == 0 and os.environ.get("POROTA_IOL_OFFHOST_IPC") == "1" and
            not any(os.getenv(key) for key in ("PAPER_V17_DB_PATH", "PPI_API_KEY", "IOL_PASSWORD", "DO_SSH_KEY")),
            "REPLAY_ISOLATION_REQUIRED")
    print(json.dumps(run_fixture_suite(sdk_free=True), sort_keys=True))


if __name__ == "__main__":
    main()

