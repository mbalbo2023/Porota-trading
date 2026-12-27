"""#301 / observations 232–233: exact NAV obligations and independent EOD coverage."""
from datetime import datetime, timedelta
import json
import sqlite3

import pytest

from be_paper_engine import PaperStore
from rc6_fund_nav_history import nav_attempt, observed_history
from rc6_fund_paper_runtime import NATIVE_SCHEMA
import rc6_iol_daily_eod as eod
import rc6_iol_eod_catalog as catalog
import rc6_iol_family_reference as references
from rc6_paper_family_lifecycle import init_schema
from tests.test_rc6_dynamic_daily import financial
from tests.test_rc6_eod_continuity import Source
from tests.test_rc6_iol_daily_eod import AT, AAPL, GGAL, database
from tests.test_rc6_iol_migration_offhost import iol_gateway
from tests.test_rc6_iol_native_fund_history import bar, setup_collector


OPEN = datetime.fromisoformat("2026-12-15T10:03:45-03:00")
ATTEMPT = OPEN.replace(hour=20, minute=23, second=53)


def pending(path, symbol):
    store = PaperStore(path)
    init_schema(store)
    entry = dict(schema=NATIVE_SCHEMA, symbol=symbol, currency="ARS", market="BCBA")
    with store.connect() as db:
        db.execute("""INSERT INTO paper_family_lifecycle
            (lifecycle_id,family,instrument,currency,state,updated_at)
            VALUES('fund','FCI',?,'ARS','SUBSCRIBE_REQUESTED',?)""", (symbol, OPEN.isoformat()))
        db.execute("""INSERT INTO paper_family_lifecycle_events
            (event_id,lifecycle_id,family,to_state,amount,occurred_at,detail_json)
            VALUES('entry','fund','FCI','SUBSCRIBE_REQUESTED','-100',?,?)""",
            (OPEN.isoformat(), json.dumps({"fci_entry_v1": entry})))
    return store


def test_exact_nav_retry_has_its_own_date_and_cannot_depend_on_general_rotation(tmp_path, iol_gateway, monkeypatch):
    symbol = "ADRDOLA"
    path = tmp_path / "paper.db"
    store = pending(path, symbol)
    wire, args, tick = setup_collector(iol_gateway, tmp_path, symbol, path)
    def plan(at):
        return references.fund_daily_read_due(root=tmp_path, db_path=str(path), now=at, pending_only=True)
    def unrelated(*args, **kwargs):
        pytest.fail("The ledger already identified the exact obligation")
    monkeypatch.setattr(references, "_catalog", unrelated)
    # Replicate the shape only: four intraday clocks and two distinct NAVs.
    rows = [bar(OPEN.replace(hour=h), str(10 + h % 2)) for h in (11, 12, 14, 17)]
    wire.responses["bars"] = {**args, "total_bars": len(rows), "bars": rows}
    first = tick(ATTEMPT, funds_only=True, pending_only=True)
    attempt = nav_attempt(first["fci_nav_reads"][symbol], symbol, "ARS", ATTEMPT, None)
    assert attempt["nav_attempt_preliminary_rows"] == 4
    assert attempt["nav_attempt_reason"] == "FCI_DAILY_NAV_PROVENANCE_INVALID"
    assert symbol not in first["fci_nav_histories"]
    due = ATTEMPT + timedelta(hours=1)
    waiting = plan(due - timedelta(seconds=1))
    assert not waiting["due"] and waiting["symbol"] is None
    assert waiting["reason"] == "FCI_PAPER_EXACT_VALUATION_RETRY_PENDING"
    assert waiting["required_valuation_date"] == OPEN.date().isoformat()
    assert waiting["pending_symbol"] == symbol
    assert datetime.fromisoformat(waiting["retry_not_before"]) == due
    assert wire.calls.count("bars") == 1
    assert plan(due)["symbol"] == symbol
    iol_gateway[3](3600)
    rows.append(bar(ATTEMPT + timedelta(minutes=15), "12.30"))
    wire.responses["bars"] = {**args, "total_bars": len(rows), "bars": rows}
    final = tick(due, funds_only=True, pending_only=True)
    history = final["fci_nav_histories"][symbol]
    mark = observed_history(history, symbol, "ARS", due)[OPEN.date().isoformat()]
    assert mark["known_at"] == due.isoformat() and mark["nav"] == "12.30"
    assert len(history["provisional_provider_clocks"]) == 4
    assert not plan(due)["due"] and "pending_symbol" not in plan(due)
    assert wire.calls.count("bars") == 2
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_family_lifecycle_events").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_reduced_fund_inventory_keeps_aliases_and_excludes_other_families(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    rows = [("FUND1", "FCI", *GGAL[2:]), ("FUND2", "Fondo Común de Inversión", *GGAL[2:]),
            ("FUND3", "FDOS.INV", *GGAL[2:]), ("FUND4", "FCI", "NYSE", "USD", "A-24HS"),
            ("FUND5", "FCI", *GGAL[2:])]
    financial(path, [GGAL, AAPL, *rows])
    with sqlite3.connect(path) as db:
        db.execute("UPDATE financial_instrument_catalog SET status='PAUSED_EXPLICIT' WHERE ticker='FUND5'")
    limited = references._fund_catalog(path)
    assert {row["ticker"] for row in limited} == {"FUND1", "FUND2", "FUND3"}
    old, new = {}, {}
    all_rows = references._catalog(str(path))
    for _ in range(6):
        assert references._fund_asset_candidate(limited, [], new) == references._fund_asset_candidate(all_rows, [], old)
    assert old == new


def test_partial_rotation_cannot_become_complete_by_losing_inventory(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL, AAPL), operated=(GGAL,))
    keys = [(f"R{i}", "ACCIONES", *GGAL[2:]) for i in range(18)]
    financial(path, keys)
    source = Source([*keys, AAPL])
    first = eod.collect(db_path=path, now=AT, client=source, periodic=True)
    assert first["coverage_state"] == "COMPLETE"
    assert first["reference_coverage_state"] == "PARTIAL"
    before = eod._read(eod.receipt_path(path))
    calls = list(source.calls)
    with monkeypatch.context() as patch:
        def interrupt(*args):
            raise sqlite3.OperationalError("EOD_INVENTORY_READ_LIMIT")
        patch.setattr(catalog, "_inventory", interrupt)
        source.at += timedelta(seconds=15)
        failed = eod.collect(db_path=path, now=source.at, client=source, periodic=True)
    assert failed["coverage_state"] == "COMPLETE"
    assert failed["reference_required_native_series"] == failed["reference_verified_native_series"] == 1
    assert failed["reference_coverage_state"] == "NO_VERIFICADO"
    assert failed["catalog_extension"]["inventory_reason"] == "EOD_INVENTORY_READ_LIMIT"
    assert failed["batch_diagnostic"]["next_turn"] == "NEXT_NORMAL_POLL"
    assert source.calls == calls and not failed["paper_entry_authority"]
    after = eod._read(eod.receipt_path(path))
    assert after["catalog_progress"] == before["catalog_progress"]
    assert after["catalog_cursor"] == before["catalog_cursor"]
    assert eod.read_receipt(path, source.at)["reference_coverage_state"] == "NO_VERIFICADO"
    source.at += timedelta(seconds=15)
    eod.resume_references(path, lambda: source.at, client=source)
    final = eod.read_receipt(path, source.at)
    assert final["reference_coverage_state"] == "COMPLETE"
    assert final["catalog_extension"]["observed"] == final["catalog_extension"]["series"]
    assert len(source.calls) == len(set(source.calls))


@pytest.mark.parametrize(("route", "reason"), [("GGAL", "IOL_EOD_ASSET_NOT_FOUND"),
                                              ("bars", "IOL_EOD_BARS_NOT_FOUND"),
                                              ("token", "IOL_HTTP_404_GET_DAILY_EOD_REFERENCE")])
def test_gateway_distinguishes_negative_market_observations_from_auth(iol_gateway, monkeypatch, route, reason):
    from io import BytesIO
    from urllib.error import HTTPError
    from urllib.parse import urlsplit
    from iol_rest_readonly_rc6 import IOLRestError
    from tests.test_rc6_iol_migration_offhost import _scheduled_reference_clients

    server, client, wire, _ = iol_gateway
    collector, _ = _scheduled_reference_clients(server, client)
    wire.now = AT
    original = wire.open
    def missed(request, timeout):
        if urlsplit(request.full_url).path.split("/")[-1] == route:
            raise HTTPError(request.full_url, 404, "fixture missing", {}, BytesIO())
        return original(request, timeout)
    monkeypatch.setattr(wire, "open", missed)
    with pytest.raises(IOLRestError, match=reason) as failed:
        collector.call("get_daily_eod_reference", {"symbol":"GGAL", "market":"BCBA", "session":str(AT.date())})
    assert failed.value.status_code == 404


def test_only_repeated_optional_asset_404_waits_for_next_art_date(tmp_path, monkeypatch):
    from iol_rest_readonly_rc6 import IOLRestError
    from tests.test_rc6_iol_daily_eod import position

    path = database(tmp_path, monkeypatch, (GGAL,))
    names = ["ABSENT", "BARS", "GENERIC", "REVISED", "OPERATED", "KNOWN"]
    keys = [(symbol, *GGAL[1:]) for symbol in names]
    financial(path, keys)
    source = Source(keys)
    missing = IOLRestError("IOL_EOD_ASSET_NOT_FOUND", status_code=404)
    source.errors.update({symbol: missing for symbol in [*names, "GGAL"]})
    source.errors["BARS"] = IOLRestError("IOL_EOD_BARS_NOT_FOUND", status_code=404)
    source.errors["GENERIC"] = IOLRestError("IOL_HTTP_404_GET_DAILY_EOD_REFERENCE", status_code=404)
    source.errors["KNOWN"] = source.errors["BARS"]

    def step():
        result = eod.collect(db_path=path, now=source.at, client=source, periodic=True)
        source.at += timedelta(seconds=eod.RETRY_SECONDS)
        return result

    assert step()["batch_diagnostic"]["catalog_asset_404_deferred"] == 0
    assert all(source.calls.count(name) == 1 for name in [*names, "GGAL"])
    source.errors["KNOWN"] = missing
    second = step()
    assert second["batch_diagnostic"]["catalog_asset_404_deferred"] == 3
    assert all(source.calls.count(name) == 2 for name in [*names, "GGAL"])
    with sqlite3.connect(path) as db:
        position(db, ("OPERATED", *GGAL[1:]), number=5)
        db.execute("UPDATE financial_instrument_catalog SET settlement='INMEDIATA' WHERE ticker='REVISED'")
    third = step()
    for name in ["GGAL", "BARS", "GENERIC", "REVISED", "OPERATED", "KNOWN"]:
        assert source.calls.count(name) == 3
    assert source.calls.count("ABSENT") == 2
    assert third["coverage_state"] == "PARTIAL"
    assert third["required_native_series"] == 2
    assert not third["paper_entry_authority"]
    step()
    assert source.calls.count("ABSENT") == 2 and source.calls.count("KNOWN") == 4
    source.at = (AT + timedelta(days=1)).replace(hour=0, minute=1)
    source.errors.clear()
    recovered = step()
    assert source.calls.count("ABSENT") == 3
    assert recovered["coverage_state"] == "COMPLETE"
    assert recovered["catalog_extension"]["held"] == 0
