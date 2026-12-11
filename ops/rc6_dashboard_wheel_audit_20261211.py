"""Take one measured READ_ONLY cut of the authenticated RC6 dashboard."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

from playwright.sync_api import Error, sync_playwright

from rc6_trader_dashboard import view_common
from rc6_trader_dashboard.components import Field, number
from rc6_trader_dashboard.family_execution import FAMILIES as MODEL_FAMILIES, execution_url
from rc6_trader_dashboard.family_sources import FAMILIES as SOURCE_FAMILIES
from rc6_trader_dashboard.views_trading import FAMILY_DETAILS
from scripts import rc6_dashboard_playwright_postdeploy as canonical
from scripts.porota_actions_host import connection, ssh_run


DESKTOP = {"width": 1440, "height": 900}
TABLET = {"width": 800, "height": 1100}
BOOT_SHA = "e76eccf3358f1bb9571b67d8c5a26e1f4be4f1c5"
BOOT_DEPLOY = "414019275d7028f058efcc4fde6630f09f70a5bb"
EXTRAS = {
    **canonical.SECONDARY_ROUTES,
    "/trading?family_view=shadow": "trading/resumen",
    "/universo/familias?family_view=shadow": "universo/familias",
    "/universo/familias?family_view=motores": "universo/familias",
    "/trading?family_view=fuentes": "trading/resumen",
    **{"/trading?family_view=fuentes&family=" + key: "trading/resumen" for key in SOURCE_FAMILIES},
    **{execution_url("/trading", key): "trading/resumen" for key in (None, *MODEL_FAMILIES)},
    **{"/analitica/contrafactuales?channel=" + key: "analitica/contrafactuales"
       for key in ("rendimiento", "receipts", "receipt-history")},
    "/riesgo?caja=cobros&currency=ARS": "riesgo/resumen",
}
CAPACITY_FIELDS = {
    "Motor": "engine",
    "Recomendación de apertura SHADOW": "state",
    "Cupo OPEN demostrado (variantes)": "safe_capacity",
    "Ampliación automática del cupo base": "baseline_mode",
    "Cupo base configurado (variantes)": "baseline_limit",
    "HOT prospectivos": "hot",
    "WARM": "warm",
    "Hora del plan SHADOW": "as_of",
    "Hora de la recomendación OPEN": "capacity_clock",
    "Identidades con pares sostenidos en la ventana IOL": "capacity_pairs",
    "Ciclos que sustentan la recomendación IOL": "capacity_cycles",
    "Último ciclo observado del scanner IOL": "scanner.observed_at",
    "Vigencia del último ciclo observado": "scanner.freshness",
    "Ciclos completos en la ventana observada": "scanner.completed_cycles",
    "Pares de negocio y libro en el último ciclo": "scanner.latest_pair_count",
    "Techo calculado del scanner por lote": "scanner.scanner_batch_limit",
    "Llamadas planificadas para salidas por minuto": "scanner.planned_exit_calls",
    "Llamadas asignadas al colector por minuto": "scanner.planned_collector_calls",
    "Presupuesto REST usado para el plan por minuto": "scanner.calls_per_minute",
    "Control de frecuencia REST": "scanner.rate_mode",
    "Ritmo REST efectivo al cierre del ciclo por minuto": "scanner.capacity_per_minute",
    "Cupo por selección completa": "scalping.batch_limit",
    "Ventanas recientes del ciclo": "scalping.fresh_count",
    "Ciclos registrados en la rueda": "scalping.cycles",
    "Selector / capacidad": "selector",
    "Órdenes reales": "real_orders_sent",
}
FIELD_LABELS = {field.label for value in vars(view_common).values() if isinstance(value, tuple)
                for field in value if isinstance(field, Field)}
FIELD_LABELS |= {field.label for group in FAMILY_DETAILS.values() for field in group}
FIELD_LABELS |= set(CAPACITY_FIELDS)
SAFE_LABELS = sorted(FIELD_LABELS | set(canonical.NAVIGATION_LABELS.values()) | set(SOURCE_FAMILIES.values()) | {
    "Detalle", "Cerrar detalle", "Actualizar datos", "Capacidad & Coverage", "Coverage causal", "Seguridad PAPER",
    "Seguimiento PAPER por familia", "Aptitud del catálogo por familia", "Routing de familias · evaluación SHADOW",
    "Resultados SHADOW por familia", "Casos de los motores SHADOW", "Ver observación SHADOW",
    "Fuentes por familia", "Volver a seguimiento PAPER", "Elegir familia", "Elegir otra familia",
    "Corte del worker SCALPING", "Catálogo de referencia para SCALPING", "Dinero real bloqueado por política RC6",
    "Cupo base · ampliación dinámica bloqueada", "Sin cupo OPEN acreditado en este corte.", "Navegación",
    "Posiciones abiertas PAPER", "Salidas factuales PAPER", "Patrimonio y caja PAPER por moneda",
    "Colocaciones caución · ledger PAPER", "Porota Trading RC6", "Modo runtime", "Sesión", "Hora del corte",
    "Autenticación IOL REST", "Última recepción de mercado del scanner", "Heartbeat",
})
SAFE_CODES = {
    "EQUITY_SPOT", "SCALPING", "BASELINE_FAIL_CLOSED", "SHADOW_RECOMMENDATION", "SHADOW",
    "IOL_REST", "PAPER", "PRODUCTION_PAPER", "MARKET_OPEN", "MARKET_CLOSED", "OPEN", "CLOSED", "PREOPEN",
    "FRESH", "STALE", "HOLD", "OBSERVE_ONLY", "BLOCKED", "NO_VERIFICADO", "AVAILABLE", "READY",
    "Adaptativo", "Fijo configurado", "Verde", "Rojo", "Amarillo", "VERDE", "ROJO", "AMARILLO", "GRIS",
}
SAFE_REASONS = {
    "El presupuesto vigente quedó asignado a las reservas.",
    "Faltan pares frescos sostenidos en tres ciclos.",
    "El ajuste de ritmo REST no quedó acreditado.",
    "Un ciclo de la ventana no acreditó sus lecturas.",
    "El reloj de la medición quedó fuera de la ventana.",
    "Sin cupo OPEN acreditado en este corte.",
    "La medición OPEN venció (120 s).",
    "Venció el plazo de la recomendación OPEN.",
    "El plan SHADOW pertenece a otro tramo de la rueda.",
    "Cupo base · ampliación dinámica bloqueada",
    "La fase spot PAPER es CLOSED. La capacidad ejecutable se mide durante OPEN.",
    "La fase spot PAPER es PREOPEN. La capacidad ejecutable se mide durante OPEN.",
}
ISSUE_CODES = frozenset((
    "IOL_CAPACITY_RATE_CONTROL_UNVERIFIED", "IOL_CAPACITY_INSUFFICIENT_DISTINCT_PAIRS",
    "IOL_CAPACITY_CYCLE_UNVERIFIED", "IOL_CAPACITY_NO_SCANNER_SLOT", "IOL_CAPACITY_STALE_OR_FUTURE",
    "SHADOW_EVIDENCE_CAPACITY_REACHED", "SHADOW_COLD_PACK_QUOTA",
    "SHADOW_UNATTRIBUTED_QUOTA_INVENTORY", "SHADOW_REQUIRED_UPPER_BOUND_EXCEEDED",
    "SHADOW_CUT_NOT_FRESH", "COMMITTED_GENERATION_REJECTED",
))
SEVERITY_FIELDS = sorted(FIELD_LABELS)
VISIBLE_FACTS = r"""(root, labels) => {
    const clean = value => (value || '').replace(/\s+/g, ' ').trim();
    const visible = node => !node.closest('[hidden], [aria-hidden=true], dialog:not([open]), details:not([open])')
        && node.getClientRects().length && getComputedStyle(node).visibility === 'visible';
    const facts = [...root.querySelectorAll('dd, td[data-label]:not([data-label="Detalle"]), .metric-value')]
        .filter(visible);
    const text = clean(root.innerText);
    const problems = {};
    const add = (code, label) => {
        const name = labels.includes(label) ? label : '(campo)';
        const group = problems[code] ??= {};
        group[name] = (group[name] || 0) + 1;
    };
    for (const fact of facts) {
        const value = clean(fact.innerText);
        const name = clean(fact.dataset.label || fact.previousElementSibling?.innerText);
        if (!value || /^(undefined|null|NaN|Infinity)$/i.test(value)) add('EMPTY_OR_INVALID', name);
        if (/^(El productor de esta fila|Falta el valor numérico|Falta el reloj de)\b/i.test(value))
            add('GENERIC_FIELD_GAP', name);
        if (/recibo no identifica la moneda|Moneda de este importe.{0,15}sin acreditar/i.test(value))
            add('AMOUNT_CURRENCY_UNVERIFIED', name);
        if (/^(últim[oa]|evaluado|corte del ledger|primera recepción)\b/i.test(name)) {
            const stamp = fact.querySelector('time[datetime]')?.getAttribute('datetime');
            if (stamp && Date.parse(stamp) > Date.now() + 15000) add('FUTURE_OBSERVATION', name);
        }
    }
    if (/\b(Internal Server Error|Traceback \(most recent call last\)|Error al cargar)\b/i.test(text))
        add('VISIBLE_LOAD_ERROR');
    return {facts: facts.length, problems};
}"""
DIALOG_FACTS = r"""(trigger, labels) => {
    const clean = value => (value || '').replace(/\s+/g,' ').trim();
    const dialog = document.getElementById(trigger.getAttribute('aria-controls'));
    const title = document.getElementById(dialog.getAttribute('aria-labelledby'));
    const close = dialog.querySelector('.dialog-heading button,button[aria-label="Cerrar detalle"]');
    const box = node => node?.getBoundingClientRect();
    const fits = node => {
        const b = box(node);
        return !!b && b.width > 0 && b.height > 0 && b.left >= -1 && b.top >= -1 &&
            b.right <= innerWidth + 1 && b.bottom <= innerHeight + 1;
    };
    const content = dialog.querySelector('.dialog-body');
    const rows = [...dialog.querySelectorAll('.dialog-body > dl.facts > div')].map(row =>
        [clean(row.querySelector(':scope > dt')?.textContent), clean(row.querySelector(':scope > dd')?.textContent)]);
    const cells = [...(trigger.closest('tr')?.querySelectorAll('td[data-label]:not([data-label="Detalle"])') || [])];
    const mismatched = cells.filter(cell => !rows.some(([label, value]) =>
        label === clean(cell.dataset.label) && value === clean(cell.textContent)))
        .map(cell => labels.includes(cell.dataset.label) ? cell.dataset.label : '(campo)');
    const checkTitle = trigger.matches('tr button') ? clean(trigger.textContent) === clean(title?.textContent) : !!title;
    let scrolls = true;
    if (content && content.scrollHeight > content.clientHeight + 3) {
        const orig = content.scrollTop;
        content.scrollTop = orig + 30;
        scrolls = content.scrollTop > orig;
        content.scrollTop = orig;
    }
    return {title: checkTitle, layout: fits(dialog) && fits(close),
        has_data: rows.length > 0 || (!cells.length && clean(content?.textContent).length > 0),
        mismatched, scrolls, focus: dialog.contains(document.activeElement)};
}"""
MASK_SCRIPT = r"""({labels, codes, numeric, reasons}) => {
    const allowed = new Set([...labels, ...codes, ...reasons]);
    const numericFields = new Set(numeric);
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const saved = [];
    for (let node; (node = walker.nextNode());) {
        const el = node.parentElement;
        if (!el || el.closest('script,style,template,noscript')) continue;
        const clean = node.nodeValue.trim();
        if (allowed.has(clean)) continue;
        const field = el.closest('dd, td[data-label], .metric-value, .strip-item');
        const label = field?.dataset.label || field?.previousElementSibling?.textContent?.trim() ||
            field?.querySelector(':scope > b')?.textContent?.trim();
        if (numericFields.has(label) && /^(?:\d[\d.,]{0,10}|[+-]?\d[\d.,]{0,10} s)$/.test(clean)) continue;
        const hidden = node.nodeValue.replace(/\S/g, '•');
        if (hidden !== node.nodeValue) {
            saved.push([node, node.nodeValue]);
            node.nodeValue = hidden;
        }
    }
    window.rc6AuditRestore = () => { for (const [node, value] of saved) node.nodeValue = value; delete window.rc6AuditRestore; };
}"""
MASK_CSS = (
    "input,textarea,select,img,picture,svg,canvas,video,iframe,object,embed,[contenteditable]{visibility:hidden!important}"
    "*::before,*::after{content:none!important}"
    "*{background-image:none!important;text-shadow:none!important}"
)


HOST_SOURCE = r"""
import json, os, re, sys
from pathlib import Path
sha, deploy, tree = sys.argv[1:4]
assert os.getuid() == os.geteuid() > 0
assert all(re.fullmatch('[0-9a-f]{40}', x) for x in (sha, deploy, tree))
source = Path.home()/'.local/state/porota-rc6/releases'/sha/'source'
assert source.is_dir() and all(not p.is_symlink() for p in (source,*source.parents))
sys.path.insert(0,str(source))
from scripts.porota_rootless_host import Identity, read_release_state
from scripts.porota_rootless_jobs import scheduler_lock, verified_host
identity = Identity.current()
with scheduler_lock(identity):
    manager, current, _ = verified_host(Path('/opt/porota-trading'), identity)
    assert (current['source_sha'], current['deployment_sha'], current['source_tree'],
            current['health']['orders_guard']) == (sha, deploy, tree, 'BLOCKED')
    probe = sys.stdin.read(16384)
    data = manager.docker.call('container','exec',current['roles']['dashboard'],
              'python','-B','-c',probe,sha,tree,timeout=15)
    assert len(data) <= 20000 and read_release_state(identity)[0] == current
    print(json.dumps(json.loads(data), separators=(',',':'), allow_nan=False))
"""
NATIVE_SOURCE = r"""
import json, os, re, sys
from datetime import datetime, timezone
from pathlib import Path
from cg_paper_workspace import database_path
from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_trader_dashboard.projection import Store, Projection, utc_clock
from rc6_trader_dashboard.datasets import shadow_rows

def codes(value):
    return value if isinstance(value, str) and re.fullmatch('[A-Z][A-Z0-9_]{1,100}', value) else None

def count(value):
    return value if type(value) is int and 0 <= value <= 1_000_000_000 else None

def clock(value):
    return utc_clock(value)

assert (os.getenv('POROTA_BUILD_SHA'),os.getenv('POROTA_CANDIDATE_TREE_SHA')) == tuple(sys.argv[1:3])
now = datetime.now(timezone.utc)
with Store(database_path(),now=now) as store:
    assert store.connection is not None and store.connection.execute('PRAGMA query_only').fetchone()[0] == 1
    p = Projection(store)
    state = p.runtime
    live = p.live_selection
    current = live if live.get('state') == 'LIVE_SELECTION' else p.shadow
    report = current.get('report') or {}
    raw_plans = report.get('engines') or {}
    page = shadow_rows(p,'capacity')
    row_fields=('safe_capacity','baseline_limit','hot','warm','capacity_pairs','capacity_cycles')
    scanner_fields=('completed_cycles','latest_pair_count','scanner_batch_limit','planned_exit_calls',
                    'planned_collector_calls','calls_per_minute','capacity_per_minute')
    rows = []
    for row in page.rows:
        if row.get('engine') not in ('EQUITY_SPOT','SCALPING'):
            continue
        raw = raw_plans.get(row['engine'],{}).get('capacity') or {}
        scanner = row.get('scanner') or {}
        vals = dict(engine=row['engine'],as_of=clock(row.get('as_of')),capacity_clock=clock(row.get('capacity_clock')),
                    raw_status=codes(raw.get('status')),raw_safe_limit=count(raw.get('safe_limit')),
                    state=codes(row.get('state')),baseline_mode=codes(row.get('baseline_mode')),
                    reasons=[codes(x) for x in (raw.get('reason_codes') or [])[:8] if codes(x)],
                    scanner={k:count(scanner.get(k)) for k in scanner_fields})
        vals['scanner'].update(observed_at=clock(scanner.get('observed_at')),freshness=codes(scanner.get('freshness')),
             rate_mode=scanner.get('rate_mode') if scanner.get('rate_mode') in ('Adaptativo','Fijo configurado') else None)
        vals.update({key:count(row.get(key)) for key in row_fields})
        rows.append(vals)
    from rc6_trader_dashboard.projection import json_object
    scalping = p.scalping_worker
    detail = json_object(scalping.get('detail'))
    result = dict(at=now.isoformat(), runtime_mode=codes(state.get('mode')),
                  real_orders_sent=count(state.get('real_orders_sent')),orders_guard='BLOCKED',market_phase=byma_paper_spot_phase(now),
                  session=codes(state.get('session_state')),selection=codes(current.get('state')),
                  report_at=clock(report.get('as_of')),capacity_page_state=codes(page.state),engines=rows,
                  scalping=dict(at=clock(scalping.get('as_of')),freshness=codes(scalping.get('freshness')),
                                batch_limit=count(detail.get('batch_limit')),fresh_count=count(scalping.get('fresh_count'))))
    print(json.dumps(result, allow_nan=False))
"""


def clean_error(error, default):
    label = str(error)
    return label if re.fullmatch(r"[A-Z][A-Z0-9_]{1,90}", label) else default


def native(runtime):
    args = [runtime[key] for key in ("source_sha", "deployment_sha", "source_tree")]
    with connection(os.environ) as (ssh, _, _):
        result = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-c", HOST_SOURCE, *args],
                         data=NATIVE_SOURCE.encode(), timeout=35)
    if result.returncode or len(result.stdout) > 20000:
        error = result.stderr.strip().splitlines()[-1:]
        label = error[0].split(b":", 1)[0].decode(errors="ignore") if error else ""
        return {"state": "NO_VERIFICADO", "reason": ({
            "AssertionError": "SOURCE_ATTESTATION_MISMATCH",
            "ModuleNotFoundError": "SOURCE_IMPORT_FAILED",
            "AttributeError": "SOURCE_ATTRIBUTE_UNAVAILABLE",
            "ValueError": "SOURCE_DATA_UNAVAILABLE",
            "TypeError": "SOURCE_TYPE_UNVERIFIED",
            "KeyError": "SOURCE_FIELD_UNAVAILABLE",
        }).get(label, "SOURCE_READ_UNAVAILABLE")}
    return {"state": "VALIDADO_RUNTIME", **json.loads(result.stdout)}


def safe_capacity_value(value):
    text = " ".join(value.get("text", "").split())
    stamp = value.get("clock")
    if stamp:
        try:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
        except ValueError:
            pass
    if text in SAFE_REASONS or text in SAFE_CODES or re.fullmatch(r"\d[\d.,]{0,10}", text):
        return text
    for reason in sorted(SAFE_REASONS, key=len, reverse=True):
        if reason in text:
            return reason
    badge = value.get("badge")
    return badge if badge in SAFE_CODES else None


READ_CAPACITY = r"""(root, labels) => {
    const clean = value => (value || '').replace(/\s+/g,' ').trim();
    const output = {};
    for (const el of root.querySelectorAll('dd, td[data-label], .metric-value, .strip-item')) {
        if (!el.getClientRects().length || el.closest('dialog:not([open]),[hidden]')) continue;
        const label = el.dataset.label || clean(el.querySelector(':scope > b')?.textContent) ||
            clean(el.previousElementSibling?.textContent);
        if (!labels.includes(label)) continue;
        const value = el.matches('.strip-item') ? el.querySelector(':scope > span') : el;
        if (value) output[label] = {text: clean(value.innerText), clock: value.querySelector('time')?.dateTime,
            badge: value.querySelector('[data-status]')?.dataset.status};
    }
    const text = root.innerText;
    output.reason_codes = [...new Set(text.match(/\b(?:IOL_CAPACITY_[A-Z_]+|SHADOW_(?:EVIDENCE|COLD|REQUIRED|UNATTRIBUTED)_[A-Z_]+)\b/g) || [])];
    return output;
}"""


def observed_capacity(root):
    raw = root.evaluate(READ_CAPACITY, sorted(CAPACITY_FIELDS))
    codes = [code for code in raw.pop("reason_codes") if code in ISSUE_CODES]
    return {**{CAPACITY_FIELDS[label]: safe_capacity_value(value) for label, value in raw.items()}, "reasons": codes}


def merge_facts(row, evidence):
    row["facts"] += evidence["facts"]
    for code, fields in evidence["problems"].items():
        row["problems"].setdefault(code, Counter()).update(fields)


def screen(page, output, name, target=None):
    page.evaluate(MASK_SCRIPT, {"labels": SAFE_LABELS, "codes": sorted(SAFE_CODES), "reasons": sorted(SAFE_REASONS),
                                "numeric": sorted(CAPACITY_FIELDS)})
    out = output / f"{name}.png"
    try:
        if target is None:
            page.screenshot(path=str(out), style=MASK_CSS, animations="disabled", timeout=2500)
        else:
            target.screenshot(path=str(out), style=MASK_CSS, animations="disabled", timeout=2500)
        return out.name
    except Error:
        out.unlink(missing_ok=True)
        return None
    finally:
        page.evaluate("() => window.rc6AuditRestore?.()")


def inspect_modal(page, button, index, row, viewport, deadline, output, tag):
    record = {"ordinal": index, "kind": "row" if button.evaluate("b => !!b.closest('tr[data-row]')") else "standalone"}
    if time.monotonic() >= deadline:
        return {**record, "problem": "DEADLINE"}
    control = button.get_attribute("aria-controls")
    if not control or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", control):
        return {**record, "problem": "ARIA_CONTROL_INVALID"}
    dialog = page.locator("dialog[id=" + json.dumps(control) + "]")
    if dialog.count() != 1:
        return {**record, "problem": "DIALOG_TARGET_COUNT"}
    try:
        button.click(timeout=1200)
        record["opened"] = dialog.evaluate("d => d.open && d.matches(':modal')")
        if not record["opened"]:
            return {**record, "problem": "DIALOG_NOT_MODAL"}
        record.update(button.evaluate(DIALOG_FACTS, SEVERITY_FIELDS))
        if viewport == "desktop":
            merge_facts(row, dialog.evaluate(VISIBLE_FACTS, SEVERITY_FIELDS))
            if row["path"] in {"/en-vivo/capacidad", "/universo/coverage"} and record["kind"] == "row":
                record["capacity"] = observed_capacity(dialog)
            if time.monotonic() < deadline - 8:
                record["image"] = screen(page, output, f"{tag}-detalle-{index:02}", dialog)
        if record["kind"] == "standalone":
            close = dialog.get_by_role("button", name="Cerrar detalle", exact=True)
            if close.count() == 1:
                close.click(timeout=1200)
            else:
                page.keyboard.press("Escape")
        else:
            page.keyboard.press("Escape")
        record["closed"] = not dialog.evaluate("d => d.open")
        record["focus_restored"] = button.evaluate("node => node === document.activeElement")
    except Error:
        record["problem"] = "PLAYWRIGHT_DIALOG_ERROR"
    finally:
        if dialog.evaluate("d => d.open"):
            page.keyboard.press("Escape")
    return record


def inspect_view(page, base, row, view, output, deadline, index, *, extra=False):
    path = row["path"]
    if extra:
        response = page.goto(base + path, wait_until="domcontentloaded", timeout=8000)
        row["http_status"] = response.status if response else None
        row["verified"] = bool(response and response.ok
                               and page.locator("#terminal-content").get_attribute("data-view") == view)
        row["navigation"] = "RELATED_VIEW"
    else:
        canonical.audit_route(page, base, path, view, row)
    if not row["verified"]:
        return
    root = page.locator("#terminal-content")
    row.update(facts=0, problems={}, images={}, viewports={}, disclosures={"available": 0, "opened": 0})
    merge_facts(row, page.locator("body").evaluate(VISIBLE_FACTS, SEVERITY_FIELDS))
    if path in {"/en-vivo", "/en-vivo/capacidad", "/universo/coverage", "/trading/scalping", "/trading?family_view=shadow"}:
        row["quota"] = observed_capacity(root if path != "/en-vivo" else page.locator("body"))
    row["named_quota_codes"] = [code for code in sorted(ISSUE_CODES) if page.get_by_text(code, exact=False).count()]
    if path == "/trading?family_view=shadow":
        row["quota_columns_present"] = sum(root.get_by_role("columnheader", name=label, exact=True).count()
                                           for label in CAPACITY_FIELDS)
        row["shadow_routing_visible"] = root.get_by_role("table", name=re.compile("SHADOW|Aptitud")).count()
    scroll_top = "() => window.scrollTo({top:0,left:0,behavior:'instant'})"
    tag = f"{index:02}"
    buttons = root.locator("button[data-detail-dialog]:visible")
    nudge = 0
    for viewport, dimensions in (("desktop", DESKTOP), ("tablet", TABLET)):
        page.set_viewport_size(dimensions)
        page.evaluate(scroll_top)
        row["images"][viewport] = screen(page, output, tag + "-" + viewport)
        row["viewports"][viewport] = {
            "overflow_px": page.evaluate("() => Math.max(0, document.documentElement.scrollWidth-innerWidth)"),
            "available": buttons.count(), "modals": [],
        }
        if viewport == "desktop":
            # Read and capture all first-page dialog contents once. At tablet
            # size re-test the same buttons and their geometry and focus.
            nudge = buttons.count()
        for ordinal, button in enumerate(buttons.all(), 1):
            results = row["viewports"][viewport]["modals"]
            if time.monotonic() >= deadline:
                break
            results.append(inspect_modal(page, button, ordinal, row, viewport, deadline, output, tag))
        if viewport == "tablet" and nudge != buttons.count():
            row["viewport_button_count_differs"] = True
    page.set_viewport_size(DESKTOP)
    summaries = root.locator("details > summary:visible")
    row["disclosures"]["available"] = summaries.count()
    for control in summaries.all():
        if time.monotonic() >= deadline:
            break
        details = control.locator("xpath=..")
        originally = details.evaluate("d => d.open")
        if not originally:
            try:
                control.click(timeout=1200)
                if details.evaluate("d => d.open"):
                    merge_facts(row, details.evaluate(VISIBLE_FACTS, SEVERITY_FIELDS))
                    row["disclosures"]["opened"] += 1
                    control.click(timeout=1200)
            except Error:
                pass
        else:
            row["disclosures"]["opened"] += 1


def reconcile_quota(row, source):
    actual = [modal.get("capacity", {}) for modal in row.get("viewports", {}).get("desktop", {}).get("modals", [])]
    actual = {item["engine"]: item for item in actual if item.get("engine")}
    result = {}
    for origin in source.get("engines", []):
        engine = origin["engine"]
        shown = actual.get(engine)
        item = result[engine] = {"same_clock": bool(shown and origin.get("as_of") and origin["as_of"] == shown.get("as_of")),
                                 "mismatches": []}
        if not item["same_clock"]:
            continue
        for field, shown_value in shown.items():
            if field in {"reasons", "state"}:
                continue
            if "." in field:
                owner, key = field.split(".", 1)
                expected = origin.get(owner, {}).get(key)
            else:
                expected = origin.get(field)
            if field == "safe_capacity" and expected is None and shown_value in {
                None, "NO_VERIFICADO", "Sin cupo OPEN acreditado en este corte."
            }:
                continue
            if type(expected) is int:
                expected = number(expected, 0)
            if expected != shown_value:
                item["mismatches"].append(field)
    return result


def semantic_checks(page, base, receipt):
    def fci():
        page.goto(base + "/trading/tesoreria", wait_until="domcontentloaded", timeout=8000)
        canonical.audit_fci_paper(page, base, {}, installed=True)

    def milestones():
        page.goto(base + "/sistema/validacion", wait_until="domcontentloaded", timeout=8000)
        canonical.audit_milestones(page, {}, expected=canonical.source_evidence(page, base, "validation"))

    def families():
        page.goto(base + "/trading", wait_until="domcontentloaded", timeout=8000)
        evidence = {k: receipt[k] for k in ("source_sha", "source_tree")}
        canonical.audit_family_execution(page, base, evidence, installed=True)
        receipt["family_model_coverage"] = {
            family: {"pages": len(cuts), "cases_checked": sum(len(cut["rows"]) for cut in cuts),
                     "phase": cuts[0]["market_phase"] if cuts else None}
            for family, cuts in evidence["family_execution"]["families"].items()
        }

    for name, check in (("fci_paper", fci), ("validation_receipt", milestones), ("shadow_family_math", families),
                        ("historical_date_filters", lambda: canonical.audit_analytics_history(page, base, {})),
                        ("cash_receipts", lambda: canonical.audit_cash_receipts(page, base, {})),
                        ("family_reference_sources", lambda: (page.goto(base + "/trading"), canonical.audit_family_sources(page, base)))):
        try:
            check()
            receipt["semantic_checks"][name] = "VALIDADO_RUNTIME"
        except (Error, ValueError, AssertionError, KeyError) as error:
            receipt["semantic_checks"][name] = clean_error(error, "SOURCE_COMPARISON_UNVERIFIED")


def browse(base, runtime, output, receipt):
    deadline = time.monotonic() + canonical.PROXY_SECONDS - 45
    with sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
        context = browser.new_context(viewport=DESKTOP, service_workers="block", accept_downloads=False)
        context.route("**/*", lambda route: route.continue_() if route.request.method == "GET"
                      and route.request.url.startswith(base + "/") else route.abort())
        page = context.new_page()
        page.set_default_timeout(4200)
        errors = []
        page.on("pageerror", lambda _: errors.append(True))
        health = page.goto(base + "/health", wait_until="domcontentloaded", timeout=8000)
        if not health or not health.ok or health.json().get("status") != "ok":
            raise ValueError("DASHBOARD_HEALTH_FAILED")
        page.goto(base + "/", wait_until="domcontentloaded", timeout=8000)
        paths = [(k,v,False) for k,v in canonical.CANONICAL_PATHS.items()] + [(k,v,True) for k,v in EXTRAS.items()]
        receipt["canonical_target"] = len(canonical.CANONICAL_PATHS)
        receipt["related_target"] = len(EXTRAS)
        for index, (path, view, extra) in enumerate(paths, 1):
            row = {"path": path, "canonical": not extra, "verified": False}
            receipt["routes"].append(row)
            if time.monotonic() >= deadline - 10:
                row["reason"] = "SCAN_TIMEBOX"
                continue
            try:
                if path == "/en-vivo/capacidad":
                    receipt["native_quota"] = native(runtime)
                inspect_view(page, base, row, view, output, deadline, index, extra=extra)
                if path == "/en-vivo/capacidad":
                    receipt["quota_comparison"] = reconcile_quota(row, receipt["native_quota"])
            except (Error, ValueError) as error:
                row["reason"] = clean_error(error, "VIEW_ASSERTION_OR_NAVIGATION_UNVERIFIED")
                page.keyboard.press("Escape")
                page.set_viewport_size(DESKTOP)
        receipt["semantic_checks"] = {}
        if time.monotonic() <= deadline - 65:
            semantic_checks(page, base, receipt)
        else:
            receipt["semantic_checks"]["scope"] = "SCAN_TIMEBOX"
        receipt["javascript_errors"] = len(errors)
        receipt["browser_version"] = browser.version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    receipt = {"state": "NO_VERIFICADO", "read_only": True, "routes": [],
               "started_at": datetime.now(timezone.utc).isoformat()}
    try:
        runtime = canonical.decode_receipt(args.runtime.read_bytes())
        expected = canonical.coordinates(runtime)
        canonical.validate_runtime_receipt(runtime, expected, 0)
        if (runtime["source_sha"], runtime["deployment_sha"]) != (BOOT_SHA, BOOT_DEPLOY):
            raise ValueError("PREVIOUS_ATTESTATION_MISMATCH")
        receipt.update({key: expected[key] for key in ("source_sha", "source_tree", "image_id", "attempt")},
                       deployment_sha=runtime["deployment_sha"])
        with canonical.dashboard_tunnel(expected, os.environ) as base:
            browse(base, runtime, args.output, receipt)
        receipt["runtime_attested"] = True
        all_routes = all(row["verified"] and "reason" not in row for row in receipt["routes"])
        all_modals = all(view["available"] == len(view["modals"])
                         and all(item.get("opened") is True for item in view["modals"])
                         for route in receipt["routes"] for view in route.get("viewports", {}).values())
        if all_routes and all_modals and not receipt["javascript_errors"]:
            receipt["state"] = "VALIDADO_RUNTIME"
    except (Error, OSError, ValueError, AssertionError) as error:
        receipt["reason"] = clean_error(error, "READ_ONLY_BROWSER_UNAVAILABLE")
    finally:
        receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
        (args.output / "dashboard-audit.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    return 0 if receipt["state"] == "VALIDADO_RUNTIME" else 1


if __name__ == "__main__":
    raise SystemExit(main())
