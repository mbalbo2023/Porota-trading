"""One-off, read-only RC6 inspection. Only ship aggregate counts out of the browser."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

from playwright.sync_api import Error
from scripts import rc6_dashboard_playwright_postdeploy as visual
from scripts.porota_actions_host import connection, decode_receipt, require, ssh_run

SOURCE = "b7df8e11b6c0b0efa857bd795a2ab117c3de898a"
TREE = "dd63b270dbbcff8d9ccf79d19488d57e234b8ab1"
IMAGE = "sha256:aed7b125848edc735ce7c6d402d4d3a58bf4859e132470c257298319d7fbadae"
ATTEMPT = "46217900183-1"
DEPLOYMENT = "cdff686d512343e818143d2e4c75787faa5e1cdf"
REMOTE_INVENTORY = """import os, pathlib, re, runpy, sys
source, tree, attempt = sys.argv[1:]
assert re.fullmatch('[0-9a-f]{40}', source) and os.getuid() == os.geteuid() > 0
root = pathlib.Path.home() / '.local/state/porota-rc6/releases' / source / 'source'
script = root / 'scripts/porota_rootless_host.py'
assert all(not p.is_symlink() for p in (script, *script.parents))
sys.path.insert(0, str(root))
sys.argv = [str(script), 'inventory', '--source-sha', source, '--source-tree', tree, '--attempt', attempt]
runpy.run_path(str(script), run_name='__main__')
"""

FIELD_TALLY = r"""
        const scope = root.matches('dialog') ? 'detail' : 'page';
        const description = wrapperReason(el);
        const reason = /heartbeat|cadencia|reloj|hora|ejecuci[oó]n/.test(description) ? 'CLOCK_OR_EXECUTION'
            : /credencial|sesi[oó]n|oauth|autenticaci[oó]n/.test(description) ? 'SESSION'
            : /vencid|frescura|shadow|generaci[oó]n|corte/.test(description) ? 'STALE_OR_GENERATION'
            : /identidad|moneda|settlement|contrato/.test(description) ? 'IDENTITY_OR_CONTRACT'
            : /libro|cotizaci[oó]n|trade|costo|liquid|precio/.test(description) ? 'MARKET_DATA_OR_COST'
            : /fuente|origen|proveedor|procedencia|autoridad/.test(description) ? 'SOURCE_OR_AUTHORITY'
            : /ordenes reales|real_orders_sent|contador/.test(description) ? 'RUNTIME_ORDER_RECEIPT'
            : 'MISSING_RECORD_OR_GENERIC';
        const store = window.__rc6AuditFields ??= {};
        const id = [scope, field(el), reason].join('/');
        bump(store, id, count);
        function wrapperReason(element) {
            const wrapper = element.closest('.unverified-value');
            const explanation = wrapper?.querySelector('.unverified-reason') ||
                element.closest('dd,td,.strip-item,.metric-card,li,.notice,.source-line,p') || element;
            return normalize(explanation.textContent);
        }
"""


def observe_inventory(expected):
    try:
        with connection(os.environ) as (ssh, _, _target):
            result = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-c", REMOTE_INVENTORY,
                                   SOURCE, TREE, ATTEMPT], timeout=80)
        row = decode_receipt(result.stdout)
        require(result.returncode == 0 and row.get("read_only") is True and
                all(row.get(k) == expected[k] for k in ("source_sha", "source_tree", "image_id", "attempt")) and
                type(row.get("real_orders_sent")) is int and row["real_orders_sent"] == 0,
                "INSTALLED_INVENTORY_MISMATCH")
        return row
    except (OSError, ValueError) as error:
        code = str(error)
        return {"state": "BLOQUEADO", "reason": code if re.fullmatch(r"[A-Z0-9_]{1,80}", code)
                else "INSTALLED_INVENTORY_TRANSPORT_FAILED"}


def secondary_controls(page):
    """Open visible table-state dialogs and disclosures besides the canonical row dialogs."""
    buttons = page.locator(
        "#terminal-content button[data-detail-dialog]:visible:not(tr[data-row] button)").all()
    summaries = page.locator("#terminal-content details > summary:visible")
    counts = {"non_row_dialogs": len(buttons), "dialog_closed_by_button": 0,
              "disclosures": summaries.count(), "disclosures_opened": 0,
              "get_filters": page.locator("form.filters[method='get']").count(), "get_filters_verified": 0,
              "filter_resets_verified": 0}
    for button in buttons:
        target = button.get_attribute("aria-controls")
        if not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target):
            continue
        dialog = page.locator("dialog[id=" + json.dumps(target) + "]")
        try:
            button.click(timeout=1200)
            if dialog.count() == 1 and dialog.evaluate("d => d.open && d.matches(':modal')"):
                dialog.evaluate(visual.UNKNOWN_AUDIT)
                dialog.get_by_role("button", name="Cerrar detalle", exact=True).click(timeout=1200)
                counts["dialog_closed_by_button"] += int(not dialog.evaluate("d => d.open"))
        except Error:
            page.keyboard.press("Escape")
    for summary in summaries.all():
        try:
            summary.click(timeout=1200)
            opened = summary.evaluate("s => s.parentElement.open")
            if opened:
                summary.locator("xpath=..").evaluate(visual.UNKNOWN_AUDIT)
                summary.click(timeout=1200)
                counts["disclosures_opened"] += int(not summary.evaluate("s => s.parentElement.open"))
        except Error:
            continue
    return counts


def audit_browser(expected, result):
    anchor = "        tally.total += count;"
    require(visual.UNKNOWN_AUDIT.count(anchor) == 1, "AUDIT_FIELD_ADAPTER_MISMATCH")
    boundary = r"[^\p{L}\p{N}_]"
    require(visual.UNKNOWN_AUDIT.count(boundary) == 2, "AUDIT_LITERAL_ADAPTER_MISMATCH")
    visual.UNKNOWN_AUDIT = visual.UNKNOWN_AUDIT.replace(boundary, r"[^\p{L}\p{N}]").replace(anchor, anchor + FIELD_TALLY)
    original_route, original_details, original_milestones = visual.audit_route, visual.audit_row_details, visual.audit_milestones
    current = {}

    def audit_route(page, base, path, view, row):
        nonlocal current
        original_route(page, base, path, view, row)
        current = row

    def audit_details(page, deadline):
        counts = original_details(page, deadline)
        controls = secondary_controls(page)
        current["field_counts"] = page.evaluate("() => window.__rc6AuditFields || {}")
        current["secondary_controls"] = controls
        path = current["path"]
        for form in page.locator("form.filters[method='get']:visible").all():
            if form.get_attribute("action") != path:
                continue
            try:
                with page.expect_navigation(wait_until="domcontentloaded", timeout=3500) as loaded:
                    form.get_by_role("button", name="Aplicar filtros", exact=True).click(timeout=1500)
                if loaded.value and loaded.value.ok and page.locator("#terminal-content").get_attribute("data-view") == "/".join(visual.CANONICAL_PATHS[path]):
                    controls["get_filters_verified"] += 1
                    reset = page.locator("form.filters").get_by_role("link", name="Limpiar filtros", exact=True)
                    if reset.count() == 1 and reset.get_attribute("href") == path:
                        with page.expect_navigation(wait_until="domcontentloaded", timeout=3500) as cleared:
                            reset.click(timeout=1500)
                        controls["filter_resets_verified"] += int(cleared.value is not None and cleared.value.ok)
            except Error:
                continue
        return counts

    def audit_milestones(page, receipt):
        original_milestones(page, receipt)
        receipt["milestone_field_counts"] = page.evaluate("() => window.__rc6AuditFields || {}")

    visual.audit_route, visual.audit_row_details, visual.audit_milestones = audit_route, audit_details, audit_milestones
    with visual.dashboard_tunnel(expected, os.environ) as url:
        visual.navigate(url, result)
    counts = result["first_page_details"]
    require(all(counts[k] == counts["available"] for k in ("opened", "fields_match", "focus_restored")),
            "FIRST_PAGE_DETAILS_COVERAGE")
    result["state"] = "VALIDADO_RUNTIME"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    runtime = decode_receipt(args.reference.read_bytes())
    expected = visual.coordinates(runtime)
    visual.validate_runtime_receipt(runtime, expected, 0)
    require((expected["source_sha"], expected["source_tree"], expected["image_id"], expected["attempt"],
             runtime["deployment_sha"]) == (SOURCE, TREE, IMAGE, ATTEMPT, DEPLOYMENT), "RELEASE_RECEIPT_MISMATCH")
    receipt = {"schema": "porota.rc6.preopen-visual-20261130.v1", "source_sha": SOURCE, "source_tree": TREE,
               "image_id": IMAGE, "release_attempt": ATTEMPT, "read_only": True, "broker_requests": 0,
               "started_at": datetime.now(timezone.utc).isoformat()}
    inventory = observe_inventory(expected)
    receipt["inventory"] = inventory
    result = {"state": "BLOQUEADO", "routes": []}
    receipt["playwright"] = result
    try:
        audit_browser(expected, result)
    except (Error, OSError, ValueError) as error:
        code = str(error)
        result["reason"] = code if re.fullmatch(r"[A-Z0-9_]{1,80}", code) else "BROWSER_OR_TUNNEL_FAILED"
    receipt["observed_at"] = datetime.now(timezone.utc).isoformat()
    args.output.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    inventory_pass = inventory.get("real_orders_sent") == 0
    print(f"RC6_VISUAL={result['state']} RC6_INVENTORY={'OBSERVED' if inventory_pass else 'BLOQUEADO'}")
    return 0 if result["state"] == "VALIDADO_RUNTIME" and inventory_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
