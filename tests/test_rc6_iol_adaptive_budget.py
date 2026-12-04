"""The live IOL owner's single REST session regulates genuine reads and preserves EXIT."""
from datetime import datetime, timezone
from email.utils import format_datetime
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

import iol_rest_readonly_rc6 as rest
from iol_shadow_collector_rc6 import CircuitOpenError, CollectionPolicy, RateGovernor
from scripts.porota_rootless_host import Hold, validate_iol_rate_receipt


class Wire:
    def __init__(self):
        self.tick = 0.0
        self.latency = 0.15
        self.status = 200
        self.body = b'{"data":{"source":"fixture"}}'
        self.retry_after = "17"
        self.starts = []

    def advance(self, delay):
        self.tick += delay

    def open(self, request, *, timeout):
        self.starts.append(self.tick)
        self.advance(self.latency)
        if self.status == 0:
            raise TimeoutError
        if self.status != 200:
            raise HTTPError(request.full_url, self.status, "fixture", {"Retry-After": self.retry_after}, BytesIO())
        response = BytesIO(self.body)
        response.status = self.status
        return response


def owner(tmp_path, monkeypatch, *, adaptive=True):
    wire = Wire()
    governor = RateGovernor(CollectionPolicy(max_calls_per_minute=120, min_interval_seconds=0.5),
                            adaptive=adaptive, clock=lambda: wire.tick, sleep=wire.advance,
                            max_wait_seconds=1)
    monkeypatch.setattr(rest, "time", SimpleNamespace(monotonic=lambda: wire.tick))
    epoch = datetime(2026, 12, 4, 16, tzinfo=timezone.utc).timestamp()
    client = rest.IOLRestReadOnly(tmp_path, opener=wire, clock=lambda: epoch + wire.tick, governor=governor)
    return client, wire


def quote(client):
    return client._request("/broker/market-data/GGAL/quote", token="local-transport-test-token")


def run_for(seconds, client, wire):
    deadline = wire.tick + seconds
    while wire.tick < deadline:
        try:
            quote(client)
        except CircuitOpenError:
            wire.advance(0.02)
        except rest.IOLRestError:
            pass


def test_actual_paced_reads_cross_seed_then_protect_exit_and_follow_service_latency(tmp_path, monkeypatch):
    client, wire = owner(tmp_path, monkeypatch)
    client.wire_reserve = 9
    run_for(130, client, wire)
    budget = client.governor.snapshot(reserved_exit=8, reserved_auth=1)
    assert budget["rate_mode"] == "AUTO" and budget["initial_calls_per_minute"] == 120
    assert budget["capacity_per_minute"] > 120 and budget["rate_changes_total"] > 0
    assert budget["last_rate_window"]["paced_successful_reads"] > 0
    assert sum(wire.tick - start < 60 for start in wire.starts) == budget["used_last_minute"] > 120
    assert budget["used_last_minute"] <= budget["capacity_per_minute"] - 9
    client.wire_reserve = 1
    quote(client)  # EXIT may consume its reserved room.
    wire.latency = 0.9
    run_for(140, client, wire)
    slower = client.governor.snapshot()
    assert slower["capacity_per_minute"] <= 67 and slower["rate_reason"] == "MEASURED_SERVICE_LATENCY"


@pytest.mark.parametrize("response,body", [(404, b''), (401, b''), (200, b'{"error":"invalid"}')])
def test_unusable_or_unauthenticated_responses_do_not_increase_rate(tmp_path, monkeypatch, response, body):
    client, wire = owner(tmp_path, monkeypatch)
    wire.status, wire.body = response, body
    run_for(132, client, wire)
    assert client.governor.capacity_per_minute == 120
    assert len(wire.starts) == client.governor.calls_total > 120


def test_throttle_dates_and_transport_errors_hold_one_global_budget(tmp_path, monkeypatch):
    client, wire = owner(tmp_path, monkeypatch)
    quote(client)
    before = len(wire.starts)
    wire.status = 429
    retry = datetime.fromtimestamp(client.clock() + 33, timezone.utc)
    wire.retry_after = format_datetime(retry, usegmt=True)
    with pytest.raises(rest.IOLRestError) as exc:
        quote(client)
    assert 31 <= exc.value.retry_after <= 33
    assert client.governor.capacity_per_minute == 60
    assert client.governor.snapshot(reserved_exit=4, reserved_auth=1)["available_non_exit"] == 0
    with pytest.raises(CircuitOpenError):
        quote(client)
    assert len(wire.starts) == before + 1
    wire.advance(client.governor.snapshot()["cooldown_seconds"] + 61)
    wire.status = 0
    with pytest.raises(rest.IOLRestError):
        quote(client)
    assert client.governor.capacity_per_minute == 30


def test_explicit_rate_stays_fixed_and_idle_feedback_does_not_probe(tmp_path, monkeypatch):
    fixed, wire = owner(tmp_path, monkeypatch, adaptive=False)
    run_for(127, fixed, wire)
    assert fixed.governor.capacity_per_minute == 120
    initial_calls = len(wire.starts)
    wire.advance(3600)
    assert fixed.governor.snapshot()["used_last_minute"] == 0 and len(wire.starts) == initial_calls
    fresh = RateGovernor(CollectionPolicy(), clock=lambda: wire.tick, adaptive=True)
    for _ in range(200):
        wire.advance(0.25)
        fresh.snapshot()
    assert fresh.calls_total == 0 and fresh.capacity_per_minute == 40


def test_physical_receipt_distinguishes_auto_effective_seed_and_explicit_legacy():
    auto = {"iol_read_rate_mode": "AUTO", "iol_reads_per_minute": None}
    receipt = {"rate_mode": "AUTO", "reads_per_minute": 170, "initial_reads_per_minute": 120}
    validate_iol_rate_receipt(auto, receipt)
    with pytest.raises(Hold):
        validate_iol_rate_receipt(auto, {**receipt, "rate_mode": "FIXED"})
    with pytest.raises(Hold):
        validate_iol_rate_receipt(auto, {**receipt, "reads_per_minute": True})
    fixed = {"iol_read_rate_mode": "FIXED", "iol_reads_per_minute": 75}
    validate_iol_rate_receipt(fixed, {"rate_mode": "FIXED", "reads_per_minute": 75, "initial_reads_per_minute": 75})
    with pytest.raises(Hold):
        validate_iol_rate_receipt(fixed, receipt)
    validate_iol_rate_receipt({"iol_reads_per_minute": 120}, {"reads_per_minute": 120})


def test_authenticated_ws_demand_funds_first_scanner_slot_without_competing_with_exits(tmp_path, tmp_path_factory):
    from datetime import timedelta
    from rc6_iol_market_gateway import ROLE_ENDPOINTS
    from rc6_iol_market_data import iol_trade_stream_key
    from tests.test_rc6_iol_migration_offhost import GGAL, open_fixture_iol_gateway, register

    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=25) as (gateway, client, transport, advance):
        rest_client = gateway._rest
        configured = rest_client.governor
        rest_client.governor = RateGovernor(configured.policy, clock=configured.clock, sleep=advance,
                                            max_wait_seconds=1, adaptive=True)
        register(client, "scanner")
        register(client, "exit_reader")
        other = ("BMA", *GGAL[1:])
        gateway.refresh_scope({"scanner": (GGAL, other), "exit_reader": (GGAL,)}, opened=(GGAL,))
        rest_client.authenticate()

        def trades():
            native = iol_trade_stream_key(other)
            return [(native, {"transport_key": list(native), "trade_at": transport.now.isoformat(),
                              "received_at": transport.now.isoformat(), "scalping_span": True})]

        gateway.trade_stream = SimpleNamespace(state="SUBSCRIBED", recent_trades=trades)
        start = client.owner_status()
        assert start["wire_budget"]["capacity_per_minute"] - start["planned_exit_calls_per_minute"] == 1
        advance(3)
        for _ in range(15):
            client.market_read("depth", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
            before = len(transport.calls)
            for _ in range(4):
                assert client.recent_trades(limit=1)[0]["identity"] == list(other)
            assert len(transport.calls) == before
            advance(5)
            transport.now += timedelta(seconds=5)
        status = client.owner_status()
        budget = status["wire_budget"]
        assert status["planned_exit_calls_per_minute"] == start["planned_exit_calls_per_minute"] == 24
        assert budget["rate_reason"] == "PENDING_WS_CONFIRMATIONS"
        last = budget["last_rate_window"]
        assert last["paced_successful_reads"] == 0
        assert last["unfunded_ws_read_demand"] == len(ROLE_ENDPOINTS["scanner"])
        assert budget["capacity_per_minute"] - status["planned_exit_calls_per_minute"] - budget["reserved_auth"] >= 3
        assert status["wire_usage"]["http_results"]["exit_reader/depth/200"] > 0


def test_single_read_per_minute_recovers_on_real_demand_and_restarts_measurement_after_idle(tmp_path, monkeypatch):
    client, wire = owner(tmp_path, monkeypatch)
    client.governor = RateGovernor(CollectionPolicy(max_calls_per_minute=1, min_interval_seconds=60),
                                  clock=lambda: wire.tick, sleep=wire.advance, max_wait_seconds=1, adaptive=True)
    for _ in range(2):
        client.governor.note_unfunded_reads(3)
        quote(client)
        wire.advance(60.2)
    recovered = client.governor.snapshot()
    assert recovered["capacity_per_minute"] == 3
    assert recovered["last_rate_window"]["successful_reads"] == 2
    wire.advance(3600)
    client.governor.note_unfunded_reads(3)
    quote(client)
    assert client.governor.capacity_per_minute == 3 and len(wire.starts) == 3
