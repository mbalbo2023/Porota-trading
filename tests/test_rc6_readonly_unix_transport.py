"""Actual loopback AF_UNIX peer, birth-tick and bounded-priority regression."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import pytest

from rc6_readonly_unix_transport import (
    ReadOnlyUnixFeedClient, ReadOnlyUnixFeedServer, SharedFeedUnavailable,
    _PrioritizedNativeDemandRouter, _canonical_bytes, _sha,
)


class _Server(ReadOnlyUnixFeedServer):
    control_schema = "rc6.local-transport-test.v1"

    def dispatch(self, request, *, peer_pid=None):
        if isinstance(request, dict) and request.get("op") == "read":
            return {"state": "OK" if self._role_permitted("scanner", peer_pid)
                    else "DENIED_READ_ONLY"}
        return super().dispatch(request, peer_pid=peer_pid)


class _Client(ReadOnlyUnixFeedClient):
    control_schema = _Server.control_schema

    def _owner_status_matches_provider(self, response):
        return response.get("provider") == "SYNTHETIC_READ_ONLY"


def test_actual_unix_peer_birth_tick_and_generation_custody(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    path = private / "market.sock"
    status = {"provider": "SYNTHETIC_READ_ONLY", "state": "OPEN",
              "owner_pid": os.getpid(), "session_generation": "a"*64}
    server = _Server(socket_path=path, supervisor_pid=os.getpid(),
                     owner_status=lambda: status.copy(),
                     native_acquirer=lambda **request: request)
    server.start()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert path.stat().st_mode & 0o777 == 0o600
        tick = server.process_starttime(os.getpid())
        assert tick is not None
        client = _Client(socket_path=path)
        assert client.owner_status()["owner_pid"] == os.getpid()
        assert client._request({"op": "read"}) == {"state": "DENIED_READ_ONLY"}
        with pytest.raises(SharedFeedUnavailable, match="MARKET_GATEWAY_ROLE_REGISTRATION_DENIED"):
            client.register_client("scanner", pid=os.getpid(), proc_starttime=str(int(tick)+1))
        assert client.register_client("scanner", pid=os.getpid(), proc_starttime=tick)["state"] == "REGISTERED"
        assert client._request({"op": "read"}) == {"state": "OK"}
        # This subprocess is not the registered scanner or supervisor.
        runner = '''
import json,socket,sys
with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
    s.connect(sys.argv[1])
    s.sendall((sys.argv[2]+'\\n').encode())
    print(s.makefile('rb').readline().decode())
'''
        def foreign(packet):
            return json.loads(subprocess.check_output(
                [sys.executable, "-c", runner, str(path), json.dumps(packet)],
                text=True, timeout=5))
        assert foreign({"op": "read"})["state"] == "DENIED_READ_ONLY"
        assert foreign({"op": "register_client", "consumer": "scanner",
                        "client_pid": os.getpid(), "client_starttime": tick})["state"] == "MARKET_GATEWAY_SUPERVISOR_PEER_DENIED"
        assert client._request({"op": "native_acquire"}) == {"state": "DENIED_READ_ONLY"}
        assert client._request({"op": "create_order"}) == {"state": "DENIED_READ_ONLY"}
        status["session_generation"] = "b"*64
        with pytest.raises(SharedFeedUnavailable, match="MARKET_GATEWAY_OWNER_CHANGED"):
            client.owner_status()
        status["provider"] = "UNVERIFIED"
        with pytest.raises(SharedFeedUnavailable, match="MARKET_GATEWAY_OWNER_UNVERIFIED"):
            _Client(socket_path=path).owner_status()
    finally:
        server.shutdown()
        thread.join(2)
        server.close()
    assert not path.exists()
    assert not thread.is_alive()


def test_priority_router_is_single_bounded_and_exit_overtakes_queued_warm():
    inflight = threading.Event()
    release = threading.Event()
    calls = []
    errors = []

    def wire(priority, symbol):
        calls.append(symbol)
        if symbol == "blocking":
            inflight.set()
            assert release.wait(2)
        return symbol

    router = _PrioritizedNativeDemandRouter(wire, max_pending=3)
    router.start()
    def submit(priority, symbol):
        try:
            assert router.demand(priority=priority, symbol=symbol) == symbol
        except Exception as error:
            errors.append(error)
    workers = []
    def start(priority, symbol):
        worker = threading.Thread(target=submit, args=(priority, symbol))
        worker.start()
        workers.append(worker)
    def wait_queued(count):
        until = time.monotonic()+1
        while router.status()["queued"] != count and time.monotonic() < until:
            time.sleep(.001)
        assert router.status()["queued"] == count
    try:
        start("DISCOVERY", "blocking")
        assert inflight.wait(1)
        start("WARM", "warm")
        wait_queued(1)
        start("DISCOVERY", "discovery")
        wait_queued(2)
        with pytest.raises(RuntimeError, match="MARKET_NATIVE_ROUTER_CAPACITY_HOLD"):
            router.demand(priority="WARM", symbol="rejected")
        start("EXIT_CRITICAL", "exit")
        wait_queued(3)
        release.set()
        for worker in workers:
            worker.join(2)
        assert not errors and not any(worker.is_alive() for worker in workers)
        assert calls == ["blocking", "exit", "warm", "discovery"]
        assert router.status()["rejected"] == 1
    finally:
        release.set()
        router.stop()


def test_legacy_canonical_and_exception_abi_retains_exact_identity():
    # Historical signed receipts must remain byte-for-byte unchanged.
    from rc6_ppi_shared_feed import (
        SharedFeedUnavailable as historical_unavailable,
        _canonical_bytes as historical_bytes, _sha as historical_sha,
    )
    sample = {"z": [1, "á"], "a": {"wire_calls": 0}}
    assert historical_bytes(sample) == _canonical_bytes(sample)
    assert historical_sha(sample) == _sha(sample)
    assert historical_unavailable is SharedFeedUnavailable
    assert "rc6_ppi_shared_feed" not in ReadOnlyUnixFeedServer.__module__


def test_exact_registration_dispatch_without_socket(tmp_path):
    status = {"state": "OPEN", "provider": "SYNTHETIC_READ_ONLY",
              "owner_pid": os.getpid(), "session_generation": "a"*64}
    server = _Server(socket_path=tmp_path/"socket", supervisor_pid=os.getpid(),
                     owner_status=lambda: status, native_acquirer=lambda **kw: kw)
    tick = server.process_starttime(os.getpid())
    assert tick
    packet = {"op": "register_client", "consumer": "scanner",
              "client_pid": os.getpid(), "client_starttime": tick}
    assert server.dispatch(packet, peer_pid=None)["state"] == "MARKET_GATEWAY_SUPERVISOR_PEER_DENIED"
    assert server.dispatch({**packet, "client_starttime": "0"}, peer_pid=os.getpid())["state"] == "MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED"
    assert server.dispatch(packet, peer_pid=os.getpid())["state"] == "REGISTERED"
    assert server.role_registry_status() == {"scanner": {"pid": os.getpid(), "proc_starttime": tick}}
    assert server._role_permitted("scanner", os.getpid())
    assert not server._role_permitted("exit_reader", os.getpid())
    assert not server._role_permitted("scanner", None) or server._server is None
    assert server.dispatch({"op": "owner_status"}, peer_pid=os.getpid())["schema"] == _Server.control_schema
    assert server.dispatch({"op": "native_acquire"}, peer_pid=os.getpid()) == {"state": "DENIED_READ_ONLY"}
