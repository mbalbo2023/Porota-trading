"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")
PRODUCT = "414019275d7028f058efcc4fde6630f09f70a5bb"
SOURCE = "e76eccf3358f1bb9571b67d8c5a26e1f4be4f1c5"
TREE = "b79c3d2762c137e2c17b20c61d9decaa494b84fb"

OBSERVER = "from collections import Counter\nfrom datetime import datetime, timedelta, timezone\nimport json\nimport os\nimport re\nimport sqlite3\nimport sys\nfrom time import monotonic\nfrom zoneinfo import ZoneInfo\n\nfrom rc6_trader_dashboard.projection import Projection, Store, json_object\n\n\ndef tag(value):\n    return value if isinstance(value, str) and re.fullmatch(r'[A-Z0-9][A-Z0-9_.:-]{0,109}',value) else None\n\n\ndef instant(value):\n    result = datetime.fromisoformat(value.replace('Z','+00:00'))\n    return result if result.utcoffset() is not None else None\n\n\nat = datetime.now(timezone.utc)\nday = at.astimezone(ZoneInfo('America/Argentina/Buenos_Aires')).date()\nstart, end = day.isoformat(), (day + timedelta(days=1)).isoformat()\nassert (os.environ.get('POROTA_BUILD_SHA'), os.environ.get('POROTA_CANDIDATE_TREE_SHA')) == tuple(sys.argv[1:3])\nwith Store('/app/data/paper_v17/observer_v17.db',now=at) as store:\n    db = store.connection\n    assert db is not None and db.execute('PRAGMA query_only').fetchone()[0] == 1\n    p = Projection(store)\n    s = p.runtime\n    assert s.get('mode') == 'PRODUCTION_PAPER' and s.get('real_orders_sent') == 0\n    q = '''SELECT d.decided_at,d.decision_key,d.action,d.reason,\n        CASE WHEN length(d.features_json)<=60000 THEN d.features_json END features_json\n        FROM decision_evidence_snapshots AS e INDEXED BY idx_decision_evidence_captured\n        CROSS JOIN paper_decisions AS d ON d.decision_key=e.decision_key\n        WHERE e.captured_at>=? AND e.captured_at<? AND e.decision_key GLOB '*:ACCIONES:*'\n          AND d.source='PRODUCTION_PAPER' ORDER BY e.captured_at,e.decision_key LIMIT 1500'''\n    deadline = monotonic() + 5\n    db.set_progress_handler(lambda: int(monotonic() >= deadline),1000)\n    c, observed = Counter(), Counter()\n    n = skipped = 0\n    state = 'COMPLETE'\n    unique = set()\n    try:\n        for row in db.execute(q,(start,end)):\n            n += 1\n            checked = instant(row['decided_at'])\n            key = row['decision_key'].split(':',4)\n            if not checked or checked > at or checked.astimezone(ZoneInfo('America/Argentina/Buenos_Aires')).date()!=day or key[2]!='ACCIONES':\n                skipped += 1\n                continue\n            body = json_object(row['features_json'])\n            trace = body.get('entry_gate_trace') or {}\n            reason = tag(trace.get('first_veto') or body.get('reason_code'))\n            if reason is None:\n                reason = tag(row['reason'].partition(':')[0].strip()) or 'SIN_CODIGO'\n            c[(tag(row['action']),reason)] += 1\n            action = tag((body.get('observed_signal') or {}).get('action'))\n            pre_signal_rejection = body.get('pre_signal_rejection') is True\n            observed[(reason,action,pre_signal_rejection)] += 1\n            unique.add(key[1])\n        if n == 1500:\n            state = 'BOUNDED_1500'\n    except sqlite3.Error as exc:\n        state = getattr(exc,'sqlite_errorname','SQLITE_ERROR')\n    finally:\n        db.set_progress_handler(None,0)\nprint(json.dumps({'at':at.isoformat(),'day_art':str(day),'state_detail':state,'declared_intents':sum(c.values()),\n                  'read_rows':n,'discarded_rows':skipped,'symbols':len(unique),\n                  'decisions':[[*k,v] for k,v in c.most_common(18)],\n                  'observed_signal':[[*k,v] for k,v in observed.most_common(22)],'real_orders_sent':0},sort_keys=True))\n"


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
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=35)
        if received.returncode or len(received.stdout)>32768:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    return 0 if receipt.get("state")=="OBSERVED" and receipt.get("read_only") is True else 1


if __name__=="__main__":
    raise SystemExit(main())
