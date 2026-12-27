"""Compare colocadora terms without assuming reinvestment or early liquidity."""
from decimal import Decimal, ROUND_CEILING
import os

from bs_instrument_contracts import aware_datetime, decimal_value
from bt_caucion_paper import CENT, TZ
from df_caucion_end_of_day_sweep_hf6 import plan_sweep


def compare_terms(candidates):
    """Require both more net cash per day and more per capital-day to lock longer.

    Each independently rounded interest/fee pair can move net by up to one
    cent. Prefer the earlier contract unless the advantage survives that
    uncertainty. No rolled-up interest or compounding is imputed.
    """
    rows = []
    best = None
    for days, rate, debit, net in sorted(candidates):
        if rows and rows[-1]["days"] == days:
            raise ValueError("CAUCION_REPO_BOOK_DUPLICATE_TERM")
        daily = net / days
        if best is None or ((net - CENT) / days > (best[2] + CENT) / best[0]
                            and (net - CENT) / days / debit > (best[2] + CENT) / best[0] / best[1]):
            best = (days, debit, net)
        rows.append(dict(days=days, rate_pct=str(rate), debit=str(debit), net=str(net),
                         net_per_day=str(daily), net_per_capital_day=str(daily / debit),
                         entry_authority=False))
    for item in rows:
        item["preferred"] = item["days"] == best[0]
    return rows


def reference_deadline(start):
    """Bounded by the same three BYMA settlement sessions read by IOL REST."""
    from datetime import datetime
    from di_caucion_cash_sweep_runtime_hf6 import paper_schedule
    from rc6_cauciones_contract import COLOCADORA_OPEN, COLOCADORA_CLOSE

    cutoff = None
    cursor = datetime.combine(start, COLOCADORA_OPEN, TZ)
    for _ in range(3):
        schedule = paper_schedule(cursor)
        if not schedule:
            break
        cursor = schedule["liquidity_deadline"].astimezone(TZ)
        cutoff = datetime.combine(cursor.date(), COLOCADORA_CLOSE, TZ)
    return cutoff


def native_review(offers, *, at, schedule, snapshot, cash, participation, max_age):
    """Return a per-contract plan from authenticated ARS books.

    The ordinary sweep deadline still governs short idle cash. Only a
    surplus above obligations through contractual maturity AND a full
    operating allocation may be locked beyond the next close. No estimate
    of receivables, pending fund redemptions or reinvestment is added.
    """
    from di_caucion_cash_sweep_runtime_hf6 import required_reserve
    from porota_mode_manager import PAPER_DEFAULTS
    from rc6_caucion_repo_book import NATIVE_FILL_POLICY

    if not offers or any(o.paper_fill_policy != NATIVE_FILL_POLICY for o in offers):
        return None, []
    # Source validation already excludes conflicting tenors. Never
    # collapse two distinct books into one plan if a caller bypasses it.
    if len({o.interest_days for o in offers}) != len(offers):
        raise ValueError("CAUCION_REPO_BOOK_DUPLICATE_TERM")
    first = aware_datetime(schedule["liquidity_deadline"])
    if not any(first < aware_datetime(o.maturity_at) for o in offers):
        return None, []
    end = reference_deadline(at.astimezone(TZ).date())
    if not end or aware_datetime(snapshot.observed_at) != at:
        return None, []
    try:
        capital, fraction = (decimal_value(os.getenv(key, PAPER_DEFAULTS[key]), key, positive=True)
                             for key in ("PAPER_INITIAL_CAPITAL_ARS", "PAPER_MAX_TOTAL_EXPOSURE_PCT"))
        if fraction > 1:
            return None, []
        working = (capital * fraction).quantize(CENT, rounding=ROUND_CEILING)
    except (ValueError, ArithmeticError):
        return None, []

    plans = {}
    terms, holds = [], []
    for offer in offers:
        maturity = aware_datetime(offer.maturity_at)
        if maturity > end:
            holds.append(dict(days=offer.interest_days, maturity_at=offer.maturity_at,
                              preferred=False, entry_authority=False, reason="OUTSIDE_IOL_REFERENCE_SCOPE"))
            continue
        extended = maturity > first
        deadline = maturity if extended else first
        reserve = required_reserve(snapshot, currency="ARS", liquidity_deadline=deadline)
        origin = schedule["schedule_source"]
        if extended:
            reserve = (reserve + working).quantize(CENT, rounding=ROUND_CEILING)
            origin = "POROTA_PAPER_CAUCION_SURPLUS:v1;LIQUIDITY_DEADLINE=PROVIDER_DATE_MODELED_CLOSE"
        plan = plan_sweep(offers=[offer], currency="ARS", as_of=at, available_cash=cash,
                          required_reserve=reserve, sweep_start_at=schedule["sweep_start_at"],
                          order_cutoff_at=schedule["order_cutoff_at"], liquidity_deadline=deadline,
                          schedule_source=origin, participation=participation, max_quote_age_seconds=max_age)
        if plan.state != "PAPER_CANDIDATE":
            holds.append(dict(days=offer.interest_days, maturity_at=offer.maturity_at, reason=plan.reason,
                              preferred=False, entry_authority=False, required_reserve=str(reserve),
                              operating_floor=str(working if extended else Decimal(0))))
        else:
            terms.append((offer.interest_days, offer.annual_rate_fraction * 100, plan.cash_debit, plan.net_profit))
            plans[offer.interest_days] = plan
    rows = compare_terms(terms)
    for row in rows:
        plan = plans[row["days"]]
        row.update(maturity_at=plan.maturity_at, required_reserve=str(plan.required_reserve),
                   operating_floor=str(working if aware_datetime(plan.maturity_at) > first else Decimal(0)))
    return next((plans[row["days"]] for row in rows if row["preferred"]), None), rows + holds
