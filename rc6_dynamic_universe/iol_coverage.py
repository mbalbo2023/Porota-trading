"""Auditable discovery rotation that does not consume an IOL REST slot."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from itertools import zip_longest
from uuid import uuid4

from rc6_iol_intraday import FRESH_SECONDS
from rc6_fixed_income_paper_strategy import FAMILIES as FIXED_INCOME_FAMILIES

from .common import digest, stamp
from .routing import EQUITY_FAMILIES, strategy_route


SCHEMA = "rc6.iol-stream-coverage.v1"
SPECIALIZED_SCANNER_FAMILIES = FIXED_INCOME_FAMILIES | {"OPCIONES"}


def scanner_rotation(previous, generation):
    """Resume read order from actual starts. No signal, quote or grant is reusable."""
    from .iol_dispatch import DEFERRED, DOLLAR_VENUE_ERROR

    state = {"generation": generation, "lanes": {}}
    if not generation or not isinstance(previous, dict):
        return state
    plan = previous.get("active_plan") or {}
    prior = plan.get("iol_read_rotation") if isinstance(plan, dict) else None
    if not isinstance(prior, dict) or prior.get("generation") != generation:
        return state
    if prior.get("last_native_family") in SPECIALIZED_SCANNER_FAMILIES:
        state.update(last_native_family=prior["last_native_family"],
                     equity_due=prior.get("equity_due") is True)
    if isinstance(prior.get("prepared_option"), dict):
        state["prepared_option"] = prior["prepared_option"]
    lanes = prior.get("lanes")
    if isinstance(lanes, dict):
        for name, lane in lanes.items():
            if not isinstance(lane, dict) or not isinstance(lane.get("after"), dict):
                continue
            after = {family: tuple(key) for family, key in lane["after"].items()
                     if isinstance(key, (tuple, list)) and len(key) == 5 and key[1] == family
                     and all(isinstance(part, str) for part in key)}
            if after and lane.get("family") in after:
                state["lanes"][name] = {"family": lane["family"], "after": after}
    scan = previous.get("paper_family_scan")
    outcomes = scan.get("outcomes") if isinstance(scan, dict) else None
    if not isinstance(outcomes, list):
        return state
    # A failed lookup still advances its own cursor. On the next ordinary
    # turn we may revisit a different live equity, never the denied identity.
    # Alternate with normal rotation even if the revisit itself failed.
    proof = previous.get("iol_capacity_cycle")
    if (isinstance(proof, dict) and proof.get("generation") == generation
            and proof.get("authenticated") is True and proof.get("subscribed") is True
            and not plan.get("iol_pair_revisit") and proof.get("pairs") == []):
        if scan.get("hold_reason") in (None, DEFERRED):
            state["equity_gap"] = ("DOLLAR_UNVERIFIED" if any(
                isinstance(row, dict) and row.get("reason") == DOLLAR_VENUE_ERROR
                and row.get("read_started") is True for row in outcomes) else "NO_PAIR")
    opening = set(map(tuple, plan.get("opening_identities", ())))
    turn = plan.get("iol_specialized_turn") or {}
    for row in outcomes:
        if not isinstance(row, dict) or row.get("read_started") is not True:
            continue
        key = row.get("identity")
        if not isinstance(key, (tuple, list)) or len(key) != 5 or not all(isinstance(x, str) for x in key):
            continue
        request = (key[0], key[1], key[4])
        priority = row.get("priority")
        if priority not in ("HOT", "WARM", "STRATEGY_HOT"):
            continue
        # Rebuild this hint from the immediately preceding receipt only.
        # A failed mismatch never becomes an asset rejection or an entry veto.
        marker = plan.get("iol_mature_marker")
        if (isinstance(marker, str) and len(marker) == 64
                and plan.get("iol_mature_turn") in (request, list(request))
                and row.get("request") in (request, list(request))
                and row.get("stage") == "QUOTE_READ" and row.get("reason") == "IOL_TRADE_QUOTE_MISMATCH"
                and not row.get("fresh_pair") and isinstance(proof, dict) and proof.get("generation") == generation
                and proof.get("authenticated") is True and proof.get("subscribed") is True
                and scan.get("hold_reason") in (None, DEFERRED)):
            try:
                failed = stamp(row["at"])
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
            else:
                state["mature_miss"] = {"marker": marker, "at": failed.isoformat(), "identity": list(key)}
        if request in (tuple(turn.get("planned") or ()), tuple(turn.get("then") or ())) and (
                turn.get("family") in SPECIALIZED_SCANNER_FAMILIES):
            state.update(last_native_family=turn["family"], equity_due=True)
            # A parent read prepares the option. The option's own identity
            # must not be advanced until the option was actually requested.
            if request == tuple(turn.get("candidate") or ()):
                native = state["lanes"].setdefault("NATIVE", {"after": {}})
                native["family"] = key[1]
                native["after"][key[1]] = tuple(key)
            elif (turn["family"] == "OPCIONES" and row.get("fresh_pair") is True
                  and key[1] in EQUITY_FAMILIES):
                state["prepared_option"] = dict(candidate=turn["candidate"], parent=key, at=row.get("at"))
            # Native turns must not overwrite the ordinary rotation cursor.
            continue
        if key[1] in EQUITY_FAMILIES:
            state["equity_due"] = False
            # Track actual equity service across priority lanes. A perpetual
            # OPENING/HOT family must not monopolize the ordinary turn over
            # another family whose latest valid observation is WARM.
            equity = state["lanes"].setdefault("EQUITY_ANY", {"after": {}})
            equity["family"] = key[1]
            equity["after"][key[1]] = tuple(key)
        if row.get("equity_priority"):
            name = "EQUITY_" + priority
        else:
            name = ("OPENING_" if request in opening else "WS_") + priority
        lane = state["lanes"].setdefault(name, {"after": {}})
        lane["family"] = key[1]
        lane["after"][key[1]] = tuple(key)
    pending = state.get("prepared_option")
    if pending and any(isinstance(row, dict) and row.get("read_started") is True
                       and row.get("request") == pending.get("candidate") for row in outcomes):
        state.pop("prepared_option")
    return state


def fair_reads(requests, identities, plan, lane):
    """Round robin only within one priority class and only over current candidates."""
    state = plan.get("iol_read_rotation", {}).get("lanes", {}).get(lane, {})
    by_family = defaultdict(list)
    for request in requests:
        by_family[request[1]].append(request)
    families = list(by_family)
    if state.get("family"):
        families.sort()
        start = bisect_right(families, state["family"])
        families = families[start:] + families[:start]
    for family, items in by_family.items():
        anchor = state.get("after", {}).get(family)
        if anchor:
            items.sort(key=identities.__getitem__)
            start = bisect_right([identities[request] for request in items], tuple(anchor))
            by_family[family] = items[start:] + items[:start]
    return [request for batch in zip_longest(*(by_family[f] for f in families))
            for request in batch if request is not None]


def _fair_equity_candidate(requests, plan):
    """Rotate families without changing the existing within-family rank."""
    requests = [request for request in requests if request[1] in EQUITY_FAMILIES]
    if not requests:
        return None
    lane = plan.get("iol_read_rotation", {}).get("lanes", {}).get("EQUITY_ANY", {})
    previous = lane.get("family")
    if not previous:
        return requests[0]
    families = sorted({request[1] for request in requests})
    family = families[bisect_right(families, previous) % len(families)]
    return next(request for request in requests if request[1] == family)


def scanner_turns(outcomes, plan):
    """Reconcile one scanner outcome per selected request, separate from signal and fill."""
    by_family = defaultdict(Counter)
    opening = set(map(tuple, plan.get("iol_recurring_turns", plan.get("opening_identities", ()))))
    specialist = set(map(tuple, plan.get("iol_specialized_openings", ())))
    equities = {tuple(row["identity"]) for row in plan.get("iol_equity_turns", ())}
    deferred = set(map(tuple, plan.get("iol_signal_budget", {}).get("deferred_recurring", ())))
    excluded = {tuple(row["identity"]): row["reason"] for row in plan.get("iol_equity_exclusions", ())}
    for row in outcomes:
        request = tuple(row["request"])
        family = request[1]
        row["engine"] = strategy_route(family)["engine"]
        row["planned_turn"] = ("EXIT" if row["priority"] == "OPENED_CRITICAL" else
                               "RECURRING" if request in opening else
                               "SPECIALIZED" if request in specialist else
                               "EQUITY_HOT" if tuple(row.get("identity") or ()) in equities else "OBSERVATION")
        if request in deferred:
            row["budget_cause"] = "IOL_RECURRING_TURN_DEFERRED"
        elif row.get("scanner_reason") in ("COLD_DISCOVERY_NO_SIGNAL_BUDGET", "OBSERVATION_NO_SIGNAL_BUDGET"):
            if family in EQUITY_FAMILIES:
                reasons = plan.get("iol_shadow_selection", {}).get("reason_codes") or []
                row["budget_cause"] = excluded.get(tuple(row.get("identity") or ())) or (
                    reasons[0] if reasons else "IOL_EQUITY_HOT_TURN_UNVERIFIED")
            else:
                row["budget_cause"] = "IOL_SPECIALIZED_TURN_UNAVAILABLE"
        stage = row["stage"]
        if stage != "PAPER_ENTRY" or "allow_new_openings" not in row:
            turn = ("DEFERRED" if stage == "BEFORE_REST" else
                    "NOT_DISPATCHED" if stage == "NOT_DISPATCHED" else "REJECTED")
        elif row.get("decision_state") in ("POSITION_ALREADY_OPEN", "EXIT_HANDLED"):
            turn = "POSITION_MANAGEMENT"
        elif row.get("observation_only"):
            turn = "OBSERVATION_ONLY"
        elif row["allow_new_openings"]:
            turn = "ENTRY_EVALUATION" if row.get("fresh_pair") else "PAIR_UNVERIFIED"
        else:
            turn = "BLOCKED"
        row["scanner_turn"] = turn
        row["first_veto"] = (row.get("scanner_reason")
            or (row["reason"] if row["reason"] != "PAPER_BROKER_CALLED" else None)
            or row.get("signal_veto") or row.get("gate_veto"))
        counts = by_family[family]
        counts[turn] += 1
        # Keep the counterfactual on the original request. It never creates
        # another scanner turn, a native BUY or a successful admission.
        shadow = row.get("exit_signal_shadow")
        if isinstance(shadow, dict):
            observed = (shadow.get("mode") == "SHADOW" and shadow.get("entry_authority") is False
                        and shadow.get("decision_effect") == "NONE" and shadow.get("state") == "OBSERVED"
                        and shadow.get("signal") in ("BUY", "HOLD") and row.get("action") == "HOLD")
            if observed:
                counts["EXIT_SHADOW_" + shadow["signal"]] += 1
                if shadow["signal"] == "BUY" and family != "FUTUROS":
                    state = (shadow.get("sector") or {}).get("state")
                    counts["EXIT_SHADOW_SECTOR_" + (state if state in ("FAIL", "PASS") else "UNVERIFIED")] += 1
            else:
                counts["EXIT_SHADOW_UNVERIFIED"] += 1
        # A second native signal is an attribute of the existing turn, not
        # another decision, an admission or a fill. Ignore partial receipts.
        link = row.get("exit_shadow_recovery")
        if (isinstance(link, dict) and link.get("mode") == "SHADOW"
                and link.get("entry_authority") is False and link.get("decision_effect") == "NONE"
                and link.get("state") == "SIGNAL_REOBSERVED" and link.get("reader_heartbeat_at")
                and link.get("gateway_generation") and link.get("prior_decision_key")
                and turn == "ENTRY_EVALUATION" and row.get("read_started") is True
                and row.get("decision_state") == "RECORDED" and row.get("action") == "BUY"
                and row.get("decision_key") and row["decision_key"] != link["prior_decision_key"]):
            counts["EXIT_SHADOW_REOBSERVED"] += 1
        for name, present in (("DECISIONS", row.get("decision_state") == "RECORDED"),
                              ("OBSERVED_BUY", row.get("observed_action") == "BUY"),
                              ("NATIVE_BUY", row.get("action") == "BUY"),
                              ("GATES", bool(row.get("gate_id"))),
                              ("BUY_SIMULATED", row.get("fill_state") == "BUY_SIMULATED")):
            if present:
                counts[name] += 1
    return {family: dict(values) for family, values in by_family.items()}


def stream_priorities(rows, *, at, confirmed=None, mature_events=None):
    """Classify gateway receipts for observation. Only REST can confirm a pair."""
    checked = stamp(at)
    confirmed = confirmed or {}
    priorities = {}
    for row in rows:
        try:
            key = tuple(row["identity"])
            if row["state"] != "TRADE_OBSERVED" or len(key) != 5 or key in priorities:
                continue
            trade, received = stamp(row["trade_at"]), stamp(row["received_at"])
            if not trade <= received <= checked or (checked - trade).total_seconds() > FRESH_SECONDS:
                continue
            if key in confirmed and (trade, received) <= confirmed[key]:
                continue
            priority = "WARM"
            if "quote_at" in row and 0 <= (checked - stamp(row["quote_at"])).total_seconds() <= FRESH_SECONDS:
                spread = row.get("spread_bps")
                if type(spread) in (int, float) and 0 <= spread < 20_000:
                    priority = "HOT"
            priorities[key] = priority
            if mature_events is not None and row.get("scalping_span") is True:
                mature_events[key] = (trade, received)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return priorities


def returning_pairs(rows, confirmed, metrics, *, at):
    """Prior REST pair followed by a strictly newer trade in this reader.

    A second frame reporting the same print is not a new sample. This ranks
    future reads only. No price, signal or entry decision is carried forward.
    """
    if (not confirmed or not isinstance(metrics, dict) or metrics.get("provider") != "IOL_REST"
            or metrics.get("authenticated") is not True or not metrics.get("session_generation")
            or metrics.get("trade_stream_state") != "SUBSCRIBED"):
        return ()
    candidates = {}
    checked = stamp(at)
    for row in rows:
        try:
            key = tuple(row["identity"])
            if len(key) != 5 or key not in confirmed or key[1] not in EQUITY_FAMILIES:
                continue
            last_trade, last_receive = confirmed[key]
            trade, received = stamp(row["trade_at"]), stamp(row["received_at"])
            if (row["state"] == "TRADE_OBSERVED" and last_trade <= last_receive < received <= checked
                    and last_trade < trade <= received and (checked - last_trade).total_seconds() <= FRESH_SECONDS):
                candidates[key] = None
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return tuple(candidates)


def assign_signal_observations(plan, fresh_requests):
    opening = set(map(tuple, plan["opening_identities"]))
    pinned = set(map(tuple, plan.get("pinned", ())))
    requests = [tuple(scope["request"]) for scope in plan["read_scopes"]]
    fresh = set(fresh_requests)
    recurring = [request for request in requests if request in opening and request not in pinned]
    slots = plan["warm_slots"] if plan["feasible"] is True else 0
    # A later equity ranking or cold substitution must retain already funded
    # native and recurring reads and cannot spend a HOT turn twice.
    equity = {tuple(row["identity"]) for row in plan.get("iol_equity_turns", ())}
    hot = sum(tuple(scope["identity"]) in equity for scope in plan["read_scopes"])
    native = set(map(tuple, plan.get("iol_specialized_openings", ()))) & fresh & set(requests)
    prior = set(map(tuple, plan.get("iol_recurring_turns", ())))
    recurring.sort(key=lambda request: request not in prior)
    room = max(0, slots - hot - len(native))
    # Membership in the window-long basket is not an additional service turn
    # when the single cold read is released to live demand.
    plan["iol_recurring_turns"] = recurring[:room]
    funded = set(plan["iol_recurring_turns"])
    observations = [request for request in requests if request in fresh and request not in funded
                    and request not in pinned]
    # A read already funded by the owner can produce a diagnostic signal
    # even when all recurring WARM slots belong to the opening basket.
    plan["iol_signal_observation"] = observations
    spare_warm = max(0, slots - len(funded) - hot)
    specialized = [request for request in observations if request[1] in SPECIALIZED_SCANNER_FAMILIES]
    specialized.sort(key=lambda request: request not in native)
    plan["iol_specialized_openings"] = specialized[:spare_warm]
    plan["iol_signal_budget"] = {"slots": slots, "recurring": len(funded),
                                 "specialized": len(plan["iol_specialized_openings"]),
                                 "equity_hot": hot, "deferred_recurring": recurring[room:]}


def prioritize_funded_discovery(symbols, plan):
    """Keep one funded probe within the service window after EXIT and the mature turn.

    Reapply after shadow ranking or a live substitution. Neither membership nor
    the previously assigned signal budget can change here.
    """
    batch = plan.get("iol_adaptive_batch") or {}
    if (batch.get("requested_discovery") != 1 or batch.get("reserved_discovery", 1) != 1
            or not plan.get("cold")):
        return symbols
    cold = tuple(plan["cold"][0])
    scopes = plan.get("read_scopes", ())
    priority = {tuple(row["request"]): row["priority"] for row in scopes}
    if cold not in symbols or priority.get(cold) != "DISCOVERY":
        return symbols
    pinned = set(map(tuple, plan.get("pinned", ())))
    mature = tuple(plan.get("iol_mature_turn") or ())

    def order(request):
        if request in pinned or priority.get(request) == "OPENED_CRITICAL":
            return 0
        if request == mature:
            return 1
        return 2 if request == cold else 3

    ordered = tuple(sorted(symbols, key=order))
    ordinal = {request: i for i, request in enumerate(ordered)}
    plan["read_scopes"] = sorted(scopes, key=lambda row: ordinal.get(tuple(row["request"]), len(ordered)))
    return ordered


def _prior_pair_current(key, confirmed, at):
    try:
        trade, received = confirmed[key]
        checked = stamp(at)
        return (stamp(trade) <= stamp(received) <= checked
                and (checked - stamp(trade)).total_seconds() <= FRESH_SECONDS)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _prepared_option(rotation, ranked, identities, parents, confirmed, at):
    """Scheduling hint only. Both the series and its exact parent must still be live."""
    try:
        pending = rotation["prepared_option"]
        target, key = tuple(pending["candidate"]), tuple(pending["parent"])
        if (len(target) == 3 and target[1] == "OPCIONES" and len(key) == 5
                and 0 <= (stamp(at) - stamp(pending["at"])).total_seconds() <= FRESH_SECONDS
                and _prior_pair_current(key, confirmed, at)):
            if target in ranked and identities.get(parents.get(target)) == key:
                return target
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    rotation.pop("prepared_option", None)
    return None


def prioritize_ws_reads(symbols, plan, identities, opened, rows, *, at, confirmed=None,
                        previous_specialized_family=None, option_underlyings=None, returning=()):
    """Spend existing scanner slots on fresh activity, preserving EXIT and discovery."""
    plan.pop("iol_equity_fair_turn", None)
    rows = tuple(rows or ())
    mature = {}
    priorities = stream_priorities(rows, at=at, confirmed=confirmed, mature_events=mature)
    matched = {request: priorities[key] for request, key in identities.items() if key in priorities}
    ordered = {key: i for i, key in enumerate(priorities)}
    cold = set(map(tuple, plan["cold"]))
    reserved = set(map(tuple, plan["pinned"])) | cold
    adaptive = bool(plan.get("iol_adaptive_batch"))
    opening = set(map(tuple, plan.get("opening_identities", ()))) if adaptive else set()
    pinned = [request for request in symbols if request in opened]
    protected = [request for request in symbols if request in reserved and request not in pinned]
    free = len(symbols) - len(pinned) - len(protected)
    ranked = sorted((r for r in matched if r not in reserved),
                    key=lambda r: (adaptive and r not in opening, matched[r] != "HOT", ordered[identities[r]]))
    if adaptive:
        groups = defaultdict(list)
        resumed = {tuple(row["identity"]) for row in plan.get("iol_reconsidered", ())}
        for request in ranked:
            name = ("OPENING_" if request in opening else "WS_") + matched[request]
            groups[name].append(request)
        ranked = [r for name, group in groups.items()
                  for r in sorted(fair_reads(group, identities, plan, name),
                                  key=lambda r: identities[r] not in resumed)]
    # Use the existing normal slot for the mature window nearest its freshness
    # deadline. Its WS receipt still has no authority to open a position.
    eligible_mature = sorted((r for r in ranked if identities[r] in mature),
                             key=lambda r: (mature[identities[r]][0], ordered[identities[r]]))
    preferred = eligible_mature[0] if eligible_mature else None
    yielded = False
    rotation = plan.get("iol_read_rotation") or {}

    def marker(request):
        key = identities[request]
        return digest([rotation.get("generation"), key, *mature[key]])

    # Fair rotation of ordinary reads cannot help when the oldest mature
    # event keeps winning this reserved turn despite a failed REST match.
    # Yield only that turn, once, to another already eligible mature event.
    miss = rotation.get("mature_miss")
    if (adaptive and len(eligible_mature) > 1 and isinstance(miss, dict)
            and miss.get("identity") == list(identities[preferred]) and miss.get("marker") == marker(preferred)):
        try:
            trade, received = mature[identities[preferred]]
            failed, now = stamp(miss["at"]), stamp(at)
            if trade <= received <= failed < now and (now - trade).total_seconds() <= FRESH_SECONDS:
                preferred, yielded = eligible_mature[1], True
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    if preferred is not None:
        ranked.remove(preferred)
        ranked.insert(0, preferred)
        if not free:
            # A static focus with no recent trade can yield once to a mature
            # WS window. EXIT and the distinct discovery slot stay funded.
            replaceable = next((r for r in reversed(protected) if r not in cold and r not in matched), None)
            if replaceable is not None:
                protected.remove(replaceable)
                free = 1
    specialist = followup = equity_fair = None
    if adaptive and plan.get("feasible") is True and free > int(preferred is not None):
        # Use a funded turn for a fresh native candidate. Rotate among the
        # requesting families so a busy feed cannot monopolize these turns.
        specialists = [request for request in ranked if request[1] in SPECIALIZED_SCANNER_FAMILIES
                       and request != preferred]
        families = sorted({request[1] for request in specialists})
        prepared = _prepared_option(rotation, specialists, identities, option_underlyings or {}, confirmed, at)
        equity = _fair_equity_candidate(ranked, plan)
        if families and free == 1 and rotation.get("equity_due") and equity and not prepared:
            # When only one ordinary read fits, a permanent native backlog
            # must not consume every visit. This is still only a read.
            ordinary = next(request for request in ranked if request[1] in EQUITY_FAMILIES)
            ranked.remove(equity)
            ranked.insert(0, equity)
            if equity != ordinary:
                equity_fair = equity
        elif families:
            index = bisect_right(families, rotation.get("last_native_family") or previous_specialized_family or "")
            family = prepared[1] if prepared else families[index % len(families)]
            candidates = [request for request in specialists if request[1] == family]
            target = prepared or min(fair_reads(candidates, identities, plan, "NATIVE"),
                                     key=lambda request: identities[request] not in resumed)
            parent = (option_underlyings or {}).get(target)
            # Give the same turn to an exact underlying first when there is
            # a current trade to read. Its receipt still has to pass the
            # option strategy's independent window and generation checks.
            specialist = target
            if parent in ranked and not _prior_pair_current(identities[parent], confirmed, at):
                specialist = parent
            if specialist != preferred:
                ranked.remove(specialist)
                ranked.insert(int(preferred is not None), specialist)
            plan["iol_specialized_turn"] = {"family": family, "candidate": target, "planned": specialist}
            # An independently funded second read can serve the original
            # series in this batch. Never consume a protected or cold slot.
            offset = len({preferred, specialist} - {None})
            if specialist != target and offset < free:
                followup = target
                ranked.remove(followup)
                ranked.insert(offset, followup)
                plan["iol_specialized_turn"]["then"] = followup
    revisit = None
    gap = (plan.get("iol_read_rotation") or {}).get("equity_gap")
    offset = len({preferred, specialist, followup} - {None})
    if adaptive and gap and offset < free and plan.get("feasible") is True:
        from am_us_equity_calendar_rc6 import cedear_opening_gate
        # The gateway already authenticated both the prior pair and the
        # strictly newer print. Retain any supported currency with that proof.
        eligible = [r for r in ranked[offset:] if r[1] in EQUITY_FAMILIES
                    and cedear_opening_gate(r[1], stamp(at))[0]]
        proven = set(returning)
        revisit = next((r for r in eligible if r in proven), None)
        if revisit is None and gap == "DOLLAR_UNVERIFIED":
            revisit = next((r for r in eligible if identities[r][3] == "ARS"), None)
        if revisit:
            ranked.remove(revisit)
            ranked.insert(offset, revisit)
            plan["iol_pair_revisit"] = {"request": revisit, "reason": gap,
                                        "returning": revisit in proven}
    # If the ordinary ranking would visit Equity again, use one such read
    # for the next requesting equity family. Never take a mature, native,
    # revisit, pinned or COLD turn, nor enlarge wire budget. This may observe
    # an identity outside the recurring basket; it does not authorize entry.
    offset = len({preferred, specialist, followup, revisit} - {None})
    if adaptive and plan.get("feasible") is True and offset < free and not equity_fair:
        index = next((i for i in range(offset, min(free, len(ranked)))
                      if ranked[i][1] in EQUITY_FAMILIES), None)
        replacement = _fair_equity_candidate(ranked[offset:], plan)
        if (index is None and rotation.get("equity_due") is True and replacement is not None
                and not any(request[1] in EQUITY_FAMILIES for request in ranked[:free])):
            # A native turn may have left an Equity read due even when more
            # than one ordinary slot was funded. With a native recurring
            # backlog the previous branch only handled free == 1; the
            # remaining ordinary slots could all be native forever.
            # Replace exactly one ordinary observation, never the mature,
            # prepared/native, revisit, pinned, or COLD turn. This cannot
            # create an entry grant or increase the owner's wire budget.
            ranked.remove(replacement)
            ranked.insert(offset, replacement)
            equity_fair = replacement
        elif index is not None:
            if replacement != ranked[index] and replacement not in ranked[:free]:
                ranked.remove(replacement)
                ranked.insert(index, replacement)
                equity_fair = replacement
    if equity_fair is not None and equity_fair in ranked[:free]:
        plan["iol_equity_fair_turn"] = equity_fair
    chosen = tuple(dict.fromkeys((*pinned, *protected, *ranked[:free], *symbols)))[:len(symbols)]
    # A ranking changes the read order only. In particular, a freshly
    # discovered key cannot use this result as opening authority.
    selected = {request: matched[request] for request in chosen if request in matched
                and request not in cold and request not in pinned}
    ordered_chosen = tuple(sorted(chosen, key=lambda r: (
        r not in pinned, r != preferred, r != specialist, r != followup, r != revisit, r != equity_fair, adaptive and r not in opening,
        selected.get(r) != "HOT", selected.get(r) != "WARM")))
    plan["read_scopes"] = [{"request": request, "identity": identities[request],
        "priority": ("OPENED_CRITICAL" if request in pinned else selected.get(request, "DISCOVERY"))}
        for request in ordered_chosen if request in identities]
    if adaptive:
        assign_signal_observations(plan, matched)
        if preferred in chosen:
            plan["iol_mature_turn"] = preferred
            plan["iol_mature_marker"] = marker(preferred)
            if yielded:
                plan["iol_mature_yielded"] = True
    plan["iol_dynamic_selection"] = {"status": "APPLIED" if selected else "BASELINE",
        "source": "IOL_WEBSOCKET", "warm_slots": sum(p == "WARM" for p in selected.values()),
        "hot_slots": sum(p == "HOT" for p in selected.values()), "promoted_slots": len(selected),
        "reason_codes": [] if selected else ["IOL_WS_NO_FRESH_CONFIRMATION_SLOT"]}
    return prioritize_funded_discovery(ordered_chosen, plan)


def plan_stream_coverage(identities, priority, previous, *, slots, rest_budget):
    """Give discovery the remaining stream slots after protecting deep reads.

    The cursor is an identity rather than a catalog offset. Inserts or removals
    therefore do not reset the sweep, and an unacknowledged slice is retried.
    """
    eligible = tuple(sorted(set(map(tuple, identities))))
    eligible_set = set(eligible)
    protected = tuple(key for key in dict.fromkeys(map(tuple, priority)) if key in eligible_set)[:slots]
    protected_set = set(protected)
    remaining_slots = slots - len(protected)
    previous = previous if isinstance(previous, dict) and previous.get("schema") == SCHEMA else {}
    previous_targets = ()
    if previous.get("prepared") is True:
        prior_keys = {}
        for name in ("priority", "discovery"):
            items = previous.get(name)
            if isinstance(items, (tuple, list)):
                for item in items:
                    if (isinstance(item, (tuple, list)) and len(item) == 5
                            and all(isinstance(part, str) for part in item) and tuple(item) in eligible_set):
                        prior_keys[tuple(item)] = None
        previous_targets = tuple(prior_keys)[:slots]
    anchor = previous.get("next_identity" if previous.get("prepared") is True else "start_identity")
    valid_anchor = (isinstance(anchor, (tuple, list)) and len(anchor) == 5
                    and all(isinstance(part, str) for part in anchor))
    start = bisect_left(eligible, tuple(anchor)) if valid_anchor else 0
    start = start % len(eligible) if eligible else 0
    next_index = start
    discovery = []
    for _ in range(len(eligible)):
        if len(discovery) >= remaining_slots:
            break
        key = eligible[next_index]
        next_index = (next_index + 1) % len(eligible)
        if key not in protected_set:
            discovery.append(key)

    cold_total = len(eligible) - len(protected)
    scanner_slots = rest_budget["scanner_batch_limit"]
    per_key = rest_budget["scanner_calls_per_instrument"]
    batches = rest_budget["batches_per_minute"]
    scanner_rate = scanner_slots * per_key * batches
    return {
        "schema": SCHEMA,
        "eligible": len(eligible),
        "eligible_by_family": dict(Counter(key[1] for key in eligible)),
        "stream_slots": slots,
        "trade_connections_for_concurrent_coverage": ((len(eligible) + slots - 1) // slots
                                                      if slots else None),
        "priority": protected,
        "discovery": tuple(discovery),
        "previous_targets": previous_targets,
        "start_identity": eligible[start] if eligible else None,
        "next_identity": eligible[next_index] if eligible else None,
        "nominal_discovery_cycles": ((cold_total + remaining_slots - 1) // remaining_slots
                                     if remaining_slots else (None if cold_total else 0)),
        "rest_scanner_keys_per_minute": scanner_slots * batches,
        "nominal_rest_round_seconds": ((60 * len(eligible) * per_key + scanner_rate - 1) // scanner_rate
                                       if scanner_rate else None),
        "prepared": False,
    }


def stream_batches(plan, limit):
    keys = (*plan["priority"], *plan["discovery"])
    return tuple(keys[i:i + limit] for i in range(0, len(keys), limit))


def coverage_feasibility(coverage, *, cadence_seconds, freshness_seconds, window_minutes, required_samples):
    """Compute upper bounds for a strategy that needs a full REST read per sample."""
    cycles = coverage["nominal_discovery_cycles"]
    minimum_rotation = cycles * cadence_seconds if cycles is not None else None
    full_reads_per_minute = coverage["rest_scanner_keys_per_minute"]
    eligible = coverage["eligible"]
    per_key_samples = (full_reads_per_minute * window_minutes) // eligible if eligible else 0
    return {"dispatch_interval_seconds": cadence_seconds, "best_case_rotation_seconds": minimum_rotation,
            "native_data_freshness_seconds": freshness_seconds,
            "rotation_within_freshness": minimum_rotation is not None and minimum_rotation <= freshness_seconds,
            "rest_max_samples_per_key_in_signal_window": per_key_samples,
            "signal_required_samples": required_samples, "signal_window_minutes": window_minutes,
            "rest_full_signal_window_possible": per_key_samples >= required_samples}


def follow_fresh_discovery(active_plan, coverage, states, *, previous=()):
    """Reuse one COLD read only for an exact current-catalog key, never a grant.

    ``previous`` is the preceding acknowledged slice filtered against the
    current eligible set by plan_stream_coverage. The owner-wide recent stream
    can still include keys not in today's scanner scope.
    """
    if not active_plan or not active_plan["cold"]:
        return
    cold = active_plan["cold"][0]
    scopes = active_plan["read_scopes"]
    scope = next((item for item in scopes if tuple(item["request"]) == tuple(cold)), None)
    if not scope or scope["priority"] != "DISCOVERY":
        return
    original = tuple(scope["identity"])
    if (original not in coverage["priority"] or states.get(original) == "TRADE_FRESH"
            or original in map(tuple, active_plan["next_iol_subscriptions"])):
        return
    reserved = set(coverage["priority"])
    reserved.update(tuple(row["identity"]) for row in active_plan.get("iol_family_rechecks", ()))
    already_planned = {tuple(item) for name in ("warm", "pinned", "opening_identities")
                       for item in active_plan[name]}
    # Other funded reads may be outside the WARM basket. Dispatch stores
    # outcomes by the three-field request, so a different currency/venue on
    # the same request must not replace the cold slot and collapse a receipt.
    already_planned.update(tuple(row["request"]) for row in scopes)
    # Each source was derived from the exact current scanner catalogue.
    # ``iol_ws_not_selected`` is bound by trace_plan to that exact request/key.
    eligible = set(map(tuple, coverage["discovery"])) | set(map(tuple, previous))
    eligible.update(tuple(row["identity"]) for row in active_plan.get("iol_ws_not_selected", ()))
    for identity, state in states.items():
        if state != "TRADE_FRESH" or identity not in eligible or identity in reserved:
            continue
        request = (identity[0], identity[1], identity[4])
        if request in already_planned:
            continue
        scope.update(request=request, identity=identity)
        scope.pop("catalog_digest", None)
        if "iol_ws_not_selected" in active_plan:
            active_plan["iol_ws_not_selected"] = [row for row in active_plan["iol_ws_not_selected"]
                                                  if tuple(row["identity"]) != identity]
        active_plan["cold"] = [request, *active_plan["cold"][1:]]
        if identity not in coverage["discovery"]:
            coverage["priority"] = tuple(identity if key == original else key for key in coverage["priority"])
        if active_plan.get("iol_adaptive_batch"):
            observations = active_plan.get("iol_signal_observation", ())
            assign_signal_observations(active_plan, (*observations, request))
        coverage["rest_followed_trade"] = identity
        return cold, request


def current_trade_receipts(rows, *, at, max_age_seconds):
    """Summarize observed data separately from planned or scheduled keys."""
    captured_at = stamp(at)
    statuses = {}
    by_family = defaultdict(Counter)
    seen = []
    for row in rows:
        key = tuple(row["identity"])
        state = row["state"]
        if state == "TRADE_OBSERVED":
            try:
                age = (captured_at - stamp(row["trade_at"])).total_seconds()
            except (KeyError, TypeError, ValueError, OverflowError):
                state = "TRADE_CLOCK_UNVERIFIED"
            else:
                state = "TRADE_FRESH" if 0 <= age <= max_age_seconds else "TRADE_OUTSIDE_WINDOW"
        statuses[key] = state
        by_family[key[1]][state] += 1
        seen.append({"identity": key, "state": state, "trade_at": row.get("trade_at")})
    return statuses, {"observed_at": captured_at.isoformat(), "by_state": dict(Counter(statuses.values())),
                      "by_family": {family: dict(counts) for family, counts in by_family.items()},
                      "per_identity": seen}


def book_followup(trade_received_at, book_at, captured_at):
    result = {"book_at": book_at, "captured_at": captured_at, "trade_to_capture_seconds": None}
    if trade_received_at and book_at and captured_at:
        try:
            latency = (stamp(captured_at) - stamp(trade_received_at)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return result
        if latency >= 0:
            result["trade_to_capture_seconds"] = round(latency, 3)
    return result


class SampledTradeCoverage:
    """Follow the scanner's sampled equity trades to their exact fresh REST pair.

    A scope starts at the first successful sample, including after restarts.
    The event clock floor prevents counting an event carried over from an
    earlier scope. Every receipt carries its cycle deltas and scope totals.
    """

    # Keep the same upper bound as the Gateway's in-memory latency sample.
    MAX_EVENTS = 2048
    DELTAS = ("new_events", "new_when_no_slot", "confirmed", "expired_without_pair",
              "mature_expired_without_pair", "overflow_samples")

    def __init__(self):
        self.generation = self.started = self.last_cut = None
        self.sequence = 0
        self.scope_id = None
        self.totals = dict.fromkeys(self.DELTAS, 0)
        self.events = {}

    def _expire(self, at, receipt):
        for event, (mature, paired) in list(self.events.items()):
            if (at - event[1]).total_seconds() > FRESH_SECONDS:
                del self.events[event]
                receipt["expired_without_pair"] += int(not paired)
                receipt["mature_expired_without_pair"] += int(mature and not paired)

    def update(self, rows, pairs, *, sampled_at, finished_at, generation, no_slot, prior_confirmed):
        cut = stamp(finished_at)
        sampled = stamp(sampled_at) if sampled_at is not None else None
        continuous = (generation is not None and generation == self.generation and sampled is not None
                      and self.last_cut is not None and self.last_cut <= sampled <= cut
                      and (sampled - self.last_cut).total_seconds() <= FRESH_SECONDS)
        discarded = 0
        closed = {}
        if not continuous:
            discarded = sum(not paired for mature, paired in self.events.values())
            if self.scope_id:
                # A disconnect can be the last witness for the previous scope.
                # Unresolved events belong to that scope, not the new series.
                closed["closed_scope"] = {"scope_id": self.scope_id, "scope_generation": self.generation,
                                          "scope_started_at": self.started.isoformat(), "scope_cycle": self.sequence,
                                          "scope_totals": {**self.totals, "pending": discarded}}
            self.events.clear()
            self.generation, self.started = generation, sampled
            self.scope_id = None
            self.totals = dict.fromkeys(self.DELTAS, 0)
            self.sequence = 0
        self.last_cut = cut
        if generation is None or sampled is None or sampled > cut:
            self.generation = None
            return {"status": "UNAVAILABLE", "untracked_on_reset": discarded, **closed}

        # A busy database may defer an optional cycle receipt. Gaps in this
        # sequence distinguish missing evidence from zero observed events.
        if self.scope_id is None:
            self.scope_id = uuid4().hex
        self.sequence += 1
        receipt = {"status": "OBSERVED", "scope_started_at": self.started.isoformat(), "scope_cycle": self.sequence,
                   "scope_id": self.scope_id, "scope_generation": self.generation,
                   **dict.fromkeys(self.DELTAS, 0), "untracked_on_reset": discarded, **closed}
        # A trade already stale before the batch cannot acquire a fresh pair
        # in this batch. Release its slot before applying the memory bound.
        self._expire(sampled, receipt)
        # Use the same native-clock check as selection. A trade and book can
        # confirm only the three equity families supported by paired_sample.
        for row in rows:
            if not stream_priorities((row,), at=sampled):
                continue
            identity, trade = tuple(row["identity"]), stamp(row["trade_at"])
            if identity[1] not in EQUITY_FAMILIES or trade < self.started:
                continue
            event = identity, trade
            mature = row.get("scalping_span") is True
            if event in self.events:
                old_mature, paired = self.events[event]
                self.events[event] = old_mature or mature, paired
            elif identity in prior_confirmed and trade <= prior_confirmed[identity][0]:
                continue  # This sample preceded or matched a prior confirmation.
            elif len(self.events) < self.MAX_EVENTS:
                self.events[event] = mature, False
                receipt["new_events"] += 1
                receipt["new_when_no_slot"] += int(no_slot is True)
            else:
                receipt["overflow_samples"] += 1

        # pairs have passed paired_sample's identity, event/book clock, depth
        # and price checks. Match the exact native event, even if a newer one
        # exists for the same instrument during this cycle.
        for identity, trade, book, received, owner in pairs:
            event = tuple(identity), stamp(trade)
            if owner == generation and event in self.events and not self.events[event][1]:
                self.events[event] = self.events[event][0], True
                receipt["confirmed"] += 1
        if cut > sampled:
            self._expire(cut, receipt)
        receipt["pending"] = sum(not paired for mature, paired in self.events.values())
        for name in self.DELTAS:
            self.totals[name] += receipt[name]
        # This is a balance at the cut. Summing it would count pending events
        # repeatedly whenever the corresponding pair is still outstanding.
        receipt["scope_totals"] = {**self.totals, "pending": receipt["pending"]}
        if receipt["overflow_samples"]:
            receipt["status"] = "PARTIAL"
        return receipt
