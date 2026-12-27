"""Stable candle/book receipt serialization and UTC microsecond identity."""
from datetime import timezone
import hashlib
import json
from bs_instrument_contracts import aware_datetime


def stamp(value):
    return aware_datetime(value).astimezone(timezone.utc).isoformat(timespec='microseconds')


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()
