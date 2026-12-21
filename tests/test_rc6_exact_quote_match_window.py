"""A sampled strategy history must not be used as a lossless RPC witness."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from rc6_iol_market_gateway import IOLMarketGateway
from rc6_iol_trade_stream import IOLTradeStream

AT = datetime(2026, 12, 18, 15, 0, 10, tzinfo=timezone.utc)
KEY = ("GGAL", "BCBA", "T1")
TOKEN = "test"
SESSION = "a" * 64
PAYLOAD = {"prices": {"current": "100"}, "volume": {"shares": "80"}}


def sample(offset, price, *, session=SESSION, shares="80"):
    at = (AT + timedelta(seconds=offset)).isoformat()
    return dict(transport_key=list(KEY), stream_session=session, trade_at=at,
                received_at=at, price=str(price), shares=shares)


def configured_stream():
    stream = IOLTradeStream(lambda: TOKEN)
    stream.want(KEY)
    stream._set_state("SUBSCRIBED", TOKEN, [KEY])
    return stream


def publish(stream, event):
    with stream._lock:
        stream._trades[KEY] = event
        stream._remember_trade(KEY, event)


def analyze(stream, before, capture, *, clock=AT+timedelta(seconds=4)):
    clocks = {}
    result = IOLMarketGateway._matched_quote_trade(SimpleNamespace(trade_stream=stream), KEY,
        PAYLOAD, clock, AT, before, clocks=clocks,
        match_window=stream.finish_quote_match(capture, received=clock))
    return result, clocks


@pytest.mark.parametrize("target_count", [0, 1, 2])
def test_same_30_second_bucket_keeps_intermediate_rpc_match(target_count):
    stream = configured_stream()
    before, target, after = sample(-1, 99), sample(1, 100), sample(3, 101)
    publish(stream, before)
    prior, capture, started = stream.start_quote_match(KEY, clock=lambda: AT)
    assert prior == before and capture is not None and started == AT
    if target_count:
        publish(stream, target)
    if target_count > 1:
        publish(stream, sample(2, 100))
    publish(stream, after)
    # Actual loss from subsampling, not a mocked "history" with all events.
    assert stream.trade_series(KEY, TOKEN) == (before, after)
    result, clocks = analyze(stream, before, capture)
    if target_count == 1:
        assert result == (target, "")
    else:
        assert result == (None, "IOL_TRADE_QUOTE_MISMATCH")
        assert clocks["match_history"] == ("MULTIPLE" if target_count else "NONE")
    assert stream._quote_match_capture is None


def test_sampled_history_without_complete_rpc_capture_never_authorizes_intermediate():
    stream = configured_stream()
    before, target, after = sample(-1, 99), sample(1, 100), sample(3, 101)
    publish(stream, before)
    publish(stream, target)
    publish(stream, after)
    result = IOLMarketGateway._matched_quote_trade(SimpleNamespace(trade_stream=stream), KEY,
        PAYLOAD, AT+timedelta(seconds=4), AT, before)
    assert result == (None, "IOL_TRADE_QUOTE_MISMATCH")


@pytest.mark.parametrize("fault", ["overflow", "new_session", "retired", "future", "wrong_identity", "quantity"])
def test_incomplete_or_ambiguous_rpc_window_fails_closed(fault, monkeypatch):
    from rc6_iol_trade_stream import QUOTE_MATCH_MEMORY_BUDGET
    import rc6_iol_trade_stream as ws
    stream = configured_stream()
    before, target, after = sample(-1, 99), sample(1, 100), sample(3, 101)
    publish(stream, before)
    prior, capture, started = stream.start_quote_match(KEY, clock=lambda: AT)
    assert prior == before
    if fault == "overflow":
        assert QUOTE_MATCH_MEMORY_BUDGET == ws.WS_MAX_FRAME_BYTES * ws.WS_RECEIVE_QUEUE_HIGH_WATER
        monkeypatch.setattr(ws, "QUOTE_MATCH_MEMORY_BUDGET", 1)  # exercise resource exhaustion
    if fault == "new_session":
        stream._set_state("CONNECTING")
        stream._set_state("SUBSCRIBED", TOKEN, [KEY])
        target["stream_session"] = after["stream_session"] = "b" * 64
    if fault == "retired":
        stream.retire([KEY])
        stream.want(KEY)
        stream._set_state("SUBSCRIBED", TOKEN, [KEY])
    if fault == "future":
        target["received_at"] = sample(5, 100)["received_at"]
    if fault == "wrong_identity":
        target["transport_key"] = ["OTHER", "BCBA", "T1"]
    if fault == "quantity":
        target["shares"] = "79"
    publish(stream, target)
    publish(stream, after)
    result, clocks = analyze(stream, before, capture)
    assert result == (None, "IOL_TRADE_QUOTE_MISMATCH")
    assert clocks["match_history"] == ("OVERFLOW" if fault == "overflow" else
        "UNVERIFIED" if fault in ("new_session", "retired", "future") else "NONE")
    assert stream._quote_match_capture is None
    assert stream.start_quote_match(KEY)[1] is not None


@pytest.mark.parametrize("match_count", [0, 1, 2])
def test_gateway_http_quote_uses_exact_inflight_capture_without_retry(tmp_path, tmp_path_factory, monkeypatch,
                                                               match_count):
    from urllib.parse import urlsplit
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from tests.test_rc6_iol_migration_offhost import AT as BASE, GGAL, open_fixture_iol_gateway, register
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, transport, _):
        register(client, "scanner")
        transport.now = BASE + timedelta(seconds=10)
        base = transport.now
        stream = configured_stream()
        server.trade_stream = stream

        def row(offset, price):
            at = (base + timedelta(seconds=offset)).isoformat()
            return dict(transport_key=list(KEY), stream_session=SESSION, trade_at=at,
                        received_at=at, price=str(price), shares="100")

        before, target, after = row(-1, 99), row(1, 100), row(3, 101)
        publish(stream, before)
        original_open = transport.open

        def open_quote(request, timeout):
            response = original_open(request, timeout)
            if urlsplit(request.full_url).path.endswith("/quote"):
                if match_count:
                    publish(stream, target)
                if match_count == 2:
                    publish(stream, row(2, 100))
                publish(stream, after)
                transport.now = base + timedelta(seconds=4)
            return response

        monkeypatch.setattr(transport, "open", open_quote)
        market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
        if match_count == 1:
            observation = market.observe(GGAL)
            assert observation.quote.trade_at == target["trade_at"]
            assert transport.calls.count("depth") == 1
        else:
            with pytest.raises(IOLRestError, match="IOL_TRADE_QUOTE_MISMATCH") as error:
                market.observe(GGAL)
            assert error.value.scanner_evidence["match_history"] == ("MULTIPLE" if match_count else "NONE")
            assert transport.calls.count("depth") == 0
        assert transport.calls.count("quote") == 1
        assert stream._quote_match_capture is None


def test_gateway_aborted_http_does_not_leave_a_match_capture(tmp_path, tmp_path_factory):
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from tests.test_rc6_iol_migration_offhost import AT as BASE, GGAL, open_fixture_iol_gateway, register
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, transport, _):
        register(client, "scanner")
        stream = configured_stream()
        server.trade_stream = stream
        row = sample(-1, 99)
        row["trade_at"] = row["received_at"] = (BASE-timedelta(seconds=1)).isoformat()
        publish(stream, row)
        transport.reject = "quote"
        market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
        with pytest.raises(IOLRestError):
            market.observe(GGAL)
        assert stream._quote_match_capture is None
        assert stream.start_quote_match(KEY)[1] is not None


@pytest.mark.parametrize("rotate", [False, True])
def test_pool_capture_uses_current_assignment_and_always_detaches(rotate):
    from rc6_iol_trade_stream import IOLTradeStreamPool
    pool = IOLTradeStreamPool(lambda: TOKEN, clock=lambda: AT)
    pool.sync_catalog([KEY])
    slot = pool._slot_for(KEY)
    assert slot is not None
    stream = pool._streams[slot]
    stream._set_state("SUBSCRIBED", TOKEN, [KEY])
    before, target, after = sample(-1, 99), sample(1, 100), sample(3, 101)
    publish(stream, before)
    prior, capture, started = pool.start_quote_match(KEY, clock=lambda: AT)
    assert prior == before and capture is not None and started == AT
    publish(stream, target)
    publish(stream, after)
    if rotate:
        pool.retire((KEY,))
    end, rows, status = pool.finish_quote_match(capture, received=AT+timedelta(seconds=4))
    assert stream._quote_match_capture is None
    if rotate:
        assert (end, rows, status) == (None, (), "UNVERIFIED")
    else:
        assert (end, rows, status) == ((after, ""), (target, after), "COMPLETE")


def test_post_http_print_is_not_allowed_to_displace_causal_bookend():
    stream = configured_stream()
    before, target, after, late = sample(-1, 99), sample(1, 100), sample(3, 101), sample(5, 102)
    publish(stream, before)
    prior, capture, started = stream.start_quote_match(KEY, clock=lambda: AT)
    for row in (target, after, late):
        publish(stream, row)
    result, clocks = analyze(stream, prior, capture, clock=AT+timedelta(seconds=4))
    assert result == (target, "")
    assert clocks["after_trade_at"] == after["trade_at"]


@pytest.mark.parametrize("second", ["same_marker", "distinct_day_nominals", "out_of_order", "malformed", "bad_ts", "unknown_duplicate"])
def test_authenticated_ws_capture_not_an_approximation_of_observed_trade_events(second):
    import json
    from threading import Event
    stop = Event()
    clock = [AT-timedelta(seconds=1)]
    stream = IOLTradeStream(lambda: TOKEN, clock=lambda: clock[0])
    stream.want(KEY)
    captured = []

    def event(offset, price, nominal):
        message = {"type": "T", "code": 200, "msg": {"S": KEY[0], "M": KEY[1], "T": KEY[2],
            "D": (AT+timedelta(seconds=offset)).isoformat(), "P": price, "X": 80, "TS": nominal}}
        if second == "unknown_duplicate":
            message["msg"].pop("TS")
        if second == "malformed" and offset == 2:
            message["msg"]["X"] = "unknown"
        return message

    frames = iter([
        (AT-timedelta(seconds=1), {"type": "Success", "code": 200, "msg": "Connected"}),
        (AT-timedelta(seconds=1), {"type": "Success", "code": 200, "msg": "Subscribed"}),
        (AT-timedelta(microseconds=1), event(-1, 99, 100)),
        (AT+timedelta(seconds=1), event(1, 100, 180)),
        (AT+timedelta(seconds=2), event(2 if second == "malformed" else 1, 100,
            "bad" if second == "bad_ts" else 260 if second == "distinct_day_nominals" else 180)),
        (AT+timedelta(seconds=3), event(3, 101, 260)),
        *([(AT+timedelta(seconds=3, microseconds=1), event(2, 100, 240))]
          if second == "out_of_order" else []),
    ])

    def recv(*, timeout):
        if stream._trades.get(KEY) and not captured:
            captured.extend(stream.start_quote_match(KEY, clock=lambda: AT))
        pair = next(frames, None)
        if pair is None:
            stop.set()
            raise TimeoutError
        clock[0], frame = pair
        return json.dumps(frame)

    socket = SimpleNamespace(send=lambda _: None, recv=recv)
    stream._session(socket, TOKEN, stop)
    prior, capture, started = captured
    assert started == AT
    result, clocks = analyze(stream, prior, capture)
    if second == "same_marker":
        assert result[0]["day_nominals"] == "180" and result[1] == ""
    else:
        assert result == (None, "IOL_TRADE_QUOTE_MISMATCH")
        assert clocks["match_history"] == ("MULTIPLE" if second == "distinct_day_nominals" else "UNVERIFIED")


@pytest.mark.parametrize("boundary", ["before_source_clock", "after_source_clock", "start_receive_clock",
                                     "stale_source_clock"])
def test_ambiguity_counts_matches_before_source_clock_eligibility(boundary):
    """A disqualified match is still a possible competing native event."""
    stream = configured_stream()
    before, interior, after = sample(-1, 99), sample(1, 100), sample(3, 101)
    if boundary == "before_source_clock":
        competitor = sample(-1, 100)
        competitor["received_at"] = sample(.5, 100)["received_at"]
    elif boundary == "after_source_clock":
        competitor = sample(3, 100)
        after["received_at"] = sample(3.5, 101)["received_at"]
    elif boundary == "start_receive_clock":
        competitor = sample(0, 100)
    else:
        before = sample(-240, 99)
        before["received_at"] = sample(-1, 99)["received_at"]
        competitor = sample(-180, 100)
        competitor["received_at"] = sample(.5, 100)["received_at"]
    publish(stream, before)
    prior, capture, started = stream.start_quote_match(KEY, clock=lambda: AT)
    assert prior == before and started == AT
    for row in ((interior, competitor, after) if boundary == "after_source_clock" else
                (competitor, interior, after)):
        publish(stream, row)
    result, clocks = analyze(stream, prior, capture)
    assert result == (None, "IOL_TRADE_QUOTE_MISMATCH")
    assert clocks["match_history"] == "MULTIPLE"


@pytest.mark.parametrize("boundary", ["before_source_clock", "after_source_clock"])
def test_single_boundary_match_cannot_relax_strict_source_order(boundary):
    stream = configured_stream()
    before, after = sample(-1, 99), sample(3, 101)
    if boundary == "before_source_clock":
        target = sample(-1, 100)
        target["received_at"] = sample(.5, 100)["received_at"]
    else:
        target = sample(3, 100)
        after["received_at"] = sample(3.5, 101)["received_at"]
    publish(stream, before)
    prior, capture, started = stream.start_quote_match(KEY, clock=lambda: AT)
    publish(stream, target)
    publish(stream, after)
    result, clocks = analyze(stream, prior, capture)
    assert result == (None, "IOL_TRADE_QUOTE_MISMATCH")
    assert clocks["match_history"] == "UNVERIFIED"


@pytest.mark.parametrize("boundary", ["before", "after"])
def test_gateway_http_ambiguous_boundary_print_never_reaches_depth(tmp_path, tmp_path_factory, monkeypatch, boundary):
    from urllib.parse import urlsplit
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from tests.test_rc6_iol_migration_offhost import AT as BASE, GGAL, open_fixture_iol_gateway, register
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, transport, _):
        register(client, "scanner")
        transport.now = BASE + timedelta(seconds=29)
        base = transport.now
        stream = configured_stream()
        server.trade_stream = stream

        def row(offset, receive_offset, price, nominal):
            return dict(transport_key=list(KEY), stream_session=SESSION,
                        trade_at=(base + timedelta(seconds=offset)).isoformat(),
                        received_at=(base + timedelta(seconds=receive_offset)).isoformat(),
                        price=str(price), shares="100", day_nominals=str(nominal))

        publish(stream, row(-1, -1, 99, 100))
        original_open = transport.open

        def open_quote(request, timeout):
            response = original_open(request, timeout)
            if urlsplit(request.full_url).path.endswith("/quote"):
                if boundary == "before":
                    publish(stream, row(-1, .5, 100, 200))
                publish(stream, row(1, 1, 100, 300))
                if boundary == "after":
                    publish(stream, row(3, 3, 100, 400))
                publish(stream, row(3, 3.5, 101, 500))
                transport.now = base + timedelta(seconds=4)
            return response

        monkeypatch.setattr(transport, "open", open_quote)
        market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
        with pytest.raises(IOLRestError, match="IOL_TRADE_QUOTE_MISMATCH") as error:
            market.observe(GGAL)
        assert error.value.scanner_evidence["match_history"] == "MULTIPLE"
        assert transport.calls.count("quote") == 1
        assert transport.calls.count("depth") == 0
        assert stream._quote_match_capture is None
