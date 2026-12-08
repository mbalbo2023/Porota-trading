"""Native IOL PAPER lifecycle with explicit, unprofessed intraday assumptions.

Synthetic market responses and isolated ledgers; no live readiness/issuer/OOS
claim. The positive path uses the real scanner receipt and signed EXIT writer.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
from types import SimpleNamespace
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from be_paper_engine import PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from bs_instrument_contracts import InstrumentContract
from bv_paper_runtime import _collect_iol_exit_round
from rc6_fixed_income_event_ledger import snapshot_at
from rc6_fixed_income_iol_evidence import iol_reviewed_policy
from rc6_fixed_income_paper_model import SCHEMA, AUTHORITY, policy_digest
from rc6_fixed_income_sale_authority import deployed_exit_signing_model, sale_release_anchor
from rc6_fixed_income_sale_witness import ExitReaderSaleWitness
from rc6_iol_market_gateway import IOLGatewayMarketReader
import rc6_iol_market_gateway as gateway
import rc6_paper_causal_decision_receipt as causal
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register
from tests.test_rc6_letter_shadow_dispatch import letter_record


AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)


@pytest.fixture
def model_env(tmp_path, monkeypatch):
    for key in ("POROTA_FI_EVIDENCE_MANIFEST_SHA256", "POROTA_FI_IOL_MARKET_POLICY_SHA256",
                "POROTA_FI_MARKET_SALE_POLICY_SHA256"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_BUILD_SHA": "a" * 40,
                       "POROTA_CANDIDATE_TREE_SHA": "b" * 40, "DASHBOARD_OPERATION_MODE": "PRODUCTION_PAPER",
                       "EXECUTION_MODE": "SIMULATION", "REAL_ORDER_CAPABILITY": "BLOCKED",
                       "ALLOW_REAL_ORDERS": "false", "POROTA_IOL_SHADOW_ROOT": str(tmp_path / "reference"),
                       "PAPER_SECTOR_CONCENTRATION_POLICY": "OBSERVATION_ONLY"}.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "reference"
    root.mkdir()
    (root / "iol_family_reference_latest.json").write_text(json.dumps({"source": "IOL_REST",
                                                                    "records": [letter_record()]}))
    return sale_release_anchor("a" * 40, "b" * 40)


def contract(symbol, family):
    return InstrumentContract(symbol, family, "ARS", "BYMA", "A-24HS", Decimal(".01"),
                              Decimal(1), "PPI_CATALOG:SYNTHETIC_EXACT_NOMINAL",
                              minimum_quantity=Decimal(1))


def current_quote(server, client, transport, spec, at):
    transport.now = at
    register(client, "scanner")
    trade = {"trade_at": (at - timedelta(seconds=2)).isoformat(),
             "received_at": (at - timedelta(seconds=1)).isoformat(),
             "price": str(transport.price), "shares": "100"}
    server.trade_stream = SimpleNamespace(state="SUBSCRIBED", want=lambda key: None,
                                         observation=lambda key: (trade, ""))
    reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
    return reader.observe(spec.key, contract=spec, priority="HOT").quote


@pytest.mark.parametrize("family,symbol,price", [
    ("BONOS", "AL30", 84000), ("OBLIGACIONES", "YMCJO", 163000), ("LETRAS", "S29E7", 99),
])
def test_native_model_opens_restarts_and_sells_only_signed_later_book(
        tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price):
    spec = contract(symbol, family)
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    store = PaperStore(str(tmp_path / "paper.sqlite"))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = price
        q = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(store, initial_cash="10000000", risk_pct=".01",
                             economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        store.add_quote(q)
        broker.on_quote(q)
        positions = store.open_positions()
        with store.connect() as connection:
            last = connection.execute("SELECT reason,features_json FROM paper_decisions ORDER BY id DESC LIMIT 1").fetchone()
        assert len(positions) == 1, (last[0], json.loads(last[1]))
        position = positions[0]
        features = json.loads(position["features_json"])
        assert features["paper_model"] == SCHEMA
        assert features["fixed_income_runtime_evidence"]["oos_edge_verified"] is False
        assert features["fixed_income_runtime_evidence"]["issuer_terms_verified"] is False
        assert features["economics"]["full_principal_risk"]
        assert features["economics"]["scenario_is_forecast"] is False
        assert Decimal(position["quantity"]) == 10
        assert iol_reviewed_policy(store, spec.key, spec, AT)[0]["economic_policy_authority"] == AUTHORITY

        # The normal source-independent EXIT actor must still observe ACK and
        # the first subsequent native book, including after a broker restart.
        restarted = PaperBroker(PaperStore(store.path), initial_cash="10000000", risk_pct=".01",
                                economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        register(client, "exit_reader")
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
        monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _: server.socket_path)
        witness = ExitReaderSaleWitness(store, exit_signer=signer)
        supervisor = PositionExitSupervisor(restarted, clock_fn=lambda: http.now.isoformat())
        http.now = AT + timedelta(minutes=35)
        monkeypatch.setattr(causal, "_now", lambda: http.now.isoformat())

        def collect():
            return _collect_iol_exit_round(reader, store, PaperSessionPolicy(), http.now.isoformat(),
                Event(), beat=lambda: None, deadline_seconds=120, sale_witness=witness)[0]

        assert collect() == "READY"
        pending = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
        assert pending.reason == "FI_NATIVE_SIGNED_BOOK2_PENDING", pending
        assert store.open_positions()
        http.now += timedelta(milliseconds=10)
        witness.acknowledge(position["paper_id"])
        http.now += timedelta(seconds=2)
        http.price = price * 1.01
        assert collect() == "READY"
        closed = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
        assert closed.state == "CLOSED", closed
        with store.connect() as connection:
            view = snapshot_at(connection, position["paper_id"], http.now)
            assert view.residual_nominal == 0
            assert [row[0] for row in connection.execute("SELECT side FROM paper_fills ORDER BY id")] == [
                "BUY_SIMULATED", "SELL_SIMULATED"]
            assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM paper_fi_native_sales").fetchone()[0] == 1
        assert not store.open_positions()


def test_versioned_model_starts_exit_signer_without_private_policy_file(model_env):
    model = deployed_exit_signing_model()
    assert model["release"] == model_env
    assert model["policy"] == policy_digest()
    assert model["quantity_model"] == "VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS"


def test_recorded_buy_cannot_extend_model_horizon_before_cash_commit(
        tmp_path, tmp_path_factory, monkeypatch, model_env):
    spec = contract("AL30", "BONOS")
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        store = PaperStore(str(tmp_path / "changed-plan.sqlite"))
        broker = PaperBroker(store, initial_cash="10000000", clock_fn=lambda: AT.isoformat())
        store.add_quote(q)
        action, score, reason, features = broker.decide(q)
        assert action == "BUY", reason
        plan = features["fixed_income_exit_plan"]
        plan.update(max_hold_minutes=60, exit_at=(AT + timedelta(hours=1)).isoformat())
        strategy = features["strategy"]
        key = f"{strategy}:{q.symbol}:{q.asset_class}:{q.settlement}:{q.currency}:{q.market}:{q.observed_at[:16]}:BUY"
        features["native_decision_key"] = key
        assert store.record_decision(key, q, action, score, reason, features)
        opened, reason, _ = broker.admit_paper_candidate(q, score, features)
        assert not opened and reason == "PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED"
        assert not store.open_positions()
        with store.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["wrong_scale", "stale", "missing_trade", "unknown_terms"])
def test_missing_real_inputs_still_hold_without_new_private_pin(
        tmp_path, tmp_path_factory, monkeypatch, model_env, kind):
    spec = contract("AL30" if kind != "unknown_terms" else "NOFLOW", "BONOS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        if kind == "wrong_scale":
            q = replace(q, contract=replace(spec, cash_multiplier=Decimal(1)))
        elif kind == "stale":
            q = replace(q, book_at=(AT - timedelta(minutes=10)).isoformat())
        elif kind == "missing_trade":
            q = replace(q, iol_trade_evidence=None)
        broker = PaperBroker(PaperStore(str(tmp_path / "rejected.sqlite")), initial_cash="10000000",
                             clock_fn=lambda: AT.isoformat())
        result = broker._decide_fixed_income(q, AT.isoformat())
        assert result[0] == "HOLD"
        assert "RELEASE_PIN_MISSING" not in result[2]
        assert not broker.store.open_positions()
