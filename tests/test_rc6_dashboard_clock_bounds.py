"""Observed route500: an API year-1 clock underflows historical ART conversion."""
from datetime import datetime, timezone
import sqlite3

import pytest

from rc6_trader_dashboard.components import clock
from rc6_trader_dashboard.projection import Projection, Store
from tests.test_ws_dash_trader_terminal_08 import database, client, STAMP


@pytest.mark.parametrize('value', [
    '0001-01-01T00:00:00-03:00',
    '0001-01-01T00:00:00+00:00',
    '0001-01-01T00:00:00+14:00',
    '9999-12-31T23:59:59-12:00',
])
def test_unrepresentable_art_clock_is_unknown_without_wrapping_or_crashing(value):
    assert clock(value) == 'NO_VERIFICADO'


@pytest.mark.parametrize('value', [
    '0001-01-01T00:00:00-03:00',
    '9999-12-31T23:59:59-12:00',
])
def test_authenticated_sources_page_survives_provider_clock_bounds(database, client, value):
    with sqlite3.connect(database) as c:
        c.execute('INSERT INTO market_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (1,'PPI',STAMP,'T000','ACCIONES','BYMA','ARS','INMEDIATA',
                   '100','99','101','10','10',value,value,None))
    response = client.get('/en-vivo/fuentes')
    assert response.status_code == 200
    assert "id='terminal-content'" in response.text
    assert 'NO_VERIFICADO' in response.text
    assert 'OverflowError' not in response.text


def test_normal_source_clock_preserves_exact_art_display():
    assert clock('2026-10-16T19:58:39.739+00:00') == '16/10 16:58:39 ART'


@pytest.mark.parametrize("indexed", [False, True])
def test_exit_book_keeps_separate_exact_scanner_trade_clock(database, indexed):
    with sqlite3.connect(database) as conn:
        conn.execute("ALTER TABLE market_snapshots ADD COLUMN metadata_source TEXT")
        conn.execute("ALTER TABLE market_snapshots ADD COLUMN opening_block_reason TEXT")
        if indexed:
            conn.execute("CREATE INDEX idx_snapshot_identity ON market_snapshots"
                         "(symbol,asset_class,settlement,currency,market,id)")
        trade = "2026-12-11T18:46:29+00:00"
        trade_receipt = "2026-12-11T18:46:41.851221+00:00"
        book = "2026-12-11T18:47:09.128258+00:00"
        book_receipt = "2026-12-11T18:47:15.389698+00:00"
        conn.executemany("""INSERT INTO market_snapshots
            (id,source,observed_at,symbol,asset_class,market,currency,settlement,trade_at,
             book_at,metadata_source,opening_block_reason)
            VALUES(?,'PRODUCTION_PAPER',?,'BBAR','ACCIONES','BYMA',?,'A-24HS',?,?,'IOL_REST',?)""", [
                (1, trade_receipt, "ARS", trade, trade, ""),
                (2, book_receipt, "ARS", None, book, "IOL_EXIT_OBSERVATION_ONLY"),
                (3, book_receipt, "USD", None, book, "IOL_EXIT_OBSERVATION_ONLY"),
            ])
    with Store(database, now=datetime(2026, 12, 11, 18, 47, 20, tzinfo=timezone.utc)) as store:
        rows = {row["currency"]: row for row in Projection(store).market_freshness_cohort().rows}
        assert not store.errors
    ars, usd = rows["ARS"], rows["USD"]
    assert (ars["book_at"], ars["received_at"], ars["trade_at"], ars["trade_receipt_at"]) == (
        book, book_receipt, trade, trade_receipt)
    assert ars["trade_freshness"] == "FRESH" and ars["source"] == "IOL_REST"
    assert usd["trade_at"] is None and usd["trade_freshness"] == "NO_VERIFICADO"
    assert "lector EXIT" in usd["trade_at_reason"]
