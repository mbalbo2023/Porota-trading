"""An exact identity drill-down; source evidence stays independently attributed."""
from .components import CHOOSE_INSTRUMENT, definition_list, detail, fields, instrument_search, notice
from .datasets import contracts, instrument_market
from .view_common import render_table, CATALOG, catalog_detail
from .views_trading import family_detail_fields as family_fields, published_family_detail


def render(p, destination, tab):
    iol_profile = getattr(p, "market_provider", "PPI") == "IOL_REST"
    if tab in {"buscador", "ficha"}:
        page = p.catalog()
        if tab == "ficha" and p.filters.get("identity") and len(page.rows) == 1:
            row = page.rows[0]
            return (notice("La admisión PAPER se decide en rueda con los datos de mercado, el contrato, la estrategia, la sesión y el riesgo de esta identidad.")
                    + "<section class='panel'><h2>Identidad canónica</h2>" + definition_list(row, (*CATALOG, *fields("catalog_reason|Motivo de aptitud")))
                    + detail(row, (*catalog_detail(row), *published_family_detail(row)), "instrumento-ficha", 1)
                    + "</section>")
        selector = instrument_search(p.filters.get("q", "")) if tab == "buscador" else CHOOSE_INSTRUMENT
        return selector + render_table(p, destination, tab, page, "Identidades del catálogo", CATALOG, catalog_detail,
                            evidence=False,
                            note="La identidad reúne ticker, familia, mercado, moneda y plazo. La aptitud proviene de la evaluación de catálogo y su motivo aparece en el detalle. " +
                            ("Las identidades históricas conservan su fuente original." if iol_profile else "Complementos no reemplazan la identidad PPI."))
    if tab == "mercado":
        return render_table(p, destination, tab, instrument_market(p), "Mercado & Liquidez · identidad exacta",
                            fields("symbol|Ticker;last|Último|money;freshness|Freshness|status;bid|Bid|money;ask|Ask|money"),
                            fields("observation_purpose|Uso de la observación;bid_size|Bid depth|number;ask_size|Ask depth|number;spread|Spread;book_freshness|Frescura book (120s)|status;trade_freshness|Frescura trade (120s)|status;receipt_freshness|Frescura recepción (120s)|status;trade_at|Último negocio|time;provider_clock|Reloj provider|time;receipt_clock|Reloj captura|time;historical_activity|Actividad histórica;source|Fuente"),
                            note="Seleccioná una identidad completa desde el listado. El reloj de captura no reemplaza el reloj del proveedor.")
    page = contracts(p)
    title = "Contrato" if tab == "contrato" else "Evidencia por fuente"
    if page.reason == "SELECT_EXACT_IDENTITY_FOR_CONTRACT":
        return CHOOSE_INSTRUMENT + render_table(
            p, destination, tab, page, title, CATALOG, catalog_detail, evidence=False,
            note="Elegí una identidad del catálogo para consultar sus recibos de contrato por fuente.")
    columns = fields("symbol|Ticker;source_class|Fuente contractual;state|Evidencia|status;observed_at|Observado|datetime")
    detail_fields = fields("contract|Datos del recibo contractual;evidence_hash|Hash de evidencia;"
                           "snapshot_id|Identificador del recibo;receipt_validation|Validación del recibo;freshness|Vigencia|status")
    return render_table(p, destination, tab, page, title, columns,
                        lambda row: (*published_family_detail(row), *detail_fields), evidence=False,
                        note=("IOL REST es la fuente operativa. Los datos de PPI conservan su procedencia histórica. " if iol_profile else
                              "PPI es la fuente primaria e IOL aporta referencia complementaria. ") +
                            "Cada evidencia conserva su fuente y reloj. Seleccioná una identidad exacta para consultar el contrato.")
