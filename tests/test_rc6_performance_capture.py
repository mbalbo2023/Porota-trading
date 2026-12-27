import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from be_paper_engine import PaperStore, PaperBroker, D, Quote
from bm_exit_supervisor import PositionExitSupervisor
from datetime import datetime, timedelta, timezone


def quote(price="100", minute=0, at=None):
    at = at or (datetime(2026, 8, 25, 14, tzinfo=timezone.utc)+timedelta(minutes=minute)).isoformat()
    price = D(price)
    return Quote("GGAL", "ACCIONES", "A-24HS", price, price-D(".1"), price+D(".1"),
                 D(1000), D(1000), at, currency="ARS", market="BYMA", metadata_source="TEST_FIXTURE",
                 book_at=at, trade_at=at, last_kind="TRADE")


@pytest.fixture(autouse=True)
def isolate_execution_ledger_from_admission_policy(monkeypatch):
    # This synthetic case tests native exit execution, not admission policy.
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")


def test_diagnostic_failure_cannot_block_exit_or_fake_fill(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    broker = PaperBroker(source)
    q = quote(at="2026-08-28T11:00:00-03:00")
    assert broker._open(q, D(".8"), {})[0]
    p = source.open_positions()[0]
    class Broken:
        def record(self, *args): raise sqlite3.OperationalError("database is locked")
    at = "2026-08-28T11:01:00-03:00"
    sup = PositionExitSupervisor(broker, clock_fn=lambda: at, telemetry=Broken())
    assert sup.supervise(p, quote(price="90", at=at), at).state == "CLOSED"
    assert len(source.recent_closed()) == 1
