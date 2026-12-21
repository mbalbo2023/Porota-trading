import json,sqlite3,tempfile
from pathlib import Path
from venue_rca_readonly import review,DAYS,LINEAGE,TARGET,REASONS

def setup(path):
    with sqlite3.connect(path) as c:
        c.executescript("""CREATE TABLE observer_state(id,mode,real_orders_sent);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at,finished_at,detail);
        """)
        outcomes=[]
        for i,reason in enumerate(REASONS):
            f="CEDEARS";currency="USD_MEP" if i%2==0 else "USD_CCL";ticker="PRIVATE_TICKER"+str(i)
            outcomes.append({"request":[ticker,f,"A-24HS"],"identity":[ticker,f,"BYMA",currency,"A-24HS"],
               "stage":"QUOTE_READ","reason":TARGET,"first_veto":TARGET,"scanner_turn":"REJECTED","read_started":True,
               "at":"2026-12-16T15:00:03+00:00","source_evidence":{"venue_field":"dollar" if currency=="USD_MEP" else "cable",
                 "venue_reason":reason,"asset_at":"2026-12-16T15:00:02+00:00","asset_sha256":"a"*64}})
        missing=dict(outcomes[0]);missing.pop("source_evidence");outcomes.append(missing)
        bad=dict(outcomes[0],source_evidence={**outcomes[0]["source_evidence"],"secret":"MUST_NOT_EXPORT"});outcomes.append(bad)
        clock=dict(outcomes[0],source_evidence={**outcomes[0]["source_evidence"],"asset_at":"2026-12-16T14:00:00+00:00"});outcomes.append(clock)
        # Relevant reason in a non-outcome must not inflate the census.
        other=dict(outcomes[0],reason="IOL_TRADE_QUOTE_MISMATCH");outcomes.append(other)
        data={"paper_family_scan":{"source_sha":LINEAGE[DAYS[0]][0],"source_tree":LINEAGE[DAYS[0]][1],"outcomes":outcomes}}
        c.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)",(1,"2026-12-16T15:00:00+00:00","2026-12-16T15:00:04+00:00","prefix "+json.dumps(data)))
        # Outside the selected dates must never be considered.
        c.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)",(2,"2026-12-19T15:00:00+00:00","2026-12-19T15:00:04+00:00","prefix "+json.dumps(data)))
def run(path,expected):
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True) as db:
        db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
        return review(db,expected=expected)
def main():
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"test.sqlite";setup(path);before=path.read_bytes()
        expected={DAYS[0]:{"CEDEARS":8},DAYS[1]:{},DAYS[2]:{}}
        r=run(path,expected);assert r["status"]=="OBSERVED",r
        c=r["days"][0]["subcause_coverage"]
        assert all(c[k]==1 for k in REASONS) and c["SOURCE_EVIDENCE_ABSENT"]==c["SOURCE_EVIDENCE_INCOMPLETE_OR_INVALID"]==c["SOURCE_EVIDENCE_CLOCK_UNVERIFIED"]==1,c
        assert r["days"][0]["subcause_verified"]==5 and r["days"][0]["rejections"]==8
        assert "PRIVATE_TICKER" not in json.dumps(r) and "MUST_NOT_EXPORT" not in json.dumps(r) and "a"*64 not in json.dumps(r)
        expected[DAYS[0]]["CEDEARS"]=9
        assert run(path,expected)["status"]=="NO_VERIFICADO"
        assert before==path.read_bytes()
    print("VENUE_RCA_FIXTURE_PASS")
if __name__=="__main__":main()
