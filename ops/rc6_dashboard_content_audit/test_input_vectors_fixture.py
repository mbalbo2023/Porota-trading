import json,sqlite3,tempfile
from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
from input_vectors_readonly import review,digest
from be_paper_engine import D, ZERO

def create(path):
    db=sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE observer_state(id,mode,real_orders_sent);
      INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
      CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY,decision_key,score,decided_at,action,source);
      CREATE INDEX idx_paper_retrospective_intents ON paper_decisions(id) WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL');
      CREATE TABLE decision_evidence_snapshots(decision_key PRIMARY KEY,payload_json,payload_sha256);
      CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,source,observed_at,symbol,asset_class,settlement,currency,market,last,bid,ask,bid_size,ask_size,book_at,trade_at,last_kind,metadata_source,opening_block_reason,contract_json,iol_trade_evidence);
      CREATE INDEX idx_snapshot_trade_window ON market_snapshots(symbol,asset_class,settlement,currency,market,julianday(trade_at),julianday(substr(trade_at,1,10)),id) WHERE trade_at IS NOT NULL;
    """)
    at="2026-12-16T15:00:00+00:00";end=datetime.fromisoformat(at)
    q={"symbol":"FIXTURE","asset_class":"ACCIONES","settlement":"A-24HS","currency":"ARS","market":"BYMA",
        "observed_at":at,"book_at":at,"trade_at":at,"last_kind":"TRADE","metadata_source":"IOL_REST",
        "last":"108","bid":"107.99","ask":"108","bid_size":"100","ask_size":"100","financial_contract":None,
        "iol_trade_evidence":{"identity":["FIXTURE","ACCIONES","BYMA","ARS","A-24HS"],"trade_at":at,"received_at":at,"quote_received_at":at,
                              "price":"108","shares":"7","gateway_generation":"a"*64,"PRIVATE_DO_NOT_EMIT":"SENSITIVE_FIXTURE"}}
    keys=("symbol","asset_class","settlement","currency","market")
    obs=[{**{k:q[k] for k in keys},"price":str(101+i),**{k:(end-timedelta(minutes=7-i)).isoformat() for k in ("source_at","received_at","known_at")}} for i in range(8)]
    momentum=(D(107)/(sum([D(x["price"]) for x in obs],ZERO)/D(8))-1)
    spread=D(q["ask"])/D(q["bid"])-1
    score=max(ZERO,min(D(1),D("0.5")+momentum*D(40)-spread*D(10)))
    detail={"entry_signal_inputs":{"schema":"rc6.native-entry-signal-input.v1","price_sample_status":"NATIVE_EXACT_VECTOR","price_samples":obs,
           "samples":8,"available_at":at,"momentum":str(momentum),"spread":str(spread),
           "temporal_contract":{"temporal_ready":True,"reason_code":"SIGNAL_TEMPORAL_READY","maximum_gap_seconds":120,"minimum_samples":8}},
           "paper_threshold":"0.55"}
    key="strategy:FIXTURE:ACCIONES:A-24HS:ARS:BYMA:1"
    snap={"schema":"rc6.decision-inputs.v1","decision_key":key,"runtime":{"source":"PRODUCTION_PAPER","real_money_authorized":False},
           "quote_used":q,"inputs_used":detail}
    raw=json.dumps(snap,sort_keys=True)
    db.execute("INSERT INTO paper_decisions VALUES(1,?,?,?,'BUY','PRODUCTION_PAPER')",(key,str(score),at))
    db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?)",(key,raw,digest(raw)))
    db.execute("INSERT INTO market_snapshots VALUES(1,'PRODUCTION_PAPER',"+",".join("?" for _ in range(18))+")",
       (*[q[k] for k in ("observed_at","symbol","asset_class","settlement","currency","market","last","bid","ask","bid_size","ask_size","book_at","trade_at","last_kind","metadata_source")],"",None,json.dumps(q["iol_trade_evidence"])))
    db.commit();db.close()
    return key,raw

def run(path):
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True) as conn:
        conn.row_factory=sqlite3.Row;conn.execute("PRAGMA query_only=ON");conn.execute("BEGIN")
        return review(conn,expected=(1,0,0))
def main():
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"isolated.sqlite"
        key,raw=create(path)
        before=path.read_bytes();report=run(path);after=path.read_bytes()
        assert before==after and "SENSITIVE_FIXTURE" not in json.dumps(report)
        c=report["days"][0]["families"]["ACCIONES"]
        assert c["INGRESS_MARKET_PROOF_PASS"]==c["SIGNAL_SCORE_AND_TEMPORAL_EXACT"]==1,c
        assert c["GATEWAY_REST_VS_WS_MATCH_UNREPLAYABLE_NO_INDEPENDENT_REST_SHARES"]==1
        with sqlite3.connect(path) as db:db.execute("UPDATE decision_evidence_snapshots SET payload_sha256='bad'")
        c=run(path)["days"][0]["families"]["ACCIONES"]
        assert c.get("SIGNAL_SCORE_AND_TEMPORAL_EXACT",0)==0 and c["EXACT_INPUT_LINK_OR_SCHEMA_UNVERIFIED"]==1
        with sqlite3.connect(path) as db:
            db.execute("UPDATE decision_evidence_snapshots SET payload_sha256=?",(digest(raw),))
            db.execute("UPDATE market_snapshots SET last='999'")
        c=run(path)["days"][0]["families"]["ACCIONES"]
        assert c["NATIVE_MARKET_SNAPSHOT_LINK_MISMATCH"]==1
    print("INPUT_VECTOR_FIXTURE_PASS")
if __name__=="__main__":main()
