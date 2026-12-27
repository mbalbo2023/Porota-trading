from rc6_dynamic_universe.iol_coverage import (
    SampledTradeCoverage, book_followup, coverage_feasibility, current_trade_receipts, plan_stream_coverage, stream_batches,
)


def key(index, family="ACCIONES"):
    return f"S{index:03d}", family, "BYMA", "ARS", "INMEDIATA"


BUDGET = {"scanner_batch_limit": 12, "scanner_calls_per_instrument": 3, "batches_per_minute": 1}


def test_funded_discovery_precedes_ordinary_reads_but_preserves_exit_mature_and_signal_turns():
    from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads

    at = "2026-12-14T14:00:00+00:00"
    exact = {(k[0], k[1], k[4]): k for k in map(key, range(5))}
    opened, recurring, mature, hot, cold = exact
    trades = [{"identity": exact[request], "state": "TRADE_OBSERVED", "trade_at": at,
               "received_at": at, "quote_at": at, "spread_bps": 12, "scalping_span": request == mature}
              for request in (recurring, mature, hot)]
    plan = {"pinned": [opened], "cold": [cold], "opening_identities": [opened, recurring],
            "warm_slots": 1, "feasible": True,
            "iol_adaptive_batch": {"dispatch_limit": len(exact), "requested_discovery": 1}}
    chosen = prioritize_ws_reads(tuple(exact), plan, exact, [opened], trades, at=at)
    assert chosen == (opened, mature, cold, recurring, hot)
    assert [scope["request"] for scope in plan["read_scopes"]] == list(chosen)
    assert plan["read_scopes"][2]["priority"] == "DISCOVERY"
    assert plan["iol_recurring_turns"] == [recurring]
    assert plan["iol_signal_observation"] == [mature, hot]
    assert plan["iol_signal_budget"]["slots"] == 1


def test_funded_discovery_tracks_the_replacement_and_does_not_resurrect_a_missing_turn():
    from rc6_dynamic_universe.iol_coverage import follow_fresh_discovery, prioritize_funded_discovery

    exact = {(k[0], k[1], k[4]): k for k in map(key, range(5))}
    opened, hot, cold, pending, observed = exact
    coverage = {"priority": (exact[hot], exact[cold]), "discovery": (exact[pending], exact[observed])}
    plan = {"cold": [cold], "warm": [], "pinned": [opened], "opening_identities": [],
            "iol_family_rechecks": [{"identity": exact[pending]}],
            "read_scopes": [{"request": hot, "identity": exact[hot], "priority": "HOT"},
                            {"request": cold, "identity": exact[cold], "priority": "DISCOVERY",
                             "catalog_digest": "old"}],
            "next_iol_subscriptions": [], "feasible": True, "warm_slots": 0,
            "iol_adaptive_batch": {"dispatch_limit": 3, "requested_discovery": 1}}
    states = {exact[pending]: "TRADE_FRESH", exact[observed]: "TRADE_FRESH"}
    assert follow_fresh_discovery(plan, coverage, states) == (cold, observed)
    assert prioritize_funded_discovery((hot, opened, observed), plan) == (opened, observed, hot)
    assert plan["read_scopes"][0] == {"request": observed, "identity": exact[observed], "priority": "DISCOVERY"}
    assert prioritize_funded_discovery((opened, hot), plan) == (opened, hot)
    plan["iol_adaptive_batch"]["reserved_discovery"] = 0
    assert prioritize_funded_discovery((opened, hot, observed), plan) == (opened, hot, observed)
    plan["iol_adaptive_batch"]["reserved_discovery"] = 1
    plan["iol_adaptive_batch"]["requested_discovery"] = 0
    assert prioritize_funded_discovery((opened, hot, observed), plan) == (opened, hot, observed)


def test_observation_and_legacy_cold_budget_veto_keep_the_actual_exclusion():
    from rc6_dynamic_universe.iol_coverage import scanner_turns

    identity = key(1)
    request = identity[0], identity[1], identity[4]
    plan = {"iol_equity_exclusions": [{"identity": identity, "reason": "IOL_PAPER_NO_REPLACEABLE_SLOT"}]}
    for reason in ("OBSERVATION_NO_SIGNAL_BUDGET", "COLD_DISCOVERY_NO_SIGNAL_BUDGET"):
        row = {"identity": identity, "request": request, "priority": "WARM", "stage": "PAPER_ENTRY",
               "scanner_reason": reason, "reason": reason, "observation_only": True, "allow_new_openings": False}
        assert scanner_turns([row], plan)["ACCIONES"] == {"OBSERVATION_ONLY": 1}
        assert row["first_veto"] == reason and row["budget_cause"] == "IOL_PAPER_NO_REPLACEABLE_SLOT"


def test_sampled_trades_count_blocked_mature_events_and_only_their_exact_pairs():
    from datetime import datetime, timedelta, timezone

    start = datetime(2026, 12, 4, 18, tzinfo=timezone.utc)
    owner = "a" * 64
    coverage = SampledTradeCoverage()

    def row(identity, second):
        at = start + timedelta(seconds=second)
        return {"state": "TRADE_OBSERVED", "identity": identity, "trade_at": at,
                "received_at": at, "scalping_span": True}

    def cut(second, rows=(), pairs=(), confirmed=None):
        at = start + timedelta(seconds=second)
        return coverage.update(rows, pairs, sampled_at=at, finished_at=at, generation=owner,
                               no_slot=not pairs, prior_confirmed=confirmed or {})

    first, later, other = row(key(1), 4), row(key(1), 11), row(key(2), 3)
    assert cut(0, [row(key(1), -4)])["new_events"] == 0
    held = cut(5, [first, other, first, row(key(3, "BONOS"), 4)])
    assert held["scope_cycle"] == 2
    assert (held["new_events"], held["new_when_no_slot"], held["pending"]) == (2, 2, 2)
    ignored = row(key(3), 4)
    prior = {key(3): (ignored["trade_at"], ignored["received_at"])}
    pair = (key(1), later["trade_at"], later["received_at"], later["received_at"], owner)
    wrong_owner = (key(2), other["trade_at"], other["received_at"], other["received_at"], "b" * 64)
    scoped = cut(12, [later, other, ignored], [pair, pair, wrong_owner], prior)
    assert (scoped["new_events"], scoped["new_when_no_slot"], scoped["confirmed"], scoped["pending"]) == (1, 0, 1, 2)
    assert cut(65, [later], [pair])["confirmed"] == 0
    expired = cut(125)
    assert (expired["expired_without_pair"], expired["mature_expired_without_pair"], expired["pending"]) == (2, 2, 0)
    assert cut(130, [first])["expired_without_pair"] == 0


def test_sampled_trade_gap_or_owner_change_does_not_publish_expiry_and_memory_is_bounded():
    from datetime import datetime, timedelta, timezone
    import json

    at = datetime(2026, 12, 4, 18, tzinfo=timezone.utc)
    coverage = SampledTradeCoverage()
    coverage.MAX_EVENTS = 2

    def cut(at, owner, count=0, sampled=True):
        rows = [{"state": "TRADE_OBSERVED", "identity": key(i), "trade_at": at,
                 "received_at": at} for i in range(count)]
        return coverage.update(rows, [], sampled_at=at if sampled else None, finished_at=at,
                               generation=owner, no_slot=True, prior_confirmed={})

    receipt = cut(at, "a" * 64, 3)
    assert receipt["status"] == "PARTIAL" and receipt["overflow_samples"] == 1
    assert len(coverage.events) == 2 and len(json.dumps(receipt)) < 700
    reset = cut(at + timedelta(seconds=5), "b" * 64, 1)
    assert reset["scope_cycle"] == 1 and reset["untracked_on_reset"] == 2 and reset["expired_without_pair"] == 0
    assert reset["scope_id"] != receipt["scope_id"] and reset["scope_generation"] == "b" * 64
    assert reset["closed_scope"]["scope_id"] == receipt["scope_id"]
    assert reset["closed_scope"]["scope_totals"] == receipt["scope_totals"]
    assert reset["scope_totals"]["overflow_samples"] == 0 and receipt["scope_totals"]["overflow_samples"] == 1
    gap = cut(at + timedelta(seconds=130), "b" * 64, 1)
    assert gap["untracked_on_reset"] == 1 and gap["expired_without_pair"] == 0
    failed = cut(at + timedelta(seconds=140), None, sampled=False)
    assert failed["status"] == "UNAVAILABLE" and failed["untracked_on_reset"] == 1
    assert failed["closed_scope"]["scope_totals"] == gap["scope_totals"]
    assert "scope_totals" not in failed


def test_scope_totals_reconcile_a_missing_eighth_receipt_without_summing_pending():
    from datetime import datetime, timedelta, timezone

    start = datetime(2026, 12, 4, 18, tzinfo=timezone.utc)
    owner = "a" * 64
    tracker = SampledTradeCoverage()

    def cut(second, ids=(), paired=None):
        at = start + timedelta(seconds=second)
        rows = [{"state": "TRADE_OBSERVED", "identity": key(i), "trade_at": at, "received_at": at,
                 "scalping_span": i == 1} for i in ids]
        pairs = [(key(paired), at, at, at, owner)] if paired is not None else []
        return tracker.update(rows, pairs, sampled_at=at, finished_at=at, generation=owner,
                              no_slot=paired is None, prior_confirmed={})

    persisted = [cut(0, (1, 2)), *(cut(second) for second in (10, 30, 50, 70, 90, 110))]
    cut(121, (3, 4), paired=3)  # SQLite BUSY: update ran but this row was not persisted.
    persisted.append(cut(122))
    previous, latest = persisted[-2:]
    assert [row["scope_cycle"] for row in persisted] == [1, 2, 3, 4, 5, 6, 7, 9]
    assert previous["scope_id"] == latest["scope_id"] and previous["scope_totals"]["new_events"] == 2
    totals = latest["scope_totals"]
    assert totals == {"new_events": 4, "new_when_no_slot": 2, "confirmed": 1,
                      "expired_without_pair": 2, "mature_expired_without_pair": 1,
                      "overflow_samples": 0, "pending": 1}
    assert totals["new_events"] == totals["confirmed"] + totals["expired_without_pair"] + totals["pending"]
    assert latest["confirmed"] == latest["new_events"] == latest["expired_without_pair"] == 0


def test_one_stream_sweeps_540_exact_keys_without_consuming_deep_slots():
    keys = tuple(key(i, "ACCIONES" if i < 97 else "CEDEARS") for i in range(540))
    priority = keys[:24]
    seen = set(priority)
    previous = None
    for _ in range(20):
        plan = plan_stream_coverage(keys, priority, previous, slots=50, rest_budget=BUDGET)
        assert plan["eligible_by_family"] == {"ACCIONES": 97, "CEDEARS": 443}
        assert plan["priority"] == priority
        assert plan["nominal_discovery_cycles"] == 20
        assert plan["trade_connections_for_concurrent_coverage"] == 11
        assert tuple(map(len, stream_batches(plan, 25))) == (25, 25)
        assert plan["nominal_rest_round_seconds"] == 45 * 60
        dispatch = coverage_feasibility(plan, cadence_seconds=60, freshness_seconds=120,
                                        window_minutes=90, required_samples=6)
        assert dispatch["best_case_rotation_seconds"] == 20 * 60
        assert dispatch["rest_max_samples_per_key_in_signal_window"] == 2
        assert dispatch["rotation_within_freshness"] is False
        assert dispatch["rest_full_signal_window_possible"] is False
        seen.update(plan["discovery"])
        previous = {**plan, "prepared": True}
    assert seen == set(keys)


def test_cursor_retries_without_acknowledgment_and_survives_catalog_changes():
    keys = tuple(key(i) for i in range(1, 7))
    plan = plan_stream_coverage(keys, (), None, slots=2, rest_budget=BUDGET)
    retry = plan_stream_coverage(keys, (), plan, slots=2, rest_budget=BUDGET)
    assert retry["discovery"] == keys[:2]
    advanced = plan_stream_coverage((key(0), *keys[3:]), (), {**plan, "prepared": True},
                                    slots=2, rest_budget=BUDGET)
    assert advanced["discovery"] == keys[3:5]
    assert advanced["previous_targets"] == ()


def test_receipt_distinguishes_a_fresh_trade_from_waiting_and_future_clock():
    at = "2026-11-27T14:00:00+00:00"
    results = [
        {"identity": key(1), "state": "TRADE_OBSERVED", "trade_at": "2026-11-27T10:59:00-03:00"},
        {"identity": key(2), "state": "TRADE_OBSERVED", "trade_at": "2026-11-27T14:00:01+00:00"},
        {"identity": key(3), "state": "IOL_TRADE_SAMPLE_ABSENT"},
        {"identity": key(4), "state": "TRADE_OBSERVED", "trade_at": "2026-11-27T13:25:00"},
    ]
    statuses, receipt = current_trade_receipts(results, at=at, max_age_seconds=120)
    assert statuses == {
        key(1): "TRADE_FRESH", key(2): "TRADE_OUTSIDE_WINDOW", key(3): "IOL_TRADE_SAMPLE_ABSENT",
        key(4): "TRADE_CLOCK_UNVERIFIED",
    }
    assert receipt["by_state"]["TRADE_FRESH"] == 1
    assert receipt["by_family"]["ACCIONES"] == receipt["by_state"]
    assert len(receipt["per_identity"]) == 4


def test_scanner_polls_previous_slice_before_replacing_subscriptions(monkeypatch):
    import bf_production_paper_observer as observer

    keys = tuple(key(i) for i in range(6))
    previous = plan_stream_coverage(keys, (), None, slots=2, rest_budget=BUDGET)
    current = plan_stream_coverage(keys, (), {**previous, "prepared": True}, slots=2, rest_budget=BUDGET)
    monkeypatch.setattr(observer, "now_iso", lambda: "2026-11-27T14:00:00+00:00")
    calls = []

    class Reader:
        def trade_coverage(self, identities):
            calls.append(("observe", identities))
            return [{"identity": item, "state": "IOL_TRADE_SAMPLE_ABSENT"} for item in identities]

        def prepare_trades(self, identities):
            calls.append(("schedule", identities))
            return len(identities)

    states, followed = observer._advance_iol_discovery(Reader(), current)

    assert calls == [("observe", keys[:2]), ("schedule", keys[2:4])]
    assert current["prepared"] is True
    assert current["scheduled_subscriptions"] == 2
    assert current["observed_previous_slice"]["by_state"] == {"IOL_TRADE_SAMPLE_ABSENT": 2}
    assert set(states) == set(keys[:2])
    assert followed is None


def test_stream_trade_reuses_the_cold_rest_slot_without_opening_authority(monkeypatch):
    import bf_production_paper_observer as observer

    keys = tuple(key(i) for i in range(8))
    previous = plan_stream_coverage(keys, keys[:1], None, slots=3, rest_budget=BUDGET)
    current = plan_stream_coverage(keys, (keys[0], keys[3]), {**previous, "prepared": True},
                                   slots=3, rest_budget=BUDGET)
    pinned, cold, discovered = [(item[0], item[1], item[4]) for item in (keys[0], keys[3], keys[1])]
    plan = {"cold": [cold], "warm": [], "pinned": [pinned], "opening_identities": [pinned],
            "next_iol_subscriptions": [keys[0]], "read_scopes": [
                {"request": pinned, "identity": keys[0], "priority": "STRATEGY_HOT"},
                {"request": cold, "identity": keys[3], "priority": "DISCOVERY"}]}
    monkeypatch.setattr(observer, "now_iso", lambda: "2026-11-27T14:00:00+00:00")

    class Reader:
        def trade_coverage(self, identities):
            assert identities == keys[:3]
            return [{"identity": item, "state": "IOL_TRADE_SAMPLE_ABSENT"} for item in identities]

        def recent_trades(self, limit):
            assert limit == 25
            return [{"identity": keys[1], "state": "TRADE_OBSERVED", "trade_at": "2026-11-27T13:59:50+00:00",
                     "received_at": "2026-11-27T13:59:55+00:00"}]

        def prepare_trades(self, identities):
            assert identities == (keys[0], keys[1], keys[4])
            return len(identities)

    _, followed = observer._advance_iol_discovery(Reader(), current, active_plan=plan)

    assert followed == (cold, discovered)
    assert plan["read_scopes"][1] == {"request": discovered, "identity": keys[1], "priority": "DISCOVERY"}
    assert plan["opening_identities"] == [pinned]
    assert plan["cold"] == [discovered]
    assert current["rest_followed_trade"] == keys[1]
    assert current["recent_stream_activity"]["by_family"] == {"ACCIONES": {"TRADE_FRESH": 1}}
    book_at = "2026-11-27T13:59:59+00:00"
    cut = "2026-11-27T14:00:00+00:00"
    receipt = book_followup(current["followed_trade_received_at"], book_at, cut)
    assert receipt["trade_to_capture_seconds"] == 5
    assert book_followup("bad", book_at, cut)["trade_to_capture_seconds"] is None


def test_cold_trade_can_be_observed_without_claiming_a_warm_opening_slot():
    from rc6_dynamic_universe.iol_coverage import follow_fresh_discovery

    original, observed = key(1, "BONOS"), key(2, "BONOS")
    original_request = original[0], original[1], original[4]
    observed_request = observed[0], observed[1], observed[4]
    for room in (0, 1):
        coverage = {"priority": (original,), "discovery": (observed,)}
        plan = {"cold": [original_request], "warm": [], "pinned": [], "opening_identities": [],
                "read_scopes": [{"request": original_request, "identity": original,
                                 "priority": "DISCOVERY"}], "next_iol_subscriptions": [],
                "iol_adaptive_batch": {"dispatch_limit": 1}, "feasible": True,
                "warm_slots": room}
        assert follow_fresh_discovery(plan, coverage, {observed: "TRADE_FRESH"}) == (original_request, observed_request)
        assert plan["opening_identities"] == []
        assert plan["cold"] == [observed_request]
        assert plan["iol_signal_observation"] == [observed_request]
        assert plan["iol_specialized_openings"] == ([observed_request] if room else [])


def test_acknowledged_stream_shrinks_dispatch_interval_at_same_rest_rate(tmp_path, monkeypatch):
    import bf_production_paper_observer as observer
    from be_paper_engine import PaperStore

    keys = tuple(key(i) for i in range(540))
    store = PaperStore(tmp_path / "paper.sqlite")
    observer._support_schema(store)
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *args, **kwargs: keys)
    monkeypatch.setattr(observer, "now_iso", lambda: "2026-11-27T14:00:00+00:00")
    monkeypatch.setattr(observer, "INTERVAL", 60)
    monkeypatch.setattr(observer, "ACTIVE_SYMBOL_LIMIT", 20)
    governor = {"wire_budget": {"capacity_per_minute": 40, "reserved_exit": 2, "reserved_auth": 1}}

    slow = observer._cycle_plan(store, iol=True, iol_metrics=governor)[-1]
    fast = observer._cycle_plan(store, iol=True,
                                iol_metrics={**governor, "trade_coverage": {"continuous_subscribed": 540}})[-1]

    assert slow["cadence_seconds"] == 60 and slow["iol_rest_budget"]["scanner_batch_limit"] == 12
    assert fast["cadence_seconds"] == 30 and fast["iol_rest_budget"]["scanner_batch_limit"] == 6
    assert fast["iol_rest_budget"]["batches_per_minute"] == 2

    for available, expected in ((5, 1), (0, 0)):
        live = {**governor, "wire_budget": {**governor["wire_budget"], "available_non_exit": available},
                "trade_coverage": {"continuous_subscribed": 550}}
        selected, _, before, after, plan = observer._cycle_plan(store, iol=True, iol_metrics=live)
        assert len(selected) == plan["iol_dispatch_limit"] == expected
        assert plan["iol_rest_budget"] == fast["iol_rest_budget"]
        assert plan["configuration_fingerprint"] == fast["configuration_fingerprint"]
        if not available:
            assert before == after
            assert plan["read_scopes"] == []
    assert fast["iol_stream_coverage"]["rest_scanner_keys_per_minute"] == 12
    assert fast["iol_stream_coverage"]["dispatch"]["rest_full_signal_window_possible"] is False


def test_equity_observations_rotate_across_priority_lanes_under_one_funded_slot():
    from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads, scanner_rotation

    at = "2026-12-14T14:00:00+00:00"
    owner = "a" * 64
    keys = [key(0, "ACCIONES"), key(1, "CEDEARS"), key(2, "ETFS")]
    exact = {(k[0], k[1], k[4]): k for k in keys}
    a, c, e = exact
    rows = [{"identity": k, "state": "TRADE_OBSERVED", "trade_at": at, "received_at": at}
            for k in keys]
    rows[0].update(quote_at=at, spread_bps=10)
    previous, observed = {}, []
    for _ in range(6):
        plan = {"pinned": [], "cold": [], "opening_identities": [a], "warm_slots": 1,
                "feasible": True, "iol_adaptive_batch": {"dispatch_limit": 1},
                "iol_read_rotation": scanner_rotation(previous, owner)}
        chosen = prioritize_ws_reads((a,), plan, exact, (), rows, at=at)
        assert len(chosen) == 1
        request = chosen[0]
        observed.append(request)
        scope = plan["read_scopes"][0]
        assert scope["request"] == request
        assert plan["opening_identities"] == [a]
        if request != a:
            assert plan["iol_recurring_turns"] == []
            assert plan["iol_signal_observation"] == [request]
            assert plan["iol_equity_fair_turn"] == request
        row = {**scope, "read_started": True}
        previous = {"active_plan": plan, "paper_family_scan": {"outcomes": [row]}}
    assert observed == [a, c, e, a, c, e]
    reset = scanner_rotation(previous, "b" * 64)
    assert not reset["lanes"]
    assert "EQUITY_ANY" not in scanner_rotation(
        {"active_plan": {**plan, "iol_read_rotation": {"generation": owner, "lanes": {}}},
         "paper_family_scan": {"outcomes": [{**row, "read_started": False}]}}, owner)["lanes"]


def test_fair_equity_read_preserves_mature_exit_cold_and_native_turns():
    from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads

    at = "2026-12-14T14:00:00+00:00"
    owner = "a" * 64
    keys = [key(0, "ACCIONES"), key(1, "ACCIONES"), key(2, "ACCIONES"),
            key(3, "BONOS"), key(4, "ACCIONES"), key(5, "CEDEARS")]
    exact = {(k[0], k[1], k[4]): k for k in keys}
    opened, cold, mature, native, a, c = exact
    rows = [{"identity": exact[r], "state": "TRADE_OBSERVED", "trade_at": at,
             "received_at": at, "quote_at": at, "spread_bps": 10}
            for r in (mature, native, a, c)]
    rows[0]["scalping_span"] = True
    rows[-1].pop("quote_at")
    plan = {"pinned": [opened], "cold": [cold], "opening_identities": [opened, a],
            "warm_slots": 3, "feasible": True,
            "iol_adaptive_batch": {"dispatch_limit": 5, "requested_discovery": 1},
            "iol_read_rotation": {"generation": owner, "lanes": {
                "EQUITY_ANY": {"family": "ACCIONES", "after": {"ACCIONES": exact[a]}}}}}
    chosen = prioritize_ws_reads((opened, cold, mature, native, a), plan, exact, [opened], rows, at=at)
    assert chosen == (opened, mature, cold, native, c)
    assert plan["iol_equity_fair_turn"] == c
    assert plan["iol_mature_turn"] == mature
    assert plan["iol_specialized_turn"]["candidate"] == native
    assert plan["opening_identities"] == [opened, a]
    assert c not in plan["iol_recurring_turns"]
    assert len(plan["read_scopes"]) == 5


def test_shadow_reordering_cannot_displace_fair_equity_observation(monkeypatch):
    from rc6_dynamic_universe import iol_capacity

    at = "2026-12-14T14:00:00+00:00"
    a, c = key(0, "ACCIONES"), key(1, "CEDEARS")
    ar, cr = ((k[0], k[1], k[4]) for k in (a, c))
    exact = {ar: a, cr: c}
    engine = {"selected": [a], "telemetry": [dict(identity=a, state="WARM", entry_authority=False, exit_priority=False,
              pipeline={"TRADEABLE": True, "STRATEGY_ELIGIBLE": True})]}
    monkeypatch.setattr(iol_capacity, "_verified_paper_engine", lambda *_args: engine)
    capacity = {"status": iol_capacity.CAPACITY_STATUS, "safe_limit": 1, "reason_codes": [],
                "evidence_digest": "a"*64, "measured_identities": [a]}
    plan = {"iol_rest_budget": {"scanner_batch_limit": 1},
            "opening_identities": [], "cold": [], "read_scopes": [
                {"request": cr, "identity": c, "priority": "WARM"}], "warm_slots": 1,
            "feasible": True, "iol_equity_fair_turn": cr}
    result, plan = iol_capacity.prioritize_paper_equities((cr,), plan, exact, [], capacity, {}, as_of=at)
    assert result == (cr,)
    assert plan["iol_paper_selection"]["reserved_slots"] == 1
    assert plan["opening_identities"] == []


def test_infeasible_plan_cannot_retain_or_assign_fair_equity_turn():
    from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads

    at = "2026-12-14T14:00:00+00:00"
    keys = [key(0, "ACCIONES"), key(1, "CEDEARS")]
    exact = {(k[0], k[1], k[4]): k for k in keys}
    a, c = exact
    rows = [{"identity": k, "state": "TRADE_OBSERVED", "trade_at": at, "received_at": at}
            for k in keys]
    rows[0].update(quote_at=at, spread_bps=10)
    plan = {"pinned": [], "cold": [], "opening_identities": [], "warm_slots": 0,
            "feasible": False, "iol_adaptive_batch": {"dispatch_limit": 1},
            "iol_equity_fair_turn": c, "iol_read_rotation": {"lanes": {
                "EQUITY_ANY": {"family": "ACCIONES", "after": {"ACCIONES": exact[a]}}}}}
    chosen = prioritize_ws_reads((a,), plan, exact, (), rows, at=at)
    assert chosen == (a,)
    assert "iol_equity_fair_turn" not in plan
    assert plan["iol_signal_budget"]["slots"] == 0
