"""Read-only diagnostics for PAPER sale receivables shown by the dashboard.

The goal is to distinguish a legitimately pending T+1 receipt from a stale
persistent equity snapshot. This module never changes settlement dates and
never credits cash by inference.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, decimal_value
from cf_sale_settlement import (conservative_unconfirmed_availability,
                                modeled_sale_settlement_date, validated_sale_settlement)

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
ZERO = Decimal("0")


def classify_receivable(row, as_of=None):
    at = aware_datetime(as_of or datetime.now(TZ).isoformat()).astimezone(TZ)
    basis = str(row.get("basis") or "")
    available_raw = row.get("available_at")
    terms = {"family": row.get("asset_class"), "market": row.get("market"), "currency": row.get("currency")}
    sale_at, settlement = row.get("closed_at"), row.get("settlement")
    expected_date = available = boundary = amount = None
    try:
        expected_date = modeled_sale_settlement_date(settlement, sale_at, **terms)
        available = validated_sale_settlement(settlement, sale_at, available_raw, basis, **terms)
        amount = decimal_value(row.get("net_proceeds"), "net_proceeds")
        boundary = available
        if available is None and basis == "PENDING_CONFIRMATION" and settlement.upper().strip() in {"A-24HS", "24HS", "T+1"}:
            boundary = conservative_unconfirmed_availability(settlement, sale_at, **terms)
        if aware_datetime(sale_at) > at:
            state = "AFTER_CUT"
        elif available is None:
            state = "PENDING_CONFIRMATION"
        elif available > at:
            state = "PENDING_EXPECTED"
        else:
            state = "AVAILABLE_AFTER_FULL_SETTLEMENT_DATE" if basis == "PENDING_CONFIRMATION" else "AVAILABLE_NOW"
    except (ArithmeticError, ValueError, TypeError):
        state = "INVALID_SETTLEMENT_RECEIPT"
        available = boundary = None

    return {
        "paper_id": row.get("paper_id"),
        "ticker": row.get("ticker"),
        "currency": row.get("currency"),
        "settlement": row.get("settlement"),
        "closed_at": row.get("closed_at"),
        "net_proceeds": str(amount) if amount is not None else None,
        "available_at": available_raw,
        "paper_available_at": available.astimezone(TZ).isoformat() if available else None,
        "modeled_available_at": boundary.astimezone(TZ).isoformat() if boundary else None,
        "basis": basis,
        "state": state,
        "expected_business_date": expected_date,
        "origin": row.get("origin") or "PAPER_SALE_RECEIVABLE",
        "reference": row.get("reference"),
        "sale_kind": row.get("sale_kind"),
    }


def _receipt_queries(columns):
    """Read the three sale representations used by the currency ledger."""
    positions = columns("paper_positions")
    if not {"paper_id", "symbol", "currency", "settlement", "closed_at", "status"} <= positions:
        return []
    identity = ",".join(f"p.{field}" if field in positions else f"NULL AS {field}"
                        for field in ("asset_class", "market"))
    common = f"p.paper_id,p.symbol AS ticker,p.currency,p.settlement,{identity}"
    queries = []
    fills = columns("paper_fills")
    has_fills = {"id", "paper_id", "side", "filled_at"} <= fills
    terms = {"paper_id", "net_proceeds", "available_at"}
    spot = columns("paper_spot_sales")
    has_spot = terms | {"fill_id", "basis"} <= spot and has_fills
    has_native = has_fills and terms | {"fill_id", "applied_at", "settlement_basis"} <= columns("paper_fi_native_sales")
    if terms | {"basis", "currency"} <= columns("paper_sale_receivables"):
        # A spot row replaces the position-level receipt only if the spot
        # arm can actually publish its exact linked SELL. An orphan, BUY,
        # cross-position fill or incomplete schema must not hide the receipt.
        exclude = (""" AND NOT EXISTS (
                SELECT 1 FROM paper_spot_sales s
                JOIN paper_fills f ON f.id=s.fill_id AND f.paper_id=s.paper_id
                WHERE s.paper_id=p.paper_id AND f.side='SELL_SIMULATED')"""
                   if has_spot else "")
        if has_native:
            # Older restarts could also backfill a position-level receipt for
            # a native SELL. Prefer the same linked fills as the native arm,
            # before counting or paging. Never collapse distinct partial fills.
            exclude += """ AND NOT EXISTS (
                SELECT 1 FROM paper_fi_native_sales n
                JOIN paper_fills f ON f.id=n.fill_id AND f.paper_id=n.paper_id
                WHERE n.paper_id=p.paper_id AND f.side='SELL_SIMULATED')"""
        sale_kind = "'Cierre en un fill'"
        reference = "'PAPER_ID:' || p.paper_id"
        # New schemas let the operator tie a single-close receipt to its SELL.
        # Legacy schemas retain the position reference used by the receipt.
        if has_fills:
            reference = ("COALESCE((SELECT 'FILL:' || MIN(f.id) FROM paper_fills f WHERE f.paper_id=p.paper_id "
                         "AND f.side='SELL_SIMULATED' HAVING COUNT(*)=1), 'PAPER_ID:' || p.paper_id)")
        queries.append(f"""SELECT {common},p.closed_at,r.net_proceeds,r.available_at,r.basis,
            {sale_kind} AS sale_kind,'PAPER_SALE_RECEIVABLE' AS origin,{reference} AS reference
            FROM paper_sale_receivables r JOIN paper_positions p USING(paper_id)
            WHERE p.status='CLOSED' AND p.currency=r.currency{exclude}""")
    if has_spot:
        queries.append(f"""SELECT {common},f.filled_at AS closed_at,s.net_proceeds,s.available_at,s.basis,
            CASE WHEN p.status='CLOSED' AND p.closed_at=f.filled_at THEN 'Último fill' ELSE 'Venta parcial' END AS sale_kind,
            'PAPER_SPOT_SALES' AS origin,'FILL:' || s.fill_id AS reference
            FROM paper_spot_sales s JOIN paper_positions p ON p.paper_id=s.paper_id
            JOIN paper_fills f ON f.id=s.fill_id AND f.paper_id=s.paper_id WHERE f.side='SELL_SIMULATED'""")
    if has_native:
        queries.append(f"""SELECT {common},s.applied_at AS closed_at,s.net_proceeds,s.available_at,
            s.settlement_basis AS basis,'Venta nativa de renta fija' AS sale_kind,
            'PAPER_FI_NATIVE_SALES' AS origin,'FILL:' || s.fill_id AS reference
            FROM paper_fi_native_sales s JOIN paper_positions p ON p.paper_id=s.paper_id
            JOIN paper_fills f ON f.id=s.fill_id AND f.paper_id=s.paper_id WHERE f.side='SELL_SIMULATED'""")
    return queries


def receipt_page(store, *, currency, start, end, cut, offset, limit=10):
    """Page only a requested sale-date window, on the existing read snapshot."""
    queries = _receipt_queries(store.columns)
    if not queries:
        return None
    scoped = [f"SELECT * FROM ({query}) WHERE currency=? AND utc_clock(closed_at)>=? "
              "AND utc_clock(closed_at)<? AND utc_clock(closed_at)<=?" for query in queries]
    sql = " UNION ALL ".join(scoped)
    clocks = tuple(aware_datetime(value).astimezone(timezone.utc).isoformat(timespec="microseconds")
                   for value in (start, end, cut))
    params = (currency, *clocks) * len(queries)
    errors = len(store.errors)
    count = store.query(f"SELECT COUNT(*) AS n FROM ({sql})", params)
    rows = store.query(f"SELECT * FROM ({sql}) ORDER BY utc_clock(closed_at) DESC,reference,origin LIMIT ? OFFSET ?",
                       (*params, limit, offset))
    if len(store.errors) != errors or not count:
        return None
    return [classify_receivable(row, cut) for row in rows], count[0]["n"]


def snapshot(store, as_of=None):
    """Full diagnostic for the legacy caller; currency results stay separate."""
    at = aware_datetime(as_of or datetime.now(TZ).isoformat()).astimezone(TZ)
    with store.connect() as c:
        tables = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        queries = _receipt_queries(lambda table: {r[1] for r in c.execute(f'PRAGMA table_info("{table}")')})
        rows = (dict(r) for r in c.execute(" UNION ALL ".join(queries) + " ORDER BY closed_at DESC,reference")) if queries else ()
        classified = [item for row in rows if (item := classify_receivable(row, at))["state"] != "AFTER_CUT"]

        latest=[]
        if "paper_equity_by_currency" in tables:
            latest=[dict(r) for r in c.execute("""SELECT e.*
              FROM paper_equity_by_currency e JOIN
              (SELECT currency,MAX(id) id FROM paper_equity_by_currency
                 WHERE julianday(measured_at)<=julianday(?) GROUP BY currency) x
              ON x.id=e.id ORDER BY e.currency""",(at.isoformat(),))]

    states = ("PENDING_EXPECTED", "PENDING_CONFIRMATION", "AVAILABLE_NOW",
              "AVAILABLE_AFTER_FULL_SETTLEMENT_DATE", "INVALID_SETTLEMENT_RECEIPT")
    counts = dict.fromkeys(states, 0)
    by_currency = {r["currency"]: dict.fromkeys(states, ZERO) for r in latest}
    for row in classified:
        state=row["state"]
        counts[state]+=1
        if row["net_proceeds"] is not None:
            amount = Decimal(row["net_proceeds"])
            totals = by_currency.setdefault(row["currency"], dict.fromkeys(states, ZERO))
            totals[state] += amount

    snapshot_by_currency = {r["currency"]: Decimal(str(r.get("pending_proceeds") or "0")) for r in latest}
    for currency, totals in by_currency.items():
        totals["live_pending"] = totals["PENDING_EXPECTED"] + totals["PENDING_CONFIRMATION"]
        totals["snapshot_pending"] = snapshot_by_currency.get(currency)
    totals = next(iter(by_currency.values())) if len(by_currency) == 1 else dict.fromkeys(states, ZERO)
    snapshot_pending = totals.get("snapshot_pending")
    live_pending = totals.get("live_pending")

    if counts["INVALID_SETTLEMENT_RECEIPT"]:
        diagnosis="INVALID_SETTLEMENT_RECEIPT"
    elif len(by_currency) > 1:
        diagnosis="CURRENCY_SCOPED"
    elif snapshot_pending is not None and snapshot_pending > ZERO and live_pending == ZERO:
        diagnosis="STALE_SNAPSHOT_HIGH_CONFIDENCE"
    elif snapshot_pending is not None and live_pending is not None and snapshot_pending > live_pending:
        diagnosis="SNAPSHOT_GREATER_THAN_CURRENT_RECEIVABLES"
    elif totals["PENDING_EXPECTED"] > ZERO:
        diagnosis="PENDING_EXPECTED_BY_AVAILABLE_AT"
    elif totals["PENDING_CONFIRMATION"] > ZERO:
        diagnosis="PENDING_CONFIRMATION_REQUIRES_CONTRACT"
    elif totals["AVAILABLE_AFTER_FULL_SETTLEMENT_DATE"] > ZERO:
        diagnosis="AVAILABLE_AFTER_FULL_SETTLEMENT_DATE"
    else:
        diagnosis="NO_PENDING_EVIDENCE"

    return {
        "state": "READY",
        "as_of": at.isoformat(),
        "rows": classified,
        "counts": counts,
        "totals": {k: str(totals[k]) for k in states} if len(by_currency) <= 1 else {},
        "by_currency": {currency: {k: str(v) if v is not None else None for k, v in amounts.items()}
                        for currency, amounts in by_currency.items()},
        "latest_equity_snapshots": latest,
        "snapshot_pending": str(snapshot_pending) if snapshot_pending is not None else None,
        "live_pending": str(live_pending) if live_pending is not None else None,
        "diagnosis": diagnosis,
    }
