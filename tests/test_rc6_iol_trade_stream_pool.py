from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from queue import Empty, Queue
from threading import Event, Lock, Thread
import time

import pytest

import rc6_iol_trade_stream as stream


AT = datetime(2026, 11, 26, 15, tzinfo=timezone.utc)
RECEIVED = AT + timedelta(microseconds=1)
WIRE_PRICE = "100.00000000000000000012"


def catalogue(count):
    return [(f"TEST{index:04d}", "BCBA", "T1") for index in range(count)]


def wait_for(predicate, timeout=7):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate()


class Socket:
    def __init__(self, market, number):
        self.market = market
        self.number = number
        self.incoming = Queue()
        self.subscriptions = set()

    def receive_success(self, label):
        self.incoming.put(json.dumps({"type": "Success", "code": 200, "msg": label}))

    def receive_error(self, code):
        self.incoming.put(json.dumps({"type": "Error", "code": code, "msg": "fixture"}))

    def publish(self, wire, before_ack=False):
        symbol, venue, term = wire.split("|")
        payload = {"S": symbol, "M": venue, "T": term, "D": AT.isoformat()}
        trade = {"type": "T", "code": 200, "msg": {**payload, "P": WIRE_PRICE, "X": 15}}
        if before_ack:
            trade["msg"]["P"] = "999"
        # The documentary price is a JSON number. Its digits exceed binary float precision.
        if not before_ack:
            self.incoming.put(json.dumps(trade).replace(json.dumps(WIRE_PRICE), WIRE_PRICE))
        else:
            self.incoming.put(json.dumps(trade))
        self.incoming.put(json.dumps({
            "type": "Q", "code": 200, "msg": {**payload, "V": [
                {"T": "BID", "P": 100, "X": 10, "N": 1}, {"T": "OFFER", "P": "100.01", "X": 20, "N": 1},
            ]},
        }))

    def send(self, data):
        request = json.loads(data)
        action = request["action"]
        trades = set(request.get("trades", ()))
        with self.market.lock:
            self.market.calls.append((self.number, request))
            if action == "auth_token":
                if code := self.market.auth_errors.get(self.number):
                    self.receive_error(code)
                else:
                    self.receive_success("Connected")
            elif action == "subscribe":
                assert request["order_book"] == []
                assert set(request["quotes"]) in (set(), trades)
                assert len(self.subscriptions | trades) <= stream.MAX_TRADES
                if self.market.bad_wire in trades:
                    self.receive_error(404)
                elif self.market.acknowledge:
                    self.accept(trades)
                else:
                    self.market.pending.append((self, trades))
                    for wire in sorted(trades):
                        self.publish(wire, before_ack=True)
            elif action == "unsubscribe":
                self.subscriptions.difference_update(trades)
                self.receive_success("Unsubscribed")
            elif action == "ping":
                self.receive_success("Pong")
            else:
                assert action == "disconnect"

    def accept(self, trades):
        self.subscriptions.update(trades)
        self.receive_success("Subscribed")
        for wire in sorted(trades):
            self.publish(wire)

    def recv(self, *, timeout):
        try:
            return self.incoming.get(timeout=timeout)
        except Empty as exc:
            raise TimeoutError from exc


class Market:
    def __init__(self, *, acknowledge=True, auth_errors=None, bad_wire=None):
        self.lock = Lock()
        self.acknowledge = acknowledge
        self.auth_errors = auth_errors or {}
        self.bad_wire = bad_wire
        self.pending = []
        self.calls = []
        self.connected = []
        self.open = set()
        self.peak_open = 0

    @contextmanager
    def connect(self, url, **options):
        assert url == stream.URL
        assert options["proxy"] is None and options["ping_interval"] is None
        with self.lock:
            number = len(self.connected)
            self.connected.append(time.monotonic())
            self.open.add(number)
            self.peak_open = max(self.peak_open, len(self.open))
        try:
            yield Socket(self, number)
        finally:
            with self.lock:
                self.open.remove(number)

    def release_acks(self):
        with self.lock:
            self.acknowledge = True
            for socket, trades in self.pending:
                socket.accept(trades)
            self.pending.clear()


@contextmanager
def running(pool):
    stop = Event()
    worker = Thread(target=pool.run, args=(stop,), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(6)
        assert not worker.is_alive()


@pytest.mark.parametrize("rejected", ["subscribe", "unsubscribe", None])
def test_extra_depth_subscription_never_acks_or_retires_a_trade(monkeypatch, rejected):
    key = catalogue(1)[0]
    market = Market()
    old = Socket.send
    messages = []

    def send(self, data):
        request = json.loads(data)
        if not request.get("order_book"):
            return old(self, data)
        assert request["order_book"] == ["|".join(key)]
        assert not request["quotes"] and not request["trades"]
        messages.append(request["action"])
        if request["action"] == rejected:
            self.receive_error(403)
            if rejected == "unsubscribe":
                # An already queued depth frame must not repopulate this slot.
                self.incoming.put(json.dumps(dict(type="B", code=200, msg={})))
                self.publish("|".join(key))
        elif request["action"] == "unsubscribe":
            self.receive_success("Unsubscribed")
        else:
            book = json.dumps({"type":"B", "code":200, "msg": dict(
                S=key[0], M=key[1], T=key[2], D=AT.isoformat(),
                V=[dict(T="BID", N=1, X=2, P=100), dict(T="OFFER", N=1, X=2, P=101)])})
            self.incoming.put(book)
            self.receive_success("Subscribed")
            self.incoming.put(book)

    monkeypatch.setattr(Socket, "send", send)
    monkeypatch.setattr(stream, "SUBSCRIPTION_SYNC_SECONDS", 0.01)
    pool = stream.IOLTradeStreamPool(lambda: "mock", clock=lambda: RECEIVED, connect=market.connect)
    pool.sync_market_catalog([key], opened=[key])
    depth = pool.depth_shadow
    depth.track({key: (key[0], "BONOS", "BYMA", "ARS", "A-24HS")})
    with running(pool):
        wait_for(lambda: depth.metrics()["disabled" if rejected == "subscribe" else "observed"])
        assert pool.evidence(key) and pool.coverage_metrics()["continuous_subscribed"] == 1
        assert messages == ["subscribe"]
        if rejected != "subscribe":
            assert depth.metrics()["updates"] == 1 and not depth.metrics().get("repeats")
            depth.track({})
            wait_for(lambda: messages == ["subscribe", "unsubscribe"])
            if rejected == "unsubscribe":
                wait_for(lambda: depth.metrics()["disabled"])
                wait_for(lambda: depth.metrics().get("late_frames") == 1)
                assert depth.metrics()["unsubscribe_errors"] == 1
                assert pool.coverage_metrics()["continuous_subscribed"] == 1
                assert not depth.metrics()["observed"] and market.open == {0}
                assert messages == ["subscribe", "unsubscribe"]
            assert pool.evidence(key)
    assert market.peak_open == 1 and not depth.metrics()["observed"]


def test_reconnect_clock_ends_at_a_real_subscription_ack_and_resets_on_token(monkeypatch):
    token = ["first"]
    pool = stream.IOLTradeStreamPool(lambda: token[0], clock=lambda: RECEIVED)
    pool.sync_market_catalog(catalogue(1))
    pool._socket_authenticated(0, "first")
    pool._connection_closed(0, "first", stream.StreamError(500))
    assert pool._reconnect_started
    pool._reconnect_started[0] -= 1.5
    pool._socket_authenticated(0, "first")
    assert "ws_resubscriptions" not in pool.coverage_metrics()
    pool._subscription_restored(0, "first")
    pool._subscription_restored(0, "first")
    result = pool.coverage_metrics()
    assert result["ws_resubscriptions"] == 1 and result["ws_last_resubscribe_ms"] >= 1500
    token[0] = "second"
    assert "ws_resubscriptions" not in pool.coverage_metrics()


def test_duplicate_trade_keeps_first_socket_observation():
    market = Market()
    clock = [RECEIVED]
    sockets = []

    @contextmanager
    def connect(url, **kwargs):
        with market.connect(url, **kwargs) as socket:
            sockets.append(socket)
            yield socket

    pool = stream.IOLTradeStreamPool(lambda: "demo-oauth-receipt", clock=lambda: clock[0],
                                    connect=connect, open_spacing_seconds=0.02)
    key, = catalogue(1)
    pool.sync_catalog((key,))
    with running(pool):
        wait_for(lambda: pool.evidence(key) is not None)
        first = pool.evidence(key)
        clock[0] += timedelta(seconds=5)
        sockets[0].publish("|".join(key))
        wait_for(lambda: pool.coverage_metrics()["accepted_trade_frames_total"] == 2)
        assert pool.evidence(key)["received_at"] == first["received_at"] == RECEIVED.isoformat()


def test_scalping_window_continues_across_real_socket_oauth_renewal():
    from rc6_iol_intraday import inputs, stream_window
    from rc6_signal_contracts import event_window_contract

    market = Market()
    bearer = ["first-oauth-session"]
    clock = [RECEIVED]
    sockets = []
    key, = catalogue(1)
    identity = (key[0], "ACCIONES", "BYMA", "ARS", "A-24HS")

    @contextmanager
    def connect(url, **kwargs):
        with market.connect(url, **kwargs) as socket:
            socket.publish = lambda *_args: None
            sockets.append(socket)
            yield socket

    def publish(index):
        event_at = AT + timedelta(minutes=index)
        clock[0] = event_at + timedelta(microseconds=1)
        sockets[-1].incoming.put(json.dumps({"type": "T", "code": 200, "msg": {
            "S": key[0], "M": key[1], "T": key[2], "D": event_at.isoformat(),
            "P": WIRE_PRICE, "X": 15, "TS": 1000 + index * 15,
        }}))
        wait_for(lambda: (pool.evidence(key) or {}).get("trade_at") == event_at.isoformat())

    pool = stream.IOLTradeStreamPool(lambda: bearer[0], clock=lambda: clock[0],
                                    connect=connect, max_connections=2, open_spacing_seconds=0.02)
    pool.sync_catalog((key,))
    with running(pool):
        wait_for(lambda: pool.coverage_receipt(key)["status"] == "ACKNOWLEDGED")
        for index in range(14):
            publish(index)
        previous_session = pool.evidence(key)["stream_session"]
        bearer[0] = None  # The owner's renewal margin closes the old socket.
        wait_for(lambda: not market.open)
        assert pool.trade_series(key) == ()
        bearer[0] = "renewed-oauth-session"
        wait_for(lambda: pool.coverage_receipt(key)["status"] == "ACKNOWLEDGED")
        assert pool.trade_series(key) == ()  # A new ACK alone is insufficient.
        publish(14)
        publish(15)
        series = pool.trade_series(key)
        assert len(series) == 16
        assert series[0]["stream_session"] == previous_session
        assert series[-1]["stream_session"] != previous_session
        points, _ = inputs(stream_window(series, "a" * 64, identity, clock[0]))
        assert event_window_contract(points, clock[0])["passed"]

        publish(19)
        points, _ = inputs(stream_window(pool.trade_series(key), "a" * 64, identity, clock[0]))
        assert not event_window_contract(points, clock[0])["passed"]

        pool.retire((key,))
        pool.sync_catalog((key,))
        wait_for(lambda: pool.coverage_receipt(key)["status"] == "ACKNOWLEDGED")
        assert pool.trade_series(key) == ()
        publish(20)
        assert len(pool.trade_series(key)) == 1


def test_540_acknowledged_trades_are_simultaneous_with_stable_assignments_and_exact_bbo():
    market = Market(acknowledge=False)
    pool = stream.IOLTradeStreamPool(lambda: "demo-oauth-receipt", clock=lambda: RECEIVED,
                                    connect=market.connect, open_spacing_seconds=0.02)
    keys = catalogue(540)
    pool.sync_catalog([*keys, *reversed(keys)])

    with running(pool):
        wait_for(lambda: len(market.pending) == 11)
        assert pool.coverage_metrics()["continuous_desired"] == 540
        assert pool.coverage_metrics()["continuous_subscribed"] == 0
        assert pool.coverage_metrics()["accepted_trade_frames_total"] == 0
        assert pool.coverage_metrics()["accepted_quote_frames_total"] == 0
        assert pool.recent_trades() == ()
        assert pool.evidence(keys[0]) is None
        market.release_acks()
        wait_for(lambda: len(pool.recent_trades()) == 540)
        wait_for(lambda: pool.coverage_metrics()["accepted_quote_frames_total"] == 540)
        status = pool.coverage_metrics()
        assert status == {"pool_state": "SUBSCRIBED", "degradation_reason": "", "open_connections": 11,
                          "catalog_transport_keys": 540, "continuous_desired": 540, "continuous_subscribed": 540,
                          "continuous_ack_keys": list(map(list, keys)), "rotating_desired": 0, "rotating_subscribed": 0,
                          "accepted_trade_frames_total": 540, "accepted_quote_frames_total": 540}
        assert all(right - left >= 0.017 for left, right in zip(market.connected, market.connected[1:]))
        assert {request["token"] for _, request in market.calls if request["action"] == "auth_token"} == {"demo-oauth-receipt"}
        assert {request["action"] for _, request in market.calls} == {"auth_token", "subscribe"}
        receipt = pool.evidence(keys[0])
        assert receipt["price"] == WIRE_PRICE and receipt["received_at"] == RECEIVED.isoformat()
        assert "spread_bps" not in receipt
        recent = dict(pool.recent_trades())[keys[0]]
        assert recent["quote_at"] == AT.isoformat() and recent["spread_bps"] == pytest.approx(1)

        calls = len(market.calls)
        pool.sync_catalog(list(reversed(keys)))
        assert pool.evidence(keys[0]) == receipt and len(market.calls) == calls

        # A transport identity lost and immediately reintroduced must earn a
        # new ACK. The other 539 subscriptions keep their existing receipts.
        other = pool.evidence(keys[-1])
        pool.retire([keys[0]])
        pool.sync_catalog(keys)
        assert pool.evidence(keys[0]) is None
        assert pool.evidence(keys[-1]) == other
        wait_for(lambda: pool.coverage_metrics()["continuous_subscribed"] == 540)
        changes = [(call["action"], call["trades"]) for _, call in market.calls[calls:]
                   if call["action"] in {"subscribe", "unsubscribe"}]
        assert changes == [("unsubscribe", ["|".join(keys[0])]), ("subscribe", ["|".join(keys[0])])]

        all_keys = catalogue(575)
        pool.sync_catalog(all_keys)
        pool.want_many(all_keys)
        wait_for(lambda: pool.coverage_metrics()["rotating_subscribed"] == 25)
        status = pool.coverage_metrics()
        assert status["continuous_desired"] == 550
        assert status["rotating_desired"] == 25 and status["degradation_reason"] == "IOL_WS_ROTATION_CAPACITY"
        assert pool.state == "SUBSCRIBED" and status["pool_state"] == "DEGRADED"
        assert market.peak_open == status["open_connections"] == 12
        assert pool.coverage_receipt(all_keys[-1]) == {"mode": "ROTATING", "status": "ACKNOWLEDGED",
                                                       "reason": "IOL_WS_ROTATION_CAPACITY"}
        assert all(call["trades"] == call["quotes"] for _, call in market.calls if call["action"] == "subscribe")
        wait_for(lambda: "spread_bps" in dict(pool.recent_trades()).get(all_keys[-1], {}))
    with pytest.raises(ValueError, match="IOL_STREAM_POOL_INVALID_LIMITS"):
        stream.IOLTradeStreamPool(lambda: None, max_connections=13)


def test_gateway_sweeps_every_overflow_key_after_acks_without_scanner_cycles(monkeypatch):
    ticks = [100.]
    monkeypatch.setattr(stream.time, "monotonic", lambda: ticks[0])
    pool = stream.IOLTradeStreamPool(lambda: "demo", clock=lambda: RECEIVED, max_connections=2)
    keys = catalogue(166)
    pool.sync_market_catalog(keys, opened=keys[:50])
    pool._rotation_enabled = True
    pool._advance_rotation()
    rotating = pool._streams[pool._rotating_slot]
    first = rotating._keys()
    assert len(first) == 50 and first.isdisjoint(keys[:50])
    hinted = next(k for k in reversed(keys) if k not in first)
    pool.want_many([*keys[:50], hinted])
    ticks[0] += stream.HEARTBEAT_SECONDS * 2
    pool._advance_rotation()
    assert rotating._keys() == first
    assert pool.coverage_metrics()["rotating_sweep_acknowledged"] == 0

    def complete_slice():
        rotating._set_state("SUBSCRIBED", "demo", rotating._keys())
        pool._advance_rotation()
        ticks[0] += stream.HEARTBEAT_SECONDS
        pool._advance_rotation()

    key = min(first)
    evidence = {"trade_at": AT.isoformat(), "received_at": RECEIVED.isoformat(),
                "price": WIRE_PRICE, "shares": "1"}
    pool.record_trade_activity(key, evidence, RECEIVED, 0, token="demo",
                               slot=pool._rotating_slot, revision=rotating._wanted[key])
    complete_slice()
    assert key not in rotating._keys() and hinted in rotating._keys()
    assert pool.evidence(key)["trade_at"] == AT.isoformat()
    assert dict(pool.recent_trades())[key]["scalping_span"] is False
    assert pool.coverage_metrics()["rotating_sweep_acknowledged"] == 50
    complete_slice()
    complete_slice()
    status = pool.coverage_metrics()
    assert status["rotating_sweeps_completed"] == 1
    assert status["rotating_last_full_acknowledged"] == status["rotating_eligible"] == 116
    assert status["continuous_desired"] == 50
    pool.sync_catalog(set(keys) - {key})
    pool.sync_catalog(keys)
    assert pool.evidence(key) is None


def test_rate_limit_pauses_pool_opens_and_keeps_previously_acked_keys(monkeypatch):
    monkeypatch.setattr(stream, "RATE_LIMIT_SECONDS", 0.6)
    market = Market(auth_errors={1: 429})
    pool = stream.IOLTradeStreamPool(lambda: "fixture", clock=lambda: RECEIVED,
                                    connect=market.connect, max_connections=4, open_spacing_seconds=0.02)
    keys = catalogue(130)
    pool.sync_catalog(keys)
    with running(pool):
        wait_for(lambda: pool.coverage_metrics()["degradation_reason"] == "IOL_WS_RATE_LIMITED")
        assert len(market.connected) == 2
        assert pool.coverage_metrics()["continuous_subscribed"] == 50
        assert pool.coverage_metrics()["rotating_desired"] >= 30
        time.sleep(0.15)
        assert len(market.connected) == 2
        wait_for(lambda: pool.coverage_metrics()["pool_state"] == "SUBSCRIBED")
        assert market.connected[2] - market.connected[1] >= 0.55
        assert pool.coverage_metrics()["continuous_subscribed"] == 130


def test_forbidden_supplemental_socket_reuses_only_an_already_authorized_socket():
    market = Market(auth_errors={1: 403})
    bearer = ["same-bearer"]
    pool = stream.IOLTradeStreamPool(lambda: bearer[0], clock=lambda: RECEIVED,
                                    connect=market.connect, max_connections=4, open_spacing_seconds=0.02)
    keys = catalogue(130)
    pool.sync_catalog(keys)
    with running(pool):
        wait_for(lambda: pool.coverage_metrics()["degradation_reason"] == "IOL_WS_FORBIDDEN")
        pool.want_many(keys[-50:])
        wait_for(lambda: pool.coverage_metrics()["rotating_subscribed"] == 50)
        status = pool.coverage_metrics()
        assert status["continuous_subscribed"] == 0 and status["open_connections"] == 1
        assert len(market.connected) == 2
        assert pool.coverage_receipt(keys[-1])["mode"] == "ROTATING"
        assert pool.coverage_receipt(keys[-1])["status"] == "ACKNOWLEDGED"
        wait_for(lambda: pool.evidence(keys[-1]) is not None)
        receipt = pool.evidence(keys[-1])
        assert receipt["price"] == WIRE_PRICE
        bearer[0] = "renewed-by-owner"
        assert pool.evidence(keys[-1]) is None
        wait_for(lambda: pool.coverage_metrics()["pool_state"] == "SUBSCRIBED")
        assert pool.coverage_metrics()["continuous_subscribed"] == 130
        wait_for(lambda: pool.evidence(keys[-1]) is not None)
        assert pool.evidence(keys[-1])["stream_session"] != receipt["stream_session"]


def test_rejected_subscription_batch_and_session_close_remain_holds():
    active = Event()
    keys = catalogue(54)
    market = Market(bad_wire="|".join(keys[-1]))
    pool = stream.IOLTradeStreamPool(lambda: "fixture", clock=lambda: RECEIVED, active=active.is_set,
                                    connect=market.connect, max_connections=3, open_spacing_seconds=0.02)
    pool.sync_catalog(keys)
    with running(pool):
        assert pool.state == "WAITING_FOR_SESSION" and len(market.connected) == 0
        active.set()
        wait_for(lambda: pool.coverage_metrics()["degradation_reason"] == "IOL_WS_SUBSCRIPTION_REJECTED")
        wait_for(lambda: pool.coverage_metrics()["continuous_subscribed"] == 50)
        assert pool.coverage_receipt(keys[-1]) == {"mode": "ROTATING", "status": "HOLD",
                                                  "reason": "IOL_WS_SUBSCRIPTION_REJECTED"}
        pool.want_many(keys)
        assert pool.evidence(keys[-1]) is None
        assert len(market.connected) == 2
        previous = pool.evidence(keys[1])["stream_session"]
        active.clear()
        assert pool.state == "WAITING_FOR_SESSION"
        assert pool.recent_trades() == ()
        wait_for(lambda: pool.coverage_metrics()["open_connections"] == 0)
        active.set()
        wait_for(lambda: pool.evidence(keys[1]) is not None)
        assert pool.evidence(keys[1])["stream_session"] != previous


def test_handshake_finishing_after_session_close_does_not_send_the_bearer():
    active = Event()
    active.set()
    market = Market()

    @contextmanager
    def closes_after_handshake(url, **options):
        with market.connect(url, **options) as socket:
            active.clear()
            yield socket

    pool = stream.IOLTradeStreamPool(lambda: "fixture", active=active.is_set, connect=closes_after_handshake,
                                    max_connections=2, open_spacing_seconds=0.02)
    pool.sync_catalog(catalogue(1))
    with running(pool):
        wait_for(lambda: len(market.connected) == 1 and not market.open)
        assert pool.state == "WAITING_FOR_SESSION"
        assert market.calls == []


def test_shared_forbidden_receipt_halts_authentication_on_an_inflight_socket():
    market = Market(acknowledge=False)
    release = Event()

    @contextmanager
    def delay_second_handshake(url, **options):
        with market.connect(url, **options) as socket:
            if socket.number == 1:
                assert release.wait(5)
            yield socket

    pool = stream.IOLTradeStreamPool(lambda: "fixture", connect=delay_second_handshake,
                                    max_connections=3, open_spacing_seconds=0.02)
    pool.sync_catalog(catalogue(60))
    with running(pool):
        try:
            wait_for(lambda: len(market.connected) == 2 and len(market.pending) == 1)
            with market.lock:
                market.pending.pop()[0].receive_error(403)
            wait_for(lambda: pool.coverage_metrics()["degradation_reason"] == "IOL_WS_FORBIDDEN")
        finally:
            release.set()
        wait_for(lambda: not market.open)
        assert [number for number, request in market.calls if request["action"] == "auth_token"] == [0]


@pytest.mark.parametrize("busy", (False, True))
def test_oversubscribed_live_sweep_preserves_open_and_never_claims_the_full_catalog(monkeypatch, busy):
    ticks = [100.]
    clock = [RECEIVED]
    monkeypatch.setattr(stream.time, "monotonic", lambda: ticks[0])
    pool = stream.IOLTradeStreamPool(lambda: "session", clock=lambda: clock[0])
    keys = catalogue(8286)
    live, opened = set(keys[-1334:]), keys[0]
    pool.sync_market_catalog(keys, opened=[opened], live_candidates=live)
    pool._rotation_enabled = True
    initial = [s._keys() for s in pool._streams]
    assert len(set.union(*initial) & live) == 599
    assert opened in initial[0] and all(s._quotes_enabled for s in pool._streams)
    revision = pool._streams[0]._wanted[opened]
    for elapsed in range(stream.FRESH_SECONDS + 1):
        clock[0] = RECEIVED + timedelta(seconds=elapsed)
        ticks[0] = 100. + elapsed
        before = [s._keys() for s in pool._streams]
        for s, wanted in zip(pool._streams, before):
            s._set_state("SUBSCRIBED", "session", wanted)
            if busy:
                s._trades = {k: {"trade_at": clock[0].isoformat()} for k in wanted}
        pool._advance_rotation()
        after = [s._keys() for s in pool._streams]
        assert sum(a != b for a, b in zip(before, after)) <= 1
        assert all(len(batch) == 50 for batch in after)
        assert len(set.union(*after)) == 600
        assert pool._streams[0]._wanted[opened] == revision
        if elapsed < stream.HEARTBEAT_SECONDS:
            assert initial == after
        status = pool.coverage_metrics(include_keys=False)
        if status["live_sweeps_completed"]:
            break
    assert status["live_last_full_acknowledged"] == status["live_candidates"] == len(live)
    assert 0 < status["live_last_full_seconds"] <= stream.FRESH_SECONDS
    assert status["protected_subscribed"] == 1
    assert (status["retained_for_continuity"] > 0) is busy
    assert status["rotating_sweeps_completed"] == 0
    assert status["rotating_last_full_acknowledged"] == 0
    assert status["degradation_reason"] == "IOL_WS_ROTATION_CAPACITY"
    assert set.union(*after) - live - {opened}  # general discovery remains funded


def test_catalog_change_preserves_open_and_maturing_window_and_expires_stale_activity(monkeypatch):
    tick = [100.]
    now = [RECEIVED]
    monkeypatch.setattr(stream.time, "monotonic", lambda: tick[0])
    keys = catalogue(300)
    pool = stream.IOLTradeStreamPool(lambda: "owner", max_connections=3, clock=lambda: now[0])
    opened = keys[0]
    pool.sync_market_catalog(keys, opened=[opened], live_candidates=keys)
    pool._rotation_enabled = True
    first = pool._streams[0]
    active = min(first._keys() - {opened})
    unseen = max(set(keys) - set.union(*(s._keys() for s in pool._streams)))
    first._set_state("SUBSCRIBED", "owner", first._keys())
    original = first._wanted[active]
    for minute in range(16):
        tick[0] = 100. + minute * 60
        now[0] = RECEIVED + timedelta(minutes=minute)
        row = {"trade_at": (now[0] - timedelta(microseconds=1)).isoformat(),
               "received_at": now[0].isoformat(), "price": WIRE_PRICE, "shares": "12",
               "day_nominals": str(12 * (minute + 1)), "stream_session": "a" * 64}
        first._trades[active] = row
        first._remember_trade(active, row)
        pool._advance_rotation()
        tick[0] += stream.HEARTBEAT_SECONDS
        pool._advance_rotation()
        if minute == 0:
            pool.sync_market_catalog(keys, opened=(opened, unseen), live_candidates=keys)
            assert pool.coverage_receipt(unseen)["status"] == "PENDING"
            assert pool.coverage_receipt(opened)["status"] == "ACKNOWLEDGED"
        assert first._wanted[active] == original
        first._set_state("SUBSCRIBED", "owner", first._keys())
    assert len(pool.trade_series(active)) == 16
    assert dict(pool.recent_trades())[active]["scalping_span"] is True
    # Neither a quote nor a duplicate hint renews the trade window.
    now[0] += timedelta(seconds=stream.FRESH_SECONDS + 1)
    first._quotes[active] = {"quote_at": now[0].isoformat(), "spread_bps": 1}
    pool.want_many([active] * 100)
    pool._advance_rotation()
    tick[0] += stream.HEARTBEAT_SECONDS
    pool._advance_rotation()
    assert active not in first._keys()
    assert pool.trade_series(active) == ()
    assert pool.coverage_receipt(opened)["status"] == "ACKNOWLEDGED"


@pytest.mark.parametrize("code", (400, 404))
def test_sweep_needs_new_bearer_acks_and_rejected_live_keys_are_visible_holds(monkeypatch, code):
    tick, token = [100.], ["first"]
    monkeypatch.setattr(stream.time, "monotonic", lambda: tick[0])
    keys = catalogue(8286)
    live = keys[-1334:]
    pool = stream.IOLTradeStreamPool(lambda: token[0], clock=lambda: RECEIVED)
    pool.sync_market_catalog(keys, live_candidates=live)
    pool._rotation_enabled = True

    def acknowledged_tick():
        for s in pool._streams:
            s._set_state("SUBSCRIBED", token[0], s._keys())
        pool._advance_rotation()
        tick[0] += 1

    for _ in range(21):
        acknowledged_tick()
    assert pool.coverage_metrics()["live_sweep_acknowledged"] == 300
    token[0] = "renewed"
    pool._advance_rotation()
    status = pool.coverage_metrics()
    assert not status["rotating_subscribed"] and not status["live_subscribed"]
    assert not status["rotating_sweep_acknowledged"] and not status["live_sweep_acknowledged"]
    assert not status["live_last_full_seconds"] and not status["rotating_last_full_seconds"]
    for _ in range(20):
        acknowledged_tick()
    failed = min(pool._streams[0]._keys())
    error = stream.StreamError(code)
    error.keys = (failed,)
    pool._streams[0]._set_state("WAITING_FOR_RECONNECT")
    pool._connection_closed(0, token[0], error)
    assert pool.coverage_receipt(failed)["status"] == "HOLD"
    for _ in range(stream.FRESH_SECONDS):
        acknowledged_tick()
        status = pool.coverage_metrics(include_keys=False)
        if status["live_sweeps_completed"]:
            break
    assert status["live_last_full_acknowledged"] == status["live_eligible"] == 1333
    assert status["live_candidates"] == 1334 and status["live_rejected"] == 1
    assert status["live_last_full_seconds"] > 0
    pool.sync_market_catalog(keys, opened=keys[:1], live_candidates=live)
    after = pool.coverage_metrics()
    assert after["live_last_full_seconds"] == status["live_last_full_seconds"]
    assert after["live_last_full_acknowledged"] == 1333
    token[0] = "third"
    reset = pool.coverage_metrics()
    assert reset["live_eligible"] == 1334 and reset["live_rejected"] == 0
    assert reset["live_last_full_acknowledged"] == reset["live_sweeps_completed"] == 0


def test_next_socket_does_not_reuse_an_unacknowledged_unsubscribe(monkeypatch):
    tick = [100.]
    monkeypatch.setattr(stream.time, "monotonic", lambda: tick[0])
    pool = stream.IOLTradeStreamPool(lambda: "owner", max_connections=2)
    pool.sync_catalog(catalogue(101))
    pool._rotation_enabled = True
    left, right = pool._streams
    for s in pool._streams:
        s._set_state("SUBSCRIBED", "owner", s._keys())
    pool._advance_rotation()
    tick[0] += stream.HEARTBEAT_SECONDS
    pool._advance_rotation()
    pending, = left._retiring()
    tick[0] += 1
    pool._advance_rotation()
    assert pending not in right._keys()


@pytest.mark.parametrize("size", (130, 8286))
def test_forbidden_keeps_open_on_only_authorized_socket(size):
    keys = catalogue(size)
    opened = keys[-1]
    pool = stream.IOLTradeStreamPool(lambda: "owner", max_connections=4)
    pool.sync_market_catalog(keys, opened=[opened], live_candidates=keys)
    pool._rotation_enabled = True
    first = pool._streams[0]
    pool._socket_authenticated(0, "owner")
    first._set_state("SUBSCRIBED", "owner", first._keys())
    first._trades[opened] = {"trade_at": AT.isoformat(), "received_at": RECEIVED.isoformat()}
    original = first._wanted[opened]
    pool._connection_closed(1, "owner", stream.StreamError(403))
    pool.want_many(keys[:-1])
    assert pool._rotating_slot == 0
    assert len(first._keys()) == 50 and first._wanted[opened] == original
    assert pool.coverage_metrics()["protected_subscribed"] == 1
    assert pool.evidence(opened)["trade_at"] == AT.isoformat()
    assert not pool._start_connection(1, "owner")
    assert not pool._session_allowed("owner", authenticate=True)
