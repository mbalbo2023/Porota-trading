"""Reconcile the experimental PAPER lot with actual fills, without repricing it."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
import json

import pytest

import rc6_paper_retrospective as retrospective
from rc6_fixed_income_paper_model import SCHEMA
from tests import test_rc6_303_debt_horizon as horizon
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway

model_env = horizon.model_env
route = horizon.route
D = Decimal


def read(store, at):
    with store.connect() as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        before = db.total_changes
        report = retrospective._build(retrospective.Reader(db), {"dataset_id": "isolated"}, at, store.path)
        assert db.total_changes == before
    assert report["state"] == "COMPLETE"
    return report


@pytest.mark.parametrize("route", [("BONOS", "AL30", 84000), ("OBLIGACIONES", "YMCJO", 163000),
                                   ("LETRAS", "S29E7", 99)], indirect=True)
def test_experimental_permission_preserves_the_atomic_underwater_mark(route):
    store, position, _, _, _, _, http, _ = route
    recorded = json.loads(position["features_json"])["economics"]
    row, = read(store, http.now)["operations"]
    evidence = row["entry_assessment"]
    assert evidence["state"] == "RECORDED_ATOMIC_ADMISSION"
    terms = evidence["recorded_economics"]
    assert terms["passed"] is True
    assert terms["pass_scope"] == "FI_LIQUIDITY_EXPERIMENT_ONLY"
    assert terms["paper_model"] == SCHEMA
    assert terms["scenario_is_forecast"] is False
    assert evidence["edge_state"] == "NO_VERIFICADO"
    assert evidence["edge_reason"] == "FI_LIQUIDITY_EXPERIMENT_NO_EDGE_ASSERTED"
    for key in ("entry_outlay", "full_principal_risk", "observed_liquidation_cash",
                "observed_liquidation_net", "net_reward_risk", "modeled_tariff"):
        assert terms[key] == recorded[key]
    assert D(terms["observed_liquidation_net"]) < 0
    assert "cost_contract" not in terms and "fi_reentry" not in evidence
    assert "fi_round_trip" not in row["exit_assessment"]


@pytest.mark.parametrize("fault", ["digest", "gate", "duplicate", "price", "slippage", "cost", "no_gate"])
def test_changed_or_ambiguous_receipt_never_promotes_a_fi_diagnostic(route, fault):
    store, _, _, _, _, _, http, _ = route
    with store.connect() as db:
        if fault == "digest":
            db.execute("UPDATE decision_evidence_snapshots SET payload_sha256=?",
                       ("a" * 64,))
        elif fault == "gate":
            raw, = db.execute("SELECT detail_json FROM trade_gate_evaluations").fetchone()
            detail = json.loads(raw)
            detail["economics"]["observed_liquidation_net"] = "untrusted private text"
            db.execute("UPDATE trade_gate_evaluations SET detail_json=?", (json.dumps(detail),))
        elif fault == "duplicate":
            db.execute("""INSERT INTO trade_gate_evaluations SELECT NULL,evaluated_at,'duplicate',symbol,
                technical_gate,ai_gate,patrimonial_gate,final_result,reason,paper_id,detail_json
                FROM trade_gate_evaluations""")
        elif fault == "no_gate":
            db.execute("DELETE FROM trade_gate_evaluations")
        elif fault == "price":
            db.execute("UPDATE paper_positions SET entry_price='1'")
        elif fault == "slippage":
            db.execute("UPDATE paper_fills SET slippage='NaN'")
        else:
            db.execute("UPDATE paper_fills SET costs='0'")
    row, = read(store, http.now)["operations"]
    entry = row["entry_assessment"]
    assert entry["edge_state"] == "NO_VERIFICADO"
    assert entry["edge_reason"] == "FI_LIQUIDITY_EVIDENCE_UNRECONCILED"
    assert "observed_liquidation_net" not in entry.get("recorded_economics", {})
    assert "untrusted private text" not in json.dumps(row)


def test_identical_copies_do_not_substitute_for_arithmetic_or_identity(route):
    store, position, _, _, _, _, _, _ = route
    with store.connect() as db:
        gate, = db.execute("SELECT * FROM trade_gate_evaluations")
        buy, = db.execute("SELECT * FROM paper_fills")
        learning = json.loads(db.execute("SELECT features_json FROM paper_learning_samples").fetchone()[0])
        native = json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots WHERE decision_key=?",
                                      (learning["financial_admission_snapshot_key"],)).fetchone()[0])
    features, detail = json.loads(position["features_json"]), json.loads(gate["detail_json"])
    for field, value in (("scenario_is_forecast", 0), ("passed", 1), ("full_principal_risk", "0"),
                         ("observed_liquidation_cash", "Infinity"), ("observed_liquidation_net", "-1"),
                         ("entry_outlay", "1"), ("net_reward_risk", "0"), ("modeled_tariff", "OTHER"),
                         ("paper_model", "OTHER")):
        copies = deepcopy((features, learning, native, detail))
        for item in (copies[0], copies[1], copies[2]["inputs_used"], copies[3]):
            item["economics"][field] = value
        assert retrospective._fi_liquidity_terms(position, *copies[:3], (gate, copies[3]), [buy]) is None, field


@pytest.mark.parametrize("route", [("OBLIGACIONES", "YMCJO", 173399.9)], indirect=True)
def test_signed_full_sale_and_1_vn_repurchase_match_ledger_in_art(route, tmp_path, tmp_path_factory):
    store, position, collect, run, _, restart, http, witness = route
    collect(28, ".999")
    collect(29, "1")
    assert run(collect(30, "1")).reason == "FI_NATIVE_SIGNED_BOOK2_PENDING"
    http.now += timedelta(milliseconds=10)
    witness.acknowledge(position["paper_id"])
    http.overrides["depth"] = {"bids": [{"price": 173450, "size": 1000}],
                               "asks": [{"price": 173600, "size": 1000}]}
    assert run(collect(31, "1.0005")).state == "CLOSED"
    spec = horizon.contract(position["symbol"], position["asset_class"])
    http.now += timedelta(minutes=18)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, transport, _):
        transport.price = 173319.9
        quote = horizon.current_quote(server, client, transport, spec, http.now)
        store.add_quote(quote)
        restart().on_quote(quote)
    reopened, = store.open_positions()
    report = read(store, http.now)
    first, second = sorted(report["operations"], key=lambda row: row["opened_at"])
    assert second["paper_id"] == reopened["paper_id"]
    assert D(report["totals"]["spot_realized_net_by_currency"]["ARS"]) == D("-21.353700")
    sale = first["exit_assessment"]["fi_round_trip"]
    assert sale["mode"] == "REPORT_ONLY" and sale["entry_authority"] is False
    assert D(sale["bid_minus_ask_cash"]) == D("0.500000")
    assert D(sale["slippage_cash"]) == D("0.693700")
    assert D(sale["gross_pnl"]) == D("-0.193700")
    assert D(sale["entry_cost"]) == D(sale["exit_cost"]) == D("10.58")
    assert D(sale["net_pnl"]) == D("-21.353700")
    gap = second["entry_assessment"]["fi_reentry"]
    assert gap["mode"] == "REPORT_ONLY" and gap["entry_authority"] is False
    assert gap["prior_paper_id"] == first["paper_id"]
    assert D(gap["quantity_vn"]) == 1
    assert D(gap["prior_net_sale_proceeds"]) == D(sale["net_sale_proceeds"]) == D("1723.573100")
    assert D(gap["entry_outlay"]) == D("1744.116640")
    assert D(gap["entry_minus_sale_cash"]) == D("20.543540")

    # Re-run just the in-memory join in reverse reader order. No searches,
    # fallback to an older sale, or credit for an incomplete cycle.
    first["exit_assessment"].pop("fi_round_trip")
    second["entry_assessment"].pop("fi_reentry")
    with store.connect() as db:
        db.execute("PRAGMA query_only=ON")
        reader = retrospective.Reader(db)
        statements = []
        db.set_trace_callback(statements.append)
        cutoff = http.now + timedelta(days=2)
        for change in ({"quantity": "2", "remaining_quantity": "2"}, {"settlement": "INMEDIATA"},
                       {"symbol": "OTHER"}, {"currency": "USD_MEP"}, {"market": "OTHER"},
                       {"asset_class": "BONOS"}, {"remaining_quantity": ".5"}, {"ledger_state": "NO_VERIFICADO"},
                       {"opened_at": first["closed_at"]}, {"opened_at": "2026-12-10T03:01:00+00:00"}):
            a, b = deepcopy((first, second))
            b.update(change)
            retrospective._fi_costs(reader, [b, a], cutoff)
            assert "fi_reentry" not in b["entry_assessment"], change
        for change in ({"realized_slices": 2}, {"ledger_state": "NO_VERIFICADO"}, {"exit_price": "0"},
                       {"realized_net_pnl": "NaN"}, {"realized_gross_pnl": "1"}):
            a, b = deepcopy((first, second))
            a.update(change)
            retrospective._fi_costs(reader, [b, a], cutoff)
            assert "fi_round_trip" not in a["exit_assessment"] and "fi_reentry" not in b["entry_assessment"], change
        for middle in (dict(first, paper_id="tie"),
                       dict(first, paper_id="partial", realized_slices=2, opened_at="2026-12-09T15:32:00Z",
                            closed_at="2026-12-09T15:40:00Z")):
            a, b, intervening = deepcopy(first), deepcopy(second), deepcopy(middle)
            retrospective._fi_costs(reader, [b, a, intervening], cutoff)
            assert "fi_reentry" not in b["entry_assessment"]
        retrospective._fi_costs(reader, [second, first], cutoff)
        assert second["entry_assessment"]["fi_reentry"] == gap and not statements
