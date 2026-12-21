"""Exact persisted PPI identity census for historical dollar venue rejections.
No provider requests, no raw asset payload, symbol, hash or market data exported.
"""
import collections,hashlib,inspect,json,os,signal,sqlite3,sys,textwrap,time as clock
from datetime import datetime,timezone
from zoneinfo import ZoneInfo

TARGET="IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"
FIELDS={"USD_MEP":"dollar","USD_CCL":"cable"}
REASONS=("LINKS_ABSENT","LINKS_INVALID","LINK_MISSING","LINK_MISMATCH","LINK_DUPLICATE")
FAMILIES=("ACCIONES","CEDEARS","BONOS","OBLIGACIONES")
DAYS=("2026-12-16","2026-12-17","2026-12-18")
EXPECTED={
 DAYS[0]:{"ACCIONES":24,"CEDEARS":166,"BONOS":10,"OBLIGACIONES":38},
 DAYS[1]:{"ACCIONES":37,"CEDEARS":202,"BONOS":12,"OBLIGACIONES":41},
 DAYS[2]:{"ACCIONES":28,"CEDEARS":155,"BONOS":12,"OBLIGACIONES":45},
}
LINEAGE={
 DAYS[0]:("08f9a136deb51a80b087960865fd1d7a6cb4c71b","e308014261182503e5c12baf32cac50d44a2e2ee"),
 DAYS[1]:("23486e72e88ebe9182b804ea34ae7ab7a9b3ce4b","204c027bd786e73fc5e731e6986faabb714eb625"),
 DAYS[2]:("23486e72e88ebe9182b804ea34ae7ab7a9b3ce4b","204c027bd786e73fc5e731e6986faabb714eb625"),
}
BASELINE="6b035924835b034f3451a7a7425dd59a19cc359414abd9b02f216326d9c1300f"
VENUE_BASELINE="99109e57de2760579e6449a79e97559e634ef225ff5e6144f345ffa0e3268674"
TZ=ZoneInfo("America/Argentina/Buenos_Aires")
SOURCE_SHA={
 "ppi_primary":"c0bb4fdd911090488911718303d7936be2490c59ee5e07523967b1ae3d873432",
 "ppi_full_key":"48232ead1b2546e06206089038e3de7cd7691c57de7ec917561e9516f59d5088",
 "ppi_cash_currency":"c3588a6268908ac028b9e15ce098c6043a513587f7bf10992ea9d2c25d574755",
 "ppi_retry":"b7d21ed23581c9a0965462097192f8af0ad36b8019a509f04ef1a7be80bc0ffe",

 "wire_currency":"4700153cd91f72deb44f0e509dac14f221797974c2745a5747ca04409aa1a6f8",
 "receipt_digest":"bda15d49663071891b7100eb2e444b88257a55adc06bbc781a5a726ebb1b3624",
 "dispatch_record":"6c59993a2dc43213d1450aa60048a28fa0b26fc912b40d21f41c174d2aaef422",
}
# Retained table max 5000 by observer. One date-bounded pass, JSON only for
# matching reason text. Only exact outcome.reason matches enter the census.
PATH="substr(detail,instr(detail,'{'))"
SQL=f"""WITH scoped AS (
 SELECT started_at,finished_at,
   CASE WHEN instr(detail,'{{')>0 AND length(CAST(detail AS BLOB))<=1048576 AND json_valid({PATH}) THEN {PATH} END AS data
 FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?)
 AND instr(detail,?)>0 ORDER BY id LIMIT 3001
)
SELECT started_at,finished_at,json_extract(data,'$.paper_family_scan.source_sha'),json_extract(data,'$.paper_family_scan.source_tree'),
 json_type(data,'$.paper_family_scan.outcomes'),json_array_length(data,'$.paper_family_scan.outcomes'),
 (SELECT json_group_array(json_array(
  json_extract(j.value,'$.request[1]'),
  json_extract(j.value,'$.identity[3]'),
  json_extract(j.value,'$.identity[0]')=json_extract(j.value,'$.request[0]') AND
  json_extract(j.value,'$.identity[1]')=json_extract(j.value,'$.request[1]') AND
  json_extract(j.value,'$.identity[2]')='BYMA' AND
  json_extract(j.value,'$.identity[4]')=json_extract(j.value,'$.request[2]') AND
  json_array_length(j.value,'$.identity')=5,
  json_extract(j.value,'$.stage'),json_extract(j.value,'$.first_veto'),json_extract(j.value,'$.scanner_turn'),
  json_type(j.value,'$.read_started'),json_extract(j.value,'$.at'),
  json_type(j.value,'$.source_evidence'),json_extract(j.value,'$.source_evidence.venue_field'),
  json_extract(j.value,'$.source_evidence.venue_reason'),json_extract(j.value,'$.source_evidence.asset_at'),
  json_type(j.value,'$.source_evidence.asset_sha256')='text' AND
  length(json_extract(j.value,'$.source_evidence.asset_sha256'))=64 AND
  json_extract(j.value,'$.source_evidence.asset_sha256') NOT GLOB '*[^0-9a-f]*',
  (SELECT count(*) FROM json_each(j.value,'$.source_evidence')),
  json_extract(j.value,'$.identity')
 )) FROM json_each(data,'$.paper_family_scan.outcomes') j
 WHERE json_extract(j.value,'$.reason')=?)
FROM scoped"""

def instant(x):
    p=datetime.fromisoformat(x)
    if p.tzinfo is None or p.utcoffset() is None:raise ValueError("NAIVE_CLOCK")
    return p

def provenance():
    from rc6_iol_market_data import _wire_currency
    from rc6_iol_market_gateway import _venue_rejection_digest
    from rc6_dynamic_universe.iol_dispatch import Dispatch
    from bu_instrument_catalog import _iol_spot_primary,ppi_full_key_evidence_reason,_candidate_retry_ambiguities
    from bs_instrument_contracts import cash_currency
    actual={name:hashlib.sha256(textwrap.dedent(inspect.getsource(fn)).encode()).hexdigest()
            for name,fn in (("wire_currency",_wire_currency),("receipt_digest",_venue_rejection_digest),("dispatch_record",Dispatch.record),
                ("ppi_primary",_iol_spot_primary),("ppi_full_key",ppi_full_key_evidence_reason),
                ("ppi_cash_currency",cash_currency),("ppi_retry",_candidate_retry_ambiguities))}
    assert actual==SOURCE_SHA
    return actual


def valid_key(value,family,currency):
    return (isinstance(value,list) and len(value)==5 and
            all(isinstance(v,str) and 0<len(v)<=128 for v in value)
            and value[1:4]==[family,"BYMA",currency] and value[4] in ("A-24HS","INMEDIATA")
            and family in FAMILIES and currency in FIELDS)

def publication_state(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='candidate_refresh_state'").fetchone():
        return "UNAVAILABLE"
    row=db.execute("SELECT state FROM candidate_refresh_state WHERE id=1").fetchone()
    return "COMPLETE" if row and row[0]=="COMPLETE" else "INCOMPLETE"

# Existing five-key PK supplies ticker/family seek, never broad metadata scan.
# Capped per-pair rows and payload bytes before projection.
CATALOG_SQL="""SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement,
 f.settlement_source,f.status,f.capability,f.last_seen_at,
 CASE WHEN length(CAST(f.metadata_json AS BLOB))<=262144 THEN f.metadata_json END,
 p.can_simulate,p.status,
 CASE WHEN length(p.detail)<=4096 THEN p.detail END,p.checked_at
 FROM financial_instrument_catalog f LEFT JOIN candidate_identity_v2 p
 USING(ticker,instrument_type,market,currency,settlement)
 WHERE f.ticker=? AND f.instrument_type=?
 ORDER BY f.market,f.currency,f.settlement LIMIT 65"""
NAMES=("ticker","instrument_type","market","currency","settlement","settlement_source","status","capability","last_seen_at",
       "metadata_json","ledger_allowed","ledger_status","ledger_detail","ledger_checked_at")
def catalog_rows(db,pair):
    rows=[dict(zip(NAMES,r)) for r in db.execute(CATALOG_SQL,pair)]
    if len(rows)>64:return None
    return rows

def retry_ambiguous(db):
    # Same normalized identity semantics as canonical _candidate_retry_ambiguities.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='complementary_contract_retry'").fetchone():
        return None
    target={"ticker","instrument_type","market","currency","settlement","reason"}
    if not target<={r[1] for r in db.execute("PRAGMA table_info(complementary_contract_retry)")}:
        return None
    rows=db.execute("""SELECT ticker,instrument_type,market,currency,settlement FROM complementary_contract_retry
       WHERE instr(upper(reason),'AMBIG')>0 LIMIT 5001""").fetchall()
    if len(rows)>5000:return None
    return {tuple(str(v or "").strip().upper() for v in r) for r in rows}

def identity_result(status):
    return {"status":status,"literal":"UNKNOWN","freshness":"UNKNOWN","alias":"UNKNOWN",
            "ledger":"UNKNOWN","settlement":"UNKNOWN","observed":None}

def raw_json(row):
    try:
        val=json.loads(row.get("metadata_json"))
    except (ValueError,TypeError):
        return None
    return val if isinstance(val,dict) else None

def ledger_state(row,cut,publication):
    if publication!="COMPLETE":return "PUBLICATION_UNAVAILABLE"
    if row["ledger_allowed"] is None:return "MISSING_EXACT_KEY"
    if row["ledger_detail"] is None:return "DETAIL_UNAVAILABLE"
    try:
        if instant(row["ledger_checked_at"])>cut:return "CLOCK_INVALID"
    except (ValueError,TypeError,OverflowError):return "CLOCK_INVALID"
    if "AMBIG" in row["ledger_detail"].upper():return "AMBIGUOUS"
    if row["ledger_allowed"]==1 and row["ledger_status"]=="AVAILABLE":return "CAN_SIMULATE"
    if row["ledger_allowed"]==0:
        reasons=set(row["ledger_detail"].split(";"))
        reasons.discard("PAUSED_EXPLICIT:ON_CONTRACT_UNRESOLVED")
        replaceable={"PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED","PPI_NATIVE_SETTLEMENT_RECEIPT_INVALID","PPI_FRESHNESS_STALE"}
        if reasons and reasons<=replaceable:return "PPI_SETTLEMENT_OR_FRESHNESS_HOLD"
        return "OTHER_VETO"
    return "INCONSISTENT"

def identity_proof(rows,key,cut,publication,retry=None):
    from bu_instrument_catalog import _iol_spot_primary,PAPER_PPI_IDENTITY_LKG_SECONDS
    from bs_instrument_contracts import cash_currency
    from rc6_multisource_discovery import canonical_family,canonical_market
    p=identity_result("NO_EXACT_CATALOG_KEY")
    if rows is None:
        p["status"]="PAIR_FANOUT_LIMIT";return p
    chosen=[r for r in rows if tuple(r[n] for n in NAMES[:5])==key]
    if len(chosen)!=1:
        if len(chosen)>1:p["status"]="DUPLICATE_EXACT_KEY"
        return p
    row=chosen[0];raw=raw_json(row)
    p["ledger"]=ledger_state(row,cut,publication)
    p["settlement"]="PPI_FIELD" if row["settlement_source"]=="PPI_FIELD" else "REQUEST_CANDIDATE" if row["settlement_source"]=="REQUEST_CANDIDATE" else "OTHER_SOURCE"
    try:
        observed=instant(row["last_seen_at"]);p["observed"]=observed
        age=(cut-observed).total_seconds()
        p["freshness"]="CLOCK_INVALID" if age<0 else "WITHIN_CANONICAL_14D_LKG" if age<=PAPER_PPI_IDENTITY_LKG_SECONDS else "STALE_14D_LKG"
    except (ValueError,TypeError,OverflowError):p["freshness"]="CLOCK_INVALID"
    # Check alias exactly, allowing only proved complementary generic USD.
    active=[r for r in rows if r["status"] in ("AVAILABLE","STALE")
            and r["market"] not in ("","UNKNOWN","NO_VERIFICADO",None)
            and r["currency"] not in ("","UNKNOWN","NO_VERIFICADO",None)]
    scopes={(r["market"],r["currency"]) for r in active}
    generic=[r for r in active if r["currency"]=="USD"]
    legitimate_generic=(bool(generic) and all(r["settlement_source"] in ("IOL_COMPLEMENTARY","BYMA_PUBLIC_COMPLEMENTARY")
                 and (raw_json(r) or {}).get("_discovery_source")==r["settlement_source"] for r in generic))
    scope=key[2:4]
    if scopes=={scope}:p["alias"]="UNIQUE_WIRE_SCOPE"
    elif scopes=={scope,("BYMA","USD")} and legitimate_generic:p["alias"]="UNIQUE_PRIMARY_WITH_COMPLEMENTARY_GENERIC"
    elif not scopes:p["alias"]="NO_ACTIVE_WIRE_SCOPE"
    else:p["alias"]="AMBIGUOUS_WIRE_SCOPE"
    if retry is None:p["alias"]="RETRY_EVIDENCE_UNAVAILABLE"
    elif key in retry or p["ledger"]=="AMBIGUOUS":p["alias"]="AMBIGUOUS_RETRY_OR_LEDGER"
    if raw is None:
        p["status"]="RAW_METADATA_UNAVAILABLE";return p
    if raw.get("_discovery_source")!="PPI_PRIMARY":
        p["status"]="NON_PPI_PRIMARY";return p
    try:
        four=(str(raw.get("ticker") or raw.get("symbol") or "").strip().upper(),
              canonical_family(raw.get("type") or raw.get("instrumentType")),
              canonical_market(raw.get("market")),cash_currency(raw.get("currency")))
        if four!=key[:4]:raise ValueError("MISMATCH")
    except (ValueError,TypeError):
        p["literal"]="MISSING_OR_MISMATCH";p["status"]="PPI_LITERAL_MISMATCH";return p
    # Bind the exact four literal raw fields, not marker alone or suffix.
    p["literal"]="PPI_LITERAL_FOUR"
    if not _iol_spot_primary(dict(row,raw=raw)):
        p["status"]="PPI_SETTLEMENT_SOURCE_UNVERIFIED";return p
    if p["settlement"]=="PPI_FIELD":
        p["literal"]="PPI_LITERAL_FIVE"
    else:
        p["settlement"]="REQUEST_CANDIDATE_NATIVE_TERM_REQUIRED"
    if p["alias"].startswith("AMBIGUOUS"):
        p["status"]="AMBIGUOUS";return p
    if p["alias"] not in ("UNIQUE_WIRE_SCOPE","UNIQUE_PRIMARY_WITH_COMPLEMENTARY_GENERIC"):
        p["status"]="WIRE_SCOPE_UNAVAILABLE";return p
    if row["status"]!="AVAILABLE":
        p["status"]="CATALOG_STALE" if row["status"]=="STALE" else "CATALOG_UNAVAILABLE";return p
    if p["freshness"]!="WITHIN_CANONICAL_14D_LKG":
        p["status"]=p["freshness"];return p
    p["status"]="PPI_FIVE_LITERAL_FRESH_UNAMBIGUOUS" if p["literal"]=="PPI_LITERAL_FIVE" else "PPI_FOUR_LITERAL_FRESH_UNAMBIGUOUS"
    return p

def clock_relation(proof,recorded):
    if proof["observed"] is None:return "NO_PPI_OBSERVATION_CLOCK"
    try:
        delta=(instant(recorded)-proof["observed"]).total_seconds()
    except (ValueError,TypeError,OverflowError):return "INVALID_HISTORICAL_CLOCK"
    from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS
    return ("CURRENT_PPI_OBSERVATION_LATER_THAN_REJECTION" if delta<0 else
            "CURRENT_PPI_OBSERVATION_CLOCK_WITHIN_LKG_AT_REJECTION_NOT_PIT" if delta<=PAPER_PPI_IDENTITY_LKG_SECONDS else
            "CURRENT_PPI_OBSERVATION_CLOCK_OUTSIDE_LKG_AT_REJECTION")

def review(db,expected=EXPECTED,lineage=LINEAGE,seconds=12,as_of=None):
    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    verified_source=provenance()
    start=datetime(2026,12,16,tzinfo=TZ);end=datetime(2026,12,19,tzinfo=TZ)
    deadline=clock.monotonic()+seconds
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),2000)
    counts={day:collections.defaultdict(collections.Counter) for day in DAYS}
    coverage={day:collections.Counter() for day in DAYS}
    seen=chars=bad=0
    cut=as_of or datetime.now(timezone.utc)
    pair_cache={}
    raw_bytes=0
    key_cache={}
    clock_matrix=collections.Counter()
    key_sets=collections.defaultdict(set)
    proof_totals=collections.Counter()
    ledger_totals=collections.Counter()
    publication=publication_state(db)
    retry=retry_ambiguous(db)
    for started,finished,source,tree,otype,nout,rows in db.execute(SQL,(start.isoformat(),end.isoformat(),TARGET,TARGET)):
        seen+=1;chars+=len(rows or "")
        assert seen<=3000 and chars<=2*1024*1024 and clock.monotonic()<deadline
        stamp=instant(started);day=stamp.astimezone(TZ).date().isoformat();assert day in counts
        if otype!="array" or not isinstance(nout,int) or not 0<=nout<=128:
            bad+=1;continue
        items=json.loads(rows or "[]");assert isinstance(items,list) and len(items)<=nout
        for f,currency,identity_ok,stage,first,turn,read,recorded,etype,field,reason,asset_at,asset_hash_ok,nfields,key in items:
            f=f if f in FAMILIES else "UNCLASSIFIED"
            currency=currency if currency in FIELDS else "UNCLASSIFIED"
            c=counts[day][f];c["total"]+=1
            if ((source,tree)!=lineage[day] or identity_ok!=1 or
                (stage,first,turn,read)!=("QUOTE_READ",TARGET,"REJECTED","true") or currency not in FIELDS):
                label="OUTCOME_SCOPE_UNVERIFIED"
            elif etype in (None,"null"):
                label="SOURCE_EVIDENCE_ABSENT"
            elif (etype!="object" or nfields!=4 or field!=FIELDS[currency] or reason not in REASONS or asset_hash_ok!=1):
                label="SOURCE_EVIDENCE_INCOMPLETE_OR_INVALID"
            else:
                try:
                    # Asset read and final receipt must be inside this actual cycle.
                    if not stamp<=instant(asset_at)<=instant(recorded)<=instant(finished):
                        raise ValueError("CLOCK_OUTSIDE_CYCLE")
                except (ValueError,TypeError,OverflowError):
                    label="SOURCE_EVIDENCE_CLOCK_UNVERIFIED"
                else:label=reason
            c[label]+=1;coverage[day][label]+=1
            # Currency/source-field split, never ticker or raw provider hash.
            c[currency+"|"+label]+=1
            if label != "LINKS_ABSENT" or not valid_key(key,f,currency):
                p=identity_result("HISTORICAL_SCOPE_UNVERIFIED")
            else:
                k=tuple(key)
                if k not in key_cache:
                    pair=k[:2]
                    if pair not in pair_cache:
                        assert len(pair_cache)<770 and clock.monotonic()<deadline
                        pair_cache[pair]=catalog_rows(db,pair)
                        if pair_cache[pair] is not None:
                            raw_bytes += sum(len((r["metadata_json"] or "").encode()) for r in pair_cache[pair])
                            assert raw_bytes<=16*1024*1024
                    key_cache[k]=identity_proof(pair_cache[pair],k,cut,publication,retry)
                p=key_cache[k]
                key_sets["ALL"].add(k)
                key_sets[day].add(k)
            c["PPI|"+p["status"]]+=1
            c["PPI_LITERAL|"+p["literal"]]+=1
            c["PPI_FRESHNESS|"+p["freshness"]]+=1
            c["PPI_ALIAS|"+p["alias"]]+=1
            c["LEDGER|"+p["ledger"]]+=1
            c["SETTLEMENT|"+p["settlement"]]+=1
            proof_totals[p["status"]]+=1;ledger_totals[p["ledger"]]+=1
            # The current mutable metadata row is not a historical snapshot.
            relation=clock_relation(p,recorded)
            clock_matrix[relation]+=1
            c["PPI_CLOCK|"+relation]+=1
    rows=[]
    for day in DAYS:
        actual={f:c["total"] for f,c in counts[day].items() if c["total"]}
        rows.append({"session_date_art":day,"historical_source_sha":lineage[day][0],"historical_source_tree":lineage[day][1],
            "census_matches":actual==expected[day],"rejections":sum(actual.values()),"families":{f:dict(c) for f,c in counts[day].items()},
            "subcause_coverage":dict(coverage[day]),"subcause_verified":sum(coverage[day][r] for r in REASONS)})
    # Retention/missing telemetry must never silently look like zero rejects.
    baseline_expected=sum(sum(v.values()) for v in expected.values())
    matches=(bad==0 and all(r["census_matches"] for r in rows)
             and sum(proof_totals.values())==baseline_expected
             and all(r["subcause_coverage"].get("LINKS_ABSENT",0)==r["rejections"] for r in rows))
    return {"status":"OBSERVED" if matches else "NO_VERIFICADO",
            "scope":"PERSISTED_SCANNER_REJECTION_RECEIPTS_ONLY_NOT_CURRENT_PROVIDER_OR_EOD",
            "baseline_fine_rca_zip_sha256":BASELINE,"baseline_rejections":sum(sum(v.values()) for v in expected.values()),
            "scanner_census_matches":matches,"matching_candidate_cycles":seen,"invalid_candidate_cycles":bad,"days":rows,
            "historical_subcause_total":sum(r["subcause_verified"] for r in rows),
            "venue_baseline_zip_sha256":VENUE_BASELINE,
            "catalog_as_of_utc":cut.isoformat(),"catalog_publication_state":publication,
            "ppi_proof_by_rejection":dict(proof_totals),"candidate_ledger_by_rejection":dict(ledger_totals),
            "ppi_observation_clock_vs_historical_rejection":dict(clock_matrix),
            "distinct_historical_keys":{"total":len(key_sets["ALL"]),"per_day":{d:len(key_sets[d]) for d in DAYS}},
            "distinct_keys_by_current_proof":dict(collections.Counter(p["status"] for p in key_cache.values())),
            "ppi_proof_scope":"CURRENT_PERSISTED_PPI_IDENTITY_NOT_HISTORICAL_POINT_IN_TIME_OR_AUTHORIZATION",
            "settlement_limit":"REQUEST_CANDIDATE_DOES_NOT_ASSERT_PPI_TERM; NATIVE_SIGNATURE_NOT_READ; LIVE_IOL_T1/T0_REQUIRED",
            "query_only":True,"provider_requests":0,
            "real_orders_sent":0,"installed_source_sha256":verified_source,
            "proof_limit":"EXACT_PERSISTED_GATEWAY_FIELDS; IPC_PROOF_DIGEST_NOT_RETAINED_FOR_DOLLAR_VENUE; NO_RAW_ASSET",
            "cer_subtype":"NO_VERIFICADO_FROM_SCANNER_FAMILY_IDENTITY_AND_VENUE_RECEIPT"}

def main():
    from cg_paper_workspace import database_path
    source,tree,installed,phase=sys.argv[1:5]
    assert __debug__ and phase=="postdeploy"
    assert (source,tree,os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),"IOL_REST")
    assert instant(installed)<=datetime.now(timezone.utc)
    def deny(event,args):
        if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):
            raise RuntimeError("AUDIT_NETWORK_OR_PROCESS_DENIED")
    sys.addaudithook(deny)
    os.nice(8)
    def deadline(*args):raise TimeoutError("READ_ONLY_DEADLINE")
    signal.signal(signal.SIGALRM,deadline);signal.alarm(16)
    try:
        with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
            db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
            result=review(db)
        result.update(source_sha=source,source_tree=tree,phase=phase)
        print(json.dumps(result,sort_keys=True,allow_nan=False))
    finally:signal.alarm(0)
if __name__=="__main__":main()
