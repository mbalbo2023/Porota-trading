"""Retired authenticated PPI HF6 evidence collector; historical parsing helpers.
The former operational contract below is provenance only. Its login and
network entrypoints are denied under IOL_REST; do not read credentials.
Historical executable source: Git SHA 9c763a93659d5dd8e11d33af1f7f40ca71ae5251.

Safety contract:
- exactly one credential login POST at most;
- no order/account mutation endpoints are ever called;
- tokens, refresh tokens, passwords, cookies and raw HTML are never persisted;
- all family evidence is observational and NEVER promotes an instrument to
  READY_PAPER by itself;
- a 2FA challenge is recorded and the collector stops authenticated work
  fail-closed instead of attempting to bypass it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

SCHEMA = "porota-ppi-authenticated-family-evidence-v1"
API_BASE = "https://api.portfoliopersonal.com"
CUENTA_LOGIN = "https://cuenta.portfoliopersonal.com/login"
TRADING_BASE = "https://trading.portfoliopersonal.com"
AUTHORIZED_CLIENT = "191206"
CLIENT_KEY = "pp123456"

FAMILIES = (
    "CAUCIONES", "BONOS", "LETRAS", "ON", "OBLIGACIONES_NEGOCIABLES",
    "OPCIONES", "FUTUROS", "ETF", "FCI", "FCI_EXTERIOR",
    "ACCIONES_USA", "LEBAC", "NOBAC", "LICITACIONES", "INDICES",
)

FAMILY_TERMS = {
    "CAUCIONES": ("caucion", "cauciones"),
    "BONOS": ("bono", "bonos", "renta fija"),
    "LETRAS": ("letra", "letras"),
    "ON": ("obligacion", "obligaciones", "on"),
    "OBLIGACIONES_NEGOCIABLES": ("obligaciones negociables", "obligacion negociable"),
    "OPCIONES": ("opcion", "opciones", "call", "put"),
    "FUTUROS": ("futuro", "futuros", "rofex", "matba"),
    "ETF": ("etf", "etfs"),
    "FCI": ("fci", "fondo comun", "fondos comunes"),
    "FCI_EXTERIOR": ("fci exterior", "fondo exterior"),
    "ACCIONES_USA": ("acciones usa", "acciones-us", "nyse", "nasdaq"),
    "LEBAC": ("lebac",),
    "NOBAC": ("nobac",),
    "LICITACIONES": ("licitacion", "licitaciones"),
    "INDICES": ("indice", "indices"),
}

INTERESTING_HEADERS = {
    "plazo", "cant dias", "cantidad dias", "ultimo operado", "variacion",
    "monto tom", "tna tom", "tna col", "monto col", "volumen", "fecha vto",
    "tasa aper", "ticker", "especie", "moneda", "mercado", "vencimiento",
    "strike", "ejercicio", "call", "put", "subyacente", "multiplicador",
    "margen", "margen inicial", "margen mantenimiento", "nominal", "lamina",
    "cantidad", "precio", "tir", "duration", "paridad", "issuer", "emisor",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _safe_url(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}{p.path}"


def _clean_text(value: object, limit: int = 500) -> str:
    text = unescape(str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _secret_free_error(exc: Exception) -> str:
    return f"{type(exc).__name__}:{_clean_text(str(exc), 240)}"


def _decode_credentials(raw: str) -> tuple[str, str]:
    obj = json.loads(raw)
    user = str(obj.get("username") or obj.get("usuario") or "").strip()
    password = str(obj.get("password") or obj.get("clave") or "")
    if not user or not password:
        raise ValueError("CREDENTIAL_FIELDS_MISSING")
    return user, password


def _module(text: str, module_id: int) -> str:
    start = re.search(rf"(?<!\d){module_id}:function\(", text)
    if not start:
        return ""
    tail = text[start.start():]
    nxt = re.search(r"\},\d+:function\(", tail[20:])
    return tail[: (20 + nxt.start() + 1) if nxt else 30000]


def _fingerprint_payload(session: requests.Session) -> tuple[str, dict]:
    raise RuntimeError("POROTA_PPI_HISTORICAL_ENTRYPOINT_RETIRED")


def _extract_payload(response: requests.Response):
    try:
        data = response.json()
    except Exception:
        return None, "NON_JSON_RESPONSE"
    if isinstance(data, dict) and "payload" in data:
        return data.get("payload"), _clean_text(data.get("message") or data.get("error") or "")
    return data, _clean_text(data.get("message") if isinstance(data, dict) else "")


def _token_fields(payload: object):
    if not isinstance(payload, dict):
        return None
    token = payload.get("token")
    if not isinstance(token, dict):
        return None
    ttype = str(token.get("tokenType") or "Bearer")
    access = str(token.get("accessToken") or "")
    refresh = str(token.get("refreshToken") or "")
    if not access:
        return None
    return ttype, access, refresh


def _find_account_id(payload: object) -> tuple[str, int]:
    rows = payload if isinstance(payload, list) else []
    if isinstance(payload, dict):
        for key in ("cuentas", "accounts", "items", "results"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
    count = len(rows)
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in ("id", "cuentaId", "cuentaID", "accountId", "accountID"):
            val = row.get(key)
            if val is not None and str(val).strip():
                return str(val), count
    return "", count


def _route_family(route: str) -> list[str]:
    low = route.lower()
    hits = []
    for family, terms in FAMILY_TERMS.items():
        if any(term in low for term in terms):
            hits.append(family)
    return hits


def _manifest_routes(session: requests.Session) -> tuple[list[str], dict]:
    raise RuntimeError("POROTA_PPI_HISTORICAL_ENTRYPOINT_RETIRED")


def _table_evidence(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    title = _clean_text(soup.title.get_text(" ", strip=True) if soup.title else "", 250)
    tables = []
    for table in soup.find_all("table")[:20]:
        headers = [_clean_text(x.get_text(" ", strip=True), 120) for x in table.find_all("th")]
        rows = []
        for tr in table.find_all("tr")[:251]:
            cells = [_clean_text(x.get_text(" ", strip=True), 160) for x in tr.find_all(["td", "th"])]
            if cells:
                rows.append(cells)
        tables.append({"headers": headers, "rows": rows[:250], "row_count_sampled": len(rows)})
    visible = " ".join(_clean_text(x.get_text(" ", strip=True), 1000) for x in soup.find_all(["h1", "h2", "h3", "label", "th"]))
    detected = sorted(h for h in INTERESTING_HEADERS if h in visible.lower())
    return {"title": title, "table_count": len(tables), "tables": tables, "detected_fields": detected}


def _public_fallback_routes() -> dict[str, list[str]]:
    return {
        "CAUCIONES": ["/Cotizaciones/Cauciones"],
        "BONOS": ["/Cotizaciones/Bonos"],
        "LETRAS": ["/Cotizaciones/Letras"],
        "ON": ["/Cotizaciones/ObligacionesNegociables", "/Cotizaciones/ON"],
        "OPCIONES": ["/Cotizaciones/Opciones"],
        "FUTUROS": ["/Cotizaciones/Futuros"],
        "ETF": ["/Cotizaciones/ETFs", "/Cotizaciones/ETF"],
        "FCI": ["/Cotizaciones/FCIs", "/Cotizaciones/FCI"],
        "INDICES": ["/Cotizaciones/Indices"],
        "LICITACIONES": ["/Research/Calendario"],
    }


def collect(credentials_json: str) -> dict:
    raise RuntimeError("POROTA_PPI_HISTORICAL_ENTRYPOINT_RETIRED")


def main() -> int:
    # Deny before stdin or provider/session initialization. Do not report
    # historical receipt readiness or claim any observed runtime state.
    print("POROTA_PPI_HISTORICAL_ENTRYPOINT=RETIRED|automatic_go=NO")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
