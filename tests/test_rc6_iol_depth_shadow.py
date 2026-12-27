"""Depth is diagnostic even when it is fresher than the mandatory REST receipt."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from rc6_iol_depth_shadow import DepthShadow
from rc6_iol_market_gateway import IOLMarketGateway
from rc6_iol_trade_stream import IOLTradeStreamPool


NOW = datetime(2026, 12, 14, 16, tzinfo=timezone.utc)
K = ("TEST", "BONOS", "BYMA", "ARS", "A-24HS")
W = ("TEST", "BCBA", "T1")


def frame(at=NOW):
    return {"type": "B", "code": 200, "msg": dict(
        S=W[0], M=W[1], T=W[2], D=at.isoformat(),
        V=[dict(T="BID", N=1, P=100, X=3), dict(T="OFFER", N=1, P=101, X=8)])}


def rest():
    return dict(symbol=W[0], market=W[1], settlement_term=W[2], last_updated=NOW.isoformat(),
                bids=[dict(price=100, size=3)], asks=[dict(price=101, size=8)])


def owned():
    shadow = DepthShadow()
    shadow.track({W: K})
    shadow.acknowledge(2, shadow.target(2))
    return shadow


@pytest.mark.parametrize("venue,field", [("USD_MEP","dollar"),("USD_CCL","cable")])
def test_dollar_depth_only_accepts_native_usd_with_a_valid_venue(venue,field):
    shadow = DepthShadow()
    key = ("TEST", "CEDEARS", "BYMA", venue, "A-24HS")
    shadow.track({W:key})
    shadow.acknowledge(2,shadow.target(2))
    shadow.record(2,frame(),NOW)
    payload = dict(rest(),currency="USD")
    asset = dict(symbol="TEST", market="BCBA", type="CEDEARS", currency="USD", related_symbols={field:"TEST"})
    shadow.compare(key,payload,NOW,asset=asset)
    assert shadow.metrics()["same_top"] == 1 and payload["currency"]=="USD"
    for bad in (None, dict(asset,related_symbols={}), dict(asset,related_symbols={"cable":"TEST","dollar":"TEST"}),
                dict(asset,symbol="OTHER"), dict(asset,type="ACCIONES"),dict(asset,currency="ARS")):
        shadow.compare(key,payload,NOW,asset=bad)
    assert shadow.metrics()["same_top"] == 1 and shadow.metrics()["rest_invalid"] == 6


def test_gateway_watches_only_an_unambiguous_open_wire_and_never_returns_a_price():
    pool = IOLTradeStreamPool(lambda: "mock", clock=lambda: NOW)
    other = ("NEW", *K[1:])
    scope = SimpleNamespace(stream_identities={W: K}, stream_keys={K: W}, opened=(other,))
    owner = SimpleNamespace(trade_stream=pool, _scope=scope, _live_candidates=())
    IOLMarketGateway._sync_trade_catalog(owner)
    d = pool.depth_shadow
    assert d.target(0) is None
    scope.opened = (K, other)
    IOLMarketGateway._sync_trade_catalog(owner)
    t = d.target(0)
    assert t[0] == W and d.target(1) is None
    d.record(0, frame(), NOW)
    assert d.metrics()["observed"] == 0
    d.acknowledge(0, t)
    d.record(0, frame(), NOW)
    assert pool.compare_exit_depth(K, rest(), NOW) is None
    metrics = IOLMarketGateway._trade_pool_metrics(owner)["depth_shadow"]
    assert metrics["same_top"] == metrics["same_origin"] == 1
    assert all(type(v) is int for v in metrics.values())
    assert pool.observation(W)[0] is None
    scope.opened = ()
    IOLMarketGateway._sync_trade_catalog(owner)
    assert d.target(0) is None and not d.metrics()["observed"]
    scope.opened = (K,)
    IOLMarketGateway._sync_trade_catalog(owner)
    d.acknowledge(0, t)
    assert not d.metrics()["acknowledged"]
    d.close(0)
    assert d.target(0) != t


@pytest.mark.parametrize("problem", ["venue","term","clock","future","duplicate","missing","reverse","zero","cross","nan","gap"])
def test_bad_frames_never_contribute_a_book(problem):
    d = owned()
    m = frame()
    p = m["msg"]
    v = p["V"]
    if problem == "venue": p["M"] = "NYSE"
    if problem == "term": p["T"] = "T0"
    if problem == "clock": p.pop("D")
    if problem == "future": p["D"] = (NOW + timedelta(microseconds=1)).isoformat()
    if problem == "duplicate": v.append(dict(v[0]))
    if problem == "missing": v.pop()
    if problem == "reverse": v.append(dict(T="BID", N=2, P=102, X=1))
    if problem == "zero": v[1]["X"] = 0
    if problem == "cross": v[0]["P"] = 102
    if problem == "nan": v[1]["P"] = "NaN"
    if problem == "gap": v[0]["N"] = 2
    d.record(2, m, NOW)
    d.compare(K, rest(), NOW)
    assert d.metrics()["invalid"] == d.metrics()["absent"] == 1


def test_deduplication_does_not_move_the_source_clock_or_hide_a_contradiction():
    d = owned()
    d.record(2, frame(), NOW)
    d.record(2, frame(), NOW + timedelta(seconds=140))
    d.record(2, frame(NOW - timedelta(seconds=2)), NOW)
    assert d.metrics()["repeats"] == d.metrics()["invalid"] == 1
    r = rest()
    r["last_updated"] = (NOW - timedelta(seconds=121)).isoformat()
    d.compare(K, r, NOW + timedelta(seconds=140))
    assert "newer_within_120" not in d.metrics()
    m = frame()
    m["msg"]["V"][0]["X"] += 1
    d.record(2, m, NOW)
    assert d.metrics()["conflicts"] == 1 and not d.metrics()["observed"]
    d.reset()
    d.record(2, frame(), NOW)
    assert d.metrics()["acknowledged"] == 0


def test_newer_frame_counter_requires_causal_receipt_and_exact_identity():
    d = owned()
    d.record(2, frame(), NOW)
    r = rest()
    r["last_updated"] = (NOW - timedelta(seconds=121)).isoformat()
    r["asks"][0]["size"] += 1
    d.compare(K, r, NOW - timedelta(microseconds=1))
    d.compare((*K[:-1], "INMEDIATO"), r, NOW)
    d.compare(K, r, NOW)
    assert d.metrics()["absent"] == 2
    assert d.metrics()["different_top"] == d.metrics()["newer_within_120"] == 1
    assert d.metrics()["ask_size_different"] == d.metrics()["ask_price_equal"] == 1
    d.disable()
    assert not d.metrics()["observed"] and d.target(3) is None


def test_time_to_first_book_disconnect_and_token_clocks_do_not_overlap():
    t = [10]
    d = DepthShadow(timer=lambda: t[0])
    d.track({W: K})
    d.acknowledge(1, d.target(1))
    t[0] += .25
    d.track({W: K})
    assert d.metrics()["oldest_wait_ms"] == 250
    d.record(1, frame(), NOW)
    d.close(1)
    t[0] += .5
    d.acknowledge(2, d.target(2))
    d.record(2, frame(), NOW)
    d.compare(K, dict(rest(), currency="USD"), NOW)
    m = d.metrics()
    assert m["first_book_ms"] == 250 and m["last_wait_ms"] == 500
    assert m["disconnect_gaps"] == m["rest_invalid"] == 1 and not m["pending"]
    d.reset()
    d.record(2, frame(), NOW)
    assert d.metrics()["generation"] == 1 and d.metrics()["pending"] == 1
    assert "updates" not in d.metrics() and "first_book_ms" not in d.metrics()
    d.track({})
    assert not d.metrics()["pending"]
