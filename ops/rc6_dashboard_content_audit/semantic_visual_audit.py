"""Parametrized successor of vista_20261216.py (READ_ONLY, actual text).

Consumes the exact installed Deploy V2 runtime receipt; preserves only
sanitized counts and comparison verdicts. No screenshot, DOM, raw SQL values,
auth token, account information or page text is published. The independent
SQL cut brackets navigation; if relevant data changed, do not claim parity.
"""
from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import re
import time
import traceback

from semantic_compare import (capacity, extract_cards, fund_ledger, home, interpret, performance, row_expectations, signals, rendered_signal_generation, family_scope, performance_scope_text, fi_detail_scope, dialog_fields, table_detail_expectations, detail_title_and_table_coverage, ledger_row_witness, trader_navigation_scope)
from semantic_sql import sql_cut
from semantic_scope import classify, TRADER_NAV_SCOPE_ROUTES
from semantic_conceptual import CONCEPTUAL_COMPARISONS, conceptual_navigation_scope
from semantic_shadow_transport import shadow_cut

STATUSES=frozenset("""PASS HOLD FAIL BLOCKED OK OPEN CLOSED CURRENT RUNNING READY DEGRADED SKIPPED
STALE AVAILABLE UNAVAILABLE ERROR VERIFIED VERIFIED_CURRENT VERIFIED_HISTORICAL BLOCKED_BY_POLICY
OPENED_SIMULATED OBSERVATION_ONLY PENDING PENDING_QUANTITY NOT_EVALUATED NO_VERIFICADO
SUBSCRIBE_REQUESTED SUBSCRIBED REDEEM_REQUESTED REDEEMED SETTLED UNVERIFIED INCOMPLETE
ECONOMICS_UNAVAILABLE FI_LIQUIDITY_EXPERIMENT_ONLY NO_VERIFICADO_OOS NO_VERIFICADO_AWAITING_RECONCILIATION
MISSING NO_EVIDENCE EXPIRED PARTIAL FRESH HEALTHY OBSERVED PUBLISHED NO_DATA EMPTY APPROVED""".split())

def utc():
    return datetime.now(timezone.utc).isoformat()

def experiment_reconciliation(scope):
    """Independent text/count reconciliation, adapted from #328."""
    block=scope["summary"]
    match=re.search(r"Acumulado del laboratorio · (\d{1,12}) decisiones observadas · (\d{1,12}) casos registrados\.",block)
    totals=re.search(r"Grupos con resultados medidos en el corte · (\d{1,10})\.",block)
    if not match or not totals or scope["retained"] is None:
        return {"state":"NO_VERIFICADO","consistent":"no concilia" not in block.lower(),"reason":"EXPERIMENT_MEASURED_SCOPE_NOT_PRESENT"}
    seen,registered=map(int,match.groups())
    retained=int(scope["retained"])
    if not (retained<=registered<=seen and "no concilia" not in block.lower()):
        raise ValueError("EXPERIMENT_COUNT_CONTRADICTION")
    if not re.search(rf"Última muestra conservada · {retained} casos\b",block):
        raise ValueError("EXPERIMENT_RETAINED_TEXT_CONTRADICTION")
    cases=cards=0
    for entry in scope["cards"]:
        n=int(entry["size"])
        m=re.fullmatch(r"(\d+) casos · (\d+) de (\d+) evaluaciones con puntaje",entry["heading"])
        if not(m and int(m[1])==n and n>0 and int(m[2])<=int(m[3])):
            raise ValueError("EXPERIMENT_CARD_CONTRADICTION")
        horizons=set()
        for row in entry["items"]:
            detail=re.fullmatch(r"(\d+) (min|s) · (\d+) con medición · (\d+) sin horizonte cumplido o libro válido(?: · (\d+) sin otra evidencia necesaria)?",row)
            if not detail:
                raise ValueError("EXPERIMENT_HORIZON_CONTRADICTION")
            duration=int(detail[1])*(60 if detail[2]=="min" else 1)
            counts=[int(v or 0) for v in detail.groups()[2:]]
            if duration<=0 or duration in horizons or sum(counts)!=n:
                raise ValueError("EXPERIMENT_HORIZON_CONTRADICTION")
            horizons.add(duration)
        cases+=n
        cards+=1
    if cases!=retained:
        raise ValueError("EXPERIMENT_CASE_TOTAL_CONTRADICTION")
    return {"state":"RECONCILED","consistent":True,"cases":cases,"cards":cards,"measured_groups":int(totals[1])}

def metadata(item):
    progress={}
    statuses={}
    for block in [item["surface"]]+[d["content"] for d in item["dialogs"]]+item["disclosures"]:
        for _,state,_ in block["explained"]:
            if state:
                category=state if state in STATUSES else "OTHER"
                statuses[category]=statuses.get(category,0)+1
        for milestone,state,visible in block["progress"]:
            if re.fullmatch(r"M(?:[0-9]|10|11)",milestone):
                count=re.search(r"\b(\d{1,3}/\d{1,3}) criterios",visible)
                progress[milestone]=[state if state in STATUSES else "OTHER",count[1] if count else None]
    return {"milestones":progress,"visible_status_counts":statuses}

def routes_for(mode,release,ui):
    if mode=="signals":
        return [("/analitica/senales",release.CANONICAL_PATHS["/analitica/senales"],True)]
    if mode=="menus":
        routes=[(p,v,True) for p,v in release.CANONICAL_PATHS.items()]
        routes.extend((p,v,False) for p,v in release.SECONDARY_ROUTES.items())
        # Product releases may already enumerate these two read-only surfaces.
        present={p for p,_,_ in routes}
        routes.extend((p,"trading/resumen",False) for p in CONCEPTUAL_COMPARISONS
                      if p.startswith("/trading?inversion=cartera") and p not in present)
        routes.extend((p,v,False) for p,v in ui.RELATED.items()
            if p.startswith("/analitica/contrafactuales?channel=") and p not in release.SECONDARY_ROUTES and "&" not in p)
        return routes
    # Dedicated family/source workstream, distinct from menu coverage.
    from rc6_trader_dashboard.family_execution import FAMILIES,execution_url
    from rc6_trader_dashboard.family_sources import FAMILIES as sources
    return [(execution_url("/trading",f),"trading/resumen",False) for f in FAMILIES] + [
        ("/trading?family_view=fuentes&family="+f,"trading/resumen",False) for f in sources]

def navigate_signal_menu(page,base,release,row):
    """The target submenu exists only inside its actual primary analytics desk.

    Both steps must be proven main-frame menu clicks. The release audit helper
    may attempt a direct fallback, but we explicitly reject such a result.
    """
    parent={}
    release.audit_route(page,base,"/analitica",release.CANONICAL_PATHS["/analitica"],parent)
    row["via_parent_menu"]=parent.get("menu_click_verified") is True
    row["parent_navigation"]=parent.get("navigation")
    row["parent_menu_verified"]=parent.get("verified") is True and row["via_parent_menu"]
    if not row["parent_menu_verified"]:
        row["parent_navigation_failure"]=parent.get("menu_navigation_failure") or "ANALYTICS_PARENT_UNVERIFIED"
        raise ValueError("ANALYTICS_PARENT_MENU_UNVERIFIED")
    nav={}
    release.audit_route(page,base,"/analitica/senales",release.CANONICAL_PATHS["/analitica/senales"],nav)
    return nav


def inspect(page,base,deadline,output,snapshot,mode,release,ui,runtime,sql_before):
    paths=routes_for(mode,release,ui)
    output["expected"]=len(paths)
    page.goto(base+"/",wait_until="domcontentloaded",timeout=10000)
    for path,view,menu in paths:
        row={"path":path,"menu":menu,"verified":False,"evidence_scope":classify(path)}
        if mode=="menus" and path=="/en-vivo/capacidad":
            scope=row["evidence_scope"]
            scope["independently_compared_fields"]+= ("CURRENT_RECORDED_PAPER_INVENTORY_AND_TECHNICAL_CAP",
                "CURRENT_CAPACITY_CUT_BRACKET", "SECTOR_CONFIGURATION_AND_DATE_BOUNDED_NATIVE_BUY_BLOCKS")
            scope["source_classes"]+=("paper_future_positions", "paper_family_lifecycle", "paper_family_lifecycle_events",
                "paper_decisions", "RELEASE_COMMON_PAPER_CONFIGURATION")
        output["surface"].append(row)
        if time.monotonic()>=deadline:
            row["error"]="DEADLINE"
            continue
        try:
            if menu:
                if mode=="signals" and path=="/analitica/senales":
                    nav=navigate_signal_menu(page,base,release,row)
                else:
                    nav={}
                    release.audit_route(page,base,path,view,nav)
                row["via_menu"]=nav.get("menu_click_verified") is True
                if not(nav["verified"] and row["via_menu"]):
                    row["menu_navigation_failure"]=nav.get("menu_navigation_failure") or "MENU_TEXT_UNAVAILABLE"
                    raise ValueError("MENU_TEXT_UNAVAILABLE")
            elif not ui.read_related(page,base,path,view):
                raise ValueError("RELATED_TEXT_UNAVAILABLE")
            root=page.locator("#terminal-content")
            header=page.locator("#terminal-header")
            shadow_by_generation={}
            for device,width,height in (("desktop",1440,900),("tablet",800,1100)):
                page.set_viewport_size(dict(width=width,height=height))
                if time.monotonic()>=deadline:
                    raise ValueError("VIEW_DEADLINE")
                # Treasury pagination navigates the page; reset the exact first
                # page before the other viewport's observation.
                if device=="tablet" and path=="/trading/tesoreria":
                    page.goto(base+path,wait_until="domcontentloaded",timeout=8500)
                rows=row_expectations(root)
                evidence=ui.contents(page,root,deadline,table_reader=table_detail_expectations)
                table_contract=evidence["table_contract"]
                # Include the actual newly opened disclosure table rows in
                # the visible detail denominator; source scopes still use
                # the original canonical first-page rows.
                visible_rows={**rows}
                for table in table_contract:
                    for record in table["rows"]:
                        for button in record["buttons"]:
                            visible_rows.setdefault(button["target"],record["values"])
                summary=interpret(evidence,visible_rows,header.evaluate(ui.TEXT))
                summary["table_detail_contract"]=detail_title_and_table_coverage(table_contract,evidence)
                summary["table_detail_contract"].update(evidence["disclosure_table_census"])
                summary.update(metadata(evidence))
                summary["overflow"]=root.evaluate("n=>Math.max(0,document.documentElement.scrollWidth-window.innerWidth)")
                summary["unexplained_labels"]=root.evaluate(release.UNKNOWN_AUDIT)["unexplained"]
                if mode=="menus" and path=="/":
                    summary["sql"]=home(extract_cards(root),snapshot)
                elif mode=="menus" and path in ("/en-vivo/decisiones","/en-vivo/posiciones","/en-vivo/cierres","/analitica/salidas"):
                    from urllib.parse import urlsplit
                    summary["sql"]=ledger_row_witness(evidence,rows,snapshot,path,urlsplit(page.url).query)
                elif mode=="menus" and path=="/en-vivo/capacidad":
                    summary["sql"]=capacity(root,snapshot,sql_before,utc())
                elif mode=="menus" and path=="/analitica":
                    summary["sql"]=performance(root,snapshot)
                    summary["performance_scope"]=performance_scope_text(evidence["surface"]["text"],dialog_fields(evidence),snapshot)
                elif mode=="menus" and path in ("/trading","/universo","/universo/familias"):
                    summary["sql"]=family_scope(root,evidence,snapshot,path)
                elif mode in ("menus","signals") and path=="/analitica/senales":
                    generation=rendered_signal_generation(evidence,rows)
                    if generation not in shadow_by_generation:
                        shadow_by_generation[generation]=shadow_cut(runtime,generation)
                    summary["shadow_source"]=signals(evidence,rows,shadow_by_generation[generation])
                    summary["shadow_source"]["rendered_generation"]=generation
                    safe=shadow_by_generation[generation].get("real_orders_sent")
                    summary["shadow_source"]["current_real_orders_verified"]=type(safe) is int and safe==0
                elif mode=="menus" and path=="/trading/tesoreria":
                    summary["sql"]=fund_ledger(root,page,base,snapshot,deadline)
                if path in TRADER_NAV_SCOPE_ROUTES:
                    summary["trader_navigation_scope"]=trader_navigation_scope(root,evidence,path)
                if path in CONCEPTUAL_COMPARISONS:
                    summary["conceptual_navigation_scope"]=conceptual_navigation_scope(root,evidence,path)
                if path in ("/en-vivo/cierres","/en-vivo/posiciones","/analitica/salidas"):
                    summary["fi_scope"]=fi_detail_scope(evidence)
                if path=="/analitica/experimentos":
                    scope=root.locator("[data-experiment-lab]").evaluate("""n=>({summary:n.innerText,
                     retained:n.querySelector('[data-experiment-retained]')?.dataset.experimentRetained ?? null,
                     cards:[...n.querySelectorAll('[data-experiment-cases]')].map(card=>({
                         size:card.dataset.experimentCases, heading:card.querySelector('p').innerText,
                         items:[...card.querySelectorAll('li')].map(li=>li.innerText)}))})""")
                    summary["experiments"]=experiment_reconciliation(scope)
                summary["verified"]=(summary["verified"] and not(summary["overflow"] or summary["unexplained_labels"])
                    and summary["table_detail_contract"]["matched"]
                    and summary.get("sql",{"matched":True})["matched"]
                    and summary.get("shadow_source",{"matched":True})["matched"]
                    and summary.get("performance_scope",{"matched":True})["matched"]
                    and summary.get("fi_scope",{"matched":True})["matched"]
                    and summary.get("trader_navigation_scope",{"matched":True})["matched"]
                    and summary.get("conceptual_navigation_scope",{"matched":True})["matched"]
                    and summary.get("experiments",{"state":"RECONCILED"})["state"]=="RECONCILED"
                    and (path!="/sistema/validacion" or len(summary["milestones"])==12))
                row[device]=summary
                del evidence
            row["verified"]=all(row[d]["verified"] for d in ("desktop","tablet"))
        except Exception as error:
            # Exception type/line only; Playwright exception messages may include raw DOM.
            row.update(error=type(error).__name__,line=traceback.extract_tb(error.__traceback__)[-1].lineno)
            page.keyboard.press("Escape")
        finally:
            page.set_viewport_size(dict(width=1440,height=900))
            row["at"]=utc()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--runtime",required=True,type=Path)
    parser.add_argument("--receipt",required=True,type=Path)
    parser.add_argument("--mode",choices=("menus","families","signals"),default="menus")
    args=parser.parse_args()
    from scripts import rc6_dashboard_playwright_postdeploy as release
    import read_dashboard as ui  # exact existing helper of #328; no invocation of its stale main()
    output={"state":"NO_VERIFICADO","read_only":True,"scope":args.mode,"surface":[],"started":utc()}
    errors=[]
    try:
        runtime=release.decode_receipt(args.runtime.read_bytes())
        expected=release.coordinates(runtime)
        release.validate_runtime_receipt(runtime,expected,0)
        output.update({k:runtime[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")})
        before=sql_cut(runtime) if args.mode!="signals" else {"snapshot":None,"observed_at":None}
        output["sql_before"]=before["observed_at"]
        with release.dashboard_tunnel(expected,os.environ) as base, ui.sync_playwright() as api:
            deadline=time.monotonic()+release.PROXY_SECONDS-35
            with api.chromium.launch(channel="chrome") as browser:
                ctx=browser.new_context(viewport=dict(width=1440,height=900),service_workers="block",accept_downloads=False)
                ctx.route("**/*",lambda r:r.continue_() if r.request.method=="GET" and
                          r.request.url.startswith(base+"/") else r.abort())
                page=ctx.new_page()
                page.on("pageerror",lambda _:errors.append(1))
                page.set_default_timeout(4500)
                page.emulate_media(reduced_motion="reduce")
                inspect(page,base,deadline,output,before["snapshot"],args.mode,release,ui,runtime,before["observed_at"])
        if args.mode=="signals":
            output["sql_after"]=None
            output["sql_values_stable"]=None
            current_safety=all(row.get(device,{}).get("shadow_source",{}).get("current_real_orders_verified") is True
                for row in output["surface"] for device in ("desktop","tablet"))
            output["real_orders_sent"]=0 if current_safety and output["surface"] else None
            output["provider_requests_generated"]=0
        else:
            after=sql_cut(runtime)
            output["sql_after"]=after["observed_at"]
            output["sql_values_stable"]=before["snapshot"]==after["snapshot"]
            output["real_orders_sent"]=0
        output["sql_source_comparisons"]=sum("sql" in row.get(d,{}) for row in output["surface"] for d in ("desktop","tablet"))
        output["shadow_source_comparisons"]=sum("shadow_source" in row.get(d,{}) for row in output["surface"] for d in ("desktop","tablet"))
        if (not errors and (args.mode=="signals" and output["real_orders_sent"]==0
                            or args.mode!="signals" and output["sql_values_stable"])
                and len(output["surface"])==output["expected"]
                and all(row["verified"] for row in output["surface"])
                and (args.mode!="menus" or (output["sql_source_comparisons"]==22 and output["shadow_source_comparisons"]==2))
                and (args.mode!="signals" or (output["sql_source_comparisons"]==0 and output["shadow_source_comparisons"]==2))):
            output["state"]="VALIDADO_RUNTIME"
        # Text/DOM/field parity is NOT an independent SQL binding for every page.
        output["scope_limit"]="Visible text, controls, first ten detail buttons per visible table or all if fewer, actual dialog title/identity and row fields; exact numeric/clock/row parity and twenty-two SQL home/capacity (historical receipt plus independent current PAPER inventory/sector facts)/performance/fund/family-catalog/visible ledger and decision row comparisons and two SHADOW COLD signal comparisons for menus. FI receipt text checks cover only visible samples, not independent proof of atomic receipts. Trader navigation checks cover source labels, distinct activity/coverage/exit views, scope disclaimers, and exact owner links; they do not certify scanner or exit book values independently. Contract/evidence selection, historical series link/detail keys and portfolio/fixed-income CTA checks certify rendered scope only; an absent selected identity or missing comparable series remains unverified. Other business fields require their own source contracts."
        if args.mode=="signals":
            output["scope_limit"]="One actual menu route /analitica/senales, desktop/tablet, up to first ten visible rows. Exact immutable SHADOW generation and independent COLD recomputation; no other route or SQL comparison; no economic edge or entry authority."
    except Exception as error:
        output.update(error=type(error).__name__,line=traceback.extract_tb(error.__traceback__)[-1].lineno)
    finally:
        output["js_errors"]=len(errors)
        output["finished"]=utc()
        args.receipt.write_text(json.dumps(output,sort_keys=True,ensure_ascii=False,allow_nan=False)+"\n")
    print("SEMANTIC_AUDIT",output["state"],args.mode,len(output["surface"]),sum(x["verified"] for x in output["surface"]),len(errors))
    return 0 if output["state"]=="VALIDADO_RUNTIME" else 1

if __name__=="__main__":
    raise SystemExit(main())


