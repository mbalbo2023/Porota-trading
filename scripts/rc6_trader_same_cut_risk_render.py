"""Bounded source/HTML reconciliation for the default /riesgo balances table.

Reuse the independent currency ledger audit, and supplement its missing
quality/conditional gap fields. The actual private HTML and all comparisons
share one guarded RO cut. This is not a browser observation, an authenticated
installed release, a whole-risk-page audit, or an admission authority.
"""
from datetime import datetime, timezone
from decimal import localcontext
import hashlib
import json
import secrets
import sqlite3
import time

from bs_instrument_contracts import CASH_CURRENCIES
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import fields, number
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.view_common import BALANCES, BALANCE_DETAIL
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_trader_same_cut_position_render import (
    TableParser, RenderMismatch, expected_value, normalize, require, sole)
from scripts.rc6_trader_sql_audit import (
    DECIMAL_BOUND, Mismatch, SourceContradiction, audit_currency_balances,
    clock, compare_amount, match, measured_decimal, need, rows, run_check)

SCHEMA = "rc6.trader-risk-balance-same-cut-render.v1"
ROUTE, TABLE_ID = "/riesgo", "main-table"
BUDGET_S = 5.0
MAX_DOCUMENT = 2 * 1024**2
ROW_KEYS = ("currency", "measured_at", "cash", "pending_proceeds", "exposure",
            "equity", "reconciliation_state", "valuation_state")
DETAIL_KEYS = ("caucion_principal", "caucion_accrued", "futures_unrealized_pnl",
               "realized_pnl", "unrealized_pnl", "freshness", "stale_positions")
COMPONENTS = ("cash", "pending_proceeds", "exposure", "caucion_principal", "caucion_accrued")


class CapturingBalances(Projection):
    """Capture the page that passes the existing independent SQL audit."""
    checked_page = None

    def balances(self):
        require(self.checked_page is None)
        self.checked_page = super().balances()
        return self.checked_page


def supplement(c, page):
    """Independently verify missing quality fields and the conditional gap."""
    facts = []
    quality_table = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='paper_valuation_quality'").fetchone()
    for target in page.rows:
        raw = rows(c, """SELECT id,currency,measured_at,equity,cash,pending_proceeds,
            exposure,caucion_principal,caucion_accrued FROM paper_equity_by_currency
            WHERE id=? AND currency=? LIMIT 2""", (target["id"], target["currency"]))
        need(len(raw) == 1, "BALANCE_ROW_UNVERIFIED")
        raw = raw[0]
        quality = (rows(c, """SELECT currency,measured_at,state,stale_positions
            FROM paper_valuation_quality WHERE currency=? LIMIT 2""", (raw["currency"],))
            if quality_table else [])
        if len(quality) > 1:
            raise SourceContradiction("BALANCE_QUALITY_AMBIGUOUS")
        quality = quality[0] if quality else {}
        measured = clock(raw["measured_at"])
        quality_exact = measured is not None and clock(quality.get("measured_at")) == measured
        if quality_exact:
            state, stale = quality.get("state"), quality.get("stale_positions")
            if (type(stale) is not int or stale < 0 or
                    state != ("STALE_MARKS" if stale else "CURRENT")):
                raise SourceContradiction("BALANCE_QUALITY_CONTRADICTION")
            match(target.get("valuation_state") == state and type(target.get("stale_positions")) is int
                  and target["stale_positions"] == stale, "BALANCE_QUALITY_MISMATCH")
        else:
            match(target.get("valuation_state") == "NO_VERIFICADO"
                  and target.get("stale_positions") is None, "BALANCE_QUALITY_PROMOTED")
        receipts = rows(c, """SELECT equity_id,futures_unrealized_pnl
            FROM paper_equity_reconciliation WHERE currency=? LIMIT 2""", (raw["currency"],))
        need(len(receipts) <= 1, "BALANCE_RECEIPT_AMBIGUOUS")
        receipt = receipts[0] if receipts else {}
        futures_exact = receipt.get("equity_id") == raw["id"]
        if futures_exact:
            # The independent currency audit already checked the exact future
            # amount and delta. A spurious component_gap changes the drawer.
            match(target.get("component_gap") is None, "BALANCE_GAP_PROMOTED")
        else:
            with localcontext() as arithmetic:
                arithmetic.prec = 2 * DECIMAL_BOUND + 8
                gap = measured_decimal(raw["equity"]) - sum(
                    measured_decimal(raw[key]) for key in COMPONENTS)
            compare_amount(gap, target.get("component_gap"))
            match(target.get("reconciliation_delta") is None, "BALANCE_DELTA_PROMOTED")
        facts.append((quality_exact, futures_exact))
    return facts


def compare_render(document, page, facts):
    parser = TableParser(TABLE_ID + "-panel", target_tag="section")
    panel = parser.result(document)
    table = sole(t for t in panel.elements("table") if t.attrs.get("id") == TABLE_ID)
    require(parser.id_counts[TABLE_ID] == 1 and
            "terminal-table" in table.attrs.get("class", "").split())
    require(tuple(f.key for f in BALANCES) == ROW_KEYS
            and tuple(f.key for f in BALANCE_DETAIL) == DETAIL_KEYS)
    count = len(page.rows)
    require(page.offset == 0 and page.total == count == len(facts)
            and 0 <= count <= len(CASH_CURRENCIES) <= 10)
    headers = sole(sole(table.elements("thead")).elements("tr")).elements("th")
    require([normalize(h.text()) for h in headers] == [f.label for f in BALANCES] + ["Detalle"])
    pager = sole(nav for nav in panel.elements("nav") if "pager" in nav.attrs.get("class", "").split())
    require(pager.attrs.get("aria-label") == "Paginación de " + TABLE_ID
            and not pager.elements("a"))
    range_text = f"1–{count}" if count else "0"
    require(normalize(sole(pager.elements("span")).text()) == f"{range_text} de {number(count, 0)}")
    actual = sole(table.elements("tbody")).elements("tr")
    if not count:
        empty = sole(actual)
        require(empty.attrs.get("data-row") != "true"
                and len(empty.elements()) == 1
                and "empty" in sole(empty.elements("td")).attrs.get("class", "").split()
                and not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
    else:
        require(len(actual) == count)
    details, seen = [], set()
    row_source, dialog_source = 0, 0
    for index, (tr, target, (quality_exact, futures_exact)) in enumerate(zip(actual, page.rows, facts)):
        row = {**target, "_dataset": page.source, "_read_reason": page.reason}
        key = json.dumps({"currency": row["currency"], "id": row["id"]}, sort_keys=True, default=str)
        row_id = TABLE_ID + "-" + hashlib.sha256(f"{key}:{index}".encode()).hexdigest()[:12]
        dialog_id = row_id + "-dialog"
        require(tr.attrs.get("data-row") == "true" and tr.attrs.get("id") == row_id
                and row_id not in seen and parser.id_counts[row_id] == parser.id_counts[dialog_id] == 1)
        seen.add(row_id)
        cells = tr.elements("td")
        require([cell.attrs.get("data-label") for cell in cells] == [f.label for f in BALANCES] + ["Detalle"])
        button = sole(b for b in tr.descendants("button") if "data-detail-dialog" in b.attrs)
        dialog = sole(tr.descendants("dialog"))
        require(button.attrs.get("data-detail-dialog") == button.attrs.get("aria-controls") == dialog_id
                and dialog.attrs.get("id") == dialog_id)
        body = sole(n for n in dialog.elements("div") if "dialog-body" in n.attrs.get("class", "").split())
        actual_facts = sole(n for n in body.elements("dl") if "facts" in n.attrs.get("class", "").split()).elements("div")
        difference = ("reconciliation_delta|Diferencia de conciliación|exact_cash" if futures_exact
                      else "component_gap|Diferencia antes de cotejar futuros|exact_cash")
        specs = (*BALANCES, *BALANCE_DETAIL, *fields(difference))
        require(len(specs) == 16 and len(actual_facts) == len(specs)
                and [normalize(sole(f.elements("dt")).text()) for f in actual_facts] == [s.label for s in specs])
        for cell, spec in zip(cells[:-1], BALANCES):
            require(cell.signature() == expected_value(row, spec))
        for actual_fact, spec in zip(actual_facts, specs):
            require(sole(actual_fact.elements("dd")).signature() == expected_value(row, spec))
        details.append(len(specs))
        # Null/unknown quality/futures are checked as absent, not counted as
        # independently measured numeric/state fields.
        row_source += len(BALANCES) - int(not quality_exact)
        dialog_source += len(specs) - 2 * int(not quality_exact) - int(not futures_exact)
    return {"row_projection_field_matches": count*len(BALANCES),
            "dialog_projection_field_matches": sum(details),
            "row_source_field_matches": row_source, "dialog_source_field_matches": dialog_source,
            "detail_field_counts": details, "pager_parity": True}


def capture_risk_render(database, *, now=None):
    """Return aggregate receipt and transient, private HTML only on parity."""
    result = {"schema": SCHEMA, "route": ROUTE, "variant": "default", "table_id": TABLE_ID,
              "source_kind": "SQL", "state": "NO_VERIFICADO",
              "reason": None, "observed_at": None, "query_only": False,
              "snapshot_transaction": False, "read_only": True, "real_orders_sent": None,
              "provider_requests": 0, "universal_sql_state": "NO_VERIFICADO",
              "browser_same_document_state": "NO_VERIFICADO", "runtime_binding_state": "NO_VERIFICADO",
              "financial_reconciliation_state": "NO_VERIFICADO", "table_source_fields_complete": False,
              "source_scope_complete": False, "admission_authority": False,
              "total_rows": None, "sampled_rows": None, "currency_coverage": None,
              "page_offset": None, "page_limit": 10, "visible_rows": None,
              "row_source_field_matches": None, "dialog_source_field_matches": None,
              "row_projection_field_matches": None, "dialog_projection_field_matches": None,
              "detail_field_counts": None, "pager_parity": False, "cut_sha256": None,
              "document_sha256": None, "source_revision_sha256": None, "capture_sha256": None}
    cut = now or datetime.now(timezone.utc)
    deadline = time.monotonic() + BUDGET_S
    try:
        need(isinstance(cut, datetime) and cut.utcoffset() is not None, "RISK_CUT_UNVERIFIED")
        result["observed_at"] = cut.astimezone(timezone.utc).isoformat()
        database = checked_path(database)
        identity = database.stat()
        with Store(database, now=cut) as store:
            need(not store.errors and store.connection is not None, "RISK_CUT_UNVERIFIED")
            c = store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"] = True
                if not exact_paper_ledger_zero(c):
                    return {**result, "state": "BLOQUEADO", "reason": "PAPER_LEDGER_ZERO_UNVERIFIED"}, None
                need(guard.valid(), "RISK_CUT_UNVERIFIED")
                result["real_orders_sent"], result["snapshot_transaction"] = 0, True
                projection = CapturingBalances(store)
                measured = run_check(projection, audit_currency_balances)
                if (measured.get("financial_reconciliation_state") == "BLOQUEADO"
                        or measured.get("reason") == "TRADER_SOURCE_EQUITY_RECONCILIATION_DIFFERENCE"):
                    return {**result, "state": "BLOQUEADO", "reason": "RISK_FINANCIAL_RECONCILIATION_RED",
                            "financial_reconciliation_state": "BLOQUEADO",
                            "snapshot_transaction": guard.intact()}, None
                need(guard.valid(), "RISK_CUT_UNVERIFIED")
                if measured["state"] != "OBSERVED" or projection.checked_page is None:
                    return {**result, "state": measured["state"], "reason": "RISK_SOURCE_CHECK_INCOMPLETE"}, None
                page = projection.checked_page
                facts = supplement(c, page)
                need(guard.valid(), "RISK_CUT_UNVERIFIED")
                error_count = len(store.errors)
                document, _headers = routes.build_page(ROUTE, {}, database, _store=store)
                need(type(document) is str and len(document) <= MAX_DOCUMENT, "RISK_DOCUMENT_UNVERIFIED")
                raw = document.encode("utf-8")
                need(len(raw) <= MAX_DOCUMENT and guard.valid() and len(store.errors) == error_count,
                     "RISK_CUT_UNVERIFIED")
                observed = compare_render(document, page, facts)
                current = checked_path(database).stat()
                need(guard.valid() and (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino),
                     "RISK_CUT_UNVERIFIED")
                nonce = secrets.token_bytes(32)
                def digest(domain, value):
                    return hashlib.sha256(domain + b"\0" + nonce + b"\0" +
                        json.dumps(value, sort_keys=True, default=str, allow_nan=False).encode()).hexdigest()
                # Fingerprints are nonce-blinded bounded checked projection
                # and local cut, not stable database or installed-release IDs.
                completed = dict(result, **observed, state="OBSERVED", total_rows=measured["total_rows"],
                              sampled_rows=measured["sampled_rows"], page_offset=page.offset,
                              visible_rows=len(page.rows), currency_coverage=measured["currency_coverage"],
                              financial_reconciliation_state=measured["financial_reconciliation_state"],
                              table_source_fields_complete=(page.total == len(CASH_CURRENCIES) and
                                  measured["financial_reconciliation_state"] == "OBSERVED" and all(q and f for q,f in facts)),
                              cut_sha256=digest(b"risk-cut", [cut.isoformat(), identity.st_dev, identity.st_ino]),
                              source_revision_sha256=digest(b"bounded-risk-balance", [page.total, [
                                  {key: row.get(key) for key in ("id", *ROW_KEYS, *DETAIL_KEYS,
                                                               "reconciliation_delta", "component_gap")}
                                  for row in page.rows], facts]),
                              document_sha256=hashlib.sha256(raw).hexdigest())
                completed["capture_sha256"] = digest(b"risk-capture", [ROUTE, "default", TABLE_ID,
                    completed["cut_sha256"], completed["source_revision_sha256"], completed["document_sha256"]])
                need(guard.valid(), "RISK_CUT_UNVERIFIED")
                return completed, raw
    except (RenderMismatch, SourceContradiction, Mismatch):
        return {**result, "state": "BLOQUEADO", "reason": "RISK_SOURCE_OR_RENDER_MISMATCH",
                "snapshot_transaction": False, "real_orders_sent": None}, None
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        return {**result, "state": "NO_VERIFICADO", "reason": "RISK_CUT_OR_SOURCE_UNAVAILABLE",
                "snapshot_transaction": False, "real_orders_sent": None, "table_source_fields_complete": False,
                "document_sha256": None, "cut_sha256": None, "source_revision_sha256": None,
                "capture_sha256": None}, None
