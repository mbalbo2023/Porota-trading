"""Compare rendered learning rows with the independently read SQLite census."""

import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, expect, sync_playwright

from rc6_trader_dashboard.components import number, operator_text
from scripts.rc6_dashboard_playwright_postdeploy import dashboard_tunnel


PATH = "/analitica/contrafactuales"
RULES = "rc6.entry-profile-comparison.v2"


def choose_session(page, session):
    page.locator("input[name=rueda]").fill(session)
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.get_by_role("button", name="Consultar rueda").click()
    assert parse_qs(urlsplit(page.url).query).get("rueda") == [session]


def verify_rows(page, sample):
    rows = page.locator("#main-table tbody tr[data-row]")
    expect(rows).to_have_count(len(sample))
    matched_reasons = 0
    for row, (symbol, profile, outcome, reason) in zip(rows.all(), sample):
        if symbol:
            expect(row.locator('td[data-label="Ticker"]')).to_have_text(symbol)
        expect(row.locator('td[data-label="Comparación"] [data-status]')).to_have_attribute("data-status", outcome)
        button = row.locator("button[data-detail-dialog]")
        button.click()
        dialog = row.get_by_role("dialog")
        expect(dialog).to_be_visible()
        expect(dialog.locator("dt", has_text="Perfil SHADOW").locator("xpath=following-sibling::dd[1]")).to_have_text(operator_text(profile))
        if reason:
            expect(dialog.locator("dt", has_text="Límite / fundamento").locator("xpath=following-sibling::dd[1]")).to_have_text(operator_text(reason))
            matched_reasons += 1
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(button).to_be_focused()
    return {"rows_matched": len(sample), "reason_codes_matched": matched_reasons}


def verify_totals(page, entry):
    for outcome, count in entry["comparison_counts"].items():
        card = page.locator(".metric-card").filter(has=page.get_by_role("heading", name=outcome, exact=True))
        expect(card.locator(".metric-value")).to_have_text(number(count, 2))
        expect(card).to_contain_text(entry["rules"])
        expect(card).to_contain_text(f"revisión {entry['revision']}")
    total = sum(entry["comparison_counts"].values())
    expect(page.locator('nav[aria-label="Paginación de main-table"]')).to_contain_text(f"de {number(total, 0)}")
    return total


def audit(url, entries, result):
    with sync_playwright() as playwright:
        with playwright.chromium.launch(channel="chrome") as browser:
            for viewport in ({"width": 1440, "height": 900}, {"width": 800, "height": 1280}):
                with browser.new_context(viewport=viewport, service_workers="block") as context:
                    context.route("**/*", lambda route: route.continue_() if route.request.method == "GET"
                                  and route.request.url.startswith(url + "/") else route.abort())
                    page = context.new_page()
                    page.set_default_timeout(8000)
                    page.on("pageerror", lambda _exc: result.__setitem__("javascript_errors", result["javascript_errors"] + 1))
                    reply = page.goto(url + PATH, wait_until="domcontentloaded")
                    assert reply and reply.ok
                    width = str(viewport["width"])
                    for entry in entries:
                        day = entry["session"]
                        result["stage"] = f"FILTER_{width}_{day}"
                        choose_session(page, day)
                        total = verify_totals(page, entry)
                        sample = entry["comparison_sample"]
                        result["stage"] = f"DETAILS_{width}_{day}"
                        first = verify_rows(page, sample[:10])
                        result["checks"].append({"viewport_width": viewport["width"], "session": day,
                                                 "revision": entry["revision"], "rows_total": total, "offset": 0, **first})
                        if len(sample) > 10:
                            result["stage"] = f"PAGINATION_{width}_{day}"
                            with page.expect_navigation(wait_until="domcontentloaded"):
                                page.get_by_role("link", name="Mostrar 10 más", exact=True).click()
                            assert parse_qs(urlsplit(page.url).query) == {"rueda": [day], "offset": ["10"]}
                            assert verify_totals(page, entry) == total
                            second = verify_rows(page, sample[10:])
                            result["checks"].append({"viewport_width": viewport["width"], "session": day,
                                                     "revision": entry["revision"], "rows_total": total, "offset": 10, **second})
                    result["stage"] = f"UNPUBLISHED_SESSION_{width}"
                    choose_session(page, "1999-01-01")
                    expect(page.locator("#main-table tbody tr[data-row]")).to_have_count(0)
                    expect(page.locator(".metric-value", has_text="Sin medición")).to_have_count(4)
    assert result["javascript_errors"] == 0


def main():
    source, output = (Path(arg) for arg in sys.argv[1:])
    result = {"state": "NO_VERIFICADO", "stage": "SQL_RECEIPT", "read_only": True,
              "javascript_errors": 0, "checks": []}
    try:
        receipt = json.loads(source.read_text())
        assert receipt["state"] == "OBSERVED" and receipt["read_only"] is True
        assert receipt["real_orders_sent"] == 0 and receipt["orders_guard"] == "BLOCKED"
        assert receipt["provider_requests_generated"] == 0
        store = receipt["runtime"]["postclose_session_receipts"]["learning_store"]
        entries = [entry for entry in store["closures"] if entry["rules"] == RULES and entry.get("reconciled")]
        assert store["state"] == "OBSERVED" and any(entry["session"] == store["session"] for entry in entries)
        expected = {key: receipt[key] for key in ("source_sha", "source_tree", "image_id", "dashboard_cid")}
        expected["attempt"] = receipt["release_attempt"]
        result["release"] = {key: value for key, value in expected.items() if key != "dashboard_cid"}
        result["stage"] = "AUTHENTICATED_TUNNEL"
        with dashboard_tunnel(expected, os.environ) as url:
            audit(url, entries, result)
        result.update(state="OBSERVED", stage="COMPLETE")
    except (OSError, AssertionError, ValueError, KeyError, TypeError, Error) as exc:
        result["error_type"] = type(exc).__name__
    output.write_text(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
