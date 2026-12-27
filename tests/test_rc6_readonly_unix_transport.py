"""Actual loopback AF_UNIX peer, birth-tick and bounded-priority regression."""
import json
import os
from pathlib import Path
import socket
import struct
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


class _LoopbackPacketSocket:
    """Exercise actual client framing and identity checks with deterministic peer creds.

    The existing kernel AF_UNIX test remains mandatory; this also runs where
    opening an AF_UNIX socket is prohibited and enables adversarial replies.
    """
    def __init__(self, dispatch, owner_pid):
        self.dispatch = dispatch
        self.owner_pid = owner_pid
        self.reply = b""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, seconds):
        assert 0 < seconds <= 5

    def connect(self, path):
        assert path

    def getsockopt(self, level, option, count):
        assert (level, option, count) == (socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        return struct.pack("3i", self.owner_pid, os.getuid(), os.getgid())

    def sendall(self, packet):
        assert packet.endswith(b"\n")
        self.reply = _canonical_bytes(self.dispatch(json.loads(packet))) + b"\n"

    def recv(self, count):
        result, self.reply = self.reply[:count], self.reply[count:]
        return result


def _install_packet_socket(monkeypatch, dispatch, owner_pid=None):
    def new_socket(family, kind):
        assert (family, kind) == (socket.AF_UNIX, socket.SOCK_STREAM)
        return _LoopbackPacketSocket(dispatch, os.getpid() if owner_pid is None else owner_pid)
    monkeypatch.setattr(socket, "socket", new_socket)


def test_registration_denials_preserve_peer_custody_and_never_register(tmp_path, monkeypatch):
    pid = os.getpid()
    status = {"state": "OPEN", "provider": "SYNTHETIC_READ_ONLY",
              "owner_pid": pid, "session_generation": "a"*64}
    server = _Server(socket_path=tmp_path/"socket", supervisor_pid=pid,
                     owner_status=lambda: status, native_acquirer=lambda **kw: pytest.fail("wire called"))
    tick = server.process_starttime(pid)
    assert tick
    caller = {"pid": pid}
    requests = []
    def dispatch(packet):
        reply = server.dispatch(packet, peer_pid=caller["pid"])
        requests.append((packet, reply))
        return reply
    _install_packet_socket(monkeypatch, dispatch)
    client = _Client(socket_path=server.socket_path)
    with pytest.raises(SharedFeedUnavailable, match="MARKET_GATEWAY_OWNER_NOT_PINNED"):
        client.register_client("scanner", pid=pid, proc_starttime=tick)
    assert requests == []
    client.owner_status()
    pinned = (pid, "a"*64)
    assert client._pinned_owner == pinned
    for peer_pid, birth, expected in (
            (pid, str(int(tick)+1), "MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED"),
            (None, tick, "MARKET_GATEWAY_SUPERVISOR_PEER_DENIED"),
            (pid+1, tick, "MARKET_GATEWAY_SUPERVISOR_PEER_DENIED")):
        caller["pid"] = peer_pid
        with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_ROLE_REGISTRATION_DENIED$"):
            client.register_client("scanner", pid=pid, proc_starttime=birth)
        assert requests[-1][1] == {"schema": _Server.control_schema, "state": expected,
                                   "owner_pid": pid, "session_generation": "a"*64}
        assert client._pinned_owner == pinned
        assert server.role_registry_status() == {}
    caller["pid"] = pid
    valid = {"op": "register_client", "consumer": "scanner", "client_pid": pid,
             "client_starttime": tick}
    for packet, reason in ((valid | {"owner_pid": pid}, "MARKET_GATEWAY_SUPERVISOR_PEER_DENIED"),
                           (valid | {"consumer": []}, "MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED"),
                           (valid | {"client_pid": True}, "MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED"),
                           (valid | {"client_starttime": 1}, "MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED")):
        assert server.dispatch(packet, peer_pid=pid) == {"schema": _Server.control_schema, "state": reason,
                                                       "owner_pid": pid, "session_generation": "a"*64}
        assert server.role_registry_status() == {}
    # Process identity is not merely the claimed PID: supervisor birth must remain live.
    current_tick = server._supervisor_starttime
    server._supervisor_starttime = str(int(current_tick)+1)
    with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_ROLE_REGISTRATION_DENIED$"):
        client.register_client("scanner", pid=pid, proc_starttime=tick)
    assert server.role_registry_status() == {}
    server._supervisor_starttime = current_tick
    for owner_fields in ({"owner_pid": pid+1}, {"owner_pid": True},
                         {"session_generation": "INVALID"}, {"state": "CLOSED"}):
        original = status.copy()
        status.update(owner_fields)
        assert server.dispatch(valid, peer_pid=pid)["state"] == "MARKET_GATEWAY_OWNER_UNAVAILABLE"
        assert server.role_registry_status() == {}
        with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_PEER_IDENTITY_MISMATCH$"):
            client.register_client("scanner", pid=pid, proc_starttime=tick)
        status.clear()
        status.update(original)
    assert client.register_client("scanner", pid=pid, proc_starttime=tick)["state"] == "REGISTERED"
    assert server.role_registry_status() == {"scanner": {"pid": pid, "proc_starttime": tick}}
    assert server._role_permitted("scanner", pid)
    with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_ROLE_REGISTRATION_DENIED$"):
        client.register_client("scanner", pid=pid, proc_starttime="0")
    assert server.role_registry_status() == {"scanner": {"pid": pid, "proc_starttime": tick}}
    status["session_generation"] = "b"*64
    with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_OWNER_CHANGED$"):
        client.owner_status()
    assert client._pinned_owner == pinned


@pytest.mark.parametrize("mutation, expected", [
    ({"owner_pid": None}, "MARKET_GATEWAY_PEER_IDENTITY_MISMATCH"),
    ({"owner_pid": -1}, "MARKET_GATEWAY_PEER_IDENTITY_MISMATCH"),
    ({"owner_pid": "claimed"}, "MARKET_GATEWAY_PEER_IDENTITY_MISMATCH"),
    ({"owner_pid": float(os.getpid())}, "MARKET_GATEWAY_PEER_IDENTITY_MISMATCH"),
    ({"session_generation": "b"*64}, "MARKET_GATEWAY_ROLE_REGISTRATION_DENIED"),
    ({"schema": "foreign.v1"}, "MARKET_GATEWAY_ROLE_REGISTRATION_DENIED"),
    ({"state": "MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED"}, "MARKET_GATEWAY_ROLE_REGISTRATION_DENIED"),
    ({"registered_role": "exit_reader"}, "MARKET_GATEWAY_ROLE_REGISTRATION_DENIED"),
    ({"registered_pid": -1}, "MARKET_GATEWAY_ROLE_REGISTRATION_DENIED"),
    ({"registered_pid": float(os.getpid())}, "MARKET_GATEWAY_ROLE_REGISTRATION_DENIED"),
])
def test_registration_rejects_forged_response_despite_pinned_owner(tmp_path, monkeypatch, mutation, expected):
    pid = os.getpid()
    owner = {"schema": _Server.control_schema, "state": "OPEN", "provider": "SYNTHETIC_READ_ONLY",
             "owner_pid": pid, "session_generation": "a"*64}
    def dispatch(packet):
        if packet["op"] == "owner_status":
            return owner
        return owner | {"state": "REGISTERED", "registered_role": "scanner", "registered_pid": pid} | mutation
    _install_packet_socket(monkeypatch, dispatch)
    client = _Client(socket_path=tmp_path/"socket")
    client.owner_status()
    with pytest.raises(SharedFeedUnavailable, match=f"^{expected}$"):
        client.register_client("scanner", pid=pid, proc_starttime="1")
    assert client._pinned_owner == (pid, "a"*64)


@pytest.mark.parametrize("owner_fields, expected", [
    ({"session_generation": int("1"*64)}, "MARKET_GATEWAY_OWNER_UNVERIFIED"),
    ({"provider": "UNVERIFIED"}, "MARKET_GATEWAY_OWNER_UNVERIFIED"),
    ({"state": "CLOSED"}, "MARKET_GATEWAY_OWNER_UNVERIFIED"),
    ({"owner_pid": float(os.getpid())}, "MARKET_GATEWAY_PEER_IDENTITY_MISMATCH"),
])
def test_owner_status_rejects_malformed_identity_before_pin(tmp_path, monkeypatch, owner_fields, expected):
    reply = {"schema": _Server.control_schema, "state": "OPEN", "provider": "SYNTHETIC_READ_ONLY",
             "owner_pid": os.getpid(), "session_generation": "a"*64} | owner_fields
    _install_packet_socket(monkeypatch, lambda _: reply)
    client = _Client(socket_path=tmp_path/"socket")
    with pytest.raises(SharedFeedUnavailable, match=f"^{expected}$"):
        client.owner_status()
    assert client._pinned_owner is None


def test_matching_json_identity_cannot_override_kernel_peer(tmp_path, monkeypatch):
    pid = os.getpid()
    reply = {"schema": _Server.control_schema, "state": "OPEN", "provider": "SYNTHETIC_READ_ONLY",
             "owner_pid": pid, "session_generation": "a"*64}
    _install_packet_socket(monkeypatch, lambda _: reply)
    client = _Client(socket_path=tmp_path/"socket")
    client.owner_status()
    _install_packet_socket(monkeypatch, lambda _: reply | {"state": "REGISTERED", "registered_role": "scanner",
                                                           "registered_pid": pid}, owner_pid=pid+1)
    with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_PEER_IDENTITY_MISMATCH$"):
        client.register_client("scanner", pid=pid, proc_starttime="1")
    assert client._pinned_owner == (pid, "a"*64)


@pytest.mark.parametrize("consumer,pid,tick", [
    ([], 1, "1"), ("order", 1, "1"), ("scanner", True, "1"),
    ("scanner", 0, "1"), ("scanner", 1, 1), ("scanner", 1, "not-a-tick"),
])
def test_invalid_registration_input_never_crosses_ipc(tmp_path, monkeypatch, consumer, pid, tick):
    owner = {"schema": _Server.control_schema, "state": "OPEN", "provider": "SYNTHETIC_READ_ONLY",
             "owner_pid": os.getpid(), "session_generation": "a"*64}
    def dispatch(packet):
        assert packet == {"op": "owner_status"}
        return owner
    _install_packet_socket(monkeypatch, dispatch)
    client = _Client(socket_path=tmp_path/"socket")
    client.owner_status()
    with pytest.raises(ValueError, match="^MARKET_GATEWAY_ROLE_REGISTRATION_INVALID$"):
        client.register_client(consumer, pid=pid, proc_starttime=tick)
    assert client._pinned_owner == (os.getpid(), "a"*64)


def test_owner_pin_never_accepts_missing_kernel_credentials(tmp_path, monkeypatch):
    _install_packet_socket(monkeypatch, lambda _: pytest.fail("request without kernel identity"))
    monkeypatch.delattr(socket, "SO_PEERCRED")
    client = _Client(socket_path=tmp_path/"socket")
    with pytest.raises(SharedFeedUnavailable, match="^MARKET_GATEWAY_PEER_IDENTITY_UNAVAILABLE$"):
        client.owner_status()
    assert client._pinned_owner is None
