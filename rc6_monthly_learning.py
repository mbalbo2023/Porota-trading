"""Read-only postclose materialization of PAPER ARS monthly performance."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time as clock_time, timedelta, timezone
from decimal import Decimal, DecimalException
from hashlib import sha256
from pathlib import Path
import json
import os
import sqlite3
import time

from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
from cg_paper_workspace import artifact_root, checked_path, database_path, identity_from_connection
from rc6_postclose_source_contract import ART
from scripts.rc6_source_cycle_dispatch import COM19031_EFFECTIVE, postclose_window

FIRST_MONTH = date(2026, 11, 1)
VERSION = "rc6.paper-ars-monthly.v1"
BASIS = "PRODUCTION_PAPER_ARS_FIXED_SEED_V1"
SCOPE = "paper_positions · posiciones PAPER ARS cerradas, con parciales conciliados por posición"
EQUITY_SOURCE = "paper_learning_equity_closes → paper_equity_by_currency"
FLAT_LEDGER_BASIS = "PAPER_ARS_FLAT_LEDGER_RECONSTRUCTION_V1"
IPC_SERIES = "145.3_INGNACUAL_DICI_M_38"
IPC_SOURCE = "https://apis.datos.gob.ar/series/api/series?ids=" + IPC_SERIES
MAX_POSITIONS = 4000
MAX_FILLS_PER_POSITION = 512
MAX_MONTHS_PER_CLOSE = 12
SOURCE_SCHEMA = """
CREATE INDEX IF NOT EXISTS idx_learning_paper_closed ON paper_positions(closed_at, paper_id)
 WHERE source='PRODUCTION_PAPER' AND status='CLOSED';
CREATE INDEX IF NOT EXISTS idx_learning_equity_clock ON paper_equity_by_currency(currency,measured_at,id);
CREATE TABLE IF NOT EXISTS paper_learning_equity_closes(
 session TEXT PRIMARY KEY, equity_id INTEGER NOT NULL, measured_at TEXT NOT NULL,
 quality TEXT NOT NULL, initial_capital_json TEXT, basis TEXT NOT NULL, release_sha TEXT,
 FOREIGN KEY(equity_id) REFERENCES paper_equity_by_currency(id)) WITHOUT ROWID;
"""
SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS monthly_performance(
 dataset TEXT NOT NULL, source_dev INTEGER NOT NULL, source_inode INTEGER NOT NULL,
 month TEXT NOT NULL, version TEXT NOT NULL, revision INTEGER NOT NULL, known_at TEXT NOT NULL,
 digest TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(dataset,version,month,revision)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS monthly_performance_source ON monthly_performance(source_dev,source_inode,version,month,revision DESC);
CREATE TABLE IF NOT EXISTS monthly_benchmarks(
 dataset TEXT NOT NULL, month TEXT NOT NULL, indicator TEXT NOT NULL, revision INTEGER NOT NULL,
 known_at TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(dataset,indicator,month,revision)) WITHOUT ROWID;
"""


def _instant(value):
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("MONTHLY_CLOCK_UNVERIFIED")
    return stamp.astimezone(timezone.utc)


def _boundary(day):
    return datetime.combine(day, clock_time.min, ART)


def _next(month):
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1)


def month_index(end):
    months = []
    start = FIRST_MONTH
    while start <= end:
        months.append(start)
        start = _next(start)
    return months


def _close_window(day):
    # Equity is stamped at the actual PPT close. Delaying a report until the
    # source's EOD floor cannot move historical portfolio valuation clocks.
    close = datetime.combine(day, clock_time(18 if day >= COM19031_EFFECTIVE else 17), ART)
    return close, close + timedelta(minutes=2)


def _decimal(value):
    result = Decimal(str(value))
    if not result.is_finite() or abs(result.adjusted()) > 100:
        raise ValueError("MONTHLY_AMOUNT_UNVERIFIED")
    return result


def _fill_budget(read, paper_id):
    if read.execute("""SELECT count(*) FROM (
                    SELECT 1 FROM paper_fills WHERE paper_id=? LIMIT ?)""",
                    (paper_id, MAX_FILLS_PER_POSITION + 1)).fetchone()[0] > MAX_FILLS_PER_POSITION:
        raise ValueError("MONTHLY_POSITION_FILL_READ_BUDGET")
    if read.execute("""SELECT 1 FROM paper_fills WHERE paper_id=?
                    AND (side IS NULL OR side NOT IN ('BUY_SIMULATED','SELL_SIMULATED')) LIMIT 1""",
                    (paper_id,)).fetchone():
        raise ValueError("MONTHLY_POSITION_FILL_SIDE_UNVERIFIED")


def record_equity_close(conn, *, equity_id, measured_at, quality, capital):
    """Attach provenance in the existing valuation transaction.

    Historical equity bodies alone cannot be backfilled. The old quality
    table retains only the most recent mark per currency and has no mark ID.
    """
    stamp = _instant(measured_at)
    day = stamp.astimezone(ART).date()
    if day < date(2026, 10, 1) or not es_dia_habil_operativo(day):
        return
    opening, ending = _close_window(day)
    if not opening <= stamp <= ending:
        return
    profile = None
    try:
        profile = identity_from_connection(conn)["initial_capital_json"]
        configured = json.loads(profile)
        equal = all(_decimal(configured[key]) == value for key, value in capital.items())
    except (KeyError, TypeError, ValueError, DecimalException):
        equal = False
    state = quality if equal else "CAPITAL_BASIS_UNVERIFIED"
    conn.execute("""INSERT INTO paper_learning_equity_closes VALUES(?,?,?,?,?,?,?)
                 ON CONFLICT(session) DO UPDATE SET equity_id=excluded.equity_id,measured_at=excluded.measured_at,
                 quality=excluded.quality,initial_capital_json=excluded.initial_capital_json,
                 basis=excluded.basis,release_sha=excluded.release_sha
                 WHERE (excluded.quality='CURRENT' AND quality<>'CURRENT') OR
                       (excluded.quality=quality AND excluded.measured_at<measured_at)""",
                 (day.isoformat(), equity_id, stamp.isoformat(timespec="microseconds"), state,
                  profile if equal else None, BASIS, os.environ.get("POROTA_BUILD_SHA")))


def _position_totals(read, start, end):
    from cd_spot_ledger import partition

    sql = """SELECT paper_id,source,status,currency,currency_source,asset_class,opened_at,closed_at,close_reason,
             quantity,entry_price,entry_cost,exit_price,exit_cost,gross_pnl,net_pnl,
             CASE WHEN length(CAST(features_json AS BLOB))<=65536 THEN features_json END features_json
             FROM paper_positions INDEXED BY idx_learning_paper_closed
             WHERE source='PRODUCTION_PAPER' AND status='CLOSED' AND currency='ARS'
             AND closed_at>=? AND closed_at<? ORDER BY closed_at,paper_id LIMIT ?"""
    rows = read.execute(sql, ((start.date() - timedelta(days=1)).isoformat(),
                              (end.astimezone(ART).date() + timedelta(days=2)).isoformat(), MAX_POSITIONS+1))
    wins = losses = breakeven = unverified = 0
    net = costs = Decimal(0)
    last = None
    digest = sha256()
    for number, row in enumerate(rows, 1):
        if number > MAX_POSITIONS:
            return {"close_state": "NO_VERIFICADO", "close_reason": "MONTHLY_CLOSE_READ_BUDGET"}
        try:
            closed = _instant(row["closed_at"])
            if not start <= closed < end:
                continue
            if row["currency_source"] in (None, "", "LEGACY_ASSUMED_ARS"):
                raise ValueError("MONTHLY_POSITION_CURRENCY_UNVERIFIED")
            if row["features_json"] is None:
                raise ValueError("MONTHLY_CLOSE_POSITION_FEATURES_UNVERIFIED")
            opened = _instant(row["opened_at"])
            _fill_budget(read, row["paper_id"])
            buys = read.execute("""SELECT id,source,filled_at,quantity,price,costs FROM paper_fills
                                WHERE paper_id=? AND side='BUY_SIMULATED' LIMIT 2""", (row["paper_id"],)).fetchall()
            if (len(buys) != 1 or buys[0]["source"] != row["source"] or _instant(buys[0]["filled_at"]) != opened
                    or any(_decimal(buys[0][fill]) != _decimal(row[position]) for fill, position in
                           (("quantity", "quantity"), ("price", "entry_price"), ("costs", "entry_cost")))):
                raise ValueError("MONTHLY_ENTRY_FILL_UNVERIFIED")
            remaining, slices = partition(read, row)
            if remaining is not None or not slices or opened > closed:
                raise ValueError("MONTHLY_CLOSE_NOT_RECONCILED")
            pnl = sum((_decimal(part["net_pnl"]) for part in slices), Decimal(0))
            fees = sum((_decimal(part["entry_cost"]) + _decimal(part["exit_cost"]) for part in slices), Decimal(0))
            if pnl != _decimal(row["net_pnl"]) or fees < 0:
                raise ValueError("MONTHLY_CLOSE_AMOUNT_UNVERIFIED")
        except (ValueError, TypeError, KeyError, IndexError, DecimalException):
            unverified += 1
            continue
        wins += int(pnl > 0)
        losses += int(pnl < 0)
        breakeven += int(pnl == 0)
        net += pnl
        costs += fees
        last = max(last, closed) if last else closed
        receipt = [row["paper_id"], buys[0]["id"], opened.isoformat(), closed.isoformat(), str(pnl), str(fees),
                   [[part.get("sale_fill_id"), part["closed_at"], part["net_pnl"]] for part in slices]]
        digest.update(json.dumps(receipt, separators=(",", ":")).encode() + b"\n")
    sample = wins + losses + breakeven
    state = "PARTIAL" if unverified else "RECONCILED" if sample else "NO_SAMPLE"
    return dict(sample_size=sample, wins=wins, losses=losses, breakeven=breakeven, unreconciled=unverified,
                win_rate=str(100*Decimal(wins)/sample) if sample else None,
                net_pnl=str(net) if sample else None, costs=str(costs) if sample else None,
                expectancy=str(net/sample) if sample else None, close_state=state,
                close_reason="ARS_CLOSE_RECEIPTS_UNVERIFIED" if unverified else "" if sample else "NO_CLOSED_POSITION",
                last_closed_at=last.isoformat() if last else None, close_evidence_sha256=digest.hexdigest())


def _trading_days(start, end):
    return [start + timedelta(days=offset) for offset in range((end-start).days)
            if es_dia_habil_operativo(start + timedelta(days=offset))]


def _certified_marks(read, first, last, at, profile):
    rows = read.execute("""SELECT r.*,e.equity,e.measured_at AS equity_measured_at,e.currency
                FROM paper_learning_equity_closes r JOIN paper_equity_by_currency e ON e.id=r.equity_id
                WHERE session BETWEEN ? AND ? ORDER BY session""", (first.isoformat(), last.isoformat()))
    result = {}
    for row in rows:
        stamp = _instant(row["measured_at"])
        day = date.fromisoformat(row["session"])
        begin, finish = _close_window(day)
        if (row["quality"] == "CURRENT" and row["basis"] == BASIS and row["currency"] == "ARS"
                and profile and row["initial_capital_json"] == profile and begin <= stamp <= min(finish, at)
                and stamp == _instant(row["equity_measured_at"])):
            equity = _decimal(row["equity"])
            if equity > 0:
                result[day] = (equity, row["measured_at"], row["equity_id"], row["release_sha"],
                               {"method": "CURRENT_LINKED_MARK"})
    return result


def _flat_equity_receipt(read, mark, profile):
    """Verify a historical flat account without inventing historical quality.

    This deliberately narrow reconstruction requires the historical body AND
    every native spot fill/receivable to agree with the fixed seed. A portfolio
    with open positions, family collateral, issuer cash, or unverified fills
    cannot use this method. It never certifies a historical CURRENT stamp.
    """
    from cd_spot_ledger import entry_terms, partition, sales
    from cf_sale_settlement import validated_sale_settlement

    stamp = _instant(mark["measured_at"])
    workspace = identity_from_connection(read)
    if (workspace["initial_capital_json"] != profile or _instant(workspace["created_at"]) > stamp
            or any(_decimal(mark[k]) != 0 for k in
                   ("exposure", "unrealized_pnl", "caucion_principal", "caucion_accrued"))):
        raise ValueError("ARS_FLAT_BOUNDARY_NOT_PROVEN")
    # Closed cauciones have a native, sealed PIT cash projector. Other family
    # authorities remain outside this deliberately flat reconstruction.
    caucion_cash, caucion_proof = _matured_caucion_cash(read, stamp)
    for sql in (
        "SELECT e.occurred_at FROM paper_family_lifecycle_events e JOIN paper_family_lifecycle l USING(lifecycle_id) WHERE l.currency='ARS' LIMIT 1025",
        "SELECT booked_at FROM paper_fi_cash_entries WHERE currency='ARS' LIMIT 1025",
    ):
        for number, row in enumerate(read.execute(sql), 1):
            if number > 1024 or _instant(row[0]) <= stamp:
                raise ValueError("ARS_FLAT_SPECIALIZED_LEDGER_NOT_PROVEN")
    if read.execute("""SELECT 1 FROM paper_fills f LEFT JOIN paper_positions p USING(paper_id)
                    WHERE p.paper_id IS NULL LIMIT 1""").fetchone():
        raise ValueError("ARS_FLAT_ORPHAN_FILL")
    seed = _decimal(json.loads(profile)["ARS"])
    cash, pending = seed + caucion_cash, Decimal(0)
    digest = sha256()
    count = fills = inspected = administrative_voids = 0
    administrative_digest = sha256()
    first_fill = last_fill = None
    # The full small native ledger is bounded; SQL never loads large features.
    rows = read.execute("""SELECT paper_id,source,status,currency,currency_source,asset_class,market,settlement,
                opened_at,closed_at,close_reason,quantity,entry_price,entry_cost,exit_price,exit_cost,gross_pnl,net_pnl,
                CASE WHEN length(CAST(features_json AS BLOB))<=65536 THEN features_json END features_json
                FROM paper_positions ORDER BY paper_id LIMIT ?""", (MAX_POSITIONS + 1,))
    for number, row in enumerate(rows, 1):
        inspected = number
        if number > MAX_POSITIONS:
            raise ValueError("ARS_FLAT_LEDGER_READ_BUDGET")
        opened = _instant(row["opened_at"])
        if opened > stamp:
            continue
        if row["currency"] != "ARS":
            if row["currency"] not in {"USD", "USD_MEP", "USD_CCL"}:
                raise ValueError("ARS_FLAT_CURRENCY_NOT_PROVEN")
            continue
        if (row["source"] != "PRODUCTION_PAPER" or row["currency_source"] in (None, "", "LEGACY_ASSUMED_ARS")
                or row["features_json"] is None or row["asset_class"] not in {"ACCIONES", "CEDEARS", "ETF", "ETFS"}):
            raise ValueError("ARS_FLAT_POSITION_NOT_PROVEN")
        _fill_budget(read, row["paper_id"])
        remaining, slices = partition(read, row, stamp)
        if remaining is not None:
            raise ValueError("ARS_FLAT_OPEN_POSITION")
        if row["status"] == "CANCELLED_ADMIN":
            # partition has already proved the immutable authority, original
            # single BUY, zero sales/FI sidecars and exact EOD cancellation.
            # Before the cancellation clock it returns OPEN above. Afterwards
            # the original commitment is fully void: no sale, income or fee.
            cancellation = read.execute("SELECT * FROM paper_admin_cancellations WHERE paper_id=?",
                                        (row["paper_id"],)).fetchone()
            proof = json.dumps(list(cancellation), separators=(",", ":")).encode()
            administrative_digest.update(proof + b"\n")
            digest.update(b"VERIFIED_ADMIN_VOID_ZERO_CASH:" + proof + b"\n")
            administrative_voids += 1
            fills += 1
            first_fill = min(first_fill, opened) if first_fill else opened
            last_fill = max(last_fill, opened) if last_fill else opened
            continue
        qty, fee, price, factor = entry_terms(row)
        buys = read.execute("""SELECT id,source,filled_at,quantity,price,costs FROM paper_fills
                              WHERE paper_id=? AND side='BUY_SIMULATED' LIMIT 2""", (row["paper_id"],)).fetchall()
        if (len(buys) != 1 or buys[0]["source"] != row["source"] or _instant(buys[0]["filled_at"]) != opened
                or any(_decimal(buys[0][key]) != expected for key, expected in
                       (("quantity", qty), ("price", price), ("costs", fee)))):
            raise ValueError("ARS_FLAT_ENTRY_FILL_NOT_PROVEN")
        cash -= price * qty * factor + fee
        digest.update(json.dumps([row["paper_id"], buys[0]["id"], opened.isoformat(), str(price * qty * factor + fee)],
                                 separators=(",", ":")).encode() + b"\n")
        sidecars = {sale["fill_id"]: sale for sale in sales(read, row["paper_id"])}
        for part in slices:
            sold_at = _instant(part["closed_at"])
            proceeds = _decimal(part["exit_price"]) * _decimal(part["quantity"]) * factor - _decimal(part["exit_cost"])
            if sidecars:
                receipt = sidecars[part["sale_fill_id"]]
            else:
                receipt = read.execute("SELECT * FROM paper_sale_receivables WHERE paper_id=?", (row["paper_id"],)).fetchone()
                if receipt is None or receipt["currency"] != "ARS":
                    raise ValueError("ARS_FLAT_RECEIVABLE_NOT_PROVEN")
            if _decimal(receipt["net_proceeds"]) != proceeds or proceeds < 0:
                raise ValueError("ARS_FLAT_PROCEEDS_NOT_PROVEN")
            available = validated_sale_settlement(row["settlement"], sold_at, receipt["available_at"], receipt["basis"],
                                                  family=row["asset_class"], market=row["market"], currency="ARS")
            if available is not None and available <= stamp:
                cash += proceeds
            else:
                pending += proceeds
            digest.update(json.dumps([row["paper_id"], part.get("sale_fill_id"), sold_at.isoformat(), str(proceeds),
                                      receipt["available_at"], receipt["basis"]], separators=(",", ":")).encode() + b"\n")
            last_fill = max(last_fill, sold_at) if last_fill else sold_at
            fills += 1
        first_fill = min(first_fill, opened) if first_fill else opened
        count += 1
        fills += 1
    equity = cash + pending
    if (equity <= 0 or _decimal(mark["cash"]) != cash or _decimal(mark["pending_proceeds"]) != pending
            or _decimal(mark["equity"]) != equity or _decimal(mark["realized_pnl"]) != equity - seed):
        raise ValueError("ARS_FLAT_HISTORICAL_BODY_DIVERGED")
    return equity, {"method": FLAT_LEDGER_BASIS, "quality": "RETROSPECTIVE_LEDGER_RECONCILIATION",
                    "initial_capital_ars": str(seed), "cash_ars": str(cash), "pending_proceeds_ars": str(pending),
                    "positions": count, "fills": fills, "first_fill_at": first_fill.isoformat() if first_fill else None,
                    "last_fill_at": last_fill.isoformat() if last_fill else None, "ledger_sha256": digest.hexdigest(),
                    "flat_at": stamp.isoformat(), "source_positions_inspected": inspected,
                    "source_position_limit": MAX_POSITIONS, "source_fills_per_position_limit": MAX_FILLS_PER_POSITION,
                    "reconstruction_release_sha": os.environ.get("POROTA_BUILD_SHA"),
                    **caucion_proof,
                    "administrative_voids": administrative_voids, "administrative_void_net_cash_ars": "0",
                    "administrative_void_sha256": administrative_digest.hexdigest(),
                    "external_flows": "FIXED_SEED_NO_EXTERNAL_FLOW_SOURCE"}


def _matured_caucion_cash(read, at):
    """Prove booked net interest only after actual native PAPER settlement.

    The shared economic projector validates original contracts and every sealed
    fee restatement. Its as-of clock keeps later cost knowledge out of an old
    mark. Returning principal never becomes income, and an unsettled or canceled
    position cannot qualify a flat historical equity boundary.
    """
    from bt_caucion_paper import CaucionBook, paper_caucion_economic_projection

    if read.execute("SELECT count(*) FROM (SELECT 1 FROM paper_cauciones LIMIT 1025)").fetchone()[0] > 1024:
        raise ValueError("ARS_FLAT_CAUCION_READ_BUDGET")
    if read.execute("""SELECT 1 FROM paper_cauciones WHERE typeof(terms_json)<>'text'
                       OR length(CAST(terms_json AS BLOB))>65536 LIMIT 1""").fetchone():
        raise ValueError("ARS_FLAT_CAUCION_TERMS_READ_BUDGET")
    rows = read.execute("SELECT * FROM paper_cauciones ORDER BY paper_id LIMIT 1025").fetchall()
    total = Decimal(0)
    matured = 0
    digest = sha256()
    try:
        projected = paper_caucion_economic_projection(read, rows, as_of=at)
        for row in projected:
            if row["currency"] != "ARS":
                continue
            state = CaucionBook.state_at(row, at)
            if state == "FUTURE":
                continue
            if state != "MATURED":
                raise ValueError("ARS_FLAT_CAUCION_NOT_SETTLED_AT_BOUNDARY")
            net = _decimal(row["gross_interest"]) - _decimal(row["total_fees"])
            total += net
            matured += 1
            proof = [row["paper_id"], row["request_fingerprint"], sha256(row["terms_json"].encode()).hexdigest(),
                     row["opened_at"], row["maturity_at"], row["settled_at"], str(net), row["fee_evidence_scope"],
                     row.get("fee_known_at_utc"), row.get("fee_model")]
            digest.update(json.dumps(proof, separators=(",", ":")).encode() + b"\n")
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        if str(exc) == "ARS_FLAT_CAUCION_NOT_SETTLED_AT_BOUNDARY":
            raise
        raise ValueError("ARS_FLAT_CAUCION_LEDGER_NOT_PROVEN") from None
    return total, {"matured_cauciones": matured, "caucion_net_ars": str(total),
                   "caucion_ledger_sha256": digest.hexdigest()}


def _reconstructed_mark(read, day, cutoff, profile, problems):
    begin, finish = _close_window(day)
    # Native bodies were serialized in ART or UTC. Two narrow indexed ranges
    # avoid scanning a full day of high-frequency equity marks.
    ranges = [(stamp.strftime("%Y-%m-%dT%H:%M:%S"),
               (ending + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S"))
              for stamp, ending in ((begin, finish), (begin.astimezone(timezone.utc), finish.astimezone(timezone.utc)))]
    rows = read.execute("""SELECT * FROM (
                        SELECT * FROM paper_equity_by_currency INDEXED BY idx_learning_equity_clock
                        WHERE currency='ARS' AND measured_at>=? AND measured_at<?
                        UNION ALL
                        SELECT * FROM paper_equity_by_currency INDEXED BY idx_learning_equity_clock
                        WHERE currency='ARS' AND measured_at>=? AND measured_at<?)
                        ORDER BY measured_at,id LIMIT 257""", (*ranges[0], *ranges[1]))
    for number, mark in enumerate(rows, 1):
        if number > 256:
            problems.append("ARS_FLAT_MARK_READ_BUDGET")
            return None
        stamp = _instant(mark["measured_at"])
        if not begin <= stamp <= min(finish, cutoff):
            continue
        try:
            equity, receipt = _flat_equity_receipt(read, mark, profile)
        except (ValueError, KeyError, TypeError, DecimalException) as exc:
            problems.append(str(exc) if str(exc).startswith("ARS_FLAT_") else "ARS_FLAT_SOURCE_UNVERIFIED")
            continue
        return equity, mark["measured_at"], mark["id"], None, receipt
    if not problems:
        problems.append("ARS_HISTORICAL_BOUNDARY_MARK_MISSING")
    return None


def linked_twr(opening, closing, flows=()):
    """Link time-ordered subperiods given same-clock valuations around each external flow.

    The fixed-capital PAPER ledger has no external deposit/withdrawal source.
    Reserve releases and pending proceeds are already inside equity at both ends.
    """
    beginning = opening
    factor = Decimal(1)
    for before, after, external in flows:
        if min(beginning, before, after) <= 0 or after - before != external:
            raise ValueError("EXTERNAL_FLOW_VALUATION_UNVERIFIED")
        factor *= before/beginning
        beginning = after
    if min(beginning, closing) <= 0:
        raise ValueError("ARS_EQUITY_NOT_POSITIVE")
    return factor * (closing/beginning) - 1


def _portfolio_return(read, month, following, cutoff, profile):
    result = dict(return_state="NO_VERIFICADO", return_reason="ARS_CERTIFIED_BOUNDARY_MARK_MISSING",
                  drawdown_reason="ARS_DAILY_EQUITY_SERIES_INCOMPLETE")
    previous_days = _trading_days((month - timedelta(days=1)).replace(day=1), month)
    days = [day for day in _trading_days(month, following) if postclose_window(day)[0] <= cutoff]
    if month.year not in ANIOS_AUDITADOS or (month - timedelta(days=1)).year not in ANIOS_AUDITADOS:
        return result | {"return_reason": "ARS_TRADING_CALENDAR_UNVERIFIED"}
    if not profile:
        return result | {"return_reason": "ARS_CAPITAL_BASIS_UNVERIFIED"}
    if not previous_days or not days:
        return result
    base = previous_days[-1]
    last = days[-1]
    marks = _certified_marks(read, base, last, cutoff, profile)
    opening, closing_mark = marks.get(base), marks.get(last)
    opening_problems, closing_problems = [], []
    if opening is None:
        opening = _reconstructed_mark(read, base, cutoff, profile, opening_problems)
    if closing_mark is None:
        closing_mark = _reconstructed_mark(read, last, cutoff, profile, closing_problems)
    if opening is None:
        result["baseline_reconstruction_reason"] = opening_problems[-1]
    if closing_mark is None:
        result["closing_reconstruction_reason"] = closing_problems[-1]
    result.update(baseline_at=opening[1] if opening else None, closing_at=closing_mark[1] if closing_mark else None,
                  baseline_equity_id=opening[2] if opening else None, closing_equity_id=closing_mark[2] if closing_mark else None,
                  baseline_release=opening[3] if opening else None, closing_release=closing_mark[3] if closing_mark else None)
    if opening:
        result.update(baseline_evidence=opening[4], baseline_equity_ars=str(opening[0]))
    if closing_mark:
        result.update(closing_evidence=closing_mark[4], closing_equity_ars=str(closing_mark[0]))
    if opening and closing_mark:
        retrospective = any(mark[4]["method"] == FLAT_LEDGER_BASIS for mark in (opening, closing_mark))
        result.update(return_state="LEDGER_RECONSTRUCTED" if retrospective else "CERTIFIED", return_reason="",
                      return_method=FLAT_LEDGER_BASIS if retrospective else BASIS,
                      return_source=("paper_workspace + paper_fills + sale_receivables/spot_sales + historical equity body"
                                     if retrospective else EQUITY_SOURCE),
                      return_pct=str(100 * linked_twr(opening[0], closing_mark[0])))
    if opening and all(day in marks for day in days):
        peak = opening[0]
        worst = Decimal(0)
        for day in days:
            equity = marks[day][0]
            peak = max(peak, equity)
            worst = max(worst, 1 - equity/peak)
        result.update(drawdown_pct=str(100*worst), drawdown_reason="")
    return result


def _measure(read, month, at, profile):
    following = _next(month)
    end = _boundary(following)
    complete = end <= at
    cutoff = end if complete else at
    row = {"month": month.isoformat()[:7], "currency": "ARS", "period_state": "COMPLETE" if complete else "PARTIAL",
           "as_of": cutoff.isoformat(), "period_start": _boundary(month).isoformat(),
           "period_end": end.isoformat(), "close_source": SCOPE, "return_source": EQUITY_SOURCE}
    deadline = time.monotonic() + 1
    read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    try:
        row.update(_position_totals(read, _boundary(month), end if complete else at + timedelta(microseconds=1)))
    except sqlite3.Error as exc:
        row.update(close_state="NO_VERIFICADO", close_reason="MONTHLY_CLOSE_SCHEMA_OR_READ_BUDGET",
                   close_error=getattr(exc, "sqlite_errorname", None))
    # A missing/expensive equity proof must not discard reconciled close totals.
    deadline = time.monotonic() + 1
    read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    try:
        row.update(_portfolio_return(read, month, following, cutoff, profile))
    except (sqlite3.Error, ValueError, DecimalException) as exc:
        row.update(return_state="NO_VERIFICADO", return_reason="ARS_EQUITY_SOURCE_OR_READ_BUDGET",
                   drawdown_reason="ARS_DAILY_EQUITY_SERIES_INCOMPLETE", return_error=getattr(exc, "sqlite_errorname", None))
    finally:
        read.set_progress_handler(None, 0)
    return row


def _publish_benchmarks(read, out, at, dataset):
    """Version the national IPC already received by the normal macro worker.

    ``fetched_at`` is a receipt, never an inferred INDEC publication time.
    Versions become knowable at this publication and historical reads retain
    the original value even when financial_series is refreshed or corrected.
    """
    if not read.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='financial_series'").fetchone():
        return {"state": "NO_VERIFICADO", "reason": "IPC_MACRO_SOURCE_NOT_RECEIVED", "published": 0}
    rows = read.execute("""SELECT observed_date,value,unit,fetched_at FROM financial_series
                           WHERE source='INDEC / datos.gob.ar' AND indicator='IPC mensual INDEC'
                             AND observed_date>=? ORDER BY observed_date DESC LIMIT 121""", (FIRST_MONTH.isoformat(),))
    published = received_count = 0
    for number, row in enumerate(rows, 1):
        if number > 120:
            raise ValueError("IPC_PUBLICATION_READ_BUDGET")
        try:
            observed = date.fromisoformat(row["observed_date"])
            received = _instant(row["fetched_at"])
            value = _decimal(row["value"])
            if (observed.day != 1 or row["unit"] != "% mensual" or received > at
                    or _boundary(_next(observed)) > received or value <= -100 or value > 1000):
                continue
        except (ValueError, TypeError, DecimalException):
            continue
        received_count += 1
        month = observed.isoformat()[:7]
        # The version identifies the actual value; the publication clock is
        # independently retained, including a source correction to an old value.
        stable = {"month": month, "indicator": "IPC", "pct": str(value), "source": IPC_SOURCE, "series_id": IPC_SERIES}
        fingerprint = sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        previous = out.execute("""SELECT digest,revision,known_at FROM monthly_benchmarks
                              WHERE dataset=? AND indicator='IPC' AND month=? ORDER BY revision DESC LIMIT 1""",
                              (dataset, month)).fetchone()
        known_at = at.isoformat(timespec="microseconds")
        if previous and previous["known_at"] > known_at:
            raise ValueError("IPC_PUBLICATION_CLOCK_ROLLBACK")
        if previous and previous["digest"] == fingerprint:
            continue
        revision = previous["revision"] + 1 if previous else 1
        body = stable | {"version": f"INDEC-IPC-NACIONAL-{month}-R{revision}-{fingerprint[:12]}",
                         "source_fetched_at": received.isoformat(timespec="microseconds"),
                         "publication_time_basis": "FIRST_VERSIONED_MACRO_RECEIPT", "released_at": None}
        out.execute("INSERT INTO monthly_benchmarks VALUES(?,?,?,?,?,?,?)",
                    (dataset, month, "IPC", revision, known_at, fingerprint,
                     json.dumps(body, sort_keys=True, separators=(",", ":"))))
        published += 1
    return ({"state": "COMPLETE", "published": published} if received_count else
            {"state": "NO_VERIFICADO", "reason": "IPC_MACRO_SOURCE_NOT_RECEIVED", "published": 0})


def materialize_benchmarks(*, at, db_path=None, root=None):
    """Optional hook for the existing macro refresh; no new worker or HTTP write."""
    from rc6_counterfactual_close import DB_NAME, _writer, source_reader

    source = database_path()
    if db_path is not None and Path(db_path).absolute() != source:
        raise ValueError("MONTHLY_PAPER_SOURCE_UNVERIFIED")
    target = (Path(root) if root is not None else artifact_root(source) / "reports") / DB_NAME
    with source_reader(source) as read, closing(_writer(target)) as out:
        read.execute("BEGIN")
        deadline = time.monotonic() + 1
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        identity = identity_from_connection(read)
        out.executescript(SNAPSHOT_SCHEMA)
        with out:
            return _publish_benchmarks(read, out, _instant(at), identity["dataset_id"])


def read_benchmarks(source, as_of, months, *, connection=None):
    """Read immutable IPC versions known at this dashboard clock."""
    from rc6_counterfactual_close import DB_NAME

    source = checked_path(source)
    if connection is None:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=.15)) as primary:
            dataset = identity_from_connection(primary)["dataset_id"]
    else:
        dataset = identity_from_connection(connection)["dataset_id"]
    target = checked_path(artifact_root(source) / "reports" / DB_NAME)
    observations = []
    cutoff = _instant(as_of)
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True, timeout=.15)) as read:
        deadline = time.monotonic() + .2
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        read.execute("PRAGMA query_only=ON")
        read.execute("BEGIN")
        for month in months:
            row = read.execute("""SELECT known_at,digest,payload FROM monthly_benchmarks
                               WHERE dataset=? AND indicator='IPC' AND month=? AND known_at<=?
                               ORDER BY revision DESC LIMIT 1""",
                               (dataset, month, cutoff.isoformat(timespec="microseconds"))).fetchone()
            if row is None:
                continue
            known, digest, payload = row
            if len(payload) > 4096:
                raise ValueError("IPC_SNAPSHOT_READ_BUDGET")
            body = json.loads(payload)
            stable = {k: body.get(k) for k in ("month", "indicator", "pct", "source", "series_id")}
            if (stable["month"] != month or stable["indicator"] != "IPC" or stable["source"] != IPC_SOURCE
                    or stable["series_id"] != IPC_SERIES or _instant(body["source_fetched_at"]) > _instant(known)
                    or sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != digest):
                raise ValueError("IPC_SNAPSHOT_IDENTITY_UNVERIFIED")
            observations.append((month, body["pct"], body["version"], _instant(known), body["source"]))
    return tuple(observations)


def materialize(*, at, db_path=None, root=None, session=None, snapshot_red=False):
    from rc6_counterfactual_close import DB_NAME, _writer, source_reader

    at = _instant(at)
    current = at.astimezone(ART).date()
    day = session or current
    if (snapshot_red or not isinstance(day, date) or not es_dia_habil_operativo(day)
            or day > current or at < postclose_window(day)[0]):
        raise ValueError("MONTHLY_POSTCLOSE_PAPER_REQUIRED")
    if current < FIRST_MONTH:
        return {"state": "NOT_APPLICABLE", "reason": "BEFORE_MONTHLY_SCOPE"}
    source = database_path()
    if db_path is not None and Path(db_path).absolute() != source:
        raise ValueError("MONTHLY_PAPER_SOURCE_UNVERIFIED")
    if (os.getenv("ALLOW_REAL_ORDERS", "false").lower() not in {"false", "0", ""}
            or os.getenv("REAL_ORDER_CAPABILITY", "BLOCKED") != "BLOCKED"
            or os.getenv("EXECUTION_MODE", "SIMULATION") not in {"SIMULATION", "SIMULATED"}):
        raise ValueError("MONTHLY_PAPER_SAFETY_CONTRADICTION")
    target = (Path(root) if root is not None else artifact_root(source) / "reports") / DB_NAME
    source_stat = source.stat()
    with closing(_writer(target)) as out, source_reader(source) as read:
        read.execute("BEGIN")
        identity = identity_from_connection(read)
        guard = read.execute("SELECT mode,real_orders_sent,session_state FROM observer_state WHERE id=1").fetchone()
        if (guard is None or guard[0] != "PRODUCTION_PAPER" or type(guard[1]) is not int or guard[1] != 0
                or guard[2] not in {"MARKET_CLOSED", "CLOSED"}):
            raise ValueError("MONTHLY_PAPER_STATE_UNVERIFIED")
        out.executescript(SNAPSHOT_SCHEMA)
        out.execute("BEGIN IMMEDIATE")
        dataset = identity["dataset_id"]
        benchmarks = _publish_benchmarks(read, out, at, dataset)
        existing = {r["month"]: r for r in out.execute("""SELECT m.* FROM monthly_performance m JOIN (
                 SELECT month,max(revision) revision FROM monthly_performance WHERE dataset=? AND version=? GROUP BY month
                 ) v USING(month,revision) WHERE dataset=? AND version=?""", (dataset, VERSION, dataset, VERSION))}
        months = month_index(current)
        due = [m for m in reversed(months) if m in months[-2:] or m.isoformat()[:7] not in existing]
        last = {}
        for month in due[:MAX_MONTHS_PER_CLOSE]:
            key = month.isoformat()[:7]
            previous = existing.get(key)
            if previous and (previous["source_dev"], previous["source_inode"]) != (source_stat.st_dev, source_stat.st_ino):
                raise ValueError("MONTHLY_PAPER_SOURCE_REPLACED")
            known_at = at.isoformat(timespec="microseconds")
            if previous and previous["known_at"] > known_at:
                raise ValueError("MONTHLY_CUT_CLOCK_ROLLBACK")
            # Retries on the same rueda use one stable ART ledger boundary.
            row = _measure(read, month, postclose_window(day)[0], identity["initial_capital_json"])
            payload = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            fingerprint = sha256(payload.encode()).hexdigest()
            revision = previous["revision"] if previous else 0
            if not previous or previous["digest"] != fingerprint:
                revision += 1
                out.execute("INSERT INTO monthly_performance VALUES(?,?,?,?,?,?,?,?,?)",
                            (dataset, source_stat.st_dev, source_stat.st_ino, key, VERSION, revision, known_at, fingerprint, payload))
            last[key] = revision
        after = source.stat()
        if (after.st_dev, after.st_ino) != (source_stat.st_dev, source_stat.st_ino):
            raise ValueError("MONTHLY_PAPER_SOURCE_REPLACED")
        out.commit()
    return {"state": "COMPLETE", "version": VERSION, "revisions": last,
            "session": day.isoformat(), "known_at": at.isoformat(timespec="microseconds"), "benchmarks": benchmarks}


def read_snapshots(source, as_of, months, *, connection=None):
    from rc6_counterfactual_close import DB_NAME

    source = checked_path(source)
    info = source.stat()
    if connection is None:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=.15)) as primary:
            dataset = identity_from_connection(primary)["dataset_id"]
    else:
        dataset = identity_from_connection(connection)["dataset_id"]
    target = checked_path(artifact_root(source) / "reports" / DB_NAME)
    lookup = """SELECT known_at,digest,payload,revision FROM monthly_performance
                WHERE dataset=? AND source_dev=? AND source_inode=? AND version=? AND month=? AND known_at<=?
                ORDER BY revision DESC LIMIT 1"""
    result = {}
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True, timeout=.15)) as conn:
        deadline = time.monotonic() + .2
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        as_of = _instant(as_of)
        cutoff = as_of.isoformat(timespec="microseconds")
        for month in months:
            row = conn.execute(lookup, (dataset, info.st_dev, info.st_ino, VERSION, month, cutoff)).fetchone()
            if row is None:
                continue
            known, digest, payload, revision = row
            if len(payload) > 8192 or sha256(payload.encode()).hexdigest() != digest:
                raise ValueError("MONTHLY_SNAPSHOT_DIGEST_UNVERIFIED")
            body = json.loads(payload)
            if body.get("month") != month or body.get("currency") != "ARS" or _instant(body["as_of"]) > _instant(known):
                raise ValueError("MONTHLY_SNAPSHOT_IDENTITY_UNVERIFIED")
            result[month] = body | {"known_at": known, "revision": revision, "digest": digest, "version": VERSION}
    return result
