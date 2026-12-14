"""Regressions for #287. Scanner turns never grant a fill or change EXIT."""
from datetime import datetime, timedelta

import pytest

import bf_production_paper_observer as observer
from iol_rest_readonly_rc6 import IOLRestError
from rc6_dynamic_universe import iol_capacity
from rc6_dynamic_universe.iol_coverage import returning_pairs
from rc6_dynamic_universe.iol_dispatch import Dispatch, family_rechecks
from rc6_dynamic_universe.common import digest
from rc6_iol_market_gateway import _fi_book_rejection
from rc6_performance.scanner import sampling_plan
from tests.test_rc6_iol_exit_wire_capacity import adaptive_window
from tests.test_rc6_live_selection_dashboard import KEYS, OPEN, SOURCE, TREE, iol_capacity as capacity, make_live, publish


def test_lowest_batch_one_is_serviced_only_with_three_distinct_turns_and_reserve():
    cycles, owner = adaptive_window()
    for index, (row, count) in enumerate(zip(cycles, (1, 3, 9))):
        _, *clocks = row["pairs"][0]
        row["pairs"] = [[(f"A{index}{n}", "ACCIONES", "BYMA", "ARS", "A-24HS"), *clocks]
                        for n in range(count)]
    at = cycles[-1]["finished_at"]
    result = iol_capacity.paper_capacity(cycles, owner, cycles[-1]["budget"], as_of=at)
    assert result["safe_limit"] == 1
    assert result["observation"]["distinct_pairs_per_cycle"] == [1, 3, 9]
    assert result["observation"]["cohort_reserved"] == 10
    assert result["production_limit_modified"] is False
    cycles[1]["complete"] = False
    assert iol_capacity.safe_iol_capacity(cycles, as_of=at)["safe_limit"] == 0


@pytest.mark.parametrize("baskets", [
    (KEYS[:1], KEYS[1:2], KEYS[2:3]),  # no reserve
    (KEYS[:1], KEYS[:1], KEYS),       # two cycles rely on the same identity
    (KEYS[:1], [], KEYS),             # no service in middle
    (KEYS, KEYS, KEYS[:1]),           # safety failure, simulated below
])
def test_singleton_rejects_missing_diversity_service_or_rate_boundaries(baskets):
    limited = (0, 0, 1) if baskets[0] == KEYS else (0, 0, 0)
    assert capacity(baskets, limited)["safe_limit"] == 0


def test_bonds_consume_dispatch_but_not_equity_capacity(monkeypatch):
    keys = [(sym, "BONOS", "BYMA", "ARS", "A-24HS") for sym in ("T15E7", "T31Y7")]
    keys += [tuple(k) for k in KEYS]
    exact = {(k[0], k[1], k[4]): k for k in keys}
    opened = list(exact)[:2]
    target = keys[-1]
    engine = {"telemetry": [{"identity": target, "state": "WARM",
              "pipeline": {"TRADEABLE": True, "STRATEGY_ELIGIBLE": True}}], "selected": [target]}
    monkeypatch.setattr(iol_capacity, "_verified_shadow_engine", lambda *a: engine)
    for limit in (2, 3):
        plan = {"iol_rest_budget": {"scanner_batch_limit": limit}, "opening_identities": opened,
                "cold": [], "read_scopes": []}
        result, out = iol_capacity.prioritize_paper_equities(
            tuple(exact)[:limit], plan, exact, opened, capacity((KEYS[:1], KEYS[1:3], KEYS)), {}, as_of=OPEN)
        assert result[:2] == tuple(opened) and len(result) == limit
        assert out["iol_shadow_selection"]["pinned_equity_slots"] == 0
        assert out["iol_shadow_selection"]["promoted_slots"] == limit - 2
        assert out["opening_identities"] == opened


def test_recurrent_basket_repairs_missing_family_without_displacing_exit_active_or_cold():
    bonds = [(f"B{i}", "BONOS", "INMEDIATA") for i in range(20)]
    target = ("GGAL", "ACCIONES", "A-24HS")
    catalog = bonds + [target]
    def plan(limit, **options):
        return sampling_plan(catalog, [bonds[0]], (), limit=limit, cycle_seconds=30, required_samples=4,
                             window_seconds=120, now=OPEN, continuity_scope="same", **options)[-1]
    base = plan(6)
    assert target not in base["warm"]
    current = plan(6, previous=base, active_requests={target, bonds[4]}, returning=[target, target])
    assert current["confirmed_warm"] == [target]
    assert len(current["warm"]) == len(base["warm"]) == 4
    assert set(current["warm"]).isdisjoint(current["cold"] + current["pinned"])
    assert bonds[4] in current["warm"] and current["warm_retained"] == 3
    assert current["pinned"] == base["pinned"] and current["started_at"] == base["started_at"]
    smaller = plan(4, previous=current, active_requests={target, bonds[4]})
    assert set(smaller["warm"]) == {target, bonds[4]}
    blocked = plan(6, previous=base, returning=[target], active_requests=set(base["warm"]))
    assert blocked["warm"] == base["warm"] and target not in blocked["opening_identities"]


def test_returning_requires_both_prior_pair_and_newer_exact_authenticated_print():
    key = tuple(KEYS[1])
    last = OPEN - timedelta(seconds=20)
    prior = {key: (last, last)}
    tick = {"identity": key, "state": "TRADE_OBSERVED", "trade_at": OPEN, "received_at": OPEN}
    metrics = {"provider": "IOL_REST", "authenticated": True, "session_generation": "a"*64,
               "trade_stream_state": "SUBSCRIBED"}
    assert returning_pairs([tick, tick], prior, metrics, at=OPEN) == (key,)
    for bad in ({"identity": (*key[:4], "INMEDIATA")}, {"trade_at": last},
                {"received_at": OPEN + timedelta(seconds=1)}, {"trade_at": "bad"}):
        assert not returning_pairs([{**tick, **bad}], prior, metrics, at=OPEN)
    assert not returning_pairs([tick], {}, metrics, at=OPEN)
    assert not returning_pairs([tick], prior, dict(metrics, authenticated=False), at=OPEN)
    assert not returning_pairs([tick], prior, metrics, at=OPEN + timedelta(seconds=101))


def test_merv_recheck_expires_and_never_blocks_open_positions_or_other_variants():
    key = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    request = (key[0], key[1], key[4])
    catalog = {key: {"contract": "v1"}}
    plan = {"iol_family_rechecks": []}
    scopes = {request: {"identity": key, "catalog_digest": digest(catalog[key])}}
    dispatch = Dispatch([request], scopes, plan, "generation")
    dispatch.record(request, OPEN.isoformat(), "QUOTE_READ", "IOL_LOCAL_ETF_UNIT_UNVERIFIED", read_started=True)
    def waiting(at=OPEN, opened=(), generation="generation"):
        return family_rechecks(plan, catalog, opened, at=at, generation=generation, ttl=120)
    assert set(waiting()) == {key}
    assert not waiting(opened=[request]) and not waiting(generation="changed")
    assert not waiting(at=OPEN + timedelta(seconds=120))
    catalog[key]["contract"] = "v2"
    assert not waiting()


def test_iol_session_cooldown_and_safe_exit_error_projection():
    assert observer._cooldown_session_state("OPEN", iol=True) == "IOL_GATEWAY_REATTACH_PENDING"
    assert observer._cooldown_session_state("OPEN") == "BOOT_CALENDAR"
    assert _fi_book_rejection(ValueError("FI_IOL_GATEWAY_BOOK_STALE")) == "IOL_FI_BOOK_STALE"
    error = ValueError("FI_IOL_GATEWAY_BOOK_DEPTH_OR_CLOCK_UNVERIFIED")
    error.__cause__ = IOLRestError("IOL_MARKET_CLOCK_IN_FUTURE")
    assert _fi_book_rejection(error) == "IOL_FI_MARKET_CLOCK_IN_FUTURE"
    assert _fi_book_rejection(ValueError("private data")) == "IOL_FI_BOOK_RECEIPT_UNVERIFIED"


def test_live_metrics_require_current_worker_without_certifying_cold_archive(tmp_path, monkeypatch):
    from scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return OPEN
    ns = {"__name__": "metrics_test"}
    exec(compile(CONTAINER_PROBE, "<rc6-metrics>", "exec"), ns)
    ns["datetime"] = Clock
    monkeypatch.setenv("POROTA_BUILD_SHA", SOURCE)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    publish(tmp_path, make_live(capacity()))
    measure = ns["live_selection_metrics"]
    worker = {"pid_alive": True, "started_at": (OPEN - timedelta(seconds=60)).isoformat()}
    assert measure(tmp_path, worker, SOURCE, TREE)["state"] == "LIVE_SELECTION"
    assert measure(tmp_path, worker, SOURCE, "f" * 40)["state"] == "NO_VERIFICADO"
    worker["started_at"] = (OPEN + timedelta(seconds=1)).isoformat()
    assert measure(tmp_path, worker, SOURCE, TREE)["state"] == "NO_VERIFICADO"


def test_exact_session_planner_recovers_funded_acciones_after_cursor_passed_them(tmp_path, monkeypatch):
    import json
    from be_paper_engine import PaperStore

    store = PaperStore(tmp_path / "scanner.db")
    target = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
    req = ("GGAL", "ACCIONES", "A-24HS")
    keys = [target] + [(f"B{n}", "BONOS", "BYMA", "ARS", "A-24HS") for n in range(900)]
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *a, **kw: keys)
    monkeypatch.setattr(observer, "now_iso", OPEN.isoformat)
    monkeypatch.setattr(observer, "INTERVAL", 30)
    owner = {"provider": "IOL_REST", "authenticated": True, "session_generation": "a" * 64,
             "trade_stream_state": "SUBSCRIBED", "wire_budget": {"rate_mode": "AUTO",
             "capacity_per_minute": 120, "available_scanner": 50, "reserved_auth": 1}}
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,cursor_after,detail)")
        db.execute("INSERT INTO universe_cycle_metrics VALUES(1,0,?)",
                   (json.dumps({"active_plan": {"basket_cursor": 10}}),))
    tick = {"identity": target, "state": "TRADE_OBSERVED", "trade_at": OPEN, "received_at": OPEN}
    old = OPEN - timedelta(seconds=30)
    def observe(confirmed):
        return observer._cycle_plan(store, iol=True, iol_metrics=owner, iol_trades=[tick],
                                    iol_confirmed=confirmed)[-1]
    first = observe({})
    assert req not in first["opening_identities"]
    plan = observe({target: (old, old)})
    assert req in plan["confirmed_warm"] and req in plan["iol_recurring_turns"]
    assert plan["iol_dispatch_limit"] == first["iol_dispatch_limit"]
    for confirmed in (False, True):
        entry = observer._scanner_quote_entry_options(
            req, focus={"matched": [req]}, feasibility={"active_plan": plan, "feasible": True},
            confirmed_pair=confirmed, cedear_window=(True, ""))
        assert entry["allow_new_openings"] is confirmed
