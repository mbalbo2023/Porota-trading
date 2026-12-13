"""The same native trade must not produce a second, divergent sampled bar."""
from dataclasses import replace
from datetime import timedelta
import json

import pytest

import bf_production_paper_observer as observer
from be_paper_engine import PaperStore
from bl_candle_engine import SampleMaterializer
from tests.test_rc6_iol_migration_offhost import (
    AT, FAMILIES, FAMILY_REASON, TRADE_EVIDENCE, reader, option_trade_evidence,
)


def native(tmp_path, key):
    market, transport = reader(tmp_path, key)
    if key[1] == "OPCIONES":
        market.gateway_evidence = True
        transport.overrides["quote"] = {TRADE_EVIDENCE: option_trade_evidence(key, transport)}
    return market.observe(key)


def paper(tmp_path):
    store = PaperStore(str(tmp_path / "candles.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    return store


@pytest.mark.parametrize("key", [k for k in FAMILIES if k[1] not in FAMILY_REASON], ids=lambda k:k[1])
def test_same_scanner_trade_has_one_lineage_in_both_intervals(tmp_path, monkeypatch, key):
    sample = native(tmp_path,key)
    store = paper(tmp_path)
    monkeypatch.setattr(observer, "now_iso", lambda: AT.isoformat())
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *a,**kw:{key:{"raw":{}}})
    monkeypatch.setattr(observer.financial_catalog, "quote_terms", lambda *a,**kw:{"opening_block_reason":""})

    class Feed:
        def observe(self, requested, **kwargs):
            assert requested == key
            return sample

    for _ in range(2):
        quote = observer._read_iol_scanner_quote(Feed(),store,request=(key[0],key[1],key[4]),identity=key,
            priority="DISCOVERY", catalog_read_error=False, persist_iol=True, observation_hold="TEST_HOLD")
        assert quote.opening_block_reason=="TEST_HOLD"
    worker=SampleMaterializer(store)
    worker.tick(AT+timedelta(minutes=6))
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM historical_raw_archive WHERE origin='IOL_REST_TRADE_SAMPLE'").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM market_snapshots").fetchone()[0]==2
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]==0
        rows=db.execute("SELECT identity_json,body_json FROM candle_versions JOIN candle_series USING(series_id)").fetchall()
    assert len(rows)==2
    for identity, body in rows:
        series,bar=json.loads(identity),json.loads(body)
        assert series["source"]=="IOL_REST_TRADE_SAMPLE"
        assert tuple(series[k] for k in ("symbol","asset_class","market","currency","settlement"))==key
        assert (bar["quality"],bar["samples"],bar["volume"],bar["synthetic"])==("SAMPLED",1,None,False)


def test_writer_cut_observed_after_lock_accepts_recent_commit_not_future(tmp_path):
    store=paper(tmp_path)
    sample=native(tmp_path,FAMILIES[0])
    store.add_quote(sample.quote)
    store.add_quote(replace(sample.quote,observed_at=(AT+timedelta(hours=1)).isoformat()))
    store.add_quote(replace(sample.quote,trade_at=(AT+timedelta(minutes=1)).isoformat()))
    def live_cut():
        # The cut must be taken inside the materialization transaction.
        with store.connect() as c:
            c.execute("PRAGMA busy_timeout=1")
            import sqlite3
            with pytest.raises(sqlite3.OperationalError,match="locked"):
                c.execute("BEGIN IMMEDIATE")
        return AT
    result=SampleMaterializer(store).tick(AT-timedelta(milliseconds=200), clock_fn=live_cut)
    assert (result["accepted"],result["rejected"])==(1,2)
    with store.connect() as c:
        assert c.execute("SELECT count(*) FROM candle_samples").fetchone()[0]==2
        assert c.execute("SELECT count(*) FROM candle_rejections").fetchone()[0]==2


def test_reference_only_books_do_not_create_trade_bars(tmp_path):
    store=paper(tmp_path)
    obs=native(tmp_path,FAMILIES[0])
    store.add_quote(replace(obs.quote,last_kind="REFERENCE",trade_at=None,opening_block_reason="IOL_EXIT_OBSERVATION_ONLY"))
    result=SampleMaterializer(store).tick(AT+timedelta(minutes=5))
    assert result["versions"]==result["accepted"]==0
    with store.connect() as c:
        assert c.execute("SELECT count(*) FROM candle_samples").fetchone()[0]==0


@pytest.mark.parametrize("market", ["NYSE","NASDAQ"])
@pytest.mark.parametrize("family", ["ACCIONES","ETFS"])
def test_cold_sample_windows_follow_venue_calendar(market, family):
    from datetime import date, time
    from types import SimpleNamespace
    from rc6_local_eod_history import _sample_session
    series=SimpleNamespace(market=market,asset_class=family,currency="USD",settlement="A-24HS")
    assert _sample_session(series,date(2026,11,26)) is None
    early=_sample_session(series,date(2026,11,27))
    assert (early.regular_open,early.regular_close)==(time(11,30),time(15))
    summer=_sample_session(series,date(2026,7,9))
    assert (summer.regular_open,summer.regular_close)==(time(10,30),time(17))
    series.currency="ARS"
    assert _sample_session(series,date(2026,11,27)) is None


def test_cold_premiums_use_only_the_verified_term_and_common_session():
    from datetime import date,time
    from types import SimpleNamespace
    from rc6_local_eod_history import _sample_session
    series=SimpleNamespace(market="BYMA",asset_class="OPCIONES",currency="ARS",settlement="INMEDIATA")
    assert _sample_session(series,date(2026,12,13)) is None
    assert _sample_session(series,date(2026,12,10)).regular_close==time(17)
    series.settlement="A-24HS"
    assert _sample_session(series,date(2026,12,10)) is None


def test_operated_alias_remains_mandatory_without_renaming_identity(tmp_path, monkeypatch):
    from tests.test_rc6_iol_daily_eod import AT as close_at, database
    from rc6_iol_daily_eod import _cohort
    keys=[("NOTE","ON","BYMA","ARS","A-24HS"),("FUND","ETF","BYMA","ARS","INMEDIATA")]
    db=database(tmp_path,monkeypatch,keys=keys)
    _,targets,count,_=_cohort(db,close_at.date().isoformat())
    assert count==2
    for key, family in zip(keys,["OBLIGACIONES","ETFS"]):
        target=targets[key[0]+"|BCBA"]
        assert target["required"] and target["keys"]==[[key[0], family, *key[2:]]]
    import sqlite3
    with sqlite3.connect(db) as con:
        assert set(con.execute("SELECT symbol,asset_class FROM paper_positions"))=={k[:2] for k in keys}
