"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys
from time import monotonic, sleep

ROOT = Path("/opt/porota-trading")
PRODUCT = "414019275d7028f058efcc4fde6630f09f70a5bb"
SOURCE = "e76eccf3358f1bb9571b67d8c5a26e1f4be4f1c5"
TREE = "b79c3d2762c137e2c17b20c61d9decaa494b84fb"

OBSERVER = 'from datetime import datetime, timezone\nimport json\nimport os\nimport re\nimport sys\n\nfrom rc6_trader_dashboard.projection import Projection, Store, json_object\n\n\ndef code(value):\n    return value if isinstance(value,str) and re.fullmatch(r\'[A-Z0-9][A-Z0-9_./:-]{0,100}\',value) else None\n\n\ndef clock(value):\n    try:\n        stamp = datetime.fromisoformat(value.replace(\'Z\',\'+00:00\'))\n        return stamp.isoformat() if stamp.tzinfo else None\n    except (AttributeError,TypeError,ValueError):\n        return None\n\n\nat=datetime.now(timezone.utc)\nassert (os.environ.get(\'POROTA_BUILD_SHA\'),os.environ.get(\'POROTA_CANDIDATE_TREE_SHA\'))==tuple(sys.argv[1:3])\nwith Store(\'/app/data/paper_v17/observer_v17.db\',now=at) as store:\n    p=Projection(store)\n    s=p.runtime\n    assert s.get(\'mode\')==\'PRODUCTION_PAPER\' and type(s.get(\'real_orders_sent\')) is int\n    db=store.connection\n    assert db is not None and db.execute(\'PRAGMA query_only\').fetchone()[0]==1\n    positions=[]\n    for r in db.execute("SELECT symbol,asset_class,opened_at,features_json FROM paper_positions WHERE status=\'OPEN\' ORDER BY opened_at LIMIT 33"):\n        meta=json_object(r[\'features_json\'])\n        limit=meta.get(\'max_hold_minutes\')\n        if type(limit) is not int:\n            raw=os.getenv(\'PAPER_MAX_HOLD_MINUTES\',\'360\')\n            limit=int(raw) if re.fullmatch(r\'[0-9]{1,5}\',raw) else None\n        positions.append(dict(symbol=code(r[\'symbol\']),family=code(r[\'asset_class\']),opened_at=clock(r[\'opened_at\']),max_hold_minutes=limit))\n    intents=[]\n    for row in db.execute("""SELECT p.symbol,i.state,i.cause,i.due_at,i.supervised_at,i.attempts,a.evidence_json\n      FROM paper_positions p LEFT JOIN paper_exit_intents i USING(paper_id)\n      LEFT JOIN paper_exit_assessments a ON a.paper_id=p.paper_id AND a.phase=\'LATEST\'\n      WHERE p.status=\'OPEN\' ORDER BY p.opened_at LIMIT 33"""):\n        assessment=json_object(row[\'evidence_json\'])\n        intents.append(dict(symbol=code(row[\'symbol\']),state=code(row[\'state\']),cause=code(row[\'cause\']),\n                            due_at=clock(row[\'due_at\']),supervised_at=clock(row[\'supervised_at\']),attempts=row[\'attempts\'],\n                            price_state=code(assessment.get(\'price_state\')),eod_due=assessment.get(\'eod_due\') is True))\n    counts={table:db.execute(f"SELECT COUNT(*) FROM {table} WHERE status=?",(state,)).fetchone()[0] for table,state in\n            ((\'paper_positions\',\'OPEN\'),(\'paper_cauciones\',\'OPEN\'),(\'paper_future_positions\',\'ACTIVE\'))}\n    fund=[dict(r) for r in db.execute("SELECT state,COUNT(*) n FROM paper_family_lifecycle WHERE family=\'FCI\' AND state<>\'REDEEMED\' GROUP BY 1")]\n    exits=store.one(\'paper_exit_reader_state\')\n    supervisor=store.one(\'paper_supervisor_state\')\n    result={\'at\':at.isoformat(),\'process\':code(s.get(\'process_state\')),\'phase\':code(s.get(\'session_state\')),\n            \'real_orders_sent\':s[\'real_orders_sent\'],\'heartbeat\':clock(s.get(\'heartbeat_at\')),\n            \'open\':counts,\'open_spot\':positions,\'exit_intents\':intents,\'fci\':fund,\n            \'exit\':{\'at\':clock(exits.get(\'heartbeat_at\')),\'state\':code(exits.get(\'state\'))},\n            \'supervisor\':{\'at\':clock(supervisor.get(\'heartbeat_at\')),\'state\':code(supervisor.get(\'state\'))}}\nprint(json.dumps(result,sort_keys=True))\n'


def on_host():
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import Identity, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,timeout=20)
        if result.returncode:
            kinds = {"AssertionError", "AttributeError", "ImportError", "KeyError", "ModuleNotFoundError", "TypeError", "OperationalError", "ValueError"}
            error = result.stderr.strip().splitlines()
            kind = error[-1].split(":", 1)[0] if error else ""
            raise ValueError("OBSERVER_READ_" + (kind.upper() if kind in kinds else "UNVERIFIED"))
        if len(result.stdout)>32768:
            raise ValueError("OBSERVER_RECEIPT_OVERSIZE")
        payload=json.loads(result.stdout)
        latest,_=read_release_state(user)
        if current!=latest:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,orders_guard="BLOCKED")


def main():
    from scripts.porota_actions_host import connection, ssh_run
    source=Path(__file__).read_text().split("def main():",1)[0]
    source+='\ntry:\n print(json.dumps(on_host(), allow_nan=False))\nexcept Exception as e:\n reason=str(e)\n print(json.dumps({"state":"NO_VERIFICADO","reason":reason if re.fullmatch("[A-Z_]{3,100}",reason) else type(e).__name__}))\n'
    try:
        history=[]
        until=monotonic()+10050
        with connection(os.environ) as (ssh,_,_target):
            while True:
                received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=35)
                if received.returncode or len(received.stdout)>32768:
                    raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
                receipt=json.loads(received.stdout)
                if receipt.get("state") != "OBSERVED":
                    break
                exposure=receipt["open"]
                history.append({"at":receipt["at"],"open":exposure,"phase":receipt["phase"]})
                print(json.dumps(history[-1],sort_keys=True),flush=True)
                if not any(exposure.values()) or monotonic() >= until:
                    break
                sleep(min(120,max(0,until-monotonic())))
        receipt["handoff_samples"]=history
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    return 0 if receipt.get("state")=="OBSERVED" and receipt.get("read_only") is True else 1


if __name__=="__main__":
    raise SystemExit(main())
