"""Bounded rootless observation; no host write, sudo, or rootful Docker.
A receipt is diagnostic only, not admission to B4/B5/B6 or release.
Fixed transient readonly in-container probes do not change configuration.
"""
import argparse
from contextlib import ExitStack, closing
import array
import fcntl
import hashlib
import re
import selectors
import sqlite3
import struct
import subprocess
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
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
            'runtime': empty_runtime(),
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
            out['runtime'] = observe_runtime(Path('/proc/self/fd') / str(runtime) / name, runtime, stamp(before), info)
            return out
    except (OSError, KeyError, ValueError):
        out['reason'] = 'HOST_METADATA_UNAVAILABLE'
        return out


def validate_receipt(value):
    """Accept only the fixed, redacted schema; never publish raw remote data."""
    base = empty_receipt()
    dynamic = {'observation', 'reason', 'components', 'daemon', 'P1', 'runtime'}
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
    validate_runtime(value['runtime'])
    if value['runtime']['state'] != 'HOLD' and value['observation'] != 'OBSERVED':
        raise ValueError('RUNTIME_DAEMON_UNVERIFIED')
    return value


class Hold(ValueError):pass

def need(ok,reason):
    if not ok:raise Hold(reason)

def sha(raw):return hashlib.sha256(raw).hexdigest()

def canon(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

def r_stamp(st):return (st.st_dev,st.st_ino,st.st_uid,st.st_gid,st.st_mode,st.st_nlink,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

def clock(value):
    need(type(value) is str and 0<len(value)<=64,'CLOCK_FORMAT')
    t=datetime.fromisoformat(value.replace('Z','+00:00'));need(t.tzinfo is not None,'CLOCK_TZ');return t

def mount(fd):
    with open('/proc/self/fdinfo/'+str(fd),'rb',buffering=0) as f:raw=f.read(4097)
    x=re.findall(rb'^mnt_id:[ \t]*([0-9]+)$',raw,re.M)
    need(len(raw)<=4096 and len(x)==1,'MOUNT_ID');return int(x[0])

def getflags(fd):
    v=array.array('L',[0]);fcntl.ioctl(fd,GETFLAGS,v,True);return v[0]

def strict(raw):
    def pairs(entries):
        d={}
        for k,v in entries:
            need(k not in d,'DUPLICATE_JSON');d[k]=v
        return d
    def constant(_):raise Hold('NONFINITE_JSON')
    x=json.loads(raw,object_pairs_hook=pairs,parse_constant=constant)
    need(type(x) is dict,'JSON_OBJECT');return x

def named(parent,name,fd):
    a=os.fstat(fd);b=os.stat(name,dir_fd=parent,follow_symlinks=False)
    need(r_stamp(a)==r_stamp(b),'NAMED_FD_DRIFT');return a

def open_component(parent,name,stack,*,directory,owner,mode=None,limit=None,scope='SOURCE'):
    # General ancestry/source custody is UID, type, no alias/no write; GID
    # only required for the five exact B4 physical-transaction coordinates.
    uid,gid=owner
    opts=(os.O_PATH|os.O_NOFOLLOW|os.O_DIRECTORY|os.O_CLOEXEC) if directory and uid==0 else FLAGS|(os.O_DIRECTORY if directory else 0)
    fd=os.open(name,opts,dir_fd=parent);stack.callback(os.close,fd)
    st=named(parent,name,fd)
    need(st.st_uid==uid,scope+'_UID')
    need(gid is None or st.st_gid==gid,scope+'_REQUIRED_GID')
    need((stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)),scope+'_TYPE')
    need(st.st_nlink>0 and (directory or st.st_nlink==1),scope+'_LINK_COUNT')
    need(stat.S_IMODE(st.st_mode)==mode if mode is not None else not st.st_mode&0o022,scope+'_MODE')
    need(limit is None or 0<st.st_size<=limit,scope+'_SIZE')
    return fd

def read_regular(parent,name,stack,*,limit=512*1024,mode=None):
    fd=open_component(parent,name,stack,directory=False,owner=(UID,None),limit=limit,mode=mode)
    before=named(parent,name,fd);raw=os.read(fd,limit+1)
    need(len(raw)==before.st_size and r_stamp(named(parent,name,fd))==r_stamp(before),'PAYLOAD_DRIFT')
    return raw,fd

def verify_marker(marker):
    need(marker.get('schema')=='porota.rootless.deploy.v1' and marker.get('state')=='VALIDADO_RUNTIME'
         and marker.get('operating_mode')=='PRODUCTION_PAPER' and marker.get('execution_mode')=='SIMULATION'
         and type(marker.get('real_orders_sent')) is int and marker['real_orders_sent']==0,'MARKER_PAPER')
    need(sha(canon({k:marker[k] for k in COORDS}))==PROMOTE6_PROJECTION,'MARKER_PROTECTED_COORDINATES')
    return marker

def layout(stack):
    root=os.open('/',os.O_PATH|os.O_DIRECTORY|os.O_CLOEXEC);stack.callback(os.close,root)
    hf=open_component(root,'home',stack,directory=True,owner=(0,None),scope='HOME')
    h=open_component(hf,'porotaadmin',stack,directory=True,owner=(UID,None),scope='HOME')
    fds={'local':open_component(h,'.local',stack,directory=True,owner=(UID,GID),mode=0o700,scope='B4_LOCAL')}
    fds['parent']=open_component(fds['local'],'state',stack,directory=True,owner=(UID,GID),mode=0o775,scope='B4_TARGET')
    fds['state']=open_component(fds['parent'],'porota-rc6',stack,directory=True,owner=(UID,GID),mode=0o700,scope='B4_NAMESPACE')
    return h,fds

def namespace_cut():
    with ExitStack() as stack:
        h,fds=layout(stack)
        for role,name in (('admission','deploy-admission.lock'),('main','deploy.lock')):
            fds[role]=open_component(fds['state'],name,stack,directory=False,owner=(UID,GID),mode=0o600,scope='B4_LOCK')
        baseline={r:(r_stamp(os.fstat(fd)),mount(fd),getflags(fd)) for r,fd in fds.items()}
        need(all((row[0][0],row[1])==CANARY and not row[2]&0x30 for row in baseline.values())
             and len({(row[0][0],row[0][1]) for row in baseline.values()})==5,'CANARY_MOUNT_OR_FLAGS')
        import errno
        for name in ('system.posix_acl_access','system.posix_acl_default'):
            try:os.getxattr(fds['parent'],name)
            except OSError as ex:need(ex.errno==errno.ENODATA,'TARGET_ACL_UNVERIFIED')
            else:raise Hold('TARGET_ACL_PRESENT')
        state=fds['state']
        raw,cfd=read_regular(state,'current.json',stack,limit=131072,mode=0o600)
        marker=verify_marker(strict(raw))
        releases=open_component(state,'releases',stack,directory=True,owner=(UID,None))
        release=open_component(releases,marker['source_sha'],stack,directory=True,owner=(UID,None))
        source=open_component(release,'source',stack,directory=True,owner=(UID,None))
        scripts=open_component(source,'scripts',stack,directory=True,owner=(UID,None))
        writer=[];writer_fds=[]
        for name,pin in PINS.items():
            data,fd=read_regular(scripts,name,stack)
            need(sha(data)==pin,'INSTALLED_WRITER_BYTES');writer.append((name,r_stamp(os.fstat(fd)),sha(data)));writer_fds.append((scripts,name,fd))
        launcher,lfd=read_regular(state,'scheduler-dispatch.py',stack,limit=16384,mode=0o600)
        need(sha(launcher)==LAUNCHER_PIN,'INSTALLED_LAUNCHER_BYTES')
        checks=((h,'.local',fds['local']),(fds['local'],'state',fds['parent']),(fds['parent'],'porota-rc6',state),
                (state,'deploy-admission.lock',fds['admission']),(state,'deploy.lock',fds['main']),(state,'current.json',cfd),
                (state,'releases',releases),(releases,marker['source_sha'],release),(release,'source',source),
                (source,'scripts',scripts),(state,'scheduler-dispatch.py',lfd),*writer_fds)
        for p,n,fd in checks:named(p,n,fd)
        need({r:(r_stamp(os.fstat(fd)),mount(fd),getflags(fd)) for r,fd in fds.items()}==baseline,'NAMESPACE_DRIFT')
        return {'current_sha':sha(raw),'namespace_sha':sha(canon(baseline)),'writer_sha':sha(canon(writer)),
                'launcher_sha':sha(launcher),'device_mount':list(CANARY)},marker

def verify_exit_gate(report,expected,started,now):
    need(type(report) is dict and set(report)=={'pause','gate','health','exit','generation'},'EXIT_GATE_SHAPE')
    need(report['pause']==expected['operator_pause']['intent'] and report['gate']==GATE,'GATE_PAUSE')
    h=report['health'];e=report['exit'];g=report['generation']
    need(type(h) is dict and h.get('schema')=='rc6.runtime-child-health.v1' and h.get('source_sha')==expected['source_sha']
         and h.get('candidate_tree_sha')==expected['source_tree'] and h.get('market_provider')=='IOL_REST'
         and h.get('roles_match') is True and (started is None or started<=clock(h.get('recorded_at'))) and clock(h.get('recorded_at'))<=now
         and 0<=(now-clock(h.get('recorded_at'))).total_seconds()<=120,'CONTROLLER_FRESHNESS')
    need(type(e) is dict and e.get('state')=='RUNNING' and e.get('alive') is True
         and type(e.get('pid')) is int and e['pid']>1 and (started is None or started<=clock(e.get('started_at'))) and clock(e.get('started_at'))<=now,'EXIT_CHILD')
    need(type(g) is dict and set(g)=={'pid','parent_pid','parent_parent_pid','parent_start_ticks','init_start_ticks','start_ticks','kernel_started_unix_s'}
         and all(type(g[k]) is int and g[k]>0 for k in ('pid','parent_pid','parent_parent_pid','parent_start_ticks','init_start_ticks','start_ticks'))
         and g['pid']==e['pid'] and g['parent_pid']!=g['pid'] and g['parent_parent_pid']==1
         and g['init_start_ticks']<=g['parent_start_ticks']<=g['start_ticks']
         and clock(h['recorded_at'])>=clock(e['started_at'])
         and type(g['kernel_started_unix_s']) in (int,float)
         and abs(g['kernel_started_unix_s']-clock(e['started_at']).timestamp())<=2,'EXIT_GENERATION')
    return {k:g[k] for k in ('pid','parent_pid','parent_start_ticks','init_start_ticks','start_ticks')}

def one_row(connection,sql,n):
    rows=connection.execute(sql).fetchall()
    need(len(rows)==1 and len(rows[0])==n and type(rows[0][0]) is int and rows[0][0]==1,'LEDGER_CARDINALITY')
    return rows[0]

def db_state(connection,expected,now):
    need(exact_paper_ledger_zero(connection),'PAPER_ZERO')
    ws=one_row(connection,'SELECT id,dataset_id FROM paper_workspace LIMIT 2',2)
    need(type(ws[1]) is str and sha(ws[1].encode())==expected['database']['dataset_sha256'],'DATASET_IDENTITY')
    obs=one_row(connection,'SELECT id,session_state,heartbeat_at FROM observer_state LIMIT 2',3)
    reader=one_row(connection,'SELECT id,state,heartbeat_at FROM paper_exit_reader_state LIMIT 2',3)
    supervisor=one_row(connection,'SELECT id,state,heartbeat_at FROM paper_supervisor_state LIMIT 2',3)
    ages=[(now-clock(row[2])).total_seconds() for row in (obs,reader,supervisor)]
    need(all(a>=0 for a in ages),'FUTURE_HEARTBEAT')
    need(supervisor[1]=='RUNNING' and ages[2]<=20,'SUPERVISOR_UNAVAILABLE')
    need(ages[0]<=60,'OBSERVER_HEARTBEAT')
    if reader[1]=='READY':
        need(ages[1]<=20,'EXIT_READY_STALE');status='READY_FRESH'
    elif reader[1]=='WAITING_MARKET' and obs[1] in ('CLOSED','MARKET_CLOSED'):
        status='WAITING_MARKET_NOT_READY'
    else:raise Hold('EXIT_DB_STATE')
    return {'exit_reader':status,'reader_heartbeat':reader[2],'supervisor_heartbeat':supervisor[2],
            'session':obs[1],'real_orders_sent':0}

def compare_cuts(first,second):
    for k in ('namespace','roles','daemon','pause','generation','db_identity','exit_reader','session'):
        need(first[k]==second[k],'INTERCUT_DRIFT')
    need(clock(second['reader_heartbeat'])>=clock(first['reader_heartbeat']) and
         clock(second['supervisor_heartbeat'])>=clock(first['supervisor_heartbeat']),'HEARTBEAT_REGRESSION')

def db_identity():
    need(not any(p.is_symlink() for p in (DB,*DB.parents)),'DB_ALIAS')
    rows=[]
    for suffix in ('','-wal','-shm'):
        p=Path(str(DB)+suffix);fd=os.open(p,os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            st=os.fstat(fd);n=p.lstat()
            need(stat.S_ISREG(st.st_mode) and st.st_uid==UID and st.st_nlink==1
                 and not st.st_mode&0o022 and (st.st_dev,st.st_ino)==(n.st_dev,n.st_ino),'DB_FILE_IDENTITY')
            rows.append((st.st_dev,st.st_ino,mount(fd)))
        finally:os.close(fd)
    try:Path(str(DB)+'-journal').lstat()
    except FileNotFoundError:pass
    else:raise Hold('DB_ROLLBACK_JOURNAL_PRESENT')
    need(len({(r[0],r[2]) for r in rows})==1 and len({r[1] for r in rows})==3,'DB_SIDECAR_ALIAS')
    return tuple(rows)

def observe_db(marker,baseline):
    need(db_identity()==baseline and baseline[0][:2]==(marker['database']['device'],marker['database']['inode']),'DB_PROTECTED_IDENTITY')
    with closing(sqlite3.connect(DB.as_uri()+'?mode=ro',uri=True,timeout=.5)) as db:
        db.execute('PRAGMA query_only=ON');db.execute('PRAGMA busy_timeout=400')
        end=time.monotonic()+2;db.set_progress_handler(lambda:int(time.monotonic()>end),1000)
        db.execute('BEGIN');r=db_state(db,marker,datetime.now(timezone.utc))
    need(db_identity()==baseline,'DB_SIDECAR_DRIFT')
    return r

# B4: protected Promote6 projection, previously observed physical canary.
# No installed host code is executed. Only the fixed, image-bound readonly
# process probes execute inside the exact protected rootless container IDs.
HOME = Path('/home/porotaadmin')
DB = Path('/opt/porota-trading/data/paper_v17/observer_v17.db')
UID = GID = 1000
CANARY = (64769, 29)
PROMOTE6_PROJECTION = 'b9cfb8b71bb1abc4de6a0da23bfe5961eb2d172facee1223d17b765aa64d256c'
COORDS = ('source_sha','source_tree','image_id','attempt','market_provider','runtime_topology','roles','database','daemon_id','operator_pause')
PINS = {'porota_rootless_host.py':'4586807f385f8330f177a93187795fed61b98266b61f2b79c2fde3ec0f2ebd6a',
        'porota_rootless_jobs.py':'92a72b487a80c797280ffd5bc37664619e4e5a3ca19b9769fb07ebfba766f999'}
LAUNCHER_PIN = '296e5e9049fbc8e73736209061f38266eaae5bb0440f7cb6cd7123866569e782'
GATE = 'OPERATOR_NO_GO_PENDING_EXPLICIT_REARM'
PAUSE_SHA = '3a362807bf1d88f4b752e1aa0b9daa7116055af7273fb82cc9a6b445bb83c9cc'
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOATIME
GETFLAGS = (2<<30)|(struct.calcsize('l')<<16)|(ord('f')<<8)|1
RUNTIME_STAGES = ('NOT_OBSERVED','NAMESPACE_MARKER_WRITERS','DB_CUSTODY','ROOTLESS_DAEMON',
                  'ROLE_BINDING','HOST_PAUSE','OBSERVER_EXIT_GATE','DASHBOARD_PAPER',
                  'LEDGER_EXIT_DB','INTERCUT','TWO_CUTS')
RUNTIME_REASONS = ('B4_LOCAL_LINK_COUNT', 'B4_LOCAL_MODE', 'B4_LOCAL_REQUIRED_GID', 'B4_LOCAL_SIZE', 'B4_LOCAL_TYPE', 'B4_LOCAL_UID', 'B4_LOCK_LINK_COUNT', 'B4_LOCK_MODE', 'B4_LOCK_REQUIRED_GID', 'B4_LOCK_SIZE', 'B4_LOCK_TYPE', 'B4_LOCK_UID', 'B4_NAMESPACE_LINK_COUNT', 'B4_NAMESPACE_MODE', 'B4_NAMESPACE_REQUIRED_GID', 'B4_NAMESPACE_SIZE', 'B4_NAMESPACE_TYPE', 'B4_NAMESPACE_UID', 'B4_TARGET_LINK_COUNT', 'B4_TARGET_MODE', 'B4_TARGET_REQUIRED_GID', 'B4_TARGET_SIZE', 'B4_TARGET_TYPE', 'B4_TARGET_UID', 'CANARY_MOUNT_OR_FLAGS', 'CLIENT_BINARY', 'CLIENT_CONFIGURATION_PRESENT', 'CLIENT_DIRECTORY', 'CLIENT_PATH_ALIAS', 'CLOCK_FORMAT', 'CLOCK_TZ', 'CONTROLLER_FRESHNESS', 'DAEMON_PROTECTED_IDENTITY', 'DASHBOARD_SHAPE', 'DATASET_IDENTITY', 'DB_ALIAS', 'DB_FILE_IDENTITY', 'DB_PROTECTED_IDENTITY', 'DB_ROLLBACK_JOURNAL_PRESENT', 'DB_SIDECAR_ALIAS', 'DB_SIDECAR_DRIFT', 'DUPLICATE_JSON', 'EXIT_CHILD', 'EXIT_DB_STATE', 'EXIT_GATE_SHAPE', 'EXIT_GENERATION', 'EXIT_INIT_GENERATION', 'EXIT_READY_STALE', 'FUTURE_HEARTBEAT', 'GATE_PAUSE', 'HEARTBEAT_REGRESSION', 'HOME_LINK_COUNT', 'HOME_MODE', 'HOME_REQUIRED_GID', 'HOME_SIZE', 'HOME_TYPE', 'HOME_UID', 'INSTALLED_LAUNCHER_BYTES', 'INSTALLED_WRITER_BYTES', 'INTERCUT_DRIFT', 'JSON_OBJECT', 'LEDGER_CARDINALITY', 'MARKER_PAPER', 'MARKER_PROTECTED_COORDINATES', 'MATCHED_OBSERVATIONS', 'MOUNT_ID', 'NAMED_FD_DRIFT', 'NAMESPACE_DRIFT', 'NONFINITE_JSON', 'NOT_OBSERVED', 'OBSERVER_HEARTBEAT', 'PAPER_ZERO', 'PAUSE_BINDING', 'PAUSE_CUSTODY', 'PAUSE_DRIFT', 'PAUSE_PATH_DRIFT', 'PAUSE_STATUS', 'PAYLOAD_DRIFT', 'PROBE_BINDING', 'PROBE_BOUND', 'PROBE_OR_ENDPOINT', 'PROBE_TIMEOUT', 'ROLE_BINDING', 'ROLE_CARDINALITY', 'ROLE_CID', 'ROLE_DRIFT', 'ROLE_MOUNTS', 'ROLE_NETWORK', 'ROLE_SUMMARY_BOUND', 'ROLE_SUMMARY_HTTP', 'ROOTLESS_SOCKET_DRIFT', 'RUNTIME_PAPER_CONFIG', 'SOURCE_LINK_COUNT', 'SOURCE_MODE', 'SOURCE_REQUIRED_GID', 'SOURCE_SIZE', 'SOURCE_TYPE', 'SOURCE_UID', 'SUPERVISOR_UNAVAILABLE', 'TARGET_ACL_PRESENT', 'TARGET_ACL_UNVERIFIED', 'UNVERIFIED')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
CID = SHA256
ENDPOINT = Path('/run/user/1000/porota-rc6-docker.sock')
PROBE_PREFIX = """import json, os, sys
from datetime import datetime, timezone
expected={'POROTA_BUILD_SHA':sys.argv[1],'POROTA_CANDIDATE_TREE_SHA':sys.argv[2],
          'DASHBOARD_OPERATION_MODE':'PRODUCTION_PAPER','EXECUTION_MODE':'SIMULATION',
          'REAL_ORDER_CAPABILITY':'BLOCKED','POROTA_RC6_MARKET_PROVIDER':'IOL_REST',
          'PAPER_V17_DB_PATH':'/app/data/paper_v17/observer_v17.db'}
paper=all(os.environ.get(k)==v for k,v in expected.items())
# Exact nonsecret values are checked in-container; never dump environment.
with open('/proc/1/stat') as f:
    init_ticks=int(f.read(4096).rsplit(')',1)[1].split()[19])
"""
DASHBOARD_PROBE=PROBE_PREFIX+"""print(json.dumps({'paper':paper,'init_ticks':init_ticks}))
"""
EXIT_GATE_PROBE=PROBE_PREFIX+"""from rc6_paper_admission_gate import operator_pause_reason
from scripts.rc6_operator_paper_rearm import trusted_operator_pause
from scripts.porota_rootless_host import read_controller_health
from scripts.rc6_installed_runtime_metrics import controller_worker_identities
now=datetime.now(timezone.utc)
health=read_controller_health('/app/data/paper_v17/artifacts/observer_v17.db/runtime-health.json',provider='IOL_REST',paper_only=True)
ident=controller_worker_identities(health) if health is not None else {}
child=(health or {}).get('children',{}).get('exit_reader',{})
print(json.dumps({'paper':paper,'init_ticks':init_ticks,'pause':trusted_operator_pause(now=now,context='runtime'),'gate':operator_pause_reason(now),'health':{k:(health or {}).get(k) for k in ('schema','source_sha','candidate_tree_sha','market_provider','recorded_at','roles_match')},'exit':{k:child.get(k) for k in ('state','pid','started_at','alive')},'generation':ident.get('exit_reader') if ident else None}))
"""


def empty_runtime():
    return {'state':'HOLD','stage':'NOT_OBSERVED','reason':'NOT_OBSERVED','real_orders_sent':None,
            'paper_mode':None,'execution_mode':None,'pause_sha256':None,
            'exit_gate':None,'exit_reader':None,'exit_generation_same':None,
            'namespace_sha256':None,'installed_writers':None,
            'canary_mount_matched':None,'continuity':'NO_VERIFICADO'}


def validate_runtime(row):
    base=empty_runtime()
    if type(row) is not dict or set(row)!=set(base) or row['stage'] not in RUNTIME_STAGES or row['reason'] not in RUNTIME_REASONS:
        raise ValueError('RUNTIME_RECEIPT_INVALID')
    if row['state']=='HOLD':
        if (row['stage']=='TWO_CUTS' or row['reason']=='MATCHED_OBSERVATIONS'
                or (row['stage']=='NOT_OBSERVED') != (row['reason']=='NOT_OBSERVED')
                or any(row[k]!=base[k] or type(row[k]) is not type(base[k]) for k in base if k not in ('stage','reason'))):
            raise ValueError('RUNTIME_RECEIPT_INVALID')
    elif row['state']=='TWO_FRESH_CUTS_MATCH_NOT_FENCE_BOUND':
        if (row['stage']!='TWO_CUTS' or row['reason']!='MATCHED_OBSERVATIONS' or type(row['real_orders_sent']) is not int or row['real_orders_sent']!=0
                or row['paper_mode']!='PRODUCTION_PAPER' or row['execution_mode']!='SIMULATION'
                or row['pause_sha256']!=PAUSE_SHA or row['exit_gate']!=GATE
                or row['exit_reader'] not in ('READY_FRESH','WAITING_MARKET_NOT_READY')
                or row['exit_generation_same'] is not True or row['canary_mount_matched'] is not True
                or type(row['namespace_sha256']) is not str or not SHA256.fullmatch(row['namespace_sha256'])
                or row['installed_writers']!='EXACT_PROTECTED_RELEASE'
                or row['continuity']!='POINT_IN_TIME_NOT_FENCE_BOUND'):
            raise ValueError('RUNTIME_RECEIPT_INVALID')
    else:
        raise ValueError('RUNTIME_RECEIPT_INVALID')
    return row


def exact_paper_ledger_zero(connection):
    # Exact predicate from rc6_workspace_identity_contract.py.
    rows=connection.execute('SELECT id,mode,real_orders_sent FROM observer_state LIMIT 2').fetchall()
    return (len(rows)==1 and type(rows[0][0]) is int and rows[0][0]==1
            and rows[0][1]=='PRODUCTION_PAPER'
            and type(rows[0][2]) is int and rows[0][2]==0)


def host_pause(marker):
    # The raw SHA is exactly the previously protected owner PAUSE. No status
    # inferred from missing files or elapsed time. GID is not a custody criterion
    # in the existing operator-intent reader; UID and modes are.
    with ExitStack() as stack:
        fd=os.open('/',DIR_FLAGS);stack.callback(os.close,fd)
        custody=[]
        for label,owner,final in (('home',0,False),('porotaadmin',UID,False),
                                  ('.config',UID,False),('porota-rc6',UID,False),('operator',UID,True)):
            child=os.open(label,DIR_FLAGS,dir_fd=fd);stack.callback(os.close,child)
            st=named(fd,label,child)
            need(stat.S_ISDIR(st.st_mode) and st.st_uid==owner and
                 (stat.S_IMODE(st.st_mode)==0o700 if final else not st.st_mode&0o022),'PAUSE_CUSTODY')
            custody.append((fd,label,child,r_stamp(st)))
            fd=child
        name='paper-rearm-v1.json'
        f=os.open(name,FLAGS,dir_fd=fd);stack.callback(os.close,f)
        a=named(fd,name,f);need(stat.S_ISREG(a.st_mode) and a.st_uid==UID and
            a.st_nlink==1 and stat.S_IMODE(a.st_mode)==0o600 and 0<a.st_size<=16384,'PAUSE_CUSTODY')
        raw=os.read(f,16385)
        need(len(raw)==a.st_size and r_stamp(named(fd,name,f))==r_stamp(a)
             and sha(raw)==PAUSE_SHA,'PAUSE_BINDING')
        for parent,label,child,prior in custody:
            need(r_stamp(named(parent,label,child))==prior,'PAUSE_PATH_DRIFT')
        intent=strict(raw)
        need(intent.get('status')=='PAPER_PAUSED_BY_OPERATOR','PAUSE_STATUS')
        projected={k:intent.get(k) for k in ('status','operator_comment_id','rearm_run_id','issued_at_ar','candidate_sha','candidate_tree_sha')}
        projected['receipt_sha256']=sha(raw)
        need(projected==marker['operator_pause']['intent'],'PAUSE_BINDING')
        return projected


def exact_role_summary(path,cid,marker,role):
    # Docker container LIST API only, filtered by exact protected full ID.
    # Unlike /containers/{id}/json this response has no Config.Env.
    need(type(cid) is str and CID.fullmatch(cid),'ROLE_CID')
    query=urlencode({'all':'1','filters':json.dumps({'id':[cid]},separators=(',',':'))})
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.settimeout(4);client.connect(str(path))
        client.sendall(('GET /containers/json?'+query+' HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n').encode('ascii'))
        response=http.client.HTTPResponse(client)
        try:
            response.begin();need(response.status==200,'ROLE_SUMMARY_HTTP')
            raw=response.read(MAX_INFO+1);need(len(raw)<=MAX_INFO,'ROLE_SUMMARY_BOUND')
        finally:response.close()
    def pairs(items):
        d={}
        for key,value in items:
            need(key not in d,'DUPLICATE_JSON');d[key]=value
        return d
    def bad_constant(_):raise Hold('NONFINITE_JSON')
    rows=json.loads(raw,object_pairs_hook=pairs,parse_constant=bad_constant)
    return verify_role_summary(rows,cid,marker,role)


def verify_role_summary(rows,cid,marker,role):
    need(role in ('dashboard','observer') and type(rows) is list and len(rows)==1 and type(rows[0]) is dict,'ROLE_CARDINALITY')
    row=rows[0];labels=row.get('Labels',{});attempt=marker['attempt']
    need(row.get('Id')==cid and row.get('ImageID')==marker['image_id']
         and row.get('Names')==[f'/porota-rc6-{role}-{attempt}'] and row.get('State')=='running'
         and type(labels) is dict and labels.get('io.porota.project')=='rc6'
         and labels.get('io.porota.role')==role and labels.get('io.porota.attempt')==attempt,'ROLE_BINDING')
    expected={'/app/data':('/opt/porota-trading/data',True),
              '/app/operator':(str(HOME/'.config/porota-rc6/operator'),False)}
    if role=='observer':
        expected['/run/secrets/rc6_iol_rest.env']=(str(HOME/'.local/state/porota-rc6/attempts'/attempt/'iol-rest.env'),False)
    mounts=row.get('Mounts')
    need(type(mounts) is list and all(type(m) is dict for m in mounts),'ROLE_MOUNTS')
    binds=[m for m in mounts if m.get('Type')=='bind']
    need(len(binds)==len(expected) and {m.get('Destination') for m in binds}==set(expected)
         and all((m.get('Source'),m.get('RW'))==expected[m['Destination']] and type(m.get('RW')) is bool for m in binds)
         and all(m.get('Type')=='bind' or (m.get('Type')=='tmpfs' and m.get('Destination') in ('/tmp','/home/botuser/.cache','/home/botuser/.config')) for m in mounts),'ROLE_MOUNTS')
    host_config=row.get('HostConfig')
    need(type(host_config) is dict,'ROLE_NETWORK')
    mode=host_config.get('NetworkMode')
    need(type(mode) is str and mode and mode not in ('host','none') and not mode.startswith('container:'),'ROLE_NETWORK')
    # No command/label, credentials mount source or raw metadata returned.
    return (cid,row['ImageID'])


def client_boundary(runtime_fd,path_before):
    # Only fixed installed Docker client/endpoint. Not a general exec service.
    config=HOME/'.config/porota-rc6/client'
    result=[]
    for p in (HOME,HOME/'.config',HOME/'.config/porota-rc6',config,Path('/usr/bin/docker')):
        need(not any(x.is_symlink() for x in (p,*p.parents)),'CLIENT_PATH_ALIAS')
        st=p.lstat()
        if p==Path('/usr/bin/docker'):
            need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o6022 and bool(st.st_mode&0o111),'CLIENT_BINARY')
        else:
            need(stat.S_ISDIR(st.st_mode) and st.st_uid==UID and not st.st_mode&0o022,'CLIENT_DIRECTORY')
        result.append(stamp(st))
    for name in ('config.json','contexts','cli-plugins'):
        try:(config/name).lstat()
        except FileNotFoundError:pass
        else:raise Hold('CLIENT_CONFIGURATION_PRESENT')
    st=os.stat(ENDPOINT.name,dir_fd=runtime_fd,follow_symlinks=False)
    need(stamp(st)==path_before and stamp(ENDPOINT.lstat())==path_before,'ROOTLESS_SOCKET_DRIFT')
    return tuple(result)


def fixed_role_probe(marker,role,runtime_fd,path_before):
    cid=marker['roles'][role]
    need(role in ('dashboard','observer') and type(cid) is str and CID.fullmatch(cid)
         and all(type(marker[k]) is str and re.fullmatch('[0-9a-f]{40}',marker[k]) for k in ('source_sha','source_tree')),'PROBE_BINDING')
    before=client_boundary(runtime_fd,path_before)
    env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','LC_ALL':'C','HOME':str(HOME),
         'USER':'porotaadmin','LOGNAME':'porotaadmin','XDG_RUNTIME_DIR':'/run/user/1000',
         'DBUS_SESSION_BUS_ADDRESS':'unix:path=/run/user/1000/bus',
         'DOCKER_CONFIG':str(HOME/'.config/porota-rc6/client'),'DOCKER_CLI_HINTS':'false','COMPOSE_DISABLE_ENV_FILE':'1'}
    argv=['/usr/bin/docker','--host','unix://'+str(ENDPOINT),'container','exec',cid,
          '/usr/bin/timeout','--signal=TERM','--kill-after=2s','8s','python','-B','-c',
          EXIT_GATE_PROBE if role=='observer' else DASHBOARD_PROBE,marker['source_sha'],marker['source_tree']]
    deadline=time.monotonic()+12
    p=subprocess.Popen(argv,env=env,cwd='/',stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       stdout=subprocess.PIPE,close_fds=True)
    try:
        out=bytearray()
        with selectors.DefaultSelector() as sel:
            sel.register(p.stdout,selectors.EVENT_READ)
            while sel.get_map():
                left=deadline-time.monotonic();need(left>0,'PROBE_TIMEOUT')
                for key,_ in sel.select(left):
                    raw=os.read(key.fd,4096)
                    if not raw:sel.unregister(key.fileobj)
                    else:out.extend(raw);need(len(out)<=16384,'PROBE_BOUND')
        left=deadline-time.monotonic();need(left>0,'PROBE_TIMEOUT')
        need(p.wait(timeout=left)==0 and client_boundary(runtime_fd,path_before)==before,'PROBE_OR_ENDPOINT')
        report=strict(bytes(out))
        need(report.get('paper') is True and type(report.get('init_ticks')) is int and report['init_ticks']>0,'RUNTIME_PAPER_CONFIG')
        return report
    finally:
        if p.poll() is None:p.kill();p.wait(timeout=2)
        p.stdout.close()


def observe_runtime(socket_path,runtime_fd,path_before,initial_info):
    out=empty_runtime()
    phase='NAMESPACE_MARKER_WRITERS'
    try:
        base,marker=namespace_cut()
        phase='DB_CUSTODY';db_base=db_identity()
        role_ids=marker['roles']
        need(type(role_ids) is dict and set(role_ids)=={'dashboard','observer'} and len(set(role_ids.values()))==2,'ROLE_BINDING')
        need(initial_info.get('ID')==marker['daemon_id'],'DAEMON_PROTECTED_IDENTITY')
        def endpoint():
            st=os.stat(ENDPOINT.name,dir_fd=runtime_fd,follow_symlinks=False)
            need(stamp(st)==path_before and stamp(ENDPOINT.lstat())==path_before,'ROOTLESS_SOCKET_DRIFT')
        def cut():
            nonlocal phase
            phase='NAMESPACE_MARKER_WRITERS';ns,current=namespace_cut();need(ns==base,'NAMESPACE_DRIFT')
            phase='ROOTLESS_DAEMON';endpoint()
            info=socket_info(socket_path)
            fields=daemon_fields(info,HOME/'.local/share/porota-rc6/docker')
            need(fields is not None and all(fields.values()) and info.get('ID')==marker['daemon_id'],'DAEMON_PROTECTED_IDENTITY')
            phase='ROLE_BINDING'
            roles={r:exact_role_summary(socket_path,role_ids[r],current,r) for r in ('dashboard','observer')}
            endpoint()
            phase='HOST_PAUSE';pause=host_pause(current)
            phase='OBSERVER_EXIT_GATE';report=fixed_role_probe(current,'observer',runtime_fd,path_before)
            init=report.pop('init_ticks');report.pop('paper')
            gen=verify_exit_gate(report,current,None,datetime.now(timezone.utc))
            need(gen['init_start_ticks']==init,'EXIT_INIT_GENERATION')
            phase='DASHBOARD_PAPER';dashboard=fixed_role_probe(current,'dashboard',runtime_fd,path_before)
            need(set(dashboard)=={'paper','init_ticks'},'DASHBOARD_SHAPE')
            roles['dashboard']+= (dashboard['init_ticks'],)
            roles['observer']+= (init,)
            phase='LEDGER_EXIT_DB';db=observe_db(current,db_base)
            phase='HOST_PAUSE';need(host_pause(current)==pause,'PAUSE_DRIFT')
            phase='ROLE_BINDING'
            for r in ('dashboard','observer'):
                need(exact_role_summary(socket_path,role_ids[r],current,r)==roles[r][:2],'ROLE_DRIFT')
            endpoint()
            phase='NAMESPACE_MARKER_WRITERS';ns2,_=namespace_cut();need(ns2==ns,'NAMESPACE_DRIFT')
            return {'namespace':ns,'roles':roles,'daemon':info['ID'],'pause':pause,
                    'generation':gen,'db_identity':db_base,**db}
        first=cut();second=cut();phase='INTERCUT';compare_cuts(first,second)
        return {'state':'TWO_FRESH_CUTS_MATCH_NOT_FENCE_BOUND','stage':'TWO_CUTS','reason':'MATCHED_OBSERVATIONS','real_orders_sent':0,
                'paper_mode':'PRODUCTION_PAPER','execution_mode':'SIMULATION','pause_sha256':PAUSE_SHA,
                'exit_gate':GATE,'exit_reader':second['exit_reader'],'exit_generation_same':True,
                'namespace_sha256':second['namespace']['namespace_sha'],'installed_writers':'EXACT_PROTECTED_RELEASE',
                'canary_mount_matched':True,'continuity':'POINT_IN_TIME_NOT_FENCE_BOUND'}
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError,AttributeError,sqlite3.Error,
            subprocess.SubprocessError,http.client.HTTPException) as exc:
        out['stage']=phase
        out['reason']=str(exc) if type(exc) is Hold and str(exc) in RUNTIME_REASONS else 'UNVERIFIED'
        return out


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
            proc = ssh_run(ssh, ['/usr/bin/timeout', '--kill-after=2s', '75s',
                                 '/usr/bin/python3', '-I', '-S', '-B', '-', '--observe'],
                           data=data, timeout=90)
            if proc.returncode == 0:
                out = validate_receipt(decode_receipt(proc.stdout))
                code = 0 if out['observation'] == 'OBSERVED' else 1
    except (OSError, ValueError, TypeError, KeyError):
        pass
    receipt.write_text(json.dumps(out, sort_keys=True) + '\n', encoding='utf-8')
    print('RC6_MANAGED_HOST_INSPECT=' + out['observation'] + '|reason=' + out['reason']
          + '|B4_runtime=' + out['runtime']['state'] + '|stage=' + out['runtime']['stage']
          + '|runtime_reason=' + out['runtime']['reason'])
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
