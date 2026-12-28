"""Synthetic same-cut risk-table coverage; no live data or provider calls."""
import hashlib
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup
from bs_instrument_contracts import CASH_CURRENCIES
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection
from scripts import rc6_trader_same_cut_risk_render as audit
from tests import test_ws_dash_trader_terminal_08 as fixture


@pytest.fixture
def db(tmp_path):
    path = fixture.database.__wrapped__(tmp_path)
    with sqlite3.connect(path) as c:
        c.execute("DELETE FROM paper_equity_by_currency")
        c.executescript("""
          CREATE TABLE IF NOT EXISTS paper_equity_reconciliation(
             currency TEXT PRIMARY KEY,equity_id INTEGER,futures_unrealized_pnl TEXT);
          CREATE TABLE IF NOT EXISTS paper_valuation_quality(
             currency TEXT PRIMARY KEY,measured_at TEXT,state TEXT,stale_positions INTEGER);
          DELETE FROM paper_valuation_quality;
          DELETE FROM paper_equity_reconciliation;
        """)
        for i, currency in enumerate(sorted(CASH_CURRENCIES), 1):
            c.execute("INSERT INTO paper_equity_by_currency VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (i, fixture.STAMP, currency, "100", "20", "3", "4", "5", "1", "2", "130"))
            c.execute("INSERT INTO paper_equity_reconciliation VALUES(?,?,?)", (currency, i, "-2"))
            c.execute("INSERT INTO paper_valuation_quality VALUES(?,?,?,?)",
                      (currency, fixture.STAMP, "STALE_MARKS" if i == 2 else "CURRENT", 1 if i == 2 else 0))
    return path


def capture(db):
    return audit.capture_risk_render(db, now=fixture.NOW)


def test_four_currencies_8_columns_16_details_exact_document_sanitized(db):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    proof, raw = capture(db)
    assert proof["state"] == "OBSERVED"
    assert proof["snapshot_transaction"] and proof["query_only"] and proof["real_orders_sent"] == 0
    assert proof["total_rows"] == proof["sampled_rows"] == proof["visible_rows"] == 4
    assert proof["page_offset"] == 0 and proof["page_limit"] == 10
    assert proof["source_kind"] == "SQL" and proof["variant"] == "default"
    assert all(len(proof[key]) == 64 for key in ("cut_sha256", "source_revision_sha256", "capture_sha256"))
    assert proof["row_projection_field_matches"] == proof["row_source_field_matches"] == 32
    assert proof["dialog_projection_field_matches"] == proof["dialog_source_field_matches"] == 64
    assert proof["detail_field_counts"] == [16]*4
    assert proof["table_source_fields_complete"] is True
    assert proof["universal_sql_state"] == proof["browser_same_document_state"] == "NO_VERIFICADO"
    assert proof["source_scope_complete"] is False
    assert hashlib.sha256(raw).hexdigest() == proof["document_sha256"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    exported = json.dumps(proof)
    assert not any(f'"{currency}"' in exported for currency in CASH_CURRENCIES)
    assert '"130"' not in exported and '"-2"' not in exported


@pytest.mark.parametrize("gap", ["missing_receipt", "stale_receipt", "stale_quality", "missing_quality", "missing_currency"])
def test_absence_keeps_partial_not_complete_and_no_fake_zero(db, gap):
    with sqlite3.connect(db) as c:
        if gap == "missing_receipt":
            c.execute("DELETE FROM paper_equity_reconciliation WHERE currency='ARS'")
        elif gap == "stale_receipt":
            c.execute("UPDATE paper_equity_reconciliation SET equity_id=999 WHERE currency='ARS'")
        elif gap == "stale_quality":
            c.execute("UPDATE paper_valuation_quality SET measured_at='2020-01-01T00:00:00Z' WHERE currency='ARS'")
        elif gap == "missing_quality":
            c.execute("DELETE FROM paper_valuation_quality WHERE currency='ARS'")
        else:
            c.execute("DELETE FROM paper_equity_by_currency WHERE currency='ARS'")
    proof, raw = capture(db)
    assert proof["state"] == "OBSERVED" and raw is not None
    assert proof["table_source_fields_complete"] is False
    assert proof["source_scope_complete"] is False
    if gap in ("missing_receipt", "stale_receipt"):
        assert proof["dialog_source_field_matches"] == 63
        assert "Diferencia antes de cotejar futuros" in raw.decode()
    elif gap in ("stale_quality", "missing_quality"):
        assert proof["row_source_field_matches"] == 31
        assert proof["dialog_source_field_matches"] == 62
    else:
        assert proof["total_rows"] == proof["sampled_rows"] == 3


@pytest.mark.parametrize("field", ["valuation_state", "stale_positions", "component_gap", "reconciliation_delta",
                                   "cash", "freshness", "equity"])
def test_agreement_between_wrong_projection_and_render_no_sql_go(db, monkeypatch, field):
    if field == "component_gap":
        with sqlite3.connect(db) as c:
            c.execute("DELETE FROM paper_equity_reconciliation WHERE currency='ARS'")
    original = Projection.balances
    def faulty(self, *args, **kwargs):
        page = original(self, *args, **kwargs)
        target = next(row for row in page.rows if row["currency"] == "ARS")
        target[field] = "CURRENT_FAKE" if field in ("valuation_state", "freshness") else "999"
        return page
    monkeypatch.setattr(Projection, "balances", faulty)
    proof, raw = capture(db)
    assert proof["state"] == "BLOQUEADO" and raw is None
    assert proof["table_source_fields_complete"] is False


@pytest.mark.parametrize("mutation", ["row", "detail", "missing_detail", "extra_detail", "wrong_id", "pager"])
def test_real_render_drift_blocks(db, monkeypatch, mutation):
    original = routes.build_page
    def faulty(*args, **kwargs):
        document, headers = original(*args, **kwargs)
        soup = BeautifulSoup(document, "html.parser")
        table = soup.select_one("#main-table")
        row = table.select_one("tbody tr[data-row=true]")
        if mutation == "row":
            row.select_one("td[data-label='Caja disponible']").string = "999"
        elif mutation == "detail":
            row.select_one("dialog dl.facts > div dd").string = "999"
        elif mutation == "missing_detail":
            row.select_one("dialog dl.facts > div").decompose()
        elif mutation == "extra_detail":
            row.select_one("dialog dl.facts").append(BeautifulSoup("<div><dt>Extra</dt><dd>999</dd></div>","html.parser"))
        elif mutation == "wrong_id":
            row["id"] = "wrong"
        else:
            soup.select_one("#main-table-panel nav.pager span").string = "1–1 de 1"
        return str(soup), headers
    monkeypatch.setattr(routes, "build_page", faulty)
    proof, raw = capture(db)
    assert proof["state"] == "BLOQUEADO" and raw is None


def test_known_financial_red_survives_projection_failure(db, monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_equity_by_currency SET equity='131' WHERE currency='ARS'")
    monkeypatch.setattr(Projection, "balances", lambda *a,**kw: (_ for _ in ()).throw(sqlite3.OperationalError("simulated")))
    proof, raw = capture(db)
    assert proof["state"] == "BLOQUEADO" and raw is None
    assert proof["financial_reconciliation_state"] == "BLOQUEADO"


def test_guard_sticky_even_if_render_catches_rollback_attempt(db, monkeypatch):
    real = routes.build_page
    def attempted(*args, **kwargs):
        output = real(*args, **kwargs)
        try:
            kwargs["_store"].connection.rollback()
        except sqlite3.Error:
            pass
        return output
    monkeypatch.setattr(routes, "build_page", attempted)
    proof, raw = capture(db)
    assert proof["state"] == "NO_VERIFICADO" and raw is None
    assert not proof["snapshot_transaction"]


def test_known_real_orders_never_render(db, monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    monkeypatch.setattr(routes, "build_page", lambda *a,**kw: pytest.fail("must not render"))
    proof, raw = capture(db)
    assert proof["state"] == "BLOQUEADO" and raw is None


@pytest.mark.parametrize("defect", ["duplicate_quality", "inconsistent_quality", "fake_gap_with_receipt"])
def test_source_quality_ambiguity_or_conditional_field_cannot_pass(db, monkeypatch, defect):
    if defect == "duplicate_quality":
        with sqlite3.connect(db) as c:
            c.executescript("""
                ALTER TABLE paper_valuation_quality RENAME TO prior_quality;
                CREATE TABLE paper_valuation_quality(currency,measured_at,state,stale_positions);
                INSERT INTO paper_valuation_quality SELECT * FROM prior_quality;
                INSERT INTO paper_valuation_quality SELECT * FROM prior_quality WHERE currency='ARS';
            """)
    elif defect == "inconsistent_quality":
        with sqlite3.connect(db) as c:
            c.execute("UPDATE paper_valuation_quality SET state='CURRENT', stale_positions=99 WHERE currency='ARS'")
    else:
        original = Projection.balances
        def faulty(self):
            page = original(self)
            next(row for row in page.rows if row["currency"] == "ARS")["component_gap"] = "0"
            return page
        monkeypatch.setattr(Projection, "balances", faulty)
    proof, raw = capture(db)
    assert proof["state"] == "BLOQUEADO" and raw is None


def test_empty_table_is_explicitly_partial_with_zero_denominator(db):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM paper_equity_by_currency")
    proof, raw = capture(db)
    assert proof["state"] == "OBSERVED" and raw is not None
    assert proof["total_rows"] == proof["sampled_rows"] == 0
    assert proof["row_source_field_matches"] == proof["dialog_source_field_matches"] == 0
    assert proof["table_source_fields_complete"] is False


def test_external_wal_writer_does_not_change_same_cut_under_render(db, monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA journal_mode=WAL")
    original = routes.build_page
    def render_after_write(*args, **kwargs):
        with sqlite3.connect(db) as writer:
            writer.execute("UPDATE paper_valuation_quality SET stale_positions=99 WHERE currency='ARS'")
        return original(*args, **kwargs)
    monkeypatch.setattr(routes, "build_page", render_after_write)
    proof, raw = capture(db)
    assert proof["state"] == "OBSERVED" and raw is not None
    assert proof["table_source_fields_complete"] is True
    # A new snapshot sees the contradiction; the earlier document held
    # the independent read before that write, and so remains intact.
    monkeypatch.setattr(routes, "build_page", original)
    proof, raw = capture(db)
    assert proof["state"] == "BLOQUEADO" and raw is None


@pytest.fixture
def cash_db(db):
    """Synthetic independent native receipts: >10 ARS, partial fills, USD, future and old."""
    from datetime import timedelta
    with sqlite3.connect(db) as c:
        c.executescript("""
            CREATE TABLE paper_fills(id INTEGER PRIMARY KEY,paper_id TEXT,source TEXT,side TEXT,filled_at TEXT);
            CREATE TABLE paper_sale_receivables(paper_id TEXT PRIMARY KEY,currency TEXT,net_proceeds TEXT,available_at TEXT,basis TEXT);
            CREATE TABLE paper_spot_sales(fill_id INTEGER PRIMARY KEY,paper_id TEXT,net_proceeds TEXT,available_at TEXT,basis TEXT);
            CREATE TABLE paper_fi_native_sales(fill_id INTEGER PRIMARY KEY,paper_id TEXT,net_proceeds TEXT,available_at TEXT,settlement_basis TEXT,applied_at TEXT);
        """)
        def sale(i, origin, currency="ARS", hours=0, *, paper_id=None, settlement="INMEDIATA"):
            paper_id = paper_id or f"cash-private-{i}"
            at = (fixture.NOW + timedelta(hours=hours)).isoformat()
            c.execute("""INSERT OR IGNORE INTO paper_positions
                (paper_id,symbol,asset_class,market,currency,settlement,source,status,closed_at)
                VALUES(?,?,?,?,?,?,'PRODUCTION_PAPER','CLOSED',?)""",
                (paper_id, f"PRIVATE-SALE-{i}", "BONOS" if origin=="native" else "ACCIONES",
                 "BYMA", currency, settlement, at))
            c.execute("INSERT INTO paper_fills VALUES(?,?,'PRODUCTION_PAPER','SELL_SIMULATED',?)",
                      (i, paper_id, at))
            # CI records immediate modeled boundary; T+1 has no confirmed time.
            stamp, basis = (at,"PAPER_CONSERVATIVE_CALENDAR") if settlement=="INMEDIATA" else (None,"PENDING_CONFIRMATION")
            net = str(700000+i)
            if origin == "position":
                c.execute("INSERT INTO paper_sale_receivables VALUES(?,?,?,?,?)",
                          (paper_id,currency,net,stamp,basis))
            elif origin == "spot":
                c.execute("INSERT INTO paper_spot_sales VALUES(?,?,?,?,?)",(i,paper_id,net,stamp,basis))
            else:
                c.execute("INSERT INTO paper_fi_native_sales VALUES(?,?,?,?,?,?)",(i,paper_id,net,stamp,basis,at))
        sale(101,"position",hours=-2)
        sale(102,"spot",hours=-1,paper_id="cash-private-shared")
        sale(103,"spot",hours=-3,paper_id="cash-private-shared")
        sale(104,"native",hours=-4)
        for i in range(105,115):
            sale(i,"spot" if i%2 else "native",hours=-i+104)
        sale(201,"position",currency="USD_MEP",hours=-1)
        sale(202,"position",hours=1)
        sale(203,"position",hours=-24*11)
        sale(204,"position",hours=-24,settlement="T+1")
        # Backfill receipt for an already represented spot/native position.
        for paper in ("cash-private-shared","cash-private-104"):
            c.execute("INSERT INTO paper_sale_receivables VALUES(?, 'ARS','999999',?,'PAPER_CONSERVATIVE_CALENDAR')",
                      (paper,fixture.STAMP))
    return db


def cash_capture(db, **kwargs):
    return audit.capture_cash_receipts_render(db, now=fixture.NOW, **kwargs)


def test_cash_receivable_three_sources_first_ten_and_next_page(cash_db):
    before = hashlib.sha256(cash_db.read_bytes()).hexdigest()
    proof, raw = cash_capture(cash_db,currency="ARS")
    assert proof["state"] == "OBSERVED"
    assert proof["total_rows"] == 15 and proof["visible_rows"] == proof["sampled_rows"] == 10
    assert proof["row_source_field_matches"] == 70 and proof["dialog_source_field_matches"] == 140
    assert proof["source_kind"] == "SQL" and proof["source_scope_complete"] is False
    assert proof["universal_sql_state"] == proof["browser_same_document_state"] == "NO_VERIFICADO"
    assert proof["detail_field_counts"] == [14]*10
    assert proof["snapshot_transaction"] and proof["query_only"] and proof["real_orders_sent"] == 0
    assert proof["document_sha256"] == hashlib.sha256(raw).hexdigest()
    soup = BeautifulSoup(raw,"html.parser")
    assert len(soup.select("#main-table tr[data-row]")) == 10
    text = soup.select_one("#main-table").get_text()
    assert "FILL:102" in text and "FILL:103" in text and "FILL:104" in text and "999999" not in text
    proof2, raw2 = cash_capture(cash_db,currency="ARS",offset=10)
    assert proof2["state"] == "OBSERVED" and proof2["total_rows"] == 15 and proof2["sampled_rows"] == 5
    assert raw2 != raw and proof2["capture_sha256"] != proof["capture_sha256"]
    assert hashlib.sha256(cash_db.read_bytes()).hexdigest() == before
    assert not any(secret in json.dumps(proof) for secret in ("PRIVATE-SALE","cash-private","700101","2026-10-04","USD_MEP"))


def test_cash_filtered_currency_art_day_confirmed_empty(cash_db):
    assert cash_capture(cash_db,currency="USD_MEP")[0]["total_rows"] == 1
    assert cash_capture(cash_db,currency="ARS",sale_day="2026-10-05")[0]["total_rows"] == 14
    proof,raw = cash_capture(cash_db,currency="ARS",sale_day="2026-10-04")
    assert proof["state"] == "OBSERVED" and proof["total_rows"] == 1
    assert "Disponibilidad modelada PAPER" in raw.decode()
    proof,raw = cash_capture(cash_db,currency="ARS",sale_day="2026-10-01")
    assert proof["state"] == "OBSERVED" and proof["total_rows"] == 0 and proof["sampled_rows"] == 0
    assert raw is not None


@pytest.mark.parametrize("drift",["row","detail","duplicate","remove","pager","link","renderer_count"])
def test_cash_same_cut_document_or_projection_drift_blocks(cash_db,monkeypatch,drift):
    if drift == "renderer_count":
        from rc6_trader_dashboard import views_risk
        real = views_risk.receipt_page
        def altered(*a,**kw):
            rows,total = real(*a,**kw)
            return rows,total-1
        monkeypatch.setattr(views_risk,"receipt_page",altered)
    else:
        real = routes.build_page
        def altered(*a,**kw):
            document,headers = real(*a,**kw)
            s = BeautifulSoup(document,"html.parser")
            row=s.select_one("#main-table tbody tr[data-row]")
            if drift=="row":
                row.select_one("td[data-label='Neto a cobrar']").string="111"
            elif drift=="detail":
                row.select_one("dialog dl.facts > div dd").string="different"
            elif drift=="duplicate":
                row.insert_after(BeautifulSoup(str(row),"html.parser"))
            elif drift=="remove":
                row.decompose()
            elif drift=="pager":
                s.select_one("#main-table-panel nav.pager span").string="1–10 de 10"
            else:
                s.select_one("#main-table-panel nav.pager a")["href"]="/riesgo?caja=cobros&currency=USD_MEP&offset=10"
            return str(s),headers
        monkeypatch.setattr(routes,"build_page",altered)
    proof, raw = cash_capture(cash_db,currency="ARS")
    assert proof["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("defect",["missing_native","wrong_fill_owner","wrong_source","future_cut","no_cut","real_orders","invalid_receipt"])
def test_cash_not_observed_without_authoritative_source(cash_db,defect):
    with sqlite3.connect(cash_db) as c:
        statements = {
            "missing_native":"DROP TABLE paper_fi_native_sales",
            "wrong_fill_owner":"UPDATE paper_fills SET paper_id='wrong' WHERE id=102",
            "wrong_source":"UPDATE paper_fills SET source='LEGACY_IMPORT' WHERE id=102",
            "future_cut":"UPDATE paper_equity_by_currency SET measured_at='2099-01-01T00:00:00Z' WHERE currency='ARS'",
            "no_cut":"DELETE FROM paper_equity_by_currency WHERE currency='ARS'",
            "real_orders":"UPDATE observer_state SET real_orders_sent=1",
            "invalid_receipt":"UPDATE paper_spot_sales SET basis='NOT_A_BASIS' WHERE fill_id=102",
        }
        c.execute(statements[defect])
    proof,raw = cash_capture(cash_db,currency="ARS")
    assert proof["state"] in ("BLOQUEADO","NO_VERIFICADO") and raw is None
    assert not proof["table_source_fields_complete"]


def test_cash_sticky_snapshot_guard(cash_db,monkeypatch):
    real=routes.build_page
    def altered(*a,**kw):
        document=real(*a,**kw)
        try:
            kw["_store"].connection.rollback()
        except sqlite3.Error:
            pass
        return document
    monkeypatch.setattr(routes,"build_page",altered)
    proof,raw=cash_capture(cash_db,currency="ARS")
    assert proof["state"]=="NO_VERIFICADO" and raw is None and not proof["snapshot_transaction"]


@pytest.mark.parametrize("drift",["same_count_wrong_receipt","same_count_wrong_order"])
def test_cash_independent_source_not_shared_renderer_as_oracle(cash_db,monkeypatch,drift):
    from rc6_trader_dashboard import views_risk
    real=views_risk.receipt_page
    def wrong(*a,**kw):
        page,total=real(*a,**kw)
        if drift=="same_count_wrong_receipt":
            page[0]["net_proceeds"]="123456"
        else:
            page[0],page[1]=page[1],page[0]
        return page,total
    monkeypatch.setattr(views_risk,"receipt_page",wrong)
    proof,raw=cash_capture(cash_db,currency="ARS")
    assert proof["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("defect", ["duplicate_native", "cross_native_arm", "missing_close_fill", "unscoped_orphan"])
def test_cash_ambiguous_or_unlocated_receipt_not_silently_counted(cash_db,defect):
    with sqlite3.connect(cash_db) as c:
        if defect=="duplicate_native":
            c.executescript("""
              ALTER TABLE paper_spot_sales RENAME TO original_spot;
              CREATE TABLE paper_spot_sales AS SELECT * FROM original_spot;
              INSERT INTO paper_spot_sales SELECT * FROM original_spot WHERE fill_id=102;
            """)
        elif defect=="cross_native_arm":
            c.execute("""INSERT INTO paper_fi_native_sales
                SELECT s.fill_id,s.paper_id,s.net_proceeds,s.available_at,s.basis,f.filled_at
                FROM paper_spot_sales s JOIN paper_fills f ON f.id=s.fill_id WHERE s.fill_id=102""")
        elif defect=="missing_close_fill":
            c.execute("DELETE FROM paper_fills WHERE id=101")
        else:
            c.execute("INSERT INTO paper_spot_sales VALUES(999,'orphan','100',NULL,'PENDING_CONFIRMATION')")
    proof,raw=cash_capture(cash_db,currency="ARS")
    assert proof["state"] in ("BLOQUEADO","NO_VERIFICADO") and raw is None
    assert proof["table_source_fields_complete"] is False


def test_cash_ledger_cut_not_wall_clock_and_out_of_range_page(cash_db):
    from datetime import timedelta
    with sqlite3.connect(cash_db) as c:
        c.execute("UPDATE paper_equity_by_currency SET measured_at=? WHERE currency='ARS'",
                  ((fixture.NOW-timedelta(hours=2)).isoformat(),))
    receipt,raw=cash_capture(cash_db,currency="ARS")
    assert receipt["state"]=="OBSERVED" and receipt["total_rows"]==13
    assert "FILL:102" not in BeautifulSoup(raw,"html.parser").select_one("#main-table").get_text()
    receipt,raw=cash_capture(cash_db,currency="ARS",offset=20)
    assert receipt["state"]=="OBSERVED" and receipt["total_rows"]==13 and receipt["sampled_rows"]==0
    assert "Mostrar menos" in raw.decode()


@pytest.mark.parametrize("enabled,expected", [
    ("false","Frontera cumplida · liberación de caja sin verificar"),
    ("true","Disponible tras completar la fecha de liquidación"),
])
def test_cash_t1_policy_never_assumes_receipt_confirmation(cash_db,monkeypatch,enabled,expected):
    from datetime import timedelta
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE",enabled)
    later=fixture.NOW+timedelta(days=3)
    with sqlite3.connect(cash_db) as c:
        c.execute("UPDATE paper_equity_by_currency SET measured_at=? WHERE currency='ARS'",(later.isoformat(),))
    receipt,raw=audit.capture_cash_receipts_render(cash_db,now=later,currency="ARS",sale_day="2026-10-04")
    assert receipt["state"]=="OBSERVED" and receipt["total_rows"]==1
    assert expected in raw.decode()
    assert receipt["financial_reconciliation_state"]=="NO_VERIFICADO"
    assert receipt["full_receipt_lifecycle_state"]=="NO_VERIFICADO"


def test_cash_wal_writer_not_mixed_into_guarded_cut(cash_db,monkeypatch):
    with sqlite3.connect(cash_db) as c:
        c.execute("PRAGMA journal_mode=WAL")
    real=routes.build_page
    def write_after_oracle(*a,**kw):
        with sqlite3.connect(cash_db) as writer:
            writer.execute("UPDATE paper_spot_sales SET basis='WRONG' WHERE fill_id=102")
        return real(*a,**kw)
    monkeypatch.setattr(routes,"build_page",write_after_oracle)
    proof,raw=cash_capture(cash_db,currency="ARS")
    assert proof["state"]=="OBSERVED" and raw is not None
    monkeypatch.setattr(routes,"build_page",real)
    proof,raw=cash_capture(cash_db,currency="ARS")
    assert proof["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("defect",["null_currency","unknown_currency","non_table_source"])
def test_cash_missing_physical_or_currency_attribution_never_zero(cash_db,defect):
    with sqlite3.connect(cash_db) as c:
        if defect=="null_currency":
            c.execute("UPDATE paper_positions SET currency=NULL WHERE paper_id='cash-private-shared'")
        elif defect=="unknown_currency":
            c.execute("UPDATE paper_positions SET currency='UNKNOWN' WHERE paper_id='cash-private-shared'")
        else:
            c.executescript("""
              ALTER TABLE paper_fi_native_sales RENAME TO original_native;
              CREATE VIEW paper_fi_native_sales AS SELECT * FROM original_native;
            """)
    proof,raw=cash_capture(cash_db,currency="ARS")
    assert proof["state"] in ("BLOQUEADO","NO_VERIFICADO") and raw is None
