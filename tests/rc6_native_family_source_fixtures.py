"""Synthetic source fixtures independent of any retired family evaluator."""
import json,sqlite3
from datetime import datetime,timedelta,timezone

AT = datetime(2026, 10, 2, 15, 4, tzinfo=timezone.utc)


def instrument(ticker, family, *, settlement="A-24HS", currency="ARS", market="BYMA"):
    return {"ticker": ticker, "instrument_type": family, "market": market,
            "currency": currency, "settlement": settlement, "status": "AVAILABLE",
            "capability": "READY_PAPER_SPOT" if family in {"ACCIONES", "CEDEARS", "ETFS"} else "NEEDS_SPECIALIZED_CONTRACT"}


def clocked(value, *, source_at=AT, received_at=AT, source="FIXTURE_PROVIDER"):
    return {"value": value, "source": source, "source_at": source_at.isoformat(), "received_at": received_at.isoformat()}


def fixture_db(tmp_path, catalog):
    path = tmp_path / "observer.db"
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE financial_instrument_catalog(ticker TEXT,instrument_type TEXT,market TEXT,
            currency TEXT,settlement TEXT,status TEXT,capability TEXT,last_seen_at TEXT,metadata_json TEXT);
        CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,source TEXT,symbol TEXT,asset_class TEXT,
            market TEXT,currency TEXT,settlement TEXT,last TEXT,bid TEXT,ask TEXT,bid_size TEXT,
            ask_size TEXT,observed_at TEXT,trade_at TEXT,book_at TEXT,contract_json TEXT);
        CREATE TABLE paper_equity_by_currency(id INTEGER PRIMARY KEY,measured_at TEXT,currency TEXT,cash TEXT);
        CREATE TABLE untouched_lifecycle(id INTEGER PRIMARY KEY,status TEXT);
        INSERT INTO untouched_lifecycle VALUES(1,'OPEN');
    """)
    for row in catalog:
        connection.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?)",
            (*[row[key] for key in ("ticker", "instrument_type", "market", "currency", "settlement", "status", "capability")], AT.isoformat(), "{}"))
    connection.execute("INSERT INTO paper_equity_by_currency VALUES(1,?,?,?)", (AT.isoformat(), "ARS", "500000"))
    connection.commit()
    connection.close()
    return path


def snapshot(path, record, *, price=100, bid=99.95, ask=100.05, bid_size=100, ask_size=100,
             source_at=AT, received_at=AT, book_at=None):
    contract = {"family": record["instrument_type"], "cash_multiplier": "1", "metadata_source": "VERIFIED_EQUITY_SPOT_POLICY"}
    if record["instrument_type"] not in {"ACCIONES", "CEDEARS", "ETFS"}:
        contract = {}
    connection = sqlite3.connect(path)
    connection.execute("""INSERT INTO market_snapshots(source,symbol,asset_class,market,currency,settlement,
        last,bid,ask,bid_size,ask_size,observed_at,trade_at,book_at,contract_json)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", ("PPI", record["ticker"], record["instrument_type"],
        record["market"], record["currency"], record["settlement"], price,bid,ask,bid_size,ask_size,
        received_at.isoformat(), source_at.isoformat(), (book_at or source_at).isoformat(), json.dumps(contract)))
    connection.commit()
    connection.close()


def by_ticker(report):
    return {row["identity"][0]: row for row in report["instruments"]}


def source_row(record, **fields):
    return {**record, "source": "FIXTURE_PROVIDER", "source_at": AT.isoformat(),
            "received_at": AT.isoformat(), **fields}
