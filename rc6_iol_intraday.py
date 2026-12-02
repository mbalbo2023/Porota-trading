"""Intervals measured between authenticated IOL trade samples."""
from datetime import timedelta, timezone
import hashlib
import json
import re

from bs_instrument_contracts import aware_datetime, decimal_value
from co_market_sessions_hf6 import byma_paper_spot_open
from rc6_signal_contracts import CONFIRMED_INTERVAL_VOLUME, SCALPING_TEMPORAL_CONTRACT, spaced_event_indices


SOURCE = "IOL_WS_TRADE_TS"
FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
FRESH_SECONDS = 120
_TRADE_SAMPLE_FILTER = "origin='IOL_REST_TRADE_SAMPLE' AND quality='SAMPLED'"
TRADE_SAMPLE_IDENTITY_SQL = "CASE WHEN json_valid(body_json) THEN json_extract(body_json, '$.identity') END"
_TRADE_SAMPLE_ROWS = f"""SELECT row_key,body_hash,recorded_at,body_json
    FROM historical_raw_archive WHERE {_TRADE_SAMPLE_FILTER}
      AND recorded_at BETWEEN ? AND ?"""
_RECENT_SAMPLE_LIMIT = "ORDER BY recorded_at DESC,id DESC LIMIT 1024"
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _stamp(value):
    return aware_datetime(value).astimezone(timezone.utc).isoformat(timespec="microseconds")


def read_windows(connection, at, *, identities=None, rejections=None):
    """Read a bounded window without creating, resampling or modifying data."""
    now = aware_datetime(at)
    if not byma_paper_spot_open(now) or not connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_raw_archive'"
    ).fetchone():
        if rejections is not None and identities:
            code = "MARKET_CLOSED" if not byma_paper_spot_open(now) else "LOCAL_TRADE_ARCHIVE_MISSING"
            rejections.update((tuple(key), code) for key in identities)
        return {}
    cutoff = now - timedelta(seconds=SCALPING_TEMPORAL_CONTRACT["lookback_limit_seconds"])
    bounds = (_stamp(cutoff), _stamp(now))
    requested_by_receipt = {}
    if identities is None:
        rows = connection.execute(f"{_TRADE_SAMPLE_ROWS} {_RECENT_SAMPLE_LIMIT}", bounds).fetchall()
    else:
        sql = f"{_TRADE_SAMPLE_ROWS} AND {TRADE_SAMPLE_IDENTITY_SQL} = ? {_RECENT_SAMPLE_LIMIT}"
        rows = []
        for identity in dict.fromkeys(map(tuple, identities)):
            if len(identity) == 5 and all(isinstance(part, str) and part for part in identity):
                value = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
                matched = connection.execute(sql, (*bounds, value)).fetchall()
                if rejections is not None:
                    requested_by_receipt.update((row[0], identity) for row in matched)
                rows.extend(matched)
    windows = {}
    for receipt, body_hash, recorded_at, raw in reversed(rows):
        requested = requested_by_receipt.get(receipt)
        if not _DIGEST.fullmatch(receipt) or hashlib.sha256(raw.encode()).hexdigest() != body_hash:
            if requested is not None:
                rejections[requested] = "LOCAL_RECEIPT_HASH_MISMATCH"
            continue
        try:
            body = json.loads(raw)
            key = tuple(body["identity"])
            trade_at, received = aware_datetime(body["trade_at"]), aware_datetime(recorded_at)
            if (len(key) != 5 or key[1] not in FAMILIES or key[2] != "BYMA"
                    or not all(isinstance(part, str) and part for part in key)):
                reason = "LOCAL_TRADE_IDENTITY_UNSUPPORTED"
            elif body["wire_sha256"] != receipt:
                reason = "LOCAL_RECEIPT_HASH_MISMATCH"
            elif not cutoff <= trade_at <= received <= now:
                reason = "LOCAL_TRADE_CLOCK_ORDER"
            elif (received - trade_at).total_seconds() > FRESH_SECONDS:
                reason = "LOCAL_TRADE_ARRIVED_AFTER_120S"
            elif not byma_paper_spot_open(trade_at):
                reason = "LOCAL_TRADE_OUTSIDE_SESSION"
            else:
                reason = ""
            if reason:
                if requested is not None:
                    rejections[requested] = reason
                continue
            price = decimal_value(body["price"], "IOL trade price", positive=True)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            if requested is not None:
                rejections[requested] = "LOCAL_TRADE_FACT_INVALID"
            continue
        window = windows.setdefault(key, {"points": [], "last": None, "fresh_trade_at": None})
        window["fresh_trade_at"] = trade_at
        counter = body.get("iol_day_counter") or {}
        try:
            generation = counter["gateway_generation"], counter["stream_session"]
            if not all(isinstance(value, str) and _DIGEST.fullmatch(value) for value in generation):
                raise ValueError("IOL_TRADE_SESSION_UNVERIFIED")
            total = decimal_value(counter["nominals"], "IOL TS", nonnegative=True)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            window.update(last=None, points=[])
            continue
        previous = window["last"]
        window["last"] = (trade_at, price, total, generation, receipt)
        if previous is None:
            continue
        prior_at, prior_price, prior_total, prior_generation, prior_receipt = previous
        same_gateway = generation[0] == prior_generation[0]
        if same_gateway and (trade_at, price, total) == previous[:3]:
            window["last"] = (trade_at, price, total, generation, prior_receipt)
            continue
        gap = (trade_at - prior_at).total_seconds()
        # TS is cumulative for the venue day, including across a bearer renewal.
        # Each endpoint is independently matched to Current with its own stream
        # session. Restarting the Gateway or revising TS still clears warmup.
        if (not same_gateway or total < prior_total
                or not 0 < gap <= SCALPING_TEMPORAL_CONTRACT["maximum_gap_seconds"]):
            window["points"] = []
            continue
        window["points"].append({"event_at": _stamp(trade_at), "price": price,
            "volume": total - prior_total, "first_received_at": _stamp(received),
            "last_verified_at": _stamp(received), "source": SOURCE,
            "interval_start": _stamp(prior_at), "start_receipt": prior_receipt, "end_receipt": receipt})
    return windows


def inputs(window):
    """Expose the original nominal unit and refuse a stale or missing interval."""
    available_points = (window or {}).get("points", [])
    points = available_points[-30:]
    if not points:
        return [], {"state": "IOL_INTERVAL_VOLUME_UNVERIFIED"}
    contract = SCALPING_TEMPORAL_CONTRACT
    count = contract["minimum_samples"]
    span = contract["minimum_observed_span_seconds"]
    if (len(points) >= count and
            (aware_datetime(points[-1]["event_at"]) - aware_datetime(points[-count]["event_at"])
             ).total_seconds() < span):
        # The scored vector itself must cover the existing time floor even
        # when authenticated trades arrive faster than a minute apart.
        selection = spaced_event_indices([aware_datetime(p["event_at"]) for p in available_points], count,
            minimum_gap_seconds=span / (count - 1), maximum_gap_seconds=contract["maximum_gap_seconds"])
        if selection:
            points = [available_points[index] for index in selection]
    last = points[-1]
    return points, {"state": CONFIRMED_INTERVAL_VOLUME, "last_source_at": last["event_at"],
                    "checked_at": last["last_verified_at"],
                    "volume": {"schema": "rc6.provider-volume-contract.v1",
                        "provider": "IOL", "endpoint": "WebSocket trades TS", "unit": "NOMINAL",
                        "accumulation": "INTERVAL", "reset_rule": "SESSION_ONLY",
                        "verification": "VERIFIED",
                        "evidence_ref": "https://developers.iolinversiones.com/docs/websocket",
                        "known_at": last["last_verified_at"]}}


def quote_matches(quote, window):
    """The persisted Current must still be the endpoint of the verified interval."""
    if quote.metadata_source != "IOL_REST" or not window or not window["points"] or not window["last"]:
        return False
    trade_at, price, total, generation, _ = window["last"]
    evidence = quote.iol_trade_evidence or {}
    try:
        return (aware_datetime(quote.trade_at) == trade_at and quote.last == price
                and tuple(evidence[name] for name in ("gateway_generation", "stream_session")) == generation
                and decimal_value(evidence["day_nominals"], "IOL TS", nonnegative=True) == total)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return False
