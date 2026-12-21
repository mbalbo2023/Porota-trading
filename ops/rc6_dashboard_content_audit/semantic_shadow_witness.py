"""Attested retrospective SHADOW rates; no provider, DB write, or trade.
Read from installed dashboard's shared readonly generation. #306 HOT omitted
rates: recover only the committed COLD entry_signal_lab field, with bounds.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import hashlib
import json
import os
import re
import signal
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ART=ZoneInfo("America/Argentina/Buenos_Aires")
MAX_RAW=512*1024**2
MAX_FIELD=8*1024**2
MAX_COHORTS=4096
NEEDLE=b',"entry_signal_lab":{'
class Gap(Exception):
    pass

def require(valid,message):
    if not valid: raise Gap(message)

def clock(value):
    d=datetime.fromisoformat(value.replace("Z","+00:00"))
    require(d.utcoffset() is not None,"CLOCK")
    return d

def safe(value):
    require(isinstance(value,str) and re.fullmatch(r"[-A-Za-z0-9_:.+/]{1,128}",value),"COHORT_LABEL")
    return value

def finite(value):
    d=Decimal(str(value))
    require(d.is_finite(),"COHORT_NONFINITE")
    return d

def read_field(stream,record,deadline):
    """Unique canonical top-level field. Full raw-byte hash, size, and
    immutable file identity verified by caller. No other content retained.
    """
    require(type(record.get("raw_bytes")) is int and 0<record["raw_bytes"]<=MAX_RAW,"COLD_RAW_BOUND")
    digest=hashlib.sha256()
    n=matches=0
    tail=b""
    capture=None
    field=None
    with gzip.GzipFile(fileobj=stream,mode="rb") as data:
        while chunk:=data.read(131072):
            require(time.monotonic()<deadline,"COLD_TIME_BOUND")
            n+=len(chunk)
            require(n<=record["raw_bytes"],"COLD_RAW_COUNT")
            digest.update(chunk)
            search=tail+chunk
            pos=search.find(NEEDLE)
            if pos!=-1:
                matches+=search.count(NEEDLE)
                require(matches==1,"COLD_FIELD_AMBIGUOUS")
                require(capture is None and field is None,"COLD_FIELD_AMBIGUOUS")
                capture=bytearray(search[pos+len(NEEDLE)-1:])
            elif capture is not None:
                capture.extend(chunk)
            if capture is not None:
                require(len(capture)<=MAX_FIELD,"COLD_FIELD_BOUND")
                try:
                    candidate,end=json.JSONDecoder().raw_decode(capture.decode("utf-8"))
                except (ValueError,UnicodeDecodeError):
                    pass
                else:
                    require(isinstance(candidate,dict),"COLD_FIELD_TYPE")
                    field=candidate
                    capture=None
            tail=search[-(len(NEEDLE)-1):]
    require(n==record["raw_bytes"] and digest.hexdigest()==record["sha256"],"COLD_RAW_HASH")
    require(matches==1 and field is not None,"COLD_FIELD_UNAVAILABLE")
    return field

def key_for(row):
    return (row["strategy_id"],row["variant"],int(row["horizon_seconds"]),row["family"],tuple(row["identity"]),
            row["entry_hour_art"],row["regime"],row["currency"],row["native_strategy_version"],
            row["native_configuration_fingerprint"],row["registry_sha256"])

def recompute(entry):
    """Independent recomputation of exactly the source's measurement scope.
    Do not equate repeated market inputs, horizons, variants or evaluation
    labels to independent trades; preserve all denominators.
    """
    groups=defaultdict(lambda:[0,0,0,0,0,0,0,0,set(),Counter(),Counter(),0])
    experiments=entry["experiments"]
    require(isinstance(experiments,list) and len(experiments)<=2048,"EXPERIMENT_SCOPE_BOUND")
    for case in experiments:
        inp=case["input"]
        ident=inp["identity"]
        require(isinstance(ident,list) and len(ident)==5 and all(isinstance(x,str) for x in ident),"IDENTITY_GRAIN")
        hour=clock(inp["decision_at"]).astimezone(ART).hour
        for label in case.get("labels",[]):
            if label.get("status")!="MEDIDO": continue
            for variant,output in case["variants"].items():
                decision=output["decision"]
                if decision.get("score") is None or decision.get("status")!="EVALUATED": continue
                key=(inp["strategy_id"],variant,label["horizon_seconds"],ident[1],tuple(ident),hour,
                     inp["features"]["regime"],ident[3],inp.get("strategy_version") or "NO_VERIFICADO",
                     inp["native_configuration_fingerprint"],inp["registry_sha256"])
                group=groups[key]
                group[0]+=1
                gross=finite(label["gross_forward_return"])>0
                group[1]+=gross
                candidate=decision.get("accepted") is True
                group[2]+=candidate
                group[3]+=candidate and gross
                model=label.get("economic_sensitivity",{})
                if model.get("status")=="MODELED_PAPER_SENSITIVITY":
                    net=finite(model["net_return"])>0
                    group[4]+=1
                    group[5]+=net
                    group[6]+=candidate
                    group[7]+=candidate and net
                    basis=model.get("cost_basis")
                    if basis not in {"FROZEN_VERSIONED_PAPER_COST_CONTRACT","LEGACY_GENERIC_FAMILY_SENSITIVITY",
                                     "NATIVE_FROZEN_MULTIPLIER_FEE_SENSITIVITY"}:
                        basis="LEGACY_BASIS_NO_VERIFICADO"
                    group[9][basis]+=1
                    if candidate: group[10][basis]+=1
                group[8].add(label["native_market_input_sha256"])
                group[11]+=bool(label.get("path_censored"))
    return groups

def comparison(entry,hot):
    require(entry.get("schema")=="rc6.runtime-entry-signals.v1" and entry.get("mode")=="SHADOW"
            and entry.get("real_orders_sent")==0 and entry.get("real_routes")=="NOT_CALLED"
            and entry.get("provider_requests")==0 and entry.get("entry_authority") is False
            and entry.get("source_database_effect")=="READ_ONLY"
            and entry.get("sample_is_independent") is False and entry.get("economic_edge_validated") is False,"LAB_SAFETY")
    for name in ("as_of","registered","native_decisions_observed","source_read_truncated"):
        require(entry.get(name)==hot.get(name),"LAB_HOT_COLD_MISMATCH")
    rows=entry["cohorts"]
    require(isinstance(rows,list) and len(rows)<=MAX_COHORTS and len(rows)==hot["cohort_total"],"LAB_DENOMINATOR")
    ordered=sorted(rows,key=lambda r:(-r["observations"],str(r["strategy_id"]),str(r["variant"])))[:10]
    require(len(hot["cohorts"])==len(ordered),"LAB_TOP_PAGE_COUNT")
    group=recompute(entry)
    require(set(key_for(r) for r in rows)==set(group) and len(rows)==len(group),"LAB_RECOMPUTE_DENOMINATOR")
    totals=defaultdict(lambda:[0]*9)
    selected=[]
    for i,row in enumerate(rows):
        nums=group[key_for(row)]
        a,b,c,d,e,f,g,h,unique,bases,cbases,censored=nums
        require(a==row["observations"] and c==row["candidate_labels"] and e==row["net_economic_observations"]
                and len(unique)==row["distinct_native_market_inputs"],"COHORT_COUNT_CONTRADICTION")
        require(g==row.get("net_candidate_labels"),"COHORT_NET_CANDIDATE_DENOMINATOR")
        require(dict(bases)==row.get("net_cost_basis_counts") and dict(cbases)==row.get("net_candidate_cost_basis_counts"),
                "COHORT_COST_BASIS_CONTRADICTION")
        require(censored==row.get("path_censored_observations"),"COHORT_CENSOR_CONTRADICTION")
        for name,num,den in (("hit_rate_gross",b,a),("candidate_hit_rate_gross",d,c),
                ("hit_rate_modeled_net",f,e),("candidate_hit_rate_modeled_net",h,g)):
            raw=row.get(name)
            require((raw is None and den==0) or (den>0 and raw is not None and
                    abs(finite(raw)-Decimal(num)/Decimal(den))<=Decimal("0.000000001")),"COHORT_RATE_CONTRADICTION")
        # Separate every horizon, family, currency, native strategy, variant,
        # and hour. Aggregates are *evaluation labels*, not deduped opportunities.
        k=tuple(safe(str(row[x])) if x not in ("entry_hour_art","horizon_seconds") else row[x] for x in
                ("family","currency","strategy_id","variant","native_strategy_version","horizon_seconds","entry_hour_art"))
        value=totals[k]
        for j,count in enumerate(nums[:8]):value[j]+=count
        value[8]+=1
    for shown,row in zip(hot["cohorts"],ordered,strict=True):
        require(all(row.get(k)==v for k,v in shown.items()),"HOT_COHORT_VALUES_MISMATCH")
        a,b,c,d,e,f,g,h,unique,bases,cbases,censored=group[key_for(row)]
        selected.append(dict(family=safe(row["family"]),currency=safe(row["currency"]),
            strategy=safe(row["strategy_id"]),variant=safe(row["variant"]),
            identity_sha256=hashlib.sha256(json.dumps(row["identity"],ensure_ascii=True,separators=(",",":")).encode()).hexdigest(),
            horizon_seconds=row["horizon_seconds"],entry_hour_art=row["entry_hour_art"],
            gross_positive=b,gross_denominator=a,candidate_gross_positive=d,candidate_gross_denominator=c,
            modeled_net_positive=f,modeled_net_denominator=e,candidate_net_positive=h,candidate_net_denominator=g,
            distinct_market_inputs=len(unique),path_censored=censored,
            net_cost_basis_counts=dict(bases),net_candidate_cost_basis_counts=dict(cbases)))
    require(len(totals)<=1024,"OUTPUT_SCOPE_BOUND")
    aggregated=[]
    for (family,currency,strategy,variant,version,horizon,hour),nums in sorted(totals.items(),key=lambda kv:str(kv[0])):
        a,b,c,d,e,f,g,h,cohorts=nums
        aggregated.append(dict(family=family,currency=currency,strategy=strategy,variant=variant,native_version=version,
            horizon_seconds=horizon,entry_hour_art=hour,cohorts=cohorts,
            gross_positive=b,gross_denominator=a,candidate_gross_positive=d,candidate_gross_denominator=c,
            modeled_net_positive=f,modeled_net_denominator=e,candidate_net_positive=h,candidate_net_denominator=g))
    return dict(status="OBSERVED",state="OBSERVED",scope="MEASURED_LABELS_NOT_INDEPENDENT_TRADES",cohort_total=len(rows),
                seen=entry["native_decisions_observed"],registered=entry["registered"],experiment_records=len(entry["experiments"]),
                source_read_truncated=entry["source_read_truncated"],sample_independent=False,edge_validated=False,
                cost_basis="MODELED_PAPER_SENSITIVITY_NOT_FACTUAL_FILL",rates_reconciled=True,
                visible_hot_page=selected)

def pinned_cut(files, generation, source, tree):
    """Resolve exactly the immutable generation the browser actually rendered.

    Never read CURRENT to choose or revalidate this historical cut. Publication
    history binds the generation to this release; every retained member and
    manifest is independently digest-checked before any COLD bytes are used.
    """
    from rc6_shadow_runtime.persistence import digest
    from rc6_shadow_runtime.timing import PUBLICATION_HISTORY_FILE
    require(isinstance(generation,str) and re.fullmatch(r"[0-9a-f]{64}",generation),"UI_GENERATION_UNVERIFIED")
    history=files.read(PUBLICATION_HISTORY_FILE)
    require(isinstance(history,dict) and history.get("schema")=="rc6.publication-history.v1"
            and (history.get("source_sha"),history.get("source_tree"))==(source,tree),"PUBLICATION_RELEASE")
    rows=history.get("observations")
    require(isinstance(rows,list),"PUBLICATION_HISTORY_UNVERIFIED")
    matches=[x for x in rows if isinstance(x,dict) and x.get("generation_id")==generation]
    require(len(matches)==1,"UI_GENERATION_NOT_IN_RETAINED_HISTORY")
    pointer=matches[0]
    cut=files.read("cut-"+generation+".json.gz")
    require(isinstance(cut,dict),"UI_GENERATION_NOT_RETAINED")
    manifest=cut["manifest"]
    require(manifest.get("schema")=="rc6.dashboard-generation.v1" and digest(manifest)==pointer["manifest_sha256"]
            and manifest.get("generation_id")==generation and manifest.get("sequence")==pointer["sequence"]
            and manifest["source_watermark"]["as_of"]==pointer["source_as_of"],"GENERATION_ENVELOPE_MISMATCH")
    for role in ("report","status"):
        member=cut[role]
        require(digest(member)==manifest["files"][role]["payload_digest"]
                and member.get("generation_id")==generation
                and member.get("source_watermark")==manifest["source_watermark"]
                and member.get("configuration_fingerprint")==manifest["configuration_fingerprint"]
                and member.get("as_of")==pointer["source_as_of"],"GENERATION_MEMBER_MISMATCH")
        require(type(member.get("real_orders_sent")) is int and member["real_orders_sent"]==0
                and member.get("real_routes")=="NOT_CALLED","GENERATION_SAFETY_UNVERIFIED")
    return pointer,cut


def cold_for_cut(files,cut,deadline):
    from rc6_shadow_runtime.cold_audit import resolve
    hot,status,manifest=cut["report"],cut["status"],cut["manifest"]
    ref=hot["computed_report"]
    contract=status.get("computed_audit_contract")
    if ref.get("schema")=="rc6.computed-audit-reference.v2":
        require(contract==ref["schema"] and ref.get("source_as_of")==status["as_of"]
                and ref.get("configuration_fingerprint")==manifest["configuration_fingerprint"]
                and status.get("computed_report_digest") is None,"GENERATION_COLD_CONTRACT")
        # Poll *only this reference*. Reserve most of the bounded time for raw
        # gzip verification; a pending or evicted pack remains unverified.
        while True:
            cold=resolve(files,ref)
            if cold.get("state")=="COMPLETE":
                return cold["computed_report"],cold
            require(cold.get("state")=="PENDING" and time.monotonic()+0.35<deadline,
                    "EXACT_UI_GENERATION_COLD_NOT_COMPLETE")
            time.sleep(0.35)
    require(contract is None and ref.get("sha256")==status.get("computed_report_digest"),"COLD_REFERENCE")
    return ref,{}


def main(source,tree,generation):
    from cg_paper_workspace import artifact_root,database_path
    from rc6_shadow_runtime.persistence import EvidenceFiles
    from rc6_shadow_runtime.cold_audit import _report_identity
    require((os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==(source,tree),"RELEASE_ENV")
    require(os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED","PAPER_GUARD")
    os.nice(10)
    deadline=time.monotonic()+9
    now=datetime.now(timezone.utc)
    from co_market_sessions_hf6 import byma_paper_spot_phase
    require(byma_paper_spot_phase(now)=="CLOSED","OUTSIDE_WHEEL_ONLY")
    root=Path(os.getenv("POROTA_SHADOW_RUNTIME_ROOT",str(artifact_root(database_path())/"dynamic-shadow")))
    files=EvidenceFiles(root,payload_limit=4*1024**2)
    pointer,cut=pinned_cut(files,generation,source,tree)
    hot=cut["report"]
    record,cold=cold_for_cut(files,cut,min(deadline-5,time.monotonic()+3))
    stream,identity=_report_identity(files,record)
    try:
        require(identity[2]==record["compressed_bytes"],"COLD_SIZE")
        if cold:
            require(identity==cold["computed_identity"],"COLD_IDENTITY")
        entry=read_field(stream,record,deadline)
        current=os.fstat(stream.fileno())
        require(identity==[current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns],"COLD_CHANGED")
    finally:
        stream.close()
    result=comparison(entry,hot["entry_signal_lab"])
    result.update(source_sha=source,source_tree=tree,generation_id=pointer["generation_id"],
                  as_of=hot["as_of"],lab_as_of=entry["as_of"],observed_at=now.isoformat(),
                  cut_phase=hot["phase"],cut_session=hot["session"],historical=True,
                  cold_sha256=record["sha256"],real_orders_sent=0)
    return result

def alarm(_signum,_frame):
    raise Gap("READ_WALL_TIME_BOUND")

if __name__=="__main__":
    # Kill the read in the child itself, not just the remote Docker client.
    # SIGALRM protects canonical-reader and COLD reads even if the SSH caller
    # disconnects. The per-block deadline is defense in depth.
    signal.signal(signal.SIGALRM,alarm)
    signal.setitimer(signal.ITIMER_REAL,9)
    try:
        result=main(*sys.argv[1:4])
    except Gap as err:
        result=dict(status="NO_VERIFICADO",state="NO_VERIFICADO",reason=str(err),real_orders_sent=0)
    except Exception as err:
        result=dict(status="NO_VERIFICADO",state="NO_VERIFICADO",reason=type(err).__name__,real_orders_sent=0)
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
    raw=json.dumps(result,sort_keys=True,allow_nan=False,separators=(",",":"))
    if len(raw.encode())>240000:
        raw=json.dumps(dict(status="NO_VERIFICADO",state="NO_VERIFICADO",reason="OUTPUT_SCOPE_BOUND",real_orders_sent=0))
    print(raw)

