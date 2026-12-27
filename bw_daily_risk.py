"""Corte diario PAPER por moneda, persistente y sin acceso a red.

Base de medianoche reconstruida del ledger, nunca la riqueza al reiniciar.
Sin marca de cierre anterior conciliada para un carry spot: bloquea el día.
La caución se devenga por contrato; su principal no es ganancia ni caja libre.
"""
from contextlib import closing
from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, cash_currency, decimal_value, utc_microseconds
from bt_caucion_paper import money
from rc6_performance.writer_timing import WriterTiming
from rc6_performance.snapshot_writer import (ProjectionWriter, SnapshotUnavailable,
                                             risk_tables_have_triggers)

TZ = ZoneInfo('America/Argentina/Buenos_Aires')
ZERO = Decimal('0')
_MARK_FIELDS = ('symbol', 'asset_class', 'settlement', 'currency', 'market')
_MAX_ISSUES = 8
_MAX_NEWER_RECEIPTS = 64


def _mark_issue(origin, reason, position=None, quote=None):
    def clock(field):
        value = getattr(quote, field, None)
        try:
            return aware_datetime(value).isoformat() if value else None
        except (ValueError, TypeError, OverflowError):
            return None

    return {'origin': origin, 'reason': reason,
            'symbol': str(position['symbol'])[:40] if position else None,
            'observed_at': clock('observed_at'), 'book_at': clock('book_at')}


def _stale_evidence(currency, input_at, evaluated_at, issues):
    return {'currency': currency, 'input_at': input_at, 'evaluated_at': evaluated_at,
            'reused': evaluated_at != input_at, 'issues': issues[:_MAX_ISSUES],
            'truncated': len(issues) > _MAX_ISSUES}


def _supplied_quote(quotes, identity):
    # Legacy callers key by ticker. An identifiable *other* variant is not
    # evidence about this lot. An ambiguous or invalid override fails closed.
    for key in (identity, identity[:3], identity[0]):
        if key not in quotes:
            continue
        q = quotes[key]
        if key != identity and q is not None:
            try:
                other = (q.symbol, q.asset_class, q.settlement, *q.monetary_identity())
            except (AttributeError, TypeError, ValueError):
                return True, q
            if (other != identity and other[0] == identity[0]
                    and all(value and value != 'UNKNOWN' for value in other)):
                continue
        return True, q
    return False, None


def loss_limit_crossed(daily_pnl, realized_today, budget):
    """Mismo umbral inclusivo para PAPER y replay; 1% se convierte antes."""
    budget = decimal_value(budget, 'presupuesto diario', positive=True)
    realized_today = decimal_value(realized_today, 'realizado hoy')
    daily_pnl = None if daily_pnl is None else decimal_value(daily_pnl, 'PnL diario')
    return realized_today <= -budget or (daily_pnl is not None and daily_pnl <= -budget)


def init_schema(store):
    with store.connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS paper_risk_capital(
          currency TEXT PRIMARY KEY, initial_capital TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_daily_risk(
          day TEXT NOT NULL, currency TEXT NOT NULL, baseline_equity TEXT,
          limit_pct TEXT NOT NULL, loss_budget TEXT, last_equity TEXT,
          daily_pnl TEXT, state TEXT NOT NULL, latched_at TEXT,
          evaluated_at TEXT NOT NULL, detail TEXT NOT NULL,
          PRIMARY KEY(day,currency));
        -- Controller clock checks the chronology of every position once per
        -- currency. A covering index avoids walking the wide features_json
        -- ledger pages four times. This is a parent-owned schema operation.
        CREATE INDEX IF NOT EXISTS idx_paper_position_risk_currency_clock
          ON paper_positions(currency,opened_at,closed_at);
        """)


def caucion_pnl(p, at, *, exclusive=False):
    opened = aware_datetime(p['opened_at'])
    if opened > at or (exclusive and opened == at):
        return ZERO
    if p['status'] == 'CANCELLED_ADMIN':
        if p.get('admin_cancel_receipt_verified') is not True:
            raise ValueError('CAUCION_ADMIN_RECEIPT_REQUIRED')
        cancelled = aware_datetime(p['admin_cancelled_at'])
        if cancelled < opened:
            raise ValueError('CAUCION_ADMIN_CLOCK_INVALID')
        if cancelled < at or (not exclusive and cancelled == at):
            return ZERO
    fees = decimal_value(p['total_fees'], 'costos', nonnegative=True)
    if p['settled_at'] and aware_datetime(p['settled_at']) <= at:
        return decimal_value(p['gross_interest'], 'interés', nonnegative=True) - fees
    days = max(0,min(p['interest_days'], (at.astimezone(TZ).date()-opened.astimezone(TZ).date()).days))
    return money(decimal_value(p['principal'],'capital',positive=True) *
                 decimal_value(p['annual_rate_fraction'],'tasa',nonnegative=True) *
                 days / p['day_count_basis']) - fees


class DailyRisk:
    def __init__(self, broker, limit_pct, *, soft_limit_pct=None):
        self.broker, self.store = broker, broker.store
        # Scheduling hint only: never cache a risk result across transactions.
        # On a WAL upgrade conflict the full projection must be recomputed
        # under the write lock. Avoid trying that known-contended route on
        # the very next periodic call; probe optimistically again thereafter.
        self._periodic_locked_next = False
        self.limit_pct = decimal_value(limit_pct,'pérdida diaria %',positive=True)
        self.soft_limit_explicit = soft_limit_pct is not None
        self.soft_limit_pct = (self.limit_pct if soft_limit_pct is None else
                               decimal_value(soft_limit_pct,'freno diario blando %',positive=True))
        if self.limit_pct > 100:
            raise ValueError('Pérdida diaria expresada en porcentaje: 1 significa 1%')
        if self.soft_limit_pct > self.limit_pct:
            raise ValueError('El freno blando no puede superar al límite duro')

    def soft_stop_crossed(self, row):
        """Frena aperturas sin crear intenciones de salida ni tocar el latch."""
        baseline = row.get('baseline_equity')
        daily = row.get('daily_pnl')
        if baseline is None or daily is None:
            return False
        budget = decimal_value(baseline,'base diaria',positive=True)*self.soft_limit_pct/100
        return decimal_value(daily,'PnL diario') <= -budget

    def _mark_error(self, p, identity, q, at):
        if q is None:
            return 'QUOTE_MISSING'
        try:
            if (q.symbol, q.asset_class, q.settlement, *q.monetary_identity()) != identity:
                return 'QUOTE_IDENTITY_MISMATCH'
            error = q.time_error(at, max_age_seconds=self.broker.quote_max_age_seconds)
            if error:
                return error
        except (AttributeError, ValueError, TypeError, ArithmeticError):
            return 'QUOTE_INVALID'
        try:
            if not decimal_value(q.bid, 'bid', positive=True) <= decimal_value(q.ask, 'ask', positive=True):
                return 'BID_ASK_INVALID'
        except (AttributeError, ValueError, TypeError, ArithmeticError):
            return 'BID_ASK_INVALID'
        if q.metadata_source == 'IOL_REST' and p['asset_class'] in {'BONOS', 'LETRAS', 'OBLIGACIONES'}:
            from rc6_fixed_income_iol_evidence import iol_reviewed_position_book
            try:
                iol_reviewed_position_book(self.store, p, q, at)
            except (KeyError, OSError, ValueError, TypeError, ArithmeticError):
                return 'FI_IOL_BOOK_UNVERIFIED'
        return ''

    def _daily_mark(self, c, p, at, quotes, *, locked_live):
        identity = tuple(p.get(field) for field in _MARK_FIELDS)
        if any(not value or value == 'UNKNOWN' for value in identity):
            return None, 'POSITION_IDENTITY_INCOMPLETE'
        supplied, q = _supplied_quote(quotes, identity)
        if supplied:
            error = self._mark_error(p, identity, q, at)
            if error:
                return q, error
        cutoff = utc_microseconds(at)
        # Receipt order (id) is authoritative, including a withdrawn book.
        # Use the caller's snapshot and skip only receipts after the cutoff,
        # never a malformed receipt, stale book or missing bid at that cutoff.
        rows = c.execute("""SELECT * FROM market_snapshots WHERE symbol=? AND asset_class=?
            AND settlement=? AND currency=? AND market=? ORDER BY id DESC LIMIT ?""",
            (*identity, _MAX_NEWER_RECEIPTS + 1))
        for index, row in enumerate(rows):
            try:
                received = utc_microseconds(row['observed_at'])
                if received > cutoff:
                    if locked_live:
                        # A transaction admitting a live PAPER fill must retry
                        # with a fresh clock instead of reviving a prior bid.
                        return None, 'RECEIPT_AFTER_LOCKED_CUTOFF'
                    if index == _MAX_NEWER_RECEIPTS:
                        return None, 'MARK_LOOKBACK_LIMIT'
                    continue
                # Under the live lock a scanner quote cannot displace the
                # latest persisted response, even if receipt clocks invert.
                if supplied and not locked_live and received < utc_microseconds(q.observed_at):
                    return q, ''
                stored = self.store.quote_from_snapshot(row)
            except (KeyError, ValueError, TypeError, ArithmeticError):
                return None, 'SNAPSHOT_INVALID'
            return stored, self._mark_error(p, identity, stored, at)
        return (q, '') if supplied else (None, 'QUOTE_MISSING')

    def _evaluate_periodic_snapshot(self, at):
        # This optimization serves the supervisor's standalone periodic
        # evaluation, never a caller-owned admission/fill transaction.
        with WriterTiming("DAILY_RISK") as timing, closing(self.store.connect()) as c, c:
            writer = ProjectionWriter(c, timing, "DAILY_RISK")
            if risk_tables_have_triggers(c):
                raise SnapshotUnavailable("DAILY_RISK_TRIGGERED_PROJECTION")
            writes, state_params = [], {}
            results = self._evaluate_cut(at, connection=c, projection_only=True,
                                         _read_plan=(writes, state_params))
            if not writes:
                return results
            writer.acquire()
            for sql, params in writes:
                c.execute(sql, params)
            # Return the actual persisted receipt, not a predicted row.
            for currency, (day,) in state_params.items():
                row = dict(c.execute("SELECT * FROM paper_daily_risk WHERE day=? AND currency=?",
                                     (day, currency)).fetchone())
                if row['state'] == 'STALE_MARKS' and 'stale_marks' in results[currency]:
                    row['stale_marks'] = results[currency]['stale_marks']
                results[currency] = row
            return results

    def evaluate(self, at, *, connection=None, quotes=None, projection_only=False, periodic=False):
        at = aware_datetime(at)
        if connection is None:
            if periodic and quotes is None:
                if self._periodic_locked_next:
                    self._periodic_locked_next = False
                else:
                    try:
                        return self._evaluate_periodic_snapshot(at)
                    except SnapshotUnavailable as exc:
                        # First day/capital, actual new loss, custom triggers
                        # or concurrent commits: recompute once under lock.
                        # Only actual SQLITE_BUSY snapshot contention predicts
                        # another redundant read; other fallbacks don't.
                        self._periodic_locked_next = (
                            str(exc) == "PAPER_PROJECTION_SNAPSHOT_BUSY")
            with WriterTiming("DAILY_RISK") as timing, closing(self.store.connect()) as c, c:
                timing.before_begin()
                c.execute('BEGIN IMMEDIATE')
                timing.acquired()
                return self.evaluate(at, connection=c, quotes=quotes, projection_only=True)
        return self._evaluate_cut(at, connection=connection, quotes=quotes,
                                  projection_only=projection_only)

    def _evaluate_cut(self, at, *, connection, quotes=None, projection_only=False, _read_plan=None):
        c = connection
        locked_live = not projection_only and getattr(self.broker, 'clock_fn', None) is not None
        day = at.astimezone(TZ).date().isoformat()
        start = datetime.combine(at.astimezone(TZ).date(),time.min,TZ)
        results = {}
        # _positions_at validates every currency, including historical fills
        # and native FI receipts. Share that one projection only in this call,
        # at this cutoff and inside the caller's pinned SQLite transaction.
        positions = None
        caucion_positions = None
        expected_changes = None

        def risk_write(sql, params):
            nonlocal expected_changes
            if _read_plan is not None:
                _read_plan[0].append((sql, params))
                return
            cursor = c.execute(sql, params)
            if expected_changes is not None:
                # rowcount covers this direct risk write. total_changes also
                # sees trigger and other side effects, which force a new walk.
                expected_changes += cursor.rowcount

        for currency, capital in sorted(self.broker.initial_balances.items()):
            previous = c.execute('SELECT * FROM paper_daily_risk WHERE day=? AND currency=?',
                                 (day,currency)).fetchone()
            latest_row = c.execute("""SELECT evaluated_at FROM paper_daily_risk
                WHERE currency=? ORDER BY rc6_instant_us(evaluated_at) DESC LIMIT 1""",
                (currency,)).fetchone()
            latest_at = latest_row['evaluated_at'] if latest_row else None
            input_at = at.isoformat()
            latest_dt = aware_datetime(latest_at) if latest_at else None
            rollback_seconds = ((latest_dt - at).total_seconds()
                                if latest_dt is not None and latest_dt > at else 0)
            if rollback_seconds > 0:
                # Live PAPER has several read-only evaluators. A fresher risk
                # snapshot can legitimately win the SQLite race after another
                # worker captured its candidate timestamp. Reusing that newer
                # same-day snapshot is conservative: LATCHED/STALE states stay
                # blocking and a hard loss latch can never be reset by it.
                # A larger/previous-day clock reversal remains fail-closed.
                freshness_budget = max(0.0, float(self.broker.quote_max_age_seconds))
                same_day = latest_dt.astimezone(TZ).date() == at.astimezone(TZ).date()
                # A READY snapshot from the future cannot authorize a live
                # admission under lock. A later withdrawal could be invisible.
                if (same_day and rollback_seconds <= freshness_budget and previous
                        and previous['evaluated_at'] == latest_at
                        and not (locked_live and previous['state'] == 'READY')):
                    reused = dict(previous)
                    reused['input_at'] = input_at
                    reused['reused_fresher_evaluation_at'] = latest_at
                    reused['clock_skew_seconds'] = rollback_seconds
                    if reused['state'] == 'STALE_MARKS':
                        reused['stale_marks'] = _stale_evidence(currency, input_at, latest_at, [
                            _mark_issue('REUSED_DAILY_RISK', 'PRIOR_STALE_MARKS')])
                    results[currency] = reused
                    continue
                results[currency] = {
                    'state':'CLOCK_ROLLBACK',
                    'latched_at':previous['latched_at'] if previous else None,
                    'input_at':input_at,
                    'latest_evaluated_at':latest_at,
                    'clock_skew_seconds':rollback_seconds,
                }
                continue
            if _read_plan is not None:
                # No simulated insertion: first-of-day and first capital must
                # preserve SQLite's original sequential full-lock semantics.
                cap_row = c.execute('SELECT initial_capital FROM paper_risk_capital WHERE currency=?',
                                    (currency,)).fetchone()
                if previous is None or cap_row is None:
                    raise SnapshotUnavailable("DAILY_RISK_INITIAL_CUT")
                saved_capital = Decimal(cap_row[0])
            else:
                risk_write('INSERT OR IGNORE INTO paper_risk_capital VALUES(?,?)',(currency,str(capital)))
                saved_capital = Decimal(c.execute('SELECT initial_capital FROM paper_risk_capital WHERE currency=?',
                                                 (currency,)).fetchone()[0])
            baseline, equity, daily, budget = None, None, None, None
            issues = []
            state, detail = 'READY', 'Base del ledger; valuación neta de costos y deslizamiento de salida'
            latched = previous['latched_at'] if previous else None
            try:
                for p in c.execute('SELECT opened_at,closed_at FROM paper_positions WHERE currency=?',(currency,)):
                    if any(p[k] and aware_datetime(p[k])>at for k in ('opened_at','closed_at')):
                        raise ValueError('Ledger con fechas futuras')
                if c.execute("""SELECT 1 FROM paper_spot_sales s JOIN paper_fills f ON f.id=s.fill_id
                    JOIN paper_positions p ON p.paper_id=s.paper_id WHERE p.currency=?
                    AND rc6_instant_us(f.filled_at)>rc6_instant_us(?) LIMIT 1""",
                    (currency,at.isoformat())).fetchone():
                    raise ValueError('Ledger parcial con fechas futuras')
                if positions is None or not c.in_transaction or expected_changes != c.total_changes:
                    expected_changes = None
                    # The same fence also invalidates the caucion proof: risk
                    # writes may fire triggers on either ledger.
                    caucion_positions = None
                    before_walk = c.total_changes
                    opened_rows, closed_rows = self.broker._positions_at(at, c)
                    if before_walk != c.total_changes:
                        raise ValueError('Ledger modificado durante la proyección')
                    # All ledger fields are scalar. Detach the rows both from
                    # the producer and from consumers of each currency.
                    positions = tuple(dict(p) for batch in (opened_rows, closed_rows) for p in batch)
                    if c.in_transaction:
                        expected_changes = before_walk
                rows = [p.copy() for p in positions if p['currency'] == currency]
                if c.in_transaction and expected_changes == c.total_changes:
                    if caucion_positions is None:
                        # positions() validates the complete receipt-bound
                        # caucion ledger before filtering a currency. Reuse
                        # only that detached proof within this unchanged cut.
                        # Preserve DailyRisk's existing current-fee semantics
                        # (no as_of override), not historical mark valuation.
                        projected = self.broker.cauciones.positions(connection=c)
                        if not c.in_transaction or expected_changes != c.total_changes:
                            expected_changes = None
                            raise ValueError('Ledger de cauciones modificado durante la proyección')
                        caucion_positions = tuple(dict(p) for p in projected)
                    cauciones = [p.copy() for p in caucion_positions if p['currency'] == currency]
                else:
                    # A non-pinned caller retains the independent validation
                    # performed by each original per-currency read.
                    caucion_positions = None
                    cauciones = self.broker.cauciones.positions(currency=currency,connection=c)
                from rc6_paper_family_lifecycle import fund_risk_snapshot, future_risk_snapshot
                future_before = future_risk_snapshot(
                    self.store, currency, start, connection=c,
                    max_mark_age_seconds=self.broker.quote_max_age_seconds, exclusive=True)
                future_now = future_risk_snapshot(
                    self.store, currency, at, connection=c,
                    max_mark_age_seconds=self.broker.quote_max_age_seconds)
                fund_before = fund_risk_snapshot(self.store, currency, start, connection=c, exclusive=True)
                fund_now = fund_risk_snapshot(self.store, currency, at, connection=c, redemption_start=start)
                before = realized = today_realized = unrealized = ZERO
                missing_spot_reference = False
                carry = future_before["carry"] or future_before["stale"] or fund_before["unpriced"]
                stale = future_now["stale"] or future_now["carry"] or fund_now["stale"]
                if future_now['stale']:
                    issues.append(_mark_issue('FUTURES', 'MARK_STALE'))
                if future_now['carry']:
                    issues.append(_mark_issue('FUTURES', 'OVERNIGHT_CARRY'))
                if fund_now['stale']:
                    issues.append(_mark_issue('FCI', 'NAV_UNPRICED' if fund_now['unpriced'] else 'NAV_STALE'))
                for p in rows:
                    opened = aware_datetime(p['opened_at'])
                    closed = aware_datetime(p['closed_at']) if p['closed_at'] else None
                    if opened > at or (closed and (closed > at or closed < opened)):
                        raise ValueError('Ledger con fechas futuras o invertidas')
                    if p['status'] not in {'OPEN','CLOSED'} or (p['status']=='CLOSED') != bool(closed):
                        raise ValueError('Estado y fecha del ledger incompatibles')
                    reference = None
                    prior_net = ZERO
                    if opened < start and (not closed or closed >= start):
                        if p['asset_class'] in {'ACCIONES', 'CEDEARS'}:
                            from rc6_spot_carry import prior_session_reference
                            # Each virtual sale and the residual lot receive only
                            # their own share of the frozen prior-session net.
                            reference = prior_session_reference(c, p, start)
                            if reference is None:
                                missing_spot_reference = carry = True
                            else:
                                prior_net = decimal_value(reference, 'referencia neta spot')
                                before += prior_net
                        else:
                            carry = True
                    if closed:
                        net = decimal_value(p['net_pnl'],'PnL cerrado')
                        realized += net
                        if closed < start:
                            before += net
                        else:
                            today_realized += net - prior_net
                        continue
                    q, error = self._daily_mark(c, p, at, quotes or {}, locked_live=locked_live)
                    if error:
                        issues.append(_mark_issue('POSITION', error, p, q))
                        stale = True
                        continue
                    factor = self.broker._position_multiplier(p)
                    qty = decimal_value(p['quantity'],'cantidad',positive=True)
                    if reference is not None:
                        # Match the sell grid used by the prior mark and PAPER
                        # execution. A flat bid must not produce a rounding gap.
                        grid = (q.contract if q.contract and q.contract.price_tick is not None
                                else self.broker._position_spot_grid(p))
                        exit_price = self.broker._spot_fill_price(q.bid, side="SELL", contract=grid, at=at)
                    else:
                        exit_price = (q.bid*(1-self.broker.slippage)).quantize(Decimal('0.0001'))
                    fi_now = self.broker._fi_valuation_at(c, p, at, exit_price)
                    if fi_now is not None:
                        from rc6_fixed_income_portfolio_bridge import valuation_at
                        # A payout in another denomination has no approved FX
                        # PnL basis: never convert it implicitly to buying power.
                        if fi_now.realized_pnl is None:
                            issues.append(_mark_issue('POSITION', 'FI_PNL_UNPRICED', p, q))
                            stale = True
                            continue
                        fi_before = (valuation_at(c, p['paper_id'], start,
                                                  p['entry_price'])
                                     if opened < start else None)
                        if fi_before is not None and fi_before.realized_pnl is None:
                            issues.append(_mark_issue('POSITION', 'FI_BASELINE_UNPRICED', p, q))
                            stale = True
                            continue
                        prior_realized = (fi_before.realized_pnl if fi_before else ZERO)
                        before += prior_realized
                        realized += fi_now.realized_pnl
                        today_realized += fi_now.realized_pnl - prior_realized
                        # The cost of exiting the residual nominal is a PAPER
                        # reserve only, not a claim of native FI sale authority.
                        residual_exit_fee = (self.broker._cost(
                            exit_price*factor, fi_now.residual_nominal,
                            p['asset_class'], currency=currency)
                            if fi_now.residual_nominal > 0 else ZERO)
                        unrealized += fi_now.unrealized_pnl - residual_exit_fee
                        continue
                    unrealized += ((exit_price-Decimal(p['entry_price']))*qty*factor -
                        Decimal(p['entry_cost']) - self.broker._position_exit_fee_reserve(
                            p, exit_price*factor, qty, at=at, connection=c))
                before += future_before["realized"]
                realized += future_now["realized"]
                today_realized += future_now["realized"] - future_before["realized"]
                unrealized += future_now["unrealized"]
                before += fund_before["realized"] + fund_before["unrealized"]
                realized += fund_now["realized"]
                # A paid fund's prior mark is already in the midnight base.
                # Keep lifetime realized P&L intact for equity and cash.
                today_realized += fund_now["realized"] - fund_before["realized"] - fund_now["redeemed_prior_net"]
                unrealized += fund_now["unrealized"]
                candidate = capital + before + sum((caucion_pnl(p,start,exclusive=True) for p in cauciones),ZERO)
                baseline = ((Decimal(previous['baseline_equity']) if previous['baseline_equity'] is not None else None)
                            if previous else candidate if not carry else None)
                # A cached baseline does not replace a missing carry receipt.
                # Keep the persisted opening basis immutable even on failure.
                if missing_spot_reference:
                    baseline = None
                if baseline is not None:
                    budget = baseline*self.limit_pct/100
                if not stale:
                    equity = capital + realized + unrealized + sum((caucion_pnl(p,at) for p in cauciones),ZERO)
                    daily = equity-baseline if baseline is not None else None
                if capital != saved_capital or (previous and Decimal(previous['limit_pct']) != self.limit_pct):
                    state, detail = 'CONFIG_CHANGED', 'Capital cambiado o límite cambiado durante el día; requiere conciliación'
                elif missing_spot_reference:
                    state, detail = 'BASELINE_UNAVAILABLE', 'Posición spot sin referencia neta conciliada de la rueda anterior'
                elif baseline is None:
                    state, detail = 'BASELINE_UNAVAILABLE', 'Posiciones al inicio del día sin base conciliada'
                elif baseline <= 0 or capital <= 0:
                    state, detail = 'NO_CAPITAL', 'Sin base positiva en esta moneda'
                else:
                    if not latched and loss_limit_crossed(daily, today_realized, budget):
                        if _read_plan is not None:
                            # Event + notification + exit intents are a
                            # protective transaction; never batch them in a
                            # read-only speculative plan.
                            raise SnapshotUnavailable("DAILY_RISK_NEW_LATCH")
                        latched = at.isoformat()
                        risk_write('INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)',
                            (latched,'PRODUCTION_PAPER','PAPER_DAILY_LOSS',None,
                             f'{day} {currency}: corte diario. PnL {daily}; realizado {today_realized}; límite {budget}'))
                        risk_write('''INSERT INTO paper_exit_intents
                          SELECT paper_id,'EXIT_DUE','DAILY_LOSS_PAPER',?,
                            'Corte diario; espera libro ejecutable',?,0
                          FROM paper_positions WHERE status='OPEN' AND currency=?
                          ON CONFLICT(paper_id) DO UPDATE SET state='EXIT_DUE',
                            cause=COALESCE(paper_exit_intents.cause,excluded.cause),
                            due_at=COALESCE(paper_exit_intents.due_at,excluded.due_at),
                            supervised_at=excluded.supervised_at''', (latched,latched,currency))
                    if stale:
                        state, detail = 'STALE_MARKS', 'Faltan libros o valores cuota vigentes; PnL diario actual desconocido'
                    if future_now["margin_deficit"]:
                        state, detail = 'MARGIN_DEFICIT', 'La garantía reservada es inferior al requisito PAPER'
            except (ValueError,TypeError,ArithmeticError) as exc:
                state, detail = 'INVALID_LEDGER', type(exc).__name__
            if latched:
                state, detail = 'LATCHED', 'Corte persistente hasta otra fecha local; las salidas siguen activas'
            if previous and previous['loss_budget'] is not None:
                budget = Decimal(previous['loss_budget'])
            risk_write('''INSERT INTO paper_daily_risk VALUES(?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(day,currency) DO UPDATE SET last_equity=excluded.last_equity,
                daily_pnl=excluded.daily_pnl,state=excluded.state,latched_at=excluded.latched_at,
                evaluated_at=excluded.evaluated_at,detail=excluded.detail''',
                (day,currency,str(baseline) if baseline is not None else None,
                 str(self.limit_pct),str(budget) if budget is not None else None,
                 str(equity) if equity is not None else None,str(daily) if daily is not None else None,
                 state,latched,at.isoformat(),detail))
            if _read_plan is not None:
                _read_plan[1][currency] = (day,)
                # Only stale-mark metadata is needed until the actual write;
                # never expose a predicted database row to a consumer.
                results[currency] = {}
            else:
                results[currency] = dict(c.execute('SELECT * FROM paper_daily_risk WHERE day=? AND currency=?',
                                                 (day,currency)).fetchone())
            if state == 'STALE_MARKS':
                results[currency]['stale_marks'] = _stale_evidence(currency, input_at, input_at, issues)
        return results

    def admission_error(self, currency, at, *, connection=None, quotes=None, stale_evidence=None):
        row = self.evaluate(at,connection=connection,quotes=quotes)[cash_currency(currency)]
        if row['state'] != 'READY':
            code = 'DAILY_RISK_' + row['state']
            if row['state'] == 'STALE_MARKS' and stale_evidence is not None:
                stale_evidence.update(row.get('stale_marks', {}))
            if row['state'] == 'CLOCK_ROLLBACK':
                return (f"{code} input_at={row.get('input_at')} "
                        f"latest_evaluated_at={row.get('latest_evaluated_at')}")
            return code
        return 'DAILY_RISK_SOFT_STOP' if self.soft_stop_crossed(row) else ''

    def projected_admission_error(self, currency, at, committed_cost, *, connection=None):
        """Costo de caución comprometido hoy, incluso si se cobra al vencer.

        Un rechazo hipotético no activa latch ni registra un gasto. La
        evaluación del estado existente sí conserva un corte ya ocurrido.
        """
        cost = decimal_value(committed_cost, 'costo comprometido', nonnegative=True)
        row = self.evaluate(at,connection=connection)[cash_currency(currency)]
        if row['state'] != 'READY':
            return 'DAILY_RISK_' + row['state']
        projected = decimal_value(row['daily_pnl'], 'PnL diario') - cost
        soft_budget = (decimal_value(row['baseline_equity'],'base diaria',positive=True)
                       * self.soft_limit_pct / 100)
        if projected > -soft_budget:
            return ''
        return ('DAILY_RISK_PROJECTED_SOFT_STOP' if self.soft_limit_explicit
                else 'DAILY_RISK_PROJECTED_LOSS')
