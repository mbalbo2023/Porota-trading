"""Bounded exact-installed CLOSED input proof diagnostic.

Read-only on rootless host; only native bounded DB proof, no provider traffic, no raw IDs/PIDs or
evidence content exported; no worker lock or report/checkpoint decompression.
"""
from datetime import datetime,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import argparse,json,re
ROOT=Path("/opt/porota-trading")
ART=ZoneInfo("America/Argentina/Buenos_Aires")
UTC_PATTERN=re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})\Z")
def stamp(raw):
    if not isinstance(raw, str) or not UTC_PATTERN.fullmatch(raw):
        raise ValueError("CLOCK_INVALID")
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)


PROBE='from scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE\nexec(CONTAINER_PROBE.split(\'\\ndef main():\',1)[0],globals())\nfrom rc6_shadow_runtime import worker as native\nimport sys,inspect\nfrom datetime import datetime,timezone\nfrom pathlib import Path\n\ndef unknown(reason):\n    return {\'state\':\'NO_VERIFICADO\',\'reason\':reason}\n\ndef audit_signature(worker,now,deep):\n    # One attempt per proof, native limits still apply. Trace only the native\n    # outer call, never inspect data rows, paths, hashes or exception strings\n    # beyond the exact allowlisted native sentinel values.\n    fn=native.closed_input_signature\n    src,line=inspect.getsourcelines(fn)\n    reasons={\n        \'if context["phase"] != "CLOSED" or local < settled:\':\'NOT_SETTLED\',\n        \'if safety is None or tuple(safety) != ("PRODUCTION_PAPER", 0):\':\'SAFETY_UNAVAILABLE\',\n        \'# sample: updates to older rows would be invisible.\':\'MUTABLE_TABLE_CAP\',\n        \'if time.monotonic() > deadline:\':\'DEADLINE\',\n        \'if source.is_symlink() or not source.is_file():\':\'SOURCE_ALIAS_OR_TYPE\',\n        \'except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):\':\'NATIVE_EXCEPTION\'}\n    codes=frozenset((\'SHADOW_CLOSED_PROBE_BUDGET\',\'SHADOW_CLOSED_RISK_SCHEMA\',\'SHADOW_CLOSED_RISK_ROWS\',\n        \'SHADOW_CLOSED_RISK_FUTURE\',\'SHADOW_CLOSED_EQUITY_SCHEMA\',\'SHADOW_CLOSED_EQUITY_ROWS\',\n        \'SHADOW_CLOSED_EQUITY_CLOCK_OR_CURRENCY\'))\n    names={x[0] for x in native._CLOSED_INPUT_TABLES}\n    result={\'state\':\'NO_VERIFICADO\',\'reason\':\'NATIVE_RETURN_UNKNOWN\'}\n    def local(frame,event,arg):\n        if event==\'exception\':\n            cls,exc,_=arg\n            known=str(exc) if cls is ValueError and type(exc) is ValueError else None\n            if known in codes:reason=known\n            elif isinstance(exc,sqlite3.Error):\n                reason={sqlite3.SQLITE_INTERRUPT:\'SQLITE_PROBE_INTERRUPTED\',\n                    sqlite3.SQLITE_BUSY:\'SQLITE_BUSY\',sqlite3.SQLITE_LOCKED:\'SQLITE_LOCKED\'}.get(\n                    getattr(exc,\'sqlite_errorcode\',None),\'SQLITE_UNVERIFIED\')\n            else:reason=\'NATIVE_EXCEPTION\'\n            result[\'reason\']=reason\n        elif event==\'return\':\n            if isinstance(arg,str) and len(arg)==64:\n                result.update(state=\'AVAILABLE\',reason=\'NATIVE_PROOF_AVAILABLE\')\n            elif result[\'reason\']==\'NATIVE_RETURN_UNKNOWN\':\n                idx=frame.f_lineno-line\n                local_values=frame.f_locals\n                if \'safety\' in local_values and (local_values[\'safety\'] is None or tuple(local_values[\'safety\']) != (\'PRODUCTION_PAPER\',0)):\n                    result[\'reason\']=\'SAFETY_UNAVAILABLE\'\n                elif (type(local_values.get(\'limit\')) is int and local_values[\'limit\']<0\n                      and local_values.get(\'name\') not in native._CLOSED_PROSPECTIVE_TAILS):\n                    result[\'reason\']=\'MUTABLE_TABLE_CAP\'\n                elif 0<=idx<len(src) and src[idx].strip()==\'return None\':\n                    result[\'reason\']=reasons.get(src[idx-1].strip(),\'NATIVE_RETURN_UNKNOWN\')\n            if result[\'state\']!=\'AVAILABLE\' and frame.f_locals.get(\'name\') in names:\n                result[\'table_role\']=frame.f_locals[\'name\']\n            deadline=frame.f_locals.get(\'deadline\')\n            if type(deadline) is float:\n                result[\'native_deadline_elapsed\']=time.monotonic()>deadline\n        return local\n    def trace(frame,event,arg):\n        if event==\'call\' and frame.f_code is fn.__code__:\n            frame.f_trace_lines=False\n            return local\n        return None\n    wall=time.monotonic();cpu=time.process_time()\n    assert sys.gettrace() is None\n    try:\n        sys.settrace(trace)\n        signature=fn(worker,now,deep_catalog=deep)\n    finally:\n        sys.settrace(None)\n    result[\'wall_seconds\']=round(time.monotonic()-wall,6)\n    result[\'cpu_seconds\']=round(time.process_time()-cpu,6)\n    return result\n\ndef run_probe():\n    sha,tree=sys.argv[1:3]\n    assert os.getenv(\'POROTA_BUILD_SHA\')==sha and os.getenv(\'POROTA_CANDIDATE_TREE_SHA\')==tree\n    assert os.getenv(\'POROTA_RC6_MARKET_PROVIDER\')==\'IOL_REST\' and os.getenv(\'EXECUTION_MODE\')==\'SIMULATION\' and os.getenv(\'REAL_ORDER_CAPABILITY\')==\'BLOCKED\'\n    os.nice(10)\n    before=observe_shadow_process()\n    if not before:return unknown(\'SHADOW_WORKER_UNAVAILABLE\')\n    files=EvidenceFiles(artifact_root(HOT)/\'dynamic-shadow\',payload_limit=131072)\n    status=files.read(\'status.json\')\n    if not isinstance(status,dict) or status.get(\'phase\')!=\'CLOSED\':return unknown(\'SHADOW_CLOSED_STATUS_UNAVAILABLE\')\n    history_before=files.read(PUBLICATION_HISTORY_FILE)\n    result=publication_window(files,before,status,sha,tree)\n    if result.get(\'state\')!=\'OBSERVED\':return unknown(\'SHADOW_GENERATION_EVIDENCE_UNAVAILABLE\')\n    if files.read(PUBLICATION_HISTORY_FILE)!=history_before or files.read(\'status.json\')!=status:\n        return unknown(\'SHADOW_PUBLICATION_CHANGED_DURING_READ\')\n    samples=history_before.get(\'observations\') if isinstance(history_before,dict) else None\n    if not isinstance(samples,list) or not samples or samples[-1]!=result[\'last_generation\']:\n        return unknown(\'SHADOW_PUBLICATION_HISTORY_UNAVAILABLE\')\n    count=len(samples)\n    if count>PUBLICATION_HISTORY_LIMIT: return unknown(\'SHADOW_PUBLICATION_HISTORY_UNAVAILABLE\')\n    history=Path(os.getenv(\'HIST_DB_PATH\',str(Path(os.getenv(\'DATA_DIR\',\'data\'))/\'market_history.db\')))\n    worker=native.ShadowRuntime(HOT,evidence_root=artifact_root(HOT)/\'dynamic-shadow\',\n        history_database=history if history.exists() else None,spool_audit=True,defer_audit=True)\n    configured=worker.capacity_controller.environ.get(\'POROTA_CAPACITY_SHADOW_PATH\')\n    owned=Path(worker.root/\'latest.json.gz\').absolute()\n    exact=bool(configured and Path(configured).absolute()==owned)\n    others=any(k.startswith(\'POROTA_CAPACITY_\') and k.endswith(\'_PATH\') and k!=\'POROTA_CAPACITY_SHADOW_PATH\' and v and Path(v).absolute()==owned\n               for k,v in worker.capacity_controller.environ.items())\n    raw_owned=any(p.absolute()==owned for p in worker.capacity_controller.protected_paths)\n    now=datetime.now(timezone.utc)\n    shallow=audit_signature(worker,now,False)\n    deep=audit_signature(worker,now,True)\n    after=observe_shadow_process()\n    if not after or before[\'pid\']!=after.get(\'pid\') or not instant(after.get(\'started_at\')) or abs((instant(before[\'started_at\'])-instant(after[\'started_at\'])).total_seconds())>.1:\n        return unknown(\'SHADOW_WORKER_CHANGED\')\n    return {\'state\':\'OBSERVED\',\'current_worker_bound\':True,\n        \'worker_started_at\':instant(before[\'started_at\']).isoformat(),\'at\':now.isoformat(),\n        \'exact_owned_latest_explicitly_configured\':exact,\'owned_latest_shared_other_role\':others,\n        \'raw_capacity_includes_owned_latest\':raw_owned,\n        \'verified_current_worker_full_publications_at_least\':count,\n        \'startup_12_publications_observed\':count>=12,\n        \'startup_private_counter_observed\':False,\n        \'shallow\':shallow,\'deep\':deep,\n        \'limitation\':\'Single-time execution of existing native bounded probe, not worker internal before/after equality, no published cut, no DB/provider/host write.\'}\n\nif not __debug__:raise RuntimeError(\'ASSERTIONS_DISABLED\')\ntry:\n    print(json.dumps(run_probe(),allow_nan=False,separators=(\',\',\':\')))\nexcept (OSError,ValueError,TypeError,AttributeError,KeyError,AssertionError):\n    print(json.dumps(unknown(\'SHADOW_IDLE_PROOF_UNAVAILABLE\'),allow_nan=False))\n'

def host():
    """This function runs streamed under rootless host identity; no host write."""
    import os, pwd, sys
    from datetime import datetime,timezone
    from zoneinfo import ZoneInfo
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    u=pwd.getpwuid(os.getuid())
    if u.pw_name!="porotaadmin" or os.getuid()!=os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot,read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    user=Identity.current()
    with scheduler_lock(user):
        state,_=read_release_state(user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"],state["attempt"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED",ATTEMPT)
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    ctr=manager.check_role(state,"shadow")
    cid=state["roles"]["shadow"]
    assert ctr["State"]["Running"] is True and not ctr["State"].get("OOMKilled") and ctr["Image"]==IMAGE and ctr["Id"]==cid
    started=ctr["State"]["StartedAt"]
    restart=ctr.get("RestartCount")
    assert type(restart) is int and restart>=0
    assert database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    cut=datetime.now(timezone.utc)
    assert stamp(INSTALLED)<=cut and stamp(started)<=cut
    response=manager.docker.command_result("container","exec",cid,"timeout","--kill-after=1s","7s",
                "python","-B","-c",PROBE,SOURCE,TREE,timeout=9)
    if response.returncode or len(response.stdout)>16384:
        data={"state":"NO_VERIFICADO","reason":"SHADOW_IDLE_PROOF_CONTAINER_PROBE_UNAVAILABLE"}
    else:
        data=json.loads(response.stdout)
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
        latest=manager.check_role(after,"shadow")
        assert latest["State"]["Running"] is True and latest["State"]["StartedAt"]==started and latest.get("RestartCount")==restart
    assert isinstance(data,dict) and data.get("state") in ("OBSERVED","NO_VERIFICADO")
    result={"status":data["state"],"deployment_sha":PRODUCT,"source_sha":SOURCE,"source_tree":TREE,
        "image_id":IMAGE,"attempt":ATTEMPT,"phase":MODE,"cut_at_utc":cut.isoformat(),
        "new_install_at_utc":stamp(INSTALLED).isoformat(),"host_mutations":0,"provider_requests":0,
        "read_only":True,"query_only":True,"real_orders_sent":0,"shadow_idle_proof":data,
        "days":[{"session_date_art":cut.astimezone(ART).date().isoformat()}]}
    return result

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("postdeploy",),required=True)
    for field in ("deployment-sha","source-sha","source-tree","image-id","attempt"):
        parser.add_argument("--"+field,required=True)
    args=parser.parse_args()
    source_root=Path("installed-code").resolve()
    sys.path.insert(0,str(source_root))
    from scripts.porota_actions_host import connection,ssh_run
    receipt=json.loads(args.receipt.read_bytes())
    expected={k:getattr(args,k) for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")}
    assert all(re.fullmatch("[a-f0-9]{40}",expected[k]) for k in ("deployment_sha","source_sha","source_tree"))
    assert re.fullmatch("sha256:[a-f0-9]{64}",expected["image_id"]) and re.fullmatch("[0-9]+-[0-9]+",expected["attempt"])
    physical=receipt["deployment_phases"]["physical_installation"]
    installed=datetime.fromisoformat(physical["containers_started_at"]).astimezone(timezone.utc).isoformat()
    assert physical["state"]=="DESPLEGADO" and receipt["health"]["orders_guard"]=="BLOCKED"
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    text=Path(__file__).read_text().rsplit("\ndef main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id"),("ATTEMPT","attempt")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and len(result.get("days",[]))==1
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"SHADOW_IDLE_PROOF",result.get("shadow_idle_proof",{}).get("reason","OBSERVED"),
          "real_orders_sent",result.get("real_orders_sent"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
