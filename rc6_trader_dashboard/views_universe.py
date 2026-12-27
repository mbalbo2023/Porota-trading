"""Readiness, eligibility, tradeability and discovery remain separate."""
from .components import fields, metric, number
from .capacity import capacity_panel
from .catalog_controls import CATALOG_CLOCK_NOTE
from .datasets import shadow_rows, selection_rows, family_summary, paper_family_activity
from .view_common import render_table, OPPORTUNITIES, OPPORTUNITY_DETAIL, capacity_columns, CAPACITY_DETAIL, committed_funnel
from .views_trading import (FAMILY_CATALOG, FAMILY_CATALOG_DETAIL, routing_options,
                            family_catalog_note, reference_catalog_panel)



FAMILY_COVERAGE = fields("family|Familia;catalog_variants|Variantes en catálogo|count;"
                         "ledger_rows|Variantes en el registro de aptitud|count;"
                         "ready|Aptas en el registro de catálogo|count;"
                         "eligible|Variantes elegibles IOL|count;selected|Seleccionadas en el ciclo|count;"
                         "fresh_pairs|Pares frescos|count")
FAMILY_COVERAGE_DETAIL = tuple(field for field in FAMILY_CATALOG_DETAIL if field.key != "ledger_rows") + fields(
    "catalog_check|Control de identidad;as_of|Corte del escáner|datetime")

FAMILY_TRADING_LINKS = (
    "<nav class='pager' aria-label='Vistas de actividad y fuentes por familia'>"
    "<a class='button' href='/trading'>Ver seguimiento PAPER por familia</a>"
    "<a class='button' href='/trading?family_view=shadow'>Ver observación SHADOW</a>"
    "<a class='button' href='/trading?family_view=motores'>Resultados SHADOW por familia</a>"
    "<a class='button' href='/trading?family_view=fuentes'>Fuentes por familia</a></nav>")


def paper_family_coverage(p, destination, tab):
    # Same validated published counts as Trading, presented here by coverage
    # denominator rather than motor state or a sampled decision motive.
    page = paper_family_activity(p)
    # Eligible IOL universe is not a bound on selections: the selector can pin
    # exits outside eligibility. However fresh pairs of this same finished
    # cycle can never outnumber selections. Do not publish contradictory
    # counts as measured just because both are nonnegative integers.
    for row in page.rows:
        selected, fresh = row.get("selected"), row.get("fresh_pairs")
        if type(selected) is int and type(fresh) is int and fresh > selected:
            reason = "Los pares frescos superan las selecciones registradas del mismo ciclo; los contadores no concilian."
            row.update(selected=None, fresh_pairs=None, selected_reason=reason, fresh_pairs_reason=reason)
    return FAMILY_TRADING_LINKS + render_table(
        p, destination, tab, page, "Cobertura PAPER por familia · catálogo y escáner", FAMILY_COVERAGE,
        FAMILY_COVERAGE_DETAIL, aggregate=True, identity=False, evidence=False,
        note=(f"{page.reason or ''} {CATALOG_CLOCK_NOTE} "
              "El inventario físico, el registro de aptitud de catálogo y el ciclo IOL son universos con relojes propios. "
              "Los pares frescos acreditan negocio y libro de la misma variante del corte, no admisión ni ejecución PAPER. "
              "Las familias de circuito especializado conservan sus propias mediciones; un campo sin recibo no vale cero.")) + reference_catalog_panel(p)


def legacy_family_links():
    # Old query bookmarks continue to work; the visible navigation owns only
    # one destination for each function, with an accurately named return link.
    return ("<p class='source-line'><a class='button' href='/universo/familias'>Volver a cobertura PAPER</a> "
            "<a class='button' href='/trading'>Volver a seguimiento PAPER</a></p>")


def render(p, destination, tab):
    if tab == "resumen":
        # Universo pertenece a la cohorte operativa PAPER de observación.
        p.filters.setdefault("channel", "PAPER_OPERATIONAL_SELECTION")
        counts = p.counts()
        total = counts.get("catalog_candidates")
        catalog = metric("Aptas según el registro original de catálogo", counts.get("READY"),
                         (f"{number(total, 0)} variantes del registro de aptitud" if type(total) is int else "Registro de aptitud del catálogo") +
                         " · no acredita confirmación IOL, ni admisión PAPER",
                         kind="count")
        columns = (*FAMILY_CATALOG[:2], *fields("ledger_rows|Variantes con evaluación de catálogo|count"),
                   *FAMILY_CATALOG[2:])
        inventory = family_summary(p)
        if len(inventory.rows) == inventory.total and all(
                type(r.get("candidates")) is int and type(r.get("ledger_rows")) is int for r in inventory.rows):
            physical = sum(r["candidates"] for r in inventory.rows)
            catalog += metric("Inventario físico por familia", physical,
                              "Sólo las 10 familias de ejecución PAPER; inventario, evaluación y plan IOL conservan relojes propios.",
                              kind="count")
        return committed_funnel(p) + "<div class='metric-grid'>" + catalog + "</div>" + render_table(
            p, destination, tab, inventory, "Inventario y aptitud de catálogo por familia", columns,
            FAMILY_CATALOG_DETAIL, aggregate=True,
            note=CATALOG_CLOCK_NOTE + " El detalle distingue los controles de cada familia. El total de una fecha sólo cubre sus variantes.") + reference_catalog_panel(p)
    if tab == "familias":
        iol = getattr(p, "market_provider", None) == "IOL_REST"
        view = p.filters.get("family_view") if iol else None
        if iol and view == "motores":
            from .family_execution import render_execution
            return legacy_family_links() + render_execution(p, "/universo/familias")
        if iol and view == "fuentes":
            from .family_sources import render_references
            return legacy_family_links() + render_references(p, "/universo/familias")
        if iol and view != "shadow":
            return paper_family_coverage(p, destination, tab)
        switch = legacy_family_links() if iol else ""
        page = shadow_rows(p, "families")
        if page.state not in {"AVAILABLE", "PARTIAL"} or page.total == 0:
            return switch + render_table(p, destination, tab, family_summary(p), "Aptitud del catálogo por familia",
                                FAMILY_CATALOG, FAMILY_CATALOG_DETAIL, aggregate=True, note=family_catalog_note(page))
        return switch + render_table(p, destination, tab, page, "Routing & policy por familia", **routing_options(page))
    if tab == "coverage":
        coverage = ("<p class='source-line'><a class='button' href='/universo/familias'>"
                    "Cobertura PAPER por familia</a></p>")
        if getattr(p, "market_provider", None) == "IOL_REST":
            from .sector_coverage import coverage_panel
            panel, dedicated = coverage_panel(p)
            if dedicated:
                return panel
            coverage = panel + coverage + capacity_panel(p)
        return coverage + render_table(
            p, destination, tab, selection_rows(p, "capacity"), "Coverage causal · selección PAPER", capacity_columns(p), CAPACITY_DETAIL,
            identity=False, evidence=False,
            note="El selector PAPER mide capacidad de observación en rueda para Equity Spot y Scalping. La detección tardía requiere evidencia causal.")
    kind = {"discovery": "discovery", "tradeability": "tradeability", "excluidos": "exclusions"}[tab]
    page = selection_rows(p, kind)
    note = "Cada fila identifica un contrato y una estrategia de observación. El detalle muestra la prioridad y los motivos."
    if kind == "exclusions" or (page.state == "AVAILABLE" and page.reason.startswith("Detalle retenido")):
        note = page.reason or note
        if page.state == "AVAILABLE":
            page.reason = ""
    title = dict(destination.tabs)[tab]
    coverage = ""
    if kind == "discovery":
        coverage = capacity_panel(p)
        title += " · selección PAPER"
    return coverage + render_table(p, destination, tab, page, title, OPPORTUNITIES, OPPORTUNITY_DETAIL, note=note)
