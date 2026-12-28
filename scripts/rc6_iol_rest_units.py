#!/usr/bin/env python3
"""Deploy V2 installation of reviewed IOL and existing postclose drop-ins."""
from __future__ import annotations

import json
import fcntl
import grp
from hashlib import sha256
import os
from pathlib import Path
import pwd
import re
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
IOL_COLLECTOR = "porota-iol-observation-rc6.service"
IOL_COLLECTOR_TIMER = IOL_COLLECTOR.removesuffix(".service") + ".timer"
HISTORICAL_COLLECTOR = "porota-iol-shadow-collector-rc6.service"
HISTORICAL_TIMER = HISTORICAL_COLLECTOR.removesuffix(".service") + ".timer"
HISTORICAL_FRAGMENT_SHA = "374dae599655608f7f32aa0b8b9108ba5fa5ef8e44446051a78476fbd353f118"
HISTORICAL_TIMER_SHA = "e7c3189be9036e4a20abc76c71e4d20d76356d9990ea12511e99b281747ae5d4"
COLLECTOR_DRAIN_SECONDS = 225
MIGRATION_ARCHIVE = ".porota-retired-iol-collector-v1"
MIGRATION_LOCK = ".porota-iol-collector-transition.lock"
COLLECTOR_FRAGMENT = b'[Unit]\nDescription=Porota RC6 phase-gated factual IOL/public observations\nWants=network-online.target\nAfter=network-online.target\n\n[Service]\nType=oneshot\nWorkingDirectory=/opt/porota-trading\nExecStart=/usr/bin/python3 /opt/porota-trading/scripts/rc6_source_cycle_dispatch.py\nTimeoutStartSec=210s\nNoNewPrivileges=true\nPrivateTmp=true\n'
COLLECTOR_TIMER_FRAGMENT = b'[Unit]\nDescription=Porota RC6 IOL/public 1m with bounded universe evidence TTL\n\n[Timer]\nOnCalendar=Mon..Fri *-*-* 10:30..59:00 America/Argentina/Buenos_Aires\nOnCalendar=Mon..Fri *-*-* 11..16:*:00 America/Argentina/Buenos_Aires\n# From COM19024 effective 02-Nov-2026, the dispatcher may read only exact\n# PPI_FIELD/BYMA/T+1 equity/CEDEAR/regular-option references after 17:00.\n# Before that date, on holidays or without verified identity it exits NOT_DUE;\n# this does not widen PAPER admission or start OAuth reauthorization.\nOnCalendar=Mon..Fri *-*-* 17:*:00 America/Argentina/Buenos_Aires\nAccuracySec=5s\nPersistent=false\nUnit=porota-iol-observation-rc6.service\n\n[Install]\nWantedBy=timers.target\n'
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


_COLLECTOR_SERVICE_PROPERTIES = SERVICE_KEYS + (
    ",MainPID,ControlPID,PartOf,BindsTo,Requires,Requisite,StopWhenUnneeded,StopPropagatedFrom")


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_unit(path, expected=None):
    checked_path(path, 0)
    require(path.stat().st_size <= 65536, "IOL_COLLECTOR_CONFIG_BUDGET")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536 and (expected is None or raw == expected), "IOL_COLLECTOR_CONFIG_DRIFT")
    return raw


def _old_paths():
    return {"service": UNIT_ROOT / HISTORICAL_COLLECTOR,
            "timer": UNIT_ROOT / HISTORICAL_TIMER,
            "override": UNIT_ROOT / (HISTORICAL_COLLECTOR + ".d") / OVERRIDE}


def _absent_new():
    for unit in (IOL_COLLECTOR, IOL_COLLECTOR_TIMER):
        path = UNIT_ROOT / unit
        require(not path.exists() and not path.is_symlink() and
                not (UNIT_ROOT / (unit + ".d")).exists() and not (UNIT_ROOT / (unit + ".d")).is_symlink(),
                "IOL_COLLECTOR_REPLACEMENT_ALREADY_PRESENT")
        state = properties(unit, TIMER_KEYS if unit.endswith(".timer") else _COLLECTOR_SERVICE_PROPERTIES)
        require(state.get("LoadState") == "not-found" and state.get("ActiveState") == "inactive",
                "IOL_COLLECTOR_REPLACEMENT_ALREADY_PRESENT")


def _historical_service(account):
    service = properties(HISTORICAL_COLLECTOR, _COLLECTOR_SERVICE_PROPERTIES)
    paths = _old_paths()
    require(service.get("LoadState") == "loaded" and service.get("FragmentPath") == str(paths["service"])
            and service.get("DropInPaths", "").split() == [str(paths["override"])]
            and _read_unit(paths["override"]) == definition(account, HISTORICAL_COLLECTOR)
            and effective(service, account, HISTORICAL_COLLECTOR, paths["override"])
            and service.get("WorkingDirectory") == str(PRODUCT_ROOT)
            and service.get("TimeoutStartUSec") in {"3min 30s", "3min 30sec", "210s"}
            and service.get("StopWhenUnneeded") == "no"
            and all(HISTORICAL_TIMER not in service.get(key, "").split()
                    for key in ("PartOf", "BindsTo", "Requires", "Requisite", "StopPropagatedFrom")),
            "IOL_COLLECTOR_HISTORICAL_SERVICE_UNVERIFIED")
    return service


def _historical_timer():
    state = properties(HISTORICAL_TIMER, TIMER_KEYS)
    require(state.get("LoadState") == "loaded" and state.get("Triggers") == HISTORICAL_COLLECTOR and
            state.get("FragmentPath") == str(_old_paths()["timer"]) and not state.get("DropInPaths") and
            state.get("NeedDaemonReload") == "no" and state.get("ActiveState") in {"active", "inactive"} and
            state.get("UnitFileState") in {"enabled", "disabled", "enabled-runtime"},
            "IOL_COLLECTOR_HISTORICAL_TIMER_UNVERIFIED")
    return state


def _historical_bytes(account):
    data = {key: _read_unit(path) for key, path in _old_paths().items()}
    require(sha256(data["service"]).hexdigest() == HISTORICAL_FRAGMENT_SHA and
            sha256(data["timer"]).hexdigest() == HISTORICAL_TIMER_SHA and
            data["override"] == definition(account, HISTORICAL_COLLECTOR),
            "IOL_COLLECTOR_HISTORICAL_BYTES_UNVERIFIED")
    return data


def _intent(account):
    raw = _historical_bytes(account)
    _absent_new()
    timer = _historical_timer()
    _historical_service(account)
    # User authorized a live factual successor, not silently enabling an
    # unexpectedly disabled historical timer.
    require(timer["ActiveState"] == "active" and timer["UnitFileState"] in {"enabled", "enabled-runtime"},
            "IOL_COLLECTOR_INITIAL_TIMER_UNVERIFIED")
    calendar = timer_declarations(timer.get("TimersCalendar", ""), {"OnCalendar"})
    require(len(calendar) == 3 and not timer.get("TimersMonotonic", "").strip(),
            "IOL_COLLECTOR_HISTORICAL_CALENDAR_UNVERIFIED")
    intent = {"schema": "porota.iol-observation-timer-transition.v1",
              "old_timer_state": timer["UnitFileState"], "calendar": [list(row) for row in calendar],
              "accuracy": timer.get("AccuracyUSec"), "persistent": timer.get("Persistent"),
              "hashes": {key: sha256(value).hexdigest() for key, value in raw.items()}}
    return intent, raw


def _archive(account, *, create=False):
    path = UNIT_ROOT / MIGRATION_ARCHIVE
    if not path.exists() and not path.is_symlink():
        intent, raw = _intent(account)
        if not create:
            return intent, None
        with tempfile.TemporaryDirectory(prefix=".porota-unit-custody-", dir=UNIT_ROOT) as temp:
            staging = Path(temp) / "archive"
            staging.mkdir(mode=0o700)
            for key, value in {**raw, "intent": json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()}.items():
                with (staging / key).open("xb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(value)
                    stream.flush()
                    os.fsync(stream.fileno())
            _sync_directory(staging)
            os.rename(staging, path)
            _sync_directory(UNIT_ROOT)
    checked_path(path, 0, directory=True)
    require(stat.S_IMODE(path.stat().st_mode) == 0o700 and
            set(child.name for child in path.iterdir()) == {"intent", "service", "timer", "override"},
            "IOL_COLLECTOR_ARCHIVE_UNVERIFIED")
    intent = json.loads(_read_unit(path / "intent"))
    raw = {key: _read_unit(path / key) for key in ("service", "timer", "override")}
    require(isinstance(intent, dict) and intent.get("schema") == "porota.iol-observation-timer-transition.v1" and
            intent.get("old_timer_state") in {"enabled", "enabled-runtime"} and
            isinstance(intent.get("calendar"), list) and len(intent["calendar"]) == 3 and
            intent.get("hashes") == {key: sha256(value).hexdigest() for key, value in raw.items()} and
            intent["hashes"]["service"] == HISTORICAL_FRAGMENT_SHA and
            intent["hashes"]["timer"] == HISTORICAL_TIMER_SHA and
            raw["override"] == definition(account, HISTORICAL_COLLECTOR),
            "IOL_COLLECTOR_ARCHIVE_UNVERIFIED")
    return intent, raw


def _is_mask(path):
    return path.is_symlink() and os.readlink(path) == "/dev/null" and path.lstat().st_uid == 0


def _old_fenced():
    paths = _old_paths()
    if not (_is_mask(paths["service"]) and _is_mask(paths["timer"])):
        return False
    require(not paths["override"].exists() and not paths["override"].is_symlink(),
            "IOL_COLLECTOR_OLD_OVERRIDE_PRESENT")
    timer = properties(HISTORICAL_TIMER, TIMER_KEYS)
    service = properties(HISTORICAL_COLLECTOR, _COLLECTOR_SERVICE_PROPERTIES)
    require(timer.get("LoadState") == service.get("LoadState") == "masked" and
            timer.get("UnitFileState") == "masked" and timer.get("ActiveState") == service.get("ActiveState") == "inactive" and
            service.get("MainPID") == service.get("ControlPID") == "0",
            "IOL_COLLECTOR_OLD_FENCE_UNVERIFIED")
    return True


def _publish_mask(path, data):
    if _is_mask(path):
        return
    _read_unit(path, data)
    with tempfile.TemporaryDirectory(prefix=".porota-unit-mask-", dir=UNIT_ROOT) as temp:
        mask = Path(temp) / "mask"
        mask.symlink_to("/dev/null")
        os.replace(mask, path)
    _sync_directory(UNIT_ROOT)


def _retire_old(account, raw, *, clock, sleep):
    paths = _old_paths()
    # Verify every surviving exact file before any mutation, including a
    # partially interrupted cutover. Unknown aliases never get replaced.
    for key in ("service", "timer"):
        if not _is_mask(paths[key]):
            _read_unit(paths[key], raw[key])
    if paths["override"].exists() or paths["override"].is_symlink():
        _read_unit(paths["override"], raw["override"])
    state = properties(HISTORICAL_TIMER, TIMER_KEYS)
    service = properties(HISTORICAL_COLLECTOR, _COLLECTOR_SERVICE_PROPERTIES)
    if not _is_mask(paths["timer"]) and not _is_mask(paths["service"]):
        before = _historical_timer()
        _historical_service(account)
        if before["ActiveState"] == "active":
            systemctl("stop", HISTORICAL_TIMER)
        inactive = _historical_timer()
        require(inactive["ActiveState"] == "inactive", "IOL_COLLECTOR_DRAIN_UNVERIFIED")
        deadline = clock() + COLLECTOR_DRAIN_SECONDS
        while True:
            service = _historical_service(account)
            if service.get("ActiveState") in {"inactive", "failed"} and service.get("MainPID") == service.get("ControlPID") == "0":
                break
            require(clock() < deadline, "IOL_COLLECTOR_DRAIN_TIMEOUT")
            sleep(min(2., max(0., deadline - clock())))
        if inactive["UnitFileState"] in {"enabled", "enabled-runtime"}:
            systemctl("disable", *(["--runtime"] if inactive["UnitFileState"] == "enabled-runtime" else []), HISTORICAL_TIMER)
        require(_historical_timer()["UnitFileState"] == "disabled", "IOL_COLLECTOR_DISABLE_UNVERIFIED")
    else:
        # We only publish a mask after a confirmed drain and disable. A
        # reappearing process or externally enabled timer must HOLD, never kill.
        require(state.get("ActiveState") == "inactive" and state.get("UnitFileState") in {"disabled", "masked"}
                and service.get("ActiveState") in {"inactive", "failed"}
                and service.get("MainPID") == service.get("ControlPID") == "0",
                "IOL_COLLECTOR_PARTIAL_FENCE_UNVERIFIED")
    # Failed oneshot state belongs to historical evidence; reset only the
    # systemd failure latch (journal retained), never run the service again.
    if service.get("ActiveState") == "failed":
        systemctl("reset-failed", HISTORICAL_COLLECTOR)
    _publish_mask(paths["timer"], raw["timer"])
    _publish_mask(paths["service"], raw["service"])
    if paths["override"].exists():
        _read_unit(paths["override"], raw["override"])
        paths["override"].unlink()
    if paths["override"].parent.exists():
        checked_path(paths["override"].parent, 0, directory=True)
        require(not list(paths["override"].parent.iterdir()), "IOL_COLLECTOR_OLD_DROPIN_UNREVIEWED")
        paths["override"].parent.rmdir()
    _sync_directory(UNIT_ROOT)
    systemctl("daemon-reload")
    require(_old_fenced(), "IOL_COLLECTOR_OLD_FENCE_UNVERIFIED")


def _new_config(account, *, create=False):
    folder = UNIT_ROOT / (IOL_COLLECTOR + ".d")
    expected = {UNIT_ROOT / IOL_COLLECTOR: COLLECTOR_FRAGMENT,
                UNIT_ROOT / IOL_COLLECTOR_TIMER: COLLECTOR_TIMER_FRAGMENT,
                folder / OVERRIDE: definition(account, IOL_COLLECTOR)}
    changed = False
    if create and any(not path.exists() for path in expected):
        state = properties(IOL_COLLECTOR_TIMER, TIMER_KEYS)
        require(state.get("ActiveState") == "inactive" and state.get("LoadState") in {"not-found", "loaded"}
                and state.get("UnitFileState", "") in {"", "disabled"},
                "IOL_COLLECTOR_REPLACEMENT_BEFORE_CONFIG")
    for path, raw in expected.items():
        if not path.exists() and not path.is_symlink():
            require(create, "IOL_COLLECTOR_REPLACEMENT_CONFIG_MISSING")
            path.parent.mkdir(mode=0o755, exist_ok=True)
            checked_path(path.parent, 0, directory=True)
            publish(path, raw)
            _sync_directory(path.parent)
            changed = True
        else:
            _read_unit(path, raw)
    require(set(child.name for child in folder.iterdir()) == {OVERRIDE},
            "IOL_COLLECTOR_REPLACEMENT_DROPIN_UNREVIEWED")
    require(not (UNIT_ROOT / (IOL_COLLECTOR_TIMER + ".d")).exists(), "IOL_COLLECTOR_REPLACEMENT_DROPIN_UNREVIEWED")
    # Retry an interruption after final file publication but before systemd
    # readback; only the already-verified exact files may be loaded.
    if create and not changed:
        for unit, keys in ((IOL_COLLECTOR, _COLLECTOR_SERVICE_PROPERTIES), (IOL_COLLECTOR_TIMER, TIMER_KEYS)):
            current = properties(unit, keys)
            changed |= current.get("LoadState") == "not-found" or current.get("NeedDaemonReload") == "yes"
    if changed:
        systemctl("daemon-reload")
    return expected


def _new_state(account, intent):
    service = properties(IOL_COLLECTOR, _COLLECTOR_SERVICE_PROPERTIES)
    timer = properties(IOL_COLLECTOR_TIMER, TIMER_KEYS)
    path = UNIT_ROOT / (IOL_COLLECTOR + ".d") / OVERRIDE
    require(service.get("LoadState") == "loaded" and service.get("FragmentPath") == str(UNIT_ROOT / IOL_COLLECTOR)
            and service.get("DropInPaths", "").split() == [str(path)] and effective(service, account, IOL_COLLECTOR, path)
            and service.get("WorkingDirectory") == str(PRODUCT_ROOT) and
            service.get("TimeoutStartUSec") in {"3min 30s", "3min 30sec", "210s"} and
            timer.get("LoadState") == "loaded" and timer.get("FragmentPath") == str(UNIT_ROOT / IOL_COLLECTOR_TIMER)
            and timer.get("Triggers") == IOL_COLLECTOR and not timer.get("DropInPaths") and
            timer.get("NeedDaemonReload") == "no" and
            [list(row) for row in timer_declarations(timer.get("TimersCalendar", ""), {"OnCalendar"})] == intent["calendar"] and
            not timer.get("TimersMonotonic", "").strip() and
            timer.get("AccuracyUSec") == intent["accuracy"] and timer.get("Persistent") == intent["persistent"] and
            timer.get("ActiveState") in {"active", "inactive"} and timer.get("UnitFileState") in {"disabled", intent["old_timer_state"]},
            "IOL_COLLECTOR_REPLACEMENT_UNVERIFIED")
    if timer["ActiveState"] != "active":
        require(service.get("ActiveState") in {"inactive", "failed"} and
                service.get("MainPID") == service.get("ControlPID") == "0",
                "IOL_COLLECTOR_UNSCHEDULED_SERVICE_RUNNING")
    return timer


def collector_transition(account, *, mode, clock=time.monotonic, sleep=time.sleep):
    require(mode in {"preflight", "retire", "install"}, "IOL_COLLECTOR_TRANSITION_MODE")
    require(account.pw_uid > 0 and account.pw_gid > 0 and re.fullmatch(r"[a-z_][a-z0-9_-]*", account.pw_name)
            and re.fullmatch(r"/[a-zA-Z0-9_/.-]+", account.pw_dir) and ".." not in Path(account.pw_dir).parts,
            "IOL_UNIT_ACCOUNT_INVALID")
    checked_path(UNIT_ROOT, 0, directory=True)
    if mode == "preflight":
        intent, raw = _archive(account)
        if raw is None:
            return {"state": "PLANNED", "timer_active": "active", "archive_sha256": None}
        # Validate every surviving historical and candidate byte before
        # calling the interruption a recoverable transition.
        for key, path in _old_paths().items():
            if key != "override" and _is_mask(path):
                continue
            if key == "override" and not path.exists() and not path.is_symlink():
                require(_is_mask(_old_paths()["service"]) and _is_mask(_old_paths()["timer"]),
                        "IOL_COLLECTOR_OLD_OVERRIDE_MISSING")
                continue
            _read_unit(path, raw[key])
        for path, content in ((UNIT_ROOT / IOL_COLLECTOR, COLLECTOR_FRAGMENT),
                              (UNIT_ROOT / IOL_COLLECTOR_TIMER, COLLECTOR_TIMER_FRAGMENT),
                              (UNIT_ROOT / (IOL_COLLECTOR + ".d") / OVERRIDE, definition(account, IOL_COLLECTOR))):
            if path.exists() or path.is_symlink():
                require(_is_mask(_old_paths()["service"]) and _is_mask(_old_paths()["timer"]),
                        "IOL_COLLECTOR_REPLACEMENT_BEFORE_FENCE")
                _read_unit(path, content)
        # An archive permits exact retries of partial stop/mask/publish.
        # Do not claim a fence from partial filesystem state.
        try:
            fenced = _old_fenced()
        except ValueError:
            fenced = False
        if fenced:
            paths = (UNIT_ROOT / IOL_COLLECTOR, UNIT_ROOT / IOL_COLLECTOR_TIMER,
                     UNIT_ROOT / (IOL_COLLECTOR + ".d") / OVERRIDE)
            if all(path.exists() for path in paths):
                _new_config(account)
                pending_reload = any(
                    (state := properties(unit, keys)).get("LoadState") == "not-found" or
                    state.get("NeedDaemonReload") == "yes"
                    for unit, keys in ((IOL_COLLECTOR, _COLLECTOR_SERVICE_PROPERTIES), (IOL_COLLECTOR_TIMER, TIMER_KEYS))
                )
                if pending_reload:
                    return {"state": "RESUME_REQUIRED", "timer_active": "NO_VERIFICADO",
                            "archive_sha256": sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest()}
                timer = _new_state(account, intent)
                return {"state": "FENCED", "timer_active": timer["ActiveState"],
                        "archive_sha256": sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest()}
        return {"state": "RESUME_REQUIRED", "timer_active": "NO_VERIFICADO",
                "archive_sha256": sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest()}
    lock = UNIT_ROOT / MIGRATION_LOCK
    fd = os.open(lock, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    try:
        checked_path(lock, 0)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        intent, raw = _archive(account, create=mode == "retire")
        require(raw is not None, "IOL_COLLECTOR_RETIREMENT_REQUIRED")
        if mode == "retire":
            try:
                fenced = _old_fenced()
            except ValueError:
                fenced = False
            if not fenced:
                _retire_old(account, raw, clock=clock, sleep=sleep)
            _new_config(account, create=True)
        require(_old_fenced(), "IOL_COLLECTOR_OLD_FENCE_UNVERIFIED")
        _new_config(account)
        timer = _new_state(account, intent)
        if mode == "install":
            if timer["UnitFileState"] == "disabled":
                systemctl("enable", *(["--runtime"] if intent["old_timer_state"] == "enabled-runtime" else []),
                          IOL_COLLECTOR_TIMER)
            timer = _new_state(account, intent)
            if timer["ActiveState"] == "inactive":
                systemctl("start", IOL_COLLECTOR_TIMER)
            timer = _new_state(account, intent)
            require(timer["ActiveState"] == "active" and timer["UnitFileState"] == intent["old_timer_state"],
                    "IOL_COLLECTOR_REPLACEMENT_NOT_EFFECTIVE")
        require(_old_fenced(), "IOL_COLLECTOR_OLD_FENCE_UNVERIFIED")
        return {"state": "EFFECTIVE" if mode == "install" else "FENCED",
                "timer": IOL_COLLECTOR_TIMER, "timer_active": timer["ActiveState"],
                "timer_enabled": timer["UnitFileState"], "old_masked": True,
                "service_force_stopped": False, "calendar_preserved": True,
                "archive_sha256": sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest()}
    finally:
        os.close(fd)


def reconcile(account, *, install):
    require(account.pw_uid > 0 and account.pw_gid > 0 and re.fullmatch(r"[a-z_][a-z0-9_-]*", account.pw_name)
            and re.fullmatch(r"/[a-zA-Z0-9_/.-]+", account.pw_dir) and ".." not in Path(account.pw_dir).parts,
            "IOL_UNIT_ACCOUNT_INVALID")
    state = Path(account.pw_dir) / ".local/state/porota-rc6"
    checked_path(state, account.pw_uid, directory=True)
    checked_path(state / "scheduler-dispatch.py", account.pw_uid)
    checked_path(UNIT_ROOT, 0, directory=True)
    checked_path(PRODUCT_ROOT, account.pw_uid, directory=True)
    transition = collector_transition(account, mode="install" if install else "preflight")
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
            "collector_transition": transition,
            "services": {unit: {"configured": install, "uid": account.pw_uid} for unit in (*LEGACY, IOL_COLLECTOR)},
            "timers": {**{unit: state.get("ActiveState") for unit, state in timers.items()},
                       IOL_COLLECTOR_TIMER: transition.get("timer_active")},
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


def main():
    try:
        require(os.geteuid() == 0 and len(sys.argv) >= 2,
                "IOL_UNIT_MODE_DENIED")
        require(len(sys.argv) == 2 and sys.argv[1] in {"preflight", "retire-collector", "install"},
                "IOL_UNIT_MODE_DENIED")
        account = pwd.getpwuid(int(os.environ["SUDO_UID"]))
        if sys.argv[1] == "retire-collector":
            result = {"state": "COLLECTOR_FENCED", "source": "IOL_REST",
                      "collector_transition": collector_transition(account, mode="retire")}
        else:
            result = reconcile(account, install=sys.argv[1] == "install")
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
