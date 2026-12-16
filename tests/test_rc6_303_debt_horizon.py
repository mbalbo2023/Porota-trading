"""Reprice the same PAPER lot at review. No order, backfill or coupon assumption."""
import json
from datetime import timedelta
from decimal import Decimal
from threading import Event

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from be_paper_engine import PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from bv_paper_runtime import _collect_iol_exit_round
import rc6_iol_market_gateway as gateway
import rc6_paper_causal_decision_receipt as causal
from rc6_fixed_income_sale_witness import ExitReaderSaleWitness
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register
from tests.test_rc6_native_fixed_income_paper_model import AT, contract, current_quote, model_env

D = Decimal


@pytest.fixture
def route(tmp_path, tmp_path_factory, monkeypatch, model_env, request):
    family, symbol, price = getattr(request, "param", ("BONOS", "AL30", 84000))
    spec = contract(symbol, family)
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", "PRE_REVIEW_FULL_PRINCIPAL_V1")
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES", "360")
    store = PaperStore(str(tmp_path / "debt.sqlite"))
    policy = PaperSessionPolicy()
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = price
        q = current_quote(server, client, http, spec, AT)
        def restart():
            return PaperBroker(PaperStore(store.path), initial_cash="1000000", risk_pct=".002",
                               economics_mode="BINDING", clock_fn=lambda: http.now.isoformat(),
                               daily_soft_stop_pct="2", session_policy=policy)
        broker = restart()
        store.add_quote(q)
        broker.on_quote(q)
        p, = store.open_positions()
        register(client, "exit_reader")
        reader = gateway.IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
        monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _: server.socket_path)
        witness = ExitReaderSaleWitness(store, exit_signer=signer)
        monkeypatch.setattr(causal, "_now", lambda: http.now.isoformat())

        def collect(minute, ratio):
            http.now = AT + timedelta(minutes=minute)
            http.price = float(D(price) * D(str(ratio)))
            status = _collect_iol_exit_round(reader, store, policy, http.now.isoformat(),
                Event(), beat=lambda: None, deadline_seconds=120, sale_witness=witness)
            assert status[0] == "READY", status
            return store.latest_quote(p)

        def run(q, *, live=None):
            active = live or broker
            supervisor = PositionExitSupervisor(active, clock_fn=lambda: http.now.isoformat(),
                                                session_policy=policy, max_hold_minutes=360)
            return supervisor.supervise(p, q, http.now.isoformat())

        def detail(phase="LATEST"):
            with store.connect() as db:
                row = db.execute("SELECT evidence_json FROM paper_exit_assessments WHERE phase=?", (phase,)).fetchone()
            return json.loads(row[0]) if row else {}

        yield store, p, collect, run, detail, restart, http, witness
        with store.connect() as db:
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("route", [("BONOS", "AL30", 84000), ("OBLIGACIONES", "YMCJO", 163000),
                                   ("LETRAS", "S29E7", 99)], indirect=True)
def test_price_thesis_not_a_30_minute_timer_and_exit_still_requires_signed_book2(route):
    store, p, collect, run, detail, restart, http, witness = route
    # Ensure the immediate bid is still underwater on each nominal basis.
    letter = p["asset_class"] == "LETRAS"
    collect(28, ".985" if letter else ".992")
    collect(29, ".995" if letter else "1")
    q = collect(30, "1.005" if letter else "1.008")
    result = run(q)
    assert result.state == "OPEN" and result.cause is None, (result, detail().get("max_hold_review", {}).get("reason"))
    proof = detail()["max_hold_review"]
    assert proof["decision"] == "HOLD" and D(proof["net_advantage_after_stress"]) > 0
    assert D(proof["immediate_exit_net"]) < 0 < D(proof["continuation_net"])
    assert not detail("ORIGINAL")
    assert run(q, live=restart()).state == "OPEN"
    q = collect(31, "1.004" if letter else "1.007")
    assert run(q).reason == "FI_NATIVE_SIGNED_BOOK2_PENDING"
    first = detail("ORIGINAL")
    assert first["first_max_hold_review"] == proof
    assert first["max_hold_review"]["decision"] == "EXIT"
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_events WHERE event_type='PAPER_MAX_HOLD_REVIEW'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 1
    http.now += timedelta(milliseconds=10)
    witness.acknowledge(p["paper_id"])
    assert run(collect(32, "1.016")).state == "CLOSED"
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_fi_native_sales").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 2


@pytest.mark.parametrize("fault,reason", [
    ("flat", "FI_REVIEW_NET_INSUFFICIENT"), ("weak", "FI_REVIEW_NET_INSUFFICIENT"),
    ("missing", "FI_REVIEW_BIDS_UNVERIFIED"), ("prior_stop", "FI_REVIEW_PRIOR_THRESHOLD"),
    ("late", "FI_REVIEW_MISSED"), ("newer", "FI_REVIEW_REVISED_BOOK"),
    ("capital", "FI_REVIEW_RISK_EXCEEDED"), ("exposure", "FI_REVIEW_RISK_EXCEEDED"),
    ("unbound", "FI_REVIEW_ORIGIN_CHANGED"), ("policy", "FI_REVIEW_PLAN_CHANGED"),
])
def test_clock_still_exits_on_non_economic_path_missing_proof_or_risk(route, fault, reason):
    store, p, collect, run, detail, restart, http, witness = route
    due = 35 if fault == "late" else 30
    if fault != "missing":
        collect(due-2, ".992")
    if fault == "prior_stop":
        collect(due-1.5, ".90")
    collect(due-1, "1")
    q = collect(due, {"flat":"1", "weak":"1.000001"}.get(fault, "1.008"))
    if fault == "newer":
        collect(due+.1, "1.009")
    broker = restart()
    if fault == "capital":
        broker.risk_pct = D(".00001")
    if fault == "exposure":
        broker.max_total_exposure_pct = D("0")
    if fault == "unbound":
        with store.connect() as db:
            db.execute("UPDATE paper_decisions SET features_json='{}' WHERE action='BUY'")
    if fault == "policy":
        broker.slippage = D(".001")
    result = run(q, live=broker)
    assert result.cause == "MAX_HOLD_PAPER", (result, detail())
    assert detail("ORIGINAL")["max_hold_review"]["reason"] == reason
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_events WHERE event_type='PAPER_MAX_HOLD_REVIEW'").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 1


@pytest.mark.parametrize("minute,price,cause", [
    (30, ".9", "STOP_PAPER"), (30, "1.07", "TAKE_PROFIT_PAPER"), (290, "1.008", "EOD_PAPER")
])
def test_review_never_supersedes_price_or_session_risk(route, minute, price, cause):
    store, p, collect, run, detail, restart, http, witness = route
    collect(minute-2, ".992")
    collect(minute-1, "1")
    result = run(collect(minute, price))
    assert result.cause == cause
    assert "max_hold_review" not in detail("ORIGINAL")


def test_no_quote_preserves_first_intent_even_if_neighboring_prices_recover(route):
    store, p, collect, run, detail, restart, http, witness = route
    collect(28, ".992")
    collect(29, "1")
    q = collect(30, "1.008")
    assert run(None).cause == "MAX_HOLD_PAPER"
    assert run(q, live=restart()).cause == "MAX_HOLD_PAPER"
    assert "max_hold_review" not in detail("ORIGINAL")

def test_partial_recovery_can_outperform_immediate_sale_without_erasing_the_loss(route):
    store, p, collect, run, detail, restart, http, witness = route
    collect(28, ".995")
    collect(29, ".997")
    outcome = run(collect(30, ".999"))
    assert outcome.state == "OPEN" and not outcome.cause
    proof = detail()["max_hold_review"]
    assert D(proof["immediate_exit_net"]) < D(proof["continuation_net"]) < 0
    assert D(proof["net_advantage_after_stress"]) > 0
    assert D(proof["open_risk"]) == D(proof["principal"]) == (
        D(p["quantity"]) * D(p["entry_price"]) * D(".01") + D(p["entry_cost"]))
    assert proof["scenario_is_forecast"] is False and proof["projected_payments_booked"] is False
    position, = store.open_positions()
    assert position["stop_price"] == p["stop_price"]
    assert run(collect(31, ".90"), live=restart()).cause == "STOP_PAPER"
    assert detail("ORIGINAL")["first_max_hold_review"] == proof
