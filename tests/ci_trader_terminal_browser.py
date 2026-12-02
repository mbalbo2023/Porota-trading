"""Offline real-browser acceptance gate for issue #467.

Run with a development-only Playwright installation. It uses temporary
synthetic ledgers and intercepted HTTP, never a provider or deployed runtime.
The exact Python/financial contract remains automatically discovered pytest.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from threading import Event, Thread
from time import sleep
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rc6_trader_dashboard.navigation import CANONICAL_PATHS, LEGACY
from rc6_trader_dashboard.routes import build_page
from scripts import rc6_dashboard_playwright_postdeploy as visual


def fixture_database(temporary):
    fixture = importlib.util.spec_from_file_location("ws08_browser_fixture", ROOT / "tests/test_ws_dash_trader_terminal_08.py")
    module = importlib.util.module_from_spec(fixture)
    fixture.loader.exec_module(module)
    return module.database.__wrapped__(Path(temporary))


@contextmanager
def serve_fixture(database, *, slow_navigation=False):
    delayed = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)
            if slow_navigation and parsed.path == "/sistema/validacion" and not delayed.is_set():
                # Reproduce an expensive document response after an immediate
                # menu click, as seen on the installed validation dashboard.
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
                payload, headers = build_page(parsed.path, params, database)
                headers["Content-Type"] = "text/html; charset=utf-8"
            body = payload.encode("utf-8")
            self.send_response(200)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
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


def require_strategy_reason_wrap(database, channel):
    from playwright.sync_api import sync_playwright

    now = datetime.now(timezone.utc).isoformat()
    explanation = "RUNTIME_READY agregado no certifica estrategia ni autoridad de entrada en este corte."
    cut = {"state": "COMMITTED_COHERENT_SHADOW", "reason": "", "status": {}, "report": {
        "as_of": now, "family_routing": [{"family": "ACCIONES", "strategy": "Equity",
            "status": "NO_VERIFICADO", "status_reason": explanation, "ready": 0}],
    }}
    with patch("rc6_trader_dashboard.projection.read_shadow", return_value=cut):
        html, _ = build_page("/trading", {}, database)

    with sync_playwright() as playwright, playwright.chromium.launch(channel=channel) as browser:
        page = browser.new_page()
        page.set_content(html)
        reason = page.locator("td[data-label='Estado de estrategia']").get_by_text(explanation, exact=True)
        for width in (1536, 1280):
            page.set_viewport_size({"width": width, "height": 960})
            overflows = reason.evaluate("""node => {
                const cell = node.closest('td').getBoundingClientRect();
                const range = document.createRange();
                range.selectNodeContents(node);
                return Array.from(range.getClientRects()).some(rect => rect.right > cell.right);
            }""")
            assert not overflows, f"Trading strategy status crosses its column at {width}px"
    return [1536, 1280]


def run_exact(output, channel):
    output.mkdir(parents=True, exist_ok=True)
    result = {"schema": visual.SCHEMA, "state": "BLOQUEADO", "routes": [],
              "dataset": "SYNTHETIC_FIXTURE", "provider_requests": 0}
    try:
        with tempfile.TemporaryDirectory(prefix="porota-trader-ui-") as temporary:
            database = fixture_database(temporary)
            result["strategy_reason_wrap_widths"] = require_strategy_reason_wrap(database, channel)
            with serve_fixture(database, slow_navigation=True) as base_url:
                visual.navigate(base_url, result, channel=channel)
                visual.require_full_coverage(result)
        result["state"] = "ARTEFACTO_VALIDADO"
    finally:
        (output / "browser-gate.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({key: value for key, value in result.items() if key != "routes"}, ensure_ascii=False))


def run(output):
    from playwright.sync_api import sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    findings, requests, renders = [], [], []
    with tempfile.TemporaryDirectory(prefix="porota-ws08-browser-") as temporary:
        database = fixture_database(temporary)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 980}, reduced_motion="reduce")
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
