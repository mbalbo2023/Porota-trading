#!/usr/bin/env python3
"""Deploy V2 installation of reviewed IOL and existing postclose drop-ins."""
from __future__ import annotations

import json
import grp
from hashlib import sha256
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time


UNIT_ROOT = Path("/etc/systemd/system")
PRODUCT_ROOT = Path("/opt/porota-trading")
SYSTEMCTL = "/usr/bin/systemctl"
OVERRIDE = "95-porota-iol-rest.conf"
IOL_HEALTH = "porota-iol-oauth-health-rc6.service"
IOL_COLLECTOR = "porota-iol-shadow-collector-rc6.service"
IOL_COLLECTOR_TIMER = IOL_COLLECTOR.removesuffix(".service") + ".timer"
# Only an existing, verified timer is stopped, never a running collector.
# The native service has a 210s TimeoutStartSec. Allow natural completion.
COLLECTOR_DRAIN_SECONDS = 225
COLLECTOR_DEPLOY_SECONDS = 2400
COLLECTOR_WRAPPER_SECONDS = 2600
# Two properties reads and one start, each bounded at 30s; keep the
# restoration path within the Actions-side 2640s transport budget.
COLLECTOR_RESTORE_RESERVE_SECONDS = 90
POSTCLOSE = "porota-snapshot-postclose-rc6.service"
POSTCLOSE_TIMER = POSTCLOSE.removesuffix(".service") + ".timer"
# Existing calendar window floor+8..+15 is seven minutes. Only this managed
# drop-in changes; preserve every existing configuration coordinate.
POSTCLOSE_BUDGET_SECONDS = 7 * 60
POSTCLOSE_BUDGET_OVERRIDE = "95-porota-postclose-budget.conf"
POSTCLOSE_BUDGET_CONTENT = b"[Service]\nTimeoutStartSec=7min\n"
POSTCLOSE_CALENDARS = frozenset(f"Mon..Fri *-*-* {hour}:23:00 America/Argentina/Buenos_Aires" for hour in (17, 18))
POSTCLOSE_TIMER_CONTENT = ("[Timer]\nOnCalendar=\n" + "".join("OnCalendar=" + value + "\n" for value in sorted(POSTCLOSE_CALENDARS))).encode()
LEGACY = {
    IOL_COLLECTOR: ("/scripts/rc6_source_cycle_dispatch.py", frozenset()),
    IOL_HEALTH: ("/scripts/rc6_iol_oauth_health.py", frozenset({"90-porota-iol-release.conf"})),
}
SERVICE_KEYS = "ActiveState,LoadState,FragmentPath,DropInPaths,NeedDaemonReload,ExecStart,User,Group,Conditions,WorkingDirectory,TimeoutStartUSec"
TIMER_KEYS = "LoadState,ActiveState,UnitFileState,Triggers,TimersCalendar,TimersMonotonic,AccuracyUSec,Persistent,FragmentPath,DropInPaths,NeedDaemonReload"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class UnitVerificationError(ValueError):
    def __init__(self, reason, checks):
        super().__init__(reason)
        self.checks = {key: bool(value) for key, value in checks.items()}


def checked_path(path, owner, *, directory=False):
    require(not any(item.is_symlink() for item in (path, *path.parents)), "IOL_UNIT_PATH_ALIAS")
    info = path.lstat()
    correct_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    require(info.st_uid == owner and not info.st_mode & 0o022 and correct_type, "IOL_UNIT_PATH_CUSTODY")


def systemctl(*args):
    result = subprocess.run((SYSTEMCTL, *args), capture_output=True, text=True, timeout=30, check=False)
    require(result.returncode == 0, "IOL_SYSTEMD_COMMAND_FAILED")
    return result.stdout


def properties(unit, keys):
    result = {}
    for line in systemctl("show", "--no-pager", "-p", keys, unit).splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in result:
            require(key in {"TimersCalendar", "TimersMonotonic"}, "IOL_SYSTEMD_DUPLICATE_PROPERTY")
            result[key] += " " + value
        else:
            result[key] = value
    return result


def launcher_command(account, unit):
    return (f"/usr/bin/env -i HOME={account.pw_dir} USER={account.pw_name} LOGNAME={account.pw_name} "
            "PATH=/usr/bin:/bin:/usr/sbin:/sbin POROTA_RUNTIME_BACKEND=ROOTLESS PYTHONDONTWRITEBYTECODE=1 "
            f"/usr/bin/python3 -B {account.pw_dir}/.local/state/porota-rc6/scheduler-dispatch.py --unit {unit}")


def definition(account, unit, *, pin_directory=True):
    directory = f"WorkingDirectory={PRODUCT_ROOT}\n" if pin_directory and unit == IOL_HEALTH else ""
    return ("[Unit]\nDescription=Porota RC6 IOL REST OBSERVE_ONLY\nConditionPathExists=\n\n"
            f"[Service]\nUser={account.pw_name}\nGroup={account.pw_gid}\n{directory}ExecStart=\n"
            f"ExecStart={launcher_command(account, unit)}\n").encode()


def effective(service, account, unit, path):
    match = re.search(r"argv\[\]=([^;]+);", service.get("ExecStart", ""))
    return (service.get("User") == account.pw_name and service.get("Group") == str(account.pw_gid)
            and str(path) in service.get("DropInPaths", "").split() and service.get("NeedDaemonReload") == "no"
            and "iol_mcp_oauth_bootstrap.json" not in service.get("Conditions", "")
            and match is not None and match[1].strip() == launcher_command(account, unit))


def working_directory_effective(service, unit):
    return unit != IOL_HEALTH or service.get("WorkingDirectory") == str(PRODUCT_ROOT)


def verified_postclose_service(account, *, configuration=False):
    service = properties(POSTCLOSE, SERVICE_KEYS)
    fragment = UNIT_ROOT / POSTCLOSE
    checked_path(fragment, 0)
    matches = re.findall(r"argv\[\]=([^;]+);", service.get("ExecStart", ""))
    command = matches[0].strip() if len(matches) == 1 else None
    direct = launcher_command(account, POSTCLOSE)
    # SchedulerPlan.fragment preserves the original User. Root-owned units
    # use this exact runuser command; account-owned units use the direct one.
    wrapped = f"/usr/sbin/runuser -u {account.pw_name} -- " + direct
    primary_groups = {"", str(account.pw_gid)}
    try:
        primary_groups.add(grp.getgrgid(account.pw_gid).gr_name)
    except KeyError:
        pass
    direct_identity = service.get("User") == account.pw_name and service.get("Group") in primary_groups
    root_identity = service.get("User") in {"", "root"} and service.get("Group") in {"", "root", "0"}
    checks = {"loaded": service.get("LoadState") == "loaded",
              "fragment_path": service.get("FragmentPath") == str(fragment),
              "working_directory": service.get("WorkingDirectory") == str(PRODUCT_ROOT),
              "daemon_reloaded": service.get("NeedDaemonReload") == "no",
              "single_execstart": len(matches) == 1,
              "direct_identity": direct_identity, "direct_command": command == direct,
              "root_wrapper_identity": root_identity, "root_wrapper_command": command == wrapped,
              "canonical_execution_profile": (direct_identity and command == direct) or (root_identity and command == wrapped)}
    if not all(checks[key] for key in ("loaded", "fragment_path", "working_directory", "daemon_reloaded",
                                     "single_execstart", "canonical_execution_profile")):
        raise UnitVerificationError("IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED", checks)
    dropin_hashes = []
    for item in service.get("DropInPaths", "").split():
        dropin = Path(item)
        require(dropin.parent == UNIT_ROOT / (POSTCLOSE + ".d"), "IOL_POSTCLOSE_SERVICE_DROPIN_UNREVIEWED")
        checked_path(dropin, 0)
        require(dropin.stat().st_size <= 65536, "IOL_POSTCLOSE_SERVICE_DROPIN_READ_BUDGET")
        raw = dropin.read_bytes()
        try:
            lines = raw.decode().splitlines()
        except UnicodeError:
            raise ValueError("IOL_POSTCLOSE_SERVICE_DROPIN_ENCODING") from None
        # Same preserved-drop-in contract as SchedulerPlan: no executable
        # override and no dependency on the retired rootful Docker service.
        checks = {"no_execstart_override": not any(line.strip().startswith("ExecStart=") for line in lines),
                  "no_rootful_docker_dependency": not any(
                      line.split("=", 1)[0].strip() in {"After", "Wants", "Requires", "BindsTo", "PartOf"}
                      and set(line.split("=", 1)[1].split()) & {"docker.service", "docker.socket"}
                      for line in lines if "=" in line)}
        if not all(checks.values()):
            raise UnitVerificationError("IOL_POSTCLOSE_SERVICE_DROPIN_UNREVIEWED", checks)
        if dropin.name == POSTCLOSE_BUDGET_OVERRIDE:
            require(raw == POSTCLOSE_BUDGET_CONTENT, "IOL_POSTCLOSE_BUDGET_OVERRIDE_DRIFT")
        else:
            # Preserve the *legacy* service seal across the sole reviewed
            # budget override. Do not permit any later overriding timeout.
            require(dropin.name < POSTCLOSE_BUDGET_OVERRIDE or
                    not any(line.strip().split("=", 1)[0].strip() in {"TimeoutStartSec", "TimeoutSec"}
                            for line in lines if "=" in line),
                    "IOL_POSTCLOSE_BUDGET_CONFLICT")
            dropin_hashes.append((str(dropin), sha256(raw).hexdigest()))
    if configuration:
        require(fragment.stat().st_size <= 65536, "IOL_POSTCLOSE_SERVICE_FRAGMENT_READ_BUDGET")
        raw = fragment.read_bytes()
        require(len(raw) <= 65536, "IOL_POSTCLOSE_SERVICE_FRAGMENT_READ_BUDGET")
        profile = "DIRECT_ACCOUNT" if direct_identity and command == direct else "ROOT_RUNUSER"
        # systemctl ExecStart also contains PID/time/result fields. Only the
        # validated argv and persistent configuration belong in this seal.
        stable = {key: service.get(key) for key in ("FragmentPath", "User", "Group", "WorkingDirectory")}
        stable.update(command_sha256=sha256(command.encode()).hexdigest(), execution_profile=profile,
                      fragment_sha256=sha256(raw).hexdigest(), dropin_sha256=dropin_hashes)
        fingerprint = sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return {"execution_profile": profile, "sha256": fingerprint}
    return service


def postclose_budget_plan(service):
    directory = UNIT_ROOT / (POSTCLOSE + ".d")
    path = directory / POSTCLOSE_BUDGET_OVERRIDE
    if directory.exists() or directory.is_symlink():
        checked_path(directory, 0, directory=True)
    present = path.exists() or path.is_symlink()
    if present:
        checked_path(path, 0)
        require(path.read_bytes() == POSTCLOSE_BUDGET_CONTENT, "IOL_POSTCLOSE_BUDGET_OVERRIDE_DRIFT")
    effective = (present and str(path) in service.get("DropInPaths", "").split()
                 and service.get("NeedDaemonReload") == "no"
                 and service.get("TimeoutStartUSec") in {"7min", "420s", "7min 0s"})
    if not effective:
        require(service.get("ActiveState") in {"inactive", "failed"}, "IOL_POSTCLOSE_SERVICE_BUSY")
    return path, not effective


def postclose_calendar_effective(state):
    values = re.findall(r"OnCalendar=([^;}\n]+)", state.get("TimersCalendar", ""))
    return {value.strip() for value in values} == POSTCLOSE_CALENDARS


def postclose_timer_plan(state):
    fragment = UNIT_ROOT / POSTCLOSE_TIMER
    require(state.get("FragmentPath") == str(fragment), "IOL_POSTCLOSE_TIMER_FRAGMENT_UNVERIFIED")
    checked_path(fragment, 0)
    directory = UNIT_ROOT / (POSTCLOSE_TIMER + ".d")
    path = directory / OVERRIDE
    if directory.exists() or directory.is_symlink():
        checked_path(directory, 0, directory=True)
    for item in state.get("DropInPaths", "").split():
        require(Path(item) == path, "IOL_POSTCLOSE_TIMER_DROPIN_UNREVIEWED")
        checked_path(Path(item), 0)
    exists = path.exists() or path.is_symlink()
    if exists:
        checked_path(path, 0)
        require(path.read_bytes() == POSTCLOSE_TIMER_CONTENT, "IOL_POSTCLOSE_TIMER_OVERRIDE_DRIFT")
    effective = (exists and str(path) in state.get("DropInPaths", "").split()
                 and state.get("NeedDaemonReload") == "no" and postclose_calendar_effective(state))
    return path, not effective


def timer_declarations(raw, bases):
    """Keep the configured base/value; systemctl's next_elapse is runtime."""
    require(isinstance(raw, str), "IOL_TIMER_DECLARATION_UNVERIFIED")
    if not raw.strip():
        return []
    pattern = re.compile(r"\{\s*([A-Za-z][A-Za-z0-9]*)\s*=\s*([^;{}]+?)\s*;\s*next_elapse\s*=\s*[^;{}]*\}")
    declarations, offset = [], 0
    for match in pattern.finditer(raw):
        require(not raw[offset:match.start()].strip() and match[1] in bases, "IOL_TIMER_DECLARATION_UNVERIFIED")
        declarations.append((match[1], " ".join(match[2].split())))
        offset = match.end()
    require(declarations and not raw[offset:].strip(), "IOL_TIMER_DECLARATION_UNVERIFIED")
    return sorted(declarations)


def timer_configuration(timer, state):
    """Seal the existing IOL timer without changing or restarting it."""
    fragment = UNIT_ROOT / timer
    require(state.get("FragmentPath") == str(fragment), "IOL_TIMER_FRAGMENT_UNVERIFIED")
    paths = [fragment]
    for item in state.get("DropInPaths", "").split():
        path = Path(item)
        require(path.parent == UNIT_ROOT / (timer + ".d"), "IOL_TIMER_DROPIN_UNREVIEWED")
        paths.append(path)
    hashes = []
    for path in paths:
        checked_path(path, 0)
        require(path.stat().st_size <= 65536, "IOL_TIMER_CONFIG_READ_BUDGET")
        raw = path.read_bytes()
        require(len(raw) <= 65536, "IOL_TIMER_CONFIG_READ_BUDGET")
        hashes.append((str(path), sha256(raw).hexdigest()))
    stable = {key: state.get(key) for key in ("LoadState", "ActiveState", "UnitFileState", "Triggers",
        "AccuracyUSec", "Persistent", "FragmentPath", "NeedDaemonReload")}
    # systemctl omits an empty timer vector, including with --all. A present
    # malformed value still fails validation; only absence means no rules.
    stable.update(calendar=timer_declarations(state.get("TimersCalendar", ""), {"OnCalendar"}),
                  monotonic=timer_declarations(state.get("TimersMonotonic", ""),
                    {"OnActiveUSec", "OnBootUSec", "OnStartupUSec", "OnUnitActiveUSec", "OnUnitInactiveUSec"}),
                  file_sha256=hashes)
    return sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def publish(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".porota-iol-rest-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def reconcile(account, *, install):
    require(account.pw_uid > 0 and account.pw_gid > 0 and re.fullmatch(r"[a-z_][a-z0-9_-]*", account.pw_name)
            and re.fullmatch(r"/[a-zA-Z0-9_/.-]+", account.pw_dir) and ".." not in Path(account.pw_dir).parts,
            "IOL_UNIT_ACCOUNT_INVALID")
    state = Path(account.pw_dir) / ".local/state/porota-rc6"
    checked_path(state, account.pw_uid, directory=True)
    checked_path(state / "scheduler-dispatch.py", account.pw_uid)
    checked_path(UNIT_ROOT, 0, directory=True)
    checked_path(PRODUCT_ROOT, account.pw_uid, directory=True)
    plans, timers, timer_seals = {}, {}, {}
    timer_plan = None
    for unit, (legacy_command, legacy_overrides) in LEGACY.items():
        timer = unit.removesuffix(".service") + ".timer"
        timer_state = properties(timer, TIMER_KEYS)
        require(timer_state.get("LoadState") == "loaded" and timer_state.get("Triggers") == unit,
                "IOL_TIMER_IDENTITY_UNVERIFIED")
        timers[timer] = timer_state
        timer_seals[timer] = timer_configuration(timer, timer_state)
        service = properties(unit, SERVICE_KEYS)
        fragment = UNIT_ROOT / unit
        require(service.get("LoadState") == "loaded" and service.get("FragmentPath") == str(fragment),
                "IOL_UNIT_IDENTITY_UNVERIFIED")
        checked_path(fragment, 0)
        directory = UNIT_ROOT / (unit + ".d")
        path = directory / OVERRIDE
        if directory.exists() or directory.is_symlink():
            checked_path(directory, 0, directory=True)
        for entry in service.get("DropInPaths", "").split():
            dropin = Path(entry)
            require(dropin.parent == directory and dropin.name in legacy_overrides | {OVERRIDE}, "IOL_UNIT_DROPIN_UNREVIEWED")
            checked_path(dropin, 0)
        content = definition(account, unit)
        present = path.exists() or path.is_symlink()
        installed_content = None
        if present:
            checked_path(path, 0)
            installed_content = path.read_bytes()
            # Only replace the exact legacy drop-in published by the installer.
            require(installed_content in {content, definition(account, unit, pin_directory=False)},
                    "IOL_UNIT_OVERRIDE_DRIFT")
        already_effective = effective(service, account, unit, path)
        if not already_effective:
            require(service.get("User") in ("", "root") and legacy_command in service.get("ExecStart", ""),
                    "IOL_LEGACY_UNIT_UNREVIEWED")
        change = not already_effective or installed_content != content or not working_directory_effective(service, unit)
        if change:
            plans[unit] = (path, content)
    postclose_service = verified_postclose_service(account, configuration=True)
    budget_path, budget_changed = postclose_budget_plan(verified_postclose_service(account))
    timer_state = properties(POSTCLOSE_TIMER, TIMER_KEYS)
    require(timer_state.get("LoadState") == "loaded" and timer_state.get("Triggers") == POSTCLOSE,
            "IOL_TIMER_IDENTITY_UNVERIFIED")
    timers[POSTCLOSE_TIMER] = timer_state
    timer_path, timer_changed = postclose_timer_plan(timer_state)
    if timer_changed:
        timer_plan = timer_path
    if install and (plans or timer_plan or budget_changed):
        if plans:
            systemctl("stop", *plans)
        for path, content in plans.values():
            path.parent.mkdir(mode=0o755, exist_ok=True)
            checked_path(path.parent, 0, directory=True)
            publish(path, content)
        if timer_plan:
            timer_plan.parent.mkdir(mode=0o755, exist_ok=True)
            checked_path(timer_plan.parent, 0, directory=True)
            publish(timer_plan, POSTCLOSE_TIMER_CONTENT)
        if budget_changed:
            budget_path.parent.mkdir(mode=0o755, exist_ok=True)
            checked_path(budget_path.parent, 0, directory=True)
            checked_path(UNIT_ROOT / POSTCLOSE, 0)
            require(properties(POSTCLOSE, SERVICE_KEYS).get("ActiveState") in {"inactive", "failed"},
                    "IOL_POSTCLOSE_SERVICE_BUSY")
            publish(budget_path, POSTCLOSE_BUDGET_CONTENT)
        systemctl("daemon-reload")
        if timer_plan and timers[POSTCLOSE_TIMER].get("ActiveState") == "active":
            systemctl("restart", POSTCLOSE_TIMER)
    if install:
        for unit in LEGACY:
            service = properties(unit, SERVICE_KEYS)
            path = UNIT_ROOT / (unit + ".d") / OVERRIDE
            require(effective(service, account, unit, path) and working_directory_effective(service, unit),
                    "IOL_REST_UNIT_NOT_EFFECTIVE")
        for timer, state in timers.items():
            current = properties(timer, TIMER_KEYS)
            if timer == POSTCLOSE_TIMER:
                path = UNIT_ROOT / (timer + ".d") / OVERRIDE
                require(postclose_calendar_effective(current) and str(path) in current.get("DropInPaths", "").split()
                        and current.get("NeedDaemonReload") == "no", "IOL_POSTCLOSE_TIMER_NOT_EFFECTIVE")
                retained = ("LoadState", "ActiveState", "UnitFileState", "Triggers", "TimersMonotonic", "AccuracyUSec", "Persistent", "FragmentPath")
                require(all(current.get(key) == state.get(key) for key in retained), "IOL_TIMER_STATE_CHANGED")
    for timer, seal in timer_seals.items():
        if timer_configuration(timer, properties(timer, TIMER_KEYS)) != seal:
            raise UnitVerificationError("IOL_TIMER_STATE_CHANGED", {"same_timer_config": False})
    if verified_postclose_service(account, configuration=True) != postclose_service:
        raise UnitVerificationError("IOL_POSTCLOSE_SERVICE_CHANGED", {"same_service_config": False})
    if install:
        _, still_pending = postclose_budget_plan(verified_postclose_service(account))
        require(not still_pending, "IOL_POSTCLOSE_BUDGET_NOT_EFFECTIVE")
    return {"state": "EFFECTIVE" if install else "PREFLIGHT_OK", "source": "IOL_REST",
            "services": {unit: {"configured": install, "uid": account.pw_uid} for unit in LEGACY},
            "timers": {unit: state.get("ActiveState") for unit, state in timers.items()},
            "iol_timer_configuration": {unit: {"sha256": seal, "same_timer_config": True}
                                        for unit, seal in timer_seals.items()},
            "postclose_timer": {"unit": POSTCLOSE_TIMER, "configured": install,
                "calendar": sorted(POSTCLOSE_CALENDARS), "effective": install,
                "active_state": timers[POSTCLOSE_TIMER].get("ActiveState"),
                "execution_profile": postclose_service["execution_profile"],
                "same_service_config": not (install and budget_changed),
                "same_legacy_service_config": True,
                "service_changed": bool(install and budget_changed),
                "postclose_budget_seconds": POSTCLOSE_BUDGET_SECONDS,
                "postclose_budget_effective": bool(install or not budget_changed)}}


def _collector_deploy_paths(account, stage, source_sha, source_tree, attempt, pause_sha256):
    """Root only verifies exact coordinates; staged code always runs as SSH UID."""
    require(account.pw_uid > 0 and account.pw_gid > 0 and
            re.fullmatch(r"[a-z_][a-z0-9_-]*", account.pw_name) and
            re.fullmatch(r"/[a-zA-Z0-9_/.-]+", account.pw_dir) and
            ".." not in Path(account.pw_dir).parts, "IOL_COLLECTOR_ACCOUNT_INVALID")
    require(re.fullmatch(r"[0-9a-f]{40}", source_sha) and
            re.fullmatch(r"[0-9a-f]{40}", source_tree) and
            re.fullmatch(r"[1-9][0-9]{0,15}-[1-9][0-9]{0,5}", attempt) and
            re.fullmatch(r"[0-9a-f]{64}", pause_sha256), "IOL_COLLECTOR_DEPLOY_COORDINATES")
    state = Path(account.pw_dir) / ".local/state/porota-rc6"
    stage = Path(stage)
    require(stage.parent == state and re.fullmatch(r"stage\.[A-Za-z0-9_-]+", stage.name),
            "IOL_COLLECTOR_STAGE_INVALID")
    for directory in (state, stage, stage / "source", stage / "source/scripts", stage / "release"):
        checked_path(directory, account.pw_uid, directory=True)
    require(stat.S_IMODE(stage.stat().st_mode) == 0o700, "IOL_COLLECTOR_STAGE_INVALID")
    for path in (stage / "source/scripts/porota_rootless_host.py",
                 stage / "source/scripts/rc6_operator_paper_rearm.py",
                 stage / "release/release.json"):
        checked_path(path, account.pw_uid)
    return stage


def _collector_nonroot_python(account):
    return ["/usr/sbin/runuser", "-u", account.pw_name, "--", "/usr/bin/env", "-i",
            f"HOME={account.pw_dir}", f"USER={account.pw_name}", f"LOGNAME={account.pw_name}",
            "PATH=/usr/bin:/bin:/usr/sbin:/sbin", "POROTA_RUNTIME_BACKEND=ROOTLESS",
            "PYTHONDONTWRITEBYTECODE=1", "/usr/bin/python3", "-B"]


COLLECTOR_PAUSE_PROBE = """import os,sys
from datetime import datetime,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0,sys.argv[1])
from scripts.porota_rootless_host import decode,read_regular
from scripts.rc6_operator_paper_rearm import trusted_operator_pause
release=decode(read_regular(Path(sys.argv[2]),2*1024*1024))
now=datetime.now(timezone.utc)
pause=trusted_operator_pause(now=now,context='host')
sys.exit(0 if os.getuid()==os.geteuid()>0 and release.get('source_sha')==sys.argv[3]
         and release.get('source_tree')==sys.argv[4] and pause
         and pause.get('receipt_sha256')==sys.argv[5]
         and datetime.fromisoformat(pause['issued_at_ar']).astimezone(ZoneInfo('America/Argentina/Buenos_Aires')).date()
         == now.astimezone(ZoneInfo('America/Argentina/Buenos_Aires')).date() else 1)
"""


def _collector_pause_verified(account, stage, source_sha, source_tree, pause_sha256):
    # Never import staged code with root privileges or return private intent.
    command = [*_collector_nonroot_python(account), "-I", "-c", COLLECTOR_PAUSE_PROBE,
               str(stage / "source"), str(stage / "release/release.json"),
               source_sha, source_tree, pause_sha256]
    proc = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          check=False, timeout=15)
    require(proc.returncode == 0, "IOL_COLLECTOR_PAUSE_UNVERIFIED")


def _collector_timer_state():
    state = properties(IOL_COLLECTOR_TIMER, TIMER_KEYS)
    require(state.get("LoadState") == "loaded" and state.get("Triggers") == IOL_COLLECTOR and
            state.get("NeedDaemonReload") == "no" and
            state.get("ActiveState") in {"active", "inactive"} and
            state.get("UnitFileState") in {"enabled", "disabled", "enabled-runtime"},
            "IOL_COLLECTOR_TIMER_UNVERIFIED")
    return state


_COLLECTOR_SERVICE_PROPERTIES = SERVICE_KEYS + (
    ",MainPID,ControlPID,PartOf,BindsTo,Requires,Requisite,BoundBy,RequiredBy,"
    "StopWhenUnneeded,PropagatesStopTo,StopPropagatedFrom")


def _collector_service_state(account):
    service = properties(IOL_COLLECTOR, _COLLECTOR_SERVICE_PROPERTIES)
    fragment = UNIT_ROOT / IOL_COLLECTOR
    override = UNIT_ROOT / (IOL_COLLECTOR + ".d") / OVERRIDE
    checked_path(fragment, 0)
    checked_path(override, 0)
    require(service.get("LoadState") == "loaded" and service.get("FragmentPath") == str(fragment)
            and service.get("DropInPaths", "").split() == [str(override)]
            and override.read_bytes() == definition(account, IOL_COLLECTOR)
            and effective(service, account, IOL_COLLECTOR, override)
            and service.get("WorkingDirectory") == str(PRODUCT_ROOT)
            and service.get("TimeoutStartUSec") in {"3min 30s", "3min 30sec", "210s"}
            and service.get("StopWhenUnneeded") == "no"
            and all(IOL_COLLECTOR_TIMER not in service.get(key, "").split()
                    for key in ("PartOf", "BindsTo", "Requires", "Requisite", "StopPropagatedFrom")),
            "IOL_COLLECTOR_SERVICE_UNVERIFIED")
    return service


def _collector_timer_seal(state, original_active):
    # ActiveState is intentionally changed only while the canonical child runs.
    return timer_configuration(IOL_COLLECTOR_TIMER, dict(state, ActiveState=original_active))


def _collector_child_receipt(raw):
    require(type(raw) is bytes and 0 < len(raw) <= 131072, "IOL_COLLECTOR_CHILD_RECEIPT")
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, "IOL_COLLECTOR_CHILD_RECEIPT")
            value[key] = item
        return value
    def invalid(_):
        raise ValueError("IOL_COLLECTOR_CHILD_RECEIPT")
    result = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    require(type(result) is dict and "collector_drain" not in result,
            "IOL_COLLECTOR_CHILD_RECEIPT")
    return result


class CollectorWrapperInterrupted(BaseException):
    """Transport signals still pass through the timer-restoration finally."""


def _collector_interrupt(_signal, _frame):
    raise CollectorWrapperInterrupted()


def deploy_drained(account, stage, source_sha, source_tree, attempt, pause_sha256, *,
                   clock=time.monotonic, sleep=time.sleep):
    """One-shot, no new units: drain the legacy launcher before rootless EX.

    This wrapper is only reached by the owner-authorized canonical promotion.
    An inactive timer remains inactive, an active one is started again even
    after a failed child. No stop of the running collector and no mask/disable.
    """
    stage = _collector_deploy_paths(account, stage, source_sha, source_tree, attempt, pause_sha256)
    deadline = clock() + COLLECTOR_WRAPPER_SECONDS
    _collector_pause_verified(account, stage, source_sha, source_tree, pause_sha256)
    before = _collector_timer_state()
    # A hard process/host interruption cannot execute finally. A previously
    # enabled timer unexpectedly inactive may be an unfinished maintenance
    # drain. Never legitimize it as the new baseline on a blind retry.
    require(before["ActiveState"] != "inactive" or before["UnitFileState"] == "disabled",
            "IOL_COLLECTOR_TIMER_INITIAL_STATE_UNVERIFIED")
    _collector_service_state(account)
    original_active = before["ActiveState"]
    seal = _collector_timer_seal(before, original_active)
    receipt = {"state": "BLOQUEADO", "unit": IOL_COLLECTOR_TIMER,
               "timer_active_before": original_active, "timer_active_after": None,
               "timer_config_sha256": seal, "service_drained": False,
               "service_force_stopped": False, "timer_enabled_before": before["UnitFileState"],
               "timer_enabled_after": None}
    result = {}
    code = 1
    # Even a command that exits nonzero could have changed timer state.
    stop_requested = False
    try:
        if original_active == "active":
            stop_requested = True
            systemctl("stop", IOL_COLLECTOR_TIMER)
        suspended = _collector_timer_state()
        require(suspended.get("ActiveState") == "inactive"
                and _collector_timer_seal(suspended, original_active) == seal,
                "IOL_COLLECTOR_TIMER_DRAIN_UNVERIFIED")
        stop_at = clock() + COLLECTOR_DRAIN_SECONDS
        while True:
            service = _collector_service_state(account)
            if (service.get("ActiveState") in {"inactive", "failed"}
                    and service.get("MainPID") == service.get("ControlPID") == "0"):
                receipt["service_drained"] = True
                break
            require(clock() < stop_at, "IOL_COLLECTOR_DRAIN_TIMEOUT")
            sleep(min(2., max(0., stop_at - clock())))
        _collector_pause_verified(account, stage, source_sha, source_tree, pause_sha256)
        drained = _collector_timer_state()
        require(drained.get("ActiveState") == "inactive"
                and _collector_timer_seal(drained, original_active) == seal,
                "IOL_COLLECTOR_TIMER_DRAIN_UNVERIFIED")
        budget = min(COLLECTOR_DEPLOY_SECONDS,
                     deadline - clock() - COLLECTOR_RESTORE_RESERVE_SECONDS)
        require(budget > 0, "IOL_COLLECTOR_DEPLOY_BUDGET")
        command = [*_collector_nonroot_python(account),
                   str(stage / "source/scripts/porota_rootless_host.py"), "deploy",
                   "--root", str(PRODUCT_ROOT), "--release-dir", str(stage / "release"),
                   "--source-sha", source_sha, "--source-tree", source_tree, "--attempt", attempt,
                   "--shadow-maintenance-pause-sha256", pause_sha256]
        try:
            child = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   check=False, timeout=budget)
        except subprocess.TimeoutExpired:
            # Existing Actions transport handling preserves staging on 255.
            # A timed-out rootless process is not proven stopped.
            result = {"state": "NO_VERIFICADO", "phase": "TRANSPORT",
                      "failure_signature": "IOL_COLLECTOR_CHILD_OUTCOME_UNKNOWN"}
            code = 255
        else:
            result = _collector_child_receipt(child.stdout)
            code = child.returncode if child.returncode >= 0 else 255
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        reason = str(exc)
        result = {"state": "BLOQUEADO", "phase": "COLLECTOR_DRAIN",
                  "failure_signature": reason if re.fullmatch(r"IOL_[A-Z_]+", reason)
                  else "IOL_COLLECTOR_DRAIN_UNVERIFIED"}
    except CollectorWrapperInterrupted:
        result = {"state": "NO_VERIFICADO", "phase": "TRANSPORT",
                  "failure_signature": "IOL_COLLECTOR_CHILD_OUTCOME_UNKNOWN"}
        code = 255
    finally:
        try:
            now = _collector_timer_state()
            require(_collector_timer_seal(now, original_active) == seal,
                    "IOL_COLLECTOR_TIMER_CONFIG_CHANGED")
            if stop_requested and now["ActiveState"] == "inactive":
                systemctl("start", IOL_COLLECTOR_TIMER)
            after = _collector_timer_state()
            receipt.update(timer_active_after=after["ActiveState"], timer_enabled_after=after["UnitFileState"])
            require(after["ActiveState"] == original_active
                    and timer_configuration(IOL_COLLECTOR_TIMER, after) == seal,
                    "IOL_COLLECTOR_TIMER_RESTORE_UNVERIFIED")
            receipt["state"] = "RESTORED"
        except (ValueError, OSError, subprocess.SubprocessError):
            # No forced restoration on unknown external config. Preserve the
            # child proof (if any), mark restoration failure independently.
            receipt["state"] = "BLOQUEADO"
            result["failure_signature"] = "IOL_COLLECTOR_TIMER_RESTORE_UNVERIFIED"
            if code != 255:
                code = 1
    result["collector_drain"] = receipt
    return result, code


def main():
    try:
        require(os.geteuid() == 0 and len(sys.argv) >= 2,
                "IOL_UNIT_MODE_DENIED")
        if sys.argv[1] == "deploy-drained":
            require(len(sys.argv) == 7, "IOL_UNIT_MODE_DENIED")
            previous = {number: signal.signal(number, _collector_interrupt)
                        for number in (signal.SIGHUP, signal.SIGTERM)}
            try:
                result, code = deploy_drained(pwd.getpwuid(int(os.environ["SUDO_UID"])), *sys.argv[2:])
            finally:
                for number, handler in previous.items():
                    signal.signal(number, handler)
            raw = json.dumps(result, sort_keys=True, allow_nan=False)
            require(len(raw.encode()) + 1 <= 131072, "IOL_COLLECTOR_CHILD_RECEIPT")
            print(raw)
            return code
        require(len(sys.argv) == 2 and sys.argv[1] in {"preflight", "install"}, "IOL_UNIT_MODE_DENIED")
        result = reconcile(pwd.getpwuid(int(os.environ["SUDO_UID"])), install=sys.argv[1] == "install")
    except (ValueError, OSError, subprocess.SubprocessError, KeyError) as exc:
        reason = str(exc)
        result = {"state": "BLOQUEADO", "reason": reason if re.fullmatch(r"IOL_[A-Z_]+", reason)
                  else "IOL_UNIT_INSPECTION_FAILED"}
        if isinstance(exc, UnitVerificationError):
            result["checks"] = exc.checks
        print(json.dumps(result))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
