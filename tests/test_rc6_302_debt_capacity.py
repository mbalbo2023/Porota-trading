"""Counterfactual nominal sizing. Original PAPER receipt and veto stay intact."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from rc6_performance.costs import paper_cost_contract
from rc6_debt_capacity_facts import CAPTURE_KEY, SCHEMA
import rc6_paper_causal_decision_receipt as causal
from tests.test_rc6_fixed_income_runtime import letter_broker
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway
from tests.test_rc6_native_fixed_income_paper_model import AT, contract, current_quote, model_env


def rejected(broker, quote):
    broker.store.add_quote(quote)
    broker.on_quote(quote)
    with broker.store.connect() as db:
        row, = db.execute("""SELECT g.final_result,g.reason,g.detail_json,s.payload_json
                            FROM trade_gate_evaluations g JOIN decision_evidence_snapshots s
                            USING (decision_key)""")
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    assert not broker.store.open_positions() and row[0] == "BLOCKED"
    detail = json.loads(row[2])
    assert detail["size_diagnostics"] == json.loads(row[3])["inputs_used"]["size_diagnostics"]
    return row[1], detail


@pytest.mark.parametrize("risk", ["0.001", "0.0005"])
def test_model_bond_rejected_lot_keeps_signed_factual_decision(
        tmp_path, tmp_path_factory, monkeypatch, model_env, risk):
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    spec = contract("AL30", "BONOS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(PaperStore(str(tmp_path / "paper.sqlite")), initial_cash="1000000",
                             risk_pct=risk, economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        import builtins
        original = builtins.__import__
        def guard(name, *args, **kwargs):
            if name.startswith("rc6_shadow_runtime"):
                pytest.fail("PAPER performed retired counterfactual")
            return original(name,*args,**kwargs)
        monkeypatch.setattr(builtins,"__import__",guard)
        reason, detail = rejected(broker,q)
        with broker.store.connect() as db:
            key, digest = db.execute("SELECT decision_key,payload_sha256 FROM paper_fi_capacity_capture").fetchone()
            assert db.execute("SELECT payload_sha256 FROM decision_evidence_snapshots WHERE decision_key=?",(key,)).fetchone()[0] == digest
            with pytest.raises(__import__("sqlite3").IntegrityError,match="IMMUTABLE_FI_CAPACITY_CAPTURE"):
                db.execute("DELETE FROM paper_fi_capacity_capture")
    assert reason == "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY"
    assert detail["fixed_income_exit_plan"]["quantity_vn"] == detail["model_entry"]["detail"]["quantity_vn"] == "10"
    marker = detail["size_diagnostics"][CAPTURE_KEY]
    assert not marker["entry_authority"] and marker["mode"] == "PAPER_FACTUAL_CAPTURE"
    assert marker["schema"] == SCHEMA
    assert marker["evaluation_policy"] == "POSTCLOSE_COUNTERFACTUAL_ONLY"
    assert marker["state"] == "NO_VERIFICADO" and marker["quantity_vn"] is None


def test_fixed_redemption_review_is_never_an_intraday_counterfactual(tmp_path, monkeypatch):
    quote, _, broker = letter_broker(tmp_path, monkeypatch, risk_pct="0.00005")
    reason, detail = rejected(broker, quote)
    assert reason == "FI_NATIVE_MATURITY_REVIEWED_LOT_EXCEEDS_CAPACITY"
    assert CAPTURE_KEY not in detail["size_diagnostics"]








def test_letter_intraday_exit_cannot_latch_stop_from_wrong_nominal_contract(
        tmp_path, tmp_path_factory, monkeypatch, model_env):
    from bm_exit_supervisor import PositionExitSupervisor

    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    spec = contract("S29E7", "LETRAS")
    store = PaperStore(str(tmp_path / "letter.sqlite"))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 99
        q = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(store, initial_cash="10000000", risk_pct=".01",
                             economics_mode="BINDING", clock_fn=lambda: AT.isoformat())
        store.add_quote(q)
        broker.on_quote(q)
        position, = store.open_positions()
        later = AT + timedelta(seconds=5)
        q = current_quote(server, client, http, spec, later)
        supervisor = PositionExitSupervisor(broker, clock_fn=lambda: later.isoformat())
        wrong = replace(q, bid=Decimal("1"), contract=replace(spec, cash_multiplier=Decimal("1")))
        verdict = supervisor.supervise(position, wrong, later.isoformat())
        assert verdict.state == "WATCH_FI_NATIVE_EVIDENCE" and not verdict.cause
        assert verdict.reason == "FI_IOL_HELD_NOMINAL_CONTRACT_MISMATCH"
        assert supervisor.supervise(position, q, later.isoformat()).state == "OPEN"
    with store.connect() as db:
        assert db.execute("SELECT cause FROM paper_exit_intents").fetchone()[0] is None
        assert db.execute("SELECT count(*) FROM paper_exit_triggers").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0











POLICY = "PRE_REVIEW_FULL_PRINCIPAL_V1"


@pytest.mark.parametrize("family,symbol,price,expected", [
    ("BONOS", "AL30", 84000, 2), ("OBLIGACIONES", "YMCJO", 163000, 1), ("LETRAS", "S29E7", 99, 10),
])
def test_pre_review_sizes_before_exit_review_and_binds_causal_receipt(
        tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price, expected):
    import rc6_fixed_income_paper_model as model
    original = model.policy_digest()
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", POLICY)
    assert model.policy_digest() != original
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    spec = contract(symbol, family)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = price
        q = current_quote(server, client, http, spec, AT)
        store = PaperStore(str(tmp_path / "policy.sqlite"))
        broker = PaperBroker(store, initial_cash="1000000", risk_pct=".002", economics_mode="BINDING",
                             clock_fn=lambda: AT.isoformat())
        calls, original_review = [], broker.fixed_income_native_exit_authorized

        def review(q, plan, at, **kwargs):
            calls.append(plan["quantity_vn"])
            return original_review(q, plan, at, **kwargs)

        monkeypatch.setattr(broker, "fixed_income_native_exit_authorized", review)
        store.add_quote(q)
        broker.on_quote(q)
        position, = store.open_positions()
        assert Decimal(position["quantity"]) == expected
        assert calls and set(calls) == {str(expected)}
        features = json.loads(position["features_json"])
        proposal = features["fixed_income_runtime_evidence"]["quantity_proposal"]
        case = features["model_entry"]
        assert case["detail"]["quantity_proposal"] == proposal and proposal["policy"] == POLICY
        assert proposal["quantity_vn"] == features["fixed_income_exit_plan"]["quantity_vn"] == str(expected)
        assert proposal["account_capacity_granted"] is False
        assert Decimal(proposal["principal_at_risk"]) == (
            Decimal(position["entry_price"]) * spec.cash_multiplier * expected + Decimal(position["entry_cost"]))
        assert Decimal(proposal["principal_at_risk"]) <= 2000
        assert Decimal(case["detail"]["entry_gross"]) == (q.ask * spec.cash_multiplier * expected).quantize(Decimal(".01"))
        assert len(case["events"]) == 1 and case["events"][0]["cash"] == "-" + case["entry_cash"]
        with store.connect() as db:
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 1


@pytest.mark.parametrize("failure", ["below_minimum", "smaller_account", "changed_risk", "corrupt"])
def test_pre_review_cannot_replace_actual_admission_or_resize_after_review(
        tmp_path, tmp_path_factory, monkeypatch, model_env, failure):
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", POLICY)
    spec = contract("AL30", "BONOS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        store = PaperStore(str(tmp_path / "blocked.sqlite"))
        risk = ".000841" if failure == "below_minimum" else ".002"
        broker = PaperBroker(store, initial_cash="1000000", risk_pct=risk, economics_mode="BINDING",
                             clock_fn=lambda: AT.isoformat())
        if failure == "smaller_account":
            monkeypatch.setattr(broker, "_risk_capital", lambda *args, **kwargs: (Decimal("500000"), "TEST"))
            reason, detail = rejected(broker, q)
            assert reason == "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY"
            assert detail["size_diagnostics"]["reviewed_quantity_vn"] == "2"
            assert detail["size_diagnostics"]["max_quantity_vn"] == "1"
        else:
            store.add_quote(q)
            action, score, reason, features = broker.decide(q)
            if failure == "below_minimum":
                assert action == "HOLD" and "FI_MODEL_PROPOSAL_BELOW_MINIMUM" in reason
            else:
                assert action == "BUY" and features["fixed_income_exit_plan"]["quantity_vn"] == "2"
                key = f"{features['strategy']}:{q.symbol}:{q.asset_class}:{q.settlement}:{q.currency}:{q.market}:{q.observed_at[:16]}:BUY"
                features["native_decision_key"] = key
                if failure == "corrupt":
                    features["fixed_income_runtime_evidence"]["quantity_proposal"]["principal_at_risk"] = "1"
                assert store.record_decision(key, q, action, score, reason, features)
                if failure == "changed_risk":
                    broker.risk_pct = Decimal(".003")
                opened, why, _ = broker.admit_paper_candidate(q, score, features)
                assert not opened and why == "PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED"
        assert not store.open_positions()
        with store.connect() as db:
            assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_v1_uses_signed_second_book_for_smaller_lot_after_restart(
        tmp_path, tmp_path_factory, monkeypatch, model_env):
    from threading import Event
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from bm_exit_supervisor import PositionExitSupervisor
    from bq_exit_policy import PaperSessionPolicy
    from bv_paper_runtime import _collect_iol_exit_round
    from rc6_fixed_income_sale_witness import ExitReaderSaleWitness
    import rc6_iol_market_gateway as gateway
    from tests.test_rc6_iol_migration_offhost import register

    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", POLICY)
    spec = contract("YMCJO", "OBLIGACIONES")
    store = PaperStore(str(tmp_path / "restarted.sqlite"))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 163000
        q = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(store, initial_cash="1000000", risk_pct=".002", economics_mode="BINDING",
                             clock_fn=lambda: http.now.isoformat())
        store.add_quote(q)
        broker.on_quote(q)
        position, = store.open_positions()
        assert Decimal(position["quantity"]) == 1
        restarted = PaperBroker(PaperStore(store.path), initial_cash="1000000", risk_pct=".002",
                                economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        register(client, "exit_reader")
        reader = gateway.IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
        monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _: server.socket_path)
        witness = ExitReaderSaleWitness(store, exit_signer=signer)
        supervisor = PositionExitSupervisor(restarted, clock_fn=lambda: http.now.isoformat())
        http.now = AT + timedelta(minutes=35)
        monkeypatch.setattr(causal, "_now", lambda: http.now.isoformat())

        def observe():
            assert _collect_iol_exit_round(reader, store, PaperSessionPolicy(), http.now.isoformat(),
                Event(), beat=lambda: None, deadline_seconds=120, sale_witness=witness)[0] == "READY"
            return supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())

        assert observe().reason == "FI_NATIVE_SIGNED_BOOK2_PENDING"
        assert len(store.open_positions()) == 1
        http.now += timedelta(milliseconds=10)
        witness.acknowledge(position["paper_id"])
        http.now += timedelta(seconds=2)
        assert observe().state == "CLOSED"
        with store.connect() as db:
            fills = db.execute("SELECT side,quantity FROM paper_fills ORDER BY id")
            assert [(s, Decimal(n)) for s,n in fills] == [("BUY_SIMULATED", 1), ("SELL_SIMULATED", 1)]
            assert db.execute("SELECT count(*) FROM paper_fi_native_sales").fetchone()[0] == 1
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_capacity_marker_is_only_factual_and_locator_never_changes_existing_hash():
    import sqlite3
    from rc6_debt_capacity_facts import LOCATOR_SCHEMA, REASON, locate, marker
    with sqlite3.connect(":memory:") as db:
        db.executescript(LOCATOR_SCHEMA)
        facts = marker(at=AT, entry_price="100", fee_digest="f" * 64)
        assert facts["schema"] == SCHEMA
        assert facts["mode"] == "PAPER_FACTUAL_CAPTURE"
        assert facts["evaluation_policy"] == "POSTCLOSE_COUNTERFACTUAL_ONLY"
        assert facts["reason"] == "FI_CAPACITY_POSTCLOSE_EVALUATION_PENDING"
        assert facts["entry_authority"] is False
        assert facts["decision_effect"] == "NONE"
        assert facts["quantity_vn"] is None
        evidence = {"decision_key": "review-1", "decision": {"final_result": "BLOCKED", "reason": REASON},
                    "inputs_used": {"size_diagnostics": {CAPTURE_KEY: facts}}}
        locate(db, evidence, "a" * 64)
        locate(db, evidence, "b" * 64)
        assert db.execute("SELECT payload_sha256 FROM paper_fi_capacity_capture").fetchall() == [("a" * 64,)]
        evidence["decision_key"] = "review-2"
        evidence["decision"]["final_result"] = "APPROVE"
        locate(db, evidence, "c" * 64)
        assert db.execute("SELECT count(*) FROM paper_fi_capacity_capture").fetchone() == (1,)
