"""Bounded source/HTML reconciliation for /riesgo balances and cash receipt tables.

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


# Cash receipts are a separate view from balances. The position receipt is
# subordinate to linked native fills; count those fills, not distinct tickers
# or positions. The full filtered denominator is checked before taking a page.
CASH_SCHEMA = "rc6.trader-cash-receipts-same-cut-render.v1"
CASH_SOURCE = "paper_sale_receivables + paper_spot_sales + paper_fi_native_sales"
CASH_FIELDS = fields("ticker|Instrumento;closed_at|Venta|datetime;sale_kind|Tipo de venta;net_proceeds|Neto a cobrar|exact_cash;"
                     "expected_business_date|Fecha hábil esperada;modeled_available_at|Disponibilidad modelada PAPER|datetime;"
                     "settlement_status|Estado al corte")
CASH_DETAILS = fields("currency|Moneda;settlement|Plazo;reference|Asiento del ledger;origin|Fuente del recibo;"
                      "basis|Base registrada;available_at|Hora registrada en el recibo|time;cut_at|Corte de caja|time")

# Independent inventory: normalize native receipts first, then join to their
# exact physical owners. Do not call the renderer's receipt_page/_receipt_queries
# or its classifier. Missing source arms cannot masquerade as empty tables.
_CASH_INVENTORY = """
WITH receipt(kind,paper_id,fill_id,receipt_currency,net_proceeds,available_at,basis,applied_at) AS (
  SELECT 'position',paper_id,NULL,currency,net_proceeds,available_at,basis,NULL FROM paper_sale_receivables
  UNION ALL
  SELECT 'spot',paper_id,fill_id,NULL,net_proceeds,available_at,basis,NULL FROM paper_spot_sales
  UNION ALL
  SELECT 'native',paper_id,fill_id,NULL,net_proceeds,available_at,settlement_basis,applied_at FROM paper_fi_native_sales
), joined AS (
  SELECT r.*,p.paper_id owner,p.symbol ticker,p.asset_class,p.market,p.currency,p.settlement,
         p.source position_source,p.status,p.closed_at position_closed,
         f.paper_id fill_owner,f.source fill_source,f.side,f.filled_at,
         CASE r.kind WHEN 'position' THEN p.closed_at WHEN 'spot' THEN f.filled_at ELSE r.applied_at END sale_at
  FROM receipt r LEFT JOIN paper_positions p ON p.paper_id=r.paper_id
  LEFT JOIN paper_fills f ON f.id=r.fill_id
), scoped AS (
  SELECT * FROM joined WHERE (currency=:currency OR receipt_currency=:currency OR
      (currency IS NULL AND receipt_currency IS NULL) OR
      currency NOT IN (:cash0,:cash1,:cash2,:cash3))
     AND (utc_clock(sale_at) IS NULL OR (utc_clock(sale_at)>=:start AND utc_clock(sale_at)<:end AND utc_clock(sale_at)<=:cut))
), inventory AS (
  SELECT j.* FROM scoped j WHERE j.kind<>'position' OR
    NOT EXISTS (SELECT 1 FROM receipt n WHERE n.paper_id=j.paper_id AND n.kind<>'position')
)
"""


def cash_source_page(c, currency, sale_day, offset, cut):
    """Direct SQL receipts, exact scope, independent denominator and receipt proof."""
    from datetime import date, time as day_time, timedelta
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Argentina/Buenos_Aires")
    required = {
        "paper_equity_by_currency":{"id","currency","measured_at"},
        "paper_positions":{"paper_id","symbol","asset_class","market","currency","settlement","source","status","closed_at"},
        "paper_fills":{"id","paper_id","source","side","filled_at"},
        "paper_sale_receivables":{"paper_id","currency","net_proceeds","available_at","basis"},
        "paper_spot_sales":{"paper_id","fill_id","net_proceeds","available_at","basis"},
        "paper_fi_native_sales":{"paper_id","fill_id","net_proceeds","available_at","settlement_basis","applied_at"},
    }
    for name, keys in required.items():
        need(c.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'",(name,)).fetchone()
             and keys <= {r[1] for r in c.execute(f"PRAGMA table_info({name})")},
             "CASH_SOURCE_SCHEMA_UNAVAILABLE")
    # The actual cash view uses the latest ledger ID, not max timestamp and
    # not wall clock time. Future/malformed/missing balances can't anchor cash.
    equity = rows(c, """SELECT id,measured_at FROM paper_equity_by_currency
        WHERE currency=? ORDER BY id DESC LIMIT 2""", (currency,))
    need(bool(equity) and type(equity[0]["id"]) is int and equity[0]["id"]>0
         and (len(equity)==1 or equity[0]["id"]!=equity[1]["id"]),
         "CASH_EQUITY_CUT_UNAVAILABLE")
    raw_cut = equity[0]["measured_at"]
    at = clock(raw_cut)
    need(at is not None and at<=cut, "CASH_EQUITY_CUT_UNAVAILABLE")
    day = at.astimezone(tz).date()
    first = date.fromisoformat(sale_day) if sale_day else day-timedelta(days=9)
    need(first<=day and (sale_day is None or first.isoformat()==sale_day), "CASH_PERIOD_UNAVAILABLE")
    last = (first if sale_day else day)+timedelta(days=1)
    utc = lambda v: v.astimezone(timezone.utc).isoformat(timespec="microseconds")
    args = {"currency":currency,"start":utc(datetime.combine(first,day_time.min,tz)),
            "end":utc(datetime.combine(last,day_time.min,tz)),"cut":utc(at)}
    need(len(CASH_CURRENCIES)==4,"CASH_CURRENCY_DOMAIN_UNVERIFIED")
    args.update({f"cash{i}":unit for i,unit in enumerate(sorted(CASH_CURRENCIES))})
    # Missing/mismatched owner, malformed scoped time or wrong fill source is
    # never dropped by INNER JOIN or by a NULL date comparison.
    bad = c.execute(_CASH_INVENTORY + """SELECT 1 FROM scoped WHERE owner IS NULL OR currency IS NOT :currency
      OR position_source IS NOT 'PRODUCTION_PAPER' OR utc_clock(sale_at) IS NULL
      OR typeof(paper_id)<>'text' OR length(paper_id) NOT BETWEEN 1 AND 256
      OR typeof(ticker)<>'text' OR length(trim(ticker)) NOT BETWEEN 1 AND 256
      OR typeof(asset_class)<>'text' OR length(trim(asset_class)) NOT BETWEEN 1 AND 128
      OR typeof(market)<>'text' OR length(trim(market)) NOT BETWEEN 1 AND 128
      OR typeof(settlement)<>'text' OR length(trim(settlement)) NOT BETWEEN 1 AND 128
      OR status IS NULL OR status NOT IN ('OPEN','CLOSED')
      OR (kind='position' AND (receipt_currency IS NOT currency OR status<>'CLOSED'))
      OR (kind<>'position' AND (typeof(fill_id)<>'integer' OR fill_id<=0 OR fill_owner IS NOT paper_id
         OR fill_source IS NOT 'PRODUCTION_PAPER' OR side IS NOT 'SELL_SIMULATED'
         OR utc_clock(filled_at) IS NULL
         OR (kind='native' AND utc_clock(applied_at) IS NOT utc_clock(filled_at))))
      LIMIT 1""",args).fetchone()
    if bad:
        raise SourceContradiction("CASH_RECEIPT_PROVENANCE_CONTRADICTION")
    # Reject duplicate receipt grain and cross-arm native fill overlap rather
    # than silently collapsing distinct partial fills or choosing a winner.
    ambiguous = c.execute(_CASH_INVENTORY + """SELECT 1 FROM inventory
      GROUP BY CASE WHEN kind='position' THEN 'position' ELSE 'fill' END,
        CASE WHEN kind='position' THEN paper_id ELSE CAST(fill_id AS TEXT) END
      HAVING COUNT(*)<>1 LIMIT 1""",args).fetchone()
    if ambiguous:
        raise SourceContradiction("CASH_RECEIPT_IDENTITY_AMBIGUOUS")
    total = c.execute(_CASH_INVENTORY+"SELECT COUNT(*) FROM inventory",args).fetchone()[0]
    # Derive the unique legacy close fill independently; an unresolved legacy
    # reference cannot certify the renderer's label "Cierre en un fill".
    reference = """CASE WHEN kind='position' THEN
       (SELECT 'FILL:'||MIN(id) FROM paper_fills x WHERE x.paper_id=i.paper_id AND x.side='SELL_SIMULATED' HAVING COUNT(*)=1)
       ELSE 'FILL:'||fill_id END"""
    unknown = c.execute(_CASH_INVENTORY+"""SELECT 1 FROM inventory i WHERE kind='position'
      AND ((SELECT COUNT(*) FROM paper_fills x WHERE x.paper_id=i.paper_id AND x.side='SELL_SIMULATED')<>1
        OR NOT EXISTS (SELECT 1 FROM paper_fills x WHERE x.paper_id=i.paper_id AND x.side='SELL_SIMULATED'
          AND x.source='PRODUCTION_PAPER' AND typeof(x.id)='integer' AND x.id>0
          AND utc_clock(x.filled_at)=utc_clock(i.sale_at))) LIMIT 1""",args).fetchone()
    need(unknown is None,"CASH_SINGLE_CLOSE_FILL_UNVERIFIED")
    origins = {"position":"PAPER_SALE_RECEIVABLE","spot":"PAPER_SPOT_SALES","native":"PAPER_FI_NATIVE_SALES"}
    page = rows(c,_CASH_INVENTORY+f"""SELECT i.*, {reference} AS reference,
      CASE kind WHEN 'position' THEN 'PAPER_SALE_RECEIVABLE' WHEN 'spot' THEN 'PAPER_SPOT_SALES'
       ELSE 'PAPER_FI_NATIVE_SALES' END origin FROM inventory i
      ORDER BY utc_clock(sale_at) DESC,reference,origin LIMIT 10 OFFSET :offset""", {**args,"offset":offset})
    match(len(page)==min(10,max(0,total-offset)),"CASH_PAGE_CARDINALITY")
    expected=[]
    for row in page:
        match(origins[row["kind"]]==row["origin"],"CASH_ORIGIN")
        expected.append(cash_receipt_fields(row,at,raw_cut))
    return total,expected,raw_cut


def cash_receipt_fields(row, cut, raw_cut):
    """Shared normative settlement contract, independently derived visible facts."""
    from zoneinfo import ZoneInfo
    from cf_sale_settlement import (modeled_sale_settlement_date, validated_sale_settlement,
                                    conservative_unconfirmed_availability)
    from bs_instrument_contracts import aware_datetime
    from decimal import Decimal
    tz=ZoneInfo("America/Argentina/Buenos_Aires")
    params={"family":row["asset_class"],"market":row["market"],"currency":row["currency"]}
    sale=row["sale_at"]
    term=row["settlement"]
    basis=row["basis"]
    try:
        amount=measured_decimal(row["net_proceeds"])
        need(amount>=Decimal(0),"CASH_AMOUNT_UNVERIFIED")
        business=modeled_sale_settlement_date(term,sale,**params)
        need(business is not None,"CASH_SETTLEMENT_DATE_UNVERIFIED")
        available=validated_sale_settlement(term,sale,row["available_at"],basis,**params)
        boundary=available
        if available is None and basis=="PENDING_CONFIRMATION" and term.upper().strip() in {"A-24HS","24HS","T+1"}:
            boundary=conservative_unconfirmed_availability(term,sale,**params)
        if available is None:
            status=("Frontera cumplida · liberación de caja sin verificar" if boundary<=cut
                    else "Pendiente hasta la frontera PAPER") if boundary else "Pendiente de confirmación"
        elif available>cut:
            status="Pendiente hasta la frontera PAPER"
        else:
            status=("Disponible tras completar la fecha de liquidación" if basis=="PENDING_CONFIRMATION"
                    else "Disponible según el modelo PAPER")
        need(aware_datetime(sale)<=cut,"CASH_AFTER_CUT")
    except (ArithmeticError,ValueError,TypeError):
        raise SourceContradiction("CASH_SETTLEMENT_RECEIPT_UNVERIFIED") from None
    kind=row["kind"]
    sale_kind={"position":"Cierre en un fill","native":"Venta nativa de renta fija"}.get(kind)
    if kind=="spot":
        sale_kind=("Último fill" if row["status"]=="CLOSED" and clock(row["position_closed"])==clock(sale)
                   else "Venta parcial")
    return {"paper_id":row["paper_id"],"ticker":row["ticker"],"closed_at":sale,"sale_kind":sale_kind,
            "net_proceeds":str(amount),"expected_business_date":business,
            "modeled_available_at":boundary.astimezone(tz).isoformat() if boundary else None,
            "settlement_status":status,"currency":row["currency"],"settlement":term,
            "reference":row["reference"],"origin":row["origin"],"basis":basis,
            "available_at":row["available_at"],"cut_at":raw_cut,
            "modeled_available_at_reason":"El contrato no acredita una frontera PAPER.",
            "available_at_reason":"El recibo PAPER no registra una hora de acreditación.",
            "_dataset":CASH_SOURCE,"_read_reason":""}


def compare_cash_render(document, expected, total, offset, params):
    from urllib.parse import urlsplit,parse_qs
    parser=TableParser(TABLE_ID+"-panel",target_tag="section")
    panel=parser.result(document)
    table=sole(t for t in panel.elements("table") if t.attrs.get("id")==TABLE_ID)
    require(parser.id_counts[TABLE_ID]==1 and "terminal-table" in table.attrs.get("class","").split())
    require(normalize(sole(table.elements("caption")).text())=="Cobros de ventas PAPER")
    headers=sole(sole(table.elements("thead")).elements("tr")).elements("th")
    require([normalize(h.text()) for h in headers]==[f.label for f in CASH_FIELDS]+["Detalle"])
    # Explicitly check variant selectors even on a verified empty/last page.
    selector=TableParser("cash-currency",target_tag="select").result(document)
    selected=sole(o for o in selector.elements("option") if "selected" in o.attrs)
    require(selected.attrs.get("value")==params["currency"])
    day=TableParser("cash-sale-day",target_tag="input").result(document)
    require(day.attrs.get("value","")==params.get("sale_day",""))
    pager=sole(n for n in panel.elements("nav") if "pager" in n.attrs.get("class","").split())
    count=len(expected)
    bounds=f"{offset+1}–{offset+count}" if count else "0"
    require(pager.attrs.get("aria-label")=="Paginación de "+TABLE_ID
            and normalize(sole(pager.elements("span")).text())==f"{bounds} de {number(total,0)}")
    links={}
    for link in pager.elements("a"):
        target=urlsplit(link.attrs.get("href",""))
        query=parse_qs(target.query,keep_blank_values=True)
        label=normalize(link.text())
        require(label not in links and target.path==ROUTE and not (target.scheme or target.netloc or target.fragment)
                and link.attrs.get("aria-controls")==TABLE_ID)
        links[label]=query
    expected_links={}
    base={k:[v] for k,v in params.items() if k!="offset"}
    if offset:
        expected_links["Mostrar menos"]={**base,"offset":[str(max(0,offset-10))]}
    if offset+count<total:
        expected_links["Mostrar 10 más"]={**base,"offset":[str(offset+10)]}
    require(links==expected_links)
    actual=sole(table.elements("tbody")).elements("tr")
    if not expected:
        empty=sole(actual)
        require(empty.attrs.get("data-row")!="true" and len(empty.elements())==1
                and "empty" in sole(empty.elements("td")).attrs.get("class","").split()
                and not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
    else:
        require(len(actual)==count)
    seen=set()
    for i,(tr,row) in enumerate(zip(actual,expected)):
        rid=TABLE_ID+"-"+hashlib.sha256(f"{row['paper_id']}:{offset+i}".encode()).hexdigest()[:12]
        did=rid+"-dialog"
        require(tr.attrs.get("data-row")=="true" and tr.attrs.get("id")==rid and rid not in seen
                and parser.id_counts[rid]==parser.id_counts[did]==1)
        seen.add(rid)
        cells=tr.elements("td")
        require([v.attrs.get("data-label") for v in cells]==[f.label for f in CASH_FIELDS]+["Detalle"])
        button=sole(b for b in tr.descendants("button") if "data-detail-dialog" in b.attrs)
        dialog=sole(tr.descendants("dialog"))
        require(button.attrs.get("data-detail-dialog")==button.attrs.get("aria-controls")==did and dialog.attrs.get("id")==did)
        body=sole(n for n in dialog.elements("div") if "dialog-body" in n.attrs.get("class","").split())
        facts=sole(n for n in body.elements("dl") if "facts" in n.attrs.get("class","").split()).elements("div")
        specs=(*CASH_FIELDS,*CASH_DETAILS)
        require(len(facts)==14 and [normalize(sole(f.elements("dt")).text()) for f in facts]==[s.label for s in specs])
        for cell,spec in zip(cells[:-1],CASH_FIELDS):
            require(cell.signature()==expected_value(row,spec))
        for fact,spec in zip(facts,specs):
            require(sole(fact.elements("dd")).signature()==expected_value(row,spec))
    return {"row_source_field_matches":count*7,"dialog_source_field_matches":count*14,
            "detail_field_counts":[14]*count,"pager_parity":True}


def capture_cash_receipts_render(database, *, currency, sale_day=None, offset=0, now=None):
    """Bounded private HTML + sanitized cash-table receipt, never full cash/admission truth."""
    result={"schema":CASH_SCHEMA,"route":ROUTE,"variant":"cash_receipts","table_id":TABLE_ID,
            "source_kind":"SQL","scope":"BOUNDED_CASH_RECEIPT_PAGE_FIELDS_ONLY",
            "state":"NO_VERIFICADO","reason":None,"observed_at":None,
            "query_only":False,"snapshot_transaction":False,"read_only":True,"real_orders_sent":None,
            "provider_requests":0,"universal_sql_state":"NO_VERIFICADO","runtime_binding_state":"NO_VERIFICADO",
            "browser_same_document_state":"NO_VERIFICADO","financial_reconciliation_state":"NO_VERIFICADO",
            "full_receipt_lifecycle_state":"NO_VERIFICADO","table_source_fields_complete":False,"source_scope_complete":False,"admission_authority":False,
            "total_rows":None,"sampled_rows":None,"visible_rows":None,"page_offset":None,"page_limit":10,
            "row_source_field_matches":None,"dialog_source_field_matches":None,"detail_field_counts":None,
            "pager_parity":False,"cut_sha256":None,"document_sha256":None,"source_revision_sha256":None,"capture_sha256":None}
    cut=now or datetime.now(timezone.utc)
    deadline=time.monotonic()+BUDGET_S
    try:
        need(isinstance(cut,datetime) and cut.utcoffset() is not None,"CASH_CUT_UNVERIFIED")
        need(type(currency) is str and currency in CASH_CURRENCIES and type(offset) is int
            and 0<=offset<=100000 and offset%10==0 and (sale_day is None or
            type(sale_day) is str and len(sale_day)==10),"CASH_SCOPE_UNVERIFIED")
        result["observed_at"]=cut.astimezone(timezone.utc).isoformat()
        database=checked_path(database)
        identity=database.stat()
        with Store(database,now=cut) as store:
            need(not store.errors and store.connection is not None,"CASH_CUT_UNVERIFIED")
            c=store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"]=True
                if not exact_paper_ledger_zero(c):
                    return {**result,"state":"BLOQUEADO","reason":"PAPER_LEDGER_ZERO_UNVERIFIED"},None
                need(guard.valid(),"CASH_CUT_UNVERIFIED")
                result["real_orders_sent"],result["snapshot_transaction"]=0,True
                total,expected,ledger_cut=cash_source_page(c,currency,sale_day,offset,cut)
                need(guard.valid(),"CASH_CUT_UNVERIFIED")
                params={"caja":"cobros","currency":currency}
                if sale_day:
                    params["sale_day"]=sale_day
                if offset:
                    params["offset"]=str(offset)
                errors=len(store.errors)
                document,_=routes.build_page(ROUTE,params,database,_store=store)
                need(type(document) is str and len(document)<=MAX_DOCUMENT,"CASH_DOCUMENT_UNVERIFIED")
                raw=document.encode("utf-8")
                need(len(raw)<=MAX_DOCUMENT and guard.valid() and len(store.errors)==errors,"CASH_CUT_UNVERIFIED")
                facts=compare_cash_render(document,expected,total,offset,params)
                current=checked_path(database).stat()
                need(guard.valid() and (current.st_dev,current.st_ino)==(identity.st_dev,identity.st_ino),"CASH_CUT_UNVERIFIED")
                nonce=secrets.token_bytes(32)
                def digest(domain, value):
                    return hashlib.sha256(domain+b"\0"+nonce+b"\0"+
                        json.dumps(value,sort_keys=True,default=str,allow_nan=False).encode()).hexdigest()
                completed={**result,**facts,"state":"OBSERVED","total_rows":total,"visible_rows":len(expected),
                           "sampled_rows":len(expected),"page_offset":offset,"table_source_fields_complete":True,
                           "cut_sha256":digest(b"cash-cut",[cut.isoformat(),identity.st_dev,identity.st_ino]),
                           "source_revision_sha256":digest(b"cash-receipts",[params,ledger_cut,total,expected]),
                           "document_sha256":hashlib.sha256(raw).hexdigest()}
                completed["capture_sha256"]=digest(b"cash-capture",[ROUTE,params,TABLE_ID,completed["cut_sha256"],
                    completed["source_revision_sha256"],completed["document_sha256"]])
                need(guard.valid(),"CASH_CUT_UNVERIFIED")
                return completed,raw
    except (RenderMismatch,SourceContradiction,Mismatch):
        return {**result,"state":"BLOQUEADO","reason":"CASH_SOURCE_OR_RENDER_MISMATCH",
                "real_orders_sent":None,"snapshot_transaction":False},None
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,ArithmeticError,RecursionError):
        return {**result,"reason":"CASH_CUT_OR_SOURCE_UNAVAILABLE","real_orders_sent":None,
                "snapshot_transaction":False},None
