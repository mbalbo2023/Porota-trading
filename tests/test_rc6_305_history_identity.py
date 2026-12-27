"""IOL daily evidence cannot acquire a price basis or settlement from a caller."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
import sqlite3

import pytest

import cu_history_store_v2_hf6 as history
from cv_history_store_adapter_hf6 import HistoricalStore
import rc6_iol_daily_eod as eod
from tests import test_rc6_iol_migration_offhost as replay
from tests.test_rc6_history_offhost_migration_rehearsal import _legacy
from tests.test_rc6_iol_daily_eod import AT, GGAL, capture, database
from tests.test_rc6_iol_daily_eod_gateway import native_daily_bar


def candle(source, **changes):
    return replace(history.Candle("A3", "ACCIONES", "BYMA", "A-24HS", "2026-09-30",
                   100, 102, 99, 101, 20, source, observed_at="2026-10-01T16:00:00Z",
                   currency="ARS"), **changes)


@pytest.mark.parametrize("source", [" iol_rest ", "IOL_MCP"])
@pytest.mark.parametrize("changes", [
    {}, {"price_basis": "RAW", "adjustment_basis": "RAW_NO_ADJUSTMENT"},
    {"metadata": {"price_basis": "RAW", "adjustment_basis": "RAW_NO_ADJUSTMENT"}},
    {"adjusted": True}, {"price_basis": "SPLIT", "adjustment_basis": "CALLER_CLAIM"},
])
def test_canonical_append_cannot_promote_native_reference_even_in_mixed_batch(tmp_path, source, changes):
    path = tmp_path / "history.db"
    store = HistoricalStore(str(path))
    with pytest.raises(ValueError, match="HISTORY_IOL_SOURCE_REPORTED_REQUIRED"):
        history.append_many(store, [candle("PPI_API"), candle(source, **changes)], attempt_key="mixed")
    assert not path.exists()


@pytest.mark.parametrize("source", ["IOL_REST", "IOL_MCP"])
def test_pinned_reference_remains_idempotent_and_raw_archive_unchanged(tmp_path, source):
    store = HistoricalStore(str(tmp_path / "history.db"))
    record = candle("PPI_PRODUCTION_HISTORY")
    history.append_candle(store, record)
    exact = {key: getattr(record, key) for key in history.IDENTITY}
    with store.connect() as db:
        before = history.read_as_of(db, **exact, as_of=record.observed_at)
    reference = store.for_source_reported_history()
    row = candle(source, market="BCBA", currency="UNKNOWN", settlement="UNKNOWN",
                 price_basis="SOURCE_REPORTED", adjustment_basis="UNKNOWN:" + source)
    assert history.append_candle(reference, row)["version_appended"]
    assert not history.append_candle(reference, row)["version_appended"]
    with pytest.raises(ValueError, match="HISTORY_SOURCE_REPORTED_KEY_INVALID"):
        history.append_candle(reference, replace(row, settlement="A-24HS"))
    with pytest.raises(ValueError, match="HISTORY_IOL_SOURCE_REPORTED_REQUIRED"):
        history.append_candle(store, candle(source))
    with store.connect() as db:
        assert len(before) == 1 and before == history.read_as_of(db, **exact, as_of=record.observed_at)
        assert db.execute("SELECT COUNT(*) FROM history_versions_v2").fetchone()[0] == 2


def test_new_append_guard_does_not_reclassify_existing_copy_migration(tmp_path):
    path, _ = _legacy(tmp_path)
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        db.execute("UPDATE history_versions_v2 SET source='IOL_MCP'")
        result = history._migrate_history_tables(db, currency_map={}, mapping_digest="a"*64,
                                                max_rows=10, check=lambda: None, record_rows=True)
        assert (result["migrated_rows"], result["quarantined_rows"]) == (1, 1)
        rows = history.read_as_of(db, symbol="AAA", instrument_type="ACCIONES", market="BYMA",
                                  settlement="A-24HS", currency="ARS", as_of=AT)
        assert len(rows) == 1 and rows[0]["source"] == "IOL_MCP"


def test_native_profile_sealed_in_real_gateway_receipt_without_extra_queries(
        tmp_path, tmp_path_factory, monkeypatch):
    path = database(tmp_path, monkeypatch, keys=(GGAL,))
    native = native_daily_bar()
    previous = AT.replace(hour=18) - timedelta(days=1)
    padding = dict(native, timestamp=int(previous.timestamp()), datetime=previous.isoformat(),
                   price_basis="OUTSIDE", settlement="NOT_SELECTED")
    rows = [padding, dict(native, settlement_term="PRIVATE_WIRE", adjusted=False, private_key="SECRET"),
            dict(native, adjustment_basis=None, adjusted=1)]
    raw = dict(symbol="GGAL", market="BCBA", asset_type="ACCIONES", term={"private": "SECRET"},
               total_bars=len(rows), bars=rows)
    with replay.open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, transport, _):
        collector, _ = replay._scheduled_reference_clients(server, client)
        transport.now = AT
        transport.responses["bars"] = raw
        result = eod.collect(db_path=path, now=AT, client=collector, max_steps=1)
        assert result["verified_native_series"] == 1
        assert transport.calls == ["token", "GGAL", "bars"]
        assert eod.read_receipt(path, AT)["receipt_sha256"] == result["receipt_sha256"]
    saved = eod._read(eod.receipt_path(path))["entries"]["GGAL|BCBA"]["capture"]
    assert saved["session_selection"]["native_field_types"] == {
        "root": {"symbol": "STRING", "market": "STRING", "asset_type": "STRING", "term": "OBJECT"},
        "selected_bars": {"settlement_term": ["ABSENT", "STRING"], "adjusted": ["BOOLEAN", "INTEGER"],
                          "adjustment_basis": ["ABSENT", "NULL"]}}
    assert saved["response_sha256"] == eod.digest(raw)
    assert all(secret not in json.dumps(saved) for secret in ("PRIVATE_WIRE", "private_key", "SECRET", "OUTSIDE"))
    assert (saved["settlement"], saved["price_basis"], saved["adjustment_basis"]) == (
        "UNREPORTED", "SOURCE_REPORTED", "UNREPORTED")
    assert saved["readiness"] == "NONE" and saved["density_authority"] is False


def test_profile_is_optional_for_legacy_proofs_and_never_authorizes_injected_fields():
    current = capture("AHP", family="CEDEARS")
    target = {"symbol": "AHP", "market": "BCBA", "keys": [["AHP", "CEDEARS", "BYMA", "ARS", "A-24HS"]]}
    day = AT.date().isoformat()
    assert eod._valid_capture(current, target, day, AT)
    legacy = deepcopy(current)
    profile = legacy["session_selection"].pop("native_field_types")
    assert profile == {"root": {"symbol": "STRING", "market": "STRING"}, "selected_bars": {}}
    assert not eod._valid_capture(legacy, target, day, AT)
    legacy["session_selection"]["result_sha256"] = eod._selection_digest(legacy)
    assert eod._valid_capture(legacy, target, day, AT)
    assert eod._valid_capture(legacy, target, day, AT, historical=True)
    for bad in ({"private": ["STRING"]}, {"term": ["T1"]}, {"term": ["ABSENT"]},
                {"adjusted": ["NULL", "STRING"]}, {"currency": ["INTEGER"]}, {"price_basis": True}):
        forged = deepcopy(current)
        forged["session_selection"]["native_field_types"]["selected_bars"] = bad
        forged["session_selection"]["result_sha256"] = eod._selection_digest(forged)
        assert not eod._valid_capture(forged, target, day, AT)
        assert not eod._valid_capture(forged, target, day, AT, historical=True)
    current["session_selection"]["native_field_types"]["root"]["market"] = "BCBA"
    current["session_selection"]["result_sha256"] = eod._selection_digest(current)
    assert not eod._valid_capture(current, target, day, AT)
    assert "native_field_types" not in capture("AL30", family="BONOS")["session_selection"]
    assert "session_selection" not in capture(bars=False)
