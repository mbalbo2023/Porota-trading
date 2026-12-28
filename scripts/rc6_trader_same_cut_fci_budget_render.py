"""Bounded same-cut FCI budget panel render adapter, SQL oracle remains independent.

The composition layer depends on the SQL oracle and shared HTML harness, never
the reverse. No browser/runtime or admission authority.
"""
from datetime import datetime, timezone
import time

from scripts.rc6_trader_fci_budget_audit import FAILURES, audit_fci_budget


# Separate bounded panel observation; does not extend the SQL audit's strict
# public schema or the main balance-table receipt. A full-page browser/runtime
# binding remains a distinct proof, and marked NAV/dates remain unverified.
RENDER_SCHEMA="rc6.trader-fci-budget-same-cut-render.v1"
ROUTE="/riesgo"
BUDGET_S=5.0
MAX_DOCUMENT=2*1024**2
RESERVE_FIELDS=("cut|Corte de fondos|datetime;count|Suscripciones sin pago de rescate|count;"
    "principal|Principal reservado hasta el pago|exact_cash;pending|Pendiente de liquidar|exact_cash;"
    "held|Principal de tenencias liquidadas|exact_cash;redeeming|Principal en rescate|exact_cash")
BUDGET_FIELDS=("evaluated|Evaluación de referencia|datetime;baseline|Capital base diario|money;"
    "soft|Freno de aperturas vigente|percent;budget|Presupuesto proyectado de riesgo|money;"
    "fraction|Porción ocupada por FCI|percent;maximum|Tope de FCI para nuevas suscripciones|percent;"
    "ceiling|Tope proyectado de principal FCI|money")
NAV_LABELS=["Valor de tenencias y rescates a las últimas cuotapartes","Fechas de valuación"]
PROJECTION_NOTE=("La simulación aplica la política vigente al último capital base indicado. "
    "Para conocer el límite histórico y el margen de otras operaciones hace falta verificar "
    "las reglas de esa rueda y el resto de la cartera.")
CEILING_NOTE=" El principal ya alcanza o supera el tope para nuevas suscripciones."
NAV_NOTE=" Falta una cuotaparte verificada para calcular el valor conjunto de las tenencias y rescates."


def _compare_budget_panel(document, display, source):
    from rc6_trader_dashboard.components import fields
    from scripts.rc6_trader_same_cut_position_render import TableParser, expected_value, normalize, require, sole

    class PanelParser(TableParser):
        TARGET="rc6-private-fci-budget-target"
        def __init__(self):
            super().__init__(self.TARGET,target_tag="section")
        def handle_starttag(self,tag,attrs):
            if any(key=="data-fci-risk" for key,_ in attrs):
                require(tag=="section" and not any(key=="id" for key,_ in attrs))
                attrs=[*attrs,("id",self.TARGET)]
            else:
                require(not any(key=="id" and value==self.TARGET for key,value in attrs))
            super().handle_starttag(tag,attrs)

    panel=PanelParser().result(document)
    parts=panel.elements()
    require([node.tag for node in parts]==["h2","dl","p","p","a"]
        and normalize(parts[0].text())=="Riesgo de FCI automáticos · ARS"
        and "facts" in parts[1].attrs.get("class","").split())
    reserve_specs=fields(RESERVE_FIELDS);budget_specs=fields(BUDGET_FIELDS)
    pairs=parts[1].elements()
    require(all(pair.tag=="div" and [x.tag for x in pair.elements()]==["dt","dd"] for pair in pairs))
    labels=[normalize(sole(pair.elements("dt")).text()) for pair in pairs]
    reserve_labels=[spec.label for spec in reserve_specs];budget_labels=[spec.label for spec in budget_specs]
    optional=labels==reserve_labels+NAV_LABELS+budget_labels
    require(optional or labels==reserve_labels+budget_labels)
    for pair,spec in zip(pairs[:len(reserve_specs)],reserve_specs):
        require(sole(pair.elements("dd")).signature()==expected_value(display,spec))
    for pair,spec in zip(pairs[-len(budget_specs):],budget_specs):
        require(sole(pair.elements("dd")).signature()==expected_value(display,spec))
    note=PROJECTION_NOTE+(CEILING_NOTE if source["ceiling_state"] in {"AT_CEILING","OVER_CEILING"} else "")
    # Marked-NAV narrative is not a source claim in this bridge; it may only
    # appear as the known optional suffix, never substitute the threshold.
    require(normalize(parts[3].text()) in (note,note+NAV_NOTE))
    return {"reserve_fields_matched":len(reserve_specs),"budget_fields_matched":len(budget_specs),
        "unverified_nav_fields_rendered":len(NAV_LABELS) if optional else 0,"threshold_notice_state":"MATCHED"}


def capture_fci_budget_render(database, *, now=None):
    """Source↔HTML parity for the default /riesgo FCI budget panel only.

    Return a sanitized aggregate receipt and private, transient full HTML on
    an observed non-RED result. An actual ceiling breach remains BLOQUEADO
    even when every bounded visual field matches. No browser/runtime claim.
    """
    import hashlib
    import json
    import secrets
    from rc6_trader_dashboard import routes
    from rc6_trader_dashboard.projection import Projection, Store
    from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
    from scripts.rc6_trader_same_cut_position_render import RenderMismatch

    result={"schema":RENDER_SCHEMA,"route":ROUTE,"variant":"default_fci_budget_panel","source_kind":"SQL_AND_RELEASE_POLICY",
        "state":"NO_VERIFICADO","reason":None,"render_state":"NO_VERIFICADO","observed_at":None,
        "read_only":True,"query_only":False,"snapshot_transaction":False,"real_orders_sent":None,
        "provider_requests":0,"admission_authority":False,"budget_source":None,
        "reserve_fields_matched":None,"budget_fields_matched":None,"unverified_nav_fields_rendered":None,
        "threshold_notice_state":"NO_VERIFICADO","nav_valuation_state":"NO_VERIFICADO","source_scope_complete":False,
        "universal_sql_state":"NO_VERIFICADO","browser_same_document_state":"NO_VERIFICADO","runtime_binding_state":"NO_VERIFICADO",
        "cut_sha256":None,"source_revision_sha256":None,"document_sha256":None,"capture_sha256":None}
    cut=datetime.now(timezone.utc) if now is None else now
    deadline=time.monotonic()+BUDGET_S
    source_red=False
    try:
        if not isinstance(cut,datetime) or cut.utcoffset() is None:
            raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
        result["observed_at"]=cut.astimezone(timezone.utc).isoformat()
        database=checked_path(database);identity=database.stat()
        with Store(database,now=cut) as store:
            if store.errors or store.connection is None:
                raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
            c=store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"]=True
                if not exact_paper_ledger_zero(c):
                    return {**result,"state":"BLOQUEADO","reason":"PAPER_LEDGER_ZERO_UNVERIFIED"},None
                if not guard.valid():
                    raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
                result["snapshot_transaction"],result["real_orders_sent"]=True,0
                display={}
                source=audit_fci_budget(Projection(store),deadline=deadline,_display=display)
                source_red=source["state"]=="BLOQUEADO"
                if not guard.valid():
                    raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
                result["budget_source"]=source
                if not display:
                    return {**result,"state":source["state"] if source_red else "NO_VERIFICADO",
                            "reason":"FCI_BUDGET_SOURCE_RED" if source_red else "FCI_BUDGET_SOURCE_UNVERIFIED"},None
                error_count=len(store.errors)
                document,_headers=routes.build_page(ROUTE,{},database,_store=store)
                if type(document) is not str or len(document)>MAX_DOCUMENT:
                    raise ValueError("FCI_BUDGET_DOCUMENT_UNVERIFIED")
                raw=document.encode("utf-8")
                if len(raw)>MAX_DOCUMENT or not guard.valid() or len(store.errors)!=error_count:
                    raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
                try:
                    measured=_compare_budget_panel(document,display,source)
                except RenderMismatch:
                    if not guard.valid():
                        raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
                    return {**result,"state":"BLOQUEADO","render_state":"BLOQUEADO","reason":"FCI_BUDGET_RENDER_MISMATCH"},None
                current=checked_path(database).stat()
                if not guard.valid() or (identity.st_dev,identity.st_ino)!=(current.st_dev,current.st_ino):
                    raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
                nonce=secrets.token_bytes(32)
                def digest(domain,value):
                    return hashlib.sha256(domain+b"\0"+nonce+b"\0"+json.dumps(value,sort_keys=True,default=str,
                        allow_nan=False).encode()).hexdigest()
                completed={**result,**measured,"state":"BLOQUEADO" if source_red else "OBSERVED","render_state":"OBSERVED",
                    "reason":"FCI_BUDGET_SOURCE_RED" if source_red else None,
                    "cut_sha256":digest(b"fci-budget-cut",[cut.isoformat(),identity.st_dev,identity.st_ino]),
                    "source_revision_sha256":digest(b"fci-budget-bounded-source",[display,source]),
                    "document_sha256":hashlib.sha256(raw).hexdigest()}
                completed["capture_sha256"]=digest(b"fci-budget-capture",[ROUTE,completed["cut_sha256"],
                    completed["source_revision_sha256"],completed["document_sha256"]])
                if not guard.valid():
                    raise ValueError("FCI_BUDGET_CUT_UNVERIFIED")
                return completed,None if source_red else raw
    except (RenderMismatch,*FAILURES,RecursionError):
        # Never leave successful nested source/HTML evidence attached to a
        # lost snapshot. Previously measured independent RED is not erased.
        return {**result,"state":"BLOQUEADO" if source_red else "NO_VERIFICADO","render_state":"NO_VERIFICADO",
            "reason":"FCI_BUDGET_SOURCE_RED" if source_red else "FCI_BUDGET_CUT_OR_SOURCE_UNAVAILABLE",
            "snapshot_transaction":False,"real_orders_sent":None,"budget_source":None},None
