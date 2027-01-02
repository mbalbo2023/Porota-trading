"""Bounded rootless observation; no host write, sudo, or rootful Docker.
A receipt is diagnostic only, not admission to B4/B5/B6 or release.
"""
import argparse
from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import pwd
import socket
import stat

SCHEMA = 'rc6.managed-host.inspect.v1'
RESIDUAL = 2 * 1024 ** 3
MAX_INFO = 2 * 1024 ** 2
COMPONENTS = ('home_parent', 'home', 'local', 'share', 'store_parent', 'store',
              'state_parent', 'state', 'runtime', 'socket')
META = ('present', 'expected_type', 'uid_matches', 'gid_matches',
        'not_group_other_writable', 'no_other_permissions', 'store_mode')
DAEMON = ('rootless', 'cgroup_v2_systemd', 'dedicated_store', 'id_present', 'classic_store')
FS = ('available_bytes', 'total_bytes', 'available_inodes', 'total_inodes',
      'residual_floor_ok', 'inode_floor_ok')
REASONS = ('NOT_OBSERVED', 'HOST_ACCOUNT_MISMATCH', 'ROOTLESS_RUNTIME_DIRECTORY',
           'ROOTLESS_SOCKET_REQUIRED', 'ROOTLESS_SOCKET_DRIFT', 'ROOTLESS_INFO_UNAVAILABLE',
           'ROOTLESS_DAEMON_UNVERIFIED', 'PHYSICAL_OBSERVATION_ONLY', 'HOST_METADATA_UNAVAILABLE',
           'TRANSPORT_OR_RECEIPT_UNVERIFIED')


def empty_receipt():
    return {'schema': SCHEMA, 'state': 'NO_VERIFICADO', 'observation': 'HOLD',
            'reason': 'NOT_OBSERVED', 'host_mutations': 0, 'mutation_authorized': False,
            'server_enforced_read_only': False, 'real_orders_sent': None,
            'EXIT_continuity': 'NO_VERIFICADO', 'B4': 'HOLD', 'B5': 'NOT_EXECUTED',
            'B6': 'NO_VERIFICADO', 'components': {}, 'daemon': None,
            'P1': {'staging': None, 'docker_store': None,
                   'artifact_specific_pretransfer': 'PENDING_EXACT_ARTIFACT_SIZES'}}


def metadata(st, uid, gid, kind):
    return dict(present=True, expected_type=(stat.S_ISSOCK(st.st_mode) if kind == 'socket'
                    else stat.S_ISDIR(st.st_mode)), uid_matches=st.st_uid == uid,
                gid_matches=st.st_gid == gid,
                not_group_other_writable=not bool(st.st_mode & 0o022),
                no_other_permissions=not bool(st.st_mode & 0o007),
                store_mode=stat.S_IMODE(st.st_mode) in (0o700, 0o710))


def stamp(s):
    return s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid


def missing_metadata():
    return {k: False if k == 'present' else None for k in META}


DIR_FLAGS = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def open_dir(parent, name, stack, components, label, uid, gid):
    if parent is None:
        return None
    try:
        st = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        components[label] = missing_metadata()
        return None
    except OSError:
        return None
    components[label] = metadata(st, uid, gid, 'dir')
    if not stat.S_ISDIR(st.st_mode):
        return None
    try:
        fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    except OSError:
        return None
    stack.callback(os.close, fd)
    return fd if stamp(os.fstat(fd)) == stamp(st) else None


def capacity(fd):
    try:
        v = os.fstatvfs(fd)
        available, total = v.f_bavail * v.f_frsize, v.f_blocks * v.f_frsize
        ia, it = v.f_favail, v.f_files
        if not (v.f_frsize > 0 and 0 <= available <= total and total > 0 and 0 <= ia <= it and it > 0):
            return None
        return dict(available_bytes=available, total_bytes=total,
                    available_inodes=ia, total_inodes=it, residual_floor_ok=available >= RESIDUAL,
                    inode_floor_ok=ia * 10 >= it)
    except OSError:
        return None


def safe_parent(row):
    return bool(row and row['expected_type'] and row['uid_matches'] and row['not_group_other_writable'])


def socket_info(path):
    """Only GET /info on a UNIX socket; no Docker CLI, plugins or configuration."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(4)
        client.connect(str(path))
        client.sendall(b'GET /info HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
        response = http.client.HTTPResponse(client)
        try:
            response.begin()
            if response.status != 200:
                return None
            raw = response.read(MAX_INFO + 1)
            if len(raw) > MAX_INFO:
                return None
            def distinct(items):
                result = {}
                for key, value in items:
                    if key in result:
                        raise ValueError('DUPLICATE_INFO_KEY')
                    result[key] = value
                return result
            def reject(_):
                raise ValueError('NONFINITE_INFO')
            value = json.loads(raw, object_pairs_hook=distinct, parse_constant=reject)
            return value if type(value) is dict else None
        finally:
            response.close()


def daemon_fields(info, store):
    if type(info) is not dict:
        return None
    security, status = info.get('SecurityOptions'), info.get('DriverStatus')
    return dict(rootless=type(security) is list and 'name=rootless' in security,
                cgroup_v2_systemd=str(info.get('CgroupVersion')) == '2' and info.get('CgroupDriver') == 'systemd',
                dedicated_store=info.get('DockerRootDir') == str(store),
                id_present=type(info.get('ID')) is str and bool(info['ID']),
                classic_store=info.get('Driver') == 'overlay2' and type(status) is list and
                              ['driver-type', 'io.containerd.snapshotter.v1'] not in status)


def observe():
    out = empty_receipt()
    try:
        uid, gid = os.getuid(), os.getgid()
        account = pwd.getpwuid(uid)
        if (uid != 1000 or uid != os.geteuid() or gid != os.getegid() or
                account.pw_name != 'porotaadmin' or account.pw_dir != '/home/porotaadmin'):
            out['reason'] = 'HOST_ACCOUNT_MISMATCH'
            return out
        c = out['components']
        with ExitStack() as stack:
            base = os.open('/', DIR_FLAGS)
            stack.callback(os.close, base)
            def child(parent, name, label, owner=uid, group=gid):
                return open_dir(parent, name, stack, c, label, owner, group)
            hp = child(base, 'home', 'home_parent', 0, 0)
            home = child(hp, 'porotaadmin', 'home')
            local = child(home, '.local', 'local')
            share = child(local, 'share', 'share')
            sp = child(share, 'porota-rc6', 'store_parent')
            store = child(sp, 'docker', 'store')
            stp = child(local, 'state', 'state_parent')
            state = child(stp, 'porota-rc6', 'state')
            if state is not None:
                out['P1']['staging'] = capacity(state)
            if store is not None:
                out['P1']['docker_store'] = capacity(store)
            run = os.open('/run', DIR_FLAGS)
            stack.callback(os.close, run)
            users = os.open('user', DIR_FLAGS, dir_fd=run)
            stack.callback(os.close, users)
            runtime = child(users, str(uid), 'runtime')
            if runtime is None:
                out['reason'] = 'ROOTLESS_RUNTIME_DIRECTORY'
                return out
            name = 'porota-rc6-docker.sock'
            try:
                before = os.stat(name, dir_fd=runtime, follow_symlinks=False)
            except FileNotFoundError:
                c['socket'] = missing_metadata()
                out['reason'] = 'ROOTLESS_SOCKET_REQUIRED'
                return out
            c['socket'] = metadata(before, uid, gid, 'socket')
            # Canonical Host.boundary: home and runtime owner/nonwritable,
            # socket type and UID. GID and permission differences are reported,
            # not silently interpreted as server failure.
            if not safe_parent(c.get('home')) or not safe_parent(c.get('runtime')):
                out['reason'] = 'ROOTLESS_RUNTIME_DIRECTORY'
                return out
            if not c['socket']['expected_type'] or not c['socket']['uid_matches']:
                out['reason'] = 'ROOTLESS_SOCKET_REQUIRED'
                return out
            path = Path('/run/user') / str(uid) / name
            try:
                if stamp(path.lstat()) != stamp(before):
                    out['reason'] = 'ROOTLESS_SOCKET_DRIFT'
                    return out
                info = socket_info(Path('/proc/self/fd') / str(runtime) / name)
                if stamp(os.stat(name, dir_fd=runtime, follow_symlinks=False)) != stamp(before) or stamp(path.lstat()) != stamp(before):
                    out['reason'] = 'ROOTLESS_SOCKET_DRIFT'
                    return out
            except (OSError, ValueError, http.client.HTTPException):
                out['reason'] = 'ROOTLESS_INFO_UNAVAILABLE'
                return out
            out['daemon'] = daemon_fields(info, Path(account.pw_dir) / '.local/share/porota-rc6/docker')
            if out['daemon'] is None or not all(out['daemon'].values()):
                out['reason'] = 'ROOTLESS_DAEMON_UNVERIFIED'
                return out
            out['observation'] = 'OBSERVED'
            out['reason'] = 'PHYSICAL_OBSERVATION_ONLY'
            return out
    except (OSError, KeyError, ValueError):
        out['reason'] = 'HOST_METADATA_UNAVAILABLE'
        return out


def validate_receipt(value):
    """Accept only the fixed, redacted schema; never publish raw remote data."""
    base = empty_receipt()
    dynamic = {'observation', 'reason', 'components', 'daemon', 'P1'}
    if type(value) is not dict or set(value) != set(base) or any(
            type(value[k]) is not type(base[k]) or value[k] != base[k] for k in base.keys()-dynamic):
        raise ValueError('OBSERVATION_RECEIPT_INVALID')
    if value['observation'] not in ('HOLD', 'OBSERVED') or value['reason'] not in REASONS:
        raise ValueError('OBSERVATION_RECEIPT_INVALID')
    c, d, p = value['components'], value['daemon'], value['P1']
    if type(c) is not dict or not set(c) <= set(COMPONENTS) or any(
            type(row) is not dict or set(row) != set(META) or
            any(type(v) is not bool and v is not None for v in row.values()) for row in c.values()):
        raise ValueError('OBSERVATION_COMPONENT_INVALID')
    if d is not None and (type(d) is not dict or set(d) != set(DAEMON) or any(type(v) is not bool for v in d.values())):
        raise ValueError('OBSERVATION_DAEMON_INVALID')
    if type(p) is not dict or set(p) != set(base['P1']) or p['artifact_specific_pretransfer'] != base['P1']['artifact_specific_pretransfer']:
        raise ValueError('OBSERVATION_P1_INVALID')
    for row in (p['staging'], p['docker_store']):
        if row is None:
            continue
        if (type(row) is not dict or set(row) != set(FS) or
                any(type(row[k]) is not int or not 0 <= row[k] < 2**64 for k in FS[:4]) or
                not 0 <= row['available_bytes'] <= row['total_bytes'] or row['total_bytes'] == 0 or
                not 0 <= row['available_inodes'] <= row['total_inodes'] or row['total_inodes'] == 0 or
                row['residual_floor_ok'] is not (row['available_bytes'] >= RESIDUAL) or
                row['inode_floor_ok'] is not (row['available_inodes'] * 10 >= row['total_inodes'])):
            raise ValueError('OBSERVATION_FS_INVALID')
    if value['observation'] == 'OBSERVED' and (value['reason'] != 'PHYSICAL_OBSERVATION_ONLY' or
            d is None or not all(d.values()) or not safe_parent(c.get('home')) or not safe_parent(c.get('runtime')) or
            not c.get('socket', {}).get('expected_type') or not c.get('socket', {}).get('uid_matches')):
        raise ValueError('OBSERVATION_RECEIPT_INVALID')
    if value['observation'] == 'HOLD' and value['reason'] == 'PHYSICAL_OBSERVATION_ONLY':
        raise ValueError('OBSERVATION_RECEIPT_INVALID')
    return value


def run_inspection(receipt):
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run
    out = empty_receipt()
    out['reason'] = 'TRANSPORT_OR_RECEIPT_UNVERIFIED'
    code = 1
    try:
        # Use the existing pinned SSH and Droplet identity boundary. No SCP,
        # user-supplied remote command, installed script, or dependency fallback.
        with connection(os.environ) as (ssh, _scp, _target):
            data = Path(__file__).read_bytes()
            proc = ssh_run(ssh, ['/usr/bin/timeout', '--kill-after=2s', '20s',
                                 '/usr/bin/python3', '-I', '-S', '-B', '-', '--observe'],
                           data=data, timeout=35)
            if proc.returncode == 0:
                out = validate_receipt(decode_receipt(proc.stdout))
                code = 0 if out['observation'] == 'OBSERVED' else 1
    except (OSError, ValueError, TypeError, KeyError):
        pass
    receipt.write_text(json.dumps(out, sort_keys=True) + '\n', encoding='utf-8')
    print('RC6_MANAGED_HOST_INSPECT=' + out['observation'] + '|reason=' + out['reason'])
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--observe', action='store_true')
    mode.add_argument('--receipt', type=Path)
    args = parser.parse_args()
    if args.observe:
        print(json.dumps(observe(), sort_keys=True))
        return 0
    return run_inspection(args.receipt)


if __name__ == '__main__':
    raise SystemExit(main())
