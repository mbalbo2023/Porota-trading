"""Explicit business-source scope. A visible field check is not a DB check.

The projection renders SQL, versioned files, generated reports, configuration
and market/provider-specific receipts, each with its own provenance. This
table is an audit denominator, not a claim that every source has been reread.
"""
from urllib.parse import parse_qs, urlsplit
from semantic_conceptual import CONCEPTUAL_COMPARISONS

PAPER_SELECTION_ROUTES = frozenset(("/en-vivo/oportunidades", "/universo/discovery", "/universo/tradeability", "/universo/excluidos"))
TRADER_NAV_SCOPE_ROUTES = PAPER_SELECTION_ROUTES | {"/universo/familias", "/riesgo/liquidez", "/riesgo/pnl"}

SOURCES = {
    "/": ("PAPER_SQL", "candidate_identity_v2", "SHADOW_GENERATION"),
    "/en-vivo": ("PAPER_SQL", "SHADOW_GENERATION", "WORKER_RECEIPTS"),
    "/en-vivo/oportunidades": ("PAPER_OPERATIONAL_SELECTION", "SELECTION_RECEIPTS"),
    "/en-vivo/decisiones": ("paper_decisions", "trade_gate_evaluations", "FROZEN_MARKET_RECEIPTS"),
    "/en-vivo/posiciones": ("paper_positions", "EXIT_READER_RECEIPTS"),
    "/en-vivo/cierres": ("paper_positions", "PAPER_EXIT_FILL_RECEIPTS"),
    "/en-vivo/capacidad": ("SELECTION_RECEIPTS", "DISPATCH_RUNTIME_RECEIPTS", "paper_positions", "trade_gate_evaluations"),
    "/en-vivo/workers": ("observer_state", "WORKER_RECEIPTS"),
    "/en-vivo/fuentes": ("WORKER_RECEIPTS", "PROVIDER_RECEIPTS", "SELECTION_RECEIPTS"),
    "/trading": ("FAMILY_RUNTIME_RECEIPTS", "candidate_identity_v2", "financial_instrument_catalog", "SHADOW_GENERATION"),
    "/trading/equity-spot": ("candidate_identity_v2", "VARIANT_MARKET_RECEIPTS", "VARIANT_ADMISSION_RECEIPTS"),
    "/trading/scalping": ("candidate_identity_v2", "intraday_scalping_iol_cycles", "VARIANT_ADMISSION_RECEIPTS"),
    "/trading/renta-fija": ("candidate_identity_v2", "VARIANT_CONTRACT_RECEIPTS", "VARIANT_ADMISSION_RECEIPTS"),
    "/trading/derivados": ("candidate_identity_v2", "VARIANT_CONTRACT_RECEIPTS", "VARIANT_ADMISSION_RECEIPTS"),
    "/trading/cauciones": ("paper_cauciones", "paper_caucion_cash_sweep_state", "paper_caucion_cash_sweep_attempts"),
    "/trading/tesoreria": ("paper_family_lifecycle", "paper_family_lifecycle_events", "FCI_PAPER_TICK", "candidate_identity_v2"),
    "/universo": ("candidate_identity_v2", "PAPER_OPERATIONAL_SELECTION", "CATALOG_INVENTORY"),
    "/universo/discovery": ("PAPER_OPERATIONAL_SELECTION", "SELECTION_RECEIPTS"),
    "/universo/tradeability": ("PAPER_OPERATIONAL_SELECTION", "SELECTION_RECEIPTS"),
    "/universo/coverage": ("PAPER_OPERATIONAL_SELECTION", "SELECTION_RECEIPTS", "SECTOR_COVERAGE_RECEIPTS"),
    "/universo/excluidos": ("PAPER_OPERATIONAL_SELECTION", "SELECTION_RECEIPTS"),
    "/universo/familias": ("universe_cycle_metrics", "candidate_identity_v2", "financial_instrument_catalog"),
    "/instrumentos": ("candidate_identity_v2", "CATALOG_CONTRACT_RECEIPTS"),
    "/instrumentos/ficha": ("candidate_identity_v2", "EXACT_IDENTITY_RECEIPTS"),
    "/instrumentos/contrato": ("EXACT_CONTRACT_RECEIPTS", "candidate_identity_v2"),
    "/instrumentos/mercado": ("EXACT_MARKET_RECEIPTS", "market_snapshots"),
    "/instrumentos/evidencia": ("EXACT_CONTRACT_RECEIPTS", "candidate_identity_v2"),
    "/riesgo": ("paper_equity_by_currency", "EQUITY_RECONCILIATION_RECEIPTS", "PAPER_PROCEEDS_LEDGER"),
    "/riesgo/exposicion": ("paper_positions", "paper_family_lifecycle", "PAPER_RISK_RECEIPTS"),
    "/riesgo/limites": ("paper_daily_risk", "PAPER_RISK_RECEIPTS"),
    "/riesgo/posiciones": ("paper_positions", "PAPER_EXIT_FILL_RECEIPTS"),
    "/riesgo/liquidez": ("paper_positions", "paper_fills", "paper_spot_sales", "paper_exit_intents", "paper_exit_assessments", "market_snapshots", "EXIT_READER_RECEIPTS"),
    "/riesgo/pnl": ("paper_positions",),
    "/riesgo/event-risk": ("SHADOW_GENERATION", "PROVIDER_RECEIPTS"),
    "/analitica": ("paper_positions", "paper_cauciones"),
    "/analitica/senales": ("SHADOW_GENERATION", "ENTRY_SIGNAL_LAB"),
    "/analitica/salidas": ("paper_positions", "PAPER_EXIT_FILL_RECEIPTS"),
    "/analitica/historico": ("HISTORICAL_SERIES_INDEX", "HISTORY_STORE", "LOCAL_EOD_RECEIPTS"),
    "/analitica/anual": ("HISTORY_STORE", "EXACT_SERIES_PROVENANCE"),
    "/analitica/experimentos": ("SHADOW_GENERATION", "ENTRY_SIGNAL_LAB"),
    "/analitica/contrafactuales": ("SHADOW_GENERATION", "LEARNING_RECEIPTS", "SHADOW_RESULT_STORE"),
    "/analitica/cierre-diario": ("paper_positions", "ACTION4_REPORT", "SHADOW_GENERATION"),
    "/analitica/reportes": ("report_registry", "REPORT_ARTIFACTS"),
    "/sistema": ("observer_state", "DEPLOY_V2_RECEIPT", "WORKER_RECEIPTS", "VOLUME_STAT"),
    "/sistema/salud": ("observer_state", "WORKER_RECEIPTS"),
    "/sistema/workers": ("WORKER_RECEIPTS",),
    "/sistema/integraciones": ("PROVIDER_RECEIPTS", "WORKER_RECEIPTS"),
    "/sistema/scheduler": ("SYSTEMD_READONLY_SNAPSHOT",),
    "/sistema/evidencia": ("DEPLOY_V2_RECEIPT", "SHADOW_GENERATION_MANIFEST", "SELECTION_RECEIPTS"),
    "/sistema/backups": ("BACKUP_POLICY", "BACKUP_RECEIPTS"),
    "/sistema/logs": ("SANITIZED_LOG_EXTRACT",),
    "/sistema/configuracion": ("PUBLIC_CONFIG", "observer_state"),
    "/sistema/validacion": ("VALIDATION_CAMPAIGN", "DAILY_REVIEW", "TECHNICAL_RECEIPTS"),
}

# Independent source proof applies ONLY to these projections and named fields.
COMPARISONS = {
    "/": ("SQL_BRACKET", ("BALANCES_BY_CURRENCY", "OPEN_SPOT_POSITIONS", "TODAY_CLOSE_GROUPS")),
    "/en-vivo/capacidad": ("SQL_BRACKET", ("BOUNDED_HISTORICAL_EMERGENCY_POSITION_RECEIPT", "NO_LIVE_CLAIM")),
    "/analitica": ("SQL_BRACKET", ("LATEST_PAPER_CLOSE_PERIOD", "NET_WIN_RATE", "NET_PNL", "FEES", "LAST_CLOSE_PER_CURRENCY", "VISIBLE_MOTOR_VERSION_GROUPS")),
    "/trading": ("SQL_BRACKET", ("TEN_PAPER_FAMILIES", "REFERENCE_CATALOG_COUNTS")),
    "/universo": ("SQL_BRACKET", ("TEN_PAPER_FAMILIES", "REFERENCE_CATALOG_COUNTS", "PAPER_PHYSICAL_INVENTORY")),
    "/universo/familias": ("SQL_BRACKET", ("TEN_PAPER_FAMILIES", "REFERENCE_CATALOG_COUNTS", "PAPER_CATALOG_EVALUATED_COUNT")),
    "/riesgo/liquidez": ("VISIBLE_TEXT_STRUCTURE", ("EXIT_LIQUIDITY_SCOPE", "RESIDUAL_BOOK_DEPTH_AND_CLOCK_FIELDS", "LINK_TO_CAPACITY_RECEIPTS")),
    "/riesgo/pnl": ("VISIBLE_TEXT_STRUCTURE", ("REALIZED_PNL_NAVIGATION_LABEL", "PATRIMONIAL_DRAWDOWN_OWNER_LINK")),
    **{path:("VISIBLE_TEXT_STRUCTURE", ("PAPER_SELECTION_SOURCE_LABEL",)) for path in PAPER_SELECTION_ROUTES},
    "/analitica/salidas": ("SQL_BRACKET", ("FIRST_10_CLOSED_LEDGER_IDENTITIES_CLOCKS_NET_GROSS_FEES_CLOSE_REASON",)),
    "/en-vivo/cierres": ("SQL_BRACKET", ("FIRST_10_TODAY_CLOSED_LEDGER_IDENTITIES_CLOCKS_NET_GROSS_FEES_CLOSE_REASON",)),
    "/en-vivo/posiciones": ("SQL_BRACKET", ("FIRST_10_OPEN_LEDGER_IDENTITIES_CLOCKS_ORIGINAL_SIZE_ENTRY_PRICE_FEES",)),
    "/en-vivo/decisiones": ("SQL_BRACKET", ("FIRST_10_DECISION_KEYS_CLOCKS_SYMBOL_VERSION_ACTION_RECORD_ORIGIN_AND_CODED_REASON",)),
    "/trading/tesoreria": ("SQL_BRACKET", ("FCI_CYCLE_COUNTS", "FULL_BOUNDED_FCI_PRIMARY_MOVEMENTS")),
    "/analitica/senales": ("COLD_WITNESS", ("FOUR_RATE_DENOMINATORS", "ZERO_SAMPLE_NOT_ZERO_RATE", "COST_BASIS_COUNTS", "EXACT_IDENTITY", "GENERATION_AND_HORIZON", "DISCLAIMERS")),
    "/analitica/experimentos": ("VISIBLE_TEXT_ARITHMETIC", ("REGISTERED_CASES", "RETAINED_SAMPLE", "HORIZON_COUNTS")),
    "/sistema/validacion": ("VISIBLE_TEXT_STRUCTURE", ("M0_TO_M11", "CURRENT_STATE_AND_CRITERIA")),
}

def classify(path):
    base=path.split("?",1)[0]
    if base=="/validacion":
        base="/sistema/validacion"
    src=SOURCES[base]
    if base in ("/trading", "/universo/familias"):
        view=parse_qs(urlsplit(path).query).get("family_view", [None])
        if view==["motores"]:
            src=("SHADOW_FAMILY_EXECUTION_RECEIPTS","SHADOW_GENERATION")
        elif view==["fuentes"]:
            src=("FAMILY_SOURCE_RECEIPTS","PROVIDER_RECEIPTS")
        elif view==["shadow"]:
            src=("SHADOW_GENERATION","candidate_identity_v2","financial_instrument_catalog")
    if path in CONCEPTUAL_COMPARISONS:
        if path.startswith("/trading?inversion=cartera"):
            src=("paper_equity_by_currency", "paper_positions", "HISTORY_STORE", "FCI_NAV_RECEIPTS", "SHADOW_TENURE_RECEIPTS")
        mode,fields="VISIBLE_TEXT_STRUCTURE",CONCEPTUAL_COMPARISONS[path]
    else:
        mode,fields=COMPARISONS.get(path,("VISIBLE_TEXT_PARITY_ONLY",()))
    wording={"/trading":("SAMPLED_MOTIVE_SCOPE_TEXT",),"/universo/familias":("FAMILY_COVERAGE_SCOPE_TEXT", "DISTINCT_ACTIVITY_LINKS", "SEPARATE_CATALOG_AND_SCANNER_CLOCKS"),
             "/analitica":("LIQUIDITY_NOT_DIRECTIONAL_EDGE_TEXT",),
             "/en-vivo/decisiones":("RECORD_ORIGIN_DISTINCT_FROM_DECLARED_QUOTE_PROVENANCE_TEXT",),
             **{p:("FI_LIQUIDITY_RECEIPT_SCOPE_WHEN_PRESENT",) for p in ("/analitica/salidas","/en-vivo/cierres","/en-vivo/posiciones")}}
    return dict(source_classes=src,comparison_type=mode,independently_compared_fields=fields if mode in ("SQL_BRACKET","COLD_WITNESS") else (),
                rendered_semantic_fields=fields if mode not in ("SQL_BRACKET","COLD_WITNESS") else wording.get(path,()),
                other_fields_source_verified=False)
