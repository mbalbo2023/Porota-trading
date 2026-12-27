"""Native selector fixture seeds, without an alternate runtime."""
from datetime import datetime, timedelta, timezone
from be_paper_engine import PaperStore, Quote, D
from bf_production_paper_observer import _support_schema
from cf_intraday_scalping import init_schema
from rc6_dynamic_universe.common import identity

OPEN = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)
PRE = OPEN - timedelta(minutes=10)


def make_store(tmp_path, count=25):
    store = PaperStore(str(tmp_path / "paper.db"))
    _support_schema(store)
    init_schema(store)
    assets = [dict(ticker=f"S{n}", instrument_type="ACCIONES", market="BYMA",
        currency="ARS", settlement="A-24HS", status="AVAILABLE", capability="READY_PAPER_SPOT")
        for n in range(count)]
    with store.connect() as c:
        for a in assets:
            c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (*identity(a), "FIXTURE", "fixture", PRE.isoformat(), "test", "AVAILABLE", "READY_PAPER_SPOT", "{}"))
    return store, assets


def quote(asset, at, bid="100", ask="100.2"):
    return Quote(asset["ticker"], asset["instrument_type"], asset["settlement"],
        D(bid), D(bid), D(ask), D(1000), D(1000), at.isoformat(),
        currency="ARS", market="BYMA", metadata_source=f"PPI_CATALOG:{PRE.isoformat()}",
        book_at=at.isoformat(), trade_at=at.isoformat(), last_kind="TRADE")
