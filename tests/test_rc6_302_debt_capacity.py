"""Counterfactual nominal sizing. Original PAPER receipt and veto stay intact."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from rc6_performance.costs import paper_cost_contract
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


@pytest.mark.parametrize("risk,expected", [("0.001", "1"), ("0.0005", None)])
def test_model_bond_shadow_reprices_smaller_lot_without_overwriting_signed_decision(
        tmp_path, tmp_path_factory, monkeypatch, model_env, risk, expected):
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    spec = contract("AL30", "BONOS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(PaperStore(str(tmp_path / "shadow.sqlite")), initial_cash="1000000",
                             risk_pct=risk, economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        from rc6_shadow_runtime import debt_capacity
        from rc6_shadow_runtime.spot_exit_replay import run_closed, _path
        from rc6_shadow_runtime.debt_capacity_replay import read_result
        original = debt_capacity.preselect
        with monkeypatch.context() as local:
            local.setattr(debt_capacity, "preselect", lambda **kw: pytest.fail("PAPER performed counterfactual"))
            reason, detail = rejected(broker, q)
            assert run_closed(broker.store.path, AT)["state"] == "NOT_DUE"
            assert not _path(broker.store.path).exists()
        with broker.store.connect() as db:
            key, digest = db.execute("SELECT decision_key,payload_sha256 FROM paper_fi_capacity_capture").fetchone()
            assert db.execute("SELECT payload_sha256 FROM decision_evidence_snapshots WHERE decision_key=?", (key,)).fetchone()[0] == digest
            before = list(db.iterdump())
        assert read_result(broker.store.path, key)["state"] == "NO_VERIFICADO"
        called = []
        monkeypatch.setattr(debt_capacity, "preselect", lambda **kw: called.append(kw) or original(**kw))
        close = AT + timedelta(hours=8)
        cut = run_closed(broker.store.path, close)
        assert cut["debt_capacity"]["processed"] == 1 and len(called) == 1
        assert run_closed(broker.store.path, close)["debt_capacity"]["processed"] == 0
        assert len(called) == 1
        replay = read_result(broker.store.path, key, now=close)
        assert read_result(broker.store.path, key, now=AT)["state"] == "NO_VERIFICADO"
        assert replay["state"] == "REPLAYED_FACTS", replay
        assert replay["entry_authority"] is False and replay["decision_effect"] == "NONE"
        from rc6_trader_dashboard.projection import Store, Projection
        from rc6_trader_dashboard.view_common import decision_detail
        with Store(broker.store.path, now=close) as source:
            row, = Projection(source).decisions().rows
            assert row["final"] == "BLOCKED"
            assert row["debt_capacity_shadow"] == replay
            assert "debt_capacity_shadow.state" in {field.key for field in decision_detail(row)}
        with broker.store.connect() as db:
            assert list(db.iterdump()) == before
            with pytest.raises(__import__("sqlite3").IntegrityError, match="IMMUTABLE_FI_CAPACITY_CAPTURE"):
                db.execute("DELETE FROM paper_fi_capacity_capture")
            # Corrupt the source in this isolated fixture; a stored positive
            # SHADOW result cannot survive changed raw bytes or a changed hash.
            db.execute("UPDATE decision_evidence_snapshots SET payload_json=payload_json||' ' WHERE decision_key=?", (key,))
        assert read_result(broker.store.path, key)["state"] == "NO_VERIFICADO"
        from rc6_shadow_runtime.debt_capacity_replay import _replay
        with broker.store.connect() as db:
            locator = db.execute("SELECT * FROM paper_fi_capacity_capture").fetchone()
            assert _replay(db, locator, close)["state"] == "NO_VERIFICADO"
        assert len(called) == 1
    assert reason == "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY"
    assert detail["fixed_income_exit_plan"]["quantity_vn"] == detail["model_entry"]["detail"]["quantity_vn"] == "10"
    marker = detail["size_diagnostics"]["preselection_shadow"]
    assert not marker["entry_authority"] and marker["mode"] == "SHADOW"
    assert marker["state"] == "NO_VERIFICADO" and marker["quantity_vn"] is None
    shadow = replay["result"]
    assert not shadow["entry_authority"] and shadow["mode"] == "SHADOW"
    assert shadow["quantity_vn"] == expected
    assert Decimal(shadow["entry_price"]) == broker._spot_fill_price(q.ask, side="BUY", contract=spec, at=AT)
    assert Decimal(shadow["minimum_cash"]) > q.ask * spec.cash_multiplier
    if expected:
        assert shadow["state"] == "REVIEW_REQUIRED"
        assert 0 < Decimal(shadow["principal_at_risk"]) == Decimal(shadow["minimum_cash"]) < 1000
    else:
        assert shadow["state"] == "HOLD" and Decimal(shadow["minimum_cash"]) > 500


def test_fixed_redemption_review_is_never_an_intraday_counterfactual(tmp_path, monkeypatch):
    quote, _, broker = letter_broker(tmp_path, monkeypatch, risk_pct="0.00005")
    reason, detail = rejected(broker, quote)
    assert reason == "FI_NATIVE_MATURITY_REVIEWED_LOT_EXCEEDS_CAPACITY"
    assert "preselection_shadow" not in detail["size_diagnostics"]


def example(family="OBLIGACIONES"):
    spec = replace(contract("SYNTH", family), quantity_step=Decimal(2), minimum_quantity=Decimal(4))
    fee = paper_cost_contract(family, "ARS", AT, symbol=spec.symbol, market=spec.market,
                              settlement=spec.settlement, market_data_channel="IOL_REST")
    return dict(contract=spec, cost=fee, at=AT, entry_price="10000",
                model={"identity": list(spec.key), "lot_vn": "100", "quantity_vn": "10"},
                sizing={"quantity_step": "2", "reviewed_quantity_vn": "10", "max_quantity_vn": "6",
                        "qty_by_risk": "7", "qty_by_cash": "100", "qty_by_liquidity": "7",
                        "qty_by_position_cap": "40", "qty_by_total_cap": "40",
                        "per_trade_risk_budget": "1800", "concurrent_risk_remaining": "750"})


@pytest.mark.parametrize("family", ["OBLIGACIONES", "BONOS", "LETRAS"])
def test_counterfactual_uses_actual_step_minimum_and_five_limits(family):
    from rc6_shadow_runtime.debt_capacity import preselect
    case = example(family)
    result = preselect(**case)
    assert result["quantity_vn"] == "6"
    assert result["principal_at_risk"] == str(600 + case["cost"].leg_cost(600, decision_at=AT))
    assert result["minimum_quantity_vn"] == "4"
    assert result["reviewed_shortfalls"] == ["concurrent", "liquidity"]
    for field in ("cash", "liquidity", "position_cap", "total_cap"):
        case = example(family)
        case["sizing"].update({"qty_by_" + field: "3", "max_quantity_vn": "2"})
        hold = preselect(**case)
        assert hold["state"] == "HOLD" and hold["quantity_vn"] is None
        assert field in hold["reviewed_shortfalls"]


@pytest.mark.parametrize("defect", ["currency", "step", "missing_min", "unit", "price", "source",
                                    "review", "capacity", "fee_boundary", "clock"])
def test_unverified_counterfactual_never_suggests_a_lot(defect):
    from rc6_shadow_runtime.debt_capacity import preselect
    case = example()
    if defect == "currency":
        case["contract"] = replace(case["contract"], currency="USD_MEP")
    elif defect == "step":
        case["sizing"]["quantity_step"] = "1"
    elif defect == "missing_min":
        case["contract"] = replace(case["contract"], minimum_quantity=None)
    elif defect == "unit":
        case["model"]["lot_vn"] = "1"
    elif defect == "price":
        case["entry_price"] = "NaN"
    elif defect == "source":
        case["cost"] = example("BONOS")["cost"]
    elif defect == "review":
        case["model"]["quantity_vn"] = "8"
    elif defect == "capacity":
        case["sizing"]["max_quantity_vn"] = "7"
    elif defect == "fee_boundary":
        case["sizing"]["concurrent_risk_remaining"] = "600"
    else:
        case["at"] = "2025-12-01T14:00:00Z"
    hold = preselect(**case)
    assert hold["state"] == "HOLD" and hold["reason"] == "FI_SHADOW_CAPACITY_UNVERIFIED"
    assert not hold["entry_authority"] and hold["quantity_vn"] is None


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


def replay_case():
    from rc6_fixed_income_paper_model import nominal_terms
    from rc6_shadow_runtime.debt_execution import _fee_contract
    spec = contract("AL30", "BONOS")
    manifest = nominal_terms(spec.key, spec, AT, snapshot={})
    fee = paper_cost_contract("BONOS", "ARS", AT, symbol="AL30", market="BYMA",
                              settlement="A-24HS", market_data_channel="IOL_REST")
    signal_fee, _ = _fee_contract(spec.key, AT)
    row = dict(id=104, t=AT.isoformat(), sym="AL30", family="BONOS", currency="ARS",
               settlement="A-24HS", reason="FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY",
               bound=True, minimum="1", step="1", quantity_step="1", multiplier=".01",
               price="84000", ask="84000", lot_vn="100", model_vn="10", plan_vn="10",
               reviewed_quantity_vn="10", qty_by_risk="1", qty_by_cash="100",
               qty_by_liquidity="10", qty_by_position_cap="50", qty_by_total_cap="70",
               max_quantity_vn="1", concurrent_risk_remaining="1000", per_trade_risk_budget="1800",
               binding_limits=["RISK"], insufficient_limits=["RISK"],
               entry_cash=str(8400 + signal_fee.leg_cost(8400, decision_at=AT)),
               nominal_source_known_at=manifest["known_at"],
               nominal_source_reference=manifest["reference"].split(":")[0],
               fee_digest=fee.diagnostic()["policy_sha256"])

    def probe(report):
        return {"source_sha": "b" * 40, "state": "OBSERVED", "read_only": True, "orders_guard": "BLOCKED",
                "operating_mode": "PRODUCTION_PAPER", "execution_mode": "SIMULATION", "shadow_isolated": True,
                "chunks": [{"query_only": True, "real_orders_sent": 0, "observed_at_utc": AT.isoformat(),
                            "report": report}]}

    return probe({"debt_lots": [row]}), probe({"twenty": {"buys": {"2026-12-09": {
        "BONOS": {"BLOCKED." + row["reason"]: 1}}}}})


def test_shadow_debt_replay_counts_independent_windows_and_refuses_omissions():
    from scripts.rc6_debt_replay import compare
    probe, census = replay_case()
    summary = compare(probe, census, "2026-12-09")
    assert summary["entry_authority"] is False
    assert summary["families"]["BONOS"]["proposed_vn"] == {"1": 1}
    assert summary["families"]["BONOS"]["shortfalls"] == {"per_trade+concurrent": 1}
    probe["chunks"][0]["report"]["debt_lots"] *= 2
    with pytest.raises(ValueError, match="CENSUS"):
        compare(probe, census, "2026-12-09")


@pytest.mark.parametrize("defect", ["bound", "price", "minimum", "nominal_source_reference",
                                    "nominal_source_known_at", "fee_digest", "plan_vn",
                                    "entry_cash", "insufficient_limits"])
def test_shadow_debt_replay_refuses_modified_or_missing_receipt(defect):
    from scripts.rc6_debt_replay import compare
    probe, census = replay_case()
    probe["chunks"][0]["report"]["debt_lots"][0][defect] = None
    with pytest.raises(ValueError):
        compare(probe, census, "2026-12-09")


@pytest.mark.parametrize("symbol,price,axis", [("AL30", 84000, "BOND_PAYMENT"),
                                                ("YMCJO", 163000, "CORPORATE_PAYMENT")])
def test_bond_shadow_reports_cost_of_later_sale_without_paying_unverified_coupons(symbol, price, axis):
    from tests.test_rc6_shadow_debt_execution import live, quote
    case = live(quote(symbol, AT, price - 10, price))
    review = case["detail"]["investment_review"]["holding_comparison"]
    assert review["review_event"] == axis and review["days_to_payment"] > 1
    assert review["payment_currency"] == "USD" and review["quote_currency"] == "ARS"
    assert Decimal(review["later_same_bid_pnl"]) < Decimal(review["intraday_same_bid_pnl"]) < 0
    assert review["projected_income_included"] is False
    assert not review["entry_authority"] and not review["overnight_authority"]
    assert "maturity_difference_before_fees" not in review
    assert [event["kind"] for event in case["events"]] == ["SHADOW_BUY"]


def test_letter_shadow_only_compares_fixed_payment_after_independent_receipt():
    from tests.test_rc6_letter_shadow_dispatch import book
    from tests.test_rc6_299_lecap import CUT, FIXED
    from tests.test_rc6_shadow_debt_execution import live
    from rc6_shadow_runtime.debt_issuer import single_payment
    early = CUT - timedelta(microseconds=1)
    before = live(book(early, price="104"), at=early)
    assert before["state"] == "HOLD" and "holding_comparison" not in before["detail"]["investment_review"]
    case = live(book(CUT, price="104"), at=CUT)
    assert case["state"] == "OPEN"
    review = case["detail"]["investment_review"]["holding_comparison"]
    assert review["review_event"] == "FIXED_TREASURY_MATURITY"
    assert review["days_to_payment"] == 45 and review["payment_currency"] == "ARS"
    projected = single_payment(FIXED, CUT)["final_per_vn"] * Decimal(case["detail"]["quantity_vn"])
    assert Decimal(review["maturity_difference_before_fees"]) == (
        projected - Decimal(case["entry_cash"])).quantize(Decimal(".01"))
    assert not review["overnight_authority"] and not review["projected_income_included"]
    assert not case["detail"]["coupon_cash_booked"]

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
            monkeypatch.setattr(broker, "_risk_capital", lambda _: (Decimal("500000"), "TEST"))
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


def test_replay_preserves_actual_trade_cap_and_no_fund_credits():
    from scripts.rc6_debt_replay import compare
    probe, decisions = replay_case()
    day = "2026-12-09"
    probe["chunks"][0]["report"].update(
        profile={"PAPER_RISK_PER_TRADE": "0.002"},
        causal={"integrity": {}, "equity": [{"art": AT.isoformat(), "binding": True, "inputs_agree": True,
                                            "lot": {"budget": "13500", "soft_pct": "1.5"}}]})
    ledger = {"release_sha": probe["source_sha"], "state": "COMPLETE", "known_at": AT.isoformat(),
              "safety": {"native_real_orders_sent": 0, "mode": "PRODUCTION_PAPER"},
              "coverage": {"all_retained_rows_read": True},
              "specialized": {"family_events": [], "family_lifecycles": []}}
    result = compare(probe, decisions, day, ledger)
    family = result["families"]["BONOS"]
    assert family["windows"]["legacy_soft_2"] == family["windows"]["v1_existing"] == 0
    assert family["windows"]["v1_soft_2"] == 1 and family["pre_review_v1"] == {"2": 1}
    assert result["funding"]["cash_credited"] is False
    ledger["safety"]["native_real_orders_sent"] = 1
    with pytest.raises(ValueError, match="FI_REPLAY_LEDGER"):
        compare(probe, decisions, day, ledger)
