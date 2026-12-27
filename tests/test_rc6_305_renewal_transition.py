"""Offline REST owner, stream and scanner at the local renewal boundary."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from itertools import count
import json
import socket
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as scanner
import bv_paper_runtime as runtime
import rc6_iol_market_gateway as gateway
import rc6_operational_alerts as alerts
from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_depth_shadow import DepthShadow
from rc6_iol_trade_stream import IOLTradeStreamPool
from tests.test_rc6_299_iol_lifetime import NOW, owner
from tests.test_rc6_iol_migration_offhost import GGAL, open_fixture_iol_gateway, register
from tests.test_rc6_iol_operational_alerts import AUTH, MARKET, RECOVERY, RED, START, notices


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("This fixture must not open an Internet connection")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(scanner, "_public_probe", lambda *_, **__: None)


@pytest.fixture
def transition(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, wire, advance):
        register(client, "scanner")
        register(client, "exit_reader")
        rest = server._rest
        rest.owner_managed_auth = True
        pool = server.trade_stream = IOLTradeStreamPool(rest.stream_bearer, clock=lambda: wire.now)
        pool.depth_shadow = DepthShadow(timer=lambda: wire.now.timestamp())
        server.refresh_scope(server.allowed, opened=(GGAL,), live_candidates=(GGAL,))

        def read(endpoint):
            client.market_read(endpoint, GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")

        read("asset")
        wire.now += timedelta(seconds=835)
        advance(835)
        read("asset")
        for stream in pool._streams:
            stream._set_state("SUBSCRIBED", rest.stream_bearer(), stream._keys())
        before = client.owner_status()
        read("depth")
        wire.now += timedelta(seconds=5)
        advance(5)
        after = client.owner_status()
        assert before["authenticated"] and before["trade_stream_state"] == "SUBSCRIBED"
        assert not after["authenticated"] and after["trade_stream_state"] == "WAITING_FOR_BEARER"
        assert not rest.session_current and rest.stream_bearer() is None
        assert wire.calls == ["token", "GGAL", "GGAL", "depth"]
        yield before, after, client, rest, wire, read


def test_local_deadline_is_only_a_status_bit_and_a_read_still_renews_once(transition):
    before, after, client, rest, wire, read = transition
    assert before["local_renewal_due"] is False and after["local_renewal_due"] is True
    assert alerts.local_renewal_transition(before, after)
    assert alerts.auth_failure_cause(alerts.LOCAL_RENEWAL_DUE, before, after) is None
    assert client.owner_status()["local_renewal_due"] is True
    assert wire.calls.count("token") == 1
    assert "OFFHOST" not in json.dumps(after) and "grant_started_at" not in json.dumps(after)
    read("depth")
    assert rest.session_current and client.owner_status()["local_renewal_due"] is False
    assert wire.calls == ["token", "GGAL", "GGAL", "depth", "token", "depth"]


def test_attempt_disarms_before_io_and_a_failed_grant_cannot_look_pending(transition, monkeypatch):
    _, _, client, rest, wire, _ = transition
    assert client.owner_status()["local_renewal_due"] is True

    def fail(now):
        assert rest.local_renewal_due is False
        raise IOLRestError("IOL_REST_AUTH_ON_HOLD", status_code=401)

    monkeypatch.setattr(rest, "_session", fail)
    with pytest.raises(IOLRestError, match="IOL_REST_AUTH_ON_HOLD"):
        rest.authenticate()
    assert rest.active and not rest.session_current
    assert not client.owner_status()["local_renewal_due"] and wire.calls.count("token") == 1


def test_older_owner_without_explicit_proof_is_never_treated_as_pending(transition, monkeypatch):
    before, _, client, rest, *_ = transition
    monkeypatch.delattr(type(rest), "local_renewal_due")
    after = client.owner_status()
    assert after["local_renewal_due"] is False and not alerts.local_renewal_transition(before, after)


def test_prior_process_and_elapsed_window_cannot_claim_local_renewal(tmp_path):
    clock, calls = [NOW], []
    first = owner(tmp_path, clock, calls, {"expires_in": 120})
    first.authenticate()
    restart = owner(tmp_path, clock, calls, {"expires_in": 120})
    restart.authenticate()
    clock[0] += 90
    assert first.local_renewal_due and not restart.local_renewal_due
    assert first.stream_bearer() is None and not first.session_current
    clock[0] += 30
    assert not first.local_renewal_due and calls == ["password"]


def test_http_success_with_bad_envelope_is_not_a_clean_transition(tmp_path, monkeypatch):
    clock, calls = [NOW], []
    client = owner(tmp_path, clock, calls, {"expires_in": 900})
    client.authenticate()
    clock[0] += 839
    reply = BytesIO(b'{"error":"invalid","data":null}')
    reply.status = 200
    monkeypatch.setattr(client.opener, "open", lambda *a, **kw: reply)
    with pytest.raises(IOLRestError, match="IOL_REST_RESPONSE_UNVERIFIED"):
        client.read_market_data("depth", "GGAL", "BCBA", "T1")
    clock[0] += 1
    assert not client.local_renewal_due and calls == ["password"]


@pytest.mark.parametrize("route,allowed", [
    ("collector/asset/404", True), ("collector/quote/404", True),
    ("collector/depth/404", False), ("scanner/asset/404", False), ("exit_reader/asset/404", False),
    ("exit_reader/depth/401", False), ("health/oauth/200", False), ("scanner/quote/403", False),
    ("scanner/quote/429", False), ("exit_reader/depth/500", False), ("collector/quote/TRANSPORT_ERROR", False),
])
def test_only_unrelated_catalogue_misses_can_coexist_with_a_clean_transition(transition, route, allowed):
    before, after, *_ = transition
    # The cumulative counter includes this read at the end in either case.
    after["wire_attempts"] += 1
    for target in (before, after):
        target["wire_usage"]["http_results"][route] = 1
        target["wire_usage"]["attempts_last_minute"] += 1
        target["wire_budget"]["used_last_minute"] += 1
        if target is before:
            target["wire_attempts"] += 1
        assert alerts.local_renewal_transition(before, after) is allowed
        del target["wire_usage"]["http_results"][route]
        target["wire_usage"]["attempts_last_minute"] -= 1
        target["wire_budget"]["used_last_minute"] -= 1


@pytest.mark.parametrize("field,value", [
    ("local_renewal_due", 1), ("local_renewal_due", False), ("authenticated", True),
    ("session_generation", "e"*64), ("owner_pid", -1), ("registered_clients", {}),
    ("state", "CLOSED"), ("trade_stream_configured", False), ("local_ipc.peer_closed", {"owner_status": 1}),
    ("trade_coverage.protected_desired", 2), ("wire_budget.used_last_minute", 1),
    ("wire_budget.reserved_auth", 0), ("wire_usage", None),
    ("trade_stream_state", "SUBSCRIBED"), ("trade_coverage.pool_state", "DEGRADED"),
    ("trade_coverage.depth_shadow.generation", True), ("trade_coverage.depth_shadow.generation", 2),
    ("trade_coverage.depth_shadow.generation_ms", 0), ("trade_coverage.protected_subscribed", 1),
    ("trade_coverage.degradation_reason", "IOL_WS_AUTH_REJECTED"),
    ("wire_budget.cooldown_seconds", 1), ("wire_budget.available_non_exit", 0),
    ("rate_limited_attempts", 1), ("wire_attempts", 3), ("wire_usage.attempts_last_minute", True),
    ("catalog_scope_state", "LAST_VERIFIED"), ("trade_coverage", None),
])
def test_incomplete_or_inconsistent_cuts_cannot_retain_the_reader(transition, field, value):
    before, after, *_ = transition
    target = after
    *path, leaf = field.split(".")
    for part in path:
        target = target[part]
    target[leaf] = value
    assert not alerts.local_renewal_transition(before, after)


def test_a_recycled_pid_or_invalid_owner_cannot_keep_the_link(transition):
    before, after, *_ = transition
    for status in (before, after):
        status["registered_clients"]["scanner"]["proc_starttime"] = "0"
    assert not alerts.local_renewal_transition(before, after)


def test_before_must_have_subscriptions_and_a_consistent_pool(transition):
    before, after, *_ = transition
    before["trade_coverage"]["pool_state"] = "WAITING_FOR_BEARER"
    assert not alerts.local_renewal_transition(before, after)
    before["trade_coverage"].update(pool_state="SUBSCRIBED", continuous_subscribed=0, rotating_subscribed=0)
    assert not alerts.local_renewal_transition(before, after)


@pytest.mark.parametrize("fault", [None, "repeat", "transport", "unproven"])
def test_scanner_keeps_hold_and_incident_until_two_new_pairs(transition, tmp_path, monkeypatch, fault):
    before, after, _, _, wire, _ = transition
    healthy = deepcopy(before)
    if fault == "unproven":
        after.pop("local_renewal_due", None)
    if fault == "transport":
        after["wire_usage"]["http_results"] = {"scanner/quote/TRANSPORT_ERROR": 1, "exit_reader/asset/200": 1}
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    monkeypatch.setattr(scanner, "DB_PATH", str(tmp_path / "paper.sqlite"))
    store = scanner.runtime_store(scanner.DB_PATH)
    monkeypatch.setattr(scanner, "STOP", False)
    tick = count()
    monkeypatch.setattr(scanner, "now_iso", lambda: (START + timedelta(milliseconds=next(tick))).isoformat())
    monkeypatch.setattr(scanner.signal, "signal", lambda *_: None)
    monkeypatch.setattr(scanner.operations, "service_tick", lambda *_: None)
    monkeypatch.setattr(scanner, "_market_phase", lambda: "OPEN")
    monkeypatch.setattr(scanner, "_announce_phase", lambda *_: None)
    monkeypatch.setattr(scanner, "_publish_economic_shadow_health", lambda *_: None)
    monkeypatch.setattr(scanner, "_refresh_iol_trade_before_dispatch", lambda *_, **__: None)
    broker = SimpleNamespace(on_quote=lambda *_, **__: None, settle_cauciones=lambda: None,
                             mark_equity=lambda *_: None, quote_max_age_seconds=30, trade_max_age_seconds=60)
    monkeypatch.setattr(runtime, "broker_from_environment", lambda *_, **__: broker)
    request = (GGAL[0], GGAL[1], GGAL[4])
    scope = dict(request=request, identity=GGAL, priority="HOT")
    monkeypatch.setattr(scanner, "_runtime_readiness", lambda *_, **__: (
        {"matched": []}, [request], 1, 0, 0, {"feasible": False, "active_plan": {
            "catalog_status": "AVAILABLE", "read_scopes": [scope]}}))
    cuts = iter([before, after] + ([after, after] if fault == "repeat" else [healthy]*4))
    results, closed = [], []

    class Reader:
        @property
        def metrics(self):
            return next(cuts)

        def recent_trades(self):
            return ()

        def close(self):
            closed.append(len(results))

    monkeypatch.setattr(gateway, "connect_iol_gateway_reader", lambda *_, **__: Reader())

    def read(*args, identity, **kwargs):
        at = scanner.now_iso()
        return scanner.Quote(*identity[:2], identity[4], *(Decimal("100") for _ in range(5)), at,
            currency="ARS", market="BYMA", metadata_source="IOL_REST", trade_at=at, book_at=at,
            last_kind="TRADE", opening_block_reason="CONTRACT_UNVERIFIED",
            iol_trade_evidence={"identity": list(identity), "trade_at": at, "received_at": at,
                                "gateway_generation": before["session_generation"]})

    def finish(*args, **kwargs):
        with store.connect() as db:
            health = dict(db.execute("SELECT component,state FROM api_health"))
            detail = db.execute("SELECT detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1").fetchone()[0]
            scan = json.loads(detail.split("factibilidad=")[1])["paper_family_scan"]
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        results.append((health[AUTH], health[MARKET], scan["hold_reason"], [r["kind"] for r in notices(store)]))
        scanner.STOP = bool(closed) or len(results) == 3
        return None, ()

    monkeypatch.setattr(scanner, "_read_scanner_quote", read)
    monkeypatch.setattr(scanner, "_wait_iol_activity", finish)
    monkeypatch.setattr(scanner, "time", SimpleNamespace(
        **{k: getattr(scanner.time, k) for k in ("time", "monotonic", "perf_counter")}, sleep=finish))
    assert scanner.run() == 0
    assert results[0] == ("ROJO", "AMARILLO", "IOL_SESSION_UNVERIFIED", [RED])
    assert wire.calls.count("token") == 1
    assert closed == [{None: 3, "repeat": 1}.get(fault, 0)]
    assert ("renovación" in notices(store)[0]["body"]) == (fault in (None, "repeat"))
    if fault is None:
        assert results[1:] == [("VERDE", "VERDE", None, [RED]), ("VERDE", "VERDE", None, [RED, RECOVERY])]
