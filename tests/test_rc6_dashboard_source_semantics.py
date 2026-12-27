"""Postflight checks source values rather than merely opening twelve dialogs."""
from copy import deepcopy
import json
import sqlite3

import pytest

from em_validation_campaign_rc6 import MILESTONES
from rc6_validation_dynamic import pending_criteria
from scripts.rc6_dashboard_playwright_postdeploy import (
    criterion_source_contract, fci_source_receipt, milestone_source_contract, validate_fci_receipt_contract, validate_milestone_contract,
)


def test_fci_source_uses_the_exact_valid_event_alongside_old_truncated_events():
    at = "2026-12-09T15:39:21+00:00"
    event = {"evaluated_at": at, "state": "HOLD", "instrument_results": []}
    with sqlite3.connect(":memory:") as db:
        db.executescript("""CREATE TABLE paper_events(id INTEGER PRIMARY KEY, event_type, event_at, detail);
            CREATE INDEX idx_shadow_event_type_at_jd ON paper_events(event_type, julianday(event_at), id);""")
        db.executemany("INSERT INTO paper_events(event_type,event_at,detail) VALUES('FCI_PAPER_TICK',?,?)", (
            ("2026-12-09T15:38:00+00:00", '{"instrument_results": ['),
            ("2026-12-09T15:39:23+00:00", json.dumps(event)),
            ("2026-12-09T15:40:00+00:00", "[]"),
            ("2026-12-09T15:41:00+00:00", "x" * 32769),
        ))
        assert fci_source_receipt(db, at) == event
        assert fci_source_receipt(db, "2026-12-09T15:42:00+00:00") == {}
        db.execute("INSERT INTO paper_events(event_type,event_at,detail) VALUES('FCI_PAPER_TICK',?,?)",
                   (at, json.dumps(event)))
        assert fci_source_receipt(db, at) == {}


def test_milestone_source_comparison_preserves_zero_and_rejects_changed_source_or_missing_exit():
    snapshot = {"milestones": {milestone.code: {"criteria_evidence": pending_criteria(milestone)}
                               for milestone in MILESTONES}}
    snapshot["milestones"]["M2"]["context_evidence"] = {"iol_coverage": {
        "status": "OBSERVADO", "source": "market/iol_shadow_latest.json", "observed": 0, "target": 4,
        "extra_keys": 0, "missing_keys": 4}}
    expected = milestone_source_contract(snapshot)["M2"]
    assert expected["campaign-context"]["iol_coverage"]["observed"] == "0"
    assert expected["campaign-context"]["iol_coverage"]["extra_keys"] == "0"
    validate_milestone_contract("M2", deepcopy(expected), expected)
    for mutate in (
        lambda value: value["campaign-context"]["iol_coverage"].update(source="foreign-cache"),
        lambda value: value["campaign-context"]["iol_coverage"].update(observed="5"),
        lambda value: value["campaign-criterion"].pop("settlement"),
    ):
        bad = deepcopy(expected)
        mutate(bad)
        with pytest.raises(ValueError, match="DASHBOARD_MILESTONE_"):
            validate_milestone_contract("M2", bad, expected)
    missing_clock = deepcopy(expected)
    missing_clock["campaign-criterion"]["settlement"].update(status="VERIFICADO")
    with pytest.raises(ValueError, match="ATTRIBUTION_MISSING"):
        validate_milestone_contract("M2", missing_clock)
    assert "observed" not in criterion_source_contract({"status": "PENDIENTE", "observed": None})


def test_fci_zero_hold_is_valid_but_wrong_source_clock_policy_or_reason_is_rejected():
    expected = {"state": "HOLD", "code": "FCI_NATIVE_INVENTORY_EMPTY", "evaluated_at": "2026-12-08T18:10:00+00:00",
                "native_symbols": 0, "native_ars": 0, "mandated_classes": 0, "instrument_results": [],
                "paper_policy": "rc6.fci.native-paper-policy.v2"}
    actual = {"state": "HOLD", "code": expected["code"], "at": expected["evaluated_at"],
              "native": "0", "ars": "0", "mandates": "0", "instruments": [], "policy": expected["paper_policy"]}
    validate_fci_receipt_contract(actual, expected)
    for key in ("at", "code", "policy", "native"):
        bad = {**actual, key: "different"}
        with pytest.raises(ValueError, match="DASHBOARD_FCI_"):
            validate_fci_receipt_contract(bad, expected)

    expected.update(native_symbols=1, native_ars=1, instrument_results=[{
        "symbol": "FUND", "state": "HOLD", "code": "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING",
        "source": "IOL_REST_NATIVE_DAILY_NAV", "nav_valuation_date": "2026-12-04",
        "nav_known_at": "2026-12-05T13:00:00+00:00", "last_read_at": "2026-12-08T15:00:00+00:00",
        "redemption_business_days": 0, "redemption_known_at": "2026-12-05T14:00:00+00:00"}])
    item = expected["instrument_results"][0]
    actual.update(native="1", ars="1", instruments=[{
        "symbol": item["symbol"], "reason": item["code"], **{key: str(item[key]) for key in (
            "source", "nav_valuation_date", "nav_known_at", "last_read_at", "redemption_business_days", "redemption_known_at")}}])
    validate_fci_receipt_contract(actual, expected)
    actual["instruments"][0]["nav_known_at"] = actual["at"]
    with pytest.raises(ValueError, match="SOURCE_CLOCKS_MISMATCH"):
        validate_fci_receipt_contract(actual, expected)
