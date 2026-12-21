"""Bounded causal comparison survives signed Gateway payload to scanner HOLD.
A missing match can be diagnosed without converting it into a valid trade.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_gateway import IOLMarketGateway
from rc6_iol_market_data import IOLMarketReader, iol_trade_stream_key
from rc6_iol_trade_stream import TRADE_STATUS
from rc6_dynamic_universe.iol_dispatch import Dispatch

AT=datetime(2026,12,17,14,tzinfo=timezone.utc)
IDENTITY=('MOCK','OPCIONES','BYMA','ARS','INMEDIATA')
KEY=iol_trade_stream_key(IDENTITY)
QUOTE={'symbol':'MOCK','market':'BCBA','settlement_term':'T0','currency':'ARS',
       'prices':{'current':'100'},'volume':{'shares':'40'}}
ASSET={'symbol':'MOCK','market':'BCBA','currency':'ARS','type':'OPCIONES'}

@pytest.mark.parametrize('change,expected', [
    ({'price':'101'}, {'price':'MISMATCH','shares':'MATCH','clock':'MATCH'}),
    ({'shares':'41'}, {'price':'MATCH','shares':'MISMATCH','clock':'MATCH'}),
    ({'received_at':(AT+timedelta(seconds=2)).isoformat()}, {'price':'MATCH','shares':'MATCH','clock':'MISMATCH'}),
    ({'shares':'invalid'}, {'price':'MATCH','shares':'UNVERIFIED','clock':'MATCH'}),
    ({'transport_key':['WRONG','BCBA','T1'],'price':'101'}, dict.fromkeys(('price','shares','clock'),'SCOPE_MISMATCH')),
])
def test_wire_mismatch_keeps_closed_vocabulary_and_never_admits(change,expected):
    latest={'price':'100','shares':'40','transport_key':list(KEY),'stream_session':'a'*64,
            'trade_at':(AT-timedelta(seconds=2)).isoformat(),'received_at':(AT-timedelta(seconds=1)).isoformat(),**change}
    stream=SimpleNamespace(observation=lambda _: (latest,''))
    clocks={}
    result=IOLMarketGateway._matched_quote_trade(SimpleNamespace(trade_stream=stream),KEY,QUOTE,AT,AT,None,clocks=clocks)
    assert result==(None,'IOL_TRADE_QUOTE_MISMATCH')
    for k,v in expected.items():assert clocks[f'after_match_{k}']==v
    assert clocks['before_match_price']=='ABSENT'
    assert clocks['match_history']=='NOT_ELIGIBLE'
    # Contradictory/unsafe arbitrary labels on wire must never be retained.
    clocks.update(before_match_price='ACCOUNT_VALUE_NOT_ALLOWED',unexpected_secret='secret')
    calls=[]
    def capture(endpoint,identity):
        calls.append(endpoint)
        if endpoint=='asset':return ASSET,AT
        if endpoint=='quote':return {**QUOTE,TRADE_STATUS:result[1],'gateway_match_clocks':clocks},AT
        pytest.fail('depth not permitted for unmatched trade')
    reader=IOLMarketReader(None,gateway_evidence=True,capture=capture)
    with pytest.raises(IOLRestError,match='IOL_TRADE_QUOTE_MISMATCH') as error:
        reader.observe(IDENTITY)
    assert calls==['asset','quote']
    evidence=error.value.scanner_evidence
    for k,v in expected.items():assert evidence[f'after_match_{k}']==v
    assert 'before_match_price' not in evidence and 'unexpected_secret' not in evidence
    request=(IDENTITY[0],IDENTITY[1],IDENTITY[4])
    dispatch=Dispatch([request],{request:{'identity':IDENTITY}}, {}, 'b'*64)
    dispatch.record(request,AT.isoformat(),'QUOTE_READ',str(error.value),source_evidence=evidence)
    assert dispatch.rows[request]['source_evidence']==evidence


def test_duplicate_intermediate_is_diagnosed_without_making_either_trade_authoritative():
    def trade(i,price):
        return {'price':str(price),'shares':'40','transport_key':list(KEY),'stream_session':'a'*64,
                'trade_at':(AT+timedelta(seconds=i)).isoformat(),
                'received_at':(AT+timedelta(seconds=i)).isoformat()}
    prior=trade(-1,99);latest=trade(3,101);x=trade(1,100);y=trade(2,100)
    stream=SimpleNamespace(observation=lambda _: (latest,''))
    clocks={}
    assert IOLMarketGateway._matched_quote_trade(SimpleNamespace(trade_stream=stream),KEY,QUOTE,AT+timedelta(seconds=3),AT,prior,clocks=clocks,match_window=((latest,''),(prior,x,y,latest),'COMPLETE'))==(None,'IOL_TRADE_QUOTE_MISMATCH')
    assert clocks['match_history']=='MULTIPLE'
    clocks={}
    assert IOLMarketGateway._matched_quote_trade(SimpleNamespace(trade_stream=stream),KEY,QUOTE,AT+timedelta(seconds=3),AT,prior,clocks=clocks,match_window=((latest,''),(prior,x,latest),'COMPLETE'))==(x,'')
    assert 'match_history' not in clocks
