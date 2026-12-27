"""Exact synthetic PAPER market fixtures, decoupled from retired test owners.

The dates, identities, payload values, and expected native projection are preserved
from the historical tests. They are test inputs, not live market evidence.
"""
from datetime import datetime, timedelta, timezone
from be_paper_engine import PaperStore, Quote, D
from bf_production_paper_observer import _support_schema
from cf_intraday_scalping import init_schema
from rc6_dynamic_universe.common import identity
import rc6_iol_family_reference as reference

AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)

KEY = ("S29E7", "LETRAS", "BYMA", "ARS", "A-24HS")

def letter_record():
    known = (AT - timedelta(minutes=15)).isoformat()
    maturity = "2027-01-29"
    identity = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))
    asset = {"symbol": KEY[0], "type": KEY[1], "market": "BCBA", "currency": "ARS",
             "term": "T1", "units_per_lot": 100}

    def flow(nominal):
        return {"period_number": 1, "date": maturity, "opening_balance": nominal,
                "amortization": nominal, "interest": 0, "cash_flow": nominal,
                "residual_balance": 0}

    analytics = {"ticker": KEY[0], "calculation_date": known,
                 "calculation_inputs": {"maturity_date": maturity}, "cashflow": [flow(100)]}
    simulation = {"ticker": KEY[0], "calculation_date": known,
                  "maturity_date": maturity, "settlement_date": "2026-12-10",
                  "nominals": 1, "dirty_price_per100": 99,
                  "amount_invested_ars": .99, "amount_invested": .99,
                  "payment_currency": "ARS", "total_to_collect": 1, "cash_flows": [flow(1)]}
    result = reference.fixed_reference_row(
        identity, asset, analytics, simulation,
        {"unit_price": .99, "trade": {"lot_price": {"currency": "ARS", "value": 99}}},
        observed_at=known, received_at=known)
    assert result["fixed_income_analytics"]["provider_flow_status"] == "RECONCILED_PROVIDER_CALCULATION"
    return result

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
