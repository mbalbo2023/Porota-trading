import ast, json, sqlite3, re, math
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from pathlib import Path
p=Path(__file__).parent
tree=ast.parse((p/'exit_causal_followup_311.py').read_text())
obs=ast.literal_eval(next(n.value for n in tree.body if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id=="OBSERVER"))
raw=ast.parse(obs)
# Extract only local helper defs/constants instead of entering the live probe.
names={"tag","t","finite","count","dt","settlement_tag","round_facts","sample_stats","exit_latency_facts","scanner_latency_facts"}
nodes=[n for n in raw.body if isinstance(n,ast.FunctionDef) and n.name in names or isinstance(n,ast.Assign) and any(isinstance(x,ast.Name) and x.id in ("HEX","EXIT_CHECKS") for x in n.targets)]
exec(compile(ast.Module(body=nodes,type_ignores=[]),'<helpers>','exec'))
D="0 errores de lectura de abiertas; round_seconds=5.852164; critical_cadence_seconds=5; provider=IOL_REST; open_positions=3; verified_books=3; budget_round=NO_VERIFICADO"
assert round_facts(D+"; failed_checks=DEADLINE","DEGRADED")["failed_checks"]==["DEADLINE"]
assert round_facts(D,"DEGRADED")["failed_checks"] is None
assert round_facts(D+"; failed_checks=DEADLINE,SCOPE_CHANGED","DEGRADED")["failed_checks"]==["DEADLINE","SCOPE_CHANGED"]
assert round_facts(D+"; failed_checks=DEADLINE,BOGUS","DEGRADED")["failed_checks"] is None
assert round_facts(D+"; failed_checks=DEADLINE,DEADLINE","DEGRADED")["failed_checks"] is None
assert round_facts(D.replace("5.852164","4.852164")+"; failed_checks=DEADLINE","DEGRADED")["failed_checks"] is None
ready=D.replace("5.852164","4.852164").replace("NO_VERIFICADO","COMPLETE")+"; iol_exit_proof="+"a"*64+":"+"b"*64+":123"
check=round_facts(ready,"READY")
assert check["failed_checks"]==[] and "aaa" not in json.dumps(check)
assert settlement_tag("A-24HS")=="A-24HS" and settlement_tag("T+1")=="T+1" and settlement_tag("unknown") is None
now=datetime(2026,12,21,19,5,42,tzinfo=timezone.utc)
installed=now-timedelta(minutes=20)
h="c"*64; sha="a"*40; tree="f"*40
clock=lambda seconds:(now+timedelta(seconds=seconds)).isoformat()
db=sqlite3.connect(':memory:')
db.executescript("""
  CREATE TABLE paper_events(id INTEGER PRIMARY KEY, event_at TEXT, source TEXT, event_type TEXT, paper_id TEXT, detail TEXT);
  CREATE INDEX idx_shadow_event_type_at_jd ON paper_events(event_type,julianday(event_at));
  CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY, source TEXT, observed_at TEXT, symbol TEXT, asset_class TEXT, market TEXT, currency TEXT, settlement TEXT, book_at TEXT, metadata_source TEXT, opening_block_reason TEXT);
  CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY, source TEXT, symbol TEXT, asset_class TEXT, market TEXT, currency TEXT, settlement TEXT);
  CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at TEXT,finished_at TEXT,detail TEXT);
""")
db.execute("INSERT INTO paper_positions VALUES('DO_NOT_EXPORT','PRODUCTION_PAPER','TEST','BONOS','BYMA','ARS','A-24HS')")
for i,depth_ms in enumerate((30,70,150),1):
 event,book,received=clock(-i),clock(-i-1),clock(-i-.1)
 db.execute("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?)",(i,"PRODUCTION_PAPER",received,"TEST","BONOS","BYMA","ARS","A-24HS",book,"IOL_REST","IOL_EXIT_OBSERVATION_ONLY"))
 r=dict(snapshot_id=i,reader="exit_reader",book_at=book,received_at=received,book_sha256=h,reads=[
   dict(endpoint="asset",asset_reused=True,wire_calls=0,rpc_elapsed_ms=5,received_at=clock(-100),generation=h,receipt_sha256=h),
   dict(endpoint="depth",asset_reused=False,wire_calls=1,rpc_elapsed_ms=depth_ms,received_at=received,generation=h,receipt_sha256=h)],
   writer_busy=i==3,writer_us=dict(acquire=110,execute=9),store_us=dict(connect=2,serialize=4,insert=120))
 db.execute("INSERT INTO paper_events VALUES(?,?,?,?,?,?)",(i,event,"PRODUCTION_PAPER","IOL_EXIT_BOOK_PERSISTED","DO_NOT_EXPORT",json.dumps(r)))
r=dict(paper_family_scan=dict(source_sha=sha,source_tree=tree),
       iol_capacity_cycle=dict(generation=h),
       iol_scan_timings_ms=dict(generation=h,measured_at=clock(-1),stages={"entry_work_ms":{"n":2,"total":150,"p95":90}}),
       iol_wire_usage=dict(latency_sample_count=7,latency_by_route_ms={"exit_reader/depth":dict(n=2,p50=30,p95=50),"collector/something_private":dict(n=5,p50=4,p95=6)}))
db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)",(1,clock(-3),clock(-1),"factibilidad="+json.dumps(r)))
db.commit();db.execute("PRAGMA query_only=ON");baseline=db.total_changes
res=exit_latency_facts(db,now,installed)
assert res["status"]=="OBSERVED" and res["valid"]==3 and res["writer_busy_count"]==1 and res["metrics"]["depth_rpc_ms"]["p99"]==150,res
assert "DO_NOT_EXPORT" not in json.dumps(res) and h not in json.dumps(res) and "received_at" not in res
assert exit_latency_facts(db,now,now)["status"]=="NO_VERIFICADO"
sc=scanner_latency_facts(db,now,installed,sha,tree);assert sc["status"]=="OBSERVED",sc
assert sc["cycles"][0]["routes_ms"]=={"exit_reader/depth":dict(n=2,p50=30,p95=50)}
assert h not in json.dumps(sc) and sha not in json.dumps(sc)
assert scanner_latency_facts(db,now,installed,"b"*40,tree)["status"]=="NO_VERIFICADO"
assert db.total_changes==baseline and db.execute("PRAGMA query_only").fetchone()==(1,)
db.execute("PRAGMA query_only=OFF")
db.execute("UPDATE paper_events SET detail='{}' WHERE id=2")
db.execute("PRAGMA query_only=ON")
res=exit_latency_facts(db,now,installed)
assert res["status"]=="NO_VERIFICADO" and res["invalid"]==1 and res["valid"]==2
print("PASS typed checks + clock/settlement/RO/indexed event cohort/invalid samples + scanner exact-release stage/route redaction")
