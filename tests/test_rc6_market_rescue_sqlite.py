"""Protect read-only PAPER selection paths against unbounded SQLite scans."""
from datetime import datetime, timezone
import sqlite3

from be_paper_engine import PaperStore
from bf_production_paper_observer import _support_schema
from cf_intraday_scalping import init_schema as init_intraday_schema
from rc6_dynamic_universe.runtime import read_runtime


AT = datetime(2026, 10, 14, 15, 30, tzinfo=timezone.utc)


def _plan(connection, sql, *params):
    return " | ".join(row[3] for row in connection.execute(
        "EXPLAIN QUERY PLAN " + sql, params))


def test_live_selection_query_shapes_are_indexed_and_read_only(tmp_path):
    store = PaperStore(str(tmp_path / "paper.db"))
    _support_schema(store)
    init_intraday_schema(store)
    # Repeat initialization as the parent does after a container replacement.
    _support_schema(store)
    init_intraday_schema(store)
    with store.connect() as connection:
        catalog = _plan(connection, """SELECT ticker FROM financial_instrument_catalog
            WHERE status='AVAILABLE' AND substr(upper(capability),1,11)='READY_PAPER'
            ORDER BY instrument_type,market,currency,ticker,settlement LIMIT ?""", 20001)
        full = _plan(connection, """SELECT ticker FROM financial_instrument_catalog
            ORDER BY instrument_type,market,currency,ticker,settlement LIMIT ?""", 20001)
        intraday = _plan(connection, """SELECT event_at FROM ppi_intraday_points
            WHERE julianday(event_at)>=julianday(?) AND julianday(event_at)<=julianday(?)
              AND julianday(first_received_at)<=julianday(?)
              AND julianday(last_verified_at)<=julianday(?)
            ORDER BY julianday(event_at) DESC LIMIT ?""", AT.isoformat(),
            AT.isoformat(), AT.isoformat(), AT.isoformat(), 20001)
        snapshots = _plan(connection, """SELECT observed_at FROM market_snapshots NOT INDEXED
            WHERE id >= (SELECT MIN(id) FROM market_snapshots
                WHERE julianday(observed_at)<=julianday(?)
                  AND julianday(observed_at)>=julianday(?))
              AND julianday(observed_at)<=julianday(?)
              AND julianday(observed_at)>=julianday(?)
            ORDER BY id DESC LIMIT ?""", AT.isoformat(), AT.isoformat(),
            AT.isoformat(), AT.isoformat(), 20001)
        events = _plan(connection, """SELECT event_at FROM paper_events
            WHERE event_type IN ('INTRADAY_SCALPING_UNSUPPORTED','INTRADAY_SCALPING_ERROR')
              AND julianday(event_at)>=julianday(?) AND julianday(event_at)<=julianday(?)
            ORDER BY id DESC LIMIT 200""", AT.isoformat(), AT.isoformat())
        assert "idx_rc6_catalog_contract_order" in catalog
        assert "idx_rc6_catalog_contract_order" in full
        assert "TEMP B-TREE" not in catalog + full
        assert "idx_rc6_intraday_event_jd" in intraday
        assert "USING INTEGER PRIMARY KEY" in snapshots
        assert "idx_rc6_market_snapshot_observed_jd" in snapshots
        assert "TEMP B-TREE" not in snapshots
        assert "idx_rc6_paper_event_type_at_jd" in events
    with sqlite3.connect(store.path) as observer:
        before = observer.execute("PRAGMA data_version").fetchone()[0]
        diagnostics = {}
        data = read_runtime(store.path, as_of=AT, query_budget_seconds=1.5,
                            market_provider="IOL_REST", live_selection=True, diagnostics=diagnostics)
        assert "CATALOG_READY" in diagnostics["plans"]
        assert "CATALOG_FULL" not in diagnostics["plans"]
        catalog_plan = " | ".join(diagnostics["plans"]["CATALOG_READY"])
        snapshots_plan = " | ".join(diagnostics["plans"]["MARKET_SNAPSHOTS"])
        assert "idx_rc6_catalog_contract_order" in catalog_plan
        assert "idx_rc6_market_snapshot_observed_jd" in snapshots_plan
        assert "USING INTEGER PRIMARY KEY" in snapshots_plan
        assert "TEMP B-TREE" not in catalog_plan + snapshots_plan
        after = observer.execute("PRAGMA data_version").fetchone()[0]
    assert data["source_database_effect"] == "READ_ONLY"
    assert data["safety"] == {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0,
                              "real_routes": "NOT_CALLED"}
    assert after == before


def test_bounded_snapshot_rowid_scan_preserves_filtered_newest_first_semantics():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY, observed_at TEXT)")
    connection.execute("CREATE INDEX idx_rc6_market_snapshot_observed_jd "
                       "ON market_snapshots(julianday(observed_at),id)")
    connection.executemany("INSERT INTO market_snapshots VALUES(?,?)", [
        (1, "2026-10-14T15:30:00+00:00"),
        (2, "2026-10-13T15:30:00+00:00"),
        (3, "2026-10-14T15:10:00+00:00"),
        (4, "2026-10-15T15:30:00+00:00"),
        (5, "2026-10-14T15:20:00+00:00"),
    ])
    predicate = """WHERE julianday(observed_at)<=julianday(?)
        AND julianday(observed_at)>=julianday(?) ORDER BY id DESC LIMIT ?"""
    parameters = ("2026-10-14T15:40:00+00:00",
                  "2026-10-14T00:00:00+00:00", 2)
    before = connection.execute("SELECT id FROM market_snapshots " + predicate,
                                parameters).fetchall()
    bounded = """WHERE id >= (SELECT MIN(id) FROM market_snapshots
        WHERE julianday(observed_at)<=julianday(?)
          AND julianday(observed_at)>=julianday(?))
        AND julianday(observed_at)<=julianday(?)
        AND julianday(observed_at)>=julianday(?)
        ORDER BY id DESC LIMIT ?"""
    args = parameters[:2] + parameters
    after = connection.execute("SELECT id FROM market_snapshots NOT INDEXED " + bounded,
                               args).fetchall()
    assert after == before == [(5,), (3,)]
    plan = _plan(connection, "SELECT id FROM market_snapshots NOT INDEXED " + bounded,
                 *args)
    assert "USING INTEGER PRIMARY KEY" in plan
    assert "idx_rc6_market_snapshot_observed_jd" in plan
    assert "TEMP B-TREE" not in plan
    missing = ("2026-10-12T16:00:00+00:00", "2026-10-12T00:00:00+00:00", 2)
    assert connection.execute("SELECT id FROM market_snapshots NOT INDEXED " + bounded,
                              missing[:2] + missing).fetchall() == []
