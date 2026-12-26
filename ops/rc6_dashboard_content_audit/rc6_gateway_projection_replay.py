"""Paired, synthetic gateway projection/cadence benchmark (no service or wire).

The 17,585 rows are a fixture sized to the #322 observed catalog-row count,
not actual instruments. The 60s health/status cadence is synthetic. Baseline
15s scheduling is modeled from its source; actual projection, scope refresh,
stream pool sync and control dispatch execute in both frozen implementations.
Success is restricted to exact held EXIT budget and post-demand catalog
parity. Intentional dormant/full scope residency differences are reported.
"""
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import resource
import sqlite3
import sys
import time
from types import SimpleNamespace

CATALOG_ROWS = 17585
IDLE_SECONDS = 60
FIXTURE_FIELDS = ("symbol", "asset_class", "market", "currency", "settlement")


def _sha(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _memory():
    result = {"process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    for line in Path("/proc/self/smaps_rollup").read_text().splitlines():
        if line.startswith("Pss:"):
            result["process_end_pss_kib"] = int(line.split()[1])
    assert "process_end_pss_kib" in result
    return result


def _elapsed(wall, cpu):
    return {"wall_ms": (time.perf_counter_ns() - wall) / 1e6,
            "cpu_ms": (time.process_time_ns() - cpu) / 1e6}


def _scope_digest(owner):
    scope = owner._scope
    return _sha({"scanner": sorted(scope.allowed["scanner"]),
                 "exit_reader": sorted(scope.allowed["exit_reader"]),
                 "references": sorted(scope.reference_allowed),
                 "verified_t1": sorted(scope.verified_t1),
                 "daily_only": sorted(scope.daily_only),
                 "stream_identities": sorted((list(key), list(value))
                                             for key, value in scope.stream_identities.items()),
                 "opened": list(scope.opened),
                 "planned_exit_calls": scope.planned_exit_calls,
                 "exit_scope_sha256": scope.opened_digest})


def _counts(owner):
    scope = owner._scope
    return {"scanner_keys": len(scope.allowed["scanner"]),
            "exit_keys": len(scope.allowed["exit_reader"]),
            "reference_keys": len(scope.reference_allowed),
            "stream_transport_keys": len(scope.stream_identities),
            "opened_positions": len(scope.opened)}


def run():
    import bu_instrument_catalog as catalog
    import bv_paper_runtime as runtime
    from iol_rest_readonly_rc6 import IOLRestReadOnly
    from iol_shadow_collector_rc6 import CollectionPolicy, RateGovernor
    from rc6_iol_market_gateway import IOLMarketGateway
    from rc6_iol_trade_stream import IOLTradeStreamPool
    from rc6_sector_coverage import StreamCandidateHints
    from rc6_iol_daily_eod import latest_complete_session
    # Exact same test source on both image SHAs; no retained raw broker rows.
    from tests.test_rc6_303_catalog_identity import NOW, DEBT, _add, _mixed_catalog

    def forbid(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
            raise RuntimeError("GATEWAY_PROJECTION_NETWORK_OR_PROCESS_DENIED")
    sys.addaudithook(forbid)

    # Private in-memory fixture, never a runtime DB or source data file.
    uri = "file:rc6-offhost-projection-fixture?mode=memory&cache=shared"
    keeper = sqlite3.connect(uri, uri=True)
    catalog.init_schema(SimpleNamespace(connect=lambda: keeper))
    with keeper:
        keeper.execute("""CREATE TABLE candidate_identity_v2(
            ticker,instrument_type,market,currency,settlement,can_simulate,status,detail,
            checked_at,PRIMARY KEY(ticker,instrument_type,market,currency,settlement))""")
        _add(keeper, DEBT)
        _mixed_catalog(keeper)
        n = keeper.execute("SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0]
        assert 0 < n <= CATALOG_ROWS
        for i in range(CATALOG_ROWS - n):
            _add(keeper, (f"EXTRA{i:05}", "ACCIONES", "BYMA", "ARS", "A-24HS"))
        assert keeper.execute("SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0] == CATALOG_ROWS
    keeper.execute("PRAGMA query_only=ON")
    catalog._EOD_VERIFIED_ROWS = frozenset()
    catalog._SCANNER_VERIFIED_ROWS = frozenset()

    io = {"connections": 0, "statements": 0}
    def connect():
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        io["connections"] += 1
        def counted(_):
            io["statements"] += 1
        conn.set_trace_callback(counted)
        return conn

    # Two synthetic held positions of the same exact key. Duplicate positions
    # must continue reserving two independent EXIT demand obligations.
    positions = [dict(zip(FIXTURE_FIELDS, DEBT)), dict(zip(FIXTURE_FIELDS, DEBT))]
    state_dir = Path("/tmp/rc6-offhost-projection-absent")
    assert not state_dir.exists()
    store = SimpleNamespace(path=str(state_dir / "never-created.sqlite"), connect=connect,
                            exit_positions=lambda: (positions, []))
    sec = 0
    clock = lambda: float(sec)
    wall_clock = lambda: NOW + timedelta(seconds=sec)
    hints = StreamCandidateHints()
    lazy = hasattr(runtime, "_IOLScopeCadence")
    assert (not lazy or runtime._iol_scope_idle(NOW))
    prohibited_calls = 0
    class RejectWire:
        def open(self, *args, **kwargs):
            nonlocal prohibited_calls
            prohibited_calls += 1
            raise AssertionError("PROJECTION_NO_HTTP")
    def reject_stream(*args, **kwargs):
        nonlocal prohibited_calls
        prohibited_calls += 1
        raise AssertionError("PROJECTION_NO_STREAM_CONNECTION")

    governor = RateGovernor(CollectionPolicy(max_calls_per_minute=120, min_interval_seconds=.5),
                            clock=clock, max_wait_seconds=1, adaptive=False)
    rest = IOLRestReadOnly(state_dir / "rest", config=state_dir / "no-config",
                           allow_renew=False, governor=governor, opener=RejectWire())
    pool = IOLTradeStreamPool(rest.stream_bearer, clock=wall_clock, active=lambda: False,
                              connect=reject_stream)
    projection_calls = {"full": 0, "dormant": 0}

    def project(at, dormant=False):
        daily = set()
        if dormant:
            projection_calls["dormant"] += 1
            allowed, opened, references, t1 = runtime._iol_gateway_dormant_scopes(store, hints=hints)
        else:
            projection_calls["full"] += 1
            kwargs = {"quiet_keys_only": runtime._iol_scope_idle(at)} if lazy else {}
            allowed, opened, references, t1 = runtime._iol_gateway_scopes(
                store, now=at, daily_only=daily, hints=hints, **kwargs)
        return dict(allowed=allowed, opened=opened, reference_allowed=references,
                    verified_t1=t1, daily_only=daily, live_candidates=hints.candidates)

    start, cpu = time.perf_counter_ns(), time.process_time_ns()
    owner = IOLMarketGateway(rest, socket_path=state_dir / "never-bound.sock",
                             supervisor_pid=os.getpid(), clock=wall_clock,
                             trade_stream=pool, scheduled_references=True,
                             collector_slots_per_minute=20, **project(NOW, dormant=lazy))
    if lazy:
        owner.catalog_projection_mode = "DORMANT_EXIT_ONLY"
        def refresh(at):
            owner.refresh_scope(**project(at))
            owner.catalog_projection_mode = "FULL"
        def retire(at):
            owner.refresh_scope(**project(at, dormant=True))
            owner.catalog_projection_mode = "DORMANT_EXIT_ONLY"
        cadence = runtime._IOLScopeCadence(owner, refresh, retire, clock=clock,
                                           wall_clock=wall_clock, initial_quiet=True)
        owner.scope_refresh_on_demand = lambda: cadence.ensure(demand=True)
    else:
        # Exact baseline source schedules once every 15s from owner startup.
        # Model this clock only; no simulated/real worker or server thread.
        next_refresh = 15
    initial = {"timing": _elapsed(start, cpu), "counts": _counts(owner), **_memory()}

    start, cpu = time.perf_counter_ns(), time.process_time_ns()
    status_wall = []
    held_proof = None
    for sec in range(1, IDLE_SECONDS + 1):
        if lazy:
            assert cadence.ensure()
        elif sec >= next_refresh:
            owner.refresh_scope(**project(wall_clock()))
            next_refresh = sec + 15
        status_start = time.perf_counter_ns()
        reply = owner.dispatch({"op": "owner_status"})
        status_wall.append((time.perf_counter_ns() - status_start) / 1e6)
        assert reply["state"] == "OPEN" and reply["authenticated"] is False
        assert reply["wire_attempts"] == 0 and reply["exit_wire_plan"]["position_count"] == 2
        assert reply["exit_wire_plan"]["protected_calls"] == reply["exit_wire_plan"]["uncached_calls"]
        proof = reply["exit_wire_plan"]
        if held_proof is None:
            held_proof = proof
        assert proof == held_proof
    idle = {"timing": _elapsed(start, cpu), "counts": _counts(owner), **_memory(),
            "status_poll_wall_median_ms": median(status_wall), "status_poll_count": len(status_wall),
            "projection_calls_including_startup": dict(projection_calls), "sqlite_reads": dict(io)}
    if lazy:
        assert idle["projection_calls_including_startup"] == {"full": 0, "dormant": 1}
        assert idle["sqlite_reads"] == {"connections": 0, "statements": 0}
        assert idle["counts"]["scanner_keys"] == idle["counts"]["reference_keys"] == 0
        assert idle["counts"]["exit_keys"] == 1
    else:
        assert idle["projection_calls_including_startup"] == {"full": 5, "dormant": 0}
        assert idle["sqlite_reads"]["connections"] > 0 and idle["counts"]["scanner_keys"] > 0

    # A legitimate, dated scope-dependent request may hydrate despite CLOSED.
    # Stop before any native read: check the real reference calendar and exact
    # scope guard, never invent a bearer, asset response, or order.
    sec = IDLE_SECONDS + 1
    complete = latest_complete_session(wall_clock(), "BCBA")
    assert complete == NOW.date()
    args = {"symbol": DEBT[0], "market": "BCBA", "session": complete.isoformat()}
    start, cpu = time.perf_counter_ns(), time.process_time_ns()
    if lazy:
        owner._scope_demand_precheck("collector", "get_daily_eod_reference", args)
    owner._require_read_window("collector", "get_daily_eod_reference", args)
    demand = {"timing": _elapsed(start, cpu), "counts": _counts(owner), **_memory(),
              "scope_sha256": _scope_digest(owner), "projection_calls": dict(projection_calls)}
    assert DEBT in owner._scope.reference_allowed and DEBT in owner._scope.allowed["exit_reader"]
    assert len(owner._scope.opened) == 2 and owner._scope.opened_digest == held_proof["scope_sha256"]
    assert demand["counts"]["scanner_keys"] > 0
    if lazy:
        assert owner.catalog_projection_mode == "FULL" and projection_calls["full"] == 1

    # After 60s without a scope-dependent demand, the exact candidate cadence
    # retires the complete projection, preserving held EXIT identities/budget.
    start, cpu = time.perf_counter_ns(), time.process_time_ns()
    for sec in range(IDLE_SECONDS + 2, 2 * IDLE_SECONDS + 2):
        if lazy:
            assert cadence.ensure()
        elif sec >= next_refresh:
            owner.refresh_scope(**project(wall_clock()))
            next_refresh = sec + 15
    retired = {"timing": _elapsed(start, cpu), "counts": _counts(owner), **_memory(),
               "projection_calls": dict(projection_calls), "sqlite_reads": dict(io)}
    if lazy:
        assert owner.catalog_projection_mode == "DORMANT_EXIT_ONLY"
        assert retired["projection_calls"] == {"full": 1, "dormant": 2}
        assert retired["counts"]["scanner_keys"] == retired["counts"]["reference_keys"] == 0
    assert owner.dispatch({"op": "owner_status"})["exit_wire_plan"] == held_proof

    assert not owner.socket_bound and not state_dir.exists()
    assert not prohibited_calls and rest.wire_attempts == rest.oauth_attempts == governor.calls_total == 0
    assert keeper.execute("PRAGMA query_only").fetchone()[0] == 1
    assert keeper.execute("SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0] == CATALOG_ROWS
    keeper.close()
    return {"scope": "SYNTHETIC_CATALOG_17585_ROWS_ACTUAL_PROJECTION_STREAM_SYNC_CONTROL_DISPATCH",
            "fixture_rows": CATALOG_ROWS, "synthetic_idle_seconds": IDLE_SECONDS,
            "scheduler": "ACTUAL_CANDIDATE_CADENCE" if lazy else "MODELED_BASELINE_15S_REFRESH",
            "baseline_scheduler_source_model_only": not lazy,
            "initial": initial, "idle": idle, "demand": demand, "retired": retired,
            "parity_sha256": _sha({"held_exit_proof": held_proof, "demand_scope_sha256": demand["scope_sha256"]}),
            "wire_calls": 0, "operational_state_writes": 0, "socket_bound": False,
            "real_orders_sent": 0, **_memory()}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, allow_nan=False))
