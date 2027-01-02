"""Pure numeric projection for read-only RC6 snapshot/review JSON."""
from decimal import Decimal, InvalidOperation
from math import isfinite


def finite_report_number(value):
    # A bool is neither an amount nor a percentage. Preserve the distinction
    # between a measured zero and an unrepresentable nonzero amount.
    if type(value) not in (int, float, str):
        return None
    try:
        exact = Decimal(str(value))
        if not exact.is_finite():
            return None
        projected = float(exact)
        if not isfinite(projected) or (projected == 0 and exact != 0):
            return None
        return projected
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return None


def nonnegative_report_count(value):
    return value if type(value) is int and value >= 0 else None
