"""Cross the displayed 16 Dec PAPER fund ledger and ARS values with an independent SQL cut."""
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright
from scripts import rc6_dashboard_playwright_postdeploy as release


def art(v):
    dt = datetime.fromisoformat(v)
    assert dt.tzinfo is not None
    return dt.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).strftime("%d/%m/%Y %H:%M:%S ART")


def amount(value, places=2):
    return format(Decimal(value), f",.{places}f").translate(str.maketrans(",.", ".,"))


def open_facts(row, labels):
    # At <= 1024 px secondary cells and their headers are hidden. Verify
    # every field in the focusable details that are visible to this user.
    trigger = row.locator("button[data-detail-dialog]")
    assert trigger.is_visible()
    trigger.click()
    box = row.locator("dialog[open]")
    assert box.is_visible() and trigger.get_attribute("aria-controls") == box.get_attribute("id")
    values = {}
    for label in labels:
        term = box.get_by_text(label, exact=True).and_(box.locator(".dialog-body > dl.facts > div > dt"))
        assert term.count() == 1 and term.is_visible()
        data = term.locator("..").locator("dd")
        assert data.is_visible()
        shown = " ".join(data.inner_text().split())
        ref = row.locator(f"td[data-label='{label}']")
        assert shown and " ".join(data.text_content().split()) == " ".join(ref.text_content().split())
        values[label] = data
    return values


def close_facts(row):
    row.locator("dialog[open] form button").click()
    assert row.locator("dialog[open]").count() == 0


def tablet_receipts(page, base, proof):
    url = "/riesgo?caja=cobros&currency=ARS"
    link = page.get_by_role("link", name="Ver recibos ARS", exact=True)
    assert link.is_visible() and release.click_document(page, link, base + url, {}).ok
    assert page.get_by_label("Fecha de venta ART", exact=True).is_visible()
    sales = page.get_by_role("table", name="Cobros de ventas PAPER", exact=True)
    rows = sales.locator("tbody tr[data-row]").all()
    assert rows
    proof["sales_available"] = len(rows)
    proof["sales_checked"] = 0
    for row in rows:
        open_facts(row, ("Fecha hábil esperada", "Disponibilidad modelada PAPER", "Estado al corte"))
        close_facts(row)
        proof["sales_checked"] += 1


def compare(page, base, cut, proof):
    assert page.goto(base + "/health").json().get("status") == "ok"
    assert page.goto(base + "/trading/tesoreria", wait_until="domcontentloaded").ok
    view = {}
    release.audit_fci_paper(page, base, view, installed=True)
    proof["movement_count"] = view["fund_movements"]["totals"]
    proof["worker_status"] = view["fci_paper"]["state"]
    proof["worker_at"] = view["fci_paper"].get("observed_at")
    proof["movements"] = []
    for row in cut["fund_dates"]["records"]:
        symbol, state = row["symbol"], row["state"]
        entries = page.locator("[data-fund-movement]").all()
        matched = [block for block in entries if block.get_attribute("data-fund-instrument") == symbol
                   and block.get_attribute("data-fund-movement") == state]
        matches = []
        for block in matched:
            block.locator("summary").click()
            assert block.locator("dl").is_visible()
            values = dict(zip(block.locator("dt").all_inner_texts(), block.locator("dd").all_inner_texts(), strict=True))
            block.locator("summary").click()
            if values.get("Suscripción") != art(row["opening_at"]):
                continue
            assert values["Importe aplicado al ciclo"] == amount(row["principal"]) + " ARS"
            if state == "REDEEMED":
                payout, = [e for e in row["events_today"] if e["state"] == "REDEEMED"]
                assert values["Acreditación"] == art(payout["at"])
                assert values["Efectivo acreditado"] == amount(payout["amount"]) + " ARS"
                assert values["Resultado realizado"] == amount(row["net"]) + " ARS"
            else:
                assert "Efectivo acreditado" not in values
            if state == "REDEEM_REQUESTED":
                assert "Efectivo sin acreditar" in values and values["Fecha de valuación"] == row["requested_day"]
                assert values["Fecha prevista por plazo"] == row["due_date"]
            matches.append(True)
        assert len(matches) == 1, "FUND_KEY_NOT_FOUND_ON_VISIBLE_PAGE"
        proof["movements"].append([symbol, state])
    assert page.goto(base + "/riesgo", wait_until="domcontentloaded").ok
    balances = page.get_by_role("table", name="Patrimonio y caja PAPER por moneda", exact=True)
    rows = [r for r in balances.locator("tbody tr").all() if r.locator("td[data-label='Moneda']").count()
            and r.locator("td[data-label='Moneda']").inner_text().strip() == "ARS"]
    bal, = rows
    assert page.viewport_size == {"width": 800, "height": 1100}
    fields = open_facts(bal, ("Moneda", "Corte del ledger", "Caja disponible", "Cobros a liquidar", "Patrimonio PAPER"))
    asof = fields["Corte del ledger"].locator("time").get_attribute("datetime")
    proof["ledger_at"] = datetime.fromisoformat(asof).isoformat()
    assert fields["Corte del ledger"].locator("time").inner_text() == art(asof)
    proof["equal_ledger_clock"] = datetime.fromisoformat(asof) == datetime.fromisoformat(cut["after_roll"]["measured_at"])
    for label, key in [("Caja disponible", "cash"), ("Cobros a liquidar", "pending"), ("Patrimonio PAPER", "equity")]:
        cell = fields[label]
        visible = cell.locator("data")
        value = Decimal(visible.get_attribute("value"))
        assert value.is_finite() and cell.locator(".currency").inner_text() == "ARS"
        assert visible.inner_text() == amount(value, max(2, -value.as_tuple().exponent))
        proof[key + "_agrees"] = value == Decimal(cut["after_roll"][key])
        if proof["equal_ledger_clock"]:
            assert proof[key + "_agrees"]
        elif cut["spot"] == "CLOSED":
            assert proof[key + "_agrees"]
    close_facts(bal)
    proof["tablet_balance_visible"] = True
    tablet_receipts(page, base, proof)
    page.set_viewport_size({"width": 1440, "height": 900})
    release.audit_cash_receipts(page, base, proof)


def main():
    runtime, snapshot, target = map(Path, sys.argv[1:4])
    raw = release.decode_receipt(runtime.read_bytes())
    expected = release.coordinates(raw)
    release.validate_runtime_receipt(raw, expected, 0)
    data = json.loads(snapshot.read_bytes())
    assert data["read_only"] and data["postflight"]["orders"] == data["provider_requests"] == 0
    assert all(data[k] == raw[k] for k in ("deployment_sha", "image_id", "source_sha", "source_tree"))
    cut, = data["chunks"]
    assert cut["query_only"] and cut["real_orders_sent"] == 0
    assert cut["report"]["fund_dates"]["runtime_receipt_match"] is True
    assert cut["report"]["rollover"]["current_day"] == "2026-12-16"
    proof = {"source": raw["source_sha"], "attempt": expected["attempt"], "ok": False}
    try:
        with release.dashboard_tunnel(expected, os.environ) as base, sync_playwright() as api:
            with api.chromium.launch(channel="chrome") as browser:
                errors = []
                context = browser.new_context(viewport={"width": 800, "height": 1100}, service_workers="block")
                context.route("**/*", lambda r: r.continue_() if r.request.method == "GET" and
                              r.request.url.startswith(base + "/") else r.abort())
                page = context.new_page()
                page.set_default_timeout(8000)
                page.on("pageerror", lambda err: errors.append(True))
                compare(page, base, cut["report"], proof)
                assert not errors
                proof["ok"] = True
    except Exception as exc:
        import traceback
        proof.update(error=type(exc).__name__, lines=[f.lineno for f in traceback.extract_tb(exc.__traceback__)
                     if f.filename.endswith((".py",)) and Path(f.filename).name in (Path(__file__).name, "rc6_dashboard_playwright_postdeploy.py")])
    proof["finished_utc"] = datetime.now(timezone.utc).isoformat()
    target.write_text(json.dumps(proof, sort_keys=True))
    print("TREASURY_UI", target.read_text())
    return int(not proof["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
