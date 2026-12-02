"""Bounded read-only follow-up for RC6 #236. Aggregate market evidence only."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

UTC = timezone.utc
SERIES_COLS = ("symbol","instrument_type","market","currency","settlement","price_basis","adjustment_basis")
REQUESTED = ("GGAL","SUPV","CEPU","PAMP","BMA","YPFD")
OTHERS = ("ALUA","BBAR","TXAR","TECO2","TGSU2","LOMA","COME","EDN","AAPL","SPY","GD30","AL30")
TRADES = (
    ("SUPV","2026-12-02T13:45:10.868906+00:00","2026-12-02T14:36:38.905739+00:00"),
    ("CEPU","2026-12-02T14:09:02.442092+00:00","2026-12-02T14:42:42.503546+00:00"),
)
FAMILY_STATES = set("""REST_BOOK_REFERENCE_ONLY REST_CHAIN_REFERENCE_ONLY REST_ANALYTICS_UNVERIFIED
REST_CATALOGUE_UNVERIFIED LIVE_FRESH LIVE SOURCE_UNAVAILABLE EMPTY_UNEXPECTED
LKG_FRESH_SOURCE_UNAVAILABLE LKG_STALE_SOURCE_UNAVAILABLE SOURCE_UNAVAILABLE_NO_LKG
CACHE_FRESH CACHE_STALE PREVIOUS_TRANSPORT_REFERENCE INSUFFICIENT_DATA""".split())

def _at(value):
    try:
        result=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return result.astimezone(UTC) if result.tzinfo else None
    except (ValueError,TypeError,OverflowError):
        return None

def _clock(value):
    z=_at(value)
    return z.isoformat() if z else None

def _dec(value):
    try:
        x=Decimal(str(value))
        return x if x.is_finite() else None
    except (InvalidOperation,ValueError,TypeError):
        return None

def _query(db,sql,args=(),seconds=.7):
    deadline=time.monotonic()+seconds
    db.set_progress_handler(lambda:int(time.monotonic()>=deadline),200)
    try:
        cur=db.execute(sql,args)
        cols=[c[0] for c in cur.description]
        return [dict(zip(cols,row)) for row in cur]
    finally:
        db.set_progress_handler(None,0)

def _safe_error(e):
    name=getattr(e,"sqlite_errorname",None)
    return name if isinstance(name,str) and name.startswith("SQLITE_") else type(e).__name__

def _require_read_only(db):
    if db.execute("PRAGMA query_only").fetchone()[0]!=1:
        raise ValueError("READ_ONLY_CONNECTION_REQUIRED")

def _series_row(row,scope):
    if not row or not re.fullmatch(r"[A-Z][A-Z0-9.\-/]{0,23}",str(row["symbol"] or "")):
        return None
    # All are fields in the historical market series key. No portfolio lookups.
    if not all(isinstance(row[k],str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .:/_+()%=-]{0,95}",row[k])
               for k in SERIES_COLS):
        return None
    return {**{k:row[k] for k in SERIES_COLS},"identity":[row[k] for k in SERIES_COLS[:5]],
            "selection_scope":scope,"explicit_unknown":[k for k in SERIES_COLS if row[k].upper().startswith("UNKNOWN")]}

def series(db):
    """Get the first actual seven-part history key per symbol, via its index."""
    _require_read_only(db)
    table="history_canonical_v2"
    names=",".join(SERIES_COLS)
    index=None
    for row in _query(db,"PRAGMA index_list(history_canonical_v2)"):
        name=row["name"]
        if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9_]+",name):
            continue
        cols=_query(db,"PRAGMA index_info("+name+")")
        if cols and cols[0]["name"]=="symbol":
            index=name
            if row.get("origin")=="pk":break
    if not index:
        return {"public_series":None,"public_series_rows":[],"reason":"NO_SYMBOL_LEADING_HISTORY_INDEX"}
    indexed=table+' INDEXED BY "'+index+'"'
    # Reject unknown contracts in SQL before LIMIT. The first stored row of a ticker
    # can have a legacy identity even when another variant has all seven fields.
    placeholders = ("''", "'N/A'", "'N/D'", "'NONE'", "'NULL'", "'UNVERIFIED'", "'NO_VERIFICADO'", "'UNSPECIFIED'")
    valid = " AND ".join("(length(trim(" + field + ")) > 0 AND upper(trim(" + field + ")) NOT IN (" +
                         ",".join(placeholders) + ") AND upper(trim(" + field + ")) NOT LIKE 'UNKNOWN%')"
                         for field in SERIES_COLS)
    select = "SELECT " + names + " FROM " + indexed
    eligible, errors = [], {}
    rejected_example = None
    for symbol in REQUESTED:
        rows = _query(db, select + " WHERE symbol=? LIMIT 1", (symbol,))
        if rows and not rejected_example:
            first = _series_row(rows[0], 'OPERATOR_SCREENSHOTS')
            if first and first['explicit_unknown']:
                rejected_example = first
        try:
            rows = _query(db, select + " WHERE symbol=? AND " + valid + " LIMIT 1", (symbol,), seconds=0.65)
        except sqlite3.Error as exc:
            errors[symbol] = _safe_error(exc)
            continue
        if rows:
            row = _series_row(rows[0], 'OPERATOR_SCREENSHOTS')
            if row and not row['explicit_unknown']:
                eligible.append(row)
    full_search = 'NOT_NEEDED'
    if not eligible:
        # One covering-index read with a ceiling. An exception is distinguished from
        # reaching the end of the index with no contractual series.
        try:
            rows = _query(db, select + " WHERE " + valid + " LIMIT 8", seconds=2.5)
            full_search = 'EXHAUSTED_NO_MATCH' if not rows else 'MATCH_FOUND'
            for record in rows:
                row = _series_row(record, 'QUALIFIED_PUBLIC_HISTORY_SERIES')
                if row and not row['explicit_unknown']:
                    eligible = [row]
                    break
        except sqlite3.Error as exc:
            full_search = _safe_error(exc)
    return {"public_series_rows": eligible, "public_series": eligible[0] if eligible else None,
            "requested_symbols": list(REQUESTED), "symbol_index_verified": True,
            "full_index_outcome": full_search, "errors": errors, "negative_example": rejected_example,
            "reason": None if eligible else "NO_QUALIFIED_HISTORY_KEY_IN_INSPECTED_SCOPE"}


def _trade(db,symbol,open_string,close_string,fresh_seconds):
    from fc_mfe_mae_provenance_rc6 import Identity, TradeWindow, PriceObservation, measure
    opening,closing=_at(open_string),_at(close_string)
    out={"symbol":symbol,"open":open_string,"close":close_string,"status":"NO_MEDIDO",
         "conclusion_scope":"PERSISTED_EXECUTABLE_TOP_OF_BOOK_SAMPLES",
         "continuous_market_extrema_certified":False,"full_position_size_executable_certified":False}
    rows=_query(db,"""SELECT paper_id,symbol,asset_class,market,settlement,currency,source,status,quantity,entry_price,
                   opened_at,closed_at FROM paper_positions
                   WHERE symbol=? AND status='CLOSED' AND rowid>coalesce((SELECT max(rowid) FROM paper_positions),0)-2048
                     AND julianday(opened_at)>=julianday(?) AND julianday(opened_at)<=julianday(?)
                   LIMIT 8""",(symbol,(opening-timedelta(seconds=1)).isoformat(),(opening+timedelta(seconds=1)).isoformat()))
    matches=[r for r in rows if _at(r["opened_at"])==opening and _at(r["closed_at"])==closing]
    if len(matches)!=1:
        return {**out,"reason":"EXACT_POSITION_UNAVAILABLE_OR_AMBIGUOUS","matched":len(matches)}
    p=matches[0]
    identity=Identity(p["symbol"],p["asset_class"],p["market"],p["settlement"],p["currency"])
    identity.validate()
    # Use the factual buy ledger to establish the LONG side, cost basis and entry clock.
    buys=_query(db,"""SELECT source,side,filled_at,price,quantity FROM paper_fills WHERE paper_id=?
                      AND side='BUY_SIMULATED' LIMIT 2""",(p["paper_id"],))
    entry_ok=(len(buys)==1 and buys[0]["source"]==p["source"]=="PRODUCTION_PAPER"
              and _at(buys[0]["filled_at"])==opening and _dec(p["entry_price"]) is not None
              and _dec(p["quantity"]) is not None and _dec(p["entry_price"])>0 and _dec(p["quantity"])>0
              and _dec(buys[0]["price"])==_dec(p["entry_price"]) and _dec(buys[0]["quantity"])==_dec(p["quantity"]))
    out["entry"]={"original_buy_rows":len(buys),"clock_price_and_size_match":entry_ok}
    if not entry_ok:
        return {**out,"reason":"ORIGINAL_PAPER_ENTRY_NOT_RECONCILED"}
    out["entry"]["side"]="LONG"
    # A sell's fill time is not a substitute for the order book's observation clock.
    fills=_query(db,"""SELECT f.filled_at,b.book_at,b.book_json FROM paper_fills f
                  LEFT JOIN paper_book_consumption b ON b.fill_id=f.id
                  WHERE f.paper_id=? AND f.side='SELL_SIMULATED' ORDER BY f.id DESC LIMIT 17""",(p["paper_id"],))
    out["exit_fill"]={"rows_seen_up_to_17":len(fills),"final_clock_matches":
                      bool(fills and _at(fills[0]["filled_at"])==closing)}
    if not out["exit_fill"]["final_clock_matches"]:
        return {**out,"reason":"FINAL_SELL_NOT_RECONCILED"}
    # The expression index is the one used by the release for SHADOW observation windows.
    # Overlap only the external edges by two milliseconds; SQLite julianday rounds internally.
    sql="""SELECT id,symbol,asset_class,market,settlement,currency,source,metadata_source,
                  observed_at,book_at,bid,ask,bid_size,ask_size FROM market_snapshots
           INDEXED BY idx_shadow_snapshot_observed_jd
           WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?)
             AND symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
           ORDER BY julianday(observed_at),id LIMIT 2049"""
    total=0; chunks=0; failures=[];bad=Counter();groups=defaultdict(list);seen_sources=Counter()
    left=opening-timedelta(milliseconds=2); stop=closing+timedelta(milliseconds=2)
    deadline=time.monotonic()+12
    while left<stop:
        right=min(stop,left+timedelta(minutes=4))
        if time.monotonic()>=deadline:
            failures.append({"from":left.isoformat(),"to":stop.isoformat(),"reason":"TOTAL_QUERY_TIME_BUDGET"})
            break
        try:
            part=_query(db,sql,(left.isoformat(),right.isoformat(),symbol,p["asset_class"],
                                p["settlement"],p["currency"],p["market"]),seconds=min(.9,deadline-time.monotonic()))
        except sqlite3.Error as e:
            failures.append({"from":left.isoformat(),"to":right.isoformat(),"reason":_safe_error(e)})
            left=right
            continue
        chunks+=1
        if len(part)>2048:
            failures.append({"from":left.isoformat(),"to":right.isoformat(),"reason":"WINDOW_ROW_BUDGET"})
            part=part[:2048]
        for r in part:
            observed=_at(r["observed_at"])
            if not observed or observed<opening or observed>closing:continue
            total+=1
            i=Identity(r["symbol"],r["asset_class"],r["market"],r["settlement"],r["currency"])
            if i.normalized()!=identity.normalized():
                bad["IDENTITY_MISMATCH"]+=1;continue
            if r["source"]!="PRODUCTION_PAPER" or r["metadata_source"]!="IOL_REST":
                bad["BOOK_SOURCE_UNVERIFIED"]+=1;continue
            seen_sources["IOL_REST"]+=1
            book=_at(r["book_at"])
            if not book or not opening<=book<=observed:
                bad["BOOK_CLOCK_MISSING_FUTURE_OR_BEFORE_ENTRY"]+=1;continue
            if (observed-book).total_seconds()>fresh_seconds:
                bad["BOOK_STALE_AT_RECEIPT"]+=1;continue
            values=tuple(_dec(r[k]) for k in ("bid","ask","bid_size","ask_size"))
            if any(v is None for v in values):
                bad["NON_NUMERIC_TOP_OF_BOOK"]+=1;continue
            # Record every identifiable book version before eligibility tests. Contradictory
            # quotes/depth at one source clock invalidate all its versions, even an earlier positive one.
            groups[book].append((observed,values))
        left=right
    obs=[];dedup=0;conflict_rows=0;conflict_events=0; event_clocks=[];receipt_clocks=[]
    books={}  # Local witness matching only; prices never leave this process.
    for event,retrievals in groups.items():
        values={r[1] for r in retrievals}
        if len(values)!=1:
            conflict_rows+=len(retrievals);conflict_events+=1;continue
        quote=next(iter(values));bid,ask,depth,offer_depth=quote
        if bid<=0 or ask<bid or depth<=0 or offer_depth<0:
            bad["NO_EXECUTABLE_BID_OR_CROSSED_BOOK"]+=len(retrievals);continue
        at=min(x[0] for x in retrievals)
        dedup+=len(retrievals)-1
        obs.append(PriceObservation(identity,at.isoformat(),bid,"BID","IOL_REST",event.isoformat()))
        event_clocks.append(event);receipt_clocks.append(at);books[event]=quote
    trade=TradeWindow(symbol,identity,"LONG",p["entry_price"],p["opened_at"],p["closed_at"])
    measured=measure(trade,obs)
    def span(times):
        if not times:return None
        ordered=sorted(set(times))
        return {"first":ordered[0].isoformat(),"last":ordered[-1].isoformat(),
                "from_open_seconds":(ordered[0]-opening).total_seconds(),"until_close_seconds":(closing-ordered[-1]).total_seconds(),
                "max_interior_gap_seconds":max(((b-a).total_seconds() for a,b in zip(ordered,ordered[1:])),default=None)}
    verified_fill_books=0
    for f in fills:
        try:
            event=_at(f["book_at"]); vals=json.loads(f["book_json"])
            fingerprint=tuple(_dec(vals[k]) for k in ("bid","ask","bid_size","ask_size"))
            verified_fill_books+=int(event in books and books[event]==fingerprint)
        except (KeyError,TypeError,ValueError):pass
    out.update(status=measured.get("status"),reason=measured.get("reason") or "OBSERVED_EXECUTABLE_BIDS_ONLY",
               holding_seconds=(closing-opening).total_seconds(),complete_db_window=not failures,
               interval_query_failures=failures,completed_chunks=chunks,
               persisted_rows_in_window=total if not failures else None,rows_scanned_in_window=total,
               snapshot_rows_with_source=dict(seen_sources),rejected_rows=dict(bad),conflicting_source_clocks=conflict_events,
               conflicting_rows=conflict_rows,identical_recaptures=dedup,native_observations_used=measured["observations_used"],
               native_observations_rejected=measured["observations_rejected"],captured_price_side="BID",
               native_relative_mfe_measured=measured.get("mfe_exec_return") is not None,
               native_relative_mae_measured=measured.get("mae_exec_return") is not None,
               mfe_observed_at=measured.get("mfe_at"),mae_observed_at=measured.get("mae_at"),
               source_time_span=span(event_clocks),receive_time_span=span(receipt_clocks),
               bracketed_at_both_fill_instants=bool(receipt_clocks and min(receipt_clocks)==opening and max(receipt_clocks)==closing),
               independent_continuous_tape_available=False,
               clock_and_four_book_terms_matching_sell_fill=verified_fill_books,
               bound_orderbook_source="IOL_REST with provider book clock and reception clock")
    return out

def excursions(db,*,book_fresh_seconds=None):
    _require_read_only(db)
    available=book_fresh_seconds is not None
    value=int(book_fresh_seconds if available else 120)
    if value<=0 or value>86400:
        raise ValueError("BOUND_BOOK_AGE_INVALID")
    summary={}
    for symbol,op,cl in TRADES:
        try:
            summary[symbol]=_trade(db,symbol,op,cl,value)
        except (ValueError,sqlite3.Error,TypeError,KeyError,ArithmeticError) as e:
            summary[symbol]={"scope":"PERSISTED_BOOKS","status":"NO_MEDIDO","reason":_safe_error(e)}
    return {"algorithm":"fc_mfe_mae_provenance_rc6.measure","book_fresh_seconds":value,
            "freshness_source":"OBSERVER_CONFIG" if available else "RELEASE_DEFAULT","positions":summary}

def _cachefile(path):
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        return None,{"state":"UNSAFE_ALIAS"}
    try:
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW),"rb") as f:
            meta=os.fstat(f.fileno())
            # The dashboard reads the entire file. Match its actual size from fstat,
            # with an independent resource ceiling for this bounded evidence capture.
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1 or meta.st_size>32*1024**2:
                return None,{"state":"INVALID_TYPE_OR_SIZE_BUDGET","size_bytes":meta.st_size}
            raw=f.read(meta.st_size+1)
            if len(raw)!=meta.st_size:return None,{"state":"FILE_CHANGED_DURING_READ"}
            try:
                obj=json.loads(raw)
            except ValueError:return None,{"state":"INVALID_JSON"}
            if not isinstance(obj,dict):return None,{"state":"INVALID_SCHEMA"}
        return obj,{"state":"COMPLETE","size_bytes":len(raw),"mtime_utc":datetime.fromtimestamp(meta.st_mtime,UTC).isoformat()}
    except OSError as e:
        return None,{"state":"FILE_UNAVAILABLE","exception":type(e).__name__}

def cache_details(data_root):
    from er_dashboard_truth_projection_rc6 import iol_truth
    directory=Path(data_root)/"market"
    quote,qmeta=_cachefile(directory/"iol_shadow_latest.json")
    family,fmeta=_cachefile(directory/"iol_family_reference_latest.json")
    projected=iol_truth(quote_payload=quote or {},family_payload=family or {})
    qa=projected["quotes"]
    out={"quotes":{"file":qmeta,"as_of":_clock(qa.get("as_of")),"rows":qa["total"] if quote is not None else None,
                   "states":qa["states"] if quote is not None else None},
         "families":{"file":fmeta,"as_of":_clock(projected["families"].get("as_of")),
                     "last_known_good_at":_clock(projected["families"].get("last_known_good_at"))}}
    legs={}
    for currency in ("ARS","USD"):
        key="caucion:"+currency
        sec=projected["families"]["sections"].get(key,{})
        rows=((family or {}).get("cauciones") or {}).get(currency)
        clean=[r for r in rows if isinstance(r,dict)] if isinstance(rows,list) else []
        def rate(r):
            tna=_dec(r.get("tna")); depth=_dec(r.get("available_amount"))
            return str(r.get("currency") or "").upper()==currency and tna is not None and tna>0 and depth is not None and depth>0
        raw=sec.get("raw_source_state")
        legs[currency]={"section_present":bool(sec),"raw_state":raw if raw in FAMILY_STATES else "OTHER" if raw else None,
                        "projected_state":sec.get("state"),"section_observed_at":_clock(sec.get("as_of")),
                        "persisted_rate_rows":len(clean) if isinstance(rows,list) else None,
                        "positive_rate_and_depth":sum(rate(r) for r in clean) if isinstance(rows,list) else None,
                        "reference_only_rows":sum(r.get("reference_only") is True for r in clean) if isinstance(rows,list) else None,
                        "provider_book_time_rows":sum(bool(_at(r.get("book_at") or r.get("provider_at"))) for r in clean) if isinstance(rows,list) else None}
    out["caucion"]=legs
    return out
