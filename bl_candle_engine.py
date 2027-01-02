"""Archivo versionado y barras de muestras PAPER. No es un feed de negocios.

Una lectura de Current no informa todos los negocios ni su volumen individual.
Las barras muestreadas nunca se rotulan OHLCV completo, ni generan VWAP/dollar
bars. Correcciones se anexan con su disponibilidad real; no reescriben el pasado.
"""
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, cash_currency, decimal_value
from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_receipt_primitives import stamp, canonical, fingerprint

TZ = ZoneInfo('America/Argentina/Buenos_Aires')
RESOLUTIONS = {'1m':1,'5m':5,'15m':15,'30m':30,'1h':60,'1d':1440}
SERIES_FIELDS = ('symbol','asset_class','market','currency','settlement','resolution',
                 'source','adjustment','adjustment_basis','price_kind','volume_kind','cash_multiplier')
# Shared expression-index contract belongs to the archive schema.
TRADE_SAMPLE_IDENTITY_SQL = "CASE WHEN json_valid(body_json) THEN json_extract(body_json, '$.identity') END"


class CandleSampleClockError(ValueError):
    """Stored sample clocks cannot authorize a publication at this cut."""


@contextmanager
def _owned_store_connection(store):
    connection = store.connect()
    if type(connection) is sqlite3.Connection:
        # PaperStore returns a plain sqlite3 connection: its context only
        # commits/rolls back. Release FD, WAL reader and page cache explicitly.
        with closing(connection), connection:
            yield connection
    else:
        # Preserve the supplied lifetime contract for historical/read-only
        # adapters which return a self-closing connection/context manager.
        with connection as owned:
            yield owned


def bounds(value, resolution):
    if resolution not in RESOLUTIONS:
        raise ValueError('Resolución no soportada')
    at = aware_datetime(value).astimezone(TZ)
    minutes = RESOLUTIONS[resolution]
    offset = (at.hour*60+at.minute)//minutes*minutes
    start = at.replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(minutes=offset)
    return stamp(start),stamp(start+timedelta(minutes=minutes))


@dataclass(frozen=True)
class Series:
    symbol: str
    asset_class: str
    market: str
    currency: str
    settlement: str
    resolution: str
    source: str
    adjustment: str
    adjustment_basis: str
    price_kind: str
    volume_kind: str
    cash_multiplier: str = 'UNKNOWN'

    def __post_init__(self):
        for name in SERIES_FIELDS:
            value = getattr(self,name)
            if not isinstance(value,str) or not value.strip():
                raise ValueError(f'Falta identidad explícita: {name}')
            literal=name in {'resolution','source','adjustment_basis'} and value.strip().upper()!='UNKNOWN'
            object.__setattr__(self,name,value.strip() if literal else value.strip().upper())
        if self.currency!='UNKNOWN':
            object.__setattr__(self,'currency',cash_currency(self.currency))
        if self.cash_multiplier!='UNKNOWN':
            factor=decimal_value(self.cash_multiplier,'factor monetario',positive=True)
            object.__setattr__(self,'cash_multiplier',format(factor.normalize(),'f'))
        if self.resolution not in RESOLUTIONS:
            raise ValueError('Resolución no soportada')
        if self.adjustment not in {'UNKNOWN','RAW','SPLIT','TOTAL_RETURN'}:
            raise ValueError('Ajuste no identificado')
        if self.adjustment!='UNKNOWN' and self.adjustment_basis=='UNKNOWN':
            raise ValueError('Falta procedencia del tratamiento de ajustes')
        if self.price_kind not in {'PROVIDER_OHLC','TRADE_SAMPLES','MIDQUOTE_SAMPLES'}:
            raise ValueError('Tipo de precio no identificado')
        if self.volume_kind not in {'UNKNOWN','QUANTITY','CONTRACTS','NOMINAL','MONEY'}:
            raise ValueError('Unidad del volumen no identificada')

    @property
    def key(self):
        return fingerprint(asdict(self))


@dataclass(frozen=True)
class Bar:
    start: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal | None = None
    trades: int | None = None
    samples: int = 0
    vwap: Decimal | None = None
    quality: str = 'UNVERIFIED'
    synthetic: bool = False

    def payload(self, series):
        start,end = bounds(self.start,series.resolution)
        if stamp(self.start)!=start:
            raise ValueError('Inicio no alineado con la resolución')
        values = {key:decimal_value(getattr(self,key),key,positive=True) for key in ('open','high','low','close')}
        if not values['low'] <= min(values['open'],values['close']) <= max(values['open'],values['close']) <= values['high']:
            raise ValueError('OHLC inconsistente')
        volume = decimal_value(self.volume,'volumen',nonnegative=True) if self.volume is not None else None
        if volume is not None and series.volume_kind=='UNKNOWN':
            raise ValueError('Volumen sin unidad: conservar en raw, no interpretar')
        for key in ('trades','samples'):
            value=getattr(self,key)
            if value is not None and (not isinstance(value,int) or isinstance(value,bool) or value<0):
                raise ValueError('Cantidad inválida')
        if self.quality not in {'COMPLETE','SAMPLED','CONFLICT','UNVERIFIED','INCOMPLETE'} or not isinstance(self.synthetic,bool):
            raise ValueError('Calidad no identificada')
        if series.price_kind!='PROVIDER_OHLC' and (volume is not None or self.trades is not None or self.vwap is not None or self.quality=='COMPLETE'):
            raise ValueError('Muestras no prueban volumen, negocios ni OHLC completo')
        vwap=decimal_value(self.vwap,'VWAP',positive=True) if self.vwap is not None else None
        if vwap is not None and (not volume or not values['low']<=vwap<=values['high']):
            raise ValueError('VWAP sin volumen o fuera del rango')
        return {'start':start,'end':end,**{k:format(v.normalize(),'f') for k,v in values.items()},
                'volume':str(volume) if volume is not None else None,'trades':self.trades,
                'samples':self.samples,'vwap':str(vwap) if vwap is not None else None,
                'quality':self.quality,'synthetic':self.synthetic}


def init_schema(store):
    with _owned_store_connection(store) as c:
        c.executescript(f'''
        CREATE TABLE IF NOT EXISTS candle_series(
          series_id TEXT PRIMARY KEY, identity_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS candle_versions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, series_id TEXT NOT NULL REFERENCES candle_series(series_id),
          bar_start TEXT NOT NULL, bar_end TEXT NOT NULL, known_at TEXT NOT NULL,
          body_json TEXT NOT NULL, body_hash TEXT NOT NULL,
          UNIQUE(series_id,bar_start,known_at));
        CREATE INDEX IF NOT EXISTS idx_candle_asof ON candle_versions(series_id,bar_start,known_at);
        CREATE TABLE IF NOT EXISTS candle_samples(
          series_id TEXT NOT NULL, event_at TEXT NOT NULL, price TEXT NOT NULL,
          received_at TEXT NOT NULL, snapshot_id INTEGER NOT NULL,
          PRIMARY KEY(series_id,event_at,price));
        CREATE TABLE IF NOT EXISTS candle_dirty(
          series_id TEXT NOT NULL, bar_start TEXT NOT NULL, bar_end TEXT NOT NULL,
          PRIMARY KEY(series_id,bar_start));
        CREATE TABLE IF NOT EXISTS candle_rejections(
          snapshot_id INTEGER PRIMARY KEY, processed_at TEXT NOT NULL, reason TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS candle_worker_state(
          id INTEGER PRIMARY KEY CHECK(id=1), cursor INTEGER NOT NULL DEFAULT 0,
          heartbeat_at TEXT NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS historical_raw_archive(
          id INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT NOT NULL, row_key TEXT NOT NULL,
          body_hash TEXT NOT NULL, recorded_at TEXT NOT NULL, quality TEXT NOT NULL,
          body_json TEXT NOT NULL, UNIQUE(origin,row_key,body_hash));
        CREATE INDEX IF NOT EXISTS idx_iol_trade_sample_time
          ON historical_raw_archive(recorded_at,id)
          WHERE origin='IOL_REST_TRADE_SAMPLE' AND quality='SAMPLED';
        CREATE INDEX IF NOT EXISTS idx_iol_trade_sample_identity_time
          ON historical_raw_archive({TRADE_SAMPLE_IDENTITY_SQL},recorded_at,id)
          WHERE origin='IOL_REST_TRADE_SAMPLE' AND quality='SAMPLED';
        ''')


class CandleArchive:
    def __init__(self,store):
        self.store=store

    @staticmethod
    def register(c,series):
        c.execute('INSERT OR IGNORE INTO candle_series VALUES(?,?)',(series.key,canonical(asdict(series))))

    def put(self,series,bar,*,known_at,connection=None):
        body=bar.payload(series)
        known=stamp(known_at)
        if known<body['end']:
            raise ValueError('Barra aún abierta: no se publica como cerrada')
        if connection is None:
            with _owned_store_connection(self.store) as c:
                c.execute('BEGIN IMMEDIATE')
                return self.put(series,bar,known_at=known,connection=c)
        c=connection
        self.register(c,series)
        previous=c.execute('''SELECT * FROM candle_versions WHERE series_id=? AND bar_start=?
          ORDER BY known_at DESC,id DESC LIMIT 1''',(series.key,body['start'])).fetchone()
        digest=fingerprint(body)
        if previous:
            if known<previous['known_at']:
                raise ValueError('Revisión retroactiva: disponibilidad anterior a la última versión')
            if digest==previous['body_hash']:
                return False
            if known==previous['known_at']:
                raise ValueError('Dos versiones distintas con la misma disponibilidad')
        c.execute('INSERT INTO candle_versions VALUES(NULL,?,?,?,?,?,?)',
                  (series.key,body['start'],body['end'],known,canonical(body),digest))
        return True

    def read(self,series,*,as_of,start=None,end=None,qualities=('COMPLETE',),include_synthetic=False):
        at=stamp(as_of)
        args=[series.key,at,at]
        filters='v.series_id=? AND v.known_at<=? AND v.bar_end<=?'
        if start is not None:
            filters+=' AND v.bar_start>=?'; args.append(stamp(start))
        if end is not None:
            filters+=' AND v.bar_end<=?'; args.append(stamp(end))
        with _owned_store_connection(self.store) as c:
            rows=c.execute('''SELECT v.* FROM candle_versions v WHERE '''+filters+'''
              AND NOT EXISTS (SELECT 1 FROM candle_versions newer
                WHERE newer.series_id=v.series_id AND newer.bar_start=v.bar_start
                  AND newer.known_at<=? AND newer.known_at>v.known_at)
              ORDER BY v.bar_start''',(*args,at)).fetchall()
        result=[]
        for row in rows:
            try:
                body=json.loads(row['body_json'])
                if not isinstance(body, dict):
                    raise ValueError('CANDLE_VERSION_PAYLOAD_INVALID')
                actual=fingerprint(body)
            except (TypeError, ValueError, OverflowError, UnicodeError):
                raise ValueError('CANDLE_VERSION_PAYLOAD_INVALID') from None
            if actual != row['body_hash']:
                raise ValueError('CANDLE_VERSION_DIGEST_MISMATCH')
            # Filtrar DESPUÉS de seleccionar versión: una corrección inválida
            # no habilita rescatar silenciosamente una versión anterior válida.
            if qualities is not None and body['quality'] not in qualities:
                continue
            if body['synthetic'] and not include_synthetic:
                continue
            result.append(body|{'known_at':row['known_at'],'version_id':row['id'],'series_id':series.key})
        return result

    def inventory(self):
        with _owned_store_connection(self.store) as c:
            rows=c.execute('''SELECT s.identity_json,v.series_id,COUNT(DISTINCT v.bar_start) bars,
              COUNT(*) versions,MIN(v.bar_start) first_bar,MAX(v.bar_end) last_bar,
              MAX(v.known_at) last_known_at FROM candle_versions v JOIN candle_series s USING(series_id)
              GROUP BY v.series_id ORDER BY s.identity_json''').fetchall()
        return [dict(r)|json.loads(r['identity_json']) for r in rows]


class SampleMaterializer:
    """Checkpoint y agregados en una transacción acotada; nunca consulta PPI."""
    CLOSED_HEARTBEAT_SECONDS = 60
    CLOSED_IDLE_POLL_SECONDS = 15
    LIVE_IDLE_HEARTBEAT_SECONDS = 10
    LIVE_IDLE_POLL_SECONDS = 2
    def __init__(self,store,resolutions=('1m','5m')):
        if not resolutions or len(set(resolutions))!=len(resolutions) or any(r not in RESOLUTIONS for r in resolutions):
            raise ValueError('Resoluciones inválidas')
        self.store,self.resolutions,self.archive=store,tuple(resolutions),CandleArchive(store)

    def status(self,at,state,detail=''):
        with _owned_store_connection(self.store) as c:
            c.execute('''INSERT INTO candle_worker_state VALUES(1,0,?,?,?)
              ON CONFLICT(id) DO UPDATE SET heartbeat_at=excluded.heartbeat_at,
                state=excluded.state,detail=excluded.detail''',(stamp(at),state,detail))

    def _idle_without_work(self, at, now, *, clock_fn):
        """Skip a writer only while a fresh heartbeat and no due work are proved.

        A new snapshot or overdue dirty bar goes through the original writer
        on this tick. Preserve the CLOSED policy, and during live PREOPEN/OPEN
        preserve the two-second poll and the exact next pending bar boundary.
        Explicit historical cuts retain their prior live write semantics.
        Unknown calendar, SQL errors or missing state use the original writer.
        """
        try:
            phase=byma_paper_spot_phase(aware_datetime(at))
            live=clock_fn is not None and phase in ('PREOPEN','OPEN')
            if not live and phase!='CLOSED':
                return None
        except (OSError, TypeError, ValueError):
            return None
        heartbeat_seconds=self.LIVE_IDLE_HEARTBEAT_SECONDS if live else self.CLOSED_HEARTBEAT_SECONDS
        poll_seconds=self.LIVE_IDLE_POLL_SECONDS if live else self.CLOSED_IDLE_POLL_SECONDS
        try:
            with closing(sqlite3.connect(Path(self.store.path).as_uri()+'?mode=ro',
                                         uri=True,timeout=.05)) as c:
                c.row_factory=sqlite3.Row
                c.execute('PRAGMA query_only=ON')
                c.execute('PRAGMA busy_timeout=50')
                state=c.execute('SELECT cursor,heartbeat_at,state FROM candle_worker_state WHERE id=1').fetchone()
                if state is None or state['state']!='RUNNING':
                    return None
                age=(datetime.fromisoformat(now)-datetime.fromisoformat(state['heartbeat_at'])).total_seconds()
                if age < 0:
                    raise ValueError('Reloj del materializador retrocedió')
                if age >= heartbeat_seconds:
                    return None
                cursor=state['cursor']
                if c.execute('SELECT 1 FROM market_snapshots WHERE id>? LIMIT 1',(cursor,)).fetchone():
                    return None
                result={'cursor':cursor,'accepted':0,'rejected':0,'versions':0,'state':'RUNNING'}
                delay=min(poll_seconds,heartbeat_seconds-age)
                if live:
                    next_end=c.execute('SELECT MIN(bar_end) FROM candle_dirty').fetchone()[0]
                    # The clock may cross a close or the heartbeat deadline
                    # during the hint. In such a case the original writer
                    # obtains its own fresh, locked clock on this same tick.
                    checked=stamp(clock_fn())
                    if checked<now:
                        return None
                    age=(datetime.fromisoformat(checked)-datetime.fromisoformat(state['heartbeat_at'])).total_seconds()
                    if age>=heartbeat_seconds:
                        return None
                    delay=min(poll_seconds,heartbeat_seconds-age)
                    if next_end is not None:
                        if stamp(next_end)<=checked:
                            return None
                        result['next_bar_end']=next_end
                    # Separate marker: only next_poll_seconds grants the
                    # CLOSED follower its existing EOD archive opportunity.
                    result['next_live_poll_seconds']=delay
                else:
                    if c.execute('SELECT 1 FROM candle_dirty WHERE bar_end<=? LIMIT 1',(now,)).fetchone():
                        return None
                    result['next_poll_seconds']=delay
                return result
        except (sqlite3.Error, TypeError, ValueError):
            return None

    def tick(self,at,*,batch_size=100,clock_fn=None):
        now=stamp(at)
        if not 1<=batch_size<=500:
            raise ValueError('Lote fuera del límite')
        idle=self._idle_without_work(at,now,clock_fn=clock_fn)
        if idle is not None:
            return idle
        accepted=rejected=written=0
        with _owned_store_connection(self.store) as c:
            c.execute('BEGIN IMMEDIATE')
            # The scanner may have committed while this writer waited. Only
            # the live worker can advance the cut, and only after taking the
            # lock. Explicit as-of reads and replays keep their original cut.
            if clock_fn is not None:
                locked_at=stamp(clock_fn())
                if locked_at < now:
                    raise ValueError('Reloj del materializador retrocedió')
                now=locked_at
            state=c.execute('SELECT * FROM candle_worker_state WHERE id=1').fetchone()
            if state and now<state['heartbeat_at']:
                raise ValueError('Reloj del materializador retrocedió')
            cursor=state['cursor'] if state else 0
            rows=c.execute('SELECT * FROM market_snapshots WHERE id>? ORDER BY id LIMIT ?',
                           (cursor,batch_size)).fetchall()
            for row in rows:
                try:
                    if row['source']!='PRODUCTION_PAPER':
                        raise ValueError('UNEXPECTED_SNAPSHOT_ORIGIN')
                    if row['last_kind']!='TRADE':
                        raise ValueError('NO_TRADE_SAMPLE')
                    event,received=stamp(row['trade_at']),stamp(row['observed_at'])
                    if not event<=received<=now:
                        raise ValueError('SOURCE_OR_RECEIPT_IN_FUTURE')
                    price=format(decimal_value(row['last'],'precio',positive=True).normalize(),'f')
                    currency=cash_currency(row['currency'])
                    contract=json.loads(row['contract_json']) if row['contract_json'] else {}
                    if not isinstance(contract,dict):
                        raise ValueError('INVALID_CONTRACT_METADATA')
                    factor=str(contract.get('cash_multiplier','UNKNOWN'))
                    if not row['market'] or row['market']=='UNKNOWN' or not row['settlement']:
                        raise ValueError('INCOMPLETE_IDENTITY')
                    # Validate every clock boundary before registering any
                    # series/sample: a rejected source row must leave no data.
                    intervals=[(resolution,*bounds(event,resolution))
                               for resolution in self.resolutions]
                    for resolution,start,end in intervals:
                        # add_quote commits the native sample in the same
                        # transaction. Do not roll the same fact up a second
                        # time under another source. Keep the snapshot path
                        # if the native savepoint failed or was never used.
                        if row['metadata_source']=='IOL_REST':
                            native=Series(row['symbol'],row['asset_class'],row['market'],currency,row['settlement'],
                                resolution,'IOL_REST_TRADE_SAMPLE','RAW','OBSERVED_NOMINAL_PRICE',
                                'TRADE_SAMPLES','UNKNOWN',factor)
                            if c.execute("""SELECT 1 FROM candle_samples WHERE series_id=? AND event_at=?
                                AND price=? AND received_at<=?""",(native.key,event,price,now)).fetchone():
                                continue
                        series=Series(row['symbol'],row['asset_class'],row['market'],currency,row['settlement'],
                            resolution,'PRODUCTION_PAPER_SNAPSHOTS','RAW','OBSERVED_NOMINAL_PRICE',
                            'TRADE_SAMPLES','UNKNOWN',factor)
                        self.archive.register(c,series)
                        inserted=c.execute('INSERT OR IGNORE INTO candle_samples VALUES(?,?,?,?,?)',
                            (series.key,event,price,received,row['id'])).rowcount
                        if inserted:
                            c.execute('INSERT OR IGNORE INTO candle_dirty VALUES(?,?,?)',(series.key,start,end))
                    accepted+=1
                except (ValueError,TypeError,ArithmeticError) as exc:
                    c.execute('INSERT OR IGNORE INTO candle_rejections VALUES(?,?,?)',
                              (row['id'],now,str(exc)[:180]))
                    rejected+=1
                cursor=row['id']
            dirty=c.execute('''SELECT d.*,s.identity_json FROM candle_dirty d JOIN candle_series s USING(series_id)
              WHERE d.bar_end<=? ORDER BY d.bar_end,d.series_id LIMIT ?''',(now,batch_size)).fetchall()
            for pending in dirty:
                series=Series(**json.loads(pending['identity_json']))
                # batch_size bounds dirty bars, not the samples in a bar.
                # Stream the existing ordered index range: OHLC, count and
                # duplicate event detection need only constant Python state.
                first=high=low=last=previous_event=None
                conversion_error=high_error=low_error=None
                count=0
                conflict=False
                with closing(c.execute('''SELECT * FROM candle_samples WHERE series_id=? AND event_at>=?
                  AND event_at<? ORDER BY event_at,received_at,snapshot_id''',
                  (series.key,pending['bar_start'],pending['bar_end']))) as samples:
                    # A native writer can have committed a late receipt before
                    # this explicit/locked cut is evaluated. Never publish it
                    # early or clear its dirty marker. Validate every clock
                    # before exposing any price error, as in the old walk.
                    for sample in samples:
                        try:
                            event, received = stamp(sample['event_at']), stamp(sample['received_at'])
                        except (TypeError, ValueError, OverflowError):
                            raise CandleSampleClockError("CANDLE_SAMPLE_CLOCK_UNVERIFIED") from None
                        if event > received:
                            raise CandleSampleClockError("CANDLE_SAMPLE_CLOCK_UNVERIFIED")
                        if received > now:
                            raise CandleSampleClockError("CANDLE_SAMPLE_RECEIPT_AFTER_CUT")
                        raw_event=sample['event_at']
                        conflict=conflict or (raw_event==previous_event)
                        previous_event=raw_event
                        count+=1
                        if conversion_error is not None:
                            continue
                        try:
                            last=Decimal(sample['price'])
                        except (TypeError, ValueError, ArithmeticError) as exc:
                            conversion_error=exc.with_traceback(None)
                            continue
                        if first is None:
                            first=high=low=last
                            continue
                        # Preserve the former list conversion -> max -> min
                        # exception precedence, even across corrupted rows.
                        # Do not retain exception frames or their local rows.
                        if high_error is None:
                            try:
                                high=max(high,last)
                            except (TypeError, ValueError, ArithmeticError) as exc:
                                high_error=exc.with_traceback(None)
                        if high_error is None and low_error is None:
                            try:
                                low=min(low,last)
                            except (TypeError, ValueError, ArithmeticError) as exc:
                                low_error=exc.with_traceback(None)
                for error in (conversion_error,high_error,low_error):
                    if error is not None:
                        raise error
                if not count:
                    raise IndexError('list index out of range')
                bar=Bar(pending['bar_start'],first,high,low,last,
                        samples=count,quality='CONFLICT' if conflict else 'SAMPLED')
                written+=int(self.archive.put(series,bar,known_at=now,connection=c))
                c.execute('DELETE FROM candle_dirty WHERE series_id=? AND bar_start=?',
                          (series.key,pending['bar_start']))
            more=c.execute('SELECT 1 FROM market_snapshots WHERE id>? LIMIT 1',(cursor,)).fetchone()
            # The same snapshot tells a live worker when the first pending
            # bar becomes due. A replay retains its explicit observation cut.
            next_end=c.execute('SELECT MIN(bar_end) FROM candle_dirty').fetchone()[0]
            pending=next_end is not None and next_end<=now
            state='BACKLOG' if more or pending else 'RUNNING'
            c.execute('''INSERT INTO candle_worker_state VALUES(1,?,?,?,?)
              ON CONFLICT(id) DO UPDATE SET cursor=excluded.cursor,heartbeat_at=excluded.heartbeat_at,
                state=excluded.state,detail=excluded.detail''',
              (cursor,now,state,f'{accepted} lecturas aceptadas; {rejected} rechazadas; {written} versiones'))
        result={'cursor':cursor,'accepted':accepted,'rejected':rejected,'versions':written,'state':state}
        if clock_fn is not None and next_end is not None:
            result['next_bar_end']=next_end
        return result


def archive_raw(c,*,origin,row_key,payload,recorded_at,quality='UNVERIFIED'):
    body=canonical(payload)
    digest=fingerprint(payload)
    # The existing exact-key uniqueness is also the idempotence boundary.
    # SQLite AUTOINCREMENT advances its sequence on INSERT OR IGNORE even
    # when the duplicate row is discarded. Filter that same key inside the
    # atomic insert so replay leaves both the archive and its sequence alone.
    return c.execute('''INSERT OR IGNORE INTO historical_raw_archive
        SELECT NULL,?,?,?,?,?,? WHERE NOT EXISTS (
            SELECT 1 FROM historical_raw_archive
            WHERE origin=? AND row_key=? AND body_hash=?)''',
        (origin,row_key,digest,stamp(recorded_at),quality,body,
         origin,row_key,digest)).rowcount==1


def record_guarded_current_sample(store, identity, capture, *, priority, as_of,
                                  cash_multiplier="UNKNOWN"):
    """Feed the existing dirty-bar queue from an independent Current receipt."""
    from rc6_ppi_global_budget import assert_native_ppi_response_identity
    from rc6_ppi_shared_feed import _five, _sha
    from rc6_ppi_shared_rest_producer import _validate_guard_witness

    key = _five(identity)
    if key[1] in {"CAUCIONES", "FCI", "INDICES"}:
        return False
    payload = capture["native_payload"]
    guard = capture["guard_wire_receipt"]
    digest, received_at, _ = _validate_guard_witness(
        guard, method="current", priority=priority, five_key=key, raw_sha256=_sha(payload))
    assert_native_ppi_response_identity(payload, key)
    event, received, checked = (stamp(value) for value in (payload["date"], received_at, as_of))
    age = (aware_datetime(checked) - aware_datetime(event)).total_seconds()
    if not event <= received <= checked or not 0 <= age <= 120:
        return False
    price = format(decimal_value(payload["price"], "precio", positive=True).normalize(), "f")
    return _record_sampled_trade(store, key, source="PPI_GUARDED_CURRENT", event=event,
                                 received=received, price=price, receipt_id=digest,
                                 wire_sha256=guard["raw_body_sha256"], cash_multiplier=cash_multiplier)


def record_iol_trade_sample(store, observation, *, as_of, connection=None):
    """Append IOL samples with their source identity; never revise prior series."""
    from rc6_iol_market_data import IOLObservation

    if not isinstance(observation, IOLObservation) or observation.current is None:
        return False
    q, evidence = observation.quote, observation.current
    if (q.metadata_source != "IOL_REST" or q.last_kind != "TRADE"
            or q.trade_at != evidence.provider_at
            or q.time_error(as_of, require_trade=True)):
        return False
    event, received = stamp(evidence.provider_at), stamp(evidence.received_at)
    if not event <= received <= stamp(as_of):
        return False
    currency, market = q.monetary_identity()
    identity = (q.symbol, q.asset_class, market, currency, q.settlement)
    price = format(decimal_value(q.last, "precio", positive=True).normalize(), "f")
    counter = None
    trade = q.iol_trade_evidence
    if (isinstance(trade, dict) and trade.get("identity") == list(identity)
            and trade.get("trade_at") == q.trade_at
            and isinstance(trade.get("gateway_generation"), str)
            and re.fullmatch(r"[0-9a-f]{64}", trade["gateway_generation"])):
        try:
            count = decimal_value(trade.get("day_nominals"), "IOL TS", nonnegative=True)
            counter = {"nominals": str(count), "gateway_generation": trade["gateway_generation"]}
            if re.fullmatch(r"[0-9a-f]{64}", str(trade.get("stream_session", ""))):
                counter["stream_session"] = trade["stream_session"]
        except (ValueError, TypeError, ArithmeticError):
            pass
    sample = dict(source="IOL_REST_TRADE_SAMPLE", event=event, received=received, price=price,
                  receipt_id=evidence.data_sha256, wire_sha256=evidence.data_sha256,
                  day_counter=counter, cash_multiplier=str(q.contract.cash_multiplier) if q.contract else "UNKNOWN")
    if connection is not None:
        return _insert_sampled_trade(connection, identity, **sample)
    try:
        return _record_sampled_trade(store, identity, **sample)
    except sqlite3.OperationalError as exc:
        if (getattr(exc, "sqlite_errorcode", 0) & 0xff) not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise
        # The attempt is atomic and receipt-keyed. A fresh transaction gets
        # one bounded retry of contention using the same source/receipt clocks.
        return _record_sampled_trade(store, identity, **sample)


def _record_sampled_trade(store, key, **sample):
    with closing(store.connect()) as c, c:
        c.execute("PRAGMA busy_timeout=250")
        c.execute("BEGIN IMMEDIATE")
        return _insert_sampled_trade(c, key, **sample)


def _insert_sampled_trade(c, key, *, source, event, received, price, receipt_id,
                          wire_sha256, cash_multiplier, day_counter=None):
    series_items = [Series(*key, resolution, source, "RAW", "OBSERVED_NOMINAL_PRICE",
                           "TRADE_SAMPLES", "UNKNOWN", cash_multiplier)
                    for resolution in ("1m", "5m")]
    state = c.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
    if state is None or tuple(state) != ("PRODUCTION_PAPER", 0):
        return False
    missing = [series for series in series_items if not c.execute("""
        SELECT 1 FROM candle_samples WHERE series_id=? AND event_at=? AND price=?""",
        (series.key, event, price)).fetchone()]
    if not missing and source != "IOL_REST_TRADE_SAMPLE":
        return False
    if not archive_raw(c, origin=source, row_key=receipt_id, recorded_at=received,
                       quality="SAMPLED", payload={"identity": key, "trade_at": event,
                       "price": price, "wire_sha256": wire_sha256,
                       **({"iol_day_counter": day_counter} if day_counter is not None else {})}):
        return False
    sample_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    for series in missing:
        start, end = bounds(event, series.resolution)
        CandleArchive.register(c, series)
        inserted = c.execute("INSERT OR IGNORE INTO candle_samples VALUES(?,?,?,?,?)",
                             (series.key, event, price, received, sample_id)).rowcount
        if inserted:
            c.execute("INSERT OR IGNORE INTO candle_dirty VALUES(?,?,?)", (series.key, start, end))
    return True


def migrate_legacy(source_path,store,*,recorded_at,batch_size=500):
    """Copia en cuarentena, no convierte datos desconocidos en OHLCV válido.

    El origen se abre read-only. Nunca se supone plazo, zona, moneda, ajuste ni
    unidad del volumen. Sin tabla vieja: cero filas, sin crear una base vacía.
    """
    path=Path(source_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    if not 1<=batch_size<=1000:
        raise ValueError('Lote de migración fuera del límite')
    result={'read':0,'archived_unverified':0,'already_archived':0}
    origin=str(path)+'#market_historical_ohlcv'
    source=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    source.row_factory=sqlite3.Row
    try:
        if not source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_historical_ohlcv'").fetchone():
            return result
        rows=source.execute('SELECT * FROM market_historical_ohlcv ORDER BY symbol,date')
        while batch:=rows.fetchmany(batch_size):
            with _owned_store_connection(store) as c:
                c.execute('BEGIN IMMEDIATE')
                for row in batch:
                    payload=dict(row)
                    new=archive_raw(c,origin=origin,row_key=canonical([payload['symbol'],payload['date']]),
                                    payload=payload,recorded_at=recorded_at,quality='LEGACY_UNVERIFIED')
                    result['read']+=1
                    result['archived_unverified' if new else 'already_archived']+=1
    finally:
        source.close()
    return result


def _live_candle_wait(result, completed_at, caught_up_once):
    """Wake at a known close, with at most one immediate follow-up per batch."""
    wait_seconds=result.get('next_live_poll_seconds',2)
    if 'next_bar_end' not in result:
        return result.get('next_poll_seconds',wait_seconds)
    seconds = (aware_datetime(result['next_bar_end']) - aware_datetime(completed_at)).total_seconds()
    if seconds <= 0:
        # Release the writer between batches. Do not spin on a stuck series.
        return 2 if caught_up_once else 0
    return min(wait_seconds,seconds)


def _defer_candle_lock(exc, stage):
    code = getattr(exc, "sqlite_errorcode", None)
    if (not isinstance(exc, sqlite3.OperationalError) or type(code) is not int
            or code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)):
        return False
    import logging
    logging.getLogger(__name__).warning("CANDLE_WRITE_DEFERRED stage=%s sqlite_code=%d", stage, code)
    return True


def _publish_candle_state(worker, at, state, detail=""):
    try:
        worker.status(at, state, detail)
    except sqlite3.OperationalError as exc:
        if not _defer_candle_lock(exc, state):
            raise


def run_worker(store,stop,*,clock_fn):
    worker=SampleMaterializer(store)
    caught_up_once = False
    try:
        while not stop.is_set():
            wait_seconds = 2
            try:
                result = worker.tick(clock_fn(), clock_fn=clock_fn)
                wait_seconds = _live_candle_wait(result, clock_fn() if 'next_bar_end' in result else None,
                                                 caught_up_once)
                caught_up_once = wait_seconds == 0 and 'next_bar_end' in result
                if 'next_poll_seconds' in result and not stop.is_set():
                    # Only a verified empty, closed-market poll has spare
                    # time. Finish the existing archive in bounded batches.
                    from rc6_iol_daily_eod import resume_references
                    try:
                        if resume_references(store.path,clock_fn):
                            wait_seconds = 0
                    except (OSError, TypeError, ValueError, sqlite3.Error) as exc:
                        # Keep the last atomic receipt and let the periodic
                        # producer retry. Candle materialization stays live.
                        import logging
                        logging.getLogger(__name__).warning("IOL_EOD_RESUME_DEFERRED %s",type(exc).__name__)
            except Exception as exc:
                # A busy writer cannot safely record another write immediately.
                # Leave the committed cursor untouched for the next normal tick.
                if not _defer_candle_lock(exc, 'TICK'):
                    _publish_candle_state(worker,clock_fn(),'ERROR',type(exc).__name__)
            stop.wait(wait_seconds)
    finally:
        _publish_candle_state(worker,clock_fn(),'STOPPED')
