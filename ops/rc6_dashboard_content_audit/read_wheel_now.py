"""Read only the installed PAPER scenario and the session of 16 December 2026 for issue 1093."""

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
started = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert "2026-12-16T09:45"<=started.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).isoformat()<"2026-12-16T10:00"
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
    def pin_snapshot(conn, clock):
        conn.execute("BEGIN")
        row=conn.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        assert tuple(row)==("PRODUCTION_PAPER",0)
        return clock()
    now=pin_snapshot(db, lambda: datetime.now(timezone.utc))
    assert started<=now
    local=now.astimezone(TZ)
    assert local.date().isoformat()=="2026-12-16" and 9<=local.hour<10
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
    def incidents():
        from rc6_operational_alerts import _CAUSES, IOL_AUTH, IOL_MARKET
        labels=defaultdict(set)
        for code,text in _CAUSES.items():
            labels[text].add(code.removesuffix("_HOLD"))
        rows=db.execute("""SELECT kind,event_key,created_at,state,sent_at,
                CASE WHEN length(CAST(body AS BLOB))<=3072 THEN body END
            FROM paper_notification_outbox WHERE kind IN ('OPERATIONAL_HEALTH_RED','OPERATIONAL_HEALTH_RECOVERY')
            AND julianday(created_at)>=julianday('2026-12-15T03:00:00+00:00')
            AND julianday(created_at)<=julianday(?) ORDER BY id LIMIT 513""",(now.isoformat(),)).fetchall()
        assert len(rows)<513
        pairs={};standalone=Counter();delays=[]
        for kind,key,created,delivery,sent,body in rows:
            parts=key.split(":")
            if len(parts)!=4 or parts[0]!="operational-health" or parts[1] not in (IOL_MARKET,IOL_AUTH):
                standalone[safe(kind)]+=1
                continue
            category={"OPERATIONAL_HEALTH_RED":"BAD","OPERATIONAL_HEALTH_RECOVERY":"GOOD"}[kind]
            assert parts[2]==category
            event=pairs.setdefault((parts[1],parts[3]),{"component":parts[1]})
            assert category not in event
            event[category]=stamp(created)
            event[category+"_delivery"]=safe(delivery)
            if sent:
                delays.append((datetime.fromisoformat(sent)-datetime.fromisoformat(created)).total_seconds())
            if category=="BAD":
                codes=set()
                for text,causes in labels.items():
                    if text in (body or ""):codes.update(causes)
                event["causes"]=sorted(safe(x) for x in codes) if codes else ["NO_VERIFICADO"]
        for item in pairs.values():
            if "BAD" in item and "GOOD" in item:
                item["seconds"]=round((datetime.fromisoformat(item["GOOD"])-datetime.fromisoformat(item["BAD"])).total_seconds(),3)
        current=db.execute("SELECT incident_key IS NOT NULL,checked_at FROM paper_iol_health_incident WHERE id=1").fetchone()
        return dict(pairs=list(pairs.values()),other=standalone,read=len(rows),delay_max=round(max(delays),3) if delays else None,
            open_incident=bool(current[0]) if current else None,health_at=stamp(current[1]) if current else None)
    deadline=time.monotonic()+2
    observe("incidents",incidents)
    def fund_dates():
        from types import SimpleNamespace
        from rc6_fund_paper_runtime import pending_native_observation,validate_native_lifecycle
        from rc6_fund_nav_history import nav_attempt
        from rc6_fixed_income_paper_model import reference_snapshot
        from rc6_iol_family_reference import fund_daily_read_due
        assert db.execute('PRAGMA query_only').fetchone()[0]==1
        cut=datetime.fromisoformat(sys.argv[6]) if sys.argv[6] else now
        assert cut<=now
        ref=reference_snapshot(SimpleNamespace(path=path))
        root=Path(os.environ.get("POROTA_IOL_SHADOW_ROOT",path.parent.parent/"market"))
        planned=fund_daily_read_due(root=root,db_path=str(path),now=now,pending_only=True)
        plan={k:(v if type(v) in (int,bool) else stamp(v) if k=="retry_not_before" else safe(v)) for k,v in planned.items()
              if k in ("due","status","reason","symbol","required_valuation_date","retry_interval_seconds","pending_symbol","retry_not_before","waiting_obligations")}
        def digest_of(obj):
            return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
        rows=db.execute("""SELECT lifecycle_id, instrument, state FROM paper_family_lifecycle
            WHERE family='FCI' AND (state<>'REDEEMED' OR julianday(updated_at)>=julianday(?))
            ORDER BY lifecycle_id LIMIT 65""",(cut.isoformat(),)).fetchall()
        assert len(rows)<=64
        items=[]
        prefix=[]
        active=[]
        for key,sym,st in rows:
            events=[dict(r) for r in db.execute("""SELECT * FROM paper_family_lifecycle_events
                      WHERE lifecycle_id=? ORDER BY rowid LIMIT 257""",(key,))]
            assert 0<len(events)<=256 and events[-1]["to_state"]==st
            if st!="REDEEMED":active.append((key,len(events),digest_of(events)))
            prior=[r for r in events if datetime.fromisoformat(r["occurred_at"])<=cut]
            assert prior==events[:len(prior)]
            if prior and prior[-1]["to_state"]!="REDEEMED":
                prefix.append((key,len(prior),digest_of(prior)))
            valid=validate_native_lifecycle(db,key,now)
            assert valid["entry"]["symbol"]==sym and valid["state"]==st
            opened=events[0]
            red=next((r for r in events if r['to_state']=='REDEEM_REQUESTED'),None)
            req=red or opened
            date=datetime.fromisoformat(req["occurred_at"]).astimezone(TZ).date().isoformat()
            liab=dict(instrument=sym,detail_json=opened["detail_json"],state=st,
                      opening_at=opened["occurred_at"],redemption_at=red["occurred_at"] if red else None)
            pending=pending_native_observation(liab,now,ref)
            history=ref.get("fci_nav_histories",{}).get(sym)
            read=ref.get("fci_nav_reads",{}).get(sym)
            attempt=nav_attempt(read,sym,"ARS",now,history)
            proof={k:(stamp(v) if k.endswith("_at") else safe(v)) for k,v in attempt.items()
                if k in ("nav_attempt_at","nav_attempt_valuation_date","nav_attempt_state","nav_attempt_reason","nav_attempt_provider_at")}
            if type(attempt.get("nav_attempt_preliminary_rows")) is int:
                proof["preliminary_rows"]=attempt["nav_attempt_preliminary_rows"]
            if isinstance(read,dict):
                proof["exact_day_requested"]=read.get("requested_valuation_date")==date
                diagnostic=read.get("normalization_diagnostic")
                if isinstance(diagnostic,dict) and valid_normalization_diagnostic(diagnostic):
                    proof["diagnostic"]=safe(diagnostic.get("specific_validation_reason"))
                    proof["declared_rows"]=diagnostic.get("declared_row_count")
                    proof["returned_rows"]=diagnostic.get("row_count")
                    dates_seen=diagnostic.get("bar_layout",{}).get("dates",[])
                    proof["shape"]=[{k:t[k] for k in ("rows","unique_source_clocks","distinct_nav_values","distinct_ohlcv_values","before_publication_rows") if type(t.get(k))is int} for t in dates_seen if t.get("valuation_date")==date]
            mark=next((json.loads(r["detail_json"])["mark"] for r in events if r["to_state"]=="NAV_APPLIED"),{})
            if mark:
                assert mark["valuation_date"]==datetime.fromisoformat(opened["occurred_at"]).astimezone(TZ).date().isoformat()
            conf=mark.get("nav_confirmation") or {}
            payouts=[r for r in events if r["to_state"]=="REDEEMED"]
            assert len(payouts)==int(st=="REDEEMED") and sum(r["to_state"]=="REDEEM_REQUESTED" for r in events)<=1
            observed_events=[dict(state=safe(r["to_state"]),at=stamp(r["occurred_at"]),amount=str(Decimal(r["amount"])),
                             review=safe((json.loads(r["detail_json"]).get("review") or {}).get("code")))
                             for r in events if datetime.fromisoformat(r["occurred_at"]).astimezone(TZ).date()==local.date()]
            items.append(dict(symbol=safe(sym),events_today=observed_events,credits=len(payouts),
                principal=str(valid["paid"]),net=str(valid["realized"]) if payouts else None,state=safe(st),requested_day=safe(date),before=len(prior),after=len(events),
                before_state=safe(prior[-1]['to_state']) if prior else None,
                attempt=proof,clock=safe(pending.get("obligation_clock")),nav=safe(pending.get("obligation_nav")),
                due_date=safe(pending.get("redemption_due_date")),applied=safe(mark.get("valuation_date")),
                known=stamp(mark.get("known_at")),native_time=stamp(mark.get("provider_bar_at")),
                confirmation=safe(conf.get("match")),first=stamp(conf.get("first_received_at"))))
        inventory=ref.get("fci_nav_reads",{}) or {}
        assert len(inventory)<=5000
        hash_value=digest_of(prefix)
        return dict(snapshot_at=now.isoformat(),active_digest=digest_of(active),records=items,selected=plan,cut=cut.isoformat(),prior_liabilities=len(prefix),
                    prior_events=sum(i[1] for i in prefix),sha256=hash_value,
                    runtime_receipt_match=hash_value==sys.argv[7] if sys.argv[7] else None)
    deadline=time.monotonic()+4
    observe("fund_dates",fund_dates)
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
    units=[PREOPEN,IOL_HEALTH,INMARKET,"porota-candle-integrity-rc6.service","porota-local-eod-history-rc6.service","porota-snapshot-postclose-rc6.service","porota-byma-morning-watch-rc6.service","porota-snapshot-preopen-rc6.service","porota-iol-shadow-collector-rc6.service","porota-runtime-evidence-rc6.service"]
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
        keys="Id LoadState ActiveState SubState Result LastTriggerUSec LastTriggerUSecMonotonic NextElapseUSecRealtime NextElapseUSecMonotonic ExecMainStartTimestamp ExecMainExitTimestamp ExecMainStatus CPUUsageNSec MemoryPeak MemoryCurrent MemorySwapPeak MemoryAvailable EffectiveMemoryMax"
        r=run(["/usr/bin/systemctl","show","--no-pager","--property="+keys.replace(" ",","),*timed])
        report["systemctl"]=r.returncode
        report["units"]={}
        for block in r.stdout.strip().split("\n\n"):
            v=dict(l.split("=",1) for l in block.splitlines() if "=" in l)
            if v.get("Id") in timed:report["units"][v["Id"]]={k:v[k][:72] for k in keys.split() if k in v}
    except Exception as exc:report["systemctl"]=type(exc).__name__
    try:
        r=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-16 03:00:00 UTC","-n","155",
              *["--unit="+u for u in units]])
        preopen=run(["/usr/bin/journalctl","--no-pager","-o","json","--since","2026-12-15 12:40:00 UTC",
                     "--unit="+PREOPEN,"-n","48"])
        lines=list(dict.fromkeys(preopen.stdout.splitlines()+r.stdout.splitlines()))
        report["journal"]={"code":r.returncode,"sampled":len(lines),"receipts":[]}
        for line in lines:
            try:
                event=json.loads(line)
                d=json.loads(event.get("MESSAGE",""))
                if d.get("schema")!="porota.rootless.job.v1":continue
                if d.get("unit") is None and d.get("state")=="SKIPPED" and d.get("failure_signature")=="DEPLOY_IN_PROGRESS":
                    d["unit"]=event.get("_SYSTEMD_UNIT")
                if d.get("unit") not in units:continue
                item=fields(d,"unit state real_orders_sent exit_code failure_signature reason phase preopen_red_checks preopen_red_reasons")
                item["docker_failure"]=fields(d.get("docker_failure") or {},"operation result returncode")
                item["at"]=datetime.fromtimestamp(int(event["__REALTIME_TIMESTAMP"])/1e6,timezone.utc).isoformat()
                item["match"]=d.get("source_sha")==SOURCE and d.get("image_id")==IMAGE
                if d.get("candle_evidence"):
                    item["candles"]=fields(d["candle_evidence"],"status reason checks worker_state dirty_due_bars dirty_open_bars invalid_dirty_timestamp_count observed_at")
                item["commands"]=[dict(fields(c,"result source exit_code http_status"),cycle=fields(c.get("source_cycle") or {}, "status reason stages iol_effects fci_effects real_orders_sent")) for c in d.get("commands",[]) if type(c)==dict][:5]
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
    for role in ("observer","dashboard","shadow"):
        container=manager.check_role(current,role)
        state=container["State"]
        assert state["Running"] and container.get("Image")==IMAGE
        if role in {"observer","dashboard"}:
            expected={"EXECUTION_MODE":"SIMULATION","REAL_ORDER_CAPABILITY":"BLOCKED","PAPER_DAILY_SOFT_STOP_PCT":"2.0","PAPER_FCI_MAX_BUDGET_SHARE":"0.50","PAPER_FCI_TREASURY_POLICY":"ARS_CLASSIC_T0_REVIEW_V1","PAPER_FI_PROPOSAL_POLICY":"PRE_REVIEW_FULL_PRINCIPAL_V1","PAPER_SPOT_CARRY_POLICY":"RISK_CHECKED_NEXT_SESSION"}
            for k,v in expected.items():
                assert [setting for setting in container["Config"]["Env"] if setting.startswith(k+"=")]==[k+"="+v]
        config=container["HostConfig"]
        hosts[role]=dict(allocation_verified=(role in {"observer","dashboard"}),started=state.get("StartedAt"),oom=state.get("OOMKilled"),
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
            payload["quiet_window_without_successor"]=dict(state="FLAT_EXCEPT_NATIVE_FUNDS",pending=count,carried=carried)
    except Hold as exc:
        payload["quiet_window_without_successor"]=dict(state="HOLD",code=str(exc) if re.fullmatch(r"[A-Z0-9_]{1,110}",str(exc)) else "UNVERIFIED")
    except Exception as exc:
        payload["quiet_window_without_successor"]=dict(state="NO_VERIFICADO",code=type(exc).__name__)
    payload["schedule"]=scheduler(user,current)
    payload["schedule"]["uptime_s"]=round(time.monotonic(),2)
    payload["scheduler_lock_seconds"]=locked_seconds
    for top in (35,):
        result=manager.docker.command_result("container","exec",current["roles"]["observer"],
               "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,OBSERVER,CUT,EXPECTED,timeout=58)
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
    payload["logs"]["capture_stamps"]=[dict(utc=match[1]+"Z",stage=match[2],reason=match[3]) for line in lines
        if (match:=re.search(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d).*?PERFORMANCE_CAPTURE_UNVERIFIED:.*?stage=([A-Z0-9_]{1,80}).*?reason=([A-Z_]{1,74})",line))][-24:]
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
    assert coordinates["deployment_sha"] == "ef02acfae219aefa06a0ec576c1bd0d0764a068d" and coordinates["source_tree"] == "83606834e13aac65d8f88ea2bca8bd2a6d674368"
    assert coordinates["source_sha"] == "db75e9d5721b9788bffb7c8568c47d098a664d0e" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:a75ed1d6eb31287ce3cd403d525a02f1facda8a44af9897f9adc645eb2560e6c" and coordinates["attempt"]=="49702472469-1"
    from datetime import datetime
    transfer=coordinates["paper_exit_continuity"]
    assert transfer["native_prefixes_verified_after_start"] and transfer["writer_reserved_through_retire"]
    assert transfer["predecessor_source_sha"]=="0b2dc2e64e09787456e8f998cda58499df98b2f0" and transfer["predecessor_attempt"]=="49691511096-1"
    expected=transfer["native_ledger_sha256"]
    assert re.fullmatch("[0-9a-f]{64}",expected)
    cut=datetime.fromisoformat(transfer["checked_at"]).isoformat()
    source += f"\nCUT={cut!r}\nEXPECTED={expected!r}\n"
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
             if isinstance(v,dict) and v.get("state")=="NO_VERIFICADO" and ("error" in v or part["page"]==35)]
    if receipt.get("schedule",{}).get("systemctl")!=0:missing.append("scheduler")
    required={35:("incidents","fund_dates","scheduler","exposure_now","exit_check")}
    pages={z["page"]:z["report"] for z in receipt["chunks"]}
    for page,keys in required.items():
        missing.extend(str(page)+"/"+k for k in keys if k not in pages.get(page,{}))
    if receipt["chunks"][0]["real_orders_sent"]!=0:missing.append("safety")
    report=pages[35]
    def summary(name,data):
        print(name,json.dumps(data,sort_keys=True,allow_nan=False,separators=(",",":")))
    summary("CUT",{k:receipt[k] for k in ("postflight","operating_mode","execution_mode","orders_guard","shadow_isolated","provider_requests","roles_running","scheduler_lock_seconds","deployment_sha","source_tree")})
    summary("SESSION",{k:report.get(k) for k in ("check","scheduler","weekday","spot","futures")})
    summary("EXPOSURE",{k:report.get(k) for k in ("exposure_now","exit_check")})
    summary("INCIDENTS",report.get("incidents"))
    nav=report.get("fund_dates",{})
    if nav.get("runtime_receipt_match") is not True:missing.append("fund_prefix")
    summary("PREFIX",{k:nav.get(k) for k in ("runtime_receipt_match","prior_liabilities","prior_events","selected")})
    for row in nav.get("records",[]):
        summary("NAV",row)
    sched=receipt["schedule"]
    fired=[r for r in sched.get("journal",{}).get("receipts",[]) if r.get("unit")=="porota-preopen-rc6.service"
           and "2026-12-16T12:45"<=r.get("at","")<"2026-12-16T13:20"]
    summary("T45",dict(count=len(fired),records=fired))
    if not any(r.get("match") is True and r.get("state")=="EXECUTED" and r.get("exit_code")==r.get("real_orders_sent")==0
               and any(c.get("result")=="EXIT_ZERO" for c in r.get("commands",[])) for r in fired):
        missing.append("t45")
    summary("T10",sched.get("scheduled"))
    summary("TIMERS",{k:{a:v for a,v in u.items() if a in {"LastTriggerUSec","NextElapseUSecRealtime","ActiveState","Result","ExecMainStatus","ExecMainExitTimestamp"}} for k,u in sched.get("units",{}).items()})
    last={}
    for record in sched.get("journal",{}).get("receipts",[]):
        last[(record.get("unit"),record.get("phase"),record["at"] if "preopen" in record["unit"] else "")]=record
    for r in last.values():summary("WORKER",r)
    summary("LOGS",{k:receipt["logs"].get(k) for k in ("counts","sqlite_contention","performance","health_contention")})
    assert receipt["postflight"]["orders"]==0
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
