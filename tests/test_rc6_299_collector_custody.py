"""A timed-out Docker client must not release an active collector's custody."""
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from time import monotonic_ns
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import porota_rootless_host as host
from scripts import porota_rootless_jobs as jobs
from scripts import rc6_iol_observation_collect as collector
from scripts.rc6_source_cycle_dispatch import source_cycle_lock


ENV = "POROTA_IOL_COLLECTOR_DISPATCH"
CURRENT = {"roles": {"observer": "1" * 64}}


def options(*, funds=False, pending=False, steps=1, health=False):
    return SimpleNamespace(oauth_health=health, verify_rest=health, funds_only=funds,
                           pending_funds_only=pending, max_fund_steps=steps)


def manager(docker):
    return SimpleNamespace(docker=docker, check_role=lambda current, role: {"State": {"Running": True}})


@pytest.fixture
def custody(tmp_path, monkeypatch):
    target = tmp_path / "private"
    monkeypatch.setattr(collector, "_CUSTODY", target)
    monkeypatch.setattr(collector, "DEFAULT_ROOT", Path("/app/data/market"))
    monkeypatch.setattr(collector, "main", Mock(return_value=0))
    monkeypatch.setattr(collector, "collect_funds", Mock(return_value=0))
    monkeypatch.setattr(collector, "oauth_health", Mock(return_value=0))
    monkeypatch.delenv(ENV, raising=False)
    return target


def test_docker_client_timeout_does_not_free_an_active_child(tmp_path, custody, monkeypatch):
    """One real process outlives a simulated Docker timeout. All reads are stubs."""
    worker = """
import sys
from pathlib import Path
from types import SimpleNamespace
from scripts import rc6_iol_observation_collect as c
c._CUSTODY = Path(sys.argv[1])
def start():
    print("started", flush=True)
    return 0 if sys.stdin.readline().strip() == "done" else 2
c.main = start
raise SystemExit(c._run_collector(SimpleNamespace(oauth_health=False, funds_only=False, pending_funds_only=False)))
"""
    children = []
    delivered = []

    def run(command, **kwargs):
        delivery = next(arg for arg in command if arg.startswith(ENV + "=")).split("=", 1)[1]
        delivered.append(delivery)
        child = subprocess.Popen([sys.executable, "-B", "-c", worker, str(custody)],
                                 cwd=Path(__file__).resolve().parents[1], text=True,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 env={**os.environ, ENV: delivery})
        children.append(child)
        assert select.select([child.stdout], [], [], 8)[0]
        assert child.stdout.readline().strip() == "started"
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    docker = host.Docker(SimpleNamespace(socket="/unused", environment=lambda: {}), run=run)
    try:
        with pytest.raises(host.Hold) as caught, source_cycle_lock(tmp_path / "host.lock"):
            jobs._observer_iol_job(manager(docker), CURRENT, (), timeout=110)
        assert host.failure_evidence(caught.value)["docker_failure"]["result"] == "TIMEOUT"
        assert children[0].poll() is None
        with source_cycle_lock(tmp_path / "host.lock"):
            monkeypatch.setenv(ENV, f"{monotonic_ns()},110")
            assert collector._run_collector(options()) == 75
            assert collector._run_collector(options(funds=True)) == 75
            assert collector._run_collector(options(health=True)) == 0
            collector.oauth_health.assert_called_once_with(verify_rest=True)
            collector.main.assert_not_called()
            collector.collect_funds.assert_not_called()
        children[0].communicate("done\n", timeout=5)
        assert children[0].returncode == 0
        monkeypatch.setenv(ENV, delivered[0])
        assert collector._run_collector(options()) == 75
        collector.main.assert_not_called()
        monkeypatch.setenv(ENV, f"{monotonic_ns()},110")
        assert collector._run_collector(options()) == 0
        collector.main.assert_called_once_with()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.parametrize("arguments,timeout,opts", [
    ((), 110, options()), (("--funds-only",), 110, options(funds=True)),
    (("--funds-only", "--pending-funds-only", "--max-fund-steps", "8"), 45,
     options(funds=True, pending=True, steps=8)),
    (("--funds-only", "--max-fund-steps", "64"), 300, options(funds=True, steps=64)),
])
def test_original_budget_and_one_shot_dispatch(arguments, timeout, opts, custody, monkeypatch):
    def command(*args, **kwargs):
        assert kwargs["timeout"] == timeout
        dispatch = next(arg for arg in args if arg.startswith(ENV + "=")).split("=", 1)[1]
        monkeypatch.setenv(ENV, dispatch)
        assert collector._run_collector(opts) == 0
        assert collector._run_collector(opts) == 75
        return subprocess.CompletedProcess(args, 0, stdout="ok")
    result = jobs._observer_iol_job(manager(SimpleNamespace(command_result=command)), CURRENT,
                                    arguments, timeout=timeout)
    assert result.returncode == 0
    if opts.funds_only:
        collector.collect_funds.assert_called_once_with(max_steps=opts.max_fund_steps,
                                                        pending_only=opts.pending_funds_only)
    else:
        collector.main.assert_called_once_with()


def test_expired_future_malformed_or_missing_delivery_does_not_start(custody, monkeypatch):
    clock = 1_000_000_000_000
    monkeypatch.setattr(collector, "monotonic_ns", lambda: clock)
    assert collector._run_collector(options()) == 78
    for ticket, code in [("malformed", 78), (f"{clock},300", 78), (f"{clock + 1},110", 124),
                         (f"{clock - 110_000_000_000},110", 124)]:
        monkeypatch.setenv(ENV, ticket)
        assert collector._run_collector(options()) == code
    assert not custody.exists()
    collector.main.assert_not_called()


def test_late_receipt_cannot_be_success_and_health_needs_no_custody(custody, monkeypatch):
    clock = iter([100, 110_000_000_100])
    monkeypatch.setattr(jobs, "monotonic_ns", lambda: next(clock))
    command = Mock(return_value=subprocess.CompletedProcess((), 0, stdout="IOL_OBSERVATION_COLLECTION=COMPLETE"))
    runtime = manager(SimpleNamespace(command_result=command))
    result = jobs._observer_iol_job(runtime, CURRENT, (), timeout=110)
    assert result.returncode == 124 and result.stdout == ""
    command.return_value = subprocess.CompletedProcess((), 0, stdout="authenticated")
    assert jobs._observer_iol_job(runtime, CURRENT, ("--oauth-health",), timeout=15).returncode == 0
    assert not any(arg.startswith(ENV + "=") for arg in command.call_args.args)
    assert collector._run_collector(options(health=True)) == 0
    assert not custody.exists()


def test_delayed_child_gets_only_remaining_time_and_cannot_repeat(custody, monkeypatch):
    clock = 1_000_000_000_000
    monkeypatch.setattr(collector, "monotonic_ns", lambda: clock)
    monkeypatch.setenv(ENV, f"{clock - 109_950_000_000},110")
    prior = signal.getsignal(signal.SIGALRM)
    collector.main.side_effect = lambda: select.select([], [], [], 2)
    with pytest.raises(SystemExit) as expired:
        collector._run_collector(options())
    assert expired.value.code == 124
    assert signal.getsignal(signal.SIGALRM) == prior
    assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)
    assert collector._run_collector(options()) == 75
    collector.main.assert_called_once_with()
    monkeypatch.setenv(ENV, f"{clock},110")
    assert collector._run_collector(options(funds=True)) == 0


@pytest.mark.parametrize("unsafe", ["directory", "owner.lock", "claimed", "corrupt", "pipe"])
def test_unsafe_custody_never_admits_or_changes_foreign_data(custody, monkeypatch, tmp_path, unsafe):
    target = tmp_path / "foreign"
    target.write_bytes(b"untouched")
    if unsafe == "directory":
        custody.symlink_to(tmp_path)
    else:
        custody.mkdir(mode=0o700)
        if unsafe == "corrupt":
            (custody / "claimed").write_text("x" * 20)
            (custody / "claimed").chmod(0o600)
        elif unsafe == "pipe":
            os.mkfifo(custody / "claimed", 0o600)
        else:
            (custody / unsafe).symlink_to(target)
    monkeypatch.setenv(ENV, f"{monotonic_ns()},110")
    assert collector._run_collector(options()) == 78
    assert target.read_bytes() == b"untouched"
    collector.main.assert_not_called()


def test_descheduled_dispatch_rechecks_before_and_after_collection(custody, monkeypatch):
    # A late second delivery with an older ID cannot overwrite a newer claim.
    clock = 1_000_000_000_000
    ticks = iter([clock, clock + 1, clock + 110_000_000_000])
    monkeypatch.setattr(collector, "monotonic_ns", lambda: next(ticks))
    monkeypatch.setenv(ENV, f"{clock},110")
    assert collector._run_collector(options()) == 124
    collector.main.assert_not_called()
    ticks = iter([clock + 110_000_000_000] * 3 + [clock + 220_000_000_000])
    monkeypatch.setenv(ENV, f"{clock + 110_000_000_000},110")
    assert collector._run_collector(options()) == 124
    collector.main.assert_called_once_with()
    ticks = iter([clock + 110_000_000_001])
    monkeypatch.setenv(ENV, f"{clock + 109_000_000_000},110")
    assert collector._run_collector(options()) == 75
    collector.main.assert_called_once_with()


def test_body_errors_are_not_mistaken_for_lock_failures(custody, monkeypatch):
    monkeypatch.setenv(ENV, f"{monotonic_ns()},110")
    collector.main.side_effect = OSError("publication failed")
    with pytest.raises(OSError, match="publication failed"):
        collector._run_collector(options())
    assert collector._run_collector(options()) == 75
    monkeypatch.setenv(ENV, f"{monotonic_ns()},110")
    assert collector._run_collector(options(funds=True)) == 0
