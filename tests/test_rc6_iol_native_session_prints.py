"""Two complete price vectors can come from a print and a session snapshot."""
from datetime import timedelta
from itertools import permutations

import pytest

import rc6_iol_daily_eod as eod
from tests.test_rc6_dynamic_daily import NOW, DAY, bar, read


def body(hour, lag=0):
    return [bar(11, close=101,volume=3),bar(13, close=95,volume=4),
            bar(hour, 31-lag, volume=2001),bar(hour,31, volume=2007)]


@pytest.mark.parametrize("family",sorted(eod.REFERENCE_FAMILIES))
@pytest.mark.parametrize("lag",[0,1])
def test_late_print_repeats_session_ohlc_but_not_volume(family,lag):
    rows=body(19,lag)
    for order in permutations(rows):
        capture=read(list(order),family)
        assert capture["bar"]["volume"]=="2007"
        assert capture["session_selection"]["method"]=="SESSION_VOLUME_SNAPSHOT"
        assert capture["session_selection"]["excluded_session_rows"]==3
        assert capture["readiness"]=="NONE" and not capture["density_authority"]
        target=dict(symbol="ZN98",market="BCBA",keys=[["ZN98",family,"BYMA","ARS","A-24HS"]])
        assert eod._valid_capture(capture,target,str(DAY),NOW)


@pytest.mark.parametrize("market",["NYSE","NASDAQ"])
@pytest.mark.parametrize("family",["ACCIONES","ETFS"])
def test_foreign_session_volume_and_zeros(market,family):
    rows=body(19)
    for row in rows[:2]:
        row.update(low=0,high=0)
    asset=dict(symbol="EXT",type=family,market=market,currency="USD",observed_at=NOW.isoformat())
    raw=dict(symbol="EXT",market=market,bars=rows,total_bars=len(rows))
    mark=eod.market_capture(asset,raw,DAY,received_at=NOW)
    assert mark["bar"]["volume"]=="2007" and mark["session_selection"]["method"]=="SESSION_VOLUME_SNAPSHOT"


@pytest.mark.parametrize("case",["late_large","later_smaller","price_outside","preclose_only","same_quotes",
                                    "single_clock","same_price","no_updates","daily_conflict","distinct_close",
                                    "different_high","duplicate_quote_only","unrelated_day","zero_size"])
def test_size_alone_does_not_resolve_conflicting_summaries(case):
    rows=body(19)
    if case=="late_large":rows[0]["volume"]=2007
    if case=="later_smaller":rows[-2]=bar(19,32,volume=2001)
    if case=="price_outside":rows[0]["open"]=120
    if case=="preclose_only":rows=body(14)
    if case=="same_quotes":rows[1]=dict(rows[0])
    if case=="single_clock":rows[1]=dict(rows[0],close=95)
    if case=="same_price":rows[1]["close"]=rows[0]["close"]
    if case=="no_updates":rows=rows[-2:]
    if case=="daily_conflict":
        for row in rows[-2:]:row["interval"]="1d"
    if case=="distinct_close":rows[-2]["close"]=97
    if case=="different_high":rows[-2]["high"]=108
    if case=="duplicate_quote_only":rows=rows[-2:]*3
    if case=="unrelated_day":
        old=NOW-timedelta(days=1)
        rows[0].update(date=str(old.date()),time=int(old.timestamp()))
    if case=="zero_size":rows[-2]["volume"]=0
    for order in (rows,rows[::-1]):
        with pytest.raises(ValueError):
            read(order)


def test_coalesced_summary_retains_earliest_genuine_clock():
    rows=body(19,1)+[bar(19,39,volume=2007)]
    mark=read(rows)
    assert len(mark["source_bar_clocks"])==2
    assert mark["bar"]["provider_bar_at"]==min(mark["source_bar_clocks"])
    assert mark["session_selection"]["excluded_session_rows"]==3


@pytest.mark.parametrize("size,lag,trade,total",[(510,1,2,6907163),(644,0,1882615,1884615)])
def test_repeated_prices_through_gateway_and_reopened_receipt(
        tmp_path,tmp_path_factory,monkeypatch,size,lag,trade,total):
    from tests import test_rc6_iol_daily_eod as fixture
    from tests.test_rc6_iol_session_recovery import START, NOW as check, point, raw
    from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients
    key=("OTHER99","BONOS","BYMA","ARS","A-24HS")
    monkeypatch.setattr(fixture,"AT",START)
    path=fixture.database(tmp_path,monkeypatch,(key,))
    at=START.replace(hour=17,minute=0,second=20)
    rows=[point(START+timedelta(seconds=i),close=99+i%2) for i in range(size-2)]
    final=point(at,volume=total)
    print_row=point(at-timedelta(seconds=lag),volume=trade)
    with open_fixture_iol_gateway(tmp_path,tmp_path_factory,key) as (server,client,wire,_):
        collector,_=_scheduled_reference_clients(server,client)
        wire.now=check
        wire.responses["bars"]=raw([print_row,final],key[0])
        assert eod.collect(db_path=path,now=check,client=collector)["pending_series"]==1
        loc=eod.receipt_path(path)
        old=eod._read(loc)
        old["entries"][key[0]+"|BCBA"]["query_policy"]="older-volume-policy"
        old["receipt_sha256"]=eod.digest({k:v for k,v in old.items() if k!="receipt_sha256"})
        eod._write(loc,old)
        wire.now=check+timedelta(seconds=1)
        wire.responses["bars"]=raw([final,*rows,print_row],key[0])
        assert eod.collect(db_path=path,now=wire.now,client=collector)["pending_series"]==0
        result=eod.read_receipt(path,wire.now)
        assert not result["paper_entry_authority"] and not result["density_authority"]
        cap=eod._read(loc)["entries"][key[0]+"|BCBA"]["capture"]
        assert cap["bar"]["volume"]==str(total)
        assert cap["session_selection"]["excluded_session_rows"]==size-1
        assert eod.collect(db_path=path,now=wire.now,client=collector)["attempted_this_run"]==0
