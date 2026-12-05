"""Reproduce #249 on its installed image and re-evaluate its archived audit separately."""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone


SOURCE = '3c5a0fecec071677bb3bdbf35ab16bbc757b7911'
TREE = 'a121a89f72d95097ec0f7791beb3949e51e1d9b8'
IMAGE = 'sha256:33ba1826654782e074ed0292c58d75cbac0dcac9798157b36288a612b3a667f2'
ATTEMPT = '47543620722-1'
EXPECTED = dict(source_sha=SOURCE, source_tree=TREE, image_id=IMAGE, attempt=ATTEMPT)
HASHES = {'runtime.json': '48dda83de697afceb6fa2966715a14858cd066b0295f555dd398f9381b84a494',
          'dashboard-playwright.json': '7847c05b5468298ac30d1502148bb9fc15f3b26f2fd4e790b892402301eb5506',
          'download.json': 'cd743134bfb3d6d37db453fed9ce4d91052e77bbfd55a47e77cde6078caf62c5'}
TEST = ('tests/test_rc6_shadow_family_execution.py::'
        'test_installed_worker_runs_four_families_without_a_broker_fill[committed]')
JUNIT_CASE = TEST.replace('.py::', '.').replace('/', '.')
SCHEMA = 'porota.rc6.promote249-diagnostic.v1'
KINDS = ('container_layer', 'anonymous_disk_volume')
SECRETS = ('DO_HOST', 'DO_USER', 'DO_SSH_KEY', 'DO_KNOWN_HOSTS', 'IOL_PASSWORD', 'PPI_API_KEY',
           'PPI_API_SECRET', 'TELEGRAM_BOT_TOKEN', 'PAPER_V17_DB_PATH')
BOOTSTRAP = '''import hashlib,sys
body=sys.stdin.buffer.read(49153)
if not 0<len(body)<=49152 or hashlib.sha256(body).hexdigest()!=sys.argv[1]: raise SystemExit(1)
sys.argv=['diagnostic','host']
exec(compile(body,'diagnostic','exec'),{'__name__':'__main__','CONTROL_BODY':body})'''


def ensure(ok, reason):
    if not ok:
        raise ValueError(reason)


def safe_error(error):
    kind = type(error).__name__
    result = {'type': kind if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', kind) else 'OTHER'}
    number = getattr(error, 'errno', None)
    if type(number) is int and number in errno.errorcode:
        result.update(errno=number, errno_name=errno.errorcode[number])
    if error.args and type(error.args[0]) is str and re.fullmatch(
            r'(?:DIAG|REPLAY|SHADOW|DOCKER|ROOTLESS|SCHEDULER|PAPER|SSH)_[A-Z0-9_]{1,84}', error.args[0]):
        result['reason'] = error.args[0]
    return result


def exception_chain(error, root):
    chain = []
    seen = set()
    while error is not None and id(error) not in seen and len(chain) < 4:
        seen.add(id(error))
        detail = safe_error(error)
        frames = []
        tb = error.__traceback__
        while tb is not None:
            code = tb.tb_frame.f_code
            path = Path(code.co_filename)
            if path.is_relative_to(root):
                rel = str(path.relative_to(root))
                if re.fullmatch(r'(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+\.py', rel) and len(rel) <= 160:
                    frames.append({'source': rel, 'line': tb.tb_lineno,
                                   'function': code.co_name if code.co_name.isidentifier() else 'other'})
            tb = tb.tb_next
        detail['frames'] = frames[-8:]
        chain.append(detail)
        error = error.__cause__ or error.__context__
    return chain


def target_case(root, directory):
    import pytest

    phases = {}
    guard_errors = []
    guard_source = root/'rc6_shadow_runtime/cold_audit.py'

    def trace_guard(frame, event, arg):
        if frame.f_code.co_filename != str(guard_source) or frame.f_code.co_name not in {'__enter__', 'seal'}:
            return None
        if event == 'exception' and isinstance(arg[1], OSError) and len(guard_errors) < 6:
            guard_errors.append({**safe_error(arg[1]), 'source': 'rc6_shadow_runtime/cold_audit.py',
                                 'line': frame.f_lineno, 'function': frame.f_code.co_name})
        return trace_guard

    class Recorder:
        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_call(self, item):
            previous = sys.gettrace()
            if item.nodeid == TEST:
                sys.settrace(trace_guard)
            try:
                yield
            finally:
                sys.settrace(previous)

        @pytest.hookimpl(hookwrapper=True, tryfirst=True)
        def pytest_runtest_makereport(self, item, call):
            outcome = yield
            report = outcome.get_result()
            if item.nodeid == TEST:
                row = {'outcome': report.outcome}
                if call.excinfo is not None:
                    row['exceptions'] = exception_chain(call.excinfo.value, root)
                phases[call.when] = row

    # The receipt excludes captured locals, arbitrary exception messages and pytest's raw output.
    saved = [os.dup(fd) for fd in (1, 2)]
    try:
        with open(os.devnull, 'wb') as quiet:
            for fd in (1, 2):
                os.dup2(quiet.fileno(), fd)
            result = pytest.main(['-q', '-p', 'no:cacheprovider', '-o', 'xfail_strict=true',
                                  '--basetemp', str(directory / 'cases'), TEST], plugins=[Recorder()])
            sys.stdout.flush()
            sys.stderr.flush()
    finally:
        for target, previous in zip((1, 2), saved):
            os.dup2(previous, target)
            os.close(previous)
    passed = int(result) == 0 and set(phases) == {'setup', 'call', 'teardown'} and all(
        row['outcome'] == 'passed' for row in phases.values())
    return {'node': TEST, 'status': 'PASS' if passed else 'FAIL', 'pytest_exit': int(result),
            'phases': phases, 'guard_exceptions': guard_errors}


def backing_fs(directory):
    path = directory.resolve()
    choices = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left, right = line.split(' - ', 1)
        mounted = Path(left.split()[4])
        if path.is_relative_to(mounted):
            choices.append((len(mounted.parts), right.split()[0]))
    name = max(choices)[1]
    return name if re.fullmatch(r'[a-z0-9._-]{1,32}', name) else 'unknown'


def posix_probe(directory):
    result = {'filesystem': backing_fs(directory), 'free_before': shutil.disk_usage(directory).free}
    stage = 'OPEN_DIRECTORY'
    try:
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            stage = 'OPEN_O_TMPFILE'
            fd = os.open('.', os.O_RDWR | os.O_TMPFILE, 0o600, dir_fd=dfd)
            try:
                before = os.fstat(fd)
                stage = 'CHECK_ANONYMOUS_REGULAR_INODE'
                ensure(stat.S_ISREG(before.st_mode) and before.st_nlink == 0, 'DIAG_UNLINKED_INODE_REQUIRED')
                os.write(fd, b'249')
                os.fsync(fd)
                stage = 'LINK_PROC_FD'
                os.link('/proc/self/fd/' + str(fd), 'published', dst_dir_fd=dfd, follow_symlinks=True)
                stage = 'CHECK_SAME_INODE'
                after = os.stat('published', dir_fd=dfd, follow_symlinks=False)
                ensure((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino) and after.st_nlink == 1,
                       'DIAG_LINK_IDENTITY_CHANGED')
                os.fsync(dfd)
                result.update(status='PASS', anonymous_nlink=before.st_nlink, linked_nlink=after.st_nlink)
            finally:
                os.close(fd)
        finally:
            os.close(dfd)
    except (OSError, ValueError) as error:
        result.update(status='FAIL', stage=stage, error=safe_error(error))
    return result


def in_container(kind):
    from scripts import rc6_iol_offhost as suite

    root = Path.cwd()
    ensure(kind in KINDS and root == Path('/app') and os.geteuid() == os.getuid() == 1000
           and os.getenv('POROTA_IOL_OFFHOST_IPC') == '1' and not any(os.getenv(k) for k in SECRETS),
           'DIAG_CONTAINER_BOUNDARY_INVALID')
    os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
    ensure(Path(tempfile.gettempdir()) == Path('/tmp'), 'DIAG_TMPDIR_CHANGED')
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='rc6d-') as temporary:
        directory = Path(temporary)
        probe = posix_probe(directory)
        target = target_case(root, directory)
    receipt = {'kind': kind, 'probe': probe, 'target': target}
    if kind == 'anonymous_disk_volume':
        ensure(probe['filesystem'] in {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs'},
               'DIAG_DISK_FILESYSTEM_UNVERIFIED')
        receipt['full_suite'] = suite.run_fixture_suite()
    receipt['free_after'] = shutil.disk_usage('/tmp').free
    return receipt


def sandbox(manager, body, kind):
    import functools
    import subprocess
    from uuid import uuid4
    from scripts.porota_rootless_host import CID, Docker, decode

    volume = kind == 'anonymous_disk_volume'
    name = 'porota-rc6-diag-249-' + uuid4().hex
    scope = 'rc6-promote-249-diagnostic'
    docker = manager.docker
    mount = ('--mount', 'type=volume,dst=/tmp') if volume else ()
    cid = docker.call('container', 'create', '--interactive', '--name', name, '--label', 'io.porota.scope='+scope,
                      '--network', 'none', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
                      '--user', '1000:1000', '--cpus', '0.75', '--memory', '512m', '--pids-limit', '96',
                      '--env', 'POROTA_IOL_OFFHOST_IPC=1', '--env', 'TMPDIR=/tmp', '--no-healthcheck',
                      *mount, '--entrypoint', 'python', IMAGE, '-B', '-', kind)
    ensure(CID.fullmatch(cid), 'DIAG_CONTAINER_ID_INVALID')

    def inspect():
        item = manager.inspect(cid)
        ensure(item['Id'] == cid and item['Name'] == '/'+name and item['Image'] == IMAGE
               and item['Config']['Labels'].get('io.porota.scope') == scope, 'DIAG_CONTAINER_IDENTITY_CHANGED')
        return item

    volume_id = None
    result = None
    try:
        item = inspect()
        config, host = item['Config'], item['HostConfig']
        ensure(host['NetworkMode'] == 'none' and not host.get('Binds') and not host.get('VolumesFrom')
               and not host.get('Privileged') and not host.get('Devices') and not host.get('CapAdd')
               and host.get('CapDrop') == ['ALL'] and any(opt in {'no-new-privileges', 'no-new-privileges:true'}
                                                          for opt in host.get('SecurityOpt', []))
               and config['User'] == '1000:1000' and host['NanoCpus'] == 750000000 and host['Memory'] == 512*1024**2
               and host['PidsLimit'] == 96 and config['Healthcheck']['Test'] == ['NONE'], 'DIAG_SANDBOX_UNVERIFIED')
        mounts, requested = item.get('Mounts') or [], host.get('Mounts') or []
        if volume:
            ensure(len(mounts) == len(requested) == 1, 'DIAG_PRIVATE_VOLUME_UNVERIFIED')
            m, request = mounts[0], requested[0]
            vol = m.get('Name', '')
            ensure(request.get('Type') == 'volume' and request.get('Target') == '/tmp' and not request.get('Source')
                   and m.get('Destination') == '/tmp' and m.get('RW') is True and m.get('Type') == 'volume'
                   and bool(CID.fullmatch(vol)) and m.get('Driver') == 'local'
                   and m.get('Source') == str(manager.identity.store/'volumes'/vol/'_data'), 'DIAG_PRIVATE_VOLUME_UNVERIFIED')
            volume_id = vol
        else:
            ensure(not mounts and not requested, 'DIAG_OVERLAY_HAS_MOUNTS')
        attached = Docker(manager.identity, run=functools.partial(subprocess.run, input=body.decode()))
        proc = attached.command_result('container', 'start', '--attach', '--interactive', cid, timeout=440 if volume else 100)
        result = decode(proc.stdout.strip())
        ensure(isinstance(result, dict) and result.get('schema') == SCHEMA and result.get('kind') == kind
               and inspect()['State'].get('OOMKilled') is False, 'DIAG_CHILD_RECEIPT_INVALID')
        ensure(proc.returncode == 0 or 'error' in result, 'DIAG_CHILD_EXIT_UNVERIFIED')
    finally:
        if inspect()['State'].get('Running') is True:
            docker.call('container', 'stop', '--time', '5', cid)
        # Only a verified anonymous volume owned by this container is eligible for removal.
        docker.call('container', 'rm', *(['--volumes'] if volume_id is not None else []), cid)
        ensure(not docker.call('container', 'ls', '--all', '--quiet', '--no-trunc', '--filter', 'id='+cid),
               'DIAG_CONTAINER_CLEANUP_UNVERIFIED')
        if volume_id is not None:
            ensure(not docker.call('volume', 'ls', '--quiet', '--filter', 'name='+volume_id),
                   'DIAG_VOLUME_CLEANUP_UNVERIFIED')
    return {**result, 'container_removed': True, 'network': 'NONE', 'operational_mounts': 0,
            'anonymous_volumes_removed': int(volume_id is not None)}


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


def on_host(body):
    release_dir = Path.home()/'.local/state/porota-rc6/releases'/SOURCE/'source'
    ensure(os.getuid() == os.geteuid() > 0 and not any(p.is_symlink() for p in (release_dir, *release_dir.parents)),
           'DIAG_INSTALLED_PATH_UNVERIFIED')
    for path in (release_dir, release_dir.parent, release_dir.parent.parent):
        meta = path.stat()
        ensure(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid() and not meta.st_mode & 0o022,
               'DIAG_INSTALLED_SOURCE_CUSTODY')
    sys.path.insert(0, str(release_dir))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock, source_directory, verified_host

    identity = Identity.current()
    root = Path('/opt/porota-trading')
    experiments = {}
    with scheduler_lock(identity):
        manager, current, release = verified_host(root, identity)
        ensure(all(current.get(k) == v for k, v in EXPECTED.items()) and source_directory(identity, current) == release_dir
               and release.get('source_sha') == SOURCE and release.get('source_tree') == TREE
               and current.get('market_provider') == 'IOL_REST'
               and digest(current['roles']) == '1f3cd433146d0cdb6f539d2b8d5828a37de390ede97b2376358b5527fc74fc52',
               'DIAG_INSTALLED_RELEASE_CHANGED')
        before = database_snapshot(root/DB_RELATIVE)
        ensure(before == current['database'] and before.get('real_orders_sent') == 0
               and digest(before) == '7a4680ef8a2bb3f86274f2a4df8c07749205ec8cb731913c51a5ca2ea02bc3be',
               'DIAG_ORIGINAL_DATABASE_CHANGED')
        # A changed or invalid isolation boundary aborts before a second container can be created.
        try:
            for kind in KINDS:
                experiments[kind] = sandbox(manager, body, kind)
        except Exception as error:
            experiments[kind] = {'error': safe_error(error)}
        finally:
            after = database_snapshot(root/DB_RELATIVE)
            ensure(after == before, 'DIAG_OPERATIONAL_DATABASE_CHANGED')
            for role in current['roles']:
                ensure(manager.check_role(current, role)['State'].get('Running') is True, 'DIAG_ROLE_STOPPED')
    return {'schema': SCHEMA, **EXPECTED, 'experiments': experiments, 'before_database_digest': digest(before),
            'after_database_digest': digest(after), 'original_roles_unchanged': True, 'real_orders_sent': after['real_orders_sent'],
            'observed_at': datetime.now(timezone.utc).isoformat()}


def causal_result(layer, volume):
    target = layer.get('target', {})
    probe = layer.get('probe', {})
    if (target.get('status') != 'FAIL' or probe.get('status') != 'FAIL'
            or volume.get('target', {}).get('status') != 'PASS' or volume.get('probe', {}).get('status') != 'PASS'):
        return {'state': 'NO_VERIFICADO'}
    stage = probe.get('stage')
    expected_frame = {'OPEN_O_TMPFILE': '__enter__', 'LINK_PROC_FD': 'seal'}.get(stage)
    number = probe.get('error', {}).get('errno')
    if not expected_frame or type(number) is not int:
        return {'state': 'NO_VERIFICADO'}
    for guard in target.get('guard_exceptions', []):
        if guard.get('errno') == number and guard.get('function') == expected_frame:
            return {'state': 'REPRODUCED', 'stage': stage, **guard}
    for phase in target.get('phases', {}).values():
        for exc in phase.get('exceptions', []):
            for frame in exc['frames']:
                if (exc.get('errno') == number and frame['source'] == 'rc6_shadow_runtime/cold_audit.py'
                        and frame['function'] == expected_frame):
                    return {'state': 'REPRODUCED', 'stage': stage, 'errno': number, 'errno_name': errno.errorcode[number],
                            'source': frame['source'], 'function': frame['function'], 'line': frame['line']}
    return {'state': 'NO_VERIFICADO'}


def load_baseline(directory):
    from scripts.porota_actions_host import decode_receipt, validate_runtime_receipt

    docs = {}
    for name, expected in HASHES.items():
        body = (directory/name).read_bytes()
        ensure(hashlib.sha256(body).hexdigest() == expected, 'DIAG_ARCHIVED_RECEIPT_CHANGED')
        docs[name] = decode_receipt(body)
    runtime = docs['runtime.json']
    validate_runtime_receipt(runtime, EXPECTED, 0)
    previous = runtime['synthetic_replay']
    ensure(all(runtime.get(k) == v for k, v in EXPECTED.items()) and previous.get('count') == 630
           and previous.get('status') == 'FAIL' and previous.get('failed_or_skipped') == 1
           and previous.get('failed_cases') == [{'case': JUNIT_CASE, 'frames': [], 'kind': 'failure'}]
           and runtime['deployment_phases']['integral_audit']['state'] == 'BLOQUEADO', 'DIAG_ORIGINAL_STATE_INVALID')
    return runtime, docs['dashboard-playwright.json']


def reassess(runtime, dashboard, host):
    from copy import deepcopy
    from scripts.porota_actions_host import audit_promotion

    expected_db = digest(runtime['database'])
    ensure(host.get('schema') == SCHEMA and all(host.get(k) == v for k, v in EXPECTED.items())
           and host.get('original_roles_unchanged') is True and host.get('real_orders_sent') == 0
           and host.get('before_database_digest') == host.get('after_database_digest') == expected_db,
           'DIAG_HOST_COORDINATES_UNVERIFIED')
    layer, volume = (host['experiments'].get(kind, {}) for kind in KINDS)
    cause = causal_result(layer, volume)
    suite = volume.get('full_suite', {})
    evidence_ok = all(row.get('kind') == kind and row.get('container_removed') is True
                      and row.get('network') == 'NONE' and row.get('operational_mounts') == 0
                      and row.get('anonymous_volumes_removed') == i
                      and row.get('target', {}).get('node') == TEST for i, (kind, row) in enumerate(zip(KINDS, (layer, volume))))
    evidence_ok = (evidence_ok and volume.get('probe', {}).get('status') == 'PASS'
                   and volume.get('target', {}).get('status') == 'PASS' and suite.get('count') == 630
                   and suite.get('schema') == 'porota.iol.focus.v1')
    if not evidence_ok:
        return cause, {'state': 'NO_VERIFICADO', 'reason': 'DIAG_CONTROL_RECEIPTS_INCOMPLETE'}
    comparison = deepcopy(runtime)
    comparison['synthetic_replay'] = {**suite, **EXPECTED, 'network': 'NONE', 'operational_mounts': 0,
                                      'real_orders_sent': host['real_orders_sent']}
    audit_promotion(comparison, dashboard, operation='deploy', host_succeeded=True, dashboard_succeeded=True)
    verdict = comparison['deployment_phases']['integral_audit']
    if suite.get('status') == 'PASS':
        ensure(suite.get('failed_or_skipped') == 0 and not suite.get('failed_cases'), 'DIAG_FULL_SUITE_INCONSISTENT')
    return cause, verdict


def runner(source, directory, output):
    sys.path.insert(0, str(source.resolve()))
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    report = {'schema': SCHEMA, **EXPECTED, 'status': 'BLOQUEADO', 'original_artifact_id': 15943530175,
              'original_promotion_run': 47543620722, 'original_receipt_sha256': HASHES,
              'diagnostic_head': os.getenv('DIAGNOSTIC_HEAD'), 'integral_source': 'ORIGINAL_PHYSICAL_INVENTORY_AND_DASHBOARD_PLUS_NEW_DISK_REPLAY'}
    try:
        original, dashboard = load_baseline(directory)
        report['original_integral'] = original['deployment_phases']['integral_audit']
        report['original_replay'] = {k: original['synthetic_replay'][k] for k in ('status','count','failed_or_skipped','failed_cases')}
        body = Path(__file__).read_bytes()
        with connection(os.environ) as (ssh, _, _):
            proc = ssh_run(ssh, ['/usr/bin/python3', '-I', '-B', '-c', BOOTSTRAP, hashlib.sha256(body).hexdigest()],
                           data=body, timeout=625)
        host = decode_receipt(proc.stdout)
        if proc.returncode != 0:
            report['host_error'] = host.get('error', {})
            raise ValueError('DIAG_REMOTE_FAILED')
        report['physical_diagnostic'] = host
        cause, review = reassess(original, dashboard, host)
        report.update(cause=cause, integral_reassessment=review)
        if review.get('state') == 'VALIDADO_RUNTIME':
            report['status'] = 'COMPLETE'
    except Exception as error:
        report['error'] = safe_error(error)
    output.write_text(json.dumps(report, sort_keys=True) + '\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('status','cause','integral_reassessment','error','host_error') if k in report}, sort_keys=True))
    return 0 if report['status'] == 'COMPLETE' else 1


if __name__ == '__main__':
    if len(sys.argv) == 5 and sys.argv[1] == 'runner':
        raise SystemExit(runner(*map(Path, sys.argv[2:])))
    try:
        if sys.argv[1:] == ['host']:
            result = on_host(CONTROL_BODY)
        elif len(sys.argv) == 2 and sys.argv[1] in KINDS:
            result = {'schema': SCHEMA, **in_container(sys.argv[1])}
        else:
            raise ValueError('DIAG_ACTION_INVALID')
    except Exception as failure:
        print(json.dumps({'schema': SCHEMA, 'kind': sys.argv[1] if sys.argv[1:] and sys.argv[1] in KINDS else None,
                          'error': safe_error(failure)}))
        raise SystemExit(1)
    print(json.dumps(result, sort_keys=True))
