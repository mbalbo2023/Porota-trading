"""#290 — menu navigation and read priority must have their own evidence."""
from datetime import timedelta
import sqlite3
from unittest.mock import Mock

import pytest

from rc6_dynamic_universe import iol_capacity as cap
from rc6_dynamic_universe.common import digest
from rc6_dynamic_universe.orchestrator import EnginePolicy, UniverseOrchestrator
from scripts import rc6_dashboard_playwright_postdeploy as dashboard
from rc6_paper_selection_contract import AUTHORITY, REPORT_SCHEMA, READY
from tests.test_rc6_live_selection_dashboard import OPEN, KEYS, iol_capacity, paper_capacity
from tests.test_rc6_shadow_preopen_runtime import _books, _make_database, _read


def test_old_daily_payload_does_not_consume_book_budget(tmp_path, monkeypatch):
    path = _make_database(tmp_path / "trading.sqlite")
    _books(path, explicit_units=True)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO production_history VALUES('A','ACCIONES','A-24HS','','','2020-01-02T21:00:00Z',1,'[]')")
        db.execute("INSERT INTO historical_raw_archive VALUES(NULL,'PPI_HISTORY','','','2020-01-02T21:00:00Z','','[]')")
    cut = _read(path)
    assert len(cut["preopen_observations"]) == 3
    for table in ("production_history", "historical_raw_archive"):
        assert cut["quality"]["source_rows_read"][table] == 0
    from rc6_shadow_runtime import preopen
    def interrupted(*args):
        raise sqlite3.OperationalError("interrupted")
    monkeypatch.setattr(preopen, "_read_daily", interrupted)
    partial = _read(path)
    assert len(partial["preopen_observations"]) == 3
    assert "trading:OperationalError" in partial["quality"]["unavailable_sources"]


def selection(*, reasons=("SOURCE_UNAVAILABLE", "SPREAD_NO_VERIFICADO"), changes=None, event=True,
              engine="EQUITY_SPOT", hot=False):
    key = KEYS[1]
    opening = OPEN - timedelta(hours=1)
    prior = (opening - timedelta(days=1)).isoformat()
    payload = dict(rows=[dict(identity=key, tradeable=False, reason_codes=list(reasons))],
                   frozen_at=prior, cutoff=prior, session_open=opening.isoformat())
    frozen = dict(payload=payload, digest=digest(payload))
    record = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), key),
                  status="AVAILABLE", capability="READY_PAPER")
    policy = EnginePolicy(engine=engine, warmup_samples=1)
    planner = UniverseOrchestrator([record], policy=policy)
    clocks = [(OPEN - timedelta(seconds=i)).isoformat() for i in (6, 5, 0)]
    obs = dict(identity=key, source="IOL_REST", endpoint="current", is_trade=True, useful=True,
               book_useful=True, source_at=clocks[0], book_at=clocks[1], received_at=clocks[2],
               fields=dict(price=100, spread_bps=20))
    obs.update(changes or {})
    events = [dict(identity=key, at=clocks[0], promotion_candidate=True)] if event else []
    capacity = iol_capacity()
    params = dict(at=OPEN, session_open=opening, frozen=frozen, capacity=capacity,
                  observations=[obs, dict(obs, endpoint='radar')],
                  events=events, market_provider="IOL_REST",
                  iol_windows={tuple(key): dict(samples=[clocks[0]], book_at=clocks[1])})
    selection = planner.plan(**params)
    if hot:
        previous = selection
        previous["instruments"][digest(key)]["selected_at"] = None
        selection = planner.plan(**params, previous=previous)
    assert frozen["digest"] == digest(payload)
    row = selection["telemetry"][0]
    assert row["pipeline"]["TRADEABLE"] is False and row["entry_authority"] is False
    capacity, report = paper_observation_report(capacity, engine, selection)
    return capacity, report, row


def paper_observation_report(capacity, engine, plan):
    """Bind the planner's synthetic calculation to the current PAPER consumer contract."""
    # The neutral mathematical planner uses SHADOW_RECOMMENDATION internally;
    # only the PAPER publication adapter relabels its measured capacity.
    plan["capacity"] = paper_capacity(plan["capacity"])
    return paper_capacity(capacity), dict(
        schema=REPORT_SCHEMA, as_of=OPEN.isoformat(), mode="PRODUCTION_PAPER",
        status=READY, phase="OPEN", selection_authority=AUTHORITY,
        source_identity="f"*64, entry_authority=False,
        source_database_effect="READ_ONLY", factual_execution="NOT_CALLED",
        production_limits_modified=False, provider_requests=0,
        real_orders_sent=0, real_routes="NOT_CALLED", engines={engine: plan})


def dispatch(capacity, report, at=OPEN):
    key = tuple(KEYS[1])
    request = (key[0], key[1], key[4])
    plan = dict(iol_rest_budget=dict(scanner_batch_limit=2), opening_identities=[], warm_slots=2,
                cold=[], read_scopes=[], feasible=True, iol_adaptive_batch={"dispatch_limit": 2},
                iol_ranking_at=OPEN.isoformat(), iol_equity_owner="a"*64)
    return cap.prioritize_paper_equities((request,), plan, {request: key}, [], capacity, report, as_of=at)[1]


@pytest.mark.parametrize("hot", (False, True))
def test_live_read_is_distinct_from_frozen_rank_and_entry(hot):
    capacity, report, row = selection(hot=hot)
    assert row["state"] == ("HOT" if hot else "WARM")
    plan = dispatch(capacity, report)
    assert plan["iol_paper_selection"]["status"] == "APPLIED"
    assert plan["iol_paper_selection"]["live_sampling_slots"] == 1
    assert plan["opening_identities"] == []
    if hot:
        t, b, r = row["iol_sampling_pair"]["clocks"]
        request = plan["iol_paper_priorities"][0]
        assert not cap.verified_equity_turn(plan, request, [KEYS[1], t, b, r, "a"*64], OPEN)
        later = OPEN + timedelta(seconds=1)
        assert cap.verified_equity_turn(plan, request, [KEYS[1], later, later, later, "a"*64], later)
        assert not cap.verified_equity_turn(plan, request, [KEYS[1], t, later, later, "a"*64], later)
    else:
        assert plan["iol_equity_turns"] == []
    row["iol_sampling_pair"]["clocks"][0] = OPEN.isoformat()
    assert dispatch(capacity, report)["iol_paper_selection"]["status"] == "BASELINE"


def test_same_observation_from_shadow_cannot_grant_paper_priority():
    capacity, report, _ = selection(hot=True)
    assert dispatch(capacity, report)["iol_paper_selection"]["status"] == "APPLIED"
    shadow = {**report, "mode": "SHADOW", "status": "SHADOW_OBSERVING"}
    rejected = dispatch(capacity, shadow)
    assert rejected["iol_paper_selection"]["status"] == "BASELINE"
    assert rejected["iol_paper_selection"]["reason_codes"] == ["IOL_PAPER_SELECTION_UNVERIFIED"]
    assert not rejected.get("iol_paper_priorities")
    assert not rejected.get("iol_equity_turns") and not rejected["opening_identities"]


@pytest.mark.parametrize("kw", [
    dict(event=False), dict(reasons=()), dict(reasons=["LOW_LIQUIDITY"]), dict(reasons=["STALE_QUOTES"]),
    dict(changes=dict(fields=dict(spread_bps=51))), dict(changes=dict(fields=dict(spread_bps=float("nan")))),
    dict(changes=dict(source_at=OPEN.isoformat())), dict(changes=dict(book_useful=False)),
    dict(changes=dict(is_trade=False)), dict(changes=dict(source="UNKNOWN")),
])
def test_no_read_promotion_for_adverse_or_mismatched_evidence(kw):
    capacity, report, row = selection(**kw)
    assert not row.get("iol_sampling_pair")
    assert dispatch(capacity, report)["iol_paper_selection"]["status"] == "BASELINE"


def test_scalping_needs_hot_and_rechecked_clock():
    for hot in (False, True):
        capacity, report, row = selection(engine="SCALPING", hot=hot)
        keys, _ = cap.paper_scalping_priority(capacity, report, as_of=OPEN, limit=1)
        assert bool(keys) == hot
        keys, _ = cap.paper_scalping_priority(capacity, report, as_of=OPEN + timedelta(seconds=116), limit=1)
        assert not keys


@pytest.mark.parametrize("mode", ("ok", "repeat", "wrong", "click", "changed", "status", "other"))
def test_only_retry_main_get_from_the_same_visible_menu(monkeypatch, mode):
    origin, target = "https://test.local/inicio", "https://test.local/cierre"
    page, link = Mock(url=origin), Mock()
    page.goto.return_value = Mock(status=503 if mode == "status" else 200, url=origin)
    link.count.return_value = 1
    link.get_attribute.return_value = "/otro" if mode == "changed" else "/cierre"
    proof = {}
    def click(*args):
        if "stage" not in proof:
            proof.update(stage="CLICK" if mode == "click" else "GET_RESPONSE", click_ms=28)
            if mode == "wrong":
                page.url = "https://test.local/logout"
            raise RuntimeError if mode == "other" else TimeoutError
        if mode == "repeat":
            raise TimeoutError
        return "second main-frame document"
    mocked = Mock(side_effect=click)
    monkeypatch.setattr(dashboard, "click_document", mocked)
    if mode == "ok":
        assert dashboard.menu_document(page, link, target, proof, TimeoutError) == "second main-frame document"
        assert proof["retry_after"]["click_ms"] == 28
    else:
        with pytest.raises(RuntimeError if mode == "other" else TimeoutError):
            dashboard.menu_document(page, link, target, proof, TimeoutError)
    assert mocked.call_count == (2 if mode in {"ok", "repeat"} else 1)
    if page.goto.called:
        assert page.goto.call_args.args == (origin,)
