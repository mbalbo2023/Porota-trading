"""Read only the installed PAPER scenario and closed-market evidence for issue 1093."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = r'''from datetime import datetime, timezone
from decimal import Decimal
import hashlib, json, os, re, sys, sqlite3
from cg_paper_workspace import database_path
from rc6_iol_daily_eod import read_receipt, receipt_path, _read, digest
from rc6_iol_daily_bar import valid_normalization_diagnostic
assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).hour<9
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()=="2026-12-14"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    import time
    from pathlib import Path
    from collections import Counter,defaultdict
    import rc6_paper_admission_gate as admission
    import rc6_sector_coverage as sectors
    import ak_byma_calendar as calendar
    from co_market_sessions_hf6 import byma_paper_spot_phase, TZ
    from rc6_ppi_future_contract_policy import paper_session_state
    from rc6_dynamic_universe.common import digest as evidence_digest
    from rc6_validation_runtime import bind_deploy,read_object,SCHEDULER_REF,_scheduler_evidence
    from rc6_fund_nav_history import observed_history
    deadline=time.monotonic()+32
    db.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
    db.execute("PRAGMA temp_store=MEMORY")
    db.row_factory=sqlite3.Row
    db.execute("BEGIN")
    def safe(value):
        if value is None:return None
        if isinstance(value,str) and re.fullmatch(r"[A-Z0-9_\-+./$%&() ÁÉÍÓÚÑ]{1,100}",value):return value
        return "HASH-"+hashlib.sha256(str(value).encode()).hexdigest()[:24]
    def stamp(x):
        return datetime.fromisoformat(x).isoformat() if x else None
    def state():
        return tuple(db.execute("select mode,real_orders_sent from observer_state where id=1").fetchone())
    assert state()==("PRODUCTION_PAPER",0)
    local=now.astimezone(TZ)
    check=admission.paper_admission_check(now=now)
    report=dict(weekday=calendar.es_dia_habil_operativo(local.date()),spot=byma_paper_spot_phase(now),
             futures=paper_session_state(now),admission=[check.allowed,safe(check.reason),safe(check.source)])
    assert not check.allowed and report["spot"]!="OPEN"
    marker=bind_deploy(path.parent.parent,build=sys.argv[1],tree=sys.argv[2],now=now)
    assert marker["real_orders_sent"]==0
    def lineage():
        from cg_paper_workspace import artifact_root,checked_path
        from rc6_scalping_retrospective import DB_NAME, _guard, _encode,MAX_CELL
        from contextlib import closing
        dataset=_guard(db)
        source=path.stat()
        ledger=checked_path(artifact_root(path)/"reports"/DB_NAME)
        assert ledger.is_file() and not os.path.samestat(ledger.stat(),source)
        with closing(sqlite3.connect(ledger.as_uri()+"?mode=ro",uri=True,timeout=.25)) as learning:
            learning.execute("PRAGMA query_only=ON")
            assert learning.execute("PRAGMA query_only").fetchone()==(1,)
            learning.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
            learning.execute("BEGIN")
            from rc6_scalping_retrospective import PROCESSING_SHA256
            # The processing checkpoint persists across compatible publication releases.
            # Use the verified SHA256 of this exact publication, plus independent capture identity.
            run=learning.execute("""SELECT r.id,p.published_sha256,r.candidate_scanned,r.cycle_scanned,r.cutoff,
                    r.release_sha, r.processing_sha256, r.manifest, json_extract(p.published_summary,'$.release_sha'),
                    json_extract(p.published_summary,'$.publication_module_sha256'),p.published_at
                FROM scalping_audit_runs r JOIN scalping_audit_publications p ON r.id=p.run_id
                WHERE r.dataset=? AND r.source_dev=? AND r.source_inode=? AND r.id=?
                AND r.stage='DONE' AND p.published_sha256=? AND p.working_state='RETAINED'""",
                (dataset,source.st_dev,source.st_ino,8,'9f0318f44f0346089cb1645d41d8216544cdf8f28c946a97926db3e8af844660')).fetchone()
            assert run is not None
            assert run[5:8]==('a48ee2a2bf0577dd3e5d2cabd61739660917df74', '707b023f865c62b53d9b630a78f5beefe381000ad3aab068632e17c1cbc0f4ee', '232c941f9c6e68570e22bf8ed78c7a3384a118396f475dd0c12117b13076bd71')
            assert run[8]==sys.argv[1] and run[9]==PROCESSING_SHA256=='5faa1d113350329400431b9e5be6e75a0f9e2ec48da21103a9c54f128978d9c6'
            assert run[10]=='2026-12-14T04:20:14.908244+00:00'
            assert run[4]=='2026-12-11T23:47:01.525906+00:00'
            former=learning.execute("""SELECT count(*) FROM scalping_audit_runs WHERE id=? AND release_sha=?""",(run[0],sys.argv[1])).fetchone()[0]
            assert former==0
            links=learning.execute("""SELECT count(*),count(distinct h.k),count(distinct h.source_sha256)
                FROM scalping_audit_cycle_links h JOIN scalping_audit_publications p ON p.run_id=h.run_id
                WHERE h.dataset=? AND h.source_dev=? AND h.source_inode=? AND p.published_sha256 IS NOT NULL""",
                (dataset,source.st_dev,source.st_ino)).fetchone()
            matched,missing=0,0
            witnesses=Counter()
            for k,h,key,received,completed in learning.execute("""SELECT j.k,c.source_sha256,c.source_id,c.attempted_at,
                json_extract(c.record,'$.completed_at') FROM scalping_audit_claims j
                JOIN scalping_audit_evaluations e ON e.run_id=j.run_id AND e.k=j.k
                JOIN scalping_audit_cycles c ON c.run_id=j.run_id AND c.source_id=j.cycle_id
                WHERE j.run_id=? AND e.claim_count=1 AND e.candidate_count=1 AND e.invalid_claim_count=0
                AND json_type(c.record,'$.incomplete')='false' AND json_type(c.record,'$.pre_evaluation_exclusions')='array'
                LIMIT 5001""",(run[0],)):
                assert matched+missing<5000
                link=learning.execute("""SELECT 1 FROM scalping_audit_cycle_links WHERE dataset=? AND source_dev=?
                    AND source_inode=? AND k=? AND source_sha256=? AND source_rowid=? AND attempted_at=? AND completed_at=?""",
                    (dataset,source.st_dev,source.st_ino,k,h,key,received,completed)).fetchone()
                if not link:
                    missing+=1
                    continue
                matched+=1
                witnesses[key,h]+=1
            native=0
            for key,h in witnesses:
                row=db.execute("""SELECT rowid,attempted_at,completed_at,evaluated_count,
                    CASE WHEN length(CAST(detail AS BLOB))<=? THEN detail END
                    FROM intraday_scalping_iol_cycles WHERE rowid=?""",(MAX_CELL,key)).fetchone()
                if row and hashlib.sha256(_encode(list(row)).encode()).hexdigest()==h:
                    native+=witnesses[key,h]
            assert native==matched and matched>0 and not missing
            return dict(dataset_hash=hashlib.sha256(dataset.encode()).hexdigest(),published_sha256=run[1],
                capture_sha=run[5],publication_sha=run[8],published_at=stamp(run[10]),run_id=run[0],old_query_count=former,scanned=run[2],cycles=run[3],cutoff=stamp(run[4]),witnesses=links,matched=matched,missing=missing,native=native)
    def m1_cut():
        from rc6_validation_projection import read as review
        from rc6_validation_dynamic import _observer_evidence
        from rc6_validation_runtime import technical_observations
        a=_observer_evidence(path)
        clock=datetime.now(timezone.utc)
        assert a["mode"]=="PRODUCTION_PAPER" and a["real_orders_sent"]==0
        started=datetime.fromisoformat(marker["recorded_at"])
        beat=datetime.fromisoformat(a["heartbeat_at"])
        stale_cut=datetime.fromisoformat("2026-12-14T04:25:22.028490+00:00")
        assert started<stale_cut<beat<=clock
        def measured(at):
            result=technical_observations(path.parent.parent,a,marker,at)
            return {k:safe(v["status"]) for k,v in result["M1"].items()}
        old=measured(stale_cut)
        fresh=measured(clock)
        assert old["real_orders_sent=0"]==old["PRODUCTION_PAPER"]=="NO_VERIFICADO"
        assert len(fresh)==4 and set(fresh.values())=={"VERIFICADO"}
        view=review()
        cut=view["current_review"]
        assert cut["source_sha"]==sys.argv[1] and cut["entry_authority"] is False
        assert cut["deployment_sha"]==marker["deployment_sha"] and cut["campaign_modified"] is False
        evidence={key:[[k,safe(v["status"]),stamp(v.get("observed_at")),safe(v.get("review_source"))]
                     for k,v in check.get("criteria_evidence",{}).items()]
                for key,check in cut["milestones"].items() if re.fullmatch(r"M(?:10|11|[0-9])",key)}
        after=_observer_evidence(path)
        assert after["mode"]=="PRODUCTION_PAPER" and after["real_orders_sent"]==0
        assert len(evidence["M1"])==4 and all(v[1]=="VERIFICADO" for v in evidence["M1"])
        return dict(heartbeat=stamp(a["heartbeat_at"]),measurement=clock.isoformat(),fresh=fresh,
                    older_cut_control=old,after=stamp(after["heartbeat_at"]),criteria=evidence,
                    evaluated_at=stamp(cut["evaluated_at"]),scheduler=stamp(read_object(path.parent.parent/SCHEDULER_REF).get("recorded_at")))
    def auxiliaries():
        from rc6_counterfactual_close import _classify
        from rc6_shadow_profiles import input_clock_error
        receipts=[]
        for row in db.execute("""SELECT d.captured_at,d.payload_sha256,d.decision_key,
            CASE WHEN length(d.payload_json)<262144 THEN d.payload_json END AS payload
            FROM decision_evidence_snapshots d WHERE d.captured_at>=? AND d.captured_at<?
            AND json_extract(d.payload_json,'$.capture_phase')='ATOMIC_PAPER_ADMISSION'
            ORDER BY d.captured_at LIMIT 40""",("2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00")):
            obj=json.loads(row["payload"])
            tag,reason=_classify(obj,row)
            assert tag=="AUXILIARY" and reason=="ATOMIC_ADMISSION_RECEIPT"
            issue=input_clock_error(obj,obj.get("quote_used") or {},row["captured_at"],now)
            receipts.append([stamp(row["captured_at"]),safe(tag),safe(reason),safe(issue)])
        return receipts
    def fills():
        from decimal import ROUND_HALF_EVEN
        result=Counter()
        differences=[]
        for i,(side,price,moved,when,book,ccy) in enumerate(db.execute("""SELECT f.side,f.price,f.slippage,
            f.filled_at,b.book_json,p.currency FROM paper_fills f JOIN paper_book_consumption b ON b.fill_id=f.id
            JOIN paper_positions p ON p.paper_id=f.paper_id WHERE f.source='PRODUCTION_PAPER'
            AND p.source=f.source AND length(b.book_json)<4096 ORDER BY f.id LIMIT 501""")):
            assert i<500
            buy=side=="BUY_SIMULATED"
            ref=Decimal(json.loads(book)["ask" if buy else "bid"])
            theoretical=ref*(Decimal("1.0002") if buy else Decimal("0.9998"))
            paid=Decimal(price)
            assert abs(paid-ref)==Decimal(moved)
            if theoretical==paid:result["raw"]+=1
            elif theoretical.quantize(Decimal("0.0001"),rounding=ROUND_HALF_EVEN)==paid:
                result["rounded_4"]+=1
            else:
                result["other"]+=1
                if len(differences)<30:differences.append([safe(ccy),stamp(when),str(paid-theoretical)])
        return dict(counts=result,unclassified=differences)
    for name,fn in [("m1",m1_cut),("lineage",lineage),("auxiliary",auxiliaries),("slippage",fills)]:
        try:report[name]=fn()
        except Exception as e:
            import traceback
            report[name]=dict(state="NO_VERIFICADO",kind=type(e).__name__,line=traceback.extract_tb(e.__traceback__)[-1].lineno)
    assert state()==("PRODUCTION_PAPER",0)
    report["completed"]=datetime.now(timezone.utc).isoformat()
    db.rollback()
    print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report),
                     separators=(",",":"),allow_nan=False))
'''

PROBE = r'''import json,sys,traceback
try:
    exec(compile(sys.argv[5],"<read-only-probe>","exec"))
except Exception as e:
    lines=[x.lineno for x in traceback.extract_tb(e.__traceback__) if x.filename=="<read-only-probe>"]
    print(json.dumps(dict(probe_error=type(e).__name__,line=lines[-1] if lines else 0)))
'''


def on_host():
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if (source/"ops/policy/rc6-iol-daily-reconciliation-v1.json").exists():
        raise ValueError("OLD_POLICY_PRESENT")
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        if (current["operating_mode"],current["execution_mode"],current["shadow_isolated"],
                current["real_orders_sent"])!=("PRODUCTION_PAPER","SIMULATION",True,0):
            raise ValueError("PAPER_GUARD_MISMATCH")
        for role in ("observer","dashboard","shadow"):
            if manager.check_role(current, role)["State"].get("Running") is not True:
                raise ValueError("ROLE_NOT_RUNNING")
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,OBSERVER,timeout=50)
            if result.returncode:
                import re as pattern
                positions=pattern.findall(r'File "<string>", line ([0-9]{1,4})',str(result.stderr))
                if positions:
                    return dict(state="BLOQUEADO",read_only=True,line=int(positions[-1]))
                raise ValueError("OBSERVER_READ_UNVERIFIED")
            page=json.loads(result.stdout)
            if page.get("probe_error"):
                return dict(page,state="BLOQUEADO",read_only=True)
            assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
            payload["chunks"].append(page)
        latest,_=read_release_state(user)
        if current != latest or database_snapshot(ROOT / DB_RELATIVE) != current["database"]:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",operating_mode=current["operating_mode"],execution_mode=current["execution_mode"],shadow_isolated=current["shadow_isolated"],roles_running=True)


def main():
    sys.path.insert(0,str(Path("installed-code").resolve()))
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3]=="inspect"
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["deployment_sha"] == "bfeaf6bec2c87694656ce8203cfd67aead0e228f" and coordinates["source_tree"] == "fd386d15c451ec2a49f9fd7b2d93101b0855d949"
    assert coordinates["source_sha"] == "a1f8a7c0816e733cd2723a5c199f654cb207608c" and coordinates["real_orders_sent"] == 0
    assert coordinates["image_id"] == "sha256:741ff39a04005201db0536c023d221872264c341e365e2e6954d1ef5637d67b7" and coordinates["attempt"]=="49210393429-1"
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>8388608:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    if receipt.get("state")!="OBSERVED":
        print("Read-only audit incomplete",sys.argv[3],receipt.get("state"),receipt.get("line"), receipt.get("probe_error"),receipt.get("reason"))
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    report=receipt["chunks"][0]["report"]
    missing=[k for k,v in report.items() if isinstance(v,dict) and v.get("state")=="NO_VERIFICADO"]
    if missing:print("Pending checks:",",".join(missing))
    return int(bool(missing))


if __name__=="__main__":
    raise SystemExit(main())
