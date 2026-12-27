"""IOL capacity from completed cycles; PAPER priority from its own selection."""
from collections import Counter
from contextlib import closing
from datetime import timedelta
import json
import math
import os
from re import fullmatch
import sqlite3

from co_market_sessions_hf6 import byma_paper_spot_open
from rc6_iol_intraday import FRESH_SECONDS
from rc6_operator_family_hold import paper_entry_hold_reason
from rc6_paper_selection_reader import CAPACITY_STATUS, report_authority
from .common import digest, stamp
from .routing import EQUITY_FAMILIES


SCHEMA = "rc6.iol-scanner-capacity.v1"
CADENCE_SECONDS = FRESH_SECONDS
_CYCLE_COUNT = 3
_ASSET_REUSE_COUNTER = "scanner_asset_reuses_total"


def paired_sample(quote, identity):
    evidence = quote.iol_trade_evidence or {}
    if (quote.metadata_source != "IOL_REST" or evidence.get("identity") != list(identity)
            or quote.opening_block_reason or quote.time_error(quote.observed_at, require_trade=True)
            or not 0 < quote.bid <= quote.ask or min(quote.bid_size, quote.ask_size) <= 0):
        return None
    return [list(identity), quote.trade_at, quote.book_at, quote.observed_at,
            evidence.get("gateway_generation")]


_RATE_FIELDS = ("rate_mode", "rate_reason", "capacity_per_minute", "initial_calls_per_minute", "rate_changes_total")
_GROWTH_REASONS = {"PACED_DEMAND_AND_SUCCESSFUL_SERVICE", "PENDING_WS_CONFIRMATIONS"}


def _rate_receipt(wire):
    if not isinstance(wire, dict) or "rate_mode" not in wire:
        return None
    receipt = {key: wire[key] for key in (*_RATE_FIELDS, "cooldown_seconds", "transport_recovery") if key in wire}
    window = wire.get("last_rate_window")
    if isinstance(window, dict):
        receipt["last_rate_window"] = {key: window[key] for key in (
            "before_per_minute", "after_per_minute", "successful_reads", "paced_successful_reads",
            "unfunded_ws_read_demand", "mean_service_ms") if key in window}
    return receipt


def _dispatch_binding(cycle, proof):
    return digest([proof, *(cycle[key] for key in (
        "generation", "budget", "complete", "pairs", "wire_attempts", "rate_limited_attempts")),
        cycle.get(_ASSET_REUSE_COUNTER)])


def _local_trade_rejection(row, request):
    """An exact WS veto before REST is neither a served pair nor a deferred request."""
    key = row["identity"]
    return (row["stage"] == "TRADE_REFRESH" and row["scanner_turn"] == "REJECTED"
            and row["reason"] in ("SUBSCRIPTION_PENDING", "TRADE_OUTSIDE_WINDOW")
            and row["first_veto"] == row["reason"]
            and row["priority"] in ("HOT", "WARM", "STRATEGY_HOT", "DISCOVERY")
            and row["planned_turn"] in ("RECURRING", "SPECIALIZED", "EQUITY_HOT", "OBSERVATION")
            and isinstance(key, (tuple, list)) and len(key) == 5 and key[2] == "BYMA"
            and all(isinstance(part, str) and part for part in key)
            and (key[0], key[1], key[4]) == request
            # Admit only the pre-read receipt. Reject clocks, pair evidence,
            # failures from later stages and any broker or EXIT decision.
            and row.keys() <= {"identity", "request", "priority", "ordinal", "equity_priority",
                               "read_started", "at", "stage", "reason", "engine", "planned_turn",
                               "scanner_turn", "first_veto", "budget_cause"})


def _dispatch_proof(before, cycle, scan):
    """Bind service to the owner's actual funding and the exact scanner outcomes.

    A time-boxed batch can finish its useful work before the final REST
    requests even start. This receipt never marks that scan complete and
    gives zero credit to its unstarted requests.
    """
    from rc6_iol_market_gateway import _scoped_exit_budget
    from .iol_dispatch import DEFERRED

    try:
        budget, wire = cycle["budget"], before["wire_budget"]
        count = _wire_count(before["exit_wire_plan"]["position_count"])
        protected, scope = _scoped_exit_budget(count, budget["exit_scope_sha256"], before)
        if (not scope or scope["uncached_exit_calls"] != budget["uncached_exit_calls"]
                or protected != budget["planned_exit_calls"]
                or before["session_generation"] != _cycle_owner(cycle)
                or before["trade_stream_state"] != "SUBSCRIBED"
                or _wire_count(before["rate_limited_attempts"]) != cycle["rate_limited_attempts"]
                or wire["cooldown_seconds"] != 0 or wire["capacity_per_minute"] != budget["calls_per_minute"]
                or wire["reserved_auth"] != budget.get("planned_auth_calls", 1)
                or wire.get("collector_slots_per_minute", 0) != budget.get("planned_collector_calls", 0)):
            return None
        outside = _wire_count(wire["available_non_exit"])
        room = _wire_count(wire["available_scanner"] if budget.get("planned_collector_calls") else outside)
        outcomes = scan["outcomes"]
        release = [scan["source_sha"], scan["source_tree"]]
        if (not all(fullmatch("[0-9a-f]{40}", sha) for sha in release)
                or not 0 < len(outcomes) <= budget["scanner_batch_limit"]
                or not 3 * len(outcomes) <= room <= outside <= wire["capacity_per_minute"]
                or scan["complete"] is not cycle["complete"]
                or scan["hold_reason"] != (None if cycle["complete"] else DEFERRED)
                or scan["interrupted_before_dispatch"] != 0):
            return None
        selected, started, fresh = Counter(), Counter(), Counter()
        requests, served = set(), []
        deferred = 0
        for row in outcomes:
            request = tuple(row["request"])
            if len(request) != 3 or request in requests or row["stage"] == "NOT_DISPATCHED":
                return None
            requests.add(request)
            selected[request[1]] += 1
            if row["read_started"] is False:
                if row["stage"] == "TRADE_REFRESH" and _local_trade_rejection(row, request):
                    continue
                if (row["stage"] != "BEFORE_REST" or row["reason"] != DEFERRED
                        or row["scanner_turn"] != "DEFERRED" or row["priority"] == "OPENED_CRITICAL"
                        or row.get("fresh_pair")):
                    return None
                deferred += 1
                continue
            if (row["read_started"] is not True or row["stage"] in ("BEFORE_REST", "TRADE_REFRESH")
                    or row["scanner_turn"] in ("NOT_DISPATCHED", "DEFERRED") or row["reason"] == DEFERRED):
                return None
            started[request[1]] += 1
            if row.get("fresh_pair") is True:
                fresh[request[1]] += 1
                if request[1] in EQUITY_FAMILIES:
                    key = row["identity"]
                    if (key[0], key[1], key[4]) != request:
                        return None
                    served.append([key, row["trade_at"], row["book_at"], row["quote_at"], cycle["generation"]])
        reused = (_wire_count(cycle.get(_ASSET_REUSE_COUNTER, 0))
                  - _wire_count(before.get("wire_usage", {}).get(_ASSET_REUSE_COUNTER, 0)))
        calls = _wire_count(cycle["wire_attempts"]) - _wire_count(before["wire_attempts"])
        if (not served or digest(served) != digest(cycle["pairs"])
                or dict(selected) != scan["selected"] or dict(started) != scan["reads_started"]
                or dict(fresh) != scan["fresh_pairs"] or (deferred == 0) is not cycle["complete"]
                or reused < 0 or calls < 3 * len(served) - min(reused, len(served))):
            return None
        return {"release": release, "deferred": deferred, "started": sum(started.values()),
                "scan_digest": digest(scan)}
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, AttributeError):
        return None


def cycle_evidence(metrics, pairs, budget, *, complete, owner_before=None, scan=None):
    metrics = metrics or {}
    receipt = {"schema": SCHEMA, "complete": complete,
               "provider": metrics.get("provider"), "authenticated": metrics.get("authenticated") is True,
               "subscribed": metrics.get("trade_stream_state") == "SUBSCRIBED",
               "generation": metrics.get("session_generation"), "wire_attempts": metrics.get("wire_attempts"),
               "rate_limited_attempts": metrics.get("rate_limited_attempts"),
               "pairs": pairs, "budget": budget}
    wire_usage = metrics.get("wire_usage")
    if isinstance(wire_usage, dict) and _ASSET_REUSE_COUNTER in wire_usage:
        receipt[_ASSET_REUSE_COUNTER] = wire_usage[_ASSET_REUSE_COUNTER]
    rate = _rate_receipt(metrics.get("wire_budget"))
    if rate is not None:
        receipt["rate_control"] = rate
    if owner_before and scan:
        proof = _dispatch_proof(owner_before, receipt, scan)
        if proof:
            receipt["funded_dispatch"] = {**proof, "binding": _dispatch_binding(receipt, proof)}
    return receipt


def _check_scan_binding(recorded, item):
    if "funded_dispatch" in item:
        proof = item["funded_dispatch"]
        scan, plan = recorded["paper_family_scan"], recorded["active_plan"]
        # Even deferred requests consumed an assignment in this funded batch.
        limit = _wire_count(plan["iol_dispatch_limit"])
        if (proof["scan_digest"] != digest(scan) or item["budget"] != plan["iol_rest_budget"]
                or not len(scan["outcomes"]) <= limit <= _wire_count(item["budget"]["scanner_batch_limit"])):
            raise ValueError("IOL_CAPACITY_CYCLE_UNVERIFIED")


def _scanner_follows(scan, previous_start, linked):
    # A missing SQLite row leaves no id gap and fast cycles may still fit
    # the cadence. The actual predecessor is bound to the family scan digest.
    return (previous_start is None
            or not linked and "previous_scanner_started_at" not in scan
            or scan.get("previous_scanner_started_at") == previous_start)


def read_cycles(connection, *, through=None, release=None):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='universe_cycle_metrics'").fetchone():
        return []
    cutoff = stamp(through).isoformat() if through is not None else None
    rows = connection.execute("""SELECT started_at,finished_at,detail
        FROM universe_cycle_metrics WHERE (? IS NULL OR julianday(finished_at) <= julianday(?))
        ORDER BY id DESC LIMIT ?""", (cutoff, cutoff, _CYCLE_COUNT)).fetchall()
    cycles = []
    linked = False
    for started, finished, detail in reversed(rows):
        try:
            recorded = json.loads(detail[detail.index("{"):])
            item = recorded.get("iol_capacity_cycle", {})
            _check_scan_binding(recorded, item)
            # Release #245 recorded the full rate transition in the same SQLite
            # row as its compact end-of-cycle owner receipt.
            rate = _rate_receipt(recorded.get("iol_wire_budget"))
            compact = item.get("rate_control")
            if (any(isinstance(r, dict) and "transport_recovery" in r for r in (rate, compact))
                    and digest(compact) != digest(rate)):
                raise ValueError("IOL_CAPACITY_RATE_CONTROL_UNVERIFIED")
            if rate is not None and "rate_control" in item:
                if (not isinstance(compact, dict) or not all(key in compact for key in _RATE_FIELDS)
                        or any(rate.get(key) != value for key, value in compact.items())):
                    raise ValueError("IOL_CAPACITY_RATE_CONTROL_UNVERIFIED")
                item = {**item, "rate_control": rate}
            scan = recorded.get("paper_family_scan", {})
            if release is not None and (
                    [scan.get("source_sha"), scan.get("source_tree")] != release
                    or ("funded_dispatch" in item and item["funded_dispatch"].get("release") != release)):
                raise ValueError("IOL_CAPACITY_RELEASE_MISMATCH")
            if cycles and not _scanner_follows(scan, cycles[-1].get("started_at"), linked):
                cycles.clear()  # Warm up again after a restart or deferred receipt.
            linked = linked or "previous_scanner_started_at" in scan
            cycles.append({**item, "started_at": started, "finished_at": finished})
        except (ValueError, TypeError, AttributeError, KeyError):
            cycles.append({})
    return cycles


def measured_dispatch(rows, *, engine, source_sha, source_tree, now):
    """Three consecutive local receipts for display only. No authority to size a batch."""
    from rc6_iol_intraday import SOURCE as STREAM_SOURCE
    missing = {"state": "NO_VERIFICADO", "entry_authority": False}
    if engine not in ("SCANNER", "SCALPING") or len(rows) != _CYCLE_COUNT:
        return missing
    try:
        if not all(fullmatch("[0-9a-f]{40}", s) for s in (source_sha, source_tree)):
            return missing
        previous = generation = previous_start = None
        linked = False
        records = []
        for start, end, raw in rows:
            raw_start = start
            start, end = stamp(start), stamp(end)
            if (not start <= end <= now or (now - end).total_seconds() > (_CYCLE_COUNT + 1)*CADENCE_SECONDS
                    or (previous is not None and (previous > start or (start-previous).total_seconds() > CADENCE_SECONDS))
                    or not byma_paper_spot_open(start) or not byma_paper_spot_open(end)):
                return missing
            previous = end
            payload = json.loads(raw[raw.index("{"):])
            families = {}
            limits = {}
            if engine == "SCANNER":
                scan = payload["paper_family_scan"]
                if not _scanner_follows(scan, previous_start, linked):
                    return missing
                previous_start = raw_start
                linked = linked or "previous_scanner_started_at" in scan
                capacity = payload["iol_capacity_cycle"]
                owner = _cycle_owner(capacity)
                if (scan["complete"] is not capacity["complete"]
                        or capacity["authenticated"] is not True or capacity["subscribed"] is not True):
                    return missing
                _check_scan_binding(payload, capacity)
                _, deferred = _window_service([capacity])
                if deferred:
                    limits["deferred_before_rest"] = deferred
                budget = _wire_count(capacity["budget"]["scanner_batch_limit"])
                outcomes = scan["outcomes"]
                plan = payload.get("active_plan", {})
                if "iol_dispatch_limit" in plan:
                    # The funded ceiling is not necessarily available during a
                    # rolling minute. Only report a reconciled per-cycle limit.
                    wire = _configuration(capacity)["budget"]
                    dispatch_limit = _wire_count(plan["iol_dispatch_limit"])
                    if not (plan["iol_rest_budget"] == wire and len(outcomes) <= dispatch_limit <= budget):
                        return missing
                    limits.update(dispatch_limit=dispatch_limit,
                                  planned_exit_calls=_wire_count(wire["planned_exit_calls"]),
                                  planned_auth_calls=_wire_count(wire.get("planned_auth_calls", 1)),
                                  planned_collector_calls=_wire_count(wire.get("planned_collector_calls", 0)))
                if len({tuple(item["request"]) for item in outcomes}) != len(outcomes):
                    return missing
                dispatch = capacity.get("equity_dispatch") or {}
                for item in outcomes:
                    count = families.setdefault(item["request"][1], Counter())
                    count["selected"] += 1
                    count["started"] += int(item["read_started"] is True)
                    count["fresh"] += int(item.get("fresh_pair") is True)
                    count["promoted"] += int(item.get("equity_priority") is True)
                    count["evaluated"] += int(item["scanner_turn"] == "ENTRY_EVALUATION")
                    count["deferred"] += int(item["scanner_turn"] in ("NOT_DISPATCHED", "DEFERRED"))
                if sum(c["promoted"] for c in families.values()) != _wire_count(dispatch.get("promoted_slots", 0)):
                    return missing
                for family, counts in families.items():
                    if (not counts["evaluated"] <= counts["fresh"] <= counts["started"] <= counts["selected"]
                            or counts["selected"] != _wire_count(scan["selected"][family])
                            or counts["started"] != _wire_count(scan["reads_started"].get(family, 0))
                            or counts["fresh"] != _wire_count(scan["fresh_pairs"].get(family, 0))):
                        return missing
            else:
                scan = payload
                owner = scan["scan_generation"]
                if (scan["incomplete"] is not False or scan["source"] != STREAM_SOURCE or
                        scan["cycle_trigger"] != "FULL_SELECTION" or stamp(scan["attempted_at"]) != start):
                    return missing
                budget = _wire_count(scan["batch_limit"])
                checked = set()
                evaluated = set()
                for item in scan["variant_results"]:
                    key = tuple(item["identity"])
                    if len(key) != 5 or key in checked or key[1] not in EQUITY_FAMILIES:
                        return missing
                    checked.add(key)
                    count = families.setdefault(key[1], Counter())
                    deferred = item["result"].endswith("_DEFERRED")
                    count["selected"] += 1
                    count["started"] += int(not deferred)
                    count["deferred"] += int(deferred)
                    if item["result"] == "EVALUATED":
                        count["evaluated"] += 1
                        evaluated.add(key)
                if (evaluated != set(map(tuple, scan["evaluated"])) or len(evaluated) != _wire_count(scan["evaluated_count"])
                        or sum(c["started"] for c in families.values()) != _wire_count(scan["dispatched_count"])
                        or sum(c["deferred"] for c in families.values()) != _wire_count(scan["deferred_count"])):
                    return missing
            if (not fullmatch("[0-9a-f]{64}", owner) or (generation and generation != owner)
                    or (scan["source_sha"], scan["source_tree"]) != (source_sha, source_tree)):
                return missing
            generation = owner
            used = sum(c["started"] for c in families.values())
            if used > budget:
                return missing
            records.append(dict(finished_at=end.isoformat(), limit=budget, started=used, families=families, **limits))
        return {"state": "OBSERVED", "cycles": records, "entry_authority": False}
    except (TypeError, ValueError, OverflowError, AttributeError, KeyError, IndexError, RecursionError):
        return missing


def _wire_count(value):
    if type(value) is not int or value < 0:
        raise ValueError("IOL_CAPACITY_WIRE_COUNTER_INVALID")
    return value


def _cycle_owner(cycle):
    generation = cycle["generation"]
    if (cycle["schema"] != SCHEMA or cycle["provider"] != "IOL_REST"
            or not isinstance(generation, str) or not fullmatch(r"[0-9a-f]{64}", generation)):
        raise ValueError("IOL_CAPACITY_GATEWAY_UNVERIFIED")
    return generation


def _configuration(cycle):
    generation = _cycle_owner(cycle)
    budget = cycle["budget"]
    calls = _wire_count(budget["calls_per_minute"])
    limit = _wire_count(budget["scanner_batch_limit"])
    cost = _wire_count(budget["scanner_calls_per_instrument"])
    batch_count = _wire_count(budget["batches_per_minute"])
    exit_calls = _wire_count(budget["planned_exit_calls"])
    auth_calls = _wire_count(budget.get("planned_auth_calls", 1))
    collector_calls = _wire_count(budget.get("planned_collector_calls", 0))
    if not (cost == 3 and batch_count > 0 and exit_calls > 0 and auth_calls > 0 and calls > 0):
        raise ValueError("IOL_CAPACITY_BUDGET_UNVERIFIED")
    if not limit:
        raise ValueError("IOL_CAPACITY_NO_SCANNER_SLOT")
    if limit * cost * batch_count + exit_calls + auth_calls + collector_calls > calls:
        raise ValueError("IOL_CAPACITY_BUDGET_UNVERIFIED")
    if "exit_scope_sha256" in budget or "uncached_exit_calls" in budget:
        if (not isinstance(budget.get("exit_scope_sha256"), str)
                or not fullmatch(r"[0-9a-f]{64}", budget["exit_scope_sha256"])
                or _wire_count(budget["uncached_exit_calls"]) < exit_calls):
            raise ValueError("IOL_CAPACITY_BUDGET_UNVERIFIED")
    rate = cycle.get("rate_control")
    effective = calls
    if rate is not None:
        effective = _wire_count(rate["capacity_per_minute"])
        seed = _wire_count(rate["initial_calls_per_minute"])
        revisions = _wire_count(rate["rate_changes_total"])
        cooldown = rate.get("cooldown_seconds")
        if not effective or not seed or (type(cooldown) not in (float, int)
                or not math.isfinite(cooldown) or cooldown != 0):
            raise ValueError("IOL_CAPACITY_RATE_CONTROL_UNVERIFIED")
        if "transport_recovery" in rate:
            valid = (rate["rate_mode"] == "AUTO" and rate.get("rate_reason") == "TRANSPORT_OR_SERVER_ERROR"
                     and revisions > 0 and effective == calls and "exit_scope_sha256" in budget
                     and _proven_stable_recovery(cycle, rate))
        elif rate["rate_mode"] == "FIXED":
            valid = effective == calls == seed and not revisions and rate["rate_reason"] == "FIXED_CONFIGURATION"
        elif rate["rate_mode"] == "AUTO":
            reason = rate.get("rate_reason")
            valid = ((revisions == 0 and effective == seed and reason == "INITIAL_PROFILE") or
                     (revisions > 0 and reason in _GROWTH_REASONS | {"MEASURED_SERVICE_LATENCY"}))
            if effective != calls:
                # A completed batch can straddle one proven owner adjustment.
                valid = valid and "exit_scope_sha256" in budget and (
                    _proven_service_reduction(rate, calls) if effective < calls else _proven_increase(rate, calls))
        else:
            valid = False
        if not valid:
            raise ValueError("IOL_CAPACITY_RATE_CONTROL_UNVERIFIED")
    remaining = max(0, effective - exit_calls - auth_calls - collector_calls)
    funded_limit = min(limit, remaining // (cost * batch_count))
    return {"schema": SCHEMA, "generation": generation, "budget": budget,
            "rate_control": rate, "funded_batch_limit": funded_limit}


def _proven_stable_recovery(cycle, rate):
    """An unchanged AUTO rate needs its own clean proof after a transport backoff."""
    proof, window = rate["transport_recovery"], rate.get("last_rate_window")
    if (not isinstance(proof, dict) or set(proof) != {
            "failed_attempt", "first_attempt", "through_attempt", "observed_attempt", "clean_ms", "rate_changes_total"}
            or not isinstance(window, dict) or any(type(v) is not int for v in proof.values())):
        return False
    first, end = proof["first_attempt"], proof["through_attempt"]
    calls = rate["capacity_per_minute"]
    mean = window.get("mean_service_ms")
    demand = _wire_count(window["unfunded_ws_read_demand"])
    return (0 < proof["failed_attempt"] < first < end <= proof["observed_attempt"] == _wire_count(cycle["wire_attempts"])
            and _wire_count(cycle["rate_limited_attempts"]) == 0
            and 60000 <= proof["clean_ms"] < (end - first) * 60000
            and proof["rate_changes_total"] == rate["rate_changes_total"]
            and _wire_count(window["before_per_minute"]) == _wire_count(window["after_per_minute"]) == calls
            and 2 <= _wire_count(window["successful_reads"]) <= end - first + 1
            and _wire_count(window["paced_successful_reads"]) <= window["successful_reads"]
            and type(mean) in (float, int) and math.isfinite(mean) and mean >= .001
            and math.floor(60000 / (mean - .0005)) >= calls
            and (not (window["paced_successful_reads"] or demand)
                 or math.floor(60000 / (mean + .0005)) <= calls))


def _proven_increase(rate, before):
    window = rate.get("last_rate_window")
    after = rate["capacity_per_minute"]
    if rate.get("rate_reason") not in _GROWTH_REASONS or not isinstance(window, dict) or after <= before:
        return False
    success = _wire_count(window["successful_reads"])
    paced = _wire_count(window["paced_successful_reads"])
    unfunded = _wire_count(window.get("unfunded_ws_read_demand", 0))
    expected_reason = "PENDING_WS_CONFIRMATIONS" if unfunded > paced else "PACED_DEMAND_AND_SUCCESSFUL_SERVICE"
    return (rate["rate_reason"] == expected_reason and _wire_count(window["before_per_minute"]) == before
            and _wire_count(window["after_per_minute"]) == after
            and paced <= success and after - before <= max(paced, min(success, unfunded)))


def _follows(previous, current):
    rate = current["rate_control"]
    if not rate or rate["rate_mode"] != "AUTO":
        return True
    prior = previous["rate_control"]
    if not prior:
        return False
    before = prior["capacity_per_minute"]
    after = rate["capacity_per_minute"]
    revision = rate["rate_changes_total"] - prior["rate_changes_total"]
    if after < before:
        return revision == 1 and _proven_service_reduction(rate, before)
    if current["budget"]["calls_per_minute"] < before:
        return False
    if after == before:
        if "transport_recovery" in rate:
            proof, earlier = rate["transport_recovery"], prior.get("transport_recovery", {})
            if any(proof[k] != earlier.get(k) for k in ("failed_attempt", "first_attempt")):
                return False
            if proof["through_attempt"] == earlier["through_attempt"]:
                if proof["clean_ms"] != earlier["clean_ms"] or rate["last_rate_window"] != prior["last_rate_window"]:
                    return False
            elif (proof["through_attempt"] - earlier["through_attempt"] < rate["last_rate_window"]["successful_reads"]
                  or proof["clean_ms"] - earlier["clean_ms"] < 60000):
                return False
        return revision == 0 and rate["rate_reason"] == prior["rate_reason"]
    return revision == 1 and _proven_increase(rate, before)


def _proven_service_reduction(rate, before):
    window = rate.get("last_rate_window")
    if rate.get("rate_reason") != "MEASURED_SERVICE_LATENCY" or not isinstance(window, dict):
        return False
    mean = window.get("mean_service_ms")
    if type(mean) not in (float, int) or not math.isfinite(mean) or mean < .001:
        return False
    after = rate["capacity_per_minute"]
    # The governor reports the mean rounded to three decimals in milliseconds.
    lower = max(1, math.floor(60000 / (mean + .0005)))
    upper = max(1, math.floor(60000 / (mean - .0005)))
    return (window.get("before_per_minute") == before and window.get("after_per_minute") == after
            and 0 < _wire_count(window["successful_reads"])
            and _wire_count(window["paced_successful_reads"]) <= window["successful_reads"]
            and lower <= after <= upper)


def _policy_basis(config):
    budget = config["budget"]
    rate = config["rate_control"]
    policy = {"schema": config["schema"], "generation": config["generation"], "budget": budget}
    if rate:
        policy["rate_authority"] = (rate["rate_mode"], rate["initial_calls_per_minute"])
    if "exit_scope_sha256" in budget:
        dynamic = {"planned_exit_calls", "scanner_batch_limit", "batches_per_minute"}
        if rate and rate["rate_mode"] == "AUTO":
            dynamic.add("calls_per_minute")
        policy["budget"] = {key: value for key, value in budget.items() if key not in dynamic}
    return policy


def _service_policy(config):
    """Comparable throughput only. The published plan retains its exact EXIT binding."""
    policy = _policy_basis(config)
    policy["budget"] = {k: v for k, v in policy["budget"].items()
                        if k not in {"exit_scope_sha256", "uncached_exit_calls"}}
    return policy


def _window_service(cycles):
    sources, deferred = [], 0
    for cycle in cycles:
        if "funded_dispatch" not in cycle:
            if cycle["complete"] is not True:
                raise ValueError("IOL_CAPACITY_CYCLE_UNVERIFIED")
            continue
        proof = dict(cycle["funded_dispatch"])
        if (proof.pop("binding") != _dispatch_binding(cycle, proof)
                or _wire_count(proof["started"]) < len(cycle["pairs"])
                or (_wire_count(proof["deferred"]) == 0) is not cycle["complete"]):
            raise ValueError("IOL_CAPACITY_CYCLE_UNVERIFIED")
        sources.append(proof["release"])
        deferred += proof["deferred"]
    if sources and any(release != sources[0] for release in sources):
        raise ValueError("IOL_CAPACITY_CYCLE_UNVERIFIED")
    return len(sources) == len(cycles), deferred


def _pair_clocks(cycle, generation, start, end):
    pairs = {}
    for identity, trade, book, received, owner in cycle["pairs"]:
        key = tuple(identity)
        trade, book, received = stamp(trade), stamp(book), stamp(received)
        if (len(key) != 5 or key[1] not in EQUITY_FAMILIES or key[2] != "BYMA" or key in pairs or owner != generation
                or not all(isinstance(part, str) and part for part in key)
                or not start <= received <= end
                or any(not 0 <= (received-clock).total_seconds() <= FRESH_SECONDS for clock in (trade, book))):
            raise ValueError("IOL_CAPACITY_PAIR_UNVERIFIED")
        pairs[key] = (trade, book, received)
    return pairs


def _observed_cycles(cycles, now):
    """Describe the sampled physical cut even when it cannot authorize OPEN."""
    observation = {}
    try:
        latest = cycles[-1]
        generation = _cycle_owner(latest)
        start, end = stamp(latest["started_at"]), stamp(latest["finished_at"])
        if not start <= end <= now:
            return observation
        observation["observed_at"] = end.isoformat()
        budget = latest.get("budget")
        if isinstance(budget, dict):
            for key in ("calls_per_minute", "scanner_batch_limit", "planned_exit_calls", "planned_collector_calls"):
                value = budget.get(key)
                if type(value) is int and value >= 0:
                    observation[key] = value
        control = latest.get("rate_control")
        if isinstance(control, dict) and control.get("rate_mode") in ("AUTO", "FIXED"):
            observation["rate_mode"] = control["rate_mode"]
            reason = control.get("rate_reason")
            if isinstance(reason, str) and fullmatch(r"[A-Z][A-Z0-9_]{1,63}", reason):
                observation["rate_reason"] = reason
            for key in ("capacity_per_minute", "initial_calls_per_minute", "rate_changes_total"):
                value = control.get(key)
                if type(value) is int and value >= 0:
                    observation[key] = value
        if latest.get("authenticated") is True and latest.get("subscribed") is True:
            observation["latest_pair_count"] = len(_pair_clocks(latest, generation, start, end))
        if isinstance(latest.get("equity_dispatch"), dict):
            observation["equity_dispatch"] = latest["equity_dispatch"]
        sampled_events = latest.get("sampled_ws_events")
        if isinstance(sampled_events, dict):
            counters = ("scope_cycle", "new_events", "new_when_no_slot", "confirmed", "expired_without_pair",
                        "mature_expired_without_pair", "pending", "untracked_on_reset", "overflow_samples")
            observation["sampled_ws_events"] = {key: sampled_events[key] for key in counters
                if type(sampled_events.get(key)) is int and sampled_events[key] >= 0}
            status = sampled_events.get("status")
            if isinstance(status, str) and len(status) <= 48:
                observation["sampled_ws_events"]["status"] = status
            scope_at = sampled_events.get("scope_started_at")
            if isinstance(scope_at, str) and len(scope_at) <= 48:
                try:
                    scope_started = stamp(scope_at)
                except (TypeError, ValueError, OverflowError):
                    scope_started = None
                if scope_started is not None and scope_started <= end:
                    observation["sampled_ws_events"]["scope_started_at"] = scope_at
                    totals = sampled_events.get("scope_totals")
                    if isinstance(totals, dict):
                        observation["sampled_ws_events"]["scope_totals"] = {key: totals[key] for key in (
                            "new_events", "new_when_no_slot", "confirmed", "expired_without_pair",
                            "mature_expired_without_pair", "overflow_samples")
                            if type(totals.get(key)) is int and totals[key] >= 0}
        sampled = [c for c in cycles if _cycle_owner(c) == generation
                   and stamp(c["started_at"]) <= stamp(c["finished_at"]) <= end]
        observation["completed_cycles"] = sum(c.get("complete") is True and c.get("authenticated") is True
                                              and c.get("subscribed") is True for c in sampled)
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        pass
    return observation


def safe_iol_capacity(cycles, *, as_of):
    """Measure the lowest served distinct-pair throughput across three funded cycles."""
    now = stamp(as_of)
    result = {"status": "NO_VERIFICADO", "reason_codes": [], "safe_limit": 0,
              "slots_by_endpoint": {}, "shared_global_slots": 0, "mode": "SHADOW",
              "source": "IOL_REST", "configuration_fingerprint": digest({"schema": SCHEMA}),
              "production_limit_modified": False, "real_orders_sent": 0, "real_routes": "NOT_CALLED"}
    observation = _observed_cycles(cycles, now)
    if observation:
        result["observation"] = observation
    try:
        if not byma_paper_spot_open(now):
            raise ValueError("IOL_CAPACITY_SESSION_NOT_OPEN")
        if len(cycles) != _CYCLE_COUNT:
            raise ValueError("IOL_CAPACITY_WARMING")
        config = _configuration(cycles[-1])
        generation = config["generation"]
        # Compare only *served* throughput across verified EXIT changes.
        # Neither a cached EXIT lease nor an opening grant crosses portfolios.
        bound, deferred = _window_service(cycles)
        basis = _service_policy if bound else _policy_basis
        policy = basis(config)
        changes = 0
        previous_start, previous_end, previous_wire, previous_reuses = None, None, None, None
        no_rate_limits = _wire_count(cycles[0]["rate_limited_attempts"])
        sustained = None
        last_pair = {}
        distinct_counts = []
        cycle_keys = []
        previous_config = None
        common_limit = config["funded_batch_limit"]
        max_gap = 0
        for cycle in cycles:
            current = _configuration(cycle)
            if (basis(current) != policy or (previous_config is not None and not _follows(previous_config, current))
                    or cycle["authenticated"] is not True or cycle["subscribed"] is not True):
                raise ValueError("IOL_CAPACITY_CYCLE_UNVERIFIED")
            if previous_config and bound:
                changes += current["budget"]["exit_scope_sha256"] != previous_config["budget"]["exit_scope_sha256"]
            previous_config = current
            common_limit = min(common_limit, current["funded_batch_limit"])
            start, end = stamp(cycle["started_at"]), stamp(cycle["finished_at"])
            if (not start <= end <= now or not byma_paper_spot_open(start)
                    or not byma_paper_spot_open(end) or (end-start).total_seconds() > CADENCE_SECONDS
                    or not 0 <= (now-start).total_seconds() <= (_CYCLE_COUNT + 1) * CADENCE_SECONDS):
                raise ValueError("IOL_CAPACITY_STALE_OR_FUTURE")
            wire = _wire_count(cycle["wire_attempts"])
            reuses = _wire_count(cycle[_ASSET_REUSE_COUNTER]) if _ASSET_REUSE_COUNTER in cycle else None
            rate_limits = _wire_count(cycle["rate_limited_attempts"])
            if rate_limits < no_rate_limits:
                raise ValueError("IOL_CAPACITY_WIRE_COUNTER_INVALID")
            if rate_limits > no_rate_limits:
                raise ValueError("IOL_CAPACITY_RATE_LIMITED")
            pairs = _pair_clocks(cycle, generation, start, end)
            if len(pairs) > current["budget"]["scanner_batch_limit"]:
                raise ValueError("IOL_CAPACITY_BUDGET_UNVERIFIED")
            if previous_start is not None:
                step = (start - previous_start).total_seconds()
                if not previous_end <= start or not 0 < step <= CADENCE_SECONDS:
                    raise ValueError("IOL_CAPACITY_CADENCE_UNVERIFIED")
                confirmed_reuses = reuses - previous_reuses if reuses is not None and previous_reuses is not None else 0
                reusable_assets = sum(key[1] in EQUITY_FAMILIES for key in pairs)
                required_wire = 3 * len(pairs) - min(reusable_assets, confirmed_reuses)
                if confirmed_reuses < 0 or wire - previous_wire < required_wire:
                    raise ValueError("IOL_CAPACITY_WIRE_COUNTER_INVALID")
                max_gap = max(max_gap, step)
            # Measure the serviced scanner even when it rotates instruments.
            # Refreshing a book on the same trade never counts as a new pair.
            distinct = {key: row for key, row in pairs.items() if key not in last_pair or (
                row[0] > last_pair[key][0] and row[1] >= last_pair[key][1] and row[2] > last_pair[key][2])}
            distinct_counts.append(len(distinct))
            cycle_keys.append(set(distinct))
            sustained = distinct if sustained is None else {
                key: row for key, row in distinct.items() if key in sustained
                and (row[2] - sustained[key][2]).total_seconds() <= CADENCE_SECONDS}
            last_pair.update(distinct)
            previous_start, previous_end, previous_wire = start, end, wire
            previous_reuses = reuses
        expires = previous_end + timedelta(seconds=CADENCE_SECONDS)
        if now >= expires:
            raise ValueError("IOL_CAPACITY_STALE_OR_FUTURE")
        fresh = sorted(key for key, clocks in last_pair.items()
                       if all(0 <= (now - clock).total_seconds() <= FRESH_SECONDS for clock in clocks))
        verified_pairs = min(distinct_counts)
        if changes:
            # Size against the largest cold EXIT demand even in the slowest
            # of the three windows. Dispatch still rechecks the latest scope.
            cold = max(c["budget"]["uncached_exit_calls"] for c in cycles)
            for cycle in cycles:
                b = cycle["budget"]
                rate = cycle.get("rate_control") or {}
                calls = min(b["calls_per_minute"], rate.get("capacity_per_minute", b["calls_per_minute"]))
                room = calls - cold - b.get("planned_auth_calls", 1) - b.get("planned_collector_calls", 0)
                common_limit = min(common_limit, max(0, room) // (3 * b["batches_per_minute"]))
            observation.update(exit_scope_changes=changes, protected_uncached_exit_calls=cold)
        if deferred:
            observation.update(serviced_cycles=len(cycles), deferred_before_rest=deferred)
        observation.update(funded_batch_limit=common_limit, sustained_pair_count=len(sustained),
                           distinct_pairs_per_cycle=distinct_counts, fresh_measured_identities=len(fresh))
        if common_limit == 0:
            raise ValueError("IOL_CAPACITY_NO_SCANNER_SLOT")
        measured = min(verified_pairs, len(fresh))
        safe = min(common_limit, math.floor(measured * 0.75))
        # Rounding a single serviced turn down on every cycle loses the
        # entire lane. Only fund that turn if the currently fresh cohort
        # alone covers one distinct identity per cycle *after* reserving 25%.
        # A zero cycle, repeated identity or lone spike cannot fund the lane.
        if measured == 1 and math.floor(len(fresh) * 0.75) >= len(cycles):
            # For three cycles a distinct representative exists iff no
            # two windows depend on the same singleton (the union is >=4).
            serviced = [keys.intersection(fresh) for keys in cycle_keys]
            singletons = [next(iter(keys)) for keys in serviced if len(keys) == 1]
        else:
            serviced, singletons = [], []
        if serviced and all(serviced) and len(set(singletons)) == len(singletons):
            safe = 1
            observation.update(reserve_basis="FRESH_COHORT", cohort_turns=len(cycles),
                               cohort_reserved=len(fresh) - len(cycles))
        observation.update(minimum_useful_batch=measured, safety_fraction=0.75,
                           safety_reserved=measured - safe)
        if safe < 1:
            raise ValueError("IOL_CAPACITY_INSUFFICIENT_DISTINCT_PAIRS")
        result.update(status="SHADOW_RECOMMENDATION", safe_limit=safe,
                      slots_by_endpoint={name: safe for name in ("current", "book", "intraday")},
                      shared_global_slots=safe, configuration_fingerprint=digest(_policy_basis(config)),
                      evidence_digest=digest(cycles), generated_at=previous_end.isoformat(),
                      expires_at=expires.isoformat(), completed_cycles=observation["completed_cycles"],
                      max_cycle_gap_seconds=max_gap, measured_identities=fresh,
                      measured_clocks={digest(key): [clock.isoformat() for clock in last_pair[key]]
                                       for key in fresh})
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        code = str(error)
        result["reason_codes"] = [code if fullmatch(r"IOL_CAPACITY_[A-Z_]+", code)
                                  else "IOL_CAPACITY_EVIDENCE_INVALID"]
    return result


def paper_capacity(cycles, metrics, budget, *, as_of):
    """Check that the measured slice still belongs to the live local owner."""
    capacity = safe_iol_capacity(cycles, as_of=as_of)
    if capacity["status"] != "SHADOW_RECOMMENDATION":
        return capacity
    latest = cycles[-1]
    owner_changed = "IOL_CAPACITY_OWNER_OR_BUDGET_CHANGED"

    def hold(reason):
        return {"status": "NO_VERIFICADO", "safe_limit": 0, "source": "IOL_REST",
                "observation": capacity.get("observation", {}), "reason_codes": [reason]}

    wire_usage = metrics.get("wire_usage") if isinstance(metrics, dict) else None
    live_reuses = wire_usage.get(_ASSET_REUSE_COUNTER) if isinstance(wire_usage, dict) else None
    if (not isinstance(metrics, dict) or metrics.get("provider") != "IOL_REST"
            or metrics.get("authenticated") is not True
            or metrics.get("trade_stream_state") != "SUBSCRIBED"
            or metrics.get("session_generation") != latest["generation"]
            or type(metrics.get("wire_attempts")) is not int
            or metrics["wire_attempts"] < latest["wire_attempts"]
            or type(metrics.get("rate_limited_attempts")) is not int
            or metrics["rate_limited_attempts"] < latest["rate_limited_attempts"]
            or (_ASSET_REUSE_COUNTER in latest and
                (type(live_reuses) is not int or live_reuses < latest[_ASSET_REUSE_COUNTER]))):
        return hold(owner_changed)
    if metrics["rate_limited_attempts"] > latest["rate_limited_attempts"]:
        return hold("IOL_CAPACITY_RATE_LIMITED")
    try:
        measured = _configuration(latest)
        live_rate = _rate_receipt(metrics.get("wire_budget"))
        live = _configuration({**latest, "budget": budget, "rate_control": live_rate,
                               "wire_attempts": metrics["wire_attempts"]})
        if _policy_basis(live) != _policy_basis(measured) or not _follows(measured, live):
            return hold(owner_changed)
        funded = live["funded_batch_limit"]
        if live_rate:
            wire = metrics["wire_budget"]
            outside_exit = _wire_count(wire["available_non_exit"])
            room = _wire_count(wire["available_scanner"] if budget.get("planned_collector_calls", 0)
                               else wire.get("available_scanner", outside_exit))
            if not room <= outside_exit <= live_rate["capacity_per_minute"]:
                return hold(owner_changed)
            funded = min(funded, room // budget["scanner_calls_per_instrument"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return hold(owner_changed)
    if not funded:
        return hold("IOL_CAPACITY_NO_SCANNER_SLOT")
    return {**_limit_capacity(capacity, min(funded, capacity["safe_limit"])),
            "status": CAPACITY_STATUS, "mode": "PRODUCTION_PAPER"}


def _limit_capacity(capacity, limit):
    if limit == capacity["safe_limit"]:
        return capacity
    return {**capacity, "safe_limit": limit, "shared_global_slots": limit,
            "slots_by_endpoint": dict.fromkeys(capacity["slots_by_endpoint"], limit),
            "recommended_limit": capacity["safe_limit"]}


def _owner_budget(cycle, metrics):
    """Read-only consumers use the scanner cadence and the current EXIT reserve."""
    budget = dict(cycle["budget"])
    wire, exits = metrics["wire_budget"], metrics["exit_wire_plan"]
    if (exits["scope_sha256"] != budget["exit_scope_sha256"]
            or exits["uncached_calls"] != budget["uncached_exit_calls"]):
        raise ValueError("IOL_CAPACITY_OWNER_OR_BUDGET_CHANGED")
    calls = _wire_count(wire["capacity_per_minute"])
    auth = _wire_count(wire["reserved_auth"])
    exit_calls = _wire_count(exits["protected_calls"])
    collector = _wire_count(wire.get("collector_slots_per_minute", 0))
    batch_cost = budget["scanner_calls_per_instrument"] * budget["batches_per_minute"]
    limit = max(0, (calls - exit_calls - auth - collector) // batch_cost)
    budget.update(calls_per_minute=calls, planned_exit_calls=exit_calls,
                  scanner_batch_limit=min(budget["scanner_batch_limit"], limit))
    for field, value, default in (("planned_auth_calls", auth, 1), ("planned_collector_calls", collector, 0)):
        if value == default:
            budget.pop(field, None)
        else:
            budget[field] = value
    return budget


def read_paper_selection(store, metrics, *, as_of, budget=None):
    """Recheck the published plan and actual funded capacity at dispatch."""
    from rc6_workspace_identity_contract import artifact_root_for_path, checked_path
    from rc6_paper_selection_reader import (DIRECTORY, STATE, paper_selection_source_identity,
                                             read_paper_operational_selection)

    def hold(reason):
        return {"status": "NO_VERIFICADO", "safe_limit": 0, "source": "IOL_REST", "reason_codes": [reason]}, {}

    if (not isinstance(metrics, dict) or metrics.get("provider") != "IOL_REST"
            or metrics.get("authenticated") is not True or metrics.get("trade_stream_state") != "SUBSCRIBED"):
        return hold("IOL_CAPACITY_GATEWAY_UNVERIFIED")
    at = stamp(as_of)
    try:
        release = [os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")]
        if not all(fullmatch("[0-9a-f]{40}", coordinate) for coordinate in release):
            return hold("PAPER_SELECTION_RELEASE_MISMATCH")
        path = checked_path(store.path)
        before = path.stat()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.05)) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            source_identity = paper_selection_source_identity(path, connection)
            cycles = read_cycles(connection, through=at, release=release)
            if not cycles:
                return hold("IOL_CAPACITY_WARMING")
            live_budget = budget if budget is not None else _owner_budget(cycles[-1], metrics)
            current = paper_capacity(cycles, metrics, live_budget, as_of=at)
            if current["status"] != CAPACITY_STATUS:
                return current, {}
            published = read_paper_operational_selection(artifact_root_for_path(path) / DIRECTORY, as_of=at,
                                                         expected_source_identity=source_identity)
            if published["state"] != STATE:
                return hold(published["reason"])
            report = published["report"]
            plan_at = stamp(report["as_of"])
            plan_cycles = cycles if stamp(cycles[-1]["finished_at"]) <= plan_at else read_cycles(connection, through=plan_at, release=release)
            after = path.stat()
            if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                return hold("PAPER_SELECTION_DATASET_REPLACED")
        planned = safe_iol_capacity(plan_cycles, as_of=plan_at)
        if planned["status"] != "SHADOW_RECOMMENDATION":
            return planned, {}
        if at >= stamp(planned["expires_at"]):
            return hold("IOL_CAPACITY_STALE_OR_FUTURE")
        if planned["configuration_fingerprint"] != current["configuration_fingerprint"]:
            return hold("IOL_CAPACITY_OWNER_OR_BUDGET_CHANGED")
        current_ids = set(current["measured_identities"])
        identities = [key for key in planned["measured_identities"] if key in current_ids]
        effective = min(planned["safe_limit"], current["safe_limit"], len(identities))
        if not effective:
            return hold("IOL_CAPACITY_INSUFFICIENT_DISTINCT_PAIRS")
        return {**_limit_capacity(planned, effective),
                "status": CAPACITY_STATUS, "mode": "PRODUCTION_PAPER", "measured_identities": identities, "live_evidence_digest": current["evidence_digest"]}, report
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return hold("IOL_PAPER_SELECTION_UNVERIFIED")


def _verified_paper_engine(report, capacity, name, at):
    engine = report["engines"][name]
    evidence = engine["capacity"]
    plan_at = stamp(report["as_of"])
    if (not report_authority(report) or report.get("status") != "PAPER_SELECTION_OBSERVED"
            or capacity.get("status") != CAPACITY_STATUS or capacity.get("mode") != "PRODUCTION_PAPER"
            or report.get("phase") != "OPEN" or type(report.get("real_orders_sent")) is not int
            or report["real_orders_sent"] != 0 or report.get("real_routes") != "NOT_CALLED"
            or not 0 <= (at - plan_at).total_seconds() <= CADENCE_SECONDS
            or not stamp(capacity["generated_at"]) <= plan_at <= at < stamp(capacity["expires_at"])
            or engine.get("phase") != "OPEN"
            or evidence.get("status") != CAPACITY_STATUS or evidence.get("mode") != "PRODUCTION_PAPER"
            or not fullmatch(r"[0-9a-f]{64}", engine.get("preopen_digest") or "")
            or evidence.get("safe_limit") != capacity.get("recommended_limit", capacity["safe_limit"])
            or any(evidence.get(field) != capacity[field] for field in
                   ("evidence_digest", "configuration_fingerprint", "expires_at"))):
        raise ValueError("IOL_PAPER_CAPACITY_MISMATCH")
    return engine


def _engine_keys(engine):
    """Validate full identity uniqueness before a row can influence ranking."""
    def key(value):
        if (not isinstance(value, (list, tuple)) or len(value) != 5
                or any(type(part) is not str or not part for part in value)):
            raise ValueError("IOL_PAPER_INVALID_KEY")
        return tuple(value)
    telemetry = {}
    for row in engine["telemetry"]:
        identity = key(row["identity"])
        if identity in telemetry:
            raise ValueError("IOL_PAPER_DUPLICATE_TELEMETRY")
        telemetry[identity] = row
    selected = [key(value) for value in engine["selected"]]
    opened = [key(value) for value in engine.get("opened_priority", ())]
    if len(set(selected)) != len(selected) or len(set(opened)) != len(opened):
        raise ValueError("IOL_PAPER_DUPLICATE_KEY")
    if any(identity not in telemetry for identity in selected):
        raise ValueError("IOL_PAPER_TELEMETRY_MISSING")
    return selected, set(opened), telemetry


# Missing preopen evidence can justify collecting data. A measured adverse
# condition (e.g. low activity, excessive spread or stale quotes) cannot.
_MISSING_PREOPEN = frozenset({
    "INSUFFICIENT_ACTIVITY_EVIDENCE", "LIQUIDITY_UNITS_NO_VERIFICADO",
    "SPREAD_NO_VERIFICADO", "DEPTH_NO_VERIFICADO", "SOURCE_UNAVAILABLE",
    "INSUFFICIENT_USEFUL_OBSERVATIONS",
})


def valid_sampling_pair(proof, key, capacity, at):
    from .tradeability import DEFAULT_CONFIG
    from .common import number
    try:
        clocks = proof["clocks"]
        missing = proof["missing_preopen"]
        if proof.get("observation_only") is True:
            trades = list(map(stamp, proof["observed_trade_clocks"]))
            if (len(trades) < DEFAULT_CONFIG["min_observations"] or sorted(set(trades)) != trades
                    or trades[0] < at - timedelta(minutes=DEFAULT_CONFIG["anomaly_window_minutes"])
                    or trades[-1] != stamp(clocks[0])):
                return False
        return (isinstance(missing, list) and bool(missing) and set(missing) <= _MISSING_PREOPEN
                and number(proof["spread_bps"]) <= DEFAULT_CONFIG["max_spread_bps"]
                and len(clocks) == 3 and clocks == capacity["measured_clocks"][digest(key)]
                and all(0 <= (at - stamp(clock)).total_seconds() <= FRESH_SECONDS for clock in clocks))
    except (KeyError, TypeError, ValueError, OverflowError, IndexError, AttributeError):
        return False


def _sampling_eligible(row, capacity, at):
    pipeline = row["pipeline"]
    if (pipeline.get("STRATEGY_ELIGIBLE") is not True
            or row.get("entry_authority") is not False or row.get("exit_priority") is not False
            or row.get("capacity_rejection")):
        return False
    if (row.get("iol_sampling_pair") or {}).get("observation_only") is True:
        if row.get("state") != "WARM" or pipeline.get("TRADEABLE") is not False or pipeline.get("SIGNAL_READY"):
            return False
    if pipeline.get("TRADEABLE") is True:
        return True
    return (pipeline.get("TRADEABLE") is False and pipeline.get("CATALOG_READY") is True
            and pipeline.get("OBSERVABLE") is True and row.get("entry_authority") is False
            and row.get("exit_priority") is False and not row.get("capacity_rejection")
            and row.get("state") in {"WARM", "HOT"}
            and (row.get("rejection_reason") == [] or
                 (row["state"] == "WARM" and row.get("rejection_reason") == ["WARMUP_INCOMPLETE"]))
            and valid_sampling_pair(row.get("iol_sampling_pair"), row["identity"], capacity, at))


def _hot_signal_ready(row, at):
    return (row["state"] == "HOT" and row.get("signal_result") == "SAMPLES_READY"
            and row["pipeline"].get("SIGNAL_READY") is True
            and all(0 <= (at - stamp(row[clock])).total_seconds() <= FRESH_SECONDS
                    for clock in ("strategy_source_at", "book_at")))


def paper_scalping_priority(capacity, report, *, as_of, limit):
    """Choose observation keys from SCALPING; PAPER still evaluates every signal."""
    if capacity["status"] != CAPACITY_STATUS:
        return None, (capacity.get("reason_codes") or ["IOL_PAPER_SELECTION_UNVERIFIED"])[0]
    at = stamp(as_of)
    try:
        engine = _verified_paper_engine(report, capacity, "SCALPING", at)
        selected_keys, opened, telemetry = _engine_keys(engine)
        measured = set(map(tuple, capacity["measured_identities"]))
        selected = []
        for key in selected_keys:
            if key not in measured or key in opened or key[1] not in EQUITY_FAMILIES:
                continue
            row = telemetry[key]
            if _sampling_eligible(row, capacity, at) and _hot_signal_ready(row, at):
                selected.append(key)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        return None, "IOL_SCALPING_PAPER_SELECTION_UNVERIFIED"
    keys = tuple(selected[:min(limit, capacity["safe_limit"])])
    return keys, "IOL_SCALPING_PAPER_PRIORITY" if keys else "IOL_SCALPING_PAPER_NO_HOT_KEYS"


def prioritize_paper_equities(symbols, plan, identities, opened, capacity, report, *, as_of):
    """Prioritize exact observations in the funded batch while keeping opening grants."""
    from .iol_coverage import assign_signal_observations, fair_reads

    at = stamp(as_of)
    dispatch_limit = plan.get("iol_dispatch_limit", plan["iol_rest_budget"]["scanner_batch_limit"])
    decision = {"status": "BASELINE", "reason_codes": capacity["reason_codes"],
                "funded_dispatch_limit": dispatch_limit, "applied_limit": 0, "promoted_slots": 0}
    plan["iol_paper_selection"] = decision
    # Do not inherit previous informational priority or spare-turn grants.
    plan.pop("iol_paper_priorities", None)
    plan.pop("iol_equity_turns", None)
    plan.pop("iol_equity_exclusions", None)
    if capacity["status"] != CAPACITY_STATUS:
        return symbols, plan
    try:
        engine = _verified_paper_engine(report, capacity, "EQUITY_SPOT", at)
        selected_keys, opened_keys, telemetry = _engine_keys(engine)
        exact = {tuple(key): request for request, key in identities.items()}
        if len(exact) != len(identities):
            raise ValueError("IOL_PAPER_CURRENT_UNIVERSE_AMBIGUOUS")
        measured = set(map(tuple, capacity["measured_identities"]))
        cold = set(map(tuple, plan["cold"]))
        pinned = {request for request in symbols if request in opened}
        specialized = plan.get("iol_specialized_turn") or {}
        turns = (plan.get("iol_mature_turn"), specialized.get("planned"), specialized.get("then"),
                 plan.get("iol_equity_fair_turn"))
        urgent = pinned | {tuple(turn) for turn in turns if turn}
        urgent.update(map(tuple, plan.get("iol_specialized_openings", ())))
        opening = set(map(tuple, plan["opening_identities"]))
        funded = urgent | cold | opening
        retained = sum(request in funded for request in symbols)
        limit = min(dispatch_limit, len(symbols))
        free = limit - retained
        reserved = urgent | cold
        # Every open position consumes physical space. Only Equity positions
        # also consume the limit derived exclusively from Equity pairs.
        pinned_equity = sum(request[1] in EQUITY_FAMILIES for request in pinned)
        slots = min(capacity["safe_limit"] - pinned_equity, limit - len(reserved))
        eligible, exclusions = [], []

        def exclude(identity, reason):
            exclusions.append({"identity": identity, "state": telemetry[identity]["state"], "reason": reason})

        for key in selected_keys:
            if key in opened_keys or key[1] not in EQUITY_FAMILIES:
                exclude(key, "IOL_PAPER_RESERVED_OR_UNSUPPORTED")
                continue
            if key not in exact:
                exclude(key, "IOL_PAPER_OUTSIDE_CURRENT_UNIVERSE")
                continue
            if key not in measured:
                exclude(key, "IOL_PAPER_PAIR_NOT_MEASURED")
                continue
            if exact[key] in reserved:
                exclude(key, "IOL_PAPER_RESERVED_TURN")
                continue
            row = telemetry[key]
            if not _sampling_eligible(row, capacity, at):
                exclude(key, "IOL_PAPER_PIPELINE_UNVERIFIED")
                continue
            state = row["state"]
            if state == "WARM":
                eligible.append((exact[key], "WARM"))
            elif _hot_signal_ready(row, at):
                eligible.append((exact[key], "STRATEGY_HOT"))
            else:
                exclude(key, "IOL_PAPER_SIGNAL_NOT_READY")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        decision["reason_codes"] = ["IOL_PAPER_SELECTION_UNVERIFIED"]
        return symbols, plan

    priorities = {}
    ranked = [(request, priority) for priority in ("STRATEGY_HOT", "WARM")
              for request in fair_reads((r for r, p in eligible if p == priority),
                                        identities, plan, "EQUITY_" + priority)]
    for request, priority in ranked:
        if len(priorities) >= slots:
            exclude(identities[request], "IOL_PAPER_PRIORITY_LIMIT")
            continue
        if request not in funded or request not in symbols:
            if free <= 0:
                exclude(identities[request], "IOL_PAPER_NO_REPLACEABLE_SLOT")
                continue
            free -= 1
        priorities[request] = priority
    plan["iol_equity_exclusions"] = exclusions
    decision.update(excluded_by_reason=dict(Counter(row["reason"] for row in exclusions)),
                    reserved_slots=len(reserved), pinned_slots=len(pinned), pinned_equity_slots=pinned_equity,
                    eligible_candidates=len(eligible),
                    priority_room=max(0, slots), measured_limit=capacity.get("recommended_limit", capacity["safe_limit"]))
    if not priorities:
        decision["reason_codes"] = ["IOL_PAPER_NO_VERIFIED_DYNAMIC_SLOT"]
        return symbols, plan
    scopes = {tuple(scope["request"]): scope["priority"] for scope in plan["read_scopes"]}
    first = [request for request in symbols if request in urgent]
    protected = [request for request in symbols if request in funded]
    requests = tuple(dict.fromkeys((*first, *priorities, *protected, *symbols)))[:limit]
    plan.update(
        read_scopes=[{"request": request, "identity": identities[request],
                      "priority": priorities.get(request, scopes.get(request, "DISCOVERY"))}
                     for request in requests if request in identities],
        iol_signal_observation=list(dict.fromkeys((
            *(tuple(request) for request in plan.get("iol_signal_observation", ()) if tuple(request) in requests),
            *(request for request in priorities if request not in opening)))),
        iol_paper_priorities=list(priorities))
    # Transfer only unspent WARM service room. A ranking hint or a WARM
    # observation alone cannot create a turn, displace EXIT or take a native slot.
    if plan.get("feasible") is True and plan.get("iol_adaptive_batch"):
        used = len(set(requests) & (opening - set(map(tuple, plan.get("pinned", ())))))
        native = len(set(requests) & set(map(tuple, plan.get("iol_specialized_openings", ()))))
        spare = max(0, plan["warm_slots"] - used - native)
        turns = []
        for request, priority in priorities.items():
            if len(turns) >= spare:
                break
            key = identities[request]
            row = telemetry[key]
            if (priority == "STRATEGY_HOT" and key[1] in EQUITY_FAMILIES and request not in opening
                    and request in requests and row["pipeline"].get("CATALOG_READY") is True
                    and row["pipeline"].get("OBSERVABLE") is True and row.get("rejection_reason") == []
                    and not row.get("capacity_rejection") and row.get("exit_priority") is False):
                turns.append({"identity": key, "strategy_source_at": row["strategy_source_at"],
                              "book_at": row["book_at"]})
                if row["pipeline"]["TRADEABLE"] is False:
                    turns[-1]["sampled_clocks"] = row["iol_sampling_pair"]["clocks"]
        plan["iol_equity_turns"] = turns
        assign_signal_observations(plan, (
            *plan["iol_signal_observation"],
            *(tuple(scope["request"]) for scope in plan["read_scopes"]
              if scope["priority"] in {"HOT", "WARM", "STRATEGY_HOT"})))
        decision.update(funded_hot_turns=len(turns), expires_at=capacity.get("expires_at"))
    decision.update(status="APPLIED", reason_codes=[], measured_limit=capacity.get("recommended_limit", capacity["safe_limit"]),
                    live_sampling_slots=sum(telemetry[identities[r]]["pipeline"]["TRADEABLE"] is False
                                            for r in priorities),
                    applied_limit=max(0, slots), promoted_slots=len(priorities),
                    evidence_digest=capacity["evidence_digest"],
                    live_evidence_digest=capacity.get("live_evidence_digest"))
    return requests, plan


def verified_equity_turn(plan, request, pair, at):
    """Only an independent, exact PAPER pair can spend a spare HOT turn.

    This is scanner capacity only. The PAPER broker still computes the signal,
    contract, economics, risk, session and EXIT checks on the current quote.
    """
    if not pair or not plan.get("iol_equity_turns"):
        return False
    try:
        identity, trade, book, observed, owner = pair
        key, now = tuple(identity), stamp(at)
        decision = plan["iol_paper_selection"]
        if (decision["status"] != "APPLIED" or plan["feasible"] is not True
                or not fullmatch(r"[0-9a-f]{64}", owner) or owner != plan["iol_equity_owner"]
                or key[1] not in EQUITY_FAMILIES or paper_entry_hold_reason(key[1])
                or request != (key[0], key[1], key[4])
                or not stamp(plan["iol_ranking_at"]) <= stamp(observed) <= now < stamp(decision["expires_at"])
                or max(stamp(trade), stamp(book)) > stamp(observed)):
            return False
        turn = next(row for row in plan["iol_equity_turns"] if tuple(row["identity"]) == key)
        if "sampled_clocks" in turn:
            # A live discovery sample cannot confirm itself, even on cache replay.
            old_trade, old_book, old_receipt = map(stamp, turn["sampled_clocks"])
            if (stamp(trade) <= max(old_trade, stamp(turn["strategy_source_at"]))
                    or stamp(book) <= max(old_book, stamp(turn["book_at"]))
                    or stamp(observed) <= old_receipt
                    or not all(0 <= (now - clock).total_seconds() <= FRESH_SECONDS
                               for clock in (old_trade, old_book, old_receipt))):
                return False
        return all(0 <= (now - stamp(clock)).total_seconds() <= FRESH_SECONDS
                   for clock in (trade, book, observed, turn["strategy_source_at"], turn["book_at"]))
    except (StopIteration, KeyError, IndexError, ValueError, TypeError, OverflowError):
        return False
