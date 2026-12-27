"""Reviewed debt lots stay indivisible, including when several limits bind."""
import json
from decimal import Decimal

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import rc6_paper_causal_decision_receipt as causal

from be_paper_engine import PaperBroker, PaperStore
from test_rc6_fixed_income_runtime import letter_broker
from test_rc6_iol_migration_offhost import open_fixture_iol_gateway
from test_rc6_native_fixed_income_paper_model import AT, contract, current_quote, model_env


@pytest.mark.parametrize("caps,binding,insufficient", [
    ({}, ["risk"], ["risk"]),
    ({"max_position_pct": "0.00003", "max_total_exposure_pct": "0.00003"},
     ["position_cap", "total_cap"], ["risk", "position_cap", "total_cap"]),
])
def test_income_capacity_evidence_on_rejected_buy(tmp_path, monkeypatch, caps, binding, insufficient):
    quote, _, broker = letter_broker(tmp_path, monkeypatch, risk_pct="0.00005", **caps)
    check_rejection(broker, quote, "FI_NATIVE_MATURITY_REVIEWED_LOT_EXCEEDS_CAPACITY",
                    100, binding, insufficient)


def test_native_bond_preserves_lot_and_records_risk_ceiling(tmp_path, tmp_path_factory, monkeypatch, model_env):
    public = Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    spec = contract("AL30", "BONOS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        quote = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(PaperStore(str(tmp_path / "bond.sqlite")), initial_cash="1000000",
                             risk_pct="0.001", economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        check_rejection(broker, quote, "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY",
                        10, ["risk"], ["risk"])


def check_rejection(broker, quote, reason, quantity, binding, insufficient):
    broker.store.add_quote(quote)
    broker.on_quote(quote)
    with broker.store.connect() as db:
        row, = db.execute("""SELECT g.final_result, g.reason, g.detail_json, s.payload_json
                            FROM trade_gate_evaluations g JOIN decision_evidence_snapshots s
                            USING (decision_key)""")
        assert tuple(row[:2]) == ("BLOCKED", reason)
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    assert not broker.store.open_positions()
    detail = json.loads(row[2])
    diagnostics = detail["size_diagnostics"]
    assert diagnostics == json.loads(row[3])["inputs_used"]["size_diagnostics"]
    assert diagnostics["binding_limits"] == binding
    assert diagnostics["insufficient_limits"] == insufficient
    assert Decimal(diagnostics["reviewed_quantity_vn"]) == quantity
    assert Decimal(diagnostics["max_quantity_vn"]) < quantity
    for name in ("risk", "cash", "liquidity", "position_cap", "total_cap"):
        assert (Decimal(diagnostics["qty_by_" + name]) < quantity) == (name in insufficient)
