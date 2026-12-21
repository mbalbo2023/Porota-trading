import json,sqlite3,tempfile
from pathlib import Path
from datetime import datetime
from ppi_venue_census_readonly import review,DAYS,EXPECTED,LINEAGE,TARGET

CUT=datetime.fromisoformat("2026-12-20T20:00:00+00:00")
def fixture(path):
    with sqlite3.connect(path) as db:
        db.executescript("""CREATE TABLE observer_state(id,mode,real_orders_sent);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at,finished_at,detail);
        CREATE TABLE candidate_refresh_state(id,state,checked_at);
        INSERT INTO candidate_refresh_state VALUES(1,'COMPLETE','2026-12-20T19:59:00+00:00');
        CREATE TABLE financial_instrument_catalog(ticker,instrument_type,market,currency,settlement,settlement_source,description,last_seen_at,run_id,status,capability,metadata_json,PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
        CREATE TABLE candidate_identity_v2(ticker,instrument_type,market,currency,settlement,can_simulate,status,detail,checked_at,PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
        CREATE TABLE complementary_contract_retry(ticker,instrument_type,market,currency,settlement,reason);
        """)
        def record(key,case,**kwargs):
            t,f,m,c,term=key
            source=kwargs.get("source","REQUEST_CANDIDATE")
            seen=kwargs.get("seen","2026-12-15T20:00:00+00:00")
            status=kwargs.get("status","AVAILABLE")
            raw=dict(ticker=t,type=f,market=m,currency=c,_discovery_source="PPI_PRIMARY",private="NO_EXPORT_PRIVATE")
            if source=="PPI_FIELD":raw["settlement"]=term
            raw.update(kwargs.get("raw",{}))
            db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (*key,source,"FIXTURE",seen,"FIXTURE",status,"READY_PAPER_SPOT",json.dumps(raw)))
            if case!="MISSING_LEDGER":
                db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",
                    (*key,0,"STALE","PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED","2026-12-20T19:59:00+00:00"))
        cases=("FIVE","FOUR","MISSING","STALE","OLD","WRONG","ALIAS","GENERIC","RETRY","NONPRIMARY","MISSING_LEDGER","FUTURE")
        n=0
        for day in DAYS:
            outcomes=[]
            for f,count in EXPECTED[day].items():
                for i in range(count):
                    case=cases[i%len(cases)]
                    k=(f"SECRET_TICKER_{f}_{i}",f,"BYMA","USD_MEP" if i%2 else "USD_CCL","A-24HS")
                    if day==DAYS[0] or not db.execute("SELECT 1 FROM financial_instrument_catalog WHERE ticker=? AND instrument_type=?",k[:2]).fetchone():
                        # Missing keys must remain unobserved; insert all others once.
                        if case!="MISSING":
                            kw={}
                            if case=="FIVE":kw["source"]="PPI_FIELD"
                            if case=="STALE":kw["status"]="STALE"
                            if case=="OLD":kw["seen"]="2026-11-30T20:00:00+00:00"
                            if case=="WRONG":kw["raw"]={"currency":"USD"}
                            if case=="NONPRIMARY":kw.update(source="IOL_COMPLEMENTARY",raw={"_discovery_source":"IOL_COMPLEMENTARY"})
                            if case=="FUTURE":kw["seen"]="2026-12-21T20:00:00+00:00"
                            record(k,case,**kw)
                            if case=="ALIAS":record((*k[:3],"ARS",k[4]),case)
                            if case=="GENERIC":record((*k[:3],"USD",k[4]),case,source="IOL_COMPLEMENTARY",raw={"_discovery_source":"IOL_COMPLEMENTARY"})
                            if case=="RETRY":db.execute("INSERT INTO complementary_contract_retry VALUES(?,?,?,?,?,?)",(*k,"IDENTITY_AMBIGUOUS"))
                    outcomes.append({"request":[k[0],f,k[4]],"identity":list(k),"stage":"QUOTE_READ","reason":TARGET,"first_veto":TARGET,"scanner_turn":"REJECTED","read_started":True,
                    "at":day+"T15:00:03+00:00","source_evidence":{"venue_field":"dollar" if k[3]=="USD_MEP" else "cable","venue_reason":"LINKS_ABSENT","asset_at":day+"T15:00:02+00:00","asset_sha256":"a"*64}})
            for i in range(0,len(outcomes),40):
                n+=1
                data={"paper_family_scan":{"source_sha":LINEAGE[day][0],"source_tree":LINEAGE[day][1],"outcomes":outcomes[i:i+40]}}
                db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)",(n,day+"T15:00:00+00:00",day+"T15:00:04+00:00","prefix "+json.dumps(data)))
def run(path,expected=EXPECTED):
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True) as db:
        db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
        return review(db,expected=expected,as_of=CUT)
def main():
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/"test.sqlite";fixture(p);before=p.read_bytes()
        r=run(p)
        assert r["status"]=="OBSERVED" and r["baseline_rejections"]==770 and sum(r["ppi_proof_by_rejection"].values())==770,r
        proof=r["ppi_proof_by_rejection"]
        for expected in ("PPI_FIVE_LITERAL_FRESH_UNAMBIGUOUS","PPI_FOUR_LITERAL_FRESH_UNAMBIGUOUS","NO_EXACT_CATALOG_KEY","CATALOG_STALE","STALE_14D_LKG","PPI_LITERAL_MISMATCH","AMBIGUOUS","NON_PPI_PRIMARY","CLOCK_INVALID"):
            assert proof.get(expected,0)>0,(expected,proof)
        assert r["candidate_ledger_by_rejection"]["MISSING_EXACT_KEY"]>0
        assert r["ppi_observation_clock_vs_historical_rejection"]["CURRENT_PPI_OBSERVATION_LATER_THAN_REJECTION"]>0
        assert r["distinct_historical_keys"]["total"]<770
        data=json.dumps(r);assert all(x not in data for x in ("SECRET_TICKER_","NO_EXPORT_PRIVATE","a"*64))
        bad={d:dict(v) for d,v in EXPECTED.items()};bad[DAYS[0]]["ACCIONES"]+=1
        assert run(p,bad)["status"]=="NO_VERIFICADO"
        assert before==p.read_bytes()
    print("PPI_VENUE_CENSUS_FIXTURE_PASS: 770/770, literal 4/5, alias, generic, stale, missing, wrong, retry, ledger, temporal, no export, unchanged DB")
if __name__=="__main__":main()
