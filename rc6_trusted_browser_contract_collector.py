#!/usr/bin/env python3
"""RC6 authenticated trusted-device PPI Contract Evidence collector.
Retired CLI under current IOL REST policy. This historical contract describes
archived receipts only; parser helpers do not authorize browser acquisition.

Safety contract:
- existing trusted Chrome profile only; never accepts username/password/OTP;
- V3: third-party mutations abort silently; known first-party telemetry aborts; every other PPI mutation aborts + fail-closes;
- never fills quantity/price and never clicks an order/confirmation control;
- persists only sanitized endpoint evidence and route metadata;
- has no broker/order imports.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from rc6_ppi_contract_normalizer import instrumentos_operables, option_underlyings, bond_technical

TRADING = "https://trading.portfoliopersonal.com"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
TARGETS = ("InstrumentosOperables", "CaucionesOperables", "ConfiguracionOperatoriaSimplificada",
           "SubyacenteOpciones", "DatosTecnicos")
ROUTES = {
    'CONTRACT_EVIDENCE_DYNAMIC': [
        '/Cotizaciones/Bonos',
    ],
    'CONTRACT_EVIDENCE_CAUCIONES': [
        '/Cotizaciones/Cauciones',
    ],
    'CONTRACT_EVIDENCE_AUCTIONS': [
        '/Cotizaciones/Licitaciones',
    ],
    'CONTRACT_EVIDENCE_DERIVATIVES': [
        '/Cotizaciones/Opciones',
        '/Cotizaciones/Futuros',
    ],
    'CONTRACT_EVIDENCE_STATIC': [
        '/Cotizaciones/Acciones',
        '/Cotizaciones/Cedears',
        '/Cotizaciones/Bonos',
        '/Cotizaciones/Letras',
        '/Cotizaciones/Ons',
        '/Cotizaciones/FCIs',
    ],
    'CONTRACT_EVIDENCE_FULL_BROWSER': [
        '/Cotizaciones/FCIs',
        '/Cotizaciones/FCIsExterior',
        '/Cotizaciones/Acciones',
        '/Cotizaciones/AccionesUSA',
        '/Cotizaciones/Bonos',
        '/Cotizaciones/Cauciones',
        '/Cotizaciones/Cedears',
        '/Cotizaciones/ETFs',
        '/Cotizaciones/Futuros',
        '/Cotizaciones/Letras',
        '/Cotizaciones/Licitaciones',
        '/Cotizaciones/Ons',
        '/Cotizaciones/Opciones',
        '/Cotizaciones/Indices',
        '/Cotizaciones/Monedas',
        '/Cotizaciones/Tasas',
    ],
}

DROP_KEY_PARTS = ("cuenta","account","saldo","tenencia","disponible","comitente","cliente","documento","dni","cuit",
                  "email","mail","telefono","phone","token","password","passwd","cookie","authorization","secret","session",
                  "usuario","username","user_id")
SAFE_KEY_PARTS = ("ticker","simbolo","símbolo","especie","descripcion","descripción","instrumento","moneda","currency","plazo",
                  "dia","día","venc","tasa","tna","minimo","mínimo","minimum","maximo","máximo","maximum","multiplo","múltiplo",
                  "step","comision","comisión","porcentaje","derecho","mercado","market","settlement","liquidacion","liquidación",
                  "fecha","nominal","lamina","lámina","cutoff","rescate","itemid","instrumentoid","plazoid","monedaid",
                  "cantidaddecimales","cantidaddecimalesprecio","operablesubasta")



def assert_safe_route_catalog():
    """Fail closed if an execution/order page is ever reintroduced."""
    for job, routes in ROUTES.items():
        if not routes:
            raise RuntimeError("CONTRACT_EVIDENCE_EMPTY_ROUTE_JOB:" + job)
        for route in routes:
            if not str(route).startswith("/Cotizaciones/"):
                raise RuntimeError("CONTRACT_EVIDENCE_UNSAFE_ROUTE:" + str(route))


def clean_url(url):
    u = urlsplit(str(url))
    return f"{u.scheme}://{u.netloc}{u.path}"


def key_ok(key):
    s = str(key).lower().replace("-", "_")
    if any(x in s for x in DROP_KEY_PARTS) or s == "id":
        return False
    return any(x in s for x in SAFE_KEY_PARTS)


def safe_value(v, depth=0):
    if depth > 4:
        return None
    if isinstance(v, dict):
        out = {}
        for k, nested in v.items():
            if key_ok(k):
                sv = safe_value(nested, depth + 1)
                if sv not in (None, "", [], {}):
                    out[str(k)] = sv
            elif isinstance(nested, (dict, list)):
                sv = safe_value(nested, depth + 1)
                if sv not in (None, "", [], {}):
                    out[str(k)] = sv
        return out
    if isinstance(v, list):
        return [x for x in (safe_value(x, depth + 1) for x in v[:500]) if x not in (None, "", [], {})][:500]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)[:300]


def payload_rows(payload):
    x = payload.get("payload") if isinstance(payload, dict) else payload
    for _ in range(4):
        if isinstance(x, dict) and "payload" in x:
            x = x.get("payload")
        else:
            break
    if isinstance(x, list):
        raw = x
    elif isinstance(x, dict):
        lists = [v for v in x.values() if isinstance(v, list)]
        raw = max(lists, key=len) if lists else [x]
    else:
        raw = []
    out = []
    for row in raw[:1000]:
        if not isinstance(row, dict):
            continue
        sanitized = safe_value(row)
        if isinstance(sanitized, dict) and sanitized:
            out.append(sanitized)
    return out


def schema_shape(payload):
    if isinstance(payload, dict):
        return {"type":"object","keys":sorted(str(k) for k in payload.keys() if not any(x in str(k).lower() for x in DROP_KEY_PARTS))[:80]}
    if isinstance(payload, list):
        return {"type":"array","count":len(payload),"first_keys":sorted(str(k) for k in payload[0].keys())[:80] if payload and isinstance(payload[0],dict) else []}
    return {"type":type(payload).__name__}


def sanitize_endpoint(url, payload):
    if "InstrumentosOperables" in url:
        return {"kind":"InstrumentosOperables","rows":instrumentos_operables(payload)}
    if "SubyacenteOpciones" in url:
        return {"kind":"SubyacenteOpciones","rows":option_underlyings(payload)}
    if "DatosTecnicos" in url:
        return {"kind":"DatosTecnicos","row":bond_technical(payload)}
    if "CaucionesOperables" in url:
        return {"kind":"CaucionesOperables","rows":payload_rows(payload),"schema":schema_shape(payload)}
    if "ConfiguracionOperatoriaSimplificada" in url:
        return {"kind":"SCHEMA_ONLY","schema":schema_shape(payload)}
    return None


def main() -> int:
    # Retired source CLI; original browser implementation is preserved at
    # Git SHA 9c763a93659d5dd8e11d33af1f7f40ca71ae5251. Parsing helpers are retained for archived evidence.
    # Deny before inspecting a profile, output path or invoking Playwright.
    print("POROTA_PPI_HISTORICAL_ENTRYPOINT=RETIRED|automatic_go=NO")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
