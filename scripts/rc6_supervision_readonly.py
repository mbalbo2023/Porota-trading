"""Collect one bounded, provider-passive sample of the installed RC6 release."""

import base64
from collections import Counter
import gzip
from hashlib import sha256
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import subprocess
import sys
from time import monotonic, sleep
from zoneinfo import ZoneInfo


if sys.argv[1:2] != ["--remote"]:
    from scripts.rc6_host_session_audit import host_session_audit
    from scripts.rc6_paper_session_audit import session_spot_execution_evidence


SCHEMA = "porota.rc6.supervision.readonly.v1"
REQUEST = "porota.rc6.supervision.request.v1"
ART = ZoneInfo("America/Argentina/Buenos_Aires")
ROOT = Path("/opt/porota-trading")
REVISION = re.compile(r"[0-9a-f]{40}")
REQUEST_PATH = re.compile(r"ops/supervision/requests/(\d{4}-\d{2}-\d{2}T\d{2}-\d{2})\.json")
CODE = re.compile(r"[A-Z0-9_]{1,96}")
TAIL = 256
WHEEL_DETAIL = "WHEEL_INTROSPECTION"
SESSION_DETAIL = "CLOSED_SESSION_CENSUS"
RECONSTRUCTION_DETAIL = "PAPER_SESSION_RECONSTRUCTION"
SESSION_GAPS_DETAIL = "PAPER_SESSION_GAPS"
LEARNING_DETAIL = "COUNTERFACTUAL_EVIDENCE_AUDIT"
SPECIALIZED_DETAIL = "SPECIALIZED_SESSION_20261130"
SOURCE_DETAIL = "SOURCE_EVIDENCE_20261130"
POSTCLOSE_DETAIL = "POSTCLOSE_SESSION_RECEIPTS"
INTEGRAL_DETAIL = "PREWHEEL_INTEGRAL_20261201"
PREWHEEL_DB_DETAIL = "PREWHEEL_DB_RECEIPTS_20261201"
LIVE_DETAIL = "LIVE_PATH_DIAGNOSTIC_20261201"
EXIT_DETAIL = "LIVE_EXIT_CHAIN_20261201"
ARCHITECTURE_DETAIL = "MARKET_LATENCY_PATH_20261201"
IOL_READ_LANES = ("WARM", "HOT")
DEPLOY_LOCK_DETAIL = "HOST_DEPLOY_LOCK_20261201"
CAPACITY_DETAIL = "HOST_CAPACITY_20261201"
FULL_DB_DETAIL = "CLOSED_FULL_DB_INTEGRITY_20261201"
ARCHIVE_SOURCE_DETAIL = "CLOSED_ARCHIVE_SOURCE_COUNTS"
FINANCIAL_DETAIL = "MONTHLY_FINANCIAL_VALUES_READONLY"
FINANCIAL_MONTHS = ("2026-11", "2026-12")
FINANCIAL_BYTES = 128 * 1024
FINANCIAL_SQL_SECONDS = 2.0
TIMER_PROPERTIES_DETAIL = "SYSTEMD_TIMER_PROPERTIES_READONLY"
TIMER_PROPERTIES_BYTES = 16 * 1024
LOCK_CUSTODY_DETAIL = "LOCK_CUSTODY_READONLY"
LOCK_CUSTODY_BYTES = 16 * 1024
SOURCE_CYCLE_LOCK = "iol-source-cycle.lock"
NATIVE_SOURCE_DETAIL = "NATIVE_SOURCE_STATE_READONLY"
NATIVE_SOURCE_BYTES = 128 * 1024
NATIVE_SOURCE_ROWS = 64
MONTHLY_BOUNDARY_DETAIL = "MONTHLY_BOUNDARY_PROOF_READONLY"
MONTHLY_BOUNDARY_BYTES = 128 * 1024
MONTHLY_BOUNDARY_DATES = ("2026-10-30", "2026-11-30", "2026-12-04")
MONTHLY_ADMIN_CASE = "PAPER-3822cde968fe4e39a46644b0ca64338b"
TIMER_PROPERTY_UNITS = ("porota-iol-shadow-collector-rc6.timer", "porota-iol-oauth-health-rc6.timer",
                        "porota-snapshot-postclose-rc6.timer")
TIMER_PROPERTY_NAMES = ("TimersCalendar", "TimersMonotonic")
FILL_SIDES = {"BUY": "BUY", "SELL": "SELL", "BUY_SIMULATED": "BUY", "SELL_SIMULATED": "SELL"}
CONTRACT_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ +/-]{0,39}")
TIMERS = (
    "porota-preopen-rc6.timer", "porota-fast-functional-health-rc6.timer",
    "porota-iol-shadow-collector-rc6.timer", "porota-rc6-candle-inmarket-verify.timer",
    "porota-market-watch-silence-rc6.timer",
    "porota-host-general-backup-rc6.timer",
)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def instant(value):
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(timezone.utc) if at.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def clock(value):
    at = instant(value)
    return at.isoformat() if at else None


def code(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else None


def learning_reason(value):
    if isinstance(value, str) and re.fullmatch(r"ENTRY_PROFILE_NOT_EVALUATED:[A-Z][A-Z0-9_]{1,95}", value):
        return value
    return code(value)


def count(value):
    return value if type(value) is int and value >= 0 else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def payload(value):
    if not isinstance(value, str) or len(value) > 262144:
        return {}
    try:
        return mapping(json.loads(value[value.index("{"):]))
    except ValueError:
        return {}


def read_rows(connection, gaps, field, sql, parameters=()):
    try:
        return connection.execute(sql, parameters).fetchall()
    except sqlite3.Error:
        gaps[field] = "SQLITE_SAMPLE_UNAVAILABLE"
        return []


def scanner_metrics(rows):
    if not rows:
        return {"state": "NO_VERIFICADO", "reason": "SCANNER_RECEIPT_NOT_PUBLISHED"}
    started, finished, raw = rows[0]
    sample = payload(raw)
    cycle = mapping(sample.get("iol_capacity_cycle"))
    coverage = mapping(sample.get("iol_trade_coverage"))
    usage = mapping(sample.get("iol_wire_usage"))
    budget = mapping(sample.get("iol_wire_budget"))
    if cycle.get("provider") != "IOL_REST":
        return {"state": "NO_VERIFICADO", "reason": "IOL_SCANNER_RECEIPT_NOT_PUBLISHED"}
    generation = cycle.get("generation")
    return {
        "state": "OBSERVED", "started_at": clock(started), "finished_at": clock(finished),
        "authenticated": cycle.get("authenticated") is True,
        "subscribed": cycle.get("subscribed") is True,
        "generation": generation if isinstance(generation, str) and re.fullmatch(r"[0-9a-f]{64}", generation) else None,
        "wire_total": count(cycle.get("wire_attempts")), "wire_429_total": count(cycle.get("rate_limited_attempts")),
        "opening_hold_reason": code(sample.get("opening_hold_reason")),
        "wire_last_minute": count(usage.get("attempts_last_minute")),
        "exit_reserve": {k: v for k, v in budget.items() if "exit" in k.lower() and count(v) is not None},
        "websocket": {k: v for k, v in coverage.items()
                      if re.fullmatch(r"[a-zA-Z0-9_]{1,64}", k) and (count(v) is not None or code(v))},
    }


def scalping_metrics(rows):
    if not rows:
        return {"state": "NO_VERIFICADO", "reason": "SCALPING_HEARTBEAT_NOT_PUBLISHED"}
    state, heartbeat, selected, evaluated, confirmed, candidates, real_orders, detail = rows[0]
    fields = payload(detail)
    return {"state": code(state), "heartbeat_at": clock(heartbeat), "selected": count(selected),
            "successful_reads": count(evaluated), "confirmed": count(confirmed), "candidates": count(candidates),
            "evaluated": len(fields["evaluated"]) if isinstance(fields.get("evaluated"), list) else None,
            "priority_source": code(fields.get("priority_source")), "priority_reason": code(fields.get("priority_reason")),
            "reason": code(fields.get("reason")), "real_orders_sent": count(real_orders)}


def scalping_cycle_receipts(rows):
    receipts = []
    for attempt, completed, evaluated, raw in rows:
        fields = payload(raw)
        if not fields:
            continue
        cases = fields.get("variant_results")
        evidence = []
        if isinstance(cases, list):
            for case in cases[:40]:
                case = mapping(case)
                identity = exact_contract(case.get("identity"))
                result = code(case.get("result"))
                if identity and result:
                    evidence.append({"identity": identity, "result": result,
                                     "local_trade_at": clock(case.get("local_trade_at"))})
        receipts.append({"attempted_at": clock(attempt), "completed_at": clock(completed),
                         "reason": code(fields.get("reason")), "priority": code(fields.get("priority_reason")),
                         "prioritized": count(fields.get("prioritized_count")), "with_window": count(fields.get("with_window_count")),
                         "fresh": count(fields.get("fresh_count")), "evaluated": count(evaluated),
                         "outcomes": dict(Counter(case["result"] for case in evidence)),
                         "examples": evidence[:5]})
    return receipts


def fills_metrics(rows, at, installed, gap):
    counters = Counter()
    for family, side, filled in rows:
        moment = instant(filled)
        side = FILL_SIDES.get(side)
        if (moment and installed <= moment <= at and moment.astimezone(ART).date() == at.astimezone(ART).date()
                and code(family) and side is not None):
            counters[f"{family}/{side}"] += 1
    return {"window": "CURRENT_ART_DAY_AND_INSTALLED_RELEASE", "rows_examined": len(rows),
            "tail_limit": TAIL, "tail_limit_reached": len(rows) == TAIL, "reason": gap,
            "observed_by_family_and_side": dict(counters) if not gap else None}


def exact_contract(parts):
    if (isinstance(parts, (list, tuple)) and len(parts) == 5
            and all(isinstance(part, str) and CONTRACT_PART.fullmatch(part) for part in parts)
            and "UNKNOWN" not in parts):
        return tuple(parts)
    return None


def session_ledger(connection, gaps, at, installed):
    midnight = at.astimezone(ART).replace(hour=0, minute=0, second=0, microsecond=0)
    start = max(midnight, installed)
    bounds = (start.isoformat(), at.isoformat())
    fills = read_rows(connection, gaps, "session_fills", """SELECT p.asset_class,f.side,COUNT(*),MAX(f.filled_at)
        FROM paper_fills f LEFT JOIN paper_positions p ON p.paper_id=f.paper_id
        WHERE f.source='PRODUCTION_PAPER'
          AND julianday(f.filled_at) BETWEEN julianday(?) AND julianday(?)
        GROUP BY p.asset_class,f.side""", bounds)
    by_family, unclassified = Counter(), 0
    for family, side, total, _ in fills:
        action = FILL_SIDES.get(side)
        if action and code(family):
            by_family[f"{family}/{action}"] += total
        else:
            unclassified += total
    events = read_rows(connection, gaps, "session_execution_events", """SELECT event_type,COUNT(*)
        FROM paper_events WHERE source='PRODUCTION_PAPER'
          AND event_type IN ('PAPER_FILLED_BUY','PAPER_FILLED_SELL','PAPER_CAUCION_PLACED',
                             'PAPER_CAUCION_MATURED','PAPER_FUTURE_OPEN','PAPER_FUTURE_CLOSE')
          AND julianday(event_at) BETWEEN julianday(?) AND julianday(?)
        GROUP BY event_type""", bounds)
    open_rows = read_rows(connection, gaps, "open_positions", """SELECT asset_class,COUNT(*)
        FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='OPEN'
        GROUP BY asset_class""")
    return {
        "from": start.isoformat(), "through": at.isoformat(), "paper_source": "PRODUCTION_PAPER",
        "fills_state": "NO_VERIFICADO" if "session_fills" in gaps else "OBSERVED",
        "spot_fills_total": sum(row[2] for row in fills) if "session_fills" not in gaps else None,
        "spot_fills_by_family_and_side": dict(by_family) if "session_fills" not in gaps else None,
        "spot_fills_unclassified": unclassified if "session_fills" not in gaps else None,
        "last_fill_at": max((clock(row[3]) for row in fills if clock(row[3])), default=None),
        "spot_open_by_family": {key: total for key, total in open_rows if code(key)}
            if "open_positions" not in gaps else None,
        "execution_events": dict(events) if "session_execution_events" not in gaps else None,
    }


SCOPE_COUNTERS = ("new_events", "new_when_no_slot", "confirmed", "expired_without_pair", "mature_expired_without_pair",
                  "overflow_samples", "pending")


def coverage_scope(record, expected_generation=None):
    record = mapping(record)
    scope_id, generation = record.get("scope_id"), record.get("scope_generation")
    totals = mapping(record.get("scope_totals"))
    started = clock(record.get("scope_started_at"))
    sequence = count(record.get("scope_cycle"))
    values = {key: count(totals.get(key)) for key in SCOPE_COUNTERS}
    if (not isinstance(scope_id, str) or not re.fullmatch(r"[a-f0-9]{32}", scope_id)
            or not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{64}", generation)
            or (expected_generation is not None and generation != expected_generation)
            or not started or not sequence or any(v is None for v in values.values())):
        return None
    return {"scope_id": scope_id, "scope_generation": generation, "scope_started_at": started,
            "scope_cycle": sequence, "scope_totals": values}


def scanner_cycle_summary(started, finished, raw):
    record = payload(raw)
    cycle = mapping(record.get("iol_capacity_cycle"))
    if cycle.get("provider") != "IOL_REST":
        return None
    usage = mapping(record.get("iol_wire_usage"))
    consumers, statuses, endpoints = Counter(), Counter(), Counter()
    for key, total in mapping(usage.get("http_results")).items():
        parts = key.split("/")
        if len(parts) >= 3 and re.fullmatch(r"[a-zA-Z0-9_]{1,32}", parts[0]) and count(total) is not None:
            consumers[parts[0].upper()] += total
            if re.fullmatch(r"[1-5][0-9]{2}", parts[-1]):
                statuses[parts[-1]] += total
                if len(parts) == 3 and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", parts[1]):
                    endpoints[f"{parts[0].upper()}/{parts[1]}/{parts[-1]}"] += total
    budget = mapping(record.get("iol_wire_budget"))
    pairs = []
    pair_rows = cycle.get("pairs")
    pair_rows = pair_rows if isinstance(pair_rows, list) else []
    for pair in pair_rows[:8]:
        if isinstance(pair, list) and len(pair) == 5 and exact_contract(pair[0]):
            pairs.append({"identity": exact_contract(pair[0]), "trade_at": clock(pair[1]),
                          "book_at": clock(pair[2]), "observed_at": clock(pair[3]),
                          "same_gateway_as_cycle": pair[4] == cycle.get("generation")})
    coverage = mapping(record.get("iol_trade_coverage"))
    provenance = mapping(record.get("paper_family_scan"))
    events = mapping(cycle.get("sampled_ws_events"))
    event_counts = {key: count(events[key]) for key in ("scope_cycle", "new_events", "new_when_no_slot", "confirmed",
                    "expired_without_pair", "mature_expired_without_pair", "pending", "untracked_on_reset",
                    "overflow_samples") if key in events}
    return {"started_at": clock(started), "finished_at": clock(finished),
            "source_sha": provenance.get("source_sha") if REVISION.fullmatch(str(provenance.get("source_sha"))) else None,
            "source_tree": provenance.get("source_tree") if REVISION.fullmatch(str(provenance.get("source_tree"))) else None,
            "gateway_generation": cycle.get("generation") if re.fullmatch(r"[0-9a-f]{64}", str(cycle.get("generation"))) else None,
            "ws_frames": {key: count(coverage.get(key)) for key in ("accepted_trade_frames_total", "accepted_quote_frames_total")
                          if key in coverage},
            "owner_rate_budget": rate_snapshot(budget),
            "sampled_ws_events": {"status": code(events.get("status")), "scope_started_at": clock(events.get("scope_started_at")),
                                  **event_counts, "cumulative_scope": coverage_scope(events, cycle.get("generation")),
                                  "closed_scope": coverage_scope(events.get("closed_scope"))} if events else None,
            "reason": code(record.get("opening_hold_reason")), "complete": cycle.get("complete") is True,
            "pair_count": len(pair_rows), "pair_sample": pairs,
            "capacity_plan": {key: count(value) for key, value in mapping(cycle.get("budget")).items()
                              if key in {"calls_per_minute", "scanner_batch_limit", "planned_exit_calls",
                                         "planned_auth_calls", "planned_collector_calls", "batches_per_minute",
                                         "scanner_calls_per_instrument"}},
            "capacity_evidence": {key: count(cycle[key]) for key in
                 ("wire_attempts", "rate_limited_attempts", "scanner_asset_reuses_total") if key in cycle},
            "authenticated": cycle.get("authenticated") is True, "subscribed": cycle.get("subscribed") is True,
            "counts": {key: value for key, value in mapping(record.get("observation_counts")).items()
                       if re.fullmatch(r"[a-z_]{1,48}", key) and count(value) is not None},
            "budget": {key: count(budget.get(key)) for key in ("capacity_per_minute", "used_last_minute",
                       "reserved_exit", "reserved_auth", "available_non_exit", "available_scanner", "collector_slots_per_minute")},
            "wire_consumers_last_minute": dict(consumers), "wire_statuses_last_minute": dict(statuses),
            "wire_endpoints_last_minute": dict(endpoints),
            "wire_last_second": count(usage.get("attempts_last_second"))}


def historical_scanner_cycles(connection, gaps, cuts):
    from rc6_dynamic_universe.iol_capacity import read_cycles, safe_iol_capacity

    samples = []
    for cut in cuts:
        # The table is indexed by id. Scan only recent row headers; materialize
        # raw detail only for the three selected ids. Receipt clocks stay in UTC.
        rows = read_rows(connection, gaps, "scanner_cycle_cuts", """SELECT started_at,finished_at,detail
            FROM universe_cycle_metrics WHERE id IN (SELECT id FROM universe_cycle_metrics
                WHERE id > (SELECT COALESCE(MAX(id),0)-2048 FROM universe_cycle_metrics)
                  AND julianday(finished_at)<=julianday(?) ORDER BY id DESC LIMIT 3) ORDER BY id""", (cut,))
        # The installed legacy decoder merges the rate-control window attached to
        # each physical row before evaluating it. Both queries see the same transaction.
        receipts = []
        if len(rows) == 3:
            try:
                receipts = read_cycles(connection, through=instant(cut))
            except sqlite3.Error:
                gaps["scanner_cut_canonical_read"] = "SQLITE_SAMPLE_UNAVAILABLE"
        bound = (len(rows) == len(receipts) == 3 and all((item.get("started_at"), item.get("finished_at")) == row[:2]
                                                       for item, row in zip(receipts, rows)))
        decision = (safe_iol_capacity(receipts, as_of=instant(cut)) if bound else
                    {"status": "NO_VERIFICADO", "safe_limit": 0, "reason_codes": ["HISTORICAL_CUT_ROWS_UNAVAILABLE"]})
        summaries = [item for row in rows if (item := scanner_cycle_summary(*row))]
        samples.append({"as_of": cut, "evaluation": "HISTORICAL_REPLAY_AT_RECORDED_CUT", "canonical_rows_match": bound, "state": code(decision.get("status")),
                        "safe_limit": count(decision.get("safe_limit")), "input_sha256": sha256(json.dumps(receipts,
                            sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                        "reasons": [code(reason) for reason in decision.get("reason_codes", [])], "cycles": summaries,
                        "physical_sources": sorted({item["source_sha"] for item in summaries if item["source_sha"]})})
    return samples


def release_cycle_coverage(database, installed, at, source, tree):
    """Read bounded scalar evidence for the installed release and expose coverage gaps."""
    limit = 128
    counter_keys = ("new_events", "new_when_no_slot", "confirmed", "expired_without_pair", "mature_expired_without_pair",
                    "untracked_on_reset", "overflow_samples")
    result = {"source_sha": source, "source_tree": tree, "installed_at": installed.isoformat(),
              "as_of": at.isoformat(), "row_limit": limit, "state": "OBSERVED", "cycles": [],
              "unknown_or_other_source": 0, "window_reaches_install": False}
    from rc6_dynamic_universe.iol_capacity import read_cycles, safe_iol_capacity

    deadline = monotonic() + 2.0
    cohort = []
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.15)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
            headers = db.execute("""SELECT id,started_at,finished_at FROM universe_cycle_metrics
                WHERE id > (SELECT COALESCE(MAX(id),0)-2048 FROM universe_cycle_metrics)
                  AND julianday(finished_at)<=julianday(?) ORDER BY id DESC LIMIT ?""", (at.isoformat(), limit + 1)).fetchall()
            oldest = instant(headers[-1][2]) if headers else None
            result["window_reaches_install"] = bool(oldest and oldest <= installed)
            for cycle_id, started, finished in reversed(headers[:limit]):
                start, end = instant(started), instant(finished)
                if not start or not end or not installed <= start <= end <= at:
                    continue
                if monotonic() >= deadline:
                    raise TimeoutError
                raw = db.execute("SELECT CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END "
                                 "FROM universe_cycle_metrics WHERE id=?", (cycle_id,)).fetchone()
                data = payload(raw[0])
                ownership, cycle = mapping(data.get("paper_family_scan")), mapping(data.get("iol_capacity_cycle"))
                if ownership.get("source_sha") != source or ownership.get("source_tree") != tree:
                    result["unknown_or_other_source"] += 1
                    cohort.clear()
                    continue
                cohort = [*cohort[-2:], (started, finished)]
                decoded = read_cycles(db, through=end) if len(cohort) == 3 else []
                verified_rows = [(item.get("started_at"), item.get("finished_at")) for item in decoded] == cohort
                verdict = (safe_iol_capacity(decoded, as_of=end) if verified_rows else
                           {"status": "NO_VERIFICADO", "safe_limit": 0, "reason_codes": ["RELEASE_COHORT_INCOMPLETE"]})
                plan, counts = mapping(cycle.get("budget")), mapping(data.get("observation_counts"))
                sampled = mapping(cycle.get("sampled_ws_events"))
                generation = cycle.get("generation")
                rate = rate_snapshot(mapping(data.get("iol_wire_budget")))
                wire = mapping(data.get("iol_wire_usage"))
                latencies = [wire.get(key) for key in ("latency_ms_p50", "latency_ms_p95")]
                result["cycles"].append({"start": start.isoformat(), "end": end.isoformat(),
                    "generation": generation if re.fullmatch(r"[0-9a-f]{64}", str(generation)) else None,
                    "scope_started_at": clock(sampled.get("scope_started_at")), "seq": count(sampled.get("scope_cycle")),
                    "cumulative_scope": coverage_scope(sampled, generation), "closed_scope": coverage_scope(sampled.get("closed_scope")),
                    "selected": count(counts.get("selected")), "dispatched": count(counts.get("instruments_dispatched")),
                    "scanner_batch_limit": count(plan.get("scanner_batch_limit")), "protected_exit": count(plan.get("planned_exit_calls")),
                    "capacity_replay": {"state": code(verdict.get("status")), "limit": count(verdict.get("safe_limit")),
                                        "reasons": [code(c) for c in verdict.get("reason_codes", [])]},
                    "status": code(sampled.get("status")), "counters": [count(sampled.get(key)) for key in counter_keys],
                    "pending": count(sampled.get("pending")), "paired_observations": len(cycle["pairs"])
                        if isinstance(cycle.get("pairs"), list) else None, "rate_mode": rate["rate_mode"],
                    "rate_limit": rate["capacity_per_minute"], "rate_reason": rate["rate_reason"],
                    "wire_http_p50_p95_ms": [value if type(value) in (int, float) and 0 <= value < 3600000 else None
                                             for value in latencies],
                    "observed_ws_trades": count(mapping(data.get("iol_trade_coverage")).get("accepted_trade_frames_total"))})
    except (sqlite3.Error, TimeoutError, OSError):
        result.update(state="PARTIAL", reason="RELEASE_CYCLE_QUERY_BUDGET_OR_READ_UNAVAILABLE")
    rows = result.pop("cycles")
    columns = ("start", "end", "generation", "scope_started_at", "seq", "status", "counters", "pending",
               "paired_observations", "rate_mode", "rate_limit", "rate_reason", "observed_ws_trades", "wire_http_p50_p95_ms",
               "cumulative_scope", "closed_scope", "selected", "dispatched", "scanner_batch_limit", "protected_exit", "capacity_replay")
    result["counter_columns"] = counter_keys
    result["trace"] = packed_trace(columns, [[row[key] for key in columns] for row in rows])
    result["range"] = [rows[0]["start"], rows[-1]["end"]] if rows else []
    return result


def retained_scalping_capacity(root, installed, through, source, tree, cuts):
    """Project actual release-bound SHADOW publications from a bounded quarter-hour journal."""
    from rc6_dynamic_universe.common import digest
    from rc6_shadow_runtime.persistence import EvidenceFiles

    def quarter(at):
        return at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)

    # Read the explicit regression cuts first. The recent interval is capped so
    # a later, out-of-session audit never walks the complete seven-day archive.
    times = [value for cut in cuts if (value := instant(cut)) and installed <= value <= through]
    end = quarter(through)
    times.extend(end - timedelta(minutes=15 * offset) for offset in range(12)
                 if end - timedelta(minutes=15 * (offset-1)) > installed)
    paths, rows, gaps, invalid = set(), {}, [], 0
    deadline = monotonic() + 2.0
    for moment in times:
        for zone in (timezone.utc, ART):
            local = moment.astimezone(zone)
            key = local.weekday(), local.hour * 4 + local.minute // 15
            if key in paths:
                continue
            if monotonic() >= deadline:
                gaps.append("SHADOW_RECEIPT_QUERY_BUDGET")
                break
            paths.add(key)
            try:
                store = EvidenceFiles(root / f"live-receipts-{key[0]}", payload_limit=2*1024**2)
                envelope = store.read(f"quarter-{key[1]:02}.json.gz") or {}
                if not envelope:
                    continue
                if envelope.get("schema") != "rc6.live-selection-receipts.v1" or not isinstance(envelope.get("entries"), list):
                    raise ValueError
                for item in envelope["entries"]:
                    if not isinstance(item, dict) or (item.get("source_sha"), item.get("source_tree")) != (source, tree):
                        continue
                    observed = instant(item.get("as_of"))
                    if not observed or not installed <= observed <= through:
                        continue
                    fingerprint = item.get("receipt_sha256")
                    if fingerprint != digest({k: v for k, v in item.items() if k != "receipt_sha256"}):
                        invalid += 1
                        continue
                    plan = mapping(mapping(item.get("plans")).get("SCALPING"))
                    cap = mapping(plan.get("capacity"))
                    if not isinstance(cap.get("reason_codes"), list):
                        invalid += 1
                        continue
                    rows[fingerprint] = [clock(item["as_of"]), code(item.get("phase")), code(cap.get("status")),
                        [code(reason) for reason in cap["reason_codes"]], count(cap.get("safe_limit")),
                        count(plan.get("retained_total")), count(plan.get("evaluated")), fingerprint]
            except (OSError, ValueError, TypeError, AttributeError):
                gaps.append("SHADOW_RECEIPT_JOURNAL_UNAVAILABLE")
        if "SHADOW_RECEIPT_QUERY_BUDGET" in gaps:
            break
    ordered = sorted(rows.values(), key=lambda row: instant(row[0]))
    return {"source_sha": source, "source_tree": tree, "from": installed.isoformat(), "through": through.isoformat(),
            "state": "PARTIAL" if gaps or invalid else "OBSERVED" if ordered else "NO_VERIFICADO",
            "scope": "RETAINED_SCALPING_PUBLICATIONS", "quarter_files_checked": len(paths),
            "invalid_receipts": invalid, "gaps": sorted(set(gaps)),
            "trace": packed_trace(("as_of", "phase", "capacity_state", "reasons", "safe_limit",
                                   "retained_plan_variants", "evaluated_plan_variants", "receipt_sha256"), ordered)}


def wheel_metrics(connection, gaps, at, gateway, scalping, observer_detail, cycle_cuts):
    from rc6_iol_intraday import inputs, read_windows
    from rc6_signal_contracts import event_window_contract

    cycles = [item for row in gateway if (item := scanner_cycle_summary(*row))]
    detail = payload(scalping[0][7]) if scalping else {}
    observed = detail.get("evaluated")
    observed = observed if isinstance(observed, list) else []
    identities = list(dict.fromkeys(key for raw in observed if (key := exact_contract(raw))))[:6]
    cut = instant(scalping[0][1]) if scalping else None
    windows = []
    if identities and cut and cut <= at:
        try:
            persisted = read_windows(connection, cut, identities=identities)
            for key in identities:
                window = persisted.get(key)
                points, _ = inputs(window)
                verdict = event_window_contract(points, cut)
                windows.append({"identity": key, "state": "OBSERVED" if window else "NO_VERIFICADO",
                                "source_events": count(verdict["samples"]),
                                "span_seconds": verdict["observed_span_seconds"],
                                "reason": code(verdict["reason_code"]) or ("CONFIRMED" if verdict["passed"] else None),
                                "passed": verdict["passed"],
                                "last_trade_at": window["fresh_trade_at"].isoformat() if window else None})
        except (sqlite3.Error, TypeError, ValueError):
            gaps["scalping_exact"] = "SCALPING_WINDOW_READ_UNAVAILABLE"
    bars = read_rows(connection, gaps, "candle_resolution_sample", """SELECT s.identity_json,v.bar_end,v.known_at,v.body_json
        FROM (SELECT series_id,bar_end,known_at,body_json FROM candle_versions ORDER BY id DESC LIMIT 256) v
        JOIN candle_series s ON s.series_id=v.series_id""")
    first = {}
    for series, end, known, raw in bars:
        key = payload(series)
        resolution = key.get("resolution")
        if resolution in {"1m", "5m"} and resolution not in first:
            first[resolution] = {"identity": exact_contract([key.get(k) for k in
                ("symbol","asset_class","market","currency","settlement")]), "bar_end": clock(end),
                "known_at": clock(known), "quality": code(payload(raw).get("quality")),
                "source": code(key.get("source")), "source_rows_examined": len(bars)}
    notifications = read_rows(connection, gaps, "iol_hold_alerts", """SELECT kind,state,created_at,sent_at,body
        FROM paper_notification_outbox ORDER BY id DESC LIMIT 64""")
    related = []
    for kind, state, created, sent, message in notifications:
        body = str(message).casefold()
        message_at = instant(created)
        if (message_at and message_at.astimezone(ART).date() == at.astimezone(ART).date()
                and "iol" in body and any(word in body for word in ("hold","pausa","suspend","bloque"))):
            related.append({"kind": code(kind), "delivery_state": code(state), "created_at": clock(created),
                            "sent_at": clock(sent), "mentions_verification": "verific" in body})
            if len(related) == 5:
                break
    return {"scanner_cycles": cycles, "cycle_cuts": historical_scanner_cycles(connection, gaps, cycle_cuts),
            "observer_reason": code(str(observer_detail).split(":", 1)[0]),
            "scalping_exact_windows": windows, "scalping_heartbeat_cutoff": cut.isoformat() if cut else None,
            "scalping_identities_examined": len(identities), "latest_candle_by_resolution_in_tail": first,
            "iol_hold_notifications": related, "notification_rows_examined": len(notifications)}


ADMISSION_PROBE = """import json,os,sys
from datetime import datetime
sys.path.insert(0,'/app')
from rc6_paper_admission_gate import admission_status
moment, source = sys.argv[1:3]
identity = os.environ.get('POROTA_BUILD_SHA') == source
provider = os.environ.get('POROTA_RC6_MARKET_PROVIDER')
allowed, reason = admission_status(now=datetime.fromisoformat(moment), candidate_sha=source)
print(json.dumps({'source_bound':identity,'provider':provider,'allowed':allowed,'reason':reason,
    'fixed_income_iol_policy_configured':bool(os.environ.get('POROTA_FI_IOL_MARKET_POLICY_SHA256'))}))
"""


def inspect_admission(manager, current, at):
    from scripts.porota_rootless_host import Hold

    try:
        cid = current["roles"]["observer"]
        if not re.fullmatch(r"[a-f0-9]{64}", cid):
            return {"state": "NO_VERIFICADO", "reason": "OBSERVER_ADMISSION_TARGET_UNVERIFIED"}
        output = manager.docker.call("container", "exec", cid, "python", "-I", "-B",
                                     "-c", ADMISSION_PROBE, at.isoformat(), current["source_sha"], timeout=6)
        gate = json.loads(output)
        if gate.get("source_bound") is True and gate.get("provider") == "IOL_REST" and type(gate.get("allowed")) is bool:
            return {"state": "GO" if gate["allowed"] else "HOLD", "reason": code(gate.get("reason")),
                    "fixed_income_iol_policy_configured": gate.get("fixed_income_iol_policy_configured") is True}
    except (Hold, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return {"state": "NO_VERIFICADO", "reason": "ADMISSION_PROBE_UNAVAILABLE"}


def database_metrics(database, at, installed, *, wheel=False, cycle_cuts=()):
    gaps = {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.4)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        deadline = monotonic() + 2.0
        connection.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
        ready = connection.execute("PRAGMA query_only").fetchone() == (1,)
        require(ready and connection.execute("SELECT 1").fetchone() == (1,), "OBSERVER_SQLITE_READ_UNVERIFIED")
        observer = connection.execute("""SELECT mode,real_orders_sent,process_state,session_state,heartbeat_at,
            last_market_data_at,detail FROM observer_state WHERE id=1""").fetchone()
        require(observer and observer[0] == "PRODUCTION_PAPER" and type(observer[1]) is int and observer[1] == 0,
                "OBSERVER_PAPER_SAFETY_UNVERIFIED")
        scalping = read_rows(connection, gaps, "scalping", """SELECT state,heartbeat_at,selected,successful,
            confirmed_identities,candidates,real_orders_sent,detail FROM intraday_scalping_worker_state WHERE id=1""")
        candles = read_rows(connection, gaps, "candles", "SELECT state,heartbeat_at,cursor FROM candle_worker_state WHERE id=1")
        candle_last = read_rows(connection, gaps, "candle_tail", "SELECT id,bar_end,known_at FROM candle_versions ORDER BY id DESC LIMIT 1")
        gateway = read_rows(connection, gaps, "gateway", "SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 5" if wheel
                            else "SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1")
        quote = read_rows(connection, gaps, "market_snapshot", """SELECT metadata_source,observed_at,trade_at,book_at,symbol,asset_class,market,currency,settlement
            FROM market_snapshots ORDER BY id DESC LIMIT 1""")
        workers = {}
        for role, table in (("exit_reader", "paper_exit_reader_state"), ("cauciones", "paper_caucion_cash_sweep_state"),
                            ("notifications", "paper_notification_worker"), ("supervisor", "paper_supervisor_state")):
            row = read_rows(connection, gaps, role, f"SELECT state,heartbeat_at FROM {table} WHERE id=1")
            workers[role] = {"state": code(row[0][0]), "heartbeat_at": clock(row[0][1])} if row else None
        fills = read_rows(connection, gaps, "paper_fills", f"""SELECT p.asset_class,f.side,f.filled_at
            FROM (SELECT paper_id,side,filled_at FROM paper_fills WHERE source = 'PRODUCTION_PAPER'
                  ORDER BY id DESC LIMIT {TAIL}) f
            LEFT JOIN paper_positions p ON p.paper_id=f.paper_id""")
        ledger = session_ledger(connection, gaps, at, installed)
        introspection = wheel_metrics(connection, gaps, at, gateway, scalping, observer[6], cycle_cuts) if wheel else None

    return {"query_only": ready, "mode": observer[0], "real_orders_sent": observer[1],
            "observer": {"state": code(observer[2]), "session": code(observer[3]), "heartbeat_at": clock(observer[4]),
                         "last_market_data_at": clock(observer[5])},
            "scalping": scalping_metrics(scalping), "gateway": scanner_metrics(gateway), "workers": workers,
            "candles": {"state": code(candles[0][0]) if candles else None, "heartbeat_at": clock(candles[0][1]) if candles else None,
                        "cursor": count(candles[0][2]) if candles else None,
                        "latest_revision": count(candle_last[0][0]) if candle_last else None,
                        "latest_bar_end": clock(candle_last[0][1]) if candle_last else None,
                        "latest_known_at": clock(candle_last[0][2]) if candle_last else None},
            "last_quote": {"source": code(quote[0][0]), "observed_at": clock(quote[0][1]), "trade_at": clock(quote[0][2]),
                           "book_at": clock(quote[0][3]), "identity": exact_contract(quote[0][4:])} if quote else None,
            "paper_fills": fills_metrics(fills, at, installed, gaps.get("paper_fills")),
            "session_ledger": ledger, "wheel_introspection": introspection, "query_gaps": gaps}


def locate_installed_source():
    uid = os.getuid()
    require(uid == os.geteuid() > 0, "SOURCE_CUSTODY_REQUIRED")
    state = Path(pwd.getpwuid(uid).pw_dir) / ".local/state/porota-rc6"
    marker = state / "current.json"
    require(not any(p.is_symlink() for p in (state, *state.parents)), "SOURCE_CUSTODY_REQUIRED")
    fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and not info.st_mode & 0o077 and info.st_size <= 131072, "SOURCE_CUSTODY_REQUIRED")
        candidate = json.loads(stream.read(131073)).get("source_sha", "")
    require(isinstance(candidate, str) and REVISION.fullmatch(candidate), "SOURCE_CUSTODY_REQUIRED")
    source = state / "releases" / candidate / "source"
    for directory in (state, source.parent.parent, source.parent, source):
        require(not directory.is_symlink(), "SOURCE_CUSTODY_REQUIRED")
        info = directory.stat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022,
                "SOURCE_CUSTODY_REQUIRED")
    return candidate, source


def shadow_failure_metadata(database):
    """Read the durable first failure without opening the pack or report."""
    from rc6_shadow_runtime.cold_audit import Directory, IDENT, _manifest
    from rc6_shadow_runtime.persistence import EvidenceFiles
    from scripts.porota_rootless_host import no_alias

    def epoch_clock(value):
        if type(value) not in (int, float):
            return None
        try:
            return datetime.fromtimestamp(value, timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            return None

    try:
        root = no_alias(database.parent / "artifacts" / database.name / "dynamic-shadow")
        with Directory(EvidenceFiles(root)) as folder:
            queue = mapping(folder.read("queue.json"))
            if queue.get("state") != "FAILED":
                summary = {"state": code(queue.get("state")), "reason": "NO_FAILED_COLD_QUEUE_OBSERVED"}
                if queue.get("state") in {"PENDING", "COMPLETE"}:
                    manifest = _manifest(folder, queue)
                    summary.update(snapshot_id=manifest["snapshot_id"],
                                   source_as_of=clock(manifest.get("source_as_of")),
                                   pack_bytes=count(manifest.get("pack_bytes")))
                    if queue["state"] == "COMPLETE":
                        receipt = mapping(folder.read("receipt-" + manifest["snapshot_id"] + ".json"))
                        require(receipt.get("state") == "COMPLETE"
                                and receipt.get("manifest_sha256") == queue["manifest_sha256"],
                                "SHADOW_COLD_COMPLETE_RECEIPT_MISMATCH")
                        summary["completed_at"] = epoch_clock(receipt.get("completed_at"))
                        summary["sealed_at"] = epoch_clock(manifest.get("sealed_at"))
                        for name in ("wall_seconds", "cpu_seconds"):
                            value = receipt.get(name)
                            if type(value) in (int, float) and 0 <= value <= 30:
                                summary[name] = round(value, 4)
                return summary
            snapshot = queue.get("snapshot_id")
            if not isinstance(snapshot, str) or not IDENT.fullmatch(snapshot):
                raise ValueError("SHADOW_COLD_SNAPSHOT_ID")
            manifest = _manifest(folder, queue)
            failure = mapping(folder.read("receipt-" + snapshot + ".json"))
            require(failure.get("state") == "FAILED" and failure.get("snapshot_id") == snapshot
                    and failure.get("manifest_sha256") == queue["manifest_sha256"], "SHADOW_FIRST_FAILURE_BINDING")
            failed_at = epoch_clock(failure.get("failed_at"))
            deadline_at = epoch_clock(manifest.get("deadline_at"))
            sealed_at = epoch_clock(manifest.get("sealed_at"))
            require(failed_at and deadline_at and sealed_at, "SHADOW_FIRST_FAILURE_CLOCKS_UNVERIFIED")
            failed_epoch = failure["failed_at"]
            timing = ("CLOCK_REGRESSED" if failed_epoch < manifest["sealed_at"] else
                      "EXPIRED" if failed_epoch > manifest["deadline_at"] else "WITHIN_WINDOW")
            return {"state": "FAILED", "snapshot_id": snapshot, "manifest_sha256": queue["manifest_sha256"],
                    "first_failure_at": failed_at, "source_as_of": clock(manifest.get("source_as_of")),
                    "sealed_at": sealed_at, "deadline_at": deadline_at, "deadline_comparison": timing,
                    "error_code": code(failure.get("error_code")), "error_phase": code(failure.get("error_phase")),
                    "pack_bytes": count(manifest.get("pack_bytes"))}
    except FileNotFoundError:
        return {"state": "NO_VERIFICADO", "reason": "SHADOW_COLD_QUEUE_NOT_PUBLISHED"}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"state": "NO_VERIFICADO", "reason": code(str(exc)) or "SHADOW_FIRST_FAILURE_UNAVAILABLE"}


def history_read_metadata(database):
    """Use the prior persisted EOD and cursor with a bounded read-only SQLite query."""
    from scripts.porota_rootless_host import no_alias

    try:
        path = no_alias(database.parent.parent / "market_history.db")
        gaps = {}
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as connection:
            connection.execute("PRAGMA query_only=ON")
            deadline = monotonic() + 0.25
            connection.set_progress_handler(lambda: int(monotonic() > deadline), 250)
            daily = read_rows(connection, gaps, "local_eod", """SELECT session, known_at,
                    CASE WHEN length(CAST(body_json AS BLOB)) <= 65536 THEN body_json END
                FROM history_local_daily_v1 ORDER BY session DESC, known_at DESC LIMIT 5""")
            cursor = read_rows(connection, gaps, "local_eod_cursor",
                               "SELECT state,as_of FROM local_eod_cursor_v1 LIMIT 2")
        return {"state": "OBSERVED" if daily else "NO_VERIFICADO",
                "rows": [{"session": session if isinstance(session, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", session) else None,
                          "known_at": clock(known_at), "quality": code(payload(body).get("quality"))}
                         for session, known_at, body in daily],
                "cursor": [{"state": code(state), "as_of": clock(as_of)} for state, as_of in cursor],
                "gaps": gaps}
    except (OSError, ValueError, sqlite3.Error):
        return {"state": "NO_VERIFICADO", "reason": "HISTORICAL_DATABASE_READ_UNAVAILABLE"}


ENGINE_FAMILIES = frozenset({
    "ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES",
    "OPCIONES", "FUTUROS", "CAUCIONES", "FCI", "INDICES",
})
FOCUS = frozenset({"A3", "A3C", "A3D", "AAL", "AL35", "GD35", "AL30", "YPFD", "PAMP", "SH",
                   "42986", "55496", "71090", "71092", "81153", "81377", "81662"})


def decision_identity(key):
    if not isinstance(key, str):
        return None
    fields = key.split(":", 7)
    if len(fields) < 7 or fields[2] not in ENGINE_FAMILIES:
        return None
    _, symbol, family, first, second, third = fields[:6]
    market, currency, settlement = (first, second, third) if fields[0] == "SCALPING" else (third, second, first)
    return exact_contract((symbol, family, market, currency, settlement))


def motor_codes(reason):
    if not isinstance(reason, str):
        return ()
    # Only stable identifiers, never free-form exception text or raw features.
    return tuple(tag for tag in re.split(r"[:; ,]+", reason)[:12] if code(tag)
                 and ("_" in tag or tag == "HOLD"))


def packed_trace(columns, rows):
    # Compress projected fields to respect the existing host receipt bound.
    raw = json.dumps(rows, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return {"columns": columns, "count": len(rows), "encoding": "gzip+base64+json",
            "data": base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")}


def compact_comparison_details(runtime):
    """Keep the complete ancillary evidence in the existing bounded physical receipt."""
    engine = runtime.get("engine_audit") or {}
    secondary = {key: engine.pop(key) for key in ("catalog_ready_variants", "observed_example_variants",
                 "scalping_iol_cycle_receipts", "latest_scanner_cycles", "operational_faults", "spot_fill_trace")
                 if key in engine}
    probes = runtime.get("wheel_introspection") or {}
    pairs = {}
    for batch in [probes.get("scanner_cycles", []), *(cut.get("cycles", []) for cut in probes.get("cycle_cuts", []))]:
        for row in batch:
            if "pair_sample" in row:
                pairs[row["finished_at"]] = row.pop("pair_sample")
    fields = {"engine": secondary, "scanner_pair_samples_by_finished_at": pairs}
    if len(json.dumps(runtime).encode()) > 105000:
        control = runtime.get("market_latency_path", {}).get("local_control", {})
        if "samples" in control:
            fields["physical_owner_samples"] = control.pop("samples")
    encoded = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    runtime["ancillary_evidence"] = {"encoding": "gzip+base64+json", "decoded_bytes": len(encoded),
              "decoded_sha256": sha256(encoded).hexdigest(),
              "data": base64.b64encode(gzip.compress(encoded, mtime=0)).decode("ascii")}


def rate_snapshot(budget):
    """Fields from the physical Gateway snapshot; absent values have no defaults."""
    reasons = {"INITIAL_PROFILE", "PACED_DEMAND_AND_SUCCESSFUL_SERVICE", "PENDING_WS_CONFIRMATIONS",
               "MEASURED_SERVICE_LATENCY", "TRANSPORT_OR_SERVER_ERROR", "HTTP_429", "FIXED_CONFIGURATION"}
    interval = budget.get("min_interval_seconds")
    window = mapping(budget.get("last_rate_window"))
    service_ms = window.get("mean_service_ms")
    return {"rate_mode": budget.get("rate_mode") if budget.get("rate_mode") in ("AUTO", "FIXED") else None,
            "rate_reason": budget.get("rate_reason") if budget.get("rate_reason") in reasons else None,
            "initial_calls_per_minute": count(budget.get("initial_calls_per_minute")),
            "capacity_per_minute": count(budget.get("capacity_per_minute")),
            "rate_changes_total": count(budget.get("rate_changes_total")),
            "last_rate_window": {**{k: count(window.get(k)) for k in ("successful_reads", "paced_successful_reads",
                                "unfunded_ws_read_demand", "before_per_minute", "after_per_minute")}, "mean_service_ms":
                                service_ms if type(service_ms) in (int, float) and 0 <= service_ms < 3600000 else None} if window else None,
            "min_interval_seconds": interval if type(interval) in (int, float) and 0 < interval <= 3600 else None}


def numeric_budget(values):
    if not values:
        return {"state": "UNSET"}
    if values == ["AUTO"]:
        return {"state": "AUTO"}
    if len(values) == 1 and isinstance(values[0], str) and re.fullmatch(r"[1-9][0-9]{0,5}", values[0]):
        return {"state": "EXPLICIT", "calls_per_minute": int(values[0])}
    return {"state": "INVALID_OR_AMBIGUOUS"}


def read_budget_override(inspect):
    from scripts.porota_rootless_host import Hold, no_alias, parse_env, read_regular

    key = "POROTA_IOL_READS_PER_MINUTE"
    env = mapping(inspect.get("Config")).get("Env")
    runtime = (numeric_budget([entry.partition("=")[2] for entry in env
                               if isinstance(entry, str) and entry.startswith(key + "=")])
               if isinstance(env, list) else {"state": "UNAVAILABLE"})
    # Use the same parser and no-alias file validation as the deployed host.
    # Only the validated selector leaves the host. All other settings remain private.
    try:
        config = parse_env(read_regular(no_alias(ROOT / ".env")).decode("utf-8"))
        host = numeric_budget([config[key]] if key in config else [])
    except (Hold, OSError, UnicodeError, ValueError):
        host = {"state": "UNAVAILABLE"}
    origin = ("HOST_CONFIGURATION" if host == runtime and host["state"] in {"EXPLICIT", "AUTO"} else
              "RELEASE_DEFAULT" if host["state"] == "UNSET" and runtime["state"] in {"EXPLICIT", "AUTO"} else
              "UNVERIFIED")
    return {**runtime, "host_override": host, "origin": origin}



def audit_engines(database, at):
    from bu_instrument_catalog import iol_spot_catalog

    gaps = {}
    audit_start = at.astimezone(ART).replace(hour=10, minute=30, second=0, microsecond=0)
    limit = 2048
    recent_start = max(audit_start, at - timedelta(minutes=15))
    recent_bounds = (recent_start.astimezone(timezone.utc).isoformat(timespec="microseconds"),
                     at.astimezone(timezone.utc).isoformat(timespec="microseconds"))
    deadline = monotonic() + 2.5

    class ReadOnlyStore:
        path = database

        def connect(self):
            db = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.15)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda: int(monotonic() > deadline), 500)
            return db

    with closing(ReadOnlyStore().connect()) as db:
        db.execute("BEGIN")
        decisions = read_rows(db, gaps, "motor_decisions", """SELECT d.decision_key,d.decided_at,d.action,
            SUBSTR(d.reason,1,144),CASE WHEN LENGTH(d.features_json)<=65536 AND json_valid(d.features_json)
                THEN json_extract(d.features_json,'$.reason_code') END,
            CASE WHEN LENGTH(d.features_json)<=65536 AND json_valid(d.features_json)
                THEN json_extract(d.features_json,'$.pre_signal_rejection') END,
            g.final_result,SUBSTR(g.reason,1,144),g.technical_gate,g.ai_gate,g.patrimonial_gate,
             d.symbol,CASE WHEN LENGTH(g.detail_json)<=65536 AND json_valid(g.detail_json)
                 THEN json_extract(g.detail_json,'$.reason_code') END
            FROM (SELECT * FROM paper_decisions WHERE source='PRODUCTION_PAPER' ORDER BY id DESC LIMIT ?) d
            LEFT JOIN trade_gate_evaluations g USING(decision_key) ORDER BY d.id DESC""", (limit,))
        cycle_bounds = (audit_start.astimezone(timezone.utc).isoformat(timespec="microseconds"),
                        at.isoformat(timespec="microseconds"))
        scope_cycles = read_rows(db, gaps, "scalping_session_totals", """
            SELECT COUNT(*), COALESCE(SUM(evaluated_count),0), MIN(attempted_at),
                   MAX(completed_at), COALESCE(SUM(CASE WHEN length(CAST(detail AS BLOB))<=32768
                       AND json_valid(detail) THEN json_type(detail,'$.variant_results')='array' ELSE 0 END),0),
                   COALESCE(SUM(attempted_at>=?),0)
            FROM intraday_scalping_iol_cycles WHERE attempted_at>=? AND attempted_at<=?""", (recent_bounds[0], *cycle_bounds))
        # When event-driven cadence creates many cycles, keep the entire day's
        # counts in minute buckets. The physical JSON budget remains bounded.
        bucketed = bool(scope_cycles and scope_cycles[0][0] > 1024)
        if bucketed:
            timeline_columns = ("minute_utc", "cycles", "evaluated")
            cycle_timeline = read_rows(db, gaps, "scalping_cycle_timeline", """SELECT substr(attempted_at,1,16),
                COUNT(*), COALESCE(SUM(evaluated_count),0) FROM intraday_scalping_iol_cycles
                WHERE attempted_at>=? AND attempted_at<=? GROUP BY 1 ORDER BY 1""", cycle_bounds)
            timeline_count = sum(n for _, n, _ in cycle_timeline)
        else:
            timeline_columns = ("attempted_at", "completed_at", "evaluated")
            cycle_timeline = read_rows(db, gaps, "scalping_cycle_timeline", """SELECT attempted_at,completed_at,evaluated_count
                FROM intraday_scalping_iol_cycles WHERE attempted_at>=? AND attempted_at<=? ORDER BY attempted_at""", cycle_bounds)
            timeline_count = len(cycle_timeline)
        scalp_cycles = read_rows(db, gaps, "scalping_iol_cycle_receipts", """
            SELECT attempted_at,completed_at,evaluated_count,
                CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END
            FROM intraday_scalping_iol_cycles WHERE attempted_at>=? AND attempted_at<=?
            ORDER BY attempted_at DESC LIMIT 24""", recent_bounds)
        scope_vetoes = read_rows(db, gaps, "scalping_session_outcomes", """
            SELECT json_extract(v.value,'$.result'),COUNT(*)
            FROM intraday_scalping_iol_cycles c,
                 json_each(CASE WHEN length(CAST(c.detail AS BLOB))<=32768 AND json_valid(c.detail)
                     THEN c.detail ELSE '{}' END,'$.variant_results') v
            WHERE c.attempted_at>=? AND c.attempted_at<=? AND v.type='object'
            GROUP BY 1""", cycle_bounds)
        census = read_rows(db, gaps, "motor_catalog_counts", """SELECT instrument_type,status,can_simulate,COUNT(*)
            FROM candidate_identity_v2 GROUP BY instrument_type,status,can_simulate""")
        ready = read_rows(db, gaps, "motor_catalog_ready", """SELECT ticker,instrument_type,market,currency,settlement
            FROM candidate_identity_v2 WHERE status='AVAILABLE' AND can_simulate=1 ORDER BY instrument_type,ticker LIMIT 24""")
        cases = read_rows(db, gaps, "motor_exact_catalog", """SELECT c.ticker,c.instrument_type,c.market,c.currency,
            c.settlement,c.capability,c.status,c.settlement_source,p.can_simulate,p.status,SUBSTR(p.detail,1,240)
            FROM financial_instrument_catalog c LEFT JOIN candidate_identity_v2 p
            USING(ticker,instrument_type,market,currency,settlement)
            WHERE c.ticker IN (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) AND c.settlement='A-24HS' AND c.market='BYMA'
            ORDER BY c.instrument_type,c.ticker,c.currency LIMIT 50""", tuple(sorted(FOCUS)))
        caucion = read_rows(db, gaps, "motor_caucion_state", """SELECT state,code,heartbeat_at
            FROM paper_caucion_cash_sweep_state WHERE id=1""")
        cycles = read_rows(db, gaps, "motor_cycles", """SELECT eligible_total,selected_count,successful_count,
            failed_count,started_at,finished_at,detail
            FROM universe_cycle_metrics ORDER BY id DESC LIMIT 7""")
        events = read_rows(db, gaps, "motor_events", """SELECT event_type,COUNT(*)
            FROM paper_events WHERE source='PRODUCTION_PAPER'
            AND event_type IN ('SCALPING_PAPER_FILLED_BUY','ECONOMIC_GATE_UNSUPPORTED','ECONOMIC_GATE_BINDING',
            'DATA_REJECTED','DATA_ERROR','PAPER_FUTURE_OPEN','PAPER_FUTURE_CLOSE','FCI_PAPER_OPEN',
            'IOL_CANDLE_TRADE_SAMPLE_HOLD','AI_VETO_PAPER','PAPER_CAUCION_PLACED')
            AND julianday(event_at) BETWEEN julianday(?) AND julianday(?) GROUP BY 1""",
            (audit_start.isoformat(), at.isoformat()))
        recent_faults = read_rows(db, gaps, "recent_operational_faults", """SELECT event_at,event_type,SUBSTR(detail,1,160)
            FROM paper_events WHERE source='PRODUCTION_PAPER' AND event_type IN
              ('DATA_ERROR','DATA_REJECTED','IOL_CANDLE_TRADE_SAMPLE_HOLD','IOL_GATEWAY_REATTACH_REQUIRED')
              AND julianday(event_at) BETWEEN julianday(?) AND julianday(?)
            ORDER BY id DESC LIMIT 513""", recent_bounds)
        fill_rows = read_rows(db, gaps, "session_fill_details", """SELECT f.filled_at,f.side,p.symbol,p.asset_class,
            p.market,p.currency,p.settlement FROM paper_fills f LEFT JOIN paper_positions p USING(paper_id)
            WHERE f.source='PRODUCTION_PAPER' AND julianday(f.filled_at) BETWEEN julianday(?) AND julianday(?)
            ORDER BY f.id DESC LIMIT 513""", (audit_start.isoformat(), at.isoformat()))

    deadline = monotonic() + 4.0
    try:
        catalog = iol_spot_catalog(ReadOnlyStore(), now=at, include_contracts=True)
    except (sqlite3.Error, TypeError, KeyError, ValueError) as exc:
        catalog = None
        gaps["iol_catalog"] = code(getattr(exc, "sqlite_errorname", "")) or type(exc).__name__.upper()
        if isinstance(exc, KeyError) and exc.args and exc.args[0] in {"last_seen_at", "metadata_json", "status", "source"}:
            gaps["iol_catalog_missing_field"] = exc.args[0]

    in_session, trace_rows = [], []
    oldest = None
    for (key, decision_at, action, reason, reason_code, rejected, final, gate_reason, technical, ai, risk,
         symbol, gate_code) in decisions:
        stamp = instant(decision_at)
        if stamp is None or stamp > at:
            continue
        oldest = min(stamp, oldest) if oldest else stamp
        if stamp < audit_start:
            continue
        variant = decision_identity(key)
        family = variant[1] if variant else "UNCLASSIFIED"
        tag_source = (code(gate_code) or gate_reason) if final else (code(reason_code) or reason)
        tags = motor_codes(tag_source)
        if not tags:
            msg = str(tag_source or "").lower()
            for prefix, label in (("historial", "HISTORY_GATE"), ("muestras", "SIGNAL_SAMPLE_GATE"),
                                  ("economía no evaluable", "ECONOMICS_UNEVALUABLE"),
                                  ("gemini no disponible", "AI_UNAVAILABLE")):
                if msg.startswith(prefix):
                    tags = (label,)
                    break
        stage = "GATE" if final else "PRE_SIGNAL" if rejected == 1 else "DECISION"
        strategy = "SCALPING" if key.startswith("SCALPING:") else "NATIVE"
        why = tags[-1] if tags else "REASON_CODE_NOT_PUBLISHED"
        in_session.append((family, strategy, stage, code(action), code(final), why, stamp.isoformat(), variant))
        ticker = symbol if isinstance(symbol, str) and CONTRACT_PART.fullmatch(symbol) else None
        trace_rows.append((stamp.isoformat(), variant, ticker, strategy, stage, code(action), code(final), why,
                           code(technical), code(ai), code(risk)))

    fault_rows = []
    safe_exceptions = {"OperationalError", "IntegrityError", "ValueError", "TypeError", "OSError", "ArithmeticError"}
    for event_at, event_type, detail in recent_faults[:512]:
        label, sep, reason = (detail or "").partition(": ")
        ticker = label if sep and CONTRACT_PART.fullmatch(label) else None
        stable = reason if sep else label
        why = stable if stable in safe_exceptions else code(stable)
        fault_rows.append((clock(event_at), code(event_type), ticker, why or "REASON_CODE_NOT_PUBLISHED"))
    fills = [
        (clock(filled_at), FILL_SIDES.get(side), exact_contract((ticker, family, market, currency, settlement)),
         ticker if isinstance(ticker, str) and CONTRACT_PART.fullmatch(ticker) else None, code(family))
        for filled_at, side, ticker, family, market, currency, settlement in fill_rows[:512]
    ]
    summaries = {}
    for family in sorted({r[0] for r in in_session}):
        rows = [x for x in in_session if x[0] == family]
        actions = Counter(f"{strategy}/{action}" for _, strategy, _, action, _, _, _, _ in rows)
        gate_outcomes = Counter(f"{final}/{why}" for _, _, _, _, final, why, _, _ in rows if final)
        grouped = Counter((stage, why) for _, _, stage, _, _, why, _, _ in rows)
        samples = []
        for (stage, why), total in grouped.most_common(8):
            bucket = [r for r in rows if r[2] == stage and r[5] == why]
            exact = next((r[7] for r in bucket if r[7] and r[7][0] in FOCUS), bucket[0][7])
            samples.append({"stage": stage, "why": why, "count": total, "identity_example": exact,
                            "first_at": min(r[6] for r in bucket), "last_at": max(r[6] for r in bucket)})
        summaries[family] = {"records": len(rows), "actions": dict(actions), "gates": dict(gate_outcomes),
                             "observed_reasons": samples}

    stages = []
    for eligible, selected, ok, failed, started, finished, detail in cycles:
        info = payload(detail)
        plan = mapping(info.get("active_plan"))
        scopes = plan.get("read_scopes")
        by_family = Counter()
        if isinstance(scopes, list):
            for scope in scopes[:64]:
                key = exact_contract(mapping(scope).get("identity"))
                if key:
                    by_family[key[1]] += 1
        stages.append({"started_at": clock(started), "finished_at": clock(finished),
                       "eligible": count(eligible), "selected": count(selected), "received": count(ok),
                       "failed": count(failed), "families_selected": dict(by_family),
                       "catalog_status": code(plan.get("catalog_status")),
                       "opening_hold_reason": code(info.get("opening_hold_reason")),
                       "priority": {k: code(plan.get(k)) for k in (
                           "iol_priority_source", "iol_priority_reason", "priority_source", "priority_reason")}})
    catalog_rows = []
    for *raw_key, capability, stat, settlement_source, allowed, status, reason in cases:
        key = exact_contract(raw_key)
        # Preserve unresolved currency as a catalog row, never as an exact identity.
        if key is None and raw_key[3] == "UNKNOWN":
            key = tuple(raw_key)
        if key:
            catalog_rows.append({"identity": key, "capability": code(capability),
                "catalog_status": code(stat), "settlement_source": code(settlement_source),
                "ledger_status": code(status), "can_simulate": allowed if allowed in (0, 1) else None,
                "reasons": motor_codes(reason), "in_iol_scanner_catalog": (key in catalog) if catalog is not None else None})
    return {"scope_start": audit_start.isoformat(), "limit": limit, "decisions_examined": len(decisions),
            "full_session_decisions": "motor_decisions" not in gaps and
                                      (len(decisions) < limit or oldest is not None and oldest < audit_start),
            "decisions_by_family": summaries,
             "decision_trace": packed_trace(("at", "identity", "ticker", "strategy", "stage", "action",
                                               "gate_result", "reason", "technical", "ai", "risk"), trace_rows),
             "operational_faults": {**packed_trace(("at", "event_type", "ticker", "reason"), fault_rows),
                                    "since": recent_start.isoformat(), "truncated": len(recent_faults) > 512},
             "spot_fill_trace": {**packed_trace(("at", "side", "identity", "ticker", "family"), fills),
                                 "truncated": len(fill_rows) > 512},
            "catalog_counts": [{"family": family, "state": code(status), "can_simulate": count(allowed), "count": total}
                               for family, status, allowed, total in census if family in ENGINE_FAMILIES],
            "catalog_ready_variants": [key for row in ready if (key := exact_contract(tuple(row)))],
            "observed_example_variants": catalog_rows,
            "iol_scanner_eligibility": dict(Counter(key[1] for key in catalog)) if catalog is not None else None,
            "latest_scanner_cycles": stages,
            "scalping_cycle_timeline": {**packed_trace(timeline_columns, [tuple(row) for row in cycle_timeline]),
                "resolution": "MINUTE" if bucketed else "CYCLE", "cycles_represented": timeline_count,
                "from": cycle_bounds[0], "through": cycle_bounds[1],
                "matches_session_count": bool(scope_cycles and "scalping_cycle_timeline" not in gaps
                                              and timeline_count == scope_cycles[0][0])},
            "scalping_recent_detail_scope": {"from": recent_bounds[0], "through": recent_bounds[1],
                "limit": 24, "retained_in_window": count(scope_cycles[0][5]) if scope_cycles else None,
                "rows_read": len(scalp_cycles)},
            "scalping_iol_cycle_receipts": scalping_cycle_receipts(scalp_cycles),
            "scalping_session_totals": ({"cycles": count(scope_cycles[0][0]),
                "evaluated": count(scope_cycles[0][1]), "first_attempted_at": clock(scope_cycles[0][2]),
                "last_completed_at": clock(scope_cycles[0][3]), "cycles_with_detail": count(scope_cycles[0][4]),
                "outcomes": {code(reason) or "UNCLASSIFIED": total for reason,total in scope_vetoes}}
                if scope_cycles else None),
            "cauciones": [{"state": code(state), "reason": code(reason), "heartbeat_at": clock(beat)}
                          for state, reason, beat in caucion],
            "session_events": {event: n for event, n in events if code(event)}, "gaps": gaps}


def replay_temporal_input(raw, raw_lineage, variant, quote_at, why):
    """Replay event selection on the original exact PIT vector, without an order."""
    if why not in {"SIGNAL_EVENT_SPAN_INSUFFICIENT", "SIGNAL_EVENT_INTERVAL_TOO_SHORT"}:
        return None
    try:
        inputs = raw
        contract = inputs["temporal_contract"]
        samples = inputs["price_samples"]
        if (not variant or inputs["price_sample_status"] != "NATIVE_EXACT_VECTOR"
                or contract["reason_code"] != why or len(samples) != inputs["samples"]
                or not 3 <= len(samples) <= 256):
            return "SIGNAL_VECTOR_NOT_ATTESTED"
        lineage = raw_lineage
        as_of = instant(inputs.get("available_at"))
        signaled = instant(lineage.get("signal_at"))
        decided = instant(lineage.get("decision_at"))
        if not as_of or not signaled or not decided or lineage.get("clock_mode") != "NATIVE":
            return "SIGNAL_DECISION_CLOCK_NOT_PERSISTED"
        if not quote_at <= as_of <= signaled <= decided:
            return "SIGNAL_VECTOR_PIT_INVALID"
        clocks = []
        for row in samples:
            if tuple(row[k] for k in ("symbol", "asset_class", "market", "currency", "settlement")) != variant:
                return "SIGNAL_VECTOR_IDENTITY_MISMATCH"
            source, received, known = (instant(row[k]) for k in ("source_at", "received_at", "known_at"))
            if not source or not received or not known or not source <= received <= known <= as_of:
                return "SIGNAL_VECTOR_PIT_INVALID"
            clocks.append(source)
        floor = contract["safety_floor_seconds_per_interval"]
        maximum = contract["maximum_gap_seconds"]
        required = max(contract["minimum_samples"], contract["scored_event_count"])
        if (type(floor) is not int or floor != 60 or not isinstance(maximum, (int, float))
                or type(required) is not int or not 3 <= required <= 256
                or any(a >= b for a, b in zip(clocks, clocks[1:]))):
            return "SIGNAL_TEMPORAL_CONTRACT_INVALID"
        if (as_of - clocks[-1]).total_seconds() > maximum:
            return "SIGNAL_SOURCE_STALE"
        from rc6_signal_contracts import spaced_event_indices

        found = spaced_event_indices(clocks, required, minimum_gap_seconds=floor,
                                     maximum_gap_seconds=maximum)
        return "SPACED_VECTOR_ADVANCES_TO_SIGNAL" if found else "SPACED_VECTOR_STILL_HOLD"
    except ImportError:
        return "SIGNAL_REPLAY_IMPLEMENTATION_UNAVAILABLE"
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return "SIGNAL_VECTOR_NOT_PERSISTED"


def census_window(spec, requested_at, at):
    session = spec.get("session")
    require(isinstance(session, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", session),
            "SESSION_AUDIT_DATE_INVALID")
    try:
        since = datetime.combine(date.fromisoformat(session), datetime.min.time(), ART)
    except ValueError as exc:
        raise ValueError("SESSION_AUDIT_DATE_INVALID") from exc
    require(since + timedelta(hours=17) <= requested_at <= at, "SESSION_AUDIT_NOT_CLOSED_AT_REQUEST")
    through = min(at, since + timedelta(days=1)).astimezone(ART)
    return since, through


def census_release_cuts(spec, requested_at):
    rows = spec.get("release_cuts", [])
    require(isinstance(rows, list) and len(rows) <= 8, "SESSION_AUDIT_RELEASE_CUT_INVALID")
    cuts = []
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"number", "started_at", "observed_at", "artifact_id"},
                "SESSION_AUDIT_RELEASE_CUT_INVALID")
        start, observed = instant(row["started_at"]), instant(row["observed_at"])
        require(type(row["number"]) is int and row["number"] > 0
                and type(row["artifact_id"]) is int and row["artifact_id"] > 0
                and start is not None and observed is not None and start <= observed <= requested_at
                and (not cuts or (start > cuts[-1][2] and row["number"] > cuts[-1][0])),
                "SESSION_AUDIT_RELEASE_CUT_INVALID")
        cuts.append((row["number"], start, observed, row["artifact_id"]))
    return cuts


def census_id_range(spec):
    row = spec.get("decision_ids")
    if row is not None:
        require(isinstance(row, dict) and set(row) == {"first", "last", "artifact_id"}
                and all(type(value) is int and 0 < value < 2**63 for value in row.values())
                and row["first"] <= row["last"], "SESSION_AUDIT_ID_RANGE_INVALID")
    return row


DECISION_SCOPE_SECONDS = 10.0
DECISION_SCOPE_PAGE_ROWS = 1024
DECISION_SCOPE_MAX_PAGES = 256


def physical_paper_decision_scope(connection, since, through):
    """Count the authoritative decision clock in the caller's single read snapshot."""
    started = monotonic()
    deadline = started + DECISION_SCOPE_SECONDS
    bounds = (since.isoformat(), through.isoformat())
    local_sql = ("source='PRODUCTION_PAPER' AND julianday(decided_at)>=julianday(?) "
                 "AND julianday(decided_at)<julianday(?)")
    coverage = {"budget_seconds": DECISION_SCOPE_SECONDS, "page_size": DECISION_SCOPE_PAGE_ROWS,
                "max_pages": DECISION_SCOPE_MAX_PAGES, "pages": 0, "rows_examined": 0,
                "id_bounds": None, "unverified_id_ranges": None, "scans": {}}
    result = {"basis": "PIT_SEEDED_PRIMARY_KEY_RANGE", "errors": {}, "id_coverage": coverage,
              "first": None, "last": None, "rows_within_span": None, "without_any_pit_inside": None,
              "global_sql_count": None, "globally_complete": False}
    own_snapshot = not connection.in_transaction
    if own_snapshot:
        connection.execute("BEGIN")

    def scalar(name, sql, args, seconds):
        cutoff = min(deadline, monotonic() + seconds)
        connection.set_progress_handler(lambda: int(monotonic() >= cutoff), 500)
        try:
            return tuple(connection.execute(sql, args).fetchone())
        except sqlite3.Error as error:
            result["errors"][name] = getattr(error, "sqlite_errorname", None) or "SQL_UNAVAILABLE"
            return None

    def scan(name, low, high, *, backwards, check_pit):
        # Start against the seed. Completed pages then form a contiguous extension
        # of its proven span even when a later page is interrupted or IDs are sparse.
        metrics = {"pages": 0, "rows_examined": 0, "matches": 0, "first": None, "last": None,
                   "without_pit": 0 if check_pit else None}
        coverage["scans"][name] = metrics
        direction = "DESC" if backwards else "ASC"
        match = ("""CASE WHEN EXISTS (SELECT 1 FROM decision_evidence_snapshots e
                    WHERE e.decision_key=d.decision_key) THEN 1 ELSE 2 END""" if check_pit else "1")
        sql = f"""SELECT d.id, CASE WHEN {local_sql} THEN {match} ELSE 0 END
                  FROM paper_decisions d WHERE d.id BETWEEN ? AND ?
                  ORDER BY d.id {direction} LIMIT ?"""
        connection.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
        while low <= high:
            if monotonic() >= deadline or coverage["pages"] >= DECISION_SCOPE_MAX_PAGES:
                result["errors"][name] = "TOTAL_TIME_LIMIT" if monotonic() >= deadline else "TOTAL_PAGE_LIMIT"
                break
            try:
                rows = connection.execute(sql, (*bounds, low, high, DECISION_SCOPE_PAGE_ROWS)).fetchall()
            except sqlite3.Error as error:
                result["errors"][name] = getattr(error, "sqlite_errorname", None) or "SQL_UNAVAILABLE"
                break
            coverage["pages"] += 1
            metrics["pages"] += 1
            coverage["rows_examined"] += len(rows)
            metrics["rows_examined"] += len(rows)
            for row_id, matched in rows:
                if matched:
                    metrics["matches"] += 1
                    if metrics["first"] is None:
                        metrics["first"] = metrics["last"] = row_id
                    else:
                        metrics["first"] = min(metrics["first"], row_id)
                        metrics["last"] = max(metrics["last"], row_id)
                    if matched == 2:
                        metrics["without_pit"] += 1
            if len(rows) < DECISION_SCOPE_PAGE_ROWS:
                return metrics
            if backwards:
                high = rows[-1][0] - 1
            else:
                low = rows[-1][0] + 1
        if low <= high:
            coverage["unverified_id_ranges"].append({"scope": name, "first": low, "last": high})
        return metrics

    try:
        # Each endpoint is a single primary-key seek. MIN and MAX in a single
        # aggregate could scan the ledger just to discover its extent.
        limits = scalar("id_bounds", """SELECT
            (SELECT id FROM paper_decisions ORDER BY id LIMIT 1),
            (SELECT id FROM paper_decisions ORDER BY id DESC LIMIT 1)""", (), 0.5)
        result["indexed_linked"] = None
        if limits is None:
            return result
        low, high = limits
        coverage["id_bounds"] = list(limits)
        coverage["unverified_id_ranges"] = []
        if low is None:
            result.update(rows_within_span=0, global_sql_count=0, globally_complete=True)
            return result

        low_date = (since.date() - timedelta(days=1)).isoformat()
        high_date = (through.date() + timedelta(days=2)).isoformat()
        seeds = scalar("pit_seed", """SELECT COUNT(*),MIN(d.id),MAX(d.id)
            FROM decision_evidence_snapshots e INDEXED BY idx_decision_evidence_captured
            CROSS JOIN paper_decisions d ON d.decision_key=e.decision_key
            WHERE e.captured_at>=? AND e.captured_at<? AND d.source='PRODUCTION_PAPER'
            AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)""",
            (low_date, high_date, *bounds), 2.5)
        result["indexed_linked"] = seeds[0] if seeds else None
        if not seeds or seeds[1] is None:
            all_rows = scan("full_scan", low, high, backwards=False, check_pit=False)
            complete = not coverage["unverified_id_ranges"]
            result.update(first=all_rows["first"], last=all_rows["last"], globally_complete=complete,
                          rows_within_span=all_rows["matches"] if complete or all_rows["matches"] else None,
                          global_sql_count=all_rows["matches"] if complete else None)
            return result

        _, first, last = seeds
        inside = scalar("inside_span", """SELECT COUNT(*),COUNT(CASE WHEN NOT EXISTS
            (SELECT 1 FROM decision_evidence_snapshots e WHERE e.decision_key=d.decision_key) THEN 1 END)
            FROM paper_decisions d WHERE d.id BETWEEN ? AND ? AND """ + local_sql, (first, last, *bounds), 2.2)
        if inside is None:
            coverage["unverified_id_ranges"].append({"scope": "inside_span", "first": first, "last": last})
        # Certify the short recent tail before spending the remainder on older history.
        right = scan("after_seed", last + 1, high, backwards=False, check_pit=True)
        left = scan("before_seed", low, first - 1, backwards=True, check_pit=True)
        within = inside[0] + left["matches"] + right["matches"] if inside is not None else None
        complete = not coverage["unverified_id_ranges"]
        result.update(first=left["first"] if left["first"] is not None else first,
                      last=right["last"] if right["last"] is not None else last,
                      rows_within_span=within, globally_complete=complete, global_sql_count=within if complete else None,
                      without_any_pit_inside=(inside[1] + left["without_pit"] + right["without_pit"]
                                              if inside is not None else None),
                      before_seed_observed=left["matches"] if "before_seed" not in result["errors"] else None,
                      after_seed_observed=right["matches"] if "after_seed" not in result["errors"] else None)
        return result
    finally:
        connection.set_progress_handler(None, 0)
        if own_snapshot:
            connection.rollback()
        coverage["elapsed_ms"] = round((monotonic() - started) * 1000, 3)


def closed_session_audit(database, at, requested_at, spec):
    """Reconcile an explicit ART date and verified temporal release cuts in one SQL snapshot."""
    since, through = census_window(spec, requested_at, at)
    cuts = census_release_cuts(spec, requested_at)
    requested_ids = census_id_range(spec)
    bounds = (since.isoformat(), through.isoformat())
    gaps, ledger, trace = {}, {}, []
    cap, page = 4608, 192
    replay, clocks, by_reason = Counter(), Counter(), Counter()
    boundaries = [(stamp, label) for number, start, observed, _ in reversed(cuts)
                  for stamp, label in ((observed, str(number)), (start, f"TRANSITION_{number}"))]
    query = """SELECT d.id,d.decision_key,d.decided_at,d.action,SUBSTR(d.reason,1,144),
             g.final_result,e.payload_sha256 IS NOT NULL,g.technical_gate,g.ai_gate,g.patrimonial_gate,
             CASE WHEN length(d.features_json)<=65536 THEN d.features_json END, SUBSTR(g.reason,1,144)
        FROM paper_decisions d LEFT JOIN trade_gate_evaluations g USING(decision_key)
        LEFT JOIN decision_evidence_snapshots e USING(decision_key)
        WHERE d.id>? AND d.id<=? AND d.source='PRODUCTION_PAPER'
          AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
        ORDER BY d.id LIMIT ?"""
    ledgers = {
        "spot_fills": ("paper_fills f LEFT JOIN paper_positions p USING(paper_id)", "f.filled_at",
                       "COALESCE(p.asset_class,'ORPHANED'),f.side,f.source"),
        "spot_entries": ("paper_positions", "opened_at", "asset_class,status,source"),
        "spot_exits": ("paper_positions", "closed_at", "asset_class,status,source"),
        "futures_open": ("paper_future_positions", "opened_at", "status,'FUTUROS','NATIVE'"),
        "futures_close": ("paper_future_positions", "closed_at", "status,'FUTUROS','NATIVE'"),
        "cauciones_place": ("paper_cauciones", "opened_at", "status,'CAUCIONES',source"),
        "cauciones_settle": ("paper_cauciones", "settled_at", "status,'CAUCIONES',source"),
        "family_events": ("paper_family_lifecycle_events", "occurred_at", "family,to_state,'NATIVE'"),
        "execution_events": ("""paper_events INDEXED BY idx_shadow_event_type_at_jd""", "event_at", "event_type,'EVENT',source"),
        "standalone_gates": ("trade_gate_evaluations", "evaluated_at", "final_result,technical_gate,patrimonial_gate"),
        "pit_snapshots": ("decision_evidence_snapshots", "captured_at", "'CAPTURED','PIT','NATIVE'"),
    }
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        require(db.execute("PRAGMA query_only").fetchone() == (1,), "SESSION_QUERY_ONLY_REQUIRED")
        overall_deadline = monotonic() + 18
        deadline = monotonic() + 2.5
        db.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
        scope = physical_paper_decision_scope(db, since, through)
        # The helper owns independent read deadlines. Restore the per-page budget here.
        db.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
        total = scope["global_sql_count"]
        within = scope["rows_within_span"]
        first_id, last_session_id = scope["first"], scope["last"]
        if total is None:
            gaps["decision_denominator"] = "GLOBAL_DECISION_DENOMINATOR_UNVERIFIED"
        if requested_ids and first_id is not None and not (requested_ids["first"] <= first_id <= last_session_id <= requested_ids["last"]):
            gaps["requested_decision_ids"] = "SESSION_AUDIT_ID_RANGE_DOES_NOT_COVER_SQL_SESSION"
        if first_id is None and total is None and requested_ids:
            first_id, last_session_id = requested_ids["first"], requested_ids["last"]
        last_id = first_id - 1 if first_id is not None else None
        examined, pages = 0, 0
        while last_id is not None and examined <= cap:
            deadline = min(overall_deadline, monotonic() + 0.8)
            try:
                rows = db.execute(query, (last_id, last_session_id, *bounds, page)).fetchall()
            except sqlite3.Error as error:
                gaps["decision_pages"] = code(getattr(error, "sqlite_errorname", None)) or "SQLITE_SAMPLE_UNAVAILABLE"
                break
            if not rows:
                break
            pages += 1
            examined += len(rows)
            for pid, key, raw_at, action, reason, final, evidence, technical, ai, risk, features_json, gate_reason in rows:
                features = payload(features_json)
                reason_code = features.get("reason_code")
                pre_signal = features.get("pre_signal_rejection")
                inputs = mapping(features.get("entry_signal_inputs"))
                lineage = mapping(features.get("performance_lineage"))
                stamp, variant = instant(raw_at), decision_identity(key)
                if stamp is None:
                    clocks["INVALID_DECISION_CLOCK"] += 1
                    continue
                segment = next((label for cut, label in boundaries if stamp >= cut), "RELEASE_UNATTRIBUTED")
                strategy = "SCALPING" if key.startswith("SCALPING:") else "NATIVE"
                stage = "GATE" if final else "PRE_SIGNAL" if pre_signal == 1 else "DECISION"
                if reason_code == "PRE_SIGNAL_OR_DATA_HOLD_UNMAPPED":
                    reason_code = None
                tags = motor_codes(gate_reason if final else code(reason_code) or reason)
                why = tags[-1] if tags else "REASON_CODE_NOT_PUBLISHED"
                outcome = replay_temporal_input(inputs, lineage, variant, stamp, why)
                if outcome:
                    replay[outcome] += 1
                decision_stamp = clock(lineage.get("decision_at"))
                by_reason[(segment, variant[1] if variant else "UNCLASSIFIED", why)] += 1
                trace.append((pid, stamp.isoformat(), decision_stamp, segment, variant, strategy, stage, code(action),
                              code(final), why, bool(evidence), code(technical), code(ai), code(risk), outcome))
            last_id = rows[-1][0]
            if len(rows) < page:
                break
        for name, (table, field, projection) in ledgers.items():
            deadline = monotonic() + 0.8
            filters, extra = "", ()
            if name == "execution_events":
                filters = """AND event_type IN ('PAPER_FILLED_BUY','PAPER_FILLED_SELL',
                    'SCALPING_PAPER_FILLED_BUY','PAPER_CAUCION_PLACED','PAPER_CAUCION_MATURED',
                    'PAPER_FUTURE_OPEN','PAPER_FUTURE_CLOSE','FCI_PAPER_OPEN','FCI_PAPER_REDEEM',
                    'DATA_ERROR','DATA_REJECTED','IOL_CANDLE_TRADE_SAMPLE_HOLD','PAPER_ADMISSION_HOLD',
                    'ECONOMIC_GATE_UNSUPPORTED','ECONOMIC_GATE_BINDING')"""
            if name == "pit_snapshots":
                filters = "AND captured_at>=? AND captured_at<?"
                extra = ((since - timedelta(days=1)).date().isoformat(),
                         (through + timedelta(days=2)).date().isoformat())
            # Bound each table separately so a SQL error or a long scan does not hide the remaining ledgers.
            segment_sql = "'RELEASE_UNATTRIBUTED'"
            if boundaries:
                clauses = " ".join(f"WHEN julianday({field})>=julianday(?) THEN ?" for _ in boundaries)
                segment_sql = f"CASE {clauses} ELSE {segment_sql} END"
            cut_args = tuple(value for stamp, label in boundaries for value in (stamp.isoformat(), label))
            rows = read_rows(db, gaps, name, f"""SELECT {segment_sql},
                {projection},COUNT(*) FROM {table}
                WHERE julianday({field})>=julianday(?) AND julianday({field})<julianday(?) {filters}
                GROUP BY 1,2,3,4 LIMIT 512""",
                (*cut_args, *bounds, *extra))
            if len(rows) == 512:
                gaps[name] = "LEDGER_GROUP_LIMIT"
            ledger[name] = [[segment, code(kind), code(state), code(source), total]
                            for segment, kind, state, source, total in rows] if name not in gaps else None
    if within is not None and examined != within:
        gaps.setdefault("decision_pages", "VERIFIED_DECISION_SPAN_COUNT_MISMATCH")
    if examined > cap:
        gaps["decision_export"] = "SESSION_AUDIT_ROW_LIMIT"
    if clocks:
        gaps["decision_clocks"] = "SESSION_AUDIT_UNPARSEABLE_DECISION_CLOCK"
    trace = trace[:cap]
    columns = ("id", "quote_at", "decision_at", "segment", "identity", "strategy", "stage", "action",
               "gate_result", "reason", "pit_snapshot", "technical", "ai", "risk", "spacing_replay")
    packed = packed_trace(columns, trace)
    if len(packed["data"]) > 87000:
        gaps["decision_export"] = "HOST_RECEIPT_BYTE_LIMIT"
        packed = {**packed_trace(columns, []), "projected_rows": len(trace)}
    return {"session": spec["session"], "requested_at_art": requested_at.astimezone(ART).isoformat(),
            "requested_at_utc": requested_at.astimezone(timezone.utc).isoformat(),
            "from": bounds[0], "through_exclusive": bounds[1],
            "from_utc": since.astimezone(timezone.utc).isoformat(),
            "through_exclusive_utc": through.astimezone(timezone.utc).isoformat(),
            "release_cuts": spec.get("release_cuts", []), "requested_decision_ids": requested_ids,
            "sql_decision_ids": [first_id, last_session_id] if first_id is not None else None,
            "decision_scope": scope,
            "sql_decisions": total, "decision_rows_examined": examined, "page_size": page, "pages": pages,
            "decision_export_truncated": "decision_export" in gaps,
            "decision_trace": packed, "missing_clock": dict(clocks),
            "decision_counts": [[*key, total] for key, total in sorted(by_reason.items())],
            "session_ledgers": ledger, "retained_spacing_replay": dict(replay), "gaps": gaps}


def specialized_session_audit(database, at, installed, *, session=None):
    """Read the independent scalping and contract ledgers plus the report used by the UI."""
    from scripts.porota_rootless_host import Hold, no_alias, read_regular

    since = datetime.combine(session, datetime.min.time(), ART) if session else datetime(2026, 11, 30, tzinfo=ART)
    until = min(at, since + timedelta(days=1))
    bounds = since.isoformat(), until.isoformat()
    gaps, scalping, snap_groups, cauciones, attempts = {}, [], Counter(), Counter(), []
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        deadline = monotonic() + 2
        db.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
        rows = read_rows(db, gaps, "scalping_candidates", """SELECT
            evaluated_at,symbol,asset_class,market,currency,settlement,action,points,SUBSTR(reason,1,112)
            FROM scalping_candidates INDEXED BY idx_shadow_candidate_evaluated_jd
            WHERE julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?)
            ORDER BY julianday(evaluated_at),id LIMIT 4097""", bounds)
        if len(rows) > 4096:
            gaps["scalping_candidates"] = "SCALPING_ROW_LIMIT"
        for stamp, symbol, family, market, currency, settlement, action, points, reason in rows[:4096]:
            key = exact_contract((symbol, family, market, currency, settlement))
            actual_why = code(reason) or next(iter(motor_codes(reason)), None)
            scalping.append((clock(stamp), key, code(action), count(points), actual_why))
        deadline = monotonic() + 1
        rows = read_rows(db, gaps, "snapshot_keys", """SELECT decision_key,schema_version
            FROM decision_evidence_snapshots WHERE captured_at>=? AND captured_at<?
                AND julianday(captured_at)>=julianday(?) AND julianday(captured_at)<julianday(?)
            LIMIT 10001""", ((since - timedelta(days=1)).date().isoformat(),
                              (until + timedelta(days=2)).date().isoformat(), *bounds))
        if len(rows) > 10000:
            gaps["snapshot_keys"] = "SNAPSHOT_KEY_LIMIT"
        for key, _ in rows[:10000]:
            prefix = key.partition(":")[0].upper().replace("-", "_")
            snap_groups[code(prefix) or "OTHER"] += 1
        deadline = monotonic() + 1
        rows = read_rows(db, gaps, "caucion_attempts", """SELECT status,code,COUNT(*),MIN(evaluated_at),MAX(evaluated_at)
            FROM paper_caucion_cash_sweep_attempts
            WHERE julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?)
            GROUP BY status,code""", bounds)
        for status, reason, total, first_at, last_at in rows:
            key = code(status) or "UNTYPED", code(reason) or "UNTYPED"
            cauciones[key] += total
            attempts.append({"state": key[0], "reason": key[1], "count": total,
                             "first_at": clock(first_at), "last_at": clock(last_at)})

    report = database.parent / "artifacts" / database.name / "reports" / "decision_evidence_counterfactual_latest.json"
    profiles = {}
    try:
        payload = json.loads(read_regular(no_alias(report), 128 * 1024))
        require(payload.get("compact_projection") is True and payload.get("read_only") is True
                and payload.get("real_orders_authorized") is False, "PROFILE_PROJECTION_INVALID")
        published = payload["decisions"]
        require(isinstance(published, list) and len(published) <= 100, "PROFILE_CARDINALITY")
        scope = [row for row in published if (known := instant(mapping(row).get("evidence_at")))
                 and since <= known < until]
        comparisons = Counter()
        for row in scope:
            actual = code(row.get("factual_decision")) or "UNTYPED"
            for profile in (row.get("profiles") or [])[:3]:
                profile = mapping(profile)
                comparisons[(actual, code(profile.get("name")) or "UNTYPED",
                             code(profile.get("state")) or "UNTYPED",
                             code(profile.get("action")) or "UNTYPED")] += 1
        profiles = {"generated_at": clock(payload.get("generated_at")), "published": len(published),
                    "in_scope": len(scope), "comparisons": [[*key, n] for key, n in sorted(comparisons.items())]}
    except Hold as exc:
        gaps["profiles"] = ("PROFILE_PUBLICATION_MISSING" if isinstance(exc.__cause__, FileNotFoundError)
                            else code(str(exc)) or "PROFILE_PROJECTION_UNAVAILABLE")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        gaps["profiles"] = "PROFILE_PROJECTION_UNAVAILABLE_OR_INVALID"
    return {"from": bounds[0], "through_exclusive": bounds[1], "installed": installed.isoformat(),
            "scalping_trace": packed_trace(("at", "identity", "action", "points", "reason"), scalping),
            "snapshots_by_prefix": dict(snap_groups),
            "caucion_attempts": [[*key, n] for key, n in sorted(cauciones.items())],
            "caucion_attempt_clocks": attempts, "published_profiles": profiles, "gaps": gaps}


def source_wheel_audit(database, observer, operator):
    """Only bounded flags and reason codes leave the audited host."""
    from cg_paper_workspace import artifact_root
    from scripts.porota_rootless_host import Hold, parse_env, read_regular

    flags = ("A3_PRIMARY_USER", "A3_PRIMARY_PASSWORD", "POROTA_FI_EVIDENCE_MANIFEST_SHA256",
             "POROTA_FI_IOL_MARKET_POLICY_SHA256", "POROTA_FCI_SETTLEMENT_SIGNER_SHA256",
             "POROTA_FCI_SETTLEMENT_ACCOUNT_SHA256", "PAPER_CAUCION_SWEEP_MODE")
    env = dict(item.split("=", 1) for item in observer["Config"]["Env"] if "=" in item)
    directory = artifact_root(database)
    result = {"observer_bindings_present": {flag: bool(env.get(flag)) for flag in flags},
              "caucion_sweep_active": env.get("PAPER_CAUCION_SWEEP_MODE") == "ACTIVE_PAPER",
              "source_files_present": {
                  "caucion_authority": (operator / "paper-caucion-repo-book-authority-v1.json").is_file(),
                  "caucion_receipt": (directory / "caucion-repo-book-v1.json").is_file(),
                  "fixed_income_manifest_default": (database.parent / "fixed-income-evidence/manifest.json").is_file(),
              }, "caucion_attempts": [], "candles_holds": {}, "gaps": {}}
    try:
        config = parse_env(read_regular(ROOT / ".env").decode("utf-8"))
        result["host_settings_present"] = {flag: bool(config.get(flag)) for flag in flags}
    except (Hold, OSError, ValueError):
        result["gaps"]["host_settings"] = "HOST_SETTINGS_UNAVAILABLE"
    bounds = ("2026-11-30T00:00:00-03:00", "2026-12-01T00:00:00-03:00")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        until = monotonic() + 1.5
        db.set_progress_handler(lambda: int(monotonic() > until), 1000)
        rows = read_rows(db, result["gaps"], "caucion_attempts", """SELECT
             evaluated_at,status,code,substr(result_json,1,16384)
             FROM paper_caucion_cash_sweep_attempts
             WHERE julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?)
             ORDER BY julianday(evaluated_at) LIMIT 129""", bounds)
        if len(rows) > 128:
            result["gaps"]["caucion_attempts"] = "CAUCION_ATTEMPT_LIMIT"
        for at, state, reason, body in rows[:128]:
            reasons = payload(body).get("offer_rejections")
            result["caucion_attempts"].append({"at": clock(at), "status": code(state),
                "code": code(reason), "offer_rejections": [code(item) for item in reasons[:32]]
                if isinstance(reasons, list) else None})
        until = monotonic() + 1.5
        rows = read_rows(db, result["gaps"], "candle_holds", """SELECT event_at,substr(detail,1,1000)
             FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
             WHERE event_type='IOL_CANDLE_TRADE_SAMPLE_HOLD'
             AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?)
             LIMIT 4097""", bounds)
        if len(rows) > 4096:
            result["gaps"]["candle_holds"] = "CANDLE_HOLD_LIMIT"
        cut = datetime.fromisoformat("2026-11-30T19:51:06.110182+00:00")
        classes = {"OperationalError", "IntegrityError", "DatabaseError", "ValueError",
                   "TypeError", "OSError", "ArithmeticError", "InvalidOperation"}
        candle_holds = {"before_227_installation": Counter(), "after_227_installation": Counter()}
        for at, detail in rows[:4096]:
            when = instant(at)
            if when is None:
                result["gaps"]["candle_event_clock"] = "CANDLE_HOLD_CLOCK_INVALID"
                continue
            tag = detail.rpartition(": ")[2] or detail
            reason = code(tag) or (tag if tag in classes else "UNTYPED")
            candle_holds["before_227_installation" if when < cut else "after_227_installation"][reason] += 1
        result["candles_holds"] = candle_holds
        until = monotonic() + 1.5
        rows = read_rows(db, result["gaps"], "catalog", """SELECT instrument_type,status,COUNT(*)
             FROM financial_instrument_catalog
             WHERE instrument_type IN ('CAUCIONES','FCI','FUTUROS')
             GROUP BY instrument_type,status LIMIT 64""")
        result["catalog_counts"] = [[code(family), code(state), total] for family, state, total in rows]
    result["cold_queue"] = shadow_failure_metadata(database)
    return result


def learning_store_receipt(database, at, *, target_session=None):
    """Reconcile the installed PAPER dataset with already-committed learning rows."""
    from cg_paper_workspace import artifact_root
    from rc6_counterfactual_close import DB_NAME, OUTCOMES, PREVIOUS_RULES, PROFILE_LABELS, RULES, _decision_page
    from scripts.porota_rootless_host import Hold, no_alias

    session = target_session or at.astimezone(ART).date().isoformat()
    result = {"session": session, "state": "NO_VERIFICADO"}
    try:
        path = no_alias(artifact_root(database) / "reports" / DB_NAME)
        if not path.is_file():
            return result | {"reason": "LEARNING_STORE_NOT_PUBLISHED"}
        wal = no_alias(Path(str(path) + "-wal"))
        file_before = path.stat()
        require(not wal.exists() or wal.stat().st_size == 0, "LEARNING_WAL_UNCHECKPOINTED")
        meta = database.stat()
        result["bytes"] = file_before.st_size
        deadline = monotonic() + 2
        # A checkpointed, immutable read cannot create SQLite WAL sidecars.
        # Discard the cut if the producer advanced or replaced the file while it was read.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=.2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda: int(monotonic() > deadline), 500)
            db.execute("BEGIN")
            attempt = db.execute("""SELECT session,attempted_at,error FROM attempts
                                    WHERE id=1 AND attempted_at<=?""", (at.isoformat(),)).fetchone()
            if attempt:
                result["attempt"] = {
                    "session": attempt["session"] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", attempt["session"]) else None,
                    "at": clock(attempt["attempted_at"]), "error": code(attempt["error"]),
                    "error_recorded": attempt["error"] is not None,
                }
            rows = db.execute("""SELECT h.id,h.session,h.rules,v.revision,v.manifest,v.completed_at,
                                        v.release_sha,v.inspected,v.decisions,v.auxiliary,v.counts
                                 FROM closures h JOIN close_revisions v ON v.closure_id=h.id AND v.revision=h.revision
                                 WHERE h.source_dev=? AND h.source_inode=? AND h.session<=?
                                       AND h.rules IN (?,?) AND v.completed_at<=?
                                 ORDER BY h.session DESC,h.rules DESC LIMIT 4""",
                              (meta.st_dev, meta.st_ino, session, RULES, PREVIOUS_RULES, at.isoformat())).fetchall()
            result["closures"] = []
            result["reason"] = "LEARNING_V2_FOR_SESSION_NOT_COMMITTED"
            for row in rows:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["session"]):
                    continue
                recorded = mapping(json.loads(row["counts"]))
                totals = {key: count(recorded.get(key)) for key in OUTCOMES}
                manifest = row["manifest"] or ""
                projected = {
                    "session": row["session"], "rules": row["rules"], "revision": count(row["revision"]),
                    "manifest": manifest if re.fullmatch(r"[0-9a-f]{64}", manifest) else None,
                    "completed_at": clock(row["completed_at"]),
                    "release_sha": row["release_sha"] if REVISION.fullmatch(row["release_sha"] or "") else None,
                    "receipts": count(row["inspected"]), "decisions": count(row["decisions"]),
                    "auxiliary": count(row["auxiliary"]), "comparison_counts": totals,
                }
                result["closures"].append(projected)
                if row["rules"] == RULES:
                    evidence = dict(db.execute("SELECT kind,count(*) FROM evidence WHERE closure_id=? GROUP BY kind",
                                               (row["id"],)).fetchall())
                    actual = dict.fromkeys(OUTCOMES, 0)
                    actual.update(dict(db.execute("SELECT outcome,count(*) FROM comparisons WHERE closure_id=? GROUP BY outcome",
                                                  (row["id"],)).fetchall()))
                    profiles = dict(db.execute("""SELECT r.profile,count(*) FROM comparisons r
                        JOIN evidence e USING(closure_id,decision_key)
                        WHERE r.closure_id=? AND e.kind='DECISION' AND r.evaluated_at<=? GROUP BY r.profile""",
                                               (row["id"], row["completed_at"])))
                    decisions = evidence.get("DECISION", 0)
                    expected_profiles = dict.fromkeys(PROFILE_LABELS, decisions) if decisions else {}
                    projected["comparisons_by_profile"] = profiles
                    projected["reconciled"] = (
                        bool(projected["manifest"]) and actual == totals
                        and decisions == projected["decisions"]
                        and evidence.get("AUXILIARY", 0) == projected["auxiliary"]
                        and sum(evidence.values()) == projected["receipts"]
                        and profiles == expected_profiles
                        and sum(actual.values()) == sum(profiles.values()))
                    if target_session and projected["reconciled"]:
                        _, sample, _, _ = _decision_page(db, row, 0, 20, {})
                        projected["decision_sample"] = [{
                            "source_hash": item["source_hash"] if re.fullmatch(r"[a-f0-9]{64}", item["source_hash"] or "") else None,
                            "factual_action": code(item["factual_decision"]),
                            "factual_reason": learning_reason(item["factual_reason"]),
                            "profiles": {label: {"action": code(item.get(label)), "state": code(item.get(label + "_state")),
                                                  "reason": learning_reason(item.get(label + "_reason"))}
                                         for label in PROFILE_LABELS.values()},
                        } for item in sample]
                    if target_session:
                        grouped_insufficient = Counter()
                        for producer, reason, amount in db.execute("""
                            SELECT CASE WHEN decision_key LIKE 'scalping-native:%' OR decision_key LIKE 'SCALPING:%'
                                        THEN 'SCALPING' ELSE 'NATIVE' END,
                                   substr(reason,1,120),COUNT(*)
                            FROM comparisons WHERE closure_id=? AND outcome='INSUFFICIENT_EVIDENCE'
                              AND evaluated_at<=? GROUP BY 1,2 ORDER BY 1,2""", (row["id"], row["completed_at"])):
                            grouped_insufficient[(producer, learning_reason(reason) or "UNPUBLISHED_REASON_CODE")] += amount
                        projected["insufficient_by_producer_reason"] = [[*key, n] for key, n in sorted(grouped_insufficient.items())]
                    if row["session"] == session:
                        result["state"] = "OBSERVED" if projected["reconciled"] else "NO_VERIFICADO"
                        result["reason"] = None if projected["reconciled"] else "LEARNING_COUNTS_DONT_RECONCILE"
        file_after = path.stat()
        attributes = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        require(all(getattr(file_before, key) == getattr(file_after, key) for key in attributes)
                and (not wal.exists() or wal.stat().st_size == 0), "LEARNING_FILE_CHANGED_DURING_READ")
        return result
    except (Hold, OSError, ValueError, TypeError, sqlite3.Error) as exc:
        return result | {"state": "NO_VERIFICADO", "reason": code(str(exc))
                         or code(getattr(exc, "sqlite_errorname", None)) or "LEARNING_READ_UNAVAILABLE"}


def historical_funnel_receipt(database, at):
    """Project the just-closed session from the verified generation used by the dashboard."""
    from cg_paper_workspace import artifact_root
    from rc6_trader_dashboard.generation import read_shadow

    session = at.astimezone(ART).date().isoformat()
    cut = read_shadow(artifact_root(database) / "dynamic-shadow", historical=True)
    report = mapping(cut.get("report"))
    funnel = mapping(report.get("operational_funnel"))
    if session not in (funnel.get("sessions_retained") or []):
        return {"state": "NO_VERIFICADO",
                "reason": code(cut.get("reason")) or "FUNNEL_SESSION_NOT_SEALED"}
    stages, chains, examples = {}, set(), []
    reaches = funnel.get("state_reaches")
    if not isinstance(reaches, list):
        return {"state": "NO_VERIFICADO", "reason": "FUNNEL_EXACT_REACHES_NOT_PROJECTED"}
    for row in reaches:
        if not isinstance(row, dict) or row.get("session") != session:
            continue
        ident = row.get("identity")
        if not isinstance(ident, list) or len(ident) != 5:
            continue
        ident = exact_contract((ident[0], ident[1], ident[4], ident[3], ident[2]))
        channel = code(row.get("channel"))
        if not ident or not channel:
            continue
        clocks = {stage: seen for stage, value in mapping(row.get("stages")).items()
                  if code(stage) and (seen := clock(value))}
        for stage in clocks:
            stages.setdefault((ident[1], channel, stage), set()).add(tuple(ident))
        if channel == "UNIVERSE_SHADOW" and all(k in clocks for k in ("DISCOVERY_TOUCHED", "WARM", "HOT")):
            if clocks["DISCOVERY_TOUCHED"] <= clocks["WARM"] <= clocks["HOT"]:
                chains.add(tuple(ident))
        if ident[0] in FOCUS and len(examples) < 160:
            examples.append([list(ident), channel, clocks,
                             [reason for reason in row.get("reasons", []) if code(reason)]])
    missed = mapping(funnel.get("late_missed_discovery"))
    scope = mapping(funnel.get("detail_scope"))
    return {"state": cut["state"], "session": session, "as_of": clock(report.get("as_of")),
            "manifest_sha256": cut["pointer"]["manifest_sha256"],
            "stage_distinct_identities": [[*key, len(identities)] for key, identities in sorted(stages.items())],
            "prospective_discovery_warm_hot": sorted(chains),
            "exact_identity_examples": packed_trace(("identity", "channel", "first_at_by_stage", "reasons"), examples),
            "discovery_lateness": {"state": code(missed.get("status")), "measured": len(missed.get("measured") or []),
                                   "unverified": len(missed.get("unverified") or [])},
            "source_read_truncated": funnel.get("source_read_truncated") is True,
            "details_truncated": scope.get("details_truncated") is True}


def postclose_session_receipts(database, current, at, *, target_session=None):
    from cg_paper_workspace import artifact_root
    from scripts.porota_rootless_host import Hold, read_regular
    from scripts.porota_rootless_jobs import POSTCLOSE
    from scripts.rc6_iol_installed_inventory import _service, _show_unit
    from scripts.rc6_source_cycle_dispatch import postclose_window

    session = date.fromisoformat(target_session) if target_session else at.astimezone(ART).date()
    floor = postclose_window(session)[0]
    properties, error = _show_unit(POSTCLOSE)
    service = _service(properties, "POSTCLOSE") if not error else {"reason": code(error)}
    unit = {"status": service, "receipt": scheduler_receipt(POSTCLOSE, current)}
    try:
        path = artifact_root(database) / "reports" / "decision_evidence_counterfactual_latest.json"
        raw = json.loads(read_regular(path, 1024 * 1024))
        require(raw.get("compact_projection") is True and raw.get("read_only") is True
                and raw.get("real_orders_authorized") is False, "POSTCLOSE_PROJECTION_INVALID")
        eod = mapping(raw.get("postclose_eod_source"))
        projection = {"generated_at": clock(raw.get("generated_at")),
                      "report_status": code(raw.get("postclose_report_status")),
                      "report_reason": code(raw.get("postclose_report_reason")),
                      "projection_status": code(raw.get("projection_status")),
                      "eod_source": {"state": code(eod.get("state")), "reason": code(eod.get("reason")),
                                     "required_exact_keys": count(eod.get("required_exact_keys")),
                                     "verified_exact_keys": count(eod.get("verified_exact_keys")),
                                     "source_success_at": clock(eod.get("source_success_at"))}}
    except (Hold, OSError, ValueError, TypeError, AttributeError) as exc:
        projection = {"reason": code(str(exc)) or "POSTCLOSE_PROJECTION_UNAVAILABLE"}
    return {"session": session.isoformat(), "window_floor": floor.isoformat(), "postclose_service": unit,
            "published_projection": projection,
            "learning_store": learning_store_receipt(database, at, target_session=target_session)}


def native_campaign_receipt(database, current, product, session):
    """Match the native M0–M11 ledger and published release identity within the postclose slot."""
    from em_validation_campaign_rc6 import LEDGER_NAME, MILESTONES, _record_hash
    from rc6_validation_projection import SNAPSHOT_NAME
    from scripts.porota_rootless_host import Hold, no_alias, read_regular

    wanted = {milestone.code for milestone in MILESTONES}
    root = database.parent.parent / "validation"
    result = {"session": session, "window_art": ["18:08", "18:30"],
              "state": "NO_VERIFICADO", "missing": sorted(wanted)}
    previous, rows = "GENESIS", {}
    try:
        ledger = read_regular(no_alias(root / LEDGER_NAME), 4 * 1024 * 1024)
        for raw in ledger.splitlines():
            if not raw.strip():
                continue
            item = json.loads(raw)
            digest = item.pop("record_hash")
            require(item.get("previous_hash") == previous and _record_hash(item) == digest,
                    "CAMPAIGN_LEDGER_HASH_MISMATCH")
            previous = digest
            if (item.get("source") != "ROOTLESS_POSTCLOSE_VALIDATION" or item.get("date_ar") != session
                    or item.get("deployment_sha") != product or item.get("commit_release") != current["source_sha"]
                    or item.get("milestone") not in wanted):
                continue
            stamp = instant(item.get("recorded_at"))
            local = stamp.astimezone(ART) if stamp else None
            if local and local.date().isoformat() == session and 18 * 60 + 8 <= local.hour * 60 + local.minute < 18 * 60 + 31:
                milestone = item["milestone"]
                require(milestone not in rows, "CAMPAIGN_MILESTONE_DUPLICATED")
                rows[milestone] = {"recorded_at_utc": stamp.isoformat(), "recorded_at_art": local.isoformat(),
                                   "hash": digest, "state": code(item.get("state")),
                                   "claim": code(item.get("claim_status")), "evidence": code(item.get("evidence_status"))}
        result.update(ledger_head=previous, milestones=rows, missing=sorted(wanted - rows.keys()))
        snapshot = json.loads(read_regular(no_alias(root / SNAPSHOT_NAME), 2 * 1024 * 1024))
        release = mapping(snapshot.get("release"))
        exact = (snapshot.get("session_date") == session
                 and release.get("deployment_sha") == product and release.get("candidate_sha") == current["source_sha"]
                 and release.get("candidate_tree_sha") == current["source_tree"] and release.get("image_id") == current["image_id"]
                 and snapshot.get("ledger_head_sha256") == previous)
        result["projection_release_verified"] = exact
        result["projection_at_utc"] = clock(snapshot.get("generated_at"))
        result["reason"] = "CAMPAIGN_MILESTONES_MISSING" if result["missing"] else "CAMPAIGN_PROJECTION_RELEASE_MISMATCH"
        if exact and not result["missing"]:
            result.update(state="OBSERVED", reason=None)
        return result
    except (Hold, OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        return result | {"reason": code(str(exc)) or "NATIVE_CAMPAIGN_RECEIPT_UNAVAILABLE"}


def retained_entry_inputs(database, at, requested_at, spec):
    """Count the exact PIT fields available for causal replay without exporting private inputs."""
    since, through = census_window(spec, requested_at, at)
    gaps, totals = {}, {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        deadline = monotonic() + 2.5
        db.set_progress_handler(lambda: int(monotonic() > deadline), 500)
        rows = read_rows(db, gaps, "retained_decision_inputs", """SELECT decision_key,
            CASE WHEN length(payload_json)<=262144 THEN payload_json END
            FROM decision_evidence_snapshots INDEXED BY idx_decision_evidence_captured
            WHERE captured_at>=? AND captured_at<? AND julianday(captured_at)>=julianday(?)
              AND julianday(captured_at)<julianday(?) LIMIT 4097""",
            ((since.date() - timedelta(days=1)).isoformat(), (through.date() + timedelta(days=2)).isoformat(),
             since.isoformat(), through.isoformat()))
    if len(rows) > 4096:
        gaps["retained_decision_inputs"] = "RETAINED_DECISION_INPUT_LIMIT"
    for key, raw in rows[:4096]:
        snapshot = payload(raw)
        inputs = mapping(snapshot.get("inputs_used"))
        signal = mapping(inputs.get("entry_signal_inputs"))
        runtime = mapping(snapshot.get("runtime"))
        quote = mapping(snapshot.get("quote_used"))
        strategy = code(runtime.get("strategy_id")) or "UNTYPED"
        producer = "SCALPING" if key.lower().startswith(("scalping-native:", "scalping:")) else strategy
        row = totals.setdefault(producer, Counter())
        row["receipts"] += 1
        row["with_first_veto"] += int(bool(code(mapping(inputs.get("entry_gate_trace")).get("first_veto"))))
        row["with_price_samples"] += int(bool(signal.get("price_samples")))
        row["with_interval_receipts"] += int(bool(signal.get("iol_interval_receipts")))
        row["with_current_and_book_clocks"] += int(bool(instant(quote.get("trade_at")) and instant(quote.get("book_at"))))
        row["with_economics"] += int(bool(mapping(snapshot.get("economics")) or mapping(inputs.get("economics"))))
    return {"session": spec["session"], "source_rows": min(len(rows), 4096), "by_producer": totals, "gaps": gaps}


def prewheel_integral(manager, current, database, phase):
    """Reuse installed inventory, worker and database checks in one passive cut."""
    from cg_paper_workspace import artifact_root
    from scripts.porota_rootless_host import decode
    from scripts.rc6_iol_installed_inventory import run_host_inventory
    from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics

    inventory = run_host_inventory(manager, current)
    runtime = observe_runtime_metrics(manager, current)
    require(runtime["real_orders_sent"] == 0 and runtime["provider_traffic_generated"] == 0,
            "PREWHEEL_RUNTIME_SAFETY_MISMATCH")
    scheduler = inventory["scheduler"]
    timers = scheduler.get("timers") or {}
    t10 = scheduler.get("scheduled_t10") or {}
    summary = {key: scheduler.get(key) for key in ("state", "requested_units", "observed_units",
                                                    "critical_bindings", "unit_probe_failures")}
    summary["timers"] = timers
    summary["scheduled_t10"] = {key: t10.get(key) for key in ("state", "reason", "session_date_ar",
                           "matches_release", "matches_session", "systemd_corroborated")}

    observer = runtime["containers"]["observer"]
    environment = manager.check_role(current, "observer")["Config"]["Env"]
    flags = ("A3_PRIMARY_USER", "A3_PRIMARY_PASSWORD", "POROTA_IOL_REST_CONFIG",
             "POROTA_FI_EVIDENCE_MANIFEST_SHA256", "POROTA_FI_IOL_MARKET_POLICY_SHA256",
             "POROTA_FCI_SETTLEMENT_SIGNER_SHA256", "POROTA_FCI_SETTLEMENT_ACCOUNT_SHA256",
             "PAPER_CAUCION_SWEEP_MODE")
    bindings = dict(item.split("=", 1) for item in environment if "=" in item)
    source_bindings = {key: bool(bindings.get(key)) for key in flags}
    source_bindings.update({
        "caucion_authority_file": (manager.identity.operator / "paper-caucion-repo-book-authority-v1.json").is_file(),
        "caucion_book_receipt": (artifact_root(database) / "caucion-repo-book-v1.json").is_file(),
        "fixed_income_default_manifest": (database.parent / "fixed-income-evidence/manifest.json").is_file(),
    })

    quick_check = {"state": "DEFERRED_MARKET_SESSION"}
    if phase == "CLOSED":
        try:
            result = manager.docker.command_result("container", "exec", current["roles"]["observer"],
                "timeout", "--kill-after=1s", "20s", "python", "-B", "-m", "rc6_full_db_integrity", timeout=23)
            if result.returncode in (0, 2):
                row = decode(result.stdout)
                require(row.get("read_only") is True and row.get("schema") == "POROTA_RC6_FULL_DB_INTEGRITY_V1",
                        "PREWHEEL_QUICK_CHECK_RECEIPT_INVALID")
                quick_check = {"state": code(row.get("state")), "status": code(row.get("status")),
                    "quick_check_ok": row.get("quick_check") == "ok", "elapsed_seconds": row.get("elapsed_seconds")}
            else:
                quick_check = {"state": "QUICK_CHECK_DEADLINE" if result.returncode in (124, 137)
                               else "QUICK_CHECK_PROCESS_FAILED", "exit_status": result.returncode}
        except (OSError, RuntimeError, ValueError, TypeError):
            quick_check = {"state": "QUICK_CHECK_UNAVAILABLE"}

    return {"dashboard": inventory.get("dashboard"), "scheduler": summary,
            "databases": inventory.get("runtime"), "database_quick_check": quick_check,
            "controller": observer.get("controller"), "gateway_control": observer.get("gateway_control"),
            "hot": observer.get("hot"), "history": observer.get("cold"), "dynamic_funnel": observer.get("dynamic_shadow"),
            "cold_queue": shadow_failure_metadata(database), "source_bindings": source_bindings,
            "recovery": runtime.get("recovery")}


def scheduler_receipt(unit, current):
    """Project only typed fields from this exact release's service journal."""
    command = ("/usr/bin/journalctl", "--no-pager", "--unit", unit, "--lines=30", "--output=json",
               "--output-fields=MESSAGE,__REALTIME_TIMESTAMP")
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=4, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {"state": "JOURNAL_QUERY_UNAVAILABLE"}
    if result.returncode != 0 or len(result.stdout) > 200000:
        return {"state": "JOURNAL_QUERY_UNAVAILABLE"}
    for line in reversed(result.stdout.splitlines()):
        try:
            entry = json.loads(line)
            row = json.loads(entry.get("MESSAGE", ""))
            at = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1000000, timezone.utc)
        except (TypeError, KeyError, OSError, ValueError, OverflowError):
            continue
        if not isinstance(row, dict) or row.get("schema") != "porota.rootless.job.v1":
            continue
        if row.get("unit") != unit or row.get("source_sha") != current["source_sha"] or row.get("image_id") != current["image_id"]:
            continue
        return {"state": code(row.get("state")), "at": at.isoformat(), "exit_code": count(row.get("exit_code")),
                "real_orders_sent": count(row.get("real_orders_sent")),
                "commands": [{"result": code(r.get("result")), "exit_code": count(r.get("exit_code"))}
                             for r in row.get("commands", []) if isinstance(r, dict)]}
    return {"state": "RELEASE_RECEIPT_NOT_IN_JOURNAL"}


def prewheel_db_receipts(database, current):
    from scripts.porota_rootless_host import no_alias

    history = no_alias(database.parent.parent / "market_history.db")
    evidence = {}
    queries = {
        "observer": (database, {
            "observer_state": "PRAGMA quick_check('observer_state')",
            "worker_cursor": "PRAGMA quick_check('candle_worker_state')",
            "candle_queue": "PRAGMA quick_check('candle_dirty')",
            "paper_workspace": "PRAGMA quick_check('paper_workspace')",
            "paper_orders": "SELECT mode,session_state,real_orders_sent FROM observer_state WHERE id=1",
            "explicit_pauses": """SELECT instrument_type,upper(substr(detail,17,instr(detail||';',';')-17)),COUNT(*)
                FROM candidate_identity_v2 WHERE status='PAUSED_EXPLICIT'
                GROUP BY 1,2 ORDER BY 1,3 DESC LIMIT 32""",
        }),
        "history": (history, {
            "local_eod_cursor": "PRAGMA quick_check('local_eod_cursor_v1')",
            "local_eod_cursor_receipt": """SELECT c.as_of,c.state,c.cursor,r.published_at
                FROM local_eod_cursor_v1 c JOIN local_eod_receipts_v1 r ON r.source_id=c.source_id
                AND r.version_id=c.cursor LIMIT 4""",
            "latest_daily": "SELECT session,known_at FROM history_local_daily_v1 ORDER BY session DESC,known_at DESC LIMIT 1",
            "latest_version": "SELECT source,date,version_known_at FROM history_versions_v2 ORDER BY id DESC LIMIT 1",
            "canonical_count": "SELECT COUNT(*) FROM history_canonical_v2",
        }),
    }
    for role, (path, statements) in queries.items():
        details = {"state": "OBSERVED", "checks": {}, "gaps": {}}
        evidence[role] = details
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
                connection.execute("PRAGMA query_only=ON")
                details["query_only"] = connection.execute("PRAGMA query_only").fetchone() == (1,)
                for label, sql in statements.items():
                    until = monotonic() + 1.5
                    connection.set_progress_handler(lambda: int(monotonic() > until), 500)
                    try:
                        rows = connection.execute(sql).fetchall()
                        if label == "explicit_pauses":
                            rows = [[code(family), code(reason), count(total)] for family, reason, total in rows]
                        details["checks"][label] = rows == [("ok",)] if sql.startswith("PRAGMA") else rows
                    except sqlite3.Error as exc:
                        details["gaps"][label] = code(getattr(exc, "sqlite_errorname", None)) or "SQLITE_ERROR"
        except (OSError, sqlite3.Error):
            details["state"] = "NO_VERIFICADO"

    units = ("porota-full-db-integrity-rc6.service", "porota-iol-oauth-health-rc6.service",
             "porota-fast-functional-health-rc6.service", "porota-candle-integrity-rc6.service")
    services = {unit: scheduler_receipt(unit, current) for unit in units}
    return {"services": services, "databases": evidence}


def live_path_diagnostic(manager, current, database, at):
    """Trace today's blocked gates and the clocks of persisted IOL samples."""
    from contextlib import closing
    from statistics import median
    from rc6_iol_intraday import FRESH_SECONDS, read_windows
    from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics

    opening = at.astimezone(ART).replace(hour=10, minute=30, second=0, microsecond=0)
    bounds = opening.isoformat(), at.isoformat()
    gaps, admissions, simulated_ledgers = {}, [], {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        until = monotonic() + 1.5
        db.set_progress_handler(lambda: int(monotonic() > until), 500)
        gates = read_rows(db, gaps, "admissions", """SELECT g.evaluated_at,g.decision_key,g.technical_gate,
            g.ai_gate,g.patrimonial_gate,g.final_result,substr(g.reason,1,220),
            CASE WHEN length(g.detail_json)<=131072 THEN g.detail_json END,
            e.payload_sha256 IS NOT NULL,g.paper_id IS NOT NULL
            FROM (SELECT * FROM trade_gate_evaluations ORDER BY id DESC LIMIT 1025) g
            LEFT JOIN decision_evidence_snapshots e USING(decision_key)
            WHERE julianday(g.evaluated_at) BETWEEN julianday(?) AND julianday(?)
            ORDER BY g.id""", bounds)
        if len(gates) > 1024:
            gaps["admissions"] = "ADMISSION_TRACE_BUDGET"
        for stamp, key, technical, ai, risk, final, reason, detail, pit_exists, paper_position in gates[-1024:]:
            vector = payload(detail)
            checked_reason = " ".join(reason.split()) if isinstance(reason, str) else ""
            if not re.fullmatch(r"[\w .,:()%+\-=/áéíóúÁÉÍÓÚñÑüÜ]+", checked_reason):
                checked_reason = code(vector.get("reason_code")) or "GATE_REASON_NOT_PROJECTED"
            sizing = {k: float(vector[k]) for k in ("qty_by_risk", "qty_by_cash", "qty_by_liquidity",
                      "qty_by_position_cap", "qty_by_total_cap")
                      if isinstance(vector.get(k), str) and re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,12})?", vector[k])}
            admissions.append({"at": clock(stamp), "identity": decision_identity(key),
                "technical": code(technical), "ai": code(ai), "risk": code(risk), "result": code(final),
                "reason": checked_reason, "reason_code": code(vector.get("reason_code")), "sizing": sizing,
                "economics_passed": mapping(vector.get("economics")).get("passed") is True,
                "economics_reason": code(mapping(vector.get("economics")).get("reason_code")),
                "pit_snapshot": bool(pit_exists), "paper_position": bool(paper_position)})

        until = monotonic() + 1.5
        quotes = read_rows(db, gaps, "iol_clocks", """SELECT observed_at,symbol,asset_class,market,currency,
            settlement,book_at,trade_at,CASE WHEN length(iol_trade_evidence)<=4096 THEN iol_trade_evidence END
            FROM (SELECT * FROM market_snapshots ORDER BY id DESC LIMIT 2049)
            WHERE metadata_source='IOL_REST' AND source='PRODUCTION_PAPER'
              AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?)
            ORDER BY observed_at""", bounds)
        if len(quotes) > 2048:
            gaps["iol_clocks"] = "IOL_CLOCK_SAMPLE_BUDGET"
        lags, measured_families, pairs_per_variant, latest_variants = {}, Counter(), Counter(), {}
        counters, measured, trade_bands = 0, 0, Counter()
        for observed_raw, symbol, family, market, currency, term, book_raw, trade_raw, body in quotes[-2048:]:
            observed, book, trade = (instant(v) for v in (observed_raw, book_raw, trade_raw))
            frame = payload(body)
            received = instant(frame.get("received_at"))
            if None in (observed, book, trade, received) or not trade <= received <= observed or book > observed:
                continue
            variant = exact_contract((symbol, family, market, currency, term))
            if variant is None or instant(frame.get("trade_at")) != trade:
                continue
            measured += 1
            measured_families[family] += 1
            pairs_per_variant[variant] += 1
            counters += int(frame.get("day_nominals") is not None)
            clocks = {"trade_to_ws_seconds": (received - trade).total_seconds(),
                      "ws_to_saved_quote_seconds": (observed - received).total_seconds(),
                      "trade_to_saved_quote_seconds": (observed - trade).total_seconds(),
                      "book_to_saved_quote_seconds": (observed - book).total_seconds()}
            for latency, seconds in clocks.items():
                lags.setdefault(latency, []).append(seconds)
            transport = clocks["trade_to_ws_seconds"]
            trade_bands["LT_5S" if transport < 5 else "LT_30S" if transport < 30 else
                        "LT_90S" if transport < 90 else "GTE_90S"] += 1
            latest_variants[variant] = {"identity": variant, "at": observed.isoformat(),
                "clocks": {k: round(v, 3) for k, v in clocks.items()}}
        latency = {k: {"min": round(min(v), 3), "median": round(median(v), 3),
                       "max": round(max(v), 3)} for k, v in lags.items()}

        until = monotonic() + 1.5
        try:
            windows = read_windows(db, at)
            fresh = [w for w in windows.values() if 0 <= (at - w["fresh_trade_at"]).total_seconds() <= FRESH_SECONDS]
            series = {"window_identities": len(windows), "fresh_identities": len(fresh),
                      "fresh_with_interval_volume": sum(bool(w["points"]) for w in fresh),
                      "fresh_max_age_seconds": FRESH_SECONDS}
        except sqlite3.Error:
            gaps["iol_windows"] = "SCALPING_WINDOW_READ_UNAVAILABLE"
            series = {}

        ledgers = {
            "futures_entries": ("paper_future_positions", "opened_at"),
            "futures_exits": ("paper_future_positions", "closed_at"),
            "caucion_entries": ("paper_cauciones", "opened_at"),
            "caucion_settlements": ("paper_cauciones", "settled_at"),
            "family_lifecycle_events": ("paper_family_lifecycle_events", "occurred_at"),
        }
        for label, (table, stamp) in ledgers.items():
            until = monotonic() + 0.5
            rows = read_rows(db, gaps, label, f"SELECT COUNT(*) FROM {table} WHERE julianday({stamp}) "
                             "BETWEEN julianday(?) AND julianday(?)", bounds)
            if rows:
                simulated_ledgers[label] = count(rows[0][0])

    runtime = observe_runtime_metrics(manager, current)
    require(runtime["real_orders_sent"] == 0 and runtime["provider_traffic_generated"] == 0,
            "LIVE_PATH_SAFETY_MISMATCH")
    observer = runtime["containers"]["observer"]
    scheduler = {unit: scheduler_receipt(unit, current) for unit in (
        "porota-rc6-candle-inmarket-verify.service", "porota-fast-functional-health-rc6.service",
        "porota-iol-oauth-health-rc6.service")}
    return {"admissions": admissions, "gaps": gaps, "simulated_ledgers": simulated_ledgers,
            "since": opening.isoformat(), "through": at.isoformat(),
            "iol_clock_sample": {"saved_rows": len(quotes), "with_all_clocks": measured,
                "variants": len(pairs_per_variant), "by_family": measured_families,
                "rows_with_ts_counter": counters, "trade_to_ws_bands": trade_bands,
                "latency_seconds": latency,
                "latest_variants": sorted(latest_variants.values(), key=lambda row: row["at"], reverse=True)[:10]},
            "interval_windows": series, "scheduler": scheduler, "gateway_control": observer.get("gateway_control"),
            "controller": observer.get("controller"), "dynamic_funnel": observer.get("dynamic_shadow"),
            "candle_queue": mapping(observer.get("hot")).get("candles")}


def exit_chain_diagnostic(database, at):
    """Observe the current session's PAPER positions and their subsequent EXIT books."""
    opening = at.astimezone(ART).replace(hour=10, minute=30, second=0, microsecond=0)
    gaps, positions = {}, []
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        until = monotonic() + 1.25
        db.set_progress_handler(lambda: int(monotonic() > until), 500)
        reader = read_rows(db, gaps, "exit_reader", """SELECT state,heartbeat_at,substr(detail,1,400)
            FROM paper_exit_reader_state WHERE id=1""")
        state, heartbeat, detail = reader[0] if reader else (None, None, "")
        stats = dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z_0-9.]+)", detail or ""))
        for k in ("round_seconds", "critical_cadence_seconds", "open_positions", "verified_books"):
            if k in stats and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", stats[k]):
                stats[k] = float(stats[k])
        rows = read_rows(db, gaps, "exit_positions", """SELECT p.paper_id,p.symbol,p.asset_class,
            p.market,p.currency,p.settlement,p.opened_at,p.closed_at,p.status,
            x.state,x.cause,x.supervised_at,x.attempts,substr(x.blocked_reason,1,160)
            FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id)
            WHERE p.source='PRODUCTION_PAPER' AND julianday(p.opened_at) BETWEEN julianday(?) AND julianday(?)
            ORDER BY p.opened_at LIMIT 31""", (opening.isoformat(), at.isoformat()))
        if len(rows) > 30:
            gaps["exit_positions"] = "EXIT_POSITION_TRACE_BUDGET"
        for paper_id,symbol,family,market,currency,term,opened,closed,status,exit_state,cause,supervised,attempts,reason in rows[:30]:
            identity = exact_contract((symbol,family,market,currency,term))
            if not identity:
                continue
            until = monotonic() + 0.5
            native = read_rows(db, gaps, "exit_books", """SELECT observed_at,book_at,
                CASE WHEN json_valid(iol_native_rest_book) THEN json_extract(iol_native_rest_book,'$.consumer')='exit_reader' ELSE 0 END
                FROM (SELECT * FROM market_snapshots ORDER BY id DESC LIMIT 1024)
                WHERE source='PRODUCTION_PAPER' AND metadata_source='IOL_REST'
                  AND opening_block_reason='IOL_EXIT_OBSERVATION_ONLY'
                  AND symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
                  AND julianday(book_at)>=julianday(?) AND julianday(observed_at)<=julianday(?)
                ORDER BY observed_at DESC LIMIT 1""", (*identity,opened,at.isoformat()))
            until = monotonic() + 0.5
            faults = read_rows(db, gaps, "exit_faults", """SELECT event_at,substr(detail,1,180)
                FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                WHERE event_type='EXIT_BOOK_ERROR' AND paper_id=? AND julianday(event_at) BETWEEN julianday(?) AND julianday(?)
                ORDER BY julianday(event_at) DESC LIMIT 8""", (paper_id,opened,at.isoformat()))
            book = native[0] if native else None
            fact = {"persistence_at": clock(book[0]), "venue_at": clock(book[1]),
                    "receipt_for_exit_reader": bool(book[2])} if book else None
            safe_reason = reason if isinstance(reason, str) and re.fullmatch(r"[\w .,:()%+\-/áéíóúÁÉÍÓÚñÑüÜ]+", reason) else None
            positions.append({"identity": identity, "opened_at": clock(opened), "closed_at": clock(closed),
                "position_state": code(status), "exit_state": code(exit_state), "exit_cause": code(cause),
                "exit_supervised_at": clock(supervised), "exit_attempts": count(attempts), "exit_reason": safe_reason,
                "post_entry_exit_book": fact, "exit_error_stages": [[clock(when), next(iter(re.findall(r"stage=([A-Z_]+)", note or "")), None)] for when,note in faults]})
    return {"since": opening.isoformat(), "through": at.isoformat(), "reader_state": code(state),
            "reader_heartbeat": clock(heartbeat), "reader_round": stats, "positions": positions, "gaps": gaps}


ARCHITECTURE_CONTROL_PROBE = r'''
from datetime import datetime, timezone
import inspect
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.request import AbstractHTTPHandler
from cg_paper_workspace import artifact_root
from rc6_iol_market_gateway import IOLGatewayClient, iol_gateway_socket_path
from scripts.porota_rootless_host import read_controller_health

hot = Path("/app/data/paper_v17/observer_v17.db")
sha, tree = os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA")
if [sha, tree] != sys.argv[1:]:
    raise SystemExit(2)

def stamp():
    return datetime.now(timezone.utc).isoformat()

def read_cpu(pid):
    try:
        fields = Path("/proc", str(pid), "stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12]), int(fields[19])
    except (OSError, ValueError, IndexError):
        return None

def transport_queues(pid):
    matches = set()
    try:
        for file in Path("/proc", str(pid), "fd").iterdir():
            try:
                target = os.readlink(file)
            except OSError:
                continue
            if target.startswith("socket:["):
                matches.add(target[8:-1])
        slots = {}
        for name in ("tcp", "tcp6"):
            for row in Path("/proc/net", name).read_text().splitlines()[1:]:
                fields = row.split()
                if fields[3] == "01" and fields[9] in matches and fields[2].endswith(":01BB"):
                    slots[fields[9]] = int(fields[4].split(":")[1], 16)
        return slots
    except (OSError, ValueError, IndexError):
        return None

def pressure(resource):
    try:
        rows = Path("/proc/pressure", resource).read_text().splitlines()
        return {line.split()[0]: float(line.split()[1].split("=")[1]) for line in rows}
    except (OSError, ValueError, IndexError):
        return None

def throttles():
    try:
        fields = dict(line.split() for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines())
        return {key: int(fields[key]) for key in ("nr_throttled", "throttled_usec") if key in fields}
    except (OSError, ValueError):
        return {}

health = read_controller_health(artifact_root(hot) / "runtime-health.json", provider="IOL_REST") or {}
roles = ("iol_gateway", "dynamic_shadow", "scanner", "candles", "exit_reader", "intraday_scalping")
pids = {key: child["pid"] for key,child in health.get("children", {}).items()
        if health.get("source_sha") == sha and key in roles and child.get("alive") is True
        and type(child.get("pid")) is int and child["pid"] > 1}
baseline = {role: read_cpu(pid) for role,pid in pids.items()}
before_throttle = throttles()
owner = IOLGatewayClient(socket_path=iol_gateway_socket_path(hot), timeout_seconds=2)
result = {"source_sha": sha, "source_tree": tree, "started_at": stamp(), "samples": [],
          "http_connection_close_in_stdlib": "Connection\"] = \"close\"" in inspect.getsource(AbstractHTTPHandler.do_open)}
try:
    from rc6_shadow_runtime.persistence import EvidenceFiles, LIVE_SELECTION_FILE, digest, read_live_selection
except ImportError:
    result["shadow_live_selection"] = {"state": "NOT_IN_INSTALLED_RELEASE"}
else:
    shadow_root = artifact_root(hot) / "dynamic-shadow"
    cut = read_live_selection(shadow_root, as_of=datetime.now(timezone.utc))
    report = cut["report"]
    engines = {}
    for name, plan in report.get("engines", {}).items():
        if name not in ("EQUITY_SPOT", "SCALPING") or not isinstance(plan, dict):
            continue
        capacity = plan.get("capacity") or {}
        selected = plan.get("selected") or ()
        engines[name] = {"selected": len(selected), "warm": plan.get("warm_count"), "hot": plan.get("hot_count"),
                         "capacity_state": capacity.get("status") or "CAPACITY_NOT_PUBLISHED",
                         "capacity_reasons": capacity.get("reason_codes", [])}
    result["shadow_live_selection"] = {"state": cut["state"], "reason": cut["reason"],
        "as_of": report.get("as_of"), "phase": report.get("phase"),
        "engines": engines}
    if cut["state"] != "LIVE_SELECTION":
        diagnostic = result["shadow_live_selection"]["publication"] = {}
        try:
            envelope = EvidenceFiles(shadow_root, payload_limit=4 * 1024**2).read(LIVE_SELECTION_FILE)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            diagnostic["read_error"] = type(exc).__name__
        else:
            diagnostic["present"] = isinstance(envelope, dict)
            if diagnostic["present"]:
                body = envelope.get("report")
                if isinstance(body, dict):
                    diagnostic["release_match"] = (envelope.get("source_sha"), envelope.get("source_tree")) == (sha, tree)
                    diagnostic["digest_match"] = envelope.get("sha256") == digest(body)
                else:
                    body = envelope
                for field in ("status", "phase", "error_class", "error_module", "runtime_read_stage", "sqlite_errorname"):
                    value = body.get(field)
                    if isinstance(value, str) and re.fullmatch("[A-Za-z0-9_]{1,96}", value):
                        diagnostic[field] = value
                for field in ("error_line", "sqlite_errorcode", "evidence_measured_bytes", "evidence_limit_bytes"):
                    if type(body.get(field)) is int:
                        diagnostic[field] = body[field]
                if type(body.get("runtime_deadline_expired")) is bool:
                    diagnostic["runtime_deadline_expired"] = body["runtime_deadline_expired"]
                sql = body.get("runtime_sql_diagnostics")
                if isinstance(sql, dict):
                    diagnostic["sql"] = {name: sql.get(name) for name in ("budget_ms", "stages", "plans")}
                try:
                    stamp_from_file = datetime.fromisoformat(body["as_of"])
                    diagnostic["as_of"] = stamp_from_file.isoformat()
                    diagnostic["age_seconds"] = round((datetime.now(timezone.utc) - stamp_from_file).total_seconds(), 3)
                except (TypeError, ValueError, KeyError):
                    pass
begin = time.monotonic()
queue_samples = []
for _ in range(6):
    if time.monotonic() - begin > 8:
        break
    t0 = time.monotonic()
    try:
        status = owner.owner_status()
    except (OSError, RuntimeError, ValueError) as exc:
        result["samples"].append({"at": stamp(), "status": type(exc).__name__, "ipc_ms": round((time.monotonic()-t0)*1000,3)})
    else:
        row = {"at": stamp(), "ipc_ms": round((time.monotonic()-t0)*1000,3),
               "wire_attempts": status.get("wire_attempts"), "authenticated": status.get("authenticated"),
               "native_router": status.get("native_router"), "wire_budget": status.get("wire_budget"),
               "wire_usage": status.get("wire_usage"), "trade_coverage": status.get("trade_coverage")}
        result["samples"].append(row)
        recvq = transport_queues(status["owner_pid"])
        if recvq is not None:
            queue_samples.append(recvq)
    time.sleep(0.8)
elapsed = time.monotonic()-begin
factor = os.sysconf("SC_CLK_TCK") * elapsed
result["elapsed_seconds"] = round(elapsed,3)
result["cpu_pct_of_one_core"] = {}
for role, pid in pids.items():
    after = read_cpu(pid)
    before = baseline[role]
    if before and after and after[1] == before[1] and after[0] >= before[0]:
        result["cpu_pct_of_one_core"][role] = round(100*(after[0]-before[0])/factor,2)
result["host_pressure_avg10_pct"] = {key: pressure(key) for key in ("cpu", "io", "memory")}
last_throttle = throttles()
result["cgroup_throttling_delta"] = {key: value-before_throttle[key] for key,value in last_throttle.items() if key in before_throttle}
if queue_samples:
    stable = set(queue_samples[0]).intersection(*queue_samples[1:])
    values = [q[i] for q in queue_samples for i in stable]
    result["established_https_receive_queue"] = {"samples":len(queue_samples),"persistent_sockets":len(stable),
        "nonempty":sum(value>0 for value in values), "max_bytes":max(values,default=None)}
result["finished_at"] = stamp()
print(json.dumps(result,sort_keys=True))
'''


def latency_summary(values):
    from math import ceil
    from statistics import median

    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {"n": len(ordered), "p50": round(median(ordered), 3),
            "p95": round(ordered[ceil(len(ordered)*.95)-1], 3), "max": round(ordered[-1], 3)}


def iol_websocket_lanes(plan, receipt, start, end):
    """Link stored WS read priorities and fresh REST pairs within one scanner cycle."""
    from rc6_iol_intraday import FRESH_SECONDS

    if mapping(plan.get("iol_dynamic_selection")).get("source") != "IOL_WEBSOCKET":
        return {}, []
    scopes = plan.get("read_scopes")
    priorities = {}
    for row in scopes if isinstance(scopes, list) else ():
        scope = mapping(row)
        identity = exact_contract(scope.get("identity"))
        lane = scope.get("priority")
        if identity and lane in IOL_READ_LANES:
            priorities[identity] = lane
    pairs = receipt.get("pairs")
    generation = receipt.get("generation")
    if (not priorities or not isinstance(pairs, list) or receipt.get("provider") != "IOL_REST"
            or not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{64}", generation)
            or not all(receipt.get(key) is True for key in ("complete", "authenticated", "subscribed"))):
        return priorities, []
    witnessed = {}
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 5 or pair[4] != generation:
            continue
        identity = exact_contract(pair[0])
        if identity not in priorities:
            continue
        trade, book, observed = (instant(value) for value in pair[1:4])
        if (None in (trade, book, observed) or not start <= observed <= end
                or any(not 0 <= (observed - stamp).total_seconds() <= FRESH_SECONDS for stamp in (trade, book))):
            continue
        witnessed[identity] = {"identity": identity, "trade_at": trade.isoformat(),
            "book_at": book.isoformat(), "observed_at": observed.isoformat(),
            "trade_age_seconds": (observed - trade).total_seconds(),
            "book_age_seconds": (observed - book).total_seconds()}
    return priorities, list(witnessed.values())


def market_latency_path(manager, current, database, at):
    from scripts.porota_rootless_host import decode

    opening = at.astimezone(ART).replace(hour=10, minute=30, second=0, microsecond=0)
    recent = max(opening, at - timedelta(minutes=15))
    gaps, clocks, native_events, cycles, dynamic = {}, {}, {}, [], Counter()
    selections, requested_by_lane = Counter(), Counter()
    paired_by_lane = {lane: [] for lane in IOL_READ_LANES}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        cutoff = monotonic() + 2.5
        db.set_progress_handler(lambda: int(monotonic() > cutoff), 2000)
        fields = """id,observed_at,symbol,asset_class,market,currency,settlement,trade_at,
            CASE WHEN length(iol_trade_evidence)<=4096 THEN iol_trade_evidence END"""
        quotes = read_rows(db,gaps,"market_clock_path",f"""SELECT {fields}
            FROM (SELECT * FROM market_snapshots ORDER BY id DESC LIMIT 3073)
            WHERE metadata_source='IOL_REST' AND source='PRODUCTION_PAPER' AND julianday(observed_at)
              BETWEEN julianday(?) AND julianday(?) ORDER BY id""",(opening.isoformat(),at.isoformat()))
        if len(quotes) > 3072:
            gaps["market_clock_path"] = "MARKET_CLOCK_ROW_LIMIT"
        # Use the observation-clock index for the requested comparison window.
        # Older intraday rows filling the session sample cannot truncate it.
        cutoff = monotonic() + 2.5
        recent_quotes = read_rows(db,gaps,"market_clock_recent_15m",f"""SELECT {fields}
            FROM market_snapshots WHERE metadata_source='IOL_REST' AND source='PRODUCTION_PAPER'
              AND julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?)
            ORDER BY julianday(observed_at) DESC,id DESC LIMIT 3073""",(recent.isoformat(),at.isoformat()))
        if len(recent_quotes) > 3072:
            gaps["market_clock_recent_15m"] = "MARKET_CLOCK_RECENT_ROW_LIMIT"
        session_rows = {row[0]: row for row in quotes[-3072:]}
        recent_rows = {row[0]: row for row in recent_quotes[:3072]}
        matched, intervals = 0, {}
        for row_id, raw, symbol, family, market, currency, term, event, body in (session_rows | recent_rows).values():
            frame = payload(body)
            trade, stream, rest, book = (instant(v) for v in (
                event,frame.get("received_at"),frame.get("quote_received_at"),raw))
            identity = exact_contract((symbol,family,market,currency,term))
            if (identity is None or None in (trade,stream,rest,book) or
                    not trade <= stream <= rest <= book or instant(frame.get("trade_at")) != trade):
                continue
            matched += 1
            trade_age = (book-trade).total_seconds()
            values = ((stream-trade).total_seconds(), (rest-stream).total_seconds(),
                      (book-rest).total_seconds(), trade_age, 120-trade_age)
            if not 0 <= trade_age <= 120:
                continue
            keys = (("open_first_15m",) if book < opening+timedelta(minutes=15) else ("open_after_15m",))
            windows = (("session", *keys) if row_id in session_rows else ())
            windows += ("recent_15m",) if row_id in recent_rows else ()
            for window in windows:
                block = clocks.setdefault(window, [[] for _ in range(5)])
                for bucket, seconds in zip(block,values):
                    bucket.append(seconds)
            event_key = (identity,trade,frame.get("day_nominals"),frame.get("price"),frame.get("shares"))
            if not isinstance(frame.get("day_nominals"),str) or not all(isinstance(x,str) for x in event_key[3:]):
                continue
            prior = native_events.get(event_key)
            if prior is None or stream < prior:
                native_events[event_key] = stream
            if row_id in recent_rows:
                intervals.setdefault(identity,[]).append(trade_age)

        cutoff = monotonic() + 2
        records = read_rows(db,gaps,"universe_cycles","""SELECT started_at,finished_at,eligible_total,selected_count,
            successful_count,failed_count,substr(detail,1,262144)
            FROM (SELECT * FROM universe_cycle_metrics ORDER BY id DESC LIMIT 256)
            WHERE julianday(finished_at) BETWEEN julianday(?) AND julianday(?) ORDER BY id""",
            (recent.isoformat(),at.isoformat()))
        for started,finished,eligible,selected,success,failed,body in records:
            start,end = instant(started),instant(finished)
            if start is None or end is None or end < start:
                continue
            data = payload(body)
            receipt, plan = mapping(data.get("iol_capacity_cycle")), mapping(data.get("active_plan"))
            dispatch = mapping(data.get("iol_activity_dispatch"))
            dyn = mapping(plan.get("iol_dynamic_selection"))
            status = code(dyn.get("status"))
            if status:
                selections[status] += 1
            for reason in dyn.get("reason_codes", ()):
                if code(reason):
                    dynamic[reason] += 1
            priorities, lane_pairs = iol_websocket_lanes(plan, receipt, start, end)
            requested_by_lane.update(priorities.values())
            for pair in lane_pairs:
                paired_by_lane[priorities[pair["identity"]]].append(pair)
            coverage = mapping(plan.get("iol_stream_coverage"))
            budget = mapping(plan.get("iol_rest_budget"))
            wires = mapping(data.get("iol_wire_usage"))
            by_consumer = Counter()
            for key,total in mapping(wires.get("http_results")).items():
                actor = key.partition("/")[0]
                if actor in ("scanner","exit_reader","collector","health","None") and count(total) is not None:
                    by_consumer[actor] += total
            cycles.append({"start":start,"end":end,"selected":selected,
                "eligible":eligible,"success":success,"failed":failed,
                "pairs":len(receipt.get("pairs") or []),"complete":receipt.get("complete") is True,
                "wire_limit":budget.get("calls_per_minute"),"batch_limit":budget.get("scanner_batch_limit"),
                "planned_exit":budget.get("planned_exit_calls"),"planned_collector":budget.get("planned_collector_calls"),
                "per_instrument":budget.get("scanner_calls_per_instrument"),"dispatch_batches":budget.get("batches_per_minute"),
                "cadence":plan.get("cadence_seconds"),"rest_full_round_seconds":coverage.get("nominal_rest_round_seconds"),
                "event_observations": count(dispatch.get("observed")) or 0,
                "event_scheduled": count(dispatch.get("scheduled")) or 0,
                "dispatch_limit":plan.get("iol_dispatch_limit"),"wire_by_consumer":dict(by_consumer),
                "wire_reuses":wires.get("scanner_asset_reuses_total"),
                "http_p95_ms":wires.get("latency_ms_p95"),"http_p50_ms":wires.get("latency_ms_p50"),
                "dyn_status":status})

    labels = ("trade_to_ws","ws_to_rest_current","rest_current_to_book_receipt","trade_age_at_book","remaining_120s_at_book")
    samples = {period:{name:latency_summary(values) for name,values in zip(labels,buckets)}
               for period,buckets in clocks.items()}
    events = latency_summary([(seen-event[1]).total_seconds() for event,seen in native_events.items()])
    if cycles:
        last = {k:v for k,v in cycles[-1].items() if k not in ("start","end")}
        last.update(start=cycles[-1]["start"].isoformat(),end=cycles[-1]["end"].isoformat())
        raw_minutes = (cycles[-1]["end"]-cycles[0]["start"]).total_seconds()/60
        trace_start = cycles[0]["start"].isoformat()
    else:
        last, raw_minutes, trace_start = {}, 0, None
    cycle_durations = [(row["end"]-row["start"]).total_seconds() for row in cycles]
    cycle_gaps = [(b["start"]-a["start"]).total_seconds() for a,b in zip(cycles,cycles[1:])]
    cycle_summary = {"from":trace_start,"minutes":round(raw_minutes,3),"count":len(cycles),
        "pinned_or_repeated_keys_counted_as_observations":True,"valid_pairs":sum(row["pairs"] for row in cycles),
        "event_cycles":sum(row["event_observations"]>0 for row in cycles),
        "event_observations":sum(row["event_observations"] for row in cycles),
        "event_scheduled":sum(row["event_scheduled"] for row in cycles),
        "selected":sum(row["selected"] for row in cycles),"full_observations":sum(row["success"] for row in cycles),
        "symbol_failures":sum(row["failed"] for row in cycles),"duration_seconds":latency_summary(cycle_durations),
        "start_gap_seconds":latency_summary(cycle_gaps),"latest":last,"baseline_reasons":dynamic,
        "selection_status_counts":selections}
    lanes = {lane: {"slots": requested_by_lane[lane], "fresh_pairs": len(pairs),
                    "variants_with_fresh_pairs": len({row["identity"] for row in pairs}),
                    "trade_age_at_book": latency_summary([row["trade_age_seconds"] for row in pairs]),
                    "book_age_at_receipt": latency_summary([row["book_age_seconds"] for row in pairs]),
                    "examples": pairs[-3:]}
             for lane, pairs in paired_by_lane.items()}
    try:
        proc = manager.docker.command_result("container","exec",current["roles"]["observer"],"timeout",
            "--kill-after=1s","13s","python","-B","-c",ARCHITECTURE_CONTROL_PROBE,
            current["source_sha"],current["source_tree"],timeout=15)
        if proc.returncode != 0:
            error = ("IOL_LOCAL_TIMING_PROCESS_TIMEOUT" if proc.returncode in {124, 137}
                     else "IOL_LOCAL_TIMING_PROCESS_FAILED")
            raise ValueError(error)
        control = decode(proc.stdout)
        require(all(control.get(k)==current[k] for k in ("source_sha","source_tree")),
                "IOL_LOCAL_TIMING_RELEASE_MISMATCH")
    except (OSError,RuntimeError,ValueError,TypeError) as exc:
        control = {"state":"NO_VERIFICADO","reason":code(str(exc)) or "IOL_LOCAL_TIMING_UNAVAILABLE"}

    return {"query_gaps":gaps,"matched_rows":matched,"clock_path_seconds":samples,
            "deduplicated_trade_to_ws_seconds":events,"variants_in_recent_window":len(intervals),
            "recent_window":{"start":recent.isoformat(),"end_exclusive":at.isoformat(),
                             "clock_query_complete":"market_clock_recent_15m" not in gaps},
            "scanner_cycles":cycle_summary,"websocket_lanes":lanes,"local_control":control}


def scheduled_t10_evidence(evidence):
    summary = {key: evidence[key] for key in ("state", "reason", "session_date_ar", "matches_release",
                                             "matches_session", "systemd_corroborated") if key in evidence}
    receipt = mapping(evidence.get("last_receipt"))
    if receipt:
        fields = ("schema", "phase", "state", "session_date_ar", "started_at", "generated_at", "exit_code",
                  "admission_result", "source_sha", "source_tree", "image_id", "attempt", "reason",
                  "preopen_red_checks", "preopen_red_reasons")
        summary["last_receipt"] = {key: receipt[key] for key in fields if key in receipt}
    return summary


def host_resource_controls(manager, current, role):
    """Read the installed container's own and inherited cgroup controls."""
    cgroups = Path("/sys/fs/cgroup")
    pid = manager.check_role(current, role)["State"]["Pid"]
    try:
        paths = Path("/proc", str(pid), "cgroup").read_text(encoding="ascii").splitlines()
        relative = next(path[4:] for path in paths if path.startswith("0::/"))
        group = (cgroups / relative).resolve(strict=True)
        require(group != cgroups and group.is_relative_to(cgroups), "CONTAINER_CGROUP_PATH_INVALID")
        controls = []
        while group != cgroups:
            row = {}
            for field in ("cpu.max", "memory.max", "memory.high", "cpuset.cpus.effective"):
                try:
                    row[field] = (group / field).read_text(encoding="ascii").strip()
                except FileNotFoundError:
                    row[field] = None
            controls.append(row)
            group = group.parent
        require(manager.check_role(current, role)["State"]["Pid"] == pid, "CONTAINER_PID_CHANGED_DURING_SAMPLE")
        return {"state": "OBSERVED", "allowed_cpus": sorted(os.sched_getaffinity(pid)), "leaf_to_parent": controls}
    except (OSError, RuntimeError, StopIteration, ValueError) as exc:
        return {"state": "NO_VERIFICADO", "reason": code(str(exc)) or "HOST_CGROUP_CONTROLS_UNAVAILABLE"}


def closed_session_projections(database, at, requested_at, census, *, identity, current, product, installed):
    session = census["session"]
    detail = census.get("detail")
    audit = closed_session_audit(database, at, requested_at, census)
    result = {"closed_session_audit": audit}
    if detail in {RECONSTRUCTION_DETAIL, SESSION_GAPS_DETAIL}:
        result["spot_execution"] = session_spot_execution_evidence(
            database, session, at, decisions_only=detail == SESSION_GAPS_DETAIL,
            decision_scope=audit["decision_scope"])
        result["host_session"] = host_session_audit(identity, ROOT, session)
    if detail == RECONSTRUCTION_DETAIL:
        result["specialized_session_audit"] = specialized_session_audit(
            database, at, installed, session=date.fromisoformat(session))
    if detail != SESSION_GAPS_DETAIL:
        result["native_campaign"] = native_campaign_receipt(database, current, product, session)
    return result


def sample(product, tree, slot, wheel=False, closed_session=False, specialized=False, sources=False, integral=False,
           db_receipts=False, live=False, exit_chain=False, architecture=False, postclose=False,
           census=None, learning_followup=False):
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot
    from scripts.porota_rootless_jobs import PREOPEN, scheduler_lock, verified_host
    from scripts.rc6_installed_runtime_metrics import _host_capacity
    from scripts.rc6_iol_installed_inventory import _iso, _scheduled_t10, _service, _show_unit

    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, _ = verified_host(ROOT, identity)
        require(current["source_sha"] == candidate and current["source_tree"] == tree
                and current.get("market_provider") == "IOL_REST", "INSTALLED_RELEASE_OR_PRODUCT_TREE_MISMATCH")
        guard = current.get("health", {}).get("orders_guard")
        require(guard == "BLOCKED", "REAL_ORDER_GUARD_UNVERIFIED")
        at = datetime.now(timezone.utc)
        installation = current.get("deployment_phases", {}).get("physical_installation", {})
        installed = instant(installation.get("containers_started_at"))
        if not installed:
            installed = instant(current.get("controller", {}).get("recorded_at"))
        require(installed and installed <= at, "INSTALLED_RELEASE_CLOCK_UNVERIFIED")
        database = ROOT / DB_RELATIVE
        before = database_snapshot(database)
        require(before == current["database"], "DATABASE_IDENTITY_MISMATCH")
        metrics = database_metrics(database, at, installed, wheel=wheel, cycle_cuts=(census or {}).get("cycle_cuts", ()))
        if wheel and (census or {}).get("cycle_cuts"):
            for cut in metrics["wheel_introspection"]["cycle_cuts"]:
                cut.update(evaluator_source_sha=candidate, evaluator_tree=tree)
            metrics["release_cycle_coverage"] = release_cycle_coverage(database, installed, at, candidate, tree)
            metrics["release_cycle_coverage"].update(evaluator_source_sha=candidate, evaluator_tree=tree)
            prior = census.get("comparison_release")
            if prior:
                from cg_paper_workspace import artifact_root

                since = instant(prior["installed_at"])
                require(since and since < installed and prior["source_sha"] != candidate,
                        "RELEASE_COMPARISON_INTERVAL_UNVERIFIED")
                previous = release_cycle_coverage(database, since, installed, prior["source_sha"], prior["source_tree"])
                previous.update(evaluator_source_sha=candidate, evaluator_tree=tree, previous_physical_run=prior["run_id"])
                metrics["prior_release_cycle_coverage"] = previous
                journal = artifact_root(database) / "dynamic-shadow"
                metrics["scalping_published_capacity"] = [
                    retained_scalping_capacity(journal, since, installed, prior["source_sha"], prior["source_tree"], census["cycle_cuts"]),
                    retained_scalping_capacity(journal, installed, at, candidate, tree, ())]
        if metrics["scalping"].get("priority_reason") == "COMMITTED_GENERATION_REJECTED":
            metrics["shadow_first_failure"] = shadow_failure_metadata(database)
            from scripts.rc6_cold2_successor import inspect as inspect_cold
            try:
                archive = inspect_cold(ROOT, hash_pack=False)
                metrics["shadow_archive_preflight"] = {k: archive[k] for k in (
                    "snapshot_id", "manifest_sha256", "pack_sha256", "pack_bytes", "queue_failed",
                    "archive_complete", "failure_code", "failure_phase")}
                report = archive.get("failed_computed_report")
                if report:
                    metrics["shadow_archive_preflight"]["failed_report_bytes"] = report["bytes"]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                metrics["shadow_archive_preflight"] = {"reason": code(str(exc)) or type(exc).__name__.upper()}
        metrics["local_history"] = history_read_metadata(database)
        if closed_session or learning_followup:
            require(census is not None and census["product_sha"] == product, "SESSION_AUDIT_PRODUCT_CHANGED")
            requested_at = datetime.strptime(slot, "%Y-%m-%dT%H-%M").replace(tzinfo=ART)
            if census.get("release_cuts"):
                last = census_release_cuts(census, requested_at)[-1]
                require(last[1] == installed and last[2] == instant(installation.get("observed_at")),
                        "SESSION_AUDIT_CURRENT_RELEASE_CUT_MISMATCH")
            if closed_session:
                metrics.update(closed_session_projections(database, at, requested_at, census, identity=identity,
                                                          current=current, product=product, installed=installed))
            else:
                metrics["retained_entry_inputs"] = retained_entry_inputs(database, at, requested_at, census)
                metrics["full_database_service_receipt"] = scheduler_receipt("porota-full-db-integrity-rc6.service", current)
                try:
                    funnel = historical_funnel_receipt(database, at)
                    funnel.pop("exact_identity_examples", None)
                    funnel["prospective_discovery_warm_hot_count"] = len(funnel.pop("prospective_discovery_warm_hot", []))
                    metrics["historical_funnel_receipt"] = funnel
                except (ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                    metrics["historical_funnel_receipt"] = {"state": "NO_VERIFICADO",
                        "reason": code(str(exc)) or "FUNNEL_READ_UNAVAILABLE"}
            if census.get("detail") != SESSION_GAPS_DETAIL:
                metrics["postclose_session_receipts"] = postclose_session_receipts(
                    database, current, at, target_session=census["session"])
        elif postclose:
            require(byma_paper_spot_phase(at) == "CLOSED", "PAPER_POSRUEDA_REQUIRED")
            metrics["postclose_session_receipts"] = postclose_session_receipts(database, current, at)
            metrics["specialized_session_audit"] = specialized_session_audit(
                database, at, installed, session=at.astimezone(ART).date())
            try:
                metrics["historical_funnel_receipt"] = historical_funnel_receipt(database, at)
            except (ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                metrics["historical_funnel_receipt"] = {"state": "NO_VERIFICADO",
                    "reason": code(str(exc)) or "FUNNEL_READ_UNAVAILABLE"}
        elif specialized:
            metrics["specialized_session_audit"] = specialized_session_audit(database, at, installed)
        elif not sources and not architecture:
            metrics["engine_audit"] = audit_engines(database, at)
        preopen, error = _show_unit(PREOPEN)
        t10 = _scheduled_t10(identity, current, {"service": _service(preopen, "PREOPEN") if not error else {}}, at)
        containers = {}
        for role in ("observer", "dashboard"):
            inspect = manager.check_role(current, role)
            state = inspect["State"]
            if role == "observer":
                metrics["iol_configured_budget"] = read_budget_override(inspect)
                if sources:
                    metrics["source_wheel_audit"] = source_wheel_audit(database, inspect, identity.operator)
            health = state.get("Health", {}).get("Status")
            containers[role] = {"running": state.get("Running") is True, "oom_killed": state.get("OOMKilled") is True,
                                "health": health if health in {"healthy", "unhealthy", "starting"} else None,
                                "restarts": count(inspect.get("RestartCount"))}
        timer_errors, timers = {}, {}
        for name in TIMERS:
            properties, error = _show_unit(name)
            status = _service(properties, "TIMER")
            timers[name] = {k: status[k] for k in ("load", "active", "enabled")}
            if name == "porota-iol-shadow-collector-rc6.timer" and not error:
                trigger = _iso(properties.get("LastTriggerUSec"))
                from rc6_scheduler_snapshot import monotonic_target
                observed = datetime.now(timezone.utc)
                next_wall = _iso(properties.get("NextElapseUSecRealtime"))
                next_tick = monotonic_target(properties.get("NextElapseUSecMonotonic"), wall=observed, monotonic=monotonic())
                timers[name].update(observed_at=observed.isoformat(), last_trigger_at=trigger,
                                    next_realtime_at=next_wall, next_monotonic_at=next_tick.isoformat() if next_tick else None)
                service_properties, service_error = _show_unit("porota-iol-shadow-collector-rc6.service")
                service = _service(service_properties, "IOL_REFERENCE_COLLECTOR", properties.get("LastTriggerUSec"))
                timers[name]["last_service"] = ({k: service[k] for k in ("execution", "started_at", "finished_at",
                                                                         "last_result", "exit_status")}
                                               if not service_error else {"error": code(service_error)})
            if error:
                timer_errors[name] = code(error)
        if wheel:
            metrics["admission_gate"] = inspect_admission(manager, current, at)
        if integral:
            metrics["prewheel_integral"] = prewheel_integral(manager, current, database, byma_paper_spot_phase(at))
        if db_receipts:
            metrics["prewheel_db_receipts"] = prewheel_db_receipts(database, current)
        if live:
            metrics["live_path_diagnostic"] = live_path_diagnostic(manager, current, database, at)
        if exit_chain:
            metrics["exit_chain_diagnostic"] = exit_chain_diagnostic(database, at)
        if architecture or wheel and (census or {}).get("cycle_cuts"):
            latency = market_latency_path(manager, current, database, at)
            # The dedicated diagnostic retains all paths. A combined dashboard
            # census needs only the bounded clock and process-control aggregates.
            metrics["market_latency_path"] = (latency if architecture else {key: latency.get(key) for key in
                ("query_gaps", "matched_rows", "clock_path_seconds", "deduplicated_trade_to_ws_seconds",
                 "recent_window", "local_control")})
            if current.get("shadow_isolated") is True:
                from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics

                observed = observe_runtime_metrics(manager, current)
                require(observed["real_orders_sent"] == 0 and observed["provider_traffic_generated"] == 0,
                        "RESOURCE_COMPARISON_SAFETY_MISMATCH")
                groups = {}
                for role, row in observed["containers"].items():
                    cgroup = row.get("cgroup", {})
                    sample_window = row.get("sample_window", {})
                    groups[role] = {
                        "state": row["state"], "reason": row.get("reason"),
                        "cpu_weight": cgroup.get("cpu_weight"),
                        "cpu_unlimited": cgroup.get("cpu_unlimited"),
                        "memory_unlimited": cgroup.get("memory_unlimited"),
                        "memory_current": cgroup.get("memory_current"),
                        "oom_kill": cgroup.get("memory_events", {}).get("oom_kill"),
                        "sample_seconds": sample_window.get("duration_s"),
                        "cpu_cores_mean": sample_window.get("cpu_cores_mean"),
                        "cpu_delta": sample_window.get("cpu_delta", {}),
                        "host_controls": host_resource_controls(manager, current, role),
                    }
                metrics["isolated_resources"] = {"observed_at": observed["observed_at"], "groups": groups}
        if (census or {}).get("comparison_release"):
            compact_comparison_details(metrics)
        require(database_snapshot(database) == before, "DATABASE_IDENTITY_CHANGED_DURING_SAMPLE")
        return {"schema": SCHEMA, "state": "OBSERVED", "slot": slot, "observed_at": at.isoformat(),
                "phase": byma_paper_spot_phase(at), "product_sha": product, "source_sha": candidate,
                "source_tree": tree, "image_id": current["image_id"], "release_attempt": current["attempt"],
                "dashboard_cid": current["roles"]["dashboard"],
                "read_only": True, "provider_requests_generated": 0, "ppi_watch_queried": False,
                "orders_guard": guard, "real_orders_sent": metrics["real_orders_sent"],
                "host": _host_capacity(manager), "containers": containers,
                "scheduled_t10": scheduled_t10_evidence(t10),
                "timers": timers, "timer_gaps": timer_errors, "runtime": metrics}


def deploy_lock_sample(product, tree, slot):
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, no_alias
    from scripts.porota_rootless_jobs import ADAPTED_SERVICES, IOL_JOBS, verified_host

    identity = Identity.current()
    _, current, _ = verified_host(ROOT, identity)
    require(current["source_sha"] == candidate and current["health"]["orders_guard"] == "BLOCKED",
            "INSTALLED_PAPER_GUARD_REQUIRED")
    with closing(sqlite3.connect((ROOT / DB_RELATIVE).as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA query_only=ON")
        mode, orders, heartbeat = db.execute("SELECT mode,real_orders_sent,heartbeat_at FROM observer_state WHERE id=1").fetchone()
    require(mode == "PRODUCTION_PAPER" and type(orders) is int and orders == 0, "INSTALLED_PAPER_DB_SAFETY_REQUIRED")
    meta = no_alias(identity.state / "deploy.lock").lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == identity.uid and meta.st_nlink == 1 and not meta.st_mode & 0o077,
            "DEPLOY_LOCK_CUSTODY_REQUIRED")
    match = (os.major(meta.st_dev), os.minor(meta.st_dev), meta.st_ino)
    units = ADAPTED_SERVICES | IOL_JOBS | {"porota-runtime-evidence-rc6.service"}
    power = []
    for unit in sorted(units):
        fields = ("Id", "ActiveState", "SubState", "ExecMainStartTimestamp", "ExecMainExitTimestamp")
        age = subprocess.run(["/usr/bin/systemctl", "show", "--no-pager", "--property=" + ",".join(fields), "--", unit],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=2, check=False,
            env={**identity.environment(), "TZ": "UTC"})
        values = dict(line.split("=", 1) for line in age.stdout.splitlines() if "=" in line)
        power.append({key: values.get(key, "") for key in fields})
    samples, free = [], 0
    deadline = monotonic() + 27
    while True:
        owners, seen = [], set()
        for line in Path("/proc/locks").read_text().splitlines():
            parts = line.split()
            if len(parts) < 8 or parts[1] != "FLOCK":
                continue
            major, minor, inode = parts[5].split(":")
            if (int(major, 16), int(minor, 16), int(inode)) != match:
                continue
            pid = int(parts[4])
            holder_key = (pid, parts[3])
            if holder_key in seen:
                continue
            seen.add(holder_key)
            holder = {"mode": parts[3], "pid": pid}
            try:
                proc = Path("/proc", str(pid))
                comm = (proc / "comm").read_text().strip()
                holder["command"] = comm if re.fullmatch(r"[A-Za-z0-9._-]{1,24}", comm) else None
                holder["unit"] = next((name for name in units if name in (proc / "cgroup").read_text()), None)
                ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
                uptime = float(Path("/proc/uptime").read_text().split()[0])
                holder["age_seconds"] = round(max(0, uptime - int(ticks) / os.sysconf("SC_CLK_TCK")), 2)
            except (OSError, ValueError, IndexError):
                pass
            owners.append(holder)
        samples.append({"at": datetime.now(timezone.utc).isoformat(), "owners": owners})
        free = free + 1 if not owners else 0
        if free >= 5 or monotonic() >= deadline:
            break
        sleep(0.5)
    return {"schema": SCHEMA, "state": "OBSERVED", "slot": slot, "product_sha": product,
            "requested_source_tree": tree, "source_sha": candidate, "source_tree": current["source_tree"],
            "image_id": current["image_id"], "release_attempt": current["attempt"], "mode": mode,
            "heartbeat_at": clock(heartbeat), "orders_guard": "BLOCKED", "real_orders_sent": orders,
            "read_only": True, "ppi_watch_queried": False, "provider_requests_generated": 0,
            "deploy_lock_samples": samples, "units": power}


def host_capacity_diagnostic(product, tree, slot):
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, database_snapshot, decode, read_regular
    from scripts.porota_rootless_jobs import scheduler_lock
    from scripts.rc6_installed_runtime_metrics import _host_capacity

    identity = Identity.current()
    manager = Host(ROOT, identity)
    with scheduler_lock(identity):
        current = decode(read_regular(identity.state / "current.json"))
        guard = current.get("health", {}).get("orders_guard")
        require(current["source_sha"] == candidate and guard == "BLOCKED", "INSTALLED_PAPER_GUARD_REQUIRED")
        require(manager.boundary() == current["daemon_id"], "HOST_DOCKER_IDENTITY_MISMATCH")
        database = database_snapshot(ROOT / DB_RELATIVE)
        require(database == current["database"], "DATABASE_IDENTITY_MISMATCH")
        if current["state"] == "VALIDADO_RUNTIME":
            require(current["source_tree"] == tree and current["deployment_sha"] == product,
                    "INSTALLED_RELEASE_OR_PRODUCT_TREE_MISMATCH")
        else:
            failed = decode(read_regular(identity.state / "attempts/46749181424-1/receipt.json"))
            require(current["state"] == "NO_VERIFICADO" and current.get("fix_forward_ready") is True
                    and failed.get("cleanup", {}).get("state") == "COMPLETE"
                    and failed.get("source_tree") == tree and failed.get("deployment_sha") == product
                    and failed.get("database") == database, "FAILED_ATTEMPT_CLEANUP_UNVERIFIED")
        manager.check_inventory(current)
        started = {role: manager.check_role(current, role)["State"]["Running"] for role in current["roles"]}
        require(current["state"] == "VALIDADO_RUNTIME" or not any(started.values()),
                "PREVIOUS_RUNTIME_RESTARTED")
        capacity = _host_capacity(manager)
        capacity["host_process_allowed_cpus"] = sorted(os.sched_getaffinity(0))
        require(capacity["memory_bytes"].get("MemTotal", 0) > 0 and capacity["visible_logical_cpus"] > 0,
                "HOST_CAPACITY_UNVERIFIED")
        return {"schema": SCHEMA, "state": "OBSERVED", "slot": slot, "observed_at": datetime.now(timezone.utc).isoformat(),
                "product_sha": product, "requested_source_tree": tree, "source_sha": candidate,
                "source_tree": current["source_tree"], "image_id": current["image_id"],
                "release_attempt": current["attempt"], "runtime_state": current["state"],
                "fix_forward_ready": current.get("fix_forward_ready") is True, "running_roles": started,
                "host": capacity, "orders_guard": guard, "real_orders_sent": database["real_orders_sent"],
                "read_only": True, "ppi_watch_queried": False, "provider_requests_generated": 0}


def archive_source_counts(database, cold, deadline):
    from scripts.rc6_iol_installed_inventory import SOURCES, _history_sources

    def read_only(path):
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.2)
        return closing(connection)

    with read_only(database) as db:
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 2000)
        candles, last_end = db.execute("SELECT COUNT(*),MAX(bar_end) FROM candle_versions").fetchone()
        require(candles == 0 or instant(last_end) is not None, "ARCHIVE_BAR_CLOCK_INVALID")

    with read_only(cold) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        versions, reason = _history_sources(db, deadline, "history_versions_v2", seconds=120)
        require(versions is not None, reason)
        # The canonical table lacks a covering source index. Conditional counts
        # read it once without allocating a full-table temporary sort.
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 2000)
        counts = ", ".join("COUNT(CASE WHEN source = ? THEN 1 END)" for _ in SOURCES)
        total, *by_source = db.execute(f"SELECT COUNT(*), {counts} FROM history_canonical_v2", SOURCES).fetchone()
    canonical = {source: count for source, count in zip(SOURCES, by_source) if count}
    if other := total - sum(by_source):
        canonical["OTHER"] = other
    require(monotonic() < deadline, "ARCHIVE_SOURCE_COUNTS_DEADLINE")
    return {"candle_versions": candles, "max_bar_end": clock(last_end),
            "history_versions": sum(row["rows"] for row in versions),
            "versions_by_source": {row["source"]: row["rows"] for row in versions},
            "history_canonical": total, "canonical_by_source": canonical}


def fci_paper_inventory_diagnostic(database, path, candidate, tree, *, include_tick=False):
    """Read only the latest PAPER receipt and aggregate invalid cached identities."""
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
            db.execute("PRAGMA query_only=ON")
            deadline = monotonic() + .6
            db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
            event = db.execute("""SELECT event_at,source,
                CASE WHEN length(CAST(detail AS BLOB))<=? THEN detail END
                FROM paper_events
                WHERE event_type='FCI_PAPER_TICK' ORDER BY julianday(event_at) DESC,id DESC LIMIT 1""",
                (32768 if include_tick else 1000,)).fetchone()
        if not event or event[1] != "PRODUCTION_PAPER" or not isinstance(event[2], str):
            return {"state": "NO_VERIFICADO", "reason": "FCI_TICK_UNAVAILABLE"}
        tick = json.loads(event[2])
        at = instant(tick.get("evaluated_at"))
        event_at = instant(event[0])
        if (not at or not event_at or event_at < at or tick.get("release") != [candidate, tree]
                or tick.get("real_routes_used") != []):
            return {"state": "NO_VERIFICADO", "reason": "FCI_TICK_NOT_BOUND"}
        if include_tick:
            outcomes = Counter((code(mapping(row).get("state")), code(mapping(row).get("code")))
                               for row in (tick.get("instrument_results") or [])[:64])
            return {"state": "OBSERVED", "clock": at.isoformat(), "event_at": event_at.isoformat(),
                    "session_date_ar": at.astimezone(ART).date().isoformat(), "tick_state": code(tick.get("state")),
                    "code": code(tick.get("code")), "real_routes_used": 0,
                    "instrument_outcomes": [[state, why, total] for (state, why), total in outcomes.items()]} | (
                        native_source_fields(tick, codes=("worker",), schemas=("paper_policy",),
                            numbers=("native_symbols", "native_ars", "mandated_classes", "unevaluated_instruments",
                                     "truncated_instruments")))
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            metadata = os.fstat(stream.fileno())
            require(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1 and 0 < metadata.st_size <= 8*1024**2,
                    "FCI_REFERENCE_FILE_INVALID")
            raw = stream.read(metadata.st_size + 1)
            require(len(raw) == metadata.st_size, "FCI_REFERENCE_FILE_CHANGED")
        ref = json.loads(raw)
        if ((ref.get("schema"), ref.get("source"), ref.get("decision_effect")) !=
                ("rc6-iol-family-reference-v1", "IOL_REST", "OBSERVE_ONLY")
                or ref.get("real_money_authorized") is not False):
            return {"state": "NO_VERIFICADO", "reason": "FCI_REFERENCE_ENVELOPE_UNVERIFIED"}
        seen = datetime.fromtimestamp(metadata.st_mtime, timezone.utc)
        result = {"state": "OBSERVED", "clock": clock(tick["evaluated_at"]), "code": code(tick.get("code")),
                  "market_cache_clock": clock(ref.get("refreshed_at")), "file_clock": seen.isoformat(),
                  "file_predates_tick": seen <= at}
        assets = ref.get("fci_asset_references")
        if not isinstance(assets, dict):
            return {**result, "symbols": None, "violations": {"MISSING_OR_NON_OBJECT_ASSET_INVENTORY": 1}}
        problems = Counter()
        samples = []
        for symbol, value in assets.items():
            if not isinstance(value, dict):
                reasons = ["ASSET_ROW_NOT_OBJECT"]
            else:
                observed = instant(value.get("observed_at"))
                reasons = [reason for reason, mismatch in
                           (("SYMBOL_MISMATCH", value.get("asset") != symbol),
                            ("MARKET_MISMATCH", value.get("market") != "BCBA"),
                            ("TRANSPORT_MISMATCH", value.get("transport") != "IOL_REST"),
                            ("OBSERVED_AT_INVALID", observed is None),
                            ("OBSERVED_AFTER_TICK", observed is not None and observed > at)) if mismatch]
            problems.update(reasons)
            if reasons and len(samples) < 8 and re.fullmatch(r"[A-Z0-9._-]{1,40}", symbol):
                samples.append({"instrument": symbol, "reasons": reasons})
        return {**result, "symbols": len(assets), "violations": dict(problems), "examples": samples}
    except (OSError, TypeError, ValueError, sqlite3.Error, AttributeError, KeyError) as error:
        if include_tick:
            return {"state": "NO_VERIFICADO", "reason": "FCI_TICK_READ_UNAVAILABLE",
                    "failure_type": type(error).__name__, "sqlite_error": code(getattr(error, "sqlite_errorname", None))}
        return {"state": "NO_VERIFICADO", "reason": "FCI_INVENTORY_READ_UNAVAILABLE"}


def timer_properties_request(request, standard):
    """Explicit installed coordinates may differ from HEAD after a failed deploy.

    {"schema":"porota.rc6.supervision.request.v1","slot":"YYYY-MM-DDTHH-MM",
     "detail":"SYSTEMD_TIMER_PROPERTIES_READONLY","product_sha":"<installed deployment SHA>",
     "source_sha":"<installed build SHA>","source_tree":"<installed tree SHA>",
     "image_id":"sha256:<installed image digest>"}
    """
    require(isinstance(request, dict) and set(request) == set(standard) | {"detail", "product_sha", "source_sha", "source_tree", "image_id"}
            and all(request.get(k) == v for k, v in standard.items()) and request.get("detail") == TIMER_PROPERTIES_DETAIL
            and all(REVISION.fullmatch(str(request.get(key, ""))) for key in ("product_sha", "source_sha", "source_tree"))
            and re.fullmatch(r"sha256:[0-9a-f]{64}", str(request.get("image_id", ""))), "TIMER_PROPERTIES_REQUEST_INVALID")


def literal_timer_properties(*, run=subprocess.run, units=TIMER_PROPERTY_UNITS):
    """Read the two schedule properties of the selected fixed units."""
    results, total = [], 0
    for unit in units:
        entry = {"unit": unit}
        for include_all, tag in ((False, "without_all"), (True, "with_all")):
            command = ("/usr/bin/systemctl", "show", unit, "--no-pager",
                       "--property=" + ",".join(TIMER_PROPERTY_NAMES)) + (("--all",) if include_all else ())
            response = run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2, check=False)
            raw = response.stdout.decode("utf-8") if isinstance(response.stdout, bytes) else response.stdout
            require(isinstance(raw, str), "TIMER_PROPERTIES_OUTPUT_INVALID")
            total += len(raw.encode())
            require(len(raw.encode()) <= 8192, "TIMER_PROPERTIES_OUTPUT_LIMIT")
            values = {name: [] for name in TIMER_PROPERTY_NAMES}
            for line in raw.splitlines():
                key, equal, value = line.partition("=")
                require(equal and key in values, "TIMER_PROPERTIES_UNEXPECTED_FIELD")
                values[key].append(value)
            entry[tag] = {"exit_code": response.returncode, "stdout": raw, "stdout_bytes": len(raw.encode()),
                "properties": {key: {"present": bool(value), "empty": bool(value) and all(item == "" for item in value),
                    "occurrences": len(value), "values": value, "value": " ".join(value) if value else None}
                    for key, value in values.items()}}
        results.append(entry)
    result = {"scope": TIMER_PROPERTIES_DETAIL, "units": results, "property_names": list(TIMER_PROPERTY_NAMES),
            "literal_stdout_bytes": total, "maximum_receipt_bytes": TIMER_PROPERTIES_BYTES,
            "maximum_stdout_bytes_per_command": 8192, "commands": 2 * len(units),
            "timeout_seconds_per_command": 2, "provider_requests_generated": 0}
    require(len(json.dumps(result, allow_nan=False).encode()) <= TIMER_PROPERTIES_BYTES, "TIMER_PROPERTIES_RECEIPT_LIMIT")
    return result


def timer_properties_diagnostic(product, tree, slot, request):
    timer_properties_request(request, {"schema": REQUEST, "slot": slot})
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host

    identity = Identity.current()
    with scheduler_lock(identity):
        _manager, current, _release = verified_host(ROOT, identity)
        require((current["deployment_sha"], current["source_sha"], current["source_tree"], current["image_id"])
                == (request["product_sha"], request["source_sha"], request["source_tree"], request["image_id"])
                and candidate == request["source_sha"], "TIMER_PROPERTIES_INSTALLED_RELEASE_MISMATCH")
        before = database_snapshot(ROOT / DB_RELATIVE)
        require(before == current["database"] and current["health"]["orders_guard"] == "BLOCKED", "PAPER_DATABASE_SAFETY")
        observed = literal_timer_properties()
        after = database_snapshot(ROOT / DB_RELATIVE)
        require(after == before, "TIMER_PROPERTIES_DATABASE_OR_GUARD_CHANGED")
        receipt = {"schema": SCHEMA, "state": "OBSERVED", "slot": slot,
            "observed_at": datetime.now(timezone.utc).isoformat(), "requested_product_sha": product,
            "requested_source_tree": tree, "product_sha": current["deployment_sha"],
            "source_sha": candidate, "source_tree": current["source_tree"], "image_id": current["image_id"],
            "release_attempt": current["attempt"], "timer_properties": observed,
            "orders_guard": "BLOCKED", "real_orders_sent": before["real_orders_sent"],
            "real_orders_sent_after": after["real_orders_sent"], "read_only": True,
            "provider_requests_generated": 0, "ppi_watch_queried": False, "host_db_writes": 0, "browser_used": False}
        require(len(json.dumps(receipt, allow_nan=False).encode()) <= TIMER_PROPERTIES_BYTES, "TIMER_PROPERTIES_RECEIPT_LIMIT")
        return receipt


def lock_custody_request(request, standard):
    """The only inspected file is the installed account's source-cycle lock."""
    require(isinstance(request, dict) and set(request) == set(standard) | {"detail", "product_sha", "source_sha", "source_tree", "image_id"}
            and all(request.get(k) == v for k, v in standard.items()) and request.get("detail") == LOCK_CUSTODY_DETAIL
            and all(REVISION.fullmatch(str(request.get(key, ""))) for key in ("product_sha", "source_sha", "source_tree"))
            and re.fullmatch(r"sha256:[0-9a-f]{64}", str(request.get("image_id", ""))), "LOCK_CUSTODY_REQUEST_INVALID")


def lock_custody_values(state, owner_uid):
    """Metadata only: no child open, content read, flock, creation or chmod."""
    state = Path(state).absolute()
    require(type(owner_uid) is int and owner_uid >= 0
            and not any(item.is_symlink() for item in (state, *state.parents)), "LOCK_CUSTODY_STATE_PATH_UNSAFE")

    def fields(meta):
        kinds = ((stat.S_ISREG, "REGULAR"), (stat.S_ISDIR, "DIRECTORY"), (stat.S_ISLNK, "SYMLINK"),
                 (stat.S_ISFIFO, "FIFO"), (stat.S_ISSOCK, "SOCKET"), (stat.S_ISBLK, "BLOCK"), (stat.S_ISCHR, "CHARACTER"))
        return {"exists": True, "type": next((name for match, name in kinds if match(meta.st_mode)), "OTHER"),
                "mode": oct(stat.S_IMODE(meta.st_mode)), "uid": meta.st_uid, "gid": meta.st_gid,
                "device": meta.st_dev, "inode": meta.st_ino, "nlink": meta.st_nlink, "size_bytes": meta.st_size}

    descriptor = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        parent = os.fstat(descriptor)
        require(stat.S_ISDIR(parent.st_mode), "LOCK_CUSTODY_STATE_NOT_DIRECTORY")

        def leaf():
            try:
                return fields(os.stat(SOURCE_CYCLE_LOCK, dir_fd=descriptor, follow_symlinks=False))
            except FileNotFoundError:
                return {"exists": False}

        observed = leaf()
        named_parent = state.lstat()
        require(fields(parent) == fields(named_parent) and fields(parent) == fields(os.fstat(descriptor))
                and observed == leaf(), "LOCK_CUSTODY_CHANGED_DURING_SAMPLE")
        parent_values = fields(parent)
        parent_values["matches_private_state_custody"] = (parent.st_uid == owner_uid and not parent.st_mode & 0o077)
        observed["matches_user_lock_custody"] = (observed.get("type") == "REGULAR"
            and observed.get("uid") == owner_uid and observed.get("nlink") == 1
            and not int(observed.get("mode", "0o777"), 8) & 0o077)
        result = {"scope": LOCK_CUSTODY_DETAIL, "fixed_relative_name": SOURCE_CYCLE_LOCK,
                  "expected_owner_uid": owner_uid, "state_directory": parent_values, "lock_lstat": observed,
                  "metadata_stable_during_sample": True, "child_file_opened": False, "file_contents_read": False,
                  "permissions_changed": False, "flock_performed": False, "lock_created": False}
        require(len(json.dumps(result, allow_nan=False).encode()) <= LOCK_CUSTODY_BYTES, "LOCK_CUSTODY_RECEIPT_LIMIT")
        return result
    finally:
        os.close(descriptor)


def lock_custody_diagnostic(product, tree, slot, request):
    lock_custody_request(request, {"schema": REQUEST, "slot": slot})
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host

    identity = Identity.current()
    with scheduler_lock(identity):
        _manager, current, _release = verified_host(ROOT, identity)
        require((current["deployment_sha"], current["source_sha"], current["source_tree"], current["image_id"])
                == (request["product_sha"], request["source_sha"], request["source_tree"], request["image_id"])
                and candidate == request["source_sha"], "LOCK_CUSTODY_INSTALLED_RELEASE_MISMATCH")
        before = database_snapshot(ROOT / DB_RELATIVE)
        require(before == current["database"] and current["health"]["orders_guard"] == "BLOCKED"
                and type(before.get("real_orders_sent")) is int and before["real_orders_sent"] == 0,
                "PAPER_DATABASE_SAFETY")
        observed = lock_custody_values(identity.state, identity.uid)
        observed["holder_sample"] = source_cycle_holder_sample(observed["lock_lstat"], identity.uid)
        after = database_snapshot(ROOT / DB_RELATIVE)
        require(after == before and type(after.get("real_orders_sent")) is int and after["real_orders_sent"] == 0,
                "LOCK_CUSTODY_DATABASE_OR_GUARD_CHANGED")
        receipt = {"schema": SCHEMA, "state": "OBSERVED", "slot": slot,
            "observed_at": datetime.now(timezone.utc).isoformat(), "requested_product_sha": product,
            "requested_source_tree": tree, "product_sha": current["deployment_sha"],
            "source_sha": candidate, "source_tree": current["source_tree"], "image_id": current["image_id"],
            "release_attempt": current["attempt"], "lock_custody": observed, "database_identity": before,
            "orders_guard": "BLOCKED", "real_orders_sent": before["real_orders_sent"],
            "real_orders_sent_after": after["real_orders_sent"], "read_only": True,
            "provider_requests_generated": 0, "ppi_watch_queried": False, "host_db_writes": 0, "browser_used": False}
        require(len(json.dumps(receipt, allow_nan=False).encode()) <= LOCK_CUSTODY_BYTES, "LOCK_CUSTODY_RECEIPT_LIMIT")
        return receipt


def source_cycle_holder_sample(meta, uid):
    """Read kernel lock metadata for this inode and identify only known same-user jobs."""
    if not meta.get("matches_user_lock_custody"):
        return {"state": "UNAVAILABLE", "reason": "LOCK_CUSTODY_UNVERIFIED"}
    try:
        with Path("/proc/locks").open("r", encoding="ascii") as stream:
            snapshot = stream.read(1024 * 1024 + 1)
        if len(snapshot) > 1024 * 1024:
            return {"state": "UNAVAILABLE", "reason": "LOCK_TABLE_READ_LIMIT"}
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError):
        return {"state": "UNAVAILABLE", "reason": "KERNEL_LOCK_TABLE_UNAVAILABLE"}
    device = (os.major(meta["device"]), os.minor(meta["device"]), meta["inode"])
    holders = []
    for line in snapshot.splitlines():
        match = re.fullmatch(r"\d+:\s+FLOCK\s+ADVISORY\s+WRITE\s+(\d+)\s+([\da-f]+):([\da-f]+):(\d+)\s+0\s+EOF", line)
        if not match or (int(match[2], 16), int(match[3], 16), int(match[4])) != device:
            continue
        pid = int(match[1])
        proc = Path("/proc") / str(pid)
        holder = {"pid": pid, "role": "UNCLASSIFIED", "process_age_seconds": None}
        try:
            if proc.stat().st_uid == uid:
                start = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
                holder["process_age_seconds"] = round(max(0, uptime - start / os.sysconf("SC_CLK_TCK")), 1)
                with (proc / "cmdline").open("rb") as command:
                    args = command.read(8192).split(b"\0")
                if any(value.rsplit(b"/", 1)[-1] in (b"rc6_source_cycle_dispatch.py", b"scripts.rc6_source_cycle_dispatch")
                       for value in args):
                    holder["role"] = "IOL_SOURCE_CYCLE_DISPATCH"
                elif b"--refresh-release-evidence" in args:
                    holder["role"] = "RC6_RELEASE_EVIDENCE"
        except (OSError, IndexError, ValueError):
            pass
        holders.append(holder)
    return {"state": "OBSERVED", "locked": bool(holders), "holders": holders}


BBAR_EXIT_CASE = "BBAR_20260914"
BBAR_PAPER_ID = "PAPER-38a2bbea395e4646bc9688b155a3b8e0"
BBAR_IDENTITY = ("BBAR", "ACCIONES", "BYMA", "ARS", "A-24HS")
BBAR_EXIT_WINDOW = ("2026-09-14T16:40:00-03:00", "2026-09-14T17:00:00-03:00")


def native_bbar_exit_case(database):
    """Read one published PAPER case and the indexed final minutes of its original session."""
    gaps = {}
    deadline = monotonic() + 1.5
    output = {"case": BBAR_EXIT_CASE, "paper_id": BBAR_PAPER_ID, "session_art": "2026-09-14",
              "identity": list(BBAR_IDENTITY), "window_art": list(BBAR_EXIT_WINDOW),
              "query_only": True, "sql_seconds": 1.5, "event_row_limit": 64, "book_row_limit": 512,
              "gaps": gaps}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("PRAGMA query_only").fetchone()[0] != 1:
            raise ValueError("BBAR_CASE_QUERY_ONLY_REQUIRED")
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 500)

        def sample(key, sql, args=()):
            if monotonic() >= deadline:
                gaps[key] = "BBAR_CASE_SQL_BUDGET"
                return []
            try:
                return [dict(row) for row in db.execute(sql, args)]
            except sqlite3.Error as exc:
                gaps[key] = code(getattr(exc, "sqlite_errorname", None)) or "BBAR_CASE_QUERY_UNAVAILABLE"
                return []

        case = sample("position", """SELECT source,symbol,asset_class,market,currency,settlement,
            opened_at,closed_at,status,close_reason,CASE WHEN length(CAST(features_json AS BLOB))<=65536
                THEN features_json END AS features
            FROM paper_positions WHERE paper_id=?""", (BBAR_PAPER_ID,))
        position = case[0] if case else {}
        fields = ("symbol", "asset_class", "market", "currency", "settlement")
        opened, closed = instant(position.get("opened_at")), instant(position.get("closed_at"))
        if (position.get("source") != "PRODUCTION_PAPER" or
                tuple(position.get(key) for key in fields) != BBAR_IDENTITY or not opened or not closed or
                opened.astimezone(ART).date().isoformat() != output["session_art"] or
                closed.astimezone(ART).date().isoformat() != output["session_art"]):
            gaps.setdefault("position", "BBAR_POSITION_IDENTITY_OR_SESSION_UNAVAILABLE")
        position_terms = native_source_fields(position, codes=("status", "close_reason"), clocks=("opened_at", "closed_at"))
        policy = mapping(payload(position.get("features")).get("exit_policy"))
        hold = policy.get("max_hold_minutes")
        if isinstance(hold, str) and re.fullmatch(r"[1-9][0-9]{0,3}", hold):
            hold = int(hold)
        position_terms["recorded_max_hold_minutes"] = hold if type(hold) is int and 0 < hold <= 1440 else None
        position_terms["recorded_eod_at"] = clock(policy.get("eod_at"))
        output["position"] = position_terms if "position" not in gaps else None
        due = None

        if output["position"] is not None:
            intent_rows = sample("intent", """SELECT state,cause,due_at,supervised_at,attempts
                FROM paper_exit_intents WHERE paper_id=?""", (BBAR_PAPER_ID,))
            intent = intent_rows[0] if intent_rows else {}
            due = instant(intent.get("due_at"))
            output["intent"] = native_source_fields(intent, codes=("state", "cause"), numbers=("attempts",),
                                                    clocks=("due_at", "supervised_at"))
            fills = sample("sell_fills", """SELECT f.filled_at,b.book_at FROM paper_fills f
                INDEXED BY idx_spot_fills_position_side LEFT JOIN paper_book_consumption b ON b.fill_id=f.id
                WHERE f.paper_id=? AND f.side='SELL_SIMULATED' AND f.source='PRODUCTION_PAPER' LIMIT 65""", (BBAR_PAPER_ID,))
            output["sell_fills"] = {"row_count": min(len(fills), 64), "truncated": len(fills) > 64,
                "clocks": sorted([native_source_fields(row, clocks=("filled_at", "book_at")) for row in fills[:64]],
                                 key=lambda row: row.get("filled_at") or "")}
            rounds = sample("assessment", """SELECT phase,evaluated_at,CASE WHEN length(CAST(evidence_json AS BLOB))<=8192
                THEN evidence_json END AS evidence FROM paper_exit_assessments WHERE paper_id=? LIMIT 2""", (BBAR_PAPER_ID,))
            output["assessments"] = [{**native_source_fields(row, codes=("phase",), clocks=("evaluated_at",)),
                **native_source_fields(payload(row.get("evidence")), codes=("state", "hold_cause", "price_state"),
                                       flags=("eod_due",), clocks=("book_at", "received_at"))} for row in rounds]
            triggers = sample("triggers", """SELECT cause,evaluated_at,book_at,received_at
                FROM paper_exit_triggers WHERE paper_id=?""", (BBAR_PAPER_ID,))
            output["trigger"] = (native_source_fields(triggers[0], codes=("cause",),
                clocks=("evaluated_at", "book_at", "received_at")) if triggers else None)
            events = sample("events", """SELECT event_at,event_type,CASE WHEN event_type='PAPER_EXIT_STATE'
                THEN substr(detail,1,instr(detail,';')-1) END AS exit_state
                FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
                WHERE event_type IN ('PAPER_EXIT_STATE','PAPER_FILLED_SELL','EXIT_BOOK_ERROR',
                                     'EXIT_PENDING_NO_LIQUIDITY','EXIT_PENDING_COST_CONTRACT','EXIT_PENDING_IDENTITY_MISMATCH')
                  AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?)
                  AND source='PRODUCTION_PAPER' AND paper_id=? ORDER BY id LIMIT 65""", (*BBAR_EXIT_WINDOW, BBAR_PAPER_ID))
            output["events"] = {"row_count": min(len(events), 64), "truncated": len(events) > 64,
                "clocks": [native_source_fields(row, codes=("event_type", "exit_state"), clocks=("event_at",))
                           for row in events[:64]]}

        books = sample("book_window", """SELECT observed_at,book_at,market,currency,
            CAST(bid AS REAL)>0 AND CAST(bid_size AS REAL)>0 AS positive_bid_depth
            FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd
            WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?)
              AND source='PRODUCTION_PAPER' AND symbol=? AND asset_class=? AND settlement=?
            ORDER BY julianday(observed_at),id LIMIT 513""", (*BBAR_EXIT_WINDOW, BBAR_IDENTITY[0], BBAR_IDENTITY[1], BBAR_IDENTITY[4]))
        exact = [row for row in books[:512] if (row["market"], row["currency"]) == BBAR_IDENTITY[2:4]]
        causal = [row for row in exact if (source_at := instant(row["book_at"])) and
                  (received_at := instant(row["observed_at"])) and source_at <= received_at]
        positive = [row for row in causal if row["positive_bid_depth"] == 1]
        after_intent = next((row for row in positive
                             if due and closed and due <= instant(row["observed_at"]) <= closed), None)
        output["books"] = {"row_count_symbol_family_settlement": min(len(books), 512),
            "exact_identity_rows": len(exact), "causal_book_clock_rows": len(causal),
            "positive_bid_depth_rows": len(positive), "truncated": len(books) > 512,
            "first_with_positive_depth": native_source_fields(positive[0], clocks=("book_at", "observed_at")) if positive else None,
            "last_with_positive_depth": native_source_fields(positive[-1], clocks=("book_at", "observed_at")) if positive else None,
            "first_positive_between_intent_and_close": native_source_fields(after_intent, clocks=("book_at", "observed_at")) if after_intent else None}
        oldest = sample("book_retention", """SELECT observed_at FROM market_snapshots
            INDEXED BY idx_shadow_snapshot_observed_jd WHERE julianday(observed_at)>0
            ORDER BY julianday(observed_at),id LIMIT 1""")
        output["oldest_book_receipt_at"] = clock(oldest[0]["observed_at"]) if oldest else None
        output["oldest_event_by_type"] = {}
        for kind in ("PAPER_EXIT_STATE", "PAPER_FILLED_SELL", "EXIT_BOOK_ERROR"):
            earliest = sample("event_retention_" + kind, """SELECT event_at FROM paper_events
                INDEXED BY idx_shadow_event_type_at_jd WHERE event_type=? AND julianday(event_at)>0
                ORDER BY julianday(event_at) LIMIT 1""", (kind,))
            output["oldest_event_by_type"][kind] = clock(earliest[0]["event_at"]) if earliest else None
    output["state"] = "OBSERVED" if output["position"] is not None else "NO_VERIFICADO"
    return output


def native_signal_lab_checkpoint(root, cut, source_sha, tree):
    """Read one indexed role from the current worker checkpoint without opening a writer."""
    from types import SimpleNamespace
    from zlib import error as DeflateError
    from rc6_shadow_runtime.checkpoint_parts import DeflateRole, HEADER_BYTES, PREFIX, TAIL_BYTES, _index
    from rc6_shadow_runtime.entry_signals import MAX_ACTIVE, MAX_ARCHIVED, SCHEMA as ENTRY_SCHEMA, _fingerprint
    from rc6_shadow_runtime.persistence import EvidenceFiles
    from rc6_shadow_runtime.timing import (PUBLICATION_COORDINATES, PUBLICATION_HISTORY_FILE,
        PUBLICATION_HISTORY_LIMIT, PUBLICATION_HISTORY_SCHEMA)
    from scripts.porota_rootless_host import no_alias

    limit = 4 * 1024**2
    deadline = monotonic() + 2
    result = {"state": "NO_VERIFICADO", "role": "entry_signals", "read_only": True,
              "raw_rows_exported": False, "maximum_role_bytes": limit}
    try:
        pointer = mapping(cut.get("pointer"))
        manifest = mapping(cut.get("manifest"))
        report = mapping(cut.get("report"))
        lab = mapping(report.get("entry_signal_lab"))
        as_of = clock(lab.get("as_of"))
        require(as_of and as_of == clock(report.get("as_of")) and pointer,
                "SIGNAL_LAB_PUBLISHED_CLOCK_UNBOUND")
        files = EvidenceFiles(no_alias(root), payload_limit=256 * 1024)
        history = mapping(files.read(PUBLICATION_HISTORY_FILE))
        observations = history.get("observations")
        require(history.get("schema") == PUBLICATION_HISTORY_SCHEMA and history.get("source_sha") == source_sha
                and history.get("source_tree") == tree and isinstance(observations, list)
                and 0 < len(observations) <= PUBLICATION_HISTORY_LIMIT, "SIGNAL_LAB_PUBLICATION_RELEASE_UNBOUND")
        observed = mapping(observations[-1])
        require(all(pointer.get(key) == observed.get(key) for key in PUBLICATION_COORDINATES)
                and clock(observed.get("source_as_of")) == as_of and files.read("CURRENT.json") == pointer,
                "SIGNAL_LAB_PUBLICATION_ADVANCED")

        path = files.path("checkpoint.json.gz")
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "SIGNAL_LAB_CHECKPOINT_FILE_INVALID")
            layout = _index(stream)
            require(layout is not None, "SIGNAL_LAB_CHECKPOINT_INDEX_MISSING")
            info = mapping(layout["roles"].get("entry_signals"))
            require(all(type(info.get(key)) is int for key in ("compressed_start", "compressed_bytes", "raw_start", "raw_bytes"))
                    and 0 < info["compressed_bytes"] <= limit and 0 < info["raw_bytes"] <= limit
                    and HEADER_BYTES <= info["compressed_start"] <= before.st_size - 8 - info["compressed_bytes"]
                    and len(PREFIX) <= info["raw_start"]
                    and type(layout.get("raw_envelope_bytes")) is int
                    and info["raw_start"] + info["raw_bytes"] <= layout["raw_envelope_bytes"] - TAIL_BYTES
                    and re.fullmatch(r"[0-9a-f]{64}", str(info.get("sha256", ""))), "SIGNAL_LAB_ROLE_RANGE_UNVERIFIED")
            # DeflateRole validates the raw byte count and SHA256 of this one role.
            # CheckpointParts.__enter__ would decompress the full checkpoint and can write a legacy tempfile.
            raw = bytearray()
            for block in DeflateRole(SimpleNamespace(_fd=stream.fileno), info).iter_bytes():
                require(monotonic() < deadline, "SIGNAL_LAB_ROLE_READ_BUDGET")
                raw.extend(block)
            role = mapping(json.loads(raw))
            identity = lambda meta: (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns, meta.st_nlink)
            require(identity(before) == identity(os.fstat(stream.fileno())) == identity(path.lstat()),
                    "SIGNAL_LAB_CHECKPOINT_CHANGED")

        role_fingerprint = role.get("configuration_fingerprint")
        cut_fingerprint = manifest.get("configuration_fingerprint")
        require(role.get("schema") == ENTRY_SCHEMA and role.get("checkpoint_sha256") == _fingerprint(role)
                and re.fullmatch(r"[0-9a-f]{64}", str(role_fingerprint))
                and re.fullmatch(r"[0-9a-f]{64}", str(cut_fingerprint)), "SIGNAL_LAB_CHECKPOINT_FINGERPRINT_MISMATCH")
        native = count(role.get("native_decisions_observed"))
        registered, retired, censored = (count(role.get(key)) for key in ("registered", "retired", "censored"))
        require(clock(role.get("last_as_of")) == as_of and native is not None
                and native == count(lab.get("native_decisions_observed")) and registered is not None
                and registered == count(lab.get("registered")) and retired is not None and censored is not None,
                "SIGNAL_LAB_CHECKPOINT_CLOCK_OR_COUNTER_MISMATCH")
        active, archive, rejected = (role.get(key) for key in ("active", "archive", "rejections"))
        require(isinstance(active, dict) and len(active) <= MAX_ACTIVE and isinstance(archive, list)
                and len(archive) <= MAX_ARCHIVED and registered == len(active) + retired and len(archive) <= retired
                and isinstance(rejected, dict) and all(count(value) is not None for value in rejected.values()),
                "SIGNAL_LAB_CHECKPOINT_COUNTERS_INVALID")
        labels = Counter()
        for record in (*active.values(), *archive):
            values = mapping(record).get("labels")
            require(isinstance(values, list) and len(values) <= 4, "SIGNAL_LAB_CHECKPOINT_LABELS_INVALID")
            for item in values:
                status = code(mapping(item).get("status"))
                labels[status if status in {"MEDIDO", "NO_VERIFICADO"} else "OTHER_STATUS"] += 1
        rejection_codes = Counter()
        for reason, n in rejected.items():
            key = code(reason)
            rejection_codes[key if key and key.startswith(("NATIVE_", "ENTRY_", "FUTURE_", "STRATEGY_", "IMMUTABLE_",
                                                           "EXACT_", "FROZEN_", "UNREGISTERED_", "OUTCOME_", "INVALID_"))
                            else "OTHER_REJECTION"] += n
        require(files.read("CURRENT.json") == pointer and monotonic() < deadline, "SIGNAL_LAB_PUBLICATION_ADVANCED_OR_BUDGET")
        return {**result, "state": "OBSERVED", "cut_as_of": as_of, "native_decisions_observed": native,
                "generation_id": pointer["generation_id"], "configuration_fingerprint": cut_fingerprint,
                "entry_configuration_fingerprint": role_fingerprint, "checkpoint_fingerprint": role["checkpoint_sha256"],
                "role_sha256": info["sha256"], "role_raw_bytes": info["raw_bytes"], "registered": registered,
                "retired": retired, "censored": censored, "active": len(active), "archived_retained": len(archive),
                "labels_by_status": dict(labels), "rejections": dict(rejection_codes)}
    except (OSError, EOFError, DeflateError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        return {**result, "reason": code(str(exc)) or "SIGNAL_LAB_CHECKPOINT_READ_UNAVAILABLE"}


def native_signal_lab_state(database, *, detail_release=None):
    """Read the same SHADOW cut as Signals and Experiments, returning only the denominator and explanation."""
    from rc6_trader_dashboard.datasets import _signal_lab_rows
    from rc6_trader_dashboard.projection import Projection, Store

    with Store(database) as store:
        projection = Projection(store)
        page = _signal_lab_rows(projection)
        cut = projection.__dict__.get("shadow_history", projection.shadow)
        report = mapping(cut.get("report"))
        lab = mapping(report.get("entry_signal_lab"))
        observation = {"state": page.state, "as_of": clock(page.as_of), "visible_total": count(page.total),
                "reason": (page.reason or (page.empty_message if page.total == 0 else ""))[:350],
                "cut_state": code(cut.get("state")), "cut_reason": code(cut.get("reason")),
                "cut_as_of": clock(report.get("as_of")), "producer_status": code(lab.get("status")),
                "declared_cohorts": count(lab.get("cohort_total")),
                "native_decisions_observed": count(lab.get("native_decisions_observed")), "raw_rows_exported": False}
        if detail_release is not None:
            observation["checkpoint"] = native_signal_lab_checkpoint(projection.shadow_root, cut, *detail_release)
        return observation


def native_source_request(request, standard):
    required = set(standard) | {"detail", "product_sha", "source_sha", "source_tree", "image_id"}
    cuts = request.get("coverage_cuts") if isinstance(request, dict) else None
    coverage = (isinstance(cuts, list) and 1 <= len(cuts) <= 4
                and all(instant(value) is not None for value in cuts))
    if isinstance(request, dict) and "decision_window" in request:
        decision_window(request["decision_window"])
    require(isinstance(request, dict) and (set(request) == required or
            set(request) == required | {"decision_window", "session_gate_evidence"}
            and request["session_gate_evidence"] is True or
            set(request) == required | {"exit_case"} and request["exit_case"] == BBAR_EXIT_CASE or
            set(request) == required | {"coverage_cuts"} and coverage or
            set(request) == required | {"coverage_cuts", "session_gate_evidence"} and coverage
            and request["session_gate_evidence"] is True or
            set(request) == required | {"coverage_cuts", "screen_1238"} and coverage
            and request["screen_1238"] is True or
            set(request) == required | {"coverage_cuts", "cold_1318"} and coverage
            and request["cold_1318"] is True or
            set(request) == required | {"coverage_cuts", "cold_runtime"} and coverage
            and request["cold_runtime"] is True or
            set(request) == required | {"session_gate_evidence", "postclose_receipt"}
            and request["session_gate_evidence"] is True and request["postclose_receipt"] is True or
            set(request) == required | {"session_gate_evidence", "prewheel_evidence"}
            and request["session_gate_evidence"] is True and request["prewheel_evidence"] is True or
            set(request) == required | {"session_gate_evidence"} and request["session_gate_evidence"] is True or
            set(request) == required | {"signal_lab_detail"} and request["signal_lab_detail"] is True)
            and all(request.get(k) == v for k, v in standard.items()) and request.get("detail") == NATIVE_SOURCE_DETAIL
            and all(REVISION.fullmatch(str(request.get(key, ""))) for key in ("product_sha", "source_sha", "source_tree"))
            and re.fullmatch(r"sha256:[0-9a-f]{64}", str(request.get("image_id", ""))), "NATIVE_SOURCE_REQUEST_INVALID")


def native_source_fields(value, *, codes=(), clocks=(), dates=(), hashes=(), numbers=(), flags=(), schemas=(), symbols=()):
    """Unknown fields and free text cannot leave the fixed-file diagnostic."""
    value = value if isinstance(value, dict) else {}
    output = {}
    for key in codes:
        if key in value:
            item = value[key]
            output[key] = item if isinstance(item, str) and re.fullmatch(r"[A-Z0-9_]{1,100}", item) else None
    for key in clocks:
        if key in value:
            output[key] = clock(value[key])
    for key in dates:
        if key in value:
            item = value[key]
            try:
                output[key] = item if isinstance(item, str) and date.fromisoformat(item).isoformat() == item else None
            except ValueError:
                output[key] = None
    for key in hashes:
        if key in value:
            item = value[key]
            size = 40 if key in {"source_sha", "candidate_sha", "candidate_tree_sha", "deployment_sha"} else 64
            output[key] = item if isinstance(item, str) and re.fullmatch(r"[0-9a-f]{" + str(size) + "}", item) else None
    for key in numbers:
        if key in value:
            item = value[key]
            output[key] = item if type(item) is int and 0 <= item <= 10**12 else None
    for key in flags:
        if key in value:
            output[key] = value[key] if type(value[key]) is bool else None
    for key in schemas:
        if key in value:
            item = value[key]
            output[key] = item if isinstance(item, str) and re.fullmatch(r"(?:rc6|porota)[a-z0-9_.-]{0,123}", item) else None
    for key in symbols:
        if key in value:
            item = value[key]
            output[key] = item if isinstance(item, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}", item) else None
    return output


def native_source_file(path, limit):
    """Read a fixed source object, enforcing aliases, size and stable identity."""
    path = Path(path).absolute()
    require(not any(item.is_symlink() for item in (path, *path.parents)), "NATIVE_SOURCE_ALIAS")
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "NATIVE_SOURCE_NOT_REGULAR")
        require(before.st_size <= limit, "NATIVE_SOURCE_READ_BUDGET")
        raw = stream.read(limit + 1)
        require(len(raw) <= limit, "NATIVE_SOURCE_READ_BUDGET")
        after = os.fstat(stream.fileno())
        named = path.lstat()
        keys = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        require(all(getattr(before, key) == getattr(after, key) == getattr(named, key) for key in keys),
                "NATIVE_SOURCE_CHANGED_DURING_SAMPLE")
    body = json.loads(raw)
    require(isinstance(body, dict), "NATIVE_SOURCE_OBJECT_REQUIRED")
    return body, {"state": "OBSERVED", "bytes": len(raw), "maximum_bytes": limit,
                  "sha256": sha256(raw).hexdigest(), "device": before.st_dev, "inode": before.st_ino,
                  "mtime_ns": before.st_mtime_ns, "uid": before.st_uid, "gid": before.st_gid,
                  "mode": oct(stat.S_IMODE(before.st_mode)), "stable_during_sample": True,
                  "observed_at": datetime.now(timezone.utc).isoformat()}


def native_fund_source_state(body, required_dates=None):
    maps = {name: mapping(body.get(name)) for name in ("fci_asset_references", "fci_nav_histories", "fci_nav_reads")}
    if required_dates is None:
        require(all(len(items) <= 256 for items in maps.values()), "NATIVE_FCI_SYMBOL_BUDGET")
        symbols = sorted(set().union(*maps.values()))
    else:
        require(len(required_dates) <= NATIVE_SOURCE_ROWS, "NATIVE_FCI_SYMBOL_BUDGET")
        symbols = sorted(required_dates)
    eligible = [item for item in symbols if isinstance(item, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}", item)]
    native = [symbol for symbol in eligible if isinstance(asset := maps["fci_asset_references"].get(symbol), dict)
              and (asset.get("asset"), asset.get("market"), asset.get("transport")) == (symbol, "BCBA", "IOL_REST")
              and asset.get("currency") in {"ARS", "USD", "USD_MEP", "USD_CCL"}]
    native_set = set(native)
    eligible = native + [symbol for symbol in eligible if symbol not in native_set]
    result = native_source_fields(body, schemas=("schema",), codes=("source", "decision_effect"),
        clocks=("refreshed_at", "observed_at"), flags=("real_money_authorized",))
    repo_states = mapping(body.get("section_states"))
    repo_clocks = mapping(body.get("section_observed_at"))
    repo_rows = mapping(body.get("cauciones")).get("ARS")
    repo_errors = body.get("errors")
    result["caucion_ars_reference"] = {
        "section_state": code(repo_states.get("caucion:ARS")),
        "section_observed_at": clock(repo_clocks.get("caucion:ARS")),
        "collection_scope": code(body.get("collection_scope")),
        "cached_rows": len(repo_rows) if isinstance(repo_rows, list) else None,
        "error_types": [error.split(":", 1)[1] for error in repo_errors[:512]
                        if isinstance(error, str) and re.fullmatch(r"CAUCION_ARS:[A-Za-z][A-Za-z0-9_]{0,63}", error)]
                        if isinstance(repo_errors, list) else [],
    }
    rows = []
    for symbol in eligible[:NATIVE_SOURCE_ROWS]:
        asset, history, read = (items.get(symbol) for items in maps.values())
        row = {"symbol": symbol, "asset_present": isinstance(asset, dict), "history_present": isinstance(history, dict),
               "read_present": isinstance(read, dict)}
        row["asset"] = native_source_fields(asset, codes=("market", "currency", "transport"), clocks=("observed_at",))
        row["asset"]["description_present"] = isinstance(asset, dict) and isinstance(asset.get("description"), str) and bool(asset["description"])
        row["read"] = native_source_fields(read, codes=("market", "state", "stage", "reason", "scope", "retry_policy", "currency", "requested_currency"),
            clocks=("attempted_at", "retry_after"), hashes=("response_sha256",), numbers=("http_status", "status_code"), schemas=("normalization_policy",))
        if "normalization_diagnostic" in mapping(read):
            row["read"]["normalization_diagnostic"] = native_normalization_state(read["normalization_diagnostic"])
        row["history"] = native_source_fields(history, schemas=("schema",), symbols=("symbol",), codes=("source", "market", "currency", "asset_type", "last_read_state"),
            clocks=("last_read_at",), dates=("requested_from", "requested_to"), hashes=("last_response_sha256",), numbers=("last_read_bar_count",))
        if isinstance(mapping(history).get("response_selection"), dict):
            row["history"]["response_selection"] = native_daily_selection_state(history["response_selection"])
        marks = mapping(mapping(history).get("marks"))
        require(len(marks) <= 1024, "NATIVE_FCI_MARK_BUDGET")
        nav_dates = sorted(key for key in marks if isinstance(key, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", key))
        row["history"].update(nav_date_count=len(nav_dates), invalid_nav_date_keys=len(marks)-len(nav_dates),
            nav_dates=nav_dates[-64:], nav_dates_truncated=len(nav_dates)>64)
        if required_dates is not None:
            required_day = required_dates[symbol]
            item = mapping(marks.get(required_day))
            row["required_mark"] = {"valuation_date": required_day, "present_in_source": required_day in marks,
                **native_source_fields(item, clocks=("known_at", "provider_bar_at"))}
        rows.append(row)
    return result | {"symbols": rows, "symbol_count": len(eligible), "invalid_symbol_keys": len(symbols)-len(eligible),
        "scope": "SUBSCRIPTION_VALUATION_DATES" if required_dates is not None else "SOURCE_SYMBOLS",
        "symbol_limit": NATIVE_SOURCE_ROWS, "truncated": len(eligible)>NATIVE_SOURCE_ROWS,
        "sample_order": "NATIVE_IOL_ASSET_REFERENCES_THEN_OTHER_SYMBOLS", "native_asset_symbols": len(native),
        "native_asset_symbols_returned": min(len(native), NATIVE_SOURCE_ROWS),
        "native_asset_symbols_omitted": max(0, len(native)-NATIVE_SOURCE_ROWS),
        "map_counts": {name: len(items) for name, items in maps.items()}}


def native_normalization_state(value):
    """Only the fixed diagnostic's type names, cause code, flags and hash leave."""
    value = mapping(value)
    output = native_source_fields(value, schemas=("schema",), codes=("specific_validation_reason", "hash_scope"),
                                  hashes=("response_sha256",), numbers=("row_count", "declared_row_count"))
    kinds = {"NULL", "BOOLEAN", "INTEGER", "FLOAT", "STRING", "OBJECT", "ARRAY", "OTHER", "ABSENT"}
    fields = {
        "root_field_types": ("symbol", "market", "currency", "total_bars", "bars"),
        "first_bar_field_types": ("symbol", "market", "currency", "timestamp", "datetime", "time", "date",
                                  "open", "high", "low", "close", "volume"),
    }
    for name, keys in fields.items():
        types = mapping(value.get(name))
        output[name] = {key: types[key] if type(types[key]) is str and types[key] in kinds else None
                        for key in keys if key in types}
    flags = mapping(value.get("clock_flags"))
    output["clock_flags"] = native_source_fields(flags, flags=("epoch_aliases_agree", "datetime_matches_epoch",
        "date_matches_epoch_art", "datetime_has_timezone", "close_finite_positive", "zero_open", "zero_high", "zero_low"))
    profile = flags.get("clock_profile")
    output["clock_flags"]["clock_profile"] = profile if type(profile) is str and profile in {
        "UNVERIFIED", "BOTH_PAIRS", "LEGACY_TIMESTAMP_DATETIME", "NATIVE_TIME_DATE"} else None
    layout = value.get("bar_layout")
    if isinstance(layout, dict):
        counts = native_source_fields(layout, numbers=("scanned_rows", "invalid_clock_rows", "unique_native_dates"),
                                      flags=("truncated",))
        dates = layout.get("dates")
        if isinstance(dates, list):
            counts["dates"] = [native_source_fields(row, dates=("valuation_date",),
                numbers=("rows", "unique_source_clocks", "distinct_nav_values", "distinct_ohlcv_values"))
                for row in dates[:12]]
            counts["dates_truncated"] = len(dates) > 12
        output["bar_layout"] = counts
    return output


def native_daily_selection_state(value):
    """Keep counts for the exact session selection and export no market values."""
    return native_source_fields(value, schemas=("schema", "policy"), dates=("requested_from", "requested_to"),
        codes=("representative_clock_policy",), numbers=("raw_rows", "in_window_rows", "outside_window_rows",
                 "unique_selected_dates", "equivalent_rows_coalesced"))


def native_eod_source_state(body):
    result = native_source_fields(body, schemas=("schema",), codes=("source", "scope", "state", "coverage_state", "reference_coverage_state", "required_cohort_state"),
        dates=("session",), clocks=("known_at",), hashes=("source_sha", "source_cohort_sha256", "receipt_sha256"),
        numbers=("required_native_series", "verified_native_series", "reference_required_native_series", "reference_verified_native_series", "pending_series", "attempted_this_run", "target_exact_keys"),
        flags=("density_authority", "paper_entry_authority", "all_families_approved"))
    targets, entries = mapping(body.get("targets")), mapping(body.get("entries"))
    require(len(targets) <= 4096 and len(entries) <= 4096, "NATIVE_EOD_TARGET_BUDGET")
    keys = sorted(set(targets) | set(entries))
    eligible = [key for key in keys if isinstance(key, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}\|[A-Z0-9_]{1,20}", key)]
    rows = []
    for key in eligible[:NATIVE_SOURCE_ROWS]:
        target, entry = mapping(targets.get(key)), mapping(entries.get(key))
        parts = key.split("|")
        row = {"symbol": parts[0], "market": parts[1], "target_present": key in targets, "entry_present": key in entries,
               "required": target.get("required") if type(target.get("required")) is bool else None}
        identities = target.get("keys") if isinstance(target.get("keys"), list) else []
        row["identity_count"] = len(identities)
        row["identities"] = [checked for value in identities[:8] if (checked := exact_contract(value))]
        row["identities_truncated"] = len(identities)>8
        row.update(native_source_fields(entry, codes=("state", "reason"), clocks=("last_query_at", "retry_after", "first_known_at"),
                                       hashes=("capture_sha256",), schemas=("normalization_policy",)))
        if "normalization_diagnostic" in entry:
            row["normalization_diagnostic"] = native_normalization_state(entry["normalization_diagnostic"])
        capture = entry.get("capture")
        row["capture_present"] = isinstance(capture, dict)
        row["capture"] = native_source_fields(capture, schemas=("schema",), symbols=("symbol",), codes=("state", "source", "type", "currency", "market", "settlement", "readiness", "price_basis", "adjustment_basis"),
            dates=("session",), clocks=("known_at", "asset_observed_at"), hashes=("asset_sha256", "response_sha256"), flags=("density_authority",))
        if isinstance(mapping(capture).get("response_selection"), dict):
            row["capture"]["response_selection"] = native_daily_selection_state(capture["response_selection"])
        bar = mapping(mapping(capture).get("bar"))
        row["capture"]["bar_fields_present"] = [name for name in ("open", "high", "low", "close", "volume", "provider_bar_at") if name in bar]
        row["capture"].update(native_source_fields(bar, clocks=("provider_bar_at",)))
        rows.append(row)
    for name in ("reason_counts", "reference_reason_counts"):
        raw = mapping(body.get(name))
        result[name] = {key: count(raw[key]) for key in sorted(raw)[:64] if code(key)}
    return result | {"entries": rows, "target_count": len(targets), "entry_count": len(entries), "native_series_count": len(eligible),
        "invalid_series_keys": len(keys)-len(eligible), "row_limit": NATIVE_SOURCE_ROWS, "truncated": len(eligible)>NATIVE_SOURCE_ROWS}


def native_technical_source_state(body):
    result = native_source_fields(body, schemas=("source",), codes=("audit_kind", "ledger_status", "real_money_state"),
                                  clocks=("generated_at",), numbers=("schema_version",))
    release = mapping(body.get("release"))
    result["release"] = native_source_fields(release, hashes=("candidate_sha", "candidate_tree_sha", "deployment_sha", "download_receipt_sha256"))
    image = release.get("image_id")
    result["release"]["image_id"] = image if isinstance(image, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image) else None
    milestones = mapping(body.get("milestones"))
    result["milestones"] = {}
    for key in ("M" + str(number) for number in range(12)):
        if key in milestones and isinstance(milestones[key], dict):
            row = milestones[key]
            result["milestones"][key] = native_source_fields(row, codes=("state", "claim_status", "implementation_status", "work_status", "evidence_state", "evidence_status"),
                clocks=("evaluated_at", "observed_at", "evidence_at", "last_check")) | {
                    "criteria_count": len(mapping(row.get("criteria_evidence"))), "context_count": len(mapping(row.get("context_evidence")))}
            if key in {"M0", "M1"}:
                result["milestones"][key]["criteria"] = {
                    label: native_source_fields(evidence, codes=("status", "reason"), clocks=("observed_at",))
                    for label, evidence in mapping(row.get("criteria_evidence")).items()
                    if re.fullmatch(r"[a-zA-Z0-9_=/ -]{1,48}", label)
                }
    return result


def native_scheduler_snapshot_state(body, marker, now):
    """Apply the installed M0 clock rule to the current host snapshot."""
    from rc6_scheduler_snapshot import EXPORT_UNIT, systemd_clock
    from rc6_validation_runtime import POSTCLOSE_UNIT, _scheduler_check

    require(marker, "NATIVE_SCHEDULER_INSTALLATION_UNVERIFIED")
    evidence = _scheduler_check(body, now, marker, marker, scope="LOCAL_RUNTIME")
    result = native_source_fields(evidence, codes=("status", "scope"), clocks=("observed_at",),
                                  hashes=("source_sha", "deployment_sha"))
    rows = body.get("timers")
    require(isinstance(rows, list) and len(rows) <= 256, "NATIVE_SCHEDULER_TIMER_SCOPE_INVALID")
    result["timer_count"] = len(rows)
    result["installed_at"] = clock(marker.get("recorded_at"))
    result["units"] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("unit") not in (EXPORT_UNIT, POSTCLOSE_UNIT):
            continue
        name = row["unit"]
        require(name not in result["units"], "NATIVE_SCHEDULER_UNIT_DUPLICATE")
        result["units"][name] = native_source_fields(row,
            codes=("active_state", "enabled_state", "execution_state", "last_result"))
        trigger = systemd_clock(row.get("last_trigger"))
        result["units"][name]["last_trigger_at"] = trigger.isoformat() if trigger else None
    return result


def native_learning_report_state(body):
    """Summarize the two fixed reports without tickets, prices or free text."""
    result = native_source_fields(body, schemas=("schema", "algorithm"), codes=("state", "source", "reason"),
        clocks=("known_at", "source_cutoff_at"), hashes=("processing_module_sha256",), numbers=("real_orders_sent",))
    if "failure_phase" in body:
        result["failure_phase"] = code(body["failure_phase"])
    for key in ("release_sha", "capture_release_sha"):
        value = body.get(key)
        result[key] = value if type(value) is str and REVISION.fullmatch(value) else None
    dataset = body.get("dataset_id", body.get("paper_dataset_id"))
    result["dataset_sha256"] = sha256(dataset.encode()).hexdigest() if type(dataset) is str and 0 < len(dataset) <= 256 else None
    result["coverage"] = native_source_fields(mapping(body.get("coverage")),
        codes=("count_scope", "cycle_join", "budget_scope", "legacy_cycle_clocks", "candidate_fill_attribution", "snapshot_consistency"),
        numbers=("positions", "fills", "simulated_order_intents", "scanned_rows", "maximum_rows", "maximum_rows_per_chunk",
                 "maximum_seconds", "candidate_source_rows", "candidate_rows_scanned", "cycle_source_rows", "cycle_rows_scanned",
                 "candidate_upper_id", "cycle_upper_rowid", "detail_bytes"),
        flags=("all_retained_rows_read", "all_retained_rows_scanned", "cycle_capture_complete", "candidate_linkage_finalized", "detail_truncated"),
        hashes=("captured_cycle_manifest",))
    result["coverage"]["continuation"] = native_source_fields(mapping(mapping(body.get("coverage")).get("continuation")),
        codes=("stage",), numbers=("run_id", "candidate_cursor", "cycle_cursor"), flags=("resumable",))
    tables = mapping(mapping(body.get("coverage")).get("tables"))
    known_tables = ("paper_positions", "paper_fills", "paper_decisions", "trade_gate_evaluations",
        "paper_exit_assessments", "paper_exit_triggers", "paper_cauciones", "paper_family_lifecycle",
        "paper_family_lifecycle_events", "paper_future_positions", "paper_fi_cash_entries")
    result["coverage"]["tables"] = {}
    for name in known_tables:
        if name in tables:
            row = mapping(tables[name])
            missing = row.get("missing_columns")
            result["coverage"]["tables"][name] = native_source_fields(row, codes=("state",), numbers=("count",)) | {
                "missing_columns_count": len(missing) if isinstance(missing, list) and len(missing) <= 128 else None}
    result["counts"] = native_source_fields(mapping(body.get("counts")), numbers=("candidate_rows", "cycle_rows", "reported_cycle_evaluations",
        "exactly_linked_candidates", "ambiguous_cycle_claims", "unlinked_candidate_rows", "invalid_candidate_identity_rows",
        "candidate_linkage_not_assessed", "comparable_candidate_rows", "candidate_comparison_unavailable",
        "future_candidate_rows_excluded", "invalid_candidate_clock_rows", "future_cycle_rows_excluded", "invalid_cycle_rows"))
    result["totals"] = native_source_fields(mapping(body.get("totals")), codes=("account_net_state", "account_net_reason"),
        numbers=("reconciled_spot_positions", "unreconciled_spot_positions", "open_positions", "original_exit_assessments", "first_triggers"),
        flags=("no_optimality_claim",))
    result["safety"] = native_source_fields(mapping(body.get("safety")), codes=("mode", "real_order_source", "counter_scope"),
                                            numbers=("native_real_orders_sent",))
    issues = mapping(body.get("issues"))
    allowed = {"ROW_OR_TIME_BUDGET", "FUTURE_ROWS_EXCLUDED", "LEGACY_FAILURE_CYCLES_UNRESOLVED",
        "CYCLE_EVALUATION_CLOCK_OR_KEYS_UNRECORDED", "CYCLE_COUNT_KEY_MISMATCH", "CYCLE_EXACT_JOIN_INVALID",
        "INVALID_RECORDED_ROW", "COMPARISON_INVALID_OR_OVERSIZE", "CANONICAL_DUPLICATE_CANDIDATE_ROWS",
        "EXACT_CYCLE_CLAIM_WITHOUT_CANDIDATE"}
    result["issues"] = {key: count(issues[key]) for key in sorted(issues.keys() & allowed)}
    return result


def native_scalping_working_state(database, report):
    """One bounded RO snapshot of the existing scalping checkpoint journal."""
    from cg_paper_workspace import artifact_root
    from rc6_counterfactual_close import DB_NAME

    deadline = monotonic() + 2
    run_limit, summary_limit, case_limit = 8, 65536, 5000
    working = ("scalping_audit_cycles", "scalping_audit_claims", "scalping_audit_evaluations", "scalping_audit_details")
    required = (*working, "scalping_audit_runs", "scalping_audit_publications")
    result = {"state": "UNAVAILABLE", "scope": "DERIVED_SCALPING_WORKING_STATE_ONLY",
        "read_only": True, "host_db_writes": 0, "full_database_hash_computed": False,
        "raw_rows_exported": False, "cross_file_atomic_snapshot": False,
        "limits": {"runs": run_limit, "summary_bytes": summary_limit, "case_clocks_per_run": case_limit,
                   "sql_seconds": 2, "receipt_bytes": 32768}}

    def check():
        require(monotonic() < deadline, "NATIVE_SCALPING_WORKING_SQL_BUDGET")

    def metadata(path, *, optional=False):
        require(not any(item.is_symlink() for item in (path, *path.parents)), "NATIVE_SCALPING_WORKING_ALIAS")
        try:
            value = path.lstat()
        except FileNotFoundError:
            if optional:
                return None
            raise
        require(stat.S_ISREG(value.st_mode) and value.st_nlink == 1, "NATIVE_SCALPING_WORKING_NOT_REGULAR")
        return value

    def summary(raw, size):
        if raw is None:
            return {"state": "UNAVAILABLE", "reason": "SUMMARY_BYTE_BUDGET_OR_ABSENT", "bytes": count(size)}
        require(type(raw) is str and len(raw.encode()) <= summary_limit, "NATIVE_SCALPING_SUMMARY_BUDGET")
        body = json.loads(raw)
        require(isinstance(body, dict), "NATIVE_SCALPING_SUMMARY_OBJECT_REQUIRED")
        days_present = isinstance(body.get("days"), dict)
        days = mapping(body.get("days"))
        valid = []
        for key in days:
            check()
            try:
                if type(key) is str and len(key) == 10 and date.fromisoformat(key).isoformat() == key:
                    valid.append(key)
            except ValueError:
                pass
        projected = native_learning_report_state(body)
        return {"state": "OBSERVED", "bytes": size, "sha256": sha256(raw.encode()).hexdigest(),
            "report_state": projected.get("state"), "known_at": projected.get("known_at"),
            "counts": projected["counts"], "captured_cycle_manifest": projected["coverage"].get("captured_cycle_manifest"),
            "aggregate_days": {"state": "OBSERVED" if days_present else "UNAVAILABLE",
                "count": len(valid) if days_present else None, "invalid_keys": len(days)-len(valid) if days_present else None,
                "minimum": min(valid) if valid else None, "maximum": max(valid) if valid else None}}

    try:
        path = Path(artifact_root(database) / "reports" / DB_NAME).absolute()
        before = metadata(path)
        source_meta = database.stat()
        require((before.st_dev, before.st_ino) != (source_meta.st_dev, source_meta.st_ino), "NATIVE_SCALPING_WORKING_SOURCE_ALIAS")
        sidecars = {suffix: metadata(Path(str(path)+suffix), optional=True) for suffix in ("-wal", "-shm", "-journal")}
        wal = sidecars["-wal"]
        require(sidecars["-journal"] is None or sidecars["-journal"].st_size == 0, "NATIVE_SCALPING_WORKING_RECOVERY_REQUIRED")
        live_wal = wal is not None and wal.st_size > 0
        require(not live_wal or sidecars["-shm"] is not None, "NATIVE_SCALPING_WORKING_WAL_INDEX_UNAVAILABLE")
        # Without a live WAL, immutable RO avoids creating SQLite sidecars.
        # Its file/sidecar stability is checked again before accepting the cut.
        immutable = not live_wal
        expected = mapping(report)
        expected_meta, expected_data = mapping(expected.get("file")), mapping(expected.get("data"))
        expected_hash = expected_meta.get("sha256")
        expected_hash = expected_hash if type(expected_hash) is str and re.fullmatch(r"[0-9a-f]{64}", expected_hash) else None
        expected_run = count(mapping(mapping(expected_data.get("coverage")).get("continuation")).get("run_id"))
        result["file"] = {"bytes": before.st_size, "device": before.st_dev, "inode": before.st_ino,
                          "mode": oct(stat.S_IMODE(before.st_mode)), "live_wal": live_wal}
        result["read_mode"] = "CHECKPOINTED_IMMUTABLE_READ_ONLY" if immutable else "READ_ONLY_WAL"
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro"+("&immutable=1" if immutable else ""), uri=True, timeout=.15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            require(db.execute("PRAGMA query_only").fetchone()[0] == 1, "NATIVE_SCALPING_QUERY_ONLY_REQUIRED")
            db.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
            db.execute("BEGIN")
            placeholders = ",".join("?" for _ in required)
            present = {row[0] for row in db.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name IN ({placeholders})", required)}
            missing = [name for name in required if name not in present]
            if missing:
                return result | {"reason": "NATIVE_SCALPING_TABLES_UNAVAILABLE", "missing_tables": missing}
            table_counts = {}
            working_ids = set()
            complete_counts = True
            for table in working:
                check()
                rows = db.execute(f"SELECT CASE WHEN typeof(run_id)='integer' THEN run_id END run_id,COUNT(*) rows FROM {table} GROUP BY run_id ORDER BY run_id DESC LIMIT ?", (run_limit+1,)).fetchall()
                truncated = len(rows) > run_limit
                complete_counts &= not truncated
                returned = [{"run_id": count(row[0]), "rows": count(row[1])} for row in rows[:run_limit]]
                require(all(row["run_id"] is not None and row["rows"] is not None for row in returned), "NATIVE_SCALPING_COUNT_INVALID")
                working_ids.update(row["run_id"] for row in returned)
                table_counts[table] = {"state": "OBSERVED", "by_run": returned, "truncated": truncated,
                    "total_rows": sum(row["rows"] for row in returned) if not truncated else None}
            result["working_tables"] = table_counts
            integers = ("id", "source_dev", "source_inode", "candidate_expected", "cycle_expected", "candidate_scanned", "cycle_scanned")
            scalar_columns = ",".join(f"CASE WHEN typeof(r.{name})='integer' THEN r.{name} END AS {name}" for name in integers)
            text_columns = {"r.dataset": 256, "r.algorithm": 128, "r.release_sha": 40, "r.processing_sha256": 64,
                "r.cutoff": 80, "r.stage": 32, "r.manifest": 64, "p.working_state": 32,
                "p.prepared_sha256": 64, "p.published_sha256": 64, "p.prepared_at": 80, "p.published_at": 80}
            scalar_columns += "," + ",".join(f"CASE WHEN typeof({name})='text' AND length(CAST({name} AS BLOB))<={maximum} THEN {name} END AS {name.split('.')[1]}"
                for name, maximum in text_columns.items())
            rows = db.execute(f"""SELECT {scalar_columns},
                length(CAST(p.prepared_summary AS BLOB)) prepared_bytes,
                CASE WHEN length(CAST(p.prepared_summary AS BLOB))<=? THEN p.prepared_summary END prepared_summary,
                length(CAST(p.published_summary AS BLOB)) published_bytes,
                CASE WHEN length(CAST(p.published_summary AS BLOB))<=? THEN p.published_summary END published_summary
                FROM scalping_audit_runs r LEFT JOIN scalping_audit_publications p ON p.run_id=r.id
                ORDER BY r.id DESC LIMIT ?""", (summary_limit, summary_limit, run_limit+1)).fetchall()
            result["journal_truncated"] = len(rows) > run_limit
            result["journal"] = []
            for row in rows[:run_limit]:
                check()
                item = {"run_id": count(row["id"]), "dataset_sha256": sha256(row["dataset"].encode()).hexdigest()
                    if type(row["dataset"]) is str and 0 < len(row["dataset"]) <= 256 else None,
                    "source_coordinates_match": (row["source_dev"], row["source_inode"]) == (source_meta.st_dev, source_meta.st_ino)}
                item.update(native_source_fields(dict(row), schemas=("algorithm",), codes=("stage", "working_state"),
                    hashes=("processing_sha256", "prepared_sha256", "published_sha256", "manifest"),
                    clocks=("cutoff", "prepared_at", "published_at"),
                    numbers=("candidate_expected", "cycle_expected", "candidate_scanned", "cycle_scanned")))
                release = row["release_sha"]
                item["capture_release_sha"] = release if type(release) is str and REVISION.fullmatch(release) else None
                item["prepared_summary"] = summary(row["prepared_summary"], row["prepared_bytes"])
                item["published_summary"] = summary(row["published_summary"], row["published_bytes"])
                detail_count = next((value["rows"] for value in table_counts["scalping_audit_details"]["by_run"] if value["run_id"] == item["run_id"]), 0)
                case_clocks = {"state": "UNAVAILABLE", "reason": "CASE_CLOCK_ROW_BUDGET", "count": detail_count}
                if detail_count <= case_limit:
                    stamps = db.execute("""SELECT CASE WHEN typeof(evaluated_at)='text' AND length(CAST(evaluated_at AS BLOB))<=80
                        THEN evaluated_at END FROM scalping_audit_details WHERE run_id=? LIMIT ?""", (row["id"], case_limit+1)).fetchall()
                    require(len(stamps) <= case_limit, "NATIVE_SCALPING_CASE_CLOCK_BUDGET")
                    valid = []
                    for stamp in stamps:
                        check()
                        value = instant(stamp[0])
                        if value is not None:
                            valid.append(value)
                    case_clocks = {"state": "OBSERVED", "count": len(stamps), "valid_clocks": len(valid),
                        "invalid_clocks": len(stamps)-len(valid), "minimum": min(valid).isoformat() if valid else None,
                        "maximum": max(valid).isoformat() if valid else None, "scope": "STORED_DERIVED_CASE_CLOCKS_ONLY"}
                item["case_clocks"] = case_clocks
                result["journal"].append(item)
            match = next((row for row in result["journal"] if row["run_id"] == expected_run), None)
            result["sampled_report"] = {"run_id": expected_run, "sha256": expected_hash, "journal_run_returned": match is not None,
                "prepared_hash_matches": match["prepared_sha256"] == expected_hash if match and expected_hash else None,
                "published_hash_matches": match["published_sha256"] == expected_hash if match and expected_hash else None}
            result["working_counts_complete"] = complete_counts
            result["working_cohort_count"] = len(working_ids) if complete_counts else None
            result["working_cohort_count_lower_bound"] = max(len(working_ids), run_limit+1 if not complete_counts else 0)
        after = metadata(path)
        require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino), "NATIVE_SCALPING_WORKING_SOURCE_CHANGED")
        if immutable:
            keys = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            require(all(getattr(before, key) == getattr(after, key) for key in keys), "NATIVE_SCALPING_WORKING_CHANGED_DURING_SAMPLE")
            for suffix, earlier in sidecars.items():
                later = metadata(Path(str(path)+suffix), optional=True)
                require((earlier is None) == (later is None) and (earlier is None or
                    all(getattr(earlier, key) == getattr(later, key) for key in keys)), "NATIVE_SCALPING_WORKING_CHANGED_DURING_SAMPLE")
        check()
        result["state"] = "OBSERVED"
        require(len(json.dumps(result, allow_nan=False).encode()) <= 32768, "NATIVE_SCALPING_WORKING_RECEIPT_BUDGET")
        return result
    except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as exc:
        reason = "NATIVE_SCALPING_WORKING_SQL_BUDGET" if getattr(exc, "sqlite_errorname", None) == "SQLITE_INTERRUPT" else code(str(exc))
        if isinstance(exc, FileNotFoundError):
            reason = "NATIVE_SCALPING_WORKING_NOT_PUBLISHED"
        return {key: value for key, value in result.items() if key in {"scope", "limits", "read_only", "host_db_writes",
            "full_database_hash_computed", "raw_rows_exported", "cross_file_atomic_snapshot"}} | {
                "state": "UNAVAILABLE", "reason": reason or "NATIVE_SCALPING_WORKING_READ_UNAVAILABLE"}


def paper_fci_session_subscriptions(db, at, candidate, tree):
    session = at.astimezone(ART).date()
    since = datetime.combine(session, datetime.min.time(), ART)
    cutoff = monotonic() + .8
    db.set_progress_handler(lambda: int(monotonic() >= cutoff), 1000)
    try:
        rows = db.execute("""SELECT l.instrument,l.state,e.occurred_at,
            CASE WHEN length(CAST(e.detail_json AS BLOB))<=32768 THEN e.detail_json END
            FROM paper_family_lifecycle_events e JOIN paper_family_lifecycle l USING(lifecycle_id)
            WHERE e.family='FCI' AND l.family='FCI' AND e.to_state='SUBSCRIBE_REQUESTED'
                AND julianday(e.occurred_at)>=julianday(?) AND julianday(e.occurred_at)<=julianday(?)
            ORDER BY julianday(e.occurred_at), e.event_id LIMIT 65""", (since.isoformat(), at.isoformat())).fetchall()
    except sqlite3.Error as error:
        return {"state": "NO_VERIFICADO", "reason": code(getattr(error, "sqlite_errorname", None))}
    finally:
        db.set_progress_handler(None, 0)
    checked = []
    for symbol, state, stamp, raw in rows[:64]:
        entry = mapping(payload(raw).get("fci_entry_v1"))
        checked.append({"symbol": symbol if isinstance(symbol, str) and re.fullmatch(r"[A-Z0-9._-]{1,40}", symbol) else None,
                        "lifecycle_state": code(state), "requested_at": clock(stamp),
                        "release_matches": entry.get("release") == [candidate, tree],
                        "session_matches": entry.get("calendar_date") == session.isoformat(),
                        "zero_real_routes": entry.get("real_routes_used") == []})
    return {"state": "OBSERVED", "session": session.isoformat(), "rows": checked, "truncated": len(rows)>64}


def paper_session_gate_evidence(identity, current, database, candidate, tree, at):
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_jobs import PREOPEN
    from scripts.rc6_iol_installed_inventory import _scheduled_t10, _service, _show_unit
    from scripts.rc6_paper_deploy_preflight import EXPOSURES

    service, error = _show_unit(PREOPEN)
    t10 = _scheduled_t10(identity, current, {"service": _service(service, "PREOPEN") if not error else {}}, at)
    fci = fci_paper_inventory_diagnostic(database, ROOT / "data/market/iol_family_reference_latest.json",
                                         candidate, tree, include_tick=True)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        exposure = {name: db.execute(f"SELECT 1 FROM {table} WHERE status=? LIMIT 1", (state,)).fetchone() is not None
                    for name, table, state in EXPOSURES}
        exposure["fund"] = db.execute("SELECT 1 FROM paper_family_lifecycle WHERE family='FCI' "
                                      "AND state<>'REDEEMED' LIMIT 1").fetchone() is not None
        fund_states = db.execute("SELECT state,COUNT(*) FROM paper_family_lifecycle WHERE family='FCI' "
                                 "AND state<>'REDEEMED' GROUP BY state LIMIT 12").fetchall()
        fci_subscriptions = paper_fci_session_subscriptions(db, at, candidate, tree)
    return {"session_date_ar": at.astimezone(ART).date().isoformat(), "market_phase": byma_paper_spot_phase(at),
            "scheduled_t10": scheduled_t10_evidence(t10), "fci_paper": fci, "open_exposure": exposure,
            "fci_open_states": {code(state): total for state, total in fund_states if code(state)},
            "fci_subscriptions": fci_subscriptions,
            "database_query_only": True}


def live_gateway_catalog_validation(database, at):
    from types import SimpleNamespace
    from bu_instrument_catalog import iol_spot_catalog
    from rc6_iol_market_gateway import _identity

    def connect():
        db = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        deadline = monotonic() + 2
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
        return db

    try:
        keys = iol_spot_catalog(SimpleNamespace(connect=connect), now=at, include_contracts=True)
    except (sqlite3.Error, ValueError, OSError) as error:
        return {"state": "NO_VERIFICADO", "reason": code(str(error)) or
                code(getattr(error, "sqlite_errorname", None)) or "CATALOG_READ_FAILED"}
    invalid = Counter()
    examples = []
    for key in keys:
        try:
            _identity(key)
        except ValueError as error:
            invalid[key[1]] += 1
            if len(examples) < 12:
                examples.append({"family": code(key[1]), "reason": code(str(error)),
                                 "identity": [part if re.fullmatch(r"[A-Z0-9._/+() -]{1,64}", part)
                                              else None for part in key]})
    return {"state": "OBSERVED", "checked": len(keys), "unsupported_by_family": dict(invalid),
            "examples": examples}


def current_shadow_selection(database, current, at, *, include_archive=False):
    from cg_paper_workspace import artifact_root
    from rc6_shadow_runtime.persistence import read_last_selection_failure, read_live_selection

    root = artifact_root(database) / "dynamic-shadow"
    binding = {"POROTA_BUILD_SHA": current["source_sha"], "POROTA_CANDIDATE_TREE_SHA": current["source_tree"]}
    original = {key: os.getenv(key) for key in binding}
    try:
        os.environ.update(binding)
        live = read_live_selection(root, as_of=at.isoformat())
        failed = read_last_selection_failure(root, as_of=at.isoformat())
        if include_archive:
            from rc6_trader_dashboard.projection import Projection, Store

            with Store(database, now=at) as store:
                projection = Projection(store)
                cut = projection.shadow if projection.shadow_fresh else projection.shadow_history
                pointer = cut.get("pointer", {})
                live["archive"] = {"state": code(cut.get("state")),
                    "as_of": clock(mapping(cut.get("report")).get("as_of")),
                    **native_source_fields(pointer, hashes=("manifest_sha256",))}
    finally:
        for key, value in original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    report = mapping(live.pop("report", {}))
    measurements = mapping(report.get("selection_measurements"))
    fields = ("evaluated", "eligible", "tradeable", "hot", "warm", "exit_priority", "signal_evaluated", "signals")
    live["measurement_by_family"] = {family: native_source_fields(row, numbers=fields)
                                     for family, row in mapping(measurements.get("by_family")).items() if code(family)}
    live["measurement_by_currency"] = {currency: native_source_fields(row, numbers=fields)
                                       for currency, row in mapping(measurements.get("by_currency")).items()
                                       if currency in {"ARS", "USD"}}
    live["last_failure"] = failed
    return live


def screen_1238_scanner_receipts(db, points):
    from math import isfinite
    from rc6_dynamic_universe.iol_capacity import _configuration, _follows, _rate_receipt, read_cycles

    def controls(raw):
        rate = _rate_receipt(raw)
        if rate is None:
            return None
        window = mapping(rate.get("last_rate_window"))
        out = native_source_fields(rate, codes=("rate_mode", "rate_reason"), numbers=(
            "capacity_per_minute", "initial_calls_per_minute", "rate_changes_total"))
        out["last_rate_window"] = native_source_fields(window, numbers=(
            "before_per_minute", "after_per_minute", "successful_reads", "paced_successful_reads", "unfunded_ws_read_demand"))
        for key, data, output in (("cooldown_seconds", rate, out), ("mean_service_ms", window, out["last_rate_window"])):
            value = data.get(key)
            if type(value) in (float, int) and isfinite(value) and 0 <= value <= 10**9:
                output[key] = value
        return out

    result = []
    for point in points:
        raw_rows = db.execute("""SELECT finished_at, CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
            FROM universe_cycle_metrics WHERE julianday(finished_at)<=julianday(?) ORDER BY id DESC LIMIT 3""",
            (point.isoformat(),)).fetchall()
        checks, previous = [], None
        for cycle in read_cycles(db, through=point):
            check = {"finished_at": clock(cycle.get("finished_at")), "follows_previous": None}
            try:
                validated = _configuration(cycle)
                check["configuration"] = "VALID"
                check["follows_previous"] = _follows(previous, validated) if previous else None
                previous = validated
            except (ValueError, TypeError, KeyError) as exc:
                check["configuration"] = code(str(exc)) or "COMPACT_RECEIPT_INVALID"
                previous = None
            checks.append(check)
        rows = []
        for finished, raw in reversed(raw_rows):
            if not isinstance(raw, str) or "{" not in raw:
                continue
            row = payload(raw[raw.index("{"):])
            capacity = mapping(row.get("iol_capacity_cycle"))
            compact, full = controls(capacity.get("rate_control")), controls(row.get("iol_wire_budget"))
            rows.append({"finished_at": clock(finished),
                         "planned": native_source_fields(mapping(capacity.get("budget")), numbers=(
                             "calls_per_minute", "scanner_batch_limit", "scanner_calls_per_instrument",
                             "batches_per_minute", "planned_exit_calls", "planned_auth_calls", "planned_collector_calls")),
                         "rate_at_end": compact, "full_rate_at_end": full if full != compact else None,
                         "paired_keys": len(capacity["pairs"]) if isinstance(capacity.get("pairs"), list) else None})
        result.append({"cut": point.isoformat(), "checks": checks, "rates": rows})
    return result


def screen_1238_runtime_receipts(db, database, current, points):
    from cg_paper_workspace import artifact_root
    from rc6_dynamic_universe.common import digest
    from scripts.porota_rootless_host import no_alias

    first = datetime(2026, 12, 9, 12, 37, 43, tzinfo=ART)
    last = first + timedelta(seconds=9)
    db.row_factory = sqlite3.Row
    rows = db.execute("""SELECT id,decided_at,symbol,action,score,reason,
        EXISTS(SELECT 1 FROM trade_gate_evaluations g WHERE g.decision_key=d.decision_key) has_entry_gate
        FROM paper_decisions d WHERE id>=(SELECT MAX(id)-3000 FROM paper_decisions)
        AND source='PRODUCTION_PAPER' AND symbol IN ('ALUA','AAPL','AAL')
        AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?)
        ORDER BY id DESC LIMIT 12""", (first.isoformat(), last.isoformat())).fetchall()
    decision_rows = [{"id": row["id"], "symbol": row["symbol"], "decided_at": clock(row["decided_at"]),
                      "action": code(row["action"]), "reason": code(row["reason"]),
                      "score": row["score"] if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", str(row["score"])) else None,
                      "has_entry_gate": bool(row["has_entry_gate"])} for row in rows]
    catalog = db.execute("""SELECT COUNT(*), SUM(CASE WHEN can_simulate=1 AND upper(status)='AVAILABLE' THEN 1 ELSE 0 END)
        FROM candidate_identity_v2""").fetchone()
    output = {"paper_decisions": decision_rows, "catalog": {"total": catalog[0], "ready": catalog[1] or 0},
              "rates": screen_1238_scanner_receipts(db, points), "committed_shadow": []}
    local = first.astimezone(timezone.utc)
    journal = artifact_root(database) / "dynamic-shadow" / f"live-receipts-{local.weekday()}" / (
        f"quarter-{local.hour * 4 + local.minute // 15:02}.json.gz")
    path = no_alias(journal)
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= 2 * 1024**2,
                    "SCREEN_SHADOW_RECEIPT_CUSTODY")
            with gzip.GzipFile(fileobj=stream) as compressed:
                raw = compressed.read(2 * 1024**2 + 1)
            after = os.fstat(stream.fileno())
            require(len(raw) <= 2 * 1024**2 and before.st_mtime_ns == after.st_mtime_ns and before.st_size == after.st_size,
                    "SCREEN_SHADOW_RECEIPT_SIZE_OR_DRIFT")
        for row in json.loads(raw).get("entries", [])[-80:]:
            moment = instant(row.get("as_of"))
            if (not moment or not first <= moment <= first + timedelta(minutes=2, seconds=17) or
                (row.get("source_sha"), row.get("source_tree")) != (current["source_sha"], current["source_tree"]) or
                row.get("receipt_sha256") != digest({k: v for k, v in row.items() if k != "receipt_sha256"})):
                continue
            plans = {}
            for name, plan in mapping(row.get("plans")).items():
                if name in ("SCALPING", "EQUITY_SPOT"):
                    plans[name] = {"capacity": {**native_source_fields(mapping(plan.get("capacity")), codes=("status",), numbers=("safe_limit",)),
                        "reason_codes": [code(value) for value in mapping(plan.get("capacity")).get("reason_codes", []) if code(value)]},
                        "rejections": {key: value for key, value in mapping(plan.get("reason_counts")).items()
                                       if code(key) and count(value) is not None}}
            output["committed_shadow"].append({"as_of": moment.isoformat(), "sha256": row["receipt_sha256"], "plans": plans,
                "ars": native_source_fields(mapping(mapping(row.get("by_currency")).get("ARS")), numbers=(
                    "evaluated", "eligible", "tradeable", "hot", "warm", "signal_evaluated"))})
        output["shadow_receipt_state"] = "OBSERVED" if output["committed_shadow"] else "NO_MATCHING_RETAINED_RECEIPT"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        output["shadow_receipt_state"] = code(str(exc)) or "SCREEN_SHADOW_RECEIPT_UNAVAILABLE"
    return output


def decision_window(values):
    require(isinstance(values, list) and len(values) == 2, "DECISION_WINDOW_INVALID")
    start, end = (instant(value) for value in values)
    require(start and end and timedelta(0) < end - start <= timedelta(seconds=60)
            and start.astimezone(ART).date() == end.astimezone(ART).date(), "DECISION_WINDOW_INVALID")
    return start, end


def cold_1318_runtime_receipts(db, current, at, *, window=None):
    """Count factual decisions and bind the captured COLD cases to their scanner lots."""
    installed = instant(mapping(mapping(current.get("deployment_phases")).get("physical_installation")).get("containers_started_at"))
    require(installed is not None and installed <= at, "COLD_RELEASE_INSTALL_CLOCK_UNAVAILABLE")
    upper = db.execute("SELECT MAX(id) FROM paper_decisions").fetchone()[0] or 0
    lower = max(0, upper - 12000)
    anchor = db.execute("SELECT decided_at FROM paper_decisions WHERE id<=? ORDER BY id DESC LIMIT 1",
                        (lower,)).fetchone() if lower else None
    capture = datetime(2026, 12, 9, 13, 17, 30, tzinfo=ART)
    captured_end = capture + timedelta(seconds=35)
    if window is not None:
        capture, captured_end = decision_window(window)
        require(installed <= capture < captured_end <= at, "DECISION_WINDOW_NOT_IN_INSTALLED_RELEASE")
    select = """ FROM paper_decisions WHERE source='PRODUCTION_PAPER' AND id>=?
        AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?)"""
    stats = {}
    for key, start, end in (("installed", installed, at), ("last_15m", max(installed, at - timedelta(minutes=15)), at),
                            ("capture", capture, captured_end)):
        counts = db.execute("""SELECT COUNT(*),SUM(action='HOLD'),
            SUM(action='HOLD' AND reason='COLD_DISCOVERY_NO_SIGNAL_BUDGET'),
            SUM(action='BUY'),SUM(action='SELL')""" + select, (lower, start.isoformat(), end.isoformat())).fetchone()
        stats[key] = {"from": start.isoformat(), "through": end.isoformat(),
                      **dict(zip(("decisions","hold","cold_hold","buy","sell"), (value or 0 for value in counts))),
                      "range_anchor_precedes": not lower or bool(anchor and instant(anchor[0]) and instant(anchor[0]) < start)}
    rows = db.execute("""SELECT d.id,d.decided_at,d.symbol,d.action,d.reason,
        CASE WHEN length(CAST(e.payload_json AS BLOB))<=262144 AND json_valid(e.payload_json)
          THEN json_extract(e.payload_json,'$.quote_used.symbol','$.quote_used.asset_class',
                            '$.quote_used.market','$.quote_used.currency','$.quote_used.settlement') END
        FROM paper_decisions d LEFT JOIN decision_evidence_snapshots e USING(decision_key)
        WHERE d.source='PRODUCTION_PAPER' AND d.id>=?
        AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
        ORDER BY d.id DESC LIMIT 40""", (lower,capture.isoformat(),captured_end.isoformat())).fetchall()
    cases = []
    for ident, decided, symbol, action, reason, raw_identity in rows:
        ticker, family, market, currency, settlement = json.loads(raw_identity) if raw_identity else (None,) * 5
        tags = native_source_fields({"symbol": symbol, "settlement": settlement}, symbols=("symbol", "settlement"))
        if not tags["symbol"]:
            continue
        identity = (tags["symbol"], code(family), code(market), code(currency), tags["settlement"])
        exact = identity if ticker == symbol and all(identity) else None
        cases.append((ident, decided, tags["symbol"], action, reason, exact))
    lots = db.execute("""SELECT started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
        FROM universe_cycle_metrics WHERE julianday(started_at)<=julianday(?) AND julianday(finished_at)>=julianday(?)
        ORDER BY id DESC LIMIT 8""", (captured_end.isoformat(),capture.isoformat())).fetchall()
    marks, summaries = {}, []
    for start,end,raw in reversed(lots):
        if not isinstance(raw,str) or "{" not in raw:
            continue
        result = payload(raw[raw.index("{"):])
        plan, scan = mapping(result.get("active_plan")), mapping(result.get("paper_family_scan"))
        if (scan.get("source_sha"), scan.get("source_tree")) != (current["source_sha"], current["source_tree"]):
            continue
        opening = {tuple(row) for row in plan.get("opening_identities",[]) if isinstance(row,list) and len(row)==3}
        assigned = {tuple(row) for row in plan.get("iol_signal_observation", []) if isinstance(row, list) and len(row) == 3}
        scopes = {tuple(row["request"]): row for row in plan.get("read_scopes",[])
                  if isinstance(row,dict) and isinstance(row.get("request"),list) and len(row["request"])==3}
        pairs = mapping(result.get("iol_capacity_cycle")).get("pairs") or []
        pair_identities = {tuple(row[0]) for row in pairs if isinstance(row,list) and row
                           and isinstance(row[0],list) and len(row[0])==5}
        keys = {(identity[0],identity[1],identity[4]) for identity in pair_identities}
        start_at, end_at = instant(start), instant(end)
        for ident, decided, _, _, _, identity in cases:
            decided_at = instant(decided)
            if identity and decided_at and start_at and end_at and start_at <= decided_at <= end_at:
                request = (identity[0],identity[1],identity[4])
                scope = mapping(scopes.get(request))
                exact_scope = tuple(scope.get("identity") or ()) == identity
                marks.setdefault(ident, []).append({"lot_started_at": clock(start), "in_opening_basket": request in opening,
                    "read_priority": code(scope.get("priority")) if exact_scope else None,
                    "observation_slot_assigned": request in assigned,
                    "fresh_pair": identity in pair_identities if exact_scope else None})
        summaries.append({"start":clock(start),"end":clock(end),"planned_opening":len(opening),
            "selected_total":len(scopes),"selected_in_opening":len(scopes.keys() & opening),
            "selected_outside_opening":len(scopes.keys() - opening),"paired_in_opening":len(keys & opening),
            "paired_outside_opening":len(keys - opening),"scope_priorities":dict(Counter(
                code(scope.get("priority")) or "UNAVAILABLE" for scope in scopes.values())),
            "plan_feasible":plan.get("feasible") is True,
            "adaptive":native_source_fields(mapping(plan.get("iol_adaptive_batch")),numbers=(
                "funded_per_batch","window_slots","dispatch_limit","fresh_candidates","candidate_demand")),
            "retained_cold_slots":len(plan.get("cold",[])), "observation_slots_assigned":len(assigned),
            "wire_budget": rate_snapshot(mapping(result.get("iol_wire_budget")))})
    stats["exact_rows"] = [{"symbol":symbol,"at":clock(decided),"action":code(action),"reason":code(reason),
                            "identity":list(identity) if identity else None,
                            **(marks[ident][0] if len(marks.get(ident, ())) == 1 else
                               {"matching_lots": len(marks.get(ident, ()))})}
                           for ident,decided,symbol,action,reason,identity in cases]
    stats["lots"] = summaries
    return stats


def cold_runtime_receipts(db, current, at, rows):
    from rc6_decision_evidence_report import _canonical_hash

    reason = "IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY"
    installed = instant(mapping(mapping(current.get("deployment_phases")).get("physical_installation")).get("containers_started_at"))
    require(installed is not None and installed <= at, "COLD_RELEASE_INSTALL_CLOCK_UNAVAILABLE")
    lower = max(0, (db.execute("SELECT MAX(id) FROM paper_decisions").fetchone()[0] or 0) - 12000)
    bounds = (lower, installed.isoformat(), at.isoformat())
    window = """ WHERE d.source='PRODUCTION_PAPER' AND d.id>=?
        AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<=julianday(?)"""
    total, cold, observed, observed_hold = db.execute("""SELECT COUNT(*),
        SUM(d.action='HOLD' AND d.reason='COLD_DISCOVERY_NO_SIGNAL_BUDGET'),
        SUM(d.reason=?), SUM(d.reason=? AND d.action='HOLD')
        FROM paper_decisions d""" + window, (reason, reason, *bounds)).fetchone()
    require(observed == observed_hold, "OBSERVATION_WITHOUT_PAPER_HOLD")
    anchor = db.execute("SELECT decided_at FROM paper_decisions WHERE id<=? ORDER BY id DESC LIMIT 1",
                        (lower,)).fetchone() if lower else None

    requests, paired, lots = 0, set(), 0
    for _, _, raw in rows[:64]:
        data = payload(raw)
        scan, plan = mapping(data.get("paper_family_scan")), mapping(data.get("active_plan"))
        if (scan.get("source_sha"), scan.get("source_tree")) != (current["source_sha"], current["source_tree"]):
            continue
        assigned = {tuple(key) for key in plan.get("iol_signal_observation", [])}
        if not assigned:
            continue
        lots += 1
        requests += len(assigned)
        ordinary = {tuple(key) for key in plan.get("opening_identities", [])}
        discovery = {tuple(key) for key in plan.get("cold", [])}
        scopes = {tuple(s["request"]): s for s in plan.get("read_scopes", [])}
        used = sum(key in ordinary and s.get("priority") != "OPENED_CRITICAL" for key, s in scopes.items())
        require(plan["feasible"] is True and len(assigned) + used <= plan["warm_slots"]
                and not (assigned & (ordinary | discovery))
                and all(scopes.get(key, {}).get("priority") in {"WARM", "HOT"} for key in assigned),
                "IOL_OBSERVATION_BUDGET_MISMATCH")
        for row in mapping(data.get("iol_capacity_cycle")).get("pairs") or []:
            identity = exact_contract(row[0]) if isinstance(row, list) and len(row) == 5 else None
            if identity and (identity[0], identity[1], identity[4]) in assigned and instant(row[3]):
                paired.add((tuple(identity), instant(row[3])))

    sample = db.execute("""SELECT d.decision_key,d.decided_at,d.symbol,e.payload_sha256,e.payload_json,
        EXISTS(SELECT 1 FROM trade_gate_evaluations g WHERE g.decision_key=d.decision_key)
        FROM paper_decisions d JOIN decision_evidence_snapshots e USING(decision_key)""" + window +
        " AND d.reason=? ORDER BY d.id DESC LIMIT 24", (*bounds, reason)).fetchall()
    witnesses = []
    for key, when, symbol, digest, raw, has_gate in sample:
        evidence = payload(raw)
        quote, details = mapping(evidence.get("quote_used")), mapping(evidence.get("inputs_used"))
        identity = exact_contract([quote.get(k) for k in ("symbol", "asset_class", "market", "currency", "settlement")])
        action = mapping(details.get("observed_signal")).get("action")
        require(evidence and _canonical_hash(evidence) == digest and not has_gate and identity
                and identity[0] == symbol and key == evidence.get("decision_key")
                and ':OBSERVATION_REJECTED:' in key and mapping(evidence.get("decision")).get("action") == "HOLD"
                and action in {"BUY", "HOLD", "SELL"} and details.get("pre_signal_rejection") is False
                and mapping(details.get("entry_gate_trace")).get("stage") == "OBSERVATION_ONLY",
                "IOL_OBSERVED_DECISION_RECEIPT_MISMATCH")
        witnesses.append({"key_sha256": sha256(key.encode()).hexdigest(), "at": clock(when),
                          "observed_action": action, "confirmed_pair": (tuple(identity), instant(when)) in paired})
    return {"installed_at": installed.isoformat(), "decisions": total, "cold_holds": cold or 0,
            "observation_holds": observed_hold or 0, "lots_with_observation": lots,
            "funded_requests": requests, "confirmed_pairs": len(paired), "witnesses": witnesses,
            "range_anchor_precedes": not lower or bool(anchor and instant(anchor[0]) and instant(anchor[0]) < installed)}


def live_coverage_observation(manager, current, database, cuts, at, *, screen_1238=False, cold_1318=False, cold_runtime=False):
    from cg_paper_workspace import artifact_root
    from rc6_dynamic_universe.iol_capacity import read_cycles, safe_iol_capacity
    from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics
    from scripts.porota_rootless_host import Docker

    opening = at.astimezone(ART).replace(hour=10, minute=30, second=0, microsecond=0)
    points = [instant(value) for value in cuts]
    require(all(opening <= point <= at for point in points), "COVERAGE_CUT_OUTSIDE_SESSION")
    families, unique = {}, {}
    screen = {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        deadline = monotonic() + 2
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
        checks = []
        for point in [*points, at]:
            evidence = read_cycles(db, through=point)
            result = safe_iol_capacity(evidence, as_of=point)
            checks.append({"as_of": point.isoformat(), "state": result["status"], "reasons": result["reason_codes"],
                           "cycles": [{"start": clock(row.get("started_at")), "end": clock(row.get("finished_at")),
                                       "complete": row.get("complete"), "authenticated": row.get("authenticated"),
                                       "subscribed": row.get("subscribed")} for row in evidence]})
        rows = db.execute("""SELECT started_at,finished_at,
            CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END
            FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?)
            ORDER BY id DESC LIMIT 65""", (opening.isoformat(),)).fetchall()
        observations = []
        matched_cycles = 0
        for started, ended, raw in rows[:64]:
            if not isinstance(raw, str) or "{" not in raw:
                continue
            data = payload(raw[raw.index("{"):])
            scan = mapping(data.get("paper_family_scan"))
            if (scan.get("source_sha"), scan.get("source_tree")) != (current["source_sha"], current["source_tree"]):
                continue
            matched_cycles += 1
            pairs = mapping(data.get("iol_capacity_cycle")).get("pairs")
            for item in pairs[:256] if isinstance(pairs, list) else ():
                key = exact_contract(item[0]) if isinstance(item, list) and item else None
                if key:
                    unique.setdefault(key[1], set()).add(key)
            scoped = {}
            for field in ("eligible", "selected", "fresh_pairs"):
                scoped[field] = {family: total for family, total in mapping(scan.get(field)).items()
                                 if code(family) and count(total) is not None}
                for name, total in scoped[field].items():
                    family = families.setdefault(name, {"eligible_latest": None, "selected": 0, "fresh_pairs": 0})
                    if field == "eligible":
                        if family["eligible_latest"] is None:
                            family["eligible_latest"] = total
                    else:
                        family[field] += total
            if len(observations) < 8:
                observations.append({"started_at": clock(started), "finished_at": clock(ended),
                                     "complete": scan.get("complete") is True, "hold_reason": code(scan.get("hold_reason")),
                                     **scoped})
        for name, data in families.items():
            data["distinct_pairs"] = len(unique.get(name, ()))
        fci = paper_fci_session_subscriptions(db, at, current["source_sha"], current["source_tree"])
        sqlite_rows = db.execute("""SELECT event_at,event_type,
            CASE WHEN instr(detail,'SQLITE_BUSY')>0 THEN 'SQLITE_BUSY'
                 WHEN instr(detail,'SQLITE_LOCKED')>0 THEN 'SQLITE_LOCKED'
                 WHEN instr(detail,'SQLITE_INTERRUPT')>0 THEN 'SQLITE_INTERRUPT'
                 ELSE 'OperationalError' END
            FROM paper_events WHERE id>=(SELECT MAX(id)-3000 FROM paper_events)
            AND julianday(event_at)>=julianday(?) AND julianday(event_at)<=julianday(?)
            AND (instr(detail,'OperationalError')>0 OR instr(detail,'SQLITE_BUSY')>0
                OR instr(detail,'SQLITE_LOCKED')>0 OR instr(detail,'SQLITE_INTERRUPT')>0)
            ORDER BY id DESC LIMIT 40""", (opening.isoformat(),at.isoformat())).fetchall()
        screen["sqlite_events"] = [{"at": clock(when), "event": code(event), "class": error}
                                  for when, event, error in sqlite_rows if code(event)]
        if screen_1238:
            screen["screen_1238"] = screen_1238_runtime_receipts(db, database, current, points)
        if cold_1318:
            screen["cold_1318"] = cold_1318_runtime_receipts(db, current, at)
        if cold_runtime:
            screen["cold_runtime"] = cold_runtime_receipts(db, current, at, rows)

    roles, failures = {}, {}
    try:
        health, _ = native_source_file(artifact_root(database) / "runtime-health.json", 65536)
        require((health.get("source_sha"), health.get("candidate_tree_sha")) ==
                (current["source_sha"], current["source_tree"]), "CONTROLLER_RELEASE_MISMATCH")
        roles = {role: native_source_fields(row, codes=("state", "last_error"),
            clocks=("started_at", "last_exit_at"), numbers=("pid", "restarts", "spawn_failures"))
            for role, row in mapping(health.get("children")).items() if role in
            {"scanner", "iol_gateway", "intraday_scalping", "exit_reader", "candles", "caucion_cash_sweep"}}
        roles["recorded_at"] = clock(health.get("recorded_at"))
    except (OSError, ValueError, TypeError) as error:
        roles["reason"] = code(str(error)) or "CONTROLLER_READ_UNAVAILABLE"
    def run_with_combined_output(command, **kwargs):
        kwargs["stderr"] = subprocess.STDOUT
        return subprocess.run(command, **kwargs)

    log_reader = Docker(manager.identity, run=run_with_combined_output)
    signatures = ("database is locked", "database table is locked", "No space left on device",
                  "database or disk is full", "IOL_GATEWAY_REATTACH_REQUIRED", "IOL_HTTP_401", "IOL_HTTP_429",
                  "IOL_GATEWAY_EXACT_IDENTITY_UNSUPPORTED",
                  "DYNAMIC_SHADOW_LIVE_SELECTION status=SHADOW_OBSERVING phase=OPEN real_orders_sent=0",
                  "SHADOW_TICK_FAILED", "MemoryError", "OperationalError", "Traceback", "SHADOW_COMMIT",
                  "NameError", "KeyError", "TypeError", "ValueError", "TimeoutError", "BrokenPipeError",
                  "ConnectionError", "IntegrityError", "RecursionError", "AttributeError", "SIGKILL")
    for role in ("observer", "shadow"):
        cid = current["roles"].get(role)
        if not cid:
            continue
        try:
            log = log_reader.command_result("container", "logs", "--since", opening.isoformat(),
                                            "--tail", "400", "--timestamps", cid, timeout=3)
            notes, trace, traces, sqlite_failures = [], [], [], []
            if log.returncode == 0:
                for line in log.stdout.splitlines()[-800:]:
                    stamp = clock(line.split(" ", 1)[0])
                    frame = re.search(r'File "/app/([a-zA-Z0-9_/]+\.py)", line ([0-9]+), in ([a-zA-Z0-9_]+)', line)
                    if frame:
                        trace.append([frame[1], int(frame[2]), frame[3]])
                    for signal in signatures:
                        if signal in line:
                            notes.append([stamp, signal])
                            if signal == "OperationalError":
                                phase = re.search(r"\b((?:IOL|EXIT|FI|PAPER|SCANNER|SCALPING|FCI|CAUCION|CANDLE|RUNTIME)_[A-Z0-9_]{2,74})\b", line)
                                sqlite_code = re.search(r"\bSQLITE_(?:BUSY(?:_[A-Z]+)?|LOCKED(?:_[A-Z]+)?|INTERRUPT|ERROR|IOERR(?:_[A-Z]+)?|CANTOPEN(?:_[A-Z]+)?|FULL|READONLY(?:_[A-Z]+)?)\b", line)
                                lower = line.lower()
                                cause = next((label for phrase, label in (
                                    ("database table is locked", "TABLE_LOCKED"),
                                    ("database is locked", "DATABASE_LOCKED"),
                                    ("no such table", "MISSING_TABLE"), ("no such column", "MISSING_COLUMN"),
                                    ("database disk image is malformed", "MALFORMED_DATABASE"),
                                    ("interrupted", "QUERY_INTERRUPTED"),
                                ) if phrase in lower), None)
                                message = line.partition(" ")[2]
                                structured = payload(message)
                                shape = native_source_fields(structured, codes=("event", "event_type", "stage", "reason_code"))
                                sqlite_failures.append({"at": stamp, "phase": phase[1] if phase else None,
                                    "sqlite_code": sqlite_code[0] if sqlite_code else None, "cause": cause, **shape})
                            if signal == "Traceback":
                                trace = []
                            elif trace:
                                traces.append({"at": stamp, "class": signal, "frames": trace[-8:]})
                                trace = []
            failures[role] = {"log_exit_status": log.returncode, "events": notes[-40:],
                              "exception_frames": traces[-8:], "sqlite_operational_errors": sqlite_failures[-20:]}
        except (RuntimeError, OSError, ValueError, TypeError, AttributeError):
            failures[role] = {"state": "NO_VERIFICADO", "reason": "CONTAINER_LOG_READ_UNAVAILABLE"}

    live = observe_runtime_metrics(manager, current)
    require(live["real_orders_sent"] == 0 and live["provider_traffic_generated"] == 0, "LIVE_PATH_SAFETY_MISMATCH")
    observer = live["containers"]["observer"]
    return {**screen, "from": opening.isoformat(), "through": at.isoformat(), "cycle_rows_in_scope": min(len(rows), 64),
            "cycle_scope_truncated": len(rows) > 64, "matched_release_cycles": matched_cycles,
            "coverage_by_family": families,
            "latest_cycle_reports": observations, "capacity_rechecks": checks,
            "controller": roles, "failure_signatures": failures, "fci_subscriptions": fci,
            "gateway_catalog": live_gateway_catalog_validation(database, at),
            "shadow_live_selection": current_shadow_selection(database, current, datetime.now(timezone.utc),
                                                               include_archive=cold_runtime),
            "gateway_control": observer.get("gateway_control"), "dynamic_funnel": observer.get("dynamic_shadow")}


def prewheel_candle_state(body):
    from scripts.rc6_candle_inmarket_evidence import IOL_SAMPLE_SOURCE, journal_evidence

    error = body.get("collection_error")
    reason = "SQLITE_INTERRUPT" if error == "OperationalError:interrupted" else (
        error.split(":", 2)[1] if isinstance(error, str) and ":" in error else None)
    result = journal_evidence({**body, "collection_failure": reason}, IOL_SAMPLE_SOURCE)
    require(result is not None, "INMARKET_CANDLE_RECEIPT_UNVERIFIED")
    return result


def prewheel_candle_drain(database, receipt):
    cut = instant(receipt.get("observed_at"))
    if cut is None or not receipt.get("checks", {}).get("schema_collected"):
        return {"state": "NO_VERIFICADO", "reason": "CANDLE_OBSERVATION_CUT_MISSING"}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        deadline = monotonic() + 1.5
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
        current_due = db.execute("SELECT COUNT(*) FROM candle_dirty WHERE bar_end<=?",
                                 (datetime.now(timezone.utc).isoformat(),)).fetchone()[0]
        worker = db.execute("SELECT state,heartbeat_at,cursor FROM candle_worker_state WHERE id=1").fetchone()
        rows = db.execute("""WITH recent AS (
            SELECT series_id,bar_start,bar_end FROM candle_versions ORDER BY id DESC LIMIT 4096
        ), cohort AS (
            SELECT DISTINCT series_id,bar_start,bar_end FROM recent WHERE bar_end<=?
        )
        SELECT bar_end, (SELECT MIN(v.known_at) FROM candle_versions v
                           WHERE v.series_id=cohort.series_id AND v.bar_start=cohort.bar_start)
        FROM cohort""", (cut.isoformat(),)).fetchall()
    bars = Counter()
    after = []
    for bar_end, first_known in rows:
        end, known = instant(bar_end), instant(first_known)
        if end is not None and known is not None and end <= cut < known:
            bars[end.isoformat()] += 1
            after.append(known)
    return {"state": "OBSERVED", "cut": cut.isoformat(), "maximum_latest_versions": 4096,
            "closed_bar_keys_in_sample": len(rows), "first_published_after_cut_by_end": dict(sorted(bars.items())),
            "first_after": min(after).isoformat() if after else None,
            "last_after": max(after).isoformat() if after else None, "due_now": current_due,
            "worker": {"state": code(worker[0]), "heartbeat_at": clock(worker[1]), "cursor": count(worker[2])}
            if worker else None}


def native_source_diagnostic(product, tree, slot, request):
    native_source_request(request, {"schema": REQUEST, "slot": slot})
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from cg_paper_workspace import artifact_root
    from rc6_validation_runtime import bind_deploy
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, no_alias
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host

    identity = Identity.current()
    with scheduler_lock(identity):
        _manager, current, _release = verified_host(ROOT, identity)
        require((current["deployment_sha"], current["source_sha"], current["source_tree"], current["image_id"])
                == (request["product_sha"], request["source_sha"], request["source_tree"], request["image_id"])
                and candidate == request["source_sha"], "NATIVE_SOURCE_INSTALLED_RELEASE_MISMATCH")
        database = no_alias(ROOT / DB_RELATIVE)
        before = database_snapshot(database)
        require(before == current["database"] and current["health"]["orders_guard"] == "BLOCKED"
                and type(before.get("real_orders_sent")) is int and before["real_orders_sent"] == 0, "PAPER_DATABASE_SAFETY")
        installed_tree = current["source_tree"]
        marker = bind_deploy(ROOT / "data", build=candidate, tree=installed_tree, now=datetime.now(timezone.utc))
        if marker.get("deployment_sha") != current["deployment_sha"] or marker.get("image_id") != current["image_id"]:
            marker = {}
        probes = (("fci", ROOT / "data/market/iol_family_reference_latest.json", 8*1024**2, native_fund_source_state),
                  ("eod", artifact_root(database) / "iol_daily_eod_latest.json", 4*1024**2, native_eod_source_state),
                  ("daily_technical", ROOT / "data/validation/validation_milestones_compact_rc6.json", 256*1024, native_technical_source_state),
                  ("scheduler_runtime", ROOT / "data/scheduler/systemd_timers.json", 256*1024,
                   lambda body: native_scheduler_snapshot_state(body, marker, datetime.now(timezone.utc))),
                  ("paper_retrospective", artifact_root(database) / "reports/rc6_paper_retrospective_latest.json", 8*1024**2, native_learning_report_state),
                  ("scalping_retrospective", artifact_root(database) / "reports/scalping_retrospective_latest.json", 16*1024**2, native_learning_report_state))
        observations = {}
        coverage_requested = "coverage_cuts" in request
        if request.get("session_gate_evidence") is True:
            gates = paper_session_gate_evidence(identity, current, database, candidate, installed_tree,
                                                datetime.now(timezone.utc))
            observations["session_gates"] = gates
            subscriptions = mapping(gates.get("fci_subscriptions")).get("rows", [])
            required_dates = {row["symbol"]: stamp.astimezone(ART).date().isoformat()
                              for row in subscriptions if row.get("symbol") and (stamp := instant(row.get("requested_at")))}
            if request.get("prewheel_evidence") is True:
                required_dates.update(dict.fromkeys(("ADCUSAD", "ADRDOLA"), gates["session_date_ar"]))
            probes = tuple((name, path, ceiling, (lambda body: native_fund_source_state(body, required_dates))
                            if name == "fci" else project) for name, path, ceiling, project in probes)
        if request.get("prewheel_evidence") is True:
            probes += (("inmarket_candles", ROOT / "data/validation/candle_inmarket_latest.json",
                        32 * 1024, prewheel_candle_state),)
            observations["prewheel_timer_properties"] = literal_timer_properties(
                units=("porota-preopen-rc6.timer", "porota-snapshot-postclose-rc6.timer"))
        if coverage_requested:
            probes = tuple(probe for probe in probes if probe[0] in {"eod", "daily_technical"}) \
                if request.get("session_gate_evidence") is True else ()
        for name, path, ceiling, project in probes:
            try:
                body, metadata = native_source_file(path, ceiling)
                observations[name] = {"file": metadata, "data": project(body)}
            except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
                observations[name] = {"file": {"state": "NO_VERIFICADO", "reason": code(str(exc)) or "NATIVE_SOURCE_READ_UNAVAILABLE"}}
        if request.get("prewheel_evidence") is True:
            candle = observations.get("inmarket_candles", {}).get("data", {})
            try:
                observations["candle_drain"] = prewheel_candle_drain(database, candle)
            except (OSError, sqlite3.Error) as exc:
                observations["candle_drain"] = {"state": "NO_VERIFICADO",
                                                "reason": code(getattr(exc, "sqlite_errorname", None))}
        if coverage_requested:
            observations["live_coverage"] = live_coverage_observation(
                _manager, current, database, request["coverage_cuts"], datetime.now(timezone.utc),
                screen_1238=request.get("screen_1238") is True,
                cold_1318=request.get("cold_1318") is True,
                cold_runtime=request.get("cold_runtime") is True)
        if "decision_window" in request:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                deadline = monotonic() + 2
                db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
                observations["cold_decisions"] = cold_1318_runtime_receipts(
                    db, current, datetime.now(timezone.utc), window=request["decision_window"])
        if not coverage_requested:
            observations["scalping_working_state"] = native_scalping_working_state(database, observations.get("scalping_retrospective"))
        if request.get("exit_case") == BBAR_EXIT_CASE:
            try:
                observations["paper_exit_case"] = native_bbar_exit_case(database)
            except (OSError, ValueError, sqlite3.Error):
                observations["paper_exit_case"] = {"state": "NO_VERIFICADO", "reason": "BBAR_CASE_DB_READ_UNAVAILABLE",
                    "case": BBAR_EXIT_CASE, "paper_id": BBAR_PAPER_ID, "query_only": None}
        if request.get("exit_case") == BBAR_EXIT_CASE or request.get("signal_lab_detail") is True:
            try:
                detail_release = (candidate, installed_tree) if request.get("signal_lab_detail") is True else None
                observations["entry_signal_lab"] = native_signal_lab_state(database, detail_release=detail_release)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, sqlite3.Error):
                observations["entry_signal_lab"] = {"state": "NO_VERIFICADO", "reason": "SIGNAL_LAB_READ_UNAVAILABLE",
                    "raw_rows_exported": False}
        at = datetime.now(timezone.utc)
        if request.get("postclose_receipt") is True:
            postclose = postclose_session_receipts(database, current, at,
                                                  target_session=at.astimezone(ART).date().isoformat())
            campaign = native_campaign_receipt(database, current, current["deployment_sha"], postclose["session"])
        after = database_snapshot(database)
        require(after == before and type(after.get("real_orders_sent")) is int and after["real_orders_sent"] == 0,
                "NATIVE_SOURCE_DATABASE_OR_GUARD_CHANGED")
        receipt = {"schema": SCHEMA, "state": "OBSERVED", "slot": slot,
            "observed_at": at.isoformat(), "requested_product_sha": product,
            "requested_source_tree": tree, "product_sha": current["deployment_sha"], "source_sha": candidate,
            "source_tree": current["source_tree"], "image_id": current["image_id"], "release_attempt": current["attempt"],
            "native_source_state": {"scope": NATIVE_SOURCE_DETAIL, **observations, "maximum_rows_per_source": NATIVE_SOURCE_ROWS,
                "raw_provider_payload_exported": False, "prices_exported": False,
                "cross_file_atomic_snapshot": False}, "database_identity": before,
            "orders_guard": "BLOCKED", "real_orders_sent": before["real_orders_sent"], "real_orders_sent_after": after["real_orders_sent"],
            "read_only": True, "provider_requests_generated": 0, "ppi_watch_queried": False, "host_db_writes": 0, "browser_used": False}
        if request.get("cold_runtime") is True:
            receipt["dashboard_cid"] = current["roles"]["dashboard"]
        if request.get("postclose_receipt") is True:
            receipt.update(dashboard_cid=current["roles"]["dashboard"], phase=gates["market_phase"],
                           runtime={"postclose_session_receipts": postclose, "native_campaign": campaign})
        require(len(json.dumps(receipt, allow_nan=False).encode()) <= NATIVE_SOURCE_BYTES, "NATIVE_SOURCE_RECEIPT_LIMIT")
        return receipt


def monthly_boundary_request(request, standard):
    require(isinstance(request, dict) and set(request) == set(standard) | {"detail", "product_sha", "source_sha", "source_tree", "image_id"}
            and all(request.get(k) == v for k, v in standard.items()) and request.get("detail") == MONTHLY_BOUNDARY_DETAIL
            and all(REVISION.fullmatch(str(request.get(key, ""))) for key in ("product_sha", "source_sha", "source_tree"))
            and re.fullmatch(r"sha256:[0-9a-f]{64}", str(request.get("image_id", ""))), "MONTHLY_BOUNDARY_REQUEST_INVALID")


def monthly_admin_case_proof(db, cutoffs):
    """One historical native void; the existing partition owns its authority."""
    from cd_spot_ledger import partition

    raw = db.execute("""SELECT paper_id,source,status,currency,currency_source,asset_class,market,settlement,
        opened_at,closed_at,close_reason,quantity,entry_price,entry_cost,exit_price,exit_cost,gross_pnl,net_pnl,
        CASE WHEN length(CAST(features_json AS BLOB))<=65536 THEN features_json END features_json
        FROM paper_positions WHERE paper_id=? LIMIT 2""", (MONTHLY_ADMIN_CASE,)).fetchall()
    if not raw:
        return {"paper_id": MONTHLY_ADMIN_CASE, "state": "NOT_FOUND"}
    require(len(raw) == 1 and raw[0]["features_json"] is not None, "MONTHLY_ADMIN_SOURCE_INVALID")
    position = raw[0]
    receipt = db.execute("SELECT * FROM paper_admin_cancellations WHERE paper_id=? LIMIT 2", (MONTHLY_ADMIN_CASE,)).fetchall()
    buys = db.execute("SELECT id,source,side,filled_at,quantity,price,costs FROM paper_fills WHERE paper_id=? LIMIT 3",
                      (MONTHLY_ADMIN_CASE,)).fetchall()
    events = db.execute("""SELECT event_type,CASE WHEN length(CAST(detail AS BLOB))<=4096 THEN detail END detail
        FROM paper_events WHERE paper_id=? AND event_type='PAPER_ADMIN_CANCELLED_NO_MARKET' LIMIT 3""",
        (MONTHLY_ADMIN_CASE,)).fetchall()
    require(len(receipt) <= 1 and len(buys) <= 2 and len(events) <= 2
            and all(row["detail"] is not None for row in events), "MONTHLY_ADMIN_READ_BUDGET")
    result = {"paper_id": MONTHLY_ADMIN_CASE, "state": "OBSERVED", "position": native_source_fields(dict(position),
        codes=("source", "status", "currency", "asset_class", "close_reason"), clocks=("opened_at", "closed_at")),
        "fill_count": len(buys), "event_count": len(events), "fills": [], "cuts": []}
    if receipt:
        record = dict(receipt[0])
        result["receipt"] = native_source_fields(record, codes=("authority", "reason"), clocks=("cancelled_at",))
        for name in ("original_quantity", "original_entry_price", "original_entry_cost"):
            result["receipt"][name] = financial_number(record[name])
        result["receipt_sha256"] = sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    for row in buys:
        result["fills"].append({"id": row["id"], **native_source_fields(dict(row), codes=("source", "side"), clocks=("filled_at",)),
            **{name: financial_number(row[name]) for name in ("quantity", "price", "costs")}})
    result["event_detail_sha256"] = [sha256(row["detail"].encode()).hexdigest() for row in events]
    checks = list(cutoffs)
    canceled = instant(position["closed_at"])
    if canceled:
        checks.insert(0, ("IMMEDIATELY_BEFORE_CANCEL", canceled-timedelta(microseconds=1)))
    for label, at in checks:
        try:
            remaining, slices = partition(db, position, at)
            after = bool(canceled and at >= canceled)
            verified = after and remaining is None and not slices and position["status"] == "CANCELLED_ADMIN"
            result["cuts"].append({"cut": label, "as_of": at.isoformat(),
                "partition_state": "OPEN" if remaining is not None else "VOID_ZERO_CASH" if verified else "NO_VERIFICADO",
                "realized_slices": len(slices), "net_cash_effect": "0" if verified else None,
                "market_sale_created": False if verified else None})
        except (ValueError, TypeError, KeyError, ArithmeticError):
            result["cuts"].append({"cut": label, "as_of": at.isoformat(), "partition_state": "NO_VERIFICADO",
                                   "reason": "NATIVE_ADMIN_PARTITION_UNVERIFIED"})
    return result


def monthly_boundary_values(database, at):
    """Three fixed closing windows and their native specialized cash proofs."""
    from decimal import Decimal
    from cg_paper_workspace import identity_from_connection
    from bt_caucion_paper import CaucionBook, caucion_cash_amounts, paper_caucion_economic_projection
    from rc6_monthly_learning import _close_window

    deadline = monotonic() + 2
    with closing(sqlite3.connect(database.as_uri()+"?mode=ro", uri=True, timeout=.15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
        db.execute("BEGIN")
        workspace = identity_from_connection(db)
        guard = db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        require(guard and guard[0] == "PRODUCTION_PAPER" and type(guard[1]) is int and guard[1] == 0,
                "MONTHLY_BOUNDARY_PAPER_GUARD_INVALID")
        result = {"scope": MONTHLY_BOUNDARY_DETAIL, "dataset_sha256": sha256(workspace["dataset_id"].encode()).hexdigest(),
            "initial_capital_ars": financial_number(json.loads(workspace["initial_capital_json"])["ARS"]),
            "workspace_created_at": clock(workspace["created_at"]), "windows": [], "specialized_counts": {},
            "limits": {"fixed_windows": 3, "rows_per_window": 256, "exported_marks_per_window": 2,
                       "cauciones": 64, "terms_bytes": 65536, "sql_seconds": 2},
            "native_equity_receipts_created": 0, "retrospective_reconstruction_performed": False}
        queries = {
            "paper_cauciones": "SELECT COUNT(*) FROM (SELECT 1 FROM paper_cauciones LIMIT 1025)",
            "family_lifecycles": "SELECT COUNT(*) FROM (SELECT 1 FROM paper_family_lifecycle LIMIT 1025)",
            "family_events": "SELECT COUNT(*) FROM (SELECT 1 FROM paper_family_lifecycle_events LIMIT 1025)",
            "fixed_income_cash_entries": "SELECT COUNT(*) FROM (SELECT 1 FROM paper_fi_cash_entries LIMIT 1025)",
            "future_positions": "SELECT COUNT(*) FROM (SELECT 1 FROM paper_future_positions LIMIT 1025)"}
        for name, sql in queries.items():
            n = db.execute(sql).fetchone()[0]
            result["specialized_counts"][name] = {"count": n if n <= 1024 else None, "lower_bound": n, "truncated": n > 1024}
        require(result["specialized_counts"]["paper_cauciones"]["lower_bound"] <= 64, "MONTHLY_BOUNDARY_CAUCION_BUDGET")
        require(not db.execute("SELECT 1 FROM paper_cauciones WHERE typeof(terms_json)<>'text' OR length(CAST(terms_json AS BLOB))>65536 LIMIT 1").fetchone(),
                "MONTHLY_BOUNDARY_TERMS_BUDGET")
        cauciones = db.execute("SELECT * FROM paper_cauciones ORDER BY paper_id LIMIT 65").fetchall()
        cutoffs = []
        for day in MONTHLY_BOUNDARY_DATES:
            begin, finish = _close_window(date.fromisoformat(day))
            require(finish <= at, "MONTHLY_BOUNDARY_FUTURE_CUT")
            cutoffs.append((day, begin))
            bounds = [(start.strftime("%Y-%m-%dT%H:%M:%S"), (end+timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S"))
                      for start, end in ((begin, finish), (begin.astimezone(timezone.utc), finish.astimezone(timezone.utc)))]
            raw = db.execute("""SELECT * FROM (
                SELECT * FROM paper_equity_by_currency INDEXED BY idx_learning_equity_clock WHERE currency='ARS' AND measured_at>=? AND measured_at<?
                UNION ALL SELECT * FROM paper_equity_by_currency INDEXED BY idx_learning_equity_clock WHERE currency='ARS' AND measured_at>=? AND measured_at<?)
                ORDER BY measured_at,id LIMIT 257""", (*bounds[0], *bounds[1])).fetchall()
            valid = sorted((row for row in raw[:256] if instant(row["measured_at"]) and begin <= instant(row["measured_at"]) <= finish),
                           key=lambda row: (instant(row["measured_at"]), row["id"]))
            selected = [valid[0]] + ([valid[-1]] if valid[-1]["id"] != valid[0]["id"] else []) if valid else []
            window = {"session": day, "begin": begin.isoformat(), "finish": finish.isoformat(),
                      "rows_observed": len(valid), "truncated": len(raw)>256, "marks": []}
            for row in selected:
                mark = {"id": row["id"], "measured_at": clock(row["measured_at"]), "currency": "ARS"}
                for name in ("cash", "exposure", "pending_proceeds", "caucion_principal", "caucion_accrued", "unrealized_pnl", "realized_pnl", "equity"):
                    mark[name] = financial_number(row[name])
                stamp = instant(row["measured_at"])
                projected = paper_caucion_economic_projection(db, cauciones, as_of=stamp)
                cash, settled_net = Decimal(0), Decimal(0)
                proof_rows = []
                for item in projected:
                    if item["currency"] != "ARS":
                        continue
                    state = CaucionBook.state_at(item, stamp)
                    debit, net = caucion_cash_amounts(Decimal(item["principal"]), Decimal(item["gross_interest"]), Decimal(item["total_fees"]), item["fee_payment"])
                    cash += net if state == "MATURED" else -debit if state == "OPEN" else Decimal(0)
                    settled_net += net if state == "MATURED" else Decimal(0)
                    proof_rows.append({"paper_id_sha256": sha256(item["paper_id"].encode()).hexdigest(), "state": state,
                        "opened_at": clock(item["opened_at"]), "maturity_at": clock(item["maturity_at"]), "settled_at": clock(item["settled_at"]),
                        "principal": financial_number(item["principal"]), "gross_interest": financial_number(item["gross_interest"]),
                        "total_fees": financial_number(item["total_fees"]), "net_interest": str(net),
                        "fee_evidence_scope": code(item["fee_evidence_scope"]), "fee_known_at": clock(item.get("fee_known_at_utc")),
                        "original_total_fees": financial_number(item.get("original_total_fees")),
                        "terms_sha256": sha256(item["terms_json"].encode()).hexdigest(), "request_fingerprint": item["request_fingerprint"]})
                mark["caucion_proof"] = {"state": "RECONCILED", "as_of": stamp.isoformat(), "rows": proof_rows,
                    "cash_effect_ars": str(cash), "matured_net_ars": str(settled_net),
                    "all_past_positions_matured": all(item["state"] in {"MATURED", "FUTURE"} for item in proof_rows)}
                window["marks"].append(mark)
            result["windows"].append(window)
        result["administrative_case"] = monthly_admin_case_proof(db, cutoffs)
        require(len(json.dumps(result, allow_nan=False).encode()) <= MONTHLY_BOUNDARY_BYTES, "MONTHLY_BOUNDARY_RECEIPT_LIMIT")
        return result


def monthly_boundary_diagnostic(product, tree, slot, request):
    monthly_boundary_request(request, {"schema": REQUEST, "slot": slot})
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, no_alias
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    identity = Identity.current()
    with scheduler_lock(identity):
        _manager, current, _release = verified_host(ROOT, identity)
        require((current["deployment_sha"], current["source_sha"], current["source_tree"], current["image_id"])
                == (request["product_sha"], request["source_sha"], request["source_tree"], request["image_id"])
                and candidate == request["source_sha"], "MONTHLY_BOUNDARY_INSTALLED_RELEASE_MISMATCH")
        database = no_alias(ROOT / DB_RELATIVE)
        before = database_snapshot(database)
        require(before == current["database"] and current["health"]["orders_guard"] == "BLOCKED", "PAPER_DATABASE_SAFETY")
        observed = monthly_boundary_values(database, datetime.now(timezone.utc))
        after = database_snapshot(database)
        require(after == before, "MONTHLY_BOUNDARY_DATABASE_OR_GUARD_CHANGED")
        receipt = {"schema": SCHEMA, "state": "OBSERVED", "slot": slot, "observed_at": datetime.now(timezone.utc).isoformat(),
            "requested_product_sha": product, "requested_source_tree": tree, "product_sha": current["deployment_sha"],
            "source_sha": candidate, "source_tree": current["source_tree"], "image_id": current["image_id"], "release_attempt": current["attempt"],
            "monthly_boundary_proof": observed, "database_identity": before, "orders_guard": "BLOCKED",
            "real_orders_sent": before["real_orders_sent"], "real_orders_sent_after": after["real_orders_sent"],
            "read_only": True, "provider_requests_generated": 0, "ppi_watch_queried": False, "host_db_writes": 0, "browser_used": False}
        require(len(json.dumps(receipt, allow_nan=False).encode()) <= MONTHLY_BOUNDARY_BYTES, "MONTHLY_BOUNDARY_RECEIPT_LIMIT")
        return receipt


def financial_request(request, standard, product=None):
    """One manual census, never a supervisor, provider call or deployment.

    Add ONE request only when the installed product has been verified:
    {"schema":"porota.rc6.supervision.request.v1","slot":"YYYY-MM-DDTHH-MM",
     "detail":"MONTHLY_FINANCIAL_VALUES_READONLY","months":["2026-11","2026-12"],
     "product_sha":"<40 lowercase hex characters>"}
    The existing workflow supplies the 0–90 minute ART slot and deploy mutex.
    """
    require(isinstance(request, dict) and set(request) == set(standard) | {"detail", "months", "product_sha"}
            and all(request.get(k) == v for k, v in standard.items())
            and request.get("detail") == FINANCIAL_DETAIL
            and request.get("months") == list(FINANCIAL_MONTHS)
            and REVISION.fullmatch(str(request.get("product_sha", "")))
            and (product is None or request["product_sha"] == product), "FINANCIAL_REQUEST_INVALID")


def financial_number(value):
    from decimal import Decimal, InvalidOperation
    if value is None:
        return None
    require(not isinstance(value, bool) and len(str(value)) <= 128, "FINANCIAL_NUMBER_INVALID")
    try:
        number = Decimal(str(value))
        require(number.is_finite() and abs(number.adjusted()) <= 100, "FINANCIAL_NUMBER_INVALID")
    except InvalidOperation:
        raise ValueError("FINANCIAL_NUMBER_INVALID") from None
    return str(number)


def financial_fields(body):
    """An allowlist prevents an unknown JSON key from exporting private text."""
    require(isinstance(body, dict), "FINANCIAL_PAYLOAD_INVALID")
    result = {}
    numbers = ("sample_size wins losses breakeven unreconciled win_rate net_pnl costs expectancy return_pct "
               "drawdown_pct baseline_equity_id closing_equity_id baseline_equity_ars closing_equity_ars "
               "initial_capital_ars cash_ars pending_proceeds_ars positions fills source_positions_inspected "
               "matured_cauciones caucion_net_ars administrative_voids administrative_void_net_cash_ars "
               "source_position_limit source_fills_per_position_limit").split()
    clocks = ("as_of period_start period_end last_closed_at baseline_at closing_at first_fill_at last_fill_at flat_at").split()
    codes = ("currency period_state close_state close_reason return_state return_reason return_method "
             "drawdown_reason baseline_reconstruction_reason closing_reconstruction_reason method quality external_flows").split()
    for key in numbers:
        if key in body:
            result[key] = financial_number(body[key])
    for key in clocks:
        if key in body:
            require(body[key] is None or clock(body[key]) is not None, "FINANCIAL_CLOCK_INVALID")
            result[key] = clock(body[key])
    for key in codes:
        if key in body:
            require(body[key] in (None, "") or code(body[key]) is not None, "FINANCIAL_LABEL_INVALID")
            result[key] = body[key]
    for key in ("close_evidence_sha256", "ledger_sha256", "caucion_ledger_sha256", "administrative_void_sha256", "baseline_release", "closing_release", "reconstruction_release_sha"):
        if key in body:
            value = body[key]
            size = 64 if key.endswith("sha256") else 40
            require(value is None or re.fullmatch(r"[0-9a-f]{" + str(size) + "}", str(value)), "FINANCIAL_HASH_INVALID")
            result[key] = value
    for key in ("baseline_evidence", "closing_evidence"):
        if key in body:
            result[key] = financial_fields(body[key])
    return result


def monthly_financial_values(database, learning, at):
    """Read committed revisions and their native marks; never materialize them."""
    from decimal import Decimal
    from cg_paper_workspace import identity_from_connection
    from rc6_monthly_learning import IPC_SERIES, IPC_SOURCE, VERSION
    from rc6_trader_dashboard import monthly_performance as display

    started = monotonic()
    deadline = started + FINANCIAL_SQL_SECONDS
    gaps = {}
    result = {"scope": FINANCIAL_DETAIL, "currency": "ARS", "months": list(FINANCIAL_MONTHS),
              "as_of_utc": at.isoformat(), "as_of_art": at.astimezone(ART).isoformat(),
              "monthly_performance": [], "monthly_benchmarks": [], "equity_closes": [], "equity_marks": [],
              "limits": {"months": 2, "revisions_per_month": 4, "equity_closes": 32, "equity_marks": 32,
                         "monthly_payload_bytes": 8192, "ipc_payload_bytes": 4096,
                         "sql_seconds": FINANCIAL_SQL_SECONDS, "receipt_bytes": FINANCIAL_BYTES}, "gaps": gaps}
    source_meta = database.stat()
    mark_ids = []

    def rows(db, key, sql, params=()):
        if monotonic() >= deadline:
            gaps[key] = "FINANCIAL_SQL_BUDGET_EXPIRED"
            return []
        return read_rows(db, gaps, key, sql, params)

    def connect(path, *, immutable=False):
        db = sqlite3.connect(path.as_uri() + "?mode=ro" + ("&immutable=1" if immutable else ""), uri=True, timeout=.15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
        db.execute("BEGIN")
        return closing(db)

    with connect(database) as primary:
        workspace = identity_from_connection(primary)
        dataset = workspace["dataset_id"]
        result["dataset_sha256"] = sha256(dataset.encode()).hexdigest()
        result["source_coordinates"] = {"device": source_meta.st_dev, "inode": source_meta.st_ino,
                                         "workspace_created_at": clock(workspace["created_at"])}
        guard = primary.execute("SELECT mode,real_orders_sent,session_state FROM observer_state WHERE id=1").fetchone()
        require(guard and guard[0] == "PRODUCTION_PAPER" and type(guard[1]) is int and guard[1] == 0,
                "FINANCIAL_PAPER_GUARD_INVALID")
        result["guard"] = {"mode": guard[0], "real_orders_sent": guard[1], "session_state": code(guard[2])}
        capital = workspace.get("initial_capital_json")
        require(capital is None or isinstance(capital, str) and len(capital.encode()) <= 4096, "FINANCIAL_CAPITAL_LIMIT")
        result["initial_capital_ars"] = financial_number(json.loads(capital).get("ARS")) if capital else None
        if learning.is_file():
            before = learning.stat()
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "FINANCIAL_LEARNING_ALIAS")
            for suffix in ("-wal", "-journal"):
                sidecar = Path(str(learning) + suffix)
                require(not sidecar.is_symlink() and (not sidecar.exists() or sidecar.stat().st_size == 0),
                        "FINANCIAL_LEARNING_UNCHECKPOINTED")
            with connect(learning, immutable=True) as saved:
                for month in FINANCIAL_MONTHS:
                    published = rows(saved, "monthly_performance_" + month, """SELECT revision,known_at,digest,
                        CASE WHEN length(CAST(payload AS BLOB))<=8192 THEN payload END payload
                        FROM monthly_performance WHERE dataset=? AND version=? AND month=? AND source_dev=?
                        AND source_inode=? AND known_at<=? ORDER BY revision DESC LIMIT 5""",
                        (dataset, VERSION, month, source_meta.st_dev, source_meta.st_ino, at.isoformat(timespec="microseconds")))
                    if not published:
                        gaps.setdefault("monthly_performance_" + month, "MONTHLY_PUBLICATION_NOT_FOUND")
                    if len(published) > 4:
                        gaps["monthly_performance_" + month + "_older_revisions"] = "OLDER_REVISIONS_NOT_EXPORTED"
                    for row in published[:4]:
                        try:
                            require(type(row["revision"]) is int and row["revision"] > 0, "MONTHLY_REVISION_INVALID")
                            raw = row["payload"]
                            require(isinstance(raw, str) and sha256(raw.encode()).hexdigest() == row["digest"], "MONTHLY_SNAPSHOT_DIGEST_UNVERIFIED")
                            body = json.loads(raw)
                            require(body.get("month") == month and body.get("currency") == "ARS"
                                    and instant(body.get("as_of")) and instant(row["known_at"])
                                    and instant(body["as_of"]) <= instant(row["known_at"]) <= at, "MONTHLY_SNAPSHOT_IDENTITY_UNVERIFIED")
                            projected = financial_fields(body)
                            result["monthly_performance"].append({"month": month, "version": VERSION,
                                "revision": row["revision"], "known_at": clock(row["known_at"]), "digest": row["digest"],
                                "digest_verified": True, "values": projected})
                            mark_ids.extend(int(body[key]) for key in ("baseline_equity_id", "closing_equity_id")
                                            if type(body.get(key)) is int and body[key] > 0)
                        except (ValueError, TypeError, KeyError):
                            gaps["monthly_performance_" + month + "_revision_" + str(row["revision"])] = "MONTHLY_REVISION_UNVERIFIED"
                    benchmarks = rows(saved, "monthly_benchmarks_" + month, """SELECT revision,known_at,digest,
                        CASE WHEN length(CAST(payload AS BLOB))<=4096 THEN payload END payload
                        FROM monthly_benchmarks WHERE dataset=? AND indicator='IPC' AND month=? AND known_at<=?
                        ORDER BY revision DESC LIMIT 5""", (dataset, month, at.isoformat(timespec="microseconds")))
                    if not benchmarks:
                        gaps.setdefault("monthly_benchmarks_" + month, "IPC_VERSION_NOT_RECEIVED")
                    if len(benchmarks) > 4:
                        gaps["monthly_benchmarks_" + month + "_older_revisions"] = "OLDER_REVISIONS_NOT_EXPORTED"
                    for row in benchmarks[:4]:
                        try:
                            require(type(row["revision"]) is int and row["revision"] > 0, "IPC_REVISION_INVALID")
                            require(isinstance(row["payload"], str), "IPC_SNAPSHOT_READ_BUDGET")
                            body = json.loads(row["payload"])
                            stable = {key: body.get(key) for key in ("month", "indicator", "pct", "source", "series_id")}
                            require(stable["month"] == month and stable["indicator"] == "IPC"
                                    and stable["source"] == IPC_SOURCE and stable["series_id"] == IPC_SERIES
                                    and sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest() == row["digest"]
                                    and instant(body.get("source_fetched_at")) and instant(row["known_at"])
                                    and instant(body["source_fetched_at"]) <= instant(row["known_at"]) <= at
                                    and re.fullmatch(r"INDEC-IPC-NACIONAL-\d{4}-\d{2}-R[0-9]+-[0-9a-f]{12}", str(body.get("version"))),
                                    "IPC_SNAPSHOT_IDENTITY_UNVERIFIED")
                            result["monthly_benchmarks"].append(stable | {"pct": financial_number(stable["pct"]),
                                "version": body["version"], "revision": row["revision"], "digest": row["digest"],
                                "digest_verified": True, "known_at": clock(row["known_at"]),
                                "source_fetched_at": clock(body["source_fetched_at"]), "released_at": None,
                                "publication_time_basis": "FIRST_VERSIONED_MACRO_RECEIPT"})
                        except (ValueError, TypeError, KeyError):
                            gaps["monthly_benchmarks_" + month + "_revision_" + str(row["revision"])] = "IPC_REVISION_UNVERIFIED"
            after = learning.stat()
            require(all(getattr(before, key) == getattr(after, key) for key in
                        ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")), "FINANCIAL_LEARNING_CHANGED")
            require(all(not Path(str(learning) + suffix).exists() or Path(str(learning) + suffix).stat().st_size == 0
                        for suffix in ("-wal", "-journal")), "FINANCIAL_LEARNING_UNCHECKPOINTED")
            result["learning_coordinates"] = {"device": before.st_dev, "inode": before.st_ino,
                                               "size_bytes": before.st_size, "mtime_ns": before.st_mtime_ns}
        else:
            gaps["monthly_store"] = "LEARNING_STORE_NOT_PUBLISHED"
        latest = rows(primary, "latest_equity", """SELECT id FROM paper_equity_by_currency
            INDEXED BY idx_paper_equity_currency_latest WHERE currency='ARS' ORDER BY id DESC LIMIT 1""")
        latest_id = latest[0][0] if latest else None
        if latest_id is not None:
            mark_ids.insert(0, latest_id)
        else:
            gaps.setdefault("latest_equity", "LATEST_ARS_EQUITY_NOT_FOUND")
        closes = rows(primary, "equity_closes", """SELECT session,equity_id,measured_at,quality,basis,release_sha
            FROM paper_learning_equity_closes WHERE session>=? AND session<=? ORDER BY session DESC LIMIT 33""",
            ("2026-11-01", min("2026-12-31", at.astimezone(ART).date().isoformat())))
        if len(closes) > 32:
            gaps["equity_closes_older"] = "OLDER_EQUITY_CLOSES_NOT_EXPORTED"
        for row in closes[:32]:
            if (re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row["session"])) and instant(row["measured_at"])
                    and instant(row["measured_at"]) <= at and code(row["quality"]) and code(row["basis"])
                    and type(row["equity_id"]) is int and row["equity_id"] > 0
                    and (row["release_sha"] is None or REVISION.fullmatch(str(row["release_sha"])))):
                result["equity_closes"].append(dict(row))
                mark_ids.append(row["equity_id"])
            else:
                gaps["equity_closes_invalid"] = "EQUITY_CLOSE_COORDINATES_INVALID"
        mark_ids = list(dict.fromkeys(mark_ids))
        if len(mark_ids) > 32:
            gaps["equity_marks_older"] = "EQUITY_MARK_LIMIT_REACHED"
        for key in mark_ids[:32]:
            marks = rows(primary, "equity_mark_" + str(key), """SELECT id,measured_at,currency,cash,exposure,
                pending_proceeds,caucion_principal,caucion_accrued,unrealized_pnl,realized_pnl,equity
                FROM paper_equity_by_currency WHERE id=? AND currency='ARS'""", (key,))
            if not marks or not instant(marks[0]["measured_at"]) or instant(marks[0]["measured_at"]) > at:
                gaps["equity_mark_" + str(key)] = "EQUITY_MARK_NOT_OBSERVED_AT_CUT"
                continue
            mark = dict(marks[0])
            for name in set(mark) - {"id", "measured_at", "currency"}:
                mark[name] = financial_number(mark[name])
            mark["measured_at"] = clock(mark["measured_at"])
            components = sum(Decimal(mark[name]) for name in ("cash", "pending_proceeds", "exposure", "caucion_principal", "caucion_accrued"))
            mark["equity_component_delta"] = str(Decimal(mark["equity"]) - components)
            result["equity_marks"].append(mark)
            if key == latest_id:
                result["latest_cash"] = mark
        quality = rows(primary, "valuation_quality", "SELECT currency,measured_at,state,stale_positions FROM paper_valuation_quality WHERE currency='ARS' LIMIT 1")
        if quality:
            result["latest_valuation_quality"] = {"currency": "ARS", "measured_at": clock(quality[0]["measured_at"]),
                "state": code(quality[0]["state"]), "stale_positions": count(quality[0]["stale_positions"]),
                "same_clock_as_latest_cash": bool(result.get("latest_cash") and instant(quality[0]["measured_at"]) == instant(result["latest_cash"]["measured_at"]))}
        else:
            gaps.setdefault("valuation_quality", "ARS_VALUATION_QUALITY_NOT_FOUND")
    result["rem_versions"] = [{"month": month, "pct": financial_number(value), "version": version,
        "known_at": known.isoformat(), "released_on": display.REM_RELEASE_DATES.get(version), "source": url,
        "kind": "ESTIMATE", "origin": "INSTALLED_VERSIONED_DISPLAY_CODE"} for month, value, version, known, url in display.REM
        if month in FINANCIAL_MONTHS and known <= at]
    result["ipc_schedule"] = [{"month": month, "scheduled_at": value[0], "version": value[1],
        "known_at": value[2].isoformat(), "source": value[3]} for month, value in display.IPC_SCHEDULE.items()
        if month in FINANCIAL_MONTHS and value[2] <= at]
    code_path = Path(display.__file__)
    require(code_path.stat().st_size <= 65536, "FINANCIAL_DISPLAY_SOURCE_LIMIT")
    result["benchmark_code_sha256"] = sha256(code_path.read_bytes()).hexdigest()
    require((source_meta.st_dev, source_meta.st_ino) == (database.stat().st_dev, database.stat().st_ino), "FINANCIAL_SOURCE_REPLACED")
    result["read_elapsed_ms"] = round((monotonic() - started) * 1000, 3)
    result["coverage"] = {"verified_monthly_revisions": len(result["monthly_performance"]),
        "verified_ipc_revisions": len(result["monthly_benchmarks"]), "native_equity_marks": len(result["equity_marks"]),
        "exported_months": sorted({row["month"] for row in result["monthly_performance"]}),
        "gap_count": len(gaps), "business_readiness_assessed": False}
    return result


def financial_values_diagnostic(product, tree, slot, request):
    financial_request(request, {"schema": REQUEST, "slot": slot}, product)
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from cg_paper_workspace import artifact_root
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from rc6_counterfactual_close import DB_NAME
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, no_alias
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host

    identity = Identity.current()
    with scheduler_lock(identity):
        _manager, current, _release = verified_host(ROOT, identity)
        require((current["deployment_sha"], current["source_tree"], current["source_sha"]) == (product, tree, candidate),
                "INSTALLED_RELEASE_OR_PRODUCT_TREE_MISMATCH")
        at = datetime.now(timezone.utc)
        require(byma_paper_spot_phase(at) == "CLOSED", "FINANCIAL_CENSUS_REQUIRES_CLOSED")
        database = no_alias(ROOT / DB_RELATIVE)
        before = database_snapshot(database)
        require(before == current["database"] and current["health"]["orders_guard"] == "BLOCKED", "PAPER_DATABASE_SAFETY")
        financial = monthly_financial_values(database, no_alias(artifact_root(database) / "reports" / DB_NAME), at)
        after = database_snapshot(database)
        require(before == after, "FINANCIAL_DATABASE_OR_GUARD_CHANGED")
        receipt = {"schema": SCHEMA, "state": "OBSERVED", "slot": slot, "observed_at": at.isoformat(),
            "product_sha": product, "source_tree": tree, "source_sha": candidate, "image_id": current["image_id"],
            "release_attempt": current["attempt"], "phase": "CLOSED", "financial_values": financial,
            "read_only": True, "provider_requests_generated": 0, "ppi_watch_queried": False,
            "orders_guard": "BLOCKED", "real_orders_sent": before["real_orders_sent"],
            "real_orders_sent_after": after["real_orders_sent"], "host_db_writes": 0,
            "monthly_publications_performed": 0, "browser_used": False}
        dashboard = current.get("roles", {}).get("dashboard")
        if isinstance(dashboard, str) and re.fullmatch(r"[0-9a-f]{64}", dashboard):
            # Bind the optional runner-side visual check to this exact role.
            # No token, environment or new host operation leaves the census.
            receipt["dashboard_cid"] = dashboard
        require(len(json.dumps(receipt, allow_nan=False).encode()) <= FINANCIAL_BYTES, "FINANCIAL_RECEIPT_LIMIT")
        return receipt


def full_database_diagnostic(product, tree, slot, *, source_counts=False):
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from iol_shadow_collector_rc6 import exact_t1_observation_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, decode, no_alias
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    from scripts.rc6_iol_installed_inventory import HISTORY_TABLES

    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, _ = verified_host(ROOT, identity)
        require((current["deployment_sha"], current["source_tree"], current["source_sha"]) == (product, tree, candidate),
                "INSTALLED_RELEASE_OR_PRODUCT_TREE_MISMATCH")
        now = datetime.now(timezone.utc)
        require(byma_paper_spot_phase(now) == "CLOSED" and exact_t1_observation_phase(now) is None,
                "FULL_DB_CHECK_REQUIRES_MARKET_CLOSED")
        database = ROOT / DB_RELATIVE
        before = database_snapshot(database)
        require(before == current["database"] and current["health"]["orders_guard"] == "BLOCKED", "PAPER_DATABASE_SAFETY")
        cold = no_alias(ROOT / "data/market_history.db")
        started = monotonic()
        if source_counts:
            archive = archive_source_counts(database, cold, started + 135)
            fci = fci_paper_inventory_diagnostic(database, no_alias(ROOT / "data/market/iol_family_reference_latest.json"),
                                                 candidate, tree)
            require(database_snapshot(database) == before, "ARCHIVE_DATABASE_IDENTITY_CHANGED")
            return {"schema": SCHEMA, "state": "OBSERVED", "slot": slot,
                    "observed_at": datetime.now(timezone.utc).isoformat(), "elapsed_seconds": round(monotonic() - started, 3),
                    "product_sha": product, "source_tree": tree, "source_sha": candidate, "image_id": current["image_id"],
                    "release_attempt": current["attempt"], "phase": "CLOSED", "archive": archive, "fci_paper": fci,
                    "read_only": True, "ppi_watch_queried": False, "provider_requests_generated": 0,
                    "orders_guard": "BLOCKED", "real_orders_sent": before["real_orders_sent"]}
        with closing(sqlite3.connect(cold.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            counts = {}
            for table in HISTORY_TABLES:
                deadline = monotonic() + 12
                connection.set_progress_handler(lambda: int(monotonic() >= deadline), 2000)
                counts[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            # Preserve a single snapshot for the cold counts and integrity result.
            deadline = started + 450
            try:
                require(connection.execute("PRAGMA quick_check(1)").fetchone() == ("ok",),
                        "COLD_FULL_DB_CHECK_FAILED")
            except sqlite3.OperationalError as error:
                if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                    raise ValueError("COLD_FULL_DB_CHECK_DEADLINE") from None
                raise
            cold_elapsed = monotonic() - started
        seconds_left = int(900 - (monotonic() - started))
        require(seconds_left > 0, "FULL_DB_CHECK_DEADLINE")
        process = manager.docker.command_result("container", "exec", current["roles"]["observer"],
            "timeout", "--kill-after=2s", f"{seconds_left}s", "python", "-B", "-m", "rc6_full_db_integrity",
            timeout=seconds_left + 5)
        require(process.returncode == 0, "FULL_DB_CHECK_PROCESS_FAILED")
        hot = decode(process.stdout)
        require(hot.get("schema") == "POROTA_RC6_FULL_DB_INTEGRITY_V1" and hot.get("read_only") is True
                and hot.get("state") == "COMPLETED" and hot.get("status") == "GREEN" and hot.get("quick_check") == "ok"
                and hot.get("observer_mode") == "PRODUCTION_PAPER" and type(hot.get("real_orders_sent")) is int
                and hot["real_orders_sent"] == 0 and database_snapshot(database) == before, "FULL_DB_CHECK_UNVERIFIED")
        return {"schema": SCHEMA, "state": "OBSERVED", "slot": slot, "observed_at": datetime.now(timezone.utc).isoformat(),
                "product_sha": product, "source_tree": tree, "source_sha": candidate, "image_id": current["image_id"],
                "release_attempt": current["attempt"], "phase": "CLOSED", "hot": hot,
                "cold": {"check": "PRAGMA quick_check(1)", "quick_check": "ok",
                         "elapsed_seconds": round(cold_elapsed, 3), "read_only": True},
                "history_table_counts": counts,
                "read_only": True, "ppi_watch_queried": False, "provider_requests_generated": 0,
                "orders_guard": "BLOCKED", "real_orders_sent": hot["real_orders_sent"]}


def request_slot(now):
    changed = subprocess.check_output(["git", "diff-tree", "--no-commit-id", "--name-status", "-r", "HEAD"], text=True)
    entries = changed.splitlines()
    require(len(entries) == 1 and entries[0].startswith("A\t"), "SINGLE_NEW_REQUEST_REQUIRED")
    path = entries[0][2:]
    match = REQUEST_PATH.fullmatch(path)
    require(match, "SUPERVISION_REQUEST_PATH_INVALID")
    slot = match[1]
    raw = Path(path).read_bytes()
    require(len(raw) <= 4096, "SUPERVISION_REQUEST_INVALID")
    request = json.loads(raw)
    standard = {"schema": REQUEST, "slot": slot}
    at = datetime.strptime(slot, "%Y-%m-%dT%H-%M").replace(tzinfo=ART)
    require(timedelta(0) <= now - at <= timedelta(minutes=90), "SUPERVISION_REQUEST_OUTSIDE_WINDOW")
    if isinstance(request, dict) and request.get("detail") == MONTHLY_BOUNDARY_DETAIL:
        monthly_boundary_request(request, standard)
        return slot, "23", request
    if isinstance(request, dict) and request.get("detail") == NATIVE_SOURCE_DETAIL:
        native_source_request(request, standard)
        return slot, "22", request
    if isinstance(request, dict) and request.get("detail") == LOCK_CUSTODY_DETAIL:
        lock_custody_request(request, standard)
        return slot, "21", request
    if isinstance(request, dict) and request.get("detail") == TIMER_PROPERTIES_DETAIL:
        timer_properties_request(request, standard)
        return slot, "20", request
    if isinstance(request, dict) and request.get("detail") == FINANCIAL_DETAIL:
        financial_request(request, standard)
        return slot, "19", request
    if isinstance(request, dict) and request.get("detail") == WHEEL_DETAIL and "cycle_cuts" in request:
        require(set(request) - {"comparison_release"} == set(standard) | {"detail", "cycle_cuts", "product_sha"}
                and all(request[key] == value for key, value in standard.items())
                and REVISION.fullmatch(request.get("product_sha", "")), "SUPERVISION_REQUEST_INVALID")
        prior = request.get("comparison_release")
        if prior is not None:
            require(isinstance(prior, dict) and set(prior) == {"source_sha", "source_tree", "installed_at", "run_id"}
                    and REVISION.fullmatch(str(prior["source_sha"])) and REVISION.fullmatch(str(prior["source_tree"]))
                    and type(prior["run_id"]) is int and prior["run_id"] > 0
                    and instant(prior["installed_at"]) and timedelta(0) <= at-instant(prior["installed_at"]) <= timedelta(days=7),
                    "RELEASE_COMPARISON_SPEC_INVALID")
        cuts = request["cycle_cuts"]
        require(isinstance(cuts, list) and 1 <= len(cuts) <= 2, "SUPERVISION_CYCLE_CUTS_INVALID")
        parsed = [instant(cut) for cut in cuts]
        require(all(moment and timedelta(0) <= at - moment <= timedelta(days=7) for moment in parsed)
                and parsed == sorted(set(parsed)), "SUPERVISION_CYCLE_CUTS_INVALID")
        return slot, "15", {**request, "cycle_cuts": [moment.isoformat() for moment in parsed]}
    if isinstance(request, dict) and request.get("detail") in {SESSION_DETAIL, LEARNING_DETAIL, RECONSTRUCTION_DETAIL, SESSION_GAPS_DETAIL}:
        required = {**standard, "detail": request["detail"]}
        require(all(request.get(k) == v for k, v in required.items())
                and request.keys() <= required.keys() | {"session", "product_sha", "release_cuts", "decision_ids"}
                and REVISION.fullmatch(request.get("product_sha", "")), "SUPERVISION_REQUEST_INVALID")
        census_window(request, at, now)
        census_release_cuts(request, at)
        census_id_range(request)
        return slot, {SESSION_DETAIL: "2", LEARNING_DETAIL: "14", RECONSTRUCTION_DETAIL: "16", SESSION_GAPS_DETAIL: "17"}[request["detail"]], request
    require(request in (standard, {**standard, "detail": WHEEL_DETAIL},
                        {**standard, "detail": SPECIALIZED_DETAIL},
                        {**standard, "detail": SOURCE_DETAIL},
                        {**standard, "detail": INTEGRAL_DETAIL},
                        {**standard, "detail": PREWHEEL_DB_DETAIL},
                        {**standard, "detail": LIVE_DETAIL},
                        {**standard, "detail": EXIT_DETAIL},
                        {**standard, "detail": DEPLOY_LOCK_DETAIL},
                        {**standard, "detail": CAPACITY_DETAIL},
                        {**standard, "detail": FULL_DB_DETAIL},
                        {**standard, "detail": ARCHIVE_SOURCE_DETAIL},
                        {**standard, "detail": POSTCLOSE_DETAIL},
                        {**standard, "detail": ARCHITECTURE_DETAIL}), "SUPERVISION_REQUEST_INVALID")
    return slot, {None: "0", WHEEL_DETAIL: "1", SPECIALIZED_DETAIL: "3",
                  SOURCE_DETAIL: "4", INTEGRAL_DETAIL: "5", PREWHEEL_DB_DETAIL: "6",
                  LIVE_DETAIL: "7", EXIT_DETAIL: "8", ARCHITECTURE_DETAIL: "9",
                  DEPLOY_LOCK_DETAIL: "10", CAPACITY_DETAIL: "11", FULL_DB_DETAIL: "12",
                  POSTCLOSE_DETAIL: "13", ARCHIVE_SOURCE_DETAIL: "18"}[request.get("detail")], None


def host_probe_source(profile):
    # The installed release is read-only. Stream only these reviewed helpers from
    # the pinned audit checkout in the same interpreter as the existing probe.
    probe = Path(__file__)
    if profile not in {"16", "17"}:
        return probe.read_bytes()
    modules = ("rc6_host_session_audit.py", "rc6_paper_session_audit.py", probe.name)
    return b"\n".join(probe.with_name(name).read_bytes() for name in modules)


def main():
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    product, tree, output = sys.argv[1:]
    slot = None
    try:
        require(REVISION.fullmatch(product) and REVISION.fullmatch(tree), "SUPERVISION_PRODUCT_IDENTITY_INVALID")
        slot, profile, census = request_slot(datetime.now(ART))
        args = ("/usr/bin/python3", "-I", "-B", "-", "--remote", product, tree, slot, profile)
        if profile in {"19", "20", "21", "22", "23"}:
            args = ("/usr/bin/timeout", "--kill-after=1s", "25s" if profile == "20" else "15s", *args)
        if census is not None:
            if profile in {"20", "21", "22", "23"}:
                validator = {"20": timer_properties_request, "21": lock_custody_request, "22": native_source_request, "23": monthly_boundary_request}[profile]
                validator(census, {"schema": REQUEST, "slot": slot})
            else:
                require(census["product_sha"] == product, "SESSION_AUDIT_PRODUCT_CHANGED")
            args += (base64.urlsafe_b64encode(json.dumps(census).encode()).decode(),)
        with connection(os.environ) as (ssh, _scp, _target):
            proc = ssh_run(ssh, args,
                           data=host_probe_source(profile), timeout={"12": 965, "16": 115, "17": 115, "18": 155, "19": 20, "20": 30, "21": 20, "22": 20, "23": 20}.get(profile, 60))
        require(proc.returncode == 0, "SUPERVISION_HOST_READ_FAILED")
        require(profile != "19" or len(proc.stdout) <= FINANCIAL_BYTES, "FINANCIAL_RECEIPT_LIMIT")
        require(profile != "20" or len(proc.stdout) <= TIMER_PROPERTIES_BYTES, "TIMER_PROPERTIES_RECEIPT_LIMIT")
        require(profile != "21" or len(proc.stdout) <= LOCK_CUSTODY_BYTES, "LOCK_CUSTODY_RECEIPT_LIMIT")
        require(profile != "22" or len(proc.stdout) <= NATIVE_SOURCE_BYTES, "NATIVE_SOURCE_RECEIPT_LIMIT")
        require(profile != "23" or len(proc.stdout) <= MONTHLY_BOUNDARY_BYTES, "MONTHLY_BOUNDARY_RECEIPT_LIMIT")
        receipt = decode_receipt(proc.stdout)
        if profile in {"16", "17"} and receipt.get("encoding") == "gzip+base64":
            from io import BytesIO
            packed = base64.b64decode(receipt["data"], validate=True)
            with gzip.GzipFile(fileobj=BytesIO(packed)) as archive:
                raw = archive.read(2 * 1024 * 1024 + 1)
            require(len(raw) <= 2 * 1024 * 1024, "SESSION_AUDIT_EXPANDED_RECEIPT_OVERSIZE")
            receipt = json.loads(raw)
        require(receipt.get("schema") == SCHEMA and receipt.get("slot") == slot, "SUPERVISION_RECEIPT_INVALID")
        if receipt.get("state") != "OBSERVED":
            reason = code(receipt.get("reason")) or "SUPERVISION_HOST_READ_UNAVAILABLE"
            if reason == "SUPERVISION_HOST_READ_UNAVAILABLE" and code(receipt.get("diagnostic")):
                reason = receipt["diagnostic"]
            raise ValueError(reason)
        verified_tree = (receipt.get("source_tree") == tree if profile not in {"10", "11", "20", "21", "22", "23"} else
                         receipt.get("requested_source_tree") == tree and REVISION.fullmatch(receipt.get("source_tree", "")))
        expected_product = census["product_sha"] if profile in {"20", "21", "22", "23"} else product
        require(receipt.get("product_sha") == expected_product and verified_tree
                and receipt.get("read_only") is True and receipt.get("ppi_watch_queried") is False
                and receipt.get("orders_guard") == "BLOCKED"
                and type(receipt.get("real_orders_sent")) is int and receipt["real_orders_sent"] == 0
                and type(receipt.get("provider_requests_generated")) is int and receipt["provider_requests_generated"] == 0,
                "SUPERVISION_RECEIPT_SAFETY_MISMATCH")
        if profile in {"2", "16", "17"}:
            result = receipt["runtime"]["closed_session_audit"]
            start, end = census_window(census, instant(result["requested_at_utc"]), instant(receipt["observed_at"]))
            require(result["session"] == census["session"] and (result["from"], result["through_exclusive"])
                    == (start.isoformat(), end.isoformat()), "SESSION_AUDIT_RECEIPT_BOUNDS_MISMATCH")
        if profile == "14":
            require(receipt["runtime"]["retained_entry_inputs"]["session"] == census["session"],
                    "SESSION_AUDIT_RECEIPT_BOUNDS_MISMATCH")
        if profile == "19":
            require(receipt["financial_values"]["scope"] == FINANCIAL_DETAIL
                    and receipt["financial_values"]["months"] == list(FINANCIAL_MONTHS)
                    and receipt.get("real_orders_sent_after") == 0 and receipt.get("browser_used") is False
                    and receipt.get("host_db_writes") == 0 and receipt.get("monthly_publications_performed") == 0,
                    "FINANCIAL_RECEIPT_SAFETY_MISMATCH")
        if profile == "20":
            require(receipt.get("requested_product_sha") == product
                    and all(receipt.get(key) == census[key] for key in ("source_sha", "source_tree", "image_id"))
                    and receipt["timer_properties"]["scope"] == TIMER_PROPERTIES_DETAIL
                    and type(receipt.get("real_orders_sent_after")) is int and receipt["real_orders_sent_after"] == 0
                    and receipt.get("host_db_writes") == 0 and receipt.get("browser_used") is False,
                    "TIMER_PROPERTIES_RECEIPT_SAFETY_MISMATCH")
        if profile == "21":
            require(receipt.get("requested_product_sha") == product
                    and all(receipt.get(key) == census[key] for key in ("source_sha", "source_tree", "image_id"))
                    and receipt["lock_custody"]["scope"] == LOCK_CUSTODY_DETAIL
                    and type(receipt.get("real_orders_sent_after")) is int and receipt["real_orders_sent_after"] == 0
                    and receipt.get("host_db_writes") == 0 and receipt.get("browser_used") is False,
                    "LOCK_CUSTODY_RECEIPT_SAFETY_MISMATCH")
        if profile == "22":
            require(receipt.get("requested_product_sha") == product
                    and all(receipt.get(key) == census[key] for key in ("source_sha", "source_tree", "image_id"))
                    and receipt["native_source_state"]["scope"] == NATIVE_SOURCE_DETAIL
                    and receipt["native_source_state"].get("raw_provider_payload_exported") is False
                    and receipt["native_source_state"].get("prices_exported") is False
                    and type(receipt.get("real_orders_sent_after")) is int and receipt["real_orders_sent_after"] == 0
                    and receipt.get("host_db_writes") == 0 and receipt.get("browser_used") is False,
                    "NATIVE_SOURCE_RECEIPT_SAFETY_MISMATCH")
            if census.get("exit_case") == BBAR_EXIT_CASE:
                observations = receipt["native_source_state"]
                case = observations["paper_exit_case"]
                require(case.get("case") == BBAR_EXIT_CASE and case.get("paper_id") == BBAR_PAPER_ID
                        and (case.get("query_only") is True or
                             case.get("state") == "NO_VERIFICADO" and case.get("query_only") is None)
                        and observations["entry_signal_lab"].get("raw_rows_exported") is False,
                        "NATIVE_SOURCE_EXIT_CASE_RECEIPT_INVALID")
            if census.get("signal_lab_detail") is True:
                observations = receipt["native_source_state"]
                lab = observations["entry_signal_lab"]
                require("paper_exit_case" not in observations and lab.get("raw_rows_exported") is False
                        and mapping(lab.get("checkpoint")).get("raw_rows_exported", False) is False,
                        "NATIVE_SOURCE_SIGNAL_LAB_RECEIPT_INVALID")
        if profile == "23":
            require(receipt.get("requested_product_sha") == product
                    and all(receipt.get(key) == census[key] for key in ("source_sha", "source_tree", "image_id"))
                    and receipt["monthly_boundary_proof"]["scope"] == MONTHLY_BOUNDARY_DETAIL
                    and receipt["monthly_boundary_proof"].get("native_equity_receipts_created") == 0
                    and receipt["monthly_boundary_proof"].get("retrospective_reconstruction_performed") is False
                    and type(receipt.get("real_orders_sent_after")) is int and receipt["real_orders_sent_after"] == 0
                    and receipt.get("host_db_writes") == 0 and receipt.get("browser_used") is False,
                    "MONTHLY_BOUNDARY_RECEIPT_SAFETY_MISMATCH")
        if profile in {"19", "20", "21", "22", "23"}:
            receipt["audit_script_sha256"] = sha256(host_probe_source(profile)).hexdigest()
            audit_commit = os.getenv("GITHUB_SHA", "")
            receipt["audit_commit_sha"] = audit_commit if REVISION.fullmatch(audit_commit) else None
            ceiling = {"19": FINANCIAL_BYTES, "20": TIMER_PROPERTIES_BYTES, "21": LOCK_CUSTODY_BYTES, "22": NATIVE_SOURCE_BYTES, "23": MONTHLY_BOUNDARY_BYTES}[profile]
            require(len(json.dumps(receipt, allow_nan=False).encode()) <= ceiling, "SUPERVISION_RECEIPT_SIZE_LIMIT")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        receipt = {"schema": SCHEMA, "state": "NO_VERIFICADO", "slot": slot,
                   "checked_at": datetime.now(timezone.utc).isoformat(), "reason": code(str(exc)) or "SUPERVISION_SAMPLE_FAILED"}
    Path(output).write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")
    public_summary = {key: receipt.get(key) for key in ("state", "slot", "observed_at", "product_sha",
                       "read_only", "orders_guard", "real_orders_sent", "reason")}
    print("RC6_SUPERVISION_RECEIPT " + json.dumps(public_summary, sort_keys=True), flush=True)
    return 0 if receipt["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        product, tree, slot, profile, *extra = sys.argv[2:]
        try:
            require(profile in {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23"},
                    "SUPERVISION_PROFILE_INVALID")
            require(len(extra) == int(profile in {"2", "14", "15", "16", "17", "19", "20", "21", "22", "23"}), "SUPERVISION_PROFILE_ARGUMENTS_INVALID")
            census = json.loads(base64.urlsafe_b64decode(extra[0])) if extra else None
            receipt = (monthly_boundary_diagnostic(product, tree, slot, census) if profile == "23" else
                       native_source_diagnostic(product, tree, slot, census) if profile == "22" else
                       lock_custody_diagnostic(product, tree, slot, census) if profile == "21" else
                       timer_properties_diagnostic(product, tree, slot, census) if profile == "20" else
                       financial_values_diagnostic(product, tree, slot, census) if profile == "19" else
                       full_database_diagnostic(product, tree, slot, source_counts=profile == "18") if profile in {"12", "18"} else
                       host_capacity_diagnostic(product, tree, slot) if profile == "11" else
                       deploy_lock_sample(product, tree, slot) if profile == "10" else
                       sample(product, tree, slot, wheel=profile in {"1", "5", "7", "8", "9", "15"}, closed_session=profile in {"2", "16", "17"},
                             specialized=profile == "3", sources=profile == "4", integral=profile == "5",
                             db_receipts=profile == "6", live=profile == "7", exit_chain=profile in {"8", "13"},
                             architecture=profile == "9", postclose=profile == "13", census=census,
                             learning_followup=profile == "14"))
        except Exception as exc:
            # Public Actions output can identify a bounded stage and exception
            # class without emitting exception messages, paths or raw SQLite.
            trace = exc.__traceback__
            stage = None
            stages = {"closed_session_audit", "session_spot_execution_evidence", "host_session_audit",
                      "native_campaign_receipt", "specialized_session_audit", "postclose_session_receipts"}
            while trace is not None:
                name = trace.tb_frame.f_code.co_name
                if name in stages:
                    stage = name.upper()
                trace = trace.tb_next
            receipt = {"schema": SCHEMA, "slot": slot, "state": "NO_VERIFICADO",
                       "reason": code(str(exc)) or "SUPERVISION_HOST_READ_UNAVAILABLE"}
            if stage:
                receipt["diagnostic"] = stage + "_" + type(exc).__name__.upper()
        if profile in {"16", "17"} and receipt.get("state") == "OBSERVED":
            # One bounded transport envelope for the complete day's projected fields.
            body = json.dumps(receipt, separators=(",", ":"), allow_nan=False).encode()
            receipt = {"encoding": "gzip+base64", "data": base64.b64encode(gzip.compress(body)).decode("ascii")}
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

