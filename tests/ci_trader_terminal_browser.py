"""Offline real-browser acceptance gate for issue #467.

Run with a development-only Playwright installation. It uses temporary
synthetic ledgers and intercepted HTTP, never a provider or deployed runtime.
The exact Python/financial contract remains automatically discovered pytest.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Event, Thread
from time import sleep
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rc6_trader_dashboard.navigation import CANONICAL_PATHS, LEGACY
from rc6_trader_dashboard.projection import Store, TZ
from rc6_trader_dashboard.routes import build_page
from fastapi import HTTPException
from scripts import rc6_dashboard_playwright_postdeploy as visual

RELEASE_PROVIDER = "IOL_REST"
REASON_WIDTHS = (1536, 1280)
STRATEGY_REASON = "RUNTIME_READY agregado no certifica estrategia ni autoridad de entrada en este corte."


@contextmanager
def release_fixture(temporary):
    fixture = importlib.util.spec_from_file_location("ws08_browser_fixture", ROOT / "tests/test_ws_dash_trader_terminal_08.py")
    module = importlib.util.module_from_spec(fixture)
    fixture.loader.exec_module(module)
    provider = os.environ.get("POROTA_RC6_MARKET_PROVIDER", RELEASE_PROVIDER)
    if provider != RELEASE_PROVIDER:
        raise ValueError(f"Release browser gate requires {RELEASE_PROVIDER}, received {provider!r}")
    environment = {"POROTA_RC6_MARKET_PROVIDER": provider,
                   "POROTA_SHADOW_RUNTIME_ROOT": str(Path(temporary) / "shadow")}
    # SQLite and every request use the same weekday OPEN cut.
    with patch.dict(os.environ, environment), patch("rc6_trader_dashboard.routes.Store", partial(Store, now=module.NOW)):
        database = module.database.__wrapped__(Path(temporary))
        with sqlite3.connect(database) as db:
            db.execute("""INSERT INTO paper_equity_by_currency
                (measured_at,currency,cash,exposure,pending_proceeds,caucion_principal,caucion_accrued,
                 unrealized_pnl,realized_pnl,equity) VALUES(?,'ARS','900','100','0','0','0','0','0','1000')""",
                (module.NOW.isoformat(),))
            db.execute("""CREATE TABLE paper_daily_risk
                (day, currency, state, evaluated_at, daily_pnl, loss_budget, limit_pct, latched_at)""")
            day = module.NOW.astimezone(TZ).date().isoformat()
            old = (module.NOW - timedelta(minutes=4)).isoformat()
            db.executemany("INSERT INTO paper_daily_risk VALUES(?,?,?,?,?,?,?,?)", (
                (day, "ARS", "READY", module.NOW.isoformat(), "0", "25", "2.5", None),
                (day, "USD", "LATCHED", old, "-30", "25", "2.5", old),
            ))
        yield database, module.NOW


@contextmanager
def serve_fixture(database, *, slow_navigation=False, safety_script_sent=None):
    delayed = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)
            if slow_navigation and parsed.path == "/sistema/evidencia" and not delayed.is_set():
                # Reproduce an expensive document response after an immediate
                # menu click, as seen on the installed safety dashboard.
                delayed.set()
                sleep(2.2)
            if parsed.path == "/health":
                payload, headers = '{"status":"ok"}', {"Content-Type": "application/json"}
            elif parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            else:
                params = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
                try:
                    payload, headers = build_page(parsed.path, params, database)
                except HTTPException as exc:
                    body = json.dumps({"detail": exc.detail}).encode()
                    self.send_response(exc.status_code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                headers["Content-Type"] = "text/html; charset=utf-8"
            body = payload.encode("utf-8")
            self.send_response(200)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if safety_script_sent is not None and self.path == "/sistema/evidencia":
                # Exercise a partially delivered safety document before its trailing script arrives.
                controls, tag, script = body.rpartition(b"<script>")
                assert tag and b"evidencia-ordenes-reales" in controls
                self.wfile.write(controls)
                self.wfile.flush()
                sleep(1.6)
                self.wfile.write(tag + script)
                safety_script_sent.set()
            else:
                self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def trading_case(page, database, provider, auth_status):
    html, _ = build_page("/en-vivo", {}, database)
    page.set_content(html)
    label = "Autenticación IOL REST" if provider == RELEASE_PROVIDER else "Autenticación PPI"
    auth = page.locator("#operational-strip .strip-item").filter(has=page.get_by_text(label, exact=True))
    assert auth.count() == 1 and auth.is_visible(), f"En Vivo did not display {label}"
    status = auth.locator("[data-status]").get_attribute("data-status")
    assert status == auth_status, f"{label}: {status!r} instead of {auth_status!r}"
    html, _ = build_page("/trading", {}, database)
    page.set_content(html)
    assert page.locator("#operational-strip").count() == 0
    return {"market_provider": provider, "authentication_label": label, "authentication_status": status}


def measure_strategy_reason(page, source):
    assert page.locator(".source-line").filter(has_text=source).count() == 1, source
    row = page.locator("tr[data-row]").filter(has=page.get_by_role("cell", name="ACCIONES", exact=True))
    assert row.count() == 1
    cell = row.locator("td[data-label='Motivo observado del corte']")
    reason = cell.get_by_text(STRATEGY_REASON, exact=True)
    assert reason.count() == 1 and reason.is_visible(), f"Missing visible strategy reason in {source}"
    geometry = []
    for width in REASON_WIDTHS:
        page.set_viewport_size({"width": width, "height": 960})
        metrics = reason.evaluate("""node => {
            const cell = node.closest('td').getBoundingClientRect();
            const range = document.createRange();
            range.selectNodeContents(node);
            const rects = Array.from(range.getClientRects()).filter(r => r.width > 0 && r.height > 0);
            return {lines: new Set(rects.map(r => r.top)).size, contained: rects.every(r =>
                r.left >= cell.left && r.right <= cell.right && r.top >= cell.top && r.bottom <= cell.bottom)};
        }""")
        assert metrics["lines"] > 1 and metrics["contained"], f"{source}, {width}px: {metrics}"
        geometry.append({"width": width, **metrics})
    return {"source": source, "reason": STRATEGY_REASON, "entry_authority": False, "geometry": geometry}


def require_strategy_reason_wrap(page, database, now):
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from rc6_trader_dashboard.datasets import paper_family_activity

    assert byma_paper_spot_phase(now) == "OPEN"
    root = database.parent / "retired-receipt-canary"
    root.mkdir(exist_ok=True)
    (root / "CURRENT.json").write_text('{"generation_id":"RETIRED_RECEIPT_CANARY"}')
    with patch.dict(os.environ, {"POROTA_SHADOW_RUNTIME_ROOT": str(root)}):
        paper = trading_case(page, database, RELEASE_PROVIDER, "NO_VERIFICADO")
        table = page.get_by_role("table", name="Seguimiento PAPER por familia", exact=True)
        assert table.is_visible() and table.locator("td[data-label='Familia']").count() == 10
        assert page.get_by_text("RETIRED_RECEIPT_CANARY", exact=True).count() == 0
        assert page.locator("a[href*='family_view=shadow'],a[href*='family_view=motores']").count() == 0

        # A factual PAPER family receipt deliberately includes the established
        # long no-authority explanation to exercise text wrapping, not a model.
        def with_reason(projection):
            result = paper_family_activity(projection)
            next(row for row in result.rows if row["family"] == "ACCIONES")["reason"] = STRATEGY_REASON
            return result

        with patch("rc6_trader_dashboard.views_trading.paper_family_activity", with_reason):
            trading_case(page, database, RELEASE_PROVIDER, "NO_VERIFICADO")
            paper.update(measure_strategy_reason(page, "Escáner PAPER IOL y catálogo"))
    return {"market_provider": RELEASE_PROVIDER, "phase": "OPEN", "as_of": now.isoformat(),
            "paper_family_default": paper, "retired_receipt_canary_excluded": True}


def require_journal_session(page, origin, today):
    """Select an empty historical wheel, then re-open the factual daily cohort and its dialog."""
    from playwright.sync_api import expect
    from rc6_trader_dashboard.projection import TZ

    day = today.astimezone(TZ).date().isoformat()
    path = "/analitica/cierre-diario"
    page.goto(origin + path)
    field = page.get_by_label("Rueda del journal (ART)")
    rows = page.locator("#main-table tr[data-row]")
    expect(field).to_have_value(day)
    initial = rows.count()
    assert initial > 0
    for selected in ("1999-01-01", day):
        field.fill(selected)
        with page.expect_navigation(wait_until="domcontentloaded") as event:
            page.get_by_role("button", name="Consultar rueda").click()
        assert event.value and event.value.ok and parse_qs(urlsplit(page.url).query) == {"rueda": [selected]}
        expect(field).to_have_value(selected)
        expect(rows).to_have_count(initial if selected == day else 0)
        if selected != day:
            expect(page.locator("#terminal-content a[href='/analitica/contrafactuales?rueda=1999-01-01']")).to_be_visible()
    button = rows.first.locator("button[data-detail-dialog]")
    button.click()
    expect(rows.first.get_by_role("dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(button).to_be_focused()
    return {"historical_empty": True, "operator_selected": True, "today_cohorts": initial, "detail_focus": True}


def daily_volume_fixture(path, now):
    """Synthetic counts from #1093's twenty-session audit and #301's retained book.

    One deterministic cohort lets us prove the UI counts positions once, even
    when the first 50 exits each use two fills. No runtime rows are copied.
    """
    from be_paper_engine import PaperStore

    store = PaperStore(str(path))
    stamp = now.isoformat()
    previous = (now - timedelta(days=3)).isoformat()
    future = (now + timedelta(minutes=1)).isoformat()
    opened = (now - timedelta(minutes=10)).isoformat()
    partial = (now - timedelta(minutes=1)).isoformat()
    with store.connect() as db:
        db.executemany("""INSERT INTO paper_decisions VALUES(
            NULL,'PRODUCTION_PAPER','S1',?,?,'T000','HOLD','78','SCORE_BELOW','{}')""",
            ((f"hold-{i}", stamp if i < 4421 else previous) for i in range(40318)))
        db.executemany("""INSERT INTO trade_gate_evaluations VALUES(
            NULL,?,?,'T000','HOLD','HOLD','HOLD',?,'SCORE_BELOW',NULL,'{"reason_code":"SCORE_BELOW"}')""",
            ((stamp if i < 308 else future if i == 308 else previous, f"gate-{i}",
              "BLOCKED" if i < 277 else "HOLD") for i in range(40318)))
        for i in range(174):
            key = f"position-{i}"
            db.execute("""INSERT INTO paper_positions(paper_id,source,strategy_version,symbol,asset_class,
                settlement,status,quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,
                exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json) VALUES(
                ?,'PRODUCTION_PAPER','S1','T000','ACCIONES','INMEDIATA','CLOSED','2','100','2','90','110',
                ?,?,'103','2','6','2','EOD','{}')""", (key, opened, stamp))
            db.execute("""INSERT INTO paper_fills VALUES(
                NULL,?,'PRODUCTION_PAPER','BUY_SIMULATED',?,'2','100','2','0')""", (key, opened))
            for at, qty in ([(partial, 1), (stamp, 1)] if i < 50 else [(stamp, 2)]):
                fill = db.execute("""INSERT INTO paper_fills VALUES(
                    NULL,?,'PRODUCTION_PAPER','SELL_SIMULATED',?,?,'103',?,'0')""", (key, at, qty, qty))
                if qty == 1:
                    db.execute("""INSERT INTO paper_spot_sales VALUES(
                        ?,?,'1','3','1','102',?,'PAPER_CONSERVATIVE_CALENDAR','EOD')""", (fill.lastrowid, key, at))
        counts = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in
                  ("paper_positions", "paper_fills", "paper_decisions", "trade_gate_evaluations")}
    return counts


# Fixture oracle: monetary amounts, unlike sample_size, retain decimals.
# Source CI checks the same expectations against independent SQL and real HTML.
DAILY_VOLUME_EXPECTED_CELLS = (
    ("Muestra (trades)", "174"),
    ("PnL neto", "Resultado positivo: 348,00 ARS"),
    ("Costos", "696,00 ARS"),
)


def require_daily_volume(page, path, now, proof):
    """Use the real submenu, production schema and production date filters."""
    from playwright.sync_api import expect

    proof["counts"] = daily_volume_fixture(path, now)
    proof["plan"] = visual.daily_hold_plan(path, now=now)
    visual.check_daily_hold_plan(proof["plan"])
    with serve_fixture(path) as origin:
        page.goto(origin + "/analitica", wait_until="domcontentloaded")
        target = "/analitica/cierre-diario"
        row = proof["route"] = {"path": target}
        visual.audit_route(page, origin, target, CANONICAL_PATHS[target], row)
        assert row["menu_click_verified"] and "request_ms" in row["menu_event"]
        assert "store_query_ms" in row["menu_event"]
        expect(page.locator("#terminal-content")).to_contain_text(
            "HOLD del motor PAPER 4421. Gates de admisión · BLOCKED 277 · HOLD 31.")
        group = page.locator("#main-table tr[data-row]")
        expect(group).to_have_count(1)
        for label, value in DAILY_VOLUME_EXPECTED_CELLS:
            expect(group.locator(f"td[data-label='{label}']")).to_have_text(value)
        group.locator("button[data-detail-dialog]").click()
        expect(group.get_by_role("dialog")).to_contain_text("174/174 cierres con causa registrada")
        page.keyboard.press("Escape")
        proof["reconciled"] = True


def require_independent_detail_inventory(page):
    """A missing row button must remain red even when every surviving button works."""
    from scripts.porota_actions_host import dashboard_table_details_complete

    # Deliberately independent of the renderer: construct a small generic
    # table and a separate static table with no detail contract.
    def row(index):
        return (f'<tr data-row="true" id="row-{index}"><td data-label="Dato">Fixture {index}</td>'
                f'<td data-label="Detalle"><button aria-controls="detail-{index}" '
                f'data-detail-dialog="detail-{index}" onclick="document.getElementById(&quot;detail-{index}&quot;).showModal()">'
                f'Fila {index}</button><dialog id="detail-{index}" aria-labelledby="title-{index}">'
                f'<div class="dialog-heading"><h3 id="title-{index}">Fila {index}</h3>'
                '<form method="dialog"><button>Cerrar detalle</button></form></div>'
                f'<div class="dialog-body"><dl class="facts"><div><dt>Dato</dt><dd>Fixture {index}</dd>'
                '</div></dl></div></dialog></td></tr>')

    page.set_content('<main id="terminal-content"><section class="data-panel"><table class="terminal-table">'
                     '<tbody>' + row(1) + row(2) + '</tbody></table></section>'
                     '<table><tbody><tr><td>Tabla estática</td></tr></tbody></table></main>')
    complete = visual.audit_row_details(page, float("inf"))
    assert complete["available"] == 2 and dashboard_table_details_complete(complete), complete
    assert complete["table_coverage"]["other_tables"] == 1
    page.locator("#row-2 button[data-detail-dialog]").evaluate("button => button.remove()")
    incomplete = visual.audit_row_details(page, float("inf"))
    assert all(incomplete[key] == incomplete["available"] == 1 for key in visual.DETAIL_CHECKS), incomplete
    assert incomplete["table_coverage"]["tables"] == [{"rows": 2, "triggers": 1, "invalid_rows": 1}]
    assert not dashboard_table_details_complete(incomplete), incomplete
    body = page.locator(".data-panel tbody")
    body.evaluate("tbody => tbody.replaceChildren()")
    blank = visual.audit_row_details(page, float("inf"))
    assert blank["available"] == 0 and not dashboard_table_details_complete(blank), blank
    body.evaluate("""tbody => {const row = tbody.insertRow(); const cell = row.insertCell();
                   cell.className = 'empty'; cell.textContent = 'Sin registros en este scope.';}""")
    empty = visual.audit_row_details(page, float("inf"))
    assert empty["available"] == 0 and dashboard_table_details_complete(empty), empty
    return {"complete": True, "missing_trigger_blocked": True, "blank_body_blocked": True,
            "explicit_empty_observed": True, "non_dialog_table_distinguished": True}


@contextmanager
def fixture_page(browser):
    """Explicit, isolated browser ownership for each synthetic scenario."""
    context = browser.new_context(service_workers="block", accept_downloads=False)
    try:
        yield context.new_page()
    finally:
        context.close()


def run_exact(output, channel):
    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    result = {"schema": visual.SCHEMA, "state": "BLOQUEADO", "routes": [],
              "dataset": "SYNTHETIC_FIXTURE", "provider_requests": 0,
              "market_provider": os.environ.get("POROTA_RC6_MARKET_PROVIDER", RELEASE_PROVIDER)}
    try:
        with tempfile.TemporaryDirectory(prefix="porota-trader-ui-") as temporary, release_fixture(temporary) as (database, now):
            safety_script_sent = Event()
            with serve_fixture(database, slow_navigation=True, safety_script_sent=safety_script_sent) as base_url:
                with sync_playwright() as playwright, playwright.chromium.launch(channel=channel) as browser:
                    with fixture_page(browser) as page:
                        result["detail_inventory"] = require_independent_detail_inventory(page)
                    with fixture_page(browser) as page:
                        require_daily_volume(page, Path(temporary) / "volume.db", now,
                                             result.setdefault("daily_volume", {}))
                    with fixture_page(browser) as page:
                        result["strategy_profile"] = require_strategy_reason_wrap(page, database, now)
                    result["strategy_reason_wrap_widths"] = list(REASON_WIDTHS)
                    with fixture_page(browser) as page:
                        result["daily_journal_session"] = require_journal_session(page, base_url, now)
                # The canonical navigation already checks every retired route
                # in an explicitly owned context; require_full_coverage binds
                # that evidence. Do not run the same negative check twice.
                visual.navigate(base_url, result, channel=channel)
                visual.require_full_coverage(result)
                assert safety_script_sent.is_set(), "The partial safety document was never exercised"
                navigation = result.get("paper_safety_navigation", {})
                assert navigation.get("get_status") == 200 and navigation.get("stage") == "VIEW", navigation
        result["state"] = "ARTEFACTO_VALIDADO"
    finally:
        (output / "browser-gate.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({key: value for key, value in result.items() if key != "routes"}, ensure_ascii=False))


def run(output):
    from playwright.sync_api import sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    findings, requests, renders = [], [], []
    with tempfile.TemporaryDirectory(prefix="porota-ws08-browser-") as temporary, release_fixture(temporary) as (database, now):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 980}, reduced_motion="reduce")
            strategy_profile = require_strategy_reason_wrap(page, database, now)
            def serve(route):
                request = route.request
                requests.append(request.url)
                parts = urlsplit(request.url)
                if parts.path == "/favicon.ico":
                    route.fulfill(status=204)
                    return
                params = {key: values[-1] for key, values in parse_qs(parts.query).items()}
                html, headers = build_page(parts.path, params, database)
                renders.append({"path": parts.path, "width": page.viewport_size["width"], "queries": int(headers["X-Porota-Read-Queries"]), "server_timing": headers["Server-Timing"]})
                route.fulfill(status=200, content_type="text/html", body=html, headers=headers)
            page.route("http://terminal.test/**", serve)
            page.on("pageerror", lambda error: findings.append({"error": str(error)}))
            checks = 0
            for width in (1440, 1280, 1024, 800, 600, 360):
                page.set_viewport_size({"width": width, "height": 980})
                for path in CANONICAL_PATHS:
                    page.goto("http://terminal.test" + path, wait_until="load")
                    dimensions = page.evaluate("({viewport:innerWidth,body:document.body.scrollWidth,html:document.documentElement.scrollWidth})")
                    if max(dimensions["body"], dimensions["html"]) > width + 1:
                        findings.append({"path": path, "width": width, "overflow": dimensions})
                    if page.locator(".primary-nav > a").count() != 8:
                        findings.append({"path": path, "width": width, "navigation": "not eight"})
                    if page.locator("tr[data-row]").count() > 10:
                        findings.append({"path": path, "width": width, "rows": "over ten"})
                    unnamed = page.locator("button, a, summary, input, select").evaluate_all("els => els.filter(el => !el.textContent.trim() && !el.getAttribute('aria-label') && !el.labels?.length).map(el=>el.outerHTML)")
                    if unnamed:
                        findings.append({"path": path, "width": width, "unnamed": unnamed})
                    checks += 1
                page.goto("http://terminal.test/instrumentos")
                page.screenshot(path=str(output / f"instrumentos-{width}.png"), full_page=False)
                print(f"BROWSER_VIEWPORT_GREEN={width}", flush=True)
            page.set_viewport_size({"width": 800, "height": 980})
            print("BROWSER_INTERACTION_START=manual", flush=True)
            page.goto("http://terminal.test/instrumentos?currency=ARS")
            trigger = page.locator("tr[data-row] button[data-detail-dialog]").first
            detail_id = trigger.get_attribute("aria-controls")
            trigger.click()
            assert page.locator("#" + detail_id).get_attribute("open") is not None
            page.keyboard.press("Escape")
            page.evaluate("window.scrollTo(0,250)")
            page.locator("#refresh-data").focus()
            y = page.evaluate("window.scrollY")
            page.locator("#refresh-data").click()
            page.wait_for_function("document.getElementById('refresh-status').textContent.includes('Datos actualizados')")
            assert page.locator("#" + detail_id).count() == 1
            assert page.locator("form.filters").count() == 0
            assert page.evaluate("document.activeElement.id") == "refresh-data"
            assert abs(page.evaluate("window.scrollY") - y) < 2
            assert "/instrumentos?currency=ARS" in page.url
            print("BROWSER_INTERACTION_GREEN=manual", flush=True)
            page.goto("http://terminal.test/instrumentos")
            page.locator("#instrument-query").fill("pending-filter")
            page.locator("#refresh-data").click()
            assert page.locator("#instrument-query").input_value() == "pending-filter"
            assert "Búsqueda pendiente" in page.locator("#refresh-status").inner_text()
            # If Voice Access starts a new interaction during an outstanding
            # read, the manual refresh must preserve that interaction too.
            print("BROWSER_INTERACTION_START=outstanding-read", flush=True)
            page.goto("http://terminal.test/instrumentos")
            page.evaluate("window.savedFetch=window.fetch; window.fetch=(...args)=>new Promise(resolve=>{window.resumeRefresh=()=>window.savedFetch(...args).then(resolve);}); void 0")
            page.locator("#refresh-data").click()
            page.locator("#instrument-query").fill("interaction-during-read")
            print("BROWSER_INTERACTION_START=resume-read", flush=True)
            # Let the sync driver dispatch its route callback before awaiting
            # the response through a separate browser assertion.
            page.evaluate("window.resumeRefresh(); void 0")
            page.wait_for_function("document.getElementById('refresh-status').textContent.includes('interacción en curso')")
            assert page.locator("#instrument-query").input_value() == "interaction-during-read"
            assert page.evaluate("document.activeElement.id") == "instrument-query"
            print("BROWSER_INTERACTION_GREEN=outstanding-read", flush=True)
            # Exercise the actual interval callback without a blocking sleep.
            page.goto("http://terminal.test/instrumentos")
            page.clock.install()
            page.locator("#auto-refresh").click()
            page.locator("#instrument-query").focus()
            before = len(requests)
            page.clock.fast_forward(60000)
            assert len(requests) == before, "automatic refresh while a control has focus"
            page.locator("#terminal-menu").click()
            assert page.locator("#terminal-menu").get_attribute("aria-expanded") == "true"
            page.keyboard.press("Escape")
            assert page.locator("#terminal-menu").get_attribute("aria-expanded") == "false"
            for path in LEGACY:
                page.goto("http://terminal.test" + path)
                assert page.locator("#terminal-content").get_attribute("data-view") == "/".join(LEGACY[path])
            browser.close()
    result = {"schema": "rc6.trader-terminal-browser-gate.v1", "status": "GREEN" if not findings else "RED",
              "market_provider": RELEASE_PROVIDER, "strategy_profile": strategy_profile,
              "strategy_reason_wrap_widths": list(REASON_WIDTHS),
              "widths": [1440, 1280, 1024, 800, 600, 360], "canonical_viewport_checks": checks,
              "legacy_checks": len(LEGACY), "interaction_checks": ["manual focus", "scroll", "details", "filters", "deep link", "dirty inputs", "interaction during outstanding read", "auto refresh pause", "menu Escape"],
              "network": "all HTTP intercepted synthetic fixtures; provider_requests=0", "findings": findings, "renders": renders,
              "as_of": datetime.now(timezone.utc).isoformat()}
    (output / "browser-gate.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    assert not findings, json.dumps(findings)
    print(json.dumps({k: v for k, v in result.items() if k != "renders"}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--exact", action="store_true")
    parser.add_argument("--channel", default="chrome")
    args = parser.parse_args()
    if args.exact:
        run_exact(args.output, args.channel)
    else:
        run(args.output)
