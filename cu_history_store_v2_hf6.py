"""Exact monetary identity, separate price bases and immutable PIT revisions.

History is research evidence and never grants readiness or execution authority.
Legacy four-field databases require an explicit migration on a verified copy.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date as calendar_date, datetime, timezone
from hashlib import sha256
from itertools import islice
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

from bs_instrument_contracts import cash_currency
from history_source_policy_rc6 import POLICY_VERSION, SOURCE_RANK, eligible, quality, source_rank

MAX_BATCH_ROWS = 10000
IDENTITY = ("symbol","instrument_type","market","currency","settlement")
SERIES = (*IDENTITY,"date","price_basis","adjustment_basis")
ART = ZoneInfo("America/Argentina/Buenos_Aires")
SOURCE_REPORTED = "SOURCE_REPORTED"
PPI_REPORTED = "PPI_PRODUCTION_HISTORY_REPORTED"
A3_REPORTED = "A3_CEM_CLOSING"
SOURCE_REPORTED_PROVIDERS = {"IOL_MCP", "IOL_REST", "DATA912", "BYMA_INTERVALORES", PPI_REPORTED, A3_REPORTED}
PPI_REPORTED_SETTLEMENTS = frozenset({"INMEDIATA", "A-24HS", "A-48HS", "A-72HS"})
PPI_REPORTED_SELECTOR = re.compile(r"[A-Z0-9][A-Z0-9 ._/+()-]{0,79}")
DDL = """
CREATE TABLE IF NOT EXISTS history_versions_v2(
 id INTEGER PRIMARY KEY AUTOINCREMENT,symbol TEXT NOT NULL,instrument_type TEXT NOT NULL,
 market TEXT NOT NULL,currency TEXT NOT NULL,settlement TEXT NOT NULL,date TEXT NOT NULL,
 price_basis TEXT NOT NULL,adjustment_basis TEXT NOT NULL,open REAL,high REAL,low REAL,
 close REAL NOT NULL,volume REAL,volume_kind TEXT NOT NULL,source TEXT NOT NULL,
 adjusted INTEGER NOT NULL,event_at TEXT NOT NULL,provider_at TEXT,observed_at TEXT NOT NULL,
 version_known_at TEXT NOT NULL,payload_hash TEXT NOT NULL,previous_version_id INTEGER NOT NULL,
 metadata_json TEXT NOT NULL,
 UNIQUE(symbol,instrument_type,market,currency,settlement,date,price_basis,
        adjustment_basis,source,previous_version_id,payload_hash));
CREATE INDEX IF NOT EXISTS idx_history_versions_v2_identity ON history_versions_v2(
 symbol,instrument_type,market,currency,settlement,date,price_basis,adjustment_basis,id DESC);
CREATE INDEX IF NOT EXISTS idx_history_versions_v2_source ON history_versions_v2(source,version_known_at);
CREATE INDEX IF NOT EXISTS idx_history_versions_v2_exact_revision ON history_versions_v2(
 symbol,instrument_type,market,currency,settlement,date,price_basis,adjustment_basis,
 source,version_known_at DESC,id DESC);
CREATE TABLE IF NOT EXISTS history_canonical_v2(
 symbol TEXT NOT NULL,instrument_type TEXT NOT NULL,market TEXT NOT NULL,currency TEXT NOT NULL,
 settlement TEXT NOT NULL,date TEXT NOT NULL,price_basis TEXT NOT NULL,adjustment_basis TEXT NOT NULL,
 open REAL,high REAL,low REAL,close REAL NOT NULL,volume REAL,volume_kind TEXT NOT NULL,
 source TEXT NOT NULL,adjusted INTEGER NOT NULL,source_rank INTEGER NOT NULL,event_at TEXT NOT NULL,
 provider_at TEXT,observed_at TEXT NOT NULL,version_known_at TEXT NOT NULL,last_checked_at TEXT NOT NULL,
 version_id INTEGER NOT NULL,metadata_json TEXT NOT NULL,
 PRIMARY KEY(symbol,instrument_type,market,currency,settlement,date,price_basis,adjustment_basis),
 FOREIGN KEY(version_id) REFERENCES history_versions_v2(id));
CREATE INDEX IF NOT EXISTS idx_history_canonical_v2_lookup ON history_canonical_v2(
 instrument_type,market,currency,settlement,symbol,price_basis,date);
CREATE TABLE IF NOT EXISTS history_checks_v2(
 version_id INTEGER PRIMARY KEY,last_checked_at TEXT NOT NULL,
 FOREIGN KEY(version_id) REFERENCES history_versions_v2(id));
CREATE TABLE IF NOT EXISTS history_batch_attempts_v2(
 attempt_key TEXT PRIMARY KEY,first_committed_at TEXT NOT NULL,last_checked_at TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state='COMMITTED'),committed_rows INTEGER NOT NULL,
 versions_appended INTEGER NOT NULL,canonical_updates INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS history_batch_rows_v2(
 attempt_key TEXT NOT NULL,ordinal INTEGER NOT NULL,version_id INTEGER NOT NULL,
 payload_hash TEXT NOT NULL,PRIMARY KEY(attempt_key,ordinal),
 FOREIGN KEY(attempt_key) REFERENCES history_batch_attempts_v2(attempt_key),
 FOREIGN KEY(version_id) REFERENCES history_versions_v2(id));
CREATE TABLE IF NOT EXISTS history_source_conflicts_v2(
 current_version_id INTEGER NOT NULL,contender_version_id INTEGER NOT NULL,
 reason TEXT NOT NULL,known_at TEXT NOT NULL,
 PRIMARY KEY(current_version_id,contender_version_id,reason),
 FOREIGN KEY(current_version_id) REFERENCES history_versions_v2(id),
 FOREIGN KEY(contender_version_id) REFERENCES history_versions_v2(id));
"""


def instant(value) -> datetime:
    try:
        parsed = value if isinstance(value,datetime) else datetime.fromisoformat(str(value).replace("Z","+00:00"))
    except (TypeError,ValueError,OverflowError):
        raise ValueError("HISTORY_CLOCK_INVALID") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("HISTORY_CLOCK_AWARE_REQUIRED")
    return parsed.astimezone(timezone.utc)


def utc(value) -> str:
    return instant(value).isoformat(timespec="microseconds")


def _canonical_json(value) -> str:
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False,default=str)


def source_reported_adjustment(source, request_family=None):
    if source not in SOURCE_REPORTED_PROVIDERS:
        raise ValueError("HISTORY_SOURCE_REPORTED_PROVIDER_UNVERIFIED")
    if source == PPI_REPORTED:
        if not isinstance(request_family, str) or not PPI_REPORTED_SELECTOR.fullmatch(request_family):
            raise ValueError("HISTORY_SOURCE_REPORTED_REQUEST_FAMILY_REQUIRED")
        return f"UNKNOWN:{source}:{request_family}"
    if request_family is not None:
        raise ValueError("HISTORY_SOURCE_REPORTED_REQUEST_FAMILY_UNEXPECTED")
    # The provider remains part of the key while the economic series is unknown.
    return f"UNKNOWN:{source}"


def _reported_series(market, currency, settlement, adjustment):
    if currency != "UNKNOWN":
        return False
    ppi_prefix = f"UNKNOWN:{PPI_REPORTED}:"
    if isinstance(adjustment, str) and adjustment.startswith(ppi_prefix):
        return (market == "PPI" and settlement in PPI_REPORTED_SETTLEMENTS
                and bool(PPI_REPORTED_SELECTOR.fullmatch(adjustment.removeprefix(ppi_prefix))))
    if adjustment == source_reported_adjustment(A3_REPORTED):
        return market == "A3" and settlement == "UNKNOWN"
    return (market == "BCBA" and settlement == "UNKNOWN" and adjustment in
            {source_reported_adjustment(source) for source in SOURCE_REPORTED_PROVIDERS
             if source not in {PPI_REPORTED, A3_REPORTED}})


def validate_daily_values(*, date, open, high, low, close, volume, known_at, market,
                          family=None, settlement=None):
    """Shared numeric/session gate, including legacy evidence without identity.

    Passing this gate establishes values only. Currency and exact identity are
    still mandatory at the v2 sink and absent legacy identity stays advisory.
    """
    try:day=calendar_date.fromisoformat(date)
    except (TypeError,ValueError):raise ValueError('HISTORY_DATE_INVALID') from None
    if day.isoformat()!=date:raise ValueError('HISTORY_DATE_INVALID')
    known=instant(known_at)
    if known>datetime.now(timezone.utc):raise ValueError('HISTORY_KNOWN_AT_IN_FUTURE')
    if day>known.astimezone(ART).date():raise ValueError('HISTORY_DATE_IN_FUTURE')
    if day.weekday()>=5:raise ValueError('HISTORY_SESSION_WEEKEND')
    if market=='BYMA':
        from ak_byma_calendar import ANIOS_AUDITADOS,motivo_no_operativo
        from ak_byma_t1_source_clock import (estado_negociacion_fuente_byma,
                                             estado_negociacion_historica_byma)
        historical = estado_negociacion_historica_byma(
            day, market=market, family=family, settlement=settlement)
        if historical in {'CLOSED', 'LIMITED_SETTLEMENT_UNVERIFIED'}:
            raise ValueError('HISTORY_SESSION_NOT_OPERATIONAL')
        if (historical == 'UNVERIFIED' and day.year in ANIOS_AUDITADOS
                and motivo_no_operativo(day)
                and estado_negociacion_fuente_byma(day, market=market, family=family,
                                                   settlement=settlement) != 'LIMITED_T1_SOURCE_ONLY'):
            raise ValueError('HISTORY_SESSION_NOT_OPERATIONAL')
    values={}
    for name,raw in (('open',open),('high',high),('low',low),('close',close),('volume',volume)):
        if isinstance(raw,bool):raise ValueError('HISTORY_NUMBER_BOOLEAN')
        if raw is None:
            if name=='close':raise ValueError('HISTORY_CLOSE_REQUIRED')
            values[name]=None
            continue
        try:number=float(raw)
        except (TypeError,ValueError,OverflowError):raise ValueError('HISTORY_'+name.upper()+'_INVALID') from None
        if not math.isfinite(number):raise ValueError('HISTORY_'+name.upper()+'_NONFINITE')
        if number<0 if name=='volume' else number<=0:
            raise ValueError('HISTORY_'+name.upper()+'_NONPOSITIVE')
        values[name]=number
    ohlc=(values['open'],values['high'],values['low'])
    if any(x is None for x in ohlc) and not all(x is None for x in ohlc):raise ValueError('HISTORY_OHLC_PARTIAL')
    if all(x is not None for x in ohlc) and not values['low']<=min(values['open'],values['close'])<=max(values['open'],values['close'])<=values['high']:
        raise ValueError('HISTORY_OHLC_INCONSISTENT')
    return values


@dataclass(frozen=True)
class Candle:
    # Preserve the original positional API. Missing monetary identity resolves
    # only from explicit metadata, never ticker, family or an ARS default.
    symbol:str
    instrument_type:str
    market:str
    settlement:str
    date:str
    open:float | None
    high:float | None
    low:float | None
    close:float
    volume:float | None
    source:str
    adjusted:bool=False
    observed_at:str | None=None
    metadata:dict | None=None
    currency:str=""
    price_basis:str=""
    adjustment_basis:str=""
    volume_kind:str="UNKNOWN"
    provider_at:str | None=None

    def normalized(self):
        if any(isinstance(getattr(self,name),bool) for name in ('open','high','low','close','volume')):
            raise ValueError('HISTORY_NUMBER_BOOLEAN')
        metadata=dict(self.metadata or {})
        basis=str(self.price_basis or metadata.get("price_basis") or
                  ("UNKNOWN_ADJUSTED" if self.adjusted else "RAW")).strip().upper()
        monetary=self.currency or metadata.get("currency")
        if not monetary: raise ValueError("HISTORY_CURRENCY_REQUIRED")
        if basis == SOURCE_REPORTED:
            if monetary != "UNKNOWN" or metadata.get("currency", "UNKNOWN") != "UNKNOWN":
                raise ValueError("HISTORY_SOURCE_REPORTED_CURRENCY_REQUIRED")
        else:
            try: monetary=cash_currency(monetary)
            except ValueError: raise ValueError("HISTORY_CURRENCY_UNVERIFIED") from None
            if metadata.get("currency") and cash_currency(metadata["currency"])!=monetary:
                raise ValueError("HISTORY_CURRENCY_CONFLICT")
        adjustment=str(self.adjustment_basis or metadata.get("adjustment_basis") or
                       ("RAW_NO_ADJUSTMENT" if basis=="RAW" else "UNKNOWN")).strip()
        metadata["currency"]=monetary
        return replace(self,symbol=str(self.symbol or "").strip().upper(),
            instrument_type=str(self.instrument_type or "").strip().upper(),
            market=str(self.market or "").strip().upper(),settlement=str(self.settlement or "").strip().upper(),
            date=str(self.date or "").strip(),source=str(self.source or "").strip().upper(),
            open=None if self.open is None else float(self.open),high=None if self.high is None else float(self.high),
            low=None if self.low is None else float(self.low),close=float(self.close),
            volume=None if self.volume is None else float(self.volume),currency=monetary,
            adjusted=bool(self.adjusted),
            price_basis=basis,adjustment_basis=adjustment,volume_kind=str(self.volume_kind or "UNKNOWN").upper(),
            observed_at=utc(self.observed_at or datetime.now(timezone.utc)),
            provider_at=utc(self.provider_at) if self.provider_at else None,metadata=metadata)

    def validate(self):
        value=self.normalized()
        reported = value.price_basis == SOURCE_REPORTED
        required = (*IDENTITY[:3], "source") if reported else (*IDENTITY, "source")
        if any(getattr(value,f) in {"","UNKNOWN"} for f in required):
            raise ValueError("HISTORY_IDENTITY_UNVERIFIED")
        if reported and (value.adjusted or value.adjustment_basis != source_reported_adjustment(
                             value.source, value.metadata.get("request_family"))
                         or not _reported_series(value.market, value.currency, value.settlement,
                                                 value.adjustment_basis)):
            raise ValueError("HISTORY_SOURCE_REPORTED_KEY_INVALID")
        from cp_history_ingest_policy_hf6 import OPERATIONAL_HISTORY_FAMILIES,LEGACY_HISTORY_FAMILIES
        if value.instrument_type not in OPERATIONAL_HISTORY_FAMILIES | LEGACY_HISTORY_FAMILIES:
            raise ValueError("HISTORY_FAMILY_UNVERIFIED")
        known=instant(value.observed_at)
        validate_daily_values(date=value.date,open=value.open,high=value.high,low=value.low,
                              close=value.close,volume=value.volume,known_at=known,market=value.market,
                              family=value.instrument_type,settlement=value.settlement)
        if value.price_basis not in {"RAW","SPLIT","DIVIDEND","TOTAL_RETURN","UNKNOWN_ADJUSTED",SOURCE_REPORTED}:
            raise ValueError("HISTORY_PRICE_BASIS_UNVERIFIED")
        if value.price_basis=="RAW" and value.adjusted: raise ValueError("HISTORY_ADJUSTMENT_CONFLICT")
        if value.price_basis not in {"RAW","UNKNOWN_ADJUSTED"} and value.adjustment_basis in {"","UNKNOWN"}:
            raise ValueError("HISTORY_ADJUSTMENT_PROVENANCE_REQUIRED")
        if value.volume_kind not in {"UNKNOWN","QUANTITY","NOMINAL","CONTRACTS","MONEY"}:
            raise ValueError("HISTORY_VOLUME_UNIT_INVALID")
        if value.provider_at and instant(value.provider_at)>known: raise ValueError("HISTORY_PROVIDER_AFTER_KNOWN")
        _canonical_json(value.metadata or {})


def _validate_existing_schema(connection):
    for name in ("history_versions_v2","history_canonical_v2"):
        cols={r[1] for r in connection.execute("PRAGMA table_info("+name+")")}
        required={"currency","price_basis","adjustment_basis","version_known_at","volume_kind"}
        if name=='history_versions_v2':required.add('previous_version_id')
        if cols and not required<=cols:
            raise ValueError("HISTORY_COPY_MIGRATION_REQUIRED")


def _validate_initializer_schema(connection):
    _validate_existing_schema(connection)
    for name in ('history_close_versions_v1','history_close_canonical_v1'):
        cols={r[1] for r in connection.execute('PRAGMA table_info('+name+')')}
        if cols and ('currency' not in cols or (name=='history_close_versions_v1' and 'previous_version_id' not in cols)):
            raise ValueError('HISTORY_CLOSE_COPY_MIGRATION_REQUIRED')


def _init_connection(connection):
    _validate_existing_schema(connection)
    for statement in DDL.split(";"):
        if statement.strip(): connection.execute(statement)


def initialize_history_schema(store, apply):
    prepare=getattr(store,'prepare_history_schema',None)
    if callable(prepare):prepare(_validate_initializer_schema)
    with store.connect() as connection:apply(connection)
    finish=getattr(store,'finish_history_schema',None)
    if callable(finish):finish()


def init_schema(store):
    initialize_history_schema(store,_init_connection)


def require_current_history(connection):
    """Reject incomplete or legacy destinations before existing-store appends."""
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"history_versions_v2", "history_canonical_v2", "history_checks_v2",
                "history_batch_attempts_v2", "history_batch_rows_v2", "history_source_conflicts_v2"}
    if not required <= names:
        raise ValueError("HISTORY_EXISTING_SCHEMA_REQUIRED")
    _validate_existing_schema(connection)


def _key(value): return tuple(getattr(value,f) for f in SERIES)


def _hash(candle):
    value=candle.normalized()
    body={f:getattr(value,f) for f in (*SERIES,"open","high","low","close","volume","volume_kind","source","adjusted","provider_at")}
    body.update({f:(value.metadata or {}).get(f) for f in ("adjustment_factor","corporate_actions")})
    # Provider metadata carries units, multipliers, turnover, publication and
    # other evidence semantics. Changing/removing it is a real revision even
    # when OHLCV is unchanged. Only engine annotations/provenance are omitted.
    body['metadata']={key:item for key,item in (value.metadata or {}).items()
                      if key not in {'session_calendar_status','history_quality','history_policy_version',
                                     'copy_migration_currency'}}
    return sha256(_canonical_json(body).encode()).hexdigest()


def _same_payload(version,digest):
    if version['payload_hash']==digest:return True
    # Native hashes predating provider-metadata coverage remain immutable.
    # Compare their actual stored values with the new payload; never infer a
    # missing old unit or rewrite availability/digest to make a retry match.
    metadata=json.loads(version['metadata_json'])
    if not isinstance(metadata,dict):raise ValueError('HISTORY_METADATA_INVALID')
    fields=(*SERIES,'open','high','low','close','volume','volume_kind','source','adjusted','provider_at')
    stored=Candle(**{field:version[field] for field in fields},
                  observed_at=version['version_known_at'],metadata=metadata)
    return _hash(stored)==digest


def _prefer(new,current):
    if current is None: return True
    value=new.normalized()
    if (value.price_basis,value.adjustment_basis)!=(current["price_basis"],current["adjustment_basis"]): return False
    rank=source_rank(value.source)
    # Historical materialization may carry an old numeric rank. Compare its
    # immutable source using the current policy; reprojection remains a
    # separate audited copy migration, never a silent UPDATE on the host.
    current_rank=source_rank(current["source"])
    if rank!=current_rank: return rank<current_rank
    left,right=instant(value.observed_at),instant(current["version_known_at"])
    return left>right or (left==right and value.source<current["source"])


_WHERE=" AND ".join(f+"=?" for f in SERIES)


def _append_connection(connection,value):
    digest=_hash(value)
    previous=connection.execute("SELECT * FROM history_versions_v2 WHERE "+_WHERE+
        " AND source=? ORDER BY version_known_at DESC,id DESC LIMIT 1",(*_key(value),value.source)).fetchone()
    duplicate=previous is not None and _same_payload(previous,digest)
    if previous is not None and not duplicate:
        if value.observed_at<previous["version_known_at"]: raise ValueError("HISTORY_REVISION_BACKDATED")
        if value.observed_at==previous["version_known_at"]: raise ValueError("HISTORY_REVISION_TIME_CONFLICT")
    appended=not duplicate
    metadata=dict(value.metadata or {})
    metadata["session_calendar_status"]="AUDITED_BYMA_2026" if value.market=="BYMA" and value.date.startswith("2026-") else "HOLIDAYS_NO_VERIFICADO"
    metadata["history_quality"]=quality(value.open,value.high,value.low,value.volume,value.volume_kind)
    metadata["history_policy_version"]=POLICY_VERSION
    if appended:
        fields=(*SERIES,"open","high","low","close","volume","volume_kind","source","adjusted","event_at","provider_at","observed_at","version_known_at","payload_hash","previous_version_id","metadata_json")
        args=(*_key(value),value.open,value.high,value.low,value.close,value.volume,value.volume_kind,value.source,
              int(value.adjusted),value.date,value.provider_at,value.observed_at,value.observed_at,digest,
              int(previous["id"]) if previous else 0,_canonical_json(metadata))
        cursor=connection.execute("INSERT INTO history_versions_v2("+",".join(fields)+") VALUES("+",".join("?" for _ in fields)+")",args)
        version_id=int(cursor.lastrowid)
        version=connection.execute("SELECT * FROM history_versions_v2 WHERE id=?",(version_id,)).fetchone()
    else: version=previous;version_id=int(previous["id"])
    connection.execute("INSERT INTO history_checks_v2 VALUES(?,?) ON CONFLICT(version_id) DO UPDATE SET last_checked_at=MAX(last_checked_at,excluded.last_checked_at)",(version_id,value.observed_at))
    current=connection.execute("SELECT * FROM history_canonical_v2 WHERE "+_WHERE,_key(value)).fetchone()
    conflicts=0
    if appended:
        other_series=connection.execute('''SELECT version_id,source,close,price_basis,adjustment_basis,
            version_known_at FROM history_canonical_v2 WHERE symbol=? AND instrument_type=?
            AND market=? AND currency=? AND settlement=? AND date=?''',_key(value)[:6]).fetchall()
        for other in other_series:
            if (other['price_basis'],other['adjustment_basis'])!=(value.price_basis,value.adjustment_basis):
                reason='INCOMPARABLE_PRICE_BASIS'
            elif other['source']!=value.source and float(other['close'])!=value.close:
                reason='SOURCE_PRICE_DISCREPANCY'
            else:continue
            cursor=connection.execute('INSERT OR IGNORE INTO history_source_conflicts_v2 VALUES(?,?,?,?)',
                (other['version_id'],version_id,reason,max(value.observed_at,other['version_known_at'])))
            conflicts+=int(cursor.rowcount>0)
    # Retry clocks never become evidence availability. ABA corrections acquire
    # a new immutable revision after the intervening version, without races.
    chosen=_prefer(replace(value,observed_at=version["version_known_at"]),current) if appended else current is None
    if chosen:
        fields=(*SERIES,"open","high","low","close","volume","volume_kind","source","adjusted","source_rank","event_at","provider_at","observed_at","version_known_at","last_checked_at","version_id","metadata_json")
        record={f:version[f] for f in fields if f in version.keys()}
        record.update(source_rank=source_rank(value.source),last_checked_at=value.observed_at,version_id=version_id)
        connection.execute("INSERT INTO history_canonical_v2("+",".join(fields)+") VALUES("+",".join("?" for _ in fields)+") ON CONFLICT("+",".join(SERIES)+") DO UPDATE SET "+",".join(f+"=excluded."+f for f in fields if f not in SERIES),tuple(record[f] for f in fields))
    elif int(current["version_id"])==version_id:
        connection.execute("UPDATE history_canonical_v2 SET last_checked_at=MAX(last_checked_at,?) WHERE "+_WHERE,(value.observed_at,*_key(value)))
    return {"version_id":version_id,"version_appended":appended,"canonical_updated":chosen,
            "source_rank":source_rank(value.source),"payload_hash":digest,"conflicts_recorded":conflicts}


def append_many(store,candles:Iterable[Candle],*,attempt_key=None,fill_missing_reference=False):
    values=list(islice(iter(candles),MAX_BATCH_ROWS+1))
    if len(values)>MAX_BATCH_ROWS: raise ValueError("HISTORY_BATCH_ROW_BUDGET_EXHAUSTED")
    values=[v.normalized() for v in values]
    reference_store = getattr(store, "source_reported_only", False) is True
    if fill_missing_reference and not reference_store:
        raise ValueError("HISTORY_MISSING_ONLY_REQUIRES_REFERENCE_STORE")
    if any((value.price_basis == SOURCE_REPORTED) != reference_store for value in values):
        raise ValueError("HISTORY_STORE_SERIES_SCOPE_MISMATCH")
    # Neither IOL daily feed certifies an exact settlement or adjustment.
    # Guard the public write boundary before opening the database. Historical
    # reads and explicit copy migrations retain their own provenance checks.
    if not reference_store and any(value.source in {"IOL_REST", "IOL_MCP"} for value in values):
        raise ValueError("HISTORY_IOL_SOURCE_REPORTED_REQUIRED")
    for value in values: value.validate()
    if not values: return {"versions_appended":0,"canonical_updates":0,"protected_by_precedence":0,"committed_rows":0,"batch_semantics":"ATOMIC_BOUNDED"}
    existing_only = getattr(store, "existing_history_identity", None) is not None
    if not existing_only:
        init_schema(store)
    key=attempt_key or sha256(_canonical_json([(v.observed_at,_hash(v)) for v in values]).encode()).hexdigest()
    results=[]
    with store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if existing_only:
                require_current_history(connection)
            if fill_missing_reference:
                missing = [value for value in values if not connection.execute(
                    "SELECT 1 FROM history_canonical_v2 WHERE " + _WHERE, _key(value),
                ).fetchone()]
                already_present = len(values) - len(missing)
                if not missing:
                    connection.commit()
                    return {"versions_appended": 0, "canonical_updates": 0,
                            "protected_by_precedence": 0, "committed_rows": 0,
                            "already_present": already_present, "batch_semantics": "ATOMIC_BOUNDED"}
                values = missing
                key = sha256(_canonical_json([key, [_key(value) for value in values]]).encode()).hexdigest()
            # The derived key is also a durable committed attempt identity.
            # Replays must not remap an earlier receipt to a later ABA revision.
            prior=connection.execute('SELECT ordinal,version_id,payload_hash FROM history_batch_rows_v2 WHERE attempt_key=? ORDER BY ordinal',
                                     (key,)).fetchall()
            if prior:
                if len(prior)!=len(values):
                    raise ValueError('HISTORY_ATTEMPT_KEY_PAYLOAD_CONFLICT')
                for row,value in zip(prior,values):
                    digest=_hash(value)
                    if row['payload_hash']!=digest:
                        version=connection.execute('SELECT * FROM history_versions_v2 WHERE id=?',(row['version_id'],)).fetchone()
                        if version is None or not _same_payload(version,digest):
                            raise ValueError('HISTORY_ATTEMPT_KEY_PAYLOAD_CONFLICT')
                checked=max(value.observed_at for value in values)
                for row,value in zip(prior,values):
                    connection.execute('UPDATE history_checks_v2 SET last_checked_at=MAX(last_checked_at,?) WHERE version_id=?',
                                       (value.observed_at,row['version_id']))
                    connection.execute(
                        'UPDATE history_canonical_v2 SET last_checked_at=MAX(last_checked_at,?) WHERE '
                        + _WHERE + ' AND version_id=?',
                        (value.observed_at, *_key(value), row['version_id']),
                    )
                    results.append({'version_id':row['version_id'],'version_appended':False,'canonical_updated':False,
                                    'source_rank':source_rank(value.source),'payload_hash':row['payload_hash'],'conflicts_recorded':0})
                connection.execute('UPDATE history_batch_attempts_v2 SET last_checked_at=MAX(last_checked_at,?) WHERE attempt_key=?',
                                   (checked,key))
                connection.commit()
                return {'versions_appended':0,'canonical_updates':0,'protected_by_precedence':0,
                        'committed_rows':len(values),'attempt_key':key,'batch_semantics':'ATOMIC_BOUNDED',
                        'replayed_committed_attempt':True,'row_results':results}
            for value in values: results.append(_append_connection(connection,value))
            versions=sum(int(r["version_appended"]) for r in results)
            canonical=sum(int(r["canonical_updated"]) for r in results)
            checked=max(v.observed_at for v in values)
            connection.execute("INSERT INTO history_batch_attempts_v2 VALUES(?,?,?,'COMMITTED',?,?,?) ON CONFLICT(attempt_key) DO UPDATE SET last_checked_at=MAX(last_checked_at,excluded.last_checked_at)",(key,checked,checked,len(values),versions,canonical))
            connection.executemany('INSERT INTO history_batch_rows_v2 VALUES(?,?,?,?) ON CONFLICT(attempt_key,ordinal) DO UPDATE SET version_id=excluded.version_id,payload_hash=excluded.payload_hash',
                [(key,index,result['version_id'],result['payload_hash']) for index,result in enumerate(results)])
            connection.commit()
        except BaseException:
            connection.rollback();raise
    return {"versions_appended":versions,"canonical_updates":canonical,"protected_by_precedence":len(values)-canonical,
            "committed_rows":len(values),"attempt_key":key,"batch_semantics":"ATOMIC_BOUNDED","row_results":results,
            **({"already_present": already_present} if fill_missing_reference else {})}


def append_candle(store,candle): return append_many(store,[candle])["row_results"][0]


def read_as_of(connection,*,symbol,instrument_type,market,currency,settlement,as_of,
               price_basis="RAW",adjustment_basis="RAW_NO_ADJUSTMENT",
               minimum_quality="CLOSE_ONLY"):
    """Latest PIT revision per source/day, then eligible historical authority."""
    eligible("CLOSE_ONLY",minimum_quality)  # validate even when no rows exist
    cut=utc(as_of)
    identity=tuple(str(x or "").strip().upper() for x in (symbol,instrument_type,market,currency,settlement))
    if price_basis == SOURCE_REPORTED:
        if (any(x in {"", "UNKNOWN"} for x in identity[:2])
                or not _reported_series(*identity[2:], adjustment_basis)):
            raise ValueError("HISTORY_SOURCE_REPORTED_KEY_INVALID")
    elif any(x in {"","UNKNOWN"} for x in identity):
        raise ValueError("HISTORY_IDENTITY_UNVERIFIED")
    cut_at=instant(cut)
    rows=connection.execute("""SELECT v.* FROM history_versions_v2 v WHERE symbol=? AND instrument_type=?
        AND market=? AND currency=? AND settlement=? AND price_basis=? AND adjustment_basis=?
        AND version_known_at<=? AND date<=? ORDER BY date,source,version_known_at,id LIMIT 200001""",
        (*identity,price_basis,adjustment_basis,cut,cut_at.astimezone(ART).date().isoformat()))
    by_source={}
    first_error=None
    try:
        for count,row in enumerate(rows,1):
            if count>200000: raise ValueError('HISTORY_READER_ROW_BUDGET_EXHAUSTED')
            if first_error is not None:
                continue
            try:
                if instant(row["version_known_at"])<=cut_at:
                    by_source[(row["date"],row["source"])]=row
            except (ValueError,TypeError,OverflowError,KeyError,IndexError) as exc:
                # The original cardinality guard preceded the row clocks.
                # Finish counting the bounded cursor before deferring that
                # same first row error, so no over-budget query is accepted.
                first_error=exc.with_traceback(None)
    finally:
        rows.close()
    if first_error is not None:
        raise first_error
    by_day={}
    for row in by_source.values():
        evidence_quality=quality(row["open"],row["high"],row["low"],
                                 row["volume"],row["volume_kind"])
        if not eligible(evidence_quality,minimum_quality):
            continue
        # ISO timestamps have fixed UTC width; no float epoch loses microseconds.
        old=by_day.get(row["date"])
        rank=source_rank(row["source"])
        better_time = old is not None and row["version_known_at"] > old[1]["version_known_at"]
        tie = old is not None and row["version_known_at"] == old[1]["version_known_at"]
        better_tie = tie and (row["source"], -row["id"]) < (old[1]["source"], -old[1]["id"])
        if old is None or rank<old[0] or (rank==old[0] and (better_time or better_tie)):
            by_day[row["date"]]=(rank,row)
    return [dict(by_day[day][1]) for day in sorted(by_day)]


def coverage(connection,*,symbol,instrument_type,market,currency,settlement,as_of=None,
             price_basis="RAW",consumer="HISTORICAL_RESEARCH"):
    cut=as_of or datetime.now(timezone.utc)
    rows=read_as_of(connection,symbol=symbol,instrument_type=instrument_type,market=market,
                    currency=currency,settlement=settlement,as_of=cut,price_basis=price_basis)
    return {"rows":len(rows),"first_date":rows[0]["date"] if rows else None,"last_date":rows[-1]["date"] if rows else None,
            "sources":len({r["source"] for r in rows}),"identity":[symbol,instrument_type,market,currency,settlement],
            "as_of":utc(cut),"price_basis":price_basis,"consumer":consumer,"readiness_implication":"NONE",
            "session_coverage":sorted({r["date"] for r in rows})}


def coverage_inventory(connection, identities, *, as_of, consumer,
                       session=None, minimum_rows=30):
    """Current exact-key cohort coverage, separately from consumer readiness.

    Cohort identity and cut are retained so a historical denominator cannot
    silently be reused for another session or a different monetary universe.
    """
    cut=utc(as_of)
    keys=[]
    for raw in identities:
        if len(raw)!=5: raise ValueError('HISTORY_COVERAGE_FULL_IDENTITY_REQUIRED')
        key=tuple(str(x or '').strip().upper() for x in raw)
        if any(x in {'','UNKNOWN'} for x in key): raise ValueError('HISTORY_COVERAGE_FULL_IDENTITY_REQUIRED')
        key=(*key[:3],cash_currency(key[3]),key[4])
        keys.append(key)
    cohort=sorted(set(keys))
    if not consumer or type(minimum_rows) is not int or minimum_rows<1:
        raise ValueError('HISTORY_COVERAGE_CONSUMER_REQUIRED')
    if session is not None:
        day=calendar_date.fromisoformat(session)
        if day>instant(cut).astimezone(ART).date(): raise ValueError('HISTORY_COVERAGE_SESSION_IN_FUTURE')
    rows=[]
    for key in cohort:
        entry=coverage(connection,symbol=key[0],instrument_type=key[1],market=key[2],
            currency=key[3],settlement=key[4],as_of=cut,consumer=consumer)
        entry.update(covered=entry['rows']>0,sufficient=entry['rows']>=minimum_rows,
                     requested_session=session,session_covered=session in entry['session_coverage'] if session else None)
        rows.append(entry)
    groups={}
    for entry in rows:
        currency=entry['identity'][3]
        group=groups.setdefault(currency,{'denominator':0,'covered':0,'sufficient':0,'session_covered':0})
        group['denominator']+=1
        for name in ('covered','sufficient','session_covered'):group[name]+=int(bool(entry[name]))
    return {'schema':'rc6.history-exact-key-coverage.v1','as_of':cut,'consumer':consumer,
            'session':session,'price_basis':'RAW','minimum_rows':minimum_rows,
            'cohort_sha256':sha256(_canonical_json(cohort).encode()).hexdigest(),
            'denominator':len(cohort),'duplicate_identities':len(keys)-len(cohort),
            'covered':sum(int(r['covered']) for r in rows),'missing':sum(int(not r['covered']) for r in rows),
            'sufficient':sum(int(r['sufficient']) for r in rows),'by_currency':groups,
            'rows':rows,'readiness_implication':'NONE','runtime_verified':False}


def resolve_legacy_currency(explicit, mapped):
    """Use an explicit row quote or one proven mapping, never a currency guess."""
    try:
        monetary=cash_currency(explicit) if explicit else None
        choices={cash_currency(value) for value in mapped} if isinstance(mapped,(list,tuple,set)) else ({cash_currency(mapped)} if mapped else set())
    except ValueError:raise ValueError('HISTORY_CURRENCY_UNVERIFIED') from None
    if monetary:
        if choices and monetary not in choices:raise ValueError('HISTORY_CURRENCY_MAPPING_CONFLICT')
        return monetary
    if not choices:raise ValueError('HISTORY_CURRENCY_UNVERIFIED')
    if len(choices)!=1:raise ValueError('HISTORY_CURRENCY_AMBIGUOUS')
    return next(iter(choices))


def _legacy_version_provenance(metadata, observed_at):
    """Never turn a legacy ingest clock or adjustment flag into PIT/basis proof."""
    basis=metadata.get('price_basis')
    adjustment=metadata.get('adjustment_basis')
    known_at=metadata.get('version_known_at')
    volume_kind=metadata.get('volume_kind')
    if basis not in {'RAW','SPLIT','DIVIDEND','TOTAL_RETURN'}:
        raise ValueError('HISTORY_PRICE_BASIS_PROVENANCE_REQUIRED')
    if not adjustment or adjustment=='UNKNOWN':
        raise ValueError('HISTORY_ADJUSTMENT_PROVENANCE_REQUIRED')
    if basis=='RAW' and adjustment!='RAW_NO_ADJUSTMENT':
        raise ValueError('HISTORY_ADJUSTMENT_CONFLICT')
    if not known_at:
        raise ValueError('HISTORY_PIT_CLOCK_PROVENANCE_REQUIRED')
    known=utc(known_at)
    if instant(known)>instant(observed_at):
        raise ValueError('HISTORY_PIT_CLOCK_AFTER_OBSERVATION')
    if volume_kind not in {'UNKNOWN','QUANTITY','NOMINAL','CONTRACTS','MONEY'}:
        raise ValueError('HISTORY_VOLUME_UNIT_PROVENANCE_REQUIRED')
    return basis,adjustment,known,volume_kind


def _migrate_history_tables(c, *, currency_map, mapping_digest, max_rows, check, record_rows):
    """Transform the anchored schema in the caller's transaction."""
    columns={r[1] for r in c.execute("PRAGMA table_info(history_versions_v2)")}
    close_columns={r[1] for r in c.execute('PRAGMA table_info(history_close_versions_v1)')}
    close_legacy=bool(close_columns) and not {'currency','previous_version_id'}<=close_columns
    if not columns and not close_legacy:raise ValueError('HISTORY_MIGRATION_SOURCE_SCHEMA_REQUIRED')
    if 'currency' in columns and not close_legacy:raise ValueError('HISTORY_MIGRATION_ALREADY_CURRENT')
    full_legacy=bool(columns) and 'currency' not in columns
    version_count=int(c.execute("SELECT COUNT(*) FROM history_versions_v2").fetchone()[0]) if full_legacy else 0
    if version_count>max_rows:raise ValueError('HISTORY_MIGRATION_ROW_BUDGET_EXHAUSTED')
    if full_legacy:
        c.execute("ALTER TABLE history_canonical_v2 RENAME TO history_canonical_v2_legacy")
        c.execute("ALTER TABLE history_versions_v2 RENAME TO history_versions_v2_legacy")
        for index in ("idx_history_versions_v2_identity","idx_history_versions_v2_source","idx_history_canonical_v2_lookup"): c.execute("DROP INDEX IF EXISTS "+index)
    _init_connection(c)
    if record_rows:
        c.execute("CREATE TABLE history_migration_quarantine_v2(old_version_id INTEGER PRIMARY KEY,reason TEXT NOT NULL,payload_hash TEXT NOT NULL)")
        c.execute("CREATE TABLE history_migration_map_v2(old_version_id INTEGER PRIMARY KEY,new_version_id INTEGER NOT NULL)")
    migrated=quarantined=0
    def ordering(value):
        try:return utc(value)
        except ValueError:return ""
    c.create_function('rc6_migration_utc',1,ordering,deterministic=True)
    # Read the immutable legacy table with SQLite's bounded cursor and
    # insert into distinct v2 tables on this same transaction. A full
    # Python list and per-row schema/init connections scale poorly.
    rows=c.execute("SELECT * FROM history_versions_v2_legacy "
                   "ORDER BY rc6_migration_utc(observed_at),id") if full_legacy else ()
    for record in rows:
        check()
        row=dict(record)
        c.execute('SAVEPOINT history_migration_row')
        try:
            metadata=json.loads(row["metadata_json"] or "{}")
            if not isinstance(metadata,dict):raise ValueError('HISTORY_METADATA_INVALID')
            oldkey=tuple(str(row[f] or '').strip().upper() for f in ("symbol","instrument_type","market","settlement"))
            mapped=currency_map.get(oldkey)
            explicit=metadata.get("currency")
            monetary=resolve_legacy_currency(explicit,mapped)
            basis,adjustment,known_at,volume_kind=_legacy_version_provenance(
                metadata,row['observed_at'])
            metadata['copy_migration_currency']={'origin':'LEGACY_METADATA' if explicit else 'EXPLICIT_REVIEWED_MAPPING',
                'mapping_sha256':mapping_digest,'legacy_version_id':row['id']}
            metadata['legacy_observed_at']=row['observed_at']
            value=Candle(**{f:row[f] for f in ("symbol","instrument_type","market","settlement","date","open","high","low","close","volume","source","adjusted")},
                         observed_at=known_at,metadata=metadata,currency=monetary,
                         price_basis=basis,adjustment_basis=adjustment,
                         volume_kind=volume_kind,provider_at=metadata.get('provider_at')).normalized()
            value.validate()
            result=_append_connection(c,value)
            if record_rows:
                c.execute("INSERT INTO history_migration_map_v2 VALUES(?,?)",(row["id"],result["version_id"]))
            c.execute('RELEASE SAVEPOINT history_migration_row')
            migrated+=1
        except (ValueError,TypeError,KeyError) as exc:
            c.execute('ROLLBACK TO SAVEPOINT history_migration_row')
            c.execute('RELEASE SAVEPOINT history_migration_row')
            reason=str(exc) if str(exc).startswith("HISTORY_") else "HISTORY_MIGRATION_ROW_INVALID"
            # The source bytes stay in the renamed archive table in either mode.
            if record_rows:
                raw_hash=sha256(json.dumps(row,sort_keys=True,separators=(',',':'),default=str).encode()).hexdigest()
                c.execute("INSERT INTO history_migration_quarantine_v2 VALUES(?,?,?)",(row["id"],reason,raw_hash))
            quarantined+=1
    from ea_history_close_series_hf2 import migrate_legacy_tables
    close_migration=migrate_legacy_tables(c,currency_map=currency_map,max_rows=max_rows-version_count,check=check,
                                          mapping_digest=mapping_digest,record_rows=record_rows)
    if version_count != migrated + quarantined:
        raise ValueError("HISTORY_MIGRATION_VERSION_ACCOUNTING_FAILED")
    require_current_history(c)
    _validate_initializer_schema(c)
    return {"source_rows":version_count,"migrated_rows":migrated,"quarantined_rows":quarantined,
            "close_only":close_migration,"currency_mapping_sha256":mapping_digest}


def upgrade_existing_history(store, *, expected_versions, seconds=300, max_rows=1000000):
    """Upgrade an existing pinned file atomically, preserving the original version tables."""
    if getattr(store, "existing_history_identity", None) is None:
        raise ValueError("HISTORY_EXISTING_DESTINATION_REQUIRED")
    if (type(expected_versions) is not int or type(max_rows) is not int
            or not 0 <= expected_versions <= max_rows <= 1000000
            or type(seconds) is not int or not 0 < seconds <= 600):
        raise ValueError("HISTORY_MIGRATION_BOUNDED_BUDGET_REQUIRED")
    deadline = time.monotonic() + seconds

    def check():
        if time.monotonic() >= deadline:
            raise ValueError("HISTORY_MIGRATION_TIME_BUDGET_EXHAUSTED")

    with store.connect() as connection:
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        connection.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(history_versions_v2)")}
        # A successful prior apply can be retried only with the same frozen legacy archive.
        if "currency" in columns:
            require_current_history(connection)
            _validate_initializer_schema(connection)
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if not {"history_versions_v2_legacy", "history_canonical_v2_legacy"} <= tables:
                raise ValueError("HISTORY_MIGRATION_LEGACY_POINTERS_MISSING")
            archived = connection.execute("SELECT COUNT(*) FROM history_versions_v2_legacy").fetchone()[0]
            if archived != expected_versions:
                raise ValueError("HISTORY_MIGRATION_SOURCE_COUNT_CHANGED")
            _check_migrated_history(connection)
            return {"state":"SCHEMA_ALREADY_UPGRADED","source_rows":archived}
        legacy = connection.execute("SELECT COUNT(*) FROM history_versions_v2").fetchone()[0]
        if legacy != expected_versions:
            raise ValueError("HISTORY_MIGRATION_SOURCE_COUNT_CHANGED")
        canonical = connection.execute("SELECT COUNT(*) FROM history_canonical_v2").fetchone()[0]
        result = _migrate_history_tables(
            connection, currency_map={}, mapping_digest=sha256(b"[]").hexdigest(),
            max_rows=max_rows, check=check, record_rows=False)
        archived = connection.execute("SELECT COUNT(*) FROM history_versions_v2_legacy").fetchone()[0]
        archived_canonical = connection.execute("SELECT COUNT(*) FROM history_canonical_v2_legacy").fetchone()[0]
        if archived != legacy or archived_canonical != canonical:
            raise ValueError("HISTORY_MIGRATION_VERSION_ACCOUNTING_FAILED")
        _check_migrated_history(connection)
        check()
        return {"state":"SCHEMA_UPGRADED","legacy_canonical_rows":archived_canonical,**result}


def _check_migrated_history(connection):
    if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("HISTORY_MIGRATION_INTEGRITY_FAILED")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("HISTORY_MIGRATION_FOREIGN_KEY_FAILED")


def migrate_copy(source,destination,*,currency_map=None,seconds=60,max_source_bytes=512*1024*1024,
                 max_rows=1000000,scratch_root=None,max_scratch_bytes=None):
    """Preserve source and legacy tables; migrate only explicit currency.

    Mapping keys are exact (symbol,family,market,settlement), with a single
    externally evidenced currency. Missing/conflicting/ambiguous rows remain
    in quarantine with their original immutable source records preserved.
    A larger source requires an explicit disk-backed scratch budget and never
    raises the runtime reader's global 512 MiB budget.
    """
    from rc6_audit_evidence.sqlite_snapshot import readonly_copy
    source,destination=Path(source).absolute(),Path(destination).absolute()
    destination_members=[Path(str(destination)+suffix) for suffix in ('','-wal','-shm','-journal')]
    if source==destination or any(path.exists() or path.is_symlink() for path in destination_members):
        raise ValueError("HISTORY_NEW_COPY_DESTINATION_REQUIRED")
    frozen_map={}
    for raw_key,mapped in (currency_map or {}).items():
        if not isinstance(raw_key,tuple) or len(raw_key)!=4:
            raise ValueError('HISTORY_MIGRATION_MAPPING_KEY_INVALID')
        key=tuple(str(value or '').strip().upper() for value in raw_key)
        if any(value in {'','UNKNOWN'} for value in key):raise ValueError('HISTORY_MIGRATION_MAPPING_KEY_INVALID')
        choices=mapped if isinstance(mapped,(list,tuple,set)) else [mapped]
        try:frozen_map[key]=tuple(sorted({cash_currency(value) for value in choices}))
        except ValueError:raise ValueError('HISTORY_CURRENCY_UNVERIFIED') from None
    currency_map=frozen_map
    mapping_digest=sha256(_canonical_json(sorted((list(key),value) for key,value in currency_map.items())).encode()).hexdigest()
    if (isinstance(seconds,bool) or not isinstance(seconds,(int,float)) or
            not 0<seconds<=3600 or type(max_rows) is not int or not 0<max_rows<=5000000):
        raise ValueError('HISTORY_MIGRATION_BOUNDED_BUDGET_REQUIRED')
    if type(max_source_bytes) is not int or not 0<max_source_bytes<=2*1024**3:
        raise ValueError('HISTORY_MIGRATION_SOURCE_BUDGET_REQUIRED')
    if (max_source_bytes>512*1024**2 or seconds>300) and (scratch_root is None or max_scratch_bytes is None):
        raise ValueError('HISTORY_MIGRATION_DEDICATED_SCRATCH_REQUIRED')
    if scratch_root is not None and (source==Path(scratch_root).absolute() or
                                     Path(scratch_root).absolute() in source.parents):
        raise ValueError('HISTORY_MIGRATION_SOURCE_SCRATCH_OVERLAP')
    deadline=time.monotonic()+seconds
    def check(*_):
        if time.monotonic()>=deadline:raise ValueError('HISTORY_MIGRATION_TIME_BUDGET_EXHAUSTED')
    try:
        with readonly_copy(source,deadline=deadline,max_source_bytes=max_source_bytes,
                           scratch_root=scratch_root,max_scratch_bytes=max_scratch_bytes) as original:
            output=sqlite3.connect(destination)
            try: original.backup(output,pages=256,progress=check)
            finally: output.close()
        class Store:
            @contextmanager
            def connect(self):
                connection=sqlite3.connect(destination);connection.row_factory=sqlite3.Row
                try: yield connection;connection.commit()
                except BaseException: connection.rollback();raise
                finally: connection.close()
        store=Store()
        with store.connect() as c:
            c.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
            c.execute("BEGIN IMMEDIATE")
            result = _migrate_history_tables(
                c, currency_map=currency_map, mapping_digest=mapping_digest,
                max_rows=max_rows, check=check, record_rows=True)
            _check_migrated_history(c)
        return {"state":"COPY_MIGRATED",**result,"source_mutation":False,"full_ingestion_repeated":False}
    except BaseException:
        for path in destination_members:
            if path.exists():path.unlink()
        raise
