"""IOL capacity and scanner priority from completed cycles and SHADOW evidence."""
from datetime import timedelta
import json
import math
from re import fullmatch

from co_market_sessions_hf6 import byma_paper_spot_open
from rc6_iol_intraday import FRESH_SECONDS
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


def cycle_evidence(metrics, pairs, budget, *, complete):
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
    wire_budget = metrics.get("wire_budget")
    if isinstance(wire_budget, dict) and wire_budget.get("rate_mode") in ("AUTO", "FIXED"):
        receipt["rate_control"] = {key: wire_budget[key] for key in (
            "rate_mode", "rate_reason", "capacity_per_minute", "initial_calls_per_minute", "rate_changes_total")
            if key in wire_budget}
    return receipt


def read_cycles(connection, *, through=None):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='universe_cycle_metrics'").fetchone():
        return []
    cutoff = stamp(through).isoformat() if through is not None else None
    rows = connection.execute("""SELECT started_at,finished_at,detail
        FROM universe_cycle_metrics WHERE (? IS NULL OR julianday(finished_at) <= julianday(?))
        ORDER BY id DESC LIMIT ?""", (cutoff, cutoff, _CYCLE_COUNT)).fetchall()
    cycles = []
    for started, finished, detail in reversed(rows):
        try:
            item = json.loads(detail[detail.index("{"):]).get("iol_capacity_cycle", {})
            cycles.append({**item, "started_at": started, "finished_at": finished})
        except (ValueError, TypeError, AttributeError):
            cycles.append({})
    return cycles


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
    return {"schema": SCHEMA, "generation": generation, "budget": budget}


def _policy_basis(config):
    budget = config["budget"]
    if "exit_scope_sha256" not in budget:
        return config
    # The owner's exact-key metadata leases age between cycles. Compare the
    # portfolio and the fixed rules, while enforcing each cycle's own limit.
    dynamic = {"planned_exit_calls", "scanner_batch_limit", "batches_per_minute"}
    return {**config, "budget": {key: value for key, value in budget.items() if key not in dynamic}}


def _pair_clocks(cycle, generation, start, end):
    pairs = {}
    for identity, trade, book, received, owner in cycle["pairs"]:
        key = tuple(identity)
        trade, book, received = stamp(trade), stamp(book), stamp(received)
        if (len(key) != 5 or key[2] != "BYMA" or key in pairs or owner != generation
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
        sampled_events = latest.get("sampled_ws_events")
        if isinstance(sampled_events, dict):
            counters = ("scope_cycle", "new_events", "new_when_no_slot", "confirmed", "expired_without_pair",
                        "mature_expired_without_pair", "pending", "untracked_on_reset", "overflow_samples")
            observation["sampled_ws_events"] = {key: sampled_events[key] for key in counters
                if type(sampled_events.get(key)) is int and sampled_events[key] >= 0}
            for key in ("scope_started_at", "status"):
                value = sampled_events.get(key)
                if isinstance(value, str) and len(value) <= 48:
                    observation["sampled_ws_events"][key] = value
        sampled = [c for c in cycles if _cycle_owner(c) == generation
                   and stamp(c["started_at"]) <= stamp(c["finished_at"]) <= end]
        observation["completed_cycles"] = sum(c.get("complete") is True and c.get("authenticated") is True
                                              and c.get("subscribed") is True for c in sampled)
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        pass
    return observation


def safe_iol_capacity(cycles, *, as_of):
    """Use only distinct paired receipts under one budget in the current session."""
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
        policy = _policy_basis(config)
        previous_start, previous_end, previous_wire, previous_reuses = None, None, None, None
        no_rate_limits = _wire_count(cycles[0]["rate_limited_attempts"])
        tracked = None
        max_gap = 0
        for cycle in cycles:
            current = _configuration(cycle)
            if (_policy_basis(current) != policy or cycle["complete"] is not True
                    or cycle["authenticated"] is not True or cycle["subscribed"] is not True):
                raise ValueError("IOL_CAPACITY_CYCLE_UNVERIFIED")
            start, end = stamp(cycle["started_at"]), stamp(cycle["finished_at"])
            if (not start <= end <= now or not byma_paper_spot_open(start)
                    or not byma_paper_spot_open(end) or (end-start).total_seconds() > CADENCE_SECONDS
                    or not 0 <= (now-start).total_seconds() <= (_CYCLE_COUNT + 1) * CADENCE_SECONDS):
                raise ValueError("IOL_CAPACITY_STALE_OR_FUTURE")
            wire = _wire_count(cycle["wire_attempts"])
            reuses = _wire_count(cycle[_ASSET_REUSE_COUNTER]) if _ASSET_REUSE_COUNTER in cycle else None
            if _wire_count(cycle["rate_limited_attempts"]) != no_rate_limits:
                raise ValueError("IOL_CAPACITY_RATE_LIMITED")
            pairs = _pair_clocks(cycle, generation, start, end)
            if len(pairs) > current["budget"]["scanner_batch_limit"]:
                raise ValueError("IOL_CAPACITY_BUDGET_UNVERIFIED")
            if tracked is None:
                tracked = pairs
            else:
                step = (start - previous_start).total_seconds()
                if not previous_end <= start or not 0 < step <= CADENCE_SECONDS:
                    raise ValueError("IOL_CAPACITY_CADENCE_UNVERIFIED")
                confirmed_reuses = reuses - previous_reuses if reuses is not None and previous_reuses is not None else 0
                reusable_assets = sum(key[1] in EQUITY_FAMILIES for key in pairs)
                required_wire = 3 * len(pairs) - min(reusable_assets, confirmed_reuses)
                if confirmed_reuses < 0 or wire - previous_wire < required_wire:
                    raise ValueError("IOL_CAPACITY_WIRE_COUNTER_INVALID")
                max_gap = max(max_gap, step)
                tracked = {key: row for key, row in pairs.items() if key in tracked
                           and row[0] > tracked[key][0] and row[1] >= tracked[key][1]
                           and 0 < (row[2] - tracked[key][2]).total_seconds() <= CADENCE_SECONDS}
            previous_start, previous_end, previous_wire = start, end, wire
            previous_reuses = reuses
        expires = previous_end + timedelta(seconds=CADENCE_SECONDS)
        if now > expires:
            raise ValueError("IOL_CAPACITY_STALE_OR_FUTURE")
        safe = math.floor(len(tracked) * 0.75)
        if safe < 1:
            raise ValueError("IOL_CAPACITY_INSUFFICIENT_DISTINCT_PAIRS")
        result.update(status="SHADOW_RECOMMENDATION", safe_limit=safe,
                      slots_by_endpoint={name: safe for name in ("current", "book", "intraday")},
                      shared_global_slots=safe, configuration_fingerprint=digest(config),
                      evidence_digest=digest(cycles), generated_at=previous_end.isoformat(),
                      expires_at=expires.isoformat(), completed_cycles=len(cycles),
                      max_cycle_gap_seconds=max_gap, measured_identities=sorted(tracked))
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
    same_budget = latest["budget"] == budget
    if not same_budget and isinstance(budget, dict) and "exit_scope_sha256" in budget:
        try:
            current = _configuration({**latest, "budget": budget})
            same_budget = (_policy_basis(current) == _policy_basis(_configuration(latest))
                           and budget["scanner_batch_limit"] >= capacity["safe_limit"])
        except (KeyError, TypeError, ValueError):
            same_budget = False
    wire_usage = metrics.get("wire_usage") if isinstance(metrics, dict) else None
    live_reuses = wire_usage.get(_ASSET_REUSE_COUNTER) if isinstance(wire_usage, dict) else None
    if (not isinstance(metrics, dict) or metrics.get("provider") != "IOL_REST"
            or metrics.get("authenticated") is not True
            or metrics.get("trade_stream_state") != "SUBSCRIBED"
            or metrics.get("session_generation") != latest["generation"]
            or type(metrics.get("wire_attempts")) is not int
            or metrics["wire_attempts"] < latest["wire_attempts"]
            or type(metrics.get("rate_limited_attempts")) is not int
            or metrics["rate_limited_attempts"] != latest["rate_limited_attempts"]
            or (_ASSET_REUSE_COUNTER in latest and
                (type(live_reuses) is not int or live_reuses < latest[_ASSET_REUSE_COUNTER]))
            or not same_budget):
        return {"status": "NO_VERIFICADO", "safe_limit": 0, "source": "IOL_REST",
                "observation": capacity.get("observation", {}),
                "reason_codes": ["IOL_CAPACITY_OWNER_OR_BUDGET_CHANGED"]}
    return capacity


def _verified_shadow_engine(report, capacity, name, at):
    engine = report["engines"][name]
    evidence = engine["capacity"]
    if (report.get("mode") != "SHADOW" or report.get("status") != "SHADOW_OBSERVING"
            or report.get("phase") != "OPEN" or type(report.get("real_orders_sent")) is not int
            or report["real_orders_sent"] != 0 or report.get("real_routes") != "NOT_CALLED"
            or not 0 <= (at - stamp(report["as_of"])).total_seconds() <= CADENCE_SECONDS
            or not fullmatch(r"[0-9a-f]{64}", engine.get("preopen_digest") or "")
            or any(evidence.get(field) != capacity[field] for field in
                   ("evidence_digest", "configuration_fingerprint", "safe_limit", "expires_at"))):
        raise ValueError("IOL_PAPER_SHADOW_CAPACITY_MISMATCH")
    return engine


def _hot_signal_ready(row, at):
    return (row["state"] == "HOT" and row.get("signal_result") == "SAMPLES_READY"
            and row["pipeline"].get("SIGNAL_READY") is True
            and all(0 <= (at - stamp(row[clock])).total_seconds() <= FRESH_SECONDS
                    for clock in ("strategy_source_at", "book_at")))


def paper_scalping_priority(capacity, report, *, as_of, limit):
    """Choose observation keys from SCALPING; PAPER still evaluates every signal."""
    if capacity["status"] != "SHADOW_RECOMMENDATION":
        return None, capacity["reason_codes"][0]
    at = stamp(as_of)
    try:
        engine = _verified_shadow_engine(report, capacity, "SCALPING", at)
        telemetry = {tuple(row["identity"]): row for row in engine["telemetry"]}
        measured = set(map(tuple, capacity["measured_identities"]))
        selected = []
        for key in dict.fromkeys(map(tuple, engine["selected"])):
            if key not in measured or key[1] not in EQUITY_FAMILIES:
                continue
            row = telemetry[key]
            pipeline = row["pipeline"]
            if (pipeline.get("STRATEGY_ELIGIBLE") is True and pipeline.get("TRADEABLE") is True
                    and _hot_signal_ready(row, at)):
                selected.append(key)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        return None, "IOL_SCALPING_SHADOW_SELECTION_UNVERIFIED"
    keys = tuple(selected[:min(limit, capacity["safe_limit"])])
    return keys, "IOL_SCALPING_SHADOW_PRIORITY" if keys else "IOL_SCALPING_SHADOW_NO_HOT_KEYS"


def prioritize_paper_equities(symbols, plan, identities, opened, capacity, report, *, as_of):
    """Use a committed, same-capacity SHADOW plan to prioritize PAPER reads.

    Existing open-position reads and baseline discovery remain scheduled.
    Only HOT identities with a fresh, complete signal window get new evaluation
    slots. The normal PAPER strategy and admission gates still run on each quote.
    """
    at = stamp(as_of)
    plan["iol_dynamic_selection"] = {"status": "BASELINE", "reason_codes": capacity["reason_codes"]}
    if capacity["status"] != "SHADOW_RECOMMENDATION":
        return symbols, plan
    try:
        engine = _verified_shadow_engine(report, capacity, "EQUITY_SPOT", at)
        telemetry = {tuple(row["identity"]): row for row in engine["telemetry"]}
        exact = {key: request for request, key in identities.items()}
        measured = set(map(tuple, capacity["measured_identities"]))
        cold_candidates = set(map(tuple, plan["cold"]))
        cold = tuple(request for request in symbols if request in cold_candidates)
        pinned = tuple(request for request in symbols if request in opened)
        reserved = set(pinned) | set(cold)
        limit = plan.get("iol_dispatch_limit", plan["iol_rest_budget"]["scanner_batch_limit"])
        free = min(capacity["safe_limit"] - len(pinned), limit - len(pinned) - len(cold))
        eligible = []
        for key in dict.fromkeys(map(tuple, engine["selected"])):
            if key not in exact or key not in measured or exact[key] in reserved:
                continue
            row = telemetry[key]
            pipeline = row["pipeline"]
            if pipeline.get("STRATEGY_ELIGIBLE") is not True or pipeline.get("TRADEABLE") is not True:
                continue
            state = row["state"]
            if state == "WARM":
                eligible.append((exact[key], "WARM"))
            elif _hot_signal_ready(row, at):
                eligible.append((exact[key], "STRATEGY_HOT"))
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        plan["iol_dynamic_selection"]["reason_codes"] = ["IOL_PAPER_SHADOW_SELECTION_UNVERIFIED"]
        return symbols, plan

    priorities = dict(sorted(eligible, key=lambda item: item[1] != "STRATEGY_HOT")[:max(free, 0)])
    if not priorities:
        plan["iol_dynamic_selection"]["reason_codes"] = ["IOL_PAPER_NO_VERIFIED_DYNAMIC_SLOT"]
        return symbols, plan
    requests = tuple(dict.fromkeys((*pinned, *priorities, *cold, *symbols)))[:limit]
    hot = {request for request, priority in priorities.items() if priority == "STRATEGY_HOT"}
    opening = (set(map(tuple, plan["opening_identities"])) - priorities.keys()) | hot
    plan.update(dynamic_selection=True,
        feasible=bool(hot) or plan["feasible"], focus_feasible=bool(hot) or plan["focus_feasible"],
        opening_identities=[request for request in requests if request in opening],
        read_scopes=[{"request": request, "identity": identities[request],
                      "priority": "OPENED_CRITICAL" if request in pinned else priorities.get(request, "DISCOVERY")}
                     for request in requests if request in identities],
        iol_dynamic_selection={"status": "APPLIED", "reason_codes": [],
                               "evidence_digest": capacity["evidence_digest"],
                               "promoted_slots": len(priorities), "hot_slots": len(hot)})
    return requests, plan
