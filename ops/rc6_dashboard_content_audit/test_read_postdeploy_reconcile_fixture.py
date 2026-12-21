"""Fixture: exact historic ledger projection, gate clocks, current cap and fail closed."""
import contextlib,hashlib,io,json,os,sqlite3,sys,tempfile
from pathlib import Path
from unittest.mock import patch
from read_postdeploy_reconcile import OBSERVER,BASELINE,BASELINE_ZIP_SHA256,compare_baseline
import cg_paper_workspace
import rc6_fund_paper_runtime
SHA="a"*40;TREE="b"*40;OLD="c"*40;OLD_TREE="d"*40
PROOF="FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED"
INSTALL="2026-12-20T22:30:00+00:00"

def fixture(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE observer_state(id,mode,real_orders_sent);
        CREATE TABLE universe_cycle_metrics(started_at,detail);
        CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_at,source,event_type,detail);
        CREATE INDEX idx_shadow_event_type_at_jd ON paper_events(event_type,julianday(event_at));
        CREATE TABLE paper_caucion_cash_sweep_attempts(request_id,evaluated_at,status,code,result_json);
        CREATE TABLE paper_caucion_allocations(request_id);
        CREATE TABLE paper_cauciones(opened_at,settled_at);
        
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE paper_positions(symbol,asset_class,settlement,currency,market,paper_id,opened_at,closed_at,status,close_reason,net_pnl,entry_cost,exit_cost,features_json,source);
        CREATE TABLE paper_fills(paper_id,filled_at,side,quantity,price,costs,slippage,source);
        CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY,source,decided_at,decision_key,action,reason,features_json);
        CREATE INDEX idx_decision_hold_session ON paper_decisions(julianday(decided_at)) WHERE source='PRODUCTION_PAPER' AND action='HOLD';
        CREATE INDEX idx_paper_retrospective_intents ON paper_decisions(id) WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL');
        CREATE TABLE trade_gate_evaluations(decision_key,final_result,reason,detail_json);
        CREATE TABLE paper_future_positions(status);
        CREATE TABLE paper_family_lifecycle(lifecycle_id,family,state,instrument,currency);
        CREATE TABLE paper_family_lifecycle_events(lifecycle_id,family,from_state,to_state,occurred_at,amount);
        INSERT INTO paper_family_lifecycle VALUES('f1','FCI','ACTIVE','FUND1','ARS'),('f2','FCI','REDEEMED','FUND2','ARS');
        INSERT INTO paper_family_lifecycle_events VALUES('f1','FCI',NULL,'SUBSCRIBE','2026-12-16T12:00:00+00:00','-100'),
        ('f2','FCI',NULL,'SUBSCRIBE','2026-12-16T12:00:00+00:00','-100'),('f2','FCI','REDEEMING','REDEEMED','2026-12-18T12:00:00+00:00','101');
        """)
        for day in (16,17,18):
            a=f"2026-12-{day}T14:00:00+00:00";b=f"2026-12-{day}T15:00:00+00:00";ref=f"p{day}"
            outcome={"request":["MERV","ETFS","A-24HS"],"stage":"QUOTE_READ","reason":"IOL_TRADE_QUOTE_MISMATCH","first_veto":"IOL_TRADE_QUOTE_MISMATCH","scanner_turn":"REJECTED","read_started":True,
                "source_evidence":{"before_trade_at":a,"before_received_at":a,"quote_started_at":a,"after_trade_at":b,"after_received_at":b,"quote_received_at":b,"secret":"DO_NOT_EXPORT"}}
            db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?)",(a,"prefix "+json.dumps({"paper_family_scan":{"source_sha":OLD,"source_tree":OLD_TREE,"selected":{"ETFS":1},"outcomes":[outcome]}})))
            db.execute("INSERT INTO paper_caucion_cash_sweep_attempts VALUES(?,?,?,?,?)",(f"paper-caucion-cash-sweep:2026-12-{day}:ARS:v1",a,"HOLD","IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS",json.dumps({"offer_rejections":["IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS"]})))
            db.execute("INSERT INTO paper_events VALUES(?,?,?,?,?)",(day,a,"PRODUCTION_PAPER","FCI_PAPER_TICK",json.dumps({"state":"HOLD","code":"FCI_NO_SIGNAL","release":{"source_sha":OLD}})))
            feature=json.dumps({"performance_lineage":{"git_sha":OLD,"candidate_tree_sha":OLD_TREE,"source_status":PROOF},"RAW_SECRET":"DO_NOT_EXPORT"})
            db.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",("MERV","ETFS","A-24HS","ARS","BYMA",ref,a,b,"CLOSED","MARKET_EXIT","-1.01","0.50","0.51",feature,"PRODUCTION_PAPER"))
            db.executemany("INSERT INTO paper_fills VALUES(?,?,?,?,?,?,?,?)",[(ref,a,"BUY_SIMULATED","2","10.00","0.50","0.02","PRODUCTION_PAPER"),(ref,b,"SELL_SIMULATED","1","10.00","0.25","0.02","PRODUCTION_PAPER"),(ref,b,"SELL_SIMULATED","1","10.00","0.26","0.02","PRODUCTION_PAPER")])
            key=f"s:MERV:ETFS:A-24HS:ARS:BYMA:{day}"
            db.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?)",(day,"PRODUCTION_PAPER",a,key,"BUY","TEST_CANDIDATE",feature))
            detail=json.dumps({"exit_admission":{"evaluated_at":a,"reason":"READY","locked":True,"supervisor_state":"RUNNING","supervisor_heartbeat_at":a,"supervisor_age_us":0,"reader_state":"READY","reader_heartbeat_at":a,"reader_age_us":0,"reader_detail":"DO_NOT_EXPORT"}})
            db.execute("INSERT INTO trade_gate_evaluations VALUES(?,?,?,?)",(key,"OPENED_SIMULATED","PAPER_SIMULATED_BUY",detail))
def execute(path,phase,override=None):
    raw=io.StringIO()
    env={"POROTA_BUILD_SHA":SHA,"POROTA_CANDIDATE_TREE_SHA":TREE,"POROTA_RC6_MARKET_PROVIDER":"IOL_REST","PAPER_RISK_PER_TRADE":"0.002","PAPER_DAILY_SOFT_STOP_PCT":"2.0","MAX_DAILY_LOSS_PCT":"2.5","PAPER_EMERGENCY_MAX_OPEN_POSITIONS":"AUTO"}
    def native_fixture(db,key,now):
        return {"state":"ACTIVE" if key=="f1" else "REDEEMED","entry":{"symbol":"FUND1" if key=="f1" else "FUND2"},"paid":"100","realized":"1"}
    with patch.object(rc6_fund_paper_runtime,"validate_native_lifecycle",native_fixture),patch.object(cg_paper_workspace,"database_path",lambda:path),patch.dict(os.environ,env),patch.object(os,"nice",lambda _:0),patch.object(sys,"argv",["probe",SHA,TREE,INSTALL,phase]),contextlib.redirect_stdout(raw):
        os.environ.pop("POROTA_IOL_SHADOW_ROOT",None)
        if override is not None:os.environ["POROTA_IOL_SHADOW_ROOT"]=str(override)
        exec(compile(OBSERVER,"historical","exec"),{})
    assert "DO_NOT_EXPORT" not in raw.getvalue()
    return json.loads(raw.getvalue())
def receipt(path,days,*,term_count=1,authority=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps({"schema":"rc6-iol-family-reference-v1","source":"IOL_REST","decision_effect":"OBSERVE_ONLY","real_money_authorized":False,
        "caucion_observations":{"ARS":{"currency":"ARS","side":"COLOCADORA","entry_authority":authority,
         "cycle_at":"2026-12-18T19:30:00+00:00","status":"REST_NO_REPO_BOOK","terms":[{"term_days":days,"status":"TENOR_NOT_FOUND","checked_at":"2026-12-18T19:30:01+00:00"}]*term_count}}}))
def main():
    assert len(BASELINE_ZIP_SHA256)==64 and sum(v["closed"] for v in BASELINE.values())==129 and sum(v["fills"] for v in BASELINE.values())==264
    phase="baseline_diagnostic" if "--baseline" in sys.argv else "postdeploy"
    capstatus="NOT_REQUESTED_BASELINE_DIAGNOSTIC" if phase=="baseline_diagnostic" else "OBSERVED"
    assert compare_baseline({"status":"OBSERVED","phase":phase,"real_orders_sent":0,"days":[{"session_date_art":day,"ledger":{"status":"OBSERVED","census":v},"causal_buy_gate":{"status":"OBSERVED"},"family_scanner_rca":{"status":"OBSERVED"},"independent_family_rca":{"status":"OBSERVED"}} for day,v in BASELINE.items()],"installed_cap_guard":{"status":capstatus},"fci_current_accounting":{"status":"OBSERVED"}},phase=phase)
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"data"/"paper"/"db.sqlite";path.parent.mkdir(parents=True)
        fixture(path);before=path.read_bytes()
        default=path.parent.parent/"market"/"iol_family_reference_latest.json"
        override=Path(tmp)/"explicit"/"iol_family_reference_latest.json"
        receipt(default,1);receipt(override,7)
        result=execute(path,phase);result["status"]="OBSERVED"
        assert result["caucion_latest_per_tenor"]["reference_path_basis"]=="DATABASE_SIBLING_MARKET"
        explicit=execute(path,phase,override.parent)["caucion_latest_per_tenor"]
        assert explicit["reference_path_basis"]=="CONFIGURED_ROOT" and explicit["terms"][0]["term_days"]==7
        assert explicit["scope"]=="LATEST_OVERWRITABLE_CACHE_NOT_ALL_HISTORICAL_ATTEMPTS"
        # Configured-but-missing must not borrow the otherwise valid fallback.
        assert execute(path,phase,Path(tmp)/"missing")["caucion_latest_per_tenor"]["error"]=="FileNotFoundError"
        receipt(override,7,term_count=65)
        assert execute(path,phase,override.parent)["caucion_latest_per_tenor"]["status"]=="NO_VERIFICADO"
        receipt(override,7,authority=True)
        assert execute(path,phase,override.parent)["caucion_latest_per_tenor"]["status"]=="NO_VERIFICADO"
        with override.open("wb") as fd:fd.truncate(8*1024*1024+1)
        assert execute(path,phase,override.parent)["caucion_latest_per_tenor"]["status"]=="NO_VERIFICADO"
        override.unlink();override.symlink_to(default)
        assert execute(path,phase,override.parent)["caucion_latest_per_tenor"]["status"]=="NO_VERIFICADO"
        for day in result["days"]:
            assert day["ledger"]["status"]=="OBSERVED",day["ledger"]
            s=day["ledger"]["census"]
            assert (s["positions"],s["fills"],s["closed"],s["fees"],s["net"])==(1,3,1,"1.01","-1.01")
            assert day["causal_buy_gate"]["clock_receipts"][0]["locked"] is True
            assert day["family_scanner_rca"]["status"]=="OBSERVED",day["family_scanner_rca"]
            clocks=day["family_scanner_rca"]["releases"][0]["families"]["ETFS"]["clock_receipts"]
            assert clocks=={"mismatch_total":1,"all_six":1,"trade_crossed_rest_window":1},clocks
            assert day["independent_family_rca"]["status"]=="OBSERVED",day["independent_family_rca"]
            assert day["independent_family_rca"]["caucion"]["attempts"][0]["code"]=="IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS"
        cap=result["installed_cap_guard"];assert cap["status"]==capstatus,cap
        if phase=="postdeploy":
            assert cap["cap"]==10 and cap["global_count"]==1 and cap["current_fci_count"]==1 and cap["synthetic_boundary"]["at_cap"]=="EMERGENCY_POSITION_CAP"
        assert result["caucion_latest_per_tenor"]["terms"][0]["term_days"]==1
        assert result["fci_current_accounting"]["funds"][1]["realized"]=="1"
        expected={day["session_date_art"]:day["ledger"]["census"].copy() for day in result["days"]}
        assert compare_baseline(result,expected,phase=phase)
        expected["2026-12-17"]["fills_digest"]="0"*64
        assert not compare_baseline(result,expected,phase=phase)
        assert path.read_bytes()==before
    print("POSTDEPLOY_FIXTURE_PASS")
if __name__=="__main__":main()
