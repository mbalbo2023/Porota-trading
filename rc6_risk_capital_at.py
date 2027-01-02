"""Causal capital cap for PAPER entry sizing. Never grants admission.

The locked path accepts only the exact ledger evaluation written by DailyRisk
in the caller's transaction. A preview may use a reconciled causal valuation
and initial capital only before any valuation exists. It may not invent a
capital amount from a future or unqualified row.
"""
from decimal import Decimal
from zoneinfo import ZoneInfo
import sqlite3

from bs_instrument_contracts import aware_datetime, cash_currency, decimal_value

TZ = ZoneInfo('America/Argentina/Buenos_Aires')
ZERO = Decimal(0)


def capital_at(connection, currency, initial, as_of, *, daily_configured, locked=False):
    """Return (cap, typed source). Invalid or ambiguous evidence gives zero."""
    try:
        initial = decimal_value(initial, 'initial risk capital', positive=True)
        currency = cash_currency(currency)
        at = aware_datetime(as_of)
        if locked and (not connection.in_transaction or not daily_configured):
            return ZERO, 'RISK_CAPITAL_LOCKED_DAILY_REQUIRED'
        if daily_configured:
            row = connection.execute(
                'SELECT evaluated_at,state,last_equity FROM paper_daily_risk WHERE day=? AND currency=?',
                (at.astimezone(TZ).date().isoformat(), currency)).fetchone()
            if row is not None:
                clock = aware_datetime(row[0])
                if clock > at:
                    return ZERO, 'RISK_CAPITAL_DAILY_FUTURE'
                if row[1] != 'READY' or row[2] is None:
                    return ZERO, 'RISK_CAPITAL_DAILY_NOT_READY'
                if clock == at:
                    equity = decimal_value(row[2], 'daily equity')
                    return min(initial, max(ZERO, equity)), 'EXACT_DAILY_EQUITY_CAPPED_AT_INITIAL'
                # A previously READY evaluation is not today's exact cut.
                # Retry at the actual clock; do not replace it with initial.
                return ZERO, 'RISK_CAPITAL_DAILY_CUT_MISMATCH'
            if locked:
                return ZERO, 'RISK_CAPITAL_DAILY_CUT_MISMATCH'
        # Exactly one reconciled latest-equity receipt per currency, joined to
        # its quality at the same instant. Do not select a row by latest ID
        # alone or accidentally skip a broken/future receipt to grant size.
        latest = connection.execute('''SELECT e.id,e.measured_at,e.equity,
                r.equity_id,q.measured_at,q.state,q.stale_positions
              FROM paper_equity_by_currency e
              LEFT JOIN paper_equity_reconciliation r ON r.currency=e.currency
              LEFT JOIN paper_valuation_quality q ON q.currency=e.currency
              WHERE e.currency=? ORDER BY e.id DESC LIMIT 1''', (currency,)).fetchone()
        if latest is None:
            # Empty, currency-scoped ledger only. This is preview only; the
            # final write still requires the independently computed DailyRisk
            # valuation. Missing tables or orphan fills fail closed.
            for table in ('paper_positions', 'paper_family_lifecycle',
                          'paper_future_positions', 'paper_cauciones'):
                if connection.execute(f'SELECT 1 FROM {table} WHERE currency=? LIMIT 1', (currency,)).fetchone():
                    return ZERO, 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'
            if connection.execute("""SELECT 1 FROM paper_fills f LEFT JOIN paper_positions p
                ON p.paper_id=f.paper_id WHERE p.paper_id IS NULL LIMIT 1""").fetchone():
                return ZERO, 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'
            # Events/marks with no coherent parent have no attributable
            # currency. An absent equity row cannot establish an empty
            # ledger in that case. Only this cold preview branch reads them.
            if connection.execute("""SELECT 1 FROM paper_family_lifecycle_events e
                LEFT JOIN paper_family_lifecycle l ON l.lifecycle_id=e.lifecycle_id
                WHERE l.lifecycle_id IS NULL OR e.family<>l.family LIMIT 1""").fetchone():
                return ZERO, 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'
            if connection.execute("""SELECT 1 FROM paper_future_marks m
                LEFT JOIN paper_future_positions p ON p.lifecycle_id=m.lifecycle_id
                WHERE p.lifecycle_id IS NULL LIMIT 1""").fetchone():
                return ZERO, 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'
            if connection.execute("""SELECT 1 FROM paper_position_marks m
                LEFT JOIN paper_positions p ON p.paper_id=m.paper_id
                WHERE p.paper_id IS NULL LIMIT 1""").fetchone():
                return ZERO, 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'
            # A valuation sidecar without its currency's equity snapshot is
            # evidence of a broken/restored valuation, not a cold ledger.
            for table in ('paper_equity_reconciliation', 'paper_valuation_quality'):
                if connection.execute(f'SELECT 1 FROM {table} WHERE currency=? LIMIT 1',
                                      (currency,)).fetchone():
                    return ZERO, 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'
            return initial, 'INITIAL_NO_EQUITY_SNAPSHOT'
        if (latest[3] != latest[0] or latest[4] is None or latest[5] != 'CURRENT'
                or type(latest[6]) is not int or latest[6] != 0):
            return ZERO, 'RISK_CAPITAL_VALUATION_UNQUALIFIED'
        instant = aware_datetime(latest[1])
        if instant > at or aware_datetime(latest[4]) != instant:
            return ZERO, 'RISK_CAPITAL_VALUATION_CUT_MISMATCH'
        # Cold preview fallback only: latest insertion may not be latest
        # chronological measurement. Reject a newer or contradictory equal
        # instant rather than granting capacity from an out-of-order receipt.
        # PaperStore supplies this exact integer UTC SQL scalar; no broad
        # scan occurs on the hot exact-DailyRisk locked path above.
        if connection.execute("""SELECT 1 FROM paper_equity_by_currency
            WHERE currency=? AND id<>? AND (rc6_instant_us(measured_at)>rc6_instant_us(?)
             OR (rc6_instant_us(measured_at)=rc6_instant_us(?) AND equity<>?)) LIMIT 1""",
            (currency, latest[0], latest[1], latest[1], latest[2])).fetchone():
            return ZERO, 'RISK_CAPITAL_VALUATION_ORDER_AMBIGUOUS'
        equity = decimal_value(latest[2], 'equity')
        return min(initial, max(ZERO, equity)), 'CAUSAL_RECONCILED_EQUITY_CAPPED_AT_INITIAL'
    except (ValueError, TypeError, ArithmeticError, sqlite3.Error, OverflowError):
        return ZERO, 'RISK_CAPITAL_EVIDENCE_INVALID'


def locked_limits(capital, *, candidate_risk, candidate_notional, risk_pct,
                  max_position_pct):
    """Existing per-trade and position fractions, rechecked at the lock."""
    if capital <= ZERO:
        return 'RISK_CAPITAL_LOCKED_UNAVAILABLE'
    if candidate_risk > capital * risk_pct:
        return 'RISK_CAPITAL_LOCKED_TRADE_CAP'
    if candidate_notional > capital * max_position_pct:
        return 'RISK_CAPITAL_LOCKED_POSITION_CAP'
    return ''
