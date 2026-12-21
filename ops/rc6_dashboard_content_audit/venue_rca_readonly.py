"""Exact historical dollar-venue subcauses from the retained scanner outcomes.
No provider requests, no raw asset payload, symbol, hash or market data exported.
"""
import collections,hashlib,inspect,json,os,signal,sqlite3,sys,textwrap,time as clock
from datetime import date,datetime,time,timedelta,timezone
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
TZ=ZoneInfo("America/Argentina/Buenos_Aires")
SOURCE_SHA={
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
  (SELECT count(*) FROM json_each(j.value,'$.source_evidence'))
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
    actual={name:hashlib.sha256(textwrap.dedent(inspect.getsource(fn)).encode()).hexdigest()
            for name,fn in (("wire_currency",_wire_currency),("receipt_digest",_venue_rejection_digest),("dispatch_record",Dispatch.record))}
    assert actual==SOURCE_SHA
    return actual

def review(db,expected=EXPECTED,lineage=LINEAGE,seconds=12):
    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    verified_source=provenance()
    start=datetime(2026,12,16,tzinfo=TZ);end=datetime(2026,12,19,tzinfo=TZ)
    deadline=clock.monotonic()+seconds
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),2000)
    counts={day:collections.defaultdict(collections.Counter) for day in DAYS}
    coverage={day:collections.Counter() for day in DAYS}
    seen=chars=bad=0
    for started,finished,source,tree,otype,nout,rows in db.execute(SQL,(start.isoformat(),end.isoformat(),TARGET,TARGET)):
        seen+=1;chars+=len(rows or "")
        assert seen<=3000 and chars<=2*1024*1024 and clock.monotonic()<deadline
        stamp=instant(started);day=stamp.astimezone(TZ).date().isoformat();assert day in counts
        if otype!="array" or not isinstance(nout,int) or not 0<=nout<=128:
            bad+=1;continue
        items=json.loads(rows or "[]");assert isinstance(items,list) and len(items)<=nout
        for f,currency,identity_ok,stage,first,turn,read,recorded,etype,field,reason,asset_at,asset_hash_ok,nfields in items:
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
    rows=[]
    for day in DAYS:
        actual={f:c["total"] for f,c in counts[day].items() if c["total"]}
        rows.append({"session_date_art":day,"historical_source_sha":lineage[day][0],"historical_source_tree":lineage[day][1],
            "census_matches":actual==expected[day],"rejections":sum(actual.values()),"families":{f:dict(c) for f,c in counts[day].items()},
            "subcause_coverage":dict(coverage[day]),"subcause_verified":sum(coverage[day][r] for r in REASONS)})
    # Retention/missing telemetry must never silently look like zero rejects.
    matches=bad==0 and all(r["census_matches"] for r in rows)
    return {"status":"OBSERVED" if matches else "NO_VERIFICADO",
            "scope":"PERSISTED_SCANNER_REJECTION_RECEIPTS_ONLY_NOT_CURRENT_PROVIDER_OR_EOD",
            "baseline_fine_rca_zip_sha256":BASELINE,"baseline_rejections":sum(sum(v.values()) for v in expected.values()),
            "scanner_census_matches":matches,"matching_candidate_cycles":seen,"invalid_candidate_cycles":bad,"days":rows,
            "historical_subcause_total":sum(r["subcause_verified"] for r in rows),"query_only":True,"provider_requests":0,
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
