#!/usr/bin/env python3
"""Read the #236 tablet dashboard through its release-pinned GET-only Actions tunnel."""
import argparse
import ast
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qs, urljoin, urlsplit, urlencode

PRODUCT = 'c35734077f885e2bb6e020f7a18f454663b410f0'
PINS = {'deployment_sha': PRODUCT, 'source_sha': '5c0ef5e51f020bf48173656492a5c26c78e3a087',
        'source_tree': 'c594069b40f836966ffaf819abf7548d37cd4874',
        'image_id': 'sha256:2e4265e2570798dbbc1549c7eba9094647ae39e6463453359aca717330a7387b', 'attempt': '46880104032-1'}
TARGETS = {'/en-vivo/oportunidades': ['GGAL','SUPV'], '/universo/discovery': ['GGAL','SUPV'],
           '/en-vivo/decisiones': ['BMA','PAMP','YPFD'], '/en-vivo/cierres': ['SUPV','CEPU'], '/en-vivo/posiciones': ['GGAL']}
FOCUS = {'/en-vivo/capacidad','/en-vivo/workers','/universo/coverage','/universo/excluidos','/universo/familias',
         '/riesgo/limites','/riesgo/event-risk','/riesgo/exposicion','/analitica/anual','/analitica/contrafactuales',
         '/analitica/cierre-diario','/analitica/reportes','/sistema','/sistema/salud','/sistema/workers','/sistema/integraciones',
         '/sistema/evidencia','/sistema/validacion','/instrumentos/mercado', *TARGETS}
CODES = '''SCANNER_CAPACITY HOT WARM COLD READY BUY HOLD STOP_PAPER MARKET_OPEN MARKET_CLOSED MARKET_PREOPEN
PRODUCTION_PAPER SIMULATION EXIT_READER_UNAVAILABLE NOT_EVALUATED SIGNAL_EVENT_SPAN_INSUFFICIENT
IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE OBSERVING_IOL SHADOW_IDLE_MARKET_CLOSED HISTORY_READ_ERROR
ANNUAL_NO_SELECTABLE_CANONICAL_SERIES ANNUAL_SOURCE_UNAVAILABLE ANNUAL_NO_CANONICAL_BARS ANNUAL_READ_BUDGET_OR_SCHEMA
ANNUAL_PUBLICATION_CLOCK_UNVERIFIED CACHE_STALE OBSERVE_ONLY WOULD_CONFIRM WOULD_WARN WOULD_REJECT INSUFFICIENT_EVIDENCE
SIN_PUBLICACION NO_MEDIDO NOT_MEASURED LAST_GENERATION_HISTORICAL_NOT_LIVE NO_VERIFICADO
SHADOW_CUT_NOT_FRESH COMMITTED_GENERATION_NOT_PUBLISHED COMMITTED_GENERATION_REJECTED
SELECT_EXACT_IDENTITY_FOR_MARKET SELECT_EXACT_IDENTITY_FOR_CONTRACT REQUIERE_IDENTIDAD NOT_READY
UNIVERSE_SHADOW EQUITY_SPOT SCALPING BINDING SHADOW NATIVE_FACTUAL BASELINE BASELINE_FAIL_CLOSED
CATALOG_ELIGIBLE CATALOG_BLOCKED AVAILABLE UNAVAILABLE STALE FRESH VERIFIED_CURRENT VERIFIED_HISTORICAL
BLOCKED_BY_POLICY PENDING BLOCKED STOP TARGET MAX_HOLD CIERRE_EOD GGAL SUPV CEPU BMA PAMP YPFD
ACCIONES CEDEARS BONOS LETRAS OBLIGACIONES ETFS OPCIONES FUTUROS CAUCIONES FCI ARS USD BYMA
paper_positions paper_decisions paper_exit_reader_state paper_daily_risk history_canonical_v2 CURRENT.json
live-selection.json.gz source_sync IOL_REST_MARKETDATA IOL_REST IOL_WEBSOCKET SHADOW_SELECTOR'''.split()
PHRASES = {'Sin registros en este scope':'EMPTY_SCOPE', 'Sin aptitud de catálogo':'CATALOG_BLOCKED',
 'Apta en catálogo':'CATALOG_ELIGIBLE','Falta un corte SHADOW vigente':'SHADOW_CUT_NOT_FRESH',
 'Total de filas sin acreditar':'TOTAL_UNKNOWN','Evidencia vencida':'STALE_EVIDENCE',
 'evidencia histórica o no vinculada':'HISTORICAL_OR_UNBOUND', 'vigente al corte':'CURRENT_AT_CUT',
 'sin moneda':'CURRENCY_GAP','sin SHA acreditado':'RELEASE_GAP','Reporte IA':'AI_REPORT',
 'Reporte semanal IA':'AI_REPORT','Sin publicación':'NOT_PUBLISHED','Sin autoridad':'NO_AUTHORITY'}
METRICS = ['HOT en corte fresco','Señales candidatas','Operaciones abiertas','Cerradas hoy','Aptas en catálogo',
           'Elegibles por estrategia','Cumplen filtros de mercado','HOT · prioridad de observación',
           'WOULD_CONFIRM','WOULD_WARN','WOULD_REJECT','INSUFFICIENT_EVIDENCE','Muestra (trades)']
COUNT_FIELDS = {'HOT','WARM','DISCOVERY','Muestra (trades)','Muestra','Hitos completos al corte',*METRICS}
QUERY_NAMES = {'identity','offset','q','family','market','currency','settlement','strategy','state','channel','limit',
               'caucion_view','view','section','price_basis','adjustment_basis'}


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def source_labels(source):
    """Only field names declared as static release metadata may leave the runner."""
    labels = set(METRICS)
    for file in (source / 'rc6_trader_dashboard').glob('*.py'):
        for node in ast.walk(ast.parse(file.read_text(encoding='utf8'))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or not node.args:
                continue
            values = [arg.value if isinstance(arg, ast.Constant) else None for arg in node.args]
            if node.func.id == 'fields' and isinstance(values[0], str):
                for field in values[0].split(';'):
                    parts = field.split('|')
                    if len(parts) >= 2:
                        labels.add(parts[1])
            if node.func.id == 'Field' and len(values) > 1 and isinstance(values[1], str):
                labels.add(values[1])
            if node.func.id == 'metric' and isinstance(values[0], str):
                labels.add(values[0])
    return sorted(labels)


# Values remain inside Chromium. Only enumerated symbols/statuses, existence flags,
# public aggregate counts and strict display timestamps cross this boundary.
DOM = r'''(el,c) => {
 const clean=x=>(x||'').replace(/\s+/g,' ').trim(), visible=x=>x&&x.getClientRects().length>0&&getComputedStyle(x).visibility!=='hidden';
 const words=s=>[...new Set([...c.codes.filter(v=>new RegExp('(?:^|[^A-Za-z0-9_])'+v.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'(?=$|[^A-Za-z0-9_])','i').test(s)),...Object.keys(c.phrases).filter(p=>s.toLowerCase().includes(p.toLowerCase())).map(p=>c.phrases[p])])];
 const clocks=s=>[...new Set(s.match(/\b\d{2}\/\d{2}(?:\/\d{4})? \d{2}:\d{2}:\d{2} ART\b/g)||[])].slice(0,3);
 const sample=(node,label)=>{const s=clean(node?.innerText);const result={v:!s?'EMPTY':node.querySelector('.unverified-value')||node.matches('.unverified-value')?'GAP':/^\s*(?:\[\]|\{\})\s*$/.test(s)?'EMPTY_COLLECTION':'PRESENT'};
   const codes=words(s); if(codes.length)result.codes=codes; const ts=clocks(s);if(ts.length)result.clocks=ts;
   if(c.counts.includes(label)&&/^(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?$/.test(s))result.count=s;
   return result;};
 const pair=(label,node)=>({field:c.labels.includes(clean(label))?clean(label):'OTHER_FIELD',...sample(node,clean(label))});
 const nodes=(selector,root=el)=>[...root.querySelectorAll(selector)].filter(visible);
 const facts=nodes('dl.facts > div').map(d=>pair(d.querySelector('dt')?.innerText,d.querySelector('dd')));
 const row=el.closest('tr'); const symbols=row?words(clean([...row.querySelectorAll('td:not([data-label="Detalle"])')].map(t=>t.innerText).join(' '))).filter(x=>c.symbols.includes(x)):[];
 if(el.tagName==='DIALOG')return {facts,symbols,modal:el.open&&el.matches(':modal'),clipped:el.getBoundingClientRect().right>innerWidth+1||el.getBoundingClientRect().left < -1};
 const rows=nodes('tr[data-row]');const nav=nodes('nav.pager > span').map(x=>{const s=clean(x.innerText);return /^(?:(?:[\d.]+)[–-])?[\d.]+ de [\d.]+$/.test(s)?s:words(s)});
 const strip=Object.fromEntries([...document.querySelectorAll('.strip-item')].map(x=>[clean(x.querySelector('b')?.innerText),clean(x.querySelector(':scope > span')?.innerText)]));
 const cards=nodes('.metric-card').map(x=>pair(x.querySelector('h2')?.innerText,x.querySelector('.metric-value')));
 const areas=nodes('.notice,.source-line,.empty,.preview-list>li,article.panel>p').map(x=>words(clean(x.innerText))).filter(x=>x.length);
 return {clock:clocks(strip['Hora del corte']||''),phase:words(strip['Sesión']||''),orders_zero:clean(document.querySelector('.order-status .badge')?.innerText)==='0',
  overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth),overwide_content:nodes('.metric-card,.panel,.notice').filter(x=>x.getBoundingClientRect().right>innerWidth+1).length,
  rows:rows.length,visible_dialogs:nodes('button[data-detail-dialog]').length,disclosures:nodes('details>summary').length,
  filter_controls:nodes('form.filters input,form.filters select').map(x=>c.query.includes(x.name)?x.name:'OTHER'),pager:nav,cards,areas,facts};
}'''


def safe_target(base, url, paths):
    port = urlsplit(base)
    target = urlsplit(urljoin(base + '/',url))
    return (target.scheme, target.netloc) == (port.scheme, port.netloc) and target.path in paths and set(parse_qs(target.query, keep_blank_values=True)) <= QUERY_NAMES


def inspect_dialog(page, button, cfg, index):
    item = {'ordinal':index,'attempted':True}
    try:
        identifier = button.get_attribute('aria-controls') or ''
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,120}',identifier):
            return dict(item, failure='INVALID_DIALOG_TARGET')
        milestone = re.fullmatch('validation-(M(?:1[01]|[0-9]))-dialog',identifier)
        if milestone:
            item['milestone'] = milestone.group(1)
        dialog = page.locator('dialog[id='+json.dumps(identifier)+']')
        button.evaluate("x=>x.scrollIntoView({block:'center',behavior:'instant'})")
        button.click(timeout=1800)
        item.update(dialog.evaluate(DOM,cfg))
        close=dialog.get_by_role('button',name='Cerrar detalle',exact=True)
        close.click(timeout=1500)
        item['closed']=not dialog.evaluate('x=>x.open')
        item['focus']=button.evaluate('x=>document.activeElement===x')
    except Exception as exc:
        item['failure']=type(exc).__name__ if type(exc).__name__ in {'TimeoutError','Error','AssertionError'} else 'DIALOG_CHECK_FAILED'
        try:
            page.keyboard.press('Escape')
        except Exception:
            pass
    return item


def visible_dialogs(page, cfg, targets=()):
    all_items=page.locator('#terminal-content button[data-detail-dialog]:visible')
    indexes=all_items.evaluate_all('''(els,targets)=>els.flatMap((e,i)=>{
        if(!targets.length)return [i];const tr=e.closest('tr'); if(!tr)return [];
        const names=[...tr.querySelectorAll('td[data-label]')].filter(t=>['Ticker','Identidad','Cierre','Posición'].includes(t.dataset.label)).map(t=>t.innerText.trim());
        return names.some(n=>targets.includes(n)) || targets.some(t=>e.innerText.trim().endsWith(' · '+t))?[i]:[]})''',list(targets))
    return {'visible':all_items.count(),'selected':len(indexes),'items':[inspect_dialog(page,all_items.nth(i),cfg,i+1) for i in indexes]}


def record_links(page, base, paths, visited, inventory):
    links=page.locator('#terminal-content a[href]:visible').evaluate_all('els=>els.map(x=>x.href)')
    types=Counter()
    for addr in links:
        target=urlsplit(addr)
        if safe_target(base,addr,paths):
            route=target.path
            keys=sorted(parse_qs(target.query))
            types[route+('?'+'&'.join(keys) if keys else '')]+=1
            if target.fragment or not keys or 'identity' in keys or 'offset' in keys:
                continue
            if addr not in visited:
                inventory.setdefault(addr,route)
        else:
            # Publish only known, static application routes. No external URL or arbitrary path.
            known={'/api/reports/action4','/api/reports/weekly/download','/api/trader/logs/download','/instrumentos/buscador','/scalping'}
            types['OUTSIDE_TUNNEL '+(target.path if target.path in known else 'OTHER')]+=1
    return dict(types)


def go(page, base, path, allowed):
    url=urljoin(base+'/',path)
    if not safe_target(base,url,allowed):
        raise ValueError('PATH_OUTSIDE_GET_ALLOWLIST')
    r=page.goto(url,wait_until='domcontentloaded',timeout=9000)
    if not r or r.status!=200 or not r.headers.get('x-porota-projection') or not page.locator('#terminal-content').is_visible():
        raise ValueError('GET_OR_PROJECTION_FAILED')


def historical_samples(page,base,release,cfg):
    """Date-directed lookup avoids iterating thousands of heterogeneous historical rows."""
    allowed=set(release.CANONICAL_PATHS)
    result={}
    for path,targets in TARGETS.items():
        go(page,base,path,allowed)
        samples=[]
        result[path]=samples
        panel=page.locator('#terminal-content')
        first=panel.evaluate(DOM,cfg)
        if not first['pager'] or not isinstance(first['pager'][0],str):
            samples.append({'reason':'PAGINATION_TOTAL_UNPUBLISHED','page':first['pager']});continue
        total=int(first['pager'][0].split(' de ')[-1].replace('.',''));last=max(0,(total-1)//10)
        seen={}; dated=[]
        def read(pno,chosen=False):
            if pno not in seen:
                if pno or seen:
                    go(page,base,path+'?'+urlencode({'offset':10*pno}),allowed)
                clocks=page.locator('#terminal-content tr[data-row] td[data-label="Decisión"]').all_inner_texts() if path.endswith('decisiones') else []
                parsed=[]
                for stamp_text in clocks:
                    match=re.search(r'(\d\d)/(\d\d)(?:/(\d{4}))? (\d\d):(\d\d):(\d\d) ART',stamp_text)
                    if match:
                        day,month,year,h,m,s=match.groups();parsed.append((int(year or 2026),int(month),int(day),int(h),int(m),int(s)))
                seen[pno]=parsed
            elif chosen:
                go(page,base,path+'?'+urlencode({'offset':10*pno}),allowed)
            if chosen:
                matches=visible_dialogs(page,cfg,targets)
                samples.append({'offset':pno*10,'ledger_total':total,'matches':matches,'clock':panel.evaluate(DOM,cfg)['clock']})
            return seen[pno]
        if path.endswith('decisiones') and total:
            # Records are ordered by descending ID. Verify displayed clocks before using their order.
            low,high=0,last; target=(2026,12,2,12,22,59);boundary=None
            while low<=high and len(seen)<18:
                mid=(low+high)//2; times=read(mid)
                if not times or times!=sorted(times,reverse=True):
                    samples.append({'reason':'DECISION_CLOCKS_UNAVAILABLE_OR_NONMONOTONE','offset':mid*10});break
                if min(times)>target: low=mid+1
                elif max(times)<target: high=mid-1
                else: boundary=mid;break
            if boundary is None: boundary=min(last,max(0,low))
            for idx in range(max(0,boundary-1),min(last,boundary+4)+1): read(idx,True)
            samples.append({'reason':'DATE_DIRECTED_SAMPLE','target_art':'2026-12-02 12:22:59','pages_located':len(seen),'last_offset':last*10})
        elif path.endswith(('cierres','posiciones')):
            for symbol in targets:
                go(page,base,path+'?'+urlencode({'q':symbol}),allowed)
                samples.append({'q':symbol,'clock':panel.evaluate(DOM,cfg)['clock'],'matches':visible_dialogs(page,cfg,[symbol])})
        else:
            # Discovery and opportunities use the selected SHADOW generation, not the historical ledger.
            # All rows in a small current cut are checked; the explicit page budget bounds host reads.
            for idx in range(min(last,6)+1): read(idx,True)
            if last>6: samples.append({'reason':'ADDITIONAL_GENERATION_PAGES_OUTSIDE_SAMPLE','last_offset':last*10,'next_offset':70})
    return result



def fuentes_click(page,base,release):
    allowed=set(release.CANONICAL_PATHS)
    go(page,base,'/en-vivo/workers',allowed)
    before=page.locator('#terminal-content').get_attribute('data-view')
    ids=page.locator('#terminal-content nav.pager a[aria-controls]').evaluate_all('els=>els.map(e=>e.getAttribute("aria-controls"))')
    tables=page.locator('#terminal-content table[id]').evaluate_all('els=>els.map(e=>e.id)')
    # Both tables use the release's stable main-table ID. Do not export opaque IDs.
    stable=lambda values:[v if v in {'main-table','en-vivo-workers','en-vivo-fuentes'} else 'OTHER_TABLE' for v in values]
    expected=set(release.CANONICAL_PATHS);expected_view='en-vivo/fuentes'
    link=page.locator('.subnav').get_by_role('link',name='Fuentes',exact=True)
    proof={'origin_view':before=='en-vivo/workers','origin_table_ids':stable(tables),'origin_pager_controls':stable(ids),'role_link_count':link.count()}
    if link.count()!=1 or not link.is_visible():return {**proof,'reason':'FUENTES_LINK_MISSING_OR_HIDDEN'}
    dest=urljoin(page.url,link.get_attribute('href') or '')
    if not safe_target(base,dest,expected) or urlsplit(dest).path!='/en-vivo/fuentes':return {**proof,'reason':'FUENTES_WRONG_HREF'}
    proof['visible']=True;proof['stage']='POINTER_CLICK';start=time.monotonic();reads=[]
    def response_event(response):
        if response.request.is_navigation_request() and urlsplit(response.url).path=='/en-vivo/fuentes':
            reads.append({'get':response.request.method=='GET','http':response.status,'elapsed_ms':round((time.monotonic()-start)*1000),'projection':response.headers.get('x-porota-projection')==release.PROJECTION_SCHEMA})
    page.on('response',response_event)
    try:
        link.evaluate("x=>x.scrollIntoView({block:'center',behavior:'instant'})")
        link.click(timeout=6500,no_wait_after=True);proof['pointer_click_ms']=round((time.monotonic()-start)*1000)
        proof['stage']='DOCUMENT_NAVIGATION'
        page.wait_for_url(dest,wait_until='domcontentloaded',timeout=9000);proof['navigation_ms']=round((time.monotonic()-start)*1000)
        proof['stage']='CONTENT_VIEW';proof['expected_view']=page.locator('#terminal-content').get_attribute('data-view')==expected_view
        ids=page.locator('#terminal-content nav.pager a[aria-controls]').evaluate_all('els=>els.map(e=>e.getAttribute("aria-controls"))')
        proof['destination_pager_controls']=stable(ids);proof['status']='CHECKED' if proof['expected_view'] and any(r['http']==200 and r['get'] and r['projection'] for r in reads) else 'INCOMPLETE'
    except Exception as exc:
        proof['reason']='TIMEOUT' if type(exc).__name__=='TimeoutError' else 'BROWSER_ERROR'
    finally:
        page.remove_listener('response',response_event);proof['requests']=reads;proof['elapsed_ms']=round((time.monotonic()-start)*1000)
    return proof


def landscape(page,base,release,cfg):
    paths=['/en-vivo','/en-vivo/decisiones','/en-vivo/cierres','/en-vivo/capacidad','/analitica/anual','/sistema/evidencia']
    allowed=set(release.CANONICAL_PATHS);size={'width':1536,'height':960};page.set_viewport_size(size)
    output={'viewport_css_px':size,'paths_expected':paths,'routes':[]}
    for path in paths:
        row={'path':path,'start':stamp()};output['routes'].append(row)
        try:
            go(page,base,path,allowed);scope=page.locator('#terminal-content');row['verified_view']=scope.get_attribute('data-view')=='/'.join(release.CANONICAL_PATHS[path]);row['semantic']=scope.evaluate(DOM,cfg)
            row['layout']=scope.evaluate("""el=>{const vis=x=>x.getClientRects().length&&getComputedStyle(x).visibility==='visible'; const all=[...el.querySelectorAll('h1,h2,h3,td,th,.metric-value,.notice,button')].filter(vis); const size=all.map(x=>parseFloat(getComputedStyle(x).fontSize)).filter(Number.isFinite);return {width:innerWidth,height:innerHeight,visible_text_elements:all.length,min_font_px:size.length?Math.min(...size):null,document_overflow_px:Math.max(0,document.documentElement.scrollWidth-innerWidth),table_overflow: [...el.querySelectorAll('table')].filter(vis).map(t=>Math.max(0,Math.round(t.getBoundingClientRect().right-innerWidth))), clipped_text_elements:all.filter(x=>x.scrollWidth>x.clientWidth+1 && ['hidden','clip'].includes(getComputedStyle(x).overflowX)).length};}""")
            btn=scope.locator('button[data-detail-dialog]:visible');row['detail_controls']=btn.count()
            if btn.count():row['dialog']=inspect_dialog(page,btn.first,cfg,1)
        except Exception as exc:
            row['reason']='TIMEOUT' if type(exc).__name__=='TimeoutError' else 'LANDSCAPE_MEASUREMENT_FAILED'
    page.set_viewport_size({'width':800,'height':1100});return output


def certified_annual_sample(path):
    if not path or not path.is_file():return None,'SERIES_RECEIPT_UNAVAILABLE'
    if path.stat().st_size>2*1024*1024:return None,'SERIES_RECEIPT_OVERSIZE'
    try:
        receipt=json.loads(path.read_text(encoding='utf8'))
        if (any(receipt.get(k)!=v for k,v in PINS.items()) or receipt.get('shadow_isolated') is not True
                or receipt.get('orders_guard')!='BLOCKED' or type(receipt.get('real_orders_sent')) is not int
                or receipt['real_orders_sent']!=0):return None,'SERIES_RECEIPT_PIN_OR_PAPER_MISMATCH'
        sample=receipt['evidence']['history']['probe']['public_series']
        if not isinstance(sample,dict):return None,'CANONICAL_SOURCE_DID_NOT_CERTIFY_SERIES'
        ident=sample.get('identity');values=[sample.get('price_basis'),sample.get('adjustment_basis')]
        valid=lambda x:isinstance(x,str) and bool(re.fullmatch(r'[A-Za-z0-9 ][A-Za-z0-9_ /.+-]{0,75}',x))
        if not (isinstance(ident,list) and len(ident)==5 and all(valid(x) for x in [*ident,*values]) and ident[0] in {'GGAL','SUPV','CEPU','BMA','PAMP','YPFD'}):return None,'CANONICAL_SERIES_INCOMPLETE_OR_OUTSIDE_PUBLIC_SAMPLE'
        return {'identity':json.dumps(ident,separators=(',',':')),'price_basis':values[0],'adjustment_basis':values[1]},None
    except (OSError,KeyError,TypeError,ValueError):return None,'CANONICAL_SERIES_RECEIPT_UNREADABLE'


def identity_and_annual(page,base,release,cfg,causal_receipt=None):
    allowed=set(release.CANONICAL_PATHS)
    go(page,base,'/instrumentos',allowed)
    buttons=page.locator('#terminal-content tr[data-row] button[data-detail-dialog]')
    result={'catalog_rows_available':buttons.count(),'catalog_rows_tried':0,'tabs':[]}
    identity=None
    for btn in buttons.all():
        btn.evaluate("x=>x.scrollIntoView({behavior:'instant',block:'center'})")
        btn.click(timeout=1700);result['catalog_rows_tried']+=1
        link=page.locator('dialog[open] a[href^="/instrumentos/ficha?identity="]').first
        if link.count():
            with page.expect_navigation(wait_until='domcontentloaded',timeout=8000) as event: link.click(timeout=1500)
            value=parse_qs(urlsplit(page.url).query).get('identity',[''])[0]
            try: key=json.loads(value)
            except ValueError: key=None
            if event.value and event.value.ok and isinstance(key,list) and len(key)==5 and all(isinstance(x,str) and x for x in key):
                identity=key
            break
        page.keyboard.press('Escape')
    if not identity:
        result['reason']='NO_FIVE_PART_IDENTITY_VIA_CATALOG'
    else:
        for tab in ['ficha','contrato','mercado','evidencia']:
            link=page.locator('.subnav a[href^="/instrumentos/'+tab+'"]'); check={'tab':tab}
            try:
                with page.expect_navigation(wait_until='domcontentloaded',timeout=8000) as event: link.click(timeout=1500)
                query=parse_qs(urlsplit(page.url).query)
                check['same_identity']=json.loads(query.get('identity',['null'])[0])==identity
                check['http']=event.value.status if event.value else None
                check['view']=page.locator('#terminal-content').get_attribute('data-view')=='instrumentos/'+tab
                check['semantic']=page.locator('#terminal-content').evaluate(DOM,cfg)
                check['dialogs']=visible_dialogs(page,cfg)
            except Exception: check['reason']='IDENTITY_TAB_NAVIGATION_FAILED'
            result['tabs'].append(check)
    go(page,base,'/analitica/anual',allowed)
    links=page.locator('#terminal-content a[href^="/analitica/anual?identity="]:visible')
    annual={'series_links':links.count()}
    if links.count():
        with page.expect_navigation(wait_until='domcontentloaded',timeout=8000) as event: links.first.click(timeout=2000)
        annual.update(via='VISIBLE_SELECTOR_LINK',http=event.value.status if event.value else None, semantic=page.locator('#terminal-content').evaluate(DOM,cfg))
    else:
        annual['selector_reason']='NO_SELECTABLE_SERIES_IN_VISIBLE_SELECTOR'
        series,cause=certified_annual_sample(causal_receipt)
        if series:
            go(page,base,'/analitica/anual?'+urlencode(series),allowed)
            annual.update(via='AUTHORITATIVE_SERIES_LINK',http=200,semantic=page.locator('#terminal-content').evaluate(DOM,cfg))
        else:annual['reason']=cause
    if annual.get('via'):
        annual['report_projected']=page.locator('#terminal-content .notice').evaluate_all(r"els=>els.some(n=>/^Moneda .+ · .+ \/ .+ · Última rueda \d{4}-\d{2}-\d{2}$/.test(n.innerText.trim()))")
    return {'instrument':result,'annual':annual}


def audit(opts):
    source=opts.source_root.resolve();sys.path.insert(0,str(source))
    from scripts import rc6_dashboard_playwright_postdeploy as release
    from playwright.sync_api import sync_playwright
    from rc6_trader_dashboard.components import PAGE_REASONS
    if not Path(release.__file__).resolve().is_relative_to(source): raise ValueError('RELEASE_MODULE_PATH_MISMATCH')
    runtime=release.decode_receipt(opts.runtime_receipt.read_bytes())
    if any(runtime.get(k)!=v for k,v in PINS.items()) or runtime.get('shadow_isolated') is not True: raise ValueError('RELEASE_236_OR_SHADOW_ISOLATION_MISMATCH')
    expected=release.coordinates(runtime);release.validate_runtime_receipt(runtime,expected,0)
    allowed=set(release.CANONICAL_PATHS) | {'/health','/validacion','/favicon.ico'}
    cfg={'codes':CODES,'labels':source_labels(source),'phrases':{**PHRASES,**{v:k for k,v in PAGE_REASONS.items() if isinstance(v,str) and re.fullmatch('[A-Z0-9_]+',k)}},'counts':sorted(COUNT_FIELDS),
         'symbols':sorted(set(x for items in TARGETS.values() for x in items)), 'query':sorted(QUERY_NAMES)}
    result={'schema':'rc6.tablet.semantic.20261202.v1','started_utc':stamp(),'identity':PINS,
            'viewport_css_px':{'width':800,'height':1100},'routes_expected':list(release.CANONICAL_PATHS),
            'release_receipt':{'operating_mode':runtime['operating_mode'],'execution_mode':runtime['execution_mode'],
                               'orders_guard':runtime['health']['orders_guard'],'real_orders_sent':runtime['real_orders_sent'],
                               'shadow_isolated':runtime['shadow_isolated']},'routes':[],'tunnels':[],'failures':[]}
    def persist():
        part=opts.receipt.with_suffix('.tmp');part.write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf8');part.replace(opts.receipt)
    def reason(exc):
        if isinstance(exc,ValueError) and re.fullmatch(r'[A-Z0-9_]{1,100}',str(exc)):return str(exc)
        return 'BROWSER_'+(type(exc).__name__.upper() if type(exc).__name__ in {'TimeoutError','Error','AssertionError'} else 'ERROR')
    persist()
    with sync_playwright() as p, p.chromium.launch(channel=opts.channel) as browser:
        for stage in ['tablet','sample']:
            tunnel={'scope':stage,'verified_start_and_finish':False};result['tunnels'].append(tunnel)
            try:
                with release.dashboard_tunnel(expected,os.environ) as base:
                    ctx=browser.new_context(viewport=result['viewport_css_px'], has_touch=True, service_workers='block');tunnel['started_utc']=stamp();deadline=time.monotonic()+release.PROXY_SECONDS-32
                    block=Counter()
                    def allow(route):
                        if route.request.method=='GET' and safe_target(base,route.request.url,allowed):route.continue_()
                        else: block['non_get' if route.request.method!='GET' else 'outside_scope']+=1;route.abort()
                    ctx.route('**/*',allow); page=ctx.new_page(); page.set_default_timeout(2200)
                    errors=[];page.on('pageerror',lambda _err:errors.append(True))
                    try:
                        health=page.goto(base+'/health',timeout=8000)
                        if not health or not health.ok or health.json().get('status')!='ok':raise ValueError('DASHBOARD_HEALTH_FAILED')
                        go(page,base,'/',allowed)
                        if stage=='tablet':
                            later_links={};seen_urls=set()
                            for path,view in release.CANONICAL_PATHS.items():
                                row={'path':path,'started_utc':stamp()};result['routes'].append(row)
                                if time.monotonic()>=deadline:
                                    row['reason']='RELEASE_TUNNEL_TIME_BUDGET';continue
                                try:
                                    if path in release.PRIMARY_ROUTES:
                                        page.locator('#terminal-menu').click(timeout=1800)
                                        row['drawer_open']=page.locator('#terminal-menu').get_attribute('aria-expanded')=='true'
                                    nav={};release.audit_route(page,base,path,view,nav)
                                    row.update({k:nav[k] for k in ('verified','http_status','menu_click_verified','navigation') if k in nav})
                                    if not nav.get('verified'):raise ValueError('CANONICAL_ROUTE_OR_PAPER_HEADER_FAILED')
                                    seen_urls.add(page.url); scope=page.locator('#terminal-content');row['view']=scope.evaluate(DOM,cfg)
                                    row['links']=record_links(page,base,allowed,seen_urls,later_links)
                                    if path in FOCUS or path.startswith('/trading'):
                                        row['detail_semantics']=visible_dialogs(page,cfg)
                                    if not row['view']['orders_zero']:
                                        raise ValueError('VISIBLE_ORDERS_ZERO_UNVERIFIED')
                                except Exception as exc: row['reason']=reason(exc)
                                persist()
                            result['content_links']=[]
                            for url,path in later_links.items():
                                qs=sorted(parse_qs(urlsplit(url).query));proof={'path':path,'query_keys':qs};result['content_links'].append(proof)
                                if url in seen_urls: proof['state']='ALREADY_OPENED';continue
                                if time.monotonic()>=deadline:proof['state']='TUNNEL_TIME_BUDGET';continue
                                try:
                                    go(page,base,url,allowed);proof['state']='VERIFIED_GET';proof['expected_view']=page.locator('#terminal-content').get_attribute('data-view')=='/'.join(release.CANONICAL_PATHS[path]);seen_urls.add(url)
                                except Exception as exc: proof['reason']=reason(exc)
                        else:
                            try: result['fuentes_click']=fuentes_click(page,base,release)
                            except Exception as exc: result['failures'].append({'stage':'fuentes_click','reason':reason(exc)})
                            try:result['sample']=historical_samples(page,base,release,cfg)
                            except Exception as exc:result['failures'].append({'stage':'historical_samples','reason':reason(exc)})
                            if time.monotonic()<deadline:
                                try:result['identity_and_annual']=identity_and_annual(page,base,release,cfg,opts.causal_receipt)
                                except Exception as exc:result['failures'].append({'stage':'identity_and_annual','reason':reason(exc)})
                            else:result['failures'].append({'stage':'identity_and_annual','reason':'TUNNEL_TIME_BUDGET'})
                            if time.monotonic()<deadline:
                                try:result['landscape']=landscape(page,base,release,cfg)
                                except Exception as exc:result['failures'].append({'stage':'landscape','reason':reason(exc)})
                            else:result['failures'].append({'stage':'landscape','reason':'TUNNEL_TIME_BUDGET'})
                    finally:
                        tunnel['blocked_requests']=dict(block);tunnel['page_error_count']=len(errors);ctx.close();persist()
                tunnel['verified_start_and_finish']=True
            except Exception as exc: result['failures'].append({'stage':stage,'reason':reason(exc)})
            tunnel['ended_utc']=stamp();persist()
    rows=result['routes']; result['finished_utc']=stamp(); result['route_coverage']={'expected':len(release.CANONICAL_PATHS),
        'rendered':sum(r.get('verified') is True for r in rows),'menu_clicked':sum(r.get('menu_click_verified') is True for r in rows),
        'visible_orders_zero':sum(r.get('view',{}).get('orders_zero') is True for r in rows),
        'horizontal_overflow_routes':sum(r.get('view',{}).get('overflow',0)>0 for r in rows),
        'semantic_dialogs_selected':sum(r.get('detail_semantics',{}).get('selected',0) for r in rows),
        'semantic_dialogs_opened':sum(d.get('modal') is True for r in rows for d in r.get('detail_semantics',{}).get('items',[])),
        'semantic_dialogs_focus_restored':sum(d.get('focus') is True for r in rows for d in r.get('detail_semantics',{}).get('items',[]))}
    persist();return 0 if result['route_coverage']['rendered']==len(release.CANONICAL_PATHS) and all(t['verified_start_and_finish'] for t in result['tunnels']) else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--source-root',type=Path,required=True)
    parser.add_argument('--runtime-receipt',type=Path,required=True);parser.add_argument('--receipt',type=Path,required=True)
    parser.add_argument('--causal-receipt',type=Path);parser.add_argument('--channel',default='chrome');args=parser.parse_args()
    try:sys.exit(audit(args))
    except Exception:
        print('TABLET_DIAGNOSTIC_COULD_NOT_START',file=sys.stderr);sys.exit(1)
