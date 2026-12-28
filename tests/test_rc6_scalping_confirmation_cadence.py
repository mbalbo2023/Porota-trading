from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from threading import Event
from types import SimpleNamespace

import pytest

import cf_intraday_scalping as scalping
from be_paper_engine import PaperStore, Quote
from rc6_iol_market_data import iol_trade_stream_key
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_trading import scalping_status
from scripts.porota_rootless_host import Hold, runtime_environments


AT = datetime(2026, 12, 4, 18, 9, tzinfo=timezone.utc)
KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
GENERATION = "a" * 64


def test_release_uses_worker_limit_even_with_legacy_config():
    config = {"PAPER_INTRADAY_BATCH_LIMIT": "24"}
    dashboard = {"DASHBOARD_ACCESS_TOKEN": "fixture"}
    observer, view = runtime_environments(config, dashboard, "a" * 40, "b" * 40, provider="IOL_REST")
    assert int(observer["PAPER_INTRADAY_BATCH_LIMIT"]) == scalping.DEFAULT_INTRADAY_BATCH_LIMIT == 40
    assert view["PAPER_INTRADAY_BATCH_LIMIT"] == "40"
    # A stale PPI batch config must not reactivate the retired release path.
    with pytest.raises(Hold, match="RELEASE_MARKET_PROVIDER_INVALID"):
        runtime_environments(config, dashboard, "a" * 40, "b" * 40, provider="PPI")


@pytest.mark.parametrize("older_confirmation", [False, True])
def test_each_new_scoped_confirmation_wakes_a_mature_window_before_next_batch(tmp_path, monkeypatch, older_confirmation):
    store = PaperStore(tmp_path / "paper.db")
    scalping.init_schema(store)
    elapsed = 0
    ranked = []
    evaluated = []
    def clock():
        return AT + timedelta(seconds=elapsed)

    monkeypatch.setattr(scalping, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")

    def trade(at, counter):
        return {"trade_at": at.isoformat(), "received_at": at.isoformat(), "price": "100",
                "day_nominals": str(counter), "stream_session": "b" * 64,
                "transport_key": list(iol_trade_stream_key(KEY))}

    series = [trade(AT - timedelta(minutes=15-i), i+1) for i in range(16)]

    def confirm(sample, *, book=None):
        store.add_quote(Quote(symbol=KEY[0], asset_class=KEY[1], settlement=KEY[4], currency=KEY[3], market=KEY[2],
            last=Decimal(100), bid=Decimal(99), ask=Decimal(101), bid_size=Decimal(10), ask_size=Decimal(10),
            observed_at=clock().isoformat(), book_at=(book or clock()).isoformat(), trade_at=sample["trade_at"],
            last_kind="TRADE", metadata_source="IOL_REST",
            iol_trade_evidence={**sample, "identity": list(KEY), "gateway_generation": GENERATION}))

    if older_confirmation:
        confirm(series[-3])

    class Reader:
        def recent_trades(self, *, limit):
            ranked.append(limit)
            return [{"state": "TRADE_OBSERVED", "identity": KEY,
                     "trade_at": series[-1]["trade_at"], "received_at": series[-1]["received_at"],
                     "scalping_span": True}]

        def scalping_trades(self, key):
            assert key == KEY
            return series, GENERATION

        def close(self):
            pass

    monkeypatch.setattr("rc6_iol_market_gateway.connect_iol_gateway_reader", lambda *a, **k: Reader())
    monkeypatch.setattr("bu_instrument_catalog.iol_spot_catalog", lambda *a, **k: {KEY: KEY})

    def evaluate(store, key, *, at, iol_windows):
        assert key == KEY and scalping.event_window_contract(scalping.iol_intraday.inputs(iol_windows[key])[0], at)["passed"]
        evaluated.append((at, iol_windows[key]["fresh_trade_at"]))
        return "HOLD"

    monkeypatch.setattr(scalping, "evaluate_candidate", evaluate)
    stop = Event()

    def wait(seconds):
        nonlocal elapsed
        assert 0 < seconds <= 5
        elapsed += seconds
        if elapsed in (5, 10):
            if elapsed == 10:
                series.append(trade(clock(), 17))
            confirm(series[-1])
        elif elapsed == 15:
            # A later book still belongs to the already evaluated trade.
            confirm(series[-1])
        if elapsed == 20:
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(stop, "wait", wait)
    scalping._run_iol_scalping(store, stop, clock_fn=clock, interval=60, batch_limit=40)
    assert ranked == [40]
    assert evaluated == [(AT+timedelta(seconds=5), AT),
                         (AT+timedelta(seconds=10), AT+timedelta(seconds=10))]
    with store.connect() as db:
        rows = [json.loads(row[0]) for row in db.execute(
            "SELECT detail FROM intraday_scalping_iol_cycles ORDER BY attempted_at")]
        assert [(row["cycle_trigger"], row["evaluated_count"]) for row in rows] == [
            ("FULL_SELECTION", 0), ("REST_CONFIRMATION", 1), ("REST_CONFIRMATION", 1), ("REST_CONFIRMATION", 0)]
        assert rows[0]["variant_results"][0]["result"] == "IOL_SCALPING_REST_CONFIRMATION_PENDING"
        pending = rows[0]["variant_results"][0]["confirmation_pending"]
        if older_confirmation:
            assert pending == {"reason": "IOL_SCALPING_CURRENT_MISMATCH",
                               "ws_minus_rest_seconds": 120.0, "book_age_seconds": 0.0}
        else:
            assert pending == {"reason": "NO_CURRENT_BOOK"}
        assert rows[-1]["variant_results"][0]["result"] == "IOL_SCALPING_TRADE_ALREADY_EVALUATED"
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


def test_worker_applies_iol_paper_cap_to_whole_selection_and_recovers_baseline(tmp_path, monkeypatch):
    from rc6_dynamic_universe import iol_capacity
    from rc6_paper_evidence_files import EvidenceFiles
    from rc6_paper_selection_contract import FILE, root, ledger_source_identity, operational_report, envelope

    store = PaperStore(tmp_path / "live-selection.sqlite")
    scalping.init_schema(store)
    paper_key, ws_key, next_ws, other = ((ticker, *KEY[1:]) for ticker in ("GGAL", "YPFD", "PAMP", "BMA"))
    all_keys = (paper_key, ws_key, next_ws, other)
    elapsed = 0
    stop = Event()
    ws_limits, checked, evaluated = [], [], []
    monkeypatch.setattr(scalping, "time", SimpleNamespace(monotonic=lambda: elapsed))
    source_sha, source_tree = "f" * 40, "e" * 40
    monkeypatch.setenv("POROTA_BUILD_SHA", source_sha)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", source_tree)
    with store.connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS universe_cycle_metrics (
            id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, detail TEXT)""")

    def clock():
        return AT + timedelta(seconds=elapsed)

    exit_scope = "b" * 64
    budget = {"calls_per_minute": 60, "scanner_batch_limit": 4, "scanner_calls_per_instrument": 3,
              "batches_per_minute": 2, "planned_exit_calls": 12, "exit_scope_sha256": exit_scope,
              "uncached_exit_calls": 24}
    metrics = {"provider": "IOL_REST", "session_generation": GENERATION, "authenticated": True,
               "catalog_scope_state": "CURRENT", "trade_stream_state": "SUBSCRIBED",
               "planned_exit_calls_per_minute": 24, "rate_limited_attempts": 0, "wire_attempts": 0,
               "exit_wire_plan": {"scope_sha256": exit_scope, "uncached_calls": 24, "protected_calls": 12},
               "wire_budget": {"rate_mode": "AUTO", "rate_reason": "INITIAL_PROFILE", "capacity_per_minute": 60,
                               "initial_calls_per_minute": 60, "rate_changes_total": 0, "cooldown_seconds": 0,
                               "reserved_auth": 1, "available_non_exit": 20, "available_scanner": 6}}

    class Reader:
        @property
        def metrics(self):
            checked.append(clock())
            return metrics

        def recent_trades(self, *, limit):
            ws_limits.append(limit)
            return [{"identity": key, "state": "TRADE_OBSERVED", "trade_at": clock().isoformat(),
                     "received_at": clock().isoformat(), "scalping_span": True}
                    for key in (ws_key, next_ws, paper_key, other)[:limit]]

        def scalping_trades(self, key):
            return [], GENERATION

        def close(self):
            pass

    def publish_selection():
        as_of = clock()
        metrics["wire_budget"]["available_scanner"] = 3 if elapsed == 60 else 6
        with store.connect() as db:
            for seconds in (41, 21, 1):
                end = (as_of - timedelta(seconds=seconds)).isoformat()
                start = (as_of - timedelta(seconds=seconds + 1)).isoformat()
                metrics["wire_attempts"] += 12
                if elapsed == 120 and seconds == 21:
                    metrics["rate_limited_attempts"] += 1
                pairs = [[list(key), end, end, end, GENERATION] for key in all_keys]
                receipt = iol_capacity.cycle_evidence(metrics, pairs, budget, complete=True)
                db.execute("INSERT INTO universe_cycle_metrics(started_at,finished_at,detail) VALUES(?,?,?)",
                           (start, end, json.dumps({"iol_capacity_cycle": receipt, "paper_family_scan": {
                               "source_sha": source_sha, "source_tree": source_tree}})))
            capacity = iol_capacity.safe_iol_capacity(iol_capacity.read_cycles(db, through=as_of), as_of=as_of)
        hot = {"identity": paper_key, "state": "HOT", "signal_result": "SAMPLES_READY",
               "entry_authority": False, "exit_priority": False,
               "strategy_source_at": as_of.isoformat(), "book_at": as_of.isoformat(),
               "pipeline": {"SIGNAL_READY": True, "STRATEGY_ELIGIBLE": True, "TRADEABLE": True}}
        engine = {"capacity": capacity, "phase": "OPEN", "preopen_digest": "a" * 64,
                  "selected": [paper_key] if elapsed != 60 else [], "opened_priority": [],
                  "telemetry": [hot] if elapsed != 60 else []}
        report = {"mode": "OBSERVE_ONLY", "status": "OBSERVATION_PLAN_READY", "phase": "OPEN", "as_of": as_of.isoformat(),
                  "session": as_of.date().isoformat(), "production_limits_modified": False,
                  "source_identity": ledger_source_identity(store.path), "runtime_configuration": "c"*64,
                  "real_orders_sent": 0, "real_routes": "NOT_CALLED", "source_database_effect": "READ_ONLY",
                  "factual_execution": "NOT_CALLED", "provider_requests": 0, "engines": {
                      "SCALPING": engine, "EQUITY_SPOT": {**engine, "selected": [], "telemetry": []}}}
        with EvidenceFiles(root(store.path)) as files:
            files.write(FILE, envelope(operational_report(report), {"status": "RETENTION_UNAVAILABLE"},
                                       source_sha=source_sha, source_tree=source_tree))

    def window_rows(_connection, at, *, identities, rejections):
        return {key: {"fresh_trade_at": at, "points": [None]} for key in identities}

    def evaluate(_store, key, *, at, iol_windows):
        evaluated.append((at, key))
        return "HOLD"

    def next_cycle(*args):
        nonlocal elapsed
        elapsed += 60
        if elapsed == 240:
            stop.set()
        else:
            publish_selection()
        return ()

    monkeypatch.setattr("rc6_iol_market_gateway.connect_iol_gateway_reader", lambda *a, **k: Reader())
    monkeypatch.setattr(scalping.iol_intraday, "read_windows", window_rows)
    monkeypatch.setattr(scalping.iol_intraday, "inputs", lambda _: ([], {}))
    monkeypatch.setattr("bu_instrument_catalog.iol_spot_catalog", lambda *a, **k: {key: key for key in all_keys})
    monkeypatch.setattr(scalping, "evaluate_candidate", evaluate)
    monkeypatch.setattr(scalping, "_wait_iol_confirmations", next_cycle)
    publish_selection()
    scalping._run_iol_scalping(store, stop, clock_fn=clock, interval=60, batch_limit=3)

    with store.connect() as db:
        cycles = [json.loads(row[0]) for row in db.execute(
            "SELECT detail FROM intraday_scalping_iol_cycles ORDER BY attempted_at")]
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0
    assert checked == [AT + timedelta(seconds=step) for step in (0, 60, 120, 180)]
    assert ws_limits == [2, 1, 3, 2]
    assert [row["batch_limit"] for row in cycles] == [2, 1, 3, 2]
    assert [row["base_batch_limit"] for row in cycles] == [3, 3, 3, 3]
    assert [row["priority_source"] for row in cycles] == [
        "PAPER_OPERATIONAL_SELECTION", "IOL_WEBSOCKET", "IOL_WEBSOCKET", "PAPER_OPERATIONAL_SELECTION"]
    assert [row["capacity_reason"] for row in cycles] == [
        "IOL_SCALPING_PAPER_PRIORITY", "IOL_SCALPING_PAPER_NO_HOT_KEYS",
        "IOL_CAPACITY_RATE_LIMITED", "IOL_SCALPING_PAPER_PRIORITY"]
    assert [bool(row.get("live_capacity_evidence_digest")) for row in cycles] == [True, True, False, True]
    assert [tuple(key for at, key in evaluated if at == when) for when in checked] == [
        (paper_key, ws_key), (ws_key,), (ws_key, next_ws, paper_key), (paper_key, ws_key)]
    assert [row["paper_prioritized_count"] for row in cycles] == [1, 0, 0, 1]


def test_whole_art_wheel_survives_fast_cycles_and_dashboard_counts_rows(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "wheel.db")
    scalping.init_schema(store)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    with store.connect() as db:
        db.executemany("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,0,'{}')",
            [(scalping._stamp(at), scalping._stamp(at)) for at in
             [AT - timedelta(days=1)] + [AT - timedelta(seconds=i*5) for i in range(1, 1026)]])
    cycle = {"attempted_at": scalping._stamp(AT), "evaluated_count": 0, "evaluated": [],
             "batch_limit": 40, "variant_results": []}
    scalping._heartbeat(store, at=AT, state="OBSERVING_IOL", cursor=0, detail=json.dumps(cycle), iol_cycle=cycle)
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM intraday_scalping_iol_cycles").fetchone()[0] == 1026
    with Store(store.path, now=AT) as db:
        html = scalping_status(Projection(db))
        assert "Ciclos registrados en la rueda" in html and "1.026" in html
        assert "Cupo por selección completa" in html


@pytest.mark.parametrize("arrival", ["future_before_selection", "future_book", "future_trade", "book_without_trade"])
def test_iol_confirmation_race_defers_without_consuming_trade_or_backdating_snapshot(tmp_path, monkeypatch, arrival):
    # 11 Dec: a later scanner receipt or a book without a trade could supersede
    # the pair after the worker matched its window, before the evaluator read it.
    store = PaperStore(tmp_path / "quote-race.db")
    scalping.init_schema(store)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    elapsed = 0
    stop = Event()
    monkeypatch.setattr(scalping, "time", SimpleNamespace(monotonic=lambda: elapsed))
    record = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))
    record["capability"] = "READY_PAPER_SPOT"

    def clock():
        return AT + timedelta(seconds=elapsed)

    def trade(at, counter):
        return {"trade_at": at.isoformat(), "received_at": at.isoformat(), "price": "100",
                "day_nominals": str(counter), "stream_session": "b" * 64,
                "transport_key": list(iol_trade_stream_key(KEY))}

    series = [trade(AT - timedelta(minutes=15-i), i+1) for i in range(16)]

    def confirm(at, *, with_trade=True):
        sample = series[-1]
        store.add_quote(Quote(symbol=KEY[0], asset_class=KEY[1], settlement=KEY[4], currency=KEY[3], market=KEY[2],
            last=Decimal(100), bid=Decimal(99), ask=Decimal(101), bid_size=Decimal(10), ask_size=Decimal(10),
            observed_at=at.isoformat(), book_at=at.isoformat(), trade_at=sample["trade_at"] if with_trade else None,
            last_kind="TRADE" if with_trade else "UNKNOWN", metadata_source="IOL_REST",
            iol_trade_evidence={**sample, "identity": list(KEY), "gateway_generation": GENERATION} if with_trade else None))

    later = AT + timedelta(microseconds=1)
    confirm(later if arrival == "future_before_selection" else AT)

    class Reader:
        def recent_trades(self, *, limit):
            return [{"state": "TRADE_OBSERVED", "identity": KEY, "trade_at": series[-1]["trade_at"],
                     "received_at": series[-1]["received_at"], "scalping_span": True}]

        def scalping_trades(self, key):
            return list(series), GENERATION

        def close(self):
            pass

    def catalogue(store, *, now, identity, include_local_etf_reference):
        assert include_local_etf_reference is True
        assert identity == KEY
        if now == AT and arrival != "future_before_selection":
            if arrival == "future_trade":
                series.append(trade(later, 17))
            confirm(AT if arrival == "book_without_trade" else later, with_trade=arrival != "book_without_trade")
        return {KEY: record}

    def wait(seconds):
        nonlocal elapsed
        elapsed += seconds
        if (elapsed == 5 and arrival == "book_without_trade") or elapsed == 10:
            confirm(clock())
        if elapsed >= 15:
            stop.set()
        return stop.is_set()

    monkeypatch.setattr("rc6_iol_market_gateway.connect_iol_gateway_reader", lambda *a, **k: Reader())
    monkeypatch.setattr("bu_instrument_catalog.iol_spot_catalog", catalogue)
    monkeypatch.setattr(stop, "wait", wait)
    scalping._run_iol_scalping(store, stop, clock_fn=clock, interval=60, batch_limit=40)
    with store.connect() as db:
        rows = [json.loads(row[0]) for row in db.execute(
            "SELECT detail FROM intraday_scalping_iol_cycles ORDER BY attempted_at")]
        assert rows[0]["variant_results"][0]["result"] == "IOL_SCALPING_REST_CONFIRMATION_PENDING"
        assert [row["evaluated_count"] for row in rows] == [0, 1, 0]
        assert rows[1]["cycle_trigger"] == "REST_CONFIRMATION"
        assert rows[-1]["variant_results"][0]["result"] == "IOL_SCALPING_TRADE_ALREADY_EVALUATED"
        expected = scalping._stamp(AT + timedelta(seconds=5))
        assert [tuple(row) for row in db.execute("SELECT evaluated_at,action FROM scalping_candidates")] == [(expected, "HOLD")]
        snapshot, = [json.loads(row[0]) for row in db.execute("SELECT payload_json FROM decision_evidence_snapshots")]
        assert snapshot["decision_at"] == expected
        assert datetime.fromisoformat(snapshot["quote_used"]["observed_at"]) <= datetime.fromisoformat(expected)
        assert not db.execute("SELECT 1 FROM paper_fills").fetchone()
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


@pytest.mark.parametrize("future", ["observed_at", "book_at", "trade_at", "event_at", "first_received_at", "last_verified_at"])
def test_insufficient_points_never_freeze_future_inputs(tmp_path, future):
    store = PaperStore(tmp_path / "short-window.db")
    scalping.init_schema(store)
    record = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))
    record["capability"] = "READY_PAPER_SPOT"

    def stamp(field):
        return (AT + timedelta(microseconds=int(future == field))).isoformat()

    store.add_quote(Quote(symbol=KEY[0], asset_class=KEY[1], settlement=KEY[4], currency=KEY[3], market=KEY[2],
        last=Decimal(100), bid=Decimal(99), ask=Decimal(101), bid_size=Decimal(10), ask_size=Decimal(10),
        observed_at=stamp("observed_at"), book_at=stamp("book_at"), trade_at=stamp("trade_at"),
        last_kind="TRADE", metadata_source="IOL_REST"))
    window = {"points": [{"event_at": stamp("event_at"), "first_received_at": stamp("first_received_at"),
              "last_verified_at": stamp("last_verified_at"), "price": "100", "volume": "1",
              "source": scalping.iol_intraday.SOURCE, "interval_start": (AT - timedelta(minutes=1)).isoformat(),
              "start_receipt": "a" * 64, "end_receipt": "b" * 64}]}
    assert scalping.evaluate_candidate(store, record, at=AT, iol_windows={KEY: window}) == "IOL_SCALPING_REST_CONFIRMATION_PENDING"
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM scalping_candidates").fetchone()
        assert not db.execute("SELECT 1 FROM decision_evidence_snapshots").fetchone()
        assert not db.execute("SELECT 1 FROM paper_fills").fetchone()
