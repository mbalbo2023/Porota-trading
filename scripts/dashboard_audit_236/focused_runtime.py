"""Read the missing catalogue, trade-window and annual-series evidence on the installed #236.

The fixed diagnostic modules run from memory under the existing rootless Actions transport.
Only the allowlisted result objects are returned from the host.
"""
from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import sys


def observe(expected):
    from contextlib import closing
    import causal_probe as previous
    from deep_data import series, excursions, cache_details
    from family_probe_236 import families

    source = Path.home() / '.local/state/porota-rc6/releases' / previous.SOURCE / 'source'
    if os.getuid() == 0 or os.getuid() != os.geteuid() or any(p.is_symlink() for p in (source, *source.parents)):
        raise ValueError('HOST_IDENTITY_UNVERIFIED')
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, parse_env
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates

    root = Path('/opt/porota-trading')
    data = root / 'data'
    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, release = verified_host(root, identity)
        if coordinates(current) != expected or current.get('shadow_isolated') is not True:
            raise ValueError('RELEASE_CHANGED')
        if release.get('real_order_capability') != 'BLOCKED' or current.get('market_provider') != 'IOL_REST':
            raise ValueError('PAPER_GUARD_UNVERIFIED')
        dashboard = manager.check_role(current, 'dashboard')
        if not any(m.get('Source') == str(data) and m.get('Destination') == '/app/data' for m in dashboard.get('Mounts', [])):
            raise ValueError('UNBOUND_DATA_MOUNT')
        observer = manager.check_role(current, 'observer')
        settings = parse_env('\n'.join(observer['Config']['Env']))
        max_age = settings.get('PAPER_BOOK_MAX_AGE_SECONDS')
        contract_age = int(max_age) if max_age is not None and max_age.isdecimal() else None
        os.environ.update(POROTA_BUILD_SHA=previous.SOURCE, POROTA_CANDIDATE_TREE_SHA=previous.TREE)
        before = database_snapshot(root / DB_RELATIVE)
        started = datetime.now(timezone.utc).isoformat()
        with closing(previous.bounded_db(root / DB_RELATIVE)) as db:
            db.execute('BEGIN')
            family_result = previous.measure(families, db, data)
            trade_result = previous.measure(lambda: excursions(db, book_fresh_seconds=contract_age))
            primary_history = bool(db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='history_canonical_v2' LIMIT 1").fetchone())
        history_path = root / DB_RELATIVE if primary_history else data / 'market_history.db'
        def get_series():
            with closing(previous.bounded_db(history_path)) as hist:
                return series(hist)
        evidence = {'family': family_result, 'excursions': trade_result,
                    'history': {'probe': previous.measure(get_series)},
                    'iol_reference': previous.measure(cache_details, data)}
        if database_snapshot(root / DB_RELATIVE) != before or manager.check_role(current, 'dashboard')['State'].get('Running') is not True:
            raise ValueError('RELEASE_CHANGED')
    return {'schema': 'rc6.dashboard.236.focused.v1', 'state': 'VALIDADO_RUNTIME',
            'observed_at': started, 'completed_at': datetime.now(timezone.utc).isoformat(),
            'deployment_sha': previous.PRODUCT, 'source_sha': previous.SOURCE, 'source_tree': previous.TREE,
            'image_id': previous.IMAGE, 'attempt': previous.ATTEMPT, 'shadow_isolated': True,
            'operating_mode': before['paper_mode'], 'execution_mode': current['execution_mode'],
            'orders_guard': release['real_order_capability'], 'real_orders_sent': before['real_orders_sent'],
            'evidence': evidence}


def runner(reference, output):
    import causal_probe as previous
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run, validate_runtime_receipt
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates

    receipt = decode_receipt(reference.read_bytes())
    expected = coordinates(receipt)
    validate_runtime_receipt(receipt, expected, 0)
    if (expected['source_sha'], expected['source_tree'], expected['image_id'], expected['attempt'],
        receipt.get('deployment_sha'), receipt.get('shadow_isolated')) != (previous.SOURCE, previous.TREE,
        previous.IMAGE, previous.ATTEMPT, previous.PRODUCT, True):
        raise ValueError('RELEASE_CHANGED')
    # Package only these reviewed files from the exact diagnostic checkout. The host writes no scripts.
    folder = Path(__file__).resolve().parent
    bootstrap = ["import sys, types, json"]
    for name in ('causal_probe', 'deep_data', 'family_probe_236'):
        code = (folder / (name + '.py')).read_text(encoding='utf-8')
        bootstrap.extend([f"module = types.ModuleType({name!r})", f"sys.modules[{name!r}] = module",
                          f"exec(compile({code!r}, {name!r}, 'exec'), module.__dict__)"])
    bootstrap.append(Path(__file__).read_text(encoding='utf-8'))
    with connection(os.environ) as (ssh, _, _target):
        completed = ssh_run(ssh, ['/usr/bin/python3', '-I', '-B', '-', '--remote', json.dumps(expected)],
                            data='\n'.join(bootstrap).encode(), timeout=90)
    document = decode_receipt(completed.stdout)
    if completed.returncode or document.get('state') != 'VALIDADO_RUNTIME':
        raise ValueError(document.get('reason', 'FOCUSED_PROBE_FAILED'))
    output.write_text(json.dumps(document, indent=2, allow_nan=False) + '\n', encoding='utf-8')


if __name__ == '__main__':
    try:
        if sys.argv[1:2] == ['--remote']:
            print(json.dumps(observe(json.loads(sys.argv[2])), allow_nan=False))
        else:
            parser = argparse.ArgumentParser()
            parser.add_argument('--runtime-receipt', type=Path, required=True)
            parser.add_argument('--output', type=Path, required=True)
            args = parser.parse_args()
            runner(args.runtime_receipt, args.output)
    except Exception as exc:
        known = {'RELEASE_CHANGED','PAPER_GUARD_UNVERIFIED','HOST_IDENTITY_UNVERIFIED','UNBOUND_DATA_MOUNT',
                 'DEPLOY_IN_PROGRESS','FOCUSED_PROBE_FAILED'}
        record = {'state': 'BLOQUEADO', 'reason': str(exc) if str(exc) in known else 'FOCUSED_PROBE_FAILED',
                  'error_type': type(exc).__name__}
        if sys.argv[1:2] != ['--remote'] and 'args' in globals():
            args.output.write_text(json.dumps(record) + '\n', encoding='utf-8')
        print(json.dumps(record))
        raise SystemExit(1)
