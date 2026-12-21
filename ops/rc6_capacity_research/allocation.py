"""Independent, synthetic-only RC6 capacity pricing experiment. No IO/order path."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, Inexact, Rounded, localcontext
from math import isfinite, lcm
from typing import Mapping, Sequence

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

D = Decimal
# IEEE-754 exact-integer interchange boundary, not a business/market limit.
EXACT_FLOAT_INTEGER = 2**53 - 1
Key = tuple[str, str, str, str, str]  # (symbol, asset_class, market, currency, settlement)
ExposureKey = tuple[str, str]  # (asset_class, currency)


@dataclass(frozen=True)
class Candidate:
    key: Key
    sequence: int  # unique causal sequence within the already-known decision snapshot
    lot_size: int
    min_lots: int
    max_lots: int
    trade_cash: Decimal  # per lot in the key's currency
    fees: Decimal
    margin_reserve: Decimal
    risk: Decimal  # per lot, common explicitly supplied normalized risk units
    exposure: Decimal  # per lot in the key's currency
    net_score: Decimal  # per lot in common hypothetical score units; NOT forecast P&L

    @property
    def cash(self) -> Decimal:
        return self.trade_cash + self.fees + self.margin_reserve


@dataclass(frozen=True)
class Limit:
    capacity: Decimal
    committed: Decimal

    @property
    def available(self) -> Decimal:
        return self.capacity - self.committed


@dataclass(frozen=True)
class Budget:
    cash: Mapping[str, Limit]
    exposure: Mapping[ExposureKey, Limit]
    risk: Limit
    slot_capacity: int
    committed_slots: int


@dataclass(frozen=True)
class Result:
    status: str
    allocation: Mapping[Key, int]
    score: Decimal | None
    reason: str = ""


class InvalidInput(ValueError):
    pass


class ExistingBreach(ValueError):
    pass


def _decimal(value: Decimal, name: str, *, nonnegative: bool = True) -> None:
    if not isinstance(value, D) or not value.is_finite() or (nonnegative and value < 0):
        raise InvalidInput(name)


def _int(value: int, name: str, *, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum or value > EXACT_FLOAT_INTEGER:
        raise InvalidInput(name)


def _limit(value: Limit, name: str) -> None:
    if not isinstance(value, Limit):
        raise InvalidInput(name)
    _decimal(value.capacity, name)
    _decimal(value.committed, name)
    if value.committed > value.capacity:
        raise ExistingBreach(name)


def _prepare(candidates: Sequence[Candidate], budget: Budget) -> list[Candidate]:
    if not isinstance(budget, Budget) or not isinstance(budget.cash, Mapping) or not isinstance(budget.exposure, Mapping):
        raise InvalidInput("budget")
    _int(budget.slot_capacity, "slot capacity")
    _int(budget.committed_slots, "committed slots")
    if budget.committed_slots > budget.slot_capacity:
        raise ExistingBreach("existing slots")
    _limit(budget.risk, "risk")
    for group, limits in (("cash", budget.cash), ("exposure", budget.exposure)):
        for key, bound in limits.items():
            _limit(bound, f"{group}:{key}")
    seen_keys, seen_sequences = set(), set()
    for c in candidates:
        if not isinstance(c, Candidate) or not isinstance(c.key, tuple) or len(c.key) != 5:
            raise InvalidInput("5-key")
        if any(not isinstance(s, str) or not s or s != s.strip() for s in c.key):
            raise InvalidInput("5-key")
        _int(c.sequence, "causal sequence")
        if c.key in seen_keys or c.sequence in seen_sequences:
            raise InvalidInput("ambiguous duplicate key or sequence")
        seen_keys.add(c.key)
        seen_sequences.add(c.sequence)
        _int(c.lot_size, "lot size", minimum=1)
        _int(c.min_lots, "minimum lots", minimum=1)
        _int(c.max_lots, "maximum lots", minimum=c.min_lots)
        for name in ("trade_cash", "fees", "margin_reserve", "risk", "exposure", "net_score"):
            _decimal(getattr(c, name), name, nonnegative=name != "net_score")
        _, family, _, currency, _ = c.key
        if currency not in budget.cash or (family, currency) not in budget.exposure:
            raise InvalidInput("missing currency or exposure limit")
    return sorted(candidates, key=lambda c: c.sequence)


def _rows(cs: list[Candidate], budget: Budget):
    """Exact Decimal resource rows, using explicit residual balances only."""
    for curr, limit in sorted(budget.cash.items()):
        yield f"cash:{curr}", [c.cash if c.key[3] == curr else D(0) for c in cs], limit.available
    for group, limit in sorted(budget.exposure.items()):
        yield f"exposure:{group}", [c.exposure if (c.key[1], c.key[3]) == group else D(0) for c in cs], limit.available
    yield "risk", [c.risk for c in cs], budget.risk.available


def _validate(cs: list[Candidate], budget: Budget, choices: Sequence[int]) -> Decimal:
    """Recompute every inequality in Decimal, with no tolerance and no rounding."""
    if len(choices) != len(cs):
        raise InvalidInput("solution shape")
    for c, x in zip(cs, choices):
        if type(x) is not int or (x != 0 and (not c.min_lots <= x <= c.max_lots or c.net_score <= 0)):
            raise InvalidInput("solution lots")
    if sum(x > 0 for x in choices) > budget.slot_capacity - budget.committed_slots:
        raise InvalidInput("solution exceeds technical slots")
    for name, row, bound in _rows(cs, budget):
        if sum((v * x for v, x in zip(row, choices)), D(0)) > bound:
            raise InvalidInput(f"solution exceeds {name}")
    return sum((c.net_score * x for c, x in zip(cs, choices)), D(0))


def _result(cs: list[Candidate], budget: Budget, choices: list[int]) -> Result:
    try:
        score = _validate(cs, budget, choices)
    except InvalidInput as e:
        return Result("REJECTED_EXACT", {}, None, str(e))
    return Result("FEASIBLE", {c.key: x for c, x in zip(cs, choices) if x}, score)


def _numeric_row(values: list[Decimal], bound: Decimal, max_terms: list[int]) -> tuple[list[int], int]:
    """Preserve decimal row exactly as scaled integers for float-based HiGHS.

    Reject if the integer representation or maximum activity cannot be exactly
    represented in float. This is a numeric encoding guard, never budget slack.
    """
    ratios = [v.as_integer_ratio() for v in [*values, bound]]
    scale = lcm(*(denominator for _, denominator in ratios))
    integers = [numerator * (scale // denominator) for numerator, denominator in ratios]
    coeff, rhs = integers[:-1], integers[-1]
    if abs(rhs) > EXACT_FLOAT_INTEGER or sum(abs(a)*m for a,m in zip(coeff,max_terms)) > EXACT_FLOAT_INTEGER:
        raise InvalidInput("unsafe numeric encoding")
    return coeff, rhs


def _protected(run):
    # Trap precision loss even for exotic inputs; 80-digit arithmetic supports
    # the exact-integer encoding boundary with ample space. No silent rounding.
    try:
        with localcontext() as ctx:
            ctx.prec = 80
            ctx.traps[Inexact] = True
            ctx.traps[Rounded] = True
            return run()
    except ExistingBreach as e:
        return Result("INFEASIBLE", {}, None, str(e))
    except (InvalidInput, ArithmeticError, TypeError, AttributeError) as e:
        return Result("REJECTED_INPUT", {}, None, str(e))


def first_come(candidates: Sequence[Candidate], budget: Budget) -> Result:
    """Chronological, greedy baseline on the same contemporaneous constraints."""
    def run():
        cs = _prepare(candidates, budget)
        xs = [0] * len(cs)
        rows = list(_rows(cs, budget))
        for i, c in enumerate(cs):
            if c.net_score <= 0 or sum(x > 0 for x in xs) >= budget.slot_capacity - budget.committed_slots:
                continue
            upper = c.max_lots
            for _, coeff, bound in rows:
                residual = bound - sum((a*x for a,x in zip(coeff,xs)), D(0))
                if coeff[i] > 0:
                    upper = min(upper, int(residual // coeff[i]))
            if upper >= c.min_lots:
                xs[i] = upper
        return _result(cs, budget, xs)
    return _protected(run)


def optimized(candidates: Sequence[Candidate], budget: Budget, *, time_limit_seconds: float, solver=milp) -> Result:
    """Batch MILP. Never consumes a partial incumbent or rounds decision variables."""
    def run():
        cs = _prepare(candidates, budget)
        if isinstance(time_limit_seconds, bool) or not isfinite(time_limit_seconds) or time_limit_seconds <= 0:
            raise InvalidInput("time limit")
        if not cs:
            return Result("OPTIMAL", {}, D(0))
        n = len(cs)
        maxima = [c.max_lots if c.net_score > 0 else 0 for c in cs]
        A, upper = [], []
        for _, decimal_coeff, bound in _rows(cs, budget):
            coeff, rhs = _numeric_row(decimal_coeff, bound, maxima)
            A.append(coeff + [0]*n)
            upper.append(rhs)
        # y_i binary iff position opened; x_i integer lots. Both bounds mandatory.
        for i, c in enumerate(cs):
            row = [0]*(2*n)
            row[i], row[n+i] = 1, -c.max_lots
            A.append(row); upper.append(0)
            row = [0]*(2*n)
            row[i], row[n+i] = -1, c.min_lots
            A.append(row); upper.append(0)
        A.append([0]*n + [1]*n)
        upper.append(budget.slot_capacity - budget.committed_slots)
        obj, _ = _numeric_row([-c.net_score for c in cs], D(0), maxima)
        try:
            fit = solver(c=np.array(obj + [0]*n, dtype=float), integrality=np.ones(2*n),
                         bounds=Bounds(np.zeros(2*n), np.array(maxima + [1]*n, dtype=float)),
                         constraints=LinearConstraint(np.array(A, dtype=float), -np.inf, np.array(upper, dtype=float)),
                         options={"time_limit": time_limit_seconds, "mip_rel_gap": 0.0})
        except Exception as e:
            return Result("SOLVER_ERROR", {}, None, type(e).__name__)
        status = getattr(fit, "status", None)
        if status == 1:
            return Result("TIMEOUT_OR_LIMIT", {}, None, "discarded incumbent")
        if status == 2:
            return Result("INFEASIBLE", {}, None)
        if status != 0 or not getattr(fit, "success", False):
            return Result("SOLVER_ERROR", {}, None, str(status))
        variables = getattr(fit, "x", None)
        if variables is None or len(variables) != 2*n:
            return Result("REJECTED_EXACT", {}, None, "invalid solution shape")
        if any(not isfinite(z) or not float(z).is_integer() for z in variables):
            return Result("REJECTED_EXACT", {}, None, "non-exact integer solution")
        xs = [int(z) for z in variables[:n]]
        ys = [int(z) for z in variables[n:]]
        if any(y not in (0,1) or y != int(x > 0) for x,y in zip(xs,ys)):
            return Result("REJECTED_EXACT", {}, None, "invalid solution activation")
        out = _result(cs, budget, xs)
        if out.status != "FEASIBLE":
            return out
        return Result("OPTIMAL", out.allocation, out.score)
    return _protected(run)


def usage(candidates: Sequence[Candidate], budget: Budget, result: Result) -> dict[str, Decimal | int]:
    """Independent reporting of new usage + committed, not actual broker data."""
    cs = _prepare(candidates, budget)
    xs = [result.allocation.get(c.key, 0) for c in cs]
    _validate(cs, budget, xs)
    used = {name: sum((a*x for a,x in zip(row,xs)), D(0)) for name,row,_ in _rows(cs,budget)}
    used["new_slots"] = sum(x > 0 for x in xs)
    return used
