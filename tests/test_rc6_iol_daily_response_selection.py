"""Daily envelope selection; extra rows below are explicit synthetic cases.

Primary connected fixtures contain five FCI dates and one EOD bar, not the
Droplet's unexported extra rows. Census123 independently proves that the old
code rejected envelope cardinality before determining the requested dates.
Synthetic padding, duplicates and conflicts test each safe interpretation.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

import rc6_iol_daily_eod as eod
from rc6_fund_nav_history import market_capture, observed_history
from rc6_iol_daily_bar import DAILY_BAR_POLICY_VERSION, daily_bar_layout
from tests.test_rc6_iol_daily_eod import database
from tests.test_rc6_iol_migration_offhost import GGAL, _scheduled_reference_clients, iol_gateway
from tests.test_rc6_iol_native_fund_history import setup_collector


AT = datetime.fromisoformat("2026-12-08T23:15:00+00:00")
FIXTURE = json.loads((Path(__file__).parent / "fixtures/iol_exact_window_primary123.json").read_text())


def rows(symbol):
    sample = next(item for item in FIXTURE["queries"] if item["symbol"] == symbol)
    # Representation conversion is a test fixture, not purported raw wire.
    return [{**{key: row[key] for key in ("open", "high", "low", "close", "volume")},
             "timestamp": row["time"], "datetime": datetime.fromtimestamp(row["time"], timezone.utc).isoformat()}
            for row in sample["response"]["bars"]]


def at_day(row, day):
    value = deepcopy(row)
    stamp = datetime.fromisoformat(day + "T12:00:00-03:00")
    value.update(timestamp=int(stamp.timestamp()), datetime=stamp.isoformat())
    return value


def shifted_clock(row, seconds):
    value = deepcopy(row)
    stamp = datetime.fromtimestamp(row["timestamp"], timezone.utc) + timedelta(seconds=seconds)
    value.update(timestamp=stamp.timestamp(), datetime=stamp.isoformat())
    return value


@pytest.mark.parametrize("symbol", ["IOLCAMA", "ADBARFA"])
@pytest.mark.parametrize("cardinality", [8, 14])
def test_fci_real_transport_owner_writer_selects_dates_and_coalesces_only_equal_native_navs(
        iol_gateway, tmp_path, symbol, cardinality):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, symbol)
    primary = rows(symbol)
    assert len(primary) == 5
    synthetic = primary + [shifted_clock(row, 1) for row in primary[:3 if cardinality == 8 else 5]]
    if cardinality == 14:
        synthetic += [at_day(primary[0], day) for day in ("2026-11-25", "2026-11-26", "2026-11-27", "2026-12-08")]
    assert len(synthetic) == cardinality
    transport.responses["bars"] = {**args, "total_bars": cardinality, "bars": list(reversed(synthetic))}
    result = tick(AT, funds_only=True)
    assert result == json.loads((tmp_path / "iol_family_reference_latest.json").read_text())
    history = result["fci_nav_histories"][symbol]
    marks = observed_history(history, symbol, "ARS", AT)
    assert list(marks) == ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    assert marks["2026-12-04"]["nav"] == str(primary[-1]["close"])
    assert marks["2026-11-30"]["provider_bar_at"] == datetime.fromtimestamp(primary[0]["timestamp"], timezone.utc).isoformat()
    assert len(marks["2026-11-30"]["provider_bar_clocks"]) == 2
    assert marks["2026-11-30"]["equivalent_source_rows"] == 2
    assert history["last_read_bar_count"] == 5 and history["last_read_state"] == "BARS_OBSERVED"
    selection = history["response_selection"]
    assert selection["policy"] == DAILY_BAR_POLICY_VERSION
    assert selection["raw_rows"] == cardinality and selection["unique_selected_dates"] == 5
    assert selection["in_window_rows"] == (8 if cardinality == 8 else 10)
    assert selection["outside_window_rows"] == (0 if cardinality == 8 else 4)
    assert selection["equivalent_rows_coalesced"] == (3 if cardinality == 8 else 5)
    assert selection["representative_clock_policy"] == "EARLIEST_SOURCE_CLOCK_OF_IDENTICAL_DAILY_VALUES"
    assert transport.calls == ["token", symbol, "bars"]


def test_fci_same_day_conflicting_navs_do_not_select_first_last_or_archived_value(iol_gateway, tmp_path):
    transport, args, tick = setup_collector(iol_gateway, tmp_path, "IOLCAMA")
    primary = rows("IOLCAMA")
    conflict = shifted_clock(primary[-1], 1)
    conflict["close"] = "99.999"
    transport.responses["bars"] = {**args, "total_bars": 6, "bars": primary + [conflict]}
    result = tick(AT, funds_only=True)
    read = result["fci_nav_reads"]["IOLCAMA"]
    assert read["state"] == "READ_FAILED" and "IOLCAMA" not in result["fci_nav_histories"]
    diagnostic = read["normalization_diagnostic"]
    assert diagnostic["specific_validation_reason"] == "FCI_DAILY_NAV_CONFLICTING_SAME_DATE"
    day = next(row for row in diagnostic["bar_layout"]["dates"] if row["valuation_date"] == "2026-12-04")
    assert day["rows"] == day["distinct_nav_values"] == 2
    assert "99.999" not in json.dumps(diagnostic)


@pytest.mark.parametrize("fault", ["foreign_symbol", "future_clock", "bad_alias"])
def test_outside_query_rows_cannot_hide_a_foreign_identity_or_invalid_clock(fault):
    primary = rows("IOLCAMA")
    extra = at_day(primary[0], "2026-11-27")
    if fault == "foreign_symbol":
        extra["symbol"] = "OTHER"
    elif fault == "future_clock":
        extra = at_day(primary[0], "2026-12-09")
    else:
        extra["time"] = extra["timestamp"] + 1
    raw = {"symbol": "IOLCAMA", "market": "BCBA", "bars": primary + [extra], "total_bars": 6}
    asset = {"symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS", "type": "FCI"}
    with pytest.raises(ValueError, match="IDENTITY_MISMATCH|FUTURE_SOURCE_CLOCK|EPOCH_ALIAS_MISMATCH"):
        market_capture(asset, raw, date(2026, 11, 28), date(2026, 12, 7), received_at=AT)


@pytest.mark.parametrize("extra_days", [("2026-12-03",), ("2026-12-02", "2026-12-03")])
def test_eod_real_transport_owner_writer_selects_one_requested_session_from_padded_envelope(
        iol_gateway, tmp_path, monkeypatch, extra_days):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    source = database(tmp_path, monkeypatch, keys=(GGAL,))
    transport.now = AT
    primary = rows("GGAL")
    synthetic = [at_day(primary[0], day) for day in extra_days] + primary
    transport.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "total_bars": len(synthetic), "bars": synthetic}
    result = eod.collect(db_path=source, now=AT, client=collector, max_steps=1)
    assert result["verified_native_series"] == result["required_native_series"] == 1
    stored = json.loads(eod.receipt_path(source).read_text())
    capture = stored["entries"]["GGAL|BCBA"]["capture"]
    assert capture["bar"]["close"] == "4802.5" and capture["session"] == "2026-12-04"
    assert capture["response_selection"]["raw_rows"] == len(synthetic)
    assert capture["response_selection"]["outside_window_rows"] == len(extra_days)
    assert capture["source_bar_clocks"] == [datetime.fromtimestamp(primary[0]["timestamp"], timezone.utc).isoformat()]
    assert capture["density_authority"] is False and capture["readiness"] == "NONE" and capture["settlement"] == "UNREPORTED"


@pytest.mark.parametrize("conflicting", [False, True])
def test_eod_duplicates_require_equal_full_ohlcv_not_only_a_matching_close(iol_gateway, tmp_path, monkeypatch, conflicting):
    server, client, transport, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    source = database(tmp_path, monkeypatch, keys=(GGAL,))
    transport.now = AT
    first = rows("GGAL")[0]
    first["open"] = "4660.00"
    second = shifted_clock(first, 1)
    second["open"] = "4660.0"
    if conflicting:
        second["volume"] += 1
    raw = {"symbol": "GGAL", "market": "BCBA", "total_bars": 2, "bars": [second, first]}
    transport.responses["bars"] = raw
    result = eod.collect(db_path=source, now=AT, client=collector, max_steps=1)
    entry = json.loads(eod.receipt_path(source).read_text())["entries"]["GGAL|BCBA"]
    if conflicting:
        assert result["verified_native_series"] == 0 and entry["state"] == "HOLD"
        diagnostic = entry["normalization_diagnostic"]
        assert diagnostic["specific_validation_reason"] == "IOL_EOD_CONFLICTING_SAME_SESSION_BARS"
        day = diagnostic["bar_layout"]["dates"][0]
        assert day["distinct_nav_values"] == 1 and day["distinct_ohlcv_values"] == 2
    else:
        assert result["verified_native_series"] == 1
        capture = entry["capture"]
        assert len(capture["source_bar_clocks"]) == 2
        assert capture["bar"]["provider_bar_at"] == capture["source_bar_clocks"][0]
        assert capture["bar"]["open"] == "4660.00"
        assert capture["response_selection"]["equivalent_rows_coalesced"] == 1
        target = {"symbol": "GGAL", "market": "BCBA", "keys": [list(GGAL)]}
        bad = deepcopy(capture)
        bad["response_selection"]["in_window_rows"] += 1
        assert not eod._valid_capture(bad, target, "2026-12-04", AT)
        # An archived v1 bar remains readable as history. It cannot exempt
        # a live session from re-qualification under the current policy.
        legacy = {k: v for k, v in capture.items() if k not in {
            "response_selection", "source_bar_clocks", "session_selection"}}
        assert eod._valid_capture(legacy, target, "2026-12-04", AT, historical=True)
        assert not eod._valid_capture(legacy, target, "2026-12-04", AT)


def test_equivalent_values_do_not_round_high_precision_decimal_navs():
    precise = "123456789012345678.1234567890123450"
    first = rows("IOLCAMA")[-1] | {"close": precise}
    later = shifted_clock(first, 1) | {"close": precise[:-1]}
    asset = {"symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS", "type": "FCI"}
    start, end = date(2026, 11, 28), date(2026, 12, 7)
    raw = {"symbol": "IOLCAMA", "market": "BCBA", "total_bars": 2}
    for bars in ([first, later], [later, first]):
        result = market_capture(asset, raw | {"bars": bars}, start, end, received_at=AT)
        mark = result["marks"]["2026-12-04"]
        assert mark["nav"] == precise
        assert mark["provider_bar_at"] == first["datetime"]
        assert mark["equivalent_source_rows"] == 2


def test_layout_counts_are_bounded_and_do_not_export_market_values():
    source = rows("IOLCAMA")
    source.append({**source[-1], "close": "999.123"})
    layout = daily_bar_layout({"bars": source})
    assert layout["dates"][-1]["distinct_nav_values"] == 2
    assert "999.123" not in json.dumps(layout)
