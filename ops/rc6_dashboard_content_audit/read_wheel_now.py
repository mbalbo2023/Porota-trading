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
    from rc6_shadow_profiles import input_clock_error, profile_scope_error
    import rc6_performance.lineage as lineage
    start,end="2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00"
    report={}
    def delta(a,b):
        if a and b:return round((datetime.fromisoformat(a)-datetime.fromisoformat(b)).total_seconds()*1000,3)
    native=_read(Path("/app/data/market/iol_family_reference_latest.json"))
    assert native["real_money_authorized"] is False
    attempted={}
    for sym,r in native["fci_nav_reads"].items():
        item={k:safe(r.get(k)) for k in ("state","stage","reason","requested_valuation_date","currency","requested_currency")}
        item["at"]=stamp(r.get("attempted_at"))
        diag=r.get("normalization_diagnostic")
        if valid_normalization_diagnostic(diag):
            item["normalization"]=diag
        attempted[safe(sym)]=item
    report["nav_latest_attempts"]=attempted
    report["lineage_status"]=safe(lineage.frozen_source().get("source_status"))
    exit_checks=[]
    for sym,at,reason,raw in db.execute("""select symbol,decided_at,reason,json_extract(features_json,'$.exit_admission') from paper_decisions
        where source='PRODUCTION_PAPER' and julianday(decided_at)>=julianday(?) and julianday(decided_at)<julianday(?)
        and (reason like '%EXIT_%' or reason like '%SUPERVISION%') order by id limit 101""",(start,end)):
        evidence=json.loads(raw or '{}')
        reader=evidence.get("reader_detail") or ""
        fields={k:v for k,v in re.findall(r"\b(round_seconds|critical_cadence_seconds|open_positions|verified_books|budget_round)=([A-Z0-9_.]+)",reader)}
        exit_checks.append([safe(sym),stamp(at),safe(reason),stamp(evidence.get("evaluated_at")),
          safe(evidence.get("reader_state")),delta(evidence.get("evaluated_at"),evidence.get("reader_heartbeat_at")),fields])
    report["exit"]=exit_checks
    tracks=[]
    for opened,closed,symbol,fam,market,ccy,term,entry in db.execute("""select opened_at,closed_at,symbol,asset_class,market,currency,settlement,entry_price
        from paper_positions where status='CLOSED' and julianday(opened_at)>=julianday(?) and julianday(opened_at)<julianday(?) limit 10""",(start,end)):
        marks=[]
        rejects=Counter()
        for bid,qty,observed,book,source in db.execute("""select bid,bid_size,observed_at,book_at,metadata_source
          from market_snapshots where source='PRODUCTION_PAPER' and symbol=? and asset_class=? and market=? and currency=? and settlement=?
          and julianday(observed_at)>=julianday(?) and julianday(observed_at)<=julianday(?) order by id limit 3001""",
          (symbol,fam,market,ccy,term,opened,closed)):
            if source!="IOL_REST" or not bid or not book or not qty or Decimal(str(qty))<=0 or Decimal(str(bid))<=0:
                rejects["unpriced"]+=1
            elif delta(observed,book)<0 or delta(book,opened)<0 or delta(closed,observed)<0:
                rejects["clock"]+=1
            else:
                change=Decimal(str(bid))/Decimal(str(entry))-1
                marks.append((change,stamp(book),stamp(observed),str(Decimal(str(qty)))))
        clocks=sorted(set([opened,closed]+[v[2] for v in marks]),key=datetime.fromisoformat)
        def point(m):return [str(m[0]),*m[1:]]
        tracks.append(dict(symbol=safe(symbol),open=stamp(opened),closed=stamp(closed),count=len(marks),
            rejected=rejects,max_gap_ms=max(delta(a,b) for a,b in zip(clocks[1:],clocks)),
            lowest=point(min(marks)) if marks else None,highest=point(max(marks)) if marks else None))
    report["sampled_bids_only"]=tracks
    results=Counter()
    hashes=Counter()
    for i,(at,raw,sha) in enumerate(db.execute("""select captured_at,case when length(payload_json)<262144 then payload_json end,payload_sha256
            from decision_evidence_snapshots where captured_at>=? and captured_at<? order by captured_at,decision_key limit 6001""",(start,end))):
        assert i<6000
        if not raw or hashlib.sha256(raw.encode()).hexdigest()!=sha:
            hashes["UNVERIFIED"]+=1
            continue
        obj=json.loads(raw)
        quote=obj.get("quote_used") or {}
        rt=obj.get("runtime") or {}
        release=rt.get("git_sha")
        hashes[release if re.fullmatch("[0-9a-f]{40}",str(release)) else "NO_SHA"]+=1
        strategy,clock=safe(rt.get("strategy_id")),safe(rt.get("clock_mode"))
        issue=input_clock_error(obj,quote,at,now)
        if issue:
            scope=profile_scope_error(obj)
            signal_later=(delta(obj.get("signal_at"),at) or 0)>0
            market_later=any((delta(quote.get(k),at) or 0)>0 for k in ("trade_at","book_at"))
            after_decision=any((delta(quote.get(k),obj.get("decision_at")) or 0)>0 for k in ("observed_at","trade_at","book_at"))
            results[issue,scope,safe(quote.get("asset_class")),strategy,clock,signal_later,market_later,after_decision]+=1
    report["sources"]=hashes
    report["timing"]=[list(k)+[v] for k,v in results.items()]
    assert state()==("PRODUCTION_PAPER",0)
    print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,report=report),allow_nan=False))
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
    assert coordinates["deployment_sha"] == "34c75ccf6c31b198720ec7c2f322747742ca6f27" and coordinates["source_tree"] == "a427b96ffbb91a970fe7a264b0aeb8d69993f128"
    assert coordinates["source_sha"] == "4493a25eff8773909cc120e8f25e9a46e2357857" and coordinates["real_orders_sent"] == 0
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
