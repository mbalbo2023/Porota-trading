"""Authority-neutral, read-only selection measurement projection.

The caller provides a complete, already computed observation plan. This
module neither selects instruments nor publishes, retains, opens files or
acquires observations. The PAPER owner uses this projection without
importing each other's runtime or granting entry authority.
"""
from collections import Counter
from heapq import nlargest

from bs_instrument_contracts import FAMILIES, family_name
from .routing import strategy_route

# Two dashboard pages per plan retain concrete examples while the totals cover every row.
DETAIL_ROWS = 20
FIELDS = ("evaluated", "eligible", "tradeable", "hot", "warm", "exit_priority", "signal_evaluated", "signals")
SAMPLE_FIELDS = ("identity", "state", "strategy", "rank", "tradeability_score", "capacity_rejection",
                 "prospective_hot", "exit_priority", "rejection_reason", "strategy_source_at",
                 "last_useful_observation_at", "book_at", "selected_at", "promoted_at", "demoted_at", "warmup_progress")


def _sample(row):
    return {**{field: row[field] for field in SAMPLE_FIELDS if field in row}, "identity": list(row["identity"])}


def selection_measurements(report):
    """Count distinct full identities across plans without treating two strategies as two contracts."""
    identities = {}
    plans = {}
    for name, plan in report["engines"].items():
        telemetry = plan.get("telemetry")
        if not isinstance(telemetry, list):
            continue
        selected = {tuple(k) for k in plan.get("selected", ())}
        opened = {tuple(k) for k in plan.get("opened_priority", ())}
        reasons = Counter()
        examples, revisit, cadence = [], [], []
        excluded = rows_with_signal = 0
        for row in telemetry:
            key = tuple(row["identity"])
            if len(key) != 5:
                continue
            gates = row.get("pipeline") or {}
            native = row.get("native_signal") or {}
            signal_evaluated = native.get("status") == "OBSERVED_NATIVE_SIGNAL"
            flags = (True, gates.get("STRATEGY_ELIGIBLE") is True, gates.get("TRADEABLE") is True,
                     row.get("prospective_hot", row.get("state") == "HOT" and key not in opened),
                     row.get("state") == "WARM", key in opened, signal_evaluated,
                     signal_evaluated and native.get("action") in {"BUY", "BUY_CANDIDATE"})
            mask = identities.get(key, 0)
            for i, flag in enumerate(flags):
                if flag:
                    mask |= 1 << i
            identities[key] = mask
            rows_with_signal += int(gates.get("SIGNAL_READY") is True)
            codes = row.get("rejection_reason") or ()
            if codes:
                reasons.update(codes)
                excluded += 1
                if len(examples) < DETAIL_ROWS:
                    examples.append(_sample(row))
            if key in selected or key in opened:
                if type(row.get("achieved_revisit_seconds")) in (int, float):
                    revisit.append(row["achieved_revisit_seconds"])
                if type(row.get("revisit_seconds")) in (int, float):
                    cadence.append(row["revisit_seconds"])
        transitions = nlargest(5, (row for row in telemetry if row.get("promoted_at") or row.get("demoted_at")),
                               key=lambda row: max(row.get("promoted_at") or "", row.get("demoted_at") or ""))
        plans[name] = {"evaluated": len(telemetry), "retained": len(selected | opened),
                       "with_reasons": excluded, "reason_counts": dict(reasons),
                       "exclusion_examples": examples, "event_examples": [_sample(row) for row in transitions],
                       "signal_ready": rows_with_signal,
                       "revisit_planned_range": [min(cadence), max(cadence)] if cadence else None,
                       "revisit_measured_range": [min(revisit), max(revisit)] if revisit else None}
    missing_plans = sorted({"EQUITY_SPOT", "SCALPING"} - plans.keys())
    by_family = {family: dict.fromkeys(FIELDS, 0) for family in sorted(FAMILIES)}
    by_currency = {}
    for key, mask in identities.items():
        try:
            family = family_name(key[1])
        except ValueError:
            family = None
        fam = by_family.get(family)
        cur = by_currency.setdefault(key[3], dict.fromkeys(FIELDS, 0))
        for i, field in enumerate(FIELDS):
            if mask & (1 << i):
                if fam is not None:
                    fam[field] += 1
                cur[field] += 1
    families = []
    for family, counts in by_family.items():
        route = strategy_route(family)
        families.append({**{k: route.get(k) for k in ("family", "strategy", "engine", "lifecycle_owner",
                         "status", "strategy_status", "cadence_class", "cadence_seconds", "policy_version",
                         "source_authority", "deep_analysis_eligibility")},
                         **(dict.fromkeys(FIELDS) if missing_plans else counts), "entry_authority": False, "as_of": report["as_of"]})
    return {"schema": "rc6.live-selection-measurements.v1", "as_of": report["as_of"], "plans": plans,
            "by_currency": by_currency, "families": families, "missing_plans": missing_plans,
            "scope": "EXACT_IDENTITIES_IN_PLANNER_INPUT", "entry_authority": False}
