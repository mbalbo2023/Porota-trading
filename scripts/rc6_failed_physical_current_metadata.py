"""Private bounded projections for a future separately authenticated RO observer.

Pure bytes-in/typed summaries-out. No file, process, network, DB, timer,
provider, release or rearm access; no authenticated producer installed here.
The #323 failed-original admission stays unchanged.
"""
from datetime import date, datetime
import hashlib
import json
import re
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
SOURCE = "c2c334897bb9579256586529d4fa72b6b91bc2ee"
TREE = "1e2a554a777d4a5bc98ba4febdf0256ae4122754"
RUN = 52764168258
ORIGINAL = "2ba58df16bd838a78425044a9231b09aa2e1737f45d035b906904a3781a03198"
POLICY = "8f1168a4465852dbd6c5fc3e1a950b51c854a330474166272e00f98500f695cd"
BYMA = "porota-byma-morning-watch-v1"
RENEW = "porota.reference-renewal.v1"
T10 = "porota.rc6.scheduled-t10.v1"
CRITICAL = ("CALENDAR", "HOURS")
COMPONENTS = frozenset((*CRITICAL, "COMMUNICATIONS", "OPTIONS", "OPEN_DATA"))
URLS = {"HOURS": "https://www.byma.com.ar/mercado/horarios",
        "CALENDAR": "https://www.byma.com.ar/mercado/calendario-bursatil"}
WATCH_STATES = frozenset(("DEGRADED", "BASELINE_CREATED", "CHANGED_REVIEW_REQUIRED", "NO_CHANGE"))
RENEW_STATES = frozenset(("NOT_DUE","CLAIMED","UNAVAILABLE","SOURCE_INCOMPLETE","SOURCE_STALE",
                          "STAGED_REVIEW_REQUIRED","SOURCE_INCOMPLETE_STAGED","UNCHANGED"))
T10_STATES = frozenset(("NO_VERIFICADO","RED","GREEN","PAUSED_NO_GO"))
REASONS = frozenset(("BYMA_WATCH_TIMESTAMP_NAIVE", "BYMA_WATCH_TIMESTAMP_FUTURE",
    "BYMA_PENDING_REVIEW_INVALID", "BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED",
    "BYMA_WATCH_NOT_TODAY", "BYMA_DRY_VALIDATION_LATEST_NOT_SAFE",
    "BYMA_WATCH_DEGRADED", "BYMA_WATCH_STATE_UNKNOWN", "BYMA_WATCH_UNAVAILABLE"))
SCHEDULED_T10_MINUTES = range(10*60+20,10*60+30)
TIMER = "porota-preopen-rc6.timer"
EXPECTED_PAUSE = "3a362807bf1d88f4b752e1aa0b9daa7116055af7273fb82cc9a6b445bb83c9cc"
EXPECTED_KEYS = frozenset({"schema","role","state","source_sha","source_tree","image_id","attempt",
    "roles","database","operator_pause","release_manifest_sha256","runtime_receipt_sha256",
    "original_promotion_run_id","physical_installation","initial_health","host_procedure","integral_audit",
    "current_runtime_state","release_authority","admission_authority","mutation_authority","automatic_go"})

class MetadataHold(ValueError):
    pass

def need(ok,reason):
    if not ok:
        raise MetadataHold(reason)

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def hex64(x):
    return type(x) is str and re.fullmatch(r"[a-f0-9]{64}",x) is not None and x!="0"*64

def instant(value):
    need(type(value) is str and 0 < len(value)<=48,"TIME_INVALID")
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
    except (ValueError,OverflowError,TypeError):
        raise MetadataHold("TIME_INVALID") from None
    need(dt.utcoffset() is not None,"TIME_INVALID")
    return dt

def decode(raw,cap):
    need(type(raw) is bytes and 0<len(raw)<=cap,"BOUNDED_FILE_ABSENT_OR_INVALID")
    def pairs(items):
        row={}
        for k,v in items:
            need(k not in row,"DUPLICATE_JSON_KEY")
            row[k]=v
        return row
    def bad(_):
        raise MetadataHold("NONFINITE_JSON")
    result=json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)
    need(type(result) is dict,"JSON_OBJECT_REQUIRED")
    return result

def unknown(reason):
    return {"state":"NO_VERIFICADO","reason":reason}

def byma_projection(raw, policy_raw, end):
    """Observe last persisted watch and exact installed review, never fetch."""
    if raw is None:return unknown("WATCH_ABSENT")
    try:
        now=instant(end).astimezone(TZ)
        row=decode(raw,1024*1024)
        need(row.get("schema")==BYMA and row.get("state") in WATCH_STATES
             and row.get("decision_effect")=="OBSERVE_ONLY" and row.get("real_money_authorized") is False,
             "WATCH_SCHEMA_INVALID")
        seen=instant(row["observed_at"])
        need(seen<=now,"WATCH_FUTURE")
        changed=row["changed_components"]
        need(type(changed) is list and len(changed)<=len(COMPONENTS)
             and all(type(x) is str and x in COMPONENTS for x in changed)
             and len(set(changed))==len(changed),"WATCH_COMPONENT_INVALID")
        pending=row["pending_review"]
        need(type(pending) is dict and set(pending)<=set(CRITICAL),"WATCH_PENDING_INVALID")
        pending_out={}
        for n,v in pending.items():
            need(type(v) is dict and set(v)=={"sha256","detected_at"} and hex64(v["sha256"])
                 and instant(v["detected_at"])<=seen,"WATCH_PENDING_INVALID")
            pending_out[n]={"sha256":v["sha256"],"detected_at":v["detected_at"]}
        need(type(row["pages"]) is dict and set(CRITICAL)<=set(row["pages"]),"WATCH_PAGES_INVALID")
        pages={}
        for n in CRITICAL:
            v=row["pages"][n]
            need(type(v) is dict and v.get("url")==URLS[n] and v.get("status") in ("OK","ERROR"),"WATCH_PAGE_INVALID")
            if v["status"]=="OK":
                need(v.get("scope")=="h1-to-footer-v2" and hex64(v.get("sha256")),"WATCH_PAGE_INVALID")
                pages[n]={"status":"OK","url":URLS[n],"scope":"h1-to-footer-v2","sha256":v["sha256"]}
            else:
                pages[n]={"status":"ERROR","url":URLS[n],"scope":None,"sha256":None}
        critical=sorted((set(changed)&set(CRITICAL) if row["state"]=="CHANGED_REVIEW_REQUIRED" else set())|set(pending))
        need(type(policy_raw) is bytes and digest(policy_raw)==POLICY,"REVIEW_SOURCE_UNVERIFIED")
        review=decode(policy_raw,65536)
        need(review.get("schema")=="porota-byma-authority-review-v1"
             and review.get("decision_effect")=="OBSERVE_ONLY" and review.get("real_money_authorized") is False,
             "REVIEW_SCHEMA_INVALID")
        expiry=date.fromisoformat(review["valid_through_ar"])
        approved={}
        for n in CRITICAL:
            r=review["pages"][n]
            need(r.get("url")==URLS[n] and hex64(r.get("sha256")),"REVIEW_PAGE_INVALID")
            previous=r.get("previous_reviewed_sha256")
            need(previous is None or hex64(previous),"REVIEW_PAGE_INVALID")
            approved[n]=[r["sha256"]]+([previous] if previous else [])
        exact={n:pages[n]["sha256"] in approved[n] and (n not in pending or pending[n]["sha256"]==pages[n]["sha256"]) for n in CRITICAL}
        return {"state":"PERSISTED_WATCH_METADATA_CONTRACT_ONLY","watch_state":row["state"],"observed_at":row["observed_at"],
                "raw_receipt_sha256":digest(raw),"changed_components":sorted(changed),"critical_components":critical,
                "pending_review":pending_out,"pages":pages,"policy_sha256":POLICY,"policy_valid_through_ar":str(expiry),
                "policy_unexpired_on_observation_day":now.date()<=expiry,"approved_sha256":approved,
                "critical_hash_matches":exact,"watch_is_today_ar":seen.astimezone(TZ).date()==now.date(),
                "requires_review":bool(critical and (now.date()>expiry or any(not exact[n] for n in critical))),
                "calendar_authority":False}
    except (ValueError,KeyError,TypeError,AttributeError,UnicodeError,RecursionError,OverflowError):
        return unknown("WATCH_OR_REVIEW_METADATA_UNVERIFIED")

def t10_projection(raw,expected,end):
    """Only the existing scheduled receipt; no dry run, no publication."""
    if raw is None:return unknown("SCHEDULED_T10_RECEIPT_ABSENT")
    try:
        row=decode(raw,65536);finish=instant(end).astimezone(TZ)
        need(row.get("schema")==T10 and row.get("phase")=="T_MINUS_10" and row.get("state") in T10_STATES,"T10_SCHEMA")
        if not all(type(row.get(k)) is type(expected[k]) and row[k]==expected[k] for k in ("source_sha","source_tree","image_id","attempt")):
            return unknown("SCHEDULED_T10_NOT_THIS_PHYSICAL_RELEASE")
        seen=instant(row["started_at"]).astimezone(TZ)
        need(seen<=finish and seen.date().isoformat()==row["session_date_ar"]
             and seen.hour*60+seen.minute in SCHEDULED_T10_MINUTES,"T10_WINDOW")
        code=row["exit_code"]
        need(code is None or type(code) is int and -255<=code<=255,"T10_EXIT")
        status=row["state"];generated=row.get("generated_at")
        if status=="NO_VERIFICADO":
            need(generated is None and row.get("reason")=="PREOPEN_CHILD_RECEIPT_UNVERIFIED","T10_UNVERIFIED")
        else:
            at=instant(generated).astimezone(TZ)
            need(at.date()==seen.date() and at.hour*60+at.minute in SCHEDULED_T10_MINUTES
                 and -1<=(at-seen).total_seconds()<=60 and at<=finish
                 and ((status=="RED" and code==2) or (status in ("GREEN","PAUSED_NO_GO") and code==0)),"T10_OUTCOME")
        verdict=row.get("admission_result")
        need(verdict in (None,"GO_PAPER_SCALPING","NO_GO_PAPER_SCALPING"),"T10_ADMISSION")
        need(verdict!="GO_PAPER_SCALPING" or status=="GREEN","T10_ADMISSION")
        red=row.get("preopen_red_reasons",{})
        need(type(red) is dict,"T10_RED")
        reason=red.get("byma_morning_watch")
        need(reason is None or type(reason) is str and reason in REASONS and status=="RED","T10_RED")
        return {"state":"PERSISTED_SCHEDULED_T10_METADATA_CONTRACT_ONLY",
                "receipt_sha256":digest(raw),"receipt_state":status,"session_date_ar":str(seen.date()),
                "same_day_ar":seen.date()==finish.date(),"started_at":row["started_at"],"generated_at":generated,
                "exit_code":code,"recorded_admission_result":verdict,"byma_red_reason":reason,
                "t10_revalidated":False,"rearm_authority":False}
    except (ValueError,KeyError,TypeError,AttributeError,UnicodeError,RecursionError,OverflowError):
        return unknown("SCHEDULED_T10_METADATA_UNVERIFIED")

def renewal_projection(raw,end):
    """Public reference staging evidence; accepted bytes are not a new calendar."""
    if raw is None:return unknown("REFERENCE_STATE_ABSENT")
    try:
        row=decode(raw,65536)
        need(set(row)=={"schema","sources"} and row["schema"]==RENEW
             and type(row["sources"]) is dict,"REFERENCE_SCHEMA")
        slot=row["sources"].get("BYMA_CALENDAR")
        if slot is None:return unknown("BYMA_REFERENCE_STAGE_ABSENT")
        need(type(slot) is dict and slot.get("status") in RENEW_STATES,"REFERENCE_SLOT")
        finish=instant(end)
        need(type(slot.get("target")) is int and 2000<=slot["target"]<=2100
             and slot.get("url")==URLS["CALENDAR"] and instant(slot["attempted_at"])<=finish,"REFERENCE_SLOT")
        out=None; accepted=slot.get("accepted")
        if accepted is not None:
            need(type(accepted) is dict and type(accepted.get("target")) is int
                 and 2000<=accepted["target"]<=2100 and accepted.get("url")==URLS["CALENDAR"]
                 and hex64(accepted.get("sha256")) and hex64(accepted.get("semantic_sha256"))
                 and instant(accepted["captured_at"])<=finish,"REFERENCE_ACCEPTED")
            out={k:accepted[k] for k in ("target","sha256","semantic_sha256","captured_at","url")}
        return {"state":"PERSISTED_REFERENCE_METADATA_CONTRACT_ONLY","state_file_sha256":digest(raw),
                "target":slot["target"],"stage_status":slot["status"],"attempted_at":slot["attempted_at"],
                "accepted":out,"accepted_target_matches_requested":None if out is None else out["target"]==slot["target"],
                "calendar_authority":False}
    except (ValueError,KeyError,TypeError,AttributeError,UnicodeError,RecursionError,OverflowError):
        return unknown("REFERENCE_METADATA_UNVERIFIED")

def timer_projection(value):
    """Only a fixed rootless timer observation; no command issued here."""
    if value is None:return unknown("T10_TIMER_OBSERVATION_ABSENT")
    if (type(value) is not dict or set(value)!={"unit","active","enabled"}
            or value["unit"]!=TIMER or value["active"] not in ("active","inactive","failed")
            or value["enabled"] not in ("enabled","disabled")):
        return unknown("T10_TIMER_METADATA_UNVERIFIED")
    return {"state":"TIMER_METADATA_CONTRACT_ONLY",**value,
            "pause_expected_inactive_disabled":value["active"]=="inactive" and value["enabled"]=="disabled",
            "scheduler_or_rearm_authority":False}

def validate_expected(expected):
    """Strict failed-original private admission; no output or host contact."""
    need(type(expected) is dict and set(expected)==EXPECTED_KEYS and expected.get("schema")=="rc6.fci-failed-physical-diagnostic-admission.v1"
         and expected.get("role")=="EXACT_FCI_NAMESPACE_FAILURE_METADATA_ONLY"
         and expected.get("state")=="BLOCKED_RELEASE_PHYSICAL_ONLY" and expected.get("source_sha")==SOURCE
         and expected.get("source_tree")==TREE and expected.get("runtime_receipt_sha256")==ORIGINAL
         and expected.get("original_promotion_run_id")==RUN and expected.get("host_procedure")=="BLOQUEADO"
         and expected.get("integral_audit")=="BLOQUEADO" and expected.get("current_runtime_state")=="NO_VERIFICADO"
         and all(expected.get(k) is False for k in ("release_authority","admission_authority","mutation_authority","automatic_go"))
         and type(expected.get("image_id")) is str and expected["image_id"].startswith("sha256:")
         and hex64(expected["image_id"][7:]) and expected.get("attempt")==str(RUN)+"-1"
         and expected.get("physical_installation")=="DESPLEGADO" and expected.get("initial_health")=="VALIDADO_RUNTIME"
         and hex64(expected.get("release_manifest_sha256"))
         and type(expected.get("roles")) is dict and set(expected["roles"])=={"dashboard","observer"}
         and all(hex64(v) for v in expected["roles"].values()) and len(set(expected["roles"].values()))==2
         and type(expected.get("database")) is dict and set(expected["database"])=={"device","inode","dataset_sha256","paper_mode","real_orders_sent"}
         and type(expected["database"]["device"]) is int and 0<=expected["database"]["device"]<2**63
         and type(expected["database"]["inode"]) is int and 0<expected["database"]["inode"]<2**63
         and hex64(expected["database"]["dataset_sha256"]) and expected["database"].get("paper_mode")=="PRODUCTION_PAPER"
         and type(expected["database"].get("real_orders_sent")) is int and expected["database"]["real_orders_sent"]==0
         and type(expected.get("operator_pause")) is dict and set(expected["operator_pause"])=={"intent","predecessor_gate","successor_gate"}
         and expected["operator_pause"]["predecessor_gate"] in ("OBSERVER_STOPPED","OPERATOR_NO_GO_PENDING_EXPLICIT_REARM")
         and type(expected["operator_pause"].get("intent")) is dict
         and set(expected["operator_pause"]["intent"])=={"status","receipt_sha256","operator_comment_id","rearm_run_id","issued_at_ar","candidate_sha","candidate_tree_sha"}
         and expected["operator_pause"]["intent"]["receipt_sha256"]==EXPECTED_PAUSE
         and all(type(expected["operator_pause"]["intent"][n]) is int and 0<expected["operator_pause"]["intent"][n]<10**19
                 for n in ("operator_comment_id","rearm_run_id"))
         and all(type(expected["operator_pause"]["intent"][n]) is str and re.fullmatch(r"[a-f0-9]{40}",expected["operator_pause"]["intent"][n])
                 and expected["operator_pause"]["intent"][n]!="0"*40 for n in ("candidate_sha","candidate_tree_sha"))
         and expected["operator_pause"]["intent"].get("status")=="PAPER_PAUSED_BY_OPERATOR"
         and expected["operator_pause"].get("successor_gate")=="OPERATOR_NO_GO_PENDING_EXPLICIT_REARM",
         "FAILED_ORIGINAL_SCOPE")
    at=instant(expected["operator_pause"]["intent"]["issued_at_ar"])
    need(at.utcoffset()==at.astimezone(TZ).utcoffset(),"FAILED_ORIGINAL_SCOPE")


def projection(expected, *, window_start,window_end,binding_before,binding_after,byma_raw,policy_raw,
               t10_raw,reference_raw,timer):
    """Inert private seam: expected from PR1491 authenticate, binding from same fenced read.

    Calling this does not authenticate an observation producer. Preserve exact
    failed-original coordinates and always return non-authorizing state.
    """
    validate_expected(expected)
    start,end=instant(window_start),instant(window_end)
    need(0<=(end-start).total_seconds()<=180,"OBSERVATION_WINDOW")
    # Existing host.binding has independently checked exact release/state,
    # both stable running processes/daemon and PAPER zero/PAUSE; here check
    # its private returned before/after stable role tuple, not caller truth.
    need(type(binding_before) is tuple and len(binding_before)==2 and binding_before==binding_after,
         "PRIVATE_BINDING_DRIFT")
    daemon,roles=binding_before
    need(type(daemon) is str and bool(daemon) and type(roles) is dict and set(roles)=={"observer","dashboard"},
         "PRIVATE_BINDING_INVALID")
    for v in roles.values():
        need(type(v) is tuple and len(v)==3 and type(v[0]) is int and v[0]>0 and instant(v[1])<=end
             and type(v[2]) is int and v[2]>=0,"PRIVATE_BINDING_INVALID")
    return {"schema":"rc6.failed-physical-current-metadata-proposal.v1","state":"CONTRACT_ONLY_PRODUCER_UNAUTHENTICATED",
       "original_promotion_run_id":RUN,"original_runtime_receipt_sha256":ORIGINAL,"source_sha":SOURCE,"source_tree":TREE,
       "historical_host_procedure":"BLOQUEADO","historical_integral_audit":"BLOQUEADO",
       "window_start":window_start,"window_end":window_end,"binding_state":"PRIVATE_BINDING_EQUALITY_ONLY",
       "current_runtime_state":"NO_VERIFICADO","current_real_orders_sent":None,"current_paper_pause":"NO_VERIFICADO",
       "byma":byma_projection(byma_raw,policy_raw,window_end),"reference":renewal_projection(reference_raw,window_end),
       "scheduled_t10":t10_projection(t10_raw,expected,window_end),"t10_timer":timer_projection(timer),
       "automatic_go":False,"release_authority":False,"mutation_authority":False,
       "refresh_authority":False,"rearm_authority":False}
