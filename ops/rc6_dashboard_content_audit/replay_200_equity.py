"""Reproduce Equity capacity at the 584 usable closes of read-only audit #200.

Off-host only. Run this file with the product candidate on PYTHONPATH and
pass the original rc6-wheel-49614927939.zip. Prints aggregates only. Never
connects to the trading ledger, requests a quote or produces admission data.
The funded and short scenarios are synthetic controls. #298 did not persist
the authenticated pre-dispatch receipt required in #299.
"""
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import sys
from zipfile import ZipFile

from rc6_dynamic_universe import iol_capacity as capacity
from rc6_dynamic_universe import iol_coverage as coverage
from rc6_dynamic_universe import iol_dispatch as dispatch
import rc6_iol_market_gateway as gateway

ARCHIVE = "8a5dfc80591dbffadbfb1934055bf6046baeb148eb4bd2165f0b749626eb7e97"
CANDIDATE = "875dd42f29edd7ea6ef1203983f2930178bcde9f"
PREDECESSOR = "741f9ff2228129bc6b6fef99d8cc7822830c8435"
SOURCE = {
    capacity: "1e4a8b09b2131146a66526a0db7dfd0585b82eea495afc1bdc55eba61c76efe8",
    coverage: "6714716c23ef757d61d239d71dd6aa59d175b72fb545ae644277d48b7e57bf1c",
    dispatch: "99606e476fd723b46f534203156ac10ed691ae68488303c9bce5b367870cc13b",
    gateway: "f54e9d0373bb9e4da3f6158b3c66f6784d297a92a3f5e18fe7dc865bcae62c08",
}


def load(path):
    if sha256(path.read_bytes()).hexdigest() != ARCHIVE:
        raise ValueError("Original #200 artifact required")
    for mod, signature in SOURCE.items():
        if sha256(Path(mod.__file__).read_bytes()).hexdigest() != signature:
            raise ValueError(f"Expected {mod.__name__} from {CANDIDATE}")
    with ZipFile(path) as archive:
        payload = json.loads(archive.read("inspect.json"))
    series = payload["chunks"][0]["report"]["capacity_series"]
    assert payload["postflight"]["orders"] == 0 and payload["read_only"] is True
    assert series["release"] == PREDECESSOR and series["complete"] is True
    assert len(series["raw"]) == 589
    return series["raw"]


def simulated_cycle(row, scenario):
    current = row["c"]
    budget = current["budget"]
    plan = row["budget_at_dispatch"]
    pairs = current["pairs"]
    if (scenario == "as_recorded" or row["hold"] != dispatch.DEFERRED
            or row["interrupted"] or not pairs or row["missing_service"]
            or not current["subscribed"] or not current["authenticated"]
            or not budget.get("exit_scope_sha256")
            or budget.get("uncached_exit_calls") != gateway.exit_wire_demand(plan["protected_positions"])
            or not row["total"] <= plan["dispatch_limit"] <= budget["scanner_batch_limit"]
            or row["total"] > plan["rolling_slots"]):
        return current

    # Use the reported whole-slot budget. The adverse control lacks exactly
    # one call to cover the planned batch. Only the sampled Equity pairs count.
    room = 3 * plan["rolling_slots"]
    scanner = room if scenario == "funded" else 3 * row["total"] - 1
    assert current["wire_attempts"] >= 3 * len(pairs)
    before = dict(
        provider="IOL_REST", authenticated=True, catalog_scope_state="CURRENT",
        trade_stream_state="SUBSCRIBED", session_generation=current["generation"],
        wire_usage=dict(scanner_asset_reuses_total=current.get("scanner_asset_reuses_total", 0)),
        rate_limited_attempts=current["rate_limited_attempts"],
        wire_attempts=current["wire_attempts"] - 3 * len(pairs),
        planned_exit_calls_per_minute=budget["uncached_exit_calls"],
        exit_wire_plan=dict(scope_sha256=budget["exit_scope_sha256"],
                            position_count=plan["protected_positions"],
                            uncached_calls=budget["uncached_exit_calls"],
                            protected_calls=budget["planned_exit_calls"]),
        wire_budget=dict(cooldown_seconds=0, capacity_per_minute=budget["calls_per_minute"],
                         reserved_auth=budget.get("planned_auth_calls", 1),
                         collector_slots_per_minute=budget.get("planned_collector_calls", 0),
                         available_non_exit=room, available_scanner=scanner))
    after = dict(before, wire_attempts=current["wire_attempts"], wire_budget=current["rate_control"])
    waits = [name.split("|") for name, n in row["unstarted"].items() for _ in range(n)]
    assert row["total"] == row["started"] + len(waits)
    if any(w[0] not in ("TRADE_REFRESH", "BEFORE_REST") for w in waits):
        return current

    # The archive omits non-pair identities, ordering and the reasons of reads
    # that started but produced no Equity pair. Use negative controls only.
    keys = [tuple(hit[0]) for hit in pairs]
    keys += [(f"LAB{i}", "BONOS", "BYMA", "ARS", "A-24HS") for i in range(row["total"] - len(pairs))]
    scopes = {}
    for i, key in enumerate(keys):
        priority = "WARM" if i < row["started"] else waits[i - row["started"]][3]
        scopes[key[0], key[1], key[4]] = dict(identity=key, priority=priority)
    if len(scopes) != row["total"]:
        return current
    cycle = dispatch.Dispatch(scopes, scopes, {}, current["generation"])
    end = row["finished_at"]
    for i, request in enumerate(scopes):
        if i < len(pairs):
            _, trade, book, seen, _ = pairs[i]
            cycle.record(request, end, "PAPER_ENTRY", "PAPER_BROKER_CALLED", read_started=True,
                         trade_at=trade, book_at=book, quote_at=seen, fresh_pair=True,
                         allow_new_openings=False)
        elif i < row["started"]:
            cycle.record(request, end, "QUOTE_READ", "IOL_TRADE_QUOTE_MISMATCH", read_started=True)
        else:
            stage, reason, _, _ = waits[i - row["started"]]
            cycle.record(request, end, stage, reason)
    outcomes = cycle.finish(end)
    coverage.scanner_turns(outcomes, {})
    scan = dict(source_sha="a" * 40, source_tree="b" * 40, complete=False,
                hold_reason=dispatch.DEFERRED, interrupted_before_dispatch=0, outcomes=outcomes,
                selected=dict(Counter(k[1] for k in keys)),
                reads_started=dict(Counter(k[1] for k in keys[:row["started"]])),
                fresh_pairs=dict(Counter(k[1] for k in keys[:len(pairs)])))
    result = capacity.cycle_evidence(after, pairs, budget, complete=False, owner_before=before, scan=scan)
    if "funded_dispatch" not in result:
        return current
    assert scenario == "funded"
    active = dict(iol_dispatch_limit=plan["dispatch_limit"], iol_rest_budget=budget)
    capacity._check_scan_binding(dict(paper_family_scan=scan, active_plan=active), result)
    assert all(current[k] == v for k, v in result.items() if k != "funded_dispatch")
    return dict(current, funded_dispatch=result["funded_dispatch"])


def study(rows, scenario):
    data = [simulated_cycle(row, scenario) if "c" in row else {} for row in rows]
    limits, reasons = Counter(), Counter()
    extra = changed = 0
    for idx, row in enumerate(rows):
        if idx < 2 or any("gap" in v for v in rows[idx - 2:idx + 1]):
            continue
        when = datetime.fromisoformat(row["finished_at"])
        result = capacity.safe_iol_capacity(data[idx - 2:idx + 1], as_of=when)
        limit = result["safe_limit"]
        reason = next(iter(result["reason_codes"]), "OK")
        if scenario != "funded":
            assert [limit, reason] == row["prior_result"]
        if limit != row["prior_result"][0]:
            assert scenario == "funded" and limit > 0 and row["prior_result"][0] == 0
            changed += 1
        limits[limit] += 1
        reasons[reason] += 1
        # A gross headroom sensitivity only. This does not account for
        # other reservations, signal readiness, plan intersection or risk.
        extra += int(limit > row["budget_at_dispatch"]["protected_positions"])
    assert sum(limits.values()) == 584
    return dict(scenario=scenario, histogram=dict(limits), reasons=dict(reasons),
                positive=584 - limits[0], above_all_protected=extra, changed=changed,
                simulated_receipts=sum("funded_dispatch" in c for c in data))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("Use python -B replay_200_equity.py ORIGINAL.zip with assertions enabled")
    source = load(Path(sys.argv[1]))
    runs = [study(source, s) for s in ("as_recorded", "funded", "one_call_short")]
    assert [r["positive"] for r in runs] == [239, 420, 239]
    assert [r["above_all_protected"] for r in runs] == [63, 104, 63]
    print(json.dumps(dict(mode="OFFLINE_SENSITIVITY", candidate=CANDIDATE, results=runs),
                     indent=2, sort_keys=True))
