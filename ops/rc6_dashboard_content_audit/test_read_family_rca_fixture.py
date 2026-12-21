"""Minimal exact schema fixture, including absent fresh pairs, debt not conflated and zero books."""
import contextlib,io,json,os,sqlite3,sys,tempfile,types
from pathlib import Path
from unittest.mock import patch
from read_family_rca import OBSERVER,normalize_shadow_report
SHA="a"*40
TREE="b"*40
STAMP="2026-12-17T15:00:00+00:00"
INSTALL="2026-12-17T01:30:00+00:00"

def fixture(path, mismatch=False):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE observer_state(id,mode,real_orders_sent);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE universe_cycle_metrics(started_at,finished_at,detail);
        CREATE TABLE paper_caucion_cash_sweep_attempts(request_id,evaluated_at,status,code,result_json);
        CREATE TABLE paper_caucion_allocations(request_id,evaluated_at,paper_id);
        CREATE TABLE paper_cauciones(opened_at,settled_at,status);
        CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_at,source,event_type,detail);
        CREATE INDEX idx_shadow_event_type_at_jd ON paper_events(event_type,julianday(event_at));
        CREATE TABLE market_snapshots(source,observed_at,symbol,metadata_source,asset_class);
        CREATE INDEX idx_shadow_snapshot_observed_jd ON market_snapshots(julianday(observed_at));
        CREATE TABLE paper_future_positions(opened_at,closed_at,status);
        CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY,source,decided_at,decision_key,action,reason,features_json);
        CREATE INDEX idx_decision_hold_session ON paper_decisions(julianday(decided_at)) WHERE source='PRODUCTION_PAPER' AND action='HOLD';
        CREATE INDEX idx_paper_retrospective_intents ON paper_decisions(id) WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL');
        CREATE TABLE trade_gate_evaluations(decision_key UNIQUE,final_result,reason);
        """)
        scan={"source_sha":SHA,"source_tree":TREE,"selected":{"ETFS":2 if mismatch else 1,"OPCIONES":1,"BONOS":1},"outcomes":[
          {"request":["ETF1","ETFS","A-24HS"],"stage":"QUOTE_READ","reason":"IOL_LOCAL_ETF_QUANTITY_TERMS_NOT_MODELED","first_veto":"IOL_LOCAL_ETF_QUANTITY_TERMS_NOT_MODELED","scanner_turn":"REJECTED","read_started":True,"source_evidence":{"quantity_field":"minimum_quantity","quantity_condition":"NOT_UNIT","quantity_value":10,"asset_at":STAMP,"SECRET_BODY":"NEVER_EXPORT"}},
          {"request":["OPT1","OPCIONES","A-24HS"],"stage":"PAPER_ENTRY","reason":"PAPER_BROKER_CALLED","first_veto":"SIGNAL_WARMUP","signal_veto":"SIGNAL_WARMUP","scanner_turn":"ENTRY_EVALUATION","fresh_pair":True,"read_started":True,"action":"HOLD","decision_state":"RECORDED"},
          {"request":["TX28","BONOS","A-24HS"],"first_veto":"DO_NOT_INFER_CER"}]}
        db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?)",(STAMP,STAMP,"prefix "+json.dumps({"paper_family_scan":scan})))
        db.execute("INSERT INTO paper_caucion_cash_sweep_attempts VALUES(?,?,?,?,?)",("paper-caucion-cash-sweep:2026-12-17:ARS:v1",STAMP,"HOLD","IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS",json.dumps({"offer_rejections":["IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS"],"secret":"NEVER_EXPORT"})))
        db.execute("INSERT INTO paper_events VALUES(?,?,?,?,?)",(1,STAMP,"PRODUCTION_PAPER","A3_FUTURES_PAPER_SOURCE",json.dumps({"state":"A3_VISOR_BOOK_OR_STREAM_STALE","observed_contracts":[]})))
        db.execute("INSERT INTO paper_events VALUES(?,?,?,?,?)",(2,"2026-12-16T22:00:00+00:00","PRODUCTION_PAPER","A3_FUTURES_PAPER_SOURCE",json.dumps({"state":"OUTSIDE_FUTURES_PAPER_WINDOW","observed_contracts":[]})))
        lineage=json.dumps({"performance_lineage":{"git_sha":SHA,"candidate_tree_sha":TREE,"source_status":"FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED"},"raw":"NEVER_EXPORT"})
        db.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?)",(1,"PRODUCTION_PAPER",STAMP,"s:OPT1:OPCIONES:A-24HS:ARS:BYMA:t:HOLD","HOLD","Aprendiendo serie: 3/10 muestras",lineage))
        db.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?)",(2,"PRODUCTION_PAPER",STAMP,"s:DLR/DIC26:FUTUROS:INMEDIATA:ARS:A3:t:BUY","BUY","FUTURES_SIGNAL",lineage))
        db.execute("INSERT INTO trade_gate_evaluations VALUES(?,?,?)",("s:DLR/DIC26:FUTUROS:INMEDIATA:ARS:A3:t:BUY","BLOCKED","FUTURES_TOTAL_EXPOSURE_CAP"))
        db.execute("INSERT INTO market_snapshots VALUES(?,?,?,?,?)",("PRODUCTION_PAPER",STAMP,"DLR/DIC26","A3_VISOR_SEQUENCED","FUTUROS"))
def run(path):
    cg=types.ModuleType("cg_paper_workspace")
    cg.database_path=lambda:path
    output=io.StringIO()
    with patch.dict(sys.modules,{"cg_paper_workspace":cg}),patch.object(sys,"argv",["probe",SHA,TREE,"2026-12-17","2026-12-17",INSTALL]),patch.dict(os.environ,{"POROTA_BUILD_SHA":SHA,"POROTA_CANDIDATE_TREE_SHA":TREE,"POROTA_RC6_MARKET_PROVIDER":"IOL_REST"}),patch.object(os,"nice",lambda _:0),contextlib.redirect_stdout(output):
        exec(compile(OBSERVER,"observer-probe","exec"),{})
    raw=output.getvalue()
    assert "NEVER_EXPORT" not in raw and "DO_NOT_INFER_CER" not in raw
    return json.loads(raw)
def main():
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/"fixture.sqlite"
        fixture(path)
        before=path.read_bytes()
        out=run(path);row=out["days"][0]
        assert out["query_only"] is True and out["real_orders_sent"]==0
        assert all(row[k]["status"]=="OBSERVED" for k in ("scanner","cauciones","futuros","decisions")),row
        et=row["scanner"]["releases"][0]["families"]["ETFS"];opt=row["scanner"]["releases"][0]["families"]["OPCIONES"]
        assert et["fresh_pairs"]==0 and et["projected"]==1 and et["etf_quantity_witness"][0]["key"][4]=="10"
        assert opt["fresh_pairs"]==1 and opt["causes"][0]["key"][5]=="SIGNAL_WARMUP"
        assert row["cauciones"]["attempts"][0]["code"]=="IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS" and not row["cauciones"]["crossing_positions"]
        assert row["futuros"]["prior_transition_context_only"]["install_relation"]=="BEFORE_CURRENT_INSTALL"
        assert row["futuros"]["transitions"][0]["state"]=="A3_VISOR_BOOK_OR_STREAM_STALE"
        assert row["futuros"]["persisted_snapshots_by_symbol_source"][0]["count"]==1 and not row["futuros"]["crossing_positions"]
        assert any(v["key"][4]=="FUTURES_TOTAL_EXPOSURE_CAP" for v in row["decisions"]["counts"])
        assert path.read_bytes()==before
        bad=Path(d)/"bad.sqlite";fixture(bad,True)
        assert run(bad)["days"][0]["scanner"]["status"]=="NO_VERIFICADO"
    good={"state":"OBSERVED","source_sha":SHA,"source_tree":TREE,"rates_reconciled":True,
          "sample_independent":False,"real_orders_sent":0}
    assert normalize_shadow_report(json.dumps(good),SHA,TREE)["status"]=="OBSERVED"
    assert normalize_shadow_report(json.dumps({"state":"NO_VERIFICADO","real_orders_sent":0}),SHA,TREE)["status"]=="NO_VERIFICADO"
    for bad in (dict(good,status="NO_VERIFICADO"),dict(good,source_sha="0"*40),dict(good,real_orders_sent=1),
                dict(good,padding="x"*262144),dict(good,state=None),dict(good,rates_reconciled=False)):
        try: normalize_shadow_report(json.dumps(bad),SHA,TREE)
        except AssertionError: pass
        else: raise AssertionError("INVALID_SHADOW_REPORT_ACCEPTED")
    print("FIXTURE_PASS")
if __name__=="__main__": main()
