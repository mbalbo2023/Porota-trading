"""One-shot READ_ONLY comparison of two native monthly snapshots and live HTML.

Uses only the installed product's existing private dashboard tunnel. The
artifact contains typed matches and financial values, never HTML, screenshots,
provider text, authentication material or arbitrary exception messages.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo


SCHEMA = "rc6.monthly-dashboard-sql-comparison.v1"
SQL_SCHEMA = "porota.rc6.supervision.readonly.v1"
DETAIL = "MONTHLY_FINANCIAL_VALUES_READONLY"
MONTHS = ("2026-11", "2026-12")
PATH = "/analitica/contrafactuales?channel=rendimiento"
ART = ZoneInfo("America/Argentina/Buenos_Aires")
INPUT_LIMIT = 128 * 1024
OUTPUT_LIMIT = 32 * 1024
FIELDS = (
    ("return_pct", "Retorno neto de cartera PAPER ARS", "percent"),
    ("ipc_pct", "IPC nacional INDEC", "percent"),
    ("rem_pct", "Estimación REM BCRA", "percent"),
    ("real_return_pct", "Retorno real con IPC", "percent"),
    ("rem_real_pct", "Retorno real estimado con REM", "percent"),
    ("win_rate", "Win rate", "percent"),
    ("net_pnl", "PnL neto de cierres", "money"),
    ("costs", "Costos de cierres", "money"),
    ("expectancy", "Expectativa por cierre", "money"),
    ("drawdown_pct", "Drawdown de cartera", "percent"),
)
LABELS = {"2026-11": "Noviembre 2026", "2026-12": "Diciembre 2026"}


def require(ok, code):
    if not ok:
        raise ValueError(code)


def instant(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    require(result.tzinfo is not None and result.utcoffset() is not None, "MONTHLY_CLOCK_INVALID")
    return result


def number(value):
    if value is None:
        return None
    require(type(value) is not bool and len(str(value)) <= 128, "MONTHLY_NUMBER_INVALID")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("MONTHLY_NUMBER_INVALID") from None
    require(result.is_finite() and abs(result.adjusted()) <= 100, "MONTHLY_NUMBER_INVALID")
    return result


def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "MONTHLY_DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def read_input(path, *, now=None):
    with path.open("rb") as stream:
        raw = stream.read(INPUT_LIMIT + 1)
    require(0 < len(raw) <= INPUT_LIMIT, "MONTHLY_SQL_RECEIPT_SIZE")
    receipt = json.loads(raw, object_pairs_hook=_unique,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError("MONTHLY_JSON_NONFINITE")))
    require(isinstance(receipt, dict) and receipt.get("schema") == SQL_SCHEMA
            and receipt.get("state") == "OBSERVED" and receipt.get("read_only") is True
            and receipt.get("orders_guard") == "BLOCKED" and receipt.get("phase") == "CLOSED"
            and receipt.get("browser_used") is False and receipt.get("ppi_watch_queried") is False,
            "MONTHLY_SQL_RECEIPT_SAFETY")
    for field in ("real_orders_sent", "real_orders_sent_after", "provider_requests_generated", "host_db_writes",
                  "monthly_publications_performed"):
        require(type(receipt.get(field)) is int and receipt[field] == 0, "MONTHLY_SQL_RECEIPT_SAFETY")
    patterns = {"source_sha": r"[0-9a-f]{40}", "source_tree": r"[0-9a-f]{40}",
                "product_sha": r"[0-9a-f]{40}", "image_id": r"sha256:[0-9a-f]{64}",
                "dashboard_cid": r"[0-9a-f]{64}", "release_attempt": r"[1-9][0-9]*-[1-9][0-9]*"}
    require(all(isinstance(receipt.get(key), str) and re.fullmatch(pattern, receipt[key])
                for key, pattern in patterns.items()), "MONTHLY_RELEASE_COORDINATES")
    cut = instant(receipt["observed_at"])
    now = now or datetime.now(timezone.utc)
    require(cut <= now + timedelta(seconds=1) and now - cut <= timedelta(minutes=20), "MONTHLY_SQL_CUT_EXPIRED")
    data = receipt.get("financial_values")
    require(isinstance(data, dict) and data.get("scope") == DETAIL and data.get("months") == list(MONTHS)
            and data.get("currency") == "ARS" and instant(data["as_of_utc"]) == cut,
            "MONTHLY_SQL_SCOPE")
    guard = data.get("guard", {})
    require(guard.get("mode") == "PRODUCTION_PAPER" and type(guard.get("real_orders_sent")) is int
            and guard["real_orders_sent"] == 0, "MONTHLY_SQL_RECEIPT_SAFETY")
    require(re.fullmatch(r"[0-9a-f]{64}", str(data.get("dataset_sha256", ""))), "MONTHLY_DATASET_INVALID")
    return receipt, sha256(raw).hexdigest()


def expected_months(receipt):
    """Project only native, digest-verified revisions at the census's cut."""
    from rc6_trader_dashboard import monthly_performance as display
    data, cut = receipt["financial_values"], instant(receipt["observed_at"])
    require(sha256(Path(display.__file__).read_bytes()).hexdigest() == data.get("benchmark_code_sha256"),
            "MONTHLY_RENDERER_SOURCE_CHANGED")
    publications = data.get("monthly_performance")
    require(isinstance(publications, list) and len(publications) <= 8, "MONTHLY_REVISION_LIMIT")
    ipc = []
    for row in data.get("monthly_benchmarks", []):
        require(row.get("digest_verified") is True and row.get("month") in MONTHS
                and instant(row["known_at"]) <= cut, "MONTHLY_IPC_REVISION_INVALID")
        ipc.append((row["month"], str(number(row["pct"])), row["version"], instant(row["known_at"]), row["source"]))
    expected = []
    for month in MONTHS:
        candidates = [row for row in publications if row.get("month") == month]
        require(candidates, "MONTHLY_PUBLICATION_NOT_FOUND")
        require(all(type(row.get("revision")) is int and row["revision"] > 0 for row in candidates), "MONTHLY_REVISION_INVALID")
        require(len({row["revision"] for row in candidates}) == len(candidates), "MONTHLY_REVISION_AMBIGUOUS")
        source = max(candidates, key=lambda row: row["revision"])
        require(source.get("digest_verified") is True and re.fullmatch(r"[0-9a-f]{64}", str(source.get("digest", "")))
                and instant(source["known_at"]) <= cut, "MONTHLY_SNAPSHOT_UNVERIFIED")
        values = source.get("values")
        require(isinstance(values, dict) and values.get("currency") == "ARS"
                and values.get("period_state") in {"COMPLETE", "PARTIAL", "AWAITING_FINAL_CUT"}
                and instant(values["as_of"]) <= instant(source["known_at"]), "MONTHLY_SNAPSHOT_SCOPE")
        require(values.get("return_state") in {"CERTIFIED", "LEDGER_RECONSTRUCTED"}
                and values.get("close_state") == "RECONCILED", "MONTHLY_VALUES_NOT_PUBLISHED")
        row = dict(values, month=month)
        for field in ("return_pct", "net_pnl", "costs", "win_rate", "sample_size", "wins", "losses"):
            require(number(row.get(field)) is not None, "MONTHLY_VALUES_NOT_PUBLISHED")
        for field in ("sample_size", "wins", "losses"):
            value = number(row[field])
            require(value >= 0 and value == value.to_integral_value(), "MONTHLY_SAMPLE_INVALID")
            row[field] = int(value)
        require(row["sample_size"] > 0 and row["wins"] + row["losses"] <= row["sample_size"], "MONTHLY_SAMPLE_INVALID")
        from rc6_trader_dashboard.components import number as formatted
        require(formatted(row["win_rate"]) == formatted(100 * Decimal(row["wins"]) / row["sample_size"]),
                "MONTHLY_WIN_RATE_NOT_SAMPLE_RATIO")
        if row["period_state"] == "PARTIAL" and month != cut.astimezone(ART).strftime("%Y-%m"):
            row["period_state"] = "AWAITING_FINAL_CUT"
        row = display._merge_benchmarks(row, cut, ipc)
        if row["period_state"] == "PARTIAL":
            require(all(row.get(key) is None for key in ("ipc_pct", "real_return_pct", "rem_real_pct")),
                    "MONTHLY_PARTIAL_INFLATION_COMPARISON")
        expected.append({"month": month, "revision": source["revision"], "digest": source["digest"],
                         "known_at": source["known_at"], "values": row})
    return expected


def _text(value):
    result = " ".join(value.split())
    for prefix in ("Resultado positivo: ", "Resultado negativo: ", "Resultado neutro: "):
        if result.startswith(prefix):
            result = result[len(prefix):]
    return result


def expected_text(row, key, kind):
    from rc6_trader_dashboard.components import number as formatted
    result = formatted(row[key]) + (" ARS" if kind == "money" else " %")
    if key == "win_rate":
        result += f" · {row['wins']} de {row['sample_size']} cierres"
    return result


def verify_value(row, key, kind, *, text, unknown_status=None, has_reason=False):
    """Compare a bounded rendered cell; missing evidence cannot pass as zero."""
    require(isinstance(text, str) and len(text) <= 512, "MONTHLY_CELL_LIMIT")
    value = number(row.get(key))
    if value is None:
        require(unknown_status == "NO_VERIFICADO" and has_reason, "MONTHLY_MISSING_VALUE_NOT_EXPLAINED")
    else:
        require(unknown_status is None and _text(text) == expected_text(row, key, kind), "MONTHLY_VISIBLE_VALUE_MISMATCH")
    return {"field": key, "available": value is not None, "value": str(value) if value is not None else None, "matched": True}


def verify_card(card, expected):
    """Read bounded DOM text; export only typed matches, never that text."""
    row = expected["values"]
    require(card.count() == 1, "MONTHLY_CARD_NOT_UNIQUE")
    facts = card.locator("dl.facts").first
    checks = []
    for key, label, kind in FIELDS:
        term = facts.locator("dt").filter(has_text=re.compile("^" + re.escape(label) + "$"))
        require(term.count() == 1, "MONTHLY_FIELD_NOT_UNIQUE")
        cell = term.locator("xpath=following-sibling::dd[1]")
        require(cell.is_visible(), "MONTHLY_VALUE_NOT_VISIBLE")
        text = cell.inner_text(timeout=8000)
        gaps = cell.locator(".unverified-value")
        require(gaps.count() <= 1, "MONTHLY_MISSING_VALUE_NOT_EXPLAINED")
        reason = cell.locator(".unverified-reason")
        checks.append(verify_value(row, key, kind, text=text,
                                   unknown_status=gaps.first.get_attribute("data-status") if gaps.count() else None,
                                   has_reason=reason.count() == 1 and bool(reason.inner_text().strip())))
    coverage = card.locator("p.muted").first.inner_text(timeout=8000)
    prefix = {"PARTIAL": "Mes en curso", "COMPLETE": "Mes completo", "AWAITING_FINAL_CUT": "Pendiente del corte final del mes"}[row["period_state"]]
    from rc6_trader_dashboard.components import clock
    require(_text(coverage) == prefix + " · corte del " + clock(row["as_of"], include_year=True), "MONTHLY_VISIBLE_PERIOD_MISMATCH")
    card.locator("details > summary").click()
    detail = card.locator("details dl.facts")
    for key, label in (("baseline_at", "Valuación inicial"), ("closing_at", "Valuación final")):
        term = detail.locator("dt").filter(has_text=re.compile("^" + re.escape(label) + "$"))
        require(term.count() == 1, "MONTHLY_FIELD_NOT_UNIQUE")
        cell = term.locator("xpath=following-sibling::dd[1]")
        require(cell.is_visible() and cell.locator("time").count() == 1
                and instant(cell.locator("time").get_attribute("datetime")) == instant(row[key]), "MONTHLY_VISIBLE_BOUNDARY_MISMATCH")
    for key, label in (("return_state", "Evidencia de patrimonio"), ("close_state", "Evidencia de cierres")):
        cell = detail.locator("dt").filter(has_text=re.compile("^" + re.escape(label) + "$"))
        require(cell.count() == 1 and cell.locator("xpath=following-sibling::dd[1]").inner_text().strip() == row[key],
                "MONTHLY_VISIBLE_EVIDENCE_MISMATCH")
    return {key: expected[key] for key in ("month", "revision", "digest", "known_at")} | {
        "currency": "ARS", "period_state": row["period_state"], "as_of": row["as_of"],
        "return_state": row["return_state"], "close_state": row["close_state"],
        "baseline_at": row["baseline_at"], "closing_at": row["closing_at"],
        "sample_size": row["sample_size"], "wins": row["wins"], "fields": checks}


def ui_cut(text, source_cut, *, now=None):
    require(isinstance(text, str) and len(text) <= 128, "MONTHLY_UI_CLOCK_INVALID")
    matched = re.fullmatch(r"(\d{2}/\d{2})(?:/(\d{4}))? (\d{2}:\d{2}:\d{2}) ART", text.strip())
    require(matched, "MONTHLY_UI_CLOCK_INVALID")
    local = source_cut.astimezone(ART)
    candidates = []
    for year in ([int(matched[2])] if matched[2] else range(local.year - 1, local.year + 2)):
        try:
            candidates.append(datetime.strptime(f"{year}/{matched[1]} {matched[3]}", "%Y/%d/%m %H:%M:%S").replace(tzinfo=ART))
        except ValueError:
            continue
    require(candidates, "MONTHLY_UI_CLOCK_INVALID")
    selected = min(candidates, key=lambda stamp: abs(stamp - local))
    require(source_cut.replace(microsecond=0) <= selected <= (now or datetime.now(timezone.utc)) + timedelta(seconds=1),
            "MONTHLY_UI_CLOCK_OUTSIDE_SQL_CUT")
    return selected.isoformat()


def inspect(url, expected, result):
    from playwright.sync_api import sync_playwright
    origin = urlsplit(url)
    with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
        for viewport in ({"width": 1440, "height": 900}, {"width": 800, "height": 1280}):
            with browser.new_context(viewport=viewport, service_workers="block") as context:
                def restrict(route):
                    target = urlsplit(route.request.url)
                    permitted = (route.request.method == "GET" and (target.scheme, target.netloc) == (origin.scheme, origin.netloc)
                                 and ((target.path == "/analitica/contrafactuales" and parse_qs(target.query) == {"channel": ["rendimiento"]})
                                      or target.path == "/favicon.ico" and not target.query))
                    result["blocked_requests"] += int(not permitted)
                    result["get_requests"] += int(permitted)
                    return route.continue_() if permitted else route.abort()
                context.route("**/*", restrict)
                page = context.new_page()
                page.set_default_timeout(8000)
                page.on("pageerror", lambda _: result.__setitem__("javascript_errors", result["javascript_errors"] + 1))
                reply = page.goto(url + PATH, wait_until="domcontentloaded", timeout=15000)
                require(reply and reply.ok and urlsplit(page.url).path == "/analitica/contrafactuales"
                        and parse_qs(urlsplit(page.url).query) == {"channel": ["rendimiento"]}, "MONTHLY_ROUTE_INVALID")
                require(page.locator("#porota-paper-mode").inner_text().find("PAPER / SHADOW ONLY") >= 0, "MONTHLY_UI_PAPER_GUARD")
                strip = page.locator("#operational-strip")
                guard = strip.get_by_text("Órdenes reales", exact=True).locator("xpath=following-sibling::span")
                require(guard.locator(".order-status > .badge").inner_text().strip() == "0", "MONTHLY_UI_PAPER_GUARD")
                mode = strip.get_by_text("Modo runtime", exact=True).locator("xpath=following-sibling::span")
                require(mode.inner_text().strip() == "PRODUCTION_PAPER", "MONTHLY_UI_PAPER_GUARD")
                clock = strip.get_by_text("Hora del corte", exact=True).locator("xpath=following-sibling::span")
                observed_at = ui_cut(clock.inner_text(), instant(result["sql_cut_at"]))
                cards = page.get_by_role("article")
                require(cards.count() <= 10, "MONTHLY_CARD_LIMIT")
                checks = [verify_card(cards.filter(has=page.get_by_role("heading", name=LABELS[item["month"]], exact=True)), item)
                          for item in expected]
                result["checks"].append({"viewport_width": viewport["width"], "ui_cut_at": observed_at, "months": checks})
    require(result["javascript_errors"] == 0 and result["blocked_requests"] == 0 and result["get_requests"] <= 8,
            "MONTHLY_BROWSER_REQUEST_OR_SCRIPT_ERROR")


def main():
    source, output = (Path(arg) for arg in sys.argv[1:])
    result = {"schema": SCHEMA, "state": "NO_VERIFICADO", "scope": DETAIL, "read_only": True,
              "javascript_errors": 0, "blocked_requests": 0, "get_requests": 0, "checks": [],
              "raw_html_exported": False, "screenshots_exported": False, "credentials_exported": False}
    try:
        receipt, digest = read_input(source)
        require(os.getenv("PRODUCT_SHA") == receipt["product_sha"], "MONTHLY_PRODUCT_CHANGED")
        require(os.getenv("GITHUB_SHA") == receipt.get("audit_commit_sha"), "MONTHLY_AUDIT_COMMIT_CHANGED")
        require(sha256(Path(__file__).with_name("rc6_supervision_readonly.py").read_bytes()).hexdigest()
                == receipt.get("audit_script_sha256"), "MONTHLY_AUDIT_SOURCE_CHANGED")
        expected = expected_months(receipt)
        result.update(sql_receipt_sha256=digest, sql_cut_at=receipt["observed_at"],
                      dataset_sha256=receipt["financial_values"]["dataset_sha256"],
                      release={key: receipt[key] for key in ("source_sha", "source_tree", "image_id", "product_sha", "release_attempt")})
        from scripts.rc6_dashboard_playwright_postdeploy import dashboard_tunnel
        release = {key: receipt[key] for key in ("source_sha", "source_tree", "image_id", "dashboard_cid")}
        release["attempt"] = receipt["release_attempt"]
        with dashboard_tunnel(release, os.environ) as url:
            inspect(url, expected, result)
        result.update(state="OBSERVED", real_orders_sent=0, host_db_writes=0,
                      provider_requests_generated=0, monthly_publications_performed=0, browser_used=True)
    except Exception as error:
        message = str(error) if isinstance(error, ValueError) else ""
        result["reason"] = message if re.fullmatch(r"MONTHLY_[A-Z0-9_]{1,75}", message) else "MONTHLY_BROWSER_UNVERIFIED"
    raw = json.dumps(result, sort_keys=True, allow_nan=False).encode()
    require(len(raw) <= OUTPUT_LIMIT, "MONTHLY_BROWSER_RECEIPT_LIMIT")
    pending = output.with_suffix(output.suffix + ".tmp")
    pending.write_bytes(raw + b"\n")
    pending.replace(output)
    return 0 if result["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
