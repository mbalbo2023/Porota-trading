"""Independent bounded ordinary-spot OPEN sale/cash same-cut regression.

Synthetic fixture only; no universal, browser, host, or runtime admission.
Use raw ledger rows + Decimal + aware clocks, not Projection, partition, or
the renderer's financial arithmetic, for the expected sale/cost evidence.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import sqlite3
import time

from bs4 import BeautifulSoup
import pytest

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection, Store
from rc6_workspace_identity_contract import exact_paper_ledger_zero
from tests.test_rc6_trader_same_cut_position_render import db, residual_db
from tests.test_ws_dash_trader_terminal_08 import NOW


def source_facts(connection, cut):
    # One named ordinary spot root and at most 256 sale fills. Compare exact
    # joined IDs in both directions before deciding which amounts exist at cut.
    root, = connection.execute("""SELECT paper_id,quantity,opened_at FROM paper_positions
        WHERE source='PRODUCTION_PAPER' AND status='OPEN' AND asset_class='ACCIONES'""").fetchall()
    opened = datetime.fromisoformat(root["opened_at"])
    source = connection.execute("""SELECT f.id,f.filled_at,f.quantity,f.costs,
        s.paper_id AS sale_parent
        FROM paper_fills f LEFT JOIN paper_spot_sales s ON s.fill_id=f.id
        WHERE f.paper_id=? AND f.source='PRODUCTION_PAPER' AND f.side='SELL_SIMULATED'
        ORDER BY f.id LIMIT 257""", (root["paper_id"],)).fetchall()
    side_ids = connection.execute("SELECT fill_id FROM paper_spot_sales WHERE paper_id=? LIMIT 257",
                                  (root["paper_id"],)).fetchall()
    assert len(source) <= 256 and len(side_ids) <= 256
    assert {r["id"] for r in source} == {r["fill_id"] for r in side_ids}
    assert all(f["sale_parent"] == root["paper_id"] for f in source)
    visible = []
    for f in source:
        try:
            stamped = datetime.fromisoformat(f["filled_at"])
            if stamped.utcoffset() is None or stamped < opened:
                return None
        except (TypeError, ValueError):
            return None
        if stamped <= cut:
            q, fee = Decimal(f["quantity"]), Decimal(f["costs"])
            assert q.is_finite() and fee.is_finite() and q > 0 and fee >= 0
            visible.append((f["id"], q, fee))
    return (
        root["paper_id"],
        tuple(f[0] for f in visible),
        Decimal(root["quantity"]) - sum((f[1] for f in visible), Decimal(0)),
        sum((f[2] for f in visible), Decimal(0)),
    )


def measured(db):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with Store(db, now=NOW) as store:
        assert store.connection is not None and store.connection.in_transaction
        assert not store.errors
        with store.guard_snapshot(time.monotonic() + 5) as guard:
            assert exact_paper_ledger_zero(store.connection)
            assert store.connection.execute("PRAGMA query_only").fetchone()[0] == 1
            expected = source_facts(store.connection, NOW)
            row, = Projection(store).positions().rows
            document, _ = routes.build_page("/riesgo/posiciones", {}, db, _store=store)
            assert guard.valid()
            table = BeautifulSoup(document, "html.parser").select_one("table#main-table")
            tr, = table.select("tbody tr[data-row=true]")
            assert tr["id"] == "main-table-" + hashlib.sha256(b"open-1:0").hexdigest()[:12]
            dialog, = tr.select("dialog")
            details = {dt.get_text(strip=True): dt.find_next_sibling("dd").get_text(" ", strip=True)
                       for dt in dialog.select("div.dialog-body > dl.facts > div > dt")}
        assert store.connection.in_transaction
    assert before == hashlib.sha256(db.read_bytes()).hexdigest()
    return expected, row, details


def set_sale_clock(db, stamp):
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE paper_fills SET filled_at=? WHERE id=2", (stamp,))


def add_future_sale(db):
    future = (NOW + timedelta(microseconds=1)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("""INSERT INTO paper_fills VALUES
            (3,'open-1','PRODUCTION_PAPER','SELL_SIMULATED',?,'2','110','0.2','0')""", (future,))
        conn.execute("""INSERT INTO paper_spot_sales VALUES
            (3,'open-1','0.2','20','19.6','219.8',?,'fixture','fixture')""", (future,))


@pytest.mark.parametrize("mode", ("future_only", "mixed_cut_and_future", "exact_cut_offset"))
def test_independent_same_cut_open_cash_and_visible_partial_sales(residual_db, mode):
    if mode == "future_only":
        set_sale_clock(residual_db, (NOW + timedelta(microseconds=1)).isoformat())
    elif mode == "mixed_cut_and_future":
        add_future_sale(residual_db)
    else:
        # Same absolute instant in a different timezone, not a lexical compare.
        set_sale_clock(residual_db, NOW.astimezone(timezone(timedelta(hours=-3))).isoformat())
    expected, projected, details = measured(residual_db)
    key, ids, remaining, fee = expected
    summary = "Una venta parcial acreditada" if len(ids) == 1 else "Sin ventas parciales"
    assert details["Ventas parciales"] == summary
    assert details["Costos de salida incurridos"] == f"{fee:.2f}".replace(".", ",") + " ARS"
    assert projected["paper_id"] == key
    assert Decimal(projected["remaining_quantity"]) == remaining
    assert [f["asiento"] for f in projected["exit_fills"]] == list(ids)
    assert Decimal(projected["paid_exit_cost"]) == fee
    assert projected["sale_summary"] == summary


@pytest.mark.parametrize("stamp", ("malformed", "2026-10-05T15:00:00+00:00"))
def test_unknown_or_before_open_clock_is_not_a_zero_or_credited_sale(residual_db, stamp):
    set_sale_clock(residual_db, stamp)
    expected, projected, details = measured(residual_db)
    assert expected is None
    assert details["Ventas parciales"] == "El ledger no pudo conciliar las ventas de esta posición."
    assert details["Costos de salida incurridos"] == "No se pudo conciliar el costo de los fills de salida."
    assert projected["exit_fills"] == []
    assert projected.get("paid_exit_cost") is None
    assert projected["sale_summary"] == details["Ventas parciales"]
