"""Exact release, bounded host WAL lock sample and candle query plan (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = '# Query-only exact identity/safety check and bounded outbox projection.\nimport os,sys,json,sqlite3,time,re\nfrom datetime import datetime,timezone\nfrom cg_paper_workspace import database_path\nassert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"\nassert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])\nnow=datetime.now(timezone.utc)\nout={"source_sha":sys.argv[1],"source_tree":sys.argv[2],"phase":sys.argv[4],"query_only":True,\n     "cut_at_utc":now.isoformat(),"real_orders_sent":0,"sqlite_version":sqlite3.sqlite_version}\ndef safe(db,q,args=()):\n    started=time.monotonic()\n    db.set_progress_handler(lambda:int(time.monotonic()-started>.25),500)\n    try:\n        rows=db.execute(q,args).fetchall()\n        return {"state":"OBSERVED","elapsed_ms":round((time.monotonic()-started)*1000,3),"rows":rows}\n    except sqlite3.Error as e:\n        return {"state":"NO_VERIFICADO","sqlite":getattr(e,"sqlite_errorname",None)}\n    finally: db.set_progress_handler(None,0)\nwith sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.15) as db:\n    db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n    out["telegram"]={}\n    for state in ("PENDING","SENDING","SENT","DEAD"):\n        out["telegram"][state]=safe(db,"SELECT count(*), min(created_at), max(attempts) FROM (SELECT created_at,attempts FROM paper_notification_outbox WHERE state=? LIMIT 1001)",(state,))\n    out["telegram"]["worker"]=safe(db,"SELECT heartbeat_at,CASE WHEN state IN (\'RUNNING\',\'NOT_CONFIGURED\',\'SUPPRESSED_ROUTINE\',\'RETRY\',\'SENT\',\'DEAD\',\'ERROR\') THEN state ELSE \'OTHER\' END,cooldown_until FROM paper_notification_worker WHERE id=1")\n    out["telegram"]["ack_delay_recent"]=safe(db,"SELECT count(*),round(avg((julianday(sent_at)-julianday(created_at))*86400),3),round(max((julianday(sent_at)-julianday(created_at))*86400),3) FROM (SELECT created_at,sent_at FROM paper_notification_outbox WHERE state=\'SENT\' ORDER BY id DESC LIMIT 128)")\n    out["telegram"]["claim_plan"]=safe(db,"EXPLAIN QUERY PLAN SELECT id FROM paper_notification_outbox WHERE state=\'PENDING\' AND julianday(next_attempt_at)<=julianday(?) ORDER BY priority,id LIMIT 1",(now.isoformat(),))\n    out["telegram"]["scope"]="COUNTS_CAPPED_1001_UNORDERED_SUBSET_MIN_MAX_NOT_FULL_HISTORY;_ACK_LAST_128_SENT"\n    out["economic_plan"]=safe(db,"EXPLAIN QUERY PLAN SELECT evaluated_at,final_result,detail_json FROM trade_gate_evaluations ORDER BY id DESC LIMIT 5000")\n\n    # All queries bounded in rows and CPU time; counts are samples unless\n    # explicitly below cap, and never export instrument names or account data.\n    from datetime import time as daytime\n    from zoneinfo import ZoneInfo\n    from collections import Counter\n    day=now.astimezone(ZoneInfo(\'America/Argentina/Buenos_Aires\'))\n    begin=day.replace(hour=0,minute=0,second=0,microsecond=0).isoformat()\n    def aggregate(q,args,columns,cap=256):\n        z=safe(db,q,args)\n        if z[\'state\']!=\'OBSERVED\':return z\n        a=z.pop(\'rows\')\n        counts=Counter(tuple(str(r[i]) if re.fullmatch(r\'[A-Z0-9_]{1,80}\',str(r[i])) else \'OTHER\'\n                             for i in columns) for r in a)\n        return {**z,\'rows_seen\':len(a),\'cap\':cap,\'truncated\':len(a)>cap,\n                \'counts\':[{\'keys\':list(k),\'n\':v} for k,v in sorted(counts.items())]}\n    out[\'business\']={}\n    b=out[\'business\']\n    b[\'family_lifecycle\']=aggregate("SELECT family,state FROM paper_family_lifecycle INDEXED BY idx_paper_family_lifecycle_state LIMIT 257",(),(0,1))\n    b[\'spot_open\']=aggregate("SELECT asset_class,status FROM paper_positions WHERE source=\'PRODUCTION_PAPER\' AND status=\'OPEN\' LIMIT 257",(),(0,1))\n    b[\'futures\']=aggregate("SELECT status FROM paper_future_positions LIMIT 257",(),(0,))\n    b[\'cauciones\']=aggregate("SELECT status FROM paper_cauciones WHERE source=\'PRODUCTION_PAPER\' LIMIT 257",(),(0,))\n    b[\'spot_today_opened\']=aggregate("SELECT asset_class,status FROM paper_positions WHERE source=\'PRODUCTION_PAPER\' AND julianday(opened_at) BETWEEN julianday(?) AND julianday(?) LIMIT 257",(begin,now.isoformat()),(0,1))\n    b[\'spot_today_closed\']=aggregate("SELECT asset_class,status FROM paper_positions WHERE source=\'PRODUCTION_PAPER\' AND julianday(closed_at) BETWEEN julianday(?) AND julianday(?) LIMIT 257",(begin,now.isoformat()),(0,1))\n    recent=safe(db,"SELECT action, decided_at FROM paper_decisions INDEXED BY idx_paper_retrospective_intents WHERE source=\'PRODUCTION_PAPER\' AND action IN (\'BUY\',\'SELL\') ORDER BY id DESC LIMIT 257")\n    tail=recent.pop(\'rows\',[])\n    counts=Counter()\n    invalid_clock=0\n    for action,clock in tail:\n        try:\n            parsed=datetime.fromisoformat(clock)\n            if parsed.tzinfo is None:raise ValueError()\n            if datetime.fromisoformat(begin)<=parsed<=now:\n                counts[action if action in (\'BUY\',\'SELL\') else \'OTHER\']+=1\n        except (TypeError,ValueError):invalid_clock+=1\n    b[\'buy_sell_today_tail\']={**recent,\'scope\':\'LAST_257_ID_ORDER_NOT_FULL_SESSION\',\'tail_rows\':len(tail),\'invalid_clock\':invalid_clock,\'today_counts\':dict(counts)}\n    b[\'hold_blocked_today\']=aggregate("SELECT final_result FROM trade_gate_evaluations INDEXED BY idx_gate_hold_session WHERE final_result IN(\'HOLD\',\'BLOCKED\') AND julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?) LIMIT 257",(begin,now.isoformat()),(0,))\n    b[\'risk_states\']=safe(db,"SELECT currency,state,evaluated_at,latched_at FROM paper_daily_risk WHERE day=? LIMIT 9",(day.date().isoformat(),))\n    b[\'spot_exit_states\']=safe(db,"SELECT p.asset_class,x.state,x.supervised_at FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id) WHERE p.source=\'PRODUCTION_PAPER\' AND p.status=\'OPEN\' LIMIT 33")\n    b[\'fci_pending_dates\']=safe(db,"SELECT f.updated_at,(SELECT MIN(e.occurred_at) FROM paper_family_lifecycle_events e INDEXED BY idx_paper_family_events_family_lifecycle WHERE e.family=\'FCI\' AND e.lifecycle_id=f.lifecycle_id AND e.to_state=\'SUBSCRIBE_REQUESTED\') FROM paper_family_lifecycle f INDEXED BY idx_paper_family_lifecycle_state WHERE f.family=\'FCI\' AND f.state=\'SUBSCRIBE_REQUESTED\' LIMIT 3")\n    b[\'scalping\']=safe(db,"SELECT heartbeat_at,state,selected,successful,failed,points_inserted,confirmed_identities,candidates,real_orders_sent FROM intraday_scalping_worker_state WHERE id=1")\n    f=safe(db,"SELECT event_at,source,CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE event_type=\'FCI_PAPER_TICK\' AND julianday(event_at) BETWEEN julianday(?) AND julianday(?) ORDER BY julianday(event_at) DESC,id DESC LIMIT 1",(begin,now.isoformat()))\n    b[\'fci_tick\']={\'state\':\'NO_VERIFICADO\',\'reason\':\'TICK_ABSENT_OR_INVALID\'}\n    if f.get(\'rows\'):\n        event_at,source,detail=f[\'rows\'][0]\n        try:\n            tick=json.loads(detail)\n            if (source==\'PRODUCTION_PAPER\' and tick.get(\'release\')==list(sys.argv[1:3])\n                and tick.get(\'worker\')==\'caucion_cash_sweep\' and tick.get(\'real_routes_used\')==[]\n                and re.fullmatch(r\'[A-Z][A-Z0-9_]{2,100}\',tick.get(\'code\',\'\'))\n                and tick.get(\'state\') in (\'HOLD\',\'SUBSCRIBE_REQUESTED\',\'PENDING\',\'NAV_APPLIED\',\'NAV_MARKED\',\'SETTLED\',\'REDEEM_REQUESTED\',\'REDEEMED\')):\n                b[\'fci_tick\']={\'state\':\'OBSERVED\',\'event_at\':event_at,\'evaluation_at\':tick.get(\'evaluated_at\'),\n                               \'code\':tick[\'code\'],\'worker_state\':tick[\'state\'],\n                               **{k:tick[k] for k in (\'native_symbols\',\'native_ars\',\'mandated_classes\',\'unevaluated_instruments\',\'truncated_instruments\') if type(tick.get(k)) is int and tick[k]>=0}}\n                b[\'fci_tick\'][\'obligations\']=[{k:v for k,v in row.items() if k in (\'code\',\'lifecycle_state\',\'expected_valuation_date\',\'obligation_clock\',\'obligation_nav\') and isinstance(v,str) and re.fullmatch(r\'[A-Z0-9_-]{1,100}\',v)}\n                    for row in tick.get(\'instrument_results\',[]) if isinstance(row,dict) and row.get(\'lifecycle_state\')==\'SUBSCRIBE_REQUESTED\'][:3]\n        except (TypeError,ValueError):pass\n\n    fci_meta=safe(db,"SELECT f.instrument,e.occurred_at,CASE WHEN json_valid(e.detail_json) THEN json_extract(e.detail_json,\'$.fci_entry_v1.symbol\') END, CASE WHEN json_valid(e.detail_json) THEN json_extract(e.detail_json,\'$.fci_entry_v1.schema\') END FROM paper_family_lifecycle f INDEXED BY idx_paper_family_lifecycle_state JOIN paper_family_lifecycle_events e INDEXED BY idx_paper_family_events_family_lifecycle ON e.lifecycle_id=f.lifecycle_id AND e.family=\'FCI\' AND e.to_state=\'SUBSCRIBE_REQUESTED\' WHERE f.family=\'FCI\' AND f.currency=\'ARS\' AND f.state=\'SUBSCRIBE_REQUESTED\' LIMIT 2")\n    assert db.total_changes==0 and db.in_transaction and db.execute("PRAGMA query_only").fetchone()==(1,)\n    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n\n# One pending FCI obligation, only metadata from installed source; never export NAV, instrument, or account.\nout[\'fci_conflict_lineage\']={\'state\':\'NO_VERIFICADO\'}\ntry:\n    from types import SimpleNamespace\n    from rc6_fund_paper_runtime import _reference,NATIVE_SCHEMA\n    from rc6_fund_nav_history import exact_nav_conflict_receipt,observed_history\n    rows=fci_meta.get(\'rows\',[])\n    if fci_meta.get(\'state\')==\'OBSERVED\' and len(rows)==1:\n        symbol,opened,schema_symbol,schema=rows[0]\n        at=datetime.now(timezone.utc)\n        day=datetime.fromisoformat(opened).astimezone(ZoneInfo(\'America/Argentina/Buenos_Aires\')).date()\n        assert symbol==schema_symbol and schema==NATIVE_SCHEMA\n        ref,_,_= _reference(SimpleNamespace(path=database_path()))\n        read=ref.get(\'fci_nav_reads\',{}).get(symbol,{})\n        hist=ref.get(\'fci_nav_histories\',{}).get(symbol,{})\n        proof=exact_nav_conflict_receipt(read,symbol,\'ARS\',day,at)\n        mark=hist.get(\'marks\',{}).get(day.isoformat(),{})\n        def onlymeta(obj):\n            wanted=(\'state\',\'stage\',\'reason\',\'requested_valuation_date\',\'attempted_at\',\'response_sha256\',\'last_read_at\',\'last_response_sha256\',\'last_read_state\',\'requested_from\',\'requested_to\',\'known_at\',\'conflict_known_at\',\'provider_bar_at\',\'valuation_date\')\n            return {k:v for k,v in obj.items() if k in wanted and isinstance(v,str) and re.fullmatch(r\'[A-Za-z0-9_.:+-]{1,100}\',v)}\n        def counts(diag):\n            wanted=(\'specific_validation_reason\',\'row_count\',\'rows\',\'before_publication_rows\',\'unique_source_clocks\',\'source_rows\',\'distinct_nav_values\',\'non_intraday_nav_values\',\'non_intraday_post_floor_rows\',\'non_intraday_post_floor_nav_values\',\'distinct_class_ids\',\'distinct_settlement_terms\')\n            def project(v):\n                return {k:n for k,n in v.items() if (k in wanted and type(n) is int and 0<=n<=100000) or (k==\'specific_validation_reason\' and isinstance(n,str) and re.fullmatch(r\'[A-Z0-9_]{1,100}\',n))}\n            if not isinstance(diag,dict): return {}\n            layout=diag.get(\'bar_layout\',{})\n            date_rows=[r for r in layout.get(\'dates\',[]) if isinstance(r,dict) and r.get(\'valuation_date\')==day.isoformat()][:1] if isinstance(layout,dict) else []\n            return {**project(diag),\'by_date\':[dict(project(r),fund_profile=project(r.get(\'fund_profile\',{}))) for r in date_rows]}\n        visible=day.isoformat() in observed_history(hist,symbol,\'ARS\',at) if hist else None\n        out[\'fci_conflict_lineage\']={\'state\':\'OBSERVED\',\'opened_at\':opened,\'required_date\':day.isoformat(),\'exact_attempt_conflict\':bool(proof),\'retained_mark_present\':bool(mark),\'observed_mark_usable\':visible,\'mark_conflict_flag\':bool(mark.get(\'conflict_known_at\')),\'read\':onlymeta(read),\'proof\':onlymeta(proof or {}),\'diagnostic\':counts((proof or read).get(\'normalization_diagnostic\',{})),\'mark\':onlymeta(mark),\'history\':onlymeta(hist)}\nexcept (ValueError,AssertionError,TypeError,OSError,KeyError,ImportError,sqlite3.Error) as exc:\n    out[\'fci_conflict_lineage\']={\'state\':\'NO_VERIFICADO\',\'reason\':type(exc).__name__}\n\n# Exact installed native check; output codes/timestamps only, no receipt contents.\nfrom rc6_paper_admission_gate import (paper_admission_check, _iol_t10_state, _read_gate, RUNTIME_V2_RECEIPT, TZ)\nfrom co_market_sessions_hf6 import byma_paper_spot_phase\nat=datetime.now(TZ)\nc=paper_admission_check(now=at)\nout[\'admission\']={\'phase\':byma_paper_spot_phase(at),\'allowed\':c.allowed,\'reason\':c.reason,\n                  \'source\':c.source,\'receipt_at\':c.receipt_at.isoformat() if c.receipt_at else None,\n                  \'t10_state\':c.t10_state,\'checked_at\':at.isoformat()}\ntry:\n    state,_,issued=_iol_t10_state(RUNTIME_V2_RECEIPT,lambda p:_read_gate(p,root_owned=True),\n                                 now=at,candidate=os.environ[\'POROTA_BUILD_SHA\'])\n    out[\'t10\']={\'state\':state,\'receipt_at\':issued.isoformat() if issued else None}\nexcept (OSError,ValueError,TypeError,KeyError) as e:\n    reason=str(e)\n    out[\'t10\']={\'state\':\'NO_VERIFICADO\',\'reason\':reason if re.fullmatch(r\'[A-Z0-9_]{1,100}\',reason) else type(e).__name__}\n# Reuse functions from the physical installed image; never execute the probe\'s\n# main() or issue any IOL request. Existing SQL budgets and query_only apply.\ntry:\n    from scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE\n    ns={\'__name__\':\'rc6_passive_reused_metrics\'}\n    exec(compile(CONTAINER_PROBE,\'<installed-passive-metrics>\',\'exec\'),ns)\n    out[\'hot_metrics\']=ns[\'hot_metrics\']()\n    sha,tree=os.environ[\'POROTA_BUILD_SHA\'],os.environ[\'POROTA_CANDIDATE_TREE_SHA\']\n    controller=ns[\'controller_metrics\'](sha,tree)\n    sel=controller.get(\'workers\',{}).get(\'paper_operational_selector\',{}) if controller.get(\'fresh_within_120s\') else {}\n    selection=ns[\'paper_selection_metrics\'](ns[\'artifact_root\'](ns[\'HOT\'])/\'paper-operational-selection\',sel,sha,tree,database=ns[\'HOT\'])\n    out[\'paper_selection\']=selection\n    out[\'controller\']={k:controller.get(k) for k in (\'state\',\'roles_match\',\'controller_age_s\',\'fresh_within_120s\',\'recorded_at\')}\n    out[\'controller\'][\'workers\']={name:{k:v.get(k) for k in (\'state\',\'pid_alive\',\'started_at\')} for name,v in controller.get(\'workers\',{}).items()}\nexcept (OSError,ValueError,KeyError,TypeError,sqlite3.Error,ImportError) as e:\n    out[\'additional_metrics\']={\'state\':\'NO_VERIFICADO\',\'reason\':type(e).__name__}\n\nprint(json.dumps(out,allow_nan=False))\n'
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
 "--performance-worker":"PERFORMANCE_CAPTURE","--paper-operational-selector":"PAPER_SELECTOR"}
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
def allowed_role(argv, cwd=None, container="observer"):
 # A relative entrypoint is only trusted inside exact app cwd of the
 # already-verified container. Never infer from a basename in any other cwd.
 if len(argv)<2 or not PYTHON_BASENAME.fullmatch(Path(argv[0]).name):return "UNKNOWN"
 # The exact scheduled observer module command from installed run_iol_job.
 if (container=="observer" and cwd=="/app" and argv[1:4]==["-B","-m","scripts.rc6_iol_shadow_collect"]):
  tail=argv[4:]
  if not tail:return "IOL_SOURCE_COLLECTOR"
  if tail==["--funds-only"]:return "IOL_FCI_COLLECTOR"
  if tail in (["--oauth-health"],["--oauth-health","--verify-rest"]):return "IOL_OAUTH_HEALTH"
 script=argv[1]
 if not script.startswith("/"):
  if cwd!="/app" or script not in {"bf_production_paper_observer.py","bv_paper_runtime.py","o_dashboard.py"}:
   return "UNKNOWN"
  script="/app/"+script
 if container=="dashboard":
  return "DASHBOARD" if script=="/app/o_dashboard.py" and len(argv)==2 else "UNKNOWN"
 if container=="shadow":
  return "SHADOW" if script=="/app/bv_paper_runtime.py" and argv[2:]==["--dynamic-shadow-worker"] else "UNKNOWN"
 if container!="observer":return "UNKNOWN"
 if script=="/app/bf_production_paper_observer.py" and len(argv)==2:return "SCANNER"
 if script=="/app/bv_paper_runtime.py":
  if len(argv)==2:return "CONTROLLER_SUPERVISOR"
  if len(argv)==3:return KNOWN_RUNTIME_FLAGS.get(argv[2],"UNKNOWN")
 return "UNKNOWN"

def verified_app_cwd(proc):
 try:
  cwd=os.stat(proc/"cwd")
  app=os.stat(proc/"root"/"app")
  return "/app" if (cwd.st_dev,cwd.st_ino)==(app.st_dev,app.st_ino) else None
 except OSError:
  return None

def role_for_pid(pid,observer_cgroup):
 try:
  # Rootless host might not see a container PID/cgroup. No guessing then.
  if observer_cgroup is None:return "UNKNOWN"
  proc=Path("/proc")/str(pid)
  if safe_read(proc/"cgroup",8192)!=observer_cgroup:return "UNKNOWN"
  exe=Path(os.readlink(proc/"exe")).name
  if not PYTHON_BASENAME.fullmatch(exe):return "UNKNOWN"
  raw=safe_read(proc/"cmdline",MAX_CMDLINE_BYTES)
  cwd=verified_app_cwd(proc)
  return allowed_role([x.decode("utf8") for x in raw.rstrip(b"\0").split(b"\0")],cwd,"observer")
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

# Resource observation only; no host mutations, process identities or raw paths exported.
import os
import re
import stat
import time
from pathlib import Path


def _bounded_file(path, limit=131072):
    with open(path, 'rb') as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError('RESOURCE_FILE_BOUND')
    return data.decode('ascii', 'strict')


def parse_flat(raw, allowed):
    result = {}
    for line in raw.splitlines():
        p = line.split()
        if len(p) >= 2 and p[0].rstrip(':') in allowed:
            value = int(p[1]); assert value >= 0
            result[p[0].rstrip(':')] = value
    return result


def parse_psi(raw):
    result = {}
    for line in raw.splitlines():
        p = line.split()
        if not p or p[0] not in ('some', 'full'):
            continue
        fields = dict(piece.split('=', 1) for piece in p[1:])
        total = int(fields['total']); assert total >= 0
        result[p[0]] = total
    if 'some' not in result:
        raise ValueError('PSI_UNVERIFIED')
    return result


def parse_cpu(raw):
    # Aggregate /proc/stat, no process or CPU identifiers. Guest is already
    # included in user/nice and must not be added again.
    fields=('user','nice','system','idle','iowait','irq','softirq','steal')
    matches=[line.split()[1:] for line in raw.splitlines() if line.startswith('cpu ')]
    if len(matches)!=1 or len(matches[0])<len(fields):raise ValueError('CPU_STAT_UNKNOWN')
    result=dict(zip(fields,map(int,matches[0][:len(fields)])))
    if min(result.values())<0:raise ValueError('CPU_STAT_INVALID')
    return result


def parse_disk(raw, device):
    matches = []
    for line in raw.splitlines():
        p = line.split()
        if len(p) < 14:
            continue
        if (int(p[0]),int(p[1])) != device:
            continue
        a = list(map(int, p[3:14]))
        if min(a) < 0:
            raise ValueError('DISKSTATS_INVALID')
        # Sector units are Linux ABI 512 bytes; times in ms.
        matches.append(dict(reads=a[0], read_bytes=a[2]*512, read_ms=a[3],
                            writes=a[4], write_bytes=a[6]*512, write_ms=a[7],
                            in_flight=a[8], io_ms=a[9], weighted_io_ms=a[10]))
    return matches[0] if len(matches) == 1 else None


def parse_cgroup(raw):
    paths = [line.split(':',2)[2] for line in raw.splitlines() if line.startswith('0::')]
    if len(paths) != 1:
        raise ValueError('CGROUP_V2_UNVERIFIED')
    path = Path(paths[0])
    if not path.is_absolute() or '..' in path.parts or path == Path('/'):
        raise ValueError('CGROUP_SCOPE_UNVERIFIED')
    return Path('/sys/fs/cgroup') / path.relative_to('/')


def parse_cgroup_io(raw):
    sums = {k:0 for k in ('rbytes','wbytes','rios','wios')}
    n=0
    for line in raw.splitlines():
        p = line.split()
        if not p or not re.fullmatch(r'\d+:\d+', p[0]):
            continue
        fields=dict(piece.split('=',1) for piece in p[1:])
        if not all(k in fields for k in sums):
            raise ValueError('CGROUP_IO_UNKNOWN')
        for key in sums:
            v=int(fields[key]); assert v>=0
            sums[key]+=v
        n+=1
    return sums if n else None


def _read_best(fn):
    try:return fn()
    except (OSError, ValueError, KeyError, AssertionError, TypeError, OverflowError):return None


def _db_file_size(path):
    try:
        s=path.lstat()
    except FileNotFoundError:return 0
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:
        raise ValueError('DB_FILE_IDENTITY_UNVERIFIED')
    return s.st_size


def resource_snapshot(db, pids):
    # Counters are cumulative; only deltas from same role/device are useful.
    s=db.lstat()
    assert stat.S_ISREG(s.st_mode) and s.st_nlink==1
    device=(os.major(s.st_dev),os.minor(s.st_dev))
    m= _read_best(lambda:parse_flat(_bounded_file('/proc/meminfo'),
                         ('MemTotal','MemAvailable','SwapTotal','SwapFree')))
    result={'db_device':device,'db_inode':s.st_ino,
            'monotonic_ns':time.monotonic_ns(),
            'psi':{kind:_read_best(lambda k=kind:parse_psi(_bounded_file('/proc/pressure/'+k)))
                   for kind in ('cpu','memory','io')},
            'memory_kib':m,
            'cpu':_read_best(lambda:parse_cpu(_bounded_file('/proc/stat'))),
            'vmstat':_read_best(lambda:parse_flat(_bounded_file('/proc/vmstat'),('pswpin','pswpout'))),
            'disk_device':_read_best(lambda:parse_disk(_bounded_file('/proc/diskstats'),device)),
            'wal_bytes':_read_best(lambda:_db_file_size(db.with_name(db.name+'-wal'))),
            'database_bytes':s.st_size,'roles':{}}
    for role,pid in pids.items():
        cg=_read_best(lambda:parse_cgroup(_bounded_file('/proc/'+str(pid)+'/cgroup',8192))) if type(pid) is int and pid>0 else None
        if cg is None:
            result['roles'][role]=None
            continue
        result['roles'][role]={'_cgroup':str(cg), '_inode':_read_best(lambda:cg.stat().st_ino),
            'cpu':_read_best(lambda:parse_flat(_bounded_file(cg/'cpu.stat'),('usage_usec','nr_throttled','throttled_usec'))),
            'memory_events':_read_best(lambda:parse_flat(_bounded_file(cg/'memory.events'),('high','max','oom','oom_kill'))),
            'memory_current':_read_best(lambda:int(_bounded_file(cg/'memory.current').strip())),
            'io':_read_best(lambda:parse_cgroup_io(_bounded_file(cg/'io.stat')))}
    return result


def _delta(start,end):
    if start is None or end is None or set(start)!=set(end):return None
    values={k:end[k]-start[k] for k in start}
    return values if min(values.values(),default=0)>=0 else None


def resource_delta(before,after):
    if before['db_device']!=after['db_device'] or before['db_inode']!=after['db_inode']:
        return {'status':'NO_VERIFICADO','reason':'DB_IDENTITY_CHANGED'}
    dur=(after['monotonic_ns']-before['monotonic_ns'])/1e9
    if dur <= 0 or dur > 60:
        return {'status':'NO_VERIFICADO','reason':'INTERVAL_UNVERIFIED'}
    psi={}
    for kind,row in before['psi'].items():
        d=_delta(row,after['psi'][kind]); psi[kind]={k:round(v/(dur*1e4),4) for k,v in d.items()} if d is not None else None
    host_ticks=_delta(before['cpu'],after['cpu'])
    host_cpu=None
    if host_ticks and sum(host_ticks.values())>0:
        total=sum(host_ticks.values())
        host_cpu={'busy_excluding_wait_steal_percent':round(100*sum(host_ticks[k] for k in ('user','nice','system','irq','softirq'))/total,4),
                  **{k+'_percent':round(100*host_ticks[k]/total,4) for k in ('idle','iowait','steal')}}
    disk_before,disk_after=before['disk_device'],after['disk_device']
    disk=None
    if disk_before and disk_after:
        disk=_delta({k:v for k,v in disk_before.items() if k!='in_flight'},
                    {k:v for k,v in disk_after.items() if k!='in_flight'})
        if disk is not None:
            disk['mean_activity_percent']=round(disk['io_ms']/dur/10,4)
    roles={}
    for role,a in before['roles'].items():
        b=after['roles'][role]
        if not a or not b or not a['_inode'] or (a['_inode'],a['_cgroup'])!=(b['_inode'],b['_cgroup']):
            roles[role]=None;continue
        roles[role]={'cpu_delta':_delta(a['cpu'],b['cpu']),'memory_events_delta':_delta(a['memory_events'],b['memory_events']),
                     'memory_bytes_start':a['memory_current'],'memory_bytes_end':b['memory_current'],
                     'io_delta':_delta(a['io'],b['io'])}
        cpu=roles[role]['cpu_delta']
        if cpu and 'usage_usec' in cpu:roles[role]['effective_cpu_cores_mean']=round(cpu['usage_usec']/dur/1e6,4)
    memory_ok=all(isinstance(z,dict) and set(z)=={'MemTotal','MemAvailable','SwapTotal','SwapFree'} for z in (before['memory_kib'],after['memory_kib']))
    swap=_delta(before['vmstat'],after['vmstat'])
    complete=(host_cpu is not None and all(v is not None for v in psi.values()) and disk is not None
              and memory_ok and isinstance(swap,dict) and set(swap)=={'pswpin','pswpout'}
              and before['wal_bytes'] is not None and after['wal_bytes'] is not None
              and all(x and all(v is not None for v in x.values()) for x in roles.values()))
    return {'status':'OBSERVED' if complete else 'OBSERVED_PARTIAL',
            'scope':'HOST_AND_VERIFIED_ROLE_DELTAS_NOT_TRANSACTION_CAUSATION','elapsed_s':round(dur,6),
            'host_psi_percent':psi,'host_cpu':host_cpu,'host_memory_kib_start':before['memory_kib'],'host_memory_kib_end':after['memory_kib'],
            'host_swap_page_delta':swap,'exact_db_device_delta':disk,
            'wal_bytes_start':before['wal_bytes'],'wal_bytes_end':after['wal_bytes'],
            'database_bytes_start':before['database_bytes'],'database_bytes_end':after['database_bytes'],
            'roles':roles}


# Narrow, bounded role snapshots; no PID, argv, credential or raw log exported.
def _proc_sample(pid, cgroup, container):
    proc=Path('/proc')/str(pid)
    if parse_cgroup(_bounded_file(proc/'cgroup',8192)) != cgroup:
        raise ValueError('CGROUP_MISMATCH')
    data=_bounded_file(proc/'stat',16384).rsplit(')',1)[1].split()
    cpu_ticks=int(data[11])+int(data[12])
    birth=int(data[19])
    rss_kib=int(data[21])*os.sysconf('SC_PAGE_SIZE')//1024
    argv=safe_read(proc/'cmdline',MAX_CMDLINE_BYTES).rstrip(b'\0').split(b'\0')
    cwd=verified_app_cwd(proc)
    exe=_read_best(lambda:Path(os.readlink(proc/'exe')).name)
    role=(_read_best(lambda:allowed_role([x.decode('utf-8') for x in argv],cwd,container))
          if isinstance(exe,str) and PYTHON_BASENAME.fullmatch(exe) else 'UNKNOWN') or 'UNKNOWN'
    pss=_read_best(lambda:parse_flat(_bounded_file(proc/'smaps_rollup'),('Pss',)).get('Pss'))
    io=_read_best(lambda:parse_flat(_bounded_file(proc/'io',8192),('rchar','wchar','read_bytes','write_bytes')))
    later=_bounded_file(proc/'stat',16384).rsplit(')',1)[1].split()
    if int(later[19])!=birth:raise ValueError('PID_REUSED')
    return (pid,birth),dict(role=role,cpu_ticks=cpu_ticks,rss_kib=rss_kib,pss_kib=pss,io=io)

_old_snapshot=resource_snapshot
_old_delta=resource_delta
def resource_snapshot(db,pids):
    result=_old_snapshot(db,pids)
    processes={}
    visibility={}
    for name, pid in pids.items():
        cg=_read_best(lambda:parse_cgroup(_bounded_file(Path('/proc')/str(pid)/'cgroup',8192)))
        members=_read_best(lambda:[int(x) for x in _bounded_file(cg/'cgroup.procs',8192).split()]) if cg else None
        if members is None or not members or len(members)>64:
            visibility[name]='NO_VERIFICADO'
            continue
        known=0
        for member in members:
            sample=_read_best(lambda:_proc_sample(member,cg,name))
            if sample is not None:
                key,row=sample
                row['container']=name
                processes[key]=row
                known+=1
        visibility[name]='OBSERVED' if known==len(members) else 'PARTIAL'
    result['_processes']=processes
    result['_visibility']=visibility
    return result

def resource_delta(before,after):
    result=_old_delta(before,after)
    span=(after['monotonic_ns']-before['monotonic_ns'])/1e9
    if not 0<span<=60:return result
    old,new=before['_processes'],after['_processes']
    rows=[]
    for key in old.keys()&new.keys():
        x,y=old[key],new[key]
        if x['role']!=y['role'] or x['container']!=y['container']:continue
        if y['cpu_ticks']<x['cpu_ticks']:continue
        rows.append({'role':y['role'],'container':y['container'],
            'cpu_cores_mean':round((y['cpu_ticks']-x['cpu_ticks'])/os.sysconf('SC_CLK_TCK')/span,5),
            'rss_kib_start':x['rss_kib'],'rss_kib_end':y['rss_kib'],
            'pss_kib_start':x['pss_kib'],'pss_kib_end':y['pss_kib'],
            'io_delta':_delta(x['io'],y['io'])})
    result['process_role_census']={'state':'OBSERVED' if rows else 'NO_VERIFICADO',
      'visibility_start':before['_visibility'],'visibility_end':after['_visibility'],
      'processes_new':len(new.keys()-old.keys()),'processes_gone':len(old.keys()-new.keys()),
      'matching_pids_births':len(rows),'rows':sorted(rows,key=lambda x:(-x['cpu_cores_mean'],x['role'])),
      'scope':'TWO_COUNTER_SNAPSHOTS_WITH_EXACT_CGROUP_PID_BIRTH_NOT_SQL_CAUSATION'}
    return result

def bounded_cadence():
    from scripts.rc6_iol_installed_inventory import _scheduler_inventory
    result=_scheduler_inventory()
    active=[r['service_expected'] for r in result['timers'].values() if r.get('active')=='active' and r.get('binding')=='MATCH']
    result={'state':result['state'],'timers':result['timers'],'services':result['services'],
         'observed_units':result['observed_units'],'requested_units':result['requested_units']}
    # Only structured manager metadata, never MESSAGE or environment. No access
    # means NO_VERIFICADO and no inference from an empty journal.
    import subprocess
    if not active or len(active)>34:return result
    try:
        cmd=['/usr/bin/journalctl','--no-pager','--quiet','--output=json',
             '--output-fields=UNIT,MESSAGE_ID,JOB_TYPE,JOB_RESULT,__REALTIME_TIMESTAMP',
             '--since=2026-12-21 13:00:00 UTC','--lines=3000']
        for name in active:cmd+=['--unit',name]
        p=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=5,check=False)
        if p.returncode or len(p.stdout)>4*1024*1024:raise ValueError('JOURNAL_UNVERIFIED')
        lines=p.stdout.splitlines();events={name:[] for name in active}
        allowed_ids={'7d4958e842da4a758f6c1cdc7b36dcc5':'STARTING',
                     '39f53479d3a045ac8e11786248231fbf':'STARTED'}
        for line in lines:
            event=json.loads(line)
            unit=event.get('UNIT')
            stamp=event.get('__REALTIME_TIMESTAMP')
            if not isinstance(unit,str) or unit not in events or not isinstance(stamp,str) or not stamp.isdigit():continue
            label=allowed_ids.get(event.get('MESSAGE_ID'))
            if label:events[unit].append({'event':label,'at_utc':datetime.fromtimestamp(int(stamp)/1e6,timezone.utc).isoformat()})
        result['journal']={'status':'OBSERVED_PARTIAL' if any(events.values()) else 'NO_VERIFICADO',
           'lines_seen':len(lines),'capped':len(lines)>=3000,'unit_start_events':events,
           'scope':'VISIBLE_STRUCTURED_START_EVENTS_ONLY_NOT_PROOF_OF_COMPLETE_JOURNAL'}
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        result['journal']={'status':'NO_VERIFICADO'}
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
    pids={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        pids[role]=ctr["State"].get("Pid")
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    # Verify the exact host database identity before sampling. Never open a writable DB.
    dbpath=ROOT/DB_RELATIVE
    assert database_snapshot(dbpath)==state["database"]
    ctr=manager.check_role(state,"observer")
    # Start and end resource samples bracket exactly the existing lock census.
    # A failed optional metric is typed unknown, never fabricated or an
    # excuse to omit the lock sample or real-order counter check.
    before=_read_best(lambda:resource_snapshot(dbpath,pids))
    locks=lock_census(dbpath.with_name(dbpath.name+"-shm"),ctr["State"].get("Pid"))
    after_pids={role:manager.check_role(state,role)["State"].get("Pid") for role in pids}
    after=_read_best(lambda:resource_snapshot(dbpath,after_pids))
    resources=(_read_best(lambda:resource_delta(before,after)) if before and after and pids==after_pids else None)
    if resources is None:resources={"status":"NO_VERIFICADO","reason":"RESOURCE_SNAPSHOT_OR_ROLE_PID_UNVERIFIED"}
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=15)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    output["scheduler"] = _read_best(bounded_cadence) or {"state":"NO_VERIFICADO"}
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True,roles=roles,lock_census=locks,resources=resources,days=[{"session_date_art":datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()}])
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



