"""HF6-v2 bridge between the PAPER ledger and dynamic concurrent-risk policy.

Read/calculation layer only. It never talks to PPI and never writes orders.
It reconstructs partial realizations with the canonical spot ledger so winning
fills cannot hide losing fills when calculating consumed daily risk.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
import json
from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import cd_spot_ledger as spot_ledger
from bs_instrument_contracts import aware_datetime, cash_currency, decimal_value, family_name
from de_concurrent_risk_capacity_hf6 import capacity, full_trade_stop_risk

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
ZERO = Decimal("0")


class ConcurrentRiskGateError(ValueError):
    stale_evidence = None

    def record_block(self, features, stage):
        if features is not None and self.stale_evidence:
            features["daily_risk_block"] = dict(self.stale_evidence, stage=stage)


def _day_start(at):
    local = aware_datetime(at).astimezone(TZ)
    return datetime.combine(local.date(), time.min, TZ)


def _prior_spot_net(connection, row, start):
    """Read the same proportional reference as DailyRisk, without repricing it."""
    if row.get("asset_class") not in {"ACCIONES", "CEDEARS"} or aware_datetime(row["opened_at"]) >= start:
        return None
    from rc6_spot_carry import prior_session_reference
    reference = prior_session_reference(connection, row, start)
    if reference is None:
        raise ConcurrentRiskGateError("DAILY_RISK_BASELINE_UNAVAILABLE")
    return decimal_value(reference, "referencia neta spot")


def realized_losing_fills_today(broker, currency, at, *, connection) -> Decimal:
    """Sum absolute value of losing realized spot fills/closures for local day.

    `spot_ledger.positions_at` expands partial sales into their economic realized
    lots, so a profitable fill never nets away a losing fill for risk capacity.
    """
    currency = cash_currency(currency)
    at = aware_datetime(at)
    start = _day_start(at)
    _, realized = spot_ledger.positions_at(connection, at)
    return _realized_losses(connection, currency, start, at, realized)


def _realized_losses(connection, currency, start, at, realized):
    consumed = ZERO
    for row in realized:
        if row.get("currency") != currency:
            continue
        closed_at = aware_datetime(row.get("closed_at"))
        if not start <= closed_at <= at:
            continue
        pnl = decimal_value(row.get("net_pnl"), "PnL realizado")
        prior = _prior_spot_net(connection, row, start)
        if prior is not None:
            pnl -= prior
        if pnl < 0:
            consumed += -pnl
    return consumed


def position_stop_risk(broker, position, *, connection=None, prior_net=None) -> Decimal:
    """Full remaining-position risk using the financial family's loss contract.

    For a long option the loss is not the modeled stop distance: the premium
    can gap to zero. Concurrent risk therefore reserves the entire premium
    paid plus entry costs. Spot families retain the stop-loss model.
    """
    qty = decimal_value(position.get("quantity"), "cantidad", positive=True)
    entry = decimal_value(position.get("entry_price"), "entrada", positive=True)
    entry_cost = decimal_value(position.get("entry_cost"), "costo entrada", nonnegative=True)
    factor = broker._position_multiplier(position)
    family = family_name(position.get("asset_class"))
    if family == "OPCIONES":
        return entry * qty * factor + entry_cost
    stop = decimal_value(position.get("stop_price"), "stop", positive=True)
    modeled_stop_fill = broker._spot_fill_price(stop, side="SELL",
        contract=broker._position_spot_grid(position), at=position.get("opened_at"))
    try:
        exit_cost = broker._position_exit_fee_reserve(position, modeled_stop_fill * factor, qty,
                                                     at=position["opened_at"], connection=connection)
    except ValueError as exc:
        raise ConcurrentRiskGateError(str(exc)) from exc
    original_risk = full_trade_stop_risk(
        entry_price=entry,
        modeled_stop_fill=modeled_stop_fill,
        quantity=qty,
        cash_multiplier=factor,
        entry_cost=entry_cost,
        modeled_exit_cost=exit_cost,
    )
    if prior_net is None:
        return original_risk
    # The next day can lose both the original risk and a prior unrealized
    # gain. Preserve the full original reservation even after a negative mark.
    net_at_stop = (modeled_stop_fill - entry) * qty * factor - entry_cost - exit_cost
    return max(original_risk, prior_net - net_at_stop)


def open_stop_risk(broker, currency, at, *, connection) -> Decimal:
    currency = cash_currency(currency)
    start = _day_start(at)
    opened, _ = spot_ledger.positions_at(connection, aware_datetime(at))
    return _open_reserve(broker, connection, currency, start, at, opened)


def _open_reserve(broker, connection, currency, start, at, opened):
    total = ZERO
    for p in opened:
        if p.get("currency") != currency:
            continue
        family = family_name(p["asset_class"])
        if family in {"BONOS", "LETRAS", "OBLIGACIONES"}:
            from rc6_fixed_income_portfolio_bridge import position_at
            view = position_at(connection, p["paper_id"], at)
            if view is not None:
                # A long FI security can lose the entire residual investment.
                # An equity stop is not proof of an executable bond exit.
                # Never also reserve redeemed principal: the event receipt
                # already credits it in its own payout currency.
                original = decimal_value(p["quantity"], "FI original nominal", positive=True)
                entry = decimal_value(p["entry_price"], "FI entry price", positive=True)
                fee = decimal_value(p["entry_cost"], "FI entry cost", nonnegative=True)
                factor = broker._position_multiplier(p)
                total += (entry * view.residual_nominal * factor
                          + fee * view.residual_nominal / original)
                continue
        total += position_stop_risk(broker, p, connection=connection,
                                    prior_net=_prior_spot_net(connection, p, start))
    return total


def candidate_stop_risk(broker, *, entry_price, stop_price, quantity,
                        cash_multiplier, asset_class, currency=None, modeled_stop_fill=None) -> Decimal:
    qty = decimal_value(quantity, "cantidad candidata", positive=True)
    entry = decimal_value(entry_price, "entrada candidata", positive=True)
    factor = decimal_value(cash_multiplier, "multiplicador candidato", positive=True)
    entry_cost = broker._cost(entry * factor, qty, asset_class, currency=currency)
    if family_name(asset_class) == "OPCIONES":
        return entry * qty * factor + entry_cost
    if modeled_stop_fill is None:
        stop = decimal_value(stop_price, "stop candidato", positive=True)
        modeled_stop_fill = broker._spot_fill_price(stop, side="SELL")
    exit_cost = broker._cost(modeled_stop_fill * factor, qty, asset_class, currency=currency)
    return full_trade_stop_risk(
        entry_price=entry,
        modeled_stop_fill=modeled_stop_fill,
        quantity=qty,
        cash_multiplier=factor,
        entry_cost=entry_cost,
        modeled_exit_cost=exit_cost,
    )


def portfolio_capacity(broker, currency, at, *, candidate_risk=ZERO,
                       connection=None, quotes=None):
    """Return canonical concurrent-risk snapshot for one cash currency.

    DailyRisk remains the owner of baseline/soft-stop state. This function only
    combines that persisted/evaluated baseline with realized losing fills and
    stop risk of the remaining open book.
    """
    if broker.daily_risk is None:
        raise ConcurrentRiskGateError("CONCURRENT_RISK_NOT_CONFIGURED")
    if connection is None:
        # The preview owns this connection. SQLite's transaction context does
        # not close it; release its WAL/SHM resources independently of GC.
        # A caller-supplied connection below remains entirely caller-owned.
        with closing(broker.store.connect()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            try:
                return _capacity_locked(
                    broker, currency, at, candidate_risk=candidate_risk,
                    connection=c, quotes=quotes, projection_only=True)
            except ConcurrentRiskGateError:
                # DailyRisk is allowed to persist a fail-closed latch, its audit
                # event and transactional notification before this read-side
                # capacity API reports the blocking state to its caller. Without
                # this explicit commit, sqlite's context manager would roll back
                # the safety transition merely because the gate correctly raised.
                c.commit()
                raise
    return _capacity_locked(broker, currency, at, candidate_risk=candidate_risk,
                            connection=connection, quotes=quotes, projection_only=False)


def _spot_risk(broker, currency, at, connection):
    """Share a single ledger walk only within this unchanged transaction."""
    if not connection.in_transaction:
        return (realized_losing_fills_today(broker, currency, at, connection=connection),
                open_stop_risk(broker, currency, at, connection=connection))

    start = _day_start(at)
    changes = connection.total_changes

    def require_unchanged():
        if not connection.in_transaction or connection.total_changes != changes:
            raise ConcurrentRiskGateError("CONCURRENT_RISK_PROJECTION_CHANGED")

    # The preview commits safety transitions even when capacity raises.
    # Undo any unexpected reader writes without undoing the preceding latch.
    connection.execute("SAVEPOINT rc6_capacity_spot")
    try:
        opened, realized = spot_ledger.positions_at(connection, at)
        require_unchanged()
        held = tuple(dict(row) for row in opened)
        closed = tuple(dict(row) for row in realized)
        losses = _realized_losses(connection, currency, start, at, closed)
        require_unchanged()
        reserve = _open_reserve(broker, connection, currency, start, at, held)
        require_unchanged()
        return losses, reserve
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK TO rc6_capacity_spot")
        raise
    finally:
        if connection.in_transaction:
            connection.execute("RELEASE rc6_capacity_spot")


def _capacity_locked(broker, currency, at, *, candidate_risk, connection, quotes, projection_only):
    # A preview opens its own transaction *after* its as-of clock. It must
    # never grant a fill. Only the caller's final write lock can do that.
    c = connection
    currency = cash_currency(currency)
    at = aware_datetime(at)
    risk_row = broker.daily_risk.evaluate(
        at, connection=c, quotes=quotes, projection_only=projection_only)[currency]
    if risk_row.get("state") != "READY":
        reason = "DAILY_RISK_" + str(risk_row.get("state") or "UNKNOWN")
        if risk_row.get("state") == "CLOCK_ROLLBACK":
            reason += (f" input_at={risk_row.get('input_at')} "
                       f"latest_evaluated_at={risk_row.get('latest_evaluated_at')}")
        error = ConcurrentRiskGateError(reason)
        if risk_row.get("state") == "STALE_MARKS" and risk_row.get("stale_marks"):
            error.stale_evidence = dict(risk_row["stale_marks"], locked=not projection_only)
        raise error
    baseline = risk_row.get("baseline_equity")
    if baseline in (None, ""):
        raise ConcurrentRiskGateError("CONCURRENT_RISK_BASELINE_UNAVAILABLE")
    realized_loss, open_risk = _spot_risk(broker, currency, at, c)
    # A PAPER cash-parking subscription has no executable stop. DailyRisk
    # already verified the signed payment and includes net P&L in equity.
    # Daily opening-basis reserve (FCI_PRINCIPAL_OR_PRIOR_NAV_V1): capacity
    # reserves at least principal until payment, plus any gain already in
    # the immutable local-midnight equity baseline. Intraday gains do not
    # increase that reserve, and prior losses do not release principal.
    # After payment count only today's losing lots. This is risk capacity,
    # not a cash debit or a change to the treasury principal allocation.
    from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX, fund_redemption_prior_net
    start = _day_start(at)
    for key, entry, paid_at, payout in c.execute("""
            SELECT e.lifecycle_id,e.amount,p.occurred_at,p.amount FROM paper_family_lifecycle l
            JOIN paper_family_lifecycle_events e ON e.lifecycle_id=l.lifecycle_id
              AND e.to_state='SUBSCRIBE_REQUESTED'
            LEFT JOIN paper_family_lifecycle_events p ON p.lifecycle_id=l.lifecycle_id
              AND p.to_state='REDEEMED' AND rc6_instant_us(p.occurred_at)<=rc6_instant_us(?)
            WHERE l.family='FCI' AND l.currency=? AND l.lifecycle_id GLOB ?
              AND rc6_instant_us(e.occurred_at)<=rc6_instant_us(?)""",
            (at.isoformat(), currency, FCI_PARKING_PREFIX + "*", at.isoformat())):
        principal = -decimal_value(entry, "FCI compromiso")
        if principal <= ZERO:
            raise ConcurrentRiskGateError("FCI_PARKING_PRINCIPAL_INVALID")
        if paid_at is None or aware_datetime(paid_at) >= start:
            try:
                # The same lifecycle prefix used for the realized payment
                # loss also defines the value already in opening equity.
                prior_net = decimal_value(fund_redemption_prior_net(c, key, start), "FCI NAV inicial")
            except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
                raise ConcurrentRiskGateError("FCI_DAILY_OPENING_BASIS_UNVERIFIED") from exc
            if paid_at is None:
                open_risk += principal + max(ZERO, prior_net)
            else:
                realized_loss += max(ZERO, principal + prior_net - decimal_value(payout, "FCI pago", positive=True))
    from rc6_paper_family_lifecycle import future_positions, future_position_contract
    for position in future_positions(broker.store, currency, connection=c, as_of=at):
        if aware_datetime(position['opened_at']) > at:
            continue
        contract = future_position_contract(position)
        detail = json.loads(position['metadata_json'])
        if position['status'] == 'CLOSED':
            if _day_start(at) <= aware_datetime(position['closed_at']) <= at:
                realized_loss += max(ZERO, -decimal_value(detail['realized_pnl'], 'PnL FUTUROS'))
            continue
        qty = decimal_value(position['quantity'], 'cantidad futura', positive=True)
        entry = decimal_value(position['entry_price'], 'entrada futura', positive=True)
        cost = decimal_value(position['entry_cost'], 'costo entrada', nonnegative=True)
        stop = detail.get('stop_loss_price')
        if stop is None:
            open_risk += contract.notional(entry, qty) + cost
            continue
        stop_fill = contract.executable_fill(
            decimal_value(stop, 'stop futuro', positive=True) * (Decimal('1') - broker.slippage),
            side="SELL")
        modeled_exit_cost = broker._future_cost(stop_fill, qty, contract)
        reserved = full_trade_stop_risk(
            entry_price=entry, modeled_stop_fill=stop_fill, quantity=qty,
            cash_multiplier=contract.cash_multiplier, entry_cost=cost,
            modeled_exit_cost=modeled_exit_cost)
        current_loss = max(ZERO, -Decimal(position['variation_realized'])
                           - Decimal(position['unrealized_pnl'])) + cost + modeled_exit_cost
        open_risk += max(reserved, current_loss)
    return capacity(
        baseline_equity=baseline,
        soft_stop_pct=broker.daily_risk.soft_limit_pct,
        realized_loss_consumed=realized_loss,
        open_stop_risk=open_risk,
        candidate_stop_risk=candidate_risk,
    )


def snapshot_dict(snapshot) -> dict:
    return {key: str(value) if isinstance(value, Decimal) else value
            for key, value in asdict(snapshot).items()}


def assert_dynamic_gate_invariants() -> None:
    if realized_losing_fills_today.__doc__ is None:
        raise AssertionError("ledger-based realized-loss policy missing")
