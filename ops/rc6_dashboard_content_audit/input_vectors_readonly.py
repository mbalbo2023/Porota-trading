"""Historic BUY receipt replay, aggregate output only; no REST/WS or order path.
Historical REST quote volume is NOT independently persisted by Quote; we never
copy WS shares into a fake REST payload to simulate matched_trade.
"""
import ast, collections, hashlib, inspect, json, os, re, signal, sqlite3, sys, textwrap, time as clock
from datetime import datetime, date, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

FAMILIES=("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES","FUTUROS","FCI","CAUCIONES")
COUNTS=(281,264,258)
SCORE_SOURCE="bd213846291dda178f4ac0769a5a6be93cec959c5fbd8a933c16991aa846eb47"
TIME_SOURCE="978de9082a04f1578946dc6ca70079cb1ad54469d94b034c0db0b7a9e60be555"
MATCH_SOURCE="60c4f5de1000da5f39a544dfd4dcb0d14d197f316dbc7d415fdaa6ac50cb51bf"
MAX_JSON=262144
TZ=ZoneInfo("America/Argentina/Buenos_Aires")

def digest(raw):return hashlib.sha256(raw.encode()).hexdigest()
def as_time(v):
    dt=datetime.fromisoformat(v);assert dt.tzinfo is not None
    return dt
def dec(v):
    n=Decimal(str(v));assert n.is_finite() and len(str(n))<=64 and abs(n.adjusted())<=32
    return n
def tag(v):
    return v if isinstance(v,str) and re.fullmatch(r"[A-Z0-9_.+&%-]{1,100}",v) else "UNCLASSIFIED"
def family(key):
    parts=key.split(":")
    return parts[2] if len(parts)>=6 and parts[2] in FAMILIES else "UNCLASSIFIED"
def strict_raw(raw,sha):
    assert isinstance(raw,str) and 0<len(raw.encode())<=MAX_JSON
    assert digest(raw)==sha
    value=json.loads(raw);assert isinstance(value,dict)
    return value
def code_node(fn):
    # Hash exact dedented source, not version-specific AST dump (3.11 vs 3.12).
    source=textwrap.dedent(inspect.getsource(fn))
    return ast.parse(source).body[0],digest(source)
def score_capsule():
    # These exact methods have identical source in #306/#307. Compile only the
    # original six deterministic assignments, never the network/AI/history path.
    from be_paper_engine import PaperBroker
    from rc6_iol_trade_stream import matched_trade
    node,source_sha=code_node(PaperBroker._signal_at)
    _,time_sha=code_node(PaperBroker._signal_temporal_check)
    _,match_sha=code_node(matched_trade)
    assert (source_sha,time_sha,match_sha)==(SCORE_SOURCE,TIME_SOURCE,MATCH_SOURCE)
    names=("short","long_span","long","momentum","spread","score")
    assignments=[x for x in node.body if isinstance(x,ast.Assign) and len(x.targets)==1 and isinstance(x.targets[0],ast.Name) and x.targets[0].id in names]
    assert tuple(x.targets[0].id for x in assignments)==names
    return compile(ast.Module(body=assignments,type_ignores=[]),"verified-native-score-capsule","exec")

def market_quote(db,quote):
    from be_paper_engine import Quote
    from bs_instrument_contracts import InstrumentContract
    # Index exact five-part identity and native trade time; never broad scans.
    keys=("symbol","asset_class","settlement","currency","market")
    rows=db.execute("""SELECT source,observed_at,symbol,asset_class,settlement,currency,market,last,bid,ask,bid_size,ask_size,
        book_at,trade_at,last_kind,metadata_source,opening_block_reason,
        CASE WHEN length(contract_json)<=65536 THEN contract_json END AS contract_json,
        CASE WHEN length(iol_trade_evidence)<=65536 THEN iol_trade_evidence END AS iol_trade_evidence
      FROM market_snapshots INDEXED BY idx_snapshot_trade_window
      WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
      AND trade_at IS NOT NULL AND julianday(trade_at)=julianday(?)
      AND trade_at=? AND observed_at=? AND source='PRODUCTION_PAPER' LIMIT 3""",
        (*(quote[k] for k in keys),quote["trade_at"],quote["trade_at"],quote["observed_at"])).fetchall()
    if not 0<len(rows)<3:return None,"NATIVE_MARKET_SNAPSHOT_ABSENT_OR_AMBIGUOUS"
    # Duplicate rows with the exact same complete selected content are benign.
    if len({tuple(x) for x in rows})!=1:return None,"NATIVE_MARKET_SNAPSHOT_AMBIGUOUS"
    row=rows[0]
    strings=(*keys,"observed_at","book_at","trade_at","last_kind","metadata_source")
    nums=("last","bid","ask","bid_size","ask_size")
    if any(row[k]!=quote.get(k) for k in strings) or any(dec(row[k])!=dec(quote.get(k)) for k in nums):
        return None,"NATIVE_MARKET_SNAPSHOT_LINK_MISMATCH"
    spec=json.loads(row["contract_json"]) if row["contract_json"] else None
    evidence=json.loads(row["iol_trade_evidence"]) if row["iol_trade_evidence"] else None
    if spec!=quote.get("financial_contract") or evidence!=quote.get("iol_trade_evidence"):
        return None,"NATIVE_CONTRACT_OR_WS_EVIDENCE_LINK_MISMATCH"
    q=Quote(**{k:row[k] for k in strings},**{k:dec(row[k]) for k in nums},contract=InstrumentContract(**spec) if spec else None,
            opening_block_reason=row["opening_block_reason"],iol_trade_evidence=evidence)
    return q,"NATIVE_MARKET_SNAPSHOT_EXACT"

def replay_signal(code,q,detail,decision_score):
    from be_paper_engine import PaperBroker, NativeSignalPrices, D, ZERO
    entry=detail.get("entry_signal_inputs")
    if q.asset_class not in ("ACCIONES","CEDEARS"):return "SIGNAL_REPLAY_NOT_GENERIC_EQUITY"
    if not isinstance(entry,dict) or entry.get("price_sample_status")!="NATIVE_EXACT_VECTOR":
        return "SIGNAL_VECTOR_NOT_CAPTURED"
    observations=entry.get("price_samples");temporal=entry.get("temporal_contract")
    if not isinstance(observations,list) or not 3<=len(observations)<=64 or entry.get("samples")!=len(observations) or not isinstance(temporal,dict):
        return "SIGNAL_VECTOR_INCOMPLETE"
    if entry.get("schema")!="rc6.native-entry-signal-input.v1" or temporal.get("temporal_ready") is not True:
        return "SIGNAL_TEMPORAL_NOT_CAPTURED_READY"
    max_gap=temporal.get("maximum_gap_seconds");min_samples=temporal.get("minimum_samples")
    if type(max_gap)is not int or not 1<=max_gap<=3600 or type(min_samples)is not int or not 3<=min_samples<=64:
        return "SIGNAL_HISTORICAL_LIMITS_NOT_CAPTURED"
    vals=NativeSignalPrices([dec(r["price"]) for r in observations],observations)
    cutoff=as_time(entry["available_at"])
    # NativeSignalPrices already contains the final scored vector (not the
    # pre-selection history); replay temporal check, not alternate selection.
    broker=SimpleNamespace(trade_max_age_seconds=max_gap)
    check=PaperBroker._signal_temporal_check(broker,vals,q,cutoff)
    if check["reason_code"]!=temporal.get("reason_code") or check["temporal_ready"] is not True:
        return "SIGNAL_REPLAY_TEMPORAL_DISAGREES"
    scope={"values":vals,"q":q,"D":D,"ZERO":ZERO}
    exec(code,{"__builtins__":{"sum":sum,"min":min,"max":max,"len":len}},scope)
    if (dec(decision_score)!=scope["score"] or dec(entry["momentum"])!=scope["momentum"] or
            dec(entry["spread"])!=scope["spread"] or dec(detail["paper_threshold"])>scope["score"] or scope["spread"]>Decimal("0.02")):
        return "SIGNAL_REPLAY_SCORE_OR_THRESHOLD_DISAGREES"
    return "SIGNAL_SCORE_AND_TEMPORAL_EXACT"

def review(db,expected=COUNTS,seconds=20):
    from rc6_paper_admission_gate import iol_market_quote_reason
    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    code=score_capsule();deadline=clock.monotonic()+seconds
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),2000)
    output=[]
    query="""SELECT d.decision_key,d.score,d.decided_at,
        CASE WHEN length(CAST(s.payload_json AS BLOB))<=? THEN s.payload_json END,s.payload_sha256
      FROM paper_decisions d INDEXED BY idx_paper_retrospective_intents
      LEFT JOIN decision_evidence_snapshots s USING(decision_key)
      WHERE d.source='PRODUCTION_PAPER' AND d.action IN ('BUY','SELL') AND d.action='BUY'
        AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
      ORDER BY d.id LIMIT 1001"""
    for i,expected_count in enumerate(expected):
        day=date(2026,12,16)+timedelta(days=i)
        start=datetime.combine(day,time(),TZ);end=start+timedelta(days=1)
        counters=collections.defaultdict(collections.Counter)
        total=0
        for key,score,decided,raw,sh in db.execute(query,(MAX_JSON,start.isoformat(),end.isoformat())):
            assert clock.monotonic()<deadline
            total+=1;f=family(key);c=counters[f];c["BUY_INTENTS"]+=1
            if raw is None:
                c["DECISION_SNAPSHOT_ABSENT_OR_OVERSIZE"]+=1;continue
            try:
                snap=strict_raw(raw,sh)
                qfields=snap["quote_used"];runtime=snap["runtime"];detail=snap["inputs_used"]
                assert snap["schema"]=="rc6.decision-inputs.v1" and snap["decision_key"]==key
                assert runtime["source"]=="PRODUCTION_PAPER" and runtime["real_money_authorized"] is False
                assert qfields["asset_class"]==f and qfields["observed_at"]==decided
                c["DECISION_SNAPSHOT_HASH_LINK_EXACT"]+=1
                if qfields["metadata_source"]!="IOL_REST":
                    c["NON_IOL_NATIVE_SOURCE"]+=1;continue
                if not qfields.get("trade_at"):
                    c["NATIVE_TRADE_CLOCK_ABSENT"]+=1;continue
                q,why=market_quote(db,qfields);c[why]+=1
                if q is None:continue
                # No raw REST shares exists in the Quote. This real installed
                # downstream market admission verifies matched WS price/clock/
                # identity, book, session and exact ETF monetary provenance.
                gate=iol_market_quote_reason(q,as_time(q.observed_at))
                c["INGRESS_MARKET_PROOF_PASS" if not gate else "INGRESS_MARKET_PROOF_"+tag(gate)]+=1
                c["GATEWAY_REST_VS_WS_MATCH_UNREPLAYABLE_NO_INDEPENDENT_REST_SHARES"]+=1
                c[replay_signal(code,q,detail,score)]+=1
            except (AssertionError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
                # Never export exception/provider text, symbol, price or body.
                c["EXACT_INPUT_LINK_OR_SCHEMA_UNVERIFIED"]+=1
        assert total==expected_count,(day.isoformat(),total,expected_count)
        output.append({"session_date_art":day.isoformat(),"buy_intents":total,"families":{f:dict(counters[f]) for f in FAMILIES+("UNCLASSIFIED",) if counters[f]}})
    return {"status":"OBSERVED","scope":"ACTUAL_BUY_INGRESS_AT_QUOTE_CLOCK_AND_GENERIC_SIGNAL_ONLY",
       "baseline_equivalent_pure_gate_source_sha256":SCORE_SOURCE,"baseline_equivalent_temporal_source_sha256":TIME_SOURCE,
       "baseline_equivalent_matched_trade_source_sha256":MATCH_SOURCE,"new_full_gateway_latency":None,
       "candidate_pnl":None,"real_orders_sent":0,"provider_requests":0,"query_only":True,"days":output,
       "coverage_limit":"NOT_REPLAY_OF_FULL_RAW_GATEWAY_OR_ALTERNATIVE_FILL_PATH; NO_HOLD_OR_REJECTED_PROVIDER_RAW"}

def main():
    from cg_paper_workspace import database_path
    source,tree,installed,phase=sys.argv[1:5]
    assert __debug__ and phase=="postdeploy"
    assert (source,tree,os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),"IOL_REST")
    assert as_time(installed)<=datetime.now(timezone.utc)
    def deny(event,args):
        if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):
            raise RuntimeError("REPLAY_NETWORK_OR_PROCESS_DENIED")
    sys.addaudithook(deny)
    os.nice(8)
    def timeout(*args):raise TimeoutError("REPLAY_DEADLINE")
    signal.signal(signal.SIGALRM,timeout);signal.alarm(24)
    try:
        with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
            result=review(db)
        result.update(source_sha=source,source_tree=tree,phase=phase)
        print(json.dumps(result,sort_keys=True,allow_nan=False))
    finally:signal.alarm(0)
if __name__=="__main__":main()
