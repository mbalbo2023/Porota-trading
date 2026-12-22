"""Read retained timer failure receipt without running or changing the timer."""
import json, os, re, sys
from datetime import datetime, timezone
from pathlib import Path

SOURCE="6c263a3120b958101cebf12ae6925ed6e1adbe08"
TREE="a41a1b5d0b354a46dec015420d567a0014755863"
PRODUCT="18a86961b29a9918a012789b88f42b8c7dd13545"
IMAGE="sha256:9b1a09079dd323f7cc93c831e69f5d883cafe3b74d6eb76673d3f5b8781c3a1b"
ATTEMPT="50937859294-1"
UNIT="porota-rc6-candle-inmarket-verify.service"
START=datetime(2026,12,21,19,49,45,tzinfo=timezone.utc)
END=datetime(2026,12,21,19,51,0,tzinfo=timezone.utc)

def within(value):
    try:
        dt=datetime.fromisoformat(value)
        return START <= dt <= END
    except (ValueError,TypeError): return False

def host():
    import pwd, subprocess
    assert __debug__
    u=pwd.getpwuid(os.getuid())
    assert u.pw_name=="porotaadmin" and os.getuid()==os.geteuid()
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    assert source.is_dir() and not any(p.is_symlink() for p in (source,*source.parents))
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    from scripts.porota_rootless_host import Identity,read_release_state
    from scripts.rc6_candle_inmarket_evidence import journal_evidence,IOL_SAMPLE_SOURCE
    user=Identity.current()
    with scheduler_lock(user):
        manager,state,_=verified_host(Path("/opt/porota-trading"),user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["attempt"])==(PRODUCT,SOURCE,TREE,IMAGE,ATTEMPT)
        assert (state["operating_mode"],state["execution_mode"],state["real_orders_sent"],state["health"]["orders_guard"])==("PRODUCTION_PAPER","SIMULATION",0,"BLOCKED")
        # Only exact historical unit and time; never emit arbitrary journal content.
        p=subprocess.run(("/usr/bin/journalctl","--unit",UNIT,"--since","2026-12-21 19:49:45 UTC","--until","2026-12-21 19:51:00 UTC","--no-pager","--quiet","--output=cat","--lines=30"),capture_output=True,text=True,timeout=15)
        journal=[]
        if p.returncode==0 and len(p.stdout)<=65536:
            for line in p.stdout.splitlines():
                try: item=json.loads(line)
                except ValueError: continue
                if not isinstance(item,dict) or item.get("unit")!=UNIT or item.get("schema")!="porota.rootless.job.v1": continue
                c=item.get("candle_evidence")
                if not isinstance(c,dict): continue
                red=journal_evidence(c,IOL_SAMPLE_SOURCE)
                if red is None or not within(red["observed_at"]):continue
                sha=item.get("source_sha")
                if not isinstance(sha,str) or not re.fullmatch("[a-f0-9]{40}",sha): continue
                journal.append({"source_sha":sha,"exit_code":item.get("exit_code") if type(item.get("exit_code")) is int else None,"candle_evidence":red})
        # Read previously materialized summary, not verifier. Bounded and sanitized in container.
        body='''import json,os,stat
from scripts.rc6_candle_inmarket_evidence import journal_evidence,IOL_SAMPLE_SOURCE
p="/app/data/validation/candle_inmarket_latest.json"
try:
 fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
 try:
  m=os.fstat(fd); assert stat.S_ISREG(m.st_mode) and m.st_size<=1048576
  b=os.read(fd,1048577); assert len(b)<=1048576
 finally: os.close(fd)
 data=json.loads(b)
 receipt=journal_evidence(data,IOL_SAMPLE_SOURCE)
 print(json.dumps(receipt))
except (OSError,ValueError,AssertionError,TypeError,KeyError): print("null")
'''
        child=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",body,timeout=15)
        summary=None
        if child.returncode==0 and 0<len(child.stdout)<=4096:
            v=json.loads(child.stdout)
            if isinstance(v,dict):
                candidate=journal_evidence(v,IOL_SAMPLE_SOURCE)
                if candidate and within(candidate["observed_at"]): summary=candidate
        after,_=read_release_state(user)
        assert after==state
    return {"status":"OBSERVED","source_sha":SOURCE,"attempt":ATTEMPT,"historical_unit":UNIT,"historical_window":[START.isoformat(),END.isoformat()],"journal_query_exit":p.returncode,"journal_receipts":journal,"retained_exact_window_summary":summary,"host_mutations":0,"provider_requests":0,"real_orders_sent":0,"timer_triggered":False}

def main():
    from scripts.porota_actions_host import connection,ssh_run
    body=Path(__file__).read_text().rsplit("\ndef main():",1)[0]
    body+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as exc:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(exc).__name__}))\n"
    with connection(os.environ) as (ssh,_,target):
        result=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=body.encode(),timeout=90)
    assert result.returncode==0 and len(result.stdout)<=65536
    payload=json.loads(result.stdout)
    Path(sys.argv[1]).write_text(json.dumps(payload,sort_keys=True,indent=2)+"\n")
    print("Historical read",payload.get("status"),"journal_receipts",len(payload.get("journal_receipts",[])),"retained_summary",bool(payload.get("retained_exact_window_summary")))
    return int(payload.get("status")!="OBSERVED")
if __name__=="__main__": raise SystemExit(main())
