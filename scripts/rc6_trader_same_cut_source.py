"""Fixed source-plan inventory and private same-document capture.

The existing source bridges independently verify named SQL facts against one
transient document in a guarded SQLite read-only transaction. They do not yet
independently source every field/table. Neither the captured bytes nor private
financial data belong in a JSON artifact. This producer is non-authorizing.
"""
from hashlib import sha256
from scripts import rc6_trader_bounded_postflight as bounded

# Review the denominator independently of browser receipt/discovery.
CANONICAL_VIEWS = (
    "/", "/en-vivo", "/en-vivo/oportunidades", "/en-vivo/decisiones",
    "/en-vivo/posiciones", "/en-vivo/cierres", "/en-vivo/capacidad",
    "/en-vivo/workers", "/en-vivo/fuentes", "/trading",
    "/trading/equity-spot", "/trading/scalping", "/trading/renta-fija",
    "/trading/derivados", "/trading/cauciones", "/trading/tesoreria",
    "/universo", "/universo/discovery", "/universo/tradeability",
    "/universo/coverage", "/universo/excluidos", "/universo/familias",
    "/instrumentos", "/instrumentos/ficha", "/instrumentos/contrato",
    "/instrumentos/mercado", "/instrumentos/evidencia", "/riesgo",
    "/riesgo/exposicion", "/riesgo/limites", "/riesgo/posiciones",
    "/riesgo/liquidez", "/riesgo/pnl", "/analitica", "/analitica/senales",
    "/analitica/salidas", "/analitica/historico", "/analitica/anual",
    "/analitica/contrafactuales", "/analitica/cierre-diario", "/analitica/reportes",
    "/sistema", "/sistema/salud", "/sistema/workers", "/sistema/integraciones",
    "/sistema/scheduler", "/sistema/evidencia", "/sistema/backups",
    "/sistema/logs", "/sistema/configuracion",
)
VIEWPORTS = ("desktop", "tablet")
# Existing named browser variants without complete SQL source producers.
ADDITIONAL_VARIANTS = (
    ("/sistema/scheduler", "later-page-20"), ("/trading/cauciones", "decisions"),
    ("/trading", "portfolio"), ("/trading", "portfolio-fci"),
    ("/analitica/contrafactuales", "profiles"), ("/analitica/contrafactuales", "gates"),
    ("/analitica/contrafactuales", "exits"), ("/instrumentos/ficha", "selected-identity"),
    ("/instrumentos/contrato", "selected-identity"), ("/instrumentos/mercado", "selected-identity"),
    ("/instrumentos/evidencia", "selected-identity"),
)
MAX_DOCUMENT = 2 * 1024**2
CASE_VIEWS = {
    "positions":("/riesgo/posiciones","positions"), "risk":("/riesgo","risk"),
    "fci":("/trading/tesoreria","fci"), "decision":("/en-vivo/decisiones","decision"),
    "capacity":("/en-vivo/capacidad","capacity"), "budget":("/riesgo","budget"),
    "fixed-income":("/trading/renta-fija","fixed-income"), "scalping":("/trading/scalping","scalping"),
    **{"family-"+name:("/instrumentos","family") for name in
       ("ACCIONES","BONOS","CAUCIONES","CEDEARS","ETFS","FCI","FUTUROS","LETRAS","OBLIGACIONES","OPCIONES")},
    **{"cash-"+name:("/riesgo","cash") for name in ("ARS","USD","USD_CCL","USD_MEP")},
    "signals":("/analitica/senales","decision"),
}


def case_plan(case):
    """Closed source mapping independent of DOM/table discovery.

    The FCI movement disclosures and capacity/budget panels are not generic
    table samples. Other cases provide one named partial table sample only.
    """
    if type(case) is not str or case not in CASE_VIEWS:
        raise ValueError("CASE_SCOPE")
    route,kind = CASE_VIEWS[case]
    if tuple(bounded.CASES.get(case, ()))[1:] != (route,kind):
        raise ValueError("SOURCE_CASE_INVENTORY_DRIFT")
    tables = {} if kind in ("fci", "capacity", "budget") else {"main-table": "main-table"}
    return {"case":case,"route":route,"variant":case,
            "source_kind":"SQL_AND_RELEASE_POLICY" if kind=="budget" else "SQL",
            "sample_tables":tables,"source_scope_complete":False}


def source_inventory():
    from rc6_trader_dashboard.navigation import CANONICAL_PATHS
    if tuple(CANONICAL_PATHS) != CANONICAL_VIEWS:
        raise ValueError("SOURCE_VIEW_INVENTORY_DRIFT")
    if tuple(bounded.CASE_IDS)!=tuple(CASE_VIEWS) or tuple(bounded.CASES)!=tuple(CASE_VIEWS):
        raise ValueError("SOURCE_CASE_INVENTORY_DRIFT")
    plans=tuple(case_plan(case) for case in CASE_VIEWS)
    if len(plans)!=23 or len({plan["case"] for plan in plans})!=23 or any(
            plan["route"] not in CANONICAL_VIEWS for plan in plans):
        raise ValueError("SOURCE_CASE_INVENTORY_DRIFT")
    return {
        "schema":"rc6.trader-same-document-source-inventory.v1", "viewports":list(VIEWPORTS),
        "views":[{"route":route,"supported_cases":[p["case"] for p in plans if p["route"]==route],
                  "table_inventory_complete":False,"state":"NO_VERIFICADO"} for route in CANONICAL_VIEWS],
        "additional_variants":[{"route":route,"variant":variant,"state":"NO_VERIFICADO",
                                "table_inventory_complete":False} for route,variant in ADDITIONAL_VARIANTS],
        "supported_cases":[p["case"] for p in plans],"source_scope_complete":False,
        "universal_sql_state":"NO_VERIFICADO","runtime_state":"NO_VERIFICADO","admission_authority":False,
    }


def capture_same_document(database,case,*,expected_release_sha,expected_release_tree,now=None,
                          private_fields_sink=None):
    """Return strict existing source receipt and exact private transient HTML.

    No new values are inferred from the rendered DOM. A source contradiction
    or unavailable capture has no document. Source capture occurs just once.
    """
    plan=case_plan(case)
    if private_fields_sink is not None and not callable(private_fields_sink):
        raise ValueError("CASE_SCOPE")
    captured=[]
    private_kw=({"private_fields_sink":captured.append} if private_fields_sink is not None
                and case in bounded.PRIVATE_FIELD_CASES else {})
    receipt,raw=bounded.capture_case_with_document(database,case,now=now,
        expected_release_sha=expected_release_sha,expected_release_tree=expected_release_tree,**private_kw)
    if not bounded.validate_case(receipt,case,expected_release_sha=expected_release_sha,
                                expected_release_tree=expected_release_tree):
        raise ValueError("SOURCE_RECEIPT_UNVERIFIED")
    if receipt["route"]!=plan["route"] or receipt["source_scope_complete"] is not False:
        raise ValueError("SOURCE_RECEIPT_SCOPE_MISMATCH")
    if receipt["state"] != bounded.OBSERVED:
        if raw is not None or captured:
            raise ValueError("SOURCE_PRIVATE_DOCUMENT_UNEXPECTED")
        return receipt,None
    if (type(raw) is not bytes or not 0<len(raw)<=MAX_DOCUMENT or
            sha256(raw).hexdigest()!=receipt["digests"]["document_sha256"]):
        raise ValueError("SOURCE_SAME_DOCUMENT_MISMATCH")
    if captured:
        if (len(captured)!=1 or type(captured[0]) is not dict or set(captured[0])!={"main-table"}
                or type(captured[0]["main-table"]) is not list
                or len(captured[0]["main-table"])!=receipt["samples"][0]["sampled_rows"]):
            raise ValueError("SOURCE_PRIVATE_FIELDS_INVALID")
        private_fields_sink(captured[0])
    return receipt,raw
