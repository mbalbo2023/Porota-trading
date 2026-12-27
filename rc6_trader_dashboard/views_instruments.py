"""An exact identity drill-down; source evidence stays independently attributed."""
from urllib.parse import urlencode

from .components import CHOOSE_INSTRUMENT, Field, definition_list, detail, e, fields, instrument_search, notice, sanitized
from .datasets import contracts, instrument_market
from .catalog_controls import CATALOG_CLOCK_NOTE
from .view_common import render_table, catalog_detail as base_catalog_detail
from .views_trading import (TRADING_CATALOG as BASE_CATALOG, TRADING_CATALOG_DETAIL, prepare_catalog,
                            family_detail_fields as family_fields, published_family_detail)


# This is a presentation alias only. The complete five-key identity, the
# projected metadata and immutable contract evidence remain unchanged.
CATALOG = tuple(Field(field.key, "Plazo de liquidación", field.kind)
                if field.key == "settlement" else field for field in BASE_CATALOG)

_CATALOG_FACT_LABELS = {
    "expiry": "Vencimiento del contrato", "maturity": "Fecha de vencimiento",
    "minimum": "Mínimo", "multiplier": "Multiplicador",
    "rate": "Tasa publicada", "right": "Derecho de opción",
    "step": "Incremento", "tenor": "Plazo del contrato",
    "cash_multiplier": "Multiplicador monetario", "quantity_step": "Incremento de cantidad",
    "principal_step": "Incremento de principal", "minimum_quantity": "Cantidad mínima",
    "minimum_principal": "Principal mínimo", "subscription_min": "Suscripción mínima",
    "maturity_at": "Fecha y hora de vencimiento", "maturity_date": "Fecha de vencimiento publicada",
    "expires_at": "Fecha y hora de expiración", "expiry_at": "Expiración publicada",
    "option_right": "Derecho de opción publicado", "put_call": "Tipo de opción",
    "annual_rate_fraction": "Tasa anual (fracción)", "term_days": "Plazo (días)",
    "strike": "Precio de ejercicio", "underlying": "Subyacente", "currency": "Moneda",
    "market": "Mercado", "ticker": "Ticker", "type": "Tipo",
    "nominal_unit": "Unidad nominal", "price_convention": "Convención de precio",
    "coupon": "Cupón", "cashflows": "Flujos", "yield": "Rendimiento publicado",
    "duration": "Duración", "parity": "Paridad", "accrued": "Devengado",
    "cedear_ratio": "Ratio CEDEAR", "description": "Descripción publicada",
    "source": "Fuente de origen", "_discovery_source": "Procedencia original",
    "strategy_route": "Ruta publicada", "settlement": "Plazo de liquidación",
}


def _catalog_metadata_fields(row):
    """Readable, bounded view of the existing published data; never a new receipt."""
    source = row.get("metadata")
    if not isinstance(source, dict) or not source:
        return ()
    displayed = []
    missing = []
    omitted = False
    limit = 64
    # Visibility is bounded independently from receipt retention. Do not
    # expand an oversized provider field into an arbitrarily large page.
    character_limit = 8192
    characters = 0

    def add(label, value):
        nonlocal omitted, characters
        if value == "[REDACTED]":
            label = "Campo sensible redactado"
        if len(displayed) + len(missing) >= limit:
            omitted = True
            return
        # Avoid treating a partial provider value or key as a complete fact.
        if len(label) > 160:
            omitted = True
            return
        if not isinstance(value, (dict, list)):
            size = len(label) + len(str(value))
            if characters + size > character_limit:
                omitted = True
                return
            characters += size
        if value is None or value == "":
            missing.append(label)
        elif isinstance(value, dict):
            if not value:
                displayed.append((label, "Estructura publicada sin campos"))
            for key, member in value.items():
                add(label + " · " + _CATALOG_FACT_LABELS.get(key, key), member)
        elif isinstance(value, list):
            if not value:
                displayed.append((label, "Lista publicada sin elementos"))
            for index, member in enumerate(value, 1):
                add(f"{label} · {index}", member)
        else:
            displayed.append((label, value))

    for key, value in sanitized(source).items():
        label = _CATALOG_FACT_LABELS.get(key, key)
        add(label, value)
    result = []
    for index, (label, value) in enumerate(displayed):
        key = f"_catalog_display_fact_{index}"
        row[key] = value
        result.append(Field(key, "Ficha · " + label))
    if missing:
        row["_catalog_display_missing"] = " · ".join(missing)
        result.append(Field("_catalog_display_missing", "Campos sin dato publicado en la ficha"))
    if omitted:
        row["_catalog_display_limit"] = ("La vista resume hasta 64 campos y 8.192 caracteres; el registro original de catálogo "
                                         "permanece sin cambios. Consultá la evidencia contractual por fuente.")
        result.append(Field("_catalog_display_limit", "Límite de presentación"))
    return tuple(result)


def catalog_detail(row):
    result = []
    for field in (*TRADING_CATALOG_DETAIL[:2], *base_catalog_detail(row)):
        if field.key == "metadata":
            result.extend(_catalog_metadata_fields(row))
        elif field.key == "status" and row.get("status") == "AVAILABLE":
            row["_catalog_inventory_state_display"] = "Disponible (AVAILABLE)"
            result.append(Field("_catalog_inventory_state_display", field.label))
        elif field.key == "capability" and row.get("capability") == "EQUITY":
            row["_catalog_capability_display"] = "Renta variable (EQUITY)"
            result.append(Field("_catalog_capability_display", field.label))
        else:
            result.append(field)
    return tuple(result)


def _market_detail(row):
    fields_to_show = fields("observation_purpose|Uso de la observación;bid_size|Profundidad compra|number;"
                            "ask_size|Profundidad venta|number;spread|Diferencia entre puntas;"
                            "book_freshness|Vigencia del libro|status;trade_freshness|Vigencia del negocio|status;"
                            "receipt_freshness|Vigencia de la recepción|status;trade_at|Último negocio|time;"
                            "provider_clock|Hora de la muestra de libro|time;receipt_clock|Recepción del libro|time;"
                            "historical_activity|Actividad histórica;source|Fuente")
    if row.get("trade_source"):
        fields_to_show += fields("trade_source|Fuente del negocio;trade_receipt_at|Recepción del negocio|time")
    if row.get("book_clock_basis"):
        fields_to_show += fields("book_clock_basis|Origen de la hora del libro")
    if row.get("quote_context"):
        fields_to_show = tuple(f for f in fields_to_show if f.key not in
                               {"book_freshness", "trade_freshness", "receipt_freshness"})
    return fields_to_show


def render(p, destination, tab):
    iol_profile = getattr(p, "market_provider", None) == "IOL_REST"
    if tab in {"buscador", "ficha"}:
        page = prepare_catalog(p.catalog())
        if tab == "ficha" and p.filters.get("identity") and len(page.rows) == 1:
            row = page.rows[0]
            return (notice(CATALOG_CLOCK_NOTE + " La admisión PAPER se decide en rueda con los datos de mercado, el contrato, la estrategia, la sesión y el riesgo de esta identidad.")
                    + "<section class='panel'><h2>Identidad canónica</h2>" + definition_list(row, (*CATALOG, *fields("catalog_reason|Motivo de aptitud")))
                    + detail(row, (*catalog_detail(row), *published_family_detail(row)), "instrumento-ficha", 1)
                    + "</section>")
        selector = instrument_search(p.filters.get("q", "")) if tab == "buscador" else CHOOSE_INSTRUMENT
        return selector + render_table(p, destination, tab, page, "Identidades del catálogo", CATALOG, catalog_detail,
                            evidence=False,
                            note="La identidad reúne ticker, familia, mercado, moneda y plazo. " + CATALOG_CLOCK_NOTE + " " +
                            ("Las identidades históricas conservan su fuente original." if iol_profile else "Fuente operativa no acreditada; el registro de origen no acredita admisión PAPER."))
    if tab == "mercado":
        market = instrument_market(p)
        kind = "quote_context|Alcance" if any(row.get("quote_context") for row in market.rows) else "freshness|Vigencia del libro|status"
        return render_table(p, destination, tab, market, "Mercado & Liquidez · identidad exacta",
                            fields(f"symbol|Ticker;last|Último|money;{kind};bid|Bid|money;ask|Ask|money"),
                            _market_detail,
                            evidence=False,
                            note="Seleccioná una identidad completa desde el listado. Cada hora conserva el origen de su lectura.")
    page = contracts(p)
    contract_view = tab == "contrato"
    title = "Condiciones del contrato por fuente" if contract_view else "Evidencia por fuente y versión"
    if page.reason == "SELECT_EXACT_IDENTITY_FOR_CONTRACT":
        purpose = ("sus condiciones contractuales por fuente" if contract_view
                   else "la procedencia, versión y validación de sus recibos")
        return CHOOSE_INSTRUMENT + render_table(
            p, destination, tab, prepare_catalog(page), title, CATALOG, catalog_detail, evidence=False,
            note="Elegí una identidad del catálogo para consultar " + purpose + ".")
    clocks = fields("snapshot_at|Fecha de la versión del documento|datetime")
    if any(row.get("effective_at") for row in page.rows):
        clocks += fields("effective_at|Fecha de efecto|datetime")
    provenance = ("IOL REST es la fuente operativa. Las fuentes históricas conservan su procedencia original. " if iol_profile else
                  "Fuente operativa no acreditada; los documentos de origen no acreditan admisión PAPER. ")
    # Keep the exact same identity, but separate contractual conditions from
    # receipt integrity: a valid digest is not operational entry authority.
    target = "evidencia" if contract_view else "contrato"
    link_label = "Ver procedencia y validación de los recibos" if contract_view else "Ver condiciones del contrato"
    query = urlencode({"identity": p.filters["identity"]})
    link = f"<p><a class='button' href='/instrumentos/{target}?{e(query)}'>{link_label}</a></p>"
    if contract_view:
        columns = fields("symbol|Ticker;source_class|Fuente contractual;state|Estado en el documento;observed_at|Última observación|datetime")
        detail_fields = (*fields("contract|Datos del recibo contractual"), *clocks)
        return link + render_table(p, destination, tab, page, title, columns,
                            lambda row: (*published_family_detail(row), *detail_fields), evidence=False,
                            note=provenance + "Se muestran los campos publicados en documentos cuya integridad y fechas concilian, "
                                 "sin convertirlos en autorización de entrada. La vigencia del mercado se evalúa aparte.")
    columns = fields("symbol|Ticker;source_class|Fuente contractual;observed_at|Última observación|datetime;"
                     "receipt_validation|Validación del recibo")
    detail_fields = (*fields("evidence_hash|Hash de evidencia;snapshot_id|Identificador del recibo;"
                             "reason|Código de validación;entry_authority|Autoridad de entrada"), *clocks)
    return link + render_table(p, destination, tab, page, title, columns, detail_fields, evidence=False,
                        note=provenance + "La validación coteja el contenido del recibo, su hash y sus fechas. "
                             "No acredita por sí sola aptitud operativa, vigencia de mercado ni una entrada PAPER.")
