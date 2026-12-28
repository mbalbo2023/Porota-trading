"""One causal NAV policy for capture due dates, PAPER entry and release display."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rc6_fund_nav_history import (NATIVE_NAV_REFERENCE_POLICY, daily_read_due, latest_eligible_nav,
                                 market_capture, observed_history, required_valuation_date)
from rc6_fund_paper_runtime import _latest_native_mark
from rc6_iol_daily_bar import normalization_diagnostic
from rc6_iol_family_reference import _fund_due
from scripts.rc6_learning_release_refresh import _fci_metadata


AT = datetime.fromisoformat("2026-12-08T16:00:00+00:00")
SYMBOL = "IOLCAMA"


def mark(day, *, known=None, native=None):
    native = native or datetime.fromisoformat(day + "T12:00:00-03:00")
    return {"valuation_date": day, "nav": "12.825083", "provider_bar_at": native.isoformat(),
            "known_at": (known or AT - timedelta(hours=1)).isoformat(),
            "reference": "a" * 64 + ":" + SYMBOL + ":" + day}


def reference():
    known = AT - timedelta(hours=1)
    native = datetime.fromisoformat("2026-12-07T12:00:00-03:00")
    asset = {"symbol": SYMBOL, "market": "BCBA", "type": "FCI", "currency": "ARS", "description": "IOL Cash Management"}
    raw = {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS", "total_bars": 1,
           "bars": [{"timestamp": native.timestamp(), "datetime": native.isoformat(), "close": "12.825083"}]}
    history = market_capture(asset, raw, date(2026, 11, 28), date(2026, 12, 7), received_at=known)
    return {"schema": "rc6-iol-family-reference-v1", "source": "IOL_REST", "real_money_authorized": False,
            "decision_effect": "OBSERVE_ONLY", "fci_asset_references": {SYMBOL: {
                "asset": SYMBOL, "market": "BCBA", "currency": "ARS", "transport": "IOL_REST",
                "description": asset["description"], "observed_at": known.isoformat()}},
            "fci_nav_histories": {SYMBOL: history}, "fci_nav_reads": {SYMBOL: {
                "symbol": SYMBOL, "market": "BCBA", "currency": "ARS", "state": "BARS_OBSERVED",
                "response_sha256": history["last_response_sha256"], "attempted_at": history["last_read_at"]}}}


def test_dec7_only_native_nav_is_accepted_by_due_runtime_and_release_without_dec4_bar(tmp_path, monkeypatch):
    ref = reference()
    history = ref["fci_nav_histories"][SYMBOL]
    assert set(history["marks"]) == {"2026-12-07"}
    floor = required_valuation_date(AT)
    assert floor == date(2026, 12, 4)
    marks = observed_history(history, SYMBOL, "ARS", AT)
    selected = latest_eligible_nav(marks, AT)
    assert selected is marks["2026-12-07"]
    assert _latest_native_mark(marks, floor, AT) is selected
    assert not daily_read_due(history, AT + timedelta(hours=3))
    assert not _fund_due(ref, SYMBOL, {("ARS", None)}, AT)
    root = tmp_path / "market"
    root.mkdir()
    (root / "iol_family_reference_latest.json").write_text(json.dumps(ref))
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(root))
    summary = _fci_metadata(SimpleNamespace(path=str(tmp_path / "paper.db")), AT)
    assert summary["native_assets"] == summary["nav_histories"] == summary["required_nav_ready"] == 1
    assert summary["dated_terms_ready"] == 1
    assert summary["minimum_nav_date"] == summary["required_nav_date"] == "2026-12-04"
    assert summary["availability"] == "AVAILABLE" and summary["availability_scope"] == "CAUSAL_NATIVE_NAV_ONLY"
    assert summary["paper_entry_authority"] is False
    assert summary["nav_reference_policy"] == NATIVE_NAV_REFERENCE_POLICY
    assert summary["nav_reference_evaluated_at"] == AT.isoformat()
    row = summary["symbols"][0]
    assert row["nav_freshness"] == "REQUIRED_NAV_AVAILABLE"
    assert row["selected_native_nav_date"] == row["latest_nav_date"] == "2026-12-07"
    assert row["selected_native_nav_known_at"] == row["nav_known_at"] == selected["known_at"]
    assert row["last_read_at"] == history["last_read_at"]


@pytest.mark.parametrize("bad", ["same_day", "future_day", "future_known", "conflict", "stale"])
def test_selector_does_not_replace_eligible_floor_with_noncausal_or_conflicting_nav(bad):
    floor = mark("2026-12-04")
    candidate = mark("2026-12-07")
    if bad == "same_day":
        candidate = mark("2026-12-08", native=AT - timedelta(hours=2))
    elif bad == "future_day":
        candidate = mark("2026-12-09", known=AT + timedelta(days=2))
    elif bad == "future_known":
        candidate["known_at"] = (AT + timedelta(seconds=1)).isoformat()
    elif bad == "conflict":
        candidate["conflict_known_at"] = (AT - timedelta(seconds=1)).isoformat()
    else:
        candidate = mark("2026-12-03")
    marks = {floor["valuation_date"]: floor, candidate["valuation_date"]: candidate}
    assert latest_eligible_nav(marks, AT) is floor
    assert latest_eligible_nav({candidate["valuation_date"]: candidate}, AT) is None


def test_future_conflict_does_not_retroactively_erase_first_known_value():
    first = mark("2026-12-07")
    first["conflict_known_at"] = (AT + timedelta(seconds=1)).isoformat()
    assert latest_eligible_nav({"2026-12-07": first}, AT) is first
    assert latest_eligible_nav({"2026-12-07": first}, AT + timedelta(seconds=1)) is None


def test_an_explicit_minimum_can_tighten_but_cannot_weaken_the_model_age_floor():
    stale, newer = mark("2026-12-03"), mark("2026-12-07")
    marks = {"2026-12-03": stale, "2026-12-07": newer}
    assert latest_eligible_nav(marks, AT, minimum_date=date(2026, 12, 1)) is newer
    assert latest_eligible_nav(marks, AT, minimum_date=date(2026, 12, 8)) is None
    with pytest.raises(ValueError, match="FCI_NAV_REFERENCE_FLOOR_INVALID"):
        latest_eligible_nav(marks, AT, minimum_date="2026-12-01")


@pytest.mark.parametrize("fault", ["native_date", "valuation_date", "native_after_known", "negative_nav"])
def test_selector_rejects_incoherent_provenance_instead_of_manufacturing_a_date(fault):
    value = mark("2026-12-07")
    if fault == "native_date":
        value["provider_bar_at"] = "2026-12-06T12:00:00-03:00"
    elif fault == "valuation_date":
        value["valuation_date"] = "2026-12-06"
    elif fault == "native_after_known":
        value["known_at"] = "2026-12-06T12:00:00-03:00"
    else:
        value["nav"] = "-1"
    with pytest.raises(ValueError):
        latest_eligible_nav({"2026-12-07": value}, AT)


def test_nav_availability_does_not_authorize_a_symbol_with_unpublished_redemption_terms(tmp_path, monkeypatch):
    ref = reference()
    symbol = "BAVPESA"
    for section in ("fci_asset_references", "fci_nav_histories", "fci_nav_reads"):
        value = ref[section].pop(SYMBOL)
        ref[section][symbol] = value
        if "asset" in value:
            value["asset"] = symbol
        if "symbol" in value:
            value["symbol"] = symbol
        if "marks" in value:
            for row in value["marks"].values():
                row["reference"] = row["reference"].replace(SYMBOL, symbol)
    (tmp_path / "iol_family_reference_latest.json").write_text(json.dumps(ref))
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    result = _fci_metadata(SimpleNamespace(path=str(tmp_path / "paper.db")), AT)
    assert result["required_nav_ready"] == 1 and result["availability"] == "AVAILABLE"
    assert result["dated_terms_ready"] == 0 and result["symbols"][0]["dated_terms_ready"] is False
    assert result["paper_entry_authority"] is False


def release_symbol(tmp_path, monkeypatch, ref, at):
    (tmp_path / "iol_family_reference_latest.json").write_text(json.dumps(ref))
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    summary = _fci_metadata(SimpleNamespace(path=str(tmp_path / "paper.db")), at)
    assert summary["paper_entry_authority"] is False
    return summary["symbols"][0]


def test_nav_attempt_conflict_does_not_refresh_accepted_history_or_pick_majority(tmp_path, monkeypatch):
    ref = reference()
    ref["fci_nav_reads"][SYMBOL]["stage"] = "DAILY_BARS"
    previous = release_symbol(tmp_path, monkeypatch, ref, AT)
    assert previous["nav_attempt_at"] == previous["last_read_at"]
    assert previous["nav_attempt_state"] == previous["last_read_state"] == "BARS_OBSERVED"
    at = AT + timedelta(days=5)
    asset = ref["fci_asset_references"][SYMBOL]
    asset["observed_at"] = (at - timedelta(minutes=1)).isoformat()
    day = date(2026, 12, 11)
    stamps = [datetime.fromisoformat(f"{day}T{hour}:00:00-03:00") for hour in (19, 20, 21)]
    raw = {"symbol": SYMBOL, "market": "BCBA", "total_bars": 3,
           "bars": [{"datetime": stamp.isoformat(), "timestamp": int(stamp.timestamp()), "close": nav}
                    for stamp, nav in zip(stamps, (10, 11, 11))]}
    with pytest.raises(ValueError, match="FCI_DAILY_NAV_CONFLICTING_SAME_DATE") as exc:
        market_capture(dict(asset, symbol=SYMBOL, type="FCI"), raw, day, day, received_at=at)
    ref["fci_nav_reads"][SYMBOL] = {
        "symbol": SYMBOL, "market": "BCBA", "currency": "ARS", "stage": "DAILY_BARS", "state": "READ_FAILED",
        "attempted_at": at.isoformat(), "reason": "IOL_FUND_DAILY_BARS_UNVERIFIED",
        "normalization_diagnostic": normalization_diagnostic(raw, str(exc.value))}
    row = release_symbol(tmp_path, monkeypatch, ref, at)
    assert row["nav_freshness"] == "NAV_STALE" and row["selected_native_nav_date"] is None
    assert row["last_read_state"] == "BARS_OBSERVED" and row["latest_nav_date"] == "2026-12-07"
    assert row["last_read_at"] == previous["last_read_at"] and row["nav_known_at"] == previous["nav_known_at"]
    assert row["nav_attempt_at"] == at.isoformat() and row["nav_attempt_state"] == "READ_FAILED"
    assert row["nav_attempt_stage"] == "DAILY_BARS"
    assert row["nav_attempt_reason"] == "FCI_DAILY_NAV_CONFLICTING_SAME_DATE"
    ref["fci_nav_reads"][SYMBOL]["normalization_diagnostic"]["specific_validation_reason"] = "PRIVATE_PROVIDER_DATA"
    row = release_symbol(tmp_path, monkeypatch, ref, at)
    assert row["nav_attempt_state"] == "READ_FAILED" and "nav_attempt_reason" not in row
    assert "PRIVATE_PROVIDER_DATA" not in json.dumps(row)


@pytest.mark.parametrize("change", [None, {"currency": "USD"}, {"market": "FOREIGN"}, {"symbol": "OTHER"},
                                   {"state": "UNTRUSTED"}, {"stage": "ASSET_INFO"}, {"response_sha256": "0" * 64},
                                   {"attempted_at": (AT + timedelta(seconds=1)).isoformat()},
                                   {"attempted_at": "2026-12-08T12:00:00", "state": "READ_FAILED"},
                                   {"attempted_at": (AT - timedelta(hours=2)).isoformat(), "state": "READ_FAILED"}])
def test_invalid_or_absent_nav_attempt_never_changes_dated_observations(tmp_path, monkeypatch, change):
    ref = reference()
    if change is None:
        del ref["fci_nav_reads"]
    else:
        ref["fci_nav_reads"][SYMBOL].update({"stage": "DAILY_BARS", **change})
    row = release_symbol(tmp_path, monkeypatch, ref, AT)
    assert not any(key.startswith("nav_attempt_") for key in row)
    assert row["nav_freshness"] == "REQUIRED_NAV_AVAILABLE" and row["last_read_state"] == "BARS_OBSERVED"


@pytest.mark.parametrize("start,sessions", [(date(2026, 12, 31), 1), (date(2026, 1, 1), -1)])
def test_native_fund_calendar_rejects_unaudited_year_with_current_reason(start, sessions):
    from rc6_fund_nav_history import business_date
    with pytest.raises(ValueError, match=r'^FCI_SETTLEMENT_CALENDAR_UNKNOWN$'):
        business_date(start, sessions)


def test_native_fund_calendar_rejects_unverified_valuation_date_with_current_reason():
    with pytest.raises(ValueError, match=r'^FCI_SETTLEMENT_CALENDAR_UNKNOWN$'):
        required_valuation_date(datetime(2027, 1, 5, 18, tzinfo=timezone.utc))


def test_native_fund_calendar_rejects_exhausted_search_with_current_reason(monkeypatch):
    import rc6_fund_nav_history as history
    monkeypatch.setattr(history, "es_dia_habil_operativo", lambda _: False)
    with pytest.raises(ValueError, match=r'^FCI_SETTLEMENT_CALENDAR_UNKNOWN$'):
        history.business_date(date(2026, 6, 1), 1)


def test_native_fund_calendar_valid_audited_schedule_is_preserved():
    from rc6_fund_nav_history import business_date
    assert business_date(date(2026, 12, 4), 1) == date(2026, 12, 9)
    assert required_valuation_date(AT) == date(2026, 12, 4)
