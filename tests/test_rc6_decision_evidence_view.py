import json
from pathlib import Path

import rc6_decision_evidence_view as view


def _write(root: Path, payload: dict) -> None:
    path = view.snapshot_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_missing_artifact_is_honest_and_read_only(tmp_path: Path):
    result = view.read(tmp_path)
    assert result["available"] is False
    assert result["total_decisions"] == 0
    assert result["source"] == "SIN_PUBLICACION"
    assert result["policy"] == "READ_ONLY_DASHBOARD_NO_DECISION_OR_ORDER_CHANGE"


def _native(decisions):
    return {"schema_version": 1, "source": "decision_evidence_snapshots/read-only",
            "projection_status": "VERIFIED_PRIVATE_SOURCE", "source_read_method": "INDEXED_READ_ONLY",
            "read_only": True, "real_orders_authorized": False,
            "aggregate": {"profiles_mode": "POSTCLOSE_COUNTERFACTUAL_ONLY"},
            "decisions": decisions}


def test_native_factual_receipt_has_no_fabricated_profiles_and_bounds_rows(tmp_path: Path):
    decisions = [
        {"decision_key": f"d-{index}", "symbol": "ggal",
         "state": "VERIFIED" if index == 0 else "PENDING",
         "factual_decision": "HOLD", "outcome": "PENDING", "sources": {"PPI": {"freshness": "FRESH"}}}
        for index in range(35)
    ]
    _write(tmp_path, _native(decisions))
    result = view.read(tmp_path)
    assert result["available"] is True
    assert result["total_decisions"] == 35
    assert len(result["rows"]) == 30
    assert result["rows"][0]["symbol"] == "GGAL"
    assert result["rows"][0]["state"] == "VERIFIED"
    assert result["rows"][0]["outcome"] == "PENDING"
    assert "PPI: FRESH" in result["rows"][0]["sources"]
    assert all("profiles" not in row for row in result["rows"])
    assert result["counts"]["VERIFIED"] == 1 and result["counts"]["PENDING"] == 34


def test_old_profile_payload_is_rejected_not_reconstructed(tmp_path: Path):
    obsolete = {"decision_key": "x", "symbol": "YPFD", "state": "VERIFIED",
                "profiles": [{"profile": "SHADOW_AGGRESSIVE_V1", "state": "VERIFIED"}]}
    for payload in ({"decisions": [obsolete]}, _native([obsolete])):
        _write(tmp_path, payload)
        before = view.snapshot_path(tmp_path).read_bytes()
        result = view.read(tmp_path)
        assert result["available"] is False and result["rows"] == []
        assert view.snapshot_path(tmp_path).read_bytes() == before


def test_unknown_native_state_fails_closed(tmp_path: Path):
    _write(tmp_path, _native([{"decision_key": "x", "symbol": "YPFD", "state": "made_up"}]))
    row = view.read(tmp_path)["rows"][0]
    assert row["state"] == "INSUFFICIENT_EVIDENCE" and row["outcome"] == "NO_VERIFICADO"


def test_unverified_or_oversize_receipt_cannot_claim_factual_evidence(tmp_path, monkeypatch):
    valid = _native([{"decision_key": "x", "symbol": "YPFD", "state": "VERIFIED"}])
    for payload in (dict(valid, read_only=False), dict(valid, real_orders_authorized=True),
                    dict(valid, schema_version=True), dict(valid, projection_status="NO_VERIFICADO")):
        _write(tmp_path, payload)
        assert not view.read(tmp_path)["available"]
    _write(tmp_path, valid)
    monkeypatch.setattr(view, "MAX_VIEW_BYTES", 32)
    assert not view.read(tmp_path)["available"]
