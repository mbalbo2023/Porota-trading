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
    engine = {"telemetry": [{"identity": target, "state": "WARM", "entry_authority": False, "exit_priority": False,
              "pipeline": {"TRADEABLE": True, "STRATEGY_ELIGIBLE": True}}], "selected": [target]}
    monkeypatch.setattr(iol_capacity, "_verified_paper_engine", lambda *a: engine)
    measured = {**capacity((KEYS[:1], KEYS[1:3], KEYS)), "status": "PAPER_OPERATIONAL_CAPACITY",
                "mode": "PRODUCTION_PAPER"}
    for limit in (2, 3):
        plan = {"iol_rest_budget": {"scanner_batch_limit": limit}, "opening_identities": opened,
                "cold": [], "read_scopes": []}
        result, out = iol_capacity.prioritize_paper_equities(
            tuple(exact)[:limit], plan, exact, opened, measured, {}, as_of=OPEN)
        assert result[:2] == tuple(opened) and len(result) == limit
        assert out["iol_paper_selection"]["pinned_equity_slots"] == 0
        assert out["iol_paper_selection"]["promoted_slots"] == limit - 2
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


def test_paper_metrics_require_current_worker_without_certifying_cold_archive(tmp_path, monkeypatch):
    from scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE
    from be_paper_engine import PaperStore
    from rc6_paper_selection_contract import root as paper_root
    from tests.test_rc6_live_selection_dashboard import publish_paper

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return OPEN
    ns = {"__name__": "metrics_test"}
    exec(compile(CONTAINER_PROBE, "<rc6-metrics>", "exec"), ns)
    ns["datetime"] = Clock
    monkeypatch.setenv("POROTA_BUILD_SHA", SOURCE)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    database=tmp_path/"paper.db"
    PaperStore(database)
    publish(tmp_path, make_live(capacity()))
    measure=ns["paper_selection_metrics"]
    worker={"pid_alive":True,"pid":42,"started_at":(OPEN-timedelta(seconds=60)).isoformat()}
    assert measure(paper_root(database),worker,SOURCE,TREE,database=database)["state"]=="NO_VERIFICADO"
    publish_paper(database,make_live(capacity()))
    result=measure(paper_root(database),worker,SOURCE,TREE,database=database)
    assert result["state"]=="PAPER_OPERATIONAL_SELECTION" and result["entry_authority"] is False
    assert result["dataset_identity_verified"] is True and result["real_orders_sent"]==0
    assert measure(paper_root(database),worker,SOURCE,"f"*40,database=database)["state"]=="NO_VERIFICADO"
    worker["started_at"]=(OPEN+timedelta(seconds=1)).isoformat()
    assert measure(paper_root(database),worker,SOURCE,TREE,database=database)["state"]=="NO_VERIFICADO"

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


def test_shadow_index_reuses_only_one_exact_publication_and_rechecks_each_clock(tmp_path):
    import json
    import os
    import iol_shadow_decision_input_rc6 as adapter

    path = tmp_path / "iol_shadow_latest.json"
    row = {"symbol": "GGAL", "state": "READY", "captured_at": OPEN.isoformat(),
           "quote": {"provider_observed_at": OPEN.isoformat(), "last": 100},
           "primary_comparison": {"source": ["native"]}}
    data = {"schema_version": 3, "source": "IOL_REST", "progress": {"cycle_id": 2},
            "symbols": [row, dict(row, symbol="BMA"), dict(row, quote={"last": 55})]}
    path.write_text(json.dumps(data))
    def read(symbol, seconds=0):
        return adapter.read_for_decision(symbol, root=tmp_path, now=OPEN + timedelta(seconds=seconds))
    before = adapter._index.cache_info()
    first = read("GGAL")
    assert first["quote"]["last"] == 100 and first["freshness"] == "FRESH"
    first["comparison"]["source"].clear()
    first["coverage"].clear()
    assert read("BMA")["quote"]["last"] == 100
    later = read("GGAL", 121)
    assert later["freshness"] == "STALE" and later["comparison"]["source"] == ["native"]
    assert later["coverage"]["cycle_id"] == 2
    assert adapter._index.cache_info().misses == before.misses + 1
    replacement = tmp_path / "replacement"
    row["quote"]["last"] = 101
    replacement.write_text(json.dumps(data))
    same_time = path.stat().st_mtime_ns
    os.utime(replacement, ns=(same_time, same_time))
    assert replacement.stat().st_size == path.stat().st_size
    os.replace(replacement, path)
    assert read("GGAL")["quote"]["last"] == 101
    path.write_text("{")
    assert read("GGAL")["state"] == "UNAVAILABLE"
    path.unlink()
    assert read("GGAL")["state"] == "UNAVAILABLE"


def test_hold_evidence_reads_shadow_before_lock_and_commits_atomically(tmp_path, monkeypatch):
    import sqlite3
    from decimal import Decimal
    from be_paper_engine import PaperStore
    from tests.test_decision_evidence_snapshots_rc6 import quote
    import iol_shadow_decision_input_rc6 as adapter

    store = PaperStore(tmp_path / "decision.db")
    reads = []
    def read(symbol):
        with sqlite3.connect(store.path, timeout=0) as second:
            second.execute("BEGIN IMMEDIATE")
            second.rollback()
            reads.append(symbol)
        return {"symbol": symbol, "state": "UNAVAILABLE"}
    monkeypatch.setattr(adapter, "read_for_decision", read)
    assert store.record_decision("test-hold", quote(), "HOLD", Decimal("0"), "TEST", {})
    assert reads == ["GGAL"]
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM decision_evidence_snapshots").fetchone()[0] == 1
    def reject(*args):
        raise ValueError("failed freeze")
    monkeypatch.setattr("be_paper_engine._insert_evidence_snapshot", reject)
    with pytest.raises(ValueError, match="failed freeze"):
        store.record_decision("test-fail", quote(), "HOLD", Decimal("0"), "TEST", {})
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_decisions").fetchone()[0] == 1


def test_collector_stages_new_batch_until_progress_and_generation_are_ready(tmp_path, monkeypatch):
    import json
    from iol_shadow_collector_rc6 import run_batch
    from scripts import rc6_iol_shadow_collect as collector
    from tests.test_iol_shadow_collector_rc6 import FakeClient, policy

    monkeypatch.setattr(collector, "DEFAULT_ROOT", tmp_path)
    path = tmp_path / "iol_shadow_latest.json"
    path.write_text('{"progress": {"cycle_id": 1}}')
    batch = run_batch(["YPFD"], FakeClient(), root=tmp_path, policy=policy(), publish_cache=False)
    assert json.loads(path.read_text()) == {"progress": {"cycle_id": 1}}
    cycle = collector._commit_rotation(["YPFD"], "abc", 0, ["YPFD"], {"cycle_id": 2}, persist=False)
    assert not (tmp_path / "iol_shadow_rotation.json").exists()
    collector._publish_progress(["YPFD"], ["YPFD"], "OBSERVER_OPERATIONAL_CATALOG", "abc", cycle, {}, batch)
    snapshot = json.loads(path.read_text())
    assert snapshot["progress"]["cycle_id"] == 2 and snapshot["symbols"][0]["symbol"] == "YPFD"


@pytest.mark.parametrize("currency,links,reason", [
    ("USD_MEP", None, "LINKS_ABSENT"),
    ("USD_CCL", [], "LINKS_INVALID"),
    ("USD_MEP", {"cable": "OTHER"}, "LINK_MISSING"),
    ("USD_CCL", {"cable": "OTHER"}, "LINK_MISMATCH"),
    ("USD_CCL", {"cable": "AAA", "dollar": "AAA"}, "LINK_DUPLICATE"),
])
def test_dollar_venue_holds_keep_only_bounded_reason_digest_and_clock(currency, links, reason):
    from rc6_iol_market_data import IOLMarketReader
    from rc6_ppi_shared_feed import _sha
    key = ("AAA", "ACCIONES", "BYMA", currency, "A-24HS")
    asset = {"symbol": key[0], "market": "BCBA", "currency": "USD", "type": "ACCIONES",
             "related_symbols": links, "unrelated": "private"}
    def capture(endpoint, identity):
        assert endpoint == "asset" and identity == key
        return asset, OPEN
    reader = IOLMarketReader(None, capture=capture, gateway_evidence=True)
    with pytest.raises(IOLRestError, match="IOL_ASSET_DOLLAR_VENUE_UNVERIFIED") as veto:
        reader.observe(key)
    assert veto.value.scanner_evidence == {"venue_reason": reason, "asset_sha256": _sha(asset),
        "asset_at": OPEN.isoformat(), "venue_field": "dollar" if currency == "USD_MEP" else "cable"}


@pytest.mark.parametrize("currency,field,reason", [
    ("USD_MEP", "dollar", "LINKS_ABSENT"), ("USD_CCL", "cable", "LINK_MISMATCH")])
def test_venue_rejection_survives_gateway_without_asset_or_promotion(tmp_path, tmp_path_factory,
                                                                    monkeypatch, currency, field, reason):
    from tests.test_rc6_iol_dollar_venues import MEP, CCL
    from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register

    key = MEP if currency == "USD_MEP" else CCL
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (owner, client, transport, _):
        register(client, "scanner")
        transport.currency = "USD"
        if key == CCL:
            transport.overrides[key[0]] = {"related_symbols": {"cable": "OTHER"}}
        request = client._request
        wire = {}

        def save_request(*args, **kwargs):
            wire.update(request(*args, **kwargs))
            return wire

        monkeypatch.setattr(client, "_request", save_request)
        with pytest.raises(IOLRestError, match="IOL_ASSET_DOLLAR_VENUE_UNVERIFIED") as error:
            client.market_read("asset", key, consumer="scanner", priority="HOT")
        diag = error.value.scanner_evidence
        assert set(diag) == {"venue_field", "venue_reason", "asset_at", "asset_sha256"}
        assert (diag["venue_field"], diag["venue_reason"]) == (field, reason)
        assert len(diag["asset_sha256"]) == 64 and datetime.fromisoformat(diag["asset_at"]).tzinfo
        assert not owner._assets and not owner._last_scanner_books
        assert "payload" not in wire and "receipt_sha256" not in wire and wire["paper_ready"] is False
        monkeypatch.setattr(client, "_request", lambda *a, **kw: wire)
        for other in ((key[0] + "X", *key[1:]), key):
            if other == key:
                wire["scanner_evidence"]["asset_sha256"] = "0" * 64
            with pytest.raises(IOLRestError, match="IOL_GATEWAY_RECEIPT_UNVERIFIED"):
                client.market_read("asset", other, consumer="scanner", priority="HOT")
