"""Off-host replay through the real owner, wire governor and EXIT contract."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_fixed_income_iol_evidence import iol_quote_book_fields
from rc6_iol_market_gateway import IOLGatewayMarketReader, exit_wire_demand
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register
from tests import test_rc6_native_fixed_income_paper_model as native


model_env = native.model_env


@pytest.fixture(params=[("AO27", "BONOS"), ("YM34O", "OBLIGACIONES"), ("TEST", "LETRAS")])
def held(request):
    return native.contract(*request.param)


@pytest.fixture
def gateway(tmp_path, tmp_path_factory, held):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, held.key, rate=120) as (server, client, http, tick):
        server.refresh_scope(server.allowed, opened=[held.key])
        register(client, "exit_reader")
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)

        def read(spec=held, seconds=5):
            tick(seconds)
            http.now += timedelta(seconds=seconds)
            return reader.observe(spec.key, contract=spec, priority="EXIT_CRITICAL", exit_only=True)

        yield server, client, http, tick, read


def test_held_fi_only_reuses_metadata_and_reserves_full_cold_round(gateway, held):
    server, client, http, tick, read = gateway
    original = read()
    first = original.quote.iol_native_rest_book
    for i in range(1, 4):
        http.price += 1
        observed = read()
        asset, depth = observed.reads
        assert asset["asset_reused"] and asset["wire_calls"] == 0
        assert not depth["asset_reused"] and depth["wire_calls"] == 1
        assert asset["received_at"] == original.reads[0]["received_at"]
        book = observed.quote.iol_native_rest_book
        assert book["asset_received_at_utc"] == first["asset_received_at_utc"]
        assert book["raw_depth_sha256"] != first["raw_depth_sha256"]
        assert book["received_at_utc"] == http.now.isoformat()
        assert book["receive_monotonic_ns"] > first["receive_monotonic_ns"]
        assert iol_quote_book_fields(observed.quote, held.key, consumer="exit_reader")["bid"] == (
            original.quote.bid + i)
        assert client.owner_status()["exit_wire_plan"]["protected_calls"] == exit_wire_demand(1)
    assert http.calls == ["token", held.symbol] + ["depth"] * 4
    assert client.owner_status()["wire_usage"]["exit_asset_reuses_total"] == 3
    assert not read().reads[0]["asset_reused"]  # TTL never slides
    assert http.calls[-2:] == [held.symbol, "depth"]


@pytest.mark.parametrize("invalidate", ["scope", "open", "renewal", "monotonic", "wall", "reversal", "reader"])
def test_exit_metadata_is_never_a_fallback(gateway, held, invalidate):
    server, client, http, tick, read = gateway
    read()
    if invalidate == "scope":
        server.note_scope_refresh_failed()
        server.refresh_scope(server.allowed, opened=[held.key])
    if invalidate == "open":
        server.refresh_scope(server.allowed, opened=[])
    if invalidate == "renewal":
        server._rest.active["renew_at"] -= 1
    if invalidate == "monotonic":
        tick(21)
    if invalidate == "wall":
        http.now += timedelta(seconds=21)
    if invalidate == "reversal":
        http.now -= timedelta(seconds=10)
    if invalidate == "reader":
        other = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        observed = other.observe(held.key, contract=held, priority="EXIT_CRITICAL", exit_only=True)
    else:
        observed = read()
    assert not observed.reads[0]["asset_reused"]
    assert http.calls.count(held.symbol) == 2


def test_depth_failure_and_changed_contract_force_fresh_asset(gateway, held):
    server, client, http, tick, read = gateway
    http.overrides[held.symbol] = {"units_per_lot": 100}
    read()
    http.overrides["depth"] = {"bids": []}
    with pytest.raises(IOLRestError):
        read()
    assert http.calls.count(held.symbol) == 1
    del http.overrides["depth"]
    assert not read().reads[0]["asset_reused"]
    with pytest.raises(ValueError, match="FI_SHADOW_LOT_MISMATCH"):
        read(replace(held, cash_multiplier=Decimal("1")))
    assert http.calls.count(held.symbol) == 3
    assert not read().reads[0]["asset_reused"]
    http.overrides[held.symbol] = {"currency": "USD"}
    with pytest.raises(IOLRestError, match="IOL_ASSET_CURRENCY_UNVERIFIED"):
        read(seconds=21)
    assert http.calls[-1] == held.symbol


@pytest.mark.parametrize("fault", ["bearer", "renewal", "scope", "elapsed", "circuit"])
def test_exit_metadata_invalidated_while_depth_in_flight(gateway, held, fault, monkeypatch):
    server, client, http, tick, read = gateway
    read()
    original = http.open
    token = server._rest.active["access_token"]

    def change(*args, **kwargs):
        response = original(*args, **kwargs)
        assert http.calls[-1] == "depth"
        if fault == "bearer":
            server._rest.active["access_token"] = "NEW_OFFHOST_TOKEN"
        if fault == "renewal":
            server._rest.active["renew_at"] -= 1
        if fault == "scope":
            server.note_scope_refresh_failed()
        if fault == "elapsed":
            tick(16)
        if fault == "circuit":
            server._rest.governor.trip(1)
        return response

    monkeypatch.setattr(http, "open", change)
    # Retiring scope receipts purges reused FI metadata immediately. Scope
    # invalidation therefore fails at the missing-capture guard rather than
    # retaining that payload until the later expiry guard.
    reason = ("IOL_FI_BOOK_ASSET_CAPTURE_MISSING" if fault == "scope"
              else "IOL_FI_EXIT_ASSET_EXPIRED")
    with pytest.raises(IOLRestError, match=f"^{reason}$"):
        read()
    assert len(server._fi_exit_books) == 1
    if fault == "scope":
        assert "exit_reader" not in server._fi_assets
        assert not server._fi_exit_assets
    monkeypatch.setattr(http, "open", original)
    server._rest.active["access_token"] = token
    server.refresh_scope(server.allowed, opened=[held.key])
    assert not read().reads[0]["asset_reused"]


def test_scanner_and_unheld_positions_always_read_fi_metadata(gateway, held):
    server, client, http, tick, read = gateway
    read()
    register(client, "scanner")
    for _ in range(2):
        client.market_read("asset", held.key, consumer="scanner", priority="HOT")
    assert read().reads[0]["asset_reused"]
    assert http.calls.count(held.symbol) == 3
    server.refresh_scope(server.allowed, opened=[])
    assert not read().reads[0]["asset_reused"]
    assert not read().reads[0]["asset_reused"]
    assert http.calls.count(held.symbol) == 5


@pytest.mark.parametrize("variant", [{"currency": "USD"}, {"settlement": "INMEDIATA"}])
def test_other_monetary_variants_are_not_cached(tmp_path, tmp_path_factory, variant):
    spec = replace(native.contract("AO27", "BONOS"), **variant)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, tick):
        server.refresh_scope(server.allowed, opened=[spec.key])
        register(client, "exit_reader")
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        for _ in range(2):
            tick(5)
            http.now += timedelta(seconds=5)
            observed = reader.observe(spec.key, contract=spec, priority="EXIT_CRITICAL", exit_only=True)
            assert not observed.reads[0]["asset_reused"]
        assert http.calls.count(spec.symbol) == 2


def test_two_bonds_and_one_obligation_retain_six_call_reserve_per_round(tmp_path, tmp_path_factory):
    specs = [native.contract("AO27", "BONOS"), native.contract("AO28", "BONOS"), native.contract("YM34O", "OBLIGACIONES")]
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, specs[0].key, rate=120) as (server, client, http, tick):
        server.refresh_scope(server.allowed, opened=[spec.key for spec in specs])
        register(client, "exit_reader")
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        for turn in range(2):
            tick(5)
            http.now += timedelta(seconds=5)
            before = http.calls.count("depth")
            for spec in specs:
                http.symbol, http.family = spec.key[:2]
                result = reader.observe(spec.key, contract=spec, priority="EXIT_CRITICAL", exit_only=True)
                # The first wire receipt includes the initial OAuth grant.
                calls = 0 if turn else 1 + int(spec == specs[0])
                assert [row["wire_calls"] for row in result.reads] == [calls, 1]
                assert result.quote.iol_native_rest_book["identity"] == list(spec.key)
            assert http.calls.count("depth") - before == 3
            plan = client.owner_status()["exit_wire_plan"]
            assert plan["uncached_calls"] == plan["protected_calls"] == 72
        assert http.calls == ["token", "AO27", "depth", "AO28", "depth", "YM34O", "depth"] + ["depth"] * 3


def test_slow_exit_stays_degraded_and_signed_sale_requires_a_new_depth(
        tmp_path, tmp_path_factory, model_env, monkeypatch):
    """Keep the actual deadline, ledger receipt and post-ACK sale proof intact."""
    import json
    from threading import Event
    from types import SimpleNamespace

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    import bv_paper_runtime as runtime
    import rc6_iol_market_gateway as owner
    import rc6_paper_causal_decision_receipt as causal
    from be_paper_engine import PaperBroker, PaperStore
    from bm_exit_supervisor import PositionExitSupervisor
    from bq_exit_policy import PaperSessionPolicy
    from rc6_fixed_income_sale_witness import ExitReaderSaleWitness

    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    store = PaperStore(str(tmp_path / "paper.sqlite"))
    spec = native.contract("AL30", "BONOS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, tick):
        http.price = 84000
        q = native.current_quote(server, client, http, spec, native.AT)
        broker = PaperBroker(store, initial_cash="10000000", risk_pct=".01",
                             economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        store.add_quote(q)
        broker.on_quote(q)
        position, = store.open_positions()
        server.refresh_scope(server.allowed, opened=[spec.key])
        register(client, "exit_reader")
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        monkeypatch.setattr(owner, "IOLGatewayClient", type(client))
        monkeypatch.setattr(owner, "iol_gateway_socket_path", lambda _: server.socket_path)
        witness = ExitReaderSaleWitness(store, exit_signer=signer)
        supervisor = PositionExitSupervisor(broker, clock_fn=lambda: http.now.isoformat())
        http.now = native.AT + timedelta(minutes=35)
        monkeypatch.setattr(causal, "_now", lambda: http.now.isoformat())

        # Inject only the traversal clock. The owner and provider contract,
        # receipt timestamps, signed witnesses and store are all exercised.
        elapsed = [0.0]
        original = http.open

        def timed(*args, **kwargs):
            response = original(*args, **kwargs)
            elapsed[0] += {spec.symbol: 3.0, "depth": 2.131734, "token": 0.0}[http.calls[-1]]
            return response

        monkeypatch.setattr(http, "open", timed)
        monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))

        def collect():
            return runtime._collect_iol_exit_round(reader, store, PaperSessionPolicy(), http.now.isoformat(),
                Event(), beat=lambda: None, deadline_seconds=5, sale_witness=witness)

        state, detail, _ = collect()
        assert state == "DEGRADED" and "round_seconds=5.131734" in detail
        assert "verified_books=1; budget_round=NO_VERIFICADO" in detail
        http.now += timedelta(seconds=5)
        tick(5)
        state, detail, _ = collect()
        assert state == "READY" and "round_seconds=2.131734" in detail
        pending = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
        assert pending.reason == "FI_NATIVE_SIGNED_BOOK2_PENDING"
        http.now += timedelta(milliseconds=10)
        witness.acknowledge(position["paper_id"])
        http.now += timedelta(seconds=2)
        http.price *= 1.01
        assert collect()[0] == "READY"
        assert supervisor.supervise(position, store.latest_quote(position), http.now.isoformat()).state == "CLOSED"
        with store.connect() as db:
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT detail FROM paper_events WHERE event_type='IOL_EXIT_BOOK_PERSISTED' ORDER BY id")]
            assert [e["reads"][0]["asset_reused"] for e in events] == [False, True, True]
            assert len({e["reads"][0]["received_at"] for e in events}) == 1
            assert len({e["reads"][1]["received_at"] for e in events}) == 3
            assert [e["reads"][1]["wire_calls"] for e in events] == [1, 1, 1]
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM paper_fi_native_sales").fetchone()[0] == 1
