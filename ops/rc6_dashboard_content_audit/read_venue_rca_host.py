"""Exact historical scanner dollar venue RCA (READ_ONLY)."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
OBSERVER = '"""Exact historical dollar-venue subcauses from the retained scanner outcomes.\nNo provider requests, no raw asset payload, symbol, hash or market data exported.\n"""\nimport collections,hashlib,inspect,json,os,signal,sqlite3,sys,textwrap,time as clock\nfrom datetime import date,datetime,time,timedelta,timezone\nfrom zoneinfo import ZoneInfo\n\nTARGET="IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"\nFIELDS={"USD_MEP":"dollar","USD_CCL":"cable"}\nREASONS=("LINKS_ABSENT","LINKS_INVALID","LINK_MISSING","LINK_MISMATCH","LINK_DUPLICATE")\nFAMILIES=("ACCIONES","CEDEARS","BONOS","OBLIGACIONES")\nDAYS=("2026-12-16","2026-12-17","2026-12-18")\nEXPECTED={\n DAYS[0]:{"ACCIONES":24,"CEDEARS":166,"BONOS":10,"OBLIGACIONES":38},\n DAYS[1]:{"ACCIONES":37,"CEDEARS":202,"BONOS":12,"OBLIGACIONES":41},\n DAYS[2]:{"ACCIONES":28,"CEDEARS":155,"BONOS":12,"OBLIGACIONES":45},\n}\nLINEAGE={\n DAYS[0]:("08f9a136deb51a80b087960865fd1d7a6cb4c71b","e308014261182503e5c12baf32cac50d44a2e2ee"),\n DAYS[1]:("23486e72e88ebe9182b804ea34ae7ab7a9b3ce4b","204c027bd786e73fc5e731e6986faabb714eb625"),\n DAYS[2]:("23486e72e88ebe9182b804ea34ae7ab7a9b3ce4b","204c027bd786e73fc5e731e6986faabb714eb625"),\n}\nBASELINE="6b035924835b034f3451a7a7425dd59a19cc359414abd9b02f216326d9c1300f"\nTZ=ZoneInfo("America/Argentina/Buenos_Aires")\nSOURCE_SHA={\n "wire_currency":"4700153cd91f72deb44f0e509dac14f221797974c2745a5747ca04409aa1a6f8",\n "receipt_digest":"bda15d49663071891b7100eb2e444b88257a55adc06bbc781a5a726ebb1b3624",\n "dispatch_record":"6c59993a2dc43213d1450aa60048a28fa0b26fc912b40d21f41c174d2aaef422",\n}\n# Retained table max 5000 by observer. One date-bounded pass, JSON only for\n# matching reason text. Only exact outcome.reason matches enter the census.\nPATH="substr(detail,instr(detail,\'{\'))"\nSQL=f"""WITH scoped AS (\n SELECT started_at,finished_at,\n   CASE WHEN instr(detail,\'{{\')>0 AND length(CAST(detail AS BLOB))<=1048576 AND json_valid({PATH}) THEN {PATH} END AS data\n FROM universe_cycle_metrics WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?)\n AND instr(detail,?)>0 ORDER BY id LIMIT 3001\n)\nSELECT started_at,finished_at,json_extract(data,\'$.paper_family_scan.source_sha\'),json_extract(data,\'$.paper_family_scan.source_tree\'),\n json_type(data,\'$.paper_family_scan.outcomes\'),json_array_length(data,\'$.paper_family_scan.outcomes\'),\n (SELECT json_group_array(json_array(\n  json_extract(j.value,\'$.request[1]\'),\n  json_extract(j.value,\'$.identity[3]\'),\n  json_extract(j.value,\'$.identity[0]\')=json_extract(j.value,\'$.request[0]\') AND\n  json_extract(j.value,\'$.identity[1]\')=json_extract(j.value,\'$.request[1]\') AND\n  json_extract(j.value,\'$.identity[2]\')=\'BYMA\' AND\n  json_extract(j.value,\'$.identity[4]\')=json_extract(j.value,\'$.request[2]\') AND\n  json_array_length(j.value,\'$.identity\')=5,\n  json_extract(j.value,\'$.stage\'),json_extract(j.value,\'$.first_veto\'),json_extract(j.value,\'$.scanner_turn\'),\n  json_type(j.value,\'$.read_started\'),json_extract(j.value,\'$.at\'),\n  json_type(j.value,\'$.source_evidence\'),json_extract(j.value,\'$.source_evidence.venue_field\'),\n  json_extract(j.value,\'$.source_evidence.venue_reason\'),json_extract(j.value,\'$.source_evidence.asset_at\'),\n  json_type(j.value,\'$.source_evidence.asset_sha256\')=\'text\' AND\n  length(json_extract(j.value,\'$.source_evidence.asset_sha256\'))=64 AND\n  json_extract(j.value,\'$.source_evidence.asset_sha256\') NOT GLOB \'*[^0-9a-f]*\',\n  (SELECT count(*) FROM json_each(j.value,\'$.source_evidence\'))\n )) FROM json_each(data,\'$.paper_family_scan.outcomes\') j\n WHERE json_extract(j.value,\'$.reason\')=?)\nFROM scoped"""\n\ndef instant(x):\n    p=datetime.fromisoformat(x)\n    if p.tzinfo is None or p.utcoffset() is None:raise ValueError("NAIVE_CLOCK")\n    return p\n\ndef provenance():\n    from rc6_iol_market_data import _wire_currency\n    from rc6_iol_market_gateway import _venue_rejection_digest\n    from rc6_dynamic_universe.iol_dispatch import Dispatch\n    actual={name:hashlib.sha256(textwrap.dedent(inspect.getsource(fn)).encode()).hexdigest()\n            for name,fn in (("wire_currency",_wire_currency),("receipt_digest",_venue_rejection_digest),("dispatch_record",Dispatch.record))}\n    assert actual==SOURCE_SHA\n    return actual\n\ndef review(db,expected=EXPECTED,lineage=LINEAGE,seconds=12):\n    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction\n    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)\n    verified_source=provenance()\n    start=datetime(2026,12,16,tzinfo=TZ);end=datetime(2026,12,19,tzinfo=TZ)\n    deadline=clock.monotonic()+seconds\n    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),2000)\n    counts={day:collections.defaultdict(collections.Counter) for day in DAYS}\n    coverage={day:collections.Counter() for day in DAYS}\n    seen=chars=bad=0\n    for started,finished,source,tree,otype,nout,rows in db.execute(SQL,(start.isoformat(),end.isoformat(),TARGET,TARGET)):\n        seen+=1;chars+=len(rows or "")\n        assert seen<=3000 and chars<=2*1024*1024 and clock.monotonic()<deadline\n        stamp=instant(started);day=stamp.astimezone(TZ).date().isoformat();assert day in counts\n        if otype!="array" or not isinstance(nout,int) or not 0<=nout<=128:\n            bad+=1;continue\n        items=json.loads(rows or "[]");assert isinstance(items,list) and len(items)<=nout\n        for f,currency,identity_ok,stage,first,turn,read,recorded,etype,field,reason,asset_at,asset_hash_ok,nfields in items:\n            f=f if f in FAMILIES else "UNCLASSIFIED"\n            currency=currency if currency in FIELDS else "UNCLASSIFIED"\n            c=counts[day][f];c["total"]+=1\n            if ((source,tree)!=lineage[day] or identity_ok!=1 or\n                (stage,first,turn,read)!=("QUOTE_READ",TARGET,"REJECTED","true") or currency not in FIELDS):\n                label="OUTCOME_SCOPE_UNVERIFIED"\n            elif etype in (None,"null"):\n                label="SOURCE_EVIDENCE_ABSENT"\n            elif (etype!="object" or nfields!=4 or field!=FIELDS[currency] or reason not in REASONS or asset_hash_ok!=1):\n                label="SOURCE_EVIDENCE_INCOMPLETE_OR_INVALID"\n            else:\n                try:\n                    # Asset read and final receipt must be inside this actual cycle.\n                    if not stamp<=instant(asset_at)<=instant(recorded)<=instant(finished):\n                        raise ValueError("CLOCK_OUTSIDE_CYCLE")\n                except (ValueError,TypeError,OverflowError):\n                    label="SOURCE_EVIDENCE_CLOCK_UNVERIFIED"\n                else:label=reason\n            c[label]+=1;coverage[day][label]+=1\n            # Currency/source-field split, never ticker or raw provider hash.\n            c[currency+"|"+label]+=1\n    rows=[]\n    for day in DAYS:\n        actual={f:c["total"] for f,c in counts[day].items() if c["total"]}\n        rows.append({"session_date_art":day,"historical_source_sha":lineage[day][0],"historical_source_tree":lineage[day][1],\n            "census_matches":actual==expected[day],"rejections":sum(actual.values()),"families":{f:dict(c) for f,c in counts[day].items()},\n            "subcause_coverage":dict(coverage[day]),"subcause_verified":sum(coverage[day][r] for r in REASONS)})\n    # Retention/missing telemetry must never silently look like zero rejects.\n    matches=bad==0 and all(r["census_matches"] for r in rows)\n    return {"status":"OBSERVED" if matches else "NO_VERIFICADO",\n            "scope":"PERSISTED_SCANNER_REJECTION_RECEIPTS_ONLY_NOT_CURRENT_PROVIDER_OR_EOD",\n            "baseline_fine_rca_zip_sha256":BASELINE,"baseline_rejections":sum(sum(v.values()) for v in expected.values()),\n            "scanner_census_matches":matches,"matching_candidate_cycles":seen,"invalid_candidate_cycles":bad,"days":rows,\n            "historical_subcause_total":sum(r["subcause_verified"] for r in rows),"query_only":True,"provider_requests":0,\n            "real_orders_sent":0,"installed_source_sha256":verified_source,\n            "proof_limit":"EXACT_PERSISTED_GATEWAY_FIELDS; IPC_PROOF_DIGEST_NOT_RETAINED_FOR_DOLLAR_VENUE; NO_RAW_ASSET",\n            "cer_subtype":"NO_VERIFICADO_FROM_SCANNER_FAMILY_IDENTITY_AND_VENUE_RECEIPT"}\n\ndef main():\n    from cg_paper_workspace import database_path\n    source,tree,installed,phase=sys.argv[1:5]\n    assert __debug__ and phase=="postdeploy"\n    assert (source,tree,os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),"IOL_REST")\n    assert instant(installed)<=datetime.now(timezone.utc)\n    def deny(event,args):\n        if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):\n            raise RuntimeError("AUDIT_NETWORK_OR_PROCESS_DENIED")\n    sys.addaudithook(deny)\n    os.nice(8)\n    def deadline(*args):raise TimeoutError("READ_ONLY_DEADLINE")\n    signal.signal(signal.SIGALRM,deadline);signal.alarm(16)\n    try:\n        with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:\n            db.execute("PRAGMA query_only=ON");db.execute("BEGIN")\n            result=review(db)\n        result.update(source_sha=source,source_tree=tree,phase=phase)\n        print(json.dumps(result,sort_keys=True,allow_nan=False))\n    finally:signal.alarm(0)\nif __name__=="__main__":main()\n'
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
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED")
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=22)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    assert len(result.stdout)<=128*1024
    output=json.loads(result.stdout)
    assert output["status"] in ("OBSERVED","NO_VERIFICADO") and output["provider_requests"]==0
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(deployment_sha=PRODUCT,image_id=IMAGE,host_mutations=0,provider_requests=0,read_only=True)
    return output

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
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=128*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=(result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and result.get("provider_requests")==0 and result.get("host_mutations")==0 and result.get("scanner_census_matches") is True and [d.get("rejections") for d in result.get("days", [])]==[238,292,240])
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"historic_venue_census",matches,"verified_subcauses",result.get("historical_subcause_total"),"real_orders_sent",result.get("real_orders_sent"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())
