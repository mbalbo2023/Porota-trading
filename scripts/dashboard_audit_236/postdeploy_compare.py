"""Reconcile exact dated screenshots and live UI scope without disclosing account data."""
import json
from pathlib import Path
import sys
from datetime import datetime,timezone
from zoneinfo import ZoneInfo


def weekly_retired(census):
    if (census.get("entire_registry") is not True or not census.get("receipt_at")
            or not census.get("type_columns") or not census.get("clock_columns")):
        return False
    counts = census.get("registry", {})
    ia = census.get("ia_semanal", {})
    buckets = ("before_receipt", "at_or_after_receipt", "missing_clock", "unclassified_clock")
    fields = (*buckets, "total", "rows_with_invalid_clock")
    for part in (counts, ia):
        if not isinstance(part, dict) or any(type(part.get(key)) is not int or part[key] < 0 for key in fields):
            return False
        if (sum(part[key] for key in buckets) != part["total"] or not
                part["unclassified_clock"] <= part["rows_with_invalid_clock"] <= part["unclassified_clock"] + part["at_or_after_receipt"]):
            return False
    return (type(census.get("registry_rows")) is int and counts["total"] == census["registry_rows"]
            and all(ia[key] <= counts[key] for key in fields)
            and ia["at_or_after_receipt"] == ia["missing_clock"] == ia["rows_with_invalid_clock"] == 0)


def compare(desktop, tablet, source, tail=None):
    tail = tail or {}
    checks={}
    def add(name, condition, **evidence):
        checks[name]={"state":"PASS" if condition is True else "NO_VERIFICADO", **evidence}
    live=source.get("evidence",{})
    t=tablet.get("historical",{})
    rows=tablet.get("routes",[])
    routes={r["path"]:r for r in rows}
    coverage=tablet.get("coverage",{})
    pin=tablet.get("pin")
    add("physical",bool(pin and pin==source.get("pin") and all(desktop.get(k)==pin[k] for k in ("source_sha","source_tree","image_id","attempt"))
                        and all(row.get("pin")==pin and row.get("guard")=="BLOCKED" and type(row.get("real_orders_sent")) is int
                                and row["real_orders_sent"]==0 for row in (source,tail))))
    add("desktop",desktop.get("state")=="VERIFICADO",canonical_rendered=len(desktop.get("routes",[])),
        first_page_detail=desktop.get("first_page_details",{}),generic_labels=desktop.get("unverified_labels",{}).get("total"))
    n=coverage.get("canonical_expected",0)
    add("tablet",bool(n and n==len(routes)==coverage.get("clicked_menu")==coverage.get("canonical_rendered")==coverage.get("orders_zero") and
                      coverage.get("detail_expected")==coverage.get("detail_opened")==coverage.get("detail_closed_and_focused") and
                      all(t.get("verified") and not t.get("javascript_errors") and not t.get("blocked_requests") for t in tablet.get("tunnels",[]))),**coverage)
    sql_list=live.get("historical_holds",{}).get("rows",[])
    pit={(i["symbol"],datetime.fromisoformat(i["requested_utc"]).astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).strftime("%H:%M:%S")):i for i in sql_list}
    holds=[]
    for r in t.get("holds",[]):
        d=r.get("detail",{}); raw=pit.get((r["symbol"],r["clock_art"]),{})
        match=raw["rows"][0] if raw.get("matched")==1 and raw.get("rows") else {}
        holds.append({"symbol":r["symbol"],"clock_art":r["clock_art"],"reason":match.get("reason"),
                      "proof":r.get("sql_matches")==1 and match.get("pit_currency")=="ARS" and not match.get("factual_gate_row",True)
                              and d.get("decision_reason")==match.get("reason") and all(d.get(k) for k in ("opened","closed","focus_restored","source_pit","currency_ars","economics_skipped")),
                      "image":d.get("image")})
    add("eleven_historical_holds",len(holds)==11 and len(pit)==11 and all(h["proof"] for h in holds),cases=holds)
    source_pos=live.get("historical_excursions",{}).get("positions",{})
    for symbol in ("SUPV","CEPU"):
        d=next((r.get("detail",{}) for r in t.get("stops",[]) if r.get("symbol")==symbol),{})
        native=source_pos.get(symbol,{})
        # Different snapshots can be retained later. Counts below are observed denominators, never invented results.
        ok=all(d.get(k) for k in ("opened","mfe_measured","mae_measured","trigger_historical_gap","book_coverage","stop_factual")) and (
           native.get("native_relative_mfe_measured") and native.get("native_relative_mae_measured"))
        same_count=(d.get("observed_book_count")==native.get("native_observations_used")
                    if type(d.get("observed_book_count")) is int else None)
        add("historical_stop_"+symbol,bool(ok and same_count),native_book_count=native.get("native_observations_used"),
            dashboard_book_count=d.get("observed_book_count"),same_count=same_count,observed_portion_only=True,
            first_trigger_absence_explained=bool(d.get("trigger_historical_gap")),image=d.get("image"))
    a=t.get("ggal_reference",{})
    add("ggal_reference",bool(a.get("reason") and a.get("source") and a.get("bars_in_view") and
                              a.get("comparable") is False and a.get("suggestion") is False),
        photo_236_bars=218,current_coverage=a.get("bars_in_view"),current_source_coverage=a,image="ggal-reference.png")
    selector=t.get("annual_selector",{})
    add("annual_selector_navigation",bool(selector.get("selector_link_opened") and
        (selector.get("contractual_report") if selector.get("contractual_links_on_page") else selector.get("reference_only"))),
        selection=selector,contractual_control=("OBSERVED" if selector.get("contractual_report") else "NOT_PRESENT_ON_SELECTED_PAGE"))
    report=live.get("report_registry",{})
    final_report=tail.get("evidence",{}).get("report_registry",{})
    ui=routes.get("/analitica/reportes",{}).get("weekly_ia_rows")
    add("weekly_ai_retirement",type(ui) is int and ui==0 and weekly_retired(report) and weekly_retired(final_report)
        and report["receipt_at"]==final_report["receipt_at"], visible_ia_rows=ui, initial=report, final=final_report,
        initial_snapshot_at=source.get("observed_at"), final_snapshot_at=tail.get("observed_at"))
    dialogs=routes.get("/sistema/validacion",{}).get("dialogs",[])
    milestones={d["milestone"]:d for d in dialogs if "milestone" in d}
    add("milestone_details",all(code in milestones and all(milestones[code].get(k) for k in ("opened","closed","focus_restored",
        "next_window_present","campaign_scope_present","campaign_release_present")) for code in ("M"+str(n) for n in range(12))) and
        bool(milestones.get("M11",{}).get("m11_blocked")),opened=sorted(milestones),m0_image=milestones.get("M0",{}).get("image"),
        m1_image=milestones.get("M1",{}).get("image"),source_cut=live.get("validation",{}))
    shadow=live.get("shadow",{}); contexts={p:row["shadow_context"] for p,row in routes.items() if "shadow_context" in row}
    end_shadow=tail.get("evidence",{}).get("shadow",{})
    initial_scope=(shadow.get("live"),shadow.get("phase"))
    end_scope=(end_shadow.get("live"),end_shadow.get("phase"))
    live_open=initial_scope==("LIVE_SELECTION","OPEN")
    live_page=contexts.get("/en-vivo",{})
    binding_visible=(live_page.get("live_labeled") and live_page.get("exit_priority")) if live_open else any(
        c.get("no_current_explained") or c.get("history_labeled") for c in contexts.values())
    add("shadow_sources_and_bounds",bool(initial_scope==end_scope and all(
        x.get("scope")=="LATEST_OVERWRITABLE_ARTIFACTS" and x.get("live") not in (None,"OTHER") for x in (shadow,end_shadow))
        and len(contexts)>=4 and binding_visible),source_live=shadow.get("live"),source_live_at=shadow.get("live_at"),
        source_phase=shadow.get("phase"),prior_artifact=shadow.get("historical"),prior_artifact_at=shadow.get("historical_at"),
        final_live=end_shadow.get("live"),final_live_at=end_shadow.get("live_at"),final_phase=end_shadow.get("phase"),
        same_phase_at_both_reads=initial_scope==end_scope,views=contexts)
    return {"schema":"porota.postdeploy.comparison.v1","completed_at":datetime.now(timezone.utc).isoformat(),"pin":pin,
            "checks":checks,"pending":[k for k,v in checks.items() if v["state"]!="PASS"]}


if __name__=="__main__":
    folder=Path(sys.argv[1])
    def load(name):
        f=folder/name
        return json.loads(f.read_text()) if f.is_file() else {}
    result=compare(load("desktop.json"),load("tablet.json"),load("source.json"),load("source-tail.json"))
    (folder/"comparison.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:v["state"] for k,v in result["checks"].items()}))
    sys.exit(1 if result["pending"] else 0)
