"""A position mark needs a causally ordered receipt, not two isolated clocks."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sqlite3
import time

from bs4 import BeautifulSoup
import pytest

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection, Store
from scripts.rc6_trader_sql_audit import audit_open_positions
from tests.test_rc6_trader_same_cut_position_render import db, residual_db
from tests.test_ws_dash_trader_terminal_08 import NOW
from test_production_paper_v1634 import partial_spot


@pytest.mark.parametrize("case", ["reverse_pair", "invalid_clock", "pre_entry_receipt",
                                  "negative", "zero", "nonfinite", "malformed_price", "equal_offset"])
def test_paper_equity_fallback_rejects_invalid_mark_without_rewriting_ledger(partial_spot, case):
    broker, p, quote, _ = partial_spot()
    cut = datetime.fromisoformat(quote.observed_at)
    # Ledger source, independent of broker's mark/exposure implementation.
    with closing(broker.store.connect()) as c, c:
        raw = c.execute("SELECT opened_at,entry_price,quantity,entry_cost FROM paper_positions WHERE paper_id=?",
                        (p["paper_id"],)).fetchone()
        opened = datetime.fromisoformat(raw["opened_at"])
        book, recorded = cut.isoformat(), cut.isoformat()
        price = "110"
        if case == "reverse_pair":
            recorded = (cut - timedelta(microseconds=1)).isoformat()
            # Isolate book>receipt, with receipt still after open.
            cut += timedelta(seconds=2)
            book = (opened + timedelta(seconds=1)).isoformat()
            recorded = (opened + timedelta(microseconds=1)).isoformat()
        elif case == "invalid_clock":
            recorded = "malformed"
        elif case == "pre_entry_receipt":
            book = recorded = (opened - timedelta(microseconds=1)).isoformat()
        elif case in ("negative", "zero", "nonfinite", "malformed_price"):
            price = {"negative": "-5", "zero": "0", "nonfinite": "NaN", "malformed_price": "foo"}[case]
        else:
            book = cut.astimezone(timezone(timedelta(hours=-3))).isoformat()
        mark_receipt = (p["paper_id"], price, book, recorded)
        c.execute("INSERT INTO paper_position_marks VALUES(?,?,?,?)", mark_receipt)
    entry, qty, fee = Decimal(raw["entry_price"]), Decimal(raw["quantity"]), Decimal(raw["entry_cost"])
    expected_mark = Decimal(price) if case == "equal_offset" else entry
    result = broker.mark_equity({}, as_of=cut.isoformat())["ARS"]
    assert result["exposure"] == expected_mark * qty
    assert result["unrealized_pnl"] == (expected_mark - entry) * qty - fee
    with closing(broker.store.connect()) as c:
        equity = c.execute("SELECT exposure,unrealized_pnl FROM paper_equity_by_currency "
                           "WHERE currency='ARS' ORDER BY id DESC LIMIT 1").fetchone()
        assert tuple(map(Decimal, equity)) == (result["exposure"], result["unrealized_pnl"])
        quality = c.execute("SELECT state,stale_positions FROM paper_valuation_quality WHERE currency='ARS'").fetchone()
        assert tuple(quality) == ("STALE_MARKS", 1)
        persisted = c.execute("SELECT * FROM paper_position_marks WHERE paper_id=?", (p["paper_id"],)).fetchone()
        assert tuple(persisted) == mark_receipt  # no rewrite, no invented quote
        assert c.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("case", ("reverse_pair", "equal_offset", "pre_entry_receipt"))
def test_independent_same_cut_dashboard_refuses_impossible_clock_pair(residual_db, case):
    with sqlite3.connect(residual_db) as w:
        opened_raw = w.execute("SELECT opened_at FROM paper_positions WHERE paper_id='open-1'").fetchone()[0]
        opened = datetime.fromisoformat(opened_raw)
        book, recorded = NOW.isoformat(), NOW.isoformat()
        if case == "reverse_pair":
            recorded = (NOW - timedelta(microseconds=1)).isoformat()
        elif case == "pre_entry_receipt":
            # Opening is 5m older than cut in inherited fixture; move opening/
            # opening fill to 1s before cut, with impossible receipt just prior.
            opened = NOW - timedelta(seconds=1)
            w.execute("UPDATE paper_positions SET opened_at=? WHERE paper_id='open-1'", (opened.isoformat(),))
            w.execute("UPDATE paper_fills SET filled_at=? WHERE id=1", (opened.isoformat(),))
            book = recorded = (opened - timedelta(microseconds=1)).isoformat()
        else:
            book = NOW.astimezone(timezone(timedelta(hours=-3))).isoformat()
        w.execute("UPDATE paper_position_marks SET mark_price='110',book_at=?,marked_at=? WHERE paper_id='open-1'",
                  (book, recorded))
    with Store(residual_db, now=NOW) as store:
        with store.guard_snapshot(time.monotonic() + 5) as guard:
            raw = store.connection.execute("""SELECT p.opened_at,m.book_at,m.marked_at,m.mark_price
                FROM paper_positions p JOIN paper_position_marks m ON m.paper_id=p.paper_id
                WHERE p.paper_id='open-1'""").fetchone()
            opened, b, r = (datetime.fromisoformat(raw[k]) for k in ("opened_at", "book_at", "marked_at"))
            expected_fresh = opened <= r and b <= r <= NOW
            projection = Projection(store)
            row, = projection.positions().rows
            document, _ = routes.build_page("/riesgo/posiciones", {}, residual_db, _store=store)
            table = BeautifulSoup(document, "html.parser").select_one("table#main-table")
            tr, = table.select("tbody tr[data-row=true]")
            pnl = tr.select_one("td[data-label='Ganancia/pérdida PAPER']").get_text(" ", strip=True)
            freshness = tr.select_one("td[data-label='Frescura de la marca']").get_text(" ", strip=True)
            actual_audit = audit_open_positions(projection)
            assert guard.valid()
            if expected_fresh:
                assert row["freshness"] == "FRESH"
                assert Decimal(row["unrealized_pnl"]) == Decimal("69.3")
                assert "69,30 ARS" in pnl
                assert actual_audit["freshness_counts"]["FRESH"] == 1
            else:
                assert row["freshness"] == "NO_VERIFICADO"
                assert row["unrealized_pnl"] is None
                assert "69,30" not in pnl
                assert "FRESH" not in freshness and "Fresco" not in freshness
                assert actual_audit["freshness_counts"]["NO_VERIFICADO"] == 1
