"""A funded native turn cannot starve a pending equity observation."""
from datetime import datetime, timedelta, timezone
from copy import deepcopy

from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads, scanner_rotation


def fixture(*, due=True, protected=False, feasible=True, only_one=False, mature=False):
    at = datetime(2026, 12, 21, 14, 53, tzinfo=timezone.utc)
    fi1, fi2, equity, opened, cold = (
        ("AL30", "BONOS", "A-24HS"), ("T30D6", "LETRAS", "A-24HS"),
        ("GGAL", "ACCIONES", "A-24HS"), ("GD30", "BONOS", "A-24HS"),
        ("BMA", "ACCIONES", "A-24HS"))
    identities = {r: (r[0], r[1], "BYMA", "ARS", r[2])
                  for r in (fi1, fi2, equity, opened, cold)}
    stream = [dict(identity=identities[r], state="TRADE_OBSERVED",
                   trade_at=(at-timedelta(seconds=1)).isoformat(),
                   received_at=(at-timedelta(milliseconds=100)).isoformat())
              for r in (fi1, fi2, equity)]
    if mature:
        stream[-1]["scalping_span"] = True
    pinned = [opened] if protected else []
    discovery = [cold] if protected else []
    symbols = (*pinned, fi1, *([] if only_one else [fi2]), *discovery)
    plan = dict(cold=discovery, pinned=pinned, opening_identities=[*pinned, fi1, fi2],
                warm_slots=1 if only_one else 2, feasible=feasible,
                iol_adaptive_batch={"requested_discovery": int(protected)},
                iol_read_rotation={"generation": "session", "last_native_family": "BONOS",
                                   "equity_due": due, "lanes": {}})
    return at, symbols, plan, identities, pinned, stream, (fi1, fi2, equity, opened, cold)


def run(f):
    at, symbols, plan, identities, pinned, stream, keys = f
    selected = prioritize_ws_reads(symbols, plan, identities, pinned, stream, at=at)
    return selected, plan, keys


def test_due_equity_can_use_one_unprotected_multislot_turn_without_expansion():
    f = fixture(protected=True)
    chosen, plan, (fi1, fi2, equity, opened, cold) = run(f)
    assert len(chosen) == len(f[1]) == 4
    assert set(chosen) == {fi2, equity, opened, cold}
    assert tuple(plan["iol_specialized_turn"]["planned"]) == fi2
    assert plan["iol_equity_fair_turn"] == equity
    assert plan["iol_signal_observation"] == [equity]
    # The repair grants observation only, retaining original entry and signal budgets.
    assert equity not in plan["opening_identities"]
    assert equity not in plan["iol_recurring_turns"]
    assert plan["iol_signal_budget"]["slots"] == 2
    assert plan["iol_signal_budget"]["recurring"] == 1
    assert plan["iol_signal_budget"]["equity_hot"] == 0
    assert next(row["priority"] for row in plan["read_scopes"] if row["request"] == opened) == "OPENED_CRITICAL"
    assert next(row["priority"] for row in plan["read_scopes"] if row["request"] == cold) == "DISCOVERY"


def test_native_rotation_is_unchanged_without_equity_due_or_fresh_equity():
    chosen, plan, (fi1, fi2, equity, opened, cold) = run(fixture(due=False))
    assert set(chosen) == {fi1, fi2}
    f = fixture()
    f[5].pop()  # no fresh equity receipt
    chosen, plan, _ = run(f)
    assert set(chosen) == {fi1, fi2}
    assert "iol_equity_fair_turn" not in plan


def test_mature_equity_already_served_no_second_forced_turn():
    chosen, plan, (fi1, fi2, equity, opened, cold) = run(fixture(mature=True))
    assert len(chosen) == 2 and equity in chosen
    assert plan["iol_mature_turn"] == equity
    assert "iol_equity_fair_turn" not in plan


def test_single_slot_existing_fair_rotation_and_unserviceable_guard():
    chosen, plan, (_, _, equity, _, _) = run(fixture(only_one=True))
    assert chosen == (equity,)
    chosen, plan, (fi1, fi2, equity, _, _) = run(fixture(feasible=False))
    assert set(chosen) == {fi1, fi2}
    assert "iol_equity_fair_turn" not in plan


def test_fair_turn_consumed_only_after_a_real_started_read():
    at, symbols, plan, identities, pinned, stream, keys = fixture()
    chosen, plan, (fi1, fi2, equity, _, _) = run((at, symbols, plan, identities, pinned, stream, keys))
    row = dict(identity=identities[equity], request=equity, priority="WARM",
               read_started=False, stage="BEFORE_REST")
    previous = dict(active_plan=deepcopy(plan), paper_family_scan={"outcomes": [row]})
    assert scanner_rotation(previous, "session")["equity_due"]
    row["read_started"] = True
    assert scanner_rotation(previous, "session")["equity_due"] is False
