"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")
PRODUCT = "df974cbc8640eb1574acde0cfa4269c434d8687d"
SOURCE = "aee6e949aeff30151e02043f06147495fa910711"
TREE = "eff4d7c78203ae17e968b92c016dc587441192cd"

OBSERVER = "from collections import Counter\nfrom datetime import datetime, timezone\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport sys\n\nfrom rc6_fixed_income_paper_model import reference_snapshot\nfrom rc6_iol_family_reference import fund_daily_read_due\nfrom rc6_trader_dashboard.projection import Projection, Store\n\n\ndef code(value):\n    return value if isinstance(value, str) and re.fullmatch(r'[A-Z0-9_.:-]{1,108}', value) else None\n\n\ndef stamp(value):\n    if not isinstance(value, str):\n        return None\n    try:\n        seen = datetime.fromisoformat(value.replace('Z', '+00:00'))\n    except ValueError:\n        return None\n    return seen if seen.utcoffset() is not None else None\n\n\nnow = datetime.now(timezone.utc)\ninstalled_at = datetime.fromisoformat('2026-12-11T20:01:33.713796+00:00')\nassert (os.environ.get('POROTA_BUILD_SHA'), os.environ.get('POROTA_CANDIDATE_TREE_SHA'),\n        os.environ.get('POROTA_RC6_MARKET_PROVIDER')) == (*sys.argv[1:3], 'IOL_REST')\nwith Store('/app/data/paper_v17/observer_v17.db', now=now) as store:\n    db = store.connection\n    assert db is not None and db.execute('PRAGMA query_only').fetchone()[0] == 1\n    runtime = Projection(store).runtime\n    assert runtime['mode'] == 'PRODUCTION_PAPER' and runtime['real_orders_sent'] == 0\n    cache = reference_snapshot(store)\n    reads = cache.get('fci_nav_reads') or {}\n    counts = Counter()\n    release_counts = Counter()\n    fresh_rows = []\n    for symbol, row in reads.items():\n        if not isinstance(row, dict):\n            continue\n        at = stamp(row.get('attempted_at'))\n        key = (code(row.get('stage')), code(row.get('state')), code(row.get('reason')))\n        counts[key] += 1\n        if at is not None and installed_at <= at <= now:\n            release_counts[key] += 1\n            diagnostic = row.get('normalization_diagnostic') or {}\n            fresh_rows.append({'symbol': code(symbol), 'stage': key[0], 'state': key[1],\n                               'reason': key[2], 'at': at.isoformat(),\n                               'normalization_reason': code(diagnostic.get('specific_validation_reason')),\n                               'row_count': diagnostic.get('row_count')})\n    latest = cache.get('fci_collection') or {}\n    root = Path(os.getenv('POROTA_IOL_SHADOW_ROOT', str(Path(store.path).parent.parent / 'market')))\n    plan = fund_daily_read_due(root=root, db_path=str(store.path), now=now)\n    counts_pending = [list(r) for r in db.execute('''SELECT state,COUNT(*) n FROM paper_family_lifecycle\n        WHERE family='FCI' AND state<>'REDEEMED' GROUP BY 1''')]\n    payload = {'observed_at_utc': now.isoformat(), 'window': code(runtime.get('session_state')),\n               'real_orders_sent': 0, 'source': code(cache.get('source')),\n               'cache_refreshed_at': cache.get('refreshed_at'), 'pending_fci': counts_pending,\n               'counts': [[*k,n] for k,n in counts.most_common(36)],\n               'counts_after_install': [[*k,n] for k,n in release_counts.most_common(36)],\n               'normalization_after_install': [row for row in fresh_rows if row['normalization_reason'] is not None][:16],\n               'latest_fund': {k: code(latest.get(k)) for k in ('state','symbol','stage','reason')},\n               'local_due': {k: plan.get(k) for k in ('due','status','reason','symbol','required_valuation_date')}}\nprint(json.dumps(payload, sort_keys=True, allow_nan=False))\n"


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
                   "python","-B","-c",OBSERVER,SOURCE,TREE,timeout=24)
        if result.returncode:
            kinds = {"AssertionError", "AttributeError", "ImportError", "KeyError", "ModuleNotFoundError", "TypeError", "OperationalError", "ValueError"}
            error = result.stderr.strip().splitlines()
            kind = error[-1].split(":", 1)[0] if error else ""
            raise ValueError("OBSERVER_READ_" + (kind.upper() if kind in kinds else "UNVERIFIED"))
        if len(result.stdout)>65536:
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
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=45)
        if received.returncode or len(received.stdout)>65536:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    return 0 if receipt.get("state")=="OBSERVED" and receipt.get("read_only") is True else 1


if __name__=="__main__":
    raise SystemExit(main())
