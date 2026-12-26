"""Offhost portfolio browser audit; fixtures are synthetic, never runtime facts."""
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import parse_qs, urljoin, urlsplit

from scripts import rc6_dashboard_playwright_postdeploy as visual

ROOT = "#terminal-content"
INVESTMENT = "/trading?inversion=cartera"
FAMILIES = {"ACCIONES", "CEDEARS", "BONOS", "LETRAS", "OBLIGACIONES", "ETFS",
            "FUTUROS", "OPCIONES", "CAUCIONES", "FCI"}
CASH_UNITS = {"ARS", "USD", "USD_MEP", "USD_CCL"}


def require(ok, code):
    if not ok:
        raise AssertionError("VISUAL_PORTFOLIO_" + code)


def remaining(deadline):
    ms = int((deadline - time.monotonic()) * 1000)
    require(ms > 0, "DEADLINE")
    return min(8000, ms)


def normal(text):
    return " ".join((text or "").split())


def target_equal(a, b):
    a, b = urlsplit(a), urlsplit(b)
    return (a.scheme, a.netloc, a.path, parse_qs(a.query)) == (b.scheme, b.netloc, b.path, parse_qs(b.query))


def view(page, expected):
    require(page.locator(ROOT).get_attribute("data-view") == expected, "VIEW:" + expected)


def goto(page, origin, path, expected, deadline):
    require(urlsplit(origin).hostname in {"127.0.0.1", "::1", "localhost"}, "LOOPBACK_ONLY")
    response = page.goto(urljoin(origin, path), wait_until="domcontentloaded", timeout=remaining(deadline))
    require(response is not None and response.status == 200, "GET:" + path)
    view(page, expected)


def click(page, origin, locator, expected, deadline):
    require(locator.count() == 1 and locator.is_visible(), "MISSING_LINK")
    href = locator.get_attribute("href") or ""
    target = urljoin(origin, href)
    require(href.startswith("/") and urlsplit(target)[:2] == urlsplit(origin)[:2], "LINK_OUTSIDE_FIXTURE")
    remaining(deadline)
    response = visual.click_document(page, locator, target, {})
    require(response.status == 200 and target_equal(page.url, target), "LINK_CLICK:" + href)
    view(page, expected)
    return href


def submit(page, button, origin, expected_query, expected_view, deadline):
    with page.expect_navigation(wait_until="domcontentloaded", timeout=remaining(deadline)) as nav:
        button.click(timeout=remaining(deadline))
    response = nav.value
    require(response is not None and response.status == 200, "FILTER_HTTP")
    split = urlsplit(page.url)
    require(split[:2] == urlsplit(origin)[:2], "FILTER_ORIGIN")
    query = parse_qs(split.query, keep_blank_values=True)
    require(all(query.get(k) == [v] for k, v in expected_query.items()), "FILTER_SCOPE")
    view(page, expected_view)


def photo(page, output, name):
    if output is None:
        return None
    path = Path(output) / "portfolio"
    path.mkdir(parents=True, exist_ok=True)
    file = path / (re.sub(r"[^a-zA-Z0-9_-]+", "-", name)[:100] + ".png")
    page.screenshot(path=str(file), animations="disabled", timeout=8000)
    require(file.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), "SCREENSHOT")
    return file.relative_to(output).as_posix()


def details(page, table, deadline, output, name, *, expected=None):
    rows = table.locator("tbody tr[data-row='true']")
    counts = {"available_page_rows": rows.count(), "target_rows": min(10, rows.count()),
              "opened": 0, "images": [], "rows": []}
    if expected is not None:
        require(rows.count() == min(10, expected), "FIXTURE_ROW_COUNT:" + name)
    for i in range(counts["target_rows"]):
        row = rows.nth(i)
        button = row.locator("button[data-detail-dialog]")
        require(button.count() == 1 and button.is_visible(), "DETAIL_BUTTON:" + name)
        target = button.get_attribute("aria-controls")
        require(target and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target) and
                button.get_attribute("data-detail-dialog") == target, "DETAIL_TARGET")
        cells = {item.get_attribute("data-label"): normal(item.text_content())
                 for item in row.locator("td[data-label]:not([data-label='Detalle'])").all()}
        label = normal(button.inner_text())
        button.click(timeout=remaining(deadline))
        dialog = page.locator("dialog[id=" + json.dumps(target) + "]")
        require(dialog.count() == 1 and dialog.evaluate("(d) => d.open && d.matches(':modal')"), "DETAIL_MODAL")
        facts = dialog.evaluate("""d => Object.fromEntries([...d.querySelectorAll('.dialog-body > dl.facts > div')]
           .map(x=>[x.querySelector('dt')?.textContent.trim(),x.querySelector('dd')?.textContent.trim()]))""")
        facts = {normal(k): normal(v) for k, v in facts.items() if k}
        require(all(facts.get(k) == v for k, v in cells.items()), "DETAIL_PARITY:" + name)
        counts["rows"].append({"ordinal": i + 1, "button": label, "list": cells, "detail": facts})
        images = photo(page, output, f"{name}-row-{i+1:02}")
        if images:
            counts["images"].append(images)
        page.keyboard.press("Escape")
        require(not dialog.evaluate("d=>d.open"), "DETAIL_CLOSE")
        counts["opened"] += 1
    counts["coverage"] = "TEN_CHECKED" if counts["opened"] == 10 else (
        "ALL_AVAILABLE_LT10" if counts["opened"] else "NO_ROWS_IN_FIXTURE")
    return counts


def cash_review(page, origin, deadline, output=None, *, rich=False):
    goto(page, origin, "/riesgo", "riesgo/resumen", deadline)
    links = page.locator(ROOT + " a[href*='caja=cobros'][href*='currency=']")
    units = []
    for link in links.all():
        unit = parse_qs(urlsplit(link.get_attribute("href")).query).get("currency", [""])[0]
        require(unit in CASH_UNITS and unit not in units, "CURRENCY_LINK_SCOPE")
        units.append(unit)
    if rich:
        require(set(units) == {"ARS", "USD"}, "RICH_CASH_UNITS")
    result = {"available_currencies": units, "receipt_views": []}
    for unit in units:
        goto(page, origin, "/riesgo", "riesgo/resumen", deadline)
        click(page, origin, page.get_by_role("link", name=f"Ver recibos {unit}", exact=True),
              "riesgo/resumen", deadline)
        select = page.locator("#cash-currency")
        require(select.input_value() == unit, "CURRENCY_SELECTION")
        table = page.get_by_role("table", name="Cobros de ventas PAPER", exact=True)
        # No receipts schema in the ordinary fixture: report missing, do not mock.
        if not table.count():
            require(not rich, "RICH_RECEIPTS_TABLE_MISSING")
            result["receipt_views"].append({"currency": unit, "coverage": "NO_TABLE_IN_FIXTURE",
                                            "visible_text": normal(page.locator(ROOT).inner_text())})
            continue
        observed = details(page, table, deadline, output, f"cash-{'rich-' if rich else ''}{unit}",
                           expected=(12 if unit == "ARS" else 3) if rich else None)
        date = None
        if observed["rows"]:
            first = table.locator("tbody tr[data-row='true'] time").first
            if first.count():
                from datetime import datetime
                from zoneinfo import ZoneInfo
                date = datetime.fromisoformat(first.get_attribute("datetime")).astimezone(
                    ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()
        record = {"currency": unit, "detail_coverage": observed, "date_filter": "NO_VERIFIABLE_DATE_IN_FIXTURE"}
        if date:
            page.locator("#cash-sale-day").fill(date)
            submit(page, page.get_by_role("button", name="Ver recibos", exact=True), origin,
                   {"currency": unit, "caja": "cobros", "sale_day": date}, "riesgo/resumen", deadline)
            require(page.locator("#cash-sale-day").input_value() == date, "DATE_RETAINED")
            record["date_filter"] = {"date": date, "rows": page.locator("tbody tr[data-row='true']").count(),
                                     "screenshot": photo(page, output, f"cash-{'rich-' if rich else ''}{unit}-date")}
            if rich:
                require(record["date_filter"]["rows"] == (10 if unit == "ARS" else 3), "DATE_FILTER_ROWS")
        if rich:
            require(all(row["detail"].get("Moneda") == unit for row in observed["rows"]), "RECEIPT_WRONG_CURRENCY")
            other = "USD" if unit == "ARS" else "ARS"
            select = page.locator("#cash-currency")
            select.select_option(other)
            submit(page, page.get_by_role("button", name="Ver recibos", exact=True), origin,
                   {"currency": other, "caja": "cobros"}, "riesgo/resumen", deadline)
            require(page.locator("#cash-currency").input_value() == other, "CURRENCY_FILTER_RETAINED")
            record["currency_switch"] = other
        result["receipt_views"].append(record)
    return result


def investment_review(page, origin, deadline, output=None):
    goto(page, origin, INVESTMENT, "trading/resumen", deadline)
    cards = page.locator("#investment-families details[id^='invest-']")
    identities = [item.get_attribute("id")[len("invest-"):] for item in cards.all()]
    require(len(identities) == 10 and set(identities) == FAMILIES, "INVEST_FAMILIES")
    checks = []
    checked_destinations = set()
    for family in identities:
        card = page.locator("#invest-" + family)
        card.locator("summary").click(timeout=remaining(deadline))
        require(card.get_attribute("open") is not None, "FAMILY_DISCLOSURE:" + family)
        links = [{"caption": normal(a.inner_text()), "href": a.get_attribute("href")}
                 for a in card.locator("a[href]").all()]
        require(links and all(item["caption"] and item["href"].startswith("/trading") for item in links),
                "FAMILY_LINKS:" + family)
        checks.append({"family": family, "visible_text": normal(card.inner_text()), "links": links,
                       "screenshot": photo(page, output, f"invest-family-{family}")})
        # Every distinct destination clicked, no duplicate requests to same desk.
        for item in links:
            href = item["href"]
            if href in checked_destinations:
                continue
            destination = urlsplit(href)
            expected = ("trading/equity-spot" if destination.path == "/trading/equity-spot" else
                        "trading/derivados" if destination.path == "/trading/derivados" else "trading/resumen")
            click(page, origin, card.get_by_role("link", name=item["caption"], exact=True), expected, deadline)
            checked_destinations.add(href)
            goto(page, origin, INVESTMENT, "trading/resumen", deadline)
            card = page.locator("#invest-" + family)
            card.locator("summary").click(timeout=remaining(deadline))
        card.locator("summary").click(timeout=remaining(deadline))
        require(card.get_attribute("open") is None, "FAMILY_CLOSE:" + family)
    form = page.locator("#investment-screen form")
    form.locator("select[name='family']").select_option("FCI")
    form.locator("select[name='horizonte']").select_option("3")
    submit(page, form.get_by_role("button", name="Comparar series", exact=True), origin,
           {"inversion": "cartera", "family": "FCI", "horizonte": "3"}, "trading/resumen", deadline)
    series = page.locator("#investment-screen [data-investment-series]")
    history = {"scope": "FCI · 3 meses", "available": series.count(), "checked": 0, "samples": []}
    for i in range(min(10, series.count())):
        item = series.nth(i)
        item.locator("summary").click(timeout=remaining(deadline))
        require("Cobertura anual" in item.inner_text(), "HISTORY_EVIDENCE")
        history["samples"].append({"detail": normal(item.inner_text()),
                                   "screenshot": photo(page, output, f"investment-history-{i+1:02}")})
        item.locator("summary").click(timeout=remaining(deadline))
        history["checked"] += 1
    if not series.count():
        require("No se encontraron cierres" in page.locator("#investment-screen").inner_text(),
                "HISTORY_EMPTY_UNEXPLAINED")
    click(page, origin, form.get_by_role("link", name="Limpiar filtros", exact=True), "trading/resumen", deadline)
    require(not parse_qs(urlsplit(page.url).query).get("family"), "HISTORY_FILTER_NOT_CLEARED")
    return {"family_disclosures": checks, "distinct_destinations_clicked": sorted(checked_destinations),
            "history_filter": history}


def caucion_review(page, origin, deadline, output=None, *, rich=False):
    goto(page, origin, "/trading/cauciones", "trading/cauciones", deadline)
    placement = page.get_by_role("table", name="Colocaciones caución · ledger PAPER", exact=True)
    placed = details(page, placement, deadline, output, "caucion-rich-placements" if rich else "caucion-placements") if placement.count() else {"coverage": "NO_TABLE_IN_FIXTURE"}
    click(page, origin, page.get_by_role("link", name="Decisiones / HOLD", exact=True), "trading/cauciones", deadline)
    table = page.get_by_role("table", name="Decisiones de asignación · incluso HOLD", exact=True)
    decisions = details(page, table, deadline, output, "caucion-rich-decisions" if rich else "caucion-decisions", expected=12 if rich else None)
    if rich:
        require(all("HOLD" in row["list"].get("Resultado PAPER", "") for row in decisions["rows"]), "CAUCION_DECISION_NOT_HOLD")
    click(page, origin, page.get_by_role("link", name="Colocaciones PAPER", exact=True), "trading/cauciones", deadline)
    return {"placements": placed, "decisions": decisions}


def audit_portfolio(page, origin, deadline, output=None):
    return {"fixture": "EXISTING_SYNTHETIC_RELEASE",
            "cash": cash_review(page, origin, deadline, output),
            "investment": investment_review(page, origin, deadline, output),
            "cauciones": caucion_review(page, origin, deadline, output)}


def seed_rich(database, now):
    """Add isolated synthetic ledger rows; not an extrapolation from production."""
    stamp = now.isoformat()
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE paper_sale_receivables(paper_id TEXT PRIMARY KEY,currency TEXT,
                net_proceeds TEXT,available_at TEXT,basis TEXT);
            CREATE TABLE paper_equity_reconciliation(currency TEXT PRIMARY KEY,equity_id INTEGER,
                futures_unrealized_pnl TEXT);
            CREATE TABLE paper_valuation_quality(currency TEXT PRIMARY KEY,measured_at TEXT,
                state TEXT,stale_positions INTEGER);
            CREATE TABLE paper_caucion_cash_sweep_attempts(attempt_id TEXT PRIMARY KEY, request_id TEXT,
                evaluated_at TEXT,status TEXT,code TEXT,result_json TEXT);
        """)
        for unit, count in (("ARS", 12), ("USD", 3)):
            pending = Decimal(0)
            for i in range(count):
                key = f"visual-{unit}-{i:02}"
                closed = (now - timedelta(minutes=i+1)).isoformat()
                opened = (now - timedelta(minutes=i+15)).isoformat()
                # Include T+1 within the first visible ten ARS and every USD sample.
                # CI retains the model clock; no fabricated broker clock for T+1.
                is_pending = i in ({0, 2} if unit == "ARS" else {0})
                term = "A-24HS" if is_pending else "INMEDIATA"
                db.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(
                    key, "T000", "ACCIONES", "BYMA", unit, term, "PRODUCTION_PAPER", "VISUAL_FIXTURE",
                    "CLOSED","1","100","1","90","110",opened,closed,"102","1","2","0","EOD","{}","0","0"))
                db.execute("INSERT INTO paper_sale_receivables VALUES(?,?,?,?,?)",(
                    key,unit,"101",None if is_pending else closed,
                    "PENDING_CONFIRMATION" if is_pending else "PAPER_CONSERVATIVE_CALENDAR"))
                if is_pending:
                    pending += Decimal(101)
            # Clearly synthetic whole-currency statement at the same cut.
            rowid = db.execute("""INSERT INTO paper_equity_by_currency(measured_at,currency,cash,exposure,
                pending_proceeds,caucion_principal,caucion_accrued,unrealized_pnl,realized_pnl,equity)
                VALUES(?,?,'100','200',?,'30','2.5','0','0',?)""",
                (stamp,unit,str(pending),str(Decimal("327.5")+pending))).lastrowid
            db.execute("INSERT INTO paper_equity_reconciliation VALUES(?,?,'-5')",(unit,rowid))
            db.execute("INSERT INTO paper_valuation_quality VALUES(?,?,'CURRENT',0)",(unit,stamp))
        # Isolated decision fixture: the ordinary audit already covers legacy placements.
        db.execute("DELETE FROM paper_caucion_allocations")
        for i in range(12):
            key=f"visual-hold-{i:02}"
            db.execute("INSERT INTO paper_caucion_cash_sweep_attempts VALUES(?,?,?,?,?,?)",(
                key,key,(now-timedelta(seconds=i)).isoformat(),"HOLD","NO_ELIGIBLE_OFFER",
                json.dumps({"allocation":{"currency":"ARS","status":"HOLD","code":"NO_ELIGIBLE_OFFER","candidates":[]}})))
        require(db.execute("SELECT SUM(real_orders_sent) FROM observer_state").fetchone()[0] == 0, "FIXTURE_REAL_ORDERS")
    return {"sale_receipts": {"ARS": 12, "USD": 3}, "native_hold_attempts": 12, "real_orders_sent": 0}


def run_rich_portfolio(fixture, browser, deadline, temp, output=None):
    """Independent temporary fixture, separate from ordinary release coverage."""
    directory = Path(temp) / "rich-portfolio"
    directory.mkdir()
    with fixture.release_fixture(directory) as (database, now):
        counts = seed_rich(database, now)
        with fixture.serve_fixture(database) as origin:
            context = browser.new_context(viewport={"width":1536,"height":1024}, service_workers="block")
            blocked = []
            def restrict(route):
                request = route.request
                if request.method == "GET" and urlsplit(request.url)[:2] == urlsplit(origin)[:2]:
                    route.continue_()
                else:
                    blocked.append(request.method)
                    route.abort()
            context.route("**/*", restrict)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
            try:
                result = {"fixture": "RICH_SYNTHETIC_PORTFOLIO", "seed_counts": counts,
                          "cash": cash_review(page, origin, deadline, output, rich=True),
                          "cauciones": caucion_review(page, origin, deadline, output, rich=True)}
                require(not blocked and not errors, "EXTERNAL_REQUEST_OR_JS_ERROR")
                result["provider_requests"] = 0
                result["javascript_errors"] = errors
                return result
            finally:
                context.close()
