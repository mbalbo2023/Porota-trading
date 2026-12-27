import json
import iol_market_collector_rc6 as collector
import iol_market_observation_rc6 as observation

class FakeClient:
    def __init__(self): self.calls=[]
    def call(self, tool_name, arguments):
        self.calls.append((tool_name,dict(arguments)))
        if tool_name=="get_asset_quote":
            return {"unit_price":100,"bid":99,"ask":101,"trade":{"lot_price":100},"variation":1.2}
        return {"type":"ACCIONES","currency":"ARS","units_per_lot":1}

def policy(): return collector.CollectionPolicy(min_interval_seconds=1,max_calls_per_minute=40)

def test_quote_uses_required_term_and_normalizes_real_iol_shape(tmp_path):
    client=FakeClient()
    result=collector.run_batch(["YPFD"],client,root=tmp_path,policy=policy())
    row=result["symbols"][0]
    assert client.calls, json.dumps(result, sort_keys=True)
    assert client.calls[0]==("get_asset_quote",{"symbol":"YPFD","market":"BCBA","term":"t1"})
    assert row["quote"]["last"]==100
    assert row["state"]=="READY"

def test_metadata_is_not_recalled_on_second_quote_cycle(tmp_path):
    client=FakeClient()
    first=collector.run_batch(["YPFD"],client,root=tmp_path,policy=policy())
    second=collector.run_batch(["YPFD"],client,root=tmp_path,policy=policy())
    assert first["run_id"] != second["run_id"]
    assert [name for name,args in client.calls].count("get_asset_quote")==2
    assert [name for name,args in client.calls].count("get_asset_info")==1

def test_repeat_same_run_is_explicitly_resumable(tmp_path):
    client=FakeClient()
    collector.run_batch(["YPFD"],client,root=tmp_path,policy=policy(),run_id="resume",resume=True)
    collector.run_batch(["YPFD"],client,root=tmp_path,policy=policy(),run_id="resume",resume=True)
    assert len(client.calls)==2

def test_execution_tool_is_denied():
    try: collector._safe_call(FakeClient(),"place_order",{},collector.RateGovernor(policy()),policy())
    except PermissionError as exc: assert "IOL_OBSERVATION_TOOL_DENIED" in str(exc)
    else: raise AssertionError("execution tool was not denied")

def test_429_trips_circuit_and_does_not_fall_back_to_orders(tmp_path):
    class Limited(FakeClient):
        def call(self,tool_name,arguments):
            exc=RuntimeError("HTTP 429")
            exc.status_code=429
            raise exc
    governor=collector.RateGovernor(policy(),clock=lambda:0,sleep=lambda _:None,jitter=lambda:0)
    result=collector.run_batch(["YPFD"],Limited(),root=tmp_path,policy=policy(),governor=governor)
    assert result["symbols"][0]["state"]=="SOURCE_UNAVAILABLE"
    assert governor.open_until>0
    try: governor.acquire()
    except collector.CircuitOpenError: pass
    else: raise AssertionError("circuit should be open")

def test_observation_parser_accepts_trade_lot_price():
    assert observation._quote_summary({"trade":{"lot_price":123.4}})["last"]==123.4


def test_market_window_is_limited_to_normal_byma_session():
    tz = collector.MARKET_TZ
    assert collector.is_operational_market_window(__import__("datetime").datetime(2026, 9, 18, 10, 30, tzinfo=tz))
    assert collector.is_operational_market_window(__import__("datetime").datetime(2026, 9, 18, 16, 59, tzinfo=tz))
    assert not collector.is_operational_market_window(__import__("datetime").datetime(2026, 9, 18, 10, 29, tzinfo=tz))
    assert not collector.is_operational_market_window(__import__("datetime").datetime(2026, 9, 18, 17, 0, tzinfo=tz))
    assert not collector.is_operational_market_window(__import__("datetime").datetime(2026, 9, 19, 12, 0, tzinfo=tz))


def test_rotating_batches_preserve_prior_symbols_in_latest_cache(tmp_path):
    client=FakeClient()
    collector.run_batch(["AAPL"], client, root=tmp_path, policy=policy())
    result=collector.run_batch(["GGAL"], client, root=tmp_path, policy=policy())
    assert [row["symbol"] for row in result["symbols"]] == ["AAPL", "GGAL"]
    assert result["telemetry"]["calls_total"] >= 1


def test_failed_batch_loads_prior_quote_file_once_for_fallback_and_once_for_publication(tmp_path, monkeypatch):
    cached = {"mode": "OBSERVE_ONLY", "source": "IOL_REST", "refreshed_at": "2026-12-04T18:10:00Z", "symbols": [
        {"symbol": symbol, "source": "IOL_REST", "quote": {"provider_observed_at": "2026-12-04T18:09:00Z"}}
        for symbol in ("GGAL", "BMA", "CEPU")]}
    path = collector.cache_path(tmp_path)
    path.write_text(json.dumps(cached))
    loads = []
    read_json = collector._load_json

    def read(path_read):
        if path_read == path:
            loads.append(path_read)
        return read_json(path_read)

    class Failed:
        source = "IOL_REST"
        uses_wire_budget = True

        def call(self, method, args):
            raise ValueError("quote unavailable")

    monkeypatch.setattr(collector, "_load_json", read)
    batch = collector.run_batch(["GGAL", "BMA", "CEPU"], Failed(), root=tmp_path,
                                policy=collector.CollectionPolicy(retry_attempts=0))
    assert len(loads) == 2
    assert batch["previous_publication_at"] == cached["refreshed_at"]
    assert all(row["source_state"] == "SOURCE_UNAVAILABLE" for row in batch["symbols"])


def test_rotation_publication_does_not_renew_provider_quotes_or_lose_prior_publication():
    from datetime import datetime, timedelta, timezone
    from er_dashboard_truth_projection_rc6 import iol_truth

    cut = datetime(2026, 12, 4, 18, 19, tzinfo=timezone.utc)
    previous = cut - timedelta(seconds=80)

    def quote(state, age, capture):
        return {"state": "READY", "source_state": state, "captured_at": capture.isoformat(),
                "quote": {"provider_observed_at": (cut - timedelta(seconds=age)).isoformat()}}

    payload = {"source": "IOL_REST", "refreshed_at": cut.isoformat(), "previous_publication_at": previous.isoformat(),
               "symbols": [quote("LIVE_FRESH", 1000, previous), quote("LIVE_FRESH", 81, previous),
                           quote("LIVE_FRESH", 2, cut), quote("REFERENCE_ONLY", 1, cut),
                           quote("CACHE_STALE", 1, cut), quote("LIVE_FRESH", -5, cut)]}
    result = iol_truth(quote_payload=payload, family_payload={})["quotes"]
    assert result["states"] == {"LIVE": 1, "CACHE_FRESH": 1, "CACHE_STALE": 2, "REFERENCE_ONLY": 2}
    assert result["publication_interval_seconds"] == 80
    assert result["provider_at"] == (cut - timedelta(seconds=2)).isoformat()


def test_observation_parser_preserves_fixed_income_price_bases():
    parsed = observation._quote_summary({
        "unit_price": 841.3,
        "trade": {
            "lot_price": {"currency": "ARS", "value": 84130},
            "timestamp": "2026-09-25T17:00:20-03:00",
        },
    })
    assert parsed["last"] == 841.3
    assert parsed["unit_price"] == 841.3
    assert parsed["lot_price"] == 84130
    assert parsed["provider_observed_at"] == "2026-09-25T17:00:20-03:00"
