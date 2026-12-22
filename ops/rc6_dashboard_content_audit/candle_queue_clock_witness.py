"""Historical clock witness for eight overdue 16:50 bars; no current certification."""
import json, os, re, sys
from pathlib import Path
SOURCE="6c263a3120b958101cebf12ae6925ed6e1adbe08"
TREE="a41a1b5d0b354a46dec015420d567a0014755863"
PRODUCT="18a86961b29a9918a012789b88f42b8c7dd13545"
IMAGE="sha256:9b1a09079dd323f7cc93c831e69f5d883cafe3b74d6eb76673d3f5b8781c3a1b"
ATTEMPT="50937859294-1"
BODY=r'''
import json, os, stat, time, sqlite3, hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from cg_paper_workspace import database_path
from scripts.rc6_candle_inmarket_evidence import journal_evidence,IOL_SAMPLE_SOURCE
CUT="2026-12-21T19:50:06.832619+00:00"
END="2026-12-21T19:50:00.000000+00:00"
try:
 p=Path("/app/data/validation/candle_inmarket_latest.json")
 fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
 try:
  m=os.fstat(fd); assert stat.S_ISREG(m.st_mode) and m.st_size<1048576
  raw=os.read(fd,1048577); assert len(raw)<1048576
 finally: os.close(fd)
 data=json.loads(raw); receipt=journal_evidence(data,IOL_SAMPLE_SOURCE)
 assert receipt and receipt["observed_at"]==CUT and receipt["dirty_due_bars"]==8 and receipt["oldest_due_ms"]==6833
 heartbeat=datetime.fromisoformat(data["heartbeat_at"]).astimezone(timezone.utc).isoformat(timespec="microseconds")
 assert heartbeat<=CUT
 start=time.monotonic(); dead=start+8; obs=datetime.fromisoformat(CUT); boundary=datetime.fromisoformat(END)
 db=sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.1)
 db.set_progress_handler(lambda: int(time.monotonic()>dead),100)
 db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
 assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
 rows=db.execute("SELECT series_id,identity_json FROM candle_series LIMIT 20001").fetchall()
 assert len(rows)<=20000
 output={"series_examined":0,"series_with_samples_at_cut":0,"inferred_pending":0,"sample_receipts_after_bar_end":0,"sample_receipts_after_last_heartbeat":0,"sample_receipts_before_or_equal_heartbeat":0,"observed_successor_versions":0,"unmatched_versions":0,"sources":{},"heartbeat_at":heartbeat,"heartbeat_age_seconds":(obs-datetime.fromisoformat(heartbeat)).total_seconds(),"oldest_due_ms":6833,"history_cut":CUT,"bar_end":END,"retained_summary_sha256":hashlib.sha256(raw).hexdigest()}
 for sid,identity in rows:
  if time.monotonic()>dead: raise TimeoutError()
  i=json.loads(identity); resolution=i.get("resolution"); source=i.get("source")
  if resolution not in ("1m","5m") or i.get("price_kind")!="TRADE_SAMPLES":continue
  output["series_examined"]+=1
  bar_start=(boundary-timedelta(minutes=int(resolution[0]))).isoformat(timespec="microseconds")
  cursor_condition=" AND snapshot_id<=479803" if source=="PRODUCTION_PAPER_SNAPSHOTS" else ""
  samples=db.execute("SELECT COUNT(*),MIN(received_at),MAX(received_at),SUM(received_at > ?),SUM(received_at > ?) FROM candle_samples WHERE series_id=? AND event_at>=? AND event_at<? AND received_at<=?"+cursor_condition,(END,heartbeat,sid,bar_start,END,CUT)).fetchone()
  if not samples[0]:continue
  output["series_with_samples_at_cut"]+=1
  latest=db.execute("SELECT known_at,body_json,body_hash FROM candle_versions WHERE series_id=? AND bar_start=? AND known_at<=? ORDER BY known_at DESC LIMIT 1",(sid,bar_start,CUT)).fetchone()
  prior_count=0
  if latest:
   assert hashlib.sha256(latest[1].encode()).hexdigest()==latest[2]
   prior_count=json.loads(latest[1])["samples"]
   assert type(prior_count) is int and prior_count>=0
  if prior_count>samples[0]:
   output["unmatched_versions"]+=1
   continue
  if prior_count==samples[0]:continue
  output["inferred_pending"]+=1
  label=source if source in ("IOL_REST_TRADE_SAMPLE","PPI_GUARDED_CURRENT","PRODUCTION_PAPER_SNAPSHOTS") else "OTHER"
  output["sources"][label]=output["sources"].get(label,0)+1
  # Timestamped samples after the close/heartbeat are evidence of producer's native receipt time, not DB insertion/commit time.
  after_version=db.execute("SELECT COUNT(*),SUM(received_at > ?),SUM(received_at > ?) FROM candle_samples WHERE series_id=? AND event_at>=? AND event_at<? AND received_at<=? AND received_at>?"+cursor_condition,(END,heartbeat,sid,bar_start,END,CUT,latest[0] if latest else "0000")).fetchone()
  if after_version[1]:output["sample_receipts_after_bar_end"]+=1
  if after_version[2]:output["sample_receipts_after_last_heartbeat"]+=1
  if after_version[0]>(after_version[2] or 0):output["sample_receipts_before_or_equal_heartbeat"]+=1
  later=db.execute("SELECT known_at FROM candle_versions WHERE series_id=? AND bar_start=? AND known_at>? ORDER BY known_at LIMIT 1",(sid,bar_start,CUT)).fetchone()
  if later:
   lag=(datetime.fromisoformat(later[0])-obs).total_seconds()
   output["observed_successor_versions"]+=1
   output.setdefault("successor_known_after_cut_seconds",[]).append(round(lag,6))
 assert db.total_changes==0
 db.close()
 print(json.dumps({"status":"OBSERVED_HISTORY_INFERENCE","real_orders_sent":0,"queries_read_only":True,"provider_requests":0,"attribution_limit":"sample receipt and version known_at are not transaction commit clocks; dirty queue rows are not historically persisted","elapsed_seconds":round(time.monotonic()-start,3),**output},allow_nan=False))
except Exception as exc:
 print(json.dumps({"status":"NO_VERIFICADO","error":type(exc).__name__}))
'''
def host():
    import pwd
    assert __debug__
    u=pwd.getpwuid(os.getuid())
    assert u.pw_name=="porotaadmin" and os.getuid()==os.geteuid()
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    assert source.is_dir() and not any(x.is_symlink() for x in (source,*source.parents))
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    from scripts.porota_rootless_host import Identity,read_release_state
    user=Identity.current()
    with scheduler_lock(user):
        manager,state,_=verified_host(Path("/opt/porota-trading"),user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["attempt"])==(PRODUCT,SOURCE,TREE,IMAGE,ATTEMPT)
        assert (state["operating_mode"],state["execution_mode"],state["real_orders_sent"],state["health"]["orders_guard"])==("PRODUCTION_PAPER","SIMULATION",0,"BLOCKED")
        child=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",BODY,timeout=15)
        assert child.returncode==0 and len(child.stdout)<65536
        out=json.loads(child.stdout)
        after,_=read_release_state(user);assert after==state
        return dict(out,source_sha=SOURCE,attempt=ATTEMPT,host_mutations=0,timer_triggered=False)
def main():
    from scripts.porota_actions_host import connection,ssh_run
    body=Path(__file__).read_text().rsplit("\ndef main():",1)[0]
    body+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as exc:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(exc).__name__}))\n"
    with connection(os.environ) as (ssh,_,target):
        result=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=body.encode(),timeout=90)
    assert result.returncode==0 and len(result.stdout)<65536
    payload=json.loads(result.stdout)
    Path(sys.argv[1]).write_text(json.dumps(payload,sort_keys=True,indent=2)+"\n")
    print("Historical queue clock read",payload.get("status"),"inferred_pending",payload.get("inferred_pending"))
    return int(payload.get("status")!="OBSERVED_HISTORY_INFERENCE")
if __name__=="__main__": raise SystemExit(main())
