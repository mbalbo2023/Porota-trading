"""Actual provider-format fixture through REST, owner IPC and native writers.

The captured fixture is the CONNECTED_IOL_NORMALIZED_RESPONSE, not a claim
that it is the rejected Droplet HTTP body. Only the HTTP transport is stubbed.
Identity comes from independent native asset responses, never from a bar alias.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_fund_nav_history import observed_history
from rc6_fund_paper_runtime import _native_source
from rc6_iol_daily_bar import (DAILY_BAR_POLICY_VERSION, daily_bar_clock, normalization_diagnostic,
                               valid_normalization_diagnostic)
from scripts.rc6_learning_release_refresh import _fci_metadata
from tests.test_rc6_iol_migration_offhost import GGAL, _scheduled_reference_clients, iol_gateway
from tests.test_rc6_iol_native_fund_history import setup_collector


AT = datetime.fromisoformat("2026-12-08T23:15:00+00:00")
FIXTURE = Path(__file__).parent / "fixtures/iol_connected_daily_history_20261208.json"
PROVIDER = json.loads(FIXTURE.read_text())


def native_rows(symbol):
    assert PROVIDER["scope"] == "CONNECTED_IOL_NORMALIZED_RESPONSE_NOT_DROPLET_WIRE"
    return deepcopy(next(item["result"]["bars"] for item in PROVIDER["samples"] if item["symbol"] == symbol))


@pytest.mark.parametrize("symbol,close", [("IOLCAMA", "12.815083"), ("ADBARFA", "6.395641")])
def test_connected_native_rows_reach_owner_writer_and_joint_nav_terms_without_fabricated_ohlc(
        iol_gateway, tmp_path, monkeypatch, symbol, close):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, symbol)
    rows = native_rows(symbol)
    assert all(row["open"] == row["high"] == row["low"] == row["volume"] == 0 for row in rows)
    transport.responses["bars"] = {**args, "currency": "ARS", "bars": rows, "total_bars": len(rows)}
    result = tick(AT, funds_only=True)
    actual = json.loads((tmp_path / "iol_family_reference_latest.json").read_text())
    assert actual == result
    assert actual["fci_nav_reads"][symbol]["state"] == "BARS_OBSERVED"
    history = actual["fci_nav_histories"][symbol]
    marks = observed_history(history, symbol, "ARS", AT)
    assert list(marks) == ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    assert marks["2026-12-04"]["nav"] == close
    assert marks["2026-12-04"]["known_at"] == AT.isoformat()
    assert datetime.fromisoformat(marks["2026-12-04"]["provider_bar_at"]).timestamp() == rows[-1]["time"]
    assert transport.calls == ["token", symbol, "bars"]
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    summary = _fci_metadata(SimpleNamespace(path=str(tmp_path / "native.db")), AT)
    assert summary["required_nav_ready"] == summary["dated_terms_ready"] == 1
    assert summary["paper_entry_authority"] is False
    source = _native_source(actual, symbol, AT)
    assert source["mark"]["nav"] == close and source["redemption_terms"]["business_days"] >= 0
    assert source["paper_policy"]["nav_reference_model"] == "LAST_KNOWN_NAV_PAPER_MODEL"


@pytest.mark.parametrize("bad", ["alias", "date", "timezone", "nan", "boolean", "future", "conflict", "identity"])
def test_bad_native_rows_fail_closed_and_keep_sanitized_specific_diagnostics(
        iol_gateway, tmp_path, bad):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, "IOLCAMA")
    rows = native_rows("IOLCAMA")
    first = rows[0]
    if bad == "alias":
        first["timestamp"] = first["time"] + 1
        first["datetime"] = datetime.fromtimestamp(first["time"], timezone.utc).isoformat()
    elif bad == "date":
        first["date"] = "2026-12-02"
    elif bad == "timezone":
        first["datetime"] = datetime.fromtimestamp(first["time"], timezone.utc).replace(tzinfo=None).isoformat()
    elif bad == "nan":
        first["time"] = float("nan")
    elif bad == "boolean":
        first["time"] = True
    elif bad == "future":
        first.update(date="2026-12-09", time=int((AT + timedelta(days=1)).timestamp()))
    elif bad == "conflict":
        rows.append({**first, "close": first["close"] + 1})
    else:
        first["currency"] = "USD"
    # Unknown keys/strings must not escape through the error diagnostic.
    first["Authorization"] = "PRIVATE_DO_NOT_EXPORT"
    raw = {**args, "currency": "ARS", "bars": rows, "total_bars": len(rows), "account_id": "PRIVATE_ACCOUNT"}
    transport.responses["bars"] = raw
    actual = tick(AT, funds_only=True)
    read = actual["fci_nav_reads"]["IOLCAMA"]
    assert read["state"] == "READ_FAILED" and read["stage"] == "DAILY_BARS"
    diagnostic = read["normalization_diagnostic"]
    assert valid_normalization_diagnostic(diagnostic)
    assert diagnostic["specific_validation_reason"].startswith(("IOL_DAILY_", "FCI_DAILY_"))
    if bad == "nan":
        assert diagnostic["response_sha256"] is None
    assert diagnostic["row_count"] == len(rows)
    serialized = json.dumps(diagnostic)
    assert "PRIVATE" not in serialized and "Authorization" not in serialized and "account_id" not in serialized
    assert "fci_nav_histories" not in actual or "IOLCAMA" not in actual["fci_nav_histories"]
    assert actual == json.loads((tmp_path / "iol_family_reference_latest.json").read_text())


def test_owner_bound_error_diagnostic_cannot_be_substituted_by_an_ipc_response(iol_gateway, monkeypatch):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    transport.now = AT
    raw = {"symbol": "GGAL", "market": "BCBA", "total_bars": 1,
           "bars": [{"time": 1796429968, "date": "2026-12-03", "close": 10}]}
    transport.responses["bars"] = raw
    original = collector._request
    def change(packet, **kwargs):
        value = original(packet, **kwargs)
        if value.get("normalization_diagnostic"):
            value["normalization_diagnostic"]["specific_validation_reason"] = "IOL_CHANGED_VALIDATION_REASON"
        return value
    monkeypatch.setattr(collector, "_request", change)
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RECEIPT_UNVERIFIED"):
        collector.call("get_daily_eod_reference", {"symbol": "GGAL", "market": "BCBA", "session": "2026-12-04"})


@pytest.mark.parametrize("fault", ["zero_ohlc", "clock_alias"])
def test_eod_real_owner_writer_retains_strict_ohlc_and_specific_failed_read_reason(
        iol_gateway, tmp_path, monkeypatch, fault):
    import rc6_iol_daily_eod as eod
    from tests.test_rc6_iol_daily_eod import database
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    path = database(tmp_path, monkeypatch, keys=(GGAL,))
    transport.now = AT
    row = {"time": 1796429968, "date": "2026-12-04", "close": 100,
           "open": 100, "high": 101, "low": 99, "volume": 10}
    if fault == "zero_ohlc":
        row.update(open=0, high=0, low=0)
    else:
        row["date"] = "2026-12-03"
    transport.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "total_bars": 1, "bars": [row]}
    receipt = eod.collect(db_path=path, now=AT, client=collector, max_steps=1)
    assert receipt["verified_native_series"] == 0
    stored = json.loads(eod.receipt_path(path).read_text())
    entry = stored["entries"]["GGAL|BCBA"]
    assert entry["state"] == "HOLD" and entry["reason"] == "IOL_EOD_DAILY_BARS_UNVERIFIED"
    assert valid_normalization_diagnostic(entry["normalization_diagnostic"])
    assert entry["normalization_diagnostic"]["specific_validation_reason"] == (
        "IOL_EOD_BAR_NUMBER_UNVERIFIED" if fault == "zero_ohlc" else "IOL_DAILY_BAR_DATE_EPOCH_MISMATCH")


def test_eod_actual_transport_clock_profile_still_requires_full_native_ohlc(iol_gateway, tmp_path, monkeypatch):
    import rc6_iol_daily_eod as eod
    from tests.test_rc6_iol_daily_eod import database
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    path = database(tmp_path, monkeypatch, keys=(GGAL,))
    transport.now = AT
    rows = native_rows("GGAL")
    transport.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "total_bars": 1, "bars": rows}
    receipt = eod.collect(db_path=path, now=AT, client=collector, max_steps=1)
    assert receipt["verified_native_series"] == 1
    stored = json.loads(eod.receipt_path(path).read_text())
    capture = stored["entries"]["GGAL|BCBA"]["capture"]
    assert capture["bar"]["provider_bar_at"] == datetime.fromtimestamp(rows[0]["time"], timezone.utc).isoformat()
    assert capture["bar"]["close"] == "4802.5"
    assert capture["settlement"] == "UNREPORTED" and capture["density_authority"] is False


@pytest.mark.parametrize("epoch", [True, float("nan"), float("inf"), 10**1000])
def test_clock_rejects_boolean_nonfinite_and_unrepresentable_epochs(epoch):
    with pytest.raises(ValueError, match="IOL_DAILY_BAR_EPOCH_UNVERIFIED"):
        daily_bar_clock({"time": epoch, "date": "2026-12-04"})


def test_legacy_fractional_clock_keeps_exact_precision_and_does_not_add_a_tolerance():
    stamp = datetime.fromisoformat("2026-12-04T21:00:00.123456+00:00")
    row = {"timestamp": stamp.timestamp(), "datetime": stamp.isoformat()}
    assert daily_bar_clock(row) == stamp
    with pytest.raises(ValueError, match="IOL_DAILY_BAR_DATETIME_EPOCH_MISMATCH"):
        daily_bar_clock({**row, "timestamp": int(stamp.timestamp())})


def test_diagnostic_shape_is_bounded_and_rejects_injected_fields_or_nonboolean_flags():
    diagnostic = normalization_diagnostic({"bars": [], "total_bars": 0, "secret": "PRIVATE"}, "PRIVATE_ERROR_TEXT")
    assert valid_normalization_diagnostic(diagnostic)
    assert len(json.dumps(diagnostic)) < 4096 and "PRIVATE" not in json.dumps(diagnostic)
    assert not valid_normalization_diagnostic({**diagnostic, "extra": "PRIVATE"})
    broken = deepcopy(diagnostic)
    broken["clock_flags"]["clock_profile"] = []
    assert not valid_normalization_diagnostic(broken)


@pytest.mark.parametrize("old_policy", [None, "rc6.iol.daily-bar-clock.v1"])
def test_upgrade_retries_old_normalization_failure_once_then_keeps_current_policy_negative_cache(
        iol_gateway, tmp_path, old_policy):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, "IOLCAMA")
    path = tmp_path / "iol_family_reference_latest.json"
    prior = json.loads(path.read_text())
    old = {"symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS", "stage": "DAILY_BARS",
           "state": "READ_FAILED", "reason": "IOL_FUND_DAILY_BARS_UNVERIFIED",
           "attempted_at": (AT - timedelta(minutes=1)).isoformat()}
    if old_policy is not None:
        old["normalization_policy"] = old_policy
    prior["fci_nav_reads"] = {"IOLCAMA": old}
    path.write_text(json.dumps(prior))
    rows = native_rows("IOLCAMA")
    rows[0]["date"] = "2026-12-02"  # Still a genuinely invalid provider row.
    transport.responses["bars"] = {**args, "currency": "ARS", "bars": rows, "total_bars": len(rows)}
    upgraded = tick(AT, funds_only=True)
    failed = upgraded["fci_nav_reads"]["IOLCAMA"]
    assert transport.calls == ["token", "IOLCAMA", "bars"]
    assert failed["state"] == "READ_FAILED" and failed["normalization_policy"] == DAILY_BAR_POLICY_VERSION
    assert failed["normalization_diagnostic"]["specific_validation_reason"] == "IOL_DAILY_BAR_DATE_EPOCH_MISMATCH"
    again = tick(AT + timedelta(minutes=1), funds_only=True)
    assert again["fci_nav_reads"]["IOLCAMA"] == failed
    assert transport.calls == ["token", "IOLCAMA", "bars"]


def test_validator_upgrade_does_not_reset_native_404_or_other_failure_and_future_clock_guards():
    from rc6_iol_family_reference import _fund_retry_pending
    base = {"state": "READ_FAILED", "stage": "DAILY_BARS", "reason": "IOL_FUND_DAILY_BARS_UNVERIFIED",
            "attempted_at": (AT - timedelta(minutes=1)).isoformat()}
    assert not _fund_retry_pending(base, AT)
    assert _fund_retry_pending({**base, "normalization_policy": DAILY_BAR_POLICY_VERSION}, AT)
    assert not _fund_retry_pending({**base, "normalization_policy": DAILY_BAR_POLICY_VERSION}, AT + timedelta(hours=1))
    assert _fund_retry_pending({**base, "state": "HISTORY_NOT_FOUND"}, AT)
    assert _fund_retry_pending({**base, "state": "SYMBOL_NOT_FOUND", "stage": "ASSET_INFO"}, AT)
    assert _fund_retry_pending({**base, "stage": "ASSET_INFO"}, AT)
    assert _fund_retry_pending({**base, "reason": "FCI_DAILY_HISTORY_IDENTITY_CHANGED"}, AT)
    assert not _fund_retry_pending({**base, "reason": "IOL_GATEWAY_RATE_HOLD"}, AT)
    with pytest.raises(ValueError, match="FCI_DAILY_HISTORY_CAPTURE_REWIND"):
        _fund_retry_pending({**base, "attempted_at": (AT + timedelta(seconds=1)).isoformat()}, AT)


def rewrite_eod_entry(eod, path, **updates):
    location = eod.receipt_path(path)
    stored = json.loads(location.read_text())
    stored["entries"]["GGAL|BCBA"].update(updates)
    stored["receipt_sha256"] = eod.digest({k: v for k, v in stored.items() if k != "receipt_sha256"})
    location.write_text(json.dumps(stored))


@pytest.mark.parametrize("old_policy", [None, "rc6.iol.daily-bar-clock.v1"])
@pytest.mark.parametrize("old_reason", ["IOL_GATEWAY_MARKET_PAYLOAD_INVALID", "IOL_EOD_DAILY_BARS_UNVERIFIED"])
def test_eod_upgrade_retries_only_old_normalization_failure_once_under_the_same_owner(
        iol_gateway, tmp_path, monkeypatch, old_policy, old_reason):
    import rc6_iol_daily_eod as eod
    from tests.test_rc6_iol_daily_eod import database
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    path = database(tmp_path, monkeypatch, keys=(GGAL,))
    transport.now = AT
    rows = native_rows("GGAL")
    rows[0]["date"] = "2026-12-03"
    transport.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "total_bars": 1, "bars": rows}
    first = eod.collect(db_path=path, now=AT, client=collector, max_steps=1)
    assert first["verified_native_series"] == 0 and transport.calls == ["token", "GGAL", "bars"]
    rewrite_eod_entry(eod, path, reason=old_reason, normalization_policy=old_policy)
    # A real previous checkpoint keeps the same cohort and a future retry
    # deadline. A parser upgrade invalidates only that parser's rejection.
    transport.now = AT + timedelta(minutes=1)
    upgraded = eod.collect(db_path=path, now=transport.now, client=collector, max_steps=1)
    assert upgraded["attempted_this_run"] == 1 and upgraded["verified_native_series"] == 0
    assert transport.calls == ["token", "GGAL", "bars", "GGAL", "bars"]
    held = json.loads(eod.receipt_path(path).read_text())["entries"]["GGAL|BCBA"]
    assert held["normalization_policy"] == DAILY_BAR_POLICY_VERSION
    assert held["reason"] == "IOL_EOD_DAILY_BARS_UNVERIFIED"
    transport.now += timedelta(minutes=1)
    again = eod.collect(db_path=path, now=transport.now, client=collector, max_steps=1)
    assert again["attempted_this_run"] == 0 and again["verified_native_series"] == 0
    assert json.loads(eod.receipt_path(path).read_text())["entries"]["GGAL|BCBA"] == held
    assert transport.calls == ["token", "GGAL", "bars", "GGAL", "bars"]


@pytest.mark.parametrize("reason,state", [("IOL_HTTP_404_GET_DAILY_EOD_REFERENCE", "HOLD"),
                                         ("IOL_GATEWAY_RATE_HOLD", "DEFERRED"),
                                         ("IOL_EOD_NO_NATIVE_BAR_RETURNED", "NO_BARS_RETURNED")])
def test_eod_parser_upgrade_does_not_bypass_other_source_retry_deadlines(
        iol_gateway, tmp_path, monkeypatch, reason, state):
    import rc6_iol_daily_eod as eod
    from tests.test_rc6_iol_daily_eod import database
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    path = database(tmp_path, monkeypatch, keys=(GGAL,))
    transport.now = AT
    transport.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "total_bars": 1,
                                   "bars": [{"time": 1796418003, "date": "2026-12-03", "close": 10}]}
    eod.collect(db_path=path, now=AT, client=collector, max_steps=1)
    rewrite_eod_entry(eod, path, reason=reason, state=state, normalization_policy=None)
    previous = list(transport.calls)
    transport.now += timedelta(minutes=1)
    result = eod.collect(db_path=path, now=transport.now, client=collector, max_steps=1)
    assert result["attempted_this_run"] == 0 and transport.calls == previous


def test_eod_parser_upgrade_does_not_requery_an_already_valid_native_capture(iol_gateway, tmp_path, monkeypatch):
    import rc6_iol_daily_eod as eod
    from tests.test_rc6_iol_daily_eod import database
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    path = database(tmp_path, monkeypatch, keys=(GGAL,))
    transport.now = AT
    transport.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "total_bars": 1, "bars": native_rows("GGAL")}
    first = eod.collect(db_path=path, now=AT, client=collector, max_steps=1)
    assert first["verified_native_series"] == 1
    rewrite_eod_entry(eod, path, normalization_policy="rc6.iol.daily-bar-clock.v1")
    previous = list(transport.calls)
    transport.now += timedelta(minutes=1)
    result = eod.collect(db_path=path, now=transport.now, client=collector, max_steps=1)
    assert result["attempted_this_run"] == 0 and result["verified_native_series"] == 1
    assert transport.calls == previous
