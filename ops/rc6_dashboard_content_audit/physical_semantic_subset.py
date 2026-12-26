#!/usr/bin/env python3
"""Exact installed PAPER semantic SQL subset, after the physical visual audit.

Only reuse the pinned earlier read-only SQL witness and semantic comparators.
No rearm, no COLD replay, no provider or broker call, no writes to DB or host
state. DOM and raw SQL values remain only in runner RAM; receipt has named
comparison flags, sample counts and reference coordinates, never values/IDs.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

import physical_trader_review as qa

LEGACY_SHA = "e9fd0b74487dcad1d0c63fba94e4c4c7eb35d768"
LEGACY_PATH = Path.cwd() / "semantic-audit" / "ops" / "rc6_dashboard_content_audit"
sys.path.insert(0, str(LEGACY_PATH))
import semantic_compare as compare
import semantic_sql as witness
import read_dashboard as ui

GROUPS = (
    ("/", "/en-vivo/decisiones", "/en-vivo/posiciones", "/en-vivo/cierres"),
    ("/analitica/salidas", "/en-vivo/capacidad", "/analitica"),
    ("/trading", "/universo", "/universo/familias"),
    ("/trading/tesoreria",),
)
ROW_PATHS = {"/en-vivo/decisiones", "/en-vivo/posiciones", "/en-vivo/cierres", "/analitica/salidas"}
FAMILY_PATHS = {"/trading", "/universo", "/universo/familias"}
COUNT_FIELDS = ("groups_compared", "groups_in_sql", "close_count", "currency_count",
                "records_read", "records_expected", "paper_families", "reference_families",
                "rows_expected", "rows_compared", "source_fields_compared",
                "rendered_provenance_fields", "reason_scope_gaps")
SAFE_STATES = {"OBSERVED", "EMPTY_SQL_CONFIRMED", "SOURCE_FILTER_SCOPE_UNVERIFIED",
               "ABSENT", "RELEASE_MISMATCH", "INVALID_FORMAT", "INVALID_FACT"}
SNAPSHOT_FIELDS = {"day", "latest_day", "balances", "open", "today", "latest", "book",
                   "capacity", "current_capacity", "catalog", "position_rows", "decision_rows"}
CHUNK_SECONDS = 120
TOTAL_SECONDS = 540
MAX_DETAILS = 64
MAX_GET = 56

def require(ok, reason):
    if not ok:
        raise ValueError(reason)

def utc():
    return datetime.now(timezone.utc).isoformat()

def sanitized(result):
    """Whitelist comparison flag names/types and nonnegative census only."""
    require(type(result) is dict and type(result.get("matched")) is bool
            and type(result.get("checks")) is dict and 0 < len(result["checks"]) <= 256,
            "SEMANTIC_COMPARATOR_CONTRACT")
    flags={}
    for key,value in result["checks"].items():
        require(isinstance(key,str) and re.fullmatch(r"[A-Za-zÀ-ÿ0-9_ ]{1,100}", key)
                and type(value) is bool, "SEMANTIC_COMPARATOR_FIELD")
        flags[key]=value
    out={"matched":result["matched"],"checks":flags,"failed_checks":[k for k,v in flags.items() if not v]}
    for key in COUNT_FIELDS:
        if key in result:
            value=result[key]
            require(type(value) is int and 0 <= value <= 10000000, "SEMANTIC_COUNT_CONTRACT")
            out[key]=value
    for key in ("state","receipt_state"):
        if key in result:
            require(result[key] in SAFE_STATES,"SEMANTIC_STATE_CONTRACT")
            out[key]=result[key]
    for key in ("current_inventory_and_sector_fields_matched","live_position_quota_certified"):
        if key in result:
            require(type(result[key]) is bool,"SEMANTIC_FLAG_CONTRACT")
            out[key]=result[key]
    require(not out["matched"] or all(flags.values()),"SEMANTIC_FALSE_GREEN")
    return out

def row_dialogs(page,root,deadline):
    """Same historical field reader, but only visible row-backed details for
    the seven SQL source views. Actual click and visible dialog facts required.
    Unlike old full visual routine, never expand unrelated disclosures.
    """
    rows=compare.row_expectations(root)
    require(type(rows) is dict and len(rows)<=MAX_DETAILS,"SEMANTIC_DETAIL_BOUND")
    item={"surface":root.evaluate(ui.TEXT),"dialogs":[]}
    for target in rows:
        require(time.monotonic()<deadline-4,"SEMANTIC_CHUNK_DEADLINE")
        require(isinstance(target,str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}",target),"SEMANTIC_DETAIL_TARGET")
        button=root.locator("button[data-detail-dialog][aria-controls="+json.dumps(target)+"]:visible")
        dialog=root.locator("dialog[id="+json.dumps(target)+"]")
        require(button.count()==1 and dialog.count()==1,"SEMANTIC_DETAIL_AMBIGUOUS")
        button.click(timeout=1500,no_wait_after=True)
        try:
            require(dialog.evaluate("d=>d.open&&d.matches(':modal')&&d.contains(document.activeElement)"),
                    "SEMANTIC_DETAIL_NOT_OPEN")
            proof=button.evaluate(qa.DETAIL_META,target)
            require(all(proof.get(k) is True for k in ("target","modal","focus","title","layout","fields_match",
                            "fact_fields_valid","text_present")),"SEMANTIC_DETAIL_DOM_PARITY")
            require(dialog.locator("details > summary").count()<=64,"SEMANTIC_DISCLOSURE_BOUND")
            expanded=ui.nested_details(dialog,deadline-4)
            try:
                item["dialogs"].append({"target":target,"content":dialog.evaluate(ui.TEXT)})
            finally:
                for control in reversed(expanded):
                    control.click(timeout=1500)
                    require(not control.locator("xpath=..").evaluate("d=>d.open"),"SEMANTIC_DISCLOSURE_RESTORE")
        finally:
            page.keyboard.press("Escape")
            require(not dialog.evaluate("d=>d.open") and button.evaluate("b=>document.activeElement===b"),
                    "SEMANTIC_DETAIL_NOT_CLOSED")
    require(len(item["dialogs"])==len(rows),"SEMANTIC_INCOMPLETE_DETAIL_SAMPLE")
    return rows,item

def compare_view(page, root, base, path, cut, deadline):
    snapshot=cut["snapshot"]
    if path=="/":
        raw=compare.home(compare.extract_cards(root),snapshot)
    elif path in ROW_PATHS:
        rows,item=row_dialogs(page,root,deadline)
        raw=compare.ledger_row_witness(item,rows,snapshot,path,urlsplit(page.url).query)
    elif path=="/en-vivo/capacidad":
        raw=compare.capacity(root,snapshot,cut["observed_at"],utc())
    elif path=="/analitica":
        raw=compare.performance(root,snapshot)
    elif path in FAMILY_PATHS:
        _,item=row_dialogs(page,root,deadline)
        raw=compare.family_scope(root,item,snapshot,path)
    elif path=="/trading/tesoreria":
        raw=compare.fund_ledger(root,page,base,snapshot,deadline)
    else:
        raise ValueError("SEMANTIC_SCOPE_UNKNOWN")
    return sanitized(raw)

def guarded_cut(runtime,expected,identity):
    require(qa.valid_date(expected["date_ar"]),"SEMANTIC_DATE_BOUND")
    require(qa.physical_guard(expected)==identity,"SEMANTIC_RUNTIME_CHANGED")
    cut=witness.sql_cut(runtime)
    require(qa.physical_guard(expected)==identity,"SEMANTIC_RUNTIME_CHANGED")
    require(cut.get("query_only") is True and type(cut.get("real_orders_sent")) is int
            and cut["real_orders_sent"]==0 and type(cut.get("snapshot")) is dict
            and set(cut["snapshot"])==SNAPSHOT_FIELDS and cut["snapshot"]["day"]==expected["date_ar"],
            "SEMANTIC_SQL_CUT_CONTRACT")
    return cut

def chunk(browser,expected,coords,identity,paths,cut,receipt):
    deadline=time.monotonic()+CHUNK_SECONDS
    require(qa.physical_guard(expected)==identity,"SEMANTIC_RUNTIME_CHANGED")
    request_count=blocked=0
    last_request=0.0
    with qa.visual.dashboard_tunnel(coords,os.environ) as base:
        ctx=browser.new_context(viewport=qa.VIEWPORTS["desktop"],service_workers="block",
                    accept_downloads=False,locale="es-AR",timezone_id="America/Argentina/Buenos_Aires")
        def restrict(route):
            nonlocal request_count,blocked,last_request
            if route.request.method!="GET" or urlsplit(route.request.url)[:2]!=urlsplit(base)[:2] or request_count>=MAX_GET:
                blocked+=1
                route.abort()
                return
            time.sleep(max(0,.25-(time.monotonic()-last_request)))
            last_request=time.monotonic()
            request_count+=1
            route.continue_()
        ctx.route("**/*",restrict)
        page=ctx.new_page()
        page.set_default_timeout(4000)
        errors=[]
        page.on("pageerror",lambda _:errors.append(True))
        try:
            for path in paths:
                row={"path":path,"navigation":"CANONICAL_GET_AFTER_ATTESTED_MENU_QA","viewports":{}}
                receipt["routes"].append(row)
                for device,size in qa.VIEWPORTS.items():
                    receipt["active_scope"]={"path":path,"viewport":device}
                    require(time.monotonic()<deadline-12,"SEMANTIC_CHUNK_DEADLINE")
                    page.set_viewport_size(size)
                    response=page.goto(base+path,wait_until="domcontentloaded",timeout=8000)
                    require(response and response.ok and response.headers.get("x-porota-projection")==qa.visual.PROJECTION_SCHEMA,
                            "SEMANTIC_VIEW_RESPONSE")
                    root=page.locator("#terminal-content")
                    require(root.is_visible() and root.get_attribute("data-view")=="/".join(qa.visual.CANONICAL_PATHS[path])
                            and page.locator("#porota-paper-mode").get_attribute("aria-label")=="MODO SIMULACIÓN PRODUCTIVA",
                            "SEMANTIC_VIEW_SCOPE")
                    row["viewports"][device]=compare_view(page,root,base,path,cut,deadline)
                row["matched"]=all(r["matched"] for r in row["viewports"].values())
            require(not errors and blocked==0,"SEMANTIC_BROWSER_NETWORK_OR_JS")
        finally:
            ctx.close()
    require(qa.physical_guard(expected)==identity,"SEMANTIC_RUNTIME_CHANGED")
    receipt["chunks"].append({"paths":list(paths),"requests":request_count,"before_after_guard":True})
    receipt.pop("active_scope",None)

def run(args):
    from playwright.sync_api import sync_playwright
    receipt={"schema":"rc6.physical-trader-semantic-subset.v1","state":"NO_VERIFICADO","read_only":True,
             "audit_source_sha":LEGACY_SHA,"raw_values_exported":False,"process_identifiers_exported":False,
             "full_trader_semantic_review":"NO_VERIFICADO","shadow_cold_comparison":"NOT_RUN_OUT_OF_SCOPE",
             "scope_limit":"Selected persisted PAPER source fields; no current provider book, trade authority, economic edge, full ledger or SHADOW learning proof",
             "routes":[],"chunks":[],"started":utc()}
    started=time.monotonic()
    try:
        expected=json.loads(args.binding.read_bytes())
        runtime=qa.decode_receipt(args.runtime.read_bytes())
        dashboard=qa.decode_dashboard_receipt(args.dashboard.read_bytes())
        download=json.loads(args.download.read_bytes())
        require(args.dom.stat().st_size<=8*1024*1024,"SEMANTIC_DOM_RECEIPT_SIZE")
        dom=json.loads(args.dom.read_bytes())
        require(qa.valid_date(expected["date_ar"]),"SEMANTIC_DATE_BOUND")
        require(all(runtime[k]==expected[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")),
                "SEMANTIC_RUNTIME_BINDING")
        require(download.get("schema")=="porota.release.download.v1" and
                all(download[k]==expected[k] for k in ("source_sha","source_tree","image_id")) and
                (download["run_id"],download["run_attempt"],download["artifact_id"],download["artifact_digest"])==
                (expected["predeploy_run_id"],expected["predeploy_run_attempt"],expected["predeploy_artifact_id"],expected["predeploy_digest"]),
                "SEMANTIC_PREDEPLOY_BINDING")
        coords=qa.visual.coordinates(runtime)
        qa.validate_runtime_receipt(runtime,coords,0)
        require(dashboard["state"]=="VERIFICADO" and all(dashboard.get(k)==v for k,v in coords.items()),
                "SEMANTIC_CANONICAL_GATE")
        require(dom.get("state")=="VALIDADO_RUNTIME_DOM_QA" and dom.get("coordinates")==coords and
                all(dom["binding"].get(k)==expected[k] for k in ("deployment_sha","source_sha","source_tree",
                      "image_id","attempt","date_ar","promotion_run_id","promotion_artifact_id","promotion_digest",
                      "predeploy_run_id","predeploy_run_attempt","predeploy_artifact_id","predeploy_digest")),
                "SEMANTIC_DOM_RECEIPT_BINDING")
        menu_paths={r["path"] for g in dom["chunks"] for r in g["routes"]
                    if r.get("navigation")=="REAL_MENU_CLICK" and set(r["screens"])==set(qa.VIEWPORTS)}
        paths=[p for group in GROUPS for p in group]
        require(len(paths)==len(set(paths))==11 and set(paths)<=menu_paths,"SEMANTIC_MENU_QA_SCOPE")
        expected["roles"]=runtime["roles"]
        receipt["coordinates"]=coords
        receipt["binding"]=dom["binding"]
        identity=qa.physical_guard(expected)  # never serialize process identity
        before=guarded_cut(runtime,expected,identity)
        receipt["sql_cut_before"]=before["observed_at"]
        with sync_playwright() as playwright, playwright.chromium.launch(channel="chrome") as browser:
            for group in GROUPS:
                require(qa.valid_date(expected["date_ar"]) and time.monotonic()-started<TOTAL_SECONDS-CHUNK_SECONDS,
                        "SEMANTIC_TOTAL_BUDGET_OR_DATE")
                chunk(browser,expected,coords,identity,group,before,receipt)
                time.sleep(2)
        after=guarded_cut(runtime,expected,identity)
        receipt["sql_cut_after"]=after["observed_at"]
        receipt["sql_values_stable"]=before["snapshot"]==after["snapshot"]
        receipt["unstable_sections"]=sorted(k for k in SNAPSHOT_FIELDS if before["snapshot"][k]!=after["snapshot"][k])
        receipt["sql_source_comparisons"]=sum(len(r["viewports"]) for r in receipt["routes"])
        receipt["matched_comparisons"]=sum(s["matched"] for r in receipt["routes"] for s in r["viewports"].values())
        receipt["process_identity_verified"]=True
        receipt["real_orders_sent"]=0
        require(receipt["sql_values_stable"],"SEMANTIC_SQL_BRACKET_CHANGED")
        require(len(receipt["routes"])==11 and receipt["sql_source_comparisons"]==22 and
                receipt["matched_comparisons"]==22,"SEMANTIC_COMPARISON_MISMATCH")
        receipt["state"]="VALIDADO_RUNTIME_SQL_SUBSET"
    except Exception as error:
        reason=str(error)
        receipt["reason"]=reason if isinstance(error,ValueError) and re.fullmatch(r"SEMANTIC_[A-Z0-9_]{1,100}",reason) else "SEMANTIC_RUNTIME_UNVERIFIED"
    finally:
        receipt["finished"]=utc()
        raw=json.dumps(receipt,allow_nan=False,separators=(",",":")).encode()
        require(len(raw)<=1048576,"SEMANTIC_RECEIPT_SIZE")
        args.output.write_bytes(raw+b"\n")
    return 0 if receipt["state"]=="VALIDADO_RUNTIME_SQL_SUBSET" else 1

def self_test():
    result=sanitized({"matched":False,"checks":{"row_1_clock":False,"paper_ACCIONES":True},"rows_compared":1,
                      "state":"OBSERVED","private":"SYNTHETIC-PRIVATE"})
    require(result["failed_checks"]==["row_1_clock"] and "SYNTHETIC-PRIVATE" not in json.dumps(result),"SEMANTIC_SELF_TEST")
    try:
        sanitized({"matched":True,"checks":{"row_1_clock":False}})
    except ValueError as error:
        require(str(error)=="SEMANTIC_FALSE_GREEN","SEMANTIC_SELF_TEST")
    else:
        raise ValueError("SEMANTIC_SELF_TEST")
    print("SEMANTIC_SUBSET_SMOKE_PASS")
    return 0

def main():
    if sys.argv[1:]==["--self-test"]:
        try:
            return self_test()
        except Exception:
            return 1
    p=argparse.ArgumentParser()
    for name in ("binding","runtime","dashboard","download","dom","output"):
        p.add_argument("--"+name,type=Path,required=True)
    try:
        return run(p.parse_args())
    except Exception:
        print("SEMANTIC_RECEIPT_FAILED",file=sys.stderr)
        return 1
if __name__=="__main__":
    raise SystemExit(main())
