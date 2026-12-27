"""Dated Treasury controls. A single fixed payment and an indexed estimate cannot be swapped."""
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

import pytest

import rc6_fixed_income_paper_contract as native_debt
import rc6_fixed_income_paper_issuer as native_issuer
from rc6_fixed_income_paper_model import nominal_terms, policy_digest
from rc6_iol_debt_receipts import dated_reference
from rc6_shadow_runtime import debt_execution as debt, debt_issuer as issuer
from rc6_trader_dashboard.family_execution import REASONS
from tests.test_rc6_universe_contract_receipts import spec

SOURCE = Path(__file__).parent / "fixtures" / "iol_debt_receipts_20261215"
FIXED = ("S29E7", "LETRAS", "BYMA", "ARS", "A-24HS")
INDEXED = ("X29E7", *FIXED[1:])
CUT = datetime.fromisoformat((SOURCE / "S29E7.utc").read_text().strip())
EARLIER = CUT - timedelta(microseconds=1)
GAP = "FI_SHADOW_IOL_FLOW_SINGLE_PAYMENT_UNVERIFIED"
CER = "FI_SHADOW_PROVIDER_CER_PAYMENT_UNVERIFIED"


def test_rebuild_review_from_public_receipts_and_compare_both_units():
    raw = (SOURCE / "S29E7.json").read_bytes()
    frozen = dated_reference(FIXED, raw, CUT.isoformat())
    assert frozen["public_receipt_sha256"] == sha256(raw).hexdigest()
    assert debt._coverage_at(CUT)[FIXED] == {**frozen, "schedule_sha256": debt.LECAP_SHA256}
    for path, digest in ((issuer.DEC15_FILE, issuer.DEC15_SHA256), (debt.LECAP_FILE, debt.LECAP_SHA256)):
        assert sha256(path.read_bytes()).hexdigest() == digest
        assert json.loads(path.read_bytes())["entry_authority"] is False
    ref = issuer.single_payment(FIXED, CUT)
    assert ref["days_30_360"] == 149 and not ref["entry_authority"]
    assert issuer.single_payment(FIXED, datetime.fromisoformat(ref["known_at"]) - timedelta(microseconds=1)) is None
    assert issuer.single_payment((*FIXED[:4], "INMEDIATA"), CUT) is None
    assert issuer.single_payment(INDEXED, CUT) is None
    with pytest.raises(ValueError, match=GAP):
        nominal_terms(FIXED, spec(FIXED), EARLIER, snapshot={})
    terms = nominal_terms(FIXED, spec(FIXED), CUT, snapshot={})
    assert terms["reference"] == debt.LECAP_SHA256 + ":S29E7"
    assert terms["issuer_check"]["digest"] == issuer.DEC15_SHA256
    assert not terms["issuer_check"]["entry_authority"] and terms["lot"] == 100
    payment, = terms["flows"]
    assert abs(Decimal(payment["amount"]) - ref["final_per_vn"]) <= Decimal("1e-12")
    assert payment["payment_date"] == ref["maturity"] == "2027-01-29"
    assert payment["currency"] == "ARS"


@pytest.mark.parametrize("defect", ["tem", "issue", "ccy", "amount", "other", "clock"])
def test_mismatched_payment_never_fills_a_gap(defect):
    data = json.loads((SOURCE / "S29E7.json").read_bytes())
    if defect == "tem":
        data[1]["yields"]["rate"] = .021
    elif defect == "issue":
        data[1]["calculation_inputs"]["issue_date"] = "2026-08-14"
    elif defect == "ccy":
        data[2]["payment_currency"] = "USD"
    elif defect == "amount":
        data[2]["total_to_collect"] += 1
    elif defect == "other":
        data[2]["ticker"] = "X29E7"
    else:
        data[2]["calculation_date"] = (CUT + timedelta(microseconds=1)).isoformat()
    with pytest.raises(ValueError):
        dated_reference(FIXED, json.dumps(data).encode(), CUT.isoformat())


def test_distinct_explanations_without_entry_or_cash():
    with pytest.raises(ValueError, match=CER):
        nominal_terms(INDEXED, spec(INDEXED), CUT, snapshot={})
    assert "CER" in REASONS[CER]
    rows = {r["instrument"]: r for r in debt.evaluate({}, CUT) if r["basis"] == debt.OBSERVED}
    for name, reason in (("S29E7", "FI_SHADOW_BOOK_MISSING"), ("X29E7", CER)):
        r = rows[name]
        assert r["state"] == "HOLD" and not r["events"] and r["reason"] == reason
        evidence = r["detail"]["investment_review"]
        assert not evidence["coupon_cash_booked"] and not evidence["entry_authority"]
        assert evidence["issuer_reference_sha256"] == issuer.DEC15_SHA256
        if name == "X29E7":
            assert evidence["payment_basis"] == "CER_INDEXED"
            assert evidence["next_payment_per_vn"] is None
            assert "CER" in evidence["risk"]


@pytest.mark.parametrize("native,shadow,attr", [
    (native_issuer, issuer, "DEC15_SHA256"), (native_debt, debt, "LECAP_SHA256")])
def test_policy_binds_issuer_and_schedule(monkeypatch, native, shadow, attr):
    original = policy_digest()
    assert getattr(native, attr) == getattr(shadow, attr)
    monkeypatch.setattr(shadow, attr, "a" * 64)
    assert policy_digest() == original  # observational policy has no PAPER authority
    monkeypatch.setattr(native, attr, "a" * 64)
    assert policy_digest() != original  # native policy still binds the exact digest
