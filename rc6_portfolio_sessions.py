"""Retrospective dispersion of CLOSED PAPER spot cohorts, by entry session.

Each observed entry date contributes one ratio of sums, not one vote per
trade.  The denominator follows be_paper_engine's original entry notional.
Gaps are not flat trading days.  This excludes open positions, may have
overlapping holding periods and is not a marked-to-market portfolio series.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from math import floor, fsum, isfinite, sqrt
from random import Random
from zoneinfo import ZoneInfo

from bs_instrument_contracts import CASH_CURRENCIES

_ZONE = ZoneInfo("America/Argentina/Buenos_Aires")
_REQUIRED = {"paper_id", "source", "status", "symbol", "strategy_version", "asset_class", "currency",
             "quantity", "entry_price", "entry_cost", "exit_cost", "gross_pnl", "net_pnl", "opened_at", "closed_at"}
_REPS = 2000
_SEED = 20261212
_ZERO = Decimal(0)


def _number(value):
    x = Decimal(str(value))
    if not x.is_finite():
        raise ValueError("invalid ledger amount")
    return x


def _clock(value):
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("timestamp without offset")
    return stamp.astimezone(timezone.utc)


def _ratio(net, principal):
    pct = float(100 * net / principal)
    if not isfinite(pct):
        raise ValueError("invalid ratio")
    return pct


def _hac(values, mean):
    """Newey-West SE for the mean, Bartlett weights, gamma_k divided by n."""
    n = len(values)
    lag = min(n - 1, floor(4 * (n / 100) ** (2 / 9)))
    delta = [x - mean for x in values]
    ss = fsum(d * d for d in delta)
    for k in range(1, lag + 1):
        ss += 2 * (1 - k / (lag + 1)) * fsum(delta[i] * delta[i - k] for i in range(k, n))
    if not isfinite(ss):
        raise ValueError("nonfinite HAC")
    return lag, sqrt(max(0.0, ss)) / n


def _bands(values):
    """Circular blocks of consecutive observed sessions, truncated to exactly n.

    Percentiles of bootstrap means describe how the observed sample varies
    under this block choice. No claim of confidence coverage or stationarity.
    """
    n = len(values)
    block = round(n ** (1/3))
    whole, tail = divmod(n, block)
    circular = values + values[:block]
    sums = [fsum(circular[i:i+block]) for i in range(n)]
    tails = [fsum(circular[i:i+tail]) for i in range(n)] if tail else None
    rng = Random(_SEED)
    means = []
    for _ in range(_REPS):
        total = fsum(sums[rng.randrange(n)] for _ in range(whole))
        if tail:
            total += tails[rng.randrange(n)]
        means.append(total / n)
    means.sort()

    def percentile(p):
        i, fraction = divmod((_REPS - 1) * p, 1)
        j = int(i)
        return means[j] + fraction * (means[j+1] - means[j])
    return block, percentile(.025), percentile(.975)


def _exclusions(row, axis, results):
    if results:
        low, high = min(results), max(results)
        row.update({f"without_{axis}_min_pct": low[0], f"without_{axis}_min": low[1],
                    f"without_{axis}_max_pct": high[0], f"without_{axis}_max": high[1]})


def _describe(rows, duplicate_ids):
    # Each bucket stores [original invested notional, terminal net P&L].
    daily = defaultdict(lambda: [_ZERO, _ZERO])
    by_symbol = defaultdict(lambda: defaultdict(lambda: [_ZERO, _ZERO]))
    for r in rows:
        opened, closed = _clock(r["opened_at"]), _clock(r["closed_at"])
        if (not r["paper_id"] or r["paper_id"] in duplicate_ids or not str(r["symbol"] or "").strip()
                or not str(r["strategy_version"] or "").strip() or r["currency"] not in CASH_CURRENCIES
                or opened > closed):
            raise ValueError("unverified identity or chronology")
        price, size, factor, cost, fee, gross, net = map(_number, (
            r["entry_price"], r["quantity"], r["factor"], r["entry_cost"], r["exit_cost"], r["gross_pnl"], r["net_pnl"]))
        if min(price, size, factor) <= 0 or min(cost, fee) < 0 or gross - cost - fee != net:
            raise ValueError("inconsistent PAPER ledger")
        day = opened.astimezone(_ZONE).date().isoformat()
        for bucket in (daily[day], by_symbol[r["symbol"]][day]):
            bucket[0] += price * size * factor
            bucket[1] += net

    dates = sorted(daily)
    n = len(dates)
    values = [_ratio(daily[day][1], daily[day][0]) for day in dates]
    total = fsum(values)
    mean = total / n
    result = dict(days=n, symbols=len(by_symbol), first_day=dates[0], last_day=dates[-1],
                  mean_daily_net_return_pct=mean, problem="",
                  warning=f"{n} ruedas observadas. Con pocas ruedas la dispersión es imprecisa. "
                          "Sólo cierres, con posibles tenencias superpuestas.")
    weights = {day: pair[0] for day, pair in daily.items()}
    total_notional = sum(weights.values(), _ZERO)
    symbol_weights = {symbol: sum((p[0] for p in buckets.values()), _ZERO)
                      for symbol, buckets in by_symbol.items()}
    for name, amounts in (("day", weights), ("symbol", symbol_weights)):
        top = min(amounts, key=lambda k: (-amounts[k], k))
        result["top_" + name] = top
        result["top_" + name + "_share_pct"] = _ratio(amounts[top], total_notional)
    if n > 1:
        lag, error = _hac(values, mean)
        length, low, high = _bands(values)
        later = n // 2
        result.update(hac_se_pct=error, hac_lags=lag, block_days=length,
                      block_low_pct=low, block_high_pct=high, block_replicates=_REPS, block_seed=_SEED,
                      later_days=later, later_from=dates[-later],
                      later_mean_pct=fsum(values[-later:]) / later)
        _exclusions(result, "day", [((total - v) / (n - 1), day) for day, v in zip(dates, values)])
    else:
        result["warning"] = "Una sola rueda. Sin estimación temporal de incertidumbre."
    # Removing a symbol changes the weight on every affected date. Drop a
    # date only if no operation remains. Cost scales with symbol-day pairs.
    per_day = dict(zip(dates, values))
    omitted = []
    for symbol, buckets in by_symbol.items():
        changes = []
        remaining = n
        for day, (principal, pnl) in buckets.items():
            base, net = daily[day]
            changes.append(-per_day[day])
            if base == principal:
                remaining -= 1
            else:
                changes.append(_ratio(net - pnl, base - principal))
        if remaining:
            omitted.append((fsum([total, *changes]) / remaining, symbol))
    _exclusions(result, "symbol", omitted)
    return result


def session_diagnostics(store):
    """One read from the dashboard's SQLite snapshot, as of store.now, no pooling."""
    cols = store.columns("paper_positions")
    if not _REQUIRED <= cols:
        return [], "Faltan columnas para conciliar los cierres PAPER por rueda."
    try:
        cutoff = _clock(store.now).isoformat(timespec="microseconds")
    except (AttributeError, ValueError, OverflowError):
        return [], "Falta un corte con zona horaria para los cierres PAPER."
    # The original spot ledger defaults to one only when the contract field
    # is absent. Never substitute one for malformed JSON or an explicit null.
    factor = "'1'"
    if "features_json" in cols:
        factor = """CASE WHEN features_json IS NULL OR features_json='' THEN '1'
            WHEN NOT json_valid(features_json) THEN NULL
            WHEN json_type(features_json)!='object' THEN NULL
            WHEN json_type(features_json,'$.contract_cash_multiplier') IS NULL THEN '1'
            WHEN json_type(features_json,'$.contract_cash_multiplier') IN ('real','integer','text')
            THEN json_extract(features_json,'$.contract_cash_multiplier') END"""
    previous_errors = len(store.errors)
    records = store.query(f"""
        SELECT paper_id, strategy_version, asset_class, currency, symbol, quantity, entry_price,
               entry_cost, exit_cost, gross_pnl, net_pnl, opened_at, closed_at, {factor} AS factor
        FROM paper_positions
        WHERE source='PRODUCTION_PAPER' AND status='CLOSED'
          AND asset_class IN ('ACCIONES','CEDEARS','ETFS')
          AND (utc_clock(closed_at) <= ? OR utc_clock(closed_at) IS NULL)
        ORDER BY strategy_version, asset_class, currency, paper_id""", (cutoff,))
    if len(store.errors) != previous_errors:
        return [], "Error de lectura de los cierres PAPER por rueda."
    groups = defaultdict(list)
    for r in records:
        groups[r["strategy_version"], r["asset_class"], r["currency"]].append(r)
    duplicates = {key for key, count in Counter(r["paper_id"] for r in records).items() if count > 1}
    output = []
    for (version, family, currency), items in groups.items():
        row = dict(strategy_version=version, asset_class=family, currency=currency, trades=len(items),
                   days=None, symbols=None, first_day=None, last_day=None, mean_daily_net_return_pct=None,
                   top_symbol=None, top_symbol_share_pct=None, top_day=None, top_day_share_pct=None,
                   hac_se_pct=None, hac_lags=None, block_days=None, block_low_pct=None, block_high_pct=None,
                   block_replicates=None, block_seed=None, without_day_min=None, without_day_max=None,
                   without_symbol_min=None, without_symbol_max=None, without_day_min_pct=None,
                   without_day_max_pct=None, without_symbol_min_pct=None, without_symbol_max_pct=None,
                   later_from=None, later_days=None, later_mean_pct=None, as_of=cutoff,
                   basis="HISTORICAL_CLOSED_PAPER_ENTRY_SESSIONS", entry_authority=False,
                   warning="", problem="")
        try:
            row.update(_describe(items, duplicates))
        except (ValueError, ArithmeticError, TypeError):
            row["problem"] = "Verificar identidad, reloj, importe de entrada y conciliación del neto."
        output.append(row)
    output.sort(key=lambda r: r["last_day"] or "", reverse=True)
    return output, ""
