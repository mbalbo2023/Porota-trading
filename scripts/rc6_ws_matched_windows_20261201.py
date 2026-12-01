"""Read-only paired measurement for the 2026-12-01 PAPER Gateway change."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from math import ceil
import sqlite3
from statistics import median
from time import monotonic


BASELINE_END = datetime.fromisoformat("2026-12-01T19:15:21.752056+00:00")
MARKET_END = datetime.fromisoformat("2026-12-01T20:00:00+00:00")
BASELINE_SOURCE = "b2ed1e19afeb42de523ff515122b99d68e0f35e6"
EXPECTED_SOURCE = "b738b2128b4e16384899d99c4d2fe85219ad91ff"


def market_instant(value):
    try:
        clock = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return clock if clock.tzinfo is not None else None


def receipt_object(value):
    if not isinstance(value, str):
        return {}
    try:
        result = json.loads(value[value.index("{"):])
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}


def percentile_receipt(values):
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    return {"n": len(ordered), "p50": round(median(ordered), 3),
            "p95": round(ordered[ceil(len(ordered) * .95) - 1], 3)}


def bounded_wheel_window(connection, start, end):
    # Reproduce the wheel trace's denominator (scanner targets in cycles that
    # finished inside the window) and count rows written in the same interval.
    args = (start.isoformat(), end.isoformat())
    records = connection.execute("""SELECT started_at, finished_at, eligible_total,
        selected_count, successful_count, substr(detail,1,131072)
        FROM (SELECT * FROM universe_cycle_metrics ORDER BY id DESC LIMIT 256)
        WHERE julianday(finished_at) >= julianday(?) AND julianday(finished_at) < julianday(?)
        ORDER BY id""", args).fetchall()
    timing = {stage: [] for stage in ("trade_to_ws", "ws_to_rest_current",
              "current_to_book", "trade_age_at_book")}
    quote_rows = connection.execute("""SELECT observed_at, symbol, asset_class, market,
        currency, settlement, trade_at, CASE WHEN length(iol_trade_evidence) <= 4096
        THEN iol_trade_evidence END
        FROM (SELECT * FROM market_snapshots ORDER BY id DESC LIMIT 3073)
        WHERE metadata_source = 'IOL_REST' AND source = 'PRODUCTION_PAPER'
          AND julianday(observed_at) >= julianday(?) AND julianday(observed_at) < julianday(?)
        ORDER BY id""", args).fetchall()
    variants, events, families = set(), set(), Counter()
    for observed, symbol, family, market, currency, term, trade_at, body in quote_rows:
        frame = receipt_object(body)
        identity = (symbol, family, market, currency, term)
        trade, ws, current, book = map(market_instant, (trade_at, frame.get("received_at"),
                                                       frame.get("quote_received_at"), observed))
        if (not all(isinstance(value, str) and value for value in identity)
                or None in (trade, ws, current, book) or not trade <= ws <= current <= book
                or trade != market_instant(frame.get("trade_at"))):
            continue
        age = (book - trade).total_seconds()
        if age > 120:
            continue
        timing["trade_to_ws"].append((ws - trade).total_seconds())
        timing["ws_to_rest_current"].append((current - ws).total_seconds())
        timing["current_to_book"].append((book - current).total_seconds())
        timing["trade_age_at_book"].append(age)
        variants.add(identity)
        families[family] += 1
        native = tuple(frame.get(field) for field in ("day_nominals", "price", "shares"))
        if all(isinstance(value, str) for value in native):
            events.add((identity, trade, native))

    starts, selection, reasons, http_p95, cycle_pairs = [], Counter(), Counter(), [], 0
    slot_totals = Counter()
    for started, _, _, _, _, detail in records:
        start_at = market_instant(started)
        if start_at:
            starts.append(start_at)
        info = receipt_object(detail)
        cycle_pairs += len((info.get("iol_capacity_cycle") or {}).get("pairs") or ())
        priority = (info.get("active_plan", {}).get("iol_dynamic_selection") or {})
        if isinstance(priority.get("status"), str):
            selection[priority["status"]] += 1
        for cause in priority.get("reason_codes", ()):
            if isinstance(cause, str) and cause.isidentifier():
                reasons[cause] += 1
        slot_totals.update({key: priority[key] for key in ("hot_slots", "warm_slots")
                            if type(priority.get(key)) is int})
        http = (info.get("iol_wire_usage") or {}).get("latency_ms_p95")
        if type(http) in (int, float):
            http_p95.append(http)
    targets = sum(row[3] for row in records)
    return {"from": start.isoformat(), "to_exclusive": end.isoformat(),
            "seconds": round((end - start).total_seconds(), 3), "complete_scanner_cycles": len(records),
            "scanner_targets": targets, "eligible_latest": records[-1][2] if records else None,
            "scanner_successes": sum(row[4] for row in records), "scanner_valid_pairs": cycle_pairs,
            "fresh_book_rows": len(timing["trade_age_at_book"]), "fresh_variants": len(variants),
            "distinct_native_events": len(events), "fresh_variants_by_family_count":
            dict(Counter(identity[1] for identity in variants)), "fresh_rows_by_family": dict(families),
            "priority_cycles": dict(selection), "priority_slots": dict(slot_totals),
            "priority_reasons": dict(reasons), "peak_rest_http_p95_ms": max(http_p95, default=None),
            "scanner_start_gap_seconds": percentile_receipt([(b-a).total_seconds() for a,b in zip(starts, starts[1:])]),
            "clock_path_seconds": {name: percentile_receipt(values) for name, values in timing.items()}}


def matched_market_windows(database, installed, now):
    proof = {"scope": "2026-12-01_MARKET_WINDOWS", "baseline_source": BASELINE_SOURCE}
    source = installed["source_sha"]
    before_start = BASELINE_END - timedelta(minutes=15)
    after_end = min(now.astimezone(timezone.utc), MARKET_END)
    if source == EXPECTED_SOURCE:
        physical = installed.get("deployment_phases", {}).get("physical_installation", {})
        installed_at = market_instant(physical.get("containers_started_at"))
        if installed_at is None:
            return {**proof, "state": "INSTALLED_CLOCK_MISSING"}
        proof["installed_at"] = installed_at.isoformat()
        if installed_at >= after_end:
            return {**proof, "state": "NO_OVERLAP_WITH_OPEN_WHEEL", "after_source": source}
        after_start = max(after_end - timedelta(minutes=15), installed_at)
        before_start = BASELINE_END - (after_end - after_start)
    elif source == BASELINE_SOURCE:
        after_start = None
    else:
        return {**proof, "state": "UNEXPECTED_PHYSICAL_RELEASE"}
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            deadline = monotonic() + 2.5
            db.set_progress_handler(lambda: int(monotonic() > deadline), 2000)
            proof["before"] = bounded_wheel_window(db, before_start, BASELINE_END)
            if after_start is not None:
                proof["after"] = bounded_wheel_window(db, after_start, after_end)
    except sqlite3.OperationalError as exc:
        return {**proof, "state": "BOUNDED_SQL_READ_FAILED", "reason": exc.sqlite_errorname}
    if after_start is None:
        return {**proof, "state": "BASELINE_RECONSTRUCTED"}
    ready = min(proof["before"]["complete_scanner_cycles"], proof["after"]["complete_scanner_cycles"]) >= 2
    return {**proof, "state": "PAIRED_OPEN_WINDOWS" if ready else "FEWER_THAN_TWO_CYCLES",
            "after_source": source}
