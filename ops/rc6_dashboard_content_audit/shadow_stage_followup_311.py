"""Bounded exact-installed SHADOW CPU stage/cold/idle receipt diagnostic.

Read-only on rootless host; no DB scan or provider traffic, no raw IDs/PIDs or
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


PROBE='# The installed metrics reader already knows EvidenceFiles, publication_window,\n# cold_queue, exact process identity, instant(), and the 16-receipt cap.\nfrom scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE\nexec(CONTAINER_PROBE.split(\'\\ndef main():\', 1)[0], globals())\nfrom co_market_sessions_hf6 import byma_paper_spot_phase, BYMA_PAPER_SPOT_CLOSE\nimport re\nfrom rc6_shadow_runtime.cold_audit import Directory, IDENT, EPOCH, _manifest, resolve\n\nSTAGES = frozenset((\'family_execution\',\'state_and_inputs\',\'preopen\',\'planner_pipeline\',\n                    \'family_routing\',\'economic_exit_lab\',\'entry_signal_lab\',\n                    \'operational_funnel\',\'durable_serialization\'))\nSTORAGE = frozenset((\'computed\',\'latest\',\'checkpoint\'))\nPHASES = frozenset((\'OPEN\',\'PREOPEN\',\'CLOSED\'))\nBOUND_SECONDS = 3600\n\ndef unknown(reason):\n    return {\'state\':\'NO_VERIFICADO\',\'reason\':reason}\n\ndef duration(value):\n    return round(value,6) if type(value) in (float,int) and math.isfinite(value) and 0 <= value <= BOUND_SECONDS else None\n\ndef peak(value):\n    return value if type(value) is int and 0 <= value <= 16*1024**2 else None\n\ndef projection(data, names, convert):\n    if not isinstance(data,dict):return {}\n    return {key:convert(data[key]) for key in sorted(names & data.keys()) if convert(data[key]) is not None}\n\ndef stage_profile(timing):\n    if not isinstance(timing,dict) or timing.get(\'tick_measurement_boundary\')!=\'BEFORE_STATUS_AND_CURRENT\':\n        return unknown(\'SHADOW_STAGE_BOUNDARY_UNVERIFIED\')\n    wall=duration(timing.get(\'tick_seconds\'));cpu=duration(timing.get(\'tick_cpu_seconds\'))\n    if wall is None or cpu is None or timing.get(\'poll_seconds\')!=30:\n        return unknown(\'SHADOW_STAGE_TOTAL_UNVERIFIED\')\n    stage_wall=projection(timing.get(\'stages_seconds\'), STAGES, duration)\n    stage_cpu=projection(timing.get(\'stages_cpu_seconds\'), STAGES, duration)\n    stage_rss=projection(timing.get(\'stages_process_peak_rss_kib\'), STAGES, peak)\n    if not stage_wall or stage_wall.keys()!=stage_cpu.keys() or stage_cpu.keys()!=stage_rss.keys():\n        return unknown(\'SHADOW_STAGE_COUNTERS_UNVERIFIED\')\n    if any(v>wall+.01 for v in stage_wall.values()) or any(v>cpu+.01 for v in stage_cpu.values()):\n        return unknown(\'SHADOW_STAGE_COUNTERS_UNVERIFIED\')\n    storage={}\n    src=timing.get(\'storage_profile\')\n    if isinstance(src,dict):\n        for key in sorted(STORAGE & src.keys()):\n            row=src[key]\n            if isinstance(row,dict):\n                stats=projection(row, {\'wall_seconds\',\'cpu_seconds\'}, duration)\n                stats.update(projection(row, {\'peak_rss_kib\',\'major_faults\',\'block_outputs\'}, peak))\n                if stats:storage[key]=stats\n    return {\'state\':\'OBSERVED\',\'poll_seconds\':30,\'tick_wall_seconds\':wall,\'tick_cpu_seconds\':cpu,\n            \'stages_wall_seconds\':stage_wall,\'stages_cpu_seconds\':stage_cpu,\n            \'stages_process_peak_rss_kib\':stage_rss,\'storage_profile\':storage,\n            \'process_lifetime_peak_rss_kib\':peak(timing.get(\'process_peak_rss_kib\'))}\n\ndef idle_projection(row,pointer,status,worker,now,phase):\n    if not isinstance(row,dict) or row.get(\'last_generation_id\')!=pointer[\'generation_id\']:\n        return {\'state\':\'NOT_MATCHED\',\'source_freshness_renewed\':None}\n    hb=instant(row.get(\'heartbeat_at\'));cut=instant(status.get(\'as_of\'));started=instant(worker.get(\'started_at\'))\n    valid=(row.get(\'schema\')==\'rc6.shadow-closed-idle.v1\' and row.get(\'state\')==\'SHADOW_IDLE_MARKET_CLOSED\'\n           and row.get(\'source_freshness_renewed\') is False and row.get(\'real_routes\')==\'NOT_CALLED\'\n           and type(row.get(\'real_orders_sent\')) is int and row[\'real_orders_sent\']==0 and\n           row.get(\'last_source_as_of\')==status.get(\'as_of\') and status.get(\'phase\')==\'CLOSED\' and\n           hb and cut and started and started<=cut<=hb<=now)\n    if not valid:return unknown(\'SHADOW_IDLE_RECEIPT_UNVERIFIED\')\n    seconds=(now-hb).total_seconds()\n    return {\'state\':\'SHADOW_IDLE_MARKET_CLOSED\' if phase==\'CLOSED\' and seconds<=120 else \'HISTORICAL_IDLE_NOT_CURRENT\',\n            \'heartbeat_at\':hb.isoformat(),\'heartbeat_age_s\':round(seconds,3),\n            \'source_freshness_renewed\':False}\n\ndef cold_projection(files, latest,status):\n    ident=latest.get(\'cold_snapshot_id\')\n    if not isinstance(ident,str) or not IDENT.fullmatch(ident):\n        return unknown(\'SHADOW_COLD_SNAPSHOT_UNVERIFIED\')\n    result=cold_queue(files,latest)\n    if result.get(\'state\')!=\'OBSERVED\' or result.get(\'matches_current_generation\') is not True:\n        return result\n    if result.get(\'queue_state\')!=\'COMPLETE\':return result\n    try:\n        with Directory(files) as directory:\n            queue=directory.read(\'queue.json\')\n            if not isinstance(queue,dict) or queue.get(\'snapshot_id\')!=ident or queue.get(\'state\')!=\'COMPLETE\':\n                return unknown(\'SHADOW_COLD_QUEUE_CHANGED\')\n            manifest=_manifest(directory,queue)\n        if (manifest.get(\'source_as_of\') != status.get(\'as_of\') or\n                manifest.get(\'configuration_fingerprint\')!=status.get(\'configuration_fingerprint\')):\n            return unknown(\'SHADOW_COLD_SOURCE_UNVERIFIED\')\n        ref={\'schema\':\'rc6.computed-audit-reference.v2\',\'state\':\'PENDING\',\'snapshot_id\':ident,\n             \'manifest_sha256\':queue[\'manifest_sha256\'],\'epoch\':EPOCH,\'source_as_of\':status[\'as_of\'],\n             \'configuration_fingerprint\':status[\'configuration_fingerprint\'],\'deadline_at\':manifest[\'deadline_at\']}\n        # Native resolve verifies the existing immutable file identity, not its\n        # large compressed body. This reader never opens/reads a COLD pack.\n        complete=resolve(files,ref)\n        wall=duration(complete.get(\'wall_seconds\'));cpu=duration(complete.get(\'cpu_seconds\'))\n        if complete.get(\'state\')!=\'COMPLETE\' or wall is None or cpu is None:\n            return unknown(\'SHADOW_COLD_TIMING_UNVERIFIED\')\n        return {**result,\'receipt_verified\':True,\'wall_seconds\':wall,\'cpu_seconds\':cpu}\n    except (OSError,ValueError,TypeError,AttributeError,KeyError):\n        return unknown(\'SHADOW_COLD_RECEIPT_UNVERIFIED\')\n\ndef observe(files, worker, sha, tree, now):\n    # Read only the tiny digest-checked metadata. Never enter EvidenceFiles\n    # (its context manager is a writer lock); no report or checkpoint bytes.\n    status=files.read(\'status.json\'); pointer=files.read(\'CURRENT.json\')\n    if not isinstance(status,dict) or not isinstance(pointer,dict):return unknown(\'SHADOW_STATUS_OR_POINTER_ABSENT\')\n    window=publication_window(files,worker,status,sha,tree)\n    if window.get(\'state\')!=\'OBSERVED\':return unknown(\'SHADOW_GENERATION_EVIDENCE_UNAVAILABLE\')\n    latest=window[\'last_generation\']\n    pub=files.read(\'publication.json\')\n    if (not isinstance(pub,dict) or pub.get(\'schema\')!=\'rc6.publication-cost.v1\' or\n            any(pointer.get(k)!=latest.get(k) or pub.get(k)!=pointer.get(k) for k in PUBLICATION_COORDINATES)\n            or type(pointer.get(\'sequence\')) is not int or pointer[\'sequence\']<1\n            or not all(isinstance(pointer.get(k),str) and re.fullmatch(r\'[0-9a-f]{64}\',pointer[k]) for k in (\'generation_id\',\'manifest_sha256\'))\n            or pub.get(\'source_as_of\')!=status.get(\'as_of\') or pub.get(\'source_as_of\')!=latest.get(\'source_as_of\')\n            or pub.get(\'publish_completed_at\')!=latest.get(\'publish_completed_at\')\n            or pub.get(\'total_seconds\')!=latest.get(\'total_seconds\') or pub.get(\'total_cpu_seconds\')!=latest.get(\'total_cpu_seconds\')\n            or latest.get(\'phase\')!=status.get(\'phase\') or latest.get(\'phase\') not in PHASES):\n        return unknown(\'SHADOW_PUBLICATION_BINDING_UNVERIFIED\')\n    at=instant(status[\'as_of\']);published=instant(pub[\'publish_completed_at\'])\n    if (not at or not published or not at<=published<=now or duration(pub.get(\'total_seconds\')) is None or duration(pub.get(\'total_cpu_seconds\')) is None):\n        return unknown(\'SHADOW_PUBLICATION_CLOCK_UNVERIFIED\')\n    profile=stage_profile(status.get(\'generation_timing\'))\n    if profile.get(\'state\')!=\'OBSERVED\' or latest.get(\'tick_seconds\')!=profile.get(\'tick_wall_seconds\'):\n        return unknown(\'SHADOW_STAGE_COUNTERS_UNVERIFIED\')\n    if profile[\'tick_cpu_seconds\']>pub[\'total_cpu_seconds\']+.01 or profile[\'tick_wall_seconds\']>pub[\'total_seconds\']+.01:\n        return unknown(\'SHADOW_STAGE_TOTAL_UNVERIFIED\')\n    phase=byma_paper_spot_phase(now)\n    idle=idle_projection(files.read(\'idle.json\'),pointer,status,worker,now,phase)\n    cold=cold_projection(files,latest,status)\n    # Detect a racing publication without retrying or taking a writer lock.\n    if files.read(\'CURRENT.json\')!=pointer or files.read(\'status.json\')!=status or files.read(\'publication.json\')!=pub:\n        return unknown(\'SHADOW_PUBLICATION_CHANGED_DURING_READ\')\n    age_s=(now-at).total_seconds()\n    return {\'state\':\'OBSERVED\',\'calendar_phase\':phase,\'generation_phase\':status[\'phase\'],\n            \'source_as_of\':at.isoformat(),\'source_age_s\':round(age_s,3),\'publication_at\':published.isoformat(),\n            \'worker_started_at\':instant(worker[\'started_at\']).isoformat(),\'current_worker_bound\':True,\n            \'generation_sequence\':pointer[\'sequence\'],\'stage_profile\':profile,\n            \'publication\':projection(pub,{\'total_seconds\',\'total_cpu_seconds\',\'publish_seconds\',\'prune_seconds\'},duration),\n            \'idle\':idle,\'cold_queue\':cold,\n            \'historical_source_only\':age_s>120 or idle.get(\'source_freshness_renewed\') is False or idle.get(\'state\')==\'NO_VERIFICADO\' or phase!=status[\'phase\'],\n            \'limitation\':\'Bounded digest-checked status, publication history/pointer and COLD receipt identity. No full-cut or pack verification; stage times describe the last committed cut, not current CPU. No readiness inference.\'}\n\ndef run_probe():\n    import re\n    # expose regex to the bounded helper (installed metrics prefix imports no re).\n    globals()[\'re\']=re\n    sha,tree=sys.argv[1:3]\n    assert os.getenv(\'POROTA_BUILD_SHA\')==sha and os.getenv(\'POROTA_CANDIDATE_TREE_SHA\')==tree\n    assert os.getenv(\'POROTA_RC6_MARKET_PROVIDER\')==\'IOL_REST\' and os.getenv(\'EXECUTION_MODE\')==\'SIMULATION\' and os.getenv(\'REAL_ORDER_CAPABILITY\')==\'BLOCKED\'\n    os.nice(10)\n    before=observe_shadow_process()\n    if not before:return unknown(\'SHADOW_WORKER_UNAVAILABLE\')\n    files=EvidenceFiles(artifact_root(HOT)/\'dynamic-shadow\',payload_limit=131072)\n    result=observe(files,before,sha,tree,datetime.now(timezone.utc))\n    after=observe_shadow_process()\n    if (not after or before[\'pid\']!=after.get(\'pid\') or not instant(after.get(\'started_at\'))\n            or abs((instant(before[\'started_at\'])-instant(after[\'started_at\'])).total_seconds())>.1):\n        return unknown(\'SHADOW_WORKER_CHANGED\')\n    return result\n\nif not __debug__:raise RuntimeError("ASSERTIONS_DISABLED")\ntry:\n    print(json.dumps(run_probe(),allow_nan=False,separators=(",",":")))\nexcept (OSError,ValueError,TypeError,AttributeError,KeyError,AssertionError):\n    print(json.dumps(unknown("SHADOW_STAGE_RECEIPT_UNAVAILABLE"),allow_nan=False))\n'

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
        data={"state":"NO_VERIFICADO","reason":"SHADOW_STAGE_CONTAINER_PROBE_UNAVAILABLE"}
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
        "read_only":True,"query_only":True,"real_orders_sent":0,"shadow_stage":data,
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
    print("READ_ONLY",result.get("status"),"SHADOW_STAGE",result.get("shadow_stage",{}).get("reason","OBSERVED"),
          "real_orders_sent",result.get("real_orders_sent"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
