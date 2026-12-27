"""Golden native PAPER capture receipt, independent of retired evaluator."""
import copy
import hashlib
from datetime import datetime, timezone
from decimal import Decimal
import pytest
from rc6_performance.common import canonical

@pytest.mark.parametrize("action,expected_hash", [
    ("BUY_CANDIDATE", "f5245fd8f04753598bef8d83ed1f7c209f5b8288e16d73467b46d9b9d7f1479f"),
    ("HOLD", "2b1281e7d2ebd43ae8526d1b6162621c0cbcce5b93da4a5e829f2f466f5099e4"),
])
def test_neutral_native_snapshot_preserves_exact_legacy_wire_and_has_no_authority(action, expected_hash):
    import rc6_native_entry_evidence as neutral

    # Golden SHA-256s captured from 581be1f8 before extracting the builder;
    # the current reconstructed source has the same builder/codec AST.
    at = "2026-12-18T13:00:00+00:00"
    quote = {"symbol": "ÁX", "observed_at": at, "asset_class": "ACCIONES",
             "bid": Decimal("10.02"), "ask": "10.03", "metadata_source": "IOL_REST"}
    inputs = {"schema": neutral.NATIVE_INPUT_SCHEMA,
              "price_samples": [{"price": Decimal("9.98"), "source_at": at, "received_at": at}],
              "activity": {"volume": "NO_VERIFICADO"}, "samples": 1}
    economics = {"net": Decimal("0.005"), "at": datetime(2026, 12, 18, 13, tzinfo=timezone.utc)}
    original = copy.deepcopy((quote, inputs, economics))
    kwargs = dict(decision_key="native:fixture", quote=quote, action=action,
                  score=Decimal("0.81"), reason="Muestra ágil", strategy_id="SCALPING_BASELINE",
                  strategy_version="SCALPING_HF3_NATIVE_V2", signal_at=at, decision_at=at,
                  configuration_fingerprint="a" * 64, entry_signal_inputs=inputs,
                  economics=economics, git_sha="b" * 40)
    payload = neutral.native_entry_snapshot(**kwargs)
    assert hashlib.sha256(canonical(payload).encode()).hexdigest() == expected_hash
    assert payload["decision"]["action"] == action
    assert payload["decision"]["patrimonial_gate"] == "NOT_EVALUATED"
    assert payload["decision"]["paper_id"] is None
    assert payload["intent_at"] is payload["entry_fill_committed_at"] is None
    assert payload["runtime"]["real_money_authorized"] is False
    payload["quote_used"]["bid"] = "0"
    payload["inputs_used"]["entry_signal_inputs"]["price_samples"][0]["price"] = "0"
    assert (quote, inputs, economics) == original
    with pytest.raises(ValueError):
        neutral.native_entry_snapshot(**(kwargs | {"score": float("nan")}))
