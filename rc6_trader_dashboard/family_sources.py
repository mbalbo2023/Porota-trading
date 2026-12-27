"""Read-only, dated source records for the ten families. Never used by admission."""
from functools import lru_cache
from urllib.parse import urlencode

from rc6_cafci_fci_reference import dated_iol_fund_comparison
from rc6_multisource_discovery import (
    FAMILY_SOURCE_RECORD as RECORD, FAMILY_SOURCE_RECORD_SHA256 as RECORD_SHA256,
    dated_family_source_record,
)

from .components import clock_text, e, notice, pager
from .paper_evidence import NO_SIGNAL_BUDGET
from .projection import Page


RECORD_URL = ("https://github.com/mbalbo2023/Porota-trading/blob/"
              "ef1fb80a378b937119ee351c303d20261e223ce8/docs/audit/RC6_FAMILY_SOURCES_2026-12-04.json")
FCI_COMPARISON_URL = ("https://github.com/mbalbo2023/Porota-trading/blob/"
                      "deploy/rc6-pr69-isolated-20260915/docs/audit/RC6_FCI_IOL_CAFCI_2026-12-05.json")
FAMILIES = {"ACCIONES": "Acciones", "CEDEARS": "CEDEARs", "BONOS": "Bonos", "LETRAS": "Letras",
            "OBLIGACIONES": "Obligaciones negociables", "ETFS": "ETFs", "OPCIONES": "Opciones",
            "FUTUROS": "Futuros", "CAUCIONES": "Cauciones", "FCI": "FCI"}
CONDITIONS = {
    "BASELINE_SCORE_THRESHOLD": "puntaje mínimo de entrada",
    "SIGNAL_EVENT_SPAN_INSUFFICIENT": "duración de la ventana de señal",
    "PATRIMONIAL_ADMISSION_REJECTED": "disponibilidad de capital y riesgo",
    "TRADE_STALE": "vigencia del último negocio",
    **dict.fromkeys(NO_SIGNAL_BUDGET, "observación sin presupuesto de señal"),
    "CEDEAR_UNDERLYING_US_PREOPEN": "apertura del mercado del subyacente",
    "SIGNAL_WARMUP": "muestras para completar la señal",
    "FI_EVIDENCE_RELEASE_PIN_MISSING": "vinculación de la evidencia con la versión desplegada",
    "IOL_NATIVE_PRICE_AND_DEPTH_POLICY": "convención nativa de precio y profundidad de IOL",
    "INDEPENDENT_OOS_VALIDATION_PER_IDENTITY": "validación independiente fuera de muestra por instrumento",
    "EXACT_PROVIDER_IDENTITY_IN_PAPER_CATALOG": "identidad exacta del proveedor en el catálogo PAPER",
    "NATIVE_REDEMPTION_EVIDENCE": "evidencia del pago al vencimiento",
    "IOL_ETF_EXECUTION_TARIFF_UNVERIFIED": "comisión específica de ejecución de MERV",
    "CURRENT_EXACT_PPI_IDENTITY": "identidad exacta de origen PPI exigida en aquel corte histórico",
    "CURRENT_EXACT_UNDERLYING": "subyacente vigente de la serie",
    "SERIES_ADJUSTMENTS_AND_CONTRACT": "ajustes y términos de cada serie",
    "EXACT_CONTEMPORANEOUS_QUOTE": "cotización contemporánea de la serie y el plazo",
    "IOL_A3_MARKET_UNVERIFIED": "fuente intradiaria y libro A3 sin integrar al motor IOL",
    "IOL_FUTURES_BOOK_UNVERIFIED": "libro intradiario A3 del contrato sin acreditar en ese corte",
    "A3_NATIVE_BOOK_AND_DYNAMIC_MARGIN": "libro nativo A3 y margen vigente",
    "CAUCION_REPO_BOOK_AUTHORITY_MISSING": "fuente autorizada del libro de cauciones",
    "IOL_REPO_BOOK_CLOCK_UNVERIFIED": "hora del libro de cauciones",
    "FRESH_COLOCADORA_RATE_AND_AMOUNT": "tasa y monto vigentes de la colocadora",
    "EXACT_EXECUTION_COST": "costo de ejecución",
    "IOL_TO_CAFCI_EXACT_BROKER_CLASS_BINDING": "correspondencia exacta entre la clase de IOL y la de CAFCI",
    "FCI_RUNTIME_SOURCE_CALENDAR_NOT_AUTHENTICATED": "calendario operativo autenticado",
    "ATTESTED_SUBSCRIPTION_AND_REDEMPTION_SETTLEMENT": "liquidación de suscripción y rescate acreditada para la cuenta",
}


@lru_cache(maxsize=1)
def _record():
    data = dated_family_source_record(RECORD, RECORD_SHA256)
    if set(data["families"]) != FAMILIES.keys():
        raise ValueError("FAMILY_SOURCE_RECORD_INVALID")
    return data


def _quote(identity, quote):
    symbol, _, venue, currency, term = identity
    return (f"{symbol} · {term}", f"{venue} · {currency} · {quote['display_units_per_lot']} por lote. "
            f"Libro con {quote['bid_levels']} niveles de compra y {quote['ask_levels']} de venta. "
            f"Último negocio {clock_text(quote['trade_at'])}.",
            "IOL informó las puntas sin publicar la hora nativa del libro.")


def _cedears(data):
    programs = data["programs"]
    issuer = {row[0]: row for row in programs["issuer_exact_symbol_matches"]}
    for symbol, market, ratio in programs["venue_exact_symbol_matches"]:
        detail = "Listado de BYMA del " + programs["venue_listed_pdf_date"]
        links = [("BYMA", programs["venue_listed_pdf"])]
        if symbol in issuer:
            _, _, isin, underlying, underlying_isin, _ = issuer[symbol]
            detail += f" · Comafi · ISIN del CEDEAR {isin} · Subyacente {underlying} ({underlying_isin})"
            links.append(("Programa Comafi", programs["issuer_source"]))
        if symbol == data["variant_sample"][0]:
            name, observed, book = _quote(data["variant_sample"], data["quote"])
            detail += f" · Muestra IOL de {name}. {observed} {book}"
        yield symbol, f"{ratio} CEDEARs por subyacente · {market}", detail, links
    for symbol, item in programs["supplemented_exact_tickers"].items():
        url = item.get("venue_source") or item.get("issuer_notice") or item["issuer_source"]
        detail = (item.get("venue_document_conflict") or
                  ("Símbolo anterior " + item["previous_ticker"] if "previous_ticker" in item else
                   "Relación en el listado de BYMA del 16/09/2026."))
        yield symbol, f"{item['ratio']} CEDEARs por subyacente · {item['underlying_market']}", detail, [("Fuente del programa", url)]


def _references(family, data, receipt):
    if family == "ACCIONES":
        yield (*_quote(data["variant_sample"], data["quote"]), [("Recibo PAPER", receipt["url"])])
    elif family == "CEDEARS":
        yield from _cedears(data)
    elif "variants" in data:
        for item in data["variants"]:
            name, observed, detail = _quote(item["identity"], item["quote"])
            if "issuer_source" in item:
                observed += f" Vencimiento {item['issuer_maturity_date']}."
                if item.get("issuer_redemption_formula") == "USD_VNO_TIMES_BCRA_A3500_THIRD_BUSINESS_DAY_BEFORE_PAYMENT":
                    detail += " Según el emisor, paga en ARS al A3500 del tercer día hábil anterior y es cupón cero."
                flows = item.get("provider_calculated_flows_per_nominal", [])
                if flows:
                    detail += " Flujos indicativos por valor nominal según IOL · " + " · ".join(
                        f"{flow['payment_date']} {flow['amount']} {flow['currency']}" for flow in flows)
                elif item["one_nominal_simulation_available"]:
                    detail += " IOL devolvió la simulación por un valor nominal. El flujo indicativo no quedó conciliado."
                else:
                    detail += " El simulador de IOL no devolvió este instrumento."
                links = [("Emisor", item["issuer_source"])]
            else:
                links = [("Ficha de MERV", data["broker_product"]), ("Tarifario IOL", data["published_broker_tariffs"])]
            yield name, observed, detail, links
    elif family == "OPCIONES":
        ref = data["reference"]
        for symbol, underlying, right, strike, expiry, paired, bulletin in ref["series_observations"]:
            detail = ("Ambas puntas observadas en IOL." if paired else "Sin ambas puntas en la observación de IOL.")
            detail += f" Prima según BYMA {ref['venue_premium_settlement']}. Plazo informado por IOL {ref['provider_settlement_label']}."
            links = [("Reglas BYMA", ref["listing_and_clearing"])]
            if bulletin:
                links.append(("Aviso BYMA " + bulletin, ref["venue_series_listings"][bulletin]["url"]))
            else:
                detail += " La serie quedó sin cotejo con un aviso en este corte."
            yield symbol, f"{underlying} · {right} · ejercicio {strike} · vence {clock_text(expiry)}", detail, links
    elif family == "FUTUROS":
        contract = data["public_contract"]
        yield (contract["code"], f"{contract['market']} · nominal USD {contract['notional_usd']:,}".replace(",", "."),
               f"Moneda de cotización y liquidación {contract['quote_and_settlement_currency']}.",
               [("Contrato A3", contract["source"])])
    elif family == "CAUCIONES":
        for currency, terms in data["reference_terms"].items():
            for item in terms:
                rate = "Tasa sin publicar en IOL." if item["rate"] is None else f"Tasa publicada {item['rate']}."
                term = "día" if item["days"] == 1 else "días"
                yield (f"{currency} · {item['days']} {term}", f"Mínimo publicado {item['min_amount']} {currency}. {rate}",
                       "Vencimiento informado por IOL " + item["due_date"][:10],
                       [("Cauciones BYMA", data["venue"])])
    elif family == "FCI":
        ref = data["public_class_reference"]
        try:
            comparison = dated_iol_fund_comparison()
        except (OSError, KeyError, ValueError, TypeError):
            comparison = {}
        for item in ref["sample"]:
            yield (item["class_name"], f"CAFCI {item['cafci_class_id']} · CNV {item['cnv_fund_id']} · "
                   f"cuotaparte {item['nav_per_unit']} {item['currency_raw']} al {item['nav_effective_date']}",
                   f"Plazo declarado a CAFCI {item['settlement_days_reported']} días. La cuenta necesita su propio recibo de liquidación.",
                   [("Clase CAFCI", ref["official_class_page"])])
        for item in data["iol_catalog"]:
            detail = "Instrumento del catálogo de IOL."
            links = []
            match = comparison.get("funds", {}).get(item["asset"])
            if match and match["currency"] == item["currency"]:
                links = [("Conciliación IOL y CAFCI", FCI_COMPARISON_URL)]
                if match["status"] == "UNIQUE_NAV_MATCH":
                    detail = (f"Dos cierres coinciden con {match['class_name']} · CAFCI {match['cafci_class_id']} "
                              f"· CNV {match['cnv_fund_id']}. VCP {match['previous_nav']} el {comparison['previous_date']} "
                              f"y {match['nav']} el {comparison['report_date']}. Conocido el {clock_text(comparison['known_at'])}. "
                              "La acreditación de la cuenta y su plazo de rescate se verifican por separado.")
                elif match["status"] == "MISSING_BROKER_CLOSES":
                    detail = f"IOL no devolvió los dos cierres del {comparison['previous_date']} y {comparison['report_date']}."
            yield (item["asset"], f"{item['description']} · {item['currency']}", detail, links)


def _summary(family, data):
    if family == "ACCIONES":
        fills = data["fills_since_installation"]
        return f"{fills['ACCIONES/BUY']} compras y {fills['ACCIONES/SELL']} ventas PAPER desde la instalación."
    if family == "CEDEARS":
        return f"Relación de conversión de {data['programs']['verified_ratio_tickers']} símbolos observados en decisiones."
    if family == "OPCIONES":
        groups = data["reference"]["counts_by_underlying"].values()
        return (f"{sum(item['series'] for item in groups)} series de {len(groups)} subyacentes, "
                f"{sum(item['two_sided_observations'] for item in groups)} con ambas puntas y "
                f"{sum(item['byma_listings_crosschecked'] for item in groups)} cotejadas con avisos de BYMA.")
    if family == "FCI":
        ref = data["public_class_reference"]
        return (f"{ref['summary']['class_rows']} clases en la planilla CAFCI. "
                f"{ref['summary']['classes_effective_on_report_date']} tienen fecha de valuación {ref['report_date']}. "
                f"El detalle incluye los {data['iol_catalog_count']} instrumentos del catálogo IOL "
                "y la muestra de clases de CAFCI identificada en el registro.")
    return ""


def render_references(p, path):
    try:
        record = _record()
    except (OSError, ValueError, KeyError, TypeError):
        return notice("La versión instalada no contiene un registro legible de fuentes por familia.")
    family = p.filters.get("family", "")
    query = p.filters.get("q", "").strip()
    cutoff = clock_text(record["source_collection_through_utc"])
    receipt = record["runtime_wheel_receipt"]
    header = (f"<section class='panel'><h2>Fuentes por familia · evidencia histórica</h2><p>Referencias de la rueda del {e(record['date_art'])} "
              f"recopiladas hasta {e(cutoff)}. Las brechas enumeradas corresponden a ese corte histórico. "
              "La admisión PAPER actual se consulta en el seguimiento del motor. "
              f"<a href='{e(RECORD_URL)}'>Registro completo</a></p>")
    if family not in FAMILIES:
        links = "".join(f"<a class='button' href='{e(path + '?' + urlencode(dict(family_view='fuentes', family=key)))}'>"
                        f"{e(label)}</a>" for key, label in FAMILIES.items())
        return header + "<nav class='pager' aria-label='Elegir familia'>" + links + "</nav></section>"
    data = record["families"][family]
    conditions = data.get("release_requirements_pending") or data["decision_conditions_observed"]
    condition_label = "Brechas registradas en ese corte" if "release_requirements_pending" in data else "Condiciones de decisión observadas"
    status = ", ".join(CONDITIONS.get(code, code) for code in conditions)
    summary = _summary(family, data)
    header += (f"<p><a href='{e(path)}?family_view=fuentes'>Elegir otra familia</a></p>"
               f"<h3>{e(FAMILIES[family])}</h3><p>{e(summary)} "
               f"El censo del {e(clock_text(receipt['observed_at']))} registró {data['scanner_variants']} variantes en el scanner "
               f"y {data['decision_records_in_trace']} decisiones.</p><p><strong>{condition_label}</strong> · {e(status)}.</p>"
               f"<form method='get' action='{e(path)}'><input type='hidden' name='family_view' value='fuentes'>"
               f"<input type='hidden' name='family' value='{e(family)}'><label>Buscar en esta familia "
               f"<input type='search' name='q' value='{e(query)}'></label> <button class='button' type='submit'>Buscar</button></form>")
    from .family_execution import FAMILIES as EXECUTION_FAMILIES, execution_link
    if family in EXECUTION_FAMILIES:
        header += "<p>" + execution_link(path, family) + "</p>"
    rows = [dict(name=name, fact=fact, detail=detail, sources=sources)
            for name, fact, detail, sources in _references(family, data, receipt)
            if not query or query.casefold() in " ".join((name, fact, detail)).casefold()]
    visible = rows[p.offset:p.offset + 10]
    members = []
    for row in visible:
        links = " · ".join(f"<a href='{e(url)}'>{e(label)}</a>" for label, url in row["sources"])
        members.append(f"<tr><th scope='row'>{e(row['name'])}</th><td data-label='Dato comprobado'>{e(row['fact'])}</td>"
                       f"<td data-label='Detalle y fuente'>{e(row['detail'])}"
                       + (f" · {links}" if links else "") + "</td></tr>")
    body = "".join(members) or "<tr><td colspan='3'>Sin coincidencias en estas referencias.</td></tr>"
    page = Page("Registro de fuentes", visible, len(rows), "AVAILABLE", p.offset)
    return (header + "<table class='terminal-table'><thead><tr><th>Instrumento o plazo</th>"
            "<th>Dato comprobado</th><th>Detalle y fuente</th></tr></thead><tbody>" + body + "</tbody></table>"
            + pager(page, path, p.filters, "referencias por familia") + "</section>")
