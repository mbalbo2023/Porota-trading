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
