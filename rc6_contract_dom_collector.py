#!/usr/bin/env python3
"""RC6 authenticated PPI DOM Contract Evidence collector.
Retired CLI under current IOL REST policy. This historical contract describes
archived receipts only; parser helpers do not authorize browser acquisition.

Read-only/fail-closed contract:
- uses an existing trusted Chrome profile only;
- navigates only /Cotizaciones/* pages;
- permits GET/HEAD/OPTIONS only;
- aborts all mutations; unexpected first-party PPI mutations are recorded and fail closed;
- extracts only visible quote-table headers/cells when headers are explicit;
- never visits /Operar, fills order fields, clicks confirmations, or imports broker-order code;
- never stores cookies, headers, query strings, request bodies, credentials, account data or HTML.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

TRADING = "https://trading.portfoliopersonal.com"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PPI_HOSTS = {
    "trading.portfoliopersonal.com",
    "api.portfoliopersonal.com",
    "cuenta.portfoliopersonal.com",
}
ROUTE_FAMILY = {
    "/Cotizaciones/Acciones": "ACCIONES",
    "/Cotizaciones/AccionesUSA": "ACCIONES_USA",
    "/Cotizaciones/Bonos": "BONOS",
    "/Cotizaciones/Cauciones": "CAUCIONES",
    "/Cotizaciones/Cedears": "CEDEARS",
    "/Cotizaciones/ETFs": "ETF",
    "/Cotizaciones/FCIs": "FCI_LOCAL",
    "/Cotizaciones/FCIsExterior": "FCI_EXTERIOR",
    "/Cotizaciones/Futuros": "FUTUROS",
    "/Cotizaciones/Letras": "LETRAS",
    "/Cotizaciones/Licitaciones": "LICITACIONES",
    "/Cotizaciones/Ons": "ON",
    "/Cotizaciones/Opciones": "OPCIONES",
}
DEFAULT_ROUTES = (
    "/Cotizaciones/Cauciones",
    "/Cotizaciones/Licitaciones",
    "/Cotizaciones/Futuros",
    "/Cotizaciones/Bonos",
    "/Cotizaciones/Opciones",
)


def clean_text(value: str, limit: int = 180) -> str:
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    return value[:limit]


def clean_url(url: str) -> str:
    u = urlsplit(str(url))
    return f"{u.scheme}://{u.netloc}{u.path}"


def safe_routes(raw: str | None) -> list[str]:
    requested = [x.strip() for x in (raw or "").split(",") if x.strip()] or list(DEFAULT_ROUTES)
    out = []
    for route in requested:
        if route not in ROUTE_FAMILY or not route.startswith("/Cotizaciones/"):
            raise ValueError("UNSAFE_OR_UNKNOWN_ROUTE:" + route)
        if route not in out:
            out.append(route)
    return out


def table_snapshot(table) -> dict:
    headers: list[str] = []
    for selector in ("thead th", "th"):
        try:
            q = table.locator(selector)
            headers = [clean_text(q.nth(i).inner_text(timeout=700), 100)
                       for i in range(min(q.count(), 40))]
            headers = [x for x in headers if x]
            if headers:
                break
        except Exception:
            headers = []
    try:
        rows_loc = table.locator("tbody tr")
        if rows_loc.count() == 0:
            rows_loc = table.locator("tr")
        row_count = rows_loc.count()
    except Exception:
        row_count = 0
        rows_loc = None

    # Never infer a column order. Without explicit provider headers only shape is retained.
    if not headers or rows_loc is None:
        return {"headers": [], "row_count": int(row_count), "rows": [], "materializable": False}

    rows: list[list[str]] = []
    for ri in range(min(row_count, 100)):
        try:
            cells = rows_loc.nth(ri).locator("td,th")
            vals = [clean_text(cells.nth(ci).inner_text(timeout=500))
                    for ci in range(min(cells.count(), 40))]
            if vals and any(vals):
                rows.append(vals)
        except Exception:
            continue
    return {
        "headers": headers[:40],
        "row_count": int(row_count),
        "rows": rows,
        "materializable": bool(headers and rows),
    }


def main() -> int:
    # Retired source CLI; original browser implementation is preserved at
    # Git SHA 9c763a93659d5dd8e11d33af1f7f40ca71ae5251. Parsing helpers are retained for archived evidence.
    # Deny before inspecting a profile, output path or invoking Playwright.
    print("POROTA_PPI_HISTORICAL_ENTRYPOINT=RETIRED|automatic_go=NO")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
