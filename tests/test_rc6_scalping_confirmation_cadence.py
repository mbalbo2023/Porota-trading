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
from scripts.porota_rootless_host import runtime_environments


AT = datetime(2026, 12, 4, 18, 9, tzinfo=timezone.utc)
KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
GENERATION = "a" * 64


def test_release_uses_worker_limit_even_with_legacy_config():
    config = {"PAPER_INTRADAY_BATCH_LIMIT": "24"}
    dashboard = {"DASHBOARD_ACCESS_TOKEN": "fixture"}
    observer, view = runtime_environments(config, dashboard, "a" * 40, "b" * 40, provider="IOL_REST")
    assert int(observer["PAPER_INTRADAY_BATCH_LIMIT"]) == scalping.DEFAULT_INTRADAY_BATCH_LIMIT == 40
    assert view["PAPER_INTRADAY_BATCH_LIMIT"] == "40"
    ppi, _ = runtime_environments(config, dashboard, "a" * 40, "b" * 40, provider="PPI")
    assert ppi["PAPER_INTRADAY_BATCH_LIMIT"] == "24"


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
            # A new row id and receipt/poll clock with exactly the preceding
            # pair must not enqueue the same event for another evaluation.
            confirm(series[-1], book=AT+timedelta(seconds=10))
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
            ("FULL_SELECTION", 0), ("REST_CONFIRMATION", 1), ("REST_CONFIRMATION", 1)]
        assert rows[0]["variant_results"][0]["result"] == "IOL_SCALPING_REST_CONFIRMATION_PENDING"
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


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
