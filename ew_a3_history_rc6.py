"""RC6 A3 historical background ingestion.

Read-only against A3 CEM; writes only normalized historical evidence + its own
checkpoint ledger. It has no order methods and never participates in the live
PPI decision path.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import time
from zoneinfo import ZoneInfo

from cv_history_store_adapter_hf6 import default_history_store
from cu_history_store_v2_hf6 import (
    SOURCE_REPORTED, append_many, init_schema as init_history_schema,
    require_current_history, source_reported_adjustment,
)
from cz_a3_cem_public_history_hf6 import A3CEMPublicReadOnlyClient, assert_cem_invariants
from db_a3_cem_normalizer_hf6 import (
    assert_cem_normalizer_invariants, closing_session_bounds, closing_to_candle, normalize_symbols,
)
from cy_market_source_arbitration_hf6 import assert_source_invariants
from fd_a3_identity_mapper_rc6 import A3IdentityError, align_dlr, porota_to_a3_dlr
from rc6_data_retention import bounded_daily_start, daily_start

TZ=ZoneInfo('America/Argentina/Buenos_Aires')
FAMILIES={'FUTUROS','OPCIONES'}
STATE_DDL='''
CREATE TABLE IF NOT EXISTS a3_history_ingest_state_rc6_v2(
  source TEXT NOT NULL,symbol TEXT NOT NULL,instrument_type TEXT NOT NULL,
  market TEXT NOT NULL,currency TEXT NOT NULL,settlement TEXT NOT NULL,
  last_complete_day TEXT,status TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,
  empty_observations INTEGER NOT NULL DEFAULT 0,last_attempt_at TEXT,
  last_success_at TEXT,last_error TEXT NOT NULL DEFAULT '',rows_last INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(source,symbol,instrument_type,market,currency,settlement));
'''


def init_state(store):
    with store.connect() as c: c.executescript(STATE_DDL)


def _tables(c):
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def load_targets(store, *, reference_only=False):
    """Only exact verified Porota identities; no market/settlement inference."""
    with store.connect() as c:
        tables = _tables(c)
        if reference_only:
            if 'financial_instrument_catalog' not in tables:
                return []
            table = 'financial_instrument_catalog'
            predicate = """status='AVAILABLE' AND market IN ('A3','ROFEX')
              AND COALESCE(json_extract(CASE WHEN json_valid(metadata_json) THEN metadata_json END,
                                        '$._discovery_source'),
                           json_extract(CASE WHEN json_valid(metadata_json) THEN metadata_json END,
                                        '$.raw._discovery_source'))='PPI_PRIMARY'"""
        else:
            if 'candidate_universe' not in tables: return []
            cols={r[1] for r in c.execute('PRAGMA table_info(candidate_universe)')}
            needed={'ticker','instrument_type','market','settlement','status'}
            if not needed.issubset(cols): return []
            if 'candidate_identity_v2' in tables:
                table='candidate_identity_v2';predicate="can_simulate=1 AND status='AVAILABLE'"
            elif 'financial_instrument_catalog' in tables:
                table='financial_instrument_catalog';predicate="status='AVAILABLE'"
            elif 'currency' in cols:
                table='candidate_universe';predicate="status='AVAILABLE'"
            else: return []
        rows=c.execute(f'''SELECT ticker,instrument_type,market,currency,settlement FROM {table}
          WHERE {predicate} ORDER BY instrument_type,ticker,market,currency,settlement''').fetchall()
    out=[]
    for row in rows:
        symbol,family,market,currency,settlement=(str(x or '').upper().strip() for x in row)
        # CEM is A3 history. BYMA options may be PAPER-ready, but their
        # symbol alone does not establish an A3 contract or quote basis.
        if family not in FAMILIES or market not in {'A3','ROFEX'}: continue
        if any(x in {'','UNKNOWN'} for x in (symbol,market,currency,settlement)): continue
        out.append((symbol,family,market,currency,settlement))
    if reference_only:
        counts = Counter(target[:2] for target in out)
        return [target for target in out if counts[target[:2]] == 1]
    return out


def _payload_rows(payload):
    if isinstance(payload,dict) and isinstance(payload.get('data'),list): return payload['data']
    if isinstance(payload,list): return payload
    return []


def _resolve_source_identity(symbol,family,by_identity,*,reference_only=False):
    """Resolve only direct identities or the proven simple DLR grammar.

    The mapper is used only to address the read-only A3 source.  The verified
    Porota target identity remains the history-store key.  Options, spreads,
    variants and any unsupported/fuzzy form remain fail-closed.
    """
    direct=by_identity.get((symbol,family))
    if direct is not None:
        return direct,symbol,'EXACT_SOURCE_SYMBOL'
    if family!='FUTUROS':
        return None,None,'ALIGNMENT_UNVERIFIED'
    try:
        source_symbol=porota_to_a3_dlr(symbol)
    except A3IdentityError:
        return None,None,'ALIGNMENT_UNVERIFIED'
    meta=by_identity.get((source_symbol,family))
    if meta is None:
        return None,None,'ALIGNMENT_UNVERIFIED'
    try:
        aligned=align_dlr(porota_symbol=symbol,a3_symbol=source_symbol)
    except A3IdentityError:
        return None,None,'ALIGNMENT_UNVERIFIED'
    # The reference path preserves the literal PPI ticker for DIC/ENE aliases.
    if aligned.a3_symbol != source_symbol or (
        not reference_only and aligned.porota_symbol != symbol
    ):
        return None,None,'ALIGNMENT_UNVERIFIED'
    return meta,source_symbol,aligned.alignment_status


def _state(store,target,source):
    with store.connect() as c:
        row=c.execute('''SELECT * FROM a3_history_ingest_state_rc6_v2 WHERE
          source=? AND symbol=? AND instrument_type=? AND market=? AND currency=? AND settlement=?''',
          (source,*target)).fetchone()
        return dict(row) if row else None


def _record(store,target,source,*,status,day,rows,error='',empty=False,success=False,at=None):
    now=(at or datetime.now(TZ)).isoformat(timespec='seconds')
    prev=_state(store,target,source) or {}
    empty_count=int(prev.get('empty_observations') or 0)+(1 if empty else 0)
    if not empty: empty_count=0
    with store.connect() as c:
        c.execute('''INSERT INTO a3_history_ingest_state_rc6_v2(
          source,symbol,instrument_type,market,currency,settlement,last_complete_day,status,attempts,
          empty_observations,last_attempt_at,last_success_at,last_error,rows_last)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(source,symbol,instrument_type,market,currency,settlement) DO UPDATE SET
            last_complete_day=excluded.last_complete_day,status=excluded.status,
            attempts=a3_history_ingest_state_rc6_v2.attempts+1,
            empty_observations=excluded.empty_observations,last_attempt_at=excluded.last_attempt_at,
            last_success_at=CASE WHEN excluded.last_success_at IS NOT NULL THEN excluded.last_success_at ELSE a3_history_ingest_state_rc6_v2.last_success_at END,
            last_error=excluded.last_error,rows_last=excluded.rows_last''',
          (source,*target,day,status,int(prev.get('attempts') or 0)+1,empty_count,now,now if success else None,str(error)[:500],int(rows)))
    return empty_count


def _range_for(mode,current,state):
    today=current.date()
    # A daily session series may contain at most 365 calendar dates including
    # today.  A stale checkpoint never authorizes a wider provider request.
    oldest_retained=daily_start(current)
    last=None
    try: last=date.fromisoformat(str((state or {}).get('last_complete_day') or ''))
    except Exception: last=None
    if mode=='BOOTSTRAP':
        start=max(oldest_retained, (last+timedelta(days=1)) if last else oldest_retained)
    elif mode=='WEEKEND_DEEP':
        start=max(today-timedelta(days=180),(last+timedelta(days=1)) if last else today-timedelta(days=180))
    elif mode=='RECONCILE':
        start=today-timedelta(days=10)
    else:  # DAILY_INCREMENTAL
        start=(last+timedelta(days=1)) if last else today-timedelta(days=7)
    return bounded_daily_start(start,current),today


def _distinct_closes(candles, current):
    """One CEM close per contract and session, preserving adjustment separately."""
    from co_market_sessions_hf6 import A3_SESSIONS
    selected, values = {}, {}
    for candle in candles:
        if candle.date == current.date().isoformat():
            product = candle.symbol.split("/")[0]
            window = A3_SESSIONS.get(product)
            floor = window.regular_close if window else max(w.regular_close for w in A3_SESSIONS.values())
            if current.time() < floor:
                continue
        adjustment = candle.metadata.get("cem_settlement_price")
        if adjustment not in (None, ""):
            try:
                adjustment = Decimal(str(adjustment))
            except InvalidOperation:
                raise ValueError("A3_ADJUSTMENT_INVALID") from None
            if not adjustment.is_finite():
                raise ValueError("A3_ADJUSTMENT_INVALID")
        value = (candle.open, candle.high, candle.low, candle.close, candle.volume, candle.volume_kind, adjustment)
        if values.setdefault(candle.date, value) != value:
            raise ValueError("A3_CONFLICTING_SESSION_CLOSE")
        old = selected.get(candle.date)
        def order(item):
            return (item.provider_at or "", json.dumps(item.metadata, sort_keys=True))
        if old is None or order(candle) < order(old):
            selected[candle.date] = candle
    return [selected[k] for k in sorted(selected)]


def run(store,*,client=None,history_store=None,now=None,mode='DAILY_INCREMENTAL',batch_limit=40,
        throttle_seconds=0.0,reference_only=False,target_keys=None):
    assert_cem_invariants();assert_cem_normalizer_invariants();assert_source_invariants()
    mode=str(mode).upper()
    if mode not in {'BOOTSTRAP','DAILY_INCREMENTAL','RECONCILE','WEEKEND_DEEP'}:
        raise ValueError('A3_HISTORY_MODE_INVALID')
    current=now or datetime.now(TZ)
    if current.tzinfo is None: current=current.replace(tzinfo=TZ)
    current = current.astimezone(TZ)
    with store.connect() as c:
        runtime=c.execute('SELECT session_state,real_orders_sent FROM observer_state WHERE id=1').fetchone()
        if not runtime or str(runtime[0])!='MARKET_CLOSED' or int(runtime[1] or 0)!=0:
            return {'ran':False,'reason':'RUNTIME_NOT_CLOSED_OR_SAFE','execution_allowed':False,'mode':mode}
    available = load_targets(store, reference_only=reference_only)
    limit = max(1, int(batch_limit))
    if target_keys is not None:
        requested = tuple(tuple(key) for key in target_keys)
        if (not reference_only or not 1 <= len(requested) <= limit
                or len(set(requested)) != len(requested)
                or not set(requested) <= set(available)):
            raise ValueError("A3_HISTORY_REFERENCE_TARGET_SCOPE_UNVERIFIED")
        targets = requested
    else:
        targets = available[:limit]
    init_state(store)
    if not targets:
        return {'ran':False,'reason':'NO_EXACT_A3_TARGETS','execution_allowed':False,
                'mode':mode,'selected':0,'provider_requests':0}
    # Daily and weekend jobs have a durable per-identity high-water mark.
    # Check it before asking A3 for the entire symbol catalog. RECONCILE is
    # deliberately exempt: its purpose is to discover source corrections to
    # already completed days, which a local cursor alone cannot rule out.
    ledger_source = 'A3_CEM_REFERENCE' if reference_only else 'A3_CEM_CLOSING'
    states={target:_state(store,target,ledger_source) for target in targets}
    if mode!='RECONCILE' and not any(
            _range_for(mode,current,states[target])[0] <= current.date()
            for target in targets):
        return {'ran':False,'reason':'NO_NEW_A3_SESSION_GAP','execution_allowed':False,
                'mode':mode,'selected':len(targets),'provider_requests':0}
    # Validate the local sink before any provider request. A legacy schema
    # must not consume A3 calls and then fail before committing a checkpoint.
    hstore=history_store or default_history_store()
    if reference_only:
        if not hstore.source_reported_only:
            hstore = hstore.for_source_reported_history()
        with hstore.connect() as connection:
            require_current_history(connection)
    else:
        init_history_schema(hstore)
    cem=client or A3CEMPublicReadOnlyClient()
    catalog=normalize_symbols(cem.symbols())
    by_identity={(x.symbol,x.family):x for x in catalog if x.family in FAMILIES}
    stats={'selected':len(targets),'matched':0,'unmatched':0,'failed':0,'empty':0,'complete':0,
           'provider_requests':1,
           'versions_appended':0,'canonical_updates':0,'protected_by_precedence':0,
           'deterministic_mapped':0}
    per_target=[]
    for target in targets:
        symbol,family,market,currency,settlement=target
        meta,source_symbol,alignment_status=_resolve_source_identity(
            symbol,family,by_identity,reference_only=reference_only,
        )
        if meta is None or source_symbol is None:
            stats['unmatched']+=1
            _record(store,target,ledger_source,status='ALIGNMENT_UNVERIFIED',day=None,rows=0,error='CEM_SYMBOL_FAMILY_NOT_EXACT')
            per_target.append({'target':target,'status':'ALIGNMENT_UNVERIFIED'});continue
        if alignment_status=='EXACT_DETERMINISTIC':
            stats['deterministic_mapped']+=1
        state=states[target];start,end=_range_for(mode,current,state)
        if start>end:
            per_target.append({'target':target,'status':'NOT_DUE'});continue
        try:
            stats['provider_requests']+=1
            lower, upper = (closing_session_bounds(start, end) if reference_only
                            else (start.isoformat(), end.isoformat()))
            payload=cem.closing_prices(symbol=source_symbol,date_from=lower,date_to=upper,page=1,page_size=500)
            observed_at = (current if now is not None else datetime.now(TZ)).isoformat()
            raw=_payload_rows(payload);candles=[]
            for row in raw:
                if str(row.get('symbol') or '').upper().strip()!=source_symbol: continue
                try:
                    candle=closing_to_candle(row,instrument_type=family,market=market,
                        currency=currency,settlement_identity=settlement,observed_at=observed_at)
                    metadata=dict(candle.metadata or {})
                    metadata.update({'a3_source_symbol':source_symbol,
                                     'porota_canonical_symbol':symbol,
                                     'identity_alignment':alignment_status})
                    if reference_only:
                        metadata.pop('currency')
                        metadata.update(
                            readiness_implication='NONE', requested_identity=list(target),
                            cem_catalog_currency=meta.currency,
                            provider_row_sha256=sha256(json.dumps(
                                row, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest(),
                        )
                        candle=replace(candle, market='A3', settlement='UNKNOWN', currency='UNKNOWN',
                                       price_basis=SOURCE_REPORTED,
                                       adjustment_basis=source_reported_adjustment(candle.source))
                    candle=replace(candle,symbol=symbol,metadata=metadata)
                    if candle.symbol!=symbol or candle.instrument_type!=family: continue
                    candle.validate()
                    # The provider may return rows outside the requested
                    # interval.  Never persist expired or future sessions.
                    if not start.isoformat()<=candle.date<=end.isoformat(): continue
                    candles.append(candle)
                except (TypeError,ValueError): continue
            candles = _distinct_closes(candles, current)
            if not candles:
                empties=_record(store,target,ledger_source,status='EMPTY_OBSERVED',day=(state or {}).get('last_complete_day'),rows=0,empty=True)
                status='EMPTY_CONFIRMED' if empties>=2 else 'EMPTY_OBSERVED'
                if status=='EMPTY_CONFIRMED':
                    _record(store,target,ledger_source,status=status,day=(state or {}).get('last_complete_day'),rows=0,empty=True)
                stats['empty']+=1;per_target.append({'target':target,'status':status,'range':[start.isoformat(),end.isoformat()],
                                                     'source_symbol':source_symbol,'alignment':alignment_status})
            else:
                result=append_many(hstore,candles,
                                   fill_missing_reference=reference_only and mode != 'RECONCILE')
                last=max(c.date for c in candles)
                _record(store,target,ledger_source,status='COMPLETE',day=last,rows=len(candles),success=True)
                stats['matched']+=1;stats['complete']+=1
                for key in ('versions_appended','canonical_updates','protected_by_precedence'):
                    stats[key]+=int(result.get(key) or 0)
                per_target.append({'target':target,'status':'COMPLETE','rows':len(candles),'last':last,
                                   'range':[start.isoformat(),end.isoformat()],
                                   'source_symbol':source_symbol,'alignment':alignment_status})
        except Exception as exc:
            stats['failed']+=1
            _record(store,target,ledger_source,status='FAILED',day=(state or {}).get('last_complete_day'),rows=0,error=f'{type(exc).__name__}:{exc}')
            per_target.append({'target':target,'status':'FAILED','error':type(exc).__name__})
        if throttle_seconds: time.sleep(max(0,float(throttle_seconds)))
    state=('BLOCKED_NO_ALIGNED_TARGETS' if stats['unmatched']==len(targets)
           else 'PARTIAL' if stats['failed'] or stats['unmatched'] or stats['empty']
           else 'COMPLETE')
    return {'ran':True,'state':state,'source':'A3_CEM_CLOSING','execution_allowed':False,'hot_path':False,
            'mode':mode,**stats,'targets':per_target}
