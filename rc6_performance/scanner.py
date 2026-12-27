"""Capacity is distinct from contract readiness and from economic edge."""
from collections import Counter
import math
from dataclasses import dataclass
from datetime import timedelta

from .common import digest, stamp


@dataclass(frozen=True)
class ScanBudget:
    catalog_ready: int
    active: int
    slots: int
    cycle_seconds: float
    required_samples: int
    window_seconds: float
    success_fraction: float = 1.0

    def report(self):
        for value in (self.catalog_ready, self.active, self.slots, self.required_samples):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("INVALID_SCAN_BUDGET")
        if (self.active > self.catalog_ready or self.required_samples < 1 or
                not math.isfinite(self.cycle_seconds) or self.cycle_seconds <= 0 or
                not math.isfinite(self.window_seconds) or self.window_seconds <= 0 or
                not 0 <= self.success_fraction <= 1):
            raise ValueError("INVALID_SCAN_BUDGET")
        turns = math.ceil(self.active / self.slots) if self.slots and self.active else None
        revisit = turns * self.cycle_seconds if turns else None
        samples = math.floor(self.window_seconds / revisit * self.success_fraction) if revisit else 0
        feasible = self.active == 0 or samples >= self.required_samples
        maximum = math.floor(self.slots * self.window_seconds * self.success_fraction /
                             (self.cycle_seconds * self.required_samples))
        conservative = self.slots * math.floor(self.window_seconds * self.success_fraction /
                                               (self.cycle_seconds * self.required_samples))
        return {"status": "FEASIBLE" if feasible else "INFEASIBLE",
                "catalog_ready": self.catalog_ready, "active_observable_requested": self.active,
                "slots": self.slots, "cycle_seconds": self.cycle_seconds,
                "revisit_seconds": revisit, "required_samples": self.required_samples,
                "estimated_samples_per_window": samples, "window_seconds": self.window_seconds,
                "ideal_active_upper_bound": maximum,
                "conservative_active_limit": conservative,
                "usable_observations_per_second_upper_bound": self.slots * self.success_fraction / self.cycle_seconds,
                "full_cycle_turns": turns,
                "capacity_coverage_upper_bound": min(self.active, maximum) / self.catalog_ready if self.catalog_ready else 0,
                "observed_freshness": "NO_VERIFICADO",
                "assumption": "requests return distinct usable trades; observed coverage must be measured",
                "signal_ready": "NO_VERIFICADO", "economically_actionable": "NO_VERIFICADO"}

    def require_feasible(self):
        result = self.report()
        if result["status"] != "FEASIBLE":
            raise ValueError("SCANNER_INFEASIBLE")
        return result


def plan_active_universe(ranked_identities, budget):
    """Explicit ranked input; retain catalog, cap active size, do not rank on future returns."""
    report = budget.report()
    limit = min(budget.catalog_ready, report["conservative_active_limit"])
    active = list(dict.fromkeys(ranked_identities))[:limit]
    return {"active": active, "catalog_effect": "NONE", "ranking_authority": "CALLER_POINT_IN_TIME",
            "status": ScanBudget(budget.catalog_ready, len(active), budget.slots, budget.cycle_seconds,
                                 budget.required_samples, budget.window_seconds,
                                 budget.success_fraction).report()["status"]}


def sampling_plan(catalog, opened, focus, *, limit, cycle_seconds, required_samples,
                  window_seconds, now, cursor=0, previous=None, dispatch_limit=None,
                  continuity_scope=None, discovery_candidates=(), returning=(), active_requests=()):
    """Keep a warm basket for a whole window and reserve bounded cold discovery.

    Catalog order is the existing point-in-time family-balanced order. No return
    data or future quotes rank this basket. Open positions are always selected.
    All cursor/basket state fits in the existing cycle-metrics checkpoint.
    """
    catalog = list(dict.fromkeys(map(tuple, catalog)))
    opened = list(dict.fromkeys(map(tuple, opened)))
    available = set(catalog)
    configured_focus = [x for x in dict.fromkeys(map(tuple, focus)) if x in available]
    focus = [x for x in configured_focus if x not in opened]
    focus = focus[:min(len(focus), max(1, limit // 2), max(0, limit - len(opened)))]
    pinned = opened + focus
    pinned_set = set(pinned)
    pool = [x for x in catalog if x not in pinned_set]
    free = max(0, limit - len(pinned))
    cold_slots = 1 if len(pool) > free and free >= 2 else 0
    warm_slots = free - cold_slots
    budget = ScanBudget(len(pool), len(pool), warm_slots, cycle_seconds,
                        required_samples, window_seconds).report()
    cap = min(len(pool), budget["conservative_active_limit"])
    basket_policy = {"limit": limit, "slots": warm_slots, "samples": required_samples,
                     "window": window_seconds, "pinned": pinned}
    config = digest({**basket_policy, "cycle": cycle_seconds})
    old = previous or {}
    at = stamp(now)
    warm = [tuple(x) for x in old.get("warm", [])]
    # The adaptive scanner changes BOTH its funded slots and its measured
    # service time on each batch. Never carry a grant across a scope change.
    continuity = (digest({"scope": continuity_scope, "samples": required_samples,
                          "window": window_seconds, "pinned": pinned})
                  if continuity_scope is not None else None)
    retained = 0
    try:
        started = stamp(old["started_at"])
        # Service latency changes on each IOL measurement. Keep the existing
        # basket if the same policy can still fund all its members.
        prior_config = old.get("configuration_fingerprint")
        same_policy = (prior_config == config or
                       prior_config == digest({**basket_policy, "cycle": old["active_budget"]["cycle_seconds"]}))
        current = (started <= at < started + timedelta(seconds=window_seconds)
                   and len(set(warm)) == len(warm))
        if continuity is None:
            keep = current and same_policy and len(warm) == cap and set(warm) <= set(pool)
        else:
            keep = current and old.get("continuity_fingerprint") == continuity
    except (KeyError, ValueError, TypeError):
        keep = False
    start = int(old.get("basket_cursor", 0)) % max(1, len(pool))
    if keep and continuity is not None:
        # Rechecks can temporarily remove an identity. Only exact survivors
        # remain. A resize cannot extend the window or increase its budget.
        remaining = set(pool)
        warm = [req for req in warm if req in remaining]
        if len(warm) > cap and active_requests:
            # On contraction retain active exact series before idle names.
            active = set(active_requests)
            warm.sort(key=lambda req: req not in active)
        warm = warm[:cap]
        retained = len(warm)
        remaining.difference_update(warm)
        while len(warm) < cap:
            member = pool[start]
            start = (start + 1) % len(pool)
            if member in remaining:
                warm.append(member)
                remaining.remove(member)
    if not keep:
        warm = [pool[(start + i) % len(pool)] for i in range(cap)]
        started = at
        start = (start + cap) % max(1, len(pool))
    # A later, independently observed trade may replace an idle name.
    # A cursor deep in the catalog can leave an entire family absent.
    # In that case take an idle slot from a better represented family.
    # Never extend the window or evict an active series. Choose before
    # discovery so cold and warm stay disjoint.
    promoted = []
    if continuity is not None and returning and warm:
        protected = set(active_requests)
        used = pinned_set | set(warm)
        idle = {}
        counts = Counter(request[1] for request in warm)
        prior_count = retained
        for index, request in enumerate(warm):
            if request not in protected:
                idle.setdefault(request[1], []).append(index)
        for request in returning:
            if request in used or request not in available:
                continue
            family = request[1]
            donor = family if idle.get(family) else max(
                (k for k in idle if idle[k] and counts[k] > counts[family] + 1),
                key=counts.get, default=None)
            if donor is None:
                continue
            index = idle[donor].pop()
            counts[donor] -= 1
            counts[family] += 1
            if index < prior_count:
                retained -= 1
            warm[index] = request
            used.add(request)
            promoted.append(request)
    selected_pinned = pinned
    dispatch_cold, dispatch_warm = cold_slots, warm_slots
    if dispatch_limit is not None:
        # Keep the basket and its fingerprint stable while live wire room varies.
        selected_pinned = pinned[:dispatch_limit]
        dispatch_free = dispatch_limit - len(selected_pinned)
        dispatch_cold = min(cold_slots, max(0, dispatch_free - 1))
        dispatch_warm = min(warm_slots, dispatch_free - dispatch_cold)
    warm_cursor = int(old.get("warm_cursor", 0) if keep else cursor) % max(1, len(warm))
    hot = [warm[(warm_cursor + i) % len(warm)] for i in range(min(dispatch_warm, len(warm)))]
    warm_cursor = (warm_cursor + len(hot)) % max(1, len(warm))
    # Cold observations never gain opening authority until promoted to warm.
    cold, visited = [], 0
    cursor = int(cursor) % max(1, len(catalog))
    recurring = pinned_set | set(warm)
    # Spend the discovery turn on an exact, newly observed trade when
    # possible. An inactive symbol must not block the whole cold queue.
    fresh_cold = (set(discovery_candidates) & available) - recurring if dispatch_cold else set()
    while len(cold) < dispatch_cold and visited < len(catalog):
        item = catalog[(cursor + visited) % len(catalog)]
        visited += 1
        if item not in recurring and (not fresh_cold or item in fresh_cold):
            cold.append(item)
    active = ScanBudget(len(pool), len(warm), warm_slots, cycle_seconds,
                        required_samples, window_seconds).report()
    focus_feasible = bool(set(configured_focus) & set(pinned)) and math.floor(window_seconds / cycle_seconds) >= required_samples
    # Missing Spot PIT focus must not veto a budgeted basket from other
    # families. Exact Spot PIT and per-family entry gates remain downstream.
    feasible = active["status"] == "FEASIBLE" and (
        focus_feasible or (not configured_focus and bool(warm)))
    plan = {"schema": "rc6.active-sampling.v1", "warm": warm, "cold": cold,
            "pinned": pinned, "started_at": started.isoformat(), "basket_cursor": start,
            "warm_cursor": warm_cursor, "configuration_fingerprint": config,
            "active_budget": active, "full_catalog_budget": budget,
            "warm_slots": warm_slots, "cold_slots": cold_slots,
            "focus_feasible": focus_feasible, "feasible": feasible,
            "catalog_effect": "NONE", "basket_reused": keep,
            "opening_identities": pinned + warm if feasible else []}
    if continuity is not None:
        plan.update(continuity_fingerprint=continuity, warm_retained=retained)
        if promoted:
            plan["confirmed_warm"] = promoted
    advance = visited if cold else (0 if continuity is not None else len(hot))
    return tuple(selected_pinned + hot + cold), cursor, (cursor + advance) % max(1, len(catalog)), plan
