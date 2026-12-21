"""Single-lock observation reason, no added data reads or changed authority."""
from datetime import timedelta
import pytest
from rc6_futures_visor import VisorFuturesFeed
from be_paper_engine import PaperBroker
from types import SimpleNamespace
from tests.test_rc6_visor_futures import frame,instant

@pytest.mark.parametrize('change,reason', [('latest','READY'),('superseded','A3_VISOR_BOOK_SUPERSEDED'),
    ('stale','A3_VISOR_BOOK_OR_STREAM_STALE'),('invalid','A3_VISOR_NO_SYMBOL_BOOK'),('disconnected','A3_VISOR_NO_LIVE_SESSION')])
def test_diagnostic_same_current_authority(change,reason,monkeypatch):
    feed=VisorFuturesFeed(book_seconds=120,trade_seconds=900)
    feed.start_session(instant('17:11:00'))
    at=instant('17:11:02');feed.record(frame(10,'17:11:01'),at)
    quote=feed.active_quotes(at)['DLR/ENE27']
    if change=='superseded':
        at=instant('17:11:04');feed.record(frame(11,'17:11:03'),at)
    elif change=='stale':at+=timedelta(seconds=121)
    elif change=='invalid':
        at=instant('17:11:04');feed.record(frame(11,'17:11:03',size=0),at)
    elif change=='disconnected':feed.invalidate('A3_VISOR_DISCONNECTED')
    historical_predicate=feed.active_quotes(at).get(quote.symbol)==quote
    valid,data=feed.current_diagnostic(quote,at)
    assert valid==historical_predicate==feed.current(quote,at)==(reason=='READY')
    assert data['reason']==reason and data['candidate_sequence']==10
    assert data['candidate_observed_at']==quote.observed_at
    if change=='superseded':assert data['latest_sequence']==11
    assert set(data)<= {'reason','candidate_sequence','candidate_observed_at','latest_sequence','latest_observed_at'}
    monkeypatch.setenv('POROTA_RC6_MARKET_PROVIDER','IOL_REST')
    output={}
    result=PaperBroker._future_market_source_error(SimpleNamespace(a3_future_feed=feed),quote,at,diagnostic=output)
    assert result==('' if valid else 'IOL_FUTURES_BOOK_UNVERIFIED')
    assert output==({} if valid else {'future_source_diagnostic':data})
