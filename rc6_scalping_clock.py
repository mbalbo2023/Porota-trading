"""SHADOW clock windows based on the same incremental IOL TS evidence as PAPER."""
from datetime import timedelta, timezone
from decimal import Decimal

from bs_instrument_contracts import aware_datetime, decimal_value
from rc6_signal_contracts import SCALPING_TEMPORAL_CONTRACT

# Derive the observation grid from the existing strategy, with no additional
# price, volume, spread or entry threshold.
COUNT = SCALPING_TEMPORAL_CONTRACT["minimum_samples"]
SECONDS = SCALPING_TEMPORAL_CONTRACT["minimum_observed_span_seconds"] // (COUNT - 1)


def closed_minutes(window, at, *, comparison=None):
    """Compare observed minute endpoints on (start, end] without forward-filling.

    TS increments which straddle a grid line cannot be attributed to either
    minute. Keep their count and partial-volume status instead of interpolating.
    """
    snapshot = {"schema": "rc6.scalping-minute-shadow.v1", "entry_authority": False,
                "source": "SAMPLED_IOL_TS", "bar_seconds": SECONDS, "required": COUNT}
    try:
        cut = aware_datetime(at).astimezone(timezone.utc)
        end = cut.replace(second=0, microsecond=0)
        start = end - timedelta(seconds=SECONDS * COUNT)
        closes = {}
        totals = {}
        endpoints = {}
        crossing = set()
        previous = None
        for point in window.get("points", ()):
            clock = aware_datetime(point["event_at"])
            if clock <= start or clock > end:
                continue
            begin = aware_datetime(point["interval_start"])
            received = aware_datetime(point["first_received_at"])
            verified = aware_datetime(point["last_verified_at"])
            if (not begin < clock <= received <= verified <= cut or
                    previous is not None and begin != previous or
                    (clock - begin).total_seconds() > SCALPING_TEMPORAL_CONTRACT["maximum_gap_seconds"]):
                return {**snapshot, "state": "INTERVAL_CLOCK_UNVERIFIED"}
            previous = clock
            bucket = (clock - start - timedelta(microseconds=1)) // timedelta(seconds=SECONDS)
            closes[bucket] = decimal_value(point["price"], "price", positive=True)
            endpoints[bucket] = clock.astimezone(timezone.utc).isoformat()
            amount = decimal_value(point["volume"], "volume", nonnegative=True)
            if begin < start + timedelta(seconds=bucket * SECONDS):
                crossing.add(bucket)
                if bucket:
                    crossing.add(bucket - 1)
            else:
                totals[bucket] = totals.get(bucket, Decimal(0)) + amount
        result = {**snapshot, "state": "OBSERVED" if len(closes) == COUNT else "INCOMPLETE",
                  "as_of": cut.isoformat(), "closed_through": end.isoformat(), "observed": len(closes),
                  "missing": [i for i in range(COUNT) if i not in closes],
                  "bars": [{"index": i, "event_at": endpoints[i], "close": str(closes[i]),
                            "observed_nominals": str(totals[i]) if i in totals else None}
                           for i in sorted(closes)],
                  "volume_scope": "NON_CROSSING_INTERVALS_ONLY", "cross_boundary_minutes": sorted(crossing),
                  "nominals_in_observed_intervals": str(sum(totals.values(), Decimal(0)))}
        if len(closes) == COUNT:
            prices = list(closes.values())
            span = max(prices) / min(prices) - 1
            result.update(close_range_fraction=str(span),
                          close_return_fraction=str(prices[-1] / prices[0] - 1),
                          momentum=str((sum(prices[-3:]) / 3) / (sum(prices) / COUNT) - 1))
            if (comparison and comparison.get("state") == "SHADOW_COMPARISON"
                    and comparison.get("entry_authority") is False
                    and aware_datetime(comparison["observed_at"]) == cut):
                # Range sensitivity at the current book only, never a fill.
                for variant in ("full", "intraday"):
                    hurdle = decimal_value(comparison[variant + "_required_move_fraction"], "cost", nonnegative=True)
                    result[variant + "_range_above_cost"] = span > hurdle
        return result
    except (KeyError, ValueError, AttributeError, ArithmeticError, TypeError, OverflowError):
        return {**snapshot, "state": "INTERVAL_EVIDENCE_INVALID"}
