"""Exercise the real session and pool against captive WebSocket frame fixtures."""
from collections import deque
from datetime import datetime, timedelta, timezone
import json
from threading import Event
import unittest
from unittest.mock import patch

from rc6_iol_trade_stream import IOLTradeStreamPool


KEY = ("TEST", "BCBA", "T1")
TOKEN = "synthetic-test-bearer"
AT = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)


def trade(at):
    return {"type": "T", "code": 200, "msg": {"S": KEY[0], "M": KEY[1], "T": KEY[2],
        "D": at.isoformat(), "P": 100, "X": 5, "TS": 12}}


def quote(at):
    return {"type": "Q", "code": 200, "msg": {"S": KEY[0], "M": KEY[1], "T": KEY[2],
        "D": at.isoformat(), "V": [{"T": "BID", "N": 1, "P": 99, "X": 2},
                                   {"T": "OFFER", "N": 1, "P": 100, "X": 3}]}}


class ReceiptClock:
    def __init__(self, delay):
        self.delay = delay
        self.reset(AT)

    def reset(self, at):
        self.at = at
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.at if self.calls == 1 else self.at + self.delay


class CaptiveSocket:
    """No networking; only actual recv/send paths and ordered native ACKs."""
    def __init__(self, clock, stop, frames, *, heartbeat=False, before_frame=None):
        self.clock, self.stop = clock, stop
        self.queued = deque()
        self.frames = deque(frames)
        self.actions = []
        self.heartbeat = heartbeat
        self.subscribed = False
        self.delivered = False
        self.before_frame = before_frame

    def _ack(self, label):
        self.queued.append((AT - timedelta(seconds=10), {"type": "Success", "code": 200, "msg": label}))

    def send(self, raw):
        action = json.loads(raw)["action"]
        self.actions.append(action)
        if action == "auth_token":
            self._ack("Connected")
        elif action == "subscribe":
            self.subscribed = True
            self._ack("Subscribed")
        elif action == "ping":
            if self.subscribed and self.heartbeat and not self.delivered:
                self.queued.extend(self.frames)
                self.frames.clear()
                self.delivered = True
            self._ack("Pong")

    def recv(self, timeout):
        if self.queued:
            at, frame = self.queued.popleft()
        elif self.frames and not self.heartbeat:
            at, frame = self.frames.popleft()
        elif self.heartbeat and not self.delivered:
            # First ordinary poll after subscription should advance to the
            # next heartbeat; HEARTBEAT_SECONDS=0 makes that deterministic.
            raise TimeoutError()
        else:
            self.stop.set()
            raise TimeoutError()
        if self.before_frame is not None and frame["type"] in {"T", "Q"}:
            self.before_frame(frame)
        self.clock.reset(at)
        return json.dumps(frame)


class StreamArrivalCausality(unittest.TestCase):
    def session(self, frames, *, delay=timedelta(seconds=2), heartbeat=False, before_frame=None):
        stop = Event()
        clock = ReceiptClock(delay)
        # Configure one actual pool slot directly; no allocator, network,
        # bearer acquisition, Docker, or production identity is involved.
        pool = IOLTradeStreamPool(lambda: TOKEN, clock=clock, max_connections=2)
        pool._token = TOKEN
        pool._catalog = {KEY}
        pool._assigned[KEY] = 0
        stream = pool._streams[0]
        stream.want(KEY)
        socket = CaptiveSocket(clock, stop, frames, heartbeat=heartbeat,
                               before_frame=(lambda frame: before_frame(stream, frame)) if before_frame else None)
        with patch("rc6_iol_trade_stream.HEARTBEAT_SECONDS", 0 if heartbeat else 1000):
            stream._session(socket, TOKEN, stop, pool=pool, slot=0)
        self.assertIn("subscribe", socket.actions)
        self.assertEqual(socket.actions[-1], "disconnect")
        return stream, pool, socket

    def test_future_at_wire_trade_never_becomes_cached_evidence(self):
        stream, pool, _ = self.session([(AT, trade(AT + timedelta(seconds=1)))])
        # The source event happened after recv, although parsing/processing
        # is two seconds later. It must not join cache, history, or activity.
        self.assertEqual(pool._trade_cursor, 0)
        sample, error = stream.observation(KEY)
        self.assertTrue(sample is None, "Invalid T frame was accepted into the stream cache")
        self.assertEqual(error, "IOL_TRADE_SAMPLE_ABSENT")
        self.assertEqual(stream.trade_series(KEY, TOKEN), ())

    def test_future_at_wire_bbo_never_becomes_ranking_evidence(self):
        stream, _, _ = self.session([(AT, quote(AT + timedelta(seconds=1)))])
        self.assertNotIn(KEY, stream._quotes)

    def test_processing_clock_rollback_never_publishes_causally_invalid_trade(self):
        stream, pool, _ = self.session([(AT, trade(AT - timedelta(seconds=3)))],
                                       delay=-timedelta(seconds=2))
        self.assertEqual(pool._trade_cursor, 0)
        sample, error = stream.observation(KEY)
        self.assertTrue(sample is None, "Invalid T frame was accepted into the stream cache")
        self.assertEqual(error, "IOL_TRADE_SAMPLE_ABSENT")

    def test_ordinary_valid_trade_retains_conservative_processing_clock(self):
        event = AT - timedelta(seconds=1)
        stream, pool, _ = self.session([(AT, trade(event)), (AT, quote(event))])
        evidence, error = stream.observation(KEY)
        self.assertEqual(error, "")
        self.assertEqual(evidence["trade_at"], event.isoformat())
        self.assertEqual(evidence["received_at"], (AT + timedelta(seconds=2)).isoformat())
        self.assertEqual(pool._trade_cursor, 1)
        self.assertEqual(stream._quotes[KEY]["quote_received_at"], evidence["received_at"])

    def test_invalid_inflight_trade_does_not_enter_complete_quote_capture(self):
        previous_at = AT - timedelta(seconds=5)
        handles = []

        def before_frame(stream, frame):
            if frame["msg"]["D"] == (AT + timedelta(seconds=1)).isoformat():
                prior, handle, started = stream.start_quote_match(KEY)
                self.assertEqual(prior["trade_at"], previous_at.isoformat())
                self.assertIsNotNone(started)
                self.assertIsNotNone(handle)
                handles.append(handle)

        stream, pool, _ = self.session([
            (AT - timedelta(seconds=4), trade(previous_at)),
            (AT, trade(AT + timedelta(seconds=1))),
        ], before_frame=before_frame)
        self.assertEqual(len(handles), 1)
        latest, events, status = stream.finish_quote_match(handles[0], received=AT + timedelta(seconds=3))
        self.assertEqual(status, "UNVERIFIED")
        self.assertEqual(events, ())
        self.assertEqual(latest[0]["trade_at"], previous_at.isoformat())
        self.assertEqual(pool._trade_cursor, 1)

    def test_heartbeat_valid_trade_uses_same_arrival_clock_and_activity(self):
        event = AT - timedelta(seconds=1)
        stream, pool, socket = self.session([(AT, trade(event))], heartbeat=True)
        self.assertIn("ping", socket.actions)
        evidence, error = stream.observation(KEY)
        self.assertEqual(error, "")
        self.assertEqual(evidence["received_at"], (AT + timedelta(seconds=2)).isoformat())
        self.assertEqual(pool._trade_cursor, 1)
        self.assertEqual(pool._trade_arrivals[KEY][2].isoformat(), evidence["received_at"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
