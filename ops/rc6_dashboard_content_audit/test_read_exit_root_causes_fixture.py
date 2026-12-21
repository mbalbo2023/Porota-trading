"""Exact bounded diagnostic projection; validate parser classes and no raw export."""
import contextlib,io,json,os,sqlite3,sys,tempfile,types
from pathlib import Path
from unittest.mock import patch
from read_exit_root_causes import OBSERVER,reconcile
SHA="a"*40;TREE="b"*40
ROUND="0 errores de lectura de abiertas; round_seconds=6.000000; critical_cadence_seconds=5; provider=IOL_REST; open_positions=2; verified_books=2; budget_round=NO_VERIFICADO"
def fixture(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE observer_state(id,mode,real_orders_sent);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY,source,decided_at,decision_key,action,reason,features_json);
        CREATE INDEX idx_decision_hold_session ON paper_decisions(julianday(decided_at)) WHERE source='PRODUCTION_PAPER' AND action='HOLD';
        CREATE INDEX idx_paper_retrospective_intents ON paper_decisions(id) WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL');
        CREATE TABLE trade_gate_evaluations(decision_key UNIQUE,final_result,reason,detail_json);
        CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_at,source,event_type,detail);
        CREATE INDEX idx_shadow_event_type_at_jd ON paper_events(event_type,julianday(event_at));
        CREATE TABLE universe_cycle_metrics(started_at,detail);
        """)
        for day in (16,17,18):
            t=f"2026-12-{day}T14:00:00+00:00"
            good=json.dumps({"exit_admission":{"evaluated_at":t,"reader_heartbeat_at":t,"reader_state":"DEGRADED","reader_detail":ROUND,"reason":"EXIT_READER_UNAVAILABLE","locked":False},"secret":"MUST_NOT_EXPORT"})
            k=f"s:DLR/DIC26:FUTUROS:INMEDIATA:ARS:A3:{day}"
            db.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?)",(day,"PRODUCTION_PAPER",t,k,"HOLD","EXIT_READER_UNAVAILABLE",good))
            k=f"s:AAA:ACCIONES:A-24HS:ARS:BYMA:{day}"
            db.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?)",(100+day,"PRODUCTION_PAPER",t,k,"BUY","TEST_CANDIDATE","{}"))
            db.execute("INSERT INTO trade_gate_evaluations VALUES(?,?,?,?)",(k,"BLOCKED","EXIT_READER_UNAVAILABLE",good))
            db.execute("INSERT INTO paper_events VALUES(?,?,?,?,?)",(day,t,"PRODUCTION_PAPER","EXIT_BOOK_ERROR","HIDDEN_SYMBOL: OperationalError;stage=PERSIST_QUOTE;sqlite=SQLITE_BUSY;elapsed_ms=20.1"))
            payload={"iol_trade_coverage":{"trade_latency":{"distinct_frames":50,"age_over_120_seconds":4,"event_to_socket_ms":{"p50":200,"p95":500},"json_decode_ms":{"p50":0.1,"p95":0.3},"socket_to_callback_ms":{"p50":1,"p95":4}}}}
            db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?)",(t,"prefix "+json.dumps(payload)))
def main():
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"db.sqlite";fixture(path);before=path.read_bytes();cg=types.ModuleType("cg_paper_workspace");cg.database_path=lambda:path
        buf=io.StringIO();scope={}
        with patch.dict(sys.modules,{"cg_paper_workspace":cg}),patch.object(sys,"argv",["probe",SHA,TREE]),patch.dict(os.environ,{"POROTA_BUILD_SHA":SHA,"POROTA_CANDIDATE_TREE_SHA":TREE,"POROTA_RC6_MARKET_PROVIDER":"IOL_REST"}),patch.object(os,"nice",lambda _:0),contextlib.redirect_stdout(buf):
            exec(compile(OBSERVER,"exit","exec"),scope)
        text=buf.getvalue();assert "MUST_NOT_EXPORT" not in text and "HIDDEN_SYMBOL" not in text and "errores de lectura" not in text
        result=json.loads(text)
        for d in result["days"]:
            assert all(d[k]["status"]=="OBSERVED" for k in ("exit_decisions","exit_book_events","trade_latency")),d
            assert d["exit_decisions"]["scope_counts"]=={"FUTUROS_HOLD":1,"SPOT_BUY_BLOCKED":1}
            assert len(d["exit_decisions"]["rounds"])==1 and d["exit_decisions"]["rounds"][0]["decision_count"]==2
            assert d["exit_decisions"]["rounds"][0]["cause"]=="DEADLINE"
            assert d["exit_book_events"]["by_stage_exception_sqlite_iol"][0]["key"]==["PERSIST_QUOTE","OperationalError","SQLITE_BUSY",None]
            assert d["trade_latency"]["last_valid_snapshot"]["event_to_socket_ms.p95"]==500
        c=scope["classify"]
        assert c(ROUND.replace("6.000000","4.000000"))["cause"]=="PORTFOLIO_OWNER_OR_OTHER_READY_PREDICATE_UNRESOLVED"
        assert c(ROUND.replace("0 errores","1 errores").replace("verified_books=2","verified_books=1"))["cause"]=="DEADLINE+FAILED_READS+COVERAGE_MISMATCH"
        assert c("SQLite contention; reintento acotado, sin fill ni orden")["cause"]=="SQLITE_CONTENTION_EXPLICIT"
        assert c("RAW SECRET")["cause"]=="READER_DETAIL_UNCLASSIFIED"
        assert c(ROUND.replace("NO_VERIFICADO","COMPLETE"))["cause"]=="DEGRADED_DETAIL_CONTRADICTORY"
        expected={d["session_date_art"]:{"FUTUROS_HOLD":1,"SPOT_BUY_BLOCKED":1} for d in result["days"]}
        assert reconcile(result,expected)
        expected["2026-12-17"]["FUTUROS_HOLD"]=2
        assert not reconcile(result,expected) and path.read_bytes()==before
    print("EXIT_ROOT_CAUSE_FIXTURE_PASS")
if __name__=="__main__":main()
