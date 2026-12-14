"""Read only the installed PAPER scenario and closed-market evidence for issue 1093."""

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
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).hour<9
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()=="2026-12-14"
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
    deadline=time.monotonic()+32
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
    db.execute("PRAGMA temp_store=MEMORY")
    db.row_factory=sqlite3.Row
    db.execute("BEGIN")
    def safe(value):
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
    assert not check.allowed and report["spot"]!="OPEN"
    marker=bind_deploy(path.parent.parent,build=sys.argv[1],tree=sys.argv[2],now=now)
    assert marker["real_orders_sent"]==0
    sched=read_object(path.parent.parent/SCHEDULER_REF)
    report["scheduler"]=[stamp(sched.get("recorded_at")),len(sched.get("timers",[])),_scheduler_evidence(sched,now,marker)]
    def trusted(p):return admission._read_gate(p,root_owned=True)
    status,sha,ts=admission._iol_t10_state(admission.RUNTIME_V2_RECEIPT,trusted,now=local,candidate=sys.argv[1])
    report["t10"]=[status,sha,ts.isoformat() if ts else None]
    report["health"]=[[safe(c),safe(s),stamp(a),stamp(b)] for c,s,a,b in db.execute(
        "select component,state,checked_at,last_success_at from api_health where component like 'IOL%' limit 50")]
    report["notifications"]=[[safe(k),safe(s),stamp(t),stamp(sent),bool(ack),n,
        "GO" if re.search(r"\bGO\b",b) else "HOLD" if "HOLD" in b else None] for k,s,t,sent,ack,n,b in db.execute(
        """select kind,state,created_at,sent_at,message_id,attempts,body from paper_notification_outbox
        where created_at>='2026-12-11T03:00:00' and (event_key LIKE 'session-phase:%' or kind like '%PREOPEN%')
        order by id desc limit 20""")]
    report["catalog_clocks"]={}
    for table,field in (("financial_instrument_catalog","last_seen_at"),("candidate_identity_v2","checked_at")):
        report["catalog_clocks"][table]=[[safe(f),safe(s),n,stamp(a),stamp(b)] for f,s,n,a,b in db.execute(
            "select instrument_type,status,count(*),min("+field+"),max("+field+") from "+table+" group by 1,2 limit 150")]
    report["db"]=[path.stat().st_size,Path(str(path)+"-wal").stat().st_size if Path(str(path)+"-wal").is_file() else 0]
    report["candles"]=list(db.execute("""select state,heartbeat_at,cursor,(select count(*) from candle_dirty),
        (select count(*) from market_snapshots where id>cursor) from candle_worker_state where id=1""").fetchone())
    assert report["candles"][0] in ("RUNNING","ERROR","STOPPED","BACKLOG")
    start,end="2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00"
    counts=defaultdict(Counter)
    clocks={}
    releases=Counter()
    decisions=db.execute("""SELECT d.symbol,d.decision_key,d.action,d.reason,d.decided_at,
        json_extract(d.features_json,'$.reason_code'),json_extract(d.features_json,'$.observed_signal.entry_gate_trace.first_veto'),
        g.final_result,g.reason,g.technical_gate,g.patrimonial_gate,g.paper_id,
        json_extract(e.payload_json,'$.git_sha')
        FROM paper_decisions d left join trade_gate_evaluations g on g.decision_key=d.decision_key
        left join decision_evidence_snapshots e on e.decision_key=d.decision_key
        WHERE d.source='PRODUCTION_PAPER' AND julianday(d.decided_at)>=julianday(?) AND julianday(d.decided_at)<julianday(?)
        order by d.id limit 10001""",(start,end))
    for index,(sym,key,action,why,at,reason,veto,result,block,tech,risk,pid,release) in enumerate(decisions):
        assert index<10000
        parts=key.split(":")
        assert parts[1]==sym
        identity=tuple(map(safe,(sym,parts[2],parts[5],parts[4],parts[3])))
        cause=why.removeprefix("STRATEGY_NOT_VALIDATED: ")
        event=tuple(map(safe,(action,block or veto or reason or cause,result,tech,risk)))
        counts[identity][event+(bool(pid),)]+=1
        t=stamp(at)
        times=clocks.setdefault(identity,[t,t])
        times[0],times[1]=min(times[0],t),max(times[1],t)
        releases[release if re.fullmatch("[0-9a-f]{40}",str(release)) else "UNKNOWN"]+=1
    report["decisions"]=[[key,clocks[key],[list(k)+[n] for k,n in c.items()]] for key,c in counts.items()]
    report["decision_sources"]=releases
    capacity=Counter()
    deferred=Counter()
    for t,detail in db.execute("""select attempted_at,detail from intraday_scalping_iol_cycles
            where julianday(attempted_at)>=julianday(?) and julianday(attempted_at)<julianday(?) limit 1025""",(start,end)):
        record=json.loads(detail)
        cap=tuple(record.get(k) for k in ("batch_limit","base_batch_limit","measured_safe_limit",
              "dispatched_count","deferred_count","evaluated_count","fresh_count","with_window_count"))
        assert all(t is None or type(t) in (int,float) for t in cap)
        capacity[(safe(record.get("cycle_trigger")),safe(record.get("limit_source")))+cap]+=1
        for case in record.get("variant_results",[]):
            if "DEFER" in str(case.get("reason")) or "CAPACITY" in str(case.get("reason")):
                deferred[safe(case["reason"])]+=1
    report["capacity"]=[list(k)+[v] for k,v in capacity.items()]
    report["capacity_reason"]=deferred
    errors=[]
    def delta(a,b):
        if a and b:return round((datetime.fromisoformat(a)-datetime.fromisoformat(b)).total_seconds()*1000,3)
    for cid,at,s,f,m,c,t,why in db.execute("""select id,evaluated_at,symbol,asset_class,market,currency,settlement,reason
            from scalping_candidates where julianday(evaluated_at)>=julianday(?) and julianday(evaluated_at)<julianday(?)
            and (reason like '%MISMATCH%' or reason like '%FUTURE%') limit 101""",(start,end)):
        prefix="scalping-native:"+evidence_digest((s,f,m,c,t))+":"+at+":"
        snapshots=db.execute("""select payload_sha256,payload_json from decision_evidence_snapshots
            where decision_key>=? and decision_key<? limit 2""",(prefix,prefix+"~")).fetchall()
        info=dict(id=cid,key=list(map(safe,(s,f,m,c,t))),reason=safe(why),at=stamp(at),matches=len(snapshots))
        if len(snapshots)==1:
            sha,raw=snapshots[0]
            assert sha==hashlib.sha256(raw.encode()).hexdigest()
            obj=json.loads(raw)
            q=obj.get("quote_used") or {}
            points=((obj.get("inputs_used") or {}).get("entry_signal_inputs") or {}).get("price_samples") or []
            info.update(samples=len(points),receipt_vs_decision_ms=delta(q.get("observed_at"),at),
                        book_vs_decision_ms=delta(q.get("book_at"),at))
            if points:
                p=points[-1]
                info.update(trade_vs_point_ms=delta(q.get("trade_at"),p.get("source_at")),
                    same_price=Decimal(str(q["last"]))==Decimal(str(p["price"])) if q.get("last") and p.get("price") else None)
        errors.append(info)
    report["mismatch"]=errors
    from rc6_iol_reference_inventory import family_catalog_assessments
    report["assessments"]={safe(k):{n:v.get(n) for n in ("assessment_at","source_as_of","checked","contract_verified","corroborated","reasons")}
        for k,v in family_catalog_assessments(path,now).items()}
    report["receipt_times"]=[[safe(f),n,stamp(t),stamp(u),r] for f,n,t,u,r in db.execute(
        "select instrument_type,count(*),max(asset_received_at),max(settlement_received_at),count(rejected_at) from iol_catalog_receipts group by 1 limit 50")]
    tracks=[]
    for sym,opened,phase,at,data in db.execute("""select p.symbol,p.opened_at,a.phase,a.evaluated_at,a.evidence_json
        from paper_positions p join paper_exit_assessments a using(paper_id)
        where julianday(p.opened_at)>=julianday(?) and julianday(p.opened_at)<julianday(?) and length(a.evidence_json)<=65536 limit 20""",(start,end)):
        track=json.loads(data).get("shadow_path") or {}
        item=dict(symbol=safe(sym),opened=stamp(opened),phase=safe(phase),at=stamp(at),present=bool(track))
        if track.get("schema")=="rc6.spot-bid-path.v1" and track.get("mode")=="SHADOW":
            for k in ("mae","mfe","best_net_before_intent"):
                piece=track.get(k)
                if isinstance(piece,dict):
                    item[k]={a:piece.get(a) for a in ("book_at","bid_return","quantity","available_depth","net_mark")}
            item.update(marks=track.get("marks"),max_gap_s=track.get("max_gap_s"))
        tracks.append(item)
    report["tracks"]=tracks
    report["realized"]={cur:[[stamp(ts),str(Decimal(pnl))] for ts,pnl in db.execute(
        "select measured_at,realized_pnl from paper_equity_by_currency where currency=? order by id desc limit 1",(cur,))]
        for cur in ("ARS","USD_MEP")}
    def admissions():
        from be_paper_engine import PaperStore
        links=Counter()
        gaps=[]
        for pos in db.execute("""select p.paper_id,p.symbol,p.opened_at,p.features_json as pf,l.features_json as lf
              from paper_positions p left join paper_learning_samples l using(paper_id)
              order by p.opened_at desc limit 500"""):
            p,l=json.loads(pos["pf"] or "{}"),json.loads(pos["lf"] or "{}")
            name="financial_admission_snapshot_key"
            if p.get(name):links["position"]+=1
            if not l.get(name):
                links["no_sample_key"]+=1
                continue
            try:
                d=PaperStore.financial_admission_snapshot(db,l[name],l[name.replace("_key","_sha256")],paper_id=pos["paper_id"])
                links["attested"]+=1
                if pos["opened_at"]>=start and pos["opened_at"]<end:
                    gaps.append([safe(pos["symbol"]),stamp(pos["opened_at"]),stamp(d.get("admission_at")),
                        stamp(d.get("captured_at")),delta(d.get("captured_at"),pos["opened_at"])])
            except (ValueError,KeyError):
                links["rejected"]+=1
        return [links,gaps]
    def learning():
        from rc6_counterfactual_results import read_page
        from rc6_counterfactual_close import read_page as current
        out={}
        for k,values in [("profiles",read_page(as_of=now,session="2026-12-11",limit=1,source_connection=db)),
            ("closure",current(as_of=now,session="2026-12-11",offset=0,limit=1))]:
            out[k]={i:values.get(i) for i in ("state","as_of","release_sha","manifest","revision","inspected",
                "decision_total","total","native","reconstructed","excluded","counts","comparable","summary")}
        return out
    def flow():
        from rc6_paper_family_lifecycle import fund_risk_snapshot,fund_cash_effect,future_cash_effect
        from bt_caucion_paper import CaucionBook
        f=fund_risk_snapshot(None,"ARS",now,connection=db)
        return dict(fund_reconciled=f["cash_effect"]==fund_cash_effect(None,"ARS",now,connection=db),
            realized=str(f["realized"]),stale=f["stale"],unpriced=f["unpriced"],committed=str(f["committed"]),
            exposure=str(f["exposure"]),unrealized=str(f["unrealized"]),net_flow=str(f["cash_effect"]),
            repo=str(CaucionBook(None).cash_effect("ARS",now,connection=db)),
            futures=str(future_cash_effect(None,"ARS",now,connection=db)))
    def nav():
        file=Path("/app/data/market/iol_family_reference_latest.json")
        assert file.is_file() and not file.is_symlink() and file.stat().st_size<4194304
        native=_read(file)
        assert native["real_money_authorized"] is False
        rows=[]
        for symbol,history in native.get("fci_nav_histories",{}).items():
            series=observed_history(history,symbol,history["currency"],now)
            day=max(series,default=None)
            rows.append([safe(symbol),safe(history["currency"]),day,stamp(series[day]["known_at"]) if day else None,
                stamp(history["last_read_at"]),safe(history.get("last_read_state")),history.get("cafci_class_id")])
        return rows
    def shadow():
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.family_execution import read_cut,additional_rows
        root=Path(os.getenv("POROTA_SHADOW_RUNTIME_ROOT",str(artifact_root(path)/"dynamic-shadow")))
        cut=read_cut(root,as_of=now)
        v=cut["report"]["family_execution"]
        assert v["source_sha"]==sys.argv[1] and not v["entry_authority"] and v["real_routes_used"]==[]
        rows=v["rows"]+additional_rows(root,v)
        return [stamp(v["as_of"]),[list(k)+[n] for k,n in Counter(
            tuple(safe(r.get(i)) for i in ("family","state","reason")) for r in rows).items()]]
    for name,fn in [("admissions",admissions),("learning",learning),("flow",flow),("nav",nav),("shadow",shadow)]:
        try:report[name]=fn()
        except Exception as e:
            import traceback
            report[name]=dict(state="NO_VERIFICADO",kind=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
    assert state()==("PRODUCTION_PAPER",0)
    db.rollback()
    census=sectors.snapshot(path,now)
    assert not census["paper_entry_authority"]
    rows=census.pop("rows")
    report["census"]=census
    fields=(*sectors.FIELDS,"data_route","entry","reason","missing","resolution")
    report["keys"]=[[*[safe(row[k]) for k in fields],row["scanner"],bool(row["sector"])] for row in rows]
    assert len(rows)<=30000 and len({tuple(k[:5]) for k in report["keys"]})==len(rows)
    assert state()==("PRODUCTION_PAPER",0)
    print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report),
                     separators=(",",":"),allow_nan=False))
'''

PROBE = r'''import json,sys,traceback
try:
    exec(compile(sys.argv[5],"<read-only-probe>","exec"))
except Exception as e:
    lines=[x.lineno for x in traceback.extract_tb(e.__traceback__) if x.filename=="<read-only-probe>"]
    print(json.dumps(dict(probe_error=type(e).__name__,line=lines[-1] if lines else 0)))
'''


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
        payload={"chunks":[]}
        for top in [0]:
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
    assert coordinates["deployment_sha"] == "34c75ccf6c31b198720ec7c2f322747742ca6f27" and coordinates["source_tree"] == "a427b96ffbb91a970fe7a264b0aeb8d69993f128"
    assert coordinates["source_sha"] == "4493a25eff8773909cc120e8f25e9a46e2357857" and coordinates["real_orders_sent"] == 0
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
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
