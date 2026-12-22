"""Scanner regression cases for measured service, rotation and linked observations."""
from datetime import datetime, timedelta, timezone
import json

import pytest

import bf_production_paper_observer as scanner
from rc6_dynamic_universe import iol_capacity
from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads, scanner_rotation
from rc6_dynamic_universe.iol_dispatch import DEFERRED, DOLLAR_VENUE_ERROR


AT = datetime(2026, 12, 15, 15, tzinfo=timezone.utc)
GEN = "a" * 64
OWNER = dict(session_generation=GEN, provider="IOL_REST", authenticated=True,
             trade_stream_state="SUBSCRIBED", rate_limited_attempts=0)


def _receipt():
    old = dict(at=(AT - timedelta(seconds=40)).isoformat(), owner=GEN,
               entry_work_ms=dict(n=5, total=20000, p95=12000))
    return dict(active_plan={"iol_adaptive_batch": {"recent_service": [old]}},
                iol_capacity_cycle=dict(generation=GEN, authenticated=True, subscribed=True,
                                        rate_limited_attempts=0),
                paper_family_scan=dict(hold_reason=DEFERRED),
                iol_scan_timings_ms=dict(generation=GEN, measured_at=AT.isoformat(),
                    readiness=3000, dispatch_setup=4000, stages={
                        "dispatched_key_ms": {"p95": 1000},
                        "position_work_ms": dict(n=1, total=1000, p95=1000)}))


def test_single_position_round_does_not_inflate_next_entry_budget_or_repeat_one_slow_tail():
    receipt = _receipt()
    samples = scanner._iol_service_history(OWNER, receipt, AT)
    wire, setup = scanner._iol_batch_service(OWNER, receipt, AT, .2, 3, 500, samples=samples)
    service, window, costs = scanner._iol_service_window(30, setup, wire, 1, samples)
    assert setup == 4 and service == 4 and costs["position_ms_per_key"] == 1000
    # One protected key plus four ordinary reads and one 8s tail fit in 30s.
    assert window == 5 and costs["local_tail_ms"] == 8000
    assert 4 + 1 + 4 * service + 8 <= 30 < 4 + 1 + 5 * service + 8
    service, window, _ = scanner._iol_service_window(30, setup, 8, 1, samples)
    assert service == 8 and window == 2
    assert scanner._iol_service_window(30, 31, wire, 1, samples)[1] == 0


@pytest.mark.parametrize("change", [dict(session_generation="b" * 64), dict(rate_limited_attempts=1),
                                    dict(authenticated=False), dict(trade_stream_state="UNVERIFIED")])
def test_service_history_never_carries_an_old_or_untrusted_timing(change):
    receipt = _receipt()
    assert not scanner._iol_service_history({**OWNER, **change}, receipt, AT)
    assert not scanner._iol_service_history(OWNER, receipt, AT - timedelta(seconds=1))
    assert not scanner._iol_service_history(OWNER, receipt, AT + timedelta(seconds=121))
    assert len(scanner._iol_service_history(OWNER, receipt, AT + timedelta(seconds=100))) == 1
    receipt["paper_family_scan"]["hold_reason"] = "IOL_HTTP_401"
    assert not scanner._iol_service_history(OWNER, receipt, AT)
    receipt["paper_family_scan"]["hold_reason"] = None
    receipt["iol_scan_timings_ms"]["stages"]["position_work_ms"]["n"] = False
    assert not scanner._iol_service_history(OWNER, receipt, AT)


HELD = ("HELD", "BONOS", "A-24HS")
COLD = ("COLD", "CEDEARS", "A-24HS")
PARENT = ("PARENT", "ACCIONES", "INMEDIATA")
SERIES = ("SERIES", "OPCIONES", "INMEDIATA")
OTHER = ("OTHER", "BONOS", "A-24HS")
LOCAL = ("LOCAL", "ACCIONES", "A-24HS")
DOLLAR = ("DOLLAR", "ACCIONES", "A-24HS")
KEYS = {r: (*r[:2], "BYMA", "USD_MEP" if r == DOLLAR else "ARS", r[2])
        for r in (HELD, COLD, PARENT, SERIES, OTHER, LOCAL, DOLLAR)}


def _batch(current, *, free=1, rotation=None, confirmed=None, returning=(), parents=None):
    plan = dict(pinned=[HELD], cold=[COLD], opening_identities=[HELD], warm_slots=free,
                feasible=True, iol_read_rotation=rotation or {"generation": GEN},
                iol_adaptive_batch=dict(dispatch_limit=free+2, requested_discovery=1),
                iol_rest_budget=dict(scanner_batch_limit=free+2))
    ticks = [dict(identity=KEYS[k], state="TRADE_OBSERVED", trade_at=AT, received_at=AT)
             for k in current]
    selected = prioritize_ws_reads((HELD, COLD, *current[:free]), plan, KEYS, [HELD], ticks, at=AT,
        option_underlyings={SERIES: PARENT} if parents is None else parents,
        confirmed=confirmed, returning=returning)
    assert selected[:2] == (HELD, COLD) and len(selected) == free + 2
    assert plan["opening_identities"] == [HELD] and plan["iol_signal_budget"]["slots"] == free
    return selected, plan


def _rotate(plan, request, *, fresh=True, owner=GEN):
    row = dict(request=request, identity=KEYS[request], at=(AT - timedelta(seconds=5)).isoformat(),
               priority="WARM", read_started=True, fresh_pair=fresh, reason=None if fresh else DOLLAR_VENUE_ERROR)
    receipt = dict(active_plan=plan, paper_family_scan=dict(outcomes=[row], hold_reason=None),
                   iol_capacity_cycle=dict(generation=GEN, authenticated=True, subscribed=True,
                                           pairs=[row] if fresh else []))
    return scanner_rotation(json.loads(json.dumps(receipt)), owner)


def test_funded_parent_then_series_stay_ahead_of_shared_paper_ranking(monkeypatch):
    selected, plan = _batch([LOCAL, PARENT, SERIES], free=2)
    assert selected == (HELD, COLD, PARENT, SERIES)
    assert plan["iol_specialized_turn"]["then"] == SERIES
    assert scanner._iol_activity_order(selected, plan, [dict(identity=KEYS[LOCAL])])[0][:3] == (
        HELD, PARENT, SERIES)
    engine = {"telemetry": [dict(identity=KEYS[LOCAL], state="WARM",
              entry_authority=False, exit_priority=False,
              pipeline=dict(TRADEABLE=True, STRATEGY_ELIGIBLE=True))], "selected": [KEYS[LOCAL]]}
    monkeypatch.setattr(iol_capacity, "_verified_paper_engine", lambda *args: engine)
    cap = dict(reason_codes=[], status=iol_capacity.CAPACITY_STATUS, mode="PRODUCTION_PAPER", safe_limit=2,
               measured_identities=[KEYS[LOCAL]], evidence_digest=GEN)
    after, p = iol_capacity.prioritize_paper_equities(selected, plan, KEYS, [HELD], cap, {}, as_of=AT)
    assert set(after) == set(selected) and p["iol_paper_selection"]["promoted_slots"] == 0
    assert p["iol_paper_selection"]["eligible_candidates"] == 1
    assert p["iol_specialized_turn"]["then"] == SERIES
    result = scanner._scanner_quote_entry_options(SERIES, focus={"matched": []},
        feasibility={"active_plan": plan, "feasible": True}, confirmed_pair=False, cedear_window=(True, ""))
    assert not result["allow_new_openings"]


def test_one_ordinary_slot_revisits_option_only_with_exact_fresh_parent_and_current_trade():
    selected, plan = _batch([PARENT, SERIES])
    assert selected[-1] == PARENT and "then" not in plan["iol_specialized_turn"]
    prior = AT - timedelta(seconds=5)
    confirmed = {KEYS[PARENT]: (prior, prior)}
    def resume(**options):
        return _batch([LOCAL, OTHER, PARENT, SERIES], rotation=_rotate(plan, PARENT), **options)[0][-1]
    assert resume(confirmed=confirmed) == SERIES
    assert resume(confirmed={}) != SERIES
    assert resume(confirmed=confirmed, parents={SERIES: LOCAL}) != SERIES
    assert resume(confirmed={KEYS[PARENT]: (prior - timedelta(seconds=121), prior)}) != SERIES
    assert "prepared_option" not in _rotate(plan, PARENT, owner="b" * 64)
    assert "prepared_option" not in _rotate(plan, PARENT, fresh=False)
    next_read, _ = _batch([LOCAL, OTHER, PARENT], rotation=_rotate(plan, PARENT), confirmed=confirmed)
    assert SERIES not in next_read


def test_recovery_favors_a_new_print_on_a_prior_pair_and_otherwise_avoids_unproved_dollars_once():
    rot = _rotate({"iol_read_rotation": {"generation": GEN}}, DOLLAR, fresh=False)
    selected, plan = _batch([DOLLAR, LOCAL], rotation=rot)
    assert selected[-1] == LOCAL and "equity_gap" not in _rotate(plan, LOCAL, fresh=False)
    selected, plan = _batch([LOCAL, DOLLAR], rotation=rot, returning=[DOLLAR])
    assert selected[-1] == DOLLAR and plan["iol_pair_revisit"]["returning"]
    selected, plan = _batch([OTHER, LOCAL], rotation=rot, returning=[LOCAL])
    assert selected[-1] == OTHER and "iol_pair_revisit" not in plan
