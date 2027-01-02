"""Run IOL through the real client, clock guards, PAPER broker and isolated SQLite."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import builtins
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from be_paper_engine import PaperBroker, PaperStore
from bf_production_paper_observer import _scanner_trade_temporal_rejection
from bl_candle_engine import SampleMaterializer, record_iol_trade_sample
from bm_exit_supervisor import PositionExitSupervisor
from cu_history_store_v2_hf6 import Candle, append_candle, read_as_of
from cv_history_store_adapter_hf6 import HistoricalStore
from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
from iol_market_collector_rc6 import CollectionPolicy, RateGovernor
from rc6_iol_history_reference import ingest_daily_reference
from rc6_iol_market_data import IOLMarketReader, iol_trade_stream_key
from rc6_iol_market_gateway import (
    CONTROL_SCHEMA, SCANNER_ASSET_TTL_SECONDS, IOLGatewayClient, IOLGatewayMarketReader, IOLGatewayReferenceClient,
    IOLMarketGateway, iol_gateway_socket_path,
)
from rc6_iol_trade_stream import IOLTradeStream, TRADE_EVIDENCE, last_trade
from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer, SharedFeedUnavailable
from scripts.rc6_candle_inmarket_evidence import IOL_SAMPLE_SOURCE, PPI_SAMPLE_SOURCE, main as verify_inmarket_candles
from scripts.rc6_history_import_source_reported import _source_store
from scripts.porota_actions_release import promotion_source
from scripts.porota_build_deploy_bundle_v2 import build_bundle
from scripts.porota_predeploy_impact import classify
from scripts.porota_testing_scope import RELEASE_BLOCKED, TESTING_ONLY_MARKER


AT = datetime(2026, 11, 24, 14, 30, tzinfo=timezone.utc)
GGAL = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
FAMILIES = (
    GGAL,
    ("AAPL", "CEDEARS", "BYMA", "ARS", "A-24HS"),
    ("QAETF", "ETFS", "BYMA", "ARS", "A-24HS"),
    ("AL30", "BONOS", "BYMA", "ARS", "A-24HS"),
    ("QALETRA", "LETRAS", "BYMA", "ARS", "A-24HS"),
    ("YMCJO", "OBLIGACIONES", "BYMA", "ARS", "A-24HS"),
    ("GFGC5000D", "OPCIONES", "BYMA", "ARS", "INMEDIATA"),
    ("DLR/NOV26", "FUTUROS", "A3", "ARS", "INMEDIATA"),
    ("PESOS1", "CAUCIONES", "BYMA", "ARS", "INMEDIATA"),
    ("IOLCAMA", "FCI", "BYMA", "ARS", "INMEDIATA"),
)
FAMILY_REASON = {
    "FUTUROS": "IOL_FUTURES_BOOK_UNVERIFIED",
    "CAUCIONES": "IOL_REPO_REFERENCE_MISSING",
    "FCI": "IOL_FUND_TERMS_AND_NAV_UNVERIFIED",
}


class ReplayHTTP:
    def __init__(self, identity):
        self.symbol, self.family, _, self.currency, term = identity
        self.term = "T1" if term == "A-24HS" else "T0"
        self.now = AT
        self.price = 100.0
        self.calls = []
        self.responses = {}
        self.queries = []
        self.overrides = {}
        self.reject = None

    def open(self, request, timeout):
        url = urlsplit(request.full_url)
        assert url.scheme == "https" and url.hostname == "api.iolinversiones.com"
        assert timeout == 8
        path = url.path.split("/")[-1]
        self.calls.append(path)
        self.queries.append((path, parse_qs(url.query)))
        if url.path == "/auth/token":
            assert request.get_method() == "POST"
            flow = json.loads(request.data)
            assert flow["grant_type"] in {"password", "refresh_token"}
            if flow["grant_type"] == "refresh_token":
                assert flow["refresh_token"] == "OFFHOST_REFRESH_ONLY_FIXTURE"
            row = {"access_token": "OFFHOST_ACCESS_ONLY_FIXTURE", "refresh_token": "OFFHOST_REFRESH_ONLY_FIXTURE",
                   "expires_in": 900}
        else:
            assert request.get_method() == "GET"
            assert request.get_header("Authorization") == "Bearer OFFHOST_ACCESS_ONLY_FIXTURE"
            if path == self.reject:
                raise HTTPError(request.full_url, 429, "fixture", {"Retry-After": "7"}, BytesIO())
            base = {"symbol": self.symbol, "market": "BCBA", "settlement_term": self.term}
            if path in self.responses:
                row = self.responses[path]
            elif url.path.startswith("/broker/assets/"):
                assert parse_qs(url.query) == {"market": ["BCBA"]}
                row = {**base, "currency": self.currency, "asset_type": self.family}
                if self.symbol == "MERV" and self.family == "ETFS":
                    row["units_per_lot"] = 1
            elif path in {"quote", "depth"}:
                assert parse_qs(url.query) == {"market": ["BCBA"], "term": [self.term]}
                row = {**base, "last_updated": (self.now - timedelta(seconds=1)).isoformat()}
                if path == "quote":
                    row.update(currency=self.currency, prices={"current": self.price}, volume={"shares": 100})
                else:
                    row.update(bids=[{"price": self.price - .1, "size": 10000}],
                               asks=[{"price": self.price + .1, "size": 10000}])
            elif path == "terms":
                row = [{"term_days": 1, "term_id": 10, "due_date": "2026-11-25", "min_amount": 1000}]
            elif path == "quotes":
                row = [{"bid": {"rate": 30, "amount": 100000}}]
            elif path == "bars":
                assert parse_qs(url.query) == {"market": ["BCBA"], "from": ["2026-11-23 00:00:00"],
                                                "to": ["2026-11-23 23:59:59"]}
                at = AT - timedelta(days=1)
                row = {"symbol": self.symbol, "market": "BCBA", "total_bars": 1, "bars": [
                    {"timestamp": int(at.timestamp()), "datetime": at.isoformat(), "open": 100,
                     "high": 102, "low": 99, "close": 101, "volume": 200}]}
            else:
                pytest.fail(f"unexpected fixture route {url.path}")
        if path in self.overrides:
            row.update(self.overrides[path])
        response = BytesIO(json.dumps({"data": row, "error": None}).encode())
        response.status = 200
        return response


def reader(tmp_path, identity=GGAL):
    transport = ReplayHTTP(identity)
    rest = IOLRestReadOnly(tmp_path / "iol-fixture", clock=lambda: transport.now.timestamp(),
                           opener=transport)
    # Credential acquisition is supplied by the private fixture. Auth, quote,
    # depth and asset still run through IOLRestReadOnly's real HTTP boundary.
    rest._credentials = lambda: {"grant_type": "password", "username": "offhost", "password": "fixture"}
    return IOLMarketReader(rest, trade_clock=lambda row: row["last_updated"],
                           clock=lambda: transport.now), transport


@contextmanager
def open_fixture_iol_gateway(tmp_path, tmp_path_factory, identity=GGAL, *, rate=None, collector_slots=0):
    market, transport = reader(tmp_path, identity)
    tick = {"monotonic": 0.0}

    def advance(seconds):
        tick["monotonic"] += seconds

    policy = CollectionPolicy() if rate is None else CollectionPolicy(
        max_calls_per_minute=rate, min_interval_seconds=60 / rate)
    market.rest.governor = RateGovernor(
        policy, clock=lambda: tick["monotonic"], sleep=advance, max_wait_seconds=1)
    directory = tmp_path_factory.mktemp("iol-socket")
    directory.chmod(0o700)
    server = IOLMarketGateway(market.rest, allowed={"scanner": (identity,), "exit_reader": (identity,)},
        socket_path=directory / "gateway.sock", supervisor_pid=os.getpid(), clock=lambda: transport.now,
        scheduled_references=bool(collector_slots), collector_slots_per_minute=collector_slots)

    class InProcessClient(IOLGatewayClient):
        def _request(self, packet, **kwargs):
            return server.dispatch(packet, peer_pid=os.getpid())

    thread = None
    if os.environ.get("POROTA_IOL_OFFHOST_IPC") == "1":
        server.start()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = IOLGatewayClient(socket_path=server.socket_path, timeout_seconds=5)
    else:
        server.start_native_priority_router()
        client = InProcessClient(socket_path=server.socket_path)
    assert client.owner_status()["schema"] == CONTROL_SCHEMA
    try:
        yield server, client, transport, advance
    finally:
        if thread is not None:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()
        server.close()


@pytest.fixture
def iol_gateway(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as gateway:
        yield gateway


def test_iol_paper_deploy_defaults_to_auto_and_respects_an_explicit_override():
    from scripts.porota_rootless_host import Hold, runtime_environments

    dashboard = {"DASHBOARD_ACCESS_TOKEN": "offhost-dashboard"}
    observer, dashboard_env = runtime_environments({}, dashboard, "a" * 40, "b" * 40, provider="IOL_REST")
    for environment in (observer, dashboard_env):
        assert environment["PAPER_SPOT_CARRY_POLICY"] == "RISK_CHECKED_NEXT_SESSION"
        assert environment["PAPER_EOD_POLICY"] == "FORCE_CLOSE"
    assert observer["POROTA_IOL_READS_PER_MINUTE"] == "AUTO"
    assert observer["REAL_ORDER_CAPABILITY"] == "BLOCKED"
    assert "POROTA_IOL_READS_PER_MINUTE" not in dashboard_env
    override, _ = runtime_environments({"POROTA_IOL_READS_PER_MINUTE": "40"}, dashboard,
                                      "a" * 40, "b" * 40, provider="IOL_REST")
    assert override["POROTA_IOL_READS_PER_MINUTE"] == "40"
    with pytest.raises(Hold, match="IOL_MARKET_READ_BUDGET_INVALID"):
        runtime_environments({"POROTA_IOL_READS_PER_MINUTE": "0"}, dashboard,
                             "a" * 40, "b" * 40, provider="IOL_REST")


def register(client, role, pid=None):
    pid = os.getpid() if pid is None else pid
    registration = client.register_client(role, pid=pid, proc_starttime=ReadOnlyUnixFeedServer.process_starttime(pid))
    assert registration["registered_role"] == role


def test_runtime_iol_profile_starts_local_workers_without_ppi(tmp_path, monkeypatch):
    import bv_paper_runtime as runtime
    from scripts.porota_rootless_host import runtime_environments

    database = tmp_path / "paper.db"
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "0")
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(database))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    retired_env = {"POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE": "1", "POROTA_RC6_SHADOW_ISOLATED": "1"}
    observer, dashboard = runtime_environments(retired_env, {"DASHBOARD_ACCESS_TOKEN": "fixture", **retired_env},
                                               "a"*40, "b"*40, provider="IOL_REST")
    assert not (retired_env.keys() & observer.keys() or retired_env.keys() & dashboard.keys())
    assert observer["PAPER_ECONOMIC_GATE_MODE"] == dashboard["PAPER_ECONOMIC_GATE_MODE"] == "REPORT_ONLY"
    monkeypatch.setenv("POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE", "1")
    monkeypatch.setenv("POROTA_PPI_DIRECT_REST_RECOVERY", "1")
    monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
    monkeypatch.setenv("PAPER_CAUCION_SWEEP_MODE", "ACTIVE_PAPER")
    monkeypatch.setenv("POROTA_RC6_SHADOW_ISOLATED", "0")
    monkeypatch.setattr(runtime.signal, "signal", lambda *_: None)
    controller = {}

    def inspect_clock(store, children, _stop):
        controller.update(children.commands)
        assert store.path == str(database)
        assert children.gateway_role == "iol_gateway"

    monkeypatch.setattr(runtime, "run_clock", inspect_clock)
    assert runtime.main([]) == 0
    operative = {"iol_gateway", "scanner", "exit_reader", "paper_operational_selector",
                 "candles", "notifications", "intraday_scalping", "caucion_cash_sweep"}
    assert set(controller) == operative
    assert controller["iol_gateway"][-1] == "--iol-gateway-worker"
    assert controller["paper_operational_selector"][-1] == "--paper-operational-selector"
    assert controller["exit_reader"][-1] == "--exit-reader"
    # The retired toggles cannot alter the native worker composition.
    # Selection and exit keep their own PAPER authorities.
    monkeypatch.setenv("POROTA_RC6_SHADOW_ISOLATED", "1")
    controller.clear()
    assert runtime.main([]) == 0
    assert set(controller) == operative
    assert controller["paper_operational_selector"][-1] == "--paper-operational-selector"
    assert controller["exit_reader"][-1] == "--exit-reader"
    with pytest.raises(ValueError, match="RC6_WORKER_MARKET_PROVIDER_MISMATCH"):
        runtime.main(["--ppi-gateway-worker"])
    for role in ("--dynamic-shadow-worker", "--performance-worker"):
        with pytest.raises(ValueError, match="Argumentos desconocidos"):
            runtime.main([role])
    with PaperStore(str(database)).connect() as connection:
        assert tuple(connection.execute("SELECT mode,real_orders_sent FROM observer_state").fetchone()) == (
            "PRODUCTION_PAPER", 0)


def test_iol_workers_observe_samples_and_hold_unqualified_cauciones(tmp_path, monkeypatch):
    import bv_paper_runtime as runtime
    import cf_intraday_scalping as scalping
    import di_caucion_cash_sweep_runtime_hf6 as cauciones
    import rc6_ppi_gateway_reader_adapter as ppi

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
    monkeypatch.setenv("PAPER_CAUCION_SWEEP_MODE", "ACTIVE_PAPER")
    monkeypatch.setattr(runtime, "broker_from_environment",
                        lambda *a, **kw: pytest.fail("IOL observation constructed a broker"))
    monkeypatch.setattr(ppi, "connect_paper_gateway_reader",
                        lambda *a, **kw: pytest.fail("IOL observation opened PPI"))
    store = PaperStore(str(tmp_path / "paper.db"))
    market, transport = reader(tmp_path, GGAL)
    assert record_iol_trade_sample(store, market.observe(GGAL), as_of=AT)
    initial_calls = list(transport.calls)

    class ObserveOneCycle(Event):
        def __init__(self, table):
            super().__init__()
            self.table = table
            self.row = None

        def wait(self, timeout=None):
            with store.connect() as conn:
                self.row = dict(conn.execute(f"SELECT * FROM {self.table} WHERE id=1").fetchone())
            self.set()
            return True

    scalp = ObserveOneCycle("intraday_scalping_worker_state")
    scalping.run_worker(store, scalp, clock_fn=lambda: AT)
    assert (scalp.row["state"], scalp.row["selected"], scalp.row["successful"],
            scalp.row["candidates"]) == ("OBSERVING_IOL", 1, 1, 0)
    assert "IOL_INTERVAL_VOLUME_UNVERIFIED" in scalp.row["detail"]

    sweep = ObserveOneCycle("paper_caucion_cash_sweep_state")
    cutoff = cauciones.paper_schedule(AT)["order_cutoff_at"]
    cauciones.run_worker(store, sweep, clock_fn=lambda: cutoff - timedelta(minutes=1))
    assert (sweep.row["state"], sweep.row["code"], sweep.row["real_orders_sent"]) == (
        "HOLD", "IOL_REPO_REFERENCE_MISSING", 0)
    assert transport.calls == initial_calls
    cauciones.run_worker(store, ObserveOneCycle("paper_caucion_cash_sweep_state"),
                         clock_fn=lambda: cutoff - timedelta(seconds=30))
    cauciones.run_worker(store, ObserveOneCycle("paper_caucion_cash_sweep_state"),
                         clock_fn=lambda: cutoff)
    with store.connect() as conn:
        attempts = conn.execute("""SELECT status,code FROM paper_caucion_cash_sweep_attempts""").fetchall()
        assert [tuple(row) for row in attempts] == [("HOLD", "IOL_REPO_REFERENCE_MISSING")]
        assert conn.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM paper_cauciones").fetchone()[0] == 0


def test_runtime_parent_registers_iol_scanner_and_exit_on_owner_rotation(tmp_path, monkeypatch, iol_gateway):
    import bv_paper_runtime as runtime
    import rc6_iol_market_gateway as gateway
    from rc6_readonly_unix_transport import SharedFeedUnavailable

    server, client, transport, _advance = iol_gateway
    monkeypatch.setattr(runtime, "database_path", lambda: tmp_path / "paper.db")
    monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _database: server.socket_path)
    monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
    pid = os.getpid()

    class Child:
        def poll(self):
            return None

    processes = {role: Child() for role in ("iol_gateway", "scanner", "exit_reader")}
    for process in processes.values():
        process.pid = pid
    children = runtime.ChildProcesses({role: [] for role in processes})
    children.processes.update(processes)
    children._register_gateway_clients(0)
    starttime = ReadOnlyUnixFeedServer.process_starttime(pid)
    registered = {role: {"pid": pid, "proc_starttime": starttime}
                  for role in ("scanner", "exit_reader")}
    assert client.owner_status()["registered_clients"] == registered
    scanner = gateway.connect_iol_gateway_reader(tmp_path / "paper.db", consumer="scanner")
    assert scanner.metrics["wire_attempts"] == 0
    assert scanner.metrics["authenticated"] is False

    # A fresh owner generation has no inherited registrations or client pin.
    server._generation = "b" * 64
    server._registered_clients.clear()
    with pytest.raises(SharedFeedUnavailable, match="GATEWAY_OWNER_CHANGED"):
        _ = scanner.metrics
    children._register_gateway_clients(16)
    scanner = gateway.connect_iol_gateway_reader(tmp_path / "paper.db", consumer="scanner")
    assert scanner.metrics["registered_clients"] == registered
    assert scanner.metrics["session_generation"] == "b" * 64
    assert transport.calls == []


def test_iol_profile_rejects_legacy_provider_commands_before_gateway_attach(tmp_path, monkeypatch):
    import bf_production_paper_observer as observer
    import rc6_ppi_gateway_reader_adapter as ppi

    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(ppi, "connect_paper_gateway_reader",
                        lambda *a, **kw: pytest.fail("unexpected PPI gateway attach"))
    commands = ["LOGIN_AND_SYNC", observer._PPI_OPEN_COMMAND_PREFIX + "probe",
                observer._PPI_POSTCLOSE_COMMAND_PREFIX + "probe"]
    with store.connect() as connection:
        connection.executemany("INSERT INTO observer_commands(command,status,created_at)"
                               " VALUES (?,'QUEUED',?)", ((name, AT.isoformat()) for name in commands))
    for name in commands:
        command = observer._claim_command(store)
        assert command[1] == name
        assert observer._run_command(store, None, command) is None
    with store.connect() as connection:
        rows = connection.execute("SELECT status,result FROM observer_commands ORDER BY id").fetchall()
    assert [tuple(row) for row in rows] == [("NOT_APPLICABLE", "IOL_REST_PROFILE_PPI_COMMAND_RETIRED")] * 3


def test_iol_scanner_phases_use_only_iol_and_hold_unqualified_trade_clock(tmp_path, monkeypatch, iol_gateway):
    import bf_production_paper_observer as observer
    import bu_instrument_catalog as catalog
    import rc6_iol_market_gateway as gateway
    import rc6_ppi_gateway_reader_adapter as ppi
    from tests.test_rc6_ppi_gateway_family_ready import ReplayClock

    server, client, transport, _advance = iol_gateway
    # Native settlement and one-unit economics are separate from a last-trade
    # timestamp. Satisfy the current asset guard without adding trade evidence,
    # so the historical fixture still exercises the intended trade-clock HOLD.
    transport.overrides[GGAL[0]] = {"default_settlement_term": "T1", "units_per_lot": 1}
    register(client, "scanner")
    monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _database: server.socket_path)
    monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_PPI_DIRECT_REST_RECOVERY", "1")
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "0")
    monkeypatch.setattr(observer, "DB_PATH", str(tmp_path / "paper.db"))
    monkeypatch.setattr(observer, "STOP", False)
    monkeypatch.setattr(observer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(observer.operations, "service_tick", lambda *_: None)
    monkeypatch.setattr(observer, "_public_probe", lambda *a, **kw: None)
    monkeypatch.setattr(observer, "_publish_economic_report_health", lambda *_: None)

    def unexpected_ppi(*args, **kwargs):
        pytest.fail("the IOL scanner reached a legacy PPI operation")

    monkeypatch.setattr(ppi, "connect_paper_gateway_reader", unexpected_ppi)
    for operation in ("_daily_sync", "_background_ingest", "_discover_native_settlements",
                      "_periodic_complementary_reconcile"):
        monkeypatch.setattr(observer, operation, unexpected_ppi)
    phases = ["CLOSED", "PREOPEN", "OPEN"]
    monkeypatch.setattr(observer, "_market_phase", lambda: phases[0])
    request = (GGAL[0], GGAL[1], GGAL[4])
    monkeypatch.setattr(catalog, "datetime", ReplayClock)
    monkeypatch.setattr(observer, "now_iso", lambda: transport.now.isoformat())
    store = observer.runtime_store(observer.DB_PATH)
    observer._support_schema(store)
    with store.connect() as db:
        primary = catalog.normalize_record(
            {"ticker": GGAL[0], "type": GGAL[1], "market": GGAL[2], "currency": GGAL[3],
             "_discovery_source": "PPI_PRIMARY"}, GGAL[4], AT.isoformat(), "OFFHOST_PPI_IDENTITY_FIXTURE")
        catalog.persist(db, primary)
        catalog.sync_candidate_universe(db, AT.isoformat())

    def finish_phase(_seconds):
        phases.pop(0)
        if not phases:
            observer.STOP = True

    def readiness(_store, **_kw):
        plan = {"catalog_status": "AVAILABLE", "read_scopes": [
            {"request": request, "identity": GGAL, "priority": "HOT"}]}
        return {}, [request], 1, 0, 0, {"active_plan": plan}

    monkeypatch.setattr(observer, "_runtime_readiness", readiness)
    monkeypatch.setattr(observer, "time", SimpleNamespace(
        **{name: getattr(observer.time, name) for name in ("time", "monotonic", "perf_counter")},
        sleep=finish_phase))

    assert observer.run() == 0
    assert transport.calls == ["token", "GGAL", "quote"]
    store = PaperStore(observer.DB_PATH)
    assert not store.open_positions()
    with store.connect() as connection:
        auth, count = connection.execute("SELECT ppi_auth,real_orders_sent FROM observer_state").fetchone()
        events = connection.execute("SELECT detail FROM paper_events WHERE event_type='DATA_ERROR'").fetchall()
    assert (auth, count) == ("NOT_ATTEMPTED", 0)
    assert [row[0] for row in events] == ["GGAL: IOL_LAST_TRADE_CLOCK_UNVERIFIED"]


@pytest.mark.parametrize(("seconds", "opened_count", "owner_budget", "batch_limit", "selected_count"), [
    (60, 0, None, 12, 12), (60, 2, None, 0, 0), (30, 0, None, 6, 6), (60, 21, None, 0, 0),
    # This fixed fixture has no eligible candidate for the distinct cold slot.
    (30, 1, 120, 15, 14), (30, 2, 120, 11, 10),
])
def test_iol_scanner_plan_respects_wire_limit_and_leaves_room_for_exit(
        tmp_path, monkeypatch, seconds, opened_count, owner_budget, batch_limit, selected_count):
    import bf_production_paper_observer as observer
    from be_paper_engine import PaperStore
    from iol_market_collector_rc6 import CollectionPolicy, RateGovernor

    keys = [(f"TEST{i}", "ACCIONES", GGAL[2], GGAL[3], GGAL[4]) for i in range(64)]
    store = PaperStore(tmp_path / "wire-budget.sqlite")
    with store.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS universe_cycle_metrics(cursor_after, detail, id)")
    opened = [
        {"symbol": key[0], "asset_class": key[1], "settlement": key[4]}
        for key in keys[:opened_count]
    ]
    monkeypatch.setattr(store, "open_positions", lambda: opened)
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *_, **__: keys)
    monkeypatch.setattr(observer, "INTERVAL", seconds)
    monkeypatch.setattr(observer, "ACTIVE_SYMBOL_LIMIT", 20)
    monkeypatch.setattr(observer, "SIGNAL_MIN_SAMPLES", 6)
    monkeypatch.setattr(observer, "SIGNAL_WINDOW_MINUTES", 90)
    monkeypatch.setattr(observer, "now_iso", lambda: AT.isoformat())

    metrics = None
    if owner_budget is not None:
        policy = CollectionPolicy(max_calls_per_minute=owner_budget, min_interval_seconds=60 / owner_budget)
        policy.validate()
        metrics = {"wire_budget": RateGovernor(policy).snapshot(reserved_exit=4, reserved_auth=1)}
    selected, eligible, _, _, plan = observer._cycle_plan(store, iol=True, iol_metrics=metrics)

    budget = plan["iol_rest_budget"]
    assert eligible == len(keys)
    assert budget["calls_per_minute"] == (owner_budget or CollectionPolicy().max_calls_per_minute)
    assert budget["scanner_batch_limit"] == batch_limit
    assert len(selected) == selected_count <= batch_limit
    opened_requests = tuple((key[0], key[1], key[4]) for key in keys[:min(opened_count, batch_limit)])
    assert selected[:opened_count] == opened_requests
    assert set(map(tuple, plan["cold"])).isdisjoint(map(tuple, plan["opening_identities"]))
    if batch_limit:
        planned_calls = batch_limit * budget["scanner_calls_per_instrument"] * budget["batches_per_minute"]
        assert planned_calls + budget["planned_exit_calls"] + 1 <= budget["calls_per_minute"]
    else:
        assert not plan["opening_identities"]


@pytest.mark.parametrize("identity", FAMILIES, ids=[case[1] for case in FAMILIES])
def test_iol_family_contract(identity, tmp_path):
    market, transport = reader(tmp_path, identity)
    family = identity[1]
    if family in FAMILY_REASON:
        with pytest.raises(IOLRestError, match="IOL_MARKET_IDENTITY_UNSUPPORTED"):
            market.observe(identity)
        assert transport.calls == []
        if family == "CAUCIONES":
            rates = market.rest.call("get_caucion_rates", {"currency": "ARS", "caucion_type": "colocadora"})
            assert rates["rates"][0]["reference_only"] is True
        elif family == "FCI":
            asset = market.rest.call("get_asset_info", {"market": "BCBA", "symbol": identity[0]})
            assert asset["type"] == "FCI" and asset["currency"] == "ARS"
        return

    if family == "OPCIONES":
        market.gateway_evidence = True
        transport.overrides["quote"] = {TRADE_EVIDENCE: option_trade_evidence(identity, transport)}
    sampled = market.observe(identity)
    quote = sampled.quote
    assert (quote.symbol, quote.asset_class, quote.market, quote.currency, quote.settlement) == identity
    assert quote.time_error(AT.isoformat(), require_trade=True) == ""
    assert sampled.current.provider_at == quote.trade_at
    assert sampled.book.provider_at == quote.book_at
    assert sampled.current.data_sha256 != sampled.book.data_sha256
    assert transport.calls == ["token", identity[0], "quote", "depth"]
    store = PaperStore(str(tmp_path / "sample.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    assert record_iol_trade_sample(store, sampled, as_of=AT.isoformat())
    assert not record_iol_trade_sample(store, sampled, as_of=AT.isoformat())
    SampleMaterializer(store).tick(AT + timedelta(minutes=5))
    with store.connect() as db:
        rows = db.execute("""SELECT s.identity_json, v.body_json FROM candle_series s
            JOIN candle_versions v USING(series_id) ORDER BY s.identity_json""").fetchall()
    sources = {json.loads(row[0])["source"] for row in rows}
    assert sources == {"IOL_REST_TRADE_SAMPLE"}
    assert {json.loads(row[0])["resolution"] for row in rows} == {"1m", "5m"}
    assert all(json.loads(row[1])["quality"] == "SAMPLED" and json.loads(row[1])["volume"] is None
               for row in rows)


def option_trade_evidence(identity, transport):
    key = iol_trade_stream_key(identity)
    assert key == (identity[0], "BCBA", "T1")
    trade_at = transport.now - timedelta(seconds=3)
    event = {"type": "T", "code": 200, "msg": {
        "S": key[0], "M": key[1], "T": key[2], "P": transport.price, "X": 100, "D": trade_at.isoformat()}}
    wire, sample = last_trade(event, trade_at + timedelta(seconds=1))
    assert wire == key
    return {**sample, "identity": list(identity), "gateway_generation": "a" * 64,
            "quote_received_at": transport.now.isoformat()}


@pytest.mark.parametrize(("failure", "reason"), [
    ("no_sample", "IOL_LAST_TRADE_CLOCK_UNVERIFIED"),
    ("transport_t0", "IOL_OPTION_STREAM_TRANSPORT_UNVERIFIED"),
    ("transport_other_series", "IOL_OPTION_STREAM_TRANSPORT_UNVERIFIED"),
    ("rest_quote_t1", "IOL_MARKET_IDENTITY_MISMATCH"),
    ("rest_depth_t1", "IOL_MARKET_IDENTITY_MISMATCH"),
    ("economic_t1", "IOL_MARKET_IDENTITY_UNSUPPORTED"),
    ("dollar_asset", "IOL_ASSET_CURRENCY_UNVERIFIED"),
])
def test_option_stream_cannot_relabel_another_contract_or_rest_term(tmp_path, failure, reason):
    identity = next(case for case in FAMILIES if case[1] == "OPCIONES")
    market, transport = reader(tmp_path, identity)
    market.gateway_evidence = True
    evidence = option_trade_evidence(identity, transport)
    transport.overrides["quote"] = {TRADE_EVIDENCE: evidence}
    if failure == "no_sample":
        transport.overrides.clear()
    elif failure == "transport_t0":
        evidence["transport_key"][-1] = "T0"
    elif failure == "transport_other_series":
        evidence["transport_key"][0] = "GFGC6000D"
    elif failure == "rest_quote_t1":
        transport.overrides["quote"]["settlement_term"] = "T1"
    elif failure == "rest_depth_t1":
        transport.overrides["depth"] = {"settlement_term": "T1"}
    elif failure == "economic_t1":
        identity = (*identity[:-1], "A-24HS")
    elif failure == "dollar_asset":
        transport.overrides[identity[0]] = {"currency": "USD"}
    with pytest.raises(IOLRestError, match=reason):
        market.observe(identity)


def test_local_etf_reference_bootstraps_read_scope_and_holds_until_cost_is_attributed(
        tmp_path, tmp_path_factory, monkeypatch):
    import bf_production_paper_observer as observer
    import bu_instrument_catalog as catalog
    from bv_paper_runtime import _make_iol_gateway_owner
    from rc6_performance.costs import MERV_LISTING_KNOWN_AT

    identity = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    request = identity[0], identity[1], identity[-1]
    store = PaperStore(str(tmp_path / "etf-paper.db"))
    observer._support_schema(store)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(observer, "now_iso", lambda: AT.isoformat())
    assert not catalog.iol_spot_catalog(store, now=AT)
    assert identity in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    # The deterministic fixture is in an open BYMA session; production's
    # wall clock can be closed and must remain dormant at startup.
    owner = _make_iol_gateway_owner(store, tmp_path / "native" / "market.sock", at=AT)
    assert owner.catalog_projection_mode == "FULL"
    assert identity in owner.allowed["scanner"]
    closed = _make_iol_gateway_owner(store, tmp_path / "closed" / "market.sock",
                                     at=AT + timedelta(days=4))
    assert closed.catalog_projection_mode == "DORMANT_EXIT_ONLY"
    assert not closed.allowed["scanner"]
    assert identity in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, identity) as (server, client, transport, _):
        register(client, "scanner")
        evidence = {"trade_at": (transport.now - timedelta(seconds=3)).isoformat(),
                    "received_at": (transport.now - timedelta(seconds=2)).isoformat(),
                    "price": str(transport.price), "shares": "100"}
        server.trade_stream = SimpleNamespace(
            want=lambda key: None, observation=lambda key: (evidence, ""), state="SUBSCRIBED")
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
        market = observer._read_iol_scanner_quote(
            scanner, store, request=request, identity=identity, priority="DISCOVERY",
            catalog_read_error=False, persist_iol=True)
    assert market.monetary_identity() == ("ARS", "BYMA")
    assert market.opening_block_reason == "IOL_ETF_EXECUTION_TARIFF_UNVERIFIED"
    assert transport.calls == ["token", "MERV", "quote", "depth"]
    with store.connect() as connection:
        observed = connection.execute("""SELECT status,capability,metadata_json,last_seen_at
            FROM financial_instrument_catalog WHERE ticker='MERV'""").fetchone()
        assert tuple(observed[:2]) == ("OBSERVED_REFERENCE", "IOL_ETF_EXECUTION_TARIFF_UNVERIFIED")
        metadata = json.loads(observed[2])
        assert metadata["iol_book_sha256"] and metadata["iol_market_received_at"] == AT.isoformat()
        assert observed[3] == MERV_LISTING_KNOWN_AT
        assert connection.execute("SELECT asset_received_at FROM iol_catalog_receipts WHERE ticker='MERV'").fetchone()[0] == (
            AT.isoformat(timespec="microseconds"))
        assert connection.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0


def test_iol_catalog_does_not_load_metadata_for_ineligible_ledger_rows(tmp_path, monkeypatch):
    import bf_production_paper_observer as observer
    import bu_instrument_catalog as catalog

    store = PaperStore(str(tmp_path / "iol-catalog.db"))
    observer._support_schema(store)
    now = AT.isoformat()
    states = (
        ("IOL_EQ", "ACCIONES", "AVAILABLE", 0, "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"),
        ("IOL_HOLD", "ACCIONES", "AVAILABLE", 0, "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED;IDENTITY_INCOMPLETE"),
        ("IOL_FI", "BONOS", "AVAILABLE", 1, "READY_PAPER_SPOT"),
        ("IOL_UNREADY_FI", "BONOS", "AVAILABLE", 0, "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"),
        ("IOL_PAUSED", "ACCIONES", "PAUSED_EXPLICIT", 0, "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"),
        ("IOL_AMBIGUOUS", "ACCIONES", "AVAILABLE", 1, "READY_PAPER_SPOT"),
    )
    with store.connect() as connection:
        catalog.sync_candidate_universe(connection, now)
        for ticker, family, status, allowed, detail in states:
            key = (ticker, family, "BYMA", "ARS", "A-24HS")
            raw = {"ticker": ticker, "type": family, "market": "BYMA", "currency": "ARS", "_discovery_source": "PPI_PRIMARY"}
            connection.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                               (*key, "REQUEST_CANDIDATE", "", now, "TEST", "AVAILABLE", "READY_PAPER_SPOT", json.dumps(raw)))
            connection.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",
                               (*key, allowed, status, detail, now))
        connection.execute("""INSERT INTO financial_instrument_catalog VALUES
            ('IOL_AMBIGUOUS','ACCIONES','BYMA','USD','INMEDIATA','REQUEST_CANDIDATE','','2026-12-04','TEST',
            'STALE','READY_PAPER_SPOT','{}')""")
    inspected = set()
    primary = catalog._iol_spot_primary

    def count_primary(record):
        inspected.add(record["ticker"])
        return primary(record)

    monkeypatch.setattr(catalog, "_iol_spot_primary", count_primary)
    result = catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    assert {key[0] for key in result if key[0].startswith("IOL_")} == {"IOL_EQ", "IOL_FI"}
    assert inspected == {"IOL_EQ", "IOL_HOLD", "IOL_FI"}
    exact = ("IOL_AMBIGUOUS", "ACCIONES", "BYMA", "ARS", "A-24HS")
    assert not catalog.iol_spot_catalog(store, now=AT, identity=exact, include_contracts=True)


def test_iol_inmarket_candle_evidence_binds_both_frames_to_receipts(tmp_path, monkeypatch):
    path = tmp_path / "sample.db"
    store = PaperStore(str(path))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    market, _ = reader(tmp_path, GGAL)
    sampled = market.observe(GGAL)
    assert record_iol_trade_sample(store, sampled, as_of=AT.isoformat())
    observed = (AT + timedelta(minutes=5)).isoformat()
    materialized = SampleMaterializer(store).tick(observed)
    assert (materialized["versions"], materialized["cursor"]) == (2, 0)
    result_path = tmp_path / "evidence.json"
    args = ["verify-candles", "--baseline-cursor", "0", "--observed-at", observed,
            "--db-path", str(path), "--summary-path", str(result_path)]
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit) as source_error:
        verify_inmarket_candles()
    assert source_error.value.code == 2
    assert not result_path.exists()
    # The historical PPI comparison is explicit, date-bounded and archive-only.
    monkeypatch.setattr(sys, "argv", args + ["--sample-source", PPI_SAMPLE_SOURCE])
    # Finish fixture writes and keep a connection open so last-close
    # checkpointing cannot change the SQLite file during the read-only probe.
    with closing(store.connect()) as writer:
        assert tuple(writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()) == (0, 0, 0)
        wal = Path(str(path) + "-wal")
        before = (path.read_bytes(), wal.read_bytes())
        assert verify_inmarket_candles() == 1
        assert not json.loads(result_path.read_text())["checks"]["cursor_strictly_advanced"]
        monkeypatch.setattr(sys, "argv", args + ["--sample-source", IOL_SAMPLE_SOURCE])
        assert verify_inmarket_candles() == 0
        result = json.loads(result_path.read_text())
        assert result["source"] == "porota-rc6-candle-inmarket-iol-evidence"
        assert result["iol_sampled_progress"] == {
            "identity": list(GGAL), "known_at_by_resolution": {"1m": observed, "5m": observed},
        }
        assert not result["guarded_current_sampled_progress"]
        assert (path.read_bytes(), wal.read_bytes()) == before
    with store.connect() as db:
        db.execute("UPDATE candle_worker_state SET cursor=5")
        db.execute("UPDATE candle_samples SET snapshot_id=0 WHERE series_id IN "
                   "(SELECT series_id FROM candle_series WHERE json_extract(identity_json,'$.resolution')='5m')")
    assert verify_inmarket_candles() == 1
    result = json.loads(result_path.read_text())
    assert result["current_cursor"] > result["baseline_cursor"]
    assert not result["checks"]["iol_receipts_both_resolutions"]
    assert not result["iol_sampled_progress"]


def test_iol_candle_receipt_survives_one_sqlite_writer_conflict(tmp_path, monkeypatch):
    import bl_candle_engine as candles

    store = PaperStore(str(tmp_path / "sample.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    market, _ = reader(tmp_path, GGAL)
    observation = market.observe(GGAL)
    with closing(sqlite3.connect(store.path, timeout=0)) as writer, closing(
            sqlite3.connect(store.path, timeout=0)) as contender:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError) as blocked:
            contender.execute("BEGIN IMMEDIATE")
        writer.rollback()
    assert blocked.value.sqlite_errorcode == sqlite3.SQLITE_BUSY

    real_record = candles._record_sampled_trade
    attempts = []

    def record(*args, **kwargs):
        attempts.append(kwargs["receipt_id"])
        if len(attempts) == 1:
            raise blocked.value
        return real_record(*args, **kwargs)

    monkeypatch.setattr(candles, "_record_sampled_trade", record)
    assert record_iol_trade_sample(store, observation, as_of=AT)
    assert attempts == [observation.current.data_sha256] * 2
    assert not record_iol_trade_sample(store, observation, as_of=AT)
    with closing(store.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM historical_raw_archive").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM candle_samples").fetchone()[0] == 2


def test_iol_quote_keeps_both_candle_samples_after_the_old_writer_wait(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "sample.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    market, _ = reader(tmp_path, GGAL)
    observation = market.observe(GGAL)
    insert_started = Event()
    connect = store.connect

    def traced_connect():
        connection = connect()

        def trace(statement):
            if statement.lstrip().startswith("INSERT INTO market_snapshots"):
                insert_started.set()

        connection.set_trace_callback(trace)
        return connection

    with closing(sqlite3.connect(store.path, check_same_thread=False)) as writer:
        writer.execute("BEGIN IMMEDIATE")

        def release_writer():
            if insert_started.wait(3):
                # This exceeds the former independent sample's two 250 ms waits.
                time.sleep(.65)
            writer.rollback()

        release = Thread(target=release_writer)
        release.start()
        try:
            monkeypatch.setattr(store, "connect", traced_connect)
            store.add_quote(observation.quote, iol_candle_observation=observation, iol_sample_as_of=AT)
        finally:
            insert_started.set()
            release.join()

    store.add_quote(observation.quote, iol_candle_observation=observation, iol_sample_as_of=AT)
    with closing(store.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM historical_raw_archive").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM candle_samples").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM candle_dirty").fetchone()[0] == 2
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_iol_candle_failure_rolls_back_samples_and_keeps_quote(tmp_path, monkeypatch):
    import bl_candle_engine as candles

    store = PaperStore(str(tmp_path / "sample.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    market, _ = reader(tmp_path, GGAL)
    observation = market.observe(GGAL)
    insert = candles._insert_sampled_trade

    def reject_after_insert(*args, **kwargs):
        assert insert(*args, **kwargs)
        raise ValueError("IOL_CANDLE_FIXTURE_REJECTION")

    monkeypatch.setattr(candles, "_insert_sampled_trade", reject_after_insert)
    store.add_quote(observation.quote, iol_candle_observation=observation, iol_sample_as_of=AT.isoformat())
    with closing(store.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 1
        for table in ("historical_raw_archive", "candle_samples", "candle_dirty"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        row = db.execute("SELECT detail FROM paper_events WHERE event_type='IOL_CANDLE_TRADE_SAMPLE_HOLD'").fetchone()
        assert row[0] == "GGAL: ValueError"


def test_iol_local_eod_archive_does_not_certify_postclose_provider(tmp_path, monkeypatch):
    from bf_production_paper_observer import _support_schema
    from cg_paper_workspace import artifact_root
    from rc6_decision_evidence_report import publish
    from rc6_local_eod_history import RESERVE, consolidate
    from rc6_postclose_review import build_review
    from rc6_postclose_source_contract import PENDING, postclose_eod_receipt
    from rc6_snapshot import build_snapshot, write_snapshot

    database = tmp_path / "paper.db"
    history = tmp_path / "local-eod.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(database))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    scratch = artifact_root(database) / "sqlite-read-scratch"
    scratch.mkdir(mode=0o700, parents=True)
    store = PaperStore(str(database))
    _support_schema(store)
    market, _ = reader(tmp_path, GGAL)
    preopen = AT.replace(hour=13, minute=16)
    postclose = AT.replace(hour=22, minute=30)
    assert record_iol_trade_sample(store, market.observe(GGAL), as_of=AT.isoformat())
    assert SampleMaterializer(store).tick(AT + timedelta(minutes=5))["versions"] == 2
    store.state(session_state="MARKET_CLOSED", heartbeat_at=postclose.isoformat())
    with store.connect() as db:
        state = dict(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())
    source = database.read_bytes()
    assert build_snapshot("preopen", preopen, {"state": state})["status"] == "VERIFIED"
    archive = consolidate(database, history, as_of=postclose, free_bytes=RESERVE)
    assert (archive["state"], archive["imported"], archive["provider_requests"]) == ("LOCAL_EOD_READY", 2, 0)
    receipt = postclose_eod_receipt(postclose, db_path=database)
    assert (receipt["source"], receipt["reason"]) == ("IOL_REST", "IOL_EOD_SOURCE_NOT_ATTESTED")
    snapshot = build_snapshot("postclose", postclose, {"state": state}, eod_source=receipt)
    assert snapshot["status"] == PENDING and snapshot["paper_safety_status"] == "VERIFIED"
    assert build_review(snapshot, postclose)["status"] == PENDING
    target = tmp_path / "snapshot.json"
    write_snapshot(snapshot, target)
    report = publish(root=tmp_path / "reports", postclose=True, snapshot_path=target, source_at=postclose)
    assert report["projection_status"] == "VERIFIED_PRIVATE_SOURCE"
    assert report["postclose_report_status"] == PENDING
    assert snapshot["real_orders_sent"] == 0
    assert database.read_bytes() == source


@pytest.mark.parametrize("reference_age_days", (0, 15))
def test_ggal_paper_ledger_and_exit(tmp_path, monkeypatch, iol_gateway, reference_age_days):
    replay_iol_spot_paper(tmp_path, monkeypatch, iol_gateway, GGAL,
                          reference_age_days=reference_age_days)


def replay_iol_spot_paper(tmp_path, monkeypatch, gateway, identity, *, price_scale=1.0, reference_age_days=0):
    import bf_production_paper_observer as observer
    import bu_instrument_catalog as catalog
    from bq_exit_policy import PaperSessionPolicy
    from bv_paper_runtime import _collect_iol_exit_round
    from rc6_dynamic_universe.common import digest
    from rc6_dynamic_universe.orchestrator import EnginePolicy, UniverseOrchestrator
    from rc6_dynamic_universe.runtime import read_runtime
    from rc6_iol_trade_stream import last_trade
    import rc6_paper_admission_gate as admission
    from rc6_paper_admission_gate import paper_admission_guard
    from tests.test_rc6_ppi_gateway_family_ready import ReplayClock, _preopen

    ticker, family, market, currency, term = identity
    server, client, transport, advance = gateway
    register(client, "scanner")
    register(client, "exit_reader")

    def trade_evidence(key):
        event = {"type": "T", "code": 200, "msg": {"S": ticker, "M": "BCBA", "T": transport.term,
                 "P": transport.price, "X": 100, "D": (transport.now - timedelta(seconds=3)).isoformat()}}
        wire, evidence = last_trade(event, transport.now - timedelta(seconds=2))
        assert key == wire
        return evidence

    server.trade_stream = SimpleNamespace(want=lambda key: None,
                                          observation=lambda key: (trade_evidence(key), ""), state="SUBSCRIBED")
    scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
    exit_reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: transport.now)
    store = PaperStore(str(tmp_path / "paper.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    observer._support_schema(store)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(ReplayClock, "value", AT)
    monkeypatch.setattr(catalog, "datetime", ReplayClock)
    monkeypatch.setattr(admission, "datetime", ReplayClock)
    monkeypatch.setattr(observer, "now_iso", lambda: transport.now.isoformat())
    _preopen(tmp_path, monkeypatch, iol=True)
    request = ticker, family, term
    assert request not in observer._runtime_readiness(store)[1]
    opening = AT.replace(hour=13, minute=30)
    checked_at = (opening - timedelta(days=reference_age_days, minutes=15)).isoformat()
    primary = catalog.normalize_record({
        "ticker": ticker, "type": family, "market": market, "currency": currency,
        "_discovery_source": "PPI_PRIMARY",
    }, term, checked_at, "OFFHOST_PPI_IDENTITY_FIXTURE")
    with store.connect() as db:
        catalog.persist(db, primary)
        catalog.sync_candidate_universe(db, checked_at)
    static = catalog.lookup(store, *request, market=market, currency=currency)
    assert static["_admission_reason"] == "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"
    assert identity in catalog.iol_spot_catalog(store, now=AT)
    if reference_age_days:
        assert catalog.quote_terms(static, now=AT)["opening_block_reason"] == "PPI_FRESHNESS_STALE"
        with store.connect() as db:
            catalog.sync_candidate_universe(db, AT.isoformat())
        assert identity in catalog.iol_spot_catalog(store, now=AT)
    contract = catalog.contract_for(static)
    focus, selected, _, _, _, feasibility = observer._runtime_readiness(store)
    assert request in selected
    allowed, opening_reason = observer._scanner_opening_capacity(request, focus=focus, feasibility=feasibility)
    assert (allowed, opening_reason) == (True, "")
    with pytest.raises(IOLRestError, match="IOL_EXACT_CONTRACT_MISMATCH"):
        scanner.observe(identity, contract=replace(contract, settlement="INMEDIATA"))
    assert transport.calls == []
    sector_map = tmp_path / "sector-map.csv"
    sector_map.write_text(
        "ticker,family,market,currency,settlement,sector,source,author,effective_at,reviewed\n"
        + ",".join((*identity, "TEST_SECTOR", "TEST_REVIEWED_FIXTURE", "RC6_TEST", "2026-09-10", "true"))
        + "\n")
    monkeypatch.setenv("POROTA_SECTOR_MAP_PATH", str(sector_map))
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "BINDING")
    if family == "ETFS":
        from rc6_performance import costs
        from tests.test_rc6_etf_cost_cycle import synthetic_terms

        fee_policy = replace(synthetic_terms(), family=family)
        registered_cost = costs.paper_cost_contract

        def replay_cost(asset_class, cash_currency, decision_at, **fields):
            key = (fields.get("symbol"), asset_class, fields.get("market"), cash_currency,
                   fields.get("settlement"))
            if key == identity:
                return fee_policy
            return registered_cost(asset_class, cash_currency, decision_at, **fields)

        monkeypatch.setattr(costs, "paper_cost_contract", replay_cost)
    broker = PaperBroker(store, clock_fn=lambda: transport.now.isoformat(), ai_mode="OFF",
                         initial_cash_by_currency={currency: "1000"} if currency in {"USD_MEP","USD_CCL"} else {},
                         economics_mode="REPORT_ONLY", session_policy=PaperSessionPolicy(),
                         admission_guard=paper_admission_guard)
    freeze = {"cutoff": (opening - timedelta(days=1)).isoformat(),
              "frozen_at": (opening - timedelta(minutes=10)).isoformat(), "session_open": opening.isoformat(),
              "rows": [{"identity": identity, "rank": 1, "tradeable": True, "tradeability_score": 1}]}
    profile = dict(session_open=opening, frozen={"payload": freeze, "digest": digest(freeze)},
                   market_provider="IOL_REST")
    capacity = {"status": "PAPER_OPERATIONAL_CAPACITY", "mode": "PRODUCTION_PAPER", "safe_limit": 8, "slots_by_endpoint": {"current": 8, "book": 8},
                "generated_at": opening.isoformat(), "expires_at": (AT + timedelta(hours=1)).isoformat(),
                "measured_identities": [identity]}
    eligibility = read_runtime(store.path, as_of=opening)["catalog"]
    planner = UniverseOrchestrator(eligibility, policy=EnginePolicy(engine="EQUITY_SPOT", warmup_samples=3))
    funnel = planner.plan(at=opening, capacity={}, **profile)
    assert funnel["telemetry"][0]["state"] == "DISCOVERY"
    funnel = planner.plan(at=opening, capacity=capacity, previous=funnel, **profile)
    assert funnel["telemetry"][0]["state"] == "WARM"
    for index, price in enumerate(range(95, 104)):
        if index:
            advance(60)
        transport.now = AT + timedelta(minutes=index)
        ReplayClock.value = transport.now
        transport.price = round(price * price_scale, 2)
        trade_at = (transport.now - timedelta(seconds=3)).isoformat()
        observed = observer._read_scanner_quote(scanner, store, *request, identity=identity, priority="HOT",
                                                persist_iol=True)
        assert observed.metadata_source == "IOL_REST" and not observed.opening_block_reason
        assert observed.trade_at == trade_at
        assert observed.iol_trade_evidence["identity"] == list(identity)
        assert observed.book_at == (transport.now - timedelta(seconds=1)).isoformat()
        assert paper_admission_guard(observed, store) == (True, "")
        snapshots = read_runtime(store.path, as_of=transport.now)["observations"]
        funnel = planner.plan(at=transport.now, capacity=capacity, observations=snapshots, previous=funnel, **profile)
        assert not _scanner_trade_temporal_rejection(
            observed, broker, store, checked_at=transport.now.isoformat())
        if index == 0:
            assert paper_admission_guard(replace(observed, iol_trade_evidence=None), store) == (
                False, "IOL_LAST_TRADE_EVIDENCE_MISSING")
            bad = {**observed.iol_trade_evidence, "price": "1.23"}
            assert paper_admission_guard(replace(observed, iol_trade_evidence=bad), store) == (
                False, "IOL_LAST_TRADE_EVIDENCE_MISMATCH")
            action, _, _, fields = broker.decide(observed)
            assert (action, fields["reason_code"]) == ("HOLD", "SIGNAL_WARMUP")
    reached = funnel["telemetry"][0]
    assert tuple(reached["identity"]) == identity and reached["state"] == "HOT"
    assert reached["signal_result"] == "SAMPLES_READY" and not reached["entry_authority"]
    idle, detail, _ = _collect_iol_exit_round(
        exit_reader, store, PaperSessionPolicy(), transport.now, Event(),
        beat=lambda: None, deadline_seconds=5)
    assert idle == "READY" and "budget_round=IDLE_NO_OPEN_POSITIONS" in detail
    broker.on_quote(observed, allow_new_openings=allowed, opening_block_reason=opening_reason)
    position, = store.open_positions()
    assert tuple(position[field] for field in ("symbol", "asset_class", "market", "currency", "settlement")) == identity
    transport.price = float(Decimal(position["target_price"]) + Decimal("0.20"))
    transport.now += timedelta(minutes=5)
    ready, detail, _ = _collect_iol_exit_round(
        exit_reader, store, PaperSessionPolicy(), transport.now, Event(),
        beat=lambda: None, deadline_seconds=5)
    assert ready == "READY" and "verified_books=1; budget_round=COMPLETE" in detail
    closing = store.latest_quote(position)
    assert closing.metadata_source == "IOL_REST" and closing.trade_at is None
    assert closing.opening_block_reason == "IOL_EXIT_OBSERVATION_ONLY"
    assert transport.calls == (["token"] + [ticker, "quote", "depth", "quote", "depth"] * 4
                               + [ticker, "quote", "depth", ticker, "depth"])
    key = tuple(position[name] for name in ("symbol", "asset_class", "settlement", "currency", "market"))
    verdict = PositionExitSupervisor(broker, clock_fn=lambda: transport.now.isoformat()).tick({key: closing})[0]
    assert (verdict.state, verdict.cause) == ("CLOSED", "TAKE_PROFIT_PAPER")
    assert not store.open_positions()
    SampleMaterializer(store).tick(transport.now)
    with store.connect() as db:
        rows = db.execute("""SELECT DISTINCT json_extract(identity_json,'$.resolution') FROM candle_series
            WHERE json_extract(identity_json,'$.source')='IOL_REST_TRADE_SAMPLE'""").fetchall()
        assert {row[0] for row in rows} == {"1m", "5m"}
        decisions = db.execute("SELECT symbol,action FROM paper_decisions WHERE action='BUY'").fetchall()
        assert [tuple(row) for row in decisions] == [(ticker, "BUY")]
        gates = db.execute("SELECT symbol,final_result,paper_id FROM trade_gate_evaluations").fetchall()
        assert [tuple(row) for row in gates] == [(ticker, "OPENED_SIMULATED", position["paper_id"])]
        fills = db.execute("SELECT paper_id,side FROM paper_fills ORDER BY id").fetchall()
        assert [tuple(row) for row in fills] == [(position["paper_id"], "BUY_SIMULATED"),
                                                (position["paper_id"], "SELL_SIMULATED")]
        event = db.execute("SELECT paper_id,detail FROM paper_events WHERE event_type='IOL_EXIT_BOOK_PERSISTED'").fetchone()
        proof = json.loads(event["detail"])
        snapshot = db.execute("SELECT book_at,observed_at FROM market_snapshots WHERE id=?",
                              (proof["snapshot_id"],)).fetchone()
        assert event["paper_id"] == position["paper_id"] and proof["reader"] == "exit_reader"
        assert tuple(snapshot) == (proof["book_at"], proof["received_at"])
        assert set(proof["store_us"]) == {"connect", "serialize", "insert"}
        assert all(type(x) is int and x >= 0 for x in proof["store_us"].values())
        assert [read["endpoint"] for read in proof["reads"]] == ["asset", "depth"]
        assert all(read["receipt_sha256"] and read["wire_calls"] >= 1 for read in proof["reads"])
        assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()) == (
            "PRODUCTION_PAPER", 0)



def test_iol_trade_stream_authenticates_and_keeps_only_the_subscribed_trade():
    from rc6_iol_trade_stream import IOLTradeStream, matched_trade

    key = ("GGAL", "BCBA", "T1")
    stop = Event()
    subscribed = {"type": "Success", "code": 200, "msg": "Subscribed"}
    connected = {"type": "Success", "code": 200, "msg": "Connected"}
    fields = {"S": key[0], "M": key[1], "T": key[2], "P": 100, "X": 15, "D": AT.isoformat()}
    messages = iter((connected, subscribed, {"type": "T", "code": 200, "msg": fields},
                     {"type": "Q", "code": 200, "msg": {**fields, "P": 200}},
                     {"type": "T", "code": 200, "msg": {**fields, "T": "T0"}}))
    outgoing = []

    def receive(*, timeout):
        assert timeout > 0
        message = next(messages, None)
        if message is None:
            stop.set()
            raise TimeoutError
        return json.dumps(message)

    socket = SimpleNamespace(send=lambda value: outgoing.append(json.loads(value)), recv=receive)
    now = AT + timedelta(seconds=1)
    stream = IOLTradeStream(lambda: "fixture-bearer", clock=lambda: now)
    stream.want(key)
    stream._session(socket, "fixture-bearer", stop)
    assert [message["action"] for message in outgoing] == ["auth_token", "subscribe", "disconnect"]
    assert outgoing[1]["trades"] == ["GGAL|BCBA|T1"]
    evidence = stream.evidence(key)
    assert stream.evidence(("GGAL", "BCBA", "T0")) is None
    quote = {"prices": {"current": 100}, "volume": {"shares": 15}}
    assert matched_trade(evidence, quote, now) == AT.isoformat()
    assert matched_trade(evidence, {**quote, "volume": {"shares": 14}}, now) is None
    stream.want(("GGAL", "BCBA", "T0"))
    assert stream.observation(("GGAL", "BCBA", "T0")) == (None, "IOL_TRADE_SUBSCRIPTION_PENDING")
    stream._set_state("WAITING_FOR_RECONNECT")
    assert stream.observation(key) == (None, "IOL_TRADE_STREAM_NOT_READY")


def test_iol_gateway_prepares_only_registered_scanner_keys_and_counts_physical_http(iol_gateway):
    from rc6_iol_trade_stream import IOLTradeStream, TRADE_STATUS

    server, client, transport, _ = iol_gateway
    stream = IOLTradeStream(server._rest.stream_bearer)
    server.trade_stream = stream
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_UNREGISTERED_CLIENT"):
        client.prepare_trades([GGAL])
    register(client, "scanner")
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
        client.prepare_trades([FAMILIES[1]])
    assert stream._keys() == set()
    assert client.prepare_trades([GGAL, FAMILIES[1]]) == 1
    assert stream._keys() == {("GGAL", "BCBA", "T1")}
    assert client.trade_coverage([GGAL, FAMILIES[1]]) == [
        {"identity": list(GGAL), "state": "NOT_READY"},
        {"identity": list(FAMILIES[1]), "state": "SCOPE_DENIED"}]
    assert transport.calls == []
    assert client.owner_status()["wire_usage"]["attempts_last_minute"] == 0

    scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
    transport.overrides["quote"] = {TRADE_STATUS: "IOL_TRADE_SAMPLE_ABSENT"}
    with pytest.raises(IOLRestError, match="IOL_TRADE_STREAM_NOT_READY"):
        scanner.observe(GGAL)
    assert transport.calls == ["token", "GGAL", "quote"]
    usage = client.owner_status()["wire_usage"]
    assert usage["attempts_last_minute"] == 3
    assert usage["http_results"] == {"scanner/oauth/200": 1, "scanner/asset/200": 1, "scanner/quote/200": 1}
    assert usage["response_body_bytes_read"] > 0

    stream._set_state("SUBSCRIBED", stream._bearer(), stream._keys())
    with pytest.raises(IOLRestError, match="IOL_TRADE_SAMPLE_ABSENT"):
        scanner.observe(GGAL)


def _scheduled_reference_clients(server, client):
    server._scheduled_references = True
    server._rest.owner_managed_auth = True

    class ReferenceClient(IOLGatewayReferenceClient):
        def _request(self, packet, **kwargs):
            return client._request(packet, **kwargs)

    return ReferenceClient("fixture.db", consumer="collector"), ReferenceClient("fixture.db", consumer="health")


def test_iol_scanner_reuses_attested_asset_but_reads_each_quote_and_book(iol_gateway):
    _, client, transport, advance = iol_gateway
    register(client, "scanner")
    register(client, "exit_reader")
    _, asset_at = client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
    market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now,
                                    trade_clock=lambda payload: payload["last_updated"])

    for _ in range(2):
        advance(30)
        transport.now += timedelta(seconds=30)
        observation = market.observe(GGAL, priority="HOT")
        assert observation.current.received_at == transport.now.isoformat()
        assert observation.book.received_at == transport.now.isoformat()
        assert observation.quote.book_at == (transport.now - timedelta(seconds=1)).isoformat()

    _, reused_at = client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
    _, exit_at = client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
    assert asset_at == reused_at == AT
    assert exit_at == transport.now
    assert transport.calls == ["token", "GGAL", "quote", "depth", "quote", "depth", "GGAL"]
    assert client.owner_status()["wire_usage"]["scanner_asset_reuses_total"] == 3


@pytest.mark.parametrize("count", (0, 1, 2))
def test_iol_exit_budget_is_reserved_per_rolling_minute_and_entry_can_confirm(tmp_path, tmp_path_factory, count):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=120) as (server, client, transport, advance):
        register(client, "scanner")
        register(client, "exit_reader")
        server.refresh_scope(server.allowed, opened=(GGAL,) * count)
        initial = client.owner_status()["wire_budget"]["reserved_exit"]
        assert initial == (2 if not count else 24 * count)
        exit_reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: transport.now)
        if count:
            for step in range(12):
                if step:
                    advance(3)
                    transport.now += timedelta(seconds=5)
                for _ in range(count):
                    observation = exit_reader.observe(GGAL, priority="EXIT_CRITICAL", exit_only=True)
                    assert observation.reads[-1]["wire_calls"] == 1
            assert transport.calls.count("GGAL") == 1 and transport.calls.count("depth") == 12 * count
            assert client.owner_status()["wire_budget"]["reserved_exit"] < initial
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now,
                                         trade_clock=lambda row: row["last_updated"])
        assert scanner.observe(GGAL, priority="HOT").current is not None
        assert client.owner_status()["wire_budget"]["used_last_minute"] <= 120


def test_iol_exit_cache_invalidates_on_renewal_and_stale_book_stays_blocked(iol_gateway):
    _, client, transport, advance = iol_gateway
    register(client, "exit_reader")
    market = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: transport.now)
    first = market.observe(GGAL, priority="EXIT_CRITICAL", exit_only=True)
    advance(5)
    transport.now += timedelta(seconds=5)
    second = market.observe(GGAL, priority="EXIT_CRITICAL", exit_only=True)
    assert second.reads[0]["asset_reused"] and second.reads[0]["received_at"] == first.reads[0]["received_at"]
    assert second.book.received_at != first.book.received_at
    transport.now += timedelta(seconds=901)
    advance(5)
    third = market.observe(GGAL, priority="EXIT_CRITICAL", exit_only=True)
    assert not third.reads[0]["asset_reused"] and transport.calls.count("GGAL") == 2
    transport.overrides["depth"] = {"last_updated": (transport.now - timedelta(seconds=121)).isoformat()}
    with pytest.raises(IOLRestError, match="(?i)book"):
        market.observe(GGAL, priority="EXIT_CRITICAL", exit_only=True)


def test_mature_ws_without_bbo_takes_only_a_normal_confirmation_slot(iol_gateway):
    from cf_intraday_scalping import _iol_scalping_priority
    from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads

    server, client, _, _ = iol_gateway
    register(client, "scanner")
    register(client, "scalping")
    other = ("PAMP", *GGAL[1:])
    server.refresh_scope({"scanner": (GGAL, other), "exit_reader": (GGAL,)})
    def sample(key, *, matured):
        trade = {"transport_key": list(iol_trade_stream_key(key)),
                 "trade_at": (AT - timedelta(seconds=80 if matured else 3)).isoformat(),
                 "received_at": (AT - timedelta(seconds=1)).isoformat(), "scalping_span": matured}
        return trade if matured else {**trade, "quote_at": AT.isoformat(), "quote_received_at": AT.isoformat(), "spread_bps": 20}

    server.trade_stream = SimpleNamespace(
        state="SUBSCRIBED", recent_trades=lambda: [(iol_trade_stream_key(key), sample(key, matured=key == GGAL))
                                                   for key in (other, GGAL)])
    rows = client.recent_trades(2, consumer="scalping")
    assert _iol_scalping_priority(rows, at=AT, limit=1) == (GGAL,)
    identifiers = {(key[0], key[1], key[4]): key for key in (GGAL, other)}
    plan = {"pinned": [], "cold": []}
    chosen = prioritize_ws_reads((next(reversed(identifiers)),), plan, identifiers, (), rows, at=AT)
    assert chosen == (next(iter(identifiers)),)
    assert plan["read_scopes"][0]["priority"] == "WARM"
    assert client.owner_status()["wire_attempts"] == 0


@pytest.mark.parametrize("invalidated_by", ("age", "catalog", "unverified_catalog", "session", "other_term"))
def test_iol_scanner_reads_asset_again_when_attestation_is_no_longer_bound(iol_gateway, invalidated_by):
    server, client, transport, advance = iol_gateway
    register(client, "scanner")
    immediate = (*GGAL[:4], "INMEDIATA")
    server.refresh_scope({"scanner": (GGAL, immediate), "exit_reader": (GGAL,)})
    client.market_read("asset", GGAL, consumer="scanner", priority="HOT")

    transport.now += timedelta(seconds=1)
    if invalidated_by == "age":
        advance(SCANNER_ASSET_TTL_SECONDS)
    elif invalidated_by == "catalog":
        server.refresh_scope({"scanner": (GGAL,), "exit_reader": (GGAL,)})
    elif invalidated_by == "unverified_catalog":
        server.note_scope_refresh_failed()
    elif invalidated_by == "session":
        transport.now += timedelta(seconds=901)

    identity = immediate if invalidated_by == "other_term" else GGAL
    transport.overrides["GGAL"] = {"currency": "USD"}
    market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now,
                                    trade_clock=lambda payload: payload["last_updated"])
    with pytest.raises(IOLRestError, match="IOL_ASSET_CURRENCY_UNVERIFIED"):
        market.observe(identity, priority="HOT")
    assert transport.calls.count("GGAL") == 2
    assert client.owner_status()["wire_usage"]["scanner_asset_reuses_total"] == 0


def test_iol_gateway_budget_counts_concurrent_scanner_collector_health_and_reserved_exit(iol_gateway):
    server, client, transport, _ = iol_gateway
    collector, health = _scheduled_reference_clients(server, client)
    register(client, "scanner")
    register(client, "exit_reader")
    assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}

    def scanner_reads():
        for _ in range(18):
            client.market_read("quote", GGAL, consumer="scanner", priority="HOT")

    args = {"symbol": "GGAL", "market": "BCBA"}

    def collector_reads():
        for _ in range(18):
            collector.call("get_asset_info", args)

    with ThreadPoolExecutor(max_workers=2) as pool:
        scanner = pool.submit(scanner_reads)
        reference = pool.submit(collector_reads)
        scanner.result()
        reference.result()
    assert len(transport.calls) == 37
    assert collector.calls_total == 18 and health.calls_total == 1
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        collector.call("get_asset_info", args)
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        client.market_read("quote", GGAL, consumer="scanner", priority="HOT")

    for endpoint in ("asset", "depth"):
        client.market_read(endpoint, GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
    assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}
    status = client.owner_status()
    assert len(transport.calls) == status["wire_attempts"] == 39
    assert transport.calls.count("token") == 1
    assert status["wire_budget"] == {
        "capacity_per_minute": 40, "used_last_minute": 39, "available_non_exit": 0,
        "min_interval_seconds": 1.0, "reserved_exit": 2, "reserved_auth": 1, "cooldown_seconds": 0,
        "rate_mode": "FIXED", "initial_calls_per_minute": 40, "rate_reason": "FIXED_CONFIGURATION",
        "rate_changes_total": 0, "last_rate_window": None}
    assert status["wire_usage"]["http_results"] == {
        "health/oauth/200": 1, "collector/asset/200": 18, "scanner/quote/200": 18,
        "exit_reader/asset/200": 1, "exit_reader/depth/200": 1}
    transport.now += timedelta(seconds=901)
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
    assert len(transport.calls) == 40 and transport.calls[-1] == "token"
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
    assert len(transport.calls) == 40


@pytest.mark.parametrize("collector_first", [True, False])
def test_iol_120_profile_protects_both_consumers_and_exit(tmp_path, tmp_path_factory, collector_first):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=120, collector_slots=20) as fixture:
        server, client, transport, advance = fixture
        collector, health = _scheduled_reference_clients(server, client)
        register(client, "scanner")
        register(client, "exit_reader")
        assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}

        def collect():
            args = {"symbol": "GGAL", "market": "BCBA"}
            for _ in range(20):
                collector.call("get_asset_info", args)
            with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
                collector.call("get_asset_info", args)

        def scan():
            for _ in range(93):
                client.market_read("quote", GGAL, consumer="scanner", priority="HOT")
            for endpoint in ("asset", "quote", "depth"):
                client.market_read(endpoint, GGAL, consumer="scanner", priority="HOT")
            with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
                client.market_read("quote", GGAL, consumer="scanner", priority="HOT")

        for read in ((collect, scan) if collector_first else (scan, collect)):
            read()
        for endpoint in ("asset", "depth"):
            client.market_read(endpoint, GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
        status = client.owner_status()
        assert status["wire_budget"]["capacity_per_minute"] == 120
        assert status["wire_budget"]["collector_slots_per_minute"] == 20
        assert status["wire_budget"]["available_scanner"] == 0
        assert status["wire_attempts"] == len(transport.calls) == 119
        assert status["wire_usage"]["attempts_last_minute"] == 119
        assert status["rate_limited_attempts"] == 0
        advance(60)
        assert client.owner_status()["wire_budget"]["available_scanner"] == 97


@pytest.mark.parametrize("rotate_session", [False, True])
def test_iol_same_session_trade_can_match_a_quote_when_a_new_frame_arrives_in_flight(
        iol_gateway, monkeypatch, rotate_session):
    server, client, transport, _ = iol_gateway
    register(client, "scanner")
    key = iol_trade_stream_key(GGAL)
    existing = {"trade_at": (AT - timedelta(seconds=2)).isoformat(),
                "received_at": (AT - timedelta(seconds=1)).isoformat(), "price": "100", "shares": "100",
                "transport_key": list(key), "stream_session": "a" * 64}
    later = {**existing, "price": "101", "trade_at": (AT + timedelta(seconds=1)).isoformat(),
             "received_at": (AT + timedelta(seconds=2)).isoformat(),
             "stream_session": ("b" if rotate_session else "a") * 64}
    original_open = transport.open

    def open_quote(request, timeout):
        response = original_open(request, timeout)
        if urlsplit(request.full_url).path.endswith("/quote"):
            transport.now = AT + timedelta(seconds=3)
        return response

    monkeypatch.setattr(transport, "open", open_quote)
    server.trade_stream = SimpleNamespace(want=lambda k: None, state="SUBSCRIBED",
        observation=lambda k: (existing if transport.now == AT else later, ""))
    market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
    if rotate_session:
        with pytest.raises(IOLRestError, match="IOL_TRADE_QUOTE_MISMATCH"):
            market.observe(GGAL)
    else:
        observation = market.observe(GGAL)
        assert observation.quote.trade_at == existing["trade_at"]
        assert observation.quote.iol_trade_evidence["stream_session"] == existing["stream_session"]
    assert transport.calls.count("quote") == 1


@pytest.mark.parametrize("abandon", [False, True])
def test_iol_gateway_preserves_remaining_scanner_reads_under_collector_contention(iol_gateway, abandon):
    from rc6_readonly_unix_transport import NATIVE_RPC_WAIT_SECONDS

    server, client, transport, advance = iol_gateway
    collector, health = _scheduled_reference_clients(server, client)
    register(client, "scanner")
    register(client, "exit_reader")
    assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}
    args = {"symbol": "GGAL", "market": "BCBA"}

    for _ in range(32):
        collector.call("get_asset_info", args)
    client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
    collector.call("get_asset_info", args)
    assert len(transport.calls) == 35
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        collector.call("get_asset_info", args)
    assert len(transport.calls) == 35

    if abandon:
        advance(NATIVE_RPC_WAIT_SECONDS)
        collector.call("get_asset_info", args)
        assert len(transport.calls) == 36
        return

    client.market_read("quote", GGAL, consumer="scanner", priority="HOT")
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        collector.call("get_asset_info", args)
    client.market_read("depth", GGAL, consumer="scanner", priority="HOT")
    assert len(transport.calls) == 37
    for endpoint in ("asset", "depth"):
        client.market_read(endpoint, GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
    assert client.owner_status()["wire_budget"]["used_last_minute"] == 39


def test_iol_gateway_does_not_start_an_uncached_scanner_read_with_only_two_calls(iol_gateway):
    server, client, transport, _ = iol_gateway
    collector, health = _scheduled_reference_clients(server, client)
    register(client, "scanner")
    assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}
    for _ in range(34):
        collector.call("get_asset_info", {"symbol": "GGAL", "market": "BCBA"})
    assert client.owner_status()["wire_budget"]["available_non_exit"] == 2

    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
    assert len(transport.calls) == 35


def test_iol_gateway_exit_overtakes_queued_shadow_and_shadow_429_reaches_other_roles(iol_gateway, monkeypatch):
    server, client, transport, advance = iol_gateway
    collector, health = _scheduled_reference_clients(server, client)
    register(client, "scanner")
    register(client, "exit_reader")
    assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}
    first_wire, release_first_wire = Event(), Event()
    replay_open = transport.open

    def wire(request, timeout):
        if urlsplit(request.full_url).path.endswith("/quote"):
            first_wire.set()
            assert release_first_wire.wait(2)
        return replay_open(request, timeout)

    monkeypatch.setattr(transport, "open", wire)

    def await_queued(count):
        deadline = time.monotonic() + 1
        while server.native_router_status()["queued"] != count and time.monotonic() < deadline:
            time.sleep(.001)
        assert server.native_router_status()["queued"] == count

    asset = {"symbol": "GGAL", "market": "BCBA"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(client.market_read, "quote", GGAL, consumer="scanner", priority="HOT")
        try:
            assert first_wire.wait(1)
            waiting = pool.submit(collector.call, "get_asset_info", asset)
            await_queued(1)
            critical = pool.submit(client.market_read, "depth", GGAL,
                                   consumer="exit_reader", priority="EXIT_CRITICAL")
            await_queued(2)
        finally:
            release_first_wire.set()
        first.result()
        critical.result()
        waiting.result()
    assert transport.calls == ["token", "quote", "depth", "GGAL"]

    transport.reject = "GGAL"
    with pytest.raises(IOLRestError, match="IOL_REST_HTTP_ERROR") as rejected:
        collector.call("get_asset_info", asset)
    assert rejected.value.status_code == 429
    count = len(transport.calls)
    for consumer, priority in (("scanner", "HOT"), ("exit_reader", "EXIT_CRITICAL")):
        with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
            client.market_read("depth", GGAL, consumer=consumer, priority=priority)
    monkeypatch.setattr(server._rest, "active", None)
    monkeypatch.setattr(server._rest, "_cached", lambda: {})
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        health.call("authenticate", {})
    assert len(transport.calls) == count
    assert client.owner_status()["wire_budget"]["cooldown_seconds"] == 7
    advance(7)
    assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}
    assert transport.calls[-1] == "token"


@pytest.mark.parametrize("revocation", ("stale_catalog", "revoked_ledger"))
def test_iol_gateway_catalog_swap_retains_open_exit_and_revokes_only_retired_stream_keys(
        iol_gateway, tmp_path, revocation):
    from bf_production_paper_observer import _support_schema
    import bu_instrument_catalog as catalog
    from bv_paper_runtime import _iol_gateway_scopes

    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    register(client, "scanner")
    register(client, "exit_reader")
    stream = server.trade_stream = IOLTradeStream(server._rest.stream_bearer)
    store = PaperStore(str(tmp_path / "catalog.db"))
    _support_schema(store)
    pamp = ("PAMP", *GGAL[1:])

    def persist(connection, identity):
        ticker, family, market, currency, term = identity
        record = catalog.normalize_record({
            "ticker": ticker, "type": family, "market": market, "currency": currency,
            "_discovery_source": "PPI_PRIMARY",
        }, term, AT.isoformat(), "OFFHOST_PPI_IDENTITY_FIXTURE")
        catalog.persist(connection, record)
        catalog.sync_candidate_universe(connection, AT.isoformat())

    with store.connect() as db:
        persist(db, GGAL)
    store.exit_positions = lambda: ([dict(zip(("symbol", "asset_class", "market", "currency",
                                               "settlement"), GGAL))], [])
    allowed, opened, references, verified_t1 = _iol_gateway_scopes(store, now=AT)
    server.refresh_scope(allowed, opened=opened, reference_allowed=references, verified_t1=verified_t1)
    prior = client.owner_status()
    assert client.prepare_trades([GGAL]) == 1

    with store.connect() as db:
        persist(db, pamp)
        if revocation == "stale_catalog":
            db.execute("UPDATE financial_instrument_catalog SET status='STALE' WHERE ticker='GGAL'")
        else:
            db.execute("UPDATE candidate_identity_v2 SET status='HOLD',can_simulate=0 WHERE ticker='GGAL'")
    allowed, opened, references, verified_t1 = _iol_gateway_scopes(store, now=AT)
    assert GGAL in references and GGAL not in allowed["scanner"]
    server.refresh_scope(allowed, opened=opened, reference_allowed=references, verified_t1=verified_t1)
    current = client.owner_status()
    assert prior["session_generation"] == current["session_generation"]
    assert prior["catalog_scope_revision"] != current["catalog_scope_revision"]
    assert client.prepare_trades([GGAL, pamp]) == 1
    assert stream._keys() == {iol_trade_stream_key(pamp)}
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
        client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
    assert client.market_read("depth", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")[0]["symbol"] == "GGAL"
    assert collector.call("get_asset_info", {"symbol": "GGAL", "market": "BCBA"})["symbol"] == "GGAL"
    transport.symbol = "PAMP"
    assert client.market_read("asset", pamp, consumer="scanner", priority="HOT")[0]["symbol"] == "PAMP"
    stream._set_state("SUBSCRIBED", stream._bearer(), stream._keys())
    stream_key = iol_trade_stream_key(pamp)
    event = dict(zip(("S", "M", "T"), stream_key), D=AT.isoformat(), P=100, X=100)
    _, sample = last_trade({"type": "T", "code": 200, "msg": event}, AT)
    stream._trades[stream_key] = sample
    assert client.trade_coverage([GGAL, pamp]) == [
        {"identity": list(GGAL), "state": "SCOPE_DENIED"},
        {"identity": list(pamp), "state": "TRADE_OBSERVED", "trade_at": AT.isoformat()}]
    assert transport.calls == ["token", "depth", "GGAL", "PAMP"]


def test_iol_gateway_session_directory_is_outside_the_dashboard_mount():
    import yaml

    compose = yaml.safe_load((Path(__file__).parents[1] / "compose.rootless.yml").read_text())
    dashboard = compose["services"]["dashboard"]
    observer = compose["services"]["observer"]
    assert any(mount.startswith("/tmp:") for mount in observer["tmpfs"])
    database = Path("/app/data/paper_v17/observer_v17.db")
    socket = iol_gateway_socket_path(database)
    assert socket.is_relative_to("/tmp")
    assert iol_gateway_socket_path(database.with_name("another.db")) != socket
    for mount in dashboard["volumes"]:
        assert not socket.is_relative_to(mount["target"])
        assert mount["target"] != "/run/secrets/rc6_iol_rest.env"


def test_iol_gateway_recent_trades_are_scanner_only_exact_fresh_and_prioritize_unread_book(iol_gateway):
    server, client, transport, _ = iol_gateway
    aapl = FAMILIES[1]
    stale = FAMILIES[2]
    rogue = FAMILIES[3]
    wider_spread = FAMILIES[6]
    identities = GGAL, aapl, wider_spread, stale
    key = iol_trade_stream_key
    synced = []
    samples = []

    def event(identity, *, age, **evidence):
        sample = {"transport_key": list(key(identity)), "trade_at": (AT - timedelta(seconds=age)).isoformat(),
                  "received_at": AT.isoformat(), **evidence}
        samples.append((key(identity), sample))

    event(GGAL, age=2, quote_at=AT.isoformat(), quote_received_at=AT.isoformat(),
          spread_bps=19.5, stream_session="PRIVATE_FIXTURE_TOKEN")
    event(aapl, age=1, quote_at=AT.isoformat(), quote_received_at=(AT + timedelta(seconds=1)).isoformat(),
          spread_bps=2)
    event(wider_spread, age=0, quote_at=AT.isoformat(), quote_received_at=AT.isoformat(), spread_bps=50.5)
    event(stale, age=121)
    event(rogue, age=0)

    server.trade_stream = SimpleNamespace(state="SUBSCRIBED", sync_catalog=lambda keys: synced.append(set(keys)),
        recent_trades=lambda: tuple(samples),
        coverage_metrics=lambda *, include_keys: {
            **({"continuous_ack_keys": [list(key(identity)) for identity in identities]} if include_keys else {}),
            "continuous_subscribed": 4, "catalog_transport_keys": 4,
            "pool_state": "SUBSCRIBED", "degradation_reason": ""})
    server.refresh_scope({"scanner": identities, "exit_reader": identities})
    server.refresh_scope({"scanner": identities, "exit_reader": identities})
    assert synced == [{key(identity) for identity in identities}] * 2
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_UNREGISTERED_CLIENT"):
        client.recent_trades()
    register(client, "scanner")

    latest = client.recent_trades()
    assert [row["identity"] for row in latest] == [list(GGAL), list(wider_spread), list(aapl)]
    assert {field: latest[0][field] for field in ("quote_at", "spread_bps")} == {
        "quote_at": AT.isoformat(), "spread_bps": 19.5}
    assert set(latest[-1]) == {"identity", "state", "trade_at", "received_at"}
    assert "PRIVATE_FIXTURE_TOKEN" not in json.dumps(latest)
    assert client.owner_status()["trade_coverage"] == {
        "continuous_subscribed": 4, "catalog_transport_keys": 4, "pool_state": "SUBSCRIBED",
        "degradation_reason": ""}
    assert transport.calls == []
    client.market_read("depth", GGAL, consumer="scanner", priority="HOT")
    assert [row["identity"] for row in client.recent_trades(limit=1)] == [list(wider_spread)]
    assert transport.calls == ["token", "depth"]


def test_iol_focus_receipt_requires_pool_coverage_and_nested_history_results(tmp_path):
    from xml.etree import ElementTree
    from scripts.rc6_iol_offhost import DOMAINS, summarize_focus

    domains = {"apis_current_book": "tests/test_rc6_iol_trade_stream_pool.py",
               "funnels": "tests/test_rc6_iol_coverage.py",
               "history": ("tests/test_rc6_a510_history_trading_day.py::TestA510TradedHistoryDay"
                           "::test_december_9_archive_waits_for_last_source_close_and_opens_at_floor")}
    suite = ElementTree.Element("testsuite")
    receipts = {}
    for domain, required in domains.items():
        assert required in DOMAINS[domain]
        for pattern in DOMAINS[domain]:
            path, _, case = pattern.partition("::")
            case_class, _, name = case.rpartition("::")
            classname = path.removesuffix(".py").replace("/", ".")
            if case_class:
                classname += "." + case_class.replace("::", ".")
            receipt = ElementTree.SubElement(suite, "testcase",
                classname=classname, name=name or "test_fixture")
            if pattern == required:
                receipts[domain] = receipt
    junit = tmp_path / "focus.xml"
    ElementTree.ElementTree(suite).write(junit)
    results = summarize_focus(junit, 0, gateway_ipc=False)["domains"]
    assert all(results[domain] == "PASS" for domain in domains)
    ElementTree.SubElement(receipts["apis_current_book"], "failure")
    suite.remove(receipts["funnels"])
    suite.remove(receipts["history"])
    ElementTree.ElementTree(suite).write(junit)
    results = summarize_focus(junit, 2, gateway_ipc=False)["domains"]
    assert all(results[domain] == "FAIL" for domain in domains)


def test_iol_gateway_reference_supports_quotes_and_repo_terms_with_no_order_or_late_oauth(iol_gateway):
    server, client, transport, _ = iol_gateway
    collector, health = _scheduled_reference_clients(server, client)
    asset = {"symbol": "GGAL", "market": "BCBA"}
    args = {**asset, "term": "T1"}
    transport.now = AT.replace(hour=20)
    with pytest.raises(IOLRestError, match="IOL_REST_AUTH_ON_HOLD"):
        health.call("authenticate", {})
    assert transport.calls == []

    transport.now = AT
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_REFERENCE_METHOD_DENIED"):
        collector.call("submit_order", {})
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
        collector.call("get_asset_info", {"symbol": "PAMP", "market": "BCBA"})
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_REPO_TERM_UNVERIFIED"):
        collector.call("get_caucion_rate", {"currency": "ARS", "caucion_type": "colocadora", "term_days": "1"})
    assert transport.calls == []
    quote = collector.call("get_asset_quote", args)
    assert quote["last"] == 100 and quote["bid"] == 99.9
    rate, = collector.call("get_caucion_rates", {"currency": "ARS", "caucion_type": "colocadora"})["rates"]
    assert (rate["term_days"], rate["tna"], rate["reference_only"]) == (1, 30, True)
    assert transport.calls == ["token", "quote", "depth", "terms", "quotes"]


def test_repo_reference_selects_offered_business_maturities_across_december_holidays(iol_gateway):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = datetime(2026, 12, 4, 17, 0, tzinfo=timezone.utc)
    def term(days, term_id=None, due=None):
        return {"term_days": days, "term_id": term_id or days + 100,
                "due_date": due or (transport.now.date() + timedelta(days=days)).isoformat(),
                "min_amount": 100000}

    # 5 and 6 December are the weekend. 7 and 8 have no settlement.
    transport.responses["terms"] = [term(n) for n in (7, 1, 2, 3, 4, 5, 10)]
    transport.responses["terms"].append(term(6, due="2026-12-10T00:00:00Z"))
    transport.responses["quotes"] = [
        {"position": 2, "bid": {"rate": 99, "amount": 99}},
        {"position": 1, "ask": {"rate": 23, "amount": 400}},
    ]
    arguments = {"currency": "ARS", "caucion_type": "colocadora"}
    rates = collector.call("get_caucion_rates", arguments)["rates"]
    assert [row["term_days"] for row in rates] == [5, 6, 7]
    assert [q["term_id"] for path, q in transport.queries if path == "quotes"] == [["105"], ["106"], ["107"]]
    assert all(row["reference_only"] and row["tna"] is None
               and row["provider_book_sides"] == {"ask": {"rate": 23, "amount": 400}} for row in rates)
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_REPO_TERM_UNVERIFIED"):
        collector.call("get_caucion_rate", {**arguments, "term_days": "3"})
    transport.responses["terms"] = [term(5), term(5, 405), term(6, 206), term(7, 206), term(10, due="2026-12-13")]
    assert collector.call("get_caucion_rates", arguments) == {
        "rates": [], "observation": "REST_NO_VERIFIED_REPO_TERMS"}


def test_repo_quote_disappearance_preserves_its_sibling_and_shared_errors(monkeypatch):
    from rc6_iol_market_gateway import IOLGatewayReferenceClient

    collector = IOLGatewayReferenceClient("unused.db", consumer="collector")
    arguments = {"currency": "ARS", "caucion_type": "colocadora"}
    quote, calls = {"term_days": 2}, []
    error = 404

    def reference(method, args):
        calls.append((method, args.get("term_days")))
        if method == "get_caucion_terms":
            return {"term_days": [1, 2]}
        if args["term_days"] == "1":
            raise IOLRestError("IOL_REST_HTTP_ERROR", status_code=error)
        return {"rate": quote}

    monkeypatch.setattr(collector, "_read_reference", reference)
    assert collector.call("get_caucion_rates", arguments) == {"rates": [quote]}
    quote = None
    assert collector.call("get_caucion_rates", arguments) == {"rates": [], "observation": "REST_NO_REPO_BOOK"}
    error = 429
    with pytest.raises(IOLRestError) as blocked:
        collector.call("get_caucion_rates", arguments)
    assert blocked.value.status_code == 429
    assert calls[-2:] == [("get_caucion_terms", None), ("get_caucion_rate", "1")]


def test_fund_reference_uses_the_gateway_catalog_without_refreshing_the_old_inventory(iol_gateway, tmp_path, monkeypatch):
    from bv_paper_runtime import _iol_gateway_scopes
    from rc6_broker_parity_evidence import iol_structured_records
    from rc6_iol_family_reference import collect
    from rc6_multisource_discovery import _family_reference_rows
    import bu_instrument_catalog

    db = tmp_path / "fund-reference.db"
    with sqlite3.connect(db) as conn:
        conn.execute("""CREATE TABLE financial_instrument_catalog
            (ticker,instrument_type,market,currency,settlement,status,settlement_source)""")
        conn.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?)",
                     ("IOLCAMA","FCI","BYMA","ARS","INMEDIATA","OBSERVED_SHADOW","IOL_COMPLEMENTARY"))
    monkeypatch.setattr(bu_instrument_catalog, "iol_spot_catalog", lambda *args, **kwargs: [])
    store = SimpleNamespace(connect=lambda: sqlite3.connect(db), exit_positions=lambda: ([], None))
    allowed, opened, references, late = _iol_gateway_scopes(store, now=AT)
    fund = ("IOLCAMA", "FCI", "BYMA", "ARS", "INMEDIATA")
    assert not references and not allowed["scanner"] and not allowed["exit_reader"] and not late
    server, client, transport, _ = iol_gateway
    server.refresh_scope(allowed, opened=opened, reference_allowed=references, verified_t1=late)
    collector, _ = _scheduled_reference_clients(server, client)
    args = {"symbol": "IOLCAMA", "market": "BCBA", "term": "T0"}
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
        collector.call("get_asset_quote", args)
    assert transport.calls == []
    transport.responses["IOLCAMA"] = {"symbol":"IOLCAMA","market":"BCBA","currency":"ARS",
        "asset_type":"Fondo Común de Inversión","name":"IOL Cash Management","default_settlement_term":"T0",
        "trading_info":{"minimum_investment":100}}
    transport.responses["terms"] = []
    prior = (AT - timedelta(days=3)).isoformat()
    ref_file = tmp_path / "iol_family_reference_latest.json"
    ref_file.write_text(json.dumps({"source":"IOL_MCP","section_observed_at":{"fci":prior},
        "fci":[{"asset":"IOLCAMA","market":"BCBA","currency":"ARS","operable":True}]}))
    result = collect(collector, root=tmp_path, db_path=str(db), now=AT)
    detail = result["fci_asset_references"]["IOLCAMA"]
    assert detail["provider_trading_info"] == {"minimum_investment":100}
    assert "operable" not in detail and "nav" not in detail and "cafci_class_id" not in detail
    assert result["section_observed_at"] == {"fci":prior, "fci:IOLCAMA":AT.isoformat()}
    assert {result["section_states"][f"caucion:{currency}"] for currency in ("ARS", "USD")} == {
        "REST_NO_VERIFIED_REPO_TERMS"}
    assert result["section_states"]["fci:IOLCAMA"] == "REST_ASSET_REFERENCE_ONLY"
    assert result["decision_effect"] == "OBSERVE_ONLY"
    primary = {"ticker":fund[0],"instrument_type":fund[1],"market":fund[2],"currency":fund[3],
               "settlement":fund[4],"settlement_source":"PPI_FIELD"}
    entries = iol_structured_records(result, [primary])["accepted"]
    assert [(r["observed_at"],r["source_ref"].split(":")[0]) for r in entries] == [
        (prior, "iol-mcp-cache"), (AT.isoformat(), "iol-rest-cache")]
    assert [row["observed_at"] for row in _family_reference_rows(ref_file)] == [prior, AT.isoformat()]
    assert transport.calls.count("IOLCAMA") == 1
    # A mismatched response cannot extend the good clock or turn a fund into spot.
    transport.responses["IOLCAMA"]["currency"] = "USD"
    later = AT + timedelta(minutes=1)
    result = collect(collector, root=tmp_path, db_path=str(db), now=later)
    assert result["fci_asset_references"]["IOLCAMA"] == detail
    assert "fci:IOLCAMA:IOL_FUND_ASSET_IDENTITY_MISMATCH" in result["errors"]


def test_rest_option_chain_distinguishes_empty_from_unreadable_levels(iol_gateway):
    server, client, transport, _ = iol_gateway
    key = ("AL30","BONOS","BYMA","ARS","A-24HS")
    server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[key])
    collector, _ = _scheduled_reference_clients(server, client)
    arguments = {"symbol":"AL30"}
    transport.responses["options"] = []
    assert collector.call("get_options_chain", arguments) == {"underlying":"AL30","options":[]}
    transport.responses["options"] = [{"symbol":""}]
    with pytest.raises(IOLRestError, match="IOL_REST_OPTIONS_UNVERIFIED"):
        collector.call("get_options_chain", arguments)


@pytest.mark.parametrize(("symbol", "family", "standard_lot"), [("AAPL","CEDEARS",10), ("AL30","BONOS",1000)])
def test_iol_option_reference_accepts_listed_underlying_families(iol_gateway, tmp_path, monkeypatch,
                                                                  symbol, family, standard_lot):
    import rc6_iol_family_reference as reference

    server, client, transport, _ = iol_gateway
    key = (symbol, family, "BYMA", "ARS", "A-24HS")
    server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[key])
    collector, _ = _scheduled_reference_clients(server, client)
    # The PPI description is the one in the catalogue. The REST option response
    # intentionally has no independently certified corporate-action adjustments.
    rows = [
        {"ticker":symbol,"instrument_type":family,"market":"BYMA","currency":"ARS","settlement":"A-24HS"},
        {"ticker":"SERIE1","instrument_type":"OPCIONES","market":"BYMA","currency":"ARS","settlement":"INMEDIATA",
         "description":f"Opción compra {symbol} AR$ 100.00 Vto. 18/12/2026"},
    ]
    monkeypatch.setattr(reference, "_catalog", lambda _: rows)
    transport.responses.update({
        "options": [{"symbol":"SERIE1", "option":{"type":"C","strike_price":100},
                     "quotes":{"volume":1}, "book":{}}],
        symbol: {"symbol":symbol, "market":"BCBA", "currency":"ARS", "asset_type":family},
        "SERIE1":{"symbol":"SERIE1","market":"BCBA","currency":"ARS","asset_type":"OPCIONES"},
        "terms": [],
    })
    result = reference.collect(collector, root=tmp_path, db_path="fixture", now=AT)
    row, = result["records"]
    assert row["option_chain_evidence"]["underlying"] == symbol
    assert row["option_chain_evidence"]["standard_lot_reference"] == standard_lot
    assert row["option_chain_evidence"]["series_adjustment_state"] == "NO_VERIFICADO"
    assert row["financial_contract_v17"] is None
    assert result["cache_state"] == "REFERENCE_ONLY"
    assert not server.allowed["scanner"] and not server.allowed["exit_reader"]


def test_iol_gateway_429_blocks_opening_and_exit_until_the_shared_budget_recovers(iol_gateway):
    _, client, transport, advance = iol_gateway
    register(client, "scanner")
    register(client, "exit_reader")
    scanner = IOLGatewayMarketReader(client, consumer="scanner", trade_clock=lambda row: row["last_updated"],
                                    clock=lambda: transport.now)
    exit_reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: transport.now)
    transport.reject = "quote"
    with pytest.raises(IOLRestError, match="IOL_REST_HTTP_ERROR") as hold:
        scanner.observe(GGAL)
    assert (hold.value.status_code, hold.value.retry_after) == (429, 7)
    assert transport.calls == ["token", "GGAL", "quote"]
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        exit_reader.observe(GGAL, priority="EXIT_CRITICAL", exit_only=True)
    assert transport.calls == ["token", "GGAL", "quote"]
    advance(7)
    observation = exit_reader.observe(GGAL, priority="EXIT_CRITICAL", exit_only=True)
    assert observation.current is None and transport.calls[-2:] == ["GGAL", "depth"]


def test_iol_scalping_reads_stream_ranking_with_zero_rest_permission(iol_gateway):
    _, client, transport, _ = iol_gateway
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_UNREGISTERED_CLIENT"):
        client.recent_trades(consumer="scalping")
    register(client, "scalping")
    assert client.recent_trades(consumer="scalping") == []
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_ROLE_SCOPE_DENIED"):
        client.market_read("depth", GGAL, consumer="scalping", priority="HOT")
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_UNREGISTERED_CLIENT"):
        client.prepare_trades([GGAL])
    assert transport.calls == []


def test_iol_gateway_rolling_budget_defers_without_waiting_or_requesting_book(iol_gateway):
    server, client, transport, advance = iol_gateway
    server._rest.governor.policy = CollectionPolicy(max_calls_per_minute=1)
    register(client, "scanner")
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
        client.market_read("quote", GGAL, consumer="scanner", priority="HOT")
    assert transport.calls == ["token"]
    advance(60)
    data, _ = client.market_read("quote", GGAL, consumer="scanner", priority="HOT")
    assert data["symbol"] == "GGAL" and transport.calls == ["token", "quote"]


def test_iol_registration_rejections_are_owner_bound_and_wire_free(iol_gateway, monkeypatch):
    server, client, transport, _ = iol_gateway
    pid = os.getpid()
    tick = server.process_starttime(pid)
    assert tick
    generation = client._pinned_owner[1]
    assert client._pinned_owner == (pid, generation)
    # The common registration contract must use IOL's lightweight local
    # identity, not reconstruct the full catalogue/trade coverage owner report.
    def forbidden_status():
        pytest.fail("registration must not reconstruct full provider status")
    monkeypatch.setattr(server, "owner_status", forbidden_status)
    packet = {"op": "register_client", "consumer": "scanner", "client_pid": pid,
              "client_starttime": tick}
    for request, peer, reason in (
            (packet, pid+1, "MARKET_GATEWAY_SUPERVISOR_PEER_DENIED"),
            (packet | {"client_starttime": "0"}, pid, "MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED"),
            (packet | {"extra": True}, pid, "MARKET_GATEWAY_SUPERVISOR_PEER_DENIED")):
        assert server.dispatch(request, peer_pid=peer) == {
            "schema": CONTROL_SCHEMA, "state": reason, "owner_pid": pid, "session_generation": generation}
        assert server.role_registry_status() == {}
    with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_ROLE_REGISTRATION_DENIED$"):
        client.register_client("scanner", pid=pid, proc_starttime="0")
    assert server.role_registry_status() == {}
    assert server.dispatch(packet | {"consumer": "orders"}, peer_pid=pid)["state"] == "IOL_GATEWAY_ROLE_SCOPE_DENIED"
    assert server.role_registry_status() == {}
    assert client.register_client("scanner", pid=pid, proc_starttime=tick)["state"] == "REGISTERED"
    assert server.role_registry_status() == {"scanner": {"pid": pid, "proc_starttime": tick}}
    assert client._request({"op": "submit_order"}, require_owner_identity=True)["state"] == "IOL_GATEWAY_REQUEST_DENIED"
    assert transport.calls == []


def test_iol_gateway_binds_roles_to_separate_processes_and_rejects_stale_generation(iol_gateway):
    server, client, transport, _ = iol_gateway
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_UNREGISTERED_CLIENT"):
        client.market_read("quote", GGAL, consumer="scanner", priority="HOT")
    register(client, "scanner")
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
        client.market_read("quote", (*GGAL[:4], "INMEDIATA"), consumer="scanner", priority="HOT")
    stale = {"op": "iol_market_read", "consumer": "scanner", "endpoint": "quote",
             "identity": list(GGAL), "priority": "HOT", "session_generation": "0" * 64}
    assert client._request(stale, require_owner_identity=True)["state"] == "IOL_GATEWAY_OWNER_CHANGED"
    assert client._request({"op": "submit_order"}, require_owner_identity=True)["state"] == "IOL_GATEWAY_REQUEST_DENIED"
    assert transport.calls == []
    # The foreign process uses the same Unix UID. Only its registered PID/birth
    # tick can use the EXIT role, and it cannot request a last trade for EXIT.
    child_code = """import json, sys
from pathlib import Path
from rc6_iol_market_gateway import IOLGatewayClient
from iol_rest_readonly_rc6 import IOLRestError
run_socket, identity = json.loads(sys.stdin.readline())
if run_socket:
    client = IOLGatewayClient(socket_path=Path(sys.argv[1]), timeout_seconds=5)
    client.owner_status()
    failures = []
    for role, priority in (("scanner", "HOT"), ("exit_reader", "EXIT_CRITICAL")):
        try:
            client.market_read("quote", identity, consumer=role, priority=priority)
        except IOLRestError as error:
            failures.append(str(error))
    payload, _ = client.market_read("depth", identity, consumer="exit_reader", priority="EXIT_CRITICAL")
    print(json.dumps([failures, payload["symbol"]]))
"""
    with subprocess.Popen([sys.executable, "-B", "-c", child_code, str(server.socket_path)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
        register(client, "exit_reader", child.pid)
        with pytest.raises(IOLRestError, match="IOL_GATEWAY_UNREGISTERED_CLIENT"):
            client.market_read("depth", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
        if os.environ.get("POROTA_IOL_OFFHOST_IPC") == "1":
            output, error = child.communicate(json.dumps([True, GGAL]) + "\n", timeout=10)
            assert child.returncode == 0, error
            assert json.loads(output) == [
                ["IOL_GATEWAY_UNREGISTERED_CLIENT", "IOL_GATEWAY_ROLE_SCOPE_DENIED"], "GGAL"]
        else:
            for role, priority, state in [
                    ("scanner", "HOT", "IOL_GATEWAY_UNREGISTERED_CLIENT"),
                    ("exit_reader", "EXIT_CRITICAL", "IOL_GATEWAY_ROLE_SCOPE_DENIED")]:
                packet = stale | {"consumer": role, "priority": priority,
                                  "session_generation": client._pinned_owner[1]}
                assert server.dispatch(packet, peer_pid=child.pid)["state"] == state
            packet = packet | {"endpoint": "depth"}
            assert server.dispatch(packet, peer_pid=child.pid)["payload"]["symbol"] == "GGAL"
            child.communicate(json.dumps([False, GGAL]) + "\n", timeout=10)
    assert transport.calls == ["token", "depth"]


def test_iol_book_selects_best_prices_and_rejects_ambiguous_best_size(tmp_path):
    market, transport = reader(tmp_path)
    depth = {"bids": [{"price": 98, "size": 4}, {"price": 99, "size": 5}],
             "asks": [{"price": 103, "size": 6}, {"price": 101, "size": 7}]}
    transport.overrides["depth"] = depth
    quote = market.observe(GGAL).quote
    assert (quote.bid, quote.bid_size, quote.ask, quote.ask_size) == (99, 5, 101, 7)
    depth["bids"].append({"price": 99, "size": 1})
    with pytest.raises(IOLRestError, match="IOL_BOOK_BEST_LEVEL_AMBIGUOUS"):
        market.observe(GGAL)


@pytest.mark.parametrize(("report", "fields", "reason"), [
    ("quote", {"currency": "USD"}, "IOL_QUOTE_CURRENCY_UNVERIFIED"),
    ("quote", {"settlement_term": "T0"}, "IOL_MARKET_IDENTITY_MISMATCH"),
    ("quote", {"last_updated": "2026-11-24T14:30:00"}, "IOL_MARKET_CLOCK_UNVERIFIED"),
    ("quote", {"last_updated": (AT - timedelta(seconds=121)).isoformat()}, "IOL_LAST_TRADE_STALE"),
    ("depth", {"last_updated": (AT + timedelta(seconds=1)).isoformat()}, "IOL_MARKET_CLOCK_IN_FUTURE"),
    ("depth", {"asks": []}, "IOL_BOOK_TWO_SIDED_UNVERIFIED"),
    ("depth", {"bids": [{"price": 101, "size": 1}]}, "IOL_BOOK_CROSSED"),
])
def test_iol_pair_rejects_unusable_data(tmp_path, report, fields, reason):
    market, transport = reader(tmp_path)
    transport.overrides[report] = fields
    with pytest.raises(IOLRestError, match=reason):
        market.observe(GGAL)
    assert ("depth" in transport.calls) == (report == "depth")


def test_iol_current_rejection_preserves_status_and_does_not_consume_depth(tmp_path):
    market, transport = reader(tmp_path)
    transport.reject = "quote"
    with pytest.raises(IOLRestError) as failure:
        market.observe(GGAL)
    assert (failure.value.status_code, failure.value.retry_after) == (429, 7)
    assert "depth" not in transport.calls
    assert market.observe(GGAL, exit_only=True).quote.last_kind == "REFERENCE"


def test_iol_response_update_clock_is_not_a_trade_clock(tmp_path):
    market, transport = reader(tmp_path)
    observation = IOLMarketReader(market.rest, clock=lambda: transport.now)
    with pytest.raises(IOLRestError, match="IOL_LAST_TRADE_CLOCK_UNVERIFIED"):
        observation.observe(GGAL)
    assert observation.observe(GGAL, exit_only=True).current is None


def test_iol_daily_ingest_preserves_canonical_history(tmp_path):
    market, transport = reader(tmp_path)
    history = HistoricalStore(str(tmp_path / "history.db"))
    kwargs = {"symbol": "GGAL", "instrument_type": "ACCIONES", "market": "BYMA", "currency": "ARS",
              "settlement": "A-24HS"}
    previous = AT - timedelta(days=4)
    append_candle(history, Candle(**kwargs, date=previous.date().isoformat(), open=98, high=102,
                                  low=97, close=101, volume=100, source="PPI_PRODUCTION_HISTORY",
                                  observed_at=previous.replace(hour=21, minute=1), volume_kind="QUANTITY"))
    with history.connect() as db:
        before = read_as_of(db, **kwargs, as_of=AT.isoformat())
    assert len(before) == 1
    reference = _source_store(tmp_path / "reference.db")
    day = (AT - timedelta(days=1)).date()
    query = {"symbol": "GGAL", "family": "ACCIONES", "market": "BCBA", "start": day, "end": day,
             "now": lambda: transport.now}
    with pytest.raises(ValueError, match="IOL_HISTORY_REFERENCE_STORE_REQUIRED"):
        ingest_daily_reference(market.rest, history, **query)
    assert transport.calls == []
    # 23 November is a holiday. Reject both that label and a lone print
    # from the previous completed session, then accept its native close.
    with pytest.raises(ValueError, match="WINDOW_IN_FUTURE"):
        ingest_daily_reference(market.rest, reference, **query)
    query.update(start=previous.date(), end=previous.date())
    transport.responses["bars"] = {"symbol":"GGAL", "market":"BCBA", "total_bars":1, "bars":[
        dict(timestamp=int(previous.timestamp()), datetime=previous.isoformat(), open=100,
             high=102, low=99, close=101, volume=200)]}
    with pytest.raises(ValueError, match="GRANULARITY_UNVERIFIED"):
        ingest_daily_reference(market.rest, reference, **query)
    closing = previous.replace(hour=21, minute=0)
    transport.responses["bars"] = {"symbol":"GGAL", "market":"BCBA", "total_bars":1, "bars":[
        dict(timestamp=int(closing.timestamp()), datetime=closing.isoformat(), open=100,
             high=102, low=99, close=101, volume=200)]}
    assert ingest_daily_reference(market.rest, reference, **query)["versions_appended"] == 1
    assert ingest_daily_reference(market.rest, reference, **query)["versions_appended"] == 0
    with reference.connect() as db:
        row = db.execute("SELECT source,price_basis,currency,settlement FROM history_versions_v2").fetchone()
        assert tuple(row) == ("IOL_REST", "SOURCE_REPORTED", "UNKNOWN", "UNKNOWN")
    with history.connect() as db:
        assert read_as_of(db, **kwargs, as_of=AT.isoformat()) == before


def test_predeploy_packaging_and_promotion_reject_testing_tree(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repository), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.email", "ci@example.invalid")
    git("config", "user.name", "CI")
    (repository / "fixture.py").write_text("pass\n")
    git("add", "fixture.py")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    marker = repository / TESTING_ONLY_MARKER
    marker.parent.mkdir(parents=True)
    marker.write_text('{"release_allowed":false}\n')
    git("add", TESTING_ONLY_MARKER)
    git("commit", "-qm", "test candidate")
    head = git("rev-parse", "HEAD")
    with pytest.raises(ValueError, match=RELEASE_BLOCKED):
        classify(repository, base, head)
    bundle = tmp_path / "release.tgz"
    with pytest.raises(ValueError, match=RELEASE_BLOCKED):
        build_bundle(repository, bundle)
    assert not bundle.exists()
    with pytest.raises(ValueError, match=RELEASE_BLOCKED):
        promotion_source(repository, head)


@pytest.mark.parametrize(("counter", "expected"), [(1800, "1800"), (-1, None), (None, None)])
def test_iol_archive_distinguishes_day_nominals_from_trade_matching_field(tmp_path, iol_gateway, counter, expected):
    from rc6_iol_trade_stream import last_trade

    server, client, transport, _ = iol_gateway
    register(client, "scanner")
    event = {"type": "T", "code": 200, "msg": {"S": GGAL[0], "M": "BCBA", "T": transport.term,
             "D": (transport.now - timedelta(seconds=2)).isoformat(), "P": transport.price, "X": 100}}
    if counter is not None:
        event["msg"]["TS"] = counter
    wire, evidence = last_trade(event, transport.now - timedelta(seconds=1))
    server.trade_stream = SimpleNamespace(want=lambda key: None,
        observation=lambda key: (evidence, "") if key == wire else (None, "IOL_TRADE_SAMPLE_ABSENT"),
        state="SUBSCRIBED")
    market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
    store = PaperStore(str(tmp_path / "volume.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    assert record_iol_trade_sample(store, market.observe(GGAL), as_of=transport.now)
    with store.connect() as db:
        raw, = db.execute("SELECT body_json FROM historical_raw_archive").fetchone()
    archived = json.loads(raw).get("iol_day_counter")
    if expected is None:
        assert archived is None
    else:
        assert archived == {"nominals": expected, "gateway_generation": server._generation}


@pytest.mark.parametrize("interval_seconds, native_only", [(60, False), (30, False), (30, True)])
def test_iol_scalping_native_consumes_interval_receipts_and_revokes_counter_reset(
        tmp_path, monkeypatch, iol_gateway, interval_seconds, native_only):
    import bu_instrument_catalog as catalog
    import bv_paper_runtime as runtime
    import cf_intraday_scalping as scalping
    from rc6_dynamic_universe.runtime import read_runtime
    from rc6_iol_intraday import read_windows, stream_window
    from rc6_iol_market_data import iol_trade_stream_key
    from rc6_iol_trade_stream import last_trade
    import rc6_paper_admission_gate as admission
    from tests.test_rc6_ppi_gateway_family_ready import ReplayClock, _preopen

    server, client, transport, advance = iol_gateway
    register(client, "scanner")
    register(client, "exit_reader")
    if native_only:
        register(client, "scalping")
    store = PaperStore(str(tmp_path / "scalping-volume.db"))
    scalping.init_schema(store)
    from bf_production_paper_observer import _support_schema
    _support_schema(store)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(ReplayClock, "value", AT)
    monkeypatch.setattr(catalog, "datetime", ReplayClock)
    monkeypatch.setattr(admission, "datetime", ReplayClock)
    monkeypatch.setattr(runtime, "now_iso", lambda: transport.now.isoformat())
    _preopen(tmp_path, monkeypatch, iol=True)
    record = catalog.normalize_record({"ticker": GGAL[0], "type": GGAL[1],
        "market": GGAL[2], "currency": GGAL[3], "_discovery_source": "PPI_PRIMARY"},
        GGAL[4], AT.isoformat(), "OFFHOST_PPI_IDENTITY_FIXTURE")
    with store.connect() as db:
        catalog.persist(db, record)
        catalog.sync_candidate_universe(db, AT.isoformat())
    record = catalog.iol_spot_catalog(store, now=AT)[GGAL]
    contract = catalog.contract_for(record)
    counter, stream_session = 1000, "a" * 64
    series = []

    def trade_evidence(key):
        event = {"type": "T", "code": 200, "msg": {"S": GGAL[0], "M": "BCBA", "T": transport.term,
                 "D": (transport.now - timedelta(seconds=2)).isoformat(), "P": transport.price,
                 "X": 100, "TS": counter}}
        wire, evidence = last_trade(event, transport.now - timedelta(seconds=1))
        assert wire == key
        return {**evidence, "stream_session": stream_session}

    server.trade_stream = SimpleNamespace(want=lambda key: None,
                                          observation=lambda key: (trade_evidence(key), ""),
                                          trade_series=lambda key: series if key == iol_trade_stream_key(GGAL) else [],
                                          state="SUBSCRIBED")
    market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
    last_sample_index = 14 * 60 // interval_seconds + 1

    def sample(index):
        advance(60)
        transport.now = AT + timedelta(seconds=interval_seconds * index)
        ReplayClock.value = transport.now
        transport.price = 100 + index
        if native_only:
            series.append(trade_evidence(iol_trade_stream_key(GGAL)))
            if index < last_sample_index:
                series_rows, generation = client.scalping_trades(GGAL)
                return {GGAL: stream_window(series_rows, generation, GGAL, transport.now)}
        observation = market.observe(GGAL, contract=contract)
        store.add_quote(observation.quote)
        if native_only:
            series_rows, generation = client.scalping_trades(GGAL)
            return {GGAL: stream_window(series_rows, generation, GGAL, transport.now, quote=observation.quote)}
        assert record_iol_trade_sample(store, observation, as_of=transport.now)
        with store.connect() as db:
            return read_windows(db, transport.now)

    initial_calls = len(transport.calls)
    for index in range(last_sample_index + 1):
        counter += 17
        windows = sample(index)
        assert len(windows[GGAL]["points"]) == index
    if native_only:
        calls = len(transport.calls)
        reader = IOLGatewayMarketReader(client, consumer="scalping", clock=lambda: transport.now)
        windows = {}
        assert not scalping._merge_iol_stream_windows(reader, store, windows, (GGAL,), transport.now)
        assert len(transport.calls) == calls
        assert len([path for path in transport.calls[initial_calls:] if path != "token"]) == 3
        assert windows[GGAL]["source"] == "IOL_GATEWAY_TRADE_SERIES"
    assert all(point["volume"] == Decimal(17) for point in windows[GGAL]["points"])
    assert scalping.evaluate_candidate(store, record, at=transport.now, iol_windows=windows) == "BUY_CANDIDATE"
    assert (GGAL in read_runtime(store.path, as_of=transport.now, market_provider="IOL_REST")["iol_windows"]) != native_only
    with store.connect() as db:
        payload, = db.execute("SELECT payload_json FROM decision_evidence_snapshots").fetchone()
        inputs = json.loads(payload)["inputs_used"]
        evidence = inputs["entry_signal_inputs"]
        assert evidence["volume_contract"]["unit"] == "NOMINAL"
        assert len(evidence["iol_interval_receipts"]) == 15
        receipt = inputs["economics"]["cost_contract"]
        assert receipt["market_data"]["identity"] == list(GGAL)
        assert receipt["tariff_provenance"]["iol_tariff_evidence"] == "NO_VERIFICADO"
        quote = PaperStore.quote_from_snapshot(PaperStore.latest_quote_row(db,
            dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), GGAL))))
        end = windows[GGAL]["points"][-1]["event_at"]
        window_receipt = inputs["economics"].get("iol_window_receipt")
        assert bool(window_receipt) is native_only
        assert not scalping.scalping_intraday_reason(db, GGAL, transport.now, quote=quote, iol_window_end=end,
                                                     iol_window_receipt=window_receipt)
        assert db.execute("SELECT COUNT(*) FROM ppi_intraday_points").fetchone()[0] == 0
    monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
    # This fixture tests the full native receipt-to-fill path. Keep the general
    # engine SHADOW, but provide a synthetic target that genuinely covers the
    # exact cost contract and net reward/risk; production defaults stay intact.
    monkeypatch.setenv("PAPER_ECONOMIC_GATE_MODE", "REPORT_ONLY")
    monkeypatch.setenv("PAPER_SCALPING_TARGET_GAIN_PCT", ".06")
    supervisor = PositionExitSupervisor(runtime.broker_from_environment(store),
                                        clock_fn=lambda: transport.now.isoformat())
    supervisor.tick()
    exit_policy = runtime.PaperSessionPolicy()
    exit_reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: transport.now)
    state, detail, _ = runtime._collect_iol_exit_round(exit_reader, store, exit_policy, transport.now,
        Event(), beat=lambda: None, deadline_seconds=5)
    assert state == "READY"
    runtime._reader_status_write(store, state, detail)
    with monkeypatch.context() as new_fees:
        new_fees.setenv("FEE_ACCIONES_COMISION", "0.2")
        assert scalping.promote_paper_candidate(store, record, at=transport.now) == (
            "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION")
    assert scalping.promote_paper_candidate(store, record, at=transport.now) == "OPENED_SIMULATED"
    position, = store.open_positions()
    assert position["symbol"] == GGAL[0]
    features = json.loads(position["features_json"])
    assert features["execution_style"] == "SCALPING_PAPER"
    assert features["economics_mode"] == "BINDING"
    assert features["economics"]["passed"] is True
    stream_session = "b" * 64
    counter += 17
    assert len(sample(last_sample_index + 1)[GGAL]["points"]) == last_sample_index + 1
    counter = 1
    assert sample(last_sample_index + 2)[GGAL]["points"] == []
    advance(60)
    transport.now += timedelta(minutes=1)
    transport.price = float(Decimal(position["target_price"]) + Decimal("0.30"))
    state, detail, _ = runtime._collect_iol_exit_round(exit_reader, store, exit_policy, transport.now,
        Event(), beat=lambda: None, deadline_seconds=5)
    assert state == "READY" and "verified_books=1; budget_round=COMPLETE" in detail
    position_key = tuple(position[name] for name in ("symbol", "asset_class", "settlement", "currency", "market"))
    verdict, = supervisor.tick({position_key: store.latest_quote(position)})
    assert (verdict.state, verdict.cause) == ("CLOSED", "TAKE_PROFIT_PAPER")
    assert scalping.promote_paper_candidate(store, record, at=transport.now) == "IOL_INTERVAL_VOLUME_UNVERIFIED"
    assert not read_runtime(store.path, as_of=transport.now, market_provider="IOL_REST")["iol_windows"]
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def _archived_scalping_trade(db, key, number, trade_at, received_at):
    from bl_candle_engine import archive_raw

    receipt = f"{number:064x}"
    assert archive_raw(db, origin="IOL_REST_TRADE_SAMPLE", row_key=receipt, quality="SAMPLED",
                       recorded_at=received_at, payload={"identity": key, "trade_at": trade_at.isoformat(),
                       "wire_sha256": receipt, "price": "100",
                       "iol_day_counter": {"nominals": str(number), "gateway_generation": "a" * 64,
                                           "stream_session": "b" * 64}})


def test_iol_scalping_reads_complete_window_for_selected_identity(tmp_path):
    from bl_candle_engine import init_schema
    from rc6_iol_intraday import read_windows

    store = PaperStore(tmp_path / "scalping-scoped-windows.sqlite")
    init_schema(store)
    other_currency = (GGAL[0], GGAL[1], GGAL[2], "USD", GGAL[4])
    with store.connect() as db:
        for number in range(16):
            event = AT - timedelta(seconds=2, minutes=15 - number)
            _archived_scalping_trade(db, GGAL, number + 1, event, event + timedelta(seconds=1))
        for number in range(1024):
            event = AT - timedelta(microseconds=number + 10)
            _archived_scalping_trade(db, other_currency, number + 32, event, event)
        db.execute("""INSERT INTO historical_raw_archive(origin,row_key,body_hash,recorded_at,quality,body_json)
            VALUES('IOL_REST_TRADE_SAMPLE','broken','broken',?,'SAMPLED','{')""", (AT.isoformat(),))
        assert GGAL not in read_windows(db, AT)
        windows = read_windows(db, AT, identities=(GGAL, GGAL))
        assert list(windows) == [GGAL]
        assert len(windows[GGAL]["points"]) == 15
        assert all(point["volume"] == Decimal(1) for point in windows[GGAL]["points"])
        assert read_windows(db, AT, identities=()) == {}


def test_discovery_rechecks_the_exact_trade_at_rest_dispatch():
    from bf_production_paper_observer import _refresh_iol_trade_before_dispatch

    received = []

    def coverage(identities):
        received.extend(identities)
        return [{"identity": list(GGAL), "state": "TRADE_OBSERVED",
                 "trade_at": (AT - timedelta(seconds=1)).isoformat()}]

    reader = SimpleNamespace(trade_coverage=coverage)
    assert _refresh_iol_trade_before_dispatch(reader, GGAL, "IOL_TRADE_SAMPLE_ABSENT", None, AT) == "TRADE_FRESH"
    assert _refresh_iol_trade_before_dispatch(reader, GGAL, "TRADE_FRESH", AT - timedelta(seconds=121), AT) == "TRADE_FRESH"
    assert _refresh_iol_trade_before_dispatch(reader, GGAL, "TRADE_FRESH", AT, AT) is None
    assert received == [GGAL, GGAL]


def _reject_retired_selection_imports(monkeypatch):
    original = builtins.__import__

    def checked(name, *args, **kwargs):
        if name == "rc6_shadow_runtime" or name.startswith("rc6_shadow_runtime."):
            pytest.fail("IOL dependency on the retired selection publisher")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", checked)


@pytest.mark.parametrize("scenario", ["valid", "owner_changed", "expired", "missing", "no_hot"])
def test_iol_scalping_worker_prioritizes_stream_but_requires_rest_confirmed_window(tmp_path, monkeypatch, scenario):
    import bu_instrument_catalog as catalog
    import cf_intraday_scalping as scalping
    import rc6_iol_market_gateway as gateway
    from bl_candle_engine import init_schema
    from rc6_readonly_unix_transport import SharedFeedUnavailable

    store = PaperStore(tmp_path / "scalping-ws-priority.sqlite")
    init_schema(store)
    first, second, warm, unselected = ((ticker, *GGAL[1:]) for ticker in ("YPFD", "GGAL", "PAMP", "ALUA"))
    confirmed = (first, second, warm, unselected)
    unconfirmed = ("NOBOOK", *GGAL[1:])
    with store.connect() as db:
        for index, key in enumerate(confirmed):
            for number in range(16):
                event = AT - timedelta(seconds=2, minutes=15 - number)
                _archived_scalping_trade(db, key, 16 * index + number + 1, event, event)

    def latest():
        if scenario == "owner_changed":
            raise SharedFeedUnavailable("IOL_GATEWAY_OWNER_CHANGED")
        if scenario == "missing":
            return []
        event = AT - timedelta(seconds=121 if scenario == "expired" else 3)
        observations = [{"identity": key, "state": "TRADE_OBSERVED", "received_at": AT.isoformat(),
                         "trade_at": event.isoformat()} for key in (unconfirmed, first, second, warm)]
        if scenario != "no_hot":
            for item in observations[:3]:
                item.update(quote_at=AT.isoformat(), spread_bps=10)
        return observations

    _reject_retired_selection_imports(monkeypatch)
    monkeypatch.setattr(gateway, "connect_iol_gateway_reader",
                        lambda database, *, consumer: FakeScalpingStream(consumer, latest))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(catalog, "iol_spot_catalog",
                        lambda *_, **__: {key: key for key in (*confirmed, unconfirmed)})
    evaluated, selections = [], []

    def evaluate(_store, key, *, at, iol_windows):
        evaluated.append(key)
        assert len(iol_windows[key]["points"]) == 15
        return "HOLD"

    monkeypatch.setattr(scalping, "evaluate_candidate", evaluate)
    monkeypatch.setattr(scalping, "_heartbeat", lambda *_, **kw: selections.append(json.loads(kw["detail"]))
                        if "detail" in kw else None)
    stop = Event()
    monkeypatch.setattr(stop, "wait", lambda _: stop.set())
    scalping.run_worker(store, stop, clock_fn=lambda: AT)
    if scenario == "valid":
        assert evaluated == [first, second]
        assert selections[0]["observed"] == [list(first), list(second)]
        assert selections[0]["priority_source"] == "IOL_WEBSOCKET"
    elif scenario == "no_hot":
        assert not evaluated
        assert selections[0]["priority_reason"] == "IOL_WS_NO_HOT_CANDIDATES"
    else:
        assert set(evaluated) == set(confirmed)
        assert selections[0]["priority_source"] == "BASELINE"
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


class FakeScalpingStream:
    def __init__(self, consumer, recent_trades):
        assert consumer == "scalping"
        self.recent_trades = recent_trades

    def close(self):
        pass


@pytest.mark.parametrize("asset_reused", (False, True))
def test_iol_dynamic_capacity_uses_completed_live_cycle_evidence(asset_reused):
    from rc6_dynamic_universe.iol_capacity import cycle_evidence, paper_capacity, safe_iol_capacity
    from rc6_dynamic_universe.live import plan_observations
    from tests.test_rc6_dynamic_orchestrator import OPEN, catalog, frozen, identity, obs

    instruments = catalog(4)
    keys = [identity(asset) for asset in instruments]
    cycles = []
    budget = {"calls_per_minute": 60, "scanner_batch_limit": 4, "scanner_calls_per_instrument": 3,
              "batches_per_minute": 1, "planned_exit_calls": 2}
    checkpoint = None
    freeze = frozen(instruments)
    calls_per_identity = 2 if asset_reused else 3
    for minute in range(1, 10):
        start = OPEN + timedelta(minutes=minute)
        at = start + timedelta(seconds=6)
        metrics = {"provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED",
                   "session_generation": "a" * 64,
                   "wire_attempts": calls_per_identity * len(keys) * minute, "rate_limited_attempts": 0}
        if asset_reused:
            metrics["wire_usage"] = {"scanner_asset_reuses_total": len(keys) * minute}
        pairs = [[list(key), start.isoformat(), (start + timedelta(seconds=1)).isoformat(), at.isoformat(),
                  metrics["session_generation"]] for key in keys]
        cycles.append({**cycle_evidence(metrics, pairs, budget, complete=True),
                       "started_at": start.isoformat(), "finished_at": at.isoformat()})
        observation = {**obs(instruments[0], start, source="IOL_REST", endpoint="current"),
                       "received_at": at.isoformat(), "is_trade": True}
        bundle = {"catalog": instruments, "as_of": at, "session_open": OPEN, "market_provider": "IOL_REST",
                  "observations": [observation], "rankings": freeze["payload"],
                  "safety": {"mode": "SIMULATION", "real_orders_sent": 0, "real_routes": "NOT_CALLED"},
                  "capacity_report": cycles[-3:], "frozen": {"SCALPING": freeze, "EQUITY_SPOT": freeze}}
        checkpoint = plan_observations(bundle, previous=checkpoint)
        assert checkpoint["mode"] == "OBSERVE_ONLY"
        assert checkpoint["real_routes"] == "NOT_CALLED"
        row = checkpoint["engines"]["EQUITY_SPOT"]["telemetry"][0]
        if minute == 1:
            assert row["state"] == "DISCOVERY"
        if minute == 3:
            assert row["state"] == "WARM"
    assert row["state"] == "HOT" and row["signal_result"] == "SAMPLES_READY"
    assert not row["entry_authority"] and checkpoint["real_orders_sent"] == 0
    assert checkpoint["engines"]["EQUITY_SPOT"]["capacity"]["safe_limit"] == 3
    assert checkpoint["engines"]["SCALPING"]["telemetry"][0]["signal_result"] == "NOT_READY"
    changed = [*cycles[-3:-1], {**cycles[-1], "rate_limited_attempts": 1}]
    assert safe_iol_capacity(changed, as_of=at)["reason_codes"] == ["IOL_CAPACITY_RATE_LIMITED"]
    assert safe_iol_capacity(cycles[-3:], as_of=at + timedelta(minutes=3))["safe_limit"] == 0
    if asset_reused:
        deficient = {**cycles[-1], "wire_attempts": metrics["wire_attempts"] - 1}
        assert safe_iol_capacity([*cycles[-3:-1], deficient], as_of=at)["reason_codes"] == [
            "IOL_CAPACITY_WIRE_COUNTER_INVALID"]
        unproven = {key: value for key, value in cycles[-1].items() if key != "scanner_asset_reuses_total"}
        assert safe_iol_capacity([*cycles[-3:-1], unproven], as_of=at)["reason_codes"] == [
            "IOL_CAPACITY_WIRE_COUNTER_INVALID"]
        assert paper_capacity(cycles[-3:], metrics, budget, as_of=at)["safe_limit"] == 3
        status = paper_capacity(cycles[-3:], {**metrics, "wire_usage": {}}, budget, as_of=at)
        assert status["reason_codes"] == ["IOL_CAPACITY_OWNER_OR_BUDGET_CHANGED"]


@pytest.mark.parametrize("failure", [None, "stale", "future", "duplicate", "wrong_currency"])
def test_iol_scanner_prioritizes_websocket_without_retired_publication(tmp_path, monkeypatch, failure):
    import bf_production_paper_observer as scanner

    store = PaperStore(tmp_path / "dynamic-scanner.sqlite")
    keys = [(f"TEST{i}", *GGAL[1:]) for i in range(32)]
    opened, hot, warm = (keys[i] for i in (0, -1, -2))

    def request(key):
        return key[0], key[1], key[4]

    monkeypatch.setattr(store, "open_positions", lambda: [
        {"symbol": opened[0], "asset_class": opened[1], "settlement": opened[4]}])
    monkeypatch.setattr(scanner.financial_catalog, "iol_spot_catalog", lambda *_, **__: keys)
    monkeypatch.setattr(scanner, "INTERVAL", 60)
    monkeypatch.setattr(scanner, "ACTIVE_SYMBOL_LIMIT", 8)
    monkeypatch.setattr(scanner, "now_iso", lambda: AT.isoformat())
    _reject_retired_selection_imports(monkeypatch)
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, cursor_after, detail)")
    trade_at = AT - timedelta(seconds=3)
    received_at = AT - timedelta(seconds=2)
    if failure == "stale":
        trade_at = AT - timedelta(seconds=121)
    elif failure == "future":
        received_at = AT + timedelta(seconds=1)
    rows = [{"identity": list(key), "state": "TRADE_OBSERVED", "trade_at": trade_at.isoformat(),
             "received_at": received_at.isoformat()} for key in (warm, hot)]
    rows[1].update(quote_at=AT.isoformat(), spread_bps=20)
    if failure == "wrong_currency":
        for row in rows:
            row["identity"][3] = "USD" if GGAL[3] == "ARS" else "ARS"
    already_confirmed = {key: (trade_at, received_at) for key in (hot, warm)} if failure == "duplicate" else None
    live_budget = {"wire_budget": {"capacity_per_minute": 120, "available_scanner": 24, "reserved_exit": 24}}
    baseline, _, _, _, base_plan = scanner._cycle_plan(store, iol=True, iol_metrics=live_budget)
    selected, total, _, _, plan = scanner._cycle_plan(store, iol=True, iol_metrics=live_budget,
        iol_trades=rows, iol_confirmed=already_confirmed)

    assert total == len(keys)
    assert len(selected) == len(baseline) <= plan["iol_rest_budget"]["scanner_batch_limit"] == 8
    assert selected[0] == request(opened)
    assert set(base_plan["cold"]) <= set(selected)
    assert plan["opening_identities"] == base_plan["opening_identities"]
    if failure:
        assert selected == baseline
        assert plan["iol_dynamic_selection"]["status"] == "BASELINE"
    else:
        assert plan["iol_dynamic_selection"]["status"] == "APPLIED"
        assert selected[:3] == (request(opened), request(hot), request(warm))
        assert [row["priority"] for row in plan["read_scopes"][:3]] == ["OPENED_CRITICAL", "HOT", "WARM"]
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
