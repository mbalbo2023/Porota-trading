"""Exact read-only diagnostic for a blocked deferred SHADOW deploy epoch.

No Journal/Ledger constructor, no replay/close/bridge, no provider request.
Only bounded metadata, canonical selector attempt statuses, and the sanitized
published receipt. Never returns seed/checkpoint/cut payloads or raw rows.
"""


def bounded_deferred_deploy_block(database, *, expected_source_sha, expected_source_tree,
                                  expected_session, expected_epoch):
    import os, re, stat, sqlite3, time, shutil
    from collections import Counter
    from contextlib import closing
    from pathlib import Path
    from datetime import date, datetime, timezone
    from cg_paper_workspace import artifact_root
    from bs_instrument_contracts import aware_datetime
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.rc6_deferred_deploy_continuity import _private
    from rc6_shadow_runtime.deferred_learning import Journal, MAX_CUTS, PHYSICAL_BYTES, FREE_FLOOR_BYTES
    import rc6_paper_selector_schedule as schedule
    from rc6_trader_dashboard.deferred import _read as read_status, SCHEMA as STATUS_SCHEMA, STATES as STATUS_STATES

    started=time.monotonic(); deadline=started+3.0; vm=0
    result={"state":"NO_VERIFICADO","scope":"EXACT_UNBRIDGED_DEFERRED_SHADOW_EPOCH_METADATA",
            "read_only":True,"host_mutations":0,"provider_requests":0,
            "budget_seconds":3.0,"vm_step_cap":250000,
            "source_sha":expected_source_sha,"source_tree":expected_source_tree,
            "session":expected_session,"producer_epoch":expected_epoch,
            "learning_evaluation":False,"entry_authority":False}
    reason="EXACT_RELEASE_OR_EPOCH_UNVERIFIED"
    def need(v): 
        if not v:raise ValueError("DEFERRED_DIAGNOSTIC_CONTRACT")
    def expired():
        return time.monotonic()>=deadline or vm>=250000
    def progress():
        nonlocal vm
        vm+=1000
        return int(expired())
    def hexstr(v,n=64):
        return isinstance(v,str) and re.fullmatch(r"[0-9a-f]{"+str(n)+"}",v) is not None
    def code(v):
        return v if isinstance(v,str) and re.fullmatch(r"(?:DEFERRED|PAPER_PLANNED)_[A-Z_]{1,90}",v) else "NO_VERIFICADO"
    def same_file(path):
        s=_private(path)
        return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)
    now=datetime.now(timezone.utc)

    try:
        need(hexstr(expected_source_sha,40) and hexstr(expected_source_tree,40) and hexstr(expected_epoch)
             and date.fromisoformat(expected_session).isoformat()==expected_session
             and (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==(expected_source_sha,expected_source_tree)
             and os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED")
        result.update(phase=byma_paper_spot_phase(now),checked_at=now.isoformat(),
                      deferred_enabled=os.getenv("POROTA_SHADOW_DEFERRED_LEARNING","false").lower()=="true")
        artifacts=artifact_root(database)
        path=artifacts/"dynamic-shadow-deferred"/(expected_session+"-"+expected_epoch)/"shadow-cuts.sqlite"
        selection=artifacts/"paper-operational-selection"
        # Check existing file identities; never create dirs/locks/journals.
        reason="JOURNAL_PRIVATE_IDENTITY_UNVERIFIED"
        _private(path.parent.parent,directory=True);_private(path.parent,directory=True)
        before=same_file(path)
        need(0<before[2]<=PHYSICAL_BYTES)
        # Journal.peek_binding is a static mode=ro method, with bounded digest
        # decoding. Inspect length first, and do not use Journal constructor.
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.05)) as db:
            db.execute("PRAGMA query_only=ON");db.set_progress_handler(progress,1000)
            size=db.execute("SELECT length(blob) FROM binding WHERE id=1").fetchone()
            need(size and 0<size[0]<=18*1024*1024+65536)
        reason="JOURNAL_BINDING_UNVERIFIED"
        binding=Journal.peek_binding(path)
        need(binding.get("producer_epoch")==expected_epoch and binding.get("session")==expected_session
             and binding.get("source_sha")==expected_source_sha and binding.get("source_tree")==expected_source_tree
             and hexstr(binding.get("source_identity")) and not expired())
        base=binding.get("base_producer_sequence",0)
        need(type(base) is int and 0<=base<=schedule.MAX_ATTEMPTS)
        result["binding"]={"state":"VERIFIED","exact_release_epoch_session":True,
                           "planned_base":base,"physical_bytes":before[2]}
        reason="JOURNAL_STATUS_READ_UNVERIFIED"
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.05)) as db:
            db.execute("PRAGMA query_only=ON");db.set_progress_handler(progress,1000)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,131072);db.execute("BEGIN")
            names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 8")}
            need(names=={"binding","cuts","progress","capture_attempt","last_report","bridge"})
            # No cut blob, seed or progress blob read. Key+counter rows only.
            cuts=db.execute("SELECT seq,sha,nbytes,raw_nbytes FROM cuts ORDER BY seq LIMIT ?",(MAX_CUTS+1,)).fetchall()
            need(len(cuts)<=MAX_CUTS and all(type(r[0]) is int and r[0]>0 and hexstr(r[1]) and
                 type(r[2]) is int and type(r[3]) is int and r[2]>=0 and r[3]>=0 for r in cuts))
            latest=cuts[-1][0] if cuts else 0
            contiguous=latest==len(cuts) and all(r[0]==i for i,r in enumerate(cuts,1))
            progressrow=db.execute("SELECT seq,head FROM progress WHERE id=1").fetchone()
            need(progressrow and type(progressrow[0]) is int and 0<=progressrow[0]<=latest and hexstr(progressrow[1]))
            processed,head=progressrow
            cursor_hash=("0"*64 if processed==0 else next((r[1] for r in cuts if r[0]==processed),None))
            need(head==cursor_hash)
            pending=db.execute("SELECT seq,at,reason FROM capture_attempt WHERE id=1").fetchone()
            if pending:need(type(pending[0]) is int and pending[0]==latest+1 and aware_datetime(pending[1])<=now)
            bridge=db.execute("SELECT head,seal_sha FROM bridge WHERE id=1").fetchone()
            if bridge:need(all(hexstr(x) for x in bridge))
            report=db.execute("SELECT seq FROM last_report WHERE id=1").fetchone()
            need(not report or type(report[0]) is int and 0<=report[0]<=processed)
            status=("DEFERRED_CAPTURE_UNRESOLVED" if pending else "DEFERRED_CUT_GAP" if not contiguous
                    else "DEFERRED_BACKLOG" if latest>processed else "DEFERRED_PREFIX_REPLAYED")
            result["journal"]={"state":"OBSERVED","status":status,"captured":latest,"captured_rows":len(cuts),
                "processed":processed,"backlog":latest-processed,"planned_base":base,"last_planned_sequence":base+latest,
                "sequence_contiguous":contiguous,"processed_head_matches_cut":True,
                "payload_bytes":sum(r[2] for r in cuts),"expanded_bytes":sum(r[3] for r in cuts),
                "unresolved_sequence":base+pending[0] if pending else None,
                "unresolved_reason":code(pending[2]) if pending else None,
                "bridge_row_present":bool(bridge),"bridge_head_matches_cursor":bool(bridge and bridge[0]==head),
                "bridge_seal_sha":bridge[1] if bridge else None,
                "last_report_sequence":report[0] if report else None,
                "disk_free_floor_met":shutil.disk_usage(path.parent).free>=FREE_FLOOR_BYTES}
            need(db.total_changes==0 and db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0]==1 and not expired())

        # Explicit coordinates avoid using any consumer's current session as a
        # substitute. The installed canonical seal reader is read-only and
        # restricted to a private <=8MiB / <=2048 attempt epoch file.
        reason="PLANNED_SESSION_SEAL_READ_UNVERIFIED"
        seal=schedule.planned_session_seal(selection,expected_session,
                  expected_source_identity=binding["source_identity"],source_sha=expected_source_sha,source_tree=expected_source_tree)
        result["seal"]={"state":seal.get("state") if seal.get("state") in ("SEALED","NO_VERIFICADO") else "NO_VERIFICADO"}
        if seal.get("state")=="SEALED":
            need(seal.get("epoch")==expected_epoch and type(seal.get("complete")) is bool
                 and type(seal.get("continuity_verified")) is bool and type(seal.get("final_sequence")) is int
                 and 0<=seal["final_sequence"]<=schedule.MAX_ATTEMPTS and hexstr(seal.get("seal_sha"))
                 and hexstr(seal.get("final_terminal_sha")))
            result["seal"].update(complete=seal["complete"],continuity_verified=seal["continuity_verified"],
                                  final_sequence=seal["final_sequence"],seal_sha=seal["seal_sha"])
        else:result["seal"]["reason"]=code(seal.get("reason"))

        # Inspect canonical attempt metadata independently, even if no seal.
        # _connect defaults write=False (mode=ro), no Ledger constructor.
        reason="SELECTOR_ATTEMPT_STATUS_READ_UNVERIFIED"
        schedule_path=schedule._path(selection,expected_session,source_sha=expected_source_sha,source_tree=expected_source_tree)
        with closing(schedule._connect(schedule_path,write=False)) as db:
            db.set_progress_handler(progress,1000);db.execute("BEGIN")
            meta=schedule._meta(db,expected_session,binding["source_identity"],source_sha=expected_source_sha,source_tree=expected_source_tree)
            need(meta["epoch"]==expected_epoch)
            states=Counter();first_failed=None;last_state=None;prev=schedule.ZERO;prior_at=None;chain=True;count=0
            for row in db.execute("SELECT seq,start,start_sha,terminal,terminal_sha FROM attempts ORDER BY seq LIMIT ?",(schedule.MAX_ATTEMPTS+1,)):
                need(not expired());count+=1;need(count<=schedule.MAX_ATTEMPTS)
                item=schedule._attempt(row,meta)
                at=aware_datetime(item["planned_as_of"])
                if item["sequence"]!=count or item["prev_terminal_sha"]!=prev or (prior_at is not None and at<=prior_at):
                    chain=False
                if not item["terminal_sha"] and item["state"]!="STARTED":chain=False
                states[item["state"]]+=1
                if first_failed is None and item["state"] in ("STARTED","FAILED"):
                    first_failed={"sequence":item["sequence"],"state":item["state"],"reason":code(item["reason"])}
                last_state=item["state"];prior_at=at;prev=item["terminal_sha"]
            result["planned_attempts"]={"state":"OBSERVED" if chain else "NO_VERIFICADO",
                "count":count,"counts":dict(states),"chain_metadata_consistent":chain,
                "first_noncommitted":first_failed,"last_state":last_state,
                "captured_prefix_covers_all_attempts":base+latest==count,
                "missing_from_captured_tail":max(0,count-(base+latest)),
                "seal_row_present":bool(db.execute("SELECT 1 FROM seal WHERE id=1").fetchone())}
            need(db.total_changes==0 and db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0]==1 and not expired())

        # Published status envelope verified via fixed-file, bounded READ
        # method, only export whitelisted scalars, never arbitrary content.
        result["published_status"]={"state":"NO_VERIFICADO"}
        try:
            s=read_status(artifacts/"dynamic-shadow")
            need(s.get("schema")==STATUS_SCHEMA and s.get("source_sha")==expected_source_sha and
                 s.get("source_tree")==expected_source_tree and s.get("mode")=="SHADOW" and
                 s.get("entry_authority") is False and s.get("decision_effect")=="NONE" and
                 type(s.get("real_orders_sent")) is int and s["real_orders_sent"]==0 and
                 type(s.get("provider_requests")) is int and s["provider_requests"]==0 and
                 s.get("scope")=="PLANNED_CAPTURED_PREFIX_NOT_COMPLETE_UNIVERSE")
            at=aware_datetime(s["as_of"]);need(at<=now)
            state=s.get("status")
            if isinstance(state,str) and (state in STATUS_STATES or state in {"DEFERRED_ARCHIVE_COMPLETED","DEFERRED_ARCHIVE_UNVERIFIED"}):
                result["published_status"]={"state":"OBSERVED","status":state,
                    "phase":s["phase"] if s.get("phase") in {"OPEN","CLOSED","PREOPEN"} else "NO_VERIFICADO",
                    "session_matches_epoch":s.get("session")==expected_session,
                    "source_identity_matches_epoch":s.get("source_identity")==binding["source_identity"],
                    "age_seconds":round((now-at).total_seconds(),3),
                    "unresolved_reason":code(s.get("unresolved_reason")) if s.get("unresolved_reason") else None}
                for k in ("captured","processed","backlog","planned_base","last_planned_sequence","unresolved_sequence","processed_this_drain","retained_epochs"):
                    v=s.get(k)
                    if v is None or type(v) is int and 0<=v<2**63:result["published_status"][k]=v
        except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
            pass

        # Report code branches, not invented completion/predecessor behavior.
        blockers=[]
        j=result["journal"];sl=result["seal"];pl=result["planned_attempts"]
        if sl["state"]!="SEALED":blockers.append("PLANNED_SEAL_UNVERIFIED")
        elif sl["complete"] is not True:blockers.append("PLANNED_SEAL_INCOMPLETE")
        if pl.get("first_noncommitted"):blockers.append("NONCOMMITTED_SELECTOR_ATTEMPT")
        if not j["sequence_contiguous"]:blockers.append("CAPTURE_SEQUENCE_GAP")
        if j["unresolved_sequence"] is not None:blockers.append("UNRESOLVED_CAPTURE")
        if j["backlog"]:blockers.append("CAPTURE_BACKLOG")
        if sl["state"]=="SEALED" and sl["final_sequence"]!=j["last_planned_sequence"]:
            blockers.append("SEALED_SEQUENCE_DIFFERS_FROM_CAPTURED_PREFIX")
        if not j["bridge_row_present"]:blockers.append("BRIDGE_ABSENT")
        elif sl["state"]!="SEALED" or j["bridge_seal_sha"]!=sl.get("seal_sha") or not j["bridge_head_matches_cursor"]:
            blockers.append("BRIDGE_METADATA_MISMATCH")
        else:
            reason="BRIDGE_CANONICAL_STATUS_UNVERIFIED"
            # Static method mode=ro; only in the exceptional existing-bridge
            # case. Bounded checkpoint decoder, never performs bridge writes.
            need(not expired())
            j["canonical_bridge_verified"]=Journal.bridge_exists(path)
            if not j["canonical_bridge_verified"]:blockers.append("BRIDGE_UNVERIFIED")
        reason="SOURCE_CHANGED_OR_READ_BUDGET"
        need(not expired() and same_file(path)==before)
        result.update(state="OBSERVED",blockers=blockers,unbridged_evidence=bool(blockers),
                      limitation="METADATA_AND_CANONICAL_SEAL_NOT_RAW_CAPTURE_REPLAY_OR_LEARNING_VALIDATION")
    except (OSError,ValueError,TypeError,KeyError,AttributeError,sqlite3.Error,OverflowError,IndexError):
        result["state"]="NO_VERIFICADO";result["reason"]="READ_BUDGET_EXPIRED" if expired() else reason
    finally:
        result["elapsed_ms"]=round((time.monotonic()-started)*1000,3)
        result["vm_steps_upper_approx"]=vm
    return result


if __name__ == "__main__":
    import json,sys
    from cg_paper_workspace import database_path
    try:
        observed=bounded_deferred_deploy_block(database_path(),expected_source_sha=sys.argv[1],
            expected_source_tree=sys.argv[2],expected_epoch=sys.argv[3],expected_session=sys.argv[4])
    except (OSError,ValueError,TypeError,KeyError,AttributeError,IndexError,ImportError):
        observed={"state":"NO_VERIFICADO","reason":"FRAGMENT_RELEASE_OR_IMPORT_UNVERIFIED",
                  "read_only":True,"host_mutations":0,"provider_requests":0}
    print(json.dumps(observed,allow_nan=False))
