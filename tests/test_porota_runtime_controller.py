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
CHILDREN = ("iol_gateway", "scanner", "paper_operational_selector", "exit_reader", "notifications",
            "candles", "intraday_scalping", "caucion_cash_sweep")
NOW = datetime(2026, 11, 15, 18, 0, tzinfo=timezone.utc)
STARTED = NOW - timedelta(seconds=30)


def controller_snapshot():
    return {"schema": "rc6.runtime-child-health.v1", "source_sha": SHA,
            "candidate_tree_sha": TREE, "recorded_at": NOW.isoformat(), "roles_match": True,
            "market_provider": "IOL_REST",
            "children": {name: {"state": "RUNNING", "pid": 100 + index,
                                "started_at": (STARTED + timedelta(seconds=1)).isoformat(),
                                "alive": True}
                         for index, name in enumerate(CHILDREN)}}


@pytest.mark.parametrize("retired_isolation_flag", [False, True])
def test_compose_observer_plans_all_workers_under_the_exit_clock(tmp_path, monkeypatch, retired_isolation_flag):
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
    if retired_isolation_flag:
        monkeypatch.setenv(host.SHADOW_ISOLATED_ENV, "1")
    monkeypatch.setenv("POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE", "1")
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
        "exit_reader": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--exit-reader"],
        "notifications": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--notification-worker"],
        "candles": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--candle-worker"],
        "intraday_scalping": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--intraday-scalping-worker"],
        "caucion_cash_sweep": [sys.executable, str(ROOT / "bv_paper_runtime.py"), "--caucion-cash-sweep-worker"],
    }
    assert children.commands == expected
    assert not children.processes  # A plan test never claims actual child startup.


@pytest.mark.parametrize(("provider", "enable"), [
    ("IOL_REST", "0"), ("PPI", "1"), ("IOL_REST", "1"),
])
def test_retired_performance_cli_cannot_construct_any_store_or_writer(tmp_path, monkeypatch, provider, enable):
    entry = importlib.import_module("bv_paper_runtime")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", provider)
    monkeypatch.setenv("POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE", enable)
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(tmp_path / "observer.db"))
    monkeypatch.setattr(entry, "database_path", lambda: pytest.fail("Retired role reached source path"))
    monkeypatch.setattr(entry, "runtime_store", lambda: pytest.fail("Retired role reached ledger writer"))
    monkeypatch.setattr(signal, "signal", lambda *_: pytest.fail("Retired role started"))
    with pytest.raises(ValueError, match="Argumentos desconocidos"):
        entry.main(["--performance-worker"])
    assert not list(tmp_path.iterdir())


def test_exit_clock_keeps_supervisor_but_never_opens_performance_telemetry(tmp_path, monkeypatch):
    """Optional exit_probes are OFF; EXIT heartbeat and child lifecycle remain ON."""
    from types import SimpleNamespace
    import builtins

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

    original_import = builtins.__import__
    def no_capture(name, *args, **kwargs):
        if name == "rc6_performance.capture" or name.startswith("rc6_performance.capture."):
            pytest.fail("Retired telemetry writer was reached")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_capture)
    entry.run_clock(SimpleNamespace(path=str(tmp_path / "observer.db")), children, OneTickStop(),
                    clock_fn=lambda: NOW.isoformat())
    assert observed["closed"] is True
    assert observed["ticks"] == observed["child_polls"] == observed["future_rounds"] == observed["health_rounds"] == 1
    assert observed["heartbeat"] and observed["heartbeat"][-1][1] == "STOPPED"
    assert not list(tmp_path.glob("*performance*"))


def classify(health):
    check = getattr(host, "classify_controller", None)
    assert callable(check), "Postflight needs current controller and child evidence"
    return check(health, source_sha=SHA, source_tree=TREE, now=NOW, started=STARTED,
                 provider="IOL_REST", paper_only=True)


def test_controller_accepts_only_current_live_topology():
    result = classify(controller_snapshot())
    assert result["status"] == "READY"
    assert result["entrypoint"] == "bv_paper_runtime.py"
    assert result["children"] == sorted(CHILDREN)
    assert result["source_sha"] == SHA and result["source_tree"] == TREE
    assert "real_orders_sent" not in result  # The database remains the counter authority.


def iol_controller_snapshot():
    return controller_snapshot()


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
        started=STARTED, provider="IOL_REST", paper_only=True)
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
        started=STARTED, provider="IOL_REST", paper_only=True, expected_sale=expected)
    assert result["status"] == "PENDING" and result["reason"] == "FI_PAPER_SALE_ACTIVATION_PENDING"


def test_controller_reader_drops_untyped_signer_metadata_and_private_fields(tmp_path):
    path = tmp_path / "runtime-health.json"
    health = iol_controller_snapshot()
    health["fixed_income_sale"] = dict(native_sale_snapshot(health), private_key="DO_NOT_EXPORT")
    path.write_text(json.dumps(health))
    result = host.read_controller_health(path, provider="IOL_REST", paper_only=True)
    assert "private_key" not in json.dumps(result)
    assert result["fixed_income_sale"] == native_sale_snapshot(health)
    health["fixed_income_sale"]["model"] = {"private_key": "DO_NOT_EXPORT"}
    path.write_text(json.dumps(health))
    assert "fixed_income_sale" not in host.read_controller_health(path, provider="IOL_REST", paper_only=True)


def test_native_controller_rejects_a_retired_learner_inside_the_observer():
    health = controller_snapshot()
    health["children"]["dynamic_shadow"] = {"state": "RUNNING", "pid": 909, "alive": True,
        "started_at": (STARTED + timedelta(seconds=1)).isoformat()}
    assert classify(health)["reason"] == "CONTROLLER_CHILD_ROLES_MISMATCH"
    del health["children"]["dynamic_shadow"]
    assert classify(health)["status"] == "READY"


def test_controller_rejects_legacy_performance_child_even_when_reported_running():
    old = controller_snapshot()
    old["children"]["performance"] = {"state": "RUNNING", "pid": 909,
        "started_at": (STARTED + timedelta(seconds=1)).isoformat(), "alive": True}
    result = classify(old)
    assert result["status"] == "PENDING"
    assert result["reason"] == "CONTROLLER_CHILD_ROLES_MISMATCH"


def test_controller_blocks_missing_single_iol_gateway_child():
    without_owner = controller_snapshot()
    without_owner["children"].pop("iol_gateway")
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
    observed = read(path, provider="IOL_REST", paper_only=True)
    assert observed["children"]["scanner"]["alive"] is True
    assert observed["children"]["exit_reader"]["alive"] is False
    assert "private" not in json.dumps(observed)
    assert "real_orders_sent" not in observed
    path.unlink()
    assert read(path, provider="IOL_REST", paper_only=True) is None
    path.write_text("not-json")
    assert read(path, provider="IOL_REST", paper_only=True) is None
    path.unlink()
    target = tmp_path / "other.json"
    target.write_text(json.dumps(raw))
    path.symlink_to(target)
    assert read(path, provider="IOL_REST", paper_only=True) is None


@pytest.mark.parametrize("state", ("T", "t", "Z", "X"))
def test_suspended_or_zombie_children_are_not_reported_alive(tmp_path, monkeypatch, state):
    path = tmp_path / "runtime-health.json"
    path.write_text(json.dumps(controller_snapshot()))
    monkeypatch.setattr("builtins.open", lambda *_, **__: io.StringIO(f"101 (fixture) {state} 0 0"))
    assert host.read_controller_health(path, provider="IOL_REST", paper_only=True)["children"]["scanner"]["alive"] is False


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
    def fixed_health(value, *, provider, paper_only):
        assert value == "/app/data/paper_v17/artifacts/observer_v17.db/runtime-health.json"
        assert provider == "IOL_REST" and paper_only is True
        return read(path, provider=provider, paper_only=paper_only)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.delenv("POROTA_FI_HISTORICAL_PAPER_SALE", raising=False)
    monkeypatch.setattr(host, "observe_iol_owner", lambda _: {"authenticated": False})
    monkeypatch.setattr(host, "observe_paper_selector", lambda *_: {"state": "NO_VERIFICADO"})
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
        host.classify_runtime(observed, now=NOW, started=STARTED, provider="IOL_REST")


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
    monkeypatch.setattr(host, "read_controller_health", lambda _, **kwargs: read(path, **kwargs))
    monkeypatch.setattr(host, "observe_iol_owner", lambda _: {"authenticated": False, "wire_attempts": 0})
    monkeypatch.setattr(host, "observe_paper_selector", lambda *_: {"state": "NO_VERIFICADO"})
    output = io.StringIO()
    with redirect_stdout(output):
        exec(compile(host.RUNTIME_PROBE, "runtime-probe", "exec"), {})
    observed = json.loads(output.getvalue())
    assert observed["expected_fixed_income_sale"] == {"model": model["quantity_model"],
        "release_sha256": model["release"], "policy_sha256": model["policy"], "variants": None}
    assert observed["controller"]["fixed_income_sale"]["state"] == "ACTIVE_PAPER"
    assert observed["iol_gateway"]["wire_attempts"] == 0
    assert observed["real_orders_sent"] == 0
    assert observed["paper_operational_selection"] == {"state": "NO_VERIFICADO"}
    assert "performance_capture" not in observed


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
    commands = {role: wait for role in host.controller_roles("IOL_REST", paper_only=True)}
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
        observed = host.read_controller_health(artifact_root(store.path) / "runtime-health.json", provider="IOL_REST", paper_only=True)
        result = host.classify_controller(observed, source_sha=SHA, source_tree=TREE,
            now=datetime.now(timezone.utc), started=started, expected_sale=status, provider="IOL_REST", paper_only=True)
        assert result["status"] == "READY" and result["fixed_income_sale"] == status
        assert result["fixed_income_sale_scope"] == "SIGNER_ONLY_INSTRUMENT_SOURCE_NOT_ATTESTED"
    finally:
        children.close()


def postflight_fixture(tmp_path, monkeypatch, samples):
    identity = host.Identity(os.getuid(), os.getgid(), "fixture", tmp_path)
    manager = host.Host(tmp_path, identity)
    monkeypatch.setattr(manager, "check_role", lambda *_: {"State": {"Running": True, "Health": {"Status": "healthy"}}})
    states = iter(samples)
    def probe(*args, **kwargs):
        if args[-1] == host.RUNTIME_PROBE:
            return next(states)
        assert args[-2] == host.RESOURCE_PROBE and kwargs["timeout"] == 10
        return {"cpu_max": "max 100000", "memory_max": "max",
                "cpu_weight": {"observer": 40, "dashboard": 20}[args[-1]]}
    monkeypatch.setattr(manager.docker, "json", probe)
    class Clock(datetime):
        @classmethod
        def now(cls, _zone=None):
            return NOW
    monkeypatch.setattr(host, "datetime", Clock)
    document = {"source_sha": SHA, "source_tree": TREE, "market_provider": "IOL_REST",
                "runtime_topology": host.PAPER_RUNTIME_TOPOLOGY, "iol_reads_per_minute": 120,
                "roles": {"observer": "1" * 64, "dashboard": "2" * 64}}
    times = iter((0, 0, 5, 10))
    waits = []
    return manager, document, times, waits


def observer_row(controller):
    row = {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "NOT_ATTEMPTED",
           "process_state": "DEGRADED", "session_state": "MARKET_OPEN",
           "heartbeat_at": NOW.isoformat(),
           "detail": "0/0 instrumentos actualizados de 0 elegibles; rotación activa; operaciones solo simuladas.",
           "controller": controller}
    if controller is not None:
        sale = native_sale_snapshot(controller)
        controller["fixed_income_sale"] = sale
        row["expected_fixed_income_sale"] = {key: sale[key] for key in
                                              ("release_sha256", "policy_sha256", "model", "variants")}
        children = controller["children"]
        row["iol_gateway"] = {"owner_pid": children["iol_gateway"]["pid"], "reads_per_minute": 120,
            "registered": {role: children[role]["pid"] for role in ("scanner", "exit_reader")}}
        row["paper_operational_selection"] = {"source_sha": SHA, "source_tree": TREE,
            "observed_at": NOW.isoformat(), "worker_started_at": children["paper_operational_selector"]["started_at"],
            "current_worker_bound": True, "phase": "OPEN", "state": "PAPER_OPERATIONAL_SELECTION",
            "source_observation_required": True, "at": NOW.isoformat(), "age_s": 0,
            "after_worker_start": True, "dataset_identity_verified": True,
            "selection_authority": "OBSERVATION_PRIORITY_ONLY", "entry_authority": False, "real_orders_sent": 0}
    return row


def test_postflight_waits_for_controller_then_accepts_provider_amber(tmp_path, monkeypatch):
    manager, document, times, waits = postflight_fixture(tmp_path, monkeypatch,
        [observer_row(None), observer_row(controller_snapshot())])
    result = manager.postflight(document, STARTED, budget=10, sleep=waits.append, clock=lambda: next(times))
    assert waits == [5]
    assert result["source_alert"] == "AMBER_IOL_NO_QUALIFIED_MARKET_DATA"
    assert result["paper_readiness"] == "FAIL_CLOSED_PER_INSTRUMENT"
    assert result["orders_guard"] == "BLOCKED"
    assert result["paper_operational_selection"]["entry_authority"] is False
    assert set(result["resources"]) == {"observer", "dashboard"}
    assert manager.receipt["controller"]["status"] == "READY"
    assert manager.receipt["controller"]["children"] == sorted(CHILDREN)


@pytest.mark.parametrize(("lone_scanner", "reason"), [
    (False, "CONTROLLER_HEALTH_UNAVAILABLE"),
    (True, "CONTROLLER_CHILD_ROLES_MISMATCH"),
])
def test_postflight_never_certifies_a_lone_scanner_and_reports_controller_timeout(tmp_path, monkeypatch,
                                                                                    lone_scanner, reason):
    row = observer_row(None)
    if lone_scanner:
        health = controller_snapshot()
        health["children"] = {"scanner": health["children"]["scanner"]}
        row["controller"] = health
    manager, document, times, waits = postflight_fixture(tmp_path, monkeypatch, [row, row])
    with pytest.raises(host.Hold, match="RUNTIME_STARTUP_TIMEOUT"):
        manager.postflight(document, STARTED, budget=10, sleep=waits.append, clock=lambda: next(times))
    assert waits == [5, 5]
    assert manager.receipt["controller"] == {"status": "PENDING", "reason": reason}
    assert manager.receipt["state"] == "NO_VERIFICADO"
