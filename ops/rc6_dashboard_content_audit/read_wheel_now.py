"""Read only the installed PAPER scenario and the session of 15 December 2026 for issue 1093."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = r'''from datetime import datetime, timezone
from decimal import Decimal
import hashlib, json, os, re, sys, sqlite3
from cg_paper_workspace import database_path
from rc6_iol_daily_eod import read_receipt, receipt_path, _read, digest
from rc6_iol_daily_bar import valid_normalization_diagnostic
assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
os.nice(8)
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert "2026-12-15T09:45"<=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-15T19:00"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    import time
    from pathlib import Path
    from collections import Counter,defaultdict
    import rc6_paper_admission_gate as admission
    import rc6_sector_coverage as sectors
    import ak_byma_calendar as calendar
    from co_market_sessions_hf6 import byma_paper_spot_phase, TZ
    from rc6_ppi_future_contract_policy import paper_session_state
    from rc6_dynamic_universe.common import digest as evidence_digest
    from rc6_validation_runtime import bind_deploy,read_object,SCHEDULER_REF,_scheduler_evidence
    from rc6_fund_nav_history import observed_history
    deadline=time.monotonic()+4
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
    db.execute("PRAGMA temp_store=MEMORY")
    db.row_factory=sqlite3.Row
    db.execute("BEGIN")
    def safe(value):
        if isinstance(value,str):
            if re.fullmatch("Aprendiendo serie: [0-9]{1,3}/[0-9]{1,3} muestras",value):return 'SIGNAL_WARMUP'
            if value=="Score paper debajo del umbral versionado":return 'BASELINE_SCORE_THRESHOLD'
            if value=="Todos los portones aprobaron; compra simulada registrada":return "PAPER_SIMULATED_BUY"
            match=re.fullmatch(r"Portón patrimonial/liquidez: (riesgo|caja|profundidad|tope_posicion|exposicion_total) dejó cantidad ejecutable en 0(?:\.0+)?",value)
            if match:return "NO_LOT_"+match[1].upper()
            match=re.fullmatch(r"STRATEGY_NOT_VALIDATED: (FI_[A-Z0-9_]{3,78})",value)
            if match:return match[1]
            if value=="Momentum positivo y friccion admisible":return 'MOMENTUM_SPREAD_OK'
        if value is None:return None
        if isinstance(value,str) and re.fullmatch(r"[A-Z0-9_\-+./$%&() ÁÉÍÓÚÑ]{1,100}",value):return value
        return "HASH-"+hashlib.sha256(str(value).encode()).hexdigest()[:24]
    def stamp(x):
        return datetime.fromisoformat(x).isoformat() if x else None
    def state():
        return tuple(db.execute("select mode,real_orders_sent from observer_state where id=1").fetchone())
    assert state()==("PRODUCTION_PAPER",0)
    local=now.astimezone(TZ)
    check=admission.paper_admission_check(now=now)
    report=dict(weekday=calendar.es_dia_habil_operativo(local.date()),spot=byma_paper_spot_phase(now),
             futures=paper_session_state(now),admission=[check.allowed,safe(check.reason),safe(check.source)])
    marker=bind_deploy(path.parent.parent,build=sys.argv[1],tree=sys.argv[2],now=now)
    assert marker["real_orders_sent"]==0
    sched=read_object(path.parent.parent/SCHEDULER_REF)
    report["scheduler"]=[stamp(sched.get("recorded_at")),len(sched.get("timers",[])),_scheduler_evidence(sched,now,marker)]
    def observe(name, fn):
        try:
            value=fn()
            json.dumps(value,allow_nan=False)
            report[name]=value
        except Exception as exc:
            import traceback
            tb=traceback.extract_tb(exc.__traceback__)
            report[name]=dict(state="NO_VERIFICADO", error=type(exc).__name__,
                sqlite_code=getattr(exc,"sqlite_errorname",None),
                location=[t.lineno for t in tb if t.filename=="<read-only-probe>"][-3:],
                reason=str(exc) if re.fullmatch(r"[A-Z_0-9]{4,96}",str(exc)) else None)
    report["check"]=[check.allowed,safe(check.reason),safe(check.source),
                     check.receipt_at.isoformat() if check.receipt_at else None,safe(check.t10_state)]
    start="2026-12-15T13:30:00+00:00"
    db.rollback()
    def resource_times():
        from scripts.porota_rootless_host import read_controller_health
        import os
        def read():
            h=read_controller_health("/app/data/paper_v17/artifacts/observer_v17.db/runtime-health.json", provider="IOL_REST",shadow_isolated=True)
            assert h and (h["source_sha"],h["candidate_tree_sha"])==tuple(sys.argv[1:3]) and h["roles_match"]
            workers={worker['pid']:role for role,worker in h['children'].items() if worker.get('alive') is True}
            items={}
            for location in list(Path("/proc").iterdir())[:512]:
                if not location.name.isdecimal() or int(location.name)==os.getpid():continue
                try:
                    pid=int(location.name)
                    raw=(location/'stat').read_text().rsplit(") ",1)[1].split()
                    body=(location/'status').read_text()
                    usage={key:int(kb) for key,kb in re.findall(r'^(VmRSS|RssAnon|VmSwap|VmHWM):\s+(\d+) kB$',body,re.M)}
                    if not usage:continue
                    usage.update(cpu=int(raw[11])+int(raw[12]),major=int(raw[9]))
                    name=workers.get(pid,'controller' if pid==1 else 'auxiliary')
                    items[(pid,raw[19])]=[name,usage]
                except (IndexError,ValueError,OSError):pass
            return time.monotonic(),items
        a,first=read()
        time.sleep(5)
        b,last=read()
        timing=defaultdict(Counter)
        for uid,(name,x) in last.items():
            bucket=timing[name]
            bucket.update({k:v for k,v in x.items() if k not in ('cpu','major')})
            bucket["n"]+=1
            if uid not in first or first[uid][0]!=name:continue
            bucket['continuous']+=1
            was=first[uid][1]
            bucket['cpu_ms']+=round((x['cpu']-was['cpu'])*1000/os.sysconf('SC_CLK_TCK'),2)
            bucket["major_faults"]+=x['major']-was['major']
        return dict(seconds=round(b-a,3),memory_unit="KiB",by_worker=timing)
    observe("worker_usage",resource_times)
    deadline=time.monotonic()+3
    def exposure_now():
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        EXPOSURES=(("spot","paper_positions","OPEN"),("caucion","paper_cauciones","OPEN"),("future","paper_future_positions","ACTIVE"))
        open_now={family:db.execute("SELECT count(*) FROM "+table+" WHERE status=?",(status,)).fetchone()[0] for family,table,status in EXPOSURES}
        risk_hooks=[(safe(t.upper()),safe(n.upper())) for t,n in db.execute("SELECT tbl_name,name FROM sqlite_master WHERE type='trigger' AND tbl_name IN ('paper_daily_risk','paper_risk_capital','paper_exit_intents','paper_events')")]
        curr=Counter()
        for st,n in db.execute("SELECT state,count(*) FROM paper_family_lifecycle WHERE family='FCI' GROUP BY 1"):curr[safe(st)]+=n
        active=[]
        for a,b,c,h,i,j,k in db.execute("""SELECT p.symbol,p.asset_class,p.opened_at,x.state,x.cause,x.supervised_at,p.features_json
             FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id) WHERE p.status='OPEN' LIMIT 32"""):
            terms=json.loads(k).get('exit_policy') or {}
            active.append(dict(symbol=safe(a),family=safe(b),at=stamp(c),state=safe(h),cause=safe(i),supervised=stamp(j),eod=stamp(terms.get("eod_at")),policy=safe(terms.get("eod_disposition"))))
        return dict(active=active,open_by_family=open_now,by_fund_state=curr,risk_hooks=risk_hooks)
    observe("exposure_now",exposure_now)
    def exit_check():
        from types import SimpleNamespace
        from bm_exit_supervisor import _iol_reader_proof_error
        fields=db.execute("select heartbeat_at,state,detail from paper_exit_reader_state where id=1").fetchone()
        point=datetime.now(timezone.utc)
        detail=fields[2] or ""
        why=_iol_reader_proof_error(db,SimpleNamespace(path=path),detail,point)
        clocks={}
        for nm in ("paper_exit_reader_state","paper_supervisor_state"):
            hb,st=db.execute("select heartbeat_at,state from "+nm+" where id=1").fetchone()
            clocks[nm]=[stamp(hb),safe(st),round((datetime.now(timezone.utc)-datetime.fromisoformat(hb)).total_seconds(),3)]
        return dict(at=point.isoformat(),pulse=clocks,proof=safe(why or "OK"),
            timing=dict(re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]+)",detail)),
            active=db.execute("""SELECT count(*) from paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN')""").fetchone()[0])
    observe("exit_check",exit_check)
    def latest():
        from rc6_dynamic_universe.iol_capacity import read_cycles,safe_iol_capacity
        cut=datetime.now(timezone.utc)
        cycles=read_cycles(db,through=cut)
        rep=safe_iol_capacity(cycles,as_of=cut)
        vals=[]
        for i,begin,end,body in db.execute("SELECT id,started_at,finished_at,CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail END FROM universe_cycle_metrics ORDER BY id DESC LIMIT 12"):
            if datetime.fromisoformat(begin)<datetime.fromisoformat(sys.argv[4]):break
            try:
                obj=json.loads(body[body.index("{"):])
                scan=obj["paper_family_scan"]
                assert (scan.get('source_sha'),scan.get('source_tree'))==tuple(sys.argv[1:3])
                plan=obj["active_plan"]
                sel=plan.get("iol_shadow_selection") or {}
                cycle=obj.get("iol_capacity_cycle") or {}
                vals.append(dict(id=i,end=stamp(end),hold=safe(scan.get("hold_reason")),pairs=len(cycle.get("pairs",[])),measured=sel.get("measured_limit"),funded="funded_dispatch" in cycle,
                    applied=sel.get("applied_limit"),started=sel.get("promoted_started"),fresh=sel.get("promoted_fresh"),
                    causes=[safe(v)for v in sel.get("reason_codes",[])],
                    auth=cycle.get("authenticated"),sub=cycle.get("subscribed"),rate_limited=cycle.get("rate_limited_attempts")))
            except (ValueError,TypeError,IndexError,KeyError,AttributeError,AssertionError):vals.append(dict(id=i,invalid=True))
        return dict(through=cut.isoformat(),recent=vals,current_limit=rep["safe_limit"],status=safe(rep["status"]),causes=[safe(v)for v in rep["reason_codes"]])
    observe("latest",latest)
    db.rollback()
    deadline=time.monotonic()+.5
    assert state()==("PRODUCTION_PAPER",0)
    print(json.dumps(dict(page=int(sys.argv[3]),observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report),
                     separators=(",",":"),allow_nan=False))
'''

PROBE = r'''import json,sys,traceback
try:
    exec(compile(sys.argv[5],"<read-only-probe>","exec"))
except Exception as e:
    lines=[x.lineno for x in traceback.extract_tb(e.__traceback__) if x.filename=="<read-only-probe>"]
    print(json.dumps(dict(probe_error=type(e).__name__,line=lines[-1] if lines else 0)))
'''


def scheduler(user,current):
    import subprocess
    from datetime import datetime,timezone
    from scripts.porota_rootless_host import read_regular
    from scripts.porota_rootless_jobs import PREOPEN, IOL_HEALTH, INMARKET, PREOPEN_T10_FILE, PREOPEN_T10_COORDINATES
    units=[PREOPEN,IOL_HEALTH,INMARKET,"porota-candle-integrity-rc6.service","porota-local-eod-history-rc6.service","porota-snapshot-postclose-rc6.service","porota-byma-morning-watch-rc6.service","porota-snapshot-preopen-rc6.service","porota-iol-shadow-collector-rc6.service"]
    def run(cmd):
        return subprocess.run(cmd,cwd="/",env=user.environment(),capture_output=True,text=True,timeout=4)
    def redact(x):
        if type(x) in (int,bool) or x is None:return x
        if isinstance(x,str): return x if re.fullmatch(r"[-A-Za-z_0-9:.+]{1,100}",x) else None
        if type(x)==list:return [redact(v) for v in x[:24]]
        if type(x)==dict:return {k:redact(v) for k,v in x.items() if re.fullmatch("[a-z_]{1,50}",k)}
    def fields(row,names):return {k:redact(row.get(k)) for k in names.split() if k in row}
    report={}
    p=user.state/PREOPEN_T10_FILE
    try:
        if not p.exists():report["scheduled"]={"state":"ABSENT"}
        else:
            t=json.loads(read_regular(p,8192))
            a=fields(t,"schema state phase session_date_ar started_at generated_at exit_code admission_result preopen_red_checks preopen_red_reasons reason")
            a["matching"]={k:current[k]==t.get(k) for k in PREOPEN_T10_COORDINATES}
            report["scheduled"]=a
    except Exception as exc:report["scheduled"]={"state":"NO_VERIFICADO","error":type(exc).__name__}
    try:
        timed=units+[u.replace(".service",".timer") for u in units]
        keys="Id LoadState ActiveState SubState Result LastTriggerUSec NextElapseUSecRealtime ExecMainStartTimestamp ExecMainExitTimestamp ExecMainStatus"
        r=run(["/usr/bin/systemctl","show","--no-pager","--property="+keys.replace(" ",","),*timed])
        report["systemctl"]=r.returncode
        report["units"]={}
        for block in r.stdout.strip().split("\n\n"):
            v=dict(l.split("=",1) for l in block.splitlines() if "=" in l)
            if v.get("Id") in timed:report["units"][v["Id"]]={k:v[k][:72] for k in keys.split() if k in v}
    except Exception as exc:report["systemctl"]=type(exc).__name__
    try:
        r=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-15 12:35:00 UTC","-n","155",
              *["--unit="+u for u in units]])
        lines=r.stdout.splitlines()
        report["journal"]={"code":r.returncode,"sampled":len(lines),"receipts":[]}
        for line in lines:
            try:
                event=json.loads(line)
                d=json.loads(event.get("MESSAGE",""))
                if d.get("schema")!="porota.rootless.job.v1":continue
                if d.get("unit") is None and d.get("state")=="SKIPPED" and d.get("failure_signature")=="DEPLOY_IN_PROGRESS":
                    d["unit"]=event.get("_SYSTEMD_UNIT")
                if d.get("unit") not in units:continue
                item=fields(d,"unit state exit_code failure_signature preopen_red_checks preopen_red_reasons")
                item["at"]=datetime.fromtimestamp(int(event["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
                item["match"]=d.get("source_sha")==SOURCE and d.get("image_id")==IMAGE
                item["commands"]=[fields(c,"result source exit_code http_status") for c in d.get("commands",[]) if type(c)==dict][:5]
                item["funds"]=fields(d.get("fci_pending_nav") or {},"state reason checked_at wire_calls oauth_calls steps observed unavailable nav_values remaining")
                item["recovery"]=fields(d.get("paper_recovery") or {},"result reason exit_code preopen_red_checks preopen_red_reasons t10_timer_state t10_state")
                report["journal"]["receipts"].append(item)
            except (ValueError,KeyError,TypeError,AttributeError):continue
    except Exception as exc:report["journal"]={"state":"NO_VERIFICADO","error":type(exc).__name__}
    return report

def on_host():
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if (source/"ops/policy/rc6-iol-daily-reconciliation-v1.json").exists():
        raise ValueError("OLD_POLICY_PRESENT")
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    import time
    started=time.monotonic()
    with scheduler_lock(user):
        current,_=read_release_state(user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        if (current["operating_mode"],current["execution_mode"],current["shadow_isolated"],
                current["real_orders_sent"])!=("PRODUCTION_PAPER","SIMULATION",True,0):
            raise ValueError("PAPER_GUARD_MISMATCH")
    locked_seconds=round(time.monotonic()-started,3)
    # The release and its pinned container IDs are immutable. Never hold
    # deploy.lock while querying the journal, inspecting SQLite or reading ranks.
    manager,verified,_=verified_host(ROOT,user)
    if current!=verified:raise ValueError("INSTALLED_RELEASE_CHANGED")
    import shutil
    hosts={}
    known_pids={}
    for role in ("observer","dashboard","shadow"):
        container=manager.check_role(current,role)
        state=container["State"]
        known_pids[role]=state.get("Pid")
        assert state["Running"] and container.get("Image")==IMAGE
        config=container["HostConfig"]
        hosts[role]=dict(started=state.get("StartedAt"),oom=state.get("OOMKilled"),
            restarts=container.get("RestartCount"),memory=config.get("Memory"),
            nano_cpus=config.get("NanoCpus"),cpu_quota=config.get("CpuQuota"))
    mem={k:int(v)*1024 for k,v in re.findall(r"^(MemAvailable|MemTotal|SwapTotal|SwapFree):\s+(\d+) kB$",
                                           Path("/proc/meminfo").read_text(),re.M)}
    payload={"chunks":[],"resources":dict(cpus=os.cpu_count(),load=os.getloadavg(),memory=mem,
            store_available=shutil.disk_usage(user.store).free,data_available=shutil.disk_usage(ROOT/"data").free,
            roles=hosts)}
    def host_sample():
        def counters():
            cpu=[int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
            vm={k:int(v) for k,v in (line.split() for line in Path("/proc/vmstat").read_text().splitlines())
                if k in ("pswpin","pswpout","pgmajfault","oom_kill")}
            psi={}
            for name in ("cpu","memory","io"):
                location=Path("/proc/pressure")/name
                if location.is_file():
                    for line in location.read_text().splitlines():
                        if line.startswith(("some ","full ")):
                            psi[name+"_"+line.split()[0]]=int(line.split("total=")[1])
            sample={}
            for name,group in groups.items():
                try:
                    vals={k:int(v) for k,v in (s.split() for s in (group/"cpu.stat").read_text().splitlines()) if k in ("usage_usec","nr_throttled","throttled_usec")}
                    for field in ("memory.current","memory.swap.current"):
                        if (group/field).is_file():vals[field]=int((group/field).read_text())
                    sample[name]=vals
                except (ValueError,FileNotFoundError,OSError,PermissionError):pass
            return (time.monotonic(),cpu,vm,psi,sample)
        groups={}
        for role,pid in known_pids.items():
            try:
                if type(pid)!=int or pid<1:continue
                line=next(x for x in Path(f"/proc/{pid}/cgroup").read_text().splitlines() if x.startswith("0::/"))
                folder=Path("/sys/fs/cgroup")/line[4:]
                if ".." in folder.parts or not folder.is_relative_to("/sys/fs/cgroup"):continue
                if current["roles"][role] in folder.name and folder.resolve()==folder:groups[role]=folder
            except (StopIteration,ValueError,OSError,PermissionError):continue
        def delta(a,b):return {k:b[k]-v for k,v in a.items() if k in b and b[k]>=v}
        a=counters()
        time.sleep(5)
        b=counters()
        elapsed=b[0]-a[0]
        raw=[j-i for i,j in zip(a[1],b[1])]
        div=sum(raw)
        assert div>0
        by_role={}
        for role,x in a[4].items():
            y=b[4].get(role) or {}
            d=delta(x,y)
            if "usage_usec" not in d:continue
            by_role[role]=dict(cpu_cores=round(d["usage_usec"]/elapsed/1000000,3),
                throttled_us=d.get("throttled_usec"),periods_throttled=d.get("nr_throttled"),
                bytes_ram=y.get("memory.current"),bytes_swap=y.get("memory.swap.current"))
        return dict(seconds=round(elapsed,3),cpu_busy_pct=round(100*(div-raw[3]-raw[4]-raw[7])/div,1),
                    io_wait_pct=round(100*raw[4]/div,1),steal_pct=round(100*raw[7]/div,1),
                    stall_percent={k:round(v/elapsed/10000,2) for k,v in delta(a[3],b[3]).items()},
                    vm_change=delta(a[2],b[2]),by_role=by_role)
    try:
        payload["resources"]["pressure"]=host_sample()
    except (OSError,ValueError,IndexError,TypeError) as exc:
        payload["resources"]["pressure"]=dict(error=type(exc).__name__)
    from scripts.porota_rootless_host import paper_exit_handoff, Hold
    try:
        carried={}
        with paper_exit_handoff(ROOT / DB_RELATIVE,current["database"],allow_native_fund_handoff=True,
                                carried_by_state=carried,read_only=True) as count:
            payload["handoff"]=dict(state="FLAT_EXCEPT_NATIVE_FUNDS",pending=count,carried=carried)
    except Hold as exc:
        payload["handoff"]=dict(state="HOLD",code=str(exc) if re.fullmatch(r"[A-Z0-9_]{1,110}",str(exc)) else "UNVERIFIED")
    except Exception as exc:
        payload["handoff"]=dict(state="NO_VERIFICADO",code=type(exc).__name__)
    payload["schedule"]=scheduler(user,current)
    payload["scheduler_lock_seconds"]=locked_seconds
    for top in (34,):
        result=manager.docker.command_result("container","exec",current["roles"]["observer"],
               "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,OBSERVER,timeout=58)
        if result.returncode:
            import re as pattern
            positions=pattern.findall(r'File "<string>", line ([0-9]{1,4})',str(result.stderr))
            if positions:
                return dict(state="BLOQUEADO",read_only=True,line=int(positions[-1]))
            raise ValueError("OBSERVER_READ_UNVERIFIED")
        page=json.loads(result.stdout)
        if page.get("probe_error"):
            return dict(page,state="BLOQUEADO",read_only=True)
        assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
        payload["chunks"].append(page)
    import subprocess
    from datetime import datetime,timezone
    unit=current['roles']['observer']
    if not re.fullmatch("[0-9a-f]{64}",unit):raise ValueError("INVALID_ROLE")
    cutoff=datetime.fromisoformat(INSTALLED).astimezone(timezone.utc).isoformat().replace("+00:00","Z")
    c=("/usr/bin/docker","--host",f"unix://{user.socket}","logs","--timestamps","--since",cutoff,"--tail","12000",unit)
    output=subprocess.run(c,cwd="/",env=user.environment(),capture_output=True,timeout=7)
    if output.returncode or len(output.stdout)+len(output.stderr)>12*1024*1024:
        raise ValueError("LOG_READ_LIMIT")
    lines=(output.stdout+b"\n"+output.stderr).decode("utf-8","replace").splitlines()
    notices=[]
    for line in lines:
        if "SCANNER_METRICS_DEFERRED" not in line:continue
        try:entry=json.loads(line[line.index("{"):])
        except (ValueError,TypeError):continue
        if not isinstance(entry,dict) or entry.get("stage")!="UNIVERSE":continue
        notices.append(dict(stage="UNIVERSE",at=datetime.fromisoformat(entry["observed_at"]).isoformat(),
            end=datetime.fromisoformat(entry["finished_at"]).isoformat(),
            counts={k:v for k,v in entry.items() if k in ("selected","ok","failed","sqlite_errorcode") and type(v)==int}))
    payload["logs"]=dict(n=len(lines),deferred=notices[-60:],
        counts={k:sum(k in line for line in lines) for k in ("SCANNER_METRICS_DEFERRED","SCANNER_HEALTH_DEFERRED","SCANNER_HEALTH_PERSISTED","Traceback (most recent call last)","OperationalError","ProgrammingError","MemoryError","HTTP_401","HTTP_429","SCANNER_TIMEOUT")})
    deferred={}
    for line in lines:
        if not any(event in line for event in ('SCANNER_HEALTH_DEFERRED','SCANNER_HEALTH_PERSISTED')):continue
        try: item=json.loads(line[line.index("{"):])
        except (ValueError,TypeError):continue
        name=item.get("component") if isinstance(item,dict) else None
        if name not in ("IOL_REST_AUTH","IOL_REST_MARKETDATA","PAPER_FOCUS_COVERAGE","PAPER_SPOT_PIT_READINESS","PAPER_SIGNAL_SAMPLING","PAPER_SIGNAL_ROTATION"):continue
        stamp=item.get("observed_at")
        if not isinstance(stamp,str) or not re.fullmatch(r"[0-9T:.+Z-]{19,40}",stamp):continue
        bucket=deferred.setdefault(name,{"n":0,"first":stamp,"last":stamp,"persisted":0})
        if item.get("event")=="SCANNER_HEALTH_PERSISTED":
            bucket["persisted"]+=1
            at=item.get("persisted_at")
            if isinstance(at,str) and re.fullmatch(r"[0-9T:.+Z-]{19,40}",at):bucket.setdefault("first_persisted",at)
            continue
        bucket["n"]+=1
        bucket["last"]=stamp
    payload["logs"]["health_contention"]=deferred
    frames=[]
    for line in lines:
        match=re.search(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)",line)
        if "Traceback (most recent call last)" in line:
            frames.append(dict(at=match[1]+"Z" if match else None,stack=[],error=None))
            continue
        if not frames or frames[-1]["error"]:continue
        step=re.search(r'File "(?:[^"]*/)?([a-z0-9_]{1,68}\.py)", line ([0-9]{1,6}), in ([\w<>]{1,82})$',line)
        if step and len(frames[-1]["stack"])<32:
            frames[-1]["stack"].append([step[1],int(step[2]),step[3]])
        error=re.search(r" (?:[a-zA-Z0-9_.]+\.)?([A-Za-z]{0,55}(?:Error|Exception|Unavailable|Timeout|Interrupt|Closed|Cancelled|Disconnect))(?:: |$)",line)
        if error:
            frames[-1]["error"]=error[1]
            frames[-1]["category"]=next((x for x in ("DATABASE IS LOCKED","DATABASE TABLE IS LOCKED","DATABASE OR DISK IS FULL","READONLY","DISK I/O","INTERRUPTED","GATEWAY","UNAVAILABLE","TIMEOUT","TIMED OUT","REFUSED","RESOURCE","MEMORY","PIPE","RESET","CLOSED","SQLITE") if x in line.upper()),None)
    payload["logs"]["trace_summary"]=frames[-8:]
    from collections import Counter
    payload['logs']['exceptions']=dict(Counter((re.search(r"\b([A-Za-z_0-9]{1,70}Error)\b",x) or ["UNKNOWN","UNKNOWN"])[1] for x in lines if "Error" in x))
    payload['logs']['sqlite_contention']=sum("database is locked" in x.lower() for x in lines)
    payload['logs']['performance']=dict(Counter(
        (re.search(r"PERFORMANCE_CAPTURE_UNVERIFIED[: ]+([A-Za-z0-9_]{1,42})",line)[1] if re.search(r"PERFORMANCE_CAPTURE_UNVERIFIED[: ]+([A-Za-z0-9_]{1,42})",line) else "UNKNOWN")
        + "_" + "_".join(re.findall(r"\b(?:stage|sqlite_code|reason)=([0-9A-Z_]{1,40})\b",line)[:3])
        for line in lines if "PERFORMANCE_CAPTURE_UNVERIFIED" in line))
    payload["postflight"]=dict(observed_at=payload["chunks"][-1]["observed_at_utc"],source_sha=SOURCE,orders=0)
    if database_snapshot(ROOT / DB_RELATIVE) != current["database"]:raise ValueError("DATABASE_CHANGED_IDENTITY")
    started=time.monotonic()
    with scheduler_lock(user):
        latest,_=read_release_state(user)
        if current != latest:raise ValueError("INSTALLED_RELEASE_CHANGED")
    payload["scheduler_lock_seconds"]+=round(time.monotonic()-started,3)
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",operating_mode=current["operating_mode"],execution_mode=current["execution_mode"],shadow_isolated=current["shadow_isolated"],roles_running=True)


def main():
    sys.path.insert(0,str(Path("installed-code").resolve()))
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3]=="inspect"
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["deployment_sha"] == "6468dfc60eb33c9adc89bf7d6e84cfc6c37f7168" and coordinates["source_tree"] == "6a88a9f34a0248cf5ddb3d5cd554a70138d2b315"
    assert coordinates["source_sha"] == "741f9ff2228129bc6b6fef99d8cc7822830c8435" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:73a34180ced00c954f359657ce1b4655375ee51e29feb111258250824bab08da" and coordinates["attempt"]=="49548847414-1"
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n if reason=='DOCKER_COMMAND_UNAVAILABLE' and getattr(error,'public_details',{}).get('docker_failure',{}).get('result')=='TIMEOUT': reason='READ_ONLY_DOCKER_TIMEOUT'\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=105)
        if received.returncode or len(received.stdout)>8388608:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    if receipt.get("state")!="OBSERVED":
        print("Read-only audit incomplete",sys.argv[3],receipt.get("state"),receipt.get("line"), receipt.get("probe_error"),receipt.get("reason"))
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    missing=[str(part["page"])+"/"+k for part in receipt["chunks"] for k,v in part["report"].items()
             if isinstance(v,dict) and v.get("state")=="NO_VERIFICADO" and ("error" in v or part["page"]==34)]
    if receipt.get("schedule",{}).get("systemctl")!=0:missing.append("scheduler")
    required={34:("exposure_now","latest","exit_check","scheduler")}
    pages={z["page"]:z["report"] for z in receipt["chunks"]}
    for page,keys in required.items():
        missing.extend(str(page)+"/"+k for k in keys if k not in pages.get(page,{}))
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
