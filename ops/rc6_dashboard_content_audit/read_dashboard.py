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
    **release.SECONDARY_ROUTES,
    "/trading?inversion=cartera&family=FCI&horizonte=1": "trading/resumen",
    "/trading?inversion=cartera&family=ACCIONES&q=BBAR&horizonte=3":"trading/resumen",
    "/trading?inversion=cartera&family=CEDEARS&q=AAPL&horizonte=12":"trading/resumen",
    "/analitica/contrafactuales?channel=receipts":"analitica/contrafactuales",
    "/analitica/contrafactuales?channel=receipt-history":"analitica/contrafactuales",
    "/analitica/contrafactuales?channel=rendimiento":"analitica/contrafactuales",
    "/analitica/contrafactuales?channel=profiles":"analitica/contrafactuales",
    "/analitica/cierre-diario?rueda=2026-12-11":"analitica/cierre-diario",
    "/universo/familias?family_view=motores": "universo/familias",
    "/trading?family_view=shadow":"trading/resumen",
    **{"/analitica/contrafactuales?channel=resultados&"+key:"analitica/contrafactuales"
       for key in ("q=BBAR","engine=SCALPING","rueda=2026-12-11&currency=ARS&engine=SPOT")},
    **{"/riesgo?caja=cobros&currency=" + c: "riesgo/resumen" for c in ("ARS","USD","USD_MEP","USD_CCL")},
    **{"/instrumentos?family="+key: "instrumentos/buscador" for key in sorted(FAMILIES)},
}
if JOURNALS:
    RELATED = {
        **{execution_url("/trading",key):"trading/resumen" for key in MODEL_FAMILIES},
        **{"/trading?family_view=fuentes&family="+key:"trading/resumen" for key in SOURCE_FAMILIES},
        **{"/analitica/salidas?offset="+str(k):"analitica/salidas" for k in range(10,163,10)},
        "/trading?family_view=motores&family=FCI&state=HOLD":"trading/resumen",
        "/trading?family_view=motores&family=FCI&state=CLOSED":"trading/resumen",
        "/trading?family_view=motores&family=FCI&state=OPEN":"trading/resumen",
        "/trading?family_view=motores&family=FCI&state=EVALUATED":"trading/resumen",
        "/universo/familias?family_view=shadow":"universo/familias",
        "/trading?family_view=fuentes":"trading/resumen",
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
    const legacyVisible = node => node.getClientRects().length &&
        getComputedStyle(node).visibility === 'visible' &&
        !node.closest('dialog:not([open])');
    // Chromium may retain layout boxes inside collapsed disclosure content.
    // A clock is visible there only after opening the disclosure (except its
    // own summary). Traverse every ancestor, including nested disclosures.
    const coveredByClosedDisclosure = node => {
        for (let cur=node.parentElement; cur; cur=cur.parentElement) {
            if (cur.tagName === 'DETAILS' && !cur.open) {
                const summary = [...cur.children].find(c => c.tagName === 'SUMMARY');
                if (!summary || !summary.contains(node)) return true;
            }
        }
        return false;
    };
    const visible = node => legacyVisible(node) && !coveredByClosedDisclosure(node);
    const collect = (selector, map) => [...root.querySelectorAll(selector)].filter(visible).map(map);
    const omitted = [...root.querySelectorAll('time')].filter(node =>
        legacyVisible(node) && coveredByClosedDisclosure(node));
    return {
        text: root.innerText,
        review: collect('[data-evidence-kind="review-criterion"]', node => [
            node.dataset.criterion, node.dataset.status, node.dataset.reviewSource, node.innerText]),
        structured: collect("data[value]", node => [node.dataset.field || "",node.value,node.innerText]),
        progress: collect('[data-review-progress]', node => [
            node.dataset.reviewProgress, node.querySelector('[data-review-state]')?.dataset.reviewState, node.innerText]),
        clocks: collect('time', node => [node.innerText, node.dateTime]),
        closed_disclosure_clocks_excluded: omitted.length,
        closed_disclosure_clocks_blank: omitted.filter(node=>!node.innerText.trim()).length,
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


def nested_details(root, deadline):
    opened=[]
    for node in root.locator("details > summary").all():
        if time.monotonic() >= deadline:
            raise ValueError("DISCLOSURE_WINDOW")
        if not node.is_visible() or not node.evaluate("""n=>{
            if(n.closest('dialog:not([open]),[hidden]')) return false;
            for(let p=n.parentElement;p;p=p.parentElement){
                if(p.tagName==='DETAILS'&&!p.open){
                    const summary=[...p.children].find(c=>c.tagName==='SUMMARY');
                    if(!summary||!summary.contains(n))return false;
                }
            }
            return true;
        }"""):
            continue
        parent=node.locator("xpath=..")
        if not parent.evaluate("d => d.open"):
            node.click(timeout=1_800)
            if not parent.evaluate("d => d.open"):
                raise ValueError("UNCLOSED_DISCLOSURE")
            opened.append(node)
    return opened


def contents(page, root, deadline, table_reader=None):
    item = {"surface": root.evaluate(TEXT), "dialogs": [], "disclosures": [], "failed": []}
    public_opened=[]
    if table_reader is not None:
        # Preserve the original visual surface and then activate EVERY public
        # disclosure, including nested summaries (but not content of unopened
        # dialogs). Read newly visible tables and detail buttons there too.
        initial=table_reader(root)
        public_opened=nested_details(root,deadline)
        item["table_contract"]=table_reader(root)
        item["disclosure_table_census"]={"initially_visible_tables":len(initial),
            "tables_after_opening_public_disclosures":len(item["table_contract"]),
            "public_disclosures_opened":len(public_opened),
            **root.evaluate("""n=>{
                const publicNode=e=>!e.closest('dialog,[hidden]');
                const closed=e=>{for(let p=e.parentElement;p;p=p.parentElement){
                   if(p.tagName==='DETAILS'&&!p.open){
                       const summary=[...p.children].find(c=>c.tagName==='SUMMARY');
                       if(!summary||!summary.contains(e))return true;
                   }
                }return false;};
                const count=selector=>[...n.querySelectorAll(selector)].filter(e=>publicNode(e)&&closed(e)).length;
                return {public_tables_still_collapsed:count('table'),
                        public_detail_buttons_still_collapsed:count('button[data-detail-dialog]'),
                        public_summaries_still_collapsed:count('details > summary')};
            }""")}
        if any(item["disclosure_table_census"][k] for k in ("public_tables_still_collapsed",
                 "public_detail_buttons_still_collapsed","public_summaries_still_collapsed")):
            item["failed"].append(["DISCLOSURE_CONTENT_STILL_COLLAPSED",0])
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
            expanded=nested_details(dialog,deadline) if dialog.locator('details').count() else []
            title=dialog.locator(".dialog-heading > h3")
            if title.count()!=1 or not title.is_visible():
                item["failed"].append(["DETAIL_VISIBLE_TITLE_MISSING",index])
                title_text=""
            else:
                title_text=title.inner_text()
            if table_reader is not None and dialog.locator("table").count():
                # Dialog-internal static tables become auditable after opening.
                # A further detail trigger is explicitly unproven rather than
                # silently accepted (product currently contains none).
                inner_tables=table_reader(dialog)
                item["table_contract"].extend(inner_tables)
                if any(row["buttons"] for t in inner_tables for row in t["rows"]):
                    item["failed"].append(["ADDITIONAL_DIALOG_TABLE_DETAIL_REQUIRES_AUDIT",index])
            item["dialogs"].append({"label": label, "title":title_text,"ordinal":index,"target":target, "content": dialog.evaluate(TEXT),
                                    "nested":len(expanded)})
            for control in reversed(expanded):
                control.click(timeout=1_800)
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
            inner=nested_details(details,deadline) if details.locator("details").count() else []
            item["disclosures"].append(details.evaluate(TEXT))
            for control in reversed(inner):
                control.click(timeout=1_800)
            if not opened:
                summary.click(timeout=1_800)
        except Error:
            item["failed"].append(["DISCLOSURE_PLAYWRIGHT", index])
    for control in reversed(public_opened):
        try:
            control.click(timeout=1_800)
            if control.locator("xpath=..").evaluate("d => d.open"):
                item["failed"].append(["DISCLOSURE_NOT_RESTORED",0])
        except Error:
            item["failed"].append(["DISCLOSURE_RESTORE_PLAYWRIGHT",0])
    return item


def read_related(page, base, path, view):
    response = page.goto(base + path, wait_until="domcontentloaded", timeout=10_000)
    return bool(response and response.ok and page.locator("#terminal-content").get_attribute("data-view") == view)


def browse(base, captured, receipt):
    deadline = time.monotonic() + release.PROXY_SECONDS - 30
    with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
        context = browser.new_context(viewport={"width": 1440, "height": 900},
                                      service_workers="block", accept_downloads=False)
        context.route("**/*", lambda route: route.continue_() if route.request.method == "GET"
                      and route.request.url.startswith(base + "/") else route.abort())
        page = context.new_page()
        page.set_default_timeout(4_500)
        page.emulate_media(reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda _: errors.append(1))
        def response_status(response):
            rt=urlsplit(response.url)
            if rt.path in ("/analitica/salidas","/analitica/historico","/analitica/anual") and response.request.resource_type=="document":
                offset=parse_qs(rt.query).get("offset",[""])[0]
                receipt.setdefault("analytics",[]).append([rt.path,offset if offset.isdigit() else "",response.status,response.headers.get("content-length","")])
        page.on("response",response_status)
        page.goto(base + "/", wait_until="domcontentloaded", timeout=10_000)
        chosen = set()
        visits = [] if JOURNALS else [(path, view, False) for path, view in release.CANONICAL_PATHS.items()]
        visits.extend((path, view, True) for path, view in RELATED.items() if path not in release.CANONICAL_PATHS)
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
                if path == "/analitica/anual":
                    for href in root.locator("a[href^='/analitica/anual?identity=']").evaluate_all(
                            "links => links.map(link => link.getAttribute('href')).slice(0,10)"):
                        target = urlsplit(href)
                        if (not target.netloc and not target.scheme and target.path == path and href not in seen
                                and len(href) <= 2500 and len(visits)<860):
                            seen.add(href)
                            visits.append((href, "analitica/anual", True))
                            receipt["views_expected"]=len(visits)
                header = page.locator("#terminal-header")
                item = {"path": path, "observed_at": clock(), "declared_view": root.get_attribute("data-view"),
                        "header": header.evaluate(TEXT), **contents(page, root, deadline)}
                captured.append(item)
                item["viewport"]="desktop"
                observed["desktop_overflow"]=root.evaluate("n => Math.max(0, document.documentElement.scrollWidth-window.innerWidth)")
                if observed["verified"]:
                    page.set_viewport_size({"width":800,"height":1100})
                    try:
                        tablet = {"path":path,"observed_at":clock(),"declared_view":item["declared_view"],"viewport":"tablet",
                                  "header":header.evaluate(TEXT),**contents(page,root,deadline)}
                        captured.append(tablet)
                        observed["tablet"]={"detail_controls":tablet["detail_controls"],"details_read":len(tablet["dialogs"]),
                             "disclosure_controls":tablet["disclosure_controls"],"disclosures_read":len(tablet["disclosures"]),
                             "interaction_failures":tablet["failed"],
                             "overflow":root.evaluate("n => Math.max(0,document.documentElement.scrollWidth-window.innerWidth)")}
                    finally:
                        page.set_viewport_size({"width":1440,"height":900})
                observed["text_characters"] = len(item["surface"]["text"])
                observed["detail_controls"] = item["detail_controls"]
                observed["details_read"] = len(item["dialogs"])
                observed["disclosure_controls"] = item["disclosure_controls"]
                observed["disclosures_read"] = len(item["disclosures"])
                observed["interaction_failures"] = item["failed"]
                more = root.get_by_role("link", name="Mostrar 10 más", exact=True)
                observed["additional_pages_listed"] = more.count()
                following = urlsplit(base + path).path
                targets = []
                for link in more.all():
                    target = urlsplit(urljoin(page.url, link.get_attribute("href") or ""))
                    if target.netloc == urlsplit(base).netloc and target.path == following and target.query:
                        target_path = target.path + "?" + target.query
                        if target_path not in targets:
                            targets.append(target_path)
                observed["second_pages"] = []
                if JOURNALS:
                    for linked in targets:
                        params = parse_qs(urlsplit(linked).query)
                        if (params.get("family_view") == ["motores"] and params.get("family",[""])[0] in MODEL_FAMILIES
                                and "state" not in params and "q" not in params and "offset" in params
                                and int(params["offset"][0]) in range(10,8100,10)
                                and linked not in seen and len(visits)<860):
                            seen.add(linked)
                            visits.append((linked,"trading/resumen",True))
                            receipt["views_expected"] = len(visits)
                    targets=[]
                # Follow each rendered cursor in the published comparison, once.
                if following == results and (path == results or "offset=" in path):
                    for linked in targets:
                        params = parse_qs(urlsplit(linked).query)
                        if params.get("channel") != ["resultados"] or params.get("rueda") != ["2026-12-11"]:
                            continue
                        pos = int(params["offset"][0])
                        if pos not in visited_offsets:
                            visited_offsets.add(pos)
                            visits.append((linked, "analitica/contrafactuales", True))
                            receipt["views_expected"] = len(visits)
                    targets = []
                if following not in ("/trading/tesoreria","/sistema/scheduler","/trading/equity-spot"):
                    targets=[]
                for target in targets:
                    if time.monotonic() >= deadline:
                        break
                    declared = item["declared_view"]
                    if target in seen:
                        continue
                    seen.add(target)
                    if read_related(page, base, target, declared):
                        extra = contents(page, root, deadline)
                        item.setdefault("second_pages", []).append({"content": extra, "target": target, "observed_at":clock()})
                        observed["second_pages"].append({
                            "detail_controls": extra["detail_controls"],
                            "details_read": len(extra["dialogs"]),
                            "disclosure_controls": extra["disclosure_controls"],
                            "disclosures_read": len(extra["disclosures"]),
                            "interaction_failures": extra["failed"],
                        })
                    else:
                        observed["second_pages"].append({"error": "PAGINATION_RESPONSE"})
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
        assert runtime["deployment_sha"] == "a1f2221850e202a5607066b9986147efa3c10f18" and runtime["source_tree"] == "f1f9267b4aeac9e4dbaae61c5696dabb69e1bc4d"
        expected = release.coordinates(runtime)
        release.validate_runtime_receipt(runtime, expected, 0)
        receipt.update({key: expected[key] for key in ("source_sha", "source_tree", "image_id", "attempt")})
        receipt["deployment_sha"] = runtime["deployment_sha"]
        receipt["scope"]="JOURNALS" if JOURNALS else "ALL_MENUS"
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
