"""Pure read-only presentation helpers; no store, catalog or runtime imports."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
UNKNOWN = "NO_VERIFICADO"
JSON_LIMIT = 32 * 1024


def decimal_amount(value):
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and not isinstance(value, bool) else None
    except (ValueError, InvalidOperation):
        return None


def utc_clock(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds") if stamp.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def json_object(value):
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    try:
        if len(value.encode("utf-8")) > JSON_LIMIT:
            return {}
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError, RecursionError, UnicodeError):
        # Corrupt source text and excessively nested JSON are unavailable
        # evidence, not a reason to crash the whole read-only page.
        return {}


def age(value, now):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        seconds = (now - stamp).total_seconds()
        return round(seconds, 1) if seconds >= 0 else None
    except (ValueError, TypeError):
        return None


def freshness(value, now, budget=180):
    seconds = age(value, now)
    return UNKNOWN if seconds is None else "FRESH" if seconds <= budget else "STALE"


def mark_freshness(book_at, recorded_at, opened_at, now, budget=120):
    """Grade a mark only if its receipt belongs to a possible position cut."""
    book, receipt, opened, cut = map(utc_clock, (book_at, recorded_at, opened_at, now))
    if None in (book, receipt, opened, cut) or not (book <= receipt <= cut and opened <= receipt):
        return UNKNOWN
    grades = {freshness(value, now, budget) for value in (book_at, recorded_at)}
    return UNKNOWN if UNKNOWN in grades else "STALE" if "STALE" in grades else "FRESH"


def _unknown(value):
    value = value.strip().upper() if isinstance(value, str) else ""
    return (value in {"", "N/A", "N/D", "NULL", "NONE", "UNVERIFIED", "SIN_DATO", "UNREPORTED", "DESCONOCIDO"}
            or value.startswith(("UNKNOWN", "NO_VERIFICADO")))


def series_label(field, value):
    """Render the meaning without changing the primary key or cursor."""
    if _unknown(value):
        label = {"symbol": "ticker", "instrument_type": "familia", "market": "mercado",
                 "currency": "moneda", "settlement": "plazo", "price_basis": "base de precio",
                 "adjustment_basis": "ajuste"}[field]
        return label + " sin acreditar"
    return value
