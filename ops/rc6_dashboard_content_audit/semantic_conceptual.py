"""Label/CTA/exact-key witnesses from one rendered surface, not SQL proof.

Raw keys, URLs and text remain in process; only booleans, counts and bounded
scope labels are emitted. Empty, unspecified or reference-only rows do not
become verified instrument results.
"""
import json
from collections import Counter
from urllib.parse import parse_qs, urlsplit

CONCEPTUAL_COMPARISONS = {
    "/instrumentos/contrato": ("CONTRACT_SELECTION_SCOPE", "CONTRACT_CONDITIONS_NOT_ENTRY_AUTHORITY"),
    "/instrumentos/evidencia": ("EVIDENCE_SELECTION_SCOPE", "RECEIPT_INTEGRITY_NOT_ENTRY_AUTHORITY"),
    "/analitica/historico": ("HISTORY_MARKET_SETTLEMENT_COLUMNS", "VISIBLE_EXACT_SERIES_LINK_AND_DIALOG_KEYS"),
    "/analitica/anual": ("VISIBLE_EXACT_SERIES_LINK_AND_DIALOG_KEYS",),
    "/trading/renta-fija": ("ALL_THREE_FIXED_INCOME_SHADOW_LINKS",),
    "/trading?inversion=cartera": ("SHARED_EQUITY_AND_DERIVATIVES_DESK_LABELS", "FAMILY_SPECIFIC_MOTOR_LINKS"),
    "/trading?inversion=cartera&family=FCI": ("SHARED_EQUITY_AND_DERIVATIVES_DESK_LABELS", "FAMILY_SPECIFIC_MOTOR_LINKS"),
}


def _query(href, path):
    link = urlsplit(href)
    if link.path != path or link.netloc or link.scheme:
        return None
    query = parse_qs(link.query, keep_blank_values=True)
    if any(len(v) != 1 for v in query.values()):
        return None
    return {k: v[0] for k, v in query.items()}


def _known(value):
    if not isinstance(value, str) or not value.strip():
        return False
    token = value.strip().upper()
    return (not token.startswith(("UNKNOWN", "NO_VERIFICADO", "NO VERIFICADO", "UNVERIFIED"))
            and token not in {"N/A", "N/D", "NULL", "NONE", "SIN_DATO", "UNREPORTED", "DESCONOCIDO"}
            and "SIN ACREDITAR" not in token)


def _identity(value):
    try:
        key = json.loads(value)
    except (TypeError, ValueError, RecursionError):
        return None
    return tuple(key) if isinstance(key, list) and len(key) == 5 and all(isinstance(x, str) and x.strip() for x in key) else None


def _series_link(href):
    query = _query(href, "/analitica/anual")
    if query is None or set(query) != {"identity", "price_basis", "adjustment_basis"}:
        return None
    identity = _identity(query["identity"])
    if identity is None or not query["price_basis"].strip() or not query["adjustment_basis"].strip():
        return None
    return (*identity, query["price_basis"], query["adjustment_basis"])


def _history(path, surface, dialogs, checks):
    history = path == "/analitica/historico"
    labels = ("Ticker", "Familia", "Mercado", "Moneda",
              "Plazo de liquidación" if history else "Liquidación",
              "Base de precio" if history else "Base", "Ajuste")
    rows = [d for d in dialogs if "Ticker" in d]
    checks["table_scope"] = surface["title"] == ("Cobertura de series históricas" if history else "Seleccionar serie anual")
    if history:
        checks["identity_columns"] = {"Ticker", "Familia", "Mercado", "Moneda", "Plazo de liquidación"} <= set(surface["columns"])
    checks["identity_in_each_opened_detail"] = len(rows) == surface["rows"] and all(
        set(labels) <= set(row) for row in rows)
    dialog_keys = [tuple(row.get(label) for label in labels) for row in rows]
    link_keys = [_series_link(href) for _, href in surface["series_links"]]
    checks["valid_exact_series_link_syntax"] = all(k is not None for k in link_keys)
    known_links = Counter(k for k in link_keys if k is not None and all(_known(v) for v in k))
    known_dialogs = Counter(k for k in dialog_keys if all(_known(v) for v in k))
    checks["exact_visible_link_detail_key_parity"] = known_links == known_dialogs and all(n == 1 for n in known_dialogs.values())
    return {"visible_keys_compared": sum(known_links.values()), "opened_dialog_rows": len(rows),
            "reference_or_unavailable_rows": len(rows) - sum(known_dialogs.values()),
            "sample_state": "VISIBLE_CROSS_REFERENCE" if known_links else "NO_EXACT_VISIBLE_SAMPLE"}


def conceptual_text(path, body, surface, dialogs):
    checks = {}
    body = " ".join(body.split())
    result = {"independent_source_verified": False, "sample_state": "VISIBLE_STRUCTURE_ONLY"}
    if path in ("/analitica/historico", "/analitica/anual"):
        result.update(_history(path, surface, dialogs, checks))
    elif path in ("/instrumentos/contrato", "/instrumentos/evidencia"):
        contract = path.endswith("/contrato")
        checks["distinct_business_title"] = surface["title"] == (
            "Condiciones del contrato por fuente" if contract else "Evidencia por fuente y versión")
        if surface["choose"]:
            checks["explicit_identity_selection_purpose"] = (
                "sus condiciones contractuales por fuente" if contract else "la procedencia, versión y validación de sus recibos") in body
            result["sample_state"] = "NO_EXACT_CONTRACT_SELECTED"
        else:
            target = "/instrumentos/evidencia" if contract else "/instrumentos/contrato"
            links = [_query(href, target) for _, href in surface["contract_links"]]
            identities = [_identity(q.get("identity")) for q in links if q]
            selected = _identity(surface.get("selected_identity"))
            checks["exact_cross_link"] = selected is not None and identities == [selected]
            rows = [d for d in dialogs if "Fuente contractual" in d]
            # The link must preserve the requested full key even when no receipt
            # is published. Present rows can carry their own identity as well.
            labels = ("Ticker", "Familia", "Mercado", "Moneda", "Settlement")
            complete = [tuple(r.get(label) for label in labels) for r in rows]
            checks["known_receipt_identity_matches_selection"] = all(
                k == selected for k in complete if all(_known(v) for v in k))
            checks["distinct_actual_receipt_fields"] = len(rows) == surface["rows"] and all(
                ("Datos del recibo contractual" in r and "Hash de evidencia" not in r and "Fecha de la versión del documento" in r)
                if contract else ("Validación del recibo" in r and "Hash de evidencia" in r
                                  and "Autoridad de entrada" in r and "Datos del recibo contractual" not in r)
                for r in rows)
            checks["receipt_not_entry_authority"] = ("sin convertirlos en autorización de entrada" if contract
                else "No acredita por sí sola aptitud operativa") in body
            result["sample_state"] = "VISIBLE_RECEIPT_FIELDS" if rows else "NO_VISIBLE_RECEIPT_SAMPLE"
            result["opened_receipt_rows"] = len(rows)
    elif path == "/trading/renta-fija":
        from rc6_trader_dashboard.family_execution import FAMILY_NAMES
        actual = []
        for label, href in surface["model_links"]:
            q = _query(href, "/trading")
            family = q.get("family") if q and set(q) == {"family_view", "family"} and q["family_view"] == "motores" else None
            actual.append((family, label))
        checks["exact_three_fixed_income_model_links"] = Counter(actual) == Counter(
            (family, "Resultados SHADOW de " + FAMILY_NAMES[family]) for family in ("BONOS", "LETRAS", "OBLIGACIONES"))
    elif path.startswith("/trading?inversion=cartera"):
        cards = surface["family_cards"]
        for families, target, label in (
            (("ACCIONES", "CEDEARS", "ETFS"), "/trading/equity-spot", "Mesa Equity Spot · acciones, CEDEARs y ETF"),
            (("FUTUROS", "OPCIONES"), "/trading/derivados", "Mesa de derivados · futuros y opciones"),
        ):
            for family in families:
                checks["shared_desk_" + family] = [(l, h) for l, h in cards.get(family, ())
                    if urlsplit(h).path == target] == [(label, target)]
        for family in ("BONOS", "LETRAS", "OBLIGACIONES", "CAUCIONES", "FCI"):
            candidates = [(label, _query(h, "/trading")) for label, h in cards.get(family, ())]
            checks["family_motor_" + family] = sum(label.startswith("Motor de ") and q ==
                {"family_view": "motores", "family": family} for label, q in candidates) == 1
        checks["scope_disclaimer"] = "agrupan varias familias, sin un filtro oculto" in body
    else:
        raise ValueError("CONCEPTUAL_SCOPE_UNMAPPED")
    result.update(matched=all(checks.values()), checks=checks)
    return result


def conceptual_navigation_scope(root, item, path):
    from semantic_compare import dialog_fields
    surface = root.evaluate("""n => {
      const table=n.querySelector('#main-table'), links=e=>[...e.querySelectorAll('a[href]')]
        .map(a=>[a.textContent.trim(),a.getAttribute('href')]);
      return {title:table?.querySelector('caption')?.textContent.trim()||'',
        columns:[...(table?.querySelectorAll('thead th')||[])].map(e=>e.textContent.trim()),
        rows:table?.querySelectorAll('tr[data-row]').length||0,
        selected_identity:new URL(window.location.href).searchParams.get('identity'),
        choose:[...n.querySelectorAll("a[href='/instrumentos']")].some(a=>a.textContent.trim()==='Elegir instrumento'),
        series_links:links(n).filter(([,h])=>h.startsWith('/analitica/anual?identity=')),
        contract_links:links(n).filter(([l,h])=>h.startsWith('/instrumentos/evidencia?identity=')||h.startsWith('/instrumentos/contrato?identity=')),
        model_links:[...n.querySelectorAll('nav[aria-label="Motores SHADOW"] a[href]')].map(a=>[a.textContent.trim(),a.getAttribute('href')]),
        family_cards:Object.fromEntries([...n.querySelectorAll('#investment-families [id^="invest-"]')].map(c=>[c.id.slice(7),links(c)]))};
    }""")
    return conceptual_text(path, item["surface"]["text"], surface, dialog_fields(item))
