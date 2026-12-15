"""Read only the installed PAPER scenario and the session of 14 December 2026 for issue 1093."""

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
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()=="2026-12-14"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    import time
    from pathlib import Path
    from collections import Counter,defaultdict
    from rc6_shadow_runtime import preopen as m
    from rc6_shadow_runtime.worker import session_context
    hist=Path(os.getenv('HIST_DB_PATH',str(Path(os.getenv('DATA_DIR','data'))/'market_history.db')))
    assert hist.is_file()
    ctx=session_context(now)
    assert ctx['session']=='2026-12-15'
    report={}
    base=m._fetch
    entries=[]
    prev=m._read_history_versions
    scope=[]
    def bind(c,t,i,s,k,q,r,l):
        if 'history_versions_v2' in t:scope.append((i,s,k))
        return prev(c,t,i,s,k,q,r,l)
    def timed(c,sql,params,limit,quality,label,**kwargs):
        assert c.execute('PRAGMA query_only').fetchone()[0]==1
        entry={'table':label,'start_ms':round((time.monotonic()-t0)*1000,1)}
        entries.append(entry)
        if label=='history_versions_v2':
            plans=[y[3] for y in c.execute('EXPLAIN QUERY PLAN '+sql,(*params,limit+1))]
            entry.update(indexed=any('idx_history_versions_v2_identity' in t for t in plans),exact=any('settlement=? AND date' in t for t in plans),scan=any('SCAN h' in t for t in plans),prefix=any('symbol=? AND instrument_type=?' in t for t in plans))
        start=time.monotonic()
        try:
            rows=base(c,sql,params,limit,quality,label,**kwargs)
            entry['returned']=len(rows)
            return rows
        except sqlite3.Error as ex:
            entry['error']=getattr(ex,'sqlite_errorname',type(ex).__name__)
            raise
        finally:entry['ms']=round((time.monotonic()-start)*1000,1)
    m._fetch=timed
    m._read_history_versions=bind
    t0=time.monotonic()
    pre=m.build_preopen_inputs(path,hist,as_of=now,session_open=ctx['opening'],cutoff=ctx['cutoff'])
    report.update(ms=round((time.monotonic()-t0)*1000,1),stages=entries,failures=pre['quality']['unavailable_sources'],accepted=pre['quality']['accepted_rows'])
    m._fetch=base
    m._read_history_versions=prev
    if scope:
        i,s,k=scope[-1]
        for label,selector in [('short','symbol=? AND instrument_type=? AND settlement=? AND date BETWEEN ? AND ?'),('exact','symbol=? AND instrument_type=? AND market=? AND currency=? AND settlement=? AND date BETWEEN ? AND ?')]:
            v={'keys':0,'rows':0,'matched':0}
            report[label]=v
            start=time.monotonic()
            try:
                with m._source(hist,start+2) as c:
                    assert c.execute('PRAGMA query_only').fetchone()[0]
                    sql="SELECT count(*) FROM history_versions_v2 INDEXED BY idx_history_versions_v2_identity WHERE "+selector
                    keys=sorted(i[0] if label=='exact' else {(u[0],u[1],u[4]) for u in i[0]})
                    for key in keys:
                        if time.monotonic()-start>=2:
                            v["bounded"]=True
                            break
                        n=c.execute(sql,(*key,min(s),max(s))).fetchone()[0]
                        v['keys']+=1
                        v['rows']+=n
                        v['matched']+=int(n>0)
            except sqlite3.Error as e:v['error']=getattr(e,'sqlite_errorname',type(e).__name__)
            v['ms']=round((time.monotonic()-start)*1000,1)
    print(json.dumps(dict(page=int(sys.argv[3]),observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report),allow_nan=False))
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
        r=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-14 11:25:00 UTC","-n","300",
              *["--unit="+u for u in units]])
        lines=r.stdout.splitlines()
        report["journal"]={"code":r.returncode,"sampled":len(lines),"receipts":[]}
        for line in lines:
            try:
                event=json.loads(line)
                d=json.loads(event.get("MESSAGE",""))
                if d.get("schema")!="porota.rootless.job.v1" or d.get("unit") not in units:continue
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
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        if (current["operating_mode"],current["execution_mode"],current["shadow_isolated"],
                current["real_orders_sent"])!=("PRODUCTION_PAPER","SIMULATION",True,0):
            raise ValueError("PAPER_GUARD_MISMATCH")
        for role in ("observer","dashboard","shadow"):
            if manager.check_role(current, role)["State"].get("Running") is not True:
                raise ValueError("ROLE_NOT_RUNNING")
        import shutil
        hosts={}
        for role in ("observer","dashboard","shadow"):
            container=manager.check_role(current,role)
            state=container["State"]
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
        for top in [3]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,OBSERVER,timeout=50)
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
        from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics
        pulse=observe_runtime_metrics(manager,current)
        assert pulse["state"]=="OBSERVED" and pulse["real_orders_sent"]==0
        assert pulse["provider_traffic_generated"]==0 and pulse["read_only"] is True
        obs=pulse["containers"]["observer"]
        shadow=pulse["containers"]["shadow"]
        ctr=obs["controller"]
        workers=ctr["workers"]
        status=shadow["dynamic_shadow"]
        payload["postflight"]=dict(
            observed_at=pulse["observed_at"],source_sha=pulse["source_sha"],
            controller=ctr["state"],roles_match=ctr["roles_match"],fresh=ctr["fresh_within_120s"],
            workers={k:dict(alive=v["pid_alive"],state=v["state"]) for k,v in workers.items()},
            shadow_worker=shadow["worker"]["state"],shadow_alive=shadow["worker"]["pid_alive"],
            live_selection=status.get("live_selection"),shadow_idle=status["idle"],shadow_status=status["status"],publication=status.get("publication_window"),cold_queue=status["cold_queue"],
            gateway=obs["gateway_control"],candles=obs["hot"]["candles"],catalog=obs["hot"]["catalog_refresh"],
            hot=obs["hot"]["state"],cold=obs["cold"]["state"],orders=obs["hot"]["real_orders_sent"],
            containers={k:dict(state=v["state"],oom=v["cgroup"]["memory_events"]["oom"],
                killed=v["cgroup"]["memory_events"]["oom_kill"]) for k,v in pulse["containers"].items()})
        # Keep raw logs on the host. Emit counts of exceptions and HTTP failures only.
        import subprocess
        from datetime import datetime,timezone
        cutoff=datetime.fromisoformat(INSTALLED).astimezone(timezone.utc).isoformat().replace("+00:00","Z")
        payload["postflight"]["logs"]={}
        for role in ("observer","dashboard","shadow"):
            unit=current["roles"][role]
            assert re.fullmatch("[0-9a-f]{64}",unit)
            command=("/usr/bin/docker","--host",f"unix://{user.socket}","logs","--timestamps","--since",cutoff,
                     "--tail","10000",unit)
            try:
                output=subprocess.run(command,cwd="/",env=user.environment(),capture_output=True,timeout=5)
                if output.returncode or len(output.stdout)+len(output.stderr)>8*1024*1024:
                    raise ValueError("LOG_READ_LIMIT")
                lines=(output.stdout+b"\n"+output.stderr).decode("utf-8","replace").splitlines()
                counts={"http_401_403_429":r'HTTP/[0-9.]+[" ]+(?:401|403|429)(?: |$)', "traceback":r"Traceback \(most recent call last\)",
                    "critical":r"(?i)(?:^|\s)(?:FATAL|CRITICAL|ERROR)(?:\s|:|$)",
                    "http5xx":r'HTTP/[0-9.]+[" ]+5[0-9]{2}(?: |$)',
                    "sqlite":r"sqlite3\.(?:Database|Operational|Integrity|Programming)Error",
                    "memory":r"MemoryError|out of memory|no space left on device",
                    "scanner_metrics_deferred":r"SCANNER_METRICS_DEFERRED",
                    "scanner_health_deferred":r"SCANNER_HEALTH_DEFERRED",
                    "scanner_health_persisted":r"SCANNER_HEALTH_PERSISTED"}
                payload["postflight"]["logs"][role]=dict(state="OBSERVED",since=cutoff,
                    lines=sum(bool(line) for line in lines),may_be_truncated=sum(bool(x) for x in lines)>=10000,
                    counts={k:sum(bool(re.search(rx,line)) for line in lines) for k,rx in counts.items()})
                if role=="observer":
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
                    payload["postflight"]["logs"][role]["health_contention"]=deferred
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
                    payload["postflight"]["logs"][role]["trace_summary"]=frames[-8:]
            except (ValueError,OSError,subprocess.TimeoutExpired):
                payload["postflight"]["logs"][role]=dict(state="READ_FAILED")
        latest,_=read_release_state(user)
        if current != latest or database_snapshot(ROOT / DB_RELATIVE) != current["database"]:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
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
    assert coordinates["deployment_sha"] == "905ac3e562de8bff2d7321464fef6add697f46e3" and coordinates["source_tree"] == "3b326fc9abeb6bba8a0653908029630d54ac3528"
    assert coordinates["source_sha"] == "3a446c6d7272f8187f7623e425448c808726f39c" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:03378ce208b9278d7dd5a789ae0583521cb9d8f51e53bbce2500cbf6f346a724" and coordinates["attempt"]=="49444416179-1"
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=130)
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
    report=receipt["chunks"][0]["report"]
    missing=[k for k,v in report.items() if isinstance(v,dict) and v.get("state")=="NO_VERIFICADO"]
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
