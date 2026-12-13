"""Read the installed dashboard and its actual dialogs through the release tunnel."""
import argparse
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error, sync_playwright

from bs_instrument_contracts import FAMILIES
from rc6_trader_dashboard.family_execution import FAMILIES as MODEL_FAMILIES, execution_url
from rc6_trader_dashboard.family_sources import FAMILIES as SOURCE_FAMILIES
from urllib.parse import parse_qs, urlencode
from scripts import rc6_dashboard_playwright_postdeploy as release

JOURNALS = os.environ.get("AUDIT_SCOPE") == "JOURNALS"
RELATED = {
    "/sistema/scheduler?offset=20": "sistema/scheduler",
    "/trading/cauciones?caucion_view=decisiones": "trading/cauciones",
    "/analitica/contrafactuales?channel=momento": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=gates": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=exits": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=receipt-history": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=rendimiento": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=profiles": "analitica/contrafactuales",
    "/universo/familias?family_view=motores": "universo/familias",
    "/trading?family_view=shadow": "trading/resumen",
    "/analitica/contrafactuales?channel=resultados&q=BBAR": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&engine=SCALPING": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&currency=ARS&engine=SPOT": "analitica/contrafactuales",
    "/riesgo?caja=cobros&currency=ARS": "riesgo/resumen",
    "/riesgo?caja=cobros&currency=USD": "riesgo/resumen",
    "/riesgo?caja=cobros&currency=USD_MEP": "riesgo/resumen",
    "/riesgo?caja=cobros&currency=USD_CCL": "riesgo/resumen",
    "/instrumentos?family=ACCIONES": "instrumentos/buscador",
    "/instrumentos?family=BONOS": "instrumentos/buscador",
    "/instrumentos?family=CAUCIONES": "instrumentos/buscador",
    "/instrumentos?family=CEDEARS": "instrumentos/buscador",
    "/instrumentos?family=ETFS": "instrumentos/buscador",
    "/instrumentos?family=FCI": "instrumentos/buscador",
    "/instrumentos?family=FUTUROS": "instrumentos/buscador",
    "/instrumentos?family=LETRAS": "instrumentos/buscador",
    "/instrumentos?family=OBLIGACIONES": "instrumentos/buscador",
    "/instrumentos?family=OPCIONES": "instrumentos/buscador",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=10": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=20": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=30": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=40": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=50": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=60": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=70": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=80": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=90": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=100": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=110": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=120": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=130": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=140": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=150": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=160": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=170": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=180": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=190": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=200": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=210": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=220": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=230": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=240": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=250": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=260": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=270": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=280": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=290": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=300": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=310": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=320": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=330": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=340": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=350": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=360": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=370": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=380": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=390": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=400": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=410": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=420": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=430": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=440": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=450": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=460": "analitica/contrafactuales",
    "/analitica/contrafactuales?channel=resultados&rueda=2026-12-11&offset=470": "analitica/contrafactuales",
    "/trading?family_view=fuentes&family=ACCIONES": "trading/resumen",
    "/trading?family_view=fuentes&family=CEDEARS": "trading/resumen",
    "/trading?family_view=fuentes&family=BONOS": "trading/resumen",
    "/trading?family_view=fuentes&family=LETRAS": "trading/resumen",
    "/trading?family_view=fuentes&family=OBLIGACIONES": "trading/resumen",
    "/trading?family_view=fuentes&family=ETFS": "trading/resumen",
    "/trading?family_view=fuentes&family=OPCIONES": "trading/resumen",
    "/trading?family_view=fuentes&family=FUTUROS": "trading/resumen",
    "/trading?family_view=fuentes&family=CAUCIONES": "trading/resumen",
    "/trading?family_view=fuentes&family=FCI": "trading/resumen",
    "/universo/familias?family_view=shadow": "universo/familias",
    "/trading?family_view=fuentes": "trading/resumen",
    "/trading/equity-spot?offset=10": "trading/equity-spot",
    "/trading/tesoreria?offset=10": "trading/tesoreria",
    "/sistema/scheduler?offset=10": "sistema/scheduler",
    "/sistema/scheduler?offset=30": "sistema/scheduler"
}

def add_identity_routes(root, path, visits, chosen):
    # A real rendered catalog link supplies all five fields. Never construct
    # an identity from a ticker or guess the venue.
    expected = parse_qs(urlsplit(path).query).get("family", [None])[0]
    for link in root.locator("a[href^='/instrumentos/ficha?']").all():
        value = parse_qs(urlsplit(link.get_attribute("href") or "").query).get("identity", [None])[0]
        if not value or len(value)>400:
            continue
        try:
            key = json.loads(value)
        except ValueError:
            continue
        if (not isinstance(key,list) or len(key)!=5 or not all(isinstance(v,str) and v.strip()
                and v not in {"NO_VERIFICADO","UNKNOWN"} for v in key) or key[1]!=expected or expected in chosen):
            continue
        chosen.add(expected)
        for route in ("/instrumentos/ficha", "/instrumentos/contrato", "/instrumentos/evidencia", "/instrumentos/mercado"):
            visits.append((route+"?"+urlencode({"identity":value}), "/".join(release.CANONICAL_PATHS[route]), True))
        break


TEXT = """root => {
    const visible = node => node.getClientRects().length &&
        getComputedStyle(node).visibility === 'visible' &&
        !node.closest('dialog:not([open])');
    const collect = (selector, map) => [...root.querySelectorAll(selector)].filter(visible).map(map);
    return {
        text: root.innerText,
        review: collect('[data-evidence-kind="review-criterion"]', node => [
            node.dataset.criterion, node.dataset.status, node.dataset.reviewSource, node.innerText]),
        structured: collect("data[value]", node => [node.dataset.field || "",node.value,node.innerText]),
        progress: collect('[data-review-progress]', node => [
            node.dataset.reviewProgress, node.querySelector('[data-review-state]')?.dataset.reviewState, node.innerText]),
        clocks: collect('time', node => [node.innerText, node.dateTime]),
        blankTimes: collect('time', node => [node.innerText, node.dateTime, node.textContent, node.getAttribute("aria-label"), node.parentElement.innerText.slice(0,180), node.getAttribute("title")]).filter(v=>!v[0]),
        tables: collect('table', table => ({
            title: table.getAttribute('aria-label') || table.querySelector('caption')?.innerText || '',
            headings: [...table.querySelectorAll('thead th')].filter(visible).map(node => node.innerText),
            rows: [...table.querySelectorAll('tbody tr')].filter(visible).map(row =>
                [...row.cells].filter(visible).map(cell => cell.innerText)),
        })),
        fields: collect('dt,th[data-label]', node => [node.innerText, node.nextElementSibling?.innerText || '']),
        explained: collect('.unverified-reason,[data-status]', node => [
            node.closest('dd')?.previousElementSibling?.innerText || node.closest('td')?.dataset.label || '',
            node.getAttribute('data-status'), node.innerText,
        ]),
    };
}"""


def clock():
    return datetime.now(timezone.utc).isoformat()


def contents(page, root, deadline):
    item = {"surface": root.evaluate(TEXT), "dialogs": [], "disclosures": [], "failed": []}
    buttons = root.locator("button[data-detail-dialog]:visible")
    summaries = root.locator("details > summary:visible")
    item["detail_controls"] = buttons.count()
    item["disclosure_controls"] = summaries.count()
    for index, button in enumerate(buttons.all(), 1):
        if time.monotonic() >= deadline:
            break
        target = button.get_attribute("aria-controls")
        if not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target):
            item["failed"].append(["DETAIL_TARGET", index])
            continue
        dialog = root.locator("dialog[id=" + json.dumps(target) + "]")
        if dialog.count() != 1:
            item["failed"].append(["DETAIL_TARGET_COUNT", index])
            continue
        try:
            label = button.inner_text()
            button.click(timeout=1_800)
            if not dialog.evaluate("d => d.open && d.matches(':modal')"):
                item["failed"].append(["DETAIL_NOT_OPEN", index])
                continue
            item["dialogs"].append({"label": label, "ordinal":index,"target":target, "content": dialog.evaluate(TEXT)})
            close = dialog.get_by_role("button", name="Cerrar detalle", exact=True)
            if close.count() == 1:
                close.click(timeout=1_800)
            else:
                page.keyboard.press("Escape")
            if dialog.evaluate("d => d.open"):
                item["failed"].append(["DETAIL_NOT_CLOSED", index])
        except Error:
            item["failed"].append(["DETAIL_PLAYWRIGHT", index])
        finally:
            if dialog.evaluate("d => d.open"):
                page.keyboard.press("Escape")
    for index, summary in enumerate(summaries.all(), 1):
        if time.monotonic() >= deadline:
            break
        details = summary.locator("xpath=..")
        opened = details.evaluate("d => d.open")
        try:
            if not opened:
                summary.click(timeout=1_800)
            if not details.evaluate("d => d.open"):
                item["failed"].append(["DISCLOSURE_NOT_OPEN", index])
                continue
            item["disclosures"].append(details.evaluate(TEXT))
            if not opened:
                summary.click(timeout=1_800)
        except Error:
            item["failed"].append(["DISCLOSURE_PLAYWRIGHT", index])
    return item


def read_related(page, base, path, view):
    response = page.goto(base + path, wait_until="domcontentloaded", timeout=10_000)
    return bool(response and response.ok and page.locator("#terminal-content").get_attribute("data-view") == view)


def browse(base, captured, receipt):
    deadline = time.monotonic() + release.PROXY_SECONDS - 30
    with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
        context = browser.new_context(viewport={"width": 800, "height": 1100},
                                      service_workers="block", accept_downloads=False)
        context.route("**/*", lambda route: route.continue_() if route.request.method == "GET"
                      and route.request.url.startswith(base + "/") else route.abort())
        page = context.new_page()
        page.set_default_timeout(4_500)
        errors = []
        page.on("pageerror", lambda _: errors.append(1))
        page.goto(base + "/", wait_until="domcontentloaded", timeout=10_000)
        chosen = set()
        visits = [(path,view,True) for path,view in RELATED.items()]
        seen = set(x[0] for x in visits)
        results = "/analitica/contrafactuales"
        visited_offsets = {0}
        receipt["views_expected"] = len(visits)
        receipt["browser"] = browser.version
        for path, view, related in visits:
            observed = {"path": urlsplit(path).path if "identity=" in path else path, "menu_click_verified": False, "verified": False, "related": related}
            receipt["views"].append(observed)
            if time.monotonic() >= deadline:
                observed["error"] = "AUDIT_WINDOW_ELAPSED"
                continue
            try:
                if related:
                    observed["verified"] = read_related(page, base, path, view)
                else:
                    navigation = {}
                    release.audit_route(page, base, path, view, navigation)
                    observed["verified"] = navigation["verified"]
                    observed["menu_click_verified"] = navigation["menu_click_verified"]
                if not observed["verified"]:
                    continue
                root = page.locator("#terminal-content")
                if path.startswith("/instrumentos?family="):
                    add_identity_routes(root, path, visits, chosen)
                    receipt["views_expected"] = len(visits)
                header = page.locator("#terminal-header")
                item = {"path": path, "observed_at": clock(), "declared_view": root.get_attribute("data-view"),
                        "header": header.evaluate(TEXT), **contents(page, root, deadline)}
                captured.append(item)
                item["viewport"]="tablet"
                observed["desktop_overflow"]=root.evaluate("n => Math.max(0, document.documentElement.scrollWidth-window.innerWidth)")
                observed["text_characters"] = len(item["surface"]["text"])
                observed["detail_controls"] = item["detail_controls"]
                observed["details_read"] = len(item["dialogs"])
                observed["disclosure_controls"] = item["disclosure_controls"]
                observed["disclosures_read"] = len(item["disclosures"])
                observed["interaction_failures"] = item["failed"]
                observed["second_pages"] = []
            except (Error, ValueError):
                observed["error"] = "DASHBOARD_VIEW_READ_FAILED"
                page.keyboard.press("Escape")
        receipt["families_with_exact_link"] = sorted(chosen)
        receipt["families_without_exact_link_on_first_page"] = sorted(set(FAMILIES)-chosen)
        receipt["javascript_error_count"] = len(errors)


def valid_view(view):
    return ("error" not in view and not view.get("interaction_failures") and
            view["detail_controls"] == view["details_read"] and
            view["disclosure_controls"] == view["disclosures_read"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("private_capture", type=Path)
    parser.add_argument("public_receipt", type=Path)
    args = parser.parse_args()
    assert clock().startswith("2026-12-13")
    receipt = {"state": "BLOQUEADO", "read_only": True, "views": [], "started_at": clock()}
    captured = []
    try:
        runtime = release.decode_receipt(args.runtime.read_bytes())
        assert runtime["deployment_sha"] == "4b83119bd14aa0a279a39cfa0ffba89e7b7eb7ca" and runtime["source_tree"] == "64dbffd0ed339a240133bd07cae091640ba2848a"
        expected = release.coordinates(runtime)
        release.validate_runtime_receipt(runtime, expected, 0)
        receipt.update({key: expected[key] for key in ("source_sha", "source_tree", "image_id", "attempt")})
        receipt["deployment_sha"] = runtime["deployment_sha"]
        receipt["scope"]="TABLET_REMAINING"
        with release.dashboard_tunnel(expected, os.environ) as base:
            browse(base, captured, receipt)
        receipt["real_orders_sent"] = 0
        receipt["runtime_attested"] = True
        views = receipt["views"]
        if (views and (JOURNALS or receipt.get("families_with_exact_link")) and len(views) == receipt["views_expected"] and not receipt["javascript_error_count"] and
            all(view["verified"] and valid_view(view) and ("tablet" not in view or valid_view(view["tablet"])) and all(map(valid_view, view["second_pages"])) for view in views)):
            receipt["state"] = "OBSERVED"
    except (Error, OSError, ValueError, AssertionError):
        receipt["reason"] = "ATTESTED_DASHBOARD_READ_FAILED"
    finally:
        receipt["finished_at"] = clock()
        with gzip.open(args.private_capture, "wt", encoding="utf-8") as evidence:
            json.dump(captured, evidence, ensure_ascii=False)
        args.public_receipt.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if receipt["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
