"""Strict sanitized metadata-only wire receiver, no authority or transport."""
from datetime import date
import json
import re

from scripts import rc6_current_metadata_broad_host as host
from scripts import rc6_failed_physical_current_metadata as meta
from scripts import rc6_failed_physical_current_metadata_producer as producer
from scripts import rc6_retired_v3_metadata_census_max as census

MAX_WIRE=16384
class BroadHold(ValueError):pass

def demand(ok):
    if not ok:raise BroadHold("CURRENT_METADATA_WIRE_INVALID")

def canonical(x):return json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode()

def keys(x,expected):
    demand(type(x) is dict and set(x)==set(expected))

def fixed(x,expected):
    demand(type(x) is dict and all(k in x and type(x[k]) is type(v) and x[k]==v for k,v in expected.items()))

def timestamp(v):
    demand(type(v) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})",v))
    return meta.instant(v)

def day(v):
    demand(type(v) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",v))
    return date.fromisoformat(v)

def hex64(v):demand(meta.hex64(v))
def boolean(v):demand(type(v) is bool)
def integer(v,lo,hi):demand(type(v) is int and lo<=v<=hi)

def unknown(x,reasons):
    demand(type(x) is dict)
    if x.get("state")!="NO_VERIFICADO":return False
    keys(x,("state","reason"));demand(type(x["reason"]) is str and x["reason"] in reasons)
    return True

def ordered_components(v,allowed):
    demand(type(v) is list and len(v)<=len(allowed) and
           all(type(n) is str and n in allowed for n in v) and v==sorted(set(v)))

def byma(x,end):
    if unknown(x,{"WATCH_ABSENT","WATCH_OR_REVIEW_METADATA_UNVERIFIED"}):return
    keys(x,("state","watch_state","observed_at","raw_receipt_sha256","changed_components",
             "critical_components","pending_review","pages","policy_sha256","policy_valid_through_ar",
             "policy_unexpired_on_observation_day","approved_sha256","critical_hash_matches","watch_is_today_ar",
             "requires_review","calendar_authority"))
    fixed(x,{"state":"PERSISTED_WATCH_METADATA_CONTRACT_ONLY","policy_sha256":meta.POLICY,"calendar_authority":False})
    demand(type(x["watch_state"]) is str and x["watch_state"] in meta.WATCH_STATES)
    seen=timestamp(x["observed_at"]);demand(seen<=end);hex64(x["raw_receipt_sha256"])
    ordered_components(x["changed_components"],meta.COMPONENTS);ordered_components(x["critical_components"],meta.CRITICAL)
    demand(type(x["pending_review"]) is dict and set(x["pending_review"])<=set(meta.CRITICAL))
    for p in x["pending_review"].values():
        keys(p,("sha256","detected_at"));hex64(p["sha256"]);demand(timestamp(p["detected_at"])<=seen)
    for k in ("pages","approved_sha256","critical_hash_matches"):keys(x[k],meta.CRITICAL)
    expiry=day(x["policy_valid_through_ar"]);today=end.astimezone(meta.TZ).date()
    for n in meta.CRITICAL:
        page=x["pages"][n];keys(page,("status","url","scope","sha256"))
        demand(page["url"]==meta.URLS[n])
        if page["status"]=="OK":
            demand(page["scope"]=="h1-to-footer-v2");hex64(page["sha256"])
        else:fixed(page,{"status":"ERROR","scope":None,"sha256":None})
        approved=x["approved_sha256"][n]
        demand(type(approved) is list and 1<=len(approved)<=2)
        for h in approved:hex64(h)
        match=page["sha256"] in approved and (n not in x["pending_review"] or x["pending_review"][n]["sha256"]==page["sha256"])
        demand(type(x["critical_hash_matches"][n]) is bool and x["critical_hash_matches"][n]==match)
    crit=sorted((set(x["changed_components"])&set(meta.CRITICAL) if x["watch_state"]=="CHANGED_REVIEW_REQUIRED" else set())|set(x["pending_review"]))
    demand(x["critical_components"]==crit)
    for k,b in (("policy_unexpired_on_observation_day",today<=expiry),
                ("watch_is_today_ar",seen.astimezone(meta.TZ).date()==today),
                ("requires_review",bool(crit and (today>expiry or any(not x["critical_hash_matches"][n] for n in crit))))):
        demand(type(x[k]) is bool and x[k]==b)

def reference(x,end):
    if unknown(x,{"REFERENCE_STATE_ABSENT","BYMA_REFERENCE_STAGE_ABSENT","REFERENCE_METADATA_UNVERIFIED"}):return
    keys(x,("state","state_file_sha256","target","stage_status","attempted_at","accepted",
             "accepted_target_matches_requested","calendar_authority"))
    fixed(x,{"state":"PERSISTED_REFERENCE_METADATA_CONTRACT_ONLY","calendar_authority":False})
    hex64(x["state_file_sha256"]);integer(x["target"],2000,2100)
    demand(type(x["stage_status"]) is str and x["stage_status"] in meta.RENEW_STATES and timestamp(x["attempted_at"])<=end)
    accepted=x["accepted"]
    if accepted is None:demand(x["accepted_target_matches_requested"] is None)
    else:
        keys(accepted,("target","sha256","semantic_sha256","captured_at","url"));integer(accepted["target"],2000,2100)
        hex64(accepted["sha256"]);hex64(accepted["semantic_sha256"])
        demand(timestamp(accepted["captured_at"])<=end and accepted["url"]==meta.URLS["CALENDAR"]
               and type(x["accepted_target_matches_requested"]) is bool
               and x["accepted_target_matches_requested"]==(accepted["target"]==x["target"]))

def t10(x,end):
    if unknown(x,{"SCHEDULED_T10_RECEIPT_ABSENT","SCHEDULED_T10_NOT_THIS_PHYSICAL_RELEASE","SCHEDULED_T10_METADATA_UNVERIFIED"}):return
    keys(x,("state","receipt_sha256","receipt_state","session_date_ar","same_day_ar","started_at","generated_at",
            "exit_code","recorded_admission_result","byma_red_reason","t10_revalidated","rearm_authority"))
    fixed(x,{"state":"PERSISTED_SCHEDULED_T10_METADATA_CONTRACT_ONLY","t10_revalidated":False,"rearm_authority":False})
    hex64(x["receipt_sha256"])
    started=timestamp(x["started_at"]).astimezone(meta.TZ)
    demand(started<=end and started.date()==day(x["session_date_ar"])
           and started.hour*60+started.minute in meta.SCHEDULED_T10_MINUTES and type(x["same_day_ar"]) is bool
           and x["same_day_ar"]==(started.date()==end.astimezone(meta.TZ).date()))
    status=x["receipt_state"];demand(type(status) is str and status in meta.T10_STATES)
    ec=x["exit_code"];demand(ec is None or type(ec) is int and -255<=ec<=255)
    if status=="NO_VERIFICADO":demand(x["generated_at"] is None)
    else:
        at=timestamp(x["generated_at"]).astimezone(meta.TZ)
        demand(at<=end and at.date()==started.date() and at.hour*60+at.minute in meta.SCHEDULED_T10_MINUTES
               and -1<=(at-started).total_seconds()<=60
               and ((status=="RED" and ec==2) or (status in ("GREEN","PAUSED_NO_GO") and ec==0)))
    verdict=x["recorded_admission_result"];demand(verdict in (None,"GO_PAPER_SCALPING","NO_GO_PAPER_SCALPING")
         and (verdict!="GO_PAPER_SCALPING" or status=="GREEN"))
    reason=x["byma_red_reason"]
    demand(reason is None or type(reason) is str and reason in meta.REASONS and status=="RED")

def configured(x):
    keys(x,("observer","dashboard"))
    for role,row in x.items():
        keys(row,("running","docker_health","configured_limits","effective_cgroup_limits","instantaneous_host_counters","worker_health"))
        fixed(row,{"running":True,"effective_cgroup_limits":"NO_VERIFICADO","instantaneous_host_counters":"NO_VERIFICADO","worker_health":"NO_VERIFICADO"})
        demand(row["docker_health"] in ("healthy","unhealthy","starting","NO_VERIFICADO"))
        limits=row["configured_limits"];keys(limits,("memory_bytes","nano_cpus","cpu_quota","cpu_shares","pids_limit"))
        fixed(limits,{"memory_bytes":0,"nano_cpus":0,"cpu_quota":0,"cpu_shares":1024 if role=="observer" else 512})
        integer(limits["pids_limit"],1,512)

def projection(x):
    expected={"schema":"rc6.failed-physical-current-metadata-proposal.v1","state":"CONTRACT_ONLY_PRODUCER_UNAUTHENTICATED",
       "original_promotion_run_id":meta.RUN,"original_runtime_receipt_sha256":meta.ORIGINAL,"source_sha":meta.SOURCE,"source_tree":meta.TREE,
       "historical_host_procedure":"BLOQUEADO","historical_integral_audit":"BLOQUEADO",
       "binding_state":"PRIVATE_BINDING_EQUALITY_ONLY","current_runtime_state":"NO_VERIFICADO","current_real_orders_sent":None,
       "current_paper_pause":"NO_VERIFICADO","automatic_go":False,"release_authority":False,"mutation_authority":False,
       "refresh_authority":False,"rearm_authority":False,
       "timed_host_utilization":"NO_VERIFICADO","t10_timer_reason":"EXACT_SYSTEMD_READ_NOT_AUTHORIZED_BY_THIS_ROLE",
       "authenticated_current_producer":False}
    keys(x,{*expected,"window_start","window_end","byma","reference","scheduled_t10","t10_timer",
            "container_configured_metadata","container_effective_cgroup_metadata","historical_retired_declaration",
            "retired_metadata_census","retired_declaration_comparison"})
    fixed(x,expected)
    st,end=timestamp(x["window_start"]),timestamp(x["window_end"]);demand(0<=(end-st).total_seconds()<=180)
    byma(x["byma"],end);reference(x["reference"],end);t10(x["scheduled_t10"],end)
    keys(x["t10_timer"],("state","reason"));fixed(x["t10_timer"],{"state":"NO_VERIFICADO","reason":"T10_TIMER_OBSERVATION_ABSENT"})
    configured(x["container_configured_metadata"])
    producer.verify_resource_profiles(x["container_effective_cgroup_metadata"])
    h=x["historical_retired_declaration"];keys(h,{*producer.RETIREMENT,"inventory"});fixed(h,producer.RETIREMENT)
    keys(h["inventory"],producer.INVENTORY);fixed(h["inventory"],producer.INVENTORY)
    observed=census.decode_receipt(canonical(x["retired_metadata_census"]))
    comparison=producer.compare_census(observed)
    keys(x["retired_declaration_comparison"],comparison);fixed(x["retired_declaration_comparison"],comparison)
    return x

def decode_wire(raw,returncode):
    try:
        demand(type(raw) is bytes and 0<len(raw)<=MAX_WIRE and type(returncode) is int and returncode in (0,2))
        def pairs(items):
            x={}
            for k,v in items:demand(k not in x);x[k]=v
            return x
        def reject(_):raise BroadHold("CURRENT_METADATA_WIRE_INVALID")
        x=json.loads(raw,object_pairs_hook=pairs,parse_constant=reject)
        demand(type(x) is dict and canonical(x)==raw)
        if returncode==2:
            stage=x.get("stage");demand(type(stage) is str and stage in host.HOST_STAGES)
            expected=host.host_hold(stage);keys(x,expected);fixed(x,expected)
            return x
        expected={"schema":host.SUCCESS_SCHEMA,"role":host.ROLE,**host.ORIGINAL,
                  "current_binding":"OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE","real_orders_sent":0,
                  "historical_integral_audit":"BLOQUEADO"}
        keys(x,{*expected,"receipt","fci_namespace"});fixed(x,expected);projection(x["receipt"])
        # Validate the nested metadata using the immutable V1 *decoder only*,
        # after all shared outer binding/authority fields have been checked.
        # This local projection never grants or reuses a previous lease, and
        # no historical wire is emitted or persisted.
        from scripts import rc6_fci_namespace_transport as fci
        old={k:x[k] for k in host.ORIGINAL}
        old.update(schema="rc6.fci-diagnostic-host-wire.v1",receipt=x["fci_namespace"],
                   current_binding=x["current_binding"],real_orders_sent=x["real_orders_sent"])
        demand(fci.decode_wire(canonical(old))==old)
        return x
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,RecursionError,OverflowError):
        raise BroadHold("CURRENT_METADATA_WIRE_INVALID") from None
