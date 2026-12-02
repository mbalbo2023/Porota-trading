"""Exercise every canonical tablet route and detail. Store allowlisted DOM and masked pixels only."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlencode

import browser_audit_extra as base
import postdeploy_guard as guard

PUBLIC = {"GGAL","SUPV","CEPU","BMA","PAMP","YPFD"}
CODES = {"ANNUAL_REFERENCE_ONLY","SOURCE_REPORTED","UNKNOWN:IOL_MCP","IA_SEMANAL","LIVE_SELECTION",
         "EXIT_PRIORITY","NOT_EVALUATED","STOP_PAPER","EXECUTABLE","BLOCKED_BY_POLICY","CURRENT","ARS","BID"}
SAFE_QUERY = base.QUERY_NAMES | {"history_cursor"}
base.QUERY_NAMES = SAFE_QUERY

# Keep only entire, source-listed static labels, explicit states and displayed source timestamps.
# Backing fields and amounts in mixed text, image elements and editable controls stay masked.
MASK = r"""labels=>{
 const ok=new Set(labels), w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT),nodes=[];
 while(w.nextNode())nodes.push(w.currentNode);
 for(const node of nodes){
   const p=node.parentElement,t=node.textContent.trim();
   if(!p||!t||!p.getClientRects().length||p.closest('script,style,template,noscript,textarea,select')||ok.has(t)
      ||/^M(?:1[01]|[0-9])$/.test(t)||/^\d\d\/\d\d(?:\/\d{4})? \d\d:\d\d:\d\d ART$/.test(t))continue;
   const wrap=document.createElement('span');wrap.setAttribute('data-audit-private','');node.replaceWith(wrap);wrap.append(node);
 }
}"""
UNMASK = "()=>document.querySelectorAll('[data-audit-private]').forEach(w=>w.replaceWith(...w.childNodes))"


def photo(page, folder, name, cfg):
    if not re.fullmatch(r'[a-z0-9_-]{1,100}',name):
        raise ValueError("INVALID_CAPTURE_NAME")
    page.evaluate(MASK,cfg["safe_text"])
    try:
        redact = page.locator("[data-audit-private],input,select,textarea,img,canvas,video,svg,iframe,object,embed,[contenteditable=true]")
        page.screenshot(path=str(folder/(name+".png")),mask=[redact],mask_color="#3b4350",
                        style="*::before,*::after{content:none!important} *{background-image:none!important}",
                        animations="disabled",timeout=4500)
    finally: page.evaluate(UNMASK)


def status(error):
    value=str(error)
    return value if isinstance(error,ValueError) and re.fullmatch('[A-Z0-9_]{1,85}',value) else "BROWSER_CHECK_FAILED"


def config(release,root):
    from rc6_trader_dashboard.components import PAGE_REASONS
    labels=base.source_labels(root)
    codes=sorted(set(base.CODES)|CODES)
    return {"codes":codes,"labels":labels,"phrases":{**base.PHRASES,**{v:k for k,v in PAGE_REASONS.items() if isinstance(v,str)}},
            "counts":sorted(base.COUNT_FIELDS),"symbols":sorted(PUBLIC),"query":sorted(SAFE_QUERY),
            "safe_text":sorted(set(labels)|set(codes)|set(release.NAVIGATION_LABELS.values())|
                               {"Cerrar detalle","Estado de lectura","Detalle","Mostrar 10 más","Mostrar menos","PAPER","SHADOW",
                                "Serie histórica de referencia","Objetivo, evidencia y brecha por hito","Siguiente ventana programada"})}


def capture_dialog(page, button, directory, name, cfg):
    result={"opened":False,"closed":False,"focus_restored":False}
    try:
        target=button.get_attribute("aria-controls")
        if not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}",target): raise ValueError("DIALOG_TARGET_INVALID")
        button.evaluate("x=>x.scrollIntoView({block:'center',behavior:'instant'})")
        button.click(timeout=2500)
        box=page.locator("dialog[id="+json.dumps(target)+"]")
        result["opened"]=box.evaluate("n=>n.open&&n.matches(':modal')")
        if not result["opened"]: raise ValueError("DIALOG_NOT_MODAL")
        facts=box.evaluate(base.DOM,cfg)
        result.update(fields=facts["facts"],clipped=facts["clipped"])
        label=re.fullmatch(r"validation-(M(?:1[01]|[0-9]))-dialog",target)
        if label: result["milestone"]=label.group(1)
        result.update(box.evaluate(r"""el=>{
            const facts=new Map([...el.querySelectorAll('dl.facts>div')].map(x=>[x.querySelector('dt')?.innerText.trim(),x.querySelector('dd')]));
            const text=k=>facts.get(k)?.innerText.trim()||'', source=text('Fuente de la identidad');
            const valid=k=>!!facts.get(k)&&!facts.get(k).querySelector('.unverified-value')&&!facts.get(k).matches('.unverified-value');
            const observed=k=>valid(k)&&/[-+−]?[\d.,]+\s*%/.test(text(k));
            const coverage=text('Cobertura de libros'), n=coverage.match(/"libros válidos"\s*:\s*(\d+)/);
            const rawReason=text('Motivo registrado')+' '+text('Primer filtro o resultado');
            const reason=/EXIT_READER_UNAVAILABLE|lector de salidas no estaba disponible/i.test(rawReason)?'EXIT_READER_UNAVAILABLE':
              /SIGNAL_EVENT_SPAN_INSUFFICIENT|cubrieron menos tiempo/i.test(rawReason)?'SIGNAL_EVENT_SPAN_INSUFFICIENT':
              /BASELINE_SCORE_THRESHOLD|debajo del umbral/i.test(rawReason)?'BASELINE_SCORE_THRESHOLD':null;
            return {decision_reason:reason,observed_book_count:n?Number(n[1]):null,currency_ars:text('Moneda')==='ARS',source_pit:source.includes("Identidad acreditada por la cotización del recibo de esta decisión."),
               economics_skipped:/NOT_EVALUATED|[Nn]o evaluad/.test(text('Economía')+' '+text('Evaluación económica y costos'))||
                                /[Ss]in evaluación económica tras el filtro/.test(text('Evaluación económica y costos')),
               stop_factual:(text('Código de salida')+' '+text('Motivo de salida')).includes('STOP_PAPER'),
               trigger_historical_gap:/primer cruce|primer libro/i.test(text('Primer libro disparador'))&&/falta|históric/i.test(text('Primer libro disparador')),
               mfe_measured:observed('MFE observada'),mae_measured:observed('MAE observada'),
               book_coverage:valid('Cobertura de libros')&&/libros válidos/i.test(text('Cobertura de libros')),
               next_window_present:valid('Siguiente ventana programada')&&/ART/.test(text('Siguiente ventana programada')),
               campaign_scope_present:!!text('Vigencia del recibo'),campaign_release_present:!!text('Release del recibo'),
               m11_blocked:/bloquead|BLOCKED/i.test(el.innerText)};
          }"""))
        photo(page,directory,name,cfg)
        result["image"]=name+".png"
        box.get_by_role("button",name="Cerrar detalle",exact=True).click(timeout=2000)
        result["closed"]=not box.evaluate("n=>n.open")
        result["focus_restored"]=button.evaluate("n=>document.activeElement===n")
    except Exception as exc:
        result["reason"]=status(exc)
        try:
            photo(page,directory,name+"-failed",cfg)
            result["failure_image"]=name+"-failed.png"
        except Exception: pass
        try: page.keyboard.press("Escape")
        except Exception: pass
    return result


def page_proof(page, origin, path, release, cfg, folder, idx):
    if path in release.PRIMARY_ROUTES: page.locator("#terminal-menu").click(timeout=2200)
    obj={}
    release.audit_route(page,origin,path,release.CANONICAL_PATHS[path],obj)
    out={k:obj[k] for k in ("verified","http_status","navigation","menu_click_verified","horizontal_overflow_px") if k in obj}
    out["path"]=path
    if not obj.get("verified"):
        photo(page,folder,f"view-{idx:02d}-failed",cfg)
        out["failure_image"]=f"view-{idx:02d}-failed.png"
        return out
    panel=page.locator("#terminal-content")
    view=panel.evaluate(base.DOM,cfg)
    out["view"]={k:view[k] for k in ("clock","phase","orders_zero","rows","visible_dialogs","disclosures","cards","areas")}
    name=f"view-{idx:02d}"
    photo(page,folder,name,cfg)
    out["image"]=name+".png"
    # Count and open all visible row and non-row triggers, including the twelve validation milestones.
    buttons=panel.locator("button[data-detail-dialog]:visible")
    out["dialog_count"]=buttons.count()
    out["dialogs"]=[capture_dialog(page,buttons.nth(i),folder,f"{name}-detail-{i+1:03d}",cfg) for i in range(out["dialog_count"])]
    if path=="/analitica/reportes":
        out["weekly_ia_rows"]=panel.locator("tr[data-row] td[data-label='Tipo']").evaluate_all("xs=>xs.filter(x=>x.innerText.trim()==='IA_SEMANAL').length")
    if path in ("/en-vivo/capacidad","/sistema/evidencia","/en-vivo","/universo/discovery","/sistema/workers"):
        out["shadow_context"]=panel.evaluate(r"""el=>{const t=el.innerText.toLowerCase();return {
            live_labeled:/selección de (la )?rueda|selección iol en rueda|live.selection|selección vigente/.test(t),
            history_labeled:/históri|poscierre|cierre de rueda/.test(t),
            no_current_explained:/venci|falta|no.public|ausen|sin.corte/.test(t),
            exit_priority:/prioridad de salida|exit.priority/.test(t),baseline:/baseline|presupuesto/i.test(t)}}""")
    return out


def historical(page,origin,release,cfg,folder,facts):
    allowed=set(release.CANONICAL_PATHS)
    def go(path,params=None):
        base.go(page,origin,path+("?"+urlencode(params) if params else ""),allowed)
    def find(symbol,clock,field):
        rows=page.locator("#terminal-content tr[data-row]")
        ticker=page.locator("td[data-label='Instrumento']").filter(has_text=re.compile("^"+re.escape(symbol)+"$"))
        clock_cell=page.locator("td[data-label='"+field+"']").filter(
            has_text=re.compile(r"^02/12(?:/2026)?\s+"+re.escape(clock)+r"\s+ART$"))
        return rows.filter(has=ticker).filter(has=clock_cell)
    out={"holds":[],"stops":[]}
    offsets=defaultdict(list)
    source_rows=facts.get("hold_pages")
    for row in source_rows if isinstance(source_rows,list) else []:
        if row["symbol"] not in PUBLIC: continue
        out["holds"].append({"symbol":row["symbol"],"clock_art":row["clock_art"],"sql_matches":row["matched"]})
        if type(row.get("offset")) is int: offsets[row["offset"]].append(out["holds"][-1])
    for offset,items in sorted(offsets.items()):
        for delta in (0,10,20,30,-10):
            pending=[x for x in items if "detail" not in x]
            if not pending: break
            go("/en-vivo/decisiones",{"offset":max(0,offset+delta)})
            for item in pending:
                row=find(item["symbol"],item["clock_art"],"Decisión")
                if row.count()!=1: continue
                name="hold-"+item["symbol"].lower()+"-"+item["clock_art"].replace(":","")
                item["detail"]=capture_dialog(page,row.locator("button[data-detail-dialog]"),folder,name,cfg)
    for symbol,closed in (("SUPV","11:36:38"),("CEPU","11:42:42")):
        route="/en-vivo/cierres"
        go(route,{"q":symbol})
        row=find(symbol,closed,"Cierre")
        if not row.count():
            route="/analitica/salidas"
            go(route,{"q":symbol})
            row=find(symbol,closed,"Cierre")
        item={"symbol":symbol,"closed_art":closed,"matched":row.count(),"route":route}
        if row.count()==1:
            item["detail"]=capture_dialog(page,row.locator("button[data-detail-dialog]"),folder,"stop-"+symbol.lower(),cfg)
        out["stops"].append(item)
    go("/analitica/anual")
    links=page.locator("#terminal-content a[href^='/analitica/anual?identity=']:visible")
    certified=links.filter(has_text="Serie con identidad y bases acreditadas")
    sample={"visible_series":links.count(),"contractual_links_on_page":certified.count(),"selector_link_opened":False}
    if links.count():
        selected=certified.first if certified.count() else links.first
        with page.expect_navigation(wait_until="domcontentloaded",timeout=9000) as clicked:
            selected.click(timeout=2500)
        sample.update(selector_link_opened=bool(clicked.value and clicked.value.ok),
                      contractual_report=page.locator("#terminal-content").evaluate("n=>n.innerText.includes('Último cierre')&&n.innerText.includes('Moneda ')"),
                      reference_only=page.locator("#terminal-content").evaluate("n=>n.innerText.includes('ANNUAL_REFERENCE_ONLY')"))
        photo(page,folder,"annual-selector-link",cfg)
    out["annual_selector"]=sample
    reference={"identity":json.dumps(["GGAL","ACCIONES","BCBA","UNKNOWN","UNKNOWN"],separators=(",",":")),
               "price_basis":"SOURCE_REPORTED","adjustment_basis":"UNKNOWN:IOL_MCP"}
    go("/analitica/anual",reference)
    out["ggal_reference"]=page.locator("#terminal-content").evaluate(r"""e=>{const t=e.innerText;
        return {reason:t.includes('ANNUAL_REFERENCE_ONLY'),bars_in_view:Number((t.match(/\b(\d{1,3}) barras consultadas/)||[])[1])||null,
        suggestion:t.includes('Sugerencia compra/venta'),comparable:/Máxima caída del año|Volatilidad realizada anualizada/.test(t),
        source:t.includes('IOL_MCP')&&t.includes('UNKNOWN:IOL_MCP')};}""")
    photo(page,folder,"ggal-reference",cfg)
    return out


def run(reference,source_file,output,product,channel="chrome"):
    from playwright.sync_api import sync_playwright
    from scripts import rc6_dashboard_playwright_postdeploy as release
    if not Path(release.__file__).resolve().is_relative_to(product.resolve()): raise ValueError("PRODUCT_MODULE_ORIGIN_UNVERIFIED")
    pin=guard.read_pin(guard.FOLDER/"postdeploy_pin.json")
    receipt=release.decode_receipt(reference.read_bytes())
    expected=guard.validate(receipt,pin)
    pins={k:pin[k] for k in guard.PINS}
    causal=json.loads(source_file.read_text()) if source_file.is_file() else {}
    if causal and (causal.get("pin")!=pins or causal.get("guard")!="BLOCKED" or causal.get("real_orders_sent")!=0):
        raise ValueError("SOURCE_RECEIPT_COORDINATES_MISMATCH")
    folder=output.parent/"screens";folder.mkdir(exist_ok=True)
    out={"schema":"porota.postdeploy.tablet.photo.v1","started_utc":base.stamp(),"pin":pins,"routes":[],"tunnels":[],"errors":[]}
    cfg=config(release,product)
    def save():
        part=output.with_suffix(".partial")
        part.write_text(json.dumps(out,ensure_ascii=False,separators=(",",":"))+"\n");part.replace(output)
    save()
    with sync_playwright() as pw, pw.chromium.launch(channel=channel) as browser:
        groups=defaultdict(list)
        for idx,(path,view) in enumerate(release.CANONICAL_PATHS.items(),1): groups[view[0]].append((idx,path))
        for group,routes in [*groups.items(),("historical",[])]:
            proof={"scope":group,"begin_utc":base.stamp(),"verified":False};out["tunnels"].append(proof)
            try:
                with release.dashboard_tunnel(expected,os.environ) as origin:
                    context=browser.new_context(viewport={"width":800,"height":1100},has_touch=True,service_workers="block")
                    denied=Counter();errors=[]
                    allowed=set(release.CANONICAL_PATHS)|{"/health","/favicon.ico"}
                    def restrict(route):
                        if route.request.method=="GET" and base.safe_target(origin,route.request.url,allowed):route.continue_()
                        else: denied["outside_get_scope"]+=1;route.abort()
                    context.route("**/*",restrict)
                    page=context.new_page();page.set_default_timeout(2500);page.on("pageerror",lambda _e:errors.append(True))
                    try:
                        base.go(page,origin,"/",allowed)
                        if group=="historical":
                            out["historical"]=historical(page,origin,release,cfg,folder,causal.get("evidence",{}))
                        for idx,path in routes:
                            try: out["routes"].append(page_proof(page,origin,path,release,cfg,folder,idx))
                            except Exception as exc:
                                failure={"path":path,"reason":status(exc)}
                                try:
                                    photo(page,folder,f"view-{idx:02d}-failed",cfg)
                                    failure["failure_image"]=f"view-{idx:02d}-failed.png"
                                except Exception: pass
                                out["routes"].append(failure)
                            save()
                    finally:
                        proof.update(blocked_requests=dict(denied),javascript_errors=len(errors));context.close()
                proof["verified"]=True
            except Exception as exc: out["errors"].append({"stage":group,"reason":status(exc)})
            proof["end_utc"]=base.stamp();save()
    out["finished_utc"]=base.stamp()
    all_rows=out["routes"];dialogs=[d for r in all_rows for d in r.get("dialogs",[])]
    out["coverage"]={"canonical_expected":len(release.CANONICAL_PATHS),"canonical_rendered":sum(bool(r.get("verified")) for r in all_rows),
                     "clicked_menu":sum(bool(r.get("menu_click_verified")) for r in all_rows),
                     "orders_zero":sum(bool(r.get("view",{}).get("orders_zero")) for r in all_rows),
                     "detail_expected":sum(r.get("dialog_count",0) for r in all_rows),"detail_opened":sum(bool(d.get("opened")) for d in dialogs),
                     "detail_closed_and_focused":sum(bool(d.get("closed") and d.get("focus_restored")) for d in dialogs),
                     "screenshots":len(list(folder.glob("*.png")))}
    save()
    return int(bool(out["errors"]) or any(not t["verified"] or t["javascript_errors"] for t in out["tunnels"]) or
               any(not r.get("menu_click_verified") or not r.get("view",{}).get("orders_zero") for r in all_rows)
               or len(all_rows)!=len(release.CANONICAL_PATHS) or any(not(d.get("closed") and d.get("focus_restored")) for d in dialogs))


if __name__=="__main__":
    sys.exit(run(*(Path(s) for s in sys.argv[1:])))
