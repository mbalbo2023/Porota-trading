"""Census the inputs of the two SHADOW profiles for one sealed release and session."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import re
import sqlite3
import sys

DAY = "2026-12-02"
SHA = "9cc003d5f195a9040d8428d6353d89af53c20fd2"
TREE = "f0aef16e8aee80c0c29afcdc78c1a955072d3643"
IDENTITY = ("symbol","asset_class","settlement","currency","market")


def require(value, reason):
    if not value:
        raise ValueError(reason)


def stamp(value):
    if not value:
        return None
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc) if dt.tzinfo else None


def bag(value):
    return value if isinstance(value,dict) else {}


def label(value):
    text = str(value or "MISSING")
    return text if re.fullmatch(r"[A-Za-z0-9_. -]{1,90}",text) else "OTHER"


def inspect(counters, delays, reason, payload):
    summary = counters[reason]
    decision, quote, used, runtime = [bag(payload.get(x)) for x in ("decision","quote_used","inputs_used","runtime")]
    take = lambda category,item: summary[category].update([item])
    take("factual",label(decision.get("final_result")))
    take("native_schema",label(payload.get("schema")))
    take("native_strategy",label(runtime.get("strategy_id") or used.get("strategy_id") or payload.get("strategy_id")))
    take("capture_phase",label(payload.get("capture_phase")))
    take("hard_safety","present" if bag(used.get("hard_safety")) else "missing_or_empty")
    candidate = bag(used.get("candidate"))
    take("candidate","present" if candidate else "missing_or_empty")
    missing_model = [k for k in ("action","score","score_threshold","spread_bps","max_spread_bps","confirmation_count","required_confirmations") if candidate.get(k) is None]
    take("candidate_missing",",".join(missing_model) or "none")
    gates = [k for k in ("technical_gate","ai_gate","patrimonial_gate") if decision.get(k)]
    take("factual_gate_fields",",".join(gates) or "none")
    missing = [k for k in IDENTITY if str(quote.get(k) or "").strip().upper() in {"","UNKNOWN","NO_VERIFICADO"}]
    if decision.get("symbol") != quote.get("symbol"):
        missing.append("SYMBOL_DISAGREEMENT")
    take("identity_missing",",".join(missing) or "none")
    frozen,signal,decided=map(stamp,(payload.get("captured_at"),payload.get("signal_at"),payload.get("decision_at")))
    times={k:stamp(quote.get(k)) for k in ("observed_at","book_at","trade_at")}
    times["signal_at"]=signal
    later=sorted(k for k,v in times.items() if v and v>frozen)
    take("later_than_capture",",".join(later) or "none")
    take("capture_matches_observation","yes" if times["observed_at"] and frozen==times["observed_at"] else "no_or_absent")
    take("decision_cut","missing" if decided is None else "some_input_after_decision" if any(v and v>decided for v in times.values()) else "inputs_at_or_before_decision")
    if later:
        delta=(max(times[k] for k in later)-frozen).total_seconds()
        delays[reason].append(delta)
    take("separate_decision_clock","missing" if decided is None else "after_capture" if decided>frozen else "at_capture" if decided==frozen else "before_capture")
    # Independent replay of the already installed evaluator using only inputs
    # frozen by the spot strategy before its native decision timestamp.
    if (not missing and label(runtime.get("strategy_id"))=="SPOT_MOMENTUM_BASELINE"
            and payload.get("capture_phase")=="NATIVE_DECISION" and signal and decided
            and runtime.get("decision_at")==payload.get("decision_at") and runtime.get("signal_at")==payload.get("signal_at")
            and frozen==times["observed_at"] and all(v<=decided for v in times.values() if v)
            and candidate and not missing_model and bag(used.get("hard_safety"))):
        from rc6_shadow_profiles import evaluate_profiles, PROFILE_ORDER
        from rc6_decision_evidence_report import _profile_snapshot
        report=evaluate_profiles(_profile_snapshot(payload))["profiles"]
        for alt in PROFILE_ORDER[1:]:
            row=report[alt]
            gate=row.get("state")
            action=row.get("action")
            factual=decision.get("final_result")
            outcome="INSUFFICIENT_EVIDENCE"
            if gate in {"EVALUATED","HARD_SAFETY_BLOCKED"}:
                if action=="HOLD":
                    outcome="WOULD_WARN" if factual in {"OPENED_SIMULATED","OPEN_SIMULATED","OPEN","ENTER","BUY"} else "WOULD_REJECT"
                elif action in {"CANDIDATE_OPEN","BUY","OPEN"}:
                    outcome="WOULD_CONFIRM"
            take("replay_outcomes",outcome)
            take("replay_by_profile",alt+" "+outcome)
            take("replay_by_factual",label(factual)+" "+outcome)
        take("eligible_native_spot_decisions","yes")


def dist(seq):
    seq=sorted(seq)
    return {"n":len(seq),"min_seconds":round(seq[0],6),"median_seconds":round(seq[(len(seq)-1)//2],6),
            "p95_seconds":round(seq[(len(seq)*95+99)//100-1],6),"max_seconds":round(seq[-1],6),
            "under_second":sum(x<1 for x in seq),"at_least_minute":sum(x>=60 for x in seq)}


def remote(expected):
    root=Path("/opt/porota-trading")
    release=Path.home()/".local/state/porota-rc6/releases"/SHA/"source"
    require(os.geteuid()==os.getuid()!=0 and not any(p.is_symlink() for p in (release,*release.parents)), "UNSAFE_RELEASE_PATH")
    sys.path.insert(0,str(release))
    from cg_paper_workspace import artifact_root, checked_path
    from rc6_decision_evidence_report import _canonical_hash
    from rc6_shadow_profiles import PROFILE_ORDER
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates
    identity=Identity.current()
    with scheduler_lock(identity):
        _,current,meta=verified_host(root,identity)
        require(coordinates(current)==expected and current["source_sha"]==SHA and current["source_tree"]==TREE
                and current["shadow_isolated"] is True and meta["real_order_capability"]=="BLOCKED","INSTALLED_RELEASE_MISMATCH")
        path=checked_path(root/DB_RELATIVE)
        safety=database_snapshot(path)
        require(safety==current["database"] and safety["paper_mode"]=="PRODUCTION_PAPER" and type(safety["real_orders_sent"]) is int
                and safety["real_orders_sent"]==0,"INVALID_PAPER_GUARD")
        derived=checked_path(artifact_root(path)/"reports"/"counterfactual_learning.sqlite")
        with closing(sqlite3.connect(derived.as_uri()+"?mode=ro",uri=True,timeout=1)) as learning, closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=1)) as paper:
            for con in (learning,paper):
                con.execute("PRAGMA query_only=ON")
            cut=learning.execute("SELECT id,dataset,manifest,decisions FROM closures WHERE session=? AND release_sha=? AND revision=1",(DAY,SHA)).fetchone()
            require(cut is not None and hashlib.sha256(cut[1].encode()).hexdigest()==safety["dataset_sha256"],"CLOSURE_IDENTITY_MISMATCH")
            query="""SELECT e.decision_key,e.source_hash,c.reason,b.reason FROM evidence e
                    JOIN comparisons c ON (e.closure_id,e.decision_key)=(c.closure_id,c.decision_key)
                    JOIN comparisons b ON (b.closure_id,b.decision_key)=(e.closure_id,e.decision_key)
                    WHERE e.closure_id=? AND e.kind='DECISION' AND c.profile=? AND b.profile=?
                    AND c.outcome='INSUFFICIENT_EVIDENCE' AND b.outcome='INSUFFICIENT_EVIDENCE'"""
            grouped=defaultdict(lambda:defaultdict(Counter)); deltas=defaultdict(list); reasons=Counter(); total=0
            with closing(learning.execute(query,(cut[0],*PROFILE_ORDER[1:]))) as rows:
                while batch:=rows.fetchmany(64):
                    marks=",".join("?" for _ in batch)
                    with closing(paper.execute(f"SELECT decision_key,payload_sha256,payload_json FROM decision_evidence_snapshots WHERE decision_key IN ({marks})",[x[0] for x in batch])) as cur:
                        known={key:(sha,encoded) for key,sha,encoded in cur}
                    for key,sha,reason,other in batch:
                        require(reason==other and key in known and known[key][0]==sha,"DUAL_PROFILE_INPUT_MISMATCH")
                        payload=json.loads(known[key][1])
                        require(_canonical_hash(payload)==sha,"FROZEN_HASH_MISMATCH")
                        inspect(grouped,deltas,reason,payload); reasons[reason]+=1; total+=1
            require(cut[3]==total,"INCOMPLETE_CENSUS")
        require(safety==database_snapshot(path),"PAPER_GUARD_CHANGED")
        return {"read_only":True,"observed_at":datetime.now(timezone.utc).isoformat(),"real_orders_sent":0,"real_order_capability":"BLOCKED",
                "expected":expected,"session":DAY,"n":total,"paired_profiles":True,"verified_hashes":total,"manifest":cut[2],
                "per_decision_reasons":reasons,"per_reason":grouped,"later_delta":{reason:dist(values) for reason,values in deltas.items()}}


if __name__=="__main__":
    if sys.argv[1]=="remote":
        try:
            print(json.dumps(remote(json.loads(sys.argv[2]))))
        except Exception as exc:
            code=str(exc)
            print(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,90}",code) else "NATIVE_CENSUS_"+type(exc).__name__.upper())
            raise SystemExit(1)
    else:
        import postdeploy_guard as guard
        from scripts.porota_actions_host import connection, decode_receipt, ssh_run
        r=decode_receipt(Path(sys.argv[1]).read_bytes())
        pin=guard.read_pin(guard.FOLDER/"postdeploy_pin.json")
        coords=guard.validate(r,pin)
        with connection(os.environ) as (ssh,_,_):
            result=ssh_run(ssh,["/usr/bin/python3","-I","-B","-","remote",json.dumps(coords)],data=Path(__file__).read_bytes(),timeout=180)
        output=result.stdout.decode().strip()
        if result.returncode:
            raise ValueError(output if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}",output) else "NATIVE_SOURCE_CENSUS_FAILED")
        evidence=json.loads(output)
        require(evidence["expected"]==coords and evidence["read_only"] is True and evidence["real_orders_sent"]==0,"CENSUS_GUARD_MISMATCH")
        Path(sys.argv[2]).write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n")
        print(evidence["per_decision_reasons"])
