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
assert now.date().isoformat()=="2026-12-13"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    from collections import Counter
    import time
    start,end="2026-12-11T03:00:00.000000+00:00","2026-12-12T03:00:00.000000+00:00"
    deadline=time.monotonic()+10
    db.set_progress_handler(lambda: int(time.monotonic()>deadline), 5000)
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("BEGIN")
    def small(statement,params=()):
        try:
            rows=db.execute(statement,params).fetchmany(250)
            assert len(rows)<250
            return rows
        except sqlite3.Error as exc:
            return {"error":getattr(exc,"sqlite_errorname","SQLITE_ERROR")}
    out={}
    out["worker"]=small("""SELECT state,heartbeat_at,(select count(*) from candle_dirty),
                (select count(*) from market_snapshots where id>cursor) FROM candle_worker_state WHERE id=1""")
    out["snapshots"]=small("""SELECT asset_class,metadata_source,last_kind,count(*),count(distinct symbol),
          sum(iol_trade_evidence is not null),sum(case when opening_block_reason not in ('', 'NONE') then 1 else 0 end)
        FROM market_snapshots WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?)
        GROUP BY 1,2,3""",(start,end))
    out["raw"]=small("""SELECT json_extract(body_json,'$.identity[1]'),count(*),count(distinct json_extract(body_json,'$.identity[0]'))
        FROM historical_raw_archive WHERE origin='IOL_REST_TRADE_SAMPLE' AND quality='SAMPLED'
        AND recorded_at>=? AND recorded_at<? GROUP BY 1""",(start,end))
    out["versions"]=small("""WITH last_bar AS (
        SELECT series_id,bar_start,max(id) id,count(*) revisions FROM candle_versions
        WHERE bar_start>=? AND bar_start<? GROUP BY series_id,bar_start)
        SELECT json_extract(s.identity_json,'$.asset_class'),json_extract(s.identity_json,'$.resolution'),
        json_extract(s.identity_json,'$.source'),json_extract(v.body_json,'$.quality'),
        count(*),count(distinct json_extract(s.identity_json,'$.symbol')),count(distinct v.series_id),
        sum(json_extract(v.body_json,'$.samples')),sum(last_bar.revisions-1),min(v.bar_start),max(v.bar_end),
        sum(v.known_at<v.bar_end),round(avg((julianday(v.known_at)-julianday(v.bar_end))*86400),2)
        FROM last_bar JOIN candle_versions v ON v.id=last_bar.id JOIN candle_series s ON s.series_id=v.series_id
        GROUP BY 1,2,3,4""",(start,end))
    out["rejections"]=small("""SELECT CASE WHEN reason IN ('NO_TRADE_SAMPLE','UNEXPECTED_SNAPSHOT_ORIGIN',
        'SOURCE_OR_RECEIPT_IN_FUTURE','INCOMPLETE_IDENTITY') THEN reason ELSE 'OTHER' END,count(*)
        FROM candle_rejections WHERE processed_at>=? AND processed_at<? GROUP BY 1""",(start,end))
    out["candle_guards"]=small("""SELECT count(*) FROM paper_events WHERE event_type='IOL_CANDLE_TRADE_SAMPLE_HOLD'
       AND julianday(event_at)>=julianday(?) AND julianday(event_at)<julianday(?)""",(start,end))
    print(json.dumps(dict(page=0,query_only=True,real_orders_sent=0,observed_at_utc=now.isoformat(),friday=out),
                     allow_nan=False))
'''
def on_host(check_continuity):
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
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
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=23)
            if result.returncode:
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
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3] == "inspect"
    check_continuity = False
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["deployment_sha"] == "71db39eeac53dde53b0d2d28c78d28ce4d1d2047" and coordinates["source_tree"] == "ef3f735d118b74238ffea98eb3024f41ea7d7061"
    assert coordinates["source_sha"] == "616d198694ff1c6de5302e6b2cda4df98306f3d0" and coordinates["real_orders_sent"] == 0
    source += "\ntry:\n print(json.dumps(on_host(" + repr(check_continuity) + "), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>196608:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

