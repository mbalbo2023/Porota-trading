"""Readiness, eligibility, tradeability and discovery remain separate."""
from .components import fields, metric, number
from .capacity import capacity_panel
from .catalog_controls import CATALOG_CLOCK_NOTE
from .datasets import shadow_rows, family_summary
from .view_common import render_table, OPPORTUNITIES, OPPORTUNITY_DETAIL, capacity_columns, CAPACITY_DETAIL, committed_funnel
from .views_trading import (FAMILY_CATALOG, FAMILY_CATALOG_DETAIL, routing_options,
                            family_catalog_note, family_view_link, render_paper_family_status, reference_catalog_panel)


def render(p, destination, tab):
    if tab == "resumen":
        # Universe eligibility belongs to the UNIVERSE_SHADOW cohort; the
        # default NATIVE_FACTUAL group only measures signal evaluations.
        p.filters.setdefault("channel", "UNIVERSE_SHADOW")
        counts = p.counts()
        total = counts.get("catalog_candidates")
        catalog = metric("Variantes aptas en catálogo", counts.get("READY"),
                         (f"{number(total, 0)} variantes del registro de aptitud" if type(total) is int else "Registro de aptitud del catálogo") +
                         " · catálogo completo, no admisión PAPER",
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
        if iol and p.filters.get("family_view") != "shadow":
            return render_paper_family_status(p, destination, tab)
        switch = family_view_link(destination, tab, shadow=False) if iol else ""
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
            p, destination, tab, shadow_rows(p, "capacity"), "Coverage causal · selección SHADOW", capacity_columns(p), CAPACITY_DETAIL,
            identity=False, evidence=False,
            note="El selector SHADOW mide capacidad en rueda para Equity Spot y Scalping. La detección tardía requiere evidencia causal.")
    kind = {"discovery": "discovery", "tradeability": "tradeability", "excluidos": "exclusions"}[tab]
    page = shadow_rows(p, kind)
    note = "Cada fila identifica un contrato y una estrategia de observación. El detalle muestra la prioridad y los motivos."
    if kind == "exclusions" or (page.state == "AVAILABLE" and page.reason.startswith("Detalle retenido")):
        note = page.reason or note
        if page.state == "AVAILABLE":
            page.reason = ""
    title = dict(destination.tabs)[tab]
    coverage = ""
    if kind == "discovery":
        coverage = capacity_panel(p)
        title += " · selección SHADOW"
    return coverage + render_table(p, destination, tab, page, title, OPPORTUNITIES, OPPORTUNITY_DETAIL, note=note)
