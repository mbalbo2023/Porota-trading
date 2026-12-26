"""Supplemental trader-semantic browser audit for the synthetic fixture only.

Run in the parent visual review's loopback-GET-only page. No provider or
runtime access. Empty/unpublished tables are recorded as such, never passed
off as ten verified rows.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import parse_qs, urljoin, urlsplit

from scripts import rc6_dashboard_playwright_postdeploy as visual

ROOT = "#terminal-content"
COVERAGE = "/universo/coverage"
CHANNELS = {
    "": "Resumen y capacidad", "sectores": "Sectores por familia",
    "claves": "Claves de mercado", "diarias": "Series diarias por familia",
}
TABLE_NAMES = {
    "sectores": "Cobertura sectorial por familia",
    "claves": "Acceso y admisión por clave de mercado",
    "diarias": "Faltantes diarios por mercado y familia",
}
ROW_SELECTOR = "tbody tr[data-row='true']"
NUMERAL = re.compile(r"^(?:0|[1-9]\d*|[1-9]\d{0,2}(?:\.\d{3})+)$")


def require(condition, code):
    if not condition:
        raise AssertionError("VISUAL_UNIVERSE_" + code)


def normalize(text):
    return " ".join((text or "").split())


def remaining(deadline):
    value = int((deadline-time.monotonic()) * 1_000)
    require(value > 0, "DEADLINE")
    return min(8_000, value)


def _view(page, expected):
    require(page.locator(ROOT).count() == 1, "TERMINAL_CONTENT")
    require(page.locator(ROOT).get_attribute("data-view") == expected,
            "WRONG_VIEW:" + expected)


def _same_destination(url, expected):
    a, b = urlsplit(url), urlsplit(expected)
    return (a.scheme, a.netloc, a.path, parse_qs(a.query, keep_blank_values=True)) == (
            b.scheme, b.netloc, b.path, parse_qs(b.query, keep_blank_values=True))


def _goto(page, base_url, path, view, deadline):
    require(urlsplit(base_url).hostname in {"127.0.0.1", "::1", "localhost"}, "LOOPBACK_ONLY")
    response = page.goto(urljoin(base_url, path), wait_until="domcontentloaded",
                         timeout=remaining(deadline))
    require(response is not None and response.status == 200, "HTTP:" + path)
    _view(page, view)


def _click_link(page, link, base_url, href, view, deadline):
    require(link.count() == 1 and link.is_visible(), "LINK:" + href)
    require(link.get_attribute("href") == href, "HREF:" + href)
    with page.expect_navigation(wait_until="domcontentloaded", timeout=remaining(deadline)) as navigation:
        link.click(timeout=remaining(deadline))
    response = navigation.value
    require(response is not None and response.status == 200, "CLICK_HTTP:" + href)
    require(_same_destination(page.url, urljoin(base_url, href)), "CLICK_TARGET:" + href)
    _view(page, view)


def _int(value):
    value = normalize(value)
    return int(value.replace(".", "")) if NUMERAL.fullmatch(value) else None


def arithmetic_checks(cells):
    checks = []
    for total_label, add_labels in (
        ("Escáner", ("Con sector", "Sin sector")),
        ("Series", ("Pendientes", "Observadas")),
    ):
        if total_label in cells and all(label in cells for label in add_labels):
            total, *parts = [_int(cells[label]) for label in (total_label, *add_labels)]
            if None not in (total, *parts):
                require(total == sum(parts), "DENOMINATOR:" + total_label)
                checks.append(total_label + "=" + "+".join(add_labels))
    for numerator, denominator in (
        ("Pares frescos", "Seleccionadas en el ciclo"),
        ("Aptas en el registro de catálogo", "Variantes en el registro de aptitud"),
        ("Sin consultar", "Pendientes"),
    ):
        n, d = _int(cells.get(numerator)), _int(cells.get(denominator))
        if None not in (n, d):
            require(n <= d, "NON_RECONCILING:" + numerator)
            checks.append(numerator + " <= " + denominator)
    return checks


def _row_dialog(page, row, ordinal, deadline):
    button = row.locator("button[data-detail-dialog]")
    require(button.count() == 1, "ROW_DETAIL_MISSING")
    require(button.is_visible(), "ROW_DETAIL_HIDDEN")
    cells = {cell.get_attribute("data-label"): normalize(cell.inner_text())
             for cell in row.locator("td[data-label]:not([data-label='Detalle'])").all()}
    checks = arithmetic_checks(cells)
    target = button.get_attribute("aria-controls")
    require(target and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target),
            "INVALID_DIALOG_TARGET")
    require(button.get_attribute("data-detail-dialog") == target, "DIALOG_TARGET_MISMATCH")
    dialog = page.locator("dialog[id=" + json.dumps(target) + "]")
    require(dialog.count() == 1, "DIALOG_TARGET_NOT_UNIQUE")
    button.click(timeout=remaining(deadline))
    try:
        require(dialog.evaluate("d => d.open && d.matches(':modal') && d.contains(document.activeElement)"),
                "DIALOG_MODAL_OR_FOCUS")
        require(dialog.evaluate("""d => {
            let r=d.getBoundingClientRect(), b=d.querySelector('.dialog-heading button').getBoundingClientRect();
            return [r,b].every(x=>x.left>=-1&&x.top>=-1&&x.right<=innerWidth+1&&x.bottom<=innerHeight+1);
        }"""), "DIALOG_VIEWPORT")
        title = normalize(dialog.locator(".dialog-heading h3").inner_text())
        require(title == normalize(button.inner_text()), "DIALOG_TITLE")
        facts = [(normalize(item.locator("dt").inner_text()), normalize(item.locator("dd").inner_text()))
                 for item in dialog.locator(".dialog-body > dl.facts > div").all()]
        require(facts and all((label, value) in facts for label, value in cells.items()),
                "DIALOG_ROW_PARITY")
        unknown = dialog.evaluate(visual.UNKNOWN_AUDIT)
        link = dialog.locator("a[href^='/instrumentos/ficha?identity=']")
        return {"ordinal": ordinal, "title": title, "visible_fields": cells,
                "detail_fields": list(dict.fromkeys(label for label, _ in facts)),
                "arithmetic": checks,
                "exact_instrument_link": link.get_attribute("href") if link.count() == 1 else None,
                "unverified_labels": unknown}
    finally:
        dialog.get_by_role("button", name="Cerrar detalle", exact=True).click(timeout=remaining(deadline))
        require(not dialog.evaluate("d => d.open"), "DIALOG_CLOSE")
        require(button.evaluate("b => document.activeElement===b"), "DIALOG_FOCUS_RESTORE")


def _audit_tables(page, deadline):
    proof = []
    for table in page.locator(ROOT + " table.terminal-table").all():
        title = normalize(table.locator("caption").inner_text())
        rows = table.locator(ROW_SELECTOR)
        available = rows.count()
        checked = [_row_dialog(page, row, i+1, deadline)
                   for i, row in enumerate(rows.all()[:10])]
        need = min(10, available)
        require(len(checked) == need, "FIRST_TEN:" + title)
        proof.append({"table": title, "visible_rows": available, "checked": len(checked),
                      "state": "CHECKED" if available else "NO_ROWS_IN_FIXTURE",
                      "empty_text": normalize(table.locator("td.empty").inner_text()) if not available
                                    and table.locator("td.empty").count() == 1 else None,
                      "details": checked})
    return proof


def _table(proof, title):
    matches = [item for item in proof if item["table"] == title]
    return matches[0] if len(matches) == 1 else None


def _coverage_ready(page, base_url, channel, deadline):
    # The production panel may honestly report one asynchronous read in
    # progress. Retry this *offline* synthetic document, never a provider.
    path = COVERAGE + ("?channel=" + channel if channel else "")
    for attempt in range(4):
        if page.locator("#sector-coverage").count() or channel == "diarias":
            return
        if "se está calculando en segundo plano" not in page.locator(ROOT).inner_text():
            return
        if attempt < 3:
            page.wait_for_timeout(min(400, remaining(deadline)))
            _goto(page, base_url, path, "universo/coverage", deadline)


def _search_keys(page, base_url, deadline, rows, required):
    if not rows or not rows["details"]:
        require(not required, "KEY_SEARCH_NO_FIXTURE_ROWS")
        return {"state": "NO_ROWS_IN_FIXTURE"}
    first = rows["details"][0]["visible_fields"]
    ticker = first["Ticker, mercado, moneda y plazo"].split("·")[0].strip()
    family = first["Familia"]
    form = page.get_by_role("form", name="Buscar claves de mercado")
    require(form.count() == 1, "KEY_SEARCH_FORM")
    proof = []
    for query, expected_found in ((ticker, True), ("RC6_AUDIT_NO_MATCH_328", False)):
        form.locator("input[name=q]").fill(query)
        form.locator("select[name=family]").select_option(family)
        with page.expect_navigation(wait_until="domcontentloaded", timeout=remaining(deadline)) as navigation:
            form.get_by_role("button", name="Buscar claves", exact=True).click(timeout=remaining(deadline))
        response = navigation.value
        require(response is not None and response.status == 200, "KEY_SEARCH_HTTP")
        _view(page, "universo/coverage")
        q = parse_qs(urlsplit(page.url).query)
        require(q.get("q") == [query] and q.get("family") == [family] and q.get("channel") == ["claves"],
                "KEY_SEARCH_QUERY")
        data = _table(_audit_tables(page, deadline), TABLE_NAMES["claves"])
        require(data is not None, "KEY_SEARCH_RESULT_TABLE")
        require(bool(data["visible_rows"]) == expected_found, "KEY_SEARCH_RESULT")
        for item in data["details"]:
            cells = item["visible_fields"]
            require(cells["Familia"] == family and
                    cells["Ticker, mercado, moneda y plazo"].split("·")[0].strip() == query,
                    "KEY_SEARCH_WRONG_IDENTITY")
        if not expected_found:
            require("No hay claves" in (data["empty_text"] or ""), "KEY_SEARCH_EMPTY_EXPLANATION")
        proof.append({"found": expected_found, "rows": data["visible_rows"]})
    reset = page.get_by_role("link", name="Limpiar búsqueda", exact=True)
    _click_link(page, reset, base_url, COVERAGE + "?channel=claves", "universo/coverage", deadline)
    require(page.locator("form[aria-label='Buscar claves de mercado'] input[name=q]").input_value() == "",
            "KEY_SEARCH_RESET")
    require(page.locator("form[aria-label='Buscar claves de mercado'] select[name=family]").input_value() == "",
            "KEY_FAMILY_RESET")
    result = _table(_audit_tables(page, deadline), TABLE_NAMES["claves"])
    require(result is not None and result["visible_rows"] == rows["visible_rows"], "KEY_SEARCH_RESET_ROWS")
    return {"state": "CHECKED", "queries": proof, "reset_rows": result["visible_rows"]}


def _pagination(page, base_url, deadline):
    link = page.get_by_role("link", name="Mostrar 10 más", exact=True)
    if not link.count():
        return {"state": "NO_NEXT_PAGE"}
    # Dedicated coverage view owns a single table, so one next control is exact.
    require(link.count() == 1, "KEY_MULTIPLE_NEXT")
    href = link.get_attribute("href")
    require(href and parse_qs(urlsplit(href).query).get("offset") == ["10"], "KEY_NEXT_OFFSET")
    _click_link(page, link, base_url, href, "universo/coverage", deadline)
    later = _audit_tables(page, deadline)
    previous = page.get_by_role("link", name="Mostrar menos", exact=True)
    back = previous.get_attribute("href")
    require(back and parse_qs(urlsplit(back).query).get("offset") == ["0"], "KEY_BACK_OFFSET")
    _click_link(page, previous, base_url, back, "universo/coverage", deadline)
    return {"state": "CHECKED", "page_two": later}


def audit_universe(page, base_url, deadline, *, require_coverage_rows=False, canonical=True):
    """Return explicit route, first-ten-per-table, query and link receipts."""
    proof = {"scope": "SYNTHETIC_ONLY", "structural_rows_required": require_coverage_rows,
             "routes": {}, "coverage": {}}
    if canonical:
        for path, view in (
            ("/universo", "universo/resumen"), ("/universo/discovery", "universo/discovery"),
            ("/universo/tradeability", "universo/tradeability"), ("/universo/excluidos", "universo/excluidos"),
            ("/universo/familias", "universo/familias"), ("/analitica/senales", "analitica/senales"),
        ):
            _goto(page, base_url, path, view, deadline)
            proof["routes"][path] = _audit_tables(page, deadline)
        _goto(page, base_url, "/universo/familias", "universo/familias", deadline)
        proof["family_links"] = {}
        for name, href in (
            ("Ver seguimiento PAPER por familia", "/trading"),
            ("Ver observación SHADOW", "/trading?family_view=shadow"),
            ("Resultados SHADOW por familia", "/trading?family_view=motores"),
            ("Fuentes por familia", "/trading?family_view=fuentes"),
        ):
            nav = page.get_by_role("navigation", name="Vistas de actividad y fuentes por familia")
            _click_link(page, nav.get_by_role("link", name=name, exact=True), base_url, href,
                        "trading/resumen", deadline)
            proof["family_links"][href] = _audit_tables(page, deadline)
            _goto(page, base_url, "/universo/familias", "universo/familias", deadline)
        # Canonical gate's real link traversal verifies identity and readiness
        # parity across ficha, contrato, mercado and evidencia.
        proof["instrument_identity"] = visual.audit_selected_identity(page, base_url, deadline)
        require(proof["instrument_identity"]["state"] == "CHECKED", "INSTRUMENT_IDENTITY")

    _goto(page, base_url, COVERAGE, "universo/coverage", deadline)
    _coverage_ready(page, base_url, "", deadline)
    for channel, label in CHANNELS.items():
        nav = page.get_by_role("navigation", name="Alcance de cobertura")
        require(nav.count() == 1 and nav.get_by_role("link").count() == 4, "COVERAGE_CHANNEL_MENU")
        href = COVERAGE + ("?channel=" + channel if channel else "")
        if channel:
            _click_link(page, nav.get_by_role("link", name=label, exact=True), base_url,
                        href, "universo/coverage", deadline)
            _coverage_ready(page, base_url, channel, deadline)
        require(page.get_by_role("navigation", name="Alcance de cobertura")
                .get_by_role("link", name=label, exact=True).get_attribute("aria-current") == "page",
                "COVERAGE_ACTIVE_TAB:" + channel)
        tables = _audit_tables(page, deadline)
        entry = {"tables": tables, "unverified_labels": page.locator(ROOT).evaluate(visual.UNKNOWN_AUDIT)}
        if channel:
            selected = _table(tables, TABLE_NAMES[channel])
            if selected is None:
                entry["state"] = "SOURCE_NOT_PUBLISHED_IN_FIXTURE"
                entry["visible_notice"] = normalize(page.locator(ROOT).inner_text())[:500]
            else:
                entry["state"] = selected["state"]
            # Required dedicated structural fixture must exercise actual rows.
            # Daily receipt may be absent in a generic fixture; parent can
            # supply a separately seeded daily receipt and inspect proof.
            if require_coverage_rows and channel in {"sectores", "claves"}:
                require(selected is not None and selected["checked"] > 0, "STRUCTURAL_ROWS:" + channel)
            if channel == "claves":
                entry["search_reset"] = _search_keys(page, base_url, deadline, selected, require_coverage_rows)
                entry["pagination"] = _pagination(page, base_url, deadline)
        else:
            entry["state"] = "CHECKED"
        proof["coverage"][href] = entry
    reset = page.get_by_role("navigation", name="Alcance de cobertura").get_by_role(
        "link", name=CHANNELS[""], exact=True)
    _click_link(page, reset, base_url, COVERAGE, "universo/coverage", deadline)
    proof["coverage_return"] = True
    return proof


def run_rich_universe(fixture, browser, deadline, temp_root):
    """Dedicated real-schema offline census and local synthetic EOD receipt."""
    from functools import partial
    from pathlib import Path
    import sqlite3
    from unittest.mock import patch

    import pytest
    from rc6_trader_dashboard.projection import Store
    from tests import test_rc6_sector_coverage_dashboard as sector

    root = Path(temp_root) / "universe-rich"
    root.mkdir(parents=True, exist_ok=False)
    market = root / "market"
    market.mkdir()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
        monkeypatch.setenv("POROTA_IOL_SHADOW_ROOT", str(market))
        monkeypatch.setattr(sector.panel, "_job", None)
        db = sector.seed(root, monkeypatch)
        # This Client lives in the repository's test fixture and returns a
        # deterministic synthetic native capture, not an IOL network client.
        synthetic_client = sector.Client()
        eod = sector.eod.collect(db_path=db, now=sector.AT, client=synthetic_client, max_steps=1)
        with sqlite3.connect(db) as connection:
            row_count = connection.execute("SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0]
            zero = connection.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0]
        require(row_count >= 12 and zero == 0, "RICH_FIXTURE_CONTRACT")
        require(len(synthetic_client.calls) <= 1, "RICH_EOD_FIXTURE_BOUND")
        with patch("rc6_trader_dashboard.routes.Store", partial(Store, now=sector.AT)):
            with fixture.serve_fixture(db) as origin:
                context = browser.new_context(viewport={"width":1536,"height":960}, service_workers="block")
                external = []
                def restrict(route):
                    req = route.request
                    if req.method == "GET" and urlsplit(req.url)[:2] == urlsplit(origin)[:2]:
                        route.continue_()
                    else:
                        external.append("BLOCKED_NON_LOOPBACK_OR_WRITE")
                        route.abort()
                context.route("**/*", restrict)
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(type(error).__name__))
                try:
                    proof = audit_universe(page, origin, deadline,
                                           require_coverage_rows=True, canonical=False)
                    daily = proof["coverage"][COVERAGE + "?channel=diarias"]
                    daily_table = _table(daily["tables"], TABLE_NAMES["diarias"])
                    require(daily_table is not None and daily_table["checked"] > 0,
                            "RICH_DAILY_ROWS")
                    require(not external and not errors, "RICH_BROWSER_ERRORS_OR_REQUESTS")
                finally:
                    context.close()
        proof.update({"fixture_catalog_rows": row_count, "fixture_real_orders_sent": zero,
                      "synthetic_eod_calls": len(synthetic_client.calls), "provider_requests": 0,
                      "eod_coverage_state": eod.get("coverage_state"),
                      "fixture_at": sector.AT.isoformat(),
                      "javascript_errors": len(errors), "blocked_requests": len(external)})
        return proof
