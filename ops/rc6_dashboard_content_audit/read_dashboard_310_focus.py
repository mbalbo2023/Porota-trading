"""Bounded observational UI diagnostic on physically proven #310, never integral certification."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
import traceback
from urllib.parse import urlsplit

EXPECTED={
    "deployment_sha":"83dd407352c8cbdde078e740ebaa1e7e2f807467",
    "source_sha":"e28e11e3b85bf42b192b043f0ffcdb8b6340a389",
    "source_tree":"a9eb4b435b3a315be5f51280f2a9af242355bc28",
    "image_id":"sha256:6da6da0b36ff8a427b3d7d0dfb6c97640b575221195003d4e6f9f3a3cefdce6c",
    "attempt":"50859154228-1"}
ROUTES=("/en-vivo/capacidad","/en-vivo/decisiones","/universo/familias")
SOURCE_FIELDS={"/en-vivo/capacidad":("capacity","current_capacity"),
               "/en-vivo/decisiones":("decision_rows",),"/universo/familias":("catalog",)}
BROWSER_SECONDS=55
MAX_GETS=45

def utc():return datetime.now(timezone.utc).isoformat()

def require_physical_receipt(runtime):
    assert __debug__
    assert all(runtime[k]==v for k,v in EXPECTED.items())
    phases=runtime["deployment_phases"]
    assert runtime["state"]=="BLOQUEADO" and runtime["phase"]=="COMPLETE"
    assert phases["physical_installation"]["state"]=="DESPLEGADO"
    assert phases["initial_health"]["state"]=="VALIDADO_RUNTIME"
    assert phases["integral_audit"]["state"]=="BLOQUEADO" and phases["integral_audit"]["reason"]=="HOST_PROCEDURE_INCOMPLETE"
    assert runtime["operating_mode"]=="PRODUCTION_PAPER" and runtime["execution_mode"]=="SIMULATION"
    assert type(runtime["real_orders_sent"]) is int and runtime["real_orders_sent"]==0
    assert runtime["health"]["orders_guard"]=="BLOCKED" and runtime["health"]["dashboard"]=="healthy"
    assert runtime["health"]["observer"]=="running" and runtime["shadow_isolated"] is True
    assert runtime["cleanup"]["state"]=="COMPLETE"

def sql_cut(runtime,out,key):
    from semantic_sql import sql_cut as cut
    try:
        sample=cut(runtime)
        out[key]=sample["observed_at"]
        return sample
    except Exception as e:
        out[key]={"state":"NO_VERIFICADO","error":type(e).__name__}
        return None

def sanitized_navigation(nav):
    # The installed release helper creates only typed outcomes, counts and
    # aggregate timings. Never expose hrefs, URLs, exceptions or raw DOM.
    allowed=("menu_click_verified","navigation","menu_navigation_failure",
             "retained_filter_count","http_status","verified","failed_checks",
             "operational_strip_visible","menus","horizontal_overflow_px",
             "menu_event","unverified_labels")
    return {key:nav[key] for key in allowed if key in nav}

def menu_advertisement(page,base,path,release):
    link=page.locator(".subnav").get_by_role("link",name=release.NAVIGATION_LABELS[path],exact=True)
    count=link.count()
    visible=bool(count==1 and link.is_visible())
    href=link.get_attribute("href") if visible else None
    from urllib.parse import urljoin
    target=bool(href and urlsplit(urljoin(page.url,href))._replace(query="")==urlsplit(base+path))
    return {"matching_links":count,"visible":visible,"target_matches":target,
            "advertised":bool(visible and target)}

def source_scope_stable(path,before,after):
    keys=SOURCE_FIELDS[path]
    if not before or not after:return False
    a,b=before["snapshot"],after["snapshot"]
    return all(k in a and k in b and a[k]==b[k] for k in keys)

def audit_scoped(page,base,deadline,out,sql_before,release,ui):
    import semantic_visual_audit as sv
    from semantic_scope import classify
    from semantic_compare import (capacity,extract_cards,fund_ledger,home,interpret,
        performance,row_expectations,family_scope,fi_detail_scope,table_detail_expectations,
        detail_title_and_table_coverage,ledger_row_witness)
    snapshot=sql_before.get("snapshot") if sql_before else None
    page.goto(base+"/",wait_until="domcontentloaded",timeout=8500)
    for path in ROUTES:
        row={"path":path,"observation_complete":False,"evidence_scope":classify(path)}
        out["surfaces"].append(row)
        if time.monotonic()>=deadline:
            row["error"]="DEADLINE";continue
        try:
            # Explicitly open the primary menu first. audit_route only finds
            # a non-primary target in the *current* page's .subnav.
            parent="/"+path.split("/")[1]
            row["parent_path"]=parent
            parent_nav={}
            try:
                release.audit_route(page,base,parent,release.CANONICAL_PATHS[parent],parent_nav)
            finally:
                row["parent_navigation"]=sanitized_navigation(parent_nav)
            row["parent_menu_click_verified"]=parent_nav.get("menu_click_verified") is True
            if parent_nav.get("verified") is not True:
                row["parent_page_unverified"]=True
            row["submenu_advertisement"]=menu_advertisement(page,base,path,release)
            nav={}
            try:
                release.audit_route(page,base,path,release.CANONICAL_PATHS[path],nav)
            finally:
                row["submenu_navigation"]=sanitized_navigation(nav)
            row["submenu_click_verified"]=nav.get("menu_click_verified") is True
            row["via_menu"]=row["parent_menu_click_verified"] and row["submenu_click_verified"]
            row["direct_fallback"]=nav.get("navigation")=="DIRECT_FALLBACK"
            row["content_navigation_scope"]=("VISIBLE_MENU_PATH" if row["via_menu"] else
                "DIRECT_FALLBACK_ONLY" if row["direct_fallback"] else "SUBMENU_WITH_UNVERIFIED_PARENT")
            if not nav.get("verified"):
                row["target_page_unverified"]=True
                continue
            # Directly visited content is separately observed, never counted
            # as a successful visible menu path.
            root=page.locator("#terminal-content");header=page.locator("#terminal-header")
            for device,width,height in (("desktop",1440,900),("tablet",800,1100)):
                if time.monotonic()>=deadline:raise TimeoutError("VIEW_DEADLINE")
                page.set_viewport_size(dict(width=width,height=height))
                rows=row_expectations(root)
                evidence=ui.contents(page,root,deadline,table_reader=table_detail_expectations)
                table_contract=evidence["table_contract"]
                visible_rows={**rows}
                for table in table_contract:
                    for record in table["rows"]:
                        for button in record["buttons"]:
                            visible_rows.setdefault(button["target"],record["values"])
                summary=interpret(evidence,visible_rows,header.evaluate(ui.TEXT))
                summary["table_detail_contract"]=detail_title_and_table_coverage(table_contract,evidence)
                summary["table_detail_contract"].update(evidence["disclosure_table_census"])
                summary.update(sv.metadata(evidence))
                summary["overflow"]=root.evaluate("n=>Math.max(0,document.documentElement.scrollWidth-window.innerWidth)")
                summary["unexplained_labels"]=root.evaluate(release.UNKNOWN_AUDIT)["unexplained"]
                summary["render_and_detail_match"]=(summary["verified"] and not(summary["overflow"] or summary["unexplained_labels"]) and summary["table_detail_contract"]["matched"])
                # Preserve actual visual evidence even if this independent scope cannot be compared.
                try:
                    if snapshot is not None:
                        if path=="/en-vivo/capacidad":
                            summary["sql"]=capacity(root,snapshot,sql_before["observed_at"],utc())
                        elif path in ("/trading","/universo/familias"):
                            summary["sql"]=family_scope(root,evidence,snapshot,path)
                        elif path in ("/en-vivo/decisiones","/en-vivo/posiciones","/en-vivo/cierres"):
                            summary["sql"]=ledger_row_witness(evidence,rows,snapshot,path,urlsplit(page.url).query)
                        elif path=="/trading/tesoreria":
                            summary["sql"]=fund_ledger(root,page,base,snapshot,deadline)
                        else:summary["sql"]={"state":"NO_VERIFICADO","reason":"SCOPE_NOT_INDEPENDENTLY_BOUND"}
                    else:summary["sql"]={"state":"NO_VERIFICADO","reason":"SQL_CUT_UNAVAILABLE"}
                except Exception as e:
                    summary["sql"]={"state":"NO_VERIFICADO","error":type(e).__name__}
                if path in ("/en-vivo/cierres","/en-vivo/posiciones"):
                    summary["fi_scope"]=fi_detail_scope(evidence)
                summary["independent_sql_matched"]=summary["sql"].get("matched") is True
                # The full integral audit never uses this diagnostic as a substitute for VALIDADO_RUNTIME.
                summary.pop("verified",None)
                row[device]=summary
                del evidence
            row["observation_complete"]=all(d in row for d in ("desktop","tablet"))
        except Exception as e:
            row.update(error=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
            page.keyboard.press("Escape")
        finally:
            page.set_viewport_size(dict(width=1440,height=900))
            row["observed_at"]=utc()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--receipt",required=True,type=Path);p.add_argument("--out",required=True,type=Path)
    a=p.parse_args()
    from scripts import rc6_dashboard_playwright_postdeploy as release
    import read_dashboard as ui
    output={"scope":"PHYSICAL_SCOPE_ONLY_OBSERVATIONAL_NOT_RELEASE_CERTIFICATION","integral_audit":"BLOQUEADO",
            "rearm_authorized":False,"state":"NO_VERIFICADO","read_only":True,"provider_requests":0,
            "surfaces":[],"expected":len(ROUTES),"started":utc()}
    errors=[];http_count=0
    try:
        raw=a.receipt.read_bytes();runtime=release.decode_receipt(raw);require_physical_receipt(runtime)
        output.update(EXPECTED,receipt_sha256=hashlib.sha256(raw).hexdigest(),real_orders_sent=0)
        expected=release.coordinates(runtime)
        before=sql_cut(runtime,output,"sql_before")
        with release.dashboard_tunnel(expected,os.environ) as base,ui.sync_playwright() as api:
            deadline=time.monotonic()+BROWSER_SECONDS
            with api.chromium.launch(channel="chrome") as browser:
                ctx=browser.new_context(viewport=dict(width=1440,height=900),service_workers="block",accept_downloads=False)
                def route(r):
                    nonlocal http_count
                    if r.request.method=="GET" and r.request.url.startswith(base+"/") and http_count<MAX_GETS and time.monotonic()<deadline:
                        http_count+=1;r.continue_()
                    else:r.abort()
                ctx.route("**/*",route)
                page=ctx.new_page();page.set_default_timeout(4500)
                page.on("pageerror",lambda _:errors.append(1))
                page.emulate_media(reduced_motion="reduce")
                audit_scoped(page,base,deadline,output,before,release,ui)
        output["physical_tunnel_verified"]=True
        after=sql_cut(runtime,output,"sql_after") if before else None
        output["sql_values_stable"]=bool(before and after and before["snapshot"]==after["snapshot"])
        for row in output["surfaces"]:
            row["sql_scope_fields"]=list(SOURCE_FIELDS[row["path"]])
            row["sql_scope_stable"]=source_scope_stable(row["path"],before,after)
            row["sql_exact_parity_witness"]=bool(row["sql_scope_stable"] and
                row.get("desktop",{}).get("independent_sql_matched") is True and
                row.get("tablet",{}).get("independent_sql_matched") is True)
        output["verified_visible_menu_paths"]=sum(r.get("via_menu") is True for r in output["surfaces"])
        output["direct_fallback_pages"]=sum(r.get("direct_fallback") is True for r in output["surfaces"])
        output["sql_exact_parity_witness_views"]=sum(r["sql_exact_parity_witness"] for r in output["surfaces"])
        output["state"]="OBSERVED" if any(r["observation_complete"] for r in output["surfaces"]) else "NO_VERIFICADO"
        output["scope_complete"]=len(output["surfaces"])==len(ROUTES) and all(r["observation_complete"] for r in output["surfaces"])
        output["matched_visual_views"]=sum(bool(r.get("desktop",{}).get("render_and_detail_match")) and bool(r.get("tablet",{}).get("render_and_detail_match")) for r in output["surfaces"])
        output["sql_matching_views_observed"]=sum(bool(r.get("desktop",{}).get("independent_sql_matched")) and bool(r.get("tablet",{}).get("independent_sql_matched")) for r in output["surfaces"])
        output["scope_limit"]="Three selected menus only; parent and submenu click outcomes are separate from direct page content. First-ten titles/value/clock/detail interactions; exact SQL parity only when relevant source fields remain unchanged across both cuts. No human screenshot reading or total runtime certification."
    except Exception as e:
        output.update(error=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
    finally:
        output.update(js_errors=len(errors),http_gets=http_count,finished=utc())
        a.out.write_text(json.dumps(output,sort_keys=True,allow_nan=False,ensure_ascii=False)+"\n")
    print("PHYSICAL_DASHBOARD_OBSERVATION",output["state"],"views",len(output["surfaces"]),"visual_matched",output.get("matched_visual_views"),"sql_matched_observed",output.get("sql_matching_views_observed"),"menu_paths",output.get("verified_visible_menu_paths"),"sql_stable_matched",output.get("sql_exact_parity_witness_views"),"integral",output["integral_audit"])
    return 0 if output["state"]=="OBSERVED" and output.get("scope_complete") is True and not errors else 1
if __name__=="__main__":raise SystemExit(main())
