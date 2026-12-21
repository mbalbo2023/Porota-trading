"""Exact release, bounded host WAL lock sample and candle query plan (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = '# Query-only observer schema check; no DML, no provider imports.\nimport os,sys,json,sqlite3,time,re\nfrom datetime import datetime,timezone\nfrom cg_paper_workspace import database_path\nassert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"\nassert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])\nnow=datetime.now(timezone.utc)\nout={"source_sha":sys.argv[1],"source_tree":sys.argv[2],"phase":sys.argv[4],"query_only":True,"real_orders_sent":0,\n "cut_at_utc":now.isoformat(),"status":"NO_VERIFICADO","sqlite_version":sqlite3.sqlite_version}\ndef tag(x):return x if isinstance(x,str) and re.fullmatch(r"[A-Z0-9_]{1,80}",x) else None\ndef plan(c,q,args):\n rows=c.execute("EXPLAIN QUERY PLAN "+q,args).fetchall()\n if len(rows)>32:raise ValueError("QUERY_PLAN_BOUND")\n # SQL is hardcoded and no argument values or row data included.\n return [str(r[3])[:240] for r in rows]\ndef limited(c,q,args):\n try:\n  deadline=time.monotonic()+.25\n  c.set_progress_handler(lambda:int(time.monotonic()>deadline),500)\n  n=c.execute(q,args).fetchone()[0]\n  assert type(n) is int and 0<=n<=1001\n  return {"state":"OBSERVED","count":min(n,1000),"capped":n>1000,"limit":1000}\n except sqlite3.Error as e:return {"state":"NO_VERIFICADO","sqlite":tag(getattr(e,"sqlite_errorname",None))}\n finally:c.set_progress_handler(None,0)\nwith sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.15) as db:\n db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n idx=db.execute("PRAGMA index_list(candle_dirty)").fetchall()\n if len(idx)>20:raise ValueError("INDEX_BOUND")\n indexes=[]\n for x in idx:\n  name=x[1]\n  if not re.fullmatch(r"[A-Za-z0-9_]{1,100}",name):raise ValueError("INDEX_NAME_UNVERIFIED")\n  columns=db.execute("PRAGMA index_info("+name+")").fetchall()\n  if len(columns)>8:raise ValueError("INDEX_COLUMN_BOUND")\n  indexes.append({"name":name,"columns":[r[2] for r in columns],"unique":bool(x[2]),"origin":x[3],"partial":bool(x[4])})\n cut=now.isoformat()\n plans={"due_order":plan(db,"SELECT d.*,s.identity_json FROM candle_dirty d JOIN candle_series s USING(series_id) WHERE d.bar_end<=? ORDER BY d.bar_end,d.series_id LIMIT ?",(cut,100)),\n        "next_due":plan(db,"SELECT MIN(bar_end) FROM candle_dirty",())}\n out.update(status="OBSERVED",candle_dirty_indexes=indexes,plans=plans,\n  total=limited(db,"SELECT COUNT(*) FROM (SELECT 1 FROM candle_dirty LIMIT 1001)",()),\n  due=limited(db,"SELECT COUNT(*) FROM (SELECT 1 FROM candle_dirty WHERE bar_end<=? LIMIT 1001)",(cut,)))\n assert db.total_changes==0 and db.in_transaction and db.execute("PRAGMA query_only").fetchone()==(1,)\n assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\nprint(json.dumps(out,allow_nan=False))\n'
import os,stat,time,math
from datetime import datetime,timezone
from collections import Counter

LOCK_INTERVAL_SECONDS=.25
LOCK_DURATION_SECONDS=20
LOCK_BYTE=120 # local synthetic Linux/POSIX calibration; never write to calibrate production
MAX_PROC_LOCKS_BYTES=1024*1024
MAX_CMDLINE_BYTES=8192
KNOWN_RUNTIME_FLAGS={
 "--exit-reader":"EXIT_READER","--iol-gateway-worker":"IOL_GATEWAY","--candle-worker":"CANDLE",
 "--intraday-scalping-worker":"SCALPING","--notification-worker":"NOTIFICATIONS",
 "--caucion-cash-sweep-worker":"CAUCION","--dynamic-shadow-worker":"SHADOW",
 "--performance-worker":"PERFORMANCE_CAPTURE"}
PYTHON_BASENAME=re.compile(r"python(?:[23](?:\.\d+)?)?")
def utcnow():
 return datetime.now(timezone.utc).isoformat()
def safe_read(path,bound):
 with open(path,"rb") as f:
  value=f.read(bound+1)
 if len(value)>bound:raise ValueError("PROC_READ_BOUND")
 return value
def shm_identity(path):
 st=path.lstat()
 if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or path.is_symlink():
  raise ValueError("SHM_PATH_UNVERIFIED")
 return os.major(st.st_dev),os.minor(st.st_dev),st.st_ino
def parse_shm_locks(raw,key):
 # Kernel lock records; waiting records contain -> and do not own a lock.
 found=[]
 for line in raw.decode("ascii").splitlines():
  p=line.split()
  if len(p)!=8 or p[1]=="->":continue
  try:
   major,minor,inode=p[5].split(":")
   if (int(major,16),int(minor,16),int(inode))!=key:continue
   if p[1]!="POSIX" or p[2]!="ADVISORY" or p[3] not in ("READ","WRITE"):continue
   pid=int(p[4]);start=int(p[6]);end=int(p[7]) if p[7]!="EOF" else None
   if pid>0 and start>=0 and (end is None or end>=start):found.append((pid,p[3],start,end))
  except (ValueError,IndexError):continue
 return found
def allowed_role(argv):
 # Exact expected application entrypoint and flag, never emit argv or names.
 if len(argv)<2 or not PYTHON_BASENAME.fullmatch(Path(argv[0]).name):return "UNKNOWN"
 if argv[1]=="/app/bf_production_paper_observer.py" and len(argv)==2:return "SCANNER"
 if argv[1]=="/app/bv_paper_runtime.py":
  if len(argv)==2:return "EXIT_SUPERVISOR"
  if len(argv)==3:return KNOWN_RUNTIME_FLAGS.get(argv[2],"UNKNOWN")
 return "UNKNOWN"
def role_for_pid(pid,observer_cgroup):
 try:
  # Rootless host might not see a container PID/cgroup. No guessing then.
  if observer_cgroup is None:return "UNKNOWN"
  proc=Path("/proc")/str(pid)
  if safe_read(proc/"cgroup",8192)!=observer_cgroup:return "UNKNOWN"
  exe=Path(os.readlink(proc/"exe")).name
  if not PYTHON_BASENAME.fullmatch(exe):return "UNKNOWN"
  raw=safe_read(proc/"cmdline",MAX_CMDLINE_BYTES)
  return allowed_role([x.decode("utf8") for x in raw.rstrip(b"\0").split(b"\0")])
 except (OSError,ValueError,UnicodeError):return "UNKNOWN"
def lock_census(shm,observer_pid):
 start_wall=utcnow()
 result={"status":"NO_VERIFICADO","scope":"POSIX_ADVISORY_EXACT_SHM_BYTE_120",
    "visibility":"NO_VERIFICADO","duration_limit_seconds":LOCK_DURATION_SECONDS,
    "interval_seconds":LOCK_INTERVAL_SECONDS,"start_utc":start_wall,
    "limitation":"Byte 120 calibrated offhost, not a production calibration. Samples are not continuous hold times; no matched SQLite transaction IDs. No visible reader/writer is not proof of no lock."}
 try:key=shm_identity(shm)
 except (OSError,ValueError):return {**result,"reason":"SHM_IDENTITY_UNVERIFIED"}
 try:
  cg=safe_read(Path("/proc")/str(observer_pid)/"cgroup",8192) if type(observer_pid) is int and observer_pid>0 else None
 except (OSError,ValueError):cg=None
 start=time.monotonic();deadline=start+LOCK_DURATION_SECONDS
 roles=Counter();unknown=0;n=0;no_lock=0;reads=0;ambiguous=0;any_lock=0;errors=0
 segments=[];last_role=None
 while n<80 and time.monotonic()<deadline:
  target=start+n*LOCK_INTERVAL_SECONDS
  if target>time.monotonic():time.sleep(min(target-time.monotonic(),max(0,deadline-time.monotonic())))
  if time.monotonic()>=deadline:break
  n+=1;at=utcnow()
  try:
   if shm_identity(shm)!=key:raise ValueError("SHM_IDENTITY_CHANGED")
   locks=parse_shm_locks(safe_read("/proc/locks",MAX_PROC_LOCKS_BYTES),key)
   any_lock+=bool(locks);reads+=any(mode=="READ" for _,mode,_,_ in locks)
   owners={pid for pid,mode,x,y in locks if mode=="WRITE" and x==LOCK_BYTE and y==LOCK_BYTE}
   if len(owners)>1:ambiguous+=1;role="AMBIGUOUS"
   elif len(owners)==1:
    role=role_for_pid(next(iter(owners)),cg)
    roles[role]+=1
    unknown+=role=="UNKNOWN"
   else:no_lock+=1;role="NO_WRITER_VISIBLE"
  except (OSError,ValueError,UnicodeError):
   errors+=1;role="UNVERIFIED_SAMPLE"
  # Segments are sampling-clock intervals, not physical lock durations.
  if role!=last_role:
   segments.append({"role":role,"first_sample_utc":at,"last_sample_utc":at,"samples":1})
   last_role=role
  else:
   segments[-1]["last_sample_utc"]=at;segments[-1]["samples"]+=1
  if errors:break # fail closed; no further reads with an unverified inode/visibility
 # Never conflate an empty proc view with writer absence.
 try:stable=shm_identity(shm)==key
 except (OSError,ValueError):stable=False
 if stable and not errors and any_lock and not ambiguous:
  result["visibility"]="EXACT_SHM_LOCKS_OBSERVED"
  if roles:result["status"]="OBSERVED"
 result.update(end_utc=utcnow(),elapsed_s=round(time.monotonic()-start,3),
   samples=n,samples_shm_lock_seen=any_lock,samples_read_seen=reads,
   samples_writer_seen=sum(roles.values()),samples_no_writer_visible=no_lock,
   samples_ambiguous=ambiguous,samples_unverified=errors,unknown_role_samples=unknown,
   writer_role_counts=dict(sorted(roles.items())),observer_cgroup_verified=cg is not None,
   segments=segments if stable else [],shm_inode_stable=stable)
 return result

def host():
    """This function runs streamed under rootless host identity; no host write."""
    import os, pwd, sys
    from datetime import datetime,timezone
    from zoneinfo import ZoneInfo
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    u=pwd.getpwuid(os.getuid())
    if u.pw_name!="porotaadmin" or os.getuid()!=os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot,read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    user=Identity.current()
    with scheduler_lock(user):
        state,_=read_release_state(user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED")
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    # Verify the exact host database identity before sampling. Never open a writable DB.
    dbpath=ROOT/DB_RELATIVE
    assert database_snapshot(dbpath)==state["database"]
    ctr=manager.check_role(state,"observer")
    locks=lock_census(dbpath.with_name(dbpath.name+"-shm"),ctr["State"].get("Pid"))
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=15)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True,roles=roles,lock_census=locks,days=[{"session_date_art":datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()}])
    return output

def compare_baseline(result,expected=BASELINE,phase="postdeploy"):
    if result.get("status")!="OBSERVED" or result.get("real_orders_sent")!=0:return False
    days=result.get("days",[])
    if len(days)!=3 or set(d.get("session_date_art") for d in days)!=set(expected):return False
    checks=[]
    for d in days:
        key=d["session_date_art"];data=d["ledger"]
        same=data.get("status")=="OBSERVED" and data.get("census")==expected[key]
        d["baseline_match"]=same
        checks.append(same and all(d.get(k,{}).get("status")=="OBSERVED" for k in ("causal_buy_gate","family_scanner_rca","independent_family_rca")))
    result["baseline"]={"run_id":BASELINE_RUN,"artifact_id":BASELINE_ARTIFACT,"zip_sha256":BASELINE_ZIP_SHA256,
         "expected":expected,"all_ledger_days_match":all(d["baseline_match"] for d in days),"scope":"UNCHANGED_HISTORICAL_LEDGER_NOT_NEW_HISTORICAL_TRADES"}
    expected_cap_status="OBSERVED" if phase=="postdeploy" else "NOT_REQUESTED_BASELINE_DIAGNOSTIC"
    return all(checks) and result.get("phase")==phase and result.get("installed_cap_guard",{}).get("status")==expected_cap_status and result.get("fci_current_accounting",{}).get("status")=="OBSERVED"

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("baseline_diagnostic","postdeploy"),required=True)
    for field in ("deployment-sha","source-sha","source-tree","image-id","attempt"):
        parser.add_argument("--"+field,required=True)
    args=parser.parse_args()
    source_root=Path("installed-code").resolve()
    sys.path.insert(0,str(source_root))
    from scripts.porota_actions_host import connection,ssh_run
    receipt=json.loads(args.receipt.read_bytes())
    expected={k:getattr(args,k) for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")}
    assert all(re.fullmatch("[a-f0-9]{40}",expected[k]) for k in ("deployment_sha","source_sha","source_tree"))
    assert re.fullmatch("sha256:[a-f0-9]{64}",expected["image_id"]) and re.fullmatch("[0-9]+-[0-9]+",expected["attempt"])
    physical=receipt["deployment_phases"]["physical_installation"]
    installed=datetime.fromisoformat(physical["containers_started_at"]).astimezone(timezone.utc).isoformat()
    assert physical["state"]=="DESPLEGADO" and receipt["health"]["orders_guard"]=="BLOCKED"
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    text=Path(__file__).read_text().split("def main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and len(result.get("days",[]))==1
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"LIVE_WHEEL_RECEIPT",matches,"real_orders_sent",result.get("real_orders_sent"))
    for d in result.get("days",[]):print("DAY",d["session_date_art"],"baseline_match",d.get("baseline_match"),"causal",d.get("causal_buy_gate",{}).get("status"))
    latest=result.get("caucion_latest_per_tenor",{}).get("status")
    print("CAUCION_LATEST_CACHE",latest)
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())

