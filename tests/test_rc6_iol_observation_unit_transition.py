"""Exact historical unit custody and zero duplicate timers (offhost model)."""
from pathlib import Path
from types import SimpleNamespace
from hashlib import sha256
import os
import stat

import pytest

from scripts import rc6_iol_rest_units as iol

OLD_SERVICE = b'[Unit]\nDescription=Porota RC6 phase-gated IOL/public 1m / universe evidence 5m\nWants=network-online.target\nAfter=network-online.target\nConditionPathExists=/root/.config/porota/iol_mcp_oauth_bootstrap.json\n\n[Service]\nType=oneshot\nWorkingDirectory=/opt/porota-trading\nEnvironment=POROTA_IOL_SHADOW_MODE=OBSERVE_ONLY\nEnvironment=POROTA_IOL_SHADOW_SCOPE=AUDIT_ALL\nEnvironment=POROTA_IOL_SHADOW_ROOT=/opt/porota-trading/data/market\nEnvironment=PYTHONPATH=/opt/porota-trading\nExecStart=/usr/bin/python3 /opt/porota-trading/scripts/rc6_source_cycle_dispatch.py\nTimeoutStartSec=210s\nNoNewPrivileges=true\nPrivateTmp=true\n'
OLD_TIMER = b'[Unit]\nDescription=Porota RC6 IOL/public 1m with bounded universe evidence TTL\n\n[Timer]\nOnCalendar=Mon..Fri *-*-* 10:30..59:00 America/Argentina/Buenos_Aires\nOnCalendar=Mon..Fri *-*-* 11..16:*:00 America/Argentina/Buenos_Aires\n# From COM19024 effective 02-Nov-2026, the dispatcher may read only exact\n# PPI_FIELD/BYMA/T+1 equity/CEDEAR/regular-option references after 17:00.\n# Before that date, on holidays or without verified identity it exits NOT_DUE;\n# this does not widen PAPER admission or start OAuth reauthorization.\nOnCalendar=Mon..Fri *-*-* 17:*:00 America/Argentina/Buenos_Aires\nAccuracySec=5s\nPersistent=false\nUnit=porota-iol-shadow-collector-rc6.service\n\n[Install]\nWantedBy=timers.target\n'

@pytest.fixture
def model(tmp_path, monkeypatch):
    account = SimpleNamespace(pw_name="porota", pw_gid=1001, pw_uid=1001, pw_dir="/home/porota")
    monkeypatch.setattr(iol, "UNIT_ROOT", tmp_path)
    old = iol._old_paths()
    old["service"].write_bytes(OLD_SERVICE)
    old["timer"].write_bytes(OLD_TIMER)
    old["override"].parent.mkdir()
    old["override"].write_bytes(iol.definition(account, iol.HISTORICAL_COLLECTOR))
    def safe(path, owner, *, directory=False):
        assert owner == 0
        info = path.lstat()
        assert not path.is_symlink()
        assert (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
    monkeypatch.setattr(iol, "checked_path", safe)
    # Local sandbox is nonroot; use the real link type/target and its local
    # owner. Unit state transitions are a model, never systemctl on this host.
    monkeypatch.setattr(iol, "_is_mask", lambda p: p.is_symlink() and os.readlink(p) == "/dev/null"
                        and p.lstat().st_uid == os.geteuid())
    calls = []
    timers = {iol.HISTORICAL_TIMER: ["active", "enabled"], iol.IOL_COLLECTOR_TIMER: ["inactive", "disabled"]}
    running = {iol.HISTORICAL_COLLECTOR: True, iol.IOL_COLLECTOR: False}
    clock = [0.]
    calendars = " ".join("{ OnCalendar=" + value + " ; next_elapse=ignored }" for value in ("A", "B", "C"))
    def properties(unit, keys):
        path = tmp_path / unit
        is_timer = unit.endswith(".timer")
        if iol._is_mask(path):
            return {"LoadState": "masked", "ActiveState": "inactive", "UnitFileState": "masked",
                    "MainPID": "0", "ControlPID": "0"}
        if not path.exists():
            return {"LoadState": "not-found", "ActiveState": "inactive", "UnitFileState": ""}
        if is_timer:
            active, enabled = timers[unit]
            return {"LoadState": "loaded", "ActiveState": active, "UnitFileState": enabled,
                    "Triggers": unit.removesuffix(".timer") + ".service", "FragmentPath": str(path),
                    "DropInPaths": "", "NeedDaemonReload": "no", "TimersCalendar": calendars,
                    "TimersMonotonic": "", "AccuracyUSec": "5s", "Persistent": "no"}
        return {"LoadState": "loaded", "ActiveState": "activating" if running[unit] else "inactive",
                "MainPID": "123" if running[unit] else "0", "ControlPID": "0", "FragmentPath": str(path),
                "DropInPaths": str(tmp_path / (unit + ".d") / iol.OVERRIDE), "NeedDaemonReload": "no",
                "User": account.pw_name, "Group": str(account.pw_gid), "ExecStart": "{ argv[]=" + iol.launcher_command(account, unit) + " ; }",
                "WorkingDirectory": str(iol.PRODUCT_ROOT), "TimeoutStartUSec": "210s", "StopWhenUnneeded": "no"}
    def systemctl(*args):
        calls.append(args)
        command, unit = args[0], args[-1]
        if command == "stop":
            assert unit == iol.HISTORICAL_TIMER
            timers[unit][0] = "inactive"
        elif command == "disable":
            assert unit == iol.HISTORICAL_TIMER and not running[iol.HISTORICAL_COLLECTOR]
            timers[unit][1] = "disabled"
        elif command == "enable":
            assert unit == iol.IOL_COLLECTOR_TIMER and all(iol._is_mask(old[k]) for k in ("service", "timer"))
            timers[unit][1] = "enabled"
        elif command == "start":
            assert unit == iol.IOL_COLLECTOR_TIMER and timers[iol.HISTORICAL_TIMER][0] == "inactive"
            timers[unit][0] = "active"
        assert sum(value[0] == "active" for value in timers.values()) <= 1
        return ""
    def sleep(seconds):
        clock[0] += seconds
        running[iol.HISTORICAL_COLLECTOR] = False
    monkeypatch.setattr(iol, "properties", properties)
    monkeypatch.setattr(iol, "systemctl", systemctl)
    return SimpleNamespace(account=account, old=old, calls=calls, timers=timers, running=running,
                           clock=lambda: clock[0], sleep=sleep, clock_value=clock, root=tmp_path)


def step(model, mode, **kw):
    return iol.collector_transition(model.account, mode=mode, clock=model.clock,
                                    sleep=kw.pop("sleep", model.sleep), **kw)


def test_tracked_factual_units_match_installer_bytes():
    root = Path(__file__).resolve().parents[1] / "systemd"
    assert (root / iol.IOL_COLLECTOR).read_bytes() == iol.COLLECTOR_FRAGMENT
    assert (root / iol.IOL_COLLECTOR_TIMER).read_bytes() == iol.COLLECTOR_TIMER_FRAGMENT
    assert not (root / iol.HISTORICAL_COLLECTOR).exists()
    assert not (root / iol.HISTORICAL_TIMER).exists()
    assert sha256(OLD_SERVICE).hexdigest() == iol.HISTORICAL_FRAGMENT_SHA
    assert sha256(OLD_TIMER).hexdigest() == iol.HISTORICAL_TIMER_SHA


def test_one_way_drain_mask_and_enable_only_after_fence(model):
    before = {key: path.read_bytes() for key, path in model.old.items()}
    assert step(model, "preflight")["state"] == "PLANNED"
    assert not model.calls and not (model.root / iol.MIGRATION_ARCHIVE).exists()
    retired = step(model, "retire")
    assert retired["state"] == "FENCED" and retired["timer_active"] == "inactive"
    assert retired["old_masked"] and not retired["service_force_stopped"]
    assert model.calls[:2] == [("stop", iol.HISTORICAL_TIMER), ("disable", iol.HISTORICAL_TIMER)]
    assert all(iol._is_mask(model.old[key]) for key in ("service", "timer"))
    archive = model.root / iol.MIGRATION_ARCHIVE
    assert {key: (archive / key).read_bytes() for key in before} == before
    active = step(model, "install")
    assert active["state"] == "EFFECTIVE" and active["calendar_preserved"]
    assert model.calls[-2:] == [("enable", iol.IOL_COLLECTOR_TIMER), ("start", iol.IOL_COLLECTOR_TIMER)]
    calls = list(model.calls)
    assert step(model, "preflight")["timer_active"] == "active"
    assert step(model, "retire")["timer_active"] == "active"
    assert step(model, "install") == active and model.calls == calls


def test_config_drift_before_stop_is_blocked(model):
    model.old["timer"].write_bytes(OLD_TIMER + b"\n")
    with pytest.raises(ValueError, match="IOL_COLLECTOR_HISTORICAL_BYTES_UNVERIFIED"):
        step(model, "preflight")
    assert not model.calls and model.timers[iol.HISTORICAL_TIMER][0] == "active"


def test_timeout_preserves_exact_archive_and_retry_without_duplicate(model):
    def sleep(seconds):
        model.clock_value[0] += seconds
    with pytest.raises(ValueError, match="IOL_COLLECTOR_DRAIN_TIMEOUT"):
        step(model, "retire", sleep=sleep)
    assert model.calls == [("stop", iol.HISTORICAL_TIMER)]
    assert model.old["service"].read_bytes() == OLD_SERVICE
    assert (model.root / iol.MIGRATION_ARCHIVE / "timer").read_bytes() == OLD_TIMER
    assert step(model, "preflight")["state"] == "RESUME_REQUIRED"
    model.running[iol.HISTORICAL_COLLECTOR] = False
    assert step(model, "retire")["state"] == "FENCED"
    assert step(model, "install")["state"] == "EFFECTIVE"


def test_new_unit_before_old_fence_is_rejected(model):
    (model.root / iol.IOL_COLLECTOR_TIMER).write_bytes(b"alien")
    with pytest.raises(ValueError, match="IOL_COLLECTOR_REPLACEMENT_ALREADY_PRESENT"):
        step(model, "retire")
    assert not model.calls
