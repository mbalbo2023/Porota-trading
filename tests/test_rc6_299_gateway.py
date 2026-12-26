"""One fresh owner proof per EXIT check, without another provider call."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
import socketserver
import struct
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import bv_paper_runtime as runtime
import rc6_iol_market_gateway as gateway
from rc6_iol_trade_stream import IOLTradeStreamPool
from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer, SharedFeedUnavailable
from tests.test_rc6_iol_migration_offhost import GGAL, open_fixture_iol_gateway, register


def test_full_status_shares_one_fresh_snapshot_and_exit_does_not_wait_for_ranking(
        tmp_path, tmp_path_factory, monkeypatch):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, transport, _):
        register(client, "exit_reader")
        reader = gateway.IOLGatewayMarketReader(client, consumer="exit_reader")
        client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
        pool = owner.trade_stream = IOLTradeStreamPool(owner._rest.stream_bearer)
        owner.refresh_scope(owner.allowed, opened=[GGAL])
        for stream in pool._streams:
            stream._set_state("SUBSCRIBED", pool._bearer(), stream._keys())
        coverage = Mock(wraps=pool.coverage_metrics)
        monkeypatch.setattr(pool, "coverage_metrics", coverage)
        status = reader.metrics
        coverage.assert_called_once_with(include_keys=False)
        assert status["trade_stream_state"] == "SUBSCRIBED"
        assert status["trade_coverage"]["protected_subscribed"] == 1
        assert status["wire_usage"]["attempts_last_minute"] == 2 and status["wire_budget"]
        with ThreadPoolExecutor(max_workers=1) as work:
            with owner._scope_lock, pool._lock:
                proof = work.submit(reader.exit_status).result(timeout=2)
                assert proof["authenticated"] is True and proof["wire_budget_attached"] is True
                assert proof["session_generation"] == status["session_generation"]
                owner._rest.auth_blocked = True
                assert work.submit(reader.exit_status).result(timeout=2)["authenticated"] is False
        assert coverage.call_count == 1
        assert reader.metrics["trade_stream_state"] != "SUBSCRIBED" and coverage.call_count == 2
        assert transport.calls == ["token", GGAL[0]]


def test_exit_status_rejects_missing_registration_and_changed_owner(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, transport, _):
        register(client, "scanner")
        with pytest.raises(SharedFeedUnavailable):
            client.exit_status()
        register(client, "exit_reader")
        with pytest.raises(gateway.IOLRestError, match="ROLE_SCOPE_DENIED"):
            gateway.IOLGatewayMarketReader(client, consumer="scanner").exit_status()
        assert owner.dispatch({"op": "iol_exit_status", "extra": 1}, peer_pid=os.getpid())["state"] != "OPEN"
        assert client.exit_status()["authenticated"] is False
        owner._generation = "f" * 64
        with pytest.raises(SharedFeedUnavailable, match="OWNER_CHANGED"):
            client.exit_status()
        assert not transport.calls


@pytest.mark.parametrize("fault", ["pid", "generation", "tick", "budget", "provider", "schema", "protocol"])
def test_exit_probe_never_bypasses_pinning(tmp_path, tmp_path_factory, monkeypatch, fault):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, transport, _):
        register(client, "exit_reader")
        status = client.exit_status()
        if fault == "tick":
            status["registered_clients"]["exit_reader"]["proc_starttime"] = "0"
        else:
            status.update({"pid": {"owner_pid": os.getpid()+1}, "generation": {"session_generation": "d"*64},
                           "budget": {"wire_budget_attached": 1}, "provider": {"provider": "PPI"},
                           "schema": {"schema": "other"}, "protocol": {}}.get(fault, {}))

        def respond(packet, *, require_owner_identity):
            assert packet == {"op": "iol_exit_status"} and require_owner_identity is True
            if fault == "protocol":
                raise SharedFeedUnavailable("MARKET_GATEWAY_PROTOCOL_INVALID")
            return status

        monkeypatch.setattr(client, "_request", respond)
        with pytest.raises(SharedFeedUnavailable) as error:
            client.exit_status()
        assert not isinstance(error.value, gateway.IOLExitStatusUnavailable)
        assert not transport.calls


@pytest.mark.parametrize("local_probe", [True, False])
def test_only_disconnected_exit_status_rechecks_on_next_pulse(tmp_path, monkeypatch, local_probe):
    waits, statuses, attached = [], [], []
    store = SimpleNamespace(event=lambda *args: None, path=tmp_path / "paper.db")
    stop = SimpleNamespace(is_set=lambda: len(waits) >= 2, wait=waits.append)
    client = gateway.IOLGatewayClient(socket_path=tmp_path / "absent.sock")
    client._pinned_owner = (os.getpid(), "a"*64)
    client._request = Mock(side_effect=SharedFeedUnavailable("MARKET_GATEWAY_UNAVAILABLE"))

    def connect(path, *, consumer):
        assert consumer == "exit_reader"
        attached.append(sum(waits))
        return gateway.IOLGatewayMarketReader(client, consumer=consumer)

    def collect(reader, *args, **kwargs):
        if local_probe:
            return reader.exit_status()
        return client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")

    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "1")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(gateway, "connect_iol_gateway_reader", connect)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: sum(waits)))
    monkeypatch.setattr(runtime, "_collect_iol_exit_round", collect)
    monkeypatch.setattr(runtime, "_reader_status_write", lambda s, state, detail: statuses.append(state))
    # Exercise the reconnection contract independently of the actual trading calendar.
    runtime.run_reader(store, stop, phase_fn=lambda: "OPEN")
    assert "READY" not in statuses
    assert waits == [5, 5] and attached == ([0, 5] if local_probe else [0])
    assert client._request.call_count == len(attached)
    assert ("GATEWAY_ATTACH_RETRY" in statuses) is not local_probe


@pytest.mark.parametrize("error", [BrokenPipeError, ConnectionResetError])
def test_disconnected_peer_count_is_bounded_and_never_replays_dispatch(tmp_path, monkeypatch, caplog, error):
    # Invoke the real handler using in-memory streams only.
    class LocalServer:
        def __init__(self, path, handler, **kwargs):
            self.handler = handler
            (tmp_path / "gateway.sock").touch()

        def server_close(self):
            pass

    monkeypatch.setattr(socketserver, "UnixStreamServer", LocalServer)
    monkeypatch.setenv("POROTA_IOL_OFFHOST_IPC", "0")
    with open_fixture_iol_gateway(tmp_path, SimpleNamespace(mktemp=lambda _: tmp_path)) as (owner, client, wire, _):
        owner.stop_native_priority_router()
        owner.start()
        dispatch = Mock(wraps=owner.dispatch)
        monkeypatch.setattr(owner, "dispatch", dispatch)
        for op in ("owner_status", "sensitive_value", ["private_field"]):
            handler = SimpleNamespace(
                connection=SimpleNamespace(settimeout=lambda *_: None,
                    getsockopt=lambda *_: struct.pack("3i", os.getpid(), 1, 1)),
                rfile=BytesIO(json.dumps({"op": op}).encode() + b"\n"),
                wfile=SimpleNamespace(write=Mock(side_effect=error)))
            owner._server.handler.handle(handler)
        assert dispatch.call_count == 3 and not wire.calls
        metrics = client.owner_status()["local_ipc"]
        assert metrics["peer_closed"] == {"owner_status": 1, "other": 2}
        assert set(metrics["peer_closed_max_ms"]) == {"owner_status", "other"}
        assert "sensitive_value" not in caplog.text and "private_field" not in caplog.text
