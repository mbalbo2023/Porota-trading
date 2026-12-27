"""Central terminal tokens and dependency-free interaction."""

CSS = """
:root{color-scheme:dark;--bg:#090f1d;--panel:#111c30;--panel2:#15223a;--line:#2b3a52;--ink:#edf2fc;--muted:#a9b8cf;--accent:#7baaff;--pass:#7ce3b2;--hot:#ffad65;--warm:#e7ce73;--discovery:#c2a8ff;--blocked:#ff9f9f;--sidebar:202px;--radius:10px;--font:14px}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:180px}body{margin:0;background:var(--bg);color:var(--ink);font:var(--font)/1.45 system-ui,-apple-system,'Segoe UI',sans-serif}a{color:var(--accent);text-decoration:none}button,input,select{font:inherit}button,a,input,select,summary{touch-action:manipulation}button,a.button,summary{min-height:40px}a:hover{text-decoration:underline}button{cursor:pointer}button:disabled{cursor:wait}button,input,select{color:var(--ink);background:#0d1729;border:1px solid var(--line);border-radius:6px;padding:8px}input,select{width:100%;min-width:0}*:focus-visible{outline:3px solid #a4c7ff;outline-offset:3px}h1,h2,h3,p{margin:0}h1{font-size:1.5rem;letter-spacing:-.025em}h2{font-size:.95rem;font-weight:650}h3{font-size:.9rem}p{margin-top:8px}.muted,.source-line{color:var(--muted)}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}.skip-link{position:fixed;z-index:100;left:220px;top:-80px;padding:12px;background:#142d50}.skip-link:focus{top:10px}
.sidebar{position:fixed;inset:0 auto 0 0;width:var(--sidebar);background:#0d1525;border-right:1px solid var(--line);padding:22px 13px;z-index:40;display:flex;flex-direction:column;gap:22px}.brand{font-size:1rem;letter-spacing:.04em;font-weight:800;line-height:1.3}.brand small{display:block;color:var(--muted);font-size:.72rem;letter-spacing:.1em}.primary-nav{display:flex;flex-direction:column;gap:6px}.primary-nav a{display:flex;gap:11px;align-items:center;min-height:44px;color:var(--muted);padding:10px 13px;border-radius:7px;font-weight:600}.primary-nav a[aria-current=page]{background:#233752;color:var(--ink);box-shadow:inset 3px 0 var(--accent)}.primary-nav a:hover{background:#1c2a40;text-decoration:none}.nav-icon{width:20px;text-align:center;font-size:18px}.sidebar-footer{margin-top:auto;font-size:.74rem;color:var(--muted);border-top:1px solid var(--line);padding-top:16px}.workspace{margin-left:var(--sidebar);min-width:0}.global-header{position:sticky;top:0;z-index:30;background:#0e1728;border-bottom:1px solid var(--line);padding:12px 22px 10px}.title-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}.title-row strong{font-size:.93rem}.header-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}.status-strip{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px 16px;margin-top:12px}.strip-item{font-size:.74rem;min-width:0;overflow-wrap:anywhere}.strip-item b{display:block;color:var(--muted);font-weight:500;margin-bottom:2px}.strip-item .badge{font-size:.68rem}.subnav{position:sticky;top:var(--header-height,160px);z-index:25;display:flex;flex-wrap:wrap;gap:5px;padding:10px 22px;background:#0e1728;border-bottom:1px solid var(--line)}.subnav a{color:var(--muted);padding:6px 10px;border:1px solid transparent;border-radius:6px;font-size:.82rem;min-height:36px}.subnav a[aria-current=page]{color:var(--ink);background:#21334e;border-color:#3a5275}.content{padding:22px;max-width:1720px;margin:auto;min-width:0}.page-heading{margin-bottom:18px}.page-heading p{color:var(--muted);font-size:.9rem}.metric-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(170px,100%),1fr));gap:10px;margin:14px 0}.metric-card,.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);min-width:0}.metric-card{padding:14px}.metric-card h2{font-size:.74rem;color:var(--muted)}.metric-value{font-size:1.25rem;font-weight:720;margin-top:5px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.metric-card p{font-size:.7rem;color:var(--muted);overflow-wrap:anywhere}.panel{padding:16px;margin:14px 0}.panel-heading{display:flex;align-items:center;justify-content:space-between;margin-bottom:12px;gap:10px}.split-panels{display:grid;grid-template-columns:minmax(0,1.4fr) minmax(0,1fr);gap:12px}.panel h2{margin-bottom:12px}.badge{display:inline-flex;align-items:center;gap:4px;font-weight:650;font-size:.73rem;padding:3px 7px;border:1px solid #41526b;border-radius:5px;color:#c1ccde;background:#26334a;line-height:1.25;max-width:100%;overflow-wrap:anywhere}.badge-pass{color:var(--pass);border-color:#316a59;background:#13382e}.badge-hot{color:var(--hot);border-color:#865532;background:#3b2a20}.badge-warm{color:var(--warm);border-color:#76672c;background:#302b1e}.badge-discovery{color:var(--discovery);border-color:#675080;background:#29223c}.badge-blocked{color:var(--blocked);border-color:#855054;background:#3a232c}.button{display:inline-flex;align-items:center;justify-content:center;gap:5px;border:1px solid #415470;border-radius:6px;background:#19273d;color:var(--ink);padding:7px 10px;font-weight:600;font-size:.78rem}.button.primary{background:#263e63;border-color:#5678a9}.button:hover{background:#263a58;text-decoration:none}.menu-button{display:none}.notice{padding:12px 15px;border:1px solid #42536c;border-left:3px solid #8292ae;background:#19253a;border-radius:6px;font-size:.84rem;margin:12px 0;overflow-wrap:anywhere}.notice.critical{border-color:#855054;border-left-color:var(--blocked);background:#2a1e2a}
.filters{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;background:#101a2d;border:1px solid var(--line);padding:12px;border-radius:8px;margin:12px 0}.filters label{font-size:.73rem;color:var(--muted);display:flex;flex-direction:column;gap:4px}.filters .button{align-self:end}.terminal-table{border-collapse:collapse;table-layout:fixed;width:100%;font-size:.79rem}.terminal-table th,.terminal-table td{text-align:left;vertical-align:top;padding:10px 8px;border-bottom:1px solid #28364d;overflow-wrap:anywhere;word-break:normal}.terminal-table th{color:var(--muted);font-size:.7rem;letter-spacing:.025em;background:#142038}.terminal-table tr:hover{background:#142139}.terminal-table th:last-child{width:25%}.terminal-table td{font-variant-numeric:tabular-nums}.row-detail{min-width:0}.row-detail>summary{color:var(--accent);cursor:pointer;font-size:.77rem;display:list-item;overflow-wrap:anywhere}.row-detail[open]>summary{margin-bottom:8px}.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(155px,100%),1fr));gap:10px;margin:10px 0}.facts>div{min-width:0}.facts dt{font-size:.7rem;color:var(--muted);margin-bottom:3px}.facts dd{margin:0;font-size:.78rem;overflow-wrap:anywhere}.evidence-detail{margin-top:7px;color:var(--muted);font-size:.71rem}.evidence-detail summary{cursor:pointer;min-height:28px}.source-line{font-size:.69rem;margin-top:12px;overflow-wrap:anywhere}.pager{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:12px;font-size:.75rem;color:var(--muted)}.pager span{margin-right:auto}.empty{padding:25px!important;text-align:center!important;color:var(--muted)}.currency{color:var(--muted);font-size:.72rem}.funnel{display:flex;flex-wrap:wrap;gap:5px;list-style:none;margin:0;padding:0}.funnel li{flex:1 1 80px;background:#17243c;border:1px solid #34445f;padding:8px;display:flex;flex-direction:column;align-items:center;gap:7px;border-radius:6px}.funnel b{font-size:1rem}.funnel .badge{font-size:.62rem}.timeline{list-style:none;border-left:2px solid #405679;padding:0 0 0 16px;margin:0}.timeline li{position:relative;margin:0 0 16px;display:grid;gap:5px}.timeline li:before{content:'';position:absolute;width:7px;height:7px;border-radius:50%;background:#8faad0;left:-21px;top:6px}.timeline time{color:var(--muted);font-size:.69rem}.timeline p{font-size:.75rem;margin:0}.timeline .badge{justify-self:start}.preview-list{list-style:none;margin:0;padding:0}.preview-list li{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:9px 0;border-bottom:1px solid #28364d;font-size:.82rem}.preview-list small{width:100%;color:var(--muted)}.progress{height:5px;border-radius:5px;background:#2b3c54;overflow:hidden;margin:8px 0}.progress>span{display:block;height:100%;background:var(--accent)}.footer{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:15px 22px 24px;color:var(--muted);font-size:.72rem}.footer a{padding:8px}.text-link{display:inline-block;padding:8px 0;font-size:.76rem}
.global-header{padding-block:8px}.status-strip{margin-top:8px;row-gap:6px}
.order-status{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 9px}.order-status a{font-size:.7rem}
@media(min-width:1025px){.terminal-table th.readiness-column{width:9rem}}
.sidebar-close{display:none;min-height:44px;width:100%}
@media(max-width:1024px){.sidebar-close{display:inline-flex}}
.validation-table-wrap{overflow:auto}.validation-table-wrap table{width:100%;min-width:700px;border-collapse:collapse}.validation-table-wrap th,.validation-table-wrap td{padding:7px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;overflow-wrap:anywhere}
.terminal-table .badge-unknown .unverified-reason{white-space:normal;overflow-wrap:anywhere}
.unverified-value{display:inline-block;max-width:100%;vertical-align:top;overflow-wrap:anywhere}.unverified-reason{display:block;color:var(--muted);font-size:.72rem;font-weight:400;line-height:1.32;margin-top:3px}.strip-item .unverified-reason{font-size:.66rem}.funnel li{min-width:0}
@media(max-width:1280px){:root{--sidebar:182px}.status-strip{gap:8px}.content,.global-header,.subnav{padding-left:16px;padding-right:16px}}
@media(max-width:1024px){:root{--sidebar:0px}.sidebar{display:none;width:210px;box-shadow:0 0 0 100vmax #0008}.sidebar.is-open{display:flex}.menu-button{display:inline-flex}.global-header{position:relative}.subnav{top:0}.terminal-table .secondary{display:none}.terminal-table th:last-child{width:36%}.split-panels{grid-template-columns:1fr}.filters{grid-template-columns:repeat(3,minmax(0,1fr))}.skip-link{left:10px}}
@media(max-width:800px){.status-strip{grid-template-columns:repeat(3,minmax(0,1fr))}.metric-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.facts{grid-template-columns:1fr}}
@media(max-width:600px){:root{--font:13px}.content{padding:12px}.global-header{padding:10px 12px}.status-strip{grid-template-columns:repeat(2,minmax(0,1fr))}.subnav{padding:8px 12px;position:relative}.subnav a{flex:1 1 auto;text-align:center}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.metric-card{padding:11px}.metric-value{font-size:1rem}.panel{padding:12px}.filters{grid-template-columns:repeat(2,minmax(0,1fr))}.terminal-table,.terminal-table tbody,.terminal-table tr,.terminal-table td{display:block;width:100%}.terminal-table thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}.terminal-table tr{border:1px solid #34455e;border-radius:8px;padding:10px;margin:9px 0}.terminal-table td{border:0;padding:5px 0}.terminal-table td:before{content:attr(data-label);display:block;color:var(--muted);font-size:.68rem;margin-bottom:3px}.terminal-table td.secondary{display:none}.facts{grid-template-columns:repeat(2,minmax(0,1fr))}.funnel li{flex-basis:72px}.header-actions{width:100%}.footer{padding:12px}}
@media(max-width:360px){.filters,.facts{grid-template-columns:1fr}.metric-card p{font-size:.68rem}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}*,*:before,*:after{animation:none!important;transition:none!important}}
.instrument-search{margin:12px 0}.instrument-search input{width:min(100%,22rem)}
.detail-trigger{width:100%;justify-content:flex-start;text-align:left;white-space:normal;overflow-wrap:anywhere}
.result-positive{color:var(--pass);font-weight:800}.result-negative{color:var(--blocked);font-weight:800}.result-neutral{color:var(--muted);font-weight:700}
.row-dialog{position:fixed;inset:0;width:min(760px,calc(100vw - 24px));max-width:760px;max-height:min(85dvh,850px);margin:auto;padding:0;color:var(--ink);background:var(--panel);border:1px solid #6380a6;border-radius:12px;box-shadow:0 20px 70px #000b;overflow:hidden}
.row-dialog::backdrop{background:#020817c9}.dialog-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:15px 18px;border-bottom:1px solid var(--line);background:var(--panel2)}.dialog-heading h3{overflow-wrap:anywhere}.dialog-heading form{flex:none}.dialog-body{padding:10px 18px 20px;max-height:calc(min(85dvh,850px) - 76px);overflow:auto;overscroll-behavior:contain}.dialog-body .facts{grid-template-columns:repeat(auto-fit,minmax(min(230px,100%),1fr))}
.dialog-body > .facts > .exit-fills-fact{grid-column:1/-1}
.exit-fills-fact ol{margin:4px 0;padding-inline-start:20px}
.exit-fills-fact li+li{border-top:1px solid var(--line);margin-top:8px;padding-top:4px}
@media(max-width:600px){.row-dialog{width:calc(100vw - 12px);max-height:90dvh}.dialog-heading{padding:12px;align-items:flex-start}.dialog-heading .button{min-height:44px}.dialog-body{max-height:calc(90dvh - 78px);padding:10px 12px 16px}.dialog-body .facts{grid-template-columns:1fr}}
"""

SCRIPT = r"""
(() => {
  const header = document.getElementById('terminal-header');
  const setHeight = () => document.documentElement.style.setProperty('--header-height', `${header.offsetHeight}px`);
  new ResizeObserver(setHeight).observe(header); setHeight();
  const menu = document.getElementById('terminal-menu');
  const sidebar = document.getElementById('terminal-sidebar');
  const closeMenu = () => {
    sidebar.classList.remove('is-open'); menu.setAttribute('aria-expanded', 'false'); menu.focus();
  };
  document.getElementById('terminal-menu-close').addEventListener('click', closeMenu);
  menu.addEventListener('click', () => {
    const open = sidebar.classList.toggle('is-open'); menu.setAttribute('aria-expanded', String(open));
    if(open) sidebar.querySelector('a[aria-current="page"]').focus();
  });
  document.addEventListener('keydown', ev => {
    if(ev.key === 'Escape' && sidebar.classList.contains('is-open')) {
      closeMenu();
    }
  });
  // Dialogs use the browser top layer: details never increase table height.
  // Delegation also covers rows installed by a manual refresh.
  document.addEventListener('click', ev => {
    const trigger = ev.target.closest?.('[data-detail-dialog]');
    if(trigger) {
      const dialog = document.getElementById(trigger.dataset.detailDialog);
      if(dialog instanceof HTMLDialogElement && !dialog.open) {
        dialog.returnFocus = trigger;
        dialog.showModal();
      }
      return;
    }
    if(ev.target instanceof HTMLDialogElement && ev.target.classList.contains('row-dialog')) {
      const box = ev.target.getBoundingClientRect();
      if(ev.clientX < box.left || ev.clientX > box.right || ev.clientY < box.top || ev.clientY > box.bottom) ev.target.close();
    }
  });
  document.addEventListener('close', ev => {
    if(ev.target instanceof HTMLDialogElement && ev.target.classList.contains('row-dialog')) {
      ev.target.returnFocus?.focus({preventScroll:true});
    }
  }, true);
  const refreshButton = document.getElementById('refresh-data');
  const autoButton = document.getElementById('auto-refresh');
  const status = document.getElementById('refresh-status');
  let auto = false, busy = false, interactionAt = Date.now(), interactionVersion = 0;
  ['pointerdown','keydown','focusin','input','toggle'].forEach(type => document.addEventListener(type, () => { interactionAt = Date.now(); interactionVersion++; }, true));
  const interacting = () => document.hidden || (document.activeElement && document.activeElement !== document.body)
    || Date.now() - interactionAt < 15000 || document.querySelector('details[open],dialog[open]') !== null;
  // A manual refresh captures and restores state. Automatic refresh only
  // updates when no focus, open detail, recent interaction or hidden tab exists.
  async function refresh(manual) {
    if(busy || (!manual && interacting())) return;
    if(document.querySelector('dialog[open]')) { status.textContent = 'Cerrá el detalle antes de actualizar.'; return; }
    const search = document.getElementById('instrument-query');
    if(search && search.value !== search.defaultValue) {
      status.textContent = 'Búsqueda pendiente de aplicar.'; return;
    }
    busy = true; refreshButton.setAttribute('aria-busy','true');
    const x = window.scrollX, y = window.scrollY;
    const focusId = document.activeElement?.id;
    const openDetails = new Set(Array.from(document.querySelectorAll('details[open]')).map(el => el.id));
    const requestInteractionVersion = interactionVersion;
    try {
      const response = await fetch(window.location.pathname + window.location.search, {credentials:'same-origin',cache:'no-store',headers:{'X-Porota-Refresh':'manual'}});
      if(!response.ok) throw Error('HTTP');
      const next = new DOMParser().parseFromString(await response.text(), 'text/html');
      const incoming = next.getElementById('terminal-content');
      if(!incoming || incoming.dataset.view !== document.getElementById('terminal-content').dataset.view) throw Error('VIEW');
      if(!manual && interacting()) return;
      if(manual && interactionVersion !== requestInteractionVersion) { status.textContent = 'Lectura disponible; se conserva la interacción en curso.'; return; }
      document.getElementById('terminal-content').replaceChildren(...incoming.childNodes);
      for(const id of openDetails) { const el = document.getElementById(id); if(el) el.open = true; }
      const strip = document.getElementById('operational-strip');
      const incomingStrip = next.getElementById('operational-strip');
      if(strip && incomingStrip) strip.replaceChildren(...incomingStrip.childNodes);
      if(focusId) document.getElementById(focusId)?.focus({preventScroll:true});
      window.scrollTo(x,y); status.textContent = 'Datos actualizados; estado de interacción conservado.';
    } catch(_) { status.textContent = 'Lectura no disponible; se conserva la pantalla anterior.'; }
    finally { busy = false; refreshButton.removeAttribute('aria-busy'); }
  }
  refreshButton.addEventListener('click', () => refresh(true));
  autoButton.addEventListener('click', () => {auto = !auto; autoButton.setAttribute('aria-pressed',String(auto));autoButton.textContent = auto ? 'Pausar actualización' : 'Activar actualización';});
  setInterval(() => {if(auto) refresh(false);},30000);
})();
"""
