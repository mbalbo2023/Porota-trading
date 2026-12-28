"""Native successors of the retired family observation projection.

Its historical synthesized analytics, feature clocks and option lab selection
remain in the pre-retirement Git history. Current family contracts and route
owners must never substitute an equity evaluator or grant entry authority.
The actual provider clocks and units remain covered by
`test_rc6_iol_family_reference.py`, native fixed-income, FCI, and option
contract tests; those are not synthetic family-report handlers.
"""
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from be_paper_engine import PaperStore, Quote, D
from bf_production_paper_observer import _support_schema
from cf_intraday_scalping import init_schema
from rc6_dynamic_universe.routing import strategy_route
from rc6_dynamic_universe.runtime import read_runtime
from rc6_paper_admission_gate import iol_market_quote_reason
from rc6_quote_snapshot_read_contract import latest_quote_row, quote_from_snapshot
from bs_instrument_contracts import InstrumentContract

AT = datetime(2026, 10, 2, 15, 4, tzinfo=timezone.utc)
FAMILIES = ("ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES", "FUTUROS", "CAUCIONES", "FCI")
SYMBOLS = ("GGAL", "AAPL", "SPY", "AL30", "S31O6", "YMCJO", "GGALC100", "DLR/OCT26", "CAU3", "FUND1")


def fixture_db(tmp_path):
    store = PaperStore(str(tmp_path / "observer.db"))
    _support_schema(store)
    init_schema(store)
    with store.connect() as db:
        for ticker, family in zip(SYMBOLS, FAMILIES):
            market = "A3" if family == "FUTUROS" else "BYMA"
            term = "INMEDIATA" if family in {"CAUCIONES", "OPCIONES", "FUTUROS"} else "A-24HS"
            capability = "READY_PAPER_SPOT" if family in FAMILIES[:3] else "NEEDS_SPECIALIZED_CONTRACT"
            db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (ticker, family, market, "ARS", term, "FIXTURE", "fixture", AT.isoformat(), "test", "AVAILABLE", capability, "{}"))
    return store


def quote(at=AT, *, bid="99.95", ask="100.05", size="100"):
    key = ["GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"]
    stamp = at.isoformat()
    terms = InstrumentContract("GGAL", "ACCIONES", "ARS", "BYMA", "A-24HS", D(1), D(1), "IOL_REST")
    proof = dict(identity=key, gateway_generation="b"*64, trade_at=stamp, price="100",
                 received_at=stamp, quote_received_at=stamp)
    return Quote("GGAL", "ACCIONES", "A-24HS", D(100), D(bid), D(ask), D(size), D(size), stamp,
        currency="ARS", market="BYMA", metadata_source="IOL_REST", contract=terms,
        trade_at=stamp, book_at=stamp, last_kind="TRADE", iol_trade_evidence=proof)


def test_all_ten_family_routes_without_generic_fallback_or_mutation(tmp_path):
    store = fixture_db(tmp_path)
    engine = {"ACCIONES": "EQUITY_SPOT", "CEDEARS": "EQUITY_SPOT", "ETFS": "EQUITY_SPOT",
              "BONOS": "FIXED_INCOME_ANALYTICS", "LETRAS": "FIXED_INCOME_ANALYTICS",
              "OBLIGACIONES": "FIXED_INCOME_ANALYTICS", "OPCIONES": "OPTION_STRUCTURE",
              "FUTUROS": "FUTURES_LIFECYCLE", "CAUCIONES": "TREASURY", "FCI": "FUND_NAV"}
    for family in FAMILIES:
        route = strategy_route(family)
        assert route["engine"] == engine[family]
        assert route["generic_equity"] is (family in FAMILIES[:3])
        assert route["scalping_scanner_eligible"] is (family in FAMILIES[:3])
        assert route["entry_authority"] is False and route["financial_family_quotas"] is False
    assert strategy_route("UNKNOWN")["engine"] == "UNSUPPORTED"
    with sqlite3.connect(store.path) as observer:
        before = observer.execute("PRAGMA data_version").fetchone()[0]
        cut = read_runtime(store.path, as_of=AT, market_provider="IOL_REST", live_selection=True)
        assert {row["ticker"] for row in cut["catalog"]} == set(SYMBOLS[:3])
        assert cut["full_catalog"] is None and cut["source_database_effect"] == "READ_ONLY"
        assert cut["safety"]["real_orders_sent"] == 0
        assert observer.execute("SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0] == 10
        assert observer.execute("PRAGMA data_version").fetchone()[0] == before


def test_new_invalid_book_and_future_capture_do_not_reinstate_receipt(tmp_path):
    store = fixture_db(tmp_path)
    position = dict(symbol="GGAL", asset_class="ACCIONES", market="BYMA", currency="ARS", settlement="A-24HS")
    def latest():
        with store.connect() as db:
            return quote_from_snapshot(latest_quote_row(db, position))
    store.add_quote(quote(AT-timedelta(seconds=20)))
    assert not iol_market_quote_reason(latest(), AT)
    store.add_quote(quote(bid="0", ask="0", size="0"))
    assert iol_market_quote_reason(latest(), AT) == "IOL_BOOK_TWO_SIDED_UNVERIFIED"
    store.add_quote(quote(AT+timedelta(seconds=1)))
    assert iol_market_quote_reason(latest(), AT)
    with store.connect() as db:
        assert latest_quote_row(db, position | {"currency": "UNKNOWN"}) is None


def test_native_selection_source_safety_and_bounded_partial_read(tmp_path):
    store = fixture_db(tmp_path)
    store.add_quote(quote())
    with store.connect() as db:
        cols = [r[1] for r in db.execute("PRAGMA table_info(market_snapshots)") if r[1] != "id"]
        # More observations than requested, without multiplying identities or
        # making provider calls. Retain an explicit partial-coverage label.
        names = ",".join(cols)
        db.execute(f"""INSERT INTO market_snapshots({names}) SELECT {names} FROM
            market_snapshots, (WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<51) SELECT x FROM n)""")
    cut = read_runtime(store.path, as_of=AT, row_limit=50, market_provider="IOL_REST", live_selection=True)
    assert cut["observation_read_truncated"] is True and len(cut["catalog"]) == 3
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError, match="PAPER_SAFETY_REQUIRED"):
        read_runtime(store.path, as_of=AT, market_provider="IOL_REST", live_selection=True)
