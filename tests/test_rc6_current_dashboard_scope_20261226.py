"""Retired market records may be examined in archive, never current fallback."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

NOW = datetime(2026, 12, 28, 14, tzinfo=timezone.utc)


def _db(path):
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE market_snapshots (
            id INTEGER PRIMARY KEY,symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,settlement TEXT,
            source TEXT,metadata_source TEXT,observed_at TEXT,book_at TEXT,trade_at TEXT,received_at TEXT)""")
        for index, symbol, source in ((1, "RETIRED", "PPI"), (2, "NATIVE", "IOL_REST")):
            db.execute("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (index, symbol, "ACCIONES", "BYMA", "ARS", "A-24HS", "PRODUCTION_PAPER",
                        source, *[NOW.isoformat()]*4))
        db.execute("""CREATE TABLE api_health(component TEXT,state TEXT,detail TEXT,
                    checked_at TEXT,last_success_at TEXT,source TEXT)""")
        db.executemany("INSERT INTO api_health VALUES(?,?,?,?,?,?)", [
            ("PPI_PRODUCTION_AUTH", "VERDE", "old", NOW.isoformat(), NOW.isoformat(), "PPI"),
            ("IOL_REST_AUTH", "VERDE", "unconfigured", NOW.isoformat(), NOW.isoformat(), "IOL_REST"),
        ])


def test_current_unknown_provider_filters_retired_records_but_keeps_explicit_archive():
    from rc6_trader_dashboard.projection import Projection, Store
    import er_dashboard_truth_projection_rc6 as truth
    with TemporaryDirectory() as root, patch.dict(os.environ):
        os.environ.pop("POROTA_RC6_MARKET_PROVIDER", None)
        db = Path(root) / "db.sqlite"
        _db(db)
        with patch.object(truth, "iol_truth", return_value={"source":"synthetic", "quotes":{}, "families":{}}):
            with Store(db, now=NOW) as store:
                p = Projection(store)
                assert p.market_provider == "NO_VERIFICADO" and p.native_source_scope
                rows = p.market_freshness_cohort().rows
                assert [r["symbol"] for r in rows] == ["NATIVE"]
                assert rows[0]["entry_authority"] == "NONE · diagnostics only"
                active = {r["component"]:r for r in p.sources().rows}
                assert "PPI_PRODUCTION_AUTH" not in active
                assert active["IOL_REST_AUTH"]["state"] == "NO_VERIFICADO"
                assert active["IOL_REST_AUTH"]["role"] != "PRIMARY"
            with Store(db, now=NOW) as store:
                archive = Projection(store, {"source_archive":"1"})
                assert archive.source_archive
                archived = archive.sources().rows
                assert len(archived) == 1 and archived[0]["component"] == "PPI_PRODUCTION_AUTH"
                assert archived[0]["state"] == "OPERATIONAL_ACCESS_DISABLED"
                assert archived[0]["role"] == "HISTORICAL_CONTEXT"


def test_unconfigured_current_home_and_shell_do_not_present_legacy_auth_or_market():
    from rc6_trader_dashboard.shell import _operational_strip
    from rc6_trader_dashboard.views_home import attention

    def forbidden_query(*args, **kwargs):
        raise AssertionError("legacy provider query must not run when current source is unknown")

    p = SimpleNamespace(market_provider="NO_VERIFICADO", now=NOW,
                        store=SimpleNamespace(query=forbidden_query),
                        runtime={"ppi_auth":"OK", "heartbeat_freshness":"FRESH",
                                 "market_freshness":"FRESH",
                                 "last_market_data_at":(NOW-timedelta(seconds=5)).isoformat(),
                                 "market_age":5, "real_orders_sent":0,
                                 "heartbeat_at": NOW.isoformat(), "heartbeat_age":0,
                                 "mode":"PRODUCTION_PAPER", "session_state":"MARKET_OPEN"},
                        risk=lambda **k: SimpleNamespace(rows=[{"state":"READY","freshness":"FRESH"}]))
    home, count = attention(p, SimpleNamespace(rows=[]))
    assert count == 1 and "Fuente operativa sin configuración acreditada" in home
    assert "PPI" not in home
    strip = _operational_strip(p)
    assert "Autenticación de la fuente operativa" in strip and "PPI" not in strip
    assert "el reloj previo no prueba el mercado actual" in strip
    assert "Órdenes reales" in strip


def test_pre_cutover_explicit_historical_replay_preserves_original_label():
    from rc6_trader_dashboard.views_home import attention
    replay = datetime(2026, 12, 25, 14, tzinfo=timezone.utc)
    seen = []
    def historical_query(sql, params):
        seen.append(params)
        return []
    p = SimpleNamespace(market_provider="PPI", now=replay,
                        store=SimpleNamespace(query=historical_query),
                        runtime={"ppi_auth":"ERROR","heartbeat_freshness":"FRESH"},
                        risk=lambda **k: SimpleNamespace(rows=[{"state":"READY","freshness":"FRESH"}]))
    home, _ = attention(p, SimpleNamespace(rows=[]))
    assert seen == [("PPI_PRODUCTION_MARKETDATA",)]
    assert "PPI market data" in home
