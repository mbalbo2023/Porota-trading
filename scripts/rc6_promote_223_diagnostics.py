"""Diagnose the #223 browser and replay receipts without changing production."""

import json
import os
import re
import sys
import time
from functools import wraps
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree


BASELINE_FAILURES = (
    "/trading/equity-spot", "/trading/scalping", "/trading/renta-fija",
    "/trading/derivados", "/trading/tesoreria", "/universo",
    "/instrumentos", "/instrumentos/ficha", "/instrumentos/contrato",
)
FILTER_PATHS = {"/trading/equity-spot", "/trading/tesoreria", "/instrumentos"}
NETWORK_ERROR = re.compile(r"net::ERR_[A-Z0-9_]+")
PROOF_ERROR = re.compile(r"DASHBOARD_[A-Z0-9_]+")


def browser_error(error):
    description = str(error)
    code = NETWORK_ERROR.search(description) or PROOF_ERROR.fullmatch(description)
    if code:
        return code.group()
    if "interrupted by another navigation" in description:
        return "NAVIGATION_INTERRUPTED"
    if "Execution context was destroyed" in description:
        return "BROWSER_CONTEXT_REPLACED"
    return type(error).__name__


def navigation_event(kind, request, visual, base_url, detail):
    url = urlsplit(request.url)
    return {
        "event": kind,
        "path": url.path if url.path in visual.CANONICAL_PATHS else "OTHER",
        "same_origin": request.url.startswith(base_url + "/"),
        "filter_query": "q" in parse_qs(url.query, keep_blank_values=True),
        **detail,
    }


def traced(page, operation, visual, base_url, collected):
    def on_response(response):
        if response.request.resource_type == "document":
            collected.append(navigation_event("response", response.request, visual, base_url,
                {"status": response.status, "projection": response.headers.get("x-porota-projection") == visual.PROJECTION_SCHEMA}))

    def on_failure(request):
        if request.resource_type == "document":
            code = NETWORK_ERROR.search(request.failure or "")
            collected.append(navigation_event("request_failed", request, visual, base_url,
                {"reason": code.group() if code else "REQUEST_FAILED"}))

    page.on("response", on_response)
    page.on("requestfailed", on_failure)
    try:
        return operation()
    finally:
        page.remove_listener("response", on_response)
        page.remove_listener("requestfailed", on_failure)


def observe_navigation(visual, base_url, output):
    from playwright.sync_api import Error

    original_route, original_controls = visual.audit_route, visual.audit_controls

    def traced_audit(operation, stage):
        @wraps(operation)
        def record(page, *args):
            row = args[-1] if stage == "route" else args[0]
            events = []
            try:
                return traced(page, lambda: operation(page, *args), visual, base_url, events)
            except Error as error:
                row["failure_stage"] = stage
                row["browser_error"] = browser_error(error)
                row["navigation_events"] = events
                raise
        return record

    visual.audit_route = traced_audit(original_route, "route")
    visual.audit_controls = traced_audit(original_controls, "controls")
    canonical = output["canonical"]
    try:
        visual.navigate(base_url, canonical)
        visual.require_full_coverage(canonical)
        canonical["state"] = "VERIFICADO"
    except (Error, AssertionError, ValueError) as error:
        canonical.update(state="BLOQUEADO", reason=browser_error(error))
    finally:
        visual.audit_route, visual.audit_controls = original_route, original_controls


def independent_checks(visual, base_url, output):
    from playwright.sync_api import Error, sync_playwright

    def read_only(route):
        if route.request.method == "GET" and route.request.url.startswith(base_url + "/"):
            route.continue_()
        else:
            route.abort()

    with sync_playwright() as playwright:
        with playwright.chromium.launch(channel="chrome") as browser:
            context = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
            context.route("**/*", read_only)
            output["independent"] = []
            for path in BASELINE_FAILURES:
                page = context.new_page()
                page.set_default_timeout(5_000)
                row = {"path": path, "events": []}
                output["independent"].append(row)

                def check():
                    response = page.goto(base_url + path, wait_until="domcontentloaded", timeout=8_000)
                    content = page.locator("#terminal-content")
                    row["initial_http"] = response.status if response else None
                    row["view_matches"] = (content.get_attribute("data-view", timeout=2_000)
                                           == "/".join(visual.CANONICAL_PATHS[path]))
                    if path in FILTER_PATHS:
                        try:
                            visual.audit_controls(page, row, time.monotonic() + 12)
                        except Error as error:
                            row["filter_error"] = browser_error(error)
                        direct = page.goto(base_url + path + "?q=RC6_AUDIT_FILTER",
                                           wait_until="domcontentloaded", timeout=8_000)
                        row["direct_filter_http"] = direct.status if direct else None
                        row["direct_filter_view_matches"] = (content.get_attribute("data-view", timeout=2_000)
                                                            == "/".join(visual.CANONICAL_PATHS[path]))
                        row["direct_filter_labels"] = content.evaluate(visual.UNKNOWN_AUDIT)

                try:
                    traced(page, check, visual, base_url, row["events"])
                except (Error, ValueError) as error:
                    row["reason"] = browser_error(error)
                finally:
                    page.close()

            page = context.new_page()
            page.set_default_timeout(5_000)
            try:
                output["selected_identity"] = visual.audit_selected_identity(page, base_url, time.monotonic() + 30)
            except (Error, AssertionError, ValueError) as error:
                output["selected_identity"] = {"state": "BLOQUEADO", "reason": browser_error(error)}
            try:
                page.goto(base_url + "/sistema/validacion", wait_until="domcontentloaded", timeout=8_000)
                visual.audit_milestones(page, output)
            except (Error, AssertionError, ValueError) as error:
                output["milestone_reason"] = browser_error(error)


def dashboard(reference, destination):
    from scripts import rc6_dashboard_playwright_postdeploy as visual

    receipt = visual.decode_receipt(reference.read_bytes())
    expected = visual.coordinates(receipt)
    visual.validate_runtime_receipt(receipt, expected, 0)
    output = {**expected, "read_only": True, "real_orders_sent": receipt["real_orders_sent"],
              "canonical": {"routes": []}}
    try:
        with visual.dashboard_tunnel(expected, os.environ) as base_url:
            observe_navigation(visual, base_url, output)
            independent_checks(visual, base_url, output)
        output["release_identity_rechecked"] = True
    finally:
        destination.write_text(json.dumps(output, sort_keys=True) + "\n", encoding="utf-8")


def replay():
    from scripts import rc6_iol_offhost as suite

    summarize = suite.summarize_focus

    def summarize_with_cases(junit, exit_code, *, gateway_ipc):
        summary = summarize(junit, exit_code, gateway_ipc=gateway_ipc)
        failures = []
        if junit.is_file():
            for case in ElementTree.parse(junit).iter("testcase"):
                for kind in ("failure", "error", "skipped"):
                    entry = case.find(kind)
                    if entry is not None:
                        frames = re.findall(r"(tests/[A-Za-z0-9_/]+\.py:\d+): ([A-Za-z0-9_]+)", entry.text or "")
                        failures.append({"case": suite._test_name(case), "kind": kind, "frames": frames[-3:]})
        summary.update(failed_cases=failures, exit_code=exit_code)
        return summary

    suite.summarize_focus = summarize_with_cases
    print(json.dumps(suite.run_fixture_suite(), sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "replay":
        replay()
    elif len(sys.argv) == 4 and sys.argv[1] == "dashboard":
        dashboard(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit("usage: diagnostics.py replay | dashboard REFERENCE OUTPUT")
