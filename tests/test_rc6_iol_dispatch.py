"""Identity-level dispatch, interrupted lots and causal WS/REST pairing."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as observer
from be_paper_engine import PaperStore
from rc6_dynamic_universe import iol_capacity
from rc6_dynamic_universe.iol_dispatch import DEFERRED, FAMILY_ERROR, Dispatch, family_rechecks, trace_plan
from rc6_iol_market_gateway import IOLMarketGateway, SCANNER_ASSET_TTL_SECONDS
from rc6_iol_market_data import validate_asset_identity
from iol_rest_readonly_rc6 import IOLRestError

AT = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc)
GEN = 'a' * 64
KEYS = [(ticker, "ACCIONES", "BYMA", "ARS", "INMEDIATA") for ticker in ("AA", "BB", "CC", "DD")]
EXACT = {(k[0], k[1], k[4]): k for k in KEYS}
A, B, C, D = EXACT


@pytest.mark.parametrize("engine", ["SCANNER", "SCALPING"])
def test_three_completed_cycles_must_match_the_release_generation_and_exact_consumption(engine, tmp_path, monkeypatch):
    from rc6_iol_intraday import SOURCE
    def measure(rows):
        return iol_capacity.measured_dispatch(rows, engine=engine, source_sha="b"*40, source_tree="c"*40, now=AT)
    rows = []
    for i in (3, 2, 1):
        start = AT - timedelta(seconds=10*i)
        receipt = dict(source_sha="b"*40, source_tree="c"*40)
        if engine == "SCANNER":
            receipt.update(complete=True, outcomes=[dict(request=A, scanner_turn="ENTRY_EVALUATION",
                read_started=True, fresh_pair=True, equity_priority=True)],
                selected={"ACCIONES":1}, reads_started={"ACCIONES":1}, fresh_pairs={"ACCIONES":1})
            cap = dict(schema=iol_capacity.SCHEMA, provider="IOL_REST", generation=GEN, complete=True,
                       authenticated=True, subscribed=True, budget={"scanner_batch_limit":2},
                       equity_dispatch={"promoted_slots":1})
            receipt = dict(paper_family_scan=receipt, iol_capacity_cycle=cap)
        else:
            receipt.update(scan_generation=GEN, source=SOURCE, incomplete=False, attempted_at=start.isoformat(),
                           cycle_trigger="FULL_SELECTION", batch_limit=2, dispatched_count=1, deferred_count=1,
                           evaluated=[KEYS[0]], evaluated_count=1, variant_results=[
                               dict(identity=KEYS[0],result="EVALUATED"),
                               dict(identity=KEYS[1],result="IOL_SCALPING_BASELINE_DEFERRED")])
        rows.append((start, start+timedelta(seconds=5), json.dumps(receipt)))
    proof = measure(rows)
    assert not proof["entry_authority"] and len(proof["cycles"]) == 3
    assert all(c["started"] == 1 and c["families"]["ACCIONES"]["evaluated"] == 1 for c in proof["cycles"])
    assert measure(rows[:2])["state"] == "NO_VERIFICADO"
    if engine == "SCALPING":
        import sqlite3
        from rc6_trader_dashboard.capacity import _three_cycles
        from rc6_trader_dashboard.projection import Store, Projection
        monkeypatch.setenv("POROTA_BUILD_SHA", "b"*40)
        monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "c"*40)
        path = tmp_path / "cycles.db"
        with sqlite3.connect(path) as c:
            c.execute("CREATE TABLE intraday_scalping_iol_cycles(attempted_at TEXT PRIMARY KEY,completed_at TEXT,detail TEXT)")
            def save(a,b,detail):
                c.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,?)",(a.isoformat(),b.isoformat(),detail))
            for a,b,detail in rows:
                save(a,b,detail)
                if a != rows[-1][0]:
                    for i in range(1,6):
                        t = b + timedelta(milliseconds=600*i)
                        save(t,t,json.dumps(dict(cycle_trigger="REST_CONFIRMATION")))
        with Store(path, now=AT) as store:
            assert _three_cycles(Projection(store)).count("consumo 1/2") == 3
        # Never skip a corrupt full receipt just to reach a prior good one.
        with sqlite3.connect(path) as c:
            save(AT, AT, "bad-json")
        with Store(path, now=AT) as store:
            assert "consumo 1/2" not in _three_cycles(Projection(store))
    for old, new in [(GEN, "d"*64), ("b"*40, "d"*40), ("c"*40, "a"*40), ("true", "false" if engine == "SCANNER" else "true")]:
        if old == new: continue
        tampered = rows[:]
        tampered[1] = (*rows[1][:2], rows[1][2].replace(old, new))
        assert measure(tampered)["state"] == "NO_VERIFICADO"


def test_dispatch_counts_actual_reads_not_selected_on_window_and_401():
    plan = {"iol_paper_priorities": [A, B], "iol_paper_selection": {"promoted_slots": 2},
            "read_scopes": [{"identity": key, "request": req, "priority": "WARM"} for req, key in EXACT.items()]}
    trace_plan(plan, {}, {k: "WARM" for k in KEYS}, EXACT, (A, B, C), {}, generation=GEN, at=AT)
    assert [row["identity"] for row in plan["iol_ws_not_selected"]] == [KEYS[3]]
    d = Dispatch((B, A, C), {s["request"]: s for s in plan["read_scopes"]}, plan, GEN)
    d.record(B, AT, "BEFORE_REST", DEFERRED)
    d.record(A, AT, "QUOTE_READ", "IOL_HTTP_401", read_started=True)
    d.abort_reason = "IOL_HTTP_401"
    rows = d.finish(AT)
    assert [r["ordinal"] for r in rows] == [1, 2, 3]
    assert rows[2]["stage"] == "NOT_DISPATCHED" and rows[2]["reason"] == "IOL_HTTP_401"
    assert plan["iol_paper_selection"] == dict(promoted_slots=2, promoted_started=1, promoted_fresh=0,
                                               promoted_by_reason={DEFERRED: 1, "IOL_HTTP_401": 1})


def test_family_failure_replans_without_an_extra_wire_attempt(tmp_path, monkeypatch):
    catalog = {key: {"raw": {"version": 1}} for key in KEYS}
    plan = {"read_scopes": [{"identity": KEYS[0], "request": A}]}
    trace_plan(plan, catalog, {}, EXACT, [A], {}, generation=GEN, at=AT.isoformat())
    d = Dispatch([A], {A: plan["read_scopes"][0]}, plan, GEN)
    d.record(A, AT.isoformat(), "QUOTE_READ", FAMILY_ERROR, read_started=True)
    store = PaperStore(tmp_path / "paper.db")
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,cursor_after,detail)")
        db.execute("INSERT INTO universe_cycle_metrics VALUES(1,0,?)", (json.dumps({"active_plan": plan}),))
    monkeypatch.setattr(store, "open_positions", lambda: [])
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *a, **kw: catalog)
    monkeypatch.setattr(observer, "now_iso", lambda: (AT + timedelta(seconds=30)).isoformat())
    symbols, eligible, _, _, current = observer._cycle_plan(store, iol=True, iol_metrics={"session_generation": GEN})
    assert eligible == len(KEYS) and symbols and A not in symbols
    assert tuple(current["iol_family_rechecks"][0]["identity"]) == KEYS[0]
    ttl = SCANNER_ASSET_TTL_SECONDS
    assert not family_rechecks(plan, catalog, [A], at=AT, generation=GEN, ttl=ttl)
    assert not family_rechecks(plan, catalog, [], at=AT, generation="b" * 64, ttl=ttl)
    assert not family_rechecks(current, catalog, [], at=AT + timedelta(seconds=ttl), generation=GEN, ttl=ttl)
    catalog[KEYS[0]]["raw"]["version"] += 1
    assert not family_rechecks(plan, catalog, [], at=AT, generation=GEN, ttl=ttl)


@pytest.mark.parametrize("symbol, currency", [("AAPLD", "USD_MEP"), ("AAPLC", "USD_CCL")])
def test_dollar_venue_recheck_is_exact_and_skipped_cycles_do_not_extend_the_ttl(tmp_path, monkeypatch,
                                                                               symbol, currency):
    rejected = (symbol, "CEDEARS", "BYMA", currency, "INMEDIATA")
    other_term = (*rejected[:4], "A-24HS")
    request = symbol, rejected[1], rejected[4]
    sibling = symbol, other_term[1], other_term[4]
    catalog = {key: {"raw": {"version": 1}} for key in (rejected, other_term)}
    plan = {"read_scopes": [{"identity": rejected, "request": request, "priority": "HOT"}]}
    trace_plan(plan, catalog, {}, {request: rejected}, [request], {}, generation=GEN, at=AT.isoformat())
    with pytest.raises(IOLRestError, match="IOL_ASSET_DOLLAR_VENUE_UNVERIFIED") as failure:
        validate_asset_identity(dict(symbol=symbol, market="BCBA", currency="USD", type="CEDEARS"), rejected)
    dispatch = Dispatch([request], {request: plan["read_scopes"][0]}, plan, GEN)
    dispatch.record(request, AT.isoformat(), "QUOTE_READ", str(failure.value), read_started=True)
    store = PaperStore(tmp_path / "paper.db")
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,cursor_after,detail)")
    monkeypatch.setattr(store, "open_positions", lambda: [])
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *a, **kw: catalog)
    ttl = SCANNER_ASSET_TTL_SECONDS
    for elapsed in (30, ttl - .01, ttl):
        with store.connect() as db:
            db.execute("INSERT INTO universe_cycle_metrics(cursor_after,detail) VALUES(0,?)",
                       (json.dumps({"active_plan": plan}),))
        monkeypatch.setattr(observer, "now_iso", lambda: (AT + timedelta(seconds=elapsed)).isoformat())
        symbols, eligible, _, _, current = observer._cycle_plan(
            store, iol=True, iol_metrics={"session_generation": GEN})
        assert eligible == 2 and sibling in symbols
        if elapsed == ttl:
            assert request in symbols and current["iol_family_rechecks"] == []
            break
        assert request not in symbols
        receipt, = current["iol_family_rechecks"]
        assert tuple(receipt["identity"]) == rejected and receipt["at"] == AT.isoformat()
        assert receipt["reason"] == str(failure.value)
        plan = current
    assert not family_rechecks(plan, catalog, [request], at=AT, generation=GEN, ttl=ttl)
    assert not family_rechecks(plan, catalog, [], at=AT, generation="b" * 64, ttl=ttl)
    assert not family_rechecks(plan, catalog, [], at=AT - timedelta(seconds=1), generation=GEN, ttl=ttl)
    catalog[rejected]["raw"]["version"] += 1
    assert not family_rechecks(plan, catalog, [], at=AT, generation=GEN, ttl=ttl)


def test_only_started_exact_non_exit_identity_errors_create_rechecks():
    key = ("AAPLD", "CEDEARS", "BYMA", "USD_MEP", "A-24HS")
    request = key[0], key[1], key[4]
    venue_error = "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"

    def record(reason=venue_error, *, priority="HOT", phase="QUOTE_READ", started=True,
               identity=key, generation=GEN, catalog_digest=GEN, actual=None):
        plan = {"iol_family_rechecks": []}
        scope = {"identity": identity, "priority": priority, "catalog_digest": catalog_digest}
        dispatch = Dispatch([request], {request: scope}, plan, generation)
        dispatch.rows[request]["identity"] = actual or identity
        dispatch.record(request, AT.isoformat(), phase, reason, read_started=started)
        return plan["iol_family_rechecks"]

    assert record()
    assert not record(started=False)
    assert not record(FAMILY_ERROR, started=False)
    assert not record(priority="OPENED_CRITICAL")
    assert not record(priority="EXIT")
    assert not record(phase="BEFORE_REST")
    assert not record(generation=None)
    assert not record(catalog_digest=None)
    assert not record(actual=(*key[:3], "USD_CCL", key[4]))
    assert not record(identity=(*key[:3], "ARS", key[4]))
    assert not record(identity=(*key[:4], "INMEDIATA"))
    for reason in ("IOL_HTTP_401", "IOL_HTTP_429", "IOL_TRADE_QUOTE_MISMATCH",
                   "IOL_GATEWAY_RATE_HOLD", "IOL_ASSET_CURRENCY_UNVERIFIED", DEFERRED):
        assert not record(reason)


def test_equity_rejections_reconcile_with_verified_candidates(monkeypatch):
    engine = {"telemetry": [{"identity": key, "state": "WARM", "entry_authority": False, "exit_priority": False,
              "pipeline": {"TRADEABLE": True, "STRATEGY_ELIGIBLE": True}} for key in KEYS], "selected": KEYS}
    monkeypatch.setattr(iol_capacity, "_verified_paper_engine", lambda *args: engine)
    plan = {"iol_rest_budget": {"scanner_batch_limit": 2}, "opening_identities": [A], "cold": [], "read_scopes": []}
    capacity = {"reason_codes": [], "status": iol_capacity.CAPACITY_STATUS, "safe_limit": 2,
                "measured_identities": KEYS[:3], "evidence_digest": GEN}
    selected, plan = iol_capacity.prioritize_paper_equities((A, C), plan, EXACT, [A], capacity, {}, as_of=AT)
    assert selected == (A, B)
    assert plan["iol_paper_selection"]["promoted_slots"] == 1
    assert {r["identity"]: r["reason"] for r in plan["iol_equity_exclusions"]} == {
        KEYS[0]: "IOL_PAPER_RESERVED_TURN", KEYS[2]: "IOL_PAPER_PRIORITY_LIMIT",
        KEYS[3]: "IOL_PAPER_PAIR_NOT_MEASURED"}


@pytest.mark.parametrize("bad", [None, "session", "identity", "quantity", "duplicate", "future"])
def test_intermediate_ws_event_must_be_unique_exact_and_causal(bad):
    def sample(offset, price):
        clock = (AT + timedelta(seconds=offset)).isoformat()
        return {"transport_key": list(KEYS[0]), "stream_session": GEN, "trade_at": clock,
                "received_at": clock, "price": str(price), "shares": "80"}
    before, target, after = sample(-1, 99), sample(1, 100), sample(3, 101)
    if bad == "session":
        target["stream_session"] = "b" * 64
    if bad == "identity":
        target["transport_key"] = list(KEYS[1])
    if bad == "quantity":
        target["shares"] = "79"
    if bad == "future":
        target["received_at"] = sample(6, 100)["received_at"]
    history = [before, target, after] + ([sample(2, 100)] if bad == "duplicate" else [])
    stream = SimpleNamespace(observation=lambda _: (after, ""))
    clocks = {}
    result = IOLMarketGateway._matched_quote_trade(SimpleNamespace(trade_stream=stream), KEYS[0],
        {"prices": {"current": "100"}, "volume": {"shares": "80"}}, AT+timedelta(seconds=4), AT, before, clocks=clocks,
        match_window=((after, ""), tuple(history), "COMPLETE"))
    assert result == ((None, "IOL_TRADE_QUOTE_MISMATCH") if bad else (target, ""))
    assert clocks["before_trade_at"] == before["trade_at"] and clocks["after_trade_at"] == after["trade_at"]


def test_family_diagnostic_has_no_arbitrary_payload():
    with pytest.raises(IOLRestError, match=FAMILY_ERROR) as exc:
        validate_asset_identity(dict(symbol="AA", market="BCBA", currency="ARS", type="raw\nsecret"), KEYS[0])
    assert exc.value.scanner_evidence == {"mapping": "canonical_family.v1", "source_family": "UNVERIFIED"}


def test_reported_depth_units_require_two_sides_and_never_inherit_lot_size():
    from rc6_iol_market_data import _book_unit
    d = dict(bids=[dict(price=10, size_unit="SHARES")], asks=[dict(price=11)], units_per_lot=1)
    assert _book_unit(d, 10, 11) is None
    d["asks"][0]["size_unit"] = "UNITS"
    assert _book_unit(d, 10, 11) is None
    d["asks"][0]["size_unit"] = "SHARES"
    assert _book_unit(d, 10, 11) == "SHARES"
    d["size_unit"] = "UNITS"
    assert _book_unit(d, 10, 11) is None


def test_distinct_merv_terms_have_independent_hold_reasons():
    keys = [("MERV", "ETFS", "BYMA", "ARS", term) for term in ("INMEDIATA", "A-24HS")]
    scopes = {(k[0], k[1], k[4]): {"identity": k, "priority": "WARM"} for k in keys}
    first, second = tuple(scopes)
    dispatch = Dispatch(tuple(scopes), scopes, {}, GEN)
    dispatch.record(first, AT, "BEFORE_REST", DEFERRED)
    dispatch.record(second, AT, "TRADE_REFRESH", "IOL_TRADE_SAMPLE_ABSENT")
    rows = dispatch.finish(AT)
    assert [r["identity"] for r in rows] == keys and not any(r["read_started"] for r in rows)
    assert [r["reason"] for r in rows] == [DEFERRED, "IOL_TRADE_SAMPLE_ABSENT"]


def test_resume_requires_current_authenticated_native_trade_and_does_not_create_a_read():
    from rc6_dynamic_universe.iol_dispatch import resume_fresh
    metrics = {"authenticated": True, "trade_stream_state": "SUBSCRIBED", "session_generation": GEN}
    last = {"paper_family_scan": {"outcomes": [{"identity": KEYS[1], "reason": "IOL_HTTP_401",
            "stage": "NOT_DISPATCHED", "at": AT.isoformat(), "read_started": False}]}}
    rows = [{"identity": k} for k in KEYS[:2]]
    current = {k: "WARM" for k in KEYS[:2]}
    assert resume_fresh(rows, current, last, metrics, at=AT)[0] == rows[::-1]
    assert resume_fresh(rows, current, last, dict(metrics, authenticated=False), at=AT) == (rows, [])
    assert resume_fresh(rows, {KEYS[0]: "WARM"}, last, metrics, at=AT) == (rows, [])
    assert resume_fresh(rows, current, last, metrics, at=AT+timedelta(minutes=20)) == (rows, [])


@pytest.mark.parametrize("currency,symbol", [("ARS", "AA"), ("USD_MEP", "AAD"), ("USD_CCL", "AAC")])
def test_dynamic_hot_turn_requires_unspent_capacity_confirmed_pair_and_broker_controls(monkeypatch, currency, symbol):
    import rc6_operator_family_hold as holds
    key = (symbol, "CEDEARS", "BYMA", currency, "INMEDIATA")
    request = (symbol, key[1], key[4])
    at = AT.isoformat()
    row = {"identity": key, "state": "HOT", "signal_result": "SAMPLES_READY", "rejection_reason": [],
           "entry_authority": False, "exit_priority": False, "strategy_source_at": at, "book_at": at,
           "pipeline": dict(CATALOG_READY=True, TRADEABLE=True, STRATEGY_ELIGIBLE=True,
                            SIGNAL_READY=True, OBSERVABLE=True)}
    engine = {"telemetry": [row], "selected": [key]}
    monkeypatch.setattr(iol_capacity, "_verified_paper_engine", lambda *args: engine)
    monkeypatch.setattr(observer, "now_iso", lambda: at)
    capacity = {"reason_codes": [], "status": iol_capacity.CAPACITY_STATUS, "safe_limit": 2, "expires_at":
                (AT + timedelta(seconds=60)).isoformat(), "measured_identities": [key], "evidence_digest": GEN}
    pair = [list(key), at, at, at, GEN]

    def entry(*, sample=pair, window=(True, ""), room=2):
        plan = {"iol_rest_budget": {"scanner_batch_limit": 2}, "opening_identities": [B], "warm_slots": room,
                "cold": [], "read_scopes": [], "feasible": True, "iol_adaptive_batch": {"dispatch_limit": 2},
                "iol_equity_owner": GEN, "iol_ranking_at": at}
        selected, plan = iol_capacity.prioritize_paper_equities((B, C), plan, {request: key, B: KEYS[1], C: KEYS[2]},
                                                                [], capacity, {}, as_of=at)
        assert selected == (request, B) and plan["opening_identities"] == [B]
        return observer._scanner_quote_entry_options(request, focus={"matched": [B]}, pair=sample,
            feasibility={"feasible": True, "active_plan": plan}, confirmed_pair=bool(sample), cedear_window=window)

    assert entry()["allow_new_openings"]
    assert not entry(sample=None)["allow_new_openings"]
    assert not entry(sample=[*pair[:-1], 'b' * 64])["allow_new_openings"]
    assert not entry(sample=[[symbol, key[1], key[2], "USD", key[4]], *pair[1:]])["allow_new_openings"]
    assert not entry(room=1)["allow_new_openings"]
    assert not entry(window=(False, "CEDEAR_WINDOW_CLOSED"))["allow_new_openings"]
    row["rejection_reason"] = ["EXCLUDED"]
    assert not entry()["allow_new_openings"]
    row["rejection_reason"] = []
    monkeypatch.setattr(holds, "OPERATOR_PAPER_ENTRY_HOLDS", frozenset({"CEDEARS"}))
    assert not entry()["allow_new_openings"]
    monkeypatch.setattr(holds, "OPERATOR_PAPER_ENTRY_HOLDS", frozenset())
    monkeypatch.setattr(observer, "now_iso", lambda: (AT + timedelta(minutes=1)).isoformat())
    assert not entry()["allow_new_openings"]


def test_serial_route_p95_accounts_for_slow_book_without_out_of_scope_exit_cost():
    usage = {"latency_sample_count": 500, "latency_ms_p95": 110, "latency_by_route_ms": {
        "scanner/asset": {"n": 6, "p95": 80}, "scanner/quote": {"n": 6, "p95": 230},
        "scanner/depth": {"n": 6, "p95": 1400}, "exit_reader/depth": {"n": 1, "p95": 4100}}}
    estimate, setup = observer._iol_batch_service({"wire_usage": usage}, {}, AT, .1, 3, 250)
    assert estimate == pytest.approx(1.73)
    assert setup == .25
    usage["latency_by_route_ms"]["scanner/depth"]["p95"] = float("nan")
    assert observer._iol_batch_service({"wire_usage": usage}, {}, AT, .1, 3, 250)[0] == pytest.approx(.44)
