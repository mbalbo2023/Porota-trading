"""One-shot RC6 #236 read-only evidence for the operator's 2026-12-02 captures."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time

SOURCE = '5c0ef5e51f020bf48173656492a5c26c78e3a087'
TREE = 'c594069b40f836966ffaf819abf7548d37cd4874'
PRODUCT = 'c35734077f885e2bb6e020f7a18f454663b410f0'
IMAGE = 'sha256:2e4265e2570798dbbc1549c7eba9094647ae39e6463453359aca717330a7387b'
ATTEMPT = '46880104032-1'
UTC = timezone.utc
ART = timezone(timedelta(hours=-3))
HOLD_TIMES = {
    "BMA": ("12:13:14", "12:21:14", "12:20:02", "12:22:30"),
    "PAMP": ("12:13:09", "12:20:00", "12:22:27", "12:21:10"),
    "YPFD": ("12:12:06", "12:20:15", "12:21:07"),
}
CODES = set("""
EXIT_READER_UNAVAILABLE EXIT_READER_STALE EXIT_READER_INVALID_CLOCK EXIT_SUPERVISOR_UNAVAILABLE
BASELINE_SCORE_THRESHOLD SIGNAL_EVENT_SPAN_INSUFFICIENT SCANNER_CAPACITY STOP_PAPER
TAKE_PROFIT_PAPER OPEN FILLED CLOSED EXIT_FILLED EXECUTED CLOSED_PAPER EXIT_PENDING_NO_LIQUIDITY
BUY_SIMULATED SELL_SIMULATED BUY HOLD SELL READY RUNNING DEGRADED OBSERVING_IOL
IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE MARKET_OPEN MARKET_CLOSED OBSERVE_ONLY OPEN CLOSED
SHADOW_OBSERVING SHADOW_IDLE_MARKET_CLOSED COMMITTED_COHERENT_SHADOW HISTORICAL_COHERENT_SHADOW
NO_VERIFICADO NO_VERIFICADO_AWAITING_RECONCILIATION COMMITTED_GENERATION_NOT_PUBLISHED
COMMITTED_GENERATION_REJECTED LAST_GENERATION_HISTORICAL_NOT_LIVE HISTORICAL_EVIDENCE_NOT_LIVE
LIVE_SELECTION IOL_LIVE_SELECTION_UNAVAILABLE UNAVAILABLE SOURCE_UNAVAILABLE CACHE_FRESH CACHE_STALE
PARTIAL EMPTY_UNEXPECTED LIVE NONE SHADOW SIMULATION MARKET_IDLE NOT_EVALUATED NOT_CANDIDATE
BLOCKED BLOCKED_BY_POLICY CURRENT STALE HISTORICAL VERIFIED_HISTORICAL VERIFIED_CURRENT
DAILY_COMPACT FULLY_VERIFIED LIMITED_PROJECTION DAILY_READ_ONLY DEEP_READ_ONLY GREEN YELLOW
GRAY RED PENDING GRIS ROJO VERDE AMARILLO DAILY WEEKLY MONTHLY DIARIO SEMANAL MENSUAL TRIMESTRAL ANUAL IA_SEMANAL
REST_CHAIN_REFERENCE_ONLY REST_BOOK_REFERENCE_ONLY REST_ANALYTICS_UNVERIFIED REST_CATALOGUE_UNVERIFIED LIVE_FRESH ARS BYMA ACCIONES A-24HS WARM HOT COLD READY
""".split())
POSITION_TIMES = (("SUPV","10:45:10","11:36:38"),("CEPU","11:09:02","11:42:42"),
                  ("GGAL","11:49:07",None),("SUPV","11:53:45",None))

def stamp(x):
    try:
        t = datetime.fromisoformat(str(x).replace("Z","+00:00"))
        return t.astimezone(UTC).isoformat() if t.tzinfo else None
    except (ValueError,OverflowError):
        return None

def cut(at):
    return datetime.fromisoformat("2026-12-02T"+at).replace(tzinfo=ART)

def enum(x):
    return None if x is None or x == "" else str(x) if str(x) in CODES else "OTHER"

def data_obj(raw):
    try:
        obj=json.loads(raw) if isinstance(raw,(str,bytes)) else raw
        return obj if isinstance(obj,dict) else {}
    except (ValueError,TypeError):
        return {}

def bounded_db(path):
    if any(p.is_symlink() for p in (path,*path.parents)) or not path.is_file():
        raise ValueError("DATA_FILE_UNAVAILABLE")
    for suffix in ("","-wal","-shm","-journal"):
        member = Path(str(path)+suffix)
        if member.is_symlink() or (member.exists() and (not member.is_file() or member.stat().st_nlink!=1)):
            raise ValueError("DATA_FILE_ALIAS")
    db = sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    return db

def query(db, sql, args=(), seconds=.24):
    deadline=time.monotonic()+seconds
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),200)
    try:
        return [dict(r) for r in db.execute(sql,args)]
    finally:
        db.set_progress_handler(None,0)

def reason(e):
    if isinstance(e,sqlite3.Error):
        name=getattr(e,"sqlite_errorname","")
        return name if re.fullmatch(r"SQLITE_[A-Z_]+",name) else "SQLITE_ERROR"
    if str(e) in {"DATA_FILE_UNAVAILABLE","DATA_FILE_ALIAS","FILE_SIZE_LIMIT","PUBLICATION_SHAPE","UNBOUND_DATA_MOUNT"}:
        return str(e)
    return type(e).__name__

def measure(func, *args):
    try:
        return func(*args)
    except Exception as e:
        return {"state":"BLOQUEADO","reason":reason(e)}

def file_json(path,limit=1024*1024):
    if any(p.is_symlink() for p in (path,*path.parents)) or not path.is_file():
        raise ValueError("DATA_FILE_UNAVAILABLE")
    with path.open("rb") as h:
        meta=os.fstat(h.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1 or meta.st_size>limit:
            raise ValueError("FILE_SIZE_LIMIT")
        value=h.read(limit+1)
    if len(value)>limit:
        raise ValueError("FILE_SIZE_LIMIT")
    obj=json.loads(value)
    if not isinstance(obj,dict):
        raise ValueError("PUBLICATION_SHAPE")
    return obj

def why(raw, features):
    text=(str(raw or "")+" "+str(features.get("reason_code") or "")).upper()
    for s in ("EXIT_READER_UNAVAILABLE","EXIT_READER_STALE","SIGNAL_EVENT_SPAN_INSUFFICIENT",
              "BASELINE_SCORE_THRESHOLD","SCANNER_CAPACITY","STOP_PAPER"):
        if s in text:
            return s
    if "DEBAJO DEL UMBRAL" in text:
        return "BASELINE_SCORE_THRESHOLD"
    return "OTHER" if text.strip() else None

def positive(x):
    try:
        d=Decimal(str(x))
        return d.is_finite() and d>0
    except (ValueError,InvalidOperation):
        return False

def stop_crossed(bid,stop):
    return Decimal(str(bid))<=Decimal(str(stop)) if positive(bid) and positive(stop) else None

def decisions(db):
    sql="""SELECT d.decided_at,d.action,d.reason,
      CASE WHEN length(CAST(d.features_json AS blob))<=65536 THEN d.features_json END AS feature,
      p.captured_at, CASE WHEN length(CAST(p.payload_json AS blob))<=131072 THEN p.payload_json END AS payload,
      g.id AS gate_id,CASE WHEN length(CAST(g.detail_json AS blob))<=65536 THEN g.detail_json END AS gate_detail
      FROM decision_evidence_snapshots AS p INDEXED BY idx_decision_evidence_captured
      CROSS JOIN paper_decisions AS d ON d.decision_key=p.decision_key
      LEFT JOIN trade_gate_evaluations AS g ON g.decision_key=d.decision_key
      WHERE p.captured_at>=? AND p.captured_at<? AND d.symbol=? AND d.action='HOLD' LIMIT 17"""
    out=[]
    for symbol,ss in HOLD_TIMES.items():
        for raw in ss:
            at=cut(raw)
            candidates=[]
            for tz in (ART,UTC):
                lo=at.astimezone(tz).replace(tzinfo=None).isoformat()
                hi=(at+timedelta(seconds=1)).astimezone(tz).replace(tzinfo=None).isoformat()
                candidates.extend(query(db,sql,(lo,hi,symbol)))
            def exact(row):
                when=stamp(row["decided_at"])
                return bool(when and datetime.fromisoformat(when).replace(microsecond=0)==at)
            selected=[r for r in candidates if exact(r)]
            origin="PIT_CAPTURE_INDEX"
            if not selected:
                origin="RECENT_16384_DECISION_IDS"
                direct="""SELECT d.decided_at,d.action,d.reason,
                  CASE WHEN length(CAST(d.features_json AS blob))<=65536 THEN d.features_json END AS feature,
                  p.captured_at, CASE WHEN length(CAST(p.payload_json AS blob))<=131072 THEN p.payload_json END AS payload,
                  g.id AS gate_id,CASE WHEN length(CAST(g.detail_json AS blob))<=65536 THEN g.detail_json END AS gate_detail
                  FROM paper_decisions AS d LEFT JOIN decision_evidence_snapshots p ON p.decision_key=d.decision_key
                  LEFT JOIN trade_gate_evaluations AS g ON g.decision_key=d.decision_key
                  WHERE d.id>(SELECT max(id)-16384 FROM paper_decisions) AND d.symbol=? AND d.action='HOLD'
                  AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?) LIMIT 17"""
                extra=measure(query,db,direct,(symbol,(at-timedelta(seconds=1)).isoformat(),(at+timedelta(seconds=2)).isoformat()))
                if isinstance(extra,dict):
                    out.append({"symbol":symbol,"requested_utc":at.astimezone(UTC).isoformat(),"lookup":origin,**extra})
                    continue
                selected=[r for r in extra if exact(r)]
            matched=[]
            for row in selected:
                when=stamp(row["decided_at"]); captured=stamp(row["captured_at"])
                f=data_obj(row["feature"]); p=data_obj(row["payload"])
                quote=data_obj(p.get("quote_used")); gate=data_obj(row["gate_detail"])
                e=data_obj(gate.get("economics"))
                delta=(datetime.fromisoformat(captured)-datetime.fromisoformat(when)).total_seconds() if captured and when else None
                matched.append({"decided_at":when,"pit_at":captured,"capture_minus_decision_seconds":delta,
                                "reason":why(row["reason"],f),"factual_gate_row":row["gate_id"] is not None,
                                "economic_gate_in_row":bool(e),"economics_state":enum(e.get("state")),
                                "feature_currency":enum(f.get("currency")),"pit_currency":enum(quote.get("currency")),
                                "pit_five_fields":all(quote.get(k) for k in
                                    ("symbol","asset_class","market","currency","settlement")),
                                "pit_payload_read":row["payload"] is not None})
            out.append({"symbol":symbol,"requested_utc":at.astimezone(UTC).isoformat(),"lookup":origin,
                        "matched":len(matched),"rows":matched[:8],"truncated":len(matched)>8})
    return {"source":"indexed PIT + paper_decisions + trade_gate_evaluations","rows":out,
            "missing_means":"NO_MATCHING_PIT_AT_THIS_SECOND"}

def sale_evidence(db,pk,row):
    sells=query(db,"""SELECT f.side,f.filled_at,f.quantity,f.price,f.costs,b.book_at,
               CASE WHEN length(CAST(b.book_json AS blob))<=4096 THEN b.book_json END AS book
               FROM paper_fills f LEFT JOIN paper_book_consumption b ON b.fill_id=f.id
               WHERE f.paper_id=? AND f.side='SELL_SIMULATED' ORDER BY f.id ASC LIMIT 17""",(pk,))
    proof={"fills":[{"at":stamp(x["filled_at"]),"book_at":stamp(x["book_at"]),
                     "fill_book_bid_le_stop":stop_crossed(data_obj(x["book"]).get("bid"),row["stop_price"]),
                     "fill_price_le_stop":stop_crossed(x["price"],row["stop_price"])} for x in sells[:16]],
           "capped":len(sells)>16,"final_clock_matches":None,"quantity_matches":None,
           "exit_price_matches_sell_weighted":None,"exit_cost_matches_sell_sum":None,
           "trigger_book_same_as_fill_book":"UNPROVEN_WITHOUT_DECISION_LINK"}
    if not row["closed_at"] or not sells or len(sells)>16:
        return proof
    latest=sells[-1]
    proof["final_clock_matches"]=bool(stamp(row["closed_at"])) and stamp(latest["filled_at"])==stamp(row["closed_at"])
    try:
        qty=Decimal(row["quantity"])
        sold=sum(Decimal(x["quantity"]) for x in sells)
        proof["quantity_matches"]=sold==qty
        proof["exit_cost_matches_sell_sum"]=sum(Decimal(x["costs"]) for x in sells)==Decimal(row["exit_cost"])
        if sold==qty and qty>0:
            average=(Decimal(latest["quantity"])*Decimal(latest["price"])+sum(
                (Decimal(x["quantity"])*Decimal(x["price"]) for x in sells[:-1]),Decimal(0)))/qty
            proof["exit_price_matches_sell_weighted"]=average==Decimal(row["exit_price"])
    except (InvalidOperation,TypeError,ValueError):
        pass
    return proof

def daily_closes(db,floor):
    at=cut("13:05:00"); next_minute=at+timedelta(minutes=1); start=cut("00:00:00")
    sql="""SELECT currency,closed_at,opened_at,close_reason,net_pnl
           FROM paper_positions WHERE rowid>? AND status='CLOSED'
           AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<julianday(?) LIMIT 2049"""
    rows=query(db,sql,(floor,start.isoformat(),next_minute.isoformat()))
    daily={}
    for label,cutoff in (("start_of_minute",at),("end_of_minute_exclusive",next_minute)):
        roll={}
        for r in rows:
            t=stamp(r["closed_at"])
            if not t:
                continue
            end=datetime.fromisoformat(t)
            if (label=="start_of_minute" and end>cutoff) or (label!="start_of_minute" and end>=cutoff):
                continue
            c=r.get("currency") if r.get("currency") in ("ARS","USD","USD_MEP","USD_CCL") else "UNKNOWN"
            g=roll.setdefault(c,{"closed":0,"winners":0,"known_net":0,"valid_both_clocks":0,"with_cause":0,"latest_close":None})
            g["closed"]+=1; g["with_cause"]+=int(bool(r.get("close_reason")))
            opened=stamp(r["opened_at"])
            g["valid_both_clocks"]+=int(bool(opened and datetime.fromisoformat(opened)<=end))
            try:
                d=Decimal(r["net_pnl"])
                if d.is_finite():
                    g["winners"]+=int(d>0);g["known_net"]+=1
            except (InvalidOperation,ValueError,TypeError):
                pass
            if g["latest_close"] is None or end>datetime.fromisoformat(g["latest_close"]):g["latest_close"]=t
        daily[label]=roll
    return {"from_utc":at.astimezone(UTC).isoformat(),"until_exclusive":next_minute.astimezone(UTC).isoformat(),
            "by_currency":daily}

def positions(db):
    bounds=query(db,"SELECT (SELECT min(rowid) FROM paper_positions) lo,(SELECT max(rowid) FROM paper_positions) hi",seconds=.35)[0]
    if bounds['hi'] is None:
        return {"ledger_empty":True,"rows":[],"pit_154908":0}
    floor=max(0,bounds['hi']-2048)
    pop_complete=bounds['lo']>floor
    pit=cut("12:49:08").astimezone(UTC).isoformat()
    # Reconstruct the closed/open lifetimes at the clock (no present-state substitution).
    census=query(db,"""SELECT COUNT(*) n FROM paper_positions WHERE rowid>?
            AND status IN ('OPEN','CLOSED') AND julianday(opened_at)<=julianday(?)
            AND (closed_at IS NULL OR julianday(closed_at)>julianday(?))""",(floor,pit,pit))[0]['n']
    found=[]
    for symbol,opened,closed in POSITION_TIMES:
        at=cut(opened)
        rows=query(db,"""SELECT paper_id,symbol,asset_class,market,currency,settlement,opened_at,closed_at,
                status,close_reason,stop_price,quantity,exit_price,exit_cost,max_adverse,max_favorable,
                CASE WHEN length(CAST(features_json AS blob))<=65536 THEN features_json END AS feature
                FROM paper_positions WHERE rowid>? AND symbol=? AND julianday(opened_at)>=julianday(?)
                AND julianday(opened_at)<julianday(?) LIMIT 8""",
                (floor,symbol,at.isoformat(),(at+timedelta(seconds=1)).isoformat()))
        if closed:
            expect=cut(closed)
            rows=[r for r in rows if stamp(r["closed_at"]) and
                  datetime.fromisoformat(stamp(r["closed_at"])).replace(microsecond=0)==expect]
        obs=[]
        for row in rows:
            pk=row["paper_id"]; features=data_obj(row["feature"])
            q={"opened_at":stamp(row["opened_at"]),"closed_at":stamp(row["closed_at"]),
               "exact_identity_complete":all(row.get(k) for k in ("symbol","asset_class","market","currency","settlement")),
               "state":enum(row['status']), "close_reason":why(row['close_reason'],{}),
               "trajectory_validated":data_obj(features.get("trajectory_provenance")).get("validated") is True,
               "trajectory_source_present":bool(data_obj(features.get("trajectory_provenance")).get("source")),
               "trajectory_clock":stamp(data_obj(features.get("trajectory_provenance")).get("as_of")),
               "measured_mfe_present":features.get("measured_mfe") is not None,
               "measured_mae_present":features.get("measured_mae") is not None,
               "ledger_extrema_present":row["max_adverse"] is not None and row["max_favorable"] is not None,
               "stored_position_terms":{key:features.get(key) is not None for key in
                    ("quantity_unit","eod_deadline","max_hold_deadline","exit_bid_depth","risk_contribution")}}
            q["sell_evidence"]=measure(sale_evidence,db,pk,row)
            intents=measure(query,db,"SELECT state,cause,supervised_at,due_at FROM paper_exit_intents WHERE paper_id=? LIMIT 1",(pk,))
            q["exit_intents"]=intents if isinstance(intents,dict) else [
                  {k:(stamp(v) if k.endswith("_at") else enum(v)) for k,v in r.items()} for r in intents]
            marks=measure(query,db,"SELECT book_at,marked_at FROM paper_position_marks WHERE paper_id=? LIMIT 1",(pk,))
            q["last_marks"]=marks if isinstance(marks,dict) else [{k:stamp(v) for k,v in r.items()} for r in marks]
            sales=measure(query,db,"SELECT COUNT(*) n FROM paper_spot_sales WHERE paper_id=?",(pk,))
            q["allocated_sales_including_final"]=sales if isinstance(sales,dict) else sales[0]["n"]
            if closed:
                # Bounded indexed scan of snapshots observed during the holding period, with exact five-key filter.
                snap=measure(query,db,"""SELECT COUNT(*) n, min(observed_at) first_sample, max(observed_at) last_sample,
                         sum(CASE WHEN cast(bid AS REAL)>0 AND cast(bid_size AS REAL)>0 THEN 1 ELSE 0 END) bid_positive
                         FROM (SELECT observed_at,bid,bid_size FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd
                         WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<=julianday(?)
                         AND symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=? LIMIT 257)""",
                         (row['opened_at'],row['closed_at'],symbol,row['asset_class'],row['market'],row['currency'],row['settlement']))
                q["snapshot_observations"]=snap if isinstance(snap,dict) else {**snap[0],"first_sample":stamp(snap[0]["first_sample"]),
                    "last_sample":stamp(snap[0]["last_sample"]),"truncated":snap[0]["n"]==257,
                    "trajectory_authorized_by_this_measurement":False}
            obs.append(q)
        found.append({"symbol":symbol,"requested_open_utc":at.astimezone(UTC).isoformat(),
                      "matched":len(rows),"rows":obs})
    return {"position_rowid_window":2048,"population_complete":pop_complete,"pit_time":pit,
            "open_or_later_closed_at_pit":census,"daily_close":measure(daily_closes,db,floor),"rows":found}

def report_file(raw,root,kind):
    if not isinstance(raw,str) or not raw:
        return {"state":"NO_REGISTRY_PATH"}
    stored=Path(raw)
    allowed=Path("/app/data/paper_v17/artifacts/observer_v17.db/reports")
    actual=root/"paper_v17/artifacts/observer_v17.db/reports"
    if stored.parent not in (allowed,Path(str(allowed).removeprefix("/app/")),actual):
        return {"state":"OUTSIDE_CANONICAL_REPORTS_DIRECTORY"}
    pattern=r"informe_[A-Za-z0-9_-]{1,150}\.pdf" if kind=="pdf" else r"lecciones_ia_[A-Za-z0-9_-]{1,150}\.json(?:\.gz)?"
    if not re.fullmatch(pattern,stored.name):
        return {"state":"UNEXPECTED_REGISTRY_NAME"}
    path=actual/stored.name
    if any(member.is_symlink() for member in (path,*path.parents)) or not path.is_file():
        return {"state":"FILE_UNAVAILABLE"}
    m=path.stat()
    if m.st_nlink!=1 or not stat.S_ISREG(m.st_mode):
        return {"state":"FILE_TYPE_UNVERIFIED"}
    return {"state":"FILE_PRESENT","nonempty":m.st_size>0,"modified_at":datetime.fromtimestamp(m.st_mtime,UTC).isoformat()}

def reports(db,root):
    cols="created_at,period_type,state,pdf_path,ai_path"
    recent=query(db,"SELECT "+cols+" FROM report_registry ORDER BY id DESC LIMIT 32")
    weekly_ai=query(db,"SELECT "+cols+" FROM report_registry WHERE period_type=? ORDER BY period_key DESC LIMIT 4",("IA_SEMANAL",))
    def clean(r):
        return {"at":stamp(r["created_at"]),"type":enum(str(r["period_type"]).upper()),"state":enum(r["state"]),
                "pdf":measure(report_file,r["pdf_path"],root,"pdf"),"ai":measure(report_file,r["ai_path"],root,"ai")}
    return {"recent_count":len(recent),"recent":[clean(r) for r in recent],"ia_semanal_latest":[clean(r) for r in weekly_ai]}

def counterfactuals(root):
    from rc6_counterfactual_learning import _evidence_fallback, _normalise
    base=root/"paper_v17/artifacts/observer_v17.db/reports"
    compact=base/"decision_evidence_counterfactual_latest.json"
    docs={"primary":measure(file_json,root/"validation/counterfactual_learning_rc6.json"),
          "compact":measure(file_json,compact)}
    metadata={}
    for name,d in docs.items():
        metadata[name]={"read":d.get("reason") if d.get("state")=="BLOQUEADO" else "OK",
                        "at":stamp(d.get("generated_at")),"entries":len(d["entries"]) if isinstance(d.get("entries"),list) else None,
                        "decisions":len(d["decisions"]) if isinstance(d.get("decisions"),list) else None,
                        "compact":d.get("compact_projection") is True}
    primary=docs["primary"]; fallback=docs["compact"]
    source="primary"
    if not primary.get("entries"):
        source="compact"
        primary=_evidence_fallback(base,loader=lambda p:fallback if p==compact and fallback.get("state")!="BLOQUEADO" else {})
    entries=primary.get("entries"); generated=stamp(primary.get("generated_at"))
    if not generated or not isinstance(entries,list) or datetime.fromisoformat(generated)>datetime.now(UTC):
        return {"files":metadata,"counts":None,"selected":None}
    counts={k:0 for k in ("WOULD_CONFIRM","WOULD_WARN","WOULD_REJECT","INSUFFICIENT_EVIDENCE")}
    for item in entries[:100]:
        row=_normalise(item)
        evid,comp=stamp(row.get("evidence_at")),stamp(row.get("compared_at"))
        key=row.get("outcome")
        if not evid or not comp or not datetime.fromisoformat(evid)<=datetime.fromisoformat(comp)<=datetime.fromisoformat(generated):
            key="INSUFFICIENT_EVIDENCE"
        counts[key if key in counts else "INSUFFICIENT_EVIDENCE"]+=1
    return {"files":metadata,"selected":source,"counts":counts,"capped_input":len(entries)>100}

def reader_events(db):
    kinds=("EXIT_READER_GATEWAY_ATTACH_ERROR","EXIT_READER_GATEWAY_REATTACH","EXIT_BOOK_ERROR")
    sql="""SELECT event_at FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
           WHERE event_type=? AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?)
           ORDER BY julianday(event_at) LIMIT 33"""
    out={}
    for kind in kinds:
        r=query(db,sql,(kind,cut("12:11:00").isoformat(),cut("12:23:00").isoformat()))
        out[kind]={"published":len(r),"capped":len(r)>32,
                   "first_at":stamp(r[0]["event_at"]) if r else None,"last_at":stamp(r[-1]["event_at"]) if r else None}
    return out

def workers(db):
    out={}
    for table in ("paper_exit_reader_state","paper_supervisor_state","intraday_scalping_worker_state"):
        row=query(db,"SELECT * FROM "+table+" WHERE id=1 LIMIT 1")
        if not row:
            out[table]={"row_present":False}
            continue
        r=row[0]
        detail=str(r.get("detail") or "")[:32768]
        out[table]={"state":enum(r["state"]),"heartbeat_at":stamp(r["heartbeat_at"]),
                    "fresh_trade_sample_unavailable":"IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE" in detail,
                    "counts":{k:r[k] for k in ("selected","successful","failed","candidates",
                                                   "confirmed_identities","points_inserted") if type(r.get(k)) is int}}
    sync=query(db,"SELECT status,last_attempt_at,last_success_at FROM source_sync WHERE source>=? AND source<? ORDER BY source LIMIT 9",("IOL","IOM"))
    out["iol_sync"]=[{"status":enum(r["status"]),"attempted_at":stamp(r["last_attempt_at"]),"succeeded_at":stamp(r["last_success_at"])} for r in sync]
    return {"scope":"LATEST_OVERWRITABLE_ROWS","sources":out}

def history(path):
    with closing(bounded_db(path)) as db:
        names=("symbol","instrument_type","market","currency","settlement","price_basis","adjustment_basis")
        fields={r["name"] for r in query(db,"PRAGMA table_info(history_canonical_v2)")}
        need=set(names)|{"date","observed_at","source"}
        if not need<=fields:
            return {"schema_ready":False,"missing":sorted(need-fields)}
        group=",".join(names)
        quality="SUM(CASE WHEN quality_state='FULL_OHLC' THEN 1 ELSE 0 END) full_ohlc," if 'quality_state' in fields else ""
        first="SELECT COUNT(*) n FROM (SELECT 1 FROM history_canonical_v2 GROUP BY "+group+")"
        second="SELECT "+group+",COUNT(*) row_count,MIN(date) date_from,MAX(date) date_to,MAX(observed_at) observed_at,"+quality+"CASE WHEN COUNT(DISTINCT source)=1 THEN MIN(source) ELSE 'MULTIPLE_SOURCES' END source FROM history_canonical_v2 GROUP BY "+group+" ORDER BY "+group+" LIMIT 10 OFFSET ?"
        results=[]
        started=time.monotonic()
        deadline=started+.25
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),200)
        try:
            for label,sql,params in (("count",first,()),("page",second,(0,))):
                try:
                    count=len(db.execute(sql,params).fetchall())
                    results.append({"stage":label,"rows":count,"sql":"OK"})
                except sqlite3.Error as e:
                    results.append({"stage":label,"sql":reason(e)})
        finally:
            db.set_progress_handler(None,0)
        elapsed=time.monotonic()-started
        public_series=None
        for symbol in ("GGAL","SUPV","CEPU","PAMP","BMA","YPFD"):
            for settlement in ("A-24HS","INMEDIATO","24HS","T+1","CI"):
                key=(symbol,"ACCIONES","BYMA","ARS",settlement)
                rows=query(db,"SELECT "+group+" FROM history_canonical_v2 WHERE symbol=? AND instrument_type=? AND market=? AND currency=? AND settlement=? AND price_basis=? AND adjustment_basis=? LIMIT 1",(*key,"RAW","RAW_NO_ADJUSTMENT"))
                if rows:
                    public_series={**rows[0],"identity":[rows[0][k] for k in names[:5]]}
                    break
            if public_series:
                break
        return {"schema_ready":True,"queries":results,"budget_ms":250,"public_series":public_series,
                "elapsed_ms":round(elapsed*1000),"deadline_exceeded":elapsed>.25}

def validation(root):
    value=file_json(root/"validation/validation_milestones_rc6.json",256*1024)
    rel=data_obj(value.get("release")); ms=data_obj(value.get("milestones"))
    return {"generated_at":stamp(value.get("generated_at")),"same_art_session":value.get("session_date")=="2026-12-02",
            "release_matches":{k:rel.get(k)==v for k,v in (("candidate_sha",SOURCE),("candidate_tree_sha",TREE),
                                           ("deployment_sha",PRODUCT),("image_id",IMAGE))},
            "audit_kind":enum(value.get("audit_kind")),"ledger_status":enum(value.get("ledger_status")),
            "milestones":{k:{"present":k in ms,"state":enum(ms.get(k,{}).get("state")),
                               "claim":enum(ms.get(k,{}).get("claim_status")),"evidence":enum(ms.get(k,{}).get("evidence_status")),
                               "evidence_at":stamp(ms.get(k,{}).get("evidence_at")),"evaluated_at":stamp(ms.get(k,{}).get("evaluated_at"))}
                          for k in ("M0","M1")}}

def cache(root):
    from er_dashboard_truth_projection_rc6 import iol_truth
    quotes=measure(file_json,root/"market/iol_shadow_latest.json")
    family=measure(file_json,root/"market/iol_family_reference_latest.json")
    q={} if quotes.get("state")=="BLOQUEADO" else quotes
    f={} if family.get("state")=="BLOQUEADO" else family
    truth=iol_truth(quote_payload=q,family_payload=f)
    return {"quote_read":quotes.get("reason") if not q else "OK","family_read":family.get("reason") if not f else "OK",
            "quote_at":stamp(truth["quotes"].get("as_of")),"quote_count":truth["quotes"].get("total"),
            "family_at":stamp(truth["families"].get("as_of")),"last_good":stamp(f.get("last_known_good_at")),
            "sections":[{"section":key if key in ("fixed_income","fci","caucion:ARS","caucion:USD") else "options",
                         "raw":enum(v.get("raw_source_state")),"display":enum(v.get("state")),"observed_at":stamp(v.get("as_of"))}
                        for key,v in truth["families"]["sections"].items() if key in ("fixed_income","fci","caucion:ARS","caucion:USD") or key.startswith("options:")][:32],
            "states":dict(sorted(Counter(enum(r.get("state")) for r in truth["families"]["sections"].values()).items(),key=lambda v:str(v[0]))),
            "quotes_by_state":{key:value for key,value in truth["quotes"]["states"].items() if key in CODES and type(value) is int}}

def shadow(root):
    from rc6_shadow_runtime.persistence import read_live_selection
    from rc6_trader_dashboard.generation import read_shadow
    # Only the canonical readers; no writer context, scheduling, market calls or directory creation.
    files = root/"paper_v17/artifacts/observer_v17.db/dynamic-shadow"
    if any(p.is_symlink() for p in (files,*files.parents)):
        raise ValueError("DATA_FILE_ALIAS")
    p=file_json(files/"CURRENT.json",65536)
    idle_file=measure(file_json,files/"idle.json",65536)
    live=read_live_selection(files,as_of=datetime.now(UTC))
    coherent=read_shadow(files)
    historical=read_shadow(files,historical=True)
    report=live.get("report") or {}
    engines=data_obj(report.get("engines"))
    selections=[]
    for engine in ("EQUITY_SPOT","SCALPING"):
        telemetry=data_obj(engines.get(engine)).get("telemetry") or []
        for item in telemetry:
            if not isinstance(item,dict):
                continue
            identity=item.get("identity")
            if not isinstance(identity,(tuple,list)) or len(identity)!=5 or identity[0] not in ("GGAL","SUPV"):
                continue
            reasons=item.get("rejection_reason")
            selections.append({"plan":engine,"symbol":identity[0],"exact_five_fields":all(identity),
                               "state":enum(item.get("state")),"tradeability_field":item.get("tradeability_score") is not None,
                               "reason_count":len(reasons) if isinstance(reasons,list) else None,
                               "scanner_capacity":isinstance(reasons,list) and "SCANNER_CAPACITY" in reasons,
                               "source_time":stamp(item.get("strategy_source_at") or item.get("last_useful_observation_at"))})
    return {"scope":"LATEST_OVERWRITABLE_ARTIFACTS","current":enum(coherent.get("state")),
            "current_reason":enum(coherent.get("reason")),"current_sequence":p.get("sequence") if type(p.get("sequence")) is int else None,
            "idle_matches_generation":bool(p.get("generation_id") and p.get("generation_id")==idle_file.get("last_generation_id")),
            "idle_heartbeat":stamp(idle_file.get("heartbeat_at")),"idle_last_source":stamp(idle_file.get("last_source_as_of")),
            "historical":enum(historical.get("state")),"historical_at":stamp(data_obj(historical.get("report")).get("as_of")),
            "live":enum(live.get("state")),"live_reason":enum(live.get("reason")),
            "live_at":stamp(report.get("as_of")),"phase":enum(report.get("phase")),
            "sampled_selection":selections[:16],"selection_matches":len(selections),
            "baseline_published":data_obj(report.get("capacity_policy")).get("baseline") is not None,
            "plans":{key:{"exists":key in engines,"coverage":{k:plan.get(k) for k in ("hot_count","warm_count","discovery_count")
                                                     if type(plan.get(k)) is int},
                          "capacity_present":bool(plan.get("capacity")),
                          "capacity_clock":stamp(data_obj(plan.get("capacity")).get("validated_as_of")),
                          "capacity_generated_at":stamp(data_obj(plan.get("capacity")).get("generated_at"))}
                     for key in ("EQUITY_SPOT","SCALPING") for plan in (data_obj(engines.get(key)),)}}

def remote(expected):
    source=Path.home()/".local/state/porota-rc6/releases"/SOURCE/"source"
    if os.getuid()!=os.geteuid() or os.getuid()==0 or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("HOST_IDENTITY_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates
    root=Path("/opt/porota-trading"); identity=Identity.current()
    with scheduler_lock(identity):
        manager,installed,_=verified_host(root,identity)
        if (coordinates(installed)!=expected or installed.get("shadow_isolated") is not True
                or installed.get("market_provider")!="IOL_REST"):
            raise ValueError("RELEASE_CHANGED")
        dashboard=manager.check_role(installed,"dashboard")
        observer=manager.check_role(installed,"observer")
        shadow_role=manager.check_role(installed,"shadow")
        if shadow_role["State"].get("Running") is not True:
            raise ValueError("SHADOW_RUNTIME_INACTIVE")
        for role in (dashboard,observer):
            settings=dict(s.split("=",1) for s in role["Config"]["Env"] if "=" in s)
            if settings.get("REAL_ORDER_CAPABILITY")!="BLOCKED" or settings.get("EXECUTION_MODE")!="SIMULATION":
                raise ValueError("REAL_ORDER_GUARD_UNVERIFIED")
        data=root/"data"
        if not any(m.get("Source")==str(data) and m.get("Destination")=="/app/data" for m in dashboard.get("Mounts",[])):
            raise ValueError("UNBOUND_DATA_MOUNT")
        before=database_snapshot(root/DB_RELATIVE)
        os.environ.update(POROTA_BUILD_SHA=SOURCE,POROTA_CANDIDATE_TREE_SHA=TREE)
        observed=datetime.now(UTC).isoformat()
        with closing(bounded_db(root/DB_RELATIVE)) as db:
            db.execute("BEGIN")  # One read snapshot for cross-table PAPER joins.
            out={key:measure(fn,db) for key,fn in (("positions",positions),("decisions",decisions),
                                                     ("workers",workers),("reader_events",reader_events))}
            out["reports"]=measure(reports,db,data)
            inner_hist=bool(query(db,"SELECT 1 FROM sqlite_schema WHERE type='table' AND name='history_canonical_v2' LIMIT 1"))
        hist_file=root/DB_RELATIVE if inner_hist else data/"market_history.db"
        out["history"]={"source":"OBSERVER" if inner_hist else "HISTORY","probe":measure(history,hist_file)}
        for key,fn in (("validation",validation),("iol_reference",cache),("shadow",shadow),("counterfactuals",counterfactuals)):
            out[key]=measure(fn,data)
        if before!=database_snapshot(root/DB_RELATIVE) or any(
                manager.check_role(installed,r)["State"].get("Running") is not True for r in ("observer","dashboard","shadow")):
            raise ValueError("RELEASE_CHANGED")
    return {"schema":"rc6.audit.20261202.causal.v1","observed_at":observed,"completed_at":datetime.now(UTC).isoformat(),
            "source_sha":SOURCE,"source_tree":TREE,"deployment_sha":PRODUCT,"image_id":IMAGE,"attempt":ATTEMPT,
            "state":"VALIDADO_RUNTIME","execution_mode":"SIMULATION","operating_mode":before["paper_mode"],
            "shadow_isolated":True,"orders_guard":"BLOCKED","real_orders_sent":before["real_orders_sent"],"evidence":out}

def main():
    if sys.argv[1:2]==["--remote"]:
        result=remote(json.loads(sys.argv[2]))
        print(json.dumps(result,ensure_ascii=True,allow_nan=False))
        return 0
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-receipt",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    from scripts.porota_actions_host import connection,decode_receipt,ssh_run,validate_runtime_receipt
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates
    try:
        reference=decode_receipt(args.runtime_receipt.read_bytes())
        expected=coordinates(reference)
        validate_runtime_receipt(reference,expected,0)
        if any(reference.get(k)!=v for k,v in (("source_sha",SOURCE),("source_tree",TREE),("deployment_sha",PRODUCT),
                                               ("image_id",IMAGE),("attempt",ATTEMPT),("shadow_isolated",True))):
            raise ValueError("RELEASE_RECEIPT_MISMATCH")
        with connection(os.environ) as (ssh,_,_target):
            result=ssh_run(ssh,["/usr/bin/python3","-I","-B","-","--remote",json.dumps(expected)],
                           data=Path(__file__).read_bytes(),timeout=80)
        if result.returncode or len(result.stdout)>160*1024:
            state="REMOTE_RECEIPT_UNAVAILABLE"
            if result.stdout and len(result.stdout)<1024:
                notice=data_obj(result.stdout)
                if notice.get("reason") in {"RELEASE_CHANGED","SHADOW_RUNTIME_INACTIVE","UNBOUND_DATA_MOUNT","REAL_ORDER_GUARD_UNVERIFIED",
                                            "HOST_IDENTITY_UNVERIFIED","DEPLOY_IN_PROGRESS"}:
                    state=notice["reason"]
            raise ValueError(state)
        receipt=json.loads(result.stdout)
        if receipt.get("attempt")!=ATTEMPT or receipt.get("state")!="VALIDADO_RUNTIME":
            raise ValueError("INVALID_CAUSAL_RECEIPT")
    except Exception as e:
        message=str(e)
        known={"RELEASE_RECEIPT_MISMATCH","REMOTE_RECEIPT_UNAVAILABLE","RELEASE_CHANGED","SHADOW_RUNTIME_INACTIVE","UNBOUND_DATA_MOUNT",
               "REAL_ORDER_GUARD_UNVERIFIED","HOST_IDENTITY_UNVERIFIED","DEPLOY_IN_PROGRESS","INVALID_CAUSAL_RECEIPT",
               "SSH_TRANSPORT_FAILED"}
        receipt={"state":"BLOQUEADO","reason":message if message in known else "CAUSAL_PROBE_FAILED",
                 "failure_type":type(e).__name__}
    args.output.write_text(json.dumps(receipt,indent=2,ensure_ascii=True,allow_nan=False)+"\n")
    return 0 if receipt["state"]=="VALIDADO_RUNTIME" else 1

if __name__=="__main__":
    try:
        status=main()
    except Exception as exc:
        known={"RELEASE_CHANGED","SHADOW_RUNTIME_INACTIVE","UNBOUND_DATA_MOUNT","REAL_ORDER_GUARD_UNVERIFIED","HOST_IDENTITY_UNVERIFIED","DEPLOY_IN_PROGRESS"}
        print(json.dumps({"state":"BLOQUEADO","reason":str(exc) if str(exc) in known else "REMOTE_CAUSAL_PROBE_ERROR",
                          "failure_type":type(exc).__name__}))
        status=1
    raise SystemExit(status)
