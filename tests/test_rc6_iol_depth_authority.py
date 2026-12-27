"""REST supplies the PAPER book; streamed Book frames cannot enter the native trade feed."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import copy

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_data import IOLMarketReader
from rc6_iol_trade_stream import last_trade

NOW = datetime(2026, 12, 14, 16, tzinfo=timezone.utc)
K = ("TEST", "BONOS", "BYMA", "ARS", "A-24HS")


def rest():
    return dict(symbol="TEST", market="BCBA", settlement_term="T1", last_updated=NOW.isoformat(),
                bids=[dict(price=100, size=3)], asks=[dict(price=101, size=8)])


def reader(key=K, *, depth=None, asset=None):
    payloads = {
       "asset": asset if asset is not None else
           dict(symbol="TEST", market="BCBA", type=key[1], currency=key[3]),
       "depth": depth if depth is not None else rest(),
    }
    calls = []
    def capture(endpoint, identity):
        assert identity == key
        calls.append(endpoint)
        return payloads[endpoint], NOW
    return IOLMarketReader(None, capture=capture, clock=lambda: NOW), calls


@pytest.mark.parametrize("venue,field", [("USD_MEP","dollar"),("USD_CCL","cable")])
def test_dollar_depth_only_accepts_native_usd_with_a_valid_venue(venue,field):
    key = ("TEST","CEDEARS","BYMA",venue,"A-24HS")
    payload = dict(rest(),currency="USD")
    asset = dict(symbol="TEST", market="BCBA", type="CEDEARS", currency="USD",
                 related_symbols={field:"TEST"})
    native,calls=reader(key,depth=payload,asset=asset)
    quote=native.observe(key,exit_only=True).quote
    assert quote.currency==venue and quote.bid==Decimal(100) and quote.ask==Decimal(101)
    assert calls==["asset","depth"] and payload["currency"]=="USD"
    for bad in (dict(asset,related_symbols={}), dict(asset,related_symbols={"cable":"TEST","dollar":"TEST"}),
                dict(asset,symbol="OTHER"), dict(asset,type="ACCIONES"),dict(asset,currency="ARS")):
        native,calls=reader(key,depth=payload,asset=bad)
        with pytest.raises(IOLRestError):
            native.observe(key,exit_only=True)
        assert calls==["asset"]


@pytest.mark.parametrize("problem", ["venue","term","clock","future","duplicate","missing","zero","cross","nan"])
def test_bad_native_depth_cannot_provide_executable_book(problem):
    payload=rest()
    if problem=="venue":payload["market"]="NYSE"
    if problem=="term":payload["settlement_term"]="T0"
    if problem=="clock":payload.pop("last_updated")
    if problem=="future":payload["last_updated"]=(NOW+timedelta(microseconds=1)).isoformat()
    if problem=="duplicate":payload["bids"].append(dict(payload["bids"][0]))
    if problem=="missing":payload["asks"]=[]
    if problem=="zero":payload["asks"][0]["size"]=0
    if problem=="cross":payload["bids"][0]["price"]=102
    if problem=="nan":payload["asks"][0]["price"]="NaN"
    native,calls=reader(depth=payload)
    with pytest.raises(IOLRestError):
        native.observe(K,exit_only=True)
    assert calls==["asset","depth"]


def test_book_frame_is_not_trade_and_cannot_substitute_for_failed_rest():
    frame={"type":"B","code":200,"msg":dict(S="TEST",M="BCBA",T="T1",D=NOW.isoformat(),
          P=100,X=3,V=[dict(T="BID",N=1,P=100,X=3),dict(T="OFFER",N=1,P=101,X=8)])}
    assert last_trade(frame,NOW) is None
    source,calls=reader(depth=dict(rest(),asks=[]))
    with pytest.raises(IOLRestError,match="IOL_BOOK_TWO_SIDED_UNVERIFIED"):
        source.observe(K,exit_only=True)
    assert calls==["asset","depth"]
    exact,calls=reader()
    quote=exact.observe(K,exit_only=True).quote
    assert quote.last_kind=="REFERENCE" and quote.trade_at is None
    assert quote.bid==Decimal(100) and quote.ask==Decimal(101)
    assert quote.opening_block_reason=="IOL_EXIT_OBSERVATION_ONLY"
