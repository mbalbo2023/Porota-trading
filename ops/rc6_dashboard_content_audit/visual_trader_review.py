#!/usr/bin/env python3
"""Independent candidate-only visual review, not the installed dashboard.

Run against a detached exact candidate checkout. The data are the existing
synthetic browser fixture plus two synthetic source receipts; no production
database, credentials, provider request, broker client or host tunnel is used.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

VIEWPORTS = {"desktop": {"width": 1440, "height": 900}, "tablet": {"width": 800, "height": 1100}}
MAX_ROWS, MAX_TEXT = 10, 100000
MAX_SECONDS = 960
SENTINEL = "sensitive-value"  # the pre-existing fixture's deliberately fake credential
FAMILIES = ("ACCIONES", "CEDEARS", "BONOS", "LETRAS", "OBLIGACIONES", "ETFS", "OPCIONES",
            "FUTUROS", "CAUCIONES", "FCI")


def bounded_text(value):
    text = str(value or "")
    fail_if(len(text) > MAX_TEXT, "VISUAL_TEXT_LIMIT_REVIEW_INCOMPLETE")
    return {"text": text, "characters": len(text), "truncated": False,
            "sha256": hashlib.sha256(text.encode()).hexdigest()}


def fail_if(condition, code):
    if condition:
        raise AssertionError(code)


def safe_slug(value):
    return re.sub(r"[^A-Za-z0-9-]+", "-", value).strip("-")[:90] or "inicio"


def screenshot(page, destination, files, label):
    file = destination / (safe_slug(label) + ".png")
    page.screenshot(path=str(file), animations="disabled", timeout=8_000)
    content = file.read_bytes()
    fail_if(not content.startswith(b"\x89PNG\r\n\x1a\n"), "VISUAL_SCREENSHOT_NOT_PNG")
    files.append({"name": file.relative_to(destination.parent).as_posix(), "bytes": len(content),
                  "sha256": hashlib.sha256(content).hexdigest()})
    return files[-1]["name"]


# Browser answers use direct cell/clock/status evidence, not CSS class colors.
ROW_FACTS = r"""row => {
    const normalize = s => (s || '').replace(/\s+/g, ' ').trim();
    const table = row.closest('table');
    const heads = [...table.querySelectorAll(':scope > thead > tr:last-child > th')].map(h => normalize(h.textContent));
    return [...row.querySelectorAll(':scope > td,:scope > th')].map((c,i) => ({
        label: c.dataset.label || heads[i] || '',
        text: normalize(c.innerText),
        // Keep hidden secondary cells for responsive parity (do not claim visible).
        source_text: normalize(c.textContent),
        visible: c.getClientRects().length > 0 && getComputedStyle(c).visibility === 'visible',
        clocks: [...c.querySelectorAll('time')].map(x => x.dateTime || ''),
        states: [...c.querySelectorAll('[data-status]')].map(x => x.dataset.status),
    })).filter(c => c.label !== 'Detalle');
}"""

MODAL_FACTS = r"""dialog => {
    const normalize = s => (s || '').replace(/\s+/g, ' ').trim();
    const title = document.getElementById(dialog.getAttribute('aria-labelledby'));
    const rect = el => el?.getBoundingClientRect();
    const fit = el => { const b=rect(el); return !!b && b.width > 0 && b.height > 0
       && b.left >= -1 && b.top >= -1 && b.right <= innerWidth + 1 && b.bottom <= innerHeight + 1; };
    return {title: normalize(title?.textContent), modal: dialog.matches(':modal'),
        focused: dialog.contains(document.activeElement), in_viewport: fit(dialog),
        close_in_viewport: fit(dialog.querySelector('.dialog-heading button')),
        facts: [...dialog.querySelectorAll('.dialog-body > dl.facts > div')].map(d => ({
            label: normalize(d.querySelector(':scope > dt')?.textContent),
            text: normalize(d.querySelector(':scope > dd')?.textContent),
            clocks: [...d.querySelectorAll('time')].map(x => x.dateTime || ''),
            states: [...d.querySelectorAll('[data-status]')].map(x => x.dataset.status)
        }))};
}"""


def table_name(table, ordinal):
    return table.evaluate("""(table, i) => table.querySelector(':scope > caption')?.textContent.trim()
        || table.closest('section')?.querySelector('h2,h3')?.textContent.trim()
        || table.id || 'Tabla ' + i""", ordinal)


def audit_tables(page, visual, folder, images, tag, deadline):
    """Audit first min(10, data rows) per visible table, including plain tables."""
    result = []
    tables = page.locator("#terminal-content table:visible")
    for t, table in enumerate(tables.all(), 1):
        fail_if(time.monotonic() >= deadline, "VISUAL_TABLE_DEADLINE")
        title = table_name(table, t)
        table_record = {"title": title, "ordinal": t, "rows_available_on_page": 0,
                        "rows_required": 0, "rows": [], "details_available": 0,
                        "details_opened": 0, "empty_state_text": None}
        result.append(table_record)
        rows = table.locator(":scope > tbody > tr")
        real_rows = []
        for row in rows.all():
            real = row.evaluate("""r => {
                const cells = r.querySelectorAll(':scope > td,:scope > th');
                return r.dataset.row === 'true' || (cells.length > 1 &&
                    !r.querySelector(':scope > td.empty'));
            }""")
            if real:
                real_rows.append(row)
        table_record["rows_available_on_page"] = len(real_rows)
        table_record["rows_required"] = min(MAX_ROWS, len(real_rows))
        if not real_rows:
            empty = table.locator(":scope > tbody")
            if empty.count():
                table_record["empty_state_text"] = bounded_text(empty.inner_text())
            # Distinguish explicit empty/unavailable from missing rows.
            fail_if(not table_record["empty_state_text"] or not table_record["empty_state_text"]["text"].strip(),
                    "VISUAL_EMPTY_TABLE_WITHOUT_EXPLANATION")
        for ordinal, row in enumerate(real_rows[:MAX_ROWS], 1):
            fail_if(time.monotonic() >= deadline, "VISUAL_ROW_DEADLINE")
            facts = row.evaluate(ROW_FACTS)
            fail_if(not facts or not any(f["source_text"] for f in facts), "VISUAL_ROW_FACTS_MISSING")
            fail_if(any(SENTINEL in f["source_text"] for f in facts), "VISUAL_FAKE_CREDENTIAL_EXPOSED")
            for fact in facts:
                bounded_text(fact["source_text"])
            raw = {"row": ordinal, "facts": facts, "detail": "NO_MODAL_PUBLISHED"}
            table_record["rows"].append(raw)
            buttons = row.locator("button[data-detail-dialog]")
            table_record["details_available"] += buttons.count()
            for j, button in enumerate(buttons.all(), 1):
                target = button.get_attribute("aria-controls")
                fail_if(not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target),
                        "VISUAL_DETAIL_TARGET_INVALID")
                dialog = page.locator("dialog[id=" + json.dumps(target) + "]")
                fail_if(dialog.count() != 1, "VISUAL_DETAIL_TARGET_AMBIGUOUS")
                # Real click, not direct JS showModal().
                button.click(timeout=4_000, no_wait_after=True)
                try:
                    proof = dialog.evaluate(MODAL_FACTS)
                    expected = " ".join(button.inner_text().split())
                    fail_if(not all(proof[k] for k in ("modal", "focused", "in_viewport", "close_in_viewport"))
                            or proof["title"] != expected, "VISUAL_DIALOG_LAYOUT_FOCUS_OR_LABEL")
                    fail_if(not proof["facts"], "VISUAL_DIALOG_FACTS_EMPTY")
                    fail_if(any(not any(d["label"] == f["label"] and d["text"] == f["source_text"]
                                        for d in proof["facts"]) for f in facts if f["label"]),
                            "VISUAL_DIALOG_LIST_FIELDS_MISMATCH")
                    for fact in proof["facts"]:
                        bounded_text(fact["text"])
                    detail_text = bounded_text(dialog.inner_text())
                    fail_if(SENTINEL in detail_text["text"], "VISUAL_FAKE_CREDENTIAL_EXPOSED")
                    unknown = dialog.evaluate(visual.UNKNOWN_AUDIT)
                    fail_if(unknown["total"] != 0, "VISUAL_DIALOG_GENERIC_UNVERIFIED")
                    raw.setdefault("details", []).append({"facts": proof["facts"], "title": proof["title"],
                        "text": detail_text, "layout": True, "focus": True,
                        "nested_disclosures_not_clicked": dialog.locator("details > summary").count()})
                    raw["detail"] = "CLICK_CHECKED"
                    table_record["details_opened"] += 1
                    # All ten detailed rows get a text/fact receipt; preserve
                    # the first modal image per table/view/viewport for review.
                    if ordinal == 1 and j == 1:
                        raw["modal_image"] = screenshot(page, folder, images, f"{tag}-tabla{t}-detalle1")
                    # Verify the final fact can actually be reached on a scrollable tablet drawer.
                    last = dialog.locator(".dialog-body > dl.facts > div").last
                    last.scroll_into_view_if_needed(timeout=4_000)
                    tail = last.evaluate("""el => {
                        const r = el.getBoundingClientRect(), d = el.closest('dialog').getBoundingClientRect();
                        return r.width > 0 && r.bottom > Math.max(0,d.top) && r.top < Math.min(innerHeight,d.bottom);
                    }""")
                    fail_if(not tail, "VISUAL_DIALOG_TAIL_UNREACHABLE")
                    raw["details"][-1]["last_fact_scroll_reached"] = True
                finally:
                    page.keyboard.press("Escape")
                    fail_if(dialog.evaluate("d => d.open") or not button.evaluate("b => document.activeElement === b"),
                            "VISUAL_DIALOG_CLOSE_OR_FOCUS")
        fail_if(len(table_record["rows"]) != table_record["rows_required"]
                or table_record["details_opened"] != table_record["details_available"],
                "VISUAL_PER_TABLE_COVERAGE_INCOMPLETE")
    return result


def audit_screen(page, visual, folder, images, tag, deadline):
    content = page.locator("#terminal-content")
    fail_if(not content.is_visible(), "VISUAL_CONTENT_MISSING")
    page.evaluate("window.scrollTo(0,0)")
    dimensions = page.evaluate("({width:innerWidth,body:document.body.scrollWidth,html:document.documentElement.scrollWidth})")
    fail_if(max(dimensions["body"], dimensions["html"]) > dimensions["width"] + 1, "VISUAL_DOCUMENT_OVERFLOW")
    text = bounded_text(content.inner_text())
    fail_if(SENTINEL in text["text"], "VISUAL_FAKE_CREDENTIAL_EXPOSED")
    unknown = content.evaluate(visual.UNKNOWN_AUDIT)
    fail_if(unknown["total"] != 0, "VISUAL_GENERIC_UNVERIFIED")
    proof = {"content": text, "dimensions": dimensions, "generic_unknown_labels": unknown,
             "headings": content.locator("h1:visible,h2:visible,h3:visible").all_inner_texts(),
             "image": screenshot(page, folder, images, tag)}
    proof["tables"] = audit_tables(page, visual, folder, images, tag, deadline)
    return proof


def capture_outside_details(page, visual, folder, images, tag, deadline):
    """Read visible non-row drawers and disclosures using pointer interaction."""
    result = {"non_row_dialogs": [], "disclosures": []}
    scope = page.locator("#terminal-content")
    buttons = scope.locator("button[data-detail-dialog]:visible:not(tr[data-row] button)")
    for ordinal, button in enumerate(buttons.all(), 1):
        fail_if(time.monotonic() >= deadline, "VISUAL_CONTROL_DEADLINE")
        target = button.get_attribute("aria-controls")
        fail_if(not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target), "VISUAL_CONTROL_TARGET_INVALID")
        dialog = scope.locator("dialog[id=" + json.dumps(target) + "]")
        fail_if(dialog.count() != 1, "VISUAL_CONTROL_DIALOG_AMBIGUOUS")
        button.click(timeout=4_000)
        try:
            proof = dialog.evaluate(MODAL_FACTS)
            fail_if(not all(proof[k] for k in ("modal", "focused", "in_viewport", "close_in_viewport")),
                    "VISUAL_CONTROL_LAYOUT_OR_FOCUS")
            text = bounded_text(dialog.inner_text())
            fail_if(SENTINEL in text["text"], "VISUAL_FAKE_CREDENTIAL_EXPOSED")
            fail_if(dialog.evaluate(visual.UNKNOWN_AUDIT)["total"], "VISUAL_CONTROL_GENERIC_UNVERIFIED")
            proof["text"] = text
            if ordinal == 1:
                proof["image"] = screenshot(page, folder, images, f"{tag}-control-dialog")
            result["non_row_dialogs"].append(proof)
            dialog.get_by_role("button", name="Cerrar detalle", exact=True).click(timeout=4_000)
            fail_if(dialog.evaluate("d => d.open"), "VISUAL_CONTROL_CLOSE_FAILED")
        finally:
            if dialog.evaluate("d => d.open"):
                page.keyboard.press("Escape")
    # Capture text on each top-level disclosure. Hidden child disclosures are
    # not counted as visible or claimed to have been opened.
    for summary in scope.locator("details > summary:visible").all():
        fail_if(time.monotonic() >= deadline, "VISUAL_DISCLOSURE_DEADLINE")
        parent = summary.locator("xpath=..")
        was_open = parent.evaluate("d => d.open")
        if not was_open:
            summary.click(timeout=4_000)
        try:
            fail_if(not parent.evaluate("d => d.open"), "VISUAL_DISCLOSURE_NOT_OPEN")
            text = bounded_text(parent.inner_text())
            fail_if(SENTINEL in text["text"], "VISUAL_FAKE_CREDENTIAL_EXPOSED")
            fail_if(parent.evaluate(visual.UNKNOWN_AUDIT)["total"], "VISUAL_DISCLOSURE_GENERIC_UNVERIFIED")
            result["disclosures"].append({"heading": summary.inner_text(), "text": text,
                "nested_disclosures_not_clicked": parent.locator("details > summary").count()})
        finally:
            if not was_open and parent.evaluate("d => d.open"):
                summary.click(timeout=4_000)
    return result


def open_path(page, origin, path, expected):
    response = page.goto(origin + path, wait_until="domcontentloaded", timeout=10_000)
    fail_if(response is None or response.status != 200
            or page.locator("#terminal-content").get_attribute("data-view") != expected,
            "VISUAL_SECONDARY_ROUTE_FAILED:" + path)


def add_source_fixture(database, now):
    stamp = now.isoformat()
    # Two clearly synthetic receipts: verify live native auth vs archived legacy.
    with sqlite3.connect(database) as db:
        db.executemany("INSERT OR REPLACE INTO api_health VALUES(?,?,?,?,?,?)", [
            ("IOL_REST_AUTH", "VERDE", "Sesión nativa de fixture", stamp, stamp, "IOL REST"),
            ("PPI_ARCHIVE_AUDIT_ONLY", "VERDE", "Recibo sintético archivado", stamp, stamp, "PPI"),
        ])
        return {"catalog_rows": db.execute("SELECT COUNT(*) FROM candidate_identity_v2").fetchone()[0],
                "paper_positions": db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0],
                "paper_closed": db.execute("SELECT COUNT(*) FROM paper_positions WHERE status='CLOSED'").fetchone()[0],
                "paper_open": db.execute("SELECT COUNT(*) FROM paper_positions WHERE status='OPEN'").fetchone()[0],
                "real_orders_sent": db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0]}


def source_semantics(page, origin, visual, receipt):
    open_path(page, origin, "/en-vivo", "en-vivo/resumen")
    strip = page.locator("#operational-strip")
    auth = strip.locator(".strip-item").filter(has=page.get_by_text("Autenticación IOL REST", exact=True))
    fail_if(auth.count() != 1 or auth.locator("[data-status='VERDE']").count() != 1
            or "Autenticación PPI" in strip.inner_text(), "VISUAL_NATIVE_AUTH_PROVENANCE")
    open_path(page, origin, "/sistema/integraciones", "sistema/integraciones")
    fail_if("PPI_ARCHIVE_AUDIT_ONLY" in page.locator("#terminal-content").inner_text(), "VISUAL_RETIRED_SOURCE_ACTIVE")
    archive = page.get_by_role("link", name="Consultar archivo histórico de integraciones", exact=True)
    fail_if(archive.count() != 1, "VISUAL_SOURCE_ARCHIVE_LINK_MISSING")
    response = visual.click_document(page, archive, origin + "/sistema/integraciones?source_archive=1", {})
    fail_if(response.status != 200, "VISUAL_SOURCE_ARCHIVE_NAVIGATION")
    # Inspect exact direct cells, not status descendants in the closed row detail.
    # A detail intentionally repeats the state: counting both was a false failure.
    table = page.locator("#terminal-content table:visible").filter(
        has=page.locator('td[data-label="Fuente / scope"]').get_by_text(
            "PPI_ARCHIVE_AUDIT_ONLY", exact=True))
    fail_if(table.count() != 1, "VISUAL_ARCHIVE_TABLE_AMBIGUOUS")
    row = table.locator(":scope > tbody > tr[data-row='true']").filter(
        has=page.locator('td[data-label="Fuente / scope"]').get_by_text(
            "PPI_ARCHIVE_AUDIT_ONLY", exact=True))
    fail_if(row.count() != 1, "VISUAL_ARCHIVE_ROW_AMBIGUOUS")
    facts = {f["label"]: f for f in row.evaluate(ROW_FACTS)}
    receipt["source_provenance"] = {"native_auth": "VERDE (synthetic IOL receipt)",
        "legacy_hidden_from_active": True, "archive_row_facts": facts}
    fail_if(facts.get("Fuente / scope", {}).get("text") != "PPI_ARCHIVE_AUDIT_ONLY"
            or facts.get("Autoridad", {}).get("text") != "HISTORICAL_CONTEXT"
            or facts.get("Estado", {}).get("states") != ["OPERATIONAL_ACCESS_DISABLED"]
            or "no acredita un chequeo operativo actual" not in facts.get("Frescura del chequeo", {}).get("text", ""),
            "VISUAL_ARCHIVE_HAS_OPERATIVE_AUTHORITY")
    receipt["source_provenance"]["legacy_explicit_archive"] = True
    open_path(page, origin, "/sistema/validacion", "sistema/validacion")
    content = page.locator("#terminal-content")
    fail_if(content.get_by_text("Contraste histórico archivado", exact=True).count() < 1
            or "Comparación histórica PPI/IOL" in content.inner_text(),
            "VISUAL_ACTIVE_VALIDATION_RETIRED_SOURCE_LABEL")
    receipt["source_provenance"]["active_validation_neutral_archive_label"] = True


def load_candidate(root):
    sys.path.insert(0, str(root))
    path = root / "tests/ci_trader_terminal_browser.py"
    spec = importlib.util.spec_from_file_location("candidate_browser_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(root, candidate, output, channel, seconds):
    from playwright.sync_api import sync_playwright

    sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    fail_if(sha != candidate or not re.fullmatch("[0-9a-f]{40}", sha), "VISUAL_CANDIDATE_SHA_MISMATCH")
    fail_if(bool(subprocess.check_output(["git", "-C", str(root), "status", "--porcelain",
                                         "--untracked-files=no"], text=True).strip()), "VISUAL_CANDIDATE_MODIFIED")
    fixture = load_candidate(root)
    visual = fixture.visual
    output.mkdir(parents=True, exist_ok=True)
    folder = output / "screenshots"
    folder.mkdir(exist_ok=True)
    receipt = {"schema": "rc6.synthetic-trader-visual-review.v1", "candidate_sha": sha,
               "dataset": "SYNTHETIC_FIXTURE", "state": "BLOQUEADO", "real_runtime": "NO_VERIFICADO",
               "provider_requests": 0, "routes": [], "secondary_views": [], "screenshots": [], "route_failures": [],
               "started_at": datetime.now(timezone.utc).isoformat()}
    deadline = time.monotonic() + seconds
    try:
        with tempfile.TemporaryDirectory(prefix="porota-visual-audit-") as temp, fixture.release_fixture(temp) as (database, now):
            receipt["fixture_source_counts"] = add_source_fixture(database, now)
            fail_if(receipt["fixture_source_counts"]["real_orders_sent"] != 0, "VISUAL_FIXTURE_REAL_ORDERS_NONZERO")
            with fixture.serve_fixture(database) as origin, sync_playwright() as playwright, playwright.chromium.launch(channel=channel) as browser:
                blocked_browser_requests = []
                def restrict(route):
                    req = route.request
                    if req.method == "GET" and urlsplit(req.url)[:2] == urlsplit(origin)[:2]:
                        route.continue_()
                    else:
                        blocked_browser_requests.append({"method": req.method, "origin": urlsplit(req.url).netloc})
                        route.abort()
                context = browser.new_context(viewport=VIEWPORTS["desktop"], service_workers="block",
                                              locale="es-AR", timezone_id="America/Argentina/Buenos_Aires")
                context.route("**/*", restrict)
                page = context.new_page()
                page.set_default_timeout(8_000)
                js_errors = []
                page.on("pageerror", lambda exc: js_errors.append(type(exc).__name__))
                page.goto(origin + "/", wait_until="domcontentloaded")
                # Existing exact-browser menu verifier, followed by independent
                # screen + per-table evidence at BOTH desktop and tablet sizes.
                for index, (path, view) in enumerate(visual.CANONICAL_PATHS.items(), 1):
                    fail_if(time.monotonic() >= deadline, "VISUAL_ROUTE_DEADLINE")
                    row = {"path": path}
                    receipt["routes"].append(row)
                    try:
                        visual.audit_route(page, origin, path, view, row)
                        fail_if(not row.get("verified") or not row.get("menu_click_verified"),
                                "VISUAL_MENU_NAVIGATION_FAILED:" + path)
                        row["screens"] = {}
                        for viewport, size in VIEWPORTS.items():
                            page.set_viewport_size(size)
                            row["screens"][viewport] = audit_screen(page, visual, folder, receipt["screenshots"],
                                f"{index:02}-{safe_slug(path)}-{viewport}", deadline)
                            # Active route copy must not present the retired provider as current.
                            # Historical provenance is covered independently in explicitly archived secondary views.
                            active_text = row["screens"][viewport]["content"]["text"]
                            fail_if(re.search(r"\bPPI\b|PPI_", active_text, re.IGNORECASE),
                                    "VISUAL_RETIRED_SOURCE_IN_ACTIVE_SCREEN:" + path)
                            if path == "/sistema":
                                fail_if("Último estado publicado del runtime" not in active_text
                                        or "No acredita PID físico del host" not in active_text,
                                        "VISUAL_RUNTIME_RECEIPT_SCOPE")
                            if path == "/sistema/salud":
                                fail_if("Último contador de órdenes reales · SQLite" not in active_text
                                        or "No sustituye el recibo independiente" not in active_text,
                                        "VISUAL_ORDER_COUNTER_SCOPE")
                        page.set_viewport_size(VIEWPORTS["desktop"])
                        row["outside_details"] = capture_outside_details(page, visual, folder, receipt["screenshots"],
                            f"{index:02}-{safe_slug(path)}-desktop", deadline)
                        # Existing pointer-driven pagination, filters and controls
                        # also demonstrate that controls restore the original scope.
                        visual.audit_controls(page, row, deadline)
                        controls = row["controls"]
                        fail_if(controls["non_row_dialogs"] != controls["dialogs_closed_by_button"]
                                or controls["disclosures"] != controls["disclosures_checked"]
                                or controls["filters"] != controls["filters_checked"]
                                or controls["pagination"] == "BLOQUEADO"
                                or row["controls_unverified_labels"]["total"], "VISUAL_CONTROL_COVERAGE_INCOMPLETE:" + path)
                        if path == "/":
                            headings = row["screens"]["desktop"]["headings"]
                            fail_if(not any("Cierre" in title and "BYMA" in title and "spot" in title.lower()
                                            for title in headings), "VISUAL_BYMA_SPOT_CLOSE_SCOPE")
                        if path == "/trading":
                            fail_if(page.get_by_role("columnheader", name="Variantes elegibles IOL", exact=True).count() != 1,
                                    "VISUAL_TRADING_ELIGIBLE_SCOPE")
                    except Exception as exc:
                        row["audit_error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
                        receipt["route_failures"].append({"path": path, **row["audit_error"]})
                        page.set_viewport_size(VIEWPORTS["desktop"])
                        page.goto(origin + "/", wait_until="domcontentloaded")
                # Noncanonical content destinations that a trader reaches from
                # the family menus. Family sources are dated evidence, not live.
                targets = dict(visual.SECONDARY_ROUTES)
                targets.update({
                    "/trading?family_view=shadow": "trading/resumen",
                    "/trading?family_view=motores": "trading/resumen",
                    "/trading?family_view=fuentes": "trading/resumen",
                    "/sistema/integraciones?source_archive=1": "sistema/integraciones",
                })
                for family in FAMILIES:
                    targets["/trading?family_view=fuentes&family=" + family] = "trading/resumen"
                for index, (path, view) in enumerate(targets.items(), 1):
                    fail_if(time.monotonic() >= deadline, "VISUAL_SECONDARY_DEADLINE")
                    row = {"path": path}
                    receipt["secondary_views"].append(row)
                    try:
                        open_path(page, origin, path, view)
                        row["desktop"] = audit_screen(page, visual, folder, receipt["screenshots"],
                            f"extra-{index:02}-{safe_slug(path)}-desktop", deadline)
                        row["outside_details"] = capture_outside_details(page, visual, folder, receipt["screenshots"],
                            f"extra-{index:02}-{safe_slug(path)}-desktop", deadline)
                        if "family_view=fuentes&family=" in path:
                            fail_if("evidencia histórica" not in row["desktop"]["content"]["text"]
                                    or ("Dato comprobado" not in row["desktop"]["content"]["text"]),
                                    "VISUAL_HISTORICAL_FAMILY_CONTEXT")
                    except Exception as exc:
                        row["audit_error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
                        receipt["route_failures"].append({"path": path, **row["audit_error"]})
                        page.set_viewport_size(VIEWPORTS["desktop"])
                        page.goto(origin + "/", wait_until="domcontentloaded")
                # Existing independent semantic checks: instrument selection
                # and identity continuity, known reference facts in three families.
                receipt["selected_identity"] = visual.audit_selected_identity(page, origin, deadline)
                fail_if(receipt["selected_identity"].get("state") != "CHECKED", "VISUAL_EXACT_IDENTITY_UNVERIFIED")
                open_path(page, origin, "/trading", "trading/resumen")
                receipt["family_reference_fact_checks"] = visual.audit_family_sources(page, origin)
                source_semantics(page, origin, visual, receipt)
                # Seed the dated local family-engine receipt, independently of the
                # base fixture. The same producer is already used by candidate CI.
                # This permits first-ten visual sampling of actual synthetic cases
                # instead of mistaking the empty base-fixture view for coverage.
                from functools import partial
                from unittest.mock import patch
                from rc6_shadow_runtime import family_execution
                from rc6_shadow_runtime.persistence import EvidenceFiles, digest
                from rc6_trader_dashboard.projection import Store
                model_root = Path(temp) / "visual-family-models"
                reviewed = datetime(2026, 12, 5, 22, tzinfo=timezone.utc)
                environment = {"POROTA_SHADOW_RUNTIME_ROOT": str(model_root),
                               "POROTA_BUILD_SHA": "a" * 40, "POROTA_CANDIDATE_TREE_SHA": "b" * 40}
                with patch.dict(os.environ, environment), patch("rc6_trader_dashboard.routes.Store", partial(Store, now=reviewed)):
                    with EvidenceFiles(model_root) as files:
                        published = family_execution.publish(files, {}, reviewed, "isolated-browser-fixture")
                    rich = receipt["family_engine_visual"] = {"fixture_receipt_sha": digest(published), "families": []}
                    for index, family in enumerate(family_execution.FAMILIES, 1):
                        path = "/trading?family_view=motores&family=" + family
                        open_path(page, origin, path, "trading/resumen")
                        row = {"family": family, "published_rows": sum(r["family"] == family for r in published["rows"]),
                               "screens": {}}
                        rich["families"].append(row)
                        for viewport, size in VIEWPORTS.items():
                            page.set_viewport_size(size)
                            row["screens"][viewport] = audit_screen(page, visual, folder, receipt["screenshots"],
                                f"engine-{index:02}-{family}-{viewport}", deadline)
                            cases = page.locator("#family-cases tr[data-row]").count()
                            fail_if(cases != min(MAX_ROWS, row["published_rows"]), "VISUAL_FAMILY_FIXTURE_CASE_COUNT")
                        page.set_viewport_size(VIEWPORTS["desktop"])
                companion = Path(__file__).with_name("visual_universe_review.py")
                if companion.exists():
                    spec = importlib.util.spec_from_file_location("visual_universe_review", companion)
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    receipt["universe_review"] = module.audit_universe(page, origin, deadline)
                    receipt["universe_rich_fixture"] = module.run_rich_universe(fixture, browser, deadline, Path(temp))
                portfolio = Path(__file__).with_name("visual_portfolio_review.py")
                if portfolio.exists():
                    spec = importlib.util.spec_from_file_location("visual_portfolio_review", portfolio)
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    receipt["portfolio_review"] = module.audit_portfolio(page, origin, deadline, output=output / "portfolio-base")
                    if hasattr(module, "run_rich_portfolio"):
                        receipt["portfolio_rich_fixture"] = module.run_rich_portfolio(fixture, browser, deadline, Path(temp), output=output / "portfolio-rich")
                # The canonical terminal fixture serves build_page(), not the
                # legacy FastAPI /config handler. Render its actual candidate
                # response under isolated fixture auth, at both viewports.
                from unittest.mock import patch
                import o_dashboard as legacy_dashboard
                with patch.dict(os.environ, {"DASHBOARD_OPERATION_MODE": "PRODUCTION_PAPER",
                                              "POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}), \
                     patch.object(legacy_dashboard, "_check_auth", return_value=None):
                    config_html = legacy_dashboard.config_editor(token="", authorization=None)
                receipt["legacy_config_read_only"] = {}
                for viewport, size in VIEWPORTS.items():
                    page.set_viewport_size(size)
                    page.set_content(config_html, wait_until="domcontentloaded")
                    config_text = page.locator("body").inner_text()
                    fail_if(not all(label in config_text for label in ("Configuración PAPER", "IOL REST",
                              "SIMULATION", "sólo lectura", "Órdenes reales bloqueadas"))
                            or "Guardar cambios" in config_text or page.locator("form").count() != 0
                            or page.locator("a").count() != 1
                            or page.get_by_role("link", name="Volver al inicio").get_attribute("href") != "/"
                            or re.search(r"\bPPI\b|PPI_", config_text, re.IGNORECASE),
                            "VISUAL_LEGACY_CONFIG_NOT_READ_ONLY")
                    receipt["legacy_config_read_only"][viewport] = {
                        "content": bounded_text(config_text), "fixture_auth": True,
                        "forms": 0, "screenshot": screenshot(page, folder, receipt["screenshots"],
                                                               "config-read-only-" + viewport)}
                page.get_by_role("link", name="Volver al inicio").click()
                page.wait_for_url(origin + "/", timeout=8000)
                receipt["blocked_browser_requests"] = blocked_browser_requests
                fail_if(bool(blocked_browser_requests), "VISUAL_NON_LOOPBACK_OR_MUTATING_BROWSER_REQUEST")
                receipt["javascript_errors"] = js_errors
                fail_if(bool(js_errors), "VISUAL_JAVASCRIPT_ERROR")
                context.close()
        fail_if(bool(receipt["route_failures"]), "VISUAL_ROUTE_OR_SECONDARY_FAILURES")
        receipt["state"] = "SYNTHETIC_BROWSER_VALIDATED"
    except Exception as error:
        receipt["failure"] = {"type": type(error).__name__, "message": str(error)[:500]}
        raise
    finally:
        receipt["completed_at"] = datetime.now(timezone.utc).isoformat()
        receipt["scope_note"] = "Synthetic fixture visual and rendered facts only; not proof of live deployed data, trading readiness, or full independent ledger parity."
        (output / "visual-trader-review.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"state": receipt["state"], "candidate_sha": sha, "routes": len(receipt["routes"]),
            "secondary_views": len(receipt["secondary_views"]), "screenshots": len(receipt["screenshots"]),
            "failure": receipt.get("failure")}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--candidate-sha", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--seconds", type=int, default=MAX_SECONDS)
    args = parser.parse_args()
    fail_if(not 120 <= args.seconds <= MAX_SECONDS, "VISUAL_TIMEOUT_BOUND")
    run(args.repo_root.resolve(), args.candidate_sha, args.output.resolve(), args.channel, args.seconds)


if __name__ == "__main__":
    main()
