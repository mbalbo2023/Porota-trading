"""#299. Missing frozen metrics do not erase verified activity or grant a turn."""
from datetime import timedelta
import json
import sqlite3

import pytest

from bl_candle_engine import archive_raw
from rc6_dynamic_universe.common import digest, identity
from rc6_dynamic_universe.orchestrator import EnginePolicy, UniverseOrchestrator
from rc6_iol_intraday import TRADE_SAMPLE_IDENTITY_SQL
from tests.test_rc6_live_selection_dashboard import KEYS, OPEN, iol_capacity
from tests.test_rc6_postflight_290 import dispatch
from tests.test_rc6_shadow_preopen_runtime import A, AS_OF, _books, _make_database, _rank, _read, _sessions


def _archive(tmp_path, *, mutation=None):
    path = _make_database(tmp_path / "archive.db")
    _books(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE market_snapshots SET source='IOL_REST'")
        db.execute(f"""CREATE INDEX idx_iol_trade_sample_identity_time
                   ON historical_raw_archive({TRADE_SAMPLE_IDENTITY_SQL},recorded_at,id)
                   WHERE origin='IOL_REST_TRADE_SAMPLE' AND quality='SAMPLED'""")
        for day in _sessions()[-10:]:
            key = list(identity(A))
            if mutation == "term":
                key[4] = "INMEDIATA"
            receipt = digest((day, key))
            body = dict(identity=key, trade_at=day+"T19:59:43+00:00", price="100", wire_sha256=receipt,
                        iol_day_counter={"gateway_generation": "a"*64, "stream_session": "b"*64,
                                         "nominals": "68"})
            if mutation == "wire":
                body["wire_sha256"] = "c"*64
            if mutation == "counter":
                body["iol_day_counter"].pop("gateway_generation")
            if mutation == "clock":
                body["trade_at"] = day+"T19:59:59+00:00"
            if mutation == "stale":
                body["trade_at"] = day+"T19:57:00+00:00"
            for t in ("19:59:46", "19:59:48"):
                archive_raw(db, origin="IOL_REST_TRADE_SAMPLE", row_key=receipt,
                            recorded_at=day+"T"+t+"+00:00", quality="SAMPLED", payload=body)
        if mutation == "hash":
            db.execute("UPDATE historical_raw_archive SET body_hash='broken'")
        if mutation == "index":
            db.execute("DROP INDEX idx_iol_trade_sample_identity_time")
    return path


def test_archived_iol_print_proves_only_one_session_of_activity(tmp_path):
    path = _archive(tmp_path)
    original = path.read_bytes()
    data = _read(path, knowledge_cutoff=AS_OF)
    assert path.read_bytes() == original
    assert data["quality"]["iol_archived_activity_only"] == 10
    assert len(data["history"]) == len({r["session"] for r in data["history"]}) == 10
    row = _rank(data)["rows"][0]
    assert row["components"]["activity20"]["lower_bound"] == .5
    assert row["components"]["activity5"]["value"] == 1
    assert row["reason_codes"] == ["DEPTH_NO_VERIFICADO", "LIQUIDITY_UNITS_NO_VERIFICADO"]
    assert not row["tradeable"] and row["components"]["median_volume"]["value"] is None
    data["history"][0].pop("receipt_sha256")
    assert "INSUFFICIENT_ACTIVITY_EVIDENCE" in _rank(data)["rows"][0]["reason_codes"]
    assert not _read(path)["history"]


@pytest.mark.parametrize("mutation", ["term", "clock", "stale", "hash", "wire", "counter", "index"])
def test_archived_sample_needs_exact_identity_clocks_hash_and_index(tmp_path, mutation):
    data = _read(_archive(tmp_path, mutation=mutation), knowledge_cutoff=AS_OF)
    assert not data["history"] and not data["quality"]["iol_archived_activity_only"]
    assert not data["quality"]["read_errors"]


MISSING = ["DEPTH_NO_VERIFICADO", "LIQUIDITY_UNITS_NO_VERIFICADO", "INSUFFICIENT_ACTIVITY_EVIDENCE"]


def _plan(*, family="ACCIONES", bad=None, previous=None, event=False):
    keys = [[key[0], family, *key[2:]] for key in KEYS]
    target = keys[1]
    rows = [{"identity": target, "tradeable": False,
             "reason_codes": ["LOW_LIQUIDITY"] if bad == "adverse" else MISSING}]
    if bad == "qualified":
        rows.append({"identity": keys[2], "tradeable": True, "reason_codes": []})
    opening = OPEN - timedelta(hours=1)
    prior = (opening - timedelta(days=1)).isoformat()
    payload = dict(rows=rows, frozen_at=prior, cutoff=prior, session_open=opening.isoformat())
    catalog = [dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), row["identity"]),
                    status="AVAILABLE", capability="READY_PAPER") for row in rows]
    planner = UniverseOrchestrator(catalog, policy=EnginePolicy(engine="EQUITY_SPOT", warmup_samples=3))
    capacity = iol_capacity(baskets=(keys, keys, keys))
    observations = []
    for seconds in (107, 34, 6):
        start = OPEN - timedelta(seconds=seconds)
        obs = dict(identity=target, source="IOL_REST", endpoint="current", is_trade=True, useful=True,
                   book_useful=True, source_at=start.isoformat(), book_at=(start+timedelta(seconds=1)).isoformat(),
                   received_at=(start+timedelta(seconds=6)).isoformat(), fields=dict(price=100, spread_bps=20))
        observations.append(obs)
    if bad == "duplicate":
        observations[0] = dict(observations[1])
    if bad == "radar":
        observations[0]["endpoint"] = "radar"
    if bad == "old":
        observations[0].update(source_at=(OPEN-timedelta(seconds=301)).isoformat(), useful=False)
    if bad == "book":
        observations[-1]["book_useful"] = False
    if bad == "spread":
        observations[-1]["fields"]["spread_bps"] = 51
    if bad == "mismatch":
        observations[-1]["book_at"] = OPEN.isoformat()
    if bad == "hold":
        capacity["status"] = "NO_VERIFICADO"
    params = dict(at=OPEN, session_open=opening, frozen=dict(payload=payload, digest=digest(payload)),
                  capacity=capacity, observations=observations, market_provider="IOL_REST",
                  events=[dict(identity=target, at=OPEN, promotion_candidate=True)] if event else [])
    plan = planner.plan(**params, previous=previous)
    assert params["frozen"]["digest"] == digest(payload)
    report = dict(as_of=OPEN.isoformat(), mode="SHADOW", status="SHADOW_OBSERVING", phase="OPEN",
                  real_orders_sent=0, real_routes="NOT_CALLED", engines={"EQUITY_SPOT": plan})
    return capacity, report, plan


@pytest.mark.parametrize("family", ["ACCIONES", "CEDEARS"])
def test_irregular_trades_only_use_spare_observation_room(family):
    _, _, plan = _plan(family=family)
    row = plan["telemetry"][0]
    assert row["state"] == "WARM" and row["promotion_reasons"] == ["IOL_RECENT_TRADES_OBSERVATION_ONLY"]
    assert row["pipeline"]["TRADEABLE"] is row["pipeline"]["SIGNAL_READY"] is row["entry_authority"] is False
    assert row["iol_sampling_pair"]["missing_preopen"] == MISSING
    assert len(row["iol_sampling_pair"]["observed_trade_clocks"]) == 3
    assert plan["hot_count"] == 0 and plan["warm_count"] == 1
    _, _, resumed = _plan(family=family, previous=json.loads(json.dumps(plan)), event=True)
    assert resumed["telemetry"][0]["state"] == "WARM"


def test_observation_has_no_hot_turn_or_opening():
    capacity, report, _ = _plan()
    scheduled = dispatch(capacity, report)
    assert scheduled["iol_shadow_selection"]["live_sampling_slots"] == 1
    assert not scheduled["iol_equity_turns"] and not scheduled["opening_identities"]


@pytest.mark.parametrize("change", ["duplicate", "newer", "expired", "qualified", "hot", "signal"])
def test_scanner_rechecks_activity_and_rejects_promoted_or_altered_receipt(change):
    capacity, report, plan = _plan()
    row = plan["telemetry"][0]
    clocks = row["iol_sampling_pair"]["observed_trade_clocks"]
    if change == "duplicate":
        clocks[0] = clocks[1]
    if change == "newer":
        clocks[-1] = OPEN.isoformat()
    if change == "expired":
        clocks[0] = (OPEN - timedelta(seconds=301)).isoformat()
    if change == "qualified":
        row["pipeline"]["TRADEABLE"] = True
    if change == "hot":
        row["state"] = "HOT"
    if change == "signal":
        row["pipeline"]["SIGNAL_READY"] = True
    rejected = dispatch(capacity, report)
    assert rejected["iol_shadow_selection"]["status"] == "BASELINE"
    assert rejected["iol_equity_exclusions"][0]["reason"] == "IOL_PAPER_PIPELINE_UNVERIFIED"


@pytest.mark.parametrize("bad", ["duplicate", "radar", "old", "book", "spread", "adverse", "hold",
                                  "mismatch", "qualified"])
def test_no_sampling_on_missing_proof_or_competing_qualified_prospect(bad):
    _, _, plan = _plan(bad=bad)
    row = plan["telemetry"][0]
    assert not row.get("iol_sampling_pair") and row["state"] == "DISCOVERY"
    if bad == "qualified":
        assert plan["telemetry"][1]["state"] == "WARM"
