"""Run the installed post-close producer once and compare independently observed counts."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from contextlib import closing
import json
import os
import re
import sqlite3
import sys
import time

DAY = "2026-12-02"
CANDIDATE = "9cc003d5f195a9040d8428d6353d89af53c20fd2"
TREE = "f0aef16e8aee80c0c29afcdc78c1a955072d3643"
OUTCOMES = ("WOULD_CONFIRM", "WOULD_WARN", "WOULD_REJECT", "INSUFFICIENT_EVIDENCE")


def demand(value, code):
    if not value:
        raise ValueError(code)


def host(expected):
    from zoneinfo import ZoneInfo
    root = Path("/opt/porota-trading")
    src = Path.home()/".local/state/porota-rc6/releases"/CANDIDATE/"source"
    demand(os.geteuid() == os.getuid() != 0 and not any(p.is_symlink() for p in (src,*src.parents)),
           "RELEASE_PATH_UNVERIFIED")
    sys.path.insert(0, str(src))
    from cg_paper_workspace import artifact_root, checked_path
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates
    from scripts.rc6_source_cycle_dispatch import postclose_window
    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, release = verified_host(root, identity)
        demand(coordinates(current) == expected and current["source_sha"] == CANDIDATE
               and current["source_tree"] == TREE and current["market_provider"] == "IOL_REST"
               and current["shadow_isolated"] is True and release["real_order_capability"] == "BLOCKED",
               "INSTALLED_CANDIDATE_MISMATCH")
        for role in ("observer","dashboard","shadow"):
            info = manager.check_role(current,role)
            demand(info["State"]["Running"], "ROLE_NOT_RUNNING")
            if role in ("observer","dashboard"):
                env = dict(x.split("=",1) for x in info["Config"]["Env"] if "=" in x)
                demand(env.get("REAL_ORDER_CAPABILITY")=="BLOCKED" and env.get("EXECUTION_MODE")=="SIMULATION"
                       and env.get("ALLOW_REAL_ORDERS","false").lower() in {"false","0",""}, "MODE_GUARD_INVALID")
        now = datetime.now(timezone.utc)
        art = ZoneInfo("America/Argentina/Buenos_Aires")
        day = now.astimezone(art).date()
        demand(day.isoformat()==DAY and now>=postclose_window(day)[0], "POSTCLOSE_CLOCK_INVALID")
        paper=checked_path(root/DB_RELATIVE)
        before=database_snapshot(paper)
        demand(before==current["database"] and before["paper_mode"]=="PRODUCTION_PAPER" and
               type(before["real_orders_sent"]) is int and before["real_orders_sent"]==0, "PAPER_SAFETY_INVALID")
        learning=checked_path(artifact_root(paper)/"reports"/"counterfactual_learning.sqlite")
        def already_complete():
            if not learning.exists():
                return False
            with closing(sqlite3.connect(learning.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
                db.execute("PRAGMA query_only=ON")
                return bool(db.execute("""SELECT 1 FROM closures WHERE session=? AND release_sha=? AND revision>0""",
                                       (DAY,CANDIDATE)).fetchone())
        t=time.monotonic()
        already=already_complete()
        metrics={}
        if not already:
            wrapper = """import json,resource,subprocess,sys
r=subprocess.run([sys.executable,'/app/rc6_decision_evidence_report.py'],capture_output=True,check=False)
try:
 result=json.loads(r.stdout.splitlines()[-1]); code=(result.get('counterfactual_closure') or {}).get('reason')
except (ValueError,TypeError,AttributeError,IndexError):
 code=None
u=resource.getrusage(resource.RUSAGE_CHILDREN)
print(json.dumps({'returncode':r.returncode,'reason':code,'peak_rss_kib':u.ru_maxrss,'user_cpu_s':round(u.ru_utime,3),'system_cpu_s':round(u.ru_stime,3)}))
raise SystemExit(r.returncode)
"""
            result=manager.docker.command_result("container","exec",current["roles"]["dashboard"],
                "python","-c",wrapper,timeout=600)
            if result.returncode:
                try:
                    lines = result.stdout.splitlines()
                    msg=json.loads(lines[-1])
                    code=msg.get("reason") or ""
                except (ValueError,TypeError,AttributeError,IndexError):
                    code=""
                raise ValueError(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}",code) else "INSTALLED_PRODUCER_FAILED")
            parsed=json.loads(result.stdout.splitlines()[-1])
            metrics={k:parsed[k] for k in ("peak_rss_kib","user_cpu_s","system_cpu_s")}
        elapsed=round(time.monotonic()-t,3)
        with closing(sqlite3.connect(learning.as_uri()+"?mode=ro", uri=True,timeout=1)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            cut=db.execute("""SELECT * FROM closures WHERE session=? AND release_sha=? AND revision>0
                            ORDER BY completed_at DESC LIMIT 1""",(DAY,CANDIDATE)).fetchone()
            demand(cut and sha256(cut["dataset"].encode()).hexdigest()==before["dataset_sha256"],
                   "LEARNING_DATASET_MISMATCH")
            counts=dict.fromkeys(OUTCOMES,0)
            counts.update(db.execute("SELECT outcome,count(*) FROM comparisons WHERE closure_id=? GROUP BY outcome",(cut["id"],)))
            kinds=dict(db.execute("SELECT kind,count(*) FROM evidence WHERE closure_id=? GROUP BY kind",(cut["id"],)))
            states=dict(db.execute("SELECT factual_state,count(*) FROM evidence WHERE closure_id=? AND kind='DECISION' GROUP BY factual_state",(cut["id"],)))
            actions = {str(k):n for k,n in db.execute("""SELECT factual,count(*) FROM evidence WHERE closure_id=?
                  AND kind='DECISION' GROUP BY factual""",(cut["id"],)) if k in {"HOLD","BUY","OPEN","OPENED_SIMULATED","REJECT","ENTER"}}
            reasons = dict(db.execute("""SELECT reason,count(*) FROM comparisons WHERE closure_id=? AND outcome='INSUFFICIENT_EVIDENCE'
                 GROUP BY reason ORDER BY count(*) DESC LIMIT 6""",(cut["id"],)))
            allowed_reasons={k:v for k,v in reasons.items() if isinstance(k,str) and re.fullmatch(r"[A-Z0-9_, ]{1,190}",k)}
            duplicates=db.execute("""SELECT count(*) FROM (SELECT 1 FROM comparisons WHERE closure_id=?
                 GROUP BY decision_key,profile HAVING count(*)<>1)""",(cut["id"],)).fetchone()[0]
            last=db.execute("SELECT error FROM attempts WHERE id=1").fetchone()
            demand(last and last[0] is None and duplicates==0 and json.loads(cut["counts"])==counts
                   and sum(counts.values())==2*cut["decisions"] and kinds.get("DECISION",0)==cut["decisions"]
                   and kinds.get("AUXILIARY",0)==cut["auxiliary"],"LEARNING_COUNTS_DIVERGE")
            end=datetime.fromisoformat(cut["completed_at"])
            last_total=sum(counts.values())
        with closing(sqlite3.connect(paper.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            query="""SELECT captured_at FROM decision_evidence_snapshots WHERE captured_at>=? AND captured_at<?
                     ORDER BY captured_at,decision_key"""
            bounds=((day-timedelta(days=1)).isoformat(),(day+timedelta(days=2)).isoformat())
            plan=[i[3] for i in db.execute("EXPLAIN QUERY PLAN "+query,bounds)]
            demand(any("idx_decision_evidence_captured" in x and "SEARCH" in x for x in plan),"SOURCE_INDEX_MISSING")
            times=(datetime.fromisoformat(r[0].replace("Z","+00:00")) for r in db.execute(query,bounds))
            native_census=sum(1 for ts in times if ts.astimezone(art).date()==day and ts<=end)
        demand(native_census==cut["inspected"]==sum(kinds.values()),"SOURCE_CENSUS_DIVERGENCE")
        demand(before==database_snapshot(paper),"PAPER_GUARD_CHANGED")
        sizes=lambda p: sum(f.stat().st_size for f in (p,Path(str(p)+"-wal"),Path(str(p)+"-shm")) if f.exists())
        return {"state":"VALIDADO_RUNTIME","session":DAY,"expected":expected,"real_orders_sent":0,"real_order_capability":"BLOCKED",
                "producer_invoked":not already,"wall_seconds":elapsed,"producer_process":metrics,"factual_actions":actions,"source_indexed":True,"source_bytes":sizes(paper),
                "learning_bytes":sizes(learning),"source_receipts":native_census,"decisions":cut["decisions"],
                "auxiliary":cut["auxiliary"],"revision":cut["revision"],"manifest":cut["manifest"],"counts":counts,
                "comparisons":last_total,"duplicate_keys":duplicates,"factual_states":states,"insufficient_reasons":allowed_reasons,
                "completed_at":cut["completed_at"],"observed_at":datetime.now(timezone.utc).isoformat()}


def browser(expected, stats):
    from decimal import Decimal
    from playwright.sync_api import sync_playwright
    from scripts.rc6_dashboard_playwright_postdeploy import dashboard_tunnel
    observations={}
    with dashboard_tunnel(expected,os.environ) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
        for device,width,height in (("desktop",1440,900),("tablet",800,1280)):
            context=chrome.new_context(viewport={"width":width,"height":height}, service_workers="block")
            page=context.new_page()
            errors=[]
            page.on("pageerror",lambda _error: errors.append(1))
            path="/analitica/contrafactuales"
            response=page.goto(base+path,wait_until="domcontentloaded",timeout=18000)
            demand(response and response.status==200,"COUNTERFACTUAL_ROUTE_UNAVAILABLE")
            observed={}
            for name in OUTCOMES:
                card=page.locator(".metric-card").filter(has=page.get_by_role("heading",name=name,exact=True))
                number=Decimal(card.locator(".metric-value").inner_text().strip().replace(".","").replace(",","."))
                demand(number==stats["counts"][name],"COUNTERFACTUAL_BROWSER_CARD_MISMATCH")
                observed[name]=int(number)
            field=page.get_by_label("Rueda de aprendizaje")
            demand(field.input_value()==DAY,"COUNTERFACTUAL_BROWSER_SESSION_MISMATCH")
            page.get_by_role("button",name="Consultar rueda").click()
            demand("rueda="+DAY in page.url,"COUNTERFACTUAL_BROWSER_FILTER_MISMATCH")
            # Scope to the actual table rather than selecting other panels sharing the landmark.
            pager=page.locator("nav.pager").last
            domain=stats["comparisons"]
            paging=pager.locator("span").first.inner_text().split(" de ")[-1]
            demand(int(paging.replace(".",""))==domain,"COUNTERFACTUAL_BROWSER_DENOMINATOR_MISMATCH")
            opened=0
            if domain:
                button=page.locator("#terminal-content tr[data-row=true] button[data-detail-dialog]").first
                button.click()
                dialog=page.locator("dialog[open]")
                demand(dialog.count()==1 and dialog.get_by_text("Perfil SHADOW",exact=True).count()==1, "COUNTERFACTUAL_DETAIL_REQUIRED")
                page.keyboard.press("Escape");opened+=1
            if domain>10:
                pager.get_by_role("link",name="Mostrar 10 más").click()
                demand("offset=10" in page.url and "rueda="+DAY in page.url,"COUNTERFACTUAL_PAGINATION_MISMATCH")
                page.locator("#terminal-content tr[data-row=true] button[data-detail-dialog]").first.click()
                demand(page.locator("dialog[open]").count()==1,"COUNTERFACTUAL_DETAIL_REQUIRED")
                page.keyboard.press("Escape");opened+=1
            secondary=0
            for channel in ("gates","exits"):
                page.locator("a[href$='channel="+channel+"']").first.click()
                demand("channel="+channel in page.url,"COUNTERFACTUAL_SECONDARY_ROUTE")
                secondary+=1
            demand(not errors,"COUNTERFACTUAL_BROWSER_ERROR")
            observations[device]={"counts":observed,"total":domain,"detail_pages_opened":opened,
                                  "secondary_routes":secondary,"date_filter":True,"javascript_errors":0}
            context.close()
    return observations


def run(reference, output):
    import postdeploy_guard as guard
    from scripts.porota_actions_host import connection,decode_receipt,ssh_run
    receipt=decode_receipt(reference.read_bytes())
    pin=guard.read_pin(guard.FOLDER/"postdeploy_pin.json")
    expected=guard.validate(receipt,pin)
    demand(expected["source_sha"]==CANDIDATE and expected["source_tree"]==TREE,"CANDIDATE_MISMATCH")
    with connection(os.environ) as (ssh,_,_target):
        result=ssh_run(ssh,["/usr/bin/python3","-I","-B","-","remote",json.dumps(expected)],
                       data=Path(__file__).read_bytes(),timeout=640)
    if result.returncode:
        message=result.stdout.decode().strip()
        raise ValueError(message if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}",message) else "RUNTIME_LEARNING_FAILED")
    stats=decode_receipt(result.stdout)
    output.write_text(json.dumps(stats,indent=2)+"\n")
    demand(stats["expected"]==expected and stats["state"]=="VALIDADO_RUNTIME","LEARNING_IDENTITY_MISMATCH")
    stats["playwright"]=browser(expected,stats)
    output.write_text(json.dumps(stats,indent=2)+"\n")
    print(json.dumps(stats,sort_keys=True))

if __name__=="__main__":
    if sys.argv[1]=="remote":
        try:
            print(json.dumps(host(json.loads(sys.argv[2]))))
        except Exception as exc:
            code=str(exc)
            print(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}",code) else "HOST_LEARNING_VERIFICATION_FAILED")
            raise SystemExit(1)
    else:
        run(Path(sys.argv[1]),Path(sys.argv[2]))
