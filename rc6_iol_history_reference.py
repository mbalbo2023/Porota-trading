"""Ingest IOL daily bars under their declared, non-canonical scope."""
from collections import defaultdict
from hashlib import sha256
import json

from cu_history_store_v2_hf6 import (
    SOURCE_REPORTED, Candle, append_many, instant, source_reported_adjustment, validate_daily_values,
)
from rc6_multisource_discovery import canonical_family
from rc6_iol_daily_bar import bar_interval, daily_bar_clock, session_zone
from rc6_iol_daily_eod import (_session_rows, _values, latest_complete_session, read_session_envelope)


SOURCE = "IOL_REST"


def ingest_daily_reference(client, store, *, symbol, family, market, start, end, now):
    """Accept only an isolated reference store, preserving the canonical archive."""
    if getattr(store, "source_reported_only", False) is not True:
        raise ValueError("IOL_HISTORY_REFERENCE_STORE_REQUIRED")
    family = canonical_family(family)
    if family not in {"ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"}:
        raise ValueError("IOL_HISTORY_FAMILY_UNVERIFIED")
    capture = (read_session_envelope(client, symbol, market, start)
               if start == end and hasattr(client, "read_eod_session") else
               client.read_daily_bars(symbol, market, start, end))
    received = instant(now())
    if end > latest_complete_session(received, market):
        raise ValueError("IOL_HISTORY_WINDOW_IN_FUTURE")
    digest = sha256(json.dumps(capture, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    kind = bar_interval(capture)
    if ((capture.get("symbol"), capture.get("market")) != (symbol, market)
            or kind == "INTRADAY" or not isinstance(capture.get("bars"), list)
            or type(capture.get("total_bars")) is not int or capture["total_bars"] != len(capture["bars"])
            or capture.get("type", family) != family or capture.get("asset_type", family) != family):
        raise ValueError("IOL_HISTORY_ENVELOPE_UNVERIFIED")
    records, groups = [], defaultdict(list)
    zone = session_zone(market)
    currencies = set()
    for row in capture["bars"]:
        stamp = daily_bar_clock(row, zone=zone)
        if stamp > received:
            raise ValueError("IOL_HISTORY_CLOCK_MISMATCH")
        day = stamp.astimezone(zone).date()
        if (not start <= day <= end and start != end):
            raise ValueError("IOL_HISTORY_DAY_UNVERIFIED")
        if "currency" in row:
            currencies.add(row["currency"])
        groups[day if start != end else start].append(row)
    if "currency" in capture:
        currencies.add(capture["currency"])
    if len(currencies) > 1:
        raise ValueError("IOL_HISTORY_ROW_UNVERIFIED")
    asset = dict(symbol=symbol, market=market, type=family, currency=next(iter(currencies), None))
    for day, group in sorted(groups.items()):
        rows, _ = _session_rows(asset, group, day, received, root_interval=kind)
        selected = [(t, r) for r in rows if (t := daily_bar_clock(r, zone=zone)).astimezone(zone).date() == day]
        if not selected:
            continue
        provider_at, row = min(selected, key=lambda pair: pair[0])
        if any(_values(other) != _values(row) for _, other in selected):
            raise ValueError("IOL_EOD_CONFLICTING_SAME_SESSION_BARS")
        values = validate_daily_values(date=day.isoformat(), open=row["open"], high=row["high"],
                                       low=row["low"], close=row["close"], volume=row["volume"],
                                       known_at=received, market=market, family=family, settlement=None)
        records.append(Candle(symbol=symbol, instrument_type=family, market=market,
                              currency="UNKNOWN", settlement="UNKNOWN", date=day.isoformat(),
                              source=SOURCE, price_basis=SOURCE_REPORTED,
                              adjustment_basis=source_reported_adjustment(SOURCE),
                              observed_at=received, provider_at=provider_at, **values,
                              metadata={"provider_response_sha256": digest, "readiness_implication": "NONE"}))
    return append_many(store, records)
