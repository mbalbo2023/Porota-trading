"""Fixed-case read-only Trader source/render receipts, never deployment authority.

The existing bridges each own a separate SQLite transaction. This adapter
projects only typed, bounded aggregate facts; HTML and raw bridge objects do
not leave capture_case. Environment identity is compared to caller metadata,
not authenticated runtime custody. A further host/browser adapter is needed.
"""
from datetime import datetime, timezone
import hashlib
from importlib import import_module
import json
import os
import re

from bs_instrument_contracts import CASH_CURRENCIES, FAMILIES

SCHEMA="rc6.trader-bounded-postflight-case.v1"
AGGREGATE_SCHEMA="rc6.trader-bounded-postflight.v1"
SCOPE="SEPARATE_BOUNDED_SQL_RENDER_CAPTURES_ONLY"
UNKNOWN="NO_VERIFICADO"
OBSERVED="OBSERVED"
BLOCKED="BLOQUEADO"
STATES={UNKNOWN,OBSERVED,BLOCKED}
RELEASE_SCOPE="CONTAINER_ENV_COMPARISON_NOT_RUNTIME_ATTESTATION"
LIMIT=10
MAX_FIELDS=1024
MAX_COUNT=2**63-1
MAX_DOCUMENT=2*1024**2
DIGEST_KEYS=("cut_sha256","source_revision_sha256","document_sha256","capture_sha256")
# Pinned public schema and static route labels. The host validator imports
# this module without importing the dashboard/projection or runtime packages.
BASE={
    "positions":("rc6.trader-position-same-cut-render.v1","/riesgo/posiciones","positions"),
    "risk":("rc6.trader-risk-balance-same-cut-render.v1","/riesgo","risk"),
    "fci":("rc6.trader-fci-native-same-cut-render.v1","/trading/tesoreria","fci"),
    "decision":("rc6.trader-decisions-same-cut-render.v1","/en-vivo/decisiones","decision"),
    "capacity":("rc6.trader-capacity-same-cut-render.v1","/en-vivo/capacidad","capacity"),
    "budget":("rc6.trader-fci-budget-same-cut-render.v1","/riesgo","budget"),
    "fixed-income":("rc6.trader-fixed-income-catalogue-same-cut-render.v1","/trading/renta-fija","fixed-income"),
    "scalping":("rc6.trader-scalping-same-cut-render.v1","/trading/scalping","scalping"),
}
CASES={**BASE,**{"family-"+v:("rc6.trader-family-catalogue-same-cut-render.v1","/instrumentos","family") for v in sorted(FAMILIES)},
       **{"cash-"+v:("rc6.trader-cash-receipts-same-cut-render.v1","/riesgo","cash") for v in sorted(CASH_CURRENCIES)},
       "signals":("rc6.trader-native-signals-same-cut-render.v1","/analitica/senales","decision")}
CASE_IDS=tuple(CASES)
# Explicit source producers, never inferred from DOM or case prefixes at runtime.
PRIVATE_FIELD_CASES=frozenset({"positions","fixed-income","scalping","decision","signals",*("family-"+v for v in FAMILIES)})
COMPONENT_KEYS={
    "positions":("bounded_source_render",),
    "risk":("bounded_source_render","financial_reconciliation"),
    "fci":("bounded_source_render",),
    "decision":("bounded_source_render","sampled_native_gate_schema"),
    "capacity":("bounded_source_render","global","sector"),
    "budget":("bounded_source_render","budget_source"),
    "fixed-income":("bounded_source_render",),
    "scalping":("bounded_source_render","worker_diagnostic"),
    "family":("bounded_source_render",),
    "cash":("bounded_source_render",),
}
MEASUREMENT_KEYS={
    "positions":("residual_quantity_matches",),
    "risk":(),
    "fci":("unverified_narrative_fields",),
    "decision":("population_native","population_paper","population_legacy","page_native","page_paper","page_legacy",
                "gate_recorded","buy_candidate_without_gate","hold_without_gate","other_no_gate","schema_unverified",
                "native_exact_quote_receipts","native_first_capture_receipts"),
    "capacity":("spot","futures","funds","global_total","global_fields","sector_blocks","sector_groups"),
    "budget":("reserve_fields","budget_fields","unverified_nav_fields"),
    "fixed-income":("settlement_source_matches","nominal_convention_matches","price_convention_matches"),
    "scalping":("worker_variant_total","worker_variant_sampled","worker_variant_render_matches",
                "worker_evaluated_count","worker_cycle_count"),
    "family":("candidate_eligible","candidate_blocked","candidate_pending","iol_fresh","iol_stale","iol_blocked",
              "iol_unverified","market_fresh","market_stale","market_unverified"),
    "cash":(),
}
SAMPLE_KEYS={"sample_id","sample_kind","total_rows","sampled_rows","matched_details",
             "row_source_field_matches","dialog_source_field_matches","detail_field_counts"}
CASE_KEYS={"schema","scope","case","bridge_schema","route","state","reason","source_sha","source_tree",
           "release_identity_scope","observed_at","read_only","query_only","snapshot_transaction",
           "real_orders_sent","provider_requests","source_scope_complete","admission_authority",
           "universal_sql_state","browser_same_document_state","runtime_binding_state","components",
           "measurements","samples","digests","receipt_sha256"}
REASONS={"BRIDGE_BLOCKED","BRIDGE_UNVERIFIED","BRIDGE_CONTRACT_INVALID",
         "RELEASE_IDENTITY_MISMATCH","CAPTURE_UNAVAILABLE","CUT_UNVERIFIED"}


def _check(condition):
    if not condition:
        raise ValueError("BRIDGE_CONTRACT_INVALID")


def _count(value,high=MAX_COUNT):
    return type(value) is int and 0<=value<=high


def _sha(value,width):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{"+str(width)+"}",value) is not None and value!="0"*width


def _clock(value):
    if type(value) is not str or not 20<=len(value)<=40:
        return None
    try:
        stamp=datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc) if stamp.utcoffset() is not None else None
    except (ValueError,OverflowError):
        return None


def _expected(sha,tree):
    return _sha(sha,40) and _sha(tree,40)


def _actual():
    return tuple(v if _sha(v,40) else None for v in
                 (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA")))


def _receipt_digest(receipt):
    # Canonical case/data checksum, NOT authentication or producer proof.
    material={k:v for k,v in receipt.items() if k!="receipt_sha256"}
    return hashlib.sha256(b"rc6-bounded-postflight-case-v1\0"+json.dumps(
        material,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def _seal(receipt):
    receipt["receipt_sha256"]=_receipt_digest(receipt)
    return receipt


def _base(case,at,actual,*,state=UNKNOWN,reason=None):
    schema,route,kind=CASES[case]
    return _seal({"schema":SCHEMA,"scope":SCOPE,"case":case,"bridge_schema":schema,"route":route,
            "state":state,"reason":reason,"source_sha":actual[0],"source_tree":actual[1],
            "release_identity_scope":RELEASE_SCOPE,"observed_at":at,"read_only":True,"query_only":False,
            "snapshot_transaction":False,"real_orders_sent":None,"provider_requests":0,
            "source_scope_complete":False,"admission_authority":False,"universal_sql_state":UNKNOWN,
            "browser_same_document_state":UNKNOWN,"runtime_binding_state":UNKNOWN,
            "components":dict.fromkeys(COMPONENT_KEYS[kind],UNKNOWN),
            "measurements":dict.fromkeys(MEASUREMENT_KEYS[kind],None),"samples":[],"digests":None})


def _capture_bridge(database,case,cut,sha,tree,*,private_fields_sink=None):
    """Fixed call graph; no caller-defined route, page, SQL, or private filter."""
    calls={
        "positions":("position","capture_position_render",{"expected_release_sha":sha,"expected_release_tree":tree}),
        "risk":("risk","capture_risk_render",{}),"fci":("fci","capture_fci_render",{}),
        "decision":("decision","capture_decision_render",{}),"signals":("decision","capture_signal_render",{}),"capacity":("capacity","capture_capacity_render",{}),
        "budget":("fci_budget","capture_fci_budget_render",{}),
        "fixed-income":("fixed_income","capture_fixed_income_render",{}),
        "scalping":("scalping","capture_scalping_render",{}),
        **{"family-"+v:("family","capture_family_render",{"family":v}) for v in FAMILIES},
        **{"cash-"+v:("risk","capture_cash_receipts_render",{"currency":v}) for v in CASH_CURRENCIES}}
    module,name,params=calls[case]
    if private_fields_sink is not None:
        if case not in PRIVATE_FIELD_CASES or not callable(private_fields_sink):
            raise ValueError("CASE_SCOPE")
        params.update(private_fields_sink=private_fields_sink,expected_release_sha=sha,expected_release_tree=tree)
    fn=getattr(import_module("scripts.rc6_trader_same_cut_"+module+"_render"),name)
    return fn(database,now=cut,**params)


def _sample(sample_id,sample_kind,total,sampled,matched,row_fields,detail_fields,counts):
    # matched_details counts the sampled detail containers for which the
    # bridge checked its explicit subset, NOT entire independently sourced
    # detail values. The separate field numerator and denominator carry that
    # limitation; fixed-income has no full-field denominator.
    return {"sample_id":sample_id,"sample_kind":sample_kind,"total_rows":total,"sampled_rows":sampled,
            "matched_details":matched,"row_source_field_matches":row_fields,
            "dialog_source_field_matches":detail_fields,"detail_field_counts":counts}


def _sample_ids(kind):
    if kind in ("capacity","budget"):
        return ()
    if kind=="fci":
        return ("active","redeemed")
    return ("main-table",)


def _sample_valid(sample,kind,name):
    if type(sample) is not dict or set(sample)!=SAMPLE_KEYS or sample["sample_id"]!=name:
        return False
    total,n,matched,rf,df,counts=(sample[k] for k in ("total_rows","sampled_rows","matched_details",
                                                      "row_source_field_matches","dialog_source_field_matches",
                                                      "detail_field_counts"))
    if (sample["sample_kind"]!=("MOVEMENT_GROUP_DISCLOSURE" if kind=="fci" else "TABLE_ROW_DIALOG")
            or not _count(total) or not _count(n,LIMIT) or n!=min(LIMIT,total)
            or not _count(matched,LIMIT) or matched!=n
            or not _count(df,MAX_FIELDS*n)):
        return False
    if kind=="fci":
        if rf is not None: return False
    elif not _count(rf,MAX_FIELDS*n) or df<rf or (n and rf<n):
        return False
    if kind=="fixed-income":
        if (type(counts) is not list or len(counts)!=n or any(not _count(v,MAX_FIELDS) or v==0 for v in counts)
                or df>sum(counts) or rf!=5*n or not 5*n<=df<=8*n): return False
    elif (type(counts) is not list or len(counts)!=n
          or any(not _count(v,MAX_FIELDS) or v==0 for v in counts) or df>sum(counts)
          or (n and df<n)):
        return False
    if kind=="positions":
        return rf==5*n and 15*n<=df<=16*n
    if kind=="risk":
        return 7*n<=rf<=8*n and 13*n<=df<=16*n and counts==[16]*n and total<=len(CASH_CURRENCIES)
    if kind=="cash":
        return rf==7*n and df==14*n and counts==[14]*n
    if kind in ("family","scalping"):
        return 5*n<=rf<=6*n and df>=5*n
    if kind=="decision":
        return 3*n<=rf<=6*n
    return True


def _position_digests(raw,receipt,sha,tree):
    records=receipt.get("coverage_source_evidence")
    _check(type(records) is list and len(records)==2 and
           {record.get("viewport") for record in records}=={"desktop","tablet"})
    n=receipt["sampled_rows"]
    first=None
    for record in records:
        _check(type(record) is dict and record.get("route")==CASES["positions"][1] and
               record.get("variant")=="default" and record.get("complete") is False and
               record.get("truncated") is False and type(record.get("tables")) is list and len(record["tables"])==1)
        table=record["tables"][0];capture=record["capture"]
        _check(type(table) is dict and table.get("table_id")=="main-table" and table.get("source_kind")=="SQL"
               and table.get("complete") is False and table.get("truncated") is False
               and table.get("independent_read_only") is True and table.get("total_rows")==receipt["total_rows"]
               and type(table.get("rows")) is list and len(table["rows"])==n
               and capture.get("release_sha")==sha and capture.get("release_tree")==tree)
        for i,row in enumerate(table["rows"]):
            _check(type(row) is dict and set(row)=={"ordinal","row_fields","detail_fields"} and
                   type(row["ordinal"]) is int and row["ordinal"]==i and type(row["row_fields"]) is int and
                   row["row_fields"]==5 and type(row["detail_fields"]) is int and row["detail_fields"] in (15,16))
        _check(sum(row["detail_fields"] for row in table["rows"])==receipt["dialog_field_matches"])
        hashes={k:capture[k] for k in DIGEST_KEYS if k!="source_revision_sha256"}
        hashes["source_revision_sha256"]=table["source_revision_sha256"]
        if first is None: first=hashes
        else: _check(hashes==first)
    _check(first["document_sha256"]==receipt["document_sha256"]==hashlib.sha256(raw).hexdigest())
    return first


def _observed(case,bridge,raw,receipt):
    schema,route,kind=CASES[case]
    _check(type(raw) is bytes and 0<len(raw)<=MAX_DOCUMENT and
           bridge.get("read_only") is True and bridge.get("query_only") is True and
           bridge.get("snapshot_transaction") is True and type(bridge.get("real_orders_sent")) is int and
           bridge["real_orders_sent"]==0 and bridge.get("universal_sql_state")==UNKNOWN and
           bridge.get("browser_same_document_state")==UNKNOWN and bridge.get("runtime_binding_state")==UNKNOWN and
           bridge.get("source_scope_complete") is False and bridge.get("admission_authority",False) is False and
           bridge.get("provider_requests",0)==0 and type(bridge.get("provider_requests",0)) is int and
           bridge.get("reason") is None and bridge.get("document_sha256")==hashlib.sha256(raw).hexdigest())
    if kind=="family":
        _check(bridge.get("family")==case.removeprefix("family-"))
    if kind=="cash":
        # Recheck the exact transient selector before attaching our static
        # currency case; the existing bridge's aggregate excludes currency.
        from scripts import rc6_trader_same_cut_position_render as position
        parser=position.TableParser("cash-currency",target_tag="select")
        selected=position.sole(o for o in parser.result(raw.decode("utf-8")).elements("option") if "selected" in o.attrs)
        _check(selected.attrs.get("value")==case.removeprefix("cash-"))
    if kind=="positions":
        digests=_position_digests(raw,bridge,receipt["source_sha"],receipt["source_tree"])
    else:
        digests={key:bridge[key] for key in DIGEST_KEYS}
    _check(all(_sha(v,64) for v in digests.values()))
    receipt.update(state=OBSERVED,reason=None,query_only=True,snapshot_transaction=True,real_orders_sent=0,digests=digests)
    receipt["components"]["bounded_source_render"]=OBSERVED
    metrics=receipt["measurements"]
    if kind=="fci":
        _check(bridge.get("malformed_root_count")==0 and type(bridge.get("malformed_root_count")) is int
               and bridge.get("observable_identity_unique") is True)
        hints=0
        for name in _sample_ids(kind):
            group=bridge[name]
            total,n=group["total"],group["sampled"]
            _check(_count(n,LIMIT) and group.get("page_offset")==0 and type(group.get("page_offset")) is int
                and type(group.get("page_limit")) is int and group["page_limit"]==LIMIT and group.get("pager_parity") is True
                and all(type(group.get(k)) is int and group[k]==n for k in ("visible_rows","source_matched","summary_row_matches"))
                and all(type(group.get(k)) is int and group[k]==0 for k in ("unknown","blocked")))
            rendered,matched=group["rendered_details"],group["matched_details"]
            _check(type(rendered) is list and type(matched) is list and len(rendered)==len(matched)==n and
                   all(_count(a,MAX_FIELDS) and _count(b,MAX_FIELDS) and 0<b<=a for a,b in zip(rendered,matched)))
            _check(_count(group["unverified_narrative_fields"],MAX_FIELDS*n) and
                   group["unverified_narrative_fields"]==sum(rendered)-sum(matched))
            hints+=group["unverified_narrative_fields"]
            receipt["samples"].append(_sample(name,"MOVEMENT_GROUP_DISCLOSURE",total,n,n,None,sum(matched),list(rendered)))
        metrics["unverified_narrative_fields"]=hints
    elif kind=="capacity":
        _check(all(bridge.get(k)==OBSERVED for k in ("global_source_state","global_render_state","sector_source_state","sector_render_state"))
               and bridge.get("detail_rows_applicable") is False and bridge.get("sampled_detail_rows") is None)
        inv=bridge["global_inventory"]
        _check(type(inv) is dict and set(inv)=={"spot","futures","funds","total"})
        metrics.update(spot=inv["spot"],futures=inv["futures"],funds=inv["funds"],global_total=inv["total"],
                       global_fields=bridge["global_sql_render_matches"],sector_blocks=bridge["sector_blocks"],
                       sector_groups=bridge["sector_group_count"])
        _check(bridge.get("sector_sql_render_group_matches")==metrics["sector_groups"])
        receipt["components"].update({"global":OBSERVED,"sector":OBSERVED})
    elif kind=="budget":
        from scripts.rc6_trader_fci_budget_audit import acceptable_fci_budget
        source=bridge["budget_source"]
        _check(acceptable_fci_budget(source) and bridge.get("render_state")==OBSERVED
               and bridge.get("threshold_notice_state")=="MATCHED")
        metrics.update(reserve_fields=bridge["reserve_fields_matched"],budget_fields=bridge["budget_fields_matched"],
                       unverified_nav_fields=bridge["unverified_nav_fields_rendered"])
        receipt["components"]["budget_source"]=source["state"]
    else:
        total,n=bridge["total_rows"],bridge["sampled_rows"]
        _check(_count(n,LIMIT) and type(bridge.get("page_offset")) is int and bridge["page_offset"]==0
               and type(bridge.get("page_limit")) is int and bridge["page_limit"]==LIMIT
               and type(bridge.get("visible_rows")) is int and bridge["visible_rows"]==n
               and bridge.get("pager_parity") is True and bridge.get("table_id")=="main-table")
        if kind not in ("risk","cash"):
            _check(all(type(bridge.get(key)) is int and bridge[key]==n for key in ("row_identity_matches","dialog_identity_matches")))
        if kind=="positions":
            rf,df,counts=bridge["row_field_matches"],bridge["dialog_field_matches"],bridge["full_detail_field_counts"]
            metrics["residual_quantity_matches"]=bridge["residual_quantity_render_matches"]
            _check(bridge.get("source_check_state")==OBSERVED and type(metrics["residual_quantity_matches"]) is int
                   and df==15*n+metrics["residual_quantity_matches"])
        elif kind=="fixed-income":
            rf,df,counts=bridge["row_identity_field_matches"],bridge["dialog_identity_field_matches"],bridge["detail_field_counts"]
            _check(type(df) is int and df==5*n)
            for key in MEASUREMENT_KEYS[kind]:
                value=bridge[key]
                _check(_count(value,n) and type(bridge.get(key.replace("_matches","_unmeasured"))) is int
                       and bridge[key.replace("_matches","_unmeasured")]+value==n)
                metrics[key]=value
                df+=value
        else:
            rf,df,counts=bridge["row_source_field_matches"],bridge["dialog_source_field_matches"],bridge["detail_field_counts"]
        if kind=="decision":
            for raw_key,prefix in (("population_source_counts","population"),("page_source_counts","page")):
                part=bridge[raw_key]
                _check(type(part) is dict and set(part)=={"PRODUCTION_PAPER","PAPER","LEGACY_IMPORT"})
                for key,tag in (("PRODUCTION_PAPER","native"),("PAPER","paper"),("LEGACY_IMPORT","legacy")):
                    metrics[prefix+"_"+tag]=part[key]
            gates=bridge["native_gate_counts"]
            _check(type(gates) is dict and set(gates)=={"gate_recorded","buy_candidate_without_gate","hold_without_gate",
                                                     "other_no_gate","schema_unverified"})
            metrics.update(gates)
            metrics.update(native_exact_quote_receipts=bridge["native_exact_quote_receipts"],
                           native_first_capture_receipts=bridge["native_first_capture_receipts"])
            receipt["components"]["sampled_native_gate_schema"]=(
                OBSERVED if metrics["page_native"] and metrics["schema_unverified"]==0 else UNKNOWN)
        if kind=="family":
            for key,raw_key,mapping in (
                    ("candidate","candidate_evaluation_counts",{"eligible":"eligible","blocked":"blocked","pending":"pending"}),
                    ("iol","source_iol_identity_counts",{"FRESH":"fresh","STALE":"stale","BLOCKED":"blocked",UNKNOWN:"unverified"}),
                    ("market","source_iol_market_clock_counts",{"FRESH":"fresh","STALE":"stale",UNKNOWN:"unverified"})):
                part=bridge[raw_key]
                _check(type(part) is dict and set(part)==set(mapping))
                metrics.update({key+"_"+tag:part[k] for k,tag in mapping.items()})
        if kind=="risk":
            _check(bridge.get("financial_reconciliation_state") in (OBSERVED,UNKNOWN))
            receipt["components"]["financial_reconciliation"]=bridge["financial_reconciliation_state"]
        if kind=="scalping":
            component=bridge["worker_diagnostic_state"]
            _check(component in (OBSERVED,UNKNOWN))
            receipt["components"]["worker_diagnostic"]=component
            for key in MEASUREMENT_KEYS[kind]:
                metrics[key]=bridge[key]
        receipt["samples"].append(_sample("main-table","TABLE_ROW_DIALOG",total,n,n,rf,df,
                                                list(counts) if type(counts) is list else counts))


def capture_case(database,case,*,now=None,expected_release_sha,expected_release_tree):
    """Call one fixed bridge and discard raw HTML; return strict public counts."""
    receipt,_document=capture_case_with_document(database,case,now=now,
        expected_release_sha=expected_release_sha,expected_release_tree=expected_release_tree)
    return receipt


def capture_case_with_document(database,case,*,now=None,expected_release_sha,expected_release_tree,
                               private_fields_sink=None):
    """Private caller only: exact validated case and transient document.

    Capture and source validation happen once. No raw document is returned on
    unknown or blocked receipts; never serialize the second value to evidence.
    """
    if type(case) is not str or case not in CASES:
        raise ValueError("CASE_SCOPE")
    if private_fields_sink is not None and not callable(private_fields_sink):
        raise ValueError("CASE_SCOPE")
    cut=now if now is not None else datetime.now(timezone.utc)
    actual=_actual()
    if not isinstance(cut,datetime) or cut.utcoffset() is None or cut>datetime.now(timezone.utc):
        return _base(case,datetime.now(timezone.utc).isoformat(),actual,reason="CUT_UNVERIFIED"),None
    cut=cut.astimezone(timezone.utc);stamp=cut.isoformat()
    expected=(expected_release_sha,expected_release_tree)
    if not _expected(*expected) or actual!=expected:
        return _base(case,stamp,actual,state=BLOCKED,reason="RELEASE_IDENTITY_MISMATCH"),None
    private=[]
    try:
        if case in PRIVATE_FIELD_CASES and private_fields_sink is not None:
            payload=_capture_bridge(database,case,cut,*expected,private_fields_sink=private.append)
        else:
            payload=_capture_bridge(database,case,cut,*expected)
    except Exception as error:
        # The existing bridges already preserve measured RED. Fail closed if
        # a domain contradiction escapes before returning its own receipt.
        try:
            from scripts.rc6_trader_sql_audit import Mismatch
            from scripts.rc6_trader_same_cut_position_render import RenderMismatch
        except ImportError:
            pass
        else:
            if isinstance(error,(Mismatch,RenderMismatch)):
                return _base(case,stamp,actual,state=BLOCKED,reason="BRIDGE_BLOCKED"),None
        return _base(case,stamp,actual,reason="CAPTURE_UNAVAILABLE"),None
    if _actual()!=actual:
        return _base(case,stamp,actual,state=BLOCKED,reason="RELEASE_IDENTITY_MISMATCH"),None
    try:
        schema,route,kind=CASES[case]
        _check(type(payload) is tuple and len(payload)==2)
        bridge,raw=payload
        _check(type(bridge) is dict and bridge.get("schema")==schema and bridge.get("route")==route
               and bridge.get("state") in STATES and _clock(bridge.get("observed_at"))==cut)
        state=bridge["state"]
        if state==BLOCKED or (type(bridge.get("real_orders_sent")) is int and bridge["real_orders_sent"]!=0):
            return _base(case,stamp,actual,state=BLOCKED,reason="BRIDGE_BLOCKED"),None
        _check(bridge.get("read_only") is True and bridge.get("source_scope_complete") is False
               and bridge.get("universal_sql_state")==bridge.get("browser_same_document_state")==bridge.get("runtime_binding_state")==UNKNOWN
               and (kind=="positions" or "admission_authority" in bridge and "provider_requests" in bridge)
               and bridge.get("admission_authority",False) is False and type(bridge.get("provider_requests",0)) is int
               and bridge.get("provider_requests",0)==0)
        if state==UNKNOWN:
            _check(raw is None)
            return _base(case,stamp,actual,reason="BRIDGE_UNVERIFIED"),None
        receipt=_base(case,stamp,actual)
        _observed(case,bridge,raw,receipt)
        _seal(receipt)
        _check(validate_case(receipt,case,expected_release_sha=expected[0],expected_release_tree=expected[1]))
        _check(len(private)<=1)
        if private:
            _check(type(private[0]) is dict and set(private[0])=={"main-table"} and
                   type(private[0]["main-table"]) is list and
                   len(private[0]["main-table"])==receipt["samples"][0]["sampled_rows"])
            private_fields_sink(private[0])
        return receipt,raw
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,RecursionError):
        return _base(case,stamp,actual,state=BLOCKED,reason="BRIDGE_CONTRACT_INVALID"),None


def _measurements_valid(kind,receipt):
    metrics=receipt["measurements"];components=receipt["components"];samples=receipt["samples"]
    if any(not _count(value) for value in metrics.values() if value is not None):
        return False
    if kind=="scalping":
        if components["worker_diagnostic"]==UNKNOWN:
            return all(v is None for v in metrics.values())
        a,b,c,d,e=(metrics[key] for key in MEASUREMENT_KEYS[kind])
        return (_count(a,50) and _count(b,LIMIT) and b==min(a,LIMIT) and _count(c,50) and c==a and
                _count(d,a) and _count(e) and e>=1)
    if any(value is None for value in metrics.values()):
        return False
    if kind=="positions":
        sample=samples[0];n=sample["sampled_rows"]
        return metrics["residual_quantity_matches"]<=n and sample["dialog_source_field_matches"]==15*n+metrics["residual_quantity_matches"]
    if kind=="fci":
        return metrics["unverified_narrative_fields"]==sum(sum(s["detail_field_counts"])-s["dialog_source_field_matches"] for s in samples)
    if kind=="capacity":
        return (metrics["global_total"]==metrics["spot"]+metrics["futures"]+metrics["funds"] and
                metrics["global_fields"]==5 and metrics["sector_groups"]<=metrics["sector_blocks"])
    if kind=="budget":
        return (metrics["reserve_fields"]==6 and metrics["budget_fields"]==7
                and metrics["unverified_nav_fields"] in (0,2))
    if kind=="decision":
        n=samples[0]["sampled_rows"];total=samples[0]["total_rows"];native=metrics["page_native"]
        return (sum(metrics["population_"+s] for s in ("native","paper","legacy"))==total and
                sum(metrics["page_"+s] for s in ("native","paper","legacy"))==n and
                all(metrics["page_"+s]<=metrics["population_"+s] for s in ("native","paper","legacy")) and
                sum(metrics[k] for k in ("gate_recorded","buy_candidate_without_gate","hold_without_gate",
                                         "other_no_gate","schema_unverified"))==native and
                metrics["native_exact_quote_receipts"]<=native and metrics["native_first_capture_receipts"]<=native and
                components["sampled_native_gate_schema"]==(OBSERVED if native and metrics["schema_unverified"]==0 else UNKNOWN))
    if kind=="family":
        n=samples[0]["sampled_rows"]
        return all(sum(v for k,v in metrics.items() if k.startswith(prefix))==n
                   for prefix in ("candidate_","iol_","market_"))
    if kind=="fixed-income":
        sample=samples[0];n=sample["sampled_rows"]
        return all(v<=n for v in metrics.values()) and sample["dialog_source_field_matches"]==5*n+sum(metrics.values())
    return True


def validate_case(receipt,case,*,expected_release_sha,expected_release_tree):
    """Strict typed structural validation; not a proof of source execution."""
    try:
        if (type(case) is not str or case not in CASES or not _expected(expected_release_sha,expected_release_tree)
                or type(receipt) is not dict or set(receipt)!=CASE_KEYS):
            return False
        schema,route,kind=CASES[case]
        at=_clock(receipt["observed_at"])
        state=receipt["state"]
        if (receipt["schema"]!=SCHEMA or receipt["scope"]!=SCOPE or receipt["case"]!=case or
            receipt["bridge_schema"]!=schema or receipt["route"]!=route or
            receipt["source_sha"]!=expected_release_sha or receipt["source_tree"]!=expected_release_tree or
            receipt["release_identity_scope"]!=RELEASE_SCOPE or at is None or at.isoformat()!=receipt["observed_at"] or at>datetime.now(timezone.utc) or
            state not in STATES or receipt["read_only"] is not True or
            type(receipt["provider_requests"]) is not int or receipt["provider_requests"]!=0 or
            any(receipt[key]!=UNKNOWN for key in ("runtime_binding_state","browser_same_document_state","universal_sql_state")) or
            any(receipt[key] is not False for key in ("admission_authority","source_scope_complete"))):
            return False
        comp,metrics,samples=receipt["components"],receipt["measurements"],receipt["samples"]
        if (type(comp) is not dict or set(comp)!=set(COMPONENT_KEYS[kind]) or
            type(metrics) is not dict or set(metrics)!=set(MEASUREMENT_KEYS[kind]) or type(samples) is not list):
            return False
        if state!=OBSERVED:
            return (type(receipt["reason"]) is str and receipt["reason"] in REASONS and
                    (receipt["reason"] in {"BRIDGE_BLOCKED","BRIDGE_CONTRACT_INVALID","RELEASE_IDENTITY_MISMATCH"})==(state==BLOCKED)
                    and receipt["query_only"] is False and receipt["snapshot_transaction"] is False
                    and receipt["real_orders_sent"] is None and receipt["digests"] is None and samples==[]
                    and all(v==UNKNOWN for v in comp.values()) and all(v is None for v in metrics.values())
                    and receipt["receipt_sha256"]==_receipt_digest(receipt))
        if (receipt["reason"] is not None or receipt["query_only"] is not True or receipt["snapshot_transaction"] is not True
                or type(receipt["real_orders_sent"]) is not int or receipt["real_orders_sent"]!=0
                or comp["bounded_source_render"]!=OBSERVED or any(v not in (OBSERVED,UNKNOWN) for v in comp.values())
                or (kind=="capacity" and any(v!=OBSERVED for v in comp.values()))):
            return False
        hashes=receipt["digests"]
        if type(hashes) is not dict or set(hashes)!=set(DIGEST_KEYS) or not all(_sha(v,64) for v in hashes.values()):
            return False
        names=_sample_ids(kind)
        return (len(samples)==len(names) and all(_sample_valid(s,kind,n) for s,n in zip(samples,names))
                and _measurements_valid(kind,receipt) and receipt["receipt_sha256"]==_receipt_digest(receipt))
    except (ValueError,KeyError,TypeError,AttributeError,ArithmeticError,RecursionError):
        return False


def aggregate_cases(receipts,*,expected_release_sha,expected_release_tree):
    """A complete fixed-case set may be observed only within its bounded scope."""
    states=dict.fromkeys(CASE_IDS,UNKNOWN)
    seen=set();invalid=duplicates=observed=incomplete=0
    hashes={k:set() for k in DIGEST_KEYS if k!="document_sha256"}
    red=not _expected(expected_release_sha,expected_release_tree)
    if type(receipts) not in (tuple,list) or len(receipts)>len(CASE_IDS):
        red=True;invalid=1;receipts=[]
    for receipt in receipts:
        case=receipt.get("case") if type(receipt) is dict else None
        if type(case) is not str or case not in CASES:
            invalid+=1;red=True;continue
        if case in seen:
            duplicates+=1;red=True;states[case]=BLOCKED;continue
        seen.add(case)
        if not validate_case(receipt,case,expected_release_sha=expected_release_sha,expected_release_tree=expected_release_tree):
            invalid+=1;red=True;states[case]=BLOCKED;continue
        state=receipt["state"];states[case]=state
        if state==BLOCKED:
            red=True
        elif state==OBSERVED:
            for key,values in hashes.items():
                digest=receipt["digests"][key]
                if digest in values:
                    red=True;duplicates+=1;states[case]=BLOCKED
                values.add(digest)
            observed+=1
            incomplete+=int(any(v!=OBSERVED for v in receipt["components"].values()))
    missing=len(CASE_IDS)-len(seen)
    state=BLOCKED if red else OBSERVED if observed==len(CASE_IDS) and incomplete==0 else UNKNOWN
    return {"schema":AGGREGATE_SCHEMA,"scope":SCOPE,"state":state,
            "source_sha":expected_release_sha if _sha(expected_release_sha,40) else None,
            "source_tree":expected_release_tree if _sha(expected_release_tree,40) else None,
            "release_identity_scope":RELEASE_SCOPE,"expected_case_count":len(CASE_IDS),
            "observed_case_count":observed,"missing_case_count":missing,"invalid_case_count":invalid,
            "duplicate_case_or_digest_count":duplicates,"incomplete_component_case_count":incomplete,
            "case_states":states,"global_snapshot":False,"source_scope_complete":False,
            "universal_sql_state":UNKNOWN,"browser_same_document_state":UNKNOWN,
            "runtime_binding_state":UNKNOWN,"admission_authority":False}
