"""Pruebas de procedencia, revisión temporal y agregación sin volumen inventado."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from be_paper_engine import D, PaperStore
from bl_candle_engine import Bar,CandleArchive,Series,SampleMaterializer,migrate_legacy,stamp
from test_production_paper_v1634 import quote
import bf_production_paper_observer as observer

AT='2026-08-28T11:00:00-03:00'
END='2026-08-28T11:01:00-03:00'


@pytest.fixture
def store(tmp_path):
    return PaperStore(str(tmp_path/'paper.db'))


def series(**changes):
    return Series(**(dict(symbol='GGAL',asset_class='ACCIONES',market='BYMA',currency='ARS',
        settlement='A-24HS',resolution='1m',source='TEST_PROVIDER',adjustment='RAW',
        adjustment_basis='TEST_TERMS',price_kind='PROVIDER_OHLC',volume_kind='QUANTITY',cash_multiplier='1')|changes))


def bar(**changes):
    return Bar(**(dict(start=AT,open=D(100),high=D(102),low=D(99),close=D(101),
        volume=D(20),quality='COMPLETE')|changes))


def sample_series(**changes):
    return series(source='PRODUCTION_PAPER_SNAPSHOTS',adjustment_basis='OBSERVED_NOMINAL_PRICE',
                  price_kind='TRADE_SAMPLES',volume_kind='UNKNOWN',cash_multiplier='UNKNOWN',**changes)


def rows(store,table):
    with store.connect() as c:
        return [dict(r) for r in c.execute('SELECT * FROM '+table)]


def seed_ppi_history_identity(store, *symbols):
    """Seed the complete PPI identity required by the history writer."""
    with store.connect() as connection:
        for symbol in symbols:
            metadata = {
                'ticker': symbol,
                'instrument_type': 'ACCIONES',
                'market': 'BYMA',
                'currency': 'ARS',
                'settlement': 'A-24HS',
                '_discovery_source': 'PPI_PRIMARY',
            }
            connection.execute("""INSERT INTO financial_instrument_catalog VALUES(
              ?,?,'BYMA','ARS','A-24HS','PPI_FIELD','fixture',?,'fixture-run',
              'AVAILABLE','READY_PAPER_SPOT',?)""",
              (symbol, 'ACCIONES', AT, json.dumps(metadata, sort_keys=True)))


@pytest.fixture
def history_pipeline(store, tmp_path, monkeypatch):
    """Exercise incremental history without touching the one-time real runner."""
    import cu_history_store_v2_hf6 as history_v2
    import cv_history_store_adapter_hf6 as history_adapter

    history_store = history_adapter.HistoricalStore(str(tmp_path/'history-v2.db'))
    history_v2.init_schema(history_store)
    monkeypatch.setattr(history_adapter, 'default_history_store', lambda: history_store)
    monkeypatch.setattr(observer, '_history_cutoff_repair_complete', lambda: True)
    monkeypatch.setattr(observer, '_history_end_date', lambda now=None: date(2026, 8, 28))
    return history_store


@pytest.mark.parametrize('changes',[
    {'currency':'USD_MEP'},{'currency':'USD_CCL'},{'settlement':'INMEDIATA'},
    {'market':'ROFEX'},{'source':'OTHER_PROVIDER'},{'asset_class':'FUTUROS'},
    {'adjustment':'SPLIT'},{'adjustment_basis':'OTHER_TERMS'},{'volume_kind':'NOMINAL'},
    {'cash_multiplier':'0.01'},
])
def test_series_no_se_pisan_por_ticker_y_fecha(store,changes):
    archive=CandleArchive(store)
    a,b=series(),series(**changes)
    archive.put(a,bar(),known_at=END)
    archive.put(b,bar(open=D(99)),known_at=END)
    assert archive.read(a,as_of=END)[0]['open']=='100'
    assert archive.read(b,as_of=END)[0]['open']=='99'
    assert len(archive.inventory())==2


def test_revision_corrige_apertura_sin_anticipar_el_dato(store):
    archive=CandleArchive(store); s=series()
    assert archive.put(s,bar(),known_at=END)
    later='2026-08-28T11:05:00-03:00'
    assert archive.put(s,bar(open=D(99)),known_at=later)
    assert archive.read(s,as_of=END)[0]['open']=='100'
    assert archive.read(s,as_of=later)[0]['open']=='99'
    assert not archive.put(s,bar(open=D(99)),known_at='2026-08-28T11:06:00-03:00')
    assert len(rows(store,'candle_versions'))==2


def test_revision_invalida_no_resucita_version_anterior(store):
    archive=CandleArchive(store); s=series()
    archive.put(s,bar(),known_at=END)
    later='2026-08-28T11:02:00-03:00'
    archive.put(s,bar(quality='CONFLICT'),known_at=later)
    assert len(archive.read(s,as_of=END))==1
    assert archive.read(s,as_of=later)==[]
    assert archive.read(s,as_of=later,qualities=None)[0]['quality']=='CONFLICT'


@pytest.mark.parametrize('changes',[
    {'open':D('NaN')},{'high':D('Infinity')},{'low':D(0)},
    {'high':D(100)},{'volume':D(-1)},{'trades':True},{'samples':-1},
    {'vwap':D(200)},{'synthetic':'false'},{'start':'2026-08-28T11:00:00'},
    {'start':'2026-08-28T11:00:01-03:00'},
])
def test_no_guarda_barras_inconsistentes(store,changes):
    with pytest.raises(ValueError): CandleArchive(store).put(series(),bar(**changes),known_at=END)
    assert rows(store,'candle_versions')==[]


def test_barra_abierta_y_retroactividad_rechazadas(store):
    archive=CandleArchive(store); s=series()
    with pytest.raises(ValueError,match='abierta'): archive.put(s,bar(),known_at=AT)
    archive.put(s,bar(),known_at=END)
    with pytest.raises(ValueError,match='misma'): archive.put(s,bar(open=D(99)),known_at=END)
    archive.put(s,bar(open=D(99)),known_at='2026-08-28T11:03:00-03:00')
    with pytest.raises(ValueError,match='retroactiva'):
        archive.put(s,bar(),known_at='2026-08-28T11:02:00-03:00')


def test_muestras_no_aceptan_volumen_vwap_ni_completitud(store):
    archive=CandleArchive(store)
    with pytest.raises(ValueError): archive.put(sample_series(),bar(),known_at=END)
    with pytest.raises(ValueError):
        archive.put(series(volume_kind='UNKNOWN'),bar(),known_at=END)


def test_cierre_sin_nuevas_lecturas_reinicio_y_dedupe_de_zona_horaria(store):
    q=quote(at=AT)
    store.add_quote(q)
    store.add_quote(replace(q,trade_at='2026-08-28T14:00:00Z',last=D('100.00')))
    worker=SampleMaterializer(store)
    worker.tick(AT)
    assert rows(store,'candle_versions')==[]
    worker=SampleMaterializer(PaperStore(store.path))
    worker.tick('2026-08-28T11:05:00-03:00')
    archive=CandleArchive(store)
    assert archive.read(sample_series(),as_of='2026-08-28T11:05:00-03:00')==[]
    b=archive.read(sample_series(),as_of='2026-08-28T11:05:00-03:00',qualities=('SAMPLED',))[0]
    assert b['samples']==1 and b['volume'] is None and b['trades'] is None and b['vwap'] is None
    assert len(rows(store,'candle_samples'))==2  # Una muestra en cada resolución.


def test_llegada_tardia_reconstruye_ohcl_y_conserva_disponibilidad(store):
    archive=CandleArchive(store)
    store.add_quote(quote(price='102',at='2026-08-28T11:00:30-03:00'))
    SampleMaterializer(store).tick(END)
    before=archive.read(sample_series(),as_of=END,qualities=('SAMPLED',))[0]
    assert before['open']=='102'
    late=replace(quote(price='99',at='2026-08-28T11:02:00-03:00'),trade_at=AT)
    store.add_quote(late)
    SampleMaterializer(store).tick(late.observed_at)
    assert archive.read(sample_series(),as_of=END,qualities=('SAMPLED',))[0]['open']=='102'
    after=archive.read(sample_series(),as_of=late.observed_at,qualities=('SAMPLED',))[0]
    assert (after['open'],after['close'],after['low'],after['high'])==('99','102','99','102')


def test_tiempo_de_negocio_no_se_reemplaza_por_recepcion(store):
    q=replace(quote(at=AT),trade_at='2026-08-28T10:58:20-03:00')
    store.add_quote(q)
    SampleMaterializer(store).tick(END)
    b=CandleArchive(store).read(sample_series(),as_of=END,qualities=('SAMPLED',))[0]
    assert b['start']==stamp('2026-08-28T10:58:00-03:00')
    assert b['known_at']==stamp(END)


def test_no_rellena_minutos_sin_observaciones(store):
    store.add_quote(quote(at=AT))
    store.add_quote(quote(at='2026-08-28T11:02:00-03:00'))
    SampleMaterializer(store).tick('2026-08-28T11:05:00-03:00')
    candles=CandleArchive(store).read(sample_series(),as_of='2026-08-28T11:05:00-03:00',qualities=('SAMPLED',))
    assert len(candles)==2 and all(not b['synthetic'] for b in candles)


def test_closed_idle_avoids_empty_sqlite_writer_but_keeps_due_heartbeat_and_new_samples(store, monkeypatch):
    worker=SampleMaterializer(store)
    closed='2026-08-28T18:00:00-03:00'
    first=worker.tick(closed)
    assert first['cursor']==0 and first['state']=='RUNNING'
    initial=rows(store,'candle_worker_state')[0]

    # The previous implementation enters BEGIN IMMEDIATE every two seconds.
    # With no new input the read-only path must never open the writer.
    original_connect=store.connect
    def forbidden_writer():
        raise AssertionError('EMPTY_CLOSED_WRITER')
    monkeypatch.setattr(store,'connect',forbidden_writer)
    idle=worker.tick('2026-08-28T18:00:02-03:00')
    assert idle=={'cursor':0,'accepted':0,'rejected':0,'versions':0,'state':'RUNNING',
                  'next_poll_seconds':worker.CLOSED_IDLE_POLL_SECONDS}
    assert worker.tick('2026-08-28T18:00:58-03:00')['next_poll_seconds']==2
    monkeypatch.setattr(store,'connect',original_connect)
    assert rows(store,'candle_worker_state')[0]==initial

    # A heartbeat is still durable on its due boundary, and a late legitimate
    # snapshot is consumed immediately even though the market is closed.
    worker.tick('2026-08-28T18:01:00-03:00')
    assert rows(store,'candle_worker_state')[0]['heartbeat_at']==stamp('2026-08-28T18:01:00-03:00')
    store.add_quote(quote(at='2026-08-28T16:59:00-03:00'))
    consumed=worker.tick('2026-08-28T18:01:02-03:00')
    assert consumed['cursor']==1 and consumed['accepted']==1
    assert consumed['versions']==2
    assert 'next_poll_seconds' not in consumed
    assert all(b['volume'] is None and b['trades'] is None
               for b in CandleArchive(store).read(sample_series(),
                   as_of='2026-08-28T18:01:02-03:00',qualities=('SAMPLED',)))

    # Invalid old heartbeat must take the original writer and retain its
    # existing clock-regression rejection, never certify an empty tick.
    with store.connect() as c:
        c.execute("UPDATE candle_worker_state SET heartbeat_at='invalid' WHERE id=1")
    with pytest.raises(ValueError,match='retrocedió'):
        worker.tick('2026-08-28T18:01:04-03:00')


@pytest.mark.parametrize('at', ['2026-12-23T10:20:00-03:00', '2026-12-23T11:00:00-03:00'])
def test_live_empty_ticks_keep_two_second_poll_but_do_not_take_writer(store, monkeypatch, at):
    from bl_candle_engine import _live_candle_wait
    start=datetime.fromisoformat(at)
    worker=SampleMaterializer(store)
    worker.tick(start,clock_fn=lambda:start)
    initial=rows(store,'candle_worker_state')[0]
    connect=store.connect
    monkeypatch.setattr(store,'connect',lambda:pytest.fail('EMPTY_LIVE_WRITER'))
    now=start+timedelta(seconds=2)
    idle=worker.tick(now,clock_fn=lambda:now)
    assert idle['cursor']==0 and idle['versions']==0 and idle['state']=='RUNNING'
    assert _live_candle_wait(idle,now,False)==2
    # Live idle is not authorization for the closed-only EOD follower.
    assert 'next_poll_seconds' not in idle
    monkeypatch.setattr(store,'connect',connect)
    assert rows(store,'candle_worker_state')[0]==initial
    # A real new sample must be processed on its next ordinary poll, even
    # before the next idle heartbeat would be owed.
    store.add_quote(quote(at=(start-timedelta(minutes=1)).isoformat()))
    consumed=worker.tick(now,clock_fn=lambda:now)
    assert consumed['cursor']==1 and consumed['versions']>=1
    assert rows(store,'candle_worker_state')[0]['heartbeat_at']==stamp(now)
    due=now+timedelta(seconds=10)
    worker.tick(due,clock_fn=lambda:due)
    assert rows(store,'candle_worker_state')[0]['heartbeat_at']==stamp(due)


def test_live_idle_wait_observes_native_pending_bar_boundary(store, monkeypatch):
    from contextlib import closing
    from bl_candle_engine import _insert_sampled_trade, _live_candle_wait
    close=datetime.fromisoformat('2026-12-23T10:21:00-03:00')
    event=close-timedelta(seconds=5)
    early=close-timedelta(milliseconds=350)
    store.state(mode='PRODUCTION_PAPER',real_orders_sent=0)
    worker=SampleMaterializer(store)
    worker.tick(event,clock_fn=lambda:event)
    with closing(store.connect()) as c, c:
        assert _insert_sampled_trade(c,('GGAL','ACCIONES','BYMA','ARS','A-24HS'),
            source='IOL_REST_TRADE_SAMPLE',event=stamp(event),received=stamp(event),
            price='100',receipt_id='a'*64,wire_sha256='a'*64,cash_multiplier='1')
    connect=store.connect
    monkeypatch.setattr(store,'connect',lambda:pytest.fail('OPEN_BAR_WRITER'))
    pending=worker.tick(early,clock_fn=lambda:early)
    assert pending['next_bar_end']==stamp(close) and pending['versions']==0
    assert _live_candle_wait(pending,early,False)==pytest.approx(.35)
    monkeypatch.setattr(store,'connect',connect)
    consumed=worker.tick(close,clock_fn=lambda:close)
    assert consumed['versions']==1
    assert len(rows(store,'candle_versions'))==1


def test_candle_worker_closes_owned_sqlite_connections_on_success_and_error(store, monkeypatch):
    worker=SampleMaterializer(store)
    original_connect=store.connect
    connections=[]
    def tracked():
        connection=original_connect()
        connections.append(connection)
        return connection
    monkeypatch.setattr(store,'connect',tracked)
    worker.tick(END)
    worker.status(END,'STOPPED')
    with pytest.raises(ValueError,match='retrocedió'):
        worker.tick(AT)
    assert len(connections)==3
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError,match='closed'):
            connection.execute('SELECT 1')


def test_misma_marca_temporal_distinto_precio_es_conflicto(store):
    store.add_quote(quote(price='100',at=AT))
    store.add_quote(quote(price='101',at=AT))
    SampleMaterializer(store).tick(END)
    archive=CandleArchive(store)
    assert archive.read(sample_series(),as_of=END,qualities=('SAMPLED',))==[]
    assert archive.read(sample_series(),as_of=END,qualities=None)[0]['quality']=='CONFLICT'


@pytest.mark.parametrize('change',[
    {'last_kind':'MIDPOINT'},{'last_kind':'UNAVAILABLE'},{'currency':None},
    {'trade_at':None},{'trade_at':'2026-08-28T11:00:00'},
    {'trade_at':'2026-08-28T11:03:00-03:00'},{'observed_at':'2026-08-28T11:03:00-03:00'},
    {'last':D('NaN')},
])
def test_lecturas_invalidas_quedan_rechazadas_sin_inventar_fecha(store,change):
    store.add_quote(replace(quote(at=AT),**change))
    result=SampleMaterializer(store).tick(END)
    assert result['cursor']==1 and result['rejected']==1
    assert rows(store,'candle_versions')==[] and len(rows(store,'candle_rejections'))==1


def test_checkpoint_agregados_y_cursor_se_revierten_juntos(store,monkeypatch):
    store.add_quote(quote(at=AT))
    worker=SampleMaterializer(store)
    def fail(*a,**kw): raise RuntimeError('corte antes del commit')
    monkeypatch.setattr(worker.archive,'put',fail)
    with pytest.raises(RuntimeError): worker.tick(END)
    assert rows(store,'candle_samples')==[] and rows(store,'candle_worker_state')==[]
    assert SampleMaterializer(store).tick(END)['cursor']==1


def test_metadatos_de_contrato_corruptos_no_traban_el_checkpoint(store):
    store.add_quote(quote(at=AT))
    with store.connect() as c:
        c.execute("UPDATE market_snapshots SET contract_json='[]'")
    result=SampleMaterializer(store).tick(END)
    assert result['cursor']==1 and result['rejected']==1
    assert rows(store,'candle_rejections')[0]['reason']=='INVALID_CONTRACT_METADATA'


def test_lotes_y_dos_workers_no_duplican_barras(store):
    store.add_quote(quote(at=AT))
    store.add_quote(quote(at='2026-08-28T11:01:00-03:00'))
    assert SampleMaterializer(store).tick(END,batch_size=1)['state']=='BACKLOG'
    now='2026-08-28T11:05:00-03:00'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:SampleMaterializer(store).tick(now),range(2)))
    assert all(r['cursor']==2 for r in results)
    assert len(CandleArchive(store).read(sample_series(),as_of=now,qualities=('SAMPLED',)))==2
    assert sum(r['versions'] for r in results)==2  # 11:01 y la barra 5m.


def test_migracion_legacy_concilia_reintentos_sin_modificar_origen(store,tmp_path):
    path=tmp_path/'legacy.db'
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE market_historical_ohlcv(symbol TEXT,date TEXT,close REAL,source TEXT)')
        c.execute("INSERT INTO market_historical_ohlcv VALUES('GGAL','2026-08-20',100,'DATA912')")
    original=hashlib.sha256(path.read_bytes()).hexdigest()
    first=migrate_legacy(path,store,recorded_at=AT)
    second=migrate_legacy(path,store,recorded_at=END)
    assert first=={'read':1,'archived_unverified':1,'already_archived':0}
    assert second=={'read':1,'archived_unverified':0,'already_archived':1}
    assert hashlib.sha256(path.read_bytes()).hexdigest()==original
    assert rows(store,'candle_versions')==[]
    raw=rows(store,'historical_raw_archive')[0]
    assert raw['quality']=='LEGACY_UNVERIFIED' and json.loads(raw['body_json'])['close']==100
    missing=tmp_path/'missing.db'
    with pytest.raises(FileNotFoundError): migrate_legacy(missing,store,recorded_at=AT)
    assert not missing.exists()


def history_payload():
    return [{'date':'2026-08-25T17:00:00-03:00','openingPrice':100,'max':105,'min':99,'price':102,'volume':123}]


def test_historial_vacio_no_borra_ultimo_valido_y_raw_se_conserva(store,history_pipeline,monkeypatch):
    observer._support_schema(store)
    seed_ppi_history_identity(store, 'GGAL')
    # The old diagnostic cache may predate the provenance gate. A new PPI
    # response with only request-level currency must not replace it or enter v2.
    with store.connect() as connection:
        connection.execute('INSERT INTO production_history VALUES(?,?,?,?,?,?,?,?)',
            ('GGAL','ACCIONES','A-24HS','2026-08-25','2026-08-25',AT,1,
             json.dumps(history_payload())))
    monkeypatch.setattr(observer,'_historical_targets',lambda _: [('GGAL','ACCIONES','A-24HS')])
    clock=[AT]
    monkeypatch.setattr(observer,'now_iso',lambda:clock[0])
    class Reader:
        payload=history_payload()
        def history(self,*a): return self.payload
    reader=Reader()
    assert observer._download_histories(reader,store)==0
    original=rows(store,'production_history')[0]
    assert rows(history_pipeline,'history_versions_v2')==[]
    reader.payload=[]; clock[0]=END
    assert observer._download_histories(reader,store)==0
    assert rows(store,'production_history')[0]==original
    assert rows(store,'production_history_attempts')[0]['state']=='EMPTY_OR_INVALID'
    assert len(rows(store,'historical_raw_archive'))==2
    health=next(r for r in rows(store,'api_health') if r['component']=='PPI_PRODUCTION_HISTORY')
    assert health['state']=='ROJO'


@pytest.mark.parametrize('other_market,other_currency',[
    ('BYMA','USD'),('OTRO','ARS'),
])
def test_ppi_short_history_request_never_attributes_ambiguous_catalog_identity(
        store,history_pipeline,monkeypatch,other_market,other_currency):
    observer._support_schema(store)
    seed_ppi_history_identity(store,'GGAL')
    with store.connect() as connection:
        connection.execute("""INSERT INTO financial_instrument_catalog VALUES(
          ?,'ACCIONES',?,?,'A-24HS','PPI_FIELD','fixture',?,'fixture-run',
          'STALE','HISTORY_UNVERIFIED','{}')""",
          ('GGAL',other_market,other_currency,AT))
    monkeypatch.setattr(observer,'_historical_targets',
                        lambda _: [('GGAL','ACCIONES','BYMA','ARS','A-24HS')])
    class Reader:
        def history(self,*_):
            pytest.fail('Ambiguous short-key PPI request must not be sent')
    assert observer._download_histories(Reader(),store)==0
    assert rows(history_pipeline,'history_versions_v2')==[]
    attempts=rows(store,'history_attempt_ledger_v2')
    assert len(attempts)==1 and attempts[0]['state']=='ERROR'
    assert 'HISTORY_PROVIDER_IDENTITY_AMBIGUOUS' in attempts[0]['detail']
    assert json.loads(attempts[0]['metadata_json'])['guard_reason']=='HISTORY_PROVIDER_IDENTITY_AMBIGUOUS'
    assert rows(store,'historical_raw_archive')==[]


@pytest.mark.parametrize('payload',[
    ['error','error'], {'data':history_payload()}, [{'message':'no data'}],
    [history_payload()[0]|{'price':0}], [history_payload()[0]|{'volume':float('nan')}],
    [history_payload()[0]|{'date':'2027-01-01T10:00:00-03:00'}],
    [history_payload()[0]|{'date':'2026-08-25'}],
])
def test_contador_no_confunde_errores_o_futuros_con_barras(payload):
    assert observer._history_count(payload,as_of=AT)==0


def test_duplicados_no_inflan_cobertura():
    assert observer._history_count(history_payload()*3,as_of=AT)==1


def test_descarga_fallida_rota_en_vez_de_bloquear_universo(store,history_pipeline,monkeypatch):
    observer._support_schema(store)
    seed_ppi_history_identity(store, 'AAA', 'BBB')
    with store.connect() as c:
        for symbol in ('AAA','BBB'):
            c.execute('INSERT INTO candidate_universe VALUES(?,?,?,?,?,?,?,?)',
                (symbol,'ACCIONES','A-24HS','BYMA',1,'AVAILABLE','TEST',AT))
    monkeypatch.setattr(observer,'HISTORY_BATCH_LIMIT',1)
    class Reader:
        def history(self,*a): raise TimeoutError('fixture')
    assert observer._historical_targets(store)[0][0]=='AAA'
    observer._download_histories(Reader(),store)
    assert observer._historical_targets(store)[0][0]=='BBB'


def test_identidad_de_mercado_ausente_sigue_fallando_cerrado(store,history_pipeline,monkeypatch):
    observer._support_schema(store)
    monkeypatch.setattr(observer,'_historical_targets',lambda _: [('SINID','ACCIONES','A-24HS')])
    class Reader:
        def history(self,*a):
            pytest.fail('Una identidad sin mercado no debe consultar históricos')
    assert observer._download_histories(Reader(),store)==0
    assert rows(store,'production_history')==[]
    assert any(r['event_type']=='HISTORY_V2_ERROR'
               and r['detail']=='SINID: HISTORY_FULL_IDENTITY_MISSING'
               for r in rows(store,'paper_events'))


def test_large_legacy_history_is_blocked_by_schema_not_file_size(
        store,history_pipeline,monkeypatch):
    import cv_history_store_adapter_hf6 as adapter
    observer._support_schema(store)
    source=adapter.default_history_store().path
    with open(source,'r+b') as stream:
        stream.truncate(512*1024*1024+1)
    reached=[]
    def reject_legacy(*args,**kwargs):
        reached.append(True)
        raise ValueError('HISTORY_COPY_MIGRATION_REQUIRED')
    monkeypatch.setattr(observer,'_download_histories_locked',reject_legacy)
    class Reader:
        def history(self,*args):
            pytest.fail('oversized legacy source must not reach PPI')
    assert observer._download_histories(Reader(),store)==0
    assert reached==[True]
    assert any(r['event_type']=='HISTORY_V2_BLOCKED'
               and r['detail']=='HISTORY_COPY_MIGRATION_REQUIRED'
               for r in rows(store,'paper_events'))
    health=next(r for r in rows(store,'api_health') if r['component']=='PPI_PRODUCTION_HISTORY')
    assert health['state']=='AMARILLO' and 'NO_VERIFICADO' in health['detail']


def test_large_migrated_history_reaches_incremental_reader(store,history_pipeline,monkeypatch):
    import cv_history_store_adapter_hf6 as adapter
    observer._support_schema(store)
    source=adapter.default_history_store().path
    with open(source,'r+b') as stream:
        stream.truncate(512*1024*1024+1)
    reached=[]
    monkeypatch.setattr(observer,'_download_histories_locked',
                        lambda *args,**kwargs: reached.append(True) or 7)
    assert observer._download_histories(object(),store)==7
    assert reached==[True]
    assert not any(r['event_type']=='HISTORY_V2_BLOCKED' for r in rows(store,'paper_events'))


def test_postclose_incremental_skips_missing_baseline_without_annual_request(
        store,history_pipeline,monkeypatch):
    observer._support_schema(store)
    seed_ppi_history_identity(store,'GGAL')
    monkeypatch.setattr(observer,'_historical_targets',lambda _: [('GGAL','ACCIONES','A-24HS')])
    class Reader:
        def history(self,*_): pytest.fail('No canonical baseline: no annual PPI request')
    assert observer._download_histories(Reader(),store,incremental_only=True)==0
    assert rows(history_pipeline,'history_versions_v2')==[]


def test_postclose_incremental_caps_one_exact_request_to_thirty_days(
        store,history_pipeline,monkeypatch):
    from cu_history_store_v2_hf6 import Candle,append_candle
    observer._support_schema(store)
    seed_ppi_history_identity(store,'GGAL')
    monkeypatch.setattr(observer,'_historical_targets',lambda _: [('GGAL','ACCIONES','A-24HS')])
    monkeypatch.setattr(observer,'_history_end_date',lambda now=None: date(2026,10,23))
    append_candle(history_pipeline,Candle('GGAL','ACCIONES','BYMA','A-24HS','2026-08-25',
        100,105,99,102,123,'PPI_PRODUCTION_HISTORY',currency='ARS',
        observed_at='2026-08-26T12:00:00-03:00'))
    class Reader:
        calls=[]
        def history(self,*args):
            self.calls.append(args)
            return []
    reader=Reader()
    assert observer._download_histories(reader,store,incremental_only=True)==0
    assert len(reader.calls)==1
    assert reader.calls[0][-2:]==(date(2026,8,26),date(2026,9,24))


def test_panel_no_presenta_muestras_como_cobertura_validada(store,monkeypatch):
    import bg_paper_dashboard as dashboard
    store.add_quote(quote(at=AT))
    SampleMaterializer(store).tick(END)
    monkeypatch.setattr(dashboard,'DB_PATH',store.path)
    page=dashboard.history_page()
    assert 'Archivo incremental de velas' in page and 'TRADE_SAMPLES' in page
    assert 'Históricos cubiertos' not in page and 'no equivale a series validadas' in page
    assert 'Histórico diario y velas intradiarias son capas distintas.' in page
    assert 'Estado de ingesta PPI histórica (auditoría)' in page
