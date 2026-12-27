"""Explicit current source; pre-cutover observations are replay only."""
from datetime import date
from zoneinfo import ZoneInfo
import os

LIVE_SOURCE_ONLY_FROM = date(2026, 12, 26)
LOCAL = ZoneInfo("America/Argentina/Buenos_Aires")
UNKNOWN = "NO_VERIFICADO"


def current_source_scope(now):
    return now.tzinfo is None or now.utcoffset() is None or now.astimezone(LOCAL).date() >= LIVE_SOURCE_ONLY_FROM


def market_profile(now):
    value = os.getenv("POROTA_RC6_MARKET_PROVIDER")
    if current_source_scope(now):
        return "IOL_REST" if value == "IOL_REST" else UNKNOWN
    # Historical time-injected replay only: never use a preceding profile to
    # infer authority for today's execution or current status.
    value = "PPI" if value is None else value
    return value if value in {"IOL_REST", "PPI"} else UNKNOWN
