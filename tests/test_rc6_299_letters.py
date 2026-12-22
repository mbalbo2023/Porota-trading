"""A recovered nominal scale is a dated structural input, never a live book."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

import pytest

import rc6_fixed_income_paper_contract as native_debt
from rc6_fixed_income_paper_model import nominal_terms, policy_digest
from rc6_iol_debt_receipts import supplement
from rc6_sector_coverage import _scan_row
from rc6_shadow_runtime import debt_execution as debt, debt_issuer
from tests.test_rc6_sector_universe import active_map, candidate, catalog, record
from tests.test_rc6_universe_contract_receipts import spec


FIXTURES = Path(__file__).parent / "fixtures" / "iol_debt_receipts_20261215"
KEY = ("S26F7", "LETRAS", "BYMA", "ARS", "A-24HS")
AT = datetime.fromisoformat("2026-12-15T14:43:01.096276+00:00")
BEFORE = AT - timedelta(microseconds=1)
GAP = "FI_SHADOW_PROVIDER_QUOTE_UNIT_UNAVAILABLE"


def test_quote_supplement_reproduces_from_public_reads_and_is_release_pinned(monkeypatch):
    expected = supplement(json.loads(debt.ADAPTIVE_FILE.read_bytes()), FIXTURES, recover_quote=True)
    raw = debt.QUOTE_RECOVERY_FILE.read_bytes()
    assert raw == (json.dumps(expected, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    assert sha256(raw).hexdigest() == debt.QUOTE_RECOVERY_SHA256
    assert expected["authority"] == "DATED_REFERENCE_ONLY" and expected["entry_authority"] is False
    assert not expected["issuer_terms_verified"] and expected["real_orders_sent"] == 0
    update, = expected["instruments"]
    assert update["public_receipt_sha256"] == sha256((FIXTURES / "S26F7.json").read_bytes()).hexdigest()
    assert tuple(update["identity"]) == KEY and update["known_at"] == AT.isoformat()
    evidence = update["record"]["financial_contract_v17"]["fixed_income_evidence"]
    assert evidence["simulated_nominals"] == 10000
    assert evidence["iol_lot_price"] == 103.149 and evidence["iol_unit_price"] == 1.03149
    pin = policy_digest()
    assert native_debt.QUOTE_RECOVERY_SHA256 == debt.QUOTE_RECOVERY_SHA256
    monkeypatch.setattr(debt, "QUOTE_RECOVERY_SHA256", "a" * 64)
    assert policy_digest() == pin
    with pytest.raises(ValueError, match="SCHEDULE_REFERENCE_DIGEST"):
        debt._coverage(debt.QUOTE_RECOVERY_FILE, debt.QUOTE_RECOVERY_SHA256)
    monkeypatch.setattr(native_debt, "QUOTE_RECOVERY_SHA256", "a" * 64)
    assert policy_digest() != pin
    with pytest.raises(ValueError, match="SCHEDULE_REFERENCE_DIGEST"):
        native_debt._coverage(native_debt.QUOTE_RECOVERY_FILE, native_debt.QUOTE_RECOVERY_SHA256)


def test_only_exact_letter_changes_at_receipt_time_without_authorizing_a_trade():
    earlier, later = debt._coverage_at(BEFORE), debt._coverage_at(AT)
    assert set(earlier) == set(later)
    assert [k for k in earlier if earlier[k] != later[k]] == [KEY]
    assert earlier[KEY]["schedule_sha256"] == debt.ADAPTIVE_SHA256
    with pytest.raises(ValueError, match=GAP):
        nominal_terms(KEY, spec(KEY), BEFORE, snapshot={})
    terms = nominal_terms(KEY, spec(KEY), AT, snapshot={})
    assert terms["reference"] == debt.QUOTE_RECOVERY_SHA256 + ":" + KEY[0]
    assert terms["lot"] == 100 and terms["anchor"] == "103.149"
    assert terms["flows"] == earlier[KEY]["payment_reference"]["flows"]
    assert terms["issuer_check"]["digest"] == debt_issuer.ISSUER_SHA256
    assert terms["issuer_check"]["entry_authority"] is False
    assert debt.MAX_QUANTITY == 10
    for at, reason, status in [(BEFORE, GAP, "TREASURY_PAYMENT_ONLY"),
                               (AT, "FI_SHADOW_BOOK_MISSING", "PARTIAL_CHECK")]:
        row, = [r for r in debt.evaluate({}, at) if r["instrument"] == KEY[0] and r["basis"] == debt.OBSERVED]
        review = row["detail"]["investment_review"]
        assert row["state"] == "HOLD" and row["reason"] == reason and not row["events"]
        assert review["status"] == status and not review["entry_authority"] and not review["coupon_cash_booked"]


def test_w10_requires_exact_identity_and_still_defers_to_live_controls(catalog):
    record(catalog, candidate(*KEY[:2]), cajaValoresCode=9432)
    mapping = active_map(catalog)
    metadata = debt._coverage_at(AT)[KEY]["record"]["financial_contract_v17"]
    source = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))
    source["raw"] = {"financial_contract_v17": metadata}
    assert _scan_row(KEY, source, mapping, BEFORE, {}, {})["reason"] == GAP
    result = _scan_row(KEY, source, mapping, AT, {}, {})
    assert result["sector"] == "SOBERANO_ARGENTINA" and result["entry"] == "REQUIRES_LIVE_GATES"
    assert result["missing"] == "ISSUER_TERMS_AND_CURRENT_BOOK"
    assert _scan_row(KEY, {**source, "raw": {}}, mapping, AT, {}, {})["reason"] == "FI_MODEL_CONTRACT_UNVERIFIED"


@pytest.mark.parametrize("defect", ["prior", "asset", "timestamp", "market", "unit", "lot", "issuer"])
def test_recovery_rejects_wrong_identity_basis_time_or_prior(tmp_path, defect):
    prior = json.loads(debt.ADAPTIVE_FILE.read_bytes())
    parts = json.loads((FIXTURES / "S26F7.json").read_bytes())
    if defect == "prior":
        row, = [row for row in prior["instruments"] if row.get("reason") == GAP]
        row["public_receipt_sha256"] = "b" * 64
    elif defect == "asset":
        parts[0]["term"] = "T0"
    elif defect == "timestamp":
        parts[3]["trade"]["timestamp"] = (AT + timedelta(microseconds=1)).isoformat()
    elif defect == "market":
        parts[3]["market"] = "OTHER"
    elif defect == "unit":
        del parts[3]["unit_price"]
    elif defect == "lot":
        parts[3]["trade"]["units_per_lot"] = 1
    else:
        parts[1]["yields"]["rate"] = .022
    (tmp_path / "S26F7.json").write_text(json.dumps(parts))
    (tmp_path / "S26F7.utc").write_text(AT.isoformat())
    with pytest.raises(ValueError):
        supplement(prior, tmp_path, recover_quote=True)
