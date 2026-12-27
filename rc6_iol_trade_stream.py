"""Last-trade evidence from the authenticated, read-only IOL market stream."""
from collections import Counter, OrderedDict, deque
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from math import ceil, isfinite
from secrets import token_hex
from sys import getsizeof
from threading import Condition, Lock, Thread
from types import MappingProxyType
import time

from bs_instrument_contracts import aware_datetime, decimal_value
from rc6_iol_depth_shadow import DepthShadow
from rc6_iol_intraday import FRESH_SECONDS
from rc6_signal_contracts import SCALPING_TEMPORAL_CONTRACT


URL = "wss://stream-marketdata.invertironline.com"
TRADE_EVIDENCE = "_rc6_iol_trade"
TRADE_STATUS = "_rc6_iol_trade_status"
TRADE_HOLDS = frozenset({"IOL_TRADE_STREAM_NOT_READY", "IOL_TRADE_SUBSCRIPTION_PENDING",
                         "IOL_TRADE_SAMPLE_ABSENT", "IOL_TRADE_QUOTE_MISMATCH"})
MAX_TRADES = 50
MAX_CONNECTIONS = 12
TRADE_MARKER_FIELDS = ("trade_at", "day_nominals", "price", "shares")
HEARTBEAT_SECONDS = 15
SUBSCRIPTION_SYNC_SECONDS = 2
POOL_POLL_SECONDS = 1
RATE_LIMIT_SECONDS = 60
# Keep an actual event from every half-minute with activity, plus the latest
# event. The half-minute buckets retain two opportunities per minute of the
# strategy's required event span without retaining the entire feed.
WINDOW_BUCKET_SECONDS = 30
WINDOW_BUCKETS = SCALPING_TEMPORAL_CONTRACT["lookback_limit_seconds"] // WINDOW_BUCKET_SECONDS + 2
# The existing websocket transport limits are not strategy thresholds. Bound
# the additional per-RPC witness to one receive queue's frame budget. Overflow
# is explicit and cannot yield a falsely "unique" intermediate trade.
WS_MAX_FRAME_BYTES = 64 * 1024
WS_RECEIVE_QUEUE_HIGH_WATER = 16  # websockets.sync.client default
QUOTE_MATCH_MEMORY_BUDGET = WS_MAX_FRAME_BYTES * WS_RECEIVE_QUEUE_HIGH_WATER


class StreamError(RuntimeError):
    def __init__(self, code, *, retry_after=0):
        super().__init__("IOL_TRADE_STREAM_ERROR")
        self.code = code if type(code) is int else None
        self.retry_after = retry_after
        self.keys = ()


def _send(socket, action, **fields):
    socket.send(json.dumps({"action": action, **fields}, separators=(",", ":")))


def _receive(socket, timeout, *, clock=None):
    raw = socket.recv(timeout=timeout)
    arrived = clock() if clock is not None else None
    started = time.perf_counter()
    message = json.loads(raw, parse_float=Decimal)
    decoded_ms = (time.perf_counter() - started) * 1000
    if not isinstance(message, dict):
        raise StreamError(None)
    if message.get("type") == "Error":
        raise StreamError(message.get("code"))
    return (message, arrived, decoded_ms) if clock is not None else message


def _ack(socket, label, on_trade, *, clock=None, active=None):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if active is not None and not active():
            return False
        remaining = max(0, deadline - time.monotonic())
        try:
            frame = _receive(socket, min(1, remaining) if active is not None else remaining, clock=clock)
        except TimeoutError:
            if active is not None:
                continue
            raise
        if active is not None and not active():
            return False
        result, *timing = frame if clock is not None else (frame,)
        if (result.get("type"), result.get("code"), result.get("msg")) == ("Success", 200, label):
            return True
        on_trade(result, *timing)
    raise TimeoutError("IOL_TRADE_STREAM_ACK_TIMEOUT")


def last_trade(message, received):
    """Parse a documentary T event without accepting a quote, Book or HTTP clock."""
    if (message.get("type"), message.get("code")) != ("T", 200):
        return None
    payload = message.get("msg")
    if not isinstance(payload, dict):
        return None
    key = tuple(payload.get(k) for k in ("S", "M", "T"))
    if any(not isinstance(value, str) for value in key):
        return None
    try:
        at = aware_datetime(payload.get("D")).astimezone(timezone.utc)
        price = decimal_value(payload.get("P"), "IOL trade price", positive=True)
        shares = decimal_value(payload.get("X"), "IOL trade volume", positive=True)
    except (ValueError, TypeError, ArithmeticError):
        return None
    if at > received:
        return None
    evidence = {"trade_at": at.isoformat(), "received_at": received.isoformat(),
                "price": str(price), "shares": str(shares), "transport_key": list(key)}
    # IOL documents TS as the day's cumulative nominal quantity. X is the
    # REST matching field and must not be used as interval volume.
    if "TS" in payload:
        try:
            evidence["day_nominals"] = str(decimal_value(payload["TS"], "IOL TS", nonnegative=True))
        except (ValueError, TypeError, ArithmeticError):
            pass
    return key, evidence


def _best_quote(message, received):
    """IOL BBO for ranking; no quote returned here can authorize a fill."""
    if (message.get("type"), message.get("code")) != ("Q", 200):
        return None
    payload = message.get("msg")
    if not isinstance(payload, dict) or not isinstance(payload.get("V"), list):
        return None
    key = tuple(payload.get(field) for field in ("S", "M", "T"))
    if any(not isinstance(value, str) for value in key):
        return None
    try:
        quote_at = aware_datetime(payload.get("D")).astimezone(timezone.utc)
        if quote_at > received or len(payload["V"]) != 2:
            return None
        sides = {}
        for item in payload["V"]:
            if item["T"] not in {"BID", "OFFER"} or type(item["N"]) is not int or item["N"] != 1:
                return None
            decimal_value(item["X"], "IOL BBO quantity", positive=True)
            sides[item["T"]] = decimal_value(item["P"], "IOL BBO price", positive=True)
        spread = float((sides["OFFER"] / sides["BID"] - 1) * 10_000)
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return None
    if not isfinite(spread) or spread < 0:
        return None
    return key, {"quote_at": quote_at.isoformat(), "quote_received_at": received.isoformat(),
                 "spread_bps": spread}


def matched_trade(evidence, quote, received):
    """Same venue trade evidenced by the price and IOL's documented X/shares field."""
    if not isinstance(evidence, dict) or not isinstance(quote, dict):
        return None
    try:
        if (decimal_value(quote["prices"]["current"], "IOL current", positive=True) !=
                decimal_value(evidence["price"], "IOL trade price", positive=True) or
                decimal_value(quote["volume"]["shares"], "IOL quote volume", positive=True) !=
                decimal_value(evidence["shares"], "IOL trade volume", positive=True)):
            return None
        trade_at = aware_datetime(evidence["trade_at"])
        if trade_at <= aware_datetime(evidence["received_at"]) <= received:
            return evidence["trade_at"]
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None
    return None


# Only bounded diagnostic categories, never native prices, volumes, session IDs
# or provider payloads. These fields are not consulted for entry authority.
MATCH_DIAGNOSTIC_VALUES = {
    **{f"{side}_match_{field}": frozenset(("MATCH", "MISMATCH", "UNVERIFIED", "ABSENT", "SCOPE_MISMATCH"))
       for side in ("before", "after") for field in ("price", "shares", "clock")},
    "match_history": frozenset(("NOT_ELIGIBLE", "NONE", "MULTIPLE", "UNVERIFIED", "OVERFLOW")),
}


def trade_match_diagnostic(evidence, quote, received, key):
    """Bounded comparison of the exact observed bookend, not a causal claim
    about an unobserved trade. An intermediate trade may still differ.
    """
    fields = ("price", "shares", "clock")
    if not isinstance(evidence, dict):
        return dict.fromkeys(fields, "ABSENT")
    if evidence.get("transport_key") != list(key):
        return dict.fromkeys(fields, "SCOPE_MISMATCH")
    result = dict.fromkeys(fields, "UNVERIFIED")
    for field, container, item in (("price", "prices", "current"), ("shares", "volume", "shares")):
        try:
            equal = (decimal_value(quote[container][item], "IOL quote", positive=True) ==
                     decimal_value(evidence[field], "IOL trade", positive=True))
            result[field] = "MATCH" if equal else "MISMATCH"
        except (KeyError, ValueError, TypeError, ArithmeticError, OverflowError):
            pass
    try:
        valid = aware_datetime(evidence["trade_at"]) <= aware_datetime(evidence["received_at"]) <= received
        result["clock"] = "MATCH" if valid else "MISMATCH"
    except (KeyError, ValueError, TypeError, ArithmeticError, OverflowError):
        pass
    return result


class IOLTradeStream:
    """One connection for recently requested scanner keys, sharing its REST bearer."""

    def __init__(self, bearer, *, connect=None, clock=None, quotes=False):
        self._bearer = bearer
        self._connect = connect
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = Lock()
        self._wanted = OrderedDict()
        self._wanted_revision = 0
        self._trades = {}
        self._windows = {}
        self._quote_match_capture = None
        self._quotes = {}
        self._quotes_enabled = quotes
        self._accepted_frames = {"trade_at": 0, "quote_at": 0}
        self._subscribed = {}
        self._state = "WAITING_FOR_SCANNER"
        self._stream_token = None

    def want(self, key):
        self.want_many((key,))

    def want_many(self, keys):
        with self._lock:
            self._wanted_revision += 1
            for key in keys:
                self._wanted.setdefault(key, self._wanted_revision)
                self._wanted.move_to_end(key)
                if len(self._wanted) > MAX_TRADES:
                    retired, _ = self._wanted.popitem(last=False)
                    self._trades.pop(retired, None)
                    self._windows.pop(retired, None)
                    self._quotes.pop(retired, None)

    def retire(self, keys):
        with self._lock:
            for key in keys:
                self._wanted.pop(key, None)
                self._trades.pop(key, None)
                self._windows.pop(key, None)
                self._quotes.pop(key, None)

    def _replace_wanted(self, keys):
        wanted = OrderedDict.fromkeys(keys)
        if len(wanted) > MAX_TRADES:
            raise ValueError("IOL_STREAM_SUBSCRIPTION_LIMIT")
        with self._lock:
            self._wanted_revision += 1
            self._wanted = OrderedDict((key, self._wanted.get(key, self._wanted_revision)) for key in wanted)
            self._trades = {key: row for key, row in self._trades.items() if key in wanted}
            self._windows = {key: rows for key, rows in self._windows.items() if key in wanted}
            self._quotes = {key: row for key, row in self._quotes.items() if key in wanted}

    def evidence(self, key):
        return self.observation(key)[0]

    def observation(self, key):
        token = self._bearer()
        with self._lock:
            if self._state != "SUBSCRIBED" or self._stream_token != token:
                return None, "IOL_TRADE_STREAM_NOT_READY"
            if key not in self._wanted or self._subscribed.get(key) != self._wanted[key]:
                return None, "IOL_TRADE_SUBSCRIPTION_PENDING"
            sample = self._trades.get(key)
            if sample is None:
                return None, "IOL_TRADE_SAMPLE_ABSENT"
            return {**sample, "transport_key": list(key)}, ""

    def _snapshot(self, token, *, include_trades=False):
        with self._lock:
            if self._state != "SUBSCRIBED" or self._stream_token != token:
                return set(), {}
            keys = {key for key, revision in self._subscribed.items() if self._wanted.get(key) == revision}
            if not include_trades:
                return keys, {}
            return keys, {
                key: {**self._trades[key], "transport_key": list(key), **self._quotes.get(key, {}),
                      "scalping_span": self._has_span(key)}
                for key in keys if key in self._trades
            }

    def _has_span(self, key):
        rows = self._windows.get(key)
        if not rows or len(rows) <= SCALPING_TEMPORAL_CONTRACT["minimum_samples"]:
            return False
        span = (aware_datetime(self._trades[key]["trade_at"]) - aware_datetime(rows[0][1]["trade_at"])).total_seconds()
        return span >= SCALPING_TEMPORAL_CONTRACT["minimum_observed_span_seconds"]

    def trade_series(self, key, token):
        with self._lock:
            if (self._state != "SUBSCRIBED" or self._stream_token != token
                    or key not in self._wanted or self._subscribed.get(key) != self._wanted[key]):
                return ()
            last = self._trades.get(key)
            history = self._windows.get(key)
            if last is None or (history and last["trade_at"] < history[-1][1]["trade_at"]):
                return ()
            rows = [sample for _, sample in history] if history else []
            if not rows or rows[-1] is not last:
                rows.append(last)
            return tuple(dict(sample) for sample in rows)

    def start_quote_match(self, key, *, clock=None):
        """Pin the *complete observed* event sequence only for one in-flight REST quote.

        The strategy history is intentionally sampled in 30s buckets. It
        cannot prove uniqueness of an intermediate event in the REST RPC.
        """
        token = self._bearer()
        with self._lock:
            if (self._quote_match_capture is not None or not token
                    or self._state != "SUBSCRIBED" or self._stream_token != token
                    or key not in self._wanted or self._subscribed.get(key) != self._wanted[key]):
                return None, None, None
            prior = self._trades.get(key)
            if not prior or not prior.get("stream_session") or prior.get("transport_key") != list(key):
                return None, None, None
            capture = {"key": key, "revision": self._wanted[key], "session": prior["stream_session"],
                       "prior": dict(prior), "events": [], "bytes": 0, "status": "COMPLETE"}
            started = aware_datetime((clock or self._clock)())
            self._quote_match_capture = capture
            return dict(prior), capture, started

    def finish_quote_match(self, capture, *, received=None):
        """Detach the window atomically with the last observed trade.

        A socket/session/assignment change or incomplete collection cannot
        authorize intermediate recovery. The handle is private to the gateway.
        """
        token = self._bearer()
        with self._lock:
            if capture is None or capture is not self._quote_match_capture:
                return None, (), "UNVERIFIED"
            self._quote_match_capture = None
            key = capture["key"]
            latest = self._trades.get(key)
            if (not token or self._state != "SUBSCRIBED" or self._stream_token != token
                    or self._wanted.get(key) != capture["revision"]
                    or self._subscribed.get(key) != capture["revision"]
                    or not latest or latest.get("stream_session") != capture["session"]
                    or latest.get("transport_key") != list(key)):
                return None, (), "UNVERIFIED"
            events, status = tuple(capture["events"]), capture["status"]
            if received is not None and status == "COMPLETE":
                # The receive thread can observe another print between HTTP
                # return and this lock. Its later knowledge is not the REST
                # receipt's bookend. Use the last complete observation that
                # was known at that causal cutoff, never a sampled fallback.
                try:
                    cutoff = aware_datetime(received)
                    rows = (capture["prior"], *events)
                    if any(aware_datetime(row["trade_at"]) > aware_datetime(row["received_at"])
                           for row in rows):
                        return None, (), "UNVERIFIED"
                    receipts = tuple(aware_datetime(row["received_at"]) for row in rows)
                    if receipts[0] > cutoff or any(later < earlier for earlier, later in zip(receipts, receipts[1:])):
                        return None, (), "UNVERIFIED"
                    known = tuple(row for row, clock in zip(rows, receipts) if clock <= cutoff)
                    latest = known[-1]
                    events = known[1:]
                except (TypeError, KeyError, ValueError, OverflowError):
                    return None, (), "UNVERIFIED"
            return (dict(latest), ""), events, status

    def _remember_trade(self, key, sample):
        capture = self._quote_match_capture
        if capture is not None and key == capture["key"] and capture["status"] == "COMPLETE":
            if sample.get("stream_session") != capture["session"]:
                capture.update(status="UNVERIFIED", events=[])
            else:
                # Account the shallow dict, its bounded scalar fields and the
                # only nested field (transport key) conservatively, including
                # list allocations. Do not retain partially sampled history.
                row = dict(sample)
                size = getsizeof(row) + sum(getsizeof(k) + getsizeof(v) +
                    (sum(getsizeof(item) for item in v) if isinstance(v, list) else 0)
                    for k, v in row.items())
                capture["bytes"] += size
                capture["events"].append(row)
                if capture["bytes"] + getsizeof(capture["events"]) > QUOTE_MATCH_MEMORY_BUDGET:
                    capture.update(status="OVERFLOW", events=[])
        bucket = int(aware_datetime(sample["trade_at"]).timestamp()) // WINDOW_BUCKET_SECONDS
        rows = self._windows.setdefault(key, deque(maxlen=WINDOW_BUCKETS))
        if not rows or bucket > rows[-1][0]:
            rows.append((bucket, sample))

    def _keys(self):
        with self._lock:
            return set(self._wanted)

    def _retiring(self):
        with self._lock:
            return self._subscribed.keys() - self._wanted.keys()

    def _frame_counts(self):
        with self._lock:
            return self._accepted_frames["trade_at"], self._accepted_frames["quote_at"]

    def _has_wanted(self):
        with self._lock:
            return bool(self._wanted)

    def _set_state(self, state, token=None, subscribed=()):
        with self._lock:
            if (self._quote_match_capture is not None and
                    (token is None or token != self._stream_token)):
                self._quote_match_capture.update(status="UNVERIFIED", events=[])
            self._state, self._stream_token = state, token
            self._subscribed = (dict(subscribed) if isinstance(subscribed, dict) else
                                {key: self._wanted[key] for key in subscribed if key in self._wanted})
            if token is None:
                self._trades.clear()
                self._quotes.clear()
                # Keep authenticated history for the same assigned instrument.
                # A new socket must contribute its own trade before returning it.
                # Strategy checks still reject gaps and cumulative counter resets.

    @property
    def state(self):
        with self._lock:
            return self._state

    def run(self, stop, *, pool=None, slot=None):
        from websockets.exceptions import InvalidStatus, WebSocketException
        from websockets.sync.client import connect

        connect = self._connect or connect
        rejected_token = None
        backoff = 2
        while not stop.is_set():
            token = self._bearer()
            if not token or token == rejected_token or not self._has_wanted():
                stop.wait(1)
                continue
            if pool is not None and not pool._start_connection(slot, token):
                stop.wait(min(0.25, pool.open_spacing_seconds))
                continue
            self._set_state("CONNECTING")
            failure = None
            try:
                if pool is not None and not pool._session_allowed(token, authenticate=True):
                    continue
                with connect(URL, proxy=None, open_timeout=5, close_timeout=1,
                             ping_interval=None, max_size=WS_MAX_FRAME_BYTES,
                             max_queue=WS_RECEIVE_QUEUE_HIGH_WATER) as socket:
                    if pool is not None:
                        pool._socket_opened(slot)
                    self._session(socket, token, stop, pool=pool, slot=slot)
                backoff = 2
            except StreamError as exc:
                failure = exc
            except InvalidStatus as exc:
                seconds = (int(value) for value in exc.response.headers.get_all("Retry-After")
                           if value.isascii() and value.isdigit() and len(value) <= 9)
                failure = StreamError(exc.response.status_code, retry_after=max(seconds, default=0))
            except (OSError, ValueError, TimeoutError, WebSocketException):
                failure = StreamError(None)
            finally:
                self._set_state("WAITING_FOR_RECONNECT")
                if pool is not None:
                    pool._connection_closed(slot, token, failure)
            if failure is not None:
                if pool is None and failure.code in (401, 403):
                    rejected_token = token
                backoff = (max(RATE_LIMIT_SECONDS, failure.retry_after)
                           if failure.code == 429 else min(RATE_LIMIT_SECONDS, 2 * backoff))
            stop.wait(backoff)

    def _session(self, socket, token, stop, *, pool=None, slot=None):
        active = {}
        depth = getattr(pool, "depth_shadow", None)
        book = None
        stream_session = token_hex(32)

        def session_open():
            return (not stop.is_set() and token == self._bearer()
                    and (pool is None or pool._session_allowed(token)))

        def record(message, arrived=None, decoded_ms=None):
            if pool is not None and not session_open():
                return  # A receive started in-session may finish after the close.
            received = self._clock()
            if message.get("type") == "B" and depth is not None:
                depth.record(slot, message, arrived or received)
                return
            if message.get("type") == "Q" and self._quotes_enabled:
                sample, field = _best_quote(message, received), "quote_at"
            else:
                sample, field = last_trade(message, received), "trade_at"
            if sample is None:
                # A malformed T frame explicitly for the pinned transport
                # key might hide a second matching print. It does not become
                # usable evidence and the RPC cannot claim a complete capture.
                payload = message.get("msg")
                if message.get("type") == "T" and isinstance(payload, dict):
                    with self._lock:
                        capture = self._quote_match_capture
                        if (capture is not None and tuple(payload.get(k) for k in ("S", "M", "T")) == capture["key"]
                                and active.get(capture["key"]) == capture["revision"]
                                and self._wanted.get(capture["key"]) == capture["revision"]):
                            capture.update(status="UNVERIFIED", events=[])
                return
            if sample[0] not in active:
                return
            key, evidence = sample
            if field == "trade_at":
                evidence["stream_session"] = stream_session
            accepted = False
            with self._lock:
                cache = self._trades if field == "trade_at" else self._quotes
                previous = cache.get(key)
                capture = self._quote_match_capture
                if (field == "trade_at" and capture is not None and capture["key"] == key
                        and previous is not None and evidence[field] < previous[field]
                        and self._wanted.get(key) == active[key]):
                    # Accepted trade history is chronologically monotonic.
                    # A late, earlier print makes a claimed complete RPC
                    # sequence unverifiable; do not silently drop it there.
                    capture.update(status="UNVERIFIED", events=[])
                if (self._wanted.get(key) == active[key]
                        and (previous is None or evidence[field] >= previous[field])):
                    self._accepted_frames[field] += 1
                    repeated_trade = field == "trade_at" and previous is not None and all(
                        previous.get(name) == evidence.get(name) for name in TRADE_MARKER_FIELDS)
                    if (field == "trade_at" and capture is not None and capture["key"] == key
                            and "day_nominals" not in evidence and (repeated_trade or "TS" in message["msg"])):
                        # With absent/invalid cumulative volume, two identical
                        # marks can be a retransmission or distinct prints.
                        # Preserve strategy dedup but never assert uniqueness.
                        capture.update(status="UNVERIFIED", events=[])
                    if not repeated_trade:
                        cache[key] = evidence
                        if field == "trade_at":
                            self._remember_trade(key, evidence)
                        accepted = True
            if (accepted and field == "trade_at" and pool is not None and arrived is not None
                    and token == self._bearer()):
                pool.record_trade_activity(key, evidence, arrived, decoded_ms, token=token,
                                           slot=slot, revision=active[key])

        if token != self._bearer() or (pool is not None and not pool._session_allowed(token, authenticate=True)):
            return

        _send(socket, "auth_token", token=token)
        if not _ack(socket, "Connected", record, clock=self._clock, active=session_open):
            return
        if pool is not None:
            pool._socket_authenticated(slot, token)
        ping_at = time.monotonic() + HEARTBEAT_SECONDS
        sync_at = time.monotonic()
        while session_open() and self._has_wanted():
            tick = time.monotonic()
            if tick >= ping_at:
                _send(socket, "ping")
                if not _ack(socket, "Pong", record, active=session_open):
                    return
                ping_at = time.monotonic() + HEARTBEAT_SECONDS
            if tick >= sync_at and (pool is None or pool._subscriptions_allowed()):
                with self._lock:
                    wanted = dict(self._wanted)
                # A retired transport key can quickly reappear for a different
                # catalogue identity. Its prior ACK and samples expire at retire.
                removed = {key for key, revision in active.items() if wanted.get(key) != revision}
                added = wanted.keys() - (active.keys() - removed)
                for action, ack, keys in (("unsubscribe", "Unsubscribed", removed),
                                          ("subscribe", "Subscribed", added)):
                    if keys:
                        if not session_open():
                            return
                        wires = ["|".join(key) for key in sorted(keys)]
                        _send(socket, action, trades=wires, quotes=wires if self._quotes_enabled else [], order_book=[])
                        try:
                            if not _ack(socket, ack, record, clock=self._clock, active=session_open):
                                return
                        except StreamError as exc:
                            if action == "subscribe":
                                exc.keys = tuple(keys)
                            raise
                        if action == "subscribe":
                            active.update((key, wanted[key]) for key in keys)
                        else:
                            for key in keys:
                                active.pop(key)
                        self._set_state("SUBSCRIBED" if active else "SUBSCRIBING", token, active)
                        if pool is not None and active and action == "subscribe":
                            pool._subscription_restored(slot, token)
                # B has its own ACK. It never participates in the T/Q batch,
                # never opens a socket and cannot mark a trade subscription bad.
                if depth is not None and active and session_open():
                    target = depth.target(slot)
                    if target != book:
                        adding = book is None
                        wire = (target if adding else book)[0]
                        try:
                            _send(socket, "subscribe" if adding else "unsubscribe",
                                  trades=[], quotes=[], order_book=["|".join(wire)])
                            if not _ack(socket, "Subscribed" if adding else "Unsubscribed",
                                        record, clock=self._clock, active=session_open):
                                return
                        except StreamError as exc:
                            if not session_open():
                                return
                            depth.disable("subscribe" if adding else "unsubscribe")
                            if exc.code not in (400, 403, 404):
                                raise
                            # A rejection of this B request does not revoke T/Q.
                            # Quarantine the book even if the server keeps sending.
                            book = None
                            depth.close(slot)
                        except (TimeoutError, OSError, ValueError):
                            # Late ACKs cannot be attributed safely on this socket.
                            depth.disable()
                            raise
                        else:
                            book = target if adding else None
                            if adding:
                                depth.acknowledge(slot, book)
                            else:
                                depth.close(slot)
                sync_at = time.monotonic() + SUBSCRIPTION_SYNC_SECONDS
            if not session_open():
                break
            try:
                record(*_receive(socket, 1, clock=self._clock))
            except TimeoutError:
                continue
        _send(socket, "disconnect")


class FrozenMarketCatalog(Mapping):
    """One copied, immutable transport-to-native map from the local gateway.

    The pool may reuse its previously validated wire scope on object identity.
    Ordinary mappings (including dynamic mapping proxies) still take the full
    validation path because their backing content can change.
    """

    __slots__ = ("_values",)

    def __init__(self, values):
        if hasattr(self, "_values"):
            raise AttributeError("IOL_FROZEN_MARKET_CATALOG")
        object.__setattr__(self, "_values", MappingProxyType(dict(values)))

    def __setattr__(self, name, value):
        raise AttributeError("IOL_FROZEN_MARKET_CATALOG")

    def __delattr__(self, name):
        raise AttributeError("IOL_FROZEN_MARKET_CATALOG")

    def __getitem__(self, key):
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


class IOLTradeStreamPool:
    """Share a bounded set of sockets between continuous and discovery traffic."""

    def __init__(self, bearer, *, clock=None, active=None, connect=None,
                 max_connections=MAX_CONNECTIONS, open_spacing_seconds=1.0):
        if (type(max_connections) is not int or not 2 <= max_connections <= MAX_CONNECTIONS
                or not isfinite(open_spacing_seconds) or open_spacing_seconds <= 0):
            raise ValueError("IOL_STREAM_POOL_INVALID_LIMITS")
        self._bearer = bearer
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._active = active or (lambda: True)
        self.open_spacing_seconds = open_spacing_seconds
        self._lock = Lock()
        self._reserved = max_connections - 1
        self._rotating_slot = self._reserved
        self._streams = tuple(IOLTradeStream(bearer, connect=connect, clock=clock, quotes=True)
                              for _ in range(max_connections))
        self._catalog = set()
        self._families = {}
        self._family_source = None
        self._opened = set()
        self._live = set()
        self._order = {}
        self._elastic = False
        self._slot_ack = {}
        self._visited = {}
        self._retained = set()
        self._next_turn = 0.0
        self._live_seen = set()
        self._live_started = None
        self._live_sweeps = self._live_last_full = self._live_last_seconds = 0
        self._assigned = {}
        self._rotation = OrderedDict()
        self._rotation_enabled = False
        self._rotation_hints = OrderedDict()
        self._rotation_seen = set()
        self._rotation_acked_at = None
        self._rotation_started = None
        self._rotation_sweeps = 0
        self._rotation_last_full = 0
        self._rotation_last_seconds = 0
        self._rotation_causes = {}
        self._rejected_keys = {}
        self._claims = set()
        self._open = set()
        self._authenticated = {}
        self._reconnect_started = {}
        self._reconnect_metrics = Counter()
        self._issues = {}
        self._suspended = set()
        self._token = None
        self._blocked = ""
        self._retry_at = 0.0
        self._next_open = 0.0
        self._activity = Condition()
        self._trade_cursor = 0
        self._trade_arrivals = OrderedDict()
        self._trade_timings = deque(maxlen=2048)
        self.depth_shadow = DepthShadow()

    def compare_exit_depth(self, identity, payload, received, *, asset=None):
        token = self._bearer()
        if token and token == self._token and self._active():
            self.depth_shadow.compare(identity, payload, received, asset=asset)

    def record_trade_activity(self, key, evidence, arrived, decoded_ms, *, token=None,
                              slot=None, revision=None):
        """Measure native frame age before parsing and wake on distinct T events."""
        trade = aware_datetime(evidence["trade_at"])
        received = aware_datetime(evidence["received_at"])
        if not trade <= arrived <= received:
            return
        marker = (trade, evidence.get("day_nominals"), evidence["price"], evidence["shares"])
        with self._lock, self._activity:
            if token is not None and token != self._token:
                return
            if slot is not None and (key not in self._catalog
                    or self._slot_for(key) != slot
                    or self._streams[slot]._wanted.get(key) != revision):
                return
            previous = self._trade_arrivals.get(key)
            if previous is not None and (trade < previous[1][0] or marker == previous[1]):
                return
            age_ms = (arrived - trade).total_seconds() * 1000
            self._trade_timings.append((age_ms, decoded_ms, (received - arrived).total_seconds() * 1000))
            self._trade_cursor += 1
            self._trade_arrivals[key] = (self._trade_cursor, marker, received, dict(evidence))
            self._trade_arrivals.move_to_end(key)
            if len(self._trade_arrivals) > MAX_CONNECTIONS * MAX_TRADES:
                self._trade_arrivals.popitem(last=False)
            self._activity.notify_all()

    def wait_trade_activity(self, keys, after, seconds):
        """Coalesce each exact transport key to its latest event without using REST."""
        with self._activity:
            if after is None:
                return self._trade_cursor, ()
            self._activity.wait_for(lambda: any(
                key in self._trade_arrivals and self._trade_arrivals[key][0] > after
                for key in keys), timeout=seconds)
            rows = []
            for key in keys:
                row = self._trade_arrivals.get(key)
                if row is not None and row[0] > after:
                    rows.append((key, row[1][0], row[2]))
            return self._trade_cursor, rows

    def trade_latency(self):
        with self._activity:
            samples = tuple(self._trade_timings)
        if not samples:
            return {"distinct_frames": 0}
        result = {"distinct_frames": len(samples),
                  "age_over_120_seconds": sum(row[0] > 120_000 for row in samples)}
        for label, values in zip(("event_to_socket_ms", "json_decode_ms", "socket_to_callback_ms"), zip(*samples)):
            ordered = sorted(values)
            result[label] = {"p50": round(ordered[(len(ordered) - 1) // 2], 3),
                             "p95": round(ordered[(95 * len(ordered) + 99) // 100 - 1], 3)}
        return result

    @staticmethod
    def _wire_keys(keys):
        result = set()
        for key in keys:
            if (not isinstance(key, (tuple, list)) or len(key) != 3
                    or any(not isinstance(value, str) or not value or "|" in value for value in key)):
                raise ValueError("IOL_STREAM_POOL_INVALID_TRANSPORT_KEY")
            result.add(tuple(key))
        return result

    def sync_catalog(self, keys):
        """Replace eligible transport keys without moving existing assignments."""
        self.sync_market_catalog(keys)

    def _reset_sweeps_locked(self, *, live):
        self._rotation_seen.clear()
        self._rotation_started = self._rotation_acked_at = None
        self._rotation_last_full = self._rotation_last_seconds = 0
        if live:
            self._live_seen.clear()
            self._live_started = None
            self._live_last_full = self._live_last_seconds = 0

    def sync_market_catalog(self, keys, *, opened=(), live_candidates=()):
        """Ranks are hints for coverage, never an extension of the exact wire catalog."""
        opened = self._wire_keys(opened)
        live = self._wire_keys(live_candidates)
        with self._lock:
            # The gateway supplies a fresh frozen map for each changed exact
            # native scope. Unchanged polls reuse its already validated wire
            # keys, not the provider observations. Auth/retry and ranking
            # checks are still executed on every poll. An intervening retire
            # invalidates _family_source and forces full validation.
            catalog = (self._catalog if type(keys) is FrozenMarketCatalog and self._family_source is keys
                       else self._wire_keys(keys))
            opened &= catalog
            live &= catalog
            self._refresh_locked(self._bearer())
            # The gateway supplies its exact, de-duplicated transport map.
            # Do not classify a symbol by spelling. Legacy lists have no
            # family evidence and keep their existing discovery order.
            if self._family_source is not keys or self._catalog != catalog:
                self._families = {}
                self._family_source = None
                if isinstance(keys, Mapping):
                    families = {k: identity[1] for k, identity in keys.items()
                                if isinstance(identity, tuple) and len(identity) == 5
                                and identity[0] == k[0] and isinstance(identity[1], str)
                                and identity[1]}
                    if families.keys() == catalog:
                        self._families = families
                        self._family_source = keys
            if (catalog, opened, live) != (self._catalog, self._opened, self._live):
                retired = self._catalog.difference(catalog)
                with self._activity:
                    for key in retired:
                        self._trade_arrivals.pop(key, None)
                        self._rotation_hints.pop(key, None)
                self._visited = {k: at for k, at in self._visited.items() if k in catalog}
                self._order = {k: self._order.get(k) or sha256("|".join(k).encode()).digest() for k in catalog}
                self._reset_sweeps_locked(live=self._live != live)
                self._catalog = catalog
                self._opened, self._live = opened, live
                self._reconcile_locked()

    def _slot_for(self, key):
        if self._elastic:
            return self._assigned.get(key, self._rotation.get(key))
        return self._assigned.get(key, self._rotating_slot)

    def _waiting_order(self, keys, *, general=False):
        # A hint may break a tie but cannot move a recently serviced symbol
        # ahead of an unvisited one. Stable transport digests avoid A..B bias.
        return sorted(keys, key=lambda k: (not general and k not in self._live,
                                          self._visited.get(k, -1.0), k not in self._rotation_hints,
                                          self._order[k]))

    def _discovery_slice(self, ordered, count):
        """Keep the oldest waiting key, then give missing families a turn.

        These are subscriptions only. A receipt still needs the socket ACK
        and dwell. A trade, REST book and entry decision have independent gates.
        """
        if not self._families or count < 2 or len(ordered) <= count:
            return ordered[:count]
        first = {}
        for key in ordered:
            family = self._families.get(key)
            if family:
                first.setdefault(family, key)
        chosen = dict.fromkeys(list(first.values())[:count])
        for key in ordered:
            if len(chosen) == count:
                break
            chosen[key] = None
        return list(chosen)

    def _spare_discovery(self, movable):
        """Bound general discovery by unused live revisit time and physical slots."""
        if not self._families or not movable or not self._live or self._suspended or self._rejected_keys:
            return 0
        period = max(HEARTBEAT_SECONDS + SUBSCRIPTION_SYNC_SECONDS + POOL_POLL_SECONDS,
                     self.open_spacing_seconds * len(self._streams))
        # Keep one complete dwell in reserve. A late or incomplete sweep
        # immediately hands all extra slots back to the live cohort.
        if (self._live_last_full != len(self._live) or self._live_started is None
                or not 0 < self._live_last_seconds < FRESH_SECONDS - period
                or not 0 <= time.monotonic() - self._live_started < FRESH_SECONDS - period):
            return 0
        turns = int(FRESH_SECONDS // period) - 1
        room = sum(s != self._rotating_slot and k not in self._retained for k, s in self._rotation.items())
        if not room or turns <= 0:
            return 0
        demand = len(self._live.difference(self._assigned, self._retained))
        spare = max(0, room - ceil(demand / turns))
        return min(movable * spare // room,
                   int(movable * (FRESH_SECONDS - period - self._live_last_seconds) / FRESH_SECONDS))

    def _allocate_locked(self):
        """Preserve socket affinity, including partial windows on a scope refresh."""
        slots = {i: set() for i in range(len(self._streams)) if i not in self._suspended}
        eligible = self._catalog.difference(self._rejected_keys)
        targets = self._opened & eligible
        # When all live candidates fit with room left for a general sweep,
        # none of them needs to lose its window, even on a quiet instrument.
        if len(targets | self._live) <= (len(slots) - 1) * MAX_TRADES:
            targets.update(self._live & eligible)
        previous = {k: self._slot_for(k) for k in (*self._assigned, *self._rotation) if k in eligible}
        current = {k: s for k, s in previous.items() if s in slots}
        for key, slot in current.items():
            slots[slot].add(key)
        # Changes in the open portfolio override discovery; do not shuffle
        # the other 599 keys when a single position appears.
        missing = sorted(targets.difference(current), key=lambda k: (k not in self._opened, self._order[k]))
        for key in missing:
            slot = next((s for s, keys in slots.items() if len(keys) < MAX_TRADES), None)
            if slot is None:
                victim = max(current.keys() - targets, default=None,
                             key=lambda k: (k not in self._live, k not in self._retained, self._order[k]))
                if victim is None:
                    break
                slot = current.pop(victim)
                slots[slot].remove(victim)
            current[key] = slot
            slots[slot].add(key)
        waiting = iter(self._waiting_order(eligible.difference(current)))
        for slot, keys in slots.items():
            while len(keys) < MAX_TRADES:
                key = next(waiting, None)
                if key is None:
                    break
                keys.add(key)
                current[key] = slot
        self._assigned = {k: s for k, s in current.items() if k in targets}
        self._rotation = OrderedDict((k, s) for k, s in current.items() if k not in targets)
        if self._rotating_slot not in self._rotation.values():
            self._rotating_slot = max(slots, key=lambda s: (len(slots[s] - targets - self._retained), s),
                                      default=self._reserved)
        if not self._elastic:
            self._rotation_seen.clear()
            self._rotation_started = None
        self._elastic = True
        self._rotation_seen.intersection_update(eligible.difference(self._assigned))
        self._retained.intersection_update(self._rotation)
        self._rejected_keys = {k: reason for k, reason in self._rejected_keys.items() if k in self._catalog}
        self._rotation_causes = {k: reason for k, reason in self._rotation_causes.items()
                                 if k in self._catalog and k not in self._assigned}
        for slot, stream in enumerate(self._streams):
            wanted = slots.get(slot, set())
            if wanted != stream._keys():
                self._slot_ack.pop(slot, None)
                stream._replace_wanted(wanted)

    def _advance_elastic_locked(self, token, now):
        """Replace at most one acknowledged, fully dwelled slice per turn."""
        if self._rotation_started is None:
            self._rotation_started = now
        if self._live_started is None:
            self._live_started = now
        ready = []
        for slot, stream in enumerate(self._streams):
            wanted = stream._keys()
            if not wanted or not wanted <= stream._snapshot(token)[0]:
                self._slot_ack.pop(slot, None)
                continue
            since = self._slot_ack.setdefault(slot, now)
            if now - since >= HEARTBEAT_SECONDS:
                ready.append((since, slot))
        if not ready or now < self._next_turn:
            return
        _, slot = min(ready)
        stream = self._streams[slot]
        keys, trades = stream._snapshot(token, include_trades=True)
        self._slot_ack.pop(slot, None)
        if not keys or keys != stream._keys():
            return
        self._next_turn = now + self.open_spacing_seconds
        self._visited.update(dict.fromkeys(keys, now))
        self._rotation_seen.update(keys.difference(self._assigned))
        overflow = self._catalog.difference(self._assigned, self._rejected_keys)
        if overflow and overflow <= self._rotation_seen:
            self._rotation_sweeps += 1
            self._rotation_last_full = len(overflow)
            self._rotation_last_seconds = round(now - self._rotation_started)
            self._rotation_started = now
            self._rotation_seen.clear()
        live = self._live.difference(self._rejected_keys)
        self._live_seen.update(keys.intersection(live))
        if live and self._live_seen == live:
            self._live_sweeps += 1
            self._live_last_full = len(live)
            self._live_last_seconds = round(now - self._live_started)
            self._live_started = now
            self._live_seen.clear()

        # Leave one general sweep available even at peak demand. Other
        # lanes retain real activity on its original socket so that T/Q
        # history can mature; neither an ACK nor a BBO alone renews a lease.
        general = slot == self._rotating_slot
        previous = self._retained.intersection(keys)
        self._retained.difference_update(keys)
        if not general:
            clock = self._clock()
            fresh = [k for k, row in trades.items()
                     if k in self._rotation and (not self._live or k in self._live)
                     and 0 <= (clock - aware_datetime(row["trade_at"])).total_seconds() <= FRESH_SECONDS]
            # Preserve funded windows first. Only grant new continuity when
            # it still leaves enough turns for the live cohort at this cadence.
            fresh.sort(key=lambda k: (k not in previous, not trades[k]["scalping_span"],
                                      "spread_bps" not in trades[k], self._order[k]))
            self._retained.update(fresh[:max(len(previous.intersection(fresh)), self._continuity_room())])
        movable = keys.difference(self._assigned, self._retained)
        if not movable:
            return
        # A key released by another worker may still be subscribed until
        # that socket receives its Unsubscribed ACK.
        waiting = overflow.difference(self._rotation, *(s._retiring() for s in self._streams))
        count = len(movable)
        discovery = count if general else self._spare_discovery(count)
        if discovery:
            ordered = self._waiting_order(waiting, general=True)
            if general:
                additions = self._discovery_slice(ordered, count)
            else:
                # Protect the live share and preserve oldest-first admission
                # for every remaining key, including the small families.
                additions = [k for k in ordered if k in self._live][:count - discovery]
                reserved = set(additions)
                additions.extend(self._discovery_slice(
                    [k for k in ordered if k not in reserved], count - len(additions)))
        else:
            additions = self._waiting_order(waiting, general=False)[:count]
        if not additions:
            return
        removed = set(self._waiting_order(movable, general=general)[-len(additions):])
        for key in removed:
            self._rotation.pop(key)
        self._rotation.update(dict.fromkeys(additions, slot))
        # The existing socket loop waits for Unsubscribed before Subscribed.
        # Unchanged keys retain their own revisions, receipts and windows.
        stream._replace_wanted(keys.difference(removed).union(additions))

    def _continuity_room(self):
        # At most C + (turns-1) * rotating distinct visits fit a window.
        # This is a scheduling estimate. Only the ACK counters measure coverage.
        capacity = sum(s != self._rotating_slot for s in self._rotation.values())
        live = len(self._live.difference(self._assigned))
        period = max(HEARTBEAT_SECONDS + SUBSCRIPTION_SYNC_SECONDS + POOL_POLL_SECONDS,
                     self.open_spacing_seconds * len(self._streams))
        turns = int(FRESH_SECONDS // period)
        if live > capacity and turns > 1 and live <= turns * capacity:
            capacity -= ceil((live - capacity) / (turns - 1))
        return max(0, capacity - len(self._retained))

    def _rotate_locked(self, keys):
        for key in keys:
            if key in self._catalog and key not in self._assigned and key not in self._rejected_keys:
                self._rotation[key] = None
                self._rotation.move_to_end(key)
                if len(self._rotation) > MAX_TRADES:
                    victim = next((k for k in self._rotation if k not in self._opened), key)
                    self._rotation.pop(victim)

    def _reconcile_locked(self, displaced=()):
        # When the catalog outgrows all sockets, allow every idle key to
        # rotate in place. Keep the single-socket fallback for a 403.
        if (len(self._catalog) > len(self._streams) * MAX_TRADES
                and self._blocked != "IOL_WS_FORBIDDEN"):
            self._allocate_locked()
            return
        if self._elastic:
            self._assigned.update((k, s) for k, s in self._rotation.items() if s != self._rotating_slot)
            self._rotation = OrderedDict.fromkeys(k for k, s in self._rotation.items()
                                                  if s == self._rotating_slot)
            self._elastic = False
            self._slot_ack.clear()
            self._retained.clear()
            self._rotation_seen.clear()
            self._rotation_started = self._rotation_acked_at = None
        slots = {
            slot: set() for slot in range(self._reserved)
            if slot != self._rotating_slot and slot not in self._suspended
            and (self._blocked != "IOL_WS_FORBIDDEN" or self._authenticated.get(slot) == self._token)
        }
        eligible = self._catalog.difference(self._rejected_keys)
        self._assigned = {key: slot for key, slot in self._assigned.items() if key in eligible and slot in slots}
        for key, slot in self._assigned.items():
            slots[slot].add(key)
        vacancies = (slot for slot, assigned in slots.items() for _ in range(MAX_TRADES - len(assigned)))
        for key, slot in zip(sorted(eligible.difference(self._assigned),
                                     key=lambda k: (k not in self._opened, k not in self._live, k)), vacancies):
            self._assigned[key] = slot
            slots[slot].add(key)
        previous_rotation = tuple(self._rotation)
        if (self._blocked == "IOL_WS_FORBIDDEN"
                and self._authenticated.get(self._rotating_slot) == self._token):
            # A surviving authorized socket may become the only lane.
            # Keep its exact roster, especially opened positions, rather
            # than replacing it with the rejected socket's demand.
            survivors = self._streams[self._rotating_slot]._keys() & eligible
            self._rotation = OrderedDict.fromkeys(sorted(survivors))
            displaced = ()
        self._rotation = OrderedDict.fromkeys(key for key in self._rotation
                                             if key in eligible and key not in self._assigned)
        self._rotation_seen.intersection_update(eligible.difference(self._assigned))
        self._rotation_causes = {key: reason for key, reason in self._rotation_causes.items()
                                 if key in self._catalog and key not in self._assigned}
        self._rejected_keys = {key: reason for key, reason in self._rejected_keys.items() if key in self._catalog}
        self._rotate_locked(displaced)
        if tuple(self._rotation) != previous_rotation:
            self._rotation_acked_at = None
        slots[self._rotating_slot] = self._rotation
        for slot, stream in enumerate(self._streams):
            stream._replace_wanted(slots.get(slot, ()))

    def want(self, key):
        self.want_many((key,))

    def want_many(self, keys):
        # Preserve request order for the existing rotating path.
        ordered = list(keys)
        self._wire_keys(ordered)
        with self._lock:
            self._refresh_locked(self._bearer())
            if self._elastic or (self._rotation_enabled and not self._blocked):
                for key in map(tuple, ordered):
                    if key in self._catalog and key not in self._assigned and key not in self._rejected_keys:
                        self._rotation_hints[key] = None
                        self._rotation_hints.move_to_end(key)
                        if len(self._rotation_hints) > MAX_TRADES:
                            self._rotation_hints.popitem(last=False)
                return
            self._rotate_locked(tuple(key) for key in ordered)
            self._streams[self._rotating_slot]._replace_wanted(self._rotation)

    def _advance_rotation(self):
        """Sweep the actual overflow over the reserved socket, independently of REST."""
        with self._lock:
            token = self._bearer()
            self._refresh_locked(token)
            now = time.monotonic()
            if (not self._rotation_enabled or not token or not self._active()
                    or self._blocked or now < self._retry_at):
                self._slot_ack.clear()
                return
            if self._elastic:
                self._advance_elastic_locked(token, now)
                return
            overflow = self._catalog.difference(self._assigned, self._rejected_keys)
            if not overflow:
                return
            stream = self._streams[self._rotating_slot]
            if self._rotation:
                acknowledged, _ = stream._snapshot(token)
                if not self._rotation.keys() <= acknowledged:
                    self._rotation_acked_at = None
                    return
                if self._rotation_acked_at is None:
                    self._rotation_acked_at = now
                    return
                # Give each acknowledged slice one documented heartbeat to receive
                # a trade. A quiet instrument can be ACKed without any price update.
                if now - self._rotation_acked_at < HEARTBEAT_SECONDS:
                    return
                self._rotation_seen.update(self._rotation)
            if self._rotation_started is None:
                self._rotation_started = now
            remaining = overflow.difference(self._rotation_seen)
            if not remaining:
                self._rotation_sweeps += 1
                self._rotation_last_full = len(overflow)
                self._rotation_last_seconds = round(now - self._rotation_started)
                self._rotation_started = now
                self._rotation_seen.clear()
                remaining = overflow
            preferred = [key for key in self._rotation_hints if key in remaining]
            ordered = (*preferred, *sorted(remaining.difference(preferred)))
            self._rotation = OrderedDict.fromkeys(ordered[:MAX_TRADES])
            self._rotation_acked_at = None
            stream._replace_wanted(self._rotation)

    def retire(self, keys):
        retired = self._wire_keys(keys)
        with self._lock:
            for key in retired:
                self._families.pop(key, None)
            self._family_source = None
            self._reset_sweeps_locked(live=not retired.isdisjoint(self._live))
            self._catalog.difference_update(retired)
            self._opened.difference_update(retired)
            self._live.difference_update(retired)
            for key in retired:
                self._visited.pop(key, None)
                self._order.pop(key, None)
            with self._activity:
                for key in retired:
                    self._trade_arrivals.pop(key, None)
                    self._rotation_hints.pop(key, None)
            self._reconcile_locked()

    def _refresh_locked(self, token):
        changed = bool(token and token != self._token)
        if changed:
            self._token = token
            self._reconnect_started.clear()
            self._reconnect_metrics.clear()
            self.depth_shadow.reset()
            with self._activity:
                self._trade_arrivals.clear()
            self._blocked = ""
            self._rotating_slot = self._reserved
            # An old ACK is never proof of coverage on a new bearer. Keep
            # per-key affinity, but remeasure both sweeps from zero.
            self._reset_sweeps_locked(live=True)
            self._rotation_sweeps = self._live_sweeps = 0
            self._slot_ack.clear()
            self._retained.clear()
            self._issues.clear()
            self._rejected_keys.clear()
            self._rotation_causes.clear()
        if self._retry_at and time.monotonic() >= self._retry_at:
            self._retry_at = 0.0
            for slot in self._suspended:
                self._issues.pop(slot, None)
            self._suspended.clear()
            changed = True
        if changed:
            self._reconcile_locked()

    def _start_connection(self, slot, token):
        with self._lock:
            if token != self._bearer():
                return False
            self._refresh_locked(token)
            now = time.monotonic()
            if (not self._active() or self._blocked or slot in self._claims or now < max(self._next_open, self._retry_at)
                    or self._claims.difference(self._authenticated) or not self._streams[slot]._has_wanted()):
                return False
            self._next_open = now + self.open_spacing_seconds
            self._claims.add(slot)
            return True

    def _socket_opened(self, slot):
        with self._lock:
            self._open.add(slot)

    def _socket_authenticated(self, slot, token):
        with self._lock:
            self._authenticated[slot] = token
            self._issues.pop(slot, None)

    def _subscription_restored(self, slot, token):
        with self._lock:
            if self._token != token or self._authenticated.get(slot) != token:
                return
            start = self._reconnect_started.pop(slot, None)
            if start is not None:
                elapsed = max(0, round((time.monotonic() - start) * 1000))
                self._reconnect_metrics["ws_resubscriptions"] += 1
                self._reconnect_metrics["ws_last_resubscribe_ms"] = elapsed
                self._reconnect_metrics["ws_max_resubscribe_ms"] = max(
                    self._reconnect_metrics["ws_max_resubscribe_ms"], elapsed)

    def _session_allowed(self, token, *, authenticate=False):
        with self._lock:
            if not self._active() or self._token != token:
                return False
            if authenticate:
                return not self._blocked and time.monotonic() >= self._retry_at
            return self._blocked != "IOL_WS_AUTH_REJECTED"

    def _subscriptions_allowed(self):
        with self._lock:
            return time.monotonic() >= self._retry_at

    def _connection_closed(self, slot, token, failure):
        with self._lock:
            self.depth_shadow.close(slot)
            self._slot_ack.pop(slot, None)
            self._claims.discard(slot)
            self._open.discard(slot)
            self._authenticated.pop(slot, None)
            if token != self._token:
                return
            if failure is not None and self._streams[slot]._has_wanted():
                self._reconnect_started.setdefault(slot, time.monotonic())
            elif not self._streams[slot]._has_wanted():
                self._reconnect_started.pop(slot, None)
            if failure is None:
                if self._blocked == "IOL_WS_FORBIDDEN":
                    self._reconcile_locked()
                return
            code = failure.code
            reason = {401: "IOL_WS_AUTH_REJECTED", 403: "IOL_WS_FORBIDDEN",
                      429: "IOL_WS_RATE_LIMITED", 400: "IOL_WS_SUBSCRIPTION_REJECTED",
                      404: "IOL_WS_SUBSCRIPTION_REJECTED"}.get(code, "IOL_WS_CONNECTION_FAILED")
            self._issues[slot] = reason
            if code == 429:
                self._retry_at = max(self._retry_at, time.monotonic() + max(RATE_LIMIT_SECONDS, failure.retry_after))
                self._suspended.add(slot)
            elif code in (401, 403):
                self._blocked = reason
            if code in (400, 403, 404):
                rejected = set(failure.keys).intersection(self._catalog).difference(self._rejected_keys)
                if rejected:
                    self._reset_sweeps_locked(live=not rejected.isdisjoint(self._live))
                self._rejected_keys.update(dict.fromkeys(failure.keys, reason))
            if code == 403:
                available = [index for index, bearer in self._authenticated.items() if bearer == token]
                if self._rotating_slot not in available:
                    self._rotating_slot = max(available, default=self._reserved)
            displaced = sorted(key for key, index in self._assigned.items() if index == slot)
            previous_assignments = set(self._assigned)
            self._reconcile_locked(displaced)
            self._rotation_causes.update(dict.fromkeys(previous_assignments.difference(self._assigned), reason))

    def observation(self, key):
        with self._lock:
            token = self._bearer()
            self._refresh_locked(token)
            if not token or not self._active() or self._blocked == "IOL_WS_AUTH_REJECTED":
                return None, "IOL_TRADE_STREAM_NOT_READY"
            if key not in self._catalog or key in self._rejected_keys:
                return None, "IOL_TRADE_SUBSCRIPTION_PENDING"
            slot = self._slot_for(key)
            sample, reason = (self._streams[slot].observation(key) if slot is not None else
                              (None, "IOL_TRADE_SUBSCRIPTION_PENDING"))
            if sample is None and self._rotation_enabled and key not in self._assigned:
                with self._activity:
                    recent = self._trade_arrivals.get(key)
                    retained = self._retained_trade(recent, self._clock())
                if retained is not None:
                    return {**retained, "transport_key": list(key)}, ""
            return sample, reason

    @staticmethod
    def _retained_trade(row, now):
        if row is not None and 0 <= (now - row[1][0]).total_seconds() <= FRESH_SECONDS:
            return row[3]
        return None

    def evidence(self, key):
        return self.observation(key)[0]

    def _read_streams_locked(self, token, active, *, include_trades=False):
        if not token or not active or self._blocked == "IOL_WS_AUTH_REJECTED":
            return set(), set(), {}
        continuous, rotating, trades = set(), set(), {}
        for slot, stream in enumerate(self._streams):
            acknowledged, samples = stream._snapshot(token, include_trades=include_trades)
            if self._elastic:
                accepted = {key for key in acknowledged if self._slot_for(key) == slot}
                continuous.update(accepted.intersection(self._assigned))
                rotating.update(accepted.intersection(self._rotation))
            elif slot == self._rotating_slot:
                accepted = acknowledged.intersection(self._rotation)
                rotating.update(accepted)
            else:
                accepted = {key for key in acknowledged if self._assigned.get(key) == slot}
                continuous.update(accepted)
            trades.update((key, samples[key]) for key in accepted if key in samples)
        return continuous, rotating, trades

    def recent_trades(self):
        with self._lock:
            token = self._bearer()
            self._refresh_locked(token)
            active = self._active()
            trades = self._read_streams_locked(token, active, include_trades=True)[2]
            if self._rotation_enabled and token and active and self._blocked != "IOL_WS_AUTH_REJECTED":
                with self._activity:
                    now = self._clock()
                    for key, row in self._trade_arrivals.items():
                        if (key in trades or key in self._assigned or key not in self._catalog
                                or key in self._rejected_keys):
                            continue
                        if (retained := self._retained_trade(row, now)) is not None:
                            trades[key] = {**retained, "transport_key": list(key), "scalping_span": False}
            return tuple(sorted(trades.items()))

    def start_quote_match(self, key, *, clock=None):
        with self._lock:
            token = self._bearer()
            self._refresh_locked(token)
            if (not token or not self._active() or self._blocked == "IOL_WS_AUTH_REJECTED"
                    or key not in self._catalog or key in self._rejected_keys):
                return None, None, None
            slot = self._slot_for(key)
            if slot is None:
                return None, None, None
            prior, capture, started = self._streams[slot].start_quote_match(key, clock=clock)
            return prior, (slot, capture) if capture is not None else None, started

    def finish_quote_match(self, handle, *, received=None):
        if handle is None:
            return None, (), "UNVERIFIED"
        slot, capture = handle
        with self._lock:
            # Always detach, including revocation/rotation during the HTTP read.
            result = self._streams[slot].finish_quote_match(capture, received=received)
            token = self._bearer()
            self._refresh_locked(token)
            key = capture["key"]
            if (not token or not self._active() or self._blocked == "IOL_WS_AUTH_REJECTED"
                    or key not in self._catalog or key in self._rejected_keys
                    or slot != self._slot_for(key)):
                return None, (), "UNVERIFIED"
            return result

    def trade_series(self, key):
        with self._lock:
            token = self._bearer()
            self._refresh_locked(token)
            if (not token or not self._active() or self._blocked == "IOL_WS_AUTH_REJECTED"
                    or key not in self._catalog or key in self._rejected_keys):
                return ()
            slot = self._slot_for(key)
            return self._streams[slot].trade_series(key, token) if slot is not None else ()

    def coverage_receipt(self, key):
        """Return a transport qualification and cause, independent of trade freshness."""
        with self._lock:
            token = self._bearer()
            self._refresh_locked(token)
            continuous, rotating, _ = self._read_streams_locked(token, self._active())
            if key not in self._catalog:
                return {"mode": "OUT_OF_CATALOG", "status": "HOLD", "reason": ""}
            if key in self._rejected_keys:
                return {"mode": "ROTATING", "status": "HOLD", "reason": self._rejected_keys[key]}
            if key in self._assigned:
                return {"mode": "CONTINUOUS", "status": "ACKNOWLEDGED" if key in continuous else "PENDING",
                        "reason": self._blocked or self._issues.get(self._assigned[key], "")}
            return {"mode": "ROTATING", "status": "ACKNOWLEDGED" if key in rotating else "PENDING",
                    "reason": self._rotation_causes.get(key) or self._blocked or "IOL_WS_ROTATION_CAPACITY"}

    def coverage_metrics(self, *, include_keys=True):
        with self._lock:
            token = self._bearer()
            self._refresh_locked(token)
            active = self._active()
            continuous, rotating, _ = self._read_streams_locked(token, active)
            overflow = len(self._catalog) - len(self._assigned)
            reason = self._blocked or ("IOL_WS_RATE_LIMITED" if self._retry_at else "")
            if not reason and self._rejected_keys:
                reason = self._rejected_keys[min(self._rejected_keys)]
            if not reason:
                reason = next((self._issues[slot] for slot in sorted(self._issues)
                               if self._streams[slot]._has_wanted()), "")
            if not reason and overflow:
                reason = "IOL_WS_ROTATION_CAPACITY"
            if not active:
                state = "WAITING_FOR_SESSION"
            elif not self._catalog:
                state = "WAITING_FOR_SCANNER"
            elif not token:
                state = "WAITING_FOR_BEARER"
            elif reason:
                state = "DEGRADED"
            elif len(continuous) == len(self._catalog):
                state = "SUBSCRIBED"
            else:
                state = "SUBSCRIBING"
            counts = {"pool_state": state, "degradation_reason": reason, "open_connections": len(self._open),
                      "catalog_transport_keys": len(self._catalog), "continuous_desired": len(self._assigned),
                      "continuous_subscribed": len(continuous), "rotating_desired": overflow,
                      "rotating_subscribed": len(rotating)}
            counts.update(self._reconnect_metrics)
            frames = [stream._frame_counts() for stream in self._streams]
            counts["accepted_trade_frames_total"] = sum(trade for trade, _ in frames)
            counts["accepted_quote_frames_total"] = sum(quote for _, quote in frames)
            if self._rotation_enabled and overflow:
                counts.update(rotating_eligible=overflow - len(self._rejected_keys),
                              rotating_sweep_acknowledged=len(self._rotation_seen),
                              rotating_sweeps_completed=self._rotation_sweeps,
                              rotating_last_full_acknowledged=self._rotation_last_full,
                              rotating_last_full_seconds=self._rotation_last_seconds,
                              rotating_rejected=len(self._rejected_keys))
            if self._elastic:
                subscribed = continuous | rotating
                counts.update(protected_desired=len(self._opened),
                              protected_subscribed=len(self._opened & subscribed),
                              live_candidates=len(self._live), live_subscribed=len(self._live & subscribed),
                              live_eligible=len(self._live.difference(self._rejected_keys)),
                              live_rejected=len(self._live.intersection(self._rejected_keys)),
                              live_sweep_acknowledged=len(self._live_seen),
                              live_sweeps_completed=self._live_sweeps,
                              live_last_full_acknowledged=self._live_last_full,
                              live_last_full_seconds=self._live_last_seconds,
                              rotating_sockets=len(set(self._rotation.values())),
                              retained_for_continuity=len(self._retained & rotating))
            elif self._opened:
                counts.update(protected_desired=len(self._opened),
                              protected_subscribed=len(self._opened & (continuous | rotating)))
            if include_keys:
                counts["continuous_ack_keys"] = list(map(list, sorted(continuous)))
            return counts

    @property
    def state(self):
        counts = self.coverage_metrics(include_keys=False)
        if counts["continuous_subscribed"] or counts["rotating_subscribed"]:
            return "SUBSCRIBED"
        return counts["pool_state"]

    def run(self, stop):
        with self._lock:
            self._rotation_enabled = True
        workers = tuple(Thread(target=stream.run, args=(stop,), kwargs={"pool": self, "slot": slot},
                               name=f"iol-trade-stream-{slot + 1}", daemon=True)
                        for slot, stream in enumerate(self._streams))
        for worker in workers:
            worker.start()
        while not stop.wait(POOL_POLL_SECONDS):
            self._advance_rotation()
        for worker in workers:
            worker.join()
