"""Dashboard 24x7 v17 RC6, independiente y sin credenciales PPI."""

from __future__ import annotations

import html
import gzip
import math
from collections import Counter
import json
import os
import re
import sqlite3
import statistics
from contextlib import closing
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, quote
from zoneinfo import ZoneInfo

from fastapi import Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from bl_candle_engine import fingerprint
from cb_caucion_audit import allocation_history
from ch_empirical_learning import empirical_expectancy
from ci_operational_context import breadth_observation, sector_observation
import rc6_counterfactual_learning as counterfactual_learning
from rc6_action4_audit import published_audit_is_safe, validate_weekly_payload
import rc6_decision_evidence_view as decision_evidence_view
from rc6_report_retention import report_json_path
import cd_spot_ledger as spot_ledger
from bs_instrument_contracts import aware_datetime
from ak_byma_calendar import es_dia_habil_operativo
from bt_caucion_paper import paper_caucion_economic_projection, pending_proceeds
from cg_paper_workspace import database_path, checked_path, identity_from_connection, artifact_root
from _version import VERSION
from dd_history_metrics_hf6 import (observer_history_metrics, v2_store_metrics, effective_store_metrics,
                                    target_store_coverage_metrics)
import rc6_annual_instrument_analysis as annual_instrument_analysis
import er_dashboard_truth_projection_rc6 as dashboard_truth_projection
from ek_history_freshness_metrics_rc5 import freshness_qualified_metrics
# HF6_V2_HISTORY_DASHBOARD_PATCH
from df_daily_operation_summary_hf6 import summarize as daily_operation_summaries
from dg_dashboard_daily_result_ux_hf6 import (daily_results_html, report_cards_html,
    report_has_content_provenance, LEGACY_REPORT_PROVENANCE_MISSING, RESPONSIVE_CSS)
from rc6_trader_dashboard.projection import decimal_amount
from dh_dashboard_compact_lists_hf6 import COMPACT_CSS, pager_html
from ei_dashboard_table_accessibility_rc5 import TABLE_A11Y_CSS, TABLE_A11Y_SCRIPT
import eb_dashboard_live_policy_hf2 as live_policy
from da_dashboard_ux_hf6 import (TOP_NAV, TRADING_NAV, FAMILY_GROUPS, FAMILY_LABELS, top_nav_html, trading_nav_html, families_for_group)
from db_dashboard_logs_hf6 import discover_sources, primary_source, source_by_id, tail_lines
from de_scheduler_catalog_hf6 import (internal_rows, load_systemd_snapshot, describe_systemd_timer,
                                      RC6_SYSTEMD_REQUIRED_TIMERS)
# RC6_SCHEDULER_DASHBOARD_TIMERS

# HF6_V2_DASHBOARD_UX_LOGS_PATCH


DB_PATH = str(database_path())
CONFIGURED_MODE = os.getenv("DASHBOARD_OPERATION_MODE", "DETENIDO").upper()
# Alias de compatibilidad para fixtures antiguas; la aplicación viva usa
# _effective_mode() y no confía en este valor congelado.
MODE = CONFIGURED_MODE
TZ = ZoneInfo(os.getenv("SERVER_TIMEZONE", "America/Argentina/Buenos_Aires"))
PAPER_INITIAL_CAPITALS = {
    "ARS": float(os.getenv("PAPER_INITIAL_CAPITAL_ARS", "1000000")),
    "USD": float(os.getenv("PAPER_INITIAL_CAPITAL_USD", "0")),
    "USD_MEP": float(os.getenv("PAPER_INITIAL_CAPITAL_USD_MEP", "0")),
    "USD_CCL": float(os.getenv("PAPER_INITIAL_CAPITAL_USD_CCL", "0")),
}
PAPER_INITIAL_CAPITAL = PAPER_INITIAL_CAPITALS["ARS"]
PAPER_ACTIVE_SYMBOL_LIMIT = int(os.getenv("PAPER_ACTIVE_SYMBOL_LIMIT", "20"))
PAPER_ECONOMIC_GATE_MODE = os.getenv("PAPER_ECONOMIC_GATE_MODE", "SHADOW").upper()
PAPER_SCALPING_MODE = os.getenv("PAPER_SCALPING_MODE", "ACTIVE_OBSERVE").upper()
REFRESH_SECONDS = max(0, int(os.getenv("DASHBOARD_REFRESH_SECONDS", "30")))
_installed = False

THEME = """
<style id='porota-paper-theme'>
:root{--bg:#f3f6fa;--panel:#fff;--ink:#172033;--muted:#667085;--line:#dce3ed;
--nav:#14213d;--blue:#1769aa;--green:#16833b;--green-bg:#eaf8ef;--yellow:#9a6500;
--yellow-bg:#fff6d9;--red:#c62828;--red-bg:#ffebee;--gray:#667085;--gray-bg:#eef1f5}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0!important;background:var(--bg)!important;
color:var(--ink)!important;font-family:system-ui,-apple-system,'Segoe UI',sans-serif!important;max-width:none!important;padding:0!important}
#porota-canonical-nav{position:sticky;top:0;z-index:10000;background:var(--nav);color:#fff;
display:flex;align-items:center;gap:5px;flex-wrap:wrap;padding:9px 14px;box-shadow:0 2px 10px #0002}
#porota-canonical-nav a{color:#fff;background:transparent;border:1px solid #ffffff38;border-radius:8px;
padding:7px 9px;text-decoration:none;font:600 13px system-ui}#porota-canonical-nav a:hover{background:#ffffff18}
#porota-paper-mode{max-width:1280px;margin:14px auto 0;padding:12px 16px;background:#e9eef5;
border:1px solid #c9d4e3;border-left:5px solid var(--nav);border-radius:10px;font-weight:750}
#porota-paper-mode small{display:block;color:#475467;font-weight:450;margin-top:3px}
.paper-page{max-width:1280px;margin:0 auto;padding:18px}.paper-page h1{font-size:1.55rem;margin:4px 0 12px}
.paper-page h2{font-size:1.08rem;margin:4px 0 12px}.paper-page h3{font-size:1rem;margin:8px 0}
.paper-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin:14px 0}
.paper-card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:15px;
box-shadow:0 3px 14px #14213d0c;margin:12px 0;overflow:hidden;min-width:0}.paper-card b.metric{font-size:1.22rem}
.card-green{background:var(--green-bg);border-color:#8bd0a2}.card-red{background:var(--red-bg);border-color:#ef9a9a}
.card-yellow{background:var(--yellow-bg);border-color:#e4c46b}.card-gray{background:var(--gray-bg);border-color:#cfd5dd}
.positive{color:var(--green)!important;font-weight:800}.negative{color:var(--red)!important;font-weight:800}.neutral{color:var(--gray)}
.paper-sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.paper-table{width:100%;max-width:100%;table-layout:fixed;border-collapse:collapse;font-size:.86rem}.paper-table th{background:#e7edf4}
.paper-table th,.paper-table td{padding:9px;border-bottom:1px solid #dce3ed;text-align:left;vertical-align:top;overflow-wrap:anywhere;word-break:break-word}
.paper-muted{color:var(--muted);font-size:.86rem}.paper-action{display:inline-block;background:var(--blue);color:#fff!important;
border:0;border-radius:8px;padding:9px 13px;min-height:44px;text-decoration:none;font-weight:700;cursor:pointer;margin:2px}
.paper-actions{max-width:1280px;margin:3px auto 0;padding:0 18px}
.paper-status{display:inline-block;border-radius:999px;padding:3px 8px;font-weight:750;color:#fff;white-space:normal;max-width:100%;line-height:1.15;text-align:center}
.s-verde{background:var(--green)}.s-amarillo{background:var(--yellow)}.s-rojo{background:var(--red)}.s-gris{background:var(--gray)}
.paper-notice{padding:11px 14px;border:1px solid #c9d4e3;background:#eef3f8;border-radius:9px;margin:10px 0}
.paper-warning{padding:11px 14px;border:1px solid #e7c979;background:#fff7df;border-radius:9px;margin:10px 0}
.table-filter-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:8px;align-items:end;margin:10px 0}.table-filter-grid label{display:flex;flex-direction:column;gap:4px;font-size:.82rem;font-weight:700}.table-filter-grid input,.table-filter-grid select{width:100%;min-width:0;padding:8px;border:1px solid var(--line);border-radius:7px;background:#fff;color:var(--ink)}
.subnav{display:flex;gap:7px;flex-wrap:wrap;margin:8px 0 16px}.subnav a{background:#fff;border:1px solid var(--line);
padding:7px 10px;border-radius:8px;text-decoration:none;color:var(--blue);font-weight:700}
.system-layout{display:grid;grid-template-columns:minmax(180px,230px) minmax(0,1fr);gap:14px;align-items:start}
.system-nav{position:sticky;top:64px;display:flex;flex-direction:column;gap:7px}.system-nav a{background:#fff;
border:1px solid var(--line);border-radius:9px;padding:10px 12px;text-decoration:none;color:var(--blue);font-weight:750}
.system-nav a.active{background:var(--nav);color:#fff}.system-content{min-width:0}
details.paper-trade{background:#fff;border:1px solid var(--line);border-radius:11px;margin:10px 0;overflow:hidden}
details.paper-trade>summary{cursor:pointer;padding:13px 15px;font-weight:750;background:#f8fafc;list-style-position:inside}
.paper-detail-dialog{width:min(900px,calc(100vw - 24px));max-height:calc(100dvh - 24px);padding:0;
border:1px solid var(--line);border-radius:12px;box-shadow:0 16px 60px #0004;color:var(--ink)}
.paper-detail-dialog::backdrop{background:#101828a8}
.paper-detail-header{position:sticky;top:0;z-index:1;display:flex;align-items:center;justify-content:space-between;
gap:12px;padding:12px 16px;background:#f8fafc;border-bottom:1px solid var(--line)}
.paper-detail-header h2{margin:0;overflow-wrap:anywhere}.paper-detail-content{padding:12px 16px;overflow-x:auto}
.paper-detail-content .trade-body{padding:0}.paper-detail-content table{min-width:600px}
.trade-body{padding:4px 15px 15px}.timeline{border-left:3px solid #bcc8d8;padding-left:15px;margin:10px 0}.timeline>div{margin:10px 0}
.paper-footer{max-width:1280px;margin:10px auto 30px;padding:0 18px;text-align:right}.up-link{display:inline-block;background:var(--nav);
color:#fff!important;padding:10px 14px;border-radius:9px;text-decoration:none;font-weight:800}
code{white-space:normal;overflow-wrap:anywhere}.legacy-shell{background:transparent}.legacy-shell>h1{margin-top:4px}
.legacy-shell table{width:100%!important;border-collapse:collapse!important}.legacy-shell th,.legacy-shell td{padding:9px!important;border-bottom:1px solid #e5e9f0!important}
@media(max-width:700px){#porota-canonical-nav{position:relative}.paper-page{padding:12px}.paper-table{font-size:.77rem}.paper-table th,.paper-table td{padding:6px}.system-layout{grid-template-columns:1fr}.system-nav{position:static}}
</style>"""

MODE_INFO = {
    "PRODUCTION_PAPER": ("MODO SIMULACIÓN PRODUCTIVA", "PPI Producción solo lectura; compras y ventas simuladas; órdenes reales: estado actual NO_VERIFICADO sin recibo externo vinculado."),
    "PENDING_CUSTODY_SEAL": ("BLOQUEADO — CUSTODIA PENDIENTE", "El sello físico del contenedor no está certificado; no interpretar el estado anterior como producción PAPER validada ni como autorización de órdenes."),
    "SANDBOX": ("MODO SANDBOX", "PPI Sandbox; únicamente operaciones del entorno de pruebas."),
    "PRODUCTION_REAL": ("ESTADO INVÁLIDO — PRODUCCIÓN REAL BLOQUEADA", "Por política permanente, Porota nunca puede enviar órdenes con dinero real."),
    "DETENIDO": ("PLATAFORMA DETENIDA", "Dashboard disponible; ningún motor de trading está activo."),
}


def _e(value):
    return html.escape(str(value if value not in (None, "") else "—"))


def _num(value, default=0.0):
    try: return float(value)
    except Exception: return default


def _money(value):
    try: return "$ " + _locale_number(value)
    except Exception: return "—"


def _amount(value, currency):
    labels = {"ARS": "ARS $", "USD": "USD", "USD_MEP": "USD MEP", "USD_CCL": "USD CCL"}
    try: return f"{labels.get(currency, currency)} {_locale_number(value)}"
    except Exception: return "—"


def _result_amount(value, currency, *, loss_magnitude=False):
    """Signed PAPER PnL, with neutral zero and no invented value on bad data."""
    try:
        amount = Decimal(str(value))
        if not amount.is_finite(): return "—"
    except (InvalidOperation, ValueError, TypeError):
        return "—"
    tone = "negative" if loss_magnitude and amount > 0 else "positive" if amount > 0 else "negative" if amount < 0 else "neutral"
    label = "Pérdida media" if loss_magnitude and amount > 0 else {
        "positive": "Resultado positivo", "negative": "Resultado negativo",
        "neutral": "Resultado neutro"}[tone]
    return (f"<span class='{tone}'><span class='paper-sr-only'>{label}: </span>"
            f"{_e(_amount(value, currency))}</span>")


def _result_card_state(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite(): return "gray"
    except (InvalidOperation, ValueError, TypeError):
        return "gray"
    return "green" if amount > 0 else "red" if amount < 0 else "gray"


def _locale_number(value, decimals=2):
    """Formato visual es-AR; SQLite/JSON conservan punto decimal canónico."""
    raw=f"{float(value):,.{decimals}f}"
    return raw.replace(",", "_").replace(".", ",").replace("_", ".")


def _local_time(value):
    if not value: return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=TZ)
        return parsed.astimezone(TZ).strftime("%d/%m/%Y %H:%M:%S")
    except Exception: return _e(value)


def _conn(path=None):
    c = sqlite3.connect(checked_path(path or DB_PATH).as_uri()+'?mode=ro', uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    try:
        identity_from_connection(c)
    except Exception:
        c.close()
        raise
    return c


def _rows(sql, params=(), path=None):
    try:
        with closing(_conn(path)) as c: return [dict(r) for r in c.execute(sql, params).fetchall()]
    except Exception: return []


def _table(name, path=None):
    try:
        with closing(_conn(path)) as c: return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())
    except Exception: return False


def truth_projection():
    """Single authority projection shared by every dashboard route."""
    return dashboard_truth_projection.build(_rows, _table)


def _effective_mode():
    """Resolver el modo desde evidencia viva, no desde un env congelado.

    El manifiesto es la fuente autoritativa. Si falta o es inválido, el estado
    persistido del observador permite mostrar la situación sin inventarla. El
    valor del contenedor queda expuesto como diagnóstico, nunca como verdad.
    """
    manifest = Path(DB_PATH).parents[1] / "operation_mode.json"
    mode = ""
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        mode = str(payload.get("mode") or "").upper()
    except (OSError, ValueError, TypeError):
        pass
    # The manager writes this restrictive transition before starting any
    # replacement dashboard. It must outrank the deprecated MODE test alias
    # and stale observer rows; otherwise a pending custody seal looks GREEN.
    if mode == "PENDING_CUSTODY_SEAL":
        return mode
    if MODE != CONFIGURED_MODE and MODE in MODE_INFO:
        return MODE
    if mode in MODE_INFO:
        return mode
    rows = _rows("SELECT mode FROM observer_state WHERE id=1") if _table("observer_state") else []
    observed = str((rows[0] if rows else {}).get("mode") or "").upper()
    return observed if observed in MODE_INFO else CONFIGURED_MODE


def _mode_mismatch():
    effective = _effective_mode()
    return effective != CONFIGURED_MODE, effective


def _spot_warning(state):
    return "" if state=="READY" else "<div class='paper-warning'>No se pudo conciliar el ledger spot. Cantidades y resultados no disponibles; no interpretar como cero.</div>"


def _spot_snapshot():
    """Cantidades/PnL consistentes; los parciales no multiplican el win rate."""
    try:
        with closing(_conn()) as c:
            c.execute('BEGIN')
            opened, realized = spot_ledger.positions_at(c)
            closed = [dict(r) for r in c.execute("SELECT * FROM paper_positions WHERE status='CLOSED' ORDER BY closed_at DESC")]
            for currency in {p['currency'] for p in realized}:
                pending_proceeds(None,datetime.now(TZ).isoformat(),currency,connection=c)
            return {'open':opened,'closed':closed,'realized':realized,'state':'READY'}
    except Exception:
        return {'open':[],'closed':[],'realized':[],'state':'UNAVAILABLE'}


def _caucion_snapshot():
    """Validar todo el ledger antes de paginar; no ejecuta ni migra."""
    try:
        with closing(_conn()) as c:
            c.execute('BEGIN')
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='paper_cauciones' AND type='table'").fetchone():
                return {'state':'MISSING_TABLE','positions':[]}
            rows = paper_caucion_economic_projection(
                c, c.execute('SELECT * FROM paper_cauciones ORDER BY julianday(opened_at) DESC').fetchall())
            return {'state':'READY','positions':rows}
    except ValueError:
        return {'state':'INVALID_LEDGER','positions':[]}
    except sqlite3.Error:
        return {'state':'UNAVAILABLE','positions':[]}


def _caucion_warning(state):
    return '' if state=='READY' else ("<div class='paper-warning'>Ledger de cauciones no disponible o inconsistente "
        f"({_e(state)}). Caja, patrimonio e importes de caución no confirmados; no interpretar como cero. "
        "Requiere conciliación, no se reparan registros automáticamente.</div>")


def _status(value):
    key = str(value or "").upper()
    css = "s-verde" if key in {"OK","VERDE","RUNNING","APPROVE","WIN","OPENED_SIMULATED","AVAILABLE","RUNTIME_READY","READY_PAPER","LIVE","CACHE_FRESH","ACTIVE_PAPER"} else \
          "s-rojo" if key in {"ERROR","ROJO","FAILED","LOSS","VETO","BLOCKED","DEGRADED"} else \
          "s-amarillo" if key in {"HOLD","PARTIAL","COOLDOWN","WAITING","AMARILLO","PENDIENTE","PAUSED_EXPLICIT","CACHE_STALE","SOURCE_UNAVAILABLE","ACTIVE_OBSERVE","OBSERVED_BLOCKED"} else "s-gris"
    return f"<span class='paper-status {css}'>{_e(key or 'GRIS')}</span>"


def _health_status(value):
    key = str(value or "GRIS").upper()
    if key == "PENDIENTE":
        return _status("PENDIENTE")
    if key in {"NO_APLICA", "NOT_APPLICABLE"}:
        return _status("NO_APLICA")
    normalized = "VERDE" if key in {"OK","SUCCESS","HEALTHY","VERDE"} else \
                 "ROJO" if key in {"ERROR","FAIL","FAILED","ROJO"} else \
                 "AMARILLO" if key in {"PARTIAL","DEGRADED","COOLDOWN","AMARILLO"} else "GRIS"
    return _status(normalized)


def _card(title, value, detail, state="gray", value_class=""):
    state = state if state in {"green","red","yellow","gray"} else "gray"
    visible_value = _locale_number(value, 0) if isinstance(value, int) and not isinstance(value, bool) else value
    return f"<div class='paper-card card-{state}'>{_e(title)}<br><b class='metric {value_class}'>{_e(visible_value)}</b><br><span class='paper-muted'>{_e(detail)}</span></div>"


def _real_orders_local_card(value):
    """Reuse the trader-terminal guard; SQLite zero is not a runtime receipt."""
    from rc6_trader_dashboard.shell import _real_order_receipt

    status, alert = _real_order_receipt({"real_orders_sent": value})
    return _card("Órdenes reales", status,
                 alert or "Lectura de BD local; no acredita órdenes reales externas ni runtime.",
                 "red" if alert else "yellow")


def _fresh(value, seconds=180):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=TZ)
        return (datetime.now(TZ) - parsed.astimezone(TZ)).total_seconds() <= seconds
    except Exception: return False


def mode_banner():
    mismatch, mode = _mode_mismatch()
    title, detail = MODE_INFO.get(mode, (f"MODO {mode}", "Estado operativo no reconocido."))
    if mode == "PRODUCTION_PAPER" and os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST":
        detail = ("IOL REST para lectura de mercado; compras y ventas simuladas; "
                  "órdenes reales: estado actual NO_VERIFICADO sin recibo externo vinculado.")
    dataset = (' Dataset PAPER v17 independiente: una migración verificada puede conservar catálogo e históricos; '
               'nunca traslada posiciones, saldos ni aprendizaje operativo.'
               if mode in {'PRODUCTION_PAPER', 'DETENIDO'} else '')
    refresh_text = (f"Actualización parcial: cada {REFRESH_SECONDS} s; pausable para lectura asistida."
                    if REFRESH_SECONDS else
                    "Actualización visual única y manual; no interrumpe la lectura por voz.")
    warning = (f" Configuración del contenedor={CONFIGURED_MODE}; manifiesto/runtime={mode}. "
               "Se muestra la verdad operativa y se requiere regenerar el env."
               if mismatch else "")
    return (f"<div id='porota-paper-mode'>{_e(title)}<small>{_e(detail)} "
            f"{refresh_text}{_e(dataset) if dataset else ''}{_e(warning)}</small></div>")


def _nav():
    return top_nav_html()


def _dedupe_refresh(content):
    content = re.sub(r"<meta[^>]+http-equiv=['\"]refresh['\"][^>]*>", "", content,
                     flags=re.I)
    content = re.sub(r"<(?:div|p)[^>]*>[^<]*Actualizado:.*?Próxima actualización:.*?</(?:div|p)>", "", content, flags=re.I|re.S)
    content = re.sub(r"<(?:div|p)[^>]*>[^<]*Próxima actualización:.*?</(?:div|p)>", "", content, flags=re.I|re.S)
    return content


def _document(title, body, refresh=REFRESH_SECONDS):
    interval = min(REFRESH_SECONDS, int(refresh or REFRESH_SECONDS)) if REFRESH_SECONDS else 0
    script = ""
    if interval:
        script = f"""<script>(function(){{
        const seconds={interval};
        const toggle=document.getElementById('porota-auto-refresh-toggle');
        const status=document.getElementById('porota-auto-refresh-status');
        const pauseKey='porota-auto-refresh-paused';
        let saved=null;
        try{{saved=sessionStorage.getItem(pauseKey)}}catch(_error){{}}
        const reducedMotion=window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
        let paused=saved==='1' || (saved===null && !!reducedMotion);
        let refreshUnknown=false;
        function showPauseState(){{
          if(toggle){{
            toggle.setAttribute('aria-pressed',String(paused));
            toggle.textContent=paused?'Reanudar actualización automática':'Pausar actualización automática';
          }}
          const message=refreshUnknown
            ?'NO_VERIFICADO: no fue posible renovar la vista. Use Actualizar página para reintentar.'
            :paused
              ?'Vista pausada para lectura; el aviso de modo sigue actualizándose.'
              :'Vista con actualización automática; puede pausarla por voz.';
          if(status&&status.textContent!==message)status.textContent=message;
        }}
        function failClosedRefresh(){{
          refreshUnknown=true;
          let banner=document.querySelector('#porota-paper-mode');
          if(!banner){{
            // Re-establish the stable, outside-main alarm if another script
            // removed it; never treat a partial page as proof without it.
            banner=document.createElement('div');
            banner.id="porota-paper-mode";
            const controls=document.querySelector('.paper-actions');
            if(controls)controls.before(banner);
            else document.body.prepend(banner);
          }}
          const warning='<strong role="alert">NO_VERIFICADO: no se pudo confirmar la actualización.</strong>'+
            '<small>El estado mostrado anteriormente puede estar vencido. '+
            'No interpretar colores anteriores como evidencia actual; reintente con Actualizar página.</small>';
          if(banner&&banner.innerHTML!==warning)banner.innerHTML=warning;
          showPauseState();
        }}
        function readingMain(){{
          const active=document.activeElement;
          const current=document.querySelector('main.paper-page');
          const external=active?.id==='porota-auto-refresh-toggle' || active?.id==='actualizar-pagina';
          const interactive=!external && (
            active?.matches('a,button,input,select,textarea,summary') ||
            active?.closest('.trade-body,.porota-progressive-controls,.compact-pager'));
          const selection=window.getSelection?.()?.toString().trim();
          return !!selection || !!interactive || !!(current&&current.contains(active));
        }}
        function pauseOnInteraction(event){{
          const current=document.querySelector('main.paper-page');
          if(event.type==='selectionchange'){{
            if(!window.getSelection?.()?.toString().trim()) return;
          }}else if(!current?.contains(event.target)) return;
          if(!paused){{paused=true;showPauseState();}}
        }}
        ['focusin','pointerdown','keydown','selectionchange'].forEach(name=>
          document.addEventListener(name,pauseOnInteraction,{{passive:true}}));
        toggle?.addEventListener('click',()=>{{
          paused=!paused;
          try{{sessionStorage.setItem(pauseKey,paused?'1':'0')}}catch(_error){{}}
          showPauseState();
        }});
        showPauseState();
        let latestRefresh=0;
        async function refreshPorota(force=false){{
          if(document.hidden) return;
          const request=++latestRefresh;
          const active=document.activeElement;
          const opened=[...document.querySelectorAll('details.paper-trade[open]')]
            .map(x=>x.querySelector('[data-trade-id]')?.dataset.tradeId).filter(Boolean);
          const y=window.scrollY;
          const activeId=active?.id || '';
          try{{
            const response=await fetch(location.href,{{headers:{{'X-Porota-Partial':'1'}},cache:'no-store'}});
            if(request!==latestRefresh) return; // ignore stale out-of-order receipt
            if(!response.ok){{failClosedRefresh();return;}}
            const html=await response.text();
            if(request!==latestRefresh) return;
            const parsed=new DOMParser().parseFromString(html,'text/html');
            const next=parsed.querySelector('main.paper-page');
            const current=document.querySelector('main.paper-page');
            const banner=parsed.querySelector('#porota-paper-mode');
            // A login page, malformed partial or missing safety banner is NOT
            // a successful refresh even when HTTP says 200.
            if(!next||!current||!banner||!banner.innerHTML.trim()){{
              failClosedRefresh();return;
            }}
            const currentBanner=document.querySelector('#porota-paper-mode');
            if(!currentBanner){{failClosedRefresh();return;}}
            refreshUnknown=false;
            if(currentBanner.innerHTML!==banner.innerHTML)
              currentBanner.innerHTML=banner.innerHTML;
            showPauseState();
            // A fresh safety banner still arrives while the reading view is held.
            // Recheck after await: voice/touch selection can start during fetch.
            if(!force && (document.querySelector('dialog[open]') || readingMain())){{
              paused=true;
              showPauseState();
            }}
            if(next&&current&&(force||!paused)){{
              current.replaceWith(next);
              window.porotaDecorateDetails?.();
              opened.forEach(id=>{{
                const node=[...document.querySelectorAll('details.paper-trade')]
                  .find(x=>x.querySelector(`[data-trade-id="${{CSS.escape(id)}}"]`));
                if(node)node.open=true;
              }});
              window.scrollTo(0,y);
              if(activeId){{
                const replacement=document.getElementById(activeId);
                if(replacement) replacement.focus({{preventScroll:true}});
              }}
            }}
          }}catch(_error){{if(request===latestRefresh)failClosedRefresh();}}
        }}
        window.setInterval(refreshPorota,seconds*1000);
        window.refreshPorota=refreshPorota;
        }})();</script>"""
    controls = ("<div class='paper-actions'><a class='paper-action' "
                "href='javascript:window.refreshPorota?window.refreshPorota(true):location.reload()' id='actualizar-pagina'>"
                "🔄 Actualizar página</a>"
                + ("<button type='button' class='paper-action' id='porota-auto-refresh-toggle' "
                   "aria-pressed='false' aria-controls='porota-main-content'>Pausar actualización automática</button>"
                   "<span id='porota-auto-refresh-status' role='status' aria-live='polite' "
                   "aria-atomic='true' class='paper-sr-only'></span>" if interval else "") + "</div>")
    detail_popup = """<script>(function(){
      const dialog=document.createElement('dialog');
      dialog.className='paper-detail-dialog';
      dialog.setAttribute('aria-labelledby','paper-detail-title');
      dialog.innerHTML='<div class="paper-detail-header"><h2 id="paper-detail-title"></h2>'+
        '<button type="button" class="paper-action" aria-label="Cerrar detalle">Cerrar</button></div>'+
        '<div class="paper-detail-content"></div>';
      document.body.append(dialog);
      const content=dialog.querySelector('.paper-detail-content');
      const title=dialog.querySelector('#paper-detail-title');
      const close=dialog.querySelector('button');
      let origin=null, trigger=null, moved=[];
      window.porotaDecorateDetails=()=>document.querySelectorAll(
        '.paper-page details>summary'
      ).forEach(summary=>summary.setAttribute('aria-haspopup','dialog'));
      window.porotaDecorateDetails();
      document.addEventListener('click',function(event){
        const summary=event.target.closest('summary');
        const details=summary?.parentElement;
        if(!details || details.tagName!=='DETAILS' || !details.closest('.paper-page') ||
           typeof dialog.showModal!=='function') return;
        event.preventDefault();
        if(dialog.open) return;
        origin=details; trigger=summary;
        moved=[...details.children].filter(node=>node!==summary);
        title.textContent=summary.textContent.trim();
        content.append(...moved);
        details.open=false;
        dialog.showModal();
        close.focus();
      });
      close.addEventListener('click',()=>dialog.close());
      dialog.addEventListener('click',event=>{if(event.target===dialog) dialog.close()});
      dialog.addEventListener('close',()=>{
        if(origin) origin.append(...moved);
        content.replaceChildren();
        trigger?.focus({preventScroll:true});
        origin=null;trigger=null;moved=[];
      });
    })();</script>"""
    return ("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{_e(title)}</title>{THEME}{RESPONSIVE_CSS}{COMPACT_CSS}{TABLE_A11Y_CSS}</head><body id='top'>{_nav()}{mode_banner()}{controls}"
            f"<main id='porota-main-content' class='paper-page'>{body}</main><footer class='paper-footer'><a class='up-link' href='#top'>↑ Ir al principio</a></footer>{script}{detail_popup}{TABLE_A11Y_SCRIPT}</body></html>")


def _canonicalize(content, path=""):
    if not content: return content
    if (content.count("id='porota-canonical-nav'")==1 and
        content.count("id='porota-paper-mode'")==1 and
        content.count("id='porota-paper-theme'")==1 and
        content.count("class='paper-footer'")==1):
        return content
    content = _dedupe_refresh(content)
    content = re.sub(r"<nav[^>]+id=['\"](?:porota-top-nav|porota-canonical-nav)['\"][^>]*>.*?</nav>", "", content, flags=re.I|re.S)
    content = re.sub(r"<div[^>]+class=['\"]nav['\"][^>]*>.*?</div>", "", content, flags=re.I|re.S)
    content = re.sub(r"<div[^>]+id=['\"]porota-paper-mode['\"][^>]*>.*?</div>", "", content, flags=re.I|re.S)
    content = re.sub(r"<style[^>]+id=['\"]porota-paper-theme['\"][^>]*>.*?</style>", "", content, flags=re.I|re.S)
    known = ("/vivo","/testing","/salud","/historicos","/aprendizaje","/telegram","/sre","/dashboard/logs","/config")
    def strip(block):
        return "" if sum(f"href='{route}" in block.group(0) or f'href="{route}' in block.group(0) for route in known) >= 3 else block.group(0)
    content = re.sub(r"<(?:p|div)[^>]*>.*?</(?:p|div)>", strip, content, flags=re.I|re.S)
    content = re.sub(r"</head>", THEME + "</head>", content, count=1, flags=re.I)
    body, closing = re.search(r"<body[^>]*>", content, flags=re.I), re.search(r"</body>", content, flags=re.I)
    if body and closing:
        inner = content[body.end():closing.start()]
        if "id='porota-legacy-shell'" not in inner:
            inner = f"<main id='porota-legacy-shell' class='paper-page legacy-shell'>{inner}</main>"
        content = content[:body.end()] + _nav() + mode_banner() + inner + "<footer class='paper-footer'><a class='up-link' href='#top'>↑ Ir al principio</a></footer>" + content[closing.start():]
    return content


def snapshot(*, include_quotes=True):
    state = (_rows("SELECT * FROM observer_state WHERE id=1") or [{"mode":_effective_mode(),"process_state":"STOPPED","session_state":"UNKNOWN","ppi_auth":"NOT_ATTEMPTED","real_orders_sent":0,"detail":"Observador todavía no iniciado."}])[0]
    # Quotes are a compatibility surface for explicit snapshot callers only.
    # Dashboard pages and the public operational-state API do not consume them,
    # so they must not scan/materialize the whole universe on every request.
    quotes = []
    if include_quotes:
        identity_extra = ",currency,market" if any(r["name"] == "currency" for r in _rows("PRAGMA table_info(market_snapshots)")) else ""
        quotes = _rows(f"""SELECT s.* FROM market_snapshots s JOIN
          (SELECT symbol,asset_class,settlement,MAX(id) id FROM market_snapshots
           GROUP BY symbol,asset_class,settlement{identity_extra}) x ON x.id=s.id
          ORDER BY s.symbol,s.asset_class,s.settlement""")
    spot = _spot_snapshot()
    opened, closed = spot['open'],spot['closed']
    decisions = _rows("SELECT * FROM paper_decisions ORDER BY id DESC LIMIT 100")
    equity = (_rows("SELECT * FROM paper_equity ORDER BY id DESC LIMIT 1") or [{}])[0]
    learning = (_rows("SELECT COUNT(*) total,SUM(CASE WHEN label_timestamp IS NOT NULL THEN 1 ELSE 0 END) labeled FROM paper_learning_samples") or [{}])[0]
    caucion_data = _caucion_snapshot()
    cauciones = caucion_data['positions'][:500]
    balances = _rows("""SELECT e.* FROM paper_equity_by_currency e JOIN
      (SELECT currency,MAX(id) id FROM paper_equity_by_currency GROUP BY currency) latest ON latest.id=e.id
      ORDER BY e.currency""") if _table("paper_equity_by_currency") else []
    if spot['state']!='READY' or caucion_data['state']!='READY':
        # No publicar una cifra anterior como si siguiera conciliada.
        balances, equity = [], {}
    supervisor = (_rows("SELECT * FROM paper_supervisor_state WHERE id=1") or [{}])[0] if _table("paper_supervisor_state") else {}
    exit_reader = (_rows("SELECT * FROM paper_exit_reader_state WHERE id=1") or [{}])[0] if _table("paper_exit_reader_state") else {}
    exits = _rows("SELECT * FROM paper_exit_intents") if _table("paper_exit_intents") else []
    valuation_quality = _rows("SELECT * FROM paper_valuation_quality") if _table("paper_valuation_quality") else []
    return {"state":state,"quotes":quotes,"open":opened,"closed":closed,"realized":spot['realized'],"spot_state":spot['state'],"decisions":decisions,"equity":equity,"learning":learning,"cauciones":cauciones,"balances_by_currency":balances,
            "caucion_state":caucion_data['state'],"exit_supervisor":supervisor,"exit_reader":exit_reader,"exit_intents":exits,"valuation_quality":valuation_quality,
            "daily_risk":_rows('SELECT * FROM paper_daily_risk ORDER BY day DESC,currency LIMIT 16') if _table('paper_daily_risk') else [],
            "notification_worker":(_rows('SELECT * FROM paper_notification_worker WHERE id=1') or [{}])[0] if _table('paper_notification_worker') else {},
            "notification_counts":_rows('SELECT state,COUNT(*) total FROM paper_notification_outbox GROUP BY state') if _table('paper_notification_outbox') else []}


def _observer_state_snapshot():
    return (_rows("SELECT * FROM observer_state WHERE id=1") or [{
        "mode": _effective_mode(), "process_state": "STOPPED", "session_state": "UNKNOWN",
        "ppi_auth": "NOT_ATTEMPTED", "real_orders_sent": 0,
        "detail": "Observador todavía no iniciado."
    }])[0]


def _live_session_snapshot(*, closed_offset=0, limit=10):
    """Bounded live-session projection; never materializes the full PAPER history."""
    limit=max(1,min(10,int(limit)))
    closed_offset=max(0,int(closed_offset))
    state=_observer_state_snapshot()
    positions=(_rows("SELECT * FROM paper_positions WHERE upper(status)='OPEN' ORDER BY opened_at")
               if _table("paper_positions") else [])
    closed,closed_total,close_counts=[],0,Counter()
    if _table("paper_positions"):
        day_sql="date(datetime(closed_at,'-3 hours'))=date(datetime('now','-3 hours'))"
        closed_total=int((_rows(
            f"SELECT COUNT(*) n FROM paper_positions WHERE upper(status)='CLOSED' AND {day_sql}"
        ) or [{"n":0}])[0]["n"] or 0)
        closed=_rows(
            f"""SELECT * FROM paper_positions
                WHERE upper(status)='CLOSED' AND {day_sql}
                ORDER BY closed_at DESC LIMIT ? OFFSET ?""",
            (limit,closed_offset))
        close_counts=Counter({
            str(row.get("close_reason") or "SIN_MOTIVO"): int(row.get("n") or 0)
            for row in _rows(
                f"""SELECT COALESCE(close_reason,'SIN_MOTIVO') close_reason,COUNT(*) n
                    FROM paper_positions
                    WHERE upper(status)='CLOSED' AND {day_sql}
                    GROUP BY COALESCE(close_reason,'SIN_MOTIVO')"""
            )
        })
    exit_intents=[]
    paper_ids=[row.get("paper_id") for row in positions if row.get("paper_id")]
    if paper_ids and _table("paper_exit_intents"):
        marks=",".join("?" for _ in paper_ids)
        exit_intents=_rows(
            f"SELECT * FROM paper_exit_intents WHERE paper_id IN ({marks})",
            tuple(paper_ids))
    return {
        "state":state, "open":positions, "closed":closed,
        "closed_total":closed_total, "close_counts":close_counts,
        "exit_intents":exit_intents,
    }


def _daily_risk_panel():
    rows = snapshot(include_quotes=False)['daily_risk']
    today = datetime.now(TZ).date().isoformat()
    soft_pct = Decimal(os.getenv("PAPER_DAILY_SOFT_STOP_PCT", "1.5"))
    current = [r for r in rows if r['day']==today]
    items = []
    for r in current:
        state = r['state']
        try:
            age = (datetime.now(TZ)-datetime.fromisoformat(r['evaluated_at'])).total_seconds()
            if not 0 <= age <= 20 and state!='LATCHED':
                state = 'STALE'
        except (ValueError,TypeError):
            state = 'UNKNOWN'
        try:
            soft_budget = Decimal(r['baseline_equity']) * soft_pct / 100
            soft_state = ("ALCANZADO — sin nuevas aperturas"
                          if r['daily_pnl'] is not None and Decimal(r['daily_pnl']) <= -soft_budget
                          else "DISPONIBLE")
            soft_text = f"{_locale_number(soft_budget)} ({_locale_number(soft_pct)}%) · {soft_state}"
        except (InvalidOperation, TypeError, ValueError):
            soft_text = f"Sin base ({soft_pct}%)"
        items.append(f"<tr><td>{_e(r['currency'])}</td><td>{_e(state)}</td>"
            f"<td>{_amount(r['baseline_equity'], r['currency']) if r['baseline_equity'] is not None else 'Sin base'}</td><td>{_result_amount(r['daily_pnl'], r['currency']) if r['daily_pnl'] is not None else 'Sin valuación'}</td>"
            f"<td>{_e(soft_text)}</td><td>{_amount(r['loss_budget'], r['currency']) if r['loss_budget'] is not None else '—'} ({_e(_locale_number(r['limit_pct']) if r['limit_pct'] is not None else 's/d')}%)</td>"
            f"<td>{_e(r['detail'])}</td></tr>")
    return ("<div class='paper-card'><h2>Corte diario por moneda</h2>"
            "<p>El freno blando suspende aperturas sin liquidar; el límite duro crea salidas y sobrevive reinicios. No mezcla monedas ni libera cauciones antes del vencimiento. "
            "Sin base o cotizaciones confiables se suspenden nuevas entradas; las salidas continúan.</p>"
            "<table class='paper-table'><tr><th>Moneda</th><th>Estado</th><th>Base</th><th>PnL neto diario</th>"
            "<th>Freno de aperturas</th><th>Corte duro</th><th>Detalle</th></tr>"+(''.join(items) or
            "<tr><td colspan='7'>Sin evaluación del día actual; no asumir habilitación.</td></tr>")+"</table></div>")


def _exit_supervision_panel():
    data = snapshot(include_quotes=False)
    health = data["exit_supervisor"]
    # Sólo lectura: abrir el panel no crea bases, migra ni ejecuta supervisión.
    state = health.get("state", "NOT_STARTED")
    try:
        age = (datetime.now(TZ) - datetime.fromisoformat(health["heartbeat_at"])).total_seconds()
        if not 0 <= age <= 20:
            state = "STALE"
    except (KeyError, ValueError, TypeError):
        state = "UNKNOWN"
    reader = data["exit_reader"]
    reader_state = reader.get("state","NOT_STARTED")
    try:
        age = (datetime.now(TZ) - datetime.fromisoformat(reader["heartbeat_at"])).total_seconds()
        if not 0 <= age <= 20:
            reader_state = "STALE"
    except (KeyError, ValueError, TypeError):
        reader_state = "UNKNOWN"
    intents = {r["paper_id"]:r for r in data["exit_intents"]}
    rows = []
    for p in data["open"]:
        r = intents.get(p["paper_id"],{})
        rows.append(f"<tr><td>{_e(p['symbol'])} · {_e(p.get('currency','ARS'))}</td>"
                    f"<td>{_e(r.get('state','AWAITING_SUPERVISION'))}</td><td>{_e(r.get('cause') or '—')}</td>"
                    f"<td>{_local_time(r.get('due_at'))}</td><td>{_e(r.get('blocked_reason','Pendiente de revisión'))}</td>"
                    f"<td>{_local_time(r.get('supervised_at'))}</td></tr>")
    return ("<div class='paper-card'><h2>Supervisión de salidas</h2>"
            f"<p>Reloj independiente: <b>{_e(state)}</b> · último pulso: {_local_time(health.get('heartbeat_at'))}</p>"
            f"<p>Lector de salidas: <b>{_e(reader_state)}</b> · último pulso: {_local_time(reader.get('heartbeat_at'))}</p>"
            "<p>Una salida decidida no equivale a una venta. Sin libro fresco, liquidez o sesión habilitada, sigue pendiente. "
            "No se ejecuta con precios viejos ni fuera de la ventana paper. El estado STALE bloquea nuevas entradas.</p>"
            "<table class='paper-table'><tr><th>Instrumento</th><th>Estado de salida</th><th>Causa</th>"
            "<th>Decidida</th><th>Detalle</th><th>Supervisada</th></tr>" + ("".join(rows) or
            "<tr><td colspan='6'>Sin posiciones de compraventa abiertas.</td></tr>") + "</table></div>")


_ALLOCATION_REASONS = {
    'CANDIDATE_SELECTED':'Oferta elegida por el criterio configurado',
    'NO_ELIGIBLE_OFFER':'Ninguna oferta cumple las condiciones',
    'POLICY_NOT_KNOWN':'La política aún no estaba disponible al decidir',
    'OUTSIDE_CONFIRMED_SESSION':'Fuera de la sesión indicada en la política',
    'DAILY_RISK_NOT_CONFIGURED':'Falta configurar el corte diario',
    'DAILY_RISK_CURRENCY_MISMATCH':'El riesgo diario corresponde a otra moneda',
    'DAILY_RISK_PROJECTED_LOSS':'Los costos comprometidos alcanzarían el corte diario',
    'OTHER_CURRENCY':'Moneda o plaza distinta de la caja elegida',
    'CONFLICTING_BOOK_OR_BUDGET':'Libro o presupuesto contradictorio',
    'CAUCION_CONFLICTING_BOOK':'El libro contradice la fotografía ya utilizada',
    'CAUCION_OLDER_BOOK':'Libro anterior a otro ya utilizado',
    'UNKNOWN_CONTRACT_SOURCE':'Falta la fuente del contrato',
    'QUOTE_STALE_OR_FUTURE':'Cotización vencida o posterior a la decisión',
    'START_DATE_MISMATCH':'Fecha de inicio incompatible',
    'MATURITY_OUTSIDE_LIQUIDITY_WINDOW':'Vencimiento fuera del plazo permitido',
    'EXPLICIT_COST_BUDGET_REQUIRED':'Falta presupuesto completo para el capital exacto',
    'PRINCIPAL_CAP':'Supera el tope de capital por colocación',
    'DEPTH_EXHAUSTED':'Profundidad disponible insuficiente',
    'CASH_RESERVE_OR_FRACTION':'Excede la fracción disponible después de la reserva',
    'NET_PROFIT_TOO_LOW':'Beneficio neto insuficiente',
}


def _allocation_reason(code):
    if code in _ALLOCATION_REASONS:
        return _ALLOCATION_REASONS[code]
    if code.startswith('DAILY_RISK_'):
        return 'Corte diario no habilitado: '+code.removeprefix('DAILY_RISK_')
    return code


def _caucion_allocations_panel():
    data = allocation_history(DB_PATH, require_workspace=True)
    states = {'MISSING_DATABASE':'Base no disponible; no asumir ausencia de decisiones',
        'MISSING_TABLE':'Historial de asignación aún no disponible en esta base',
        'READ_ERROR':'No se pudo leer el historial; requiere revisión',
        'EMPTY':'Sin decisiones de asignación registradas', 'EMPTY_PAGE':'Página sin registros',
        'PARTIAL':'Hay registros inconsistentes en esta página; revisar',
        'READABLE':'Historial legible; concordancia interna de esta página'}
    cards = []
    for record in data['records']:
        label = f"Solicitud {_e(record['request_id'])} · {_local_time(record['evaluated_at'])}"
        if record['state'] != 'CONSISTENT':
            cards.append(f"<div class='paper-warning'><b>{label} · Registro inconsistente</b>"
                         f"<p>No se muestran importes ni se confirma una colocación: {_e(record['issue'])}</p></div>")
            continue
        decision = record['decision']
        policy, selected = decision['manifest']['policy'], decision['selected']
        metric = ('Mayor beneficio neto del contrato' if policy['ranking'] == 'NET_PROFIT'
                  else 'Vencimiento más próximo; luego mayor retorno neto por día' if policy['ranking']=='EARLIEST_MATURITY_NET_RETURN'
                  else 'Mayor retorno neto por día sobre el débito inicial')
        offers = {fingerprint(o):o for o in decision['manifest']['offers']}
        rows = []
        for candidate in decision['candidates']:
            offer = offers[candidate['candidate_id']]
            chosen = selected is not None and candidate['candidate_id'] == selected['candidate_id']
            reason = ('Elegida' if chosen else 'Elegible; no elegida por criterio o desempate'
                      if candidate['code'] == 'ELIGIBLE' else _allocation_reason(candidate['code']))
            rows.append(f"<tr><td>{_e(offer['instrument_id'])}<br>"
                f"Cotizada: {_local_time(offer['quoted_at'])}<br>Vence: {_local_time(offer['maturity_at'])}</td>"
                f"<td>{_e(offer['currency'])}</td><td>{_e(offer['fee_quote_principal'])}</td>"
                f"<td>{_e(candidate.get('fees', offer['quoted_total_fees']))} · {_e(offer['fee_payment'])}</td>"
                f"<td>{_e(candidate.get('net_profit'))}</td><td>{_e(candidate.get('net_return_per_day'))}</td>"
                f"<td>{_e(reason)}</td></tr>")
        placement = record['placement']
        restated = placement is not None and placement.get('fee_evidence_scope') == 'PUBLIC_MODEL_PAPER_ONLY_ACCOUNT_UNVERIFIED'
        placement_text = ('Sin colocación para esta solicitud' if placement is None else
            f"Registro {_e(placement['paper_id'])} · Estado guardado: {_e(placement['status'])} · "
            f"Acreditación simulada: {_local_time(placement['settled_at'])}")
        selected_text = ('Sin inversión' if selected is None else
            f"Capital colocado: {_e(selected['principal'])} · Débito inicial: {_e(selected['cash_debit'])} · "
            + (f"Costo original modelado: {_e(placement['original_total_fees'])} · "
             f"Costo público PAPER revisado: {_e(placement['effective_total_fees'])} · "
             f"Neto PAPER revisado: {_e(placement['effective_net_profit'])} · "
             "Costo de la cuenta PPI: NO VERIFICADO; no habilita operar."
             if restated else f"Neto estimado al vencimiento: {_e(selected['net_profit'])}"))
        historical_note = ("<p class='paper-warning'>Decisión histórica preservada. Los presupuestos y "
                           "resultados de la tabla corresponden al modelo original del día de la decisión; "
                           "el resultado PAPER revisado figura arriba. Costos de la cuenta: NO VERIFICADOS.</p>"
                           if restated else "")
        cards.append(f"<details class='paper-trade'><summary>{label} · {_e(decision['currency'])} · "
            f"{'Colocación simulada registrada' if selected else 'Abstención'}</summary><div class='trade-body'>"
            f"<p>{_e(_allocation_reason(decision['code']))}. {selected_text}</p><p>{placement_text}</p>"
            + historical_note +
            f"<p>Criterio: {_e(metric)}. Desempate: menor plazo, menor débito, identificador de oferta.</p>"
            f"<p>Caja liquidada evaluada: {_e(decision['cash'])} {_e(decision['currency'])} · "
            f"Reserva: {_e(policy['reserve_cash'])} · Fracción por solicitud (0–1): {_e(policy['maximum_cash_fraction'])} · "
            f"Presupuesto de débito: {_e(decision['cash_budget'])} · Tope de capital por colocación: {_e(policy['maximum_principal'])}</p>"
            f"<p>Liquidez requerida: {_local_time(policy['liquidity_deadline'])} · Participación efectiva (0–1): {_e(decision['participation'])} · "
            f"Antigüedad máxima: {_e(policy['maximum_quote_age_seconds'])} s · Neto mínimo: {_e(policy['minimum_net_profit'])}</p>"
            f"<p>Política: {_e(decision['policy_version'])} · Congelada: {_local_time(policy['frozen_at'])} · "
            f"Sesión: {_local_time(policy['session_open_at'])} a {_local_time(policy['session_close_at'])} · Fuente: {_e(policy['session_source'])}</p>"
            "<p>Costos: UPFRONT al inicio; MATURITY al vencimiento. Retorno diario expresado como fracción, "
            "sin suponer reinversión. Elegibles muestran el costo redondeado del simulador; descartadas, "
            "el presupuesto aportado. Un guion indica cálculo no habilitado, no beneficio cero.</p>"
            "<table class='paper-table'><tr><th>Oferta / fechas</th><th>Moneda</th><th>Capital presupuestado</th>"
            "<th>Costo total / pago</th><th>Neto estimado</th><th>Retorno neto diario</th><th>Resultado</th></tr>"
            + (''.join(rows) or "<tr><td colspan='7'>No se aportaron ofertas.</td></tr>") + "</table></div></details>")
    return ("<section class='paper-card' id='caucion-allocations'><h2>Decisiones de caución</h2>"
        "<p>Historial de simulación: sólo colocadoras con saldo liquidado de la misma moneda. "
        "La caja y los presupuestos corresponden al momento de decidir; no son el saldo actual. "
        "No certifica datos de PPI ni habilita operaciones reales. La selección automática todavía no está conectada.</p>"
        f"<p><b>{_e(states[data['state']])}</b> · Mostrando {len(data['records'])} de {_e(data['total'])} decisiones.</p>"
        "<p><a href='/api/paper/caucion-allocations?limit=100'>Ver historial JSON (hasta 100; admite offset)</a></p>"
        + ''.join(cards) + "</section>")


def _cauciones_panel():
    data = _caucion_snapshot()
    if data['state']!='READY':
        return "<div class='paper-card'><h2>Cauciones colocadoras</h2>"+_caucion_warning(data['state'])+'</div>'
    positions = data['positions'][:100]
    rows = "".join(
        f"<tr><td>{_e(p['instrument_id'])}</td><td>{_e(p['currency'])}</td>"
        f"<td>{_e(p['principal'])}</td><td>{_e(p['annual_rate_fraction'])}</td>"
        f"<td>{p['interest_days']}</td><td>{_local_time(p['maturity_at'])}</td>"
        f"<td>{_e(p['gross_interest'])}</td><td>{_e(p['total_fees'])}</td>"
        f"<td>{_e(p.get('fee_evidence_scope') or 'NO_VERIFICADO')}</td>"
        f"<td>{_status(p['status'])}</td></tr>" for p in positions
    ) or "<tr><td colspan='10'>Sin colocaciones simuladas. El alta requiere términos y cotización validados.</td></tr>"
    return ("<div class='paper-card'><h2>Cauciones colocadoras</h2>"
            "<p>Capital inmovilizado hasta el vencimiento. ARS, USD, MEP y CCL mantienen cajas separadas. "
            "Sin stop ni venta intradiaria. La tasa se muestra como fracción anual: 0,30 equivale a 30%.</p>"
            "<p class='paper-muted'>Vencimientos y acreditaciones son simulados; no confirman movimientos en PPI. "
            "PUBLIC_MODEL_PAPER_ONLY_ACCOUNT_UNVERIFIED no certifica comisiones reales de PPI.</p>"
            "<table class='paper-table'><tr><th>Contrato</th><th>Moneda</th><th>Capital</th>"
            "<th>TNA (fracción)</th><th>Días corridos</th><th>Vencimiento</th>"
            "<th>Interés bruto</th><th>Costos totales</th><th>Autoridad del costo</th><th>Estado</th></tr>" + rows + "</table></div>")


def _trade_metrics(closed):
    pnl = sum(_num(p.get("net_pnl")) for p in closed if p.get("currency", "ARS") == "ARS")
    wins = sum(1 for p in closed if _num(p.get("net_pnl")) > 0)
    return pnl, wins, (wins / len(closed) * 100 if closed else None)


def _balances_panel():
    data = snapshot(include_quotes=False)
    if data['caucion_state']!='READY' or data['spot_state']!='READY':
        return ("<div class='paper-card'><h2>Caja y patrimonio por moneda</h2>"
                +_spot_warning(data['spot_state'])+_caucion_warning(data['caucion_state'])+'</div>')
    balances = data["balances_by_currency"]
    quality = {r['currency']:r for r in data["valuation_quality"]}
    today = datetime.now(TZ).date()
    realized_today = {}
    for position in data.get("closed", []):
        try:
            if aware_datetime(position.get("closed_at")).astimezone(TZ).date() == today:
                currency = position.get("currency", "ARS")
                realized_today[currency] = (realized_today.get(currency, Decimal("0"))
                                            + Decimal(str(position.get("net_pnl") or "0")))
        except (InvalidOperation, ValueError, TypeError):
            continue
    rows = "".join(f"<tr><td>{_e(r['currency'])}</td><td>{_amount(r['cash'], r['currency'])}</td>"
                   f"<td>{_amount(r['pending_proceeds'], r['currency'])}</td><td>{_amount(r['caucion_principal'], r['currency'])}</td>"
                   f"<td>{_result_amount(realized_today.get(r['currency'],0), r['currency'])}</td>"
                   f"<td>{_result_amount(r['realized_pnl'], r['currency'])}</td><td>{_amount(r['equity'], r['currency'])}</td>"
                   f"<td>{_e(quality.get(r['currency'],{}).get('state','UNKNOWN'))} · "
                   f"{_local_time(quality.get(r['currency'],{}).get('measured_at'))}</td></tr>" for r in balances)
    rows = rows or "<tr><td colspan='8'>Pendiente de la primera valuación por moneda.</td></tr>"
    return ("<div class='paper-card'><h2>Caja y patrimonio por moneda</h2>"
            "<p>Sin conversión automática: pesos, dólar billete/MEP, divisa/CCL y USD sin plaza "
            "no se suman ni se prestan saldo entre sí. Sólo cauciones colocadoras; sin financiación.</p>"
            "<table class='paper-table'><tr><th>Moneda/plaza</th><th>Disponible</th>"
            "<th>Ventas pendientes de liquidación</th><th>Capital caucionado</th>"
            "<th>PnL realizado hoy</th><th>PnL realizado acumulado</th>"
            "<th>Patrimonio estimado</th><th>Valuación</th></tr>" + rows + "</table>"
            "<p class='paper-muted'>Una venta A-24HS ya ejecutada permanece como crédito pendiente; "
            "no es una orden de venta abierta. HF6 mostrará por separado el horizonte diario y el acumulado.</p>"
            "<p>STALE_MARKS conserva la última marca válida (o costo inicial sin marca); no es una valuación vigente.</p></div>")


def _report_state(family):
    for path in (Path(f"data/informe_api_{family}.json"), Path(f"data/informe_apis_{family}.json"), Path("data/informe_apis.json")):
        try:
            if not path.exists(): continue
            data = json.loads(path.read_text(encoding="utf-8")); values=[]
            def walk(node):
                if isinstance(node,dict):
                    for k,v in node.items():
                        if str(k).lower() in {"ok","status","state","estado","result","resultado"} and v is not None: values.append(str(v).upper())
                        walk(v)
                elif isinstance(node,list):
                    for v in node: walk(v)
            walk(data); modified=datetime.fromtimestamp(path.stat().st_mtime,TZ).isoformat()
            bad=any(v in {"ERROR","FAILED","FAIL","FALLA","ROJO","FALSE"} for v in values)
            good=any(v in {"OK","SUCCESS","CORRECTO","VERDE","TRUE","HEALTHY"} for v in values)
            return ("ROJO" if bad else "VERDE" if good else "GRIS", f"Informe persistido: {path.name}", modified, modified if good else None)
        except Exception: pass
    return "GRIS", "Sin verificación persistida.", None, None


def _mode_applies(component_mode):
    label = str(component_mode or "").upper()
    mode = _effective_mode()
    if label == "TODOS":
        return True
    if mode == "PRODUCTION_PAPER":
        return "SIMULACIÓN" in label
    if mode == "SANDBOX":
        return "SANDBOX" in label
    return False


def _effective_health_state(raw_state, *, present, applicable):
    if not applicable:
        return "NO_APLICA"
    key = str(raw_state or "").upper()
    if key in {"NO_APLICA", "NOT_APPLICABLE", "DISABLED"}:
        return "NO_APLICA"
    if not present or key in {"", "GRIS", "UNKNOWN", "NOT_ATTEMPTED", "NOT_STARTED"}:
        return "PENDIENTE"
    if key in {"OK", "SUCCESS", "HEALTHY", "VERDE"}:
        return "VERDE"
    if key in {"ERROR", "FAIL", "FAILED", "ROJO"}:
        return "ROJO"
    if key in {"PARTIAL", "DEGRADED", "COOLDOWN", "AMARILLO"}:
        return "AMARILLO"
    return "PENDIENTE"


def _health_components():
    persisted = {r["component"]: r for r in _rows("SELECT * FROM api_health")} if _table("api_health") else {}
    jobs = {r["job_key"]: r for r in _rows("SELECT * FROM operational_jobs")} if _table("operational_jobs") else {}
    components = []
    observer = (_rows("SELECT * FROM observer_state WHERE id=1") or [{}])[0] if _table("observer_state") else {}

    def add(name, key, mode, use, default="Sin verificación persistida."):
        row = persisted.get(key) or jobs.get(key)
        applicable = _mode_applies(mode)
        raw = row.get("state") if row else None
        checked = (row or {}).get("checked_at") or (row or {}).get("last_run_at")
        detail = (row or {}).get("detail", default)
        state = _effective_health_state(raw, present=bool(row), applicable=applicable)
        if state == "NO_APLICA":
            detail = f"No aplica al modo {_effective_mode()}; no es una falla."
        elif state == "PENDIENTE" and not row:
            detail = "Esperando la primera verificación persistida; no se considera saludable todavía."
        components.append({"name": name, "key": key, "state": state, "raw_state": raw,
            "detail": detail, "checked": checked, "last_success": (row or {}).get("last_success_at"),
            "next_check": _next_check(key, checked), "mode": mode, "use": use,
            "applicable": applicable})

    add("PPI Sandbox — autenticación", "PPI_SANDBOX_AUTH", "SANDBOX",
        "Un login aislado; cero cuenta y cero órdenes")
    add("PPI Producción — autenticación", "PPI_PRODUCTION_AUTH", "SIMULACIÓN PRODUCTIVA",
        "Login de sólo lectura")
    add("PPI Producción — catálogo", "PPI_PRODUCTION_CATALOG", "SIMULACIÓN PRODUCTIVA",
        "Descubrimiento de instrumentos")
    add("PPI Producción — históricos", "PPI_PRODUCTION_HISTORY", "SIMULACIÓN PRODUCTIVA",
        "Cobertura incremental de todo el universo")
    add("PPI Producción — ingesta histórica 24x7", "PPI_BACKGROUND_INGEST", "SIMULACIÓN PRODUCTIVA",
        "Lotes históricos fuera de rueda con TTL y sin current/book")
    ppi_error_types = ("DATA_ERROR", "EXIT_BOOK_ERROR", "EXIT_READER_LOGIN_ERROR",
                       "EXIT_READER_SESSION_INVALID", "PPI_SESSION_INVALID")
    placeholders = ",".join("?" for _ in ppi_error_types)
    recent_errors = (_rows(f"""SELECT event_type,COUNT(*) count,MAX(event_at) latest
      FROM paper_events WHERE event_type IN ({placeholders})
      AND julianday(event_at)>=julianday(?) GROUP BY event_type ORDER BY count DESC""",
      (*ppi_error_types,(datetime.now(TZ)-timedelta(hours=1)).isoformat()))
      if _table("paper_events") else [])
    total_errors = sum(int(row["count"]) for row in recent_errors)
    latest_error = max((str(row.get("latest") or "") for row in recent_errors), default="") or None
    components.append({
        "name": "PPI Producción — errores recientes", "key": "PPI_RECENT_ERRORS",
        "state": "AMARILLO" if total_errors else "VERDE", "raw_state": "WARN" if total_errors else "OK",
        "detail": (" · ".join(f"{row['event_type']}={row['count']}" for row in recent_errors)
                   if total_errors else "Sin errores PPI clasificados durante la última hora."),
        "checked": datetime.now(TZ).isoformat(), "last_success": None if total_errors else datetime.now(TZ).isoformat(),
        "next_check": "Continuo; ventana móvil de una hora", "mode": "SIMULACIÓN PRODUCTIVA",
        "use": "Diagnóstico de market data read-only; nunca habilita órdenes", "applicable": True,
        "latest_error": latest_error,
    })
    add("PPI Producción — market data", "PPI_PRODUCTION_MARKETDATA", "SIMULACIÓN PRODUCTIVA",
        "Cotización y caja de puntas")
    if components[-1]["applicable"] and observer.get("session_state") != "MARKET_OPEN":
        components[-1].update(
            state="NO_APLICA", applicable=False,
            detail="Rueda cerrada: current/book en vivo no se exige. Autenticación, catálogo e históricos continúan por separado.",
            next_check="Al abrir la próxima rueda")
    add("Cobertura del foco histórico", "PAPER_FOCUS_COVERAGE", "SIMULACIÓN PRODUCTIVA",
        "Diagnóstico de las identidades prioritarias de muestreo; no habilita ni veta aperturas")
    add("Capacidad PIT Spot individual", "PAPER_SPOT_PIT_READINESS", "SIMULACIÓN PRODUCTIVA",
        "Identidades exactas listas en catálogo y ledger PIT; cada apertura requiere además señales, sesión y gates PAPER")
    add("Muestreo del foco PAPER", "PAPER_SIGNAL_SAMPLING", "SIMULACIÓN PRODUCTIVA",
        "Capacidad de reunir seis muestras dentro de 90 minutos")
    add("Muestreo del universo rotativo", "PAPER_SIGNAL_ROTATION", "SIMULACIÓN PRODUCTIVA",
        "Cadencia estimada de instrumentos no prioritarios")
    add(f"Economía matemática {PAPER_ECONOMIC_GATE_MODE}", "PAPER_ECONOMIC_GATE_SHADOW", "SIMULACIÓN PRODUCTIVA",
        "BINDING debe bloquear toda apertura cuya economía resulte rechazada")

    tg = _report_state("telegram")
    tg_mode = "TODOS"
    tg_applicable = _mode_applies(tg_mode)
    tg_present = bool(tg[2])
    components.append({"name": "Telegram", "key": "TELEGRAM", "state":
        _effective_health_state(tg[0], present=tg_present, applicable=tg_applicable),
        "raw_state": tg[0], "detail": tg[1], "checked": tg[2], "last_success": tg[3],
        "next_check": _next_check("TELEGRAM", tg[2]), "mode": tg_mode,
        "use": "Avisos de modo y resumen de cierre", "applicable": tg_applicable})

    add("INDEC / datos.gob.ar", "FINANCIAL_REFRESH", "TODOS", "Información financiera oficial")
    add("OPENBYMADATA / BYMA", "BYMA_OPEN_DATA", "TODOS",
        "Referencia pública oficial; sin redistribuir market data")
    add("Feeds de noticias", "NEWS_REFRESH", "TODOS",
        "Deshabilitado por política; no interviene en decisiones ni aprendizaje")
    add("Base SQLite paper", "SRE_SNAPSHOT", "TODOS", "Persistencia e integridad")
    return components


def _daily_summary_panel(data=None):
    data = data or snapshot(include_quotes=False)
    if data["spot_state"] != "READY" or data["caucion_state"] != "READY":
        return ("<div class='paper-card'><h2>Resumen simulado del día</h2>"
                + _spot_warning(data["spot_state"]) + _caucion_warning(data["caucion_state"]) + "</div>")
    today = datetime.now(TZ).date()
    if not es_dia_habil_operativo(today):
        return ""
    currencies = ("ARS", "USD", "USD_MEP", "USD_CCL")
    totals = {currency: {"buys": 0, "sells": 0, "realized": 0.0, "open": 0,
                         "unrealized": 0.0} for currency in currencies}
    fills = _rows("""SELECT f.side,f.filled_at,p.currency FROM paper_fills f
                     JOIN paper_positions p ON p.paper_id=f.paper_id
                     ORDER BY f.id DESC LIMIT 2000""") if _table("paper_fills") else []
    for fill in fills:
        try:
            if aware_datetime(fill["filled_at"]).astimezone(TZ).date() != today:
                continue
        except Exception:
            continue
        currency = fill.get("currency", "ARS")
        if currency not in totals:
            continue
        if fill.get("side") == "BUY_SIMULATED":
            totals[currency]["buys"] += 1
        elif fill.get("side") == "SELL_SIMULATED":
            totals[currency]["sells"] += 1
    for sale in data["realized"]:
        try:
            if aware_datetime(sale["closed_at"]).astimezone(TZ).date() == today:
                totals[sale.get("currency", "ARS")]["realized"] += _num(sale.get("net_pnl"))
        except (KeyError, ValueError, TypeError):
            continue
    for position in data["open"]:
        currency = position.get("currency", "ARS")
        if currency in totals:
            totals[currency]["open"] += 1
    for balance in data["balances_by_currency"]:
        currency = balance.get("currency")
        if currency in totals:
            totals[currency]["unrealized"] = _num(balance.get("unrealized_pnl"))
    rows = "".join(
        f"<tr><td><b>{_e(currency)}</b></td><td>{values['buys']}</td>"
        f"<td>{values['sells']}</td><td>{values['open']}</td>"
        f"<td class='{'positive' if values['realized']>0 else 'negative' if values['realized']<0 else 'neutral'}'>"
        f"{_amount(values['realized'],currency)}</td>"
        f"<td class='{'positive' if values['unrealized']>0 else 'negative' if values['unrealized']<0 else 'neutral'}'>"
        f"{_amount(values['unrealized'],currency)}</td></tr>"
        for currency, values in totals.items())
    return ("<div class='paper-card'><h2>Resumen simulado del día</h2>"
            "<p>Cuenta fills PAPER, no órdenes enviadas a PPI. Los resultados no mezclan ni convierten monedas.</p>"
            "<table class='paper-table'><tr><th>Moneda</th><th>Compras simuladas</th>"
            "<th>Ventas simuladas</th><th>Posiciones abiertas</th><th>PnL realizado hoy</th>"
            "<th>PnL no realizado actual</th></tr>" + rows + "</table></div>")



def _official_source_evidence_panel():
    if not _table("official_source_evidence"):
        return "<section class='paper-card'><h2>Fuentes oficiales — evidencia</h2><p class='paper-warning'>Todavía no hay una corrida persistida del adaptador oficial.</p></section>"
    current = _rows("""SELECT source,status,http_status,record_count,url,observed_at
                       FROM official_source_evidence
                       WHERE rowid IN (SELECT MAX(rowid) FROM official_source_evidence GROUP BY source)
                       ORDER BY source""")
    historical = _rows("""SELECT source,status,requested_date,record_count,observed_at
                          FROM official_source_historical_evidence
                          WHERE rowid IN (SELECT MAX(rowid) FROM official_source_historical_evidence GROUP BY source,requested_date)
                          ORDER BY source,requested_date DESC""") if _table("official_source_historical_evidence") else []
    by_source = {}
    for row in current:
        by_source.setdefault(str(row.get("source") or ""), {})["current"] = row
    for row in historical:
        by_source.setdefault(str(row.get("source") or ""), {}).setdefault("historical", []).append(row)
    cards = []
    for source in ("BYMA", "CNV", "MATBA_ROFEX"):
        item = by_source.get(source, {})
        live = item.get("current", {})
        dates = item.get("historical", [])
        hist_status = "NOT_CONFIGURED" if not dates else (
            "REACHABLE_STRUCTURED" if dates and all(
                str(x.get("status")) == "REACHABLE_STRUCTURED" and int(x.get("record_count") or 0) > 0
                for x in dates
            ) else str(dates[0].get("status") or "UNKNOWN")
        )
        green = str(live.get("status")) == "REACHABLE_STRUCTURED" and hist_status == "REACHABLE_STRUCTURED"
        state = "green" if green else "yellow" if str(live.get("status")) in {"REFERENCE_ONLY", "REACHABLE_STRUCTURED"} else "red"
        detail = f"Actual: {live.get('status', 'SIN_CORRIDA')} · Histórico cerrado: {hist_status}"
        cards.append(_card(source, "VERIFICADO" if green else hist_status, detail, state))
    return ("<section class='paper-card'><h2>Fuentes oficiales — evidencia fechada</h2>"
            "<p class='paper-muted'>HTTP 200 o una página de referencia no equivale a datos normalizados. Verde exige registros estructurados actuales y para todas las fechas configuradas; NOT_CONFIGURED significa que falta el endpoint oficial fechado.</p>"
            f"<div class='paper-grid'>{''.join(cards)}</div></section>")

def _daily_results_panel():
    try:
        uri="file:"+str(Path(DB_PATH).resolve())+"?mode=ro"
        with closing(sqlite3.connect(uri,uri=True,timeout=5)) as c:
            c.row_factory=sqlite3.Row
            days=daily_operation_summaries(c,limit_days=8)
        return daily_results_html(days)
    except (sqlite3.Error,ValueError,TypeError,ArithmeticError):
        return ("<section class='paper-card'><h2>Resultado de las últimas ocho ruedas BYMA</h2>"
                "<div class='paper-warning'>Resumen diario no conciliable; no se inventa un resultado.</div></section>")

def home_page():
    data = snapshot(include_quotes=False)
    state = data["state"]
    heartbeat_ok = _fresh(state.get("heartbeat_at"), 180)
    sre = (_rows("SELECT * FROM sre_snapshots ORDER BY id DESC LIMIT 1") or [{}])[0] if _table("sre_snapshots") else {}
    db_integrity = str(sre.get("db_integrity") or "")
    db_ok = db_integrity == "ok"
    db_delegated = db_integrity == "DELEGATED_TO_RC6_FULL_DB_INTEGRITY"
    db_readable = db_ok or db_delegated
    financial_ready = data["caucion_state"] == "READY" and data["spot_state"] == "READY"
    health = _health_components()
    applicable = [item for item in health if item["applicable"]]
    red = sum(item["state"] == "ROJO" for item in applicable)
    pending_items = [item for item in applicable if item["state"] in {"PENDIENTE", "AMARILLO"}]
    pending = len(pending_items)
    pending_detail = "; ".join(
        f"{item.get('name')}: {item.get('state')}" for item in pending_items[:4]
    )
    if len(pending_items) > 4:
        pending_detail += f"; +{len(pending_items)-4} más"
    overall = heartbeat_ok and db_ok and financial_ready and red == 0 and pending == 0
    critical_issue = red or not heartbeat_ok or not db_readable or not financial_ready
    overall_label = ("TODO OPERATIVO" if overall else "REVISAR" if critical_issue
                     else "VERIFICACIONES PENDIENTES")
    overall_color = "green" if overall else "red" if overall_label == "REVISAR" else "yellow"
    telegram = next((item["state"] for item in health if item["key"] == "TELEGRAM"), "PENDIENTE")
    balances = {row["currency"]: row for row in data["balances_by_currency"]}
    balance_cards = []
    for currency in ("ARS", "USD", "USD_MEP", "USD_CCL"):
        row = balances.get(currency)
        value = _num((row or {}).get("equity"), PAPER_INITIAL_CAPITALS[currency])
        ready = financial_ready and row is not None
        initial = PAPER_INITIAL_CAPITALS[currency]
        balance_cards.append(_card(
            f"Patrimonio paper {currency}", _amount(value, currency) if ready else "s/d",
            f"Capital ficticio inicial {_amount(initial,currency)}; caja independiente",
            "gray" if not ready else "green" if value >= initial else "red"))
    cards = "".join((
        _card("Estado general", overall_label,
              ((f"{red} fuentes en rojo; {pending} pendientes/degradadas. " + pending_detail)
               if pending_detail else f"{red} fuentes en rojo; {pending} pendientes/degradadas; NO APLICA no cuenta como falla"),
              overall_color),
        _card("Dashboard 24x7", "ACTIVO", "Esta página responde aunque la rueda esté cerrada", "green"),
        _card("Observador / simulador", "ACTIVO" if heartbeat_ok else "SIN LATIDO",
              f"Último latido {_local_time(state.get('heartbeat_at'))}", "green" if heartbeat_ok else "red"),
        _card("Telegram", telegram, "Avisos de modo y resumen de cierre",
              "green" if telegram == "VERDE" else "red" if telegram == "ROJO" else "yellow"),
        _card("Base paper", "OK" if db_ok else "POSTCIERRE PENDIENTE" if db_delegated else "REVISAR",
              (f"Integridad {db_integrity}" if db_integrity else "Sin medición"),
              "green" if db_ok else "yellow" if db_delegated else "red"),
        _card("PPI solo lectura", state.get("ppi_auth"), "Órdenes reales bloqueadas por transporte",
              "green" if state.get("ppi_auth") == "OK" else "yellow"
              if state.get("ppi_auth") in {"NOT_ATTEMPTED","COOLDOWN"} else "red"),
        *balance_cards,
        _real_orders_local_card(state.get("real_orders_sent")),
    ))
    body = (f"<h1>Panel ejecutivo — Porota Trading {VERSION}</h1>"
            "<div class='paper-warning'><b>Ejecución exclusivamente simulada.</b> "
            "Producción significa datos reales y servicio continuo; nunca dinero real.</div>"
            "<p class='paper-muted'>Una sola vista del sistema, infraestructura, APIs y desempeño paper.</p>"
            f"<div class='paper-grid'>{cards}</div>")
    return _document("Porota Trading", _spot_warning(data["spot_state"])
        + _caucion_warning(data["caucion_state"]) + body
        + _daily_results_panel() + _daily_summary_panel(data) + _balances_panel())

def paper_page(compact=False):
    data=snapshot(include_quotes=False); state=data["state"]
    latest=(_rows("SELECT * FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1") or [{}])[0] if _table("universe_cycle_metrics") else {}
    pnl,wins,wr=_trade_metrics(data["closed"])
    pnl=sum(_num(p["net_pnl"]) for p in data["realized"] if p.get("currency","ARS")=="ARS")
    rows="".join(f"<tr><td>{_local_time(d['decided_at'])}</td><td><b>{_e(d['symbol'])}</b></td><td>{_status(d['action'])}</td><td>{_e(d['score'])}</td><td>{_e(d['reason'])}</td></tr>" for d in data["decisions"][:30]) or "<tr><td colspan='5'>Esperando decisiones.</td></tr>"
    cards="".join((
        _card("Motor paper", state.get("process_state"), state.get("detail"), "green" if _fresh(state.get("heartbeat_at"),180) else "red"),
        _card("Sesión BYMA", state.get("session_state"), "El dashboard sigue activo fuera de rueda", "green" if state.get("session_state")=="MARKET_OPEN" else "gray"),
        _card("PPI Producción", state.get("ppi_auth"), "Sólo lectura", "green" if state.get("ppi_auth")=="OK" else "yellow"),
        _card("Resultado acumulado ARS", _money(pnl) if data["spot_state"]=="READY" else "s/d", "Incluye fills parciales realizados", "green" if pnl>0 else "red" if pnl<0 else "gray", "positive" if pnl>0 else "negative" if pnl<0 else "neutral"),
        _card("Win rate", "s/d" if wr is None else f"{_locale_number(wr,1)}%", f"{wins}/{len(data['closed'])} ganadoras", "green" if wr is not None and wr>=50 else "red" if wr is not None else "gray"),
        _card("Universo del ciclo", f"{latest.get('selected_count',0)}/{latest.get('eligible_total',0)}", f"Rotación activa; recomendación medida: {latest.get('recommended_limit','s/d')}", "green" if latest.get('successful_count')==latest.get('selected_count') and latest.get('selected_count') else "yellow"),
    ))
    # /vivo, /testing y /observacion comparten encabezado y explicación visible.
    heading = (
        "<h1>Panel de simulación productiva</h1>"
        "<p class='paper-muted'>Una sola vista para estado, actividad y simulación.</p>"
    )
    body=heading+f"<div class='paper-grid'>{cards}</div><div class='paper-notice'><b>El límite {PAPER_ACTIVE_SYMBOL_LIMIT} es por ciclo, no el universo total.</b> La ventana rota para cubrir todos los elegibles y registra latencia, errores y recomendación antes de ampliarse.</div><div class='paper-card'><h2>Decisiones y abstenciones actuales</h2><table class='paper-table'><tr><th>Hora</th><th>Instrumento</th><th>Acción</th><th>Score</th><th>Motivo</th></tr>{rows}</table></div>"
    body = _spot_warning(data['spot_state'])+_caucion_warning(data['caucion_state'])+body
    return _document("Simulación productiva",body) if compact else body


def _features(value):
    try: return json.loads(value or "{}")
    except Exception: return {}


def _economics_status(payload):
    economics = _features(payload).get("economics", {})
    if not economics:
        return "SIN_REGISTRO"
    return "APPROVE" if economics.get("passed") else \
           "BLOCKED" if PAPER_ECONOMIC_GATE_MODE == "BINDING" else "SHADOW_REVIEW"


def _economic_shadow_metrics():
    today = datetime.now(TZ).date()
    result = {"evaluated": 0, "passed": 0, "failed": 0,
              "opened_with_failure": 0, "blocked_with_failure": 0}
    if not _table("trade_gate_evaluations"):
        return result
    for row in _rows("""SELECT evaluated_at,final_result,detail_json
      FROM trade_gate_evaluations ORDER BY id DESC LIMIT 5000"""):
        try:
            if aware_datetime(row["evaluated_at"]).astimezone(TZ).date() != today:
                continue
            economics = _features(row.get("detail_json")).get("economics")
            if not isinstance(economics, dict) or "passed" not in economics:
                continue
        except (ValueError, TypeError):
            continue
        result["evaluated"] += 1
        if bool(economics["passed"]):
            result["passed"] += 1
        else:
            result["failed"] += 1
            if row.get("final_result") == "OPENED_SIMULATED":
                result["opened_with_failure"] += 1
            elif row.get("final_result") == "BLOCKED":
                result["blocked_with_failure"] += 1
    return result


def _economic_shadow_panel():
    metrics = _economic_shadow_metrics()
    cards = "".join((
        _card("Evaluaciones económicas", metrics["evaluated"], "Señales BUY evaluadas hoy", "gray"),
        _card("Aprueban", metrics["passed"], "Superan el umbral matemático vigente", "green"),
        _card("Fallan", metrics["failed"], "No superan el umbral económico obligatorio", "red" if PAPER_ECONOMIC_GATE_MODE == "BINDING" else "yellow"),
        _card("Abren pese al fallo", metrics["opened_with_failure"], "Debe permanecer en cero con BINDING", "red" if metrics["opened_with_failure"] else "green"),
    ))
    return (f"<div class='paper-card'><h2>Economía matemática {_e(PAPER_ECONOMIC_GATE_MODE)}</h2>"
            "<div class='paper-warning'><b>PORTÓN ECONÓMICO OBLIGATORIO.</b> "
            "Una señal que no cubre comisión, derechos, spread, deslizamiento y reward/risk neto no puede abrir. "
            "Las operaciones siguen siendo 100% simuladas.</div>"
            f"<div class='paper-grid'>{cards}</div></div>")


def scalping_page():
    from rc6_signal_contracts import CONFIRMED_INTRADAY_PRICE_STATES, CONFIRMED_PRICE_EVENTS

    canonical_truth=truth_projection()
    scalping_truth=canonical_truth['scalping']
    readiness_truth=canonical_truth['readiness']
    worker=(_rows("SELECT * FROM intraday_scalping_worker_state WHERE id=1") or [{}])[0] if _table("intraday_scalping_worker_state") else {}
    state="DISABLED" if PAPER_SCALPING_MODE=="OFF" else worker.get("state","NOT_STARTED")
    try:
        age=(datetime.now(TZ)-aware_datetime(worker["heartbeat_at"]).astimezone(TZ)).total_seconds()
        if not 0 <= age <= 240:
            state="STALE"
    except (KeyError,ValueError,TypeError):
        state="UNKNOWN" if worker else "NOT_STARTED"
    point_count=(_rows("SELECT COUNT(*) n FROM ppi_intraday_points") or [{"n":0}])[0]["n"] if _table("ppi_intraday_points") else 0
    confirmed=(_rows("SELECT COUNT(*) n FROM ppi_intraday_contract_state WHERE state IN (?,?)",
                     CONFIRMED_INTRADAY_PRICE_STATES) or [{"n":0}])[0]["n"] if _table("ppi_intraday_contract_state") else 0
    contract_rows=_rows("""SELECT symbol,asset_class,market,currency,settlement,state,observations,
      stable_overlap,changed_closed_points,new_points,last_source_at,checked_at,detail
      FROM ppi_intraday_contract_state ORDER BY checked_at DESC LIMIT 50""") if _table("ppi_intraday_contract_state") else []
    decisions=_rows("""SELECT * FROM scalping_candidates ORDER BY evaluated_at DESC,id DESC LIMIT 100""") if _table("scalping_candidates") else []
    scalp_positions=_rows("""SELECT * FROM paper_positions
      WHERE features_json LIKE '%\"execution_style\": \"SCALPING_PAPER\"%'
      ORDER BY opened_at DESC LIMIT 100""") if _table("paper_positions") else []
    buy_candidates=sum(row.get("action")=="BUY_CANDIDATE" for row in decisions)
    blocker_labels={
      "CONTRACT_NOT_SIMULATABLE":"Contrato no simulable",
      "PENDING_LIVE_CONFIRMATION":"Contrato intradía aún no confirmado",
      "PPI_INTRADAY_UNSUPPORTED":"PPI no ofrece intradía para esta identidad",
      "INSUFFICIENT_INTRADAY_POINTS":"Muestras intradía insuficientes",
      "NO_CURRENT_BOOK":"Sin libro actual",
      "STALE_BOOK":"Libro vencido",
      "NO_RECENT_VOLUME":"Sin volumen reciente",
      "SPREAD_TOO_WIDE":"Spread demasiado amplio",
      "ECONOMICS_BINDING_RANGE_BELOW_COST":"Rango observado no cubre costos",
      "SCALPING_SCORE_BELOW_THRESHOLD":"Score debajo del umbral",
    }
    contract_state_labels={
      "PENDING_LIVE_CONFIRMATION":"Pendiente de confirmación intradía para esta identidad",
      "PPI_INTRADAY_UNSUPPORTED":"PPI no ofrece intradía para esta identidad",
      "CONFIRMED_INTERVAL_VOLUME":"Contrato intradiario confirmado para esta identidad",
      CONFIRMED_PRICE_EVENTS:"Precios intradía confirmados para esta identidad",
    }
    raw_worker_detail=str(worker.get('detail') or 'Esperando estado del proceso.')
    identity_detail_tokens=(
      "PENDING_LIVE_CONFIRMATION","PPI_INTRADAY_UNSUPPORTED",
      "contrato intradía","contrato intradiario","intraday unsupported","instrument not found",
    )
    worker_detail=(f"Worker {state}: operativo. Las limitaciones de contrato intradiario se detallan por identidad."
                   if state in {"RUNNING","WAITING_MARKET"}
                   and any(token.lower() in raw_worker_detail.lower() for token in identity_detail_tokens)
                   else raw_worker_detail)
    blocker_counts=Counter(str(row.get('reason') or 'Sin motivo publicado') for row in decisions
                           if row.get('action')!='BUY_CANDIDATE')
    blocker_rows="".join(
      f"<tr><td>{_e(blocker_labels.get(reason,reason.replace('_',' ').title()))}</td>"
      f"<td>{_locale_number(count,0)}</td></tr>"
      for reason,count in blocker_counts.most_common(5)
    ) or "<tr><td colspan='2'>Sin bloqueos persistidos.</td></tr>"
    latest_economics={}
    latest_economics_at=None
    for row in decisions:
        candidate_economics=_features(row.get('economics_json'))
        if candidate_economics:
            latest_economics=candidate_economics
            latest_economics_at=row.get('evaluated_at')
            break
    cost=_num(latest_economics.get('modeled_roundtrip_fraction'),None)
    required=_num(latest_economics.get('required_move_fraction'),None)
    observed_range=_num(latest_economics.get('observed_15m_range_fraction'),None)
    edge=(observed_range-required) if observed_range is not None and required is not None else None
    cost_edge=("NO_VERIFICADO" if cost is None or required is None or edge is None else
               f"costo {_locale_number(cost*100,2)}% · requerido {_locale_number(required*100,2)}% · "
               f"edge {_locale_number(edge*100,2)}%")
    contract_table="".join(
      f"<tr><td><b>{_e(r['symbol'])}</b> · {_e(r['asset_class'])}</td><td>{_e(r['market'])} / {_e(r['currency'])} / {_e(r['settlement'])}</td>"
      f"<td>{_status(r['state'])}<br><small>{_e(contract_state_labels.get(r['state'],str(r['state']).replace('_',' ').title()))}</small></td><td>{_e(r['observations'])}</td><td>{_e(r['stable_overlap'])}</td>"
      f"<td>{_e(r['changed_closed_points'])}</td><td>{_local_time(r['last_source_at'])}</td></tr>" for r in contract_rows
    ) or "<tr><td colspan='7'>Esperando la primera rueda con el colector HF3.</td></tr>"
    candidate_table="".join(
      f"<tr><td>{_local_time(r['evaluated_at'])}</td><td><b>{_e(r['symbol'])}</b> · {_e(r['asset_class'])}</td>"
      f"<td>{_e(r['currency'])}</td><td>{_status(r['action'])}</td><td>{_locale_number(r['score'],4)}</td>"
      f"<td>{_locale_number(r['points'],0)}</td><td title='{_e(r['reason'])}'>{_e(blocker_labels.get(r['reason'],str(r['reason']).replace('_',' ').title()))}</td></tr>" for r in decisions
    ) or "<tr><td colspan='7'>Todavía no hay evaluaciones intradiarias.</td></tr>"
    cards="".join((
      _card("Scanner",state,f"Modo {PAPER_SCALPING_MODE}; pulso {_local_time(worker.get('heartbeat_at'))}","green" if state=="RUNNING" else "yellow"),
      _card("Universo RUNTIME_READY",_locale_number(readiness_truth.get('ready',0),0),"Fuente exclusiva: candidate_identity_v2","green" if readiness_truth.get('ready') else "yellow"),
      _card("Elegibles de estrategia","EVENT_DRIVEN","No hay censo estático; se decide en cada evaluación","gray"),
      _card("Escaneados último ciclo",scalping_truth.get('selected_last_cycle',0),
            f"correctos {scalping_truth.get('successful_last_cycle',0)} · fallidos {scalping_truth.get('failed_last_cycle',0)}","green" if scalping_truth.get('selected_last_cycle') else "gray"),
      _card("Puntos intradiarios",point_count,"PPI date/price/volume; inserción idempotente","green" if point_count else "gray"),
      _card("Contratos de volumen",confirmed,f"Confirmados · {_local_time(scalping_truth.get('contract_as_of'))}","green" if confirmed else "yellow"),
      _card("Candidatos recientes",buy_candidates,f"No equivalen a fills · {_local_time(scalping_truth.get('candidate_as_of'))}","green" if buy_candidates else "gray"),
      _card("Fills scalping PAPER",len(scalp_positions),"Separados del scanner y siempre simulados","green" if scalp_positions else "gray"),
      _card("Costo / edge",cost_edge,f"última evaluación {_local_time(latest_economics_at)}","green" if edge is not None and edge>0 else "yellow"),
      _card("EOD / Max Hold",scalping_truth.get('exit_supervisor_state','NOT_STARTED'),
            f"{scalping_truth.get('eod_policy')} · Max Hold {scalping_truth.get('max_hold_minutes',0)} min · {_local_time(scalping_truth.get('exit_supervisor_heartbeat_at'))}",
            "green" if scalping_truth.get('exit_supervisor_state')=='RUNNING' else "yellow"),
      _real_orders_local_card(canonical_truth['runtime'].get("real_orders_sent")),
    ))
    scalp_rows="".join(f"<tr><td>{_local_time(p['opened_at'])}</td><td>{_e(p['symbol'])}</td><td>{_e(p['currency'])}</td><td>{_status(p['status'])}</td><td>{_e(p['quantity'])}</td><td>{_result_amount(p.get('net_pnl'), p.get('currency'))}</td><td>{_e(p.get('close_reason'))}</td></tr>" for p in scalp_positions) or "<tr><td colspan='7'>Todavía no hubo fills scalping PAPER.</td></tr>"
    execution_notice=("<div class='paper-warning'><b>DESACTIVADO:</b> scalping no está disponible con el universo READY actual. No se generan candidatos ni fills scalping.</div>"
                      if PAPER_SCALPING_MODE=="OFF" else
                      "<div class='paper-notice'><b>ACTIVE_PAPER:</b> fills exclusivamente simulados; los candidatos validados pueden abrir sólo posiciones PAPER. Riesgo, máximo de posiciones y Max Hold se leen de la política vigente. EOD y Max Hold quedan auditados por el supervisor. PPI Orders permanece bloqueado.</div>"
                      if PAPER_SCALPING_MODE=="ACTIVE_PAPER" else
                      "<div class='paper-warning'><b>ACTIVE_OBSERVE: NO ABRE POSICIONES.</b> El scanner observa y persiste evidencia; no genera fills.</div>")
    body=(f"<h1>Scalping intradiario</h1><div class='paper-grid'>{cards}</div>{execution_notice}"
      f"<div class='paper-notice'><b>Estado global del worker:</b> {_e(worker_detail)}</div>"
      "<div class='paper-card'><h2>Contrato intradiario por identidad</h2><table class='paper-table'>"
      "<tr><th>Instrumento</th><th>Identidad</th><th>Estado</th><th>Observaciones</th><th>Solapamiento estable</th>"
      f"<th>Minutos modificados</th><th>Último minuto</th></tr>{contract_table}</table></div>"
      "<div class='paper-card'><h2>Decisiones del scanner</h2><table class='paper-table'>"
      "<tr><th>Hora</th><th>Instrumento</th><th>Moneda</th><th>Acción</th><th>Score</th><th>Puntos</th>"
      f"<th>Motivo</th></tr>{candidate_table}</table></div>"
      "<div class='paper-card'><h2>Bloqueos principales</h2><table class='paper-table'>"
      f"<tr><th>Motivo legible</th><th>Cantidad</th></tr>{blocker_rows}</table></div>"
      "<div class='paper-card'><h2>Operaciones scalping PAPER</h2><table class='paper-table'>"
      f"<tr><th>Apertura</th><th>Instrumento</th><th>Moneda</th><th>Estado</th><th>Cantidad</th><th>PnL</th><th>Cierre</th></tr>{scalp_rows}</table></div>")
    return _document("Scalping",body,refresh=30)


def _is_today(value):
    try:
        return aware_datetime(value).astimezone(TZ).date() == datetime.now(TZ).date()
    except (ValueError, TypeError):
        return False


def _position_mark(position):
    # RC4: use the mark actually persisted for this PAPER position first.
    if _table("paper_position_marks"):
        rows=_rows("""SELECT mark_price,book_at,marked_at FROM paper_position_marks
          WHERE paper_id=? LIMIT 1""",(position.get("paper_id"),))
        if rows:
            row=rows[0]
            return {"bid":row.get("mark_price"),"last":row.get("mark_price"),
                    "book_at":row.get("book_at"),"observed_at":row.get("marked_at"),
                    "mark_source":"paper_position_marks"}
    rows = _rows("""SELECT observed_at,book_at,bid,ask,bid_size,ask_size,last
      FROM market_snapshots WHERE symbol=? AND asset_class=? AND settlement=?
        AND currency=? AND market=? ORDER BY id DESC LIMIT 1""",
      tuple(position.get(key) for key in
            ("symbol", "asset_class", "settlement", "currency", "market")))
    if rows:
        rows[0]["mark_source"]="market_snapshots_fallback"
    return rows[0] if rows else {}


def _mark_freshness(mark, now=None):
    stamp=mark.get("book_at") or mark.get("observed_at") if isinstance(mark,dict) else None
    try:
        ref=now or datetime.now(TZ)
        age=(ref-aware_datetime(stamp).astimezone(TZ)).total_seconds()
        return ("FRESH" if 0<=age<=120 else "STALE",age)
    except (ValueError,TypeError):
        return "UNKNOWN",None


def _trade_lesson(position):
    if str(position.get("status"))!="CLOSED":
        return "Operación abierta: todavía no existe lección post-trade; no se ajustan parámetros."
    reason=str(position.get("close_reason") or "SIN_CAUSA")
    pnl=_num(position.get("net_pnl"))
    mfe=_num(position.get("max_favorable")); mae=_num(position.get("max_adverse"))
    direction="ganancia" if pnl>0 else "pérdida" if pnl<0 else "resultado plano"
    return (f"Muestra cerrada con {direction}; causa {reason}; MFE={_locale_number(mfe,4)}; MAE={_locale_number(mae,4)}. "
            "Se conserva como evidencia para replay/validación; no auto-modifica stops, targets ni riesgo.")


def _position_display_pnl(position, mark):
    """PnL neto cerrado o valuación PAPER conservadora al bid para una compra."""
    if position.get("status") == "CLOSED":
        return _num(position.get("net_pnl")), "realizado neto"
    try:
        quantity = Decimal(str(position["quantity"]))
        entry = Decimal(str(position["entry_price"]))
        bid = Decimal(str(mark["bid"]))
        entry_cost = Decimal(str(position.get("entry_cost") or "0"))
        # La estimación de salida conserva la tasa efectiva de la entrada.
        entry_notional = entry * quantity
        exit_cost = (entry_cost * (bid * quantity) / entry_notional
                     if entry_notional > 0 else Decimal(0))
        value = (bid - entry) * quantity - entry_cost - exit_cost
        return float(value), "no realizado al bid, costos estimados"
    except (KeyError, InvalidOperation, TypeError, ValueError, ZeroDivisionError):
        return 0.0, "sin marca ejecutable"


def _stop_forensic(position):
    if position.get('close_reason')!='STOP_PAPER' or not _table('paper_fills'):
        return ""
    fills=_rows("""SELECT filled_at,price,slippage,costs FROM paper_fills
      WHERE paper_id=? AND side='SELL_SIMULATED' ORDER BY id""",(position.get('paper_id'),))
    if not fills:
        return "<div class='paper-warning'>Stop disparado sin fill de venta conciliado.</div>"
    rows=''.join(f"<tr><td>{_local_time(r['filled_at'])}</td><td>{_e(position.get('stop_price'))}</td><td>{_e(r['price'])}</td><td>{_e(r['slippage'])}</td><td>{_e(r['costs'])}</td></tr>" for r in fills)
    return ("<div class='paper-card'><h3>Forense del stop</h3><p>El nivel de stop dispara la intención; el precio de fill se modela con bid, profundidad y deslizamiento. No es una orden stop garantizada.</p>"
            "<table class='paper-table'><tr><th>Fill</th><th>Stop</th><th>Precio ejecutado</th><th>Slippage</th><th>Costos</th></tr>"+rows+"</table></div>")


def _rejection_funnel():
    if not _table("paper_events"):
        return "<div class='paper-card'>Sin eventos persistidos.</div>"
    since = (datetime.now(TZ) - timedelta(hours=1)).isoformat()
    events = _rows("""SELECT event_type,detail FROM paper_events
      WHERE julianday(event_at)>=julianday(?) AND event_type IN ('DATA_ERROR','DATA_REJECTED')""", (since,))
    counts = {}
    for row in events:
        detail = str(row.get("detail") or "SIN_DETALLE")
        symbol, _, cause = detail.partition(": ")
        cause = cause or detail
        key = (row["event_type"], cause, symbol)
        counts[key] = counts.get(key, 0) + 1
    rows = "".join(
        f"<tr><td>{_e(kind)}</td><td>{_e(cause)}</td><td>{_e(symbol)}</td><td>{count}</td></tr>"
        for (kind, cause, symbol), count in sorted(counts.items(), key=lambda item: item[1], reverse=True)[:25]
    ) or "<tr><td colspan='4'>Sin rechazos ni errores en la última hora.</td></tr>"
    return ("<div class='paper-card'><h2>Embudo de rechazos — última hora</h2>"
            "<p>Un rechazo de mercado o contrato no es una operación perdida; un DATA_ERROR sí requiere seguimiento.</p>"
            "<table class='paper-table'><tr><th>Clase</th><th>Causa</th><th>Instrumento</th><th>Cantidad</th></tr>"
            + rows + "</table></div>")


def _universe_execution_panel():
    if not _table("financial_instrument_catalog"):
        return "<div class='paper-card'>Catálogo financiero ampliado todavía no disponible.</div>"
    canonical=truth_projection()
    rows=_rows("""SELECT instrument_type,currency,capability,COUNT(*) total
      FROM financial_instrument_catalog WHERE status='AVAILABLE'
      GROUP BY instrument_type,currency,capability ORDER BY instrument_type,currency,capability""")
    items=''.join(f"<tr><td>{_e(r['instrument_type'])}</td><td>{_e(r['currency'])}</td><td>{_e(r['capability'])}</td><td>{_locale_number(r['total'],0)}</td></tr>" for r in rows)
    ready=canonical['readiness']
    usd_positions=(_rows("""SELECT COUNT(*) n FROM paper_positions
      WHERE date(opened_at,'-3 hours')=date('now','-3 hours') AND currency IN ('USD','USD_MEP','USD_CCL')""") or [{'n':0}])[0]['n']
    return ("<div class='paper-card'><h2>Universo por familia y moneda</h2>"
            f"<div class='paper-notice'><b>RUNTIME_READY actual:</b> {_locale_number(ready.get('ready',0),0)} identidades en {_locale_number(len(ready.get('families',[])),0)} familias. "
            "Fuente exclusiva: candidate_identity_v2; las capacidades del catálogo se muestran por separado.</div>"
            f"<div class='paper-notice'>Operaciones USD hoy: {_locale_number(usd_positions,0)}. "
            "Saldo intacto significa que ninguna señal USD atravesó todos los portones; nunca se fabrican transacciones para mover caja.</div>"
            "<table class='paper-table'><tr><th>Familia</th><th>Moneda/plaza</th><th>Capacidad contractual</th><th>Instrumentos</th></tr>"+items+"</table></div>")


def motor_page():
    spot=_spot_snapshot()
    all_positions=spot["open"]+spot["closed"]
    positions=[p for p in all_positions if p.get("status")=="OPEN" or _is_today(p.get("opened_at")) or _is_today(p.get("closed_at"))]
    positions=sorted(positions,key=lambda p:aware_datetime(p["opened_at"]),reverse=True)[:100]
    previous=max(0,len(all_positions)-len(positions))
    gates=_rows("SELECT * FROM trade_gate_evaluations WHERE date(evaluated_at,'-3 hours')=date('now','-3 hours') ORDER BY id DESC LIMIT 300") if _table("trade_gate_evaluations") else []
    gate_by_paper={g["paper_id"]:g for g in gates if g.get("paper_id")}
    gate_by_symbol={g["symbol"]:g for g in reversed(gates)}
    cards=[]
    for p in positions:
        mark=_position_mark(p) if p.get("status")=="OPEN" else {}
        pnl,pnl_kind=_position_display_pnl(p,mark)
        cls="positive" if pnl>0 else "negative" if pnl<0 else "neutral"
        gate=gate_by_paper.get(p.get("paper_id")) or gate_by_symbol.get(p["symbol"],{})
        features=_features(p.get("features_json")); variables="".join(f"<tr><td>{_e(k)}</td><td>{_e(v)}</td></tr>" for k,v in sorted(features.items()))
        economics=features.get("economics") if isinstance(features.get("economics"),dict) else {}
        macro_risk_html=""
        # Retired provider: historical features remain in the forensic variables.
        gdelt_risk_html=""
        exit_policy=features.get("exit_policy") if isinstance(features.get("exit_policy"),dict) else {}
        exit_policy_html=(
            "<div class='paper-card'><h3>Política de salida simulada</h3>"
            f"<p><b>Take-profit:</b> {_e(exit_policy.get('take_profit_price','sin registro'))} · "
            f"<b>Stop:</b> {_e(exit_policy.get('stop_loss_price','sin registro'))} · "
            f"<b>Max Hold:</b> {_e(exit_policy.get('max_hold_minutes','sin registro'))} min · "
            f"<b>End of Day:</b> {_e('sí' if exit_policy.get('end_of_day') else 'no')}</p>"
            "<p class='paper-muted'>La supervisión exige sesión habilitada, identidad y libro fresco. "
            "Una salida sólo registra un fill simulado; nunca envía una orden a PPI.</p></div>"
            if exit_policy else
            "<div class='paper-warning'><b>Política de salida no registrada.</b> "
            "Es una operación histórica anterior al registro explicable actual.</div>"
        )
        economic_state=_economics_status(gate.get("detail_json")) if gate else ("APPROVE" if economics.get("passed") else "SIN_REGISTRO")
        contradictory=(gate.get("final_result")=="OPENED_SIMULATED" and
                       (gate.get("technical_gate")!="APPROVE" or gate.get("patrimonial_gate")!="APPROVE" or economic_state!="APPROVE"))
        lesson=("Ganancia: el movimiento favorable superó costos y slippage." if pnl>0 else "Pérdida: revisar momentum, spread, profundidad, duración y contexto antes de ampliar exposición." if pnl<0 else "Resultado aún no cerrado; no cambia umbrales.")
        mark_text=(f"Bid {_e(mark.get('bid'))}; libro {_local_time(mark.get('book_at') or mark.get('observed_at'))}"
                   if mark else "Sin marca viva")
        contradiction_html=("<div class='paper-warning'><b>INVARIANTE INCUMPLIDA:</b> la apertura no puede presentarse como aprobada. Requiere auditoría.</div>"
                            if contradictory else "")
        cards.append(f"""<details class='paper-trade'><summary data-trade-id='{_e(p['paper_id'])}'>{_e(p['symbol'])} · {_e(p['status'])} · {_local_time(p['opened_at'])} · <span class='{cls}'>PnL {_money(pnl)} {_e(p.get('currency','ARS'))}</span></summary><div class='trade-body'>
        <p><b>Valuación:</b> {_e(pnl_kind)}. {_e(mark_text)}</p>{contradiction_html}
        <h3>Secuencia de portones</h3><table class='paper-table'><tr><th>Técnico</th><th>Economía matemática</th><th>Patrimonial / liquidez</th><th>Resultado final</th></tr><tr><td>{_status(gate.get('technical_gate','SIN_REGISTRO'))}</td><td>{_status(economic_state)}</td><td>{_status(gate.get('patrimonial_gate','SIN_REGISTRO'))}</td><td>{_status(gate.get('final_result',p['status']))}</td></tr></table>
        <p><b>Explicación:</b> {_e(gate.get('reason','Operación histórica sin secuencia completa persistida.'))}</p>
        <p class='paper-notice'><b>Decisión reproducible:</b> la IA no participa de la rueda. Señal, economía, capital, exposición y profundidad se resuelven con reglas versionadas de Python.</p>
        <p><b>Cantidad remanente:</b> {_e(p['quantity'] if p['status']=='OPEN' else '0')}. <b>PnL parcial realizado:</b> {_e(p.get('realized_net_pnl','—'))} {_e(p.get('currency','ARS'))}. Una operación abierta todavía no tiene resultado final.</p>
        {exit_policy_html}{macro_risk_html}{gdelt_risk_html}{_stop_forensic(p)}<h3>Variables utilizadas</h3><table class='paper-table'><tr><th>Variable</th><th>Valor</th></tr>{variables}</table>
        <h3>Lección aprendida</h3><p class='{cls}'>{_e(lesson)}</p></div></details>""")
    gate_rows="".join(f"<tr><td>{_local_time(g['evaluated_at'])}</td><td><b>{_e(g['symbol'])}</b></td><td>{_status(_economics_status(g.get('detail_json')))}</td><td>{_status(g['patrimonial_gate'])}</td><td>{_status(g['final_result'])}</td><td>{_e(g['reason'])}</td></tr>" for g in gates[:50]) or "<tr><td colspan='6'>Aún no hay secuencias nuevas.</td></tr>"
    trade_cards="".join(cards) or '<div class="paper-card">Sin operaciones simuladas del día.</div>'
    history_note=(f"<div class='paper-notice'>{previous} operaciones anteriores no se mezclan con la rueda actual. "
                  "Su Cantidad remanente, realizaciones y resultado permanecen conciliados en Aprendizaje y Reportes.</div>"
                  if previous else "")
    body=f"<h1>Motor de trading — rueda actual</h1><p class='paper-muted'>Trazabilidad técnica → economía matemática → patrimonio/liquidez → resultado.</p><div class='paper-warning'><b>Todas las operaciones de esta página son simuladas.</b> Nunca representan una orden enviada a PPI.</div>{history_note}{trade_cards}<div class='paper-card'><h2>Decisiones bloqueadas o aprobadas de hoy</h2><table class='paper-table'><tr><th>Hora</th><th>Instrumento</th><th>Economía</th><th>Patrimonial</th><th>Final</th><th>Explicación</th></tr>{gate_rows}</table></div>"
    return _document("Motor de trading",_spot_warning(spot["state"])+_daily_risk_panel() + _exit_supervision_panel() + _economic_shadow_panel() + body + _rejection_funnel() + _universe_execution_panel() + _balances_panel() + "<div class='paper-notice'><b>Lectura por etapas:</b> RUNTIME_READY no equivale a STRATEGY_ELIGIBLE ni a una apertura. Cada estrategia aplica sus propios gates y toda ejecución permanece simulada.</div>")


def _next_check(component, checked):
    cadence = {
        "PPI_BACKGROUND_INGEST": int(os.getenv("PPI_BACKGROUND_INGEST_SECONDS", "7200")),
        "PPI_PRODUCTION_HISTORY": int(os.getenv("PPI_BACKGROUND_INGEST_SECONDS", "7200")),
        "PPI_PRODUCTION_CATALOG": int(os.getenv("PUBLIC_SOURCE_CHECK_SECONDS", "21600")),
        "BYMA_OPEN_DATA": int(os.getenv("PUBLIC_SOURCE_CHECK_SECONDS", "21600")),
        "FINANCIAL_REFRESH": 43200,
        "PAPER_FOCUS_COVERAGE": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "PAPER_SPOT_PIT_READINESS": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "PAPER_SIGNAL_SAMPLING": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "PAPER_SIGNAL_ROTATION": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "SRE_SNAPSHOT": 1800,
    }.get(component)
    if cadence is None:
        return "Planificador interno; sin hora contractual"
    try:
        dt=datetime.fromisoformat(str(checked).replace("Z","+00:00"));
        if dt.tzinfo is None: dt=dt.replace(tzinfo=TZ)
        due=dt.astimezone(TZ)+timedelta(seconds=cadence)
        if due <= datetime.now(TZ):
            return f"ATRASADO desde {_local_time(due)}"
        return _local_time(due)
    except Exception: return "Al activarse su planificador"


def health_page():
    import rc4_health_explain
    components = _health_components()
    cadence = {
        "PPI_BACKGROUND_INGEST": int(os.getenv("PPI_BACKGROUND_INGEST_SECONDS", "7200")),
        "PPI_PRODUCTION_HISTORY": int(os.getenv("PPI_BACKGROUND_INGEST_SECONDS", "7200")),
        "PPI_PRODUCTION_CATALOG": int(os.getenv("PUBLIC_SOURCE_CHECK_SECONDS", "21600")),
        "BYMA_OPEN_DATA": int(os.getenv("PUBLIC_SOURCE_CHECK_SECONDS", "21600")),
        "FINANCIAL_REFRESH": 43200,
        "PAPER_FOCUS_COVERAGE": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "PAPER_SPOT_PIT_READINESS": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "PAPER_SIGNAL_SAMPLING": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "PAPER_SIGNAL_ROTATION": int(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300")),
        "SRE_SNAPSHOT": 300,
    }
    rows=[]
    history_attention=set()
    for item in components:
        expected=cadence.get(str(item.get('key') or item.get('component') or item.get('name') or ''))
        info=rc4_health_explain.classify(item.get('state'),item.get('checked'),expected,item.get('detail',''))
        cause=info.get('cause')
        age=info.get('age_seconds')
        key=str(item.get('key') or item.get('component') or item.get('name') or '').upper()
        raw_state=str(item.get('state') or 'GRIS').upper()
        semantic_state = raw_state
        semantic_cause = cause
        action=("Revisar scheduler/evidence source" if cause=='RETRASADO' else
                "Revisar error" if cause=='ERROR' else
                "Esperar primera muestra" if cause=='NUNCA_EJECUTADO' else
                "No requiere acción" if cause in {'OK','NO_APLICA'} else "Revisar degradación")

        if raw_state == 'AMARILLO' and key in {'PPI_PRODUCTION_HISTORY','PPI_BACKGROUND_INGEST'}:
            if cause == 'RETRASADO':
                # A partial old report is no evidence of ongoing ingestion.
                history_attention.add(key)
                semantic_cause='RETRASADO'
                action='Investigar scheduler y reparación histórica antes de reanudar ingesta'
            else:
                semantic_state='GRIS'
                semantic_cause='EN_PROGRESO_COBERTURA_PARCIAL'
                action='Verificar avance según scheduler y último éxito'
        elif raw_state == 'AMARILLO' and key == 'PAPER_SIGNAL_ROTATION':
            semantic_state='GRIS'
            semantic_cause='FOCO_CUBIERTO_ROTACION_AMPLIADA_PARCIAL'
            action='Informativo; el foco operativo sigue cubierto'
        elif key == 'BYMA_INSTRUMENTS_API' and raw_state in {'GRIS','AMARILLO'}:
            semantic_state='GRIS'
            semantic_cause='NO_UTILIZADO_REQUIERE_PLAN'
            action='No es falla del runtime'
        elif key == 'ROFEX_MARKETDATA' and raw_state in {'GRIS','AMARILLO'}:
            semantic_state='GRIS'
            semantic_cause='CONTEXTO_NO_HABILITADO_PAPER'
            action='Informativo; futuros siguen fail-closed'
        rows.append(
            f"<tr><td><b>{_e(item['name'])}</b></td><td>{_health_status(semantic_state)}</td>"
            f"<td><b>{_e(semantic_cause)}</b><br><span class='paper-muted'>edad {_e('s/d' if age is None else f'{age:.0f}s')} · {_e(action)}</span></td>"
            f"<td>{_e(item['detail'])}</td><td>{_local_time(item['checked'])}</td>"
            f"<td>{_local_time(item['last_success'])}</td><td>{_e(item['next_check'])}</td>"
            f"<td>{_e(item['mode'])}</td><td>{_e(item['use'])}</td></tr>")
    applicable = [item for item in components if item["applicable"]]
    red = sum(item["state"] == "ROJO" for item in applicable)
    neutral_partial_keys={'PPI_PRODUCTION_HISTORY','PPI_BACKGROUND_INGEST','PAPER_SIGNAL_ROTATION',
                          'BYMA_INSTRUMENTS_API','ROFEX_MARKETDATA'}
    pending = sum(
        item["state"] in {"PENDIENTE","AMARILLO"} and
        (str(item.get('key') or item.get('component') or item.get('name') or '').upper() not in neutral_partial_keys
         or str(item.get('key') or item.get('component') or item.get('name') or '').upper() in history_attention)
        for item in applicable
    )
    informational = sum(
        item["state"] in {"AMARILLO","GRIS"} and
        str(item.get('key') or item.get('component') or item.get('name') or '').upper() in neutral_partial_keys
        and str(item.get('key') or item.get('component') or item.get('name') or '').upper() not in history_attention
        for item in applicable
    )
    summary = ("VERDE: verificación exitosa. RETRASADO: evidencia más vieja que su cadencia esperada. "
               "EN PROGRESO/PARCIAL: cobertura o rotación incompleta sin implicar caída del proceso. "
               "NO UTILIZADO/CONTEXTO: fuente deliberadamente no operativa para PAPER. "
               "NUNCA_EJECUTADO: falta primera evidencia. NO_APLICA: el control no corresponde a esa condición; no es una falla.")
    body = (f"<h1>Salud de APIs y fuentes</h1><div class='paper-notice'><b>Resumen:</b> "
            f"{red} en rojo, {pending} pendientes/requieren atención y {informational} informativas entre fuentes aplicables. {_e(summary)}</div>"
            "<p class='paper-muted'>Este panel muestra reportes persistidos y no ejecuta una prueba en vivo al abrirse. Un estado degradado antiguo no confirma una caída actual; verificá la edad y la próxima comprobación.</p>"
            "<div class='paper-card'><table class='paper-table'><tr><th>API / fuente</th><th>Estado</th><th>Diagnóstico</th>"
            "<th>Detalle</th><th>Último reporte / chequeo</th><th>Último éxito</th><th>Próximo chequeo</th>"
            f"<th>Modo</th><th>Uso</th></tr>{''.join(rows)}</table></div>")
    return _document("Salud de APIs", body, refresh=60)

def history_page():
    current_truth=truth_projection()
    operational_families=tuple(row.get('family') for row in current_truth['readiness']['families'])
    catalog=current_truth['catalog']['available']
    eligible=current_truth['readiness']['ready']
    history=(_rows("SELECT COUNT(*) instruments,SUM(row_count) rows,MAX(downloaded_at) latest FROM production_history") or [{}])[0] if _table("production_history") else {}
    last_market=(_rows("SELECT MAX(date_to) latest FROM production_history") or [{}])[0].get("latest") if _table("production_history") else None
    sync=(_rows("""SELECT source,status,last_attempt_at,last_success_at,items,detail
      FROM source_sync WHERE source LIKE 'PPI_%' ORDER BY last_attempt_at DESC""")
      if _table("source_sync") else [])
    history_sync=[r for r in sync if str(r.get("source") or "").upper() in {
        "PPI_PRODUCTION_HISTORY","PPI_BACKGROUND_INGEST"}]
    last_attempt=max((str(r.get("last_attempt_at") or "") for r in history_sync),default="") or None
    last_success=max((str(r.get("last_success_at") or "") for r in history_sync),default="") or None
    cycles=_rows("SELECT * FROM universe_cycle_metrics ORDER BY id DESC LIMIT 30") if _table("universe_cycle_metrics") else []
    latest_cycle=cycles[0] if cycles else {}
    rotation={}
    try:
        detail=str(latest_cycle.get("detail") or "")
        marker="factibilidad="
        rotation=json.loads(detail.split(marker,1)[1]) if marker in detail else {}
    except (ValueError,TypeError,json.JSONDecodeError,IndexError):
        rotation={}
    candle_summary=(_rows("""SELECT COUNT(*) versions,MAX(bar_end) last_bar,MAX(known_at) last_known
      FROM candle_versions""") or [{}])[0] if _table("candle_versions") else {}
    candle_samples=(_rows("""SELECT COUNT(*) samples,MAX(event_at) last_event,MAX(received_at) last_received
      FROM candle_samples""") or [{}])[0] if _table("candle_samples") else {}
    candle_worker=(_rows("SELECT * FROM candle_worker_state WHERE id=1") or [{}])[0] if _table("candle_worker_state") else {}
    candle_state=str(candle_worker.get("state") or "NOT_STARTED").upper()
    try:
        heartbeat=datetime.fromisoformat(str(candle_worker.get("heartbeat_at") or ""))
        if heartbeat.tzinfo is None:
            heartbeat=heartbeat.replace(tzinfo=timezone.utc)
        if not 0 <= (datetime.now(timezone.utc)-heartbeat.astimezone(timezone.utc)).total_seconds() <= 30:
            candle_state="STALE"
    except (TypeError,ValueError):
        if candle_worker:
            candle_state="UNKNOWN"
    cycle_rows="".join(f"<tr><td>{_local_time(r['started_at'])}</td><td>{r['selected_count']}/{r['eligible_total']}</td><td>{r['successful_count']}</td><td>{r['failed_count']}</td><td>{_locale_number(r['duration_seconds'],2)}s</td><td>{r['recommended_limit']}</td></tr>" for r in cycles) or "<tr><td colspan='6'>Esperando métricas.</td></tr>"
    try:
        with closing(_conn()) as c:
            dynamic=observer_history_metrics(c,families=operational_families)
    except Exception:
        dynamic={"target_total":0,"target_by_family":{},"source_capabilities":{}}
    try:
        with closing(_conn()) as c:
            store_v2=effective_store_metrics(c,families=operational_families)
    except Exception:
        store_v2=v2_store_metrics(families=operational_families)
    try:
        with closing(_conn()) as c:
            target_coverage=target_store_coverage_metrics(c,families=operational_families)
    except Exception as exc:
        target_coverage={"available":False,"reason":type(exc).__name__,"target_total":0,
                         "covered_target_total":0,"historical_identity_total":0,"by_family":{}}
    try:
        with closing(_conn()) as c:
            fresh_v5=freshness_qualified_metrics(c,families=operational_families)
    except Exception as exc:
        fresh_v5={"available":False,"reason":type(exc).__name__,"target_total":0,
                  "fresh_total":0,"fresh_ge30":0,"fresh_ge90":0,"fresh_ge180":0,
                  "stale_ge90_count":0,"store_latest_date":None}
    history_target=int(target_coverage.get('target_total') or dynamic.get('target_total') or 0)
    legacy_history_count=int(history.get('instruments') or 0)
    history_count=int(target_coverage.get('covered_target_total') or 0)
    history_rows=int(store_v2.get('canonical_rows') or 0)
    history_pct=min(100.0,history_count/max(1,history_target)*100) if history_target else 0.0
    coverage_verified=bool(target_coverage.get('available'))
    coverage_complete=bool(coverage_verified and history_target and history_count>=history_target)
    coverage_state_label=('NO_VERIFICADO' if not coverage_verified else
                          'COMPLETA' if coverage_complete else 'EN PROGRESO')
    fresh_target=int(fresh_v5.get('target_total') or 0)
    def fresh_tone(key):
        return ("green" if fresh_v5.get('available') and fresh_target>0
                and int(fresh_v5.get(key) or 0)==fresh_target else "yellow")
    target_label=(f"{coverage_state_label} · {history_count}/{history_target}"
                  if history_target else f"{coverage_state_label} · {history_count}/objetivo dinámico pendiente")
    coverage_detail=(f"Moneda objetivo sin identidad exacta: {_e(target_coverage.get('reason'))} · {_locale_number(history_rows,0)} filas registradas"
                     if not coverage_verified else
                     f"{_locale_number(history_pct,1)}% · {_locale_number(history_rows,0)} filas canónicas · cobertura parcial incremental; objetivo derivado del universo AVAILABLE"
                     if history_target and not coverage_complete else
                     f"{_locale_number(history_pct,1)}% · {_locale_number(history_rows,0)} filas canónicas · objetivo dinámico cubierto"
                     if history_target else f"{_locale_number(history_rows,0)} filas; esperando universo dinámico")
    cards="".join((
        _card("Catálogo PPI",catalog,"Inventario PPI observado; no equivale a READY PAPER","green" if catalog else "gray"),
        _card("RUNTIME_READY actual",eligible,"candidate_identity_v2; se muestra sólo como referencia y no deriva del histórico","green" if eligible else "gray"),
        _card("Cobertura histórica operativa",target_label,coverage_detail+" · profundidad/freshness se informan por separado",
              "green" if coverage_complete else "yellow" if not coverage_verified else "gray"),
        _card("Historia fresca ≥30",
              f"{fresh_v5.get('fresh_ge30',0)}/{fresh_v5.get('target_total') or history_target or '—'}",
              f"FULL_OHLC · RAW sin ajuste · última fecha store {_e(fresh_v5.get('store_latest_date'))} · no implica READY PAPER",
              fresh_tone('fresh_ge30')),
        _card("Historia fresca ≥90",
              f"{fresh_v5.get('fresh_ge90',0)}/{fresh_v5.get('target_total') or history_target or '—'}",
              f"FULL_OHLC RAW + freshness ≤2 ruedas · stale ≥90: {fresh_v5.get('stale_ge90_count',0)}",
              fresh_tone('fresh_ge90')),
        _card("Historia fresca ≥180",
              f"{fresh_v5.get('fresh_ge180',0)}/{fresh_v5.get('target_total') or history_target or '—'}",
              "FULL_OHLC RAW profundo y fresco; no es precio de ejecución ni autorización PAPER",
              fresh_tone('fresh_ge180')),
        _card("Historia efectiva",f"{store_v2.get('canonical_rows',0)} filas",
            f"capa {store_v2.get('layer','V2')} · cobertura histórica por capacidad · coverage no equivale a fresh",
              "green" if store_v2.get('available') else "yellow"),
        _card("Última barra intradiaria",_local_time(candle_summary.get('last_bar')),
              f"{_locale_number(candle_summary.get('versions') or 0,0)} versiones · conocida {_local_time(candle_summary.get('last_known'))}",
              "green" if candle_summary.get('last_bar') else "yellow"),
        _card("Última muestra de mercado",_local_time(candle_samples.get('last_event')),
              f"{_locale_number(candle_samples.get('samples') or 0,0)} muestras · recibida {_local_time(candle_samples.get('last_received'))}",
              "green" if candle_samples.get('last_event') else "yellow"),
        _card("Worker de velas",candle_state,
              f"heartbeat {_local_time(candle_worker.get('heartbeat_at'))} · {_e(candle_worker.get('detail'))}",
              "green" if candle_state=="RUNNING" else "yellow"),
        _card("Foco intradiario",
              "FACTIBLE" if rotation.get('focus_feasible') else "NO_VERIFICADO",
              f"{rotation.get('focus_count','—')} instrumentos · ~{rotation.get('focus_estimated_samples_per_window','—')} muestras/ventana",
              "green" if rotation.get('focus_feasible') else "yellow"),
        _card("Rotación universo completo",
              "NO FACTIBLE" if rotation and not rotation.get('rotation_feasible') else ("FACTIBLE" if rotation.get('rotation_feasible') else "NO_VERIFICADO"),
              f"pool {rotation.get('rotation_pool','—')} · slots {rotation.get('rotation_slots','—')} · vueltas {rotation.get('rotation_turns','—')}; no aumentar el lote a ciegas",
              "yellow" if rotation and not rotation.get('rotation_feasible') else "green" if rotation.get('rotation_feasible') else "gray"),
        _card("Escaneo por ciclo",PAPER_ACTIVE_SYMBOL_LIMIT,
              f"configurado; último recomendado {latest_cycle.get('recommended_limit','—')} según duración real del ciclo",
              "green"),
        _card("Última fecha PPI legacy",_e(last_market),"Dato de production_history; History Store v2 puede contener otras fuentes","gray"),
        _card("Último intento de historia PPI",_local_time(last_attempt),
              "Sólo PPI_PRODUCTION_HISTORY / PPI_BACKGROUND_INGEST; catálogo se informa por separado","gray"),
        _card("Último éxito de historia PPI",_local_time(last_success),
              "No se mezcla con la corrida de catálogo PPI","green" if last_success else "yellow")))
    def _history_sync_state(row):
        raw=str(row.get('status') or '').upper()
        source=str(row.get('source') or '').upper()
        if raw=='AMARILLO' and source in {'PPI_PRODUCTION_HISTORY','PPI_BACKGROUND_INGEST'}:
            return 'EN_PROGRESO'
        return raw
    sync_rows="".join(f"<tr><td>{_e(r['source'])}</td><td>{_status(_history_sync_state(r))}</td><td>{_local_time(r['last_attempt_at'])}</td><td>{_local_time(r['last_success_at'])}</td><td>{_e(r['items'])}</td><td>{_e(r['detail'])}</td></tr>" for r in sync) or "<tr><td colspan='6'>Sin corridas registradas.</td></tr>"
    family_history_rows=[]
    targets=dynamic.get('target_by_family',{}) if isinstance(dynamic,dict) else {}
    caps=dynamic.get('source_capabilities',{}) if isinstance(dynamic,dict) else {}
    scoped=target_coverage.get('by_family',{}) if isinstance(target_coverage,dict) else {}
    all_families=sorted(
        family for family in (set(targets)|set(scoped)|set(caps))
        if str(family or "").upper() in operational_families)
    for family in all_families:
        current=(store_v2.get('by_family',{}) or {}).get(family,{})
        scope=scoped.get(family,{})
        target=int(scope.get('target') or targets.get(family) or 0)
        covered=int(scope.get('covered_target') or 0)
        historical=int(scope.get('historical_identities') or current.get('symbols') or 0)
        label=(f"{covered}/{target}" if target else "SIN OBJETIVO ACTUAL")
        family_history_rows.append(
            f"<tr><td><b>{_e(family)}</b></td>"
            f"<td><b>{_e(label)}</b><br><span class='paper-muted'>{historical} identidades históricas en store</span></td>"
            f"<td>{_e(current.get('rows',0))}</td><td>{_e(current.get('first_date'))}</td>"
            f"<td>{_e(current.get('last_date'))}</td><td>{_e(', '.join(caps.get(family,())) or 'PROBE_REQUIRED')}</td></tr>")
    family_history=''.join(family_history_rows) or "<tr><td colspan='6'>Esperando métricas multi-familia.</td></tr>"
    freshness_notice=(
        "<div class='paper-notice'><b>Profundidad y freshness son métricas distintas.</b> "
        f"Fresh FULL_OHLC: ≥30 {fresh_v5.get('fresh_ge30',0)}, ≥90 {fresh_v5.get('fresh_ge90',0)}, "
        f"≥180 {fresh_v5.get('fresh_ge180',0)} de {fresh_v5.get('target_total') or history_target or '—'} identidades. "
        f"Hay {fresh_v5.get('stale_ge90_count',0)} identidades con al menos 90 barras pero historia stale; no cuentan como fresh ≥90. "
        f"Calendario aplicado: {fresh_v5.get('calendar_source','BYMA_AUDITED_YEAR_ONLY')}. "
        "Para CEDEAR cada día faltante exige rueda BYMA y rueda del subyacente US. "
        "CLOSE_ONLY se informa por separado y nunca habilita ATR, VWAP, precio de ejecución ni READY PAPER.</div>"
    )
    body=f"<h1>Históricos y universo</h1><div class='paper-notice'><b>Histórico diario y velas intradiarias son capas distintas.</b> La fecha del History Store describe cobertura diaria; la tarjeta «Última barra intradiaria» lee candle_versions directamente y el heartbeat del worker se muestra por separado. Un histórico diario atrasado no significa que las velas estén detenidas.</div><div class='paper-notice'><b>Histórico es histórico.</b> La cobertura de series describe disponibilidad para análisis/backtest; no gobierna catálogo, contrato, RUNTIME_READY ni STRATEGY_ELIGIBLE.</div><div class='paper-grid'>{cards}</div>{freshness_notice}<div class='paper-notice'><b>Fecha del dato, fecha de ingesta y readiness PAPER son conceptos distintos.</b> Una identidad puede tener histórico sin estar READY, o estar READY sin serie profunda. Para el readiness actual usar Instrumentos o Validación.</div><div class='paper-card'><h2>Cobertura History Store v2 por familia</h2><p class='paper-muted'>El numerador y el objetivo usan la misma identidad actual (símbolo/familia/mercado/liquidación). Las identidades históricas fuera del universo actual se muestran aparte y nunca inflan la cobertura.</p><table class='paper-table'><tr><th>Familia</th><th>Cobertura objetivo actual</th><th>Filas</th><th>Desde</th><th>Hasta</th><th>Fuentes/capacidad</th></tr>{family_history}</table></div><div class='paper-card'><h2>Estado de ingesta PPI histórica (auditoría)</h2><table class='paper-table'><tr><th>Fuente</th><th>Estado</th><th>Último intento</th><th>Último éxito</th><th>Ítems</th><th>Detalle</th></tr>{sync_rows}</table></div><div class='paper-card'><h2>Base objetiva para ampliar el lote por ciclo</h2><table class='paper-table'><tr><th>Ciclo</th><th>Seleccionados/elegibles</th><th>Correctos</th><th>Fallidos</th><th>Duración</th><th>Límite recomendado</th></tr>{cycle_rows}</table></div>"
    return _document("Históricos",body+_family_coverage_panel()+_candle_archive_panel(),refresh=60)


def _family_coverage_panel():
    # Sólo lectura: no importa la fixture del operador ni actualiza el servidor.
    records = _rows('SELECT * FROM catalog_family_coverage ORDER BY instrument_type') if _table('catalog_family_coverage') else []
    labels = {'NOT_ENUMERATED': 'No enumerada en la última configuración',
        'INSTRUMENTS_OBSERVED': 'Instrumentos encontrados',
        'OBSERVED_WITH_ERRORS': 'Instrumentos encontrados; consultas con errores',
        'QUERY_ERROR': 'Error de consulta o metadatos',
        'EMPTY_FILTER_RESULTS': 'Filtros sin coincidencias',
        'DECLARED_NO_QUERY': 'Declarada; sin consulta',
        'CONFIGURATION_UNAVAILABLE': 'Configuración no disponible'}
    items = []
    for r in records:
        declared = {1: 'Sí', 0: 'No enumerada', -1: 'Desconocido'}.get(r['declared'], 'Desconocido')
        items.append(f"<tr><td>{_e(r['instrument_type'])}</td><td>{declared}</td>"
            f"<td>{_e(labels.get(r['discovery_status'], r['discovery_status']))}</td>"
            f"<td>{_e(r['queries'])}</td><td>{_e(r['observed_count'])}</td>"
            f"<td>{_local_time(r['checked_at'])}</td></tr>")
    return ("<div class='paper-card'><h2>Cobertura por familia</h2>"
        "<p>Última ejecución de catálogo, no estado en tiempo real. No acredita permisos ni habilita operaciones. "
        "Una familia declarada no garantiza instrumentos, cotizaciones o contratos ejecutables. "
        "Cero coincidencias no prueba indisponibilidad; sin consulta no significa cero instrumentos existentes. "
        "Esta tabla describe descubrimiento histórico de catálogo y nunca publica readiness. Para RUNTIME_READY se usa candidate_identity_v2.</p>"
        "<table class='paper-table'><tr><th>Familia</th><th>Declarada por PPI</th><th>Descubrimiento</th>"
        "<th>Consultas</th><th>Identidades encontradas</th><th>Consultado</th></tr>" +
        (''.join(items) or "<tr><td colspan='6'>Sin inventario de familias persistido.</td></tr>") + "</table></div>")


def _candle_archive_panel():
    # Sólo consultas: abrir el panel no materializa, migra ni descarga datos.
    worker=(_rows('SELECT * FROM candle_worker_state WHERE id=1') or [{}])[0] if _table('candle_worker_state') else {}
    state=worker.get('state','NOT_STARTED')
    try:
        if not 0<=(datetime.now(TZ)-datetime.fromisoformat(worker['heartbeat_at'])).total_seconds()<=15:
            state='STALE'
    except (KeyError,ValueError,TypeError):
        state='UNKNOWN'
    inventory=_rows('''SELECT s.identity_json,COUNT(DISTINCT v.bar_start) bars,
      COUNT(*) versions,MIN(v.bar_start) first_bar,MAX(v.bar_end) last_bar,MAX(v.known_at) last_known
      FROM candle_versions v JOIN candle_series s USING(series_id)
      WHERE julianday(v.known_at)<=julianday(?) AND julianday(v.bar_end)<=julianday(?)
      GROUP BY v.series_id ORDER BY s.identity_json LIMIT 100''',
      (datetime.now(TZ).isoformat(),datetime.now(TZ).isoformat())) if _table('candle_versions') else []
    items=[]
    for r in inventory:
        identity=json.loads(r['identity_json'])
        volume_label=("UNIDAD NO CONFIRMADA (raw preservado; no usar para señal)"
                      if identity.get('volume_kind')=='UNKNOWN' else identity.get('volume_kind'))
        items.append(f"<tr><td>{_e(identity['symbol'])} / {_e(identity['asset_class'])}</td>"
            f"<td>{_e(identity['market'])} / {_e(identity['currency'])} / {_e(identity['settlement'])} · factor {_e(identity.get('cash_multiplier','UNKNOWN'))}</td>"
            f"<td>{_e(identity['source'])} / {_e(identity['resolution'])}</td>"
            f"<td>{_e(identity['adjustment'])} / {_e(identity['price_kind'])} / {_e(volume_label)}</td>"
            f"<td>{r['bars']} / {r['versions']}</td><td>{_local_time(r['last_bar'])}</td><td>{_local_time(r['last_known'])}</td></tr>")
    raw=(_rows('SELECT COUNT(*) n FROM historical_raw_archive') or [{'n':0}])[0]['n'] if _table('historical_raw_archive') else 0
    rejected=(_rows('SELECT COUNT(*) n FROM candle_rejections') or [{'n':0}])[0]['n'] if _table('candle_rejections') else 0
    attempts=_rows('SELECT * FROM production_history_attempts ORDER BY attempted_at DESC LIMIT 20') if _table('production_history_attempts') else []
    failed=sum(r['state']!='VALID_PAYLOAD' for r in attempts)
    return ("<div class='paper-card'><h2>Archivo incremental de velas</h2>"
        f"<p>Estado del worker incremental: <b>{_e(state)}</b> · cursor {_e(worker.get('cursor','—'))} · {_e(worker.get('detail',''))}. No representa la ingesta full histórica PPI.</p>"
        f"<p>Raw conservados: {raw}. Lecturas excluidas: {rejected}. Descargas no completas entre las últimas {len(attempts)}: {failed}.</p>"
        "<p>TRADE_SAMPLES son muestras del último negocio, no todos los negocios. Su volumen, número de operaciones y VWAP son desconocidos. "
        "No se rellenan huecos y el número de muestras no equivale a series validadas. "
        "Descargar una serie no confirma ajuste, unidad de volumen ni aptitud para operar.</p>"
        "<p>Las revisiones conservan cuándo se conocieron. Este archivo no aprueba rentabilidad ni habilita órdenes. Se muestran hasta 100 series.</p>"
        "<table class='paper-table'><tr><th>Instrumento</th><th>Identidad financiera</th><th>Fuente / período</th>"
        "<th>Ajuste / precio / volumen</th><th>Barras / versiones</th><th>Barra hasta</th><th>Conocida por el sistema</th></tr>"+
        (''.join(items) or "<tr><td colspan='7'>Todavía no hay barras cerradas del archivo nuevo.</td></tr>")+"</table></div>")



def _decision_evidence_status(value):
    value = str(value or "").upper()
    css = ("s-verde" if value == "VERIFIED" else
           "s-amarillo" if value in {"PENDING", "INSUFFICIENT_EVIDENCE"} else "s-gris")
    return f"<span class='paper-status {css}'>{_e(value or 'INSUFFICIENT_EVIDENCE')}</span>"


def _decision_evidence_panel():
    """Tablet-safe read-only comparison of factual PAPER vs SHADOW profiles."""
    evidence = decision_evidence_view.read()
    counts = evidence["counts"]
    cards = "".join((
        _card("Decisiones con evidencia", evidence["total_decisions"],
              "10 visibles por bloque; hasta 30 cargadas para Mostrar más",
              "green" if evidence["available"] else "gray"),
        _card("Verificadas", counts["VERIFIED"],
              "Inputs contemporáneos y resultado comparable", "green" if counts["VERIFIED"] else "gray"),
        _card("En espera", counts["PENDING"],
              "Esperar outcome no es un error ni autoriza completar datos", "yellow" if counts["PENDING"] else "gray"),
        _card("Evidencia insuficiente", counts["INSUFFICIENT_EVIDENCE"],
              "Se preserva el límite; nunca se reconstruye con hindsight",
              "yellow" if counts["INSUFFICIENT_EVIDENCE"] else "green"),
    ))
    labels={"BASELINE_CONSERVATIVE_V1":"Conservador",
            "SHADOW_BALANCED_V1":"Balanceado",
            "SHADOW_AGGRESSIVE_V1":"Agresivo"}
    decision_rows=[]
    for row in evidence["rows"]:
        profile_rows="".join(
            "<tr>"
            f"<td><b>{_e(labels.get(item.get('name'),item.get('name')))}</b><br>"
            f"<span class='paper-muted'>{_e(item.get('name'))}</span></td>"
            f"<td><b>{_e(item.get('decision'))}</b></td>"
            f"<td>{_decision_evidence_status(item.get('state'))}</td>"
            f"<td>{_e(item.get('reason') or 'Sin detalle publicado')}</td></tr>"
            for item in row["profiles"])
        profiles=(
            "<details class='paper-trade counterfactual-profile-detail'>"
            f"<summary>Ver {len(row['profiles'])} perfiles y qué habría hecho cada uno</summary>"
            "<div class='trade-body'><table class='paper-table'>"
            "<tr><th>Perfil</th><th>Qué habría hecho</th><th>Evidencia</th><th>Motivo</th></tr>"
            +profile_rows+"</table>"
            f"<p class='paper-muted'><b>Decisión:</b> <code>{_e(row['decision_key'])}</code><br>"
            f"<b>Fuentes:</b> {_e(row['sources'])}</p></div></details>")
        decision_rows.append(
            f"<tr><td><b>{_e(row['symbol'])}</b><br>{_decision_evidence_status(row['state'])}</td>"
            f"<td><b>{_e(row['factual_decision'])}</b><br><span class='paper-muted'>{_e(row['reason'])}</span></td>"
            f"<td>{profiles}</td><td>{_local_time(row['at'])}</td></tr>")
    rows_html="".join(decision_rows) or (
        "<tr><td colspan='4'>Aún no hay evidencia por decisión publicada. Esto indica que el pipeline está en "
        "preparación o no registró decisiones; no equivale a una decisión negativa del motor.</td></tr>")
    aggregate=evidence["aggregate"]
    aggregate_rows="".join(
        f"<tr><td>{_e(key)}</td><td>{_e(value)}</td></tr>"
        for key,value in list(aggregate.items())[:12]
    ) or "<tr><td colspan='2'>Sin evidencia acumulada publicada todavía.</td></tr>"
    loaded=len(evidence["rows"]); total=int(evidence["total_decisions"] or 0)
    range_text=("Mostrando 0 de 0" if not loaded else
                f"Mostrando 1-{min(10,loaded)} de {total}; usar «Mostrar 10 más» para avanzar.")
    return (
        "<div class='paper-card'><h2>Evidencia por decisión y perfiles SHADOW — histórica</h2>"
        "<div class='paper-grid'>"+cards+"</div>"
        "<div class='paper-notice'><b>Perfiles evaluados en modo SHADOW, sólo para análisis.</b> "
        "Conservador = referencia factual congelada. Balanceado = umbral de score 90%, spread máximo 110% y una confirmación menos. "
        "Agresivo = umbral 80%, spread máximo 125% y una confirmación menos. "
        "ninguno puede alterar ni autorizar órdenes; la decisión factual PAPER no se modifica.</div>"
        f"<p class='paper-muted'>{_e(range_text)}</p>"
        "<table class='paper-table counterfactual-main-table'><tr><th>Instrumento / evidencia</th>"
        "<th>Factual PAPER</th><th>Perfiles contrafácticos</th><th>Momento</th></tr>"
        +rows_html+"</table>"
        "<h3>Aprendizaje acumulado publicado</h3><table class='paper-table'><tr><th>Métrica</th><th>Valor</th></tr>"
        +aggregate_rows+"</table>"
        f"<p class='paper-muted'><b>Fuentes al momento de la decisión.</b> Fuente: {_e(evidence['source'])} · "
        f"publicado: {_local_time(evidence['generated_at'])} · política: {_e(evidence['policy'])}</p></div>")

def _current_source_health_panel():
    """Current source health, deliberately separate from decision-time evidence."""
    iol=truth_projection()['iol']
    quote=iol.get('quotes',{})
    families=iol.get('families',{})
    section_rows="".join(
        f"<tr><td>{_e(name)}</td><td>{_status(item.get('state'))}</td>"
        f"<td>{_e(item.get('raw_source_state'))}</td><td>{_local_time(item.get('as_of'))}</td></tr>"
        for name,item in sorted((families.get('sections') or {}).items())
    ) or "<tr><td colspan='4'>IOL no publicó secciones actuales; SOURCE_UNAVAILABLE.</td></tr>"
    return (
        "<section class='paper-card' id='learning-current-source-health'>"
        "<h2>Salud actual de fuentes</h2>"
        "<div class='paper-notice'><b>Esta sección es actual.</b> No reescribe el estado de las fuentes al momento de una decisión histórica.</div>"
        "<div class='paper-grid'>"
        +_card('IOL cotizaciones',quote.get('state','SOURCE_UNAVAILABLE'),
               f"{quote.get('total',0)} filas · {_local_time(quote.get('as_of'))}",
               'green' if quote.get('state') in {'LIVE','CACHE_FRESH'} else 'yellow')
        +_card('IOL familias',families.get('state','SOURCE_UNAVAILABLE'),
               f"LKG {_local_time(families.get('last_known_good_at'))}",
               'green' if families.get('state') in {'LIVE','CACHE_FRESH'} else 'yellow')
        +"</div><table class='paper-table'><tr><th>Sección</th><th>Estado operativo</th>"
         "<th>Estado de fuente</th><th>Dato observado</th></tr>"+section_rows+"</table>"
        "<p class='paper-muted'>Estados válidos: LIVE, CACHE_FRESH, CACHE_STALE y SOURCE_UNAVAILABLE. "
        "La caché last-known-good se identifica como caché; nunca se etiqueta LIVE.</p></section>"
    )


def learning_page():
    data=snapshot(include_quotes=False); _pnl,wins,wr=_trade_metrics(data["closed"])
    sample, per_currency = [], {}
    for position in data["closed"]:
        currency = str(position.get("currency") or "ARS").upper()
        if per_currency.get(currency, 0) < 100:
            sample.append(position)
            per_currency[currency] = per_currency.get(currency, 0) + 1
    expectancy = empirical_expectancy(sample, minimum_sample=30)
    expectancy_rows = "".join(
        f"<tr><td>{_e(item['currency'])}</td><td>{item['samples']}</td><td>{_e(item['win_rate_pct'])}%</td>"
        f"<td>{_result_amount(item['average_win'], item['currency'])}</td><td>{_result_amount(item['average_loss'], item['currency'], loss_magnitude=True)}</td>"
        f"<td>{_result_amount(item['empirical_expectancy'], item['currency'])}</td><td>{_e(item['profit_factor'] or 's/d')}</td>"
        f"<td>{_status(item['sample_state'])}</td></tr>" for item in expectancy
    ) or "<tr><td colspan='8'>Sin operaciones cerradas para calcular resultados empíricos.</td></tr>"
    latest_label=(_rows("SELECT MAX(label_timestamp) latest FROM paper_learning_samples") or [{}])[0].get('latest') if _table('paper_learning_samples') else None
    latest_close=(data["closed"][0].get('closed_at') if data["closed"] else None)
    cards="".join((
        _card("Etiquetado de cierres PAPER","EVENT-DRIVEN",
              "Una etiqueta nueva requiere un cierre; no ajusta estrategia ni parámetros automáticamente","gray"),
        _card("Muestras cerradas",len(data["closed"]),"Etiquetas para aprendizaje","green" if data["closed"] else "gray"),
        _card("Último cierre PAPER",_local_time(latest_close),"Fuente que habilita una nueva etiqueta","gray"),
        _card("Última etiqueta",_local_time(latest_label),"Puede permanecer sin cambios si no hubo cierres nuevos","gray"),
        _card("Win rate","s/d" if wr is None else f"{_locale_number(wr,1)}%",f"{wins}/{len(data['closed'])}","green" if wr is not None and wr>=50 else "red" if wr is not None else "gray"),
        *(_card(f"Resultado {item['currency']}", _amount(item["net_total"], item['currency']),
                "Neto de costos y slippage PAPER en su propia moneda",
                "green" if Decimal(item["net_total"])>0 else "red" if Decimal(item["net_total"])<0 else "gray")
          for item in expectancy),
    ))
    counterfactual = counterfactual_learning.read_bounded(as_of=datetime.now(TZ))
    cf_counts = counterfactual["counts"]
    cf_cards = "".join((
        _card("Contrafácticos verificables", sum(cf_counts[key] for key in ("WOULD_CONFIRM", "WOULD_WARN", "WOULD_REJECT")),
              "Sólo con decisión original y snapshot comparable", "gray"),
        _card("Confirmaría", cf_counts["WOULD_CONFIRM"], "Evidencia observacional; no reescribe la decisión", "green" if cf_counts["WOULD_CONFIRM"] else "gray"),
        _card("Advertiría / rechazaría", cf_counts["WOULD_WARN"] + cf_counts["WOULD_REJECT"],
              "Señales que la capa nueva habría marcado", "yellow" if (cf_counts["WOULD_WARN"] + cf_counts["WOULD_REJECT"]) else "gray"),
        _card("No evaluables", cf_counts["INSUFFICIENT_EVIDENCE"],
              "Nunca se inventa un resultado sin evidencia contemporánea", "yellow" if cf_counts["INSUFFICIENT_EVIDENCE"] else "green"),
    )) if cf_counts else _card("Contrafácticos", "Sin medición", counterfactual["reason"], "gray")
    cf_rows = "".join(
        f"<tr><td>{_e(row['candidate_id'])}</td><td><b>{_e(row['symbol'])}</b></td>"
        f"<td>{_status(row['original_decision'])}</td><td>{_status(row['outcome'])}</td>"
        f"<td>{_local_time(row['evidence_at'])}</td><td>{_e(row['reason'])}</td></tr>"
        for row in counterfactual["rows"]
    ) or "<tr><td colspan='6'>Aún no hay casos contrafácticos publicados. Las decisiones históricas no se reinterpretan.</td></tr>"
    counterfactual_panel = (
        "<div class='paper-card'><h2>Aprendizaje contrafáctico — observación</h2>"
        "<div class='paper-grid'>" + cf_cards + "</div>"
        "<div class='paper-notice'><b>Qué habría pasado.</b> Compara una decisión PAPER ya registrada con la información contemporánea nueva. "
        "Sólo admite un resultado cuando hay identificador, decisión original y snapshots comparables. "
        "No cambia decisiones pasadas, parámetros, riesgo ni rutas de órdenes.</div>"
        "<table class='paper-table'><tr><th>Candidato</th><th>Instrumento</th><th>Decisión original</th><th>Contrafáctico</th>"
        "<th>Evidencia</th><th>Motivo</th></tr>" + cf_rows + "</table>"
        f"<p class='paper-muted'>Fuente: {_e(counterfactual['source'])} · publicado: {_local_time(counterfactual.get('as_of'))}</p></div>"
    )
    body=(f"<h1>Aprendizaje del sistema</h1><div class='paper-grid'>{cards}</div>"
          "<div class='paper-notice'><b>Aprendizaje event-driven.</b> Cada compra simulada conserva señal, economía, riesgo, liquidez, resultado y lección. "
          "Sólo un nuevo cierre PAPER produce una nueva etiqueta; por eso una etiqueta antigua sin cierres posteriores no significa pipeline detenido. "
          "La expectativa mostrada es descriptiva y neta sobre fills PAPER cerrados; no prueba ventaja futura, no bloquea operaciones y no cambia parámetros automáticamente.</div>" + _decision_evidence_panel() + _current_source_health_panel() + counterfactual_panel
          + "<div class='paper-card'><h2>Expectativa empírica por moneda — últimas 100 cerradas</h2>"
          "<table class='paper-table'><tr><th>Moneda</th><th>Muestras</th><th>Win rate</th><th>Ganancia media</th>"
          "<th>Pérdida media</th><th>Expectativa por operación</th><th>Profit factor</th><th>Estado muestral</th></tr>"
          f"{expectancy_rows}</table><p class='paper-muted'>Menos de 30 muestras se marca como insuficiente; aun con 30 o más permanece observacional hasta validación fuera de muestra.</p></div>"
          )
    return _document("Aprendizaje",_spot_warning(data["spot_state"])+body)


def _porota_leaders_proxy():
    """Pulso propio sobre líderes observados; no replica ni nombra un índice."""
    focus = ("GGAL", "YPFD", "PAMP", "BMA", "BBAR", "SUPV", "CEPU", "AAPL")
    if not _table("market_snapshots"):
        return {"returns": [], "average": None, "breadth": "s/d", "as_of": None}
    placeholders = ",".join("?" for _ in focus)
    rows = _rows(f"""WITH ranked AS (
        SELECT symbol,trade_at,last,
               ROW_NUMBER() OVER (
                   PARTITION BY symbol ORDER BY julianday(trade_at) DESC,id DESC
               ) rn
        FROM market_snapshots
        WHERE symbol IN ({placeholders}) AND last_kind='TRADE' AND trade_at IS NOT NULL
      )
      SELECT symbol,trade_at,last FROM ranked WHERE rn<=2 ORDER BY symbol,rn""", focus)
    samples = {}
    for row in rows:
        values = samples.setdefault(row["symbol"], [])
        if row["trade_at"] not in {value[0] for value in values} and _num(row["last"]) > 0:
            values.append((row["trade_at"], _num(row["last"])))
    returns = []
    for symbol, values in samples.items():
        if len(values) >= 2 and values[1][1] > 0:
            returns.append({"symbol": symbol, "return": (values[0][1] / values[1][1] - 1) * 100,
                            "as_of": values[0][0]})
    returns.sort(key=lambda value: value["return"], reverse=True)
    if not returns:
        return {"returns": [], "average": None, "breadth": "s/d", "as_of": None}
    rising = sum(value["return"] > 0 for value in returns)
    falling = sum(value["return"] < 0 for value in returns)
    return {"returns": returns,
            "average": statistics.fmean(value["return"] for value in returns),
            "median": statistics.median(value["return"] for value in returns),
            "breadth": f"{rising} suben / {falling} bajan / {len(returns)-rising-falling} sin cambio",
            "as_of": max(value["as_of"] for value in returns)}


def financial_page():
    latest=_rows("""SELECT f.* FROM financial_series f JOIN (SELECT source,indicator,MAX(observed_date) d FROM financial_series GROUP BY source,indicator) x ON x.source=f.source AND x.indicator=f.indicator AND x.d=f.observed_date WHERE upper(COALESCE(f.source,'')) <> 'BCRA' ORDER BY f.source,f.indicator""") if _table("financial_series") else []
    values="".join(f"<tr><td><b>{_e(r['indicator'])}</b></td><td>{_e(r['value'])}</td><td>{_e(r['unit'])}</td><td>{_e(r['observed_date'])}</td><td>{_e(r['source'])}</td></tr>" for r in latest) or "<tr><td colspan='5'>Esperando el primer refresco oficial.</td></tr>"
    try:
        raw_monthly=_rows("""WITH closed_ars AS (
                             SELECT substr(date(datetime(closed_at,'-3 hours')),1,7) month,
                                    net_pnl FROM paper_positions
                             WHERE upper(status)='CLOSED' AND COALESCE(currency,'ARS')='ARS'
                         ), recent_months AS (
                             SELECT month FROM closed_ars GROUP BY month
                             ORDER BY month DESC LIMIT 24
                         ) SELECT c.month,c.net_pnl FROM closed_ars c
                         JOIN recent_months m ON c.month IS m.month
                         ORDER BY c.month DESC""") if _table("paper_positions") else []
        # SQLite CAST silently turns 'oops' and numeric prefixes into numbers.
        # Validate every raw ledger value before aggregating; one bad close
        # invalidates the WHOLE month, never merely the partial subtotal.
        monthly_totals = {}
        for row in raw_monthly:
            month = row["month"]
            current = monthly_totals.setdefault(month, Decimal("0"))
            if month is None:
                monthly_totals[month] = None
                continue
            if current is None:
                continue
            try:
                amount = decimal_amount(row["net_pnl"])
                if amount is None or not math.isfinite(float(amount)):
                    raise ValueError("unverified ledger PnL")
                total = current + amount
                if not total.is_finite() or not math.isfinite(float(total)):
                    raise ValueError("non-finite monthly PnL")
                monthly_totals[month] = total
            except (InvalidOperation, ValueError, TypeError, OverflowError):
                monthly_totals[month] = None
        monthly = [{"month": month, "pnl": str(total) if total is not None else None}
                   for month, total in monthly_totals.items()]
        spot_state="READY"
    except Exception:
        monthly=[]
        spot_state="UNAVAILABLE"
    ipc=_rows("SELECT substr(observed_date,1,7) month,value FROM financial_series WHERE indicator='IPC mensual INDEC' ORDER BY observed_date DESC LIMIT 24") if _table("financial_series") else []
    ipc_map={r['month']:r['value'] for r in ipc}
    compare="".join(f"<tr><td>{_e(r['month'])}</td><td>{_e(ipc_map.get(r['month'],'s/d'))}%</td><td class='{'positive' if _num(r['pnl'])>0 else 'negative' if _num(r['pnl'])<0 else 'neutral'}'>{'NO_VERIFICADO' if r['pnl'] is None else _money(r['pnl'])} ARS</td><td>NO COMPARABLE: falta rentabilidad porcentual del período</td></tr>" for r in monthly) or "<tr><td colspan='4'>Aún no hay meses cerrados.</td></tr>"
    proxy = _porota_leaders_proxy()
    proxy_value = "s/d" if proxy["average"] is None else ("+" if proxy["average"]>0 else "")+_locale_number(proxy['average'],2)+"%"
    median_value = "s/d" if proxy["average"] is None else ("+" if proxy["median"]>0 else "")+_locale_number(proxy['median'],2)+"%"
    proxy_asof = f"Última muestra {_local_time(proxy['as_of'])}"
    proxy_rows = "".join(f"<tr><td><b>{_e(r['symbol'])}</b></td><td class='{'positive' if r['return']>0 else 'negative' if r['return']<0 else 'neutral'}'>{'+' if r['return']>0 else ''}{_locale_number(r['return'],2)}%</td><td>{_local_time(r['as_of'])}</td></tr>" for r in proxy["returns"]) or "<tr><td colspan='3'>Esperando dos muestras de negocio por instrumento.</td></tr>"
    pulse_state=('green' if proxy['average'] is not None and proxy['average']>0 else
                 'red' if proxy['average'] is not None and proxy['average']<0 else
                 'gray')
    median_state=('green' if proxy['average'] is not None and proxy['median']>0 else
                  'red' if proxy['average'] is not None and proxy['median']<0 else
                  'gray')
    body=f"<h1>Información financiera</h1><p class='paper-muted'>Indicadores para preparar la operatoria diaria con datos observados y cálculos propios reproducibles.</p><div class='paper-grid'>{_card('Pulso Porota - líderes',proxy_value,proxy['breadth'],pulse_state,'negative' if pulse_state=='red' else 'positive' if pulse_state=='green' else 'neutral')}{_card('Mediana de líderes',median_value,proxy_asof,median_state,'negative' if median_state=='red' else 'positive' if median_state=='green' else 'neutral')}{_card('Actualización macro','12 horas','Caché local; la página no llama APIs','green')}</div><div class='paper-card'><h2>Componentes del pulso propio</h2><table class='paper-table'><tr><th>Instrumento</th><th>Variación entre muestras</th><th>Último negocio</th></tr>{proxy_rows}</table><p class='paper-muted'>Indicador interno equiponderado; sirve para amplitud y contexto. No representa un índice oficial ni reemplaza precios ejecutables.</p></div><div class='paper-card'><h2>Indicadores INDEC / datos.gob.ar</h2><table class='paper-table'><tr><th>Indicador</th><th>Valor</th><th>Unidad</th><th>Fecha</th><th>Fuente</th></tr>{values}</table></div><div class='paper-card'><h2>Inflación vs performance del bot</h2><table class='paper-table'><tr><th>Mes</th><th>Inflación mensual</th><th>PnL paper</th><th>Lectura</th></tr>{compare}</table></div><div class='paper-notice'>La comparación válida requiere rentabilidad porcentual del patrimonio PAPER y del pulso propio sobre períodos idénticos; se habilitará al completar el primer mes.</div>"
    return _document("Información financiera",_spot_warning(spot_state)+body,refresh=300)


_ACTION4_FILENAME = "rc6_action4_auditoria_latest.json"


def _action4_path() -> Path:
    root = (artifact_root(DB_PATH) / "reports").resolve()
    return (root / _ACTION4_FILENAME).resolve()


def _read_action4() -> dict:
    path = _action4_path()
    try:
        if not path.exists() or not path.is_file():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _action4_contains_sensitive_key(value) -> bool:
    forbidden = ("token", "secret", "password", "authorization", "private_key", "api_key")
    if isinstance(value, dict):
        for key, nested in value.items():
            key_text = str(key).lower()
            if any(word in key_text for word in forbidden):
                return True
            if _action4_contains_sensitive_key(nested):
                return True
    elif isinstance(value, list):
        return any(_action4_contains_sensitive_key(item) for item in value)
    return False


def _action4_report_card() -> str:
    payload = _read_action4()
    if not published_audit_is_safe(payload):
        return ("<div class='paper-card'><h2>Auditoría Action 4</h2>"
                "<p class='paper-muted'>NO_VERIFICADO: auditoría PAPER ausente o sin certificado de seguridad.</p></div>")
    window = payload.get("window") or {}
    origin = payload.get("origin") or {}
    separation = payload.get("separation") or {}
    daily = payload.get("dashboard_daily_report") or {}
    lessons = daily.get("lessons") if isinstance(daily.get("lessons"), list) else []
    lessons_html = "".join(f"<li>{_e(item)}</li>" for item in lessons) or "<li>Sin lecciones publicadas.</li>"
    return (
        "<article class='report-card'>"
        "<div class='report-card-head'><b>RC6_ACTION4</b>"
        f"<span>{_e(window.get('from_local'))} → {_e(window.get('to_local'))}</span></div>"
        f"<p><b>Estado:</b> {_e(payload.get('status'))} · "
        f"<b>Generado UTC:</b> {_e(payload.get('generated_at_utc'))}</p>"
        f"<p><b>Cerradas:</b> {_e(separation.get('executed_closed'))} · "
        f"<b>Abiertas simuladas:</b> {_e(separation.get('opened_simulated'))} · "
        f"<b>HOLD:</b> {_e(separation.get('hold'))} · "
        f"<b>BUY:</b> {_e(separation.get('buy'))}</p>"
        f"<p><b>Reporte diario asociado:</b> {_e(daily.get('periodo') or 'no disponible')} · "
        f"gates: {_e(daily.get('gate_final_counts') or 'no disponible')} · "
        f"eventos: {_e(daily.get('event_counts') or 'no disponible')}</p>"
        f"<p><b>Alcance:</b> {_e(daily.get('scope'))} · "
        f"{_e((daily.get('scope_evidence') or {}).get('positions') or 'sin evidencia de alcance')}</p>"
        f"<p><b>Lecciones verificables:</b></p><ul>{lessons_html}</ul>"
        f"<p class='paper-muted'>Origen: run {_e(origin.get('run_number') or origin.get('run_id'))} · "
        f"commit {_e(origin.get('commit'))}</p>"
        "<div class='report-card-actions'>"
        "<a class='paper-action' href='/api/reports/action4'>Descargar auditoría JSON</a>"
        "</div></article>"
    )


def reports_page():
    reports=_rows("SELECT * FROM report_registry ORDER BY period_key DESC,period_type") if _table("report_registry") else []
    today=datetime.now(TZ).date().isoformat()
    # IA intradía/paquetes IA: legado deprecado. No forman parte de la operación HF6-v2.
    recent_cutoff=(datetime.now(TZ).date()-timedelta(days=7)).isoformat()
    reports=[r for r in reports if not any(str(r.get(key) or '').strip().upper() == 'IA_SEMANAL' for key in ('period_type', 'report_type'))
             and (r.get('period_type')!='DIARIO' or r.get('period_key','')>=recent_cutoff)]
    body=("<h1>Reportes</h1>"
          "<p class='paper-muted'>Reportes operativos PAPER. La experiencia principal usa tarjetas verticales para tablet/móvil.</p>"
          + _action4_report_card()
          + report_cards_html(reports)
          + "<div class='paper-notice'>Se muestran los reportes diarios recientes y la auditoría Action 4. "
            "Los artefactos IA heredados permanecen sólo por trazabilidad y no participan de HF6-v2.</div>")
    return _document("Reportes",body,refresh=300)


def _sre_current_probe_state(snap, job, now=None):
    """Health needs the current attempt AND its matching fresh snapshot."""
    now = now or datetime.now(TZ)
    if job.get("state") == "ROJO":
        return "ROJO"
    try:
        measured, attempt = (datetime.fromisoformat(str(value).replace("Z","+00:00"))
                             for value in (snap.get("measured_at"), job.get("last_run_at")))
        if (measured.tzinfo is None or attempt.tzinfo is None
                or not 0 <= (now-measured).total_seconds() <= 300
                or not 0 <= (now-attempt).total_seconds() <= 300
                or measured > attempt):
            return "NO_VERIFICADO"
    except (ValueError,TypeError):
        return "NO_VERIFICADO"
    status=job.get("state")
    return status if snap.get("state")==status and status in ("VERDE","AMARILLO") else "NO_VERIFICADO"


def sre_page(section="overview"):
    nav="<div class='subnav'>"+"".join(f"<a href='/sre?section={k}'>{v}</a>" for k,v in (("overview","Resumen"),("database","Base de datos"),("backups","Backups"),("infrastructure","Infraestructura"),("performance","Performance")))+"</div>"
    snap=(_rows("SELECT * FROM sre_snapshots ORDER BY id DESC LIMIT 1") or [{}])[0] if _table("sre_snapshots") else {}
    backups=_rows("SELECT * FROM backup_runs ORDER BY id DESC LIMIT 30") if _table("backup_runs") else []
    job=(_rows("SELECT * FROM operational_jobs WHERE job_key='SRE_SNAPSHOT'") or [{}])[0] if _table("operational_jobs") else {}
    current=_sre_current_probe_state(snap,job)
    current_color={"VERDE":"green","AMARILLO":"yellow","ROJO":"red","NO_VERIFICADO":"gray"}[current]
    current_note=("Último intento local falló; mediciones anteriores no acreditan salud actual"
                  if current=="ROJO" else "Recibo local fresco del SRE" if current in ("VERDE","AMARILLO")
                  else "Recibo local ausente, vencido o no conciliado")
    probe_card=_card("SRE actual",current,current_note+" · "+_local_time(job.get("last_run_at")),current_color)
    sample_label=(" · histórico/no acreditado" if current not in ("VERDE","AMARILLO") else "")
    def metric_color(good):
        return ("red" if not good else current_color) if current in ("VERDE","AMARILLO") else current_color
    db_mb=(_num(snap.get('db_bytes'))+_num(snap.get('wal_bytes')))/1048576; free_pct=_num(snap.get('disk_free_bytes'))/_num(snap.get('disk_total_bytes'),1)*100
    if section=="backups":
        # RC4: SRE y Sistema consumen la misma matriz de cobertura. No mantener dos verdades
        # distintas donde una vista sólo expone observer_v17.db.
        content=backups_content().replace("<h1>Cobertura de backups</h1>","<h2>Backups y restauración — cobertura completa</h2>",1)
    elif section=="database":
        try:
            raw_sre=json.loads(snap.get("payload_json") or "{}") if snap else {}
            sre_payload=raw_sre if isinstance(raw_sre,dict) else {}
        except (ValueError,TypeError):
            sre_payload={}
        counts=sre_payload.get("tables",{})
        counts=counts if isinstance(counts,dict) else {}
        count_scope=sre_payload.get("table_count_scope")
        count_note=("Conteos auxiliares diferidos al cierre; salud SQLite continúa durante rueda."
                    if count_scope=="DEFERRED_POSTCLOSE" else
                    "Sólo se muestran conteos efectivamente persistidos en el snapshot.")
        query_scope=("Lectura del estado nativo; objetivo menor a 250 ms"
                     if sre_payload.get("query_scope")=="NATIVE_OBSERVER_STATE_READ" else
                     "Medición histórica; alcance original no certificado")
        schema=_rows("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        rows="".join(f"<tr><td>{_e(r['name'])}</td><td>{_e(counts.get(r['name']) if counts.get(r['name']) is not None else 'no contado en snapshot')}</td><td><code>{_e(r.get('sql'))}</code></td></tr>" for r in schema)
        wal_mb=_num(snap.get("wal_bytes"))/1048576
        query_ms=_num(snap.get("db_query_ms"))
        integrity=snap.get("db_integrity","sin medición")
        delegated=integrity=="DELEGATED_TO_RC6_FULL_DB_INTEGRITY"
        integrity_state=metric_color(integrity=="ok") if not delegated else "red" if current=="ROJO" else "yellow"
        cards="".join((
            _card("SQLite + WAL",f"{_locale_number(db_mb,2)} MB",f"WAL {_locale_number(wal_mb,2)} MB"+sample_label,"gray"),
            _card("Integridad","Delegada a control postcierre" if delegated else integrity,
                  "Este snapshot no prueba integridad completa" if delegated else "Resultado persistido",integrity_state),
            _card("Latencia consulta",f"{_locale_number(query_ms,2)} ms" if snap else "Sin medición",query_scope+sample_label,
                  metric_color(query_ms<250) if snap else "gray"),
        ))
        content=f"<h2>Base de datos</h2><div class='paper-grid'>{cards}</div><div class='paper-card'><p>{_e(count_note)}</p><table class='paper-table'><tr><th>Tabla</th><th>Filas</th><th>Esquema</th></tr>{rows}</table></div>"
    elif section=="performance":
        cycles=_rows("SELECT * FROM universe_cycle_metrics ORDER BY id DESC LIMIT 100") if _table("universe_cycle_metrics") else []
        durations=[_num(r['duration_seconds']) for r in cycles]; failures=sum(int(r['failed_count']) for r in cycles); selected=sum(int(r['selected_count']) for r in cycles)
        p95=sorted(durations)[max(0,int(len(durations)*.95)-1)] if durations else 0
        failure_rate=failures/max(1,selected)
        memory_bytes=_num(snap.get("memory_rss_bytes"))
        cards="".join((
            _card("Duración p95 del ciclo",f"{_locale_number(p95,2)} s","Presupuesto: 75% del intervalo","green" if p95<REFRESH_SECONDS*.75 else "red"),
            _card("Errores de instrumentos",f"{failures}/{selected}",f"{_locale_number(failure_rate*100,1)}%","green" if failure_rate<.05 else "red"),
            _card("Memoria observador",f"{_locale_number(memory_bytes/1048576,1)} MB","Máximo residente"+sample_label,metric_color(memory_bytes<512*1048576)),
        ))
        content=f"<h2>Performance</h2><div class='paper-grid'>{cards}</div>"
    elif section=="infrastructure":
        disk_free_gb=_num(snap.get("disk_free_bytes"))/1073741824
        cards="".join((
            _card("Disco libre",f"{_locale_number(free_pct,1)}%",f"{_locale_number(disk_free_gb,2)} GB libres"+sample_label,metric_color(free_pct>=20)),
            _card("Dashboard","Página accesible","La vista no certifica disponibilidad 24x7","gray"),
            _card("Observador","PRODUCTION_PAPER","Modo esperado; consultar el recibo físico de runtime","gray"),
        ))
        content=f"<h2>Infraestructura</h2><div class='paper-grid'>{cards}</div>"
    else:
        last_backup=backups[0] if backups else {}
        integrity=snap.get("db_integrity","sin medición")
        query_ms=_num(snap.get("db_query_ms"),999)
        cards="".join((
            _card("Base","Integridad delegada postcierre" if integrity=="DELEGATED_TO_RC6_FULL_DB_INTEGRITY" else integrity,f"{_locale_number(db_mb,2)} MB"+sample_label,metric_color(integrity=="ok") if integrity!="DELEGATED_TO_RC6_FULL_DB_INTEGRITY" else "red" if current=="ROJO" else "yellow"),
            _card("Último backup",_local_time(last_backup.get("created_at")),last_backup.get("restore_test","sin prueba"),"green" if last_backup.get("state")=="VERDE" else "red"),
            _card("Disco libre",f"{_locale_number(free_pct,1)}%","Alerta debajo de 20%"+sample_label,metric_color(free_pct>=20)),
            _card("Consulta DB",f"{_locale_number(query_ms,2)} ms","Performance persistida"+sample_label,metric_color(query_ms<250)),
        ))
        content=f"<h2>Resumen SRE</h2><div class='paper-grid'>{cards}</div>"
    return _document("SRE",f"<h1>SRE e infraestructura</h1>{nav}<div class='paper-grid'>{probe_card}</div>{content}",refresh=60)


def telegram_page():
    jobs=_rows("SELECT * FROM operational_jobs WHERE job_key LIKE 'TELEGRAM%' ORDER BY last_run_at DESC LIMIT 30") if _table("operational_jobs") else []
    report=_report_state("telegram"); rows="".join(f"<tr><td>{_e(r['job_key'])}</td><td>{_health_status(r['state'])}</td><td>{_local_time(r['last_run_at'])}</td><td>{_e(r['detail'])}</td></tr>" for r in jobs) or "<tr><td colspan='4'>Aún no hay cierre enviado en esta base.</td></tr>"
    body=f"<h1>Telegram</h1><div class='paper-grid'>{_card('Canal',report[0],report[1],'green' if report[0]=='VERDE' else 'red' if report[0]=='ROJO' else 'gray')}{_card('Autorización paper','NO APLICA','La simulación no espera autorización por Telegram','green')}</div><div class='paper-card'><h2>Resúmenes de cierre</h2><table class='paper-table'><tr><th>Evento</th><th>Estado</th><th>Hora</th><th>Detalle</th></tr>{rows}</table></div>"
    data=snapshot(include_quotes=False); worker=data['notification_worker']
    notices=_rows('SELECT * FROM paper_notification_outbox ORDER BY id DESC LIMIT 100') if _table('paper_notification_outbox') else []
    worker_state=worker.get('state','NOT_STARTED')
    try:
        if not 0 <= (datetime.now(TZ)-datetime.fromisoformat(worker['heartbeat_at'])).total_seconds() <= 30:
            worker_state='STALE'
    except (KeyError,ValueError,TypeError):
        worker_state='UNKNOWN'
    delivery=''.join(f"<tr><td>{_e(r['event_key'])}</td><td>{_e(r['state'])}</td>"
        f"<td>{r['attempts']}</td><td>{_local_time(r['sent_at'])}</td><td>{_e(r['last_error'])}</td></tr>" for r in notices)
    body+=("<div class='paper-card'><h2>Cola persistente de avisos</h2>"
        f"<p>Proceso: {_e(worker_state)} · {_e(worker.get('detail',''))}</p>"
        "<p>PENDING espera; SENDING está en vuelo; SENT tiene ACK; DEAD requiere revisión. "
        "Un envío de resultado incierto puede repetirse con el mismo ID. No repite operaciones.</p>"
        "<table class='paper-table'><tr><th>ID</th><th>Estado</th><th>Intentos</th><th>ACK recibido</th><th>Error</th></tr>"
        +(delivery or "<tr><td colspan='5'>Sin avisos nuevos.</td></tr>")+"</table></div>")
    return _document("Telegram",body,refresh=60)


def live_page(*, offset=0, limit=10, closed_offset=0, decision_offset=None):
    now=datetime.now(TZ)
    limit=max(1,min(10,int(limit)))
    closed_offset=max(0,int(closed_offset))
    decision_offset=max(0,int(offset if decision_offset is None else decision_offset))
    data=_live_session_snapshot(closed_offset=closed_offset,limit=limit)
    state=data['state']; positions=data.get('open',[]); closed=data.get('closed',[])
    closed_total=int(data.get('closed_total') or 0)
    intents={r.get('paper_id'):r for r in data.get('exit_intents',[])}

    gates=[]
    if _table('trade_gate_evaluations') and _table('candidate_identity_v2'):
        gates=live_policy.rows_for_today(_rows("""SELECT g.* FROM trade_gate_evaluations g
          WHERE EXISTS (
              SELECT 1 FROM candidate_identity_v2 r
              WHERE r.ticker=g.symbol AND r.can_simulate=1 AND upper(r.status)='AVAILABLE'
          )
          ORDER BY g.evaluated_at DESC,g.id DESC LIMIT 500"""),'evaluated_at',now=now)
    gate_by_paper={r.get('paper_id'):r for r in gates if r.get('paper_id')}
    gate_by_symbol={}
    for row in gates:
        gate_by_symbol.setdefault(row.get('symbol'),row)

    open_details=[]
    for pos in positions:
        mark=_position_mark(pos); pnl,kind=_position_display_pnl(pos,mark)
        freshness,age=_mark_freshness(mark,now)
        cls='positive' if pnl>0 else 'negative' if pnl<0 else 'neutral'
        verdict='GANANCIA' if pnl>0 else 'PÉRDIDA' if pnl<0 else 'NEUTRO'
        intent=intents.get(pos.get('paper_id'),{})
        gate=gate_by_paper.get(pos.get('paper_id')) or gate_by_symbol.get(pos.get('symbol'),{})
        features=_features(pos.get('features_json'))
        economics=features.get('economics') if isinstance(features.get('economics'),dict) else {}
        variables=''.join(f"<tr><td>{_e(k)}</td><td>{_e(v)}</td></tr>" for k,v in sorted(features.items()))
        age_text='s/d' if age is None else f'{_locale_number(age,1)} s'
        open_details.append(
            f"<details class='paper-trade'><summary data-trade-id='{_e(pos.get('paper_id'))}'>"
            f"{_e(pos.get('symbol'))} · {_e(pos.get('currency'))} · "
            f"<span class='{cls}'>{verdict} · P&amp;L {_amount(pnl, pos.get('currency'))}</span> · "
            f"actualizado {_local_time(mark.get('book_at') or mark.get('observed_at'))} · {_status(freshness)}</summary>"
            "<div class='trade-body'>"
            f"<p><b>Entrada:</b> {_amount(pos.get('entry_price'), pos.get('currency'))} · <b>Mark:</b> {_amount(mark.get('bid') or mark.get('last'), pos.get('currency'))} · "
            f"<b>Fuente mark:</b> {_e(mark.get('mark_source','s/d'))} · <b>Edad:</b> {_e(age_text)}.</p>"
            f"<p><b>Valuación:</b> {_e(kind)} · <b>Stop:</b> {_amount(pos.get('stop_price'), pos.get('currency'))} · <b>Target:</b> {_amount(pos.get('target_price'), pos.get('currency'))}.</p>"
            f"<p><b>Supervisión de salida:</b> {_status(intent.get('state','SIN_SUPERVISION'))} · {_local_time(intent.get('supervised_at'))}.</p>"
            "<h3>Por qué fue aceptada</h3>"
            "<table class='paper-table'><tr><th>Técnico</th><th>Patrimonial/liquidez</th><th>Resultado</th><th>Motivo</th></tr>"
            f"<tr><td>{_status(gate.get('technical_gate','SIN_REGISTRO'))}</td>"
            f"<td>{_status(gate.get('patrimonial_gate','SIN_REGISTRO'))}</td>"
            f"<td>{_status(gate.get('final_result',pos.get('status')))}</td><td>{_e(gate.get('reason','Sin gate persistido'))}</td></tr></table>"
            f"{_stop_forensic(pos)}"
            "<h3>Variables/evidencia de entrada</h3><table class='paper-table'><tr><th>Variable</th><th>Valor</th></tr>"
            f"{variables}</table><h3>Lección aprendida</h3><p>{_e(_trade_lesson(pos))}</p></div></details>"
        )

    closed_rows=[]
    for pos in closed:
        pnl=_num(pos.get('net_pnl')); cls='positive' if pnl>0 else 'negative' if pnl<0 else 'neutral'
        gate=gate_by_paper.get(pos.get('paper_id')) or gate_by_symbol.get(pos.get('symbol'),{})
        closed_rows.append(
            f"<details class='paper-trade' data-porota-server-page-record='1'><summary>{_e(pos.get('symbol'))} · {_local_time(pos.get('closed_at'))} · "
            f"<span class='{cls}'>{_amount(pnl, pos.get('currency'))}</span> · {_e(pos.get('close_reason'))}</summary>"
            f"<div class='trade-body'><p><b>Entrada:</b> {_amount(pos.get('entry_price'), pos.get('currency'))} · <b>Salida:</b> {_amount(pos.get('exit_price'), pos.get('currency'))}. "
            f"<b>Aceptación original:</b> {_e(gate.get('reason','sin gate persistido'))}</p>"
            f"<h3>Lección aprendida</h3><p class='{cls}'>{_e(_trade_lesson(pos))}</p></div></details>"
        )

    close_counts = data.get("close_counts") or Counter()
    close_reason_html = (
        "<div class='paper-card'><h3>Causas de cierre persistidas</h3>"
        "<p class='paper-muted'>Se muestra la causa guardada por el motor; esta vista no convierte STOP/TARGET en EOD ni completa motivos faltantes.</p>"
        f"<p>{_e(' · '.join(f'{key}: {value}' for key, value in sorted(close_counts.items())) if close_counts else 'Sin cierres hoy.')}</p></div>"
    )

    # paper_decisions es el stream vivo. trade_gate_evaluations es event-driven:
    # sólo existe después de una decisión BUY que alcanzó los gates. Un gate viejo
    # nunca debe ocultar HOLD/abstenciones nuevas del motor.
    decision_rows=[]
    # Fail-closed también en presentación: sólo identidades RUNTIME_READY.
    if _table('paper_decisions') and _table('candidate_identity_v2'):
        live_day="date(datetime(d.decided_at,'-3 hours'))=date(datetime('now','-3 hours'))"
        decision_count_rows=_rows(
            f"""SELECT COUNT(*) n FROM paper_decisions d
                WHERE {live_day} AND EXISTS (
                    SELECT 1 FROM candidate_identity_v2 r
                    WHERE r.ticker=d.symbol AND r.can_simulate=1 AND upper(r.status)='AVAILABLE'
                )"""
        )
        decision_total=int(
            ((decision_count_rows[0].get("n") if decision_count_rows else 0) or 0)
        )
        live_decisions=_rows(
            f"""SELECT d.decided_at,d.symbol,d.action,d.score,d.reason
                FROM paper_decisions d
                WHERE {live_day} AND EXISTS (
                    SELECT 1 FROM candidate_identity_v2 r
                    WHERE r.ticker=d.symbol AND r.can_simulate=1 AND upper(r.status)='AVAILABLE'
                )
                ORDER BY d.decided_at DESC,d.id DESC LIMIT ? OFFSET ?""",
            (limit,decision_offset))
    else:
        decision_total=0
        live_decisions=[]
    for row in live_decisions:
        action=str(row.get('action') or '').upper()
        gate=gate_by_symbol.get(row.get('symbol')) if action=='BUY' else None
        technical=_status(gate.get('technical_gate')) if gate else '—'
        patrimonial=_status(gate.get('patrimonial_gate')) if gate else '—'
        explanation=str(row.get('reason') or '')
        if gate and gate.get('reason') and str(gate.get('reason')) not in explanation:
            explanation=(explanation+' · gate: '+str(gate.get('reason'))).strip(' ·')
        decision_rows.append(
            f"<tr data-porota-server-page-record='1'><td>{_local_time(row.get('decided_at'))}</td><td><b>{_e(row.get('symbol'))}</b></td>"
            f"<td>{_status(action)}</td><td>{technical}</td><td>{patrimonial}</td>"
            f"<td>{_e(explanation)}</td></tr>"
        )
    if not decision_rows and decision_total == 0:
        decision_total=len(gates)
        for row in gates[decision_offset:decision_offset+limit]:
            result=str(row.get('final_result') or '')
            label='ACEPTADA' if result=='OPENED_SIMULATED' else 'RECHAZADA/BLOQUEADA'
            decision_rows.append(
                f"<tr data-porota-server-page-record='1'><td>{_local_time(row.get('evaluated_at'))}</td><td><b>{_e(row.get('symbol'))}</b></td>"
                f"<td>{_status(label)}</td><td>{_status(row.get('technical_gate'))}</td>"
                f"<td>{_status(row.get('patrimonial_gate'))}</td><td>{_e(row.get('reason'))}</td></tr>"
            )
    def _live_pager(kind,current,total):
        current=max(0,int(current)); total=max(0,int(total))
        shown=min(total,current+limit)
        start=0 if total==0 else current+1
        params={"closed_offset":closed_offset,"decision_offset":decision_offset}
        links=[f"<span class='paper-muted'>Mostrando {start}-{shown} de {_locale_number(total,0)}</span>"]
        if current>0:
            params[kind]=max(0,current-limit)
            links.append("<a class='paper-action' href='/en-vivo?"+
                         "&".join(f"{k}={v}" for k,v in params.items())+
                         f"#{'porota-live-closed' if kind=='closed_offset' else 'porota-live-decisions'}'>Anterior</a>")
        if shown<total:
            params[kind]=current+limit
            links.append("<a class='paper-action' href='/en-vivo?"+
                         "&".join(f"{k}={v}" for k,v in params.items())+
                         f"#{'porota-live-closed' if kind=='closed_offset' else 'porota-live-decisions'}'>Mostrar más</a>")
        return "<nav class='compact-pager' aria-label='Paginación'>"+ "".join(links)+"</nav>"

    closed_pager=_live_pager("closed_offset",closed_offset,closed_total)
    decision_pager=_live_pager("decision_offset",decision_offset,decision_total)

    settlement_diag_html=""
    try:
        import cr_pending_settlement_diagnostics_hf6 as settlement_diag
        class _SettlementStore:
            def connect(self): return _conn()
        diag=settlement_diag.snapshot(_SettlementStore(),as_of=now.isoformat())
        counts=diag.get('counts',{}) if isinstance(diag,dict) else {}
        rows_diag=diag.get('rows',[]) if isinstance(diag,dict) else []
        active_states={'PENDING_EXPECTED','PENDING_CONFIRMATION'}
        active_pending=[r for r in rows_diag if str(r.get('state') or '') in active_states]
        released_count=(int(counts.get('AVAILABLE_NOW',0) or 0)+
                        int(counts.get('AVAILABLE_AFTER_FULL_SETTLEMENT_DATE',0) or 0))
        items=[]
        for item in active_pending[:10]:
            items.append(
                f"<tr><td>{_e(item.get('ticker'))}</td><td>{_e(item.get('currency'))}</td>"
                f"<td>{_e(item.get('settlement'))}</td><td data-wrap='true'>{_status(item.get('state'))}</td>"
                f"<td data-wrap='true'>{_e(item.get('origin') or '—')}</td><td data-wrap='true'>{_e(item.get('reference') or '—')}</td>"
                f"<td data-wrap='true'>{_e(item.get('expected_business_date') or '—')}</td>"
                f"<td data-wrap='true'>{_e(item.get('available_at') or 'PENDIENTE')}</td>"
                f"<td>{_e(item.get('net_proceeds'))}</td></tr>")
        settlement_diag_html=(
            "<div class='paper-card'><h2>Liquidaciones pendientes</h2>"
            f"<p>Diagnóstico: <b>{_e(diag.get('diagnosis','UNKNOWN'))}</b> · "
            f"esperadas {_e(counts.get('PENDING_EXPECTED',0))} · "
            f"confirmación pendiente {_e(counts.get('PENDING_CONFIRMATION',0))} · "
            f"ya liberadas/no listadas {_e(released_count)}.</p>"
            "<p class='paper-muted'>En PAPER, T+1 sin cutoff contractual confirmado permanece bloqueado "
            "durante toda la fecha hábil esperada. Si esa fecha puede demostrarse, al comenzar el día "
            "calendario siguiente deja de contarse como pendiente por la frontera conservadora; no se "
            "inventa una hora intradía del broker.</p>"
            "<table class='paper-table'><tr><th>Ticker</th><th>Moneda</th><th>Plazo</th><th>Estado</th>"
            "<th>Origen</th><th>Referencia</th><th>Fecha hábil esperada</th><th>Disponible desde</th><th>Neto</th></tr>"+
            (''.join(items) or "<tr><td colspan='9'>Sin liquidaciones pendientes.</td></tr>")+"</table></div>")
    except Exception as exc:
        settlement_diag_html=("<div class='paper-card'><h2>Liquidaciones pendientes</h2>"
                              f"<div class='paper-warning'>{_e(type(exc).__name__+': '+str(exc))}</div></div>")

    scalp_worker=(_rows("SELECT * FROM intraday_scalping_worker_state WHERE id=1") or [{}])[0] if _table('intraday_scalping_worker_state') else {}
    scalp_recent=(_rows("SELECT COUNT(*) n FROM scalping_candidates WHERE julianday(evaluated_at)>=julianday(?)",
                        ((now-timedelta(hours=1)).isoformat(),)) or [{'n':0}])[0]['n'] if _table('scalping_candidates') else 0

    workers=[]
    for label,table in (("Supervisor de salidas","paper_supervisor_state"),
                        ("Lector de libros de salida","paper_exit_reader_state"),
                        ("Velas","candle_worker_state"),
                        ("Scalping","intraday_scalping_worker_state"),
                        ("Telegram","paper_notification_worker")):
        row=(_rows(f"SELECT * FROM {table} WHERE id=1") or [{}])[0] if _table(table) else {}
        heartbeat=row.get('heartbeat_at'); age=None
        try: age=(now-aware_datetime(heartbeat).astimezone(TZ)).total_seconds()
        except (ValueError,TypeError): pass
        workers.append(f"<tr><td>{_e(label)}</td><td>{_status(row.get('state','NOT_STARTED'))}</td>"
                       f"<td>{_local_time(heartbeat)}</td><td>{_e('s/d' if age is None else f'{_locale_number(age,1)} s')}</td>"
                       f"<td>{_e(row.get('detail'))}</td></tr>")

    cards=''.join((
      _card('Operaciones abiertas',len(positions),'Lo primero de /vivo: dinero PAPER y marks actuales','green' if positions else 'gray'),
      _card('Cerradas hoy',closed_total,f'{closed_total} disponibles; 10 visibles por tanda','green' if closed_total else 'gray'),
      _card('PPI autenticación',state.get('ppi_auth','UNKNOWN'),f"Último mercado {_local_time(state.get('last_market_data_at'))}",'green' if state.get('ppi_auth')=='OK' else 'yellow'),
      _real_orders_local_card(state.get('real_orders_sent')),
    ))
    freshness=("<div class='paper-notice' aria-label='Freshness de En vivo'><b>Timestamps y freshness:</b> "
               f"vista generada {_local_time(now.isoformat())} · heartbeat {_local_time(state.get('heartbeat_at'))} · "
               f"último dato de mercado {_local_time(state.get('last_market_data_at'))}. "
               "Los horarios se muestran en America/Argentina/Buenos_Aires.</div>")
    body=(f"<h1>En vivo — operaciones primero</h1>{freshness}<div class='paper-grid'>{cards}</div>"
          "<div class='paper-card'><h2>1. Operaciones abiertas ahora</h2><p class='paper-muted'>P&amp;L, marca y freshness visibles; abrir la flecha para gates y variables.</p>"+
          (''.join(open_details) or "<p>Sin posiciones abiertas.</p>")+"</div>"
          "<div class='paper-card' id='porota-live-closed'><h2>2. Operaciones cerradas hoy</h2>"+
          (''.join(closed_rows) or "<p>Sin operaciones cerradas hoy.</p>")+closed_pager+"</div>"+
          close_reason_html+settlement_diag_html+
          "<div class='paper-card'><h2>3. Decisiones en vivo — BUY / HOLD / abstenciones</h2>"
          "<p class='paper-muted'>Fuente primaria: paper_decisions. Los gates técnico/patrimonial son event-driven y sólo aparecen cuando una señal BUY alcanza esa etapa; un gate antiguo no significa que el motor esté detenido.</p>"
          "<table id='porota-live-decisions' class='paper-table'>"
          "<tr><th>Hora</th><th>Instrumento</th><th>Decisión</th><th>Técnico</th><th>Patrimonial</th><th>Explicación</th></tr>"+
          (''.join(decision_rows) or "<tr><td colspan='6'>Sin decisiones de hoy.</td></tr>")+"</table>"+
          decision_pager+"<a class='paper-action' href='/en-vivo'>Actualizar ahora</a></div>"
          )
    return _document("En vivo",body,refresh=0)


def _paper_history_by_family(normalize_family):
    """Historial PAPER separado de la readiness contractual actual."""
    history = {}
    if not _table("paper_positions"):
        return history
    rows = _rows(
        """SELECT asset_class,COUNT(*) AS positions,
                  MIN(opened_at) AS first_opened,MAX(COALESCE(closed_at,opened_at)) AS last_seen
           FROM paper_positions
           GROUP BY asset_class"""
    )
    for row in rows:
        family = normalize_family(row.get("asset_class"))
        item = history.setdefault(family, {"positions": 0, "first_opened": None, "last_seen": None})
        item["positions"] += int(row.get("positions") or 0)
        item["first_opened"] = min(
            value for value in (item["first_opened"], row.get("first_opened")) if value
        ) if (item["first_opened"] or row.get("first_opened")) else None
        item["last_seen"] = max(
            value for value in (item["last_seen"], row.get("last_seen")) if value
        ) if (item["last_seen"] or row.get("last_seen")) else None
    return history


def _family_ux_snapshot(families, *, truth=None, paper_history=None):
    requested=tuple(dashboard_truth_projection.normalize_family(x) for x in families)
    if not requested:
        return []
    truth=truth or truth_projection()
    authority={item['family']:item for item in truth['readiness']['families']}
    contracts={item['family']:item for item in truth['contract']['families']}
    paper_history=(paper_history if paper_history is not None else
                   _paper_history_by_family(dashboard_truth_projection.normalize_family))
    result=[]
    for family in requested:
        item=authority.get(family,{})
        contract=contracts.get(family,{})
        ready=int(item.get('runtime_ready') or 0)
        total=int(item.get('candidate_total') or 0)
        paused=int(item.get('paused_explicit') or 0)
        result.append({
            'family':family,
            'label':FAMILY_LABELS.get(family) or (FAMILY_LABELS.get('ON') if family=='OBLIGACIONES' else family) or family,
            'state':item.get('state','NO_VERIFICADO'),
            'observed':int(item.get('catalog_total') or 0),
            'catalog_available':int(item.get('catalog_available') or 0),
            'candidate_total':total,
            'ready':ready,
            'paused':paused,
            'evidence_v2':int(contract.get('evidence_rows') or 0),
            'contract_identities':int(contract.get('identities') or 0),
            'contract_sources':int(contract.get('sources') or 0),
            'evidence_at':contract.get('as_of'),
            'readiness_at':item.get('readiness_as_of'),
            'paper_history':paper_history.get(family,{}),
        })
    return result


def _family_ux_table(families):
    rows=[]
    for item in _family_ux_snapshot(families):
        history=item.get('paper_history') or {}
        history_label=(f"{history.get('positions',0)} posiciones históricas · "
                       f"última {_local_time(history.get('last_seen'))}"
                       if history.get('positions') else 'Sin historial PAPER')
        detail=('RUNTIME_READY desde candidate_identity_v2' if item['ready'] else
                'PAUSED_EXPLICIT según candidate_identity_v2; revisar detalle por instrumento')
        evidence_label=(f"{_locale_number(item['contract_identities'],0)} identidades · "
                        f"{_locale_number(item['evidence_v2'],0)} filas · {_locale_number(item['contract_sources'],0)} fuentes · "
                        f"observada {_local_time(item.get('evidence_at'))}")
        rows.append(
            f"<tr><td><b>{_e(item['label'])}</b></td><td>{_status(item['state'])}</td>"
            f"<td>{_locale_number(item['catalog_available'],0)}/{_locale_number(item['observed'],0)}</td>"
            f"<td>{_e(evidence_label)}</td><td>{_locale_number(item['ready'],0)}/{_locale_number(item['candidate_total'],0)}</td>"
            f"<td>{_locale_number(item['paused'],0)}</td><td>{_e(history_label)}</td>"
            f"<td>{_local_time(item.get('readiness_at'))}</td><td>{_e(detail)}</td></tr>")
    return ''.join(rows) or "<tr><td colspan='9'>Sin evidencia para este grupo.</td></tr>"



def _local_day_for_dashboard(value):
    try:
        return aware_datetime(value).astimezone(TZ).date()
    except (ValueError, TypeError):
        return None


def _trading_motor_summary():
    """Resumen liviano de hoy para unir Trading y Motor."""
    now = datetime.now(TZ)
    positions = _rows("SELECT * FROM paper_positions ORDER BY COALESCE(closed_at, opened_at) DESC LIMIT 1000") if _table("paper_positions") else []
    positions = [row for row in positions
        if any(_local_day_for_dashboard(row.get(field)) == now.date() for field in ("opened_at", "closed_at"))]
    open_count = sum(str(row.get("status")) == "OPEN" for row in positions)
    closed_count = sum(str(row.get("status")) == "CLOSED" for row in positions)
    position_rows = "".join(
        f"<tr><td>{_local_time(row.get('opened_at'))}</td><td><b>{_e(row.get('symbol'))}</b></td>"
        f"<td>{_e(row.get('asset_class'))}</td><td>{_status(row.get('status'))}</td>"
        f"<td>{_e(row.get('close_reason') or '—')}</td><td>{_result_amount(row.get('net_pnl'), row.get('currency'))}</td></tr>"
        for row in positions
    ) or "<tr><td colspan='6'>Sin operaciones PAPER registradas hoy.</td></tr>"
    if _table("trade_gate_evaluations") and _table("candidate_identity_v2"):
        gates = _rows(
            """SELECT g.evaluated_at,g.symbol,g.final_result,g.reason
               FROM trade_gate_evaluations g
               WHERE EXISTS (
                   SELECT 1 FROM candidate_identity_v2 r
                   WHERE r.ticker=g.symbol AND r.can_simulate=1 AND upper(r.status)='AVAILABLE'
               )
               ORDER BY g.evaluated_at DESC LIMIT 500"""
        )
    else:
        gates = []
    gates = live_policy.rows_for_today(gates, "evaluated_at", now=now)
    gate_row_list = [
        f"<tr><td>{_local_time(row.get('evaluated_at'))}</td><td><b>{_e(row.get('symbol'))}</b></td>"
        f"<td>{_status(row.get('final_result'))}</td><td>{_e(row.get('reason'))}</td></tr>"
        for row in gates
    ]
    gate_rows = "".join(gate_row_list[:10]) or "<tr><td colspan='4'>Sin decisiones de hoy.</td></tr>"
    position_row_list = [
        f"<tr><td>{_local_time(row.get('opened_at'))}</td><td><b>{_e(row.get('symbol'))}</b></td>"
        f"<td>{_e(row.get('asset_class'))}</td><td>{_status(row.get('status'))}</td>"
        f"<td>{_e(row.get('close_reason') or '—')}</td><td>{_result_amount(row.get('net_pnl'), row.get('currency'))}</td></tr>"
        for row in positions
    ]
    position_rows = "".join(position_row_list[:10]) or "<tr><td colspan='6'>Sin operaciones PAPER de hoy.</td></tr>"
    more_positions = (f"<details><summary class='paper-action'>Más ({len(position_row_list)-10}) operaciones</summary>"
        "<table class='paper-table'><tr><th>Apertura</th><th>Instrumento</th><th>Familia</th><th>Estado</th><th>Salida</th><th>PnL</th></tr>"
        + "".join(position_row_list[10:]) + "</table></details>" if len(position_row_list)>10 else "")
    more_gates = (f"<details><summary class='paper-action'>Más ({len(gate_row_list)-10}) decisiones</summary>"
        "<table class='paper-table'><tr><th>Hora</th><th>Instrumento</th><th>Resultado</th><th>Explicación</th></tr>"
        + "".join(gate_row_list[10:]) + "</table></details>" if len(gate_row_list)>10 else "")
    # GDELT is retired; do not query it or render an active provider card.
    gdelt_html = ""
    macro_html = ""
    return (
        "<div class='paper-card'><h2>Motor de trading — actividad de hoy</h2>"
        f"<p><b>{open_count}</b> abiertas · <b>{closed_count}</b> cerradas hoy, en todas las familias con actividad PAPER persistida.</p>"
        "<table class='paper-table'><tr><th>Apertura</th><th>Instrumento</th><th>Familia</th>"
        "<th>Estado</th><th>Salida</th><th>PnL</th></tr>" + position_rows + "</table>" + more_positions
        + "<h3>Decisiones de hoy</h3><table class='paper-table'><tr><th>Hora</th>"
        "<th>Instrumento</th><th>Resultado</th><th>Explicación</th></tr>" + gate_rows + "</table>" + more_gates + gdelt_html + macro_html +
        "<p class='paper-muted'>El detalle forense completo sigue disponible en Motor de trading; "
        "esta tabla evita cargar masivamente operaciones, fills o históricos al abrir Trading.</p></div>"
    )


def _caucion_truth_panel():
    """Real, persisted state of the PAPER placing/cash-sweep path."""
    caucion=truth_projection()['caucion']
    source=caucion.get('iol_source') or {}
    hold_code=str(caucion.get('hold_reason') or 'NO_ATTEMPT_RECORDED')
    hold_label=_allocation_reason(hold_code)
    def amount(value):
        return _amount(value,'ARS') if value not in (None,'') else 'NO_VERIFICADO'
    return (
        "<section class='paper-card' id='caucion-paper-truth'><h2>Caución colocadora PAPER / EOD</h2>"
        "<p class='paper-muted'>Estado de ledger, asignador y tesorería persistidos. No es un contrato real ni usa garantía como requisito genérico de la colocadora.</p>"
        "<div class='paper-grid'>"
        +_card('Fuente IOL',source.get('state','SOURCE_UNAVAILABLE'),
               f"source state {source.get('raw_source_state','—')} · {_local_time(source.get('as_of'))}",
               'green' if source.get('state') in {'LIVE','CACHE_FRESH'} else 'yellow')
        +_card('Ledger PAPER',caucion.get('ledger_state'),
               f"{caucion.get('open',0)} abiertas · {caucion.get('settled',0)} liquidadas",'green' if caucion.get('ledger_state')=='AVAILABLE' else 'yellow')
        +_card('Último resultado',caucion.get('allocation_status'),
               hold_label,'green' if caucion.get('allocation_status')=='PLACED_SIMULATED' else 'yellow')
        +_card('Policy PAPER',caucion.get('paper_policy','PAPER_COLOCADORA'),
               'Simulación colocadora; no contrato real','gray')
        +_card('Próxima liquidez',_local_time(caucion.get('next_liquidity') or caucion.get('next_maturity')),
               f"último intento {_local_time(caucion.get('last_attempt'))}",'gray')
        +_card('Vencimiento ledger',_local_time(caucion.get('next_maturity')),
               'Más próximo entre cauciones PAPER abiertas','gray')
        +"</div><table class='paper-table'><tr><th>Ventana</th><th>Tasa seleccionada</th><th>Mínimo comercial</th>"
        "<th>Caja libre</th><th>Reserva</th><th>Sweep budget</th><th>Candidato</th></tr>"
        f"<tr><td>{_e(caucion.get('window'))}</td><td>{_e(caucion.get('selected_rate') or 'NO_VERIFICADO')}</td>"
        f"<td>{_e(caucion.get('commercial_minimum'))}</td><td>{_e(amount(caucion.get('free_cash')))}</td>"
        f"<td>{_e(amount(caucion.get('reserve')))}</td><td>{_e(amount(caucion.get('sweep_budget')))}</td>"
        f"<td>{_e(caucion.get('selected_candidate') or 'NINGUNO')}</td></tr></table>"
        "<p class='paper-notice' title='"+_e(hold_code)+"'><b>HOLD:</b> "+_e(hold_label)+". Los campos no publicados se muestran NO_VERIFICADO; no se completan por inferencia.</p></section>"
    )

def trading_page(section=''):
    section=str(section or '').strip().lower()
    subnav=trading_nav_html()
    if section=='estrategias':
        if PAPER_SCALPING_MODE=="OFF":
            body=("<h1>Trading — Estrategias</h1>"+subnav+
                  "<div class='paper-warning'><b>Scalping PAPER/SHADOW en observación.</b> "
                  "La ruta está disponible y muestra el estado del scanner; mientras la evidencia "
                  "intradiaria esté STALE o incompleta no se habilitan candidatos ni fills operativos.</div>"
                  "<div class='paper-card'><h2>Estado de estrategia</h2>"
                  "<p>El motor PAPER sólo evalúa una identidad cuando además de RUNTIME_READY cumple los gates de la estrategia. Las velas e "
                  "históricos generan señales en <b>SHADOW</b>; Riesgo, costos, liquidación, "
                  "take-profit, End of Day y Max Hold quedan registrados como portones explicables."
                  "</p></div>")
        else:
            body=("<h1>Trading — Estrategias</h1>"+subnav+
                  "<div class='paper-notice'>Scalping sólo puede operar en PAPER con contratos "
                  "intradiarios confirmados; PPI Orders permanece bloqueado.</div>"+
                  _main_fragment(scalping_page()))
        return _document('Trading — Estrategias',body,refresh=30)
    families=families_for_group(section)
    if families:
        title=dict(TRADING_NAV).get('/trading/'+section,section) if False else section.replace('-',' ').title()
        table=_family_ux_table(families)
        body=(f"<h1>Trading — {_e(title)}</h1>{subnav}"
              "<div class='paper-notice'>Una familia visible puede seguir HOLD. Descubrimiento, histórico y evidencia contractual "
              "no equivalen por sí solos a READY PAPER. Historial PAPER y readiness actual se muestran separados. Cadena: PPI primario → IOL read-only → BYMA scraping; A3/ROFEX API para derivados.</div>"
              "<div class='paper-card'><table class='paper-table'><tr><th>Familia</th><th>Readiness</th>"
              "<th>Catálogo disponible/total</th><th>Evidence v2</th><th>RUNTIME_READY</th>"
              "<th>PAUSED_EXPLICIT</th><th>Historial PAPER</th><th>Actualizado</th>"
              f"<th>Interpretación</th></tr>{table}</table></div>"+
              (_caucion_truth_panel() if 'CAUCIONES' in tuple(dashboard_truth_projection.normalize_family(x) for x in families) else ""))
        return _document('Trading — '+title,body,refresh=30)

    if section:
        body=("<h1>Trading — ruta no reconocida</h1>"+subnav+
              "<div class='paper-warning'><b>NO_VERIFICADO:</b> la sección solicitada no pertenece al catálogo de vistas. "
              "Esto no cambia la readiness de ningún instrumento.</div>")
        return _document('Trading — ruta no reconocida',body,refresh=60)

    cards=[]
    shared_truth=truth_projection()
    shared_history=_paper_history_by_family(dashboard_truth_projection.normalize_family)
    for group,all_families in FAMILY_GROUPS.items():
        families=families_for_group(group)
        if not families:
            continue
        snap=_family_ux_snapshot(families,truth=shared_truth,paper_history=shared_history)
        ready=sum(x['ready'] for x in snap)
        observed=sum(x['observed'] for x in snap)
        evidence_v2=sum(x['evidence_v2'] for x in snap)
        candidate_total=sum(x['candidate_total'] for x in snap)
        paused=sum(x['paused'] for x in snap)
        cards.append(
            f"<a class='paper-card' style='text-decoration:none;color:inherit' href='/trading/{_e(group)}'>"
            f"<h2>{_e(group.replace('-',' ').title())}</h2><b class='metric'>{ready} READY PAPER</b>"
            f"<p class='paper-muted'>{ready}/{candidate_total} runtime · {observed} catálogo · Evidence v2 {evidence_v2} · {paused} PAUSED_EXPLICIT</p></a>")
    body=("<h1>Trading</h1>"+subnav+
          "<div class='paper-notice'>PPI es la fuente live primaria. A3/CEM/Data912 no agregan latencia al camino de decisión. "
          "Los datos background enriquecen contratos/históricos y nunca habilitan una familia por sí solos.</div>"
          "<div class='paper-grid'>"+''.join(cards)+"</div>"
          +_trading_motor_summary()+
          "<div class='paper-card'><h2>Motor de decisiones PAPER</h2>"
          "<p><b>Entrada simulada:</b> instrumento dentro del alcance → identidad/contrato → "
          "libro y último trade frescos → muestras de precio → momentum, spread y umbral → "
          "riesgo/capital/economía configurada. Sólo después se registra una apertura PAPER.</p>"
          "<p><b>Velas e históricos:</b> se calculan con protección anti-lookahead "
          "(barra conocida y cerrada antes de la decisión). Su delta y decisión contrafactual "
          "quedan en SHADOW: hoy no cambian BUY/HOLD ni tamaño.</p>"
          "<p><b>Contexto externo histórico:</b> sólo se conserva evidencia persistida para candidatos "
          "base BUY. Es OBSERVE_ONLY: no bloquea, no cambia tamaño y no consulta red durante rueda.</p>"
          "<p><b>Salida simulada:</b> el supervisor compara libro fresco con Stop y Take Profit; "
          "también aplica End of Day y Max Hold según la política vigente. Cada salida exige "
          "liquidez y queda registrada como fill PAPER; nunca se envía una orden real.</p>"
          "<p>El detalle histórico y actual convive en esta sección; la URL anterior se mantiene "
          "sólo por compatibilidad.</p>"
          "<a class='paper-action' href='/motor-trading'>Abrir detalle y auditoría del motor</a></div>"
          "<div class='paper-notice'><b>Estados separados:</b> OBSERVED → AVAILABLE_PPI → CONTRACT_READY → "
          "RUNTIME_READY → STRATEGY_ELIGIBLE → ACTIVE_PAPER. Una identidad READY que no participa de una "
          "estrategia no se presenta como deshabilitada.</div>")
    return _document('Trading',body,refresh=30)



def _instrument_filter_form(action, *, q="", family="", market="", currency="", settlement="", state=""):
    values={"q":q,"family":family,"market":market,"currency":currency,"settlement":settlement,"state":state}
    state_key=str(state or "").upper()
    return (
        f"<form class='table-filter-grid' method='get' action='{_e(action)}' aria-label='Buscar y filtrar instrumentos'>"
        f"<label>Instrumento / texto<input name='q' value='{_e(q)}' placeholder='Ticker, familia, mercado…'></label>"
        f"<label>Familia<input name='family' value='{_e(family)}' placeholder='ACCIONES, BONOS…'></label>"
        f"<label>Mercado<input name='market' value='{_e(market)}' placeholder='BYMA'></label>"
        f"<label>Moneda<input name='currency' value='{_e(currency)}' placeholder='ARS, USD…'></label>"
        f"<label>Plazo<input name='settlement' value='{_e(settlement)}' placeholder='A-24HS'></label>"
        "<label>Readiness<select name='state'>"
        f"<option value=''{' selected' if not state_key else ''}>Todos</option>"
        f"<option value='RUNTIME_READY'{' selected' if state_key=='RUNTIME_READY' else ''}>RUNTIME_READY</option>"
        f"<option value='PAUSED_EXPLICIT'{' selected' if state_key=='PAUSED_EXPLICIT' else ''}>No READY / pausado</option>"
        "</select></label>"
        "<div><button class='paper-action' type='submit'>Buscar</button>"
        f"<a class='paper-action' href='{_e(action)}'>Limpiar</a></div></form>"
    )


def _instrument_readiness_matrix(*, offset=0, limit=10, total=0, q="", family="", market="", currency="", settlement="", state=""):
    """Render one bounded server-side page of the full-key instrument matrix."""
    offset=max(0,int(offset))
    limit=max(1,min(10,int(limit)))
    filters={"q":q,"family":family,"market":market,"currency":currency,"settlement":settlement,"state":state}
    active_filters={k:v for k,v in filters.items() if str(v or "").strip()}
    items=dashboard_truth_projection.instrument_rows(
        _rows,_table,limit=limit,offset=offset,**active_filters,
    )
    if active_filters or int(total or 0) <= 0:
        total=dashboard_truth_projection.instrument_count(_rows,_table,**active_filters)
    rows=[]
    for item in items:
        rows.append(
            "<tr data-porota-server-page-record='1'>"
            f"<td><b>{_e(item.get('ticker'))}</b></td><td>{_e(item.get('family'))}</td>"
            f"<td>{_e(item.get('market'))} · {_e(item.get('settlement'))} · {_e(item.get('currency'))}</td>"
            f"<td>{_e(item.get('catalog_status'))} · {_e(item.get('catalog_capability'))}</td>"
            f"<td>{_status(item.get('ui_state'))}</td>"
            f"<td>{_e(item.get('contract_sources'))} fuente(s) · {_local_time(item.get('contract_as_of'))}</td>"
            f"<td data-wrap='true'>{_e(item.get('readiness_detail'))}</td>"
            f"<td>{_local_time(item.get('readiness_as_of'))}</td></tr>"
        )
    if not rows:
        return "<div class='paper-warning'>Catálogo o candidate_identity_v2 no disponible; estado NO_VERIFICADO.</div>"
    total=max(int(total or 0),offset+len(items))
    query_base=active_filters
    start=0 if total==0 else offset+1
    end=offset+len(items)
    controls=[
        f"<span class='paper-muted'>Mostrando {start}-{end} de {_locale_number(total,0)}</span>"
    ]
    if offset>0:
        controls.append(
            f"<a class='paper-action' href='/instrumentos?{_e(urlencode({**query_base,'offset':max(0,offset-limit)}))}#instrument-matrix'>Anterior</a>"
        )
    if end<total:
        controls.append(
            f"<a class='paper-action' href='/instrumentos?{_e(urlencode({**query_base,'offset':offset+limit}))}#instrument-matrix' "
            "aria-label='Mostrar más instrumentos, diez por tanda'>Mostrar más</a>"
        )
    return (
        "<div class='paper-card' id='instrument-matrix'><h2>Matriz por instrumento</h2>"
        "<p class='paper-muted'>Catálogo = financial_instrument_catalog. Contrato = Evidence v2. "
        "RUNTIME_READY = candidate_identity_v2. IOL complementa y su ausencia no reinterpreta READY. "
        "La tabla consulta sólo diez instrumentos por request y permite buscar el instrumento sin recorrer página por página.</p>"
        + _instrument_filter_form("/instrumentos", **filters)
        + "<table class='paper-table' data-porota-force-compact='1'><tr><th>Instrumento</th>"
        "<th>Familia</th><th>Mercado · plazo · moneda</th><th>Catálogo PPI</th>"
        "<th>Readiness runtime</th><th>Evidence v2</th><th>Detalle</th><th>Actualizado</th></tr>"
        + "".join(rows) + "</table>"
        "<nav class='compact-pager' aria-label='Paginación de instrumentos'>"
        + "".join(controls) + "</nav></div>"
    )


def instruments_page(*, offset=0, limit=10, q="", family="", market="", currency="", settlement="", state=""):
    canonical=truth_projection()
    families=tuple(item['family'] for item in canonical['readiness']['families'])
    table=_family_ux_table(families)
    matrix=_instrument_readiness_matrix(
        offset=offset,limit=limit,q=q,family=family,market=market,currency=currency,settlement=settlement,state=state,
    )
    body=("<h1>Instrumentos y contratos</h1>"
          "<div class='paper-notice'><b>Lectura corregida: readiness contractual actual separada del historial PAPER.</b> "
          "PPI es la fuente primaria; IOL solo complementa y valida en modo read-only. "
          "La matriz no autoriza dinero real.</div>"
          "<div class='paper-card'><table class='paper-table' data-porota-force-compact='1'><tr><th>Familia</th><th>Readiness</th>"
          "<th>Catálogo disponible/total</th><th>Evidence v2</th><th>RUNTIME_READY</th>"
          "<th>PAUSED_EXPLICIT</th><th>Historial PAPER</th><th>Actualizado</th>"
          "<th>Interpretación</th></tr>"+table+"</table></div>"
          +matrix)
    return _document('Instrumentos y contratos',body,refresh=60)


SYSTEM_SECTIONS = (
    ("introspeccion", "Introspección"),
    ("salud", "Salud y SRE"),
    ("scheduler", "Scheduler"),
    ("backups", "Backups"),
    ("configuracion", "Configuración"),
    ("telegram", "Telegram"),
    ("logs", "Logs"),
)


def _system_nav(active):
    return ("<nav class='system-nav' aria-label='Secciones técnicas'>" +
            "".join(f"<a class='{'active' if key==active else ''}' "
                    f"href='/sistema?section={key}'>{label}</a>"
                    for key,label in SYSTEM_SECTIONS) + "</nav>")


def _main_fragment(page):
    match = re.search(r"<main[^>]*class=['\"]paper-page['\"][^>]*>(.*?)</main>",
                      page, flags=re.I|re.S)
    return match.group(1) if match else "<div class='paper-warning'>Vista técnica no disponible.</div>"


def _latest_introspection():
    directory = Path(DB_PATH).parents[1] / "introspection"
    files = sorted(directory.glob("porota_introspection_hf*_*.json")) if directory.exists() else []
    try:
        return json.loads(files[-1].read_text(encoding="utf-8")) if files else None
    except (OSError, ValueError, TypeError):
        return None


def _latest_publication_status():
    path = Path(DB_PATH).parents[1] / "introspection_publish/publication_status.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _rc6_introspection_timer_panel():
    """Muestra timers RC6 y frescura del inventario systemd sanitizado."""
    snapshot = load_systemd_snapshot()
    recorded_at = snapshot.get("recorded_at") if isinstance(snapshot, dict) else None
    age_seconds = None
    try:
        age_seconds = max(0, (datetime.now(TZ) - aware_datetime(recorded_at).astimezone(TZ)).total_seconds())
    except (ValueError, TypeError):
        pass
    inventory_fresh = snapshot.get("state") == "OK" and age_seconds is not None and age_seconds <= 180
    by_unit = {
        str(row.get("unit")): row
        for row in (snapshot.get("timers", []) if isinstance(snapshot, dict) else [])
        if isinstance(row, dict)
    }
    rows = []
    for unit in RC6_SYSTEMD_REQUIRED_TIMERS:
        timer = by_unit.get(unit)
        if timer is None:
            state = "ROJO" if inventory_fresh else "AMARILLO"
            actual = "no aparece en inventario" if inventory_fresh else "sin evidencia vigente"
            last = next_run = result = "—"
        else:
            enabled = str(timer.get("enabled_state") or "unknown")
            active = str(timer.get("active_state") or "unknown")
            result = str(timer.get("last_result") or "unknown")
            state = ("VERDE" if active == "active" and enabled not in {"disabled", "masked"}
                     else "ROJO" if enabled in {"disabled", "masked"} or active == "failed"
                     else "AMARILLO")
            if result not in {"success", "unknown", ""}:
                state = "ROJO"
            if not inventory_fresh:
                state = "AMARILLO"
            actual = f"activo={active} · habilitado={enabled}"
            last = timer.get("last_trigger") or timer.get("service_inactive_exit") or "—"
            next_run = timer.get("next_elapse") or "—"
        rows.append(
            f"<tr><td><b>{_e(unit)}</b></td><td>{_status(state)}<br>{_e(actual)}</td>"
            f"<td>{_e(last)}</td><td>{_e(result)}</td><td>{_e(next_run)}</td></tr>"
        )
    age_text = "s/d" if age_seconds is None else f"{age_seconds:.0f} s"
    inventory_status = "VIGENTE" if inventory_fresh else (
        "VENCIDO" if age_seconds is not None else str(snapshot.get("state", "NO DISPONIBLE"))
    )
    notice = "" if inventory_fresh else (
        "<div class='paper-warning'><b>Estado de timers no confirmado:</b> "
        f"inventario {_e(inventory_status)}, edad {_e(age_text)}. "
        "El dashboard no presenta datos antiguos como estado vivo.</div>"
    )
    return (
        "<div class='paper-card'><h2>Timers RC6 de introspección y dashboard</h2>"
        f"<p>Inventario systemd: {_e(inventory_status)} · {_e(age_text)} · {_local_time(recorded_at)}</p>"
        f"{notice}<table class='paper-table'><tr><th>Timer</th><th>Estado</th>"
        "<th>Última ejecución</th><th>Último resultado</th><th>Próxima ejecución</th></tr>"
        + "".join(rows) + "</table></div>"
    )


def introspection_content():
    timer_panel = _rc6_introspection_timer_panel()
    report = _latest_introspection()
    if not report:
        return ("<h1>Introspección funcional</h1>" + timer_panel +
                "<div class='paper-warning'>Todavía no existe un snapshot de introspección legible. "
                "El dashboard no lo interpreta como estado sano.</div>")
    trading = report.get("trading", {})
    observer = report.get("observer", {})
    live_state=_observer_state_snapshot()
    snapshot_freshness="FRESH"
    snapshot_age=None
    try:
        report_at=aware_datetime(report.get("timestamp")).astimezone(TZ)
        snapshot_age=(datetime.now(TZ)-report_at).total_seconds()
        if snapshot_age>600:
            snapshot_freshness="STALE"
    except (ValueError,TypeError):
        snapshot_freshness="UNKNOWN"
    if (str(observer.get('process_state'))!=str(live_state.get('process_state')) or
        str(observer.get('session_state'))!=str(live_state.get('session_state'))):
        snapshot_freshness="SUPERSEDED_BY_LIVE_STATE"
    display_observer=live_state if snapshot_freshness in {"STALE","SUPERSEDED_BY_LIVE_STATE","UNKNOWN"} else observer
    ingestion = report.get("ingestion", {})
    scalping = report.get("scalping", {})
    cauciones = report.get("caucion_readiness", {})
    regime = report.get("market_regime_observation", {})
    sectors = report.get("sector_concentration", {})
    storage = report.get("storage", {})
    publication = _latest_publication_status() or report.get("github_publication", {})
    warnings = report.get("warnings", [])
    anomalies = report.get("anomalies", [])
    verdict = report.get("verdict", "UNKNOWN")
    canonical_truth=truth_projection()
    canonical_ready=canonical_truth['readiness']
    cards = "".join((
        _card("Dictamen", verdict, report.get("timestamp", "sin fecha"),
              "red" if verdict=="CRITICAL" else "yellow" if verdict=="WARN" else "green" if verdict=="OK" else "gray"),
        _card("Motor vivo", f"{display_observer.get('process_state','UNKNOWN')} / {display_observer.get('session_state','UNKNOWN')}",
              f"Pulso {_local_time(display_observer.get('heartbeat_at'))} · snapshot {snapshot_freshness}",
              "green" if display_observer.get('process_state')=='RUNNING' else "yellow"),
        _card("Posiciones", f"{trading.get('open',0)} abiertas / {trading.get('closed_today',0)} cerradas hoy",
              "Ledger PAPER · rueda ART", "gray"),
        _card("PnL neto hoy · ARS", _amount(trading['net_pnl_today'],'ARS') if trading.get('net_pnl_today') is not None else "—",
              "Resultado PAPER · moneda ARS", _result_card_state(trading.get('net_pnl_today'))),
        _real_orders_local_card(observer.get("real_orders_sent")),
        _card("Históricos", f"{ingestion.get('instruments',0)} instrumentos / {ingestion.get('rows',0)} filas",
              f"Última descarga {_local_time(ingestion.get('last_download'))}", "yellow" if int(ingestion.get('instruments') or 0)<243 else "green"),
        _card("Disco", f"{storage.get('filesystem_used_pct','—')}% usado",
              f"DB {storage.get('database_bytes','—')} bytes · WAL {storage.get('wal_bytes',0)} bytes",
              "red" if _num(storage.get('filesystem_used_pct'))>=85 else "yellow" if _num(storage.get('filesystem_used_pct'))>=70 else "green"),
        _card("GitHub observabilidad", publication.get("status", "SIN_REGISTRO"),
              f"Última confirmación {_local_time(publication.get('recorded_at'))} · retención {publication.get('retention_days',90)} días",
              "green" if publication.get("status") in {"PUBLISHED", "UNCHANGED"} else "red"),
        _card("RUNTIME_READY", canonical_ready.get('ready',0),
              f"{len(canonical_ready.get('families',[]))} familias · candidate_identity_v2",
              "green" if canonical_ready.get('ready') else "yellow"),
        _card("Régimen observado", regime.get("state", "SIN_DATOS"),
              f"Suben {regime.get('rising',0)} · bajan {regime.get('falling',0)} · política ALERT_ONLY",
              "yellow" if regime.get("state")=="BEARISH_BREADTH" else "gray"),
        _card("Concentración sectorial", sectors.get("state", "SIN_DATOS"),
              f"Mapeadas {sectors.get('mapped_positions',0)} · sin mapa {sectors.get('unmapped_positions',0)} · sin límite vinculante",
              "gray"),
    ))
    warning_rows = "".join(f"<li>{_e(item)}</li>" for item in warnings) or "<li>Sin advertencias.</li>"
    anomaly_rows = "".join(f"<li>{_e(item)}</li>" for item in anomalies) or "<li>Sin anomalías de coherencia.</li>"
    worker_rows = "".join(
        f"<tr><td>{_e(name)}</td><td data-wrap='true'>{_status(item.get('state'))}</td>"
        f"<td>{_local_time(item.get('heartbeat_at'))}</td>"
        f"<td>{_e(item.get('heartbeat_age_seconds'))}</td><td>{_e(item.get('detail'))}</td></tr>"
        for name,item in report.get("workers",{}).items()) or "<tr><td colspan='5'>Sin workers informados.</td></tr>"
    ppi_rows = "".join(
        f"<tr><td>{_e(row.get('event_type'))}</td><td>{_e(row.get('detail'))}</td><td>{_e(row.get('count'))}</td></tr>"
        for row in report.get("ppi_errors_1h",[])) or "<tr><td colspan='3'>Sin errores PPI en la ventana.</td></tr>"
    currency_rows = "".join(
        f"<tr><td>{_e(row.get('currency'))}</td><td>{_e(row.get('observed_symbols'))}</td>"
        f"<td>{_local_time(row.get('last_observed_at'))}</td></tr>"
        for row in report.get("currency_funnel",[])) or "<tr><td colspan='3'>Sin observaciones monetarias.</td></tr>"
    expectancy_rows = "".join(
        f"<tr><td>{_e(row.get('currency'))}</td><td>{_e(row.get('samples'))}</td>"
        f"<td>{_e(row.get('win_rate_pct'))}%</td><td>{_e(row.get('empirical_expectancy'))}</td>"
        f"<td>{_e(row.get('profit_factor') or 's/d')}</td><td>{_status(row.get('sample_state'))}</td></tr>"
        for row in report.get("learning_expectancy",[])) or "<tr><td colspan='6'>Sin muestra cerrada.</td></tr>"
    caucion_missing_offer = ", ".join(cauciones.get("missing_offer_requirements") or []) or "ninguno"
    caucion_missing_policy = ", ".join(cauciones.get("missing_policy_requirements") or []) or "ninguno"
    family_rows = "".join(
        f"<tr><td>{_e(row.get('family'))}</td><td>{_e(row.get('catalog_available'))}</td>"
        f"<td>{_e(row.get('runtime_ready'))}</td><td>{_status(row.get('state'))}</td>"
        f"<td>{_e(row.get('paused_explicit'))}</td><td>{_local_time(row.get('readiness_as_of'))}</td></tr>"
        for row in canonical_ready.get('families',[])) or "<tr><td colspan='6'>candidate_identity_v2 no disponible.</td></tr>"
    freshness_note=("<div class='paper-warning'><b>Snapshot de introspección no vigente:</b> "
                    f"{_e(snapshot_freshness)} · edad {_e('s/d' if snapshot_age is None else f'{snapshot_age:.0f} s')}. "
                    "El estado del motor mostrado arriba se reconcilió con observer_state vivo.</div>"
                    if snapshot_freshness!='FRESH' else "")
    return (f"<h1>Introspección funcional</h1><p class='paper-muted'>Snapshot local generado por el control periódico; "
            "GitHub recibe únicamente una copia sanitizada y nunca es dependencia del runtime.</p>"
            f"{freshness_note}"
            f"{timer_panel}"
            f"<div class='paper-grid'>{cards}</div>"
            f"<div class='paper-card'><h2>Advertencias</h2><ul>{warning_rows}</ul><h2>Anomalías</h2><ul>{anomaly_rows}</ul></div>"
            "<div class='paper-card'><h2>Workers</h2><table class='paper-table'><tr><th>Worker</th><th>Estado</th><th>Pulso</th><th>Edad (s)</th><th>Detalle</th></tr>"
            f"{worker_rows}</table></div>"
            "<div class='paper-card'><h2>Scalping</h2><p>"
            f"Evaluados: {_e(scalping.get('evaluated_1h',0))} · Rechazados: {_e(scalping.get('rejected_1h',0))} · "
            f"Aprobados: {_e(scalping.get('approved_1h',0))} · Fills PAPER hoy: {_e(scalping.get('paper_positions_today',0))}</p></div>"
            "<div class='paper-card'><h2>Errores PPI de la última hora</h2><table class='paper-table'><tr><th>Tipo</th><th>Detalle sanitizado</th><th>Cantidad</th></tr>"
            f"{ppi_rows}</table></div>"
            "<div class='paper-card'><h2>Embudo por moneda</h2><table class='paper-table'><tr><th>Moneda</th><th>Símbolos observados</th><th>Última observación</th></tr>"
            f"{currency_rows}</table></div>"
            "<div class='paper-card'><h2>RUNTIME_READY por familia</h2>"
            "<p class='paper-muted'>Fuente exclusiva: candidate_identity_v2. Catálogo e histórico no gobiernan estos valores.</p>"
            "<table class='paper-table'><tr><th>Familia</th><th>Catálogo disponible</th><th>READY</th>"
            "<th>Estado</th><th>PAUSED_EXPLICIT</th><th>Actualizado</th></tr>"
            f"{family_rows}</table></div>"
            f"{_caucion_truth_panel()}"
)



def _scheduler_cadence(seconds):
    if seconds in (None,0,''):
        return 'Condicional / no inferida'
    try:
        value=int(seconds)
    except Exception:
        return '—'
    if value % 86400 == 0:
        return f"cada {value//86400} día(s)"
    if value % 3600 == 0:
        return f"cada {value//3600} h"
    if value % 60 == 0:
        return f"cada {value//60} min"
    return f"cada {value} s"


def _scheduler_time(value):
    if not value:
        return '—'
    if value == 'DUE_NOW':
        return 'VENCIDO / al próximo tick'
    rendered=_local_time(value)
    return rendered if rendered != _e(value) else _e(value)


def scheduler_content():
    db_jobs=_rows('SELECT * FROM operational_jobs ORDER BY job_key') if _table('operational_jobs') else []
    source_sync=_rows('SELECT * FROM source_sync') if _table('source_sync') else []
    api_health=_rows('SELECT * FROM api_health ORDER BY checked_at DESC') if _table('api_health') else []
    contract_runs=[]
    # Contract scraping is deliberately out of scope. Historic rows stay in the
    # database for audit, but do not appear as an active scheduler workload.
    if os.getenv("POROTA_CONTRACT_EVIDENCE_MODE", "DISABLED_SOURCE_UNAVAILABLE").upper() == "ENABLED":
        if _table('contract_evidence_v2_runs'):
            contract_runs=_rows('SELECT job_key,started_at,finished_at,state,detail FROM contract_evidence_v2_runs ORDER BY started_at DESC')
        elif _table('contract_evidence_runs'):
            contract_runs=_rows("SELECT 'CONTRACT_EVIDENCE_DYNAMIC' job_key,started_at,finished_at,'OK' state,detail FROM contract_evidence_runs ORDER BY started_at DESC")
    # PAPER children publish their own receipts; historical operational_jobs
    # flags cannot replace these clocks or prove current process liveness.
    worker_receipts = []
    sweep = _rows("SELECT heartbeat_at,last_attempt_at,state,code,real_orders_sent FROM paper_caucion_cash_sweep_state WHERE id=1") if _table("paper_caucion_cash_sweep_state") else []
    if sweep and sweep[0].get("real_orders_sent") == 0:
        row = sweep[0]
        worker_receipts.append({"job_key": "CAUCION_CASH_SWEEP", "receipt_at": row["heartbeat_at"],
            "last_run_at": row["last_attempt_at"], "detail": f"{row['state']} · {row['code']}",
            "evidence_table": "paper_caucion_cash_sweep_state"})
    if os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST":
        scalp = _rows("SELECT heartbeat_at,state,real_orders_sent FROM intraday_scalping_worker_state WHERE id=1") if _table("intraday_scalping_worker_state") else []
        cycles = _rows("SELECT attempted_at,completed_at FROM intraday_scalping_iol_cycles ORDER BY attempted_at DESC LIMIT 1") if _table("intraday_scalping_iol_cycles") else []
        if scalp and scalp[0].get("real_orders_sent") == 0:
            row = scalp[0]
            worker_receipts.append({"job_key": "SCALPING_IOL", "receipt_at": row["heartbeat_at"],
                "last_run_at": cycles[0]["attempted_at"] if cycles else None, "detail": row["state"],
                "evidence_table": "intraday_scalping_worker_state + intraday_scalping_iol_cycles"})
        from rc6_trader_dashboard.views_trading import FCI_TICK_SQL
        fund_tick = _rows(FCI_TICK_SQL) if _table("paper_events") else []
        if fund_tick and fund_tick[0].get("source") == "PRODUCTION_PAPER":
            row = fund_tick[0]
            try:
                receipt = json.loads(row["detail"])
            except (ValueError, TypeError):
                receipt = {}
            if (isinstance(receipt, dict) and receipt.get("worker") == "caucion_cash_sweep"
                    and receipt.get("real_routes_used") == []):
                worker_receipts.append({"job_key": "FCI_PAPER_TICK", "receipt_at": row["event_at"],
                    "last_run_at": receipt.get("evaluated_at"), "detail": f"{receipt.get('state')} · {receipt.get('code')}",
                    "evidence_table": "paper_events:FCI_PAPER_TICK"})
    internal=internal_rows(db_jobs,source_sync_rows=source_sync,api_health_rows=api_health,
                           contract_run_rows=contract_runs,worker_receipts=worker_receipts)
    systemd=load_systemd_snapshot()
    timers=systemd.get('timers',[]) if isinstance(systemd,dict) else []
    recorded_at=systemd.get('recorded_at') if isinstance(systemd,dict) else None
    snapshot_age=None
    try:
        snapshot_age=max(0,(datetime.now(TZ)-aware_datetime(recorded_at).astimezone(TZ)).total_seconds())
    except (ValueError,TypeError):
        pass
    snapshot_fresh=systemd.get('state')=="OK" and snapshot_age is not None and snapshot_age<=180

    internal_html=[]
    for row in internal:
        condition=row.get('condition') or 'Sin condición adicional'
        internal_html.append(
            f"<tr><td><b>{_e(row.get('label'))}</b><br><code>{_e(row.get('key'))}</code></td>"
            f"<td>{_e(row.get('description'))}<br><span class='paper-muted'>Condición: {_e(condition)}</span></td>"
            f"<td>{_status(row.get('state'))}<br><span class='paper-muted'>{_e(row.get('detail'))}</span></td>"
            f"<td>{_scheduler_cadence(row.get('cadence_seconds'))}</td>"
            f"<td>{_scheduler_time(row.get('last_run_at'))}</td>"
            f"<td>{_scheduler_time(row.get('last_success_at'))}</td>"
            f"<td>{_scheduler_time(row.get('next_run_at'))}</td>"
            f"<td><code>{_e(row.get('evidence_table','SIN_EVIDENCIA'))}</code></td></tr>")

    timer_html=[]
    legacy_warning=''
    for timer in timers:
        unit=str(timer.get('unit') or '')
        enabled=str(timer.get('enabled_state') or 'unknown')
        active=str(timer.get('active_state') or 'unknown')
        result=str(timer.get('last_result') or 'unknown')
        if unit=='porota-preopen.timer' and enabled not in {'disabled','masked'}:
            legacy_warning=("<div class='paper-warning'><b>Pre-open legacy todavía visible en systemd.</b> "
                            "HF6 v2 propone retirarlo de forma reversible y reemplazarlo por readiness continuo.</div>")
        timer_state='VERDE' if active=='active' and enabled not in {'disabled','masked'} else 'AMARILLO'
        if result not in {'success','unknown',''}:
            timer_state='ROJO'
        if not snapshot_fresh:
            timer_state='AMARILLO'
        timer_html.append(
            f"<tr><td><b>{_e(unit)}</b></td><td>{_e(describe_systemd_timer(unit))}</td>"
            f"<td>{_status(timer_state)}<br><span class='paper-muted'>active={_e(active)} · enabled={_e(enabled)}</span></td>"
            f"<td>{_e(timer.get('last_trigger') or timer.get('service_inactive_exit') or '—')}</td>"
            f"<td>{_e(result)} / status {_e(timer.get('exec_main_status') or '—')}</td>"
            f"<td>{_e(timer.get('next_elapse') or '—')}</td></tr>")

    seen_units={str(timer.get('unit') or '') for timer in timers}
    for unit in RC6_SYSTEMD_REQUIRED_TIMERS:
        if unit in seen_units:
            continue
        missing_state='ROJO' if snapshot_fresh else 'AMARILLO'
        missing_detail='No instalado o no registrado por systemd' if snapshot_fresh else 'Sin evidencia systemd vigente'
        timer_html.append(
            f"<tr><td><b>{_e(unit)}</b></td><td>{_e(describe_systemd_timer(unit))}</td>"
            f"<td>{_status(missing_state)}<br><span class='paper-muted'>{_e(missing_detail)}</span></td>"
            "<td>—</td><td>—</td><td>—</td></tr>"
        )

    error_internal=sum(1 for r in internal if str(r.get('state') or '').upper() in {'ROJO','ERROR','FAILED'})
    error_timers=sum(1 for r in timers if str(r.get('last_result') or '').lower() not in {'success','unknown',''})
    snapshot_label='VIGENTE' if snapshot_fresh else ('VENCIDO' if snapshot_age is not None else str(systemd.get('state','NO DISPONIBLE')))
    snapshot_detail=f"{snapshot_label} · edad {'s/d' if snapshot_age is None else f'{snapshot_age:.0f} s'}"
    cards=''.join((
        _card('Jobs internos',len(internal),f'{error_internal} con error persistido','red' if error_internal else 'green'),
        _card('Timers systemd',len(timers),f"snapshot {snapshot_label}",'green' if snapshot_fresh else 'yellow'),
        _card('Snapshot scheduler',_local_time(systemd.get('recorded_at')), snapshot_detail,'green' if snapshot_fresh else 'yellow'),
    ))
    return ("<h1>Scheduler</h1>"
            "<p class='paper-muted'>Inventario consolidado de trabajos planificados. La pantalla es sólo lectura y no puede iniciar/detener jobs.</p>"
            f"{legacy_warning}<div class='paper-grid'>{cards}</div>"
            f"{_rc6_introspection_timer_panel()}"
            "<div class='paper-card'><h2>Jobs internos del observer</h2>"
            "<p>El próximo horario calculado por TTL es una estimación; si existe una condición de sesión/mercado también debe cumplirse.</p>"
            "<table class='paper-table'><tr><th>Trabajo</th><th>Qué hace</th><th>Último resultado</th><th>Periodicidad</th>"
            "<th>Última ejecución</th><th>Último éxito</th><th>Próxima ejecución estimada</th><th>Fuente evidencia</th></tr>"+
            (''.join(internal_html) or "<tr><td colspan='8'>Sin jobs persistidos ni catalogados.</td></tr>")+"</table></div>"
            "<div class='paper-card'><h2>Timers systemd del host</h2>"
            "<p>Las fechas LAST/NEXT provienen de systemd y son las autoritativas para estos timers.</p>"
            "<table class='paper-table'><tr><th>Timer</th><th>Qué hace</th><th>Estado</th><th>Última ejecución</th>"
            "<th>Último resultado</th><th>Próxima ejecución</th></tr>"+
            (''.join(timer_html) or "<tr><td colspan='6'>Esperando primer snapshot de systemd.</td></tr>")+"</table></div>")


def scraping_content():
    rows=[]
    if _table('contract_evidence_v2_runs'):
        rows=_rows("SELECT * FROM contract_evidence_v2_runs ORDER BY started_at DESC LIMIT 50")
    legacy=[]
    if _table('contract_evidence_runs'):
        legacy=_rows("SELECT * FROM contract_evidence_runs ORDER BY started_at DESC LIMIT 20")
    body=[]
    for row in rows:
        body.append(f"<tr><td>{_local_time(row.get('started_at'))}</td><td>{_e(row.get('job_key'))}</td>"
                    f"<td>{_status(row.get('state'))}</td><td>{_e(row.get('records'))}</td>"
                    f"<td>{_e(row.get('changed'))}</td><td>{_e(row.get('conflicts'))}</td>"
                    f"<td>{_e(row.get('detail'))}</td></tr>")
    legacy_note=f"{len(legacy)} corridas legacy preservadas" if legacy else "Sin corridas legacy"
    return ("<h1>Scraping / Contract Evidence</h1>"
            "<div class='paper-notice'>Sólo lectura. Browser/XHR puede descubrir y versionar evidencia; "
            "nunca pulsa Confirmar, nunca guarda cookies/OTP/tokens y nunca auto-promueve READY_PAPER.</div>"
            f"<p class='paper-muted'>{_e(legacy_note)}</p>"
            "<div class='paper-card'><table class='paper-table'><tr><th>Inicio</th><th>Job</th><th>Estado</th>"
            "<th>Registros</th><th>Cambios</th><th>Conflictos</th><th>Detalle</th></tr>"+
            (''.join(body) or "<tr><td colspan='7'>Esperando primera corrida RC4.</td></tr>")+"</table></div>")


def backups_content():
    try:
        import rc4_backup_coverage
        class _Store:
            path=DB_PATH
            def connect(self): return _conn()
        rows=rc4_backup_coverage.matrix(_Store())
    except Exception as exc:
        return f"<h1>Backups</h1><div class='paper-warning'>{_e(type(exc).__name__+': '+str(exc))}</div>"
    html=[]
    for row in rows:
        html.append(f"<tr><td><b>{_e(row.get('storage'))}</b></td><td>{_status(row.get('status'))}</td>"
                    f"<td>{_local_time(row.get('last_backup_at'))}</td><td>{_e(row.get('size_bytes'))}</td>"
                    f"<td>{_e(row.get('restore_test') or '—')}</td><td>{_e(row.get('sha256') or '—')}</td>"
                    f"<td>{_e(row.get('detail'))}</td></tr>")
    return ("<h1>Cobertura de backups</h1><div class='paper-notice'>Una persistencia crítica no desaparece de la "
            "pantalla por no tener backup: se muestra NO_BACKUP/STALE/ERROR explícitamente.</div>"
            "<div class='paper-card'><table class='paper-table'><tr><th>Storage</th><th>Protección</th><th>Último backup</th>"
            "<th>Tamaño</th><th>Restore test</th><th>SHA-256</th><th>Detalle</th></tr>"+''.join(html)+"</table></div>")


def validation_page():
    import ck_policy_gate_hf6 as policy
    modes=policy.active_policies()
    samples=[]
    if _table('trade_gate_evaluations'):
        for row in _rows("SELECT evaluated_at,detail_json FROM trade_gate_evaluations ORDER BY evaluated_at DESC LIMIT 5000"):
            try:
                detail=json.loads(row.get('detail_json') or '{}')
            except Exception:
                continue
            ev=detail.get('rc4_policy_evaluation') if isinstance(detail,dict) else None
            if isinstance(ev,dict): samples.append((row.get('evaluated_at'),ev))
    first=min((x[0] for x in samples if x[0]),default=None)
    days=len({str(x[0])[:10] for x in samples if x[0]})
    cards=[]
    for key,label,modekey in (('expectancy','Expectancy','expectancy'),('regime','Régimen','regime'),('sector','Concentración sectorial','sector_concentration')):
        would=sum(1 for _,ev in samples if (ev.get('gates',{}).get(key,{}) or {}).get('would_block'))
        insufficient=sum(1 for _,ev in samples if (ev.get('gates',{}).get(key,{}) or {}).get('state')=='INSUFFICIENT_EVIDENCE')
        mode=modes.get(modekey,'UNKNOWN')
        state='BINDING_ACTIVE' if mode=='BINDING' else 'COLLECTING_EVIDENCE'
        cards.append(_card(label,state,f"modo {mode} · would_block {would} · evidencia insuficiente {insufficient}",
                           'green' if mode=='BINDING' else 'gray'))
    body=("<h1>Validación — SHADOW → BINDING</h1>"
          "<div class='paper-warning'><b>El dashboard nunca promociona una policy.</b> Sólo puede mostrar "
          "ELIGIBLE_FOR_BINDING_DECISION; la activación requiere cambio versionado, tests, auditoría y autorización.</div>"
          f"<div class='paper-grid'>{''.join(cards)}</div>"
          f"<div class='paper-card'><h2>Ventana real de evidencia</h2><p>Inicio observado: {_local_time(first)} · "
          f"ruedas/días con evaluación: {days}. PAPER_BINDING_EVIDENCE no equivale a REAL_BINDING_EVIDENCE.</p>"
          "<p><b>Costos realmente cobrados por PPI:</b> NOT_OBSERVABLE_IN_PAPER.</p>"
          "<p class='paper-muted'>La campaña económica de cuatro semanas no vuelve BINDING automáticamente "
          "Expectancy, Régimen o Sector; cada control mantiene su readiness independiente.</p></div>")
    return _document('Validación',body,refresh=60)


def system_page(section="introspeccion"):
    requested_section = section
    if section not in {key for key,_ in SYSTEM_SECTIONS}:
        section = "introspeccion"
    if requested_section == "scraping":
        content = ("<h1>Scraping / evidencia contractual</h1>"
                   "<div class='paper-notice'><b>Contrato actual: Evidence v2.</b> "
                   "Esta superficie es de solo lectura y no inicia scraping ni reintentos. "
                   "La ausencia de un colector activo no altera el catálogo ni RUNTIME_READY.</div>")
    elif section == "introspeccion":
        content = introspection_content()
    elif section == "salud":
        content = _main_fragment(health_page()) + _main_fragment(sre_page())
    elif section == "scheduler":
        content = scheduler_content()
    elif section == "scraping":
        content = scraping_content()
    elif section == "backups":
        content = backups_content()
    elif section == "configuracion":
        content = _main_fragment(config_page())
    elif section == "telegram":
        content = _main_fragment(telegram_page())
    else:
        content = _main_fragment(logs_page())
    body = ("<h1>Sistema</h1><p class='paper-muted'>Operación técnica consolidada para reducir navegación y desplazamiento.</p>"
            f"<div class='system-layout'>{_system_nav(section)}<section class='system-content'>{content}</section></div>")
    return _document("Sistema", body, refresh=30 if section in {"introspeccion","scheduler"} else 60)


def config_page():
    keys=("PAPER_RISK_PER_TRADE","PAPER_MAX_OPEN_POSITIONS","PAPER_EMERGENCY_MAX_OPEN_POSITIONS","PAPER_MAX_HOLD_MINUTES",
          "PAPER_MAX_POSITION_PCT","PAPER_MAX_TOTAL_EXPOSURE_PCT","PAPER_DAILY_SOFT_STOP_PCT","MAX_DAILY_LOSS_PCT",
          "PAPER_STOP_LOSS_PCT","PAPER_TARGET_GAIN_PCT","PAPER_ECONOMIC_GATE_MODE",
          "PAPER_EXPECTANCY_POLICY","PAPER_MARKET_REGIME_POLICY","PAPER_SECTOR_CONCENTRATION_POLICY",
          "PAPER_AI_GATE_MODE","PAPER_SCALPING_MODE","PAPER_SCALPING_RISK_PER_TRADE",
          "PAPER_SCALPING_MAX_OPEN_POSITIONS","PAPER_SCALPING_MAX_HOLD_MINUTES",
          "PPI_BACKGROUND_INGEST_SECONDS","PAPER_NEWS_INGEST_ENABLED","PAPER_FOCUS_SYMBOLS",
          "PAPER_INITIAL_CAPITAL_ARS","PAPER_INITIAL_CAPITAL_USD",
          "PAPER_INITIAL_CAPITAL_USD_MEP","PAPER_INITIAL_CAPITAL_USD_CCL")
    def _config_origin(key):
        if key == "PAPER_MAX_OPEN_POSITIONS":
            return "LEGACY/compatibilidad; NO gobierna admisión normal en RC4"
        if key == "PAPER_EMERGENCY_MAX_OPEN_POSITIONS":
            return "anti-runaway técnico; valor heredado NO derivado, revisar en Validación"
        if key in {"PAPER_EXPECTANCY_POLICY","PAPER_MARKET_REGIME_POLICY","PAPER_SECTOR_CONCENTRATION_POLICY"}:
            return "policy con evaluación SHADOW/autoridad explícita RC4"
        return f"runtime env generado por gestor de modo {VERSION}"
    rows=''.join(f"<tr><td><code>{_e(key)}</code></td><td>{_e(os.getenv(key,'NO_DEFINIDO'))}</td><td>{_e(_config_origin(key))}</td></tr>" for key in keys)
    mismatch,effective=_mode_mismatch()
    body=(f"<h1>Configuración efectiva</h1><div class='paper-grid'>"
          f"{_card('Modo autoritativo',effective,'data/operation_mode.json','red' if mismatch or effective=='PENDING_CUSTODY_SEAL' else 'green')}"
          f"{_card('Env del dashboard',CONFIGURED_MODE,'Debe coincidir con el manifiesto','red' if mismatch or effective=='PENDING_CUSTODY_SEAL' else 'green')}"
          f"{_card('Órdenes PPI','BLOQUEADAS','No existe modo real habilitable','green')}</div>"
          "<div class='paper-card'><p>Esta tabla muestra valores efectivos no secretos. La procedencia se centraliza en el gestor de modo; las constantes financieras versionadas permanecen en código y se auditan por separado.</p>"
          f"<table class='paper-table'><tr><th>Variable</th><th>Valor efectivo</th><th>Procedencia</th></tr>{rows}</table></div>")
    return _document("Configuración",body,refresh=60)


def logs_page():
    sources=discover_sources()
    chosen=primary_source()
    cards=[]
    actions=[]
    for source in sources:
        size=f"{_locale_number(source.size_bytes/1024,1)} KB"
        cards.append(_card(source.label,size,str(source.path),'green'))
        actions.append(f"<a class='paper-action' href='/api/logs/current?source={_e(source.source_id)}'>Descargar {_e(source.label)}</a>")
    if chosen:
        live="\n".join(tail_lines(chosen,50)) or "El archivo existe pero todavía no contiene líneas."
        source_text=f"Fuente mostrada: {chosen.label} · {chosen.path}"
    else:
        live="Sin líneas disponibles. El exportador host todavía no generó un snapshot."
        source_text="Sin snapshot compartido"
        cards.append(_card('Logs runtime','SIN SNAPSHOT','Esperando porota-log-export-hf6.timer','yellow'))
    body=("<h1>Gestión de logs</h1><div class='paper-grid'>"+''.join(cards)+"</div>"+
          ''.join(actions)+"<div class='paper-card'><h2>Últimas 50 líneas</h2>"
          f"<p class='paper-muted'>{_e(source_text)}</p>"
          f"<pre style='white-space:pre-wrap;overflow-wrap:anywhere'>{_e(live)}</pre></div>"
          "<div class='paper-notice'>Los snapshots son sanitizados y acotados en el host. "
          "El dashboard no recibe acceso al socket de Docker.</div>")
    return _document("Logs",body,refresh=30)


def _authorize(check_auth,request,token,authorization):
    try: check_auth(token,authorization,request.cookies.get("porota_dashboard_session"))
    except TypeError: check_auth(token,authorization)


def install(app,check_auth):
    global _installed
    if _installed or _effective_mode() not in MODE_INFO: return
    _installed=True
    def auth(request,token,authorization): _authorize(check_auth,request,token,authorization)
    @app.get("/analisis",response_class=HTMLResponse)
    def annual_analysis(request:Request,family:str=Query(default=""),instrument:str=Query(default=""),
                       token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        body=annual_instrument_analysis.render_page(family=family,instrument=instrument)
        return HTMLResponse(_document("Análisis anual",body,refresh=0))
    @app.get("/observacion",response_class=HTMLResponse)
    def observacion(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(paper_page(True))
    @app.get("/motor-trading",response_class=HTMLResponse)
    def motor(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(motor_page())
    @app.get("/en-vivo",response_class=HTMLResponse)
    def en_vivo(request:Request,offset:int=Query(default=0,ge=0),limit:int=Query(default=10,ge=1,le=10),
                closed_offset:int=Query(default=0,ge=0),decision_offset:int|None=Query(default=None,ge=0),
                token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        return HTMLResponse(live_page(offset=offset,limit=limit,closed_offset=closed_offset,
                                      decision_offset=decision_offset))
    @app.get("/trading",response_class=HTMLResponse)
    def trading(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(trading_page())
    @app.get("/trading/{section}",response_class=HTMLResponse)
    def trading_section(section:str,request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(trading_page(section))
    @app.get("/instrumentos",response_class=HTMLResponse)
    def instrumentos(request:Request,offset:int=Query(default=0,ge=0,le=50000),
                     q:str=Query(default="",max_length=80),family:str=Query(default="",max_length=40),
                     market:str=Query(default="",max_length=40),currency:str=Query(default="",max_length=40),
                     settlement:str=Query(default="",max_length=40),state:str=Query(default="",max_length=40),
                     token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        return HTMLResponse(instruments_page(offset=offset,limit=10,q=q,family=family,market=market,currency=currency,settlement=settlement,state=state))
    @app.get("/sistema",response_class=HTMLResponse)
    def sistema(request:Request,section:str=Query(default="introspeccion"),token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(system_page(section))
    @app.get("/scalping",response_class=HTMLResponse)
    def scalping(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(scalping_page())
    @app.get("/validacion",response_class=HTMLResponse)
    def validacion(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(validation_page())
    @app.get("/informacion-financiera",response_class=HTMLResponse)
    def financial(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(financial_page())
    @app.get("/reportes",response_class=HTMLResponse)
    def reports(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return HTMLResponse(reports_page())
    @app.get("/api/observer/state")
    def observer_state(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)): auth(request,token,authorization); return JSONResponse(snapshot(include_quotes=False))
    @app.get("/api/paper/caucion-allocations")
    def caucion_allocations(request:Request,limit:int=Query(default=25,ge=1,le=100),
                            offset:int=Query(default=0,ge=0,le=100000),
                            token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        data = allocation_history(DB_PATH,limit=limit,offset=offset,require_workspace=True)
        return JSONResponse(data,status_code=503 if data['state']=='READ_ERROR' else 200)
    @app.post("/api/reports/action4")
    async def action4_publish(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        # A previously PAPER observer row cannot authorize filesystem writes
        # while the manager's authoritative custody seal is still pending.
        if _effective_mode() != "PRODUCTION_PAPER":
            raise HTTPException(409,"Custodia del runtime pendiente o modo PAPER no verificado")
        raw=await request.body()
        if len(raw) > 5 * 1024 * 1024:
            raise HTTPException(413,"Auditoría demasiado grande")
        try:
            payload=json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(400,"JSON inválido")
        if not isinstance(payload,dict):
            raise HTTPException(400,"La auditoría debe ser un objeto JSON")
        try:
            validate_weekly_payload(payload)
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc
        observed=_rows("SELECT mode,real_orders_sent FROM observer_state WHERE id=1")
        if (len(observed)!=1 or observed[0].get("mode")!="PRODUCTION_PAPER" or
                type(observed[0].get("real_orders_sent")) is not int or
                observed[0]["real_orders_sent"]!=0):
            raise HTTPException(409,"Estado PAPER del observer no verificable")
        if _action4_contains_sensitive_key(payload):
            raise HTTPException(400,"La auditoría contiene una clave sensible")
        path=_action4_path()
        path.parent.mkdir(parents=True,exist_ok=True)
        temporary=path.with_name(path.name+".tmp")
        temporary.write_text(json.dumps(payload,ensure_ascii=False,sort_keys=True,indent=2)+"\n",encoding="utf-8")
        os.replace(temporary,path)
        return JSONResponse({"status":"STORED","scope":"RC6","filename":path.name})

    @app.get("/api/reports/action4")
    def action4_download(request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        path=_action4_path()
        if not path.exists() or not path.is_file():
            raise HTTPException(404,"Auditoría Action 4 no disponible")
        return FileResponse(path,media_type="application/json",filename=path.name)

    @app.get("/api/reports/{report_id}/{kind}")
    def report_download(report_id:int,kind:str,request:Request,token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        if kind not in {"pdf","ai"}: raise HTTPException(404,"Tipo no disponible")
        rows=_rows("SELECT * FROM report_registry WHERE id=?",(report_id,))
        if rows and any(str(rows[0].get(key) or "").strip().upper() == "IA_SEMANAL" for key in ("period_type", "report_type")):
            raise HTTPException(404, "Informe retirado")
        if rows and not report_has_content_provenance(rows[0]):
            raise HTTPException(409,LEGACY_REPORT_PROVENANCE_MISSING)
        path=Path(rows[0]["pdf_path" if kind=="pdf" else "ai_path"]) if rows and rows[0].get("pdf_path" if kind=="pdf" else "ai_path") else None
        root=(artifact_root(DB_PATH) / 'reports').resolve()
        if path and kind == "ai":
            path = report_json_path(path)
        if not path or not path.resolve().is_relative_to(root) or not path.is_file():
            raise HTTPException(404,"Informe no disponible")
        if kind == "ai" and path.name.endswith(".json.gz"):
            def json_chunks():
                with gzip.open(path, "rb") as archived:
                    while chunk := archived.read(64 * 1024):
                        yield chunk

            filename = quote(path.name.removesuffix(".gz"), safe="")
            return StreamingResponse(json_chunks(), media_type="application/json",
                                     headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})
        return FileResponse(path,media_type="application/pdf" if kind=="pdf" else "application/json",filename=path.name)
    @app.get("/api/logs/current")
    def log_download(request:Request,source:str=Query(default="observer"),token:str=Query(default=""),authorization:str|None=Header(default=None)):
        auth(request,token,authorization)
        selected=source_by_id(source) or (primary_source() if source=="observer" else None)
        if selected is None:
            raise HTTPException(404,"Log no disponible")
        return FileResponse(selected.path,media_type="text/plain",filename=f"porota_{selected.source_id}.log")
    @app.middleware("http")
    async def paper_truth(request,call_next):
        path=request.url.path
        fast_html={
            "/":home_page,
            "/vivo":live_page,
            "/en-vivo":live_page,
            "/testing":lambda:paper_page(True),
            "/salud":health_page,
            "/scalping":scalping_page,
            "/validacion":validation_page,
            "/historicos":history_page,
            "/aprendizaje":learning_page,
            "/telegram":telegram_page,
            "/dashboard/logs":logs_page,
            "/config":config_page,
        }
        if request.method=="GET" and (path in fast_html or path=="/sre"):
            # This middleware is registered after the legacy browser-session
            # middleware and therefore executes first. Preserve the exact
            # token->cookie redirect and persistent-cookie renewal semantics
            # here so the canonical fast path can skip the expensive legacy
            # handler without weakening authentication.
            import ay_dashboard_auth as dashboard_auth
            token=request.query_params.get("token","")
            session_cookie=request.cookies.get("porota_dashboard_session")
            if token and dashboard_auth.token_valido(token):
                session=dashboard_auth.crear_sesion_desde_token(
                    token,origen=request.client.host if request.client else "local")
                params=[(k,v) for k,v in request.query_params.multi_items() if k!="token"]
                target=path
                if params:
                    target+="?"+urlencode(params)
                response=RedirectResponse(target,status_code=303)
                response.set_cookie(
                    "porota_dashboard_session",session,
                    max_age=dashboard_auth.COOKIE_MAX_AGE_SECONDS,
                    httponly=True,secure=dashboard_auth.ENTORNO=="PRODUCTION",
                    samesite="lax",path="/")
                response.headers["Cache-Control"]="no-store, no-cache, must-revalidate"
                response.headers["Pragma"]="no-cache"
                response.headers["Expires"]="0"
                return response
            session_valid=dashboard_auth.sesion_valida(session_cookie)
            try:
                _authorize(check_auth,request,token,
                           request.headers.get("authorization"))
            except HTTPException as exc:
                return JSONResponse({"detail":exc.detail},status_code=exc.status_code)
            if path=="/sre":
                content=sre_page(request.query_params.get("section","overview"))
            elif path in {"/vivo","/en-vivo"}:
                def _qint(name,default,low=0,high=100000):
                    try: value=int(request.query_params.get(name,str(default)))
                    except (TypeError,ValueError): value=default
                    return max(low,min(high,value))
                content=live_page(
                    offset=_qint("offset",0),
                    limit=_qint("limit",10,1,10),
                    closed_offset=_qint("closed_offset",0),
                    decision_offset=_qint("decision_offset",_qint("offset",0)),
                )
            else:
                content=fast_html[path]()
            response=HTMLResponse(_dedupe_refresh(content))
            if session_valid and dashboard_auth.SESION_SIN_VENCIMIENTO:
                response.set_cookie(
                    "porota_dashboard_session",session_cookie,
                    max_age=dashboard_auth.COOKIE_MAX_AGE_SECONDS,
                    httponly=True,secure=dashboard_auth.ENTORNO=="PRODUCTION",
                    samesite="lax",path="/")
            response.headers["Cache-Control"]="no-store, no-cache, must-revalidate"
            response.headers["Pragma"]="no-cache"
            response.headers["Expires"]="0"
            return response
        response=await call_next(request); ctype=response.headers.get("content-type","")
        legacy_json={"/api/dashboard","/api/v16/estado","/api/v15/estado",
                     "/api/observation-instruments","/api/learning-logs",
                     "/api/failed-notifications","/reports/monthly"}
        if request.url.path in legacy_json and response.status_code < 400:
            return JSONResponse({
                "error":"LEGACY_DATASET_NOT_AVAILABLE_IN_PRODUCTION_PAPER",
                "detail":"Este endpoint pertenece al motor legacy y no describe el estado operativo RC6. Usar /api/observer/state.",
                "mode":_effective_mode(),
            },status_code=409)
        if "text/html" not in ctype or response.status_code>=400: return response
        body=b"".join([chunk async for chunk in response.body_iterator]); content=body.decode("utf-8","replace")
        # /vivo es el nombre histórico de la actividad en tiempo real. En
        # simulación productiva debe ser un alias real del panel consolidado,
        # no una vista heredada meramente retocada por _canonicalize().
        # Las rutas RC6 ya devuelven el documento canónico. Re-renderizarlas aquí
        # duplicaba snapshot()/SQLite y hacía colapsar /en-vivo.
        if "id='porota-canonical-nav'" in content and "paper-page" in content:
            headers=dict(response.headers); headers.pop("content-length",None)
            return HTMLResponse(_dedupe_refresh(content),status_code=response.status_code,headers=headers)
        replacements={"/":home_page,"/vivo":live_page,"/en-vivo":live_page,"/testing":lambda:paper_page(True),"/salud":health_page,"/scalping":scalping_page,"/validacion":validation_page,"/historicos":history_page,"/aprendizaje":learning_page,"/telegram":telegram_page,"/dashboard/logs":logs_page,"/config":config_page}
        if request.url.path=="/sre": content=sre_page(request.query_params.get("section","overview"))
        elif request.url.path in replacements:
            try:
                offset=max(0,int(request.query_params.get("offset","0")))
            except (TypeError,ValueError):
                offset=0
            try:
                limit=min(10,max(1,int(request.query_params.get("limit","10"))))
            except (TypeError,ValueError):
                limit=10
            content=(live_page(offset=offset,limit=limit)
                     if request.url.path in {"/vivo","/en-vivo"}
                     else replacements[request.url.path]())
        else: content=_canonicalize(content,request.url.path)
        headers=dict(response.headers); headers.pop("content-length",None)
        return HTMLResponse(_dedupe_refresh(content),status_code=response.status_code,headers=headers)
