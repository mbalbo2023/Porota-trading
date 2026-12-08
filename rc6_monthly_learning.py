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
from scripts.rc6_source_cycle_dispatch import postclose_window

FIRST_MONTH = date(2026, 11, 1)
VERSION = "rc6.paper-ars-monthly.v1"
BASIS = "PRODUCTION_PAPER_ARS_FIXED_SEED_V1"
SCOPE = "paper_positions · posiciones PAPER ARS cerradas, con parciales conciliados por posición"
EQUITY_SOURCE = "paper_learning_equity_closes → paper_equity_by_currency"
MAX_POSITIONS = 4000
MAX_MONTHS_PER_CLOSE = 12
SOURCE_SCHEMA = """
CREATE INDEX IF NOT EXISTS idx_learning_paper_closed ON paper_positions(closed_at, paper_id)
 WHERE source='PRODUCTION_PAPER' AND status='CLOSED';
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
    close = postclose_window(day)[0] - timedelta(minutes=8)
    return close, close + timedelta(minutes=2)


def _decimal(value):
    result = Decimal(str(value))
    if not result.is_finite() or abs(result.adjusted()) > 100:
        raise ValueError("MONTHLY_AMOUNT_UNVERIFIED")
    return result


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
                result[day] = (equity, row["measured_at"], row["equity_id"], row["release_sha"])
    return result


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
    result.update(baseline_at=opening[1] if opening else None, closing_at=closing_mark[1] if closing_mark else None,
                  baseline_equity_id=opening[2] if opening else None, closing_equity_id=closing_mark[2] if closing_mark else None,
                  baseline_release=opening[3] if opening else None, closing_release=closing_mark[3] if closing_mark else None)
    if opening and closing_mark:
        result.update(return_state="CERTIFIED", return_reason="", return_method=BASIS,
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
    try:
        row.update(_position_totals(read, _boundary(month), end if complete else at + timedelta(microseconds=1)))
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorname", None) == "SQLITE_INTERRUPT":
            raise
        row.update(close_state="NO_VERIFICADO", close_reason="MONTHLY_CLOSE_SCHEMA_OR_READ_BUDGET",
                   close_error=getattr(exc, "sqlite_errorname", None))
    try:
        row.update(_portfolio_return(read, month, following, cutoff, profile))
    except (sqlite3.Error, ValueError, DecimalException) as exc:
        if getattr(exc, "sqlite_errorname", None) == "SQLITE_INTERRUPT":
            raise
        row.update(return_state="NO_VERIFICADO", return_reason="ARS_EQUITY_SOURCE_OR_READ_BUDGET",
                   drawdown_reason="ARS_DAILY_EQUITY_SERIES_INCOMPLETE", return_error=getattr(exc, "sqlite_errorname", None))
    return row


def materialize(*, at, db_path=None, root=None, snapshot_red=False):
    from rc6_counterfactual_close import DB_NAME, _writer, source_reader

    at = _instant(at)
    current = at.astimezone(ART).date()
    if snapshot_red or not es_dia_habil_operativo(current) or at < postclose_window(current)[0]:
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
        existing = {r["month"]: r for r in out.execute("""SELECT m.* FROM monthly_performance m JOIN (
                 SELECT month,max(revision) revision FROM monthly_performance WHERE dataset=? AND version=? GROUP BY month
                 ) v USING(month,revision) WHERE dataset=? AND version=?""", (dataset, VERSION, dataset, VERSION))}
        months = month_index(current)
        due = [m for m in reversed(months) if m in months[-2:] or m.isoformat()[:7] not in existing]
        last = {}
        deadline = time.monotonic() + 3
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        for month in due[:MAX_MONTHS_PER_CLOSE]:
            key = month.isoformat()[:7]
            previous = existing.get(key)
            if previous and (previous["source_dev"], previous["source_inode"]) != (source_stat.st_dev, source_stat.st_ino):
                raise ValueError("MONTHLY_PAPER_SOURCE_REPLACED")
            known_at = at.isoformat(timespec="microseconds")
            if previous and previous["known_at"] > known_at:
                raise ValueError("MONTHLY_CUT_CLOCK_ROLLBACK")
            # Retries on the same rueda use one stable ART ledger boundary.
            row = _measure(read, month, postclose_window(current)[0], identity["initial_capital_json"])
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
    return {"state": "COMPLETE", "version": VERSION, "revisions": last}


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
