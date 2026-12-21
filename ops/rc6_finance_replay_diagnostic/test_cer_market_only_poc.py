from datetime import datetime, timedelta
from dataclasses import replace
from decimal import Decimal
import pytest
from cer_market_only_poc import KEY, CER_VETO, TZ, fixture_contract, fixture_receipt, diagnostic, demo
from rc6_shadow_runtime import debt_issuer


def eval_at(at=None, end=None, *, contract=None, raw=None, pin=None, **receipt):
    at = at or datetime(2026, 12, 18, 11, tzinfo=TZ)
    if raw is None and pin is None:
        raw, pin = fixture_receipt(**receipt)
    return diagnostic(KEY, contract or fixture_contract(), at, end or at+timedelta(hours=3),
                      entitlement_fixture=raw, fixture_sha256=pin)


def test_red_current_path_green_temporal_only_without_cash_or_forecast():
    expected = ["2026-12-17", "2026-12-18", "2026-12-21"]
    for row, day in zip(demo()["rows"], expected):
        assert row["legacy_gate"] == CER_VETO
        actual, control = row["actual_pinned_issuer_only"], row["synthetic_entitlement_control"]
        assert actual["reason"] == "CER_ENTITLEMENT_WINDOW_UNVERIFIED"
        assert actual["preliminary_settlement_precedes_maturity"]
        assert actual["sale_modeled_settlement_date"] == day == control["sale_modeled_settlement_date"]
        assert control["state"] == "WINDOW_MATH_PASS_SYNTHETIC_TEST_ONLY"
        assert not actual["window_math_passed"] and control["window_math_passed"]
        for result in (actual, control):
            assert not any(result[k] for k in ("entry_authority", "sell_authority", "payments_booked", "forecast_verified",
                                               "entitlement_authority", "real_routes_used", "real_orders_sent"))
            assert result["expected_net_exit"] is None
            assert result["issuer_profile"]["payment_amount"] is None
            assert result["issuer_profile"]["issuer_sha256"] == debt_issuer.DEC15_SHA256


@pytest.mark.parametrize("mutation, why", [
    ({"identity": ["OTHER", *KEY[1:]]}, "CER_ENTITLEMENT_IDENTITY_UNVERIFIED"),
    ({"issuer_sha256": "f"*64}, "CER_ENTITLEMENT_IDENTITY_UNVERIFIED"),
    ({"payment_currency":"USD"}, "CER_ENTITLEMENT_IDENTITY_UNVERIFIED"),
    ({"known_at":"2026-12-19T10:00:00+00:00"}, "CER_ENTITLEMENT_CLOCK_UNVERIFIED"),
    ({"schedule_complete":False}, "CER_SINGLE_PAYMENT_WINDOW_UNVERIFIED"),
    ({"payment_dates":["2026-12-18", "2027-01-29"]}, "CER_SINGLE_PAYMENT_WINDOW_UNVERIFIED"),
    ({"boundary":"2026-12-21"}, "CER_SETTLEMENT_OVERLAPS_ENTITLEMENT_WINDOW"),
    ({"market_end":"2026-12-21"}, "CER_SETTLEMENT_OVERLAPS_ENTITLEMENT_WINDOW"),
    ({"boundary":"2027-01-30"}, "CER_ENTITLEMENT_BOUNDARY_CONFLICT"),
    ({"schema":"UNVERIFIED_REAL"}, "CER_OFFHOST_FIXTURE_ONLY"),
    ({"technical_value":"108.17992125670425"}, "CER_ENTITLEMENT_FIXTURE_SCHEMA_INVALID"),
    ({"final_amount":"108.17992125670425"}, "CER_ENTITLEMENT_FIXTURE_SCHEMA_INVALID"),
])
def test_bad_or_unknown_entitlement_and_amount_fields_contain_no_authority(mutation, why):
    result = eval_at(**mutation)
    assert result["state"] == "HOLD" and result["reason"] == why and not result["entry_authority"]


def test_issuer_terms_must_already_be_public():
    at = datetime.fromisoformat(debt_issuer._registry()[KEY]["known_at"]) - timedelta(microseconds=1)
    assert eval_at(at=at)["reason"] == "CER_ISSUER_REFERENCE_NOT_KNOWN"


def test_exact_lot_and_settlement_variant_required():
    q = fixture_contract()
    assert eval_at(contract=replace(q, cash_multiplier=Decimal(".1")))["reason"] == "CER_LOT_UNIT_MISMATCH"
    assert eval_at(contract=replace(q, settlement="INMEDIATA"))["reason"] == "CER_EXACT_CONTRACT_REQUIRED"
    assert eval_at(contract=replace(q, currency="USD_MEP"))["reason"] == "CER_EXACT_CONTRACT_REQUIRED"


def test_native_unknown_2027_and_year_boundary_2026_fail_closed():
    assert eval_at(at=datetime(2027, 1, 4, 11, tzinfo=TZ))["reason"] == "CER_CALENDAR_YEAR_UNVERIFIED"
    assert eval_at(at=datetime(2026, 12, 30, 11, tzinfo=TZ))["reason"] == "CER_SETTLEMENT_CALENDAR_UNVERIFIED"


def test_closed_session_and_hard_deadline_are_not_review_clock():
    at = datetime(2026, 12, 18, 16, tzinfo=TZ)
    assert eval_at(at=at, end=at+timedelta(hours=2))["reason"] == "CER_SESSION_CLOSED"
    assert eval_at(at=at, end=at+timedelta(days=1))["reason"] == "CER_INTRADAY_HARD_DEADLINE_INVALID"
    assert eval_at(at=at, end=at)["reason"] == "CER_INTRADAY_HARD_DEADLINE_INVALID"


def test_fixture_digest_mismatch_and_missing_actual_authority_hold():
    raw, pin = fixture_receipt()
    assert eval_at(raw=raw+b" ", pin=pin)["reason"] == "CER_ENTITLEMENT_FIXTURE_DIGEST_MISMATCH"
    at = datetime(2026, 12, 18, 11, tzinfo=TZ)
    assert diagnostic(KEY, fixture_contract(), at, at+timedelta(minutes=30))["reason"] == "CER_ENTITLEMENT_WINDOW_UNVERIFIED"
