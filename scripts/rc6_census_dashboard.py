"""Compare rendered evidence with a release-bound SQLite census in its own session phase."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import Error, expect, sync_playwright

from rc6_trader_dashboard.components import number, operator_text
from rc6_trader_dashboard.view_common import CAPACITY, SOURCES, SOURCE_DETAIL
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


ART = ZoneInfo("America/Argentina/Buenos_Aires")
DISPLAY_CLOCK = re.compile(r"(\d{2}/\d{2})(?:/(\d{4}))? (\d{2}:\d{2}:\d{2}) ART")


def display_clock(text, anchor):
    match = DISPLAY_CLOCK.search(text)
    if not match:
        return None
    local = anchor.astimezone(ART)
    # The dashboard omits the year. Pick the nearest wall clock at year boundaries.
    dates = []
    for year in ([int(match[2])] if match[2] else range(local.year-1, local.year+2)):
        try:
            dates.append(datetime.strptime(f"{year}/{match[1]} {match[3]}", "%Y/%d/%m %H:%M:%S").replace(tzinfo=ART))
        except ValueError:
            continue
    return min(dates, key=lambda value: abs(value-local)) if dates else None


def intraday_view(page, url, view, receipt):
    response = page.goto(url + "/en-vivo", wait_until="domcontentloaded")
    assert response and response.ok, "INTRADAY_SUMMARY_HTTP_UNVERIFIED"
    expect(page.locator("#terminal-content")).to_have_attribute("data-view", "en-vivo/resumen")
    strip = page.locator("#operational-strip")

    def header(label):
        return strip.get_by_text(label, exact=True).locator("xpath=following-sibling::span")

    expect(page.locator("#porota-paper-mode")).to_contain_text("PAPER / SHADOW ONLY")
    expect(header("Órdenes reales").locator(".order-status > .badge")).to_have_text("0")
    physical = datetime.fromisoformat(receipt["observed_at"])
    cut = display_clock(header("Hora del corte").inner_text(), physical)
    assert cut and physical - timedelta(seconds=1) <= cut <= datetime.now(timezone.utc) + timedelta(seconds=1), "INTRADAY_CUT_CLOCK_UNVERIFIED"
    phase = receipt["phase"]
    heartbeat = display_clock(header("Heartbeat").inner_text(), cut)
    raw_heartbeat = receipt["runtime"]["observer"].get("heartbeat_at")
    sql_heartbeat = datetime.fromisoformat(raw_heartbeat) if raw_heartbeat else None
    if sql_heartbeat is not None:
        assert heartbeat and sql_heartbeat.replace(microsecond=0) <= heartbeat <= cut, "INTRADAY_HEARTBEAT_CLOCK_UNVERIFIED"
    elif phase == "OPEN":
        raise ValueError("OPEN_HEARTBEAT_NOT_MEASURED")
    elif heartbeat is not None:
        assert heartbeat <= cut
    response = page.goto(url + "/en-vivo/" + view, wait_until="domcontentloaded")
    assert response and response.ok, "INTRADAY_HTTP_UNVERIFIED"
    view_observed_at = datetime.now(timezone.utc)
    expect(page.locator("#terminal-content")).to_have_attribute("data-view", "en-vivo/" + view)
    expect(page.locator("#porota-paper-mode")).to_have_attribute("aria-label", "MODO SIMULACIÓN PRODUCTIVA")
    evidence = {"path": "/en-vivo/" + view, "summary_cut_at": cut.isoformat(),
                "view_observed_at": view_observed_at.isoformat(), "session_phase": phase,
                "ui_heartbeat_at": heartbeat.isoformat() if heartbeat else None, "sql_observed_at": physical.isoformat(),
                "sql_heartbeat_at": sql_heartbeat.isoformat() if sql_heartbeat else None, "rows": {}}
    columns = (*SOURCES, *SOURCE_DETAIL) if view == "fuentes" else CAPACITY
    fields = {field.key: field for field in columns}
    expected = (("IOL_REST_MARKETDATA", "IOL_REST_AUTH", "IOL · caché de referencia") if view == "fuentes" else ("SCALPING",))
    rows = page.locator("#main-table tbody tr[data-row]")
    if view == "capacidad" and phase != "OPEN" and not rows.count():
        empty = page.locator("#main-table td.empty")
        expect(empty).to_be_visible()
        assert empty.inner_text().strip()
        evidence["selection_display"] = "NO_PLANS_RENDERED_OUTSIDE_OPEN"
        return evidence
    for name in expected:
        row = rows.filter(has=page.locator("td:first-child", has_text=re.compile(r"^" + name + r"$")))
        expect(row).to_have_count(1)
        button = row.locator("button[data-detail-dialog]")
        button.click()
        dialog = row.get_by_role("dialog")
        expect(dialog).to_be_visible()
        keys = (("observed_state", "check_freshness", "data_freshness", "provider_clock", "receipt_clock", "lkg")
                if view == "fuentes" else ("state", "safe_capacity"))
        if name == "IOL · caché de referencia":
            keys = ("state", "check_freshness", "data_freshness", "receipt_clock", "role")
        rendered_labels = dialog.locator("dt").all_text_contents()
        labels = {}
        omitted = []
        for key in keys:
            field = fields.get(key)
            if key == "check_freshness" and (field is None or field.label not in rendered_labels):
                field = fields["freshness"]
            if name == "IOL_REST_AUTH" and key in {"provider_clock", "data_freshness"} and (
                    field is None or field.label not in rendered_labels):
                omitted.append(key)
                continue
            assert field is not None
            labels[field.label] = key
        if name == "IOL · caché de referencia":
            for label in rendered_labels:
                if label in {"Intervalo entre publicaciones del colector (s)", "Referencia por sección"}:
                    labels[label] = label
        if view == "capacidad":
            # Capacity drawers vary by the observed SHADOW and PAPER receipts.
            # Preserve actual field labels so an observation cannot impersonate a recommendation.
            for label in rendered_labels:
                if re.search(r"ciclo|scanner|medici[oó]n|recomendaci[oó]n|pares|worker|variantes le[ií]das|hora del plan", label, re.I):
                    labels.setdefault(label, label)
        observed = {key: {"scope": "NOT_AN_AUTHENTICATION_MEASUREMENT"} for key in omitted}
        for label, key in labels.items():
            cell = dialog.locator("dt", has_text=re.compile(r"^" + re.escape(label) + r"$")).locator("xpath=following-sibling::dd[1]")
            expect(cell).to_be_visible()
            value = cell.inner_text().strip()
            if key == "role":
                assert "REFERENCE" in value and "OBSERVE_ONLY" in value, "INTRADAY_CACHE_ROLE_UNVERIFIED"
            clock = display_clock(value, cut)
            assert clock is None or clock <= view_observed_at + timedelta(seconds=1), "INTRADAY_DETAIL_CLOCK_UNVERIFIED"
            badges = cell.locator("[data-status]")
            status = badges.first.get_attribute("data-status") if badges.count() else None
            gaps = cell.locator(".unverified-reason")
            observed[key] = {"clock": clock.isoformat() if clock else None,
                             "status": status if status and re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", status) else None,
                             "count": int(value.replace(".", "")) if re.fullmatch(r"[0-9]+(?:\.[0-9]{3})*", value) else None,
                             "codes": sorted(set(re.findall(r"\b(?:IOL|SCALPING)_[A-Z][A-Z0-9_]{1,95}\b", value)))[:6],
                             "has_explanation": bool(gaps.count() and gaps.first.inner_text().strip())}
            if key == "Referencia por sección":
                sections = []
                for item in cell.locator("li").all()[:24]:
                    parts = item.inner_text().split(" · ")
                    if len(parts) >= 3 and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", parts[0]):
                        times = [display_clock(text, cut) for text in parts[3:]]
                        assert all(moment <= view_observed_at + timedelta(seconds=1) for moment in times if moment), "INTRADAY_SECTION_CLOCK_UNVERIFIED"
                        sections.append({"section": parts[0], "state": parts[1] if re.fullmatch(r"[A-Z0-9_]{1,80}", parts[1]) else None,
                                         "captured_clocks": [moment.isoformat() for moment in times if moment]})
                observed[key]["sections"] = sections
            if key == "receipt_clock":
                assert clock or observed[key]["has_explanation"], "INTRADAY_SOURCE_RECEIPT_UNEXPLAINED"
            if key == "safe_capacity" and phase != "OPEN":
                assert observed[key]["count"] in (None, 0)
        evidence["rows"][name] = observed
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(button).to_be_focused()
    return evidence


def audit_intraday(url, receipt, result):
    assert receipt["runtime"]["query_only"] is True and receipt["runtime"]["mode"] == "PRODUCTION_PAPER"
    with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
        for viewport in ({"width": 1440, "height": 900}, {"width": 800, "height": 1280}):
            with browser.new_context(viewport=viewport, service_workers="block") as context:
                context.route("**/*", lambda route: route.continue_() if route.request.method == "GET"
                              and route.request.url.startswith(url + "/") else route.abort())
                page = context.new_page()
                page.set_default_timeout(8000)
                page.on("pageerror", lambda _exc: result.__setitem__("javascript_errors", result["javascript_errors"] + 1))
                for view in ("fuentes", "capacidad"):
                    result["stage"] = f"INTRADAY_{view.upper()}_{viewport['width']}"
                    evidence = intraday_view(page, url, view, receipt)
                    result["checks"].append({"viewport_width": viewport["width"], **evidence})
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
        if "postclose_session_receipts" in receipt["runtime"]:
            store = receipt["runtime"]["postclose_session_receipts"]["learning_store"]
            entries = [entry for entry in store["closures"] if entry["rules"] == RULES and entry.get("reconciled")]
            assert store["state"] == "OBSERVED" and any(entry["session"] == store["session"] for entry in entries)
            result["profile"] = "POSTCLOSE_LEARNING"
        else:
            assert receipt["phase"] in {"OPEN", "PRE_CLOSE", "POST", "POST_CLOSE", "CLOSED", "PREOPEN"}
            result["profile"] = "INTRADAY_SOURCES_CAPACITY"
            result["session_phase"] = receipt["phase"]
        expected = {key: receipt[key] for key in ("source_sha", "source_tree", "image_id", "dashboard_cid")}
        expected["attempt"] = receipt["release_attempt"]
        result["release"] = {key: value for key, value in expected.items() if key != "dashboard_cid"}
        result["stage"] = "AUTHENTICATED_TUNNEL"
        with dashboard_tunnel(expected, os.environ) as url:
            if result["profile"] == "POSTCLOSE_LEARNING":
                audit(url, entries, result)
            else:
                audit_intraday(url, receipt, result)
        result.update(state="OBSERVED", stage="COMPLETE")
    except (OSError, AssertionError, ValueError, KeyError, TypeError, Error) as exc:
        result["error_type"] = type(exc).__name__
        if isinstance(exc, (AssertionError, ValueError)) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,80}", str(exc)):
            result["reason"] = str(exc)
    output.write_text(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
