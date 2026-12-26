"""An exact identity drill-down; source evidence stays independently attributed."""
from urllib.parse import urlencode

from .components import CHOOSE_INSTRUMENT, definition_list, detail, e, fields, instrument_search, notice
from .datasets import contracts, instrument_market
from .catalog_controls import CATALOG_CLOCK_NOTE
from .view_common import render_table, catalog_detail as base_catalog_detail
from .views_trading import (TRADING_CATALOG as CATALOG, TRADING_CATALOG_DETAIL, prepare_catalog,
                            family_detail_fields as family_fields, published_family_detail)


def catalog_detail(row):
    return (*TRADING_CATALOG_DETAIL[:2], *base_catalog_detail(row))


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
    iol_profile = getattr(p, "market_provider", "PPI") == "IOL_REST"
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
                            ("Las identidades históricas conservan su fuente original." if iol_profile else "Complementos no reemplazan la identidad PPI."))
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
                  "PPI es la fuente primaria e IOL aporta referencia complementaria. ")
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
