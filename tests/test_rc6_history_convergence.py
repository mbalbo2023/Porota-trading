"""AUD-468-06..13/17/18/20/21, restored history controls and caller replay."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import json
import multiprocessing
import os
from pathlib import Path
import socket
import sqlite3
from types import SimpleNamespace

import pytest
import requests

import al_historical_ingest as legacy
import ba_data912_history as data912
import bl_candle_engine as candles
import cr_data912_reconcile_hf6 as reconcile
import ct_ppi_history_salvage_hf6 as salvage
import cu_history_store_v2_hf6 as history
import cw_data912_history_v2_sink as sink
import rc6_native_source_reads as native_reads
import time
from cv_history_store_adapter_hf6 import HistoricalStore
from db_a3_cem_normalizer_hf6 import closing_to_candle

NOW=datetime(2026,10,2,16,tzinfo=timezone.utc)
Q=SimpleNamespace(symbol='AUDIT',asset_class='ACCIONES',market='BYMA',currency='ARS',settlement='A-24HS')


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*_,**__):raise AssertionError('NETWORK_FORBIDDEN_IN_HISTORY_REGRESSION')
    monkeypatch.setattr(socket.socket,'connect',forbidden)
    monkeypatch.setattr(socket,'create_connection',forbidden)
    # Only these synthetic fixtures model a separately reviewed source schema.
    # Production's pinned contract set remains empty until evidence exists.
    monkeypatch.setattr(salvage,'VERIFIED_PPI_HISTORY_CONTRACTS',
                        frozenset({'SYNTHETIC_TEST_CONTRACT'}))


class Store:
    def __init__(self,path):self.path=str(path)
    @contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=5);c.row_factory=sqlite3.Row
        try:yield c;c.commit()
        except BaseException:c.rollback();raise
        finally:c.close()


def candle(**changes):
    defaults=dict(symbol='AUDIT',instrument_type='ACCIONES',market='BYMA',settlement='A-24HS',
        date='2026-09-30',open=100,high=102,low=98,close=100,volume=1000,
        source='PPI_API',currency='ARS',price_basis='RAW',volume_kind='QUANTITY',
        observed_at='2026-10-01T16:00:00Z')
    defaults.update(changes)
    return history.Candle(**defaults)


def table(store,name):
    with store.connect() as c:return [dict(r) for r in c.execute('SELECT * FROM '+name)]


def exact_read(store,cut=NOW,**changes):
    args=dict(symbol=Q.symbol,instrument_type=Q.asset_class,market=Q.market,
              currency=Q.currency,settlement=Q.settlement,as_of=cut)
    args.update(changes)
    with store.connect() as c:return history.read_as_of(c,**args)


def test_historical_authority_writer_reconciler_and_pit_agree(tmp_path):
    from fb_history_reconciler_rc6 import HistoryCandidate, HistoryIdentity, choose_winner
    s=Store(tmp_path/'policy.sqlite')
    base=candle(source='IOL',open=100,high=110,low=95,close=105,
                observed_at='2026-10-01T16:00:00Z')
    close_only=candle(source='BYMA_EOD',open=None,high=None,low=None,volume=None,
                      close=106,volume_kind='UNKNOWN',observed_at='2026-10-01T17:00:00Z')
    history.append_many(s,[base,close_only])
    canonical=table(s,'history_canonical_v2')[0]
    assert canonical['source']=='IOL' and canonical['source_rank']==20
    assert exact_read(s)[0]['source']=='IOL'
    ident=HistoryIdentity('AUDIT','ACCIONES','BYMA','A-24HS','2026-09-30',
                          'RAW','ARS','RAW_NO_ADJUSTMENT')
    candidates=[HistoryCandidate(ident,v.source,v.observed_at,v.open,v.high,v.low,
                                  v.close,v.volume,volume_kind=v.volume_kind)
                for v in (base,close_only)]
    assert choose_winner(candidates)['winner'].source=='IOL'
    ppi=candle(source='PPI_API',open=None,high=None,low=None,volume=None,
               volume_kind='UNKNOWN',close=104,observed_at='2026-10-01T18:00:00Z')
    history.append_candle(s,ppi)
    assert table(s,'history_canonical_v2')[0]['source']=='PPI_API'
    assert exact_read(s)[0]['source']=='PPI_API'
    assert exact_read(s,minimum_quality='FULL_OHLC')[0]['source']=='IOL'
    assert exact_read(s,minimum_quality='FULL_OHLCV')[0]['source']=='IOL'
    assert exact_read(s,cut='2026-10-01T16:30:00Z')[0]['source']=='IOL'


def test_new_eligible_iol_revision_ignores_materialized_old_byma_rank(tmp_path):
    s=Store(tmp_path/'old_rank.sqlite')
    history.append_candle(s,candle(source='BYMA_EOD',open=None,high=None,low=None,
        volume=None,volume_kind='UNKNOWN',observed_at='2026-10-01T16:00:00Z'))
    with s.connect() as c:
        c.execute("UPDATE history_canonical_v2 SET source_rank=20 WHERE source='BYMA_EOD'")
    history.append_candle(s,candle(source='IOL',observed_at='2026-10-01T17:00:00Z'))
    assert table(s,'history_canonical_v2')[0]['source']=='IOL'
    assert table(s,'history_canonical_v2')[0]['source_rank']==20


def test_AUD06_adjusted_secondary_never_overwrites_raw_and_action_bases_are_separate(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    history.append_candle(s,candle())
    history.append_candle(s,candle(source='YAHOO',adjusted=True,price_basis='',
        open=50,high=50,low=50,close=50,observed_at='2026-10-01T17:00:00Z'))
    history.append_candle(s,candle(close=101,observed_at='2026-10-02T15:00:00Z'))
    assert exact_read(s)[0]['close']==101
    rows=table(s,'history_canonical_v2')
    assert {r['price_basis'] for r in rows}=={'RAW','UNKNOWN_ADJUSTED'}
    for factor in ('2','3'):
        history.append_candle(s,candle(source='YAHOO',adjusted=True,price_basis='SPLIT',
            adjustment_basis='action:'+factor,metadata={'adjustment_factor':factor},
            open=50,high=50,low=50,close=50))
    assert len(table(s,'history_canonical_v2'))==4


def test_AUD07_currency_identity_is_exact_and_missing_currency_is_rejected(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    history.append_candle(s,candle())
    history.append_candle(s,candle(currency='USD_MEP',open=1,high=1,low=1,close=1))
    assert exact_read(s)[0]['close']==100
    assert exact_read(s,currency='USD_MEP')[0]['close']==1
    with pytest.raises(ValueError,match='CURRENCY_REQUIRED'):history.append_candle(s,candle(currency=''))
    with pytest.raises(ValueError,match='CURRENCY_CONFLICT'):history.append_candle(s,candle(metadata={'currency':'USD'}))


def test_AUD08_retry_preserves_version_known_at_and_only_updates_check_clock(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    first=history.append_candle(s,candle())
    retry=history.append_candle(s,candle(observed_at='2026-10-02T15:00:00Z'))
    assert first['version_id']==retry['version_id'] and not retry['version_appended']
    row=table(s,'history_canonical_v2')[0]
    version=table(s,'history_versions_v2')[0]
    assert row['observed_at']==row['version_known_at']==version['version_known_at']==history.utc('2026-10-01T16:00:00Z')
    assert row['last_checked_at']==history.utc('2026-10-02T15:00:00Z')
    assert row['event_at']=='2026-09-30'


@pytest.mark.parametrize('field,old,new',[
    ('volume_unit','SHARES','UNKNOWN'),
    ('quantity_unit','SHARES','UNKNOWN'),
    ('quantity_multiplier',1,100),
    ('volume_semantics','CUMULATIVE','INTERVAL'),
    ('turnover_currency','ARS','UNKNOWN'),
    ('turnover',100000,200000),
    ('provider_currency_status','EXPLICIT','REQUESTED_IDENTITY_ONLY'),
    ('published_at','2026-10-01T16:00:00Z','2026-10-01T17:00:00Z'),
])
def test_NEW_semantic_metadata_correction_is_a_causal_revision_even_with_identical_OHLC(tmp_path,field,old,new):
    s=Store(tmp_path/'history.sqlite')
    first=history.append_candle(s,candle(metadata={field:old}))
    changed=history.append_candle(s,candle(metadata={field:new},observed_at='2026-10-01T17:00:00Z'))
    assert changed['version_appended'] and changed['version_id']!=first['version_id']
    assert len(table(s,'history_versions_v2'))==2
    assert json.loads(exact_read(s,cut='2026-10-01T16:30:00Z')[0]['metadata_json'])[field]==old
    assert json.loads(exact_read(s,cut='2026-10-01T17:30:00Z')[0]['metadata_json'])[field]==new


def test_NEW_semantic_metadata_removal_and_ABA_revoke_and_restore_at_actual_known_clocks(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    for metadata,known in (({'volume_unit':'SHARES'},'16'),({},'17'),({'volume_unit':'SHARES'},'18')):
        history.append_candle(s,candle(metadata=metadata,observed_at=f'2026-10-01T{known}:00:00Z'))
    assert len(table(s,'history_versions_v2'))==3
    assert 'volume_unit' not in json.loads(exact_read(s,cut='2026-10-01T17:30:00Z')[0]['metadata_json'])
    assert json.loads(exact_read(s,cut='2026-10-01T18:30:00Z')[0]['metadata_json'])['volume_unit']=='SHARES'


def test_NEW_quantity_kind_only_correction_gets_a_version_without_inventing_unit_metadata(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    history.append_candle(s,candle(volume_kind='QUANTITY'))
    result=history.append_candle(s,candle(volume_kind='UNKNOWN',observed_at='2026-10-01T17:00:00Z'))
    assert result['version_appended'] and len(table(s,'history_versions_v2'))==2
    assert exact_read(s,cut='2026-10-01T16:30:00Z')[0]['volume_kind']=='QUANTITY'
    current=exact_read(s,cut='2026-10-01T17:30:00Z')[0]
    assert current['volume_kind']=='UNKNOWN'
    assert 'volume_unit' not in json.loads(current['metadata_json'])


def test_NEW_engine_generated_annotations_do_not_create_a_revision_or_move_first_known(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    value=candle(metadata={'volume_unit':'SHARES','copy_migration_currency':{'legacy_version_id':7}})
    first=history.append_candle(s,value)
    retry=history.append_candle(s,replace(value,observed_at='2026-10-01T17:00:00Z',metadata={
        'volume_unit':'SHARES','copy_migration_currency':{'legacy_version_id':999},
        'history_quality':'IGNORED_INPUT_ANNOTATION','session_calendar_status':'IGNORED_INPUT_ANNOTATION'}))
    assert not retry['version_appended'] and retry['version_id']==first['version_id']
    assert len(table(s,'history_versions_v2'))==1
    row=exact_read(s)[0]
    assert row['version_known_at']==history.utc(value.observed_at)
    assert json.loads(row['metadata_json'])['copy_migration_currency']=={'legacy_version_id':7}


def test_NEW_old_payload_hash_retry_and_attempt_replay_keep_first_known_without_resurrecting_units(tmp_path):
    from hashlib import sha256
    s=Store(tmp_path/'history.sqlite');value=candle(metadata={'volume_unit':'SHARES'})
    first=history.append_many(s,[value],attempt_key='original-unit-attempt')
    normalized=value.normalized()
    body={f:getattr(normalized,f) for f in (*history.SERIES,'open','high','low','close','volume','volume_kind','source','adjusted','provider_at')}
    body.update({f:(normalized.metadata or {}).get(f) for f in ('adjustment_factor','corporate_actions')})
    old_hash=sha256(history._canonical_json(body).encode()).hexdigest()
    with s.connect() as connection:
        connection.execute('UPDATE history_versions_v2 SET payload_hash=?',(old_hash,))
        connection.execute('UPDATE history_batch_rows_v2 SET payload_hash=?',(old_hash,))
    retry=history.append_candle(s,replace(value,observed_at='2026-10-01T16:30:00Z'))
    assert not retry['version_appended'] and retry['version_id']==first['row_results'][0]['version_id']
    changed=history.append_candle(s,replace(value,metadata={'volume_unit':'UNKNOWN'},observed_at='2026-10-01T17:00:00Z'))
    assert changed['version_appended']
    replay=history.append_many(s,[replace(value,observed_at='2026-10-01T18:00:00Z')],attempt_key='original-unit-attempt')
    assert replay['replayed_committed_attempt'] and not replay['versions_appended']
    assert len(table(s,'history_versions_v2'))==2
    assert table(s,'history_canonical_v2')[0]['last_checked_at']==history.utc('2026-10-01T17:00:00Z')
    checks={row['version_id']:row['last_checked_at'] for row in table(s,'history_checks_v2')}
    assert checks[first['row_results'][0]['version_id']]==history.utc('2026-10-01T18:00:00Z')
    assert json.loads(exact_read(s)[0]['metadata_json'])['volume_unit']=='UNKNOWN'
    with pytest.raises(ValueError,match='HISTORY_ATTEMPT_KEY_PAYLOAD_CONFLICT'):
        history.append_many(s,[replace(value,metadata={'volume_unit':'UNKNOWN'},observed_at='2026-10-01T19:00:00Z')],attempt_key='original-unit-attempt')
    versions=table(s,'history_versions_v2')
    assert versions[0]['payload_hash']==old_hash
    assert versions[0]['version_known_at']==history.utc(value.observed_at)


def test_NEW_old_hash_without_units_cannot_backfill_unit_or_replay_a_different_semantic_payload(tmp_path):
    from hashlib import sha256
    s=Store(tmp_path/'history.sqlite');value=candle()
    history.append_many(s,[value],attempt_key='unknown-unit-original')
    normalized=value.normalized()
    body={f:getattr(normalized,f) for f in (*history.SERIES,'open','high','low','close','volume','volume_kind','source','adjusted','provider_at')}
    body.update(adjustment_factor=None,corporate_actions=None)
    old_hash=sha256(history._canonical_json(body).encode()).hexdigest()
    with s.connect() as connection:
        connection.execute('UPDATE history_versions_v2 SET payload_hash=?',(old_hash,))
        connection.execute('UPDATE history_batch_rows_v2 SET payload_hash=?',(old_hash,))
    supplied=replace(value,metadata={'volume_unit':'SHARES'},observed_at='2026-10-01T17:00:00Z')
    with pytest.raises(ValueError,match='HISTORY_ATTEMPT_KEY_PAYLOAD_CONFLICT'):
        history.append_many(s,[supplied],attempt_key='unknown-unit-original')
    result=history.append_candle(s,supplied)
    assert result['version_appended'] and len(table(s,'history_versions_v2'))==2
    assert 'volume_unit' not in json.loads(exact_read(s,cut='2026-10-01T16:30:00Z')[0]['metadata_json'])
    assert json.loads(exact_read(s,cut='2026-10-01T17:30:00Z')[0]['metadata_json'])['volume_unit']=='SHARES'
    assert table(s,'history_versions_v2')[0]['payload_hash']==old_hash


def test_AUD09_offsets_order_absolute_microsecond_instants_and_replay_stays_causal(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    history.append_candle(s,candle())
    history.append_candle(s,candle(close=101,observed_at='2026-10-01T14:00:00.000001-03:00'))
    assert exact_read(s,cut='2026-10-01T17:00:00.000000Z')[0]['close']==100
    assert exact_read(s,cut='2026-10-01T17:00:00.000001Z')[0]['close']==101
    assert table(s,'history_canonical_v2')[0]['version_known_at']=='2026-10-01T17:00:00.000001+00:00'


@pytest.mark.parametrize('changes,reason',[
    ({'date':'2099-01-01'},'DATE_IN_FUTURE'),({'date':'not-a-date'},'DATE_INVALID'),
    ({'date':'2026-09-27'},'SESSION_WEEKEND'),({'date':'2026-07-09'},'SESSION_NOT_OPERATIONAL'),
    ({'close':float('inf'),'open':None,'high':None,'low':None},'CLOSE_NONFINITE'),
    ({'close':float('nan')},'CLOSE_NONFINITE'),({'volume':float('inf')},'VOLUME_NONFINITE'),
    ({'volume':-1},'VOLUME_NONPOSITIVE'),({'high':97},'OHLC_INCONSISTENT'),
    ({'open':None,'close':500},'OHLC_PARTIAL'),
    ({'observed_at':'2026-10-01T16:00:00'},'CLOCK_AWARE_REQUIRED'),
    ({'observed_at':'2099-01-01T16:00:00Z'},'KNOWN_AT_IN_FUTURE'),
    ({'provider_at':'2026-10-02T16:00:00Z'},'PROVIDER_AFTER_KNOWN'),
    ({'adjusted':True},'ADJUSTMENT_CONFLICT'),
    ({'adjusted':True,'price_basis':'SPLIT'},'ADJUSTMENT_PROVENANCE_REQUIRED'),
])
def test_AUD10_universal_sink_validation_prevents_any_row_write(tmp_path,changes,reason):
    s=Store(tmp_path/'history.sqlite');history.init_schema(s)
    with pytest.raises(ValueError,match=reason):history.append_candle(s,candle(**changes))
    assert table(s,'history_versions_v2')==table(s,'history_canonical_v2')==[]


def test_AUD11_native_rejects_future_known_revision_and_legacy_ambiguous_identity(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    days=[datetime(2026,9,1,tzinfo=timezone.utc)+timedelta(days=i) for i in range(30)]
    for day in days:
        if day.weekday()>=5:continue
        history.append_candle(s,candle(date=day.date().isoformat(),observed_at='2026-10-04T16:00:00Z'))
    assert exact_read(s,NOW) == []
    later = exact_read(s,datetime(2026,10,4,16,tzinfo=timezone.utc))
    assert len(later) >= 20 and all(r["version_known_at"] > history.utc(NOW) for r in later)
    assert later[-1]["date"] < "2026-10-02"
    old=Store(tmp_path/'legacy.sqlite')
    with old.connect() as c:
        c.execute('CREATE TABLE production_history(symbol,instrument_type,settlement,downloaded_at,payload_json)')
        c.execute('INSERT INTO production_history VALUES(?,?,?,?,?)',('AUDIT','ACCIONES','A-24HS',history.utc(NOW+timedelta(days=2)),'[]'))
    with old.connect() as conn, pytest.raises(ValueError, match="HISTORY_EXISTING_SCHEMA_REQUIRED"):
        history.require_current_history(conn)
    with pytest.raises(ValueError, match="HISTORY_IDENTITY_UNVERIFIED"):
        exact_read(s,NOW,currency=None)


def series(**changes):
    args=dict(symbol='AUDIT',asset_class='ACCIONES',market='BYMA',currency='ARS',settlement='A-24HS',
        resolution='5m',source='PPI_API',adjustment='RAW',adjustment_basis='EXPLICIT_TEST',
        price_kind='PROVIDER_OHLC',volume_kind='QUANTITY',cash_multiplier='1')
    args.update(changes);return candles.Series(**args)


def bar(price=100,**changes):
    args=dict(start='2026-10-02T15:00:00Z',open=D(price),high=D(price)+1,low=D(price)-1,
              close=D(price),volume=D(100),quality='COMPLETE')
    args.update(changes);return candles.Bar(**args)


def test_AUD12_fifteen_revisions_count_one_and_conflict_revokes_without_resurrection(tmp_path):
    s=Store(tmp_path/'candles.sqlite');candles.init_schema(s);archive=candles.CandleArchive(s)
    ser=series()
    for i in range(15):archive.put(ser,bar(100+i),known_at=history.utc(NOW-timedelta(minutes=45-i)))
    assert len(archive.read(ser,as_of=NOW))==1
    archive.put(ser,bar(111,quality='CONFLICT'),known_at='2026-10-02T15:59:00Z')
    assert archive.read(ser,as_of=NOW)==[]
    assert len(archive.read(ser,as_of=NOW-timedelta(minutes=2)))==1


def test_AUD12_sources_bases_currencies_are_never_concatenated_to_ready(tmp_path):
    s=Store(tmp_path/'candles.sqlite');candles.init_schema(s);archive=candles.CandleArchive(s)
    for variant in (series(),series(source='YAHOO'),series(currency='USD'),
                    series(adjustment='SPLIT',adjustment_basis='ACTION')):
        for i in range(8):archive.put(variant,bar(100+i,start=history.utc(NOW-timedelta(minutes=50-i*5))),known_at=history.utc(NOW-timedelta(minutes=45-i*5)))
    for variant in (series(),series(source='YAHOO'),series(currency='USD'),
                    series(adjustment='SPLIT',adjustment_basis='ACTION')):
        found=archive.read(variant,as_of=NOW)
        assert len(found)==8 and {row['series_id'] for row in found}=={variant.key}


def test_H_LEGACY_ASSET_CLASS_COLLISION_atomic_guard_preserves_original(tmp_path,monkeypatch):
    monkeypatch.setattr(legacy,'HIST_DB_PATH',str(tmp_path/'legacy.sqlite'));legacy.init_db()
    row=('2026-09-30',100,100,100,100,1000)
    legacy.guardar_velas('AUDIT','ACCIONES',[row],'DATA912',False)
    with pytest.raises(ValueError,match='FAMILY_COLLISION'):
        legacy.guardar_velas('AUDIT','BONOS',[row],'YAHOO',False)
    with legacy._conn() as c:
        assert c.execute('SELECT asset_class,close FROM market_historical_ohlcv').fetchone()==('ACCIONES',100)


def test_U_IOL_NORMALIZER_keeps_money_and_quantity_separate_without_archiving(tmp_path,monkeypatch):
    monkeypatch.setattr(legacy,'HIST_DB_PATH',str(tmp_path/'legacy.sqlite'));legacy.init_db()
    row=legacy._normalizar_fila_iol(dict(fecha='2026-09-30',ultimoPrecio=100,apertura=100,maximo=100,
        minimo=100,montoOperado=100000,volumen=1000,currency='ARS',volume_kind='QUANTITY'))
    assert row[5]==1000 and row.cash_turnover==100000
    with pytest.raises(ValueError,match='IOL_HISTORICAL_PROVENANCE_UNVERIFIED'):
        legacy.guardar_velas('AUDIT','ACCIONES',[row],'IOL',True)
    assert data912.archived_liquidity('AUDIT','ACCIONES',currency='ARS') is None
    money_only=legacy._normalizar_fila_iol(dict(fecha='2026-09-30',ultimoPrecio=100,montoOperado=100000))
    assert money_only[5] is None and money_only.cash_turnover==100000


def test_U_ARCHIVED_LIQUIDITY_requires_explicit_currency(tmp_path,monkeypatch):
    monkeypatch.setattr(legacy,'HIST_DB_PATH',str(tmp_path/'legacy.sqlite'));legacy.init_db()
    row=legacy.HistoricalRow(('2026-09-30',100,100,100,100,1000),currency='ARS',
                             volume_kind='QUANTITY',cash_turnover=100000)
    legacy.guardar_velas('AUDIT','ACCIONES',[row],'DATA912',False)
    assert data912.archived_liquidity('AUDIT','ACCIONES',currency='ARS')==100000
    assert data912.archived_liquidity('AUDIT','ACCIONES') is None
    assert data912.archived_liquidity('AUDIT','ACCIONES',currency='USD') is None


def test_AUD17_concurrent_identical_writers_have_one_version_and_atomic_idempotence(tmp_path):
    s=Store(tmp_path/'history.sqlite');history.init_schema(s)
    with ThreadPoolExecutor(max_workers=8) as workers:
        results=list(workers.map(lambda _:history.append_candle(s,candle()),range(24)))
    assert sum(int(x['version_appended']) for x in results)==1
    assert len(table(s,'history_versions_v2'))==len(table(s,'history_canonical_v2'))==1
    with s.connect() as c:
        row=c.execute('SELECT * FROM history_versions_v2').fetchone()
        fields=[r[1] for r in c.execute('PRAGMA table_info(history_versions_v2)') if r[1]!='id']
        with pytest.raises(sqlite3.IntegrityError):
            c.execute('INSERT INTO history_versions_v2('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',tuple(row[f] for f in fields))


def test_AUD17_ABA_has_three_causal_versions_and_identical_retry_does_not_add_fourth(tmp_path):
    s=Store(tmp_path/'history.sqlite')
    for close,known in ((100,'2026-10-01T16:00:00Z'),(101,'2026-10-01T17:00:00Z'),(100,'2026-10-01T18:00:00Z'),(100,'2026-10-01T19:00:00Z')):
        history.append_candle(s,candle(close=close,observed_at=known))
    assert len(table(s,'history_versions_v2'))==3
    assert exact_read(s,cut='2026-10-01T17:30:00Z')[0]['close']==101
    assert exact_read(s,cut='2026-10-01T18:30:00Z')[0]['close']==100


def test_NEW_history_revision_lookup_work_does_not_grow_with_unrelated_provider_identities(tmp_path):
    s=Store(tmp_path/'history.sqlite');history.append_candle(s,candle())
    def query_work():
        operations=0
        def counter():
            nonlocal operations
            operations+=1
            return 0
        with s.connect() as connection:
            connection.set_progress_handler(counter,1)
            row=connection.execute('SELECT * FROM history_versions_v2 WHERE '+history._WHERE+
                ' AND source=? ORDER BY version_known_at DESC,id DESC LIMIT 1',
                ('MISSING','ACCIONES','BYMA','ARS','A-24HS','2026-09-30','RAW','RAW_NO_ADJUSTMENT','PPI_API')).fetchone()
            connection.set_progress_handler(None,0)
            assert row is None
        return operations
    small=query_work()
    history.append_many(s,[candle(symbol='UNRELATED'+str(index)) for index in range(2000)])
    large=query_work()
    assert large<=small+128
    assert len(table(s,'history_versions_v2'))==2001


def test_AUD18_batch_validation_and_mid_transaction_abort_leave_no_partial_commit(tmp_path):
    s=Store(tmp_path/'history.sqlite');history.init_schema(s)
    with pytest.raises(ValueError):history.append_many(s,[candle(),candle(close=-1,date='2026-10-01')])
    assert table(s,'history_versions_v2')==[]
    with s.connect() as c:
        c.execute("CREATE TRIGGER fail_second BEFORE INSERT ON history_canonical_v2 WHEN NEW.date='2026-10-01' BEGIN SELECT RAISE(ABORT,'injected'); END")
    with pytest.raises(sqlite3.DatabaseError):history.append_many(s,[candle(),candle(date='2026-10-01')])
    assert table(s,'history_versions_v2')==table(s,'history_canonical_v2')==table(s,'history_batch_attempts_v2')==[]


def test_history_DB_LOCK_RECOVERY_retries_after_lock_without_partial_versions(tmp_path):
    s=Store(tmp_path/'history.sqlite');history.init_schema(s)
    class ShortStore(Store):
        @contextmanager
        def connect(self):
            c=sqlite3.connect(self.path,timeout=.01);c.row_factory=sqlite3.Row
            try:yield c;c.commit()
            except BaseException:c.rollback();raise
            finally:c.close()
    with sqlite3.connect(s.path) as locker:
        locker.execute('BEGIN EXCLUSIVE')
        with pytest.raises(sqlite3.OperationalError,match='locked'):
            history.append_candle(ShortStore(s.path),candle())
        locker.rollback()
    assert history.append_candle(s,candle())['version_appended']
    assert len(table(s,'history_versions_v2'))==1


def _crash_child(path):
    history._prefer=lambda *_:os._exit(79)
    history.append_candle(Store(path),candle())


def test_S_CRASH_AFTER_VERSION_INSERT_restart_rolls_back_and_exact_retry_recovers(tmp_path):
    s=Store(tmp_path/'history.sqlite');history.init_schema(s)
    child=multiprocessing.get_context('fork').Process(target=_crash_child,args=(s.path,))
    child.start();child.join(timeout=5)
    if child.is_alive():child.terminate();child.join();pytest.fail('child deadline exceeded')
    assert child.exitcode==79
    assert table(s,'history_versions_v2')==table(s,'history_canonical_v2')==[]
    assert history.append_candle(s,candle())['version_appended']
    assert len(table(s,'history_versions_v2'))==1


def test_S_HEARTBEAT_NO_PROGRESS_retains_zero_progress_as_distinct_from_ready(tmp_path):
    s=Store(tmp_path/'candles.sqlite');candles.init_schema(s)
    with s.connect() as c:c.execute('CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY)')
    worker=candles.SampleMaterializer(s)
    first=worker.tick(NOW);second=worker.tick(NOW+timedelta(minutes=1))
    for result in (first,second):
        assert result['accepted']==result['versions']==result['cursor']==0
    assert table(s,'candle_worker_state')[0]['heartbeat_at']!=history.utc(NOW)


def ppi_row(**changes):
    row=dict(date='2026-09-30T17:00:00-03:00',openingPrice=100,max=102,min=98,
             price=100,volume=1000,currency='ARS',priceBasis='RAW',
             adjustmentBasis='RAW_NO_ADJUSTMENT',adjusted=False)
    row.update(changes);return row


def test_AUD18_cross_store_failure_has_durable_stage_and_resumes_without_duplicate_attempt(tmp_path,monkeypatch):
    observer=Store(tmp_path/'observer.sqlite');archive=Store(tmp_path/'history.sqlite')
    args=dict(symbol='AUDIT',instrument_type='ACCIONES',market='BYMA',currency='ARS',settlement='A-24HS',
              payload=[ppi_row(),ppi_row(date='2026-09-29T17:00:00-03:00',openingPrice=0)],
              attempted_at='2026-10-01T16:00:00Z',history_store=archive,
              provider_contract_id='SYNTHETIC_TEST_CONTRACT')
    original=salvage._append_attempt_once
    monkeypatch.setattr(salvage,'_append_attempt_once',lambda *_:(_ for _ in ()).throw(OSError('injected observer failure')))
    with pytest.raises(OSError):salvage.ingest_ppi_payload(observer,**args)
    assert table(archive,'history_ingest_sagas_v2')[0]['state']=='CLOSE_COMMITTED'
    assert len(table(archive,'history_versions_v2'))==len(table(archive,'history_close_versions_v1'))==1
    monkeypatch.setattr(salvage,'_append_attempt_once',original)
    result=salvage.ingest_ppi_payload(observer,**args)
    retry=salvage.ingest_ppi_payload(observer,**args)
    assert result['attempt_id']==retry['attempt_id']
    assert len(table(observer,'history_attempt_ledger_v2'))==len(table(observer,'history_row_rejections_v2'))==1
    assert table(archive,'history_ingest_sagas_v2')[0]['state']=='OBSERVER_COMMITTED'
    assert len(table(archive,'history_versions_v2'))==len(table(archive,'history_close_versions_v1'))==1


def test_AUD18_close_only_currency_isolation_ABA_and_atomic_batch(tmp_path):
    import ea_history_close_series_hf2 as closes
    s=Store(tmp_path/'history.sqlite')
    first=closes.CloseEvidence('AUDIT','ACCIONES','BYMA','A-24HS','2026-09-30',100,
         history.utc('2026-10-01T16:00:00Z'),'OPEN_MISSING',0,{'price':100},'ARS')
    for amount,known in ((100,'16'),(101,'17'),(100,'18')):
        closes.append_close_evidence(s,replace(first,close=amount,raw_row={'price':amount},
                                     observed_at=history.utc('2026-10-01T'+known+':00:00Z')))
    closes.append_close_evidence(s,replace(first,currency='USD',close=1,raw_row={'price':1}))
    assert len(table(s,'history_close_versions_v1'))==4
    assert {row['currency']:row['close'] for row in table(s,'history_close_canonical_v1')}=={'ARS':100,'USD':1}
    before=table(s,'history_close_versions_v1')
    with pytest.raises(ValueError):
        closes.append_many(s,[replace(first,date='2026-10-01'),replace(first,date='2026-10-01',close=-1)])
    assert table(s,'history_close_versions_v1')==before


def test_AUD18_committed_saga_retry_after_intervening_revision_does_not_resurrect_old_data(tmp_path):
    observer=Store(tmp_path/'observer.sqlite');archive=Store(tmp_path/'history.sqlite')
    args=dict(symbol='AUDIT',instrument_type='ACCIONES',market='BYMA',currency='ARS',settlement='A-24HS',
              payload=[ppi_row()],attempted_at='2026-10-01T16:00:00Z',history_store=archive,
              provider_contract_id='SYNTHETIC_TEST_CONTRACT')
    first=salvage.ingest_ppi_payload(observer,**args)
    history.append_candle(archive,candle(source='PPI_PRODUCTION_HISTORY',close=101,
                                        provider_at=ppi_row()['date'],observed_at='2026-10-01T17:00:00Z'))
    retried=salvage.ingest_ppi_payload(observer,**{**args,'attempted_at':'2026-10-01T18:00:00Z'})
    assert first['attempt_id']==retried['attempt_id'] and retried['versions_appended']==0
    assert exact_read(archive)[0]['close']==101
    saga=table(archive,'history_ingest_sagas_v2')[0]
    assert saga['first_attempted_at']==history.utc(args['attempted_at'])
    assert saga['last_attempted_at']==history.utc('2026-10-01T18:00:00Z') and saga['attempt_count']==2
    assert len(table(archive,'history_versions_v2'))==2


def test_AUD10_conflicting_daily_PPI_duplicates_are_all_quarantined_with_exact_indices(tmp_path):
    observer=Store(tmp_path/'observer.sqlite');archive=Store(tmp_path/'history.sqlite')
    result=salvage.ingest_ppi_payload(observer,symbol='AUDIT',instrument_type='ACCIONES',market='BYMA',
        currency='ARS',settlement='A-24HS',payload=[ppi_row(),ppi_row(price=101),ppi_row(price=99)],
        attempted_at='2026-10-01T16:00:00Z',history_store=archive,
        provider_contract_id='SYNTHETIC_TEST_CONTRACT')
    assert result['provider_rows']==result['rejected_rows']==3 and result['valid_rows']==result['close_only_rows']==0
    assert [row['row_index'] for row in table(observer,'history_row_rejections_v2')]==[0,1,2]
    assert table(archive,'history_versions_v2')==[]


def test_AUD10_nonlist_PPI_payload_is_a_typed_failure_before_creating_a_store(tmp_path):
    archive=Store(tmp_path/'history.sqlite')
    with pytest.raises(ValueError,match='HISTORY_PAYLOAD_NOT_LIST'):
        salvage.ingest_ppi_payload(Store(tmp_path/'observer.sqlite'),symbol='AUDIT',instrument_type='ACCIONES',
            market='BYMA',currency='ARS',settlement='A-24HS',payload={},history_store=archive)
    assert not Path(archive.path).exists()


def test_AUD11_native_reads_explicit_dedicated_path_without_calling_its_write_connection(tmp_path):
    archive=Store(tmp_path/'history.sqlite')
    for index in range(30):
        day=datetime(2026,9,1,tzinfo=timezone.utc)+timedelta(days=index)
        if day.weekday()<5:history.append_candle(archive,candle(date=day.date().isoformat()))
    class ReadTarget:
        path=archive.path
        def connect(self):raise AssertionError('SHADOW_MUST_NOT_OPEN_SOURCE_SQLITE')
    with native_reads.source_connection(ReadTarget.path,deadline=time.monotonic()+8) as (conn,_):
        conn.row_factory=sqlite3.Row
        result=history.coverage(conn,symbol=Q.symbol,instrument_type=Q.asset_class,market=Q.market,
                                currency=Q.currency,settlement=Q.settlement,as_of=NOW)
    assert result['rows']>=20 and result['readiness_implication']=='NONE'


def test_AUD10_legacy_writer_shares_numeric_validation_and_rolls_back_entire_batch(tmp_path,monkeypatch):
    monkeypatch.setattr(legacy,'HIST_DB_PATH',str(tmp_path/'legacy.sqlite'));legacy.init_db()
    valid=('2026-09-30',100,102,98,100,1000)
    invalid=('2026-10-01',100,102,98,float('inf'),1000)
    with pytest.raises(ValueError,match='HISTORY_CLOSE_NONFINITE'):
        legacy.guardar_velas('AUDIT','ACCIONES',[valid,invalid],'DATA912',False)
    with legacy._conn() as c:assert c.execute('SELECT COUNT(*) FROM market_historical_ohlcv').fetchone()[0]==0


@pytest.mark.parametrize('changes,reason',[
    ({'date':'2099-01-01'},'DATE_IN_FUTURE'),({'date':'bad'},'DATE_INVALID'),
    ({'c':'NaN'},'C_NONFINITE'),({'h':90},'OHLC_INCONSISTENT'),
    ({'o':None},'O_MISSING'),({'v':float('inf')},'V_NONFINITE'),
])
def test_AUD20_Data912_reports_exact_rejections_before_shared_sink(changes,reason):
    row=dict(date='2026-09-30',o=100,h=102,l=98,c=100,v=1000);row.update(changes)
    accepted,rejected=data912._normalize([row],'2026-01-01',as_of=NOW,return_rejections=True)
    assert not accepted and rejected==[{'index':0,'reason':reason}]


def test_AUD20_partial_batch_is_not_reported_complete_and_four_key_target_never_fetches(tmp_path,monkeypatch):
    # Exercise the normal adapter on an existing compatible historical store.
    monkeypatch.setattr(data912,'DATA912_REFRESH_ENABLED',True)
    s=HistoricalStore(str(tmp_path/'history.sqlite'));calls=[]
    history.init_schema(s)
    monkeypatch.setattr(data912,'_session',lambda:object())
    monkeypatch.setattr(sink.time,'sleep',lambda *_:None)
    def response(client,path):
        calls.append(path)
        return [dict(date='2026-09-30',o=100,h=102,l=98,c=100,v=1000),
                dict(date='2099-01-01',o=100,h=102,l=98,c=100,v=1000)]
    monkeypatch.setattr(data912,'_get_json',response)
    result=sink.refresh_identities([('AUDIT','ACCIONES','BYMA','ARS','A-24HS')],history_store=s)
    assert not result['ok'] and result['results'][0]['state']=='HISTORICAL_V2_PARTIAL'
    assert result['results'][0]['rejections'][0]['reason']=='DATE_IN_FUTURE'
    rows=table(s,'history_versions_v2')
    assert len(rows)==1 and rows[0]['price_basis']==history.SOURCE_REPORTED
    assert rows[0]['currency']==rows[0]['settlement']=='UNKNOWN'
    assert exact_read(s,cut=datetime.now(timezone.utc))==[]
    rejected=sink.refresh_identities([('AUDIT','ACCIONES','BYMA','A-24HS')],history_store=s)
    assert rejected['invalid_targets']==1 and not rejected['ok'] and len(calls)==1


def test_AUD07_Data912_cohort_currency_collision_is_rejected_before_batch_limit_or_fetch(tmp_path,monkeypatch):
    # Test synthetic provider collision only when explicitly opted in.
    monkeypatch.setattr(data912,'DATA912_REFRESH_ENABLED',True)
    def forbidden(*_):raise AssertionError('AMBIGUOUS_REQUEST_MUST_NOT_FETCH')
    monkeypatch.setattr(data912,'_session',forbidden)
    monkeypatch.setattr(data912,'_get_json',forbidden)
    s=Store(tmp_path/'history.sqlite')
    result=sink.refresh_identities([('AUDIT','ACCIONES','BYMA','ARS','A-24HS'),
        ('AUDIT','ACCIONES','BYMA','USD','A-24HS')],batch_limit=1,history_store=s)
    assert not result['ok'] and result['selected']==0 and result['invalid_targets']==2
    assert result['ambiguous_provider_requests']==1
    assert {row['reason'] for row in result['identity_rejections']}=={'HISTORY_PROVIDER_REQUEST_IDENTITY_AMBIGUOUS'}
    assert not Path(s.path).exists()


@pytest.mark.parametrize('failure,reason',[('429','DATA912_RATE_LIMIT'),('timeout','DATA912_TIMEOUT')])
def test_AUD20_provider_retry_failure_has_safe_taxonomy_and_no_false_completion(monkeypatch,failure,reason):
    calls=[];delays=[]
    monkeypatch.setattr(data912.time,'sleep',delays.append)
    class Client:
        def get(self,*args,**options):
            calls.append(1)
            if failure=='timeout':raise requests.Timeout('Authorization: secret-fixture-marker')
            return SimpleNamespace(status_code=429)
    with pytest.raises(RuntimeError,match=reason) as error:data912._get_json(Client(),'/synthetic')
    assert 'secret-fixture-marker' not in str(error.value)
    assert len(calls)==data912.DATA912_RETRIES


def test_AUD21_coverage_cut_cohort_currency_sessions_and_consumer_do_not_imply_ready(tmp_path):
    s=Store(tmp_path/'history.sqlite');history.append_candle(s,candle())
    history.append_candle(s,candle(currency='USD_MEP',observed_at='2026-10-04T16:00:00Z'))
    keys=[('AUDIT','ACCIONES','BYMA','ARS','A-24HS'),('AUDIT','ACCIONES','BYMA','USD_MEP','A-24HS')]
    with s.connect() as c:
        result=history.coverage_inventory(c,keys,as_of=NOW,consumer='ANNUAL_RESEARCH',session='2026-09-30')
        later=history.coverage_inventory(c,keys,as_of=NOW+timedelta(days=2),consumer='ANNUAL_RESEARCH',session='2026-09-30')
    assert result['denominator']==2 and result['covered']==1 and result['missing']==1
    assert result['by_currency']['ARS']['session_covered']==1
    assert result['by_currency']['USD_MEP']['covered']==0
    assert later['covered']==2 and later['cohort_sha256']==result['cohort_sha256']
    assert result['readiness_implication']=='NONE' and not result['runtime_verified']


def test_AUD07_copy_migration_retains_source_and_quarantines_unknown_ambiguous_currency(tmp_path):
    source=tmp_path/'legacy.sqlite';target=tmp_path/'migrated.sqlite'
    with sqlite3.connect(source) as c:
        c.executescript('''CREATE TABLE history_versions_v2(
          id INTEGER PRIMARY KEY,symbol,instrument_type,market,settlement,date,open,high,low,close,
          volume,source,adjusted,observed_at,payload_hash,metadata_json);
          CREATE TABLE history_canonical_v2(symbol,instrument_type,market,settlement,date,close);
          CREATE TABLE unrelated_evidence(value);INSERT INTO unrelated_evidence VALUES('preserve');''')
        for i,meta in enumerate((
                {'currency':'ARS','price_basis':'RAW','adjustment_basis':'RAW_NO_ADJUSTMENT',
                 'version_known_at':'2026-10-01T16:00:00Z','volume_kind':'QUANTITY'},
                {},
                {'currency':'USD','price_basis':'RAW','adjustment_basis':'RAW_NO_ADJUSTMENT',
                 'version_known_at':'2026-10-01T16:00:00Z','volume_kind':'QUANTITY'}),1):
            c.execute('INSERT INTO history_versions_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (i,'AUDIT'+str(i),'ACCIONES','BYMA','A-24HS','2026-09-30',100,102,98,100,1000,'PPI_API',0,
                 '2026-10-01T16:00:00Z','oldhash'+str(i),json.dumps(meta)))
    before=source.read_bytes()
    result=history.migrate_copy(source,target,currency_map={('AUDIT2','ACCIONES','BYMA','A-24HS'):['ARS','USD']})
    assert result['migrated_rows']==2 and result['quarantined_rows']==1 and source.read_bytes()==before
    with sqlite3.connect(target) as c:
        assert c.execute('SELECT COUNT(*) FROM history_versions_v2_legacy').fetchone()[0]==3
        assert c.execute('SELECT value FROM unrelated_evidence').fetchone()[0]=='preserve'
        assert c.execute('SELECT reason FROM history_migration_quarantine_v2').fetchone()[0]=='HISTORY_CURRENCY_AMBIGUOUS'
    with pytest.raises(ValueError,match='COPY_MIGRATION_REQUIRED'):history.init_schema(Store(source))


def test_AUD07_copy_migration_includes_close_only_legacy_without_guessing_currency(tmp_path):
    source=tmp_path/'legacy.sqlite';target=tmp_path/'migrated.sqlite'
    with sqlite3.connect(source) as c:
        c.executescript('''CREATE TABLE history_versions_v2(
          id INTEGER PRIMARY KEY,symbol,instrument_type,market,settlement,date,open,high,low,close,
          volume,source,adjusted,observed_at,payload_hash,metadata_json);
          CREATE TABLE history_canonical_v2(symbol,instrument_type,market,settlement,date,close);
          CREATE TABLE history_close_versions_v1(id INTEGER PRIMARY KEY,symbol,instrument_type,
            market,settlement,date,close,source,quality,observed_at,raw_row_hash,metadata_json);
          CREATE TABLE history_close_canonical_v1(symbol,instrument_type,market,settlement,date,close);
          INSERT INTO history_close_versions_v1 VALUES(1,'AUDIT','ACCIONES','BYMA','A-24HS',
            '2026-09-30',100,'PPI_PRODUCTION_HISTORY_CLOSE_ONLY','CLOSE_ONLY_PROVIDER_PARTIAL',
            '2026-10-01T16:00:00Z','hash','{"version_known_at":"2026-10-01T16:00:00Z"}');''')
    before=source.read_bytes()
    result=history.migrate_copy(source,target,currency_map={('AUDIT','ACCIONES','BYMA','A-24HS'):'ARS'})
    assert result['close_only']=={'migrated_rows':1,'quarantined_rows':0}
    assert source.read_bytes()==before
    with sqlite3.connect(target) as c:
        assert c.execute('SELECT currency,close FROM history_close_canonical_v1').fetchone()==('ARS',100)
        assert c.execute('SELECT COUNT(*) FROM history_close_versions_v1_legacy').fetchone()[0]==1


def test_AUD07_close_only_currency_mapping_does_not_invent_pit_clock(tmp_path):
    source=tmp_path/'legacy.sqlite';target=tmp_path/'migrated.sqlite'
    with sqlite3.connect(source) as c:
        c.executescript('''CREATE TABLE history_close_versions_v1(
          id INTEGER PRIMARY KEY,symbol,instrument_type,market,settlement,date,
          close,source,quality,observed_at,raw_row_hash,metadata_json);
          CREATE TABLE history_close_canonical_v1(symbol,instrument_type,market,settlement,date,close);
          INSERT INTO history_close_versions_v1 VALUES(1,'AUDIT','ACCIONES','BYMA','A-24HS',
            '2026-09-30',100,'PPI_PRODUCTION_HISTORY_CLOSE_ONLY','CLOSE_ONLY_PROVIDER_PARTIAL',
            '2026-10-01T16:00:00Z','oldhash','{}');''')
    result=history.migrate_copy(source,target,currency_map={('AUDIT','ACCIONES','BYMA','A-24HS'):'ARS'})
    assert result['close_only']=={'migrated_rows':0,'quarantined_rows':1}
    with sqlite3.connect(target) as c:
        assert c.execute('SELECT reason FROM history_close_migration_quarantine_v2').fetchone()==(
            'HISTORY_CLOSE_PIT_CLOCK_PROVENANCE_REQUIRED',)
        assert c.execute('SELECT COUNT(*) FROM history_close_versions_v1_legacy').fetchone()[0]==1


def test_AUD07_close_only_row_failure_rolls_back_partial_insert(tmp_path,monkeypatch):
    import ea_history_close_series_hf2 as close_history
    source=tmp_path/'legacy.sqlite';target=tmp_path/'migrated.sqlite'
    with sqlite3.connect(source) as c:
        c.executescript('''CREATE TABLE history_close_versions_v1(
          id INTEGER PRIMARY KEY,symbol,instrument_type,market,settlement,date,
          close,source,quality,observed_at,raw_row_hash,metadata_json);
          CREATE TABLE history_close_canonical_v1(symbol,instrument_type,market,settlement,date,close);''')
        for row_id,price in ((1,100),(2,101)):
            c.execute('INSERT INTO history_close_versions_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (row_id,'AUDIT'+str(row_id),'ACCIONES','BYMA','A-24HS','2026-09-30',
                 price,'PPI_PRODUCTION_HISTORY_CLOSE_ONLY','CLOSE_ONLY_PROVIDER_PARTIAL',
                 '2026-10-01T16:00:00Z','hash'+str(row_id),
                 json.dumps({'version_known_at':'2026-10-01T16:00:00Z'})))
    before=source.read_bytes()
    original=close_history.append_close_evidence
    def fail_after_insert(store,item,*,connection=None):
        result=original(store,item,connection=connection)
        if item.close==101:raise ValueError('HISTORY_CLOSE_FORCED_ROW_FAILURE')
        return result
    monkeypatch.setattr(close_history,'append_close_evidence',fail_after_insert)
    result=history.migrate_copy(source,target,currency_map={
        ('AUDIT1','ACCIONES','BYMA','A-24HS'):'ARS',
        ('AUDIT2','ACCIONES','BYMA','A-24HS'):'ARS'})
    assert result['close_only']=={'migrated_rows':1,'quarantined_rows':1}
    assert source.read_bytes()==before
    with sqlite3.connect(target) as c:
        assert c.execute('SELECT close FROM history_close_versions_v1').fetchall()==[(100,)]
        assert c.execute('SELECT old_version_id,reason FROM history_close_migration_quarantine_v2').fetchone()==(2,'HISTORY_CLOSE_FORCED_ROW_FAILURE')
        assert c.execute('PRAGMA foreign_key_check').fetchall()==[]


def test_AUD07_explicit_legacy_currency_survives_a_multi_currency_catalog_cohort():
    assert history.resolve_legacy_currency('ARS',['ARS','USD_MEP'])=='ARS'
    with pytest.raises(ValueError,match='CURRENCY_AMBIGUOUS'):
        history.resolve_legacy_currency(None,['ARS','USD_MEP'])
    with pytest.raises(ValueError,match='CURRENCY_MAPPING_CONFLICT'):
        history.resolve_legacy_currency('USD',['ARS','USD_MEP'])


def test_AUD07_copy_quarantines_currency_mapped_rows_without_basis_or_pit(tmp_path):
    source=tmp_path/'legacy.sqlite';target=tmp_path/'migrated.sqlite'
    with sqlite3.connect(source) as c:
        c.executescript('''CREATE TABLE history_versions_v2(
          id INTEGER PRIMARY KEY,symbol,instrument_type,market,settlement,date,open,high,low,close,
          volume,source,adjusted,observed_at,payload_hash,metadata_json);
          CREATE TABLE history_canonical_v2(symbol,instrument_type,market,settlement,date,close);''')
        for row_id,meta in enumerate((
                {'currency':'ARS'},
                {'currency':'ARS','price_basis':'RAW','adjustment_basis':'RAW_NO_ADJUSTMENT',
                 'volume_kind':'QUANTITY'},
                {'currency':'ARS','price_basis':'RAW','adjustment_basis':'RAW_NO_ADJUSTMENT',
                 'volume_kind':'QUANTITY','version_known_at':'2026-10-02T16:00:00Z'}),1):
            c.execute('INSERT INTO history_versions_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (row_id,'AUDIT','ACCIONES','BYMA','A-24HS','2026-09-30',100,102,98,100,
                 1000,'PPI_API',0,'2026-10-01T16:00:00Z','oldhash'+str(row_id),json.dumps(meta)))
    before=source.read_bytes()
    result=history.migrate_copy(source,target,currency_map={('AUDIT','ACCIONES','BYMA','A-24HS'):'ARS'})
    assert result['migrated_rows']==0 and result['quarantined_rows']==3
    assert source.read_bytes()==before
    with sqlite3.connect(target) as c:
        assert c.execute('SELECT reason FROM history_migration_quarantine_v2 ORDER BY old_version_id').fetchall()==[
            ('HISTORY_PRICE_BASIS_PROVENANCE_REQUIRED',),
            ('HISTORY_PIT_CLOCK_PROVENANCE_REQUIRED',),
            ('HISTORY_PIT_CLOCK_AFTER_OBSERVATION',)]
        assert c.execute('SELECT COUNT(*) FROM history_versions_v2').fetchone()[0]==0


def test_AUD07_migration_orders_revisions_by_actual_instant_and_rolls_back_bad_row(tmp_path,monkeypatch):
    source=tmp_path/'legacy.sqlite';target=tmp_path/'migrated.sqlite'
    with sqlite3.connect(source) as c:
        c.executescript('''CREATE TABLE history_versions_v2(
          id INTEGER PRIMARY KEY,symbol,instrument_type,market,settlement,date,open,high,low,close,
          volume,source,adjusted,observed_at,payload_hash,metadata_json);
          CREATE TABLE history_canonical_v2(symbol,instrument_type,market,settlement,date,close);''')
        for row_id,close,known in ((1,100,'2026-10-01T18:00:00+02:00'),
                                   (2,101,'2026-10-01T15:00:00Z'),
                                   (3,102,'2026-10-01T14:00:00-03:00')):
            c.execute('INSERT INTO history_versions_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (row_id,'AUDIT','ACCIONES','BYMA','A-24HS','2026-09-30',100,102,98,close,
                 1000,'PPI_API',0,known,'oldhash'+str(row_id),
                 json.dumps({'price_basis':'RAW','adjustment_basis':'RAW_NO_ADJUSTMENT',
                             'version_known_at':known,'volume_kind':'QUANTITY'})))
    before=source.read_bytes()
    original=history._append_connection
    def fail_after_insert(connection,value):
        result=original(connection,value)
        if value.close==101:raise ValueError('HISTORY_FORCED_ROW_FAILURE')
        return result
    monkeypatch.setattr(history,'_append_connection',fail_after_insert)
    outcome=history.migrate_copy(source,target,
        currency_map={('AUDIT','ACCIONES','BYMA','A-24HS'):'ARS'})
    assert outcome['source_rows']==3 and outcome['migrated_rows']==2 and outcome['quarantined_rows']==1
    assert source.read_bytes()==before
    with sqlite3.connect(target) as c:
        assert c.execute('SELECT close FROM history_versions_v2 ORDER BY version_known_at').fetchall()==[(100,),(102,)]
        assert c.execute('SELECT previous_version_id FROM history_versions_v2 WHERE close=102').fetchone()==(1,)
        assert c.execute('SELECT old_version_id FROM history_migration_map_v2 ORDER BY old_version_id').fetchall()==[(1,),(3,)]
        assert c.execute('SELECT old_version_id,reason FROM history_migration_quarantine_v2').fetchone()==(2,'HISTORY_FORCED_ROW_FAILURE')
        assert c.execute('PRAGMA quick_check').fetchone()==('ok',)
        assert c.execute('PRAGMA foreign_key_check').fetchall()==[]


def test_AUD07_large_copy_requires_dedicated_scratch_budget_before_source_access(tmp_path):
    with pytest.raises(ValueError,match='HISTORY_MIGRATION_DEDICATED_SCRATCH_REQUIRED'):
        history.migrate_copy(tmp_path/'unopened.sqlite',tmp_path/'unwritten.sqlite',
            max_source_bytes=1024**3)
    assert not (tmp_path/'unwritten.sqlite').exists()


def test_AUD07_explicit_large_budget_uses_private_disk_scratch_and_cleans_up(tmp_path):
    source=tmp_path/'source.sqlite';target=tmp_path/'result.sqlite'
    scratch=tmp_path/'migration-scratch';scratch.mkdir(mode=0o700)
    with sqlite3.connect(source) as c:
        c.executescript('''CREATE TABLE history_versions_v2(
          id INTEGER PRIMARY KEY,symbol,instrument_type,market,settlement,date,open,high,low,close,
          volume,source,adjusted,observed_at,payload_hash,metadata_json);
          CREATE TABLE history_canonical_v2(symbol,instrument_type,market,settlement,date,close);
          INSERT INTO history_versions_v2 VALUES(1,'AUDIT','ACCIONES','BYMA','A-24HS',
            '2026-09-30',100,102,98,100,1000,'PPI_API',0,'2026-10-01T16:00:00Z','oldhash',
            '{"price_basis":"RAW","adjustment_basis":"RAW_NO_ADJUSTMENT","version_known_at":"2026-10-01T16:00:00Z","volume_kind":"QUANTITY"}');''')
    before=source.read_bytes()
    result=history.migrate_copy(source,target,
        currency_map={('AUDIT','ACCIONES','BYMA','A-24HS'):'ARS'},
        max_source_bytes=1024**3,scratch_root=scratch,max_scratch_bytes=1024**3)
    assert result['migrated_rows']==1 and source.read_bytes()==before
    assert not any(path.is_dir() for path in scratch.iterdir())
    with sqlite3.connect(target) as c:
        assert c.execute('SELECT currency FROM history_versions_v2').fetchone()==('ARS',)


def test_AUD07_A3_quote_currency_is_not_underlying_currency_and_old_targets_fail_closed(tmp_path):
    row=dict(symbol='DLR/OCT26',dateTime='2026-09-30T21:00:00Z',currency='USD',
             open=1500,high=1501,low=1499,close=1500,volume=1)
    with pytest.raises(ValueError,match='QUOTE_CURRENCY'):closing_to_candle(row,instrument_type='FUTUROS',market='A3',settlement_identity='INMEDIATA')
    result=closing_to_candle(row,instrument_type='FUTUROS',market='A3',currency='ARS',settlement_identity='INMEDIATA')
    assert result.currency=='ARS' and result.metadata['cem_reference_currency']=='USD'
    with sqlite3.connect(tmp_path/'old.sqlite') as c:
        c.execute('CREATE TABLE candidate_universe(ticker,instrument_type,market,settlement,status)')
        c.execute("INSERT INTO candidate_universe VALUES('AUDIT','ACCIONES','BYMA','A-24HS','AVAILABLE')")
        assert reconcile.load_targets(c)==[]


def test_candle_pit_sql_excludes_future_revisions_before_materialization(tmp_path):
    s=Store(tmp_path/'pit-candles.sqlite');candles.init_schema(s)
    archive=candles.CandleArchive(s)
    ser=series()
    archive.put(ser,bar(100),known_at=history.utc(NOW-timedelta(minutes=2)))
    # All these revisions become available later. They must not consume the
    # as-of row budget, nor replace the single witnessed valid revision.
    for i in range(8):
        archive.put(ser,bar(101+i),known_at=history.utc(NOW+timedelta(minutes=i+1)))
    result=archive.read(ser,as_of=NOW)
    assert len(result)==1 and result[0]["close"]=="100"
    later=archive.read(ser,as_of=NOW+timedelta(minutes=15))
    assert len(later)==1 and later[0]["close"]=="108"


def test_candle_latest_digest_failure_does_not_revive_previous_revision(tmp_path):
    s=Store(tmp_path/'pit-digest.sqlite');candles.init_schema(s)
    archive=candles.CandleArchive(s);ser=series()
    archive.put(ser,bar(100),known_at=history.utc(NOW-timedelta(minutes=5)))
    archive.put(ser,bar(101),known_at=history.utc(NOW-timedelta(minutes=1)))
    with s.connect() as c:
        c.execute("UPDATE candle_versions SET body_hash='corrupt' WHERE id=(SELECT max(id) FROM candle_versions)")
    with pytest.raises(ValueError, match="CANDLE_VERSION_DIGEST_MISMATCH"):
        archive.read(ser,as_of=NOW)
    assert archive.read(ser,as_of=NOW-timedelta(minutes=2))[0]["close"]=="100"
    with s.connect() as c:
        c.execute("UPDATE candle_versions SET body_json='malformed' WHERE id=(SELECT max(id) FROM candle_versions)")
    with pytest.raises(ValueError, match="CANDLE_VERSION_PAYLOAD_INVALID"):
        archive.read(ser,as_of=NOW)


# Exact baseline f05e9e67, run before changing the source connection path:
# 15 committed bars, an eligible revision to 115 and a later future
# revision to 200; DELETE and non-checkpointed WAL have identical JSON.
# Baseline retired feature report digest is preserved in Git history. Validate
# the exact native result per bar and its latest knowledge clock instead.
@contextmanager
def native_candle_read(store, series, as_of):
    with native_reads.source_connection(store.path,deadline=time.monotonic()+8) as (conn,_):
        conn.row_factory=sqlite3.Row
        class SnapshotStore:
            @contextmanager
            def connect(self):
                yield conn
        yield candles.CandleArchive(SnapshotStore()).read(series,as_of=as_of)


def _physical_candle_members(path):
    import hashlib
    # Inspect without changing source atime; SQLite must not create source
    # sidecars, checkpoint, acquire writer-owned handles or touch source bytes.
    members = {}
    for suffix in ("", "-wal", "-shm", "-journal"):
        member = Path(str(path) + suffix)
        if not member.exists():
            continue
        with os.fdopen(os.open(member, os.O_RDONLY | os.O_NOATIME), "rb") as raw:
            digest = hashlib.sha256(raw.read()).hexdigest()
        info = member.stat()
        members[suffix] = (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                           info.st_size, info.st_atime_ns, info.st_mtime_ns,
                           info.st_ctime_ns, digest)
    return members


@pytest.mark.parametrize("journal", ["DELETE", "WAL", "WAL_NO_SHM"])
def test_legacy_candle_read_matches_frozen_goldens_without_source_sqlite(tmp_path, monkeypatch, journal):
    import hashlib
    store = Store(tmp_path / "source.sqlite")
    candles.init_schema(store)
    anchor = sqlite3.connect(store.path)
    try:
        expected_mode = "DELETE" if journal == "DELETE" else "WAL"
        assert anchor.execute("PRAGMA journal_mode=" + expected_mode).fetchone()[0].upper() == expected_mode
        anchor.execute("PRAGMA wal_autocheckpoint=0")
        if expected_mode == "WAL":
            # Keep an old read view open. Latest eligible bars below live
            # in WAL, not in checkpointed main bytes.
            anchor.execute("BEGIN")
            assert anchor.execute("SELECT COUNT(*) FROM candle_versions").fetchone()[0] == 0
        archive = candles.CandleArchive(store)
        ser = series()
        for i in range(15):
            start = NOW - timedelta(minutes=5 * (16 - i))
            archive.put(ser, bar(100 + i, start=history.utc(start)),
                        known_at=history.utc(start + timedelta(minutes=5, seconds=1)))
        start = NOW - timedelta(minutes=10)
        archive.put(ser, bar(115, start=history.utc(start)), known_at=history.utc(NOW - timedelta(minutes=2)))
        archive.put(ser, bar(200, start=history.utc(start)), known_at=history.utc(NOW + timedelta(minutes=1)))
        if expected_mode == "WAL":
            assert Path(store.path + "-wal").stat().st_size > 0
            assert anchor.execute("SELECT COUNT(*) FROM candle_versions").fetchone()[0] == 0
        if journal == "WAL_NO_SHM":
            # A frozen standalone source without a writer-owned SHM must
            # reconstruct the index ONLY on the private copy, never source.
            detached = Store(tmp_path / "detached.sqlite")
            for suffix in ("", "-wal"):
                Path(detached.path + suffix).write_bytes(Path(store.path + suffix).read_bytes())
            store = detached
            assert not Path(store.path + "-shm").exists()
        before = _physical_candle_members(store.path)
        source = Path(store.path).absolute()
        opened = []
        real_connect = sqlite3.connect

        def deny_writer(*args, **kwargs):
            pytest.fail("legacy SHADOW attempted write-capable Store.connect")

        def track_sqlite(database, *args, **kwargs):
            assert str(source) not in str(database), "SQLite opened source bytes"
            assert kwargs.get("uri") is True and str(database).endswith("?mode=ro")
            opened.append(str(database))
            return real_connect(database, *args, **kwargs)

        with monkeypatch.context() as probe:
            probe.setattr(store, "connect", deny_writer)
            probe.setattr(sqlite3, "connect", track_sqlite)
            with native_candle_read(store,ser,NOW) as found:
                pass
        assert len(opened) == 1
        assert [row["close"] for row in found] == [str(i) for i in range(100,114)]+["115"]
        assert found[-1]["known_at"] == history.utc(NOW-timedelta(minutes=2))
        assert len({row["version_id"] for row in found})==15
        assert _physical_candle_members(store.path) == before
    finally:
        anchor.close()


def test_legacy_candle_read_unavailable_path_is_never_created(tmp_path):
    missing = Store(tmp_path / "not-created.sqlite")
    with pytest.raises(FileNotFoundError), native_candle_read(missing,series(),NOW):
        pass
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("alias_kind", ["symlink", "hardlink"])
def test_legacy_candle_read_rejects_source_alias_without_opening_or_touching(tmp_path, alias_kind):
    store = Store(tmp_path / "source.sqlite")
    candles.init_schema(store)
    alias = tmp_path / "alias.sqlite"
    if alias_kind == "symlink":
        alias.symlink_to(store.path)
    else:
        os.link(store.path, alias)
    before = _physical_candle_members(store.path)
    with pytest.raises(native_reads.SnapshotError,match="REGULAR_UNALIASED_FILE_REQUIRED"), native_candle_read(Store(alias),series(),NOW):
        pass
    assert _physical_candle_members(store.path) == before


def test_legacy_candle_read_fails_closed_if_snapshot_custody_unavailable(tmp_path, monkeypatch):
    store = Store(tmp_path / "source.sqlite")
    candles.init_schema(store)
    calls = []

    def unavailable(*args, **kwargs):
        calls.append("snapshot")
        raise native_reads.SnapshotError("SOURCE_SNAPSHOT_BUSY")

    monkeypatch.setattr(native_reads, "readonly_copy", unavailable)
    with pytest.raises(native_reads.SnapshotError,match="SOURCE_SNAPSHOT_BUSY"), native_candle_read(store,series(),NOW):
        pass
    assert calls == ["snapshot"]
