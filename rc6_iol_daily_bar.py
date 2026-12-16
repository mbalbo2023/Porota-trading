"""Native daily-bar clocks and bounded diagnostics, without market authority."""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import re

from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import TZ, byma_eod_publication_floor


DIAGNOSTIC_SCHEMA = "rc6.iol.daily-normalization-diagnostic.v1"
FUND_DIAGNOSTIC_SCHEMA = "rc6.iol.daily-normalization-diagnostic.v2"
_FUND_REJECTIONS = ("FCI_DAILY_NAV_PROVENANCE_INVALID", "FCI_DAILY_NAV_CONFLICTING_SAME_DATE")
DAILY_BAR_POLICY_VERSION = "rc6.iol.daily-bar-clock.v3"
MAX_DAILY_SOURCE_ROWS = 366
ROOT_FIELDS = ("symbol", "market", "currency", "total_bars", "bars")
BAR_FIELDS = ("symbol", "market", "currency", "timestamp", "datetime", "time", "date",
              "open", "high", "low", "close", "volume")
KINDS = frozenset({"NULL", "BOOLEAN", "INTEGER", "FLOAT", "STRING", "OBJECT", "ARRAY", "OTHER", "ABSENT"})
REASON = re.compile(r"(?:FCI_|IOL_)[A-Z0-9_]{1,96}\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")


def _epoch(value):
    if type(value) not in (int, float):
        raise ValueError("IOL_DAILY_BAR_EPOCH_UNVERIFIED")
    try:
        if not math.isfinite(value):
            raise ValueError("IOL_DAILY_BAR_EPOCH_UNVERIFIED")
        return datetime.fromtimestamp(value, timezone.utc)
    except (ValueError, OSError, OverflowError):
        raise ValueError("IOL_DAILY_BAR_EPOCH_UNVERIFIED") from None


def session_zone(market):
    if market in ("NYSE", "NASDAQ"):
        from am_us_equity_calendar_rc6 import NY_TZ
        return NY_TZ
    if market == "BCBA":
        return TZ
    raise ValueError("IOL_DAILY_BAR_VENUE_UNVERIFIED")


def daily_bar_clock(row, *, zone=TZ):
    """Accept the legacy aware pair or IOL's native date/Unix-time pair.

    The latter is observed in the connected provider's daily history response.
    An explicitly supplied alias must agree; no timezone is guessed, and no
    timestamp, trading date or subsecond tolerance is synthesized.
    """
    if not isinstance(row, dict):
        raise ValueError("IOL_DAILY_BAR_CLOCK_PROFILE_UNVERIFIED")
    legacy = "timestamp" in row and "datetime" in row
    native = "time" in row and "date" in row
    if not (legacy or native):
        raise ValueError("IOL_DAILY_BAR_CLOCK_PROFILE_UNVERIFIED")
    epochs = [_epoch(row[key]) for key in ("timestamp", "time") if key in row]
    if ("timestamp" in row and "time" in row and row["timestamp"] != row["time"]
            or any(value != epochs[0] for value in epochs[1:])):
        raise ValueError("IOL_DAILY_BAR_EPOCH_ALIAS_MISMATCH")
    stamp = epochs[0]
    if "datetime" in row:
        try:
            declared = aware_datetime(row["datetime"])
        except (TypeError, ValueError, AttributeError):
            raise ValueError("IOL_DAILY_BAR_DATETIME_UNVERIFIED") from None
        if declared != stamp:
            raise ValueError("IOL_DAILY_BAR_DATETIME_EPOCH_MISMATCH")
    if "date" in row:
        raw = row["date"]
        try:
            day = date.fromisoformat(raw)
        except (TypeError, ValueError):
            raise ValueError("IOL_DAILY_BAR_DATE_UNVERIFIED") from None
        if type(raw) is not str or raw != day.isoformat() or day != stamp.astimezone(zone).date():
            raise ValueError("IOL_DAILY_BAR_DATE_EPOCH_MISMATCH")
    return stamp


def bar_interval(row):
    intervals = set()
    for key in ("interval", "granularity", "resolution", "timeframe"):
        if key not in row:
            continue
        text = str(row[key]).strip().lower()
        if text in ("d", "1d", "day", "daily"):
            intervals.add("DAILY")
        elif re.fullmatch(r"[1-9][0-9]*(?:s|m|h|sec|min)|intraday|minute|hour", text):
            intervals.add("INTRADAY")
        else:
            raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
    if len(intervals) > 1:
        raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
    return next(iter(intervals), None)


def daily_rows_in_window(rows, start, end, received_at, *, zone=TZ):
    """Validate every source clock, then select the requested exchange dates.

    A provider's envelope count is not the number of distinct requested days.
    Identity must be checked by the caller for all rows before this selection.
    No row is re-dated and a future or malformed clock still rejects the read.
    """
    at = aware_datetime(received_at)
    if (not isinstance(rows, list) or len(rows) > MAX_DAILY_SOURCE_ROWS
            or type(start) is not date or type(end) is not date or not start <= end):
        raise ValueError("IOL_DAILY_BAR_ROW_OR_WINDOW_BUDGET")
    selected, outside = [], {}
    for row in rows:
        stamp = daily_bar_clock(row, zone=zone)
        if stamp > at:
            raise ValueError("IOL_DAILY_BAR_FUTURE_SOURCE_CLOCK")
        day = stamp.astimezone(zone).date()
        if start <= day <= end:
            selected.append((day.isoformat(), stamp, row))
        else:
            key = day.isoformat()
            outside[key] = outside.get(key, 0) + 1
    dates = {day for day, _, _ in selected}
    summary = {"schema": "rc6.iol.daily-window-selection.v1", "policy": DAILY_BAR_POLICY_VERSION,
        "requested_from": start.isoformat(), "requested_to": end.isoformat(), "raw_rows": len(rows),
        "in_window_rows": len(selected), "outside_window_rows": len(rows)-len(selected),
        "unique_selected_dates": len(dates), "equivalent_rows_coalesced": len(selected)-len(dates),
        "outside_dates": dict(sorted(outside.items())),
        "representative_clock_policy": "EARLIEST_SOURCE_CLOCK_OF_IDENTICAL_DAILY_VALUES"}
    return selected, summary


def valid_daily_selection(value, *, start, end, selected_dates, provisional_rows=0):
    if type(provisional_rows) is not int or not 0 <= provisional_rows < MAX_DAILY_SOURCE_ROWS:
        return False
    if not isinstance(value, dict) or set(value) != {"schema", "policy", "requested_from", "requested_to",
            "raw_rows", "in_window_rows", "outside_window_rows", "unique_selected_dates", "equivalent_rows_coalesced",
            "outside_dates", "representative_clock_policy"}:
        return False
    if (value["schema"] != "rc6.iol.daily-window-selection.v1" or value["policy"] != DAILY_BAR_POLICY_VERSION
            or value["requested_from"] != start or value["requested_to"] != end
            or value["representative_clock_policy"] != "EARLIEST_SOURCE_CLOCK_OF_IDENTICAL_DAILY_VALUES"):
        return False
    keys = ("raw_rows", "in_window_rows", "outside_window_rows", "unique_selected_dates", "equivalent_rows_coalesced")
    if any(type(value[k]) is not int or not 0 <= value[k] <= MAX_DAILY_SOURCE_ROWS for k in keys):
        return False
    outside = value["outside_dates"]
    if not isinstance(outside, dict) or len(outside) > MAX_DAILY_SOURCE_ROWS:
        return False
    try:
        if any(date.fromisoformat(k).isoformat() != k or start <= k <= end or type(v) is not int or v < 1
               for k, v in outside.items()):
            return False
    except (ValueError, TypeError):
        return False
    return (value["raw_rows"] == value["in_window_rows"] + value["outside_window_rows"] + provisional_rows
        and sum(outside.values()) == value["outside_window_rows"]
        and value["unique_selected_dates"] == selected_dates
        and value["equivalent_rows_coalesced"] == value["in_window_rows"] - selected_dates)


def _financial_tuple(row, fields):
    values = []
    try:
        for key in fields:
            raw = row[key]
            if isinstance(raw, bool):
                return None
            number = Decimal(str(raw))
            if not number.is_finite() or abs(number.adjusted()) > 100:
                return None
            values.append(number)
    except (KeyError, InvalidOperation, TypeError, ValueError):
        return None
    return tuple(values)


_INTERVALS = ("DAILY", "INTRADAY", "UNSPECIFIED", "INVALID")
_FINALITIES = ("FINAL", "NONFINAL", "UNSPECIFIED", "INVALID")
_PROFILE_COUNTS = ("non_intraday_nav_values", "non_intraday_post_floor_rows", "non_intraday_post_floor_nav_values",
                   "class_id_rows", "distinct_class_ids", "settlement_term_rows", "distinct_settlement_terms")


def _interval_label(row):
    try:
        return bar_interval(row) or "UNSPECIFIED"
    except (TypeError, ValueError, RecursionError):
        return "INVALID"


def _finality_label(row):
    # Only is_final=True declares finality. A lone is_partial=False is insufficient.
    flags = ("is_final", "is_provisional", "provisional", "is_partial")
    if any(type(row[key]) is not bool for key in flags if key in row):
        return "INVALID"
    if any(row.get(key) for key in flags[1:]):
        return "INVALID" if row.get("is_final") else "NONFINAL"
    if "is_final" in row:
        return "FINAL" if row["is_final"] else "NONFINAL"
    return "UNSPECIFIED"


def _fund_profile(raw, samples):
    """Count declarations on this date, including padding. No selection or NAV authority."""
    intervals, finalities = dict.fromkeys(_INTERVALS, 0), dict.fromkeys(_FINALITIES, 0)
    non_intraday, post_floor = set(), set()
    post_rows = 0
    for row, before, nav in samples:
        interval = _interval_label(row)
        intervals[interval] += 1
        finalities[_finality_label(row)] += 1
        if interval in ("DAILY", "UNSPECIFIED"):
            post_rows += int(not before)
            if nav is not None:
                non_intraday.add(nav)
                if not before:
                    post_floor.add(nav)
    profile = dict(root_interval=_interval_label(raw), root_finality=_finality_label(raw),
                   interval_rows=intervals, finality_rows=finalities,
                   non_intraday_nav_values=len(non_intraday), non_intraday_post_floor_rows=post_rows,
                   non_intraday_post_floor_nav_values=len(post_floor))
    # Count only explicit scalar labels. Never export the tokens or infer a class.
    for key in ("class_id", "settlement_term"):
        tokens = [row[key] for row, _, _ in samples if type(row.get(key)) in (str, int) and row[key] != ""]
        profile[key + "_rows"] = len(tokens)
        profile["distinct_" + key + "s"] = len(set(tokens))
    return profile


def _valid_fund_profile(row):
    profile = row["fund_profile"]
    count = row["rows"]
    if (not isinstance(profile, dict) or set(profile) != {
            "root_interval", "root_finality", "interval_rows", "finality_rows", *_PROFILE_COUNTS}
            or profile["root_interval"] not in _INTERVALS or profile["root_finality"] not in _FINALITIES
            or any(type(profile[k]) is not int or not 0 <= profile[k] <= count for k in _PROFILE_COUNTS)):
        return False
    for key, labels in (("interval_rows", _INTERVALS), ("finality_rows", _FINALITIES)):
        counts = profile[key]
        if (not isinstance(counts, dict) or set(counts) != set(labels)
                or any(type(v) is not int or not 0 <= v <= count for v in counts.values())
                or sum(counts.values()) != count):
            return False
    for key in ("class_id", "settlement_term"):
        present, distinct = profile[key + "_rows"], profile["distinct_" + key + "s"]
        if distinct > present or bool(distinct) != bool(present):
            return False
    # Removing N rows can eliminate at most N distinct values.
    intervals = profile["interval_rows"]
    retained = intervals["DAILY"] + intervals["UNSPECIFIED"]
    post = profile["non_intraday_post_floor_rows"]
    # This pre-existing clock summary is optional. The NAV reader never
    # reconstructs a missing preliminary count from interval metadata.
    before = row.get("before_publication_rows")
    nav, post_nav = profile["non_intraday_nav_values"], profile["non_intraday_post_floor_nav_values"]
    return (post <= retained and (before is None or retained - post <= before <= count - post)
            and row["distinct_nav_values"] - (count - retained) <= nav <= min(retained, row["distinct_nav_values"])
            and nav - (retained - post) <= post_nav <= min(post, nav))


def daily_bar_layout(raw, *, fund_clocks=False):
    """Bounded dates, counts and declaration categories without quote values."""
    rows = raw.get("bars") if isinstance(raw, dict) else None
    rows = rows if isinstance(rows, list) else []
    groups, invalid = {}, 0
    for row in rows[:MAX_DAILY_SOURCE_ROWS]:
        try:
            stamp = daily_bar_clock(row)
        except (ValueError, TypeError, KeyError, OverflowError):
            invalid += 1
            continue
        key = stamp.astimezone(TZ).date().isoformat()
        group = groups.setdefault(key, {"rows": 0, "clocks": set(), "nav": set(), "ohlcv": set()})
        group["rows"] += 1
        group["clocks"].add(stamp.isoformat())
        if fund_clocks:
            before = stamp < byma_eod_publication_floor(stamp)
            group["before_publication_rows"] = group.get("before_publication_rows", 0) + int(before)
        for name, fields in (("nav", ("close",)), ("ohlcv", ("open", "high", "low", "close", "volume"))):
            values = _financial_tuple(row, fields)
            if fund_clocks and name == "nav":
                group.setdefault("samples", []).append((row, before, values))
            if values is not None:
                group[name].add(values)
    return {"scanned_rows": min(len(rows), MAX_DAILY_SOURCE_ROWS), "invalid_clock_rows": invalid,
        "unique_native_dates": len(groups), "truncated": len(rows) > MAX_DAILY_SOURCE_ROWS or len(groups) > 12,
        "dates": [{"valuation_date": key, "rows": group["rows"], "unique_source_clocks": len(group["clocks"]),
                   "distinct_nav_values": len(group["nav"]), "distinct_ohlcv_values": len(group["ohlcv"]),
                   **({"before_publication_rows": group["before_publication_rows"],
                       "fund_profile": _fund_profile(raw, group["samples"])} if fund_clocks else {})}
                  for key, group in sorted(groups.items())[:12]]}


def valid_bar_layout(value, *, fund_profiles=None):
    if not isinstance(value, dict) or set(value) != {"scanned_rows", "invalid_clock_rows", "unique_native_dates", "truncated", "dates"}:
        return False
    if (any(type(value[k]) is not int or not 0 <= value[k] <= MAX_DAILY_SOURCE_ROWS
            for k in ("scanned_rows", "invalid_clock_rows", "unique_native_dates")) or type(value["truncated"]) is not bool
            or not isinstance(value["dates"], list) or len(value["dates"]) > 12):
        return False
    if fund_profiles is None:
        fund_profiles = any(isinstance(r, dict) and "fund_profile" in r for r in value["dates"])
    for row in value["dates"]:
        columns = {"valuation_date", "rows", "unique_source_clocks", "distinct_nav_values", "distinct_ohlcv_values"}
        if fund_profiles:
            columns.add("fund_profile")
        if not isinstance(row, dict) or set(row) not in (columns, columns | {"before_publication_rows"}):
            return False
        try:
            if date.fromisoformat(row["valuation_date"]).isoformat() != row["valuation_date"]:
                return False
        except (TypeError, ValueError):
            return False
        if any(type(v) is not int or not 0 <= v <= MAX_DAILY_SOURCE_ROWS
               for k, v in row.items() if k not in ("valuation_date", "fund_profile")):
            return False
        if row.get("before_publication_rows", 0) > row["rows"]:
            return False
        if fund_profiles and (not 1 <= row["unique_source_clocks"] <= row["rows"]
                or max(row["distinct_nav_values"], row["distinct_ohlcv_values"]) > row["rows"]
                or not _valid_fund_profile(row)):
            return False
    if fund_profiles:
        dates = value["dates"]
        keys = [row["valuation_date"] for row in dates]
        covered = sum(row["rows"] for row in dates) + value["invalid_clock_rows"]
        hidden = value["unique_native_dates"] - len(dates)
        if (keys != sorted(set(keys)) or len(dates) != min(value["unique_native_dates"], 12)
                or covered + hidden > value["scanned_rows"] or not hidden and covered != value["scanned_rows"]
                or any(len({row["fund_profile"][key] for row in dates}) > 1
                       for key in ("root_interval", "root_finality"))):
            return False
    return True


def _kind(value):
    return {type(None): "NULL", bool: "BOOLEAN", int: "INTEGER", float: "FLOAT", str: "STRING",
            dict: "OBJECT", list: "ARRAY"}.get(type(value), "OTHER")


def _numeric_flag(value, predicate):
    try:
        return predicate(value) if type(value) in (int, float) and math.isfinite(value) else None
    except (ValueError, OverflowError):
        return None


def _clock_flags(row):
    values = {"clock_profile": "UNVERIFIED", "epoch_aliases_agree": None,
              "datetime_matches_epoch": None, "date_matches_epoch_art": None,
              "datetime_has_timezone": None, "close_finite_positive": _numeric_flag(row.get("close"), lambda v: v > 0),
              "zero_open": _numeric_flag(row.get("open"), lambda v: v == 0),
              "zero_high": _numeric_flag(row.get("high"), lambda v: v == 0),
              "zero_low": _numeric_flag(row.get("low"), lambda v: v == 0)}
    legacy, native = {"timestamp", "datetime"} <= row.keys(), {"time", "date"} <= row.keys()
    values["clock_profile"] = "BOTH_PAIRS" if legacy and native else "LEGACY_TIMESTAMP_DATETIME" if legacy else "NATIVE_TIME_DATE" if native else "UNVERIFIED"
    try:
        epochs = [_epoch(row[key]) for key in ("timestamp", "time") if key in row]
        if not epochs:
            return values
        values["epoch_aliases_agree"] = (all(v == epochs[0] for v in epochs)
            and not ("timestamp" in row and "time" in row and row["timestamp"] != row["time"]))
        if "datetime" in row:
            try:
                declared = aware_datetime(row["datetime"])
                values["datetime_has_timezone"] = True
                values["datetime_matches_epoch"] = declared == epochs[0]
            except (TypeError, ValueError, AttributeError):
                values["datetime_has_timezone"] = False
        if "date" in row:
            values["date_matches_epoch_art"] = row["date"] == epochs[0].astimezone(TZ).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return values


def normalization_diagnostic(raw, reason):
    """Export structure, controlled categories and a digest without provider values."""
    response_hash = None
    try:
        encoded = json.dumps(raw, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if len(encoded) <= 1024 * 1024:
            response_hash = sha256(encoded).hexdigest()
    except (TypeError, ValueError, RecursionError):
        pass
    source = raw if isinstance(raw, dict) else {}
    rows = source.get("bars")
    sample = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
    count = source.get("total_bars")
    fund = reason in _FUND_REJECTIONS and isinstance(rows, list)
    return {"schema": FUND_DIAGNOSTIC_SCHEMA if fund else DIAGNOSTIC_SCHEMA,
        "specific_validation_reason": reason if type(reason) is str and REASON.fullmatch(reason) else "IOL_DAILY_NORMALIZATION_UNVERIFIED",
        "hash_scope": "CANONICAL_DECODED_DAILY_RESPONSE", "response_sha256": response_hash,
        "row_count": len(rows) if isinstance(rows, list) else None,
        "declared_row_count": count if type(count) is int and 0 <= count <= 1048576 else None,
        "root_field_types": {key: _kind(source[key]) if key in source else "ABSENT" for key in ROOT_FIELDS},
        "first_bar_field_types": {key: _kind(sample[key]) if key in sample else "ABSENT" for key in BAR_FIELDS},
        "clock_flags": _clock_flags(sample), "bar_layout": daily_bar_layout(raw, fund_clocks=fund)}


def valid_normalization_diagnostic(value):
    base = {"schema", "specific_validation_reason", "hash_scope", "response_sha256",
            "row_count", "declared_row_count", "root_field_types", "first_bar_field_types", "clock_flags"}
    if not isinstance(value, dict) or set(value) not in (base, base | {"bar_layout"}):
        return False
    fund = value["schema"] == FUND_DIAGNOSTIC_SCHEMA
    if "bar_layout" in value and not valid_bar_layout(value["bar_layout"], fund_profiles=fund):
        return False
    if (value["schema"] not in (DIAGNOSTIC_SCHEMA, FUND_DIAGNOSTIC_SCHEMA)
            or value["hash_scope"] != "CANONICAL_DECODED_DAILY_RESPONSE"
            or type(value["specific_validation_reason"]) is not str or not REASON.fullmatch(value["specific_validation_reason"])
            or value["response_sha256"] is not None and (type(value["response_sha256"]) is not str or not HASH.fullmatch(value["response_sha256"]))):
        return False
    if any(v is not None and (type(v) is not int or not 0 <= v <= 1048576) for v in (value["row_count"], value["declared_row_count"])):
        return False
    if fund:
        layout, count = value.get("bar_layout"), value["row_count"]
        if (value["specific_validation_reason"] not in _FUND_REJECTIONS or not layout or count is None
                or value["declared_row_count"] != count
                or layout["scanned_rows"] != min(count, MAX_DAILY_SOURCE_ROWS)
                or layout["truncated"] != (count > MAX_DAILY_SOURCE_ROWS or layout["unique_native_dates"] > 12)):
            return False
    for key, fields in (("root_field_types", ROOT_FIELDS), ("first_bar_field_types", BAR_FIELDS)):
        if (not isinstance(value[key], dict) or set(value[key]) != set(fields)
                or any(type(v) is not str or v not in KINDS for v in value[key].values())):
            return False
    flags = value["clock_flags"]
    if not isinstance(flags, dict) or set(flags) != set(_clock_flags({})):
        return False
    return (type(flags["clock_profile"]) is str
            and flags["clock_profile"] in {"UNVERIFIED", "BOTH_PAIRS", "LEGACY_TIMESTAMP_DATETIME", "NATIVE_TIME_DATE"}
            and all(v is None or type(v) is bool for k, v in flags.items() if k != "clock_profile"))
