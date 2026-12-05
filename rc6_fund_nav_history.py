"""Dated FCI closes from the scheduled IOL read-only collector and the frozen class comparison."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re

from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import TZ
from rc6_cafci_fci_reference import FCI_COMPARISON_SHA256, dated_iol_fund_comparison, fund_class_observation


SCHEMA = "rc6.fci.daily-nav-history.v1"
MAX_MARKS = 64
ARCHIVE_FILE = Path(__file__).parent / "rc6_shadow_runtime/fci_iol_history_20261205.json"
TERMS_FILE = Path(__file__).parent / "rc6_shadow_runtime/fci_cafci_terms_20261204.json"
TERMS_SHA256 = "e242d4e8ba24465857b0f5c2ae969286d14dc0dc5688d8588c8b75cc6f584929"
_DECIMAL = re.compile(r"[0-9]{1,18}(?:\.[0-9]{1,16})?\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def nav_text(value):
    text = str(value)
    if not _DECIMAL.fullmatch(text) or Decimal(text) <= 0:
        raise ValueError("FCI_DAILY_NAV_INVALID")
    return text


def business_date(day, sessions):
    """Advance (or look back) across only audited local settlement days."""
    direction = 1 if sessions >= 0 else -1
    for _ in range(abs(sessions)):
        for _ in range(32):
            day += timedelta(days=direction)
            if day.year not in ANIOS_AUDITADOS:
                raise ValueError("FCI_SHADOW_SETTLEMENT_CALENDAR_UNKNOWN")
            if es_dia_habil_operativo(day):
                break
        else:
            raise ValueError("FCI_SHADOW_SETTLEMENT_CALENDAR_UNKNOWN")
    return day


@lru_cache(maxsize=1)
def frozen_class_terms():
    raw = TERMS_FILE.read_bytes()
    if sha256(raw).hexdigest() != TERMS_SHA256:
        raise ValueError("FCI_DATED_CLASS_TERMS_DIGEST_MISMATCH")
    terms = json.loads(raw)
    comparison = dated_iol_fund_comparison()
    if (terms["schema"] != "rc6.cafci-shadow-terms.v1" or terms["source_sha256"] != comparison["cafci_sha256"]
            or terms["known_at"] != comparison["cafci_known_at"] or terms["report_date"] != comparison["report_date"]):
        raise ValueError("FCI_DATED_CLASS_TERMS_SOURCE_MISMATCH")
    return terms


@lru_cache(maxsize=1)
def frozen_histories():
    """The complete broker observation reproduces the digest in the CAFCI comparison."""
    comparison = dated_iol_fund_comparison()
    rows = json.loads(ARCHIVE_FILE.read_bytes())
    if digest(rows) != comparison["broker_observation_sha256"]:
        raise ValueError("FCI_DATED_BROKER_HISTORY_DIGEST_MISMATCH")
    known = comparison["known_at"]
    series = {}
    for row in rows:
        symbol, currency = row["symbol"], row["currency"]
        match = fund_class_observation(symbol, currency, known, broker_description=row["description"])
        if not match:
            continue
        marks = {}
        for bar in row["bars"]:
            day = bar["date"]
            if day in marks:
                raise ValueError("FCI_DUPLICATE_ARCHIVE_VALUATION_DATE")
            marks[day] = {"valuation_date": day, "nav": nav_text(bar["close"]), "known_at": comparison["broker_known_at"],
                          "reference": f'{comparison["broker_observation_sha256"]}:{symbol}:{day}'}
        if (Decimal(marks[comparison["previous_date"]]["nav"]) != Decimal(match["previous_nav"]) or
                Decimal(marks[comparison["report_date"]]["nav"]) != Decimal(match["nav"])):
            raise ValueError("FCI_DATED_CLASS_COMPARISON_MISMATCH")
        series[symbol] = marks
    return series


def market_capture(asset, raw, start, end, *, received_at):
    """Normalize a completed daily bar after a native fund master-data read."""
    at = aware_datetime(received_at)
    symbol, currency = asset["symbol"], asset["currency"]
    match = fund_class_observation(symbol, currency, at, broker_description=asset["description"])
    if (not match or (asset["type"], asset["market"]) != ("FCI", "BCBA")
            or (raw.get("symbol"), raw.get("market")) != (symbol, "BCBA")
            or raw.get("currency", currency) != currency or not isinstance(raw.get("bars"), list)
            or type(raw.get("total_bars")) is not int or raw["total_bars"] != len(raw["bars"])
            or not 0 <= (end - start).days <= 14 or end >= at.astimezone(TZ).date()
            or len(raw["bars"]) > (end - start).days + 1):
        raise ValueError("FCI_DAILY_HISTORY_IDENTITY_OR_WINDOW_MISMATCH")
    response_sha = digest(raw)
    marks = {}
    for bar in raw["bars"]:
        if not isinstance(bar, dict) or type(bar.get("timestamp")) not in (int, float):
            raise ValueError("FCI_DAILY_BAR_CLOCK_UNVERIFIED")
        native = datetime.fromtimestamp(bar["timestamp"], tz=timezone.utc)
        if aware_datetime(bar["datetime"]) != native or native > at:
            raise ValueError("FCI_DAILY_BAR_CLOCK_UNVERIFIED")
        day = native.astimezone(TZ).date()
        key = day.isoformat()
        if not start <= day <= end or not es_dia_habil_operativo(day) or key in marks:
            raise ValueError("FCI_DAILY_BAR_DATE_DUPLICATE_OR_INVALID")
        marks[key] = {"valuation_date": key, "nav": nav_text(bar["close"]), "provider_bar_at": native.isoformat(),
                      "known_at": at.isoformat(), "reference": f"{response_sha}:{symbol}:{key}"}
    return {"schema": SCHEMA, "source": "IOL_REST", "symbol": symbol, "market": "BCBA", "currency": currency,
            "cafci_class_id": match["cafci_class_id"], "class_match_sha256": FCI_COMPARISON_SHA256,
            "broker_description": asset["description"], "last_read_at": at.isoformat(), "marks": marks}


def daily_read_due(history, now):
    if not history:
        return True
    last = aware_datetime(history["last_read_at"])
    day = now.astimezone(TZ).date()
    if last > now:
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_REWIND")
    return (last.astimezone(TZ).date() < day or
            (now - last).total_seconds() >= 3600 and business_date(day, -1).isoformat() not in history["marks"])


def merge_history(previous, capture):
    """Keep first knowledge per dated NAV. Expose a later conflicting close without picking either."""
    identity = ("schema", "source", "symbol", "market", "currency", "cafci_class_id", "class_match_sha256")
    if previous and any(previous.get(k) != capture[k] for k in identity):
        raise ValueError("FCI_DAILY_HISTORY_IDENTITY_CHANGED")
    if previous and aware_datetime(previous["last_read_at"]) > aware_datetime(capture["last_read_at"]):
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_REWIND")
    marks = dict(previous["marks"]) if previous else {}
    archive = frozen_histories().get(capture["symbol"], {})
    for key, new in capture["marks"].items():
        old = marks.get(key)
        if not old:
            marks[key] = new
            if key in archive and Decimal(archive[key]["nav"]) != Decimal(new["nav"]):
                marks[key] = {**new, "conflict_known_at": new["known_at"], "conflicting_reference": archive[key]["reference"]}
        elif Decimal(old["nav"]) != Decimal(new["nav"]) and "conflict_known_at" not in old:
            marks[key] = {**old, "conflict_known_at": new["known_at"], "conflicting_reference": new["reference"]}
    return {**capture, "marks": {k: marks[k] for k in sorted(marks)[-MAX_MARKS:]}}


def observed_history(history, symbol, currency, at):
    """Read the local typed history at the worker cutoff. Envelope refresh never dates a NAV."""
    if (not isinstance(history, dict) or history.get("schema") != SCHEMA or history.get("source") != "IOL_REST"
            or (history.get("symbol"), history.get("currency"), history.get("market")) != (symbol, currency, "BCBA")
            or history.get("class_match_sha256") != FCI_COMPARISON_SHA256
            or not isinstance(history.get("broker_description"), str)):
        raise ValueError("FCI_DAILY_HISTORY_IDENTITY_OR_SOURCE_MISMATCH")
    match = fund_class_observation(symbol, currency, at, broker_description=history["broker_description"])
    if not match or history.get("cafci_class_id") != match["cafci_class_id"]:
        raise ValueError("FCI_DAILY_CLASS_IDENTITY_MISMATCH")
    read_at, marks = aware_datetime(history["last_read_at"]), history["marks"]
    if read_at > at or not isinstance(marks, dict) or len(marks) > MAX_MARKS:
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_INVALID")
    output = {}
    for key, mark in marks.items():
        day = date.fromisoformat(key)
        known, native = aware_datetime(mark["known_at"]), aware_datetime(mark["provider_bar_at"])
        pieces = mark["reference"].split(":")
        if (pieces[1:] != [symbol, key] or not _SHA.fullmatch(pieces[0]) or mark["valuation_date"] != key
                or day != native.astimezone(TZ).date() or not es_dia_habil_operativo(day)
                or native > known or day >= known.astimezone(TZ).date() or known > read_at):
            raise ValueError("FCI_DAILY_NAV_PROVENANCE_INVALID")
        nav_text(mark["nav"])
        conflict = mark.get("conflict_known_at")
        if conflict and aware_datetime(conflict) <= at:
            continue
        output[key] = mark
    return output
