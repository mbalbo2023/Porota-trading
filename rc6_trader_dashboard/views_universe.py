"""Readiness, eligibility, tradeability and discovery remain separate."""
from .components import PAGE_REASONS, fields, metric
from .datasets import shadow_rows, family_summary
from .view_common import render_table, OPPORTUNITIES, OPPORTUNITY_DETAIL, CAPACITY, CAPACITY_DETAIL, committed_funnel, selection_scope
from .views_trading import (FAMILY_CATALOG, FAMILY_CATALOG_DETAIL, STRATEGIES, STRATEGY_DETAIL,
                            family_catalog_note, family_view_link, render_paper_family_status)


def render(p, destination, tab):
    if tab == "resumen":
        # Universe eligibility belongs to the UNIVERSE_SHADOW cohort; the
        # default NATIVE_FACTUAL group only measures signal evaluations.
        p.filters.setdefault("channel", "UNIVERSE_SHADOW")
        counts = p.counts()
        group = p.funnel_group
        scope = f"{group['currency']} / {group['channel']} · corte SHADOW" if group else "Corte SHADOW"
        scope = selection_scope(p) or scope
        gap = PAGE_REASONS.get(p.shadow.get("reason"), "El corte SHADOW no acredita esta cohorte.")
        cards = "".join(metric(label, counts.get(key), source, kind="count", reason=gap if key != "READY" else None)
                        for key, label, source in (
            ("READY", "Aptas en catálogo", "candidate_identity_v2"), ("ELIGIBLE", "Elegibles por estrategia", scope),
            ("TRADEABLE", "Cumplen filtros de mercado", scope), ("HOT", "HOT · prioridad de observación", scope)))
        columns = (*FAMILY_CATALOG[:2], *fields("ledger_rows|Variantes con evaluación de catálogo|count"),
                   FAMILY_CATALOG[2])
        return "<div class='metric-grid'>" + cards + "</div>" + committed_funnel(p) + render_table(
            p, destination, tab, family_summary(p), "Inventario y aptitud de catálogo por familia", columns,
            FAMILY_CATALOG_DETAIL, aggregate=True,
            note="El registro de aptitud cuenta variantes evaluadas en catálogo. Las decisiones y posiciones de la rueda se consultan en En Vivo.")
    if tab == "familias":
        iol = getattr(p, "market_provider", None) == "IOL_REST"
        if iol and p.filters.get("family_view") != "shadow":
            return render_paper_family_status(p, destination, tab)
        switch = family_view_link(destination, tab, shadow=False) if iol else ""
        page = shadow_rows(p, "families")
        if page.state != "AVAILABLE" or page.total == 0:
            return switch + render_table(p, destination, tab, family_summary(p), "Aptitud del catálogo por familia",
                                FAMILY_CATALOG, FAMILY_CATALOG_DETAIL, aggregate=True, note=family_catalog_note(page))
        return switch + render_table(p, destination, tab, page, "Routing & policy por familia", STRATEGIES,
                            (*STRATEGY_DETAIL, *fields("cadence_class|Cadence class;deep_analysis_eligibility|Deep-analysis eligibility;reason|Por qué OBSERVE_ONLY")),
                            aggregate=True,
                            note="Canal SHADOW experimental de observación. Las decisiones y posiciones del observer PAPER están en En Vivo.")
    if tab == "coverage":
        return render_table(p, destination, tab, shadow_rows(p, "capacity"), "Coverage causal", CAPACITY, CAPACITY_DETAIL,
                            identity=False, evidence=False,
                            note="Untouched/late se informa sólo con evidencia causal. No se certifica detección completa ni capacidad por benchmark fuera de rueda.")
    kind = {"discovery": "discovery", "tradeability": "tradeability", "excluidos": "exclusions"}[tab]
    page = shadow_rows(p, kind)
    note = "Cada fila identifica un contrato y una estrategia de observación. El detalle muestra la prioridad y los motivos."
    if kind == "exclusions" or (page.state == "AVAILABLE" and page.reason.startswith("Detalle retenido")):
        note = page.reason or note
        if page.state == "AVAILABLE":
            page.reason = ""
    return render_table(p, destination, tab, page, dict(destination.tabs)[tab], OPPORTUNITIES, OPPORTUNITY_DETAIL, note=note)
