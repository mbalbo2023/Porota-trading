"""The deployed observer command must retain the complete PAPER controller."""
from contextlib import redirect_stdout
import importlib
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from scripts import porota_rootless_host as host


ROOT = Path(__file__).resolve().parents[1]
SHA, TREE = "a" * 40, "b" * 40
CHILDREN = ("ppi_gateway", "scanner", "dynamic_shadow", "exit_reader", "notifications",
            "candles", "intraday_scalping", "caucion_cash_sweep")
NOW = datetime(2026, 11, 15, 18, 0, tzinfo=timezone.utc)
STARTED = NOW - timedelta(seconds=30)


def controller_snapshot():
    return {"schema": "rc6.runtime-child-health.v1", "source_sha": SHA,
            "candidate_tree_sha": TREE, "recorded_at": NOW.isoformat(), "roles_match": True,
            "children": {name: {"state": "RUNNING", "pid": 100 + index,
                                "started_at": (STARTED + timedelta(seconds=1)).isoformat(),
                                "alive": True}
                         for index, name in enumerate(CHILDREN)}}


@pytest.mark.parametrize("shadow_isolated", [False, True])
def test_compose_observer_plans_all_workers_under_the_exit_clock(tmp_path, monkeypatch, shadow_isolated):
    """Changing Compose to the scanner alone must fail even when it stays alive."""
    from be_paper_engine import PaperStore

    command = yaml.safe_load((ROOT / "compose.rootless.yml").read_text())["services"]["observer"]["command"]
    assert command[0] == "python" and len(command) == 2
    entry = importlib.import_module(Path(command[1]).stem)
    assert callable(getattr(entry, "main", None)), "Compose must start the PAPER controller, not the scanner alone"
    store = PaperStore(str(tmp_path / "paper.db"))
    environment, _ = host.runtime_environments({}, {"DASHBOARD_ACCESS_TOKEN": "fixture-only"}, SHA, TREE,
                                              provider="IOL_REST")
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(host.SHADOW_ISOLATED_ENV, raising=False)
    if shadow_isolated:
        monkeypatch.setenv(host.SHADOW_ISOLATED_ENV, "1")
    monkeypatch.setenv("PAPER_V17_DB_PATH", store.path)
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "")
    monkeypatch.setattr(entry, "runtime_store", lambda: store)
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    clocks = []
    monkeypatch.setattr(entry, "run_clock", lambda current, children, stop: clocks.append((current, children)))
    assert entry.main([]) == 0
    assert len(clocks) == 1 and clocks[0][0] is store
    children = clocks[0][1]
    expected = {
        "iol_gateway": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--iol-gateway-worker"],
        "scanner": [sys.executable, str(ROOT / "bf_production_paper_observer.py")],
        "paper_operational_selector": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--paper-operational-selector"],
        "performance": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--performance-worker"],
        "dynamic_shadow": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--dynamic-shadow-worker"],
        "exit_reader": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--exit-reader"],
        "notifications": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--notification-worker"],
        "candles": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--candle-worker"],
        "intraday_scalping": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--intraday-scalping-worker"],
        "caucion_cash_sweep": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--caucion-cash-sweep-worker"],
    }
    if shadow_isolated:
        del expected["dynamic_shadow"]
    assert children.commands == expected
    assert not children.processes  # A plan test never claims actual child startup.


@pytest.mark.parametrize(("provider", "enable"), [("IOL_REST", "0"), ("PPI", "1")])
def test_performance_capture_cli_requires_managed_iol_activation(tmp_path, monkeypatch, provider, enable):
    from unittest.mock import patch

    entry = importlib.import_module("bv_paper_runtime")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", provider)
    monkeypatch.setenv("POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE", enable)
    monkeypatch.setattr(entry, "database_path", lambda: tmp_path / "observer.db")
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    with patch("rc6_performance.capture.run_worker", side_effect=AssertionError("writer was reached")):
        expected_error = ("PERFORMANCE_SHADOW_CAPTURE_DISABLED" if provider == "IOL_REST"
                          else "RC6_MARKET_PROVIDER_INVALID")
        with pytest.raises(ValueError, match=expected_error):
            entry.main(["--performance-worker"])
    assert not list(tmp_path.glob("*performance*"))


def test_performance_worker_entry_uses_read_only_source_path(tmp_path, monkeypatch):
    from rc6_performance.capture import CAPTURE_ENV
    from rc6_performance.segments import SHADOW_DISK_RESERVE_BYTES

    entry = importlib.import_module("bv_paper_runtime")
    source = tmp_path / "observer.db"
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv(CAPTURE_ENV, "1")
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    monkeypatch.setattr(entry, "database_path", lambda: source)
    monkeypatch.setattr(entry, "runtime_store", lambda: pytest.fail("capture cannot open a runtime writer"))
    observed = []
    monkeypatch.setattr("rc6_performance.capture.run_worker",
                        lambda path, stop, *, minimum_free_bytes: observed.append((path, minimum_free_bytes)))
    assert entry.main(["--performance-worker"]) == 0
    assert observed == [(source, SHADOW_DISK_RESERVE_BYTES)]


def test_exit_clock_keeps_supervisor_but_never_opens_performance_telemetry(tmp_path, monkeypatch):
    """Optional exit_probes are OFF; EXIT heartbeat and child lifecycle remain ON."""
    from types import SimpleNamespace
    from unittest.mock import patch

    entry = importlib.import_module("bv_paper_runtime")
    observed = {"heartbeat": [], "closed": False, "ticks": 0, "child_polls": 0,
                "future_rounds": 0, "health_rounds": 0}
    broker = SimpleNamespace(session_policy=object(),
        supervise_futures=lambda *_: observed.update(future_rounds=observed["future_rounds"] + 1),
        mark_equity=lambda *_args, **_kw: None)
    monkeypatch.setattr(entry, "broker_from_environment", lambda *_args, **_kw: broker)

    class Supervisor:
        def heartbeat(self, *args):
            observed["heartbeat"].append(args)

        def tick(self):
            observed["ticks"] += 1

    def make_supervisor(*_args, **kwargs):
        assert kwargs["telemetry"] is None
        return Supervisor()

    monkeypatch.setattr(entry, "PositionExitSupervisor", make_supervisor)
    monkeypatch.setattr(entry, "publish_child_health", lambda *_args, **_kw:
                        observed.update(health_rounds=observed["health_rounds"] + 1))
    children = SimpleNamespace(
        poll=lambda: observed.update(child_polls=observed["child_polls"] + 1),
        close=lambda: observed.update(closed=True))

    class OneTickStop:
        done = False

        def is_set(self):
            return self.done

        def wait(self, _interval):
            self.done = True

    with patch("rc6_performance.capture.ExitTelemetry", side_effect=AssertionError("telemetry writer was reached")):
        entry.run_clock(SimpleNamespace(path=str(tmp_path / "observer.db")), children, OneTickStop(),
                        clock_fn=lambda: NOW.isoformat())
    assert observed["closed"] is True
    assert observed["ticks"] == observed["child_polls"] == observed["future_rounds"] == observed["health_rounds"] == 1
    assert observed["heartbeat"] and observed["heartbeat"][-1][1] == "STOPPED"
    assert not list(tmp_path.glob("*performance*"))


def classify(health):
    check = getattr(host, "classify_controller", None)
    assert callable(check), "Postflight needs current controller and child evidence"
    return check(health, source_sha=SHA, source_tree=TREE, now=NOW, started=STARTED)


def test_controller_accepts_only_current_live_topology():
    result = classify(controller_snapshot())
    assert result["status"] == "READY"
    assert result["entrypoint"] == "bv_paper_runtime.py"
    assert result["children"] == sorted(CHILDREN)
    assert result["source_sha"] == SHA and result["source_tree"] == TREE
    assert "real_orders_sent" not in result  # The database remains the counter authority.


def iol_controller_snapshot():
    health = controller_snapshot()
    health["market_provider"] = "IOL_REST"
    health["children"] = {role: {"state": "RUNNING", "pid": 100 + index,
        "started_at": (STARTED + timedelta(seconds=1)).isoformat(), "alive": True}
        for index, role in enumerate(host.controller_roles("IOL_REST"))}
    return health


def native_sale_snapshot(health):
    return {"state": "ACTIVE_PAPER", "model": "VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS",
            "release_sha256": "a" * 64, "policy_sha256": "b" * 64,
            "variants": None, "signer_key_sha256": "c" * 64,
            "signer_pid": health["children"]["exit_reader"]["pid"]}


def test_iol_native_signer_evidence_is_retained_without_ppi_model_flag():
    health = iol_controller_snapshot()
    sale = native_sale_snapshot(health)
    health["fixed_income_sale"] = dict(sale, private_key="DO_NOT_EXPORT", last_error="PRIVATE_ERROR")
    result = host.classify_controller(health, source_sha=SHA, source_tree=TREE, now=NOW,
        started=STARTED, provider="IOL_REST")
    assert result["status"] == "READY" and result["fixed_income_sale"] == sale
    assert result["fixed_income_sale_scope"] == "SIGNER_ONLY_INSTRUMENT_SOURCE_NOT_ATTESTED"
    assert "PRIVATE" not in json.dumps(result) and "private_key" not in json.dumps(result)


@pytest.mark.parametrize("change", [
    {"model": "NORMALIZED_HISTORICAL_PPI_VN"}, {"release_sha256": "d" * 64},
    {"policy_sha256": "d" * 64}, {"signer_pid": 1}, {"signer_pid": True},
    {"signer_key_sha256": None}, {"state": "SIGNER_PENDING"}, {"variants": True},
])
def test_requested_native_iol_signer_must_match_exit_child_and_model(change):
    health = iol_controller_snapshot()
    expected = native_sale_snapshot(health)
    health["fixed_income_sale"] = dict(expected, **change)
    result = host.classify_controller(health, source_sha=SHA, source_tree=TREE, now=NOW,
        started=STARTED, provider="IOL_REST", expected_sale=expected)
    assert result["status"] == "PENDING" and result["reason"] == "FI_PAPER_SALE_ACTIVATION_PENDING"


def test_controller_reader_drops_untyped_signer_metadata_and_private_fields(tmp_path):
    path = tmp_path / "runtime-health.json"
    health = iol_controller_snapshot()
    health["fixed_income_sale"] = dict(native_sale_snapshot(health), private_key="DO_NOT_EXPORT")
    path.write_text(json.dumps(health))
    result = host.read_controller_health(path, provider="IOL_REST")
    assert "private_key" not in json.dumps(result)
    assert result["fixed_income_sale"] == native_sale_snapshot(health)
    health["fixed_income_sale"]["model"] = {"private_key": "DO_NOT_EXPORT"}
    path.write_text(json.dumps(health))
    assert "fixed_income_sale" not in host.read_controller_health(path, provider="IOL_REST")


def test_isolated_controller_rejects_a_second_shadow_inside_the_observer():
    health = controller_snapshot()
    params = dict(source_sha=SHA, source_tree=TREE, now=NOW, started=STARTED, shadow_isolated=True)
    assert host.classify_controller(health, **params)["reason"] == "CONTROLLER_CHILD_ROLES_MISMATCH"
    del health["children"]["dynamic_shadow"]
    assert host.classify_controller(health, **params)["status"] == "READY"


def test_controller_rejects_legacy_performance_child_even_when_reported_running():
    old = controller_snapshot()
    old["children"]["performance"] = {"state": "RUNNING", "pid": 909,
        "started_at": (STARTED + timedelta(seconds=1)).isoformat(), "alive": True}
    result = classify(old)
    assert result["status"] == "PENDING"
    assert result["reason"] == "CONTROLLER_CHILD_ROLES_MISMATCH"


def test_controller_blocks_missing_single_ppi_gateway_child():
    without_owner = controller_snapshot()
    without_owner["children"].pop("ppi_gateway", None)
    result = classify(without_owner)
    assert result["status"] == "PENDING"
    assert result["reason"] == "CONTROLLER_CHILD_ROLES_MISMATCH"


@pytest.mark.parametrize("change", [
    lambda item: None,
    lambda item: dict(item, schema="old-schema"),
    lambda item: dict(item, source_sha="c" * 40),
    lambda item: dict(item, candidate_tree_sha="d" * 40),
    lambda item: dict(item, recorded_at=(STARTED - timedelta(seconds=1)).isoformat()),
    lambda item: dict(item, recorded_at=(NOW + timedelta(seconds=1)).isoformat()),
    lambda item: dict(item, recorded_at="invalid"),
    lambda item: dict(item, roles_match=False),
    lambda item: dict(item, children={}),
    lambda item: dict(item, children=dict(item["children"], scanner={"state": "STARTUP_WAIT"})),
    lambda item: dict(item, children=dict(item["children"], scanner=dict(item["children"]["scanner"], alive=False))),
    lambda item: dict(item, children=dict(item["children"], scanner=dict(item["children"]["scanner"], pid=True))),
    lambda item: dict(item, children=dict(item["children"], scanner=dict(item["children"]["scanner"], started_at=STARTED.replace(year=2025).isoformat()))),
])
def test_old_missing_or_incomplete_controller_evidence_waits_without_acceptance(change):
    result = classify(change(controller_snapshot()))
    assert result["status"] == "PENDING"
    assert result["reason"].startswith("CONTROLLER_")


def test_snapshot_checks_live_pid_and_does_not_export_private_or_counter_fields(tmp_path):
    read = getattr(host, "read_controller_health", None)
    assert callable(read), "The observer probe must observe child liveness"
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=5)
    raw = controller_snapshot()
    raw.update(real_orders_sent=0, private="must-not-leak")
    raw["children"]["scanner"].update(pid=os.getpid(), last_error="private-error")
    raw["children"]["exit_reader"]["pid"] = child.pid
    path = tmp_path / "runtime-health.json"
    path.write_text(json.dumps(raw))
    observed = read(path)
    assert observed["children"]["scanner"]["alive"] is True
    assert observed["children"]["exit_reader"]["alive"] is False
    assert "private" not in json.dumps(observed)
    assert "real_orders_sent" not in observed
    path.unlink()
    assert read(path) is None
    path.write_text("not-json")
    assert read(path) is None
    path.unlink()
    target = tmp_path / "other.json"
    target.write_text(json.dumps(raw))
    path.symlink_to(target)
    assert read(path) is None


@pytest.mark.parametrize("state", ("T", "t", "Z", "X"))
def test_suspended_or_zombie_children_are_not_reported_alive(tmp_path, monkeypatch, state):
    path = tmp_path / "runtime-health.json"
    path.write_text(json.dumps(controller_snapshot()))
    monkeypatch.setattr("builtins.open", lambda *_, **__: io.StringIO(f"101 (fixture) {state} 0 0"))
    assert host.read_controller_health(path)["children"]["scanner"]["alive"] is False


def test_real_runtime_probe_connects_controller_evidence_without_overriding_database_counter(tmp_path, monkeypatch):
    database = tmp_path / "paper.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE observer_state(id,mode,real_orders_sent,ppi_auth,process_state,session_state,last_market_data_at,heartbeat_at,detail)")
        connection.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',7,'OK','WAITING_MARKET','CLOSED',NULL,?,'')", (NOW.isoformat(),))
    path = tmp_path / "runtime-health.json"
    health = controller_snapshot()
    health["real_orders_sent"] = 0  # A fixed publisher field must not erase the observed 7.
    health["children"]["scanner"]["pid"] = os.getpid()
    path.write_text(json.dumps(health))
    connect, read = sqlite3.connect, host.read_controller_health
    def fixed_database(location, **kwargs):
        assert location == "file:/app/data/paper_v17/observer_v17.db?mode=ro"
        assert kwargs["uri"] is True
        return connect(database.as_uri() + "?mode=ro", **kwargs)
    def fixed_health(value):
        assert value == "/app/data/paper_v17/artifacts/observer_v17.db/runtime-health.json"
        return read(path)
    monkeypatch.setattr(sqlite3, "connect", fixed_database)
    monkeypatch.setattr(host, "read_controller_health", fixed_health)
    output = io.StringIO()
    with redirect_stdout(output):
        exec(compile(host.RUNTIME_PROBE, "runtime-probe", "exec"), {})
    observed = json.loads(output.getvalue())
    assert observed["controller"]["source_sha"] == SHA
    assert observed["controller"]["children"]["scanner"]["alive"] is True
    assert observed["real_orders_sent"] == 7
    with pytest.raises(host.Hold, match="PAPER_RUNTIME_SAFETY"):
        host.classify_runtime(observed, now=NOW, started=STARTED)


def test_real_iol_probe_requests_native_signer_without_source_or_private_publisher(tmp_path, monkeypatch):
    from rc6_fixed_income_sale_authority import deployed_exit_signing_model
    database = tmp_path / "paper.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE observer_state(id,mode,real_orders_sent,ppi_auth,process_state,session_state,last_market_data_at,heartbeat_at,detail)")
        connection.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0,'NOT_ATTEMPTED','WAITING_MARKET','MARKET_CLOSED',NULL,?,'')", (NOW.isoformat(),))
    environment, _ = host.runtime_environments({}, {"DASHBOARD_ACCESS_TOKEN": "fixture"}, SHA, TREE, provider="IOL_REST")
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    for name in ("POROTA_FI_IOL_MARKET_POLICY_SHA256", "POROTA_FI_HISTORICAL_PAPER_SALE"):
        monkeypatch.delenv(name, raising=False)
    model = deployed_exit_signing_model()
    health = iol_controller_snapshot()
    health["fixed_income_sale"] = dict(native_sale_snapshot(health), release_sha256=model["release"],
                                       policy_sha256=model["policy"])
    path = tmp_path / "runtime-health.json"
    path.write_text(json.dumps(health))
    connect, read = sqlite3.connect, host.read_controller_health
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(database.as_uri() + "?mode=ro", uri=True))
    monkeypatch.setattr(host, "read_controller_health", lambda *args, **kwargs: read(path, provider="IOL_REST"))
    monkeypatch.setattr(host, "observe_iol_owner", lambda _: {"authenticated": False, "wire_attempts": 0})
    monkeypatch.setattr(host, "read_performance_capture", lambda _: None)
    output = io.StringIO()
    with redirect_stdout(output):
        exec(compile(host.RUNTIME_PROBE, "runtime-probe", "exec"), {})
    observed = json.loads(output.getvalue())
    assert observed["expected_fixed_income_sale"] == {"model": model["quantity_model"],
        "release_sha256": model["release"], "policy_sha256": model["policy"], "variants": None}
    assert observed["controller"]["fixed_income_sale"]["state"] == "ACTIVE_PAPER"
    assert observed["iol_gateway"]["wire_attempts"] == 0
    assert observed["real_orders_sent"] == 0


def test_actual_iol_controller_child_publishes_ready_native_signer_receipt(tmp_path, monkeypatch):
    import bv_paper_runtime as runtime
    import rc6_paper_causal_decision_receipt as causal
    from cg_paper_workspace import artifact_root
    environment, _ = host.runtime_environments({}, {"DASHBOARD_ACCESS_TOKEN": "fixture"}, SHA, TREE, provider="IOL_REST")
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    for name in ("POROTA_FI_IOL_MARKET_POLICY_SHA256", "POROTA_FI_HISTORICAL_PAPER_SALE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", None)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", None)
    wait = [sys.executable, "-c", "import sys;sys.stdin.buffer.read(1)"]
    commands = {role: wait for role in host.controller_roles("IOL_REST")}
    commands["exit_reader"] = [sys.executable, "-c", (
        "from rc6_fixed_income_sale_witness import exit_reader_witness_from_environment\n"
        "import sys\n"
        "witness=exit_reader_witness_from_environment(None)\n"
        "assert witness.key_file is None and witness.exit_signer is not None\n"
        "sys.stdin.buffer.read(1)\n")]
    started = datetime.now(timezone.utc)
    children = runtime.ChildProcesses(commands, startup_grace_seconds=0,
        spawn=lambda *args, **kwargs: subprocess.Popen(*args, **kwargs, stdin=subprocess.PIPE))
    # No provider or broker is needed to establish the protected child/FD
    # authority. Other roles are live inert processes, never source fixtures.
    monkeypatch.setattr(children, "_register_gateway_clients", lambda _: None)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            children.poll()
            if children.exit_sale.status()["state"] == "ACTIVE_PAPER":
                break
            time.sleep(.01)
        status = children.exit_sale.status()
        assert status["state"] == "ACTIVE_PAPER" and status["variants"] is None
        assert status["signer_pid"] == children.processes["exit_reader"].pid
        store = SimpleNamespace(path=str(tmp_path / "data" / "paper_v17" / "paper.db"))
        runtime.publish_child_health(store, children, recorded_at=datetime.now(timezone.utc).isoformat())
        observed = host.read_controller_health(artifact_root(store.path) / "runtime-health.json", provider="IOL_REST")
        result = host.classify_controller(observed, source_sha=SHA, source_tree=TREE,
            now=datetime.now(timezone.utc), started=started, expected_sale=status, provider="IOL_REST")
        assert result["status"] == "READY" and result["fixed_income_sale"] == status
        assert result["fixed_income_sale_scope"] == "SIGNER_ONLY_INSTRUMENT_SOURCE_NOT_ATTESTED"
    finally:
        children.close()


def postflight_fixture(tmp_path, monkeypatch, samples):
    identity = host.Identity(os.getuid(), os.getgid(), "fixture", tmp_path)
    manager = host.Host(tmp_path, identity)
    monkeypatch.setattr(manager, "check_role", lambda *_: {"State": {"Running": True, "Health": {"Status": "healthy"}}})
    states = iter(samples)
    monkeypatch.setattr(manager.docker, "json", lambda *_: next(states))
    class Clock(datetime):
        @classmethod
        def now(cls, _zone=None):
            return NOW
    monkeypatch.setattr(host, "datetime", Clock)
    document = {"source_sha": SHA, "source_tree": TREE, "roles": {"observer": "1" * 64}}
    times = iter((0, 0, 5, 10))
    waits = []
    return manager, document, times, waits


def observer_row(controller):
    return {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "ERROR",
            "process_state": "DEGRADED", "session_state": "BOOT_PPI_LOGIN",
            "heartbeat_at": NOW.isoformat(), "detail": "Login local bloqueado por interlock persistente.",
            "controller": controller}


def test_postflight_waits_for_controller_then_accepts_provider_amber(tmp_path, monkeypatch):
    manager, document, times, waits = postflight_fixture(tmp_path, monkeypatch,
        [observer_row(None), observer_row(controller_snapshot())])
    result = manager.postflight(document, STARTED, budget=10, sleep=waits.append, clock=lambda: next(times))
    assert waits == [5]
    assert result["source_alert"] == "AMBER_PPI_LOGIN_UNAVAILABLE"
    assert manager.receipt["controller"]["status"] == "READY"
    assert manager.receipt["controller"]["children"] == sorted(CHILDREN)


def test_postflight_never_certifies_a_lone_scanner_and_reports_controller_timeout(tmp_path, monkeypatch):
    manager, document, times, waits = postflight_fixture(tmp_path, monkeypatch,
        [observer_row(None), observer_row(None)])
    with pytest.raises(host.Hold, match="RUNTIME_STARTUP_TIMEOUT"):
        manager.postflight(document, STARTED, budget=10, sleep=waits.append, clock=lambda: next(times))
    assert waits == [5, 5]
    assert manager.receipt["controller"] == {"status": "PENDING", "reason": "CONTROLLER_HEALTH_UNAVAILABLE"}
    assert manager.receipt["state"] == "NO_VERIFICADO"
