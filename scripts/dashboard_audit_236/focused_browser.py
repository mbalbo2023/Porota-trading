#!/usr/bin/env python3
"""Open stored annual series by their exact identity and exercise an explicit negative control."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import browser_audit_extra as base_audit

SAMPLE={'GGAL','SUPV','CEPU','BMA','PAMP','YPFD'}
COORDS=('symbol','instrument_type','market','currency','settlement','price_basis','adjustment_basis')
GEOMETRY=r'''a=>{const b=a.getBoundingClientRect(),x=b.left+b.width/2,y=b.top+b.height/2;const hit=document.elementFromPoint(x,y);return {displayed:!!a.getClientRects().length,width:Math.round(b.width),height:Math.round(b.height),center_inside_view:x>=0&&x<innerWidth&&y>=0&&y<innerHeight,center_pointer_reaches_link:!!hit&&(a===hit||a.contains(hit)),center_cover:!hit?'OUTSIDE':a.contains(hit)?'LINK':hit.closest('#terminal-header')?'HEADER':hit.closest('.subnav')?'OTHER_SUBMENU_ELEMENT':hit.closest('dialog')?'DIALOG':hit.closest('#terminal-content')?'CONTENT':'OTHER'};}'''
REPORT=r'''(el,a)=>{const vis=x=>!!(x&&x.getClientRects().length&&getComputedStyle(x).visibility!=='hidden');const norm=x=>(x?.innerText||'').replace(/\s+/g,' ').trim();const find=(sel,root=el)=>[...root.querySelectorAll(sel)].filter(vis);const notices=find('.notice').map(norm);const warnings=find('.paper-warning,.notice').map(norm);const heading=find('h2');const keys={'Máxima caída del año':'MAX_DRAWDOWN','Volatilidad realizada anualizada':'VOLATILITY','RSI (14)':'RSI','Momentum 20 / 60 / 120 / 252 ruedas':'MOMENTUM','MACD (12,26)':'MACD','Lectura de tendencia':'TREND','Sugerencia compra/venta':'SUGGESTION','ATR (14)':'ATR','Media móvil 20 ruedas':'SMA20','Media móvil 50 ruedas':'SMA50','Media móvil 200 ruedas':'SMA200','Máximo / mínimo 252 barras':'EXTREMA','Último cierre':'LAST_CLOSE'};
 const cards=find('.analysis-grid article.paper-card').map(card=>{const h=norm(card.querySelector('h2'));const value=norm(card.querySelector('.analysis-value'));return {metric:keys[h]||(/^Performance \d{4}$|^Variación de precio \d{4}/.test(h)?'ANNUAL_PERFORMANCE':'OTHER'),value:!value?'EMPTY':/^[—–/\s-]+$/.test(value)?'NO_DATA':/\d/.test(value)?'HAS_NUMBER':'TEXT'};});
 const coverage=heading.find(x=>norm(x)==='Cobertura y procedencia');const source=norm(coverage?.parentElement);const count=(regex,text)=>{const m=regex.exec(text);return m?Number(m[1]):null};const match=notices.find(t=>t.startsWith('Moneda '+a.identity[3]+' · '+a.price_basis+' / '+a.adjustment_basis+' · Última rueda '));const date=match&&/\b(\d{4}-\d{2}-\d{2})$/.exec(match);
 const allowed=['ANNUAL_SOURCE_UNAVAILABLE','ANNUAL_NO_CANONICAL_BARS','ANNUAL_READ_BUDGET_OR_SCHEMA','ANNUAL_PUBLICATION_CLOCK_UNVERIFIED','ANNUAL_FULL_IDENTITY_AND_BASES_REQUIRED','ANNUAL_NO_SELECTABLE_CANONICAL_SERIES','HISTORY_READ_ERROR'];return {view:el.dataset.view==='analitica/anual',page_heading:heading.some(x=>norm(x)==='Análisis anual por instrumento'),series_heading:heading.some(x=>norm(x)===a.identity[0]+' — '+a.identity[1]),currency_and_bases_match:!!match,last_session:date?date[1]:null,metric_cards:cards,coverage_section:!!coverage,year_bars:count(/Barras del año:\s*(\d+)/,source),full_ohlc:count(/OHLC completo:\s*(\d+)/,source),plots:find('svg,canvas,img[alt*="gráfico" i]').length,tables:find('table').length,visible_row_count:find('tbody tr').length,known_errors:allowed.filter(x=>warnings.some(t=>t.includes(x))),no_year_bars:warnings.some(x=>x.includes('No hay barras del año calendario')),no_valid_closes:warnings.some(x=>x.includes('Sin cierres válidos')),paper_mode:document.querySelector('#porota-paper-mode')?.getAttribute('aria-label')==='MODO SIMULACIÓN PRODUCTIVA',visible_orders_zero:norm(document.querySelector('.order-status .badge'))==='0'};}'''


def failure(exc):
    if isinstance(exc,ValueError) and re.fullmatch('[A-Z_0-9]{1,90}',str(exc)):return str(exc)
    return 'TIMEOUT' if type(exc).__name__=='TimeoutError' else 'BROWSER_OR_RECEIPT_ERROR'


def series(data_path):
    found = []
    proof = {'requested_symbols': [], 'valid_keys': 0, 'negative_controls': 0}
    if not data_path.is_file() or data_path.stat().st_size > 2 * 1024 * 1024:
        return found, dict(proof, reason='FOCUS_DATA_UNAVAILABLE')
    record = json.loads(data_path.read_text())
    if not (all(record.get(k) == v for k, v in base_audit.PINS.items())
            and record.get('orders_guard') == 'BLOCKED' and record.get('shadow_isolated') is True
            and type(record.get('real_orders_sent')) is int and record['real_orders_sent'] == 0):
        return found, dict(proof, reason='FOCUS_DATA_PIN_OR_PAPER_MISMATCH')
    bucket = record.get('evidence', {}).get('history', {}).get('probe', {})
    proof['requested_symbols'] = [v for v in bucket.get('requested_symbols', []) if v in SAMPLE]
    proof['full_index_outcome'] = bucket.get('full_index_outcome')
    if bucket.get('symbol_index_verified') is not True:
        return found, dict(proof, reason='HISTORY_INDEX_OR_QUERY_UNAVAILABLE')
    inputs = [(v, False) for v in bucket.get('public_series_rows', [])]
    inputs.append((bucket.get('negative_example'), True))
    for row, negative in inputs:
        if not isinstance(row, dict):
            continue
        values = [row.get(k) for k in COORDS]
        if not (all(isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 .:/_+()%=-]{0,95}', v)
                    for v in values) and row.get('identity') == values[:5]
                and re.fullmatch(r'[A-Z][A-Z0-9./-]{0,23}', values[0])):
            continue
        incomplete = any(v.strip().upper().startswith('UNKNOWN')
                         or v.strip().upper() in {'N/A','N/D','NONE','NULL','UNVERIFIED','NO_VERIFICADO','UNSPECIFIED'}
                         for v in values)
        if incomplete != negative:
            continue
        found.append({'identity': values[:5], 'price_basis': values[5], 'adjustment_basis': values[6],
                      'negative_control': negative})
        proof['negative_controls' if negative else 'valid_keys'] += 1
    return found, proof


def validation_click(page,origin,release,cfg):
    allowed=set(release.CANONICAL_PATHS);source='/sistema/configuracion';dest='/sistema/validacion'
    base_audit.go(page,origin,source,allowed);link=page.locator('.subnav').get_by_role('link',name='Validación',exact=True)
    result={'origin_view':page.locator('#terminal-content').get_attribute('data-view')=='sistema/configuracion','role_link_count':link.count(),'attempts':[]}
    if link.count()!=1 or not link.is_visible():return dict(result,reason='LINK_MISSING_OR_HIDDEN')
    url=urljoin(page.url,link.get_attribute('href') or '')
    if not base_audit.safe_target(origin,url,allowed) or urlsplit(url).path!=dest:return dict(result,reason='WRONG_OR_UNSAFE_HREF')
    for method in ('POINTER','KEYBOARD_ENTER'):
        if method=='KEYBOARD_ENTER':base_audit.go(page,origin,source,allowed)
        step={'method':method,'stage':'PRE_CLICK','responses':[]};result['attempts'].append(step);start=time.monotonic()
        def elapsed():return round((time.monotonic()-start)*1000)
        def reply(r):
            if urlsplit(r.url).path==dest and r.request.is_navigation_request():
                step['responses'].append({'get':r.request.method=='GET','http':r.status,'projection':r.headers.get('x-porota-projection')==release.PROJECTION_SCHEMA,'ms':elapsed()})
        page.on('response',reply)
        try:
            page.evaluate('window.scrollTo(0,0)');step['geometry_before']=link.evaluate(GEOMETRY)
            link.evaluate("a=>a.scrollIntoView({behavior:'instant',block:'center',inline:'nearest'})");step['geometry_ready']=link.evaluate(GEOMETRY)
            step['stage']='ACTIVATE_LINK'
            if method=='POINTER':link.click(timeout=5500,no_wait_after=True)
            else:link.focus();link.press('Enter',timeout=4500,no_wait_after=True)
            step['activation_ms']=elapsed();step['stage']='WAIT_FOR_NAVIGATION';page.wait_for_url(url,wait_until='domcontentloaded',timeout=10000)
            step['navigation_ms']=elapsed();step['stage']='VERIFY_VIEW';content=page.locator('#terminal-content')
            step['view_correct']=content.get_attribute('data-view')=='sistema/validacion';step['active_submenu']=page.locator('.subnav a[aria-current="page"]').get_attribute('href')==link.get_attribute('href');step['body']=content.evaluate(base_audit.DOM,cfg)
            step['verified']=step['view_correct'] and step['active_submenu'] and step['body']['orders_zero'] and any(r['get'] and r['http']==200 and r['projection'] for r in step['responses'])
        except Exception as exc:step['reason']=failure(exc)
        finally:step['elapsed_ms']=elapsed();page.remove_listener('response',reply)
        if step.get('verified'):
            result['verified_via']=method;break
    if 'verified_via' not in result:
        base_audit.go(page,origin,dest,allowed);result['modal_access']='DIRECT_FALLBACK'
    else:result['modal_access']=result['verified_via']
    result['milestones']={}
    for m in ('M0','M1'):
        panel=page.locator('#terminal-content section[aria-label="Hitos de validación"] article.panel').filter(has=page.get_by_role('heading',name=re.compile('^'+m+r' · ')))
        btn=panel.locator('button[data-detail-dialog="validation-'+m+'-dialog"]');result['milestones'][m]={'panels':panel.count(),'controls':btn.count()}
        if btn.count()==1: result['milestones'][m]['detail']=base_audit.inspect_dialog(page,btn,cfg,1)
    return result


def annual(page,origin,release,cfg,source):
    allowed=set(release.CANONICAL_PATHS);path='/analitica/anual';base_audit.go(page,origin,path,allowed);content=page.locator('#terminal-content')
    links=content.locator('a[href^="/analitica/anual?identity="]:visible'); series_list,proof=series(source)
    result={'selector':{'visible_series_links':links.count(),'evidence':content.evaluate(base_audit.DOM,cfg)},'sql_basis':proof,'public_series':[]}
    if links.count():
        with page.expect_navigation(wait_until='domcontentloaded',timeout=8000) as nav:links.first.click(timeout=1800)
        result['selector']['clicked']=bool(nav.value and nav.value.ok and urlsplit(page.url).path==path)
    for row in series_list:
        symbol=row['identity'][0];item={'symbol':symbol if symbol in SAMPLE else 'OTHER_SQL_PUBLIC_SERIES','via':'STORED_INCOMPLETE_KEY' if row['negative_control'] else 'STORED_QUALIFIED_KEY','start':base_audit.stamp()};result['public_series'].append(item)
        try:
            params={'identity':json.dumps(row['identity'],separators=(',',':')),'price_basis':row['price_basis'],'adjustment_basis':row['adjustment_basis']};url=origin+path+'?'+urlencode(params)
            if not base_audit.safe_target(origin,url,allowed):raise ValueError('UNSAFE_ANNUAL_GET')
            start=time.monotonic();response=page.goto(url,wait_until='domcontentloaded',timeout=11000);item['elapsed_ms']=round((time.monotonic()-start)*1000)
            item['http']=response.status if response else None;item['projection']=bool(response and response.headers.get('x-porota-projection')==release.PROJECTION_SCHEMA)
            item['same_query']=parse_qs(urlsplit(page.url).query)=={k:[v] for k,v in params.items()};item['report']=content.evaluate(REPORT,row)
            rep=item['report'];item['content_state']=('REPORT_RENDERED' if rep['series_heading'] and rep['coverage_section'] and rep['metric_cards'] and rep['currency_and_bases_match'] and rep['paper_mode'] and rep['visible_orders_zero'] else 'EXPLICIT_ERROR' if rep['known_errors'] or rep['no_year_bars'] or rep['no_valid_closes'] else 'HEADING_OR_PARTIAL_CONTENT')
        except Exception as exc:item['reason']=failure(exc)
    return result


def run(opts):
    source=opts.source_root.resolve();sys.path.insert(0,str(source))
    from scripts import rc6_dashboard_playwright_postdeploy as release
    from rc6_trader_dashboard.components import PAGE_REASONS
    from playwright.sync_api import sync_playwright
    result={'schema':'rc6.focused.tablet.20261202.v1','started_utc':base_audit.stamp(),'identity':base_audit.PINS,'viewport_css_px':{'width':800,'height':1100},'tunnel_verified':False,'failures':[]}
    def save():
        tmp=opts.receipt.with_suffix('.tmp');tmp.write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf8');tmp.replace(opts.receipt)
    save()
    try:
        if not Path(release.__file__).resolve().is_relative_to(source):raise ValueError('RELEASE_MODULE_PATH_MISMATCH')
        runtime=release.decode_receipt(opts.runtime_receipt.read_bytes());expected=release.coordinates(runtime);release.validate_runtime_receipt(runtime,expected,0)
        if any(runtime.get(k)!=v for k,v in base_audit.PINS.items()) or runtime.get('shadow_isolated') is not True:raise ValueError('INSTALLED_RELEASE_OR_SHADOW_MISMATCH')
        allowed=set(release.CANONICAL_PATHS)|{'/health','/favicon.ico'}
        cfg={'codes':base_audit.CODES,'labels':base_audit.source_labels(source),'phrases':{**base_audit.PHRASES,**{v:k for k,v in PAGE_REASONS.items() if isinstance(v,str) and re.fullmatch('[A-Z0-9_]+',k)}},'counts':sorted(base_audit.COUNT_FIELDS),'symbols':sorted(SAMPLE),'query':sorted(base_audit.QUERY_NAMES)}
        with release.dashboard_tunnel(expected,os.environ) as origin, sync_playwright() as playwright, playwright.chromium.launch(channel='chrome') as browser:
            context=browser.new_context(viewport=result['viewport_css_px'],has_touch=True,service_workers='block');blocks=Counter()
            def allow(route):
                if route.request.method=='GET' and base_audit.safe_target(origin,route.request.url,allowed):route.continue_()
                else:blocks['non_get' if route.request.method!='GET' else 'outside_scope']+=1;route.abort()
            context.route('**/*',allow);page=context.new_page();page.set_default_timeout(2600);errors=[];page.on('pageerror',lambda _exc:errors.append(True))
            for name,fn in [('annual',lambda:annual(page,origin,release,cfg,opts.focus_data))]:
                try:result[name]=fn()
                except Exception as exc:result['failures'].append({'stage':name,'reason':failure(exc)})
                save()
            result['blocked_requests']=dict(blocks);result['javascript_errors']=len(errors);context.close()
        result['tunnel_verified']=True
    except Exception as exc:result['failures'].append({'stage':'release_or_tunnel','reason':failure(exc)})
    result['finished_utc']=base_audit.stamp();save();return int(not result['tunnel_verified'] or bool(result['failures']))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('source-root','runtime-receipt','focus-data','receipt'):parser.add_argument('--'+key,required=True,type=Path)
    raise SystemExit(run(parser.parse_args()))
