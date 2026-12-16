"""Inspect menu data and local dialogs through the release's GET-only tunnel.

The reader holds page text only in RAM. The receipt contains counters, public
instrument labels from the SQLite evidence and a fixed vocabulary, not page text.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import traceback
from zoneinfo import ZoneInfo

import read_dashboard as ui
from scripts import rc6_dashboard_playwright_postdeploy as release

STATUSES = frozenset("""PASS HOLD FAIL BLOCKED OK OPEN CLOSED CURRENT RUNNING READY DEGRADED SKIPPED
STALE AVAILABLE UNAVAILABLE ERROR VERIFIED VERIFIED_CURRENT VERIFIED_HISTORICAL BLOCKED_BY_POLICY
OPENED_SIMULATED OBSERVATION_ONLY PENDING PENDING_QUANTITY NOT_EVALUATED NO_VERIFICADO
SUBSCRIBE_REQUESTED SUBSCRIBED REDEEM_REQUESTED REDEEMED SETTLED UNVERIFIED INCOMPLETE
ECONOMICS_UNAVAILABLE FI_LIQUIDITY_EXPERIMENT_ONLY NO_VERIFICADO_OOS NO_VERIFICADO_AWAITING_RECONCILIATION
MISSING NO_EVIDENCE EXPIRED PARTIAL FRESH HEALTHY OBSERVED PUBLISHED NO_DATA EMPTY APPROVED""".split())
TERMS = ("real_orders_sent=0","PRODUCTION_PAPER","SIMULATION","ADRDOLA","ADBAICA","ADBARFA",
         "MELI","TXAR","MERV","PLC4O","S26F7","YM34O","AL30","AGRO","DLR/DIC26","DLR/ENE27","DLR/FEB27",
         "EXIT_READER_UNAVAILABLE","DEPTH_NO_VERIFICADO","MAX_HOLD_PAPER","FI_REVIEW_NET_INSUFFICIENT",
         "Prueba de liquidez PAPER","sin pronóstico de ganancia","Sin evaluar","NO_VERIFICADO",
         "falta de evidencia","sin evidencia","vencida","vencido","Sin observaciones","Sin registros",
         "Sin resultados","sin operaciones","fuera del avance","bloqueado","M0 a M11","Contrafactual",
         "Experimento","Falta el recibo","evidencia vigente","no acredit","no disponible","error interno",
         "Error 500","Traceback (most recent call last)","NaN","undefined","[object Object]","Invalid Date")
LEAK = ("Error 500","Traceback (most recent call last)","NaN","undefined","[object Object]","Invalid Date")
ART=ZoneInfo("America/Argentina/Buenos_Aires")


def summarize(item, symbols):
    data=[item["surface"]]+[d["content"] for d in item["dialogs"]]+item["disclosures"]
    main=data[0]
    body="\n".join(block["text"] for block in data)
    statuses=Counter()
    progress={}
    for part in data:
        for _,state,_ in part['explained']:
            if state:
                statuses[state if state in STATUSES else "OTHER"]+=1
        for key,status,txt in part['progress']:
            if not re.fullmatch(r'M(?:[0-9]|10|11)',key):
                continue
            counts=re.search(r"\b(\d{1,3}/\d{1,3}) criterios",txt)
            progress[key]=[status if status in STATUSES else "OTHER",counts[1] if counts else None]
    counts={term:len(re.findall(r"(?<!\w)"+re.escape(term)+r"(?!\w)",body,re.I)) for term in TERMS}
    shown=[sym for sym in symbols if re.search(r"(?<![\w/.])"+re.escape(sym)+r"(?![\w/.])",body)]
    rows=[[len(t['headings']),len(t['rows'])] for t in main['tables']]
    return dict(text_length=len(main["text"].strip()),sha256=hashlib.sha256(body.encode()).hexdigest(),
                tables=rows,controls=item["detail_controls"],read=len(item["dialogs"]),shown=shown,
                nested=sum(x["nested"] for x in item["dialogs"]),expansions=item["disclosure_controls"],
                expanded=len(item["disclosures"]),failures=len(item["failed"]),statuses=statuses,
                progress=progress,terms={k:n for k,n in counts.items() if n},
                apparent_render_errors=[k for k in LEAK if counts[k]])


def measured_cases(scope):
    """Reconcile the text read in the laboratory. Never export headings or page content."""
    block=scope["summary"]
    match=re.search(r"Acumulado del laboratorio · (\d{1,12}) decisiones observadas · (\d{1,12}) casos registrados\.",block)
    totals=re.search(r"Grupos con resultados medidos en el corte · (\d{1,10})\.",block)
    if not match or not totals or scope["retained"] is None:
        assert "no concilia" not in block.lower()
        return dict(state="NO_VERIFICADO")
    seen,registered=map(int,match.groups())
    retained=int(scope["retained"])
    assert retained<=registered<=seen and "no concilia" not in block.lower()
    assert re.search(rf"Última muestra conservada · {retained} casos\b",block)
    rows=[]
    for entry in scope["cards"]:
        n=int(entry["size"])
        m=re.fullmatch(r"(\d+) casos · (\d+) de (\d+) evaluaciones con puntaje",entry["heading"])
        assert m and int(m[1])==n and n>0 and int(m[2])<=int(m[3])
        horizons={}
        for t in entry["items"]:
            measured=re.fullmatch(r"(\d+) (min|s) · (\d+) con medición · (\d+) sin horizonte cumplido o libro válido(?: · (\d+) sin otra evidencia necesaria)?",t)
            assert measured
            seconds=int(measured[1])*(60 if measured[2]=="min" else 1)
            counts=[int(u or 0) for u in measured.groups()[2:]]
            assert seconds>0 and seconds not in horizons and sum(counts)==n
            horizons[seconds]=counts
        rows.append(dict(n=n,scored=int(m[2]),assessed=int(m[3]),horizons=horizons))
    assert sum(r["n"] for r in rows)==retained
    return dict(state="RECONCILED",seen=seen,registered=registered,retained=retained,
                measured_groups=int(totals[1]),cards=rows,partial="Muestra parcial" in block)


def inspect(page, base, deadline, output, symbols, report):
    routes=[(p,v,True) for p,v in release.CANONICAL_PATHS.items()]
    routes.extend((p,v,False) for p,v in release.SECONDARY_ROUTES.items())
    routes.extend((p,v,False) for p,v in ui.RELATED.items() if p.startswith("/analitica/contrafactuales?channel=")
                  and p not in release.SECONDARY_ROUTES and "&" not in p)
    requested={'/','/trading/tesoreria'}
    required=requested|{p.rsplit('/',1)[0] for p in requested if p.count('/')>1}
    routes=[t for t in routes if t[0] in required]
    assert [t[0] for t in routes]==['/','/trading','/trading/tesoreria']
    assert all(t[2] for t in routes)
    output['expected']=len(routes)
    page.goto(base+"/",wait_until="domcontentloaded",timeout=10000)
    for path,view,menu in routes:
        row=dict(path=path,canonical=menu,verified=False)
        output['surface'].append(row)
        if time.monotonic()>=deadline:
            row['error']="DEADLINE"
            continue
        try:
            nav={}
            if menu:
                release.audit_route(page,base,path,view,nav)
                row['via_menu']=nav.get('menu_click_verified') is True
                assert nav['verified'] and row['via_menu']
            else:
                assert ui.read_related(page,base,path,view)
            root=page.locator("#terminal-content")
            for device,width,height in (("desktop",1440,900),("tablet",800,1100)):
                if device=="tablet":
                    page.set_viewport_size(dict(width=width,height=height))
                assert time.monotonic()<deadline
                evidence=ui.contents(page,root,deadline)
                summary=summarize(evidence,symbols)
                if path in ("/","/trading/tesoreria"):
                    from panel_money_20261216 import compare
                    summary["sql"]=compare(root,path,report)
                if path=="/analitica/experimentos":
                    panel=root.locator("[data-experiment-lab]")
                    assert panel.count()==1 and panel.is_visible()
                    scope=panel.evaluate("""n => ({summary:n.innerText,
                      retained:n.querySelector('[data-experiment-retained]')?.dataset.experimentRetained ?? null,
                      cards:[...n.querySelectorAll('[data-experiment-cases]')].map(card => ({
                        size:card.dataset.experimentCases, heading:card.querySelector('p').innerText,
                        items:[...card.querySelectorAll('li')].map(li=>li.innerText)}))})""")
                    summary["experiments"]=measured_cases(scope)
                summary['overflow']=root.evaluate("n => Math.max(0, document.documentElement.scrollWidth-window.innerWidth)")
                summary['unexplained']=root.evaluate(release.UNKNOWN_AUDIT)['unexplained']
                row[device]=summary
            if path=="/trading/tesoreria":
                from panel_money_20261216 import follow_redemptions
                for device,width,height in (("tablet",800,1100),("desktop",1440,900)):
                    page.set_viewport_size(dict(width=width,height=height))
                    if device=="desktop":
                        page.goto(base+path,wait_until="domcontentloaded",timeout=8500)
                    check=follow_redemptions(root,page,report["home_reference"])
                    row[device]["sql"]["additional_page"]=check
                    row[device]["sql"]["matched"] &= check["matched"]
            row['verified']=all(
                x['text_length']>0 and x.get('sql',{'matched':True})['matched'] and not(x['failures'] or x['overflow'] or x['unexplained'] or x['apparent_render_errors'])
                and x['controls']==x['read'] and x['expansions']==x['expanded']
                for x in (row['desktop'],row['tablet']))
        except Exception as e:
            row.update(error=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
        finally:
            page.set_viewport_size(dict(width=1440,height=900))
            row["at"]=ui.clock()


def main(runtime_path, snapshot, result):
    runtime=release.decode_receipt(runtime_path.read_bytes())
    expected=release.coordinates(runtime)
    release.validate_runtime_receipt(runtime,expected,0)
    obs=json.loads(snapshot.read_bytes())
    assert obs['orders_guard']=='BLOCKED' and obs['execution_mode']=='SIMULATION'
    assert obs['operating_mode']=='PRODUCTION_PAPER' and obs["provider_requests"]==obs['postflight']['orders']==0
    assert obs['read_only'] and obs['shadow_isolated']
    assert all(runtime[k]==obs[k] for k in ('source_sha','source_tree','deployment_sha','image_id'))
    cut,=obs["chunks"]
    start=datetime.now(timezone.utc)
    t=datetime.fromisoformat(cut['observed_at_utc'])
    assert cut["query_only"] and cut["real_orders_sent"]==0 and 0<=(start-t).total_seconds()<1800
    assert start.astimezone(ART).date().isoformat()==t.astimezone(ART).date().isoformat()=="2026-12-16"
    symbols=sorted({x['key'][0] for x in cut["report"]["decisions_today"]["fills"]
                    if re.fullmatch(r"[A-Z0-9./-]{1,22}",x['key'][0])})
    output=dict(source=runtime["source_sha"],observed_db=t.isoformat(),surface=[],read_only=True,
                real_orders_sent_at_cut=0,fill_symbols=symbols,started=start.isoformat(),ok=False)
    errors=[]
    try:
        with release.dashboard_tunnel(expected,os.environ) as base, ui.sync_playwright() as api:
            deadline=time.monotonic()+release.PROXY_SECONDS-35
            with api.chromium.launch(channel="chrome") as browser:
                ctx=browser.new_context(viewport=dict(width=1440,height=900),service_workers="block",accept_downloads=False)
                ctx.route("**/*",lambda r:r.continue_() if r.request.method=="GET" and
                          r.request.url.startswith(base+"/") else r.abort())
                page=ctx.new_page()
                page.on("pageerror",lambda _:errors.append(1))
                page.set_default_timeout(5000)
                page.emulate_media(reduced_motion="reduce")
                inspect(page,base,deadline,output,symbols,cut["report"])
                output["ok"]=not errors and len(output["surface"])==output["expected"] and all(
                    row['verified'] for row in output["surface"]) and sum("sql" in row[d] for row in output["surface"] for d in ("desktop","tablet"))==4
    except Exception as e:
        output.update(error=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
    output.update(js_errors=len(errors),finished=ui.clock())
    result.write_text(json.dumps(output,sort_keys=True,ensure_ascii=False))
    print("PANEL_SUMMARY",output["ok"],len(output["surface"]),sum(x["verified"] for x in output["surface"]),len(errors))
    return int(not output["ok"])


if __name__=="__main__":
    assert __debug__
    raise SystemExit(main(*map(Path,sys.argv[1:])))
