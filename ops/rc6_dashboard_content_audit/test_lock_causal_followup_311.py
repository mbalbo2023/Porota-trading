import ast,sys,subprocess,sqlite3,tempfile,os,json,re,time,io,contextlib,types
from datetime import datetime,timezone
from pathlib import Path
p=Path(__file__).parent
src=p.joinpath("lock_causal_followup_311.py").read_text()
# Do not run host wrapper or live product code: extract the bounded pure helpers only.
helper=src.split("import os,stat,time,math\n",1)[1].split("def host():",1)[0]
exec("import os,stat,time,math\n"+helper)
key=(1,10,888)
raw=b"1: POSIX ADVISORY WRITE 123 01:0a:888 120 120\n2: POSIX ADVISORY READ 321 01:0a:888 128 128\n3: -> POSIX ADVISORY WRITE 777 01:0a:888 120 120\n4: POSIX ADVISORY WRITE 900 01:0a:999 120 120\n"
assert parse_shm_locks(raw,key)==[(123,"WRITE",120,120),(321,"READ",128,128)]
assert allowed_role(["/usr/local/bin/python3.11","/app/bv_paper_runtime.py","--candle-worker"])=="CANDLE"
assert allowed_role(["python","/app/bf_production_paper_observer.py"])=="SCANNER"
assert allowed_role(["python","/tmp/bv_paper_runtime.py","--candle-worker"])=="UNKNOWN"
assert allowed_role(["python","/app/bf_production_paper_observer.py","secret"])=="UNKNOWN"
LOCK_DURATION_SECONDS=.75
with tempfile.TemporaryDirectory() as d:
 dbpath=Path(d)/"test.db"
 db=sqlite3.connect(dbpath);db.execute("PRAGMA journal_mode=WAL")
 db.executescript("""
 CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);
 INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
 CREATE TABLE candle_series(series_id TEXT PRIMARY KEY,identity_json TEXT);
 CREATE TABLE candle_dirty(series_id TEXT NOT NULL,bar_start TEXT NOT NULL,bar_end TEXT NOT NULL,PRIMARY KEY(series_id,bar_start));
 INSERT INTO candle_dirty VALUES('fixture','2020-01-01','2020-01-02');
 """);db.commit()
 child=subprocess.Popen([sys.executable,"-c","import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('BEGIN IMMEDIATE'); print('LOCKED',flush=True); sys.stdin.readline(); c.rollback()",str(dbpath)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
 try:
  assert child.stdout.readline().strip()=="LOCKED"
  census=lock_census(dbpath.with_name("test.db-shm"),os.getpid())
  assert census["status"]=="OBSERVED",census
  assert census["samples_writer_seen"]>=1 and census["unknown_role_samples"]>=1,census
  assert set(census["writer_role_counts"])=={"UNKNOWN"}
  assert census["samples"]<=80 and census["elapsed_s"]<1
  txt=json.dumps(census)
  assert "cmdline" not in txt and "/tmp/" not in txt and '"pid"' not in txt
 finally:
  child.stdin.write("release\n");child.stdin.flush();child.wait(timeout=3)
 # Same helper with missing path or unknown shm returns no proof.
 assert lock_census(Path(d)/"missing",os.getpid())["status"]=="NO_VERIFICADO"
 # Execute exact candle observer against local temporary schema through read-only URI.
 cfg=types.ModuleType("cg_paper_workspace");cfg.database_path=lambda:dbpath
 sys.modules["cg_paper_workspace"]=cfg
 os.environ.update(EXECUTION_MODE="SIMULATION",REAL_ORDER_CAPABILITY="BLOCKED",POROTA_BUILD_SHA="a"*40,POROTA_CANDIDATE_TREE_SHA="b"*40)
 sys.argv=["fixture","a"*40,"b"*40,"unused","postdeploy"]
 obs=ast.literal_eval(next(n.value for n in ast.parse(src).body if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id=="OBSERVER"))
 before=db.total_changes
 out=io.StringIO()
 with contextlib.redirect_stdout(out):exec(compile(obs,"<fixture>","exec"),{})
 res=json.loads(out.getvalue())
 assert res["status"]=="OBSERVED" and res["total"]=={"state":"OBSERVED","count":1,"capped":False,"limit":1000}
 assert res["due"]["count"]==1 and db.total_changes==before
 assert any("SCAN" in q for q in res["plans"]["due_order"]) or any("TEMP B-TREE" in q for q in res["plans"]["due_order"])
 db.close()
print("PASS: exact inode/range parser, blocked/other inode filtered, allowlist unknown, isolated WAL ownership sample, no raw process data, exact read-only candle index/plan and limited counts")
