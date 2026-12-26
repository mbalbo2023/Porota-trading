#!/usr/bin/env python3
"""Post-promotion actual dashboard QA; never export raw DOM text or screenshots.

Run only from the dedicated audit branch and explicit bound #323 receipt.
Uses exact installed source's existing verified dashboard_tunnel (GET only).
The synthetic companion is separate; this test is DOM parity, not a ledger
reconciliation. All remote operations are read-only except tunnel's own
temporary socket and normal presence of its existing shared deploy lock.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path.cwd() / "installed-code"
sys.path.insert(0, str(ROOT))
from scripts import rc6_dashboard_playwright_postdeploy as visual
from scripts.porota_actions_host import connection, decode_receipt, decode_dashboard_receipt, ssh_run, validate_runtime_receipt

AR = ZoneInfo("America/Argentina/Buenos_Aires")
VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "tablet": {"width": 800, "height": 1100}}
FAMILIES = ("ACCIONES", "CEDEARS", "BONOS", "LETRAS", "OBLIGACIONES", "ETFS", "OPCIONES",
            "FUTUROS", "CAUCIONES", "FCI")
MAX_TABLES = 64
MAX_ROWS = 1000
MAX_COLUMNS = 80
MAX_DETAILS_PER_ROW = 4
MAX_REQUESTS = 40
CHUNK_SIZE = 5
CHUNK_SECONDS = 140
TOTAL_SECONDS = 1800
SAFE_STATES = frozenset(("VERDE", "AMARILLO", "ROJO", "FRESH", "STALE", "READY", "PARKED",
    "NO_VERIFICADO", "BLOCKED", "HOLD", "OPEN", "CLOSED", "COMPLETE", "NO_TRADING_SESSION",
    "POSTCLOSE_NOT_DUE", "DAILY_BATCH_COMPLETE", "OPERATIONAL_ACCESS_DISABLED", "SIMULATION"))

def require(ok, reason):
    if not ok:
        raise ValueError(reason)

def valid_date(day):
    now = datetime.now(AR)
    return now.date().isoformat() == day and now.weekday() >= 5

def time_guard(deadline):
    require(time.monotonic() < deadline - 4, "VISUAL_CHUNK_TIME_BUDGET")

def routes():
    targets = dict(visual.SECONDARY_ROUTES)
    targets.update({"/trading?family_view=shadow": "trading/resumen",
                    "/trading?family_view=motores": "trading/resumen",
                    "/trading?family_view=fuentes": "trading/resumen",
                    "/sistema/integraciones?source_archive=1": "sistema/integraciones"})
    for family in FAMILIES:
        targets["/trading?family_view=fuentes&family=" + family] = "trading/resumen"
    require(len(visual.CANONICAL_PATHS) == 53 and len(targets) == 23, "VISUAL_ROUTE_CONTRACT_CHANGED")
    return [(p, "/".join(v), True) for p, v in visual.CANONICAL_PATHS.items()] + [
        (p, v, False) for p, v in targets.items()]

# Same installed read-only host identity/DB primitives as canonical passive
# audit. No DB writes, no provider client, no service command or new state.
REMOTE_GUARD = r"""
import datetime, json, os, pathlib, re, sqlite3, sys
from contextlib import closing
from zoneinfo import ZoneInfo
assert os.getuid() == os.geteuid() > 0
expected = json.loads(sys.argv[1])
sha = expected['source_sha']
assert re.fullmatch(r'[0-9a-f]{40}', sha)
source = pathlib.Path.home()/'.local/state/porota-rc6/releases'/sha/'source'
assert source.is_dir() and not any(p.is_symlink() for p in (source,*source.parents))
sys.path.insert(0,str(source))
from scripts.porota_rootless_host import DB_RELATIVE,DEPLOY_ADMISSION_LOCK,Identity,database_snapshot
from scripts.porota_rootless_jobs import scheduler_lock,verified_host
from scripts.rc6_operator_paper_rearm import trusted_operator_pause
from co_market_sessions_hf6 import byma_paper_spot_phase
root=pathlib.Path('/opt/porota-trading')
user=Identity.current()
assert (user.state/DEPLOY_ADMISSION_LOCK).is_file()
now=datetime.datetime.now(datetime.timezone.utc)
date=now.astimezone(ZoneInfo('America/Argentina/Buenos_Aires'))
assert date.date().isoformat()==expected['date_ar'] and date.weekday()>=5
assert byma_paper_spot_phase(now)=='CLOSED'
pause=trusted_operator_pause(now=now,context='rootless_host') or {}
assert pause.get('status')=='PAPER_PAUSED_BY_OPERATOR'
assert pause.get('receipt_sha256')==expected['pause_sha256']
with scheduler_lock(user):
    manager,current,_=verified_host(root,user)
    assert all(current[k]==expected[k] for k in ('deployment_sha','source_sha','source_tree','image_id','attempt','roles'))
    assert (current['operating_mode'],current['execution_mode'],current['shadow_isolated'],current['real_orders_sent'],current['health']['orders_guard'])==('PRODUCTION_PAPER','SIMULATION',True,0,'BLOCKED')
    dbpath=root/DB_RELATIVE
    assert database_snapshot(dbpath)==current['database']
    with closing(sqlite3.connect(dbpath.as_uri()+'?mode=ro',uri=True,timeout=.2)) as db:
        db.execute('PRAGMA query_only=ON')
        row=db.execute('SELECT mode,real_orders_sent,session_state FROM observer_state WHERE id=1').fetchone()
        assert row and row[:2]==('PRODUCTION_PAPER',0) and type(row[1]) is int and row[2] in {'MARKET_CLOSED','CLOSED'} and db.total_changes==0
    pids={}
    for role in ('observer','dashboard','shadow'):
        ctr=manager.check_role(current,role)
        assert ctr['State']['Running'] is True and ctr['Image']==expected['image_id']
        pid=ctr['State']['Pid']
        ticks=int(pathlib.Path('/proc',str(pid),'stat').read_text().rsplit(') ',1)[1].split()[19])
        assert type(pid) is int and pid>0 and ticks>0
        pids[role]=[pid,ticks]
    print(json.dumps({'phase':'CLOSED','paused':True,'orders_zero':True,'pids':pids},separators=(',',':')))
"""

def physical_guard(expected):
    with connection(os.environ) as (ssh, _, _):
        reply = ssh_run(ssh, ("/usr/bin/python3", "-I", "-B", "-c", REMOTE_GUARD,
                              json.dumps(expected, separators=(",", ":"))), timeout=35)
    require(reply.returncode == 0 and 0 < len(reply.stdout) <= 4096, "VISUAL_PHYSICAL_GUARD_FAILED")
    proof = json.loads(reply.stdout)
    require(proof.get("phase") == "CLOSED" and proof.get("paused") is True
            and proof.get("orders_zero") is True and set(proof.get("pids", {})) == {"observer","dashboard","shadow"},
            "VISUAL_PHYSICAL_GUARD_INVALID")
    return proof

# Never return raw text/labels/status values from DOM; QA comparisons occur
# inside the browser. Only booleans and bounded counts are serialized.
SCREEN_META = r"""(root,allowed) => {
 const norm=s=>(s||'').replace(/\s+/g,' ').trim();
 const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible';
 const heads=[...root.querySelectorAll('h1,h2,h3')].filter(visible);
 const text=norm(root.innerText);
 const states=[...root.querySelectorAll('[data-status]')].filter(visible).map(e=>e.dataset.status);
 const counts={}; for(const state of states) {const key=allowed.includes(state)?state:'OTHER_STATUS';counts[key]=(counts[key]||0)+1;}
 return {heading_count:heads.length, headings_nonempty:heads.every(h=>!!norm(h.innerText)),
         text_chars:text.length, status_count:states.length,status_counts:counts, status_tokens_present:states.every(s=>typeof s==='string'&&s.length>0),
         overflow_px:Math.max(0,document.documentElement.scrollWidth-innerWidth)};
}"""
TABLE_ROWS = r"""table => {
 const rows=[...table.querySelectorAll(':scope > tbody > tr')];
 const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible';
 const real=rows.map((r,index)=>({r,index})).filter(({r})=>{
  const cells=r.querySelectorAll(':scope > td,:scope > th');
  return visible(r)&&(r.dataset.row==='true'||(cells.length>1&&!r.querySelector(':scope > td.empty')));
 });
 const modal=real.filter(({r})=>[...r.querySelectorAll('button[data-detail-dialog]')].some(visible));
 const caption=table.querySelector(':scope > caption')?.textContent||table.getAttribute('aria-label')||table.closest('section')?.querySelector('h2,h3')?.textContent||'';
 return {total:real.length, detail_rows:modal.length, data_indices:real.slice(0,10).map(x=>x.index),
         detail_indices:modal.slice(0,10).map(x=>x.index), title_present:!!caption.trim(),
         empty_explained:!!(table.querySelector(':scope > tbody')?.innerText||'').trim()};
}"""
ROW_META = r"""r => {
 const norm=s=>(s||'').replace(/\s+/g,' ').trim();
 const cells=[...r.querySelectorAll(':scope > td,:scope > th')].filter(c=>c.dataset.label!=='Detalle');
 const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible';
 const time=[...r.querySelectorAll('time')];
 const states=[...r.querySelectorAll('[data-status]')];
 return {cells:cells.length, visible_cells:cells.filter(visible).length,
    text_present:cells.some(c=>!!norm(c.textContent)), status_count:states.length,
    status_tokens_present:states.every(s=>!!s.dataset.status),
    clock_count:time.length, clocks_valid:time.every(t=>!!t.dateTime&&Number.isFinite(Date.parse(t.dateTime)))};
}"""
DETAIL_META = r"""(button,target) => {
 const norm=s=>(s||'').replace(/\s+/g,' ').trim();
 const matches=document.querySelectorAll('#'+CSS.escape(target)), dialog=matches[0];
 const fit=e=>{const b=e?.getBoundingClientRect();return !!b&&b.width>0&&b.height>0&&b.left>=-1&&b.top>=-1&&b.right<=innerWidth+1&&b.bottom<=innerHeight+1;};
 if(matches.length!==1||!(dialog instanceof HTMLDialogElement))return {target:false};
 const fields=[...dialog.querySelectorAll('.dialog-body > dl.facts > div')];
 const clocks=e=>[...(e?.querySelectorAll('time')||[])].map(x=>x.dateTime||'');
 const states=e=>[...(e?.querySelectorAll('[data-status]')||[])].map(x=>x.dataset.status||'');
 const facts=fields.map(f=>({label:norm(f.querySelector(':scope > dt')?.textContent),
   node:f.querySelector(':scope > dd')})).map(f=>({...f,text:norm(f.node?.textContent)}));
 const row=button.closest('tr');
 const heads=[...row.closest('table').querySelectorAll(':scope > thead > tr:last-child > th')].map(h=>norm(h.textContent));
 const cells=[...row.querySelectorAll(':scope > td,:scope > th')].map((c,i)=>({node:c,label:norm(c.dataset.label||heads[i]||'')}))
   .filter(c=>c.label!=='Detalle'&&!c.node.contains(button));
 const label=document.getElementById(dialog.getAttribute('aria-labelledby'));
 const includes=(a,b)=>a.every(x=>b.includes(x));
 const aligned=c=>!!c.label&&facts.some(f=>f.label===c.label&&f.text===norm(c.node.textContent)&&
    includes(clocks(c.node),clocks(f.node))&&includes(states(c.node),states(f.node)));
 return {target:button.getAttribute('aria-controls')===target&&button.dataset.detailDialog===target,
   modal:dialog.open&&dialog.matches(':modal'),focus:dialog.contains(document.activeElement),
   title:!!label&&norm(label.textContent)===norm(button.textContent)&&!!norm(label.textContent),
   layout:fit(dialog)&&fit(dialog.querySelector('.dialog-heading button')),
   facts:facts.length,row_field_count:cells.length,fact_fields_valid:facts.every(f=>!!f.label&&!!f.node),
   fields_match:cells.length>0&&cells.every(aligned),
   text_present:!!norm(dialog.innerText), clock_count:clocks(dialog).length,
   clocks_valid:clocks(dialog).every(x=>!!x&&Number.isFinite(Date.parse(x))),
   status_count:states(dialog).length,status_tokens_present:states(dialog).every(Boolean),
   daily_risk:button.innerText.trim().endsWith('· Riesgo diario')};
}"""

def detail(page, button, deadline):
    time_guard(deadline)
    target = button.get_attribute("aria-controls")
    require(bool(target and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target)), "VISUAL_DETAIL_TARGET_INVALID")
    dialog = page.locator("dialog[id=" + json.dumps(target) + "]")
    require(dialog.count() == 1, "VISUAL_DETAIL_TARGET_AMBIGUOUS")
    button.click(timeout=1500, no_wait_after=True)
    try:
        proof = button.evaluate(DETAIL_META, target)
        require(all(proof.get(k) is True for k in ("target","modal","focus","title","layout","fields_match",
                "text_present","clocks_valid","status_tokens_present","fact_fields_valid")) and proof["facts"] > 0 and proof["row_field_count"] > 0, "VISUAL_DETAIL_SEMANTICS")
        require(dialog.evaluate(visual.UNKNOWN_AUDIT)["total"] == 0, "VISUAL_DETAIL_GENERIC_UNKNOWN")
        if proof["daily_risk"]:
            require(visual.daily_risk_detail_matches(dialog), "VISUAL_DAILY_RISK_DETAIL_CONTRACT")
        last = dialog.locator(".dialog-body > dl.facts > div").last
        last.scroll_into_view_if_needed(timeout=1500)
        require(last.evaluate("""el=>{const r=el.getBoundingClientRect(),d=el.closest('dialog').getBoundingClientRect();
           return r.width>0&&r.bottom>Math.max(0,d.top)&&r.top<Math.min(innerHeight,d.bottom)}"""), "VISUAL_DETAIL_TAIL_UNREACHABLE")
        proof["last_fact_scroll_reached"] = True
        proof["generic_unknown"] = 0
    finally:
        page.keyboard.press("Escape")
        require(not dialog.evaluate("d=>d.open") and button.evaluate("b=>document.activeElement===b"), "VISUAL_DETAIL_CLOSE_FOCUS")
    proof["focus_restored"] = True
    return proof

def tables(page, deadline):
    result = []
    loc = page.locator("#terminal-content table:visible")
    require(loc.count() <= MAX_TABLES, "VISUAL_TABLE_BOUND")
    for i, table in enumerate(loc.all(), 1):
        time_guard(deadline)
        meta = table.evaluate(TABLE_ROWS)
        require(meta["total"] <= MAX_ROWS, "VISUAL_ROW_BOUND")
        require(meta["total"] or meta["empty_explained"], "VISUAL_EMPTY_TABLE_NO_EXPLANATION")
        require(len(meta["data_indices"]) == min(10, meta["total"])
                and len(meta["detail_indices"]) == min(10, meta["detail_rows"]), "VISUAL_ROW_SAMPLE_INCOMPLETE")
        record = {"ordinal":i,"available_rows":meta["total"],"available_detail_rows":meta["detail_rows"],
                  "required_rows":min(10,meta["total"]),"required_detail_rows":min(10,meta["detail_rows"]),
                  "title_present":meta["title_present"],"empty_explained":not meta["total"] and meta["empty_explained"],
                  "rows":[]}
        for index in sorted(set(meta["data_indices"]) | set(meta["detail_indices"])):
            time_guard(deadline)
            row=table.locator(":scope > tbody > tr").nth(index)
            facts=row.evaluate(ROW_META)
            require(0 < facts["cells"] <= MAX_COLUMNS and facts["visible_cells"]>0 and
                    all(facts[k] for k in ("text_present","clocks_valid","status_tokens_present")), "VISUAL_ROW_SEMANTICS")
            record["rows"].append({"ordinal":index+1,"first_data":index in meta["data_indices"],
                                   "first_detail":index in meta["detail_indices"],"facts":facts,"details":[]})
            buttons=row.locator("button[data-detail-dialog]:visible")
            require(buttons.count() <= MAX_DETAILS_PER_ROW, "VISUAL_DETAIL_BOUND")
            if index in meta["detail_indices"]:
                require(buttons.count()>0, "VISUAL_DETAIL_ROW_MISSING")
            for button in buttons.all():
                record["rows"][-1]["details"].append(detail(page,button,deadline))
        require(sum(r["first_data"] for r in record["rows"])==record["required_rows"] and
                sum(r["first_detail"] and bool(r["details"]) for r in record["rows"])==record["required_detail_rows"],
                "VISUAL_TABLE_DETAIL_SAMPLE_INCOMPLETE")
        result.append(record)
    return result

def screen(page, deadline):
    time_guard(deadline)
    content=page.locator("#terminal-content")
    require(content.is_visible(), "VISUAL_CONTENT_MISSING")
    page.evaluate("window.scrollTo(0,0)")
    meta=content.evaluate(SCREEN_META,sorted(SAFE_STATES))
    require(meta["heading_count"]>0 and meta["headings_nonempty"] and 0<meta["text_chars"]<=2*1024*1024
            and meta["overflow_px"]<=1 and meta["status_tokens_present"],"VISUAL_SCREEN_SEMANTICS")
    unknown=content.evaluate(visual.UNKNOWN_AUDIT)
    require(unknown["total"]==0,"VISUAL_SCREEN_GENERIC_UNKNOWN")
    meta["generic_unknown"]=0
    meta["tables"]=tables(page,deadline)
    return meta

def chunk(browser, expected, targets, receipt):
    deadline=time.monotonic()+CHUNK_SECONDS
    before=physical_guard(expected)
    coordinates=receipt["coordinates"]
    checks=[]
    with visual.dashboard_tunnel(coordinates,os.environ) as origin:
        context=browser.new_context(viewport=VIEWPORTS["desktop"],service_workers="block",
                                    locale="es-AR",timezone_id="America/Argentina/Buenos_Aires")
        request_count=0
        blocked=0
        last_request=0
        def restrict(route):
            nonlocal request_count,blocked,last_request
            u=urlsplit(route.request.url)
            if route.request.method!="GET" or u[:2]!=urlsplit(origin)[:2] or request_count>=MAX_REQUESTS:
                blocked+=1
                route.abort()
                return
            time.sleep(max(0,.25-(time.monotonic()-last_request)))
            last_request=time.monotonic()
            request_count+=1
            route.continue_()
        context.route("**/*",restrict)
        page=context.new_page()
        page.set_default_timeout(4000)
        js_errors=[]
        page.on("pageerror",lambda _:js_errors.append(True))
        try:
            health=page.goto(origin+"/health",timeout=6000)
            require(health is not None and health.ok and health.json().get("status")=="ok","VISUAL_HEALTH")
            page.goto(origin+"/",wait_until="domcontentloaded",timeout=6000)
            for path,view,is_canonical in targets:
                time_guard(deadline)
                receipt["active_scope"]={"path":path,"stage":"NAVIGATION"}
                result={"path":path,"view":view,"canonical":is_canonical,"screens":{}}
                checks.append(result)
                page.set_viewport_size(VIEWPORTS["desktop"])
                if is_canonical:
                    # A chunk can start in the middle of a menu. Open the
                    # exact primary document only when not already there.
                    group=visual.CANONICAL_PATHS[path][0]
                    if path not in visual.PRIMARY_ROUTES and not page.locator(".subnav").get_by_role("link",name=visual.NAVIGATION_LABELS[path],exact=True).count() and path!=visual.HISTORICAL_ANNUAL_PATH:
                        page.goto(origin+visual.SUBROUTES[group][0],wait_until="domcontentloaded",timeout=6000)
                    nav={}
                    visual.audit_route(page,origin,path,visual.CANONICAL_PATHS[path],nav)
                    require(nav.get("verified") and nav.get("menu_click_verified") and all(nav.get("menus",{}).get(k) for k in
                            ("primary_destinations_match","subview_destinations_match","active_primary","active_subview")),
                            "VISUAL_CANONICAL_MENU_PARITY")
                    result["navigation"]="REAL_MENU_CLICK"
                else:
                    response=page.goto(origin+path,wait_until="domcontentloaded",timeout=6000)
                    require(response and response.status==200 and
                            response.headers.get("x-porota-projection")==visual.PROJECTION_SCHEMA and
                            page.locator("#terminal-content").get_attribute("data-view")==view and
                            page.locator("#porota-paper-mode").get_attribute("aria-label")=="MODO SIMULACIÓN PRODUCTIVA",
                            "VISUAL_SECONDARY_ROUTE_PARITY")
                    result["navigation"]="EXACT_GET"
                for viewport,size in VIEWPORTS.items():
                    page.set_viewport_size(size)
                    receipt["active_scope"]={"path":path,"stage":viewport}
                    result["screens"][viewport]=screen(page,deadline)
            require(not js_errors and blocked==0,"VISUAL_BROWSER_NETWORK_OR_JS")
        finally:
            context.close()
    after=physical_guard(expected)
    require(before==after,"VISUAL_RUNTIME_CHANGED_DURING_CHUNK")
    return {"routes":checks,"requests":request_count,"guard_verified":True,"process_identity":before["pids"]}

def run(args):
    from playwright.sync_api import sync_playwright
    expected=json.loads(args.binding.read_bytes())
    runtime=decode_receipt(args.runtime.read_bytes())
    dashboard=decode_dashboard_receipt(args.dashboard.read_bytes())
    download=json.loads(args.download.read_bytes())
    require(valid_date(expected["date_ar"]),"VISUAL_DATE_BOUND")
    require(all(runtime[k]==expected[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")),"VISUAL_RUNTIME_BINDING")
    require(all(download[k]==expected[k] for k in ("source_sha","source_tree","image_id")) and
            download.get("schema")=="porota.release.download.v1" and
            (download["run_id"],download["run_attempt"],download["artifact_id"],download["artifact_digest"]) ==
            (expected["predeploy_run_id"],expected["predeploy_run_attempt"],expected["predeploy_artifact_id"],expected["predeploy_digest"]),
            "VISUAL_PREDEPLOY_BINDING")
    coords=visual.coordinates(runtime)
    validate_runtime_receipt(runtime,coords,0)
    require(dashboard["state"]=="VERIFICADO" and all(dashboard.get(k)==v for k,v in coords.items()),"VISUAL_CANONICAL_GATE")
    expected["roles"]=runtime["roles"]
    receipt={"schema":"rc6.physical-trader-visual.v1","state":"NO_VERIFICADO","coordinates":coords,
             "binding":{k:expected[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt","date_ar",
                 "predeploy_run_id","predeploy_run_attempt","predeploy_artifact_id","predeploy_digest","promotion_run_id","promotion_artifact_id","promotion_digest")},
             "dataset":"INSTALLED_RUNTIME","screenshots":0,"raw_dom_exported":False,
             "ledger_parity":"NO_VERIFICADO","full_trader_semantic_review":"NO_VERIFICADO","process_identifiers_exported":False,"chunks":[]}
    start=time.monotonic()
    try:
        specs=routes()
        stable_process_identity=None
        with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
            for i in range(0,len(specs),CHUNK_SIZE):
                require(valid_date(expected["date_ar"]) and time.monotonic()-start<TOTAL_SECONDS-CHUNK_SECONDS,
                        "VISUAL_TOTAL_BUDGET_OR_DATE")
                item=chunk(browser,expected,specs[i:i+CHUNK_SIZE],receipt)
                # PIDs and process-birth ticks are used only in-memory, never in the uploaded receipt.
                identity=item.pop("process_identity")
                if stable_process_identity is None:
                    stable_process_identity=identity
                else:
                    require(identity==stable_process_identity,"VISUAL_RUNTIME_CHANGED_BETWEEN_CHUNKS")
                item["process_identity_verified"]=True
                receipt["chunks"].append(item)
                receipt.pop("active_scope",None)
                time.sleep(2)  # release shared deploy lock between bounded groups
        require(sum(len(x["routes"]) for x in receipt["chunks"])==76,"VISUAL_INCOMPLETE_ROUTE_COVERAGE")
        receipt.update(state="VALIDADO_RUNTIME_DOM_QA",read_only=True,real_orders_sent=0)
    except Exception as error:
        reason=str(error)
        receipt["reason"]=reason if isinstance(error,ValueError) and re.fullmatch(r"VISUAL_[A-Z0-9_]{1,100}",reason) else "VISUAL_QA_UNVERIFIED"
    finally:
        receipt["elapsed_seconds"]=round(time.monotonic()-start,2)
        raw=json.dumps(receipt,allow_nan=False,separators=(",",":")).encode()
        require(len(raw)<=8*1024*1024,"VISUAL_RECEIPT_SIZE")
        args.output.write_bytes(raw+b"\n")
    return 0 if receipt["state"]=="VALIDADO_RUNTIME_DOM_QA" else 1


def self_test():
    """Local synthetic smoke before any host connection on Actions."""
    from playwright.sync_api import sync_playwright
    def modal_row(i):
        return f'<tr data-row="true"><td data-label="Clave">SYNTHETIC-PRIVATE-{i}</td><td data-label="Estado"><span data-status="READY">Listo</span><time datetime="2026-12-26">26/12</time></td><td data-label="Detalle"><button aria-controls="d{i}" data-detail-dialog="d{i}" onclick="document.getElementById(\'d{i}\').showModal()">Detalle {i}</button></td></tr>'
    def dialog(i):
        return f'<dialog id="d{i}" aria-labelledby="h{i}"><div class="dialog-heading"><h2 id="h{i}">Detalle {i}</h2><button onclick="document.getElementById(\'d{i}\').close()">Cerrar</button></div><div class="dialog-body"><dl class="facts"><div><dt>Clave</dt><dd>SYNTHETIC-PRIVATE-{i}</dd></div><div><dt>Estado</dt><dd><span data-status="READY">Listo</span><time datetime="2026-12-26">26/12</time></dd></div></dl></div></dialog>'
    html='<main id="terminal-content"><h1>SYNTHETIC-PRIVATE-HEADING</h1><section><h2>Tabla con mezcla</h2><table><tbody>'+''.join(f'<tr><td>Plain {i}</td><td>Fact</td></tr>' for i in range(12))+''.join(modal_row(i) for i in range(12))+'</tbody></table></section><section><h2>Tabla vacía</h2><table><tbody><tr><td class="empty" colspan="2">Sin filas</td></tr></tbody></table></section>'+''.join(dialog(i) for i in range(12))+'</main>'
    with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
        page=browser.new_page()
        page.set_content(html)
        for size in VIEWPORTS.values():
            page.set_viewport_size(size)
            proof=screen(page,time.monotonic()+90)
            t=proof['tables'][0]
            require(t['available_rows']==24 and t['required_rows']==10 and t['required_detail_rows']==10
                    and len(t['rows'])==20 and sum(len(r['details']) for r in t['rows'])==10, "VISUAL_SELF_TEST_COVERAGE")
            require(proof['tables'][1]['empty_explained'] and 'SYNTHETIC-PRIVATE-' not in json.dumps(proof)
                    and proof['status_counts']['READY']==12, "VISUAL_SELF_TEST_REDACTION")
        page.locator('#d0 dd').first.evaluate("(e)=>e.textContent='Altered'")
        try:
            screen(page,time.monotonic()+90)
        except ValueError as error:
            require(str(error)=='VISUAL_DETAIL_SEMANTICS',"VISUAL_SELF_TEST_WRONG_FAILURE")
        else:
            raise ValueError("VISUAL_SELF_TEST_FALSE_GREEN")
    print("PHYSICAL_VISUAL_SYNTHETIC_SMOKE_PASS")
    return 0

def main():
    if sys.argv[1:]==["--self-test"]:
        try:
            return self_test()
        except Exception:
            print("VISUAL_SYNTHETIC_SMOKE_FAILED",file=sys.stderr)
            return 1
    p=argparse.ArgumentParser()
    for name in ("binding","runtime","dashboard","download","output"):
        p.add_argument("--"+name,type=Path,required=True)
    try:
        return run(p.parse_args())
    except Exception:
        # Never emit third-party error text, URL fragments or data.
        print("VISUAL_PHYSICAL_BINDING_OR_RECEIPT_FAILED",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
