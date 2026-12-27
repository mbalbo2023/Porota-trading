"""Synthetic broker metadata through the offline owner, collector and NAV rejection reader."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_fund_nav_history import NAV_CLOCK_REJECTED, SAME_DAY_NAV_CONFLICT, nav_attempt
from rc6_iol_daily_bar import (DIAGNOSTIC_SCHEMA, FUND_DIAGNOSTIC_SCHEMA, MAX_DAILY_SOURCE_ROWS,
                               normalization_diagnostic, valid_bar_layout, valid_normalization_diagnostic)
from tests.test_rc6_302_fci_eod import OPEN, pending
from tests import test_rc6_iol_migration_offhost as migration
from tests.test_rc6_iol_migration_offhost import _scheduled_reference_clients
from tests.test_rc6_iol_native_fund_history import setup_collector


iol_gateway = migration.iol_gateway
SYMBOL = "ADRDOLA"
DAY = OPEN.date().isoformat()
AT = datetime.fromisoformat("2026-12-16T10:58:24-03:00")


def _bar(hour, nav, **fields):
    stamp = OPEN.replace(hour=hour)
    return dict(time=int(stamp.timestamp()), date=DAY, close=nav, open=0, high=0, low=0, volume=0, **fields)


def _response():
    return dict(symbol=SYMBOL, market="BCBA", total_bars=3, bars=[
        _bar(11, "10.123456", resolution="1d", is_final=True, class_id="PRIVATE_A", settlement_term="PRIVATE_X"),
        _bar(12, "10.987654", interval="5m", is_partial=True, class_id="PRIVATE_B", settlement_term="PRIVATE_X"),
        _bar(17, "10.9876540", class_id="PRIVATE_B", settlement_term="PRIVATE_Y")])


@pytest.mark.parametrize("labels", [False, True])
def test_exact_conflict_keeps_aggregate_evidence_but_never_selects_a_nav(tmp_path, iol_gateway, labels):
    path = tmp_path / "paper.db"
    store = pending(path, SYMBOL)
    wire, _, tick = setup_collector(iol_gateway, tmp_path, SYMBOL, path)
    raw = _response()
    if not labels:
        raw["bars"] = [_bar(h, row["close"]) for h, row in zip((11, 12, 17), raw["bars"])]
    wire.responses["bars"] = raw
    result = tick(AT, funds_only=True, pending_only=True)
    assert wire.calls == ["token", SYMBOL, "bars"]
    assert result == json.loads((tmp_path / "iol_family_reference_latest.json").read_text())
    read = result["fci_nav_reads"][SYMBOL]
    assert read["state"] == "READ_FAILED" and read["requested_valuation_date"] == DAY
    assert SYMBOL not in result["fci_nav_histories"]
    attempt = nav_attempt(read, SYMBOL, "ARS", AT, None)
    assert attempt["nav_attempt_reason"] == SAME_DAY_NAV_CONFLICT
    assert attempt["nav_attempt_preliminary_rows"] == 3
    diag = read["normalization_diagnostic"]
    assert diag["schema"] == FUND_DIAGNOSTIC_SCHEMA and valid_normalization_diagnostic(diag)
    day, = diag["bar_layout"]["dates"]
    assert day["rows"] == day["unique_source_clocks"] == day["before_publication_rows"] == 3
    assert day["distinct_nav_values"] == day["distinct_ohlcv_values"] == 2
    p = day["fund_profile"]
    n = int(labels)
    assert p["interval_rows"] == dict(DAILY=n, INTRADAY=n, UNSPECIFIED=3 - 2*n, INVALID=0)
    assert p["finality_rows"] == dict(FINAL=n, NONFINAL=n, UNSPECIFIED=3 - 2*n, INVALID=0)
    assert p["root_interval"] == p["root_finality"] == "UNSPECIFIED"
    assert p["class_id_rows"] == p["settlement_term_rows"] == 3*n
    assert p["distinct_class_ids"] == p["distinct_settlement_terms"] == 2*n
    assert p["non_intraday_nav_values"] == 2
    assert p["non_intraday_post_floor_rows"] == p["non_intraday_post_floor_nav_values"] == 0
    serialized = json.dumps(diag)
    assert len(serialized) < 4096
    for token in [SYMBOL, "PRIVATE", "10.123456", "10.987654", "5m", *(str(r["time"]) for r in raw["bars"])]:
        assert token not in serialized
    with store.connect() as db:
        assert db.execute("SELECT state FROM paper_family_lifecycle").fetchone()[0] == "SUBSCRIBE_REQUESTED"
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_invalid_finality_and_post_floor_cardinalities_are_independent(tmp_path, iol_gateway):
    wire, _, tick = setup_collector(iol_gateway, tmp_path, SYMBOL)
    raw = dict(symbol=SYMBOL, market="BCBA", granularity="day", is_final=False, total_bars=4, bars=[
        _bar(17, "11", provisional=True), _bar(19, "12", timeframe="daily", is_final=True),
        _bar(20, "12.00", is_final=True, is_provisional=True), _bar(21, "13", interval="minute")])
    wire.responses["bars"] = raw
    read = tick(AT, funds_only=True)["fci_nav_reads"][SYMBOL]
    diag = read["normalization_diagnostic"]
    assert valid_normalization_diagnostic(diag) and diag["specific_validation_reason"] == NAV_CLOCK_REJECTED
    day, = diag["bar_layout"]["dates"]
    p = day["fund_profile"]
    assert (p["root_interval"], p["root_finality"]) == ("DAILY", "NONFINAL")
    assert p["finality_rows"] == dict(FINAL=1, NONFINAL=1, UNSPECIFIED=1, INVALID=1)
    assert day["distinct_nav_values"] == 3 and p["non_intraday_nav_values"] == 2
    assert p["non_intraday_post_floor_rows"] == 2 and p["non_intraday_post_floor_nav_values"] == 1


def test_owner_rejects_even_structurally_valid_alteration_of_profile(iol_gateway, tmp_path, monkeypatch):
    wire, args, _ = setup_collector(iol_gateway, tmp_path, SYMBOL)
    wire.now, wire.responses["bars"] = AT, _response()
    owner, _ = _scheduled_reference_clients(*iol_gateway[:2])
    owner.call("get_fci_asset_info", args)
    request = owner._request

    def tamper(packet, **kwargs):
        reply = request(packet, **kwargs)
        diag = reply["normalization_diagnostic"]
        diag["bar_layout"]["dates"][0]["fund_profile"]["distinct_class_ids"] = 1
        assert valid_normalization_diagnostic(diag)
        return reply

    monkeypatch.setattr(owner, "_request", tamper)
    with pytest.raises(IOLRestError, match="IOL_GATEWAY_RECEIPT_UNVERIFIED"):
        owner.call("get_fci_daily_closes", dict(args, valuation_date=DAY))


@pytest.mark.parametrize("field,value", [
    ("extra", 0), ("root_finality", "PRIVATE"), ("root_interval", []), ("interval_rows", None),
    ("interval_rows.INVALID", True), ("interval_rows.UNSPECIFIED", 0), ("interval_rows.UNKNOWN", 0),
    ("finality_rows.FINAL", -1), ("finality_rows.INVALID", 1), ("finality_rows.FINAL", 1.0),
    ("class_id_rows", 4), ("distinct_class_ids", 0), ("settlement_term_rows", 1),
    ("non_intraday_nav_values", 0), ("non_intraday_post_floor_nav_values", 1),
    ("non_intraday_post_floor_rows", 1),
])
def test_rejects_unbounded_or_inconsistent_profile(field, value):
    diag = normalization_diagnostic(_response(), SAME_DAY_NAV_CONFLICT)
    p = diag["bar_layout"]["dates"][0]["fund_profile"]
    if "." in field:
        group, field = field.split(".")
        p = p[group]
    p[field] = value
    assert not valid_normalization_diagnostic(diag)


def test_profiles_are_mandatory_only_in_the_fund_extension_and_bound_to_its_reason():
    diag = normalization_diagnostic(_response(), SAME_DAY_NAV_CONFLICT)
    assert valid_bar_layout(diag["bar_layout"])
    assert not valid_normalization_diagnostic(dict(diag, schema=DIAGNOSTIC_SCHEMA))
    assert not valid_normalization_diagnostic(dict(diag, specific_validation_reason="IOL_EOD_OTHER"))
    assert not valid_normalization_diagnostic(dict(diag, declared_row_count=2))
    old = deepcopy(diag)
    del old["bar_layout"]["dates"][0]["fund_profile"]
    assert not valid_normalization_diagnostic(old)
    old["schema"] = DIAGNOSTIC_SCHEMA
    assert valid_normalization_diagnostic(old)
    read = dict(symbol=SYMBOL, market="BCBA", currency="ARS", stage="DAILY_BARS", state="READ_FAILED",
                attempted_at=AT.isoformat(), requested_valuation_date=DAY, reason="IOL_FUND_DAILY_BARS_UNVERIFIED",
                normalization_diagnostic=old)
    assert nav_attempt(read, SYMBOL, "ARS", AT, None)["nav_attempt_preliminary_rows"] == 3
    del old["bar_layout"]
    assert nav_attempt(read, SYMBOL, "ARS", AT, None)["nav_attempt_reason"] == SAME_DAY_NAV_CONFLICT
    other = normalization_diagnostic(_response(), "IOL_EOD_CONFLICTING_SAME_SESSION_BARS")
    assert other["schema"] == DIAGNOSTIC_SCHEMA and valid_normalization_diagnostic(other)
    assert "fund_profile" not in other["bar_layout"]["dates"][0]


def test_fund_diagnostics_remain_bounded_and_verify_all_dates():
    rows = []
    for i in range(MAX_DAILY_SOURCE_ROWS + 1):
        stamp = OPEN - timedelta(days=i % 13)
        rows.append(dict(time=int(stamp.timestamp()), date=stamp.date().isoformat(), close=i+1,
                         interval="PRIVATE", is_final="PRIVATE", class_id={"private": i}, settlement_term=False))
    diag = normalization_diagnostic(dict(bars=rows, total_bars=len(rows)), NAV_CLOCK_REJECTED)
    layout = diag["bar_layout"]
    assert valid_normalization_diagnostic(diag)
    assert layout["scanned_rows"] == MAX_DAILY_SOURCE_ROWS and layout["truncated"]
    assert layout["unique_native_dates"] == 13 and len(layout["dates"]) == 12
    serialized = json.dumps(diag, separators=(",", ":"))
    assert "PRIVATE" not in serialized and len(serialized) < 8192
    first, second = layout["dates"][:2]
    p = first["fund_profile"]
    assert p["interval_rows"]["INVALID"] == p["finality_rows"]["INVALID"] == first["rows"]
    assert p["class_id_rows"] == p["settlement_term_rows"] == 0
    p["root_finality"] = "FINAL"
    assert not valid_normalization_diagnostic(diag)
    p["root_finality"] = "UNSPECIFIED"
    first["valuation_date"] = second["valuation_date"]
    assert not valid_normalization_diagnostic(diag)
