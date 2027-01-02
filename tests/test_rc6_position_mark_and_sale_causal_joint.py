"""Joint regression of independent same-cut position mark and sale evidence."""
from datetime import timedelta
import sqlite3
from decimal import Decimal

from tests.test_rc6_open_sale_cash_causal_cut import measured, set_sale_clock
from tests.test_rc6_trader_same_cut_position_render import db, residual_db
from tests.test_ws_dash_trader_terminal_08 import NOW


def test_future_sale_and_reversed_quote_receipt_do_not_promote_inconsistent_projection(residual_db):
    set_sale_clock(residual_db, (NOW + timedelta(microseconds=1)).isoformat())
    with sqlite3.connect(residual_db) as writer:
        writer.execute("""UPDATE paper_position_marks SET mark_price='110',book_at=?,marked_at=?
                          WHERE paper_id='open-1'""",
                       (NOW.isoformat(), (NOW - timedelta(microseconds=1)).isoformat()))
    expected, projected, detail = measured(residual_db)
    key, ids, remaining, fee = expected
    assert key == projected["paper_id"] and ids == ()
    assert Decimal(projected["remaining_quantity"]) == remaining == 10
    assert Decimal(projected["paid_exit_cost"]) == fee == 0
    assert projected["exit_fills"] == []
    assert detail["Ventas parciales"] == "Sin ventas parciales"
    assert detail["Costos de salida incurridos"] == "0,00 ARS"
    assert projected["freshness"] == "NO_VERIFICADO"
    assert projected["unrealized_pnl"] is None
    assert "99,00" not in detail["PnL no realizado medido"]
