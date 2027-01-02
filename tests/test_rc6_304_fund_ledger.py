"""Exercise the 16 Dec receipt shape in the existing offline REST gateway."""
from datetime import datetime, timedelta
import sqlite3
from unittest.mock import Mock

import pytest

import rc6_iol_family_reference as reference
from rc6_fund_nav_history import nav_attempt
from scripts import porota_rootless_jobs as jobs, rc6_iol_observation_collect as collector
from tests.test_rc6_302_fci_eod import OPEN, pending
from tests.test_rc6_iol_migration_offhost import iol_gateway
from tests.test_rc6_iol_native_fund_history import bar, setup_collector


AT = datetime.fromisoformat("2026-12-16T08:50:30-03:00")
HOLD = "FCI_OBLIGATION_LEDGER_UNAVAILABLE"


def test_conflict_cannot_be_replaced_by_an_unconfirmed_bar_on_ledger_error(
    tmp_path, iol_gateway, monkeypatch
):
    symbol = "ADRDOLA"
    path = tmp_path / "paper.db"
    store = pending(path, symbol)
    wire, args, tick = setup_collector(iol_gateway, tmp_path, symbol, path)
    rows = [bar(OPEN.replace(hour=h), nav) for h, nav in ((11, "10"), (12, "11"), (17, "11"))]
    wire.responses["bars"] = {**args, "total_bars": 3, "bars": rows}
    first = tick(AT, funds_only=True, pending_only=True)
    attempt = nav_attempt(first["fci_nav_reads"][symbol], symbol, "ARS", AT, None)
    assert attempt["nav_attempt_reason"] == "FCI_DAILY_NAV_CONFLICTING_SAME_DATE"
    assert attempt["nav_attempt_preliminary_rows"] == 3
    wire.responses["bars"] = {**args, "total_bars": 1, "bars": rows[-1:]}
    retry = AT + timedelta(hours=1)
    iol_gateway[3](3600)
    before = list(wire.calls)
    with monkeypatch.context() as lock:
        lock.setattr(reference.sqlite3, "connect", Mock(side_effect=sqlite3.OperationalError("locked")))
        held = tick(retry, funds_only=True)
        assert held["fci_collection"] == {"state": "DEFERRED", "symbol": None, "reason": HOLD}
        assert wire.calls == before
        assert not reference.cash_reference_priority(root=tmp_path, db_path=path, now=retry)
    once = tick(retry, funds_only=True, pending_only=True)
    assert once["fci_nav_reads"][symbol]["reason"] == "FCI_DAILY_NAV_PROVENANCE_INVALID"
    assert symbol not in once["fci_nav_histories"]
    iol_gateway[3](3600)
    final = tick(retry + timedelta(hours=1), funds_only=True, pending_only=True)
    mark = final["fci_nav_histories"][symbol]["marks"][OPEN.date().isoformat()]
    assert mark["nav_confirmation"]["match"] == "DAILY_BAR"
    assert wire.calls.count("bars") == 3
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_family_lifecycle_events").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("fault", ["missing", "partial", "corrupt"])
def test_operational_failures_are_not_empty_catalogues(tmp_path, monkeypatch, fault):
    db = tmp_path / jobs.DB_RELATIVE
    db.parent.mkdir(parents=True)
    if fault == "partial":
        with sqlite3.connect(db) as connection:
            connection.execute("CREATE TABLE paper_family_lifecycle (instrument)")
    if fault == "corrupt":
        db.write_bytes(b"not a sqlite database")
    monkeypatch.setattr(reference, "DEFAULT_DB", str(db))
    assert reference.fund_daily_read_due(root=tmp_path, now=AT) == {
        "due": False, "status": "BLOCKED", "reason": HOLD}
    # This direct health-worker call supplies a live parent budget; a
    # broken ledger must still defer without creating a source dispatch.
    monkeypatch.setattr(jobs, "monotonic", lambda: 100.0)
    assert jobs.refresh_pending_fund_nav(None, None, tmp_path, None, now=AT,
                                         automatic_deadline=155.0) == {
        "state": "DEFERRED", "reason": HOLD}


def test_replan_failure_retains_previous_success_and_reports_pending(monkeypatch, capsys):
    client = Mock(calls_total=2, calls_oauth=0)
    client.owner_status.return_value = {"authenticated": True}
    monkeypatch.setattr(collector, "IOLGatewayReferenceClient", lambda *a, **kw: client)
    monkeypatch.setattr(collector, "_publish_asset_evidence", lambda *a, **kw: None)
    monkeypatch.setattr(reference, "fund_daily_read_due", Mock(side_effect=[
        {"due": True}, {"due": False, "status": "BLOCKED", "reason": HOLD}]))
    monkeypatch.setattr(reference, "collect", Mock(return_value={
        "fci_collection": {"symbol": "FUND", "state": "OBSERVED"}}))
    assert collector.collect_funds(now=AT, max_steps=2) == 0
    receipt = jobs.fund_collection_receipt(capsys.readouterr().out)
    assert (receipt["state"], receipt["reason"], receipt["steps"], receipt["observed"],
            receipt["remaining"]) == ("DEFERRED", HOLD, 1, 1, 1)
