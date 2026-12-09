"""Walk the installed tablet dashboard and inspect its visible copy and dialogs."""
import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo
import re
import sys
import time

from playwright.sync_api import Error, sync_playwright

from em_validation_campaign_rc6 import MILESTONE_BY_CODE
from rc6_trader_dashboard import view_common
from rc6_trader_dashboard.components import Field, number, operator_text
from rc6_trader_dashboard.navigation import CANONICAL_PATHS, DESTINATIONS
from rc6_trader_dashboard.paper_evidence import EXIT_REASONS, HOLD_REASONS
from scripts.rc6_dashboard_playwright_postdeploy import PRIMARY_ROUTES, UNKNOWN_AUDIT, audit_route, dashboard_tunnel


# The browser removes every non-allowlisted string before taking a screenshot. Native
# modal dialogs paint above Playwright mask overlays, so an overlay alone leaks text.
START_MASK = r'''allowed => {
  const safe = new Set(allowed);
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const saved = [];
  while (walker.nextNode()) {
    const node = walker.currentNode, el = node.parentElement;
    if (!el || el.closest('script,style,noscript,template') || !node.data.trim() || safe.has(node.data.trim())) continue;
    const range = document.createRange(); range.selectNodeContents(node);
    const rects = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
    // Only the geometry survives in the replacement node. The private string stays detached.
    const holder = document.createElement('span');
    for (const r of rects) {
      const line = document.createElement('span');
      line.style.cssText = `display:inline-block;vertical-align:middle;max-width:100%;width:${r.width}px;height:${Math.min(r.height,12)}px;background:#495464;border-radius:2px;`;
      holder.append(line);
    }
    saved.push([node, holder]);
  }
  const css = document.createElement('style');
  css.textContent = `*::before,*::after,*::marker{content:none!important} *{background-image:none!important;list-style-image:none!important} input,select,textarea,img,picture,canvas,video,audio,svg,iframe,object,embed,math,progress,meter,[contenteditable],button[title]{visibility:hidden!important}`;
  document.head.append(css);
  for (const [node, holder] of saved) node.replaceWith(holder);
  const state = {changed:false, restore:()=>{for(const [node,holder] of saved) holder.replaceWith(node);css.remove()}};
  state.watch = new MutationObserver(()=>{ state.changed = true; });
  state.watch.observe(document.documentElement,{subtree:true,childList:true,characterData:true,attributes:true});
  window.__rc6PixelGuard=state;
}'''
END_MASK = r'''allowed => {
  const state=window.__rc6PixelGuard, safe=new Set(allowed);
  if (!state) return false;
  const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
  let verified = !state.changed && !state.watch.takeRecords().length;
  // A new page element or a newly exposed string prevents this PNG from being written.
  for (let n=walker.nextNode(); n; n=walker.nextNode()) {
    if (!n.parentElement?.closest('style,script,noscript,template') && n.data.trim() && !safe.has(n.data.trim())) verified=false;
  }
  state.watch.disconnect(); state.restore(); delete window.__rc6PixelGuard; return verified;
}'''
PARITY = r'''b=>{
  const d=document.getElementById(b.getAttribute('aria-controls')), box=d.getBoundingClientRect();
  const tidy=s=>(s||'').replace(/\s+/g,' ').trim(), title=document.getElementById(d.getAttribute('aria-labelledby'));
  const td=b.closest('tr[data-row]');
  const fields=[...d.querySelectorAll('dl.facts > div')].map(el=>[tidy(el.querySelector('dt')?.textContent),tidy(el.querySelector('dd')?.textContent)]);
  const cells=td?[...td.querySelectorAll('td[data-label]:not([data-label="Detalle"])')]:[];
  return {row:!!td, title:!!title && !!tidy(title.textContent) && (!td || tidy(title.textContent)===tidy(b.textContent)),
    fields:!td||(cells.length>0&&fields.length>0&&cells.every(c=>fields.some(([k,v])=>k===tidy(c.dataset.label)&&v===tidy(c.textContent)))),
    dialog_fits:box.left>=-1&&box.right<=innerWidth+1&&box.top>=-1&&box.bottom<=innerHeight+1};
}'''


def safe_labels():
    labels = {item.label for item in DESTINATIONS} | {label for item in DESTINATIONS for _, label in item.tabs}
    for values in vars(view_common).values():
        if isinstance(values, (list, tuple)):
            labels.update(item.label for item in values if isinstance(item, Field))
    labels.update(('Detalle', 'Cerrar detalle', 'Estado de lectura', 'Modo runtime', 'Sesión', 'Órdenes reales',
                   'Heartbeat', 'Hora del corte', 'Operaciones abiertas', 'Cerradas hoy', 'PRODUCTION_PAPER',
                   'PAPER', 'SHADOW', 'MARKET_CLOSED', 'MARKET_OPEN', 'FRESH', 'STALE', 'HOLD', 'BLOCKED',
                   'PAPER / SHADOW ONLY', 'Mostrar 10 más', 'Mostrar menos', 'Consultar rueda'))
    labels.update(EXIT_REASONS.values())
    labels.update(HOLD_REASONS.values())
    labels.update(("Sin evaluar", "Sin datos", "Pendiente", "No verificado", "VERDE", "AMARILLO", "ROJO", "GRIS",
                   "Bloqueado por política", "Fuera del avance PAPER", "Evidencia histórica", "Criterios de campaña",
                   "Criterios revisados por el productor diario", "Evidencia técnica de instalación y runtime"))
    for milestone in MILESTONE_BY_CODE.values():
        title = f"{milestone.code} · {milestone.name}"
        labels.update((title, f"Detalle {title}", milestone.goal, *milestone.exit_criteria))
    labels.update(destination.question for destination in DESTINATIONS)
    labels.update(("Menú", "Cerrar menú", "Actualizar datos", "Activar actualización", "Arriba",
                   "Actualización manual · pausa durante interacción."))
    # Only literal copy from the checked-out product may leave the browser.
    # Runtime text and values are read in place, and never added to this allowlist.
    for source in Path(view_common.__file__).parent.glob("*.py"):
        if not (source.stem.startswith("view") or source.stem in {"paper_evidence", "shell"}):
            continue
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            value = " ".join(node.value.split())
            if (12 <= len(value) <= 360 and " " in value
                    and all(char.isalnum() or char in " .,:;¡!¿?·/()%+–—-_&−" for char in value)):
                labels.add(value)
    return sorted(labels)


def photo(page, target, labels):
    page.evaluate(START_MASK, labels)
    try:
        # Bytes stay in memory until the privacy guard validates the full top-layer DOM.
        data = page.screenshot(timeout=4000, caret='initial')
    finally:
        safe = page.evaluate(END_MASK, labels)
    if not safe:
        raise ValueError('CAPTURE_REDACTION_UNVERIFIED')
    target.write_bytes(data)


def physical(receipt):
    if not (receipt.get('state')=='OBSERVED' and receipt.get('read_only') is True and
            receipt.get('ppi_watch_queried') is False and receipt.get('provider_requests_generated')==0 and
            type(receipt.get('real_orders_sent')) is int and receipt['real_orders_sent']==0 and
            receipt.get('orders_guard')=='BLOCKED' and receipt['runtime'].get('query_only') is True and
            receipt['runtime'].get('mode')=='PRODUCTION_PAPER'):
        raise ValueError('PHYSICAL_PAPER_RECEIPT_REQUIRED')
    return {key: receipt[key] for key in ('source_sha','source_tree','image_id','dashboard_cid')} | {'attempt':receipt['release_attempt']}


def safe_photo(page, target, labels):
    try:
        photo(page, target, labels)
        return 'REDACTED'
    except ValueError as error:
        if str(error) != 'CAPTURE_REDACTION_UNVERIFIED':
            raise
        return 'REDACTION_CHANGED_NO_IMAGE'


def visible_copy(rendered, allowed):
    lines = [' '.join(line.split()) for line in rendered.splitlines() if line.strip()]
    selected = [line for line in lines if line in allowed]
    return {'lines_read': len(lines), 'public_copy': selected, 'private_or_unlisted_lines': len(lines)-len(selected)}


def milestone_readout(target, dialog):
    match = re.fullmatch(r'validation-(M[0-9]{1,2})-dialog', target)
    if not match or match[1] not in MILESTONE_BY_CODE:
        return None
    panel = dialog.locator('xpath=..')
    fields = {}
    for kind in ('current', 'historical'):
        label = f'data-{kind}-compliance'
        marker = panel.locator(f'[{label}]')
        raw = marker.get_attribute(label) if marker.count() == 1 else None
        fields[kind] = int(raw) if raw and raw.isdigit() and 0 <= int(raw) <= 100 else None
    status = [value.rsplit(' ', 1)[-1] for value in panel.locator('p .badge').all_inner_texts()]
    colors = {'VERDE', 'AMARILLO', 'ROJO', 'GRIS'}
    return {'milestone': match[1], 'visible_colors': [value.strip() for value in status if value.strip() in colors],
            'visible_scores': fields}


def controls(page, result, output, prefix, labels, deadline):
    from playwright.sync_api import expect
    buttons = page.locator('#terminal-content button[data-detail-dialog]:visible')
    result.update(available=buttons.count(), opened=0, closed=0, focused=0, matched_row=0, rows=0,
                  labeled=0, fits=0, visible_details=[])
    allowed = set(labels)
    for index, button in enumerate(buttons.all()):
        if time.monotonic()>=deadline:
            raise ValueError('BOUNDED_WINDOW_ENDED')
        target = button.get_attribute('aria-controls')
        if not target or not re.fullmatch(r'[A-Za-z0-9_.-]{1,120}',target):
            raise ValueError('DIALOG_TARGET_INVALID')
        button.click(timeout=2500)
        dialog = page.locator('dialog[id='+json.dumps(target)+']')
        expect(dialog).to_be_visible(timeout=1500)
        if dialog.count()!=1 or not dialog.evaluate("el=>el.open && el.matches(':modal')"):
            raise ValueError('DIALOG_DID_NOT_OPEN')
        result['opened']+=1
        facts=button.evaluate(PARITY)
        result['rows']+=int(facts['row'])
        result['matched_row']+=int(facts['row'] and facts['fields'])
        result['labeled']+=int(facts['title']); result['fits']+=int(facts['dialog_fits'])
        detail = {'ordinal':index+1, 'row':facts['row'], 'row_fields_match':facts['fields'],
                  **visible_copy(dialog.inner_text(), allowed),
                  'unverified_labels':dialog.evaluate(UNKNOWN_AUDIT)}
        if result.get('path') == '/trading/cauciones?caucion_view=decisiones':
            reason = dialog.locator('dt:text-is("Código del motivo") + dd')
            if reason.count() == 1:
                code = reason.inner_text().strip()
                if re.fullmatch(r'[A-Z][A-Z0-9_]{2,100}', code):
                    detail['recorded_reason'] = code
        if milestone := milestone_readout(target, dialog):
            detail.update(milestone)
        result['visible_details'].append(detail)
        if index==0:
            detail['screenshot'] = safe_photo(page,output/(prefix+'-detail.png'),labels)
        dialog.get_by_role('button',name='Cerrar detalle',exact=True).click(timeout=2500)
        expect(dialog).to_be_hidden(timeout=1500); result['closed']+=1
        result['focused']+=int(button.evaluate('b=>document.activeElement===b'))


def disclosures(page, allowed, deadline):
    from playwright.sync_api import expect

    items = []
    summaries = page.locator('#terminal-content details > summary').all()
    for summary in summaries:
        if time.monotonic() >= deadline:
            raise ValueError('BOUNDED_WINDOW_ENDED')
        if not summary.is_visible():
            continue
        panel = summary.locator('xpath=..')
        if panel.get_attribute('open') is None:
            summary.click(timeout=2500)
        expect(panel).to_have_attribute('open', '')
        items.append({'label':visible_copy(summary.inner_text(), allowed),
                      **visible_copy(panel.inner_text(), allowed)})
    return items


def fund_details(page):
    cases = []
    for row in page.locator('li[data-fci-symbol][data-fci-reason]:visible').all():
        symbol = row.get_attribute('data-fci-symbol')
        if symbol not in {'ADBAICA', 'ADBARFA', 'CNXPOPA', 'CONIOLA', 'CONRETO'}:
            continue
        reason = row.get_attribute('data-fci-reason')
        pending = row.locator('dt:text-is("Fecha de valuación pendiente") + dd')
        day = pending.inner_text().strip() if pending.count() == 1 else None
        if re.fullmatch(r'[A-Z][A-Z0-9_]{2,100}', reason or ''):
            cases.append({'symbol':symbol,'decision_code':reason,
                          'visible_required_valuation_date':day if re.fullmatch(r'\d{4}-\d{2}-\d{2}',day or '') else None})
    return cases


def selected_session(page, url, receipt, result, output, labels):
    from urllib.parse import parse_qs, urlsplit
    runtime=receipt['runtime']; scope=runtime.get('closed_session_audit') or {}
    day=scope.get('session')
    if not isinstance(day,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',day):
        return
    for path in ('/analitica/cierre-diario','/analitica/contrafactuales'):
        page.goto(url+path,wait_until='domcontentloaded')
        view=page.locator('#terminal-content'); field=view.locator('input[name=rueda]')
        out={'path':path,'requested':day,'selection_control':field.count()}; result['dated'].append(out)
        if field.count()!=1:
            out['state']='NO_DATE_SELECTOR'; continue
        form=field.locator('xpath=ancestor::form[1]'); field.fill(day)
        with page.expect_navigation(wait_until='domcontentloaded') as event:
            form.get_by_role('button',name='Consultar rueda',exact=True).click()
        if not (event.value and event.value.ok and parse_qs(urlsplit(page.url).query).get('rueda')==[day]
                and field.input_value()==day):
            raise ValueError('SESSION_NAVIGATION_UNVERIFIED')
        out['state']='SELECTED'
        if path=='/analitica/cierre-diario':
            from rc6_census_journal import verify_journal
            panel=view.locator('#main-table-panel'); panel.scroll_into_view_if_needed()
            out['screenshot'] = safe_photo(page,output/'dated-journal.png',labels)
            try:
                out['journal']=verify_journal(page,runtime,day)
            except ValueError as exc:
                out['journal']={'state':'NO_VERIFICADO','reason':str(exc) if re.fullmatch(r'JOURNAL_[A-Z_]+',str(exc)) else 'JOURNAL_INVALID_SOURCE'}
        if path=='/analitica/contrafactuales':
            from rc6_census_dashboard import RULES, verify_rows, verify_totals
            entries=(runtime.get('postclose_session_receipts') or {}).get('learning_store',{}).get('closures',[])
            entries=[e for e in entries if e.get('session')==day and e.get('rules')==RULES and e.get('reconciled')
                     and isinstance(e.get('decision_sample'), list)]
            if len(entries)==1:
                out.update(sql_total_matched=verify_totals(page,entries[0]),
                           **verify_rows(page,entries[0]['decision_sample'][:10]))
            else:
                out['sql']='NO_UNIQUE_RECONCILED_COHORT'


def historical_closures(page, url, receipt, output, result, labels, deadline):
    from playwright.sync_api import expect
    from urllib.parse import parse_qs, urlsplit
    ledger=receipt['runtime'].get('spot_execution') or {}
    target=ledger.get('session')
    if not target:
        return
    closing=[]
    for item in ledger.get('positions',[]):
        if item.get('closed_at') and datetime.fromisoformat(item['closed_at']).astimezone(ZoneInfo('America/Argentina/Buenos_Aires')).date().isoformat()==target:
            closing.append(item)
    out={'path':'/analitica/salidas','session':target,'expected':len(closing),'cases':[],
         'sql_state':ledger.get('state','NO_VERIFICADO')};result['spot_closes']=out
    live_clocks = set()
    if target == datetime.now(ZoneInfo('America/Argentina/Buenos_Aires')).date().isoformat():
        if page.goto(url+'/en-vivo/cierres',wait_until='domcontentloaded').ok:
            for row in page.locator('#main-table tr[data-row]').all():
                marks = [row.locator(f'td[data-label="{key}"] time').get_attribute('datetime',timeout=1200)
                         for key in ('Apertura','Cierre')]
                live_clocks.add((row.locator('td[data-label="Instrumento"]').inner_text().strip(),
                                 *(datetime.fromisoformat(mark) for mark in marks if mark)))
    for index,item in enumerate(closing):
        if time.monotonic()>=deadline-240:
            break
        case={'ordinal':index+1,'state':'NO_VERIFICADO'};out['cases'].append(case)
        ident=item['identity']
        if not isinstance(ident,list) or len(ident)!=5 or any(not isinstance(v,str) or not v for v in ident):
            case['reason']='INCOMPLETE_IDENTITY'; continue
        symbol=ident[0]
        opened=datetime.fromisoformat(item['opened_at']); closed=datetime.fromisoformat(item['closed_at'])
        filters = dict(zip(('q','family','market','currency','settlement'), ident))
        filters.update(desde=target,hasta=target)
        page.goto(url+'/analitica/salidas',wait_until='domcontentloaded')
        form=page.get_by_role('form',name='Período y filtros de cierres')
        for key,value in filters.items():
            if key in {'family','currency'}:
                form.locator(f'select[name="{key}"]').select_option(value)
            else:
                form.locator(f'input[name="{key}"]').fill(value)
        with page.expect_navigation(wait_until='domcontentloaded') as navigation:
            form.get_by_role('button',name='Aplicar período y filtros').click()
        query = parse_qs(urlsplit(page.url).query)
        if not navigation.value or not navigation.value.ok or any(
                query.get(key)!=[value] for key,value in filters.items()):
            case['reason']='EXACT_EXIT_FILTER_UNVERIFIED'
            continue
        candidates=0
        for offset in (0,10,20):
            if offset:
                with page.expect_navigation(wait_until='domcontentloaded') as navigation:
                    page.get_by_role('link',name='Mostrar 10 más',exact=True).click()
                if not navigation.value or not navigation.value.ok:
                    break
            rows=page.locator('#main-table tr[data-row]')
            for row in rows.all():
                if row.locator('td[data-label="Instrumento"]').text_content().strip()!=symbol:
                    continue
                marker=row.locator('td[data-label="Cierre ART"] time')
                if marker.count()!=1 or datetime.fromisoformat(marker.get_attribute('datetime'))!=closed:
                    continue
                button=row.locator('button[data-detail-dialog]'); button.click()
                dialog=row.get_by_role('dialog'); expect(dialog).to_be_visible()
                facts=dialog.locator('dl.facts > div').evaluate_all("""divs=>Object.fromEntries(divs.map(x=>{
                  const val=x.querySelector('dd').cloneNode(true); val.querySelectorAll('.sr-only').forEach(n=>n.remove());
                  return [x.querySelector('dt').textContent.trim(),val.textContent.replace(/\\s+/g,' ').trim()];}))""")
                candidates+=1
                checks={}
                pairs=(('close_reason','Código de salida'),('net_pnl','PnL neto'),('gross_pnl','PnL bruto'),('entry_cost','Costo de entrada'),('exit_cost','Costo de salida'))
                for key,label in pairs:
                    val=item.get(key)
                    if val is None: continue
                    expected=operator_text(val) if key=='close_reason' else number(val,2)+' '+ident[3]
                    checks[key]=facts.get(label)==expected
                case.update(exact_identity_filter=True, closed_clock=True,
                            opened_closed_clocks=(symbol,opened,closed) in live_clocks, matching_fields=checks,
                            state='OBSERVED' if checks and all(checks.values()) else 'NO_VERIFICADO')
                if candidates==1: case['screenshot']=safe_photo(page,output/f'close-{index+1:02}.png',labels)
                page.keyboard.press('Escape'); expect(dialog).to_be_hidden(); expect(button).to_be_focused()
            if candidates or not page.get_by_role('link',name='Mostrar 10 más',exact=True).count(): break
        case['matches']=candidates
        if candidates!=1:
            case.update(state='NO_VERIFICADO',reason='NO_UNIQUE_EXACT_MATCH')


def run(receipt, output, report):
    expected=physical(receipt)
    report.update(product_sha=receipt['product_sha'],source_sha=expected['source_sha'],source_tree=expected['source_tree'],
                  sql_observed_at=receipt.get('observed_at'), phase=receipt['phase'],expected_routes=len(CANONICAL_PATHS))
    labels=safe_labels()
    with sync_playwright() as pw, pw.chromium.launch(channel='chrome') as browser, dashboard_tunnel(expected,os.environ) as url:
        deadline=time.monotonic()+345
        context=browser.new_context(viewport={'width':800,'height':1100},service_workers='block',reduced_motion='reduce')
        context.route('**/*',lambda r: r.continue_() if r.request.method=='GET' and r.request.url.startswith(url+'/') else r.abort())
        page=context.new_page();page.set_default_timeout(7500)
        page.on('pageerror',lambda _error:report.__setitem__('javascript_errors',report['javascript_errors']+1))
        page.goto(url+'/',wait_until='domcontentloaded')
        allowed = set(labels)
        review_history = bool(receipt["runtime"].get("closed_session_audit"))
        report["scope"] = "LIVE_AND_CLOSED_SESSION" if review_history else "LIVE_ROUTES"
        if review_history:
            selected_session(page,url,receipt,report,output,labels)
            historical_closures(page,url,receipt,output,report,labels,deadline)
        for index,(path,view) in enumerate(CANONICAL_PATHS.items(),1):
            if time.monotonic()>=deadline: break
            row={'path':path};report['routes'].append(row); prefix=f'view-{index:02}'
            try:
                if path in PRIMARY_ROUTES:
                    menu = page.get_by_role('button', name='Menú', exact=True)
                    if menu.is_visible():
                        menu.click(timeout=2500)
                        if menu.get_attribute('aria-expanded') != 'true':
                            raise ValueError('TABLET_MENU_DID_NOT_OPEN')
                        if index == 1:
                            report['tablet_menu_screenshot'] = safe_photo(page,output/'tablet-menu.png',labels)
                navigation = {}
                audit_route(page, url, path, view, navigation)
                row['menu_click_verified'] = navigation.get('menu_click_verified', False)
                row['navigation'] = navigation.get('navigation')
                if not navigation.get('verified'):
                    raise ValueError('VIEW_IDENTITY_MISMATCH')
                if page.locator('#porota-paper-mode').get_attribute('aria-label')!='MODO SIMULACIÓN PRODUCTIVA':
                    raise ValueError('PAPER_HEADER_AND_SQL_MISMATCH')
                badge=page.locator('#operational-strip .order-status > .badge')
                if path=='/en-vivo' or badge.count():
                    if badge.count()!=1 or badge.inner_text().strip()!='0':
                        raise ValueError('PAPER_HEADER_AND_SQL_MISMATCH')
                    row['orders_sql_match']=True
                row['order_evidence']='SUMMARY_AND_PHYSICAL_RECEIPT' if row.get('orders_sql_match') else 'PHYSICAL_RECEIPT'
                row['disclosures'] = disclosures(page, allowed, deadline)
                if path == '/':
                    card = page.locator('.metric-card').filter(has=page.get_by_role('heading',name='Cierre de rueda PAPER',exact=True))
                    row['paper_close_visible'] = (card.count()==1 and 'Rueda PAPER cerrada' in card.inner_text()
                                                  and '17:00:00 ART' in card.inner_text())
                if path == '/trading/tesoreria':
                    row['fund_valuation_on_screen'] = fund_details(page)
                row['overflow_px']=page.evaluate('()=>Math.max(0,document.documentElement.scrollWidth-innerWidth)')
                row['visible_content'] = visible_copy(page.locator('body').inner_text(), allowed)
                row['unverified_labels'] = page.locator('body').evaluate(UNKNOWN_AUDIT)
                row['screenshot'] = safe_photo(page,output/(prefix+'.png'),labels)
                controls(page,row,output,prefix,labels,deadline)
                row['state']='OBSERVED'
                if path == '/trading/cauciones':
                    link = page.get_by_role('link',name='Decisiones / HOLD',exact=True)
                    with page.expect_navigation(wait_until='domcontentloaded') as event:
                        link.click(timeout=2500)
                    if not (event.value and event.value.ok and page.url == url + path + '?caucion_view=decisiones'):
                        raise ValueError('REPO_DECISIONS_TAB_UNVERIFIED')
                    decisions = {'path':path+'?caucion_view=decisiones',
                        'visible_content':visible_copy(page.locator('#terminal-content').inner_text(),allowed),
                        'screenshot':safe_photo(page,output/'caucion-held-decisions.png',labels)}
                    controls(page,decisions,output,'caucion-held-decisions',labels,deadline)
                    repo_ledger = receipt['runtime'].get('specialized_session_audit', {}).get('caucion_attempts', [])
                    codes = {d.get('recorded_reason') for d in decisions['visible_details']}
                    decisions['sql_hold_codes_visible'] = sorted({r[1] for r in repo_ledger if r[0]=='HOLD'} & codes)
                    report['repo_decisions'] = decisions
            except (Error,ValueError,AssertionError) as exc:
                row['state']='NO_VERIFICADO'
                row['reason']=str(exc) if isinstance(exc,ValueError) and re.fullmatch('[A-Z_]{1,70}',str(exc)) else 'BROWSER_ASSERTION'
                if row['reason'] in {'CAPTURE_REDACTION_UNVERIFIED','PAPER_HEADER_AND_SQL_MISMATCH','BOUNDED_WINDOW_ENDED'}: break
        context.close()
    complete=(len(report['routes'])==report['expected_routes'] and not report['javascript_errors'] and all(
        r.get('state')=='OBSERVED' and r['menu_click_verified'] and r['overflow_px']==0 and
        r['visible_content']['lines_read']>0 and r['rows']==r['matched_row'] and
        all(r[k]==r['available'] for k in ('opened','closed','focused','labeled','fits')) for r in report['routes']))
    journal_complete=not review_history or any(d.get('journal',{}).get('state')=='MATCHED' for d in report['dated'])
    report['state']='OBSERVED' if complete and journal_complete else 'NO_VERIFICADO'


def main():
    source,output=map(Path,sys.argv[1:]);output.mkdir(exist_ok=False,parents=True)
    report={'schema':'rc6.census.visual.v1','state':'NO_VERIFICADO','read_only':True,'viewport':[800,1100],
            'started_at':datetime.now(timezone.utc).isoformat(),'javascript_errors':0,'routes':[],'dated':[]}
    try:
        run(json.loads(source.read_text()),output,report)
    except (Error,ValueError,KeyError,TypeError,AssertionError,OSError) as exc:
        report['error_type']=type(exc).__name__
        if isinstance(exc,ValueError) and re.fullmatch('[A-Z_]{1,70}',str(exc)): report['reason']=str(exc)
    report['finished_at']=datetime.now(timezone.utc).isoformat()
    (output/'coverage.json').write_text(json.dumps(report,sort_keys=True)+'\n')
    return 0 if report['state']=='OBSERVED' else 1


if __name__=='__main__':
    sys.exit(main())
