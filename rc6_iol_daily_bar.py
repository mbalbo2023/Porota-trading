"""Native daily-bar clocks and bounded diagnostics, without market authority."""
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import math
import re

from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import TZ


DIAGNOSTIC_SCHEMA = "rc6.iol.daily-normalization-diagnostic.v1"
DAILY_BAR_POLICY_VERSION = "rc6.iol.daily-bar-clock.v2"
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


def daily_bar_clock(row):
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
        if type(raw) is not str or raw != day.isoformat() or day != stamp.astimezone(TZ).date():
            raise ValueError("IOL_DAILY_BAR_DATE_EPOCH_MISMATCH")
    return stamp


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
    """Export structure/booleans/hash only; never values or provider strings."""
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
    return {"schema": DIAGNOSTIC_SCHEMA,
        "specific_validation_reason": reason if type(reason) is str and REASON.fullmatch(reason) else "IOL_DAILY_NORMALIZATION_UNVERIFIED",
        "hash_scope": "CANONICAL_DECODED_DAILY_RESPONSE", "response_sha256": response_hash,
        "row_count": len(rows) if isinstance(rows, list) else None,
        "declared_row_count": count if type(count) is int and 0 <= count <= 1048576 else None,
        "root_field_types": {key: _kind(source[key]) if key in source else "ABSENT" for key in ROOT_FIELDS},
        "first_bar_field_types": {key: _kind(sample[key]) if key in sample else "ABSENT" for key in BAR_FIELDS},
        "clock_flags": _clock_flags(sample)}


def valid_normalization_diagnostic(value):
    if not isinstance(value, dict) or set(value) != {"schema", "specific_validation_reason", "hash_scope", "response_sha256",
            "row_count", "declared_row_count", "root_field_types", "first_bar_field_types", "clock_flags"}:
        return False
    if (value["schema"] != DIAGNOSTIC_SCHEMA or value["hash_scope"] != "CANONICAL_DECODED_DAILY_RESPONSE"
            or type(value["specific_validation_reason"]) is not str or not REASON.fullmatch(value["specific_validation_reason"])
            or value["response_sha256"] is not None and (type(value["response_sha256"]) is not str or not HASH.fullmatch(value["response_sha256"]))):
        return False
    if any(v is not None and (type(v) is not int or not 0 <= v <= 1048576) for v in (value["row_count"], value["declared_row_count"])):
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
