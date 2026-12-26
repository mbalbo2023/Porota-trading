"""Native IOL operational truth is independent of historical source receipts."""
from datetime import datetime, timedelta, timezone
import sqlite3

import er_dashboard_truth_projection_rc6 as truth
from rc6_trader_dashboard.projection import Projection, Store


NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
STAMP = NOW.isoformat()


def make_db(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE api_health(component TEXT PRIMARY KEY, state TEXT, detail TEXT,
                checked_at TEXT, last_success_at TEXT, source TEXT);
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, process_state TEXT,
                session_state TEXT, ppi_auth TEXT, real_orders_sent INTEGER, heartbeat_at TEXT,
                last_market_data_at TEXT, detail TEXT);
            CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY, source TEXT, metadata_source TEXT,
                symbol TEXT, asset_class TEXT, market TEXT, currency TEXT, settlement TEXT,
                observed_at TEXT, book_at TEXT, trade_at TEXT);
        """)
        db.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER','RUNNING','MARKET_CLOSED','OK',0,?,NULL,'')", (STAMP,))
        receipts = [
            ("IOL_REST_AUTH", "ROJO", "Native auth failure", STAMP, None, "IOL_REST"),
            ("PPI_PRODUCTION_AUTH", "VERDE", "Original successful check", STAMP, STAMP, "Runtime"),
            ("LEGACY_CHECK", "VERDE", "Original attribution", STAMP, STAMP, "PPI_PRODUCTION"),
        ]
        receipts += [(f"WORKER_{i:02d}", "VERDE", "Worker", STAMP, STAMP, "PAPER") for i in range(13)]
        receipts += [(f"PPI_ARCHIVE_{i:02d}", "VERDE", "Original", STAMP, STAMP, "PPI") for i in range(11)]
        db.executemany("INSERT INTO api_health VALUES(?,?,?,?,?,?)", receipts)
        db.executemany("INSERT INTO market_snapshots VALUES(?,'PRODUCTION_PAPER',?,?,'ACCIONES','BYMA','ARS','INMEDIATA',?,?,?)", [
            (1, "IOL_REST", "NATIVE", STAMP, STAMP, STAMP),
            (2, "PPI", "NATIVE", STAMP, STAMP, STAMP),
            (3, "PPI", "LEGACY", STAMP, STAMP, STAMP),
            (4, None, "AMBIGUOUS", STAMP, STAMP, STAMP),
        ])


def test_active_integration_and_explicit_archive_have_disjoint_pagination_and_provenance(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(truth, "iol_truth", lambda: {"source": "IOL cache by section", "quotes": {}, "families": {}})
    path = tmp_path / "observer.db"
    make_db(path)
    with Store(path, now=NOW) as store:
        first = Projection(store).sources()
        second = Projection(store, {"offset": "10"}).sources()
        archive = Projection(store, {"source_archive": "1"}).sources()
        last = Projection(store, {"source_archive": "1", "offset": "10"}).sources()
        active = first.rows + second.rows
        historical = archive.rows + last.rows
        assert not store.errors
        assert len(active) == first.total == second.total == 15
        assert len(historical) == archive.total == last.total == 13
        assert len({row["component"] for row in active + historical}) == 28
        assert all(not row["component"].startswith("PPI") and row["component"] != "LEGACY_CHECK" for row in active)
        assert all(row["role"] == "HISTORICAL_CONTEXT" and row["state"] == "OPERATIONAL_ACCESS_DISABLED"
                   and row["check_freshness"] == "NO_VERIFICADO" and row["observed_state"] == "VERDE" for row in historical)
        original = next(row for row in historical if row["component"] == "LEGACY_CHECK")
        assert (original["source"], original["as_of"], original["detail"]) == ("PPI_PRODUCTION", STAMP, "Original attribution")
        assert Projection(store).iol_authentication["state"] == "ROJO"
    # Archive projection does not alter the receipts it renders.
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT state,source,detail FROM api_health WHERE component='LEGACY_CHECK'").fetchone() == (
            "VERDE", "PPI_PRODUCTION", "Original attribution")


def test_current_native_auth_cannot_use_legacy_green_or_stale_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    path = tmp_path / "observer.db"
    make_db(path)
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        query = lambda sql, params=(): [dict(row) for row in db.execute(sql, params)]
        table = lambda name: db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None
        def runtime():
            return truth.build(query, table, now=NOW, quote_payload={}, family_payload={})["runtime"]
        native = runtime()
        assert native["market_provider"] == "IOL_REST"
        assert native["market_authentication"]["state"] == "ROJO"
        assert native["market_authentication"]["source"] == "api_health.IOL_REST_AUTH"
        assert native["ppi_auth"] == "OK" and native["ppi_auth_scope"] == "HISTORICAL_COMPATIBILITY_ONLY"
        assert native["real_orders_sent"] == 0
        for state, clock in (("VERDE", (NOW - timedelta(seconds=181)).isoformat()),
                             ("VERDE", (NOW + timedelta(seconds=1)).isoformat()),
                             ("VERDE", "invalid"), ("AMARILLO", STAMP)):
            db.execute("UPDATE api_health SET state=?, checked_at=? WHERE component='IOL_REST_AUTH'", (state, clock))
            assert runtime()["market_authentication"]["state"] == "NO_VERIFICADO"
        db.execute("DELETE FROM api_health WHERE component='IOL_REST_AUTH'")
        assert runtime()["market_authentication"]["state"] == "NO_VERIFICADO"


def test_current_market_cohort_requires_native_provenance(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    path = tmp_path / "observer.db"
    make_db(path)
    with Store(path, now=NOW) as store:
        rows = Projection(store).market_freshness_cohort().rows
        assert not store.errors
    assert [(row["symbol"], row["source"], row["book_freshness"]) for row in rows] == [
        ("NATIVE", "IOL_REST", "FRESH")
    ]
