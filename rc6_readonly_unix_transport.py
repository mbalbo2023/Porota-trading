"""Provider-neutral, bounded local AF_UNIX read-only gateway transport.

This module owns socket and peer custody, process birth ticks, canonical
serialization, and the single bounded priority executor. It has no broker
SDK, provider credentials, market-data authority, or order route. Provider
implementations must supply their own control schema and status attestation.
"""
from __future__ import annotations

import hashlib
import heapq
import itertools
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import stat
import struct
import threading
import time
from typing import Any

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")

class SharedFeedUnavailable(ConnectionError):
    """Producer unavailable; consumers MUST pause rather than use stale data."""


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


_NATIVE_DEMAND_PRIORITY = {
    "EXIT_CRITICAL": 0, "OPENED_CRITICAL": 1,
    "SCALPING_HOT": 2, "STRATEGY_HOT": 2, "HOT": 2,
    "WARM": 3, "DISCOVERY": 4,
}
NATIVE_RPC_WAIT_SECONDS = 4.0


class _PrioritizedNativeDemandRouter:
    """Single bounded wire executor; EXIT overtakes queued lower priorities.

    There is no preemption of a guarded GET already in flight. Pending
    clients are bounded, lower-priority requests cannot queue indefinitely,
    and an acquisition timeout reports UNKNOWN provider-call custody.
    """

    def __init__(self, acquire, *, max_pending=12):
        self.acquire = acquire
        if type(max_pending) is not int or max_pending < 2:
            raise ValueError("MARKET_NATIVE_ROUTER_CAPACITY_INVALID")
        self.max_pending = max_pending
        self._cv = threading.Condition()
        self._queue = []
        self._sequence = itertools.count()
        self._thread = None
        self._running = False
        self._inflight = False
        self._completed = 0
        self._rejected = 0
        self._last_exit_queue_wait_ms = None

    def start(self):
        with self._cv:
            if self._thread is not None:
                raise RuntimeError("MARKET_NATIVE_ROUTER_ALREADY_STARTED")
            self._running = True
            self._thread = threading.Thread(
                target=self._work, name="market-owner-guarded-native-wire", daemon=True)
            self._thread.start()

    def _work(self):
        while True:
            with self._cv:
                while self._running and not self._queue:
                    self._cv.wait()
                if not self._running:
                    return
                priority, _, item = heapq.heappop(self._queue)
                elapsed = time.monotonic() - item["enqueued_at"]
                if elapsed >= NATIVE_RPC_WAIT_SECONDS:
                    item["exception"] = TimeoutError("MARKET_NATIVE_GATEWAY_DEADLINE_UNVERIFIED")
                    item["finished"].set()
                    continue
                if priority == _NATIVE_DEMAND_PRIORITY["EXIT_CRITICAL"]:
                    self._last_exit_queue_wait_ms = round(elapsed * 1000)
                self._inflight = True
            try:
                item["result"] = self.acquire(**item["request"])
            except Exception as exc:
                item["exception"] = exc
            finally:
                with self._cv:
                    self._inflight = False
                    self._completed += 1
                    item["finished"].set()

    def demand(self, **request):
        priority = request.get("priority")
        if type(priority) is not str or priority not in _NATIVE_DEMAND_PRIORITY:
            raise ValueError("MARKET_NATIVE_DEMAND_PRIORITY_DENIED")
        item = {"request": request, "finished": threading.Event(),
                "result": None, "exception": None, "enqueued_at": time.monotonic()}
        with self._cv:
            if not self._running or self._thread is None:
                raise RuntimeError("MARKET_NATIVE_ROUTER_NOT_RUNNING")
            pending_limit = self.max_pending if priority == "EXIT_CRITICAL" else self.max_pending - 1
            if len(self._queue) >= pending_limit:
                self._rejected += 1
                raise RuntimeError("MARKET_NATIVE_ROUTER_CAPACITY_HOLD")
            heapq.heappush(self._queue,
                           (_NATIVE_DEMAND_PRIORITY[priority], next(self._sequence), item))
            self._cv.notify()
        if not item["finished"].wait(NATIVE_RPC_WAIT_SECONDS):
            with self._cv:
                self._queue = [entry for entry in self._queue if entry[2] is not item]
                heapq.heapify(self._queue)
            # A request might already be in flight. Never claim zero provider
            # calls on an unknown partial timeout, and never retry locally.
            raise TimeoutError("MARKET_NATIVE_GATEWAY_DEADLINE_UNVERIFIED")
        if item["exception"] is not None:
            raise item["exception"]
        return item["result"]

    def status(self):
        with self._cv:
            return {"queued": len(self._queue),
                    "inflight": self._inflight, "completed": self._completed,
                    "rejected": self._rejected, "max_pending": self.max_pending,
                    "last_exit_queue_wait_ms": self._last_exit_queue_wait_ms,
                    "running": self._running}

    def stop(self):
        with self._cv:
            self._running = False
            for _, _, item in self._queue:
                item["exception"] = RuntimeError("MARKET_NATIVE_ROUTER_CLOSED")
                item["finished"].set()
            self._queue.clear()
            self._cv.notify_all()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=NATIVE_RPC_WAIT_SECONDS)
            if thread.is_alive():
                raise RuntimeError("MARKET_NATIVE_ROUTER_INFLIGHT_UNVERIFIED")
            self._thread = None


class ReadOnlyUnixFeedServer:
    """Bounded same-host service with supervisor-only process registration."""
    control_schema = None

    def __init__(self, *, socket_path: Path, native_acquirer, owner_status, supervisor_pid=None):
        if not callable(native_acquirer) or not callable(owner_status) or not self.control_schema:
            raise ValueError("MARKET_GATEWAY_CONFIGURATION_INVALID")
        self.owner_status = owner_status
        self.socket_path = Path(socket_path)
        self._server = None
        self._ever_listened = False
        self._owned_socket_dev_inode = None
        self._supervisor_pid = supervisor_pid
        self._supervisor_starttime = self.process_starttime(supervisor_pid)
        self._registered_clients = {}
        self._role_lock = threading.RLock()
        self._native_router = _PrioritizedNativeDemandRouter(native_acquirer)

    def start_native_priority_router(self) -> None:
        if self._native_router is None:
            raise RuntimeError("MARKET_NATIVE_ROUTER_ACQUIRER_MISSING")
        self._native_router.start()

    @property
    def socket_bound(self) -> bool:
        return self._server is not None

    def native_router_status(self) -> dict:
        return self._native_router.status() if self._native_router else {
            "queued": 0, "inflight": False, "completed": 0,
            "rejected": 0, "max_pending": 0, "running": False}

    def stop_native_priority_router(self) -> None:
        if self._native_router is not None:
            self._native_router.stop()

    @staticmethod
    def process_starttime(pid):
        """Linux /proc PID birth tick, resistant to ordinary PID reuse."""
        if type(pid) is not int or not 1 <= pid <= 2**22:
            return None
        try:
            raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
            parts = raw.rsplit(")", 1)[1].strip().split()
            value = parts[19]  # field 22; first token after ) is field 3
            return value if value.isdigit() and int(value) > 0 else None
        except (OSError, IndexError, ValueError, UnicodeError):
            return None

    def role_registry_status(self):
        with self._role_lock:
            return {role: {"pid": pid, "proc_starttime": tick}
                    for role, (pid, tick) in self._registered_clients.items()}

    def _role_permitted(self, role, peer_pid):
        if peer_pid is None and self._server is None:
            return True  # direct OFFHOST protocol tests, never live socket
        if type(peer_pid) is not int:
            return False
        if (self._supervisor_starttime is None
                or self.process_starttime(self._supervisor_pid)
                != self._supervisor_starttime):
            return False  # stale/orphan owner cannot serve registered children
        with self._role_lock:
            candidate = self._registered_clients.get(role)
        return (candidate is not None and candidate[0] == peer_pid
                and self.process_starttime(peer_pid) == candidate[1])

    def _owner_identity(self):
        # Providers may supply a cheap local identity snapshot (not market I/O).
        return self.owner_status()

    def _registration_response(self, state):
        """Bind both affirmative and negative registration receipts to the owner.

        A denial is still an authenticated control response. Never infer owner
        identity from the caller's PID/tick or accept an invalid owner snapshot.
        """
        response = {"schema": self.control_schema, "state": state}
        status = self._owner_identity()
        if (not isinstance(status, dict) or status.get("state") != "OPEN"
                or type(status.get("owner_pid")) is not int
                or status["owner_pid"] != os.getpid()
                or type(status.get("session_generation")) is not str
                or not _SHA256.fullmatch(status["session_generation"])):
            if state == "REGISTERED":
                response["state"] = "MARKET_GATEWAY_OWNER_UNAVAILABLE"
            return response
        return {**response, "owner_pid": status["owner_pid"],
                "session_generation": status["session_generation"]}

    def dispatch(self, request: Any, *, peer_pid=None) -> dict:
        """Data-only RPC, with native acquisition exclusively by owner callback."""
        if isinstance(request, dict) and request.get("op") == "register_client":
            if (set(request) != {"op", "consumer", "client_pid", "client_starttime"}
                    or self._supervisor_starttime is None
                    or type(peer_pid) is not int or peer_pid != self._supervisor_pid
                    or self.process_starttime(peer_pid) != self._supervisor_starttime):
                return self._registration_response("MARKET_GATEWAY_SUPERVISOR_PEER_DENIED")
            role = request.get("consumer")
            pid = request.get("client_pid")
            tick = request.get("client_starttime")
            if (type(role) is not str or role not in {"scanner", "exit_reader", "scalping"}
                    or type(pid) is not int or type(tick) is not str
                    or self.process_starttime(pid) != tick):
                return self._registration_response("MARKET_GATEWAY_ROLE_PROCESS_UNVERIFIED")
            response = self._registration_response("REGISTERED")
            if response["state"] != "REGISTERED":
                return response  # invalid owner identity cannot confer a role
            with self._role_lock:
                self._registered_clients[role] = (pid, tick)
            return {**response, "registered_role": role, "registered_pid": pid}
        if isinstance(request, dict) and request.get("op") == "owner_status":
            if set(request) != {"op"} or not callable(self.owner_status):
                return {"schema": self.control_schema, "state": "MARKET_GATEWAY_OWNER_UNAVAILABLE"}
            status = self.owner_status()
            return {**status, "schema": self.control_schema,
                    "native_router": self.native_router_status(),
                    "registered_clients": self.role_registry_status()}
        return {"state": "DENIED_READ_ONLY"}

    def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("MARKET_UNIX_FEED_ALREADY_STARTED")
        parent = self.socket_path.parent
        mode = parent.stat().st_mode
        if not stat.S_ISDIR(mode) or mode & 0o077 or self.socket_path.exists() or self.socket_path.is_symlink():
            raise PermissionError("MARKET_UNIX_FEED_PRIVATE_PATH_REQUIRED")
        self._ever_listened = True
        outer = self

        class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            # Multiple waiting demand packets are sorted by the *one* owner
            # wire worker. Bound concurrent socket handlers and pending GETs.
            request_queue_size = 8
            allow_reuse_address = False
            daemon_threads = True
            block_on_close = False
            _handler_slots = threading.BoundedSemaphore(16)

            def process_request(self, request, client_address):
                if not self._handler_slots.acquire(blocking=False):
                    try:
                        request.sendall(_canonical_bytes({
                            "state": "MARKET_GATEWAY_CONNECTION_CAPACITY_HOLD"}) + b"\n")
                    except OSError:
                        pass
                    self.shutdown_request(request)
                    return
                try:
                    super().process_request(request, client_address)
                except BaseException:
                    self._handler_slots.release()
                    raise

            def process_request_thread(self, request, client_address):
                try:
                    super().process_request_thread(request, client_address)
                finally:
                    self._handler_slots.release()

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.connection.settimeout(1.0)
                started_ns = time.monotonic_ns()
                request = None
                try:
                    request_data = self.rfile.readline(4097)
                    if not request_data.endswith(b"\n") or len(request_data) > 4096:
                        response = {"state": "DENIED_READ_ONLY"}
                    else:
                        request = json.loads(request_data)
                        if not hasattr(socket, "SO_PEERCRED"):
                            peer_pid = None
                        else:
                            peer_pid, _, _ = struct.unpack("3i", self.connection.getsockopt(
                                socket.SOL_SOCKET, socket.SO_PEERCRED,
                                struct.calcsize("3i")))
                        response = outer.dispatch(request, peer_pid=peer_pid)
                except (ValueError, TypeError, TimeoutError, OSError):
                    response = {"state": "DENIED_READ_ONLY"}
                data = _canonical_bytes(response)
                if len(data) > 131_072:
                    data = _canonical_bytes({"state": "RESPONSE_TOO_LARGE"})
                try:
                    self.wfile.write(data + b"\n")
                except (BrokenPipeError, ConnectionResetError):
                    # A disconnected peer cannot certify delivery. Never rerun
                    # dispatch, which might already have consumed a wire call.
                    observe = getattr(outer, "_observe_disconnected_peer", None)
                    if not callable(observe):
                        raise
                    operation = request.get("op") if isinstance(request, dict) else None
                    observe(operation, (time.monotonic_ns() - started_ns) // 1_000_000)

        server = _Server(str(self.socket_path), _Handler, bind_and_activate=True)
        os.chmod(self.socket_path, 0o600)
        own = os.stat(self.socket_path, follow_symlinks=False)
        self._owned_socket_dev_inode = (own.st_dev, own.st_ino)
        self._server = server
        if self._native_router is not None:
            try:
                self.start_native_priority_router()
            except BaseException:
                self.close()
                raise

    def serve_forever(self) -> None:
        if self._server is None:
            raise RuntimeError("MARKET_UNIX_FEED_NOT_STARTED")
        self._server.serve_forever(poll_interval=0.05)

    def shutdown(self) -> None:
        if self._server is not None:
            self._server.shutdown()

    def close(self) -> None:
        self.stop_native_priority_router()
        if self._server is not None:
            self._server.server_close()
            self._server = None
        # Only remove our exact socket node. Never remove arbitrary paths.
        if self._owned_socket_dev_inode is not None:
            try:
                item = os.stat(self.socket_path, follow_symlinks=False)
            except FileNotFoundError:
                item = None
            if (item is not None and stat.S_ISSOCK(item.st_mode)
                and (item.st_dev, item.st_ino) == self._owned_socket_dev_inode):
                self.socket_path.unlink()
            self._owned_socket_dev_inode = None


class ReadOnlyUnixFeedClient:
    """Bounded local consumer; missing/invalid evidence never triggers provider I/O."""
    control_schema = None

    def __init__(self, *, socket_path: Path, timeout_seconds: float = 0.5):
        if (isinstance(timeout_seconds, bool) or
            not isinstance(timeout_seconds, (int, float)) or
            not 0 < timeout_seconds <= 5):
            raise ValueError("MARKET_SHARED_CLIENT_TIMEOUT_INVALID")
        self.socket_path = Path(socket_path)
        self.timeout_seconds = timeout_seconds
        self._pinned_owner = None

    def _request(self, packet: dict, *, require_owner_identity: bool = False) -> dict:
        """One end-to-end bounded AF_UNIX request, never broker/provider I/O.

        A socket timeout is otherwise renewed for connect/send/every recv.
        That could keep a blocked EXIT reader waiting far beyond its nominal
        five-second caller bound even while the one owner wire is still busy.
        This deadline limits *IPC caller waiting only*, never the guarded
        provider read still executing in the owner.
        """
        request = _canonical_bytes(packet) + b"\n"
        if len(request) > 4096:
            raise ValueError("MARKET_SHARED_CLIENT_REQUEST_UNBOUNDED")
        if require_owner_identity and not hasattr(socket, "SO_PEERCRED"):
            # Identity failure is not a transient IPC outage. Raise outside
            # the OSError handler (SharedFeedUnavailable is a ConnectionError).
            raise SharedFeedUnavailable("MARKET_GATEWAY_PEER_IDENTITY_UNAVAILABLE")
        peer_pid = None
        deadline = time.monotonic() + self.timeout_seconds
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                def bounded_timeout():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("MARKET_GATEWAY_IPC_CALLER_DEADLINE")
                    connection.settimeout(remaining)

                bounded_timeout()
                connection.connect(str(self.socket_path))
                if require_owner_identity:
                    peer_pid, _, _ = struct.unpack("3i", connection.getsockopt(
                        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
                bounded_timeout()
                connection.sendall(request)
                response_bytes = bytearray()
                while len(response_bytes) <= 131_072:
                    bounded_timeout()
                    chunk = connection.recv(min(4096, 131_073 - len(response_bytes)))
                    if not chunk:
                        break
                    response_bytes.extend(chunk)
                    if b"\n" in chunk:
                        break
        except (OSError, TimeoutError) as exc:
            raise SharedFeedUnavailable("MARKET_GATEWAY_UNAVAILABLE") from exc
        # A response completed just after the deadline is still not valid
        # evidence. No local retry/login occurs; owner GET may remain active.
        if time.monotonic() > deadline:
            raise SharedFeedUnavailable("MARKET_GATEWAY_UNAVAILABLE")
        if (len(response_bytes) > 131_072 or not response_bytes.endswith(b"\n")
            or b"\n" in response_bytes[:-1]):
            raise SharedFeedUnavailable("MARKET_GATEWAY_PROTOCOL_INVALID")
        try:
            result = json.loads(response_bytes)
        except (ValueError, UnicodeError) as exc:
            raise SharedFeedUnavailable("MARKET_GATEWAY_PROTOCOL_INVALID") from exc
        if time.monotonic() > deadline:
            raise SharedFeedUnavailable("MARKET_GATEWAY_UNAVAILABLE")
        if not isinstance(result, dict):
            raise SharedFeedUnavailable("MARKET_GATEWAY_PROTOCOL_INVALID")
        if require_owner_identity and (type(result.get("owner_pid")) is not int
                                       or peer_pid <= 0 or result["owner_pid"] != peer_pid):
            raise SharedFeedUnavailable("MARKET_GATEWAY_PEER_IDENTITY_MISMATCH")
        return result

    def owner_status(self) -> dict:
        """Pin Linux AF_UNIX peer PID and one owner generation for this client."""
        return self._checked_owner_status("owner_status")

    def _checked_owner_status(self, operation: str) -> dict:
        response = self._request({"op": operation}, require_owner_identity=True)
        if (response.get("schema") != self.control_schema
                or response.get("state") != "OPEN"
                or type(response.get("owner_pid")) is not int
                or response["owner_pid"] <= 0
                or type(response.get("session_generation")) is not str
                or not _SHA256.fullmatch(response["session_generation"])
                or not self._owner_status_matches_provider(response)):
            raise SharedFeedUnavailable("MARKET_GATEWAY_OWNER_UNVERIFIED")
        actual = (response["owner_pid"], response["session_generation"])
        if self._pinned_owner is not None and self._pinned_owner != actual:
            raise SharedFeedUnavailable("MARKET_GATEWAY_OWNER_CHANGED")
        self._pinned_owner = actual
        return response

    def _owner_status_matches_provider(self, response):
        return False  # Provider subclass must implement exact owner attestation.

    def register_client(self, consumer: str, *, pid: int, proc_starttime: str) -> dict:
        """Supervisor-only OS peer PID registration, never broker data/GET."""
        if self._pinned_owner is None:
            raise SharedFeedUnavailable("MARKET_GATEWAY_OWNER_NOT_PINNED")
        if (type(consumer) is not str or consumer not in {"scanner", "exit_reader", "scalping"}
                or type(pid) is not int or pid <= 0
                or type(proc_starttime) is not str or not proc_starttime.isdigit()):
            raise ValueError("MARKET_GATEWAY_ROLE_REGISTRATION_INVALID")
        result = self._request({"op": "register_client", "consumer": consumer,
                                "client_pid": pid,
                                "client_starttime": proc_starttime},
                               require_owner_identity=True)
        if (result.get("schema") != self.control_schema
                or result.get("state") != "REGISTERED"
                or (result.get("owner_pid"), result.get("session_generation")) != self._pinned_owner
                or result.get("registered_role") != consumer
                or type(result.get("registered_pid")) is not int
                or result["registered_pid"] != pid):
            raise SharedFeedUnavailable("MARKET_GATEWAY_ROLE_REGISTRATION_DENIED")
        return result

