"""Examine rendered dashboard text without exporting records, DOM, or credentials."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

from playwright.sync_api import Error, sync_playwright

from scripts import rc6_dashboard_playwright_postdeploy as visual
from rc6_trader_dashboard import view_common
from rc6_trader_dashboard.components import Field
from rc6_trader_dashboard.views_trading import FAMILY_DETAILS


LABELS = sorted({field.label for value in vars(view_common).values() if isinstance(value, tuple)
                 for field in value if isinstance(field, Field)}
                | {field.label for group in FAMILY_DETAILS.values() for field in group})


VISIBLE_FACTS = r"""(root, labels) => {
    const visible = node => !node.closest('dialog:not([open]), details:not([open]), [hidden], [aria-hidden=true]')
        && node.getClientRects().length && getComputedStyle(node).visibility === 'visible';
    const clean = text => (text || '').replace(/\s+/g, ' ').trim();
    const text = clean(root.innerText);
    const facts = [...root.querySelectorAll('dd, td[data-label]:not([data-label="Detalle"]), .metric-value')]
        .filter(visible);
    const kinds = {};
    const byField = {};
    const count = key => kinds[key] = (kinds[key] || 0) + 1;
    for (const fact of facts) {
        const value = clean(fact.innerText);
        const field = clean(fact.dataset.label || fact.previousElementSibling?.innerText);
        if (!value || /^(undefined|null|NaN)$/i.test(value)) count('EMPTY_OR_INVALID_VALUE');
        if (/^(El productor de esta fila|Falta el valor numérico|Falta el reloj de)\b/i.test(value)) {
            count('GENERIC_FIELD_GAP');
            if (labels.includes(field)) byField[field] = (byField[field] || 0) + 1;
        }
        if (/recibo no identifica la moneda/i.test(value)) count('AMOUNT_CURRENCY_UNVERIFIED');
        if (/^(últim[oa]|evaluado|corte del ledger)\b/i.test(field)) {
            const stamp = fact.querySelector('time[datetime]')?.getAttribute('datetime');
            if (stamp && Date.parse(stamp) > Date.now() + 15000) count('FUTURE_OBSERVATION');
        }
    }
    if (/\b(Internal Server Error|Traceback \(most recent call last\)|Error al cargar)\b/i.test(text))
        count('VISIBLE_LOAD_ERROR');
    const risk = /· Riesgo diario$/.test(clean(root.querySelector('.dialog-heading h3')?.innerText));
    if (risk) {
        const fields = [...root.querySelectorAll('.dialog-body > dl > div > dt')].map(node => clean(node.innerText));
        if (fields.includes('Heartbeat')) count('RISK_EVALUATION_AS_HEARTBEAT');
        if (fields.some(field => /^(Órdenes reales|Posiciones supervisadas|Excepción de coverage|Último intento)$/.test(field)))
            count('RISK_WITH_UNRELATED_WORKER_FIELDS');
        if (!fields.includes('Diario por moneda')) count('RISK_EVALUATIONS_NOT_SHOWN');
    }
    return {characters: text.length, facts: facts.length, risk, findings: kinds, byField};
}"""


def add_text(receipt, panel):
    read = panel.evaluate(VISIBLE_FACTS, LABELS)
    receipt["characters"] += read["characters"]
    receipt["facts"] += read["facts"]
    receipt["risk_details"] += int(read["risk"])
    for code, count in read["findings"].items():
        receipt["findings"][code] = receipt["findings"].get(code, 0) + count
    for label, count in read["byField"].items():
        receipt["fields"][label] = receipt["fields"].get(label, 0) + count


def summarize(page, path, deadline):
    receipt = {"path": path, "characters": 0, "facts": 0, "risk_details": 0, "findings": {}, "fields": {},
               "details": 0, "opened": 0, "disclosures": 0, "expanded": 0}
    root = page.locator("#terminal-content")
    add_text(receipt, page.locator("body"))
    buttons = root.locator("button[data-detail-dialog]:visible")
    receipt["details"] = buttons.count()
    for button in buttons.all():
        if time.monotonic() >= deadline:
            break
        target = button.get_attribute("aria-controls")
        if not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target):
            continue
        dialog = page.locator("dialog[id=" + json.dumps(target) + "]")
        try:
            button.click(timeout=1200)
            if dialog.count() != 1 or not dialog.evaluate("d => d.open && d.matches(':modal')"):
                continue
            add_text(receipt, dialog)
            receipt["opened"] += 1
            dialog.get_by_role("button", name="Cerrar detalle", exact=True).click(timeout=1200)
        except Error:
            page.keyboard.press("Escape")
    summaries = root.locator("details > summary:visible")
    receipt["disclosures"] = summaries.count()
    for control in summaries.all():
        if time.monotonic() >= deadline:
            break
        disclosure = control.locator("xpath=..")
        try:
            if disclosure.get_attribute("open") is None:
                control.click(timeout=1200)
                add_text(receipt, disclosure)
                control.click(timeout=1200)
            receipt["expanded"] += 1
        except Error:
            continue
    return receipt


def scan(base_url, receipt, channel):
    deadline = time.monotonic() + visual.PROXY_SECONDS - 35
    with sync_playwright() as playwright, playwright.chromium.launch(channel=channel) as browser:
        context = browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
        context.route("**/*", lambda route: route.continue_() if route.request.method == "GET"
                      and route.request.url.startswith(base_url + "/") else route.abort())
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda _: errors.append(True))
        page.goto(base_url + "/", wait_until="domcontentloaded", timeout=8000)
        for path, view in visual.CANONICAL_PATHS.items():
            row = {"path": path, "verified": False}
            if time.monotonic() < deadline:
                try:
                    visual.audit_route(page, base_url, path, view, row)
                    if row["verified"]:
                        row.update(summarize(page, path, deadline))
                except (Error, ValueError):
                    row.update(verified=False, reason="VIEW_OR_TEXT_UNVERIFIED")
            receipt["routes"].append(row)
        receipt["javascript_errors"] = len(errors)
        receipt["route_target"] = len(visual.CANONICAL_PATHS)
        receipt["opened"] = sum(row.get("opened", 0) for row in receipt["routes"])
        receipt["details"] = sum(row.get("details", 0) for row in receipt["routes"])
        receipt["disclosures"] = sum(row.get("disclosures", 0) for row in receipt["routes"])
        receipt["expanded"] = sum(row.get("expanded", 0) for row in receipt["routes"])
        receipt["semantic_checks"] = {}
        def fci():
            page.goto(base_url + "/trading/tesoreria", wait_until="domcontentloaded", timeout=8000)
            visual.audit_fci_paper(page, base_url, {}, installed=True)

        def milestones():
            page.goto(base_url + "/sistema/validacion", wait_until="domcontentloaded", timeout=8000)
            visual.audit_milestones(page, {}, expected=visual.source_evidence(page, base_url, "validation"))

        def family_execution():
            page.goto(base_url + "/trading", wait_until="domcontentloaded", timeout=8000)
            coordinates = {key: receipt[key] for key in ("source_sha", "source_tree")}
            visual.audit_family_execution(page, base_url, coordinates, installed=True)

        for name, check in (
            ("history", lambda: visual.audit_analytics_history(page, base_url, {})),
            ("cash", lambda: visual.audit_cash_receipts(page, base_url, {})),
            ("fci", fci), ("milestones", milestones), ("family_execution", family_execution),
        ):
            try:
                check()
                receipt["semantic_checks"][name] = "VERIFIED"
            except (Error, ValueError, AssertionError) as error:
                code = str(error)
                receipt["semantic_checks"][name] = (code if re.fullmatch(r"DASHBOARD_[A-Z0-9_]{1,75}", code)
                                                     else "SOURCE_ASSERTION_UNVERIFIED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    receipt = {"state": "NO_VERIFICADO", "read_only": True, "routes": [],
               "started_at": datetime.now(timezone.utc).isoformat()}
    try:
        runtime = visual.decode_receipt(args.runtime.read_bytes())
        expected = visual.coordinates(runtime)
        visual.validate_runtime_receipt(runtime, expected, 0)
        receipt.update(expected, deployment_sha=runtime["deployment_sha"],
                       real_orders_sent=runtime["real_orders_sent"])
        with visual.dashboard_tunnel(expected, os.environ) as base_url:
            scan(base_url, receipt, "chrome")
        navigated = sum(row.get("menu_click_verified", False) for row in receipt["routes"])
        if (navigated == receipt["route_target"] and receipt["opened"] == receipt["details"]
                and receipt["expanded"] == receipt["disclosures"] and receipt["javascript_errors"] == 0):
            receipt["state"] = "VERIFIED_VISUAL_COVERAGE"
    except (Error, OSError, ValueError) as error:
        code = str(error)
        receipt["reason"] = code if re.fullmatch(r"[A-Z0-9_]{1,80}", code) else "BROWSER_AUDIT_UNAVAILABLE"
    finally:
        receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
        args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    return 0 if receipt["state"] == "VERIFIED_VISUAL_COVERAGE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
